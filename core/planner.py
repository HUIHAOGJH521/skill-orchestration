"""Action DAG planning. Kahn's algorithm rejects cycles. No sub-DAG."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, Field

from core.errors import PlanRejected
from core.fuser import FusedPolicy
from core.retriever import SkillSelection
from core.schema import ExecutionMode, SkillMeta, SkillType, TrustStatus

Strategy = Literal["efficiency_first", "quality_first", "simplicity_first"]
CHECK_SEGMENTS = {"check", "audit", "test", "tests", "review"}


class DAGNode(BaseModel):
    node_id: str
    skill_name: str
    depends_on: list[str]
    read_only: bool
    resource_key: str | None
    injected_policy_id: str | None = None
    input_bindings: dict[str, str] = Field(default_factory=dict)
    is_critical: bool
    idempotent: bool
    execution_mode: ExecutionMode
    entrypoint: str | None
    max_turns: int
    skill_path: str
    trust_status: TrustStatus
    io_inputs: list[str]
    io_outputs: list[str]
    summary: str
    category: str
    content_sha256: str
    allow_global_lock: bool = False
    timeout_sec: int = 30


class ExecutionDAG(BaseModel):
    dag_id: str
    task: str
    strategy: Strategy
    nodes: list[DAGNode]
    policies: dict[str, dict]
    batches: list[list[str]]
    pending_write_nodes: list[str]
    side_effects: list[str]

    def public_dict(self) -> dict:
        nodes = []
        for node in sorted(self.nodes, key=lambda item: item.node_id):
            nodes.append(
                {
                    "node_id": node.node_id,
                    "skill_name": node.skill_name,
                    "depends_on": sorted(node.depends_on),
                    "read_only": node.read_only,
                    "resource_key": node.resource_key,
                    "injected_policy_id": node.injected_policy_id,
                    "input_bindings": dict(sorted(node.input_bindings.items())),
                    "is_critical": node.is_critical,
                    "execution_mode": node.execution_mode.value,
                    "content_sha256": node.content_sha256,
                }
            )
        return {
            "strategy": self.strategy,
            "task": self.task,
            "nodes": nodes,
            "batches": self.batches,
            "pending_write_nodes": list(self.pending_write_nodes),
            "side_effects": list(self.side_effects),
            "policies": self.policies,
        }


def is_check_skill(meta: SkillMeta) -> bool:
    parts = set(re.split(r"[/\s]+", meta.category.lower()))
    parts.update(meta.name.lower().split("-"))
    return bool(parts & CHECK_SEGMENTS)


def kahn_batches(deps: dict[str, set[str]]) -> list[list[str]]:
    indeg = {name: len(preds) for name, preds in deps.items()}
    ready = sorted(name for name, degree in indeg.items() if degree == 0)
    batches: list[list[str]] = []
    seen = 0
    while ready:
        batch = ready
        batches.append(batch)
        seen += len(batch)
        nxt: list[str] = []
        for name in batch:
            for other, preds in deps.items():
                if name in preds:
                    indeg[other] -= 1
                    if indeg[other] == 0:
                        nxt.append(other)
        ready = sorted(set(nxt))
    if seen != len(deps):
        raise PlanRejected("dependency cycle detected")
    return batches


def _depends_on(deps: dict[str, set[str]], node: str, ancestor: str) -> bool:
    seen: set[str] = set()
    stack = list(deps.get(node, ()))
    while stack:
        current = stack.pop()
        if current == ancestor:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(deps.get(current, ()))
    return False


def _targets(
    actions: list[SkillMeta],
    policy_names: list[str],
    metas: dict[str, SkillMeta],
    explicit: dict[str, list[str]] | None,
) -> set[str]:
    action_names = {meta.name for meta in actions}
    if explicit is not None:
        names: set[str] = set()
        for policy in policy_names:
            names.update(explicit.get(policy, []))
        return {name for name in names if name in action_names}
    prefixes = {metas[name].category.split("/")[0] for name in policy_names if name in metas}
    return {meta.name for meta in actions if meta.category.split("/")[0] in prefixes}


def _policy_public(policy: FusedPolicy) -> dict:
    return {
        "policy_id": policy.policy_id,
        "dominant_parent": policy.dominant_parent,
        "recessive_parent": policy.recessive_parent,
        "parents": list(policy.parents),
        "precedence_rules": [rule.model_dump() for rule in policy.precedence_rules],
        "conflicts": list(policy.conflicts),
        "quality_checks": [check.model_dump() for check in policy.quality_checks],
        "section_dispositions": [item.model_dump() for item in policy.section_dispositions],
        "merged_instructions": policy.merged_instructions,
    }


def plan_dag(
    *,
    task: str,
    strategy: Strategy,
    selections: list[SkillSelection],
    metas: dict[str, SkillMeta],
    policy: FusedPolicy | None,
    policy_names: list[str],
    policy_targets: dict[str, list[str]] | None,
) -> ExecutionDAG:
    if strategy not in {"efficiency_first", "quality_first", "simplicity_first"}:
        raise PlanRejected(f"unknown strategy {strategy}")
    selected = []
    for selection in selections:
        meta = metas.get(selection.skill_name)
        if meta is None:
            raise PlanRejected(f"{selection.skill_name} is not in the index")
        selected.append(meta)
    actions = [meta for meta in selected if meta.type == SkillType.action]
    if strategy == "simplicity_first":
        keep = {
            selection.skill_name
            for selection in selections
            if selection.tier == "required" and metas[selection.skill_name].type == SkillType.action
        }
        changed = True
        while changed:
            changed = False
            for meta in actions:
                if meta.name not in keep:
                    continue
                for dep in meta.depends_on:
                    if dep not in keep and any(item.name == dep for item in actions):
                        keep.add(dep)
                        changed = True
        actions = [meta for meta in actions if meta.name in keep]

    action_names = {meta.name for meta in actions}
    selected_names = action_names | set(policy_names)
    for meta in selected:
        if meta.name not in selected_names and meta.type == SkillType.action:
            continue
        if meta.type == SkillType.action and meta.name not in action_names:
            continue
        for other in meta.conflicts_with:
            if other in selected_names and other != meta.name:
                raise PlanRejected(f"mutually exclusive skills coexist: {meta.name} conflicts with {other}")

    deps: dict[str, set[str]] = {meta.name: set() for meta in actions}
    bindings: dict[str, dict[str, str]] = {meta.name: {} for meta in actions}
    for meta in actions:
        for dep in meta.depends_on:
            if dep in policy_names:
                continue
            if dep not in action_names:
                raise PlanRejected(f"{meta.name} depends_on unknown or dropped skill {dep}")
            deps[meta.name].add(dep)

    selection_by = {selection.skill_name: selection for selection in selections}
    for meta in actions:
        selection = selection_by[meta.name]
        for field, source in selection.input_bindings.items():
            if source.count(".") != 1:
                raise PlanRejected(f"bad input binding '{source}' on {meta.name}")
            upstream, output = source.split(".", 1)
            if upstream not in action_names:
                raise PlanRejected(f"input binding {source} does not name a selected action")
            if output not in metas[upstream].io_schema.outputs:
                raise PlanRejected(f"input binding {source} is not an output of {upstream}")
            deps[meta.name].add(upstream)
            bindings[meta.name][field] = source

    if strategy == "quality_first":
        producers = [meta for meta in actions if not is_check_skill(meta)]
        checks = [meta for meta in actions if is_check_skill(meta)]
        for check in checks:
            for producer in producers:
                if _depends_on(deps, producer.name, check.name):
                    continue
                deps[check.name].add(producer.name)

    for meta in actions:
        for field in meta.io_schema.inputs:
            if field in bindings[meta.name]:
                continue
            providers = [
                other.name
                for other in actions
                if other.name != meta.name
                and field in other.io_schema.outputs
                and other.name in deps[meta.name]
            ]
            if len(providers) > 1:
                raise PlanRejected(f"ambiguous input {field} for {meta.name}")
            if len(providers) == 1:
                bindings[meta.name][field] = f"{providers[0]}.{field}"

    batches = kahn_batches(deps)
    targets = _targets(actions, policy_names, metas, policy_targets) if policy is not None else set()
    nodes: list[DAGNode] = []
    for meta in sorted(actions, key=lambda item: item.name):
        selection = selection_by[meta.name]
        if selection.is_critical is not None:
            critical = selection.is_critical
        elif strategy == "quality_first" and is_check_skill(meta):
            critical = False
        else:
            critical = selection.tier == "required"
        nodes.append(
            DAGNode(
                node_id=meta.name,
                skill_name=meta.name,
                depends_on=sorted(deps[meta.name]),
                read_only=meta.read_only,
                resource_key=None if meta.read_only else meta.resource_key,
                injected_policy_id=policy.policy_id if meta.name in targets and policy is not None else None,
                input_bindings=dict(sorted(bindings[meta.name].items())),
                is_critical=critical,
                idempotent=meta.idempotent,
                execution_mode=meta.execution_mode,
                entrypoint=meta.entrypoint,
                max_turns=meta.max_turns,
                skill_path=meta.path,
                trust_status=meta.trust_status,
                io_inputs=list(meta.io_schema.inputs),
                io_outputs=list(meta.io_schema.outputs),
                summary=meta.summary,
                category=meta.category,
                content_sha256=meta.content_sha256,
                allow_global_lock=meta.allow_global_lock,
            )
        )
    pending = sorted(node.node_id for node in nodes if not node.read_only)
    side_effects = [
        f"{node.node_id} writes {node.resource_key} via {node.execution_mode.value}: {node.summary}"
        for node in nodes
        if not node.read_only
    ]
    policies = {policy.policy_id: _policy_public(policy)} if policy is not None else {}
    public = {
        "strategy": strategy,
        "task": task,
        "nodes": [
            {
                "node_id": node.node_id,
                "skill_name": node.skill_name,
                "depends_on": node.depends_on,
                "read_only": node.read_only,
                "resource_key": node.resource_key,
                "injected_policy_id": node.injected_policy_id,
                "input_bindings": node.input_bindings,
                "is_critical": node.is_critical,
                "execution_mode": node.execution_mode.value,
                "content_sha256": node.content_sha256,
            }
            for node in nodes
        ],
        "batches": batches,
        "pending_write_nodes": pending,
        "side_effects": side_effects,
        "policies": policies,
    }
    digest = hashlib.sha256(json.dumps(public, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    return ExecutionDAG(
        dag_id=digest,
        task=task,
        strategy=strategy,
        nodes=nodes,
        policies=policies,
        batches=batches,
        pending_write_nodes=pending,
        side_effects=side_effects,
    )
