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

from covey.core import gates, tool_limits_map

# A session id that is a UUID (Codex's thread ids): a HarnessSpec's session_pattern.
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
    # Source/target channel identity for cross-channel runs; optional with Feishu defaults for cross-release safety.
    channel: str = "feishu"
    account_id: str = ""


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


# The capability names before the mode fields (2026-12, T1217), kept one release as read-only properties and as keywords
# of HarnessCapabilities(...): an extension or a topic's branch that still writes them gets the same capabilities.
OLD_CAPABILITIES = ("questions", "image_bytes", "image_frame", "steering", "system_instructions", "system_refresh",
                    "rate_limit_retry", "incomplete_retry", "fault_retry", "command_stop", "collab", "nudges")
_OLD_RETRY = {"rate_limit_retry": gates.RATE_LIMITED, "fault_retry": gates.SERVER_FAULT,
              "incomplete_retry": gates.INCOMPLETE}


@dataclasses.dataclass(frozen=True, init=False)
class HarnessCapabilities:
    """What a Harness can do for a turn (``backend.capabilities(ctx)``): its mode fields and the optional methods it has
    (``provides``); core/gates.py says what each feature needs of them. A field off is a feature no card, page or turn
    offers. The names before the mode fields (OLD_CAPABILITIES) are read-only properties for one release and still
    taken as keywords: given with the new field they replace, the old one is applied to it (``dataclasses.replace(caps,
    steering=False)`` turns the steering off)."""

    # Its native questions in the middle of a turn (core/gates.py QUESTION_MODES): "live" keeps the turn open while one
    # waits for its answer, "paused" interrupts the turn and resumes it with the answer, "none" asks through the checkpoint.
    question_mode: str = gates.NONE
    # The tool its model asks the owner with in the middle of a turn (a question card, answered before the turn goes on):
    # Claude Code's AskUserQuestion, Codex's request_user_input; '' for none, where a question goes in the checkpoint's
    # ``questions`` and the card comes after the turn. app/prompts.py ask_words says it so in the butler's rules (W2-A).
    question_tool: str = ""
    # A native question refused with a reason: the turn goes on ("continue"), or the run ends ("ends_run").
    question_refusal: str = gates.CONTINUE
    # Supplements into a running turn (core/gates.py STEER_MODES): "live", "queued" (held until the running process
    # stops), "none".
    steer: str = gates.NONE
    steer_reads: bool = False  # sends steer_read when the model takes a supplement in (Claude replays it)
    # Takes RunRequest.instructions (the bridge rules) at the system level, beside the model's own system prompt, so a
    # resumed turn's message need not restate them and a compaction keeps them (app/memory/rules_sent.py, WAVE12 C9), and
    # how a session keeps them (core/gates.py SYSTEM_RULES): "" not at all, "start", "turn", "compaction".
    system_rules: str = ""
    # The failures a turn with no reply is retried after by itself (core/gates.py RETRIES, app/turns/auto_retry.py).
    retry: frozenset = frozenset()
    # runs a 协作 turn (core/turn_source.py NEEDS): an ask in a temporary fork of the helper's native session, in a channel
    # topic of its own (app/collab/collab_channel.py), held to CONSULT there, read-only by itself; the helper's session,
    # its pointer, history and 回退 marker are never touched, and the fork's limits hold for that turn alone. A Harness
    # with no fork (``native_fork`` off: Antigravity) answers in a new session from the helper's record and, where it reads
    # it off this machine's files (``provides`` session_digest), its native conversation. Declared once a real write was
    # refused in such a turn on the installed CLI (C8, docs/architecture.md 多参与者协作 · 能力与预检).
    consult: bool = False
    # holds a turn to its ``options[TOOL_LIMIT]`` READ or LEAD (app/turns/tool_limits.py): Claude Code's tools, Codex's
    # sandbox. Without it a READ turn does not run and the other limits are words in the prompt only.
    read_only: bool = False
    # Takes ``options["mcp_config"]`` (the butler's Bridge tools, core/butler.py mcp_config) into the turn, and holds a
    # project lead's turn to LEAD with them: the butler and a project's lead run only on a Harness that does
    # (app/butler_harness.py, app/turns/tool_limits.py refusal).
    bridge_tools: bool = False
    native_fork: bool = False  # can start a new session from a copy of another
    # rewind_point/rewind_files(ctx, session_id, prompt_uuid), ``resume_at`` and the prompt_read event: drops a
    # session's last turn (↩️ 回退, app/launch/rewind.py)
    rewind: bool = False
    session_files: bool = False  # its session records are on this machine: subagent_report reads a turn's subagents
    compaction: bool = False  # compacts a resumed session before the turn on ``compact_first`` (the butler's threshold)
    # Answers one question by itself (``backend.ask_once(ctx, system, data, *, limit, cwd, follow, effort)``, the
    # answer's text, or AskFailed): a system prompt and one JSON text in, in a process of its own with no tool that changes
    # anything, no MCP server, no hook and no saved session, its whole process group killed at the limit. ``follow``: the
    # model of the 辅助模型's setting ('' the Harness's own; a model gateway's goes to that gateway); ``effort``: that
    # setting's budget, which the question is asked at when the model has it. ``backend.ask_model(ctx, *, follow)``
    # says which model such a question runs on ('' when only the CLI knows) without starting anything, for the words of
    # the 辅助模型 setting. The background model's questions go there when it is this Harness (app/assist.py).
    ask_once: bool = False
    # starts the process of a topic that keeps off this machine's files (``options[EXTERNAL]``) in the topic's outputs
    # directory, not its workdir (core/home.py ``external_start``): a Harness with no setting that keeps the home's own
    # instruction files out (Antigravity). Its tool calls' relative paths are that directory's (app/turns/repos_turn.py settle).
    external_cwd: bool = False
    model_requests: bool = False  # sends model_request when the main task's first model call starts (after its setup)
    # The butler's tool budget (core/gates.py TOOL_BUDGETS): "hook" its own hooks remind and refuse (Claude Code's
    # PostToolUse and PreToolUse, backends/claude/hooks.py), "count" it refuses past the budget and the Bridge counts the
    # tool events for the reminder (agy's hooks.json, backends/agy/budget_hook.py), "" the Bridge's reminder alone
    # (app/clicks/interaction.py, W2-A).
    tool_budget: str = ""
    # The images it takes with the prompt, () for none: (one image's bytes, what the prompt and its base64 images may add
    # up to in one request), 0 for no limit the Bridge knows. An image over either is left out with a note (app/turns/runs.py).
    images: tuple = ()
    # The optional methods it has (core/gates.py PROVIDABLE); a reader never looks for one not named here.
    provides: frozenset = frozenset()

    def __init__(self, question_mode=gates.NONE, question_tool="", question_refusal=gates.CONTINUE, steer=gates.NONE,
                 steer_reads=False, system_rules="", retry=frozenset(), consult=False, read_only=False,
                 bridge_tools=False, native_fork=False, rewind=False, session_files=False, compaction=False,
                 ask_once=False, external_cwd=False, model_requests=False, tool_budget="", images=(),
                 provides=frozenset(), **old):
        unknown = set(old) - set(OLD_CAPABILITIES)
        if unknown:
            raise TypeError(f"HarnessCapabilities got unexpected keyword arguments {sorted(unknown)}")
        retry, provides = set(retry or ()), set(provides or ())
        if isinstance(tool_budget, bool):  # The old flag: the Harness refuses past the budget itself.
            tool_budget = gates.HOOK if old.get("nudges") else (gates.COUNT if tool_budget else "")
        elif "nudges" in old and old["nudges"]:
            tool_budget = gates.HOOK
        elif "nudges" in old and tool_budget == gates.HOOK:
            tool_budget = gates.COUNT
        if "questions" in old:
            question_mode = (question_mode if question_mode != gates.NONE else gates.LIVE) if old["questions"] else gates.NONE
        if "steering" in old:
            steer = (steer if steer != gates.NONE else gates.LIVE) if old["steering"] else gates.NONE
        if "system_instructions" in old or "system_refresh" in old:
            refresh = old.get("system_refresh", "" if system_rules in ("", gates.START) else system_rules)
            keeps = old.get("system_instructions", bool(system_rules))
            system_rules = (refresh or gates.START) if keeps else ""
        for name, code in _OLD_RETRY.items():
            if name in old:
                (retry.add if old[name] else retry.discard)(code)
        if "command_stop" in old:
            (provides.add if old["command_stop"] else provides.discard)(gates.STOP_COMMAND)
        if "collab" in old:
            consult = bool(old["collab"])
        if "image_bytes" in old or "image_frame" in old:
            size = old.get("image_bytes", images[0] if images else 0)
            frame = old.get("image_frame", images[1] if images else 0)
            images = (int(size), int(frame)) if (size or frame) else ()
        values = dict(question_mode=question_mode, question_tool=question_tool, question_refusal=question_refusal,
                      steer=steer, steer_reads=steer_reads, system_rules=system_rules, retry=frozenset(retry),
                      consult=consult, read_only=read_only, bridge_tools=bridge_tools, native_fork=native_fork,
                      rewind=rewind, session_files=session_files, compaction=compaction, ask_once=ask_once,
                      external_cwd=external_cwd, model_requests=model_requests, tool_budget=tool_budget,
                      images=tuple(images or ()), provides=frozenset(provides))
        bad = [name for name, allowed in (("question_mode", gates.QUESTION_MODES), ("steer", gates.STEER_MODES),
                                          ("question_refusal", gates.QUESTION_REFUSALS),
                                          ("system_rules", gates.SYSTEM_RULES), ("tool_budget", gates.TOOL_BUDGETS))
               if values[name] not in allowed]
        bad += ["retry"] if values["retry"] - set(gates.RETRIES) else []
        bad += ["provides"] if values["provides"] - set(gates.PROVIDABLE) else []
        bad += ["images"] if values["images"] and len(values["images"]) != 2 else []
        if bad:
            raise ValueError(f"HarnessCapabilities: no such value of {', '.join(bad)}")
        for name, value in values.items():
            object.__setattr__(self, name, value)

    # The names before the mode fields (OLD_CAPABILITIES), read-only for one release.
    @property
    def questions(self) -> bool:
        return self.question_mode != gates.NONE

    @property
    def steering(self) -> bool:
        return self.steer != gates.NONE

    @property
    def command_stop(self) -> bool:
        return gates.STOP_COMMAND in self.provides

    @property
    def system_instructions(self) -> bool:
        return bool(self.system_rules)

    @property
    def system_refresh(self) -> str:
        return "" if self.system_rules in ("", gates.START) else self.system_rules

    @property
    def rate_limit_retry(self) -> bool:
        return gates.RATE_LIMITED in self.retry

    @property
    def fault_retry(self) -> bool:
        return gates.SERVER_FAULT in self.retry

    @property
    def incomplete_retry(self) -> bool:
        return gates.INCOMPLETE in self.retry

    @property
    def collab(self) -> bool:
        return self.consult

    @property
    def nudges(self) -> bool:
        return self.tool_budget == gates.HOOK

    @property
    def image_bytes(self) -> int:
        return self.images[0] if self.images else 0

    @property
    def image_frame(self) -> int:
        return self.images[1] if self.images else 0


class AskFailed(Exception):
    """A question ``ask_once`` got no usable answer to: ``reason`` as the small model's log lines say it, one of
    core/assist.py's (a turn's code: authentication_error, quota_exhausted, rate_limited, server_fault, transport_error,
    model_unavailable, model_blocked, policy_refusal; or a question's own: not_signed_in, timeout, spawn_failed,
    exit_nonzero, bad_output, model_error, too_long), ``detail`` the CLI's own words as a card may show them
    (core/failure.py said_of), never the question's text."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


# What a turn may do, where its Harness can hold it to that (``HarnessCapabilities.read_only``): a context's
# ``options[TOOL_LIMIT]`` and its four levels, explained where they are kept with what each holds a turn to
# (core/tool_limits_map.py), and named here as well, where the app and the backends import them from.
TOOL_LIMIT, READ, PROXY, CONSULT, LEAD = (tool_limits_map.TOOL_LIMIT, tool_limits_map.READ, tool_limits_map.PROXY,
                                          tool_limits_map.CONSULT, tool_limits_map.LEAD)
# ctx.options key the rules' builder sets on the butler's and a lead's turn while it asks a backend for its prompt_notes.
COORDINATOR = "coordinator"
TOOL_NOTES = "tool_notes"  # With PROXY: the contact's notes directory, the one place its edit tools may write ('' none).
# A turn of a topic that keeps off this machine's repositories and files (its topic.json ``origin.local`` false; set by
# app/turns/runs.py from app/turns/home_turn.py ``external``, absent for every other turn): {"home": the home, "dir": the topic's outputs
# directory, made}. Claude Code leaves the home's own instruction files out (backends/claude/argv.py ``md_excludes``), Codex
# reads no project docs (backends/codex/appserver.py server_flags), Antigravity starts in ``dir`` where it can
# (core/home.py ``external_start``, ``HarnessCapabilities.external_cwd``).
EXTERNAL = "external"


def backend_capabilities(backend, ctx):
    method = getattr(backend, "capabilities", None)
    return method(ctx) if callable(method) else HarnessCapabilities()


# What a Harness process on a device cannot do (core/gates.py DEVICE_OFF and DEVICE_OFF_PROVIDES, where each is explained).
DEVICE_OFF = gates.DEVICE_OFF


def for_device(capabilities, ctx):
    """``capabilities`` as they are for ``ctx``: unchanged on this machine, and on a device (``ctx.device``) without
    ``DEVICE_OFF`` and its methods, so no card offers a 回退, a 下载 or a 压缩 there (every entry reads these flags)."""
    if not device_of(ctx):
        return capabilities
    return dataclasses.replace(capabilities, **{name: False for name in DEVICE_OFF},
                               provides=capabilities.provides - set(gates.DEVICE_OFF_PROVIDES))


def provides(backend, ctx, method) -> bool:
    """Whether ``backend`` declares the optional method ``method`` (core/gates.py PROVIDABLE) for a turn on ``ctx``."""
    return gates.provided(backend_capabilities(backend, ctx), method, device=gates.on_device(ctx))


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
    # automatic retry (app/turns/auto_retry.py); None for a turn that ended otherwise.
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
        before it starts (app/turns/runs.py); None to start it. A backend that knows such a case says so (backends/agy). A
        fourth item, a dict, adds its fields to the refused result's ``limit`` (agy's model ``group``)."""
        return None


class HarnessRegistry:
    def __init__(self):
        self._factories = {}

    def register(self, name, factory):
        """``factory`` (a backend class) under ``name``; another backend under a name taken is refused. The same class
        registering again (its module imported anew after its first import left sys.modules) takes the place."""
        found = self._factories.get(name)
        if found is not None and found is not factory and _origin(found) != _origin(factory):
            raise ValueError('Harness 已注册：' + name)
        self._factories[name] = factory

    def create(self, name):
        if name not in self._factories:
            raise ValueError('未知 Harness：' + name)
        return self._factories[name]()

    def names(self) -> tuple:
        """The Harnesses registered in this process (their backend modules imported), in the order they were."""
        return tuple(self._factories)


def _origin(factory) -> tuple:
    return getattr(factory, "__module__", None), getattr(factory, "__qualname__", None)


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
        """Optional: further constraints for the bridge rules, one bullet each. ``ctx.options[COORDINATOR]`` is set on the
        butler's and a lead's turn (app/turns/runs.py backend_notes): notes about a topic's own commands are not theirs."""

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
