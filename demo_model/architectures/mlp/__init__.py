from __future__ import annotations

import numpy as np

from demo_model.dataset import FEATURE_NAMES
from demo_model.architectures._ops import linear


def create_torch_model():
    import torch.nn as nn

    class Mlp(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.linear1 = nn.Linear(len(FEATURE_NAMES), 32)
            self.linear2 = nn.Linear(32, 16)
            self.linear3 = nn.Linear(16, 2)
            self.relu = nn.ReLU()

        def forward(self, values):
            hidden1 = self.relu(self.linear1(values))
            hidden2 = self.relu(self.linear2(hidden1))
            return self.linear3(hidden2)

    return Mlp()


def predict_logits(normalized: np.ndarray, parameters: dict[str, np.ndarray]) -> np.ndarray:
    hidden1 = np.maximum(
        linear(normalized, parameters["linear1.weight"], parameters["linear1.bias"]),
        0.0,
    )
    hidden2 = np.maximum(
        linear(hidden1, parameters["linear2.weight"], parameters["linear2.bias"]),
        0.0,
    )
    return linear(hidden2, parameters["linear3.weight"], parameters["linear3.bias"])
