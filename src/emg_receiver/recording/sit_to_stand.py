from __future__ import annotations

from collections import deque
import csv
import os
from pathlib import Path
from typing import Iterable


RISE_LOOKBACK_NS = 700_000_000


class SitToStandDetector:
    def __init__(self) -> None:
        self._hip_angles: deque[tuple[int, float]] = deque()
        self._previous_state: str | None = None

    def observe(
        self,
        timestamp_ns: int,
        state: str,
        hip_angle: float | None,
    ) -> int | None:
        while self._hip_angles and self._hip_angles[0][0] < timestamp_ns - RISE_LOOKBACK_NS:
            self._hip_angles.popleft()
        if hip_angle is not None:
            self._hip_angles.append((timestamp_ns, hip_angle))
        onset_ns = None
        if self._previous_state == "SITTING" and state == "STANDING" and self._hip_angles:
            onset_ns = min(self._hip_angles, key=lambda item: (item[1], item[0]))[0]
        self._previous_state = state
        return onset_ns


def write_rise_timestamps_csv(path: Path, timestamps_ns: Iterable[int]) -> None:
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    with temporary_path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(["timestamp_ns"])
        writer.writerows((timestamp_ns,) for timestamp_ns in timestamps_ns)
    os.replace(temporary_path, path)
