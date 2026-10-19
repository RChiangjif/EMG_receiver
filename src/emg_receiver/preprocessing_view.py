from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import numpy as np

from demo_model.labels import read_pose_observations
from demo_model.preprocessing import SAMPLE_RATE, preprocess_exg
from emg_receiver.review import ReviewService
from emg_receiver.web.waveform_stream import LivePreviewFilter


WINDOW_START_NS = -2_000_000_000
WINDOW_END_NS = 3_000_000_000
CHANNELS = ("CH1", "CH2", "CH3", "CH4")


def _rise_timestamps(path: Path) -> list[int]:
    with path.open(newline="", encoding="utf-8") as source:
        return [int(row["timestamp_ns"]) for row in csv.DictReader(source)]


def _json_values(values: np.ndarray) -> list:
    result = values.astype(object)
    result[~np.isfinite(values)] = None
    return result.tolist()


class PreprocessingViewService:
    def __init__(self, review: ReviewService) -> None:
        self.review = review

    def list_sessions(self) -> list[dict[str, Any]]:
        sessions = []
        for session in self.review.list_sessions():
            directory = self.review.session_path(session["session_key"])
            rises = self.review._file(directory, "sit_to_stand.csv", required=False)
            samples = self.review._file(directory, "exg", "samples.csv", required=False)
            if rises is not None and samples is not None:
                sessions.append({**session, "rise_count": len(_rise_timestamps(rises))})
        return sessions

    def load_session(
        self,
        session_key: str,
        *,
        pipeline: str = "raw",
        low_hz: float = 0.5,
        high_hz: float = 40.0,
    ) -> dict[str, Any]:
        directory = self.review.session_path(session_key)
        rises = _rise_timestamps(self.review._file(directory, "sit_to_stand.csv"))
        samples_path = self.review._file(directory, "exg", "samples.csv")
        with samples_path.open(newline="", encoding="utf-8") as source:
            rows = list(csv.DictReader(source))
        timestamps = np.asarray([int(row["timestamp_ns"]) for row in rows], dtype=np.int64)
        channels = np.asarray([
            [float(row[channel]) for row in rows] for channel in CHANNELS
        ], dtype=np.float64)
        if pipeline == "display_bandpass":
            display_filter = LivePreviewFilter(
                sample_rate=SAMPLE_RATE, channel_count=4, low_hz=low_hz, high_hz=high_hz,
            )
            if len(timestamps):
                channels = display_filter.process(channels)
        elif pipeline == "model":
            counters = np.asarray([int(row["counter"]) for row in rows])
            channels = preprocess_exg(channels, counters)
        elif pipeline != "raw":
            raise ValueError(f"unknown preprocessing: {pipeline}")

        pose_path = self.review._file(
            directory, "plugins", "mediapipe_body_state", "predictions.csv", required=False,
        )
        observations = read_pose_observations(pose_path) if pose_path is not None else ()
        pose_timestamps = np.asarray([item.timestamp_ns for item in observations], dtype=np.int64)
        hip_angles = np.asarray([
            np.nan if item.hip_angle is None else item.hip_angle for item in observations
        ], dtype=np.float64)

        windows = []
        for index, onset_ns in enumerate(rises, start=1):
            start_ns, end_ns = onset_ns + WINDOW_START_NS, onset_ns + WINDOW_END_NS
            left = np.searchsorted(timestamps, start_ns)
            right = np.searchsorted(timestamps, end_ns, side="right")
            pose_left = np.searchsorted(pose_timestamps, start_ns)
            pose_right = np.searchsorted(pose_timestamps, end_ns, side="right")
            windows.append({
                "event_index": index,
                "timestamp_ns": str(onset_ns),
                "time_s": ((timestamps[left:right] - onset_ns) / 1_000_000_000).tolist(),
                "channels": {
                    channel: _json_values(channels[channel_index, left:right])
                    for channel_index, channel in enumerate(CHANNELS)
                },
                "hip_time_s": ((pose_timestamps[pose_left:pose_right] - onset_ns) / 1_000_000_000).tolist(),
                "hip_angle": _json_values(hip_angles[pose_left:pose_right]),
            })
        return {
            "session_key": session_key,
            "pipeline": pipeline,
            "sample_rate": SAMPLE_RATE,
            "start_seconds": -2,
            "end_seconds": 3,
            "windows": windows,
        }
