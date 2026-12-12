"""agy PreToolUse guard hook for remote-execution workspaces (fail-closed, stdlib only).

Run by agy as ``python3 -I -B remote_guard_hook.py <guard_config.json>``. Blocks all local host shell and
filesystem tools except exact whitelisted Covey turn files (``agy-turn.md``, ``checkpoint_path``, pulled media,
incoming attachments, and MCP schema files) and allowed MCP servers (``win_exec`` plus any Bridge MCP servers).
Anything unparseable is denied by default.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HOOK_NAME = "covey-remote-exec"
SAFE_NON_LOCAL_TOOLS = frozenset({"search_web", "update_steps", "ask_question"})
READ_TOOLS = frozenset({"read_file", "view_file"})
WRITE_TOOLS = frozenset({
    "write_file",
    "write_to_file",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
})
DIRECT_REMOTE_TOOLS = frozenset({
    "win_info", "win_list", "win_read", "win_write", "win_edit", "win_grep", "win_exec", "win_pull_file",
})


def _resolve_list(raw: Any) -> list[Path]:
    found: list[Path] = []
    if not isinstance(raw, list):
        return found
    for item in raw:
        if isinstance(item, str) and item.strip():
            try:
                found.append(Path(item).expanduser().resolve(strict=False))
            except OSError:
                pass
    return found


def _path_in_dirs(path_val: Any, dirs: list[Path]) -> bool:
    if not isinstance(path_val, str) or not path_val.strip():
        return False
    try:
        target = Path(path_val).expanduser().resolve(strict=False)
    except OSError:
        return False
    return any(target == d or d in target.parents for d in dirs)


def _path_in_files(path_val: Any, files: list[Path]) -> bool:
    if not isinstance(path_val, str) or not path_val.strip():
        return False
    try:
        target = Path(path_val).expanduser().resolve(strict=False)
    except OSError:
        return False
    return any(target == f for f in files)


def _extract_args(tool_call: dict[str, Any]) -> dict[str, Any]:
    for key in ("arguments", "args", "input", "parameters"):
        val = tool_call.get(key)
        if isinstance(val, dict):
            return val
        if isinstance(val, str) and val.strip().startswith("{"):
            try:
                parsed = json.loads(val)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
    return {}


def decide(payload: Any, cfg: dict[str, Any] | None) -> dict[str, Any]:
    """Return ``{"decision": "allow"|"deny", ...}`` for one agy PreToolUse hook payload."""
    if not isinstance(payload, dict) or not isinstance(cfg, dict):
        return {"decision": "deny", "reason": "远端执行守卫未能解析参数或配置，默认拒绝"}

    node = str(cfg.get("node") or "远端节点")
    allow_servers = {str(s).strip() for s in (cfg.get("allow_mcp_servers") or ["win_exec"]) if str(s).strip()}
    allow_read_dirs = _resolve_list(cfg.get("allow_read_dirs"))
    allow_read_files = _resolve_list(cfg.get("allow_read_files"))
    allow_write_files = _resolve_list(cfg.get("allow_write_files"))

    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else payload
    name = str(tool_call.get("name") or tool_call.get("toolName") or "").strip()
    args = _extract_args(tool_call)
    low = name.lower()

    if low == "call_mcp_tool":
        server = str(args.get("ServerName") or args.get("serverName") or args.get("server") or "").strip()
        if server in allow_servers:
            return {"decision": "allow"}
        return {
            "decision": "deny",
            "reason": f"当前话题处于远端执行模式（目标 {node}），只允许调用 {sorted(allow_servers)} MCP（拒绝了 {server or '未知 MCP'}）。",
        }

    if (
        low in DIRECT_REMOTE_TOOLS
        or low.startswith("mcp__win_exec__")
        or low.startswith("win_exec:")
        or low.startswith("win_exec/")
    ):
        return {"decision": "allow"}

    if low in READ_TOOLS:
        path_arg = args.get("Path") or args.get("path") or args.get("AbsolutePath") or ""
        if _path_in_files(path_arg, allow_read_files) or _path_in_dirs(path_arg, allow_read_dirs):
            return {"decision": "allow"}
        return {
            "decision": "deny",
            "reason": f"当前话题的目标机器在远端 {node}，禁止读取本机工作区外文件；请改用 win_exec MCP 的 win_read / win_list / win_grep。",
        }

    if low in WRITE_TOOLS:
        path_arg = args.get("Path") or args.get("path") or args.get("TargetFile") or args.get("AbsolutePath") or ""
        if _path_in_files(path_arg, allow_write_files):
            return {"decision": "allow"}
        return {
            "decision": "deny",
            "reason": f"当前话题的目标机器在远端 {node}，本机只允许写入当前任务检查点；改代码请改用 win_exec MCP 的 win_write / win_edit。",
        }

    if low in SAFE_NON_LOCAL_TOOLS:
        return {"decision": "allow"}

    return {
        "decision": "deny",
        "reason": (
            f"当前话题处于远端执行模式（目标 {node}），禁止调用本机工具 {name or '未知工具'}。"
            "请改用 win_exec MCP（win_info / win_list / win_read / win_write / win_edit / win_grep / win_exec / win_pull_file）。"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        cfg = json.loads(Path(args[0]).read_text(encoding="utf-8-sig")) if args else None
        payload = json.load(sys.stdin)
    except Exception:  # noqa: BLE001 - fail closed on any unreadable input
        cfg, payload = None, None
    sys.stdout.write(json.dumps(decide(payload, cfg), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
