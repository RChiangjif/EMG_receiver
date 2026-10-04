from __future__ import annotations

import asyncio
import csv
from dataclasses import dataclass
import os
from pathlib import Path
import time
from typing import Any, Callable

import numpy as np

from emg_receiver.plugins.base import PluginContext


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
        self._running = False
        self._frame_id = 0
        self._recording_directory: Path | None = None
        self._frames_file = None
        self._frames_writer = None
        self._frames_temp: Path | None = None
        self._video_writer = None

    async def start(self, context: PluginContext) -> None:
        if self._running:
            return
        self._context = context
        if self._capture_factory is None:
            import cv2

            self._capture_factory = cv2.VideoCapture
        if self._jpeg_encoder is None:
            self._jpeg_encoder = self._default_jpeg_encoder
        if self._video_writer_factory is None:
            self._video_writer_factory = self._default_video_writer
        source = context.settings.get("source", 0)
        if isinstance(source, str) and source.isdigit():
            source = int(source)
        self._capture = self._capture_factory(source)
        if not self._capture.isOpened():
            self._capture.release()
            self._capture = None
            raise RuntimeError(f"cannot open camera source {source!r}")
        self._running = True
        self._task = asyncio.create_task(self._capture_loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            await self._task
            self._task = None
        if self._recording_directory is not None:
            await self.on_session_stop(None)
        if self._capture is not None:
            self._capture.release()
            self._capture = None

    async def on_session_start(self, session) -> None:
        directory = Path(session.directory) / "camera"
        directory.mkdir(parents=True, exist_ok=True)
        self._recording_directory = directory
        self._frames_temp = directory / "frames.csv.tmp"
        self._frames_file = self._frames_temp.open("w", newline="", encoding="utf-8")
        self._frames_writer = csv.writer(self._frames_file)
        self._frames_writer.writerow(["frame_id", "capture_perf_ns", "capture_epoch_ns"])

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
        self._recording_directory = None
        self._frames_file = None
        self._frames_writer = None
        self._frames_temp = None

    async def _capture_loop(self) -> None:
        assert self._capture is not None
        try:
            while self._running and self._capture.isOpened():
                ok, frame = await asyncio.to_thread(self._capture.read)
                if not ok:
                    raise RuntimeError("camera frame capture failed")
                self.process_frame(frame)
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
        self._context.publish("camera.frames", camera_frame)
        assert self._jpeg_encoder is not None
        self._context.publish("camera.preview", self._jpeg_encoder(frame))
        if self._recording_directory is not None:
            self._ensure_video_writer(frame)
            self._video_writer.write(frame)
            self._frames_writer.writerow(
                [camera_frame.frame_id, capture_perf_ns, capture_epoch_ns]
            )
        return camera_frame

    def _ensure_video_writer(self, frame: np.ndarray) -> None:
        if self._video_writer is not None:
            return
        assert self._recording_directory is not None
        assert self._video_writer_factory is not None
        height, width = frame.shape[:2]
        fps = float(self._context.settings.get("fps", 30)) if self._context else 30.0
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
