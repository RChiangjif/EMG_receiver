from __future__ import annotations

from collections import deque
from threading import Lock

import numpy as np
from scipy.signal import butter, filtfilt

from .models import AccBatch, ExgBatch


ADC_FULL_SCALE_VOLTS = 4.5 / 24


class WaveformService:
    """Maintain a display-only rolling window independent of recording."""

    def __init__(
        self,
        *,
        sample_rate: int = 250,
        window_seconds: int = 10,
        channel_indices: tuple[int, ...] = (0,),
        apply_filter: bool = True,
        filter_low_hz: float = 0.5,
        filter_high_hz: float = 40.0,
    ) -> None:
        if sample_rate <= 0 or window_seconds <= 0:
            raise ValueError("sample rate and window must be positive")
        self._validate_channel_indices(channel_indices)
        if apply_filter:
            self._validate_filter_range(
                filter_low_hz,
                filter_high_hz,
                sample_rate=sample_rate,
            )
        self.sample_rate = sample_rate
        self.window_seconds = window_seconds
        self.capacity = sample_rate * window_seconds
        self.channel_indices = channel_indices
        self.apply_filter = apply_filter
        self.filter_low_hz = float(filter_low_hz)
        self.filter_high_hz = float(filter_high_hz)
        self.received_samples = 0
        self._buffers = {index: deque(maxlen=self.capacity) for index in range(4)}
        self.acc_sample_rate = 50
        self.acc_capacity = self.acc_sample_rate * window_seconds
        self.acc_received_samples = 0
        self._acc_buffers = {
            index: deque(maxlen=self.acc_capacity) for index in range(3)
        }
        self._markers: list[tuple[str, int]] = []
        self._lock = Lock()

    @property
    def ready(self) -> bool:
        return self.received_samples >= self.capacity

    def reset(self) -> None:
        with self._lock:
            for values in self._buffers.values():
                values.clear()
            for values in self._acc_buffers.values():
                values.clear()
            self.received_samples = 0
            self.acc_received_samples = 0
            self._markers.clear()

    def set_channel_indices(self, channel_indices: tuple[int, ...]) -> None:
        self._validate_channel_indices(channel_indices)
        with self._lock:
            self.channel_indices = tuple(channel_indices)

    def set_filter_range(self, low_hz: float, high_hz: float) -> None:
        self._validate_filter_range(low_hz, high_hz, sample_rate=self.sample_rate)
        with self._lock:
            self.filter_low_hz = float(low_hz)
            self.filter_high_hz = float(high_hz)

    def append(self, batch: ExgBatch) -> int:
        with self._lock:
            previous_received = self.received_samples
            # Channel selection controls display and recording only.  Keep all
            # four rolling buffers live so toggling a channel cannot disturb
            # the other plots and a re-enabled channel appears immediately.
            for index in range(4):
                self._buffers[index].extend(float(value) for value in batch.channels[index])
            self.received_samples += batch.sample_count
            if previous_received < self.capacity <= self.received_samples:
                self._markers.append(("calibrated", self.capacity - 1))
            return previous_received

    def append_acc(self, batch: AccBatch) -> int:
        with self._lock:
            previous_received = self.acc_received_samples
            for index in range(3):
                self._acc_buffers[index].extend(
                    int(value) for value in batch.axes[index]
                )
            self.acc_received_samples += batch.sample_count
            return previous_received

    def add_marker(self, kind: str) -> None:
        if not kind:
            raise ValueError("marker kind must not be empty")
        with self._lock:
            sample_index = max(self.received_samples - 1, 0)
            self._markers.append((kind, sample_index))

    def metadata(self) -> dict:
        """Return small control-plane state without waveform sample arrays."""
        with self._lock:
            received = self.received_samples
            acc_received = self.acc_received_samples
            enabled = self.channel_indices
            arrays = {
                index: np.asarray(self._buffers[index], dtype=np.float64)
                for index in enabled
            }
            first_sample = max(0, received - self.capacity)
            markers = [
                {"kind": kind, "sample_index": sample_index}
                for kind, sample_index in self._markers
                if first_sample <= sample_index < received
            ]
        return {
            "ready": received >= self.capacity,
            "received_samples": received,
            "enabled_channels": list(enabled),
            "markers": markers,
            "saturated_channels": [
                f"CH{index + 1}"
                for index in enabled
                if self._is_saturated(arrays[index])
            ],
            "acceleration": {
                "available": acc_received > 0,
                "received_samples": acc_received,
            },
        }

    def snapshot(self, max_points: int = 2500) -> dict:
        if max_points <= 1:
            raise ValueError("max_points must exceed one")
        with self._lock:
            arrays = {
                index: np.asarray(values, dtype=np.float64)
                for index, values in self._buffers.items()
            }
            acc_arrays = {
                index: np.asarray(values, dtype=np.int16)
                for index, values in self._acc_buffers.items()
            }
            acc_received = self.acc_received_samples
            received = self.received_samples
            markers = tuple(self._markers)
            enabled = self.channel_indices
            filter_range = (self.filter_low_hz, self.filter_high_hz)
        count = min(received, self.capacity)
        if count == 0:
            return {
                "ready": False,
                "received_samples": received,
                "time_s": [],
                "channels": {f"CH{index + 1}": [] for index in range(4)},
                "markers": [],
                "saturated_channels": [],
                "acceleration": self._acc_snapshot(acc_arrays, acc_received),
            }
        processed = {
            index: self._display_values(values, *filter_range)
            for index, values in arrays.items()
            if index in enabled
        }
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
                f"CH{index + 1}": self._downsample_channel(
                    processed.get(index), max_points
                )
                for index in range(4)
            },
            "markers": [
                {
                    "kind": kind,
                    "time_s": (sample_index - latest_sample) / self.sample_rate,
                }
                for kind, sample_index in markers
                if first_sample <= sample_index <= latest_sample
            ],
            "saturated_channels": [
                f"CH{index + 1}"
                for index in enabled
                if self._is_saturated(arrays[index])
            ],
            "acceleration": self._acc_snapshot(acc_arrays, acc_received),
        }

    def _acc_snapshot(
        self, arrays: dict[int, np.ndarray], received: int
    ) -> dict:
        count = min(received, self.acc_capacity)
        if count == 0:
            return {
                "available": False,
                "received_samples": received,
                "time_s": [],
                "axes": {"X": [], "Y": [], "Z": []},
            }
        time_s = (
            (np.arange(count, dtype=float) - (count - 1)) / self.acc_sample_rate
        ).tolist()
        return {
            "available": True,
            "received_samples": received,
            "time_s": time_s,
            "axes": {
                name: arrays[index].astype(int).tolist()
                for index, name in enumerate(("X", "Y", "Z"))
            },
        }

    @staticmethod
    def _is_saturated(values: np.ndarray) -> bool:
        if len(values) < 2:
            return False
        at_rail = np.abs(values) >= ADC_FULL_SCALE_VOLTS * 0.999
        return bool(np.count_nonzero(at_rail) / len(values) >= 0.95)

    def _display_values(
        self,
        values: np.ndarray,
        low_hz: float,
        high_hz: float,
    ) -> np.ndarray:
        if not self.apply_filter or len(values) < self.capacity:
            return values
        nyquist = 0.5 * self.sample_rate
        coefficients = butter(
            4,
            [low_hz / nyquist, high_hz / nyquist],
            btype="band",
        )
        filtered = filtfilt(*coefficients, values)
        return filtered - np.mean(filtered)

    @staticmethod
    def _downsample_channel(values: np.ndarray | None, max_points: int) -> list[float]:
        if values is None or len(values) == 0:
            return []
        if len(values) > max_points:
            positions = np.linspace(0, len(values) - 1, max_points, dtype=int)
            values = values[positions]
        return values.tolist()

    @staticmethod
    def _validate_channel_indices(channel_indices: tuple[int, ...]) -> None:
        if (
            len(set(channel_indices)) != len(channel_indices)
            or any(type(index) is not int or index not in range(4) for index in channel_indices)
        ):
            raise ValueError("channel indices must be unique values from 0 to 3")

    @staticmethod
    def _validate_filter_range(
        low_hz: float,
        high_hz: float,
        *,
        sample_rate: int,
    ) -> None:
        if (
            type(low_hz) not in (int, float)
            or type(high_hz) not in (int, float)
            or not np.isfinite(low_hz)
            or not np.isfinite(high_hz)
            or low_hz <= 0
            or high_hz <= low_hz
            or high_hz >= sample_rate / 2
        ):
            raise ValueError(
                f"display filter must satisfy 0 < low_hz < high_hz < {sample_rate / 2:g}"
            )
