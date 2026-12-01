"""A safety stop is final, including stops and pending retries adopted from older runners."""
from __future__ import annotations

from types import SimpleNamespace
from unittest import mock
import uuid

from support.fake_backends import RecordingBackend
from support.world import UnifiedCase
from covey.app import policy_guard
from covey.app.unified import OUTBOX_STEPS
from covey.core.harness import RunResult
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.result import ExecutionOutcome
from covey.core.state import write_json


def event(category='cyber', kind='refusal'):
    return {'kind': kind, 'category': category, 'source_model': '', 'target_model': '', 'scope': 'main',
            'child_id': '', 'response_id': '', 'evidence': 'refusal_stop' if kind == 'refusal' else 'fallback_block'}


class Refusing(RecordingBackend):
    """Stops every turn on an official refusal of ``category`` seen in its stream, as Claude's runtime does;
    ``category`` None ends the turn as a plain failure."""

    def __init__(self, category='cyber', kind='refusal'):
        super().__init__()
        self.category, self.kind = category, kind

    def run(self, request):
        self.calls.append((request.context, request.prompt, request.session_id))
        done = dict(identity_confirmed=True, cleanup_confirmed=True, protection_confirmed=True)
        if self.category is None:
            outcome = ExecutionOutcome('failed', 'process_exit', **done)
        else:
            outcome = ExecutionOutcome('cancelled', 'policy_' + self.kind, policy_event=event(self.category, self.kind),
                                       **done)
        # A new session each turn: a refused one is blocked for good.
        return RunResult(outcome.failure_reply(), str(uuid.uuid4()), True, None, outcome)


class PolicyRetryTest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.claude = self.app.apps['claude']
        self.backend = self.claude.harness.backend = Refusing()
        self.claude.cards.replace_record_card = mock.Mock(return_value=True)
        self.claude.cards.set_record_activity = mock.Mock(return_value=True)
        self.claude.cards.update_record_elements = mock.Mock(return_value=True)

    def stopped(self, mid='task', category='cyber', kind='refusal'):
        """A Claude task in its own topic stopped by a refusal of ``category``: its record."""
        self.backend.category, self.backend.kind = category, kind
        self.receive(mid, '测试输入')
        _, ctx = self.route(mid)
        self.app.topics.select_harness(ctx, 'chat', 'claude')
        app, ctx = self.route(mid)
        app.submission.start_workspace(ctx, 'chat', ctx.workspace_name)
        job = self.app.runtime.jobs.queue.get_nowait()
        app.process_reply_job(job, app.harness.context)
        self.topic_ctx = ctx
        return find_job_record(self.ctx.state_dir, job.message_id)

    def tick(self, record):
        for step in OUTBOX_STEPS:  # As the Bridge's outbox loop runs it.
            step(self.app, self.ctx)
        return find_job_record(self.ctx.state_dir, record['key'])

    def queued(self):
        return list(self.app.runtime.jobs.queue.queue)

    def guarded(self, mid, *, phase='stopped', notice='pending', marker=True, category='cyber'):
        """A running Claude task the policy guard claimed (``marker``: by this release) and stopped on a refusal of
        ``category``: (its record, its intent's path, the guard's gateway)."""
        base = self.stopped(mid + '-earlier', category=None)
        record = upsert_job_record(self.ctx.state_dir, mid, **{
            **{k: v for k, v in base.items() if k not in ('key', 'revision', 'schema_version')},
            'message_id': mid, 'job_id': base['job_id'] + 1, 'status': 'running', 'status_message': '执行中',
            'final_text': '', 'execution_status': '', 'policy_guard_requested': True})
        intent = policy_guard.intent_path(self.ctx.state_dir, record['key'])
        write_json(intent, {'key': record['key'], 'job_id': record['job_id'], 'phase': phase, 'notice': notice,
                            'attempts': 0, 'next_attempt': 0, 'card_updated': False,
                            'observation': {'id': 'audit:' + mid, 'event': event(category)},
                            **({'fallback_retry': True} if marker else {})})
        return record, intent, SimpleNamespace(apps=self.app.apps, runtime=self.app.runtime)


    def test_refusals_stop_without_a_second_job(self):
        for category in ('cyber', 'bio', 'unspecified'):
            with self.subTest(category=category):
                record = self.stopped(category, category)
                self.assertEqual(record['status'], 'cancelled')
                self.assertIn('不会自动重试', record['final_text'])
                self.tick(record)
                self.assertEqual(self.queued(), [])
                self.assertNotIn('policy_retry_state', record)

    def test_guard_finishes_old_intent_without_retry(self):
        record, intent, gateway = self.guarded('adopted', category='bio')
        policy_guard.finish(gateway, self.ctx, intent)
        updated = self.tick(record)
        self.assertEqual(updated['status'], 'cancelled')
        self.assertFalse(updated['native_resume_allowed'])
        self.assertIn('不会自动重试', updated['final_text'])
        self.assertEqual(self.queued(), [])

    def test_outbox_cancels_pending_retry_from_old_runner(self):
        record = self.stopped(category='unspecified')
        pending = upsert_job_record(self.ctx.state_dir, record['key'], policy_retry_state='pending',
                                    policy_retry_model='claude-old', policy_retry_category='bio')
        self.assertEqual(self.tick(pending)['policy_retry_state'], 'cancelled')
        self.tick(pending)
        self.assertEqual(self.queued(), [])
