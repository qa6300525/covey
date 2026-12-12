"""The Codex App Server process and its JSON-RPC over stdio (AppServer): requests and their replies, server
requests answered, supplements steered in; a failed exchange is an RpcError and is never replayed."""

from __future__ import annotations

import collections
import queue
import re
import threading
import time

from covey.core.process import GRACE
from covey.core.reply_state import ReplyError, failure_text
from covey.core.result import is_identifier
from covey.core.stdio_process import JsonRpcProcess
from covey.core.steer import SteerNotReady, SteerRefused
from covey.core.text import redact
from covey.core.ttft import codex_marker


class RpcError(ReplyError):
    """A failed exchange with the app server, or a failure the turn ends with (``code``)."""

    def __init__(self, message, code="transport_error", rpc_error=None):
        super().__init__(message, code)
        self.rpc_error = rpc_error


# JSON-RPC error payloads proving ``turn/steer`` was refused before the server injected the input.
STEER_REFUSED_RE = re.compile(
    r"no active turn|expected active turn|not steerable|cannot steer|"
    r"active.?turn.?not.?steerable|turn .*not active|turn .*already completed|"
    r"active turn uses a different output schema",
    re.I,
)
# Root turn items produced by the model after taking input; seeing a new item start after a steered userMessage proves consumption.
MODEL_STEP_ITEMS = frozenset({
    "reasoning",
    "agentMessage",
    "commandExecution",
    "fileChange",
    "webSearch",
    "mcpToolCall",
    "dynamicToolCall",
    "collabAgentToolCall",
})


def is_steer_refusal(error) -> bool:
    """Whether a ``turn/steer`` JSON-RPC error proves the server rejected the steer before injecting it."""
    if not isinstance(error, dict):
        return False
    for field in (error.get("message"), error.get("codexErrorInfo")):
        if isinstance(field, dict) and "activeTurnNotSteerable" in field:
            return True
        if isinstance(field, str) and STEER_REFUSED_RE.search(field):
            return True
    data = error.get("data")
    if isinstance(data, dict):
        if "activeTurnNotSteerable" in data or STEER_REFUSED_RE.search(str(data.get("message") or "")):
            return True
        info = data.get("codexErrorInfo")
        if isinstance(info, dict):
            return "activeTurnNotSteerable" in info
        return isinstance(info, str) and bool(STEER_REFUSED_RE.search(info))
    return isinstance(data, str) and bool(STEER_REFUSED_RE.search(data))


def failed(code):
    """The RpcError that ends the turn with ``code``, worded as Codex's failure text."""
    return RpcError(failure_text(code), code)


# The app server's own error lines on stderr (its log's ERROR level, a panic, an "error:" line): kept for a failure no
# turn error explains; anything else it writes there is dropped unread.
ERROR_LINE = re.compile(r"\bERROR\b|panicked|^\s*error\b|\bfatal\b", re.I)
ERROR_KEPT = 5
STDERR_TAIL = 20
ERROR_CHARS = 400


def error_line(line):
    """What is kept of a line of the app server's stderr: an error line (ERROR_LINE), stripped and cut; None for any
    other."""
    return line.strip()[:ERROR_CHARS] if ERROR_LINE.search(line) else None


class AppServer(JsonRpcProcess):
    """The app server's process (core/stdio_process.py JsonRpcProcess, rows without the ``jsonrpc`` member): its
    notifications and requests queued in ``events`` for the turn's reader, the answers to our requests handed to the
    request waiting on each (``pending``); ``lock`` guards both and the writes."""
    VERSION = None
    STDERR_KEPT = STDERR_TAIL

    def __init__(self, argv, cwd, env, ctx=None):
        # On a device the process is a DeviceProcess (core/device_link.py): no pid, no group of ours.
        self.open(argv, cwd=cwd, env=env, ctx=ctx)
        self.error_lines = collections.deque(maxlen=ERROR_KEPT)
        self.events = queue.Queue()
        self.pending = {}
        self.input_lock = threading.RLock()
        self.accepting_input = True
        self.reply_state = None
        self.input_ids = []
        self.steers_pending = []
        self.steers_seen = []
        self.control_error = False
        self.cleanup_confirmed = False
        self.thread_id = ""
        self.turn_id = ""
        self.closed = False
        self.user_requests = set()
        self.pause_for_question = ""
        self.paused_question_proof = None
        self._question_request_id = None
        self._paused_question = None
        if self.device:  # While the link is down, the longer patience counts if a question waits for the user.
            self.process.set_hold(lambda: bool(self.user_requests) or bool(self.pause_for_question))
        self.start()

    def _stderr(self):
        # Human stderr may contain prompts, tool output or reasoning: only its error lines are kept (ERROR_LINE) for
        # card details (T872), while a redacted tail is retained for failure diagnostics in runner.log.
        tail = getattr(self, "stderr_tail", None)
        for line in self.process.stderr:
            text = line.strip()
            if not text:
                continue
            if tail is not None:
                tail.append(redact(text)[:ERROR_CHARS])
            if ERROR_LINE.search(line):
                self.error_lines.append(text[:ERROR_CHARS])

    def received(self, row):
        if "method" in row:
            row = codex_marker(row) or row
            method = row["method"]
            if (method.endswith(("Delta", "/delta")) and method != "item/agentMessage/delta") or "reasoning" in method.lower():
                return
            row["_received_at"] = time.time()
            self.events.put(row)
        elif "id" in row:
            with self.lock:
                waiter = self.pending.get(row["id"])
            if waiter:
                waiter.put(row)

    def ended(self):
        self.closed = True
        with self.lock:
            for waiter in self.pending.values():
                waiter.put({"error": {"message": "App Server connection closed"}})
        self.events.put({"method": "bridge/closed"})

    def write_failed(self):
        return RpcError("App Server write failed")

    def send(self, row):
        with self.lock:
            if self.closed:
                raise RpcError("App Server connection closed")
            super().send(row)

    def request(self, method, params, timeout=30):
        with self.lock:
            rid = self.next_id()
            waiter = queue.Queue()
            self.pending[rid] = waiter
        try:
            self.send(self.row(id=rid, method=method, params=params))
            try:
                row = waiter.get(timeout=timeout)
            except queue.Empty as exc:
                raise RpcError(f"{method} response timed out; delivery is unknown") from exc
            if "error" in row:
                raise RpcError("Codex RPC 请求失败", rpc_error=row.get("error"))
            return row.get("result", {})
        finally:
            with self.lock:
                self.pending.pop(rid, None)

    def post(self, method, params):
        """A request whose answer nobody waits for (``_read`` drops an answer no one is pending on): for what the turn
        goes on without, whatever the server says."""
        self.send(self.row(id=self.next_id(), method=method, params=params))

    def reject_question(self, request_id, reason):
        self.reply(request_id, error=(-32602, reason))

    def wait_for_answer(self, question):
        with self.input_lock:
            rid = getattr(self, "_question_request_id", None)
            if (not self.accepting_input or not request_identifier(rid) or rid not in self.user_requests
                    or not isinstance(question, str) or not question.strip() or not self.reply_state):
                raise failed("root_incomplete")
            captured = {"run_id": self.reply_state.run_id, "generation": self.reply_state.generation,
                        "session_id": self.thread_id, "turn_id": self.turn_id, "request_ids": [rid]}
            prior = getattr(self, "_paused_question", None)
            if prior and all(prior[key] == captured[key] for key in ("run_id", "generation", "session_id", "turn_id")):
                captured["request_ids"] = list(dict.fromkeys([*prior["request_ids"], rid]))
            try:
                self.request("turn/interrupt", {"threadId": self.thread_id, "turnId": self.turn_id}, timeout=10)
            except Exception:
                self.control_error = True
                raise
            self.pause_for_question = question
            self._paused_question = captured

    def answer(self, rid, answers):
        with self.input_lock:
            if not self.accepting_input or rid not in self.user_requests:
                raise RpcError("当前问题已不可回答")
            if self.reply_state:
                self.reply_state.invalidate()
            try:
                self.reply(rid, {"answers": answers})
                self.input_ids.append("answer:" + str(rid))
            except Exception:
                self.control_error = True
                raise

    def steer(self, text, message_id):
        with self.input_lock:
            if self.device and self.process.offline:  # Before the request: a failure there sets control_error.
                raise SteerNotReady("设备连接中断，补充没有发出")
            if not self.accepting_input or not self.turn_id:
                raise SteerRefused("任务尚未就绪或已经结束，补充没有发出")
            if self.reply_state:
                self.reply_state.invalidate()
            try:
                result = self.request("turn/steer", {
                    "threadId": self.thread_id, "expectedTurnId": self.turn_id,
                    "input": [{"type": "text", "text": text}],
                    "clientUserMessageId": message_id}, timeout=15)
                if not isinstance(result, dict) or result.get("turnId") != self.turn_id:
                    raise RpcError("Codex 补充输入的归属未确认")
                self.input_ids.append("steer:" + message_id)
                if message_id not in self.steers_pending:
                    self.steers_pending.append(message_id)
                return result
            except RpcError as exc:
                if is_steer_refusal(exc.rpc_error):
                    raise SteerRefused("当前轮次已结束或不可补充，补充没有发出") from exc
                self.control_error = True
                raise
            except Exception:
                self.control_error = True
                raise

    def note_steer_item(self, client_id) -> None:
        """Record that Codex emitted a ``userMessage`` item matching a steered ``clientUserMessageId``."""
        if not isinstance(client_id, str) or not client_id:
            return
        with self.input_lock:
            pending = getattr(self, "steers_pending", None)
            seen = getattr(self, "steers_seen", None)
            if pending and seen is not None and client_id in pending and client_id not in seen:
                seen.append(client_id)

    def take_read_steers(self) -> list[str]:
        """Pop steered ids that appeared as ``userMessage`` before a newly started model step item."""
        with self.input_lock:
            seen = getattr(self, "steers_seen", None)
            pending = getattr(self, "steers_pending", None)
            if not seen or not pending:
                return []
            ready = [mid for mid in seen if mid in pending]
            self.steers_pending = [mid for mid in pending if mid not in ready]
            seen.clear()
            return ready

    def confirm_steers_from_items(self, items) -> list[str]:
        """Confirm pending steers that precede a model step item in the authoritative completed turn items."""
        with self.input_lock:
            pending = getattr(self, "steers_pending", None)
            if not pending or not isinstance(items, list):
                return []
            seen, confirmed = [], []
            for item in items:
                if not isinstance(item, dict):
                    continue
                kind = item.get("type")
                if kind == "userMessage":
                    cid = item.get("clientId")
                    if isinstance(cid, str) and cid in pending and cid not in seen and cid not in confirmed:
                        seen.append(cid)
                elif kind in MODEL_STEP_ITEMS and seen:
                    confirmed.extend(seen)
                    seen.clear()
            if confirmed:
                done = set(confirmed)
                self.steers_pending = [mid for mid in pending if mid not in done]
                if getattr(self, "steers_seen", None):
                    self.steers_seen = [mid for mid in self.steers_seen if mid not in done]
            return confirmed

    CLOSE_GRACE = GRACE

    def close(self):
        with self.input_lock:
            self.accepting_input = False
            self.turn_id = ""
        # Commands and MCP servers the app server started share its process group: stopped with it if it does not leave.
        self.end(self.CLOSE_GRACE, self.CLOSE_GRACE)
        for reader in self.readers:
            reader.join(timeout=1)
        self.cleanup_confirmed = (type(self.process.poll()) is int
                                  and not any(t.is_alive() for t in self.readers))
        if self.device:  # Only an app server the device reported ended, and left nothing, is cleaned up.
            self.cleanup_confirmed = self.process.close() and self.cleanup_confirmed
        return self.cleanup_confirmed


def request_identifier(value):
    return type(value) is int or is_identifier(value)
