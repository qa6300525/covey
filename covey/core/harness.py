"""Harness adapter contracts for the Feishu bridge.

One Feishu bot serves every coding-agent Harness (Codex / Claude Code / ...).
All Feishu-side behavior (jobs, task cards, questions, supplements) is identical
across Harnesses and lives in the components of each Harness's ``BridgeApp``
(``covey.app.app``). A Harness plugs in three things:

- :class:`HarnessSpec` — pure config: names, prefixes, state and session locations.
- a backend object satisfying :class:`HarnessBackend` — how to invoke the
  Harness CLI and stream its progress.
- a store object satisfying :class:`SessionStore` — where local sessions live.
"""

from __future__ import annotations

import dataclasses
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from covey.core import env as cenv
from covey.core.state import write_private_text

# A session id that is a UUID (Codex's thread ids, pi's session ids): a HarnessSpec's session_pattern.
UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


@dataclasses.dataclass
class BridgeContext:
    """Per-bridge runtime context; identical shape for every Harness."""

    profile: str | None
    workspace_name: str
    default_workdir: Path
    workdir: Path
    state_dir: Path
    history_path: Path
    session_path: Path
    sessions_dir: Path
    model: str
    effort: str
    timeout: int
    backend_cmd: list[str]
    skip_permissions: bool
    options: dict[str, Any] = dataclasses.field(default_factory=dict)
    topic_id: str = ""
    reply_to_message_id: str = ""
    # A Harness's work mode where it has them (core/defaults.WORK_MODES); "" is its default.
    work_mode: str = ""
    # A topic on another machine (core/devices.py): the device's alias and the directory on it, as text (never
    # resolved on the hub: ``~`` is the device's home). Both are '' on this machine, where ``workdir`` is the directory;
    # for a device ``workdir`` is the stand-in, a hub path that never exists.
    device: str = ""
    remote_workdir: str = ""


@dataclasses.dataclass(frozen=True)
class BackendConfig:
    """Backend-owned CLI/env configuration resolved from argparse args."""

    model: str
    effort: str
    timeout: int
    backend_cmd: list[str]
    skip_permissions: bool = True
    options: dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class HarnessSpec:
    """Pure per-Harness configuration. No behavior lives here."""

    name: str                       # job-record backend key, e.g. "codex"
    title: str                      # display title, e.g. "Codex"
    prompt_agent_name: str          # self-name inside the bridge rules
    idempotency_prefix: str         # e.g. "codex-lark"
    env_prefix: str                 # e.g. "COVEY" / "LARK_CLAUDE_BRIDGE"
    state_dir_name: str             # e.g. "codex-lark-bridge"
    session_filename: str           # e.g. "codex_session_id"
    session_pattern: re.Pattern[str]
    default_profile: str | None     # None => run on the default lark-cli profile
    # Capabilities the core reads off the spec (an extension's Harness declares them in its own spec):
    refuses_questions: bool = True  # A native question can be rejected with a reason and the turn goes on; False: it ends the run.
    native_default_model: bool = True  # An empty model in a recorded job is the backend's own default; False: a record must name its model.

    def env(self, suffix: str) -> str:
        return f"{self.env_prefix}_{suffix}"


@dataclasses.dataclass(frozen=True)
class HarnessCapabilities:
    questions: bool = False
    # The images it takes with the prompt: one image's bytes, and what the prompt and its base64 images may add up to
    # in one request; 0 is no limit the Bridge knows. An image over either is left out with a note (app/runs.py).
    image_bytes: int = 0
    image_frame: int = 0
    steering: bool = False
    native_fork: bool = False  # can start a new session from a copy of another
    # Sends RunRequest.instructions at system level on every turn. None does: the bridge rules
    # go in the user message, the model's own system prompt left as it is.
    system_instructions: bool = False
    # The backend installs system instructions even when resuming a session that never had them.
    managed_system_instructions: bool = False
    rate_limit_retry: bool = False  # a turn rate-limited with no reply is retried automatically (app/auto_retry.py)
    incomplete_retry: bool = False  # a turn ended incomplete (settle_timeout) with no reply is continued once, too
    fault_retry: bool = False  # tells a passing server fault (529, 5xx, a dropped connection: server_fault) from other failures
    model_requests: bool = False  # sends model_request when the main task's first model call starts (after its setup)
    steer_reads: bool = False  # sends steer_read when the model takes a supplement in (Claude replays it)
    # its control's stop_command(note) stops the command the model waits on, so a supplement is read now
    # (app/steer_interrupt.py)
    command_stop: bool = False
    compaction: bool = False  # compacts a resumed session before the turn on ``compact_first`` (the butler's threshold)
    # The Harness compacts its own context automatically inside the turn at a configured threshold (e.g. agy via
    # AGY_CLI_AUTO_COMPACT_OVERRIDE): ordinary topics let it handle mid-session compaction instead of rolling over
    # early at COVEY_TOPIC_COMPACT_TOKENS, keeping only the ROLLOVER_SHARE window net.
    auto_compaction: bool = False
    turn_export: bool = False  # export_turn(ctx, session_id, since, until): the turn's model requests (下载请求与结果)
    redaction: bool = False  # runs a topic that chose redaction through the term relay (core/redaction.py)
    # rewind_point/rewind_files(ctx, session_id, prompt_uuid), ``resume_at`` and the prompt_read event: drops a
    # session's last turn (↩️ 回退, app/rewind.py)
    rewind: bool = False
    # Takes ``options["mcp_config"]`` (the butler's Bridge tools, core/butler.py mcp_config) into the turn, and holds a
    # project lead's turn to LEAD with them: the butler and a project's lead run only on a Harness that does
    # (app/butler_harness.py, app/tool_limits.py refusal).
    bridge_tools: bool = False
    # holds a turn to its ``options[TOOL_LIMIT]`` (app/tool_limits.py): Claude Code's tools, Codex's sandbox. Without it
    # a READ turn does not run and the other limits are words in the prompt only.
    read_only: bool = False
    # runs a 协作 turn (core/turn_source.py NEEDS): an ask in a temporary fork of the helper's native session, in a channel
    # topic of its own (app/collab_channel.py), held to CONSULT there; the helper's session, its pointer, history and 回退
    # marker are never touched, and the fork's limits hold for that turn alone. A Harness with no fork (``native_fork``
    # off: Antigravity) answers in a new session from the helper's record and, where it reads it off this machine's files
    # (``backend.session_digest``), its native conversation. Declared once a real write was refused in such a turn on the
    # installed CLI (C8, docs/architecture.md 多参与者协作 · 能力与预检).
    collab: bool = False
    # Answers one question by itself (``backend.ask_once(ctx, system, data, *, heavy, limit, cwd)``, the answer's text, or
    # AskFailed): a system prompt and one JSON text in, in a process of its own with no tool that changes anything, no MCP
    # server, no hook and no saved session, its whole process group killed at the limit. The small model's questions go
    # there where no Claude Code is enabled (app/track_judge.py ``tools``); Claude Code's own one-shot is app/track_judge.py's.
    ask_once: bool = False
    # A turn the owner stopped or a rate limit ended leaves its native session resumable: the Harness itself tidies the
    # tool calls that never finished (app/sessions.py keeps).
    resume_interrupted: bool = False


class AskFailed(Exception):
    """A question ``ask_once`` got no usable answer to: ``reason`` as the small model's log lines say it (spawn_failed,
    timeout, exit_nonzero, model_error, bad_output), ``detail`` a short line that never holds the question's text."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


# What a turn may do, where its Harness can hold it to that (``HarnessCapabilities.read_only``): a context's
# ``options[TOOL_LIMIT]``, set by app/runs.py from app/tool_limits.py's ``limit``, absent for a turn as before. READ: a
# group member's turn in a group whose members are read-only (reading and searching only); LOOK: a turn started without
# the owner's click because the butler judged it read-only (no file changes); PROXY: a 代答 topic's turn (reading,
# searching, lark-cli's read commands, writing the contact's notes); CONSULT: a 协作 ask's turn (core/turn_source.py ASK):
# reading and searching only, none of the owner's MCP servers and none of the Bridge's tools whatever the turn's options
# say, no shell, no network, no question, no checkpoint (Codex: its read-only sandbox in a private CODEX_HOME). LEAD: a
# project lead's turn (app/project_lead.py lead_turn): reading and searching and its Bridge tools, no file change and no
# command that changes anything (Claude Code: Read, Grep and Glob; Codex: its read-only sandbox, the Bridge's tools
# approved; Antigravity: deny rules for commands, file writes and URL reads; Pi: its tool allowlist, read, grep, find, ls
# and the MCP tools; DeepSeek Harness: its read-only permission preset, no approval asked).
TOOL_LIMIT = "tool_limit"
READ, LOOK, PROXY, CONSULT, LEAD = "read", "look", "proxy", "consult", "lead"
TOOL_NOTES = "tool_notes"  # With PROXY: the contact's notes directory, the one place its edit tools may write ('' none).


def backend_capabilities(backend, ctx):
    method = getattr(backend, "capabilities", None)
    return method(ctx) if callable(method) else HarnessCapabilities()


# What a Harness process on a device cannot do: each reads files of the hub (the session store, the request log, the
# file snapshots) or runs the hub's relay, none of which exist there.
# bridge_tools: the butler's tools are a process on this machine, its state directory too. collab: no device ran C8, and
# its session store is the device's (app/collab_checks.py refuses a topic on a device). ask_once: its private home and
# directory are this machine's. resume_interrupted: no device turn was tried resuming after a stop.
DEVICE_OFF = ("native_fork", "compaction", "turn_export", "redaction", "rewind", "command_stop", "bridge_tools", "collab",
              "ask_once", "resume_interrupted")


def for_device(capabilities, ctx):
    """``capabilities`` as they are for ``ctx``: unchanged on this machine, and on a device (``ctx.device``) without
    ``DEVICE_OFF``, so no card offers a 回退, a 下载 or a 压缩 there (every entry reads these flags)."""
    if not device_of(ctx):
        return capabilities
    return dataclasses.replace(capabilities, **{name: False for name in DEVICE_OFF})


from covey.core.process import JobCancelled, device_of  # JobCancelled's home is core/process.py, with stream_subprocess_lines.
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.protocol import HarnessEvent


@dataclasses.dataclass(frozen=True)
class RunCallbacks:
    event: Callable[[str, dict, Any], None] = lambda *args: None
    session: Callable[[str], None] = lambda *args: None
    control: Callable[[Any], None] = lambda *args: None
    process: Callable[[Any], None] = lambda *args: None
    verified_reply: Callable[[VerifiedRootReply | None], None] = lambda *args: None


@dataclasses.dataclass(frozen=True)
class RunInputs:
    cancel_event: threading.Event
    checkpoint_path: str = ""
    attachments: tuple[dict, ...] = ()
    run_id: str = ""


_UNOBSERVED = RunCallbacks()


@dataclasses.dataclass(frozen=True)
class RunRequest:
    """Everything a backend gets for one turn; backends read their observers and inputs here."""
    context: BridgeContext
    prompt: str
    session_id: str | None = None
    on_progress: Callable[[str, bool], None] | None = None
    callbacks: RunCallbacks | None = None  # None: nobody observes, and no reply is verified.
    inputs: RunInputs | None = None
    # The bridge rules, for a backend whose capabilities declare system_instructions; "" otherwise
    # (the rules are then in the prompt).
    instructions: str = ""
    # The submitted message by itself when the session has the rules at system level (``instructions``): the backend
    # sends it as the turn's message and ``prompt`` as the turn's context file (turn_context_note). None otherwise.
    user_message: str | None = None

    def __post_init__(self):
        if self.inputs is None:  # Started without inputs: nothing can stop it.
            object.__setattr__(self, "inputs", RunInputs(threading.Event()))

    @property
    def observers(self) -> RunCallbacks:
        return self.callbacks or _UNOBSERVED

    @property
    def publish(self) -> Callable[[VerifiedRootReply | None], None] | None:
        """Where a verified root reply is saved; None without callbacks."""
        return self.callbacks.verified_reply if self.callbacks else None

    def emit(self, kind, data, control=None):
        """A structured event for the bridge; a failing progress-only event never stops the turn."""
        HarnessEvent(kind, data).deliver(self.observers.event, control)

    def check_cancelled(self, message="任务已停止"):
        if self.inputs.cancel_event.is_set():
            raise JobCancelled(message)


def turn_context_note(path) -> str:
    """The system-level line that names a session's turn context file: what the Bridge gives each turn besides the
    owner's words. A message that carries the rules itself (a fork's first one) is followed instead."""
    return (f"Covey 每轮的上下文文件：{path}\n"
            "用户消息里只有主人这一轮发来的原话。每轮开始先读这个文件：里面有当前时间、最近的对话、本任务检查点文件、"
            "上次任务状态、附件和引用，以及新给的或有变化的记忆、原则、专项记忆和知识条目，照着办。"
            "主人的原话以当前用户消息为准。当前用户消息自己带着 Covey 的规定和检查点文件时，以消息为准，不读这个文件。")


INLINE_TURN_SWITCH = "COVEY_INLINE_TURN_CONTEXT"
INLINE_TURN_TOPICS_ENV = "COVEY_INLINE_TURN_CONTEXT_TOPICS"
INLINE_TURN_MAX_BYTES_ENV = "COVEY_INLINE_TURN_MAX_BYTES"
DEFAULT_INLINE_TURN_MAX_BYTES = 4096


def _inline_turn_enabled(topic_id: str) -> bool:
    """Whether lightweight turn-context inlining is enabled for ``topic_id`` (default off; canary-gated)."""
    if str(cenv.get(INLINE_TURN_SWITCH, "") or "").strip() != "1":
        return False
    allow = str(cenv.get(INLINE_TURN_TOPICS_ENV, "") or "").strip()
    if not allow:
        return True
    allowed = {tok.strip() for tok in allow.split(",") if tok.strip()}
    return bool(topic_id and topic_id in allowed)


def _inline_turn_max_bytes() -> int:
    raw = str(cenv.get(INLINE_TURN_MAX_BYTES_ENV, "") or "").strip()
    try:
        val = int(raw) if raw else DEFAULT_INLINE_TURN_MAX_BYTES
    except ValueError:
        val = DEFAULT_INLINE_TURN_MAX_BYTES
    return max(512, min(32768, val))


def slim_turn_context(prompt: str, user_message: str) -> str:
    """Trim redundant sections from ``prompt`` before checking inline budget:
    drops the duplicated latest-user-message echo and static memory-usage boilerplate."""
    text = str(prompt or "").strip()
    if not text:
        return ""
    lines = text.splitlines()
    out: list[str] = []
    skip_user_echo = False
    skip_memory_guide = False
    msg_norm = str(user_message or "").strip()
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s in ("用户最新的消息：", "用户最新的飞书消息："):
            # Skip echoed user message block until blank line when user_message already carries it.
            if msg_norm:
                skip_user_echo = True
                i += 1
                continue
        if skip_user_echo:
            if not s:
                skip_user_echo = False
            i += 1
            continue
        if s.startswith("怎么用这些记忆："):
            skip_memory_guide = True
            i += 1
            continue
        if skip_memory_guide:
            if not s:
                skip_memory_guide = False
            i += 1
            continue
        out.append(line)
        i += 1
    return "\n".join(out).strip()


def split_turn(request: "RunRequest", context_file: str) -> tuple[str, str]:
    """A backend's system-level text and message for this turn. With the rules at system level (``user_message`` set)
    the turn's context (``prompt``) goes in ``context_file`` of the topic, the system level gets the rules and the line
    naming that file, and the message is the owner's words alone; otherwise (``instructions``, ``prompt``).
    When ``COVEY_INLINE_TURN_CONTEXT=1`` (canary-gated) and the trimmed context fits within
    ``COVEY_INLINE_TURN_MAX_BYTES``, it is inlined into the user message while keeping the pinned system rules
    unchanged (preserving Prompt Cache and avoiding the extra first-turn read_file RTT)."""
    if request.user_message is None:
        return request.instructions, request.prompt
    path = request.context.session_path.parent / context_file
    topic_id = str(getattr(request.context, "topic_id", "") or "")
    user_msg = request.user_message
    if _inline_turn_enabled(topic_id) and not user_msg.lstrip().startswith("/"):
        slimmed = slim_turn_context(request.prompt, user_msg)
        if slimmed and len(slimmed.encode("utf-8")) <= _inline_turn_max_bytes():
            inlined = (
                f"[Covey 本轮上下文（已内联，包含检查点文件与最新状态，无需再读 {context_file}）]\n"
                f"{slimmed}\n\n"
                f"[主人本轮原话]\n{user_msg}"
            )
            return request.instructions + "\n\n" + turn_context_note(path), inlined
    write_private_text(path, request.prompt)
    return request.instructions + "\n\n" + turn_context_note(path), user_msg


@dataclasses.dataclass(frozen=True)
class RunResult:
    text: str
    session_id: str | None
    is_error: bool = False
    public_reply: VerifiedRootReply | None = None
    outcome: ExecutionOutcome | None = None
    # The route's own words for the outcome's error_code, where the shared ones would mislead
    # (Acme's 429 is its upstream's capacity, not the owner's quota). Replaces the shared
    # detail on the failure card; the label and recovery steps stay.
    failure_detail: str = ""
    # The Harness's own words for the failure, as it said them (core/failure.py said_of: secrets, keys, paths, addresses
    # hidden, one line, bounded): the failure card's 技术详情 shows them whatever the error (T872), "" for none.
    backend_said: str = ""
    # The Harness's own id of the request that failed (Antigravity's AGY_ERROR error_id), the failure card's 报错号: what
    # the model service's side would look it up by; "" for none.
    backend_error_id: str = ""
    # What a limit or a passing server fault said of itself ({reset_at: epoch seconds, evidence: [rows]}), for the
    # automatic retry (app/auto_retry.py); None for a turn that ended otherwise.
    limit: dict | None = None


def normalize_run_result(value):
    """A backend's result, checked: only a RunResult is one."""
    if not isinstance(value, RunResult):
        raise ValueError("invalid backend result")
    return value


class RunHandle(Protocol):
    """Task-owned controls. Writes must never be automatically replayed."""
    user_requests: set
    supports_steer: bool
    # Backends that keep a turn open on a question (Claude) say so here;
    # Codex interrupts the turn instead and sets pause_for_question.
    awaiting_answer: bool

    def answer(self, request_id: str | int, answers: dict) -> None: ...
    def steer(self, text: str, event_id: str) -> None: ...
    def close(self) -> None: ...
    def reject_question(self, request_id: str | int, reason: str) -> None: ...
    def wait_for_answer(self, question: str) -> None: ...


class BackendRuntime:
    """Shared entry contract: a backend runs one turn from a RunRequest."""
    def capabilities(self, ctx: BridgeContext) -> HarnessCapabilities:
        return HarnessCapabilities()

    def run(self, request: RunRequest) -> RunResult:
        raise NotImplementedError("a backend implements run(request)")

    def start_refusal(self, ctx: BridgeContext):
        """(error code, words, reset epoch or 0) when a turn on ``ctx`` would only fail the same way, so it is refused
        before it starts (app/runs.py); None to start it. A backend that knows such a case says so (backends/agy). A
        fourth item, a dict, adds its fields to the refused result's ``limit`` (agy's model ``group``)."""
        return None

    def probe_model(self, ctx: BridgeContext, model: str, *, timeout: int = 35):
        """Optional lightweight availability check for ``model``: returns ``(ok, error_code)``, or ``None`` to fall
        back to app/model_probe.py's built-in gateway / CLI probing."""
        return None


class HarnessRegistry:
    def __init__(self):
        self._factories = {}

    def register(self, name, factory):
        if name in self._factories and self._factories[name] is not factory:
            raise ValueError('Harness 已注册：' + name)
        self._factories[name] = factory

    def create(self, name):
        if name not in self._factories:
            raise ValueError('未知 Harness：' + name)
        return self._factories[name]()


HARNESS_REGISTRY = HarnessRegistry()

class HarnessBackend(Protocol):
    """How to run one reply job on the Harness CLI."""

    def run(self, request: RunRequest) -> RunResult: ...

    def capabilities(self, ctx: BridgeContext) -> HarnessCapabilities: ...

    def add_cli_args(self, parser: Any) -> None:
        """Register backend-specific argparse flags (model/effort/cmd/timeout...)."""

    def build_config(self, args: Any) -> BackendConfig:
        """Resolve argparse args into a :class:`BackendConfig`."""

    def prompt_runtime_note(self, ctx: BridgeContext) -> str:
        """Permission/sandbox note in the bridge rules; "" uses the default wording."""

    def prompt_notes(self, ctx: BridgeContext) -> tuple[str, ...]:
        """Optional: further constraints for the bridge rules, one bullet each."""

    def startup_lines(self, ctx: BridgeContext) -> list[str]:
        """Backend-specific startup log lines."""

    def on_startup(self, ctx: BridgeContext) -> None:
        """Hook that runs once before the loops start."""


class SessionStore(Protocol):
    """Minimal session path capability: where local Harness sessions live."""

    def sessions_dir(self, workdir: Path) -> Path:
        """Display/context path of the local session store for ``workdir``."""


def format_timeout(seconds: int) -> str:
    if seconds <= 0:
        return "不限制"
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 48:
        return f"{hours}h{minutes % 60}m"
    days = hours // 24
    return f"{days}d{hours % 24}h"
