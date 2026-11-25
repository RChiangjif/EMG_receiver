from __future__ import annotations

from collections import deque
import csv
import os
from pathlib import Path
from typing import Iterable

from emg_receiver.body_labels import BEND_KNEE, SITTING, STANDING, RISE_LOOKBACK_NS


class SitToStandDetector:
    """Onset = frame with the smallest onset angle within the lookback before STANDING."""

    _from_state = SITTING
    _uses_knee_angle = False

    def __init__(self) -> None:
        self._angles: deque[tuple[int, float]] = deque()
        self._previous_state: str | None = None

    def observe(
        self,
        timestamp_ns: int,
        state: str,
        hip_angle: float | None,
        knee_angle: float | None = None,
    ) -> int | None:
        angle = knee_angle if self._uses_knee_angle else hip_angle
        while self._angles and self._angles[0][0] < timestamp_ns - RISE_LOOKBACK_NS:
            self._angles.popleft()
        if angle is not None:
            self._angles.append((timestamp_ns, angle))
        onset_ns = None
        if self._previous_state == self._from_state and state == STANDING and self._angles:
            onset_ns = min(self._angles, key=lambda item: (item[1], item[0]))[0]
        self._previous_state = state
        return onset_ns


class BendKneeToStandingDetector(SitToStandDetector):
    """Stairs step-up: the most bent knee (smaller of left/right) before standing."""

    _from_state = BEND_KNEE
    _uses_knee_angle = True


def write_rise_timestamps_csv(path: Path, timestamps_ns: Iterable[int]) -> None:
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    with temporary_path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(["timestamp_ns"])
        writer.writerows((timestamp_ns,) for timestamp_ns in timestamps_ns)
    os.replace(temporary_path, path)
