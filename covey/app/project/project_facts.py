"""What a project's card says, read from the records: the lead's and the members' state, the 分流记录, the 归入记录, the project's memory and library rows.

No Feishu call and no lock: ``facts`` is a pure read of the project's record and of the job and question records
(app/project/project_cards.py draws and writes the card from it, cards/project_card.py is its look).

With 话题优先 on (core/topic_first.py) ``progress_line`` is the project's 进度一行 (docs/projects.md 进度一行): what it does
now, what it waits on the owner for or why it stopped, its next step and when Covey looks again, read from the records each
time (no model writes it, nothing is stored); the 专项卡's head, the 早晚汇总's 专项 part, the butler's snapshot and
projects_list, and the web page's project item say it. Off, it is {} and none of them has it.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from covey.cards import answer_card
from covey.cards.facts import tile_count
from covey.cards.project_card import (CANCELLED, CORRECTED, DONE, IDLE, RUNNING, STOPPED, STUCK, WAITING, Member,
                                      Project, progress_lines)
from covey.app.card_publish import clock, words
from covey.core import board_read, file_cache, look, memory, memory_usage, memory_words, memstore, project_library, project_memory, projects, web_sync
from covey.core import project_actions, project_checklist, quiet_hours, topic_first, turn_words
from covey.core import progress as turn_progress
from covey.core import revisits as revisit_records
from covey.core.checkpoint import current as current_checkpoint
from covey.core.jobs import newest_turn, records_dir, topic_job_records
from covey.core.metrics import run_seconds, timings_of
from covey.core.state import epoch_seconds
from covey.core.store import directory_store
from covey.core.topics import topic_file, topic_label, topic_title

MEMBER_CAP = 40  # Member topics read for one card (the card draws MAX_FOLDS).
LIST_CAP = 50  # Rows read of the memory and the library.
NEXT_STEP = 120  # Characters of a checkpoint's next step (``checkpoint_next``; the web page's progress has as many).
PROGRESS_TEXT = 60  # Characters of 进度一行's first sentence after its lead word (``progress_line``).
PROGRESS_NEXT = 40  # Characters of its 下一步.
PROGRESS_RUNNING = 2  # Running member topics its 现在 names.
# 进度一行's lead word by the state it is drawn in (docs/ui.md 7's fixed prefixes): 要你定 for 等你, 原因 for 停住了 and the owner's
# stop, 现在 otherwise.
PROGRESS_LEADS = {WAITING: "要你定", STOPPED: "原因", CANCELLED: "原因"}
PROGRESS_RANK = {WAITING: 0, STOPPED: 1, STUCK: 2, RUNNING: 3, CANCELLED: 4}  # The order the 早晚汇总 lists them in.
OWNER_STOPPED = "你停了这个专项"  # 原因 of a project the owner stopped (core/projects.py pause_tone ``cancelled``).
NOTHING_RUNS = "没有话题在跑"
WAITS_OUTSIDE = "在等外部结果"  # Nothing runs, a member's 到点回来看 is pending (its ``look`` after it).
MEMBER_SECONDS = 35.0  # Staggered from REDRAW (10 s) so ended members do not expire in lockstep every redraw cycle.
MEMBERS_KEPT = 4096  # Ended members' folds kept (``_members``); past it they all go and are drawn again as they are asked for.
FACTS_CACHE_SECONDS = 60.0  # Per-project file-stamped card facts (memory listing, library rows) are rebuilt at least this often.
FACTS_CACHE_KEPT = 512  # Bounded entry cap for per-project card fact caches; cleared once reached.
MEMORY_URL_SECONDS = 60.0  # Cached web memory URL TTL when the web page is configured; refreshed once expired.
MEMORY_URLS_KEPT = 256  # Bounded entry cap for cached memory URLs.
_members: dict = {}  # (state dir, topic id, url) -> (what its fold was drawn from, when, the Member)
_memory_listings: dict = {}  # (state dir, project id) -> (stamp key, mono, (rows, total))
_library_rows_cache: dict = {}  # (state dir, project id) -> (stamp key, mono, rows)
_memory_urls: dict = {}  # project id -> (mono, url)


def newest_job(state_dir, topic_id):
    """``topic_id``'s newest turn (core/jobs.py newest_turn: not a supplement merged into it, nor a job taken out of the
    queue), None without one (returned readonly). The record with the largest job number is picked from the job store's
    index so, when it is a turn, only that record is read without copying. Otherwise (it is not, the index has no whole
    number, or the record went in between) the topic's records are read readonly."""
    state, topic = Path(state_dir), str(topic_id)
    numbers = [value for value in directory_store(records_dir(state)).field_values("job_id", topic_id=topic)
               if isinstance(value, int) or value.isdigit()]
    found = topic_job_records(state, topic, readonly=True, job_id=max(numbers, key=int)) if numbers else []
    return newest_turn(found) or newest_turn(topic_job_records(state, topic, readonly=True))


def pending_question(state_dir, topic_ids):
    """(topic id, question message id) of the newest question that waits for the owner (core/board_read.py asks), among
    ``topic_ids``; ('', '') for none."""
    best = None
    for topic in topic_ids:
        for _, row in directory_store(Path(state_dir) / "questions").query(topic_id=topic, status="pending", readonly=True):
            if not board_read.asks(row):  # As 等我 counts a question (core/board_read.py waits).
                continue
            if best is None or (row.get("created_at") or 0) > (best[0] or 0):
                best = (row.get("created_at"), topic, str(row["question_message_id"]))
    return (best[1], best[2]) if best else ("", "")


def harness_of(state_dir, topic_id, job=None) -> str:
    """The id of the Harness ``topic_id`` runs on: the one its newest job ran with (a model switch replaces the topic's
    binding for the turns after it, and the job is what runs), else the one topic.json binds it to; '' for none."""
    for value in ((job or {}).get("harness_id"), (job or {}).get("backend")):
        if isinstance(value, str) and value:
            return value
    value = file_cache.read_object_cached(topic_file(Path(state_dir), str(topic_id)), copy_result=False).get("harness_id")
    return value if isinstance(value, str) else ""


def rebound(topic, job) -> bool:
    """Whether ``topic`` (a topic.json) was bound anew after ``job`` (its newest job record) ran: a 换配置 is on record
    (``switches``) and ``job`` did not run on the binding it made (``binding_revision``), so what the topic runs with from
    now on is its own, not the job's. A topic never switched: never (its jobs ran on the one binding there is)."""
    switches, revision = topic.get("switches"), job.get("binding_revision")
    if not (isinstance(switches, list) and switches and topic.get("harness_id")):
        return False
    current = topic.get("binding_revision")
    return not (type(revision) is int and type(current) is int and revision >= current)


def member_state(job, status, now) -> str:
    """A member's state (cards/project_card.py, a core/look.py STATES key) from its newest ``job`` and what the 派发卡 makes
    of it (``status``, app/project/dispatch_cards.py status_of): 等你, 在做 or 可能卡住 (core/progress.py maybe_stuck) while it
    runs, else its record's tone (core/look.py record_tone: 停住了, 已停止 the owner's own stop, 做完)."""
    from covey.app.project import dispatch_cards as dc

    if status == dc.WAITING:
        return WAITING
    if status == dc.RUNNING:
        stuck = (job or {}).get("status") == "running" and turn_progress.progress(job, now=now).get("maybe_stuck")
        return STUCK if stuck else RUNNING
    tone = look.record_tone(job)
    return tone if tone in (STOPPED, CANCELLED) else DONE


def member_view(state_dir, topic_id, now, url="", titles=None) -> Member:
    """A member topic's fold on the card. One whose newest task has ended (做完, 停住了, 已停止) is drawn once and kept while what
    it is drawn from stays (the store stamps of its job and question records, its topic.json, the Harness titles), MEMBER_SECONDS
    at most: the card of a project with a hundred members was drawn whole every second while one of them ran, each draw reading
    and copying every member's newest job again (12-09: a tenth of the Bridge's CPU went to the project cards). One that runs or
    waits is drawn every time (its 用时 and its step move on their own). What it is drawn from is read first, so a change while
    it is drawn shows at the next ask."""
    state = Path(state_dir)
    slot = (str(state), str(topic_id), url)
    key = (directory_store(records_dir(state)).stamp(topic_id=topic_id), directory_store(state / "questions").stamp(topic_id=topic_id),
           file_cache.stamp(topic_file(state, topic_id)), tuple(sorted((titles or {}).items())))
    kept = _members.get(slot)
    if kept is not None and kept[0] == key and 0 <= now - kept[1] < MEMBER_SECONDS:
        return kept[2]
    made = drawn_member(state, topic_id, now, url, titles)
    if made.status not in (DONE, STOPPED, CANCELLED):
        _members.pop(slot, None)
        return made
    if len(_members) >= MEMBERS_KEPT:
        _members.clear()
    _members[slot] = (key, now, made)
    return made


def drawn_member(state_dir, topic_id, now, url="", titles=None) -> Member:
    """``member_view``'s fold drawn from the records now, nothing kept."""
    from covey.app.project import dispatch_cards as dc

    job = newest_job(state_dir, topic_id)
    status, body = dc.status_of(state_dir, {"topic_id": topic_id, "starts": True}, job, now)
    ended = status not in (dc.RUNNING, dc.WAITING)
    at = (epoch_seconds((job or {}).get("updated_at")) or now) if ended else now
    seconds = run_seconds(timings_of(job or {}), None, at) if job is not None else None
    word = member_state(job, status, now)
    if word in (STOPPED, CANCELLED):  # Why it stopped and where, as the 看板 says it (its state is the fold's word).
        body = board_read.ended_line(job, now) or body
    return Member(topic_id=topic_id, status=word, label=topic_label(Path(state_dir), topic_id),
                  title=topic_title(Path(state_dir), topic_id), body=words(body), url=url,
                  took=dc.quantize(seconds) if seconds is not None else "",
                  harness=(titles or {}).get(harness_of(state_dir, topic_id, job), "") if titles else "")


LIVE_LEAD_STATUS = frozenset({"queued", "starting", "running", "cancel_requested"})


def lead_running(state_dir, record, now) -> bool:
    """Whether the lead has a running or queued turn now (its card's 停这一轮, cards/project_card.py buttons): counted in the job
    store's index, no record read or copied."""
    lead = str(record.get("lead_topic_id") or "")
    if not lead:
        return False
    return directory_store(records_dir(Path(state_dir))).count(topic_id=lead, status=LIVE_LEAD_STATUS) > 0


def lead_state(state_dir, record, now, job) -> str:
    """What the lead does now, from ``job``, its newest (``newest_job``): 空闲, or its step while it runs (等你 · … while it asks
    the owner). ``facts`` and ``progress_line`` read it once and hand it on."""
    from covey.app.project import dispatch_cards as dc

    if job is None:
        return "空闲"
    status, body = dc.status_of(state_dir, {"topic_id": record.get("lead_topic_id"), "starts": True}, job, now)
    if status in (dc.RUNNING, dc.WAITING):
        return ("等你 · " if status == dc.WAITING else "") + words(body, 80)
    return "空闲"


def lead_note(record) -> str:
    note = record.get("lead_note")
    text = note.get("text") if isinstance(note, dict) else note
    return words(text, 160) if isinstance(text, str) else ""


def triage_lines(record) -> tuple:
    """The 分流记录's lines, the newest first: a string, or (string, question token) for a row of an answer the lead gave that the
    owner has not corrected yet (its 不对 button is retired, T898: the owner says it in the topic)."""
    rows = record.get("triage") if isinstance(record.get("triage"), list) else []
    lines = []
    for row in reversed(rows[-LIST_CAP:]):
        text = row.get("text") if isinstance(row, dict) else row
        if isinstance(text, str) and text.strip():
            at = clock(row.get("at")) if isinstance(row, dict) and isinstance(row.get("at"), (int, float)) else ""
            line = (at + " " if at else "") + words(text, 120)
            if isinstance(row, dict) and row.get("kind") == "answered" and row.get("token") and not row.get("corrected"):
                lines.append((line, str(row["token"])))
            else:
                lines.append(line + (CORRECTED if isinstance(row, dict) and row.get("corrected") else ""))
    return tuple(lines)


JOIN_WORDS = {"start": "建专项时收进", "tidy": "整理专项归入", "rule": "整理专项按话题要点归入", "lead": "负责人加话时收进",
              "butler": "管家收进"}


def join_lines(state_dir, record) -> tuple:
    """The 归入记录's lines, the newest first: (T31「标题」 · 谁收进的 · 为什么, topic id for its 移出 or '' once it left or
    while 整理专项 is off)."""
    from covey.core import project_proposals

    tidy = project_proposals.enabled()
    threads = set(record.get("threads") or ())
    lines = []
    for row in reversed([row for row in record.get("joins") or () if isinstance(row, dict)][-LIST_CAP:]):
        topic = str(row.get("topic") or "")
        if not projects.TOPIC_RE.fullmatch(topic):
            continue
        title = words(topic_title(Path(state_dir), topic), 20)
        name = (topic_label(Path(state_dir), topic) or topic[:6]) + (f"「{title}」" if title else "")
        gone = bool(row.get("left_at")) or topic not in threads
        parts = [clock(row.get("at")) if isinstance(row.get("at"), (int, float)) else "", name,
                 JOIN_WORDS.get(row.get("by"), JOIN_WORDS["tidy"]), words(row.get("why") or "", 60), "已移出" if gone else ""]
        lines.append((" · ".join(part for part in parts if part), topic if tidy and not gone else ""))
    return tuple(lines)


def memory_listing(state_dir, record) -> tuple:
    """((entry id, text) of the project's memory, how many lines it holds): what a turn can carry (core/memory.py: a line put
    away in the history is not carried and not listed), the newest first by when a turn last used it (core/memory_usage.py,
    with COVEY_MEMORY_LEARN on) as a turn's own choice orders them; at most LIST_CAP rows, the count is of them all.
    projects/<id>/memory.json and what an older release kept in the record; a deleted entry and the style line are not rows."""
    pid = str(record.get("id") or "") if isinstance(record, dict) else ""
    learning = memory.learning()
    legacy = (json.dumps(record.get("memory"), ensure_ascii=False, sort_keys=True, default=str)
              if isinstance(record, dict) and record.get("memory") else "")
    slot = (str(Path(state_dir)), pid) if projects.valid_id(pid) else None
    key = None
    clock = time.monotonic()
    if slot is not None:
        key = (legacy, learning, file_cache.stamp(project_memory.memory_path(state_dir, pid)),
               file_cache.stamp(project_memory.meta_path(state_dir, pid)),
               file_cache.stamp(memory_usage.path(state_dir)) if learning else None)
        kept = _memory_listings.get(slot)
        if kept is not None and kept[0] == key and 0 <= clock - kept[1] < FACTS_CACHE_SECONDS:
            return kept[2]
    live = project_memory.live(state_dir, record, style=False)
    used = memory_usage.last_used(state_dir) if learning else None
    found = [item for item in memory.items(project=live, project_id=pid, used=used)
             if item.get("layer") != memory.HISTORY]
    texts = {row["id"]: row["text"] for row in live}
    found.sort(key=lambda item: (-memory.seen(item), item["ref"]))
    rows = [(item["ref"].rpartition(":")[2], words(texts.get(item["ref"].rpartition(":")[2], item["text"]), 120)) for item in found]
    result = (tuple(rows[:LIST_CAP]), len(rows))
    if slot is not None:
        if len(_memory_listings) >= FACTS_CACHE_KEPT:
            _memory_listings.clear()
        _memory_listings[slot] = (key, clock, result)
    return result


def memory_counts(state_dir, project_id) -> tuple:
    """(rules, waiting for review) of the project's memory in use (core/memstore.py), and () when the store cannot be read. 待审核
    are the open items whose suggestion names this project."""
    try:
        found = memstore.entries(state_dir, scope="project", owner_key=project_id, kinds=("rule",))
        waiting = sum(1 for item in memstore.review_items(state_dir)
                      if isinstance(item.get("suggest"), dict) and item["suggest"].get("scope") == "project"
                      and item["suggest"].get("project_key") == project_id)
    except (OSError, ValueError, KeyError, TypeError):
        return ()
    return len(found), waiting


def memory_url(project_id="") -> str:
    """The web page's 记忆, at the project's group (``scope`` p:<id>); '' without the web page or when it cannot be read."""
    from covey.app.web import web_memory

    if not web_sync.enabled():
        try:
            return web_memory.center_url(scope=f"p:{project_id}" if project_id else "")
        except (OSError, ValueError, TypeError):
            return ""
    key, clock = str(project_id or ""), time.monotonic()
    kept = _memory_urls.get(key)
    if kept is not None and 0 <= clock - kept[0] < MEMORY_URL_SECONDS:
        return kept[1]
    try:
        url = web_memory.center_url(scope=f"p:{project_id}" if project_id else "")
    except (OSError, ValueError, TypeError):
        return ""
    if len(_memory_urls) >= MEMORY_URLS_KEPT:
        _memory_urls.clear()
    _memory_urls[key] = (clock, url)
    return url


def library_rows(state_dir, project_id) -> tuple:
    """(label, entry id) of the project's library index (core/project_library.py), the newest first, then (file name,) of the
    files in projects/<id>/library/ the index does not name (one level, no links), by name."""
    folder = projects.folder(state_dir) / project_id / "library"
    idx_stamp = file_cache.stamp(project_library.index_path(state_dir, project_id))
    dir_stamp = file_cache.stamp(folder)
    slot = (str(Path(state_dir)), str(project_id))
    key = (idx_stamp, dir_stamp)
    clock = time.monotonic()
    kept = _library_rows_cache.get(slot)
    if kept is not None and kept[0] == key and 0 <= clock - kept[1] < FACTS_CACHE_SECONDS:
        return kept[2]
    indexed = project_library.entries(state_dir, project_id)
    # A member turn's whole reply (``source`` result) is for the lead and the topics to read, one a turn: not listed on
    # the card, where it would push the owner's files out (its path is in the lead's receipt).
    rows = [(words(project_library.row_label(row), 100), row["id"]) for row in reversed(indexed) if row.get("source") != "result"]
    named = {row["ref"] for row in indexed if row["kind"] == "file"}
    names = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_file(follow_symlinks=False) and not entry.name.startswith(".") and not entry.name.endswith(".part") \
                        and entry.name not in named:
                    names.append(entry.name)
                if len(names) >= LIST_CAP:
                    break
    except OSError:
        pass
    result = (*rows, *((name,) for name in sorted(names)))[:LIST_CAP]
    settled = dir_stamp is None or (time.time() - dir_stamp[1] / 1e9) >= file_cache.DIR_SETTLE_SECONDS
    if settled:
        if len(_library_rows_cache) >= FACTS_CACHE_KEPT:
            _library_rows_cache.clear()
        _library_rows_cache[slot] = (key, clock, result)
    return result


def standing(record, members, lead_now) -> tuple:
    """(state, what waits for the owner, who asks it) of the project ``record`` whose members are ``members`` (``member_view``'s)
    and whose lead does ``lead_now`` (``lead_state``'s): 做完, 停住了 for a guard's pause and 已停止 for the owner's stop
    (core/projects.py pause_tone), else 等你 while a member or the lead asks the owner, 在做 otherwise; what waits is the asking
    member's question (its T number asks it) or the lead's."""
    from covey.app.project import dispatch_cards as dc

    waiting = next((member for member in members if member.status == WAITING), None)
    state = record.get("state")
    if state == projects.DONE:
        status = DONE
    elif state == projects.PAUSED:
        # 停住了 (and why) for a guard's pause, 已停止 for the owner's stop (core/projects.py pause_tone).
        status = {"stopped": STOPPED, "cancelled": CANCELLED}.get(projects.pause_tone(record), IDLE)
    else:
        status = WAITING if waiting or lead_now.startswith("等你") else RUNNING
    need, need_from = "", ""
    if status == WAITING:  # What waits and who asks it: a member's T number, else the lead.
        need = waiting.body.removeprefix(dc.ASK_WORDS) if waiting else lead_now.removeprefix("等你 · ")
        need_from = (waiting.label or "话题") if waiting else "负责人"
    return status, need, need_from


def checkpoint_next(found) -> str:
    """The ``next_step`` a checkpoint (``found``, core/checkpoint.py read_checkpoint's) says, on one line, at most NEXT_STEP
    characters; '' for none, the seed's (core/turn_words.py SEED_NEXT) and "无" (the web page's progress reads it the same way,
    app/web/web_collect.py checkpoint_fields)."""
    step = " ".join(str((found or {}).get("next_step") or "").split())
    if not step or step == turn_words.SEED_NEXT or re.fullmatch(r"(无|没有|暂无)[。.]?", step):
        return ""
    return step[:NEXT_STEP]


def newest_note(record) -> str:
    """The lead's newest line on the project: the last of its notes (project_note, any kind), else the ``lead_note`` an older
    record has; ''."""
    for row in reversed(record.get("notes") if isinstance(record.get("notes"), list) else []):
        text = row.get("text") if isinstance(row, dict) else None
        if isinstance(text, str) and text.strip():
            return " ".join(text.split())
    return lead_note(record)


def topic_states(members) -> dict:
    """{topic id: core/project_actions.py RUNNING, WAITING or ENDED} of ``members``: what an action's state is read from."""
    return {member.topic_id: (project_actions.WAITING if member.status == WAITING else project_actions.RUNNING
                              if member.status in (RUNNING, STUCK) else project_actions.ENDED) for member in members}


def brief_next(record, members) -> tuple:
    """(下一步, the note of the action under way) from the 项目简报 (core/project_actions.py): the first action not dropped that is
    to be done (将要做) or to be checked (待核对, said after its title), else the first one not done; the lead's line on the first
    action a member works on now (在做) is the second. ('', '') without actions."""
    actions = [action for action in project_actions.items(record) if action["state"] != project_actions.DROPPED]
    if not actions:
        return "", ""
    entries, states = project_checklist.items(record), topic_states(members)
    read = [(action, project_actions.state(action, entries, states)) for action in actions]
    doing = next((action["note"] for action, state in read if state == project_actions.DOING and action["note"]), "")
    ahead = next(((action, state) for action, state in read if state in (project_actions.NEXT, project_actions.CHECK)), None) \
        or next(((action, state) for action, state in read if state != project_actions.DONE), None)
    if ahead is None:
        return "", doing
    action, state = ahead
    return action["title"] + ("（待核对）" if state == project_actions.CHECK else ""), doing


def checklist_next(record) -> str:
    """下一步 from the 目标检查表 (core/project_checklist.py): the first item not met (open or blocked), its short title, else what it
    is to be true; '' without one."""
    item = next((item for item in project_checklist.items(record) if item["state"] not in project_checklist.MET), None)
    return (item.get("title") or item["criterion"]) if item else ""


def revisit_of(state_dir, record) -> dict:
    """The soonest 到点回来看 of the project's members (core/revisits.py records, which 话题优先 lets a member topic set):
    {at: its due time, fired: one of them is being looked at now, look: what the soonest looks at}; {} for none, and with
    COVEY_REVISIT off. Only the members that have a record are read (the folder listed once): most have none, and a project of a
    hundred members tried a hundred opens on the network disk each time its card or its web item was drawn."""
    if not revisit_records.enabled():
        return {}
    try:
        present = {name[:-len(".json")] for name in file_cache.names(Path(state_dir) / revisit_records.FOLDER)}
    except OSError:
        return {}
    found = [revisit_records.read(state_dir, topic) for topic in record.get("threads") or () if isinstance(topic, str) and topic in present]
    found = [row for row in found if row]
    pending = sorted((row for row in found if row.get("state") == revisit_records.PENDING),
                     key=lambda row: float(row.get("due_at") or 0))
    fired = any(row.get("state") == revisit_records.FIRED for row in found)
    if not pending and not fired:
        return {}
    first = pending[0] if pending else next(row for row in found if row.get("state") == revisit_records.FIRED)
    return {"at": float(first.get("due_at") or 0) if pending else 0.0, "fired": fired, "look": str(first.get("look") or "")}


def doing_words(record, members, doing, revisit, lead_now) -> str:
    """What a project at work does now (its 现在): the lead's line on the action under way (``doing``) and up to PROGRESS_RUNNING
    running members (T12 第 2/5 步：…); else the lead's own turn (``lead_now``, ``lead_state``'s), else its newest note, else what
    a pending 到点回来看 waits for, else that nothing runs."""
    parts = [doing] if doing else []
    parts += [f"{member.label or '话题'} {member.body.removeprefix('阶段：')}".strip()
              for member in members if member.status == RUNNING][:PROGRESS_RUNNING]
    if parts:
        return "，".join(parts)
    if lead_now not in ("空闲", "待命") and not lead_now.startswith("等你"):
        return f"负责人 {lead_now.removeprefix('阶段：')}"
    note = newest_note(record)
    if note:
        return note
    if revisit and not revisit.get("fired"):
        return WAITS_OUTSIDE + (f"：{revisit['look']}" if revisit.get("look") else "")
    return NOTHING_RUNS


def progress_line(state_dir, record, now, members=None, stand=None, lead_now=None) -> dict:
    """进度一行 of the project ``record`` (docs/projects.md 进度一行), read from the records now, no model writing it: {state, lead,
    text, next, revisit_at, revisit, revisit_fired}. ``state``: the core/look.py STATES key it is drawn in (等你, 停住了 for a guard's
    pause, the owner's stop or a member that stopped, 可能卡住, 在做); ``lead`` 要你定, 原因 or 现在 (PROGRESS_LEADS) and ``text``
    what follows it: what waits (and who asks it), why it stopped, what it does now (``doing_words``); ``next`` its next step:
    the 项目简报's next action (``brief_next``), else the 目标检查表's next item not met (``checklist_next``), else the next step the
    checkpoint of the running member ``text`` names says (``checkpoint_next``), else ''; ``revisit_at`` the soonest 到点回来看 of
    its members (epoch seconds, 0 for none), ``revisit`` that time as the 看板 says it, ``revisit_fired`` one is being looked at.
    ``members`` (``member_view``'s), ``stand`` (``standing``'s) and ``lead_now`` (``lead_state``'s) when the caller read them
    already.
    {} with 话题优先 off (core/topic_first.py), and for a project done, folded away or no longer one."""
    if not topic_first.enabled() or not isinstance(record, dict):
        return {}
    if projects.state_of(record) not in (projects.ACTIVE, projects.PAUSED) or projects.folded(record):
        return {}
    if members is None:
        topics = [topic for topic in (record.get("threads") or ()) if isinstance(topic, str)][:MEMBER_CAP]
        members = tuple(member_view(state_dir, topic, now) for topic in topics)
    if lead_now is None:
        lead_now = lead_state(state_dir, record, now, newest_job(state_dir, record.get("lead_topic_id") or ""))
    status, need, need_from = stand or standing(record, members, lead_now)
    revisit = revisit_of(state_dir, record)
    step, doing = brief_next(record, members)
    stopped = next((member for member in members if member.status == STOPPED), None)
    stuck = next((member for member in members if member.status == STUCK), None)
    named = None  # The running member ``text`` names first, whose checkpoint says the next step when nothing else does.
    if status == WAITING:
        state, text = WAITING, need + (f"（{need_from}）" if need_from else "")
    elif status == STOPPED:
        state, text = STOPPED, projects.stop_reason(record) or look.word(STOPPED)
    elif status == CANCELLED:
        state, text = CANCELLED, OWNER_STOPPED
    elif stopped is not None:
        state, text = STOPPED, f"{stopped.label or '话题'} {stopped.body}".strip()
    elif stuck is not None:
        state, text = STUCK, f"{stuck.label or '话题'} 可能卡住了" + (f"：{stuck.body.removeprefix('阶段：')}" if stuck.body else "")
        named = stuck
    else:
        state, text = RUNNING, doing_words(record, members, doing, revisit, lead_now)
        named = next((member for member in members if member.status == RUNNING), None)
    if not step:
        step = checklist_next(record)
    if not step and named is not None:
        job = newest_job(state_dir, named.topic_id) or {}
        step = checkpoint_next(current_checkpoint(job))  # The 本机实时通道's copy while it runs, else the file.

    def owned(words):  # As the card says the owner's words: titles for memory short codes (core/memory_words.py).
        return words_of(memory_words.for_chat(words, state_dir, record.get("chat_id"), url=""))
    when = quiet_hours.clock_words(revisit["at"], now) if revisit.get("at") else ""  # As the 看板's Covey 定时回看 rows say it.
    return {"state": state, "lead": PROGRESS_LEADS.get(state, "现在"), "text": clip(owned(text), PROGRESS_TEXT),
            "next": clip(owned(step), PROGRESS_NEXT), "revisit_at": revisit.get("at") or 0.0, "revisit": when,
            "revisit_fired": bool(revisit.get("fired"))}


def words_of(text) -> str:
    return " ".join(str(text or "").split())


def clip(text, limit) -> str:
    text = words_of(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def progress_sentence(progress) -> str:
    """进度一行 as one sentence, for the butler's snapshot and projects_list: "现在：…；下一步：…；Covey 将于 23:40 自动回看";
    '' for none (cards/project_card.py progress_lines draws it on the cards)."""
    head, tail = progress_lines(progress)
    return "；".join(part for part in (head, *tail) if part)


def facts(state_dir, record, now, titles=None, links=None, avatar="") -> Project:
    """What the card of ``record`` says now. ``links``: {"need": url of the question card, "threads": {topic id: url}};
    ``avatar``: the image key of the lead's picture (app/project/project_cards.py had it uploaded), '' for its name alone."""
    from covey.app.project import dispatch_cards as dc

    links = links or {}
    pid, lead = str(record.get("id") or ""), str(record.get("lead_topic_id") or "")
    topics = [topic for topic in (record.get("threads") or ()) if isinstance(topic, str)][:MEMBER_CAP]
    members = tuple(member_view(state_dir, topic, now, (links.get("threads") or {}).get(topic, ""), titles)
                    for topic in topics)
    lead_job = newest_job(state_dir, lead)  # Read once: the box, the lead's line, the state and 进度一行 all say it.
    lead_now = lead_state(state_dir, record, now, lead_job)
    stand = standing(record, members, lead_now)
    status, need, need_from = stand

    def owned(words):  # The card's words as the owner reads them: titles for memory short codes (core/memory_words.py).
        return memory_words.for_chat(words, state_dir, record.get("chat_id"), url="")
    began = float(record.get("created_at") or now)
    end = now if status != DONE else float(record.get("updated_at") or now)
    elapsed = dc.quantize(max(0.0, end - began))
    used = record.get("tokens_used")
    tokens = tile_count(used) if type(used) is int and used > 0 else ""
    # The box is the lead's own: its newest job, else (no job yet, or 换配置 bound it anew since) what its topic.json binds it
    # to (not a member's, which has its own Harness: the card lists it in its fold).
    job, bound = lead_job, file_cache.read_object_cached(topic_file(Path(state_dir), lead), copy_result=False)
    if job is None or rebound(bound, job):
        job = bound
    harness = harness_of(state_dir, lead, job)
    model = str(job.get("model") or "").rsplit(" · ", 1)[-1]
    effort = str(job.get("effort") or "").strip()
    inputs = tuple(part for part in ((titles or {}).get(harness, harness), model,
                                     f"{answer_card.BUDGET_WORD} {effort}" if effort else "") if part)
    parts = [answer_card.figure("开始", clock(began)), answer_card.figure("已运行" if status != DONE else "用时", elapsed)]
    if tokens:
        parts.append(answer_card.figure("token", tokens))
    ask = record.get("ask") if isinstance(record.get("ask"), dict) else {}
    counts = memory_counts(state_dir, pid)
    listed = ((), 0) if counts else memory_listing(state_dir, record)
    return Project(project_id=pid, lead_topic=lead, name=str(record.get("name") or ""), status=status,
                   reason=projects.stop_reason(record), need=owned(need), need_url=str(links.get("need") or ""), need_from=need_from,
                   members=members, avatar=str(avatar or ""),
                   elapsed=elapsed, tokens=tokens,
                   lead_state=projects.reason_words(record) or lead_now, lead_note=owned(lead_note(record)),
                   lead_running=record.get("state") == projects.ACTIVE and lead_running(state_dir, record, now),
                   triage=triage_lines(record), joins=join_lines(state_dir, record), memory=listed[0], memory_total=listed[1],
                   memory_counts=counts, memory_url=memory_url(pid), library=library_rows(state_dir, pid),
                   library_confirm=lib_confirm(record),
                   inputs=inputs, outputs=tuple(answer_card.output_lines(parts, answer_card.RUNNING_LINES)),
                   ask_text=str(ask.get("text") or ""), ask_at=str(ask.get("at") or ""), ask_url=str(ask.get("url") or ""),
                   origin_note=origin_words((record.get("origin") or {}).get("note") if isinstance(record.get("origin"), dict) else ""),
                   progress=progress_line(state_dir, record, now, members, stand, lead_now) or None)


def lib_confirm(record) -> str:
    """The name of the library row waiting for the owner's 确认删除 (``lib_confirm`` in the record, set by a click on its 删除), '' for none."""
    found = record.get("lib_confirm")
    return str(found.get("name") or "") if isinstance(found, dict) else ""


def origin_words(note) -> str:
    """The origin line of the card as the owner reads it today: a record written by an older release holds the older
    wording (由快事升级……), which is shown as the new one; the record itself is not rewritten."""
    note = str(note or "")
    if note.startswith("由快事升级（你说了"):
        return "由管家转成专项"
    rounds = re.fullmatch(r"由快事升级（来回第 (\d+) 轮）", note)
    return f"来回 {rounds.group(1)} 轮后转成专项" if rounds else note
