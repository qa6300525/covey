"""目标检查表 (docs/projects.md 目标检查表, COVEY_COLLAB=1): a project's done-when as a few items its lead keeps, and the
协作 gaps it has not dealt with yet, as plain functions of the project record and its inbox. Standard library and core only.

- An item (``items``) is {id, criterion, topic, needs, evidence, gap, state, at, job, title, waiting_on, done_at, topics,
  waiting_since, stage}:
  what is to be true (``criterion``), the member topic that delivers it (``topic``, a topic id; '' before one is named), the
  items it waits on (``needs``, their ids), where the proof is (``evidence``: a commit, a path, the check a topic's checkpoint
  said), what is still missing and who does it next (``gap``), and its state (``STATES``): ``open`` not met yet, ``done`` met,
  with its evidence, ``blocked`` held up (by ``needs`` or what ``gap`` says), ``dropped`` the owner let it go (``gap`` says
  why; an item turned dropped names in its ``evidence`` the owner's word for it, ``msg:<his message id>`` or
  ``ask:<a question he answered>``, which the lead's tool checks when ``bases`` is given; one dropped before is left as it is).
  Ids are ``c1``, ``c2`` … in the order written and never given again; MAX_ITEMS of them not met at most, MAX_TOTAL in all
  (past it ``apply`` moves the oldest done ones out to the archive: see below).
  ``title``: the short name the web page calls the item by, kept to TITLE characters; a new item the lead's tool writes must
  have one (``apply``'s ``titled``), SHORT characters at most (a longer one is taken, and the tool says to cut it:
  ``long_titles``); an item from before without one reads as before, and the pack marks it for the lead to give it one
  (app/project_lead.py checklist_block, ``untitled``). Optional: ``waiting_on`` ``owner`` when the next step is the owner's
  ('' when the lead says it is not, writing ``none`` or ''; None when it never said: the gap's words are read then, ``owners``);
  ``done_at``, written by ``apply`` when the item turns done and cleared when it turns back; ``topics``, the other topics
  (TOPICS at most) that took part in it beside ``topic`` (``topics_of`` is all of them); ``waiting_since``, written by ``apply``
  when its next step turns the owner's (``owners``) and kept while it stays so, cleared once it is not; ``stage`` ``deployed``
  while the work is live but not yet checked on the live service (``STAGE_WORDS``), cleared when the item turns done or dropped.
- The record keeps them in ``checklist``: {items, closed, next, at, job, archived, archiving}. ``closed`` is the 协作 gaps the
  lead dealt with (gap id -> {how, at, job}). Only the lead's tool writes it (app/project_tools.py project_checklist), under the
  record's lock (core/projects.py update), and ``apply`` is that change: it checks everything before it edits, so a refusal
  writes nothing.
- The archive (``ARCHIVE_FILE`` beside the record): a long project's checklist would reach MAX_TOTAL and refuse every new
  item. ``apply`` makes room instead: the oldest items done (by when they were done) that no item not met waits on and the
  call does not touch leave the record, counted in ``archived`` and held in ``archiving`` until ``flush_archive`` (after the
  record's write, out of its lock, under the archive's own lock) appends them to the file, never cut. Only ``done`` ones
  go: a ``dropped`` one stays, what the owner let go is named when the project finishes. Their ids are not given again;
  ``archived`` reads them back as ids (done when they went), so a ``needs`` that names one still reads it as met.
- A gap is a ``collab_gap`` receipt of the project's inbox (core/collab.py RECEIPT_GAP: what an integrator's continuation
  could not close). It stays open until the lead closes it with how (``gaps``), read or not: its id comes from the
  receipt's (``gap_id``).
- ``unmet``: the items not met (open, blocked) and the gaps not closed, what project_finish refuses on; ``conflicts``: an
  item marked met while one it waits on is not.

Not a project manager: no dates, no people but topics, no history but what the record keeps."""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from covey.core import collab, lead_only, projects
from covey.core.locks import resource_lock

FIELD = "checklist"
OPEN, DONE, BLOCKED, DROPPED = "open", "done", "blocked", "dropped"
STATES = (OPEN, DONE, BLOCKED, DROPPED)
MET = frozenset({DONE, DROPPED})  # What project_finish lets through; ``dropped`` only because the owner let it go.
STATE_WORDS = {OPEN: "没满足", DONE: "满足", BLOCKED: "卡住", DROPPED: "不做了"}
MAX_ITEMS = 20  # Items not met (open, blocked) at once: the met ones do not count against it.
MAX_TOTAL = 300  # Items in all, met or not: past it the oldest done ones move out to the archive.
TEXT = 200  # Characters of a criterion, an evidence, a gap.
HOW = 120  # Characters of how a gap was dealt with.
NEEDS = 6  # Items one item may wait on.
CLOSED_KEPT = 100  # Closed gaps the record remembers.
TITLE = 24  # Characters of a short title the record keeps.
SHORT = 14  # Characters a short title is to keep to (T1003): the lead is told to cut a longer one.
TOPICS = 6  # Topics besides ``topic`` that took part in one item.
OWNER = "owner"
WAITING_ON = (OWNER, "")  # What ``waiting_on`` may be: the owner does the next step, or not (None: the lead never said).
# What the lead may write for it: ``none`` is kept as "" (the web page and older releases read that), and "" itself as
# before. The tool says ``none`` (core/butler_tool_specs.py): Gemini refuses an empty enum value (T839).
WAITING_WRITTEN = {OWNER: OWNER, "none": "", "": ""}
# ``stage``: ``deployed`` says the item's work is merged and live but still waits for a check on the live service (已上线待验真),
# so the item stays not met; ``none`` (or "") clears it, and turning done or dropped clears it too. Kept only when set, so an
# older item and an older release read the same.
STAGE_DEPLOYED = "deployed"
STAGES = (STAGE_DEPLOYED, "")
STAGE_WRITTEN = {STAGE_DEPLOYED: STAGE_DEPLOYED, "none": "", "": ""}
STAGE_WORDS = {STAGE_DEPLOYED: "已上线待验真"}
OWNER_GAP = re.compile(r"(只差|等|要|需要)主人")
DONE_COL, DOING_COL, NEXT_COL, OWNER_COL = "done", "doing", "next", "owner"  # ``column``: 做完, 正在做, 将要做, 等你.
ITEM_ID = re.compile(r"c([1-9][0-9]{0,3})")
GAP_ID = re.compile(r"g[0-9a-f]{6}")
GAP_KIND = collab.RECEIPT_GAP
BASIS = re.compile(r"(?<![0-9A-Za-z_])((?:msg|ask):[0-9A-Za-z_\-]{4,128})")
NO_BASIS = ("{item} 标 dropped 要带主人的依据：evidence 写 msg:<消息 id>（主人在专项里说的话，状态包“主人在专项里说过的话”里的）"
            "或 ask:<问题 token>（主人本人答过的题，Bridge 写在他的回答后面）；没有依据就用 project_ask 问主人哪些不做了，不要自己定")


def clean(text, limit=TEXT) -> str:
    return " ".join(str(text or "").split())[:limit]


def _field(record) -> dict:
    found = record.get(FIELD) if isinstance(record, dict) else None
    return found if isinstance(found, dict) else {}


def _item(row) -> dict | None:
    """``row`` as an item, None for one that is not (no id of ours, no criterion)."""
    if not isinstance(row, dict) or not ITEM_ID.fullmatch(str(row.get("id") or "")) or not clean(row.get("criterion")):
        return None
    needs = [need for need in row.get("needs") or () if isinstance(need, str) and ITEM_ID.fullmatch(need)]
    at, done_at, since = row.get("at"), row.get("done_at"), row.get("waiting_since")
    return {"id": row["id"], "criterion": clean(row.get("criterion")), "topic": clean(row.get("topic"), 64),
            "needs": needs[:NEEDS], "evidence": clean(row.get("evidence")), "gap": clean(row.get("gap")),
            "state": row.get("state") if row.get("state") in STATES else OPEN,
            "at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0, "job": clean(row.get("job"), 120),
            "title": clean(row.get("title"), TITLE),
            "waiting_on": row["waiting_on"] if row.get("waiting_on") in WAITING_ON else None,
            "done_at": done_at if isinstance(done_at, (int, float)) and not isinstance(done_at, bool) else 0,
            "topics": list(dict.fromkeys(topic for topic in (clean(each, 64) for each in row.get("topics") or ()
                                                              if isinstance(each, str)) if topic))[:TOPICS],
            "waiting_since": since if isinstance(since, (int, float)) and not isinstance(since, bool) else 0,
            "stage": row["stage"] if row.get("stage") in STAGES else ""}


NO_TITLE = f"新加的条目要写 title（不超过 {SHORT} 字的短标题，网页上就用它叫这一条）"
ASK_LINE = lead_only.CHECKLIST_DROP
PAUSE_REF = "ask:pause-"


def ask_line(question) -> str:
    """The line after the owner's own answer to a lead's question (``question``, its record: origin ``project_ask``, his
    ``answer_by``) that names it as the ground of a drop (``BASIS``); '' for any other."""
    if not isinstance(question, dict):
        return ""
    by = question.get("answer_by") if isinstance(question.get("answer_by"), dict) else {}
    token = str(question.get("token") or "")
    if question.get("origin") != "project_ask" or by.get("party") != "owner" or not BASIS.fullmatch("ask:" + token):
        return ""
    return ASK_LINE.format(token=token)


def pause_ref(ask) -> str:
    at = ask.get("at") if isinstance(ask, dict) else None
    return f"{PAUSE_REF}{int(at)}" if isinstance(at, (int, float)) and not isinstance(at, bool) and at > 0 else ""


def bases_of(text) -> list:
    """The owner's words ``text`` (an item's ``evidence``) names as the ground of a drop (``BASIS``), each once, in order."""
    return list(dict.fromkeys(BASIS.findall(str(text or ""))))


def stored(item) -> dict:
    """``item`` as the record keeps it: the optional fields only when they say something (a record stays as before for an
    item that has none; an older release reads it the same)."""
    return {key: value for key, value in item.items()
            if not (key in ("title", "topics", "done_at", "waiting_since", "stage") and not value
                    or key == "waiting_on" and value is None)}


def items(record) -> list:
    """The record's items, each well formed, in the order they were written; [] when the lead has written none."""
    rows = _field(record).get("items")
    return [item for item in map(_item, rows if isinstance(rows, list) else ()) if item is not None]


def untitled(entries) -> list:
    """The ids of the items among ``entries`` (``items``) with no short title, in order: the pack asks the lead to give each
    one the next time it edits the checklist (an item from before titles were asked for has none)."""
    return [item["id"] for item in entries if not item["title"]]


def long_titles(entries, ids=None) -> list:
    """The ids of the items among ``entries`` (``items``; only those in ``ids`` when given) whose short title is longer than
    SHORT characters, in order: taken, and the tool asks the lead to cut each."""
    return [item["id"] for item in entries if len(item["title"]) > SHORT and (ids is None or item["id"] in ids)]


def topics_of(item) -> list:
    """The topics of ``item``, each once: its ``topic`` first (the main one), then ``topics`` (those that took part)."""
    return list(dict.fromkeys(topic for topic in (item["topic"], *item["topics"]) if topic))


def kept(record) -> bool:
    """Whether the lead keeps a checklist for ``record``'s project (one item at least)."""
    return bool(items(record))


def closed(record) -> dict:
    """Gap id -> {how, at, job} of the 协作 gaps the lead dealt with."""
    found = _field(record).get("closed")
    return {key: value for key, value in found.items() if GAP_ID.fullmatch(str(key)) and isinstance(value, dict)} \
        if isinstance(found, dict) else {}


def gap_id(receipt_id) -> str:
    """The id a ``collab_gap`` receipt goes by: 'g' and six hex digits of its receipt id."""
    return "g" + hashlib.sha1(str(receipt_id).encode()).hexdigest()[:6]


def gaps(record, receipts) -> list:
    """The 协作 gaps not dealt with: of ``receipts`` (every receipt of the inbox, read or not, oldest first) the
    ``collab_gap`` ones the lead has not closed, as {id, receipt, thread, text, at}."""
    done = closed(record)
    found = []
    for item in receipts:
        if not isinstance(item, dict) or item.get("kind") != GAP_KIND or not item.get("id"):
            continue
        gap = gap_id(item["id"])
        if gap not in done and all(row["id"] != gap for row in found):
            found.append({"id": gap, "receipt": str(item["id"]), "thread": str(item.get("thread") or ""),
                          "text": clean(item.get("text"), 500), "at": float(item.get("at") or 0)})
    return found


COLD_IDLE_SECONDS = 48 * 3600  # Ended topics off the unmet checklist fold away after 48h of inactivity.


def active_topics(record) -> set[str]:
    """Topic ids attached to any unmet checklist item of ``record``."""
    return {topic for item in items(record) if item["state"] not in MET for topic in topics_of(item)}


def is_cold_member(
    record,
    topic_id: str,
    *,
    last_at: float = 0.0,
    live: bool = False,
    unseen: bool = False,
    now: float | None = None,
    idle_seconds: float = COLD_IDLE_SECONDS,
) -> bool:
    """Whether ``topic_id`` in ``record`` is inactive, off the unmet checklist, and idle past ``idle_seconds``."""
    if live or unseen or not topic_id:
        return False
    if topic_id in active_topics(record):
        return False
    joined_map = record.get("joined") if isinstance(record, dict) else None
    joined_ts = 0.0
    if isinstance(joined_map, dict) and isinstance(joined_map.get(topic_id), (int, float)):
        joined_ts = float(joined_map[topic_id])
    anchor = max(float(last_at or 0.0), joined_ts)
    if anchor <= 0:
        return False
    ts = time.time() if now is None else float(now)
    return (ts - anchor) >= idle_seconds


def unmet(record, receipts) -> tuple:
    """(the items not met, the gaps not closed): what keeps ``record``'s project from being finished."""
    return [item for item in items(record) if item["state"] not in MET], gaps(record, receipts)


def owners(item) -> tuple:
    """(whether the next step of ``item`` is the owner's, whether that is read off its gap's words: the lead wrote no
    ``waiting_on``). An item met is nobody's."""
    if item["state"] in MET:
        return False, False
    if item["waiting_on"] is not None:
        return item["waiting_on"] == OWNER, False
    guessed = bool(OWNER_GAP.search(item["gap"]))
    return guessed, guessed


def column(item, by_id) -> str:
    """Where the 进度表 puts ``item`` (``by_id``: the checklist's items by id): met (done, dropped) 做完; the owner's next
    step (``owners``) 等你; waiting on an item not met, or blocked, 将要做; a topic on it (``topics_of``) 正在做; else 将要做."""
    if item["state"] in MET:
        return DONE_COL
    if owners(item)[0]:
        return OWNER_COL
    if any(need in by_id and by_id[need]["state"] not in MET for need in item["needs"] if need != item["id"]):
        return NEXT_COL
    if item["state"] == BLOCKED:
        return NEXT_COL
    return DOING_COL if topics_of(item) else NEXT_COL


def columns(record) -> dict:
    """How many items of ``record``'s checklist each ``column`` has, and ``total``; every count 0 without a checklist."""
    entries = items(record)
    by_id = {item["id"]: item for item in entries}
    counts = dict.fromkeys((DONE_COL, DOING_COL, NEXT_COL, OWNER_COL), 0)
    for item in entries:
        counts[column(item, by_id)] += 1
    return {**counts, "total": len(entries)}


def rev(entries) -> dict:
    """Item id -> the ids of the items (of ``entries``, ``items``) that wait on it, in the order written."""
    found = {item["id"]: [] for item in entries}
    for item in entries:
        for need in item["needs"]:
            if need in found and need != item["id"]:
                found[need].append(item["id"])
    return found


def unlocks(entries, mine) -> list:
    """For each item not met that waits on any of ``mine`` (ids) directly: (its id, the ids it still waits on besides ``mine``);
    [] when it waits on nothing else (it can begin once ``mine`` is met). Only the next step, not what lies further on."""
    by_id = {item["id"]: item for item in entries}
    after = rev(entries)
    found = []
    for item_id in dict.fromkeys(x for each in mine for x in after.get(each, ())):
        if item_id in mine or by_id[item_id]["state"] in MET:
            continue
        found.append((item_id, [need for need in by_id[item_id]["needs"]
                                if need in by_id and need not in mine and by_id[need]["state"] not in MET and need != item_id]))
    return found


def conflicts(record) -> list:
    """(item, the ids of what it waits on that is not met) for each item marked met while something it needs is not."""
    by_id = {item["id"]: item for item in items(record)}
    found = []
    for item in by_id.values():
        if item["state"] not in MET:
            continue
        waiting = [need for need in item["needs"] if need in by_id and by_id[need]["state"] not in MET]
        if waiting:
            found.append((item, waiting))
    return found


def _number(item_id) -> int:
    found = ITEM_ID.fullmatch(str(item_id or ""))
    return int(found.group(1)) if found else 0


def archived_count(record) -> int:
    """How many items ``apply`` moved out to the archive in all (the record's ``archived``); 0 for a record that moved none."""
    count = _field(record).get("archived")
    return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0


def archived(record) -> frozenset:
    """The ids of the items ``apply`` moved out to the archive (all done when they went): given out before (below ``next``) and
    not in the record now. Empty for a record that archived none, so a record from before reads as it did."""
    if not archived_count(record):
        return frozenset()
    present = {item["id"] for item in items(record)}
    return frozenset(f"c{number}" for number in range(1, _number(_field(record).get("next"))) if f"c{number}" not in present)


def _room(by_id, order, wanted, keep) -> list:
    """The ids of the ``wanted`` items to move out to the archive, oldest done first (when it was done, else last written;
    then the order written): done (a dropped one stays in sight), not in ``keep`` (what the call touched), and waited on by no
    item not met. Fewer when there are not that many."""
    waited = {need for item_id in order if by_id[item_id]["state"] not in MET for need in by_id[item_id]["needs"]}
    spare = [item_id for item_id in order if by_id[item_id]["state"] == DONE and item_id not in keep and item_id not in waited]
    spare.sort(key=lambda item_id: (by_id[item_id]["done_at"] or by_id[item_id]["at"], _number(item_id)))
    return spare[:wanted]


def apply(record, rows=(), close=(), *, receipts=(), job="", now=None, bases=None, titled=False) -> list:
    """Edit ``record`` in place (core/projects.py update's ``change``): ``rows`` are items to add (no ``id``: a
    ``criterion`` at least) or to change (an ``id`` of one there: the keys given replace those it has; ``topic`` already a
    topic id or ''), ``close`` the gaps dealt with ({gap, how}; ``receipts`` the inbox, to know the open ones). Everything is
    checked first: ValueError says what does not fit and nothing is changed. The ids of the items added or changed and of the
    gaps closed, in order. Past MAX_TOTAL in all, the oldest done items no item not met waits on make room (``_room``): they go
    to ``archiving`` for ``flush_archive``, and a refusal only when there are not enough of them."""
    stamp = time.time() if now is None else now
    current = items(record)
    before = {item["id"]: item["state"] for item in current}
    prior = {item["id"]: item for item in current}
    by_id = {item["id"]: dict(item) for item in current}
    order = [item["id"] for item in current]
    field = _field(record)
    gone = archived(record)
    number = max(0, _number(field.get("next")) - 1, *(_number(item_id) for item_id in order))
    touched, problems = [], []
    for row in rows:
        if not isinstance(row, dict):
            problems.append("每一条要是一个对象")
            continue
        item_id = clean(row.get("id"), 8)
        if item_id:
            if item_id not in by_id:
                problems.append(f"没有条目 {item_id}（状态包“目标检查表”里每行开头的是 id）")
                continue
            item = by_id[item_id]
        else:
            if not clean(row.get("criterion")):
                problems.append("新加的条目要写 criterion（完成标准）")
                continue
            if titled and not clean(row.get("title"), TITLE):
                problems.append(NO_TITLE)
                continue
            number += 1
            item_id = f"c{number}"
            item = by_id[item_id] = {"id": item_id, "criterion": "", "topic": "", "needs": [], "evidence": "", "gap": "",
                                     "state": OPEN, "at": stamp, "job": clean(job, 120), "title": "", "waiting_on": None,
                                     "done_at": 0, "topics": [], "waiting_since": 0, "stage": ""}
            order.append(item_id)
        for key in ("criterion", "evidence", "gap"):
            if key in row:
                item[key] = clean(row.get(key))
        if "title" in row:
            if titled and not clean(row.get("title"), TITLE):
                problems.append(f"{item_id} 的 title 不能清空（不超过 {SHORT} 字的短标题）")
                continue
            item["title"] = clean(row.get("title"), TITLE)
        if "waiting_on" in row:
            written = row.get("waiting_on") if row.get("waiting_on") is not None else ""
            waiting = WAITING_WRITTEN.get(written) if isinstance(written, str) else None
            if waiting is None:
                problems.append(f"{item_id} 的 waiting_on 要是 owner（下一步在主人手上）或 none（不在主人手上）")
                continue
            item["waiting_on"] = waiting
        if "stage" in row:
            written = row.get("stage") if row.get("stage") is not None else ""
            stage = STAGE_WRITTEN.get(written) if isinstance(written, str) else None
            if stage is None:
                problems.append(f"{item_id} 的 stage 要是 deployed（已上线待验真）或 none（取消标记）")
                continue
            item["stage"] = stage
        if "topic" in row:
            item["topic"] = clean(row.get("topic"), 64)
        if "topics" in row:
            given = row.get("topics") if isinstance(row.get("topics"), list) else [row.get("topics")] if row.get("topics") else []
            item["topics"] = list(dict.fromkeys(clean(each, 64) for each in given if clean(each, 64)))
        if "needs" in row:
            given = row.get("needs") if isinstance(row.get("needs"), list) else [row.get("needs")] if row.get("needs") else []
            item["needs"] = list(dict.fromkeys(clean(need, 8) for need in given if clean(need, 8)))
        if "state" in row:
            if row.get("state") not in STATES:
                problems.append(f"{item_id} 的 state 要是 " + "、".join(STATES) + " 之一")
                continue
            item["state"] = row["state"]
        item["at"], item["job"] = stamp, clean(job, 120) or item.get("job", "")
        touched.append(item_id)
    for item_id in dict.fromkeys(touched):
        item = by_id[item_id]
        if not item["criterion"]:
            problems.append(f"{item_id} 的 criterion 不能为空")
        if len(item["needs"]) > NEEDS:
            problems.append(f"{item_id} 最多依赖 {NEEDS} 条")
        if len(item["topics"]) > TOPICS:
            problems.append(f"{item_id} 的 topics 最多 {TOPICS} 个（主要的那个写在 topic）")
        for need in item["needs"]:
            if need == item_id:
                problems.append(f"{item_id} 不能依赖自己")
            elif need not in by_id and need not in gone:
                problems.append(f"{item_id} 依赖的 {need} 不在检查表里")
        if item["state"] == DONE and not item["evidence"]:
            problems.append(f"{item_id} 标 done 要写 evidence（证据在哪：提交号、产物路径、检查点里的自检）")
        if item["state"] == BLOCKED and not (item["needs"] or item["gap"]):
            problems.append(f"{item_id} 标 blocked 要写卡在哪（needs 或 gap）")
        if item["state"] == DROPPED and not item["gap"]:
            problems.append(f"{item_id} 标 dropped 要在 gap 里写为什么不做了（主人怎么说的）")
        if (item["state"] == DROPPED and bases is not None and before.get(item_id) != DROPPED
                and not any(ref in bases for ref in bases_of(item["evidence"]))):
            problems.append(NO_BASIS.format(item=item_id))
        if item["waiting_on"] == OWNER and item["state"] not in MET and not item["gap"]:
            problems.append(f"{item_id} 写了 waiting_on=owner，要在 gap 里写要主人做什么")
        # 已上线待验真 only means something while the item is not met: done or dropped ends it.
        if item["state"] in MET:
            item["stage"] = ""
        if item["state"] == DONE:
            if before.get(item_id) != DONE:
                item["done_at"] = stamp
        else:
            item["done_at"] = 0
        was = prior.get(item_id)
        if owners(item)[0]:
            if not item["waiting_since"]:
                item["waiting_since"] = (was["at"] or stamp) if was is not None and owners(was)[0] else stamp
        else:
            item["waiting_since"] = 0
    unmet_count = sum(1 for item_id in order if by_id[item_id]["state"] not in MET)
    if unmet_count > MAX_ITEMS:
        problems.append(f"目标检查表没满足的条目最多 {MAX_ITEMS} 条，这次会有 {unmet_count} 条：合并几条再加，或先核对证据把做完的标 done")
    # Past MAX_TOTAL the oldest done make room (the archive, ``flush_archive``): a long project is not turned back for its history.
    leaving = _room(by_id, order, len(order) - MAX_TOTAL, set(touched)) if len(order) > MAX_TOTAL else []
    if len(order) - len(leaving) > MAX_TOTAL:
        problems.append(f"目标检查表连满足的一共最多 {MAX_TOTAL} 条，这次会有 {len(order)} 条，做完了又没被等着的旧条目只能挪走 "
                        f"{len(leaving)} 条：合并几条再加")
    open_gaps = {gap["id"] for gap in gaps(record, receipts)}
    shut = []
    for row in close:
        row = row if isinstance(row, dict) else {"gap": row}
        gap, how = clean(row.get("gap"), 8), clean(row.get("how"), HOW)
        if gap not in open_gaps:
            problems.append(f"没有没处理的缺口 {gap or '（空）'}（状态包“没处理的协作缺口”里每行开头的是 id）")
        elif not how:
            problems.append(f"关掉缺口 {gap} 要写 how（怎么处理的：谁补了、证据在哪，或主人说不用补）")
        else:
            shut.append((gap, how))
    if problems:
        raise ValueError("；".join(dict.fromkeys(problems)))
    done = closed(record)
    for gap, how in shut:
        done[gap] = {"how": how, "at": stamp, "job": clean(job, 120)}
    pending = [row for row in field.get("archiving") or () if isinstance(row, dict)]
    pending += [{**stored(by_id[item_id]), "archived_at": stamp} for item_id in leaving]
    count = archived_count(record) + len(leaving)
    record[FIELD] = {"items": [stored(by_id[item_id]) for item_id in order if item_id not in leaving],
                     "closed": dict(sorted(done.items(), key=lambda pair: pair[1].get("at") or 0)[-CLOSED_KEPT:]),
                     "next": f"c{number + 1}", "at": stamp, "job": clean(job, 120),
                     **({"archived": count} if count else {}), **({"archiving": pending} if pending else {})}
    return [*dict.fromkeys(touched), *(gap for gap, _ in shut)]


# The archive ----------------------------------------------------------------------------------------------------------

ARCHIVE_FILE = "checklist-archive.jsonl"  # projects/<id>/checklist-archive.jsonl, beside the record: an item a line, as it went.
# The archive file's own lock (this process's threads: the lead's tool calls run each in a thread of the Bridge): two flushes
# of one project appending at once could interleave their lines on a network disk. Never held with the record's lock.
ARCHIVE_LOCK = "checklist-archive"


def archive_path(state_dir, project_id) -> Path:
    if not projects.valid_id(project_id):
        raise ValueError(f"project id {project_id!r} is not 6 to 32 of 0-9a-z")
    return projects.folder(state_dir) / project_id / ARCHIVE_FILE


def flush_archive(state_dir, project_id, record) -> list:
    """Append the items ``apply`` moved out of ``record`` (its ``archiving``, the record as just written) to the project's
    archive, then take them out of ``archiving`` (the Bridge's bookkeeping: the project's time does not move); the ids
    appended, [] when none waited. Out of the record's lock (core/projects.py update does no I/O in a change), so a crash
    between the append and the write that takes them out leaves them waiting and the next call appends them again (a reader
    keeps the last line of an id; two calls at once may both append the same waiting ones, the same way). The append is
    under ARCHIVE_LOCK, let go before the record is written. OSError when the file cannot be written: they wait in the record
    for the next call."""
    rows = [row for row in _field(record).get("archiving") or () if isinstance(row, dict)]
    if not rows:
        return []
    path = archive_path(state_dir, project_id)
    with resource_lock(ARCHIVE_LOCK, str(path)):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as stream:
            stream.write("".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows))
    written = {str(row.get("id") or "") for row in rows}

    def change(data):
        field = _field(data)
        if not field.get("archiving"):
            return
        left = [row for row in field["archiving"] if isinstance(row, dict) and str(row.get("id") or "") not in written]
        data[FIELD] = {key: value for key, value in field.items() if key != "archiving"} | ({"archiving": left} if left else {})
    projects.update(state_dir, project_id, change, touch=False)
    return [str(row.get("id") or "") for row in rows]
