"""Detect the deliberately strong synchronization wave in an EMG recording.

The detector is intentionally independent from the BLE recorder.  It can be
used online with arrays, or from the command line against a raw EMG CSV while
tuning thresholds for a particular electrode placement.
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class EMGWaveEvent:
    start_s: float
    peak_s: float
    end_s: float
    peak_score: float
    active_channels: tuple[str, ...]
    confidence: float


class WaveNotFoundError(RuntimeError):
    """Raised when the calibration interval does not contain a usable wave."""


def _moving_average(values: np.ndarray, width: int) -> np.ndarray:
    width = max(1, int(width))
    if width == 1:
        return values.astype(float, copy=True)
    left = width // 2
    right = width - 1 - left
    padded = np.pad(values, (left, right), mode="edge")
    total = np.cumsum(np.insert(padded, 0, 0.0))
    return (total[width:] - total[:-width]) / width


def _fill_short_gaps(mask: np.ndarray, maximum_gap: int) -> np.ndarray:
    filled = mask.copy()
    true_indices = np.flatnonzero(mask)
    for left, right in zip(true_indices[:-1], true_indices[1:]):
        if right - left - 1 <= maximum_gap:
            filled[left : right + 1] = True
    return filled


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    padded = np.pad(mask.astype(np.int8), (1, 1))
    changes = np.diff(padded)
    return list(zip(np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)))


def _finite_channel(values: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=float)
    finite = np.isfinite(values)
    if not finite.any():
        return np.zeros_like(values)
    replacement = float(np.median(values[finite]))
    return np.where(finite, values, replacement)


def detect_emg_wave(
    time_s: np.ndarray,
    channels: np.ndarray,
    *,
    channel_names: list[str] | tuple[str, ...] | None = None,
    sample_rate: float = 250.0,
    search_seconds: float = 10.0,
    high_z: float = 7.0,
    low_z: float = 3.0,
    minimum_duration_s: float = 0.20,
    bridge_gap_s: float = 0.25,
    settle_s: float = 0.20,
    event_start_s: float | None = None,
    event_end_s: float | None = None,
) -> EMGWaveEvent:
    """Return the strongest multi-sample EMG burst in the initial interval.

    Each channel is detrended, converted to an 80 ms RMS envelope, and scaled
    with a robust per-channel noise estimate.  Taking the maximum normalized
    channel makes the detector work when only one electrode pair strongly sees
    the wave, while flat or saturated channels are ignored.
    """
    time_s = np.asarray(time_s, dtype=float)
    channels = np.asarray(channels, dtype=float)
    if channels.ndim == 1:
        channels = channels[:, None]
    if time_s.ndim != 1 or len(time_s) != len(channels):
        raise ValueError("time_s and channels must have the same row count")
    if len(time_s) < max(20, int(sample_rate * 0.5)):
        raise WaveNotFoundError("EMG recording is too short to detect a wave")
    if sample_rate <= 0 or search_seconds <= 0:
        raise ValueError("sample_rate and search_seconds must be positive")
    if (event_start_s is None) != (event_end_s is None):
        raise ValueError("event_start_s and event_end_s must be provided together")
    if event_start_s is not None and event_end_s is not None and event_end_s < event_start_s:
        raise ValueError("event_end_s cannot be earlier than event_start_s")

    names = tuple(channel_names or [f"CH{i + 1}" for i in range(channels.shape[1])])
    if len(names) != channels.shape[1]:
        raise ValueError("channel_names must match the number of EMG channels")

    search_mask = (time_s - time_s[0]) <= search_seconds
    search_indices = np.flatnonzero(search_mask)
    if len(search_indices) < int(sample_rate * 0.5):
        raise WaveNotFoundError("fewer than 0.5 seconds fall inside the search interval")
    limit = search_indices[-1] + 1
    search_time = time_s[:limit]
    search_channels = channels[:limit]

    trend_width = max(3, round(sample_rate * 0.25))
    rms_width = max(3, round(sample_rate * 0.08))
    channel_scores: list[np.ndarray] = []
    usable_indices: list[int] = []
    for channel_index in range(search_channels.shape[1]):
        signal = _finite_channel(search_channels[:, channel_index])
        detrended = signal - _moving_average(signal, trend_width)
        envelope = np.sqrt(_moving_average(detrended * detrended, rms_width))

        # A one-to-two second sync wave occupies a minority of the ten-second
        # calibration interval, so median/MAD remain robust without shrinking
        # the noise estimate to only the quietest samples.
        baseline = float(np.median(envelope))
        mad = float(np.median(np.abs(envelope - baseline)))
        scale = max(1.4826 * mad, baseline * 0.10, np.finfo(float).eps)
        dynamic_range = float(np.quantile(envelope, 0.99) - baseline)
        if dynamic_range <= max(scale * 2.0, np.finfo(float).eps * 10):
            continue
        channel_scores.append((envelope - baseline) / scale)
        usable_indices.append(channel_index)

    if not channel_scores:
        raise WaveNotFoundError("all EMG channels are flat or saturated")

    score_matrix = np.column_stack(channel_scores)
    combined_score = np.max(score_matrix, axis=1)
    high_mask = combined_score >= high_z
    high_mask = _fill_short_gaps(high_mask, round(sample_rate * bridge_gap_s))
    minimum_samples = max(2, round(sample_rate * minimum_duration_s))
    candidate_runs = [run for run in _runs(high_mask) if run[1] - run[0] >= minimum_samples]
    if event_start_s is not None and event_end_s is not None:
        candidate_runs = [
            run
            for run in candidate_runs
            if search_time[run[1] - 1] >= event_start_s
            and search_time[run[0]] <= event_end_s
        ]
    if not candidate_runs:
        expected_interval = (
            ""
            if event_start_s is None or event_end_s is None
            else f" overlapping {event_start_s:.3f}-{event_end_s:.3f} s"
        )
        raise WaveNotFoundError(
            f"no EMG burst exceeded z={high_z:g} for {minimum_duration_s:g} s "
            f"during the first {search_seconds:g} s{expected_interval}"
        )

    start, stop = max(
        candidate_runs,
        key=lambda run: float(np.sum(np.maximum(combined_score[run[0] : run[1]] - low_z, 0))),
    )
    peak_index = start + int(np.argmax(combined_score[start:stop]))

    while start > 0 and combined_score[start - 1] >= low_z:
        start -= 1
    settle_samples = max(1, round(sample_rate * settle_s))
    end = stop
    for index in range(stop, max(stop, len(combined_score) - settle_samples + 1)):
        if np.all(combined_score[index : index + settle_samples] < low_z):
            end = index
            break

    active = tuple(
        names[usable_indices[index]]
        for index in range(score_matrix.shape[1])
        if float(np.max(score_matrix[start:stop, index])) >= high_z
    )
    peak_score = float(combined_score[peak_index])
    confidence = float(np.clip((peak_score - high_z) / max(high_z, 1.0), 0.0, 1.0))
    return EMGWaveEvent(
        start_s=float(search_time[start]),
        peak_s=float(search_time[peak_index]),
        end_s=float(search_time[min(end, len(search_time) - 1)]),
        peak_score=peak_score,
        active_channels=active,
        confidence=confidence,
    )


def read_emg_csv(
    path: Path,
    sample_rate: float = 250.0,
) -> tuple[np.ndarray, np.ndarray, list[str]]:
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames:
            raise ValueError("EMG CSV has no header")
        channel_names = [name for name in reader.fieldnames if name.upper().startswith("CH")]
        if not channel_names:
            raise ValueError("EMG CSV must contain at least one CH* column")
        times: list[float] = []
        samples: list[list[float]] = []
        for row_index, row in enumerate(reader):
            # Recordings produced by the older GUI contain only CH1...CH4.
            # Their fixed 250 Hz row order is sufficient for offline recovery.
            times.append(
                float(row["time_s"])
                if "time_s" in reader.fieldnames
                else row_index / sample_rate
            )
            samples.append([float(row[name]) for name in channel_names])
    return np.asarray(times), np.asarray(samples), channel_names


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect the initial sync wave in an EMG CSV.")
    parser.add_argument("csv", type=Path)
    parser.add_argument("--search-seconds", type=float, default=10.0)
    parser.add_argument("--high-z", type=float, default=7.0)
    args = parser.parse_args()
    try:
        times, samples, names = read_emg_csv(args.csv)
        event = detect_emg_wave(
            times,
            samples,
            channel_names=names,
            search_seconds=args.search_seconds,
            high_z=args.high_z,
        )
    except (OSError, ValueError, WaveNotFoundError) as error:
        parser.exit(1, f"EMG wave detection failed: {error}\n")
    print(json.dumps(asdict(event), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
