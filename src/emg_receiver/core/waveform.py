from __future__ import annotations

from collections import deque
from threading import Lock

import numpy as np
from scipy.signal import butter, filtfilt

from .models import ExgBatch


class WaveformService:
    """Maintain a display-only rolling window independent of recording."""

    def __init__(
        self,
        *,
        sample_rate: int = 250,
        window_seconds: int = 10,
        channel_indices: tuple[int, ...] = (0,),
        apply_filter: bool = True,
    ) -> None:
        if sample_rate <= 0 or window_seconds <= 0:
            raise ValueError("sample rate and window must be positive")
        if not channel_indices or any(index not in range(4) for index in channel_indices):
            raise ValueError("channel indices must contain values from 0 to 3")
        self.sample_rate = sample_rate
        self.window_seconds = window_seconds
        self.capacity = sample_rate * window_seconds
        self.channel_indices = channel_indices
        self.apply_filter = apply_filter
        self.received_samples = 0
        self._buffers = {
            index: deque(maxlen=self.capacity) for index in channel_indices
        }
        self._markers: list[tuple[str, int]] = []
        self._lock = Lock()

    @property
    def ready(self) -> bool:
        return self.received_samples >= self.capacity

    def append(self, batch: ExgBatch) -> None:
        with self._lock:
            previous_received = self.received_samples
            for index in self.channel_indices:
                self._buffers[index].extend(float(value) for value in batch.channels[index])
            self.received_samples += batch.sample_count
            if previous_received < self.capacity <= self.received_samples:
                self._markers.append(("calibrated", self.capacity - 1))

    def add_marker(self, kind: str) -> None:
        if not kind:
            raise ValueError("marker kind must not be empty")
        with self._lock:
            sample_index = max(self.received_samples - 1, 0)
            self._markers.append((kind, sample_index))

    def snapshot(self, max_points: int = 1000) -> dict:
        if max_points <= 1:
            raise ValueError("max_points must exceed one")
        with self._lock:
            arrays = {
                index: np.asarray(values, dtype=np.float64)
                for index, values in self._buffers.items()
            }
            received = self.received_samples
            markers = tuple(self._markers)
        count = max((len(values) for values in arrays.values()), default=0)
        if count == 0:
            return {
                "ready": False,
                "received_samples": received,
                "time_s": [],
                "channels": {f"CH{index + 1}": [] for index in self.channel_indices},
                "markers": [],
            }
        processed = {index: self._display_values(values) for index, values in arrays.items()}
        if count > max_points:
            positions = np.linspace(0, count - 1, max_points, dtype=int)
        else:
            positions = np.arange(count)
        full_time = (np.arange(count, dtype=float) - (count - 1)) / self.sample_rate
        first_sample = received - count
        latest_sample = received - 1
        return {
            "ready": received >= self.capacity,
            "received_samples": received,
            "time_s": full_time[positions].tolist(),
            "channels": {
                f"CH{index + 1}": values[positions].tolist()
                for index, values in processed.items()
            },
            "markers": [
                {
                    "kind": kind,
                    "time_s": (sample_index - latest_sample) / self.sample_rate,
                }
                for kind, sample_index in markers
                if first_sample <= sample_index <= latest_sample
            ],
        }

    def _display_values(self, values: np.ndarray) -> np.ndarray:
        if not self.apply_filter or len(values) < self.capacity:
            return values
        nyquist = 0.5 * self.sample_rate
        if nyquist <= 40:
            return values
        coefficients = butter(4, [0.5 / nyquist, 40.0 / nyquist], btype="band")
        filtered = filtfilt(*coefficients, values)
        return filtered - np.mean(filtered)
