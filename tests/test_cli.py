import json
import os
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

from emg_receiver.constants import DEFAULT_DEVICE_NAME
import emg_receiver.cli as cli

warnings.filterwarnings(
    "ignore",
    message="Using `httpx` with `starlette.testclient` is deprecated.*",
)

from fastapi.testclient import TestClient


class CliTests(unittest.TestCase):
    def test_serve_reload_is_opt_in(self):
        normal = cli.parser().parse_args(["serve"])
        development = cli.parser().parse_args(["serve", "--reload"])

        self.assertFalse(normal.reload)
        self.assertTrue(development.reload)

    def test_reload_launches_import_string_factory_with_source_watch_patterns(self):
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(cli.uvicorn, "run") as run,
        ):
            result = cli.main([
                "serve",
                "--reload",
                "--no-auto-connect",
                "--device-name",
                "EXG_TEST",
                "--sessions-dir",
                "relative-sessions",
                "--config",
                "relative-config.yaml",
                "--port",
                "9876",
            ])
            encoded = os.environ[cli.DEV_CONFIG_ENV]

        self.assertEqual(result, 0)
        configuration = json.loads(encoded)
        self.assertEqual(configuration["device_name"], "EXG_TEST")
        self.assertFalse(configuration["auto_connect"])
        self.assertEqual(
            Path(configuration["sessions_directory"]),
            (Path.cwd() / "relative-sessions").resolve(),
        )
        self.assertEqual(
            Path(configuration["config_path"]),
            (Path.cwd() / "relative-config.yaml").resolve(),
        )
        _args, kwargs = run.call_args
        self.assertEqual(_args, ("emg_receiver.cli:create_reload_app",))
        self.assertTrue(kwargs["factory"])
        self.assertTrue(kwargs["reload"])
        self.assertEqual(kwargs["port"], 9876)
        self.assertGreater(kwargs["timeout_graceful_shutdown"], 0)
        self.assertLessEqual(kwargs["timeout_graceful_shutdown"], 3)
        self.assertEqual(
            set(kwargs["reload_includes"]),
            {"*.py", "*.html", "*.css", "*.js", "*.yaml"},
        )

    def test_reload_factory_requires_parent_configuration(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "reload configuration"):
                cli.create_reload_app()

    def test_reload_factory_rejects_malformed_parent_configuration(self):
        with mock.patch.dict(
            os.environ,
            {cli.DEV_CONFIG_ENV: "not-json"},
            clear=True,
        ):
            with self.assertRaisesRegex(RuntimeError, "reload configuration"):
                cli.create_reload_app()

    def test_reload_factory_rejects_empty_or_relative_paths(self):
        invalid_paths = (
            {"sessions_directory": "", "config_path": "/tmp/config.yaml"},
            {"sessions_directory": "sessions", "config_path": "/tmp/config.yaml"},
            {"sessions_directory": "/tmp/sessions", "config_path": "config.yaml"},
        )
        for paths in invalid_paths:
            with self.subTest(paths=paths):
                encoded = json.dumps({
                    **paths,
                    "device_name": None,
                    "auto_connect": False,
                })
                with mock.patch.dict(
                    os.environ,
                    {cli.DEV_CONFIG_ENV: encoded},
                    clear=True,
                ):
                    with self.assertRaisesRegex(RuntimeError, "reload configuration"):
                        cli.create_reload_app()

    def test_reload_factory_reconstructs_app_from_absolute_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            encoded = json.dumps({
                "sessions_directory": str(root / "sessions"),
                "config_path": str(root / "config.yaml"),
                "device_name": "EXG_TEST",
                "auto_connect": False,
            })
            with mock.patch.dict(
                os.environ,
                {cli.DEV_CONFIG_ENV: encoded},
                clear=True,
            ):
                app = cli.create_reload_app()

            client = TestClient(app)
            try:
                state = client.get("/api/v1/state").json()
            finally:
                client.close()

        self.assertTrue(state["development"]["reload_token"])
        self.assertEqual(state["settings"]["device_name"], "EXG_TEST")
        self.assertEqual(state["settings"]["sessions_directory"], str(root / "sessions"))

    def test_diagnostic_defaults_to_automatic_device_name_selection(self):
        args = cli.parser().parse_args(["diagnose-time-sync"])

        self.assertEqual(args.command, "diagnose-time-sync")
        self.assertEqual(args.device_name, DEFAULT_DEVICE_NAME)
        self.assertIsNone(args.address)
        self.assertEqual(args.duration, 30)

    def test_training_command_uses_preserved_recordings(self):
        args = cli.parser().parse_args(["train-hand-state"])

        self.assertEqual(args.command, "train-hand-state")
        self.assertTrue(any(path.name == "paper.csv" for path in args.paper))
        self.assertTrue(any(path.name == "stone.csv" for path in args.stone))


if __name__ == "__main__":
    unittest.main()
