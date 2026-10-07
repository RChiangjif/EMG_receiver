"""Sit-to-stand model architectures."""

import json
from pathlib import Path


def load_parameters(architecture: str) -> dict:
    path = Path(__file__).parent / architecture / "parameters.json"
    return json.loads(path.read_text(encoding="utf-8"))
