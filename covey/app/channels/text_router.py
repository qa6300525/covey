"""Plain-text inbound router: numbered answers, 10-minute late-answer guard, oa_ approval tokens, and short commands."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hmac
import re
import secrets
import threading
import time
from typing import Any, Literal

from covey.app.answers import AnswerBy, MESSAGE
from covey.core import ask_kinds
from covey.core.channels import CanonicalInboundEvent, OptionMatch, match_option_answer
from covey.core.turn_source import PARTY_OWNER

OWNER_TOKEN_PREFIX = "oa_"
APPROVAL_TOKEN_TTL_SECONDS = 600.0
LATE_ANSWER_WINDOW_SECONDS = 600.0
LATE_ANSWER_MAX_CHARS = 16
NON_OWNER_NOTICE_COOLDOWN_SECONDS = 600.0

_STOP_RE = re.compile(r"^(?:/stop|/停止|/停|停止)(?:\s+(T\d+))?$", re.IGNORECASE)
_RETRY_RE = re.compile(r"^重试\s+(T\d+)$", re.IGNORECASE)
_REASON_RE = re.compile(r"^看原因\s+(T\d+)$", re.IGNORECASE)
_STOP_RETRY_RE = re.compile(r"^停重试\s+#?([A-Za-z0-9_-]+)$")
_OWNER_SEND_CONFIRM_RE = re.compile(r"^发送\s+#?([A-Za-z0-9_-]+)$")
_OWNER_SEND_CANCEL_RE = re.compile(r"^取消\s+#?([A-Za-z0-9_-]+)$")
_TOPIC_SLASH_RE = re.compile(r"^/t\s+(T\d+)\s+(.+)$", re.IGNORECASE | re.DOTALL)
_TOPIC_COLON_RE = re.compile(r"^(T\d+)\s*[:：]\s*(.+)$", re.IGNORECASE | re.DOTALL)
_QUOTED_TOPIC_RE = re.compile(r"(?:\[(T\d+)\]|【(T\d+)(?:\s|】))", re.IGNORECASE)
_AGENT_CMD_RE = re.compile(r"^/agent(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)
_HIGH_RISK_APPROVE_WITH_CODE_RE = re.compile(r"^(?:同意|批准|确认|approve|confirm)\s+([A-Za-z0-9_-]+)$", re.IGNORECASE)
_HIGH_RISK_APPROVE_NUM_RE = re.compile(r"^(?:1|①)\s*(?:同意|批准|确认|approve|confirm)$", re.IGNORECASE)

DEFAULT_AGENT_PREFIX = "/agent"
AGENT_SIGNATURE = "— 🤖 Covey"
ZERO_WIDTH_JOIN = "\u2060"
_INVISIBLE_CHARS = " \t\r\n\u200b\u200c\u200d\ufeff\u00a0"
_RESERVED_PREFIXES = frozenset({"/stop", "/停止", "/停", "/t", "/p"})


def normalize_agent_prefix(raw: Any) -> str:
    """Normalize a custom direct-answer command prefix; fall back to ``/agent`` if blank or conflicting."""
    text = str(raw or "").strip(_INVISIBLE_CHARS)
    if not text or len(text) > 32 or any(ch.isspace() for ch in text):
        return DEFAULT_AGENT_PREFIX
    if text.lower() in _RESERVED_PREFIXES:
        return DEFAULT_AGENT_PREFIX
    return text


def extract_agent_command(text: str, prefix: str = DEFAULT_AGENT_PREFIX) -> str | None:
    """Return the stripped request body after a leading ``prefix`` word boundary, or ``None`` if not matched."""
    if not isinstance(text, str):
        return None
    norm_prefix = normalize_agent_prefix(prefix)
    cleaned = text.lstrip(_INVISIBLE_CHARS)
    if not cleaned:
        return None
    pattern = re.compile(r"^" + re.escape(norm_prefix) + r"(?=$|[" + _INVISIBLE_CHARS + r"])", re.IGNORECASE)
    match = pattern.match(cleaned)
    if match is None:
        return None
    return cleaned[match.end():].strip(_INVISIBLE_CHARS)


def parse_model_binding(raw: Any) -> tuple[str, str, str]:
    """Parse a 4-level model binding dict ``{harness, provider, model, effort}`` or legacy ``harness:model`` string."""
    if isinstance(raw, Mapping):
        harness = str(raw.get("harness") or "").strip()
        provider = str(raw.get("provider") or "").strip()
        model = str(raw.get("model") or "").strip()
        effort = str(raw.get("effort") or "").strip()
        if provider and model and "/" not in model and provider not in ("official", "default", "自带"):
            model = f"{provider}/{model}"
        return harness, model, effort
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return "", "", ""
        if ":" in text:
            harness, _, rest = text.partition(":")
            return harness.strip(), rest.strip(), ""
        return "", text, ""
    return "", "", ""


def format_agent_reply(
    text: str,
    *,
    prefix: str = DEFAULT_AGENT_PREFIX,
    signature: str = AGENT_SIGNATURE,
    append_signature: bool = True,
) -> str:
    """Guard an outbound ``/agent`` reply against self-trigger recursion and append the attribution footer once."""
    body = str(text or "").strip()
    if not body:
        return ""
    if extract_agent_command(body, prefix) is not None and not body.startswith(ZERO_WIDTH_JOIN):
        body = ZERO_WIDTH_JOIN + body
    sig = str(signature or "").strip()
    if append_signature and sig and not body.rstrip().endswith(sig):
        body = f"{body}\n\n{sig}"
    return body


@dataclass(frozen=True)
class OwnerApprovalToken:
    """In-memory, single-use approval token minted only on real external owner inbound events."""

    token: str
    channel: str
    actor_id: str
    message_id: str
    expires_at: float


@dataclass(frozen=True)
class PendingPrompt:
    """Active durable question or high-risk confirmation waiting for a plain-text owner reply."""

    question_token: str
    question: Mapping[str, Any]
    topic_id: str = ""
    topic_label: str = ""
    approval_code: str = ""
    created_at: float = 0.0
    question_index: int = 0
    total_questions: int = 1
    all_questions: tuple[Mapping[str, Any], ...] = ()
    collected_fields: tuple[tuple[str, Any], ...] = ()
    chat_scope_id: str = ""

    @property
    def is_high_risk(self) -> bool:
        return ask_kinds.question_kind(self.question) in ask_kinds.HIGH_RISK


@dataclass(frozen=True)
class _ClosedPrompt:
    question_token: str
    closed_at: float
    option_count: int


RouteAction = Literal[
    "answer_question",
    "approve_high_risk",
    "reject_high_risk",
    "answer_clarify",
    "answer_free_text",
    "late_answer",
    "stop",
    "retry",
    "show_reason",
    "stop_retry",
    "owner_send_confirm",
    "owner_send_cancel",
    "topic_message",
    "agent_command",
    "butler",
    "ignored",
]


@dataclass(frozen=True)
class RouteDecision:
    """Deterministic routing outcome produced by ``TextInteractionRouter.route``."""

    action: RouteAction
    text: str = ""
    topic_label: str = ""
    topic_id: str = ""
    question_token: str = ""
    job_id: str = ""
    draft_id: str = ""
    answer_by: AnswerBy | None = None
    answer_fields: tuple[tuple[str, Any], ...] = ()
    option_match: OptionMatch | None = None
    owner_action_token: str = ""
    reply_text: str = ""
    agent_prefix: str = ""
    default_model: Any = ""


class TextInteractionRouter:
    """Plain-text inbound state machine for numbered answers, high-risk approvals, and short commands."""

    def __init__(
        self,
        approval_ttl_seconds: float = APPROVAL_TOKEN_TTL_SECONDS,
        late_answer_window_seconds: float = LATE_ANSWER_WINDOW_SECONDS,
        agent_prefix: str = DEFAULT_AGENT_PREFIX,
    ) -> None:
        self.approval_ttl_seconds = float(approval_ttl_seconds)
        self.late_answer_window_seconds = float(late_answer_window_seconds)
        self.agent_prefix = normalize_agent_prefix(agent_prefix)
        self._lock = threading.RLock()
        self._tokens: dict[str, OwnerApprovalToken] = {}
        self._pending: dict[tuple[str, str], PendingPrompt] = {}
        self._closed: dict[tuple[str, str], _ClosedPrompt] = {}
        self._non_owner_noticed: dict[tuple[str, str], float] = {}
        self._channel_config: dict[str, dict[str, Any]] = {}

    def set_channel_config(
        self,
        channel: str,
        agent_prefix: str | None = None,
        default_model: Any = None,
    ) -> None:
        """Register per-channel direct-answer prefix and default model override (e.g. from plugin config)."""
        slug = str(channel or "").strip()
        if not slug:
            return
        with self._lock:
            cur = dict(self._channel_config.get(slug) or {})
            if agent_prefix is not None:
                cur["agent_prefix"] = normalize_agent_prefix(agent_prefix)
            if default_model is not None:
                cur["default_model"] = default_model
            self._channel_config[slug] = cur

    def channel_agent_prefix(self, channel: str) -> str:
        """Effective direct-answer command prefix for ``channel``."""
        slug = str(channel or "").strip()
        with self._lock:
            cfg = self._channel_config.get(slug) or {}
        return normalize_agent_prefix(cfg.get("agent_prefix") or self.agent_prefix)

    def channel_default_model(self, channel: str) -> Any:
        """Configured default model binding (string or 4-level dict) for ``channel``, or ``''``."""
        slug = str(channel or "").strip()
        with self._lock:
            cfg = self._channel_config.get(slug) or {}
        return cfg.get("default_model", "")

    def _prune_expired(self, now: float) -> None:
        expired_tokens = [tok for tok, item in self._tokens.items() if now > item.expires_at]
        for tok in expired_tokens:
            self._tokens.pop(tok, None)
        expired_closed = [
            key for key, item in self._closed.items()
            if now - item.closed_at > self.late_answer_window_seconds
        ]
        for key in expired_closed:
            self._closed.pop(key, None)

    def issue_owner_token(self, event: CanonicalInboundEvent) -> str:
        """Mint a single-use in-memory ``oa_<24hex>`` token bound to a real owner inbound message."""
        if not event.is_owner:
            raise PermissionError("owner approval token requires an authenticated owner event")
        channel = str(event.channel or "").strip()
        actor_id = str(event.actor_id or "").strip()
        message_id = str(event.message_id or "").strip()
        if not (channel and actor_id and message_id):
            raise ValueError("owner approval token requires channel, actor_id, and message_id")
        now = time.monotonic()
        token = f"{OWNER_TOKEN_PREFIX}{secrets.token_hex(12)}"
        record = OwnerApprovalToken(
            token=token,
            channel=channel,
            actor_id=actor_id,
            message_id=message_id,
            expires_at=now + self.approval_ttl_seconds,
        )
        with self._lock:
            self._prune_expired(now)
            self._tokens[token] = record
        return token

    def consume_owner_token(
        self,
        token: str,
        *,
        channel: str,
        actor_id: str,
        message_id: str,
    ) -> bool:
        """Validate and burn a single-use ``oa_`` token; returns True only on exact unexpired match."""
        raw = str(token or "").strip()
        if not raw.startswith(OWNER_TOKEN_PREFIX):
            return False
        now = time.monotonic()
        with self._lock:
            self._prune_expired(now)
            record = self._tokens.get(raw)
            if record is None or now > record.expires_at:
                self._tokens.pop(raw, None)
                return False
            matched = (
                hmac.compare_digest(record.channel, str(channel or ""))
                and hmac.compare_digest(record.actor_id, str(actor_id or ""))
                and hmac.compare_digest(record.message_id, str(message_id or ""))
            )
            if not matched:
                return False
            self._tokens.pop(raw, None)
            return True

    def register_pending_question(
        self,
        channel: str,
        chat_id: str,
        *,
        question_token: str,
        question: Mapping[str, Any],
        topic_id: str = "",
        topic_label: str = "",
        approval_code: str = "",
        questions: Sequence[Mapping[str, Any]] = (),
        question_index: int = 0,
        chat_scope_id: str = "",
    ) -> None:
        """Track the active question awaiting a plain-text reply in ``(channel, chat_id)``."""
        key = (str(channel or ""), str(chat_id or ""))
        all_qs = tuple(dict(q) for q in questions if isinstance(q, Mapping)) if questions else (dict(question),)
        idx = max(0, min(int(question_index), len(all_qs) - 1))
        with self._lock:
            self._pending[key] = PendingPrompt(
                question_token=str(question_token or ""),
                question=dict(all_qs[idx]),
                topic_id=str(topic_id or ""),
                topic_label=str(topic_label or ""),
                approval_code=str(approval_code or ""),
                created_at=time.monotonic(),
                question_index=idx,
                total_questions=len(all_qs),
                all_questions=all_qs,
                collected_fields=(),
                chat_scope_id=str(chat_scope_id or ""),
            )

    def advance_pending_question(
        self,
        channel: str,
        chat_id: str,
        question_token: str,
        step_fields: Sequence[tuple[str, Any]],
    ) -> tuple[PendingPrompt | None, dict[str, Any]]:
        """Record one answered question in a sequential prompt, advancing to the next or returning final fields."""
        key = (str(channel or ""), str(chat_id or ""))
        with self._lock:
            current = self._pending.get(key)
            if current is None or (question_token and current.question_token != question_token):
                return None, dict(step_fields)
            merged = (*current.collected_fields, *step_fields)
            next_idx = current.question_index + 1
            if next_idx < current.total_questions and next_idx < len(current.all_questions):
                nxt = PendingPrompt(
                    question_token=current.question_token,
                    question=dict(current.all_questions[next_idx]),
                    topic_id=current.topic_id,
                    topic_label=current.topic_label,
                    approval_code=current.approval_code,
                    created_at=time.monotonic(),
                    question_index=next_idx,
                    total_questions=current.total_questions,
                    all_questions=current.all_questions,
                    collected_fields=merged,
                    chat_scope_id=current.chat_scope_id,
                )
                self._pending[key] = nxt
                return nxt, {}
            self._pending.pop(key, None)
            self._closed[key] = _ClosedPrompt(
                question_token=current.question_token,
                closed_at=time.monotonic(),
                option_count=len(current.question.get("options") or ()),
            )
            return None, dict(merged)

    def mark_question_closed_everywhere(self, question_token: str) -> None:
        """Close any pending prompt matching ``question_token`` across all plain-text channels."""
        tok = str(question_token or "").strip()
        if not tok:
            return
        now = time.monotonic()
        with self._lock:
            self._prune_expired(now)
            matched = [(key, item) for key, item in self._pending.items() if item.question_token == tok]
            for key, item in matched:
                self._pending.pop(key, None)
                self._closed[key] = _ClosedPrompt(
                    question_token=tok,
                    closed_at=now,
                    option_count=len(item.question.get("options") or ()),
                )

    def clear_channel(self, channel: str) -> int:
        """Invalidate all pending prompts and ``oa_`` tokens belonging to ``channel`` (e.g. on auth expiry)."""
        cid = str(channel or "").strip()
        if not cid:
            return 0
        with self._lock:
            pending_keys = [key for key in self._pending if key[0] == cid]
            for key in pending_keys:
                self._pending.pop(key, None)
            tok_keys = [tok for tok, rec in self._tokens.items() if rec.channel == cid]
            for tok in tok_keys:
                self._tokens.pop(tok, None)
            return len(pending_keys)

    def allow_non_owner_notice(self, channel: str, actor_id: str) -> bool:
        """Rate-limit polite stranger refusal replies to once every 10 minutes per ``(channel, actor_id)``."""
        key = (str(channel or "").strip(), str(actor_id or "").strip())
        if not key[0] or not key[1]:
            return False
        now = time.monotonic()
        with self._lock:
            last = self._non_owner_noticed.get(key)
            if last is not None and now - last < NON_OWNER_NOTICE_COOLDOWN_SECONDS:
                return False
            self._non_owner_noticed[key] = now
            return True

    def mark_question_closed(
        self,
        channel: str,
        chat_id: str,
        question_token: str = "",
        *,
        option_count: int = 0,
    ) -> None:
        """Close the active question on ``(channel, chat_id)`` and arm the 10-minute late-answer guard."""
        key = (str(channel or ""), str(chat_id or ""))
        now = time.monotonic()
        with self._lock:
            self._prune_expired(now)
            current = self._pending.get(key)
            if current is not None and (not question_token or current.question_token == question_token):
                self._pending.pop(key, None)
                if option_count <= 0:
                    option_count = len(current.question.get("options") or ())
                closed_token = current.question_token
            else:
                closed_token = str(question_token or "")
            self._closed[key] = _ClosedPrompt(
                question_token=closed_token,
                closed_at=now,
                option_count=max(0, int(option_count)),
            )

    def pending_for(self, channel: str, chat_id: str) -> PendingPrompt | None:
        with self._lock:
            return self._pending.get((str(channel or ""), str(chat_id or "")))

    def _is_late_short_reply(self, text: str, closed: _ClosedPrompt) -> bool:
        """Short numeric or yes/no reply after a recently closed question; never swallows free sentences."""
        stripped = text.strip()
        if not stripped or len(stripped) > LATE_ANSWER_MAX_CHARS or "\n" in stripped:
            return False
        fake_options = [f"opt-{i}" for i in range(max(closed.option_count, 5))]
        matched = match_option_answer(stripped, fake_options, multiple=True)
        return matched.kind in ("option", "yes", "no")

    def _route_high_risk(
        self,
        event: CanonicalInboundEvent,
        prompt: PendingPrompt,
        text: str,
        answer_by: AnswerBy,
    ) -> RouteDecision:
        """Enforce strict explicit approval for high-risk prompts; free text never grants approval."""
        options = prompt.question.get("options") or ()
        bare_match = match_option_answer(text, (), multiple=False)
        match = match_option_answer(text, options, multiple=False)

        if bare_match.kind == "no" or match.kind == "no":
            return RouteDecision(
                action="reject_high_risk",
                text=text,
                topic_id=prompt.topic_id,
                topic_label=prompt.topic_label,
                question_token=prompt.question_token,
                answer_by=answer_by,
                option_match=match,
            )

        code = prompt.approval_code.strip()
        approved = False
        code_match = _HIGH_RISK_APPROVE_WITH_CODE_RE.fullmatch(text)
        if code and code_match and hmac.compare_digest(code_match.group(1).upper(), code.upper()):
            approved = True
        elif _HIGH_RISK_APPROVE_NUM_RE.fullmatch(text):
            approved = True

        if approved:
            oa_token = self.issue_owner_token(event)
            idx = prompt.question_index
            fields: tuple[tuple[str, Any], ...] = ((f"option_{idx}", "0"),) if options else ((f"answer_{idx}", text),)
            return RouteDecision(
                action="approve_high_risk",
                text=text,
                topic_id=prompt.topic_id,
                topic_label=prompt.topic_label,
                question_token=prompt.question_token,
                answer_by=answer_by,
                answer_fields=fields,
                option_match=match,
                owner_action_token=oa_token,
            )

        hint = f"回复“同意 {code}”或“1 同意”批准，回复“拒绝”取消" if code else "回复“1 同意”批准，回复“拒绝”取消"
        return RouteDecision(
            action="answer_clarify",
            text=text,
            topic_id=prompt.topic_id,
            topic_label=prompt.topic_label,
            question_token=prompt.question_token,
            option_match=match,
            reply_text=f"这是高危操作确认，自由回复不会自动批准。请{hint}。",
        )

    def _route_pending_question(self, event: CanonicalInboundEvent, prompt: PendingPrompt, text: str) -> RouteDecision:
        answer_by = AnswerBy(
            party=PARTY_OWNER,
            channel=MESSAGE,
            open_id=event.actor_id,
            message_id=event.message_id,
        )
        if prompt.is_high_risk:
            return self._route_high_risk(event, prompt, text, answer_by)

        options = prompt.question.get("options") or ()
        multiple = bool(prompt.question.get("multiple"))
        match = match_option_answer(text, options, multiple=multiple)
        if match.kind == "option":
            oa_token = self.issue_owner_token(event)
            idx = prompt.question_index
            if multiple:
                fields: tuple[tuple[str, Any], ...] = ((f"option_{idx}", [str(i) for i in match.indices]),)
            else:
                fields = ((f"option_{idx}", str(match.indices[0])),)
            return RouteDecision(
                action="answer_question",
                text=text,
                topic_id=prompt.topic_id,
                topic_label=prompt.topic_label,
                question_token=prompt.question_token,
                answer_by=answer_by,
                answer_fields=fields,
                option_match=match,
                owner_action_token=oa_token,
            )
        if match.kind in ("rejected", "ambiguous"):
            return RouteDecision(
                action="answer_clarify",
                text=text,
                topic_id=prompt.topic_id,
                topic_label=prompt.topic_label,
                question_token=prompt.question_token,
                option_match=match,
                reply_text="没能唯一对应到选项，请直接回复具体序号（如 1），或完整写出你的决定。",
            )
        idx = prompt.question_index
        return RouteDecision(
            action="answer_free_text",
            text=text,
            topic_id=prompt.topic_id,
            topic_label=prompt.topic_label,
            question_token=prompt.question_token,
            answer_by=answer_by,
            answer_fields=((f"answer_{idx}", text),),
            option_match=match,
        )

    def route(self, event: CanonicalInboundEvent) -> RouteDecision:
        """Route one plain-text inbound event according to channel interaction priority."""
        if not event.is_owner:
            return RouteDecision(action="ignored", reply_text="这个机器人只为绑定它的人服务。")

        text = str(event.text or "").strip()
        if not text:
            if not (event.attachments or event.quoted_text or event.unsupported_media):
                return RouteDecision(action="ignored")
            quoted_topic = _QUOTED_TOPIC_RE.search(str(event.quoted_text or ""))
            if quoted_topic:
                label = (quoted_topic.group(1) or quoted_topic.group(2) or "").upper()
                return RouteDecision(
                    action="topic_message",
                    topic_label=label,
                    text="",
                )
            return RouteDecision(action="butler", text="")

        # Explicit stop always preempts pending prompts so the owner can halt a running task immediately.
        stop_match = _STOP_RE.fullmatch(text)
        if stop_match:
            return RouteDecision(
                action="stop",
                text=text,
                topic_label=(stop_match.group(1) or "").upper(),
            )

        key = (str(event.channel or ""), str(event.chat_id or ""))
        now = time.monotonic()
        with self._lock:
            self._prune_expired(now)
            prompt = self._pending.get(key)
            closed = self._closed.get(key)

        if prompt is not None:
            return self._route_pending_question(event, prompt, text)

        if closed is not None and now - closed.closed_at <= self.late_answer_window_seconds:
            if self._is_late_short_reply(text, closed):
                return RouteDecision(
                    action="late_answer",
                    text=text,
                    question_token=closed.question_token,
                    reply_text="这道题已处理完，不用重复回复。",
                )

        # Explicit recovery and owner-send confirmation short commands.
        retry_match = _RETRY_RE.fullmatch(text)
        if retry_match:
            return RouteDecision(action="retry", text=text, topic_label=retry_match.group(1).upper())

        reason_match = _REASON_RE.fullmatch(text)
        if reason_match:
            return RouteDecision(action="show_reason", text=text, topic_label=reason_match.group(1).upper())

        stop_retry_match = _STOP_RETRY_RE.fullmatch(text)
        if stop_retry_match:
            return RouteDecision(action="stop_retry", text=text, job_id=stop_retry_match.group(1))

        send_confirm = _OWNER_SEND_CONFIRM_RE.fullmatch(text)
        if send_confirm:
            oa_token = self.issue_owner_token(event)
            return RouteDecision(
                action="owner_send_confirm",
                text=text,
                draft_id=send_confirm.group(1),
                owner_action_token=oa_token,
            )

        send_cancel = _OWNER_SEND_CANCEL_RE.fullmatch(text)
        if send_cancel:
            return RouteDecision(action="owner_send_cancel", text=text, draft_id=send_cancel.group(1))

        # Explicit topic addressing: "/t T12 <msg>", "T12: <msg>", or quoted "[T12]".
        slash_topic = _TOPIC_SLASH_RE.fullmatch(text)
        if slash_topic:
            return RouteDecision(
                action="topic_message",
                topic_label=slash_topic.group(1).upper(),
                text=slash_topic.group(2).strip(),
            )

        colon_topic = _TOPIC_COLON_RE.fullmatch(text)
        if colon_topic:
            return RouteDecision(
                action="topic_message",
                topic_label=colon_topic.group(1).upper(),
                text=colon_topic.group(2).strip(),
            )

        quoted_topic = _QUOTED_TOPIC_RE.search(str(event.quoted_text or ""))
        if quoted_topic:
            label = (quoted_topic.group(1) or quoted_topic.group(2) or "").upper()
            return RouteDecision(
                action="topic_message",
                topic_label=label,
                text=text,
            )

        # Direct-answer command (default "/agent <request>", customizable per channel).
        ch_slug = str(event.channel or "").strip()
        prefix = self.channel_agent_prefix(ch_slug)
        agent_body = extract_agent_command(text, prefix)
        if agent_body is not None:
            return RouteDecision(
                action="agent_command",
                text=agent_body,
                agent_prefix=prefix,
                default_model=self.channel_default_model(ch_slug),
            )

        return RouteDecision(action="butler", text=text)
