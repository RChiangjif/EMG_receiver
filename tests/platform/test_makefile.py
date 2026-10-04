import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class WslLauncherTests(unittest.TestCase):
    def test_readme_uses_single_automatic_wsl_command(self):
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        wsl_instructions = readme.split("WSL2：", 1)[1].split(
            "若裝置尚未 shared", 1
        )[0]

        self.assertIn("make run-wsl", wsl_instructions)
        self.assertNotIn("make list-usb", wsl_instructions)

    def test_run_wsl_attaches_devices_without_listing_them(self):
        makefile = (PROJECT_ROOT / "Makefile").read_text(encoding="utf-8")

        self.assertIn("run-wsl: attach-usb run", makefile)
        self.assertNotIn("run-wsl: list-usb", makefile)
        self.assertIn("-m emg_receiver.wsl_usb", makefile)


if __name__ == "__main__":
    unittest.main()
