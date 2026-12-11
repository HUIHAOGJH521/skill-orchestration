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
        selections: list[SkillSelection] = []
        for item in catalog:
            if any(trigger and trigger in task for trigger in item.anti_triggers):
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
        return RouteResult(selections=selections)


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
        if any(trigger and trigger in task for trigger in meta.anti_triggers):
            dropped.append(f"{selection.skill_name}: anti_trigger matched")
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
                f"hard cap exceeded for {kind}: {len(within) + len(qualified)} > {hard}; refusing instead of building a sub-dag"
            )
        qualified_ids = {id(item) for item in qualified}
        for item in overflow:
            if id(item) not in qualified_ids:
                dropped.append(
                    f"{item.skill_name}: over the soft cap of {soft} {kind} skills without irreplaceable evidence"
                )
        kept_ids.update(id(item) for item in within)
        kept_ids.update(id(item) for item in qualified)
    kept = [item for item in prepared if id(item) in kept_ids]
    return kept, dropped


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
    from core.schema import split_frontmatter

    raw = Path(meta.path).read_text(encoding="utf-8-sig")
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
        visiting.add(target)
        content = target.read_text(encoding="utf-8-sig")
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
