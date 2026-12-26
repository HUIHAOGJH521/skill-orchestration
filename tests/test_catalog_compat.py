import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from adapters.embedded.runtime import make_engine
from core.doctor import doctor_paths
from core.errors import ExecutionRejected
from tests.factory import write_skill

ROOT = Path(__file__).resolve().parents[1]


def write_host_skill(root: Path, name: str, front: str | None = None, body: str = "# Host skill\n") -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    if front is None:
        front = f"name: {name}\ndescription: {name} 是宿主客户端用的普通 skill，只写了名字和描述。\n"
    path = skill_dir / "SKILL.md"
    path.write_text(f"---\n{front}---\n{body}", encoding="utf-8")
    return path


def _cli(state: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "adapters.embedded.cli", "--state-dir", str(state), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        stdin=subprocess.DEVNULL,
        check=False,
    )


def test_name_and_description_skill_is_catalog_only(tmp_path: Path):
    root = tmp_path / "skills"
    write_host_skill(root, "host-reader", front="name: host-reader\ndescription: >\n  读取链接内容。\n  Use when 用户给出链接。\nmetadata:\n  version: 1\n")
    write_skill(root, "kernel-step")
    engine = make_engine(tmp_path / "state")
    try:
        engine.trust(root)
        report = engine.index([root])
    finally:
        engine.close()
    assert [meta.name for meta in report.skills] == ["kernel-step"]
    assert [entry.name for entry in report.catalog_only] == ["host-reader"]
    assert report.catalog_only[0].description == "读取链接内容。 Use when 用户给出链接。"
    assert report.invalid == []


def test_partial_contract_is_still_rejected(tmp_path: Path):
    root = tmp_path / "skills"
    write_host_skill(root, "half-done", front="name: half-done\ndescription: 只写了一部分编排字段的技能。\ntype: action\n")
    report = doctor_paths([root])
    assert report.catalog_only == []
    assert any("half-done" in item and "missing fields" in item for item in report.errors)


def test_doctor_checks_catalog_entries(tmp_path: Path):
    root = tmp_path / "skills"
    write_host_skill(root, "good-host")
    write_host_skill(root, "前端设计", front="name: 前端设计\ndescription: 中文名字的技能。\n")
    write_host_skill(root, "no-desc", front="name: no-desc\n")
    write_host_skill(root, "long-desc", front="name: long-desc\ndescription: " + "长" * 1100 + "\n")
    write_host_skill(root / "copy", "good-host")
    near = "读取网页、帖子和视频字幕，整理成带来源链接的要点摘要，适合用户贴出公开链接时使用。"
    write_host_skill(root, "reader-a", front=f"name: reader-a\ndescription: {near}\n")
    write_host_skill(root, "reader-b", front=f"name: reader-b\ndescription: {near}如果需要。\n")
    write_skill(root, "kernel-step")
    write_host_skill(root / "shadow", "kernel-step")
    report = doctor_paths([root])
    joined = "\n".join(report.errors)
    assert "name must be lowercase letters" in joined
    assert "no-desc" in joined and "missing description" in joined
    assert "duplicate name 'good-host'" in joined
    assert "duplicate name 'kernel-step'" in joined
    assert any("long-desc" in item and "1100 chars" in item for item in report.warnings)
    assert any("descriptions overlap" in item and "reader-a and reader-b" in item for item in report.warnings)
    assert sorted(entry.name for entry in report.catalog_only) == [
        "good-host",
        "good-host",
        "kernel-step",
        "long-desc",
        "reader-a",
        "reader-b",
    ]


def test_doctor_cli_lists_catalog_and_strict_rejects_it(tmp_path: Path):
    root = tmp_path / "skills"
    write_host_skill(root, "host-only")
    lenient = _cli(tmp_path / "state", ["doctor", "--json", str(root)])
    strict = _cli(tmp_path / "state", ["doctor", "--strict", "--json", str(root)])
    assert lenient.returncode == 0, lenient.stdout + lenient.stderr
    payload = json.loads(lenient.stdout)
    assert payload["count"] == 0
    assert payload["catalog_only"] == ["host-only"]
    assert payload["errors"] == []
    assert strict.returncode == 1
    assert any("catalog only" in item for item in json.loads(strict.stdout)["errors"])


def test_index_cli_shows_catalog_entries(tmp_path: Path):
    root = tmp_path / "skills"
    write_host_skill(root, "host-only")
    state = tmp_path / "state"
    assert _cli(state, ["trust", str(root)]).returncode == 0
    text = _cli(state, ["index", str(root)])
    data = _cli(state, ["index", "--json", str(root)])
    assert "executable: 0" in text.stdout
    assert "catalog_only: 1 (listed, not executable)" in text.stdout
    assert "host-only" in text.stdout
    assert [item["name"] for item in json.loads(data.stdout)["catalog_only"]] == ["host-only"]


def test_catalog_entries_never_enter_a_plan(tmp_path: Path):
    root = tmp_path / "skills"
    write_host_skill(root, "host-writer", front="name: host-writer\ndescription: 部署代码到生产环境。触发词 部署。\n")
    engine = make_engine(tmp_path / "state")
    try:
        engine.trust(root)
        with pytest.raises(ExecutionRejected, match="no trusted skills"):
            asyncio.run(engine.build(task="部署 host-writer", roots=[root]))
        write_skill(root, "kernel-step", triggers=["部署"])
        dag, dropped, _warnings = asyncio.run(engine.build(task="部署 host-writer", roots=[root]))
    finally:
        engine.close()
    assert [node.skill_name for node in dag.nodes] == ["kernel-step"]
    assert "host-writer" not in {item["name"] for item in dropped}
