"""专项子话题直交本专项负责人：活跃专项的子话题在用户亲发或亲答轮次里需要本专项内协作（换模型独立审视、开同专项并行子话题、请同专项话题配合并交回结果）时，直接写入本专项负责人收件箱并唤醒负责人，不绕路找顶层管家，同时保留原话全文、附件、交回联动和生命周期状态回执。"""
from __future__ import annotations

import hashlib
import logging
import time
from pathlib import Path

from covey.app.butler import butler_asks
from covey.app.butler.butler_handoff import model_words
from covey.app.project import project_lead, project_loop
from covey.core import projects, turn_source
from covey.core.attachments import attachment_dicts
from covey.core.checkpoint import read_checkpoint
from covey.core.jobs import find_job_record, job_key
from covey.core.locks import resource_lock
from covey.core.state import read_for_write, write_json, write_private_text
from covey.core.statuses import retry_pending, retry_queued
from covey.core.text import cut


_log = logging.getLogger(__name__)


def _save_member_words(state: Path, project_id: str, key: str, full_text: str, log=None) -> str:
    """Persist lossless owner full words under ``projects/<pid>/requests/member-<hash>.md``; '' when empty."""
    cleaned = str(full_text or "").strip()
    if not cleaned:
        return ""
    digest = hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16]
    target = projects.folder(state) / str(project_id) / "requests" / f"member-{digest}.md"
    try:
        write_private_text(target, cleaned + "\n")
        return str(target)
    except OSError as exc:
        msg = f"member ask full text not saved project={str(project_id)[:8]}: {type(exc).__name__}"
        if log is not None:
            log(msg)
        else:
            _log.warning("%s", msg)
        return ""


def _pick_member_ask(cp: dict) -> tuple[dict | None, bool]:
    """Extract an in-project ask from checkpoint ``cp`` as ``(ask, redirected_from_butler)``:
    explicit ``ask_lead`` first, else an in-project ``ask_butler`` with ``back: true``."""
    ask = butler_asks.wanted_lead(cp)
    if ask is not None:
        return ask, False
    fallback = butler_asks.wanted(cp)
    if fallback is not None and butler_asks.should_redirect_to_lead(fallback):
        return fallback, True
    return None, False


def _build_receipt_text(label: str, ask: dict, words: str, *, full_file: str, back: bool, items: list) -> str:
    said = butler_asks.summarize_words(words, butler_asks.WORDS_CHARS)
    parts = [f"{label} 收到用户在场协作请求，请你直接承接：{ask['ask']}"]
    if said:
        parts.append(f"用户原话：{said}")
    if ask.get("why"):
        parts.append(f"原因：{ask['why']}")
    if items:
        names = "、".join(item.name or Path(item.path).name for item in items[:4])
        more = f" 等 {len(items)} 个" if len(items) > 4 else ""
        parts.append(f"随附附件：{names}{more}")
    if back and turn_source.enabled():
        parts.append(f"要求做完交回 {label}（你用 project_topic_start 或 project_topic_send 派出的话题做完后，Bridge 会自动把结论交回 {label}，你不用转述或等）")
    body = "；".join(parts)
    if full_file:
        body += f"（原话全文见 {full_file}）"
    return body


def hand_on_lead(gateway, job, ctx, record: dict, proj: dict, ask: dict, *, redirected: bool = False) -> bool:
    """Deliver an active member topic's in-project ask directly to its project lead's inbox and notify the member
    topic thread. Returns True when handled (including dedup/retry refusal)."""
    state, access = Path(ctx.state_dir), gateway.runtime.access
    topic = str(record.get("topic_id") or "")
    chat = str(record.get("chat_id") or "")
    key = str(record.get("key") or "")
    reason = ("not-finished" if record.get("status") not in butler_asks.ENDED_WELL
              else "not-authorized" if not record.get("verified_reply_authorized")
              else "retry" if butler_asks.retried(record) or butler_asks.retried(job)
              else "not-the-owners" if not butler_asks.direct(record, access, state)
              else "topic" if not butler_asks.topic_ok(state, topic, chat, access) else "")
    if reason or not key:
        gateway.runtime.log(f"member ask ignored reason={reason or 'no-key'} job=#{record.get('job_id')}")
        if reason == "retry" and butler_asks.topic_ok(state, topic, chat, access):
            butler_asks.send_topic_receipt(
                gateway, state, job, ctx, topic, chat, butler_asks.LEAD_RETRY_LINE,
                gateway.voice.key("member-ask-retry", key),
            )
            return True
        return False

    pid = str(proj.get("id") or "")
    pname = cut(" ".join(str(proj.get("name") or "").split()), projects.NAME_CHARS) or "专项"
    label = butler_asks.asker_label(state, topic, chat)
    want_back = bool(ask.get("back")) and turn_source.enabled()
    path, now = butler_asks.lead_record_path(state, key), time.time()
    rid = "mask-" + hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16]
    mid = str(record.get("message_id") or "")

    with resource_lock("butler-ask", str(path)):
        existing = read_for_write(path) if path.exists() else {}
        if existing:
            return True
        if butler_asks.handed_before(state, topic, ask["ask"], now, target=butler_asks.TARGET_LEAD):
            dup = {
                "job_key": key, "job_id": record.get("job_id"), "topic_id": topic, "chat_id": chat,
                "message_id": mid, "ask": ask["ask"], "why": ask["why"],
                "target": butler_asks.TARGET_LEAD, "project_id": pid, "project_name": pname,
                "state": "skipped_duplicate", "lifecycle": "skipped", "lifecycle_at": now, "at": now,
                **({"redirected_from_butler": True} if redirected else {}),
            }
            write_json(path, dup, ensure_ascii=False, indent=2)
            gateway.runtime.log(f"member ask skipped job=#{record.get('job_id')}: the same words were handed to lead")
            return True
        words = butler_asks.owner_words(state, topic, mid, key)
        shown_said = butler_asks.summarize_words(words, butler_asks.WORDS_CHARS)
        full_words = butler_asks.whole_words(record, words, state, shown=shown_said)
        full_owner = full_words or words
        saved_owner = model_words(full_owner)
        if len(saved_owner) > butler_asks.OWNER_WORDS_MAX:
            saved_owner = saved_owner[:butler_asks.OWNER_WORDS_MAX - 1].rstrip() + "…"
        items = butler_asks.carried(state, record, chat)
        full_file = _save_member_words(state, pid, key, full_owner, log=gateway.runtime.log)
        receipt_text = _build_receipt_text(label, ask, words, full_file=full_file, back=want_back, items=items)
        mine = {
            "job_key": key, "job_id": record.get("job_id"), "topic_id": topic, "chat_id": chat,
            "message_id": mid, "ask": ask["ask"], "why": ask["why"],
            "target": butler_asks.TARGET_LEAD, "project_id": pid, "project_name": pname,
            "receipt_id": rid, "state": "sent", "lifecycle": "queued", "lifecycle_at": now, "at": now,
            **({"redirected_from_butler": True} if redirected else {}),
            **({"background": ask["background"]} if ask.get("background") else {}),
            **({"back": True} if want_back else {}),
            **({"owner_words": saved_owner} if saved_owner else {}),
            **({"full_text_file": full_file} if full_file else {}),
            **({"attachments": attachment_dicts(items)} if items else {}),
        }
        write_json(path, mine, ensure_ascii=False, indent=2)

    project_lead.add_receipt(
        state, pid, butler_asks.MEMBER_ASK_KIND, receipt_text, thread=topic, at=now,
        message_id=mid, receipt_id=rid, job=key,
    )

    def bump(data):
        data["owner_at"] = now
        data["wakes"] = project_loop.stepped_in(data)
        if projects.folded(data):
            project_loop.reopen(data)

    try:
        projects.update(state, pid, bump)
    except (KeyError, ValueError, OSError) as exc:
        gateway.runtime.log(f"member ask project bump failed project={pid[:8]}: {type(exc).__name__}")

    butler_asks.notify_web(gateway, topic)
    notice = butler_asks.LEAD_HANDED_LINE.format(project_name=pname, ask=cut(ask["ask"], 80))
    try:
        butler_asks.send_topic_receipt(
            gateway, state, job, ctx, topic, chat, notice, gateway.voice.key("member-ask-sent", key),
        )
    except Exception as exc:  # noqa: BLE001 - inbox receipt is already persisted
        gateway.runtime.log(f"member ask notice not sent job=#{record.get('job_id')}: {type(exc).__name__}")
    gateway.runtime.log(f"member ask handed to lead job=#{record.get('job_id')} topic={topic[-8:]} project={pid[:8]}")
    return True


def collect(gateway, job, ctx) -> bool:
    """After a member topic's runner exited: hand ``ask_lead`` (or an in-project ``ask_butler`` with ``back: true``)
    directly to its active project's lead. Never raises; returns True when handled so ``butler_asks.collect`` skips."""
    if getattr(gateway.runtime, "in_runner", False):
        return False
    try:
        if not projects.enabled():
            return False
        record = find_job_record(ctx.state_dir, str(getattr(job, "message_id", "") or ""))
        if not record:
            return False
        topic = str(record.get("topic_id") or "")
        chat = str(record.get("chat_id") or "")
        proj = butler_asks.member_project(ctx.state_dir, topic, chat)
        cp_path = str(record.get("checkpoint_path") or "")
        cp = read_checkpoint(Path(cp_path)) if cp_path else {}
        if not proj:
            if butler_asks.wanted_lead(cp) is not None:
                found = projects.topic_project(Path(ctx.state_dir), topic) if topic else None
                proj_state = ""
                if found is not None and found.role == projects.MEMBER:
                    proj_state = str(projects.read_record(Path(ctx.state_dir), found.id).get("state") or "missing")
                gateway.runtime.log(
                    f"member ask ignored reason=project-inactive state={proj_state or 'none'} "
                    f"job=#{record.get('job_id')} topic={topic[-8:]}"
                )
            return False
        ask, redirected = _pick_member_ask(cp)
        if not ask:
            return False
        return hand_on_lead(gateway, job, ctx, record, proj, ask, redirected=redirected)
    except Exception as exc:  # noqa: BLE001 - the turn's ending goes on; the checkpoint keeps the ask
        gateway.runtime.log(f"member ask collect failed job=#{getattr(job, 'job_id', '?')}: "
                            f"{type(exc).__name__}: {cut(str(exc), 200)}")
        return False


def _lead_taken_asks(state: Path, pid: str, chain: list[tuple[str, dict]]) -> list[dict]:
    seen, found = set(), []
    for k, _ in chain:
        for row in butler_asks.taken_member_asks(state, pid, k):
            ask_key = row["ask_key"]
            if ask_key and ask_key not in seen:
                seen.add(ask_key)
                found.append(row)
    return found


def answered(gateway, job, ctx) -> None:
    """After a project lead turn (or its owner-answered ``answer-`` / retry continuation) that took a ``member_ask``
    reaches ``waiting_user``, ``done`` (authorized), or terminal failure: update the ``butler-asks`` record lifecycle
    and post a concise one-line status receipt back to the asking member topic's thread (never writing to project inbox
    or history.jsonl)."""
    if getattr(gateway.runtime, "in_runner", False) or not projects.enabled():
        return
    should_reconcile = False
    try:
        state = Path(ctx.state_dir)
        current_id = str(getattr(job, "message_id", "") or "")
        record = find_job_record(state, current_id) or {}
        if not record:
            return
        lead_topic = str(record.get("topic_id") or "")
        chat = str(record.get("chat_id") or "")
        if not butler_asks.is_lead_topic(state, lead_topic, chat):
            return
        should_reconcile = True
        proj = butler_asks.lead_project(state, lead_topic, chat)
        pid = str(proj.get("id") or "")
        if not pid:
            return
        current_key = str(record.get("key") or job_key(current_id, getattr(job, "job_id", 0)))
        _, _, chain = butler_asks.handover_chain(state, current_key)
        taken = _lead_taken_asks(state, pid, chain)
        if not taken:
            return
        pname = cut(" ".join(str(proj.get("name") or "").split()), projects.NAME_CHARS) or "专项"
        status = str(record.get("status") or "")
        now = time.time()
        opened = butler_asks.opened_topics_for_chain(state, [k for k, _ in chain])

        for row in taken:
            receipt, mine, ask_key = row["receipt"], row["ask"], row["ask_key"]
            if not mine or mine.get("target") != butler_asks.TARGET_LEAD:
                continue
            if mine.get("lifecycle") == "done" and status != "done":
                continue
            topic = str(receipt.get("thread") or "")
            if not topic:
                topic = str(mine.get("topic_id") or "")
            if not topic:
                continue
            label = butler_asks.asker_label(state, topic, chat)
            if status == "waiting_user":
                wq = butler_asks.waiting_question_info(state, current_key)
                heads = "；".join(wq.get("headers") or ())
                line = (butler_asks.LEAD_WAITING_LINE.format(project_name=pname, label=label, text=cut(heads, 120))
                        if heads else butler_asks.LEAD_WAITING_PLAIN.format(project_name=pname, label=label))
                butler_asks.update_lifecycle(
                    state, ask_key, topic, lifecycle="waiting_user", job_key_str=current_key, now=now,
                    receipt_line=line, detail={"opened_topics": opened, "waiting_question": wq},
                    target=butler_asks.TARGET_LEAD,
                )
                butler_asks.notify_web(gateway, topic)
                butler_asks.send_topic_receipt(
                    gateway, state, job, ctx, topic, chat, line,
                    gateway.voice.key("lead-ask-waiting", f"{ask_key[:16]}-{current_key[:16]}"),
                )
            elif status == "done" and record.get("verified_reply_authorized"):
                opened_words = butler_asks.format_opened_topics(opened)
                reply_text = butler_asks.saved_reply(gateway, record)
                if opened_words:
                    body = opened_words + ("，做完会自动交回这里" if mine.get("back") and turn_source.enabled() else "")
                else:
                    body = reply_text
                if not body:
                    continue
                line = butler_asks.LEAD_ANSWERED_LINE.format(
                    project_name=pname, label=label, text=butler_asks.receipt_text(body),
                )
                butler_asks.update_lifecycle(
                    state, ask_key, topic, lifecycle="done", job_key_str=current_key, now=now,
                    receipt_line=line, detail={"opened_topics": opened}, answer_line=line,
                    target=butler_asks.TARGET_LEAD,
                )
                butler_asks.notify_web(gateway, topic)
                butler_asks.send_topic_receipt(
                    gateway, state, job, ctx, topic, chat, line,
                    gateway.voice.key("lead-ask-answered", f"{ask_key[:16]}-{current_key[:16]}"),
                )
            elif status in butler_asks.FAILED_STATUSES:
                if retry_pending(record, include_queued=True) or retry_queued(record) or record.get("retried_by"):
                    continue
                reason = butler_asks.failed_reason(record, butler_asks.TARGET_LEAD)
                line = butler_asks.LEAD_FAILED_LINE.format(project_name=pname, label=label, text=reason)
                butler_asks.update_lifecycle(
                    state, ask_key, topic, lifecycle="failed", job_key_str=current_key, now=now,
                    receipt_line=line, detail={"opened_topics": opened, "failure_reason": reason},
                    target=butler_asks.TARGET_LEAD,
                )
                butler_asks.notify_web(gateway, topic)
                butler_asks.send_topic_receipt(
                    gateway, state, job, ctx, topic, chat, line,
                    gateway.voice.key("lead-ask-failed", f"{ask_key[:16]}-{current_key[:16]}"),
                )
    except Exception as exc:  # noqa: BLE001 - lead turn's ending goes on
        gateway.runtime.log(f"member ask answer sync failed job=#{getattr(job, 'job_id', '?')}: "
                            f"{type(exc).__name__}: {cut(str(exc), 160)}")
    finally:
        if should_reconcile:
            try:
                butler_asks.reconcile_waiting(gateway, ctx, target=butler_asks.TARGET_LEAD)
            except Exception as exc:  # noqa: BLE001 - reconcile stays isolated from lead turn ending
                gateway.runtime.log(f"member ask reconcile failed job=#{getattr(job, 'job_id', '?')}: "
                                    f"{type(exc).__name__}: {cut(str(exc), 160)}")
