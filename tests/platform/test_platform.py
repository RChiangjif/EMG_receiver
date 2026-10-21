import tempfile
import unittest
from pathlib import Path

from emg_receiver.constants import DEFAULT_DEVICE_NAME
from emg_receiver.config import ConfigStore, default_settings
from emg_receiver.cli import build_services
from emg_receiver.platforms import PlatformProfile, detect_platform, permission_guidance


class PlatformTests(unittest.TestCase):
    def test_wsl_uses_video_device_and_usbip_helpers(self):
        profile = detect_platform(system="Linux", release="6.6-microsoft-standard-WSL2")

        self.assertEqual(profile.kind, "wsl2")
        self.assertEqual(profile.camera_source, "/dev/video0")
        self.assertTrue(profile.requires_usbip)

    def test_apple_silicon_macos_uses_builtin_camera_without_usbip(self):
        profile = detect_platform(system="Darwin", release="25.0", machine="arm64")

        self.assertEqual(profile.kind, "macos")
        self.assertEqual(profile.camera_source, "mac_builtin")
        self.assertFalse(profile.requires_usbip)
        self.assertTrue(profile.apple_silicon)

    def test_macos_permission_error_has_actionable_system_settings_path(self):
        profile = PlatformProfile("macos", 0, False, True)

        message = permission_guidance(profile, "Bluetooth permission denied")

        self.assertIn("Privacy & Security", message)
        self.assertIn("Bluetooth", message)


class ConfigTests(unittest.TestCase):
    def test_all_channels_may_be_disabled(self):
        settings = default_settings(detect_platform(), Path("sessions"))
        settings["channels"] = []

        from emg_receiver.config import validate_settings

        validate_settings(settings)

    def test_default_config_uses_advertised_name_and_platform_camera_source(self):
        profile = PlatformProfile("wsl2", "/dev/video0", True, False)

        settings = default_settings(profile, Path("sessions"))

        self.assertEqual(settings["device_name"], DEFAULT_DEVICE_NAME)
        self.assertEqual(settings["plugin_settings"]["camera"]["source"], "/dev/video0")
        self.assertEqual(
            settings["plugin_settings"]["mediapipe_body_state"],
            {"confidence": 0.7, "label_mode": "sit_to_stand"},
        )

    def test_yaml_store_round_trips_and_leaves_no_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "emg_receiver.yaml"
            store = ConfigStore(path)
            settings = default_settings(
                PlatformProfile("macos", 0, False, True),
                Path(directory) / "sessions",
            )
            settings["channels"] = [0, 2]

            store.save(settings)
            loaded = store.load(defaults={})

            self.assertEqual(loaded, settings)
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_invalid_saved_channels_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "emg_receiver.yaml"
            path.write_text("channels: [4]\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "channels"):
                ConfigStore(path).load(defaults={})

    def test_saved_device_name_is_used_when_cli_does_not_override_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "emg_receiver.yaml"
            config_path.write_text("device_name: LAB_SENSOR\n", encoding="utf-8")

            services = build_services(
                sessions_directory=root / "sessions",
                device_name=None,
                auto_connect=False,
                config_path=config_path,
            )

            self.assertEqual(services.settings["device_name"], "LAB_SENSOR")
            self.assertEqual(services.receiver.device_name, "LAB_SENSOR")


if __name__ == "__main__":
    unittest.main()
