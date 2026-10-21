from __future__ import annotations

import csv
from dataclasses import dataclass, replace
import math
from pathlib import Path
from typing import Iterable, Mapping

from emg_receiver.body_labels import (
    BEND_KNEE_TO_STAND, DEFAULT_LABEL_MODE, BEND_KNEE, SITTING, STANDING, UNKNOWN,
    STANDING_KNEE_ANGLE_DEGREES, bent_knee_state, body_state_from_knee_angle,
)
from emg_receiver.recording.sit_to_stand import BendKneeToStandingDetector, SitToStandDetector


SECOND_NS = 1_000_000_000
KNEE_STANDING_DEGREES = STANDING_KNEE_ANGLE_DEGREES

_LANDMARKS = (11, 12, 23, 24, 25, 26, 27, 28)


@dataclass(frozen=True)
class PoseObservation:
    timestamp_ns: int
    state: str
    knee_angle: float | None
    hip_angle: float | None


@dataclass(frozen=True)
class LabelResult:
    valid_transition_ns: tuple[int, ...]
    rejected_transition_ns: tuple[int, ...]
    rise_timestamps_ns: tuple[int, ...]
    posture_change_ns: tuple[int, ...]
    invalid_intervals_ns: tuple[tuple[int, int], ...]


def recorded_label_transitions(observations: Iterable[PoseObservation], label_mode: str) -> list[tuple[int, int]]:
    detector = BendKneeToStandingDetector() if label_mode == BEND_KNEE_TO_STAND else SitToStandDetector()
    events = []
    for observation in observations:
        onset = detector.observe(observation.timestamp_ns, observation.state, observation.hip_angle)
        if onset is not None:
            events.append((onset, observation.timestamp_ns))
    return events


def apply_label_deletions(labels: LabelResult, manifest: dict) -> LabelResult:
    deleted = manifest.get("deleted_labels", [])
    if not deleted:
        return labels
    transitions = {int(item["transition_ns"]) for item in deleted if item["transition_ns"] is not None}
    onsets = {int(item["timestamp_ns"]) for item in deleted if item["transition_ns"] is None}
    remaining = [
        (transition, onset) for transition, onset in zip(labels.valid_transition_ns, labels.rise_timestamps_ns)
        if transition not in transitions and onset not in onsets
    ]
    return replace(
        labels,
        valid_transition_ns=tuple(transition for transition, _ in remaining),
        rise_timestamps_ns=tuple(onset for _, onset in remaining),
    )


def _angle_degrees(a, vertex, c) -> float:
    left = tuple(a[index] - vertex[index] for index in range(3))
    right = tuple(c[index] - vertex[index] for index in range(3))
    denominator = math.sqrt(sum(value * value for value in left)) * math.sqrt(
        sum(value * value for value in right)
    )
    cosine = min(
        1.0,
        max(-1.0, sum(x * y for x, y in zip(left, right)) / denominator),
    )
    return math.degrees(math.acos(cosine))


def _point(row: Mapping[str, str | None], index: int) -> tuple[float, float, float]:
    return tuple(float(row[f"world_{index}_{axis}"]) for axis in ("x", "y", "z"))


def observation_from_row(row: Mapping[str, str | None], label_mode: str = DEFAULT_LABEL_MODE) -> PoseObservation:
    timestamp_ns = int(row["timestamp_ns"])
    if any(row.get(f"world_{index}_{axis}") in (None, "") for index in _LANDMARKS for axis in ("x", "y", "z")):
        return PoseObservation(timestamp_ns, UNKNOWN, None, None)

    points = {index: _point(row, index) for index in _LANDMARKS}
    knee_angles = tuple(
        _angle_degrees(points[hip], points[knee], points[ankle])
        for hip, knee, ankle in ((23, 25, 27), (24, 26, 28))
    )
    knee_angle = sum(knee_angles) / 2.0
    hip_angle = sum(
        _angle_degrees(points[shoulder], points[hip], points[knee])
        for shoulder, hip, knee in ((11, 23, 25), (12, 24, 26))
    ) / 2.0
    state = body_state_from_knee_angle(knee_angle)
    if label_mode == BEND_KNEE_TO_STAND:
        state, knee_angle = bent_knee_state(*knee_angles)
    return PoseObservation(timestamp_ns, state, knee_angle, hip_angle)


def read_pose_observations(path: str | Path, label_mode: str = DEFAULT_LABEL_MODE) -> tuple[PoseObservation, ...]:
    with Path(path).open(newline="", encoding="utf-8") as source:
        return tuple(observation_from_row(row, label_mode) for row in csv.DictReader(source))


def merge_intervals(
    intervals: Iterable[tuple[int, int]],
) -> tuple[tuple[int, int], ...]:
    merged: list[list[int]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return tuple((start, end) for start, end in merged)


def derive_rise_labels(
    observations: Iterable[PoseObservation],
    label_mode: str = DEFAULT_LABEL_MODE,
) -> LabelResult:
    values = tuple(observations)
    if label_mode == BEND_KNEE_TO_STAND:
        events = recorded_label_transitions(values, label_mode)
        changes = tuple(
            right.timestamp_ns for left, right in zip(values, values[1:])
            if {left.state, right.state} == {BEND_KNEE, STANDING}
        )
        return LabelResult(
            tuple(transition for _, transition in events), (),
            tuple(onset for onset, _ in events), changes, (),
        )
    posture_changes = tuple(
        right.timestamp_ns
        for left, right in zip(values, values[1:])
        if {left.state, right.state} == {SITTING, STANDING}
    )
    valid: list[int] = []
    rejected: list[int] = []
    rises: list[int] = []

    for index in range(1, len(values)):
        if values[index - 1].state != SITTING or values[index].state != STANDING:
            continue
        transition_ns = values[index].timestamp_ns
        left = index - 1
        while left > 0 and values[left - 1].state == SITTING:
            left -= 1
        right = index
        while right + 1 < len(values) and values[right + 1].state == STANDING:
            right += 1
        sitting_ns = transition_ns - values[left].timestamp_ns
        standing_ns = values[right].timestamp_ns - transition_ns
        if sitting_ns < SECOND_NS or standing_ns < SECOND_NS:
            rejected.append(transition_ns)
            continue
        valid.append(transition_ns)
        candidates = [
            observation
            for observation in values
            if transition_ns - SECOND_NS <= observation.timestamp_ns <= transition_ns
            and observation.hip_angle is not None
        ]
        onset = min(candidates, key=lambda item: (item.hip_angle, item.timestamp_ns))
        rises.append(onset.timestamp_ns)

    invalid_intervals = merge_intervals(
        (timestamp - SECOND_NS, timestamp + SECOND_NS)
        for timestamp in rejected
    )
    return LabelResult(
        valid_transition_ns=tuple(valid),
        rejected_transition_ns=tuple(rejected),
        rise_timestamps_ns=tuple(rises),
        posture_change_ns=posture_changes,
        invalid_intervals_ns=invalid_intervals,
    )
