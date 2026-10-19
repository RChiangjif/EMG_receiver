from __future__ import annotations

import asyncio
from collections import deque
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import time
from typing import Any, Callable

import numpy as np

from emg_receiver.plugins.base import PluginContext


MAC_BUILTIN_CAMERA_SOURCE = "mac_builtin"


def macos_camera_names() -> tuple[str, ...]:
    """Return AVFoundation video devices in the order used by OpenCV."""
    try:
        import objc

        objc.loadBundle(
            "AVFoundation",
            globals(),
            bundle_path="/System/Library/Frameworks/AVFoundation.framework",
        )
        capture_device = objc.lookUpClass("AVCaptureDevice")
        # OpenCV combines video/muxed devices, then sorts by uniqueID before
        # selecting the capture index (cap_avfoundation_mac.mm).
        devices = [
            *capture_device.devicesWithMediaType_("vide"),
            *capture_device.devicesWithMediaType_("muxx"),
        ]
        devices.sort(key=lambda device: str(device.uniqueID()))
        return tuple(
            str(device.localizedName())
            for device in devices
        )
    except Exception as error:
        raise RuntimeError(
            "cannot enumerate macOS cameras; refusing to select an arbitrary device"
        ) from error


def resolve_camera_source(
    source,
    *,
    system: str | None = None,
    macos_devices: tuple[str, ...] | None = None,
):
    system = system or platform.system()
    if system == "Darwin":
        source = MAC_BUILTIN_CAMERA_SOURCE
    if isinstance(source, str) and source.isdigit():
        return int(source)
    if source != MAC_BUILTIN_CAMERA_SOURCE:
        return source
    if system != "Darwin":
        raise RuntimeError("mac_builtin camera source is only available on macOS")
    names = macos_devices if macos_devices is not None else macos_camera_names()
    excluded = ("iphone", "ipad", "continuity", "接續互通", "連續互通")
    built_in = ("facetime", "built-in", "builtin", "內建", "内置")
    for index, name in enumerate(names):
        normalized = name.casefold()
        if not any(token in normalized for token in excluded) and any(
            token in normalized for token in built_in
        ):
            return index
    listed = ", ".join(names) if names else "none"
    raise RuntimeError(
        f"Mac built-in camera not found (available: {listed}); "
        "refusing to use iPhone or another camera"
    )


def open_camera_capture(source, capture_factory, *, preferred_backend, allow_fallback=True):
    capture = capture_factory(source, preferred_backend)
    if capture.isOpened() or not allow_fallback:
        return capture
    capture.release()
    return capture_factory(source)


@dataclass(frozen=True)
class CameraFrame:
    frame_id: int
    capture_perf_ns: int
    capture_epoch_ns: int
    bgr: np.ndarray


class CameraPlugin:
    def __init__(
        self,
        *,
        capture_factory: Callable[[Any], Any] | None = None,
        jpeg_encoder: Callable[[np.ndarray], bytes] | None = None,
        video_writer_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._capture_factory = capture_factory
        self._jpeg_encoder = jpeg_encoder
        self._video_writer_factory = video_writer_factory
        self._context: PluginContext | None = None
        self._capture = None
        self._task: asyncio.Task[None] | None = None
        self._preview_task: asyncio.Task[None] | None = None
        self._preview_frame: np.ndarray | None = None
        self._running = False
        self._frame_id = 0
        self._recording_directory: Path | None = None
        self._recording_session = None
        self._frames_file = None
        self._frames_writer = None
        self._frames_temp: Path | None = None
        self._video_writer = None
        self._capture_times: deque[int] = deque(maxlen=120)
        self._last_status_ns: int | None = None
        self._mirror = False
        self._requested: dict[str, Any] = {}
        self._negotiated: dict[str, Any] = {}
        self._min_fps = 20.0
        self._recording_first_epoch_ns: int | None = None
        self._recording_last_epoch_ns: int | None = None
        self._recording_frame_count = 0

    async def start(self, context: PluginContext) -> None:
        if self._running:
            return
        self._context = context
        import cv2

        if self._capture_factory is None:
            self._capture_factory = cv2.VideoCapture
        if self._jpeg_encoder is None:
            self._jpeg_encoder = self._default_jpeg_encoder
        if self._video_writer_factory is None:
            self._video_writer_factory = self._default_video_writer
        configured_source = context.settings.get("source", 0)
        self._mirror = bool(context.settings.get("mirror", False))
        source = resolve_camera_source(configured_source)
        preferred_backend = (
            cv2.CAP_AVFOUNDATION
            if platform.system() == "Darwin"
            else cv2.CAP_V4L2
        )
        self._capture = open_camera_capture(
            source,
            self._capture_factory,
            preferred_backend=preferred_backend,
            allow_fallback=platform.system() != "Darwin",
        )
        if not self._capture.isOpened():
            self._capture.release()
            self._capture = None
            raise RuntimeError(f"cannot open camera source {source!r}")
        fourcc = str(context.settings.get("fourcc", "MJPG"))
        if len(fourcc) != 4:
            self._capture.release()
            self._capture = None
            raise ValueError("camera fourcc must contain exactly four characters")
        self._requested = {
            "source": configured_source,
            "resolved_source": source,
            "codec": fourcc,
            "width": int(context.settings.get("width", 640)),
            "height": int(context.settings.get("height", 480)),
            "fps": float(context.settings.get("fps", 30)),
            "buffer_size": int(context.settings.get("buffer_size", 2)),
        }
        self._min_fps = float(context.settings.get("min_fps", 20))
        self._capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
        self._capture.set(cv2.CAP_PROP_FRAME_WIDTH, self._requested["width"])
        self._capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self._requested["height"])
        self._capture.set(cv2.CAP_PROP_FPS, self._requested["fps"])
        self._capture.set(
            cv2.CAP_PROP_BUFFERSIZE,
            self._requested["buffer_size"],
        )
        negotiated_fourcc = int(self._capture.get(cv2.CAP_PROP_FOURCC))
        self._negotiated = {
            "codec": "".join(
                chr((negotiated_fourcc >> (8 * index)) & 0xFF)
                for index in range(4)
            ).rstrip("\x00"),
            "width": int(self._capture.get(cv2.CAP_PROP_FRAME_WIDTH)),
            "height": int(self._capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            "fps": float(self._capture.get(cv2.CAP_PROP_FPS)),
        }
        ok, first_frame = await asyncio.to_thread(self._capture.read)
        if not ok:
            self._capture.release()
            self._capture = None
            raise RuntimeError(f"camera source {source!r} did not return a first frame")
        first_frame = self._prepare_frame(first_frame)
        self._running = True
        self.process_frame(first_frame)
        self._task = asyncio.create_task(self._capture_loop())

    async def stop(self) -> None:
        self._running = False
        if self._capture is not None:
            # VideoCapture.read() runs in a worker thread and may block until
            # the device is released. Release first so reload shutdown cannot
            # wait forever for the capture task it is trying to stop.
            self._capture.release()
        if self._task is not None:
            await self._task
            self._task = None
        if self._preview_task is not None:
            await self._preview_task
            self._preview_task = None
        self._preview_frame = None
        if self._recording_directory is not None:
            await self.on_session_stop(None)
        if self._capture is not None:
            self._capture = None

    async def on_session_start(self, session) -> None:
        directory = Path(session.directory) / "camera"
        directory.mkdir(parents=True, exist_ok=True)
        self._recording_directory = directory
        self._recording_session = session
        self._frames_temp = directory / "frames.csv.tmp"
        self._frames_file = self._frames_temp.open("w", newline="", encoding="utf-8")
        self._frames_writer = csv.writer(self._frames_file)
        self._frames_writer.writerow(
            ["frame_id", "capture_perf_ns", "timestamp_ns", "timestamp_iso"]
        )
        self._recording_first_epoch_ns = None
        self._recording_last_epoch_ns = None
        self._recording_frame_count = 0

    async def on_session_stop(self, _session) -> None:
        directory = self._recording_directory
        if directory is None:
            return
        if self._video_writer is not None:
            self._video_writer.release()
            self._video_writer = None
        else:
            (directory / "video.mp4").touch()
        if self._frames_file is not None:
            self._frames_file.flush()
            self._frames_file.close()
        if self._frames_temp is not None:
            os.replace(self._frames_temp, directory / "frames.csv")
        metadata = {
            "requested": self._requested,
            "negotiated": self._negotiated,
            "first_frame_epoch_ns": self._recording_first_epoch_ns,
            "last_frame_epoch_ns": self._recording_last_epoch_ns,
            "frame_count": self._recording_frame_count,
            "recording_started_perf_ns": getattr(
                self._recording_session, "recording_started_perf_ns", None
            ),
            "recording_stopped_perf_ns": getattr(
                self._recording_session, "recording_stopped_perf_ns", None
            ),
        }
        (directory / "timing.json").write_text(
            json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
        )
        self._recording_directory = None
        self._recording_session = None
        self._frames_file = None
        self._frames_writer = None
        self._frames_temp = None

    async def _capture_loop(self) -> None:
        assert self._capture is not None
        try:
            while self._running and self._capture.isOpened():
                ok, frame = await asyncio.to_thread(self._capture.read)
                if not self._running:
                    break
                if not ok:
                    raise RuntimeError("camera frame capture failed")
                self.process_frame(self._prepare_frame(frame))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if self._context is not None:
                self._context.report_error(error)
        finally:
            self._running = False

    def process_frame(
        self,
        frame: np.ndarray,
        *,
        capture_perf_ns: int | None = None,
        capture_epoch_ns: int | None = None,
    ) -> CameraFrame:
        if self._context is None:
            raise RuntimeError("camera plugin is not started")
        capture_perf_ns = capture_perf_ns if capture_perf_ns is not None else time.perf_counter_ns()
        capture_epoch_ns = capture_epoch_ns if capture_epoch_ns is not None else time.time_ns()
        camera_frame = CameraFrame(
            self._frame_id,
            capture_perf_ns,
            capture_epoch_ns,
            frame,
        )
        self._frame_id += 1
        self._capture_times.append(capture_perf_ns)
        self._context.publish("camera.frames", camera_frame)
        assert self._jpeg_encoder is not None
        if self._context.bus.has_subscribers("camera.preview"):
            self._preview_frame = frame
            if self._preview_task is None or self._preview_task.done():
                self._preview_task = asyncio.create_task(self._encode_preview())
        if (
            self._last_status_ns is None
            or capture_perf_ns - self._last_status_ns >= 250_000_000
        ):
            elapsed_ns = self._capture_times[-1] - self._capture_times[0]
            measured_fps = (
                (len(self._capture_times) - 1) * 1_000_000_000 / elapsed_ns
                if len(self._capture_times) >= 2 and elapsed_ns > 0
                else 0.0
            )
            height, width = frame.shape[:2]
            self._context.publish(
                "camera.status",
                {
                    "frame_id": camera_frame.frame_id,
                    "fps": measured_fps,
                    "width": width,
                    "height": height,
                    "low_fps": measured_fps > 0 and measured_fps < self._min_fps,
                    "requested": self._requested,
                    "negotiated": self._negotiated,
                },
            )
            self._last_status_ns = capture_perf_ns
        # SessionManager arms the writer first and then flips recording_active
        # together with EXG ingestion. Legacy callers without that field keep
        # the previous immediate-recording behaviour.
        recording_active = self._recording_session is not None and getattr(
            self._recording_session, "recording_active", True
        )
        if self._recording_directory is not None and recording_active:
            self._ensure_video_writer(frame)
            self._video_writer.write(frame)
            self._frames_writer.writerow(
                [
                    camera_frame.frame_id,
                    capture_perf_ns,
                    capture_epoch_ns,
                    datetime.fromtimestamp(
                        capture_epoch_ns / 1_000_000_000, tz=timezone.utc
                    ).isoformat(),
                ]
            )
            self._recording_first_epoch_ns = (
                capture_epoch_ns
                if self._recording_first_epoch_ns is None
                else self._recording_first_epoch_ns
            )
            self._recording_last_epoch_ns = capture_epoch_ns
            self._recording_frame_count += 1
        return camera_frame

    async def _encode_preview(self) -> None:
        try:
            while self._preview_frame is not None:
                frame = self._preview_frame
                self._preview_frame = None
                assert self._jpeg_encoder is not None
                jpeg = await asyncio.to_thread(self._jpeg_encoder, frame)
                if (
                    self._context is not None
                    and self._context.bus.has_subscribers("camera.preview")
                ):
                    self._context.publish("camera.preview", jpeg)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._running = False
            if self._context is not None:
                self._context.report_error(error)

    def _prepare_frame(self, frame: np.ndarray) -> np.ndarray:
        return frame[:, ::-1].copy() if self._mirror else frame

    def _ensure_video_writer(self, frame: np.ndarray) -> None:
        if self._video_writer is not None:
            return
        assert self._recording_directory is not None
        assert self._video_writer_factory is not None
        height, width = frame.shape[:2]
        negotiated_fps = float(self._negotiated.get("fps", 0))
        fps = negotiated_fps if negotiated_fps > 0 else (
            float(self._context.settings.get("fps", 30)) if self._context else 30.0
        )
        writer = self._video_writer_factory(
            self._recording_directory / "video.mp4",
            width,
            height,
            fps,
        )
        if not writer.isOpened():
            raise OSError("cannot open camera video writer")
        self._video_writer = writer

    @staticmethod
    def _default_jpeg_encoder(frame: np.ndarray) -> bytes:
        import cv2

        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if not ok:
            raise OSError("cannot encode camera preview")
        return encoded.tobytes()

    @staticmethod
    def _default_video_writer(path: Path, width: int, height: int, fps: float):
        import cv2

        return cv2.VideoWriter(
            str(path),
            cv2.VideoWriter_fourcc(*"mp4v"),
            fps,
            (width, height),
        )


def create_plugin() -> CameraPlugin:
    return CameraPlugin()
