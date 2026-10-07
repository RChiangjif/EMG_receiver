from __future__ import annotations

import asyncio
from collections import deque
import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import time
from typing import Any, Callable

from emg_receiver.plugins.base import PluginContext


@dataclass(frozen=True)
class HandObservation:
    gesture: str = "OTHER"
    confidence: float | None = None
    hand_detected: bool = False
    handedness: str | None = None
    handedness_score: float | None = None
    hand_x: float | None = None
    hand_y: float | None = None
    landmarks_xyz: tuple[float, ...] = ()


@dataclass(frozen=True)
class GestureObservation:
    frame_id: int
    timestamp_ns: int
    gesture: str = "OTHER"
    confidence: float | None = None
    hand_detected: bool = False
    handedness: str | None = None
    handedness_score: float | None = None
    hand_x: float | None = None
    hand_y: float | None = None
    landmarks_xyz: tuple[float, ...] = ()
    hands: tuple[HandObservation, ...] = ()

    def as_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["landmarks_xyz"] = list(self.landmarks_xyz)
        payload["hands"] = [
            {**asdict(hand), "landmarks_xyz": list(hand.landmarks_xyz)}
            for hand in self.hands
        ]
        return payload


class MediaPipeGesturePlugin:
    def __init__(self, *, recognizer_factory: Callable[[dict], Any] | None = None) -> None:
        self._recognizer_factory = recognizer_factory
        self._recognizer = None
        self._context: PluginContext | None = None
        self._subscription = None
        self._task: asyncio.Task[None] | None = None
        self._inference_task: asyncio.Task | None = None
        self._output_file = None
        self._writer = None
        self._output_temp: Path | None = None
        self._started_perf_ns: int | None = None
        self._inference_times: deque[int] = deque(maxlen=120)
        self._session_observations: list[GestureObservation] = []

    async def start(self, context: PluginContext) -> None:
        self._context = context
        if self._recognizer_factory is None:
            from .recognizer import create_recognizer

            self._recognizer_factory = create_recognizer
        self._recognizer = await asyncio.to_thread(
            self._recognizer_factory,
            context.settings,
        )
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
            "frame_id", "timestamp_ns", "gesture", "confidence", "hand_detected",
            "handedness", "handedness_score", "hand_x", "hand_y", "landmarks_xyz",
        ])
        self._session_observations = []

    async def on_session_stop(self, _session) -> None:
        if self._output_file is None or self._output_temp is None:
            return
        output_directory = self._output_temp.parent
        self._output_file.flush()
        self._output_file.close()
        os.replace(self._output_temp, self._output_temp.with_name("predictions.csv"))
        self._write_20hz_export(output_directory / "predictions_20hz.csv")
        self._output_file = None
        self._writer = None
        self._output_temp = None
        self._session_observations = []

    async def _run(self) -> None:
        try:
            while True:
                frame = await self._subscription.get()
                if self._recognizer is None:
                    raise RuntimeError("MediaPipe plugin is not started")
                timestamp_ms = self._timestamp_ms(frame)
                worker = asyncio.create_task(
                    asyncio.to_thread(
                        self._recognizer.process,
                        frame.bgr,
                        timestamp_ms,
                    )
                )
                self._inference_task = worker
                try:
                    raw_observation = await asyncio.shield(worker)
                except asyncio.CancelledError:
                    try:
                        await worker
                    except Exception:
                        pass
                    raise
                finally:
                    self._inference_task = None
                self._emit_observation(frame, raw_observation)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if self._context is not None:
                self._context.report_error(error)

    def process_frame(self, frame) -> GestureObservation:
        if self._recognizer is None or self._context is None:
            raise RuntimeError("MediaPipe plugin is not started")
        timestamp_ms = self._timestamp_ms(frame)
        raw_observation = self._recognizer.process(frame.bgr, timestamp_ms)
        return self._emit_observation(frame, raw_observation)

    def _timestamp_ms(self, frame) -> int:
        if self._started_perf_ns is None:
            self._started_perf_ns = frame.capture_perf_ns
        return max(0, (frame.capture_perf_ns - self._started_perf_ns) // 1_000_000)

    def _emit_observation(self, frame, raw_observation) -> GestureObservation:
        if self._context is None:
            raise RuntimeError("MediaPipe plugin is not started")
        observation = GestureObservation(
            frame_id=frame.frame_id,
            timestamp_ns=frame.capture_epoch_ns,
            gesture=raw_observation.gesture,
            confidence=raw_observation.confidence,
            hand_detected=raw_observation.hand_detected,
            handedness=raw_observation.handedness,
            handedness_score=raw_observation.handedness_score,
            hand_x=raw_observation.hand_x,
            hand_y=raw_observation.hand_y,
            landmarks_xyz=raw_observation.landmarks_xyz,
            hands=getattr(raw_observation, "hands", ()),
        )
        payload = observation.as_payload()
        self._context.publish("plugin.result.mediapipe_gesture", payload)
        completed_ns = time.perf_counter_ns()
        self._inference_times.append(completed_ns)
        elapsed_ns = self._inference_times[-1] - self._inference_times[0]
        inference_fps = (
            (len(self._inference_times) - 1) * 1_000_000_000 / elapsed_ns
            if len(self._inference_times) >= 2 and elapsed_ns > 0
            else 0.0
        )
        hand_count = len(observation.hands) or int(observation.hand_detected)
        self._context.publish(
            "mediapipe.status",
            {"inference_fps": inference_fps, "hand_count": hand_count},
        )
        if self._writer is not None:
            self._writer.writerow([
                observation.frame_id,
                observation.timestamp_ns,
                observation.gesture,
                observation.confidence if observation.confidence is not None else "",
                observation.hand_detected,
                observation.handedness or "",
                observation.handedness_score if observation.handedness_score is not None else "",
                observation.hand_x if observation.hand_x is not None else "",
                observation.hand_y if observation.hand_y is not None else "",
                " ".join(str(value) for value in observation.landmarks_xyz),
            ])
            self._session_observations.append(observation)
        return observation

    def _write_20hz_export(self, path: Path) -> None:
        columns = [
            "frame_index", "time_s", "timestamp_ns", "timestamp_iso",
            "source_frame_time_s", "source_frame_timestamp_ns", "gesture",
            "gesture_score", "hand_detected", "hand_x", "hand_y",
            "handedness", "handedness_score",
        ]
        with path.open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(columns)
            if not self._session_observations:
                return
            observations = sorted(
                self._session_observations, key=lambda item: item.timestamp_ns
            )
            start_ns = observations[0].timestamp_ns
            end_ns = observations[-1].timestamp_ns
            source_index = 0
            for frame_index, target_ns in enumerate(
                range(start_ns, end_ns + 1, 50_000_000)
            ):
                while (
                    source_index + 1 < len(observations)
                    and abs(observations[source_index + 1].timestamp_ns - target_ns)
                    <= abs(observations[source_index].timestamp_ns - target_ns)
                ):
                    source_index += 1
                source = observations[source_index]
                writer.writerow([
                    frame_index,
                    (target_ns - start_ns) / 1_000_000_000,
                    target_ns,
                    datetime.fromtimestamp(
                        target_ns / 1_000_000_000, tz=timezone.utc
                    ).isoformat(),
                    (source.timestamp_ns - start_ns) / 1_000_000_000,
                    source.timestamp_ns,
                    source.gesture,
                    source.confidence if source.confidence is not None else "",
                    source.hand_detected,
                    source.hand_x if source.hand_x is not None else "",
                    source.hand_y if source.hand_y is not None else "",
                    source.handedness or "",
                    source.handedness_score
                    if source.handedness_score is not None else "",
                ])


def create_plugin() -> MediaPipeGesturePlugin:
    return MediaPipeGesturePlugin()
