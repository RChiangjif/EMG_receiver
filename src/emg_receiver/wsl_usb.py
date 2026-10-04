from __future__ import annotations

import argparse
from dataclasses import dataclass
import re
import subprocess
from typing import Callable, Sequence


_DEVICE_LINE = re.compile(
    r"^\s*(?P<busid>\d+-\d+)\s+"
    r"(?P<vidpid>[0-9a-fA-F]{4}:[0-9a-fA-F]{4})\s+"
    r"(?P<name>.*?)\s{2,}"
    r"(?P<state>Not shared|Shared|Attached)\s*$"
)


@dataclass(frozen=True)
class UsbDevice:
    busid: str
    vidpid: str
    name: str
    state: str


def parse_usbipd_list(output: str) -> list[UsbDevice]:
    devices = []
    for line in output.splitlines():
        match = _DEVICE_LINE.match(line)
        if match is None:
            continue
        devices.append(
            UsbDevice(
                busid=match.group("busid"),
                vidpid=match.group("vidpid").lower(),
                name=match.group("name").strip(),
                state=match.group("state"),
            )
        )
    return devices


def ensure_wsl_usb(
    *,
    bluetooth_vidpid: str,
    camera_vidpid: str | None,
    usbipd: str = "usbipd.exe",
    powershell: str = "powershell.exe",
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    output: Callable[[str], None] = print,
) -> None:
    listing = runner(
        [usbipd, "list"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    devices = parse_usbipd_list(listing)
    requested = (("Bluetooth", bluetooth_vidpid, True),)
    if camera_vidpid:
        requested += (("Camera", camera_vidpid, False),)

    for label, vidpid, required in requested:
        device = next(
            (item for item in devices if item.vidpid == vidpid.casefold()),
            None,
        )
        if device is None:
            if required:
                raise RuntimeError(f"{label} USB device {vidpid} was not found")
            output(f"Optional {label} USB device {vidpid} was not found; continuing")
            continue
        if device.state == "Attached":
            output(f"{label} is already attached at {device.busid}")
            continue
        if device.state == "Not shared":
            output(f"{label} requires one-time Windows administrator approval")
            _bind_with_uac(device.busid, powershell, usbipd, runner)
        output(f"Attaching {label} at {device.busid}")
        runner(
            [usbipd, "attach", "--wsl", "--busid", device.busid],
            check=True,
        )


def _bind_with_uac(busid: str, powershell: str, usbipd: str, runner) -> None:
    if not re.fullmatch(r"\d+-\d+", busid):
        raise ValueError("invalid USB bus id")
    executable = usbipd.replace("'", "''")
    script = (
        f"$process = Start-Process -FilePath '{executable}' "
        f"-ArgumentList @('bind','--busid','{busid}') "
        "-Verb RunAs -Wait -PassThru; exit $process.ExitCode"
    )
    runner(
        [powershell, "-NoProfile", "-Command", script],
        check=True,
    )


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(
        description="Share USB devices when needed and attach them to WSL2"
    )
    command.add_argument("--bluetooth-vidpid", required=True)
    command.add_argument("--camera-vidpid")
    command.add_argument("--usbipd", default="usbipd.exe")
    command.add_argument("--powershell", default="powershell.exe")
    return command


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        ensure_wsl_usb(
            bluetooth_vidpid=args.bluetooth_vidpid,
            camera_vidpid=args.camera_vidpid,
            usbipd=args.usbipd,
            powershell=args.powershell,
        )
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        parser().error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
