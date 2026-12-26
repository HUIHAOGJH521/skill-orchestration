"""Single source of truth for SKILL.md frontmatter.

SkillMeta adds only path, content hash, byte size, and trust. The short L1
view used for routing is name, type, category, summary, triggers, and
anti_triggers.
"""

from __future__ import annotations

import hashlib
import re
from enum import Enum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from core.errors import SkillParseError

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
GENERALIZED_LOCK_RE = re.compile(r"(^|:)(default|global|all)$")
FOLD_MARKERS = {">", ">-", ">+", "|", "|-", "|+"}
PARSER_VERSION = "2"
REQUIRED_KEYS = (
    "name",
    "version",
    "type",
    "category",
    "execution_mode",
    "entrypoint",
    "max_turns",
    "summary",
    "triggers",
    "anti_triggers",
    "read_only",
    "idempotent",
    "resource_key",
    "allow_global_lock",
    "conflicts_with",
    "depends_on",
    "io_schema",
)
KERNEL_KEYS = frozenset(REQUIRED_KEYS) - {"name", "version"} | {"global_lock_reason"}
DESCRIPTION_WARN = 1024


class SkillType(str, Enum):
    action = "action"
    policy = "policy"


class ExecutionMode(str, Enum):
    llm_only = "llm_only"
    script_only = "script_only"
    hybrid = "hybrid"


class TrustStatus(str, Enum):
    trusted = "trusted"
    untrusted = "untrusted"


def is_generalized_lock(resource_key: str | None) -> bool:
    if not resource_key:
        return False
    return bool(GENERALIZED_LOCK_RE.search(resource_key.strip()))


class IOSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inputs: list[str]
    outputs: list[str]

    @field_validator("inputs", "outputs", mode="before")
    @classmethod
    def _as_strings(cls, value: object) -> list[str]:
        if not isinstance(value, list):
            raise ValueError("must be a list")
        return [str(item) for item in value]


class SkillFrontmatter(BaseModel):
    """Fields a participating SKILL.md must declare. No defaults hide a missing key."""

    model_config = ConfigDict(extra="ignore")

    name: str
    version: str
    type: SkillType
    category: str
    execution_mode: ExecutionMode
    entrypoint: str | None
    max_turns: int = Field(ge=1)
    summary: str
    triggers: list[str]
    anti_triggers: list[str]
    read_only: bool
    idempotent: bool
    resource_key: str | None
    allow_global_lock: bool
    global_lock_reason: str | None = None
    conflicts_with: list[str]
    depends_on: list[str]
    io_schema: IOSchema

    @field_validator("name", "version", "category", "summary", mode="before")
    @classmethod
    def _text(cls, value: object) -> str:
        if value is None:
            return ""
        return str(value)

    @field_validator("entrypoint", "resource_key", "global_lock_reason", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("triggers", "anti_triggers", "conflicts_with", "depends_on", mode="before")
    @classmethod
    def _string_list(cls, value: object) -> list[str]:
        if not isinstance(value, list):
            raise ValueError("must be a list")
        return [str(item) for item in value]

    @model_validator(mode="after")
    def _enforce_lock_and_entrypoint(self) -> SkillFrontmatter:
        problems = contract_problems(self)
        if problems:
            raise ValueError("; ".join(problems))
        return self


class SkillMeta(SkillFrontmatter):
    """Frontmatter plus the four index fields. Nothing else."""

    path: str
    content_sha256: str
    byte_size: int
    trust_status: TrustStatus


class SkillL1View(BaseModel):
    """Short catalog handed to the routing port. Bodies are not included."""

    name: str
    type: SkillType
    category: str
    summary: str
    triggers: list[str]
    anti_triggers: list[str]

    @classmethod
    def from_meta(cls, meta: SkillMeta) -> SkillL1View:
        return cls(
            name=meta.name,
            type=meta.type,
            category=meta.category,
            summary=meta.summary,
            triggers=list(meta.triggers),
            anti_triggers=list(meta.anti_triggers),
        )


class CatalogEntry(BaseModel):
    """A host skill with only name and description. Listed, never executed."""

    contract: Literal["catalog"] = "catalog"
    name: str
    description: str
    path: str
    content_sha256: str
    byte_size: int
    trust_status: TrustStatus


def contract_problems(front: SkillFrontmatter) -> list[str]:
    problems: list[str] = []
    if not NAME_RE.fullmatch(front.name) or len(front.name) > 64:
        problems.append("name must be lowercase letters, numbers, and hyphens")
    if not front.version.strip():
        problems.append("version is empty")
    if not front.category.strip():
        problems.append("category is empty")
    if not front.summary.strip():
        problems.append("summary is empty")
    if front.read_only:
        if front.resource_key:
            problems.append("read_only skill must have an empty resource_key")
    elif not front.resource_key:
        problems.append("read_only false requires resource_key")
    elif is_generalized_lock(front.resource_key) and not (
        front.allow_global_lock and (front.global_lock_reason or "").strip()
    ):
        problems.append(
            "generalized lock key: *:default, *:global, and *:all require "
            "allow_global_lock and a written global_lock_reason"
        )
    if front.execution_mode in {ExecutionMode.script_only, ExecutionMode.hybrid} and not front.entrypoint:
        problems.append("entrypoint is required when execution_mode is script_only or hybrid")
    if front.entrypoint and ".." in Path(front.entrypoint).parts:
        problems.append("entrypoint must stay inside the skill directory")
    if front.name in front.conflicts_with:
        problems.append("conflicts_with cannot list the skill itself")
    if front.name in front.depends_on:
        problems.append("depends_on cannot list the skill itself")
    return problems


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        inner = value[1:-1]
        if value[0] == '"':
            escapes = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "/": "/"}
            inner = re.sub(r"\\(.)", lambda match: escapes.get(match.group(1), match.group(0)), inner)
        else:
            inner = inner.replace("''", "'")
        return inner
    return value


def _strip_comment(text: str) -> str:
    """Drop a trailing YAML comment. A '#' inside quotes or glued to a word stays."""
    quote: str | None = None
    token_start = True
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            if quote == '"' and char == "\\":
                index += 2
                continue
            if char == quote:
                if quote == "'" and text[index + 1 : index + 2] == "'":
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if char in {"'", '"'} and token_start:
            quote = char
        elif char == "#" and (index == 0 or text[index - 1] in {" ", "\t"}):
            return text[:index].rstrip()
        elif char not in {" ", "\t"}:
            token_start = char in {"[", ","}
        index += 1
    return text.rstrip()


def _is_list_item(stripped: str) -> bool:
    return stripped == "-" or stripped.startswith("- ")


def _coerce(value: str):
    raw = _unquote(value.strip())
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


def _split_flow_list(inner: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(inner):
        char = inner[index]
        if quote:
            buf.append(char)
            if quote == '"' and char == "\\":
                if index + 1 < len(inner):
                    buf.append(inner[index + 1])
                    index += 2
                    continue
            elif char == quote:
                if quote == "'" and inner[index + 1 : index + 2] == "'":
                    buf.append("'")
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if char in {"'", '"'} and not "".join(buf).strip():
            quote = char
            buf.append(char)
            index += 1
            continue
        if char == ",":
            parts.append("".join(buf).strip())
            buf = []
            index += 1
            continue
        buf.append(char)
        index += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_flow_list(token: str) -> list:
    inner = token.strip()[1:-1].strip()
    if not inner:
        return []
    return [_coerce(part) for part in _split_flow_list(inner)]


def parse_yaml_subset(block: str) -> dict:
    """Parse the YAML subset used by SKILL.md. Not a general YAML parser."""
    lines = [line.replace("\t", "  ") for line in block.splitlines()]

    def indent_of(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    def next_content(index: int) -> int | None:
        while index < len(lines):
            if lines[index].strip() and not lines[index].lstrip().startswith("#"):
                return index
            index += 1
        return None

    def parse_fold(index: int, parent_indent: int, marker: str) -> tuple[str, int]:
        chunks: list[str] = []
        while index < len(lines):
            line = lines[index]
            if not line.strip():
                nxt = next_content(index + 1)
                if nxt is not None and indent_of(lines[nxt]) > parent_indent:
                    chunks.append("")
                    index += 1
                    continue
                break
            if indent_of(line) > parent_indent:
                chunks.append(line)
                index += 1
                continue
            break
        if marker.startswith(">"):
            text = re.sub(r"\s+", " ", " ".join(part.strip() for part in chunks if part.strip())).strip()
        else:
            widths = [indent_of(part) for part in chunks if part.strip()]
            width = min(widths) if widths else 0
            text = "\n".join(part[width:].rstrip() if part.strip() else "" for part in chunks).strip("\n")
        if marker.endswith("-"):
            text = text.rstrip()
        return text, index

    def parse_list(index: int, indent: int) -> tuple[list, int]:
        items: list = []
        while index < len(lines):
            line = lines[index]
            if not line.strip() or line.lstrip().startswith("#"):
                index += 1
                continue
            if indent_of(line) != indent:
                if indent_of(line) < indent:
                    break
                index += 1
                continue
            stripped = line.strip()
            if not _is_list_item(stripped):
                break
            value = _strip_comment(stripped[1:].strip())
            if value:
                items.append(_coerce(value))
            index += 1
        return items, index

    def parse_map(index: int, indent: int) -> tuple[dict, int]:
        data: dict = {}
        while index < len(lines):
            line = lines[index]
            if not line.strip() or line.lstrip().startswith("#"):
                index += 1
                continue
            current = indent_of(line)
            if current < indent:
                break
            if current > indent:
                index += 1
                continue
            match = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line.strip())
            if not match:
                break
            key, rest = match.group(1), _strip_comment(match.group(2).strip())
            if rest in FOLD_MARKERS:
                text, index = parse_fold(index + 1, indent, rest)
                data[key] = text
                continue
            if rest.startswith("[") and rest.endswith("]"):
                data[key] = _parse_flow_list(rest)
                index += 1
                continue
            if rest == "":
                nxt = next_content(index + 1)
                if nxt is None:
                    data[key] = ""
                    index += 1
                    continue
                nxt_indent = indent_of(lines[nxt])
                nxt_strip = lines[nxt].strip()
                if nxt_indent >= indent and _is_list_item(nxt_strip):
                    items, index = parse_list(nxt, nxt_indent)
                    data[key] = items
                    continue
                if nxt_indent > indent:
                    nested, index = parse_map(nxt, nxt_indent)
                    data[key] = nested
                    continue
                data[key] = ""
                index += 1
                continue
            index += 1
            if rest[0] not in {"'", '"'}:
                parts = [rest]
                while index < len(lines):
                    current_line = lines[index]
                    if not current_line.strip():
                        nxt = next_content(index + 1)
                        if nxt is not None and indent_of(lines[nxt]) > indent:
                            index += 1
                            continue
                        break
                    if indent_of(current_line) <= indent or current_line.lstrip().startswith("#"):
                        break
                    parts.append(_strip_comment(current_line.strip()))
                    index += 1
                rest = " ".join(part for part in parts if part)
            data[key] = _coerce(rest)
        return data, index

    parsed, _ = parse_map(0, 0)
    return parsed


def split_frontmatter(text: str) -> tuple[dict, str]:
    if text.startswith("\ufeff"):
        text = text[1:]
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if not lines or lines[0].strip() != "---":
        raise ValueError("missing frontmatter")
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        raise ValueError("frontmatter not closed")
    data = parse_yaml_subset("\n".join(lines[1:end]))
    body = "\n".join(lines[end + 1 :])
    return data, body


def parse_frontmatter(data: dict) -> SkillFrontmatter:
    missing = [key for key in REQUIRED_KEYS if key not in data]
    if missing:
        raise ValueError("missing fields: " + ", ".join(missing))
    try:
        return SkillFrontmatter.model_validate(data)
    except ValidationError as exc:
        messages = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err["loc"])
            msg = err["msg"]
            messages.append(f"{loc}: {msg}" if loc else msg)
        raise ValueError("; ".join(messages)) from exc


def meta_from_frontmatter(
    front: SkillFrontmatter,
    *,
    path: str,
    content_sha256: str,
    byte_size: int,
    trust_status: TrustStatus,
) -> SkillMeta:
    payload = front.model_dump()
    payload.update(
        path=path,
        content_sha256=content_sha256,
        byte_size=byte_size,
        trust_status=trust_status,
    )
    return SkillMeta.model_validate(payload)


def decode_skill_bytes(raw: bytes) -> str:
    """Decode UTF-8 (BOM optional) or UTF-16 with a BOM. Anything else is a ValueError."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding, label = "utf-16", "UTF-16"
    else:
        encoding, label = "utf-8-sig", "UTF-8"
    try:
        return raw.decode(encoding)
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"not valid {label} at byte {exc.start}; save SKILL.md as UTF-8"
        ) from None


def read_skill_text(path: Path) -> str:
    return decode_skill_bytes(path.read_bytes())


def load_skill_bytes(
    raw: bytes,
    *,
    path: Path,
    trust_status: TrustStatus,
) -> tuple[SkillMeta, str]:
    entry, body = load_skill_entry(raw, path=path, trust_status=trust_status, allow_catalog=False)
    assert isinstance(entry, SkillMeta)
    return entry, body


def is_catalog_only(data: dict) -> bool:
    """True when the frontmatter declares none of the orchestration fields."""
    return not (set(data) & KERNEL_KEYS)


def load_skill_entry(
    raw: bytes,
    *,
    path: Path,
    trust_status: TrustStatus,
    allow_catalog: bool = True,
) -> tuple[SkillMeta | CatalogEntry, str]:
    """Parse one SKILL.md.

    A file that declares any orchestration field must satisfy the full
    contract. A file with only name and description becomes a CatalogEntry
    when allow_catalog is true.
    """
    digest = hashlib.sha256(raw).hexdigest()
    try:
        data, body = split_frontmatter(decode_skill_bytes(raw))
        if allow_catalog and is_catalog_only(data):
            return _catalog_entry(data, path=path, digest=digest, size=len(raw), trust_status=trust_status), body
        front = parse_frontmatter(data)
    except ValueError as exc:
        raise SkillParseError(str(path), [str(exc)]) from exc
    meta = meta_from_frontmatter(
        front,
        path=str(path.resolve()),
        content_sha256=digest,
        byte_size=len(raw),
        trust_status=trust_status,
    )
    return meta, body


def _catalog_entry(data: dict, *, path: Path, digest: str, size: int, trust_status: TrustStatus) -> CatalogEntry:
    name = data.get("name")
    name = "" if name is None else str(name).strip()
    description = data.get("description")
    description = "" if description is None else str(description).strip()
    problems: list[str] = []
    if not name:
        problems.append("missing name")
    elif not NAME_RE.fullmatch(name) or len(name) > 64:
        problems.append("name must be lowercase letters, numbers, and hyphens")
    if not description:
        problems.append("missing description")
    if problems:
        raise ValueError("; ".join(problems))
    return CatalogEntry(
        name=name,
        description=description,
        path=str(path.resolve()),
        content_sha256=digest,
        byte_size=size,
        trust_status=trust_status,
    )


def load_skill_file(path: Path, *, trust_status: TrustStatus) -> tuple[SkillMeta, str]:
    return load_skill_bytes(path.read_bytes(), path=path, trust_status=trust_status)
