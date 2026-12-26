"""Static checks. Rules that used to live in scripts/skilllib.py live here."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from core.errors import SkillParseError
from core.schema import (
    DESCRIPTION_WARN,
    CatalogEntry,
    SkillMeta,
    TrustStatus,
    is_generalized_lock,
    load_skill_entry,
)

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
        if len(meta.summary) > DESCRIPTION_WARN:
            warnings.append(f"{meta.name}: summary is {len(meta.summary)} chars (>{DESCRIPTION_WARN})")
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


@dataclass
class DoctorReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metas: list[SkillMeta] = field(default_factory=list)
    catalog_only: list[CatalogEntry] = field(default_factory=list)


def diagnose_catalog(
    entries: list[CatalogEntry],
    metas: list[SkillMeta],
    *,
    bodies: dict[str, str],
    strict: bool,
) -> tuple[list[str], list[str]]:
    """Checks for skills that only declare name and description."""
    errors: list[str] = []
    warnings: list[str] = []
    for entry in entries:
        if strict:
            errors.append(f"{entry.path}: catalog only; declares no orchestration fields and cannot run")
        if len(entry.description) > DESCRIPTION_WARN:
            warnings.append(f"{entry.name}: description is {len(entry.description)} chars (>{DESCRIPTION_WARN})")
        body = bodies.get(entry.path, "")
        body_lines = 0 if not body else len(body.splitlines())
        if body_lines > BODY_WARN_LINES:
            warnings.append(f"{entry.name}: SKILL.md body is {body_lines} lines (>{BODY_WARN_LINES})")

    by_name: dict[str, list[str]] = {}
    for entry in entries:
        by_name.setdefault(entry.name, []).append(entry.path)
    for meta in metas:
        if meta.name in by_name:
            by_name[meta.name].append(meta.path)
    for name, places in by_name.items():
        if len(places) > 1:
            errors.append(f"duplicate name '{name}': " + ", ".join(places))

    texts = [(entry.name, entry.path, entry.description) for entry in entries]
    texts += [(meta.name, meta.path, meta.summary) for meta in metas]
    texts = [item for item in texts if len(item[2]) >= 40]
    grams = {path: _bigrams(text) for _name, path, text in texts}
    catalog_paths = {entry.path for entry in entries}
    for left_index, (left_name, left_path, _text) in enumerate(texts):
        for right_name, right_path, _other in texts[left_index + 1 :]:
            if left_path not in catalog_paths and right_path not in catalog_paths:
                continue
            score = _jaccard(grams[left_path], grams[right_path])
            if score >= 0.72:
                warnings.append(f"descriptions overlap ({score:.2f}): {left_name} and {right_name}")
    return errors, warnings


def doctor_paths(paths: list[Path], *, strict: bool = False) -> DoctorReport:
    """Parse every SKILL.md under the paths, trusted or not, and diagnose them.

    Catalog-only skills are listed and checked for names, duplicates, and
    description size. strict turns each of them into an error.
    """
    from core.indexer import find_skill_files

    files, notes = find_skill_files(paths)
    report = DoctorReport()
    bodies: dict[str, str] = {}
    for path in files:
        try:
            entry, body = load_skill_entry(path.read_bytes(), path=path, trust_status=TrustStatus.untrusted)
        except OSError as exc:
            report.errors.append(f"{path}: read error: {exc.strerror or exc}")
            continue
        except SkillParseError as exc:
            report.errors.append(str(exc))
            continue
        bodies[entry.path] = body
        if isinstance(entry, CatalogEntry):
            report.catalog_only.append(entry)
        else:
            report.metas.append(entry)
    structural, warnings = diagnose(report.metas, bodies=bodies)
    report.errors.extend(structural)
    report.warnings.extend(warnings)
    catalog_errors, catalog_warnings = diagnose_catalog(
        report.catalog_only, report.metas, bodies=bodies, strict=strict
    )
    report.errors.extend(catalog_errors)
    report.warnings.extend(catalog_warnings)
    report.warnings.extend(notes)
    return report


def doctor_files(paths: list[Path]) -> tuple[list[str], list[str], list[SkillMeta]]:
    report = doctor_paths(paths)
    return report.errors, report.warnings, report.metas
