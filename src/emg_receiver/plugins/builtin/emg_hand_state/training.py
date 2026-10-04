"""Train the CH1 paper/stone neural network from labeled CSV recordings."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .hand_model import (
    FEATURE_NAMES,
    LABELS,
    SAMPLE_RATE,
    WINDOW_SAMPLES,
    HandStateModel,
    extract_features,
)


# Training configuration. Keep adjustable values together here so experiments do
# not require searching through the training implementation.
DEFAULT_DATA_PATH = Path.cwd() / "training_data" / "hand_state"
DEFAULT_MODEL_PATH = Path.cwd() / "hand_state_model.npz"

WINDOW_HOP_SAMPLES = int(0.20 * SAMPLE_RATE)
VALIDATION_BLOCK_SECONDS = 5
VALIDATION_BLOCK_INTERVAL = 4
VALIDATION_BLOCK_INDEX = 3
MAX_SAMPLE_GAP_PERIODS = 1.5

DEFAULT_EPOCHS = 1000
DEFAULT_LEARNING_RATE = 0.003
DEFAULT_RANDOM_SEED = 7
HIDDEN_LAYER_SIZES = (32, 16)
BATCH_SIZE = 32
WEIGHT_DECAY = 1e-4

EARLY_STOPPING_PATIENCE = 120
MIN_VALIDATION_IMPROVEMENT = 1e-6

FEATURE_SCALE_EPSILON = 1e-8
LOSS_PROBABILITY_EPSILON = 1e-12

ADAM_BETA_1 = 0.9
ADAM_BETA_2 = 0.999
ADAM_EPSILON = 1e-8


def _default_recordings(label: str) -> list[Path]:
    recordings = sorted(DEFAULT_DATA_PATH.glob(f"{label}*.csv"))
    return recordings or [DEFAULT_DATA_PATH / f"{label}.csv"]


@dataclass(frozen=True)
class Dataset:
    train_x: np.ndarray
    train_y: np.ndarray
    validation_x: np.ndarray
    validation_y: np.ndarray


def read_ch1_csv(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    source = Path(path)
    times: list[float] = []
    values: list[float] = []
    with source.open(newline="", encoding="utf-8") as csv_file:
        reader = csv.DictReader(csv_file)
        if not reader.fieldnames or "CH1" not in reader.fieldnames:
            raise ValueError(f"{source} must contain a CH1 column")
        has_time = "time_s" in reader.fieldnames
        for row_number, row in enumerate(reader, start=2):
            try:
                value = float(row["CH1"])
                time_s = (
                    float(row["time_s"])
                    if has_time
                    else (row_number - 2) / SAMPLE_RATE
                )
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"invalid time_s/CH1 value in {source} at CSV row {row_number}"
                ) from error
            if not np.isfinite(value) or not np.isfinite(time_s):
                raise ValueError(f"non-finite value in {source} at row {row_number}")
            times.append(time_s)
            values.append(value)
    result = np.asarray(values, dtype=np.float64)
    time_axis = np.asarray(times, dtype=np.float64)
    if len(result) < WINDOW_SAMPLES:
        raise ValueError(
            f"{source} needs at least {WINDOW_SAMPLES} CH1 samples; got {len(result)}"
        )
    if np.any(np.diff(time_axis) <= 0.0):
        raise ValueError(f"{source} time_s must be strictly increasing")
    return time_axis, result


def _windows_for_recording(
    path: str | Path,
    label_id: int,
) -> tuple[list[np.ndarray], list[int], list[np.ndarray], list[int]]:
    time_axis, signal = read_ch1_csv(path)
    train_x: list[np.ndarray] = []
    train_y: list[int] = []
    validation_x: list[np.ndarray] = []
    validation_y: list[int] = []

    for start in range(0, len(signal) - WINDOW_SAMPLES + 1, WINDOW_HOP_SAMPLES):
        final_sample = start + WINDOW_SAMPLES - 1
        window_time = time_axis[start : start + WINDOW_SAMPLES]
        # Do not teach the network from a window that crosses a BLE packet-loss
        # gap. The session05 recording contains several such discontinuities.
        if np.any(np.diff(window_time) > MAX_SAMPLE_GAP_PERIODS / SAMPLE_RATE):
            continue
        start_block = int(
            (time_axis[start] - time_axis[0]) // VALIDATION_BLOCK_SECONDS
        )
        final_block = int(
            (time_axis[final_sample] - time_axis[0]) // VALIDATION_BLOCK_SECONDS
        )
        # Discard boundary-crossing windows so train and validation never
        # share raw samples. One complete block per interval is held out.
        if start_block != final_block:
            continue
        features = extract_features(signal[start : start + WINDOW_SAMPLES])
        if start_block % VALIDATION_BLOCK_INTERVAL == VALIDATION_BLOCK_INDEX:
            validation_x.append(features)
            validation_y.append(label_id)
        else:
            train_x.append(features)
            train_y.append(label_id)
    return train_x, train_y, validation_x, validation_y


def build_dataset(paper_paths: list[Path], stone_paths: list[Path]) -> Dataset:
    train_x: list[np.ndarray] = []
    train_y: list[int] = []
    validation_x: list[np.ndarray] = []
    validation_y: list[int] = []

    for label_id, paths in enumerate((paper_paths, stone_paths)):
        if not paths:
            raise ValueError(f"at least one {LABELS[label_id]} CSV is required")
        for path in paths:
            split = _windows_for_recording(path, label_id)
            train_x.extend(split[0])
            train_y.extend(split[1])
            validation_x.extend(split[2])
            validation_y.extend(split[3])

    if not validation_x:
        raise ValueError(
            "recordings must be at least "
            f"{VALIDATION_BLOCK_SECONDS * VALIDATION_BLOCK_INTERVAL} seconds "
            "to create a time-block validation set"
        )
    return Dataset(
        train_x=np.asarray(train_x, dtype=np.float64),
        train_y=np.asarray(train_y, dtype=np.int64),
        validation_x=np.asarray(validation_x, dtype=np.float64),
        validation_y=np.asarray(validation_y, dtype=np.int64),
    )


def _softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - np.max(logits, axis=1, keepdims=True)
    exponentials = np.exp(shifted)
    return exponentials / np.sum(exponentials, axis=1, keepdims=True)


def _forward(
    normalized_x: np.ndarray,
    parameters: dict[str, np.ndarray],
) -> tuple[np.ndarray, tuple[np.ndarray, ...]]:
    z1 = normalized_x @ parameters["weights_1"] + parameters["bias_1"]
    a1 = np.maximum(z1, 0.0)
    z2 = a1 @ parameters["weights_2"] + parameters["bias_2"]
    a2 = np.maximum(z2, 0.0)
    probabilities = _softmax(a2 @ parameters["weights_3"] + parameters["bias_3"])
    return probabilities, (normalized_x, z1, a1, z2, a2)


def _loss(probabilities: np.ndarray, labels: np.ndarray) -> float:
    selected = probabilities[np.arange(len(labels)), labels]
    return float(
        -np.mean(np.log(np.clip(selected, LOSS_PROBABILITY_EPSILON, 1.0)))
    )


def train(
    dataset: Dataset,
    *,
    epochs: int = DEFAULT_EPOCHS,
    learning_rate: float = DEFAULT_LEARNING_RATE,
    seed: int = DEFAULT_RANDOM_SEED,
) -> tuple[HandStateModel, dict[str, float | int]]:
    rng = np.random.default_rng(seed)
    feature_mean = np.mean(dataset.train_x, axis=0)
    feature_scale = np.std(dataset.train_x, axis=0)
    feature_scale = np.where(
        feature_scale < FEATURE_SCALE_EPSILON,
        1.0,
        feature_scale,
    )
    train_x = (dataset.train_x - feature_mean) / feature_scale
    validation_x = (dataset.validation_x - feature_mean) / feature_scale

    layer_sizes = (len(FEATURE_NAMES), *HIDDEN_LAYER_SIZES, len(LABELS))
    parameters: dict[str, np.ndarray] = {}
    for layer, (inputs, outputs) in enumerate(
        zip(layer_sizes, layer_sizes[1:]), start=1
    ):
        parameters[f"weights_{layer}"] = rng.normal(
            0.0, np.sqrt(2.0 / inputs), size=(inputs, outputs)
        )
        parameters[f"bias_{layer}"] = np.zeros(outputs, dtype=np.float64)

    first_moment = {name: np.zeros_like(value) for name, value in parameters.items()}
    second_moment = {name: np.zeros_like(value) for name, value in parameters.items()}
    class_counts = np.bincount(dataset.train_y, minlength=len(LABELS))
    class_weights = len(dataset.train_y) / (len(LABELS) * class_counts)
    best_parameters = {name: value.copy() for name, value in parameters.items()}
    best_validation_loss = float("inf")
    patience = 0
    adam_step = 0

    for epoch in range(1, epochs + 1):
        shuffled = rng.permutation(len(train_x))
        for batch_start in range(0, len(shuffled), BATCH_SIZE):
            indices = shuffled[batch_start : batch_start + BATCH_SIZE]
            batch_x = train_x[indices]
            batch_y = dataset.train_y[indices]
            probabilities, cache = _forward(batch_x, parameters)
            normalized_x, z1, a1, z2, a2 = cache

            sample_weights = class_weights[batch_y]
            output_gradient = probabilities.copy()
            output_gradient[np.arange(len(batch_y)), batch_y] -= 1.0
            output_gradient *= (sample_weights / np.sum(sample_weights))[:, None]

            gradients: dict[str, np.ndarray] = {}
            gradients["weights_3"] = (
                a2.T @ output_gradient
                + WEIGHT_DECAY * parameters["weights_3"]
            )
            gradients["bias_3"] = np.sum(output_gradient, axis=0)
            hidden_2_gradient = (
                output_gradient @ parameters["weights_3"].T
            ) * (z2 > 0.0)
            gradients["weights_2"] = (
                a1.T @ hidden_2_gradient
                + WEIGHT_DECAY * parameters["weights_2"]
            )
            gradients["bias_2"] = np.sum(hidden_2_gradient, axis=0)
            hidden_1_gradient = (
                hidden_2_gradient @ parameters["weights_2"].T
            ) * (z1 > 0.0)
            gradients["weights_1"] = (
                normalized_x.T @ hidden_1_gradient
                + WEIGHT_DECAY * parameters["weights_1"]
            )
            gradients["bias_1"] = np.sum(hidden_1_gradient, axis=0)

            adam_step += 1
            for name in parameters:
                first_moment[name] = (
                    ADAM_BETA_1 * first_moment[name]
                    + (1.0 - ADAM_BETA_1) * gradients[name]
                )
                second_moment[name] = (
                    ADAM_BETA_2 * second_moment[name]
                    + (1.0 - ADAM_BETA_2) * gradients[name] ** 2
                )
                corrected_moment = first_moment[name] / (
                    1.0 - ADAM_BETA_1**adam_step
                )
                corrected_variance = second_moment[name] / (
                    1.0 - ADAM_BETA_2**adam_step
                )
                parameters[name] -= learning_rate * corrected_moment / (
                    np.sqrt(corrected_variance) + ADAM_EPSILON
                )

        validation_probabilities, _ = _forward(validation_x, parameters)
        validation_loss = _loss(validation_probabilities, dataset.validation_y)
        if validation_loss < best_validation_loss - MIN_VALIDATION_IMPROVEMENT:
            best_validation_loss = validation_loss
            best_parameters = {
                name: value.copy() for name, value in parameters.items()
            }
            patience = 0
        else:
            patience += 1
        if patience >= EARLY_STOPPING_PATIENCE:
            break

    model = HandStateModel(
        feature_mean=feature_mean,
        feature_scale=feature_scale,
        **best_parameters,
    )
    train_predictions = np.argmax(model.predict_features(dataset.train_x), axis=1)
    validation_predictions = np.argmax(
        model.predict_features(dataset.validation_x), axis=1
    )
    metrics: dict[str, float | int] = {
        "epochs": epoch,
        "train_windows": len(dataset.train_y),
        "validation_windows": len(dataset.validation_y),
        "train_accuracy": float(np.mean(train_predictions == dataset.train_y)),
        "validation_accuracy": float(
            np.mean(validation_predictions == dataset.validation_y)
        ),
        "validation_loss": best_validation_loss,
    }
    for actual_id, actual_label in enumerate(LABELS):
        for predicted_id, predicted_label in enumerate(LABELS):
            metrics[f"{actual_label}_as_{predicted_label}"] = int(
                np.sum(
                    (dataset.validation_y == actual_id)
                    & (validation_predictions == predicted_id)
                )
            )
    return model, metrics


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add training options to either the standalone or application CLI."""
    parser.add_argument(
        "--paper",
        type=Path,
        nargs="+",
        default=_default_recordings("paper"),
        help="one or more paper CSV recordings",
    )
    parser.add_argument(
        "--stone",
        type=Path,
        nargs="+",
        default=_default_recordings("stone"),
        help="one or more stone CSV recordings",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_MODEL_PATH)
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS)
    parser.add_argument("--learning-rate", type=float, default=DEFAULT_LEARNING_RATE)
    parser.add_argument("--seed", type=int, default=DEFAULT_RANDOM_SEED)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Train a two-hidden-layer paper/stone MLP using CH1 only."
    )
    add_arguments(parser)
    return parser.parse_args(argv)


def run_training(args: argparse.Namespace) -> int:
    if args.epochs <= 0:
        raise SystemExit("--epochs must be positive")
    if args.learning_rate <= 0.0:
        raise SystemExit("--learning-rate must be positive")
    try:
        dataset = build_dataset(args.paper, args.stone)
        model, metrics = train(
            dataset,
            epochs=args.epochs,
            learning_rate=args.learning_rate,
            seed=args.seed,
        )
        model.save(args.output)
    except (OSError, ValueError) as error:
        raise SystemExit(f"training failed: {error}") from error

    print(f"Saved model: {args.output}")
    print(
        "Windows: "
        f"train={metrics['train_windows']}, "
        f"validation={metrics['validation_windows']}"
    )
    print(
        f"Accuracy: train={metrics['train_accuracy']:.1%}, "
        f"validation={metrics['validation_accuracy']:.1%} "
        f"(epoch {metrics['epochs']})"
    )
    print("Validation confusion matrix (rows=actual, columns=predicted):")
    print("              paper  stone")
    print(
        f"actual paper  {metrics['paper_as_paper']:5d}  "
        f"{metrics['paper_as_stone']:5d}"
    )
    print(
        f"actual stone  {metrics['stone_as_paper']:5d}  "
        f"{metrics['stone_as_stone']:5d}"
    )
    return 0


def main(argv=None) -> int:
    return run_training(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
