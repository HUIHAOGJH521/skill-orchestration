"""Run a DAG inside the engine. Nodes are not handed back to the host."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from core.errors import ExecutionRejected
from core.planner import DAGNode, ExecutionDAG
from core.ports import ApprovalGate, LLMClient, LockProvider, StateStore
from core.schema import ExecutionMode, TrustStatus, is_generalized_lock

ENV_ALLOW = {
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "APPDATA",
    "LANG",
    "LC_ALL",
    "PYTHONUTF8",
    "PYTHONIOENCODING",
    "PYTHONUNBUFFERED",
    "PYTHONHASHSEED",
}
SPILL_BYTES = 4096
_VAR = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def render_resource_key(template: str, inputs: dict, *, allow_global_lock: bool) -> str:
    def replace(match):
        name = match.group(1)
        if name not in inputs:
            raise ExecutionRejected(f"resource_key variable {{{name}}} is missing from node inputs")
        return str(inputs[name])

    rendered = _VAR.sub(replace, template)
    if is_generalized_lock(rendered) and not allow_global_lock:
        raise ExecutionRejected("rendered resource_key is a generalized lock key")
    return rendered


def _script_env() -> dict[str, str]:
    env = {key: os.environ[key] for key in ENV_ALLOW if key in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _validate_output(node: DAGNode, output: object) -> dict:
    if not isinstance(output, dict):
        raise ExecutionRejected("output is not a JSON object")
    missing = [key for key in node.io_outputs if key not in output]
    if missing:
        raise ExecutionRejected("missing outputs: " + ", ".join(missing))
    return output


def _spill(output: dict, artifacts: Path, node_id: str) -> dict:
    raw = json.dumps(output, ensure_ascii=False, sort_keys=True).encode("utf-8")
    if len(raw) <= SPILL_BYTES:
        return output
    artifacts.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()
    path = artifacts / f"{node_id}-{digest[:12]}.json"
    path.write_bytes(raw)
    preview = raw[:80].decode("utf-8", errors="ignore")
    return {
        "truncated": True,
        "summary": f"{len(raw)} bytes stored; preview={preview!r}",
        "artifact_path": str(path),
        "artifact_sha256": digest,
    }


async def _run_script(node: DAGNode, inputs: dict) -> dict:
    if node.trust_status != TrustStatus.trusted:
        raise ExecutionRejected("untrusted directory cannot be executed")
    if not node.entrypoint:
        raise ExecutionRejected("script_only skill is missing entrypoint")
    skill_root = Path(node.skill_path).resolve().parent
    relative = Path(node.entrypoint)
    if relative.is_absolute() or ".." in relative.parts:
        raise ExecutionRejected("entrypoint escapes the skill directory")
    target = (skill_root / relative).resolve()
    if not target.is_relative_to(skill_root):
        raise ExecutionRejected("entrypoint escapes the skill directory")
    if not target.is_file():
        raise ExecutionRejected(f"entrypoint not found: {node.entrypoint}")
    payload = json.dumps(
        {"node_id": node.node_id, "skill": node.skill_name, "inputs": inputs},
        ensure_ascii=False,
    ).encode("utf-8")
    command = [sys.executable, str(target)] if target.suffix.lower() == ".py" else [str(target)]
    proc = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(skill_root),
        env=_script_env(),
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(payload), timeout=node.timeout_sec)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise ExecutionRejected("script timed out") from None
    if proc.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace")[:500]
        raise ExecutionRejected(f"script exit {proc.returncode}: {detail}")
    try:
        parsed = json.loads(stdout.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ExecutionRejected("script stdout is not JSON") from exc
    if not isinstance(parsed, dict):
        raise ExecutionRejected("script stdout is not a JSON object")
    return parsed


async def _run_llm(node: DAGNode, inputs: dict, llm: LLMClient) -> dict:
    system = (
        "Return one JSON object containing the declared outputs. "
        "Do not ask to run a script. This call is the only model turn."
    )
    user = json.dumps(
        {
            "skill": node.skill_name,
            "summary": node.summary,
            "inputs": inputs,
            "outputs": node.io_outputs,
        },
        ensure_ascii=False,
    )
    result = await llm.complete(skill_name=node.skill_name, system=system, user=user)
    if not isinstance(result, dict):
        raise ExecutionRejected("llm output is not a JSON object")
    result.pop("script", None)
    return result


async def _run_hybrid(node: DAGNode, inputs: dict, llm: LLMClient) -> dict:
    current = dict(inputs)
    for _turn in range(node.max_turns):
        system = (
            "Either return {\"done\": true, \"output\": {...}} or "
            "{\"done\": false, \"script\": <declared entrypoint>, \"input\": {...}}. "
            "You may only name the skill's declared entrypoint."
        )
        user = json.dumps(
            {"skill": node.skill_name, "inputs": current, "entrypoint": node.entrypoint, "outputs": node.io_outputs},
            ensure_ascii=False,
        )
        result = await llm.complete(skill_name=node.skill_name, system=system, user=user)
        if not isinstance(result, dict):
            raise ExecutionRejected("hybrid llm output is not a JSON object")
        if result.get("done"):
            output = result.get("output", {key: value for key, value in result.items() if key not in {"done", "script", "input"}})
            if not isinstance(output, dict):
                raise ExecutionRejected("hybrid output is not a JSON object")
            return output
        script = result.get("script")
        if script != node.entrypoint:
            raise ExecutionRejected("hybrid can only run the skill's declared entrypoint")
        script_input = result.get("input", current)
        if not isinstance(script_input, dict):
            raise ExecutionRejected("hybrid script input is not a JSON object")
        produced = await _run_script(node, script_input)
        current = {**inputs, "previous": produced}
    raise ExecutionRejected("hybrid exceeded max_turns")


async def _produce(node: DAGNode, inputs: dict, llm: LLMClient) -> dict:
    if node.trust_status != TrustStatus.trusted:
        raise ExecutionRejected("untrusted directory cannot be executed")
    if node.execution_mode == ExecutionMode.llm_only:
        return await _run_llm(node, inputs, llm)
    if node.execution_mode == ExecutionMode.script_only:
        return await _run_script(node, inputs)
    if node.execution_mode == ExecutionMode.hybrid:
        return await _run_hybrid(node, inputs, llm)
    raise ExecutionRejected(f"unknown execution mode {node.execution_mode}")


def _bind(node: DAGNode, receipts: dict[str, dict], task: str) -> dict:
    bound: dict = {}
    for field, source in node.input_bindings.items():
        upstream, output_field = source.split(".", 1)
        receipt = receipts[upstream]
        payload = receipt.get("output")
        if isinstance(payload, dict) and payload.get("truncated") is True:
            bound[field] = {
                "summary": payload.get("summary"),
                "artifact_path": payload.get("artifact_path"),
                "artifact_sha256": payload.get("artifact_sha256"),
            }
            continue
        if not isinstance(payload, dict) or output_field not in payload:
            if receipt["status"] == "degraded":
                bound[field] = None
                continue
            raise ExecutionRejected(f"cannot bind {source} for {node.node_id}")
        bound[field] = payload[output_field]
    if "task" in node.io_inputs and "task" not in bound:
        bound["task"] = task
    for field in _VAR.findall(node.resource_key or ""):
        if field in bound:
            continue
        match = re.search(rf"(?:^|[\s,]){re.escape(field)}=([^\s,]+)", task)
        if match:
            bound[field] = match.group(1)
    return bound


def _receipt(
    *,
    task_id: str,
    node: DAGNode,
    status: str,
    output,
    error: str | None,
    attempts: int,
    artifact_path: str | None = None,
    artifact_sha256: str | None = None,
) -> dict:
    summary = None
    if isinstance(output, dict) and output.get("truncated") is True:
        summary = output.get("summary")
        artifact_path = output.get("artifact_path")
        artifact_sha256 = output.get("artifact_sha256")
    elif isinstance(output, dict):
        summary = json.dumps(output, ensure_ascii=False)[:180]
    return {
        "task_id": task_id,
        "node_id": node.node_id,
        "skill_sha256": node.content_sha256,
        "status": status,
        "output": output,
        "output_summary": summary,
        "artifact_path": artifact_path,
        "artifact_sha256": artifact_sha256,
        "error": error,
        "attempts": attempts,
    }


async def execute_dag(
    dag: ExecutionDAG,
    *,
    approval: ApprovalGate,
    locks: LockProvider,
    llm: LLMClient,
    store: StateStore,
    artifacts: Path,
    reused_receipts: dict[str, dict] | None = None,
) -> list[dict]:
    """Bind, approve, lock, execute, validate, spill, then write the receipt.

    reused_receipts are prior successes whose skill file and upstream nodes
    did not change. Those nodes are not executed again.
    """
    reused_receipts = reused_receipts or {}
    receipts: dict[str, dict] = {}
    nodes = {node.node_id: node for node in dag.nodes}

    async def run_node(node: DAGNode) -> None:
        for dep in node.depends_on:
            status = receipts[dep]["status"]
            if status in {"failed", "skipped"}:
                receipt = _receipt(
                    task_id=dag.dag_id,
                    node=node,
                    status="skipped",
                    output=None,
                    error=f"dependency {dep} is {status}",
                    attempts=0,
                )
                receipts[node.node_id] = receipt
                store.add_receipt(dag.dag_id, node.node_id, receipt)
                return
        prior = reused_receipts.get(node.node_id)
        if prior is not None:
            receipt = dict(prior)
            receipt["reused"] = True
            receipts[node.node_id] = receipt
            store.add_receipt(dag.dag_id, node.node_id, receipt)
            return
        try:
            bound = _bind(node, receipts, dag.task)
        except ExecutionRejected as exc:
            receipt = _receipt(
                task_id=dag.dag_id,
                node=node,
                status="failed" if node.is_critical else "degraded",
                output=None,
                error=str(exc),
                attempts=0,
            )
            receipts[node.node_id] = receipt
            store.add_receipt(dag.dag_id, node.node_id, receipt)
            return

        summary = f"{node.skill_name}: {node.summary}"
        if not node.read_only and not approval.approve(node.node_id, read_only=False, summary=summary):
            receipt = _receipt(
                task_id=dag.dag_id,
                node=node,
                status="failed",
                output=None,
                error="approval required",
                attempts=0,
            )
            receipts[node.node_id] = receipt
            store.add_receipt(dag.dag_id, node.node_id, receipt)
            return

        async def attempt() -> dict:
            produced = await _produce(node, bound, llm)
            return _validate_output(node, produced)

        attempts = 0
        tries = 2 if node.idempotent else 1
        last_error: Exception | None = None

        async def guarded() -> dict:
            nonlocal attempts, last_error
            for _ in range(tries):
                attempts += 1
                try:
                    return await attempt()
                except Exception as exc:  # noqa: BLE001 - node failures become receipts
                    last_error = exc
            assert last_error is not None
            raise last_error

        try:
            if node.read_only or not node.resource_key:
                output = await guarded()
            else:
                key = render_resource_key(
                    node.resource_key,
                    bound,
                    allow_global_lock=node.allow_global_lock,
                )
                async with locks.acquire(key):
                    output = await guarded()
        except Exception as exc:  # noqa: BLE001 - recorded, not invented
            status = "failed" if node.is_critical else "degraded"
            receipt = _receipt(
                task_id=dag.dag_id,
                node=node,
                status=status,
                output=None,
                error=str(exc),
                attempts=attempts,
            )
            receipts[node.node_id] = receipt
            store.add_receipt(dag.dag_id, node.node_id, receipt)
            return

        spilled = _spill(output, artifacts, node.node_id)
        receipt = _receipt(
            task_id=dag.dag_id,
            node=node,
            status="succeeded",
            output=spilled,
            error=None,
            attempts=attempts,
        )
        receipts[node.node_id] = receipt
        store.add_receipt(dag.dag_id, node.node_id, receipt)

    for batch in dag.batches:
        await asyncio.gather(*(run_node(nodes[node_id]) for node_id in batch))
    return [receipts[node.node_id] for node in dag.nodes if node.node_id in receipts]
