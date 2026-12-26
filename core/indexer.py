"""Flat skill index. Fingerprints skip re-parsing unchanged files.

Phase 1 stays a flat table even when a directory holds more than 30 skills.
Untrusted directories are omitted from the executable index.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from core.errors import SkillParseError
from core.ports import StateStore
from core.schema import PARSER_VERSION, CatalogEntry, SkillMeta, TrustStatus, load_skill_entry

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    ".sk-orch",
    ".pytest_cache",
    "node_modules",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".tox",
}
MAX_SKILLS = 500


@dataclass
class IndexReport:
    skills: list[SkillMeta] = field(default_factory=list)
    catalog_only: list[CatalogEntry] = field(default_factory=list)
    parsed: int = 0
    reused: int = 0
    skipped_untrusted: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    mode: str = "flat"


def _is_within(path: Path, root: Path) -> bool:
    path_s = os.path.normcase(str(path.resolve()))
    root_s = os.path.normcase(str(root.resolve()))
    if path_s == root_s:
        return True
    prefix = root_s.rstrip("\\/") + os.sep
    return path_s.startswith(prefix)


def trusted_roots(store: StateStore) -> list[Path]:
    return [Path(item) for item in store.list_trust()]


def is_trusted_path(path: Path, roots: list[Path]) -> bool:
    resolved = path.resolve()
    return any(_is_within(resolved, root) for root in roots)


def find_skill_files(roots: list[Path]) -> tuple[list[Path], list[str]]:
    found: list[Path] = []
    seen: set[Path] = set()
    notes: list[str] = []

    def add(path: Path) -> None:
        if len(found) >= MAX_SKILLS:
            return
        resolved = path.resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        found.append(resolved)

    for root in roots:
        if not root.exists():
            notes.append(f"missing path: {root}")
            continue
        if root.is_file():
            if root.name == "SKILL.md":
                add(root)
            else:
                notes.append(f"not a SKILL.md file: {root}")
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS and not name.startswith(".sk-orch")]
            if "SKILL.md" in filenames:
                add(Path(dirpath) / "SKILL.md")
                if len(found) >= MAX_SKILLS:
                    notes.append(f"stopped at {MAX_SKILLS} SKILL.md files")
                    return found, notes
    found.sort(key=lambda item: os.path.normcase(str(item)))
    return found, notes


def index_skills(
    roots: list[Path],
    *,
    store: StateStore,
    refresh: bool = False,
) -> IndexReport:
    """Scan caller-supplied roots. Only trusted skills are executable."""
    report = IndexReport()
    files, notes = find_skill_files(roots)
    report.notes.extend(notes)
    roots_trusted = trusted_roots(store)
    for path in files:
        trusted = is_trusted_path(path, roots_trusted)
        if not trusted:
            report.skipped_untrusted.append(str(path))
            continue
        try:
            raw = path.read_bytes()
        except OSError as exc:
            report.invalid.append(f"{path}: {exc}")
            continue
        resolved = str(path.resolve())
        digest = hashlib.sha256(raw).hexdigest()
        cache_key = f"{digest}:parser-{PARSER_VERSION}"
        cached = None if refresh else store.get_cached(resolved)
        if cached and cached[0] == cache_key:
            try:
                meta = SkillMeta.model_validate(cached[1])
                meta = meta.model_copy(update={"trust_status": TrustStatus.trusted, "path": resolved})
                report.skills.append(meta)
                report.reused += 1
                continue
            except ValidationError:
                cached = None
        try:
            entry, _body = load_skill_entry(raw, path=path, trust_status=TrustStatus.trusted)
        except SkillParseError as exc:
            report.invalid.extend(f"{exc.path}: {item}" for item in exc.errors)
            store.drop_cached(resolved)
            continue
        if isinstance(entry, CatalogEntry):
            store.drop_cached(resolved)
            report.catalog_only.append(entry)
            continue
        meta = entry
        store.put_cached(resolved, cache_key, meta.model_dump(mode="json"))
        report.skills.append(meta)
        report.parsed += 1
    report.skills.sort(key=lambda item: item.name)
    report.catalog_only.sort(key=lambda item: item.name)
    return report
