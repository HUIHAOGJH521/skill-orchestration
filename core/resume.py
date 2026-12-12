"""Resume a stored task from receipts. No sub-DAG and no new cache."""

from __future__ import annotations

import hashlib
from pathlib import Path

from core.planner import ExecutionDAG


def current_skill_sha(path: str) -> str:
    """SHA-256 of the skill file, matching the hash stored on a receipt."""
    file = Path(path)
    if not path or not file.is_file():
        return ""
    return hashlib.sha256(file.read_bytes()).hexdigest()


def classify_resume(
    dag: ExecutionDAG,
    latest: dict[str, dict],
    current_sha: dict[str, str],
) -> tuple[list[str], list[str]]:
    """Return (reused, rerun) in batch order.

    A node is reused only when its last receipt succeeded, the skill file
    SHA-256 is unchanged, and no upstream node is being rerun. An unchanged
    node still reruns when an upstream dependency reruns.
    """
    nodes = {node.node_id: node for node in dag.nodes}
    rerun_set: set[str] = set()
    reused: list[str] = []
    seen: set[str] = set()
    for batch in dag.batches:
        for node_id in batch:
            seen.add(node_id)
            node = nodes[node_id]
            previous = latest.get(node_id)
            upstream_changed = any(dep in rerun_set for dep in node.depends_on)
            previous_sha = previous.get("skill_sha256") if isinstance(previous, dict) else None
            previous_ok = isinstance(previous, dict) and previous.get("status") == "succeeded"
            if previous_ok and not upstream_changed and previous_sha and previous_sha == current_sha.get(node_id):
                reused.append(node_id)
            else:
                rerun_set.add(node_id)
    for node in dag.nodes:
        if node.node_id not in seen:
            rerun_set.add(node.node_id)
    rerun = [node_id for batch in dag.batches for node_id in batch if node_id in rerun_set]
    for node in dag.nodes:
        if node.node_id in rerun_set and node.node_id not in rerun:
            rerun.append(node.node_id)
    return reused, rerun
