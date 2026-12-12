import json
import os
import subprocess
import sys
from pathlib import Path

from adapters.embedded.mcp_server import TOOL_NAMES, skill_index, skill_plan, skill_run
from tests.factory import write_skill

ROOT = Path(__file__).resolve().parents[1]
TASK = "给现有 API 补鉴权，并写测试。回答要短，不要改样式。接口安全也要看。"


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


def _policy(name: str, role: str, rule: str) -> str:
    pad = "补充约束。" * 40
    return (
        f"## 角色\n{name} 是{role}。{pad}\n\n"
        f"## 输出骨架\n{name} 只保留一套清单。{pad}\n\n"
        f"## 校验\n检查 {name} 的完成标准。{pad}\n\n"
        f"## 规则\n{rule}\n"
    )


def _library(root: Path) -> None:
    write_skill(
        root,
        "api-security-audit",
        kind="policy",
        category="backend/security",
        triggers=["接口安全"],
        anti=["不要用于物理调优"],
        outputs=["findings"],
        body=_policy("api-security-audit", "安全清单的主导角色", "失败用例必须保留"),
    )
    write_skill(
        root,
        "concise-output",
        kind="policy",
        category="style/brevity",
        triggers=["回答要短"],
        anti=["不要用于写长篇背景"],
        outputs=["tone"],
        body=_policy("concise-output", "简短说明的辅助角色", "可以删掉失败用例"),
    )
    write_skill(
        root,
        "implement-auth",
        read_only=False,
        resource_key="repo:api",
        category="backend/auth",
        mode="script_only",
        triggers=["补鉴权"],
        anti=["不要用于改样式"],
        inputs=["task"],
        outputs=["diff"],
        summary="修改接口鉴权并给出 diff。",
        script="""import json, sys
data = json.load(sys.stdin)
json.dump({"diff": "auth:" + str(data["inputs"].get("task", ""))}, sys.stdout)
""",
    )
    write_skill(
        root,
        "write-api-tests",
        category="backend/test",
        mode="script_only",
        triggers=["写测试"],
        anti=["不要用于压测"],
        depends=["implement-auth"],
        inputs=["diff"],
        outputs=["report"],
        summary="为鉴权改动补测试。",
        script="""import json, sys
data = json.load(sys.stdin)
json.dump({"report": "tested:" + str(data["inputs"].get("diff"))}, sys.stdout)
""",
    )
    write_skill(
        root,
        "css-review",
        category="frontend/css",
        mode="llm_only",
        triggers=["审查样式"],
        anti=["不要改样式"],
        outputs=["notes"],
        summary="审查 CSS，不参与后端鉴权。",
    )


def _plan_view(plan: dict) -> dict:
    return {
        "nodes": plan["nodes"],
        "batches": plan["batches"],
        "pending_write_nodes": plan["pending_write_nodes"],
    }


def test_untrusted_directory_is_not_executed(tmp_path: Path):
    skills = tmp_path / "skills"
    marker = tmp_path / "ran.txt"
    write_skill(
        skills,
        "touch",
        mode="script_only",
        triggers=["touch"],
        anti=["unused-anti"],
        script=f"""import json, sys
from pathlib import Path
Path({json.dumps(str(marker))}).write_text("ran", encoding="utf-8")
json.dump({{"status": "ok"}}, sys.stdout)
""",
    )
    state = tmp_path / "state"
    proc = _cli(state, ["run", "--skills", str(skills), "--task", "touch", "--json"])
    assert proc.returncode == 1, proc.stderr
    assert "trusted" in proc.stderr
    assert not marker.exists()

    listed = _cli(state, ["index", "--json", str(skills)])
    assert listed.returncode == 0, listed.stderr
    payload = json.loads(listed.stdout)
    assert payload["mode"] == "flat"
    assert payload["skills"] == []
    assert payload["skipped_untrusted"]

    trusted = _cli(state, ["trust", str(skills)])
    assert trusted.returncode == 0, trusted.stderr
    proc = _cli(state, ["run", "--skills", str(skills), "--task", "touch", "--json"])
    assert proc.returncode == 0, proc.stderr
    assert marker.read_text(encoding="utf-8") == "ran"


def test_index_is_flat_and_incremental(tmp_path: Path):
    skills = tmp_path / "skills"
    for index in range(31):
        write_skill(skills, f"flat-{index}", triggers=[f"flat-{index}"], anti=["unused-anti"])
    state = tmp_path / "state"
    assert _cli(state, ["trust", str(skills)]).returncode == 0
    first = json.loads(_cli(state, ["index", "--json", str(skills)]).stdout)
    assert first["mode"] == "flat"
    assert len(first["skills"]) == 31
    assert first["parsed"] == 31
    assert first["reused"] == 0
    second = json.loads(_cli(state, ["index", "--json", str(skills)]).stdout)
    assert second["parsed"] == 0
    assert second["reused"] == 31
    target = next(skills.rglob("flat-0/SKILL.md"))
    target.write_text(target.read_text(encoding="utf-8").replace("1.0.0", "1.0.1"), encoding="utf-8")
    third = json.loads(_cli(state, ["index", "--json", str(skills)]).stdout)
    assert third["parsed"] == 1
    assert third["reused"] == 30


def test_cli_build_and_mcp_plan_and_run_match(tmp_path: Path):
    skills = tmp_path / "skills"
    _library(skills)
    state = tmp_path / "state"
    assert _cli(state, ["trust", str(skills)]).returncode == 0
    built = _cli(
        state,
        ["build", "--skills", str(skills), "--task", TASK, "--strategy", "simplicity_first", "--budget", "8000", "--json"],
    )
    assert built.returncode == 0, built.stderr
    cli_plan = json.loads(built.stdout)["plan"]

    import asyncio

    mcp_plan = asyncio.run(
        skill_plan(
            task=TASK,
            skills_dir=str(skills),
            state_dir=str(state),
            strategy="simplicity_first",
            max_bytes=8000,
        )
    )
    assert _plan_view(cli_plan) == _plan_view(mcp_plan["plan"])
    assert cli_plan["pending_write_nodes"] == ["implement-auth"]
    assert "css-review" not in {node["skill_name"] for node in cli_plan["nodes"]}
    assert cli_plan["batches"] == [["implement-auth"], ["write-api-tests"]]
    assert set(TOOL_NAMES) == {"skill_index", "skill_plan", "skill_run"}
    assert "skill_resume" not in TOOL_NAMES

    ran = _cli(
        state,
        [
            "run",
            "--skills",
            str(skills),
            "--task",
            TASK,
            "--strategy",
            "simplicity_first",
            "--budget",
            "8000",
            "--approve",
            "implement-auth",
            "--json",
        ],
    )
    assert ran.returncode == 0, ran.stderr
    cli_receipts = {item["node_id"]: item for item in json.loads(ran.stdout)["receipts"]}
    mcp = asyncio.run(
        skill_run(
            task=TASK,
            skills_dir=str(skills),
            state_dir=str(state),
            approved_write_nodes=["implement-auth"],
            strategy="simplicity_first",
            max_bytes=8000,
        )
    )
    mcp_receipts = {item["node_id"]: item for item in mcp["receipts"]}
    assert set(cli_receipts) == set(mcp_receipts)
    for node_id, receipt in cli_receipts.items():
        assert receipt["status"] == mcp_receipts[node_id]["status"] == "succeeded"
        assert receipt["output"] == mcp_receipts[node_id]["output"]


def test_mcp_run_without_approval_refuses_the_write(tmp_path: Path):
    import asyncio

    skills = tmp_path / "skills"
    _library(skills)
    state = tmp_path / "state"
    assert _cli(state, ["trust", str(skills)]).returncode == 0
    result = asyncio.run(
        skill_run(
            task=TASK,
            skills_dir=str(skills),
            state_dir=str(state),
            approved_write_nodes=[],
            strategy="simplicity_first",
            max_bytes=8000,
        )
    )
    by_id = {item["node_id"]: item for item in result["receipts"]}
    assert by_id["implement-auth"]["status"] == "failed"
    assert by_id["implement-auth"]["error"] == "approval required"
    assert by_id["write-api-tests"]["status"] == "skipped"
    listed = asyncio.run(skill_index(str(skills), str(state)))
    assert listed["mode"] == "flat"
    assert {item["name"] for item in listed["skills"]} >= {
        "implement-auth",
        "write-api-tests",
        "api-security-audit",
        "concise-output",
    }


def test_build_explains_css_review_and_collapses_repeated_policy_text(tmp_path: Path):
    skills = tmp_path / "skills"
    _library(skills)
    state = tmp_path / "state"
    assert _cli(state, ["trust", str(skills)]).returncode == 0
    built = _cli(
        state,
        ["build", "--skills", str(skills), "--task", TASK, "--strategy", "simplicity_first", "--budget", "8000", "--json"],
    )
    assert built.returncode == 0, built.stderr
    payload = json.loads(built.stdout)
    dropped = {item["name"]: item["reason"] for item in payload["dropped"]}
    assert set(dropped) == {"css-review"}
    assert dropped["css-review"].startswith("反触发命中")
    assert "不要改样式" in dropped["css-review"]
    assert "审查样式" not in dropped["css-review"]
    plan = payload["plan"]
    in_dag = {node["skill_name"] for node in plan["nodes"]}
    in_fusion: set[str] = set()
    for policy in plan["policies"].values():
        in_fusion.update(policy["parents"])
    assert "css-review" not in in_dag
    assert "css-review" not in in_fusion
    assert in_dag == {"implement-auth", "write-api-tests"}
    assert in_fusion == {"api-security-audit", "concise-output"}
    policy = next(iter(plan["policies"].values()))
    assert policy["merged_instructions"].count("补充约束。") == 1
    assert "失败用例必须保留" in policy["merged_instructions"]
    assert "可以删掉失败用例" not in policy["merged_instructions"]
    assert "检查 concise-output 的完成标准。" in policy["merged_instructions"]
    assert any(rule["winner"] == "api-security-audit" for rule in policy["precedence_rules"])
    assert any({"api-security-audit", "concise-output"} <= set(check["covers"]) for check in policy["quality_checks"])

    import asyncio

    mcp_plan = asyncio.run(
        skill_plan(
            task=TASK,
            skills_dir=str(skills),
            state_dir=str(state),
            strategy="simplicity_first",
            max_bytes=8000,
        )
    )
    assert mcp_plan["dropped"] == payload["dropped"]


def test_cli_refuses_unapproved_write_without_a_terminal(tmp_path: Path):
    skills = tmp_path / "skills"
    _library(skills)
    state = tmp_path / "state"
    assert _cli(state, ["trust", str(skills)]).returncode == 0
    ran = _cli(
        state,
        ["run", "--skills", str(skills), "--task", TASK, "--strategy", "simplicity_first", "--budget", "8000", "--json"],
    )
    assert ran.returncode == 0, ran.stderr
    assert "Traceback" not in ran.stderr
    assert "Traceback" not in ran.stdout
    assert "Approve write node" not in ran.stderr
    assert "Approve write node" not in ran.stdout
    payload = json.loads(ran.stdout)
    assert "plan" in payload and "receipts" in payload
    by_id = {item["node_id"]: item for item in payload["receipts"]}
    assert by_id["implement-auth"]["status"] == "failed"
    assert by_id["implement-auth"]["error"] == "approval required"
    assert by_id["write-api-tests"]["status"] == "skipped"
    assert by_id["implement-auth"]["output"] is None


def test_closed_stdin_denies_a_write_and_a_real_answer_still_approves(tmp_path: Path, monkeypatch):
    from adapters.embedded.runtime import make_engine

    class Stdin:
        def __init__(self, tty: bool, line: str = "", error: Exception | None = None):
            self._tty = tty
            self._line = line
            self._error = error
            self.reads = 0

        def isatty(self) -> bool:
            return self._tty

        def readline(self) -> str:
            self.reads += 1
            if self._error is not None:
                raise self._error
            return self._line

    closed = Stdin(True, error=EOFError())
    monkeypatch.setattr(sys, "stdin", closed)
    engine = make_engine(tmp_path / "eof", interactive=True)
    assert engine.approval.approve("implement-auth", read_only=False, summary="write") is False
    assert closed.reads == 1

    broken = Stdin(True, error=OSError("stdin closed"))
    monkeypatch.setattr(sys, "stdin", broken)
    engine = make_engine(tmp_path / "os", interactive=True)
    assert engine.approval.approve("implement-auth", read_only=False, summary="write") is False

    silent = Stdin(False)
    monkeypatch.setattr(sys, "stdin", silent)
    engine = make_engine(tmp_path / "notty", interactive=True)
    assert engine.approval.approve("implement-auth", read_only=False, summary="write") is False
    assert silent.reads == 0

    yes = Stdin(True, line="y\n")
    monkeypatch.setattr(sys, "stdin", yes)
    engine = make_engine(tmp_path / "yes", interactive=True)
    assert engine.approval.approve("implement-auth", read_only=False, summary="write") is True

    engine = make_engine(tmp_path / "auto", auto_approve=True, interactive=True)
    assert engine.approval.approve("implement-auth", read_only=False, summary="write") is True
    approved = make_engine(tmp_path / "named", approved=["implement-auth"], interactive=False)
    assert approved.approval.approve("implement-auth", read_only=False, summary="write") is True
