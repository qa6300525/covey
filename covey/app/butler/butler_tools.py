"""The butler's tools as the Bridge runs them (docs/butler.md 工具通道), unless COVEY_BUTLER=0:
without it ButlerTools starts no thread and nothing here runs.

The loop (``ButlerTools.run``) first answers UNCERTAIN to every request a previous process claimed and never answered
(core/butler_requests.py orphans: never run twice, AGENTS.md rules 1 and 6), then every TICK seconds takes the pending
requests, oldest first, and runs each one it claims on a thread of its own (``serve``): one turn's calls one after
another, the calls of different turns side by side, at most WORKERS at once. A request it cannot start yet (its turn
has a call running, or WORKERS are) stays unclaimed, so one the server gives up on was never run (T1037: one lead's
project_checklist ran 836 s and every other turn's call waited behind it, the butler's project_send twice "没有接"). It
serves only the butler job that is running now (its record
exists, its topic is in the butler's family in the owner's private chat (core/butler_tracks.py: slot 0, and
with COVEY_BUTLER_TRACKS=1 the tracks), its status is in RUNNING), only a tool it has a handler for. A handler that raises is answered as failed and logged; the loop goes on. One log line a call:
``main tool name=… ok=… ms=… job=…``. The loop holds no lock: a handler takes the locks it needs and sends to
Feishu outside them (rules 1 and 2).

The handlers here, in TOOLS: the read-only ones (topics_list, topic_read, repos_list: records read without
their locks; topics_search, which looks into every turn, is app/butler/butler_search.py), topic_priority (<state>/board-priority.json; with ``remove``, the topic off the pinned board:
app/panels/pins.py dismiss: the topic's tasks go on), topic_stop (the owner's ordinary topic stopped as a project's lead stops a member:
app/project/project_tools.py stop_topic) and question_answer, which answers a topic's pending
choice question through the same path as 提交回答 on its card (app/questions/questions.py submit_answer), and the owner's
principles: principle_save, principle_delete, principles_list (core/principles.py, <state>/principles.json), which an
older session's or server's request still names (the memory tools that took their place are app/butler/butler_memory.py's). A project's lead's
tools (project_*) are app/project/project_tools.py's, run by the same loop for the lead's job (it is of the family, ``is_butler_topic``).
"""
from __future__ import annotations

import re
import threading
import time
from itertools import islice
from pathlib import Path

from covey.app.access import group_label, readable_group_chat, speaker_label
from covey.app.panels import pins
from covey.app.channels.plain_presenter import external_source_heading, is_external_channel
from covey.app.butler import butler_topics, config_basis
from covey.app.project import project_tools
from covey.core import board_read
from covey.core.board_read import PRIORITY, TOOLS_AGE, job_number, topic_jobs, topic_questions
from covey.app.butler import butler_handoff
from covey.app.answers import TOOL, AnswerBy, AnswerIncomplete, answer_fields
from covey.core.turn_source import PARTY_BUTLER
from covey.app.butler.butler_env import reply
from covey.app.panels.overview import UNSET_PHASES
from covey.core import ask_kinds, butler_requests, butler, butler_settings, butler_tracks, devices, principles, projects, triage, turn_words
from covey.core import job_archive, occupancy, topics
from covey.core.butler import butler_topic_id
from covey.core import limits
from covey.core import butler_opened
from covey.core.butler_opened import done, record_path
from covey.core.checkpoint import (checkpoint_delivery, checkpoint_steps, current_step, step_words, turn_summary)
from covey.core.checkpoint import current as current_checkpoint
from covey.core.jobs import job_file, newest_turn, read_job_record, records_dir, topic_job_records, topic_turns, upsert_job_record
from covey.core.locks import resource_lock
from covey.core.metrics import step_age
from covey.core.loops import every
from covey.core.state import epoch_seconds, read_object, write_json
from covey.core.statuses import RUNNING
from covey.core.store import directory_store, one_scan
from covey.core.topics import retired_topic, topic_file, topic_title
from covey.core.text import cut, stamp
from covey.core.workspaces import config_path

TICK = 0.3
WORKERS = 4  # Calls of different turns running at once; a turn's own calls run one after another.
DRAIN_SECONDS = 5  # At a stop, how long the calls running may take to finish (the rest are orphans the next start answers).
REFUSED = "只接受正在跑的管家任务的调用：这次调用没有执行。"
RECENT = TOOLS_AGE  # recent: what moved in the last three days (not the unseen results: ``result``).
# A topic's group: the first of these it is in; result is 有结果没看, the board's (core/board_read.py unseen).
GROUPS = ("waiting", "result", "running", "recent")
ALIASES = {"unread": "result"}  # The group's name in an older release's tool schema (a session may hold it).
GROUP_NAMES = turn_words.GROUP_NAMES
LIMIT, MAX_LIMIT = limits.TOPICS_LIST_DEFAULT, limits.TOPICS_LIST_MAX
TURNS, MAX_TURNS = limits.TOPIC_READ_DEFAULT, limits.TOPIC_READ_MAX
ASK_CHARS = 120  # Of 在问什么 / 最后一句 in a list row.
TEXT_CHARS = 300  # Of the owner's message in topic_read.
RESULT_CHARS = 500  # Of a result's opening in topic_read.
JOB_RESULT_CHARS, JOB_TEXT_CHARS = 3000, 1000  # Of the result and the owner's words when topic_read is given a job.
ARTIFACTS = 5  # Checkpoint artifacts listed per turn in topic_read.
RECENT_TOPICS = 3  # Per workspace in workspaces_list.
PROXY_NOTE = "（管家按用户的话代答）"  # On every answer question_answer submits: its 补充说明.


def uncertain(state_dir, request) -> dict:
    """The answer to ``request`` a stop cut short: UNCERTAIN, and when it is a topic_start or topic_fork (a lead's
    project_topic_start too) that had made its topic already, which one. Told only "uncertain", a lead opened the same work
    again in a new topic and left the first numbered with no task; the call is not run again either way (rule 6)."""
    record = butler_opened.by_token(state_dir, butler_opened.request_token(request))
    if butler_opened.kind_of(record) == butler_opened.SEND or not butler_opened.topic_of(record):
        return butler_requests.UNCERTAIN
    made = butler_opened.topic_of(record)
    label = topics.topic_label(Path(state_dir), made) or f"id {made[:12]}"
    text = (f"{butler_requests.UNCERTAIN['text']}这次已经建好了话题 {label}，第一轮可能没发出去：先用 topic_read 看它，"
            f"要接着做就用 topic_send 发给它，不要再开一个新话题。")
    return {**butler_requests.UNCERTAIN, "text": text,
            "data": {**butler_requests.UNCERTAIN["data"], "topic_id": made, "label": label}}


class ButlerTools:
    """``env``: app/butler/butler_env.py ButlerEnv. ``handlers``: tool name -> handler(env, request) -> answer."""

    def __init__(self, env, handlers):
        self.env, self.handlers = env, dict(handlers)
        self.lock = threading.Lock()
        self.running = {}  # job key -> the thread serving that turn's call now.
        self.start = lambda work: work()  # How a claimed call runs: at once (a caller of ``tick``), a thread of its own (``run``).

    def threads(self):
        """Its worker, unless the deployment rules the butler out (app/unified.py worker_targets): only a butler turn
        asks it anything."""
        return (("main-tools", self.run),) if butler.available() else ()

    def run(self, ctx):
        self.recover()
        self.start = self.threaded
        try:
            every(self.env.runtime, TICK, self.tick, isolate="main tools")
        finally:
            self.drain()

    def threaded(self, work):
        thread = threading.Thread(target=work, name="main-tool", daemon=True)
        thread.start()
        return thread

    def drain(self, seconds=DRAIN_SECONDS):
        """At a stop: the calls running get ``seconds`` to finish; one still running then is an orphan the next start
        answers UNCERTAIN (``recover``)."""
        deadline = time.monotonic() + seconds
        with self.lock:
            threads = [thread for thread in self.running.values() if isinstance(thread, threading.Thread)]
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))

    def recover(self):
        """Requests a previous process claimed and never answered: answered UNCERTAIN, not run again (``uncertain``)."""
        for request in butler_requests.orphans(self.env.state_dir):
            answer = uncertain(self.env.state_dir, request)
            butler_requests.answer(self.env.state_dir, request.id, answer)
            made = answer["data"].get("topic_id", "")
            self.env.runtime.log(f"main tool name={request.tool} ok=uncertain job={request.job_key[-12:]}"
                                 + (f" made={made[:12]}" if made else ""))

    def tick(self):
        from covey.core.butler_tool_specs import PEER_NAMES
        for request in butler_requests.pending(self.env.state_dir):
            # Remote read-only peer queries run on their own daemon thread so a slow HTTP request never blocks
            # local tools on the main-tools loop.
            if request.tool in PEER_NAMES and request.tool in self.handlers:
                if butler_requests.claim(self.env.state_dir, request.id):
                    threading.Thread(target=self._serve_detached, args=(request,),
                                     name=f"main-tools-{request.tool}", daemon=True).start()
                continue
            with self.lock:
                if request.job_key in self.running or len(self.running) >= WORKERS:
                    continue  # Left unclaimed: it starts once its turn's call before it (or a worker) is done.
                if not butler_requests.claim(self.env.state_dir, request.id):
                    continue
                self.running[request.job_key] = None
            started = self.start(lambda request=request: self.serve(request))
            with self.lock:
                if request.job_key in self.running and started is not None:
                    self.running[request.job_key] = started

    def _serve_detached(self, request):
        try:
            butler_requests.answer(self.env.state_dir, request.id, self.execute(request))
        except Exception as exc:  # noqa: BLE001
            self.env.runtime.log(f"main tool {request.tool} detached failed: {type(exc).__name__}")

    def serve(self, request):
        """Run the claimed ``request`` and answer it; its turn's lane is free again either way."""
        try:
            butler_requests.answer(self.env.state_dir, request.id, self.execute(request))
        except Exception as exc:  # noqa: BLE001 - the answer could not be written: the server says it is uncertain.
            self.env.runtime.log(f"main tool name={request.tool} answer not written: {type(exc).__name__}")
        finally:
            with self.lock:
                self.running.pop(request.job_key, None)

    def execute(self, request) -> dict:
        started = time.monotonic()
        try:
            with one_scan():
                with self.env.serving(self.request_chat(request)):
                    answer = self.refusal(request) or self.handlers[request.tool](self.env, request)
            if not isinstance(answer, dict) or not isinstance(answer.get("text"), str):
                raise TypeError("a handler answers {ok, text, data}")
        except Exception as exc:  # noqa: BLE001 - the butler hears of it; the loop goes on.
            self.env.runtime.log(f"main tool name={request.tool} failed: {type(exc).__name__}: {exc}"[:500])
            answer = reply(False, f"{request.tool} 没有完成：{exc}" if isinstance(exc, ValueError)
                           else f"{request.tool} 执行出错（{type(exc).__name__}），可能没有完成：先核对再决定要不要重试。")
        self.env.runtime.log(f"main tool name={request.tool} ok={bool(answer.get('ok'))} "
                             f"ms={int((time.monotonic() - started) * 1000)} job={request.job_key[-12:]}")
        return answer

    def request_chat(self, request) -> str:
        """The chat of the butler whose job made ``request`` (Access.agent_chat); '' when it is none, and with an
        access that has no agent_chat: the owner's private chat then (ButlerEnv.chat)."""
        agent_chat = getattr(self.env.runtime.access, "agent_chat", None)
        record = read_job_record(job_file(self.env.state_dir, request.job_key)) if request.job_key and agent_chat else None
        chat = str((record or {}).get("chat_id") or "")
        return chat if chat and agent_chat(chat) else ""

    def refusal(self, request):
        """None for a call the Bridge runs, else its answer."""
        chat = self.env.chat()
        record = read_job_record(job_file(self.env.state_dir, request.job_key)) if request.job_key else None
        if (not chat or not record or not butler.is_butler_topic(record.get("topic_id"), chat)
                or record.get("status") not in RUNNING):
            return reply(False, REFUSED)
        if request.tool not in self.handlers:
            return reply(False, f"Bridge 没有工具 {request.tool}：这次调用没有执行。")
        if request.tool in config_basis.CHECKED and config_basis.named(request.args):
            # The model names a Harness, model or budget on the owner's words only (T786); the Bridge's own callers
            # (the web page) pass the settings' and never come here.
            from covey.app.butler.butler_topics import lead_of

            lead = lead_of(self.env, request)
            refused = config_basis.check(self.env.state_dir, request.job_key, request.args.get("basis"),
                                         project_id=lead[0] if lead else "")[1]
            if refused:
                return reply(False, refused)
        return None


# Reading the records (no record lock, no Feishu call).

_numbers = {}  # (state dir, topic_id) -> its T number: once given, it never changes.


def topic_data(env, topic_id):
    return read_object(topic_file(env.state_dir, topic_id))


def number(env, topic_id, data=None):
    key = (str(env.state_dir), topic_id)
    if key not in _numbers:
        value = (topic_data(env, topic_id) if data is None else data).get("topic_number")
        if type(value) is not int:
            return 0
        _numbers[key] = value
    return _numbers[key]


def label(env, topic_id, data=None):
    found = number(env, topic_id, data)
    return f"T{found}" if found else topic_id[:8]


def title(env, topic_id):
    """The topic's title as its cards and the board name it (core/topics.py topic_title)."""
    return topic_title(Path(env.state_dir), topic_id) or "（没有标题）"


def _lead_resolve(env, chat, ref):
    """(lead_topic_id, its records) when ``ref`` names a project's id, name, or lead topic id in ``chat``; None otherwise."""
    if butler_tracks.track_of(ref, chat) is not None:
        return None
    if re.fullmatch("[0-9a-f]{16,128}", ref) and topic_data(env, ref).get("chat_id") == chat:
        found = projects.topic_project(env.state_dir, ref)
        if found is not None and found.role == projects.LEAD:
            return ref, sorted(topic_job_records(env.state_dir, ref), key=job_number)
    all_projects = projects.records(env.state_dir, chat)
    matches = [rec for rec in all_projects
               if rec.get("id") == ref or (len(ref) >= 4 and str(rec.get("id") or "").startswith(ref))]
    if not matches and ref:
        matches = [rec for rec in all_projects if rec.get("name") == ref]
    if len(matches) == 1:
        lead_id = str(matches[0].get("lead_topic_id") or "")
        if lead_id:
            return lead_id, sorted(topic_job_records(env.state_dir, lead_id), key=job_number)
    return None


def topic_starter(records) -> str:
    """The sender_id of the earliest turn in ``records`` that recorded one, or ''."""
    return next((str(rec.get("sender_id") or "").strip() for rec in records if rec.get("sender_id")), "")


def _lookup_cross_chat_meta(env, ref, wanted_number: int | None = None):
    if wanted_number is not None:
        meta = topics.find_topic_by_number(env.state_dir, wanted_number)
        tid = str(meta.get("topic_id") or "") if isinstance(meta, dict) else ""
    elif re.fullmatch("[0-9a-f]{16,128}", ref):
        meta = topic_data(env, ref)
        tid = ref if meta else ""
    else:
        return "", {}
    if not tid or not isinstance(meta, dict):
        return "", {}
    return tid, meta


def _cross_chat_resolve(env, chat, ref, *, wanted_number: int | None = None,
                        allow_external: bool = False, allow_group: bool = False):
    """(topic_id, its records) for an external-channel or registered open-group topic during read-only lookup."""
    tid, meta = _lookup_cross_chat_meta(env, ref, wanted_number=wanted_number)
    if not tid:
        return None
    tchat = str(meta.get("chat_id") or "")
    if not tchat or tchat == chat or butler.is_butler_topic(tid, tchat) or meta.get("proxy"):
        return None
    if is_external_channel(meta):
        if not allow_external:
            return None
    elif not (allow_group and readable_group_chat(env.state_dir, tchat, access=env.runtime.access)):
        return None
    return tid, sorted(topic_job_records(env.state_dir, tid), key=job_number)


def _group_readonly_refusal(env, chat, ref, *, wanted_number: int | None = None) -> str:
    """Refusal reason when a write tool targets a readable open-group topic, or '' otherwise."""
    tid, meta = _lookup_cross_chat_meta(env, ref, wanted_number=wanted_number)
    if not tid or is_external_channel(meta) or meta.get("proxy"):
        return ""
    tchat = str(meta.get("chat_id") or "")
    if not tchat or tchat == chat or butler.is_butler_topic(tid, tchat):
        return ""
    if not readable_group_chat(env.state_dir, tchat, access=env.runtime.access):
        return ""
    name = f"T{wanted_number}" if wanted_number is not None else label(env, tid, meta)
    return f"{name} 是{group_label(env.state_dir, tchat)}的话题，只能通过 topic_read 只读查看，不能在私聊里修改或操作"


def archived_topic(env, chat, topic_id):
    """(topic_id, its records oldest first) of ``chat``'s own topic ``topic_id`` the board's reading of jobs/ may lack: quiet a
    month, every record of it went to jobs/archive/ (core/job_archive.py) while its topic.json stayed. Those are read where they
    are, the newest TURNS_KEPT of jobs/ and the archive together; None when it is no topic of ``chat`` or one of the butler's."""
    if not topic_id or topic_data(env, topic_id).get("chat_id") != chat or butler.is_butler_topic(topic_id, chat):
        return None
    return topic_id, list(islice(topic_turns(env.state_dir, topic_id), job_archive.TURNS_KEPT))[::-1]


def with_archived(env, topic_id, hot):
    """``hot`` (what jobs/ has of the topic, oldest first), or, when that is fewer than TURNS_KEPT and the archive has more of it,
    its newest TURNS_KEPT of both, oldest first: a topic back after a month has its earlier turns in jobs/archive/ only
    (core/job_archive.py), and nothing moves them back for its new turn."""
    if len(hot) >= job_archive.TURNS_KEPT or not job_archive.topic_entries(env.state_dir, topic_id):
        return hot
    return list(islice(topic_turns(env.state_dir, topic_id), job_archive.TURNS_KEPT))[::-1]


def resolve(env, chat, ref, records=None, *, allow_lead=False, allow_external=False, allow_group=False):
    """(topic_id, its records) of the owner's topic ``ref`` names (T12, 412, a topic id, a project id / lead topic
    id when ``allow_lead`` is True, an external-channel topic when ``allow_external`` is True, or a registered
    open-group topic when ``allow_group`` is True for read-only inspection); ValueError otherwise."""
    ref = str(ref or "").strip()
    records = topic_jobs(env.state_dir, chat) if records is None else records
    match = re.fullmatch(r"[Tt]?(\d+)", ref)
    if match:
        wanted = int(match.group(1))
        for topic_id in records:
            if number(env, topic_id) == wanted:
                return topic_id, with_archived(env, topic_id, records[topic_id])
        found = archived_topic(env, chat, butler_topics.numbered_topic(env.state_dir, chat, wanted))
        if found is not None:
            return found
        if allow_external or allow_group:
            found = _cross_chat_resolve(env, chat, ref, wanted_number=wanted,
                                        allow_external=allow_external, allow_group=allow_group)
            if found is not None:
                return found
        elif refusal := _group_readonly_refusal(env, chat, ref, wanted_number=wanted):
            raise ValueError(refusal)
        raise ValueError(f"用户的私聊里没有话题 T{wanted}")
    if ref in records:
        return ref, with_archived(env, ref, records[ref])
    if allow_lead:
        lead = _lead_resolve(env, chat, ref)
        if lead is not None:
            return lead
    if allow_external or allow_group:
        found = _cross_chat_resolve(env, chat, ref, allow_external=allow_external, allow_group=allow_group)
        if found is not None:
            return found
    elif refusal := _group_readonly_refusal(env, chat, ref):
        raise ValueError(refusal)
    found = archived_topic(env, chat, ref) if re.fullmatch("[0-9a-f]{16,128}", ref) else None
    if found is not None:
        return found
    raise ValueError(f"找不到话题“{ref[:40]}”：写 T 号（如 T412）或 topic_id")


def when(record):
    return epoch_seconds(record.get("updated_at")) or epoch_seconds(record.get("created_at")) or 0.0


def asked_at(question):
    value = question.get("created_at")
    return float(value) if type(value) in (int, float) else epoch_seconds(value) or 0.0


def harness_title(env, name):
    harness = (getattr(env.topics, "harnesses", None) or {}).get(name)
    return getattr(getattr(harness, "spec", None), "title", "") or name or ""


def topic_row(env, topic_id, records, questions, unseen, now):
    """One topic's line in topics_list and what it is filtered and sorted by; ``unseen``: 有结果没看's topics."""
    data, latest = topic_data(env, topic_id), newest_turn(records) or {}
    moved = max([when(record) for record in records] + [asked_at(q) for q in questions] + [0.0])
    groups = {"waiting": bool(questions),
              "result": topic_id in unseen,
              "running": any(record.get("status") in RUNNING for record in records),
              "recent": now - moved <= RECENT}
    group = next((name for name in GROUPS if groups[name]), "")
    if questions:
        prefix = "分流中：" if triage.held(questions[-1]) else "问："
        said = prefix + turn_words.ask_words(questions[-1], 40)
    elif groups["running"]:
        phase = str(latest.get("phase") or "")
        doing = phase if phase not in UNSET_PHASES else ""
        said = "在做：" + (doing or str(latest.get("user_text") or "").split("\n", 1)[0])
    else:
        said = "最后：" + (turn_summary(latest, None, ASK_CHARS)  # The record's phase and delivery: no checkpoint opened per topic.
                          or str(latest.get("status_message") or latest.get("status") or ""))
    row = {"label": label(env, topic_id, data), "title": title(env, topic_id), "group": group,
           "workspace": str(latest.get("workspace_name") or data.get("workspace_name") or ""),
           "harness": harness_title(env, str(data.get("harness_id") or latest.get("harness_id") or "")),
           "said": cut(said, ASK_CHARS), "moved": moved, "topic_id": topic_id}
    # In one of waiting, result and running; also under result whenever its result is unseen (a topic waiting on a
    # question older than the board's QUESTION_AGE may be), so that group is 有结果没看 whole; recent is every topic
    # that moved.
    return row, {group, *(name for name in ("result", "recent") if groups[name])}


def topics_list(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊，没有话题可列。")
    args = request.args
    wanted = ALIASES.get(args.get("group"), args.get("group"))
    wanted = wanted if wanted in (*GROUPS, "all") else "recent"
    limit = args.get("limit") if type(args.get("limit")) is int else LIMIT
    limit = max(1, min(MAX_LIMIT, limit))
    query = str(args.get("query") or "").strip().lower()
    now, questions = time.time(), topic_questions(env.state_dir, chat, include_held=True)
    records = topic_jobs(env.state_dir, chat)
    state = Path(env.state_dir)
    read = board_read.read(state, chat, now, keep=pins.kept(state, chat) if pins.laid() else ())
    unseen = pins.board_results(state, chat, now, read)[0]
    rows = []
    for topic_id in (set(records) | set(questions)):
        if butler.is_butler_topic(topic_id, chat):
            continue
        row, groups = topic_row(env, topic_id, records.get(topic_id, []), questions.get(topic_id, []), unseen, now)
        if wanted != "all" and wanted not in groups:
            continue
        if query and query not in " ".join((row["label"], row["title"], row["workspace"])).lower():
            continue
        rows.append(row)
    # A project's 有结果没看 is one row (core/board_read.py unseen: keyed by its lead's topic id, the record its thread's), as the
    # 看板 and the web page list it; its thread is in the rows above as a topic of its own, not under result.
    for lead, record in (unseen.items() if wanted in ("result", "all") else ()):
        member = str(record.get("topic_id") or "")
        if member == lead or member not in records:
            continue
        row, _ = topic_row(env, member, records[member], [], {member}, now)
        name = projects.lead_record(state, lead, chat, readonly=True).get("name") or title(env, lead)
        row = {**row, "label": "专项", "title": f"{name}：{row['label']} {row['title']}", "group": "result",
               "topic_id": lead}
        if query and query not in " ".join((row["label"], row["title"], row["workspace"])).lower():
            continue
        rows.append(row)
    order = {name: index for index, name in enumerate((*GROUPS, ""))}
    rows.sort(key=lambda row: (order[row["group"]], -row["moved"]))
    unread = 0
    if wanted == "all":
        archived, unread = archived_rows(env, chat, set(records) | set(questions), query, limit - len(rows), unseen, now)
        rows += archived
    total = len(rows) + unread
    shown = rows[:limit]
    if not shown:
        return reply(True, f"没有{GROUP_NAMES.get(wanted, '')}的话题" + (f"（过滤：{query}）" if query else "") + "。",
                     total=0)
    lines = [f"{row['label']} · {row['title'][:40]} · {GROUP_NAMES[row['group']]} · {row['workspace'] or '—'} · "
             f"{row['harness'] or '—'} · {row['said']} · 更新 {stamp(row['moved'])} · {row['topic_id']}" for row in shown]
    more = f"\n（共 {total} 个，只列了前 {len(shown)} 个）" if total > len(shown) else ""
    return reply(True, "\n".join(lines) + more, total=total, shown=len(shown))


def archived_rows(env, chat, listed, query, room, unseen, now) -> tuple[list, int]:
    """(rows, how many more) of topics_list's group all for ``chat``'s topics quiet a month whose records all went to
    jobs/archive/ (core/job_archive.py), the newest first, those in ``listed`` left out: the first ``room`` of those that match
    ``query`` as rows, each with its latest turn read where it is, and how many others match (told from topic.json alone)."""
    rows, count = [], 0
    for topic_id, _ in sorted(job_archive.topics_of(env.state_dir, {chat}).items(), key=lambda item: -item[1][1]):
        if topic_id in listed or butler.is_butler_topic(topic_id, chat):
            continue
        data = topic_data(env, topic_id)
        if query and query not in " ".join((label(env, topic_id, data), title(env, topic_id),
                                            str(data.get("workspace_name") or ""))).lower():
            continue
        count += 1
        if len(rows) < room:
            latest = next(topic_turns(env.state_dir, topic_id), None)
            rows.append(topic_row(env, topic_id, [latest] if latest else [], [], unseen, now)[0])
    return rows, count - len(rows)


def question_lines(question):
    """A pending question record as lines: each question, its options, single or multiple choice."""
    if triage.held(question):
        minutes = max(1, triage.DEADLINE // 60)
        lines = [f"等待负责人分流（{stamp(asked_at(question))} 问的，最多 {minutes} 分钟后自动转给你）："]
    else:
        lines = [f"等你（{stamp(asked_at(question))} 问的）："]
    for q in question.get("questions") or []:
        options = [str(o.get("label") or "") for o in q.get("options") or [] if isinstance(o, dict)]
        head = f"- [{q.get('id')}] {q.get('header') + '：' if q.get('header') else ''}{q.get('question') or ''}"
        if options:
            lines.append(head + f"（{'多选' if q.get('multiple') else '单选'}）")
            lines += [f"    · {option}" for option in options]
        else:
            lines.append(head + "（自由回答，没有选项）")
    return lines


def checkpoint_lines(record):
    checkpoint = current_checkpoint(record)  # The 本机实时通道's copy while it runs (app/turns/live.py), else the file.
    lines = []
    for key, name in (("phase", "阶段"), ("completed", "做完的步骤"), ("next_step", "下一步"), ("question", "在问")):
        value = checkpoint.get(key)
        if isinstance(value, list):
            value = "；".join(str(item) for item in value)
        if value:
            lines.append(f"  检查点{name}：{cut(value, TEXT_CHARS)}")
    artifacts = [str(item) for item in checkpoint.get("artifacts") or [] if item] \
        if isinstance(checkpoint.get("artifacts"), list) else []
    if artifacts:
        more = f"（共 {len(artifacts)} 个）" if len(artifacts) > ARTIFACTS else ""
        lines.append(f"  检查点产物{more}：" + "；".join(cut(item, TEXT_CHARS) for item in artifacts[:ARTIFACTS]))
    if checkpoint.get("requires_user"):
        lines.append("  检查点：在等用户")
    lines += step_lines(checkpoint_steps(checkpoint) or checkpoint_steps({"steps": record.get("steps")}),
                        record.get("step_times"), record.get("status") in RUNNING, time.time())
    delivery = checkpoint_delivery(checkpoint) or checkpoint_delivery({"delivery": record.get("delivery")})
    if delivery:
        lines.append("  检查点改动：" + "；".join(f"{name} {cut(delivery.get(key) or empty, TEXT_CHARS)}" for key, name, empty in (
            ("commit", "提交", "未提交"), ("deployed", "部署", "未部署"), ("verified", "自检", "未自检"))))
    return lines


STEP_STATES = {"done": "做完", "doing": "在做", "todo": "待做"}


def step_lines(steps, times, running, now):
    """The checkpoint's ``steps`` for topic_read, each with when the Bridge saw it start and end (``times``, the
    record's step_times, core/longtask.py) and how long it took or, for the step under way of a running turn, has
    run: what "还要多久" is answered from. None without steps."""
    if not steps:
        return []
    times = times if isinstance(times, dict) else {}
    doing = current_step(steps)
    head = step_words(steps) if doing is None else f"第 {doing[0]}/{len(steps)} 步"
    lines = [f"  检查点步骤（{head}）："]
    for number, step in enumerate(steps, 1):
        seen = times.get(step["title"]) if isinstance(times.get(step["title"]), dict) else {}
        started, ended = (seen.get(key) if type(seen.get(key)) in (int, float) else None for key in ("started", "ended"))
        parts = [f"    {number}. [{STEP_STATES[step['state']]}] {step['title']}"]
        if started is not None:
            parts.append(f"{stamp(started)} 开始")
        if ended is not None:
            parts.append(f"{stamp(ended)} 做完")
        if started is not None and ended is not None and ended >= started:
            parts.append(f"用时 {step_age(ended - started)}")
        elif step["state"] == "doing" and started is not None and running:
            parts.append(f"已 {step_age(now - started)}")
        lines.append(" · ".join(parts))
    return lines


def turns_asked(records, args):
    """The records topic_read shows, and how much of each result and of the owner's words: the last ``turns``, or with
    ``job`` (2906, "#2906") the ``turns`` ending at that turn (one by default), with more of both; ValueError for a job
    not in the topic."""
    job = str(args.get("job") if args.get("job") is not None else "").strip().lstrip("#")
    turns = args.get("turns") if type(args.get("turns")) is int else (1 if job else TURNS)
    turns = max(1, min(MAX_TURNS, turns))
    if not job:
        return records[-turns:], RESULT_CHARS, TEXT_CHARS
    if not job.isdigit():
        raise ValueError(f"job 要写轮次的编号（如 2906 或 #2906），不是“{job[:20]}”")
    at = next((i for i, record in enumerate(records) if job_number(record) == int(job)), None)
    if at is None:
        known = f"它的轮次是 #{job_number(records[0])} 到 #{job_number(records[-1])}" if records else "它还没有任务"
        raise ValueError(f"这个话题没有 #{job} 这一轮；{known}")
    return records[max(0, at - turns + 1):at + 1], JOB_RESULT_CHARS, JOB_TEXT_CHARS


BUTLER_REF = "管家"  # topic_read's topic for the butler's own turns, every track of 同时做几件事 (the ledger's #numbers).


def butler_records(env, chat):
    """(slot 0's topic id, the job records of every topic of the butler's family by number): what topic_read reads for
    ``BUTLER_REF``. The ledger of 同时做几件事 names a track's turn by its number (core/track_ledger.py), and no topic
    lists the family's turns."""
    family = butler_tracks.family_ids(chat)
    rows = [row for _, row in directory_store(records_dir(env.state_dir)).query(chat_id=chat, topic_id=frozenset(family))]
    return family[0], sorted(rows, key=job_number)


def topic_read(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊。")
    question_chat = chat
    is_group = False
    group_name, starter_name = "", ""
    access = env.runtime.access
    if str(request.args.get("topic") or "").strip() == BUTLER_REF:
        if butler_topics.lead_of(env, request):
            return reply(False, "负责人读不了管家自己的轮次：要管家那边的事，用 project_ask 问用户。")
        if not request.args.get("job"):
            return reply(False, "读管家自己的轮次要给 job：写“另外几件事这段时间答了什么”里那条后面的编号（如 #8773）。")
        topic_id, records = butler_records(env, chat)
        shown, result_chars, text_chars = turns_asked(records, request.args)
        lines = [f"管家（同时做几件事的各路合在一起，按编号） · {topic_id}"]
    else:
        topic_id, records = resolve(env, chat, request.args.get("topic"),
                                    allow_lead=not butler_topics.lead_of(env, request),
                                    allow_external=True,
                                    allow_group=True)
        shown, result_chars, text_chars = turns_asked(records, request.args)
        data = topic_data(env, topic_id)
        question_chat = str(data.get("chat_id") or chat)
        found_project = projects.topic_project(env.state_dir, topic_id)
        if found_project is not None and found_project.role == projects.LEAD:
            proj = projects.read_record(env.state_dir, found_project.id) or {}
            lines = [f"专项「{proj.get('name') or '专项'}」负责人（{found_project.id}） · "
                     f"{harness_title(env, str(data.get('harness_id') or ''))} · {topic_id}"]
        else:
            if is_external_channel(data):
                source_tag = f" · {external_source_heading(env.state_dir, '', meta=data.get('external_session'))}"
            elif question_chat != chat:
                is_group = True
                group_name = group_label(env.state_dir, question_chat)
                starter_name = speaker_label(env.state_dir, question_chat, topic_starter(records), access=access)
                source_tag = f" · {group_name}" + (f" · 发起人 {starter_name}" if starter_name else "") + " · 只读"
            else:
                source_tag = ""
            lines = [f"{label(env, topic_id, data)} · {title(env, topic_id)}{source_tag} · 工作区 {data.get('workspace_name') or '—'} · "
                     f"{harness_title(env, str(data.get('harness_id') or ''))} · {topic_id}"]
    if not shown:
        lines.append("还没有任务。")
    for record in shown:
        lines.append(f"\n#{record.get('job_id')} {record.get('status') or ''} · 更新 {stamp(when(record))}")
        who = speaker_label(env.state_dir, question_chat, record.get("sender_id"), access=access) if is_group else ""
        raw_text = record.get("user_text")
        if not raw_text:
            raw_text = record.get("prompt_text")
        lines.append(f"  {who or '用户'}：" + cut(raw_text, text_chars))
        result = str(record.get("final_text") or "").strip()
        if result:
            lines.append("  结果开头：" + (result if len(result) <= result_chars else result[:result_chars] + "…"))
        elif record.get("status_message"):
            lines.append("  状态：" + cut(record["status_message"], TEXT_CHARS))
        if record.get("result_file_path"):  # The whole reply (C7: a member turn's, an over-long one sent as a file).
            lines.append(f"  结果全文：{record['result_file_path']}")
        lines += checkpoint_lines(record)
    asked = topic_questions(env.state_dir, question_chat, include_held=True).get(topic_id, [])
    if not asked and question_chat != chat:
        # Pure-web / plain-text external questions have no Feishu question_message_id yet remain pending for the owner.
        rows = directory_store(Path(env.state_dir) / "questions").query(
            topic_id=topic_id, chat_id=question_chat, status="pending",
        )
        asked = [
            row for _, row in sorted(rows, key=lambda item: item[1].get("created_at") or 0)
            if not row.get("display_pending")
        ]
    for question in asked:
        lines += ["", *question_lines(question)]
    extra = {"read_only": True, "group": group_name, "starter": starter_name} if is_group else {}
    return reply(True, "\n".join(lines), topic_id=topic_id, pending_questions=len(asked), **extra)


def workspace_spaces(env):
    """(name -> path, the default's name) of the registered workspaces; the default Harness's workdir without any."""
    config = read_object(config_path(Path(env.state_dir)))
    spaces = config.get("workspaces") if isinstance(config.get("workspaces"), dict) else {}
    default = config.get("default") if config.get("default") in spaces else ""
    if not spaces:
        harness = (getattr(env.topics, "harnesses", None) or {}).get(getattr(env.topics, "default", ""))
        fallback = getattr(getattr(harness, "context", None), "default_workdir", None)
        if fallback:
            spaces, default = {Path(fallback).name: str(fallback)}, Path(fallback).name
    return spaces, default


def device_note(env, value) -> str:
    """What workspaces_list says of a workspace on a device (``gpu1:/home/me/proj``): no topic opens there any more (用户
    D2Y4T, app/butler/butler_topics.py device_refusal), the device is used from the home; '' for any other workspace (and for every
    one with the switch off)."""
    if not devices.is_device_value(value):
        return ""
    alias = str(value).split(":", 1)[0]
    return f"设备 {alias} 上的目录：不能在这里开话题（执行设备入口已下线），话题从主目录开，开好后用 covey device 访问 {alias}"


def workspaces_list(env, request):
    spaces, default = workspace_spaces(env)
    if not spaces:
        return reply(False, "没有可用的工作区。")
    settings = butler_settings.load(env.state_dir)
    chat = env.chat()
    recent = {}
    if chat:
        latest = sorted(((when(records[-1]), topic_id, records[-1])
                         for topic_id, records in topic_jobs(env.state_dir, chat).items()), reverse=True)
        for _, topic_id, record in latest:
            name = str(record.get("workspace_name") or "")
            if name in spaces and len(recent.setdefault(name, [])) < RECENT_TOPICS:
                recent[name].append(f"{label(env, topic_id)} {title(env, topic_id)[:30]}")
    lines = []
    for name, path in spaces.items():
        line = f"{name}{'（默认）' if name == default else ''} · {path}"
        on = device_note(env, path)
        if on:
            line += " · " + on
        if settings.note(name):
            line += f" · 用途：{settings.note(name)}"
        if recent.get(name):
            line += " · 最近：" + "；".join(recent[name])
        lines.append(line)
    return reply(True, "\n".join(lines), default=default, count=len(spaces))


def topic_priority(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊。")
    topic_id, _ = resolve(env, chat, request.args.get("topic"))
    if request.args.get("remove") is True:  # With the board off too: every reader leaves it out (app/panels/pins.py look).
        pins.dismiss(Path(env.state_dir), chat, [topic_id], time.time())
        return reply(True, f"已把 {label(env, topic_id)} 从看板撤下：它的任务照跑，有新问题或新结果时会自己回来；"
                           "回复里告诉用户任务照跑。用户要它不再做，用 topic_stop。",
                     topic_id=topic_id, removed=True)
    path = Path(env.state_dir) / PRIORITY
    with resource_lock("board-priority", str(path)):
        data = read_object(path)
        data[topic_id] = time.time()
        write_json(path, data, ensure_ascii=False)
    return reply(True, f"已把 {label(env, topic_id)} 在看板里本组内提到最前。", topic_id=topic_id)


def topic_rename(env, request):
    """The owner names one of his topics ("T12 改名 …", T1173): core/topics.py set_topic_title, as the page's 改名 does; an empty
    title gives it back its own. Not the butler's own conversation or a project's lead (a project is renamed on its card)."""
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊。")
    topic_id, _ = resolve(env, chat, request.args.get("topic"))
    title = request.args.get("title")
    if not isinstance(title, str):
        return reply(False, "title 要是文字（空字符串是恢复成自动的标题）。")
    state = Path(env.state_dir)
    found = projects.topic_project(state, topic_id)
    if topic_id == butler_topic_id(chat) or (found is not None and found.role == projects.LEAD):
        return reply(False, "管家和负责人的对话不能改名；专项在专项卡上改名。")
    cleaned = " ".join(title.split())
    if len(cleaned) > topics.TITLE_CHARS:
        return reply(False, f"名字太长（最多 {topics.TITLE_CHARS} 个字），请用户给个短一点的。")
    changed = topics.set_topic_title(state, topic_id, cleaned)
    name = label(env, topic_id)
    if not cleaned:
        return reply(True, f"{name} 已恢复成自动的标题。" if changed else f"{name} 本来就是自动的标题。", topic_id=topic_id)
    return reply(True, (f"已把 {name} 改名为「{topics.topic_title(state, topic_id)}」：卡片、看板、网页都用新名字。" if changed
                        else f"{name} 已经叫这个名字。"), topic_id=topic_id)


# topic_stop (W0-7, T892): "T412 不用管了" took the topic off the board alone and its task ran on.

STOP_NOTE = "管家按用户的意思停了这个话题"


def topic_stop(env, request):
    """Stop one of the owner's ordinary topics for him: its queued and running tasks, the question it waits on (``cancelled``,
    the reason ``butler_stop``), its launch cards not started and its automatic retries and 到点回来看 to come (T990)
    (app/project/project_tools.py ``stop_topic``, as a project's lead
    stops a member; ``by`` ``word``: the owner's own word, core/look.py OWNER_STOPS). The topic stays; a word in it goes on.
    A project's topic is its lead's to stop (app/prompts.py PROJECT_RULE): refused with where to take it."""
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊。")
    found = butler_topics.find_topic(env, chat, request.args.get("topic"))
    if isinstance(found, str):
        return reply(False, found)
    app, ctx, _ = found
    topic = ctx.topic_id
    name = label(env, topic)
    path = record_path(env.state_dir, request)
    record = read_object(path)
    if record.get("answer"):
        return record["answer"]  # The same request: the saved answer, nothing stopped twice (and no "nothing to stop").
    member = projects.topic_project(env.state_dir, topic) if projects.is_member_topic(env.state_dir, topic) else None
    if member is not None:
        record = projects.read_record(env.state_dir, member.id) or {}
        where = f"专项「{record.get('name')}」（{member.id}）" if record.get("name") else f"专项 {member.id}"
        return reply(False, f"{name} 是{where}的话题，管家不直接停它：用 project_send 交给那个专项的负责人，写明停 {name}；"
                            "负责人会停掉它的任务、收掉它等用户回答的问题。", project_id=member.id)
    stopped, retired, launches, later = project_tools.stop_topic(env, app, ctx, chat, request, by="word",
                                                                 reason="butler_stop", note=STOP_NOTE)
    data = {"topic_id": topic, "stopped": stopped, "retired": retired, "launches": launches, "later": later}
    if not (stopped or retired or launches or later):
        return done(path, record, reply(True, f"{name} 目前没有在跑的任务、等用户回答的问题、没开工的启动卡或排着的自动重试、到点回来看，"
                                              "没有要停的；话题没动，回复里照实告诉用户。", **data, nothing=True))
    parts = [f"请 {stopped} 个任务停下（在跑的命令可能要过一会儿才停）" if stopped else "",
             f"等用户回答的问题收掉 {retired} 道" if retired else "",
             f"没开工的启动卡收掉 {launches} 张" if launches else "",
             f"排着的自动重试、到点回来看取消 {later} 个" if later else ""]
    return done(path, record, reply(True, f"已停掉 {name}：{'，'.join(p for p in parts if p)}；"
                                          "话题还在，用户在话题里说一句就接着做。回复里告诉用户这一点。", **data))


# question_answer.

NO_OWNER_MESSAGE = ("没有代答 {topic}：这一轮不是用户的消息开的（取不到用户原话），不能替用户回答。等用户自己在话题里回答，"
                    "或用户在私聊里说了答案后再调 question_answer。")
OWNER_WORDS = 120  # Characters of the owner's words the answer's 补充说明 quotes.


def proxy_note(owner) -> str:
    """The 补充说明 of an answer the butler gives on the owner's words (``owner``: butler_handoff.Asked of its turn): PROXY_NOTE
    and what he said, the start of it, so the topic and the owner see the answer's ground."""
    words = " ".join(owner.words.split())
    if not words:
        return PROXY_NOTE
    clock = f"（{owner.clock}）" if owner.clock else ""
    return PROXY_NOTE + f"用户原话{clock}：{words[:OWNER_WORDS]}{'…' if len(words) > OWNER_WORDS else ''}"


def _topic_display(env, topic_id) -> str:
    project = projects.topic_project(env.state_dir, topic_id)
    if project is not None and project.role == projects.LEAD:
        rec = projects.read_record(env.state_dir, project.id) or {}
        name = str(rec.get("name") or "专项")
        return f"专项「{name}」（{project.id}）"
    return label(env, topic_id)


def _question_target(env, topic_id, chat):
    """(app, ctx, topic.json) for answering a question on ``topic_id``: ordinary topics via ``env.topics.target``;
    project lead topics (whose ``card_target`` trait is False) via their bound Harness app and rootless context."""
    found = env.topics.target(env.state_dir, topic_id, chat)
    if found is not None:
        return found
    project = projects.topic_project(env.state_dir, topic_id)
    if project is None or project.role != projects.LEAD:
        return None
    try:
        topic = topics.load_topic(env.state_dir, topic_id)
    except (OSError, ValueError):
        return None
    if topic.get("chat_id") != chat or topic.get("retired"):
        return None
    apps = getattr(env.topics, "apps", None) or {}
    app = apps.get(topic.get("harness_id"))
    if app is None:
        return None
    import dataclasses
    from covey.app.topics import topic_target

    base = getattr(getattr(app, "harness", None), "context", None)
    if getattr(app, "submission", None) is not None and base is not None:
        filled = {**topic, "topic_id": topic.get("topic_id") or topic_id,
                  "workdir": topic.get("workdir") or getattr(base, "default_workdir", ""),
                  "workspace_name": topic.get("workspace_name") or getattr(base, "workspace_name", "") or "default"}
        ctx = topic_target(app, chat, filled)
    elif dataclasses.is_dataclass(base):
        ctx = dataclasses.replace(base, topic_id=topic_id)
    else:
        ctx = None
    return (app, ctx, topic) if ctx is not None else None


def _owner_only_approval(record, topic=None) -> str:
    """Kind label when ``record`` requires the owner himself (PARTY_OWNER) to confirm and issue an approval credential,
    or '' when butler proxy answering is allowed: deploy questions (project_approvals.note refuses PARTY_BUTLER),
    options declaring grants_approval, or device high-risk / --approved questions (device_access.approval refuses
    PARTY_BUTLER)."""
    questions = [q for q in record.get("questions") or () if isinstance(q, dict)]
    topic_data = topic if isinstance(topic, dict) else {}
    devices_used = topic_data.get("devices")
    has_devices = isinstance(devices_used, list) and any(
        (isinstance(item, dict) and bool(item.get("alias"))) or (isinstance(item, str) and bool(item.strip()))
        for item in devices_used
    )
    on_device = has_devices or bool(topic_data.get("device"))
    from covey.app.project import project_approvals

    origin = record.get("origin")
    for q in questions:
        options = q.get("options") or ()
        if (q.get("kind") == "deploy"
                or isinstance(q.get("deploy"), dict)
                or ask_kinds.question_kind(q) == "deploy"):
            return "部署授权卡"
        texts = " ".join(str(q.get(k) or "") for k in ("header", "question", "context"))
        if (on_device and ask_kinds.question_kind(q) in ask_kinds.HIGH_RISK) or (
                "--approved" in texts and "device" in texts.lower()) or "covey device" in texts:
            return "设备高危操作授权卡"
        if ((origin == "project_ask" and project_approvals.approval_question(q))
                or any(isinstance(opt, dict) and isinstance(opt.get("grants_approval"), bool) for opt in options)):
            return "高危操作授权卡"
    return ""


def question_answer(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊。")
    topic_id, _ = resolve(env, chat, request.args.get("topic"),
                          allow_lead=not butler_topics.lead_of(env, request))
    shown_name = _topic_display(env, topic_id)
    if kind := retired_topic(Path(env.state_dir), topic_id):
        what = "已下线的前台话题" if kind == "desk" else "已停用的话题"
        return reply(False, f"{shown_name} 是{what}，没有可回答的问题；这件事你自己在这一轮里做。")
    found = _question_target(env, topic_id, chat)
    if found is None:
        return reply(False, f"{shown_name} 现在不能回答（话题的 Harness 不可用或记录读不了）。")
    app, ctx, topic = found
    asked = app.questions.pending_questions(ctx, chat, include_held=True)
    if not asked:
        return reply(False, f"{shown_name} 没有等用户回答的问题。")
    record = asked[-1]  # The newest: an older one still pending is folded under it once its card shows.
    if card_kind := _owner_only_approval(record, topic):
        return reply(
            False,
            f"没有代答 {shown_name}：这张是{card_kind}，必须由用户本人在问题卡或网页上亲自确认才能签发授权凭证，管家不能代答。请告诉用户直接点开卡片确认。",
            topic_id=topic_id, refused="owner_approval",
        )
    # The owner's message the butler's turn answers (WAVE12 C2): the answer is his on it, or none is given.
    owner = butler_handoff.asked(env.state_dir, request.job_key) if request.job_key else butler_handoff.Asked()
    if not owner.message_id:
        return reply(False, NO_OWNER_MESSAGE.format(topic=shown_name))
    fields = answer_fields(record, request.args.get("answers"), proxy_note(owner))
    if triage.held(record):
        from covey.app.project import project_lead
        from covey.app.questions.question_display import question_card_lock
        from covey.core.store import update_question

        qpath = Path(env.state_dir) / "questions" / (record["token"] + ".json")
        with question_card_lock(qpath):
            updated = update_question(
                qpath,
                lambda row: {**triage.moved(row, triage.ESCALATED, why="用户通过管家直接回答", by="owner",
                                            at=time.time()), "display_pending": False}
                if triage.held(row) else None,
            )
        if updated:
            record = updated
            info = triage.of(updated)
            project_id, receipt = info.get("project"), info.get("receipt")
            try:
                if project_id and isinstance(receipt, str) and receipt:
                    project_lead.settle_receipt(env.state_dir, project_id, receipt, "用户已直接回答")
                elif project_id and receipt:
                    for item in project_lead.inbox_items(env.state_dir, project_id):
                        if item.get("kind") == "question" and item.get("thread") == topic_id and not item.get("taken_by"):
                            project_lead.settle_receipt(env.state_dir, project_id, item["id"], "用户已直接回答")
            except Exception as exc:  # noqa: BLE001 - triage already escalated; keep submitting the answer
                env.runtime.log(
                    f"question_answer triage receipt settle failed token={record.get('token')} "
                    f"project={project_id} receipt={receipt}: {type(exc).__name__}: {exc}"
                )
        else:
            record = read_object(qpath) or record
    try:
        # Who the butler's turn answers (its record's sender) and on which of his messages: the owner's answer given to the
        # butler is noted as his decision, as his click would be (app/questions/questions.py owner_submitted); anyone else's is not.
        sender = (read_job_record(job_file(Path(env.state_dir), str(request.job_key or ""))) or {}).get("sender_id") \
            if request.job_key else ""
        app.questions.submit_answer(ctx, chat, record["token"], fields, f"main-{request.id}",
                                    by=AnswerBy(party=PARTY_BUTLER, channel=TOOL, open_id=str(sender or ""),
                                                message_id=owner.message_id))
    except AnswerIncomplete as exc:
        return reply(False, f"没有提交：{exc}")
    saved = read_object(Path(env.state_dir) / "questions" / (record["token"] + ".json"))
    given = saved.get("answers") if isinstance(saved.get("answers"), dict) else {}
    answered = "；".join(f"{q.get('question')} → {'、'.join((given.get(q.get('id')) or {}).get('answers', []))}"
                        for q in record.get("questions") or [])
    status = saved.get("status")
    if status == "uncertain":
        return reply(False, f"{shown_name} 的回答已保存，但送达状态未确认：先用 topic_read 核对，别再答一次。",
                     topic_id=topic_id, status=status)
    return reply(True, f"已替用户回答 {shown_name}：{answered}", topic_id=topic_id, status=status,
                 older_pending=len(asked) - 1)


# The owner's principles (core/principles.py): the file's own lock, no Feishu call.

def principle_row(item):
    where = "通用" if item["scope"] == principles.OWNER else f"工作区 {item['workspace']}"
    when = (item.get("at") or "")[:10]
    return f"{item['id']} · {where}{' · ' + when if when else ''} · {item['text']}"


def principle_save(env, request):
    args = request.args
    scope = args.get("scope")
    workspace = principles.clean_text(args.get("workspace")) if scope == principles.WORKSPACE else ""
    if workspace:
        spaces, _ = workspace_spaces(env)
        if workspace not in spaces:
            raise ValueError(f"没有工作区“{workspace[:40]}”；可选：" + ("、".join(spaces) or "（没有）"))
    record = read_job_record(job_file(env.state_dir, request.job_key)) if request.job_key else None
    source = {"job_key": request.job_key, **({"job_id": record["job_id"]} if (record or {}).get("job_id") else {})}
    item, new = principles.save(env.state_dir, scope, args.get("text"), workspace=workspace, source=source)
    where = "通用" if scope == principles.OWNER else f"工作区 {workspace} "
    if not new:
        return reply(True, f"{where}的原则里已有这条（{item['id']}）：{item['text']}，没有重复记。", id=item["id"], new=False)
    return reply(True, f"已记下{where}的原则（{item['id']}）：{item['text']}", id=item["id"], new=True)


def principle_delete(env, request):
    pid = str(request.args.get("id") or "").strip()
    if not pid:
        raise ValueError("要给原则的 id（principles_list 里每行开头的那个）")
    item = principles.delete(env.state_dir, pid)
    if item is None:
        return reply(False, f"没有 id 为 {pid[:20]} 的原则：用 principles_list 看现有的。")
    return reply(True, f"已删掉：{principle_row(item)}", id=item["id"])


def principles_list(env, request):
    rows = principles.entries(env.state_dir)
    if not rows:
        return reply(True, "还没有记下的原则。", count=0)
    return reply(True, "\n".join(map(principle_row, rows)), count=len(rows))


# 常用路径 (docs/configuration.md 主目录与常用路径): repos_list, workspaces_list's successor (an older session's call to that
# name comes here too, core/butler_tool_specs.py RENAMED_TOOLS). app/turns/repos_turn.py ``repos_list(ctx)`` finds what to say, for
# the home and the topic of the job that called (the butler's or a lead's); it is said here as a list, the dict kept as its
# data. A deployment with no map yet hears its saved workspaces.

REPO_STATUS = {"active": "可写", "readonly": "只读", "frozen": "已冻结"}
REPO_USED = {"write": "本话题在改", "read": "本话题在读"}


def home_of(env) -> str:
    """The home, the service's ``--workdir`` (the default Harness's ``default_workdir``); '' when the env has none."""
    harness = (getattr(env.topics, "harnesses", None) or {}).get(getattr(env.topics, "default", ""))
    return str(getattr(getattr(harness, "context", None), "default_workdir", "") or "")


def repos_context(env, request):
    """What app/turns/repos_turn.py repos_list reads of a turn (``state_dir``, ``topic_id``, ``default_workdir``,
    ``history_path``) for the job of ``request``: its topic, '' when the record is gone, whose topic.json says the home
    it started in (core/home.py of: a lead that started before the service moved to another home is answered with its
    own). Without a home known the state directory stands in for it, so the map's path is still the one a taken-over
    home has (core/repomap.py rendered_path)."""
    from types import SimpleNamespace
    record = read_job_record(job_file(env.state_dir, request.job_key)) if request.job_key else None
    home = home_of(env) or str(env.state_dir)
    topic = str((record or {}).get("topic_id") or "")
    history = topic_file(Path(env.state_dir), topic).parent / "history.jsonl" if topic else None
    return SimpleNamespace(state_dir=Path(env.state_dir), topic_id=topic, default_workdir=home, workdir=home, device="",
                           history_path=history)


def repo_line(row) -> str:
    """One entry of repos_list: 名字 · 状态 (· 目录) (· 设备 别名) (· 原地改) (· 用途) · 路径 (· 本话题在改/在读)."""
    return " · ".join(part for part in (
        row.get("name"), REPO_STATUS.get(row.get("status"), row.get("status") or ""),
        "目录" if row.get("kind") == "dir" else "", f"设备 {row['device']}" if row.get("device") else "",
        "原地改" if row.get("write_mode") == "inplace" and not row.get("device") else "",
        f"用途：{row['note']}" if row.get("note") else "", row.get("path"), REPO_USED.get(row.get("used"), "")) if part)


def repos_list(env, request):
    from covey.app.turns import repos_turn
    found = repos_turn.repos_list(repos_context(env, request))
    home = found["home"] if home_of(env) else ""  # The home its topic works from (core/home.py of); '' when none is known.
    found["home"] = home
    rows, extra = list(found.get("repos") or ()), list(found.get("unmapped") or ())
    found["count"] = len(rows)
    if not rows:
        listed = workspaces_list(env, request)
        lines = [repo_line(row) for row in extra]
        if not listed.get("ok"):
            if lines:
                return reply(True, "常用路径是空的；本话题用到的：\n" + "\n".join(lines), **found)
            return reply(False, "常用路径是空的，也没有登记的工作区。", **found)
        from covey.core import repomap
        found["workspaces"] = listed.get("data", {})
        head = "常用路径里还没有仓库" if repomap.path(env.state_dir).exists() else "常用路径还没有建"
        return reply(True, head + "，下面是登记的工作区（名字可以写进 repos）：\n" + listed["text"]
                     + ("\n本话题用到的：\n" + "\n".join(lines) if lines else ""), **found)
    head = [f"主目录：{home} · 常用路径：{found.get('map')}"] if home else []
    lines = [*head, *map(repo_line, rows)]
    if extra:
        lines += ["本话题还用到（常用路径里没有）：", *map(repo_line, extra)]
    occupied = occupancy.summary_of(env.state_dir)  # Before a topic_start names its repos.
    if occupied:
        lines.append(occupied)
    return reply(True, "\n".join(lines), **found)


def answer_of(value) -> dict:
    """An answer {ok, text, data} of what another module's handler gave: as it is, or said as text."""
    if isinstance(value, dict) and isinstance(value.get("text"), str):
        return {"ok": bool(value.get("ok", True)), "text": value["text"],
                "data": value.get("data") if isinstance(value.get("data"), dict) else {}}
    return reply(bool(value), str(value or "没有结果"))


# The project tools of a lead (app/project/project_tools.py) are listed to a lead's session only (core/butler_tool_specs.py); their
# handlers refuse any other job. The old names (workspaces_list, principle_*) stay for a request an older server wrote.
REPO_ACTIONS = ("add", "set", "remove")


def repos_edit(env, request):
    """repos_edit (core/butler_tool_specs.py, T994): the owner's word to the butler about a path of 常用路径, done at once through
    app/launch/path_notes.py apply_edit (core/path_memory.py); the receipt, and a line in the butler job's ``repo_notes``."""
    from covey.app.launch import path_notes
    args = request.args if isinstance(request.args, dict) else {}
    action = str(args.get("action") or "").strip()
    if action not in REPO_ACTIONS:
        return reply(False, "action 只能是 add（记下）、set（改用途或状态）或 remove（去掉）。")
    state, home = env.state_dir, home_of(env) or str(env.state_dir)
    key = str(args.get("path") or args.get("name") or "").strip()
    if not key:
        return reply(False, "要给 path（add 时是绝对路径）或 name（常用路径里的名字）。")
    status = args.get("status")
    item = {"op": action, "path" if action == "add" else "key": key,
            **({"note": str(args["note"])} if isinstance(args.get("note"), str) else {}),
            **({"status": str(status)} if action == "set" and isinstance(status, str) and status.strip() else {})}
    if action == "set" and "note" not in item and "status" not in item:
        return reply(False, "set 要给 note（用途）或 status（active 可用、readonly 只读、frozen 冻结）。")
    record = read_job_record(job_file(env.state_dir, request.job_key)) if request.job_key else None
    notes = [dict(note) for note in (record or {}).get(path_notes.NOTES) or () if isinstance(note, dict)]
    note = path_notes.apply_edit(state, home, item, len(notes))
    if record and record.get("key") and note:
        upsert_job_record(state, str(record["key"]), **{path_notes.NOTES: [*notes, note][-path_notes.PER_TURN * 2:]})
    ok = note.get("kind") in (path_notes.DONE, path_notes.SAME)
    return reply(ok, note.get("text") or "没有改动", name=note.get("name") or "", changed=note.get("kind") == path_notes.DONE)


TOOLS = {"topics_list": topics_list, "topic_read": topic_read, "repos_list": repos_list, "repos_edit": repos_edit,
         "workspaces_list": workspaces_list,
         "topic_priority": topic_priority, "topic_rename": topic_rename, "topic_stop": topic_stop, "question_answer": question_answer,
         "principle_save": principle_save, "principle_delete": principle_delete, "principles_list": principles_list,
         **project_tools.TOOLS}
