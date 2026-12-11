"""Replaceable ports. Phase 1 ships SQLite, file locks, embedded approval, and a fake LLM."""

from __future__ import annotations

from typing import Protocol

from core.schema import SkillL1View


class StateStore(Protocol):
    def get_cached(self, path: str) -> tuple[str, dict] | None: ...

    def put_cached(self, path: str, sha256: str, meta: dict) -> None: ...

    def drop_cached(self, path: str) -> None: ...

    def list_trust(self) -> list[str]: ...

    def add_trust(self, path: str) -> None: ...

    def save_plan(self, dag_id: str, payload: dict) -> None: ...

    def get_plan(self, dag_id: str) -> dict | None: ...

    def add_receipt(self, task_id: str, node_id: str, payload: dict) -> None: ...

    def list_receipts(self, task_id: str | None = None) -> list[dict]: ...


class LockProvider(Protocol):
    def acquire(self, key: str):
        """Return an async context manager that holds the rendered resource key."""


class ApprovalGate(Protocol):
    def approve(self, node_id: str, *, read_only: bool, summary: str) -> bool: ...


class LLMClient(Protocol):
    async def complete(self, *, skill_name: str, system: str, user: str) -> dict: ...


class Router(Protocol):
    async def route(self, task: str, catalog: list[SkillL1View]): ...
