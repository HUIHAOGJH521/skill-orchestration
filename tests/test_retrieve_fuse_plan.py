from pathlib import Path

import pytest

from core.errors import FusionRejected, PlanRejected, RetrievalRejected
from core.fuser import FusedPolicy, QualityCheck, accept_fusion, fuse_pair, fuse_policies, gate_failures
from core.planner import plan_dag
from core.retriever import SkillSelection, expand_skills, prune_selections
from core.schema import SkillType
from tests.factory import load_meta, write_skill


def _selection(name: str, tier: str = "high_gain", evidence: str | None = None) -> SkillSelection:
    return SkillSelection(
        skill_name=name,
        tier=tier,
        justification=f"缺少 {name} 会丢掉这一步",
        irreplaceable_evidence=evidence,
    )


def _metas(tmp_path: Path, count: int, kind: str = "action"):
    metas = {}
    for index in range(count):
        path = write_skill(tmp_path, f"skill-{index}", kind=kind, category=f"group/{kind}")
        metas[f"skill-{index}"] = load_meta(path)
    return metas


def test_soft_cap_trims_without_evidence_and_hard_cap_keeps_evidence(tmp_path: Path):
    metas = _metas(tmp_path, 7)
    task = "nothing matches the anti triggers"
    four = [_selection(f"skill-{index}") for index in range(4)]
    kept, dropped = prune_selections(task, four, metas)
    assert [item.skill_name for item in kept] == ["skill-0", "skill-1", "skill-2"]
    assert any("skill-3" in item for item in dropped)

    evidenced = [_selection(f"skill-{index}", evidence=f"only skill-{index} can do this") for index in range(4)]
    kept, dropped = prune_selections(task, evidenced, metas)
    assert len(kept) == 4
    assert dropped == []

    six = [_selection(f"skill-{index}", evidence="irreplaceable") for index in range(6)]
    kept, _dropped = prune_selections(task, six, metas)
    assert len(kept) == 6

    seven = [_selection(f"skill-{index}", evidence="irreplaceable") for index in range(7)]
    with pytest.raises(RetrievalRejected, match="hard cap"):
        prune_selections(task, seven, metas)


def test_policy_soft_and_hard_caps(tmp_path: Path):
    metas = _metas(tmp_path / "policies", 4, kind="policy")
    task = "go"
    three = [
        _selection("skill-0", tier="required"),
        _selection("skill-1", tier="required"),
        _selection("skill-2", tier="high_gain", evidence="the third policy catches a hole the first two miss"),
    ]
    kept, _dropped = prune_selections(task, three, metas)
    assert len(kept) == 3
    assert all(metas[item.skill_name].type == SkillType.policy for item in kept)

    four = [_selection(f"skill-{index}", evidence="needed") for index in range(4)]
    with pytest.raises(RetrievalRejected, match="hard cap"):
        prune_selections(task, four, metas)


def test_byte_budget_truncates_and_cycle_stops(tmp_path: Path):
    body = "甲" * 800
    path = write_skill(tmp_path, "big", body=body)
    meta = load_meta(path)
    expanded = expand_skills(
        [SkillSelection(skill_name="big", tier="required", justification="正文里有约束", needed_references=[])],
        {"big": meta},
        budget=100,
    )
    assert expanded["big"].truncated is True
    assert expanded["big"].byte_size <= 100
    assert "甲" in expanded["big"].text

    root = tmp_path / "cycle"
    skill = root / "loop"
    skill.mkdir(parents=True)
    (skill / "references").mkdir()
    (skill / "references" / "a.md").write_text("见 (references/b.md)\n", encoding="utf-8")
    (skill / "references" / "b.md").write_text("回到 (references/a.md)\n", encoding="utf-8")
    write_skill(root, "loop", body="起点 (references/a.md)")
    meta = load_meta(skill / "SKILL.md")
    expanded = expand_skills(
        [
            SkillSelection(
                skill_name="loop",
                tier="required",
                justification="需要这份参考",
                needed_references=["references/a.md"],
            )
        ],
        {"loop": meta},
        budget=8000,
    )
    assert expanded["loop"].cycles
    assert "references/a.md" in expanded["loop"].text or expanded["loop"].cycles


def test_four_gates_reject_concatenation():
    left = _policy_text("alpha", "严格列出失败用例")
    right = _policy_text("beta", "可以省略失败用例")
    concat = left + "\n" + right
    fused = FusedPolicy(
        policy_id="concat",
        dominant_parent="alpha",
        recessive_parent="beta",
        parents=["alpha", "beta"],
        conflicts=["规则 differs between alpha and beta"],
        precedence_rules=[],
        merged_instructions=concat,
        quality_checks=[QualityCheck(text="only alpha", covers=["alpha"])],
    )
    failures = gate_failures(fused, {"alpha": left, "beta": right})
    assert any(item.startswith("length") for item in failures)
    assert any("one role" in item for item in failures)
    assert any("precedence_rules" in item for item in failures)
    assert any("quality_checks" in item for item in failures)
    with pytest.raises(FusionRejected):
        accept_fusion(fused, {"alpha": left, "beta": right})

    legal = fuse_pair("alpha", left, "beta", right)
    assert legal.merged_instructions != concat
    assert left.strip() + "\n" + right.strip() not in legal.merged_instructions
    accept_fusion(legal, {"alpha": left, "beta": right})
    assert any(rule.winner == "alpha" for rule in legal.precedence_rules)


def test_pairwise_reduction_stops_at_a_failed_gate():
    docs = [(name, _policy_text(name, f"rule from {name}")) for name in ("one", "two", "three")]
    fused = fuse_policies(docs, dominant="one")
    assert fused is not None
    assert fused.policy_id.startswith("fused:")
    assert "three" in fused.parents


def test_planner_cycle_bindings_and_strategies(tmp_path: Path):
    left = load_meta(write_skill(tmp_path, "left", depends=["right"], outputs=["out"], inputs=[]))
    right = load_meta(write_skill(tmp_path, "right", depends=["left"], outputs=["out"], inputs=[]))
    selections = [
        SkillSelection(skill_name="left", tier="required", justification="需要 left"),
        SkillSelection(skill_name="right", tier="required", justification="需要 right"),
    ]
    with pytest.raises(PlanRejected, match="cycle"):
        plan_dag(
            task="t",
            strategy="efficiency_first",
            selections=selections,
            metas={"left": left, "right": right},
            policy=None,
            policy_names=[],
            policy_targets=None,
        )

    producer = load_meta(
        write_skill(tmp_path, "build-api", category="backend/auth", outputs=["diff"], inputs=["task"])
    )
    review = load_meta(
        write_skill(
            tmp_path,
            "review-diff",
            category="backend/review",
            inputs=["diff"],
            outputs=["notes"],
        )
    )
    extra = load_meta(write_skill(tmp_path, "extra-notes", category="docs/notes", outputs=["notes"]))
    metas = {"build-api": producer, "review-diff": review, "extra-notes": extra}
    selections = [
        SkillSelection(skill_name="build-api", tier="required", justification="不改就没有鉴权"),
        SkillSelection(skill_name="review-diff", tier="high_gain", justification="少一道检查"),
        SkillSelection(skill_name="extra-notes", tier="high_gain", justification="多一段说明"),
    ]
    simple = plan_dag(
        task="补鉴权",
        strategy="simplicity_first",
        selections=selections,
        metas=metas,
        policy=None,
        policy_names=[],
        policy_targets=None,
    )
    assert [node.node_id for node in simple.nodes] == ["build-api"]

    fast = plan_dag(
        task="补鉴权",
        strategy="efficiency_first",
        selections=selections[:2],
        metas=metas,
        policy=None,
        policy_names=[],
        policy_targets=None,
    )
    assert fast.batches == [["build-api", "review-diff"]]

    quality = plan_dag(
        task="补鉴权",
        strategy="quality_first",
        selections=selections[:2],
        metas=metas,
        policy=None,
        policy_names=[],
        policy_targets=None,
    )
    assert quality.batches == [["build-api"], ["review-diff"]]
    review_node = next(node for node in quality.nodes if node.node_id == "review-diff")
    assert review_node.input_bindings["diff"] == "build-api.diff"
    assert review_node.is_critical is False

    clash_a = load_meta(write_skill(tmp_path, "clash-a", conflicts=["clash-b"]))
    clash_b = load_meta(write_skill(tmp_path, "clash-b"))
    with pytest.raises(PlanRejected, match="mutually exclusive"):
        plan_dag(
            task="t",
            strategy="efficiency_first",
            selections=[
                SkillSelection(skill_name="clash-a", tier="required", justification="需要 a"),
                SkillSelection(skill_name="clash-b", tier="required", justification="需要 b"),
            ],
            metas={"clash-a": clash_a, "clash-b": clash_b},
            policy=None,
            policy_names=[],
            policy_targets=None,
        )


def _policy_text(name: str, rule: str) -> str:
    pad = "补充约束。" * 30
    return (
        f"## 角色\n{name} 提供唯一角色。{pad}\n\n"
        f"## 输出骨架\n{name} 只保留一套清单。{pad}\n\n"
        f"## 校验\n检查 {name} 的完成标准。{pad}\n\n"
        f"## 规则\n{rule}\n"
    )


def _policy_with_repeat(name: str, rule: str, sentence: str, times: int, phrase: str = "") -> str:
    pad = sentence * times
    extra = phrase * times
    return (
        f"## 角色\n{name} 提供唯一角色。{pad}\n\n"
        f"## 输出骨架\n{name} 只保留一套清单。{extra}\n\n"
        f"## 校验\n检查 {name} 的完成标准。\n\n"
        f"## 规则\n{rule}\n"
    )


def test_fusion_keeps_one_copy_of_a_repeated_sentence():
    sentence = "补充约束。"
    phrase = "再看一遍"
    left = _policy_with_repeat("alpha", "失败用例必须保留", sentence, 40, phrase)
    right = _policy_with_repeat("beta", "可以删掉失败用例", sentence, 40, phrase)
    assert left.count(sentence) == 40
    assert left.count(phrase) == 40
    fused = fuse_pair("alpha", left, "beta", right)
    assert fused.merged_instructions.count(sentence) == 1
    assert fused.merged_instructions.count(phrase) == 1
    assert "失败用例必须保留" in fused.merged_instructions
    assert "可以删掉失败用例" not in fused.merged_instructions
    assert fused.merged_instructions.count("## 角色") == 1
    assert fused.merged_instructions.count("## 输出骨架") == 1
    assert fused.merged_instructions.count("## 校验") == 1
    assert gate_failures(fused, {"alpha": left, "beta": right}) == []
    assert any(rule.winner == "alpha" for rule in fused.precedence_rules)
    assert any({"alpha", "beta"} <= set(check.covers) for check in fused.quality_checks)


def test_fusion_gate_failure_is_named():
    left = _policy_text("alpha", "严格列出失败用例")
    right = _policy_text("beta", "可以省略失败用例")
    fused = FusedPolicy(
        policy_id="concat",
        dominant_parent="alpha",
        recessive_parent="beta",
        parents=["alpha", "beta"],
        conflicts=["规则 differs between alpha and beta"],
        precedence_rules=[],
        merged_instructions=left + "\n" + right,
        quality_checks=[QualityCheck(text="only alpha", covers=["alpha"])],
    )
    with pytest.raises(FusionRejected, match="融合门禁失败"):
        accept_fusion(fused, {"alpha": left, "beta": right})


def test_omissions_distinguish_anti_trigger_missing_trigger_and_soft_cap(tmp_path: Path):
    import asyncio

    from adapters.embedded.approval import EmbeddedApproval
    from adapters.embedded.llm import FakeLLM
    from adapters.embedded.locking import FileLockProvider
    from adapters.embedded.sqlite_store import SQLiteStateStore
    from core.engine import Engine

    skills = tmp_path / "skills"
    for index in range(4):
        write_skill(skills, f"skill-{index}", triggers=["go"], anti=["不要做别的"])
    write_skill(skills, "css-review", triggers=["审查样式"], anti=["不要改样式"])
    write_skill(skills, "side-note", triggers=["别的词"], anti=["不要碰"])
    state = tmp_path / "state"
    state.mkdir()
    engine = Engine(
        store=SQLiteStateStore(state / "state.sqlite"),
        locks=FileLockProvider(state / "locks"),
        approval=EmbeddedApproval(set(), auto=False),
        llm=FakeLLM({}),
        state_dir=state,
    )
    engine.trust(skills)
    dag, dropped, _warnings = asyncio.run(
        engine.build(task="go，不要改样式", roots=[skills], strategy="efficiency_first")
    )
    by_name = {item["name"]: item["reason"] for item in dropped}
    assert set(by_name) == {"css-review", "side-note", "skill-3"}
    assert by_name["css-review"].startswith("反触发命中")
    assert "不要改样式" in by_name["css-review"]
    assert "审查样式" not in by_name["css-review"]
    assert by_name["side-note"].startswith("触发词未出现")
    assert "别的词" in by_name["side-note"]
    assert "反触发命中" not in by_name["side-note"]
    assert by_name["skill-3"].startswith("超过软上限")
    assert "触发词未出现" not in by_name["skill-3"]
    entered = {node.skill_name for node in dag.nodes}
    assert entered == {"skill-0", "skill-1", "skill-2"}
    assert {item["name"] for item in dropped}.isdisjoint(entered)
