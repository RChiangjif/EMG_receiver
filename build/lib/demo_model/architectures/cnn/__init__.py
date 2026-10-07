from __future__ import annotations

import numpy as np

from demo_model.architectures._ops import conv1d, linear


def create_torch_model():
    import torch.nn as nn

    class Cnn(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.conv1 = nn.Conv1d(4, 8, kernel_size=7, padding=3)
            self.pool = nn.MaxPool1d(2)
            self.conv2 = nn.Conv1d(8, 16, kernel_size=5, padding=2)
            self.relu = nn.ReLU()
            self.average = nn.AdaptiveAvgPool1d(1)
            self.classifier = nn.Linear(16, 2)

        def forward(self, values):
            hidden = self.pool(self.relu(self.conv1(values)))
            hidden = self.relu(self.conv2(hidden))
            return self.classifier(self.average(hidden).squeeze(-1))

    return Cnn()


def predict_logits(normalized: np.ndarray, parameters: dict[str, np.ndarray]) -> np.ndarray:
    hidden = np.maximum(
        conv1d(normalized, parameters["conv1.weight"], parameters["conv1.bias"], 3),
        0.0,
    )
    pooled_length = hidden.shape[2] // 2
    hidden = hidden[:, :, : pooled_length * 2].reshape(
        hidden.shape[0], hidden.shape[1], pooled_length, 2
    ).max(axis=3)
    hidden = np.maximum(
        conv1d(hidden, parameters["conv2.weight"], parameters["conv2.bias"], 2),
        0.0,
    )
    return linear(
        np.mean(hidden, axis=2),
        parameters["classifier.weight"],
        parameters["classifier.bias"],
    )
