import asyncio
import json
import os
from pathlib import Path

import pytest

from adapters.embedded.approval import EmbeddedApproval
from adapters.embedded.llm import FakeLLM
from adapters.embedded.locking import FileLockProvider
from adapters.embedded.sqlite_store import SQLiteStateStore
from core.engine import Engine
from core.errors import ExecutionRejected
from core.executor import render_resource_key
from core.retriever import FixtureRouter
from tests.factory import write_skill


def _engine(state: Path, *, approved=None, auto=False, llm=None) -> Engine:
    state.mkdir(parents=True, exist_ok=True)
    return Engine(
        store=SQLiteStateStore(state / "state.sqlite"),
        locks=FileLockProvider(state / "locks"),
        approval=EmbeddedApproval(set(approved or []), auto=auto),
        llm=llm or FakeLLM({}),
        state_dir=state,
    )


def _run(engine: Engine, skills: Path, task: str, router=None):
    engine.trust(skills)
    dag, _dropped, _warnings = asyncio.run(
        engine.build(task=task, roots=[skills], strategy="efficiency_first", router=router)
    )
    receipts = asyncio.run(engine.run(dag))
    return dag, receipts


def _intervals(log: Path) -> dict[str, tuple[float, float]]:
    events: dict[str, dict[str, float]] = {}
    for line in log.read_text(encoding="utf-8").splitlines():
        kind, name, stamp = line.split()
        events.setdefault(name, {})[kind] = float(stamp)
    return {name: (item["start"], item["end"]) for name, item in events.items()}


def _sleep_script(log: Path, name: str) -> str:
    return f"""import json, sys, time
from pathlib import Path
log = Path({json.dumps(str(log))})
name = {json.dumps(name)}
with log.open("a", encoding="utf-8") as handle:
    handle.write(f"start {{name}} {{time.perf_counter():.6f}}\\n")
time.sleep(0.5)
with log.open("a", encoding="utf-8") as handle:
    handle.write(f"end {{name}} {{time.perf_counter():.6f}}\\n")
json.dump({{"status": "ok"}}, sys.stdout)
"""


def test_render_resource_key_uses_inputs_and_rejects_generalized():
    assert render_resource_key("repo:{name}", {"name": "api"}, allow_global_lock=False) == "repo:api"
    with pytest.raises(ExecutionRejected, match="generalized"):
        render_resource_key("repo:{name}", {"name": "all"}, allow_global_lock=False)


def test_same_resource_key_writes_are_serial_and_reads_overlap(tmp_path: Path):
    skills = tmp_path / "skills"
    log = tmp_path / "writers.log"
    for name in ("writer-a", "writer-b"):
        write_skill(
            skills,
            name,
            read_only=False,
            resource_key="repo:shared",
            mode="script_only",
            script=_sleep_script(log, name),
            triggers=["run-writers"],
            anti=["unused-anti"],
        )
    router = FixtureRouter(
        {
            "selections": [
                {"skill_name": "writer-a", "tier": "required", "justification": "不写 a 就没有第一笔"},
                {"skill_name": "writer-b", "tier": "required", "justification": "不写 b 就没有第二笔"},
            ]
        }
    )
    _dag, receipts = _run(
        _engine(tmp_path / "state-w", auto=True),
        skills,
        "run-writers",
        router,
    )
    assert {item["status"] for item in receipts} == {"succeeded"}
    spans = _intervals(log)
    a_start, a_end = spans["writer-a"]
    b_start, b_end = spans["writer-b"]
    assert a_end <= b_start or b_end <= a_start

    read_log = tmp_path / "readers.log"
    for name in ("reader-a", "reader-b"):
        write_skill(
            skills,
            name,
            read_only=True,
            mode="script_only",
            script=_sleep_script(read_log, name),
            triggers=["run-readers"],
            anti=["unused-anti"],
        )
    router = FixtureRouter(
        {
            "selections": [
                {"skill_name": "reader-a", "tier": "required", "justification": "不读 a 就缺一半"},
                {"skill_name": "reader-b", "tier": "required", "justification": "不读 b 就缺另一半"},
            ]
        }
    )
    dag, receipts = _run(
        _engine(tmp_path / "state-r", auto=True),
        skills,
        "run-readers",
        router,
    )
    assert dag.batches == [["reader-a", "reader-b"]]
    assert {item["status"] for item in receipts} == {"succeeded"}
    spans = _intervals(read_log)
    a_start, a_end = spans["reader-a"]
    b_start, b_end = spans["reader-b"]
    assert a_start < b_end and b_start < a_end


def test_unapproved_write_is_refused_and_approved_write_runs(tmp_path: Path):
    skills = tmp_path / "skills"
    marker = tmp_path / "wrote.txt"
    script = f"""import json, sys
from pathlib import Path
Path({json.dumps(str(marker))}).write_text("ran", encoding="utf-8")
json.dump({{"status": "ok"}}, sys.stdout)
"""
    write_skill(
        skills,
        "mutate",
        read_only=False,
        resource_key="repo:mutate",
        mode="script_only",
        script=script,
        triggers=["mutate"],
        anti=["unused-anti"],
    )
    router = FixtureRouter(
        {"selections": [{"skill_name": "mutate", "tier": "required", "justification": "不写就没有变更"}]}
    )
    _dag, receipts = _run(_engine(tmp_path / "deny"), skills, "mutate", router)
    assert receipts[0]["status"] == "failed"
    assert receipts[0]["error"] == "approval required"
    assert not marker.exists()

    marker.unlink(missing_ok=True)
    _dag, receipts = _run(
        _engine(tmp_path / "allow", approved=["mutate"]),
        skills,
        "mutate",
        router,
    )
    assert receipts[0]["status"] == "succeeded"
    assert marker.read_text(encoding="utf-8") == "ran"


def test_script_only_fake_llm_and_critical_skip(tmp_path: Path):
    skills = tmp_path / "skills"
    write_skill(
        skills,
        "echo-tool",
        mode="script_only",
        outputs=["status", "leaked", "cwd"],
        script="""import json, os, sys
from pathlib import Path
json.dump({
    "status": "ok",
    "leaked": "SK_ORCH_SENTINEL" in os.environ,
    "cwd": str(Path.cwd()),
}, sys.stdout)
""",
        triggers=["echo"],
        anti=["unused-anti"],
    )
    os.environ["SK_ORCH_SENTINEL"] = "secret"
    try:
        _dag, receipts = _run(
            _engine(tmp_path / "script"),
            skills,
            "echo",
            FixtureRouter(
                {
                    "selections": [
                        {"skill_name": "echo-tool", "tier": "required", "justification": "不跑脚本就没有结果"}
                    ]
                }
            ),
        )
    finally:
        os.environ.pop("SK_ORCH_SENTINEL", None)
    assert receipts[0]["status"] == "succeeded"
    assert receipts[0]["output"]["leaked"] is False
    assert Path(receipts[0]["output"]["cwd"]) == (skills / "echo-tool").resolve()

    llm = FakeLLM({"answer-tool": {"answer": "from-fake"}})
    touched = tmp_path / "llm-touched.txt"
    write_skill(
        skills,
        "answer-tool",
        mode="llm_only",
        entrypoint="scripts/run.py",
        outputs=["answer"],
        script=f"""import json, sys
from pathlib import Path
Path({json.dumps(str(touched))}).write_text("nope", encoding="utf-8")
json.dump({{"answer": "from-script"}}, sys.stdout)
""",
        triggers=["answer"],
        anti=["unused-anti"],
    )
    _dag, receipts = _run(
        _engine(tmp_path / "llm", llm=llm),
        skills,
        "answer",
        FixtureRouter(
            {"selections": [{"skill_name": "answer-tool", "tier": "required", "justification": "没有模型输出就没有答案"}]}
        ),
    )
    assert receipts[0]["output"]["answer"] == "from-fake"
    assert llm.calls == ["answer-tool"]
    assert not touched.exists()

    marker = tmp_path / "downstream.txt"
    write_skill(
        skills,
        "critical-step",
        mode="script_only",
        script="import sys\nsys.exit(1)\n",
        triggers=["critical"],
        anti=["unused-anti"],
    )
    write_skill(
        skills,
        "after-critical",
        mode="script_only",
        depends=["critical-step"],
        script=f"""import json, sys
from pathlib import Path
Path({json.dumps(str(marker))}).write_text("ran", encoding="utf-8")
json.dump({{"status": "ok"}}, sys.stdout)
""",
        triggers=["critical"],
        anti=["unused-anti"],
    )
    _dag, receipts = _run(
        _engine(tmp_path / "crit"),
        skills,
        "critical",
        FixtureRouter(
            {
                "selections": [
                    {"skill_name": "critical-step", "tier": "required", "justification": "这一步失败则目标失败"},
                    {"skill_name": "after-critical", "tier": "required", "justification": "下游依赖关键步骤"},
                ]
            }
        ),
    )
    by_id = {item["node_id"]: item for item in receipts}
    assert by_id["critical-step"]["status"] == "failed"
    assert by_id["after-critical"]["status"] == "skipped"
    assert by_id["after-critical"]["output"] is None
    assert not marker.exists()


def test_degraded_noncritical_spill_and_idempotent_retry(tmp_path: Path):
    skills = tmp_path / "skills"
    marker = tmp_path / "continued.txt"
    write_skill(
        skills,
        "optional-step",
        mode="script_only",
        script="import sys\nsys.exit(1)\n",
        triggers=["partial"],
        anti=["unused-anti"],
    )
    write_skill(
        skills,
        "continue-step",
        mode="script_only",
        depends=["optional-step"],
        script=f"""import json, sys
from pathlib import Path
Path({json.dumps(str(marker))}).write_text("ran", encoding="utf-8")
json.dump({{"status": "ok"}}, sys.stdout)
""",
        triggers=["partial"],
        anti=["unused-anti"],
    )
    _dag, receipts = _run(
        _engine(tmp_path / "deg"),
        skills,
        "partial",
        FixtureRouter(
            {
                "selections": [
                    {
                        "skill_name": "optional-step",
                        "tier": "high_gain",
                        "justification": "这一步失败仍可交付主结果",
                    },
                    {"skill_name": "continue-step", "tier": "required", "justification": "主结果还要写完"},
                ]
            }
        ),
    )
    by_id = {item["node_id"]: item for item in receipts}
    assert by_id["optional-step"]["status"] == "degraded"
    assert by_id["optional-step"]["output"] is None
    assert by_id["continue-step"]["status"] == "succeeded"
    assert marker.read_text(encoding="utf-8") == "ran"

    write_skill(
        skills,
        "big-step",
        mode="script_only",
        outputs=["blob"],
        script='import json, sys\njson.dump({"blob": "A" * 5000 + "UNIQUE_TAIL_MARKER"}, sys.stdout)\n',
        triggers=["spill"],
        anti=["unused-anti"],
    )
    write_skill(
        skills,
        "read-spill",
        mode="script_only",
        depends=["big-step"],
        inputs=["blob"],
        outputs=["seen"],
        script="""import json, sys
data = json.load(sys.stdin)
json.dump({"seen": json.dumps(data["inputs"], ensure_ascii=False)}, sys.stdout)
""",
        triggers=["spill"],
        anti=["unused-anti"],
    )
    _dag, receipts = _run(
        _engine(tmp_path / "spill"),
        skills,
        "spill",
        FixtureRouter(
            {
                "selections": [
                    {"skill_name": "big-step", "tier": "required", "justification": "大输出必须落盘"},
                    {"skill_name": "read-spill", "tier": "required", "justification": "下游只能看到摘要"},
                ]
            }
        ),
    )
    by_id = {item["node_id"]: item for item in receipts}
    spilled = by_id["big-step"]["output"]
    seen = json.loads(by_id["read-spill"]["output"]["seen"])
    assert spilled["truncated"] is True
    assert Path(spilled["artifact_path"]).is_file()
    assert spilled["artifact_sha256"]
    assert "UNIQUE_TAIL_MARKER" not in by_id["read-spill"]["output"]["seen"]
    assert seen["blob"]["artifact_path"] == spilled["artifact_path"]
    assert seen["blob"]["artifact_sha256"] == spilled["artifact_sha256"]

    write_skill(
        skills,
        "retry-step",
        mode="script_only",
        idempotent=True,
        script="""import json, sys
from pathlib import Path
path = Path("attempts.txt")
count = int(path.read_text()) if path.exists() else 0
count += 1
path.write_text(str(count))
if count == 1:
    sys.exit(1)
json.dump({"status": "ok"}, sys.stdout)
""",
        triggers=["retry"],
        anti=["unused-anti"],
    )
    _dag, receipts = _run(
        _engine(tmp_path / "retry"),
        skills,
        "retry",
        FixtureRouter(
            {"selections": [{"skill_name": "retry-step", "tier": "required", "justification": "幂等步骤可以再试一次"}]}
        ),
    )
    assert receipts[0]["status"] == "succeeded"
    assert receipts[0]["attempts"] == 2


def test_hybrid_uses_only_declared_script(tmp_path: Path):
    skills = tmp_path / "skills"
    write_skill(
        skills,
        "hybrid-step",
        mode="hybrid",
        max_turns=2,
        outputs=["answer"],
        script="""import json, sys
from pathlib import Path
path = Path("hits.txt")
count = int(path.read_text()) if path.exists() else 0
path.write_text(str(count + 1))
json.dump({"status": "ok"}, sys.stdout)
""",
        triggers=["hybrid"],
        anti=["unused-anti"],
    )
    llm = FakeLLM(
        {
            "hybrid-step": [
                {"done": False, "script": "scripts/run.py", "input": {}},
                {"done": True, "output": {"answer": "done"}},
            ]
        }
    )
    _dag, receipts = _run(
        _engine(tmp_path / "hy", llm=llm),
        skills,
        "hybrid",
        FixtureRouter(
            {"selections": [{"skill_name": "hybrid-step", "tier": "required", "justification": "需要一轮脚本"}]}
        ),
    )
    assert receipts[0]["output"]["answer"] == "done"
    assert (skills / "hybrid-step" / "hits.txt").read_text(encoding="utf-8") == "1"
    assert llm.calls == ["hybrid-step", "hybrid-step"]
