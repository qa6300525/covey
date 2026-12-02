#!/usr/bin/env python3
"""Incremental auto-sync from ~/.codex/sessions into Covey topics.

- Imports new top-level Codex threads belonging to any workspace in Covey's workspace-config.json
  (within the last 30 days, excluding subagent rollouts).
- Appends newly completed external turns to ALREADY-synced topics (both imported topics and
  topics originally created inside Covey that were later continued in Codex Desktop / CLI).
- Deduplicates turns already present in history.jsonl (including turns run from Covey itself).
- Skips topics with an active RUNNING Covey job and files modified within the last 2 seconds.
- Uses an mtime+size cache so idle ticks finish in milliseconds.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import pathlib
import re
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from covey.core import board_read, jobs, topic_seen, topics
from covey.core.history_storage import history_lines
from covey.core.logs import append_private_text
from covey.core.state import read_object, write_json, write_private_text

def _default_state_dir(data_home: pathlib.Path) -> pathlib.Path:
    raw = os.environ.get("COVEY_STATE_DIR", "").strip()
    if raw:
        return pathlib.Path(raw).expanduser()
    matches = sorted(p for p in data_home.glob("harness-*") if p.is_dir())
    if len(matches) == 1:
        return matches[0]
    return data_home / "state"


CODEX_HOME = pathlib.Path.home() / ".codex"
DATA_HOME = pathlib.Path(os.environ.get("COVEY_DATA_HOME") or (pathlib.Path.home() / "covey-data")).expanduser()
STATE_DIR = _default_state_dir(DATA_HOME)
TOOLS_DIR = DATA_HOME / "tools"
SYNC_STATE_FILE = TOOLS_DIR / "codex-sync-state.json"
LOCK_FILE = TOOLS_DIR / "codex-sync.lock"
MAX_AGE_DAYS = 30
SETTLE_SECONDS = 2.0

BOILERPLATE_PREFIXES = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<permissions instructions>",
    "<INSTRUCTIONS>",
    "<user_instructions>",
    "<app-context>",
    "<codex_apps_client_time_context>",
    "<collaboration_mode>",
    "<skill>",
    "<codex_internal_context",
)


def norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def is_boilerplate_user(text: str) -> bool:
    s = text.lstrip()
    if not s:
        return True
    return any(s.startswith(p) for p in BOILERPLATE_PREFIXES)


def iso_to_epoch(ts: str | None, fallback: float) -> float:
    if not ts:
        return fallback
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return fallback


def epoch_to_iso(ep: float) -> str:
    return dt.datetime.fromtimestamp(ep, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def turn_sig(user_text: str, asst_text: str) -> str:
    raw = norm_text(user_text) + "\0" + norm_text(asst_text)
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:24]


def turn_key(user_ts: str, user_text: str) -> str:
    raw = str(user_ts or "") + "\0" + norm_text(user_text)
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:20]


def format_commentary(items: list[tuple[str, str]], *, suffix: str = "") -> tuple[str, str]:
    if len(items) == 1:
        ts, txt = items[0]
        body = txt.strip()
    else:
        parts: list[str] = []
        for ts, txt in items:
            try:
                hhmm = dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().strftime("%H:%M")
            except ValueError:
                hhmm = ""
            prefix = f"**[{hhmm}]** " if hhmm else ""
            t = txt.strip()
            parts.append(f"{prefix}\n\n{t}" if "\n" in t else f"{prefix}{t}")
        body = "\n\n".join(parts)
        ts = items[-1][0]
    if suffix:
        body = f"{body}\n\n{suffix}"
    return ts, body


def asst_fingerprint(asst_text: str) -> tuple[str, str]:
    n = norm_text(asst_text)
    return (n[:160], n[-160:])


def load_session_titles() -> dict[str, str]:
    titles: dict[str, str] = {}
    idx = CODEX_HOME / "session_index.jsonl"
    if idx.exists():
        for line in idx.read_text(errors="replace").splitlines():
            try:
                row = json.loads(line)
                if row.get("id") and row.get("thread_name"):
                    titles[row["id"]] = str(row["thread_name"]).strip()
            except ValueError:
                continue
    return titles


def parse_rollout(path: pathlib.Path) -> dict | None:
    sid, cwd, src = "", "", None
    turns: list[dict] = []
    cur_user: tuple[str, str] | None = None
    cur_model = ""
    cur_effort = ""
    cur_asst: tuple[str, str] | None = None
    cur_commentary: list[tuple[str, str]] = []
    last_model, last_effort = "", ""
    fallback_ts = path.stat().st_mtime

    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return None

    def flush_turn(completed: bool, *, aborted: bool = False, in_progress: bool = False):
        nonlocal cur_user, cur_asst, cur_commentary
        chosen_asst = cur_asst
        if chosen_asst is None and cur_commentary:
            suffix = (
                "_（本轮在 Codex 中已中断）_"
                if aborted
                else ("_（Codex 执行中，持续自动同步）_" if in_progress else "")
            )
            chosen_asst = format_commentary(cur_commentary, suffix=suffix)
        if completed and chosen_asst is not None and chosen_asst[1].strip():
            u_ts, u_text = cur_user if cur_user is not None else (chosen_asst[0], "(续接轮)")
            a_ts, a_text = chosen_asst
            turns.append({
                "user_ts": u_ts,
                "user_text": u_text,
                "asst_ts": a_ts,
                "asst_text": a_text,
                "model": cur_model or last_model,
                "effort": cur_effort or last_effort,
                "sig": turn_sig(u_text, a_text),
                "turn_key": turn_key(u_ts, u_text),
                "in_progress": in_progress,
                "aborted": aborted,
            })
        cur_user = None
        cur_asst = None
        cur_commentary = []

    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        t = row.get("type")
        p = row.get("payload")
        ts = row.get("timestamp") or epoch_to_iso(fallback_ts)
        if not isinstance(p, dict):
            continue
        if t == "session_meta":
            sid = p.get("id") or sid
            cwd = p.get("cwd") or cwd
            src = p.get("source")
        elif t == "turn_context":
            m = p.get("model")
            if isinstance(m, str) and m:
                cur_model = last_model = m
            e = p.get("effort")
            if not e and isinstance(p.get("collaboration_mode"), dict):
                e = (p["collaboration_mode"].get("settings") or {}).get("reasoning_effort")
            if isinstance(e, str) and e:
                cur_effort = last_effort = e
        elif t == "response_item" and p.get("type") == "message":
            role = p.get("role")
            phase = p.get("phase")
            content = p.get("content") or []
            texts = [c.get("text", "") for c in content if isinstance(c, dict) and isinstance(c.get("text"), str) and c.get("text")]
            joined = "\n".join(texts).strip()
            if not joined:
                continue
            if role == "user":
                if is_boilerplate_user(joined):
                    continue
                if cur_asst is not None or cur_commentary:
                    flush_turn(completed=True)
                if cur_user is None:
                    cur_user = (ts, joined)
                else:
                    cur_user = (cur_user[0], cur_user[1] + "\n\n" + joined)
            elif role == "assistant":
                if phase == "final_answer" or phase is None:
                    cur_asst = (ts, joined)
                else:
                    if not cur_commentary or cur_commentary[-1][1] != joined:
                        cur_commentary.append((ts, joined))
        elif t == "event_msg" and p.get("type") == "task_complete":
            lm = str(p.get("last_agent_message") or "").strip()
            if lm and (cur_asst is None or len(lm) >= len(cur_asst[1])):
                cur_asst = (ts, lm)
            flush_turn(completed=True)
        elif t == "event_msg" and p.get("type") == "turn_aborted":
            if cur_asst is not None or cur_commentary:
                flush_turn(completed=True, aborted=True)
            else:
                cur_user = None
                cur_asst = None
                cur_commentary = []

    # Flush trailing completed final_answer, or ongoing commentary from a long-running Codex turn
    if cur_asst is not None:
        flush_turn(completed=True)
    elif cur_commentary:
        flush_turn(completed=True, in_progress=True)

    if isinstance(src, dict) and "subagent" in src:
        return None
    if not sid or not turns:
        return None
    return {
        "sid": sid,
        "cwd": cwd,
        "mtime": fallback_ts,
        "model": last_model or "gpt-6-astra",
        "effort": last_effort or "high",
        "turns": turns,
        "path": str(path),
    }


_SUBAGENT_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def existing_topic_map() -> tuple[dict[str, pathlib.Path], set[str]]:
    """Map native codex_session_id -> topic directory, plus retired/subagent session IDs to ignore."""
    mapping: dict[str, pathlib.Path] = {}
    ignored: set[str] = set()
    subagents_dir = STATE_DIR / "subagents"
    if subagents_dir.is_dir():
        for spath in subagents_dir.glob("*.json"):
            if spath.name.endswith(".turns.json"):
                continue
            srec = read_object(spath)
            for field in ("thread_id", "rollout_path"):
                raw_val = str(srec.get(field) or "")
                for match in _SUBAGENT_UUID_RE.findall(raw_val):
                    ignored.add(match.lower())
    topics_dir = STATE_DIR / "topics"
    if not topics_dir.is_dir():
        return mapping, ignored
    for tdir in topics_dir.iterdir():
        if not tdir.is_dir() or not (tdir / "topic.json").is_file():
            continue
        data = read_object(tdir / "topic.json")
        origin = data.get("origin") if isinstance(data.get("origin"), dict) else {}
        prev_sid = origin.get("prev_codex_session_id")
        if isinstance(prev_sid, str) and prev_sid:
            ignored.add(prev_sid)
        sp = tdir / "codex_session_id"
        if sp.is_file():
            sid = sp.read_text(errors="replace").strip()
            if sid:
                mapping[sid] = tdir
                continue
        sid = origin.get("codex_session_id")
        if isinstance(sid, str) and sid:
            mapping[sid] = tdir
    return mapping, ignored


def _sort_history_if_needed(history_path: pathlib.Path) -> None:
    """Keep history.jsonl chronologically ordered when Codex multi-segment rollouts are backfilled."""
    if not history_path.is_file():
        return
    raw_lines = [l for l in history_path.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
    if len(raw_lines) < 3:
        return
    # Group into atomic (user, optional assistant) or single-row chunks so pairs never split
    chunks: list[tuple[float, int, list[str]]] = []
    i = 0
    while i < len(raw_lines):
        try:
            r1 = json.loads(raw_lines[i])
        except ValueError:
            chunks.append((0.0, i, [raw_lines[i]]))
            i += 1
            continue
        ts1 = iso_to_epoch(r1.get("time"), 0.0)
        if r1.get("role") == "user" and i + 1 < len(raw_lines):
            try:
                r2 = json.loads(raw_lines[i + 1])
            except ValueError:
                r2 = None
            if isinstance(r2, dict) and r2.get("role") == "assistant":
                chunks.append((ts1, i, [raw_lines[i], raw_lines[i + 1]]))
                i += 2
                continue
        chunks.append((ts1, i, [raw_lines[i]]))
        i += 1
    times = [c[0] for c in chunks]
    if times == sorted(times):
        return
    chunks.sort(key=lambda c: (c[0], c[1]))
    ordered = [line for _, _, grp in chunks for line in grp]
    write_private_text(history_path, "\n".join(ordered) + "\n")


def _update_existing_turns(history_path: pathlib.Path, updates_by_key: dict[str, dict]) -> list[tuple[dict, dict]]:
    """Update assistant rows in history.jsonl in-place for evolving turns (same codex_turn_key).
    Returns list of (updated_row, turn_dict) actually modified."""
    if not updates_by_key or not history_path.is_file():
        return []
    raw_lines = history_path.read_text(encoding="utf-8", errors="replace").splitlines()
    changed: list[tuple[dict, dict]] = []
    out_lines: list[str] = []
    for line in raw_lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            out_lines.append(line)
            continue
        tk = row.get("codex_turn_key") if isinstance(row, dict) else None
        if (
            isinstance(row, dict)
            and row.get("role") == "assistant"
            and isinstance(tk, str)
            and tk in updates_by_key
        ):
            tr = updates_by_key[tk]
            if row.get("codex_sync_sig") != tr["sig"] or row.get("content") != tr["asst_text"]:
                u_ep = iso_to_epoch(tr["user_ts"], 0.0)
                a_ep = max(u_ep, iso_to_epoch(tr["asst_ts"], u_ep))
                row["time"] = epoch_to_iso(a_ep)
                row["content"] = tr["asst_text"]
                row["codex_sync_sig"] = tr["sig"]
                row["codex_in_progress"] = bool(tr.get("in_progress"))
                changed.append((row, tr))
                out_lines.append(json.dumps(row, ensure_ascii=False))
                continue
        out_lines.append(line)
    if changed:
        write_private_text(history_path, "\n".join(out_lines) + "\n")
    return changed


def existing_history_fingerprints(history_path: pathlib.Path) -> tuple[set[str], set[str], set[tuple[str, str]], dict[str, str]]:
    """(sigs, full_asst_norms, asst_head_tail_fps, turn_key_to_sig) already recorded in history.jsonl."""
    sigs: set[str] = set()
    asst_full: set[str] = set()
    asst_fps: set[tuple[str, str]] = set()
    turn_keys: dict[str, str] = {}
    if not history_path.is_file():
        return sigs, asst_full, asst_fps, turn_keys
    last_user = ""
    for line in history_lines(history_path):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if isinstance(row.get("codex_sync_sig"), str):
            sigs.add(row["codex_sync_sig"])
        role = row.get("role")
        content = str(row.get("content") or "")
        if role == "user":
            last_user = content
        elif role == "assistant" and content.strip():
            tk = row.get("codex_turn_key")
            if isinstance(tk, str) and tk:
                turn_keys[tk] = str(row.get("codex_sync_sig") or "")
            n = norm_text(content)
            asst_full.add(n)
            if len(n) >= 40:
                asst_fps.add(asst_fingerprint(n))
            if last_user:
                sigs.add(turn_sig(last_user, content))
    return sigs, asst_full, asst_fps, turn_keys


def sync_once(*, force: bool = False, include_unmatched: bool = False, quiet: bool = False) -> dict:
    owner = read_object(STATE_DIR / "owner-chat.json")
    chat_id = str(owner.get("chat_id") or "")
    owner_open_id = str(owner.get("owner") or "")
    if not chat_id:
        return {"error": "owner-chat.json missing"}

    ws_cfg = read_object(STATE_DIR / "workspace-config.json")
    ws_map = ws_cfg.get("workspaces") or {}
    ws_by_path: dict[str, str] = {}
    for k, v in ws_map.items():
        try:
            ws_by_path[str(pathlib.Path(v).expanduser().resolve())] = k
        except OSError:
            pass

    cache = read_object(SYNC_STATE_FILE)
    file_cache: dict = cache.get("files") if isinstance(cache.get("files"), dict) else {}
    now = time.time()
    cutoff = now - MAX_AGE_DAYS * 86400

    # Active running Covey topics: never modify while a Covey job is executing on them
    running_topics = {
        str(row.get("topic_id") or "")
        for row in board_read.running_jobs(STATE_DIR, chat_id)
        if row.get("topic_id")
    }
    sid_to_tdir, ignored_sids = existing_topic_map()
    titles = load_session_titles()

    sessions_root = CODEX_HOME / "sessions"
    if not sessions_root.is_dir():
        return {"new_topics": 0, "updated_topics": 0, "added_turns": 0}

    # Find rollout files that are recent and changed since last sync
    changed_files: list[tuple[float, pathlib.Path, tuple[int, int]]] = []
    for f in sessions_root.rglob("*.jsonl"):
        try:
            st = f.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff:
            continue
        if now - st.st_mtime < SETTLE_SECONDS:
            continue  # Still being actively written; wait for next tick
        key = str(f)
        stamp = [st.st_mtime_ns, st.st_size]
        prev = file_cache.get(key)
        if not force and isinstance(prev, dict) and prev.get("stamp") == stamp:
            continue
        changed_files.append((st.st_mtime, f, (st.st_mtime_ns, st.st_size)))

    if not changed_files:
        return {"new_topics": 0, "updated_topics": 0, "added_turns": 0}

    # Process oldest-to-newest so T-numbers stay chronological
    changed_files.sort(key=lambda x: x[0])

    next_jid = jobs.max_job_id(STATE_DIR) + 1
    new_topics = 0
    updated_topics = 0
    added_turns = 0
    seen_marks: dict[str, float] = {}
    summary: list[str] = []

    for mtime, f, (mtime_ns, size) in changed_files:
        key = str(f)
        parsed = parse_rollout(f)
        if parsed is None:
            file_cache[key] = {"stamp": [mtime_ns, size], "skip": True}
            continue

        sid = parsed["sid"]
        if sid in ignored_sids:
            file_cache[key] = {"stamp": [mtime_ns, size], "sid": sid, "skip": True}
            continue
        tdir = sid_to_tdir.get(sid)
        is_new = tdir is None

        if is_new:
            # Never import Covey's own freshly-spawned bridge sessions as duplicate codex_import topics;
            # wait for Covey to persist codex_session_id onto the real topic.
            first_u = (parsed["turns"][0].get("user_text") or "").lstrip()
            if first_u.startswith(("你是 Codex，通过飞书回复用户。", "你现在受邀作为本话题的**完整子 Agent**")):
                file_cache[key] = {"stamp": [mtime_ns, size], "sid": sid, "skip": True}
                continue
            try:
                resolved_cwd = str(pathlib.Path(parsed["cwd"]).expanduser().resolve()) if parsed["cwd"] else ""
            except OSError:
                resolved_cwd = ""
            ws_name = ws_by_path.get(resolved_cwd)
            if not ws_name:
                if not include_unmatched:
                    file_cache[key] = {"stamp": [mtime_ns, size], "sid": sid, "unmatched": True}
                    continue
                ws_name = ws_cfg.get("default", "workspace")
                resolved_cwd = ws_map.get(ws_name, str(DATA_HOME / "workspace"))

            root_id = f"web-codex-{sid}"
            topic_id = topics.topic_key(chat_id, root_id)
            t_path = topics.topic_file(STATE_DIR, topic_id)
            title = titles.get(sid) or parsed["turns"][0]["user_text"].splitlines()[0][:60]
            if not t_path.exists():
                with topics.LOCK, topics._LOCK:
                    t_num = topics._next_topic_number(STATE_DIR)
                    tdata = {
                        "topic_id": topic_id,
                        "chat_id": chat_id,
                        "root_id": root_id,
                        "thread_id": "",
                        "workspace_name": ws_name,
                        "workdir": resolved_cwd,
                        "workspace_locked": True,
                        "topic_number": t_num,
                        "harness_id": "codex",
                        "binding_revision": 1,
                        "model": parsed["model"],
                        "effort": parsed["effort"],
                        "model_settings_snapshot": True,
                        "origin": {
                            "title": title,
                            "source": "codex_import",
                            "codex_session_id": sid,
                        },
                    }
                    write_private_text(t_path, json.dumps(tdata, ensure_ascii=False, indent=2) + "\n")
                topics.remember_topic_message(STATE_DIR, topic_id, chat_id, root_id)
                write_private_text(t_path.parent / "codex_session_id", sid + "\n")
                new_topics += 1
            else:
                tdata = read_object(t_path)
            tdir = t_path.parent
            sid_to_tdir[sid] = tdir
        else:
            t_path = tdir / "topic.json"
            tdata = read_object(t_path)
            topic_id = str(tdata.get("topic_id") or tdir.name)
            if topic_id in running_topics:
                # Defer until active Covey turn completes
                continue
            ws_name = str(tdata.get("workspace_name") or "")
            resolved_cwd = str(tdata.get("workdir") or parsed["cwd"])
            title = str((tdata.get("origin") or {}).get("title") or titles.get(sid) or "")

        history_path = tdir / "history.jsonl"
        sigs, asst_full, asst_fps, turn_keys = existing_history_fingerprints(history_path)

        to_update_turns: dict[str, dict] = {}
        to_append_turns = []
        for tr in parsed["turns"]:
            tk = tr.get("turn_key") or ""
            if tk and tk in turn_keys:
                if turn_keys[tk] != tr["sig"]:
                    to_update_turns[tk] = tr
                continue
            if tr["sig"] in sigs:
                continue
            a_norm = norm_text(tr["asst_text"])
            if a_norm in asst_full:
                continue
            if len(a_norm) >= 40 and asst_fingerprint(a_norm) in asst_fps:
                continue
            to_append_turns.append(tr)
            sigs.add(tr["sig"])
            if tk:
                turn_keys[tk] = tr["sig"]
            asst_full.add(a_norm)
            if len(a_norm) >= 40:
                asst_fps.add(asst_fingerprint(a_norm))

        updated_rows = _update_existing_turns(history_path, to_update_turns) if to_update_turns else []
        if updated_rows:
            last_ep = parsed["mtime"]
            for row, tr in updated_rows:
                jid = int(row.get("job_id") or 0)
                msg_id = str(row.get("message_id") or "")
                u_ep = iso_to_epoch(tr["user_ts"], parsed["mtime"] - 5)
                a_ep = max(u_ep, iso_to_epoch(tr["asst_ts"], parsed["mtime"]))
                last_ep = max(last_ep, a_ep)
                if jid and msg_id:
                    jkey = jobs.job_key(msg_id, jid)
                    jobs.upsert_job_record(
                        STATE_DIR,
                        jkey,
                        job_id=jid,
                        chat_id=chat_id,
                        topic_id=topic_id,
                        message_id=msg_id,
                        reply_to_message_id="",
                        kind="chat",
                        status="done",
                        status_message="Codex 执行中（已自动同步进度）" if tr.get("in_progress") else ("已从 Codex 同步（已中断）" if tr.get("aborted") else "已从 Codex 自动同步"),
                        harness_id="codex",
                        binding_revision=int(tdata.get("binding_revision") or 1),
                        model=tr["model"] or parsed["model"],
                        effort=tr["effort"] or parsed["effort"],
                        model_settings_snapshot=True,
                        workspace_name=ws_name,
                        workdir=resolved_cwd,
                        session_id=sid,
                        user_text=tr["user_text"][:500],
                        title=title,
                        created_at=epoch_to_iso(u_ep),
                        updated_at=epoch_to_iso(a_ep),
                        timings={
                            "backend_requested": u_ep,
                            "backend_started": u_ep,
                            "execution_finished": a_ep,
                        },
                    )
            seen_marks[topic_id] = max(seen_marks.get(topic_id, 0.0), now, last_ep + 1)
            if not is_new and not to_append_turns:
                updated_topics += 1
                t_num = tdata.get("topic_number", 0)
                summary.append(f"[UPD] T{t_num} ({ws_name}) 更新 {len(updated_rows)} 轮 | {title[:40]} ({sid[:12]})")

        if to_append_turns:
            hist_lines = []
            last_ep = parsed["mtime"]
            for tr in to_append_turns:
                jid = next_jid
                next_jid += 1
                msg_id = f"web-codex-{sid[:12]}-{tr['turn_key'][:10]}"
                u_ep = iso_to_epoch(tr["user_ts"], parsed["mtime"] - 5)
                a_ep = max(u_ep, iso_to_epoch(tr["asst_ts"], parsed["mtime"]))
                last_ep = max(last_ep, a_ep)
                u_iso = epoch_to_iso(u_ep)
                a_iso = epoch_to_iso(a_ep)
                hist_lines.append(json.dumps({
                    "time": u_iso,
                    "role": "user",
                    "content": tr["user_text"],
                    "message_id": msg_id,
                    "chat_id": chat_id,
                    "sender_id": owner_open_id,
                    "codex_sync_sig": tr["sig"],
                    "codex_turn_key": tr["turn_key"],
                }, ensure_ascii=False))
                hist_lines.append(json.dumps({
                    "time": a_iso,
                    "role": "assistant",
                    "content": tr["asst_text"],
                    "message_id": msg_id,
                    "chat_id": chat_id,
                    "job_id": jid,
                    "codex_sync_sig": tr["sig"],
                    "codex_turn_key": tr["turn_key"],
                    "codex_in_progress": bool(tr.get("in_progress")),
                }, ensure_ascii=False))
                jkey = jobs.job_key(msg_id, jid)
                jobs.upsert_job_record(
                    STATE_DIR,
                    jkey,
                    job_id=jid,
                    chat_id=chat_id,
                    topic_id=topic_id,
                    message_id=msg_id,
                    reply_to_message_id="",
                    kind="chat",
                    status="done",
                    status_message="Codex 执行中（已自动同步进度）" if tr.get("in_progress") else ("已从 Codex 同步（已中断）" if tr.get("aborted") else "已从 Codex 自动同步"),
                    harness_id="codex",
                    binding_revision=int(tdata.get("binding_revision") or 1),
                    model=tr["model"] or parsed["model"],
                    effort=tr["effort"] or parsed["effort"],
                    model_settings_snapshot=True,
                    workspace_name=ws_name,
                    workdir=resolved_cwd,
                    session_id=sid,
                    user_text=tr["user_text"][:500],
                    title=title,
                    created_at=u_iso,
                    updated_at=a_iso,
                    timings={
                        "backend_requested": u_ep,
                        "backend_started": u_ep,
                        "execution_finished": a_ep,
                    },
                )
            append_private_text(history_path, "\n".join(hist_lines) + "\n")
            _sort_history_if_needed(history_path)
            seen_marks[topic_id] = max(now, last_ep + 1)
            added_turns += len(to_append_turns)
            if not is_new:
                updated_topics += 1

            # Keep model/effort/title fresh in topic.json
            with topics.LOCK, topics._LOCK:
                cur = read_object(t_path)
                changed_meta = False
                if parsed["model"] and cur.get("model") != parsed["model"]:
                    cur["model"] = parsed["model"]
                    changed_meta = True
                if parsed["effort"] and cur.get("effort") != parsed["effort"]:
                    cur["effort"] = parsed["effort"]
                    changed_meta = True
                new_title = titles.get(sid)
                if new_title and isinstance(cur.get("origin"), dict) and cur["origin"].get("source") == "codex_import":
                    if cur["origin"].get("title") != new_title:
                        cur["origin"]["title"] = new_title
                        changed_meta = True
                if changed_meta:
                    write_private_text(t_path, json.dumps(cur, ensure_ascii=False, indent=2) + "\n")

            t_num = tdata.get("topic_number", 0)
            tag = "NEW" if is_new else "UPD"
            summary.append(f"[{tag}] T{t_num} ({ws_name}) +{len(to_append_turns)} 轮 | {title[:40]} ({sid[:12]})")

        file_cache[key] = {"stamp": [mtime_ns, size], "sid": sid, "turns": len(parsed["turns"])}

    if seen_marks:
        topic_seen.record_reads(STATE_DIR, seen_marks)

    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    write_json(SYNC_STATE_FILE, {"updated_at": now, "files": file_cache}, ensure_ascii=False)

    if not quiet and summary:
        ts_str = time.strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{ts_str}] synced new_topics={new_topics} updated_topics={updated_topics} added_turns={added_turns}")
        for line in summary:
            print("  " + line)
    return {"new_topics": new_topics, "updated_topics": updated_topics, "added_turns": added_turns, "items": summary}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="Ignore mtime cache and rescan all recent rollouts")
    ap.add_argument("--include-unmatched", action="store_true", help="Also import sessions outside configured workspaces")
    ap.add_argument("--quiet", action="store_true", help="Only print when something changed")
    args = ap.parse_args()

    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return
    try:
        sync_once(force=args.force, include_unmatched=args.include_unmatched, quiet=args.quiet)
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
