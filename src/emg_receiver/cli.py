from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import threading
import webbrowser

import uvicorn

from emg_receiver.app import RuntimeServices, create_app
from emg_receiver.config import ConfigStore, default_settings
from emg_receiver.core.time_sync import load_sync_config
from emg_receiver.core.waveform import WaveformService
from emg_receiver.plugins.manager import PluginManager
from emg_receiver.platforms import detect_platform
from emg_receiver.recording.session import SessionManager
from emg_receiver.runtime.event_bus import EventBus
from emg_receiver.services.receiver import ReceiverService


PACKAGE_ROOT = Path(__file__).resolve().parent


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
    waveform = WaveformService(channel_indices=channels)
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
    serve.add_argument("--no-auto-connect", action="store_true")
    serve.add_argument("--device-name")
    serve.add_argument("--sessions-dir", type=Path, default=Path.cwd() / "sessions")
    serve.add_argument("--config", type=Path, default=Path.cwd() / "emg_receiver.yaml")
    diagnose = subcommands.add_parser(
        "diagnose-time-sync",
        help="capture raw BLE/time-sync evidence without the dashboard",
    )
    diagnose.add_argument("--address")
    diagnose.add_argument("--device-name", default="EXG_34DA4082")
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
    services = build_services(
        sessions_directory=args.sessions_dir.expanduser().resolve(),
        device_name=args.device_name,
        auto_connect=not args.no_auto_connect,
        config_path=args.config.expanduser().resolve(),
    )
    if args.open_browser:
        threading.Timer(
            0.7,
            webbrowser.open,
            args=(f"http://127.0.0.1:{args.port}",),
        ).start()
    uvicorn.run(create_app(services), host="127.0.0.1", port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
