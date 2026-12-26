"""MCP tool handlers for the embedded kernel.

Phase 1 exposes skill_index, skill_plan, skill_run, and skill_resume.
skill_resume continues a stored task from its receipts. These functions are
the tools; a host can register them with an MCP SDK without changing planning
or execution.
"""

from __future__ import annotations

from pathlib import Path

from adapters.embedded.runtime import load_router, make_engine
from core.indexer import IndexReport

TOOL_NAMES = ("skill_index", "skill_plan", "skill_run", "skill_resume")


def _report_payload(report: IndexReport) -> dict:
    return {
        "mode": report.mode,
        "parsed": report.parsed,
        "reused": report.reused,
        "skipped_untrusted": report.skipped_untrusted,
        "invalid": report.invalid,
        "notes": report.notes,
        "skills": [meta.model_dump(mode="json") for meta in report.skills],
        "catalog_only": [entry.model_dump(mode="json") for entry in report.catalog_only],
    }


async def skill_index(skills_dir: str, state_dir: str, refresh: bool = False) -> dict:
    engine = make_engine(Path(state_dir))
    report = engine.index([Path(skills_dir)], refresh=refresh)
    return _report_payload(report)


async def skill_plan(
    task: str,
    skills_dir: str,
    state_dir: str,
    strategy: str = "simplicity_first",
    max_bytes: int = 24000,
    router_fixture: str | None = None,
) -> dict:
    """Return the DAG plus the write nodes a caller must approve."""
    engine = make_engine(Path(state_dir))
    dag, dropped, warnings = await engine.build(
        task=task,
        roots=[Path(skills_dir)],
        strategy=strategy,  # type: ignore[arg-type]
        budget=max_bytes,
        router=load_router(Path(router_fixture) if router_fixture else None),
    )
    plan = dag.public_dict()
    return {
        "plan": plan,
        "dropped": dropped,
        "warnings": warnings,
        "pending_write_nodes": plan["pending_write_nodes"],
        "side_effects": plan["side_effects"],
    }


async def skill_run(
    task: str,
    skills_dir: str,
    state_dir: str,
    approved_write_nodes: list[str] | None = None,
    strategy: str = "simplicity_first",
    max_bytes: int = 24000,
    router_fixture: str | None = None,
    llm_fixture: str | None = None,
) -> dict:
    """Execute only write nodes listed in approved_write_nodes."""
    engine = make_engine(
        Path(state_dir),
        approved=list(approved_write_nodes or []),
        auto_approve=False,
        llm_fixture=Path(llm_fixture) if llm_fixture else None,
        interactive=False,
    )
    dag, dropped, warnings = await engine.build(
        task=task,
        roots=[Path(skills_dir)],
        strategy=strategy,  # type: ignore[arg-type]
        budget=max_bytes,
        router=load_router(Path(router_fixture) if router_fixture else None),
    )
    receipts = await engine.run(dag)
    return {
        "plan": dag.public_dict(),
        "dropped": dropped,
        "warnings": warnings,
        "receipts": receipts,
    }


async def skill_resume(
    task_id: str,
    state_dir: str,
    approved_write_nodes: list[str] | None = None,
    llm_fixture: str | None = None,
) -> dict:
    """Reuse and rerun the same nodes as the CLI resume command for this task."""
    engine = make_engine(
        Path(state_dir),
        approved=list(approved_write_nodes or []),
        auto_approve=False,
        llm_fixture=Path(llm_fixture) if llm_fixture else None,
        interactive=False,
    )
    return await engine.resume(task_id)
