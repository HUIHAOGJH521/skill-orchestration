"""Test double for the LLM port. It never calls a network or a paid model."""

from __future__ import annotations


class FakeLLM:
    def __init__(self, scripts: dict | None = None):
        self._queues: dict[str, list[dict]] = {}
        for name, value in (scripts or {}).items():
            if isinstance(value, list):
                self._queues[name] = [dict(item) for item in value]
            else:
                self._queues[name] = [dict(value)]
        self.calls: list[str] = []

    async def complete(self, *, skill_name: str, system: str, user: str) -> dict:
        del system, user
        self.calls.append(skill_name)
        queue = self._queues.get(skill_name)
        if not queue:
            raise RuntimeError(f"fake LLM has no response for {skill_name}")
        return queue.pop(0)
