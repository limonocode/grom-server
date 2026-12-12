"""Small version of the 24-hour offline soak, including process cleanup."""

import json
import subprocess
import sys
from pathlib import Path


def test_soak_smoke(tmp_path):
    file = tmp_path / "metrics.jsonl"
    script = Path(__file__).resolve().parents[1] / "tools/virtual_board/soak.py"
    subprocess.run(
        [
            sys.executable,
            str(script),
            "--seconds",
            "2",
            "--interval",
            "3",
            "--report",
            str(file),
        ],
        timeout=16,
        check=True,
    )
    records = [json.loads(line) for line in file.read_text().splitlines()]
    assert records[0]["status"] == "running"
    assert records[-1]["status"] == "completed" and records[-1]["turns"] > 0
    assert all(r["active"] == 0 for r in records[1:])
    assert records[-1]["elapsed_s"] >= 2
