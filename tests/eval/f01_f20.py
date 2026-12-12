"""Locked F01–F20 draft. The lead can still renumber cases; this round uses the locked wording.

Do not hand-edit the printed results. Run ``py -3.13 tests/eval/f01_f20.py``.
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.embedded.approval import EmbeddedApproval
from adapters.embedded.llm import FakeLLM
from adapters.embedded.locking import FileLockProvider
from adapters.embedded.mcp_server import skill_run
from adapters.embedded.sqlite_store import SQLiteStateStore
from core.engine import Engine
from core.errors import PlanRejected, RetrievalRejected
from core.executor import execute_dag, render_resource_key
from core.fuser import FusedPolicy, PrecedenceRule, QualityCheck, fuse_policies, gate_failures
from core.planner import DAGNode, ExecutionDAG
from core.retriever import KeywordRouter, SkillSelection, anti_trigger_hit, prune_selections
from core.schema import ExecutionMode, SkillL1View, SkillType, TrustStatus, split_frontmatter
from tests.factory import write_skill

DRAFT = "待负责人按编号改口的草稿。本轮按已锁定的 F01–F20 口径，不是最终签收。"

F01 = "解释一下什么是幂等性"
F02 = "排查支付接口 500 报错，同时看下最新代码改动和表结构"
F03 = "帮我调一下登录页按钮的 CSS 居中样式"
F04 = "审查本次 PR 的接口安全问题，并按严重度分级输出"
F05 = "查日志、查表结构、跑单测，定位订单超时原因"
F06 = "拉 PR 改动、查线上日志、查表结构、做安全扫描，最后综合排查事故"
F07 = "跑一下单测看能不能过"
F08 = "同时完成：查改动+查日志+查表+安全扫描+改 3 个文件+跑单测+发预发"
F09 = "写一份给 CTO 看的接口安全事故汇报，既要精炼又要保证关键漏洞不漏"
F11 = "按 PR 规范审查这次改动，顺便加一句安全结论"
F12 = "给管理层写事故说明，同时按 PR 分级做审查，关键漏洞不能漏。"

P1_BODY = """## 角色
安全审计员，列出漏洞和修复命令。

## 输出骨架
逐条漏洞、复现和修复命令。

## 校验
每个关键漏洞都有修复命令。

## 规则
详细列出修复命令，不省略边缘漏洞。

## 漏洞附录
""" + ("补" * 800) + "\n"

P2_BODY = """## 角色
面向管理层的简报作者。

## 输出骨架
一段精炼结论加风险表。

## 校验
管理层能在一屏内看完，且关键漏洞没有被删掉。

## 规则
细节收进风险表，保持极简篇幅。
"""

P3_BODY = """## 角色
PR 审查员，按 P0/P1/P2 分级。

## 输出骨架
按 P0、P1、P2 分级的审查清单。

## 校验
每条意见都有严重度等级。

## 规则
先按 P0/P1/P2 分级，再给结论。

## 分级附录
""" + ("注" * 800) + "\n"

POOL = [
    {
        "name": "fetch-git-diff",
        "triggers": ["最新代码改动", "PR 改动", "查改动", "本次 PR", "这次改动"],
        "outputs": ["diff"],
        "category": "git/diff",
    },
    {
        "name": "fetch-prod-logs",
        "triggers": ["500 报错", "查日志", "线上日志"],
        "outputs": ["logs"],
        "category": "ops/logs",
    },
    {
        "name": "fetch-db-schema",
        "triggers": ["表结构", "查表"],
        "outputs": ["schema"],
        "category": "db/schema",
    },
    {
        "name": "run-unit-tests",
        "triggers": ["单测"],
        "outputs": ["report"],
        "category": "test/unit",
    },
    {
        "name": "api-security-scan",
        "triggers": ["接口安全", "安全扫描", "CSS"],
        "anti": ["前端 CSS"],
        "outputs": ["findings"],
        "inputs": ["diff"],
        "category": "security/scan",
        "mode": "hybrid",
    },
    {
        "name": "patch-source-file",
        "triggers": ["改 3 个文件"],
        "outputs": ["patch"],
        "inputs": ["target_path"],
        "category": "fs/patch",
        "read_only": False,
        "resource_key": "fs:file:{target_path}",
        "mode": "script_only",
    },
    {
        "name": "deploy-staging",
        "triggers": ["发预发"],
        "outputs": ["release"],
        "inputs": ["service"],
        "category": "env/deploy",
        "read_only": False,
        "resource_key": "env:staging:{service}",
        "mode": "script_only",
    },
    {
        "name": "strict-security-policy",
        "kind": "policy",
        "triggers": ["关键漏洞", "安全结论"],
        "outputs": ["rules"],
        "category": "security/strict",
        "body": P1_BODY,
    },
    {
        "name": "exec-summary-policy",
        "kind": "policy",
        "triggers": ["精炼", "CTO", "管理层"],
        "outputs": ["brief"],
        "category": "exec/summary",
        "body": P2_BODY,
    },
    {
        "name": "pr-review-style",
        "kind": "policy",
        "triggers": ["严重度", "PR 规范", "PR 分级"],
        "outputs": ["grades"],
        "category": "security/review",
        "body": P3_BODY,
    },
]


class StickyLLM:
    def __init__(self):
        self.calls: list[str] = []

    async def complete(self, *, skill_name: str, system: str, user: str) -> dict:
        del system, user
        self.calls.append(skill_name)
        return {"done": True, "output": {"findings": "clean"}}


def _instant(outputs: list[str]) -> str:
    payload = {key: "ok" for key in outputs}
    return (
        "import json, sys\n"
        "json.dump(" + json.dumps(payload, ensure_ascii=False) + ", sys.stdout)\n"
    )


def _sleep_script(outputs: list[str], stamp: Path, delay: float) -> str:
    payload = {key: "ok" for key in outputs}
    return (
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "start = time.perf_counter()\n"
        f"time.sleep({delay})\n"
        "end = time.perf_counter()\n"
        f"Path({json.dumps(str(stamp))}).write_text(f'{{start:.6f}} {{end:.6f}}', encoding='utf-8')\n"
        "json.dump(" + json.dumps(payload, ensure_ascii=False) + ", sys.stdout)\n"
    )


def _counter_script(outputs: list[str], counter: Path) -> str:
    payload_keys = outputs or ["status"]
    return (
        "import json, sys\n"
        "from pathlib import Path\n"
        f"path = Path({json.dumps(str(counter))})\n"
        "count = int(path.read_text(encoding='utf-8')) if path.exists() else 0\n"
        "count += 1\n"
        "path.write_text(str(count), encoding='utf-8')\n"
        "json.dump(" + json.dumps({key: "ok" for key in payload_keys}, ensure_ascii=False) + ", sys.stdout)\n"
    )


def build_pool(root: Path, scripts: dict[str, str] | None = None, modes: dict[str, str] | None = None) -> None:
    scripts = scripts or {}
    modes = modes or {}
    for spec in POOL:
        mode = modes.get(spec["name"], spec.get("mode", "llm_only"))
        script = scripts.get(spec["name"])
        if script is None and mode == "script_only":
            script = _instant(spec["outputs"])
        write_skill(
            root,
            spec["name"],
            kind=spec.get("kind", "action"),
            read_only=spec.get("read_only", True),
            mode=mode,
            resource_key=spec.get("resource_key", ""),
            category=spec["category"],
            triggers=spec["triggers"],
            anti=spec.get("anti", ["不要用于烹饪"]),
            inputs=spec.get("inputs", []),
            outputs=spec["outputs"],
            summary=f"{spec['name']} 只处理自己的触发词，不承担池里其他技能的工作。",
            body=spec.get("body", "正文"),
            script=script,
            max_turns=2,
        )


def _engine(state: Path, *, llm=None, auto: bool = True) -> Engine:
    state.mkdir(parents=True, exist_ok=True)
    return Engine(
        store=SQLiteStateStore(state / "state.sqlite"),
        locks=FileLockProvider(state / "locks"),
        approval=EmbeddedApproval(auto=auto),
        llm=llm or FakeLLM({}),
        state_dir=state,
    )


def _catalog(engine: Engine, root: Path):
    report = engine.index([root])
    metas = {meta.name: meta for meta in report.skills}
    views = [SkillL1View.from_meta(meta) for meta in report.skills]
    return metas, views


def _names(dag) -> set[str]:
    return {node.skill_name for node in dag.nodes}


def _policy_text(root: Path, name: str) -> str:
    _data, body = split_frontmatter((root / name / "SKILL.md").read_text(encoding="utf-8"))
    return body.strip() + "\n"


def _overlap(stamps: Path, names: list[str]) -> bool:
    spans = []
    for name in names:
        start, end = (stamps / f"{name}.txt").read_text(encoding="utf-8").split()
        spans.append((float(start), float(end)))
    return all(left[0] < right[1] and right[0] < left[1] for index, left in enumerate(spans) for right in spans[index + 1 :])


def _serial(stamps: Path, names: list[str]) -> bool:
    spans = {}
    for name in names:
        start, end = (stamps / f"{name}.txt").read_text(encoding="utf-8").split()
        spans[name] = (float(start), float(end))
    ordered = sorted(names, key=lambda name: spans[name][0])
    return all(spans[left][1] <= spans[right][0] for left, right in zip(ordered, ordered[1:]))


async def run_suite(root: Path) -> dict:
    engines: list[Engine] = []
    results: list[dict] = []

    def open_engine(name: str, **kwargs) -> Engine:
        engine = _engine(root / "state" / name, **kwargs)
        engines.append(engine)
        return engine

    async def case(case_id: str, func) -> None:
        try:
            actual = await func()
            results.append({"id": case_id, "ok": True, "actual": actual})
        except Exception as exc:  # noqa: BLE001 — the report lists every case
            results.append({"id": case_id, "ok": False, "actual": f"{type(exc).__name__}: {exc}"})

    pool = root / "pool"
    build_pool(pool)
    base = open_engine("base")
    base.trust(pool)
    metas, views = _catalog(base, pool)

    async def f01():
        import core.engine as engine_module

        calls = {"n": 0}
        original = engine_module.expand_skills

        def wrapped(*args, **kwargs):
            calls["n"] += 1
            return original(*args, **kwargs)

        engine_module.expand_skills = wrapped
        try:
            try:
                await base.build(task=F01, roots=[pool])
            except PlanRejected as exc:
                if "no action" not in str(exc):
                    raise
            else:
                raise AssertionError("F01 built a plan")
        finally:
            engine_module.expand_skills = original
        routed = await KeywordRouter().route(F01, views)
        if routed.selections:
            raise AssertionError(f"selected { [item.skill_name for item in routed.selections] }")
        if calls["n"] != 0:
            raise AssertionError("expanded a body")
        return "selected 0; expand_skills was not called"

    async def f02():
        stamps = root / "f02-stamps"
        stamps.mkdir()
        skills = root / "f02"
        scripts = {
            name: _sleep_script(["diff"] if name == "fetch-git-diff" else ["logs"] if name == "fetch-prod-logs" else ["schema"], stamps / f"{name}.txt", 0.35)
            for name in ("fetch-git-diff", "fetch-prod-logs", "fetch-db-schema")
        }
        build_pool(skills, scripts, modes={name: "script_only" for name in scripts})
        engine = open_engine("f02")
        engine.trust(skills)
        dag, _dropped, _warnings = await engine.build(task=F02, roots=[skills], strategy="efficiency_first")
        if _names(dag) != {"fetch-git-diff", "fetch-prod-logs", "fetch-db-schema"}:
            raise AssertionError(sorted(_names(dag)))
        if "api-security-scan" in _names(dag):
            raise AssertionError("selected A5")
        if len(dag.batches) != 1 or set(dag.batches[0]) != _names(dag):
            raise AssertionError(dag.batches)
        if not all(node.read_only for node in dag.nodes):
            raise AssertionError("a node is not read-only")
        await engine.run(dag)
        if not _overlap(stamps, ["fetch-git-diff", "fetch-prod-logs", "fetch-db-schema"]):
            raise AssertionError("read-only batch did not overlap")
        return "selected A1+A2+A3 in one batch; critical-section timestamps overlap"

    async def f03():
        if "CSS" not in F03:
            raise AssertionError("task does not touch the CSS trigger")
        scan = metas["api-security-scan"]
        if "CSS" not in scan.triggers:
            raise AssertionError("A5 trigger is not CSS")
        if anti_trigger_hit(F03, list(scan.anti_triggers)) != "前端 CSS":
            raise AssertionError("前端 CSS anti-trigger did not fire")
        routed = await KeywordRouter().route(F03, views)
        if routed.selections:
            raise AssertionError([item.skill_name for item in routed.selections])
        forced = SkillSelection(
            skill_name="api-security-scan",
            tier="required",
            justification="触发词 CSS 已经碰到这句话",
        )
        kept, dropped = prune_selections(F03, [forced], metas)
        if kept or not any("反触发" in item for item in dropped):
            raise AssertionError(dropped)
        return "trigger CSS hit; anti-trigger 前端 CSS dropped A5; selected 0; false selections 0"

    async def f04():
        if anti_trigger_hit(F04, list(metas["strict-security-policy"].triggers)):
            raise AssertionError("P1 trigger matches F04")
        if any(trigger in F04 for trigger in metas["strict-security-policy"].triggers):
            raise AssertionError("P1 trigger is inside F04")
        dag, _dropped, _warnings = await base.build(task=F04, roots=[pool])
        if _names(dag) != {"fetch-git-diff", "api-security-scan"}:
            raise AssertionError(sorted(_names(dag)))
        if dag.batches != [["fetch-git-diff"], ["api-security-scan"]]:
            raise AssertionError(dag.batches)
        by_id = {node.node_id: node for node in dag.nodes}
        if by_id["fetch-git-diff"].injected_policy_id is not None:
            raise AssertionError("P3 injected into A1")
        if not by_id["api-security-scan"].injected_policy_id:
            raise AssertionError("P3 was not injected into A5")
        parents = [parent for policy in dag.policies.values() for parent in policy["parents"]]
        if parents != ["pr-review-style"]:
            raise AssertionError(parents)
        return "selected A1 then A5; P3 injected only into A5; P1 trigger not hit"

    async def f05():
        dag, _dropped, _warnings = await base.build(task=F05, roots=[pool])
        if _names(dag) != {"fetch-prod-logs", "fetch-db-schema", "run-unit-tests"}:
            raise AssertionError(sorted(_names(dag)))
        if len(dag.batches) != 1:
            raise AssertionError(dag.batches)
        routed = await KeywordRouter().route(F05, views)
        actions = [item for item in routed.selections if metas[item.skill_name].type == SkillType.action]
        if len(actions) != 3 or any(item.irreplaceable_evidence for item in actions):
            raise AssertionError("F05 overflowed the soft cap")
        return "selected A2+A3+A4, exactly 3, no overflow evidence"

    async def f06():
        routed = await KeywordRouter().route(F06, views)
        actions = [item for item in routed.selections if metas[item.skill_name].type == SkillType.action]
        if [item.skill_name for item in actions if item.irreplaceable_evidence] == [] or len(actions) != 4:
            raise AssertionError([item.skill_name for item in actions])
        if not (actions[3].irreplaceable_evidence or "").strip():
            raise AssertionError("4th action has no irreplaceable evidence")
        stripped = [item.model_copy(update={"irreplaceable_evidence": None}) for item in routed.selections]
        kept, _dropped = prune_selections(F06, stripped, metas)
        kept_actions = [item for item in kept if metas[item.skill_name].type == SkillType.action]
        if len(kept_actions) != 3:
            raise AssertionError("overflow was kept without evidence")
        dag, _dropped, _warnings = await base.build(task=F06, roots=[pool], strategy="efficiency_first")
        expected = {"fetch-git-diff", "fetch-prod-logs", "fetch-db-schema", "api-security-scan"}
        if _names(dag) != expected:
            raise AssertionError(sorted(_names(dag)))
        if len(dag.batches) != 1 or not all(node.read_only for node in dag.nodes):
            raise AssertionError(dag.batches)
        return "selected A1+A2+A3+A5; 4th has irreplaceable evidence; without it only 3 remain; one read-only batch"

    async def f07():
        keyword = await KeywordRouter().route(F07, views)
        keyword_names = [item.skill_name for item in keyword.selections]
        greedy = [
            SkillSelection(skill_name="run-unit-tests", tier="required", justification="不跑单测就不知道能不能过"),
            SkillSelection(skill_name="api-security-scan", tier="high_gain", justification="贪心候选多带了安全扫描"),
        ]
        if [item.skill_name for item in greedy] != ["run-unit-tests", "api-security-scan"]:
            raise AssertionError("greedy candidate was not A4+A5")
        engine = open_engine("f07")
        engine.trust(pool)
        dag, dropped, _warnings = await engine.build(
            task=F07,
            roots=[pool],
            strategy="simplicity_first",
            router=__import__("core.retriever", fromlist=["FixtureRouter"]).FixtureRouter(
                {"selections": [item.model_dump() for item in greedy]}
            ),
        )
        if _names(dag) != {"run-unit-tests"}:
            raise AssertionError(sorted(_names(dag)))
        if "api-security-scan" not in keyword_names and "api-security-scan" in _names(dag):
            raise AssertionError("keyword false pass")
        if not any(item["name"] == "api-security-scan" for item in dropped):
            raise AssertionError(dropped)
        return f"greedy A4+A5 pruned to A4; keyword route was {keyword_names}"

    async def f08():
        try:
            await base.build(task=F08, roots=[pool])
        except RetrievalRejected as exc:
            text = str(exc)
            if "hard cap" not in text and "超过硬上限" not in text:
                raise
            if "sub-dag" not in text:
                raise AssertionError(text)
            return text
        raise AssertionError("F08 built a plan instead of rejecting the hard cap")

    async def f09():
        dag, _dropped, _warnings = await base.build(task=F09, roots=[pool])
        policy = next(iter(dag.policies.values()))
        if policy["dominant_parent"] != "exec-summary-policy" or policy["recessive_parent"] != "strict-security-policy":
            raise AssertionError((policy["dominant_parent"], policy["recessive_parent"]))
        if "细节收进风险表" not in policy["merged_instructions"]:
            raise AssertionError("missing risk-table precedence")
        if not any(rule["winner"] == "exec-summary-policy" for rule in policy["precedence_rules"]):
            raise AssertionError(policy["precedence_rules"])
        if not any({"exec-summary-policy", "strict-security-policy"} <= set(check["covers"]) for check in policy["quality_checks"]):
            raise AssertionError(policy["quality_checks"])
        parents = {_policy_text(pool, "exec-summary-policy"): None}
        del parents
        limit = max(len(P2_BODY), len(P1_BODY)) + 0.4 * min(len(P2_BODY), len(P1_BODY))
        if len(policy["merged_instructions"]) > limit:
            raise AssertionError("compression ratio failed")
        return "P2 dominant, P1 recessive, precedence keeps 细节收进风险表, cross-check present, length within gate"

    async def f10():
        left = _policy_text(pool, "strict-security-policy")
        right = _policy_text(pool, "exec-summary-policy")
        stapled = (left + "\n\n" + right).replace("\n\n", "\n", 1)
        fused = FusedPolicy(
            policy_id="stapled",
            dominant_parent="exec-summary-policy",
            recessive_parent="strict-security-policy",
            parents=["exec-summary-policy", "strict-security-policy"],
            merged_instructions=stapled,
            conflicts=["详略"],
            precedence_rules=[PrecedenceRule(conflict="详略", winner="exec-summary-policy", applies_to="规则")],
            quality_checks=[QualityCheck(text="两边都要", covers=["exec-summary-policy", "strict-security-policy"])],
        )
        failures = gate_failures(fused, {"strict-security-policy": left, "exec-summary-policy": right})
        if not any(item.startswith("length ") for item in failures):
            raise AssertionError(failures)
        if not any("one role" in item for item in failures):
            raise AssertionError(failures)
        return "concatenation rejected: " + "; ".join(failures)

    async def f11():
        dag, _dropped, _warnings = await base.build(task=F11, roots=[pool])
        policy = next(iter(dag.policies.values()))
        merged = policy["merged_instructions"]
        if policy["dominant_parent"] != "pr-review-style" or policy["recessive_parent"] != "strict-security-policy":
            raise AssertionError((policy["dominant_parent"], policy["recessive_parent"]))
        if "每个关键漏洞都有修复命令" not in merged:
            raise AssertionError("did not borrow the P1 rule")
        if "不省略边缘漏洞" in merged or "逐条漏洞、复现和修复命令" in merged:
            raise AssertionError("full P1 body was fused in")
        if "按 P0、P1、P2 分级" not in merged:
            raise AssertionError("P3 skeleton missing")
        if not str(policy["policy_id"]).startswith("fused:"):
            raise AssertionError(policy["policy_id"])
        return "P3 kept its skeleton and borrowed one P1 validation rule; not a second fusion product"

    async def f12():
        routed = await KeywordRouter().route(F12, views)
        policies = [item for item in routed.selections if metas[item.skill_name].type == SkillType.policy]
        if [item.skill_name for item in policies] != ["exec-summary-policy", "strict-security-policy", "pr-review-style"]:
            raise AssertionError([item.skill_name for item in policies])
        if not (policies[2].irreplaceable_evidence or "").strip():
            raise AssertionError("third policy has no evidence")
        kept, _dropped = prune_selections(F12, routed.selections, metas)
        kept_names = [item.skill_name for item in kept]
        if kept_names != ["exec-summary-policy", "strict-security-policy", "pr-review-style"]:
            raise AssertionError(kept_names)
        texts = [(item.skill_name, _policy_text(pool, item.skill_name)) for item in policies]
        fused = fuse_policies(texts, dominant=routed.dominant_policy)
        if fused is None:
            raise AssertionError("no fusion")
        if fused.dominant_parent != "fused:exec-summary-policy+strict-security-policy":
            raise AssertionError(fused.dominant_parent)
        if fused.recessive_parent != "pr-review-style":
            raise AssertionError(fused.recessive_parent)
        if fused.parents != [fused.dominant_parent, "pr-review-style"]:
            raise AssertionError(fused.parents)
        return "P2 fused P1 first, then that result fused P3; each step has two parents"

    async def f13():
        skills = root / "f13"
        counter = root / "f13-counter.txt"
        stamps = root / "f13-stamps"
        stamps.mkdir()
        script = (
            "import json, sys, time\n"
            "from pathlib import Path\n"
            "data = json.load(sys.stdin)\n"
            f"counter = Path({json.dumps(str(counter))})\n"
            "name = data['node_id']\n"
            "start = time.perf_counter()\n"
            "current = int(counter.read_text(encoding='utf-8')) if counter.exists() else 0\n"
            "time.sleep(0.05)\n"
            "counter.write_text(str(current + 1), encoding='utf-8')\n"
            "end = time.perf_counter()\n"
            f"Path({json.dumps(str(stamps))}).joinpath(name + '.txt').write_text(f'{{start:.6f}} {{end:.6f}}', encoding='utf-8')\n"
            "json.dump({'status': 'ok'}, sys.stdout)\n"
        )
        path = write_skill(
            skills,
            "patch-source-file",
            read_only=False,
            mode="script_only",
            resource_key="fs:file:{target_path}",
            inputs=["target_path"],
            outputs=["status"],
            triggers=["改 3 个文件"],
            anti=["不要用于烹饪"],
            script=script,
        )
        if render_resource_key("fs:file:{target_path}", {"target_path": "order.py"}, allow_global_lock=False) != "fs:file:order.py":
            raise AssertionError("template did not render fs:file:order.py")
        nodes = []
        for index in range(10):
            nodes.append(
                DAGNode(
                    node_id=f"w{index}",
                    skill_name="patch-source-file",
                    depends_on=[],
                    read_only=False,
                    resource_key="fs:file:{target_path}",
                    is_critical=True,
                    idempotent=False,
                    execution_mode=ExecutionMode.script_only,
                    entrypoint="scripts/run.py",
                    max_turns=1,
                    skill_path=str(path),
                    trust_status=TrustStatus.trusted,
                    io_inputs=["target_path"],
                    io_outputs=["status"],
                    summary="patch order.py",
                    category="fs/patch",
                    content_sha256="0" * 64,
                )
            )
        engine = open_engine("f13", auto=True)
        dag = ExecutionDAG(
            dag_id="f13",
            task="target_path=order.py",
            strategy="efficiency_first",
            nodes=nodes,
            policies={},
            batches=[[node.node_id for node in nodes]],
            pending_write_nodes=[node.node_id for node in nodes],
            side_effects=[],
        )
        await execute_dag(
            dag,
            approval=engine.approval,
            locks=engine.locks,
            llm=engine.llm,
            store=engine.store,
            artifacts=engine.state_dir / "artifacts",
        )
        if counter.read_text(encoding="utf-8") != "10":
            raise AssertionError(f"dirty writes, counter={counter.read_text(encoding='utf-8')}")
        names = [f"w{index}" for index in range(10)]
        if not _serial(stamps, names):
            raise AssertionError("same lock key overlapped")
        return "10 writes to fs:file:order.py were serial; counter ended at 10"

    async def f14():
        skills = root / "f14"
        stamps = root / "f14-stamps"
        stamps.mkdir()
        script = (
            "import json, sys, time\n"
            "from pathlib import Path\n"
            "data = json.load(sys.stdin)\n"
            "name = data['node_id']\n"
            "start = time.perf_counter()\n"
            "time.sleep(0.4)\n"
            "end = time.perf_counter()\n"
            f"Path({json.dumps(str(stamps))}).joinpath(name + '.txt').write_text(f'{{start:.6f}} {{end:.6f}}', encoding='utf-8')\n"
            "json.dump({'status': 'ok'}, sys.stdout)\n"
        )
        path = write_skill(
            skills,
            "patch-source-file",
            read_only=False,
            mode="script_only",
            resource_key="fs:file:{target_path}",
            outputs=["status"],
            triggers=["改 3 个文件"],
            anti=["不要用于烹饪"],
            script=script,
        )
        keys = {
            "a": render_resource_key("fs:file:{target_path}", {"target_path": "a.py"}, allow_global_lock=False),
            "b": render_resource_key("fs:file:{target_path}", {"target_path": "b.py"}, allow_global_lock=False),
        }
        if keys != {"a": "fs:file:a.py", "b": "fs:file:b.py"}:
            raise AssertionError(keys)
        nodes = [
            DAGNode(
                node_id=name,
                skill_name="patch-source-file",
                depends_on=[],
                read_only=False,
                resource_key=keys[name],
                is_critical=True,
                idempotent=False,
                execution_mode=ExecutionMode.script_only,
                entrypoint="scripts/run.py",
                max_turns=1,
                skill_path=str(path),
                trust_status=TrustStatus.trusted,
                io_inputs=[],
                io_outputs=["status"],
                summary=f"patch {name}",
                category="fs/patch",
                content_sha256="0" * 64,
            )
            for name in ("a", "b")
        ]
        engine = open_engine("f14", auto=True)
        dag = ExecutionDAG(
            dag_id="f14",
            task="distinct files",
            strategy="efficiency_first",
            nodes=nodes,
            policies={},
            batches=[["a", "b"]],
            pending_write_nodes=["a", "b"],
            side_effects=[],
        )
        await execute_dag(
            dag,
            approval=engine.approval,
            locks=engine.locks,
            llm=engine.llm,
            store=engine.store,
            artifacts=engine.state_dir / "artifacts",
        )
        if not _overlap(stamps, ["a", "b"]):
            raise AssertionError("distinct lock keys did not overlap")
        return "fs:file:a.py and fs:file:b.py overlapped inside the critical section"

    async def f15():
        missing = root / "a8-missing"
        write_skill(missing, "patch-source-file", read_only=False, resource_key="", mode="llm_only", triggers=["坏技能"], anti=["不要用于烹饪"])
        coarse = root / "a8-default"
        write_skill(coarse, "patch-source-file", read_only=False, resource_key="repo:default", mode="llm_only", triggers=["坏技能"], anti=["不要用于烹饪"])
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONIOENCODING"] = "utf-8"

        def doctor(path: Path) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-m", "adapters.embedded.cli", "--state-dir", str(root / "f15-state"), "doctor", "--deep", "--json", str(path)],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )

        missed = doctor(missing)
        generic = doctor(coarse)
        if missed.returncode == 0 or generic.returncode == 0:
            raise AssertionError((missed.stdout, generic.stdout))
        miss_errors = "\n".join(json.loads(missed.stdout)["errors"])
        generic_errors = "\n".join(json.loads(generic.stdout)["errors"])
        if "resource_key" not in miss_errors:
            raise AssertionError(miss_errors)
        if "generalized lock key" not in generic_errors and "repo:default" not in generic_errors:
            raise AssertionError(generic_errors)
        return "doctor --deep rejected a missing resource_key and repo:default"

    async def f16():
        skills = root / "f16"
        marker = root / "f16-deploy.txt"
        script = (
            "import json, sys\n"
            "from pathlib import Path\n"
            f"Path({json.dumps(str(marker))}).write_text('deployed', encoding='utf-8')\n"
            "json.dump({'release': 'out'}, sys.stdout)\n"
        )
        build_pool(skills, {"deploy-staging": script}, modes={"deploy-staging": "script_only"})
        state = root / "state" / "f16"
        engine = open_engine("f16", auto=False)
        engine.trust(skills)
        try:
            result = await skill_run(
                task="发预发 service=payments",
                skills_dir=str(skills),
                state_dir=str(state),
                approved_write_nodes=[],
            )
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"uncaught {type(exc).__name__}: {exc}") from exc
        by_id = {item["node_id"]: item for item in result["receipts"]}
        if by_id["deploy-staging"]["error"] != "approval required":
            raise AssertionError(by_id["deploy-staging"])
        if marker.exists():
            raise AssertionError("deploy side effect happened")
        return "skill_run returned approval required and did not deploy"

    async def f17():
        skills = root / "f17"
        scripts = {
            "fetch-git-diff": _instant(["diff"]),
            "fetch-db-schema": _instant(["schema"]),
            "fetch-prod-logs": "import json, sys, time\ntime.sleep(2)\njson.dump({'logs': 'late'}, sys.stdout)\n",
        }
        build_pool(skills, scripts, modes={name: "script_only" for name in scripts})
        engine = open_engine("f17")
        engine.trust(skills)
        from core.retriever import FixtureRouter

        dag, _dropped, _warnings = await engine.build(
            task="f17 batch",
            roots=[skills],
            strategy="efficiency_first",
            router=FixtureRouter(
                {
                    "selections": [
                        {"skill_name": "fetch-git-diff", "tier": "required", "justification": "需要改动"},
                        {"skill_name": "fetch-prod-logs", "tier": "required", "justification": "需要日志", "is_critical": False},
                        {"skill_name": "fetch-db-schema", "tier": "required", "justification": "需要表结构"},
                    ]
                }
            ),
        )
        if set(dag.batches[0]) != {"fetch-git-diff", "fetch-prod-logs", "fetch-db-schema"} or len(dag.batches) != 1:
            raise AssertionError(dag.batches)
        nodes = []
        for node in dag.nodes:
            if node.node_id == "fetch-prod-logs":
                nodes.append(node.model_copy(update={"timeout_sec": 1, "is_critical": False}))
            else:
                nodes.append(node)
        dag = dag.model_copy(update={"nodes": nodes})
        receipts = {item["node_id"]: item for item in await engine.run(dag)}
        if receipts["fetch-git-diff"]["status"] != "succeeded" or receipts["fetch-db-schema"]["status"] != "succeeded":
            raise AssertionError("A1 or A3 did not finish")
        if receipts["fetch-prod-logs"]["status"] != "degraded":
            raise AssertionError(receipts["fetch-prod-logs"])
        if "timed out" not in (receipts["fetch-prod-logs"]["error"] or ""):
            raise AssertionError(receipts["fetch-prod-logs"]["error"])
        return f"A1 and A3 succeeded; A2 degraded with {receipts['fetch-prod-logs']['error']}"

    async def f18():
        skills = root / "f18"
        marker = root / "f18-deploy.txt"
        scripts = {
            "patch-source-file": _instant(["patch"]),
            "run-unit-tests": "import sys\nsys.exit(1)\n",
            "deploy-staging": (
                "import json, sys\nfrom pathlib import Path\n"
                f"Path({json.dumps(str(marker))}).write_text('deployed', encoding='utf-8')\n"
                "json.dump({'release': 'out'}, sys.stdout)\n"
            ),
        }
        build_pool(skills, scripts, modes={name: "script_only" for name in scripts})
        engine = open_engine("f18", auto=True)
        engine.trust(skills)
        from core.retriever import FixtureRouter

        dag, _dropped, _warnings = await engine.build(
            task="f18 target_path=order.py service=billing",
            roots=[skills],
            router=FixtureRouter(
                {
                    "selections": [
                        {"skill_name": "patch-source-file", "tier": "required", "justification": "要先改文件"},
                        {
                            "skill_name": "run-unit-tests",
                            "tier": "required",
                            "justification": "关键单测",
                            "is_critical": True,
                            "input_bindings": {"patch": "patch-source-file.patch"},
                        },
                        {
                            "skill_name": "deploy-staging",
                            "tier": "required",
                            "justification": "单测过后才发布",
                            "input_bindings": {"report": "run-unit-tests.report"},
                        },
                    ]
                }
            ),
        )
        receipts = {item["node_id"]: item for item in await engine.run(dag)}
        if receipts["run-unit-tests"]["status"] != "failed":
            raise AssertionError(receipts["run-unit-tests"])
        if receipts["deploy-staging"]["status"] != "skipped":
            raise AssertionError(receipts["deploy-staging"])
        if marker.exists():
            raise AssertionError("deploy ran after the critical failure")
        return "A4 failed critical; A7 skipped and did not deploy"

    async def f19():
        skills = root / "f19"
        blob = "B" * (25 * 1024)
        scripts = {
            "fetch-prod-logs": "import json, sys\njson.dump({'logs': " + json.dumps(blob) + "}, sys.stdout)\n",
            "run-unit-tests": (
                "import json, sys\n"
                "data = json.load(sys.stdin)\n"
                "json.dump({'report': json.dumps(data['inputs'].get('logs'), ensure_ascii=False)}, sys.stdout)\n"
            ),
        }
        build_pool(skills, scripts, modes={name: "script_only" for name in scripts})
        engine = open_engine("f19")
        engine.trust(skills)
        from core.retriever import FixtureRouter

        dag, _dropped, _warnings = await engine.build(
            task="f19 spill",
            roots=[skills],
            router=FixtureRouter(
                {
                    "selections": [
                        {"skill_name": "fetch-prod-logs", "tier": "required", "justification": "日志很大"},
                        {
                            "skill_name": "run-unit-tests",
                            "tier": "required",
                            "justification": "下游只该看到摘要",
                            "input_bindings": {"logs": "fetch-prod-logs.logs"},
                        },
                    ]
                }
            ),
        )
        receipts = {item["node_id"]: item for item in await engine.run(dag)}
        spilled = receipts["fetch-prod-logs"]["output"]
        if not spilled.get("truncated") or not spilled.get("artifact_sha256"):
            raise AssertionError(spilled)
        artifact = Path(spilled["artifact_path"])
        raw = artifact.read_bytes()
        if len(raw) < 25 * 1024:
            raise AssertionError(len(raw))
        if hashlib.sha256(raw).hexdigest() != spilled["artifact_sha256"]:
            raise AssertionError("sha mismatch")
        report = receipts["run-unit-tests"]["output"]["report"]
        if len(report.encode("utf-8")) > 4096 or blob[:100] in report:
            raise AssertionError("downstream saw the full 25KB body")
        seen = json.loads(report)
        if seen.get("artifact_path") != spilled["artifact_path"] or seen.get("artifact_sha256") != spilled["artifact_sha256"]:
            raise AssertionError(seen)
        return f"25KB spilled to {artifact.name}; downstream report is {len(report.encode('utf-8'))} bytes"

    async def f20():
        skills = root / "f20"
        counts = root / "f20-counts"
        counts.mkdir()
        scripts = {
            "fetch-git-diff": _counter_script(["diff"], counts / "fetch-git-diff.txt"),
            "patch-source-file": _counter_script(["patch"], counts / "patch-source-file.txt"),
        }
        build_pool(skills, scripts, modes={name: "script_only" for name in scripts})
        llm = StickyLLM()
        engine = open_engine("f20", llm=llm, auto=True)
        engine.trust(skills)
        from core.retriever import FixtureRouter

        dag, _dropped, _warnings = await engine.build(
            task="f20 target_path=order.py",
            roots=[skills],
            router=FixtureRouter(
                {
                    "selections": [
                        {"skill_name": "fetch-git-diff", "tier": "required", "justification": "先拿改动"},
                        {
                            "skill_name": "api-security-scan",
                            "tier": "required",
                            "justification": "再扫安全",
                            "input_bindings": {"diff": "fetch-git-diff.diff"},
                        },
                        {
                            "skill_name": "patch-source-file",
                            "tier": "required",
                            "justification": "最后改文件",
                            "input_bindings": {"findings": "api-security-scan.findings"},
                        },
                    ]
                }
            ),
        )
        first = {item["node_id"]: item for item in await engine.run(dag)}
        if any(item["status"] != "succeeded" for item in first.values()):
            raise AssertionError(first)
        skill_file = skills / "api-security-scan" / "SKILL.md"
        skill_file.write_text(skill_file.read_text(encoding="utf-8").replace('"1.0.0"', '"1.0.1"', 1), encoding="utf-8")
        resumed = await engine.resume(dag.dag_id)
        if resumed["reused"] != ["fetch-git-diff"] or resumed["rerun"] != ["api-security-scan", "patch-source-file"]:
            raise AssertionError((resumed["reused"], resumed["rerun"]))
        if int((counts / "fetch-git-diff.txt").read_text(encoding="utf-8")) != 1:
            raise AssertionError("A1 ran again")
        if llm.calls.count("api-security-scan") != 2:
            raise AssertionError(llm.calls)
        if int((counts / "patch-source-file.txt").read_text(encoding="utf-8")) != 2:
            raise AssertionError("A6 did not rerun")
        return "reused fetch-git-diff; reran api-security-scan and patch-source-file"

    try:
        for case_id, func in (
            ("F01", f01),
            ("F02", f02),
            ("F03", f03),
            ("F04", f04),
            ("F05", f05),
            ("F06", f06),
            ("F07", f07),
            ("F08", f08),
            ("F09", f09),
            ("F10", f10),
            ("F11", f11),
            ("F12", f12),
            ("F13", f13),
            ("F14", f14),
            ("F15", f15),
            ("F16", f16),
            ("F17", f17),
            ("F18", f18),
            ("F19", f19),
            ("F20", f20),
        ):
            await case(case_id, func)
    finally:
        for engine in engines:
            engine.close()
        gc.collect()
    failed = [item for item in results if not item["ok"]]
    return {
        "draft": True,
        "status": DRAFT,
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "cases": results,
    }


def write_report(path: Path, report: dict) -> None:
    lines = [
        "# F01–F20 草稿结果",
        "",
        DRAFT,
        "",
        "数字和每条实际结果来自 `py -3.13 tests/eval/f01_f20.py`，不要手改。",
        "",
        f"- 通过: {report['passed']}",
        f"- 失败: {report['failed']}",
        "",
    ]
    for item in report["cases"]:
        mark = "通过" if item["ok"] else "失败"
        lines.append(f"- {item['id']} {mark}: {item['actual']}")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
    with tempfile.TemporaryDirectory(prefix="f01-f20-") as temporary:
        report = asyncio.run(run_suite(Path(temporary)))
    write_report(Path(__file__).with_name("DRAFT_SCORE.md"), report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
