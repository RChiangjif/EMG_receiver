from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
import logging
from pathlib import Path
import time
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from emg_receiver.config import validate_settings


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
INTERNAL_EVENT_STREAMS = {"exg.samples", "camera.frames", "camera.preview"}
LOGGER = logging.getLogger(__name__)


@dataclass
class RuntimeServices:
    bus: Any
    receiver: Any
    waveform: Any
    plugins: Any
    sessions: Any
    settings: dict[str, Any]
    manage_receiver: bool = False
    settings_store: Any = None
    auto_plugins: tuple[str, ...] = ("camera",)
    plugin_retry_delay: float = 2.0

    def snapshot(self) -> dict[str, Any]:
        active = self.sessions.active
        return {
            "receiver": self.receiver.status.as_dict(),
            "waveform": self.waveform.snapshot(),
            "session": {
                "state": self.sessions.state,
                "id": active.session_id if active is not None else None,
            },
            "plugins": [status.as_dict() for status in self.plugins.statuses()],
            "settings": self.settings,
        }


class ConnectRequest(BaseModel):
    target: str | None = None


class PluginStateRequest(BaseModel):
    enabled: bool


class SettingsRequest(BaseModel):
    device_name: str | None = None
    channels: list[int] | None = None
    plugin_settings: dict[str, dict[str, Any]] | None = None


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
    app.add_middleware(LoopbackGuardMiddleware)
    app.mount("/static", StaticFiles(directory=static_directory), name="static")

    @app.get("/", include_in_schema=False)
    async def dashboard():
        return FileResponse(static_directory / "index.html")

    @app.get("/api/v1/state")
    async def state():
        return services.snapshot()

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
        if services.sessions.state != "idle":
            raise HTTPException(status_code=409, detail="settings are locked while recording")
        updates = request.model_dump(exclude_none=True)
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
        if "plugin_settings" in updates:
            services.plugins.settings = updates["plugin_settings"]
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
            await services.receiver.start_recording_sync()
            services.waveform.add_marker("start")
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
        services.waveform.add_marker("stop")
        try:
            try:
                await services.receiver.stop_recording_sync()
            except Exception as error:
                message = f"Final clock sync failed; using existing fit: {error}"
                if hasattr(services.sessions, "add_warning"):
                    services.sessions.add_warning("time_sync", message)
                LOGGER.warning(message)
            context = await services.sessions.stop(
                clock_fit=services.receiver.time_sync.fit(),
                epoch_anchor=services.receiver.epoch_anchor,
                observations=tuple(services.receiver.time_sync.observations),
            )
        except Exception as error:
            raise HTTPException(status_code=500, detail=str(error)) from error
        finally:
            services.plugins.set_mutations_locked(False)
        return {
            "id": context.session_id,
            "state": "interrupted"
            if getattr(context, "failure_reason", None)
            else "completed",
        }

    @app.websocket("/api/v1/events")
    async def events(websocket: WebSocket):
        await websocket.accept()
        subscription = services.bus.subscribe("*", capacity=64)
        try:
            await websocket.send_json(
                _event("state.snapshot", "server", services.snapshot())
            )
            while True:
                stream, payload = await subscription.get()
                if stream in INTERNAL_EVENT_STREAMS:
                    continue
                await websocket.send_json(
                    _event(stream, stream.split(".")[0], payload)
                )
        except WebSocketDisconnect:
            pass
        finally:
            subscription.close()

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
