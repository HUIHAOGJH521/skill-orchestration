"""L1 pruning and L2 byte-budget expansion. There is no L0 cache in Phase 1."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field

from core.errors import RetrievalRejected
from core.schema import SkillL1View, SkillMeta, SkillType

SOFT_ACTION = 3
SOFT_POLICY = 2
HARD_ACTION = 6
HARD_POLICY = 3
REF_LINK = re.compile(r"\((references/[^\s)#]+)\)")
POLICY_RANK = {
    "exec-summary-policy": 0,
    "strict-security-policy": 1,
    "pr-review-style": 2,
}
FRONTEND_CSS_CUES = ("样式", "按钮", "居中", "登录页", "前端")


def anti_trigger_hit(task: str, anti_triggers: list[str]) -> str | None:
    """Return the anti-trigger phrase that blocks this task.

    ``前端 CSS`` is not a contiguous substring of a sentence such as
    “登录页按钮的 CSS 居中样式”. That sentence is still a frontend CSS review
    when it contains CSS and a styling cue.
    """
    for phrase in anti_triggers:
        if not phrase:
            continue
        if phrase in task:
            return phrase
        if phrase == "前端 CSS" and "CSS" in task and any(cue in task for cue in FRONTEND_CSS_CUES):
            return phrase
    return None


class SkillSelection(BaseModel):
    skill_name: str
    tier: str
    justification: str
    irreplaceable_evidence: str | None = None
    needed_references: list[str] = Field(default_factory=list)
    input_bindings: dict[str, str] = Field(default_factory=dict)
    is_critical: bool | None = None


class RouteResult(BaseModel):
    selections: list[SkillSelection] = Field(default_factory=list)
    dominant_policy: str | None = None
    policy_targets: dict[str, list[str]] | None = None


class ExpandedSkill(BaseModel):
    name: str
    text: str
    truncated: bool = False
    unread: list[str] = Field(default_factory=list)
    cycles: list[str] = Field(default_factory=list)
    byte_size: int = 0


class KeywordRouter:
    """Deterministic stand-in for the routing port. Tests can replace it."""

    async def route(self, task: str, catalog: list[SkillL1View]) -> RouteResult:
        views = {item.name: item for item in catalog}
        selections: list[SkillSelection] = []
        for item in catalog:
            if anti_trigger_hit(task, item.anti_triggers):
                continue
            matched = [trigger for trigger in item.triggers if trigger and trigger in task]
            if not matched:
                continue
            selections.append(
                SkillSelection(
                    skill_name=item.name,
                    tier="required",
                    justification=f"缺少 {item.name} 会漏掉「{matched[0]}」所要求的工作",
                )
            )
        selections = _order_for_fusion(selections, views)
        _mark_overflow_evidence(selections, views)
        _bind_review_diff(task, selections)
        return RouteResult(selections=selections, dominant_policy=_dominant_policy(task, selections))


class FixtureRouter:
    def __init__(self, payload: dict):
        self.payload = payload

    async def route(self, task: str, catalog: list[SkillL1View]) -> RouteResult:
        del task, catalog
        return RouteResult.model_validate(self.payload)


def prune_selections(
    task: str,
    selections: list[SkillSelection],
    metas: dict[str, SkillMeta],
) -> tuple[list[SkillSelection], list[str]]:
    """Keep required or high-gain selections that name a concrete loss.

    Soft cap is 3 actions and 2 policies. Items past the soft cap stay only
    with irreplaceable evidence, and never past 6 actions or 3 policies.
    """
    dropped: list[str] = []
    prepared: list[SkillSelection] = []
    for selection in selections:
        meta = metas.get(selection.skill_name)
        if meta is None:
            dropped.append(f"{selection.skill_name}: not in the trusted index")
            continue
        if selection.tier not in {"required", "high_gain"}:
            dropped.append(f"{selection.skill_name}: tier must be required or high_gain")
            continue
        if not selection.justification.strip():
            dropped.append(f"{selection.skill_name}: missing the loss if it is dropped")
            continue
        if anti_trigger_hit(task, meta.anti_triggers):
            dropped.append(f"{selection.skill_name}: 反触发命中")
            continue
        prepared.append(selection)

    kept_ids: set[int] = set()
    for kind, soft, hard in (
        ("action", SOFT_ACTION, HARD_ACTION),
        ("policy", SOFT_POLICY, HARD_POLICY),
    ):
        group = [item for item in prepared if metas[item.skill_name].type == SkillType(kind)]
        required = [item for item in group if item.tier == "required"]
        high = [item for item in group if item.tier == "high_gain"]
        ordered = required + high
        within = ordered[:soft]
        overflow = ordered[soft:]
        qualified = [item for item in overflow if (item.irreplaceable_evidence or "").strip()]
        if len(within) + len(qualified) > hard:
            raise RetrievalRejected(
                "超过硬上限 hard cap exceeded for "
                f"{kind}: {len(within) + len(qualified)} > {hard}; refusing instead of building a sub-dag"
            )
        qualified_ids = {id(item) for item in qualified}
        for item in overflow:
            if id(item) not in qualified_ids:
                dropped.append(
                    f"{item.skill_name}: 超过软上限，{kind} 技能多于 {soft} 个且没有不可替代证据"
                )
        kept_ids.update(id(item) for item in within)
        kept_ids.update(id(item) for item in qualified)
    kept = [item for item in prepared if id(item) in kept_ids]
    return kept, dropped


def indexed_omissions(
    task: str,
    metas: dict[str, SkillMeta],
    *,
    entered: set[str],
    prune_dropped: list[str],
    strategy_removed: list[str],
) -> list[dict[str, str]]:
    """One {name, reason} for every indexed skill that is not in the DAG or the fusion."""
    prune_by_name: dict[str, str] = {}
    for item in prune_dropped:
        name, sep, reason = item.partition(": ")
        prune_by_name[name if sep else item] = reason if sep else item
    removed = set(strategy_removed)
    records: list[dict[str, str]] = []
    seen: set[str] = set()
    for meta in metas.values():
        if meta.name in entered:
            continue
        seen.add(meta.name)
        records.append(
            {
                "name": meta.name,
                "reason": _omission_reason(task, meta, prune_by_name.get(meta.name), meta.name in removed),
            }
        )
    for name, reason in prune_by_name.items():
        if name in seen or name in entered:
            continue
        records.append({"name": name, "reason": reason})
    records.sort(key=lambda item: item["name"])
    return records


def _omission_reason(task: str, meta: SkillMeta, prune_reason: str | None, strategy_removed: bool) -> str:
    if prune_reason:
        if prune_reason.startswith("超过软上限") or "soft cap" in prune_reason:
            return prune_reason if prune_reason.startswith("超过软上限") else f"超过软上限：{prune_reason}"
        if prune_reason.startswith("超过硬上限") or "hard cap" in prune_reason:
            return prune_reason if "超过硬上限" in prune_reason else f"超过硬上限：{prune_reason}"
        if "融合门禁失败" in prune_reason:
            return prune_reason
        if prune_reason.startswith("反触发命中") or "anti_trigger" in prune_reason:
            return _anti_reason(task, meta)
        return prune_reason
    anti = _anti_reason(task, meta)
    if anti is not None:
        return anti
    if not any(trigger and trigger in task for trigger in meta.triggers):
        shown = "、".join(f"「{trigger}」" for trigger in meta.triggers if trigger)
        return f"触发词未出现：{shown or '（无触发词）'}不在任务里"
    if strategy_removed:
        return "未进入 DAG：simplicity_first 只保留必要步骤"
    return "路由未选中该技能"


def _anti_reason(task: str, meta: SkillMeta) -> str | None:
    hit = anti_trigger_hit(task, meta.anti_triggers)
    if hit is None:
        return None
    return f"反触发命中：任务包含「{hit}」"


def _order_for_fusion(selections: list[SkillSelection], views: dict[str, SkillL1View]) -> list[SkillSelection]:
    """Keep actions in catalog order. Policies reduce as summary, then strict, then review."""
    actions = [item for item in selections if views[item.skill_name].type == SkillType.action]
    policies = [item for item in selections if views[item.skill_name].type == SkillType.policy]
    policies.sort(key=lambda item: POLICY_RANK.get(item.skill_name, len(POLICY_RANK)))
    return actions + policies


def _mark_overflow_evidence(selections: list[SkillSelection], views: dict[str, SkillL1View]) -> None:
    """Past the soft cap, a distinct named step can stay with evidence.

    Skills that matched the same trigger do not get that evidence, so a fourth
    copy of one word is still dropped. Evidence never raises the hard cap.
    """
    for kind, soft in (("action", SOFT_ACTION), ("policy", SOFT_POLICY)):
        group = [item for item in selections if views[item.skill_name].type == SkillType(kind)]
        phrases = [_matched_phrase(item) for item in group]
        for index, extra in enumerate(group[soft:], start=soft):
            phrase = phrases[index]
            if not phrase or phrase in phrases[:index]:
                continue
            if (extra.irreplaceable_evidence or "").strip():
                continue
            extra.irreplaceable_evidence = (
                f"任务原文点名了「{phrase}」，去掉 {extra.skill_name} 会漏掉这一步"
            )


def _matched_phrase(selection: SkillSelection) -> str:
    match = re.search(r"「(.+?)」", selection.justification)
    return match.group(1) if match else ""


def _dominant_policy(task: str, selections: list[SkillSelection]) -> str | None:
    names = {item.skill_name for item in selections}
    if "exec-summary-policy" in names and any(token in task for token in ("精炼", "CTO", "管理层")):
        return "exec-summary-policy"
    if "pr-review-style" in names and any(token in task for token in ("顺便", "PR 规范", "PR 分级", "严重度")):
        return "pr-review-style"
    return None


def _bind_review_diff(task: str, selections: list[SkillSelection]) -> None:
    """A PR review reads the diff before the security scan. Other tasks stay parallel."""
    if "审查" not in task:
        return
    names = {item.skill_name for item in selections}
    if "fetch-git-diff" not in names or "api-security-scan" not in names:
        return
    for item in selections:
        if item.skill_name == "api-security-scan":
            item.input_bindings = {**item.input_bindings, "diff": "fetch-git-diff.diff"}


def _clip(text: str, room: int) -> tuple[str, bool]:
    raw = text.encode("utf-8")
    if len(raw) <= room:
        return text, False
    if room <= 0:
        return "", True
    return raw[:room].decode("utf-8", errors="ignore"), True


def expand_skills(
    selections: list[SkillSelection],
    metas: dict[str, SkillMeta],
    *,
    budget: int,
) -> dict[str, ExpandedSkill]:
    """Load bodies and the references the caller asked for, then stop at the budget or a cycle."""
    remaining = max(budget, 0)
    expanded: dict[str, ExpandedSkill] = {}
    ordered = sorted(selections, key=lambda item: (0 if item.tier == "required" else 1, item.skill_name))
    stop = False
    for selection in ordered:
        meta = metas[selection.skill_name]
        if stop:
            expanded[selection.skill_name] = ExpandedSkill(
                name=selection.skill_name,
                text="",
                truncated=True,
                unread=["body"],
            )
            continue
        text, truncated, unread, cycles, used = _expand_one(meta, selection.needed_references, remaining)
        remaining -= used
        expanded[selection.skill_name] = ExpandedSkill(
            name=selection.skill_name,
            text=text,
            truncated=truncated,
            unread=unread,
            cycles=cycles,
            byte_size=used,
        )
        if truncated or remaining <= 0:
            stop = True
    return expanded


def _expand_one(
    meta: SkillMeta,
    needed: list[str],
    budget: int,
) -> tuple[str, bool, list[str], list[str], int]:
    from core.schema import decode_skill_bytes, read_skill_text, split_frontmatter

    raw = read_skill_text(Path(meta.path))
    _data, body = split_frontmatter(raw)
    skill_root = Path(meta.path).resolve().parent
    ref_root = (skill_root / "references").resolve()
    pieces: list[str] = []
    used = 0
    truncated = False
    unread: list[str] = []
    cycles: list[str] = []
    visited: set[Path] = set()
    visiting: set[Path] = set()

    def add(text: str) -> bool:
        nonlocal used, truncated
        if truncated:
            return False
        clipped, cut = _clip(text, budget - used)
        if clipped:
            pieces.append(clipped)
            used += len(clipped.encode("utf-8"))
        if cut:
            truncated = True
            return False
        return True

    if not add(body):
        unread.extend(needed)
        return "".join(pieces), True, unread, cycles, used

    def load_ref(rel: str) -> None:
        if truncated:
            unread.append(rel)
            return
        relative = Path(rel)
        if relative.is_absolute() or ".." in relative.parts:
            unread.append(f"{rel} (escapes references)")
            return
        target = (skill_root / relative).resolve()
        try:
            inside = target.is_relative_to(ref_root)
        except AttributeError:  # pragma: no cover
            inside = str(target).startswith(str(ref_root))
        if not inside:
            unread.append(f"{rel} (escapes references)")
            return
        if target in visiting:
            cycles.append(rel)
            return
        if target in visited:
            return
        if not target.is_file():
            unread.append(f"{rel} (missing)")
            return
        try:
            content = decode_skill_bytes(target.read_bytes())
        except ValueError as exc:
            unread.append(f"{rel} ({exc})")
            return
        visiting.add(target)
        ok = add("\n" + content)
        visited.add(target)
        if not ok:
            visiting.discard(target)
            return
        for link in REF_LINK.findall(content):
            load_ref(link)
        visiting.discard(target)

    for rel in needed:
        load_ref(rel)
    return "".join(pieces), truncated, unread, cycles, used
