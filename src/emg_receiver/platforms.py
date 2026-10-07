from __future__ import annotations

from dataclasses import dataclass
import platform
from typing import Any


@dataclass(frozen=True)
class PlatformProfile:
    kind: str
    camera_source: int | str
    requires_usbip: bool
    apple_silicon: bool


def detect_platform(
    *,
    system: str | None = None,
    release: str | None = None,
    machine: str | None = None,
) -> PlatformProfile:
    system = system or platform.system()
    release = release or platform.release()
    machine = machine or platform.machine()
    if system == "Darwin":
        return PlatformProfile(
            "macos", "mac_builtin", False, machine.lower() in {"arm64", "aarch64"}
        )
    if system == "Linux" and "microsoft" in release.casefold():
        return PlatformProfile("wsl2", "/dev/video0", True, False)
    if system == "Windows":
        return PlatformProfile("windows", 0, False, machine.lower() in {"arm64", "aarch64"})
    return PlatformProfile("linux", "/dev/video0", False, machine.lower() in {"arm64", "aarch64"})


def permission_guidance(profile: PlatformProfile, error: Exception | str) -> str:
    message = str(error)
    lowered = message.casefold()
    if profile.kind == "macos" and "bluetooth" in lowered:
        return (
            f"{message}. Open System Settings → Privacy & Security → Bluetooth "
            "and allow the terminal or Python launcher, then restart the server."
        )
    if profile.kind == "macos" and ("camera" in lowered or "video" in lowered):
        return (
            f"{message}. Open System Settings → Privacy & Security → Camera "
            "and allow the terminal or Python launcher, then restart the camera plugin."
        )
    if profile.kind == "wsl2" and ("camera" in lowered or "video" in lowered):
        return f"{message}. Attach the webcam with `make attach-usb` and verify /dev/video0."
    return message
