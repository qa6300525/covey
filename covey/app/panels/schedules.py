"""周期任务 at the Bridge (COVEY_SCHEDULES, on unless 0; docs/usage.md 周期任务): at each time of a schedule's rule the Bridge
starts one turn of the butler with what the schedule says to do, and the butler decides there who does it, as it does for
any message of the owner's: it answers itself, opens a topic, hands it to a topic that is on the same matter or to a
project's lead. The record and the rule are core/schedules.py's. Off (or the butler off): no thread, no tool listed,
nothing read or written, the page draws no entry.

- Due (the ``schedules`` thread, every TICK seconds): a schedule on whose ``next_at`` has come. The time it runs for is the
  last of its rule so far: the times before it since ``next_at`` (the Bridge was down) are missed, counted in the run
  (``missed``), not run; the one it runs for is ``late`` when it is more than LATE seconds ago.
- Skipped (``unfinished``): the turn the schedule queued last has not ended (queued, running, waiting for the owner's
  answer), or a turn the butler handed on from it has not (core/turn_source.py ``origin``: the butler's hand-ons name the
  message they came of, here the schedule's line): this time is not run, its run says why, the next one is as the rule says.
- Who: the butler of the schedule's chat as it is then (core/butler.py butler_topic_id; app/butler/butler.py Butler.app_for and
  keep_topic pick its Harness and session), so a new session, another Harness or its compaction changes nothing. The
  butler's rules route it (WAKE says the four ways). A schedule set before T991's second round may name a topic
  (``target``): that is no longer where it goes but a hint the turn reads (``pinned``): hand it to that topic if it is
  still there and on the same matter.
- Queued (``fire``): under the record's lock first, ``current`` (the time, when) and the next ``next_at``; then, outside it,
  a line from the bot at the top level of the chat (``SHOWN``) and the butler's turn on it (as app/butler/butler_asks.py queue_turn
  hands a topic's request to it). The turn source is ``schedule`` (core/turn_source.py): not the owner's words now. A line
  that was not sent or a turn that was not queued makes the run FAILED with why, and nothing is sent again (rule 1).
- 条件触发 (a rule of core/schedules.py CHECK, core/revisit_checks.py, on by default): at each
  ``next_at`` its command runs on a small pool (``watch``, at most WORKERS at once, never through a shell), and its time comes
  when the result turns met (core/revisit_checks.py ``edge``; its first run takes what is there as seen). Then, under the
  record's lock (``found``): the turn before not ended, the change is kept (``pending``) and found again at the next run; past
  FIRES_PER_HOUR of this schedule's or FIRES_ALL_PER_HOUR of all in the last hour it is skipped (a run says why, not tried
  again); else ``fire`` as at a time, its line and words saying what the command found (SHOWN_CHECK, WAKE_CHECK).
  ERRORS_MAX errors in a row turn it off (``paused_why``) and the owner is told at the top level. Its environment and home
  are the butler's (app/panels/revisits.py check_env); the Bridge's stop ends the runs (``close``).
- Set (``save``, ``remove``): the web page's ``schedule_save`` and ``schedule_remove`` (app/web/web_ops.py) and the butler's
  ``schedule_set`` (``TOOLS``) change records through the same two; a ``target`` an older page or session sends is taken
  and not kept. ``view`` is the page's ``schedules`` item.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from covey.app.butler.butler_env import arg_text, reply
from covey.app.panels.revisits import check_env, ordinary
from covey.core import butler, turn_source
from covey.core import revisit_checks as checks
from covey.core import schedules as records
from covey.core.process import stop_group
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record, select_job_records
from covey.core.loops import every
from covey.core.statuses import NOT_ENDED
from covey.core.store import one_scan
from covey.core.text import cut
from covey.core.topics import label_title, remember_topic_message

TICK = 30
START_WAIT = 25  # After the Bridge starts: its own recovery of interrupted turns goes first.
LATE = 300  # A run more than this many seconds after its time is a catch-up (补跑): the Bridge was down then.
LOST = 120  # Seconds a queued turn may have no job record before the run counts as lost (not to wait for).
RUNS_SHOWN = 10
BUTLER_LABEL = "管家"
# The line the bot sends at the top level: the owner sees it, the butler's turn is on it.
SHOWN = "⏰ 周期任务「{title}」到点了（{rule}）：{prompt}"
SHOWN_CHARS = 120
# What the turn reads: its words (the schedule's prompt, with the background the owner wrote in), how it started, and that
# the butler routes it as it routes the owner's messages.
WAKE = ("[Bridge 周期任务] 到了用户设的周期任务「{title}」（{rule}）的时间。这一轮是 Bridge 按时发起的，不是用户刚说的话，"
        "用户这会儿不一定在看。{late}\n要做的事（用户设这个周期任务时写下的，背景都在里面；之前的对话可能看不到）：\n{prompt}\n"
        "{pinned}交给谁照管家规则自己判断，和用户发来的消息一样：几秒能答完的自己答；要动手做的开新话题（topic_start）；"
        "和已有话题是同一件事的交给它（topic_send）；属于某个专项的交给它的负责人（project_send）。"
        "回复里用一句话说这次怎么处理的。")
PINNED = "设这个周期任务时指定过交给 {label}：它还在、也还是这件事，就交给它（topic_send）。\n"
LATE_NOTE = "本该 {at} 跑，Covey 那时停着，这是补的一次{missed}。"
MISSED_NOTE = "；之前还错过 {n} 次，没有补"
BUTLER_OFF = "管家没开，或它的 Harness 用不了"
# 条件触发: the line and the words of a turn its check started, and what is said when it gave up.
SHOWN_CHECK = "⚡ 周期任务「{title}」条件满足了（{rule}）：{prompt}"
WAKE_CHECK = ("[Bridge 周期任务] 用户设的周期任务「{title}」的条件满足了：{rule}，检查命令 {command}，这次的结果：{said}。"
              "这一轮是 Bridge 按条件发起的，不是用户刚说的话，用户这会儿不一定在看。{pending}\n"
              "要做的事（用户设这个周期任务时写下的，背景都在里面；之前的对话可能看不到）：\n{prompt}\n"
              "{pinned}交给谁照管家规则自己判断，和用户发来的消息一样：几秒能答完的自己答；要动手做的开新话题（topic_start）；"
              "和已有话题是同一件事的交给它（topic_send）；属于某个专项的交给它的负责人（project_send）。"
              "回复里用一句话说这次怎么处理的。")
PENDING_NOTE = "条件 {at} 就满足了，那时上一次还没跑完，等它跑完才起这一轮。"
PAUSED = "检查命令连着出错 {n} 次：{said}"
PAUSED_LINE = "⚠️ 周期任务「{title}」的检查命令连着出错 {n} 次，已停用：{said}。在网页「周期任务」里改好命令再启用，或跟管家说。"
FIRES_PER_HOUR, FIRES_ALL_PER_HOUR = 6, 30  # Turns a 条件触发 may start in an hour: of one schedule, of all.
LIMITED = "这一小时已经触发 {n} 次，这次不起"


def word_at(at, now=None) -> str:
    return records.when(at, now)


# -- what became of a run --------------------------------------------------------------------------------------------------

def job_of(state, message):
    return find_job_record(Path(state), str(message)) if message else None


def handed_on(state, message) -> list:
    """The turns the butler handed on from the schedule's line ``message`` that have not ended (core/turn_source.py ``origin``
    names it), newest first; read by status, so only the open records are read."""
    if not message:
        return []
    return select_job_records(Path(state), lambda record: turn_source.origin(record).get("message_id") == message,
                              status=NOT_ENDED)


def topic_words(state, topic) -> str:
    label, title = label_title(state, topic, "")
    return label or cut(title, 20) or "一个话题"


def _job_set_aside(state, job) -> bool:
    if job.get("status") != "waiting_user":
        return False
    topic_id = job.get("topic_id")
    if not topic_id:
        return False
    from covey.core import waiting
    from covey.core.store import directory_store

    qs = [row for _, row in directory_store(Path(state) / "questions").query(topic_id=topic_id)]
    return waiting.waiting_on((job,), qs).only_set_aside


def unfinished(state, record, now) -> str:
    """Why the turn the schedule queued last, or one the butler handed on from it, has not ended ('' when none is open): it is
    queued, running or waits for the owner's answer; queued less than LOST seconds ago with no job record yet counts as
    queued."""
    current = record.get("current") or {}
    message = str(current.get("message") or "")
    if not message:
        return ""
    at = word_at(float(current.get("occurrence") or current.get("fired_at") or now), now)
    job = job_of(state, message)
    if job is None:
        return f"上一次（{at}）还没开始" if now - float(current.get("fired_at") or 0) < LOST else ""
    status = str(job.get("status") or "")
    if status in NOT_ENDED and not _job_set_aside(state, job):
        return f"上一次（{at}）{'在等你' if status == 'waiting_user' else '还没跑完'}"
    open_ = [item for item in handed_on(state, message) if not _job_set_aside(state, item)]
    if not open_:
        return ""
    where = topic_words(state, str(open_[0].get("topic_id") or ""))
    waits = str(open_[0].get("status") or "") == "waiting_user"
    return f"上一次（{at}）交给 {where} 的那一轮{'在等你' if waits else '还没跑完'}"


def run_view(state, entry, now, latest=False) -> dict:
    """One run as the page reads it: {at, fired_at, state, why, late, missed, topic_key}; the state of a fired one from its
    job: queued, running (its why says when it waits for the owner), done, failed, stopped. For the ``latest`` run, a butler
    turn that ended while a turn it handed on is open is running, its why where."""
    state_, why = str(entry.get("state") or ""), str(entry.get("why") or "")
    if state_ == records.FIRED:
        job = job_of(state, entry.get("message"))
        status = str((job or {}).get("status") or "")
        if job is None:
            state_ = "queued" if now - float(entry.get("fired_at") or 0) < LOST else records.FAILED
            why = why if state_ == "queued" else "没有排上"
        elif status in ("queued", "waiting_workspace"):
            state_ = "queued"
        elif status in ("running", "cancel_requested"):
            state_ = "running"
        elif status == "waiting_user":
            if _job_set_aside(state, job):
                state_ = "done"
            else:
                state_, why = "running", "在等你"
        elif status in ("done", "continued"):
            state_ = "done"
            open_ = [item for item in handed_on(state, entry.get("message")) if not _job_set_aside(state, item)] if latest else []
            if open_:
                where = topic_words(state, str(open_[0].get("topic_id") or ""))
                waits = str(open_[0].get("status") or "") == "waiting_user"
                state_, why = "running", f"交给 {where}{'，在等你' if waits else ' 在做'}"
        elif status == "cancelled":
            state_ = "stopped"
        else:
            state_, why = records.FAILED, why or "停住了"
    return {"at": entry.get("at"), "fired_at": entry.get("fired_at"), "state": state_, "why": why,
            "late": bool(entry.get("late")), "missed": int(entry.get("missed") or 0),
            "topic_key": str(entry.get("topic_id") or "")}


def pinned(state, record) -> str:
    """The topic a schedule set before T991's second round named ("T12 标题"), while it is an ordinary topic still; ''."""
    target = record.get("target") or {}
    topic = str(target.get("topic_id") or "") if target.get("kind") == "topic" else ""
    if not topic or not ordinary(state, topic, str(record.get("chat_id") or "")):
        return ""
    label, title = label_title(state, topic, "")
    return (label + (f"「{title}」" if title else "")).strip()


def item(state, record, now, runs_limit=RUNS_SHOWN) -> dict:
    """One schedule as the page reads it (docs/web.md 周期任务, data contract v48). ``target`` is the butler's always: a
    page before T991's second round draws it."""
    rule = record.get("rule") or {}
    return {"id": record["id"], "title": str(record.get("title") or ""), "prompt": str(record.get("prompt") or ""),
            "target": {"key": records.BUTLER, "label": BUTLER_LABEL, "gone": False}, "rule": rule,
            "rule_text": records.text(rule), "enabled": bool(record.get("enabled")),
            "paused_why": str(record.get("paused_why") or ""),
            "next_at": record.get("next_at") if record.get("enabled") else None,
            "running": bool(unfinished(state, record, now)), "created_at": record.get("created_at"),
            **({"check": check_view(record["check"])} if isinstance(record.get("check"), dict) else {}),
            "updated_at": record.get("updated_at"), "created_by": str(record.get("created_by") or ""),
            "runs": [run_view(state, entry, now, latest=index == 0)
                     for index, entry in enumerate((record.get("runs") or [])[:runs_limit])]}


def check_view(check) -> dict:
    """A schedule's check as the page and the butler read it: {run, run_text, when, cwd, errors, last} (``last``: {at, found,
    said} of its latest run, {} before one)."""
    last = check.get("last") if isinstance(check.get("last"), dict) else {}
    return {"run": list(check.get("run") or []), "run_text": checks.shown(check.get("run"), 300),
            "when": str(check.get("when") or checks.OK), "cwd": str(check.get("cwd") or ""),
            "errors": int(check.get("errors") or 0),
            "last": {"at": last.get("at"), "found": str(last.get("found") or ""), "said": str(last.get("said") or "")}
            if last.get("at") else {}}


def view(state, chat, now) -> dict:
    """The page's ``schedules`` item: {on, limits, items}; {on: false} with the switch or the butler off."""
    if not records.enabled() or not butler.enabled():
        return {"on": False}
    with one_scan():
        return {"on": True, "limits": {"title": records.TITLE_CHARS, "prompt": records.PROMPT_CHARS, "count": records.COUNT,
                                       "hours_max": records.HOURS_MAX, "check": checks.enabled()},
                "items": [item(state, record, now) for record in records.records(state, chat)]}


# -- set, changed, removed ------------------------------------------------------------------------------------------------

def save(state, chat, payload, *, by, now=None) -> str:
    """A schedule set (no ``id``) or changed (its ``id``, only the fields ``payload`` has) for ``chat``: what to tell the
    owner. ``target`` (an older page's or session's) is taken and not kept: the butler decides who does it. ValueError,
    nothing written, when it may not be."""
    if not records.enabled():
        raise ValueError("当前服务未开启周期任务")
    if not butler.enabled():
        raise ValueError("管家未开启，无法使用周期任务")
    now = time.time() if now is None else now
    known = {"id", "title", "prompt", "target", "rule", "enabled", "check"}
    if not isinstance(payload, dict) or set(payload) - known:
        raise ValueError("包含不支持的字段")
    fields = {}
    if "title" in payload:
        title = " ".join(str(payload.get("title") or "").split())[:records.TITLE_CHARS]
        if not title:
            raise ValueError("请填写标题")
        fields["title"] = title
    if "prompt" in payload:
        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("请填写要做的事")
        if len(prompt) > records.PROMPT_CHARS:
            raise ValueError(f"要做的事最多 {records.PROMPT_CHARS} 字")
        fields["prompt"] = prompt
    if "rule" in payload:
        rule = records.rule_of(payload.get("rule"))
        if isinstance(rule, str):
            raise ValueError(rule)
        fields["rule"] = rule
    if "enabled" in payload:
        if not isinstance(payload.get("enabled"), bool):
            raise ValueError("启用状态无效")
        fields["enabled"] = payload["enabled"]
    schedule_id = payload.get("id")
    before = records.read(state, schedule_id) if schedule_id not in (None, "") else {}
    check = check_for(payload, fields.get("rule") or before.get("rule") or {}, before)
    if schedule_id in (None, ""):
        words = (("title", "标题"), ("prompt", "要做的事"), ("rule", "执行时间"))
        missing = [word for name, word in words if name not in fields]
        if missing:
            raise ValueError("新建需填写" + "、".join(missing))
        if len(records.records(state, chat)) >= records.COUNT:
            raise ValueError(f"最多 {records.COUNT} 条周期任务，请先删除不需要的")
        new = records.made(chat, fields["title"], fields["prompt"], fields["rule"], by=by, now=now,
                           enabled_=fields.get("enabled", True), check=check)
        written = records.change(state, new["id"], lambda data: data or new)
        if written is not new:
            raise ValueError("创建失败，请重试")  # The id was taken (one in four billion): nothing of the other is changed.
        if check:
            return f"已创建：{records.text(new['rule'])}" + ("，现在先查一次，记下眼下的结果，之后变成满足才执行" if new["enabled"] else "，暂未启用")
        return f"已创建：{records.text(new['rule'])}" + (f"，下次执行 {word_at(new['next_at'], now)}" if new["enabled"] else "，暂未启用")
    if not isinstance(schedule_id, str) or not records.ID.fullmatch(schedule_id):
        raise ValueError("周期任务的 id 不对")
    if not fields and "check" not in payload:
        raise ValueError("没有要改的")
    gone, said = [], []
    fresh = check is not None and check is not before.get("check")  # A check set anew: run at once for its baseline.

    def edit(data):
        if not data or data.get("chat_id") != chat:
            gone.append(True)
            return data or None
        data = {**data, **fields, "updated_at": now}
        if check:
            data["check"] = {**check, "every": data["rule"]["minutes"]}
            if fields.get("enabled") is True:  # Turned on again: what is there now counts as seen, as when it was set.
                data["check"].update(met=None, base=None, pending=0, errors=0)
        else:
            data.pop("check", None)
        if data.get("enabled"):
            data["paused_why"] = ""
            if check and (fresh or fields.get("enabled") is True):
                data["next_at"] = now
            elif "rule" in fields or "enabled" in fields or not data.get("next_at"):
                data["next_at"] = records.next_after(data["rule"], now)
        else:
            data["next_at"] = None
        data.pop("held", None)  # A topic's wait, from before T991's second round.
        said.append(data)
        return data
    records.change(state, schedule_id, edit)
    if gone:
        raise ValueError("找不到这个周期任务（可能已经删了）")
    data = said[0]
    if data.get("check") and data["enabled"]:
        return f"已{'启用' if set(fields) == {'enabled'} else '保存'}：{records.text(data['rule'])}" + (
            "，现在先查一次，记下眼下的结果" if fresh else "")
    if set(fields) == {"enabled"}:
        return f"已启用，下一次 {word_at(data['next_at'], now)}" if data["enabled"] else "已停用"
    return f"已保存：{records.text(data['rule'])}" + (f"，下一次 {word_at(data['next_at'], now)}" if data["enabled"] else "，停着")


def check_for(payload, rule, before):
    """The ``check`` a schedule saved with ``rule`` has: one made of the payload's ``check`` (a rule of CHECK only), the one
    it had (its interval the rule's), or None for a rule of a time. ValueError when a rule of CHECK has none, or a check
    comes with a time."""
    raw = payload.get("check") if isinstance(payload, dict) else None
    if not isinstance(rule, dict) or rule.get("every") != records.CHECK:
        if raw not in (None, {}):
            raise ValueError("只有“条件满足时”的周期任务才有检查命令")
        return None
    if raw in (None, {}):
        if isinstance(before.get("check"), dict):
            return before["check"]
        raise ValueError("请填写检查命令")
    made = records.check_of(raw, rule["minutes"])
    if isinstance(made, str):
        raise ValueError(made)
    return made


def remove(state, chat, schedule_id) -> str:
    """A schedule of ``chat`` removed: what to tell the owner (done also when it is gone already)."""
    if not isinstance(schedule_id, str) or not records.ID.fullmatch(schedule_id):
        raise ValueError("周期任务的 id 不对")
    removed = []

    def edit(data):
        if data and data.get("chat_id") == chat:
            removed.append(data)
            return None
        return data or None
    records.change(state, schedule_id, edit)
    return f"已删除周期任务「{removed[0].get('title')}」" if removed else "这个周期任务已经没有了"


# -- the thread ------------------------------------------------------------------------------------------------------------

class Schedules:
    """The feature object (app/unified.py PARTS ``schedules``): its thread, none with the switch off. ``topics``: app/topics.py
    Topics; ``butler``: app/butler/butler.py Butler (its app and topic.json when the time comes)."""
    name = "schedules"

    def __init__(self, runtime, topics, messenger, voice, butler_) -> None:
        self.runtime, self.topics, self.messenger, self.voice, self.butler = runtime, topics, messenger, voice, butler_
        self.lock, self.in_flight, self.executor, self.closed, self.ctx = threading.Lock(), {}, None, False, None

    def threads(self):
        return ((self.name, self.run),) if records.enabled() else ()

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def tick(self, ctx, now=None) -> None:
        """One look at every schedule."""
        if not records.enabled():
            return
        now = time.time() if now is None else now
        state = Path(ctx.state_dir)
        self.ctx = ctx
        for record in records.records(state):
            try:
                self.look(state, record, now)
            except Exception as exc:  # noqa: BLE001 - the others are looked at all the same
                self.runtime.log(f"schedule failed id={record.get('id')}: {type(exc).__name__}")

    def look(self, state, record, now) -> None:
        if not record.get("enabled") or not record.get("next_at") or float(record["next_at"]) > now:
            return
        if (record.get("rule") or {}).get("every") == records.CHECK:
            self.watch(state, record, now)
            return
        rule = record["rule"]
        due = records.latest(rule, now)
        start = float(record["next_at"])
        if due is None or due < start:
            due = start
        missed = records.between(rule, start, due) if due > start else 0
        why = unfinished(state, record, now)
        if why:
            self.skip(state, record, due, why + "，这一次跳过", missed, now)
            return
        if not butler.enabled():
            self.skip(state, record, due, BUTLER_OFF + "，这一次跳过", missed, now)
            return
        self.fire(state, record, due, missed, now)

    # Each change below is made only to the record as this look read it (the same ``updated_at`` and ``next_at``): a change
    # of the owner's in between (a new rule, turned off, removed) wins and this look does nothing.
    def mine(self, record, data) -> bool:
        return bool(data) and data.get("updated_at") == record.get("updated_at") and data.get("next_at") == record.get("next_at")

    def skip(self, state, record, due, why, missed, now) -> None:
        entry = {"at": due, "fired_at": None, "state": records.SKIPPED, "why": why, "late": False, "missed": missed}
        self.advance(state, record, entry, now)
        self.runtime.log(f"schedule skipped id={record['id']}: {why}")

    def advance(self, state, record, entry, now, current=None) -> bool:
        """The run ``entry`` written and ``next_at`` moved past ``now`` (``current`` set when it is a turn): whether it was."""
        done = []

        def edit(data):
            if not self.mine(record, data):
                return data or None
            data = {**data, "next_at": records.next_after(data["rule"], now), "runs": records.kept(data.get("runs"), entry)}
            data.pop("held", None)  # A topic's wait, from before T991's second round.
            if current is not None:
                data["current"] = current
            done.append(True)
            return data
        records.change(state, record["id"], edit)
        return bool(done)

    # -- 条件触发 ---------------------------------------------------------------------------------------------------------------

    def pool(self):
        with self.lock:
            if self.executor is None:
                self.executor = ThreadPoolExecutor(max_workers=checks.WORKERS, thread_name_prefix="schedule-check")
            return self.executor

    def watch(self, state, record, now) -> bool:
        """The schedule's check handed to the pool (its ``next_at`` has come), unless it runs already: whether it was."""
        if self.closed or not checks.enabled() or not isinstance(record.get("check"), dict) or self.ctx is None:
            return False
        key = record["id"]
        with self.lock:
            if key in self.in_flight:
                return False
            self.in_flight[key] = None
        try:
            self.pool().submit(self.check_one, state, record, key, now)
        except RuntimeError:  # The pool is shut down: the Bridge stops.
            with self.lock:
                self.in_flight.pop(key, None)
            return False
        return True

    def check_one(self, state, record, key, now) -> None:
        """One run of the schedule's check in the butler's home, and what it found acted on (``found``). Never raises."""
        try:
            env, home = check_env(self.ctx, {}, butler.butler_topic_id(str(record.get("chat_id") or "")))
            check = record["check"]
            cwd = check.get("cwd") or home
            result = checks.run(check["run"], cwd=cwd, env={**env, "PWD": cwd},
                                started=lambda process: self.started(key, process))
            if not self.closed:  # Stopped by the Bridge's stop: not the check's error.
                self.found(state, record, result, now)
        except Exception as exc:  # noqa: BLE001 - the next tick tries again
            self.runtime.log(f"schedule check failed id={record.get('id')}: {type(exc).__name__}")
        finally:
            with self.lock:
                self.in_flight.pop(key, None)

    def started(self, key, process) -> None:
        with self.lock:
            if key in self.in_flight:
                self.in_flight[key] = process
        if self.closed:
            stop_group(process, grace=1)

    def found(self, state, record, result, now) -> None:
        """A run's ``result`` acted on, under the schedule's lock and only on the record it ran for (``mine``): turned met, it
        fires, unless the turn before is open (kept to be found again) or the hour's limit is reached (skipped); ERRORS_MAX
        errors turn it off; anything else waits for the next run."""
        busy = unfinished(state, record, now)
        fired_all = sum(1 for other in records.records(state) for run in other.get("runs") or []
                        if run.get("state") == records.FIRED and now - float(run.get("fired_at") or 0) < 3600)
        decided = {}

        def edit(data):
            if not self.mine(record, data) or not data.get("enabled") or not isinstance(data.get("check"), dict):
                return data or None
            old = data["check"]
            check, found, words = checks.edge(old, result, now)
            later = records.next_after(data["rule"], now)
            decided.update(found=found, words=words)
            if found == checks.ERROR:
                why = PAUSED.format(n=checks.ERRORS_MAX, said=words)[:200]
                entry = {"at": now, "fired_at": None, "state": records.FAILED, "why": why, "late": False, "missed": 0}
                decided["paused"] = why
                return {**data, "check": check, "enabled": False, "paused_why": why, "next_at": None,
                        "runs": records.kept(data.get("runs"), entry)}
            if found != checks.MET:
                return {**data, "check": check, "next_at": later}
            if busy:  # Kept as not seen: the next run finds it again, and fires once the turn before has ended.
                decided["busy"] = busy
                kept = {**check, "met": old.get("met"), "base": old.get("base"), "pending": old.get("pending") or now}
                return {**data, "check": kept, "next_at": later}
            own = sum(1 for run in data.get("runs") or []
                      if run.get("state") == records.FIRED and now - float(run.get("fired_at") or 0) < 3600)
            if own >= FIRES_PER_HOUR or fired_all >= FIRES_ALL_PER_HOUR:
                why = LIMITED.format(n=own if own >= FIRES_PER_HOUR else fired_all)
                entry = {"at": now, "fired_at": None, "state": records.SKIPPED, "why": why, "late": False, "missed": 0}
                decided["limited"] = why
                return {**data, "check": {**check, "pending": 0}, "next_at": later, "runs": records.kept(data.get("runs"), entry)}
            decided["fire"] = {"command": checks.shown(check.get("run"), 200), "said": words, "pending": old.get("pending") or 0}
            return {**data, "check": {**check, "pending": 0}}  # ``fire`` moves next_at on with its run.
        written = records.change(state, record["id"], edit)
        sid = record["id"]
        if decided.get("fire") and written:
            self.fire(state, written, now, 0, now, event=decided["fire"])
        elif decided.get("busy"):
            self.runtime.log(f"schedule check met id={sid}, held: {decided['busy']}")
        elif decided.get("limited"):
            self.runtime.log(f"schedule check met id={sid}, skipped: {decided['limited']}")
        elif decided.get("paused"):
            self.runtime.log(f"schedule check paused id={sid}: {decided['paused']}")
            self.tell_paused(record, decided["words"])

    def tell_paused(self, record, said) -> None:
        """The owner told at the top level that a schedule's check gave up (the page shows ``paused_why`` all the same)."""
        try:
            base = self.topics.apps[self.topics.default].harness.context
            line = PAUSED_LINE.format(title=record.get("title") or "", n=checks.ERRORS_MAX, said=cut(said, 120))
            self.messenger.send_text(base.profile, str(record.get("chat_id") or ""), line,
                                     self.voice.safe_key(f"schedule-paused-{record['id']}-{int(time.time())}"))
        except Exception as exc:  # noqa: BLE001 - the page says it
            self.runtime.log(f"schedule paused line not sent id={record.get('id')}: {type(exc).__name__}")

    def close(self) -> None:
        """The Bridge stops (app/unified.py stop_children): no check starts, and the ones running are stopped (not written)."""
        with self.lock:
            self.closed = True
            running = [process for process in self.in_flight.values() if process is not None]
            executor = self.executor
        for process in running:
            stop_group(process, grace=1)
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    def fire(self, state, record, due, missed, now, event=None) -> None:
        """The butler's turn queued: its run and ``current`` marked first (rule 1), then the line sent and the turn queued
        outside the lock. ``event``: what a 条件触发's check found ({command, said, pending}), told in its line and words."""
        sid, chat = record["id"], str(record.get("chat_id") or "")
        topic = butler.butler_topic_id(chat)
        late = now - due > LATE
        entry = {"at": due, "fired_at": now, "state": records.FIRED, "why": "", "message": "", "topic_id": topic,
                 "late": late, "missed": missed}
        if not self.advance(state, record, entry, now, current={"occurrence": due, "message": "", "fired_at": now,
                                                                "topic_id": topic}):
            return
        rule = records.text(record["rule"])
        note = LATE_NOTE.format(at=word_at(due, now), missed=MISSED_NOTE.format(n=missed) if missed else "") if late else ""
        hint = pinned(state, record)
        if event:
            pending = PENDING_NOTE.format(at=word_at(float(event["pending"]), now)) if event.get("pending") else ""
            text = WAKE_CHECK.format(title=record.get("title") or "", rule=rule, command=event.get("command") or "",
                                     said=event.get("said") or "（没有输出）", pending=pending,
                                     prompt=record.get("prompt") or "", pinned=PINNED.format(label=hint) if hint else "")
            shown = SHOWN_CHECK.format(title=record.get("title") or "", rule=rule,
                                       prompt=cut(record.get("prompt") or "", SHOWN_CHARS))
        else:
            text = WAKE.format(title=record.get("title") or "", rule=rule, late=note, prompt=record.get("prompt") or "",
                               pinned=PINNED.format(label=hint) if hint else "")
            shown = SHOWN.format(title=record.get("title") or "", rule=rule, prompt=cut(record.get("prompt") or "", SHOWN_CHARS))
        source = turn_source.make(turn_source.SCHEDULE,
                                  asserted_by=turn_source.PARTY_BUTLER if record.get("created_by") == "butler"
                                  else turn_source.PARTY_OWNER, origin={"chat": chat, "topic": topic})
        try:
            queued, why = self.to_butler(state, record, chat, due, text, shown, source)
        except Exception as exc:  # noqa: BLE001 - the run says it; nothing is sent again
            queued, why = "", f"排的时候出错：{type(exc).__name__}"
        self.settle(state, sid, due, queued, why)
        self.runtime.log(f"schedule {'queued' if queued else 'not queued'} id={sid} due={int(due)}"
                         + (f" late missed={missed}" if late else "") + (f": {why}" if why else ""))

    def settle(self, state, sid, due, queued, why) -> None:
        """The run of ``due`` with the message its turn was queued on, or FAILED with ``why``."""
        def edit(data):
            runs = list(data.get("runs") or []) if data else []
            if not runs or runs[0].get("at") != due or runs[0].get("state") != records.FIRED:
                return data or None
            runs[0] = {**runs[0], "message": queued} if queued else {**runs[0], "state": records.FAILED, "why": why}
            current = data.get("current") or {}
            if current.get("occurrence") == due:
                current = {**current, "message": queued} if queued else {}
            return {**data, "runs": runs, "current": current}
        records.change(state, sid, edit)

    def to_butler(self, state, record, chat, due, text, shown, source) -> tuple:
        """(the bot's message id, '') of the butler's turn queued on a line the bot sent at the chat's top level; ('', why)
        when the butler is off, the line was not sent or the turn not queued. The butler's topic.json is kept as its
        settings say (``keep_topic``), so the turn runs on the butler's session as it is now. The line, the card and the
        history say ``shown`` (as app/butler/butler_asks.py queue_turn has them); the model reads ``text``."""
        from covey.feishu.transport import last_failure

        base = self.topics.apps[self.topics.default].harness.context
        owner = self.runtime.owner_open_id or ""
        event = {"chat_id": chat, "chat_type": "p2p", "sender_id": owner, "sender_type": "user", "message_type": "text"}
        app = self.butler.app_for(base, event, True)
        if app is None:
            return "", BUTLER_OFF
        message = self.messenger.send_text(base.profile, chat, shown, self.voice.safe_key(f"schedule-{record['id']}-{int(due)}"))
        if not message:
            failure = last_failure()
            return "", "提醒消息" + ("可能已发出但没确认，没有再发" if failure is None or failure.ambiguous else "没发出去")
        app = self.topics.apps.get(self.butler.keep_topic(base, app, chat)) or app
        topic = butler.butler_topic_id(chat)
        remember_topic_message(state, topic, chat, message)
        target = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        if target.topic_id != topic:
            return "", "管家的话题对不上"
        refused = app.submission.precheck(target, chat, message)
        if refused:
            return "", refused
        append_history(target.history_path, "user", shown, {"message_id": message, "chat_id": chat})
        job = app.submission.enqueue_chat_job(target, shown, chat, message, prompt_content=text, sender_id=owner, source=source)
        return (str(getattr(job, "message_id", "") or message), "") if job is not None else ("", "管家没有接下这一轮")


# -- the butler's tools (core/butler_tool_specs.py SCHEDULE_TOOLS) --------------------------------------------------------

RUN_WORDS = {"queued": "排上了", "running": "在跑", "done": "做完了", "failed": "停住了", "stopped": "已停止", "skipped": "跳过了"}


def schedules_list(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊。")
    if not records.enabled():
        return reply(False, "周期任务没开（COVEY_SCHEDULES=0）。")
    now, state = time.time(), Path(env.state_dir)
    with one_scan():
        found = records.records(state, chat)
        if not found:
            return reply(True, "还没有周期任务。", total=0)
        lines = []
        for record in found:
            shown = item(state, record, now, runs_limit=1)
            when = (f"下一次 {word_at(shown['next_at'], now)}" if shown["enabled"]
                    else "停着" + (f"（{shown['paused_why']}）" if shown["paused_why"] else ""))
            last = shown["runs"][0] if shown["runs"] else None
            said = f" · 上一次 {word_at(last['at'], now)} {RUN_WORDS.get(last['state'], last['state'])}" \
                   + (f"：{last['why']}" if last and last["why"] else "") if last else ""
            hint = pinned(state, record)
            check = shown.get("check") or {}
            if check and shown["enabled"]:
                last = check.get("last") or {}
                when = ("还没查过" if not last else f"最近一次 {word_at(last['at'], now)}："
                        + {checks.MET: "满足了", checks.ERROR: "出错"}.get(last.get("found"), "还没满足") + f"（{cut(last.get('said'), 60)}）")
            lines.append(f"{record['id']} · {shown['title']} · {shown['rule_text']} · {when}{said}"
                         + (f"\n  检查命令：{check['run_text']}（{'结果变了' if check.get('when') == checks.CHANGED else '退出码 0'}算满足）"
                            if check else "")
                         + (f"\n  原来指定过交给 {hint}" if hint else "") + f"\n  要做的事：{cut(shown['prompt'], 160)}")
    return reply(True, "\n".join(lines), total=len(found))


def schedule_set(env, request):
    """The butler's schedule_set: set, change, turn off or on, or remove (``remove``) one of the owner's schedules. A ``target``
    an older session passes is not kept: at its time the butler decides who does it."""
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊。")
    args, state = request.args, Path(env.state_dir)
    schedule_id = arg_text(args.get("id"))
    try:
        if args.get("remove") is True:
            return reply(True, remove(state, chat, schedule_id) + "。回复里告诉用户。", id=schedule_id)
        payload = {} if not schedule_id else {"id": schedule_id}
        for name in ("title", "prompt"):
            if isinstance(args.get(name), str):
                payload[name] = args[name]
        before = (records.read(state, schedule_id).get("rule") or {}) if schedule_id else {}
        if (args.get("every") or before.get("every")) == records.CHECK and (
                args.get("every") or args.get("minutes") is not None):  # 条件触发: its interval in minutes.
            payload["rule"] = {"every": records.CHECK, "minutes": args.get("minutes") if args.get("minutes") is not None
                               else before.get("minutes", checks.EVERY_DEFAULT)}
        elif args.get("every") not in (None, "") or args.get("at") not in (None, ""):
            payload["rule"] = {"every": args.get("every") or before.get("every"), "at": args.get("at") or before.get("at"),
                               "days": args.get("days") if args.get("days") is not None else before.get("days"),
                               "hours": args.get("hours") if args.get("hours") is not None else before.get("hours")}
        if args.get("run") not in (None, "", []):
            payload["check"] = {"run": args["run"], "when": args.get("when") or checks.OK, "cwd": arg_text(args.get("cwd"))}
        if isinstance(args.get("enabled"), bool):
            payload["enabled"] = args["enabled"]
        said = save(state, chat, payload, by="butler")
    except ValueError as exc:
        return reply(False, str(exc))
    return reply(True, said + "。回复里告诉用户设好的规则和下一次时间（到点交给你判断怎么做；条件满足时的写清检查命令和怎么算满足），"
                 "网页「周期任务」里能看和改。")


TOOLS = {"schedules_list": schedules_list, "schedule_set": schedule_set}
