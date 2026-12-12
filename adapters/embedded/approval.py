"""Embedded approval. CLI confirms writes unless --auto-approve is set.

MCP does not prompt. skill_run executes a write node only when its id is in
approved_write_nodes.
"""

from __future__ import annotations

from collections.abc import Callable


class EmbeddedApproval:
    def __init__(
        self,
        approved: set[str] | None = None,
        *,
        auto: bool = False,
        prompt: Callable[[str, str], bool] | None = None,
    ):
        self.approved = set(approved or [])
        self.auto = auto
        self.prompt = prompt

    def approve(self, node_id: str, *, read_only: bool, summary: str) -> bool:
        if read_only:
            return True
        if self.auto or node_id in self.approved:
            return True
        if self.prompt is None:
            return False
        try:
            allowed = self.prompt(node_id, summary)
        except (EOFError, OSError, UnicodeError, ValueError):
            return False
        if allowed:
            self.approved.add(node_id)
            return True
        return False
