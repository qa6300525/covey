"""Messages between the Bridge and a job's task runner through its run directory (file names: core/run_dir.py).

Bridge side: write_inbox and wake_runner (the runner reads its inbox now), RemoteControl (steering a job
in a runner), forward_card_action and forward_answer (clicks and typed answers go to the runner whole),
serve_requests (continuations a runner asks the Bridge to queue). Runner side: accept_wake, await_wake and
release_wake, RunnerLink (Runtime.runner inside a runner) and take_inbox."""
from __future__ import annotations

import dataclasses
import datetime as _dt
import os
import re
import select
import signal
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from covey.core import timing
from covey.core.state import read_json, write_json
from covey.core.jobs import JOB_STOP_ACTION_KIND, context_for_job, find_job_record
from covey.core.process import process_identity
from covey.core.run_dir import (ACKS, DONE, EXIT, INBOX, REPLIES, REQUESTS, STOP_SIGNAL, STOP_SIGNAL_CAP, STOP_WAKE, WAKE, WAKE_SIGNAL,
                                ack, await_reply, op_time, post, run_dir, runner_alive as alive, runner_gone,
                                runner_here as here, signal_stop, take, wake_runner, withdraw)
from covey.core.statuses import RUNNING
from covey.core.steer import SteerNotReady, SteerRefused, SteerUncertain
from covey.core.store import directory_store
from covey.core.trace import RESTART_NOTE
from covey.cards.dispatch_card import STOP_KIND as DISPATCH_STOP_KIND

# Bridge-side imports deferred via PEP 562 so task runners skip card_actions/launch_config/policy_guard at cold start.
_LAZY_IMPORTS = {
    "BOT_ONLY": ("covey.app.card_actions", "BOT_ONLY"),
    "CardNotice": ("covey.app.card_actions", "CardNotice"),
    "card_object": ("covey.app.card_actions", "card_object"),
    "click_kind": ("covey.app.card_actions", "click_kind"),
    "SUBMIT_PREFIX": ("covey.cards.launch_config", "SUBMIT_PREFIX"),
    "requested": ("covey.app.policy_guard", "requested"),
    "topic_target": ("covey.app.topics", "topic_target"),
    "load_topic": ("covey.core.topics", "load_topic"),
}


def __getattr__(name: str):
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    value = getattr(importlib.import_module(spec[0]), spec[1])
    globals()[name] = value
    return value


def _sym(name: str):
    return globals()[name] if name in globals() else __getattr__(name)

ACK_TIMEOUT = 8.0
LAST_LOOK = 0.05  # After ACK_TIMEOUT, one more read of the acknowledgement: it may have come as the wait ended.
ANSWER_TIMEOUT = 45.0  # Covers a continuation the runner asks the bridge to enqueue.
ENQUEUE_TIMEOUT = 30.0
SHOW_QUESTION = "show_question"  # Inbox: show a held live question the lead handed on (app/triage.py show_here).
SHOW_TIMEOUT = 20.0  # The runner acknowledges once the card and its top-level copy are out.
STOP_KINDS = (JOB_STOP_ACTION_KIND, DISPATCH_STOP_KIND)
# Seconds after forwarding a stop click before the Bridge escalates with SIGUSR2 if the job has not entered cancel_requested.
STOP_ESCALATE_AFTER = 5.0


def write_inbox(directory: Path, payload: dict) -> str:
    op = post(Path(directory) / INBOX, payload)
    timing.mark("inbox")
    wake_runner(directory)
    timing.mark("wake")
    return op


def send_click(directory: Path, event: dict) -> str:
    return write_inbox(directory, {"kind": "card_event", "event": event})


def accept_wake(directory: Path, stop_signal: bool = False):
    """In a task runner's main thread: the bridge's WAKE_SIGNAL makes the returned fd readable at once,
    on whichever thread the signal lands (the interpreter's wake-up fd, written by its C handler), and
    wake.json names this process, so the bridge sends the signal only here: it ends a runner of an
    older release, which has no handler. When ``stop_signal`` is True, also installs an empty no-op
    handler for STOP_SIGNAL (SIGUSR2) so CPython's C handler writes its signal number byte to the same
    non-blocking wake-up pipe (100% async-signal-safe, no locks or Event calls in signal context) and
    advertises ``stop_signal: true`` in ``stop-signal.json`` (leaving ``wake.json`` strictly equal to
    ``process_identity(pid)`` so older Bridges keep SIGUSR1 wake-up compatibility). None when this
    process cannot take it (it polls its inbox)."""
    if threading.current_thread() is not threading.main_thread():
        return None
    read, write = os.pipe()
    installed = False
    previous_stop = None
    stop_installed = False
    stop_written = False
    try:
        os.set_blocking(read, False)
        os.set_blocking(write, False)
        signal.signal(WAKE_SIGNAL, lambda *_: None)
        if stop_signal:
            previous_stop = signal.signal(STOP_SIGNAL, lambda *_: None)
            stop_installed = True
        signal.set_wakeup_fd(write, warn_on_full_buffer=False)
        installed = True
        identity = process_identity(os.getpid())
        if identity is None:
            raise OSError("process identity unavailable")
        if stop_signal:
            write_json(Path(directory) / STOP_WAKE, {**identity, STOP_SIGNAL_CAP: True})
            stop_written = True
        write_json(Path(directory) / WAKE, identity)
    except (OSError, ValueError):
        if stop_written:
            try:
                (Path(directory) / STOP_WAKE).unlink(missing_ok=True)
            except OSError:
                pass
        if installed:
            signal.set_wakeup_fd(-1)
        if stop_installed:
            signal.signal(STOP_SIGNAL, previous_stop)
        os.close(read)
        os.close(write)
        return None
    return read


def await_wake(fd, timeout: float) -> None:
    """Until ``fd`` (accept_wake) is readable or ``timeout`` passes; what woke it is read away."""
    try:
        if select.select([fd], [], [], timeout)[0]:
            os.read(fd, 512)
    except (OSError, ValueError):
        time.sleep(timeout)


def release_wake(fd) -> None:
    """Undo accept_wake once nothing waits on ``fd`` any more."""
    if fd is None:
        return
    try:
        previous = signal.set_wakeup_fd(-1)
        if previous != -1:
            os.close(previous)
    except (OSError, ValueError):
        pass
    try:
        os.close(fd)
    except OSError:
        pass


class RemoteControl:
    """The bridge's handle on a job in a task runner. Only steering is relayed;
    card clicks and typed answers on that job are forwarded to the runner whole."""
    pause_for_question = ""
    user_requests = frozenset()
    remote = True

    def __init__(self, directory: Path, supports_steer: bool):
        self.directory, self.supports_steer = Path(directory), supports_steer

    def steer(self, text, event_id):
        # The Bridge sees a turn end at its next look (0.5 s): until then the job is still registered here, and words written
        # for a runner that is done or dead waited ACK_TIMEOUT to become "may have arrived".
        if (self.directory / DONE).exists() or (self.directory / EXIT).exists() or runner_gone(self.directory):
            raise SteerRefused("当前任务已结束，补充没有发出")
        op = write_inbox(self.directory, {"kind": "steer", "text": text, "event_id": event_id})
        timing.mark("forward")
        answer = self.directory / ACKS / (op + ".json")
        result = await_reply(answer, time.monotonic() + ACK_TIMEOUT)
        timing.mark("acked")
        if result is None:
            # Only a runner that is gone leaves an unread message surely unread (``withdraw``): one that wrote exit.json may
            # still have its inbox thread at work.
            if runner_gone(self.directory) and withdraw(self.directory, op):
                raise SteerRefused("任务已结束，补充没有发出")
            result = await_reply(answer, time.monotonic() + LAST_LOOK)
        if result is None:
            # The runner may still take it: its acknowledgement stays in acks/ for a later check.
            raise SteerUncertain("补充已转交任务进程，暂未确认送达；不会重复发送", op=op, run_dir=self.directory)
        if result.get("ok") and result.get("held"):
            return "held"  # The runner sends it once its task can take it.
        if not result.get("ok"):
            error = result.get("error") or "补充未送达当前任务"
            # compat(b20cfed): runners from before "refused" existed reported a refusal as its message, a failure as
            # its type; retire when no task runner before b20cfed runs (compat_report: steer-refused)
            refused = result.get("refused", not re.fullmatch(r"[A-Z]\w*(Error|Exception)", error))
            raise SteerRefused(error) if refused else SteerUncertain(error)

    def _card_only(self, *args, **kwargs):
        raise ValueError("该任务在独立进程中运行，请在任务卡上操作")

    answer = reject_question = wait_for_answer = _card_only

    def close(self):
        return None


def remote_control(app, ctx, directory: Path, caps=None) -> RemoteControl:
    """The bridge's handle on the job of the runner in ``directory``; it steers when the job's Harness
    does (``caps``, else its backend's capabilities in ``ctx``)."""
    from covey.core.harness import backend_capabilities
    caps = caps or backend_capabilities(app.backend, ctx)
    return RemoteControl(directory, bool(getattr(caps, "steering", False)))


def _question_job_id(state_dir: Path, token) -> int | None:
    if not isinstance(token, str) or len(token) != 16 or any(c not in "0123456789abcdef" for c in token):
        return None
    try:
        return read_json(Path(state_dir) / "questions" / (token + ".json")).get("job_id")
    except (OSError, ValueError):
        return None


def runner_for(runtime, state_dir: Path, *, job_id=None, key="") -> Path | None:
    """The live runner directory of a job, waiting out a handoff in progress."""
    job = None
    if job_id is not None:
        try:
            job = runtime.jobs.find(int(job_id), key)
        except (TypeError, ValueError):
            job = None
    elif key:
        with runtime.jobs.lock:
            job = runtime.jobs.by_message_id.get(key)
    if job is not None:
        # The scheduler hands a job off under this lock: once it is free, the runner exists or never will.
        with job.execution_lock:
            directory = job.detached_run_dir
        key = job.message_id
        if directory is not None:
            # runner_here: the runner this Bridge watches may be named by its wake.json or run lock only (T814).
            return directory if here(directory) else None
    if not key:
        return None
    directory = run_dir(state_dir, key)
    return directory if alive(directory) else None  # A runner this bridge did not adopt.


def _record_stop_watch(runtime, state_dir: Path, raw: dict, directory: Path, key: str) -> None:
    if raw.get("kind") not in STOP_KINDS or not raw.get("job_id") or raw.get("silence") == "1":
        return
    watches = getattr(runtime, "stop_watches", None)
    lock = getattr(runtime, "stop_watches_lock", None)
    if not isinstance(watches, dict) or lock is None:
        return
    job_id_str = str(raw["job_id"])
    try:
        job_num = int(job_id_str)
    except (TypeError, ValueError):
        return
    if job_num <= 0:
        return
    with lock:
        existing = watches.get(job_id_str)
        if existing is None or existing.get("escalated"):
            watches[job_id_str] = {
                "job_id": job_num,
                "key": key,
                "state_dir": Path(state_dir),
                "directory": Path(directory),
                "sent_at": time.monotonic(),
                "escalated": False,
            }


def _forward_to_live(runtime, target, event, job_id, raw: dict) -> bool:
    """Send the click to the runner of job ``job_id`` when this Bridge runs it for the clicked topic: no read of the
    jobs records, whose shared scan a click once waited 149 s behind on a stalled NFS read (wait=jobs:149419). True
    when sent; False leaves the click to the records, as before."""
    jobs = getattr(runtime, "jobs", None)
    if job_id is None or jobs is None:
        return False
    try:
        job = jobs.find(int(job_id))
    except (TypeError, ValueError):
        return False
    if job is None or job.topic_id != target.topic_id or job.chat_id != event.get("chat_id", "") or not job.message_id:
        return False
    directory = runner_for(runtime, target.state_dir, job_id=job_id, key=job.message_id)
    timing.mark("fwd_live")
    if directory is None:
        return False
    send_click(directory, event)
    _record_stop_watch(runtime, target.state_dir, raw, directory, str(job.message_id))
    return True


def forget_stop_watch(runtime, job_id) -> None:
    """Remove any pending stop-timeout watch for ``job_id`` once its runner finished or exited."""
    watches = getattr(runtime, "stop_watches", None)
    lock = getattr(runtime, "stop_watches_lock", None)
    if isinstance(watches, dict) and lock is not None and job_id is not None:
        with lock:
            watches.pop(str(job_id), None)


def has_pending_stop(runtime, job_id) -> bool:
    """Whether ``job_id`` has an unescalated forwarded stop waiting for its runner to acknowledge."""
    watches = getattr(runtime, "stop_watches", None)
    lock = getattr(runtime, "stop_watches_lock", None)
    if not isinstance(watches, dict) or lock is None or job_id is None:
        return False
    with lock:
        entry = watches.get(str(job_id))
        return bool(entry is not None and not entry.get("escalated"))


def check_stop_timeouts(
    runtime,
    now: float | None = None,
    after: float = STOP_ESCALATE_AFTER,
    job_id=None,
) -> list[int]:
    """Escalate forwarded stops that stayed out of ``cancel_requested``/ended past ``after`` seconds while the runner
    is still alive by logging and sending SIGUSR2 (only if the runner advertised ``stop_signal`` in wake.json)."""
    watches = getattr(runtime, "stop_watches", None)
    lock = getattr(runtime, "stop_watches_lock", None)
    if not isinstance(watches, dict) or lock is None:
        return []
    current = time.monotonic() if now is None else now
    with lock:
        if job_id is not None:
            key = str(job_id)
            entry = watches.get(key)
            candidates = [(key, dict(entry))] if entry is not None else []
        else:
            candidates = [(k, dict(v)) for k, v in watches.items()]
    if not candidates:
        return []
    escalated: list[int] = []

    def _drop_same(key_str: str, sent_at: float) -> None:
        with lock:
            cur = watches.get(key_str)
            if cur is not None and cur.get("sent_at") == sent_at:
                watches.pop(key_str, None)

    for job_id_str, snap in candidates:
        sent_at = float(snap.get("sent_at") or 0.0)
        elapsed = current - sent_at
        already_escalated = bool(snap.get("escalated"))
        if not already_escalated and elapsed < after:
            continue
        status = ""
        try:
            record = find_job_record(snap["state_dir"], snap["key"])
            if isinstance(record, dict):
                status = str(record.get("status") or "")
        except (OSError, ValueError):
            status = ""
        if status == "cancel_requested" or (status and status not in RUNNING):
            _drop_same(job_id_str, sent_at)
            continue
        directory = snap["directory"]
        if not here(directory):
            _drop_same(job_id_str, sent_at)
            continue
        if already_escalated:
            continue
        with lock:
            live_entry = watches.get(job_id_str)
            if live_entry is None or live_entry.get("escalated") or live_entry.get("sent_at") != sent_at:
                continue
            live_entry["escalated"] = True
        signalled = signal_stop(directory)
        if signalled:
            runtime.log(
                f"job stop overdue ({elapsed:.1f}s) job=#{snap['job_id']} status={status or 'unknown'}: "
                f"sent SIGUSR2 emergency stop"
            )
            escalated.append(snap["job_id"])
        else:
            _drop_same(job_id_str, sent_at)
            runtime.log(
                f"job stop overdue ({elapsed:.1f}s) job=#{snap['job_id']} status={status or 'unknown'}: "
                f"runner has no stop_signal capability"
            )
    return escalated


def forward_card_action(runtime, target, event: dict, raw: dict) -> bool:
    """Send a click on a job whose task runner is alive to that runner; True when sent. A stop sent is kept
    (``Runtime.stops_sent`` and ``Runtime.stop_watches``)."""
    if not _forward_click(runtime, target, event, raw):
        return False
    if raw.get("kind") in STOP_KINDS and raw.get("job_id") and raw.get("silence") != "1":
        stops_sent = getattr(runtime, "stops_sent", None)
        if isinstance(stops_sent, set):
            stops_sent.add(str(raw["job_id"]))
    return True


def _forward_click(runtime, target, event: dict, raw: dict) -> bool:
    if runtime.in_runner:
        return False
    if raw.get("kind") in _sym("BOT_ONLY") or str(event.get("action_name") or "").startswith(_sym("SUBMIT_PREFIX")):
        return False
    if raw.get("kind") == "bridge_question" and raw.get("mode") in {"feedback", "feedback_submit"}:
        return False  # Interpret feedback here, including for runners from an older release.
    job_id = raw.get("job_id")
    if str(raw.get("kind") or "").startswith("bridge_question"):
        job_id = _question_job_id(target.state_dir, raw.get("token")) or job_id
    if _forward_to_live(runtime, target, event, job_id, raw):
        return True
    try:  # The click's job only, when it names one: the topic's other records are not read.
        narrow = {} if job_id is None else {"job_id": int(job_id)}
    except (TypeError, ValueError):
        narrow = {}
    records = [r for _, r in directory_store(target.state_dir / "jobs").query(
        topic_id=target.topic_id, chat_id=event.get("chat_id", ""), **narrow)]
    timing.mark("fwd_records")
    if job_id is not None:
        matches = [r for r in records if str(r.get("job_id")) == str(job_id)]
    else:
        matches = [r for r in records if r.get("card_message_id") == event.get("message_id")]
    for record in matches:
        if not record.get("key"):
            continue
        directory = runner_for(runtime, target.state_dir, job_id=record.get("job_id"), key=str(record["key"]))
        timing.mark("fwd_runner")
        if directory is not None:
            send_click(directory, event)
            _record_stop_watch(runtime, target.state_dir, raw, directory, str(record["key"]))
            return True
    return False


def show_in_runner(runtime, state_dir: Path, record: dict) -> bool | None:
    """A held live question the project's lead handed on to the owner (app/triage.py show), shown by the task runner whose
    turn waits on it: whether its card went out, or None when no live runner of a job has it (it runs here). A runner of a
    release before SHOW_QUESTION never acknowledges it: False after SHOW_TIMEOUT, the question left for 重新投递."""
    if runtime.in_runner:
        return None
    directory = runner_for(runtime, Path(state_dir), job_id=record.get("job_id"), key=str(record.get("job_key") or ""))
    if directory is None:
        return None
    op = write_inbox(directory, {"kind": SHOW_QUESTION, "token": str(record.get("token") or "")})
    result = await_reply(Path(directory) / ACKS / (op + ".json"), time.monotonic() + SHOW_TIMEOUT)
    return bool(result and result.get("ok"))


def forward_answer(runtime, ctx, chat, token, fields, event_id) -> bool:
    """Hand a typed answer to the runner that asked the question; False when the bridge answers it."""
    if runtime.in_runner:
        return False
    job_id = _question_job_id(ctx.state_dir, token)
    if job_id is None:
        return False
    directory = runner_for(runtime, ctx.state_dir, job_id=job_id)
    timing.mark("fwd_runner")
    if directory is None:
        return False
    op = write_inbox(directory, {"kind": "answer", "chat_id": chat, "token": token, "fields": fields,
                                  "event_id": event_id})
    timing.mark("forward")
    result = await_reply(directory / ACKS / (op + ".json"), time.monotonic() + ANSWER_TIMEOUT)
    timing.mark("acked")
    if result is None:
        raise ValueError("回答已转交当前任务，暂未确认送达；请先查看回答状态，不会重复发送")
    if result.get("local"):
        return False  # The runner had no part in it yet: answer here.
    if not result.get("ok"):
        if result.get("notice") is True:
            raise _sym("CardNotice")(result.get("error") or "回答已提交")
        raise ValueError(result.get("error") or "回答未送达当前任务")
    return True


def serve_requests(gateway, app, job, ctx, directory: Path) -> None:
    """Continuations a runner needs: the bridge's queue runs every job."""
    if _sym("requested")(ctx.state_dir, job.message_id):
        return  # An external policy stop owns this task; never enqueue its continuations.
    for payload in take(Path(directory) / REQUESTS):
        if payload.get("kind") != "enqueue_answer":
            continue
        if time.time() > payload.get("deadline", 0) - 2:
            continue  # The runner gave up waiting; it reports the answer as unconfirmed.
        try:
            topic = _sym("load_topic")(Path(ctx.state_dir), payload["topic_id"])
            owner = gateway.apps[payload["harness"]]
            target = _sym("topic_target")(owner, payload["chat_id"], topic)
            # A runner sends none when its job runs the default mode (RunnerLink.enqueue), as one from before work
            # modes (1bb6a08) always did.
            target = dataclasses.replace(target, model=payload["model"], effort=payload["effort"],
                                         work_mode=str(payload.get("work_mode") or ""))
            # A retry's continuation keeps its mark (app/policy_retry.py); a runner from before it sends none.
            retried = payload.get("policy_retry") if isinstance(payload.get("policy_retry"), dict) else None
            continuation = owner.submission.enqueue_chat_job(target, payload.get("display") or payload["text"],
                                                             payload["chat_id"], payload["message_id"],
                                                             prompt_content=payload["text"],
                                                             recovery_context=payload.get("recovery_context"),
                                                             title=str(payload.get("title") or ""),
                                                             policy_retry=retried,
                                                             # Who sent the answered task's message; a runner from
                                                             # before it sends none (app/tool_limits.py READ).
                                                             sender_id=str(payload.get("sender_id") or ""))
            if continuation is None:
                raise ValueError("后续任务未能入队")
            ack(directory, payload["id"], True, folder=REPLIES, job_id=continuation.job_id)
        except Exception as exc:  # noqa: BLE001 - the runner reports the failure on the question
            gateway.runtime.log(f"continuation for task runner failed: {type(exc).__name__}")
            ack(directory, payload["id"], False, str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
                folder=REPLIES)


# Runner side ---------------------------------------------------------------

class RunnerLink:
    """A task runner's link to its Bridge through the run directory; Runtime.runner inside a runner.

    A runner never queues a job itself: a continuation (an answer's follow-up) is queued by
    the Bridge, which replies with its number."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def enqueue(self, harness, ctx, text, chat, message_id, recovery_context, title="", display="", policy_retry=None,
                sender_id=""):
        deadline = time.time() + ENQUEUE_TIMEOUT
        op = post(self.directory / REQUESTS, {
            "kind": "enqueue_answer", "harness": harness, "chat_id": chat, "topic_id": ctx.topic_id,
            "message_id": message_id, "text": text, "model": ctx.model, "effort": ctx.effort,
            **({"work_mode": ctx.work_mode} if ctx.work_mode else {}),
            # Only on a retry's continuation: a Bridge from before it ignores it (serve_requests reads what it knows).
            **({"policy_retry": dict(policy_retry)} if policy_retry else {}),
            # Only when the answered job kept who sent it; a Bridge from before it ignores it too.
            **({"sender_id": sender_id} if sender_id else {}),
            "recovery_context": recovery_context, "deadline": deadline, "title": title, "display": display})
        result = await_reply(self.directory / REPLIES / (op + ".json"), time.monotonic() + ENQUEUE_TIMEOUT + 3)
        if result is None:
            raise RuntimeError("后续任务入队未确认")
        if not result.get("ok"):
            raise ValueError(result.get("error") or "后续任务未能入队")
        return SimpleNamespace(job_id=result["job_id"])


def _inbox_flow(payload: dict, job):
    """The timing flow (core/timing.py) of a click, supplement or answer the bridge forwarded, from
    this runner taking it; ``inbox_ms`` is how long it waited since the bridge wrote it."""
    kind = payload.get("kind")
    if kind not in {"card_event", "steer", "answer"}:
        return None
    event = payload.get("event") if kind == "card_event" and isinstance(payload.get("event"), dict) else {}
    flow = timing.begin("click" if kind == "card_event" else kind, kind=_sym("click_kind")(event) if event else None,
                        event=str(event.get("event_id") or payload.get("event_id") or "")[-10:],
                        message=str(event.get("message_id") or "")[-10:], runner=f"#{job.job_id}")
    if flow is not None:
        written = op_time(payload.get("id"))
        flow.note(inbox_ms=round(flow.wall * 1000 - written / 1e6) if written is not None else None)
    return flow


def _take_stop_click(gateway, app, job, job_ctx, event: dict, raw: dict) -> str:
    """Handle a stop click inside the task runner using in-memory access and job metadata only.

    Bypasses CardRouting.handle_card_action_event, route_or_refuse, context_for_topic and
    models.configured_context so a stalled topic.json or aliases/ read never delays cancel_event.
    """
    started = time.monotonic()
    outcome = "error"
    try:
        operator = str(event.get("operator_id") or "")
        chat_id = str(event.get("chat_id") or "")
        allowed = gateway.runtime.access.allows(operator, chat_id)
        timing.mark("access")
        if not allowed:
            outcome = "not_owner"
            return outcome
        if raw.get("topic_id") and str(raw["topic_id"]) != str(job.topic_id):
            outcome = "other_topic"
            return outcome
        if not chat_id or chat_id != str(job.chat_id or ""):
            outcome = "other_chat"
            return outcome
        try:
            clicked_job_id = int(str(raw.get("job_id") or "0").strip())
        except (TypeError, ValueError):
            clicked_job_id = 0
        if clicked_job_id != int(job.job_id):
            outcome = "stale_job"
            return outcome
        raw_message = str(raw.get("message_id") or "").strip()
        if raw_message and job.message_id and raw_message != str(job.message_id):
            outcome = "stale_job"
            return outcome
        if "harness_id" in raw or "binding_revision" in raw:
            expected_harness = str(job.harness_id or job_ctx.options.get("harness_id") or app.spec.name)
            expected_rev = (
                job.binding_revision
                if job.binding_revision is not None and job.binding_revision != 0
                else job_ctx.options.get("binding_revision", job.binding_revision)
            )
            if raw.get("harness_id") != expected_harness or raw.get("binding_revision") != expected_rev:
                event_key = str(event.get("event_id") or "")
                if not event_key:
                    event_key = str(event.get("message_id") or "")
                app.messenger.reply(
                    job_ctx,
                    chat_id,
                    "此卡片已过期，请使用本话题最新的任务卡。",
                    app.key("stale-route", event_key),
                    voice=app.voice,
                )
                outcome = "stale_route"
                return outcome
        timing.mark("job_route")
        handler = app.controls.dispatch_stop if raw.get("kind") == DISPATCH_STOP_KIND else app.controls.stop_action
        handled = handler(job_ctx, event)
        outcome = "ignored" if handled is False else "handled"
        return outcome
    except Exception as exc:  # noqa: BLE001 - one bad stop click never crashes runner-inbox
        gateway.runtime.log(f"runner direct stop failed job=#{job.job_id}: {type(exc).__name__}")
        return outcome
    finally:
        timing.note(outcome=outcome)
        gateway.runtime.log(
            f"card action kind={_sym('click_kind')(event)} message={str(event.get('message_id') or '')[-10:]} "
            f"event={str(event.get('event_id') or '')[-10:]} outcome={outcome} "
            f"elapsed_ms={(time.monotonic() - started) * 1000:.0f}"
        )


def take_inbox(gateway, app, job, ctx, directory: Path) -> None:
    job_ctx = context_for_job(app.harness.context, job)
    for payload in take(Path(directory) / INBOX):
        kind = payload.get("kind")
        flow = _inbox_flow(payload, job)
        try:
            if kind == "card_event":
                event = payload["event"]
                raw = _sym("card_object")(event, "action_value")
                if isinstance(raw, dict) and raw.get("kind") in STOP_KINDS:
                    _take_stop_click(gateway, app, job, job_ctx, event, raw)
                else:
                    gateway.handle_card_action_event(event, ctx)
                timing.mark("ack")
            elif kind == "steer":
                if app.runtime.jobs.find(job.job_id) is not job:
                    raise SteerRefused("当前任务已结束，补充没有发出")
                control = job.backend_control
                if app.steering.steer_stage(job) == "paused":
                    raise SteerRefused("当前任务正在等待回答问题，请先回答")
                try:
                    if control is None:
                        raise SteerNotReady("任务刚开始，后端还没准备好接收补充")
                    control.steer(payload["text"], payload["event_id"])
                except SteerNotReady as exc:
                    # Kept here and sent once the task can take it; the bridge shows it as saved.
                    app.steering.hold_steer(job_ctx, job, payload["text"], payload["event_id"])
                    ack(directory, payload["id"], True, held=True, error=str(exc))
                    continue
                ack(directory, payload["id"], True)
                try:
                    app.steering.note_latest_request(job_ctx, job, payload["text"], payload["event_id"])
                except Exception as exc:  # noqa: BLE001 - the supplement is delivered; only the card note failed
                    gateway.runtime.log(f"latest supplement not shown: {type(exc).__name__}")
                # Its record says "sent" once the Bridge reads this ack: the watch starts from the record it finds.
                # It never raises (app/steer_interrupt.py): the acknowledgement above stands.
                watch = getattr(app.steering, "watch_unread_safely", None)
                if callable(watch):
                    watch(job_ctx, job, payload["event_id"])
            elif kind == "answer":
                app.questions.submit_answer(job_ctx, payload["chat_id"], payload["token"], payload["fields"], payload["event_id"])
                ack(directory, payload["id"], True)
            elif kind == SHOW_QUESTION:
                record = read_json(Path(job_ctx.state_dir) / "questions" / (str(payload["token"]) + ".json"))
                if record.get("job_id") != job.job_id or app.runtime.jobs.find(job.job_id) is not job:
                    raise ValueError("问题不是这个任务的")
                shown = app.questions.show_handed_on(job_ctx, job, record)
                ack(directory, payload["id"], shown, "" if shown else "问题控件没有送到")
            elif kind == "bridge_restarted" and job.tool_trace is not None:
                if app.runtime.jobs.find(job.job_id) is job:
                    at = _dt.datetime.fromtimestamp(payload["at"]).astimezone().strftime("%H:%M")
                    app.interaction.structured_harness_event(job_ctx, job, "progress_note", {
                        "id": f"{RESTART_NOTE}{int(payload['at'])}", "title": "机器人",
                        "text": f"机器人 {at} 重启过，任务未中断。"}, None, from_backend=False)
        except Exception as exc:  # noqa: BLE001 - one bad request never stops the task
            gateway.runtime.log(f"runner inbox {kind} failed: {type(exc).__name__}")
            if kind in {"steer", "answer", SHOW_QUESTION}:
                try:
                    ack(directory, payload["id"], False, str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
                        refused=isinstance(exc, SteerRefused),
                        **({"notice": True} if isinstance(exc, _sym("CardNotice")) else {}))
                except OSError as unsaid:  # A failing disk must not end the inbox thread before the next message.
                    gateway.runtime.log(f"runner inbox {kind} error not acknowledged: {type(unsaid).__name__} errno={unsaid.errno}")
        finally:
            timing.end(flow)
