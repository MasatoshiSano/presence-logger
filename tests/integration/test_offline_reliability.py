"""Run driver-replacing reliability tests in a child process, never in pytest itself."""

import os
import subprocess
import sys
from pathlib import Path


def test_offline_reliability_suite():
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PRESENCE_TEST_ROOT=str(root), PRESENCE_ACK_MODE="shared")
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests/offline", "-v"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Ran " in result.stderr
    assert "OK" in result.stderr
