"""常用路径 on a turn's answer card (T994): the receipt of what the owner asked of the map, the light hint of an empty map,
and what his clicks on them do.

- ``collect`` (app/turns/detached.py after_job, once a turn has ended; never in a task runner): the turn's ``covey repo add|set|
  remove`` (core/topic_repos.py ``edits``, written by core/repomap.py ``asked_edit``) are done through core/path_memory.py when
  the turn was the owner's own (ended well, his words, his chat, not a 代答 topic), each a line in the job record's
  ``repo_notes``; the project directories the owner named in his words go into the observation ledger (core/path_ledger.py,
  ``mention``), and the one line of what a repository of the map without a 用途 is for that the turn wrote in its checkpoint's
  ``repo_purposes`` (``purposes``, T1098: the ledger's ``purposes``, a draft of 整理记忆's 补用途); and while the map is empty, at most core/path_ledger.py HINT_LIMIT times in all, the first project the turn
  named or worked in that the map does not list gets one line "发现新仓库 foo，要记进记忆里的常用路径吗？" with 记下 and 不用
  (no question card: it waits for nobody). Never for the butler's own topic (its card is its task card).
- The lines go with the turn's memory lines (app/memory/memory_collect.py ``show``, cards/answer_card.py memory_element, one
  element at the bottom): "已记下常用路径：foo（推荐服务）" with 不对 (``revert``) and, with the web page on, 去工作空间
  (``/settings/workspace?path=foo``; the old ``/settings/memory/paths?path=foo`` of the cards sent before still gets there).
- The clicks keep the memory lines' kinds (no kind is new): 不对 (``bridge_memory_wrong``, app/memory/memory_collect.py undo) on a
  receipt takes the change back while nobody changed the entry since, on a hint it is 不用 (the path on the ledger's ignored
  list, never hinted or proposed again); 采纳's kind (``bridge_memory_pin``, app/memory/memory_collect.py accept_click) on a hint is
  记下: the path into the map with the 用途 its guide says (core/path_memory.py describe), the line a receipt then.
- The butler's tool ``repos_edit`` (app/butler/butler_tools.py, core/butler_tool_specs.py) does the same three changes at once through
  ``apply_edit``: its receipt in the tool's answer and a line in the butler job's ``repo_notes``.

Never raises into the turn's ending: a failure is a log line.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from covey.app.turns import answer_cards
from covey.cards.answer_card import memory_element
from covey.core import home as homes
from covey.core import memory, path_ledger, path_memory, repomap, topic_repos, turn_source
from covey.core.butler import is_butler_topic
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.checkpoint import checkpoint_repo_purposes, read_checkpoint
from covey.core.state import read_json
from covey.core.text import redact
from covey.core.topics import proxy_topic, topic_file

NOTES = "repo_notes"  # The job record's lines of 常用路径 (cards/answer_card.py memory_element draws them).
DONE_MARK = "repo_collected"  # The job record's: ``collect`` ran for it (once a job).
ENTRY = "path:"  # A line's ``entry_id`` (the clicks' value) starts so.
PER_TURN = 3  # The ``covey repo`` changes a turn may make.
MENTIONS = 5  # The paths of the owner's words looked at, a turn.
ENDED_WELL = ("done", "waiting_user")
# The kinds of a line (cards/answer_card.py PATH_LINES draws them): a change done (不对 takes it back), one that changed
# nothing, one refused, one taken back, a hint (记下 / 不用), a hint turned down, a change 不对 could not take back.
DONE, SAME, FAILED, UNDONE, HINT, IGNORED, STUCK = ("path_done", "path_same", "path_failed", "path_undone", "path_hint",
                                                    "path_ignored", "path_stuck")


def is_path(entry_id) -> bool:
    return str(entry_id or "").startswith(ENTRY)


def home_of(ctx) -> str:
    """The home ``ctx``'s topic works from (core/home.py of): the map file its rules name is the one rendered after a
    change (``repos.md`` of the home it started in); the service's ``default_workdir`` when it cannot be had."""
    try:
        return str(homes.of(ctx))
    except Exception:  # noqa: BLE001 - no home known: the map's file only
        return str(getattr(ctx, "default_workdir", "") or "")


def _start(state, home):
    from covey.app.launch.workspace_manager import derived_repos
    return lambda: derived_repos(state, home)


def refused(runtime, ctx, job, record) -> str:
    """Why the turn's ``covey repo`` changes are not done; '' when they may be: the owner's own turn that ended well."""
    chat = str(record.get("chat_id") or getattr(job, "chat_id", ""))
    if record.get("status") not in ENDED_WELL:
        return "not-finished"
    if not turn_source.behavior(job, record).owner_words:
        return "not-owner-words"
    if not runtime.access.owner_turn(chat, str(record.get("sender_id") or getattr(job, "sender_id", "") or "")):
        return "not-owner"
    if proxy_topic(ctx):
        return "proxy"
    return ""


def apply_edit(state, home, item, index, *, now=None) -> dict:
    """One change ``item`` ({op add|set|remove, path?, key?, note?, status?}) done: its line ({kind, entry_id, text, name?, done?})."""
    op, entry = str(item.get("op") or ""), f"{ENTRY}{index}"
    try:
        if op == "add":
            done = path_memory.add(state, str(item.get("path") or ""), note=str(item.get("note") or ""),
                                   start=_start(state, home), now=now)
        elif op == "set":
            done = path_memory.edit(state, str(item.get("key") or ""), note=item.get("note") if "note" in item else None,
                                    status=item.get("status"), start=_start(state, home))
        elif op == "remove":
            done = path_memory.remove(state, str(item.get("key") or ""), start=_start(state, home))
        else:
            return {}
    except path_memory.PathError as exc:
        return {"kind": FAILED, "entry_id": entry, "text": f"常用路径没改：{exc}"}
    repomap.render(state, home)
    same = done.before == done.after
    return {"kind": SAME if same else DONE, "entry_id": entry, "text": done.words, "name": done.name,
            **({} if same else {"done": path_memory.to_dict(done)})}


def _mentions(text) -> list[str]:
    found = []
    for token in topic_repos.ABSOLUTE.findall(str(text or "")):
        token = os.path.normpath(token.rstrip("。，、；：,.;:)）」』\"'"))
        if token not in found:
            found.append(token)
        if len(found) >= MENTIONS:
            break
    return found


def _candidates(state, home, record, words) -> tuple[list, list]:
    """(the rows the owner's words named, for the ledger; the hint's candidates in order: named, written, read), each
    {path, name, kind, how} of a project the map does not list and may take (core/path_memory.py eligible)."""
    repos = repomap.read(state)
    listed, ignored = path_memory.listed_paths(repos), path_ledger.ignored(state)
    skip = topic_repos.skip_roots(state, home) if home else ()
    patterns = repomap.exclude(state)
    named = []
    for where in _mentions(words):
        project = path_memory.project_of(where)
        if project is None:
            continue
        top = os.path.normpath(project["path"])
        if path_memory.eligible(top, home=home, skip=skip, listed=listed, ignored=ignored, patterns=patterns,
                                linked=project["linked"]):
            continue
        if all(row["path"] != top for row in named):
            named.append({"path": top, "name": os.path.basename(top), "kind": project["kind"], "how": "mention"})
    seen = path_ledger.seen_in(state, str(record.get("key") or ""))
    worked = [row for row in sorted(seen, key=lambda row: -int(row.get("writes") or 0))
              if not path_memory.eligible(row["path"], home=home, skip=skip, listed=listed, ignored=ignored, patterns=patterns)]
    return named, [*named, *({**row, "how": "write" if row.get("writes") else "read"} for row in worked)]


def _hint(state, record, candidates, now) -> dict:
    """The line of a light hint for the first of ``candidates`` one may go out for (core/path_ledger.py hint), {} for none."""
    for row in candidates:
        if path_ledger.hint(state, row["path"], now=now):
            word = repomap.KIND_WORDS.get(row.get("kind"), "仓库")
            return {"kind": HINT, "entry_id": f"{ENTRY}hint", "path": row["path"], "name": row["name"],
                    "repo_kind": row.get("kind") or "git",
                    "text": f"发现新{word} {row['name']}，要记进记忆里的常用路径吗？"}
    return {}


def collect(runtime, messenger, job, ctx, *, now=None) -> None:
    """The turn's 常用路径 lines (the module's docstring), once a job (the record marked ``repo_collected`` once it had a change
    to do or a line to show; a turn with neither is not written again); nothing on a device's turn. Never raises."""
    if getattr(ctx, "device", ""):
        return
    try:
        record = find_job_record(ctx.state_dir, str(getattr(job, "message_id", "") or ""))
        if not record or record.get(DONE_MARK):
            return
        stamp = time.time() if now is None else now
        state, home = ctx.state_dir, home_of(ctx)
        notes = [dict(note) for note in record.get(NOTES) or () if isinstance(note, dict)]  # The butler tool's.
        task_dir = topic_repos.task_dir_of(state, job)
        wanted = topic_repos.edits(task_dir) if task_dir is not None else []
        why = refused(runtime, ctx, job, record)
        if wanted and why:
            runtime.log(f"repo map changes ignored reason={why} job=#{record.get('job_id')}")
        elif wanted:
            start = len(notes)
            for index, item in enumerate(wanted[:PER_TURN]):
                note = apply_edit(state, home, item, start + index, now=stamp)
                if note:
                    notes.append(note)
            runtime.log(f"repo map changes done={sum(1 for n in notes if n.get('kind') == DONE)} of {len(wanted)} "
                        f"job=#{record.get('job_id')}")
        if not why:
            from covey.app.memory.memory_turn import owner_words
            topic = str(record.get("topic_id") or getattr(job, "topic_id", "") or "")
            named, candidates = _candidates(state, home, record, owner_words(record, state))
            if named:
                path_ledger.observe(state, named, topic=topic, job=str(record.get("key") or ""), now=stamp)
            kept = purposes(state, record, topic, now=stamp)
            if kept:
                runtime.log(f"repo purposes kept={kept} job=#{record.get('job_id')}")
            butler = is_butler_topic(topic, str(record.get("chat_id") or ""))
            if (memory.enabled() and not butler and candidates and not repomap.read(state)
                    and path_ledger.hints_left(state)):
                line = _hint(state, record, candidates, stamp)
                if line:
                    notes.append(line)
                    runtime.log(f"repo map hint shown kind={line['repo_kind']} job=#{record.get('job_id')}")
        if not notes and not wanted:
            return  # Nothing to say: the record is not written again (most turns).
        upsert_job_record(state, str(record["key"]), **{NOTES: notes, DONE_MARK: 1})
        if notes:
            show(ctx, messenger, {**record, NOTES: notes}, runtime.log)
    except Exception as exc:  # noqa: BLE001 - the turn's ending goes on
        runtime.log(f"repo map lines failed job=#{getattr(job, 'job_id', '?')}: {type(exc).__name__}")


def purposes(state, record, topic, *, now=None) -> int:
    """The checkpoint's ``repo_purposes`` of the turn ``record`` (core/checkpoint.py checkpoint_repo_purposes: what a
    repository is for, asked by app/turns/repos_turn.py REPO_NOTE_RULE) kept in the observation ledger (core/path_ledger.py
    ``purposes``) for 整理记忆's 补用途: only of a repository the topic ``topic`` uses (its directory or its worktree, taken as
    the repository) that 常用路径 lists with no 用途 and not on a device, never a line that looks like a secret. How many."""
    given = checkpoint_repo_purposes(read_checkpoint(Path(record["checkpoint_path"]))) if record.get("checkpoint_path") else []
    if not given or not topic:
        return 0
    try:
        data = read_json(topic_file(state, topic))
    except (OSError, ValueError):
        return 0
    used = {}
    for entry in topic_repos.of_topic(data if isinstance(data, dict) else {}):
        for where in (entry.path, entry.worktree):
            if where:
                used[os.path.normpath(where)] = os.path.normpath(entry.path)
    empty = {os.path.normpath(repo.path) for repo in repomap.read(state) if not repo.device and not repo.note.strip()}
    rows = []
    for row in given:
        where = used.get(row["path"])
        if where in empty and redact(row["note"]) == row["note"] and all(where != done["path"] for done in rows):
            rows.append({"path": where, "note": row["note"]})
    return path_ledger.purpose(state, rows, topic=topic, job=str(record.get("key") or ""), now=now) if rows else 0


def lines_of(record) -> list:
    """The lines at the bottom of the job ``record``'s answer card, as app/memory/memory_collect.py show draws them: the memory's
    (``memory_notes``), the lead's (``lead_notes``), then these (``repo_notes``)."""
    return [note for field in ("memory_notes", "lead_notes", NOTES) for note in record.get(field) or () if isinstance(note, dict)]


def show(ctx, messenger, record, log) -> None:
    """The job's lines (``lines_of``) put on its answer cards (cards/answer_card.py memory_element, app/turns/answer_cards.py put_memory)."""
    element = memory_element(lines_of(record), str(record.get("topic_id") or ""), str(record.get("job_id") or ""))
    if element is not None and messenger is not None:
        answer_cards.put_memory(ctx.state_dir, ctx.profile, messenger, str(record["key"]), element, log,
                                answer_message_id=str(record.get("answer_message_id") or ""))


def _note(record, entry_id):
    notes = [dict(note) for note in record.get(NOTES) or () if isinstance(note, dict)]
    found = next((note for note in notes if note.get("entry_id") == entry_id), None)
    return notes, found


def take_back(state, home, record, entry_id):
    """不对 on the line ``entry_id`` of the job ``record``: a change taken back (``path_memory.revert``), a hint turned down
    (不用: the ledger's ignored list). The job's lines as they are now; None when there is no such line still to take back."""
    notes, note = _note(record, entry_id)
    if note is None or note.get("kind") not in (DONE, HINT):
        return None
    if note["kind"] == HINT:
        path_ledger.ignore(state, note.get("path"))
        note.update(kind=IGNORED, text=f"不再提醒：{note.get('name') or note.get('path')}")
    else:
        done = path_memory.done_of(note.get("done"))
        try:
            if done is None:
                raise path_memory.PathError("这一条读不出改了什么")
            words = path_memory.revert(state, done)
            repomap.render(state, home)
            note.update(kind=UNDONE, text=words)
        except path_memory.PathError as exc:
            note.update(kind=STUCK, text=f"{note.get('text')} · 没撤销成：{exc}")
    upsert_job_record(state, str(record["key"]), **{NOTES: notes})
    return notes


def adopt(state, home, record, entry_id, *, now=None):
    """记下 on the hint ``entry_id`` of the job ``record``: the path into the map (core/path_memory.py add, its 用途 from its
    guide), the line its receipt. The job's lines now; None when there is no hint still waiting there."""
    notes, note = _note(record, entry_id)
    if note is None or note.get("kind") != HINT:
        return None
    try:
        done = path_memory.add(state, str(note.get("path") or ""), start=_start(state, home), now=now)
        repomap.render(state, home)
        note.update(kind=DONE if done.before != done.after else SAME, text=done.words, name=done.name,
                    done=path_memory.to_dict(done))
    except path_memory.PathError as exc:
        note.update(kind=FAILED, text=f"没记下：{exc}")
    upsert_job_record(state, str(record["key"]), **{NOTES: notes})
    return notes
