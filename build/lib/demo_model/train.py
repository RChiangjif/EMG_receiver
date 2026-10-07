from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import time

import numpy as np

from .artifacts_store import (
    ExperimentConfig,
    RunWriter,
    begin_run,
    fingerprint_sessions,
)
from .dataset import (
    SessionDatasetResult,
    WindowDataset,
    build_session_dataset,
    is_walking_session,
)
from .evaluation import (
    PredictionSeries,
    ThresholdedPredictionSeries,
    aggregate_score,
    aggregate_thresholded_score,
    detect_triggers,
    outer_holdouts,
    select_best_architecture,
    select_threshold,
)
from .models import ARCHITECTURES, NumpyModel, export_torch_model
from .preprocessing import SAMPLE_RATE, window_samples_for_seconds
from .registry import rebuild_index, update_latest_alias

from .training import DEFAULT_EPOCHS, DEFAULT_SEED, TrainingResult, train_architecture


class _AppendWindowSeconds(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if not getattr(namespace, "_window_seconds_explicit", False):
            current = ()
        else:
            current = getattr(namespace, self.dest)
        setattr(namespace, self.dest, (*current, values))
        setattr(namespace, "_window_seconds_explicit", True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Train and compare sit-to-stand demo models"
    )
    parser.add_argument("--sessions", type=Path, default=Path("sessions"))
    parser.add_argument("--store", type=Path, default=Path("demo_model/artifacts"))
    parser.add_argument(
        "--window-seconds",
        type=float,
        action=_AppendWindowSeconds,
        default=(1.0,),
    )
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    return parser


def _combine(results: list[SessionDatasetResult]) -> WindowDataset:
    datasets = [result.dataset for result in results]
    return WindowDataset(
        windows=np.concatenate([item.windows for item in datasets]),
        features=np.concatenate([item.features for item in datasets]),
        labels=np.concatenate([item.labels for item in datasets]),
        timestamps_ns=np.concatenate([item.timestamps_ns for item in datasets]),
        session_ids=tuple(
            session_id
            for item in datasets
            for session_id in item.session_ids
        ),
    )


def _torch_probabilities(
    result: TrainingResult,
    architecture: str,
    dataset: WindowDataset,
    *,
    batch_size: int = 1024,
) -> np.ndarray:
    import torch

    values = dataset.windows if architecture == "cnn" else dataset.features
    normalized = ((values - result.input_mean) / result.input_scale).astype(np.float32)
    outputs: list[np.ndarray] = []
    with torch.no_grad():
        for start in range(0, len(normalized), batch_size):
            logits = result.model(torch.as_tensor(normalized[start : start + batch_size]))
            outputs.append(torch.softmax(logits, dim=1)[:, 1].numpy())
    return np.concatenate(outputs).astype(np.float64)


def _series(
    result: SessionDatasetResult,
    probabilities: np.ndarray,
) -> PredictionSeries:
    return PredictionSeries(
        session_id=result.session_id,
        timestamps_ns=result.dataset.timestamps_ns,
        rising_probabilities=probabilities,
        rise_timestamps_ns=result.label_result.rise_timestamps_ns,
        duration_ns=result.duration_ns,
        is_walking=is_walking_session(result.session_id),
    )


def _event_metrics(series: list[PredictionSeries], threshold: float) -> dict[str, float | int]:
    movement = [item for item in series if not item.is_walking]
    score = aggregate_score(movement, threshold)
    walking_triggers = sum(
        len(detect_triggers(item.timestamps_ns, item.rising_probabilities, threshold))
        for item in series
        if item.is_walking
    )
    walking_minutes = sum(
        item.duration_ns for item in series if item.is_walking
    ) / 60_000_000_000
    return {
        "true_positive": score.true_positive,
        "false_positive": score.false_positive,
        "false_negative": score.false_negative,
        "event_precision": score.precision,
        "event_recall": score.recall,
        "event_f1": score.f1,
        "walking_false_triggers": walking_triggers,
        "walking_false_triggers_per_minute": (
            walking_triggers / walking_minutes if walking_minutes else 0.0
        ),
    }


def _fold_event_metrics(
    thresholded_series: list[ThresholdedPredictionSeries],
) -> dict[str, float | int]:
    movement = [item for item in thresholded_series if not item.series.is_walking]
    score = aggregate_thresholded_score(movement)
    walking_triggers = sum(
        len(detect_triggers(
            item.series.timestamps_ns,
            item.series.rising_probabilities,
            item.threshold,
        ))
        for item in thresholded_series
        if item.series.is_walking
    )
    walking_minutes = sum(
        item.series.duration_ns
        for item in thresholded_series
        if item.series.is_walking
    ) / 60_000_000_000
    return {
        "true_positive": score.true_positive,
        "false_positive": score.false_positive,
        "false_negative": score.false_negative,
        "event_precision": score.precision,
        "event_recall": score.recall,
        "event_f1": score.f1,
        "walking_false_triggers": walking_triggers,
        "walking_false_triggers_per_minute": (
            walking_triggers / walking_minutes if walking_minutes else 0.0
        ),
    }


def _parameter_count(model) -> int:
    return sum(parameter.numel() for parameter in model.parameters())


def _benchmark_model(model: NumpyModel, dataset: WindowDataset) -> tuple[float, float]:
    elapsed: list[float] = []
    for window, features in zip(dataset.windows[:1000], dataset.features[:1000]):
        inputs = window if model.architecture == "cnn" else features
        started = time.perf_counter_ns()
        model.predict_proba(inputs)
        elapsed.append((time.perf_counter_ns() - started) / 1_000_000)
    return float(np.percentile(elapsed, 50)), float(np.percentile(elapsed, 95))


def _write_audit(
    output: Path,
    results: list[SessionDatasetResult],
) -> list[dict[str, int | str]]:
    with (output / "labels.csv").open("w", newline="", encoding="utf-8") as target:
        writer = csv.writer(target)
        writer.writerow(["session_id", "kind", "timestamp_ns"])
        for result in results:
            for timestamp in result.label_result.rise_timestamps_ns:
                writer.writerow([result.session_id, "rise", timestamp])
            for timestamp in result.label_result.valid_transition_ns:
                writer.writerow([result.session_id, "valid_transition", timestamp])
            for timestamp in result.label_result.rejected_transition_ns:
                writer.writerow([result.session_id, "rejected_transition", timestamp])
    with (output / "exclusions.csv").open("w", newline="", encoding="utf-8") as target:
        writer = csv.writer(target)
        writer.writerow(["session_id", "start_ns", "end_ns"])
        for result in results:
            for start, end in result.label_result.invalid_intervals_ns:
                writer.writerow([result.session_id, start, end])
    return [
        {
            "session_id": result.session_id,
            "raw_sit_to_stand": (
                len(result.label_result.valid_transition_ns)
                + len(result.label_result.rejected_transition_ns)
            ),
            "accepted_transitions": len(result.label_result.valid_transition_ns),
            "rejected_transitions": len(result.label_result.rejected_transition_ns),
            "rise_events": len(result.label_result.rise_timestamps_ns),
            "training_windows": len(result.dataset.labels),
            "rising_windows": int(np.sum(result.dataset.labels)),
            "excluded_counter_windows": result.dataset.excluded_counter_windows,
            "excluded_posture_windows": result.dataset.excluded_posture_windows,
            "excluded_invalid_transition_windows": result.dataset.excluded_invalid_transition_windows,
        }
        for result in results
    ]


def run_training(
    sessions_path: str | Path,
    *,
    window_samples: int,
    epochs: int = DEFAULT_EPOCHS,
    seed: int = DEFAULT_SEED,
    run_writer: RunWriter,
    architectures=ARCHITECTURES,
) -> dict:
    sessions_root = Path(sessions_path)
    output = run_writer.paths.root
    results = [
        build_session_dataset(path, window_samples=window_samples)
        for path in sorted(sessions_root.iterdir())
        if path.is_dir() and (path / "exg" / "samples.csv").is_file()
    ]
    audit = _write_audit(output, results)
    by_id = {result.session_id: result for result in results}
    folds = outer_holdouts(tuple(by_id))
    architecture_series: dict[str, list[ThresholdedPredictionSeries]] = {}
    architecture_fold_rows: list[dict] = []
    parameter_counts: dict[str, int] = {}

    for architecture in architectures:
        held_out_series: list[ThresholdedPredictionSeries] = []
        for fold in folds:
            training_results = [by_id[name] for name in fold.training_session_ids]
            training_dataset = _combine(training_results)
            trained = train_architecture(
                architecture,
                training_dataset.windows,
                training_dataset.features,
                training_dataset.labels,
                epochs=epochs,
                seed=seed,
            )
            parameter_counts[architecture] = _parameter_count(trained.model)
            training_series = [
                _series(result, _torch_probabilities(trained, architecture, result.dataset))
                for result in training_results
            ]
            threshold = select_threshold(training_series)
            held_out = by_id[fold.held_out_session_id]
            probabilities = _torch_probabilities(trained, architecture, held_out.dataset)
            prediction_series = _series(held_out, probabilities)
            held_out_series.append(ThresholdedPredictionSeries(
                prediction_series,
                threshold,
            ))
            fold_metrics = _event_metrics([prediction_series], threshold)
            architecture_fold_rows.append({
                "architecture": architecture,
                "held_out_session_id": held_out.session_id,
                "training_session_ids": list(fold.training_session_ids),
                "threshold": threshold,
                **fold_metrics,
            })
        architecture_series[architecture] = held_out_series

    all_dataset = _combine(results)
    metrics: dict[str, dict[str, float | int]] = {}
    prediction_rows: list[tuple] = []
    for architecture in architectures:
        fold_predictions = architecture_series[architecture]
        oof_series = [item.series for item in fold_predictions]
        deployment_threshold = select_threshold(oof_series)
        final_training = train_architecture(
            architecture,
            all_dataset.windows,
            all_dataset.features,
            all_dataset.labels,
            epochs=epochs,
            seed=seed,
        )
        model_path = run_writer.paths.model(architecture)
        export_torch_model(
            model_path,
            architecture,
            final_training.model,
            final_training.input_mean,
            final_training.input_scale,
            deployment_threshold,
            window_samples=window_samples,
            provenance={
                "run_id": run_writer.run_id,
                "dataset_sha256": run_writer.dataset.sha256,
                "source_sha256": run_writer.source_sha256,
                "window_samples": str(window_samples),
                "seed": str(seed),
            },
        )
        numpy_model = NumpyModel.load(model_path)
        p50_ms, p95_ms = _benchmark_model(numpy_model, all_dataset)
        metrics[architecture] = {
            **_fold_event_metrics(fold_predictions),
            "threshold": deployment_threshold,
            "parameter_count": parameter_counts[architecture],
            "npz_bytes": model_path.stat().st_size,
            "p50_ms": p50_ms,
            "p95_ms": p95_ms,
        }
        parameters_path = run_writer.paths.parameters(architecture)
        parameters = json.loads(parameters_path.read_text(encoding="utf-8"))
        parameters["deployment"] = {
            "decision_threshold": deployment_threshold,
            "cooldown_ns": numpy_model.cooldown_ns,
        }
        parameters["evaluation"] = metrics[architecture]
        parameters_path.write_text(
            json.dumps(parameters, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        for thresholded in fold_predictions:
            item = thresholded.series
            actual_labels = by_id[item.session_id].dataset.labels
            for timestamp, probability, actual_label in zip(
                item.timestamps_ns,
                item.rising_probabilities,
                actual_labels,
            ):
                prediction_rows.append((
                    architecture,
                    item.session_id,
                    int(timestamp),
                    float(probability),
                    thresholded.threshold,
                    int(actual_label),
                ))

    with (output / "oof_predictions.csv").open("w", newline="", encoding="utf-8") as target:
        writer = csv.writer(target)
        writer.writerow(["architecture", "session_id", "timestamp_ns", "rising_probability", "threshold", "actual_label"])
        writer.writerows(prediction_rows)

    best = select_best_architecture(metrics)
    report = {
        "run_id": run_writer.run_id,
        "window_seconds": window_samples / SAMPLE_RATE,
        "window_samples": window_samples,
        "best_architecture": best,
        "epochs": epochs,
        "seed": seed,
        "dataset_sha256": run_writer.dataset.sha256,
        "source_sha256": run_writer.source_sha256,
        "session_audit": audit,
        "folds": architecture_fold_rows,
        "architectures": metrics,
    }
    with (output / "metrics.json").open("w", encoding="utf-8") as target:
        json.dump(report, target, indent=2)
        target.write("\n")
    return report


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    session_paths = tuple(
        path
        for path in sorted(args.sessions.iterdir())
        if path.is_dir() and (path / "exg" / "samples.csv").is_file()
    )
    dataset = fingerprint_sessions(session_paths)
    reports = []
    for window_seconds in args.window_seconds:
        window_samples = window_samples_for_seconds(window_seconds)
        config = ExperimentConfig(window_samples, args.epochs, args.seed)
        writer = begin_run(args.store, config, dataset)
        try:
            report = run_training(
                args.sessions,
                window_samples=window_samples,
                epochs=args.epochs,
                seed=args.seed,
                run_writer=writer,
            )
            record = writer.finalize(report["best_architecture"])
        except BaseException:
            writer.abort()
            raise
        rebuild_index(args.store)
        update_latest_alias(args.store, record)
        reports.append({
            "run_id": record.run_id,
            "path": str(record.path),
            "report": report,
        })
    print(json.dumps(reports, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
