"""agy PreToolUse guard hook for remote-execution workspaces (fail-closed, stdlib only).

Run by agy as ``python3 -I -B remote_guard_hook.py <guard_config.json>``. Blocks all local host shell and
filesystem tools except exact whitelisted Covey turn files (``agy-turn.md``, ``checkpoint_path``, pulled media,
incoming attachments, and MCP schema files) and explicitly authorized MCP servers. In read-only turns
(``read_only=True``, e.g. READ/LEAD), remote write/exec tools are denied on both ``call_mcp_tool`` and direct tool
invocations. Any missing/malformed config or unexpected exception fails closed with ``deny``.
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
READ_ONLY_REMOTE_TOOLS = frozenset({"win_info", "win_list", "win_read", "win_grep", "win_pull_file"})
WRITE_REMOTE_TOOLS = frozenset({"win_write", "win_edit", "win_exec"})
DIRECT_REMOTE_TOOLS = READ_ONLY_REMOTE_TOOLS | WRITE_REMOTE_TOOLS


def _deny(reason: str) -> dict[str, Any]:
    return {"decision": "deny", "reason": reason}


def _parse_path_list(raw: Any, field: str) -> list[Path]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ValueError(f"{field} 必须是字符串列表")
    found: list[Path] = []
    for item in raw:
        text = item.strip()
        if text:
            found.append(Path(text).expanduser().resolve(strict=False))
    return found


def _validate_cfg(cfg: Any) -> tuple[str, set[str], bool, list[Path], list[Path], list[Path]]:
    if not isinstance(cfg, dict) or not cfg:
        raise ValueError("守卫配置为空或格式错误")
    raw_servers = cfg.get("allow_mcp_servers")
    if not isinstance(raw_servers, list) or not raw_servers or not all(isinstance(s, str) and s.strip() for s in raw_servers):
        raise ValueError("allow_mcp_servers 必须是非空字符串列表")
    allow_servers = {s.strip() for s in raw_servers}

    if "read_only" not in cfg or not isinstance(cfg["read_only"], bool):
        raise ValueError("read_only 必须显式提供且为布尔值")
    raw_ro = cfg["read_only"]

    node = cfg.get("node", "远端节点")
    if not isinstance(node, str) or not node.strip():
        raise ValueError("node 必须是非空字符串")

    allow_read_dirs = _parse_path_list(cfg.get("allow_read_dirs"), "allow_read_dirs")
    allow_read_files = _parse_path_list(cfg.get("allow_read_files"), "allow_read_files")
    allow_write_files = _parse_path_list(cfg.get("allow_write_files"), "allow_write_files")
    return node.strip(), allow_servers, raw_ro, allow_read_dirs, allow_read_files, allow_write_files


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


def _direct_win_exec_tool(low: str) -> str | None:
    if low in DIRECT_REMOTE_TOOLS:
        return low
    for prefix in ("mcp__win_exec__", "win_exec:", "win_exec/"):
        if low.startswith(prefix):
            return low[len(prefix):]
    return None


def _decide_inner(payload: Any, cfg: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return _deny("远端执行守卫未能解析调用参数，默认拒绝")

    node, allow_servers, read_only, allow_read_dirs, allow_read_files, allow_write_files = _validate_cfg(cfg)

    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else payload
    raw_name = tool_call.get("name") or tool_call.get("toolName") or ""
    if not isinstance(raw_name, str):
        return _deny("远端执行守卫收到非法工具名，默认拒绝")
    name = raw_name.strip()
    args = _extract_args(tool_call)
    low = name.lower()

    if low == "call_mcp_tool":
        raw_server = (args.get("ServerName") or args.get("serverName")
                      or args.get("server_name") or args.get("server") or "")
        server = raw_server.strip() if isinstance(raw_server, str) else ""
        if not server or server not in allow_servers:
            return _deny(f"当前话题处于远端执行模式（目标 {node}），只允许调用 {sorted(allow_servers)} MCP（拒绝了 {server or '未知 MCP'}）。")
        if server == "win_exec" and read_only:
            raw_tool = (args.get("ToolName") or args.get("toolName")
                        or args.get("tool_name") or args.get("tool") or args.get("name") or "")
            tool_name = raw_tool.strip().lower() if isinstance(raw_tool, str) else ""
            if tool_name not in READ_ONLY_REMOTE_TOOLS:
                return _deny(f"当前处于只读模式（目标 {node}），禁止调用远端写入/命令工具 {tool_name or '未知工具'}。")
        return {"decision": "allow"}

    direct_tool = _direct_win_exec_tool(low)
    if direct_tool is not None:
        if "win_exec" not in allow_servers:
            return _deny(f"当前话题未授权调用 win_exec MCP（拒绝了 {name}）。")
        if read_only and direct_tool not in READ_ONLY_REMOTE_TOOLS:
            return _deny(f"当前处于只读模式（目标 {node}），禁止直接调用远端写入/命令工具 {name}。")
        if direct_tool not in DIRECT_REMOTE_TOOLS:
            return _deny(f"未知远端工具 {name}，默认拒绝。")
        return {"decision": "allow"}

    if low in READ_TOOLS:
        path_arg = args.get("Path") or args.get("path") or args.get("AbsolutePath") or ""
        if _path_in_files(path_arg, allow_read_files) or _path_in_dirs(path_arg, allow_read_dirs):
            return {"decision": "allow"}
        return _deny(f"当前话题的目标机器在远端 {node}，禁止读取本机工作区外文件；请改用 win_exec MCP 的 win_read / win_list / win_grep。")

    if low in WRITE_TOOLS:
        if read_only:
            return _deny(f"当前处于只读模式（目标 {node}），禁止调用本机写入工具 {name}。")
        path_arg = args.get("Path") or args.get("path") or args.get("TargetFile") or args.get("AbsolutePath") or ""
        if _path_in_files(path_arg, allow_write_files):
            return {"decision": "allow"}
        return _deny(f"当前话题的目标机器在远端 {node}，本机只允许写入当前任务检查点；改代码请改用 win_exec MCP 的 win_write / win_edit。")

    if low in SAFE_NON_LOCAL_TOOLS:
        return {"decision": "allow"}

    return _deny(
        f"当前话题处于远端执行模式（目标 {node}），禁止调用本机工具 {name or '未知工具'}。"
        "请改用 win_exec MCP 工具。"
    )


def decide(payload: Any, cfg: Any) -> dict[str, Any]:
    """Return ``{"decision": "allow"|"deny", ...}`` for one agy PreToolUse payload; always fails closed."""
    try:
        return _decide_inner(payload, cfg)
    except Exception as exc:  # noqa: BLE001 - fail closed on any malformed rule or runtime error
        return _deny(f"远端执行守卫判定异常（{type(exc).__name__}），默认拒绝")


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
