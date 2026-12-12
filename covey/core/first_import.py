"""首次导入, its first part (no model, nothing sent to Feishu): a new deployment reads the owner's own Claude Code and Codex
sessions of the last DAYS days on this machine (core/agent_history.py) and takes, at once, without asking:

- 本机历史检索: core/history_index.py ``build`` and its wrapper, so the butler's ``history_search`` and each topic can find what
  was done before from the first day (./install names the wrapper in a new service's COVEY_HISTORY_CMD);
- 常用路径: the directories the sessions ran in, a worktree folded into its main checkout, used on MIN_DAYS days or more (or
  BUSY_TURNS turns in one; a directory that is no git checkout on DIR_DAYS days: a run's output, a fixture is not), the most
  used first (distinct days, then turns, then the latest), at most MAX_REPOS, each one core/path_memory.py ``eligible`` lets
  in, written by ``add`` as ``import`` with its 用途 from its own guide.

What one run took is its batch, ``<state>/import/<batch>.json`` (``run``): its counts, Claude Code's own keeping of sessions
(core/claude_retention.py: a Claude Code left at its default keeps 30 days, so a look of 90 finds no older ones of it), and each
常用路径 change (core/path_memory.py ``Done``) so that ``undo`` takes the batch back: each entry not changed since out again
(one changed since stays, said), the index and its wrapper deleted. A state directory that has a batch done is not imported again
unless asked (``again``). ``./install`` starts ``run`` in the background once the service is up (service/installer.py
``start_import``, ``--no-import`` skips it); ``bin/covey_import.py`` runs it by hand. Standard library only."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from covey.core import agent_history, claude_retention, history_index, path_memory, repomap, topic_repos
from covey.core.path_probe import PROBE_SECONDS, project_of
from covey.core.state import write_json

DIR = "import"
DAYS = agent_history.DAYS
MAX_REPOS = 20
MIN_TURNS = 2
MIN_DAYS = 2  # A directory used on one day only is noted when it was used BUSY_TURNS times that day.
BUSY_TURNS = 10
DIR_DAYS = 3  # A directory that is no git checkout (one with a guide of its own) is noted when used on this many days.
RUNNING, DONE, UNDONE, FAILED = "running", "done", "undone", "failed"


def folder(state_dir) -> Path:
    return Path(state_dir) / DIR


CARD = "card.json"  # The 首次导入 card's record (app/panels/first_import.py): sent once a deployment, its state and what a click took.


def card_path(state_dir) -> Path:
    return folder(state_dir) / CARD


def card_lock(state_dir):
    """The card record's lock: held only to read and write it, never across a Feishu call (rule 1)."""
    from covey.core.locks import resource_lock
    return resource_lock("first-import-card", str(card_path(state_dir)))


def read_card(state_dir) -> dict:
    from covey.core.state import read_object
    return read_object(card_path(state_dir))


def update_card(state_dir, change) -> dict:
    """The card record after ``change(record)``, which returns the new record, or None to leave it as it is."""
    from covey.core.state import read_for_write
    with card_lock(state_dir):
        record = read_for_write(card_path(state_dir))  # Unreadable: nothing written over it.
        changed = change(record)
        if changed is None:
            return record
        folder(state_dir).mkdir(parents=True, exist_ok=True)
        write_json(card_path(state_dir), changed, ensure_ascii=False)
        return changed


def batches(state_dir) -> list[dict]:
    """The batches of this state directory, newest first."""
    found = []
    for path in sorted(folder(state_dir).glob("imp-*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            found.append(data)
    return found


def latest(state_dir) -> dict | None:
    found = batches(state_dir)
    return found[0] if found else None


def _main_checkout(top) -> str:
    """The main checkout a linked worktree ``top`` was added from ('' when its ``.git`` file does not say)."""
    try:
        text = (Path(top) / ".git").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if not text.startswith("gitdir:"):
        return ""
    gitdir = os.path.normpath(os.path.join(top, text.split(":", 1)[1].strip()))
    marker = os.sep + ".git" + os.sep + "worktrees" + os.sep
    return gitdir.split(marker, 1)[0] if marker in gitdir else ""


def fold(cwd, *, timeout=PROBE_SECONDS) -> tuple[str, str]:
    """(path, kind) of the project a session's ``cwd`` belongs to: its git checkout's top (a worktree's main checkout), kind
    git; or the directory with a guide of its own, kind dir; ('', '') when it is gone, has neither, or the disk did not answer."""
    project = project_of(cwd, timeout=timeout)
    if not project:
        return "", ""
    if project.get("linked"):
        return _main_checkout(project["path"]), "git"
    return os.path.normpath(project["path"]), project.get("kind") or "git"


def tally(turns) -> dict:
    """{cwd: {turns, days, last}} of ``turns`` (core/agent_history.py turns or the index's rows)."""
    found = {}
    for turn in turns:
        cwd = turn.get("cwd") or ""
        if not cwd.startswith("/"):
            continue
        row = found.setdefault(cwd, {"turns": 0, "days": set(), "last": ""})
        row["turns"] += 1
        row["days"].add((turn.get("ts") or "")[:10])
        row["last"] = max(row["last"], turn.get("ts") or "")
    return found


def _indexed_tally(state_dir) -> dict:
    """``tally`` of the index's live turns, read by SQL (the index has them all)."""
    path = history_index.db_path(state_dir)
    if not path.is_file():
        return {}
    conn = history_index.connect(path)
    try:
        rows = conn.execute("SELECT cwd, ts FROM turns WHERE dead=0").fetchall()
    finally:
        conn.close()
    return tally({"cwd": cwd, "ts": ts} for cwd, ts in rows)


def used(row) -> bool:
    """Whether a project ``row`` ({kind, turns, days: set}) was used enough to be noted."""
    days = len(row["days"])
    if row["turns"] < MIN_TURNS:
        return False
    if row.get("kind") == "dir":
        return days >= DIR_DAYS
    return days >= MIN_DAYS or row["turns"] >= BUSY_TURNS


def candidates(state_dir, counts, *, home="", limit=MAX_REPOS, timeout=PROBE_SECONDS) -> list[dict]:
    """The directories to note, most used first: {path, turns, days, last} after folding each cwd into its project and
    leaving out what core/path_memory.py ``eligible`` refuses (the home or above it, the data root, temporary directories,
    worktrees, what the map lists already)."""
    projects = {}
    for cwd, row in counts.items():
        top, kind = fold(cwd, timeout=timeout)
        if not top or not os.path.isdir(top):
            continue
        merged = projects.setdefault(top, {"path": top, "kind": kind, "turns": 0, "days": set(), "last": ""})
        merged["turns"] += row["turns"]
        merged["days"] |= row["days"]
        merged["last"] = max(merged["last"], row["last"])
    try:
        listed = path_memory.listed_paths(repomap.read(state_dir))
    except (OSError, ValueError):
        listed = []
    skip = topic_repos.skip_roots(state_dir, home)
    found = [row for row in projects.values() if used(row)
             and not path_memory.eligible(row["path"], home=home, skip=skip, listed=listed)]
    found.sort(key=lambda row: row["last"], reverse=True)  # The latest first among equals (the sort below keeps it).
    found.sort(key=lambda row: (len(row["days"]), row["turns"]), reverse=True)
    return [{**row, "days": len(row["days"])} for row in found[:limit]]


def retention(environ=None) -> dict:
    """How long Claude Code keeps its sessions here (core/claude_retention.py check)."""
    return claude_retention.check(environ)


def _batch_id(now) -> str:
    return "imp-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now))


def _save(state_dir, record) -> None:
    folder(state_dir).mkdir(parents=True, exist_ok=True)
    write_json(folder(state_dir) / f"{record['batch']}.json", record, ensure_ascii=False, indent=1)


def run(state_dir, days=DAYS, *, environ=None, now=None, home="", data_root="", covey_command="", again=False,
        timeout=PROBE_SECONDS) -> dict:
    """Take the last ``days`` days of sessions into this state directory (the module's docstring) and say what was taken: the
    batch's record. A batch done before is the answer as it is unless ``again``. ``covey_command`` is the data root's
    ``covey`` (core/home.py's shim) the history wrapper calls; '' writes none (the index is then only for ``covey history``)."""
    stamp = time.time() if now is None else now
    before = latest(state_dir)
    if before and before.get("state") == DONE and not again:
        return {**before, "again": False}
    record = {"version": 1, "batch": _batch_id(stamp), "state": RUNNING, "started_at": stamp, "days": days,
              "retention": retention(environ), "repos": [], "history": {}, "notes": []}
    _save(state_dir, record)
    try:
        try:
            record["history"] = history_index.build(state_dir, days, environ=environ, now=stamp, data_root=data_root)
            counts = _indexed_tally(state_dir)
            if covey_command:
                history_index.write_wrapper(state_dir, covey_command)
        except (RuntimeError, history_index.Busy) as why:
            record["notes"].append(str(why))
            counts = tally(_parsed(state_dir, days, environ=environ, now=stamp, data_root=data_root))
        for row in candidates(state_dir, counts, home=home, timeout=timeout):
            try:
                done = path_memory.add(state_dir, row["path"], by="import", now=stamp, timeout=timeout)
            except path_memory.PathError as why:
                record["notes"].append(f"{row['path']}：{why}")
                continue
            if done.op == "add":
                record["repos"].append({**path_memory.to_dict(done), "turns": row["turns"], "days": row["days"]})
        record.update(state=DONE, finished_at=time.time())
    except Exception as exc:  # noqa: BLE001 - the record says how it ended; the install goes on either way
        record.update(state=FAILED, finished_at=time.time(), error=f"{type(exc).__name__}: {exc}")
    _save(state_dir, record)
    return record


def _parsed(state_dir, days, *, environ=None, now=None, data_root=""):
    """The turns of the sessions, read straight from the files (no index: this Python's SQLite has no FTS5)."""
    known = agent_history.covey_sessions(state_dir)
    for path, kind, _mtime, _size in agent_history.sources(days, environ=environ, now=now):
        try:
            found = list(agent_history.turns(path, kind))
        except Exception:  # noqa: BLE001 - a .zst without zstandard, a broken file
            continue
        if not agent_history.covey_session(found, data_root=data_root, known=known):
            yield from found


def undo(state_dir, batch=None) -> dict:
    """Take back ``batch`` (the latest by default): each 常用路径 it added that nobody changed since out again, the history
    index and its wrapper deleted. {batch, removed: [names], kept: [why], history: bool}; ValueError with no such batch."""
    found = next((item for item in batches(state_dir) if batch in (None, item.get("batch"))), None)
    if not found:
        raise ValueError("没有这次导入" if batch else "这里还没有导入过")
    removed, kept = [], []
    for item in found.get("repos") or []:
        done = path_memory.done_of(item)
        if done is None:
            continue
        try:
            path_memory.revert(state_dir, done)
            removed.append(done.name)
        except path_memory.PathError as why:
            kept.append(str(why))
    history = history_index.remove(state_dir)
    found.update(state=UNDONE, undone_at=time.time(), undo={"removed": removed, "kept": kept})
    _save(state_dir, found)
    return {"batch": found["batch"], "removed": removed, "kept": kept, "history": history}


def summary(record) -> list[str]:
    """What a batch took, in a few lines for the terminal (bin/covey_import.py, ./install)."""
    if not record:
        return ["还没有导入过。"]
    if record.get("state") == FAILED:
        return [f"首次导入没做完：{record.get('error', '')}"]
    if record.get("state") == UNDONE:
        return [f"导入 {record['batch']} 已撤销。"]
    history = record.get("history") or {}
    lines = [f"首次导入（{record['batch']}）：读了最近 {record.get('days')} 天本机的 Claude Code、Codex 会话"]
    if history:
        lines.append(f"    历史检索：{history.get('sessions', 0)} 个会话、{history.get('turns', 0)} 轮进了本机索引"
                     + (f"（跳过 Covey 自己跑的 {history['skipped_covey']} 个）" if history.get("skipped_covey") else ""))
    repos = record.get("repos") or []
    lines.append(f"    常用路径：记下 {len(repos)} 个" + (f"：{'、'.join(item['name'] for item in repos[:8])}"
                                                    + ("…" if len(repos) > 8 else "") if repos else ""))
    kept = (record.get("retention") or {}).get("days")
    if kept and kept < (record.get("days") or 0):
        lines.append(f"    Claude Code 只保留最近 {kept} 天的会话（它的 cleanupPeriodDays），更早的读不到")
    lines += [f"    注意：{note}" for note in (record.get("notes") or [])[:3]]
    lines.append(f"    撤销：python3 -B bin/covey_import.py undo --state-dir <状态目录> {record['batch']}")
    return lines


def main(argv=None) -> int:
    """``bin/covey_import.py run|plan|undo|status --state-dir S``."""
    import argparse
    import sys

    from covey.core.paths import data_home
    parser = argparse.ArgumentParser(prog="covey_import.py", description="首次导入：本机 Claude Code、Codex 会话 → 历史检索和常用路径")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, said in (("run", "导入（做过就不再做，除非 --again）"), ("plan", "只看会记下哪些常用路径，什么都不写"),
                       ("undo", "撤销一次导入（默认最近一次）"), ("status", "最近一次导入的情况")):
        one = sub.add_parser(name, help=said)
        one.add_argument("--state-dir", required=True, help="这个机器人的状态目录")
        one.add_argument("--json", action="store_true", help="输出 JSON")
        if name in ("run", "plan"):
            one.add_argument("--days", type=int, default=DAYS, help=f"看最近多少天的会话（默认 {DAYS}）")
            one.add_argument("--home", default="", help="主目录（它和它上面的目录不记进常用路径）")
            one.add_argument("--data-root", default="", help="数据根（在它下面跑的会话算 Covey 自己的；默认 COVEY_DATA_HOME）")
        if name == "run":
            one.add_argument("--covey", default="", help="数据根里的 covey 命令（历史检索的包装脚本调它；不给就不写包装脚本）")
            one.add_argument("--again", action="store_true", help="导入过也再导一次")
        if name == "undo":
            one.add_argument("batch", nargs="?", help="哪一次（imp-…，默认最近一次）")
    args = parser.parse_args(argv)
    if args.cmd in ("run", "plan"):
        root = args.data_root or str(data_home())
        if args.cmd == "plan":
            counts = tally(_parsed(args.state_dir, args.days, data_root=root))
            found = candidates(args.state_dir, counts, home=args.home)
            print(json.dumps(found, ensure_ascii=False) if args.json else
                  "\n".join([f"会记下 {len(found)} 个常用路径："] + [f"    {row['path']}（{row['days']} 天、{row['turns']} 轮）"
                                                                  for row in found]))
            return 0
        record = run(args.state_dir, args.days, home=args.home, data_root=root, covey_command=args.covey, again=args.again)
        print(json.dumps(record, ensure_ascii=False) if args.json else "\n".join(summary(record)))
        return 0 if record.get("state") == DONE else 1
    if args.cmd == "undo":
        try:
            done = undo(args.state_dir, args.batch)
        except ValueError as why:
            print(str(why), file=sys.stderr)
            return 1
        print(json.dumps(done, ensure_ascii=False) if args.json else
              f"已撤销 {done['batch']}：去掉常用路径 {len(done['removed'])} 个" + ("，删了历史索引" if done["history"] else "")
              + "".join(f"\n    没撤：{why}" for why in done["kept"]))
        return 0
    record = latest(args.state_dir)
    print(json.dumps(record, ensure_ascii=False) if args.json else "\n".join(summary(record)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
