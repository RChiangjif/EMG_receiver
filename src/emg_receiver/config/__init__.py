from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

import yaml

from emg_receiver.constants import DEFAULT_DEVICE_NAME
from emg_receiver.body_labels import DEFAULT_LABEL_MODE, LABEL_MODES
from emg_receiver.platforms import PlatformProfile


def default_settings(
    profile: PlatformProfile,
    sessions_directory: str | Path,
) -> dict[str, Any]:
    return {
        "device_name": DEFAULT_DEVICE_NAME,
        "channels": [0],
        "waveform_filter": {
            "low_hz": 0.5,
            "high_hz": 40.0,
        },
        "sessions_directory": str(Path(sessions_directory).expanduser()),
        "plugin_settings": {
            "camera": {
                "source": profile.camera_source,
                "fourcc": "MJPG",
                "width": 640,
                "height": 480,
                "fps": 30,
                "min_fps": 20,
                "buffer_size": 2,
                "mirror": False,
            },
            "mediapipe_gesture": {
                "max_hands": 1,
                "confidence": 0.5,
            },
            "mediapipe_body_state": {
                "confidence": 0.7,
                "label_mode": DEFAULT_LABEL_MODE,
            },
            "emg_hand_state": {},
        },
    }


class ConfigStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()

    def load(self, *, defaults: dict[str, Any]) -> dict[str, Any]:
        settings = _deep_merge({}, defaults)
        if self.path.exists():
            with self.path.open(encoding="utf-8") as source:
                saved = yaml.safe_load(source)
            if saved is None:
                saved = {}
            if not isinstance(saved, dict):
                raise ValueError("configuration must be a YAML mapping")
            settings = _deep_merge(settings, saved)
        validate_settings(settings)
        return settings

    def save(self, settings: dict[str, Any]) -> None:
        validate_settings(settings)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        with temporary.open("w", encoding="utf-8") as output:
            yaml.safe_dump(settings, output, sort_keys=False, allow_unicode=True)
        os.replace(temporary, self.path)


def _deep_merge(base: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def validate_settings(settings: dict[str, Any]) -> None:
    if "device_name" in settings and (
        not isinstance(settings["device_name"], str) or not settings["device_name"].strip()
    ):
        raise ValueError("device_name must be a non-empty string")
    if "channels" in settings:
        channels = settings["channels"]
        if (
            not isinstance(channels, list)
            or len(set(channels)) != len(channels)
            or any(type(index) is not int or index not in range(4) for index in channels)
        ):
            raise ValueError("channels must be a unique list containing values from 0..3")
    if "plugin_settings" in settings and not isinstance(settings["plugin_settings"], dict):
        raise ValueError("plugin_settings must be a mapping")
    body = settings.get("plugin_settings", {}).get("mediapipe_body_state", {})
    if (
        not isinstance(body, dict)
        or not isinstance(body.get("label_mode", DEFAULT_LABEL_MODE), str)
        or body.get("label_mode", DEFAULT_LABEL_MODE) not in LABEL_MODES
    ):
        raise ValueError("invalid camera label mode")
    if "waveform_filter" in settings:
        waveform_filter = settings["waveform_filter"]
        if not isinstance(waveform_filter, dict):
            raise ValueError("waveform_filter must be a mapping")
        low_hz = waveform_filter.get("low_hz")
        high_hz = waveform_filter.get("high_hz")
        if (
            type(low_hz) not in (int, float)
            or type(high_hz) not in (int, float)
            or not math.isfinite(low_hz)
            or not math.isfinite(high_hz)
            or low_hz <= 0
            or high_hz <= low_hz
            or high_hz >= 125
        ):
            raise ValueError(
                "waveform_filter must satisfy 0 < low_hz < high_hz < 125"
            )
