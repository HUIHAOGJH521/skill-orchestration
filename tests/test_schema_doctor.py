import json
from pathlib import Path

import pytest

from core.doctor import diagnose, doctor_files
from core.schema import SkillMeta, TrustStatus, load_skill_file, parse_yaml_subset, split_frontmatter
from tests.factory import load_meta, write_skill

ROOT = Path(__file__).resolve().parents[1]


def test_folded_summary_and_nested_io_schema(tmp_path: Path):
    text = """---
name: agent-reach
version: "1.6.1"
type: policy
category: research/read
execution_mode: llm_only
entrypoint: null
max_turns: 1
summary: >
  只读读取各平台内容。
  Use when 用户提到链接。
triggers: ["读链接"]
anti_triggers: ["不要发帖"]
read_only: true
idempotent: true
resource_key: ""
allow_global_lock: false
conflicts_with: []
depends_on: []
io_schema:
  inputs: ["url"]
  outputs: ["notes"]
description: ignored by the kernel
---
# Agent Reach

正文不应进入 summary。
"""
    data, body = split_frontmatter(text)
    assert "只读读取各平台内容" in data["summary"]
    assert "Use when" in data["summary"]
    assert "正文" not in data["summary"]
    assert data["io_schema"]["inputs"] == ["url"]
    path = tmp_path / "SKILL.md"
    path.write_text(text, encoding="utf-8")
    meta, parsed_body = load_skill_file(path, trust_status=TrustStatus.trusted)
    assert isinstance(meta, SkillMeta)
    assert meta.resource_key is None
    assert "# Agent Reach" in parsed_body
    assert parse_yaml_subset("conflicts_with: []\n")["conflicts_with"] == []


def test_read_only_rejects_resource_key(tmp_path: Path):
    path = write_skill(tmp_path, "reader", resource_key="repo:api")
    with pytest.raises(Exception, match="empty resource_key"):
        load_meta(path)


def test_doctor_rejects_generalized_lock_key(tmp_path: Path):
    write_skill(tmp_path, "writer", read_only=False, resource_key="repo:default", mode="llm_only")
    errors, _warnings, _metas = doctor_files([tmp_path])
    assert any("generalized lock key" in item for item in errors)

    write_skill(
        tmp_path,
        "legacy",
        read_only=False,
        resource_key="cache:all",
        allow_global=True,
        reason="",
        mode="llm_only",
    )
    errors, _warnings, _metas = doctor_files([tmp_path])
    assert any("legacy" in item and "generalized lock key" in item for item in errors)

    write_skill(
        tmp_path,
        "allowed",
        read_only=False,
        resource_key="cache:global",
        allow_global=True,
        reason="one shared legacy cache",
        mode="llm_only",
    )
    errors, _warnings, metas = doctor_files([tmp_path / "allowed"])
    assert errors == []
    assert metas[0].allow_global_lock is True


def test_doctor_rejects_dependency_cycle_and_mutual_exclusion(tmp_path: Path):
    write_skill(tmp_path, "alpha", depends=["beta"])
    write_skill(tmp_path, "beta", depends=["alpha"])
    errors, _warnings, _metas = doctor_files([tmp_path])
    assert any("depends_on cycle detected" in item for item in errors)

    root = tmp_path / "conflict"
    write_skill(root, "left", depends=["right"], conflicts=["right"])
    write_skill(root, "right")
    errors, _warnings, metas = doctor_files([root])
    assert any("mutually exclusive skills coexist" in item for item in errors)
    assert diagnose(metas)[0]


def test_doctor_cli_rejects_generalized_lock(tmp_path: Path):
    import os
    import subprocess
    import sys

    write_skill(tmp_path, "writer", read_only=False, resource_key="repo:global", mode="llm_only")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-m", "adapters.embedded.cli", "--state-dir", str(tmp_path / "state"), "doctor", "--json", str(tmp_path)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    assert any("generalized lock key" in item for item in payload["errors"])
