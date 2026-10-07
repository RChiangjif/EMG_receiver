from __future__ import annotations

import numpy as np


def linear(values: np.ndarray, weight: np.ndarray, bias: np.ndarray) -> np.ndarray:
    return values @ weight.T + bias


def conv1d(
    values: np.ndarray,
    weight: np.ndarray,
    bias: np.ndarray,
    padding: int,
) -> np.ndarray:
    padded = np.pad(values, ((0, 0), (0, 0), (padding, padding)))
    windows = np.lib.stride_tricks.sliding_window_view(
        padded,
        window_shape=weight.shape[2],
        axis=2,
    )
    return np.einsum("nclk,ock->nol", windows, weight) + bias[None, :, None]
