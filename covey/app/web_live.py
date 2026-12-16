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
import threading
import time
from pathlib import Path

from covey.app import web_live_events, web_turns
from covey.app.web_push_client import WebError
from covey.core import store, web_sync
from covey.core.jobs import find_job_record, job_key
from covey.core.state import read_object
from covey.core.topics import topic_file
from covey.core.trace_store import load_trace

LIVE_POLL_SECONDS = 0.2
LIVE_IDLE_SECONDS = 1.0
LIVE_HEARTBEAT_SECONDS = 2.0
LIVE_TIMEOUT = 8
UNSUPPORTED_RETRY_SECONDS = 300.0
LIVE_TEXT_MAX_CHUNK = 64 * 1024
ACTIVE_STATUSES = ("running", "waiting_user", "cancel_requested")


def _utf16_len(text: str) -> int:
    """JavaScript string length (UTF-16 code units) so ``delta_text_offset`` matches BFF ``body.length`` exactly."""
    if text.isascii():
        return len(text)
    return len(text.encode("utf-16-le")) // 2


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


def live_stage_object(live_state: dict, record: dict | None = None) -> dict | None:
    """Build a v63 ``LiveStageObject`` dict from ``live-state.json`` (enforcing ``redacted``)."""
    if not isinstance(live_state, dict) or not live_state.get("stage"):
        return None
    redacted = bool(live_state.get("redacted") or (record and record.get("redaction_enabled")))
    stage_code = str(live_state.get("stage") or "").strip()
    if not stage_code:
        return None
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
    return (ev.get("kind") or "", round(float(ev.get("ts") or 0.0), 3), str(ev.get("text") or ""))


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

    def wake(self) -> None:
        """Immediate leading-edge trigger (called on job writes or stage updates)."""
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

    def _resolve_turn_seq(self, state: Path, topic: str, jkey: str, live_state: dict) -> int:
        with self.shared.lock:
            known = self.shared.live_turn_seq.get(jkey)
        if isinstance(known, int) and known > 0:
            return known
        ls_seq = live_state.get("turn_seq")
        if isinstance(ls_seq, int) and ls_seq > 0:
            return ls_seq
        try:
            hist = topic_file(state, topic).parent / "history.jsonl"
            if hist.is_file():
                count = sum(1 for line in hist.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip())
                return count + 1
        except OSError:
            pass
        return 1

    def _active_records(self, state: Path, chat: str) -> list[dict]:
        job_store = store.directory_store(state / "jobs")
        rows: list[dict] = []
        for status in ACTIVE_STATUSES:
            for _, rec in job_store.query(chat_id=chat, status=status):
                if isinstance(rec, dict) and rec.get("status") in ACTIVE_STATUSES and rec.get("topic_id"):
                    rows.append(rec)
        return rows

    def _read_live_text(self, state: Path, jkey: str) -> str:
        path = state / "runs" / jkey / "live-text.txt"
        try:
            if not path.is_file():
                return ""
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _build_item(self, state: Path, rec: dict, now_mono: float) -> tuple[dict | None, bool]:
        """Build a delta ``TurnLiveItem`` for one active job. Returns ``(item_or_None, stage_changed)``."""
        jkey = job_key(rec.get("message_id"), rec.get("job_id"))
        topic = str(rec.get("topic_id") or "")
        jid = str(rec.get("job_id") or "")
        live_state = read_live_state(state, rec)
        redacted = bool(live_state.get("redacted") or rec.get("redaction_enabled"))

        cur = self._cursors.get(jkey)
        turn_seq = self._resolve_turn_seq(state, topic, jkey, live_state)
        if cur is None:
            cur = _JobCursor(topic_key=topic, job_id=jid, turn_seq=turn_seq)
            self._cursors[jkey] = cur
        elif turn_seq > cur.turn_seq:
            cur.turn_seq = turn_seq

        stage_obj = live_stage_object(live_state, rec)
        stage_code = stage_obj["code"] if stage_obj else ("waiting_ttft" if rec.get("status") == "running" else "")
        stage_changed = bool(stage_code and stage_code != cur.last_stage)
        state_seq = int(live_state.get("live_seq") or 0) if live_state else -1
        state_changed = state_seq > cur.last_state_seq

        # Incremental text diff (UTF-16 offsets to match JS body.length).
        live_text = self._read_live_text(state, jkey)
        delta_text = ""
        delta_offset: int | None = None
        full_text: str | None = None
        text_changed = False
        if live_text != cur.last_text:
            text_changed = True
            if cur.last_text and live_text.startswith(cur.last_text):
                delta_offset = _utf16_len(cur.last_text)
                delta_text = live_text[len(cur.last_text):]
                if len(delta_text) > LIVE_TEXT_MAX_CHUNK:
                    full_text = web_sync.clip(live_text)
                    delta_text = ""
                    delta_offset = None
            else:
                full_text = web_sync.clip(live_text)

        # Trace steps diff (reuses mtime-cached trace_store).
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

        # Incremental live process events (strictly respecting redacted=True: never read native transcripts when redacted).
        delta_events: list[dict] = []
        packed_events: list[dict] = []
        if not redacted:
            try:
                raw_events = web_live_events.live_events(state, rec, trace_notes)
                packed_events = web_live_events.pack_live_events(raw_events)
            except (OSError, ValueError, KeyError, TypeError):
                packed_events = []
        elif trace_notes:
            # Redacted mode: only sanitized bridge progress notes from trace, never reasoning/native session text.
            packed_events = web_live_events.pack_live_events(
                [{"ts": ts, "kind": "content", "text": text} for ts, text in trace_notes if str(text).strip()]
            )
        cur_sigs = [_event_sig(ev) for ev in packed_events]
        if cur_sigs != cur.last_event_sigs:
            if cur.last_event_sigs and cur_sigs[:len(cur.last_event_sigs)] == cur.last_event_sigs:
                start_i = len(cur.last_event_sigs)
                for offset_i, ev in enumerate(packed_events[start_i:], start=start_i):
                    delta_events.append({**ev, "seq": offset_i + 1})
            else:
                for offset_i, ev in enumerate(packed_events):
                    delta_events.append({**ev, "seq": offset_i + 1})

        # Metrics from live-state.json.
        metrics: dict = {}
        if live_state:
            if live_state.get("ttft_ms") is not None:
                metrics["ttft_ms"] = live_state["ttft_ms"]
            if int(live_state.get("output_tokens") or 0) > 0:
                metrics["output_tokens"] = int(live_state["output_tokens"])
            if float(live_state.get("tokens_per_sec") or 0.0) > 0:
                metrics["tps"] = float(live_state["tokens_per_sec"])
            if live_state.get("context_pct") is not None:
                metrics["context_pct"] = live_state["context_pct"]
        metrics_changed = metrics != cur.last_metrics

        heartbeat_due = (now_mono - cur.last_push_at) >= LIVE_HEARTBEAT_SECONDS
        changed = stage_changed or state_changed or text_changed or bool(delta_steps) or bool(delta_events) or metrics_changed
        if not changed and not heartbeat_due:
            return None, False

        next_live_seq = max(cur.live_seq + 1, state_seq if state_seq > 0 else 1)
        now_wall = self._wall_clock()
        heartbeat_at = live_state.get("heartbeat_at") if live_state else None
        if not isinstance(heartbeat_at, (int, float)):
            heartbeat_at = round(now_wall, 3)

        item: dict = {
            "topic_key": topic,
            "turn_key": f"{topic}:{cur.turn_seq}",
            "turn_seq": cur.turn_seq,
            "job_id": jid,
            "live_seq": next_live_seq,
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
        commit = (jkey, next_live_seq, stage_code, state_seq, live_text, delta_steps, cur_sigs, metrics, now_mono)
        item["_commit"] = commit
        return item, stage_changed

    def _collect_terminal_items(self, state: Path, active_keys: set[str]) -> list[dict]:
        ended_keys = [k for k in list(self._cursors) if k not in active_keys]
        if not ended_keys:
            return []
        items: list[dict] = []
        for jkey in ended_keys:
            cur = self._cursors[jkey]
            rec = find_job_record(state, jkey) or {}
            status = _terminal_status(str(rec.get("status") or "done"))
            items.append({
                "topic_key": cur.topic_key,
                "turn_key": f"{cur.topic_key}:{cur.turn_seq}",
                "turn_seq": cur.turn_seq,
                "job_id": cur.job_id,
                "live_seq": cur.live_seq + 1,
                "process_alive": False,
                "status": status,
                "_drop_key": jkey,
            })
        return items

    def push_once(self) -> int:
        """One fast-channel tick: read active live files, push deltas to ``POST /sync/turn-live``. Returns items sent."""
        chat = self.runtime.access.owner_chat()
        if not chat or not self.env.state_dir:
            return 0
        if not self._endpoint_supported():
            return 0
        state = Path(self.env.state_dir)
        now_mono = self._clock()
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
        raw_items.extend(self._collect_terminal_items(state, active_keys))
        if not raw_items:
            return 0

        commits = [it.pop("_commit", None) for it in raw_items]
        drops = [it.pop("_drop_key", None) for it in raw_items]
        body = {"sync_seq": self._next_sync_seq(), "items": raw_items}
        try:
            self.client.request("POST", "/sync/turn-live", body, timeout=LIVE_TIMEOUT)
        except WebError as exc:
            if exc.status == 404:
                self._mark_unsupported()
                return 0
            self._down += 1
            if self._down == 1 or self._down % 10 == 0:
                self.runtime.log(f"web live push failed ({self._down}): {type(exc).__name__}: {str(exc)[:80]}")
            return 0
        except Exception as exc:  # noqa: BLE001 - never crash fast-channel thread
            self._down += 1
            if self._down == 1 or self._down % 10 == 0:
                self.runtime.log(f"web live push error ({self._down}): {type(exc).__name__}")
            return 0

        self._down = 0
        for c in commits:
            if c is None:
                continue
            jkey, next_live_seq, stage_code, state_seq, live_text, delta_steps, cur_sigs, metrics, push_ts = c
            cur = self._cursors.get(jkey)
            if cur is None:
                continue
            cur.live_seq = next_live_seq
            if stage_code:
                cur.last_stage = stage_code
            if state_seq >= 0:
                cur.last_state_seq = state_seq
            cur.last_text = live_text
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
        """Main loop of the dedicated ``web-live`` thread (200 ms active cadence, 0 ms leading-edge on wake)."""
        while not self.runtime.shutdown.is_set() and not self._stopped.is_set():
            try:
                self.push_once()
            except Exception as exc:  # noqa: BLE001 - isolate tick failure
                self.runtime.log(f"web live loop error: {type(exc).__name__}")
            wait_s = LIVE_POLL_SECONDS if self._cursors else LIVE_IDLE_SECONDS
            if self._down > 0:
                wait_s = min(10.0, max(wait_s, 0.5 * (2 ** min(self._down - 1, 4))))
            self._wake.wait(wait_s)
            self._wake.clear()
