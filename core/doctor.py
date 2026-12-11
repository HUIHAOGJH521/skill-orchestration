"""Static checks. Rules that used to live in scripts/skilllib.py live here."""

from __future__ import annotations

import re
from pathlib import Path

from core.errors import SkillParseError
from core.schema import SkillMeta, TrustStatus, is_generalized_lock, load_skill_file

SUMMARY_WARN = 1024
BODY_WARN_LINES = 500


def _bigrams(text: str) -> set[str]:
    compact = re.sub(r"\s+", "", text.lower())
    if len(compact) < 2:
        return set()
    return {compact[index : index + 2] for index in range(len(compact) - 1)}


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    union = left | right
    return len(left & right) / len(union)


def _cycle_path(deps: dict[str, list[str]]) -> list[str] | None:
    white, gray, black = 0, 1, 2
    color = {name: white for name in deps}
    stack: list[str] = []

    def walk(name: str) -> list[str] | None:
        color[name] = gray
        stack.append(name)
        for dep in deps.get(name, []):
            if dep not in color:
                continue
            if color[dep] == gray:
                start = stack.index(dep)
                return stack[start:] + [dep]
            if color[dep] == white:
                found = walk(dep)
                if found:
                    return found
        stack.pop()
        color[name] = black
        return None

    for name in list(deps):
        if color[name] == white:
            found = walk(name)
            if found:
                return found
    return None


def diagnose(metas: list[SkillMeta], *, bodies: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """Return errors and warnings for an already parsed set.

    Errors block execution: missing contract fields are reported at parse time,
    this function adds duplicate names, depends_on cycles, mutual-exclusion
    coexistence, and generalized lock keys that slipped past a caller.
    """
    errors: list[str] = []
    warnings: list[str] = []
    by_name: dict[str, list[SkillMeta]] = {}
    for meta in metas:
        by_name.setdefault(meta.name, []).append(meta)
        if meta.read_only and meta.resource_key:
            errors.append(f"{meta.name}: read_only skill must have an empty resource_key")
        if not meta.read_only and is_generalized_lock(meta.resource_key):
            if not (meta.allow_global_lock and (meta.global_lock_reason or "").strip()):
                errors.append(f"{meta.name}: generalized lock key")
        if not meta.anti_triggers:
            warnings.append(f"{meta.name}: anti_triggers is empty")
        if len(meta.summary) > SUMMARY_WARN:
            warnings.append(f"{meta.name}: summary is {len(meta.summary)} chars (>{SUMMARY_WARN})")
        body = (bodies or {}).get(meta.path, "")
        body_lines = 0 if not body else len(body.splitlines())
        if body_lines > BODY_WARN_LINES:
            warnings.append(f"{meta.name}: SKILL.md body is {body_lines} lines (>{BODY_WARN_LINES})")

    for name, group in by_name.items():
        if len(group) > 1:
            places = ", ".join(item.path for item in group)
            errors.append(f"duplicate name '{name}': {places}")

    known = set(by_name)
    deps = {meta.name: list(meta.depends_on) for meta in metas}
    for meta in metas:
        for other in meta.conflicts_with:
            if other not in known:
                warnings.append(f"{meta.name}: conflicts_with unknown skill '{other}'")
                continue
            other_meta = by_name[other][0]
            if other in meta.depends_on or meta.name in other_meta.depends_on:
                errors.append(f"mutually exclusive skills coexist: {meta.name} and {other}")
        for dep in meta.depends_on:
            if dep not in known:
                errors.append(f"{meta.name}: depends_on unknown skill '{dep}'")

    cycle = _cycle_path(deps)
    if cycle:
        errors.append("depends_on cycle detected: " + " -> ".join(cycle))

    described = [meta for meta in metas if len(meta.summary) >= 40]
    grams = {meta.path: _bigrams(meta.summary) for meta in described}
    for left_index, left in enumerate(described):
        for right in described[left_index + 1 :]:
            score = _jaccard(grams[left.path], grams[right.path])
            if score >= 0.72:
                warnings.append(f"summaries overlap ({score:.2f}): {left.name} and {right.name}")
    return errors, warnings


def doctor_files(paths: list[Path]) -> tuple[list[str], list[str], list[SkillMeta]]:
    """Parse every SKILL.md under the paths, trusted or not, and diagnose them."""
    from core.indexer import find_skill_files

    files, notes = find_skill_files(paths)
    errors: list[str] = []
    metas: list[SkillMeta] = []
    bodies: dict[str, str] = {}
    for path in files:
        try:
            meta, body = load_skill_file(path, trust_status=TrustStatus.untrusted)
        except SkillParseError as exc:
            errors.append(str(exc))
            continue
        metas.append(meta)
        bodies[meta.path] = body
    structural, warnings = diagnose(metas, bodies=bodies)
    errors.extend(structural)
    warnings.extend(notes)
    return errors, warnings, metas
