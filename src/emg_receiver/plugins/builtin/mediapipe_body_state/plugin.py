from __future__ import annotations

import asyncio
import csv
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from typing import Any

from emg_receiver.plugins.base import PluginContext
from emg_receiver.body_labels import BEND_KNEE_TO_STAND, DEFAULT_LABEL_MODE, LABEL_MODES, bent_knee_state
from emg_receiver.recording.sit_to_stand import (
    BendKneeToStandingDetector,
    SitToStandDetector,
    write_rise_timestamps_csv,
)


LANDMARK_COMPONENTS = ("x", "y", "z", "visibility", "presence")


def _landmark_headers(prefix: str) -> list[str]:
    return [
        f"{prefix}_{index}_{component}"
        for index in range(33)
        for component in LANDMARK_COMPONENTS
    ]


@dataclass(frozen=True)
class BodyStateObservation:
    frame_id: int
    timestamp_ns: int
    state: str = "UNKNOWN"
    pose_detected: bool = False
    knee_angle: float | None = None
    landmarks_xyz: tuple[float, ...] = ()
    pose_landmarks: tuple[float, ...] = ()
    pose_world_landmarks: tuple[float, ...] = ()
    hip_angle: float | None = None
    left_knee_angle: float | None = None
    right_knee_angle: float | None = None

    def as_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["landmarks_xyz"] = list(self.landmarks_xyz)
        payload.pop("pose_landmarks")
        payload.pop("pose_world_landmarks")
        return payload


class MediaPipeBodyStatePlugin:
    def __init__(self, *, recognizer_factory=None) -> None:
        self._recognizer_factory = recognizer_factory
        self._recognizer = None
        self._context: PluginContext | None = None
        self._subscription = None
        self._task: asyncio.Task[None] | None = None
        self._inference_task: asyncio.Task | None = None
        self._output_file = None
        self._writer = None
        self._output_temp: Path | None = None
        self._summary_temp: Path | None = None
        self._sit_to_stand_count = 0
        self._previous_recorded_state: str | None = None
        self._rise_detector = SitToStandDetector()
        self._rise_timestamps_ns: list[int] = []
        self._started_perf_ns: int | None = None
        self._recording_session = None
        self._active_frame = None
        self._active_completion: asyncio.Future[None] | None = None
        self._label_mode = DEFAULT_LABEL_MODE

    def set_label_mode(self, label_mode: str) -> None:
        self._label_mode = label_mode

    async def start(self, context: PluginContext) -> None:
        self._context = context
        self.set_label_mode(context.settings.get("label_mode", DEFAULT_LABEL_MODE))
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
        directory = Path(session.directory) / "plugins" / "mediapipe_body_state"
        directory.mkdir(parents=True, exist_ok=True)
        self._output_temp = directory / "predictions.csv.tmp"
        self._summary_temp = directory / "summary.json.tmp"
        self._sit_to_stand_count = 0
        self._previous_recorded_state = None
        self._rise_detector = (
            BendKneeToStandingDetector() if self._label_mode == BEND_KNEE_TO_STAND else SitToStandDetector()
        )
        self._rise_timestamps_ns.clear()
        self._output_file = self._output_temp.open("w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._output_file)
        self._recording_session = session
        self._writer.writerow([
            "frame_id",
            "timestamp_ns",
            *_landmark_headers("pose"),
            *_landmark_headers("world"),
        ])

    async def on_session_stop(self, _session) -> None:
        if (
            self._output_file is None
            or self._output_temp is None
            or self._summary_temp is None
        ):
            return
        stopped_perf_ns = getattr(_session, "recording_stopped_perf_ns", None)
        while stopped_perf_ns is not None:
            await asyncio.sleep(0)
            completion = self._active_completion
            frame = self._active_frame
            if completion is None or frame is None:
                break
            if frame.capture_perf_ns > stopped_perf_ns:
                break
            await asyncio.shield(completion)
        self._output_file.flush()
        self._output_file.close()
        os.replace(self._output_temp, self._output_temp.with_name("predictions.csv"))
        with self._summary_temp.open("w", encoding="utf-8") as output:
            json.dump(
                {LABEL_MODES[self._label_mode]["summary_key"]: self._sit_to_stand_count},
                output,
                ensure_ascii=False,
                indent=2,
            )
            output.write("\n")
        os.replace(self._summary_temp, self._summary_temp.with_name("summary.json"))
        write_rise_timestamps_csv(
            Path(self._recording_session.directory) / "sit_to_stand.csv",
            self._rise_timestamps_ns,
        )
        self._output_file = None
        self._writer = None
        self._output_temp = None
        self._summary_temp = None
        self._recording_session = None

    async def _run(self) -> None:
        try:
            while True:
                frame = await self._subscription.get()
                completion = asyncio.get_running_loop().create_future()
                self._active_frame = frame
                self._active_completion = completion
                try:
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
                finally:
                    if not completion.done():
                        completion.set_result(None)
                    if self._active_completion is completion:
                        self._active_frame = None
                        self._active_completion = None
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if self._context is not None:
                self._context.report_error(error)

    def _timestamp_ms(self, frame) -> int:
        if self._started_perf_ns is None:
            self._started_perf_ns = frame.capture_perf_ns
        return max(0, (frame.capture_perf_ns - self._started_perf_ns) // 1_000_000)

    def _emit_observation(self, frame, raw_observation) -> BodyStateObservation:
        state, knee_angle = raw_observation.state, raw_observation.knee_angle
        if self._label_mode == BEND_KNEE_TO_STAND:
            state, knee_angle = bent_knee_state(raw_observation.left_knee_angle, raw_observation.right_knee_angle)
        observation = BodyStateObservation(
            frame_id=frame.frame_id,
            timestamp_ns=frame.capture_epoch_ns,
            state=state,
            pose_detected=raw_observation.pose_detected,
            knee_angle=knee_angle,
            left_knee_angle=raw_observation.left_knee_angle,
            right_knee_angle=raw_observation.right_knee_angle,
            landmarks_xyz=raw_observation.landmarks_xyz,
            pose_landmarks=raw_observation.pose_landmarks,
            pose_world_landmarks=raw_observation.pose_world_landmarks,
            hip_angle=raw_observation.hip_angle,
        )
        self._context.publish(
            "plugin.result.mediapipe_body_state",
            observation.as_payload(),
        )
        if self._writer is not None and self._frame_is_in_recording(frame):
            onset_ns = self._rise_detector.observe(
                observation.timestamp_ns,
                observation.state,
                observation.hip_angle,
                observation.knee_angle,
            )
            if onset_ns is not None:
                self._rise_timestamps_ns.append(onset_ns)
            if (
                self._previous_recorded_state == LABEL_MODES[self._label_mode]["from_state"]
                and observation.state == "STANDING"
            ):
                self._sit_to_stand_count += 1
            self._previous_recorded_state = observation.state
            self._writer.writerow([
                observation.frame_id,
                observation.timestamp_ns,
                *observation.pose_landmarks,
                *observation.pose_world_landmarks,
            ])
        return observation

    def _frame_is_in_recording(self, frame) -> bool:
        session = self._recording_session
        if session is None:
            return False
        started_perf_ns = getattr(session, "recording_started_perf_ns", None)
        stopped_perf_ns = getattr(session, "recording_stopped_perf_ns", None)
        return (
            started_perf_ns is not None
            and frame.capture_perf_ns >= started_perf_ns
            and (
                stopped_perf_ns is None
                or frame.capture_perf_ns <= stopped_perf_ns
            )
        )


def create_plugin() -> MediaPipeBodyStatePlugin:
    return MediaPipeBodyStatePlugin()
