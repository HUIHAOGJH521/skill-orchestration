"""Parse SKILL.md frontmatter and walk skill directories. Stdlib only."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path


def configure_stdio() -> None:
    """Write catalog text as UTF-8 so agents don't depend on the console code page."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".tox",
}
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FOLD_MARKERS = {">", ">-", ">+", "|", "|-", "|+"}
MAX_SKILLS = 500


@dataclass
class SkillRecord:
    name: str | None
    description: str
    type: str
    read_only: bool | None
    idempotent: bool | None
    resource_key: str | None
    triggers: list[str] = field(default_factory=list)
    anti_triggers: list[str] = field(default_factory=list)
    conflicts_with: list[str] = field(default_factory=list)
    path: str = ""
    byte_size: int = 0
    body_lines: int = 0
    parse_error: str | None = None
    extended: bool = False

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "type": self.type,
            "read_only": self.read_only,
            "idempotent": self.idempotent,
            "resource_key": self.resource_key,
            "triggers": self.triggers,
            "anti_triggers": self.anti_triggers,
            "conflicts_with": self.conflicts_with,
            "path": self.path,
            "bytes": self.byte_size,
            "body_lines": self.body_lines,
            "parse_error": self.parse_error,
        }


def unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        inner = value[1:-1]
        if value[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\n", "\n")
        return inner
    return value


def coerce(value: str):
    raw = unquote(value.strip())
    low = raw.lower()
    if low in {"true", "yes"}:
        return True
    if low in {"false", "no"}:
        return False
    if low in {"null", "~", "none"}:
        return None
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    return raw


def split_flow_list(inner: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in inner:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in {"'", '"'}:
            quote = ch
            buf.append(ch)
            continue
        if ch == ",":
            parts.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def as_str_list(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def parse_yaml_subset(block: str) -> dict:
    """Parse the small YAML subset used by SKILL.md frontmatter."""
    lines = block.splitlines()
    data: dict = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip() or line.lstrip().startswith("#"):
            index += 1
            continue
        match = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not match:
            index += 1
            continue
        key, rest = match.group(1), match.group(2).strip()
        if rest in FOLD_MARKERS:
            index += 1
            chunks: list[str] = []
            while index < len(lines):
                current = lines[index]
                if current.strip() == "":
                    peek = index + 1
                    while peek < len(lines) and lines[peek].strip() == "":
                        peek += 1
                    if peek < len(lines) and (
                        lines[peek].startswith(" ") or lines[peek].startswith("\t")
                    ):
                        chunks.append("")
                        index += 1
                        continue
                    break
                if current.startswith(" ") or current.startswith("\t"):
                    chunks.append(current.strip())
                    index += 1
                    continue
                break
            if rest.startswith(">"):
                text = " ".join(part for part in chunks if part != "")
                text = re.sub(r"\s+", " ", text).strip()
            else:
                text = "\n".join(chunks).strip()
            if rest.endswith("-"):
                text = text.rstrip()
            data[key] = text
            continue
        if rest.startswith("[") and rest.endswith("]"):
            inner = rest[1:-1].strip()
            data[key] = [] if not inner else [coerce(part) for part in split_flow_list(inner)]
            index += 1
            continue
        if rest == "":
            if index + 1 < len(lines) and re.match(r"^\s+-\s+", lines[index + 1]):
                items = []
                index += 1
                while index < len(lines) and re.match(r"^\s+-\s+", lines[index]):
                    items.append(coerce(re.sub(r"^\s+-\s+", "", lines[index]).strip()))
                    index += 1
                data[key] = items
                continue
            if index + 1 < len(lines) and re.match(r"^\s+\S", lines[index + 1]):
                nested: dict = {}
                index += 1
                while index < len(lines) and (
                    lines[index].startswith(" ") or lines[index].startswith("\t")
                ):
                    if lines[index].strip():
                        nested_match = re.match(
                            r"^\s+([A-Za-z0-9_-]+):\s*(.*)$", lines[index]
                        )
                        if nested_match:
                            nested[nested_match.group(1)] = coerce(nested_match.group(2))
                    index += 1
                data[key] = nested
                continue
            data[key] = ""
            index += 1
            continue
        data[key] = coerce(rest)
        index += 1
    return data


def split_frontmatter(text: str) -> tuple[dict | None, str, str | None]:
    if text.startswith("\ufeff"):
        text = text[1:]
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if not lines or lines[0].strip() != "---":
        return None, normalized, "missing frontmatter"
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        return None, normalized, "frontmatter not closed"
    try:
        data = parse_yaml_subset("\n".join(lines[1:end]))
    except Exception as exc:  # pragma: no cover - parser is defensive
        return None, "\n".join(lines[end + 1 :]), f"frontmatter parse error: {exc}"
    return data, "\n".join(lines[end + 1 :]), None


def load_skill(path: Path) -> SkillRecord:
    raw = path.read_text(encoding="utf-8-sig")
    data, body, error = split_frontmatter(raw)
    record = SkillRecord(
        name=None,
        description="",
        type="unknown",
        read_only=None,
        idempotent=None,
        resource_key=None,
        path=str(path.resolve()),
        byte_size=len(raw.encode("utf-8")),
        body_lines=0 if body == "" else len(body.splitlines()),
        parse_error=error,
    )
    if not data:
        return record
    name = data.get("name")
    record.name = str(name) if name not in (None, "") else None
    description = data.get("description", "")
    record.description = description if isinstance(description, str) else str(description)
    skill_type = data.get("type", "unknown")
    record.type = str(skill_type) if skill_type not in (None, "") else "unknown"
    if "read_only" in data:
        record.read_only = data["read_only"] if isinstance(data["read_only"], bool) else None
    if "idempotent" in data:
        record.idempotent = data["idempotent"] if isinstance(data["idempotent"], bool) else None
    resource_key = data.get("resource_key")
    record.resource_key = str(resource_key) if resource_key not in (None, "") else None
    record.triggers = as_str_list(data.get("triggers"))
    record.anti_triggers = as_str_list(data.get("anti_triggers"))
    record.conflicts_with = as_str_list(data.get("conflicts_with"))
    record.extended = any(
        key in data
        for key in (
            "type",
            "read_only",
            "idempotent",
            "resource_key",
            "triggers",
            "anti_triggers",
            "conflicts_with",
        )
    )
    return record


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
            dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
            if "SKILL.md" in filenames:
                add(Path(dirpath) / "SKILL.md")
                if len(found) >= MAX_SKILLS:
                    notes.append(f"stopped at {MAX_SKILLS} SKILL.md files")
                    return found, notes
    found.sort(key=lambda item: str(item).lower())
    return found, notes


def load_roots(roots: list[Path]) -> tuple[list[SkillRecord], list[str]]:
    files, notes = find_skill_files(roots)
    return [load_skill(path) for path in files], notes


def format_catalog(records: list[SkillRecord]) -> str:
    lines = [f"skills: {len(records)}", "name\ttype\tro\tbytes\tdescription"]
    for record in records:
        read_only = {True: "yes", False: "no", None: "unknown"}[record.read_only]
        description = re.sub(r"\s+", " ", record.description).strip()
        if len(description) > 180:
            description = description[:177] + "..."
        if record.parse_error:
            description = f"PARSE ERROR: {record.parse_error}"
        name = record.name or "-"
        lines.append(
            f"{name}\t{record.type}\t{read_only}\t{record.byte_size}\t{description}"
        )
        extra: list[str] = []
        if record.anti_triggers:
            extra.append("anti: " + " | ".join(record.anti_triggers))
        if record.conflicts_with:
            extra.append("conflicts: " + ", ".join(record.conflicts_with))
        if record.resource_key and record.read_only is False:
            extra.append(f"resource_key: {record.resource_key}")
        if extra:
            lines.append("  " + " ; ".join(extra))
    return "\n".join(lines)


def bigrams(text: str) -> set[str]:
    compact = re.sub(r"\s+", "", text.lower())
    if len(compact) < 2:
        return set()
    return {compact[index : index + 2] for index in range(len(compact) - 1)}


def jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    union = left | right
    return len(left & right) / len(union)


def diagnose(records: list[SkillRecord]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    by_name: dict[str, list[SkillRecord]] = {}
    for record in records:
        label = record.name or record.path
        if record.parse_error:
            errors.append(f"{record.path}: {record.parse_error}")
            continue
        if not record.name:
            errors.append(f"{record.path}: missing name")
        elif not NAME_RE.fullmatch(record.name) or len(record.name) > 64:
            errors.append(f"{label}: name must be lowercase letters, numbers, and hyphens")
        else:
            by_name.setdefault(record.name, []).append(record)
        if not record.description.strip():
            errors.append(f"{label}: missing description")
        elif len(record.description) > 1024:
            warnings.append(f"{label}: description is {len(record.description)} chars (>1024)")
        if record.body_lines > 500:
            warnings.append(f"{label}: SKILL.md body is {record.body_lines} lines (>500)")
        if record.type not in {"action", "policy", "unknown"}:
            errors.append(f"{label}: type must be action, policy, or omitted")
        if record.extended and record.type == "unknown":
            warnings.append(f"{label}: extended fields set but type is missing; treat as action")
        if record.extended and record.type in {"action", "policy"} and not record.anti_triggers:
            warnings.append(f"{label}: extended skill has no anti_triggers")
        if record.read_only is False and not record.resource_key:
            warnings.append(f"{label}: write skill has no resource_key")
    for name, group in by_name.items():
        if len(group) > 1:
            places = ", ".join(item.path for item in group)
            errors.append(f"duplicate name '{name}': {places}")
    names = set(by_name)
    for record in records:
        for other in record.conflicts_with:
            if other not in names:
                warnings.append(f"{record.name or record.path}: conflicts_with unknown skill '{other}'")
    described = [
        record
        for record in records
        if record.name and len(record.description) >= 40 and not record.parse_error
    ]
    grams = {record.path: bigrams(record.description) for record in described}
    for left_index, left in enumerate(described):
        for right in described[left_index + 1 :]:
            score = jaccard(grams[left.path], grams[right.path])
            if score >= 0.72:
                warnings.append(
                    f"descriptions overlap ({score:.2f}): {left.name} and {right.name}"
                )
    return errors, warnings
