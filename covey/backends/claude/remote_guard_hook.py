"""Claude Code PreToolUse guard hook for remote-execution workspaces (fail-closed, stdlib only).

Run by Claude Code as ``python3 -I -B remote_guard_hook.py <guard_config.json>``.
Reads one PreToolUse call JSON from stdin (``tool_name``, ``tool_input``, ``cwd``):
- Exits ``0`` when allowed.
- Exits ``2`` with a Chinese reason on stderr when denied (enforced even under ``--dangerously-skip-permissions``).

Blocks all local host shell and filesystem tools except:
- ``Read`` on exact whitelisted Covey turn files (``claude-turn.md``, ``checkpoint_path``) or whitelisted directories
  (``incoming_media``, ``remote-pull/<topic>``), canonicalized via ``Path.resolve(strict=False)`` (realpath).
- ``Write`` on exact whitelisted ``checkpoint_path`` when ``read_only`` is ``False``.
- ``AskUserQuestion`` when ``read_only`` is ``False``.
- ``mcp__<server>__<tool>`` for explicitly authorized MCP servers; for ``win_exec``, enforces known tool names and
  denies ``win_write`` / ``win_edit`` / ``win_exec`` when ``read_only`` is ``True``.

Any missing/malformed config, invalid field type, missing ``read_only`` bool, or runtime exception fails closed (exit 2).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

READ_ONLY_REMOTE_TOOLS = frozenset({"win_info", "win_list", "win_read", "win_grep", "win_pull_file"})
WRITE_REMOTE_TOOLS = frozenset({"win_write", "win_edit", "win_exec"})
DIRECT_REMOTE_TOOLS = READ_ONLY_REMOTE_TOOLS | WRITE_REMOTE_TOOLS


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
    if not isinstance(raw_servers, list) or not raw_servers or not all(
        isinstance(s, str) and s.strip() for s in raw_servers
    ):
        raise ValueError("allow_mcp_servers 必须是非空字符串列表")
    allow_servers = {s.strip() for s in raw_servers}

    if "read_only" not in cfg or not isinstance(cfg["read_only"], bool):
        raise ValueError("read_only 必须显式提供且为布尔值")
    read_only = cfg["read_only"]

    node = cfg.get("node", "远端节点")
    if not isinstance(node, str) or not node.strip():
        raise ValueError("node 必须是非空字符串")

    allow_read_dirs = _parse_path_list(cfg.get("allow_read_dirs"), "allow_read_dirs")
    allow_read_files = _parse_path_list(cfg.get("allow_read_files"), "allow_read_files")
    allow_write_files = _parse_path_list(cfg.get("allow_write_files"), "allow_write_files")
    return node.strip(), allow_servers, read_only, allow_read_dirs, allow_read_files, allow_write_files


def _resolve_target(raw_path: Any, cwd: str) -> Path | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    expanded = os.path.expanduser(raw_path.strip())
    if not os.path.isabs(expanded):
        expanded = os.path.join(cwd or os.getcwd(), expanded)
    try:
        return Path(expanded).resolve(strict=False)
    except OSError:
        return None


def _path_in_files(raw_path: Any, cwd: str, files: list[Path]) -> bool:
    target = _resolve_target(raw_path, cwd)
    if target is None:
        return False
    return any(target == item for item in files)


def _path_in_dirs(raw_path: Any, cwd: str, dirs: list[Path]) -> bool:
    target = _resolve_target(raw_path, cwd)
    if target is None:
        return False
    return any(target == directory or directory in target.parents for directory in dirs)


def _refusal_inner(call: Any, cfg: Any) -> str:
    if not isinstance(call, dict):
        return "远端执行守卫未能解析调用参数，默认拒绝。"

    node, allow_servers, read_only, allow_read_dirs, allow_read_files, allow_write_files = _validate_cfg(cfg)

    raw_tool = call.get("tool_name")
    if not isinstance(raw_tool, str) or not raw_tool.strip():
        return "远端执行守卫收到非法或空的工具名，默认拒绝。"
    tool = raw_tool.strip()

    raw_input = call.get("tool_input")
    if raw_input is None:
        given: dict[str, Any] = {}
    elif isinstance(raw_input, dict):
        given = raw_input
    else:
        return f"远端执行守卫收到非法参数格式（{tool}），默认拒绝。"

    cwd = str(call.get("cwd") or "")

    if tool.startswith("mcp__"):
        rest = tool[len("mcp__"):]
        server, sep, remote_tool = rest.partition("__")
        if not server or not sep or not remote_tool:
            return f"远端执行守卫收到非法 MCP 工具名 {tool}，默认拒绝。"
        if server not in allow_servers:
            return (
                f"当前话题处于远端执行模式（目标 {node}），只允许调用 {sorted(allow_servers)} MCP"
                f"（拒绝了 {server}）。"
            )
        if server == "win_exec":
            low_tool = remote_tool.lower()
            if low_tool not in DIRECT_REMOTE_TOOLS:
                return f"未知远端工具 {tool}，默认拒绝。"
            if read_only and low_tool not in READ_ONLY_REMOTE_TOOLS:
                return f"当前处于只读模式（目标 {node}），禁止调用远端写入/命令工具 {tool}。"
        return ""

    if tool == "Read":
        path_arg = given.get("file_path") if "file_path" in given else given.get("path")
        if _path_in_files(path_arg, cwd, allow_read_files) or _path_in_dirs(path_arg, cwd, allow_read_dirs):
            return ""
        return (
            f"当前话题的目标机器在远端 {node}，禁止读取本机非白名单文件；"
            "读远端文件请改用 mcp__win_exec__win_read / win_list / win_grep。"
        )

    if tool == "Write":
        if read_only:
            return f"当前处于只读模式（目标 {node}），禁止调用本机写入工具 Write。"
        path_arg = given.get("file_path") if "file_path" in given else given.get("path")
        if _path_in_files(path_arg, cwd, allow_write_files):
            return ""
        return (
            f"当前话题的目标机器在远端 {node}，本机只允许写入当前任务检查点；"
            "改代码请改用 mcp__win_exec__win_write / win_edit。"
        )

    if tool == "AskUserQuestion":
        if read_only:
            return f"当前处于只读模式（目标 {node}），禁止调用 AskUserQuestion。"
        return ""

    return (
        f"当前话题处于远端执行模式（目标 {node}），禁止调用本机工具 {tool}；"
        "请改用 mcp__win_exec__* 远端工具。"
    )


def refusal(call: Any, cfg: Any) -> str:
    """Return '' when allowed or a Chinese refusal reason when denied; always fails closed."""
    try:
        return _refusal_inner(call, cfg)
    except Exception as exc:  # noqa: BLE001 - fail closed on any malformed rule or runtime error
        return f"远端执行守卫判定异常（{type(exc).__name__}），默认拒绝。"


def main(argv: list[str] | None = None, stdin=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        cfg = json.loads(Path(args[0]).read_text(encoding="utf-8-sig")) if args else None
        call = json.load(stdin or sys.stdin)
    except Exception as exc:  # noqa: BLE001 - fail closed on unreadable config or stdin
        print(f"远端执行守卫读取输入失败（{type(exc).__name__}），默认拒绝。", file=sys.stderr)
        return 2
    reason = refusal(call, cfg)
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
