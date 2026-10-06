import subprocess
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class WslLauncherTests(unittest.TestCase):
    def make_dry_run(self, target):
        return subprocess.run(
            ["make", "--dry-run", target],
            cwd=PROJECT_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_dev_attaches_usb_once_before_starting_native_reload_server(self):
        result = self.make_dry_run("dev")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("-m emg_receiver.wsl_usb"), 1)
        self.assertEqual(result.stdout.count("-m emg_receiver.cli serve"), 1)
        self.assertLess(
            result.stdout.index("-m emg_receiver.wsl_usb"),
            result.stdout.index("-m emg_receiver.cli serve"),
        )
        self.assertIn("--reload", result.stdout)
        self.assertIn("--open", result.stdout)

    def test_stable_run_does_not_enable_reload(self):
        result = self.make_dry_run("run")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--reload", result.stdout)


if __name__ == "__main__":
    unittest.main()
