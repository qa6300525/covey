"""长命令 (covey bg) at the Bridge: turn-end claiming, 2 s /proc monitoring, 3 s batched wake-ups and stop controls.

A topic turn starts local 长命令 with ``covey bg start`` (or watches an external local PID with ``covey bg watch``),
writing only inside its own run directory ``<task_dir>/bg/<id>/``. At turn end (``after_runner``, called alongside
app/panels/revisits.py from app/butler/butler_relay.py and detached.end_stranded), the Bridge claims those commands
under authoritative job ownership (``topic_id`` / ``chat_id`` / ``key`` from the Bridge's job record, never from
``bg.json``), re-checks core/topic_wake.py eligibility, executes cross-turn ``pending_bridge`` stop marks after 4-point
ownership verification, and enforces the owner-stop rule: stopping a turn stops only the 长命令 launched by that turn,
while earlier turns' 长命令 keep running and wake the topic on exit.

One background thread (``BgCommands``) loads ``<state_dir>/bg/*.json`` at startup, polls ``/proc/<PID>/stat`` and
``boot_id`` every 2 seconds without touching network storage while commands remain alive, classifies vanished processes
fail-closed via ``exit.json`` (or reboot / external watch), and batches ended commands over a 3-second window into a
single ``turn_source.BRIDGE_WAKE`` turn once the topic is idle and not waiting for the owner (``core/waiting.py``
``waiting_on`` with ``has_revisit=False`` so revisits and 长命令 never deadlock). Reported records are deleted only
after the wake turn finishes normally; failures, interruptions and lost wakes back off and retry. Quiet replies
(``"unchanged": true``) are allowed only while other 长命令 remain running — never on the final command's wake turn.
"""
from __future__ import annotations

import dataclasses
import threading
import time
import weakref
from dataclasses import dataclass
from pathlib import Path

from covey.app.panels import revisits
from covey.core import bg, procfs, revisits as revisit_records, topic_wake, turn_source, waiting
from covey.core.board_read import launch_form
from covey.core.checkpoint import read_checkpoint
from covey.core.history_storage import append_history
from covey.core.jobs import (find_job_record, job_field, job_key, owner_stopped, select_job_records,
                             topic_job_records)
from covey.core.loops import every
from covey.core.memory_words import owner_chat
from covey.core.run_dir import run_dir
from covey.core.statuses import ENDED, retry_pending, retry_queued
from covey.core.store import directory_store
from covey.core.topics import load_topic, remember_topic_message

TICK = 2.0  # Seconds between /proc polls on the single monitor thread.
BATCH_SECONDS = 3.0  # Coalescing window after the latest ended command before firing a wake turn.
RETRY = 60.0  # Base backoff seconds when enqueue fails or a wake turn terminates abnormally.
MAX_RETRY_BACKOFF = 300.0
LOST = 120.0  # Seconds a fired wake turn may lack a job record before being re-queued.
MAX_TRIES = 5  # Wake attempts before giving up on a permanently un-queueable topic.
MAX_WAKE_ITEMS = 8  # Maximum ended (or running) commands expanded in one wake prompt.
MAX_CMD_CHARS = 120
HOPS = 8  # Automatic retry hops followed from a bg-wake turn.

REMAINING_STOP_NOTE = "这个话题还有 {n} 条长命令在跑，跑完会叫醒；要停在网页上点停掉或在话题里说一声。"
# How long a command must be to come here is the constraints' wait line's (app/prompts.py long_wait: a local test or build
# within ten minutes stays in the foreground), said once there, not again here.
BG_RULE = (
    "本机长命令：用 covey bg start --label 名字 -- 命令 启动，"
    "跑完带退出码和日志自动叫醒（每小时超时提醒不杀进程，--timeout-hook 设秒或 0 关），不用 revisit/sleep 守着。"
    "查停用 list/stop，盯或取消外部进程用 watch/unwatch。"
)

_LIVE_MANAGERS: weakref.WeakSet[BgCommands] = weakref.WeakSet()
_LIVE_LOCK = threading.Lock()


@dataclass(frozen=True)
class BgCommandView:
    """Read-only snapshot of one tracked 长命令 with stat-only log activity, for web and board consumers."""

    item: bg.BgCommand
    log_activity: bg.LogActivity
    elapsed_seconds: float
    can_stop: bool


@dataclass(frozen=True)
class StopCommandResult:
    """Structured outcome of stopping one managed 长命令 after 4-point ownership verification."""

    ok: bool
    stopped: bool
    already_exited: bool = False
    forced: bool = False
    message: str = ""


def _notify_managers(state_dir: Path | str, topic_id: str, record: bg.TopicBgRecord | None) -> None:
    resolved = str(Path(state_dir).resolve())
    with _LIVE_LOCK:
        managers = list(_LIVE_MANAGERS)
    for mgr in managers:
        mgr.sync_if_matching(resolved, topic_id, record)


def _retry_delay(tries: int) -> float:
    return min(RETRY * max(1, int(tries)), MAX_RETRY_BACKOFF)


def _format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return f"{total} 秒"
    minutes, rem_sec = divmod(total, 60)
    if minutes < 10 and rem_sec:
        return f"{minutes} 分 {rem_sec} 秒"
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, rem_min = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} 小时 {rem_min} 分钟" if rem_min else f"{hours} 小时"
    days, rem_hr = divmod(hours, 24)
    return f"{days} 天 {rem_hr} 小时" if rem_hr else f"{days} 天"


def _format_clock(ts: float, now: float) -> str:
    target = time.localtime(ts)
    today = time.localtime(now)
    if (target.tm_year, target.tm_mon, target.tm_mday) == (today.tm_year, today.tm_mon, today.tm_mday):
        return time.strftime("%H:%M", target)
    return time.strftime("%m-%d %H:%M", target)


def is_bg_wake_turn(record) -> bool:
    """Whether ``record`` is a Bridge-initiated 长命令 wake turn (stamped ``BRIDGE_WAKE`` with ``bg-wake-`` id)."""
    message = str((record or {}).get("message_id") or "")
    return bg.is_bg_wake(message) and turn_source.kind(record) == turn_source.BRIDGE_WAKE


def lineage(state: Path, record: dict) -> tuple[str, dict, bool]:
    """``(wake_message_id, settled_record, waiting_for_retry)`` for ``record`` or its automatic retry chain.

    Follows ``retry_of`` back to the original ``bg-wake-`` turn and forward to its latest retry, matching
    ``app/panels/revisits.py`` ``lineage``. When ``record`` is not part of a bg-wake chain, returns
    ``(record.message_id, record, False)``.
    """
    origin = record
    for _ in range(HOPS):
        prev_key = origin.get("retry_of")
        before = find_job_record(state, prev_key) if prev_key else None
        if before is None:
            break
        origin = before
    message = str(origin.get("message_id") or "")
    if not is_bg_wake_turn(origin):
        return str(record.get("message_id") or ""), record, False
    current = origin
    for _ in range(HOPS):
        if retry_pending(current):
            return message, current, True
        if not retry_queued(current):
            break
        found = select_job_records(state, lambda row, key=current["key"]: row.get("retry_of") == key)
        if not found or found[0].get("status") not in ENDED:
            return message, current, True
        current = found[0]
    return message, current, False


def wake_text(ended_items: list[bg.BgCommand] | tuple[bg.BgCommand, ...],
              running_items: list[bg.BgCommand] | tuple[bg.BgCommand, ...] = (),
              now: float | None = None,
              timed_out_items: list[bg.BgCommand] | tuple[bg.BgCommand, ...] = ()) -> str:
    """Format the ``[Bridge 叫醒]`` prompt for completed, timed-out and still-running 长命令 without reading logs."""
    now_ts = time.time() if now is None else float(now)
    lines: list[str] = []
    if ended_items:
        lines.append("[Bridge 叫醒] 这个话题起的长命令有结束的了：")
        for item in ended_items[:MAX_WAKE_ITEMS]:
            tag = f"「{item.label}」" if item.label else ""
            status = bg.describe_end(item.state, item.end_reason, item.rc)
            if item.state == bg.STATE_EXITED and bg.likely_signal(item.rc) == 9:
                status += "（看任务卡上有没有内存告警）"
            end_ts = item.ended_at if item.ended_at and item.ended_at > 0 else now_ts
            duration = _format_duration(max(0.0, end_ts - item.started_at))
            end_clock = _format_clock(end_ts, now_ts)
            head = f"{item.id}{tag} {status}，跑了 {duration}，{end_clock} 结束"
            details: list[str] = []
            if item.command_text:
                cmd = item.command_text if len(item.command_text) <= MAX_CMD_CHARS else item.command_text[:MAX_CMD_CHARS] + "…"
                details.append(f"命令 {cmd}")
            if item.log_path:
                act = bg.log_activity(item.log_path, now=now_ts)
                details.append(f"日志 {item.log_path}（{bg.format_log_activity(act)}）")
            lines.append("- " + head + ("；" + "；".join(details) if details else ""))
        if len(ended_items) > MAX_WAKE_ITEMS:
            lines.append(f"- 还有 {len(ended_items) - MAX_WAKE_ITEMS} 条已结束的长命令未展开（可用 covey bg list 查看）。")

    if timed_out_items:
        lines.append(
            "以下长命令已超时未结束（进程仍在运行，未停掉），请巡检是否卡住："
            if ended_items else
            "[Bridge 叫醒] 这个话题起的长命令已超时未结束（进程仍在运行，未停掉），请巡检是否卡住："
        )
        for item in timed_out_items[:MAX_WAKE_ITEMS]:
            tag = f"「{item.label}」" if item.label else ""
            elapsed = _format_duration(max(0.0, now_ts - item.started_at))
            interval = _format_duration(item.timeout_hook_seconds)
            count = max(1, int(item.hook_count))
            head = f"{item.id}{tag} 仍在运行（第 {count} 次超时提醒，阈值 {interval}），已跑 {elapsed}，PID {item.pid}"
            details = []
            if item.command_text:
                cmd = item.command_text if len(item.command_text) <= MAX_CMD_CHARS else item.command_text[:MAX_CMD_CHARS] + "…"
                details.append(f"命令 {cmd}")
            if item.log_path:
                act = bg.log_activity(item.log_path, now=now_ts)
                details.append(f"日志 {item.log_path}（{bg.format_log_activity(act)}）")
            lines.append("- " + head + ("；" + "；".join(details) if details else ""))
        if len(timed_out_items) > MAX_WAKE_ITEMS:
            lines.append(f"- 还有 {len(timed_out_items) - MAX_WAKE_ITEMS} 条超时提醒未展开（可用 covey bg list 查看）。")

    if running_items:
        lines.append("还在跑的长命令（结束时会再叫醒你）：")
        for item in running_items[:MAX_WAKE_ITEMS]:
            tag = f"「{item.label}」" if item.label else ""
            elapsed = _format_duration(max(0.0, now_ts - item.started_at))
            log_part = ""
            if item.log_path:
                act = bg.log_activity(item.log_path, now=now_ts)
                log_part = f"，日志 {bg.format_log_activity(act)}"
            lines.append(f"- {item.id}{tag}，已跑 {elapsed}{log_part}")
        if len(running_items) > MAX_WAKE_ITEMS:
            lines.append(f"- 还有 {len(running_items) - MAX_WAKE_ITEMS} 条仍在运行。")

    if timed_out_items and not ended_items:
        lines.append('请检查进程状态和日志活跃度判断是在推进还是卡死（进程仍在跑，结束后还会自动叫醒）；不用写 revisit。'
                     '如果一切正常无需打扰用户，可以在检查点写 "unchanged": true 静音留档。')
    elif running_items or timed_out_items:
        lines.append('先看日志末尾判断结果，照常回复；不用写 revisit。如果这次结束的没有需要告诉用户的新进展，'
                     '可以在检查点写 "unchanged": true 静音留档。')
    else:
        lines.append("先看日志末尾判断结果，照常回复；不用写 revisit。这是最后一条结束的长命令，请照常回复用户（本轮不会静音）。")
    return "\n".join(lines)


def _topic_ineligible(state_dir: Path | str, topic_id: str, chat_id: str) -> str:
    """Non-empty reason when a topic must not hold 长命令 records; '' when allowed or transiently unreadable."""
    if not owner_chat(state_dir):
        return ""
    refusal = topic_wake.bg_refusal(state_dir, topic_id, chat_id)
    if not refusal or refusal == topic_wake.UNREAD:
        return ""
    return refusal


def drop_for_project(state_dir: Path | str, topic_id: str, log=None) -> bool:
    """Drop a topic's 长命令 record when joining/becoming a project makes it ineligible; leave processes untouched.

    Project member topics keep their 长命令 when ``topic_wake.bg_refusal`` allows them (话题优先 on).
    Topics becoming a project lead or butler family have their records cleared with one log line. Never raises.
    """
    try:
        if not state_dir or not topic_id:
            return False
        record = bg.read_topic_record(state_dir, topic_id)
        if not record.items:
            return False
        refusal = _topic_ineligible(state_dir, topic_id, record.chat_id)
        if not refusal:
            return False
        return purge(state_dir, record, log=log)
    except Exception as exc:  # noqa: BLE001 - project transition never fails because of bg record cleanup
        if log is not None:
            log(f"bg drop_for_project failed topic={str(topic_id)[-8:]}: {type(exc).__name__}")
        return False


def purge(state_dir: Path | str, record: bg.TopicBgRecord, log=None) -> bool:
    """Remove ``record`` when its topic is no longer eligible (lead, butler, retired, etc.), leaving processes running."""
    topic_id, chat_id = record.topic_id, record.chat_id
    removed = []

    def edit(current: bg.TopicBgRecord):
        if not current.items:
            return None
        removed.append(len(current.items))
        return None

    try:
        refusal = _topic_ineligible(state_dir, topic_id, chat_id)
        if not refusal:
            return False
        bg.change_topic_record(state_dir, topic_id, edit)
        _notify_managers(state_dir, topic_id, None)
    except Exception as exc:  # noqa: BLE001 - cleanup is isolated
        if log is not None:
            log(f"bg purge failed topic={str(topic_id)[-8:]}: {type(exc).__name__}")
        return False
    if removed and log is not None:
        log(f"bg records removed topic={topic_id[-8:]} count={removed[0]} (processes kept): {refusal}")
    return bool(removed)


def _stop_verified_item(item: bg.BgCommand, log=None, label: str = "bg") -> tuple[bool, bool, bool, str]:
    """Verify 4-point ownership and stop ``item``'s command process group outside any record lock.

    Returns ``(ok, already_exited, forced, detail)``.
    """
    check = bg.verify_stop_target(item)
    if check.already_exited:
        return True, True, False, check.reason or "进程已结束"
    if not check.ok:
        if log is not None:
            log(f"{label} stop refused id={item.id}: {check.reason}")
        return False, False, False, check.reason
    outcome = bg.stop_process_group(check.pgid, session_id=item.pid, grace=bg.STOP_GRACE)
    if outcome.stopped:
        if log is not None:
            log(f"{label} stopped id={item.id} pgid={check.pgid} forced={outcome.forced}")
        return True, outcome.already_exited, outcome.forced, ""
    detail = outcome.error or "进程组未在超时内退出"
    if log is not None:
        log(f"{label} stop incomplete id={item.id} pgid={check.pgid}: {detail}")
    return False, False, outcome.forced, detail


def list_topic_commands(state_dir: Path | str, topic_id: str, now: float | None = None) -> list[BgCommandView]:
    """Read-only active 长命令 list for ``topic_id`` with stat-only ``log_activity``, for web and board views."""
    if not state_dir or not topic_id:
        return []
    record = bg.read_topic_record(state_dir, topic_id)
    if not record.items or _topic_ineligible(state_dir, topic_id, record.chat_id):
        return []
    now_ts = time.time() if now is None else float(now)
    views: list[BgCommandView] = []
    for item in record.items:
        if item.seen or item.stopped or item.state == bg.STATE_STOPPED:
            continue
        act = bg.log_activity(item.log_path, now=now_ts) if item.log_path else bg.LogActivity(exists=False)
        end_ref = item.ended_at if (item.state != bg.STATE_RUNNING and item.ended_at) else now_ts
        views.append(BgCommandView(
            item=item,
            log_activity=act,
            elapsed_seconds=max(0.0, end_ref - item.started_at),
            can_stop=(item.kind == bg.KIND_MANAGED and item.state == bg.STATE_RUNNING),
        ))
    return views


def list_active(state_dir: Path | str, chat_id: str = "", now: float | None = None) -> dict[str, list[BgCommandView]]:
    """Read-only active 长命令 grouped by ``topic_id`` (optionally filtered to ``chat_id``)."""
    if not state_dir:
        return {}
    now_ts = time.time() if now is None else float(now)
    grouped: dict[str, list[BgCommandView]] = {}
    for record in bg.all_topic_records(state_dir):
        if chat_id and record.chat_id != chat_id:
            continue
        views = list_topic_commands(state_dir, record.topic_id, now=now_ts)
        if views:
            grouped[record.topic_id] = views
    return grouped


def stop_command(state_dir: Path | str, topic_id: str, bg_id: str, log=None) -> StopCommandResult:
    """Stop one tracked managed 长命令 for ``topic_id`` after 4-point ownership verification.

    Refuses ``KIND_WATCH`` (external) commands without sending signals. Removes the stopped record so it never wakes.
    """
    if not state_dir or not topic_id or not bg.valid_id(bg_id):
        return StopCommandResult(ok=False, stopped=False, message="长命令编号或话题无效")
    record = bg.read_topic_record(state_dir, topic_id)
    target = next((item for item in record.items if item.id == bg_id), None)
    if target is None:
        return StopCommandResult(ok=False, stopped=False, message=f"这个话题里找不到长命令 {bg_id}")
    if target.kind == bg.KIND_WATCH:
        return StopCommandResult(ok=False, stopped=False, message="外部进程（watch）不是 Covey 启动的，不支持停掉")

    def drop_target(current: bg.TopicBgRecord):
        kept = tuple(item for item in current.items if item.id != bg_id)
        return dataclasses.replace(current, items=kept) if kept else None

    if target.state != bg.STATE_RUNNING:
        updated = bg.change_topic_record(state_dir, topic_id, drop_target)
        _notify_managers(state_dir, topic_id, updated)
        if log is not None:
            log(f"bg stopped already-ended topic={topic_id[-8:]} id={bg_id}")
        return StopCommandResult(ok=True, stopped=True, already_exited=True, message="这条长命令已经结束了，已取消后续叫醒")

    ok, already_exited, forced, detail = _stop_verified_item(target, log=log, label=f"bg topic={topic_id[-8:]}")
    if not ok:
        return StopCommandResult(ok=False, stopped=False, message=f"核验未通过，拒绝停掉：{detail}")
    updated = bg.change_topic_record(state_dir, topic_id, drop_target)
    _notify_managers(state_dir, topic_id, updated)
    if already_exited:
        return StopCommandResult(ok=True, stopped=True, already_exited=True, message="这条长命令已经结束了，已取消后续叫醒")
    return StopCommandResult(ok=True, stopped=True, forced=forced,
                             message="已强制停掉" if forced else "已停掉")


def unwatch_command(state_dir: Path | str, topic_id: str, bg_id: str, log=None) -> StopCommandResult:
    """Remove one external ``watch`` record for ``topic_id`` without sending any signal to the external process."""
    if not state_dir or not topic_id or not bg.valid_id(bg_id):
        return StopCommandResult(ok=False, stopped=False, message="长命令编号或话题无效")
    record = bg.read_topic_record(state_dir, topic_id)
    target = next((item for item in record.items if item.id == bg_id), None)
    if target is None:
        return StopCommandResult(ok=False, stopped=False, message=f"这个话题里找不到长命令 {bg_id}")
    if target.kind != bg.KIND_WATCH:
        return StopCommandResult(ok=False, stopped=False, message="这是 Covey 启动的托管长命令，不支持只取消监听；要停掉请用停掉操作")

    def drop_watch(current: bg.TopicBgRecord):
        kept = tuple(item for item in current.items if not (item.id == bg_id and item.kind == bg.KIND_WATCH))
        return dataclasses.replace(current, items=kept) if kept else None

    updated = bg.change_topic_record(state_dir, topic_id, drop_watch)
    _notify_managers(state_dir, topic_id, updated)
    if log is not None:
        log(f"bg unwatched topic={topic_id[-8:]} id={bg_id} (process untouched)")
    return StopCommandResult(ok=True, stopped=False, message="已取消监听外部进程（原进程保持运行未发信号）")


def remaining_running_count(state_dir: Path | str, topic_id: str, exclude_task_dir: Path | str | None = None) -> int:
    """How many earlier turns' 长命令 of ``topic_id`` are still alive and running (excluding ``exclude_task_dir``)."""
    if not state_dir or not topic_id:
        return 0
    try:
        record = bg.read_topic_record(state_dir, topic_id)
        if not record.items or _topic_ineligible(state_dir, topic_id, record.chat_id):
            return 0
        excluded = str(Path(exclude_task_dir).absolute()) if exclude_task_dir else ""
        try:
            boot = procfs.boot_id()
        except OSError:
            boot = ""
        count = 0
        for item in record.items:
            if item.state != bg.STATE_RUNNING or item.seen or item.stopped:
                continue
            if excluded and item.task_dir and str(Path(item.task_dir).absolute()) == excluded:
                continue
            alive, _ = bg.probe_identity(item, boot)
            if alive:
                count += 1
        return count
    except Exception:  # noqa: BLE001 - stop receipt still goes out without the hint
        return 0


def remaining_stop_note(state_dir: Path | str, topic_id: str, exclude_task_dir: Path | str | None = None) -> str:
    """Append-on-stop sentence when earlier turns' 长命令 are still running; '' when none remain."""
    count = remaining_running_count(state_dir, topic_id, exclude_task_dir)
    return REMAINING_STOP_NOTE.format(n=count) if count > 0 else ""


def _other_running_exists(state: Path, topic_id: str, wake_msg: str, turn_task_dir: Path | None) -> bool:
    """Whether ``topic_id`` still has at least one running 长命令 outside the commands reported by ``wake_msg``."""
    try:
        boot = procfs.boot_id()
    except OSError:
        boot = ""
    current = bg.read_topic_record(state, topic_id)
    for item in current.items:
        if ((item.wake_message_id == wake_msg and item.wake_kind != bg.WAKE_HOOK)
                or item.seen or item.stopped or item.state != bg.STATE_RUNNING):
            continue
        alive, _ = bg.probe_identity(item, boot)
        if alive:
            return True
    if turn_task_dir is not None:
        snap = bg.scan_turn_bg(turn_task_dir)
        seen_set = set(snap.seen_ids)
        unwatched_set = set(snap.unwatched_ids)
        stopped_set = {mark.id for mark in snap.stop_marks if mark.stopped or mark.pending_bridge}
        for item in snap.started:
            if item.seen or item.stopped or item.id in seen_set or item.id in stopped_set or item.id in unwatched_set:
                continue
            alive, _ = bg.probe_identity(item, boot)
            if alive:
                return True
    return False


def silent(delivery) -> bool:
    """Whether a ``bg-wake-`` turn's reply is kept back (``"unchanged": true``) while other 长命令 remain running.

    Never allows silence on the final completed 长命令 (when no other 长命令 is still running). Never raises.
    """
    job, turn = delivery.job, delivery.turn
    try:
        if (turn.status != "done" or getattr(turn, "verified_delivery", None) is None
                or getattr(turn.verified_outcome, "status", "") != "completed"):
            return False
        state = Path(delivery.ctx.state_dir)
        message_id = str(job_field(job, "message_id") or "")
        job_source = turn_source.of(job)
        fallback = {"message_id": message_id, **({turn_source.FIELD: job_source} if job_source is not None else {})}
        key = job_key(message_id, job_field(job, "job_id"))
        record = find_job_record(state, key) or fallback
        wake_msg, settled, _ = lineage(state, record)
        if not is_bg_wake_turn({"message_id": wake_msg, turn_source.FIELD: turn_source.of(settled)}):
            return False
        checkpoint = read_checkpoint(Path(job.checkpoint_path)) if job.checkpoint_path else {}
        if not revisit_records.unchanged(checkpoint):
            return False
        return _other_running_exists(state, job.topic_id, wake_msg, run_dir(state, key))
    except Exception as exc:  # noqa: BLE001 - the reply goes out as any turn's does
        delivery.runtime.log(f"bg wake reply not held back job=#{job_field(job, 'job_id')}: {type(exc).__name__}")
        return False


def quiet_turn(state_dir: Path | str, record: dict) -> bool:
    """Whether ended job ``record`` was a quiet ``bg-wake-`` turn (for project lead receipt suppression). Never raises."""
    try:
        if not state_dir or record.get("status") != "done":
            return False
        state = Path(state_dir)
        wake_msg, settled, waiting_retry = lineage(state, record)
        if waiting_retry or settled.get("status") != "done":
            return False
        if not is_bg_wake_turn({"message_id": wake_msg, turn_source.FIELD: turn_source.of(settled)}):
            return False
        path = str(settled.get("checkpoint_path") or "")
        checkpoint = read_checkpoint(Path(path)) if path else {}
        if not revisit_records.unchanged(checkpoint):
            return False
        topic_id = str(settled.get("topic_id") or "")
        if not topic_id:
            return False
        settled_key = str(settled.get("key") or job_key(str(settled.get("message_id") or ""), settled.get("job_id")))
        return _other_running_exists(state, topic_id, wake_msg, run_dir(state, settled_key))
    except Exception:  # noqa: BLE001 - receipt goes out as usual
        return False


def after_runner(log, state_dir, job, manager=None) -> None:
    """Bridge turn-end hook once ``job``'s runner exits (called beside ``revisits.after_runner``). Never raises."""
    try:
        if not state_dir:
            return
        state = Path(state_dir)
        key = job_key(str(job_field(job, "message_id") or ""), job_field(job, "job_id"))
        record = find_job_record(state, key) or {}
        if not record:
            return
        if not turn_source.behavior(record).own_delivery:
            return
        settle(log, state, record, manager=manager)
    except Exception as exc:  # noqa: BLE001 - turn end never depends on bg bookkeeping
        log(f"bg after_runner job #{job_field(job, 'job_id')} failed: {type(exc).__name__}")


def _settle_wake_outcome(settled_rec: dict) -> tuple[str, bool]:
    """Decide how a finished ``bg-wake-`` turn settles its reported records: ``('clear' | 'reschedule', keep_seen)``."""
    status = str(settled_rec.get("status") or "")
    delivery_ok = settled_rec.get("delivery_ok")
    normal_end = status in ("done", "waiting_user") and delivery_ok is not False
    owner_stop = status == "cancelled" and owner_stopped(settled_rec)
    if normal_end or owner_stop:
        quiet = False
        if status == "done" and delivery_ok is not False:
            cp_path = str(settled_rec.get("checkpoint_path") or "")
            checkpoint = read_checkpoint(Path(cp_path)) if cp_path else {}
            quiet = revisit_records.unchanged(checkpoint)
        return "clear", quiet
    return "reschedule", False


def _stop_targets_outside_lock(
    state: Path,
    topic_id: str,
    task_dir_str: str,
    snap: bg.TurnBgSnapshot,
    owner_cancel: bool,
    log,
) -> set[str]:
    """Stop this turn's own 长命令 on owner stop and fulfill cross-turn ``pending_bridge`` stop marks outside locks."""
    seen_set = set(snap.seen_ids)
    stopped_ids: set[str] = {mark.id for mark in snap.stop_marks if mark.stopped}
    pending_marks = [mark for mark in snap.stop_marks if mark.pending_bridge and not mark.stopped]

    if owner_cancel:
        for raw_item in snap.started:
            if raw_item.seen or raw_item.stopped or raw_item.id in seen_set or raw_item.id in stopped_ids:
                stopped_ids.add(raw_item.id)
                continue
            item = dataclasses.replace(raw_item, task_dir=task_dir_str)
            if item.kind == bg.KIND_WATCH:
                # External watch process is never signalled; do not register it on owner stop.
                stopped_ids.add(item.id)
                continue
            ok, _, _, _ = _stop_verified_item(item, log=log, label=f"bg owner-stop topic={topic_id[-8:]}")
            stopped_ids.add(item.id)
            if not ok:
                log(f"bg owner-stop skipped registration despite verification failure topic={topic_id[-8:]} id={item.id}")

    if pending_marks:
        existing = bg.read_topic_record(state, topic_id)
        by_id = {item.id: item for item in existing.items}
        for raw_item in snap.started:
            by_id.setdefault(raw_item.id, dataclasses.replace(raw_item, task_dir=task_dir_str))
        for mark in pending_marks:
            if mark.id in stopped_ids:
                continue
            target = by_id.get(mark.id)
            if target is None:
                stopped_ids.add(mark.id)
                continue
            if target.kind == bg.KIND_WATCH:
                log(f"bg pending stop refused (watch) topic={topic_id[-8:]} id={mark.id}")
                continue
            ok, _, _, _ = _stop_verified_item(target, log=log, label=f"bg pending-stop topic={topic_id[-8:]}")
            if ok:
                stopped_ids.add(mark.id)
    return stopped_ids


def settle(log, state: Path, record: dict, now: float | None = None, manager: BgCommands | None = None) -> None:
    """Settle one ended turn's 长命令 claims, cross-turn stop requests, owner-stop policy and wake acknowledgement."""
    topic_id = str(record.get("topic_id") or "")
    chat_id = str(record.get("chat_id") or "")
    status = str(record.get("status") or "")
    if not topic_id or status not in ENDED:
        return
    if not turn_source.behavior(record).own_delivery:
        return
    now_ts = time.time() if now is None else float(now)

    refusal = topic_wake.bg_refusal(state, topic_id, chat_id, job_record=record)
    if refusal and refusal != topic_wake.UNREAD:
        if bg.topic_path(state, topic_id).exists():
            existing = bg.read_topic_record(state, topic_id)
            if existing.items:
                purge(state, existing, log=log)
        return

    key = str(record.get("key") or job_key(str(record.get("message_id") or ""), record.get("job_id")))
    turn_dir = run_dir(state, key)
    turn_dir_str = str(turn_dir.absolute())
    snap = bg.scan_turn_bg(turn_dir)

    wake_msg, settled_rec, waiting_retry = lineage(state, record)
    is_wake = is_bg_wake_turn({"message_id": wake_msg, turn_source.FIELD: turn_source.of(settled_rec)})
    has_bg_file = bg.topic_path(state, topic_id).exists()
    if (not snap.started and not snap.seen_ids and not snap.stop_marks
            and not snap.unwatched_ids and not (is_wake and has_bg_file)):
        return

    owner_cancel = status == "cancelled" and owner_stopped(record)
    stopped_ids = _stop_targets_outside_lock(state, topic_id, turn_dir_str, snap, owner_cancel, log)
    seen_set = set(snap.seen_ids)
    unwatched_set = set(snap.unwatched_ids)

    wake_action, wants_keep_seen = "", False
    if is_wake and not waiting_retry:
        wake_action, wants_keep_seen = _settle_wake_outcome(settled_rec)

    logs: list[str] = []
    still_running_after = False

    def edit(current: bg.TopicBgRecord):
        nonlocal still_running_after
        kept: list[bg.BgCommand] = []
        existing_ids: set[str] = set()
        for item in current.items:
            if item.id in unwatched_set and item.kind == bg.KIND_WATCH:
                logs.append(f"bg unwatched topic={topic_id[-8:]} id={item.id} (process untouched)")
                continue
            if item.id in stopped_ids or item.id in seen_set:
                logs.append(f"bg removed stopped topic={topic_id[-8:]} id={item.id}")
                continue
            if owner_cancel and item.task_dir and str(Path(item.task_dir).absolute()) == turn_dir_str:
                logs.append(f"bg removed owner-stopped turn item topic={topic_id[-8:]} id={item.id}")
                continue
            if wake_action and item.wake_message_id == wake_msg:
                if item.wake_kind == bg.WAKE_HOOK:
                    if item.state in bg.ENDED_STATES:
                        # The command actually exited while the timeout-hook turn was running; keep it for terminal wake.
                        logs.append(f"bg hook wake cleared before terminal wake topic={topic_id[-8:]} id={item.id}")
                        item = dataclasses.replace(item, wake_message_id="", wake_kind="", wake_fired_at=None,
                                                   wake_after=None, wake_tries=0, hook_due_at=None)
                    elif wake_action == "clear":
                        logs.append(f"bg timeout hook cleared topic={topic_id[-8:]} id={item.id} "
                                    f"count={item.hook_count} message={wake_msg}")
                        item = dataclasses.replace(
                            item, wake_message_id="", wake_kind="", wake_fired_at=None, wake_after=None,
                            wake_tries=0, hook_due_at=None, last_hook_at=max(float(item.last_hook_at or 0.0), now_ts),
                        )
                    elif item.wake_tries >= MAX_TRIES:
                        logs.append(f"bg timeout hook dropped topic={topic_id[-8:]} id={item.id}: "
                                    f"failed {MAX_TRIES} times (keeping command)")
                        item = dataclasses.replace(
                            item, wake_message_id="", wake_kind="", wake_fired_at=None, wake_after=None,
                            wake_tries=0, hook_due_at=None, last_hook_at=max(float(item.last_hook_at or 0.0), now_ts),
                        )
                    else:
                        delay = _retry_delay(item.wake_tries)
                        logs.append(f"bg timeout hook rescheduled topic={topic_id[-8:]} id={item.id} "
                                    f"status={settled_rec.get('status')} next_in={int(delay)}s")
                        item = dataclasses.replace(item, wake_message_id="", wake_kind="",
                                                   wake_fired_at=None, wake_after=now_ts + delay)
                elif item.state in bg.ENDED_STATES:
                    if wake_action == "clear":
                        logs.append(f"bg cleared after wake topic={topic_id[-8:]} id={item.id} message={wake_msg}")
                        continue
                    if item.wake_tries >= MAX_TRIES:
                        logs.append(f"bg wake dropped topic={topic_id[-8:]} id={item.id}: failed {MAX_TRIES} times")
                        continue
                    delay = _retry_delay(item.wake_tries)
                    logs.append(f"bg wake rescheduled topic={topic_id[-8:]} id={item.id} "
                                f"status={settled_rec.get('status')} next_in={int(delay)}s")
                    item = dataclasses.replace(item, wake_message_id="", wake_kind="",
                                               wake_fired_at=None, wake_after=now_ts + delay)
            kept.append(item)
            existing_ids.add(item.id)

        if not owner_cancel:
            for raw_item in snap.started:
                if (raw_item.seen or raw_item.stopped or raw_item.id in seen_set
                        or raw_item.id in stopped_ids or raw_item.id in existing_ids
                        or (raw_item.id in unwatched_set and raw_item.kind == bg.KIND_WATCH)):
                    continue
                claimed = dataclasses.replace(raw_item, task_dir=turn_dir_str)
                kept.append(claimed)
                existing_ids.add(claimed.id)
                logs.append(f"bg claimed topic={topic_id[-8:]} id={claimed.id} pid={claimed.pid} kind={claimed.kind}")

        still_running_after = any(item.state == bg.STATE_RUNNING for item in kept)
        if not kept:
            return None
        return bg.TopicBgRecord(topic_id=topic_id, chat_id=chat_id or current.chat_id, items=tuple(kept))

    updated = bg.change_topic_record(state, topic_id, edit)
    if manager is not None:
        manager.track_record(topic_id, updated)
    _notify_managers(state, topic_id, updated)
    for line in logs:
        log(line)
    if wake_action == "clear" and wants_keep_seen and still_running_after:
        revisits.keep_seen(state, topic_id, chat_id, settled_rec)


class BgCommands:
    """Single-thread Bridge supervisor for 长命令 (app/unified.py PARTS ``bg_commands``).

    Restores persisted ``<state_dir>/bg/*.json`` at startup, polls ``/proc/<PID>/stat`` and ``boot_id`` every 2 s
    without network disk I/O while commands remain alive, and fires 3 s batched ``BRIDGE_WAKE`` turns once topics are
    idle and not waiting on the owner.
    """

    name = "bg-commands"

    def __init__(self, runtime, topics) -> None:
        self.runtime = runtime
        self.topics = topics
        self._lock = threading.Lock()
        self._loaded = False
        self._check_eligibility = True
        self._state_key = ""
        self._records: dict[str, bg.TopicBgRecord] = {}
        self.on_change = None  # Optional callback(topic_id) when a topic's 长命令 record changes (e.g. WebSync).
        with _LIVE_LOCK:
            _LIVE_MANAGERS.add(self)

    def threads(self):
        return ((self.name, self.run),)

    def run(self, ctx) -> None:
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def track_record(self, topic_id: str, record: bg.TopicBgRecord | None) -> None:
        """Incrementally update in-memory tracked records after a claim, stop, or settlement."""
        with self._lock:
            if record is None or not record.items:
                self._records.pop(topic_id, None)
            else:
                self._records[topic_id] = record
        hook = self.on_change
        if hook is not None and topic_id:
            try:
                hook(topic_id)
            except Exception as exc:  # noqa: BLE001 - web notification must not break bg supervision
                self.runtime.log(f"bg on_change failed topic={str(topic_id)[-8:]}: {type(exc).__name__}")

    def sync_if_matching(self, resolved_state: str, topic_id: str, record: bg.TopicBgRecord | None) -> None:
        """Update in-memory cache when an out-of-band writer mutated the same state directory."""
        state_dir = getattr(self.runtime, "state_dir", None)
        own_key = self._state_key or (str(Path(state_dir).resolve()) if state_dir else "")
        if own_key and own_key == resolved_state:
            self.track_record(topic_id, record)

    def reload(self, state_dir: Path | str) -> None:
        """Reload all persisted ``<state_dir>/bg/*.json`` into memory."""
        state = Path(state_dir)
        loaded = {rec.topic_id: rec for rec in bg.all_topic_records(state) if rec.items}
        with self._lock:
            self._state_key = str(state.resolve())
            self._records = loaded
            self._loaded = True
            self._check_eligibility = True

    def _ensure_loaded(self, state: Path) -> bool:
        """Load persisted records once on startup; returns True when eligibility should be verified on this pass."""
        resolved = str(state.resolve())
        with self._lock:
            if self._loaded and self._state_key == resolved:
                check = self._check_eligibility
                self._check_eligibility = False
                return check
        loaded = {rec.topic_id: rec for rec in bg.all_topic_records(state) if rec.items}
        with self._lock:
            self._state_key = resolved
            for topic_id, rec in loaded.items():
                self._records.setdefault(topic_id, rec)
            self._loaded = True
            self._check_eligibility = False
        return True

    def _resolve_state(self, state_dir: Path | str | None) -> Path | None:
        if state_dir is not None:
            return Path(state_dir)
        raw = getattr(self.runtime, "state_dir", None)
        return Path(raw) if raw else None

    def list_topic_commands(self, topic_id: str, state_dir: Path | str | None = None,
                            now: float | None = None) -> list[BgCommandView]:
        """List active 长命令 of ``topic_id`` with stat-only ``log_activity``."""
        state = self._resolve_state(state_dir)
        return list_topic_commands(state, topic_id, now=now) if state is not None else []

    def list_active(self, chat_id: str = "", state_dir: Path | str | None = None,
                    now: float | None = None) -> dict[str, list[BgCommandView]]:
        """List active 长命令 grouped by topic (optionally filtered to ``chat_id``)."""
        state = self._resolve_state(state_dir)
        return list_active(state, chat_id=chat_id, now=now) if state is not None else {}

    def stop_command(self, topic_id: str, bg_id: str, state_dir: Path | str | None = None) -> StopCommandResult:
        """Stop one managed 长命令 after 4-point ownership verification; refuses external watch commands."""
        state = self._resolve_state(state_dir)
        if state is None:
            return StopCommandResult(ok=False, stopped=False, message="缺少状态目录，无法停掉长命令")
        return stop_command(state, topic_id, bg_id, log=self.runtime.log)

    def unwatch_command(self, topic_id: str, bg_id: str, state_dir: Path | str | None = None) -> StopCommandResult:
        """Remove one external ``watch`` record without sending any signal; refuses managed commands."""
        state = self._resolve_state(state_dir)
        if state is None:
            return StopCommandResult(ok=False, stopped=False, message="缺少状态目录，无法取消监听")
        return unwatch_command(state, topic_id, bg_id, log=self.runtime.log)

    def tick(self, ctx, now: float | None = None) -> None:
        """One 2-second monitor pass: check /proc for running items, settle finished wakes, and fire batched wakes."""
        state = Path(ctx.state_dir)
        first_load = self._ensure_loaded(state)
        with self._lock:
            snapshot = list(self._records.items())
        if not snapshot:
            return
        now_ts = time.time() if now is None else float(now)
        try:
            current_boot = procfs.boot_id()
        except OSError:
            current_boot = ""
        for topic_id, record in snapshot:
            try:
                if first_load and _topic_ineligible(state, topic_id, record.chat_id):
                    purge(state, record, log=self.runtime.log)
                    continue
                record = self._poll_running(state, record, current_boot, now_ts)
                if record is None or not record.items:
                    continue
                self._advance_wake(state, record, now_ts)
            except Exception as exc:  # noqa: BLE001 - one topic never holds up the others
                self.runtime.log(f"bg monitor failed topic={topic_id[-8:]}: {type(exc).__name__}")

    def _poll_running(self, state: Path, record: bg.TopicBgRecord, current_boot: str,
                      now: float) -> bg.TopicBgRecord | None:
        """Check only local ``/proc`` for running items; touch disk ONLY on exit or periodic timeout-hook expiry."""
        transitions: dict[str, tuple[str, str, int | None, float]] = {}
        hook_triggers: dict[str, float] = {}
        for item in record.items:
            if item.state != bg.STATE_RUNNING:
                continue
            alive, rebooted = bg.probe_identity(item, current_boot)
            if alive:
                if (item.timeout_hook_seconds > 0 and not item.seen and not item.stopped
                        and not item.wake_message_id):
                    anchor = item.last_hook_at if item.last_hook_at is not None else item.started_at
                    if now - anchor >= item.timeout_hook_seconds:
                        hook_triggers[item.id] = now
                continue
            if item.kind == bg.KIND_WATCH:
                new_state, reason, rc, ended_ts = bg.classify_exit(
                    bg.KIND_WATCH, bg.ExitRead(bg.READ_MISSING), rebooted=rebooted)
            elif rebooted:
                new_state, reason, rc, ended_ts = bg.classify_exit(
                    bg.KIND_MANAGED, bg.ExitRead(bg.READ_MISSING), rebooted=True)
            else:
                exit_read = (bg.read_exit_steady(bg.run_bg_dir(item.task_dir, item.id))
                             if item.task_dir else bg.ExitRead(bg.READ_MISSING))
                new_state, reason, rc, ended_ts = bg.classify_exit(bg.KIND_MANAGED, exit_read, rebooted=False)
            transitions[item.id] = (new_state, reason, rc, ended_ts if ended_ts and ended_ts > 0 else now)
        if not transitions and not hook_triggers:
            return record

        logged: list[str] = []

        def edit(current: bg.TopicBgRecord):
            if not current.items:
                return None
            updated_items: list[bg.BgCommand] = []
            for item in current.items:
                change = transitions.get(item.id)
                if change is not None and item.state == bg.STATE_RUNNING:
                    new_state, reason, rc, ended_ts = change
                    # Terminal exit automatically supersedes any unconsumed timeout-hook reminder.
                    if not item.wake_message_id:
                        item = dataclasses.replace(
                            item, state=new_state, end_reason=reason, rc=rc, ended_at=ended_ts,
                            hook_due_at=None, wake_kind="", wake_tries=0, wake_after=None,
                        )
                    else:
                        item = dataclasses.replace(
                            item, state=new_state, end_reason=reason, rc=rc, ended_at=ended_ts, hook_due_at=None,
                        )
                    logged.append(f"bg ended topic={record.topic_id[-8:]} id={item.id} "
                                  f"state={new_state} reason={reason} rc={rc}")
                elif (item.id in hook_triggers and item.state == bg.STATE_RUNNING
                        and item.timeout_hook_seconds > 0 and not item.seen and not item.stopped
                        and not item.wake_message_id):
                    trigger_now = hook_triggers[item.id]
                    anchor = item.last_hook_at if item.last_hook_at is not None else item.started_at
                    if trigger_now - anchor >= item.timeout_hook_seconds:
                        # Collapse multiple elapsed periods into one fresh pending reminder.
                        next_count = item.hook_count + 1
                        item = dataclasses.replace(
                            item, hook_count=next_count, last_hook_at=trigger_now, hook_due_at=trigger_now,
                        )
                        logged.append(f"bg timeout hook due topic={record.topic_id[-8:]} id={item.id} "
                                      f"count={next_count} elapsed={int(max(0.0, trigger_now - item.started_at))}s")
                updated_items.append(item)
            return dataclasses.replace(current, items=tuple(updated_items))

        updated = bg.change_topic_record(state, record.topic_id, edit)
        self.track_record(record.topic_id, updated)
        for line in logged:
            self.runtime.log(line)
        return updated

    def _advance_wake(self, state: Path, record: bg.TopicBgRecord, now: float) -> None:
        """Settle an in-flight wake turn if done/lost, or fire a 3-second batched wake when ready."""
        topic_id, chat_id = record.topic_id, record.chat_id
        fired = [item for item in record.items if item.wake_message_id]
        if fired:
            self._check_fired(state, record, fired, now)
            return

        pending = [
            item for item in record.items
            if not item.seen and not item.stopped and (
                item.state in (bg.STATE_EXITED, bg.STATE_ABNORMAL)
                or (item.state == bg.STATE_RUNNING and item.hook_due_at is not None)
            )
        ]
        if not pending:
            return
        if not self._batch_ready(pending, now):
            return
        if _topic_ineligible(state, topic_id, chat_id):
            purge(state, record, log=self.runtime.log)
            return
        if not owner_chat(state):
            return
        if topic_wake.bg_refusal(state, topic_id, chat_id) == topic_wake.UNREAD:
            return
        if self.busy(state, topic_id, chat_id):
            return
        self.fire(state, record, now)

    @staticmethod
    def _batch_ready(pending: list[bg.BgCommand], now: float) -> bool:
        """Whether the 3-second coalescing window (or retry backoff) has elapsed for ``pending``."""
        fresh = [item for item in pending if item.wake_after is None]
        if fresh:
            latest_event = max(
                float((item.ended_at if item.state in bg.ENDED_STATES else item.hook_due_at) or 0.0)
                for item in fresh
            )
            return now - latest_event >= BATCH_SECONDS
        earliest_retry = min(float(item.wake_after or 0.0) for item in pending)
        return now >= earliest_retry

    def _check_fired(self, state: Path, record: bg.TopicBgRecord, fired: list[bg.BgCommand], now: float) -> None:
        """Recover a fired wake turn whose job was lost before enqueue or ended while no Bridge watched."""
        topic_id, chat_id = record.topic_id, record.chat_id
        if self.runtime.jobs.open_in_topic(topic_id, chat_id):
            return
        wake_msg = fired[0].wake_message_id
        job = find_job_record(state, wake_msg)
        if job is None:
            fired_at = min(float(item.wake_fired_at or 0.0) for item in fired)
            if now - fired_at <= LOST:
                return
            dropped: list[str] = []
            dropped_hooks: list[str] = []

            def release_lost(current: bg.TopicBgRecord):
                kept: list[bg.BgCommand] = []
                for item in current.items:
                    if item.wake_message_id == wake_msg:
                        if item.wake_kind == bg.WAKE_HOOK:
                            if item.state in bg.ENDED_STATES:
                                item = dataclasses.replace(item, wake_message_id="", wake_kind="", wake_fired_at=None,
                                                           wake_after=None, wake_tries=0, hook_due_at=None)
                            elif item.wake_tries >= MAX_TRIES:
                                dropped_hooks.append(item.id)
                                item = dataclasses.replace(
                                    item, wake_message_id="", wake_kind="", wake_fired_at=None, wake_after=None,
                                    wake_tries=0, hook_due_at=None,
                                    last_hook_at=max(float(item.last_hook_at or 0.0), now),
                                )
                            else:
                                item = dataclasses.replace(item, wake_message_id="", wake_kind="",
                                                           wake_fired_at=None, wake_after=now)
                        else:
                            if item.wake_tries >= MAX_TRIES:
                                dropped.append(item.id)
                                continue
                            item = dataclasses.replace(item, wake_message_id="", wake_kind="",
                                                       wake_fired_at=None, wake_after=now)
                    kept.append(item)
                return dataclasses.replace(current, items=tuple(kept)) if kept else None

            updated = bg.change_topic_record(state, topic_id, release_lost)
            self.track_record(topic_id, updated)
            if dropped:
                self.runtime.log(f"bg wake dropped topic={topic_id[-8:]} ids={','.join(dropped)}: lost {MAX_TRIES} times")
            if dropped_hooks:
                self.runtime.log(f"bg timeout hook dropped topic={topic_id[-8:]} ids={','.join(dropped_hooks)}: "
                                 f"lost {MAX_TRIES} times (keeping command)")
            if not dropped and not dropped_hooks:
                self.runtime.log(f"bg wake requeued after lost job topic={topic_id[-8:]} message={wake_msg}")
            return

        _, settled_rec, waiting_retry = lineage(state, job)
        if not waiting_retry and settled_rec.get("status") in ENDED:
            settle(self.runtime.log, state, settled_rec, now=now, manager=self)

    def busy(self, state: Path, topic: str, chat: str) -> bool:
        """Whether ``topic`` has a turn queued, running, or waiting for the owner (``waiting_on``, ``has_revisit=False``)."""
        if self.runtime.jobs.open_in_topic(topic, chat):
            return True
        jobs = topic_job_records(state, topic, chat_id=chat)
        qstore = directory_store(Path(state) / "questions")
        rows = qstore.query(topic_id=topic, chat_id=chat) if chat else qstore.query(topic_id=topic)
        questions = [row for _, row in rows]
        form = (launch_form(state, topic, chat) or None) if chat else None
        # Evaluate non-revisit activity only: a pending revisit must never deadlock a 长命令 wake.
        wait = waiting.waiting_on(jobs, questions, launch_form=form, has_revisit=False)
        return not wait.idle or wait.blocks_queue

    def fire(self, state: Path, record: bg.TopicBgRecord, now: float) -> None:
        """Mark pending ended or timed-out 长命令 with a synthetic ``bg-wake-`` message id, then enqueue outside lock."""
        topic_id = record.topic_id
        marked: list[tuple[str, str, list[bg.BgCommand], list[bg.BgCommand], list[bg.BgCommand]]] = []
        dropped_ids: list[str] = []
        dropped_hook_ids: list[str] = []

        def mark(current: bg.TopicBgRecord):
            if not current.items or any(item.wake_message_id for item in current.items):
                return current if current.items else None
            ready_ended = [item for item in current.items
                           if item.state in (bg.STATE_EXITED, bg.STATE_ABNORMAL) and not item.seen and not item.stopped]
            ready_hooks = [item for item in current.items
                           if item.state == bg.STATE_RUNNING and item.hook_due_at is not None
                           and not item.seen and not item.stopped]
            ready = [*ready_ended, *ready_hooks]
            if not ready or not self._batch_ready(ready, now):
                return current

            expired_ended = {item.id for item in ready_ended if item.wake_tries >= MAX_TRIES}
            expired_hooks = {item.id for item in ready_hooks if item.wake_tries >= MAX_TRIES}
            active_ended = [item for item in ready_ended if item.id not in expired_ended]
            active_hooks = [item for item in ready_hooks if item.id not in expired_hooks]
            dropped_ids.extend(sorted(expired_ended))
            dropped_hook_ids.extend(sorted(expired_hooks))

            active_all = [*active_ended, *active_hooks]
            if not active_all:
                kept: list[bg.BgCommand] = []
                for item in current.items:
                    if item.id in expired_ended:
                        continue
                    if item.id in expired_hooks:
                        item = dataclasses.replace(
                            item, wake_message_id="", wake_kind="", wake_fired_at=None, wake_after=None,
                            wake_tries=0, hook_due_at=None, last_hook_at=max(float(item.last_hook_at or 0.0), now),
                        )
                    kept.append(item)
                return dataclasses.replace(current, items=tuple(kept)) if kept else None

            tries = max(item.wake_tries for item in active_all) + 1
            lead_tag = active_ended[0].id if active_ended else active_hooks[0].id
            msg_id = bg.wake_message_id(topic_id, now, tries, tag=lead_tag)
            ended_ids = {item.id for item in active_ended}
            hook_ids = {item.id for item in active_hooks}
            updated_items: list[bg.BgCommand] = []
            marked_ended: list[bg.BgCommand] = []
            marked_hooks: list[bg.BgCommand] = []
            running_now: list[bg.BgCommand] = []
            for item in current.items:
                if item.id in expired_ended:
                    continue
                if item.id in expired_hooks:
                    item = dataclasses.replace(
                        item, wake_message_id="", wake_kind="", wake_fired_at=None, wake_after=None,
                        wake_tries=0, hook_due_at=None, last_hook_at=max(float(item.last_hook_at or 0.0), now),
                    )
                    running_now.append(item)
                elif item.id in ended_ids:
                    item = dataclasses.replace(item, wake_message_id=msg_id, wake_kind=bg.WAKE_EXIT,
                                               wake_tries=item.wake_tries + 1, wake_fired_at=now, wake_after=None)
                    marked_ended.append(item)
                elif item.id in hook_ids:
                    item = dataclasses.replace(item, wake_message_id=msg_id, wake_kind=bg.WAKE_HOOK,
                                               wake_tries=item.wake_tries + 1, wake_fired_at=now, wake_after=None)
                    marked_hooks.append(item)
                elif item.state == bg.STATE_RUNNING and not item.seen and not item.stopped:
                    running_now.append(item)
                updated_items.append(item)
            marked.append((msg_id, current.chat_id, marked_ended, marked_hooks, running_now))
            return dataclasses.replace(current, items=tuple(updated_items))

        updated = bg.change_topic_record(state, topic_id, mark)
        self.track_record(topic_id, updated)
        if dropped_ids:
            self.runtime.log(f"bg wake dropped topic={topic_id[-8:]} ids={','.join(dropped_ids)}: "
                             f"not queued {MAX_TRIES} times")
        if dropped_hook_ids:
            self.runtime.log(f"bg timeout hook dropped topic={topic_id[-8:]} ids={','.join(dropped_hook_ids)}: "
                             f"not queued {MAX_TRIES} times (keeping command)")
        if not marked:
            return
        msg_id, chat_id, ended_batch, hook_batch, running_batch = marked[0]
        try:
            queued = (self.enqueue(state, topic_id, chat_id, msg_id, ended_batch, running_batch, now,
                                   timed_out_items=hook_batch)
                      if hook_batch else
                      self.enqueue(state, topic_id, chat_id, msg_id, ended_batch, running_batch, now))
        except Exception as exc:  # noqa: BLE001 - revert wake mark into backoff instead of waiting for LOST
            self.runtime.log(f"bg wake enqueue failed topic={topic_id[-8:]} message={msg_id}: {type(exc).__name__}")
            queued = False
        if queued:
            hook_part = f" hooks={len(hook_batch)}" if hook_batch else ""
            self.runtime.log(f"bg wake queued topic={topic_id[-8:]} message={msg_id} "
                             f"ended={len(ended_batch)}{hook_part} running={len(running_batch)}")
            return
        self.runtime.log(f"bg wake not queued topic={topic_id[-8:]} message={msg_id}")

        def backoff(current: bg.TopicBgRecord):
            if not current.items:
                return None
            out: list[bg.BgCommand] = []
            for item in current.items:
                if item.wake_message_id == msg_id:
                    delay = _retry_delay(item.wake_tries)
                    item = dataclasses.replace(item, wake_message_id="", wake_kind="",
                                               wake_fired_at=None, wake_after=now + delay)
                out.append(item)
            return dataclasses.replace(current, items=tuple(out))

        reverted = bg.change_topic_record(state, topic_id, backoff)
        self.track_record(topic_id, reverted)

    def enqueue(self, state: Path, topic_id: str, chat_id: str, message_id: str,
                ended_items: list[bg.BgCommand], running_items: list[bg.BgCommand], now: float,
                timed_out_items: list[bg.BgCommand] | tuple[bg.BgCommand, ...] = ()) -> bool:
        """Queue one ``BRIDGE_WAKE`` turn for ``topic_id`` carrying completed and/or timed-out 长命令 summaries."""
        try:
            data = load_topic(state, topic_id)
        except (OSError, ValueError):
            return False
        app = self.topics.apps.get(data.get("harness_id") or "")
        if app is None:
            return False
        remember_topic_message(state, topic_id, chat_id, message_id)
        ctx = app.submission.event_context(app.harness.context, {"chat_id": chat_id, "message_id": message_id})
        if ctx.topic_id != topic_id:
            return False
        text = wake_text(ended_items, running_items, now=now, timed_out_items=timed_out_items)
        source = turn_source.make(
            turn_source.BRIDGE_WAKE,
            asserted_by=turn_source.PARTY_BRIDGE,
            origin={"chat": chat_id, "topic": topic_id},
        )
        if app.submission.precheck(ctx, chat_id, message_id):
            return False  # Refused by the topic's model settings, said in its thread: no history line left behind.
        append_history(ctx.history_path, "user", text, {"message_id": message_id})
        return app.submission.enqueue_chat_job(
            ctx, text, chat_id, message_id, prompt_content=text, source=source,
        ) is not None
