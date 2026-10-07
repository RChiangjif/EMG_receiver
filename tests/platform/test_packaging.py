from __future__ import annotations

from pathlib import Path
import subprocess
import sys


def test_installed_application_imports_demo_runtime_outside_repository(tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", "import emg_receiver.app; import demo_model.replay"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
