from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import threading
import webbrowser

import uvicorn

from emg_receiver.app import RuntimeServices, create_app
from emg_receiver.config import ConfigStore, default_settings
from emg_receiver.constants import DEFAULT_DEVICE_NAME
from emg_receiver.core.time_sync import load_sync_config
from emg_receiver.core.waveform import WaveformService
from emg_receiver.plugins.manager import PluginManager
from emg_receiver.platforms import detect_platform
from emg_receiver.recording.session import SessionManager
from emg_receiver.runtime.event_bus import EventBus
from emg_receiver.services.receiver import ReceiverService


PACKAGE_ROOT = Path(__file__).resolve().parent
DEV_CONFIG_ENV = "EMG_RECEIVER_DEV_CONFIG"


def build_services(
    *,
    sessions_directory: Path,
    device_name: str | None,
    auto_connect: bool,
    config_path: Path | None = None,
) -> RuntimeServices:
    bus = EventBus()
    store = ConfigStore(config_path or Path.cwd() / "emg_receiver.yaml")
    settings = store.load(
        defaults=default_settings(detect_platform(), sessions_directory)
    )
    if device_name is not None:
        settings["device_name"] = device_name
    settings["sessions_directory"] = str(sessions_directory)
    channels = tuple(settings["channels"])
    waveform_filter = settings["waveform_filter"]
    waveform = WaveformService(
        channel_indices=channels,
        filter_low_hz=waveform_filter["low_hz"],
        filter_high_hz=waveform_filter["high_hz"],
    )
    sessions = SessionManager(sessions_directory, channel_indices=channels)
    plugins = PluginManager(
        PACKAGE_ROOT / "plugins" / "builtin",
        bus,
        settings=settings["plugin_settings"],
        on_error=sessions.add_warning,
    )
    plugins.discover()
    receiver = ReceiverService(
        bus=bus,
        waveform=waveform,
        sessions=sessions,
        sync_config=load_sync_config(PACKAGE_ROOT / "config" / "sync.yaml"),
        device_name=settings["device_name"],
    )
    return RuntimeServices(
        bus=bus,
        receiver=receiver,
        waveform=waveform,
        plugins=plugins,
        sessions=sessions,
        settings=settings,
        manage_receiver=auto_connect,
        settings_store=store,
    )


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(prog="emg-receiver")
    subcommands = command.add_subparsers(dest="command", required=True)
    serve = subcommands.add_parser("serve", help="start the localhost dashboard")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--open", action="store_true", dest="open_browser")
    serve.add_argument("--reload", action="store_true")
    serve.add_argument("--no-auto-connect", action="store_true")
    serve.add_argument("--device-name")
    serve.add_argument("--sessions-dir", type=Path, default=Path.cwd() / "sessions")
    serve.add_argument("--config", type=Path, default=Path.cwd() / "emg_receiver.yaml")
    diagnose = subcommands.add_parser(
        "diagnose-time-sync",
        help="capture raw BLE/time-sync evidence without the dashboard",
    )
    diagnose.add_argument("--address")
    diagnose.add_argument("--device-name", default=DEFAULT_DEVICE_NAME)
    diagnose.add_argument("--duration", type=float, default=30)
    diagnose.add_argument("--exchanges", type=int, default=8)
    diagnose.add_argument("--timeout", type=float, default=1)
    diagnose.add_argument("--interval", type=float, default=0.2)
    diagnose.add_argument("--output")
    diagnose.add_argument("--set-device-time", action="store_true")
    diagnose.add_argument("--windows-clock", action="store_true")
    train = subcommands.add_parser(
        "train-hand-state",
        help="train the paper/stone CH1 model from labeled recordings",
    )
    from emg_receiver.plugins.builtin.emg_hand_state.training import add_arguments

    add_arguments(train)
    return command


def _reload_configuration() -> dict[str, object]:
    encoded = os.environ.get(DEV_CONFIG_ENV)
    if not encoded:
        raise RuntimeError("reload configuration is missing")
    try:
        configuration = json.loads(encoded)
    except (TypeError, json.JSONDecodeError) as error:
        raise RuntimeError("reload configuration is invalid") from error
    required = {
        "sessions_directory": str,
        "config_path": str,
        "auto_connect": bool,
    }
    if not isinstance(configuration, dict) or any(
        not isinstance(configuration.get(key), expected_type)
        for key, expected_type in required.items()
    ):
        raise RuntimeError("reload configuration is invalid")
    if any(
        not Path(configuration[key]).is_absolute()
        for key in ("sessions_directory", "config_path")
    ):
        raise RuntimeError("reload configuration paths must be absolute")
    device_name = configuration.get("device_name")
    if device_name is not None and not isinstance(device_name, str):
        raise RuntimeError("reload configuration is invalid")
    return configuration


def create_reload_app():
    configuration = _reload_configuration()
    services = build_services(
        sessions_directory=Path(configuration["sessions_directory"]),
        device_name=configuration.get("device_name"),
        auto_connect=configuration["auto_connect"],
        config_path=Path(configuration["config_path"]),
    )
    services.reload_token = secrets.token_urlsafe(18)
    return create_app(services)


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "diagnose-time-sync":
        if (
            args.duration <= 0
            or not 0 <= args.exchanges <= 65536
            or args.timeout <= 0
            or args.interval < 0
        ):
            raise SystemExit(
                "duration/timeout must be positive and exchanges must be in [0, 65536]"
            )
        from emg_receiver.tools.diagnose_time_sync import run

        try:
            asyncio.run(run(args))
        except (OSError, RuntimeError) as error:
            raise SystemExit(f"BLE diagnostic failed: {error}") from error
        return 0
    if args.command == "train-hand-state":
        from emg_receiver.plugins.builtin.emg_hand_state.training import run_training

        return run_training(args)
    if not 1 <= args.port <= 65535:
        raise SystemExit("--port must be in 1..65535")
    sessions_directory = args.sessions_dir.expanduser().resolve()
    config_path = args.config.expanduser().resolve()
    if args.open_browser:
        threading.Timer(
            0.7,
            webbrowser.open,
            args=(f"http://127.0.0.1:{args.port}",),
        ).start()
    if args.reload:
        os.environ[DEV_CONFIG_ENV] = json.dumps({
            "sessions_directory": str(sessions_directory),
            "config_path": str(config_path),
            "device_name": args.device_name,
            "auto_connect": not args.no_auto_connect,
        })
        uvicorn.run(
            "emg_receiver.cli:create_reload_app",
            factory=True,
            host="127.0.0.1",
            port=args.port,
            reload=True,
            reload_dirs=[str(PACKAGE_ROOT)],
            reload_includes=["*.py", "*.html", "*.css", "*.js", "*.yaml"],
            timeout_graceful_shutdown=2,
        )
        return 0
    services = build_services(
        sessions_directory=sessions_directory,
        device_name=args.device_name,
        auto_connect=not args.no_auto_connect,
        config_path=config_path,
    )
    uvicorn.run(create_app(services), host="127.0.0.1", port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
