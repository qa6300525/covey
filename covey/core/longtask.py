"""Long-task status: the thread that watches a running turn (TaskMonitor): elapsed time, real subprocess health and
durable milestones, drawn as the status line by core/status_line.py."""

from __future__ import annotations

import contextlib
import datetime as dt
import threading
import time
from pathlib import Path

from covey.core.checkpoint import checkpoint_delivery, checkpoint_steps, clock_steps, read_checkpoint
from covey.core import first_output
from covey.core.metrics import run_start
from covey.core import progress as turn_progress
from covey.core.turn_words import START_PHASE, UNSET_PHASES
from covey.core import turn_words
from covey.core.state import utc_now_iso, write_json
from covey.core.status_line import (REASONING, THINKING, WAITING_FOR_MODEL, Facts, first_output_alert, status_summary,
                                             status_text, step_text, trace_progress)

LIVE_STATE_MIN_INTERVAL = 0.2  # Minimum interval (seconds) between non-transition live-state.json writes.
LIVE_REASONING_PREVIEW_CHARS = 240
LIVE_SEQ_EPOCH = 1_767_225_600  # 2026-01-01T00:00:00Z; keeps decisecond live_seq well inside PG int32.
LIVE_SEQ_MAX = 2_147_000_000


def _seed_live_seq(now_wall: float) -> int:
    if now_wall >= LIVE_SEQ_EPOCH:
        return min(LIVE_SEQ_MAX, max(1, int((now_wall - LIVE_SEQ_EPOCH) * 10)))
    if now_wall >= 1_577_836_800:
        return min(LIVE_SEQ_MAX, max(1, int(now_wall - 1_577_836_800)))
    return min(LIVE_SEQ_MAX, max(1, int(now_wall)))


# The phase of the checkpoint a turn starts with (app/worker.py): until the model writes its own, the status line
# names no phase (core/turn_words.py UNSET_PHASES).
SEED_PHASE = turn_words.SEED_PHASE


class TaskMonitor:
    def __init__(
        self,
        job,
        checkpoint: Path,
        update,
        persist,
        notify,
        log,
        end_stream,
        clock=time.monotonic,
        long_after=180,
        long_interval=60,
        persist_interval=15.0,
        wall=time.time,
        starting="",
        state=None,
        images=None,
        history=(),
        stuck=None,
        live_state_path: Path | None = None,
        harness_name: str = "",
        redacted: bool = False,
    ):
        """``state``: told (phase, asking) when the checkpoint's phase ("" before one) or a model's question
        waiting for its answer changes, for the card's chat-list preview. ``images``: told the checkpoint each time
        it changes and once more as the monitor stops (app/turn_images.py: the images it lists to show at once).
        ``history``: the 用时 of the topic's earlier turns (core/progress.py turn_seconds), for the estimate;
        ``stuck``: told True when the turn may be stuck (core/progress.py maybe_stuck) and False when it moves again,
        each time that changes (the task card's 看看 button)."""
        self.job, self.checkpoint = job, checkpoint
        self.state, self.last_state = state, None
        self.images = images
        self.update, self.persist, self.notify, self.log = update, persist, notify, log
        self.end_stream, self.clock, self.wall = end_stream, clock, wall
        self.long_after, self.long_interval = long_after, long_interval
        self.persist_interval = persist_interval
        self.last_persist = float("-inf")
        self._last_persisted_material = None
        self.started = clock()
        self.last_progress = self.started
        self.progress_seen = False  # A checkpoint change or progress text, not just the start.
        self.output_at = None  # Wall time of the main task's latest streamed answer text.
        self.reasoning_at = None  # Wall time the backend last said the model began reasoning.
        # Until the backend says its first model call started, the status line shows this (if set).
        self.starting = starting
        self.requested_at = None
        self.phase = START_PHASE
        self.last_event = "尚无阶段进展"
        self.stopped = threading.Event()
        self.lock = threading.RLock()
        self.thread = threading.Thread(target=self.run, daemon=True, name="task-monitor")
        self.frame = 0
        self.last_ui = float("-inf")
        self.last_checkpoint = None
        self.long_mode = False
        self.last_retry = None
        self.reconnects = 0  # How many returns of the device's link were written to the trace.
        # The checkpoint's steps and delivery (core/checkpoint.py), and when the Bridge saw each step start and end,
        # kept on the job's record once the checkpoint had them (``step_fields``).
        self.steps, self.step_times, self.delivery, self.stepped = [], {}, {}, False
        # The turn's progress (core/progress.py): the earlier turns' 用时, the stuck threshold, what it last did and
        # when (the trace's newest step, ``trace_activity``; the checkpoint's change), and whether ``stuck`` was told.
        self.history, self.stuck, self.shown_stuck = list(history or ()), stuck, False
        # The turn's first estimate of its whole 用时 (run so far + eta), kept on the record as ``estimate_seconds``
        # for the web page's 预计 vs 实际 (app/web_sync.py): the first, since the later ones close in on the actual.
        self.estimate = None
        self.stuck_after = turn_progress.stuck_seconds()
        self.newest, self.checkpoint_at = (None, ""), None
        # When the trace's newest step, a command, started while it still runs (core/progress.py running_command): the turn
        # waits for it, which is not being stuck; kept on the record as ``command_since`` for the readers without the trace.
        self.command, self.command_kept = None, False
        self.model_wait, self.wait_kept = None, False
        self.first_output_alert_after = first_output.alert_seconds()
        self.first_output_alert, self._first_output_alert_stage = None, ""
        # The background tasks the turn waits on once its reply is out (core/progress.py background_tasks), described.
        self.background = ()
        self.live_state_path = Path(live_state_path) if live_state_path is not None else None
        self.harness_name = str(harness_name or "")
        self.redacted = bool(redacted)
        self._live_lock = threading.Lock()
        self._live_seq = 0
        self._live_stage = "spawning"
        self._live_stage_since = self.wall()
        self._live_last_write = float("-inf")
        self._settling = False
        self._reasoning_preview = ""
        self._reasoning_chars = 0

    def output(self):
        """Streamed answer text is progress. Lock-free: tick holds the lock across card I/O."""
        self.output_at = self.wall()
        self._write_live_state(force_stage="streaming")

    def reasoning(self, preview: str = "", chars: int = 0):
        """The model began reasoning that streams no text: progress, and no longer waiting. Lock-free too."""
        self.reasoning_at = self.wall()
        if not self.redacted:
            if isinstance(preview, str) and preview.strip():
                self._reasoning_preview = preview.strip()[-LIVE_REASONING_PREVIEW_CHARS:]
            if isinstance(chars, int) and chars > self._reasoning_chars:
                self._reasoning_chars = chars
        self._write_live_state(force_stage="reasoning")

    def request(self):
        """The backend's first model call started: no longer starting. Lock-free too."""
        if self.requested_at is None:
            self.requested_at = self.wall()
            self._write_live_state(force_stage="waiting_ttft")

    def mark_settling(self):
        """Backend finished; entering verification and card delivery."""
        self._settling = True
        self._write_live_state(force_stage="settling", force=True)

    def _derive_live_stage(self, facts=None) -> tuple[str, dict | None]:
        """Derive T387 v1 canonical LiveStageCode and active_step from current monitor + trace state."""
        trace = getattr(self.job, "tool_trace", None)
        active_step = None
        if trace is not None and getattr(trace, "steps", None):
            tlock = getattr(self.job, "trace_lock", None)
            with tlock if tlock is not None else contextlib.nullcontext():
                raw_steps = trace.steps
                if isinstance(raw_steps, dict):
                    order = list(getattr(trace, "step_order", None) or raw_steps.keys())
                    for skey in reversed(order):
                        step = raw_steps.get(skey)
                        if isinstance(step, dict) and step.get("status") == "running":
                            active_step = {
                                "id": str(skey or ""),
                                "title": str(step.get("title") or step.get("detail") or "")[:80],
                                "started_at": step.get("started") if step.get("started") is not None else step.get("started_at"),
                            }
                            break
                else:
                    for step in reversed(list(raw_steps)):
                        if isinstance(step, dict):
                            if step.get("status") == "running":
                                active_step = {
                                    "id": str(step.get("key") or step.get("id") or ""),
                                    "title": str(step.get("title") or step.get("detail") or "")[:80],
                                    "started_at": step.get("started") if step.get("started") is not None else step.get("started_at"),
                                }
                                break
                        elif getattr(step, "status", "") == "running":
                            active_step = {
                                "id": str(getattr(step, "key", "") or ""),
                                "title": str(getattr(step, "title", "") or getattr(step, "detail", "") or "")[:80],
                                "started_at": getattr(step, "started_at", None),
                            }
                            break
        if self._settling:
            return "settling", active_step
        if active_step is not None:
            return "tool_use", active_step
        if self.output_at is not None and (self.reasoning_at is None or self.output_at >= self.reasoning_at):
            return "streaming", active_step
        if self.reasoning_at is not None:
            return "reasoning", active_step
        if self.requested_at is not None:
            return "waiting_ttft", active_step
        timings = getattr(self.job, "timings", None) or {}
        if timings.get("backend_started") or timings.get("backend_requested"):
            return "connecting", active_step
        return "spawning", active_step

    def _failover_overlay(self) -> dict | None:
        raw = getattr(self.job, "failover", None)
        if isinstance(raw, dict) and raw:
            return dict(raw)
        af = getattr(self.job, "auto_fallback", None)
        if isinstance(af, dict) and af:
            frm = af.get("from") if isinstance(af.get("from"), dict) else {}
            to = af.get("to") if isinstance(af.get("to"), dict) else {}
            return {
                "from_model": str(frm.get("model") or ""),
                "to_model": str(to.get("model") or getattr(self.job, "model", "") or ""),
                "from_harness": str(frm.get("harness") or ""),
                "to_harness": str(to.get("harness") or self.harness_name),
                "reason": str(af.get("reason") or "auto_fallback"),
                "at": af.get("at"),
            }
        return None

    def _write_live_state(self, facts=None, *, force_stage: str = "", force: bool = False) -> None:
        """Write optional runs/<key>/live-state.json (T387 v1 schema); stage transitions flush immediately, others throttle 200ms."""
        path = self.live_state_path
        if path is None:
            return
        now_mono = self.clock()
        now_wall = self.wall()
        with self._live_lock:
            stage, active_step = self._derive_live_stage(facts)
            if force_stage and stage != "settling":
                stage = force_stage
            stage_changed = stage != self._live_stage
            if not force and not stage_changed and (now_mono - self._live_last_write) < LIVE_STATE_MIN_INTERVAL:
                return
            if stage_changed:
                self._live_stage = stage
                self._live_stage_since = now_wall
            self._live_seq = min(LIVE_SEQ_MAX, max(self._live_seq + 1, _seed_live_seq(now_wall)))
            self._live_last_write = now_mono
            trace = getattr(self.job, "tool_trace", None)
            tlock = getattr(self.job, "trace_lock", None)
            with tlock if tlock is not None else contextlib.nullcontext():
                in_tokens = int(getattr(trace, "input_tokens", 0) or 0) if trace is not None else 0
                cache_read = int(getattr(trace, "cache_read_tokens", 0) or 0) if trace is not None else 0
                out_tokens = int(getattr(trace, "output_tokens", 0) or 0) if trace is not None else 0
                total_tokens = int(getattr(trace, "total_tokens", 0) or 0) if trace is not None else 0
                if total_tokens <= 0 and (in_tokens > 0 or out_tokens > 0):
                    total_tokens = in_tokens + out_tokens
                gen_secs = float(getattr(trace, "generation_seconds", 0.0) or 0.0) if trace is not None else 0.0
                tps = round(out_tokens / gen_secs, 1) if out_tokens > 0 and gen_secs > 0 else 0.0
                ctx_tokens = getattr(trace, "context_tokens", None) if trace is not None else None
                ctx_window = getattr(trace, "context_window", None) if trace is not None else None
                ttft_sec = getattr(trace, "ttft_seconds", None) if trace is not None else None
            ctx_pct = (round(float(ctx_tokens) / float(ctx_window) * 100.0, 1)
                       if isinstance(ctx_tokens, (int, float)) and isinstance(ctx_window, (int, float)) and ctx_window > 0
                       else None)
            ttft_ms = round(float(ttft_sec) * 1000.0, 1) if isinstance(ttft_sec, (int, float)) else None
            retry_raw = getattr(self.job, "backend_retry", None)
            retry = dict(retry_raw) if isinstance(retry_raw, dict) and retry_raw else None
            failover = self._failover_overlay()
            alive = facts.alive if facts is not None else True
            started_wall = run_start(getattr(self.job, "timings", None))
            elapsed_s = round(max(0.0, now_wall - started_wall), 2) if isinstance(started_wall, (int, float)) and started_wall > 0 else round(max(0.0, now_mono - self.started), 2)
            payload = {
                "v": 1,
                "job_id": str(getattr(self.job, "job_id", "") or getattr(self.job, "message_id", "")),
                "topic_key": str(getattr(self.job, "topic_id", "") or ""),
                "live_seq": self._live_seq,
                "stage": self._live_stage,
                "stage_since": round(self._live_stage_since, 3),
                "heartbeat_at": round(now_wall, 3),
                "elapsed_s": elapsed_s,
                "process_alive": alive if alive is not None else True,
                "model": str(getattr(self.job, "model", "") or ""),
                "harness": self.harness_name,
                "ttft_ms": ttft_ms,
                "retry": retry,
                "failover": failover,
                "active_step": active_step,
                "reasoning_preview": "" if self.redacted else self._reasoning_preview,
                "reasoning_chars": 0 if self.redacted else self._reasoning_chars,
                "input_tokens": in_tokens,
                "cache_read_tokens": cache_read,
                "output_tokens": out_tokens,
                "total_tokens": total_tokens,
                "tokens_per_sec": tps,
                "context_used": ctx_tokens if isinstance(ctx_tokens, (int, float)) and ctx_tokens > 0 else None,
                "context_limit": ctx_window if isinstance(ctx_window, (int, float)) and ctx_window > 0 else None,
                "context_pct": ctx_pct,
                "redacted": self.redacted,
            }
            try:
                write_json(path, payload, ensure_ascii=False)
            except OSError:
                pass

    def tick(self):
        with self.lock:
            if self.stopped.is_set():
                return  # A progress event or retry note after the run: the line has its last words.
            now = self.clock()
            facts, changed = self.facts(now)
            summary = status_summary(facts)
            shown = (facts.phase if facts.phase not in UNSET_PHASES else "",
                     bool(facts.waiting and facts.native_question_active))
            if self.state is not None and shown != self.last_state:
                self.last_state = shown  # Not retried when its write fails: the card's close writes its end.
                self.state(*shown)
            found = facts.progress
            if found is not None:
                self.job.turn_progress = {**found, "at": int(facts.wall)}  # 任务详情 (cards/streaming.py progress_lines).
                if self.estimate is None and found["eta_seconds"] is not None:
                    self.estimate = int(facts.elapsed) + int(found["eta_seconds"])
            if self.stuck is not None and found is not None and found["maybe_stuck"] != self.shown_stuck:
                self.shown_stuck = found["maybe_stuck"]  # Not retried when the write fails: the card shows the line.
                self.stuck(self.shown_stuck)
            retry = facts.retry
            retry_changed = retry != self.last_retry
            self.last_retry = dict(retry)
            alert = first_output_alert(facts)
            alert_changed = False
            if alert is not None and alert["stage"] != self._first_output_alert_stage:
                self._first_output_alert_stage = alert["stage"]
                self.first_output_alert = {**alert, "alerted_at": int(facts.wall)}
                alert_changed = True
                silent_s = int(max(0.0, facts.wall - alert["since"])) if alert.get("since") else int(facts.elapsed)
                self.log(
                    f"first_output_silent job=#{getattr(self.job, 'job_id', '')} stage={alert['stage']} "
                    f"since={alert['since']} silent_s={silent_s} threshold_s={alert['threshold_seconds']} "
                    f"switchable={str(alert['switchable']).lower()} process_alive={facts.alive} "
                    f"harness={self.harness_name} model={getattr(self.job, 'model', '')}"
                )
            step_fields = self.step_fields()
            cmd_fields = self.command_fields()
            wait_fields = self.wait_fields()
            material = (
                facts.alive,
                self.phase,
                facts.waiting,
                facts.native_question_active,
                found["maybe_stuck"] if found is not None else None,
                found["last_activity"] if found is not None else None,
                self.estimate,
                facts.device,
                step_fields,
                cmd_fields,
                wait_fields,
            )
            if changed or retry_changed or alert_changed or material != self._last_persisted_material or now - self.last_persist >= self.persist_interval:
                self.last_persist = now
                self._last_persisted_material = material
                self.persist(
                    elapsed_seconds=int(facts.elapsed),
                    last_progress_age_seconds=int(facts.quiet),
                    process_alive=facts.alive,
                    health_checked_at=utc_now_iso(),
                    phase=self.phase,
                    long_task_summary=summary,
                    checkpoint_path=str(self.checkpoint),
                    **({"last_activity_at": found["last_activity_at"], "last_activity": found["last_activity"]}
                       if found is not None and found["last_activity_at"] is not None else {}),
                    **step_fields,
                    **cmd_fields,
                    **wait_fields,
                    **({"estimate_seconds": self.estimate} if self.estimate is not None else {}),
                    **({"device_state": facts.device} if facts.device else {}),
                )
            if facts.elapsed >= self.long_after and not self.long_mode:
                self.end_stream()
                self.long_mode = True
            interval = self.long_interval if self.long_mode else 2
            if changed or retry_changed or alert_changed or now - self.last_ui >= interval:
                self.last_ui = now
                self.update(status_text(facts))
                self.frame += 1
            self._write_live_state(facts)

    def step_fields(self):
        """The record's ``steps``, ``step_times`` and ``delivery``: nothing for a checkpoint that never had them, so
        a record without them is as before; written on, emptied, once it had them."""
        fields = {"steps": self.steps, "step_times": self.step_times} if self.stepped else {}
        if self.delivery:
            fields["delivery"] = self.delivery
        return fields

    def command_fields(self):
        """The record's ``command_since``: written while a command is the newest step, emptied once when it is not any more;
        nothing for a turn that never had one (a record as before)."""
        if self.command is None and not self.command_kept:
            return {}
        self.command_kept = self.command is not None
        return {"command_since": self.command}

    def wait_fields(self):
        """The record's ``model_wait`` and optional ``first_output_alert``: written while waiting before first output,
        emptied once (``model_wait: None``) once first output arrives; omitted thereafter."""
        fields = {}
        if self.model_wait is not None:
            self.wait_kept = True
            fields[first_output.WAIT] = self.model_wait
        elif self.wait_kept:
            self.wait_kept = False
            fields[first_output.WAIT] = None
        if self.first_output_alert is not None:
            fields[first_output.ALERT] = self.first_output_alert
        return fields

    def facts(self, now):
        """(Facts, whether the checkpoint changed): the checkpoint, the backend process and the trace at
        ``now`` (``clock``). The caller holds the lock. 已运行 counts from the turn's run start, as its 用时 does
        (core/metrics.py run_start: the backend's request), else from the monitor's start."""
        begun = run_start(getattr(self.job, "timings", None))
        elapsed = max(0.0, self.wall() - begun) if begun is not None else now - self.started
        cp, changed = self._checkpoint_progress(now)
        process = self.job.backend_process
        returncode = process.poll() if process is not None else None
        alive = returncode is None if process is not None else None
        quiet = now - self.last_progress
        wall = self.wall()
        activity = self.trace_activity(wall) if self.job.tool_trace is not None else None
        if activity is not None:
            # With a trace, progress is what the backend reported, sub-tasks included.
            ages = [wall - stamp for stamp in (activity[1], self.output_at, self.reasoning_at, self.requested_at)
                    if stamp is not None]
            quiet = max(0, min(ages + [quiet] if self.progress_seen or not ages else ages))
        question = str(cp.get("question") or "").strip()
        retry = self.job.backend_retry
        device = self.device_facts()
        steps, step_doing = step_text(self.steps, self.step_times, wall)
        waiting = cp.get("requires_user") is True and bool(question)
        retry_stalled = bool(retry) and quiet >= 120
        found = self.progress(wall, quiet, elapsed, waiting or (bool(retry) and not retry_stalled), alive)
        trace = self.job.tool_trace
        inputs = [getattr(trace, "input_tokens", None)]
        sub = getattr(trace, "subtask_usage", None)
        if isinstance(sub, dict):
            inputs.extend(level.get("input_tokens") for level in sub.get("levels") or () if isinstance(level, dict))
        self.model_wait = first_output.wait_of(
            self.job,
            output_at=self.output_at,
            reasoning_at=self.reasoning_at,
            requested_at=self.requested_at,
            starting=self.starting,
            now=wall,
            command_since=self.command,
        )
        return Facts(
            input_tokens=sum(n for n in inputs if type(n) is int and n > 0),
            elapsed=elapsed, quiet=quiet, alive=alive, finished=alive is False and returncode == 0,
            phase=self.phase, last_event=self.last_event,
            checked=dt.datetime.now().astimezone().strftime('%m-%d %H:%M:%S'),
            question=question, waiting=cp.get("requires_user") is True and bool(question),
            native_question_active=bool(self.job.native_question_active), activity=activity,
            traced=self.job.tool_trace is not None, wall=wall,
            stirred=(self.progress_seen or self.output_at is not None or self.reasoning_at is not None
                     or self.requested_at is not None),
            retry=retry, epoch=time.time(), long_mode=self.long_mode or elapsed >= self.long_after,
            frame=self.frame, steps=steps, step_doing=step_doing, device=device, progress=found,
            stuck_after=self.stuck_after, background=self.background,
            model_wait=self.model_wait, first_output_alert_after=self.first_output_alert_after,
        ), changed

    def progress(self, wall, quiet, elapsed, waiting, alive=None):
        """The turn's progress now (core/progress.py progress): its last activity ``quiet`` seconds ago, in the words of
        the newest thing seen (the trace's newest step, streamed text, a reasoning start, the model's request, the
        checkpoint's change). The caller holds the lock."""
        seen = [(stamp, words) for stamp, words in (
            self.newest, (self.output_at, "在写回复"), (self.reasoning_at, "在思考"),
            (self.requested_at, "在等模型回复"), (self.checkpoint_at, "更新了进度")) if stamp is not None]
        words = max(seen, key=lambda item: item[0])[1] if seen else ""
        begun = wall - elapsed
        record = {"status": "running", "phase": self.phase, "steps": self.steps, "step_times": self.step_times,
                  "timings": {"backend_requested": begun}, "last_activity_at": wall - quiet, "last_activity": words,
                  "command_since": self.command, "process_alive": alive}
        return turn_progress.progress(record, history=self.history, now=wall, stuck_after=self.stuck_after,
                                      waiting=waiting)

    def device_facts(self):
        """What the link to the device says of the backend process (``details()``, core/device_link.py), kept on the job as
        ``device_state``; None for a process here (one without ``details``, a test's stand-in too). Each time the link
        came back the execution trace gets an entry, once."""
        process = self.job.backend_process
        if process is None or not callable(getattr(type(process), "details", None)):
            return None
        try:
            device = dict(process.details())
        except Exception:  # noqa: BLE001 - a link that cannot say is not a reason to stop the monitor
            return None
        self.job.device_state = device
        count = int(device.get("reconnects") or 0)
        if count > self.reconnects and self.job.tool_trace is not None:
            self.reconnects = count
            import contextlib
            with self.job.trace_lock or contextlib.nullcontext():
                self.job.tool_trace.note(f"device-link-{count}", turn_words.device_reconnected(device), title="设备连接")
        return device

    def _checkpoint_progress(self, now):
        """The checkpoint, and whether it changed beyond its timestamp (which counts as progress)."""
        cp = read_checkpoint(self.checkpoint)
        material = {k: v for k, v in cp.items() if k != "updated_at"}
        changed = bool(material and material != self.last_checkpoint)
        if changed:
            self.last_checkpoint = material
            self.phase = str(cp.get("phase") or self.phase)[:300]
            self.last_event = "阶段记录已更新：" + self.phase
            self.last_progress = now
            self.checkpoint_at = self.wall()
            self.progress_seen = True
            self.steps = checkpoint_steps(cp)
            self.stepped = self.stepped or bool(self.steps)
            self.step_times = clock_steps(self.steps, self.step_times, int(self.wall()))
            self.delivery = checkpoint_delivery(cp) or self.delivery
        if self.images is not None:
            self.images(cp)  # Each reading: a file it lists may be written again, the checkpoint as it was.
        return cp, changed

    def trace_activity(self, now):
        """(current, newest progress stamp, its phrase) from the trace, so a long command or a busy
        sub-task reads as work, not as a hang."""
        import contextlib
        trace = self.job.tool_trace
        if not getattr(trace, "steps", None) and not getattr(trace, "children", None):
            # Without steps (a backend with no steps, an answer with no tool call), a first token, token usage or streamed
            # output says the model has started; a reasoning start, that it is at work. After a reasoning
            # start the first token may be that start (Codex): then only output or tokens move on.
            started = (self.output_at is not None or bool(getattr(trace, "output_tokens", None))
                       or (getattr(trace, "ttft_seconds", None) is not None and self.reasoning_at is None))
            self.command, self.background = None, ()
            current = (THINKING if started else REASONING if self.reasoning_at is not None
                       else self.starting if self.starting and self.requested_at is None else WAITING_FOR_MODEL)
            return current, None, None
        with self.job.trace_lock or contextlib.nullcontext():
            self.newest = turn_progress.newest_activity(trace, now)
            self.command = turn_progress.running_command(trace, now)
            self.background = tuple(turn_progress.background_tasks(trace))
            return trace_progress(trace, now)

    def run(self):
        while not self.stopped.is_set() and not self.job.cancel_event.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - UI failure must not stop computation.
                self.log(f"task monitor update failed: {exc}")
            if self.stopped.wait(15 if self.long_mode else 2):
                break

    def start(self):
        self.thread.start()

    def stop(self):
        """No more ticks, including one under way on another thread. The status line keeps its text
        until the worker writes the run's outcome over it (app/worker.py), so it is never blank."""
        self.stopped.set()
        self.thread.join()
        with self.lock:
            if self.images is not None:  # One written as the turn ended: its last tick may have been before it.
                self.images(read_checkpoint(self.checkpoint), final=True)
