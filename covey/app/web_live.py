"""网页工作台实时流快通道 (v63, COVEY_WEB=1): independent ``web-live`` thread decoupled from ``web-push``'s 1 MiB backlog (S6).

Polls active jobs' ``runs/<key>/live-state.json``, ``traces/<key>.jsonl``, and ``runs/<key>/live-text.txt`` at 200 ms cadence
(0 ms leading-edge on stage transition or job record change) and posts compact delta frames to ``POST /sync/turn-live``
(reusing keep-alive and >= 2 KiB gzip via ``Client.request``). Automatically downgrades to waking ``web-push`` (``/sync/upsert``)
when talking to an older BFF that returns HTTP 404.

Strictly enforces ``redacted=True``: never bypass-reads native session transcripts and always clears ``reasoning_preview`` and
``reasoning_chars`` when redaction is active. Rule 1 (AGENTS.md): no lock is held across HTTP requests.
"""
from __future__ import annotations

import dataclasses
import random
import threading
import time
from pathlib import Path

from covey.app import web_live_events, web_turns
from covey.app.web_push_client import WebError
from covey.core import store
from covey.core.butler import butler_topic_id, is_butler_root_or_track
from covey.core.jobs import find_job_record, job_key
from covey.core.metrics import run_start, timings_of
from covey.core.redaction import is_topic_redacted
from covey.core.state import read_object
from covey.core.trace_store import load_trace

LIVE_POLL_SECONDS = 0.2
LIVE_IDLE_SECONDS = 1.0
LIVE_HEARTBEAT_SECONDS = 2.0
LIVE_TIMEOUT = 8
LIVE_BASE_BACKOFF = 0.5
LIVE_MAX_BACKOFF = 15.0
UNSUPPORTED_RETRY_SECONDS = 300.0
LIVE_TEXT_MAX_CHUNK = 64 * 1024
ACTIVE_STATUSES = ("running", "waiting_user", "cancel_requested")
LIVE_SEQ_EPOCH = 1_767_225_600  # 2026-01-01T00:00:00Z; keeps decisecond live_seq well inside PG int32.
LIVE_SEQ_MAX = 2_147_000_000
CANONICAL_LIVE_STAGES = frozenset({
    "queued", "spawning", "connecting", "waiting_ttft", "reasoning",
    "tool_use", "streaming", "waiting_user", "settling", "done",
})

_LIVE_SEQ_LOCK = threading.Lock()
_LIVE_SEQ_BY_JOB: dict[tuple[str, str], int] = {}


def _seed_live_seq(now_wall: float) -> int:
    if now_wall >= LIVE_SEQ_EPOCH:
        return min(LIVE_SEQ_MAX, max(1, int((now_wall - LIVE_SEQ_EPOCH) * 10)))
    if now_wall >= 1_577_836_800:
        return min(LIVE_SEQ_MAX, max(1, int(now_wall - 1_577_836_800)))
    return min(LIVE_SEQ_MAX, max(1, int(now_wall)))


def next_live_seq(topic_key: str, job_id: str, *, floor: int = 0, wall: float | None = None) -> int:
    """Shared monotonic ``live_seq`` generator across ``web_live`` and ``web_collect`` (restart-safe, PG int32-safe)."""
    now_wall = time.time() if wall is None else float(wall)
    seed = _seed_live_seq(now_wall)
    key = (str(topic_key or ""), str(job_id or ""))
    with _LIVE_SEQ_LOCK:
        prev = _LIVE_SEQ_BY_JOB.get(key, 0)
        val = min(LIVE_SEQ_MAX, max(prev + 1, int(floor or 0), seed))
        if len(_LIVE_SEQ_BY_JOB) > 512:
            _LIVE_SEQ_BY_JOB.clear()
        _LIVE_SEQ_BY_JOB[key] = val
    return val


def current_live_seq(topic_key: str, job_id: str, *, floor: int = 0) -> int:
    """Stable read of the current monotonic ``live_seq`` without bumping on idle polls (ratchets up to ``floor``)."""
    key = (str(topic_key or ""), str(job_id or ""))
    floor_i = int(floor or 0)
    with _LIVE_SEQ_LOCK:
        prev = _LIVE_SEQ_BY_JOB.get(key, 0)
        val = min(LIVE_SEQ_MAX, max(prev, floor_i))
        if val > 0:
            if len(_LIVE_SEQ_BY_JOB) > 512:
                _LIVE_SEQ_BY_JOB.clear()
            _LIVE_SEQ_BY_JOB[key] = val
    return val


def _utf16_len(text: str) -> int:
    """JavaScript string length (UTF-16 code units) so ``delta_text_offset`` matches BFF ``body.length`` exactly."""
    if text.isascii():
        return len(text)
    return len(text.encode("utf-16-le")) // 2


def clip_tail_utf16(text: str, max_units: int = LIVE_TEXT_MAX_CHUNK) -> str:
    """Keep the tail ``max_units`` UTF-16 code units, matching BFF ``body.slice(-65536)``."""
    if not text or max_units <= 0:
        return ""
    if text.isascii():
        return text[-max_units:] if len(text) > max_units else text
    raw = text.encode("utf-16-le")
    max_bytes = max_units * 2
    if len(raw) <= max_bytes:
        return text
    tail = raw[-max_bytes:]
    if len(tail) >= 2:
        unit = int.from_bytes(tail[:2], "little")
        if 0xDC00 <= unit <= 0xDFFF:
            tail = tail[2:]
    return tail.decode("utf-16-le", errors="ignore")


def read_live_text(state_dir, jkey: str) -> str:
    """Read ``runs/<jkey>/live-text.txt``; returns ``""`` when absent or unreadable."""
    if not state_dir or not jkey:
        return ""
    path = Path(state_dir) / "runs" / jkey / "live-text.txt"
    try:
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def read_live_state(state_dir, job: dict) -> dict:
    """Read ``runs/<key>/live-state.json`` for ``job``; returns {} when absent or unreadable."""
    if not state_dir or not isinstance(job, dict):
        return {}
    mid, jid = job.get("message_id"), job.get("job_id")
    if not mid and not jid:
        return {}
    path = Path(state_dir) / "runs" / job_key(mid, jid) / "live-state.json"
    try:
        data = read_object(path)
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) and data.get("stage") else {}


def live_stage_object(live_state: dict, record: dict | None = None, *, state_dir=None) -> dict | None:
    """Build a v63 ``LiveStageObject`` dict from ``live-state.json`` (enforcing ``redacted`` and canonical stage codes)."""
    if not isinstance(live_state, dict) or not live_state.get("stage"):
        return None
    topic_id = (record.get("topic_id") if isinstance(record, dict) else None) or live_state.get("topic_key") or ""
    redacted = bool(
        live_state.get("redacted")
        or (record and record.get("redaction_enabled"))
        or is_topic_redacted(state_dir, topic_id)
    )
    stage_code = str(live_state.get("stage") or "").strip()
    if not stage_code:
        return None
    if stage_code not in CANONICAL_LIVE_STAGES:
        stage_code = "waiting_ttft"
    out: dict = {
        "code": stage_code,
        "since": live_state.get("stage_since"),
        "heartbeat_at": live_state.get("heartbeat_at"),
        "process_alive": bool(live_state.get("process_alive", True)),
        "redacted": redacted,
    }
    if live_state.get("ttft_ms") is not None:
        out["ttft_ms"] = live_state.get("ttft_ms")
    if isinstance(live_state.get("active_step"), dict):
        out["active_step"] = live_state["active_step"]
    if isinstance(live_state.get("retry"), dict):
        out["retry"] = live_state["retry"]
    if isinstance(live_state.get("failover"), dict):
        out["failover"] = live_state["failover"]
    if not redacted:
        preview = str(live_state.get("reasoning_preview") or "")
        rchars = int(live_state.get("reasoning_chars") or 0)
        if preview:
            out["reasoning_preview"] = preview
        if rchars > 0:
            out["reasoning_chars"] = rchars
    else:
        out["reasoning_preview"] = ""
        out["reasoning_chars"] = 0
    return out


def _terminal_status(status: str) -> str:
    if status == "done":
        return "done"
    if status == "cancelled":
        return "stopped"
    return "failed"


def _step_sig(step: dict) -> tuple:
    return (
        step.get("id") or "",
        step.get("kind") or "",
        step.get("status") or "",
        step.get("label") or "",
        step.get("detail") or "",
        step.get("ended_at") or 0,
    )


def _event_sig(ev: dict) -> tuple:
    return (
        ev.get("id") or "",
        int(ev.get("seq") or 0),
        ev.get("kind") or "",
        round(float(ev.get("ts") or 0.0), 3),
        str(ev.get("text") or ""),
    )


def _extract_metrics(live_state: dict, snapshot: dict | None, rec: dict, now_wall: float) -> dict:
    """Assemble ``TurnLiveMetrics`` from ``live-state.json``, trace snapshot, and job timings."""
    metrics: dict = {}
    started = run_start(timings_of(rec)) if isinstance(rec, dict) else None
    if isinstance(live_state.get("elapsed_s"), (int, float)) and not isinstance(live_state.get("elapsed_s"), bool):
        metrics["elapsed_s"] = round(max(0.0, float(live_state["elapsed_s"])), 2)
    elif isinstance(started, (int, float)) and started > 0:
        metrics["elapsed_s"] = round(max(0.0, now_wall - float(started)), 2)

    snap = snapshot if isinstance(snapshot, dict) else {}
    ttft_ms = live_state.get("ttft_ms")
    if ttft_ms is None and isinstance(snap.get("ttft_seconds"), (int, float)):
        ttft_ms = round(float(snap["ttft_seconds"]) * 1000.0, 1)
    if ttft_ms is not None:
        metrics["ttft_ms"] = ttft_ms

    in_tok = int(live_state.get("input_tokens") or snap.get("input_tokens") or 0)
    cache_tok = int(live_state.get("cache_read_tokens") or snap.get("cache_read_tokens") or 0)
    out_tok = int(live_state.get("output_tokens") or snap.get("output_tokens") or 0)
    tot_tok = int(live_state.get("total_tokens") or snap.get("total_tokens") or 0)
    if tot_tok <= 0 and (in_tok > 0 or out_tok > 0):
        tot_tok = in_tok + out_tok
    if in_tok > 0:
        metrics["input_tokens"] = in_tok
    if cache_tok > 0:
        metrics["cache_read_tokens"] = cache_tok
    if out_tok > 0:
        metrics["output_tokens"] = out_tok
    if tot_tok > 0:
        metrics["total_tokens"] = tot_tok

    tps = float(live_state.get("tokens_per_sec") or 0.0)
    if tps <= 0 and out_tok > 0 and float(snap.get("generation_seconds") or 0.0) > 0:
        tps = round(out_tok / float(snap["generation_seconds"]), 1)
    if tps > 0:
        metrics["tps"] = tps

    ctx_used = live_state.get("context_used")
    if ctx_used is None:
        ctx_used = snap.get("context_tokens")
    ctx_limit = live_state.get("context_limit")
    if ctx_limit is None:
        ctx_limit = snap.get("context_window")
    if isinstance(ctx_used, (int, float)) and ctx_used > 0:
        metrics["context_used"] = int(ctx_used)
    if isinstance(ctx_limit, (int, float)) and ctx_limit > 0:
        metrics["context_limit"] = int(ctx_limit)
    ctx_pct = live_state.get("context_pct")
    if ctx_pct is None and isinstance(ctx_used, (int, float)) and isinstance(ctx_limit, (int, float)) and ctx_limit > 0:
        ctx_pct = round(float(ctx_used) / float(ctx_limit) * 100.0, 1)
    if ctx_pct is not None:
        metrics["context_pct"] = ctx_pct
    return metrics


@dataclasses.dataclass
class _JobCursor:
    topic_key: str
    job_id: str
    turn_seq: int
    live_seq: int = 0
    last_stage: str = ""
    last_state_seq: int = -1
    last_text: str = ""
    sent_steps: dict = dataclasses.field(default_factory=dict)  # step_key -> sig
    sent_events: int = 0
    last_event_sigs: list = dataclasses.field(default_factory=list)
    last_push_at: float = 0.0
    last_metrics: dict = dataclasses.field(default_factory=dict)


class WebLive:
    """Dedicated fast-channel publisher for active turns (``POST /sync/turn-live``).

    Isolated from ``WebSync.backlog`` and full passes so heavy snapshot pushes never delay live stages or deltas.
    """

    def __init__(
        self,
        runtime,
        env,
        client,
        shared,
        next_sync_seq,
        *,
        on_fallback=None,
        clock=time.monotonic,
        wall_clock=time.time,
    ) -> None:
        self.runtime = runtime
        self.env = env
        self.client = client
        self.shared = shared
        self._next_sync_seq = next_sync_seq
        self._on_fallback = on_fallback
        self._clock = clock
        self._wall_clock = wall_clock
        self._wake = threading.Event()
        self._stopped = threading.Event()
        self._cursors: dict[str, _JobCursor] = {}
        self._unsupported: dict[str, float] = {}  # base_url -> monotonic ts when 404 was seen
        self._unsupported_logged: set[str] = set()
        self._down = 0
        self._backoff_until = 0.0

    def wake(self) -> None:
        """Immediate leading-edge trigger (called on job writes or stage updates)."""
        self._wake.set()

    def task_ended(self, topic: str = "") -> None:
        """Immediate wake when a task runner finishes so final text/steps flush in order before terminal status."""
        _ = topic
        self._wake.set()

    def stop(self) -> None:
        self._stopped.set()
        self._wake.set()

    def _endpoint_supported(self) -> bool:
        try:
            base = self.client.settings().base_url
        except Exception:  # noqa: BLE001 - config unreadable
            return False
        at = self._unsupported.get(base)
        if at is None:
            return True
        if self._clock() - at >= UNSUPPORTED_RETRY_SECONDS:
            self._unsupported.pop(base, None)
            return True
        return False

    def _mark_unsupported(self) -> None:
        try:
            base = self.client.settings().base_url
        except Exception:  # noqa: BLE001
            base = ""
        if base:
            self._unsupported[base] = self._clock()
            if base not in self._unsupported_logged:
                self._unsupported_logged.add(base)
                self.runtime.log("web live endpoint /sync/turn-live returned 404; falling back to /sync/upsert")
        if callable(self._on_fallback):
            self._on_fallback()

    def _active_records(self, state: Path, chat: str) -> list[dict]:
        job_store = store.directory_store(state / "jobs")
        rows: list[dict] = []
        for status in ACTIVE_STATUSES:
            for _, rec in job_store.query(chat_id=chat, status=status):
                if isinstance(rec, dict) and rec.get("status") in ACTIVE_STATUSES and rec.get("topic_id"):
                    rows.append(rec)
        return rows

    def _read_live_text(self, state: Path, jkey: str) -> str:
        return read_live_text(state, jkey)

    def _compute_text_diff(self, raw_text: str, last_text: str) -> tuple[bool, str, int | None, str | None, str]:
        """Compute UTF-16 incremental or tail-clipped full text diff; NEVER emits ``full_text: ""`` to erase streamed body."""
        clipped = clip_tail_utf16(raw_text)
        if not clipped:
            return False, "", None, None, last_text
        if clipped == last_text:
            return False, "", None, None, last_text
        if last_text and clipped.startswith(last_text):
            delta_offset = _utf16_len(last_text)
            delta_text = clipped[len(last_text):]
            if _utf16_len(delta_text) <= LIVE_TEXT_MAX_CHUNK:
                return True, delta_text, delta_offset, None, clipped
        return True, "", None, clipped, clipped

    def _read_trace_and_events(
        self, state: Path, rec: dict, cur: _JobCursor, *, redacted: bool
    ) -> tuple[dict | None, list[dict], list[dict], list[tuple]]:
        snapshot = None
        trace_notes: list[tuple[float, str]] = []
        delta_steps: list[dict] = []
        try:
            snapshot = load_trace(state, rec) or {}
            steps_dict = snapshot.get("steps") or {}
            for skey in snapshot.get("step_order") or list(steps_dict):
                step = steps_dict.get(skey) or {}
                if step.get("status") == "note" and step.get("title") == "进展说明" and step.get("detail"):
                    ts = float(step.get("started") or step.get("ended") or 0.0)
                    trace_notes.append((ts, str(step["detail"])))
            for idx, step_view in enumerate(web_turns.steps_of(snapshot)):
                sid = str(step_view.get("id") or f"idx:{idx}")
                sig = _step_sig(step_view)
                if cur.sent_steps.get(sid) != sig:
                    delta_steps.append(step_view)
        except (OSError, ValueError, KeyError, TypeError):
            snapshot = None

        packed_events: list[dict] = []
        if not redacted:
            try:
                raw_events = web_live_events.live_events(state, rec, trace_notes)
                packed_events = web_live_events.pack_live_events(raw_events)
            except (OSError, ValueError, KeyError, TypeError):
                packed_events = []
        elif trace_notes:
            packed_events = web_live_events.pack_live_events(
                [{"ts": ts, "kind": "content", "text": text} for ts, text in trace_notes if str(text).strip()]
            )
        cur_sigs = [_event_sig(ev) for ev in packed_events]
        delta_events: list[dict] = []
        if cur_sigs != cur.last_event_sigs:
            sent_ids = {sig[0] for sig in cur.last_event_sigs if sig and sig[0]}
            if sent_ids and all(ev.get("id") for ev in packed_events):
                delta_events = [dict(ev) for ev in packed_events if ev.get("id") not in sent_ids]
                if not delta_events:
                    delta_events = [dict(ev) for ev in packed_events]
            elif cur.last_event_sigs and cur_sigs[:len(cur.last_event_sigs)] == cur.last_event_sigs:
                delta_events = [dict(ev) for ev in packed_events[len(cur.last_event_sigs):]]
            else:
                delta_events = [dict(ev) for ev in packed_events]
        return snapshot, delta_steps, delta_events, cur_sigs

    def _build_item(self, state: Path, rec: dict, now_mono: float) -> tuple[dict | None, bool]:
        """Build a delta ``TurnLiveItem`` for one active job. Returns ``(item_or_None, stage_changed)``."""
        jkey = job_key(rec.get("message_id"), rec.get("job_id"))
        raw_topic = str(rec.get("topic_id") or "")
        chat_id = str(rec.get("chat_id") or "")
        topic = butler_topic_id(chat_id) if (chat_id and is_butler_root_or_track(raw_topic, chat_id)) else raw_topic
        jid = str(rec.get("job_id") or "")
        # Only the collector knows the position after pairing history and inserting queued rows.
        with self.shared.lock:
            turn_seq = self.shared.live_turn_seq.get(jkey)
        if turn_seq is None:
            return None, False
        live_state = read_live_state(state, rec)
        redacted = bool(
            live_state.get("redacted")
            or rec.get("redaction_enabled")
            or is_topic_redacted(state, raw_topic)
            or (topic != raw_topic and is_topic_redacted(state, topic))
        )

        cur = self._cursors.get(jkey)
        if cur is None or cur.turn_seq != turn_seq:
            cur = _JobCursor(topic_key=topic, job_id=jid, turn_seq=turn_seq)
            self._cursors[jkey] = cur

        stage_obj = live_stage_object(live_state, rec, state_dir=state)
        stage_code = stage_obj["code"] if stage_obj else ("waiting_ttft" if rec.get("status") == "running" else "")
        stage_changed = bool(stage_code and stage_code != cur.last_stage)
        state_seq = int(live_state.get("live_seq") or 0) if live_state else -1
        state_changed = state_seq > cur.last_state_seq

        raw_text = self._read_live_text(state, jkey)
        text_changed, delta_text, delta_offset, full_text, committed_text = self._compute_text_diff(raw_text, cur.last_text)
        snapshot, delta_steps, delta_events, cur_sigs = self._read_trace_and_events(state, rec, cur, redacted=redacted)

        now_wall = self._wall_clock()
        metrics = _extract_metrics(live_state, snapshot, rec, now_wall)
        metrics_changed = metrics != cur.last_metrics

        heartbeat_due = (now_mono - cur.last_push_at) >= LIVE_HEARTBEAT_SECONDS
        changed = stage_changed or state_changed or text_changed or bool(delta_steps) or bool(delta_events) or metrics_changed
        if not changed and not heartbeat_due:
            return None, False

        next_seq = next_live_seq(topic, jid, floor=max(cur.live_seq + 1, state_seq if state_seq > 0 else 0), wall=now_wall)
        heartbeat_at = live_state.get("heartbeat_at") if live_state else None
        if not isinstance(heartbeat_at, (int, float)):
            heartbeat_at = round(now_wall, 3)

        item: dict = {
            "topic_key": topic,
            "turn_key": f"{topic}:{cur.turn_seq}",
            "turn_seq": cur.turn_seq,
            "job_id": jid,
            "live_seq": next_seq,
            "heartbeat_at": heartbeat_at,
            "process_alive": bool(live_state.get("process_alive", True)) if live_state else True,
            "redacted": redacted,
            "status": "waiting" if rec.get("status") == "waiting_user" else "running",
        }
        if stage_obj is not None:
            item["stage"] = stage_obj["code"]
            item["live_stage"] = stage_obj
            if stage_obj.get("since") is not None:
                item["stage_since"] = stage_obj["since"]
            if stage_obj.get("ttft_ms") is not None:
                item["ttft_ms"] = stage_obj["ttft_ms"]
            if stage_obj.get("active_step") is not None:
                item["active_step"] = stage_obj["active_step"]
            if stage_obj.get("retry") is not None:
                item["retry"] = stage_obj["retry"]
            if stage_obj.get("failover") is not None:
                item["failover"] = stage_obj["failover"]
            if not redacted:
                if stage_obj.get("reasoning_preview"):
                    item["reasoning_preview"] = stage_obj["reasoning_preview"]
                if stage_obj.get("reasoning_chars"):
                    item["reasoning_chars"] = stage_obj["reasoning_chars"]
            else:
                item["reasoning_preview"] = ""
                item["reasoning_chars"] = 0
        if live_state.get("model"):
            item["model"] = str(live_state["model"])
        if live_state.get("harness"):
            item["harness"] = str(live_state["harness"])
        if full_text is not None:
            item["full_text"] = full_text
        elif delta_text:
            item["delta_text_offset"] = delta_offset
            item["delta_text"] = delta_text
        if delta_steps:
            item["delta_steps"] = delta_steps
        if delta_events:
            item["delta_events"] = delta_events
        if metrics:
            item["metrics"] = metrics

        # Stage cursor commits only after POST succeeds (stored on tuple for commit_post).
        commit = (jkey, next_seq, stage_code, state_seq, committed_text, delta_steps, cur_sigs, metrics, now_mono)
        item["_commit"] = commit
        return item, stage_changed

    def _collect_terminal_items(self, state: Path, active_keys: set[str], now_mono: float) -> list[dict]:
        ended_keys = [k for k in list(self._cursors) if k not in active_keys]
        if not ended_keys:
            return []
        items: list[dict] = []
        now_wall = self._wall_clock()
        for jkey in ended_keys:
            cur = self._cursors[jkey]
            rec = find_job_record(state, jkey) or {}
            status = _terminal_status(str(rec.get("status") or "done"))
            live_state = read_live_state(state, rec)
            redacted = bool(live_state.get("redacted") or rec.get("redaction_enabled") or is_topic_redacted(state, cur.topic_key))
            raw_text = self._read_live_text(state, jkey)
            text_changed, delta_text, delta_offset, full_text, committed_text = self._compute_text_diff(raw_text, cur.last_text)
            snapshot, delta_steps, delta_events, cur_sigs = self._read_trace_and_events(state, rec, cur, redacted=redacted)
            metrics = _extract_metrics(live_state, snapshot, rec, now_wall)
            metrics_changed = bool(metrics) and metrics != cur.last_metrics

            seq_floor = cur.live_seq + 1
            if text_changed or delta_steps or delta_events or metrics_changed:
                flush_seq = next_live_seq(cur.topic_key, cur.job_id, floor=seq_floor, wall=now_wall)
                flush_item: dict = {
                    "topic_key": cur.topic_key,
                    "turn_key": f"{cur.topic_key}:{cur.turn_seq}",
                    "turn_seq": cur.turn_seq,
                    "job_id": cur.job_id,
                    "live_seq": flush_seq,
                    "heartbeat_at": round(now_wall, 3),
                    "process_alive": True,
                    "redacted": redacted,
                    "status": "running",
                    "_commit": (jkey, flush_seq, cur.last_stage, cur.last_state_seq, committed_text, delta_steps, cur_sigs, metrics, now_mono),
                }
                if full_text is not None:
                    flush_item["full_text"] = full_text
                elif delta_text:
                    flush_item["delta_text_offset"] = delta_offset
                    flush_item["delta_text"] = delta_text
                if delta_steps:
                    flush_item["delta_steps"] = delta_steps
                if delta_events:
                    flush_item["delta_events"] = delta_events
                if metrics:
                    flush_item["metrics"] = metrics
                items.append(flush_item)
                seq_floor = flush_seq + 1

            term_seq = next_live_seq(cur.topic_key, cur.job_id, floor=seq_floor, wall=now_wall)
            items.append({
                "topic_key": cur.topic_key,
                "turn_key": f"{cur.topic_key}:{cur.turn_seq}",
                "turn_seq": cur.turn_seq,
                "job_id": cur.job_id,
                "live_seq": term_seq,
                "heartbeat_at": round(now_wall, 3),
                "process_alive": False,
                "redacted": redacted,
                "status": status,
                "_drop_key": jkey,
            })
        return items

    @staticmethod
    def _backoff_delay(exc: Exception, streak: int) -> float:
        """Jittered exponential backoff on 429/5xx/network errors; honors Retry-After on 429."""
        base = min(LIVE_MAX_BACKOFF, LIVE_BASE_BACKOFF * (2 ** min(max(streak - 1, 0), 4)))
        delay = min(LIVE_MAX_BACKOFF, random.uniform(base * 0.75, base * 1.25))
        if isinstance(exc, WebError) and exc.status == 429:
            floor = float(exc.retry_after) if exc.retry_after is not None else max(1.0, delay)
            delay = min(LIVE_MAX_BACKOFF, max(delay, floor))
        return delay

    def _shared_cooldown_remaining(self) -> float:
        """Remaining seconds in the shared Client congestion window (safe with fake/mock clients)."""
        getter = getattr(self.client, "cooldown_remaining", None)
        if callable(getter):
            try:
                val = getter()
            except Exception:  # noqa: BLE001
                return 0.0
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return min(LIVE_MAX_BACKOFF, max(0.0, float(val)))
            return 0.0
        until = getattr(self.client, "_cooldown_until", None)
        if isinstance(until, (int, float)) and not isinstance(until, bool) and until > 0.0:
            return min(LIVE_MAX_BACKOFF, max(0.0, float(until) - self._clock()))
        return 0.0

    def push_once(self) -> int:
        """One fast-channel tick: read active live files, push deltas to ``POST /sync/turn-live``. Returns items sent."""
        chat = self.runtime.access.owner_chat()
        if not chat or not self.env.state_dir:
            return 0
        if not self._endpoint_supported():
            return 0
        now_mono = self._clock()
        if now_mono < self._backoff_until:
            return 0
        shared_rem = self._shared_cooldown_remaining()
        if shared_rem > 0.0:
            self._backoff_until = max(self._backoff_until, now_mono + shared_rem)
            return 0
        state = Path(self.env.state_dir)
        try:
            active = self._active_records(state, chat)
        except Exception as exc:  # noqa: BLE001 - isolate store read error
            self.runtime.log(f"web live active query failed: {type(exc).__name__}")
            return 0

        active_keys: set[str] = set()
        raw_items: list[dict] = []
        for rec in active:
            jkey = job_key(rec.get("message_id"), rec.get("job_id"))
            active_keys.add(jkey)
            item, _ = self._build_item(state, rec, now_mono)
            if item is not None:
                raw_items.append(item)
        raw_items.extend(self._collect_terminal_items(state, active_keys, now_mono))
        if not raw_items:
            return 0

        commits = [it.pop("_commit", None) for it in raw_items]
        drops = [it.pop("_drop_key", None) for it in raw_items]
        # Decoupled from web-push's sync_seq domain so turn-live never contends on backlog_lock or overwrites PG _sync_seq.
        body = {"items": raw_items}
        try:
            resp = self.client.request("POST", "/sync/turn-live", body, timeout=LIVE_TIMEOUT)
        except WebError as exc:
            if exc.status == 404:
                self._mark_unsupported()
                return 0
            self._down += 1
            delay = max(self._backoff_delay(exc, self._down), self._shared_cooldown_remaining())
            self._backoff_until = self._clock() + min(LIVE_MAX_BACKOFF, delay)
            if self._down == 1 or self._down % 10 == 0:
                self.runtime.log(f"web live push failed ({self._down}): {type(exc).__name__}: {str(exc)[:80]}")
            return 0
        except Exception as exc:  # noqa: BLE001 - never crash fast-channel thread
            self._down += 1
            delay = max(self._backoff_delay(exc, self._down), self._shared_cooldown_remaining())
            self._backoff_until = self._clock() + min(LIVE_MAX_BACKOFF, delay)
            if self._down == 1 or self._down % 10 == 0:
                self.runtime.log(f"web live push error ({self._down}): {type(exc).__name__}")
            return 0

        self._down = 0
        self._backoff_until = 0.0
        if isinstance(resp, dict) and "accepted" in resp:
            try:
                accepted = int(resp.get("accepted") or 0)
            except (TypeError, ValueError):
                accepted = len(raw_items)
            if accepted < len(raw_items):
                self.runtime.log(f"web live rejected/partial accepted={accepted}/{len(raw_items)}; resetting cursors for resync")
                now_wall = self._wall_clock()
                affected = {c[0] for c in commits if c is not None} | {d for d in drops if d}
                for jkey in affected:
                    cur = self._cursors.get(jkey)
                    if cur is None:
                        continue
                    cur.live_seq = next_live_seq(cur.topic_key, cur.job_id, floor=cur.live_seq + 1000, wall=now_wall)
                    cur.last_text = ""
                    cur.last_event_sigs = []
                    cur.sent_steps.clear()
                    cur.last_state_seq = -1
                    cur.last_metrics = {}
                return accepted

        for c in commits:
            if c is None:
                continue
            jkey, next_seq, stage_code, state_seq, committed_text, delta_steps, cur_sigs, metrics, push_ts = c
            cur = self._cursors.get(jkey)
            if cur is None:
                continue
            cur.live_seq = next_seq
            if stage_code:
                cur.last_stage = stage_code
            if state_seq >= 0:
                cur.last_state_seq = state_seq
            cur.last_text = committed_text
            for idx, sv in enumerate(delta_steps):
                sid = str(sv.get("id") or f"idx:{idx}")
                cur.sent_steps[sid] = _step_sig(sv)
            cur.last_event_sigs = cur_sigs
            cur.last_metrics = dict(metrics)
            cur.last_push_at = push_ts
        for dkey in drops:
            if dkey:
                self._cursors.pop(dkey, None)
        return len(raw_items)

    def run(self) -> None:
        """Main loop of the dedicated ``web-live`` thread (200 ms active cadence, 0 ms leading-edge on wake).
        During 429/5xx backoff, ``wake()`` cannot short-circuit the cooldown window."""
        while not self.runtime.shutdown.is_set() and not self._stopped.is_set():
            try:
                self.push_once()
            except Exception as exc:  # noqa: BLE001 - isolate tick failure
                self.runtime.log(f"web live loop error: {type(exc).__name__}")
            backoff_rem = max(self._backoff_until - self._clock(), self._shared_cooldown_remaining())
            if self._down > 0 or backoff_rem > 0.0:
                if backoff_rem > 0.0:
                    self._backoff_until = max(self._backoff_until, self._clock() + min(LIVE_MAX_BACKOFF, backoff_rem))
                while not self.runtime.shutdown.is_set() and not self._stopped.is_set():
                    remaining = max(self._backoff_until - self._clock(), self._shared_cooldown_remaining())
                    if remaining <= 0.0:
                        break
                    self._stopped.wait(min(0.1, remaining))
                self._wake.clear()
                continue
            wait_s = LIVE_POLL_SECONDS if self._cursors else LIVE_IDLE_SECONDS
            self._wake.wait(wait_s)
            self._wake.clear()
