from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from .hand_model import LABELS, SAMPLE_RATE, WINDOW_SAMPLES


PREDICTION_HOP_SAMPLES = int(0.20 * SAMPLE_RATE)


@dataclass(frozen=True)
class Prediction:
    state_id: int
    confidence: float
    probabilities: np.ndarray

    @property
    def state(self) -> str:
        return LABELS[self.state_id]


class StreamingClassifier:
    def __init__(self, model) -> None:
        self.model = model
        self.buffer = np.zeros(WINDOW_SAMPLES, dtype=np.float64)
        self.write_index = 0
        self.sample_count = 0
        self.recent_probabilities: deque[np.ndarray] = deque(maxlen=3)
        self.current_state_id: int | None = None

    def reset(self) -> None:
        self.buffer.fill(0.0)
        self.write_index = 0
        self.sample_count = 0
        self.recent_probabilities.clear()
        self.current_state_id = None

    def push_sample(self, sample: float) -> Prediction | None:
        self.buffer[self.write_index] = sample
        self.write_index = (self.write_index + 1) % len(self.buffer)
        self.sample_count += 1
        if self.sample_count < len(self.buffer):
            return None
        if (self.sample_count - len(self.buffer)) % PREDICTION_HOP_SAMPLES:
            return None
        window = np.concatenate((self.buffer[self.write_index:], self.buffer[:self.write_index]))
        self.recent_probabilities.append(self.model.predict_proba(window))
        probabilities = np.mean(self.recent_probabilities, axis=0)
        stone_probability = float(probabilities[1])
        if self.current_state_id is None:
            self.current_state_id = int(stone_probability >= 0.5)
        elif self.current_state_id == 0 and stone_probability >= 0.60:
            self.current_state_id = 1
        elif self.current_state_id == 1 and stone_probability <= 0.40:
            self.current_state_id = 0
        return Prediction(
            self.current_state_id,
            float(probabilities[self.current_state_id]),
            probabilities.copy(),
        )
