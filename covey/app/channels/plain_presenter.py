"""Plain-text degradation presenter: fence-safe chunking, ref#i idempotent sends, and structured text blocks."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import logging
from pathlib import Path
import shutil
import threading
import time
from typing import Any, Literal

from covey.core import ask_kinds, channel_ids
from covey.core.channels import (
    ChannelAdapter,
    ChannelCapabilities,
    ChannelTarget,
    OutboundMessage,
    SEND_NOT_SENT,
    SEND_SENT,
    SEND_UNCERTAIN,
    SendResult,
    clean_markdown_for_plain,
    is_isolated_external_session,
    split_text_safe,
)
from covey.core.state import read_object
from covey.core.text import cut
from covey.core.topics import topic_file, topic_label

DEFAULT_MAX_SEGMENTS = 5
RETRY_BACKOFF_SECONDS = (1.0, 2.0, 4.0)
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeliveryReport:
    """Aggregate tri-state result of delivering one or more text segments."""

    outcome: Literal["SENT", "NOT_SENT", "UNCERTAIN"]
    sent_count: int
    total_count: int
    message_ids: tuple[str, ...] = ()
    last_result: SendResult | None = None

    @property
    def ok(self) -> bool:
        return self.outcome == SEND_SENT


def render_answer_segments(
    text: str,
    *,
    capabilities: ChannelCapabilities,
    max_segments: int = DEFAULT_MAX_SEGMENTS,
    web_hint: str = "",
    artifacts: Sequence[str] = (),
    leading_guard: str = "",
    tail_signature: str = "",
) -> list[str]:
    """Format an outbound reply for ``capabilities`` and split it safely across code fences.

    When ``leading_guard`` is set (e.g. zero-width joiner to prevent self-trigger recursion), it is
    prepended once to the first segment. When ``tail_signature`` is set, it is appended once to the
    final segment without exceeding ``capabilities.max_text``.
    """
    body = clean_markdown_for_plain(text) if capabilities.format == "plain" else str(text or "").strip()
    artifact_lines = [str(item).strip() for item in artifacts if str(item or "").strip()]
    if artifact_lines:
        block = "产物：\n" + "\n".join(f"- {item}" for item in artifact_lines)
        body = f"{body}\n\n{block}" if body else block
    if not body:
        return []
    guard = str(leading_guard or "")
    sig = str(tail_signature or "").strip()
    if guard and not body.startswith(guard):
        body = guard + body
    segments = split_text_safe(
        body,
        max_chars=capabilities.max_text,
        max_segments=max_segments,
        overflow_note=web_hint,
    )
    if not segments or not sig or segments[-1].rstrip().endswith(sig):
        return segments
    suffix = f"\n\n{sig}"
    if len(segments[-1]) + len(suffix) <= capabilities.max_text:
        segments[-1] = segments[-1].rstrip() + suffix
        return segments
    # Re-split with room reserved for the footer when the last segment sits right at max_text.
    reserved = max(40, capabilities.max_text - len(suffix))
    if reserved < capabilities.max_text:
        resplit = split_text_safe(
            body,
            max_chars=reserved,
            max_segments=max_segments,
            overflow_note=web_hint,
        )
        if resplit and len(resplit[-1]) + len(suffix) <= capabilities.max_text:
            resplit[-1] = resplit[-1].rstrip() + suffix
            return resplit
    if len(segments) < max_segments:
        segments.append(sig)
    else:
        room = max(0, capabilities.max_text - len(suffix) - 1)
        segments[-1] = (segments[-1][:room].rstrip() + "…" + suffix) if room else sig[:capabilities.max_text]
    return segments


def render_question_prompt(
    question: Mapping[str, Any],
    *,
    index: int = 1,
    total: int = 1,
    topic_label: str = "",
    approval_code: str = "",
) -> str:
    """Render one durable question as numbered plain text with explicit high-risk confirmation cues."""
    q_text = str(question.get("question") or "").strip()
    header = str(question.get("header") or "").strip()
    context = str(question.get("context") or "").strip()
    options = question.get("options") or ()
    multiple = bool(question.get("multiple"))

    kind = ask_kinds.question_kind(question)
    high_risk = kind in ask_kinds.HIGH_RISK
    kind_label = ask_kinds.BY_KEY[kind].short if high_risk and kind in ask_kinds.BY_KEY else ""

    lines: list[str] = []
    prefix = f"[{topic_label}] " if topic_label else ""
    if high_risk and kind_label:
        lines.append(f"{prefix}【高危确认 · {kind_label}】")
    title = f"[题 {index}/{total}] {header}：{q_text}" if header and header != q_text else f"[题 {index}/{total}] {q_text}"
    if not high_risk and prefix:
        title = prefix + title
    lines.append(title)
    if context:
        lines.append(context)

    for num, opt in enumerate(options, 1):
        if isinstance(opt, Mapping):
            label = str(opt.get("label") or "").strip()
            desc = str(opt.get("description") or "").strip()
            lines.append(f"{num}. {label} — {desc}" if desc else f"{num}. {label}")
        else:
            lines.append(f"{num}. {str(opt or '').strip()}")

    if high_risk:
        code = str(approval_code or "").strip()
        if code:
            lines.append(f"回复“同意 {code}”或“1 同意”批准，回复“拒绝”取消")
        else:
            lines.append("回复“1 同意”批准，回复“拒绝”取消")
    elif multiple:
        lines.append("可回复多个序号（如 1, 2），或直接补充说明")
    elif options:
        lines.append("回复序号选择，或直接补充说明")
    else:
        lines.append("请直接回复内容")

    return "\n".join(lines)


def render_relay_text(
    topic_label: str,
    *,
    state: str,
    summary: str = "",
    checkpoint: Mapping[str, Any] | None = None,
    job_id: str = "",
) -> str:
    """Render a topic relay or recovery card as compact plain text with actionable short commands."""
    label = str(topic_label or "话题").strip()
    clean_summary = clean_markdown_for_plain(summary) if summary else ""
    status_upper = str(state or "").strip().upper()
    if status_upper == "DONE":
        head = f"【{label} 做完】"
        return f"{head}{clean_summary}" if clean_summary else f"{head}做完了。"

    heads = {"STOPPED": "停住了", "CHOSEN": "已停止"}  # CHOSEN: a stop someone chose (cards/relay_card.py CHOSEN).
    lines = [f"【{label} {heads.get(status_upper) or status_upper or '状态更新'}】"]
    if clean_summary:
        lines.append(clean_summary)
    if isinstance(checkpoint, Mapping):
        phase = str(checkpoint.get("phase") or "").strip()
        completed = [str(item).strip() for item in (checkpoint.get("completed") or ()) if str(item or "").strip()]
        next_step = str(checkpoint.get("next_step") or "").strip()
        if phase:
            lines.append(f"停在：{phase}")
        if completed:
            shown = completed[-3:]
            suffix = f"（共 {len(completed)} 项）" if len(completed) > len(shown) else ""
            lines.append(f"做完的：{'；'.join(shown)}{suffix}")
        if next_step:
            lines.append(f"下一步：{next_step}")
    cmds = [f"“重试 {label}”", f"“看原因 {label}”"]
    if job_id:
        cmds.append(f"“停重试 #{str(job_id).lstrip('#')}”")
    lines.append("回复 " + " / ".join(cmds))
    return "\n".join(lines)


def render_merged_relay_text(items: Sequence[Mapping[str, Any]]) -> str:
    """Render multiple merged DONE topic relays as one compact plain-text summary."""
    rows = [item for item in items if isinstance(item, Mapping)]
    if not rows:
        return ""
    if len(rows) == 1:
        only = rows[0]
        summary = str(only["lead"]) if only.get("lead") else str(only.get("title") or "")
        return render_relay_text(
            str(only.get("label") or "话题"),
            state="DONE",
            summary=summary,
        )
    lines = [f"【{len(rows)} 个话题做完了】"]
    for item in rows:
        label = str(item.get("label") or "话题").strip()
        title = str(item.get("title") or "").strip()
        lead = clean_markdown_for_plain(str(item.get("lead") or "")).replace("\n", " ").strip()
        head = f"{label} {title}" if title and title != label else label
        lines.append(f"- {head}：{cut(lead, 120)}" if lead else f"- {head}")
    return "\n".join(lines)


def render_owner_send_draft(short_id: str, *, recipient: str, text: str, why: str = "") -> str:
    """Render an owner-send draft as plain text with short confirmation commands."""
    tag = str(short_id or "").strip().lstrip("#")
    lines = [f"【代发草稿 #{tag}】", f"收件人：{recipient}"]
    if why:
        lines.append(f"原因：{why}")
    lines.append("正文：")
    lines.append(str(text or "").strip())
    lines.append(f"回复“发送 #{tag}”确认发出，或“取消 #{tag}”放弃")
    return "\n".join(lines)


def render_queue_notice(ahead_job_id: str = "", topic_label: str = "") -> str:
    """Render a one-line queue wait notice for plain-text channels."""
    ahead = str(ahead_job_id or "").strip().lstrip("#")
    prefix = f"[{topic_label}] " if topic_label else ""
    if ahead:
        return f"{prefix}已收到，排在 #{ahead} 后面"
    return f"{prefix}已收到，正在排队处理"


class PlainPresenter:
    """Sequential idempotent segment sender with bounded retry on retryable NOT_SENT only."""

    def __init__(self, retry_delays: Sequence[float] = RETRY_BACKOFF_SECONDS) -> None:
        self.retry_delays = tuple(float(d) for d in retry_delays)

    def _send_one(
        self,
        adapter: ChannelAdapter,
        target: ChannelTarget,
        ref: str,
        outbound: OutboundMessage,
    ) -> SendResult:
        """Send one segment under deterministic ``ref``, retrying only retryable ``NOT_SENT``."""
        attempt = 0
        while True:
            result = adapter.send(target, ref, outbound)
            if result.outcome == SEND_SENT:
                return result
            if result.outcome == SEND_UNCERTAIN or not result.retryable:
                return result
            if attempt >= len(self.retry_delays):
                return result
            delay = self.retry_delays[attempt]
            attempt += 1
            _LOG.info(
                "plain send retry channel=%s ref=%s attempt=%d/%d delay=%ss code=%s",
                adapter.channel_id,
                ref,
                attempt,
                len(self.retry_delays),
                delay,
                result.error_code or "-",
            )
            if delay > 0:
                time.sleep(delay)

    def deliver_segments(
        self,
        adapter: ChannelAdapter,
        target: ChannelTarget,
        *,
        delivery_key: str,
        segments: Sequence[str],
        kind: Literal["answer", "note", "ask", "push"] = "answer",
        reply_to: str = "",
    ) -> DeliveryReport:
        """Deliver pre-split ``segments`` sequentially using deterministic ``f'{delivery_key}#{i}'`` refs."""
        base_key = str(delivery_key or "").strip()
        if not base_key:
            raise ValueError("delivery_key must not be empty")
        items = [str(seg) for seg in segments if str(seg)]
        if not items:
            return DeliveryReport(outcome=SEND_SENT, sent_count=0, total_count=0)

        msg_ids: list[str] = []
        last_result: SendResult | None = None
        fmt = adapter.capabilities.format
        for idx, segment in enumerate(items):
            ref = f"{base_key}#{idx}"
            outbound = OutboundMessage(
                text=segment,
                kind=kind,
                reply_to=reply_to or target.reply_to_message_id,
                format=fmt,
            )
            res = self._send_one(adapter, target, ref, outbound)
            last_result = res
            if res.outcome != SEND_SENT:
                # Any failure after at least one segment went out leaves overall delivery uncertain.
                if idx > 0 or res.outcome == SEND_UNCERTAIN:
                    overall: Literal["SENT", "NOT_SENT", "UNCERTAIN"] = SEND_UNCERTAIN
                else:
                    overall = SEND_NOT_SENT
                return DeliveryReport(
                    outcome=overall,
                    sent_count=len(msg_ids),
                    total_count=len(items),
                    message_ids=tuple(msg_ids),
                    last_result=last_result,
                )
            if res.message_id:
                msg_ids.append(res.message_id)
        return DeliveryReport(
            outcome=SEND_SENT,
            sent_count=len(items),
            total_count=len(items),
            message_ids=tuple(msg_ids),
            last_result=last_result,
        )

    def deliver_text(
        self,
        adapter: ChannelAdapter,
        target: ChannelTarget,
        *,
        delivery_key: str,
        text: str,
        kind: Literal["answer", "note", "ask", "push"] = "answer",
        reply_to: str = "",
        web_hint: str = "",
        artifacts: Sequence[str] = (),
        max_segments: int = DEFAULT_MAX_SEGMENTS,
        leading_guard: str = "",
        tail_signature: str = "",
    ) -> DeliveryReport:
        """Render ``text`` for ``adapter.capabilities`` and deliver all resulting segments idempotently."""
        segments = render_answer_segments(
            text,
            capabilities=adapter.capabilities,
            max_segments=max_segments,
            web_hint=web_hint,
            artifacts=artifacts,
            leading_guard=leading_guard,
            tail_signature=tail_signature if kind == "answer" else "",
        )
        return self.deliver_segments(
            adapter,
            target,
            delivery_key=delivery_key,
            segments=segments,
            kind=kind,
            reply_to=reply_to,
        )


TYPING_PULSE_SECONDS = 5.0


class TypingPulse:
    """Context manager emitting periodic ``channel.typing`` pulses while a turn runs on a plain-text channel."""

    def __init__(self, adapter: Any, target: ChannelTarget | None, interval: float = TYPING_PULSE_SECONDS) -> None:
        self._adapter = adapter
        self._target = target
        self._interval = max(0.5, float(interval))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._active = False

    def __enter__(self) -> TypingPulse:
        if (
            self._adapter is None
            or self._target is None
            or getattr(getattr(self._adapter, "capabilities", None), "typing", False) is not True
            or not callable(getattr(self._adapter, "send_typing", None))
        ):
            return self
        self._active = True
        self._emit(True)
        self._thread = threading.Thread(
            target=self._loop,
            name=f"typing-{getattr(self._adapter, 'channel_id', 'ch')}",
            daemon=True,
        )
        self._thread.start()
        return self

    def _emit(self, on: bool) -> None:
        try:
            self._adapter.send_typing(self._target, on)
        except Exception as exc:  # noqa: BLE001 - typing indicator is strictly best-effort
            _LOG.debug("typing pulse failed (%s)", type(exc).__name__)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            self._emit(True)

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        if not self._active:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
        self._emit(False)


def _read_attr(obj: Any, name: str) -> str:
    if obj is None:
        return ""
    if isinstance(obj, Mapping):
        return str(obj.get(name, "") or "").strip()
    return str(getattr(obj, name, "") or "").strip()


def is_external_channel(target_obj: Any, ctx: Any = None) -> str:
    """Return the external plain-text channel slug for ``target_obj``/``ctx``, or '' for Feishu/web."""
    explicit = _read_attr(target_obj, "reply_channel")
    if not explicit and ctx is not None:
        ctx_ch = _read_attr(ctx, "channel")
        if ctx_ch and ctx_ch not in (channel_ids.FEISHU, channel_ids.WEB):
            explicit = ctx_ch
    if explicit:
        return "" if explicit in (channel_ids.FEISHU, channel_ids.WEB) else explicit
    chat_id = _read_attr(target_obj, "reply_chat_id") or _read_attr(target_obj, "chat_id")
    inferred = channel_ids.parse_channel(chat_id)
    if inferred and inferred not in (channel_ids.FEISHU, channel_ids.WEB):
        return inferred
    return ""


def _topic_external_session(state_dir: Any, target_obj: Any = None, ctx: Any = None) -> dict[str, Any]:
    """Read the persisted ``external_session`` block from ``topic.json``, or {} when unavailable."""
    base = state_dir or (getattr(ctx, "state_dir", None) if ctx is not None else None)
    topic_id = _read_attr(target_obj, "topic_id") or _read_attr(ctx, "topic_id")
    if not base or not topic_id:
        return {}
    data = read_object(topic_file(Path(base), topic_id))
    ext = data.get("external_session")
    return dict(ext) if isinstance(ext, Mapping) else {}


def external_session_meta(
    state_dir: Any,
    target_obj: Any = None,
    ctx: Any = None,
    runtime: Any = None,
) -> dict[str, Any]:
    """Resolve persisted + live external session metadata and isolation status for ``target_obj``/``ctx``.

    Returns {} for Feishu official bot and pure-web topics. For external channels, returns a normalized
    dict containing ``channel``, ``account_id``, ``chat_id``, ``raw_peer_id``, ``chat_type``, ``audience``,
    ``chat_title``, ``impersonates_owner``, ``isolated``, and ``source_raw_message_id``.
    """
    saved = _topic_external_session(state_dir, target_obj, ctx)
    channel_id = (
        str(saved.get("channel") or "").strip()
        or is_external_channel(target_obj, ctx)
        or _read_attr(target_obj, "channel")
    )
    if not channel_id or channel_id in (channel_ids.FEISHU, channel_ids.WEB):
        return {}
    opts = getattr(ctx, "options", None) if ctx is not None else None
    opts_map = opts if isinstance(opts, Mapping) else {}
    chat_type = (
        _read_attr(target_obj, "chat_type")
        or str(opts_map.get("external_chat_type") or "").strip()
        or str(saved.get("chat_type") or "").strip()
        or "p2p"
    ).lower()
    chat_type = "group" if chat_type == "group" else "p2p"
    raw_audience = (
        _read_attr(target_obj, "audience")
        or str(opts_map.get("external_audience") or "").strip()
        or str(saved.get("audience") or "").strip()
    ).lower()
    audience = raw_audience if raw_audience in ("self", "external") else ""
    chat_title = (
        _read_attr(target_obj, "chat_title")
        or str(opts_map.get("external_chat_title") or "").strip()
        or str(saved.get("chat_title") or "").strip()
    )
    impersonates_owner = bool(saved.get("impersonates_owner", False))
    if not impersonates_owner and runtime is not None:
        channels = getattr(runtime, "channels", None)
        adapter = channels.get(channel_id) if channels is not None else None
        if adapter is not None:
            impersonates_owner = bool(getattr(getattr(adapter, "capabilities", None), "impersonates_owner", False))
    isolated = bool(saved.get("isolated", False)) or is_isolated_external_session(
        chat_type=chat_type,
        audience=audience,
        impersonates_owner=impersonates_owner,
    )
    if audience == "self":
        isolated = False
    return {
        "channel": channel_id,
        "account_id": (
            _read_attr(target_obj, "reply_account")
            or _read_attr(target_obj, "account_id")
            or str(saved.get("account_id") or "").strip()
            or _read_attr(ctx, "account_id")
        ),
        "chat_id": (
            _read_attr(target_obj, "reply_chat_id")
            or _read_attr(target_obj, "chat_id")
            or str(saved.get("chat_id") or "").strip()
        ),
        "raw_peer_id": (
            _read_attr(target_obj, "reply_peer_id")
            or _read_attr(target_obj, "raw_peer_id")
            or str(saved.get("raw_peer_id") or "").strip()
        ),
        "chat_type": chat_type,
        "audience": audience,
        "chat_title": chat_title,
        "impersonates_owner": impersonates_owner,
        "isolated": isolated,
        "source_raw_message_id": (
            str(opts_map.get("raw_message_id") or "").strip()
            or _read_attr(target_obj, "raw_message_id")
            or str(saved.get("source_raw_message_id") or "").strip()
        ),
    }


def is_isolated_external(runtime: Any, target_obj: Any = None, ctx: Any = None) -> bool:
    """Return True when ``target_obj``/``ctx`` belongs to an isolated external channel conversation."""
    meta = external_session_meta(getattr(ctx, "state_dir", None), target_obj, ctx, runtime)
    return bool(meta.get("isolated"))


def private_owner_chat(runtime: Any) -> str:
    """Return the owner's official Feishu private chat ID when deliverable, else '' (pure-web fallback)."""
    if runtime is None:
        return ""
    if getattr(runtime, "feishu_enabled", True) is False:
        return ""
    access = getattr(runtime, "access", None)
    if access is None:
        return ""
    if hasattr(access, "channel_enabled") and not access.channel_enabled(channel_ids.FEISHU):
        return ""
    chat = ""
    if hasattr(access, "notify_chat"):
        chat = str(access.notify_chat() or "").strip()
    if not chat and hasattr(access, "feishu_owner_chat"):
        chat = str(access.feishu_owner_chat() or "").strip()
    if not chat:
        return ""
    if hasattr(access, "feishu_deliverable") and not access.feishu_deliverable(chat):
        return ""
    return chat


def external_source_heading(state_dir: Any, topic_id: str, meta: Mapping[str, Any] | None = None) -> str:
    """Format a concise human-readable source badge for private owner cards and notices."""
    info = dict(meta) if isinstance(meta, Mapping) else {}
    if not info and state_dir and topic_id:
        info = _topic_external_session(state_dir, {"topic_id": topic_id})
    kind = "外部群聊" if info.get("chat_type") == "group" else "外部私聊"
    title = str(info.get("chat_title") or "").strip()
    channel = str(info.get("channel") or "").strip()
    if title:
        where = f"{kind}「{title}」"
    elif channel:
        where = f"{kind}（{channel}）"
    else:
        where = kind
    label = topic_label(Path(state_dir), topic_id) if state_dir and topic_id else ""
    return f"{where} · {label}" if label else where


def enrich_plain_event_text(
    state_dir: Any,
    event: Any,
    base_text: str,
    *,
    include_quote: bool = True,
    log: Any = None,
) -> str:
    """Merge quoted text, staged attachments, and unsupported-media notes into an external channel message."""
    parts: list[str] = []
    quoted = str(getattr(event, "quoted_text", "") or "").strip()
    if include_quote and quoted:
        parts.append(f"[引用消息]\n{quoted}")
    if str(base_text or "").strip():
        parts.append(str(base_text).strip())
    unsupported = tuple(getattr(event, "unsupported_media", ()) or ())
    if unsupported:
        parts.append("未完整支持的媒体：" + "、".join(unsupported))
    body = "\n\n".join(parts)
    attachments = tuple(getattr(event, "attachments", ()) or ())
    if not attachments or state_dir is None:
        return body
    from covey.core import attachments as core_attachments
    from covey.core.state import ensure_private_dir

    media_dir = Path(state_dir) / "incoming_media"
    ensure_private_dir(media_dir)
    staged: list[Any] = []
    for idx, item in enumerate(attachments, 1):
        src = Path(item.path) if getattr(item, "path", "") else None
        if src is None or src.is_symlink() or not src.is_file():
            continue
        safe_name = Path(getattr(item, "name", "") or src.name).name.replace("/", "_")
        dst = media_dir / f"{event.channel}_{event.message_id}_{idx}_{safe_name}"
        try:
            shutil.copy2(src, dst)
            dst.chmod(0o600)
        except OSError as exc:
            if callable(log):
                log(f"plain attachment stage failed channel={event.channel}: {type(exc).__name__}")
            continue
        staged.append(
            core_attachments.ListedAttachment(
                "image" if getattr(item, "kind", "") == "image" else "file",
                safe_name,
                str(dst.resolve()),
            )
        )
    if not staged:
        return body
    block = "\n".join(core_attachments.attachment_block(staged))
    return f"{body}\n\n{block}" if body else block


def resolve_plain_channel(
    runtime: Any,
    target_obj: Any,
    ctx: Any = None,
) -> tuple[ChannelAdapter, ChannelTarget] | None:
    """Resolve ``(adapter, target)`` when ``target_obj``/``ctx`` targets a registered plain-text channel."""
    saved = _topic_external_session(getattr(ctx, "state_dir", None), target_obj, ctx)
    channel_id = is_external_channel(target_obj, ctx) or str(saved.get("channel") or "").strip()
    if not channel_id or channel_id in (channel_ids.FEISHU, channel_ids.WEB):
        return None
    channels = getattr(runtime, "channels", None) if runtime is not None else None
    if channels is None:
        return None
    adapter = channels.get(channel_id)
    if adapter is None or getattr(adapter.capabilities, "rich_cards", False) is True:
        return None
    chat_id = _read_attr(target_obj, "reply_chat_id") or _read_attr(target_obj, "chat_id") or str(saved.get("chat_id") or "").strip()
    if not chat_id:
        access = getattr(runtime, "access", None)
        if access is not None and hasattr(access, "channel_owner_chat"):
            chat_id = str(access.channel_owner_chat(channel_id) or "").strip()
    raw_peer = (
        _read_attr(target_obj, "reply_peer_id")
        or _read_attr(target_obj, "raw_peer_id")
        or str(saved.get("raw_peer_id") or "").strip()
    )
    account = (
        _read_attr(target_obj, "reply_account")
        or _read_attr(ctx, "account_id")
        or str(saved.get("account_id") or "").strip()
    )
    peer_lookup = getattr(adapter, "peer_for", None)
    if callable(peer_lookup) and chat_id and (not raw_peer or not account):
        cached_peer, cached_acct = peer_lookup(chat_id)
        if not raw_peer:
            raw_peer = cached_peer
        if not account:
            account = cached_acct
    reply_to = _read_attr(target_obj, "reply_to_message_id") or _read_attr(ctx, "reply_to_message_id")
    target = ChannelTarget(
        channel=channel_id,
        account_id=account,
        chat_id=chat_id,
        raw_peer_id=raw_peer,
        reply_to_message_id=reply_to,
    )
    return adapter, target


def deliver_system_notice(
    runtime: Any,
    notice_key: str,
    text: str,
    delivery_key: str,
    preferred: Sequence[str] = (),
) -> tuple[str, bool]:
    """Route a system notice with 3-minute cross-channel dedup.

    Returns ``("deduped", True)`` if another channel already pushed ``notice_key`` within 3 minutes,
    ``("feishu", False)`` when Feishu should execute its native rich send, ``("none", False)`` when no
    ready channel is available, or ``(channel_id, delivered_ok)`` after plain-text delivery.
    """
    channels = getattr(runtime, "channels", None) if runtime is not None else None
    if channels is None:
        return "feishu", False
    adapter = channels.preferred_notify_channel(preferred)
    if adapter is None:
        access = getattr(runtime, "access", None)
        if access is None or access.channel_enabled(channel_ids.FEISHU):
            if not channels.claim_push(notice_key, channel_ids.FEISHU):
                return "deduped", True
            return "feishu", False
        return "none", False
    if not channels.claim_push(notice_key, adapter.channel_id):
        return "deduped", True
    if getattr(adapter.capabilities, "rich_cards", False) is True:
        return adapter.channel_id, False
    access = getattr(runtime, "access", None)
    chat_id = access.channel_owner_chat(adapter.channel_id) if access is not None and hasattr(access, "channel_owner_chat") else ""
    peer_lookup = getattr(adapter, "peer_for", None)
    raw_peer, account = peer_lookup(chat_id) if callable(peer_lookup) and chat_id else ("", "")
    if not chat_id and not raw_peer:
        return adapter.channel_id, False
    presenter = getattr(runtime, "plain_presenter", None) or PlainPresenter()
    report = presenter.deliver_text(
        adapter,
        ChannelTarget(channel=adapter.channel_id, account_id=account, chat_id=chat_id, raw_peer_id=raw_peer),
        delivery_key=delivery_key,
        text=text,
        kind="push",
    )
    return adapter.channel_id, report.ok
