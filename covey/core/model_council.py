"""话题内多模型讨论的数据与存储（<state>/topics/<topic>/councils/<id>.json）：记录一次多模型评审/互评的参与者、各轮发言与状态。

Pure data and atomic JSON persistence; no model invocation or network call lives here (app/model_council.py runs the models).
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from covey.core.locks import resource_lock
from covey.core.state import ensure_private_dir, epoch_seconds, read_json, read_object, write_json

FOLDER = "councils"
MAX_PARTICIPANTS = 3
MAX_ROUNDS = 2
MAX_KEPT_PER_TOPIC = 8
ENTRY_BODY_CHARS = 16000
ACTIVE_STATUSES = ("running", "synthesizing")
ANGLES = ("balanced", "critique", "architecture")
ANGLE_LABELS = {
    "balanced": "均等评审",
    "critique": "挑刺与风险",
    "architecture": "架构与落地",
}


def councils_dir(state_dir: Path | str, topic_id: str) -> Path:
    return Path(state_dir) / "topics" / str(topic_id) / FOLDER


def council_path(state_dir: Path | str, topic_id: str, council_id: str) -> Path:
    safe_id = "".join(ch for ch in str(council_id) if ch.isalnum() or ch in ("-", "_"))[:96]
    if not safe_id:
        raise ValueError("council_id 不合法")
    return councils_dir(state_dir, topic_id) / f"{safe_id}.json"


def _clip(text: Any, limit: int = ENTRY_BODY_CHARS) -> str:
    raw = str(text or "")
    if len(raw) <= limit:
        return raw
    return raw[: limit - 16] + "\n\n（内容过长，已截断）"


def save_council(state_dir: Path | str, topic_id: str, record: dict[str, Any]) -> Path:
    path = council_path(state_dir, topic_id, str(record.get("id") or ""))
    ensure_private_dir(path.parent)
    with resource_lock('record', path.absolute()):
        current = read_json(path, {})
        # A late worker flush or an owner stop can race the Bridge settling the synthesis.
        if current.get('status') not in ('done', 'stopped', 'failed'):
            write_json(path, record, ensure_ascii=False)
    return path


def load_council(state_dir: Path | str, topic_id: str, council_id: str) -> dict[str, Any] | None:
    path = council_path(state_dir, topic_id, council_id)
    if not path.is_file():
        return None
    data = read_object(path)
    return data if isinstance(data, dict) and data.get("id") else None


def list_councils(state_dir: Path | str, topic_id: str, *, limit: int = MAX_KEPT_PER_TOPIC) -> list[dict[str, Any]]:
    folder = councils_dir(state_dir, topic_id)
    if not folder.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    try:
        files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []
    for path in files[: max(limit * 2, 16)]:
        data = read_object(path)
        if isinstance(data, dict) and data.get("id"):
            rows.append(data)
    rows.sort(key=lambda r: float(r.get("created_at") or 0.0))
    return rows[-limit:] if len(rows) > limit else rows


def active_topic_ids(state_dir: Path | str) -> set[str]:
    """Return topic IDs that currently have an active multi-model council."""
    from covey.core.jobs import topic_job_records
    from covey.core.statuses import RUNNING

    state = Path(state_dir)
    topics_root = state / "topics"
    if not topics_root.is_dir():
        return set()
    active: set[str] = set()
    try:
        for folder in topics_root.glob(f"*/{FOLDER}"):
            if not folder.is_dir():
                continue
            topic_id = folder.parent.name
            for path in folder.glob("*.json"):
                data = read_object(path)
                if not isinstance(data, dict):
                    continue
                st = data.get("status")
                if st == "running":
                    active.add(topic_id)
                    break
                if st == "synthesizing":
                    sjid = str(data.get("synth_job_id") or "")
                    if not sjid:
                        active.add(topic_id)
                        break
                    jobs = topic_job_records(state, topic_id)
                    sjob = next((r for r in jobs if str(r.get("job_id") or "") == sjid), None)
                    if sjob is None or sjob.get("status") in RUNNING:
                        active.add(topic_id)
                        break
    except OSError:
        return active
    return active


def make_council(
    *,
    council_id: str,
    topic_id: str,
    message_id: str,
    prompt: str,
    participants: list[dict[str, str]],
    rounds: int,
    angle: str = "balanced",
    now: float | None = None,
) -> dict[str, Any]:
    ts = time.time() if now is None else float(now)
    rounds = 2 if int(rounds) >= 2 and len(participants) >= 2 else 1
    angle = angle if angle in ANGLES else "balanced"
    entries: list[dict[str, Any]] = []
    for rnd in range(1, rounds + 1):
        for p in participants:
            entries.append({
                "round": rnd,
                "key": str(p["key"]),
                "harness": str(p.get("harness") or ""),
                "label": str(p.get("label") or p["key"]),
                "status": "running" if rnd == 1 else "pending",
                "started_at": ts if rnd == 1 else None,
                "ended_at": None,
                "seconds": None,
                "body": "",
                "error": "",
            })
    return {
        "id": str(council_id),
        "topic_key": str(topic_id),
        "message_id": str(message_id),
        "prompt": str(prompt),
        "rounds": rounds,
        "angle": angle,
        "status": "running",
        "stage": "round_1",
        "current_round": 1,
        "created_at": ts,
        "updated_at": ts,
        "ended_at": None,
        "synth_job_id": "",
        "brief": "",
        "error": "",
        "participants": [
            {
                "key": str(p["key"]),
                "harness": str(p.get("harness") or ""),
                "harness_title": str(p.get("harness_title") or p.get("harness") or ""),
                "model": str(p.get("model") or ""),
                "label": str(p.get("label") or p["key"]),
            }
            for p in participants
        ],
        "entries": entries,
    }


SYNTHESIS_END = {'done': 'done', 'continued': 'done', 'failed': 'failed', 'interrupted': 'failed', 'cancelled': 'stopped'}


def settle_synthesis(state_dir, topic_id, council_id, *, cold=False) -> bool:
    """Settle from the matching job on disk. Return True while the Bridge still needs to watch it."""
    from covey.core.jobs import find_job_record, job_file

    record = read_json(council_path(state_dir, topic_id, council_id), {})
    if record.get('status') != 'synthesizing':
        return False
    number = str(record.get('synth_job_id') or '')
    for prefix in ('web-council-synth-', 'council-synth-'):
        key = prefix + council_id
        job = read_json(job_file(state_dir, key), {})
        if (job and job.get('topic_id') == topic_id and job.get('message_id') == key
                and (not number or number == str(job.get('job_id')))):
            break
    else:
        # Only a cold Bridge knows there is no old thread still enqueuing this synthesis.
        # Historical syntheses carry the job number. Resolve it within the council's own topic.
        candidate = find_job_record(Path(state_dir), number) if number.isdecimal() else None
        job = candidate if candidate and candidate.get('topic_id') == topic_id else None
        if not job and not cold:
            return True

    status = SYNTHESIS_END.get(job.get('status')) if job else 'failed'
    if not status:
        return True
    ended = (epoch_seconds(job.get('updated_at')) if job else None) or time.time()
    record.update(status=status, stage=status, ended_at=ended, updated_at=ended)
    if job:
        record['synth_job_id'] = str(job['job_id'])
    else:
        record['error'] = 'Bridge 重启后找不到这场讨论的汇总任务'
    save_council(state_dir, topic_id, record)
    return False


def web_view(record: dict[str, Any], *, synth_job: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a compact, UI-ready view of a council record for topic.data.councils."""
    status = str(record.get("status") or "running")
    stage = str(record.get("stage") or "round_1")
    ended_at = record.get("ended_at")
    if status == "synthesizing" and isinstance(synth_job, dict):
        jstatus = str(synth_job.get("status") or "")
        # The old card also shows a synthesis that paused to ask the owner as finished for display.
        shown = 'done' if jstatus == 'waiting_user' else SYNTHESIS_END.get(jstatus)
        if shown:
            status = stage = shown
            ended_at = ended_at or synth_job.get('updated_at') or record.get('updated_at')

    entries = []
    for e in record.get("entries") or ():
        if not isinstance(e, dict):
            continue
        entries.append({
            "round": int(e.get("round") or 1),
            "key": str(e.get("key") or ""),
            "harness": str(e.get("harness") or ""),
            "label": str(e.get("label") or e.get("key") or ""),
            "status": str(e.get("status") or "pending"),
            "started_at": e.get("started_at"),
            "ended_at": e.get("ended_at"),
            "seconds": e.get("seconds"),
            "body": _clip(e.get("body") or ""),
            "error": str(e.get("error") or "")[:200],
        })
    return {
        "id": str(record.get("id") or ""),
        "message_id": str(record.get("message_id") or ""),
        "prompt": str(record.get("prompt") or "")[:400],
        "rounds": int(record.get("rounds") or 1),
        "angle": str(record.get("angle") or "balanced"),
        "status": status,
        "stage": stage,
        "current_round": int(record.get("current_round") or 1),
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
        "ended_at": ended_at,
        "synth_job_id": str(record.get("synth_job_id") or ""),
        "brief": str(record.get("brief") or "")[:6000],
        "error": str(record.get("error") or "")[:240],
        "participants": [
            {
                "key": str(p.get("key") or ""),
                "harness": str(p.get("harness") or ""),
                "harness_title": str(p.get("harness_title") or p.get("harness") or ""),
                "model": str(p.get("model") or ""),
                "label": str(p.get("label") or p.get("key") or ""),
            }
            for p in (record.get("participants") or ())
            if isinstance(p, dict) and p.get("key")
        ],
        "entries": entries,
    }
