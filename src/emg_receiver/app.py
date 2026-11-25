from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
import json
import logging
from pathlib import Path
import time
from typing import Any, Literal, Mapping
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

from emg_receiver.config import validate_settings
from emg_receiver.body_labels import DEFAULT_LABEL_MODE, LABEL_MODES
from emg_receiver.erp_figures import ErpFigureWorker
from emg_receiver.preprocessing_view import LabelChangedError, PreprocessingViewService
from emg_receiver.review import ReviewService
from emg_receiver.review_models import ReviewModelService
from emg_receiver.web.waveform_stream import LiveWaveformEncoder
from emg_receiver.web.static_files import REVALIDATE_HEADERS, RevalidatingStaticFiles


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
INTERNAL_EVENT_STREAMS = {"exg.samples", "camera.frames", "camera.preview"}
CORE_BROWSER_EVENT_STREAMS = {
    "plugin.error",
    "receiver.status",
    "session.recording",
    "waveform.status",
}
LOGGER = logging.getLogger(__name__)


@dataclass
class RuntimeServices:
    bus: Any
    receiver: Any
    waveform: Any
    plugins: Any
    sessions: Any
    settings: dict[str, Any]
    reload_token: str | None = None
    manage_receiver: bool = False
    settings_store: Any = None
    auto_plugins: tuple[str, ...] = ("camera",)
    plugin_retry_delay: float = 2.0
    model_artifacts_root: Path | None = None
    erp_figures: Any = None

    def snapshot(self) -> dict[str, Any]:
        active = self.sessions.active
        snapshot = {
            "receiver": self.receiver.status.as_dict(),
            "waveform": self.waveform.metadata(),
            "session": {
                "state": self.sessions.state,
                "id": active.session_id if active is not None else None,
            },
            "plugins": [status.as_dict() for status in self.plugins.statuses()],
            "settings": self.settings,
            "camera_label_modes": list(LABEL_MODES.values()),
        }
        if self.reload_token is not None:
            snapshot["development"] = {"reload_token": self.reload_token}
        return snapshot


class BrowserEventMux:
    """Fan public streams into one socket without sharing their drop queues."""

    def __init__(
        self,
        bus: Any,
        streams,
        capacities: Mapping[str, int | None] | None = None,
    ) -> None:
        capacities = capacities or {}
        self._subscriptions = {
            stream: bus.subscribe(stream, capacity=capacities.get(stream, 1))
            for stream in dict.fromkeys(streams)
        }
        self._tasks: dict[asyncio.Task, str] = {}
        self._ready = deque()
        self._closed = False

    async def get(self) -> tuple[str, Any]:
        if self._closed:
            raise RuntimeError("browser event multiplexer is closed")
        if self._ready:
            return self._ready.popleft()
        if not self._tasks:
            self._tasks = {
                asyncio.create_task(subscription.get()): stream
                for stream, subscription in self._subscriptions.items()
            }
        completed, _pending = await asyncio.wait(
            self._tasks,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in sorted(completed, key=lambda item: self._tasks[item]):
            stream = self._tasks.pop(task)
            self._ready.append((stream, task.result()))
            subscription = self._subscriptions[stream]
            self._tasks[asyncio.create_task(subscription.get())] = stream
        return self._ready.popleft()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for subscription in self._subscriptions.values():
            subscription.close()
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._ready.clear()


def browser_event_streams(plugins) -> tuple[str, ...]:
    streams = set(CORE_BROWSER_EVENT_STREAMS)
    for status in plugins.statuses():
        streams.update(getattr(status.manifest, "produces", ()))
    streams.difference_update(INTERNAL_EVENT_STREAMS)
    return tuple(sorted(streams))


def _waveform_encoder(waveform: Any) -> LiveWaveformEncoder:
    return LiveWaveformEncoder(
        sample_rate=waveform.sample_rate,
        channel_indices=tuple(waveform.channel_indices),
        apply_filter=waveform.apply_filter,
        low_hz=waveform.filter_low_hz,
        high_hz=waveform.filter_high_hz,
        window_seconds=5,
    )


class ConnectRequest(BaseModel):
    target: str | None = None


class PluginStateRequest(BaseModel):
    enabled: bool


class SessionNameRequest(BaseModel):
    display_name: str


class WaveformFilterRequest(BaseModel):
    low_hz: float
    high_hz: float


class SettingsRequest(BaseModel):
    device_name: str | None = None
    channels: list[int] | None = None
    plugin_settings: dict[str, dict[str, Any]] | None = None
    waveform_filter: WaveformFilterRequest | None = None


class LoopbackGuardMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        headers = {
            key.decode("latin1").lower(): value.decode("latin1")
            for key, value in scope.get("headers", [])
        }
        host_value = headers.get("host", "")
        if host_value.startswith("["):
            host = host_value.split("]", 1)[0].strip("[").lower()
        else:
            host = host_value.rsplit(":", 1)[0].lower()
        origin = headers.get("origin")
        origin_hostname = urlsplit(origin).hostname if origin else None
        origin_host = origin_hostname.lower() if origin_hostname else None
        allowed = host in LOOPBACK_HOSTS and (
            origin_host is None or origin_host in LOOPBACK_HOSTS
        )
        if allowed:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": "loopback only"})
            return
        response = JSONResponse(
            {"detail": "loopback Host and Origin required"},
            status_code=403,
        )
        await response(scope, receive, send)


def create_app(services: RuntimeServices) -> FastAPI:
    static_directory = Path(__file__).with_name("web") / "static"
    review = ReviewService(services.sessions.sessions_root)
    preprocessing = PreprocessingViewService(review)
    artifacts_root = services.model_artifacts_root or (
        Path(__file__).resolve().parents[2] / "demo_model" / "artifacts"
    )
    review_models = ReviewModelService(services.bus, review, artifacts_root)
    erp_figures = services.erp_figures or ErpFigureWorker(services.sessions.sessions_root)

    @asynccontextmanager
    async def lifespan(_app):
        plugin_tasks = [
            asyncio.create_task(
                _supervise_plugin(
                    services.plugins,
                    plugin_id,
                    retry_delay=services.plugin_retry_delay,
                )
            )
            for plugin_id in services.auto_plugins
        ]
        if services.manage_receiver:
            await services.receiver.start()
        try:
            yield
        finally:
            await review_models.shutdown()
            if not await asyncio.to_thread(erp_figures.wait, 30):
                LOGGER.warning("RMS ERP figures still drawing at shutdown")
            for task in plugin_tasks:
                task.cancel()
            if plugin_tasks:
                await asyncio.gather(*plugin_tasks, return_exceptions=True)
            if services.sessions.state in {"recording", "failed"}:
                try:
                    await services.receiver.interrupt_recording("Application shutdown")
                except Exception as error:
                    LOGGER.exception("Could not finalize active session during shutdown: %s", error)
            services.plugins.set_mutations_locked(False)
            for status in reversed(services.plugins.statuses()):
                if status.state in {"running", "error"}:
                    try:
                        await services.plugins.disable(status.manifest.id)
                    except Exception:
                        pass
            if services.manage_receiver:
                await services.receiver.stop()

    app = FastAPI(title="EMG Receiver", version="1.0", lifespan=lifespan)
    app.state.review_models = review_models
    app.state.review_service = review
    app.state.erp_figures = erp_figures
    app.add_middleware(LoopbackGuardMiddleware)
    app.mount("/static", RevalidatingStaticFiles(directory=static_directory), name="static")

    @app.get("/", include_in_schema=False)
    async def dashboard():
        return FileResponse(static_directory / "index.html", headers=REVALIDATE_HEADERS)

    @app.get("/api/v1/state")
    async def state():
        return services.snapshot()

    @app.get("/api/v1/review/sessions")
    async def review_sessions():
        return review.list_sessions()

    @app.patch("/api/v1/review/sessions/{session_key}")
    async def rename_review_session(session_key: str, request: SessionNameRequest):
        try:
            return await asyncio.to_thread(review.rename_session, session_key, request.display_name)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="review session not found") from error
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.delete("/api/v1/review/sessions/{session_key}")
    async def delete_review_session(session_key: str):
        try:
            return await asyncio.to_thread(review.delete_session, session_key)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="review session not found") from error
        except OSError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/v1/preprocessing/sessions")
    async def preprocessing_sessions():
        return await asyncio.to_thread(preprocessing.list_sessions)

    @app.get("/api/v1/preprocessing/sessions/{session_key}")
    async def preprocessing_session(
        session_key: str,
        pipeline: Literal["raw", "display_bandpass", "model", "erp_bandpass"] = "raw",
        low_hz: float = 0.5,
        high_hz: float = 40.0,
        event: Literal["rise", "sit"] = "rise",
    ):
        try:
            payload = await asyncio.to_thread(
                preprocessing.load_session, session_key,
                pipeline=pipeline, low_hz=low_hz, high_hz=high_hz, event=event,
            )
            content = await asyncio.to_thread(json.dumps, payload, separators=(",", ":"), allow_nan=False)
            return Response(content=content, media_type="application/json")
        except KeyError as error:
            raise HTTPException(status_code=404, detail="preprocessing session not found") from error
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.delete("/api/v1/preprocessing/sessions/{session_key}/labels/{event_index}")
    async def delete_preprocessing_label(
        session_key: str, event_index: int, timestamp_ns: int, event: Literal["rise", "sit"] = "rise",
    ):
        try:
            deleted = await asyncio.to_thread(
                preprocessing.delete_label, session_key, event_index, timestamp_ns, event,
            )
            erp_figures.schedule(session_key)
            return deleted
        except LabelChangedError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="label not found") from error
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/v1/review/sessions/{session_key}")
    async def review_session(session_key: str, low_hz: float | None = None, high_hz: float | None = None):
        try:
            payload = await asyncio.to_thread(
                review.load_session,
                session_key,
                low_hz=services.waveform.filter_low_hz if low_hz is None else low_hz,
                high_hz=services.waveform.filter_high_hz if high_hz is None else high_hz,
            )
            content = await asyncio.to_thread(
                json.dumps, payload, separators=(",", ":"),
            )
            return Response(content=content, media_type="application/json")
        except KeyError as error:
            raise HTTPException(status_code=404, detail="review session not found") from error
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/v1/review/sessions/{session_key}/baseline")
    async def review_baseline(session_key: str):
        try:
            payload = await asyncio.to_thread(review.load_baseline, session_key)
            content = await asyncio.to_thread(json.dumps, payload, separators=(",", ":"))
            return Response(content=content, media_type="application/json")
        except KeyError as error:
            raise HTTPException(status_code=404, detail="review session not found") from error
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/v1/review/sessions/{session_key}/camera")
    async def review_camera_session(session_key: str):
        try:
            return await asyncio.to_thread(review.load_camera_session, session_key)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="review session not found") from error
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/v1/review/sessions/{session_key}/video")
    async def review_video(session_key: str):
        try:
            path = await asyncio.to_thread(review.playable_video_path, session_key)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="review session not found") from error
        return FileResponse(path, media_type="video/mp4")

    @app.get("/api/v1/review/models")
    async def review_model_list():
        return review_models.list_models()

    @app.put("/api/v1/review/models/{model_id}/state")
    async def review_model_state(model_id: str, request: PluginStateRequest):
        try:
            return await review_models.set_enabled(model_id, request.enabled)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.get("/api/v1/review/sessions/{session_key}/models/{model_id}")
    async def review_model_replay(session_key: str, model_id: str):
        try:
            return await review_models.replay(session_key, model_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/v1/ble/devices")
    async def devices():
        return [asdict(item) for item in await services.receiver.scan()]

    @app.post("/api/v1/ble/connect")
    async def connect(request: ConnectRequest):
        try:
            await services.receiver.connect(request.target)
        except Exception as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return {"ok": True}

    @app.post("/api/v1/ble/disconnect")
    async def disconnect():
        await services.receiver.disconnect()
        return {"ok": True}

    @app.post("/api/v1/ble/reconnect")
    async def reconnect():
        if services.sessions.state != "idle":
            raise HTTPException(status_code=409, detail="cannot reconnect while recording")
        try:
            await services.receiver.reconnect()
        except Exception as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return {"ok": True}

    @app.get("/api/v1/plugins")
    async def plugins():
        return [status.as_dict() for status in services.plugins.statuses()]

    @app.get("/api/v1/plugins/{plugin_id}/frontend.js")
    async def plugin_frontend(plugin_id: str):
        try:
            path = services.plugins.frontend_path(plugin_id)
        except (KeyError, ValueError, FileNotFoundError) as error:
            raise HTTPException(status_code=404, detail="plugin frontend unavailable") from error
        if path is None:
            raise HTTPException(status_code=404, detail="plugin frontend unavailable")
        return FileResponse(
            path,
            media_type="text/javascript",
            headers={"Cache-Control": "no-store"},
        )

    @app.put("/api/v1/plugins/{plugin_id}/state")
    async def plugin_state(plugin_id: str, request: PluginStateRequest):
        if services.sessions.state != "idle":
            raise HTTPException(status_code=409, detail="plugins are locked while recording")
        services.plugins.set_mutations_locked(False)
        try:
            if request.enabled:
                await services.plugins.enable(plugin_id)
            else:
                await services.plugins.disable(plugin_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return services.plugins.status(plugin_id).as_dict()

    @app.get("/api/v1/settings")
    async def get_settings():
        return services.settings

    @app.patch("/api/v1/settings")
    async def update_settings(request: SettingsRequest):
        updates = request.model_dump(exclude_none=True)
        if services.sessions.state != "idle" and set(updates) != {"waveform_filter"}:
            raise HTTPException(
                status_code=409,
                detail="only the display filter can change while recording",
            )
        channels = updates.get("channels")
        if channels is not None and (
            any(type(index) is not int or index not in range(4) for index in channels)
        ):
            raise HTTPException(status_code=422, detail="channels must contain 0..3")
        candidate = {**services.settings, **updates}
        try:
            validate_settings(candidate)
            if services.settings_store is not None:
                services.settings_store.save(candidate)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        services.settings.clear()
        services.settings.update(candidate)
        if "device_name" in updates:
            services.receiver.device_name = updates["device_name"]
        if "channels" in updates:
            selected = tuple(updates["channels"])
            services.waveform.set_channel_indices(selected)
            services.sessions.set_channel_indices(selected)
        if "waveform_filter" in updates:
            waveform_filter = updates["waveform_filter"]
            services.waveform.set_filter_range(
                waveform_filter["low_hz"],
                waveform_filter["high_hz"],
            )
        if "plugin_settings" in updates:
            services.plugins.settings = updates["plugin_settings"]
            for manifest, plugin in services.plugins.running_recording_plugins():
                if manifest.id == "mediapipe_body_state":
                    mode = updates["plugin_settings"].get("mediapipe_body_state", {}).get("label_mode", DEFAULT_LABEL_MODE)
                    plugin.set_label_mode(mode)
        if "channels" in updates or "waveform_filter" in updates:
            services.bus.publish("waveform.config", None)
        return services.settings

    @app.post("/api/v1/sessions", status_code=201)
    async def start_session():
        if services.sessions.state != "idle":
            raise HTTPException(status_code=409, detail="a session is already active")
        services.plugins.set_mutations_locked(True)
        try:
            context = await services.sessions.start(
                services.receiver.readiness(),
                participants=services.plugins.running_recording_plugins(),
                settings=services.settings,
            )
            services.waveform.add_marker("start")
            services.bus.publish("waveform.status", services.waveform.metadata())
            services.bus.publish(
                "session.recording",
                {"started_epoch_ns": context.started_epoch_ns},
            )
            await services.receiver.start_recording_sync()
        except Exception as error:
            services.plugins.set_mutations_locked(False)
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"id": context.session_id, "state": "recording"}

    @app.post("/api/v1/sessions/{session_id}/stop")
    async def stop_session(session_id: str):
        active = services.sessions.active
        if active is None or active.session_id != session_id:
            raise HTTPException(status_code=404, detail="active session not found")
        if services.receiver.epoch_anchor is None:
            raise HTTPException(status_code=409, detail="clock epoch anchor unavailable")
        try:
            # Close camera and EXG at one common boundary before final clock
            # maintenance. The sync burst must not extend either recording.
            services.sessions.close_recording_window()
            services.waveform.add_marker("stop")
            services.bus.publish("waveform.status", services.waveform.metadata())
            try:
                await services.receiver.stop_recording_sync()
            except Exception as error:
                message = f"Final clock sync failed; using existing fit: {error}"
                if hasattr(services.sessions, "add_warning"):
                    services.sessions.add_warning("time_sync", message)
                LOGGER.warning(message)
            context = await services.sessions.stop(
                clock_fit=services.receiver.clock_fit(),
                epoch_anchor=services.receiver.epoch_anchor,
                observations=tuple(services.receiver.time_sync.observations),
            )
        except Exception as error:
            raise HTTPException(status_code=500, detail=str(error)) from error
        finally:
            services.plugins.set_mutations_locked(False)
        erp_figures.schedule(Path(context.directory).name)
        return {
            "id": context.session_id,
            "state": "interrupted"
            if getattr(context, "failure_reason", None)
            else "completed",
        }

    @app.websocket("/api/v1/events")
    async def events(websocket: WebSocket):
        await websocket.accept()
        events = BrowserEventMux(
            services.bus,
            (*browser_event_streams(services.plugins), *review_models.event_streams()),
            capacities={"plugin.result.baseline": None},
        )
        event_task: asyncio.Task | None = None
        client_task: asyncio.Task | None = None
        try:
            await websocket.send_json(
                _event("state.snapshot", "server", services.snapshot())
            )
            event_task = asyncio.create_task(events.get())
            client_task = asyncio.create_task(websocket.receive())
            while True:
                completed, _pending = await asyncio.wait(
                    (event_task, client_task),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if client_task in completed:
                    message = client_task.result()
                    if message["type"] == "websocket.disconnect":
                        break
                    client_task = asyncio.create_task(websocket.receive())
                if event_task in completed:
                    stream, payload = event_task.result()
                    await websocket.send_json(
                        _event(stream, stream.split(".")[0], payload)
                    )
                    event_task = asyncio.create_task(events.get())
        except WebSocketDisconnect:
            pass
        finally:
            for task in (event_task, client_task):
                if task is not None:
                    task.cancel()
            pending = tuple(
                task for task in (event_task, client_task) if task is not None
            )
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            await events.close()

    @app.websocket("/api/v1/waveform")
    async def waveform(websocket: WebSocket):
        await websocket.accept()
        events = BrowserEventMux(
            services.bus,
            ("waveform.exg", "waveform.config", "waveform.reset"),
            # Sample batches are ordered data, not latest-value status. Match
            # exg_program2's plot queue and retain every pending batch.
            capacities={"waveform.exg": None},
        )
        event_task: asyncio.Task | None = None
        client_task: asyncio.Task | None = None
        try:
            encoder = _waveform_encoder(services.waveform)
            await websocket.send_json(encoder.hello())
            event_task = asyncio.create_task(events.get())
            client_task = asyncio.create_task(websocket.receive())
            while True:
                completed, _pending = await asyncio.wait(
                    (event_task, client_task),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if client_task in completed:
                    message = client_task.result()
                    if message["type"] == "websocket.disconnect":
                        break
                    client_task = asyncio.create_task(websocket.receive())
                if event_task in completed:
                    stream, payload = event_task.result()
                    if stream in {"waveform.config", "waveform.reset"}:
                        encoder = _waveform_encoder(services.waveform)
                        await websocket.send_json(encoder.hello(reset=True))
                    elif stream == "waveform.exg":
                        frame = encoder.encode_exg(payload)
                        if frame is not None:
                            await websocket.send_bytes(frame)
                    event_task = asyncio.create_task(events.get())
        except WebSocketDisconnect:
            pass
        finally:
            for task in (event_task, client_task):
                if task is not None:
                    task.cancel()
            pending = tuple(
                task for task in (event_task, client_task) if task is not None
            )
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            await events.close()

    @app.get("/api/v1/camera/stream.mjpeg")
    async def camera_preview(_request: Request):
        try:
            camera_status = services.plugins.status("camera")
        except KeyError as error:
            raise HTTPException(status_code=404, detail="camera plugin unavailable") from error
        if camera_status.state != "running":
            raise HTTPException(status_code=409, detail="camera plugin is not running")

        async def frames():
            subscription = services.bus.subscribe("camera.preview", capacity=1)
            try:
                while True:
                    jpeg = await subscription.get()
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(jpeg)).encode()
                        + b"\r\n\r\n"
                        + jpeg
                        + b"\r\n"
                    )
            finally:
                subscription.close()

        return StreamingResponse(
            frames(),
            media_type="multipart/x-mixed-replace; boundary=frame",
        )

    return app


async def _supervise_plugin(plugins, plugin_id: str, *, retry_delay: float) -> None:
    while True:
        try:
            status = plugins.status(plugin_id)
            if status.state == "error":
                await plugins.disable(plugin_id)
                status = plugins.status(plugin_id)
            if status.state != "running":
                await plugins.enable(plugin_id)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            LOGGER.warning("Auto-start %s failed; retrying: %s", plugin_id, error)
        await asyncio.sleep(retry_delay)


def _event(event_type: str, source: str, payload: Any) -> dict[str, Any]:
    return {
        "type": event_type,
        "timestamp_ns": time.time_ns(),
        "source": source,
        "payload": payload,
    }
