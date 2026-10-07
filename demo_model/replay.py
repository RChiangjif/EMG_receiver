from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import numpy as np

from .dataset import (
    WINDOW_HOP_SAMPLES,
    build_windows,
    extract_feature_batch,
    read_exg_csv,
)
from .evaluation import detect_triggers
from .labels import LabelResult
from .models import NumpyModel
from .preprocessing import BASELINE_SAMPLES, preprocess_exg


TRIGGER_DISPLAY_OFFSET_NS = 100_000_000
REPLAY_BATCH_SIZE = 256


def replay_window_batches(
    timestamps: np.ndarray,
    counters: np.ndarray,
    filtered_channels: np.ndarray,
    *,
    window_samples: int,
    batch_size: int = REPLAY_BATCH_SIZE,
):
    """Yield the same valid replay windows as build_windows, without copies."""
    timestamp_values = np.asarray(timestamps, dtype=np.int64)
    counter_values = np.asarray(counters, dtype=np.int64)
    filtered = np.asarray(filtered_channels, dtype=np.float64)
    if filtered.shape != (4, len(timestamp_values)):
        raise ValueError("filtered channels and timestamps must have matching lengths")
    if counter_values.shape != timestamp_values.shape:
        raise ValueError("counter count must match timestamp count")
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")

    first_endpoint = BASELINE_SAMPLES + window_samples - 2
    endpoints = np.arange(
        first_endpoint,
        len(timestamp_values),
        WINDOW_HOP_SAMPLES,
        dtype=np.int64,
    )
    if endpoints.size == 0:
        return
    starts = endpoints - window_samples + 1

    discontinuities = (
        counter_values[1:] != np.mod(counter_values[:-1], 250) + 1
    ).astype(np.int64)
    discontinuity_prefix = np.concatenate(
        (np.zeros(1, dtype=np.int64), np.cumsum(discontinuities))
    )
    continuous = (
        discontinuity_prefix[endpoints] - discontinuity_prefix[starts]
    ) == 0

    invalid_samples = (~np.all(np.isfinite(filtered), axis=0)).astype(np.int64)
    invalid_prefix = np.concatenate(
        (np.zeros(1, dtype=np.int64), np.cumsum(invalid_samples))
    )
    finite = (
        invalid_prefix[endpoints + 1] - invalid_prefix[starts]
    ) == 0
    valid_starts = starts[continuous & finite]
    valid_endpoints = endpoints[continuous & finite]
    windows = np.lib.stride_tricks.sliding_window_view(
        filtered,
        window_shape=window_samples,
        axis=1,
    )
    for offset in range(0, len(valid_starts), batch_size):
        batch_starts = valid_starts[offset : offset + batch_size]
        batch_endpoints = valid_endpoints[offset : offset + batch_size]
        yield (
            timestamp_values[batch_endpoints],
            np.transpose(windows[:, batch_starts, :], (1, 0, 2)),
        )


def predict_session_series(model_path: str | Path, session_path: str | Path) -> dict:
    model = NumpyModel.load(model_path)
    session = Path(session_path)
    timestamps, counters, channels = read_exg_csv(session / "exg" / "samples.csv")
    filtered = preprocess_exg(channels, counters)
    timestamp_batches = []
    probability_batches = []
    for batch_timestamps, windows in replay_window_batches(
        timestamps,
        counters,
        filtered,
        window_samples=model.window_samples,
    ):
        inputs = windows if model.architecture == "cnn" else extract_feature_batch(
            windows,
            window_samples=model.window_samples,
        )
        timestamp_batches.append(batch_timestamps)
        probability_batches.append(model.predict_proba(inputs)[:, 1])
    prediction_timestamps = (
        np.concatenate(timestamp_batches)
        if timestamp_batches
        else np.empty(0, dtype=np.int64)
    )
    probability_array = (
        np.concatenate(probability_batches)
        if probability_batches
        else np.empty(0, dtype=np.float64)
    )
    triggers = detect_triggers(
        prediction_timestamps,
        probability_array,
        model.decision_threshold,
        cooldown_ns=model.cooldown_ns,
    )
    return {
        "session_id": session.name,
        "architecture": model.architecture,
        "window_samples": model.window_samples,
        "threshold": model.decision_threshold,
        "cooldown_ns": model.cooldown_ns,
        "timestamps_ns": prediction_timestamps.tolist(),
        "rising_probabilities": probability_array.tolist(),
        "trigger_timestamps_ns": triggers.tolist(),
        "trigger_marker_timestamps_ns": (
            triggers + TRIGGER_DISPLAY_OFFSET_NS
        ).tolist(),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Replay a sit-to-stand model")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--session", type=Path, required=True)
    return parser


def replay_session(model_path: str | Path, session_path: str | Path) -> dict:
    series = predict_session_series(model_path, session_path)
    model = NumpyModel.load(model_path)
    session = Path(session_path)
    elapsed_ms: list[float] = []
    # Preserve the command's latency report with a small representative replay.
    timestamps, counters, channels = read_exg_csv(session / "exg" / "samples.csv")
    dataset = build_windows(
        timestamps, counters, preprocess_exg(channels, counters),
        LabelResult((), (), (), (), ()), session_id=session.name,
        window_samples=model.window_samples,
    )
    for window, features in list(zip(dataset.windows, dataset.features))[:100]:
        inputs = window if model.architecture == "cnn" else features
        started = time.perf_counter_ns()
        model.predict_proba(inputs)
        elapsed_ms.append((time.perf_counter_ns() - started) / 1_000_000)
    return {
        "session_id": session.name,
        "architecture": model.architecture,
        "window_samples": model.window_samples,
        "prediction_count": len(series["rising_probabilities"]),
        "trigger_count": len(series["trigger_timestamps_ns"]),
        "trigger_timestamps_ns": series["trigger_timestamps_ns"],
        "p50_ms": float(np.percentile(elapsed_ms, 50)) if elapsed_ms else 0.0,
        "p95_ms": float(np.percentile(elapsed_ms, 95)) if elapsed_ms else 0.0,
    }


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    print(json.dumps(replay_session(args.model, args.session), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
