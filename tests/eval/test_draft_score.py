"""The draft fixture must hit the written targets. Numbers come from the script."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_draft_eval_scores_come_from_the_command():
    script = ROOT / "tests" / "eval" / "score_eval.py"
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
    assert proc.returncode == 0, proc.stderr + "\n" + proc.stdout
    report = json.loads(proc.stdout)
    assert report["draft"] is True
    assert "待负责人修改" in report["status"]
    assert report["task_count"] == 20
    assert report["skill_count"] >= 20
    assert report["recall"] >= 0.95
    assert report["false_selection_rate"] <= 0.10
    assert report["speedup"] >= 1.8
    assert report["overlapped"] is True
    for row in report["tasks"]:
        assert row["missed"] == []
        assert row["extra"] == []
        assert all(item["blocked"] for item in row["distractors"])
    draft = (ROOT / "tests" / "eval" / "DRAFT_SCORE.md").read_text(encoding="utf-8")
    assert "待负责人修改" in draft
    assert "不是最终签收" in draft
    assert f"{report['recall']:.6f}" in draft
    assert f"{report['speedup']:.6f}" in draft
