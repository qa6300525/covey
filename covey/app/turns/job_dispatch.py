"""Running a dequeued job (process_reply_job: its Harness's checks, then a task runner or this process) and the
start-up pass over jobs a restart left (notify_stale_jobs: adopted runners, waiting launches, retired Harnesses'
jobs, the butler's lost supplements). JobDispatch is a part of app/unified.py's UnifiedBridgeApp, whose apps
and runtime it reads."""
from __future__ import annotations

from covey.app import butler_harness
from covey.app.turns import detached
from covey.app.project import project_loop
from covey.app.availability import check_or_raise
from covey.app.launch.launch_submit import recover_worktree_launches
from covey.app.topics import retired_notice, topic_target
from covey.core import failure, timing, turn_source
from covey.core.harness import backend_capabilities
from covey.core.jobs import (context_for_job, find_job_record, harness_of, running_job_records,
                                      upsert_job_record)
from covey.core.locks import topic_lock
from covey.core.scheduler import DEFERRED, is_answer_continuation, topic_waiting_for_question
from covey.core.statuses import RUNNING
from covey.core.state import utc_now_iso
from covey.core.store import directory_store
from covey.core.text import error_reason
from covey.core.topics import load_topic, read_topic

BACKEND_UNAVAILABLE = '后端暂不可用，任务尚未执行。'
PRE_START_FAILED = '开工前的检查出错，任务尚未执行。'


class JobDispatch:
    """UnifiedBridgeApp's job hand-off and its start-up recovery of jobs."""

    def process_reply_job(self, job, ctx):
        # One timing line per hand-off (core/timing.py): from the scheduler taking the job to its runner's
        # spawn (detached.run_detached ends it). Inside a task runner its phases join the runner's start.
        flow = None if job.detached_run_dir else timing.begin('job_start', job=f'#{job.job_id}',
                                                               harness=harness_of(job, 'codex'))
        if flow is not None:
            queued = (getattr(job, 'timings', None) or {}).get('queued')
            flow.note(queued_ms=timing.delay_ms(round(queued * 1000), flow.wall) if isinstance(queued, (int, float)) else None)
        try:
            return self._process_reply_job(job, ctx)
        finally:
            timing.end(flow)

    def _process_reply_job(self, job, ctx):
        name = harness_of(job, 'codex')
        app = self.apps.get(name)
        if app is None:
            # A queued job may have been saved before this bot's enabled Harnesses changed.
            self.runtime.unregister_reply_job(job)
            self.close_retired_jobs(ctx)
            return
        if job.detached_run_dir:
            # Adopted after a restart: its runner already passed every check below.
            return detached.run_detached(self, app, job, app.harness.context)
        if job.cancelled_before_start:
            # Stopped while queued: its record and card already say so. No availability notice
            # or recovery card for a job the user cancelled.
            app.runtime.unregister_reply_job(job)
            return
        record_ctx = context_for_job(app.harness.context, job)
        answered = None
        try:
            # A task runner's Bridge made this check just before the handoff, as it did check_or_raise below. In between
            # the binding cannot change: a topic with a task queued or running refuses 换配置 (app/binding.py busy_reason)
            # and the butler's rebinding (app/butler/butler.py write_topic). Read again here, topic.json on the network
            # disk once held a runner's start for 441 s.
            if job.topic_id and not self.runtime.in_runner:
                data = read_topic(record_ctx)
                if data.get('harness_id') != name or (job.binding_revision and data.get('binding_revision') != job.binding_revision):
                    app.record_job_state(record_ctx, job, 'failed', '话题绑定与入队快照不一致，未执行任务')
                    app.runtime.unregister_reply_job(job)
                    project_loop.after_runner(self.runtime.log, ctx.state_dir, job)
                    return
            if self.refuse_source(app, job, record_ctx):
                return
            if not self.runtime.in_runner and job.topic_id:
                with topic_lock(record_ctx):
                    if job.cancelled_before_start:
                        app.runtime.unregister_reply_job(job)
                        return
                    if (not is_answer_continuation(job)
                            and topic_waiting_for_question(ctx.state_dir, job.chat_id, job.topic_id)):
                        self.runtime.log(f'queued job #{job.job_id} deferred before start: topic waits on open question')
                        return DEFERRED
                    if directory_store(ctx.state_dir / 'questions').query(
                            topic_id=job.topic_id, chat_id=job.chat_id, status='set_aside'):
                        # A queued follow-up paused behind a question card that was later set aside takes those set-aside
                        # questions under the topic lock before starting, just as a freshly submitted turn would.
                        answered = app.controls.acknowledge_waiting_answer(record_ctx, job)
        except Exception as exc:  # noqa: BLE001 - any raise here left the job registered and queued, never to start
            # A read of topic.json or the questions on the network disk, the topic lock: what raised stops this job as
            # a startup that failed would, so no job stays queued forever with the owner's later words merged into it.
            self.runtime.log(f'pre-start check failed job=#{job.job_id} harness={name}: {type(exc).__name__}: {error_reason(exc)}')
            self.not_started(app, job, ctx, record_ctx, f'{failure.STARTUP_FAILED}开工前检查出错：{error_reason(exc)}',
                             PRE_START_FAILED)
            return
        if answered is not None:
                try:
                    answered()
                except Exception as exc:  # noqa: BLE001 - the turn starts; only the prior card repaint failed
                    self.runtime.log(f'answered task card not repainted: {type(exc).__name__}')
        try:
            # Pending launch jobs enter the queue directly. Initialize their
            # selected backend here, outside the fast card callback. A task runner's
            # Bridge checked it just before the handoff: Claude's check is
            # `claude auth status`, 1.0-1.5 s, and is not run twice.
            if not self.runtime.in_runner:
                check_or_raise(name, record_ctx)
            timing.mark('check')
            app.harness.ensure_started(record_ctx)
            timing.mark('ready')
        except (OSError, ValueError, RuntimeError) as exc:
            # What it said, not only its kind: "ValueError" alone left the owner and the log nothing to go on.
            reason = error_reason(exc)
            self.runtime.log(f'backend startup failed job=#{job.job_id} harness={name}: {reason}')
            self.not_started(app, job, ctx, record_ctx, failure.STARTUP_FAILED + reason, BACKEND_UNAVAILABLE)
            return
        if self.runtime.detached():
            # The task runs to the end in its own process; restarts and deploys leave it running.
            return detached.run_detached(self, app, job, app.harness.context)
        app.process_reply_job(job, app.harness.context)
        # The Bridge's end of a turn run here, as a runner's exit has it (finish_detached). A task runner comes here
        # too (its runtime.detached() is False), and after_job does nothing there: its Bridge does it once it exits.
        detached.after_job(self, app, job, ctx)
        if not job.progress:
            # A text fallback must still offer topic-scoped recovery now that
            # slash commands are retired. Never infer or rerun a failed send.
            record = find_job_record(ctx.state_dir, job.message_id)
            if record and record.get('status') in {'failed', 'interrupted'}:
                if project_loop.failure_held(self.runtime.log, ctx.state_dir, record):
                    # A lead's wake-up the owner was not in: its receipts go back and the loop wakes the lead again.
                    self.runtime.log(f'wake-up failure not told job=#{job.job_id}: its receipts go back to the lead')
                    return
                try:
                    app.controls.show_recovery_card(record_ctx, record)
                except (OSError, ValueError, RuntimeError) as exc:
                    self.runtime.log(f'recovery card unavailable: {type(exc).__name__}')

    def not_started(self, app, job, ctx, record_ctx, why: str, notice: str) -> None:
        """``job`` failed before it started: its record says ``why`` and it leaves the registry whatever that write did
        (else it stayed queued and never ran), its lead's loop is told, and the owner gets ``notice`` and a recovery card
        unless the lead's wake-up is held (``failure_held``)."""
        try:
            app.record_job_state(record_ctx, job, 'failed', why)
        finally:
            app.runtime.unregister_reply_job(job)
        project_loop.after_runner(self.runtime.log, ctx.state_dir, job)
        if project_loop.failure_held(self.runtime.log, ctx.state_dir, find_job_record(ctx.state_dir, job.message_id) or {}):
            # A lead's wake-up after its turn that did not start either: the owner was told then, the loop tries
            # again a while apart (app/project/project_loop.py limit_wait). Not a message and a card at each try.
            self.runtime.log(f'backend startup notice held job=#{job.job_id}: its lead did not start before either')
            return
        app.messenger.reply(record_ctx, job.chat_id, notice, app.key('startup-failed', job.message_id), voice=app.voice)
        app.controls.show_recovery_card(record_ctx, find_job_record(ctx.state_dir, job.message_id))

    def refuse_source(self, app, job, record_ctx) -> bool:
        """Whether ``job`` came from a source this release does not run (core/turn_source.py refusal: 协作's turns, a newer
        release's): then it is recorded cancelled and never started, with the reason, and its text never runs as the
        owner's message. A job without a source (every one as before) is not looked at further."""
        if turn_source.of(job) is None:
            return False
        refused = turn_source.refusal(job, capabilities=backend_capabilities(app.backend, record_ctx))
        if not refused:
            return False
        job.cancelled_before_start = True
        app.record_job_state(record_ctx, job, 'cancelled', refused)
        app.runtime.unregister_reply_job(job)
        self.runtime.log(f'turn source refused job=#{job.job_id} kind={turn_source.kind(job)}')
        return True

    def notify_stale_jobs(self, ctx):
        import os
        from covey.core import queued_inputs
        recover_worktree_launches(self.topics, ctx)
        detached.adopt_runners(self, ctx)  # Live task runners keep their jobs; only the rest are interrupted.
        detached.reconcile_pending_continuations(ctx.state_dir, log=self.runtime.log)
        queued_inputs.reconcile_dispatching(
            ctx.state_dir,
            current_pid=os.getpid(),
            live_keys=self.runtime.adopted_keys,
            log=self.runtime.log,
        )
        for app in self.apps.values():
            app.notify_stale_jobs(app.harness.context)
        self.close_retired_jobs(ctx)
        self.release_started_launches(ctx)
        # The butler's messages a turn that ended while no Bridge watched never took: turns of their own now.
        # By the butler's Harness now (app/butler/butler.py harness_app), else the one it would run on (app/butler_harness.py).
        butler = getattr(self, "butler", None)
        app = (butler.harness_app(ctx.state_dir)[1] if butler is not None else None) \
            or self.apps.get(butler_harness.default_name(self.apps))
        detached.queue_stranded(self, ctx, app)
        # The ends (after_job) of turns whose task runner exited while no Bridge watched it: a deploy's, a restart's gap.
        detached.end_stranded(self, ctx)
        # Only the state directory's owning Bridge reaches this startup hook, before its workers start.
        from covey.app.model_council import recover_on_start
        recover_on_start(self, ctx)
        from covey.core import subagents as core_subagents
        live_topics = {
            str(r.get("topic_id") or "")
            for _, r in directory_store(ctx.state_dir / "jobs").query()
            if r.get("status") in RUNNING and r.get("topic_id")
        }
        core_subagents.reconcile_orphan_subagents(
            ctx.state_dir,
            live_topics=live_topics,
            grace_seconds=0,
            reason="服务重启时父话题已无在跑任务，子 Agent 未收到结束事件，已自动标记中断",
            log=self.runtime.log,
        )

    def release_started_launches(self, ctx):
        """A restart between 开始任务's acknowledgement and its follow-up left a bound topic's
        messages waiting: queue them, as the follow-up would have (the receipt already said started)."""
        topics = {(r.get("topic_id"), r.get("chat_id")) for _, r in
                  directory_store(ctx.state_dir / "jobs").query(status="waiting_workspace")}
        for topic_id, chat_id in sorted(topics, key=str):
            try:
                topic = load_topic(ctx.state_dir, topic_id)
                app = self.apps.get(topic.get("harness_id"))
                if app is None or not topic.get("workspace_locked"):
                    continue  # Still waiting for its launch card, or its Harness is retired.
                target = topic_target(app, chat_id, topic)
                if released := app.submission.release_waiting(target, chat_id):
                    self.runtime.log(f"released {released} waiting messages of started topic={topic_id[:12]}")
            except Exception as exc:  # noqa: BLE001 - one topic never blocks startup
                self.runtime.log(f"waiting messages not released topic={str(topic_id)[:12]}: {type(exc).__name__}")

    def close_retired_jobs(self, ctx):
        """Unfinished jobs of a Harness no longer in the roster can never run: end each one once."""
        live = detached.live_keys(ctx.state_dir)  # An older release's task runner still finishes its own job.
        for record in running_job_records(ctx.state_dir):
            name = record.get('backend')
            if (not name or name in self.apps or not record.get('key') or record.get('key') in live
                    or record.get('status') not in RUNNING):
                continue
            notice = retired_notice(name)
            upsert_job_record(ctx.state_dir, record['key'], status='interrupted', interrupted_at=utc_now_iso(),
                              status_message=notice)
            self.runtime.log(f"job #{record.get('job_id')} of retired harness={name} marked interrupted")
            if record.get('chat_id') and record.get('topic_id') and record.get('kind') == 'chat':
                self.messenger.send_message(ctx.profile, record['chat_id'], f"任务 #{record.get('job_id')} 停住了：{notice}",
                                            self.voice.key('retired-stale', str(record['key'])),
                                            reply_to_message_id=str(record.get('reply_to_message_id') or ''), voice=self.voice)
