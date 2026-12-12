"""本机历史检索: an index of the owner's own Claude Code and Codex sessions (core/agent_history.py), made by 首次导入
(core/first_import.py) and kept up by ``build`` again, that the butler's ``history_search`` and each topic's history command ask
in a service ./install registered without a COVEY_HISTORY_CMD of its own (service/installer.py ``history_command`` names this
index's wrapper there).

One SQLite file, ``<state>/history/index.sqlite``, with SQLite's own full-text search (FTS5; a Python whose SQLite has none
gets no index, said): a turn's card (when, where, request, steps, conclusion) and its windows (WINDOW characters each) are
searched by words (Chinese two characters at a time, a path or command also as one word), the two lists fused (reciprocal rank)
and one request kept once, grouped by the session file. What is stored is the turns' text with what looks like a secret hidden
(``scrub``: core/text.py ``redact`` and the token shapes of TOKEN), never a session file whole; the index stays on this machine.
``build`` reads only files that changed since it last did (size and mtime), newest first. The command a Harness runs is the
wrapper ``<state>/history/covey-history`` (``write_wrapper``), which calls the data root's ``covey history`` (core/home.py's
shim, pointed at each new release by a deploy) with this state directory: ``search [--workspace W] [--since Nd] -- <query>``
(app/butler/butler_knowledge.py), at most OUTPUT_BYTES of text. Standard library only."""
from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import re
import sqlite3
import time
from pathlib import Path

from covey.core import agent_history
from covey.core.file_lock import open_lock
from covey.core.text import redact

DIR = "history"
DB = "index.sqlite"
WRAPPER = "covey-history"
OUTPUT_BYTES = 20 * 1024
SEARCH_SECONDS = 60  # The command's own limit (the Bridge waits 70, app/butler/butler_knowledge.py).
TOP = 100
EMPTY = "没有找到相关的历史轮次。换个说法，或少用几个词再试。"
TOK = re.compile(r"[a-z0-9][a-z0-9_.\-/]*|[一-鿿]+")
TOKEN = re.compile(r"\b(?:sk|ak|rk|pk|ghp|gho|ghs|xox[abprs]|glpat)[-_][A-Za-z0-9_\-]{12,}"
                   r"|\bAKIA[0-9A-Z]{16}\b|\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{6,}"
                   r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
                   r"|(?<=://)[^/\s:@]+:[^/\s@]+(?=@)", re.DOTALL)
SCHEMA = """
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, kind TEXT, size INT, mtime REAL);
CREATE TABLE IF NOT EXISTS turns(rid INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT, src TEXT, file TEXT, start INT, end INT,
  ts TEXT, cwd TEXT, ws TEXT, branch TEXT, session TEXT, request TEXT, steps TEXT, final TEXT, fp TEXT, card TEXT,
  dead INT DEFAULT 0);
CREATE INDEX IF NOT EXISTS turns_file ON turns(file);
CREATE INDEX IF NOT EXISTS turns_dead_ts ON turns(dead, ts);
CREATE TABLE IF NOT EXISTS windows(wid INTEGER PRIMARY KEY AUTOINCREMENT, rid INT, line INT, text TEXT);
CREATE INDEX IF NOT EXISTS windows_rid ON windows(rid);
CREATE VIRTUAL TABLE IF NOT EXISTS card_fts USING fts5(toks, content='', tokenize='unicode61 remove_diacritics 0');
CREATE VIRTUAL TABLE IF NOT EXISTS win_fts USING fts5(toks, content='', tokenize='unicode61 remove_diacritics 0');
CREATE VIRTUAL TABLE IF NOT EXISTS card_vocab USING fts5vocab(card_fts, 'row');
CREATE VIRTUAL TABLE IF NOT EXISTS win_vocab USING fts5vocab(win_fts, 'row');
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


class Busy(RuntimeError):
    """Another build of this index is running."""


def folder(state_dir) -> Path:
    return Path(state_dir) / DIR


def db_path(state_dir) -> Path:
    return folder(state_dir) / DB


def wrapper_path(state_dir) -> Path:
    return folder(state_dir) / WRAPPER


def fts_available() -> bool:
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        finally:
            conn.close()
        return True
    except sqlite3.Error:
        return False


def scrub(text) -> str:
    """``text`` with what looks like a secret hidden: core/text.py ``redact`` (token=, password:, Bearer …) and TOKEN's shapes
    (sk-…, ghp_…, AKIA…, JWTs, private key blocks, a URL's user:password)."""
    return TOKEN.sub("[已隐藏]", redact(text))


def analyze(text) -> list[str]:
    """Chinese two characters at a time; English, paths and commands by word (a path also as one word without separators)."""
    out = []
    for match in TOK.findall((text or "").lower()):
        if match[0] >= "一":
            out += [match[i:i + 2] for i in range(len(match) - 1)] if len(match) > 1 else [match]
        else:
            parts = [part for part in re.split(r"[_.\-/]+", match) if part]
            out += [part for part in parts if len(part) > 1]
            if len(parts) > 1 and len("".join(parts)) > 2:
                out.append("".join(parts))
    return out


def workspace(cwd) -> str:
    name = (cwd or "").rstrip("/").split("/")[-1]
    return re.sub(r"-20\d{6}-.*$", "", name) or "?"


def card(turn) -> str:
    return "\n".join([
        f"{turn['ts'][:16]} · {Path(turn['cwd']).name or '?'} · {turn['src']}",
        "请求：" + agent_history.short(turn["request"], 400),
        "做法：" + agent_history.short("；".join(turn["steps"]), 500),
        "结论：" + agent_history.short(turn["final"], 400)])


def connect(path, write=False):
    """A connection to the index whose sorts and temporary tables stay in memory: SQLite would put them in TMPDIR, which for
    the Bridge is its state directory's tmp/, and on a network file system (virtio_pfs) creating those files fails with
    "disk I/O error" (the 首次导入 card's ``ORDER BY ts`` scans in core/import_candidates.py)."""
    if write:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=60)
        try:
            conn.execute("PRAGMA temp_store = MEMORY")
            conn.executescript(SCHEMA)
        except Exception:
            conn.close()
            raise
        return conn
    conn = sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True, timeout=60)
    try:
        conn.execute("PRAGMA temp_store = MEMORY")
    except Exception:
        conn.close()
        raise
    return conn


@contextlib.contextmanager
def _build_lock(state_dir):
    folder(state_dir).mkdir(parents=True, exist_ok=True)
    try:
        fd = open_lock(folder(state_dir) / ".build.lock")  # In COVEY_LOCK_ROOT when set (docs/runtime-locks.md).
    except ValueError as exc:  # That directory refused here, as in a Harness's sandbox (repomap._bad_lock_root).
        raise Busy(f"建不了历史索引：本机运行锁目录 COVEY_LOCK_ROOT 在这里打不开（{exc}），见 docs/runtime-locks.md") from None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.ENOSYS, errno.ENOLCK, errno.EOPNOTSUPP):
                raise Busy(f"建不了历史索引：这里的文件系统不支持文件锁（{exc.strerror or exc}），服务要设 COVEY_LOCK_ROOT"
                           "（docs/runtime-locks.md）") from None
            raise Busy("另一个历史索引正在建") from None
        yield
    finally:
        os.close(fd)


def _insert(conn, turn):
    turn = {**turn, "request": scrub(turn["request"]), "final": scrub(turn["final"]),
            "steps": [scrub(step) for step in turn["steps"]]}
    text = card(turn)
    rid = conn.execute(
        "INSERT INTO turns(id,src,file,start,end,ts,cwd,ws,branch,session,request,steps,final,fp,card)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (turn["id"], turn["src"], turn["file"], turn["start"], turn["end"], turn["ts"], turn["cwd"], workspace(turn["cwd"]),
         turn.get("branch", ""), turn["session"], turn["request"], json.dumps(turn["steps"], ensure_ascii=False),
         turn["final"], turn["fp"], text)).lastrowid
    conn.execute("INSERT INTO card_fts(rowid, toks) VALUES(?,?)", (rid, " ".join(analyze(text))))
    for line, window in turn["windows"]:
        window = scrub(window)
        wid = conn.execute("INSERT INTO windows(rid,line,text) VALUES(?,?,?)", (rid, line, window)).lastrowid
        conn.execute("INSERT INTO win_fts(rowid, toks) VALUES(?,?)", (wid, " ".join(analyze(window))))


def build(state_dir, days=agent_history.DAYS, *, environ=None, now=None, data_root="", files=None) -> dict:
    """Index the session files changed in the last ``days`` that changed since the last build (``files``: the sources to
    read instead, core/agent_history.py ``sources``' rows); a file gone since is marked dead. Covey's own sessions
    (agent_history ``covey_session``) are left out. What it did: {files, turns, sessions, skipped_covey, zst_skipped,
    errors, seconds}; Busy while another build runs; RuntimeError when this Python's SQLite has no FTS5."""
    if not fts_available():
        raise RuntimeError("这台机器的 Python 自带的 SQLite 没有全文检索（FTS5），没有建历史索引")
    started = time.time()
    rows = agent_history.sources(days, environ=environ, now=now) if files is None else files
    known_sessions = agent_history.covey_sessions(state_dir)
    stats = {"files": 0, "turns": 0, "sessions": 0, "skipped_covey": 0, "zst_skipped": 0, "errors": 0}
    with _build_lock(state_dir):
        conn = connect(db_path(state_dir), write=True)
        try:
            known = {row[0]: row[1:] for row in conn.execute("SELECT path, size, mtime FROM files")}
            for path, kind, mtime, size in rows:
                key = str(path)
                if known.get(key) == (size, mtime):
                    continue
                try:
                    found = list(agent_history.turns(path, kind))
                except ImportError:
                    stats["zst_skipped"] += 1
                    continue
                except Exception:  # noqa: BLE001 - one broken file never stops the build
                    stats["errors"] += 1
                    continue
                conn.execute("UPDATE turns SET dead=1 WHERE file=? AND dead=0", (key,))
                if agent_history.covey_session(found, data_root=data_root, known=known_sessions):
                    stats["skipped_covey"] += 1
                else:
                    for turn in found:
                        _insert(conn, turn)
                    stats["turns"] += len(found)
                    stats["sessions"] += bool(found)
                stats["files"] += 1
                conn.execute("INSERT OR REPLACE INTO files(path,kind,size,mtime) VALUES(?,?,?,?)", (key, kind, size, mtime))
                if stats["files"] % 100 == 0:
                    conn.commit()
            for key in known:
                if not os.path.exists(key):
                    conn.execute("UPDATE turns SET dead=1 WHERE file=? AND dead=0", (key,))
                    conn.execute("DELETE FROM files WHERE path=?", (key,))
            live = conn.execute("SELECT count(*) FROM turns WHERE dead=0").fetchone()[0]
            windows = conn.execute("SELECT count(*) FROM windows").fetchone()[0]
            stats["seconds"] = round(time.time() - started, 1)
            info = {"built_at": time.strftime("%Y-%m-%d %H:%M:%S"), "live": live, "windows": windows, "days": days, **stats}
            conn.executemany("INSERT OR REPLACE INTO meta(k, v) VALUES(?,?)",
                             [(k, json.dumps(v, ensure_ascii=False)) for k, v in info.items()])
            conn.commit()
        finally:
            conn.close()
    return stats


def meta(state_dir) -> dict:
    """What the last build said ({} with no index)."""
    path = db_path(state_dir)
    if not path.is_file():
        return {}
    conn = None
    try:
        conn = connect(path)
        return {k: json.loads(v) for k, v in conn.execute("SELECT k, v FROM meta")}
    except (sqlite3.Error, OSError):
        return {}
    finally:
        if conn is not None:
            conn.close()


def counts(state_dir) -> dict:
    """{claude, codex: sessions, turns} of the index's live turns ({} with no index)."""
    path = db_path(state_dir)
    if not path.is_file():
        return {}
    conn = None
    try:
        conn = connect(path)
        found = {src: n for src, n in conn.execute(
            "SELECT src, count(DISTINCT session) FROM turns WHERE dead=0 GROUP BY src")}
        turns = conn.execute("SELECT count(*) FROM turns WHERE dead=0").fetchone()[0]
    except (sqlite3.Error, OSError):
        return {}
    finally:
        if conn is not None:
            conn.close()
    return {"claude": found.get("claude", 0), "codex": found.get("codex", 0), "turns": turns}


def _rank(conn, table, vocab, query, docs, limit):
    toks = list(dict.fromkeys(analyze(query)))
    if not toks:
        return []
    df = dict(conn.execute(f"SELECT term, doc FROM {vocab} WHERE term IN ({','.join('?' * len(toks))})", toks))
    keep = [tok for tok in toks if 0 < df.get(tok, 0) <= 0.2 * max(docs, 1)]
    if not keep:
        keep = sorted([tok for tok in toks if df.get(tok)], key=lambda tok: df[tok])[:3]
    if not keep:
        return []
    match = " OR ".join('"' + tok.replace('"', "") + '"' for tok in keep)
    return conn.execute(f"SELECT rowid FROM {table} WHERE {table} MATCH ? ORDER BY bm25({table}) LIMIT ?",
                        (match, limit)).fetchall()


def _fused(lists, k=60):
    score = {}
    for found in lists:
        for rank, item in enumerate(found):
            score[item] = score.get(item, 0) + 1 / (k + rank + 1)
    return sorted(score, key=lambda item: -score[item])


def _since(spec, now=None) -> str:
    match = re.fullmatch(r"(\d{1,4})d", spec or "")
    if not match:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime((time.time() if now is None else now) - int(match.group(1)) * 86400))


def search(state_dir, query, *, workspace=None, since=None, groups=5, per_group=3, now=None) -> dict:
    """{query, index, groups: [{file, src, ws, turns: [{id, ts, cwd, branch, request, hit, steps, final}]}]}; groups [] when
    nothing matched or there is no index yet (``index`` '' then)."""
    path = db_path(state_dir)
    if not path.is_file():
        return {"query": query, "index": "", "groups": []}
    conn = connect(path)
    try:
        info = {k: json.loads(v) for k, v in conn.execute("SELECT k, v FROM meta")}
        cards = [row[0] for row in _rank(conn, "card_fts", "card_vocab", query, info.get("live", 1), TOP * 3)]
        best, order = {}, []
        hits = [row[0] for row in _rank(conn, "win_fts", "win_vocab", query, info.get("windows", 1), 3000)]
        owners = {}
        for i in range(0, len(hits), 900):
            chunk = hits[i:i + 900]
            owners.update(conn.execute(f"SELECT wid, rid FROM windows WHERE wid IN ({','.join('?' * len(chunk))})", chunk))
        for wid in hits:
            rid = owners.get(wid)
            if rid is not None and rid not in best:
                best[rid] = wid
                order.append(rid)
        fused = _fused([cards[:TOP], order[:TOP]])
        names = ("rid", "id", "src", "file", "start", "end", "ts", "cwd", "ws", "branch", "request", "steps", "final", "fp")
        rows = {}
        for i in range(0, len(fused), 900):
            chunk = fused[i:i + 900]
            for row in conn.execute(f"SELECT {','.join(names)} FROM turns WHERE dead=0 AND rid IN "
                                    f"({','.join('?' * len(chunk))})", chunk):
                rows[row[0]] = dict(zip(names, row))
        cut = _since(since, now)
        wanted = (workspace or "").lower()
        picked, seen = [], set()
        for rid in fused:
            turn = rows.get(rid)
            if not turn or (wanted and wanted not in (turn["ws"] or "").lower() and wanted not in (turn["cwd"] or "").lower()):
                continue
            if cut and turn["ts"] < cut:
                continue
            if turn["fp"] and turn["fp"] in seen:
                continue
            seen.add(turn["fp"])
            picked.append(turn)
        out, index = [], {}
        for turn in picked:
            if turn["file"] not in index:
                if len(out) >= groups:
                    continue
                index[turn["file"]] = len(out)
                out.append({"file": turn["file"], "src": turn["src"], "ws": turn["ws"], "turns": []})
            group = out[index[turn["file"]]]
            if len(group["turns"]) >= per_group:
                continue
            wid = best.get(turn["rid"])
            snippet = conn.execute("SELECT line, text FROM windows WHERE wid=?", (wid,)).fetchone() if wid else None
            steps = json.loads(turn["steps"] or "[]")
            group["turns"].append({"id": turn["id"], "ts": turn["ts"], "cwd": turn["cwd"], "branch": turn["branch"],
                                   "start": turn["start"], "end": turn["end"],
                                   "request": agent_history.short(turn["request"], 300),
                                   "hit": ({"line": snippet[0], "text": agent_history.short(snippet[1], 300)}
                                           if snippet else None),
                                   "steps_total": len(steps), "steps": [agent_history.short(s, 140) for s in steps[:10]],
                                   "final": agent_history.short(turn["final"], 300)})
        return {"query": query, "index": info.get("built_at", ""), "groups": out}
    finally:
        conn.close()


def render(found) -> str:
    """``search``'s answer as the text the butler and a topic read, at most OUTPUT_BYTES."""
    lines = [f"# 历史检索：{found['query']}"]
    if found.get("index"):
        lines.append(f"本机索引更新于 {found['index']}（Claude Code、Codex 的会话；Covey 自己跑的不在里面）")
    else:
        lines.append("这台机器还没有历史索引（首次导入时建）。")
    if not found["groups"]:
        lines.append(EMPTY)
    for number, group in enumerate(found["groups"], 1):
        lines.append(f"\n## {number}. {group['ws']} · {group['src']} · {Path(group['file']).name}（命中 {len(group['turns'])} 轮）")
        for turn in group["turns"]:
            head = " · ".join(x for x in (turn["ts"][:16].replace("T", " "), turn["cwd"], turn["branch"],
                                          f"行 {turn['start']}–{turn['end']}") if x)
            lines.append(f"### {head}")
            lines.append(f"请求：{turn['request']}")
            if turn["hit"]:
                lines.append(f"命中（行 {turn['hit']['line']}）：{turn['hit']['text']}")
            if turn["steps"]:
                lines.append(f"步骤（共 {turn['steps_total']} 步，前 {len(turn['steps'])} 步）：")
                lines += [f"  {i}. {step}" for i, step in enumerate(turn["steps"], 1)]
            lines.append(f"结论：{turn['final']}")
        lines.append(f"文件：{group['file']}")
    text = "\n".join(lines)
    data = text.encode("utf-8")
    if len(data) > OUTPUT_BYTES:
        text = data[:OUTPUT_BYTES - 200].decode("utf-8", "ignore") + "\n…（超过 20 KB，已截断；缩小范围再搜）"
    return text


WRAPPER_TEXT = """#!/bin/sh
# Covey 的本机历史检索（首次导入时写，Covey 生成）：交给数据根的 covey 命令，带上这个状态目录
exec "{covey}" history --state-dir "{state}" "$@"
"""


def write_wrapper(state_dir, covey_command) -> Path:
    """``<state>/history/covey-history``, the history command a deployment without COVEY_HISTORY_CMD hands its turns."""
    from covey.core.state import write_private_text
    path = wrapper_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_private_text(path, WRAPPER_TEXT.format(covey=covey_command, state=Path(state_dir)))
    path.chmod(0o700)
    return path


def ready(state_dir) -> bool:
    """Whether this state directory has an index and its wrapper (what a new service's COVEY_HISTORY_CMD names)."""
    return db_path(state_dir).is_file() and wrapper_path(state_dir).is_file()


def remove(state_dir) -> bool:
    """The index and the wrapper deleted (撤销首次导入); whether there was one."""
    there = False
    for path in (db_path(state_dir), wrapper_path(state_dir), folder(state_dir) / ".build.lock"):
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
            there = True
    for suffix in ("-wal", "-shm", "-journal"):
        with contextlib.suppress(FileNotFoundError):
            Path(str(db_path(state_dir)) + suffix).unlink()
    return there


def main(argv=None) -> int:
    """``covey history --state-dir S search|build|stats``: the history command's contract (app/butler/butler_knowledge.py) and the
    index's upkeep. search: at most SEARCH_SECONDS and OUTPUT_BYTES."""
    import argparse
    import signal
    import sys
    from covey.core.lock_root import adopt_for_command
    try:  # From a terminal: lock where the services do (core/lock_root.py).
        adopt_for_command()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(prog="covey_history.py", description="本机历史检索：Claude Code、Codex 会话的索引（covey history …）")
    parser.add_argument("--state-dir", required=True, help="这个机器人的状态目录")
    sub = parser.add_subparsers(dest="cmd", required=True)
    find = sub.add_parser("search", help="按一句话找以前的轮次")
    find.add_argument("query", nargs="+")
    find.add_argument("--workspace", help="只看目录名或路径里有它的")
    find.add_argument("--since", help="只看最近多少天，如 30d")
    find.add_argument("--groups", type=int, default=5, help="最多几个会话（1~10）")
    find.add_argument("--json", action="store_true", help="输出 JSON（不截断）")
    make = sub.add_parser("build", help="把最近改过的会话补进索引")
    make.add_argument("--days", type=int, default=agent_history.DAYS, help=f"看最近多少天改过的会话（默认 {agent_history.DAYS}）")
    sub.add_parser("stats", help="索引的情况")
    args = parser.parse_args(argv)
    if args.cmd == "search":
        def stop(*_):
            sys.stdout.write("历史检索超过时间上限，已停止。缩小范围或换个说法再试。\n")
            sys.stdout.flush()
            os._exit(124)
        signal.signal(signal.SIGALRM, stop)
        signal.alarm(SEARCH_SECONDS)
        found = search(args.state_dir, " ".join(args.query), workspace=args.workspace, since=args.since,
                       groups=max(1, min(args.groups, 10)))
        sys.stdout.write((json.dumps(found, ensure_ascii=False) if args.json else render(found)) + "\n")
        return 0
    if args.cmd == "build":
        try:
            print(json.dumps(build(args.state_dir, args.days), ensure_ascii=False))
        except (RuntimeError, Busy) as why:
            print(str(why), file=sys.stderr)
            return 1
        return 0
    print(json.dumps(meta(args.state_dir), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
