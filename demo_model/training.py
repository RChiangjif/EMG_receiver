from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .architectures import load_parameters
from .models import create_torch_model


DEFAULT_EPOCHS = 20
DEFAULT_LEARNING_RATE = 0.001
DEFAULT_WEIGHT_DECAY = 1e-4
DEFAULT_BATCH_SIZE = 64
DEFAULT_SEED = 7
SCALE_EPSILON = 1e-8


@dataclass(frozen=True)
class TrainingResult:
    model: object
    input_mean: np.ndarray
    input_scale: np.ndarray
    losses: tuple[float, ...]


def _inputs_and_normalization(
    architecture: str,
    windows: np.ndarray,
    features: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if architecture == "cnn":
        inputs = np.asarray(windows, dtype=np.float64)
        mean = np.mean(inputs, axis=(0, 2))[:, None]
        scale = np.std(inputs, axis=(0, 2))[:, None]
    else:
        inputs = np.asarray(features, dtype=np.float64)
        mean = np.mean(inputs, axis=0)
        scale = np.std(inputs, axis=0)
    scale = np.where(scale < SCALE_EPSILON, 1.0, scale)
    return inputs, mean, scale


def train_architecture(
    architecture: str,
    windows: np.ndarray,
    features: np.ndarray,
    labels: np.ndarray,
    *,
    epochs: int = DEFAULT_EPOCHS,
    learning_rate: float | None = None,
    weight_decay: float | None = None,
    batch_size: int | None = None,
    seed: int = DEFAULT_SEED,
) -> TrainingResult:
    import torch
    import torch.nn as nn

    training_parameters = load_parameters(architecture)["training"]
    if learning_rate is None:
        learning_rate = float(training_parameters["learning_rate"])
    if weight_decay is None:
        weight_decay = float(training_parameters["weight_decay"])
    if batch_size is None:
        batch_size = int(training_parameters["batch_size"])

    targets = np.asarray(labels, dtype=np.int64)
    inputs, mean, scale = _inputs_and_normalization(
        architecture,
        windows,
        features,
    )
    normalized = ((inputs - mean) / scale).astype(np.float32)

    torch.manual_seed(seed)
    torch.use_deterministic_algorithms(True)
    model = create_torch_model(architecture)
    optimizer = torch.optim.Adam(
        model.parameters(),
        lr=learning_rate,
        weight_decay=weight_decay,
    )
    class_counts = np.bincount(targets, minlength=2)
    class_weights = len(targets) / (2.0 * class_counts)
    criterion = nn.CrossEntropyLoss(
        weight=torch.as_tensor(class_weights, dtype=torch.float32)
    )
    tensor_inputs = torch.as_tensor(normalized, dtype=torch.float32)
    tensor_targets = torch.as_tensor(targets, dtype=torch.long)
    rng = np.random.default_rng(seed)
    losses: list[float] = []

    model.train()
    for _epoch in range(epochs):
        shuffled = rng.permutation(len(targets))
        epoch_loss = 0.0
        for start in range(0, len(shuffled), batch_size):
            indices = torch.as_tensor(
                shuffled[start : start + batch_size],
                dtype=torch.long,
            )
            optimizer.zero_grad()
            logits = model(tensor_inputs[indices])
            loss = criterion(logits, tensor_targets[indices])
            loss.backward()
            optimizer.step()
            epoch_loss += float(loss.detach()) * len(indices)
        losses.append(epoch_loss / len(targets))

    model.eval()
    return TrainingResult(
        model=model,
        input_mean=mean,
        input_scale=scale,
        losses=tuple(losses),
    )
