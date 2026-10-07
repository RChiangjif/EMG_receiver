"""CH1 feature extraction and a small NumPy neural network for hand state."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfiltfilt


SAMPLE_RATE = 250
WINDOW_SECONDS = 1.0
WINDOW_SAMPLES = int(SAMPLE_RATE * WINDOW_SECONDS)
LABELS = ("paper", "stone")

FEATURE_NAMES = (
    "mean_mv",
    "std_mv",
    "mav_mv",
    "peak_to_peak_mv",
    "difference_mav_mv",
    "difference_rms_mv",
    "absolute_q90_mv",
    "active_difference_ratio",
    "log_power_5_15_hz",
    "log_power_15_30_hz",
    "log_power_30_50_hz",
    "log_power_50_75_hz",
    "log_power_75_100_hz",
)

_FEATURE_FILTER = butter(
    4,
    [5.0, 100.0],
    btype="bandpass",
    fs=SAMPLE_RATE,
    output="sos",
)


def extract_features(ch1_window: np.ndarray) -> np.ndarray:
    """Turn one second of CH1 voltage samples into a stable feature vector."""
    values = np.asarray(ch1_window, dtype=np.float64)
    if values.shape != (WINDOW_SAMPLES,):
        raise ValueError(
            f"CH1 window must contain {WINDOW_SAMPLES} samples, got {values.shape}"
        )
    if not np.all(np.isfinite(values)):
        raise ValueError("CH1 window contains NaN or infinite values")

    # Work in mV to keep optimization values near order one. The mean is kept
    # because the supplied board/recordings contain pose-dependent DC shifts.
    values_mv = values * 1000.0
    mean_mv = float(np.mean(values_mv))
    centered = values_mv - mean_mv
    filtered = sosfiltfilt(_FEATURE_FILTER, centered)
    differences = np.diff(filtered)

    spectrum = np.abs(
        np.fft.rfft(filtered * np.hanning(WINDOW_SAMPLES))
    ) ** 2
    frequencies = np.fft.rfftfreq(WINDOW_SAMPLES, d=1.0 / SAMPLE_RATE)
    log_band_powers = []
    for low_hz, high_hz in (
        (5.0, 15.0),
        (15.0, 30.0),
        (30.0, 50.0),
        (50.0, 75.0),
        (75.0, 100.0),
    ):
        mask = (frequencies >= low_hz) & (frequencies < high_hz)
        log_band_powers.append(float(np.log10(np.sum(spectrum[mask]) + 1e-12)))

    features = np.asarray(
        [
            mean_mv,
            np.std(centered),
            np.mean(np.abs(centered)),
            np.ptp(centered),
            np.mean(np.abs(differences)),
            np.sqrt(np.mean(differences**2)),
            np.quantile(np.abs(centered), 0.90),
            np.mean(np.abs(differences) > 0.03),
            *log_band_powers,
        ],
        dtype=np.float64,
    )
    return features


@dataclass
class HandStateModel:
    """Two-hidden-layer MLP with all inference metadata stored in one NPZ."""

    feature_mean: np.ndarray
    feature_scale: np.ndarray
    weights_1: np.ndarray
    bias_1: np.ndarray
    weights_2: np.ndarray
    bias_2: np.ndarray
    weights_3: np.ndarray
    bias_3: np.ndarray

    def _forward(self, features: np.ndarray) -> np.ndarray:
        features = np.asarray(features, dtype=np.float64)
        normalized = (features - self.feature_mean) / self.feature_scale
        hidden_1 = np.maximum(normalized @ self.weights_1 + self.bias_1, 0.0)
        hidden_2 = np.maximum(hidden_1 @ self.weights_2 + self.bias_2, 0.0)
        logits = hidden_2 @ self.weights_3 + self.bias_3
        logits -= np.max(logits, axis=-1, keepdims=True)
        probabilities = np.exp(logits)
        return probabilities / np.sum(probabilities, axis=-1, keepdims=True)

    def predict_proba(self, ch1_window: np.ndarray) -> np.ndarray:
        return self._forward(extract_features(ch1_window)[None, :])[0]

    def predict_features(self, features: np.ndarray) -> np.ndarray:
        """Predict a feature matrix; used by training reports and tests."""
        features = np.asarray(features, dtype=np.float64)
        if features.ndim != 2 or features.shape[1] != len(FEATURE_NAMES):
            raise ValueError(
                f"features must have shape [N, {len(FEATURE_NAMES)}]"
            )
        return self._forward(features)

    def save(self, path: str | Path) -> None:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            destination,
            format_version=np.asarray(1, dtype=np.int64),
            sample_rate=np.asarray(SAMPLE_RATE, dtype=np.int64),
            window_samples=np.asarray(WINDOW_SAMPLES, dtype=np.int64),
            labels=np.asarray(LABELS),
            feature_names=np.asarray(FEATURE_NAMES),
            feature_mean=self.feature_mean,
            feature_scale=self.feature_scale,
            weights_1=self.weights_1,
            bias_1=self.bias_1,
            weights_2=self.weights_2,
            bias_2=self.bias_2,
            weights_3=self.weights_3,
            bias_3=self.bias_3,
        )

    @classmethod
    def load(cls, path: str | Path) -> "HandStateModel":
        source = Path(path)
        if not source.is_file():
            raise FileNotFoundError(
                f"model not found: {source}. Run train_model.py first."
            )
        with np.load(source, allow_pickle=False) as saved:
            version = int(saved["format_version"])
            sample_rate = int(saved["sample_rate"])
            window_samples = int(saved["window_samples"])
            labels = tuple(str(item) for item in saved["labels"])
            feature_names = tuple(str(item) for item in saved["feature_names"])
            if version != 1:
                raise ValueError(f"unsupported model format version: {version}")
            if sample_rate != SAMPLE_RATE or window_samples != WINDOW_SAMPLES:
                raise ValueError("model sampling settings do not match this application")
            if labels != LABELS or feature_names != FEATURE_NAMES:
                raise ValueError("model labels/features do not match this application")
            model = cls(
                feature_mean=saved["feature_mean"].astype(np.float64),
                feature_scale=saved["feature_scale"].astype(np.float64),
                weights_1=saved["weights_1"].astype(np.float64),
                bias_1=saved["bias_1"].astype(np.float64),
                weights_2=saved["weights_2"].astype(np.float64),
                bias_2=saved["bias_2"].astype(np.float64),
                weights_3=saved["weights_3"].astype(np.float64),
                bias_3=saved["bias_3"].astype(np.float64),
            )
        model._validate_shapes()
        return model

    def _validate_shapes(self) -> None:
        feature_count = len(FEATURE_NAMES)
        if self.feature_mean.shape != (feature_count,):
            raise ValueError("invalid model feature mean shape")
        if self.feature_scale.shape != (feature_count,):
            raise ValueError("invalid model feature scale shape")
        if self.weights_1.shape[0] != feature_count:
            raise ValueError("invalid first layer shape")
        if self.bias_1.shape != (self.weights_1.shape[1],):
            raise ValueError("invalid first layer bias shape")
        if self.weights_2.shape[0] != self.weights_1.shape[1]:
            raise ValueError("invalid second layer shape")
        if self.bias_2.shape != (self.weights_2.shape[1],):
            raise ValueError("invalid second layer bias shape")
        if self.weights_3.shape != (self.weights_2.shape[1], len(LABELS)):
            raise ValueError("invalid output layer shape")
        if self.bias_3.shape != (len(LABELS),):
            raise ValueError("invalid output layer bias shape")
        if np.any(self.feature_scale <= 0.0):
            raise ValueError("model contains a non-positive feature scale")
