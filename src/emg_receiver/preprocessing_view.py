from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import numpy as np

from demo_model.labels import read_pose_observations, recorded_label_transitions
from demo_model.preprocessing import SAMPLE_RATE, preprocess_exg
from emg_receiver.review import ReviewService
from emg_receiver.body_labels import LABEL_MODES, session_label_mode
from emg_receiver.web.waveform_stream import LivePreviewFilter
from emg_receiver.recording.sit_to_stand import write_rise_timestamps_csv


WINDOW_START_NS = -1_000_000_000
WINDOW_END_NS = 4_000_000_000
CHANNELS = ("CH1", "CH2", "CH3", "CH4")
FEATURE_WINDOW_SECONDS = 0.1
FEATURE_WINDOW_SAMPLES = round(FEATURE_WINDOW_SECONDS * SAMPLE_RATE)


class LabelChangedError(ValueError):
    pass


def _rise_timestamps(path: Path) -> list[int]:
    with path.open(newline="", encoding="utf-8") as source:
        return [int(row["timestamp_ns"]) for row in csv.DictReader(source)]


def _json_values(values: np.ndarray) -> list:
    result = values.astype(object)
    result[~np.isfinite(values)] = None
    return result.tolist()


def _rolling_features(channels: np.ndarray) -> dict[str, np.ndarray]:
    """Trailing MAV, RMS and absolute RMC of the selected pipeline's output."""
    valid = np.isfinite(channels)
    values = np.where(valid, channels, 0.0)

    def rolling_mean(samples: np.ndarray) -> np.ndarray:
        cumulative = np.pad(np.cumsum(samples, axis=1), ((0, 0), (1, 0)))
        total = cumulative[:, FEATURE_WINDOW_SAMPLES:] - cumulative[:, :-FEATURE_WINDOW_SAMPLES]
        return total / FEATURE_WINDOW_SAMPLES

    complete = rolling_mean(valid) == 1
    mean_square = rolling_mean(values ** 2)
    statistics = {
        "mav": rolling_mean(np.abs(values)),
        "rms": np.sqrt(np.maximum(mean_square, 0.0)),
        "rmc": np.cbrt(rolling_mean(np.abs(values) ** 3)),
    }
    features = {}
    for name, statistic in statistics.items():
        result = np.full(channels.shape, np.nan)
        result[:, FEATURE_WINDOW_SAMPLES - 1:] = np.where(complete, statistic, np.nan)
        features[name] = result
    return features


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

    def delete_label(self, session_key: str, event_index: int, timestamp_ns: int) -> dict[str, Any]:
        with self.review._session_edit_lock:
            directory, manifest = self.review._session(session_key)
            path = self.review._file(directory, "sit_to_stand.csv")
            rises = _rise_timestamps(path)
            if not 1 <= event_index <= len(rises):
                raise KeyError(event_index)
            if rises[event_index - 1] != timestamp_ns:
                raise LabelChangedError("Label 清單已變更，請重新載入後再刪除。")
            mode = session_label_mode(manifest)
            deleted = manifest.setdefault("deleted_labels", [])
            previous = {int(item["transition_ns"]) for item in deleted if item["transition_ns"] is not None}
            pose_path = self.review._file(directory, "plugins", "mediapipe_body_state", "predictions.csv", required=False)
            observations = read_pose_observations(pose_path, mode) if pose_path is not None else ()
            matches = [
                transition for onset, transition in recorded_label_transitions(observations, mode)
                if onset == timestamp_ns and transition not in previous
            ]
            occurrence = rises[:event_index].count(timestamp_ns) - 1
            transition_ns = matches[occurrence] if occurrence < len(matches) else None
            deleted.append({
                "timestamp_ns": str(timestamp_ns),
                "transition_ns": str(transition_ns) if transition_ns is not None else None,
            })
            rises.pop(event_index - 1)
            self.review._write_json(directory / "session.json", manifest)
            write_rise_timestamps_csv(path, rises)
            summary_path = self.review._file(directory, "plugins", "mediapipe_body_state", "summary.json", required=False)
            if summary_path is not None:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
                summary[LABEL_MODES[mode]["summary_key"]] = len(rises)
                self.review._write_json(summary_path, summary)
            return {"session_key": session_key, "event_index": event_index, "timestamp_ns": str(timestamp_ns), "remaining_count": len(rises)}

    def load_session(
        self,
        session_key: str,
        *,
        pipeline: str = "raw",
        low_hz: float = 0.5,
        high_hz: float = 40.0,
    ) -> dict[str, Any]:
        directory, manifest = self.review._session(session_key)
        label_mode = session_label_mode(manifest)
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
        features = _rolling_features(channels)

        pose_path = self.review._file(
            directory, "plugins", "mediapipe_body_state", "predictions.csv", required=False,
        )
        observations = read_pose_observations(pose_path, label_mode) if pose_path is not None else ()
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
                "features": {
                    name: {
                        channel: _json_values(values[channel_index, left:right])
                        for channel_index, channel in enumerate(CHANNELS)
                    }
                    for name, values in features.items()
                },
                "hip_time_s": ((pose_timestamps[pose_left:pose_right] - onset_ns) / 1_000_000_000).tolist(),
                "hip_angle": _json_values(hip_angles[pose_left:pose_right]),
            })
        return {
            "session_key": session_key,
            "display_name": manifest.get("display_name", session_key),
            "label_mode": label_mode,
            "event_label": LABEL_MODES[label_mode]["event_label"],
            "pipeline": pipeline,
            "sample_rate": SAMPLE_RATE,
            "feature_window_seconds": FEATURE_WINDOW_SECONDS,
            "feature_window_samples": FEATURE_WINDOW_SAMPLES,
            "start_seconds": WINDOW_START_NS / 1_000_000_000,
            "end_seconds": WINDOW_END_NS / 1_000_000_000,
            "windows": windows,
        }
