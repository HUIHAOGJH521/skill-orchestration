"""Fuse at most two policies at a time. Failed gates reject; they never concatenate."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from core.errors import FusionRejected

HEADING_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
ROLE_TITLES = {"角色", "role", "roles"}
OUTPUT_TITLES = {"输出骨架", "output", "output skeleton", "骨架"}
VALIDATION_TITLES = {"校验", "validation", "quality", "校验段"}


class SectionDisposition(BaseModel):
    section: str
    action: str
    reason: str


class PrecedenceRule(BaseModel):
    conflict: str
    winner: str
    applies_to: str


class QualityCheck(BaseModel):
    text: str
    covers: list[str]


class FusedPolicy(BaseModel):
    policy_id: str
    dominant_parent: str
    recessive_parent: str
    parents: list[str]
    section_dispositions: list[SectionDisposition] = Field(default_factory=list)
    precedence_rules: list[PrecedenceRule] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    merged_instructions: str
    quality_checks: list[QualityCheck] = Field(default_factory=list)
    anti_patterns: list[str] = Field(default_factory=list)


def section_kind(title: str) -> str:
    lowered = title.strip().lower()
    if lowered in ROLE_TITLES:
        return "role"
    if lowered in OUTPUT_TITLES:
        return "output"
    if lowered in VALIDATION_TITLES:
        return "validation"
    return "other"


def count_structure(text: str) -> dict[str, int]:
    counts = {"role": 0, "output": 0, "validation": 0}
    for match in HEADING_RE.finditer(text):
        kind = section_kind(match.group(1))
        if kind in counts:
            counts[kind] += 1
    return counts


def gate_failures(fused: FusedPolicy, parent_texts: dict[str, str]) -> list[str]:
    """Four gates. Any failure rejects the fusion."""
    failures: list[str] = []
    if len(parent_texts) != 2:
        failures.append("fusion requires exactly two parents")
        return failures
    lengths = [len(text) for text in parent_texts.values()]
    longer = max(lengths)
    shorter = min(lengths)
    limit = longer + 0.4 * shorter
    if len(fused.merged_instructions) > limit:
        failures.append(
            f"length {len(fused.merged_instructions)} exceeds longer parent plus 40% of the shorter parent ({limit:.0f})"
        )
    counts = count_structure(fused.merged_instructions)
    if counts["role"] != 1 or counts["output"] != 1 or counts["validation"] != 1:
        failures.append(
            "expected one role, one output skeleton, and one validation section; "
            f"got role={counts['role']} output={counts['output']} validation={counts['validation']}"
        )
    if fused.conflicts and (
        not fused.precedence_rules or any(not rule.winner.strip() for rule in fused.precedence_rules)
    ):
        failures.append("conflicts require precedence_rules that name a winner")
    names = list(parent_texts)
    if not any(all(name in check.covers for name in names) for check in fused.quality_checks):
        failures.append("quality_checks must include one item covering both parents")
    return failures


def accept_fusion(fused: FusedPolicy, parent_texts: dict[str, str]) -> FusedPolicy:
    failures = gate_failures(fused, parent_texts)
    if failures:
        raise FusionRejected(failures)
    return fused


def split_sections(text: str) -> list[tuple[str, str, str]]:
    matches = list(HEADING_RE.finditer(text))
    if not matches:
        return [("other", "body", text.strip())]
    sections: list[tuple[str, str, str]] = []
    preamble = text[: matches[0].start()].strip()
    if preamble:
        sections.append(("other", "preamble", preamble))
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        title = match.group(1).strip()
        sections.append((section_kind(title), title, text[start:end].strip()))
    return sections


def _first(sections: list[tuple[str, str, str]], kind: str) -> str:
    for section_kind_, _title, body in sections:
        if section_kind_ == kind and body:
            return body
    return ""


def _compact(dominant: str, recessive: str) -> str:
    return (
        f"## 角色\n{dominant}\n\n"
        f"## 输出骨架\n{dominant}\n\n"
        f"## 校验\n同时覆盖 {dominant} 与 {recessive}。\n\n"
        f"## 规则\n{dominant} wins\n"
    )


def _lead_sentence(text: str, limit: int = 180) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    match = re.match(r"^.+?[。！？!?]", line)
    sentence = match.group(0) if match else line
    return sentence[:limit]


def _collapse_phrase_runs(text: str) -> str:
    """Collapse a phrase that is repeated back-to-back, keeping one copy."""
    for _ in range(8):
        collapsed = _collapse_phrase_once(text)
        if collapsed == text:
            return text
        text = collapsed
    return text


def _collapse_phrase_once(text: str) -> str:
    count = len(text)
    index = 0
    parts: list[str] = []
    while index < count:
        best_size = 0
        best_reps = 1
        max_size = min(160, (count - index) // 2)
        for size in range(max_size, 1, -1):
            chunk = text[index : index + size]
            if not chunk.strip():
                continue
            reps = 1
            while index + (reps + 1) * size <= count and text[index + reps * size : index + (reps + 1) * size] == chunk:
                reps += 1
            if reps >= 2:
                best_size = size
                best_reps = reps
                break
        if best_size:
            parts.append(text[index : index + best_size])
            index += best_reps * best_size
            continue
        parts.append(text[index])
        index += 1
    return "".join(parts)


def compress_repeated_text(text: str) -> str:
    """Keep one copy of a consecutive repeated phrase, and one copy of each sentence."""
    seen: set[str] = set()
    lines: list[str] = []
    for line in text.split("\n"):
        if not line.strip() or line.lstrip().startswith("##"):
            lines.append(line)
            continue
        collapsed = _collapse_phrase_runs(line)
        parts = re.findall(r"[^。！？!?]+[。！？!?]?", collapsed)
        if not parts:
            lines.append(collapsed)
            continue
        kept: list[str] = []
        for part in parts:
            key = part.strip()
            if not key or key in seen:
                continue
            seen.add(key)
            kept.append(key)
        lines.append("".join(kept))
    compressed = "\n".join(lines).strip()
    if text.endswith("\n"):
        compressed += "\n"
    return compressed


def fuse_pair(
    dominant_name: str,
    dominant_text: str,
    recessive_name: str,
    recessive_text: str,
    *,
    policy_id: str | None = None,
) -> FusedPolicy:
    dom_sections = split_sections(dominant_text)
    rec_sections = split_sections(recessive_text)
    dispositions: list[SectionDisposition] = []
    conflicts: list[str] = []
    rules: list[PrecedenceRule] = []

    role = _first(dom_sections, "role") or dominant_name
    output = _first(dom_sections, "output") or dominant_name
    dom_validation = _first(dom_sections, "validation")
    rec_validation = _first(rec_sections, "validation")
    validation_lines = []
    if dom_validation:
        validation_lines.append(dom_validation)
    if rec_validation and rec_validation != dom_validation:
        validation_lines.append(f"补充自 {recessive_name}: {_lead_sentence(rec_validation)}")
    if not validation_lines:
        validation_lines.append(f"同时覆盖 {dominant_name} 与 {recessive_name}。")

    dom_other = [(title, body) for kind, title, body in dom_sections if kind == "other" and body]
    rec_other = [(title, body) for kind, title, body in rec_sections if kind == "other" and body]
    rec_map = {title: body for title, body in rec_other}
    rule_chunks: list[str] = []
    for title, body in dom_other:
        other = rec_map.get(title)
        if other is not None and other.strip() != body.strip():
            conflicts.append(f"{title} differs between {dominant_name} and {recessive_name}")
            rules.append(
                PrecedenceRule(
                    conflict=f"{title} differs",
                    winner=dominant_name,
                    applies_to=title,
                )
            )
            dispositions.append(SectionDisposition(section=title, action="keep", reason=f"{dominant_name} wins"))
            rule_chunks.append(body)
        else:
            dispositions.append(SectionDisposition(section=title, action="keep", reason="kept from the dominant parent"))
            rule_chunks.append(body)
    for title, _body in rec_other:
        if title not in {item[0] for item in dom_other}:
            dispositions.append(
                SectionDisposition(
                    section=title,
                    action="drop",
                    reason="recessive-only section dropped so the result is not a concatenation",
                )
            )
    dispositions.extend(
        [
            SectionDisposition(section="角色", action="keep", reason="one role set, taken from the dominant parent"),
            SectionDisposition(section="输出骨架", action="keep", reason="one output skeleton, taken from the dominant parent"),
            SectionDisposition(section="校验", action="merge", reason="one validation section covers both parents"),
        ]
    )
    if _first(rec_sections, "role"):
        dispositions.append(SectionDisposition(section=f"{recessive_name} 角色", action="drop", reason="only one role set"))
    if _first(rec_sections, "output"):
        dispositions.append(
            SectionDisposition(section=f"{recessive_name} 输出骨架", action="drop", reason="only one output skeleton")
        )

    merged = "\n".join(
        [
            "## 角色",
            role.strip(),
            "",
            "## 输出骨架",
            output.strip(),
            "",
            "## 校验",
            "\n".join(validation_lines).strip(),
            "",
            "## 规则",
            "\n".join(rule_chunks).strip() or f"{dominant_name} wins",
            "",
        ]
    )
    limit = max(len(dominant_text), len(recessive_text)) + 0.4 * min(len(dominant_text), len(recessive_text))
    if len(merged) > limit:
        merged = _compact(dominant_name, recessive_name)
    fused = FusedPolicy(
        policy_id=policy_id or f"fused:{dominant_name}+{recessive_name}",
        dominant_parent=dominant_name,
        recessive_parent=recessive_name,
        parents=[dominant_name, recessive_name],
        section_dispositions=dispositions,
        precedence_rules=rules,
        conflicts=conflicts,
        merged_instructions=merged,
        quality_checks=[
            QualityCheck(
                text=f"输出必须同时满足 {dominant_name} 与 {recessive_name}",
                covers=[dominant_name, recessive_name],
            )
        ],
        anti_patterns=["do not concatenate both parent bodies"],
    )
    accepted = accept_fusion(fused, {dominant_name: dominant_text, recessive_name: recessive_text})
    compressed = compress_repeated_text(accepted.merged_instructions)
    if compressed == accepted.merged_instructions:
        return accepted
    accepted.merged_instructions = compressed
    failures = gate_failures(accepted, {dominant_name: dominant_text, recessive_name: recessive_text})
    if failures:
        raise FusionRejected(["压缩重复句后未通过融合门禁：" + item for item in failures])
    return accepted


def passthrough_policy(name: str, text: str) -> FusedPolicy:
    return FusedPolicy(
        policy_id=name,
        dominant_parent=name,
        recessive_parent="",
        parents=[name],
        merged_instructions=text,
    )


def fuse_policies(
    items: list[tuple[str, str]],
    *,
    dominant: str | None = None,
) -> FusedPolicy | None:
    """Pairwise-reduce policies. One policy is injected as itself. Zero is none."""
    if not items:
        return None
    ordered = list(items)
    if dominant:
        preferred = [item for item in ordered if item[0] == dominant]
        rest = [item for item in ordered if item[0] != dominant]
        if preferred:
            ordered = preferred + rest
    if len(ordered) == 1:
        return passthrough_policy(ordered[0][0], ordered[0][1])
    current_name, current_text = ordered[0]
    current: FusedPolicy | None = None
    for name, text in ordered[1:]:
        current = fuse_pair(current_name, current_text, name, text)
        current_name = current.policy_id
        current_text = current.merged_instructions
    return current
