"""v1.2 acceptance gates against the existing kernel.

The zip's tests/unit/test_acceptance_gates.py is a behavior note. It ships
its own schema, fuser, and lock. These tests import core and adapters.embedded.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from adapters.embedded.approval import EmbeddedApproval
from adapters.embedded.llm import FakeLLM
from adapters.embedded.locking import FileLockProvider
from adapters.embedded.mcp_server import skill_resume, skill_run
from adapters.embedded.sqlite_store import SQLiteStateStore
from core.errors import FusionRejected, PlanRejected
from core.executor import execute_dag
from core.fuser import FusedPolicy, QualityCheck, accept_fusion, fuse_pair, gate_failures
from core.planner import DAGNode, ExecutionDAG, kahn_batches
from core.schema import ExecutionMode, TrustStatus, parse_frontmatter
from core.doctor import doctor_files
from tests.factory import write_skill

ROOT = Path(__file__).resolve().parents[1]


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


def _front(**overrides) -> dict:
    data = {
        "name": "patch-file",
        "version": "1.0.0",
        "type": "action",
        "category": "fs/patch",
        "execution_mode": "llm_only",
        "entrypoint": None,
        "max_turns": 1,
        "summary": "Patches one declared file.",
        "triggers": ["patch one file"],
        "anti_triggers": ["do not patch"],
        "read_only": True,
        "idempotent": True,
        "resource_key": "",
        "allow_global_lock": False,
        "conflicts_with": [],
        "depends_on": [],
        "io_schema": {"inputs": [], "outputs": ["status"]},
    }
    data.update(overrides)
    return data


def _policy_text(title: str, filler: str) -> str:
    return (
        f"## 角色\n{title}\n{filler}\n\n"
        f"## 输出骨架\n{title} 只留一套骨架。\n\n"
        f"## 校验\n检查 {title}。\n\n"
        f"## 规则\n{title} 的原规则。\n"
    )


def _marker_script(path: Path) -> str:
    return (
        "import json, sys\n"
        "from pathlib import Path\n"
        f"Path({json.dumps(str(path))}).write_text('ran', encoding='utf-8')\n"
        "json.dump({'status': 'ok'}, sys.stdout)\n"
    )


def _counter_script(path: Path) -> str:
    return (
        "import json, sys\n"
        "from pathlib import Path\n"
        f"path = Path({json.dumps(str(path))})\n"
        "count = int(path.read_text(encoding='utf-8')) if path.exists() else 0\n"
        "count += 1\n"
        "path.write_text(str(count), encoding='utf-8')\n"
        "json.dump({'status': 'ok', 'count': count}, sys.stdout)\n"
    )


def _stamp_script(path: Path, delay: float) -> str:
    return (
        "import json, sys, time\n"
        "from pathlib import Path\n"
        f"path = Path({json.dumps(str(path))})\n"
        "start = time.perf_counter()\n"
        f"time.sleep({delay})\n"
        "end = time.perf_counter()\n"
        "path.write_text(f'{start:.6f} {end:.6f}\\n', encoding='utf-8')\n"
        "json.dump({'status': 'ok'}, sys.stdout)\n"
    )


def _write_node(path: Path, node_id: str, resource_key: str, *, io_inputs: list[str]) -> DAGNode:
    return DAGNode(
        node_id=node_id,
        skill_name=node_id,
        depends_on=[],
        read_only=False,
        resource_key=resource_key,
        is_critical=True,
        idempotent=False,
        execution_mode=ExecutionMode.script_only,
        entrypoint="scripts/run.py",
        max_turns=1,
        skill_path=str(path),
        trust_status=TrustStatus.trusted,
        io_inputs=io_inputs,
        io_outputs=["status"],
        summary=f"{node_id} writes one file",
        category="fs/patch",
        content_sha256="0" * 64,
        allow_global_lock=False,
    )


def _run_nodes(tmp_path: Path, nodes: list[DAGNode], *, task: str) -> None:
    dag = ExecutionDAG(
        dag_id="lock-gate",
        task=task,
        strategy="efficiency_first",
        nodes=nodes,
        policies={},
        batches=[[node.node_id for node in nodes]],
        pending_write_nodes=[node.node_id for node in nodes],
        side_effects=[],
    )
    state = tmp_path / "state"
    state.mkdir(parents=True)
    asyncio.run(
        execute_dag(
            dag,
            approval=EmbeddedApproval(auto=True),
            locks=FileLockProvider(tmp_path / "locks"),
            llm=FakeLLM({}),
            store=SQLiteStateStore(state / "state.sqlite"),
            artifacts=state / "artifacts",
        )
    )


def _intervals(directory: Path, names: list[str]) -> dict[str, tuple[float, float]]:
    spans = {}
    for name in names:
        start, end = (directory / f"{name}.txt").read_text(encoding="utf-8").split()
        spans[name] = (float(start), float(end))
    return spans


def test_resource_key_lint_rejects_readonly_missing_and_global_default(tmp_path: Path):
    with pytest.raises(ValueError, match="empty resource_key"):
        parse_frontmatter(_front(read_only=True, resource_key="fs:file:notes.txt"))
    with pytest.raises(ValueError, match="resource_key"):
        parse_frontmatter(_front(name="write-without-key", read_only=False, resource_key=""))
    with pytest.raises(ValueError, match="generalized lock key"):
        parse_frontmatter(
            _front(
                name="write-global-default",
                read_only=False,
                resource_key="repo:default",
                allow_global_lock=False,
            )
        )
    valid = parse_frontmatter(
        _front(
            name="patch-file",
            read_only=False,
            execution_mode="hybrid",
            entrypoint="scripts/patch.py",
            resource_key="fs:file:{target_path}",
        )
    )
    assert valid.resource_key == "fs:file:{target_path}"

    rejected = tmp_path / "rejected"
    write_skill(rejected, "reader-with-key", read_only=True, resource_key="fs:file:x")
    write_skill(rejected, "writer-without-key", read_only=False, resource_key="")
    write_skill(rejected, "writer-global", read_only=False, resource_key="repo:default")
    errors, _warnings, _metas = doctor_files([rejected])
    joined = "\n".join(errors)
    assert "reader-with-key" in joined and "empty resource_key" in joined
    assert "writer-without-key" in joined and "resource_key" in joined
    assert "writer-global" in joined and "generalized lock key" in joined

    allowed = tmp_path / "allowed"
    write_skill(
        allowed,
        "patch-file",
        read_only=False,
        resource_key="fs:file:{target_path}",
        mode="hybrid",
    )
    errors, _warnings, metas = doctor_files([allowed])
    assert errors == []
    assert metas[0].resource_key == "fs:file:{target_path}"


def test_anti_staple_gate_blocks_concatenation_and_accepts_fusion():
    parent_a = _policy_text("api-audit", "A" * 200)
    parent_b = _policy_text("pitch", "B" * 200)
    stapled = FusedPolicy(
        policy_id="stapled",
        dominant_parent="api-audit",
        recessive_parent="pitch",
        parents=["api-audit", "pitch"],
        merged_instructions=parent_a + "\n" + parent_b,
        conflicts=["verbosity_vs_conciseness"],
        precedence_rules=[],
        quality_checks=[QualityCheck(text="only the audit", covers=["api-audit"])],
    )
    parents = {"api-audit": parent_a, "pitch": parent_b}
    failures = gate_failures(stapled, parents)
    assert any(item.startswith("length ") for item in failures)
    assert any("one role" in item for item in failures)
    assert any("precedence_rules" in item for item in failures)
    assert any("both parents" in item for item in failures)
    assert len(failures) >= 4
    with pytest.raises(FusionRejected):
        accept_fusion(stapled, parents)

    fused = fuse_pair("api-audit", parent_a, "pitch", parent_b)
    assert gate_failures(fused, parents) == []


def test_kahn_batches_group_roots_and_reject_cycles():
    batches = kahn_batches({"n1": set(), "n2": set(), "n3": {"n1", "n2"}})
    assert batches == [["n1", "n2"], ["n3"]]
    with pytest.raises(PlanRejected, match="cycle"):
        kahn_batches({"a": {"b"}, "b": {"a"}})


def test_same_resource_key_does_not_interleave_and_distinct_keys_overlap(tmp_path: Path):
    same_root = tmp_path / "same"
    same_stamps = tmp_path / "same-stamps"
    same_stamps.mkdir()
    same_nodes = []
    for index in range(10):
        name = f"w{index}"
        path = write_skill(
            same_root,
            name,
            read_only=False,
            resource_key="fs:file:{task}",
            mode="script_only",
            inputs=["task"],
            script=_stamp_script(same_stamps / f"{name}.txt", 0.05),
        )
        same_nodes.append(_write_node(path, name, "fs:file:{task}", io_inputs=["task"]))
    _run_nodes(tmp_path / "same-run", same_nodes, task="order.py")
    same = _intervals(same_stamps, [f"w{index}" for index in range(10)])
    ordered = sorted(same, key=lambda name: same[name][0])
    for left, right in zip(ordered, ordered[1:]):
        _start, left_end = same[left]
        right_start, _end = same[right]
        assert left_end <= right_start

    distinct_root = tmp_path / "distinct"
    distinct_stamps = tmp_path / "distinct-stamps"
    distinct_stamps.mkdir()
    distinct_nodes = []
    for index in range(4):
        name = f"d{index}"
        key = f"fs:file:file_{index}.py"
        path = write_skill(
            distinct_root,
            name,
            read_only=False,
            resource_key=key,
            mode="script_only",
            script=_stamp_script(distinct_stamps / f"{name}.txt", 0.4),
        )
        distinct_nodes.append(_write_node(path, name, key, io_inputs=[]))
    _run_nodes(tmp_path / "distinct-run", distinct_nodes, task="distinct")
    distinct = _intervals(distinct_stamps, [f"d{index}" for index in range(4)])
    spans = list(distinct.values())
    for left_index, left in enumerate(spans):
        for right in spans[left_index + 1 :]:
            assert left[0] < right[1] and right[0] < left[1]


def test_read_only_needs_no_approval_and_unapproved_write_skips_critical_child(tmp_path: Path):
    skills = tmp_path / "skills"
    read_marker = tmp_path / "read.txt"
    write_marker = tmp_path / "write.txt"
    child_marker = tmp_path / "child.txt"
    write_skill(skills, "inspect-logs", mode="script_only", script=_marker_script(read_marker))
    write_skill(
        skills,
        "ship-change",
        read_only=False,
        resource_key="fs:file:ship-change",
        mode="script_only",
        script=_marker_script(write_marker),
    )
    write_skill(
        skills,
        "ship-after",
        mode="script_only",
        depends=["ship-change"],
        script=_marker_script(child_marker),
    )
    fixture = tmp_path / "router.json"
    fixture.write_text(
        json.dumps(
            {
                "selections": [
                    {"skill_name": "inspect-logs", "tier": "required", "justification": "不读日志就不知道现状"},
                    {"skill_name": "ship-change", "tier": "required", "justification": "不写就没有变更"},
                    {"skill_name": "ship-after", "tier": "required", "justification": "下游依赖这次写入"},
                ]
            }
        ),
        encoding="utf-8",
    )
    state = tmp_path / "state"
    assert _cli(state, ["trust", str(skills)]).returncode == 0
    denied = asyncio.run(
        skill_run(
            task="approval-demo",
            skills_dir=str(skills),
            state_dir=str(state),
            approved_write_nodes=[],
            router_fixture=str(fixture),
        )
    )
    assert denied["plan"]["pending_write_nodes"] == ["ship-change"]
    critical = {node["node_id"]: node["is_critical"] for node in denied["plan"]["nodes"]}
    assert critical["ship-after"] is True
    by_id = {item["node_id"]: item for item in denied["receipts"]}
    assert by_id["inspect-logs"]["status"] == "succeeded"
    assert read_marker.read_text(encoding="utf-8") == "ran"
    assert by_id["ship-change"]["status"] == "failed"
    assert by_id["ship-change"]["error"] == "approval required"
    assert not write_marker.exists()
    assert by_id["ship-after"]["status"] == "skipped"
    assert not child_marker.exists()

    allowed_state = tmp_path / "allowed"
    assert _cli(allowed_state, ["trust", str(skills)]).returncode == 0
    allowed = asyncio.run(
        skill_run(
            task="approval-demo",
            skills_dir=str(skills),
            state_dir=str(allowed_state),
            approved_write_nodes=["ship-change"],
            router_fixture=str(fixture),
        )
    )
    by_id = {item["node_id"]: item for item in allowed["receipts"]}
    assert {item["status"] for item in by_id.values()} == {"succeeded"}
    assert write_marker.read_text(encoding="utf-8") == "ran"
    assert child_marker.read_text(encoding="utf-8") == "ran"


def test_resume_reuses_unchanged_upstream_and_reruns_affected_branch(tmp_path: Path):
    skills = tmp_path / "skills"
    counts = tmp_path / "counts"
    counts.mkdir()
    write_skill(skills, "n1", mode="script_only", script=_counter_script(counts / "n1.txt"))
    write_skill(skills, "n2", mode="script_only", script=_counter_script(counts / "n2.txt"))
    write_skill(
        skills,
        "n3",
        mode="script_only",
        depends=["n1"],
        script=_counter_script(counts / "n3.txt"),
    )
    write_skill(
        skills,
        "n4",
        mode="script_only",
        depends=["n1", "n2"],
        script=_counter_script(counts / "n4.txt"),
    )
    fixture = tmp_path / "router.json"
    fixture.write_text(
        json.dumps(
            {
                "selections": [
                    {
                        "skill_name": name,
                        "tier": "required",
                        "justification": f"没有 {name} 这条链就不完整",
                        "irreplaceable_evidence": f"{name} 不能被软上限剪掉，否则四节点续跑例子不成立",
                    }
                    for name in ("n1", "n2", "n3", "n4")
                ]
            }
        ),
        encoding="utf-8",
    )
    state = tmp_path / "state"
    assert _cli(state, ["trust", str(skills)]).returncode == 0
    ran = _cli(
        state,
        [
            "run",
            "--skills",
            str(skills),
            "--task",
            "resume-demo",
            "--router-fixture",
            str(fixture),
            "--json",
        ],
    )
    assert ran.returncode == 0, ran.stderr
    first = json.loads(ran.stdout)
    assert first["plan"]["batches"] == [["n1", "n2"], ["n3", "n4"]]
    first_receipts = {item["node_id"]: item for item in first["receipts"]}
    assert set(first_receipts) == {"n1", "n2", "n3", "n4"}
    assert {item["status"] for item in first_receipts.values()} == {"succeeded"}
    task_id = first["receipts"][0]["task_id"]

    n2_path = skills / "n2" / "SKILL.md"
    n4_path = skills / "n4" / "SKILL.md"
    n2_path.write_text(n2_path.read_text(encoding="utf-8").replace('"1.0.0"', '"1.0.1"', 1), encoding="utf-8")
    assert hashlib.sha256(n2_path.read_bytes()).hexdigest() != first_receipts["n2"]["skill_sha256"]
    assert hashlib.sha256(n4_path.read_bytes()).hexdigest() == first_receipts["n4"]["skill_sha256"]

    state_mcp = tmp_path / "state-mcp"
    shutil.copytree(state, state_mcp)
    cli_proc = _cli(state, ["resume", "--task-id", task_id, "--json"])
    assert cli_proc.returncode == 0, cli_proc.stderr
    cli_resume = json.loads(cli_proc.stdout)
    mcp_resume = asyncio.run(skill_resume(task_id, str(state_mcp)))
    assert cli_resume["reused"] == ["n1", "n3"]
    assert cli_resume["rerun"] == ["n2", "n4"]
    assert mcp_resume["reused"] == cli_resume["reused"]
    assert mcp_resume["rerun"] == cli_resume["rerun"]

    cli_by_id = {item["node_id"]: item for item in cli_resume["receipts"]}
    assert cli_by_id["n1"]["reused"] is True
    assert cli_by_id["n3"]["reused"] is True
    assert cli_by_id["n2"].get("reused") is not True
    assert cli_by_id["n4"].get("reused") is not True
    assert cli_by_id["n2"]["skill_sha256"] == hashlib.sha256(n2_path.read_bytes()).hexdigest()
    assert int((counts / "n1.txt").read_text(encoding="utf-8")) == 1
    assert int((counts / "n3.txt").read_text(encoding="utf-8")) == 1
    assert int((counts / "n2.txt").read_text(encoding="utf-8")) == 3
    assert int((counts / "n4.txt").read_text(encoding="utf-8")) == 3


def test_resume_without_receipts_fails(tmp_path: Path):
    skills = tmp_path / "skills"
    write_skill(skills, "only-step", triggers=["only-step"], anti=["unused-anti"])
    state = tmp_path / "state"
    assert _cli(state, ["trust", str(skills)]).returncode == 0
    built = _cli(state, ["build", "--skills", str(skills), "--task", "only-step", "--json"])
    assert built.returncode == 0, built.stderr
    connection = sqlite3.connect(state / "state.sqlite")
    try:
        task_id = connection.execute("SELECT dag_id FROM plans").fetchone()[0]
        stored = connection.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
    finally:
        connection.close()
    assert stored == 0
    refused = _cli(state, ["resume", "--task-id", task_id, "--json"])
    assert refused.returncode == 1
    assert "resume refused" in refused.stderr
    assert "succeeded" not in refused.stdout
    connection = sqlite3.connect(state / "state.sqlite")
    try:
        stored_after = connection.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
    finally:
        connection.close()
    assert stored_after == 0


def test_doctor_deep_runs_the_same_strict_checks(tmp_path: Path):
    skills = tmp_path / "skills"
    write_skill(skills, "writer-global", read_only=False, resource_key="repo:default")
    state = tmp_path / "state"
    plain = _cli(state, ["doctor", "--json", str(skills)])
    deep = _cli(state, ["doctor", "--deep", "--json", str(skills)])
    assert plain.returncode == 1
    assert deep.returncode == 1
    plain_errors = json.loads(plain.stdout)["errors"]
    deep_errors = json.loads(deep.stdout)["errors"]
    assert plain_errors == deep_errors
    assert any("generalized lock key" in item for item in deep_errors)

    allowed = tmp_path / "allowed"
    write_skill(
        allowed,
        "patch-file",
        read_only=False,
        resource_key="fs:file:{target_path}",
        mode="hybrid",
    )
    ok = _cli(state, ["doctor", "--deep", "--json", str(allowed)])
    assert ok.returncode == 0, ok.stderr
    assert json.loads(ok.stdout)["errors"] == []
