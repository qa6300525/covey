"""How a project ends, in one place: done (its lead's project_finish, app/project/project_tools.py), cancelled (不要专项 on its card and
the lead's project_downgrade, app/project/project_clicks.py downgrade; 整理专项's merge, app/project/tidy_apply.py). Each of them calls ``end``
(tests/test_project_end.py holds every write of done or cancelled to it).

``end`` moves the record (core/projects.py update, under its lock), then ``put_away`` outside it: the questions the project's
lead asked the owner that still wait (pending, or set aside: app/binding.py OPEN_FOR_THE_OWNER) are cancelled with the end's
reason (cards/question_cards.py CANCEL_REASONS), their cards redrawn, the lead's turns waiting on them continued; and what the
lead's own turn wrote into its checkpoint with project_ask before it ended the project (``spare``) is dropped, so no card comes
after the end. A lead does not wait for its answers (it is woken again and goes on, app/project/project_loop.py asks_owner) and the
owner often decides elsewhere (his private chat, the page, a document): nothing else closes such a card, and the 等你 of every
reader (app/panels/owner_ledger.py) kept it for days after the project was over (T1043).

``sweep``: the same for an ended project that still has some (asked under a release before this one, or a Bridge stopped
between the two steps), from the 等用户的账's 对账 (app/panels/owner_ledger.py Reconcile, its first look 90 s after a start). Nothing is
read or changed with COVEY_PROJECTS off. Only the Bridge calls these: they redraw cards of other tasks (AGENTS rule 8)."""
from __future__ import annotations

import dataclasses
import time
from pathlib import Path
from types import SimpleNamespace

from covey.core import projects
from covey.core.checkpoint import read_checkpoint, release_user_wait
from covey.core.jobs import checkpoint_file
from covey.core.locks import resource_lock
from covey.core.store import directory_store
from covey.core.topics import load_topic

ASK_ORIGIN = "project_ask"  # app/project/project_tools.py ASK_ORIGIN: a checkpoint's and a question record's, the lead asked it.
DONE, CANCELLED, MERGED = "project_done", "project_cancelled", "project_merged"  # The questions' cancel_reason.
MESSAGES = {DONE: "专项已做完，没答的问题已自动收起", CANCELLED: "专项已结束，没答的问题已自动收起",
            MERGED: "专项已并进别的专项，没答的问题已自动收起"}  # The waiting turns' status_message.
ENDS = frozenset({projects.DONE, projects.CANCELLED})
UNDO_DAYS = 7  # How long after 不要专项 its 撤销 works (``begin_undo``): the card's button stays, a click after it says 已过期.


def end(state_dir, project_id, to, reason="", *, also=None, topics=None, app=None, ctx=None, spare="", log=None,
        away=True) -> tuple:
    """Project ``project_id`` moved to ``to`` (done or cancelled) with ``reason`` (its ``state_reason``), ``also(record)``
    editing the same write (no I/O in it: the record's lock is held), then ``put_away``: (the record, the questions put
    away). ValueError (nothing written, nothing put away) when the record's state machine does not allow it, KeyError when
    there is no record. ``away`` False: the record moved alone, ``put_away`` left to the caller (whose redraws of cards
    come after a click is acknowledged: 不要专项, app/project/project_clicks.py turn_back), the questions put away []."""
    if to not in ENDS:
        raise ValueError(f"a project ends done or cancelled, not {to}")

    def change(record):
        record["state"], record["state_reason"] = to, str(reason or "")[:200]
        if also is not None:
            also(record)
    record = projects.update(state_dir, project_id, change)
    if not away:
        return record, []
    return record, put_away(state_dir, record, topics=topics, app=app, ctx=ctx, spare=spare, log=log)


def begin_undo(record, prior, now=None) -> None:
    """Edit ``record`` in place (``end``'s ``also``, so in the write that cancels it as turned back): what 撤销 needs to bring it back,
    ``undo``: ``at`` and ``until`` (the click and UNDO_DAYS after it), ``was`` (the state and reason before, ``prior``: a
    (state, reason) pair), and the lists the later steps of 不要专项 fill (``topics`` the project fields it took out of
    topic.json, ``messages`` the cards' routes it moved, ``back`` the topic they went to: app/project/project_clicks.py
    ``downgrade``). A project turned back before is forgotten by the new one."""
    at = time.time() if now is None else now
    record["undo"] = {"at": round(at, 3), "until": round(at + UNDO_DAYS * 86400, 3),
                      "was": {"state": str(prior[0] or ""), "state_reason": str(prior[1] or "")},
                      "topics": [], "messages": [], "back": ""}


def undo_open(record, now=None) -> bool:
    """Whether ``record`` is a project turned back that 撤销 can still bring back: not used yet and before ``until``."""
    undo = record.get("undo") if isinstance(record.get("undo"), dict) else {}
    stamp = time.time() if now is None else now
    return (record.get("state") == projects.CANCELLED and record.get("state_reason") == projects.DOWNGRADED
            and bool(undo) and not undo.get("used_at") and stamp <= float(undo.get("until") or 0))


def cause(record) -> str:
    """The cancel_reason of the questions of the ended project ``record``; '' for one that has not ended."""
    if record.get("state") == projects.DONE:
        return DONE
    if record.get("state") == projects.CANCELLED:
        return MERGED if record.get("state_reason") == projects.MERGED else CANCELLED
    return ""


def ended_lead(state_dir, topic_id) -> str:
    """``cause`` of the project whose lead topic ``topic_id`` is, when that project has ended; '' for any other topic, a
    project still on, or a record that cannot be read. A lead's turn that ends after its project did asks the owner
    nothing (app/turns/runs.py): its project_ask was written before the end, which ``put_away`` could not see yet (the
    merge of 整理专项, a downgrade between its end and its stop of the lead's turns)."""
    found = projects.topic_project(state_dir, topic_id)
    if found is None or found.role != projects.LEAD:
        return ""
    record = projects.read_record(state_dir, found.id)
    return cause(record) if record.get("lead_topic_id") == topic_id else ""


def put_away(state_dir, record, *, topics=None, app=None, ctx=None, spare="", log=None) -> list:
    """The ended project ``record``'s lead questions still waiting for the owner cancelled, their cards redrawn by ``app``
    (the lead's Harness's, with ``ctx`` its context; found from ``topics`` when not given; none: the records alone), the
    lead's turns waiting on them continued, and ``spare``'s (a lead turn's key) project_ask dropped from its checkpoint;
    the question records cancelled. Safe to repeat; a project still on is left as it is. Never raises: an end that
    happened stays one."""
    from covey.app import binding

    reason = cause(record)
    state = Path(state_dir)
    if not reason:
        return []
    say = log or (lambda line: None)
    if spare:
        try:
            drop_ask(state, spare)
        except (OSError, ValueError) as exc:
            say(f"project end ask not dropped job={spare[-12:]}: {type(exc).__name__}")
    lead, chat = str(record.get("lead_topic_id") or ""), str(record.get("chat_id") or "")
    if not (lead and chat):
        return []
    try:
        if app is None or ctx is None:
            app, ctx = lead_app(state, lead, topics)
        teller = topics if getattr(topics, "runtime", None) is not None else SimpleNamespace(
            runtime=SimpleNamespace(log=say))
        retired = binding.retire_open_questions(teller, app, ctx, chat, reason=reason, message=MESSAGES[reason])
    except Exception as exc:  # noqa: BLE001 - the 对账 tries again
        say(f"project end questions not put away project={str(record.get('id'))[:8]}: {type(exc).__name__}")
        return []
    if retired:
        say(f"project end put away questions={len(retired)} project={str(record.get('id'))[:8]} reason={reason}")
    return retired


def drop_ask(state, key) -> bool:
    """What the lead's turn ``key`` asked with project_ask taken out of its checkpoint (its card is made at the turn's end,
    app/turns/runs.py, after the project ended); whether there was one."""
    path = checkpoint_file(Path(state), key)
    if not path.exists():
        return False
    with resource_lock("checkpoint", path):
        if read_checkpoint(path).get("origin") != ASK_ORIGIN:
            return False
        release_user_wait(path, drop_questions=True)
    return True


def lead_app(state, lead, topics):
    """(app, context) that redraws the lead topic ``lead``'s question cards: its Harness's app, the context of that app with
    the lead's topic id (as the startup's repaint, app/questions/questions.py recover_question_delivery); (None, a context of the
    state directory and the topic alone) when its topic.json or app is not there: the records are put away all the same."""
    apps = getattr(topics, "apps", None) or {}
    try:
        harness = str(load_topic(state, lead).get("harness_id") or "")
    except (OSError, ValueError):
        harness = ""
    app = apps.get(harness)
    base = getattr(getattr(app, "harness", None), "context", None)
    if app is not None and dataclasses.is_dataclass(base):
        return app, dataclasses.replace(base, topic_id=lead)
    return None, SimpleNamespace(state_dir=state, topic_id=lead)


def lead_asks(state_dir, record) -> list:
    """The question records the lead of ``record`` asked with project_ask that still wait for the owner (pending: the ones
    every 等你 lists, core/board_read.py asks), oldest first: what its state pack lists (app/project/project_lead.py asks_block)
    and project_ask_close closes (app/project/project_tools.py)."""
    lead_topic, chat = str(record.get("lead_topic_id") or ""), str(record.get("chat_id") or "")
    if not (lead_topic and chat):
        return []
    rows = directory_store(Path(state_dir) / "questions").query(topic_id=lead_topic, chat_id=chat, status="pending")
    return sorted((row for _, row in rows if row.get("origin") == ASK_ORIGIN),
                  key=lambda row: (int(row.get("job_id") or 0), row.get("created_at") or 0))


def sweep(state_dir, topics=None, log=None) -> list:
    """``put_away`` for every ended project whose lead still has a question waiting for the owner; the questions put away.
    Index queries only until one is found (the open questions, then the topics they are on); never raises."""
    from covey.app.binding import OPEN_FOR_THE_OWNER

    if not projects.enabled():
        return []
    state = Path(state_dir)
    store = directory_store(state / "questions")
    seen, retired = set(), []
    for status in sorted(OPEN_FOR_THE_OWNER):
        for _, row in store.query(status=status):
            topic = str(row.get("topic_id") or "")
            if not topic or topic in seen:
                continue
            seen.add(topic)
            try:
                found = projects.topic_project(state, topic)
                if found is None or found.role != projects.LEAD:
                    continue
                record = projects.read_record(state, found.id)
                if record.get("lead_topic_id") == topic and cause(record):
                    retired.extend(put_away(state, record, topics=topics, log=log))
            except Exception as exc:  # noqa: BLE001 - one project never stops the others
                (log or (lambda line: None))(f"project end sweep failed topic={topic[:12]}: {type(exc).__name__}")
    return retired
