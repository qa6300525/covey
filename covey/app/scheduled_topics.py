"""按星期定时自动开启新会话 at the Bridge (COVEY_SCHEDULED_TOPICS, default off): on configured Asia/Shanghai
weekdays and HH:MM times, opens a new topic with a date-rendered title and starts its first turn directly, optionally
joining a target project and resetting its consecutive wake-up streak so unattended recurring runs do not hit
DEFAULT_WAKES=30.

Off unless COVEY_SCHEDULED_TOPICS is enabled: no worker thread starts and no files are read or written.

Locking and idempotency (AGENTS.md rule 1):
- Under ``resource_lock("scheduled-topics", ...)``, check ``due()`` and record ``pending = {slot, status: "submitting",
  request_id, started_at}`` before releasing the lock.
- Outside any lock, create the topic and send its card via ``butler_topics.topic_start`` with a deterministic
  ``request_id`` (``sched-<hash>``), join ``project_id`` if configured, and reset the project's wake streak.
- If a prior attempt left ``pending`` in ``submitting`` or ``uncertain`` for the same slot (e.g., process crashed
  mid-request), mark it ``uncertain`` and never auto-replay.
"""
from __future__ import annotations

import datetime
import time

from covey.app import butler_topics, project_loop
from covey.core import projects
from covey.core import scheduled_topics as records
from covey.core.butler_requests import Request
from covey.core.loops import every

TICK = 30
START_WAIT = 15  # Let Bridge startup recovery settle before firing scheduled topics.


class ScheduledTopics:
    """Bridge feature that opens scheduled topics on configured weekdays/times when COVEY_SCHEDULED_TOPICS is on."""

    def __init__(self, runtime, butler_env) -> None:
        self.runtime = runtime
        self.butler_env = butler_env

    def enabled(self) -> bool:
        return records.enabled()

    def threads(self):
        """Worker thread, only when COVEY_SCHEDULED_TOPICS is enabled (zero threads when off)."""
        if not self.enabled():
            return ()
        return (("scheduled-topics", self._loop),)

    def _loop(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate="scheduled-topics")

    def tick(self, ctx, now=None) -> None:
        """Check all enabled rules and fire any due slot once."""
        if not self.enabled():
            return
        now = time.time() if now is None else now
        rules = records.load_rules(ctx.state_dir, log=self.runtime.log)
        active = [rule for rule in rules if rule.get("enabled")]
        if not active:
            return
        chat = self.butler_env.chat()
        if not chat:
            return  # Owner's private chat not known yet: retry within CATCH_UP window.
        for rule in active:
            self._run_rule(ctx, rule, now)

    def _run_rule(self, ctx, rule: dict, now: float) -> None:
        rule_id = rule["id"]
        claim = {"slot": None, "request_id": "", "uncertain": False}

        def reserve_slot(state):
            rules_state = dict(state.get("rules") or {})
            entry = dict(rules_state.get(rule_id) or {})
            slot = records.due(rule["weekdays"], rule["minute"], now, entry.get("last_slot"),
                               catch_up=rule["catch_up"])
            if slot is None:
                return None
            pending = entry.get("pending") if isinstance(entry.get("pending"), dict) else None
            if pending and pending.get("slot") == slot:
                status = str(pending.get("status") or "")
                if status in ("submitting", "uncertain"):
                    # Previous attempt did not settle cleanly: never auto-replay.
                    claim["uncertain"] = True
                    claim["slot"] = slot
                    entry["pending"] = {**pending, "status": "uncertain", "updated_at": now}
                    entry["last_slot"] = slot
                    entry["last_status"] = "uncertain"
                    entry["last_at"] = now
                    rules_state[rule_id] = entry
                    return {**state, "rules": rules_state}
                return None
            req_id = records.request_id_for(rule_id, slot)
            claim["slot"] = slot
            claim["request_id"] = req_id
            entry["pending"] = {"slot": slot, "status": "submitting", "request_id": req_id, "started_at": now}
            rules_state[rule_id] = entry
            return {**state, "rules": rules_state}

        def settle_uncertain(state):
            rules_state = dict(state.get("rules") or {})
            entry = dict(rules_state.get(rule_id) or {})
            slot = records.due(rule["weekdays"], rule["minute"], now, entry.get("last_slot"),
                               catch_up=rule["catch_up"])
            if slot is None:
                return None
            pending = entry.get("pending") if isinstance(entry.get("pending"), dict) else None
            claim["uncertain"] = True
            claim["slot"] = slot
            if pending and pending.get("slot") == slot:
                entry["pending"] = {**pending, "status": "uncertain", "updated_at": now}
            else:
                entry["pending"] = {
                    "slot": slot,
                    "status": "uncertain",
                    "request_id": records.request_id_for(rule_id, slot),
                    "updated_at": now,
                }
            entry["last_slot"] = slot
            entry["last_status"] = "uncertain"
            entry["last_at"] = now
            rules_state[rule_id] = entry
            return {**state, "rules": rules_state}

        from covey.core import run_dir
        current_entry = (records.read_state(ctx.state_dir).get("rules") or {}).get(rule_id) or {}
        slot_hint = records.due(
            rule["weekdays"], rule["minute"], now, current_entry.get("last_slot"),
            catch_up=rule["catch_up"],
        )
        if slot_hint is None:
            return
        try:
            with run_dir.inflight_intent(
                ctx.state_dir, kind="scheduled_topic", key=f"{rule_id}-{int(slot_hint)}",
                detail=f"scheduled topic {rule_id}",
                shutdown=getattr(self.runtime, "shutdown", None),
            ) as sched_intent:
                if sched_intent is None:
                    return  # Restart gate active: leave slot unclaimed for the next Bridge.
                self._run_rule_claimed(ctx, rule, rule_id, now, claim, reserve_slot, sched_intent)
        except run_dir.UncertainIntentError:
            records.update_state(ctx.state_dir, settle_uncertain)
            stamp = datetime.datetime.fromtimestamp(claim["slot"] or slot_hint, records.ZONE).strftime("%Y-%m-%d %H:%M")
            self.runtime.log(f"scheduled topic rule={rule_id} slot={stamp} left uncertain; skipped without replay")
            return

    def _run_rule_claimed(self, ctx, rule, rule_id: str, now: float, claim: dict, reserve_slot, sched_intent) -> None:
        from covey.core import run_dir
        if True:
            records.update_state(ctx.state_dir, reserve_slot)
            if claim["uncertain"]:
                stamp = datetime.datetime.fromtimestamp(claim["slot"], records.ZONE).strftime("%Y-%m-%d %H:%M")
                self.runtime.log(f"scheduled topic rule={rule_id} slot={stamp} left uncertain; skipped without replay")
                return
            slot, req_id = claim["slot"], claim["request_id"]
            if slot is None or not req_id:
                return

            # Outside any lock (rule 1): resolve project, create topic card & enqueue first turn.
            project_id = rule.get("project_id") or ""
            project_name = ""
            if project_id:
                if not projects.enabled():
                    self._settle(ctx.state_dir, rule_id, slot, status="failed",
                                 error="COVEY_PROJECTS 未开启，无法归入目标专项")
                    self.runtime.log(f"scheduled topic rule={rule_id} failed: COVEY_PROJECTS disabled")
                    return
                try:
                    proj = projects.read_record(ctx.state_dir, project_id)
                except (KeyError, ValueError, OSError):
                    proj = {}
                if not proj or proj.get("id") != project_id:
                    self._settle(ctx.state_dir, rule_id, slot, status="failed",
                                 error=f"找不到目标专项 {project_id}")
                    self.runtime.log(f"scheduled topic rule={rule_id} failed: project {project_id} not found")
                    return
                if proj.get("state") not in (projects.ACTIVE, projects.PAUSED):
                    self._settle(ctx.state_dir, rule_id, slot, status="failed",
                                 error=f"目标专项 {project_id} 状态为 {proj.get('state')}，未自动开启")
                    self.runtime.log(f"scheduled topic rule={rule_id} skipped: project {project_id} state={proj.get('state')}")
                    return
                project_name = str(proj.get("name") or "")

            title = records.render_template(rule["title"], slot)
            prompt = records.render_template(rule["prompt"], slot)
            args = {
                "title": title,
                "prompt": prompt,
                "why": rule.get("why") or "按星期定时自动开启新会话",
                "user_requested": True,
                "run_mode": rule.get("run_mode") or "direct",
                "_scheduled": True,
            }
            if rule.get("workspace"):
                args["workspace"] = rule["workspace"]
            if rule.get("criteria"):
                args["criteria"] = list(rule["criteria"])
            for opt in ("harness", "model", "effort"):
                if rule.get(opt):
                    args[opt] = rule[opt]
            if rule.get("redaction") is not None:
                args["redaction"] = rule["redaction"]
            if project_id:
                args["_project_id"] = project_id
                args["_project_name"] = project_name

            request = Request(id=req_id, tool="topic_start", args=args, job_key="", created_at=now)
            try:
                answer = butler_topics.topic_start(self.butler_env, request)
            except run_dir.RestartGateBlockedError:
                if not sched_intent.io_started:
                    self._clear_pending(ctx.state_dir, rule_id, slot)
                    sched_intent.abort()
                    return
                self._settle(ctx.state_dir, rule_id, slot, status="uncertain", request_id=req_id,
                             error="RestartGateBlockedError")
                sched_intent.mark_uncertain(reason="RestartGateBlockedError")
                return
            except Exception as exc:  # noqa: BLE001 - network/send uncertainty must never replay
                self._settle(ctx.state_dir, rule_id, slot, status="uncertain", request_id=req_id,
                             error=f"{type(exc).__name__}: {exc}")
                sched_intent.mark_uncertain(reason=type(exc).__name__)
                self.runtime.log(f"scheduled topic rule={rule_id} uncertain: {type(exc).__name__}")
                return

            data = answer.get("data") if isinstance(answer, dict) and isinstance(answer.get("data"), dict) else {}
            topic_id = str(data.get("topic_id") or "")
            label = str(data.get("label") or "")
            if isinstance(answer, dict) and answer.get("ok") and topic_id:
                if project_id:
                    try:
                        projects.add_member(ctx.state_dir, project_id, topic_id)
                    except (KeyError, ValueError, OSError) as exc:
                        self.runtime.log(f"scheduled topic rule={rule_id} add_member failed: {type(exc).__name__}")
                    project_loop.reset_wakes(ctx.state_dir, project_id)
                self._settle(ctx.state_dir, rule_id, slot, status="done", topic_id=topic_id, label=label)
                stamp = datetime.datetime.fromtimestamp(slot, records.ZONE).strftime("%Y-%m-%d %H:%M")
                self.runtime.log(f"scheduled topic opened rule={rule_id} slot={stamp} topic={label or topic_id[:8]}"
                                 + (f" project={project_id[:8]}" if project_id else ""))
                return

            err_text = str((answer or {}).get("text") or "开话题失败")[:200]
            if not topic_id and (err_text == butler_topics.NO_CHAT or ("自动重启恢复" in err_text and not sched_intent.io_started)):
                # Transient: private chat not known yet or deferred before I/O; clear pending without advancing last_slot.
                self._clear_pending(ctx.state_dir, rule_id, slot)
                sched_intent.abort()
                return
            if isinstance(answer, dict) and (data.get("uncertain") or answer.get("uncertain")):
                self._settle(ctx.state_dir, rule_id, slot, status="uncertain", request_id=req_id,
                             topic_id=topic_id, label=label, error=err_text)
                sched_intent.mark_uncertain(reason=err_text)
                self.runtime.log(f"scheduled topic rule={rule_id} uncertain: {err_text}")
                return
            if topic_id:
                # Topic was opened but first turn or follow-up failed: uncertain, do not auto-replay.
                self._settle(ctx.state_dir, rule_id, slot, status="uncertain", request_id=req_id,
                             topic_id=topic_id, label=label, error=err_text)
                sched_intent.mark_uncertain(reason=err_text)
                self.runtime.log(f"scheduled topic rule={rule_id} partial/uncertain topic={label or topic_id[:8]}: {err_text}")
                return
            self._settle(ctx.state_dir, rule_id, slot, status="failed", error=err_text)
            sched_intent.abort()
            self.runtime.log(f"scheduled topic rule={rule_id} failed: {err_text}")

    def _clear_pending(self, state_dir, rule_id: str, slot: float) -> None:
        def edit(state):
            rules_state = dict(state.get("rules") or {})
            entry = dict(rules_state.get(rule_id) or {})
            pending = entry.get("pending") if isinstance(entry.get("pending"), dict) else None
            if pending and pending.get("slot") == slot:
                entry.pop("pending", None)
                rules_state[rule_id] = entry
                return {**state, "rules": rules_state}
            return None
        records.update_state(state_dir, edit)

    def _settle(self, state_dir, rule_id: str, slot: float, *, status: str, request_id: str = "",
                topic_id: str = "", label: str = "", error: str = "") -> None:
        now = time.time()

        def edit(state):
            rules_state = dict(state.get("rules") or {})
            entry = dict(rules_state.get(rule_id) or {})
            entry["last_slot"] = slot
            entry["last_status"] = status
            entry["last_at"] = now
            entry["last_error"] = error
            if topic_id:
                entry["last_topic_id"] = topic_id
            if label:
                entry["last_label"] = label
            if status == "uncertain":
                entry["pending"] = {"slot": slot, "status": "uncertain", "request_id": request_id, "updated_at": now}
            else:
                entry.pop("pending", None)
            rules_state[rule_id] = entry
            return {**state, "rules": rules_state}

        records.update_state(state_dir, edit)
