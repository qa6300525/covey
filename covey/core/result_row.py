"""A Claude Code result row read alone: what failed and what it said (``result_failure``, ``claude_words``).

The row a Claude Code turn ends with (backends/claude/completion.py reads it so) is also the JSON envelope a one-shot of
the CLI prints (``--output-format json``), the shape every background question's answer comes in (app/butler/track_judge.py
``answer_text``; a native Harness's answer is put in one). Here, not in the backend, so the app reads such an envelope
without importing a backend.
"""
from __future__ import annotations

from covey.core.failure_rules import Rules, rule
from covey.core.limit_reset import account_fault, fault_in, quota_spent

# A result row's ``api_error_status`` that says the failure alone: a refused login, a used-up upstream quota (no retry
# helps until it resets), an upstream's block of the account after repeated refusals.
STATUSES = Rules((rule("authentication_error", typed=(401, 403)), rule("quota_exhausted", typed=(402,)),
                  rule("model_blocked", typed=(451,))))


def claude_words(row) -> str:
    """What Claude Code's result row said of a failure (RunResult.backend_said): the API's status and its error words,
    or the result's text when the row is an error; "" for a row that is not one."""
    if not isinstance(row, dict) or row.get("type") != "result":
        return ""
    status = row.get("api_error_status")
    errors = row.get("errors")
    words = " ".join(str(e) for e in errors) if isinstance(errors, list) and errors else ""
    if not words and row.get("is_error") is True and isinstance(row.get("result"), str):
        words = row["result"]
    if not words and not (type(status) is int):
        return ""
    return (f"HTTP {status} " if type(status) is int else "") + words


def result_failure(row):
    """Return a public category, keeping raw model/API errors in private diagnostics."""
    if not isinstance(row, dict) or row.get("type") != "result":
        return "failed", "output_missing"
    reason = row.get("terminal_reason")
    if reason in ("aborted_streaming", "aborted_tools"):
        return "cancelled", "cancelled"
    subtype = row.get("subtype")
    if subtype == "error_max_turns" or reason == "max_turns":
        return "failed", "max_turns"
    if subtype == "error_max_budget_usd":
        return "failed", "budget_exceeded"
    code = STATUSES.first("", row.get("api_error_status"))
    if code:
        return "failed", code
    words = str(row.get("errors") or "") + str(row.get("result") or "")
    if row.get("api_error_status") == 429 or (row.get("is_error") is True and "rate_limit_error" in words):
        # A gateway's accounts all spent says so on its 429: no retry helps before one is back (T831).
        return "failed", "quota_exhausted" if quota_spent(words) else "rate_limited"
    if row.get("is_error") is True and fault_in(row.get("api_error_status"), words):
        # A 5xx whose words are the account's (a gateway's lost sign-in, a spent quota) is not a passing fault (T784).
        return "failed", account_fault(words) or "server_fault"
    if subtype != "success" or row.get("is_error") is not False or row.get("errors"):
        return "failed", "root_failed"
    if reason not in (None, "completed") or row.get("stop_reason") not in (None, "end_turn", "stop_sequence"):
        return "failed", "root_incomplete"
    if not isinstance(row.get("result"), str) or not row["result"].strip():
        return "failed", "output_missing"
    return "completed", ""
