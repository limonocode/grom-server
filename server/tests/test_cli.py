import os
import subprocess
import sys


def test_check():
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("GB_", "GROKBOARD_", "OTA_", "XAI_"))
    }
    env["XAI_API_KEY"] = "dont-log-me"
    run = subprocess.run(
        [sys.executable, "-m", "grokboard", "--check"],
        check=False,
        capture_output=True,
        env=env,
        text=True,
        timeout=10,
    )
    assert run.returncode == 0
    assert "mock" in run.stdout and "dont-log-me" not in run.stdout + run.stderr
