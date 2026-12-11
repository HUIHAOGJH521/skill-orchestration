"""Build valid SKILL.md trees for tests."""

from __future__ import annotations

import json
from pathlib import Path

from core.schema import SkillMeta, TrustStatus, load_skill_file


def write_skill(
    root: Path,
    name: str,
    *,
    kind: str = "action",
    read_only: bool = True,
    mode: str = "llm_only",
    entrypoint: str | None = None,
    resource_key: str = "",
    allow_global: bool = False,
    reason: str = "",
    depends: list[str] | None = None,
    conflicts: list[str] | None = None,
    inputs: list[str] | None = None,
    outputs: list[str] | None = None,
    triggers: list[str] | None = None,
    anti: list[str] | None = None,
    summary: str | None = None,
    category: str = "general",
    body: str = "正文",
    script: str | None = None,
    idempotent: bool = False,
    max_turns: int = 1,
    version: str = "1.0.0",
) -> Path:
    if mode in {"script_only", "hybrid"} and entrypoint is None:
        entrypoint = "scripts/run.py"
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    fields = {
        "name": name,
        "version": version,
        "type": kind,
        "category": category,
        "execution_mode": mode,
        "entrypoint": entrypoint,
        "max_turns": max_turns,
        "summary": summary or f"{name} performs a distinct step that other skills do not.",
        "triggers": triggers or [name],
        "anti_triggers": anti or [f"不要把 {name} 用于无关任务"],
        "read_only": read_only,
        "idempotent": idempotent,
        "resource_key": resource_key,
        "allow_global_lock": allow_global,
        "conflicts_with": conflicts or [],
        "depends_on": depends or [],
        "io_schema": {"inputs": inputs or [], "outputs": outputs or ["status"]},
    }
    if reason:
        fields["global_lock_reason"] = reason
    text = "---\n" + _dump(fields) + "---\n" + body + "\n"
    path = skill_dir / "SKILL.md"
    path.write_text(text, encoding="utf-8")
    if script is not None:
        assert entrypoint is not None
        script_path = skill_dir / entrypoint
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(script, encoding="utf-8")
    return path


def _dump(fields: dict) -> str:
    lines = []
    for key, value in fields.items():
        if key == "io_schema":
            lines.append("io_schema:")
            lines.append(f"  inputs: {json.dumps(value['inputs'], ensure_ascii=False)}")
            lines.append(f"  outputs: {json.dumps(value['outputs'], ensure_ascii=False)}")
            continue
        if isinstance(value, str) or value is None or isinstance(value, bool) or isinstance(value, int):
            lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
            continue
        if isinstance(value, list):
            lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
            continue
        raise TypeError(key)
    return "\n".join(lines) + "\n"


def load_meta(path: Path) -> SkillMeta:
    meta, _body = load_skill_file(path, trust_status=TrustStatus.trusted)
    return meta


ECHO = """import json, sys
data = json.load(sys.stdin)
json.dump({"status": "ok", "echo": data["inputs"].get("echo", "ran")}, sys.stdout)
"""

SLEEP_LOG = """import json, sys, time
from pathlib import Path
data = json.load(sys.stdin)
log = Path(data["inputs"]["log"])
name = data["inputs"]["name"]
with log.open("a", encoding="utf-8") as handle:
    handle.write(f"start {name} {time.perf_counter():.6f}\\n")
time.sleep(0.3)
with log.open("a", encoding="utf-8") as handle:
    handle.write(f"end {name} {time.perf_counter():.6f}\\n")
json.dump({"status": "ok"}, sys.stdout)
"""
