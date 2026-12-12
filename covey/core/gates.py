"""What a topic may do on its Harness: one table from each feature to what it needs of the Harness and of the place the
turn runs (``FEATURES``), and the one way every reader asks it (``actions``, ``allows``).

A Harness says what it can in its capabilities (core/harness.py HarnessCapabilities: its mode fields, and ``provides``,
the optional backend methods it has); a feature here says what it needs of them. The task card's buttons, the 设置 card's
能做什么 (app/panels/about_panel.py), the app's checks before a turn, a click or a switch, and the scenario matrix's
tests (tests/test_harness_scenarios.py) all read this table, so a feature a Harness cannot do is offered nowhere and one it
can is offered everywhere. The web's ``actions`` field is the same list (docs/web.md).

Standard library only, and no import of the rest of Covey: core/harness.py imports it, and an isolated interpreter may
import it with nothing else (core/roster.py keeps its own copy of QUESTION_MODES, as an extension's isolated interpreter
imports roster).
"""
from __future__ import annotations

import dataclasses

# The mode fields' values (HarnessCapabilities).
NONE = "none"
LIVE, PAUSED, QUEUED = "live", "paused", "queued"
# question_mode: "live" keeps the turn open while a native question waits for its answer (Claude Code), "paused"
# interrupts it and resumes it with the answer (Codex), "none": a question goes in the checkpoint, its card after the turn.
QUESTION_MODES = (NONE, LIVE, PAUSED)
# question_refusal: a native question refused with a reason lets the turn go on ("continue"), or ends the run ("ends_run").
CONTINUE, ENDS_RUN = "continue", "ends_run"
QUESTION_REFUSALS = (CONTINUE, ENDS_RUN)
# steer: "live" takes a supplement into the running turn (Claude Code's stdin, Codex's turn/steer),
# "queued" holds it until the running process stops and goes on with it (Antigravity: SIGINT once its step ends), "none"
# takes none while a turn runs (the next turn takes the words).
STEER_MODES = (NONE, QUEUED, LIVE)
# system_rules: where the bridge rules go at the system level and how a session keeps them (app/memory/rules_sent.py):
# "" not at all (in the turn's message), "start" kept from the session's start (Codex's developerInstructions), "turn" read
# again at every turn (agy's GEMINI.md, dsh's personaSuffix), "compaction" kept from the session's first invocation
# until a compaction renders them again (Claude Code's --append-system-prompt).
START, TURN, COMPACTION = "start", "turn", "compaction"
SYSTEM_RULES = ("", START, TURN, COMPACTION)
# retry: the failures a turn with no reply is retried after by itself (app/turns/auto_retry.py): its Harness tells a rate
# limit (rate_limited), a passing server fault (server_fault: 529, 5xx, a dropped connection) from other failures, and a
# turn ended incomplete (settle_timeout) is continued once.
RATE_LIMITED, SERVER_FAULT, INCOMPLETE = "rate_limited", "server_fault", "incomplete"
RETRIES = (RATE_LIMITED, SERVER_FAULT, INCOMPLETE)
# tool_budget: the butler's tool budget (COVEY_BUTLER_TOOL_BUDGET): "hook" its own hooks remind the butler and refuse
# past the budget (Claude Code's PostToolUse and PreToolUse), "count" it refuses past the budget and the Bridge counts the
# tool events for the reminder (agy's hooks.json), "" the Bridge's reminder alone.
HOOK, COUNT = "hook", "count"
TOOL_BUDGETS = ("", HOOK, COUNT)

# The optional backend methods a Harness declares it has (HarnessCapabilities.provides); a reader never looks for one it
# did not declare. ``stop_command`` is its run handle's (RunHandle), the others the backend's.
HANDOFF_SUMMARY = "handoff_summary"  # A summary of the session a topic leaves on 换配置 (app/launch/switch_handoff.py).
SESSION_DIGEST = "session_digest"  # What a session did, read off this machine's files, for a 协作 ask without a fork.
SUBAGENT_REPORT = "subagent_report"  # What each subagent of a turn delivered (app/turns/subagent_recovery.py).
FORK_AT = "fork_at"  # A fork of a session at one of its turns (``rewind_point``, ``resume_at``): a 协作 ask's fork.
STOP_COMMAND = "stop_command"  # The run handle stops the command its model waits on (app/steer/steer_interrupt.py).
POLICY_SIGNALS = "policy_signals"  # Explicit upstream safety refusals the Bridge reads (app/turns/policy_guard.py).
QUOTA_REFINE = "quota_refine"  # A spent quota told by the account's quota snapshot (app/turns/quota_failure.py).
COMPACT_SESSION = "compact_session"  # Compacts a session on its own, with no turn (app/butler/idle_compaction.py).
# The Bridge's own one-shot of its CLI answers a background question (app/butler/track_judge.py ``claude_once``, inside the
# backend's ``one_shot``): Claude Code's, the 辅助模型 of a Harness without ``ask_once``.
ONE_SHOT = "one_shot"
# Several accounts with their quotas (``backend.account_pool()``: Antigravity's Google accounts, app/account_pools.py).
ACCOUNT_POOL = "account_pool"
# Says before a background question is sent whether its sign-in or its quota lets it run (``backend.ask_ready(state)``,
# app/assist.py ready).
ASK_READY = "ask_ready"
# Its sign-in's own limits, read with no turn, as a quota source (``backend.quota_source(command)``: Codex's
# account/rateLimits/read, app/account_pools.py ``sources``).
QUOTA_SOURCE = "quota_source"
PROVIDABLE = (HANDOFF_SUMMARY, SESSION_DIGEST, SUBAGENT_REPORT, FORK_AT, STOP_COMMAND, POLICY_SIGNALS, QUOTA_REFINE,
              COMPACT_SESSION, ONE_SHOT, ACCOUNT_POOL, ASK_READY, QUOTA_SOURCE)

# What a Harness process on another machine (a device, core/devices.py) cannot do: each reads files of this machine (the
# session store, the request log, the file snapshots), none of which exist there. bridge_tools: the butler's tools are a
# process on this machine, its state directory too. consult: no device ran C8, and its session store is the device's
# (app/collab/collab_checks.py refuses a topic on a device). ask_once: its private home and directory are this machine's.
# stop_command: the commands are the device's processes; subagent_report, fork_at, session_digest, compact_session read or
# write the session's files, which are the device's; quota_source reads this machine's sign-in.
DEVICE_OFF = ("native_fork", "compaction", "session_files", "rewind", "bridge_tools", "consult", "ask_once")
DEVICE_OFF_PROVIDES = (STOP_COMMAND, SUBAGENT_REPORT, FORK_AT, SESSION_DIGEST, COMPACT_SESSION, QUOTA_SOURCE)


@dataclasses.dataclass(frozen=True)
class Gate:
    """One feature: its name as the owner reads it, the capabilities it needs (a field's name: that field is on; a
    (field, value) pair: the field is that value, or a set field has it), and the backend methods (``provides``)."""

    title: str
    needs: tuple = ()
    provides: tuple = ()


# The feature keys (the web's ``actions`` and the cards name them so).
STEER, QUESTIONS, REWIND, COMPACT, FORK, CONSULT, BUTLER, LEAD, READ_ONLY = (
    "steer", "questions", "rewind", "compact", "fork", "consult", "butler", "lead", "read_only")
HANDOFF, SUBAGENTS, ASK_ONCE, IMAGES, STOP_COMMANDS, POLICY, QUOTA = (
    "handoff", "subagents", "ask_once", "images", "stop_commands", "policy", "quota")
RETRY_RATE, RETRY_FAULT, RETRY_INCOMPLETE = "retry_rate_limited", "retry_server_fault", "retry_incomplete"

FEATURES = {
    STEER: Gate("执行中补充", ("steer",)),
    QUESTIONS: Gate("执行中提问", ("question_mode",)),
    REWIND: Gate("回退一步", ("rewind", "session_files")),
    COMPACT: Gate("压缩上下文", ("compaction",)),
    FORK: Gate("原样分叉", ("native_fork",)),
    CONSULT: Gate("被问（协作）", ("consult",)),
    BUTLER: Gate("当管家", ("bridge_tools",)),
    LEAD: Gate("当负责人", ("bridge_tools",)),
    READ_ONLY: Gate("只读的一轮", ("read_only",)),
    HANDOFF: Gate("换配置带摘要", (), (HANDOFF_SUMMARY,)),
    SUBAGENTS: Gate("子 Agent 恢复", ("session_files",), (SUBAGENT_REPORT,)),
    ASK_ONCE: Gate("后台一问一答", ("ask_once",)),
    IMAGES: Gate("看图片", ("images",)),
    STOP_COMMANDS: Gate("补充时停掉在等的命令", ("steer",), (STOP_COMMAND,)),
    POLICY: Gate("识别安全拒绝", (), (POLICY_SIGNALS,)),
    QUOTA: Gate("按额度快照说明失败", (), (QUOTA_REFINE,)),
    RETRY_RATE: Gate("限流后自动重试", (("retry", RATE_LIMITED),)),
    RETRY_FAULT: Gate("服务端故障后自动重试", (("retry", SERVER_FAULT),)),
    RETRY_INCOMPLETE: Gate("没收尾时自动接着做", (("retry", INCOMPLETE),)),
}
# A failure code's automatic retry (app/turns/auto_retry.py) and the feature that allows it.
RETRY_FEATURES = {RATE_LIMITED: RETRY_RATE, SERVER_FAULT: RETRY_FAULT, INCOMPLETE: RETRY_INCOMPLETE}


def on_device(ctx) -> bool:
    """Whether ``ctx`` (a BridgeContext, or None) is a turn on another machine: its ``device`` a device's alias, as
    core/process.py device_of reads it (a context without the field, or with no string there, is this machine)."""
    value = getattr(ctx, "device", "") if ctx is not None else ""
    return isinstance(value, str) and bool(value.strip())


def _old_images(caps):
    size, frame = getattr(caps, "image_bytes", 0) or 0, getattr(caps, "image_frame", 0) or 0
    return (size, frame) if (size or frame) else ()


def _old_budget(caps):
    if getattr(caps, "nudges", False) is True:
        return HOOK
    return COUNT if getattr(caps, "tool_budget", False) is True else ""


# The mode fields of capabilities in the shape before them (the old names: core/harness.py OLD_CAPABILITIES), as an
# object that has only those (an extension's own, a job's from an older release) reads them.
OLD_SHAPE = {
    "question_mode": lambda caps: LIVE if getattr(caps, "questions", False) else NONE,
    "steer": lambda caps: LIVE if getattr(caps, "steering", False) else NONE,
    "consult": lambda caps: bool(getattr(caps, "collab", False)),
    "system_rules": lambda caps: ((getattr(caps, "system_refresh", "") or START)
                                  if getattr(caps, "system_instructions", False) else ""),
    "retry": lambda caps: frozenset(code for name, code in (("rate_limit_retry", RATE_LIMITED),
                                                            ("fault_retry", SERVER_FAULT),
                                                            ("incomplete_retry", INCOMPLETE))
                                    if getattr(caps, name, False)),
    "images": _old_images,
    "provides": lambda caps: frozenset({STOP_COMMAND}) if getattr(caps, "command_stop", False) else frozenset(),
}


def _value(caps, name):
    """``caps``' field ``name``, read in the shape before the mode fields where it has no such field (OLD_SHAPE)."""
    if caps is None:
        return None
    if hasattr(caps, name):
        return getattr(caps, name)
    old = OLD_SHAPE.get(name)
    return old(caps) if old is not None else None


def value(caps, name):
    """``caps``' mode field ``name`` in either shape (OLD_SHAPE); the butler's tool budget of an old shape is its two flags
    (``nudges``, ``tool_budget``) as one mode."""
    if name == "tool_budget" and caps is not None and isinstance(getattr(caps, "tool_budget", ""), bool):
        return _old_budget(caps)
    return _value(caps, name)


def _is_on(value) -> bool:
    if isinstance(value, str):
        return value not in ("", NONE)
    if isinstance(value, tuple) and not value:
        return False
    return bool(value) if not isinstance(value, tuple) else True


def has(caps, term, *, device=False) -> bool:
    """Whether ``caps`` meet one need of a Gate (a field's name, or a (field, value) pair), off on a device for the
    fields of DEVICE_OFF."""
    name, wanted = (term, None) if isinstance(term, str) else term
    if device and name in DEVICE_OFF:
        return False
    value = _value(caps, name)
    if wanted is None:
        return _is_on(value)
    if isinstance(value, (frozenset, set, tuple, list)):
        return wanted in value
    return value == wanted


def provided(caps, method, *, device=False) -> bool:
    """Whether ``caps`` declare the optional backend method ``method`` (one of PROVIDABLE), off on a device for
    DEVICE_OFF_PROVIDES."""
    if device and method in DEVICE_OFF_PROVIDES:
        return False
    found = _value(caps, "provides")
    return isinstance(found, (frozenset, set, tuple, list)) and method in found


def allows(caps, feature, ctx=None) -> bool:
    """Whether a turn on ``ctx`` (None: this machine) whose Harness has ``caps`` can do ``feature`` (a FEATURES key)."""
    gate = FEATURES[feature]
    device = on_device(ctx)
    return (all(has(caps, term, device=device) for term in gate.needs)
            and all(provided(caps, method, device=device) for method in gate.provides))


def actions(caps, ctx=None) -> tuple:
    """The FEATURES keys a turn on ``ctx`` whose Harness has ``caps`` can do, in the table's order: what the cards
    offer, what 能做什么 lists and what the web's ``actions`` field carries."""
    return tuple(feature for feature in FEATURES if allows(caps, feature, ctx))


def retries(caps, code, ctx=None) -> bool:
    """Whether a turn that failed with ``code`` (one of RETRIES) is retried by itself on this Harness."""
    feature = RETRY_FEATURES.get(code)
    return feature is not None and allows(caps, feature, ctx)


def refusal_ends_run(caps, spec=None) -> bool:
    """Whether refusing a native question with a reason ends the run on this Harness (``question_refusal`` "ends_run": an extension's Harness may),
    rather than letting the turn go on; ``spec``: its HarnessSpec, whose ``refuses_questions`` False said the same before
    ``question_refusal`` (an extension's Harness of an older release says it there)."""
    return value(caps, "question_refusal") == ENDS_RUN or getattr(spec, "refuses_questions", True) is False


def titles(features) -> list:
    """The owner's names of ``features`` (FEATURES keys), in the order given."""
    return [FEATURES[feature].title for feature in features if feature in FEATURES]
