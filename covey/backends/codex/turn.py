"""One Codex turn read to its end (read_turn): items and server requests as they come, the root's final reply
(end_turn, completed_turn_reply), a paused native question (paused_question_end), the failure codes, and the
controls and process closed afterwards (close_turn)."""

from __future__ import annotations

import queue
import re
import subprocess
import time

from covey.backends.codex.rpc import MODEL_STEP_ITEMS, RpcError, failed, request_identifier
from covey.core.harness import JobCancelled
from covey.core import gateways, quota_hold
from covey.core.limit_reset import FAULT_STATUSES, account_fault
from covey.core.protocol import retry_note, retry_reason
from covey.core.result import MAX_REPLY_BYTES, is_identifier
from covey.core.failure import said_of
from covey.core.failure_rules import Rules, rule
from covey.core.text import safe_text
from covey.core.ttft import FirstToken

# codexErrorInfo's variants (codex-cli 0.171.0's app-server schema), as ``codex_failure_code`` names them: lower case,
# no "_". A limit: the plan's usage window or a rate limit.
LIMITED = frozenset({"usagelimitexceeded", "ratelimitexceeded"})
# A passing server fault Codex says by name: overloaded, a 5xx it was told of, or the flex tier out of capacity for now.
FAULTED = frozenset({"serveroverloaded", "internalservererror", "flexunavailable"})
# The model's connection failed or dropped, or Codex's own retries of one ran out; a status, when it has one, says more.
CONNECTION = frozenset({"httpconnectionfailed", "responsestreamconnectionfailed", "responsestreamdisconnected",
                        "responsetoomanyfailedattempts"})
# A limit's words that say no retry helps until someone pays or upgrades: Codex's QuotaExceeded ("Quota exceeded. Check
# your plan and billing details.") and UsageNotIncluded ("… upgrade to Plus …") come as usageLimitExceeded too.
SPENT = re.compile(r"quota exceeded|billing details|insufficient_quota|upgrade to plus", re.I)
# A request the model service's safety review refused: codexErrorInfo cyberPolicy, bioPolicy or
# misalignmentPolicyViolation, or OpenAI's fixed sentence ("Invalid
# prompt: your prompt was flagged as potentially violating our usage policy.", said as "other" on codex-cli 0.167; its
# rollout's codex_error_info invalid_prompt). The same words are refused again: never retried (T872, 2026-11-27: four
# turns of one account, each card saying only 主任务中途出错).
POLICY = frozenset({"cyberpolicy", "biopolicy", "misalignmentpolicyviolation", "invalidprompt"})
REFUSED = re.compile(r"\binvalid prompt\b|flagged as potentially violating", re.I)
MISSING_MODEL = frozenset({"modelnotfound"})  # The model is not this account's (or no longer anyone's).
# What an error's variant (its name as ``codex_failure_code`` has it), its HTTP status or its words say, the first row that
# matches: a refused login, a policy block, a missing model, a limit, a passing fault, a connection that failed or dropped.
CODES = Rules((
    rule("authentication_error", typed=("unauthorized", 401, 403)),
    rule("policy_refusal", REFUSED, typed=POLICY),
    rule("model_unavailable", typed=MISSING_MODEL),
    rule("rate_limited", typed=(*LIMITED, 429)),
    rule("server_fault", typed=FAULTED),
    rule("transport_error", typed=CONNECTION),
))
LOGGED_CHARS = 400  # Of the error's own words, for the run's log (``backend_failure``) only.


def context_of(usage):
    """The context the next turn resumes with, as the task card's 上下文 tile takes it (core/trace.py
    CONTEXT_FIELDS): the latest request's tokens (``last.totalTokens``: its input with the cached part, and its
    output) and the model's window when Codex knows it. {} when it gave neither. Codex cards read 上下文 — in
    older releases though the counts were there (87,300 of 258,400)."""
    if not isinstance(usage, dict):
        return {}
    last, window = usage.get("last") or {}, usage.get("modelContextWindow")
    tokens = last.get("totalTokens") if isinstance(last, dict) else None
    if type(tokens) is not int or tokens <= 0:
        return {}
    return {"context_tokens": tokens, **({"context_window": window} if type(window) is int and window >= tokens else {})}


def codex_failure_code(error):
    """Classify known failures without publishing backend text or request data. A limit (``rate_limited``) and a
    passing server fault (``server_fault``: overloaded, a 500/502/503/504/529, a connection that failed or dropped with
    no status) are what app/turns/auto_retry.py retries; a refused login, a spent quota, a missing model, a bad request, a
    policy block and every other variant never are. A connection that failed with another status stays
    ``transport_error``, as before."""
    if not isinstance(error, dict):
        return "root_failed"
    if error.get("message") == "workspace routing discovery timed out":
        return "workspace_routing_timeout"
    info = error.get("codexErrorInfo")
    variant = next(iter(info), "") if isinstance(info, dict) else info
    name = variant.replace("_", "").lower() if isinstance(variant, str) else ""
    details = info.get(variant) if isinstance(info, dict) else None
    status = details.get("httpStatusCode") if isinstance(details, dict) else None
    status = status if type(status) is int else None
    message = str(error.get("message") or "")
    if status == 403 and gateways.quota_text(message):
        # A gateway's spent daily quota.
        return "quota_exhausted"
    code = CODES.first(message, name, status)
    if code == "rate_limited":
        return "quota_exhausted" if SPENT.search(message) else code
    if code == "transport_error" and (status is None or status in FAULT_STATUSES):
        code = "server_fault"  # A connection that failed or dropped with no status, or with a fault's.
    if code == "server_fault":
        # A gateway's lost sign-in or spent quota said with a 5xx is the account's, not a passing fault (T784).
        return account_fault(message) or code
    return code or "root_failed"


def error_kind(error) -> str:
    """The name of ``error``'s codexErrorInfo variant ("badRequest", "other"), letters only; "" when it has none."""
    info = error.get("codexErrorInfo") if isinstance(error, dict) else None
    variant = next(iter(info), "") if isinstance(info, dict) else info
    return re.sub(r"[^A-Za-z_]", "", variant)[:40] if isinstance(variant, str) else ""


def said_words(error) -> str:
    """What Codex said of a failed turn (RunResult.backend_said, core/failure.py said_of): its kind of error and its
    message, as it said them, secrets and the like hidden."""
    if not isinstance(error, dict):
        return ""
    kind = error_kind(error)
    return said_of(f"{kind + ': ' if kind else ''}{error.get('message') or ''}")


def logged_words(error) -> list:
    """``error`` for the run's log alone (app/turns/runs.py log_backend_failure): its kind and its words, secrets hidden."""
    if not isinstance(error, dict):
        return []
    kind = error_kind(error)
    return [safe_text(f"{kind + ': ' if kind else ''}{error.get('message') or ''}", LOGGED_CHARS)]


def note_spent(ctx, error):
    """Hold the gateway quota a failed turn found spent (core/quota_hold.py): Codex's message carries the gateway's
    words, also on a route that shares its quota without going through its relay."""
    state_dir = getattr(ctx, "state_dir", None)
    if state_dir is None or not isinstance(error, dict):
        return
    try:
        quota_hold.note_failure(state_dir, "codex", getattr(ctx, "model", ""), error.get("message"),
                                (getattr(ctx, "options", None) or {}).get("model_provider", ""))
    except (OSError, ValueError):
        pass  # The hold only saves the next turns' time; it never decides this one.


def _matches_question_pause(rpc, state, turn_id):
    pause = getattr(rpc, "_paused_question", None)
    return (isinstance(pause, dict) and pause.get("run_id") == state.run_id
            and pause.get("generation") == state.generation
            and pause.get("session_id") == rpc.thread_id and pause.get("turn_id") == turn_id
            and bool(pause.get("request_ids"))
            and all(request_identifier(rid) for rid in pause["request_ids"]))


def completed_turn_reply(rpc, turn):
    """Only exact, full current-turn items are authoritative; never use latest."""
    if turn.get("itemsView") not in {"full", "summary", "notLoaded"}:
        raise failed("protocol_error")
    if turn.get("itemsView") != "full":
        snapshot = rpc.request("thread/read", {"threadId": rpc.thread_id, "includeTurns": True}, timeout=30)
        thread = snapshot.get("thread") if isinstance(snapshot, dict) else None
        if not isinstance(thread, dict) or thread.get("id") != rpc.thread_id:
            raise failed("identity_mismatch")
        turns = thread.get("turns")
        if not isinstance(turns, list):
            raise failed("root_incomplete")
        matches = [t for t in turns if isinstance(t, dict) and t.get("id") == rpc.turn_id]
        if len(matches) != 1:
            raise failed("identity_mismatch")
        turn = matches[0]
    if (turn.get("id") != rpc.turn_id or turn.get("status") != "completed"
            or turn.get("error") is not None or turn.get("itemsView") != "full"
            or not isinstance(turn.get("items"), list)):
        raise failed("root_incomplete")
    finals, unphased, seen = [], [], set()
    for item in turn["items"]:
        if not isinstance(item, dict):
            raise failed("protocol_error")
        if item.get("type") != "agentMessage":
            continue  # Never access reasoning/tool-output fields.
        mid, text, phase = item.get("id"), item.get("text"), item.get("phase")
        if (not is_identifier(mid) or mid in seen or not isinstance(text, str)
                or phase not in {None, "commentary", "final_answer"}):
            raise failed("protocol_error")
        seen.add(mid)
        if phase == "final_answer":
            finals.append((mid, text))
        elif phase is None:
            unphased.append((mid, text))
    selected = finals or unphased
    text = "\n\n".join(t for _, t in selected).strip()
    if not text or len(text.encode("utf-8")) > MAX_REPLY_BYTES:
        raise failed("output_missing")
    return text, tuple(mid for mid, _ in selected), turn["items"]


def answer_server_request(rpc, row, p, method, generation_clock, event):
    """A request from the app server: the root turn's request_user_input becomes a question;
    any other request is refused, and so is every one of a turn that may ask nothing (``rpc.no_questions``: a 协作
    ask's, backends/codex/consult.py)."""
    if (method == "item/tool/requestUserInput" and p.get("threadId") == rpc.thread_id
            and p.get("turnId") == rpc.turn_id and not getattr(rpc, "no_questions", False)):
        if not request_identifier(row["id"]):
            raise failed("protocol_error")
        generation_clock.block("question-" + str(row["id"]), row.get("_received_at"))
        rpc.user_requests.add(row["id"])
        rpc._question_request_id = row["id"]
        try:
            event("question", {**p, "request_id": row["id"]}, rpc)
        finally:
            rpc._question_request_id = None
    else:
        rpc.send({"id": row["id"], "error": {"code": -32601,
                 "message": "Unsupported or mismatched server request"}})


def end_turn(rpc, state, turn, ctx, started, cancel, text, event=None):
    """The root turn's turn/completed: (status, code, text, native_question, paused_turn_id, finished).
    A turn that paused for a question or failed ends the loop without turn_finished (``finished``
    False). Raises when the turn cannot be trusted, was stopped or ran out of time."""
    confirmed = []
    status = turn.get("status")
    turn_error = turn.get("error")
    with rpc.input_lock:
        if rpc.control_error:
            raise failed("identity_mismatch")
        if status == "interrupted" and rpc.pause_for_question:
            if turn_error is not None or not _matches_question_pause(rpc, state, rpc.turn_id):
                raise failed("root_incomplete")
            rpc.accepting_input = False
            return "completed", "", rpc.pause_for_question, True, rpc.turn_id, False
        if status == "interrupted":
            raise JobCancelled("任务已停止")
        if status != "completed":
            rpc.turn_error = turn_error  # Its words: the card's kind of error and the run's log (appserver.py).
            code = codex_failure_code(turn_error)
            if code == "quota_exhausted":
                note_spent(ctx, turn_error)
            return "failed", code, text, False, "", False
        if rpc.user_requests:
            raise failed("root_incomplete")
        text, mids, items = completed_turn_reply(rpc, turn)
        if cancel is not None and cancel.is_set():
            raise JobCancelled("任务已停止")
        if ctx.timeout > 0 and time.monotonic() - started > ctx.timeout:
            raise subprocess.TimeoutExpired("codex app-server", ctx.timeout)
        rpc.accepting_input = False
        confirmed = rpc.confirm_steers_from_items(items)
        boundary = ("app-server", rpc.thread_id, rpc.turn_id, *rpc.input_ids)
        state.preserve(rpc.thread_id, boundary, mids, text)
        rpc.turn_id = ""
    if event is not None:
        for mid in confirmed:
            event("steer_read", {"event_id": mid}, rpc)
    return "completed", "", text, False, "", True


def output_item_started(method, p):
    """The root turn's model began an output item: reasoning (also when it streams no text) or an
    answer. Its start is Codex's first sign of model output; tool items start only once the model
    has written the call. Only the type is read."""
    item = p.get("item")
    return method == "item/started" and isinstance(item, dict) and item.get("type") in {"reasoning", "agentMessage"}


def tool_call_started(method, p):
    """The root turn's model wrote a tool call. Before any reasoning or answer item it was the turn's
    first output, whose first token is not known: the item starts once the call is written. A later
    item would count the tool's run (S31 K4: 17.00 s for a command written about 5 s in)."""
    item = p.get("item")
    return method == "item/started" and isinstance(item, dict) and item.get("type") in {
        "commandExecution", "fileChange", "webSearch", "mcpToolCall", "dynamicToolCall", "collabAgentToolCall"}


def on_item(method, p, row, adapter, generation_clock, event, rpc):
    """An item of the root turn starts or completes: tool clocks, the trace, sub-agents, and the
    answer or commentary of an agent message."""
    item = p.get("item")
    if not isinstance(item, dict):
        return
    item_type = item.get("type")
    if item_type == "userMessage":
        rpc.note_steer_item(item.get("clientId"))
        return
    if method == "item/started" and item_type in MODEL_STEP_ITEMS:
        for mid in rpc.take_read_steers():
            event("steer_read", {"event_id": mid}, rpc)
    if method == "item/started" and item_type == "reasoning":
        # Reasoning that streams no text gives no first token; its start alone says the model is at
        # work (not "等待模型开始输出" for 29 s). Only the type is read, never its fields.
        event("model_reasoning", {}, rpc)
        return
    if item.get("type") in {"commandExecution", "fileChange", "webSearch", "mcpToolCall",
            "dynamicToolCall", "collabAgentToolCall", "subAgentActivity"} and item.get("id"):
        control_clock = generation_clock.block if method == "item/started" else generation_clock.unblock
        control_clock("tool-" + item["id"], row.get("_received_at"))
    adapter.item(method, item, row.get("_received_at"))
    if item.get("type") in {"collabAgentToolCall", "subAgentActivity"}:
        adapter.agents(item, row.get("_received_at"))
    elif item.get("type") == "agentMessage" and method == "item/completed":
        body, phase = item.get("text"), item.get("phase")
        if phase in {None, "final_answer"} and isinstance(body, str) and body:
            event("answer_snapshot", {"text": body}, rpc)
        elif phase == "commentary" and isinstance(body, str) and body:
            event("progress_note", {"id": "note-" + str(item.get("id")),
                  "text": body, "received_at": row.get("_received_at")}, rpc)


def close_turn(rpc, control, event, status, code):
    """End the turn's controls and trace, close the app server; (status, code, cleanup, protection). A completed turn
    fails on the app server's exit code only when it left by itself with one: one that did not leave within the close's
    grace was stopped by us (``stopped``), and the signal it died of says nothing of the turn."""
    with rpc.input_lock:
        rpc.accepting_input = False
    try:
        control(None)
        event("trace_finished", {}, rpc)
        if status == "cancelled":
            event("cancel_questions", {}, rpc)
    except Exception:
        if status == "completed":
            status, code = "failed", "transport_error"
    try:
        cleanup = rpc.close() is True and type(rpc.process.poll()) is int
        protection = cleanup and not rpc.accepting_input
        if status == "completed" and rpc.process.poll() != 0 and not rpc.stopped:
            status, code = "failed", "process_exit"
    except Exception:
        cleanup = protection = False
        if status == "completed":
            status, code = "failed", "cleanup_unconfirmed"
    return status, code, cleanup, protection


def paused_question_end(rpc, state, ctx, started, paused_turn_id, confirmed):
    """A turn paused for a native question: (status, code) when the pause cannot be trusted, else
    None once its pause proof is recorded. ``confirmed``: identity, cleanup and protection held."""
    if ctx.timeout > 0 and time.monotonic() - started > ctx.timeout:
        return "timed_out", "timeout"
    if rpc.control_error or state.storage_failed or not _matches_question_pause(rpc, state, paused_turn_id):
        return "failed", "root_incomplete"
    if not (confirmed and rpc.cleanup_confirmed is True):
        return "failed", "cleanup_unconfirmed"
    if state.enabled and is_identifier(state.run_id):
        rpc.paused_question_proof = {"version": 1, "backend": state.backend,
            **rpc._paused_question, "request_ids": list(rpc._paused_question["request_ids"]),
            "terminal_status": "interrupted", "pause_confirmed": True,
            "input_closed": True, "cleanup_confirmed": True}
    return None


def on_request_resolved(rpc, p, row, generation_clock, event):
    # A previously accepted root request ID is authoritative even
    # when this notification does not repeat thread/turn fields.
    rid = p.get("requestId")
    if (rid in rpc.user_requests and p.get("threadId") in {None, rpc.thread_id}
            and p.get("turnId") in {None, rpc.turn_id}):
        generation_clock.unblock("question-" + str(rid), row.get("_received_at"))
        rpc.user_requests.discard(rid)
        event("question_resolved", p, rpc)


def check_stop(rpc, cancel, ctx, started):
    """Raise when the task was stopped (interrupting the turn first) or is out of time."""
    if cancel.is_set():
        try:
            rpc.request("turn/interrupt", {"threadId": rpc.thread_id, "turnId": rpc.turn_id}, timeout=5)
        except RpcError:
            pass
        raise JobCancelled("任务已停止")
    if ctx.timeout > 0 and time.monotonic() - started > ctx.timeout:
        raise subprocess.TimeoutExpired("codex app-server", ctx.timeout)


class MeasuredOutput:
    """The output tokens that go with the measured generation time, for 平均 token/s. Codex reports
    the turn's cumulative usage after each model request, and the generation clock stops while a
    tool item is open, so a request made then (polling a running command) adds tokens but no time:
    S31 K4 read 6.4 → 42.4 token/s over the same 5.3 s while the model only polled `sleep 45`. Only
    an update that came with generation time adds its tokens."""

    def __init__(self):
        self.tokens = self.output = 0
        self.seconds = 0.0

    def update(self, output, seconds):
        if seconds > self.seconds:
            self.tokens += max(0, output - self.output)
            self.seconds = seconds
        self.output = max(self.output, output)
        return {"measured_output_tokens": self.tokens, "generation_seconds": self.seconds}


def read_turn(rpc, request, ctx, state, adapter, generation_clock, first_token_start, event, started, turn_usage, text):
    """Read the app server's events until the root turn completes: end_turn's result. Raises
    when stopped, out of time or the transport closes."""
    retries = 0
    first_token = FirstToken(lambda kind, data: event(kind, data, rpc), "codex_item")
    output_seen = False
    measured = MeasuredOutput()
    while True:
        cancel = request.inputs.cancel_event
        check_stop(rpc, cancel, ctx, started)
        try:
            row = rpc.events.get(timeout=0.25)
        except queue.Empty:
            continue
        method, p = row.get("method", ""), row.get("params", {})
        if method == "bridge/closed":
            raise failed("transport_error")
        if not isinstance(p, dict):
            continue
        if "id" in row:
            answer_server_request(rpc, row, p, method, generation_clock, event)
            continue
        if method == "serverRequest/resolved":
            on_request_resolved(rpc, p, row, generation_clock, event)
            continue
        if p.get("threadId") != rpc.thread_id:
            if p.get("threadId") and method == "thread/tokenUsage/updated":
                adapter.child_tokens(p["threadId"], p.get("tokenUsage"), row.get("_received_at"))
            elif p.get("threadId"):
                adapter.child(method, p, row.get("_received_at"))
            continue
        if method == "error" and p.get("willRetry") is True and p.get("turnId") in {None, rpc.turn_id}:
            retries += 1
            message = str((p.get("error") or {}).get("message") or "")
            # The status is in codexErrorInfo; the message may not say it.
            code = codex_failure_code(p.get("error"))
            if code != "quota_exhausted" and "429" in message:
                code = "rate_limited"
            event("progress_note", retry_note(retries, retry_reason(code, message)), rpc)
            continue
        if method == "thread/tokenUsage/updated":
            counts = turn_usage.update(p.get("tokenUsage") or {}, p.get("turnId") == rpc.turn_id)
            if counts is not None:
                event("token_usage", {**counts, **measured.update(
                    counts["output_tokens"], generation_clock.sample(row.get("_received_at"))),
                    **context_of(p.get("tokenUsage"))}, rpc)
            continue
        if method == "turn/completed":
            turn = p.get("turn")
            if not isinstance(turn, dict) or turn.get("id") != rpc.turn_id:
                continue
            return end_turn(rpc, state, turn, ctx, started, cancel, text, event=event)
        # Root message bodies and tool progress both require the current turn.
        if p.get("turnId") != rpc.turn_id:
            continue
        if method == "item/agentMessage/delta":
            continue  # Deltas lack phase/completeness proof; do not retain or publish.
        if method == "turn/plan/updated":
            event("progress_note", {"id": "plan-" + rpc.turn_id,
                  "text": "Codex 正在更新任务计划", "title": "任务计划"}, rpc)
        if method in {"item/started", "item/completed"}:
            on_item(method, p, row, adapter, generation_clock, event, rpc)
        if tool_call_started(method, p):
            first_token.skip()  # No TTFT for this turn (执行指标口径: 测不到时不写).
        # After on_item: the status line hears of a reasoning start before the TTFT it gives.
        if method == "bridge/modelToken" or output_item_started(method, p):
            first_token.output(first_token_start, row.get("_received_at"),
                               "codex_delta" if method == "bridge/modelToken" else "codex_item")
        if method == "bridge/modelToken" and not output_seen:
            # Text streams: the status line moves on from 模型思考中 (the TTFT may be the reasoning's start).
            output_seen = True
            event("model_output", {}, rpc)
