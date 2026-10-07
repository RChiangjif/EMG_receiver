from __future__ import annotations

import numpy as np

from demo_model.dataset import FEATURE_NAMES
from demo_model.architectures._ops import linear


def create_torch_model():
    import torch.nn as nn

    class Logistic(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.linear = nn.Linear(len(FEATURE_NAMES), 2)

        def forward(self, values):
            return self.linear(values)

    return Logistic()


def predict_logits(normalized: np.ndarray, parameters: dict[str, np.ndarray]) -> np.ndarray:
    return linear(normalized, parameters["linear.weight"], parameters["linear.bias"])
