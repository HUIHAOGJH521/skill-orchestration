"""Build the Phase 1 engine the CLI and MCP handlers both call."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from adapters.embedded.approval import EmbeddedApproval
from adapters.embedded.llm import FakeLLM
from adapters.embedded.locking import FileLockProvider
from adapters.embedded.sqlite_store import SQLiteStateStore
from core.engine import Engine
from core.retriever import FixtureRouter


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


def make_engine(
    state_dir: Path,
    *,
    approved: list[str] | None = None,
    auto_approve: bool = False,
    llm_fixture: Path | None = None,
    interactive: bool = False,
) -> Engine:
    state_dir.mkdir(parents=True, exist_ok=True)
    store = SQLiteStateStore(state_dir / "state.sqlite")
    locks = FileLockProvider(state_dir / "locks")
    prompt = _tty_prompt() if interactive and not auto_approve else None
    approval = EmbeddedApproval(set(approved or []), auto=auto_approve, prompt=prompt)
    llm = FakeLLM(_read_json(llm_fixture)) if llm_fixture else FakeLLM({})
    return Engine(
        store=store,
        locks=locks,
        approval=approval,
        llm=llm,
        state_dir=state_dir,
    )


def load_router(path: Path | None):
    if path is None:
        return None
    return FixtureRouter(_read_json(path))


def _read_json(path: Path | None) -> dict:
    if path is None:
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _tty_prompt():
    if not sys.stdin.isatty():
        return None

    def prompt(node_id: str, summary: str) -> bool:
        answer = input(f"Approve write node {node_id}? {summary} [y/N] ")
        return answer.strip().lower() in {"y", "yes"}

    return prompt
