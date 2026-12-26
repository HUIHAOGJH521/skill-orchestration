"""sk-orch: index, doctor, trust, build, run, receipt, resume."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from adapters.embedded.mcp_server import _report_payload
from adapters.embedded.runtime import configure_stdio, load_router, make_engine
from core.errors import (
    DoctorError,
    ExecutionRejected,
    FusionRejected,
    PlanRejected,
    RetrievalRejected,
    SkillOrchestrationError,
)
from core.indexer import IndexReport


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sk-orch", description="Embedded skill orchestration")
    parser.add_argument(
        "--state-dir",
        default=str(Path.cwd() / ".sk-orch"),
        help="Local SQLite, locks, and artifacts. Defaults to ./.sk-orch",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    index_p = sub.add_parser("index", help="Index trusted SKILL.md files")
    index_p.add_argument("paths", nargs="+")
    index_p.add_argument("--json", action="store_true")
    index_p.add_argument("--refresh", action="store_true")

    doctor_p = sub.add_parser("doctor", help="Reject incomplete or cyclic skills")
    doctor_p.add_argument("paths", nargs="+")
    doctor_p.add_argument("--json", action="store_true")
    doctor_p.add_argument(
        "--deep",
        action="store_true",
        help="Run the same strict checks as doctor",
    )
    doctor_p.add_argument(
        "--strict",
        action="store_true",
        help="Treat catalog-only skills (name and description only) as errors",
    )

    trust_p = sub.add_parser("trust", help="Trust a skill directory")
    trust_p.add_argument("path")

    build_p = sub.add_parser("build", help="Plan a task without executing it")
    build_p.add_argument("--task", required=True)
    build_p.add_argument("--skills", required=True)
    build_p.add_argument(
        "--strategy",
        default="simplicity_first",
        choices=["efficiency_first", "quality_first", "simplicity_first"],
    )
    build_p.add_argument("--budget", type=int, default=24000)
    build_p.add_argument("--router-fixture")
    build_p.add_argument("--json", action="store_true")

    run_p = sub.add_parser("run", help="Plan and execute inside the engine")
    run_p.add_argument("--task", required=True)
    run_p.add_argument("--skills", required=True)
    run_p.add_argument(
        "--strategy",
        default="simplicity_first",
        choices=["efficiency_first", "quality_first", "simplicity_first"],
    )
    run_p.add_argument("--budget", type=int, default=24000)
    run_p.add_argument("--router-fixture")
    run_p.add_argument("--llm-fixture")
    run_p.add_argument("--auto-approve", action="store_true", help="Skip write confirmation")
    run_p.add_argument("--approve", default="", help="Comma-separated write node ids to approve")
    run_p.add_argument("--json", action="store_true")

    receipt_p = sub.add_parser("receipt", help="Show stored receipts")
    receipt_p.add_argument("--task-id")
    receipt_p.add_argument("--json", action="store_true")

    resume_p = sub.add_parser("resume", help="Reuse unchanged receipts and rerun the rest")
    resume_p.add_argument("--task-id", required=True)
    resume_p.add_argument("--auto-approve", action="store_true", help="Skip write confirmation")
    resume_p.add_argument("--approve", default="", help="Comma-separated write node ids to approve")
    resume_p.add_argument("--llm-fixture")
    resume_p.add_argument("--json", action="store_true")
    return parser


def _emit(payload, as_json: bool) -> None:
    if as_json:
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
    else:
        print(payload)


def _catalog(report: IndexReport) -> str:
    lines = [
        f"mode: {report.mode}",
        f"executable: {len(report.skills)}",
        "name\ttype\tro\tbytes\tsummary",
    ]
    for meta in report.skills:
        read_only = "yes" if meta.read_only else "no"
        summary = " ".join(meta.summary.split())
        if len(summary) > 180:
            summary = summary[:177] + "..."
        lines.append(f"{meta.name}\t{meta.type.value}\t{read_only}\t{meta.byte_size}\t{summary}")
    if report.catalog_only:
        lines.append(f"catalog_only: {len(report.catalog_only)} (listed, not executable)")
        for entry in report.catalog_only:
            description = " ".join(entry.description.split())
            if len(description) > 180:
                description = description[:177] + "..."
            lines.append(f"{entry.name}\t-\t-\t{entry.byte_size}\t{description}")
    if report.skipped_untrusted:
        lines.append(f"skipped_untrusted: {len(report.skipped_untrusted)}")
        for item in report.skipped_untrusted:
            lines.append(f"- {item}")
    if report.invalid:
        lines.append("invalid:")
        for item in report.invalid:
            lines.append(f"- {item}")
    for note in report.notes:
        lines.append(note)
    return "\n".join(lines)


def _fail(exc: SkillOrchestrationError) -> int:
    print(str(exc), file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = _parser().parse_args(argv)
    state_dir = Path(args.state_dir)
    try:
        if args.command == "trust":
            engine = make_engine(state_dir)
            trusted = engine.trust(Path(args.path))
            print(trusted)
            return 0
        if args.command == "index":
            engine = make_engine(state_dir)
            report = engine.index([Path(path) for path in args.paths], refresh=args.refresh)
            if args.json:
                _emit(_report_payload(report), True)
            else:
                print(_catalog(report))
            return 0
        if args.command == "doctor":
            # --deep is the documented name for this same strict check.
            _ = args.deep
            engine = make_engine(state_dir)
            report = engine.doctor([Path(path) for path in args.paths], strict=args.strict)
            errors, warnings = report.errors, report.warnings
            if args.json:
                _emit(
                    {
                        "count": len(report.metas),
                        "catalog_only": [entry.name for entry in report.catalog_only],
                        "errors": errors,
                        "warnings": warnings,
                    },
                    True,
                )
            else:
                print(f"skills: {len(report.metas)}")
                print(f"catalog_only: {len(report.catalog_only)}")
                print(f"errors: {len(errors)}")
                for item in errors:
                    print(f"- {item}")
                print(f"warnings: {len(warnings)}")
                for item in warnings:
                    print(f"- {item}")
                if not errors and not warnings:
                    print("ok")
            return 1 if errors else 0
        if args.command == "build":
            engine = make_engine(state_dir)
            dag, dropped, warnings = _run(
                engine.build(
                    task=args.task,
                    roots=[Path(args.skills)],
                    strategy=args.strategy,
                    budget=args.budget,
                    router=load_router(Path(args.router_fixture) if args.router_fixture else None),
                )
            )
            payload = {"plan": dag.public_dict(), "dropped": dropped, "warnings": warnings}
            if args.json:
                _emit(payload, True)
            else:
                _emit(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), False)
            return 0
        if args.command == "run":
            approved = [item for item in args.approve.split(",") if item]
            engine = make_engine(
                state_dir,
                approved=approved,
                auto_approve=args.auto_approve,
                llm_fixture=Path(args.llm_fixture) if args.llm_fixture else None,
                interactive=not args.auto_approve and not approved,
            )
            dag, dropped, warnings = _run(
                engine.build(
                    task=args.task,
                    roots=[Path(args.skills)],
                    strategy=args.strategy,
                    budget=args.budget,
                    router=load_router(Path(args.router_fixture) if args.router_fixture else None),
                )
            )
            receipts = _run(engine.run(dag))
            payload = {
                "plan": dag.public_dict(),
                "dropped": dropped,
                "warnings": warnings,
                "receipts": receipts,
            }
            if args.json:
                _emit(payload, True)
            else:
                for receipt in receipts:
                    print(f"{receipt['node_id']}: {receipt['status']}")
            return 0
        if args.command == "receipt":
            engine = make_engine(state_dir)
            rows = engine.receipts(args.task_id)
            if args.json or True:
                _emit(rows, True)
            return 0
        if args.command == "resume":
            approved = [item for item in args.approve.split(",") if item]
            engine = make_engine(
                state_dir,
                approved=approved,
                auto_approve=args.auto_approve,
                llm_fixture=Path(args.llm_fixture) if args.llm_fixture else None,
                interactive=not args.auto_approve and not approved,
            )
            result = _run(engine.resume(args.task_id))
            if args.json:
                _emit(result, True)
            else:
                print("reused: " + ", ".join(result["reused"]))
                print("rerun: " + ", ".join(result["rerun"]))
                for receipt in result["receipts"]:
                    mark = " reused" if receipt.get("reused") else ""
                    print(f"{receipt['node_id']}: {receipt['status']}{mark}")
            return 0
    except (DoctorError, ExecutionRejected, FusionRejected, PlanRejected, RetrievalRejected) as exc:
        return _fail(exc)
    return 2


def _run(awaitable):
    import asyncio

    return asyncio.run(awaitable)


if __name__ == "__main__":
    raise SystemExit(main())
