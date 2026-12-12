"""One-screen digest of long outbound replies: the short version Feishu and a phone show first, the full draft beside it.

Before an ordinary topic's or an owner-present lead's completed reply goes out to Feishu,
``maybe_polish_delivery`` runs the zero-cost deterministic triage in ``core/reply_check.py``.
Short replies (one screen already), code/diff replies, error fallbacks, proxy topics, quiet wake-ups skip this pass
completely (zero latency, zero model calls).

Every other reply is condensed: the gate sends a compact three-part input (the owner's own request without verbose
handoff instructions; how long the digest may be, ``reply_check.plain_budget``, what it must carry over,
``reply_check.digest_keep``, and the words triage found to say plainly; and the full draft) through the configured
assist model (``app/assist.py`` ``REPLY_POLISH``) under a bounded timeout (``POLISH_TIMEOUT_SECONDS``). Output is
verified deterministically for its length and for numbers and identifiers it must not get wrong; when verification
rejects the first rewrite, the gate retries once with every mismatch it found under a bounded retry timeout
(``POLISH_RETRY_TIMEOUT_SECONDS``). Any assist error, timeout, or repeated rejection falls back cleanly to the raw
reply.
When a digest is adopted, the two go their own ways: Feishu gets the digest with a grey line under it
pointing to the full draft (a link to the topic on the web page when there is one, ``full_draft_note``), while the topic's
history keeps the full draft with the digest beside it, clean of that line, for the web page to show either
(app/turns/turn_delivery.py, data contract v97 ``plain_body``). The raw draft is also archived under
``<state>/result-files/raw/<key>/raw-reply.md`` and registered as a task artifact.
"""
from __future__ import annotations

import dataclasses
import hashlib
import re
import time
from pathlib import Path
from typing import Any

from covey.app import assist
from covey.app.butler import butler_handoff, track_judge
from covey.app.butler.track_judge import Failed
from covey.cards.elements import grey
from covey.cards.web_links import conversation_url
from covey.core import projects, reply_check, turn_source
from covey.core.attachments import message_words
from covey.core.butler import is_butler_topic, is_lead
from covey.core.collab import is_channel
from covey.core.checkpoint import QUESTION_ONLY_REPLY
from covey.core.jobs import find_job_record, job_key
from covey.core.state import write_private_text
from covey.core.text import cut
from covey.core.topics import proxy_topic

# Calibrated on real multi-harness benchmark runs: native reasoning CLIs take ~25-45 s even at ``low`` effort when
# rewriting 5k-11k char technical replies (compare track_judge.NATIVE_MS = 40000 for 1-line JSON); 60 s keeps normal
# rewrites well inside budget while still bounding worst-case delivery latency with immediate raw-reply fallback.
POLISH_TIMEOUT_SECONDS = 60.0
# Bounded single-retry budget used only when deterministic fact/length checks reject the first rewrite:
# gives the retry its own 45 s window so a slow first pass (e.g. ~50 s) is not immediately starved,
# while capping total wall-clock wait at ``limit + min(limit, POLISH_RETRY_TIMEOUT_SECONDS)``.
POLISH_RETRY_TIMEOUT_SECONDS = 45.0
POLISH_MIN_RETRY_SECONDS = 5.0
# The triage findings passed on to the digest: words to say plainly. A wide table or a long block stays in the full draft.
WORD_SIGNALS = frozenset({"old_address", "zero_hype", "jargon_calque", "opaque_codes"})
OWNER_REQUEST_MAX_CHARS = 800
POLISH_INPUT_CAP = 26000
RAW_REPLY_FILENAME = "raw-reply.md"
RAW_REPLY_DIR = "raw"
RESULT_FILES_DIR = "result-files"
# The line under a polished reply on Feishu, never in the history the web page reads: no file name in it, which Feishu
# would draw as a link to http://raw-reply.md.
FULL_DRAFT_WEB = (grey("上面是改写后的简版，完整原稿到"), "网页工作台", grey("看。"))
FULL_DRAFT_KEPT = grey("上面是改写后的简版，完整原稿留在这一轮的产物里。")

_RETRYABLE_FACT_REASONS = frozenset({
    "mutated_ids",
    "mutated_numbers",
    "mutated_ratios",
    "mutated_commits",
    "critical_loss",
    "commits_loss",
    "lead_loss",
    "ids_loss",
    "rich_block_lost",
    "too_long",
    "too_short",
    "polarity_flip",
})

# The polished reply is a one-screen digest: one conclusion, a few points and what comes next, because the full draft is a
# tap away (``full_draft_note``, the web page's 看原稿). Its length is told per reply in the request (core/reply_check.py
# plain_budget) and checked after with what it must not get wrong (check_fact_preservation). The shape is spelled out,
# not implied, so whichever Harness the owner picks for it writes the same kind of digest.
POLISH_SYSTEM = (
    "你是飞书手机端的简版编辑：把一份长技术回复压成手机上一屏扫完的精华版。完整原稿另有入口，用户随时点开看，"
    "这里只留最影响判断的内容。直接输出 Markdown 正文，不加寒暄、说明或外层代码块。\n"
    "1. 结构：第一行单独一行、加粗，一句大白话说核心结论；接着 3 到 5 条短列表，每条一句、只讲一件事，"
    "挑最影响判断的事实、数字和取舍；最后一行写下一步，原稿有要用户定的事就写成“待你定：……”。不加小节标题。\n"
    "2. 篇幅：正文不超过请求里给的字数，宁短勿长。表格、文件清单、逐项细节、长证据、命令和日志都不搬，"
    "<details> 折叠块也不带；正文里不提原稿或它的文件名。\n"
    "3. 保真：只用原稿里出现的数字、百分比、分数、提交短号、题号和人名，不编造、不重算，不把分开写的数字拼成分数；"
    "不改否定和主语，没做的不写成做了，谁做、谁定照原稿；原稿的 ```figure、```ui 块和 Markdown 图片原样放在列表后面。\n"
    "4. 用词：同事间的日常说法，内部简称和生造词换成平常话，首次出现的题号或缩写补半句解释；"
    "保留业界通用英文词（sidecar、diff、worktree、PR、CI、token 等）；手机打不开的本机文件链接改成短文件名；"
    "中英文和数字之间留空格，全角标点，不用感叹号。"
)

_LEAD_PREAMBLE_RE = re.compile(
    r"^\s*(?:好的[，,。！!]?\s*)?(?:以下是|下面是|这是|已为你)?(?:改写|精修|整理|优化)后的(?:大白话)?(?:回复|正文|版本)?[：:]\s*\n+",
    re.I,
)
_OUTER_MD_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(.*?)\n```\s*$", re.S | re.I)
_LOCAL_FILE_LINK_RE = re.compile(r"(?<!!)\[[^\]\n]+\]\((?:file://|/[A-Za-z0-9_.-]+/)[^)\s]+\)")
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclasses.dataclass(frozen=True)
class PolishOutcome:
    """Result of one conditional polish attempt (either applied or safely skipped/reverted)."""

    applied: bool
    text: str  # What Feishu gets: the polished reply with the line on its full draft (``full_draft_note``) when applied.
    reason: str
    triage: reply_check.ReplyTriage | None = None
    fact_check: reply_check.FactCheckResult | None = None
    raw_artifact_path: str = ""
    ms: int = 0
    plain: str = ""  # The polished reply alone, without that line: what the web page shows beside the full draft.


def extract_owner_request(job: Any, state_dir: Path | None = None) -> str:
    """Extract only the owner's actual words for this turn, stripping verbose handoff templates."""
    asked = str(getattr(job, "asked_text", "") or "").strip()
    if asked:
        return cut(" ".join(asked.split()), OWNER_REQUEST_MAX_CHARS, beyond=True)

    user_text = str(getattr(job, "user_text", "") or "").strip()
    if user_text.startswith(butler_handoff.NOTE):
        quoted = butler_handoff.quoted_words(user_text).strip()
        if quoted:
            return cut(quoted, OWNER_REQUEST_MAX_CHARS, beyond=True)
        handoff = getattr(job, "handoff", None)
        if not isinstance(handoff, dict) and state_dir is not None:
            record = find_job_record(Path(state_dir), str(getattr(job, "message_id", "") or "")) or {}
            handoff = record.get("handoff") if isinstance(record, dict) else None
        if isinstance(handoff, dict):
            origin = str(handoff.get("origin_text") or "").strip()
            if origin:
                return cut(origin, OWNER_REQUEST_MAX_CHARS, beyond=True)
        title = str(getattr(job, "title", "") or "").strip()
        return cut(title, OWNER_REQUEST_MAX_CHARS, beyond=True) if title else ""

    cleaned = message_words(user_text).strip() if user_text else ""
    if cleaned:
        return cut(cleaned, OWNER_REQUEST_MAX_CHARS, beyond=True)
    title = str(getattr(job, "title", "") or "").strip()
    return cut(title, OWNER_REQUEST_MAX_CHARS, beyond=True) if title else ""


def build_polish_payload(
    owner_request: str,
    raw_reply: str,
    triage: reply_check.ReplyTriage,
    retry_note: str = "",
) -> str:
    """Build a compact input for the assist model without carrying session history: the owner's words, how long the digest
    may be (core/reply_check.py plain_budget), what it must carry over (digest_keep) and the words triage found to say
    plainly, and the full draft."""
    asks = [f"原稿约 {reply_check.plain_zi(raw_reply)} 字，简版正文压到 {reply_check.plain_budget(raw_reply)} 字以内"]
    keep = _must_keep(reply_check.digest_keep(raw_reply))
    if keep:
        asks.append("这些要原样带上：" + "；".join(keep))
    asks += [sig.summary for sig in triage.signals if sig.kind in WORD_SIGNALS]
    if _LOCAL_FILE_LINK_RE.search(raw_reply):
        asks.append("原稿含手机打不开的本地文件链接，用到时改成短文件名（保留图片链接）")

    ask_block = "\n".join(f"{idx}. {line}" for idx, line in enumerate(asks, 1))
    request_line = owner_request.strip() or "（无额外原话，直接按原稿提炼给人看的一屏精华）"
    retry_block = f"【上次改写未通过核对，本次重试请重点修正】\n{retry_note.strip()}\n\n" if retry_note.strip() else ""
    return (
        "【用户本轮原话】\n"
        f"{request_line}\n\n"
        "【简版要求】\n"
        f"{ask_block}\n\n"
        f"{retry_block}"
        "【完整原稿】\n"
        f"{raw_reply}"
    )


def _must_keep(keep: reply_check.DigestKeep) -> list[str]:
    """What the digest must carry over, said the way the check counts it (reply_check.digest_keep): a model told
    only not to invent drops commit ids and case numbers first, and the check sends the digest back for that. A line
    already covered by another (one figure when a commit id is asked for anyway) is left out."""
    out = []
    if keep.commits:
        led = [c for c in keep.lead if c in keep.commits]
        out.append(f"至少一个提交短号（如 {(led or keep.commits)[0]}）")
    if keep.ids:
        topics = [i for i in keep.ids if i.startswith("T")]
        out.append(f"至少一个题号（如 {(topics or keep.ids)[0]}）")
    if keep.lead_need:
        named = keep.lead[:keep.lead_need + 1]
        more = " 等数字" if len(keep.lead) > len(named) else " "
        out.append(f"开头结论里的 {'、'.join(named)}{more}至少带 {keep.lead_need} 个")
    if keep.need > max(keep.lead_need, 1 if keep.commits else 0):
        out.append(f"原稿的百分比、分数和提交短号合计至少留 {keep.need} 个")
    return out


def clean_polish_output(text: str) -> str:
    """Remove occasional outer markdown fences or meta-preamble lines emitted by assist models."""
    cleaned = str(text or "").strip()
    match = _OUTER_MD_FENCE_RE.match(cleaned)
    if match:
        cleaned = match.group(1).strip()
    cleaned = _LEAD_PREAMBLE_RE.sub("", cleaned, count=1).strip()
    return cleaned


def save_raw_reply_artifact(state_dir: Path, key: str, raw_text: str) -> Path:
    """Archive the raw technical reply under ``<state>/result-files/raw/<slug>/raw-reply.md``."""
    raw_slug = _SLUG_RE.sub("-", str(key or "")).strip("-") or "reply"
    slug = raw_slug if len(raw_slug) <= 80 else hashlib.sha256(raw_slug.encode("utf-8")).hexdigest()[:16]
    path = Path(state_dir) / RESULT_FILES_DIR / RAW_REPLY_DIR / slug / RAW_REPLY_FILENAME
    write_private_text(path, str(raw_text or ""))
    return path


def full_draft_note(state_dir: Path, job: Any, archived: bool) -> str:
    """The grey line under a polished reply on Feishu: where its full draft is. With the web page, a link to the topic's
    conversation there (its project's page for a lead's topic), which shows the full draft as the reply; without it, that
    the draft is kept with the turn's files when it was archived (``archived``); else none."""
    lead = (projects.topic_project(state_dir, job.topic_id)
            if projects.is_lead_topic(state_dir, job.topic_id, job.chat_id) else None)
    url = conversation_url(job.topic_id, lead.id if lead is not None else "")
    if url:
        before, words, after = FULL_DRAFT_WEB
        return f"{before}[{words}]({url}){after}"
    return FULL_DRAFT_KEPT if archived else ""


def polish_text(
    raw_reply: str,
    *,
    owner_request: str,
    topics: Any,
    state_dir: Path,
    log: Any,
    limit: float = POLISH_TIMEOUT_SECONDS,
) -> PolishOutcome:
    """Run triage, conditional assist polish, and deterministic fact-preservation verification."""
    text = str(raw_reply or "")
    triage = reply_check.triage_reply(text, request=owner_request)
    if triage.skipped_reason:
        return PolishOutcome(False, text, f"skipped:{triage.skipped_reason}", triage=triage)
    if len(text) > POLISH_INPUT_CAP:
        log(f"reply polish skipped reason=too_large chars={len(text)}")
        return PolishOutcome(False, text, "skipped:too_large", triage=triage)
    if topics is None:
        return PolishOutcome(False, text, "assist:no_topics", triage=triage)

    found = assist.route(topics, assist.REPLY_POLISH, state=state_dir)
    if found.first is None:
        log(f"reply polish skipped reason=assist:{found.why or 'no_backend'} chars={len(text)}")
        return PolishOutcome(False, text, f"assist:{found.why or 'no_backend'}", triage=triage)

    first_limit = max(float(limit), 0.1)
    retry_cap = min(first_limit, POLISH_RETRY_TIMEOUT_SECONDS)
    total_cap = first_limit + retry_cap
    min_retry = min(POLISH_MIN_RETRY_SECONDS, retry_cap * 0.5)
    started = time.monotonic()
    retry_note = ""
    last_fact: reply_check.FactCheckResult | None = None

    for attempt in (1, 2):
        if attempt == 1:
            call_limit = first_limit
        else:
            elapsed = time.monotonic() - started
            call_limit = min(retry_cap, total_cap - elapsed)
            if call_limit < min_retry:
                ms = round(elapsed * 1000)
                assert last_fact is not None
                log(
                    f"reply polish reverted reason={last_fact.reason} retry_skipped=budget_exhausted "
                    f"rate={last_fact.preservation_rate:.2f} ms={ms} orig={len(text)} detail={last_fact.detail}"
                )
                return PolishOutcome(
                    False, text, f"fact_check:{last_fact.reason}",
                    triage=triage, fact_check=last_fact, ms=ms,
                )

        payload = build_polish_payload(owner_request, text, triage, retry_note=retry_note)
        try:
            raw_envelope = assist.ask(
                assist.REPLY_POLISH,
                POLISH_SYSTEM,
                payload,
                topics=topics,
                limit=call_limit,
                cwd=Path(state_dir) / "tmp" / "reply-polish",
                state=state_dir,
                log=log,
            )
            polished = clean_polish_output(track_judge.answer_text(raw_envelope))
        except Failed as exc:
            ms = round((time.monotonic() - started) * 1000)
            if attempt == 2 and last_fact is not None:
                log(
                    f"reply polish reverted reason={last_fact.reason} after_retry=1 retry_error=assist:{exc.reason} "
                    f"rate={last_fact.preservation_rate:.2f} ms={ms} orig={len(text)} detail={last_fact.detail}"
                )
                return PolishOutcome(
                    False, text, f"fact_check:{last_fact.reason}",
                    triage=triage, fact_check=last_fact, ms=ms,
                )
            log(f"reply polish fallback reason=assist:{exc.reason} ms={ms} chars={len(text)}")
            return PolishOutcome(False, text, f"assist:{exc.reason}", triage=triage, ms=ms)
        except Exception as exc:  # noqa: BLE001 - polishing must never block or fail reply delivery
            ms = round((time.monotonic() - started) * 1000)
            if attempt == 2 and last_fact is not None:
                log(
                    f"reply polish reverted reason={last_fact.reason} after_retry=1 retry_error=error:{type(exc).__name__} "
                    f"rate={last_fact.preservation_rate:.2f} ms={ms} orig={len(text)} detail={last_fact.detail}"
                )
                return PolishOutcome(
                    False, text, f"fact_check:{last_fact.reason}",
                    triage=triage, fact_check=last_fact, ms=ms,
                )
            log(f"reply polish fallback reason=error:{type(exc).__name__} ms={ms} chars={len(text)}")
            return PolishOutcome(False, text, f"assist:{type(exc).__name__}", triage=triage, ms=ms)

        ms = round((time.monotonic() - started) * 1000)
        fact = reply_check.check_fact_preservation(text, polished, request=owner_request)
        if fact.ok:
            if attempt == 2 and last_fact is not None:
                log(
                    f"reply polish retry_ok first_reason={last_fact.reason} "
                    f"rate={fact.preservation_rate:.2f} ms={ms} orig={len(text)} cand={len(polished)}"
                )
            return PolishOutcome(True, polished, "polished", triage=triage, fact_check=fact, ms=ms)

        if attempt == 1 and fact.reason in _RETRYABLE_FACT_REASONS:
            last_fact = fact
            retry_note = (
                f"{fact.detail}。请对照完整原稿一并修正，已带上的编号和数字别再丢：不要编造或改错原稿里的数字、分数、提交短号、题号，"
                f"图块原样带上，不改否定和主语，正文不超过 {reply_check.plain_budget(text)} 字。"
            )
            log(
                f"reply polish retry reason={fact.reason} rate={fact.preservation_rate:.2f} "
                f"ms={ms} orig={len(text)} cand={len(polished)} detail={fact.detail}"
            )
            continue

        suffix = " after_retry=1" if attempt == 2 else ""
        log(
            f"reply polish reverted reason={fact.reason}{suffix} rate={fact.preservation_rate:.2f} "
            f"ms={ms} orig={len(text)} cand={len(polished)} detail={fact.detail}"
        )
        return PolishOutcome(False, text, f"fact_check:{fact.reason}", triage=triage, fact_check=fact, ms=ms)

    raise AssertionError("unreachable")  # pragma: no cover


def maybe_polish_delivery(delivery: Any, text: str, silent: bool = False) -> PolishOutcome:
    """Apply the outbound polish gate for eligible TurnDelivery replies and archive the raw draft."""
    job, ctx, turn, runtime = delivery.job, delivery.ctx, delivery.turn, delivery.runtime
    raw = str(text or "")
    if not raw.strip() or raw == QUESTION_ONLY_REPLY:
        return PolishOutcome(False, raw, "skipped:empty")
    if turn.status not in ("done", "waiting_user"):
        return PolishOutcome(False, raw, f"skipped:status:{turn.status}")
    if turn.verified_delivery is not None and getattr(turn.verified_outcome, "status", "") != "completed":
        return PolishOutcome(False, raw, "skipped:incomplete")
    if proxy_topic(ctx):
        return PolishOutcome(False, raw, "skipped:proxy")
    if not turn_source.behavior(job).own_delivery:
        return PolishOutcome(False, raw, "skipped:not_own_delivery")
    if silent or getattr(delivery, "silent", False):
        return PolishOutcome(False, raw, "skipped:silent")
    if (is_butler_topic(job.topic_id, job.chat_id) and not is_lead(job.topic_id, job.chat_id)) or is_channel(job.topic_id):
        return PolishOutcome(False, raw, "skipped:butler")
    topics = getattr(delivery, "topics", None) or getattr(getattr(delivery, "cards", None), "topics", None)
    if topics is None:
        return PolishOutcome(False, raw, "skipped:no_topics")

    owner_request = extract_owner_request(job, ctx.state_dir)
    outcome = polish_text(
        raw,
        owner_request=owner_request,
        topics=topics,
        state_dir=ctx.state_dir,
        log=runtime.log,
    )
    if not outcome.applied:
        return outcome

    raw_path = ""
    try:
        saved = save_raw_reply_artifact(ctx.state_dir, job_key(job.message_id, job.job_id), raw)
        raw_path = str(saved)
    except OSError as exc:
        runtime.log(f"reply polish raw archive failed job=#{job.job_id}: {type(exc).__name__}")

    plain_channel = getattr(delivery, "isolated_external", False) and turn.status == "done"
    note = "" if plain_channel else full_draft_note(ctx.state_dir, job, archived=bool(raw_path))
    final_text = f"{outcome.text.rstrip()}\n\n{note}" if note else outcome.text
    signals = ",".join(sig.kind for sig in (outcome.triage.signals if outcome.triage else ()))
    rate = outcome.fact_check.preservation_rate if outcome.fact_check else 1.0
    runtime.log(
        f"reply polish applied job=#{job.job_id} orig_chars={len(raw)} new_chars={len(final_text)} "
        f"rate={rate:.2f} ms={outcome.ms} signals={signals} raw_saved={bool(raw_path)}"
    )
    return dataclasses.replace(outcome, text=final_text, plain=outcome.text, raw_artifact_path=raw_path)
