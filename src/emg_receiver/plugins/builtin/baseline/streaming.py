from __future__ import annotations

from collections import deque
import math


SAMPLE_RATE = 250
WINDOW_SAMPLES = 25
CH2_THRESHOLD_MV = 0.15
CH3_THRESHOLD_MV = 0.25


class BaselineClassifier:
    """Trailing 0.1 s CH2/CH3 RMS; input samples are in volts."""

    def __init__(self) -> None:
        self._window: deque[tuple[float, float]] = deque(maxlen=WINDOW_SAMPLES)

    def reset(self) -> None:
        self._window.clear()

    def push_sample(self, ch2: float, ch3: float) -> dict | None:
        self._window.append((float(ch2), float(ch3)))
        if len(self._window) < WINDOW_SAMPLES:
            return None
        ch2_rms_mv, ch3_rms_mv = (
            math.hypot(*values) / math.sqrt(WINDOW_SAMPLES) * 1000
            for values in zip(*self._window)
        )
        return {
            "state": "STANDING" if ch2_rms_mv > CH2_THRESHOLD_MV and ch3_rms_mv > CH3_THRESHOLD_MV else "SITTING",
            "ch2_rms_mv": ch2_rms_mv,
            "ch3_rms_mv": ch3_rms_mv,
        }
