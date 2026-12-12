"""Draft recall and speedup for the v1.2 fixture. Not a final sign-off.

Scores printed here are the only scores to quote. Do not edit the numbers by
hand. If a target is missed, change the fixture or the router, not the target.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.embedded.runtime import make_engine
from tests.factory import write_skill

TARGET_RECALL = 0.95
TARGET_FALSE_SELECTION = 0.10
TARGET_SPEEDUP = 1.8
SLEEP_SECONDS = 0.3


def trigger_of(name: str) -> str:
    return f"«need:{name}»"


def anti_of(name: str) -> str:
    return f"«block:{name}»"


def load_spec() -> dict:
    spec = json.loads(Path(__file__).with_name("tasks.json").read_text(encoding="utf-8"))
    skills = {}
    for item in spec["skills"]:
        name = item["name"]
        skills[name] = {
            "name": name,
            "kind": item["kind"],
            "trigger": trigger_of(name),
            "anti": anti_of(name),
        }
    spec["by_name"] = skills
    return spec


def render_task(task: dict, skills: dict[str, dict]) -> str:
    parts = ["请只做这些事："]
    for name in task["truth"]:
        parts.append(f"需要{skills[name]['trigger']}。")
    parts.append("这些干扰项不要做：")
    for name in task["distractors"]:
        parts.append(f"虽然提到{skills[name]['trigger']}，但是{skills[name]['anti']}。")
    return "".join(parts)


def validate(spec: dict) -> list[str]:
    problems: list[str] = []
    skills: dict[str, dict] = spec["by_name"]
    if len(skills) < 20:
        problems.append(f"skill library has {len(skills)} skills, need at least 20")
    if len(spec["tasks"]) != 20:
        problems.append(f"expected 20 tasks, found {len(spec['tasks'])}")
    triggers = [item["trigger"] for item in skills.values()]
    antis = [item["anti"] for item in skills.values()]
    for left in triggers:
        for right in triggers:
            if left != right and left in right:
                problems.append(f"trigger {left} is a substring of {right}")
        for anti in antis:
            if left in anti:
                problems.append(f"trigger {left} is a substring of anti {anti}")
    for task in spec["tasks"]:
        truth = task["truth"]
        distractors = task["distractors"]
        if set(truth) & set(distractors):
            problems.append(f"{task['id']} lists a distractor that is also ground truth")
        unknown = [name for name in truth + distractors if name not in skills]
        if unknown:
            problems.append(f"{task['id']} names unknown skills {unknown}")
            continue
        actions = [name for name in truth if skills[name]["kind"] == "action"]
        policies = [name for name in truth if skills[name]["kind"] == "policy"]
        if not 1 <= len(actions) <= 3:
            problems.append(f"{task['id']} has {len(actions)} actions")
        if len(policies) > 2:
            problems.append(f"{task['id']} has {len(policies)} policies")
        text = render_task(task, skills)
        for name in truth:
            if skills[name]["trigger"] not in text:
                problems.append(f"{task['id']} text misses trigger of {name}")
            if skills[name]["anti"] in text:
                problems.append(f"{task['id']} text contains the anti-trigger of truth skill {name}")
        for name in distractors:
            if skills[name]["trigger"] not in text or skills[name]["anti"] not in text:
                problems.append(f"{task['id']} distractor {name} is not blocked by its anti-trigger")
        for name, skill in skills.items():
            if name in truth or name in distractors:
                continue
            if skill["trigger"] in text:
                problems.append(f"{task['id']} accidentally contains trigger of {name}")
    return problems


def _policy_body(name: str) -> str:
    return (
        f"## 角色\n{name} 只守一条规则。\n\n"
        f"## 输出骨架\n{name} 用一套清单。\n\n"
        f"## 校验\n检查 {name} 是否完成。\n\n"
        f"## 规则\n{name} 的规则优先于其它说法。\n"
    )


def _selected(dag) -> set[str]:
    names = {node.skill_name for node in dag.nodes}
    for policy in dag.policies.values():
        names.update(policy.get("parents") or [])
    return names


def materialize(root: Path, skills: dict[str, dict]) -> None:
    for skill in skills.values():
        body = _policy_body(skill["name"]) if skill["kind"] == "policy" else "正文"
        write_skill(
            root,
            skill["name"],
            kind=skill["kind"],
            triggers=[skill["trigger"]],
            anti=[skill["anti"]],
            summary=f"{skill['name']} 只处理 {skill['trigger']}，不负责其它步骤。",
            body=body,
        )


async def score_recall(spec: dict, library: Path, state: Path) -> dict:
    skills = spec["by_name"]
    materialize(library, skills)
    engine = make_engine(state)
    engine.trust(library)
    hit = 0
    truth_total = 0
    false_total = 0
    selected_total = 0
    rows = []
    try:
        for task in spec["tasks"]:
            text = render_task(task, skills)
            dag, dropped, _warnings = await engine.build(
                task=text,
                roots=[library],
                strategy="simplicity_first",
            )
            got = _selected(dag)
            truth = set(task["truth"])
            reasons = {item["name"]: item["reason"] for item in dropped}
            blocked = []
            for name in task["distractors"]:
                reason = reasons.get(name, "")
                blocked.append({"name": name, "reason": reason, "blocked": reason.startswith("反触发")})
            hit += len(got & truth)
            truth_total += len(truth)
            false_total += len(got - truth)
            selected_total += len(got)
            rows.append(
                {
                    "id": task["id"],
                    "truth": sorted(truth),
                    "selected": sorted(got),
                    "missed": sorted(truth - got),
                    "extra": sorted(got - truth),
                    "distractors": blocked,
                }
            )
    finally:
        engine.close()
    recall = hit / truth_total if truth_total else 0.0
    false_rate = false_total / selected_total if selected_total else 1.0
    return {
        "recall": recall,
        "false_selection_rate": false_rate,
        "hit": hit,
        "truth_total": truth_total,
        "false_total": false_total,
        "selected_total": selected_total,
        "tasks": rows,
    }


def _sleep_script(path: Path) -> str:
    return (
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "start = time.perf_counter()\n"
        f"time.sleep({SLEEP_SECONDS})\n"
        "end = time.perf_counter()\n"
        f"Path({json.dumps(str(path))}).write_text(f'{{start:.6f}} {{end:.6f}}', encoding='utf-8')\n"
        "json.dump({'status': 'ok'}, sys.stdout)\n"
    )


async def score_speed(root: Path, state: Path) -> dict:
    names = ["pace-a", "pace-b", "pace-c"]
    stamps = root.parent / "stamps"
    stamps.mkdir()
    for name in names:
        write_skill(
            root,
            name,
            mode="script_only",
            triggers=[trigger_of(name)],
            anti=[anti_of(name)],
            summary=f"{name} 只读休眠约 {SLEEP_SECONDS} 秒，用来测并行。",
            script=_sleep_script(stamps / f"{name}.txt"),
        )
    engine = make_engine(state)
    engine.trust(root)

    async def run_task(text: str) -> float:
        dag, _dropped, _warnings = await engine.build(
            task=text,
            roots=[root],
            strategy="efficiency_first",
        )
        started = time.perf_counter()
        receipts = await engine.run(dag)
        elapsed = time.perf_counter() - started
        failed = [item["node_id"] for item in receipts if item["status"] != "succeeded"]
        if failed:
            raise RuntimeError(f"speed nodes failed: {failed}")
        return elapsed

    try:
        serial = 0.0
        for name in names:
            serial += await run_task(f"串行计时需要{trigger_of(name)}。")
        parallel = await run_task("并行计时" + "".join(f"需要{trigger_of(name)}。" for name in names))
    finally:
        engine.close()
    spans = {}
    for name in names:
        start, end = (stamps / f"{name}.txt").read_text(encoding="utf-8").split()
        spans[name] = (float(start), float(end))
    values = list(spans.values())
    overlapped = all(
        left[0] < right[1] and right[0] < left[1]
        for index, left in enumerate(values)
        for right in values[index + 1 :]
    )
    return {
        "nodes": names,
        "sleep_seconds": SLEEP_SECONDS,
        "serial_seconds": serial,
        "parallel_seconds": parallel,
        "speedup": serial / parallel if parallel else 0.0,
        "overlapped": overlapped,
        "spans": {name: {"start": start, "end": end} for name, (start, end) in spans.items()},
    }


def write_report(path: Path, report: dict) -> None:
    text = "\n".join(
        [
            "# 草稿评分",
            "",
            "待负责人修改。这不是最终签收。下面的数字是 `py -3.13 tests/eval/score_eval.py` 这次跑出来的，不要手改。",
            "",
            f"- 召回率: {report['recall']:.6f}（目标 ≥ {TARGET_RECALL}）",
            f"- 误选率: {report['false_selection_rate']:.6f}（目标 ≤ {TARGET_FALSE_SELECTION}）",
            f"- 加速比: {report['speedup']:.6f}（目标 ≥ {TARGET_SPEEDUP}，串行时间 / 并行时间）",
            f"- 串行秒数: {report['serial_seconds']:.6f}",
            f"- 并行秒数: {report['parallel_seconds']:.6f}",
            f"- 技能数: {report['skill_count']}",
            f"- 题数: {report['task_count']}",
            f"- 达标: {'是' if report['met'] else '否'}",
            "",
            "召回率 = 选中的真值技能数 / 真值技能数。误选率 = 选中但不在真值里的技能数 / 选中技能数。加速比是 3 个互不依赖的只读 script 各睡眠约 0.3 秒时，逐个执行的墙钟之和除以同批执行的墙钟。",
            "",
        ]
    )
    path.write_text(text, encoding="utf-8")


def main() -> int:
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
    spec = load_spec()
    problems = validate(spec)
    if problems:
        print(json.dumps({"draft": True, "problems": problems}, ensure_ascii=False, indent=2))
        return 2
    with tempfile.TemporaryDirectory(prefix="sk-orch-eval-") as temporary:
        root = Path(temporary)
        recall = asyncio.run(score_recall(spec, root / "library", root / "recall-state"))
        speed = asyncio.run(score_speed(root / "pace", root / "pace-state"))
    met = (
        recall["recall"] >= TARGET_RECALL
        and recall["false_selection_rate"] <= TARGET_FALSE_SELECTION
        and speed["speedup"] >= TARGET_SPEEDUP
        and speed["overlapped"]
    )
    report = {
        "draft": True,
        "status": "待负责人修改，不是最终签收",
        "recall": recall["recall"],
        "false_selection_rate": recall["false_selection_rate"],
        "speedup": speed["speedup"],
        "serial_seconds": speed["serial_seconds"],
        "parallel_seconds": speed["parallel_seconds"],
        "overlapped": speed["overlapped"],
        "sleep_seconds": speed["sleep_seconds"],
        "skill_count": len(spec["by_name"]),
        "task_count": len(spec["tasks"]),
        "met": met,
        "targets": {
            "recall": TARGET_RECALL,
            "false_selection_rate": TARGET_FALSE_SELECTION,
            "speedup": TARGET_SPEEDUP,
        },
        "definition": {
            "recall": "选中的真值技能数 / 真值技能数",
            "false_selection_rate": "选中但不在真值里的技能数 / 选中技能数",
            "speedup": "串行墙钟 / 并行墙钟",
        },
        "hit": recall["hit"],
        "truth_total": recall["truth_total"],
        "false_total": recall["false_total"],
        "selected_total": recall["selected_total"],
        "tasks": recall["tasks"],
        "speed_nodes": speed["nodes"],
    }
    write_report(Path(__file__).with_name("DRAFT_SCORE.md"), report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if met else 1


if __name__ == "__main__":
    raise SystemExit(main())
