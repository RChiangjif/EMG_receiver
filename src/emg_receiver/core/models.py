from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class ExgBatch:
    """Four EXG channels on expanded device ticks or legacy sample indices."""

    sensor_ticks: np.ndarray
    counters: np.ndarray
    channels: np.ndarray
    received_perf_ns: int

    def __post_init__(self) -> None:
        ticks = np.asarray(self.sensor_ticks)
        counters = np.asarray(self.counters)
        channels = np.asarray(self.channels)
        if ticks.ndim != 1 or counters.ndim != 1 or channels.ndim != 2:
            raise ValueError("EXG batch arrays have invalid dimensions")
        sample_count = len(ticks)
        if len(counters) != sample_count or channels.shape[1] != sample_count:
            raise ValueError("EXG batch sample count does not match")
        if channels.shape[0] != 4:
            raise ValueError("EXG batch must contain four channels")
        if sample_count == 0:
            raise ValueError("EXG batch must contain at least one sample")
        if self.received_perf_ns < 0:
            raise ValueError("received_perf_ns must be non-negative")

    @property
    def sample_count(self) -> int:
        return int(self.channels.shape[1])

    @property
    def channel_count(self) -> int:
        return int(self.channels.shape[0])


@dataclass(frozen=True)
class AccBatch:
    """One legacy firmware accelerometer packet (X/Y/Z, in sensor LSB)."""

    axes: np.ndarray
    received_perf_ns: int

    def __post_init__(self) -> None:
        axes = np.asarray(self.axes)
        if axes.ndim != 2 or axes.shape[0] != 3 or axes.shape[1] == 0:
            raise ValueError("ACC batch must contain three non-empty axes")
        if self.received_perf_ns < 0:
            raise ValueError("received_perf_ns must be non-negative")

    @property
    def sample_count(self) -> int:
        return int(self.axes.shape[1])


@dataclass(frozen=True)
class IndexedExgBatch:
    """An EXG batch positioned on the receiver's absolute sample timeline."""

    first_sample_index: int
    batch: ExgBatch
    first_timestamp_ns: int = 0
    # Host epoch time at which this batch arrived, on the same clock as
    # first_timestamp_ns, so the browser can place it by its own delay.
    host_arrival_ns: int = 0


@dataclass(frozen=True)
class IndexedAccBatch:
    """An ACC batch positioned on its independent absolute sample timeline."""

    first_sample_index: int
    batch: AccBatch
    first_timestamp_ns: int = 0
