"""专项的问题分流 (docs/projects.md 专项的问题分流, COVEY_PROJECTS=1 and COVEY_PROJECT_TRIAGE=1; phase 2's P2-5): a member topic's choice
question goes to the project's lead before the owner, and the owner sees it only when the lead cannot answer it.

- ``Triage.route`` (a part of app/questions.py Questions; asked by app/native_questions.py ``show`` and app/checkpoint_questions.py
  ``deliver`` before they send a card, in the task process too): ``owner`` (send the card as always) or ``lead`` (send nothing:
  the question is held). Held means the question's own record carries ``triage`` {state: held, deadline: now + 180 s} (core/triage.py);
  its ``status`` stays ``pending``, ``display_pending`` stays true (so no list of pending questions has it, and the card the owner
  would click is not there), and the task's ``question_delivery_ok`` is true: nothing is "undelivered", nothing offers a retry.
  All of these must hold, or it is the owner's: the switch, a member topic of an active project, a question that blocks, every
  question a choice (free text is the owner's), and no gate word (core/project_gates.py).
- The receipt (kind ``question``) in the project's inbox and the timeout are the Bridge's (``sweep``, from app/project_loop.py): a task
  process writes only its own question's record (AGENTS.md rule 8). The sweep sends the question on to the owner (``escalate``: the
  card the held question did not get, through the same two doors) when its 180 seconds are up, the project is no longer active,
  or the lead says so (project_escalate).
- The lead answers with ``answer`` (project_answer): the question's own submit path (app/questions.py ``submit_answer``) with its
  note saying the lead answered, so the topic goes on as if the owner had clicked. Every answer and hand-back is a row of the
  project's ``triage`` list (the 专项卡's 分流记录); an answer's row has the 不对 button (``correct``).
- With 协作 on (COVEY_COLLAB=1), or whenever the lead names them, an answer stands on grounds the Bridge checks (``grounds``,
  docs/projects.md 分流的依据): entries of the project's memory that the owner said and that still hold, or the owner's own
  messages in the project; the lead's notes (待核对参考) never alone, a line voided, done, superseded or only for that once
  never. The grounds go into the answer's note and its 分流记录 row.

Rules 1 and 4 (AGENTS.md): a record is changed under its own lock (``update_question``) and nothing is sent from under it; the
triage state moves only along core/triage.py TRIAGE_TRANSITIONS."""
from __future__ import annotations

import dataclasses
import re
import time
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

from covey.app import project_lead, steward
from covey.app.triage_view import consecutive_bounces, held_questions, last_done_at, lead_held, pending_ledger_questions
from covey.app.answers import AnswerIncomplete, actual_submitter, answer_fields, question_bounce_fields
from covey.cards.question_cards import triage_element
from covey.core import memory as core_memory
from covey.core import butler_settings, project_gates, project_memory, projects, run_dir, triage, turn_source
from covey.core.jobs import find_job_record, saved_job, upsert_job_record
from covey.core.locks import resource_lock, topic_lock
from covey.core.statuses import RUNNING
from covey.core.state import keyed_json_path, read_object
from covey.core.store import directory_store, update_question
from covey.core.text import cut
from covey.core.topics import topic_file, topic_label
from covey.core.trace import stage_notes, with_stage_notes
from covey.core.trace_store import load_trace
from covey.feishu.transport import is_ambiguous_failure, last_failure, set_failure

LEAD, OWNER = "lead", "owner"
NOTE = "（负责人按专项记忆替主人答的）"  # The 补充说明 of an answer the lead gave.
LOG_KEPT = 40  # Rows of a project's 分流记录.
ROW = 120  # Characters of a row's question and answer.
RECEIPT = "question"  # The inbox receipt's kind.
RESHOW_EVERY = 60  # Seconds between the sweep's tries at the card of a live question handed on that never went (``reshow``).
RESHOW_TRIES = 5  # The sweep's tries; the owner's message in the topic asks once more each time.
CONFIRMED_DELIVERY_STATES = frozenset({"delivered", "queued", "running", "done"})
CLOSED_STATUSES = frozenset({"cancelled", "superseded", "set_aside"})


def delivery_cancelled(record) -> bool:
    """Whether a live native question's in-flight delivery was withdrawn/cancelled before acknowledgement."""
    return isinstance(record, dict) and (
        record.get("delivery_cancelled") is True or record.get("delivery_state") == "cancelled"
    )


def is_closed(record) -> bool:
    """Whether ``record`` was closed/withdrawn without confirmed delivery (cancelled, superseded, set_aside,
    or withdrawn while awaiting_ack)."""
    return isinstance(record, dict) and (record.get("status") in CLOSED_STATUSES or delivery_cancelled(record))


def delivery_confirmed(record) -> bool:
    """Shared delivery-confirmation check: a question's answer/bounce is confirmed delivered only when status is
    ``answered``, not withdrawn via ``delivery_cancelled``, and delivery is not ``awaiting_ack`` (native live
    questions additionally require an explicit confirmed ``delivery_state`` such as ``delivered``)."""
    if not isinstance(record, dict) or record.get("status") != "answered" or delivery_cancelled(record):
        return False
    ds = str(record.get("delivery_state") or "")
    if ds == "awaiting_ack":
        return False
    if record.get("native_live_question") is True:
        return ds in CONFIRMED_DELIVERY_STATES
    return not ds or ds in CONFIRMED_DELIVERY_STATES


def delivery_in_flight(record) -> bool:
    """Whether ``record`` is still submitting or awaiting backend acknowledgement (not yet confirmed or terminal)."""
    if not isinstance(record, dict) or delivery_cancelled(record):
        return False
    status = record.get("status", "pending")
    if status in {"pending", "submitting"}:
        return True
    return status == "answered" and not delivery_confirmed(record)


def _apply_bounce_streak(data, state_dir, topic, tok, now, done_at) -> int:
    """In-place atomic update of ``data['bounce_streaks'][topic]`` inside ``projects.update``; deduplicated by token."""
    streaks = data.get("bounce_streaks") if isinstance(data.get("bounce_streaks"), dict) else {}
    cur = streaks.get(topic) if isinstance(streaks.get(topic), dict) else None
    if cur is not None:
        seen = [str(t) for t in (cur.get("tokens") or ()) if t]
        last_tok = str(cur.get("last_token") or "")
        if last_tok and last_tok not in seen:
            seen.append(last_tok)
        if tok and (tok == last_tok or tok in seen):
            return max(1, int(cur.get("count") or 0))
        prev_count = int(cur.get("count") or 0)
        prev_at = float(cur.get("at") or 0.0)
        if prev_count == 0 and prev_at and now < prev_at:
            return 0  # A newer reset event already cleared older bounces.
        if done_at and prev_at and prev_at < done_at:
            prev_count = 0
            seen = []
        new_count = prev_count + 1
        if tok:
            seen.append(tok)
        streaks[topic] = {"count": new_count, "last_token": tok or last_tok, "tokens": seen[-10:], "at": max(now, prev_at)}
    else:
        prev_count = consecutive_bounces(None, data, topic)
        new_count = prev_count + 1
        streaks[topic] = {"count": new_count, "last_token": tok, "tokens": [tok] if tok else [], "at": now}
    data["bounce_streaks"] = streaks
    return new_count


def _apply_reset_streak(data, topic, tok, now) -> None:
    """In-place reset of ``data['bounce_streaks'][topic]`` inside ``projects.update`` (ignored if a newer event exists)."""
    streaks = data.get("bounce_streaks") if isinstance(data.get("bounce_streaks"), dict) else {}
    cur = streaks.get(topic) if isinstance(streaks.get(topic), dict) else {}
    prev_at = float(cur.get("at") or 0.0)
    if prev_at and now < prev_at:
        return
    prev_tok = str(cur.get("last_token") or "")
    if cur.get("count") == 0 and (not tok or prev_tok == tok):
        return
    streaks[topic] = {"count": 0, "last_token": tok or prev_tok, "tokens": [], "at": now}
    data["bounce_streaks"] = streaks


def record_bounce_settled(state_dir, project_id, topic_id, token, at=None) -> int:
    """Idempotently persist the topic's consecutive bounce count on the project record once a bounce is confirmed
    delivered. Independent of the rolling ``LOG_KEPT`` triage display list; deduplicated by ``token``."""
    topic = str(topic_id or "")
    tok = str(token or "")
    if not project_id or not topic:
        return 1
    now = time.time() if at is None else float(at)
    done_at = last_done_at(state_dir, topic)
    result = [1]

    def change(data):
        result[0] = _apply_bounce_streak(data, state_dir, topic, tok, now, done_at)

    try:
        projects.update(state_dir, project_id, change)
    except (KeyError, ValueError, OSError):
        return result[0]
    return result[0]


def reset_bounce_streak(state_dir, project_id, topic_id, *, token="") -> None:
    """Reset the persistent consecutive bounce streak for ``topic_id`` in ``project_id`` (stores count=0 so legacy
    display rows are never re-scanned as active bounces)."""
    topic = str(topic_id or "")
    tok = str(token or "")
    if not project_id or not topic:
        return
    now = time.time()

    def change(data):
        _apply_reset_streak(data, topic, tok, now)

    try:
        projects.update(state_dir, project_id, change)
    except (KeyError, ValueError, OSError):
        return


def question_path(state_dir, token) -> Path:
    return keyed_json_path(state_dir, "questions", token)


class Triage:
    """The question side: the verdict of ``route``. Part of Questions (``questions.triage``); ``runtime`` is for its log."""

    def __init__(self, *, runtime, cards) -> None:
        self.runtime = runtime
        self.cards = cards

    def route(self, ctx, job, record) -> str:
        """``lead`` when the question is kept from the owner for the project's lead, else ``owner``. Never raises: whatever
        goes wrong, the owner is asked as they would have been."""
        if not projects.enabled():
            return OWNER
        try:
            return self._route(ctx, record)
        except Exception as exc:  # noqa: BLE001 - the owner's card is the safe answer
            self.runtime.log(f"question triage failed token={str(record.get('token'))[:8]}: {type(exc).__name__}")
            return OWNER

    def _route(self, ctx, record) -> str:
        state, path = Path(ctx.state_dir), question_path(ctx.state_dir, record["token"])
        current = read_object(path) or record
        if current.get("steward"):
            if triage.held(current):
                now = time.time()
                why = review_failure(state, current, now)
                if why and not _answering_active(current, now):
                    moved = update_question(path, lambda row: {
                        **triage.moved(row, triage.ESCALATED, why=cut(why, 120), by="system", at=now), "display_pending": True}
                        if triage.held(row) and not _answering_active(row, now) else None)
                    current = moved or read_object(path) or current
            record.update(current)
            return LEAD if triage.held(current) else OWNER
        if not triage.of(current) and current.get("status") == "pending" and current.get("blocking") is True:
            scope = steward.review_scope(state, current)
            if scope:
                reviewer, source, lead = scope
                now = time.time()
                risk = project_gates.owner_risk(current["questions"])
                owner = {"id": reviewer["id"], "name": butler_settings.load(state).steward_profile.title,
                         "project_key": source["id"], "project_name": source["name"], "lead": lead, "risk": risk}
                review = {"project": reviewer["id"], "state": triage.ESCALATED if risk else triage.HELD, "at": now}
                if not risk:
                    review.update(deadline=now + triage.DEADLINE, receipt=False)
                saved = update_question(path, lambda row: {**row, "steward": owner, "triage": review, "display_pending": True}
                                        if not triage.of(row) else None, expected={"pending"})
                record.update(saved or read_object(path))
                return LEAD if triage.held(record) else OWNER
        if not triage.enabled() or not current.get("display_pending"):
            return OWNER
        if triage.of(current):
            if triage.held(current) and not triage.expired(current, time.time()):
                return LEAD
            if triage.held(current):  # Held past its time (a redelivery came late): the owner's now.
                update_question(path, lambda row: triage.moved(row, triage.ESCALATED, why="3 分钟没人处理", at=time.time())
                                if triage.state(row) == triage.HELD else None)
            return OWNER
        project = self.project_of(state, current)
        if (project is None or current.get("status", "pending") != "pending" or current.get("blocking") is not True
                or project_gates.lead_risk(current.get("questions"))):
            return OWNER
        now = time.time()

        def hold(row):
            if row.get("status", "pending") != "pending" or row.get("triage"):
                return None
            return {**row, "triage": {"state": triage.HELD, "at": now, "deadline": now + triage.DEADLINE, "project": project["id"],
                                      "receipt": False}}
        update_question(path, hold)
        return LEAD if triage.held(read_object(path)) else OWNER

    @staticmethod
    def project_of(state_dir, record):
        """The active project whose member topic asked ``record``'s question (in the chat it names), or None."""
        topic, chat = str(record.get("topic_id") or ""), str(record.get("chat_id") or "")
        found = projects.topic_project(state_dir, topic)
        if found is None or found.role != projects.MEMBER:
            return None
        project = projects.read_record(state_dir, found.id)
        if project.get("state") != projects.ACTIVE or (chat and project.get("chat_id") != chat) or not project.get("lead_topic_id"):
            return None
        return project

    def note(self, ctx, job, record) -> None:
        """The task card says the question is with the lead (the question's element, core/triage.py held). Best effort."""
        if record.get("steward") and not triage.of(record).get("receipt"):
            try:
                receipt(ctx.state_dir, record["steward"], record, time.time())
            except OSError as exc:
                self.runtime.log(f"幕僚长收件箱写入失败，下一轮分流补交：{exc}")
        try:
            self.cards.set_task_element(ctx, job, triage_element(read_object(question_path(ctx.state_dir, record["token"])) or record))
        except Exception as exc:  # noqa: BLE001 - the question is held all the same
            self.runtime.log(f"question triage note failed: {type(exc).__name__}")

    @staticmethod
    def settled(state_dir, record) -> None:
        settled_review(state_dir, record)


# What the Bridge sees: the held questions, their receipts and timeouts, the two tools and the owner's correction.

def log_row(state_dir, project_id, text, *, token="", topic="", kind="", evidence=(), source=None,
            mode="", reason="", bounce_count=0) -> None:
    """One row of the project's 分流记录 (its ``triage`` list); never raises (the record may be gone). ``evidence``: the grounds
    of an answer ({ref, kind, level, layer, part}, ``grounds``), kept only when there are some."""
    row = {"at": time.time(), "text": cut(text, 300), **({"token": token} if token else {}), **({"topic": topic} if topic else {}),
           **({"kind": kind} if kind else {}), **({"evidence": list(evidence)} if evidence else {}),
           **({"mode": mode} if mode else {}), **({"reason": cut(reason, 160)} if reason else {}),
           **({"bounce_count": int(bounce_count)} if bounce_count else {})}

    if source:
        row["source"] = source

    def change(data):
        rows = data.get("triage") if isinstance(data.get("triage"), list) else []
        rows.append(row)
        data["triage"] = rows[-LOG_KEPT:]
    try:
        projects.update(state_dir, project_id, change)
    except (KeyError, ValueError, OSError):
        return


def summary(record, answered=None) -> str:
    """One question record as a row says it: the first question, and the answers when there are some."""
    first = (record.get("questions") or [{}])[0]
    line = cut(str(first.get("question") or ""), ROW)
    if answered:
        said = "；".join("、".join((answered.get(q.get("id")) or {}).get("answers", [])) for q in record.get("questions") or ())
        line += " → " + cut(said, ROW)
    return line


MoveEscalation = namedtuple("MoveEscalation", "sent pending")


def _answering_active(row, now) -> bool:
    answering = float(triage.of(row).get("answering") or 0)
    return bool(answering and now - answering < triage.ANSWERING)


def _escalate_detail(
    env, record, why, *, by="lead", context="", background="", recommend="", if_not="", cost="", evidence="",
    project="", skip_answering=False,
) -> tuple[bool, bool]:
    """Internal helper for ``escalate`` returning ``(moved_now, card_sent)``.
    Checks triage state, optional ``project``, and optional active ``answering`` claim under the question lock so a
    concurrent lead claim is never overwritten."""
    state = Path(env.state_dir)
    path = question_path(state, record["token"])
    extra = {
        k: cut(v, limit)
        for k, v, limit in (
            ("context", context, 2000),
            ("background", background, 2000),
            ("evidence", evidence, 2000),
            ("recommend", recommend, 400),
            ("if_not", if_not, 1000),
            ("cost", cost, 1000),
        )
        if v
    }

    def change(row):
        if not triage.held(row):
            return None
        if project and triage.of(row).get("project") != project:
            return None
        now = time.time()
        if skip_answering and _answering_active(row, now):
            return None
        # Clear any unsent lead/steward claim intent so a later owner answer on this escalated question is never
        # misclassified as a lead bounce or lead answer.
        cleaned = {k: v for k, v in triage.of(row).items()
                   if k not in ("answering", "action", "event", "mode", "reason", "evidence", "actor", "delivery_outcome")}
        return {**triage.moved({**row, "triage": cleaned}, triage.ESCALATED, why=cut(why, 400), by=by, at=now, **extra),
                "display_pending": True}

    moved = update_question(path, change)
    if moved is None:
        return False, False
    found = triage.of(moved)
    owner = moved.get("steward")
    if isinstance(owner, dict) and owner.get("lead"):
        label = f"「{owner.get('project_name') or '原专项'}」负责人"
    else:
        label = topic_label(state, moved.get("topic_id")) or str(moved.get("topic_id"))[:8]
    if found.get("project"):
        if not moved.get("steward") and moved.get("topic_id"):
            reset_bounce_streak(state, found["project"], moved.get("topic_id"), token=str(moved.get("token") or ""))
        log_row(state, found["project"], f"转给你：{label} · {summary(moved)}" + (f"（{cut(why, 60)}）" if why else ""),
                topic=moved.get("topic_id"), kind="escalated")
    ok = False
    try:
        ok = show(env, moved)
    except Exception as exc:  # noqa: BLE001 - the 重新投递 below is the way back
        env.runtime.log(f"question triage escalation failed token={str(moved.get('token'))[:8]}: {type(exc).__name__}")
    if not ok and moved.get("native_live_question") is True:
        # The turn still runs and waits on it: its record is not failed (a terminal status its runner could not leave, rule
        # 4); the card is asked for again by the sweep and by the owner's next message (``reshow``).
        upsert_job_record(state, moved.get("job_key"), question_delivery_ok=False)
    elif not ok:
        upsert_job_record(state, moved.get("job_key"), status="failed", question_delivery_ok=False,
                          status_message="问题要主人答，但问题控件还没送到；请重新投递")
    return True, ok


def escalate(
    env, record, why, *, by="lead", context="", background="", recommend="", if_not="", cost="", evidence="",
    project="", skip_answering=False,
) -> bool:
    """The held question sent on to the owner: its triage moves to ``escalated`` (with ``why``, which its card says), and the card
    goes out through the door the question would have used. True when the card was sent; a card that could not go is made good by
    the topic's 重新投递 (the task's record says its question was not delivered). A question no longer held changes nothing (False).
    ``context`` (background), ``recommend`` (the option the lead recommends), ``if_not`` (what not taking it costs), and optional
    ``evidence``/``background``/``cost`` go into the triage record in full for the 1-minute decision page and compactly on the card
    (cards/question_cards.py ``lead_notes``)."""
    _, ok = _escalate_detail(
        env, record, why, by=by, context=context, background=background, recommend=recommend,
        if_not=if_not, cost=cost, evidence=evidence, project=project, skip_answering=skip_answering,
    )
    return ok


def unshown(record) -> bool:
    """A live or standalone steward question handed on to the owner whose card never went: pending, ``display_pending``,
    escalated. Its turn waits on it while nobody sees it (the task runner did not acknowledge ``show_question`` in time,
    or its card failed)."""
    return (isinstance(record, dict) and record.get("status", "pending") == "pending"
            and (record.get("native_live_question") is True
                 or (bool(record.get("steward")) and not record.get("body_delivery_required")))
            and record.get("display_pending") is True and triage.state(record) == triage.ESCALATED)


def reshow_due(record, now) -> bool:
    """Whether the sweep asks for ``record``'s card again: unshown, fewer than RESHOW_TRIES tries, RESHOW_EVERY seconds since the
    last one (or the hand-over)."""
    found = triage.of(record)
    last = float(found.get("reshown_at") or found.get("at") or 0)
    return unshown(record) and int(found.get("reshows") or 0) < RESHOW_TRIES and now - last >= RESHOW_EVERY


def reshow(env, record, now=None) -> bool:
    """The card of an ``unshown`` question asked for again (``show``: of the task runner that waits on it), the try counted in its
    triage (``reshows``, ``reshown_at``) first. Whether it went out; a question no longer unshown changes nothing (False). Never
    raises. A task that is gone has no runner to ask: its question is retired instead (Questions.retire_orphaned_live_questions)."""
    state, now = Path(env.state_dir), time.time() if now is None else now
    stamped = update_question(question_path(state, record["token"]), lambda row: {
        **row, "triage": {**triage.of(row), "reshown_at": now, "reshows": int(triage.of(row).get("reshows") or 0) + 1}}
        if unshown(row) else None)
    if stamped is None:
        return False
    ok = False
    try:
        ok = show(env, stamped)
    except Exception as exc:  # noqa: BLE001 - the next try, or the owner's next message, asks again
        env.runtime.log(f"question triage card again failed token={str(record.get('token'))[:8]}: {type(exc).__name__}")
    env.runtime.log(f"question triage card again token={str(record.get('token'))[:8]} try={triage.of(stamped)['reshows']} ok={ok}")
    return ok


def question_target(env, record):
    state, topic = Path(env.state_dir), record["topic_id"]
    if record.get("steward", {}).get("lead"):
        project = projects.read_record(state, record["steward"]["project_key"])
        if project.get("lead_topic_id") == topic and project.get("chat_id") == record["chat_id"]:
            return project_lead.lead_target(env, project)
        return None
    found = env.topics.target(state, topic, record["chat_id"])
    return (found[0], dataclasses.replace(found[1], topic_id=topic)) if found else None


def show(env, record) -> bool:
    """The card of ``record`` (a question that was held and is the owner's now) sent, as its own Harness's app sends one."""
    from covey.app.redelivery import delivery_context
    from covey.app.runner_ipc import show_in_runner  # Here: runner_ipc's inbox reaches back to show_here.
    state, topic, chat = Path(env.state_dir), str(record.get("topic_id")), str(record.get("chat_id"))
    found = question_target(env, record)
    if found is None:
        return False
    app, ctx = found
    if record.get("native_live_question") is True:
        # The turn still runs and waits on it. In a task runner (the usual case) only that process holds the live
        # control the answer goes to, and what the turn has written so far: it shows the card and its top-level copy
        # (show_here). T488 #5528, 2026-11-21: this Bridge's RemoteControl has none of it, so the card never went.
        handed = show_in_runner(app.questions.runtime, state, record)
        if handed is not None:
            return handed
        job = app.questions.runtime.jobs.live_job(topic, chat, record.get("job_id"))
        return bool(job is not None and app.questions.show_handed_on(ctx, job, record))
    if record.get("steward") and not record.get("body_delivery_required"):
        path = question_path(state, record["token"])
        sent = False
        with resource_lock("question-card", str(path.absolute())):
            current = read_object(path)
            if not current or current.get("status", "pending") != "pending" or not current.get("display_pending"):
                return bool(current and current.get("question_message_id"))
            if current.get("question_message_id"):
                app.questions.display.commit_display(ctx, path, True)
                sent = True
            else:
                with run_dir.inflight_intent(
                    ctx.state_dir,
                    kind="question_card",
                    key=str(current.get("token") or path.stem),
                    detail=f"steward question card {str(current.get('token') or path.stem)[:12]}",
                    shutdown=getattr(getattr(app.questions, "runtime", None), "shutdown", None),
                ) as intent:
                    if intent is None:
                        return False
                    intent.mark_io_started()
                    set_failure(None)
                    sent = bool(app.questions.publish_question_card(ctx, current, visible={**current, "display_pending": False}))
                    failure = last_failure()
                    after = read_object(path) or current
                    if sent or after.get("question_message_id"):
                        sent = True
                        app.questions.display.commit_display(ctx, path, True)
                    else:
                        if is_ambiguous_failure(failure):
                            intent.mark_uncertain(reason=getattr(failure, "category", "") or "ambiguous_question_card")
                        else:
                            intent.abort()
                        if after.get("status", "pending") == "pending" and not after.get("question_message_id"):
                            app.questions.display.commit_display(ctx, path, False)
        if sent:
            current = read_object(path) or record
            try:
                app.questions.display.paint_task_card(ctx, current)
            except Exception as exc:  # noqa: BLE001 - the card is out; the task card keeps its older line
                env.runtime.log(f"question triage task card not repainted: {type(exc).__name__}")
        return bool(sent)
    original = find_job_record(state, record.get("job_key")) or {}
    if not original:
        return False
    rebuilt = saved_job(original, chat, topic, original.get("reply_to_message_id") or ctx.reply_to_message_id,
                        checkpoint_question_deferred=original.get("checkpoint_question_deferred", False))
    sent = bool(app.questions.deliver_checkpoint_questions(delivery_context(ctx, original, rebuilt), rebuilt, False))
    if sent:
        current = read_object(question_path(state, record["token"])) or record
        try:
            app.questions.display.paint_task_card(ctx, current)
        except Exception as exc:  # noqa: BLE001 - the card is out; the task card keeps its older line
            env.runtime.log(f"question triage task card not repainted: {type(exc).__name__}")
        # The card above went to the topic's thread. The turn ended while the question was held, so its top-level
        # copy (app/butler_relay.py mirror_questions) was not made then: made now, with what the turn wrote above it,
        # so the owner sees it in the private chat.
        try:
            job = find_job_record(state, record.get("job_key")) or None
            notes = stage_notes((load_trace(state, job) or {}).get("steps")) if job else []
            app.questions.display.mirror(ctx, current,
                                         with_stage_notes((job or {}).get("final_text") or "", notes), job=job)
        except Exception as exc:  # noqa: BLE001 - the card is in its thread and on the board
            env.runtime.log(f"question triage top-level copy failed: {type(exc).__name__}")
    return sent


def show_here(questions, ctx, job, record, written) -> bool:
    """The live question ``record`` (held, the owner's now) shown by the process that runs ``job``, the turn waiting on it
    (``questions``: its Harness's Questions, app/questions.py show_handed_on; in a task runner its inbox's
    runner_ipc.SHOW_QUESTION): its card (``retry_live_questions``, which checks the question is still the backend's), the
    task card's line, and the copy at the private chat's top level with what the turn wrote before it asked (``written()``,
    app/native_questions.py turn_output, as a question that was never held gets it). Whether the card went out; never
    raises."""
    state, token = Path(ctx.state_dir), str(record.get("token"))
    try:
        message = questions.retry_live_questions(ctx, record.get("chat_id"), job)
    except Exception as exc:  # noqa: BLE001 - the task's record says the question was not delivered
        questions.runtime.log(f"question triage live card failed token={token[:8]}: {type(exc).__name__}")
        return False
    if not (message and message.startswith("原生问题控件已重新投递")):
        questions.runtime.log(f"question triage live card not sent token={token[:8]}: {message}")
        return False
    current = read_object(question_path(state, token)) or record
    try:
        questions.display.paint_task_card(ctx, current)
    except Exception as exc:  # noqa: BLE001 - the card is out; the task card keeps its older line
        questions.runtime.log(f"question triage task card not repainted: {type(exc).__name__}")
    try:
        questions.display.mirror(ctx, current, written(), job=job)
    except Exception as exc:  # noqa: BLE001 - the card is in its thread and on the board
        questions.runtime.log(f"question triage top-level copy failed: {type(exc).__name__}")
    return True


def _steward_uncertain_needs_card(record, now=None) -> bool:
    """Whether an uncertain steward question still lacks a top-level owner verification card and has retries left."""
    if not (isinstance(record, dict) and record.get("status") == "uncertain" and record.get("steward")):
        return False
    if record.get("question_message_id"):
        return False
    found = triage.of(record)
    tries = int(found.get("uncertain_reshows") or 0)
    if tries >= RESHOW_TRIES:
        return False
    if now is None or tries == 0:
        return True
    last = float(found.get("uncertain_reshown_at") or found.get("at") or 0)
    return now - last >= RESHOW_EVERY


def _show_uncertain_card(env, path, record) -> bool:
    """Publish a top-level verification card once for an uncertain steward question that never had a card."""
    found = question_target(env, record)
    if found is None:
        return False
    app, ctx = found
    sent = False
    with resource_lock("question-card", str(path.absolute())):
        current = read_object(path)
        if not current or current.get("status") != "uncertain":
            return bool(current and current.get("question_message_id"))
        if current.get("question_message_id"):
            return True
        with run_dir.inflight_intent(
            ctx.state_dir,
            kind="question_card",
            key=f"uncertain-{current.get('token') or path.stem}",
            detail=f"steward uncertain card {str(current.get('token') or path.stem)[:12]}",
            shutdown=getattr(getattr(app.questions, "runtime", None), "shutdown", None),
        ) as intent:
            if intent is None:
                return False
            intent.mark_io_started()
            set_failure(None)
            sent = bool(app.questions.publish_question_card(ctx, current, visible={**current, "display_pending": False}))
            failure = last_failure()
            after = read_object(path) or current
            if sent or after.get("question_message_id"):
                sent = True
            elif is_ambiguous_failure(failure):
                intent.mark_uncertain(reason=getattr(failure, "category", "") or "ambiguous_question_card")
            else:
                intent.abort()
    if sent:
        current = read_object(path) or record
        try:
            app.questions.display.paint_task_card(ctx, current)
        except Exception as exc:  # noqa: BLE001 - the verification card is out
            env.runtime.log(f"question triage uncertain task card not repainted: {type(exc).__name__}")
    return bool(sent)


def _settle_uncertain_steward(env, path, record, *, who="", detail="", now=None) -> tuple[bool, bool]:
    """Move an uncertain held question out of HELD and ensure the owner receives a top-level verification card."""
    state = Path(env.state_dir)
    now = time.time() if now is None else now
    label_who = who or (record["steward"].get("name") if isinstance(record.get("steward"), dict) else "") or "负责人"
    action_word = "打回" if triage.of(record).get("action") == "bounce" else "代答"
    why = f"{label_who}的{action_word}已保存但送达未确认" + (f"：{cut(detail, 80)}" if detail else "")

    def move(row):
        if row.get("status") != "uncertain" or triage.state(row) != triage.HELD:
            return None
        return triage.moved(row, triage.ESCALATED, why=cut(why, 120), by="error", at=now, answering=0,
                            delivery_outcome="unconfirmed")

    moved = update_question(path, move)
    latest = moved or read_object(path) or record
    if moved is not None:
        found = triage.of(moved)
        owner = moved.get("steward")
        if isinstance(owner, dict) and owner.get("lead"):
            label = f"「{owner.get('project_name') or '原专项'}」负责人"
        else:
            label = topic_label(state, moved.get("topic_id")) or str(moved.get("topic_id"))[:8]
        if found.get("project"):
            log_row(state, found["project"],
                    f"待主人核查：{label} · {summary(moved)}（{action_word}已保存但送达未确认）",
                    topic=moved.get("topic_id"), kind="escalated")
    if not latest.get("steward") or latest.get("question_message_id"):
        return moved is not None, bool(latest.get("question_message_id"))
    stamped = update_question(path, lambda row: {
        **row,
        "triage": {**triage.of(row), "uncertain_reshown_at": now,
                   "uncertain_reshows": int(triage.of(row).get("uncertain_reshows") or 0) + 1},
    } if _steward_uncertain_needs_card(row) else None)
    if stamped is None:
        current = read_object(path) or latest
        return moved is not None, bool(current.get("question_message_id"))
    sent = False
    try:
        sent = _show_uncertain_card(env, path, stamped)
    except Exception as exc:  # noqa: BLE001 - sweep retries up to RESHOW_TRIES
        env.runtime.log(f"question triage uncertain card failed token={str(stamped.get('token'))[:8]}: {type(exc).__name__}")
    return moved is not None, sent


def has_pending_work(state_dir) -> bool:
    """Whether any triage held, pending-ledger, unshown escalated, or unnotified uncertain steward question still requires sweeping."""
    state = Path(state_dir)
    if lead_held(state) or pending_ledger_questions(state):
        return True
    store = directory_store(state / "questions")
    if any(unshown(row) and int(triage.of(row).get("reshows") or 0) < RESHOW_TRIES for _, row in store.query(status="pending")):
        return True
    return any(_steward_uncertain_needs_card(row) for _, row in store.query(status="uncertain"))


def review_failure(state, record, now):
    if not projects.enabled() or not steward.review_scope(state, record):
        return "跟进已暂停、结束或原现场已变更"
    if triage.expired(record, now):
        return "三分钟内未完成审阅"
    if project_gates.owner_risk(record["questions"]):
        return "需要主人本人确认"
    inbox = project_lead.inbox_dir(state, record["steward"]["id"])
    taken = read_object(inbox / f"review-{record['token']}.json").get("taken_by")
    if taken and (find_job_record(state, taken) or {}).get("status") in {"done", "failed", "cancelled", "blocked", "interrupted"}:
        return "审阅任务未能完成"
    return ""


def sweep(env, now=None) -> None:
    """The Bridge's look at the held questions (app/project_loop.py ProjectLoop.tick): a receipt for each one the lead has not been
    told of, and the owner's turn for each one that waited its 180 seconds, whose project stopped, or that was handed back. An
    answer the lead sent to a task process is settled here too: ``answered_by_lead`` once the question record shows it landed,
    the owner's turn when it did not within ANSWERING seconds. An answer on its way (ANSWERING seconds) leaves its question alone.
    With the switch off nobody handles a held question: all of them are the owner's (``closed``; the Bridge's start does it once)."""
    if not getattr(env, "state_dir", None):
        return
    state, now = Path(env.state_dir), time.time() if now is None else now
    closed = not triage.enabled()
    for path, record in lead_held(state):
        try:
            found = triage.of(record)
            answering = float(found.get("answering") or 0)
            if record.get("status", "pending") != "pending":
                if record.get("steward"):
                    if record.get("status") == "uncertain":
                        _settle_uncertain_steward(env, path, record, now=now)
                        continue
                    if is_closed(record) or delivery_confirmed(record):
                        settled_review(state, record, now=now)
                        continue
                    if delivery_in_flight(record) and answering and now - answering >= triage.ANSWERING:
                        job = find_job_record(state, record.get("job_key")) or {}
                        if job.get("status") not in RUNNING:
                            update_question(path, lambda row: triage.moved(row, triage.ESCALATED, why="原生回答未收到任务确认",
                                                                           by="error", at=now, answering=0,
                                                                           delivery_outcome="unconfirmed")
                                            if triage.state(row) == triage.HELD and delivery_in_flight(row) else None)
                            continue
                    settled_review(state, record, now=now)
                    continue
                status = record.get("status")
                if status == "uncertain":
                    _settle_uncertain_steward(env, path, record, now=now)
                    continue
                if delivery_confirmed(record) or is_closed(record):
                    settled_review(state, record, now=now)
                    continue
                if delivery_in_flight(record) and answering and now - answering >= triage.ANSWERING:
                    job = find_job_record(state, record.get("job_key")) or {}
                    token = str(record.get("token") or "")
                    if job.get("status") not in RUNNING and not (
                        status == "submitting" and token and find_job_record(state, "answer-" + token)
                    ):
                        why = "原生打回未收到任务确认" if found.get("action") == "bounce" else "原生回答未收到任务确认"
                        moved = update_question(path, lambda row: triage.moved(row, triage.ESCALATED, why=why,
                                                                               by="error", at=now, answering=0,
                                                                               delivery_outcome="unconfirmed")
                                                if triage.state(row) == triage.HELD and delivery_in_flight(row) else None)
                        if moved and found.get("project"):
                            label = topic_label(state, moved.get("topic_id")) or str(moved.get("topic_id"))[:8]
                            log_row(state, found["project"], f"待主人核查：{label} · {summary(moved)}（{why}）",
                                    topic=moved.get("topic_id"), kind="escalated")
                continue
            if answering and now - answering < triage.ANSWERING:
                continue  # The lead's answer is being sent: neither the pause, nor the time, nor the switch takes the question.
            if record.get("steward"):
                why = "代答未送达" if answering else review_failure(state, record, now)
                if why:
                    escalate(env, record, why, by="system", skip_answering=not answering)
                elif not found.get("receipt"):
                    receipt(state, record["steward"], record, now)
            elif closed:
                escalate(env, record, "问题分流已关闭", by="switch", skip_answering=True)
            elif answering:
                why = "负责人的打回没有送到" if found.get("action") == "bounce" else "负责人的回答没有送到"
                escalate(env, record, why, by="error")
            else:
                held_pid = found.get("project") or ""
                cur_proj = projects.topic_project(state, str(record.get("topic_id") or ""))
                if cur_proj is None or cur_proj.role != projects.MEMBER or cur_proj.id != held_pid:
                    escalate(env, record, "话题已不在原专项里", by="project", project=held_pid, skip_answering=True)
                elif projects.read_record(state, held_pid).get("state") != projects.ACTIVE:
                    escalate(env, record, "专项现在没有在做", by="project", project=held_pid, skip_answering=True)
                elif triage.expired(record, now):
                    escalate(env, record, "3 分钟没人处理", by="timeout", project=held_pid, skip_answering=True)
                elif not found.get("receipt"):
                    receipt(state, projects.read_record(state, held_pid), record, now)
        except Exception as exc:  # noqa: BLE001 - the others are looked at all the same
            env.runtime.log(f"question triage sweep failed token={str(record.get('token'))[:8]}: {type(exc).__name__}")
    for path, record in pending_ledger_questions(state):
        try:
            _flush_lead_ledger(state, path, record)
        except Exception as exc:  # noqa: BLE001 - retry on next sweep
            env.runtime.log(f"question triage ledger flush failed token={str(record.get('token'))[:8]}: {type(exc).__name__}")
    for _, record in directory_store(state / "questions").query(status="pending"):
        if reshow_due(record, now):
            reshow(env, record, now)
    for path, record in directory_store(state / "questions").query(status="uncertain"):
        if _steward_uncertain_needs_card(record, now):
            try:
                _settle_uncertain_steward(env, path, record, now=now)
            except Exception as exc:  # noqa: BLE001 - the others are looked at all the same
                env.runtime.log(f"question triage uncertain sweep failed token={str(record.get('token'))[:8]}: {type(exc).__name__}")


def settle_closed(env) -> None:
    """The Bridge's start with the question triage off: the questions an earlier run held go to the owner, once (ProjectLoop runs
    only with COVEY_PROJECTS=1, and the questions' directory is not a thing to scan every few seconds)."""
    if not triage.enabled():
        sweep(env)


def escalate_moved(env, topic_id, from_pid, from_name="", to_name="") -> MoveEscalation:
    """Escalate any question of ``topic_id`` still held for ``from_pid``'s lead to the owner after a cross-project move.
    Checks the latest triage project and active ``answering`` claim under the question lock so an in-flight lead claim
    is never overwritten. Returns ``MoveEscalation(sent, pending)`` reflecting actual card delivery."""
    if not getattr(env, "state_dir", None):
        return MoveEscalation(0, 0)
    state, sent, pending = Path(env.state_dir), 0, 0
    why = f"话题已从专项「{from_name or '原专项'}」移到「{to_name or '目标专项'}」"
    for _, record in held_questions(state, {topic_id}):
        reviewer = triage.of(record).get("project")
        if record.get("steward", {}).get("project_key", reviewer) != from_pid:
            continue
        moved, ok = _escalate_detail(env, record, why, by="project", project=reviewer, skip_answering=True)
        if not moved:
            continue
        if ok:
            sent += 1
        else:
            pending += 1
    return MoveEscalation(sent, pending)


def owner_spoke(env, topic, chat) -> None:
    """The owner wrote in ``topic``: the questions held there for the lead go to them now (their message is then the answer, or a
    note, as with any question card of the topic). A question whose answer is on its way stays with the lead. A card that cannot be
    sent leaves the question held and the topic's old refusal (app/interaction.py). Never raises. Nothing is sent from under a lock."""
    try:
        now = time.time()
        for _, record in held_questions(Path(env.state_dir), {topic}):
            if record.get("chat_id") == chat and not _answering_active(record, now):
                escalate(env, record, "你在这个话题里说话了", by="owner", skip_answering=True)
    except Exception as exc:  # noqa: BLE001 - the topic's own refusal says what to do
        env.runtime.log(f"question triage hand-over failed: {type(exc).__name__}")


def receipt(state_dir, project, record, now) -> None:
    """The ``question`` receipt of a held question, once (marked on the record after: a crash between the two writes it again,
    which wakes the lead no more than once more)."""
    label = topic_label(Path(state_dir), record.get("topic_id")) or str(record.get("topic_id"))[:8]
    first = (record.get("questions") or [{}])[0]
    if record.get("steward"):
        label = f"「{record['steward']['project_name']}」{'负责人' if record['steward']['lead'] else label}"
    project_lead.add_receipt(state_dir, project["id"], RECEIPT,
                             f"{label} 的任务 #{record.get('job_id')} 问：{cut(str(first.get('question') or ''), 160)}"
                             "（交给你：能答或低风险可逆用 project_answer，可自查自修或缺背景用 project_bounce 打回，不能就 project_escalate；3 分钟没处理会转给主人）",
                             thread=str(record.get("topic_id") or ""), at=now,
                             receipt_id="review-" + record["token"] if record.get("steward") else "")
    update_question(question_path(state_dir, record["token"]),
                    lambda row: {**row, "triage": {**triage.of(row), "receipt": True}} if triage.held(row) else None)


# The grounds of an answer the lead gives in the owner's place (``grounds``; project_answer's ``evidence``).

MSG = "msg:"  # A ground that names the owner's own message in the project: msg:<message id>.
MESSAGE_ID = re.compile(r"[0-9A-Za-z_\-]{4,128}")
SPLIT = re.compile(r"[,，、;；\s]+")  # Grounds given as one string (the schema asks for a list).
GROUNDS_MAX = 6
GROUND_TEXT = 40  # Characters of a ground's words in the answer's note.
NO_GROUNDS = ("要写 evidence：你依据的专项记忆条目 id（状态包专项记忆每行开头〔〕里的）或主人原话 msg:<消息 id>；"
              "没有依据就用 project_escalate 转给主人。")
ESCALATE = "依据不够就用 project_escalate 转给主人（写清你推荐哪个），不要换个说法再答。"
NOT_OWNER = ("这些依据都不是主人说的：待核对参考是你整理的口径，（无出处）的旧记录条件可能不全，都不能单独作为替主人答题的依据。"
             "用 project_escalate 转给主人，写清你推荐哪个、为什么。")
WHO = {turn_source.LEVEL_OWNER: "你说的", turn_source.LEVEL_AGENT: "它总结的"}


def ground_id(text) -> str:
    """An evidence as the lead wrote it, the decorations it may have copied from the pack taken off (〔〕, a ref's
    ``project:<id>:`` head)."""
    text = " ".join(str(text or "").split()).strip("〔〕[]【】 ")
    return text.rsplit(":", 1)[-1] if text.startswith("project:") else text


def owner_message(env, project, message_id) -> dict:
    """The job record of ``message_id`` when it is the owner's own words in ``project`` (its lead's topic or a member topic, its
    chat): a message the Bridge took in from him (project_lead.owner_message), sent by him (app/access.py owner_turn); else
    {}."""
    record = (find_job_record(Path(env.state_dir), message_id) or {}) if MESSAGE_ID.fullmatch(message_id) else {}
    topics = {str(project.get("lead_topic_id") or ""), *(topic for topic in project.get("threads") or () if isinstance(topic, str))}
    access = getattr(getattr(env, "runtime", None), "access", None)
    if (record.get("message_id") != message_id or record.get("topic_id") not in topics or record.get("chat_id") != project.get("chat_id")
            or not project_lead.owner_message(record) or access is None
            or not access.owner_turn(str(record.get("chat_id") or ""), str(record.get("sender_id") or ""))):
        return {}
    return record


def grounds(env, project, evidence, *, strict=False) -> list:
    """The grounds the lead gave for answering in the owner's place (project_answer's ``evidence``), each checked here and
    never taken from what the model says of it: [{ref, kind (memory or message), level, layer, part, text}]. An entry id is a
    line of the project's memory (core/project_memory.py entries; its level and layer core/memory.py describe's); msg:<message
    id> (or the bare id) the owner's own message in the project (``owner_message``). ValueError says what is wrong, and the
    answer is not sent: none given, one that is not there (made up), a style line, one voided, done, superseded or only for
    that once (``ONCE``), or none of the owner's words among them (the lead's notes, 待核对参考, and the owner's older lines
    without an origin are never the ground alone)."""
    given = evidence if isinstance(evidence, list) else SPLIT.split(evidence) if isinstance(evidence, str) else []
    if strict:
        for item in given:
            raw = str(item).strip("〔〕[]【】 ")
            if not isinstance(item, str) or (raw.startswith("project:") and raw != f"project:{project['id']}:{ground_id(raw)}"):
                raise ValueError("依据必须来自问题所在专项。")
    given = list(dict.fromkeys(ground_id(item) for item in given if ground_id(item)))
    if not given:
        raise ValueError(NO_GROUNDS)
    if len(given) > GROUNDS_MAX:
        raise ValueError(f"依据最多 {GROUNDS_MAX} 条，这次写了 {len(given)} 条：只留真正依据的那几条。")
    rows = {row["id"]: row for row in project_memory.entries(Path(env.state_dir), project)}
    found, problems = [], []
    for ref in given:
        message = ref[len(MSG):] if ref.startswith(MSG) else ref if ref.startswith(project_lead.OWNER_PREFIXES) else ""
        if message:
            record = owner_message(env, project, message)
            if strict and (not record.get("user_text") or record.get("status") == "cancelled"
                           or record.get("stop_source") == "recall" or record.get("expired")
                           or any((row.get("origin") or {}).get("message_id") == message
                                  and (core_memory.describe(row)["valid"] != "active" or row.get("applies") == project_memory.ONCE)
                                  for row in rows.values())):
                record = {}
            if not record:
                problems.append(f"{ref} 不是主人在这个专项里说的话（消息 id 抄状态包“主人在专项里说过的话”里的）")
                continue
            found.append({"ref": MSG + message, "kind": "message", "level": turn_source.LEVEL_OWNER, "layer": "", "part": "",
                          "text": cut(record.get("user_text"), 200)})
            continue
        row = rows.get(ref)
        if row is None:
            problems.append(f"{ref} 不在这个专项的记忆里（id 抄状态包专项记忆每行开头〔〕里的）")
            continue
        facts = core_memory.describe(row)
        if row.get("kind") == "style":
            problems.append(f"{ref} 是汇报风格，不是答题的依据")
        elif row.get("deleted") or facts["valid"] == "void":
            problems.append(f"{ref} 已作废，不再适用")
        elif facts["layer"] == core_memory.HISTORY:
            problems.append(f"{ref} 已经做完或被替代，进了历史记录，不再适用")
        elif facts["applies"] == project_memory.ONCE:
            problems.append(f"{ref} 只限当次，不能拿来答别的题")
        elif strict and (facts["level"] != turn_source.LEVEL_OWNER or facts["valid"] != "active"
                         or facts["superseded_by"] or facts["layer"] not in {core_memory.DECISION, core_memory.RULE}):
            problems.append(f"{ref} 不是仍有效的主人决定或约定")
        else:
            found.append({"ref": ref, "kind": "memory", "level": facts["level"], "layer": facts["layer"],
                          "part": facts["part"] or "", "text": cut(row.get("text"), 200), "applies": facts["applies"]})
    if problems:
        raise ValueError("；".join(problems) + "。" + ESCALATE)
    if not any(item["level"] == turn_source.LEVEL_OWNER for item in found):
        raise ValueError(NOT_OWNER)
    return found


def ground_tag(item) -> str:
    """Who said a ground and which layer it is, short: 你说的·当前决定, 主人原话, 它总结的·待核对参考."""
    if item["kind"] == "message":
        return "主人原话"
    return WHO.get(item["level"], "它总结的") + "·" + core_memory.PART_WORDS.get(item["part"], core_memory.LAYER_WORDS.get(item["layer"], ""))


def ground_note(found) -> str:
    """The 补充说明 of an answer the lead gave on ``found`` (``grounds``): who answered and on what, for the topic and the owner to
    check; NOTE without grounds."""
    if not found:
        return NOTE
    return "（负责人替主人答的，依据：" + "；".join(f"{item['ref']} {ground_tag(item)}「{cut(item['text'], GROUND_TEXT)}」"
                                              for item in found) + "）"


def ground_row(found) -> str:
    """The head of an answer's 分流记录 line with its grounds, short enough to show before the line is clipped."""
    if not found:
        return "答了："
    tags = list(dict.fromkeys(ground_tag(item) for item in found))
    return f"答了（依据 {'、'.join(tags[:2])}{f' 等 {len(found)} 条' if len(found) > 2 else ''}）："


def reviewed_question(state, project, token):
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{16}", token):
        raise ValueError("请用交给你审阅的原题编号。")
    row = read_object(question_path(state, token))
    if (not triage.held(row) or row.get("token") != token or row.get("steward", {}).get("id") != project["id"]
            or triage.of(row).get("project") != project["id"] or row.get("chat_id") != project["chat_id"]
            or triage.of(row).get("answering") or row["steward"]["risk"] or review_failure(state, row, time.time())):
        raise ValueError("原题不在你的有效审阅范围内，或已转给主人。")
    return row


def _flush_lead_ledger(state_dir, path, record) -> bool:
    """Durably and idempotently flush a confirmed lead/steward settlement (bounce streak + triage audit row)
    into the project record on the Bridge side. Keeps ``ledger_pending=True`` on OSError so a later sweep or
    settlement recovers it without losing counts or duplicating rows."""
    state = Path(state_dir)
    current = read_object(path) or record
    saved_triage = triage.of(current)
    if not saved_triage.get("ledger_pending"):
        return True
    token = str(current.get("token") or "")
    topic = str(current.get("topic_id") or "")
    tstate = saved_triage.get("state")
    at = float(saved_triage.get("ledger_at") or saved_triage.get("at") or time.time())
    owner = current.get("steward")

    def clear_pending():
        update_question(path, lambda row: {**row, "triage": {**triage.of(row), "ledger_pending": False}}
                        if triage.of(row).get("ledger_pending") else None)

    if isinstance(owner, dict):
        pid = str(owner.get("id") or "")
        if not pid or tstate != triage.ANSWERED:
            clear_pending()
            return True
        if current.get("response_kind") == "feedback":
            detail = f"{summary(current)} → 补充说明：{cut(str(current.get('feedback') or ''), ROW)}"
        else:
            detail = summary(current, current.get("answers"))
        line = f"「{owner.get('project_name') or '原专项'}」 · {detail}"
        row_obj = {"at": at, "text": cut("代答：" + line, 300), "token": token, "topic": topic, "kind": "answered",
                   "source": owner, **({"evidence": list(saved_triage.get("evidence") or ())} if saved_triage.get("evidence") else {})}

        def change_steward(data):
            rows = data.get("triage") if isinstance(data.get("triage"), list) else []
            if not any(isinstance(r, dict) and r.get("token") == token and r.get("kind") == "answered" for r in rows):
                rows.append(row_obj)
                data["triage"] = rows[-LOG_KEPT:]

        try:
            projects.update(state, pid, change_steward)
        except (OSError, ValueError):
            return False
        except KeyError:
            clear_pending()
            return True
        clear_pending()
        return True

    pid = str(saved_triage.get("project") or "")
    if not pid or tstate not in {triage.BOUNCED, triage.ANSWERED}:
        clear_pending()
        return True
    label = topic_label(state, topic) or topic[:8]
    done_at = last_done_at(state, topic)

    def change_lead(data):
        rows = data.get("triage") if isinstance(data.get("triage"), list) else []
        if tstate == triage.BOUNCED:
            count = _apply_bounce_streak(data, state, topic, token, at, done_at)
            reason_clean = str(saved_triage.get("reason") or saved_triage.get("why") or "")
            if not any(isinstance(r, dict) and r.get("token") == token and r.get("kind") == "bounced" for r in rows):
                line = f"{label} · {summary(current)}"
                row_obj = {"at": at, "text": cut(f"打回（第 {count}/{triage.BOUNCE_MAX} 次，{cut(reason_clean, 60)}）：{line}", 300),
                           "token": token, "topic": topic, "kind": "bounced",
                           **({"reason": cut(reason_clean, 160)} if reason_clean else {}),
                           **({"bounce_count": int(count)} if count else {})}
                rows.append(row_obj)
                data["triage"] = rows[-LOG_KEPT:]
        else:
            _apply_reset_streak(data, topic, token, at)
            if not any(isinstance(r, dict) and r.get("token") == token and r.get("kind") == "answered" for r in rows):
                mode = str(saved_triage.get("mode") or triage.MODE_EVIDENCE)
                reason_clean = str(saved_triage.get("reason") or "")
                ev = saved_triage.get("evidence") or ()
                given = current.get("answers") if isinstance(current.get("answers"), dict) else {}
                line = f"{label} · {summary(current, given)}"
                if mode == triage.MODE_REVERSIBLE:
                    row_obj = {"at": at, "text": cut(reversible_row(reason_clean) + line, 300), "token": token,
                               "topic": topic, "kind": "answered", "mode": triage.MODE_REVERSIBLE,
                               **({"reason": cut(reason_clean, 160)} if reason_clean else {})}
                else:
                    row_obj = {"at": at, "text": cut(ground_row(ev) + line, 300), "token": token, "topic": topic,
                               "kind": "answered", **({"evidence": list(ev)} if ev else {})}
                rows.append(row_obj)
                data["triage"] = rows[-LOG_KEPT:]

    try:
        projects.update(state, pid, change_lead)
    except (OSError, ValueError):
        return False
    except KeyError:
        clear_pending()
        return True
    clear_pending()
    return True


def _settle_lead(state, record, *, now=None):
    """Settle a non-steward project lead's held answer/bounce once delivery is confirmed (persisting
    ``ledger_pending=True`` before flushing to the project record so OSError is recoverable), or exit HELD cleanly
    without logging success when the question was cancelled/superseded/set_aside/withdrawn. Idempotent across callers."""
    token = str(record.get("token") or "")
    if not token:
        return None
    path = question_path(state, token)
    if triage.of(record).get("ledger_pending"):
        _flush_lead_ledger(state, path, record)
        return read_object(path) or record
    if triage.state(record) != triage.HELD:
        return None
    at = time.time() if now is None else float(now)
    if delivery_confirmed(record):
        found = triage.of(record)
        if not found.get("answering"):
            return None
        is_bounce = found.get("action") == "bounce"
        target = triage.BOUNCED if is_bounce else triage.ANSWERED

        def move(row):
            cur = triage.of(row)
            if triage.state(row) != triage.HELD or not delivery_confirmed(row) or not cur.get("answering"):
                return None
            extra = {"why": cur.get("why") or cut(str(cur.get("reason") or ""), 120)} if is_bounce else {}
            return triage.moved(row, target, by="lead", at=at, answering=0, ledger_pending=True, ledger_at=at, **extra)

        saved = update_question(path, move, expected={"answered"})
        if saved is None:
            latest = read_object(path)
            if latest and triage.of(latest).get("ledger_pending"):
                _flush_lead_ledger(state, path, latest)
            return None
        _flush_lead_ledger(state, path, saved)
        return read_object(path) or saved
    if is_closed(record):
        status = record.get("status")
        how = {"cancelled": "原题已取消", "superseded": "原题已收起（话题提出了新问题）",
               "set_aside": "原题已暂不处理"}.get(status, "原题已取消")
        return update_question(
            path,
            lambda row: triage.moved(row, triage.ESCALATED, why=how, by="system", at=at, answering=0)
            if triage.state(row) == triage.HELD and is_closed(row) else None,
        )
    return None


def settled_review(state, record, *, now=None):
    """只在原题确认收到回答或关闭后记账/发回执。原生题交给进程、等待确认或撤回取消时都不是已答。
    由 Bridge 侧调用（任务进程遵守规则 8 不写专项记录）。"""
    if not isinstance(record, dict):
        return
    owner = record.get("steward")
    if not isinstance(owner, dict):
        _settle_lead(state, record, now=now)
        return
    token = str(record.get("token") or "")
    if not token:
        return
    path = question_path(state, token)
    if triage.of(record).get("ledger_pending"):
        _flush_lead_ledger(state, path, record)
    if delivery_confirmed(record):
        if record.get("response_kind") == "feedback":
            detail = f"{summary(record)} → 补充说明：{cut(str(record.get('feedback') or ''), ROW)}"
        else:
            detail = summary(record, record.get("answers"))
        line = f"「{owner.get('project_name') or '原专项'}」 · {detail}"
        if triage.state(record) == triage.HELD and triage.of(record).get("answering"):
            at = time.time() if now is None else float(now)
            saved = update_question(path, lambda row:
                                    triage.moved(row, triage.ANSWERED, by="steward", at=at, answering=0,
                                                 ledger_pending=True, ledger_at=at)
                                    if triage.state(row) == triage.HELD and delivery_confirmed(row) else None,
                                    expected={"answered"})
            if saved:
                _flush_lead_ledger(state, path, saved)
        elif triage.state(record) == triage.ESCALATED and actual_submitter(record) == "owner":
            reviewer = projects.read_record(state, owner["id"])
            if (reviewer.get("state") == projects.ACTIVE and not reviewer.get("expired")
                    and owner.get("project_key") in reviewer.get("coordinating", ())):
                project_lead.add_receipt(state, owner["id"], "owner_said", "主人已在原题回复：" + line,
                                         thread=record["topic_id"], receipt_id="answer-" + token)
    elif is_closed(record) and triage.state(record) == triage.HELD:
        at = time.time() if now is None else float(now)
        how = {"cancelled": "原题已取消", "superseded": "原题已收起（话题提出了新问题）",
               "set_aside": "原题已暂不处理"}.get(record.get("status"), "原题已取消")
        update_question(path, lambda row: triage.moved(row, triage.ESCALATED, why=how, by="system", at=at, answering=0)
                        if triage.state(row) == triage.HELD and is_closed(row) else None)
    elif is_closed(record) and triage.state(record) == triage.ESCALATED:
        reviewer = projects.read_record(state, owner["id"])
        if (reviewer.get("state") == projects.ACTIVE and not reviewer.get("expired")
                and owner.get("project_key") in reviewer.get("coordinating", ())):
            how = {"cancelled": "已取消", "superseded": "已收起（话题提出了新问题）",
                   "set_aside": "主人暂不处理"}.get(record.get("status"), "已取消")
            line = f"「{owner.get('project_name') or '原专项'}」 · {summary(record)}（{how}）"
            project_lead.add_receipt(state, owner["id"], "owner_said", "原题状态更新：" + line,
                                     thread=record["topic_id"], receipt_id="closed-" + token)


def reversible_note(reason: str) -> str:
    """The 补充说明 of an answer the lead gave under the low-risk reversible rule."""
    return f"（负责人按可逆原则代答：{cut(reason, 120)}）"


def reversible_row(reason: str) -> str:
    """The head of a reversible auto-answer's 分流记录 line."""
    return f"按可逆原则代答（{cut(reason, 60)}）："


def answer(env, app, ctx, chat, project, answers, event_id, found=(), *, token="", evidence=None,
           mode=triage.MODE_EVIDENCE, reason="") -> dict:
    """project_answer: the newest held question of the topic ``ctx`` answered as the owner would, with NOTE as its 补充说明
    (``ground_note`` when it stands on grounds, ``reversible_note`` when ``mode=='reversible'``). ValueError says what
    does not fit (the answer is not sent then, and the question stays held)."""
    state = Path(env.state_dir)
    mode = str(mode or triage.MODE_EVIDENCE).strip().lower()
    reason_clean = " ".join(str(reason or "").split())[:160]
    lock_ctx = SimpleNamespace(history_path=topic_file(state, ctx.topic_id).parent / "history.jsonl")
    with topic_lock(lock_ctx):
        if "coordinating" in project:
            if mode != triage.MODE_EVIDENCE:
                raise ValueError("幕僚长不能按可逆原则代答，只能凭来源专项有效的主人依据代答。")
            record = reviewed_question(state, project, token)
            if (record["topic_id"] != ctx.topic_id or project_gates.tradeoff(record["questions"])
                    or project_gates.answer_risk(record["questions"])):
                raise ValueError("不能代答方向、承诺、核心目标、日常习惯或优先级取舍，请按原题转给主人。")
            path = question_path(state, token)
            source = projects.read_record(state, record["steward"]["project_key"])
            found = grounds(env, source, evidence, strict=True)
        else:
            if mode not in triage.MODES:
                raise ValueError("mode 只能是 evidence 或 reversible。")
            cur_proj = projects.topic_project(state, ctx.topic_id)
            if cur_proj is None or cur_proj.role != projects.MEMBER or cur_proj.id != project["id"]:
                raise ValueError("这个话题现在已经不在这个专项里了，不能替主人答题。")
            rows = [item for item in held_questions(state, {ctx.topic_id}) if triage.of(item[1]).get("project") == project["id"]]
            if not rows:
                raise ValueError("这个话题现在没有交给你的问题（可能已经转给主人，或超过 3 分钟了）。")
            path, record = rows[-1]
            hard = project_gates.answer_risk(record["questions"])
            if hard:
                raise ValueError(f"这道题触及「{hard}」，严禁代答，请补齐背景后用 project_escalate 转给主人。")
            if mode == triage.MODE_REVERSIBLE:
                if not reason_clean:
                    raise ValueError("按可逆原则代答必须写清 reason（为什么属于低风险可逆实现细节、如需改回怎么处理）。")
                risk = project_gates.reversible_risk(record["questions"])
                if risk:
                    raise ValueError(f"这道题触及「{risk}」，不能按可逆原则代答；有主人依据请填 evidence，否则请用 project_escalate 转给主人。")
        note = reversible_note(reason_clean) if mode == triage.MODE_REVERSIBLE else ground_note(found)
        if record.get("steward"):
            note = note.replace("负责人替主人", record["steward"]["name"] + "替主人", 1)
        fields = answer_fields(record, answers, note)
        now = time.time()
        ev = [{key: item[key] for key in ("ref", "kind", "level", "layer", "part")} for item in found]

        def claim(row):
            if not triage.held(row):
                return None
            if triage.of(row).get("project") != project["id"]:
                return None
            if _answering_active(row, now):
                return None
            if row.get("steward"):
                if not token or row["questions"] != record["questions"] or review_failure(state, row, now):
                    return None
                return {**row, "triage": {**triage.of(row), "answering": now, "event": event_id, "actor": "steward", "evidence": found}}
            extra = {
                "action": "answer",
                "actor": "lead",
                "mode": mode,
                **({"reason": reason_clean} if mode == triage.MODE_REVERSIBLE else {}),
                **({"evidence": ev} if ev else {}),
            }
            return {**row, "display_pending": False, "triage": {**triage.of(row), "answering": now, "event": event_id, **extra}}

        taken = update_question(path, claim)
        if taken is None:
            raise ValueError("这个问题已经不在你手上了（转给了主人，或已经有回答）。")
    try:
        app.questions.submit_answer(ctx, chat, record["token"], fields, event_id)
    except Exception as exc:
        if record.get("steward") and isinstance(exc, AnswerIncomplete):
            update_question(path, lambda row: {**row, "triage": {**triage.of(row), "answering": 0}}
                            if triage.held(row) and triage.of(row).get("event") == event_id else None)
            raise ValueError(f"没有提交：{exc}") from exc
        who = record["steward"]["name"] if isinstance(record.get("steward"), dict) and record["steward"].get("name") else "负责人"
        detail = cut(str(exc), 80)
        latest = read_object(path) or taken
        if latest.get("status") == "uncertain":
            _, card_sent = _settle_uncertain_steward(env, path, latest, who=who, detail=detail)
            if latest.get("steward"):
                if card_sent:
                    raise ValueError(f"代答已保存但送达未确认，已为主人补发核查卡，请等待主人核查：{detail}") from exc
                raise ValueError(f"代答已保存但送达未确认，核查卡暂未送达（系统将自动兜底补发），请勿重复代答：{detail}") from exc
            raise ValueError(f"回答已保存但送达未确认，请等待主人核查：{detail}") from exc
        if latest.get("status", "pending") == "pending":
            moved, _ = _escalate_detail(env, taken, f"{who}的回答没有送出：" + detail, by="error")
            if isinstance(exc, AnswerIncomplete):
                raise ValueError(f"没有提交：{exc}") from exc
            if moved:
                raise ValueError(f"回答没有送出，问题已转给主人：{detail}") from exc
        if isinstance(exc, AnswerIncomplete):
            raise ValueError(f"没有提交：{exc}") from exc
        raise ValueError(f"回答没有送出（原题状态已变为 {latest.get('status', 'unknown')}）：{detail}") from exc
    saved = read_object(path) or taken
    if record.get("steward"):
        settled_review(state, saved)
        saved = read_object(path) or saved
        if delivery_in_flight(saved):
            status = "pending"
        elif delivery_confirmed(saved):
            status = "answered"
        elif saved.get("status") == "uncertain":
            status = "uncertain"
        else:
            raise ValueError("原题已关闭，没有代答。")
        return {"label": record["steward"]["project_name"], "status": status, "line": summary(saved, saved.get("answers"))}
    settled_review(state, saved)
    saved = read_object(path) or saved
    label = topic_label(state, ctx.topic_id) or ctx.topic_id[:8]
    if is_closed(saved):
        raise ValueError("原题已关闭，没有代答。")
    if saved.get("status") == "uncertain":
        _settle_uncertain_steward(env, path, saved)
        return {"label": label, "status": "uncertain", "line": f"{label} · {summary(record)}", "mode": mode}
    if delivery_in_flight(saved):
        given = {str(key): {"answers": [str(a) for a in (value if isinstance(value, list) else [value])]} for key, value in (answers or {}).items()}
        line = f"{label} · {summary(record, given)}"
        return {"label": label, "status": "pending", "line": line, "mode": mode}
    given = saved.get("answers") if isinstance(saved.get("answers"), dict) else {}
    line = f"{label} · {summary(record, given)}"
    return {"label": label, "status": "answered", "line": line, "mode": mode}


def bounce(env, app, ctx, chat, project, reason, event_id, *, require="") -> dict:
    """project_bounce: return a held question back to its member topic (never into the owner's 等你), injecting the bounce
    reason and requirements so the topic self-checks, self-fixes, or fills in decision background. Enforces a hard upper limit
    of ``triage.BOUNCE_MAX`` consecutive bounces per topic to prevent bounce loops. Follows AGENTS.md rules 1, 4, 6."""
    if "coordinating" in project:
        raise ValueError("幕僚长不能打回原话题问题，请凭依据代答或转给主人。")
    reason_clean = " ".join(str(reason or "").split())[:200]
    require_clean = " ".join(str(require or "").split())[:300]
    if not reason_clean:
        raise ValueError("reason 不能为空：请写清打回理由与需要话题自行排查/补齐的内容。")
    state = Path(env.state_dir)
    lock_ctx = SimpleNamespace(history_path=topic_file(state, ctx.topic_id).parent / "history.jsonl")
    with topic_lock(lock_ctx):
        cur_proj = projects.topic_project(state, ctx.topic_id)
        if cur_proj is None or cur_proj.role != projects.MEMBER or cur_proj.id != project["id"]:
            raise ValueError("这个话题现在已经不在这个专项里了，不能打回问题。")
        rows = [item for item in held_questions(state, {ctx.topic_id}) if triage.of(item[1]).get("project") == project["id"]]
        if not rows:
            raise ValueError("这个话题现在没有交给你的问题（可能已经转给主人，或超过 3 分钟了）。")
        path, record = rows[-1]
        for pend_path, pend_row in pending_ledger_questions(state, {ctx.topic_id}):
            _flush_lead_ledger(state, pend_path, pend_row)
        fresh_project = projects.read_record(state, project["id"]) or project
        prev = consecutive_bounces(state, fresh_project, ctx.topic_id)
        if prev >= triage.BOUNCE_MAX:
            raise ValueError(f"这个话题已连续被打回 {prev} 次（上限 {triage.BOUNCE_MAX} 次），不能再打回；"
                             "请补齐排查背景、推荐项与代价后用 project_escalate 转给主人。")
        count = prev + 1
        body = f"打回理由（第 {count}/{triage.BOUNCE_MAX} 次）：{reason_clean}"
        if require_clean:
            body += f"\n补齐/处理要求：{require_clean}"
        if count >= triage.BOUNCE_MAX:
            body += "\n（提示：已达连续打回上限，若仍需主人拍板，下次务必附齐现状、已查事实与选项后果。）"
        fields = question_bounce_fields(record["questions"], body)
        now = time.time()

        def claim(row):
            if not triage.held(row):
                return None
            if triage.of(row).get("project") != project["id"]:
                return None
            if _answering_active(row, now):
                return None
            return {**row, "display_pending": False,
                    "triage": {**triage.of(row), "answering": now, "event": event_id, "actor": "lead", "action": "bounce",
                               "why": cut(reason_clean, 120), "reason": reason_clean}}

        taken = update_question(path, claim)
        if taken is None:
            raise ValueError("这个问题已经不在你手上了（转给了主人，或已有处理）。")
    try:
        app.questions.submit_answer(ctx, chat, record["token"], fields, event_id)
    except Exception as exc:
        detail = cut(str(exc), 80)
        latest = read_object(path) or taken
        if latest.get("status") == "uncertain":
            _settle_uncertain_steward(env, path, latest, detail=detail)
            raise ValueError(f"打回指令已保存但送达未确认，请先用 topic_read 核对，勿重复打回：{detail}") from exc
        if latest.get("status", "pending") == "pending":
            moved, _ = _escalate_detail(env, taken, "负责人的打回没有送出：" + detail, by="error")
            if moved:
                raise ValueError(f"打回没有送出，问题已转给主人：{detail}") from exc
        raise ValueError(f"打回没有送出（原题状态已变为 {latest.get('status', 'unknown')}）：{detail}") from exc
    saved = read_object(path) or taken
    settled_review(state, saved)
    saved = read_object(path) or saved
    label = topic_label(state, ctx.topic_id) or ctx.topic_id[:8]
    line = f"{label} · {summary(record)}"
    if is_closed(saved):
        raise ValueError("原题已关闭，没有打回。")
    if saved.get("status") == "uncertain":
        _settle_uncertain_steward(env, path, saved)
        return {"label": label, "status": "uncertain", "line": line, "count": prev, "limit": triage.BOUNCE_MAX}
    if delivery_in_flight(saved):
        return {"label": label, "status": "pending", "line": line, "count": count, "limit": triage.BOUNCE_MAX}
    updated_project = projects.read_record(state, project["id"]) or fresh_project
    confirmed_count = consecutive_bounces(state, updated_project, ctx.topic_id) or count
    return {"label": label, "status": "answered", "line": line, "count": confirmed_count, "limit": triage.BOUNCE_MAX}


# The owner's 不对.

ENV = None  # app/butler_env.py ButlerEnv, set by ProjectLoop: what a click on the 专项卡 needs to reach another topic.
FIX_PREFIX = "triage-fix-"  # The message id of a correction in a member topic (not a wake-up's: core/projects.py is_wake).


def attach(env) -> None:
    global ENV
    ENV = env


def correct(project, token, text) -> str:
    """The owner's correction ``text`` of the answer the lead gave to the question ``token``: queued as a message in the member
    topic (they said it, as 补充), put in the project's decision log (the lead reads the last ten every turn), and marked on the
    row. The line said to the owner. ValueError for a row that is not one of this project's answers or was corrected already."""
    env = ENV
    if env is None:
        raise ValueError("现在不能纠正：Bridge 还没准备好")
    state, pid = Path(env.state_dir), project["id"]
    row = next((r for r in project.get("triage") or () if isinstance(r, dict) and r.get("token") == token and r.get("kind") == "answered"), None)
    if row is None or row.get("corrected"):
        raise ValueError("这一条已经纠正过，或已经不在分流记录里了")
    topic, chat = str(row.get("topic") or ""), str(project.get("chat_id") or "")
    found = env.topics.target(state, topic, chat)
    if found is None:
        raise ValueError("这个话题现在不能收消息，纠正没有发出")
    app, ctx, _ = found
    message = FIX_PREFIX + str(token)[:16]  # One per question: a second click finds the row corrected.
    sent = f"（主人纠正负责人替答的那一条：{row.get('text')}）{text}"
    from covey.core.history_storage import append_history
    from covey.core.topics import remember_topic_message
    remember_topic_message(state, topic, chat, message)
    where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
    if where.topic_id != topic:
        raise ValueError("这个话题现在不能收消息，纠正没有发出")
    append_history(where.history_path, "user", sent, {"message_id": message})
    queued = app.submission.enqueue_chat_job(where, sent, chat, message, prompt_content=sent)
    decision = project_lead.entry(f"主人纠正了分流：{cut(str(row.get('text')), 120)} → {cut(text, 120)}", kind="note")

    def change(data):
        for each in data.get("triage") or ():
            if isinstance(each, dict) and each.get("token") == token and each.get("kind") == "answered":
                each["corrected"] = True
        rows = data.get("decisions") if isinstance(data.get("decisions"), list) else []
        rows.append({**decision, "report": False})
        data["decisions"] = rows[-project_lead.DECISIONS_KEPT:]
    projects.update(state, pid, change)
    if projects.memory_enabled():  # COVEY_PROJECT_MEMORY=1: the owner's word over the lead's answer is a decision of the project too (member topics start with it).
        try:
            project_memory.add(state, pid, f"主人纠正了负责人替答的：{cut(str(row.get('text')), 200)} → {text}", "decision", "owner_fix",
                               origin={"question": str(token), "topic": topic})
        except Exception as exc:  # noqa: BLE001 - the correction is sent and in the decision log whether or not the memory took it
            env.runtime.log(f"project memory of a correction failed: {type(exc).__name__}")
    return "已记下：这句话发给了那个话题" + ("" if queued is not None else "（话题现在排不上，没有发出，但已记进决定日志）") + "，也记进专项的决定日志，负责人之后照做。"

