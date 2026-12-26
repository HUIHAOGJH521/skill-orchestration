"""Facade shared by the CLI and the MCP tools so a fixture yields one DAG."""

from __future__ import annotations

from pathlib import Path

from core.doctor import DoctorReport, diagnose, doctor_paths
from core.errors import DoctorError, ExecutionRejected, FusionRejected, PlanRejected
from core.executor import execute_dag
from core.fuser import fuse_policies
from core.indexer import IndexReport, index_skills
from core.planner import ExecutionDAG, Strategy, plan_dag
from core.ports import ApprovalGate, LLMClient, LockProvider, StateStore
from core.resume import classify_resume, current_skill_sha
from core.retriever import KeywordRouter, expand_skills, indexed_omissions, prune_selections
from core.schema import SkillL1View, SkillMeta, SkillType


def _apply_strategy(strategy: Strategy, selections, metas: dict[str, SkillMeta]):
    if strategy != "simplicity_first":
        return selections
    action_names = {
        item.skill_name
        for item in selections
        if metas[item.skill_name].type == SkillType.action
    }
    keep = {
        item.skill_name
        for item in selections
        if item.tier == "required" and metas[item.skill_name].type == SkillType.action
    }
    changed = True
    while changed:
        changed = False
        for name in list(keep):
            for dep in metas[name].depends_on:
                if dep in action_names and dep not in keep:
                    keep.add(dep)
                    changed = True
    return [
        item
        for item in selections
        if (
            metas[item.skill_name].type == SkillType.action
            and item.skill_name in keep
        )
        or (metas[item.skill_name].type == SkillType.policy and item.tier == "required")
    ]


class Engine:
    def __init__(
        self,
        *,
        store: StateStore,
        locks: LockProvider,
        approval: ApprovalGate,
        llm: LLMClient,
        state_dir: Path,
        router=None,
    ):
        self.store = store
        self.locks = locks
        self.approval = approval
        self.llm = llm
        self.state_dir = state_dir
        self.router = router or KeywordRouter()

    def trust(self, path: Path) -> str:
        resolved = path.resolve()
        if not resolved.exists():
            raise ExecutionRejected(f"trust path does not exist: {resolved}")
        self.store.add_trust(str(resolved))
        return str(resolved)

    def index(self, roots: list[Path], *, refresh: bool = False) -> IndexReport:
        return index_skills(roots, store=self.store, refresh=refresh)

    def doctor(self, roots: list[Path], *, strict: bool = False) -> DoctorReport:
        return doctor_paths(roots, strict=strict)

    async def build(
        self,
        *,
        task: str,
        roots: list[Path],
        strategy: Strategy = "simplicity_first",
        budget: int = 24000,
        router=None,
        refresh: bool = False,
    ):
        report = self.index(roots, refresh=refresh)
        if report.invalid:
            raise DoctorError(report.invalid)
        if not report.skills:
            raise ExecutionRejected("no trusted skills in the executable index")
        errors, warnings = diagnose(report.skills)
        if errors:
            raise DoctorError(errors)
        metas = {meta.name: meta for meta in report.skills}
        routed = await (router or self.router).route(
            task, [SkillL1View.from_meta(meta) for meta in report.skills]
        )
        kept, prune_dropped = prune_selections(task, list(routed.selections), metas)
        before_strategy = [item.skill_name for item in kept]
        kept = _apply_strategy(strategy, kept, metas)
        strategy_removed = [name for name in before_strategy if name not in {item.skill_name for item in kept}]
        if not any(metas[item.skill_name].type == SkillType.action for item in kept):
            raise PlanRejected("no action skills selected")
        expanded = expand_skills(kept, metas, budget=budget)
        policy_selections = [item for item in kept if metas[item.skill_name].type == SkillType.policy]
        try:
            fused = fuse_policies(
                [(item.skill_name, expanded[item.skill_name].text) for item in policy_selections],
                dominant=routed.dominant_policy,
            )
        except FusionRejected as exc:
            names = "、".join(item.skill_name for item in policy_selections) or "policy"
            raise FusionRejected([f"融合门禁失败：{names} 未进入融合", *exc.failures]) from exc
        dag = plan_dag(
            task=task,
            strategy=strategy,
            selections=kept,
            metas=metas,
            policy=fused,
            policy_names=[item.skill_name for item in policy_selections],
            policy_targets=routed.policy_targets,
        )
        entered = {node.skill_name for node in dag.nodes}
        entered.update(item.skill_name for item in policy_selections)
        dropped = indexed_omissions(
            task,
            metas,
            entered=entered,
            prune_dropped=prune_dropped,
            strategy_removed=strategy_removed,
        )
        self.store.save_plan(dag.dag_id, dag.model_dump(mode="json"))
        return dag, dropped, warnings

    async def run(self, dag: ExecutionDAG) -> list[dict]:
        if any(node.trust_status.value != "trusted" for node in dag.nodes):
            raise ExecutionRejected("untrusted directory cannot be executed")
        return await execute_dag(
            dag,
            approval=self.approval,
            locks=self.locks,
            llm=self.llm,
            store=self.store,
            artifacts=self.state_dir / "artifacts",
        )

    async def resume(self, task_id: str) -> dict:
        """Reuse receipts whose skill SHA-256 and upstream nodes are unchanged.

        A task with no stored receipts is refused. Resume does not invent a
        completed run.
        """
        payload = self.store.get_plan(task_id)
        if not payload:
            raise ExecutionRejected(f"no plan for task {task_id}; resume refused")
        history = self.store.list_receipts(task_id)
        if not history:
            raise ExecutionRejected(f"no receipts for task {task_id}; resume refused")
        dag = ExecutionDAG.model_validate(payload)
        if any(node.trust_status.value != "trusted" for node in dag.nodes):
            raise ExecutionRejected("untrusted directory cannot be executed")
        latest: dict[str, dict] = {}
        for item in history:
            node_id = item.get("node_id")
            if node_id:
                latest[str(node_id)] = item
        current = {node.node_id: current_skill_sha(node.skill_path) for node in dag.nodes}
        reused, rerun = classify_resume(dag, latest, current)
        rerun_set = set(rerun)
        refreshed = []
        for node in dag.nodes:
            sha = current[node.node_id]
            if node.node_id in rerun_set and sha:
                refreshed.append(node.model_copy(update={"content_sha256": sha}))
            else:
                refreshed.append(node)
        dag = dag.model_copy(update={"nodes": refreshed})
        receipts = await execute_dag(
            dag,
            approval=self.approval,
            locks=self.locks,
            llm=self.llm,
            store=self.store,
            artifacts=self.state_dir / "artifacts",
            reused_receipts={node_id: latest[node_id] for node_id in reused},
        )
        return {"task_id": task_id, "reused": reused, "rerun": rerun, "receipts": receipts}

    def close(self) -> None:
        closer = getattr(self.store, "close", None)
        if closer is not None:
            closer()

    def receipts(self, task_id: str | None = None) -> list[dict]:
        return self.store.list_receipts(task_id)
