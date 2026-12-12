#!/usr/bin/env python3
"""Reply AI-taste baseline & trend monitor (standard library only, read-only).

    python3 -B scripts/reply_taste_stats.py --state "$STATE_DIR" [--days 7] [--json]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from covey.core import reply_check  # noqa: E402

BUTLER_TRACK_SLOTS = 4

FENCE_RE = reply_check.FENCE_RE
INLINE_RE = reply_check.INLINE_CODE_RE
LINK_RE = reply_check.LINK_FULL_RE
JARGON_RE = reply_check.JARGON_RE
CALQUE_RE = re.compile(f"{reply_check.CALQUE_NON_HYPE_RE.pattern}|{reply_check.HYPE_RE.pattern}")
BOLD_LIST_RE = reply_check.BOLD_LIST_RE
BOLD_SPAN_RE = reply_check.BOLD_SPAN_RE
HEADING_LINE_RE = reply_check.HEADING_LINE_RE
CN_SECTION_LINE_RE = reply_check.CN_SECTION_LINE_RE
BOOKKEEPING_RE = reply_check.BOOKKEEPING_RE
OLD_ADDRESS_RE = reply_check.OLD_OWNER_RE
CJK_RE = reply_check.CJK_RE
ASCII_LETTER_RE = reply_check.ASCII_LETTER_RE
WANT_ENGLISH_RE = reply_check.WANT_ENGLISH_RE
LIST_ITEM_RE = reply_check.LIST_ITEM_RE
BLOCK_START_RE = reply_check.BLOCK_START_RE
FULL_SHA_RE = reply_check.FULL_SHA_RE
RAW_ABS_PATH_RE = reply_check.RAW_ABS_PATH_RE
METRICS = (
    "jargon", "calque", "zero_hype", "bold_list", "bookkeeping", "multi_paren",
    "old_address", "english_drift", "long_para", "long_item", "flat_long",
    "glued_heading", "details", "raw_path_sha", "wide_table", "opaque_codes", "needs_polish",
)


def epoch(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def archived_names(directory: str) -> list[str]:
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


def read_jobs(directory: str, since: float, seconds: float) -> tuple[list[dict], int]:
    try:
        names = [name for name in os.listdir(directory) if name.endswith(".json")] + archived_names(directory)
    except OSError:
        return [], 0

    def one(name: str):
        path = os.path.join(directory, name)
        try:
            if os.stat(path).st_mtime < since:
                return None
            with open(path, encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None

    pool = cf.ThreadPoolExecutor(16)
    futures = [pool.submit(one, name) for name in names]
    done, stuck = cf.wait(futures, timeout=seconds)
    pool.shutdown(wait=False, cancel_futures=True)
    return [record for future in done if (record := future.result())], len(stuck)


@functools.lru_cache(maxsize=256)
def butler_topic_ids(chat_id: str) -> frozenset[str]:
    if not chat_id:
        return frozenset()
    ids = [hashlib.sha256(f"main-thread\x00{chat_id}".encode()).hexdigest()[0:32]]
    for slot in range(1, BUTLER_TRACK_SLOTS + 1):
        ids.append(hashlib.sha256(f"main-thread-track\x00{slot}\x00{chat_id}".encode()).hexdigest()[0:32])
    return frozenset(ids)


def load_role_index(state_dir: str) -> tuple[frozenset[str], frozenset[str]]:
    lead_ids: set[str] = set()
    projects_dir = os.path.join(state_dir, "projects")
    try:
        names = os.listdir(projects_dir)
    except OSError:
        names = []
    for name in names:
        if not name.endswith(".json") or name.startswith("."):
            continue
        data = _read_json_file(os.path.join(projects_dir, name))
        if isinstance(data, dict) and isinstance(data.get("lead_topic_id"), str) and data["lead_topic_id"]:
            lead_ids.add(data["lead_topic_id"])
    owner_data = _read_json_file(os.path.join(state_dir, "owner-chat.json"))
    owner_chat = str(owner_data.get("chat_id") or "") if isinstance(owner_data, dict) else ""
    return frozenset(lead_ids), butler_topic_ids(owner_chat)


def role_of(record: dict, lead_ids: frozenset[str] = frozenset(),
            fallback_butler_ids: frozenset[str] = frozenset()) -> str:
    topic = str(record.get("topic_id") or "")
    chat = str(record.get("chat_id") or "")
    msg = str(record.get("message_id") or "")
    src = record.get("turn_source")
    has_src = isinstance(src, dict) and bool(src)
    kind = str(src.get("kind") or "") if has_src else ""
    origin = src.get("origin") if has_src and isinstance(src.get("origin"), dict) else {}
    if topic and (topic in butler_topic_ids(chat) or topic in fallback_butler_ids):
        return "butler"
    if (topic and topic in lead_ids) or msg.startswith("lead-"):
        is_wake = (kind == "wake") if has_src else msg.startswith("lead-")
        if is_wake and record.get("owner_present") is not True and not origin.get("message_id"):
            return "lead_wake"
        return "lead"
    return "topic"


def strip_code(text: str) -> str:
    return reply_check.strip_code(text)


def match_terms(text: str) -> dict:
    return reply_check.match_terms(text)


def english_drift(request: str, reply: str) -> bool:
    return reply_check.english_drift(request, reply)


def measure_text(text: str, request: str = "") -> dict:
    return reply_check.analyze_reply(text, request=request).to_dict()


def measure_reply(record: dict) -> dict:
    return measure_text(str(record.get("final_text") or ""), str(record.get("user_text") or ""))


def summarize(records: list[dict]) -> dict:
    n = len(records)
    if not n:
        return {"replies": 0, "avg_chars": 0, **{f"{key}_pct": 0.0 for key in METRICS}}
    counts = Counter()
    chars = 0
    for rec in records:
        m = measure_reply(rec)
        chars += m["chars"]
        for key in METRICS:
            counts[key] += int(m[key])
    return {
        "replies": n,
        "avg_chars": round(chars / n),
        **{f"{key}_pct": round(100 * counts[key] / n, 1) for key in METRICS},
    }


def analyze(jobs: list[dict], since: float, lead_ids: frozenset[str] = frozenset(),
            fallback_butler_ids: frozenset[str] = frozenset()) -> dict:
    kept = []
    for job in jobs:
        if job.get("status") not in ("done", "waiting_user"):
            continue
        text = str(job.get("final_text") or "").strip()
        if not text:
            continue
        at = epoch(job.get("created_at"))
        if at is not None and at < since:
            continue
        kept.append(job)

    by_role: dict[str, list[dict]] = {}
    by_model: dict[str, list[dict]] = {}
    for job in kept:
        by_role.setdefault(role_of(job, lead_ids, fallback_butler_ids), []).append(job)
        model = str(job.get("model") or "").strip()
        if not model:
            model = str(job.get("backend") or "unknown").strip() or "unknown"
        by_model.setdefault(model, []).append(job)
    return {
        "overall": summarize(kept),
        "by_role": {k: summarize(v) for k, v in sorted(by_role.items())},
        "by_model": {k: summarize(v) for k, v in sorted(by_model.items(), key=lambda kv: -len(kv[1]))},
    }


def summarize_texts(texts: list[str]) -> dict:
    n = len(texts)
    if not n:
        return {"items": 0, "jargon_pct": 0.0, "calque_pct": 0.0, "hit_pct": 0.0, "top_terms": []}
    jargon_hits, calque_hits, any_hits = 0, 0, 0
    term_counts: Counter[str] = Counter()
    for text in texts:
        terms = match_terms(text)
        has_j, has_c = bool(terms["jargon"]), bool(terms["calque"])
        jargon_hits += int(has_j)
        calque_hits += int(has_c)
        any_hits += int(has_j or has_c)
        term_counts.update(terms["jargon"])
        term_counts.update(terms["calque"])
    return {
        "items": n,
        "jargon_pct": round(100 * jargon_hits / n, 1),
        "calque_pct": round(100 * calque_hits / n, 1),
        "hit_pct": round(100 * any_hits / n, 1),
        "top_terms": [[word, count] for word, count in term_counts.most_common(8)],
    }


def _read_json_file(path: str):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def analyze_projects(projects_dir: str) -> dict:
    surfaces: dict[str, list[str]] = {
        "goal": [], "checklist": [], "actions": [], "notes": [], "decisions": [], "memory": [],
    }
    try:
        entries = sorted(os.listdir(projects_dir))
    except OSError:
        entries = []
    project_count = 0
    for name in entries:
        if not name.endswith(".json") or name.startswith("."):
            continue
        data = _read_json_file(os.path.join(projects_dir, name))
        if not isinstance(data, dict) or not data.get("id"):
            continue
        project_count += 1
        pid = str(data["id"])
        seen_goal_texts: set[str] = set()
        for field in ("goal", "lead_goal", "lead_background", "state_reason"):
            value = data.get(field)
            if isinstance(value, dict):
                value = value.get("text")
            if isinstance(value, str) and value.strip():
                cleaned = value.strip()
                norm = " ".join(cleaned.split())
                if norm not in seen_goal_texts:
                    seen_goal_texts.add(norm)
                    surfaces["goal"].append(cleaned)
        checklist_obj = data.get("checklist")
        if isinstance(checklist_obj, dict):
            for item in checklist_obj.get("items") or ():
                if isinstance(item, dict):
                    joined = " ".join(str(item.get(k) or "").strip() for k in ("title", "criterion", "gap")).strip()
                    if joined:
                        surfaces["checklist"].append(joined)
        actions_obj = data.get("actions")
        if isinstance(actions_obj, dict):
            for item in actions_obj.get("items") or ():
                if isinstance(item, dict):
                    joined = " ".join(str(item.get(k) or "").strip() for k in ("title", "note")).strip()
                    if joined:
                        surfaces["actions"].append(joined)
        for note in data.get("notes") or ():
            if isinstance(note, dict) and isinstance(note.get("text"), str) and note["text"].strip():
                surfaces["notes"].append(note["text"].strip())
        sub = os.path.join(projects_dir, pid)
        dec_path = os.path.join(sub, "decisions.jsonl")
        if os.path.isfile(dec_path):
            decisions_by_id: dict[str, dict] = {}
            try:
                with open(dec_path, encoding="utf-8") as handle:
                    for line in handle:
                        if not line.strip():
                            continue
                        try:
                            row = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(row, dict):
                            continue
                        row_id = str(row.get("id") or "")
                        if not row_id:
                            continue
                        op = str(row.get("op") or "add")
                        if op == "add" and row_id not in decisions_by_id:
                            decisions_by_id[row_id] = dict(row)
                        elif op == "set" and row_id in decisions_by_id and isinstance(row.get("fields"), dict):
                            decisions_by_id[row_id].update(row["fields"])
            except OSError:
                pass
            for row in decisions_by_id.values():
                if row.get("status") not in (None, "", "active"):
                    continue
                joined = " ".join(str(row.get(k) or "").strip() for k in ("title", "text")).strip()
                if joined:
                    surfaces["decisions"].append(joined)
        mem_data = _read_json_file(os.path.join(sub, "memory.json"))
        mem_rows = mem_data.get("entries") if isinstance(mem_data, dict) else None
        if isinstance(mem_rows, list):
            meta_data = _read_json_file(os.path.join(sub, "memory-meta.json"))
            meta_map = (meta_data.get("entries")
                        if isinstance(meta_data, dict) and isinstance(meta_data.get("entries"), dict) else {})
            v2_data = _read_json_file(os.path.join(sub, "memory-v2.json"))
            v2_map = (v2_data.get("entries")
                      if isinstance(v2_data, dict) and isinstance(v2_data.get("entries"), dict) else {})
            for row in mem_rows:
                if not isinstance(row, dict) or row.get("deleted") or row.get("kind") == "style":
                    continue
                row_id = str(row.get("id") or "")
                meta = meta_map.get(row_id) if isinstance(meta_map.get(row_id), dict) else {}
                side = v2_map.get(row_id) if isinstance(v2_map.get(row_id), dict) else {}
                if side.get("mirror_of") or meta.get("valid") in ("done", "superseded"):
                    continue
                if side.get("status") not in (None, "", "active"):
                    continue
                title = str(side.get("title") or "").strip()
                if not title:
                    title = str(row.get("title") or "").strip()
                parts = [part for part in (title, str(row.get("text") or "").strip(), str(side.get("why") or "").strip())
                         if part]
                if parts:
                    surfaces["memory"].append(" ".join(parts))
    all_texts = [text for items in surfaces.values() for text in items]
    return {
        "projects": project_count,
        "overall": summarize_texts(all_texts),
        "by_surface": {key: summarize_texts(items) for key, items in surfaces.items()},
    }


def analyze_git_commits(repo_path: str, limit: int = 20) -> dict:
    try:
        proc = subprocess.run(
            ["git", "-C", repo_path, "log", f"-n{max(1, limit)}", "--format=%H%x1f%s%x1f%b%x1e"],
            capture_output=True, text=True, timeout=15, check=True, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"commits": 0, "error": str(exc), "jargon_pct": 0.0, "calque_pct": 0.0, "hit_pct": 0.0,
                "top_terms": [], "samples": []}
    texts, samples = [], []
    for raw in proc.stdout.split("\x1e"):
        if not raw.strip():
            continue
        parts = raw.split("\x1f", 2)
        if len(parts) < 2:
            continue
        sha = parts[0].strip()
        subject = parts[1].strip()
        body = parts[2].strip() if len(parts) > 2 else ""
        full = f"{subject}\n{body}".strip()
        texts.append(full)
        terms = match_terms(full)
        matched = sorted(set(terms["jargon"] + terms["calque"]))
        if matched:
            shown = subject if len(subject) <= 72 else subject[:71] + "…"
            samples.append({"commit": sha[:8], "subject": shown, "terms": matched})
    summary = summarize_texts(texts)
    return {
        "commits": summary["items"],
        "jargon_pct": summary["jargon_pct"],
        "calque_pct": summary["calque_pct"],
        "hit_pct": summary["hit_pct"],
        "top_terms": summary["top_terms"],
        "samples": samples,
    }


def render_table(report: dict, days: int) -> str:
    def row(label: str, s: dict) -> str:
        return (f"  {label:22s} n={s['replies']:4d} avg={s['avg_chars']:4d}字 "
                f"黑话={s['jargon_pct']:4.1f}% 硬译={s['calque_pct']:4.1f}% 零/0词={s['zero_hype_pct']:4.1f}% "
                f"粗冒列表={s['bold_list_pct']:4.1f}% 簿记={s['bookkeeping_pct']:4.1f}% 多括号={s['multi_paren_pct']:4.1f}% "
                f"旧称呼={s['old_address_pct']:4.1f}% 英文漂移={s['english_drift_pct']:4.1f}% "
                f"长段={s['long_para_pct']:4.1f}% 长条={s['long_item_pct']:4.1f}% "
                f"平长={s['flat_long_pct']:4.1f}% 粘行={s['glued_heading_pct']:4.1f}% "
                f"折叠={s['details_pct']:4.1f}% 长径哈希={s['raw_path_sha_pct']:4.1f}% "
                f"宽表={s['wide_table_pct']:4.1f}% 密代号={s['opaque_codes_pct']:4.1f}% 需精修={s['needs_polish_pct']:4.1f}%")

    lines = []
    if "overall" in report:
        lines.extend([f"近 {days} 天回复 AI 味观测基线", row("总计", report["overall"])])
        if report["by_role"]:
            lines.append("按角色：")
            for name, s in report["by_role"].items():
                lines.append(row(name, s))
        if report["by_model"]:
            lines.append("按模型：")
            for name, s in list(report["by_model"].items())[:10]:
                shown = name if len(name) <= 22 else name[:21] + "…"
                lines.append(row(shown, s))
            if len(report["by_model"]) > 10:
                lines.append(f"  …另有 {len(report['by_model']) - 10} 个模型")
    if "projects" in report:
        proj = report["projects"]
        ov = proj["overall"]
        lines.append(f"专项状态沉淀（{proj['projects']} 个专项，共 {ov['items']} 条）："
                     f"黑话={ov['jargon_pct']:4.1f}% 硬译={ov['calque_pct']:4.1f}% 合并命中={ov['hit_pct']:4.1f}%")
        for name, s in proj["by_surface"].items():
            if s["items"]:
                top = "、".join(f"{w}({c})" for w, c in s["top_terms"][:5])
                extra = f"  高频：{top}" if top else ""
                lines.append(f"  {name:12s} n={s['items']:4d} 黑话={s['jargon_pct']:4.1f}% "
                             f"硬译={s['calque_pct']:4.1f}% 合并={s['hit_pct']:4.1f}%{extra}")
    if "git_commits" in report:
        gc = report["git_commits"]
        lines.append(f"仓库最近 {gc['commits']} 笔提交：黑话={gc['jargon_pct']:4.1f}% "
                     f"硬译={gc['calque_pct']:4.1f}% 合并命中={gc['hit_pct']:4.1f}%")
        for item in gc["samples"]:
            lines.append(f"  {item['commit']} {item['subject']} -> {'、'.join(item['terms'])}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="统计近期回复、专项状态与仓库提交的 AI 味指标（只读）")
    parser.add_argument("--state", default="", help="状态目录（含 jobs/ 与 projects/）")
    parser.add_argument("--days", type=int, default=7, help="统计最近几天（默认 7）")
    parser.add_argument("--seconds", type=float, default=60.0, help="读记录时限（秒）")
    parser.add_argument("--projects", action="store_true", help="同时扫描 state/projects 里的专项沉淀词")
    parser.add_argument("--git-repo", default="", help="扫描指定 Git 仓库最近提交里的硬译与黑话")
    parser.add_argument("--commits", type=int, default=20, help="配合 --git-repo 扫描的提交数（默认 20）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    if not args.state and not args.git_repo:
        parser.error("至少传 --state 或 --git-repo")
    report: dict = {}
    unread = 0
    if args.state:
        since = (dt.datetime.now() - dt.timedelta(days=max(1, args.days))).timestamp()
        jobs, unread = read_jobs(os.path.join(args.state, "jobs"), since, args.seconds)
        lead_ids, fallback_butler_ids = load_role_index(args.state)
        report = analyze(jobs, since, lead_ids, fallback_butler_ids)
        report["days"] = args.days
        report["unread"] = unread
        if args.projects:
            report["projects"] = analyze_projects(os.path.join(args.state, "projects"))
    if args.git_repo:
        report["git_commits"] = analyze_git_commits(args.git_repo, args.commits)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        print(render_table(report, args.days))
        if unread:
            print(f"未读（超时）：{unread} 条记录")
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
