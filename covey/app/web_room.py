"""What the web page's room (大厅, docs/web.md 大厅) needs beside the butler's and the leads' turns: whom a butler turn
handed the owner's words to (``handed``) and when a topic turn's conclusion went to the top level of the private chat (``relayed_at``).

Reading only, as app/web_collect.py: the butler's request records (core/butler_opened.py, main-thread/opened/) and the relay records
(app/relay_send.py, main-thread/relays/), each folder indexed once and read again only when its mtime changed (every record write
replaces its file, core/state.py write_private_text, so the folder's mtime moves with it)."""
from __future__ import annotations

import os
from pathlib import Path
import threading

from covey.app.relay_send import RELAYS
from covey.core import board_read, butler_opened, projects
from covey.core.jobs import job_key
from covey.core.state import read_object

SENT = "sent"  # A relay record whose message went out (app/relay_send.py): its turn is in the private chat.
HANDED_KEPT = 8  # The topics one butler turn is said to have handed on to, at most.
_OPENED_KEYS = ("job_key", "at", "lead_topic_id", "project_id", "topic_id", "fork_topic_id")


def folder_stamp(path) -> tuple:
    try:
        stat = Path(path).stat()
    except OSError:
        return ()
    return (stat.st_ino, stat.st_mtime_ns, stat.st_size)


class Room:
    """Thread-safe incremental indexes shared across a WebSync's collectors (push, pass, touch)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self.opened_at, self.opened = (), {}  # folder stamp, {butler job key: [records it wrote, in ``at`` order]}
        self.relays_at, self.relays = (), {}  # folder stamp, {job key: sent_at} of the relays that went out
        self._opened_files: dict[str, tuple[tuple[int, int, int], str | None, dict | None]] = {}
        self._relay_files: dict[str, tuple[tuple[int, int, int], str | None, float]] = {}

    def refresh(self, state) -> None:
        """Incrementally refresh both folders by file (st_ino, mtime_ns, size) serialized across collector threads."""
        state = Path(state)
        with self._refresh_lock:
            opened_dir = butler_opened.folder(state)
            opened_stamp = folder_stamp(opened_dir)
            with self._lock:
                need_opened = opened_stamp != self.opened_at
                prev_opened = dict(self._opened_files) if need_opened else None
            if need_opened:
                next_files, found = self._scan_opened(opened_dir, prev_opened)
                with self._lock:
                    self._opened_files = next_files
                    self.opened = found
                    self.opened_at = opened_stamp

            relays_dir = state / RELAYS
            relays_stamp = folder_stamp(relays_dir)
            with self._lock:
                need_relays = relays_stamp != self.relays_at
                prev_relays = dict(self._relay_files) if need_relays else None
            if need_relays:
                next_relays, found_relays = self._scan_relays(relays_dir, prev_relays)
                with self._lock:
                    self._relay_files = next_relays
                    self.relays = found_relays
                    self.relays_at = relays_stamp

    @staticmethod
    def _scan_opened(folder: Path, prev: dict) -> tuple[dict, dict]:
        next_files: dict[str, tuple[tuple[int, int], str | None, dict | None]] = {}
        found: dict[str, list[dict]] = {}
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return next_files, found
        for entry in entries:
            name = entry.name
            if not name.endswith(".json") or name.startswith("."):
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            fstamp = (st.st_ino, st.st_mtime_ns, st.st_size)
            cached = prev.get(name)
            if cached is not None and cached[0] == fstamp:
                next_files[name] = cached
                jkey, rec = cached[1], cached[2]
            else:
                record = read_object(Path(entry.path))
                if butler_opened.answered(record) and record.get("job_key"):
                    jkey = str(record["job_key"])
                    rec = {k: record[k] for k in _OPENED_KEYS if k in record}
                    if isinstance(record.get("plan"), dict):
                        rec["plan"] = {}
                else:
                    jkey, rec = None, None
                next_files[name] = (fstamp, jkey, rec)
            if jkey and rec is not None:
                found.setdefault(jkey, []).append(rec)
        for rows in found.values():
            rows.sort(key=lambda row: float(row.get("at") or 0))
        return next_files, found

    @staticmethod
    def _scan_relays(folder: Path, prev: dict) -> tuple[dict, dict]:
        next_files: dict[str, tuple[tuple[int, int], str | None, float]] = {}
        found: dict[str, float] = {}
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return next_files, found
        for entry in entries:
            name = entry.name
            if not name.endswith(".json") or name.startswith("."):
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            fstamp = (st.st_ino, st.st_mtime_ns, st.st_size)
            cached = prev.get(name)
            if cached is not None and cached[0] == fstamp:
                next_files[name] = cached
                jkey, sent_at = cached[1], cached[2]
            else:
                record = read_object(Path(entry.path))
                if record.get("state") == SENT and record.get("job_key"):
                    jkey = str(record["job_key"])
                    raw_at = record["sent_at"] if record.get("sent_at") else record.get("at")
                    sent_at = float(raw_at or 0)
                else:
                    jkey, sent_at = None, 0.0
                next_files[name] = (fstamp, jkey, sent_at)
            if jkey:
                found[jkey] = sent_at
        return next_files, found

    def relayed_at(self, job) -> float:
        """When ``job``'s conclusion went to the top level of the private chat (seconds); 0 when it did not."""
        key = job_key(str(job.get("message_id") or ""), job.get("job_id") or "")
        with self._lock:
            return self.relays.get(key, 0.0)

    def handed(self, state, job, *, label=None, project=None, member=None) -> list:
        """[{key, kind, number, title, project_key, how}] the butler's ``job`` handed the owner's words to: ``kind`` "topic" (``how``
        start, send or fork) or "lead" (a project's lead, ``project_key`` its project; ``how`` send). ``label(topic)``, ``project(pid)``
        (its record) and ``member(topic)`` (its TopicProject) are board_read.topic_label, projects.read_record and
        projects.topic_project unless a caller keeps them (app/web_collect.py: the butler's turns are built every look it runs)."""
        label = label or (lambda topic: board_read.topic_label(state, topic))
        project = project or (lambda pid: projects.read_record(state, pid))
        member = member or (lambda topic: projects.topic_project(state, topic))
        key = job_key(str(job.get("message_id") or ""), job.get("job_id") or "")
        with self._lock:
            rows = tuple(self.opened.get(key, ()))
        out, seen = [], set()
        for record in rows:
            lead = str(record.get("lead_topic_id") or "")
            if lead:
                pid = str(record.get("project_id") or "")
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
