"""agy's PreToolUse command for the butler's tool budget (COVEY_BUTLER_TOOL_BUDGET, app/prompts.py ``tool_budget``): the
turn's working tool call past the budget is refused with its text, so the butler hands the rest to a topic.

backends/agy/home.py writes the private home's ``~/.gemini/config/hooks.json`` with this file as a hook of its own
(``HOOK_NAME``, beside the owner's hooks) and its ``STATE_FILE`` at the top of that home: {"calls", "text", "count"}. agy
runs it before each tool call, the call on stdin as JSON (``toolCall.name``, ``conversationId``; agy 1.5.20, measured
11-30), and reads one JSON object back:

- ``{"decision": "deny", "reason": ...}`` refuses the call; the reason reaches the model as the tool's error.
- ``PASS`` (``ask``) goes on as without the hook: the turn's own permissions decide (always-proceed runs it, a deny rule
  still refuses it). ``{}`` is no pass: agy refuses a call whose hook says nothing ("tool call denied by pre-tool hook").

Only WORK counts (agy's built-in tools that do the work themselves; no MCP server's, the Bridge's included), and only the
first conversation's (a subagent agy starts runs in one of its own). Anything this cannot read passes: a broken hook
never stops the butler. Standard library only, run as a script (``python -I``): nothing of the package is imported.
"""
from __future__ import annotations

import fcntl
import json
import os
import sys

HOOK_NAME = "covey-tool-budget"
STATE_FILE = "covey-tool-budget.json"
PASS = {"decision": "ask"}
# agy's built-in tools that do the work (ClaudePartner's list, 08aa8db, and invoke_subagent: a subagent the butler waits on
# keeps it as busy as doing the work itself).
WORK = frozenset({
    "run_command", "view_file", "read_file", "view_file_outline", "view_code_item", "write_file", "write_to_file",
    "create_file", "edit_file", "replace_file_content", "multi_replace_file_content", "sed_file", "search_directory",
    "grep_search", "find_file", "find_by_name", "list_directory", "list_dir", "search_web", "read_url_content",
    "read_browser_page", "generate_image", "run_workflow", "invoke_subagent"})


def decide(state_path, call) -> dict:
    """The answer for the tool ``call`` (agy's stdin) with the budget in ``state_path``; PASS for what it cannot read."""
    with open(state_path, encoding="utf-8") as handle:
        state = json.load(handle)
    calls, text, count = int(state["calls"]), str(state["text"]), str(state["count"])
    tool = str((call.get("toolCall") or {}).get("name") or "")
    if calls <= 0 or tool not in WORK:
        return PASS
    conversation = str(call.get("conversationId") or "")
    descriptor = os.open(count, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "r+", encoding="utf-8") as handle:
        # Calls agy runs side by side count one by one: under the count itself, or the file home.py names in
        # COVEY_LOCK_ROOT (``lock``, core/file_lock.py runtime_path) where the count's disk has no flock.
        lock = str(state.get("lock") or "")
        held = os.open(lock, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC) if lock else handle.fileno()
        try:
            fcntl.flock(held, fcntl.LOCK_EX)
            try:
                seen = json.loads(handle.read() or "{}")
            except ValueError:
                seen = {}
            first = str(seen.get("conversation") or "")
            if first and conversation and conversation != first:
                return PASS  # A subagent's own call.
            done = int(seen.get("calls") or 0) + 1
            handle.seek(0)
            handle.truncate()
            handle.write(json.dumps({"conversation": first or conversation, "calls": done}))
            handle.flush()  # Written before the lock is let go.
        finally:
            if lock:
                os.close(held)
    if done <= calls:
        return PASS
    return {"decision": "deny", "reason": text.replace("{tool}", tool)}


def main(argv) -> int:
    try:
        answer = decide(argv[1], json.load(sys.stdin))
    except Exception:  # noqa: BLE001 - a broken hook passes every call
        answer = PASS
    sys.stdout.write(json.dumps(answer, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
