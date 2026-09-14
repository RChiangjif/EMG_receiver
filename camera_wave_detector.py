"""Detect a deliberate side-to-side synchronization wave from hand positions."""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class CameraWaveEvent:
    start_s: float
    peak_s: float
    end_s: float
    peak_speed: float
    path_length: float
    position_range: float
    direction_changes: int
    confidence: float
    detection_method: str = "landmark_motion"


class WaveNotFoundError(RuntimeError):
    """Raised when no convincing camera-space wave appears during calibration."""


def _fill_short_gaps(mask: np.ndarray, times: np.ndarray, maximum_gap_s: float) -> np.ndarray:
    filled = mask.copy()
    indices = np.flatnonzero(mask)
    for left, right in zip(indices[:-1], indices[1:]):
        if times[right] - times[left] <= maximum_gap_s:
            filled[left : right + 1] = True
    return filled


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    padded = np.pad(mask.astype(np.int8), (1, 1))
    changes = np.diff(padded)
    return list(zip(np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)))


def _direction_changes(axis_velocity: np.ndarray, minimum_speed: float) -> int:
    signs = np.sign(axis_velocity[np.abs(axis_velocity) >= minimum_speed])
    if len(signs) < 2:
        return 0
    return int(np.count_nonzero(signs[1:] != signs[:-1]))


def _detect_visibility_dropout(
    time_s: np.ndarray,
    hand_x: np.ndarray,
    hand_y: np.ndarray,
    detected: np.ndarray,
    *,
    search_seconds: float,
    minimum_gap_s: float = 0.35,
    maximum_gap_s: float = 2.50,
    anchor_window_s: float = 0.35,
    minimum_anchor_frames: int = 2,
) -> CameraWaveEvent | None:
    """Detect a fast wave that temporarily defeats MediaPipe hand tracking."""
    search = np.isfinite(time_s) & ((time_s - time_s[0]) <= search_seconds)
    times = time_s[search]
    xs = hand_x[search]
    ys = hand_y[search]
    visible = detected[search]
    if len(times) < 3:
        return None

    order = np.argsort(times)
    times, xs, ys, visible = times[order], xs[order], ys[order], visible[order]
    candidates: list[tuple[float, int, int, int, int]] = []
    for start, stop in _runs(~visible):
        if start == 0 or stop >= len(times):
            continue
        before = start - 1
        after = stop
        gap_s = float(times[after] - times[before])
        if not minimum_gap_s <= gap_s <= maximum_gap_s:
            continue

        pre_anchor = (
            visible
            & (times >= times[before] - anchor_window_s)
            & (times <= times[before])
        )
        post_anchor = (
            visible
            & (times >= times[after])
            & (times <= times[after] + anchor_window_s)
        )
        pre_count = int(np.count_nonzero(pre_anchor))
        post_count = int(np.count_nonzero(post_anchor))
        if pre_count < minimum_anchor_frames or post_count < minimum_anchor_frames:
            continue

        # Prefer one clear, well-bracketed dropout. A fast deliberate wave is
        # normally the longest early tracking loss inside the sync interval.
        anchor_strength = min(pre_count, 4) + min(post_count, 4)
        score = gap_s * anchor_strength
        candidates.append((score, start, after, pre_count, post_count))

    if not candidates:
        return None

    _, start, after, pre_count, post_count = max(candidates, key=lambda item: item[0])
    before = start - 1
    gap_s = float(times[after] - times[before])
    endpoint_distance = 0.0
    if all(np.isfinite([xs[before], ys[before], xs[after], ys[after]])):
        endpoint_distance = float(np.hypot(xs[after] - xs[before], ys[after] - ys[before]))
    duration_strength = min(1.0, gap_s / 1.0)
    anchor_strength = min(1.0, min(pre_count, post_count) / 3.0)
    confidence = float(0.5 * duration_strength + 0.5 * anchor_strength)
    return CameraWaveEvent(
        start_s=float(times[start]),
        peak_s=float((times[before] + times[after]) / 2.0),
        end_s=float(times[after]),
        peak_speed=0.0,
        path_length=endpoint_distance,
        position_range=endpoint_distance,
        direction_changes=0,
        confidence=confidence,
        detection_method="visibility_dropout",
    )


def detect_camera_wave(
    time_s: np.ndarray,
    hand_x: np.ndarray,
    hand_y: np.ndarray,
    hand_detected: np.ndarray | None = None,
    *,
    search_seconds: float = 10.0,
    minimum_speed: float = 0.40,
    minimum_duration_s: float = 0.25,
    minimum_path_length: float = 0.30,
    minimum_position_range: float = 0.12,
    bridge_gap_s: float = 0.35,
    settle_s: float = 0.20,
) -> CameraWaveEvent:
    """Find the strongest large hand translation in normalized image space."""
    time_s = np.asarray(time_s, dtype=float)
    hand_x = np.asarray(hand_x, dtype=float)
    hand_y = np.asarray(hand_y, dtype=float)
    detected = (
        np.ones(len(time_s), dtype=bool)
        if hand_detected is None
        else np.asarray(hand_detected, dtype=bool)
    )
    if not (time_s.ndim == hand_x.ndim == hand_y.ndim == detected.ndim == 1):
        raise ValueError("camera wave inputs must be one-dimensional")
    if not (len(time_s) == len(hand_x) == len(hand_y) == len(detected)):
        raise ValueError("camera wave inputs must have the same length")
    if len(time_s) == 0:
        raise WaveNotFoundError("camera recording has no observations")

    dropout_event = _detect_visibility_dropout(
        time_s,
        hand_x,
        hand_y,
        detected,
        search_seconds=search_seconds,
    )

    valid = (
        detected
        & np.isfinite(time_s)
        & np.isfinite(hand_x)
        & np.isfinite(hand_y)
        & ((time_s - time_s[0]) <= search_seconds)
    )
    times = time_s[valid]
    x = hand_x[valid]
    y = hand_y[valid]
    if len(times) < 5:
        if dropout_event is not None:
            return dropout_event
        raise WaveNotFoundError("too few detected-hand frames in the synchronization interval")

    order = np.argsort(times)
    times, x, y = times[order], x[order], y[order]
    delta_t = np.diff(times)
    good_gap = (delta_t > 0) & (delta_t <= 0.25)
    dx = np.diff(x)
    dy = np.diff(y)
    speed = np.zeros(len(times), dtype=float)
    speed[1:] = np.divide(
        np.hypot(dx, dy),
        delta_t,
        out=np.zeros_like(delta_t),
        where=good_gap,
    )
    # A three-result average suppresses landmark jitter without hiding a wave.
    if len(speed) >= 3:
        speed = np.convolve(speed, np.ones(3) / 3.0, mode="same")

    baseline = float(np.median(speed))
    mad = float(np.median(np.abs(speed - baseline)))
    adaptive_threshold = baseline + 6.0 * max(1.4826 * mad, 0.02)
    threshold = max(minimum_speed, adaptive_threshold)
    moving = speed >= threshold
    moving = _fill_short_gaps(moving, times, bridge_gap_s)

    candidates: list[tuple[float, int, int, float, float, int]] = []
    for start, stop in _runs(moving):
        if stop - start < 2 or times[stop - 1] - times[start] < minimum_duration_s:
            continue
        begin = max(0, start - 1)
        local_dx = np.diff(x[begin:stop])
        local_dy = np.diff(y[begin:stop])
        path_length = float(np.sum(np.hypot(local_dx, local_dy)))
        x_range = float(np.ptp(x[begin:stop]))
        y_range = float(np.ptp(y[begin:stop]))
        position_range = max(x_range, y_range)
        dominant_delta = local_dx if x_range >= y_range else local_dy
        local_dt = np.diff(times[begin:stop])
        axis_velocity = np.divide(
            dominant_delta,
            local_dt,
            out=np.zeros_like(dominant_delta),
            where=local_dt > 0,
        )
        changes = _direction_changes(axis_velocity, minimum_speed * 0.35)
        if path_length < minimum_path_length or position_range < minimum_position_range:
            continue
        peak_speed = float(np.max(speed[start:stop]))
        # Reversals strengthen the score but a single forceful sweep is valid.
        score = path_length * peak_speed * (1.0 + min(changes, 3) * 0.2)
        candidates.append((score, start, stop, path_length, position_range, changes))

    if not candidates:
        if dropout_event is not None:
            return dropout_event
        raise WaveNotFoundError(
            "no hand motion met the speed, duration, path-length, and range thresholds "
            f"during the first {search_seconds:g} s"
        )

    _, start, stop, path_length, position_range, changes = max(candidates)
    peak_index = start + int(np.argmax(speed[start:stop]))
    quiet_threshold = max(baseline + 3.0 * max(1.4826 * mad, 0.02), minimum_speed * 0.35)
    end = stop
    for index in range(stop, len(times)):
        quiet_end_time = times[index] + settle_s
        quiet_stop = int(np.searchsorted(times, quiet_end_time, side="left"))
        if quiet_stop > index and np.all(speed[index:quiet_stop] < quiet_threshold):
            end = index
            break

    peak_speed = float(speed[peak_index])
    strength = min(1.0, peak_speed / max(threshold * 2.0, 1e-9))
    geometry = min(1.0, path_length / max(minimum_path_length * 2.0, 1e-9))
    confidence = float((strength + geometry + min(changes, 2) / 2.0) / 3.0)
    return CameraWaveEvent(
        start_s=float(times[max(0, start - 1)]),
        peak_s=float(times[peak_index]),
        end_s=float(times[min(end, len(times) - 1)]),
        peak_speed=peak_speed,
        path_length=path_length,
        position_range=position_range,
        direction_changes=changes,
        confidence=confidence,
        detection_method="landmark_motion",
    )


def read_camera_csv(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        required = {"time_s", "hand_x", "hand_y", "hand_detected"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise ValueError(f"camera CSV must contain {', '.join(sorted(required))}")
        times: list[float] = []
        xs: list[float] = []
        ys: list[float] = []
        detected: list[bool] = []
        for row in reader:
            times.append(float(row["time_s"]))
            xs.append(float(row["hand_x"]) if row["hand_x"] else np.nan)
            ys.append(float(row["hand_y"]) if row["hand_y"] else np.nan)
            detected.append(row["hand_detected"].strip().lower() in {"1", "true", "yes"})
    return np.asarray(times), np.asarray(xs), np.asarray(ys), np.asarray(detected)


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect the initial sync wave in a camera CSV.")
    parser.add_argument("csv", type=Path)
    parser.add_argument("--search-seconds", type=float, default=10.0)
    parser.add_argument("--minimum-speed", type=float, default=0.40)
    args = parser.parse_args()
    try:
        times, xs, ys, detected = read_camera_csv(args.csv)
        event = detect_camera_wave(
            times,
            xs,
            ys,
            detected,
            search_seconds=args.search_seconds,
            minimum_speed=args.minimum_speed,
        )
    except (OSError, ValueError, WaveNotFoundError) as error:
        parser.exit(1, f"Camera wave detection failed: {error}\n")
    print(json.dumps(asdict(event), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
