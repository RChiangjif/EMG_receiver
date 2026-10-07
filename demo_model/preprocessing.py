from __future__ import annotations

import numpy as np
from scipy.signal import butter, sosfilt


SAMPLE_RATE = 250
BASELINE_SECONDS = 5.0
BASELINE_SAMPLES = int(SAMPLE_RATE * BASELINE_SECONDS)
WINDOW_SECONDS = 1.0
WINDOW_SAMPLES = int(SAMPLE_RATE * WINDOW_SECONDS)

FILTER_SOS = butter(
    4,
    [5.0, 70.0],
    btype="bandpass",
    fs=SAMPLE_RATE,
    output="sos",
)


def window_samples_for_seconds(window_seconds: float) -> int:
    samples_by_seconds = {0.5: 125, 1.0: 250}
    try:
        return samples_by_seconds[float(window_seconds)]
    except KeyError as error:
        raise ValueError("window_seconds must be 0.5 or 1.0") from error


def trailing_median_center(
    channels: np.ndarray,
    *,
    window_samples: int = BASELINE_SAMPLES,
    chunk_size: int = 4096,
) -> np.ndarray:
    values = np.asarray(channels, dtype=np.float64)
    if values.ndim != 2:
        raise ValueError(f"channels must have shape [C, N], got {values.shape}")
    result = np.full(values.shape, np.nan, dtype=np.float64)
    if values.shape[1] < window_samples:
        return result
    windows = np.lib.stride_tricks.sliding_window_view(
        values,
        window_shape=window_samples,
        axis=1,
    )
    output_start = window_samples - 1
    for start in range(0, windows.shape[1], chunk_size):
        stop = min(start + chunk_size, windows.shape[1])
        medians = np.median(windows[:, start:stop, :], axis=2)
        result[:, output_start + start : output_start + stop] = (
            values[:, output_start + start : output_start + stop] - medians
        )
    return result


class CausalExgPreprocessor:
    def __init__(self) -> None:
        self._raw = np.zeros((BASELINE_SAMPLES, 4), dtype=np.float64)
        self._write_index = 0
        self._sample_count = 0
        self._filter_state = np.zeros((4, len(FILTER_SOS), 2), dtype=np.float64)
        self._last_counter: int | None = None

    def push(self, channels: np.ndarray, counter: int) -> np.ndarray | None:
        sample = np.asarray(channels, dtype=np.float64)
        if sample.shape != (4,):
            raise ValueError(f"EXG sample must have shape (4,), got {sample.shape}")
        continuous = (
            self._last_counter is None
            or counter == self._last_counter % 250 + 1
        )
        if not continuous:
            self._filter_state.fill(0.0)
        self._last_counter = int(counter)

        self._raw[self._write_index] = sample
        self._write_index = (self._write_index + 1) % BASELINE_SAMPLES
        self._sample_count += 1
        if self._sample_count < BASELINE_SAMPLES:
            return None

        centered = sample - np.median(self._raw, axis=0)
        filtered = np.empty(4, dtype=np.float64)
        for channel in range(4):
            output, self._filter_state[channel] = sosfilt(
                FILTER_SOS,
                np.asarray([centered[channel]], dtype=np.float64),
                zi=self._filter_state[channel],
            )
            filtered[channel] = output[0]
        return filtered


def preprocess_exg(channels: np.ndarray, counters: np.ndarray) -> np.ndarray:
    values = np.asarray(channels, dtype=np.float64)
    counter_values = np.asarray(counters)
    if values.ndim != 2 or values.shape[0] != 4:
        raise ValueError(f"channels must have shape [4, N], got {values.shape}")
    if counter_values.shape != (values.shape[1],):
        raise ValueError("counter count must match EXG sample count")

    centered = trailing_median_center(values)
    result = np.full(values.shape, np.nan, dtype=np.float64)
    valid_start = BASELINE_SAMPLES - 1
    boundaries = [valid_start]
    boundaries.extend(
        index
        for index in range(max(1, valid_start), values.shape[1])
        if int(counter_values[index]) != int(counter_values[index - 1]) % 250 + 1
    )
    boundaries.append(values.shape[1])
    for start, stop in zip(boundaries, boundaries[1:]):
        if start < stop:
            result[:, start:stop] = sosfilt(
                FILTER_SOS,
                centered[:, start:stop],
                axis=1,
            )
    return result
