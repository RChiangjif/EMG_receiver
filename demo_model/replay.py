from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import numpy as np

from .dataset import build_windows, extract_features, read_exg_csv
from .evaluation import detect_triggers
from .labels import LabelResult
from .models import NumpyModel
from .preprocessing import preprocess_exg


TRIGGER_DISPLAY_OFFSET_NS = 100_000_000


def predict_session_series(model_path: str | Path, session_path: str | Path) -> dict:
    model = NumpyModel.load(model_path)
    session = Path(session_path)
    timestamps, counters, channels = read_exg_csv(session / "exg" / "samples.csv")
    filtered = preprocess_exg(channels, counters)
    dataset = build_windows(
        timestamps,
        counters,
        filtered,
        LabelResult((), (), (), (), ()),
        session_id=session.name,
        window_samples=model.window_samples,
    )
    probabilities = []
    for window, features in zip(dataset.windows, dataset.features):
        inputs = window if model.architecture == "cnn" else features
        probabilities.append(float(model.predict_proba(inputs)[0, 1]))
    probability_array = np.asarray(probabilities, dtype=np.float64)
    triggers = detect_triggers(
        dataset.timestamps_ns,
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
        "timestamps_ns": dataset.timestamps_ns.tolist(),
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
