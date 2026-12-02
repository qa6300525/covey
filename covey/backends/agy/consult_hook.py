"""agy's PreToolUse command for a 协作 ask's turn (core/harness.py CONSULT): only agy's built-in tools that read and search
(``READ``) run; every other call, an MCP server's included, is refused with ``REASON``.

backends/agy/bridge.py ``Homes`` writes the consult's scratch home's ``~/.gemini/config/hooks.json`` with this file as
its one hook (``HOOK_NAME``): the home holds none of the owner's MCP servers, hooks, rules or plugins (core/agy_home.py
ScratchHome), the turn runs without --dangerously-skip-permissions (a step that asks is skipped) and with the deny rules
of a turn held to reading (backends/agy/bridge.py READ_ONLY_SETTINGS); this hook is the allow list on top, as Claude Code's
``--tools Read,Grep,Glob`` is. agy runs it before each tool call, the call on stdin as JSON (``toolCall.name``) and reads
one JSON object back: ``PASS`` lets the turn's own permissions decide, ``{"decision": "deny", "reason": ...}`` refuses
the call (its reason reaches the model as the tool's error). Seen on agy 1.5.21 (12-02): read_file ran inside and outside
the workspace; write_file, run_command, search_web and invoke_subagent were refused. Anything this cannot read is
refused: a broken hook never lets a call through. Standard library only, run as a script (``python -I``).
"""
from __future__ import annotations

import json
import sys

HOOK_NAME = "covey-consult"
PASS = {"decision": "ask"}
REASON = "只读咨询只能读文件和搜索，{tool} 不能用"
# agy's built-in tools that only read (1.5: view_file, read_file, grep_search, find_by_name, list_dir; the older names it
# may still offer beside them).
READ = frozenset({"view_file", "read_file", "view_file_outline", "view_code_item", "grep_search", "search_directory",
                  "find_by_name", "find_file", "list_dir", "list_directory"})


def decide(call) -> dict:
    """The answer for the tool ``call`` (agy's stdin, parsed)."""
    tool = str(((call or {}).get("toolCall") or {}).get("name") or "") if isinstance(call, dict) else ""
    if tool in READ:
        return PASS
    return {"decision": "deny", "reason": REASON.format(tool=tool or "这个工具")}


def main() -> int:
    try:
        answer = decide(json.load(sys.stdin))
    except Exception:  # noqa: BLE001 - what cannot be read is refused
        answer = decide(None)
    sys.stdout.write(json.dumps(answer, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
