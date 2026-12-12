"""Persisted async operation ledger (``<state_dir>/plugins/ops.json``) with startup reconciliation.

Records install, upgrade, rollback and uninstall progress steps alongside the owning Bridge process identity so a
restart automatically settles orphaned ``running`` operations into retryable ``failed`` states. Standard library only.
"""
from __future__ import annotations

import os
import secrets
from typing import Any

from covey.core import plugin_store
from covey.core.file_lock import file_lock
from covey.core.process import is_owned, process_identity
from covey.core.state import ensure_private_dir, read_object, update_json, utc_now_iso

MAX_OPS_KEPT = 20
VALID_OP_KINDS = ("install", "upgrade", "rollback", "uninstall")
VALID_OP_STATES = ("running", "needs_consent", "succeeded", "failed", "canceled")
VALID_STEP_STATES = ("pending", "running", "done", "failed", "skipped")


def list_ops(paths: plugin_store.PluginPaths, active_only: bool = False) -> list[dict[str, Any]]:
    """Read operation records from ``ops.json`` (read-only snapshot)."""
    data = read_object(paths.ops_file)
    ops = [dict(item) for item in data.get("ops", []) if isinstance(item, dict)]
    if active_only:
        return [op for op in ops if op.get("state") in ("running", "needs_consent")]
    return ops


def get_op(paths: plugin_store.PluginPaths, op_run_id: str) -> dict[str, Any] | None:
    for item in list_ops(paths):
        if item.get("op_run_id") == op_run_id:
            return item
    return None


def start_op(paths: plugin_store.PluginPaths, plugin_id: str, kind: str,
             step_keys: tuple[str, ...] | list[str]) -> dict[str, Any]:
    """Create a new persisted operation record in state ``running`` bound to this process identity."""
    if kind not in VALID_OP_KINDS:
        raise ValueError(f"不支持的插件操作类型: {kind!r}")
    ensure_private_dir(paths.instance_dir)
    lock_path = paths.ops_file.with_name("ops.lock")
    now = utc_now_iso()
    op_run_id = f"op-{secrets.token_hex(8)}"
    record = {
        "op_run_id": op_run_id,
        "plugin_id": plugin_id,
        "kind": kind,
        "state": "running",
        "owner": process_identity(os.getpid()),
        "steps": [{"key": str(key), "state": "pending"} for key in step_keys],
        "next": "",
        "retryable": False,
        "error": "",
        "started_at": now,
        "updated_at": now,
        "finished_at": "",
    }

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        ops = [dict(item) for item in data.get("ops", []) if isinstance(item, dict)]
        ops.append(record)
        if len(ops) > MAX_OPS_KEPT:
            ops = ops[-MAX_OPS_KEPT:]
        return {"schema_version": 1, "ops": ops}

    with file_lock(lock_path):
        update_json(paths.ops_file, apply, ensure_ascii=False, indent=2)
    return dict(record)


def update_step(paths: plugin_store.PluginPaths, op_run_id: str, step_key: str,
                step_state: str, *, error: str = "", done_bytes: int | None = None,
                total_bytes: int | None = None) -> dict[str, Any] | None:
    """Update a single step inside an existing operation record under lock."""
    if step_state not in VALID_STEP_STATES:
        raise ValueError(f"非法步骤状态: {step_state!r}")
    ensure_private_dir(paths.instance_dir)
    lock_path = paths.ops_file.with_name("ops.lock")
    saved: list[dict[str, Any] | None] = [None]

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        ops = [dict(item) for item in data.get("ops", []) if isinstance(item, dict)]
        now = utc_now_iso()
        for op in ops:
            if op.get("op_run_id") != op_run_id:
                continue
            steps = [dict(s) for s in op.get("steps", []) if isinstance(s, dict)]
            matched = False
            for step in steps:
                if step.get("key") == step_key:
                    step["state"] = step_state
                    if error:
                        step["error"] = error
                    if done_bytes is not None:
                        step["done_bytes"] = int(done_bytes)
                    if total_bytes is not None:
                        step["total_bytes"] = int(total_bytes)
                    matched = True
                    break
            if not matched:
                entry: dict[str, Any] = {"key": step_key, "state": step_state}
                if error:
                    entry["error"] = error
                steps.append(entry)
            op["steps"] = steps
            op["updated_at"] = now
            saved[0] = dict(op)
            break
        return {"schema_version": 1, "ops": ops}

    with file_lock(lock_path):
        update_json(paths.ops_file, apply, ensure_ascii=False, indent=2)
    return saved[0]


def finish_op(paths: plugin_store.PluginPaths, op_run_id: str, final_state: str, *,
              error: str = "", next_action: str = "", retryable: bool = False) -> dict[str, Any] | None:
    """Transition an operation to a terminal or consent-waiting state."""
    if final_state not in VALID_OP_STATES:
        raise ValueError(f"非法操作终态: {final_state!r}")
    ensure_private_dir(paths.instance_dir)
    lock_path = paths.ops_file.with_name("ops.lock")
    saved: list[dict[str, Any] | None] = [None]

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        ops = [dict(item) for item in data.get("ops", []) if isinstance(item, dict)]
        now = utc_now_iso()
        for op in ops:
            if op.get("op_run_id") != op_run_id:
                continue
            op["state"] = final_state
            op["error"] = error
            op["next"] = next_action
            op["retryable"] = bool(retryable)
            op["updated_at"] = now
            if final_state in ("succeeded", "failed", "canceled"):
                op["finished_at"] = now
            saved[0] = dict(op)
            break
        return {"schema_version": 1, "ops": ops}

    with file_lock(lock_path):
        update_json(paths.ops_file, apply, ensure_ascii=False, indent=2)
    return saved[0]


def reconcile_ops_on_startup(paths: plugin_store.PluginPaths) -> list[dict[str, Any]]:
    """Settle orphaned ``running`` ops left behind by a crashed or restarted Bridge process."""
    if not paths.ops_file.exists():
        return []
    ensure_private_dir(paths.instance_dir)
    lock_path = paths.ops_file.with_name("ops.lock")
    settled: list[dict[str, Any]] = []

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        ops = [dict(item) for item in data.get("ops", []) if isinstance(item, dict)]
        now = utc_now_iso()
        for op in ops:
            if op.get("state") != "running":
                continue
            if is_owned(op.get("owner")):
                continue
            steps = []
            for step in op.get("steps", []):
                if isinstance(step, dict):
                    copy = dict(step)
                    if copy.get("state") == "running":
                        copy["state"] = "failed"
                        copy["error"] = "服务重启导致步骤中断"
                    steps.append(copy)
            op["steps"] = steps
            op["state"] = "failed"
            op["retryable"] = True
            op["error"] = "服务重启导致操作中断，请重试"
            op["updated_at"] = now
            op["finished_at"] = now
            settled.append(dict(op))
        return {"schema_version": 1, "ops": ops}

    with file_lock(lock_path):
        update_json(paths.ops_file, apply, ensure_ascii=False, indent=2)
    return settled
