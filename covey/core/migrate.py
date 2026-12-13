"""One-time migrations of old records, so the code that reads records needs no compat branch for them.

``migrate`` runs at the Bridge's start before any event is handled (app/unified.py) and in maintenance
``--apply`` (core/maintenance.py ``maintain``), so a deployer who skips releases is migrated before any reader
runs. Each step is marked done in <state>/migrations.json once every record it touches is done; from then on
it is one read of that file. Until then it runs again from the top: each file is written whole (an atomic
replace) under the lock its writer holds, and only when it is still missing, so a run cut short resumes where
it stopped. Nobody sees a change: the records keep what older releases read.

- desk-retire: a front-desk topic (前台话题: one the butler opened with main-thread.json's desk_topics on in
  an older release, registered by an empty file <state>/main-thread/desk/<topic_id>) is frozen: its topic.json gets
  ``retired: "desk"`` (core/topics.py RETIRED_DESK), every field it had kept, and nothing goes into it from then on
  (core/topics.py retired_topic). The registry stays as it is; no current release adds to it.
- redaction-default: the 脱敏 tab's 新话题默认开 (<state>/redaction/config.json ``default_on``) and the 新话题 page's 脱敏
  row (main-thread.json ``topic_defaults.redaction``) were two defaults in older releases, the launch card's and
  the butler's topics'. One is left, the row: a ``default_on`` true sets it on, once. config.json keeps its value for
  an older release.
- project-joined: a project's record says when each member topic came in (``joined``, core/projects.py add_member).
  An older record has none: a member gets the start of its first task the 专项卡 counted (``token_jobs``:
  the tasks that ended once it was in). With none counted, no task of it has ended since it came in: it gets the time of the
  migration, unless ``token_jobs`` is full (its oldest keys dropped), then the project's ``created_at``. The web page's
  专项报告 counts a member's turns from then, as the 专项卡 does; without it the turns of members from before they came in
  were counted too.
- redaction-stand-in: a term list's rows held a ``stand_in`` (<state>/redaction/config.json) in older releases: the
  owner's own stand-in, an older version's, or "" for the automatic one. Every term goes out as its automatic stand-in now
  (core/redaction.py): the list is written again without them (``anywhere`` stays), once. An older release reads a row
  without one as automatic.
"""
from __future__ import annotations

import time
from pathlib import Path

from covey.core import butler_settings, projects, redaction
from covey.core.jobs import find_job_record
from covey.core.locks import LOCK, resource_lock
from covey.core.state import epoch_seconds, read_object, write_json

MIGRATIONS = "migrations.json"
DESK_RETIRE = "desk-retire"
REDACTION_DEFAULT = "redaction-default"
PROJECT_JOINED = "project-joined"
REDACTION_STAND_IN = "redaction-stand-in"
DESK_REGISTRY = Path("main-thread") / "desk"  # One empty file per front-desk topic id (older releases).
RETIRED, RETIRED_DESK = "retired", "desk"  # topic.json's key and value (core/topics.py RETIRED_DESK).
FAILED_KEYS = 20  # Keys named in the summary line per step.


def done(state_dir: Path) -> dict:
    """The steps marked done in ``state_dir`` (name -> what it did)."""
    return {name: value for name, value in read_object(Path(state_dir) / MIGRATIONS).items()
            if name in STEPS and isinstance(value, dict) and value.get("done")}


def _mark(state_dir: Path, name: str, value: dict) -> None:
    path = Path(state_dir) / MIGRATIONS
    with resource_lock("migrations", str(path.absolute())):
        write_json(path, {**read_object(path), name: value}, ensure_ascii=False, indent=2, sort_keys=True)


def pending(state_dir: Path) -> dict:
    """What the steps not marked done would still do (step -> records), reading only: maintenance --dry-run."""
    state_dir = Path(state_dir)
    finished = done(state_dir)
    return {name: still(state_dir) for name, (_, still) in STEPS.items() if name not in finished}


def _desk_topics(state_dir: Path):
    """(topic id, its topic.json path) of each registered front-desk topic whose topic.json is there."""
    folder = Path(state_dir) / DESK_REGISTRY
    for entry in sorted(folder.iterdir()) if folder.is_dir() else ():
        name = entry.name
        if name.startswith(".") or "/" in name or not entry.is_file():
            continue
        path = Path(state_dir) / "topics" / name / "topic.json"
        if path.is_file():
            yield name, path


def retire_desk_topics(state_dir: Path) -> tuple[int, list[str]]:
    """Mark each registered front-desk topic's topic.json retired (``RETIRED``), once: (files written, ids of the
    topics it could not write). One already marked, or whose topic.json is gone or unreadable (no route reaches
    it), is left alone."""
    written, failed = 0, []
    for topic_id, path in _desk_topics(state_dir):
        try:
            with LOCK:  # The lock topic.json's writers hold (core/topics.py bind_topic).
                data = read_object(path)
                if not data or data.get(RETIRED) == RETIRED_DESK:
                    continue
                write_json(path, {**data, RETIRED: RETIRED_DESK}, ensure_ascii=False, indent=2)
            written += 1
        except Exception:
            failed.append(topic_id)
    return written, failed


def _desk_left(state_dir: Path) -> int:
    """The registered front-desk topics not marked retired yet."""
    return sum(1 for _, path in _desk_topics(state_dir)
               if (data := read_object(path)) and data.get(RETIRED) != RETIRED_DESK)


def migrate(state_dir: Path, log=None) -> dict:
    """Run the steps not marked done in ``state_dir``; what each did. ``log`` gets one summary line when one ran,
    naming the first records a step could not write."""
    state_dir = Path(state_dir)
    finished = done(state_dir)
    summary, unwritten = {}, {}
    started = time.monotonic()
    for name, (run, _) in STEPS.items():
        if name in finished:
            continue
        written, failed = run(state_dir)
        summary[name] = {"written": written, "failed": len(failed)}
        if failed:
            unwritten[name] = failed
        else:
            _mark(state_dir, name, {"done": True, "at": int(time.time()), "written": written})
    if summary and log is not None:
        log("record migrations " + " ".join(f"{name}:" + ",".join(f"{key}={value}" for key, value in facts.items())
                                             for name, facts in summary.items())
            + f" elapsed_ms={(time.monotonic() - started) * 1000:.0f}"
            + "".join(f" {name}:failed_keys=" + ",".join(keys[:FAILED_KEYS])
                      + (f",+{len(keys) - FAILED_KEYS}" if len(keys) > FAILED_KEYS else "")
                      for name, keys in unwritten.items()))
    return summary


def _redaction_default_left(state_dir: Path) -> int:
    """1 when config.json's ``default_on`` is on and the 新话题 page's 脱敏 is not, else 0."""
    try:
        return int(redaction.default_on(state_dir) and not butler_settings.load(state_dir).topic_defaults.redaction)
    except Exception:  # noqa: BLE001 - unreadable: nothing to carry over
        return 0


def merge_redaction_default(state_dir: Path) -> tuple[int, list[str]]:
    """The 新话题 page's 脱敏 on where ``default_on`` was: (files written, [] or the file it could not write)."""
    if not _redaction_default_left(state_dir):
        return 0, []
    try:
        butler_settings.merge_topic_defaults(state_dir, redaction=True)
    except Exception:  # noqa: BLE001 - tried again at the next start
        return 0, [butler_settings.FILE]
    return 1, []


def _unjoined(state_dir: Path) -> list:
    """[(project record, its member topics with no ``joined`` time)] of the projects that have such a member."""
    found = []
    for record in projects.records(state_dir):
        missing = [topic for topic in record.get("threads") or () if projects.joined_at(record, topic) is None]
        if missing:
            found.append((record, missing))
    return found


def _joined_left(state_dir: Path) -> int:
    return len(_unjoined(state_dir))


def stamp_joined(state_dir: Path) -> tuple[int, list[str]]:
    """``joined`` for the members a project's record has no time for: (records written, ids of those it could not write)."""
    written, failed = 0, []
    for record, missing in _unjoined(state_dir):
        first = {}
        for key in record.get("token_jobs") or ():
            job = find_job_record(state_dir, str(key)) or {}
            topic, began = job.get("topic_id"), epoch_seconds(job.get("created_at"))
            if topic in missing and began and began < first.get(topic, float("inf")):
                first[topic] = began
        full = len(record.get("token_jobs") or ()) >= projects.TOKEN_JOBS_KEPT
        start = (record.get("created_at") if isinstance(record.get("created_at"), (int, float)) else 0) if full else time.time()

        def change(current, first=first, start=start):
            joined = current.get("joined") if isinstance(current.get("joined"), dict) else {}
            added = {topic: round(first.get(topic) or start, 3) for topic in current.get("threads") or ()
                     if projects.joined_at(current, topic) is None and (first.get(topic) or start)}
            if added:
                current["joined"] = {**joined, **added}
        try:
            projects.update(state_dir, record["id"], change)
            written += 1
        except Exception:  # noqa: BLE001 - tried again at the next start
            failed.append(str(record.get("id")))
    return written, failed


def _stand_ins_left(state_dir: Path) -> int:
    """1 when config.json's rows still hold a ``stand_in``, else 0 (none, or a list that cannot be read: a redacted turn
    then fails as it would)."""
    rows = read_object(redaction.config_path(state_dir)).get("terms")
    return int(isinstance(rows, list) and any(isinstance(row, dict) and "stand_in" in row for row in rows))


def drop_stand_ins(state_dir: Path) -> tuple[int, list[str]]:
    """config.json written again without its rows' ``stand_in``: (files written, [] or the file it could not write)."""
    if not _stand_ins_left(state_dir):
        return 0, []
    try:
        redaction.update_config(state_dir, lambda config: None)
    except Exception:  # noqa: BLE001 - tried again at the next start
        return 0, ["redaction/config.json"]
    return 1, []


# The steps in the order they run: name -> (what it does: files written and the keys of the records it could not
# write; what it would still do: records, reading only). A new step is one more row.
STEPS = {DESK_RETIRE: (retire_desk_topics, _desk_left),
         REDACTION_DEFAULT: (merge_redaction_default, _redaction_default_left), PROJECT_JOINED: (stamp_joined, _joined_left),
         REDACTION_STAND_IN: (drop_stand_ins, _stand_ins_left)}
