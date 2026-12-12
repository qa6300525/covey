"""What the web page's room (大厅, docs/web.md 大厅) needs beside the butler's and the leads' turns: whom a butler turn
handed the owner's words to (``handed``) and when a topic turn's conclusion went to the top level of the private chat (``relayed_at``).

Reading only, as app/web/web_collect.py: the butler's request records (core/butler_opened.py, main-thread/opened/) and the relay records
(app/butler/relay_send.py, main-thread/relays/), each folder indexed once and looked at again only when its mtime changed (every record write
replaces its file, core/state.py write_private_text, so the folder's mtime moves with it). Then only the files whose stamp changed are
read again (``Files``, shared by the collectors of one WebSync): the folders hold about 1,800 records, read whole in about 4.5 s on the
network disk each time one of them was written to, by each of the four collectors, and the touch after a web answer waited on that
(2026-11-28 T959: the question stayed open on the page for many seconds after the answer had gone to its task)."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from covey.app.butler.relay_send import RELAYS
from covey.core import board_read, butler_opened, file_cache, projects
from covey.core.jobs import job_key
from covey.core.state import read_object

SENT = "sent"  # A relay record whose message went out (app/butler/relay_send.py): its turn is in the private chat.
HANDED_KEPT = 8  # The topics one butler turn is said to have handed on to, at most.
SETTLE_SECONDS = 2.0  # A folder stamp younger than this may still take another rename in the same tick.


def settled(stamp, now=None) -> bool:
    """Whether a folder's ``stamp`` is at least SETTLE_SECONDS old so a same-tick rename cannot hide behind it."""
    if not stamp:
        return True
    return (time.time() if now is None else now) - stamp[1] / 1e9 >= SETTLE_SECONDS


def folder_stamp(path) -> tuple:
    """(inode, mtime_ns, size) of the folder, () without it: kept on the page's threads with the 本机实时通道 on (core/file_cache.py)."""
    return file_cache.stamp(path) or ()


def file_stamps(folder) -> dict:
    """{name: (inode, mtime_ns, size)} of the folder's ``*.json`` files (no dotted ones), by name; {} without it. One listing and a
    stat a file, no file opened (on the network disk an open costs what a whole read does); kept on the page's threads with the
    本机实时通道 on (core/file_cache.py)."""
    return file_cache.stamps(folder)


class Files:
    """What each record file said, by its stamp: path -> ((mtime_ns, size, inode), record). Shared by every Collector of one WebSync
    (app/web/web_collect.py Shared), so one made again after a stuck read (WebSync.start_over_*) or the touch's, which looks seldom, reads
    only what changed since any of them looked. A late write of a left-behind thread is keyed by the stamp it read: right, or read
    again. No read of a file under ``lock``."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rows = {}

    def records(self, folder) -> list:
        """[(name, record)] of the folder's ``*.json`` files in the folder's order: a file whose stamp is the one last read is not
        opened again; one gone from the folder is forgotten."""
        folder = Path(folder)
        stamps = file_stamps(folder)
        out, prefix = [], str(folder) + os.sep
        for name, stamp in stamps.items():
            key = prefix + name
            with self.lock:
                kept = self.rows.get(key)
            if kept is not None and kept[0] == stamp:
                out.append((name, kept[1]))
                continue
            record = read_object(folder / name)
            with self.lock:
                self.rows[key] = (stamp, record)
            out.append((name, record))
        with self.lock:
            for key in [key for key in self.rows if key.startswith(prefix) and key[len(prefix):] not in stamps]:
                del self.rows[key]
        return out


def lead_turns(record) -> list:
    """[(job key, since)] of the lead's turns that took what the request ``record`` handed it (project_send), with the time their requests
    count from: the next turn it queued (HANDED + the request's token), the turn its words were queued as again when the running one did
    not read them (``requeued_message_id``, core/butler_opened.py record_requeued), and the running turn that took them (its answer's
    ``job_key``, app/butler/butler_projects.py), from the hand-on on. Not followed: a turn the owner's answer or an automatic retry
    went on with (finding those reads the job records)."""
    data = (record.get("answer") or {}).get("data") or {}
    found = []
    if record.get("request"):
        found.append((butler_opened.HANDED + butler_opened.id_token(record["request"]), 0.0))
    if record.get("requeued_message_id"):
        found.append((job_key(str(record["requeued_message_id"]), record.get("requeued_job_id") or ""), 0.0))
    if data.get("steered") is True and data.get("job_key"):
        found.append((str(data["job_key"]), float(record.get("at") or 0)))
    return found


class Room:
    """The two indexes of one Collector (one thread uses it); ``files`` the record files as last read (``Files``, shared)."""

    def __init__(self, files=None) -> None:
        self.files = Files() if files is None else files
        self.opened_at, self.opened, self.opened_settled = (), {}, False  # folder stamp, {butler job key: [records]}, settled flag
        self.relays_at, self.relays, self.relays_settled = (), {}, False  # folder stamp, {job key: sent_at}, settled flag
        self.opened_rev = 0  # Incremented whenever ``opened`` is refreshed so downstream caches notice same-tick updates.

    def refresh(self, state) -> None:
        """Index both folders again when they changed since the last look or were not yet settled (the folder's stamp
        is taken before its files are listed: one written to meanwhile is looked at again next time)."""
        state = Path(state)
        where = butler_opened.folder(state)
        stamp = folder_stamp(where)
        if stamp != self.opened_at or not self.opened_settled:
            found = {}
            for _, record in self.files.records(where):
                if butler_opened.answered(record) and record.get("job_key"):
                    found.setdefault(str(record["job_key"]), []).append(record)
            for rows in found.values():
                rows.sort(key=lambda row: float(row.get("at") or 0))
            self.opened_at, self.opened, self.opened_settled = stamp, found, settled(stamp)
            self.opened_rev += 1
        where = state / RELAYS
        stamp = folder_stamp(where)
        if stamp != self.relays_at or not self.relays_settled:
            found = {}
            for _, record in self.files.records(where):
                if record.get("state") == SENT and record.get("job_key"):
                    found[str(record["job_key"])] = float(record.get("sent_at") or record.get("at") or 0)
            self.relays_at, self.relays, self.relays_settled = stamp, found, settled(stamp)

    def relayed_at(self, job) -> float:
        """When ``job``'s conclusion went to the top level of the private chat (seconds); 0 when it did not."""
        return self.relays.get(job_key(str(job.get("message_id") or ""), job.get("job_id") or ""), 0.0)

    def handed(self, state, job, *, label=None, project=None, member=None) -> list:
        """[{key, kind, number, title, project_key, how}] the butler's ``job`` handed the owner's words to: ``kind`` "topic" (``how``
        start, send or fork) or "lead" (a project's lead, ``project_key`` its project; ``how`` send). ``label(topic)``, ``project(pid)``
        (its record) and ``member(topic)`` (its TopicProject) are board_read.topic_label, projects.read_record and
        projects.topic_project unless a caller keeps them (app/web/web_collect.py: the butler's turns are built every look it runs).
        Falls back to persistent ``handed_refs`` on ``job`` so pairing survives 7-day cleanup of ``main-thread/opened/``."""
        out = self.targets(state, [job_key(str(job.get("message_id") or ""), job.get("job_id") or "")], label=label, project=project,
                           member=member)
        persisted = job.get("handed_refs") if isinstance(job, dict) else None
        if not isinstance(persisted, list) or not persisted:
            return out
        seen = {(row.get("key"), row.get("kind")) for row in out if isinstance(row, dict)}
        merged = list(out)
        for item in persisted:
            target = item.get("target") if isinstance(item, dict) else None
            if not isinstance(target, dict):
                continue
            key, kind = str(target.get("key") or ""), str(target.get("kind") or "")
            if not key or kind not in ("topic", "lead") or (key, kind) in seen:
                continue
            seen.add((key, kind))
            merged.append({"key": key, "kind": kind, "number": int(target.get("number") or 0),
                           "title": str(target.get("title") or ""), "project_key": str(target.get("project_key") or ""),
                           "how": str(target.get("how") or "")})
        return merged[:HANDED_KEPT]

    def targets(self, state, keys, *, follow=False, label=None, project=None, member=None) -> list:
        """``handed`` of the turns ``keys``; with ``follow``, after each lead they handed the words to, what that lead's turns on them
        (``lead_turns``) opened or handed on to. What a 转交回执 links to
        (app/web/web_collect.py receipt_handed): the receipt says the words went to another project's lead and the lead's topic doing
        it is where to look: without it the receipt led nowhere, and its asker never heard what came of it."""
        label = label or (lambda topic: board_read.topic_label(state, topic))
        project = project or (lambda pid: projects.read_record(state, pid))
        member = member or (lambda topic: projects.topic_project(state, topic))
        out, seen = [], set()
        todo = [(key, 0.0) for key in dict.fromkeys(keys)]  # (job key, the time its requests count from)
        queued = {key for key, _ in todo}
        for key, since in todo:  # Grows by the leads' turns it follows, each once.
            for record in self.opened.get(key, ()):
                if float(record.get("at") or 0) < since:
                    continue
                answer_data = (record.get("answer") or {}).get("data") or {}
                # A project the butler opened for it keeps its lead and project_id in its answer alone (app/project/projects.py).
                lead = str(record["lead_topic_id"]) if record.get("lead_topic_id") else (
                    "" if butler_opened.topic_of(record) else str(answer_data.get("lead_topic_id") or "")
                )
                if lead:
                    pid = str(record["project_id"]) if record.get("project_id") else str(answer_data.get("project_id") or "")
                    for turn, after in lead_turns(record) if follow else ():
                        if turn not in queued:
                            queued.add(turn)
                            todo.append((turn, after))
                    if (lead, "lead") in seen:
                        continue
                    seen.add((lead, "lead"))
                    found = project(pid) if pid else {}
                    out.append({"key": lead, "kind": "lead", "number": 0, "title": str(found.get("name") or ""),
                                "project_key": pid, "how": butler_opened.SEND})
                    continue
                topic = str(butler_opened.topic_of(record) or "")
                if not topic or (topic, "topic") in seen:
                    continue
                seen.add((topic, "topic"))
                number, title = label(topic)
                found = member(topic)
                out.append({"key": topic, "kind": "topic", "number": int(number[1:]) if number[1:].isdigit() else 0, "title": title,
                            "project_key": found.id if found is not None else "", "how": butler_opened.kind_of(record)})
        return out[:HANDED_KEPT]
