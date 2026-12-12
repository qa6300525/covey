"""The Claude CLI's process and its JSONL transport: one frame per row each way, bounded (MAX_FRAME), writes never
replayed, and the transport failures by their reason in the run's diagnostics (TRANSPORT_FAILURES)."""

from __future__ import annotations

import collections
import contextlib
import json
import os
import queue
import re
import selectors
import subprocess
import threading
import time
import uuid

from covey.core import turn_outcome
from covey.core.harness import JobCancelled
from covey.core.process import (cleanup_group, deadline, device_of, expired, kill_group, process_identity, spawn_process,
                                stop_group)
from covey.core.protocol import queue_note
from covey.core.stdio_process import StdioProcess, keep_lines


STDERR_LINES = 40  # The CLI's last lines of stderr kept for the failure log (``ClaudeProcess.stderr_tail``).
STDERR_LINE_CHARS = 400
CLOSE_GRACE = 3  # Seconds the CLI's group gets after SIGTERM, then after SIGKILL, once the turn closes it.
# Credentials a line of the CLI's stderr may quote, hidden before it is kept: well-known key shapes, ``name=value`` pairs
# whose name says secret, bearer tokens and any long unbroken token (a session's UUID has hyphens: it stays); plus the values of the child's own secret-named
# environment variables (``scrub``).
_SECRETS = re.compile(
    r"(?i)(sk-[a-z0-9_\-]{8,}|bearer\s+[a-z0-9._~+/=\-]{8,}"
    r"|(?:api[_-]?key|token|secret|passw(?:or)?d|authorization|credential)[\"']?\s*[=:]\s*[\"']?(?:bearer\s+)?[^\s\"',;]+"
    r"|[a-z0-9_+/=]{32,})")
_SECRET_NAME = re.compile(r"(?i)key|token|secret|passw|auth|credential")


def scrub(text, env=None) -> str:
    """``text`` with credentials hidden (the failure log's stderr lines): the values of ``env``'s secret-named variables
    wherever they appear, then what looks like one (``_SECRETS``); cut to STDERR_LINE_CHARS."""
    text = str(text)
    for name, value in (env or {}).items():
        if isinstance(value, str) and len(value) >= 6 and _SECRET_NAME.search(str(name)):
            text = text.replace(value, "***")
    text = _SECRETS.sub("***", text)
    return text if len(text) <= STDERR_LINE_CHARS else text[:STDERR_LINE_CHARS - 1] + "…"


MAX_FRAME = 8 * 1024 * 1024
IMAGE_FRAME = MAX_FRAME - 4096  # What the prompt and its base64 images may take in the one input frame.


# The transport failures of the CLI's conversation by their reason in the run's diagnostics. Each is a
# RuntimeError with this message: the diagnostics read the reason back from it (transport_failure_details).
TRANSPORT_FAILURES = {
    "process_closed": "Claude process is closed",
    "input_write_timeout": "Claude input delivery is uncertain; do not replay",
    "input_delivery_uncertain": "Claude input delivery is uncertain",
    "initialize_rejected": "Claude initialization failed",
    "initialize_unexpected_event": "Unexpected Claude initialization event",
    "initialize_timeout": "Claude initialization timed out",
    "queue_timeout": "Claude command's queue went quiet or past its limit",
    "device_offline": "Claude's device connection is down; the input was not sent",
}


INITIALIZE_SECONDS = 30  # For the CLI's answer to initialize, from its start or from when its command's queue let it go.
# A Claude command (a wrapper script given as ``--claude-cmd``) that holds the CLI back until its gateway has a free seat says
# so on stderr, one line at least every QUEUE_SILENCE seconds while it waits, then once more as it starts the CLI:
#   covey queue: {"ahead": 1, "running": 3, "cap": 3, "limit": 3600, "name": "<gateway>"}
#   covey queue: {"admitted": true}
# ``ahead``: commands before it; ``running``/``cap``: seats taken and in all; ``limit``: the most seconds it waits before
# it gives up (exits) by itself; all optional. initialize waits as long as the lines keep coming, never past ``limit``
# (at most QUEUE_LIMIT), and then INITIALIZE_SECONDS more; a command that says nothing waits INITIALIZE_SECONDS as before.
QUEUE_LINE = "covey queue:"
QUEUE_SILENCE = 30
QUEUE_LIMIT = 4 * 3600
QUEUE_NAME_CHARS = 40


def queue_line(text):
    """The fields of a command's QUEUE_LINE ``text`` (see above), only those it may say and of their types; None for
    any other line."""
    if not text.startswith(QUEUE_LINE):
        return None
    try:
        data = json.loads(text[len(QUEUE_LINE):])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("admitted") is True:
        return {"admitted": True}
    info = {key: data[key] for key in ("ahead", "running", "cap")
            if type(data.get(key)) is int and 0 <= data[key] < 100_000}
    if type(data.get("limit")) in (int, float) and data["limit"] > 0:
        info["limit"] = data["limit"]
    if isinstance(data.get("name"), str) and data["name"].strip():
        info["name"] = data["name"].strip()[:QUEUE_NAME_CHARS]
    return info


def initialize_deadline(started, deadline, queue):
    """When initialize, started at ``started`` (time.monotonic()) with ``deadline`` so far, gives up, given its command's
    last QUEUE_LINE ``queue`` ((fields, when it came) or None): INITIALIZE_SECONDS after the command said its turn came;
    while it waits, QUEUE_SILENCE after its last line, but no later than its ``limit`` (at most QUEUE_LIMIT) and
    INITIALIZE_SECONDS more. Never earlier than ``deadline``."""
    if queue is None:
        return deadline
    info, seen = queue
    if info.get("admitted"):
        return max(deadline, seen + INITIALIZE_SECONDS)
    limit = min(info.get("limit") or QUEUE_LIMIT, QUEUE_LIMIT)
    return max(deadline, min(seen + QUEUE_SILENCE, started + limit + INITIALIZE_SECONDS))


class QueueNotes:
    """``initialize``'s ``on_queue`` for a turn: each new QUEUE_LINE as the main task's progress_note (core/protocol.py
    queue_note), which the status line shows, through ``emit`` and ``flush``; ``end`` ends a wait the command did not say
    was over."""

    def __init__(self, emit, flush):
        self.emit, self.flush = emit, flush
        self.since = self.last = None

    def __call__(self, queue):
        if self.since is None:
            self.since = int(time.time() * 1000)
        self.last = queue
        self.emit("progress_note", queue_note(queue, self.since))
        self.flush()

    def end(self):
        if self.last is not None and not self.last.get("admitted"):
            self({"admitted": True})


_REASONS = {message: reason for reason, message in TRANSPORT_FAILURES.items()}


def transport_error(reason):
    """The RuntimeError of a transport failure (TRANSPORT_FAILURES)."""
    return RuntimeError(TRANSPORT_FAILURES[reason])


def transport_failure_details(error, stage, process):
    """Private, allowlisted transport metadata; never include input or stderr."""
    result = {
        "stage": stage,
        "exception": type(error).__name__,
        "reason": _REASONS.get(str(error), "os_error" if isinstance(error, OSError) else "runtime_error"),
    }
    errno = getattr(error, "errno", None)
    if type(errno) is int:
        result["errno"] = errno
    if process is not None:
        code = process.process.poll()
        if type(code) is int:
            result["process_exit_code"] = code
        for name in ("write_size", "write_offset"):
            value = getattr(process, name, None)
            if type(value) is int:
                result[name] = value
    return result


def failure_event(outcome, details, stage, process, rc, *, fallback_said=None, env=None):
    """The ``backend_failure`` event's data for a run that did not complete (core/protocol.py): what failed and how the CLI
    ended, for the Bridge's log; None for a run that completed or was stopped. ``details``: ``transport_failure_details``
    of the exception that ended it, if one did. Public fields only: types, codes, the exit code and the CLI's last lines
    of stderr with credentials hidden (``scrub``), never the exception's own message (it may name the input) or the
    prompt."""
    if outcome is None or outcome.status in ("completed", "cancelled"):
        return None
    tail = getattr(process, "stderr_tail", None)
    stderr_lines = list(tail) if isinstance(tail, (collections.deque, list, tuple)) else []
    if not stderr_lines and fallback_said:
        cleaned = scrub(fallback_said, env)
        if cleaned:
            stderr_lines = [cleaned]
    return turn_outcome.failure_data(outcome.status, outcome.error_code, stage, rc=rc,
                                     stderr=stderr_lines,
                                     **{key: value for key, value in (details or {}).items() if key != "stage"})


# The stderr line that says why the CLI ended (``said_words``): a gateway's ("claude gateway: RemoteDisconnected"), a lost
# conversation, an error. Seen on the owner's machine in ten days: ssh tunnel failed, RemoteDisconnected, TimeoutError,
# tunnel operation is busy, No conversation found with session ID (T872).
KEY_LINE = re.compile(r"claude gateway:|no conversation found|error|exception|fail|refused|timed? ?out|disconnect"
                      r"|denied|not found|unavailable|busy", re.I)


def said_words(process, details, stage, rc) -> str:
    """What the CLI said of a run that ended with no result row (RunResult.backend_said, before core/failure.py said_of):
    its last stderr line that names a failure (KEY_LINE), else its last one; with none, the transport's reason, stage
    and exit code (``transport_failure_details``); "" when nothing is known."""
    tail = getattr(process, "stderr_tail", None)
    lines = [str(line).strip() for line in (tail if isinstance(tail, (collections.deque, list, tuple)) else ())
             if str(line).strip()]
    found = next((line for line in reversed(lines) if KEY_LINE.search(line)), lines[-1] if lines else "")
    if found:
        return found
    details = details or {}
    code = details.get("process_exit_code", rc)
    parts = [str(details.get("reason") or ""), f"阶段 {details.get('stage') or stage}" if details or stage else "",
             f"退出码 {code}" if type(code) is int else ""]
    return "，".join(part for part in parts if part) if details or type(code) is int and code else ""


def save_transport_details(state, details):
    """Add ``details`` to the run's diagnostics. Only a diagnosis: failing to save them never changes
    how the run ended (it would have turned a transport failure into the job's own exception)."""
    if not details:
        return
    from covey.core.state import write_private_text
    path = state.ctx.state_dir / "claude-diagnostics" / (state.run_id + ".json")
    try:
        if not path.is_file():
            return
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            return
        data["transport"] = details
        write_private_text(path, json.dumps(data, ensure_ascii=False))
    except (OSError, ValueError, TypeError):
        pass


class ClaudeProcess(StdioProcess):
    """The CLI's process (core/stdio_process.py StdioProcess): bytes each way, its stdout's rows queued in ``events`` for
    the turn (``receive``), its stderr's last lines in ``stderr_tail``, its input written without blocking (``send``)."""
    STDERR_KEPT = STDERR_LINES

    def __init__(self, argv, ctx, env, *, cancel=None, observe=None):
        self.cancel = cancel or threading.Event()
        self.deadline = deadline(ctx.timeout)
        self.events = queue.Queue(maxsize=128)
        self.stop = threading.Event()
        self.prelude = []
        # On a device (ctx.device) the process is a DeviceProcess: no pid, no file descriptor on stdin. Its stderr is read
        # by ``_drain_stderr`` into ``stderr_tail`` (what the failure log says); a device's has none.
        self.spawn(argv, ctx=ctx, cwd=str(ctx.workdir), env=env, text=False, stderr=not device_of(ctx),
                   spawn=spawn_process)
        self.write_lock = self.lock
        self.queue = None  # (the command's last QUEUE_LINE fields, time.monotonic() it came), None before one.
        self.stderr_reader = None
        if not self.device:
            self.stderr_reader = self.start_reader(self._drain_stderr, env, name="claude-stderr")
        self.identity = None if self.device else process_identity(self.process.pid)
        self.policy_stop = False
        if not self.device:
            os.set_blocking(self.process.stdin.fileno(), False)
        self.reader = self.start_reader(self._read, name="claude-jsonl")
        try:
            (observe or (lambda _: None))(self.process)
        except BaseException:
            self.close()
            raise

    def _drain_stderr(self, env):
        """Keep the CLI's last STDERR_LINES lines of stderr, credentials hidden, and never let its pipe fill; its command's
        QUEUE_LINE goes to ``queue`` instead."""
        try:
            keep_lines(iter(lambda: self.process.stderr.readline(4096), b""), self.stderr_tail,
                       lambda line: self._stderr_line(line, env))
        except (OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError, ValueError):
                self.process.stderr.close()

    def _stderr_line(self, line, env):
        """What ``stderr_tail`` keeps of ``line``: nothing for a QUEUE_LINE (``queue`` takes it), else its words with
        credentials hidden."""
        text = line.decode("utf-8", "replace").rstrip()
        queued = queue_line(text)
        if queued is not None:
            self.queue = (queued, time.monotonic())
            return None
        return scrub(text, env)

    def _put(self, row):
        while not self.stop.is_set():
            try:
                self.events.put(row, timeout=0.1)
                return
            except queue.Full:
                pass

    def _read(self):
        try:
            while not self.stop.is_set():
                line = self.process.stdout.readline(MAX_FRAME + 1)
                if not line:
                    break
                if len(line) > MAX_FRAME:
                    raise ValueError("Claude event exceeds size limit")
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("Invalid Claude event")
                row["_bridge_received_at"] = time.time()
                self._put(row)
        except (OSError, ValueError):
            self._put({"type": "bridge_error"})
        finally:
            self._put({"type": "bridge_eof"})

    def check(self):
        if self.cancel.is_set():
            raise JobCancelled("Claude task cancelled")
        if expired(self.deadline):
            raise subprocess.TimeoutExpired("claude", 0)

    def send(self, row):
        data = (json.dumps(row, ensure_ascii=False) + "\n").encode()
        self.write_size, self.write_offset = len(data), 0
        if len(data) > MAX_FRAME:
            raise ValueError("Claude input exceeds size limit")
        deadline = time.monotonic() + 10
        if self.device:
            return self._send_device(data, deadline)
        with self.write_lock, selectors.DefaultSelector() as selector:
            self.check()
            if self.stop.is_set() or self.process.poll() is not None or self.process.stdin.closed:
                raise transport_error("process_closed")
            selector.register(self.process.stdin, selectors.EVENT_WRITE)
            offset = 0
            while offset < len(data):
                self.check()
                if time.monotonic() >= deadline:
                    raise transport_error("input_write_timeout")
                if not selector.select(0.1):
                    continue
                try:
                    offset += os.write(self.process.stdin.fileno(), data[offset:])
                    self.write_offset = offset
                except BlockingIOError:
                    continue

    def _send_device(self, data, deadline):
        """One line to the CLI on the device: written once, the shim's ack awaited like the local write. The answer to
        the CLI's own request (a control_response) is kept while the link is down and sent when it is back; any
        other input is refused then (``device_offline``, nothing was sent). Never sent twice by this side."""
        from covey.core.device_link import DeviceClosed, DeviceOffline, DeviceSendUncertain
        with self.write_lock:
            self.check()
            if self.stop.is_set() or self.process.poll() is not None or self.process.stdin.closed:
                raise transport_error("process_closed")
            try:
                self.process.send_frame(data.decode().rstrip("\n"), deadline, check=self.check)
            except DeviceOffline as exc:
                raise transport_error("device_offline") from exc
            except DeviceClosed as exc:
                raise transport_error("process_closed") from exc
            except DeviceSendUncertain as exc:
                raise transport_error("input_write_timeout") from exc
            self.write_offset = len(data)

    def receive(self, timeout=0.1):
        self.check()
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            return None

    def initialize(self, hooks=None, on_queue=None):
        """The initialize control request and its answer; ``hooks`` (backends/claude/hooks.py registration), when
        given, registers the turn's SDK hook callbacks. While the command waits in its queue (QUEUE_LINE) the answer is
        waited for longer (``initialize_deadline``); ``on_queue`` is called, here, with each new QUEUE_LINE's fields."""
        rid = str(uuid.uuid4())
        # The request waits in the pipe while the command is queued: the CLI reads it once it runs.
        self.send(
            {
                "type": "control_request",
                "request_id": rid,
                "request": {"subtype": "initialize", "forwardSubagentText": True, **({"hooks": hooks} if hooks else {})},
            }
        )
        started = time.monotonic()
        deadline, told = started + INITIALIZE_SECONDS, None
        while True:
            queue = self.queue
            deadline = initialize_deadline(started, deadline, queue)
            if queue is not None and queue[0] != told:
                told = queue[0]
                if on_queue is not None:
                    on_queue(dict(told))
            if time.monotonic() >= deadline:
                raise transport_error("queue_timeout" if queue is not None and not queue[0].get("admitted")
                                      else "initialize_timeout")
            row = self.receive()
            if row is None:
                continue
            if row.get("type") == "control_response":
                response = row.get("response") or {}
                if response.get("request_id") != rid:
                    raise ValueError("Claude initialization response identity mismatch")
                data = response.get("response")
                if response.get("subtype") != "success" or not isinstance(data, dict):
                    raise transport_error("initialize_rejected")
                return data
            # No user input has been submitted; a result or tool request here
            # cannot be attributed to this job.
            if row.get("type") not in {"system", "rate_limit_event"}:
                queue = self.queue
                if row.get("type") in {"bridge_eof", "bridge_error"} and queue is not None and not queue[0].get("admitted"):
                    raise transport_error("queue_timeout")  # The command gave up waiting (its limit) before the CLI ran.
                raise transport_error("initialize_unexpected_event")
            self.prelude.append(row)
            if len(self.prelude) > 64:
                raise ValueError("Too many Claude initialization events")

    def end_input(self):
        with self.write_lock:
            if not self.process.stdin.closed:
                self.process.stdin.close()

    def close(self):
        self.stop.set()
        self.end_input()
        stop_group(self.process, CLOSE_GRACE)
        if self.device:
            return self._close_device()
        if self.policy_stop:
            # The CLI can exit on TERM while a child ignores it with stdout closed.
            # Match the original private session/group and start ticks before killing it.
            cleanup_group(self.identity)
        self.reader.join(timeout=2)
        if self.stderr_reader is not None:
            self.stderr_reader.join(timeout=1)  # Its last lines are the failure log's (``failure_event``).
        # A descendant may still hold stdout. Never block on the buffered
        # reader's lock while trying to close it from a different thread.
        if self.reader.is_alive():
            kill_group(self.process.pid)
            self.reader.join(timeout=2)
        if not self.reader.is_alive():
            self.process.stdout.close()
        return self.process.poll() is not None and not self.reader.is_alive()

    def _close_device(self):
        """close() for a process on a device: the group was stopped through the device; there is no group of ours
        to sweep. After an official refusal the device's task is reaped, not trusted to have exited."""
        if self.policy_stop:
            self.process.reap()
        self.reader.join(timeout=2)
        confirmed = self.process.close()
        self.reader.join(timeout=2)
        return confirmed and self.process.poll() is not None and not self.reader.is_alive()
