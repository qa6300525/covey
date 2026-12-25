"""话题加入、移出和跨专项移动 (docs/projects.md 整理专项, COVEY_PROJECTS=1): an ordinary topic becomes a member of a project that is there
(``join_topic``), a member moves atomically from one project to another (``move_topic``), a member becomes an ordinary topic again
(``leave_topic``), and the existing topics a direct start takes in (``wanted_topics``).

- ``join_topic``: topic.json's ``project`` (under the topic's lock), the record's ``threads`` (so the board and the Pins show it in the
  project's cell), a line of its ``joins`` and a ``joined`` receipt for the lead (app/project_lead.py ``add_receipt``). Callers: app/projects.py
  (``gather``, a direct start with ``topics``), app/project_tidy.py (整理专项), app/project_tools.py (the lead's project_topic_add),
  app/butler_projects.py (the butler's project_send), app/web_ops.py (``project_join``: the owner drags a topic onto a project on the page).
- ``move_topic`` (the owner's 跨专项移动, app/web_ops.py ``project_move``): under the topic's lock, atomically switches topic.json's ``project``
  from ``from_pid`` to ``to_pid`` (never leaving an intermediate unassigned state, never setting 整理专项's ``never_auto``), updates both
  projects' ``threads`` / ``joins`` and syncs the topic's lane, drops stale held-receipt entries on the source, and writes explicit ``left``
  (including any affected unmet checklist items) and ``joined`` receipts to both leads.
- ``leave_topic`` (the owner's 移出, 整理专项's 拆去): the topic leaves the record and the lead gets a ``left`` receipt.

Locks (rules 1 and 2): a topic's lock is taken before LOCK (``set_topic_project`` takes LOCK inside it); no Feishu call is made."""
from __future__ import annotations

import re
import time
from collections import namedtuple
from pathlib import Path

from covey.app import project_clicks, project_facts, project_lead, revisits
from covey.app.butler_env import arg_text
from covey.app.project_clicks import topic_ctx
from covey.core import project_checklist, projects
from covey.core.locks import topic_lock
from covey.core.state import read_object
from covey.core.text import cut
from covey.core.topics import set_topic_lane, set_topic_project, topic_file, topic_label, topic_lane, topic_title


MAX_JOINED = 10  # Existing topics one direct start takes in.


def topic_physical_note(state, topic) -> str:
    """Concise physical context of ``topic`` (workspace name, managed worktree branch, and active review if any)."""
    from covey.app import project_review

    data = read_object(topic_file(Path(state), topic))
    parts = []
    ws = str(data.get("workspace_name") or "").strip()
    if ws:
        parts.append(f"工作区 {ws}")
    wt = data.get("worktree")
    if isinstance(wt, dict) and wt.get("branch"):
        parts.append(f"分支 {wt['branch']}")
    if project_review.enabled() and project_review.has_active_review(state, topic):
        parts.append("独立复核中")
    return "，".join(parts)


def topic_line(state, topic) -> str:
    """T31「title」：where its newest job stands, for the lead's start receipt."""
    job = project_facts.newest_job(state, topic) or {}
    now = " ".join(part for part in (str(job.get("status") or ""), str(job.get("status_message") or "")) if part)
    phys = topic_physical_note(state, topic)
    extra = f"（{phys}）" if phys else ""
    return f"{topic_label(state, topic) or topic[:6]}「{cut(topic_title(state, topic), 30)}」{extra}" + (f"：{cut(now, 60)}" if now else "")


def wanted_topics(env, chat, raw):
    """([topic id], [{ref, why}]): the existing topics a direct start takes in, from topic_start's ``topics`` (T numbers or ids,
    a list or one string of them), and the ones it cannot with why (app/butler_topics.py topic_ref's reasons, a lead's, another
    project's, too many)."""
    from covey.app import butler_topics

    if isinstance(raw, str):
        raw = re.split(r"[\s,，、;；]+", raw)
    if not isinstance(raw, (list, tuple)):
        return [], []
    state, joins, refused = Path(env.state_dir), [], []
    for item in raw:
        ref = arg_text(item, 80)
        if not ref:
            continue
        found = butler_topics.topic_ref(env, chat, ref)
        if isinstance(found, str):
            refused.append({"ref": ref, "why": found})
            continue
        topic = found[0]
        if topic in joins:
            continue
        other = projects.topic_project(state, topic)
        if other is not None:
            name = cut(projects.read_record(state, other.id).get("name"), 30) or other.id
            refused.append({"ref": ref, "why": f"是专项「{name}」的负责人" if other.role == projects.LEAD else f"已经在专项「{name}」里"})
        elif len(joins) >= MAX_JOINED:
            refused.append({"ref": ref, "why": f"一次最多收 {MAX_JOINED} 个话题"})
        else:
            joins.append(topic)
    return joins, refused


GATHERED_NOTE = ("这些话题是整理时收进来的，它们做完不等于专项完成：这一轮写下目标（project_goal），用 project_note（标 report）"
                 "说清每个话题做到哪、还剩什么，然后等主人下一步，不要收尾")
JOINED, LEFT = "joined", "left"  # The receipts the lead gets.


# Who took a topic in, in the lead's receipt and on the card's 归入记录 (core/projects.py JOIN_BY; "rule" is 整理专项 going by
# the 话题要点's related topics).
BY_WORDS = {"start": "建专项时", "tidy": "整理专项", "rule": "整理专项", "lead": "负责人", "butler": "管家", "owner": "主人"}


def check_destination(record):
    if "coordinating" in record:
        raise ValueError("幕僚长只协调专项，不能接管话题")
    if record.get("expired"):
        raise ValueError("这个专项已过期")


def join_topic(state, pid, topic, *, why="", by="tidy", log=None) -> dict:
    """An ordinary topic becomes a topic of project ``pid``: ``project`` {id, role thread} in its topic.json (under its topic lock),
    in the record's ``threads`` (so the board and the Pins show it in the project's cell, core/projects.py cells), a line of
    its ``joins`` (the card's 归入记录, ``by`` who took it in) and a ``joined`` receipt in the lead's inbox; a project folded
    away opens again (app/project_loop.py reopen). Its running turn goes on and a question waiting for the owner stays his; its
    到点回来看 is dropped (app/revisits.py: a project's topic has none), told to ``log`` when there is one.
    The record; ValueError when the project is over or the topic is a lead's or another project's."""
    from covey.app import project_loop

    record = projects.read_record(state, pid)
    if not record or projects.state_of(record) not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError("这个专项已经结束了")
    added = False
    # Serialize all membership writes with expiry, taking the topic lock first as move_topic does.
    with topic_lock(topic_ctx(state, topic)), projects.lock_records(state, pid):
        record = projects.read_record(state, pid)
        check_destination(record)
        if not record or projects.state_of(record) not in (projects.ACTIVE, projects.PAUSED):
            raise ValueError("这个专项已经结束了")
        found = projects.topic_project(state, topic)
        if found is not None and (found.id != pid or found.role != projects.MEMBER):
            raise ValueError("这个话题已经在别的专项里")
        if found is None:
            set_topic_project(state, topic, pid, projects.MEMBER)
        proj_lane = projects.lane_of(record)
        if proj_lane:
            from covey.core.topics import set_topic_lane, topic_lane
            if not topic_lane(state, topic):
                set_topic_lane(state, topic, proj_lane)
        if topic not in (record.get("threads") or ()):
            projects.add_member(state, pid, topic)
            record = projects.log_join(state, pid, topic, by, why)
            added = True
        if projects.folded(record):
            record = projects.update(state, pid, project_loop.reopen)
    revisits.drop_for_project(state, topic, log)
    if added:
        title = cut(topic_title(state, topic), 30)
        project_lead.add_receipt(state, pid, JOINED, f"{BY_WORDS.get(by, BY_WORDS['tidy'])}把话题{f'「{title}」' if title else ''}"
                                 "归进了这个专项" + (f"：{cut(why, 120)}" if why else ""), thread=topic)
    return record


def leave_topic(state, pid, topic, *, why="", went="") -> bool:
    """移出: ``topic`` an ordinary topic again (app/project_clicks.py release), out of the record's ``threads``, and a ``left``
    receipt for the lead; whether it was the project's. ``went``: where 整理专项 takes it (拆去了新专项「X」), said to the lead
    instead of the owner's 移出 (which keeps it out of projects for good)."""
    left = False
    with topic_lock(topic_ctx(state, topic)):
        record = projects.read_record(state, pid)
        in_threads = bool(record and topic in (record.get("threads") or ()))
        found = projects.topic_project(state, topic)
        if found is not None and found.id != pid:
            if in_threads:
                projects.remove_member(state, pid, topic)
                projects.log_leave(state, pid, topic)
            return False
        if not in_threads and (found is None or found.id != pid):
            return False
        if found is not None and found.id == pid:
            if not project_clicks.release(state, topic, pid):
                return False
        if in_threads:
            projects.remove_member(state, pid, topic)
            projects.log_leave(state, pid, topic)
        left = True
    if left:
        title = cut(topic_title(state, topic), 30)
        named = f"「{title}」" if title else ""
        words = (f"话题{named}{went}，不再归这个专项" if went
                 else f"主人把话题{named}移出了这个专项，以后它不再归进来" + (f"：{cut(why, 120)}" if why else ""))
        project_lead.add_receipt(state, pid, LEFT, words, thread=topic)
    return left


MoveResult = namedtuple("MoveResult", "from_record to_record affected_checklist")


def move_topic(state, from_pid, to_pid, topic, *, why="", by="owner", log=None,
               emit_joined: bool = True, went: str = "") -> MoveResult:
    """Atomically move member ``topic`` from project ``from_pid`` to project ``to_pid`` under the topic's lock.

    - Never leaves ``topic.json['project']`` unassigned and never sets 整理专项's ``never_auto`` flag.
    - Both source and destination projects must be open (ACTIVE or PAUSED); folded destination reopens.
    - Syncs ``topic.json['lane']`` with destination project's lane (preventing stale main/side leakage).
    - Removes stale ``retry_held`` / ``council_held`` entries for ``topic`` on the source project; does not auto-fold source.
    - Updates both projects' ``joins`` (归入记录) with clear provenance and writes ``left`` / ``joined`` receipts to both leads
      (``emit_joined=False`` suppresses per-topic ``joined`` during batch splits where the destination's start receipt lists them);
      if the source project has unmet checklist items delivered by ``topic``, they are named in the source's ``left`` receipt
      (with ``checklist_affected`` so the source lead is notified) and returned in ``MoveResult.affected_checklist``."""
    from covey.app import project_loop

    if from_pid == to_pid:
        raise ValueError("这个话题已经在这个专项里了")
    src = projects.read_record(state, from_pid)
    if not src or projects.state_of(src) not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError("来源专项已经结束了，不能移出话题")
    dst = projects.read_record(state, to_pid)
    if not dst or projects.state_of(dst) not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError("目标专项已经结束了，不能移入话题")

    affected: list[dict] = []
    with topic_lock(topic_ctx(state, topic)):
        with projects.lock_records(state, from_pid, to_pid):
            src = projects.read_record(state, from_pid)
            if not src or projects.state_of(src) not in (projects.ACTIVE, projects.PAUSED):
                raise ValueError("来源专项已经结束了，不能移出话题")
            dst = projects.read_record(state, to_pid)
            if not dst or projects.state_of(dst) not in (projects.ACTIVE, projects.PAUSED):
                raise ValueError("目标专项已经结束了，不能移入话题")
            check_destination(dst)
            found = projects.topic_project(state, topic)
            if found is None:
                raise ValueError("这个话题现在不在任何专项里")
            if found.role == projects.LEAD:
                raise ValueError("负责人话题不能在专项之间移动")
            if found.id not in (from_pid, to_pid) or (
                found.id == to_pid
                and topic not in (src.get("threads") or ())
                and topic in (dst.get("threads") or ())
            ):
                raise ValueError("这个话题现在已经不在原专项里了")

            from_name = cut(src.get("name"), 30) or "原专项"
            to_name = cut(dst.get("name"), 30) or "目标专项"
            affected = [
                {"id": item["id"], "title": item.get("title") or "", "criterion": cut(item.get("criterion"), 60)}
                for item in project_checklist.items(src)
                if item["state"] not in project_checklist.MET and topic in project_checklist.topics_of(item)
            ]

            # Direct atomic switch in topic.json: never unassigned between A and B.
            set_topic_project(state, topic, to_pid, projects.MEMBER)
            dst_lane = projects.lane_of(dst)
            if dst_lane:
                set_topic_lane(state, topic, dst_lane)
            elif topic_lane(state, topic):
                set_topic_lane(state, topic, projects.effective_lane(dst))

            now = round(time.time(), 3)
            join_why = cut(why, 120) or f"从专项「{from_name}」移来"
            if topic not in (dst.get("threads") or ()):
                projects.add_member(state, to_pid, topic, now=now)
            dst = projects.log_join(state, to_pid, topic, by, join_why, now=now)
            if projects.folded(dst):
                dst = projects.update(state, to_pid, project_loop.reopen)

            leave_note = f"已移去专项「{to_name}」"

            # Carry over in-flight held receipts (retry_held / council_held) before removing from source (dedup by key).
            held_rows = {
                held_key: [r for r in (src.get(held_key) or ()) if isinstance(r, dict) and r.get("topic") == topic]
                for held_key in (project_loop.RETRY_HELD, project_loop.COUNCIL_HELD)
            }
            if any(held_rows.values()):
                def carry_held(data):
                    for held_key, rows in held_rows.items():
                        have = {r.get("key") for r in (data.get(held_key) or ()) if isinstance(r, dict)}
                        fresh = [r for r in rows if r.get("key") not in have]
                        if fresh:
                            data[held_key] = [*(data.get(held_key) or ()), *fresh]

                dst = projects.update(state, to_pid, carry_held)

            def clean_source(data):
                threads = data.get("threads")
                if isinstance(threads, list) and topic in threads:
                    data["threads"] = [t for t in threads if t != topic]
                for held_key in (project_loop.RETRY_HELD, project_loop.COUNCIL_HELD):
                    rows = data.get(held_key)
                    if isinstance(rows, list):
                        kept = [r for r in rows if not (isinstance(r, dict) and r.get("topic") == topic)]
                        if len(kept) != len(rows):
                            if kept:
                                data[held_key] = kept
                            else:
                                data.pop(held_key, None)

            src = projects.update(state, from_pid, clean_source)
            src = projects.log_leave(state, from_pid, topic, now=now, went=leave_note, by=by)

    revisits.drop_for_project(state, topic, log)
    title = cut(topic_title(state, topic), 30)
    named = f"「{title}」" if title else ""
    who = BY_WORDS.get(by, BY_WORDS["owner"])
    reason = f"：{cut(why, 120)}" if why else ""
    left_words = (f"话题{named}{went}，不再归这个专项" if went
                  else f"{who}把话题{named}从本专项移去了专项「{to_name}」，不再归这个专项{reason}")
    left_extra = {}
    if affected:
        names = "、".join(f"{it['id']}「{it['title']}」" if it["title"] else it["id"] for it in affected)
        left_words += f"；注意：它原本交付的目标检查表条目 {names} 还没满足，请及时改派其他话题或与主人确认调整检查表"
        left_extra["checklist_affected"] = [it["id"] for it in affected]
    project_lead.add_receipt(state, from_pid, LEFT, left_words, thread=topic, **left_extra)
    if emit_joined:
        phys = topic_physical_note(state, topic)
        phys_part = f"（{phys}）" if phys else ""
        joined_words = f"{who}把话题{named}从专项「{from_name}」移进了这个专项{phys_part}{reason}"
        project_lead.add_receipt(state, to_pid, JOINED, joined_words, thread=topic)
    return MoveResult(src, dst, affected)
