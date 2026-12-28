"""统一子执行会话契约（core/subsession.py）：收敛多模型讨论室、话题内受邀子 Agent 与跨话题只读咨询的底层边界与不变量。

Pure immutable data contracts and pure policy helpers (standard library + core only):
- Execution boundaries: ``READONLY`` (council guests, cross-topic consult) vs ``WORKTREE`` (writable subagent boundary,
  compatible with current shared workdir execution and future isolated worktrees).
- Four cross-cutting invariants unified in one place:
  1. Permission boundary (``PermissionPolicy``, ``permission_for``, ``build_options``): TOOL_LIMIT enforcement, option
     scrubbing, and non-interactive question refusal.
  2. Budget and timeout limits (``BudgetLimits``, ``effective_timeout``, ``wrap_up_delay``): per-turn timeout, gateway
     timeout, wrap-up lead, queue/window limits, retries, and concurrency cap.
  3. Delivery ownership (``DeliveryOwnership``, ``make_turn_source``, ``verify_ownership``): sub-sessions never own
     direct owner-facing delivery; outputs flow back to a single owner topic via records or explicit ``turn_source``.
  4. Lifecycle stop and error normalization (``StopSignal``, ``ERROR_ZH``, ``RETRYABLE_END_REASONS``,
     ``normalize_end_reason``, ``human_error``, ``normalize_stop_source``, ``health_observation``).
"""
from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from pathlib import Path
import threading
from typing import Any

from covey.core import collab, turn_source
from covey.core.harness import CONSULT, READ, TOOL_LIMIT
from covey.core.jobs import STOP_SOURCES
from covey.core.model_health import FAILOVER_CODES

# Execution boundaries.
READONLY = "readonly"
WORKTREE = "worktree"
BOUNDARIES = frozenset({READONLY, WORKTREE})

# Sub-session entry kinds sharing this contract (no fourth execution path).
KIND_COUNCIL = "council"
KIND_INVITED = "invited"
KIND_COLLAB_ASK = "collab_ask"
SUBSESSION_KINDS = frozenset({KIND_COUNCIL, KIND_INVITED, KIND_COLLAB_ASK})

# Options scrubbed from a parent topic's BridgeContext before deriving a sub-session context.
DEFAULT_STRIP_OPTIONS = (
    TOOL_LIMIT,
    "mcp_config",
    "fork_session",
    "fork_at",
    "resume_at",
    "council_read_only",
)

# Turn sources managed under this contract (never stamps owner/relay/lead/wake/answer kinds).
SUBSESSION_TURN_SOURCES = frozenset({
    turn_source.ASK,
    turn_source.REPLY,
    turn_source.COUNCIL_SYNTH,
})

# Non-interactive question rejection messages per entry kind.
COUNCIL_QUESTION_REFUSAL = "当前在多模型讨论聊天室只读模式发言，无需弹窗提问，请直接给出你的观点。"
INVITED_QUESTION_REFUSAL = (
    "当前在后台子 Agent 模式运行，无法向用户弹窗提问；请直接结合代码与日志做最合理的工程判断并继续完成任务。"
)
COLLAB_QUESTION_REFUSAL = "当前处于跨话题只读咨询模式，不能向用户弹窗提问，请直接基于已有上下文给出结论与依据。"

# Unified error codes and Chinese copy shared across council guests and invited subagents.
ERROR_ZH: dict[str, str] = {
    "rate_limited": "上游限流已跳过",
    "quota_exhausted": "额度耗尽已跳过",
    "region_blocked": "地区受限已跳过",
    "authentication_error": "鉴权失败已跳过",
    "server_fault": "服务超时或故障已跳过",
    "timeout": "响应超时已跳过",
    "stopped": "已停止",
}
RETRYABLE_END_REASONS = frozenset({
    "timeout",
    "rate_limited",
    "quota_exhausted",
    "server_fault",
    "authentication_error",
    "region_blocked",
})


@dataclasses.dataclass(frozen=True)
class PermissionPolicy:
    """Permission invariant for a sub-session turn: execution boundary, TOOL_LIMIT, option scrub, and question gate."""

    boundary: str
    tool_limit: str = ""
    allow_questions: bool = False
    question_refusal_note: str = ""
    strip_options: tuple[str, ...] = DEFAULT_STRIP_OPTIONS

    def __post_init__(self) -> None:
        if self.boundary not in BOUNDARIES:
            raise ValueError(f"unknown subsession boundary: {self.boundary!r}")
        if self.boundary == READONLY and self.tool_limit not in (READ, CONSULT):
            raise ValueError(f"readonly subsession requires READ or CONSULT tool_limit, got {self.tool_limit!r}")
        if self.boundary == WORKTREE and self.tool_limit not in ("", READ, CONSULT):
            raise ValueError(f"invalid tool_limit for worktree subsession: {self.tool_limit!r}")


@dataclasses.dataclass(frozen=True)
class BudgetLimits:
    """Budget and time-cap invariants for a sub-session or batch."""

    timeout_seconds: int | float = 0
    gateway_timeout_seconds: int | float = 0
    wrap_up_lead_seconds: int | float = 0
    queue_timeout_seconds: int = 0
    window_seconds: int = 0
    max_retries: int = 0
    max_concurrency: int = 1


@dataclasses.dataclass(frozen=True)
class DeliveryOwnership:
    """Single-owner delivery invariant: sub-sessions never take over direct user delivery from ``owner_topic``."""

    owner_topic: str
    chat_id: str = ""
    turn_source_kind: str = ""
    direct_delivery: bool = False
    asserted_by: str = turn_source.PARTY_BRIDGE
    origin_message_id: str = ""
    collab_id: str = ""
    ask_id: str = ""

    def __post_init__(self) -> None:
        if self.turn_source_kind and self.turn_source_kind not in SUBSESSION_TURN_SOURCES:
            raise ValueError(f"unsupported subsession turn_source_kind: {self.turn_source_kind!r}")


@dataclasses.dataclass(frozen=True)
class SubSessionSpec:
    """Unified immutable dispatch specification for one sub-session turn."""

    session_key: str
    kind: str
    harness: str
    model: str
    effort: str
    workdir: Path | None
    run_dir: Path | None
    permission: PermissionPolicy
    budget: BudgetLimits
    ownership: DeliveryOwnership
    topic_id: str = ""

    def __post_init__(self) -> None:
        if self.kind not in SUBSESSION_KINDS:
            raise ValueError(f"unknown subsession kind: {self.kind!r}")


@dataclasses.dataclass(frozen=True)
class SubSessionOutcome:
    """Normalized terminal outcome of one sub-session turn."""

    ok: bool
    status: str
    text: str
    error_code: str = ""
    detail: str = ""
    session_id: str = ""


class StopSignal(threading.Event):
    """Stop event carrying an optional stop reason (e.g. ``stop`` vs ``decide``)."""

    def __init__(self) -> None:
        super().__init__()
        self.reason: str = ""

    def trigger(self, reason: str = "") -> None:
        self.reason = str(reason or "")
        self.set()


def trigger_stop(ev: threading.Event | None, reason: str = "") -> None:
    """Signal ``ev`` with ``reason`` when it is a :class:`StopSignal`, or set a plain ``threading.Event``."""
    if ev is None:
        return
    if isinstance(ev, StopSignal):
        ev.trigger(reason)
    else:
        ev.set()


def stop_reason(ev: threading.Event | None) -> str:
    """Return the recorded stop reason on ``ev`` ('' for plain events or unset signals)."""
    return str(getattr(ev, "reason", "") or "")


def permission_for(kind: str, boundary: str = "") -> PermissionPolicy:
    """Return the canonical :class:`PermissionPolicy` for ``kind`` (and optional explicit ``boundary`` check)."""
    if kind == KIND_COUNCIL:
        pol = PermissionPolicy(
            boundary=READONLY,
            tool_limit=READ,
            allow_questions=False,
            question_refusal_note=COUNCIL_QUESTION_REFUSAL,
        )
    elif kind == KIND_COLLAB_ASK:
        pol = PermissionPolicy(
            boundary=READONLY,
            tool_limit=CONSULT,
            allow_questions=False,
            question_refusal_note=COLLAB_QUESTION_REFUSAL,
        )
    elif kind == KIND_INVITED:
        pol = PermissionPolicy(
            boundary=WORKTREE,
            tool_limit="",
            allow_questions=False,
            question_refusal_note=INVITED_QUESTION_REFUSAL,
        )
    else:
        raise ValueError(f"unknown subsession kind: {kind!r}")
    if boundary and boundary != pol.boundary:
        raise ValueError(f"kind {kind!r} requires boundary {pol.boundary!r}, got {boundary!r}")
    return pol


def build_options(
    base_options: Mapping[str, Any] | None,
    policy: PermissionPolicy,
    harness: str,
    *,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive clean backend options satisfying ``policy`` for ``harness`` without mutating ``base_options``."""
    stripped = set(policy.strip_options)
    clean = {k: v for k, v in dict(base_options or {}).items() if k not in stripped}
    hname = str(harness or "").strip().lower()
    if policy.boundary == WORKTREE:
        opts = dict(clean)
        if policy.tool_limit:
            opts[TOOL_LIMIT] = policy.tool_limit
    elif policy.tool_limit == READ:
        if hname == "maso":
            opts = {**{k: v for k, v in clean.items() if k == "maso_port"}, TOOL_LIMIT: READ}
        elif hname == "codex":
            opts = {**clean, TOOL_LIMIT: READ, "sandbox": "read-only"}
        elif hname == "agy":
            opts = {**clean, TOOL_LIMIT: READ, "council_read_only": True}
        else:
            opts = {**clean, TOOL_LIMIT: READ}
    else:
        opts = {**clean, TOOL_LIMIT: CONSULT}
    if extra:
        opts.update(extra)
        # Re-assert the read-only tool limit so extra options can never silently downgrade it.
        if policy.boundary == READONLY:
            opts[TOOL_LIMIT] = policy.tool_limit
    return opts


def effective_timeout(base_timeout: int | float, budget: BudgetLimits) -> int | float:
    """Resolve effective turn timeout: respect ``budget.timeout_seconds`` as floor when positive."""
    cap = budget.timeout_seconds
    if cap <= 0:
        return base_timeout if base_timeout > 0 else 0
    if base_timeout > 0:
        return max(base_timeout, cap)
    return cap


def wrap_up_delay(effective_timeout_s: int | float, budget: BudgetLimits) -> int | float:
    """Seconds after start to send a wrap-up steer, or 0 when disabled."""
    if budget.wrap_up_lead_seconds <= 0:
        return 0
    delay = effective_timeout_s - budget.wrap_up_lead_seconds
    return delay if delay > 0 else 0


def collab_budget(queue_seconds: int = 0, window_seconds: int = 0, topic_ask: bool = False) -> BudgetLimits:
    """Canonical budget limits for cross-topic collaboration asks."""
    return BudgetLimits(
        queue_timeout_seconds=queue_seconds or collab.QUEUE_SECONDS,
        window_seconds=window_seconds or (collab.TOPIC_WINDOW_SECONDS if topic_ask else collab.WINDOW_SECONDS),
        max_retries=collab.RETRIES,
        max_concurrency=collab.HELPERS_NAMED,
    )


def verify_ownership(ownership: DeliveryOwnership) -> None:
    """Assert that ``ownership`` agrees with ``turn_source.BEHAVIOR`` when a ``turn_source_kind`` is set."""
    if not ownership.turn_source_kind:
        return
    beh = turn_source.BEHAVIOR.get(ownership.turn_source_kind)
    if beh is None:
        raise ValueError(f"unknown turn_source_kind: {ownership.turn_source_kind!r}")
    if ownership.turn_source_kind == turn_source.ASK and (not beh.read_only or beh.own_delivery):
        raise ValueError("collab_ask must remain read-only without direct own_delivery")
    if ownership.direct_delivery != beh.own_delivery:
        raise ValueError(
            f"ownership direct_delivery={ownership.direct_delivery} disagrees with "
            f"{ownership.turn_source_kind!r} own_delivery={beh.own_delivery}"
        )


def make_turn_source(ownership: DeliveryOwnership) -> dict[str, Any]:
    """Build the Bridge ``turn_source`` payload for ``ownership`` after verifying delivery invariants."""
    verify_ownership(ownership)
    if not ownership.turn_source_kind:
        raise ValueError("make_turn_source requires a non-empty turn_source_kind")
    origin: dict[str, str] = {}
    if ownership.owner_topic:
        origin["topic"] = ownership.owner_topic
    if ownership.chat_id:
        origin["chat"] = ownership.chat_id
    if ownership.origin_message_id and ownership.asserted_by == turn_source.PARTY_OWNER:
        origin["message_id"] = ownership.origin_message_id
    return turn_source.make(
        ownership.turn_source_kind,
        asserted_by=ownership.asserted_by,
        origin=origin,
        collab=ownership.collab_id,
        ask=ownership.ask_id,
    )


def normalize_end_reason(code: str, status: str = "") -> str:
    """Normalize a failed sub-session's error code into the canonical contract vocabulary."""
    raw = str(code or "").strip()
    if raw in RETRYABLE_END_REASONS:
        return raw
    if status == "timed_out" or raw.endswith("_timeout"):
        return "timeout"
    return "error"


def human_error(code: str, detail: str = "") -> str:
    """Map a sub-session error code/detail to concise Chinese copy."""
    if code in ERROR_ZH:
        return ERROR_ZH[code]
    if detail:
        return detail[:120] if len(detail) > 120 else detail
    if code and code not in ("error", "root_failed", "unknown"):
        return code[:120] if len(code) > 120 else code
    return "未能返回结果"


def normalize_stop_source(by: str, default: str = "card") -> str:
    """Clamp a stop requester into ``core/jobs.py STOP_SOURCES``."""
    return by if by in STOP_SOURCES else default


def health_observation(ok: bool, error_code: str = "") -> tuple[bool, bool]:
    """Return ``(should_observe, cooldown)`` for ``core/model_health.observe``."""
    if ok:
        return True, False
    if error_code in FAILOVER_CODES:
        return True, True
    return False, False
