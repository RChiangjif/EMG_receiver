from __future__ import annotations

import struct

import numpy as np
from scipy.signal import butter, sosfilt, sosfilt_zi

from emg_receiver.core.models import IndexedAccBatch, IndexedExgBatch


MAGIC = b"EWV1"
EXG_KIND = 1
ACC_KIND = 2
HEADER = struct.Struct("<4sBBHIHHQQ")
UINT16_MAX = (1 << 16) - 1
UINT32_MAX = (1 << 32) - 1
UINT64_MAX = (1 << 64) - 1


def _validate_common(
    *,
    sample_count: int,
    sequence: int,
    sample_rate: int,
    first_sample_index: int,
    first_timestamp_ns: int,
) -> None:
    if not 0 < sample_count <= UINT16_MAX:
        raise ValueError("sample count must fit uint16 and be nonzero")
    if not 0 <= sequence <= UINT32_MAX:
        raise ValueError("sequence must fit uint32")
    if not 0 < sample_rate <= UINT16_MAX:
        raise ValueError("sample rate must fit uint16 and be nonzero")
    if not 0 <= first_sample_index <= UINT64_MAX:
        raise ValueError("first sample index must fit uint64")
    if not 0 <= first_timestamp_ns <= UINT64_MAX:
        raise ValueError("first timestamp must fit uint64")


def _validate_channels(channel_indices: tuple[int, ...]) -> None:
    if (
        not channel_indices
        or tuple(sorted(channel_indices)) != channel_indices
        or len(set(channel_indices)) != len(channel_indices)
        or any(type(index) is not int or index not in range(4) for index in channel_indices)
    ):
        raise ValueError("channel indices must be unique ascending values from 0 to 3")


def encode_exg_frame(
    values: np.ndarray,
    *,
    channel_indices: tuple[int, ...],
    sequence: int,
    sample_rate: int,
    first_sample_index: int,
    first_timestamp_ns: int = 0,
) -> bytes:
    _validate_channels(channel_indices)
    array = np.asarray(values)
    if array.ndim != 2 or array.shape[0] != len(channel_indices):
        raise ValueError("EXG payload shape must match selected channels")
    sample_count = int(array.shape[1])
    _validate_common(
        sample_count=sample_count,
        sequence=sequence,
        sample_rate=sample_rate,
        first_sample_index=first_sample_index,
        first_timestamp_ns=first_timestamp_ns,
    )
    channel_mask = sum(1 << index for index in channel_indices)
    header = HEADER.pack(
        MAGIC,
        EXG_KIND,
        channel_mask,
        sample_count,
        sequence,
        sample_rate,
        0,
        first_sample_index,
        first_timestamp_ns,
    )
    payload = np.ascontiguousarray(array, dtype="<f4").tobytes(order="C")
    return header + payload


def encode_acc_frame(
    axes: np.ndarray,
    *,
    sequence: int,
    sample_rate: int,
    first_sample_index: int,
    first_timestamp_ns: int = 0,
) -> bytes:
    array = np.asarray(axes)
    if array.ndim != 2 or array.shape[0] != 3:
        raise ValueError("ACC payload shape must be 3 by sample count")
    sample_count = int(array.shape[1])
    _validate_common(
        sample_count=sample_count,
        sequence=sequence,
        sample_rate=sample_rate,
        first_sample_index=first_sample_index,
        first_timestamp_ns=first_timestamp_ns,
    )
    if not np.issubdtype(array.dtype, np.integer):
        raise ValueError("ACC payload must contain integer samples")
    if np.any(array < np.iinfo(np.int16).min) or np.any(array > np.iinfo(np.int16).max):
        raise ValueError("ACC payload values must fit int16")
    header = HEADER.pack(
        MAGIC,
        ACC_KIND,
        0,
        sample_count,
        sequence,
        sample_rate,
        0,
        first_sample_index,
        first_timestamp_ns,
    )
    payload = np.ascontiguousarray(array, dtype="<i2").tobytes(order="C")
    return header + payload


class LivePreviewFilter:
    """Incremental display-only bandpass with independent channel state."""

    def __init__(
        self,
        *,
        sample_rate: int,
        channel_count: int,
        low_hz: float,
        high_hz: float,
    ) -> None:
        if channel_count <= 0:
            raise ValueError("channel count must be positive")
        self.sample_rate = sample_rate
        self.channel_count = channel_count
        self.low_hz = float(low_hz)
        self.high_hz = float(high_hz)
        self.sos = self._coefficients()
        self.reset()

    def _coefficients(self) -> np.ndarray:
        if (
            self.sample_rate <= 0
            or not np.isfinite(self.low_hz)
            or not np.isfinite(self.high_hz)
            or not 0 < self.low_hz < self.high_hz < self.sample_rate / 2
        ):
            raise ValueError("display filter range is invalid")
        return butter(
            4,
            [self.low_hz, self.high_hz],
            btype="bandpass",
            fs=self.sample_rate,
            output="sos",
        )

    def reset(self) -> None:
        self._state: np.ndarray | None = None

    def reconfigure(self, *, low_hz: float, high_hz: float) -> None:
        self.low_hz = float(low_hz)
        self.high_hz = float(high_hz)
        self.sos = self._coefficients()
        self.reset()

    def process(self, values: np.ndarray) -> np.ndarray:
        array = np.asarray(values, dtype=np.float64)
        if array.ndim != 2 or array.shape[0] != self.channel_count:
            raise ValueError("filter input shape does not match channel count")
        if self._state is None:
            steady_state = sosfilt_zi(self.sos)
            self._state = np.stack([
                steady_state * array[index, 0]
                for index in range(self.channel_count)
            ])
        output = np.empty_like(array)
        for index in range(self.channel_count):
            output[index], self._state[index] = sosfilt(
                self.sos,
                array[index],
                zi=self._state[index],
            )
        return output


class LiveWaveformEncoder:
    """Connection-local filter and binary protocol state."""

    def __init__(
        self,
        *,
        sample_rate: int,
        acc_sample_rate: int,
        channel_indices: tuple[int, ...],
        apply_filter: bool,
        low_hz: float,
        high_hz: float,
        window_seconds: int = 5,
    ) -> None:
        normalized_channels = tuple(sorted(channel_indices))
        if normalized_channels:
            _validate_channels(normalized_channels)
        if window_seconds <= 0:
            raise ValueError("window seconds must be positive")
        self.sample_rate = sample_rate
        self.acc_sample_rate = acc_sample_rate
        self.channel_indices = normalized_channels
        self.apply_filter = bool(apply_filter)
        self.low_hz = float(low_hz)
        self.high_hz = float(high_hz)
        self.window_seconds = window_seconds
        self.sequence = 0
        self._filter = (
            LivePreviewFilter(
                sample_rate=sample_rate,
                channel_count=len(normalized_channels),
                low_hz=low_hz,
                high_hz=high_hz,
            )
            if self.apply_filter and normalized_channels
            else None
        )

    def hello(self, *, reset: bool = False) -> dict:
        return {
            "type": "reset" if reset else "hello",
            "protocol": MAGIC.decode("ascii"),
            "version": 1,
            "exg_sample_rate": self.sample_rate,
            "acc_sample_rate": self.acc_sample_rate,
            "channels": list(self.channel_indices),
            "channel_mask": sum(1 << index for index in self.channel_indices),
            "window_seconds": self.window_seconds,
            "capacities": {
                "exg": self.sample_rate * self.window_seconds,
                "acc": self.acc_sample_rate * self.window_seconds,
            },
            "filter": {
                "enabled": self.apply_filter,
                "low_hz": self.low_hz,
                "high_hz": self.high_hz,
            },
        }

    def _take_sequence(self) -> int:
        sequence = self.sequence
        self.sequence = (sequence + 1) & UINT32_MAX
        return sequence

    def encode_exg(self, indexed: IndexedExgBatch) -> bytes | None:
        if not self.channel_indices:
            return None
        values = np.asarray(indexed.batch.channels)[list(self.channel_indices)]
        if self._filter is not None:
            values = self._filter.process(values)
        return encode_exg_frame(
            values,
            channel_indices=self.channel_indices,
            sequence=self._take_sequence(),
            sample_rate=self.sample_rate,
            first_sample_index=indexed.first_sample_index,
            first_timestamp_ns=indexed.first_timestamp_ns,
        )

    def encode_acc(self, indexed: IndexedAccBatch) -> bytes:
        return encode_acc_frame(
            indexed.batch.axes,
            sequence=self._take_sequence(),
            sample_rate=self.acc_sample_rate,
            first_sample_index=indexed.first_sample_index,
            first_timestamp_ns=indexed.first_timestamp_ns,
        )
