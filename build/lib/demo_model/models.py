from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path

import numpy as np

from .architectures import cnn, logistic, mlp
from .dataset import FEATURE_NAMES
from .preprocessing import (
    BASELINE_SECONDS,
    FILTER_SOS,
    SAMPLE_RATE,
    WINDOW_SAMPLES,
)


ARCHITECTURES = ("logistic", "mlp", "cnn")
LABELS = ("BACKGROUND", "RISING")
FORMAT_VERSION = 2
DEFAULT_COOLDOWN_NS = 1_000_000_000


def create_torch_model(architecture: str):
    if architecture == "logistic":
        return logistic.create_torch_model()
    if architecture == "mlp":
        return mlp.create_torch_model()
    if architecture == "cnn":
        return cnn.create_torch_model()
    raise ValueError(f"unknown architecture: {architecture}")


def _softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - np.max(logits, axis=1, keepdims=True)
    exponentials = np.exp(shifted)
    return exponentials / np.sum(exponentials, axis=1, keepdims=True)


@dataclass
class NumpyModel:
    architecture: str
    input_mean: np.ndarray
    input_scale: np.ndarray
    parameters: dict[str, np.ndarray]
    decision_threshold: float = 0.5
    cooldown_ns: int = DEFAULT_COOLDOWN_NS
    sample_rate: int = SAMPLE_RATE
    window_samples: int = WINDOW_SAMPLES
    baseline_seconds: float = BASELINE_SECONDS
    filter_sos: np.ndarray = field(default_factory=lambda: FILTER_SOS.copy())
    provenance: dict[str, str] = field(default_factory=dict)

    def predict_proba(self, inputs: np.ndarray) -> np.ndarray:
        values = np.asarray(inputs, dtype=np.float64)
        if self.architecture in ("logistic", "mlp") and values.ndim == 1:
            values = values[None, :]
        if self.architecture == "cnn" and values.ndim == 2:
            values = values[None, :, :]
        normalized = (values - self.input_mean) / self.input_scale
        if self.architecture == "logistic":
            logits = logistic.predict_logits(normalized, self.parameters)
        elif self.architecture == "mlp":
            logits = mlp.predict_logits(normalized, self.parameters)
        elif self.architecture == "cnn":
            logits = cnn.predict_logits(normalized, self.parameters)
        else:
            raise ValueError(f"unknown architecture: {self.architecture}")
        return _softmax(logits)

    @classmethod
    def load(cls, path: str | Path) -> "NumpyModel":
        with np.load(Path(path), allow_pickle=False) as saved:
            format_version = int(saved["format_version"])
            if format_version not in (1, FORMAT_VERSION):
                raise ValueError("unsupported demo model format")
            parameters = {
                name.removeprefix("param__"): saved[name].astype(np.float64)
                for name in saved.files
                if name.startswith("param__")
            }
            labels = tuple(str(value) for value in saved["labels"])
            feature_names = tuple(str(value) for value in saved["feature_names"])
            if labels != LABELS or feature_names != FEATURE_NAMES:
                raise ValueError("model labels/features do not match this application")
            return cls(
                architecture=str(saved["architecture"]),
                input_mean=saved["input_mean"].astype(np.float64),
                input_scale=saved["input_scale"].astype(np.float64),
                parameters=parameters,
                decision_threshold=float(saved["decision_threshold"]),
                cooldown_ns=int(saved["cooldown_ns"]),
                sample_rate=int(saved["sample_rate"]),
                window_samples=int(saved["window_samples"]),
                baseline_seconds=float(saved["baseline_seconds"]),
                filter_sos=saved["filter_sos"].astype(np.float64),
                provenance=(
                    json.loads(str(saved["provenance_json"]))
                    if format_version >= 2
                    else {}
                ),
            )


def export_torch_model(
    path: str | Path,
    architecture: str,
    model,
    input_mean: np.ndarray,
    input_scale: np.ndarray,
    decision_threshold: float,
    *,
    window_samples: int = WINDOW_SAMPLES,
    provenance: dict[str, str] | None = None,
) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    values = {
        "format_version": np.asarray(FORMAT_VERSION, dtype=np.int64),
        "architecture": np.asarray(architecture),
        "labels": np.asarray(LABELS),
        "feature_names": np.asarray(FEATURE_NAMES),
        "sample_rate": np.asarray(SAMPLE_RATE, dtype=np.int64),
        "window_samples": np.asarray(window_samples, dtype=np.int64),
        "baseline_seconds": np.asarray(BASELINE_SECONDS, dtype=np.float64),
        "filter_sos": FILTER_SOS,
        "input_mean": np.asarray(input_mean, dtype=np.float64),
        "input_scale": np.asarray(input_scale, dtype=np.float64),
        "decision_threshold": np.asarray(decision_threshold, dtype=np.float64),
        "cooldown_ns": np.asarray(DEFAULT_COOLDOWN_NS, dtype=np.int64),
        "provenance_json": np.asarray(json.dumps(
            provenance or {},
            sort_keys=True,
            separators=(",", ":"),
        )),
    }
    values.update({
        f"param__{name}": parameter.detach().cpu().numpy()
        for name, parameter in model.state_dict().items()
    })
    np.savez_compressed(destination, **values)
