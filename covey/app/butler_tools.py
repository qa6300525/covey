"""The butler's tools as the Bridge runs them (docs/butler.md 工具通道), unless COVEY_BUTLER=0:
without it ButlerTools starts no thread and nothing here runs.

The loop (``ButlerTools.run``) first answers UNCERTAIN to every request a previous process claimed and never answered
(core/butler_requests.py orphans: never run twice, AGENTS.md rules 1 and 6), then every TICK seconds takes the pending
requests, oldest first, and runs each one it claims: only for the butler job that is running now (its record
exists, its topic is in the butler's family in the owner's private chat (core/butler_tracks.py: slot 0, and
with COVEY_BUTLER_TRACKS=1 the tracks), its status is in RUNNING), only a tool it has a handler for. A handler that raises is answered as failed and logged; the loop goes on. One log line a call:
``main tool name=… ok=… ms=… job=…``. The loop holds no lock: a handler takes the locks it needs and sends to
Feishu outside them (rules 1 and 2).

The handlers here, in TOOLS: the read-only ones (topics_list, topic_read, workspaces_list: records read without
their locks; topics_search, which looks into every turn, is app/butler_search.py), topic_priority (<state>/board-priority.json; with ``remove``, the topic off the pinned board:
app/pins.py dismiss) and question_answer, which answers a topic's pending
choice question through the same path as 提交回答 on its card (app/questions.py submit_answer), and the owner's
principles: principle_save, principle_delete, principles_list (core/principles.py, <state>/principles.json). A project's lead's
tools (project_*) are app/project_tools.py's, run by the same loop for the lead's job (it is of the family, ``is_butler_topic``).
"""
from __future__ import annotations

import os
import re
import select
import socket
import threading
import time
from pathlib import Path

from covey.app import model_probe, pins, project_tools
from covey.app.launch_models import available_models
from covey.core import board_read, model_health, projects
from covey.core.butler_tool_specs import STEWARD_NAMES
from covey.core.board_read import PRIORITY, TOOLS_AGE, job_number, topic_jobs, topic_questions
from covey.app.answers import AnswerIncomplete, answer_fields
from covey.app.butler_env import reply
from covey.app.overview import UNSET_PHASES
from covey.core import butler_requests, butler, butler_settings, devices, principles, turn_words
from covey.core.checkpoint import (checkpoint_delivery, checkpoint_steps, current_step, read_checkpoint,
                                            step_words)
from covey.core.collab import is_channel
from covey.core.jobs import job_path, read_job_record, topic_job_records
from covey.core.store import one_scan
from covey.core.locks import resource_lock
from covey.core.metrics import step_age
from covey.core.loops import every
from covey.core.state import epoch_seconds, read_object, write_json
from covey.core.statuses import RUNNING
from covey.core.topics import retired_topic, topic_file, topic_number_index, topic_title
from covey.core.text import cut, last_line, stamp
from covey.core.workspaces import config_path

TICK = 0.3
REFUSED = "只接受正在跑的管家任务的调用：这次调用没有执行。"
RECENT = TOOLS_AGE  # recent: what moved in the last three days (not the unseen results: ``result``).
# A topic's group: the first of these it is in; result is 有结果没看, the board's (core/board_read.py unseen).
GROUPS = ("waiting", "result", "running", "recent")
ALIASES = {"unread": "result"}  # The group's name in an older release's tool schema (a session may hold it).
GROUP_NAMES = turn_words.GROUP_NAMES
LIMIT, MAX_LIMIT = 20, 60
TURNS, MAX_TURNS = 2, 5
ASK_CHARS = 120  # Of 在问什么 / 最后一句 in a list row.
TEXT_CHARS = 300  # Of the owner's message in topic_read.
RESULT_CHARS = 500  # Of a result's opening in topic_read.
JOB_RESULT_CHARS, JOB_TEXT_CHARS = 3000, 1000  # Of the result and the owner's words when topic_read is given a job.
ARTIFACTS = 5  # Checkpoint artifacts listed per turn in topic_read.
RECENT_TOPICS = 3  # Per workspace in workspaces_list.
PROXY_NOTE = "（管家按主人的话代答）"  # On every answer question_answer submits: its 补充说明.


class ButlerTools:
    """``env``: app/butler_env.py ButlerEnv. ``handlers``: tool name -> handler(env, request) -> answer."""

    def __init__(self, env, handlers):
        self.env, self.handlers = env, dict(handlers)
        self.opening = None  # Owned by the single tick thread. One in flight, others stay unclaimed on disk.

    def threads(self):
        """Its worker, unless the deployment rules the butler out (app/unified.py worker_targets): the owner
        switches the mode while the Bridge runs, and only a butler turn asks it anything."""
        return (("main-tools", self.run),) if butler.available() else ()

    def run(self, ctx):
        self.recover()
        server = self._open_wake_socket()
        if server is None:
            every(self.env.runtime, TICK, self.tick, isolate="main tools")
            return
        try:
            pending_waiters: list[socket.socket] = []
            while not self.env.runtime.shutdown.is_set():
                try:
                    self.tick()
                except Exception as exc:  # noqa: BLE001 - isolate main tools loop
                    self.env.runtime.log(f"main tools failed: {type(exc).__name__}: {exc}"[:300])
                finally:
                    for conn in pending_waiters:
                        try:
                            conn.sendall(b"1")
                        except OSError:
                            pass
                        try:
                            conn.close()
                        except OSError:
                            pass
                    pending_waiters = []
                if self.env.runtime.shutdown.is_set():
                    break
                try:
                    readable, _, _ = select.select([server], [], [], TICK)
                except OSError:
                    readable = []
                if readable:
                    while True:
                        try:
                            conn, _ = server.accept()
                            conn.setblocking(False)
                            try:
                                conn.recv(128)
                            except OSError:
                                pass
                            pending_waiters.append(conn)
                        except (BlockingIOError, OSError):
                            break
                else:
                    self.env.runtime.shutdown.wait(0)
            for conn in pending_waiters:
                try:
                    conn.close()
                except OSError:
                    pass
        finally:
            try:
                server.close()
            except OSError:
                pass
            if self.env.state_dir:
                try:
                    butler_requests.sock_path(self.env.state_dir).unlink(missing_ok=True)
                except OSError:
                    pass

    def _open_wake_socket(self):
        if not self.env.state_dir:
            return None
        spath = butler_requests.sock_path(self.env.state_dir)
        if not butler_requests.can_bind_socket(spath):
            return None
        try:
            spath.unlink(missing_ok=True)
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.setblocking(False)
            srv.bind(str(spath))
            os.chmod(spath, 0o600)
            srv.listen(32)
            return srv
        except OSError:
            return None

    def recover(self):
        """Requests a previous process claimed and never answered: answered UNCERTAIN, not run again."""
        for request in butler_requests.orphans(self.env.state_dir):
            butler_requests.answer(self.env.state_dir, request.id, butler_requests.UNCERTAIN)
            self.env.runtime.log(f"main tool name={request.tool} ok=uncertain job={request.job_key[-12:]}")

    def tick(self):
        from covey.core.butler_tool_specs import PEER_NAMES
        for request in butler_requests.pending(self.env.state_dir):
            # Only pure reads can overtake an opening. In particular mutating project tools keep their order.
            if (self.opening and self.opening.is_alive()
                    and request.tool not in ('topic_read', 'topics_list', 'workspaces_list', *PEER_NAMES)):
                continue
            if not butler_requests.claim(self.env.state_dir, request.id):
                continue
            # Remote read-only peer queries run on their own daemon thread so a slow HTTP request never blocks
            # local tools on the main-tools loop (nor occupies the single opening slot).
            if request.tool in PEER_NAMES and request.tool in self.handlers:
                threading.Thread(target=self._finish_opening, args=(request,),
                                 name=f'main-tools-{request.tool}', daemon=True).start()
                continue
            opens = request.tool in ('topic_start', 'project_topic_start', 'project_branch') or (
                request.tool == 'models_health' and request.args.get('probe'))
            if opens and request.tool in self.handlers:
                self.opening = threading.Thread(target=self._finish_opening, args=(request,), name='main-tools-probe', daemon=True)
                self.opening.start()
            else:
                butler_requests.answer(self.env.state_dir, request.id, self.execute(request))

    def _finish_opening(self, request):
        try:
            butler_requests.answer(self.env.state_dir, request.id, self.execute(request))
        except Exception as exc:  # Thread boundary: a failed answer write stays claimed for restart recovery.
            self.env.runtime.log(f'main tool answer failed name={request.tool} id={request.id}: {type(exc).__name__}')

    def execute(self, request) -> dict:
        started = time.monotonic()
        try:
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
        record = read_job_record(job_path(self.env.state_dir, request.job_key)) if request.job_key and agent_chat else None
        chat = str((record or {}).get("chat_id") or "")
        return chat if chat and agent_chat(chat) else ""

    def refusal(self, request):
        """None for a call the Bridge runs, else its answer."""
        chat = self.env.chat()
        record = read_job_record(job_path(self.env.state_dir, request.job_key)) if request.job_key else None
        if (not chat or not record or not butler.is_butler_topic(record.get("topic_id"), chat)
                or record.get("status") not in RUNNING):
            return reply(False, REFUSED)
        if request.tool not in self.handlers:
            return reply(False, f"Bridge 没有工具 {request.tool}：这次调用没有执行。")
        if request.tool not in STEWARD_NAMES and "coordinating" in projects.lead_record(
                self.env.state_dir, record["topic_id"], chat):
            return reply(False, "幕僚长不直接操作话题或替主人答题，请用 project_coordinate 协调负责人。")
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


def resolve(env, chat, ref):
    """(topic id, its jobs oldest first) for a T number or id in this chat. Only fetch that topic's jobs."""
    ref = str(ref or "").strip()
    match = re.fullmatch(r"[Tt]?(\d+)", ref)
    if match:
        wanted = int(match.group(1))
        # Resolve T-numbers via the shared incremental index + single-topic job lookup instead of loading every topic in chat.
        index = topic_number_index(env.state_dir)
        tid = index.by_chat_num.get((str(chat or ""), wanted), "")
        if not tid:
            legacy = index.by_chat_num.get(("", wanted), "")
            if legacy and topic_data(env, legacy).get("topic_number") == wanted:
                tid = legacy
        if tid and not butler.is_butler_topic(tid, chat) and not is_channel(tid):
            records = topic_job_records(env.state_dir, tid, chat_id=chat)
            if records:
                return tid, sorted(records, key=job_number)
        raise ValueError(f"主人的私聊里没有话题 T{wanted}")
    if ref and not butler.is_butler_topic(ref, chat) and not is_channel(ref):
        records = topic_job_records(env.state_dir, ref, chat_id=chat)
        if records or (re.fullmatch("[0-9a-f]{16,128}", ref) and topic_data(env, ref).get("chat_id") == chat):
            return ref, sorted(records, key=job_number)
    raise ValueError(f"找不到话题“{ref[:40]}”：写 T 号（如 T412）或 topic_id")


def when(record):
    return epoch_seconds(record.get("updated_at")) or epoch_seconds(record.get("created_at")) or 0.0


def asked_at(question):
    value = question.get("created_at")
    return float(value) if type(value) in (int, float) else epoch_seconds(value) or 0.0


def harness_title(env, name):
    harness = (getattr(env.topics, "harnesses", None) or {}).get(name)
    return getattr(getattr(harness, "spec", None), "title", "") or name or ""


def topic_place(topic_id, records, questions, unseen, now):
    """(its group, the groups it is listed under, when it last moved) of one topic in topics_list, from its records and
    questions alone: no file is read, so the tool reads the topic.json only of the topics it lists (``topic_row``), not of
    every topic of the chat (2000 of them on a busy machine, 6-15 s on the network disk). ``unseen``: 有结果没看's topics.
    In one of waiting, result and running; also under result whenever its result is unseen (a topic waiting on a question
    older than the board's QUESTION_AGE may be), so that group is 有结果没看 whole; recent is every topic that moved."""
    moved = max([when(record) for record in records] + [asked_at(q) for q in questions] + [0.0])
    groups = {"waiting": bool(questions),
              "result": topic_id in unseen,
              "running": any(record.get("status") in RUNNING for record in records),
              "recent": now - moved <= RECENT}
    group = next((name for name in GROUPS if groups[name]), "")
    return group, {group, *(name for name in ("result", "recent") if groups[name])}, moved


def topic_row(env, topic_id, records, questions, unseen, now):
    """One topic's line in topics_list and what it is filtered and sorted by (``topic_place``); ``unseen``: 有结果没看's
    topics."""
    group, listed, moved = topic_place(topic_id, records, questions, unseen, now)
    data, latest = topic_data(env, topic_id), records[-1] if records else {}
    if questions:
        said = "问：" + turn_words.ask_words(questions[-1], 40)
    elif any(record.get("status") in RUNNING for record in records):
        phase = str(latest.get("phase") or "")
        doing = phase if phase not in UNSET_PHASES else ""
        said = "在做：" + (doing or str(latest.get("user_text") or "").split("\n", 1)[0])
    else:
        said = "最后：" + (last_line(latest.get("final_text"))
                          or str(latest.get("status_message") or latest.get("status") or ""))
    row = {"label": label(env, topic_id, data), "title": title(env, topic_id), "group": group,
           "workspace": str(latest.get("workspace_name") or data.get("workspace_name") or ""),
           "harness": harness_title(env, str(data.get("harness_id") or latest.get("harness_id") or "")),
           "said": cut(said, ASK_CHARS), "moved": moved, "topic_id": topic_id}
    return row, listed


def topics_list(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道主人的私聊，没有话题可列。")
    args = request.args
    wanted = ALIASES.get(args.get("group"), args.get("group"))
    wanted = wanted if wanted in (*GROUPS, "all") else "recent"
    limit = args.get("limit") if type(args.get("limit")) is int else LIMIT
    limit = max(1, min(MAX_LIMIT, limit))
    query = str(args.get("query") or "").strip().lower()
    now = time.time()
    state = Path(env.state_dir)
    with one_scan():
        questions = topic_questions(state, chat)
        records = topic_jobs(state, chat, columns=('topic_id', 'job_id', 'status', 'updated_at', 'created_at',
                            'workspace_name', 'harness_id', 'phase', 'user_text', 'final_text', 'status_message'),
                            readonly=True)
        read = board_read.read(state, chat, now, keep=pins.kept(state, chat) if pins.laid() else (), summary=True)
    unseen = pins.board_results(state, chat, now, read)[0]
    # (group, moved, its row or None, topic id): a row is made (its topic.json read) only when the query needs its words
    # or it is among those shown.
    rows = []
    for topic_id in (set(records) | set(questions)):
        if butler.is_butler_topic(topic_id, chat):
            continue
        mine, asked = records.get(topic_id, []), questions.get(topic_id, [])
        group, groups, moved = topic_place(topic_id, mine, asked, unseen, now)
        if wanted != "all" and wanted not in groups:
            continue
        row = None
        if query:
            row, _ = topic_row(env, topic_id, mine, asked, unseen, now)
            if query not in " ".join((row["label"], row["title"], row["workspace"])).lower():
                continue
        rows.append((group, moved, row, topic_id))
    order = {name: index for index, name in enumerate((*GROUPS, ""))}
    rows.sort(key=lambda item: (order[item[0]], -item[1]))
    shown = [row or topic_row(env, topic_id, records.get(topic_id, []), questions.get(topic_id, []), unseen, now)[0]
             for _, _, row, topic_id in rows[:limit]]
    if not shown:
        return reply(True, f"没有{GROUP_NAMES.get(wanted, '')}的话题" + (f"（过滤：{query}）" if query else "") + "。",
                     total=0)
    lines = [f"{row['label']} · {row['title'][:40]} · {GROUP_NAMES[row['group']]} · {row['workspace'] or '—'} · "
             f"{row['harness'] or '—'} · {row['said']} · 更新 {stamp(row['moved'])} · {row['topic_id']}" for row in shown]
    more = f"\n（共 {len(rows)} 个，只列了前 {len(shown)} 个）" if len(rows) > len(shown) else ""
    return reply(True, "\n".join(lines) + more, total=len(rows), shown=len(shown))


def question_lines(question):
    """A pending question record as lines: each question, its options, single or multiple choice."""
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
    path = str(record.get("checkpoint_path") or "")
    checkpoint = read_checkpoint(Path(path)) if path else {}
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
        lines.append("  检查点：在等主人")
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


def topic_read(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道主人的私聊。")
    topic_id, records = resolve(env, chat, request.args.get("topic"))
    shown, result_chars, text_chars = turns_asked(records, request.args)
    data = topic_data(env, topic_id)
    lines = [f"{label(env, topic_id, data)} · {title(env, topic_id)} · 工作区 {data.get('workspace_name') or '—'} · "
             f"{harness_title(env, str(data.get('harness_id') or ''))} · {topic_id}"]
    if not shown:
        lines.append("还没有任务。")
    for record in shown:
        lines.append(f"\n#{record.get('job_id')} {record.get('status') or ''} · 更新 {stamp(when(record))}")
        lines.append("  主人：" + cut(record.get("user_text") or record.get("prompt_text"), text_chars))
        result = str(record.get("final_text") or "").strip()
        if result:
            lines.append("  结果开头：" + (result if len(result) <= result_chars else result[:result_chars] + "…"))
        elif record.get("status_message"):
            lines.append("  状态：" + cut(record["status_message"], TEXT_CHARS))
        lines += checkpoint_lines(record)
    asked = topic_questions(env.state_dir, chat, topic=topic_id).get(topic_id, [])
    for question in asked:
        lines += ["", *question_lines(question)]
    return reply(True, "\n".join(lines), topic_id=topic_id, pending_questions=len(asked))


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
    """What workspaces_list says of a workspace on a device (COVEY_DEVICES=1, ``gpu1:/home/me/proj``): the device's title
    and the Harnesses it declares, the only ones a topic there runs on (app/butler_topics.py device_binding), or why no
    topic of this chat can go there; '' for any other workspace (and for every one with the switch off)."""
    if not devices.is_device_value(value):
        return ""
    alias = str(value).split(":", 1)[0]
    try:
        device = devices.current().device(alias)
    except devices.UnknownDevice:
        return f"设备 {alias}：devices.json 里没有这台设备，开不了话题"
    except devices.DeviceConfigError:
        return f"设备 {alias}：devices.json 读不通，开不了话题"
    if not env.runtime.access.allows_device(env.chat(), device):
        return f"设备 {device.title}：这个聊天不能用（devices.json 的 spaces）"
    apps = env.topics.apps
    names = "、".join(f"{apps[name].spec.title}（harness 填 {name}）" if name in apps else f"{name}（本机器人没启用）"
                     for name in device.harnesses)
    return f"设备 {device.title}：只能用 {names}，原目录运行"


def workspaces_list(env, request):
    spaces, default = workspace_spaces(env)
    if not spaces:
        return reply(False, "没有可用的工作区。")
    settings = butler_settings.load(env.state_dir)
    chat = env.chat()
    recent = {}
    if chat:
        latest = sorted(((when(records[-1]), topic_id, records[-1])
                         for topic_id, records in topic_jobs(
                             env.state_dir, chat,
                             columns=('topic_id', 'job_id', 'updated_at', 'created_at', 'workspace_name'),
                         ).items()), reverse=True)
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
        return reply(False, "还不知道主人的私聊。")
    topic_id, _ = resolve(env, chat, request.args.get("topic"))
    if request.args.get("remove") is True:
        if not pins.enabled():
            return reply(False, "看板没开，没有可撤的。")
        pins.dismiss(Path(env.state_dir), chat, [topic_id], time.time())
        return reply(True, f"已把 {label(env, topic_id)} 从看板撤下；它有新问题或新结果时会自己回来。",
                     topic_id=topic_id, removed=True)
    path = Path(env.state_dir) / PRIORITY
    with resource_lock("board-priority", str(path)):
        data = read_object(path)
        data[topic_id] = time.time()
        write_json(path, data, ensure_ascii=False)
    return reply(True, f"已把 {label(env, topic_id)} 在看板里本组内提到最前。", topic_id=topic_id)


# question_answer.

def question_answer(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道主人的私聊。")
    topic_id, _ = resolve(env, chat, request.args.get("topic"))
    if retired_topic(Path(env.state_dir), topic_id):
        return reply(False, f"{label(env, topic_id)} 是已下线的前台话题，没有可回答的问题；这件事你自己在这一轮里做。")
    found = env.topics.target(env.state_dir, topic_id, chat)
    if found is None:
        return reply(False, f"{label(env, topic_id)} 现在不能回答（话题的 Harness 不可用或记录读不了）。")
    app, ctx, _ = found
    asked = app.questions.pending_questions(ctx, chat)
    if not asked:
        return reply(False, f"{label(env, topic_id)} 没有等主人回答的问题。")
    record = asked[-1]  # The newest: an older one still pending is folded under it once its card shows.
    if record.get("steward"):
        return reply(False, "这张问题卡已交给主人本人，不能代答。")
    fields = answer_fields(record, request.args.get("answers"), PROXY_NOTE)
    try:
        app.questions.submit_answer(ctx, chat, record["token"], fields, f"main-{request.id}")
    except AnswerIncomplete as exc:
        return reply(False, f"没有提交：{exc}")
    saved = read_object(Path(env.state_dir) / "questions" / (record["token"] + ".json"))
    given = saved.get("answers") if isinstance(saved.get("answers"), dict) else {}
    answered = "；".join(f"{q.get('question')} → {'、'.join((given.get(q.get('id')) or {}).get('answers', []))}"
                        for q in record.get("questions") or [])
    status = saved.get("status")
    if status == "uncertain":
        return reply(False, f"{label(env, topic_id)} 的回答已保存，但送达状态未确认：先用 topic_read 核对，别再答一次。",
                     topic_id=topic_id, status=status)
    return reply(True, f"已替主人回答 {label(env, topic_id)}：{answered}", topic_id=topic_id, status=status,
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
    record = read_job_record(job_path(env.state_dir, request.job_key)) if request.job_key else None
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


def _resolve_health_targets(env, choices: dict, harness_filter: str, requested: list) -> list[tuple[str, str]]:
    if requested:
        targets: list[tuple[str, str]] = []
        for item in requested:
            text = str(item or "").strip()
            if not text:
                continue
            if ":" in text:
                h, _, m = text.partition(":")
                targets.append((h.strip().lower(), m.strip()))
            else:
                matched = [(e.get("harness", k.partition(":")[0]), e.get("model", k.partition(":")[2]))
                           for k, e in choices.items()
                           if e.get("model") == text or str(e.get("display_name") or "").lower() == text.lower()]
                if matched:
                    targets.append(matched[0])
                elif harness_filter:
                    targets.append((harness_filter, text))
        return targets[:model_probe.MAX_BATCH]
    # Default probe set: current topic default + top models_first per enabled harness (capped at 6).
    targets = []
    settings = butler_settings.load(env.state_dir)
    td = settings.topic_defaults
    if td.harness and td.model and (not harness_filter or td.harness.lower() == harness_filter):
        targets.append((td.harness.lower(), td.model))
    for name, app in (getattr(env.topics, "apps", {}) or {}).items():
        if harness_filter and name != harness_filter:
            continue
        first = tuple((getattr(app.harness.context, "options", None) or {}).get("models_first") or ())
        for m in first[:4]:
            if (name, m) not in targets:
                targets.append((name, m))
        if not first:
            for k, entry in choices.items():
                if entry.get("harness") == name:
                    pair = (name, entry.get("model", k.partition(":")[2]))
                    if pair not in targets:
                        targets.append(pair)
                    if sum(1 for h, _ in targets if h == name) >= 2:
                        break
    return targets[:6]


def models_health(env, request):
    """Inspect model availability (and optionally run a lightweight on-demand probe)."""
    args = request.args or {}
    harness_filter = str(args.get("harness") or "").strip().lower()
    requested = args.get("models") if isinstance(args.get("models"), list) else []
    do_probe = bool(args.get("probe"))
    state = Path(env.state_dir)
    ctx = type("Ctx", (), {"state_dir": state, "profile": env.profile})()
    choices = available_models(env.topics, ctx) if getattr(env, "topics", None) is not None else {}

    probed_rows = []
    if do_probe:
        targets = _resolve_health_targets(env, choices, harness_filter, requested)
        if not targets:
            return reply(False, "没有找到可探活的模型（请检查 harness 或 models 参数）。")
        probed_rows = model_probe.probe_many(env.topics, state, targets)

    rows = []
    if requested:
        targets = _resolve_health_targets(env, choices, harness_filter, requested)
        for h, m in targets:
            key = f"{h}:{m}"
            entry = choices.get(key) or {}
            b = model_health.badge(state, h, m)
            rows.append((h, m, str(entry.get("display_name") or m), b))
    else:
        for key, entry in choices.items():
            h = str(entry.get("harness") or key.partition(":")[0])
            if harness_filter and h != harness_filter:
                continue
            m = str(entry.get("model") or key.partition(":")[2])
            b = model_health.badge(state, h, m)
            rows.append((h, m, str(entry.get("display_name") or m), b))

    if not rows:
        return reply(True, "当前没有匹配的模型目录。", models=[], probed=probed_rows)

    icons = {"healthy": "✅", "degraded": "⚠️", "cooldown": "❌", "half_open": "🔄", "unknown": "○"}
    lines = []
    if probed_rows:
        ok_cnt = sum(1 for r in probed_rows if r.get("ok"))
        lines.append(f"已完成 {len(probed_rows)} 个模型轻量探活（通过 {ok_cnt}，异常 {len(probed_rows) - ok_cnt}）：")
    else:
        lines.append(f"当前共 {len(rows)} 个可选模型（传 probe=true 可按需实时探活）：")

    # Show non-unknown models first, then remaining models up to 30 lines so context stays crisp.
    rank = {"cooldown": 0, "degraded": 1, "healthy": 2, "half_open": 3, "unknown": 4}
    rows_sorted = sorted(rows, key=lambda item: (rank.get(item[3]["state"], 9), item[0]))
    for h, m, title, b in rows_sorted[:30]:
        icon = icons.get(b["state"], "○")
        tag = b["label"] or "未测"
        detail = f"（{b['detail']}）" if b.get("detail") and b["state"] != "unknown" else ""
        lines.append(f"- {icon} {h}:{m}（{title}）：{tag}{detail}")
    if len(rows_sorted) > 30:
        lines.append(f"（另有 {len(rows_sorted) - 30} 个模型未展开，可按 harness 或 models 过滤）")
    return reply(
        True,
        "\n".join(lines),
        models=[{"key": f"{h}:{m}", "harness": h, "model": m, "label": title, "health": b} for h, m, title, b in rows_sorted],
        probed=probed_rows,
    )


# The project tools of a lead (app/project_tools.py) are listed to a lead's session only (core/butler_tool_specs.py); their
# handlers refuse any other job.
TOOLS = {"topics_list": topics_list, "topic_read": topic_read, "workspaces_list": workspaces_list,
         "models_health": models_health,
         "topic_priority": topic_priority, "question_answer": question_answer,
         "principle_save": principle_save, "principle_delete": principle_delete, "principles_list": principles_list,
         **project_tools.TOOLS}
