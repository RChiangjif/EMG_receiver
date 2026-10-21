from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .labels import LabelResult, apply_label_deletions, derive_rise_labels, read_pose_observations
from emg_receiver.body_labels import session_label_mode
from .preprocessing import (
    BASELINE_SAMPLES,
    SAMPLE_RATE,
    WINDOW_SAMPLES,
    preprocess_exg,
)


BACKGROUND = 0
RISING = 1
PREDICTION_HORIZON_NS = 100_000_000
POSTURE_HISTORY_NS = 700_000_000
WINDOW_HOP_SAMPLES = 5

TIME_FEATURE_NAMES = (
    "mean_mv",
    "std_mv",
    "mav_mv",
    "peak_to_peak_mv",
    "difference_mav_mv",
    "difference_rms_mv",
    "absolute_q90_mv",
    "active_difference_ratio",
)
BANDS_HZ = ((5.0, 15.0), (15.0, 30.0), (30.0, 50.0), (50.0, 70.0))
FEATURE_NAMES = tuple(
    f"CH{channel}_{name}"
    for channel in range(1, 5)
    for name in (
        *TIME_FEATURE_NAMES,
        *(f"log_power_{low:g}_{high:g}_hz" for low, high in BANDS_HZ),
    )
)


@dataclass(frozen=True)
class WindowDataset:
    windows: np.ndarray
    features: np.ndarray
    labels: np.ndarray
    timestamps_ns: np.ndarray
    session_ids: tuple[str, ...]
    excluded_counter_windows: int = 0
    excluded_posture_windows: int = 0
    excluded_invalid_transition_windows: int = 0


@dataclass(frozen=True)
class SessionDatasetResult:
    session_id: str
    dataset: WindowDataset
    label_result: LabelResult
    duration_ns: int


def is_walking_session(path: str | Path) -> bool:
    return "(walking)" in Path(path).name.lower()


def classify_window(end_timestamp_ns: int, rise_timestamps_ns) -> int:
    return int(
        any(
            end_timestamp_ns < timestamp <= end_timestamp_ns + PREDICTION_HORIZON_NS
            for timestamp in rise_timestamps_ns
        )
    )


def window_is_counter_continuous(counters: np.ndarray) -> bool:
    values = np.asarray(counters, dtype=np.int64)
    return all(
        int(right) == int(left) % 250 + 1
        for left, right in zip(values, values[1:])
    )


def window_overlaps_invalid_transition(
    input_start_ns: int,
    input_end_ns: int,
    invalid_intervals_ns,
) -> bool:
    target_end_ns = input_end_ns + PREDICTION_HORIZON_NS
    return any(
        input_start_ns <= invalid_end and target_end_ns >= invalid_start
        for invalid_start, invalid_end in invalid_intervals_ns
    )


def extract_features(
    window: np.ndarray,
    *,
    window_samples: int = WINDOW_SAMPLES,
) -> np.ndarray:
    values = np.asarray(window, dtype=np.float64)
    if values.shape != (4, window_samples):
        raise ValueError(
            f"EXG window must have shape (4, {window_samples}), got {values.shape}"
        )
    frequencies = np.fft.rfftfreq(window_samples, d=1.0 / SAMPLE_RATE)
    features: list[float] = []
    for channel in values:
        channel_mv = channel * 1000.0
        differences = np.diff(channel_mv)
        spectrum = np.abs(np.fft.rfft(channel_mv * np.hanning(window_samples))) ** 2
        features.extend((
            float(np.mean(channel_mv)),
            float(np.std(channel_mv)),
            float(np.mean(np.abs(channel_mv))),
            float(np.ptp(channel_mv)),
            float(np.mean(np.abs(differences))),
            float(np.sqrt(np.mean(differences**2))),
            float(np.quantile(np.abs(channel_mv), 0.90)),
            float(np.mean(np.abs(differences) > 0.03)),
        ))
        for low_hz, high_hz in BANDS_HZ:
            mask = (frequencies >= low_hz) & (frequencies < high_hz)
            features.append(float(np.log10(np.sum(spectrum[mask]) + 1e-12)))
    return np.asarray(features, dtype=np.float64)


def extract_feature_batch(
    windows: np.ndarray,
    *,
    window_samples: int = WINDOW_SAMPLES,
) -> np.ndarray:
    """Vectorized equivalent of ``extract_features`` for replay inference."""
    values = np.asarray(windows, dtype=np.float64)
    if values.ndim != 3 or values.shape[1:] != (4, window_samples):
        raise ValueError(
            "EXG windows must have shape "
            f"(N, 4, {window_samples}), got {values.shape}"
        )
    if values.shape[0] == 0:
        return np.empty((0, len(FEATURE_NAMES)), dtype=np.float64)

    values_mv = values * 1000.0
    differences = np.diff(values_mv, axis=2)
    spectrum = np.abs(
        np.fft.rfft(values_mv * np.hanning(window_samples), axis=2)
    ) ** 2
    time_features = np.stack(
        (
            np.mean(values_mv, axis=2),
            np.std(values_mv, axis=2),
            np.mean(np.abs(values_mv), axis=2),
            np.ptp(values_mv, axis=2),
            np.mean(np.abs(differences), axis=2),
            np.sqrt(np.mean(differences**2, axis=2)),
            np.quantile(np.abs(values_mv), 0.90, axis=2),
            np.mean(np.abs(differences) > 0.03, axis=2),
        ),
        axis=2,
    )
    frequencies = np.fft.rfftfreq(window_samples, d=1.0 / SAMPLE_RATE)
    band_features = np.stack(
        tuple(
            np.log10(
                np.sum(
                    spectrum[:, :, (frequencies >= low_hz) & (frequencies < high_hz)],
                    axis=2,
                )
                + 1e-12
            )
            for low_hz, high_hz in BANDS_HZ
        ),
        axis=2,
    )
    return np.concatenate((time_features, band_features), axis=2).reshape(
        values.shape[0], -1
    )


def build_windows(
    timestamps_ns: np.ndarray,
    counters: np.ndarray,
    filtered_channels: np.ndarray,
    label_result: LabelResult,
    *,
    session_id: str,
    window_samples: int = WINDOW_SAMPLES,
) -> WindowDataset:
    timestamps = np.asarray(timestamps_ns, dtype=np.int64)
    counter_values = np.asarray(counters, dtype=np.int64)
    filtered = np.asarray(filtered_channels, dtype=np.float64)
    if filtered.shape != (4, len(timestamps)) or counter_values.shape != timestamps.shape:
        raise ValueError("timestamps, counters, and filtered channels must have matching lengths")

    windows: list[np.ndarray] = []
    features: list[np.ndarray] = []
    labels: list[int] = []
    selected_times: list[int] = []
    excluded_counter = 0
    excluded_posture = 0
    excluded_invalid = 0
    first_endpoint = BASELINE_SAMPLES + window_samples - 2

    for endpoint in range(first_endpoint, len(timestamps), WINDOW_HOP_SAMPLES):
        start = endpoint - window_samples + 1
        window_counters = counter_values[start : endpoint + 1]
        if not window_is_counter_continuous(window_counters):
            excluded_counter += 1
            continue
        end_ns = int(timestamps[endpoint])
        start_ns = int(timestamps[start])
        if any(
            end_ns - POSTURE_HISTORY_NS <= change_ns <= end_ns
            for change_ns in label_result.posture_change_ns
        ):
            excluded_posture += 1
            continue
        if window_overlaps_invalid_transition(
            start_ns,
            end_ns,
            label_result.invalid_intervals_ns,
        ):
            excluded_invalid += 1
            continue
        window = filtered[:, start : endpoint + 1]
        if not np.all(np.isfinite(window)):
            continue
        windows.append(window.copy())
        features.append(extract_features(window, window_samples=window_samples))
        labels.append(classify_window(end_ns, label_result.rise_timestamps_ns))
        selected_times.append(end_ns)

    return WindowDataset(
        windows=np.asarray(windows, dtype=np.float64).reshape(-1, 4, window_samples),
        features=np.asarray(features, dtype=np.float64).reshape(-1, len(FEATURE_NAMES)),
        labels=np.asarray(labels, dtype=np.int64),
        timestamps_ns=np.asarray(selected_times, dtype=np.int64),
        session_ids=(session_id,) * len(windows),
        excluded_counter_windows=excluded_counter,
        excluded_posture_windows=excluded_posture,
        excluded_invalid_transition_windows=excluded_invalid,
    )


def read_exg_csv(
    path: str | Path,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    timestamps: list[int] = []
    counters: list[int] = []
    channels: list[tuple[float, float, float, float]] = []
    with Path(path).open(newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            timestamps.append(int(row["timestamp_ns"]))
            counters.append(int(row["counter"]))
            channels.append(tuple(float(row[f"CH{index}"]) for index in range(1, 5)))
    return (
        np.asarray(timestamps, dtype=np.int64),
        np.asarray(counters, dtype=np.int64),
        np.asarray(channels, dtype=np.float64).T,
    )


def build_session_dataset(
    session_path: str | Path,
    *,
    window_samples: int = WINDOW_SAMPLES,
) -> SessionDatasetResult:
    session = Path(session_path)
    timestamps, counters, channels = read_exg_csv(session / "exg" / "samples.csv")
    filtered = preprocess_exg(channels, counters)
    if is_walking_session(session):
        label_result = LabelResult((), (), (), (), ())
    else:
        manifest_path = session / "session.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
        label_mode = session_label_mode(manifest)
        observations = read_pose_observations(
            session / "plugins" / "mediapipe_body_state" / "predictions.csv", label_mode,
        )
        label_result = apply_label_deletions(derive_rise_labels(observations, label_mode), manifest)
    dataset = build_windows(
        timestamps,
        counters,
        filtered,
        label_result,
        session_id=session.name,
        window_samples=window_samples,
    )
    return SessionDatasetResult(
        session.name,
        dataset,
        label_result,
        int(timestamps[-1] - timestamps[0]),
    )
