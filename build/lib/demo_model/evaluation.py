from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .models import DEFAULT_COOLDOWN_NS
from .dataset import PREDICTION_HORIZON_NS


@dataclass(frozen=True)
class PredictionSeries:
    session_id: str
    timestamps_ns: np.ndarray
    rising_probabilities: np.ndarray
    rise_timestamps_ns: tuple[int, ...]
    duration_ns: int
    is_walking: bool


@dataclass(frozen=True)
class ThresholdedPredictionSeries:
    series: PredictionSeries
    threshold: float


@dataclass(frozen=True)
class EventScore:
    true_positive: int
    false_positive: int
    false_negative: int

    @property
    def precision(self) -> float:
        total = self.true_positive + self.false_positive
        return self.true_positive / total if total else 0.0

    @property
    def recall(self) -> float:
        total = self.true_positive + self.false_negative
        return self.true_positive / total if total else 0.0

    @property
    def f1(self) -> float:
        total = self.precision + self.recall
        return 2.0 * self.precision * self.recall / total if total else 0.0


@dataclass(frozen=True)
class OuterFold:
    held_out_session_id: str
    training_session_ids: tuple[str, ...]


def outer_holdouts(session_ids) -> tuple[OuterFold, ...]:
    values = tuple(session_ids)
    return tuple(
        OuterFold(held_out, tuple(value for value in values if value != held_out))
        for held_out in values
    )


def detect_triggers(
    timestamps_ns: np.ndarray,
    rising_probabilities: np.ndarray,
    threshold: float,
    *,
    cooldown_ns: int = DEFAULT_COOLDOWN_NS,
) -> np.ndarray:
    triggers: list[int] = []
    last_trigger: int | None = None
    for timestamp, probability in zip(timestamps_ns, rising_probabilities):
        timestamp = int(timestamp)
        if probability < threshold:
            continue
        if last_trigger is None or timestamp - last_trigger >= cooldown_ns:
            triggers.append(timestamp)
            last_trigger = timestamp
    return np.asarray(triggers, dtype=np.int64)


def score_predictions(trigger_timestamps_ns, rise_timestamps_ns) -> EventScore:
    unmatched = list(sorted(int(value) for value in rise_timestamps_ns))
    true_positive = 0
    false_positive = 0
    for trigger in sorted(int(value) for value in trigger_timestamps_ns):
        match = next(
            (
                index
                for index, event in enumerate(unmatched)
                if trigger < event <= trigger + PREDICTION_HORIZON_NS
            ),
            None,
        )
        if match is None:
            false_positive += 1
        else:
            true_positive += 1
            unmatched.pop(match)
    return EventScore(true_positive, false_positive, len(unmatched))


def aggregate_score(series, threshold: float) -> EventScore:
    true_positive = false_positive = false_negative = 0
    for item in series:
        triggers = detect_triggers(
            item.timestamps_ns,
            item.rising_probabilities,
            threshold,
        )
        score = score_predictions(triggers, item.rise_timestamps_ns)
        true_positive += score.true_positive
        false_positive += score.false_positive
        false_negative += score.false_negative
    return EventScore(true_positive, false_positive, false_negative)


def aggregate_thresholded_score(series) -> EventScore:
    true_positive = false_positive = false_negative = 0
    for item in series:
        triggers = detect_triggers(
            item.series.timestamps_ns,
            item.series.rising_probabilities,
            item.threshold,
        )
        score = score_predictions(triggers, item.series.rise_timestamps_ns)
        true_positive += score.true_positive
        false_positive += score.false_positive
        false_negative += score.false_negative
    return EventScore(true_positive, false_positive, false_negative)


def select_threshold(series) -> float:
    items = tuple(series)
    if not any(len(item.rising_probabilities) for item in items):
        return 0.5
    candidates = tuple(step / 20 for step in range(1, 20))
    scored = [
        (aggregate_score(items, threshold), threshold)
        for threshold in candidates
    ]
    return float(max(
        scored,
        key=lambda item: (item[0].f1, item[0].precision, item[1]),
    )[1])


def select_best_architecture(metrics: dict[str, dict[str, float | int]]) -> str:
    return min(
        metrics,
        key=lambda architecture: (
            -float(metrics[architecture]["event_f1"]),
            int(metrics[architecture]["parameter_count"]),
            int(metrics[architecture]["npz_bytes"]),
            float(metrics[architecture]["p95_ms"]),
            architecture,
        ),
    )
