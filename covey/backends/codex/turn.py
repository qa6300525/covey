"""One Codex turn read to its end (read_turn): items and server requests as they come, the root's final reply
(end_turn, completed_turn_reply), a paused native question (paused_question_end), the failure codes, and the
controls and process closed afterwards (close_turn)."""

from __future__ import annotations

import queue
import re
import subprocess
import time

from covey.backends.codex.rpc import RpcError, failed, request_identifier
from covey.core.harness import JobCancelled
from covey.core import env as cenv, gateways, model_health
from covey.core.failure import said_of
from covey.core.limit_reset import FAULT_STATUSES, account_fault
from covey.core.protocol import retry_note, retry_reason
from covey.core.result import MAX_REPLY_BYTES, is_identifier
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
# misalignmentPolicyViolation, or OpenAI's fixed sentence ("Invalid prompt: your prompt was flagged as potentially
# violating our usage policy.", said as "other" on codex-cli 0.167; its rollout's codex_error_info invalid_prompt).
POLICY = frozenset({"cyberpolicy", "biopolicy", "misalignmentpolicyviolation", "invalidprompt"})
REFUSED = re.compile(r"\binvalid prompt\b|flagged as potentially violating", re.I)
MISSING_MODEL = frozenset({"modelnotfound"})  # The model is not this account's (or no longer anyone's).
# Codex's own retries of a dropped stream ran out: codex-cli 0.177.3 ends the turn with codexErrorInfo "other" (the
# responseStreamDisconnected variant is only on the willRetry errors before it) and these words before what broke
# ("… : upstream stream ended early", "… : stream closed before response.completed", "… : Transport error: network
# error: …"). The same passing fault the variant would have said, unless the words say the answer was cut short or blocked
# for its content: those come back the same on a retry.
DISCONNECTED = re.compile(r"^stream disconnected before completion\b", re.I)
KEPT = re.compile(r"incomplete response|prohibited.?content|content.?filter", re.I)
LOGGED_CHARS = 400  # Of the error's own words, for the run's log (``backend_failure``) only.
REGION_RE = re.compile(
    r"location is not supported|region.{0,24}not supported|country.{0,24}not supported|unsupported_country_region",
    re.I,
)
RATE_RE = re.compile(r"\b429\b|rate.?limit|too many requests|resource.?exhausted", re.I)
FAULT_MSG_RE = re.compile(
    r"\b50[0234]\b|\b529\b|service unavailable|temporarily unavailable|overloaded|bad gateway|gateway time-?out|"
    r"internal server error|high demand|upstream.{0,30}(?:unavailable|error|timeout)|connection reset|broken pipe|"
    r"unexpected eof|error sending request|reading openai'?s stream failed|closed the stream|"
    r"\bstream closed\b",
    re.I,
)
MAGPIE_STREAM_CUT_RE = re.compile(
    r"reading openai'?s stream failed|closed the stream|\bstream closed\b|stream disconnected|"
    r"websocket.{0,30}(?:closed|disconnected|error|reset)|\b502\b|bad gateway",
    re.I,
)
READ_ONLY_CODEX_ITEMS = frozenset({"agentMessage", "reasoning", "webSearch"})
STREAM_CUT_MAX_RETRIES = 1
STREAM_CUT_RETRY_DELAY = 2.0
STREAM_CUT_RESUMED = "（刚才模型流式连接中途中断，尚未产生写入或命令副作用；请在当前会话接着完成上一条要求并给出完整答复。）"
AUTH_MSG_RE = re.compile(r"\b401\b|unauthorized|invalid api key|authentication[_ ]?(?:error|failed)", re.I)
# Deterministic thread/resume rejection (active writer lock conflict, cross-provider thread mismatch, missing rollout):
# retrying the exact same thread/resume will always fail; the caller must clear/rebuild the session instead.
RESUME_CONFLICT_RE = re.compile(
    r"thread-?store conflict|already has an active writer|"
    r"model.?provider.{0,40}(?:mismatch|does not match|different|conflict)|"
    r"provider.{0,30}(?:mismatch|conflict)|different provider|"
    r"thread not found|no rollout found|session not found|conversation not found",
    re.I,
)
# Explicit transient transport drops eligible for retry only when zero side effects and zero 4xx/KEPT/policy/quota.
TRANSIENT_TRANSPORT_RE = re.compile(
    r"app server (?:connection closed|write failed)|response timed out|"
    r"connection (?:reset|refused|closed|aborted|timed out)|broken pipe|unexpected eof|"
    r"stream (?:closed|disconnected)|eof while|transport error:\s*network error",
    re.I,
)
NON_RETRYABLE_TRANSPORT_RE = re.compile(
    r"\b40[0-9]\b|\b422\b|bad request|invalid request|invalid_argument|malformed|unsupported",
    re.I,
)

# Fast-fail bounds for Codex internal willRetry loops so dead/rate-limited routes cannot hang a turn for 10+ minutes.
PRE_PROGRESS_MAX_RETRIES = 2
PRE_PROGRESS_RETRY_SECONDS = 45.0
MID_TURN_RETRY_SECONDS = 120.0
FAST_FAIL_IMMEDIATE = frozenset({"quota_exhausted", "authentication_error", "region_blocked", "policy_refusal", "model_unavailable"})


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
    return {"context_tokens": tokens, **({"context_window": window} if type(window) is int and window > 0 else {})}


def is_magpie_stream_cut(error) -> bool:
    """Whether a Codex/Magpie turn error represents a mid-stream WebSocket/gateway disconnect."""
    if not isinstance(error, dict):
        return False
    message = str(error.get("message") or "")
    return bool(MAGPIE_STREAM_CUT_RE.search(message))


def can_continue_stream_cut(rpc, status: str, code: str) -> bool:
    """Whether a mid-stream Codex/Magpie cut is eligible for 1x zero-side-effect continuation (AGENTS rule 6)."""
    if status != "failed" or code != "server_fault":
        return False
    if getattr(rpc, "side_effect_seen", True):
        return False
    with rpc.input_lock:
        if rpc.input_ids or rpc.user_requests or rpc.control_error or rpc.pause_for_question:
            return False
    proc = getattr(rpc, "process", None)
    if proc is not None and callable(getattr(proc, "poll", None)) and proc.poll() is not None:
        return False
    return is_magpie_stream_cut(getattr(rpc, "turn_error", None))


def is_resume_conflict(text) -> bool:
    """Whether a Codex open/resume error text indicates a deterministic non-resumable thread conflict."""
    return bool(RESUME_CONFLICT_RE.search(str(text or "")))


def classify_transport_failure(
    lines,
    *,
    stage: str = "open",
    turn_sent: bool = False,
    side_effect_seen: bool = False,
    rpc_message: str = "",
) -> str:
    """Classify a Codex RPC/transport error safely without retrying deterministic conflicts, 4xx, KEPT, quota,
    policy refusals or any turn that already had side effects (AGENTS rule 6)."""
    parts = [part.strip() for part in (rpc_message, *(lines or ())) if isinstance(part, str) and part.strip()]
    combined = "\n".join(parts)
    if not combined:
        return "transport_error"
    if is_resume_conflict(combined):
        return "transport_error"
    if REGION_RE.search(combined):
        return "region_blocked"
    if REFUSED.search(combined):
        return "policy_refusal"
    if SPENT.search(combined):
        return "quota_exhausted"
    if AUTH_MSG_RE.search(combined):
        return "authentication_error"
    if RATE_RE.search(combined):
        return "rate_limited"
    if KEPT.search(combined):
        return "root_failed"
    if NON_RETRYABLE_TRANSPORT_RE.search(combined):
        return "transport_error"
    if side_effect_seen:
        return "transport_error"
    if (not turn_sent or stage == "turn") and (TRANSIENT_TRANSPORT_RE.search(combined) or FAULT_MSG_RE.search(combined)):
        return account_fault(combined) or "server_fault"
    return "transport_error"


def codex_failure_code(error, *, last_retry_code=""):
    """Classify known failures without publishing backend text or request data. A limit (``rate_limited``) and a
    passing server fault (``server_fault``: overloaded, a 500/502/503/504/529, a connection that failed or dropped with
    no status) are what app/auto_retry.py retries; a refused login, a spent quota, a region block, a missing model,
    a bad request, a policy block and every other variant never are. A connection that failed with another status stays
    ``transport_error``, as before."""
    if not isinstance(error, dict):
        return last_retry_code if last_retry_code in model_health.FAILOVER_CODES else "root_failed"
    if error.get("message") == "workspace routing discovery timed out":
        return "workspace_routing_timeout"
    info = error.get("codexErrorInfo")
    variant = next(iter(info), "") if isinstance(info, dict) else info
    name = variant.replace("_", "").lower() if isinstance(variant, str) else ""
    details = info.get(variant) if isinstance(info, dict) else None
    status = details.get("httpStatusCode") if isinstance(details, dict) else None
    status = status if type(status) is int else None
    message = str(error.get("message") or "")
    if REGION_RE.search(message):
        return "region_blocked"
    if status == 403 and gateways.quota_text(message):
        # A gateway's spent daily quota.
        return "quota_exhausted"
    if name == "unauthorized" or status in {401, 403}:
        return "authentication_error"
    if name in POLICY or REFUSED.search(message):
        return "policy_refusal"
    if name in MISSING_MODEL:
        return "model_unavailable"
    if name in LIMITED or status == 429:
        return "quota_exhausted" if SPENT.search(message) else "rate_limited"
    if name in FAULTED or (name in CONNECTION and (status in (None, 0) or status in FAULT_STATUSES)):
        if KEPT.search(message):
            return "root_failed"
        # A gateway's lost sign-in or spent quota said with a 5xx is the account's, not a passing fault (T784).
        return account_fault(message) or "server_fault"
    if name in CONNECTION:
        return "transport_error"
    if SPENT.search(message):
        return "quota_exhausted"
    if AUTH_MSG_RE.search(message):
        return "authentication_error"
    if RATE_RE.search(message):
        return "rate_limited"
    if KEPT.search(message):
        return "root_failed"
    # Message-based transient fault classification applies only when codexErrorInfo is absent/"other", HTTP status is
    # absent or 5xx (never 4xx), and the words are not an incomplete/content-filtered response (KEPT).
    if (name in ("", "other") and (status is None or status in FAULT_STATUSES)
            and (DISCONNECTED.search(message) or FAULT_MSG_RE.search(message))):
        return account_fault(message) or "server_fault"
    if name in ("", "other") and (status is None or status in FAULT_STATUSES) and last_retry_code in model_health.FAILOVER_CODES:
        return last_retry_code
    return "root_failed"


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
    """``error`` for the run's log alone (app/runs.py log_backend_failure): its kind and its words, secrets hidden."""
    if not isinstance(error, dict):
        return []
    kind = error_kind(error)
    return [safe_text(f"{kind + ': ' if kind else ''}{error.get('message') or ''}", LOGGED_CHARS)]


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
    return text, tuple(mid for mid, _ in selected)


def answer_server_request(rpc, row, p, method, generation_clock, event):
    """A request from the app server: the root turn's request_user_input becomes a question;
    any other request is refused, and so is every one of a turn that may ask nothing (``rpc.no_questions``: a 协作
    ask's, backends/codex/consult.py)."""
    if (method == "item/tool/requestUserInput" and p.get("threadId") == rpc.thread_id
            and p.get("turnId") == rpc.turn_id and not getattr(rpc, "no_questions", False)):
        if not request_identifier(row["id"]):
            raise failed("protocol_error")
        rpc.user_requests.add(row["id"])
        rpc._question_request_id = row["id"]
        try:
            event("question", {**p, "request_id": row["id"]}, rpc)
        finally:
            rpc._question_request_id = None
        # A synchronous refusal needs no serverRequest/resolved event.
        if row["id"] in rpc.user_requests:
            generation_clock.block("question-" + str(row["id"]), row.get("_received_at"))
    else:
        rpc.send({"id": row["id"], "error": {"code": -32601,
                 "message": "Unsupported or mismatched server request"}})


def end_turn(rpc, state, turn, ctx, started, cancel, text, *, last_retry_code=""):
    """The root turn's turn/completed: (status, code, text, native_question, paused_turn_id, finished).
    A turn that paused for a question or failed ends the loop without turn_finished (``finished``
    False). Raises when the turn cannot be trusted, was stopped or ran out of time."""
    with rpc.input_lock:
        if rpc.control_error:
            raise failed("identity_mismatch")
        if turn.get("status") == "interrupted" and rpc.pause_for_question:
            if turn.get("error") is not None or not _matches_question_pause(rpc, state, rpc.turn_id):
                raise failed("root_incomplete")
            rpc.accepting_input = False
            return "completed", "", rpc.pause_for_question, True, rpc.turn_id, False
        if turn.get("status") == "interrupted":
            raise JobCancelled("任务已停止")
        if turn.get("status") != "completed":
            rpc.turn_error = turn.get("error")  # Its words: the card's 技术详情 and the run's log (appserver.py).
            return "failed", codex_failure_code(turn.get("error"), last_retry_code=last_retry_code), text, False, "", False
        if rpc.user_requests:
            raise failed("root_incomplete")
        text, mids = completed_turn_reply(rpc, turn)
        if cancel is not None and cancel.is_set():
            raise JobCancelled("任务已停止")
        if ctx.timeout > 0 and time.monotonic() - started > ctx.timeout:
            raise subprocess.TimeoutExpired("codex app-server", ctx.timeout)
        rpc.accepting_input = False
        boundary = ("app-server", rpc.thread_id, rpc.turn_id, *rpc.input_ids)
        state.preserve(rpc.thread_id, boundary, mids, text)
        rpc.turn_id = ""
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
    if method == "item/started" and item.get("type") == "reasoning":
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
        adapter.agents(item, row.get("_received_at"), method=method)
    elif item.get("type") == "agentMessage" and method == "item/completed":
        body, phase = item.get("text"), item.get("phase")
        if phase in {None, "final_answer"} and isinstance(body, str) and body:
            event("answer_snapshot", {"text": body}, rpc)
        elif phase == "commentary" and isinstance(body, str) and body:
            event("progress_note", {"id": "note-" + str(item.get("id")),
                  "text": body, "received_at": row.get("_received_at")}, rpc)


def close_turn(rpc, control, event, status, code):
    """End the turn's controls and trace, close the app server; (status, code, cleanup, protection)."""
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
        if status == "completed" and rpc.process.poll() != 0:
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


def _record_codex_health(ctx, status, code, *, retries=0, cooldown=None):
    state_dir = getattr(ctx, "state_dir", None)
    model = str(getattr(ctx, "model", "") or "")
    if not state_dir or not model:
        return
    try:
        model_health.observe(state_dir, "codex", model, status=status, error=code, retries=retries, cooldown=cooldown)
    except OSError:
        pass


def _interrupt_stuck_retry(rpc):
    if rpc.thread_id and rpc.turn_id:
        try:
            rpc.request("turn/interrupt", {"threadId": rpc.thread_id, "turnId": rpc.turn_id}, timeout=3)
        except Exception:
            pass


CODEX_STALL_SWITCH = "COVEY_CODEX_STALL_MINUTES"
CODEX_STREAM_TEXT_SWITCH = "COVEY_CODEX_STREAM_TEXT"


def _codex_stall_seconds() -> float:
    raw = str(cenv.get(CODEX_STALL_SWITCH, "") or "").strip()
    try:
        mins = int(raw) if raw else 0
    except ValueError:
        mins = 0
    return float(mins * 60) if 0 < mins <= 1440 else 0.0


def _codex_stream_text_enabled() -> bool:
    return str(cenv.get(CODEX_STREAM_TEXT_SWITCH, "") or "").strip() == "1"


def read_turn(rpc, request, ctx, state, adapter, generation_clock, first_token_start, event, started, turn_usage, text):
    """Read the app server's events until the root turn completes: end_turn's result. Raises
    when stopped, out of time or the transport closes."""
    retries = 0
    retry_started_at = None
    last_retry_code = ""
    has_progress = False
    first_token = FirstToken(lambda kind, data: event(kind, data, rpc), "codex_item")
    output_seen = False
    measured = MeasuredOutput()
    stall_sec = _codex_stall_seconds()
    stream_text = _codex_stream_text_enabled()
    last_event_at = time.monotonic()
    active_tools: set[str] = set()
    side_effect_seen = False
    rpc.side_effect_seen = False
    delta_buf = ""
    last_delta_flush = 0.0
    try:
        while True:
            if adapter is not None and hasattr(adapter, "expire_stale_pending_resumes"):
                adapter.expire_stale_pending_resumes()
            cancel = request.inputs.cancel_event
            check_stop(rpc, cancel, ctx, started)
            if retry_started_at is not None:
                retry_limit = MID_TURN_RETRY_SECONDS if has_progress else PRE_PROGRESS_RETRY_SECONDS
                if time.monotonic() - retry_started_at >= retry_limit:
                    fail_code = last_retry_code or "server_fault"
                    _record_codex_health(ctx, "failed", fail_code, retries=retries, cooldown=True)
                    _interrupt_stuck_retry(rpc)
                    return "failed", fail_code, text, False, "", False
            try:
                row = rpc.events.get(timeout=0.25)
            except queue.Empty:
                if stall_sec > 0 and not active_tools and (time.monotonic() - last_event_at) >= stall_sec:
                    _record_codex_health(ctx, "failed", "server_fault", retries=retries, cooldown=True)
                    _interrupt_stuck_retry(rpc)
                    return "failed", "server_fault", text, False, "", False
                continue
            last_event_at = time.monotonic()
            method, p = row.get("method", ""), row.get("params", {})
            if method == "bridge/closed":
                raise failed("transport_error")
            if method == "bridge/reasoningBeat":
                event("model_reasoning", {}, rpc)
                continue
            if not isinstance(p, dict):
                continue
            if "id" in row:
                if method == "item/tool/requestUserInput":
                    side_effect_seen = True
                    rpc.side_effect_seen = True
                answer_server_request(rpc, row, p, method, generation_clock, event)
                continue
            if method == "serverRequest/resolved":
                on_request_resolved(rpc, p, row, generation_clock, event)
                continue
            if p.get("threadId") != rpc.thread_id:
                if p.get("threadId"):
                    adapter.child(method, p, row.get("_received_at"))
                continue
            if method == "error" and p.get("willRetry") is True and p.get("turnId") in {None, rpc.turn_id}:
                retries += 1
                message = str((p.get("error") or {}).get("message") or "")
                # The status is in codexErrorInfo; the message may not say it.
                code = codex_failure_code(p.get("error"))
                if code != "quota_exhausted" and "429" in message:
                    code = "rate_limited"
                if code == "root_failed":
                    code = "server_fault"
                last_retry_code = code
                if retry_started_at is None:
                    retry_started_at = time.monotonic()
                event("progress_note", retry_note(retries, retry_reason(code, message)), rpc)
                _record_codex_health(ctx, "degraded", code, retries=retries)
                if code in FAST_FAIL_IMMEDIATE or (not has_progress and retries > PRE_PROGRESS_MAX_RETRIES):
                    _record_codex_health(ctx, "failed", code, retries=retries, cooldown=True)
                    _interrupt_stuck_retry(rpc)
                    return "failed", code, text, False, "", False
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
                return end_turn(rpc, state, turn, ctx, started, cancel, text, last_retry_code=last_retry_code)
            # Root message bodies and tool progress both require the current turn.
            if p.get("turnId") != rpc.turn_id:
                continue
            if method == "item/agentMessage/delta":
                if stream_text:
                    chunk = p.get("delta") if isinstance(p.get("delta"), str) else ""
                    if chunk:
                        delta_buf = (delta_buf + chunk)[-2 * 1024 * 1024:]
                        now_m = time.monotonic()
                        if now_m - last_delta_flush >= 0.2:
                            last_delta_flush = now_m
                            event("answer_snapshot", {"text": delta_buf}, rpc)
                continue
            if method == "turn/plan/updated":
                has_progress = True
                retry_started_at = None
                retries = 0
                last_retry_code = ""
                event("progress_note", {"id": "plan-" + rpc.turn_id,
                      "text": "Codex 正在更新任务计划", "title": "任务计划"}, rpc)
            if method in {"item/started", "item/completed"}:
                has_progress = True
                retry_started_at = None
                retries = 0
                last_retry_code = ""
                item_obj = p.get("item") if isinstance(p.get("item"), dict) else {}
                item_type = str(item_obj.get("type") or "")
                item_id = str(item_obj.get("id") or "")
                if item_type and item_type not in READ_ONLY_CODEX_ITEMS:
                    side_effect_seen = True
                    rpc.side_effect_seen = True
                if item_id and item_type not in ("", "agentMessage", "reasoning"):
                    if method == "item/started":
                        active_tools.add(item_id)
                    else:
                        active_tools.discard(item_id)
                if method == "item/started" and item_type == "agentMessage":
                    delta_buf = ""
                on_item(method, p, row, adapter, generation_clock, event, rpc)
            if tool_call_started(method, p):
                first_token.skip()  # No TTFT for this turn (执行指标口径: 测不到时不写).
            # After on_item: the status line hears of a reasoning start before the TTFT it gives.
            if method == "bridge/modelToken" or output_item_started(method, p):
                has_progress = True
                retry_started_at = None
                retries = 0
                last_retry_code = ""
                first_token.output(first_token_start, row.get("_received_at"),
                                   "codex_delta" if method == "bridge/modelToken" else "codex_item")
            if method == "bridge/modelToken" and not output_seen:
                # Text streams: the status line moves on from 模型思考中 (the TTFT may be the reasoning's start).
                output_seen = True
                event("model_output", {}, rpc)
    finally:
        rpc.side_effect_seen = side_effect_seen
        if adapter is not None and hasattr(adapter, "clear_pending_resumes"):
            adapter.clear_pending_resumes("turn_ended")
