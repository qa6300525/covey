#!/usr/bin/env python3
"""Three numbers of how the work lands with the owner, per window of days, to compare before and after a change of how
topics and projects' leads work (话题优先, COVEY_TOPIC_FIRST, docs/projects.md 话题优先): 一次收下率, 改主意比例, 主动问进度.

    python3 -B scripts/owner_metrics.py --state "$STATE_DIR" [--window 2026-11-23:2026-11-29 ...] [--json]
    ssh <host> python3 - --state <state> --window ... < scripts/owner_metrics.py     # another machine, read only

A window is ``SINCE:UNTIL`` (local dates, both days in); without one, the last 7 days up to today. Per window:

- 一次收下率: 说做完 is a topic's turn that ended done and says it is (``claim_of``: its checkpoint marks each of the topic's
  完成标准 满足, or it waits on no question and has a ``delivery``), or a lead's project_finish (a ``finish`` note of the
  project's record). The butler's and the leads' own turns are none, nor a 代答 topic's. One is 没收下 when, within
  FOLLOW_DAYS after it and before the next 说做完 of the same place, the owner said one of REJECT's words there (a topic's
  own thread; for a project, its lead's topic and its member topics), clicked 不对 under that turn's answer card (one of
  its ``memory_notes`` or ``lead_notes`` lines ``undone``), or, after a project_finish, spoke in one of its member topics
  (took it over past the lead). 一次收下率 = (说做完 - 没收下) / 说做完; 未满 3 天 counts those whose FOLLOW_DAYS are not
  over yet (they may still turn 没收下).
- 改主意比例: the single-choice questions with a 推荐 option (RECOMMENDED) the owner answered himself with one of their
  options (``answer_by`` party owner; a record without it: not answered by a lead's triage, nor from a ``lead-`` turn),
  and of them those he answered with another option. Whether the pick was the recommended one is the answer's
  ``recommended`` when the record keeps it (a bool), else read from the option's label. Per project (the question's topic,
  at the time it was asked: a lead's or a member's) and per kind (KIND_NAMES: the question's declared ``kind``, else the
  first of KIND_WORDS its header and text match, else 其他).
- 主动问进度: the owner's messages (OWNER_PREFIXES; another sender's in a group and the answers to question cards left out)
  with one of PROGRESS's words, per where they went (PLACES: the butler's topics are 私聊顶层), and per project.

The words matched are the owner's own (``words_of``): a history row's ``display_content``, else its ``content`` without the
message he replied to and the rest the Bridge adds after it (ADDED).

Reads and writes nothing else: ``jobs/*.json``, ``questions/*.json``, ``projects/*.json``, ``topics/<id>/topic.json`` and
``topics/<id>/history.jsonl`` (one level each, never a walk below), ``owner-chat.json``, and the checkpoint a done job's
record names (``checkpoint_path``, else ``checkpoints/<its file>``). A file not changed since the earliest window began is
not opened. Standard library only, so it runs where only a ``python3`` is. Records are read by a few threads under one
deadline (``--seconds``): a file stuck on a network mount is counted as unread, not waited on.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import gzip
import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict

FOLLOW_DAYS = 3
# What the owner says when a result did not land: rough on purpose, the same words before and after. Not 对不对, 是不是这个,
# 没有问题.
REJECT = re.compile(r"(?<!对)不对|不太对|重做|返工|(?<!是)不是这个|又坏了|还是不行|没修好|还没修|还没改|不彻底|搞错了|弄错了|做错了"
                    r"|不满意|(?<!没)有问题")
# What the owner says when he asks how far a thing got (the last round's counts used the same words).
PROGRESS = re.compile(r"咋样|怎么样了|如何了|进度|进展|多久|跑完|做完了吗|弄完|出结果|好了没|好了吗|到哪了")
RECOMMENDED = re.compile(r"[（(]\s*(?:推荐|recommended)\s*[）)]", re.IGNORECASE)  # covey/app/answers.py RECOMMENDED_MARK
OWNER_PREFIXES = ("om_", "web-", "steer-form-")  # His Feishu message, his words on the web page, his 补充 form.
ANSWER_HEAD = "用户补充回答"  # A history row that is a question's answer, not a message.
# What the Bridge adds after the owner's words (core/attachments.py _ADDED_BLOCKS): the message he replied to, the topic's
# first message, the mentions, the attachments. The words are matched without them.
ADDED = re.compile(r"\n[ \t]*(?:附件[：:]|提及信息[：:]|回复上下文[：:]|话题起始消息（背景参考）[：:]|群里前面的消息|消息中有 \d+ 个飞书文档链接)")
KIND_NAMES = {"deploy": "部署", "delete": "删除", "spend": "花钱", "send": "对外", "occupy": "机器"}  # core/ask_kinds.py keys.
KIND_WORDS = (  # As scripts/question_stats.py KINDS, for a question that declares none of KIND_NAMES.
    ("部署", re.compile(r"部署|发布|上线|发版|现网|deploy|release|rollout", re.I)),
    ("删除", re.compile(r"删|清理|清空|移除|回收|delete|drop", re.I)),
    ("花钱", re.compile(r"花钱|费用|付费|购买|采购|充值|预算|计费|账单|买")),
    ("对外", re.compile(r"发给|发送|通知|打电话|代发|对外|邮件|转发给|发到群")),
    ("机器", re.compile(r"GPU|显卡|卡时|集群|占用|占机器|长期运行|常驻|配额", re.I)),
)
OTHER = "其他"
KINDS = (*(name for name, _ in KIND_WORDS), OTHER)
TOP, LEAD, MEMBER, ORDINARY = "私聊顶层", "负责人话题", "成员话题", "普通话题"
PLACES = (TOP, LEAD, MEMBER, ORDINARY)
FINISH = "专项收尾"
CLAIM_PLACES = (ORDINARY, MEMBER, FINISH)
MET, UNCHECKED = "满足", "没查"
MARK_STATES = (MET, "没满足", UNCHECKED)
ITEM_CHARS = 80  # core/criteria.py ITEM_CHARS.
MARKER = re.compile(r"^(?:[-•·*]|\d{1,2}[.、)）])\s*")  # core/criteria.py MARKER.
DELIVERY_FIELDS = ("commit", "deployed", "verified")
SAID, CLICKED, TOOK_OVER = "说了不对", "点了不对", "去成员话题接手"
BY_CRITERIA, BY_DELIVERY = "完成标准全满足", "没有待答问题且有交付"
LEAD_ANSWERED = "answered_by_lead"  # core/triage.py ANSWERED.
EXAMPLES = 10
WORDS = 60  # Characters of a message an example shows.


def clock(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%m-%d %H:%M")


def epoch(value) -> float | None:
    """A record's time: epoch seconds, or an ISO string (a job's ``created_at``, a history row's ``time``)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def window(text: str) -> tuple[str, str]:
    since, _, until = text.partition(":")
    for each in (since, until):
        dt.date.fromisoformat(each)
    if until < since:
        raise ValueError(text)
    return since, until


def bounds(since: str, until: str) -> tuple[float, float]:
    """The window's first and last instants (local): from SINCE's midnight to UNTIL's end."""
    first = dt.datetime.fromisoformat(since).timestamp()
    return first, dt.datetime.fromisoformat(until).timestamp() + 86400


def share(part, whole):
    return round(100 * part / whole, 1) if whole else None


def hit(words, text) -> str:
    """The first of ``words`` (a pattern) in ``text``, '' for none: what an example matched on."""
    found = words.search(str(text or ""))
    return found.group(0) if found else ""


def cut(text, limit=WORDS) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


# -- reading, under one deadline ---------------------------------------------------------------------------------------

class Deadline:
    """One time limit for every read; each batch of reads is waited on until it, then left (its threads with it)."""

    def __init__(self, seconds: float) -> None:
        self.at = time.monotonic() + seconds
        self.unread = Counter()

    def run(self, what: str, items, work) -> list:
        """``work`` of each of ``items`` by a few threads, the results that are not None; what did not finish in time is
        counted under ``what`` as unread."""
        items = list(items)
        if not items:
            return []
        pool = cf.ThreadPoolExecutor(16)
        futures = [pool.submit(work, item) for item in items]
        done, stuck = cf.wait(futures, timeout=max(0.0, self.at - time.monotonic()))
        pool.shutdown(wait=False, cancel_futures=True)
        self.unread[what] += len(stuck)
        found = []
        for future in done:
            try:
                result = future.result()
            except Exception:  # noqa: BLE001 - one record that cannot be read is skipped
                result = None
            if result is not None:
                found.append(result)
        return found


def read_json(path: str):
    try:
        if path.endswith(".gz"):
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                data = json.load(handle)
        else:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def archived_names(directory: str) -> list[str]:
    """The records of ``directory``'s archive (按月归档, core/job_archive.py: archive/<YYYY-MM>/*.json), as names relative to
    it: an archived job record moved with its mtime, so the same ``since`` tells."""
    root, found = os.path.join(directory, "archive"), []
    try:
        months = sorted(name for name in os.listdir(root) if re.fullmatch(r"\d{4}-\d{2}", name))
    except OSError:
        return found
    for month in months:
        try:
            found += [os.path.join("archive", month, name) for name in os.listdir(os.path.join(root, month))
                      if name.endswith(".json") and not name.startswith(".")]
        except OSError:
            continue
    return found


def read_records(deadline: Deadline, directory: str, since: float, what: str) -> list[dict]:
    """The records (``*.json``, one level) of ``directory`` changed since ``since``, each with its file name (``_file``). A
    file changed before ``since`` is skipped without being opened."""
    try:
        names = [name for name in os.listdir(directory) if name.endswith(".json")] + archived_names(directory)
    except OSError:
        return []

    def one(name):
        path = os.path.join(directory, name)
        try:
            if os.stat(path).st_mtime < since:
                return None
        except OSError:
            return None
        record = read_json(path)
        if record is not None:
            record["_file"] = os.path.basename(name)
        return record

    return deadline.run(what, names, one)


def words_of(row) -> str:
    """What the owner wrote of a history row: its ``display_content`` when it has one, else its ``content`` without what the
    Bridge added after it (ADDED)."""
    shown = row.get("display_content")
    if isinstance(shown, str) and shown.strip():
        return shown.strip()
    return ADDED.split("\n" + str(row.get("content") or ""), 1)[0].strip()


def sender_of(row) -> str:
    sender = row.get("sender_id")
    if isinstance(sender, dict):
        sender = sender.get("open_id")
    return str(sender or "")


def read_topics(deadline: Deadline, state: str, since: float, owner: str) -> dict:
    """{topic id: (its topic.json, the owner's messages in it since ``since``)} of each topic whose history changed since
    then. A message is a history row of the owner's (OWNER_PREFIXES; one with another sender, in a group, is not), as
    {at, id, text}."""
    base = os.path.join(state, "topics")
    try:
        names = [name for name in os.listdir(base) if not name.startswith(".")]
    except OSError:
        return {}

    def one(name):
        path = os.path.join(base, name, "history.jsonl")
        try:
            if os.stat(path).st_mtime < since:
                return None
            said = []
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    if '"user"' not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict) or row.get("role") != "user":
                        continue
                    at, message, text = epoch(row.get("time")), str(row.get("message_id") or ""), words_of(row)
                    if at is None or at < since or not message.startswith(OWNER_PREFIXES) or text.startswith(ANSWER_HEAD):
                        continue
                    if owner and sender_of(row) and sender_of(row) != owner:
                        continue
                    said.append({"at": at, "id": message, "text": text})
        except OSError:
            return None
        return name, read_json(os.path.join(base, name, "topic.json")) or {}, said

    return {name: (topic, said) for name, topic, said in deadline.run("topics", names, one)}


def checkpoint_of(state: str, job: dict) -> dict:
    path = str(job.get("checkpoint_path") or "")
    found = read_json(path) if path and os.path.exists(path) else None
    if found is None and job.get("_file"):
        found = read_json(os.path.join(state, "checkpoints", job["_file"]))
    return found or {}


# -- where a topic is ----------------------------------------------------------------------------------------------------

class Places:
    """Which of PLACES a topic is at a time, and its project's id: the butler's topics (topic.json ``main_thread``), the
    leads' (a project's ``lead_topic_id``), a project's members (its ``threads``, ``joined`` and the ``left_at`` of its
    ``joins``), the rest ordinary."""

    def __init__(self, projects: list[dict], topics: dict) -> None:
        self.topics = topics
        self.names = {str(record.get("id")): str(record.get("name") or record.get("id")) for record in projects}
        self.leads = {str(record["lead_topic_id"]): str(record.get("id")) for record in projects if record.get("lead_topic_id")}
        self.spans = defaultdict(list)  # topic -> [(from, until, project id)]
        for record in projects:
            pid, made = str(record.get("id")), epoch(record.get("created_at")) or 0.0
            joined = record.get("joined") if isinstance(record.get("joined"), dict) else {}
            threads = {topic for topic in record.get("threads") or () if isinstance(topic, str)}
            left = {}
            for row in record.get("joins") or ():
                if isinstance(row, dict) and isinstance(row.get("topic"), str) and epoch(row.get("left_at")) is not None:
                    left[row["topic"]] = max(left.get(row["topic"], 0.0), epoch(row["left_at"]))
            for topic in {*threads, *joined, *left}:
                begun = epoch(joined.get(topic)) or made
                self.spans[topic].append((begun, math.inf if topic in threads else left.get(topic, math.inf), pid))

    def topic(self, topic_id) -> dict:
        found = self.topics.get(topic_id)
        return found[0] if found else {}

    def of(self, topic_id, at) -> tuple[str, str]:
        """(the place, the project's id or '') of ``topic_id`` at ``at``; ('', '') for a 代答 topic."""
        if self.topic(topic_id).get("main_thread") is True:
            return TOP, ""
        if topic_id in self.leads:
            return LEAD, self.leads[topic_id]
        if self.topic(topic_id).get("proxy"):
            return "", ""
        inside = [(begun, pid) for begun, until, pid in self.spans.get(topic_id, ()) if begun <= at < until]
        return (MEMBER, max(inside)[1]) if inside else (ORDINARY, "")

    def members(self, pid, at) -> list[str]:
        return [topic for topic, spans in self.spans.items() if any(p == pid and b <= at < u for b, u, p in spans)]

    def lead_of(self, pid) -> str:
        return next((topic for topic, owner in self.leads.items() if owner == pid), "")

    def label(self, topic_id) -> str:
        number = self.topic(topic_id).get("topic_number")
        return f"T{number}" if isinstance(number, int) else str(topic_id)[:8]


# -- 说做完 ----------------------------------------------------------------------------------------------------------------

def _line(value, limit=ITEM_CHARS) -> str:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def criteria_of(topic: dict) -> list[str]:
    """The topic's 完成标准 as core/criteria.py of_topic reads them."""
    raw = topic.get("criteria") if isinstance(topic, dict) else None
    if isinstance(raw, str):
        raw = raw.splitlines()
    items = []
    for value in raw if isinstance(raw, list) else ():
        line = MARKER.sub("", _line(value)).strip()
        if line and line not in items:
            items.append(line)
    return items[:4]


def marks(cp: dict) -> list[tuple[str, str]]:
    """The checkpoint's ``criteria`` as [(item, state)], as core/criteria.py marks reads them."""
    raw = cp.get("criteria") if isinstance(cp, dict) else None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    found = []
    for entry in raw if isinstance(raw, list) else ():
        if isinstance(entry, dict):
            state = _line(entry.get("state"), 8)
            found.append((_line(entry.get("item")), state if state in MARK_STATES else UNCHECKED))
    return found


def all_met(items: list[str], cp: dict) -> bool:
    """Whether the checkpoint marks each of the topic's ``items`` 满足 (core/criteria.py unmet finds none); without items,
    whether it marks some and each 满足."""
    found = marks(cp)
    if not items:
        return bool(found) and all(state == MET for _, state in found)
    by_words = {item: state for item, state in found if item}
    in_order = len(found) == len(items) and not any(item in by_words for item in items)
    return all((found[index][1] if in_order else by_words.get(item, UNCHECKED)) == MET for index, item in enumerate(items))


def waits_on_owner(cp: dict) -> bool:
    """Whether the checkpoint asks the owner something (core/checkpoint.py needs_owner, roughly)."""
    asked = str(cp.get("question") or "").strip() or any(isinstance(each, dict) for each in cp.get("questions") or ())
    return cp.get("requires_user") is True and bool(asked)


def has_delivery(*sources) -> bool:
    """Whether one of ``sources`` (a job's or a checkpoint's ``delivery``) names a commit, a deploy or a check."""
    for raw in sources:
        if not isinstance(raw, dict):
            continue
        for name in DELIVERY_FIELDS:
            value = raw.get(name)
            values = value if isinstance(value, list) else [value]
            if any(isinstance(each, (str, int, float)) and not isinstance(each, bool) and str(each).strip() for each in values):
                return True
    return False


def claim_of(job: dict, cp: dict, items: list[str]) -> str:
    """Why a topic's ended ``job`` says it is done (BY_CRITERIA, BY_DELIVERY), '' when it does not."""
    if job.get("status") != "done" or not cp:
        return ""
    if all_met(items, cp):
        return BY_CRITERIA
    if not waits_on_owner(cp) and has_delivery(job.get("delivery"), cp.get("delivery")):
        return BY_DELIVERY
    return ""


def ended_at(job: dict) -> float | None:
    timings = job.get("timings") if isinstance(job.get("timings"), dict) else {}
    for name in ("execution_finished", "delivered"):
        if isinstance(timings.get(name), (int, float)):
            return float(timings[name])
    return epoch(job.get("updated_at")) or epoch(job.get("created_at"))


def undone(job: dict) -> bool:
    """Whether the owner clicked 不对 on a line under the turn's answer card (app/memory/memory_collect.py take_back)."""
    return any(isinstance(note, dict) and note.get("kind") == "undone"
               for field in ("memory_notes", "lead_notes") for note in job.get(field) or ())


def job_keys(job: dict) -> list[str]:
    name = str(job.get("_file") or "")
    return [str(key) for key in (job.get("key"), job.get("message_id"), name[:-5] if name.endswith(".json") else "") if key]


def gather_claims(deadline: Deadline, state: str, jobs: list[dict], projects: list[dict], places: Places, lo: float,
                  hi: float) -> list[dict]:
    """Every 说做完 from ``lo`` to ``hi``: {at, place, pid, topic, job, why}, oldest first."""
    candidates = []
    for job in jobs:
        at = ended_at(job)
        if job.get("status") != "done" or job.get("merged_into_job_id") or at is None or not lo <= at < hi:
            continue
        place, pid = places.of(str(job.get("topic_id") or ""), at)
        if place in (ORDINARY, MEMBER):
            candidates.append((job, at, place, pid))

    def one(candidate):
        job, at, place, pid = candidate
        why = claim_of(job, checkpoint_of(state, job), criteria_of(places.topic(job.get("topic_id"))))
        return {"at": at, "place": place, "pid": pid, "topic": str(job.get("topic_id")), "job": job, "why": why} if why else None

    found = deadline.run("checkpoints", candidates, one)
    by_key = {key: job for job in jobs for key in job_keys(job)}
    for record in projects:
        pid = str(record.get("id"))
        for note in record.get("notes") or ():
            at = epoch(note.get("at")) if isinstance(note, dict) and note.get("kind") == "finish" else None
            if at is not None and lo <= at < hi:
                found.append({"at": at, "place": FINISH, "pid": pid, "topic": places.lead_of(pid),
                              "job": by_key.get(str(note.get("job") or ""), {}), "why": FINISH})
    return sorted(found, key=lambda claim: claim["at"])


def judge(claims: list[dict], places: Places, now: float) -> None:
    """Each claim's ``reasons`` [(SAID | CLICKED | TOOK_OVER, the message or None)] and ``pending`` (its FOLLOW_DAYS not
    over and no reason yet), in place."""
    follow = FOLLOW_DAYS * 86400
    for index, claim in enumerate(claims):
        same = (lambda other: other["place"] == FINISH and other["pid"] == claim["pid"]) if claim["place"] == FINISH else \
            (lambda other: other["place"] != FINISH and other["topic"] == claim["topic"])
        after = next((other["at"] for other in claims[index + 1:] if same(other) and other["at"] > claim["at"]), math.inf)
        start, end = claim["at"], min(claim["at"] + follow, after)
        reasons = [(CLICKED, None)] if undone(claim["job"]) else []
        if claim["place"] == FINISH:
            members = places.members(claim["pid"], claim["at"])
            heard = [(topic, said) for topic in [places.lead_of(claim["pid"]), *members] for said in places.topics.get(topic, ({}, []))[1]]
        else:
            members, heard = [], [(claim["topic"], said) for said in places.topics.get(claim["topic"], ({}, []))[1]]
        heard = sorted((pair for pair in heard if start < pair[1]["at"] <= end), key=lambda pair: pair[1]["at"])
        said = next((message for _, message in heard if REJECT.search(message["text"])), None)
        if said is not None:
            reasons.append((SAID, said))
        took = next((message for topic, message in heard if topic in members), None)
        if took is not None:
            reasons.append((TOOK_OVER, took))
        claim["reasons"], claim["pending"] = reasons, not reasons and claim["at"] + follow > now


def accepted(claims: list[dict], places: Places, lo: float, hi: float) -> dict:
    inside = [claim for claim in claims if lo <= claim["at"] < hi]

    def row(group):
        rejected = sum(1 for claim in group if claim["reasons"])
        return {"claims": len(group), "rejected": rejected, "accepted_pct": share(len(group) - rejected, len(group)),
                "pending": sum(1 for claim in group if claim["pending"])}

    examples = []
    for claim in inside:
        if not claim["reasons"]:
            continue
        said = next((message for _, message in claim["reasons"] if message), None)
        examples.append({"label": places.label(claim["topic"]), "at": clock(claim["at"]), "place": claim["place"],
                         "project": places.names.get(claim["pid"], ""), "reasons": [why for why, _ in claim["reasons"]],
                         "words": cut(said["text"]) if said else "", "said_at": clock(said["at"]) if said else "",
                         "hit": hit(REJECT, said["text"]) if said else ""})
    return {**row(inside), "by_place": {place: row([c for c in inside if c["place"] == place]) for place in CLAIM_PLACES},
            "why": {why: sum(1 for c in inside if c["why"] == why) for why in (BY_CRITERIA, BY_DELIVERY, FINISH)},
            "reasons": {why: sum(1 for c in inside if any(r == why for r, _ in c["reasons"])) for why in (SAID, CLICKED, TOOK_OVER)},
            "examples": examples}


# -- 改主意 ----------------------------------------------------------------------------------------------------------------

def owner_answered(card: dict) -> bool:
    by = card.get("answer_by") if isinstance(card.get("answer_by"), dict) else {}
    if by.get("party"):
        return by["party"] == "owner"
    triage = card.get("triage") if isinstance(card.get("triage"), dict) else {}
    return triage.get("state") != LEAD_ANSWERED and not str(card.get("answer_event") or "").startswith("lead-")


def kind_of(question: dict) -> str:
    declared = KIND_NAMES.get(str(question.get("kind") or "").strip())
    if declared:
        return declared
    text = f"{question.get('header') or ''} {question.get('question') or ''}"
    return next((name for name, words in KIND_WORDS if words.search(text)), OTHER)


def picks(card: dict):
    """(kind, picked the recommended option, from the record's ``chose_recommended``) of each single-choice question of
    ``card`` with exactly one 推荐 option that was answered with one of its options (the label read when the record keeps
    none: before 话题优先, or with it off)."""
    answers = card.get("answers") if isinstance(card.get("answers"), dict) else {}
    for question in card.get("questions") or ():
        if not isinstance(question, dict) or question.get("multiple") is True:
            continue
        labels = [str(option.get("label") or "") for option in question.get("options") or () if isinstance(option, dict)]
        recommended = [label for label in labels if RECOMMENDED.search(label)]
        answer = answers.get(question.get("id"))
        given = answer.get("answers") if isinstance(answer, dict) else None
        given = [given] if isinstance(given, str) else given
        if len(recommended) != 1 or not isinstance(given, list) or len(given) != 1 or str(given[0]) not in labels:
            continue  # As covey/app/answers.py chose_recommended: exactly one option marked, answered with one of them.
        kept = card.get("chose_recommended") if isinstance(card.get("chose_recommended"), dict) else {}
        flag = kept.get(str(question.get("id")))
        yield kind_of(question), (flag if isinstance(flag, bool) else str(given[0]) in recommended), isinstance(flag, bool)


def minds(cards: list[dict], places: Places, lo: float, hi: float) -> dict:
    total, picked, by_project, by_kind, recorded = 0, 0, defaultdict(Counter), defaultdict(Counter), 0
    for card in cards:
        at = epoch(card.get("created_at"))
        if at is None or not lo <= at < hi or card.get("status") != "answered" or not owner_answered(card):
            continue
        place, pid = places.of(str(card.get("topic_id") or ""), at)
        if not place:
            continue
        where = places.names.get(pid) or ("管家" if place == TOP else "不在专项")
        for kind, chose, kept in picks(card):
            total, picked, recorded = total + 1, picked + chose, recorded + kept
            for table, key in ((by_project, where), (by_kind, kind)):
                table[key]["questions"] += 1
                table[key]["picked"] += chose

    def rows(table, order=None):
        keys = order or sorted(table, key=lambda key: -table[key]["questions"])
        return {key: {"questions": table[key]["questions"], "picked": table[key]["picked"],
                      "changed_pct": share(table[key]["questions"] - table[key]["picked"], table[key]["questions"])}
                for key in keys if key in table}

    return {"questions": total, "picked": picked, "changed": total - picked, "changed_pct": share(total - picked, total),
            "from_record": recorded, "worked_out": total - recorded, "by_project": rows(by_project), "by_kind": rows(by_kind, KINDS)}


# -- 问进度 ----------------------------------------------------------------------------------------------------------------

def progress(places: Places, answers: set, lo: float, hi: float) -> dict:
    messages, asked, by_project, examples, seen = Counter(), Counter(), Counter(), [], set()
    for topic_id in sorted(places.topics):
        for said in places.topics[topic_id][1]:
            if not lo <= said["at"] < hi or said["id"] in answers or said["id"] in seen:
                continue
            seen.add(said["id"])
            place, pid = places.of(topic_id, said["at"])
            if not place:
                continue
            messages[place] += 1
            if PROGRESS.search(said["text"]):
                asked[place] += 1
                if pid:
                    by_project[places.names.get(pid, pid)] += 1
                examples.append({"at": said["at"], "label": "" if place in (TOP, LEAD) else places.label(topic_id), "place": place,
                                 "project": places.names.get(pid, ""), "words": cut(said["text"]), "hit": hit(PROGRESS, said["text"])})
    examples.sort(key=lambda row: row["at"])
    return {"messages": sum(messages.values()), "asked": sum(asked.values()),
            "asked_pct": share(sum(asked.values()), sum(messages.values())),
            "by_place": {place: {"messages": messages[place], "asked": asked[place], "asked_pct": share(asked[place], messages[place])}
                         for place in PLACES},
            "by_project": dict(by_project.most_common()),
            "examples": [{**row, "at": clock(row["at"])} for row in examples]}


# -- output ------------------------------------------------------------------------------------------------------------

def pct(value) -> str:
    return "—" if value is None else f"{value}%"


def where_of(example: dict) -> str:
    return f"{example['place']}「{example['project']}」" if example.get("project") else example["place"]


def show(row: dict, examples: int = EXAMPLES) -> str:
    done, mind, ask = row["accepted"], row["mind"], row["progress"]
    lines = [f"## {row['since']} ~ {row['until']}（{row['days']} 天）", "",
             "### 一次收下率", "",
             f"说做完 {done['claims']}，没收下 {done['rejected']}，一次收下率 {pct(done['accepted_pct'])}；"
             f"其中 {done['pending']} 条还没满 {FOLLOW_DAYS} 天（之后可能变成没收下）。", "",
             "| 哪里 | 说做完 | 没收下 | 一次收下率 | 未满 3 天 |", "| --- | --- | --- | --- | --- |"]
    lines += [f"| {place} | {each['claims']} | {each['rejected']} | {pct(each['accepted_pct'])} | {each['pending']} |"
              for place, each in done["by_place"].items()]
    lines += ["", "说做完的依据：" + "，".join(f"{why} {n}" for why, n in done["why"].items()) + "。",
              "没收下的原因（一条可有几个）：" + "，".join(f"{why} {n}" for why, n in done["reasons"].items()) + "。"]
    if done["examples"]:
        lines += ["", f"没收下的例子（最多 {examples} 条）："]
        for each in done["examples"][:examples]:
            words = f"：{each['said_at']}〔{each['hit']}〕「{each['words']}」" if each["words"] else ""
            label = "" if each["place"] == FINISH else f"{each['label']} "
            lines.append(f"- {label}{each['at']} {where_of(each)}，{'、'.join(each['reasons'])}{words}")
    lines += ["", "### 改主意比例", "",
              f"你亲自答、带推荐的单选题 {mind['questions']}，选了推荐 {mind['picked']}，改主意 {mind['changed']}（{pct(mind['changed_pct'])}）；"
              f"记录里写了选没选推荐的 {mind['from_record']} 题，其余 {mind['worked_out']} 题按选项标签现算。"]
    for title, table in (("专项", mind["by_project"]), ("题型", mind["by_kind"])):
        lines += ["", f"| {title} | 题 | 选推荐 | 改主意比例 |", "| --- | --- | --- | --- |"]
        lines += [f"| {key} | {each['questions']} | {each['picked']} | {pct(each['changed_pct'])} |" for key, each in table.items()]
    lines += ["", "### 主动问进度", "",
              f"你的消息 {ask['messages']} 条（不含答题），问进度 {ask['asked']} 条（{pct(ask['asked_pct'])}）。", "",
              "| 发在哪 | 你的消息 | 问进度 | 占比 |", "| --- | --- | --- | --- |"]
    lines += [f"| {place} | {each['messages']} | {each['asked']} | {pct(each['asked_pct'])} |" for place, each in ask["by_place"].items()]
    if ask["by_project"]:
        lines += ["", "专项里问进度（负责人话题和成员话题）：" + "，".join(f"{name} {n}" for name, n in ask["by_project"].items()) + "。"]
    if ask["examples"]:
        lines += ["", f"问进度的例子（最多 {examples} 条）："]
        lines += [f"- {each['at']} {' '.join(part for part in (each['label'], where_of(each)) if part)}〔{each['hit']}〕「{each['words']}」"
                  for each in ask["examples"][:examples]]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="你这头的三个数：一次收下率、改主意比例、主动问进度（按时间窗，只读）")
    parser.add_argument("--state", required=True, help="状态目录（有 jobs/、questions/、topics/ 的那个）")
    parser.add_argument("--window", action="append", default=[], help="SINCE:UNTIL，本地日期、两头都算；可给多个对比")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--examples", type=int, default=EXAMPLES, help="Markdown 里每类最多列几个例子")
    parser.add_argument("--seconds", type=float, default=120.0, help="读记录的总时限（秒），超时没读到的算未读")
    args = parser.parse_args(argv)
    today = dt.date.today()
    try:
        windows = [window(text) for text in args.window] or [((today - dt.timedelta(days=6)).isoformat(), today.isoformat())]
    except ValueError as exc:
        parser.error(f"--window 要写成 2026-11-23:2026-11-29：{exc}")
    spans = [bounds(*each) for each in windows]
    since, now = min(lo for lo, _ in spans), time.time()
    deadline = Deadline(args.seconds)
    owner = str((read_json(os.path.join(args.state, "owner-chat.json")) or {}).get("owner") or "")
    jobs = read_records(deadline, os.path.join(args.state, "jobs"), since, "jobs")
    cards = read_records(deadline, os.path.join(args.state, "questions"), since, "questions")
    projects = read_records(deadline, os.path.join(args.state, "projects"), 0.0, "projects")
    topics = read_topics(deadline, args.state, since, owner)
    places = Places(projects, topics)
    answers = {str(value) for card in cards for value in (card.get("answer_event"),
                                                          (card.get("answer_by") or {}).get("message_id")
                                                          if isinstance(card.get("answer_by"), dict) else None) if value}
    # A claim's FOLLOW_DAYS reach past its window: the claims after it, up to then, close its watch.
    claims = gather_claims(deadline, args.state, jobs, projects, places, since,
                           max(hi for _, hi in spans) + FOLLOW_DAYS * 86400)
    judge(claims, places, now)
    rows = []
    for (first, last), (lo, hi) in zip(windows, spans):
        rows.append({"since": first, "until": last, "days": (dt.date.fromisoformat(last) - dt.date.fromisoformat(first)).days + 1,
                     "accepted": accepted(claims, places, lo, hi), "mind": minds(cards, places, lo, hi),
                     "progress": progress(places, answers, lo, hi)})
    unread = {what: deadline.unread[what] for what in ("jobs", "questions", "projects", "topics", "checkpoints")}
    if args.json:
        print(json.dumps({"windows": rows, "unread": unread, "follow_days": FOLLOW_DAYS}, ensure_ascii=False, indent=1))
    else:
        print("\n\n".join(show(row, args.examples) for row in rows))
        if any(unread.values()):
            print("\n未读（超时）：" + "，".join(f"{what} {n}" for what, n in unread.items() if n) + "；结果偏少")
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # A thread stuck on a network file must not keep the process.
