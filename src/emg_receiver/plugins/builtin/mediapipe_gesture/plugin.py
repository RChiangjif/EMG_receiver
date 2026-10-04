from __future__ import annotations

import asyncio
import csv
from dataclasses import asdict, dataclass
import os
from pathlib import Path
from typing import Any, Callable

from emg_receiver.plugins.base import PluginContext


@dataclass(frozen=True)
class GestureObservation:
    frame_id: int
    timestamp_ns: int
    gesture: str = "OTHER"
    confidence: float | None = None
    handedness: str | None = None
    hand_x: float | None = None
    hand_y: float | None = None
    landmarks_xyz: tuple[float, ...] = ()

    def as_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["landmarks_xyz"] = list(self.landmarks_xyz)
        return payload


class MediaPipeGesturePlugin:
    def __init__(self, *, recognizer_factory: Callable[[dict], Any] | None = None) -> None:
        self._recognizer_factory = recognizer_factory
        self._recognizer = None
        self._context: PluginContext | None = None
        self._subscription = None
        self._task: asyncio.Task[None] | None = None
        self._output_file = None
        self._writer = None
        self._output_temp: Path | None = None
        self._started_perf_ns: int | None = None

    async def start(self, context: PluginContext) -> None:
        self._context = context
        if self._recognizer_factory is None:
            from .recognizer import create_recognizer

            self._recognizer_factory = create_recognizer
        self._recognizer = self._recognizer_factory(context.settings)
        self._subscription = context.subscribe("camera.frames", capacity=1)
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._subscription is not None:
            self._subscription.close()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._output_file is not None:
            await self.on_session_stop(None)
        if self._recognizer is not None:
            self._recognizer.close()
            self._recognizer = None

    async def on_session_start(self, session) -> None:
        directory = Path(session.directory) / "plugins" / "mediapipe_gesture"
        directory.mkdir(parents=True, exist_ok=True)
        self._output_temp = directory / "predictions.csv.tmp"
        self._output_file = self._output_temp.open("w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._output_file)
        self._writer.writerow([
            "frame_id", "timestamp_ns", "gesture", "confidence", "handedness",
            "hand_x", "hand_y", "landmarks_xyz",
        ])

    async def on_session_stop(self, _session) -> None:
        if self._output_file is None or self._output_temp is None:
            return
        self._output_file.flush()
        self._output_file.close()
        os.replace(self._output_temp, self._output_temp.with_name("predictions.csv"))
        self._output_file = None
        self._writer = None
        self._output_temp = None

    async def _run(self) -> None:
        try:
            while True:
                frame = await self._subscription.get()
                self.process_frame(frame)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if self._context is not None:
                self._context.report_error(error)

    def process_frame(self, frame) -> GestureObservation:
        if self._recognizer is None or self._context is None:
            raise RuntimeError("MediaPipe plugin is not started")
        if self._started_perf_ns is None:
            self._started_perf_ns = frame.capture_perf_ns
        timestamp_ms = max(0, (frame.capture_perf_ns - self._started_perf_ns) // 1_000_000)
        observation = self._recognizer.process(frame.bgr, timestamp_ms)
        observation = GestureObservation(
            frame_id=frame.frame_id,
            timestamp_ns=frame.capture_epoch_ns,
            gesture=observation.gesture,
            confidence=observation.confidence,
            handedness=observation.handedness,
            hand_x=observation.hand_x,
            hand_y=observation.hand_y,
            landmarks_xyz=observation.landmarks_xyz,
        )
        payload = observation.as_payload()
        self._context.publish("plugin.result.mediapipe_gesture", payload)
        if self._writer is not None:
            self._writer.writerow([
                observation.frame_id,
                observation.timestamp_ns,
                observation.gesture,
                observation.confidence if observation.confidence is not None else "",
                observation.handedness or "",
                observation.hand_x if observation.hand_x is not None else "",
                observation.hand_y if observation.hand_y is not None else "",
                " ".join(str(value) for value in observation.landmarks_xyz),
            ])
        return observation


def create_plugin() -> MediaPipeGesturePlugin:
    return MediaPipeGesturePlugin()
