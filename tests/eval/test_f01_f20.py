"""The locked F01–F20 cases must pass from the command, not from a hand-written score."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_locked_f01_f20_results_come_from_the_command():
    script = ROOT / "tests" / "eval" / "f01_f20.py"
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    report = json.loads(proc.stdout)
    assert report["draft"] is False
    assert "待负责人" not in report["status"]
    assert report["failed"] == 0
    assert report["passed"] == 20
    assert [item["id"] for item in report["cases"]] == [f"F{index:02d}" for index in range(1, 21)]
    assert all(item["ok"] for item in report["cases"])
    result = (ROOT / "tests" / "eval" / "RESULT.md").read_text(encoding="utf-8")
    assert "待负责人" not in result
    for item in report["cases"]:
        assert item["actual"] in result
