"""Task-card writes (app/clicks/task_card.py, app/clicks/cards.py): one slow card does not hold another, failed writes are
counted, a replacement card keeps the first card's facts, a card's writes keep to its pace, and its close takes its
streaming off whatever became of it."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.fake_lark import FakeCardKit
from covey.feishu.messenger import Messenger
from covey.core.card_limits import CARD_WRITES, TARGET_WRITES, WRITE_BURST
from covey.core.jobs import BridgeReplyJob, find_job_record, record_bridge_job_state
from covey.app.clicks.task_card import StreamingCard, StreamingReply, WritePace, write_live


def stream_card():
    """A StreamingCard over a Messenger whose CardKit calls a test's FakeCardKit takes."""
    return StreamingCard('test', 'test', 'answer', StreamingReply, lambda *a: None, lambda x: x,
                         mock.Mock(return_value=True), lambda s, n: s, Messenger(lambda *a: None),
                         lambda *a, **k: (None, False), card_limit=10000, update_interval=0)


class CardIsolationTest(unittest.TestCase):
    def test_slow_card_does_not_block_other_card(self):
        runtime = StreamingCard('test', 'test', 'answer', StreamingReply, lambda *a: None, lambda x: x,
                                mock.Mock(return_value=True), lambda s, n: s, Messenger(lambda *a: None),
                                lambda *a, **k: (None, False), card_limit=10000, update_interval=0)
        def progress(cid):
            return SimpleNamespace(card_id=cid, message_id=cid, element_id='answer', sequence=0,
                disabled=False, last_content='', last_update_at=0, update_failures=0)
        a, b = progress('a'), progress('b')
        entered, release = threading.Event(), threading.Event()
        def send(profile, method, url, *args, **kwargs):
            if '/cards/a/' in url:
                entered.set()
                release.wait(3)
            return {'ok':True}
        with FakeCardKit(side_effect=send), ThreadPoolExecutor(2) as pool:
            first = pool.submit(runtime.update, None, a, 'A')
            try:
                self.assertTrue(entered.wait(1))
                self.assertTrue(pool.submit(runtime.update, None, b, 'B').result(1))
            finally:
                release.set()
            first.result(2)


class CardFailureCountTest(unittest.TestCase):
    """The job record keeps every failed card write, though a later success resets the
    consecutive count that disables a card."""

    def test_record_counts_failures_across_successes_and_replacement_cards(self):
        runtime = StreamingCard('test', 'test', 'answer', StreamingReply, lambda *a: None, lambda x: x,
                                mock.Mock(return_value=True), lambda s, n: s, Messenger(lambda *a: None),
                                lambda *a, **k: (None, False), card_limit=10000, update_interval=0)
        job = BridgeReplyJob(job_id=1, user_text='x', chat_id='c', message_id='m', timeout=0,
                             progress=StreamingReply('card', 'm'))
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)

            def record():
                record_bridge_job_state(state_dir=state, backend='claude', job=job, status='running')
                return find_job_record(state, 'm')['card_update_failures']

            with FakeCardKit(side_effect=[None, {'ok': True}, None]):
                for content in ('A', 'B', 'C'):
                    runtime.update(None, job.progress, content, force=True)
            self.assertEqual(job.progress.update_failures, 1)
            self.assertEqual(record(), 2)
            with mock.patch.object(StreamingCard, 'create', return_value=StreamingReply('card2', 'm2')):
                self.assertTrue(runtime.replace_card(None, job, 'D', 'failed', 'test'))
            self.assertEqual(job.progress.card_id, 'card2')
            self.assertEqual(record(), 2)
            # Past the replacement limit the job has no card; the saved total stays.
            self.assertFalse(runtime.replace_card(None, job, 'E', 'failed', 'test'))
            self.assertIsNone(job.progress)
            self.assertEqual(record(), 2)

    def test_update_job_waits_for_three_consecutive_failures_before_replacing_card(self):
        runtime = stream_card()
        job = BridgeReplyJob(job_id=1, user_text='x', chat_id='c', message_id='m', timeout=0,
                             progress=StreamingReply('card1', 'm'))
        with FakeCardKit(side_effect=[None, None, {'ok': True}, None, None, None]), \
                mock.patch.object(StreamingCard, 'create', return_value=StreamingReply('card2', 'm2')) as created:
            # First two failures must not replace or disable the card.
            self.assertFalse(runtime.update_job(None, job, 'A', force=True, idempotency_prefix='test'))
            self.assertFalse(runtime.update_job(None, job, 'B', force=True, idempotency_prefix='test'))
            created.assert_not_called()
            self.assertEqual((job.progress.card_id, job.progress.update_failures, job.progress.disabled), ('card1', 2, False))
            # A success resets the consecutive failure counter.
            self.assertTrue(runtime.update_job(None, job, 'C', force=True, idempotency_prefix='test'))
            self.assertEqual(job.progress.update_failures, 0)
            # Two more failures still keep the original card; the third consecutive failure triggers replacement.
            self.assertFalse(runtime.update_job(None, job, 'D', force=True, idempotency_prefix='test'))
            self.assertFalse(runtime.update_job(None, job, 'E', force=True, idempotency_prefix='test'))
            created.assert_not_called()
            self.assertTrue(runtime.update_job(None, job, 'F', force=True, idempotency_prefix='test'))
            created.assert_called_once()
            self.assertEqual(job.progress.card_id, 'card2')


class ReplacementCardTest(unittest.TestCase):
    """A replacement card is drawn from a copy of the job: the copy keeps what the first card was drawn
    with (app/clicks/cards.py create_streaming_reply), not the declared defaults or no attribute at all."""

    def test_a_replacement_card_keeps_the_first_cards_facts(self):
        runtime = StreamingCard('test', 'test', 'answer', StreamingReply, lambda *a: None, lambda x: x,
                                mock.Mock(return_value=True), lambda s, n: s, Messenger(lambda *a: None),
                                lambda *a, **k: (None, False), card_limit=10000, update_interval=0)
        job = BridgeReplyJob(job_id=1, user_text='x', chat_id='c', message_id='m', timeout=0,
                             progress=StreamingReply('card', 'm'))
        facts = {'harness_capabilities': SimpleNamespace(steering=True), 'topic_label': 'T7',
                 'model_label': 'Claude · Opus 5.5', 'workspace_label': 'repo'}
        for name, value in facts.items():
            setattr(job, name, value)
        drawn = []
        with mock.patch.object(StreamingCard, 'create',
                               side_effect=lambda profile, copy, content: drawn.append(copy) or StreamingReply('card2', 'm2')):
            self.assertTrue(runtime.replace_card(None, job, 'D', 'failed', 'test'))
        self.assertTrue(drawn[0].message_id.startswith('m-replacement-'))
        self.assertEqual({name: getattr(drawn[0], name, None) for name in facts}, facts)
        # A job never shown with them gets none: the card's own defaults stay.
        bare = BridgeReplyJob(job_id=2, user_text='x', chat_id='c', message_id='n', timeout=0,
                              progress=StreamingReply('card', 'n'))
        with mock.patch.object(StreamingCard, 'create',
                               side_effect=lambda profile, copy, content: drawn.append(copy) or StreamingReply('card3', 'n2')):
            self.assertTrue(runtime.replace_card(None, bare, 'D', 'failed', 'test'))
        self.assertFalse(any(hasattr(drawn[1], name) for name in ('workspace_label', 'input_parts')))


class WritePaceTest(unittest.TestCase):
    """A8: a task card had no write limit of its own. Its writes were only kept one at a time by the card lock, and
    with fast writes (the SDK in the process) they could come close to Feishu's 10 a second for one card."""

    def test_writes_go_back_to_back_up_to_the_burst_then_at_the_target_rate(self):
        self.assertLess(TARGET_WRITES + WRITE_BURST, CARD_WRITES)  # Room under Feishu's limit for the urgent ones.
        now = [100.0]
        pace = WritePace(clock=lambda: now[0])
        self.assertEqual([pace.take() for _ in range(WRITE_BURST)], [0.0] * WRITE_BURST)
        self.assertAlmostEqual(pace.take(), 1 / TARGET_WRITES)
        now[0] += 1 / TARGET_WRITES  # It waited its turn.
        self.assertAlmostEqual(pace.take(), 1 / TARGET_WRITES)
        now[0] += 10  # A quiet card gets its burst back, no more.
        self.assertEqual([pace.take() for _ in range(WRITE_BURST)], [0.0] * WRITE_BURST)
        self.assertGreater(pace.take(), 0)

    def test_an_urgent_write_never_waits_and_leaves_no_debt(self):
        now = [0.0]
        pace = WritePace(clock=lambda: now[0])
        for _ in range(WRITE_BURST):
            pace.take()
        self.assertEqual([pace.take(urgent=True) for _ in range(5)], [0.0] * 5)
        self.assertAlmostEqual(pace.take(), 1 / TARGET_WRITES)  # The next ordinary write waits one turn, no more.

    def test_a_live_card_s_writes_wait_their_turn_and_none_is_dropped(self):
        progress = StreamingReply('card-p', 'm')
        messenger = mock.Mock(**{'write_card.return_value': {'code': 0}})

        def write(urgent=False):
            return write_live(messenger, None, progress, 'PATCH', 'elements/answer', {}, key=str, log=lambda *_: None,
                              urgent=urgent)
        with mock.patch('covey.app.clicks.task_card.time.sleep') as sleep:
            for _ in range(WRITE_BURST + 2):
                self.assertTrue(write())
            self.assertEqual(sleep.call_count, 2)
            self.assertTrue(write(urgent=True))  # A run's end, a stop, a question: at once.
            self.assertEqual(sleep.call_count, 2)
        self.assertEqual(messenger.write_card.call_count, WRITE_BURST + 3)
        self.assertNotIn('write_pace', StreamingReply('card-p', 'm').__dict__)  # Made at the first write, per card.

    def test_update_and_write_live_release_cross_process_card_lock_while_sleeping(self):
        import fcntl
        import os
        from covey.core.file_lock import open_lock
        from covey.core.locks import card_lock, configure_card_locks

        def flock_free(lock) -> bool:
            fd = open_lock(lock.path)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
                return True
            finally:
                os.close(fd)

        with tempfile.TemporaryDirectory() as root:
            prev = configure_card_locks(Path(root))
            self.addCleanup(configure_card_locks, prev)

            # 1. StreamingCard.update paces completely outside card_lock, then re-acquires it for write_card.
            progress = StreamingReply('card_pace_update', 'm1')
            progress.write_pace = WritePace(clock=lambda: 100.0)
            lock = card_lock(progress)
            sleep_lock_free = []
            write_lock_free = []
            messenger = mock.Mock()
            messenger.write_card.side_effect = lambda *a, **kw: write_lock_free.append(flock_free(lock)) or {'code': 0}
            stream = StreamingCard('test', 'test', 'answer', StreamingReply, lambda *a: None, lambda x: x,
                                   mock.Mock(return_value=True), lambda s, n: s, messenger,
                                   lambda *a, **k: (None, False), card_limit=10000, update_interval=0)
            with mock.patch('covey.app.clicks.task_card.time.sleep',
                            side_effect=lambda _s: sleep_lock_free.append(flock_free(lock))):
                for idx in range(WRITE_BURST + 1):
                    self.assertTrue(stream.update(None, progress, f'body-{idx}', force=True))
            self.assertEqual(sleep_lock_free, [True])
            self.assertTrue(write_lock_free and all(free is False for free in write_lock_free))

            # 2. Outer caller holding SharedFileLock (e.g. Cards._write) still releases cross-process flock during sleep.
            nested = StreamingReply('card_pace_nested', 'm2')
            nested.write_pace = WritePace(clock=lambda: 100.0)
            nested_lock = card_lock(nested)
            nested_sleep_free = []
            nested_write_free = []
            messenger2 = mock.Mock()
            messenger2.write_card.side_effect = lambda *a, **kw: nested_write_free.append(flock_free(nested_lock)) or {'code': 0}
            with mock.patch('covey.app.clicks.task_card.time.sleep',
                            side_effect=lambda _s: nested_sleep_free.append(flock_free(nested_lock))):
                with nested_lock:
                    for _ in range(WRITE_BURST + 1):
                        self.assertTrue(write_live(messenger2, None, nested, 'PATCH', 'elements/answer', {},
                                                   key=str, log=lambda *_: None))
            self.assertEqual(nested_sleep_free, [True])
            self.assertTrue(nested_write_free and all(free is False for free in nested_write_free))
            self.assertTrue(flock_free(nested_lock))

    def test_write_pace_take_is_thread_safe_under_concurrent_callers(self):
        import time as _time
        pace = WritePace(rate=TARGET_WRITES, burst=WRITE_BURST, clock=lambda: 100.0)
        first_entered = threading.Event()
        second_started = threading.Event()
        overlapped = []
        in_clock = [0]

        def clock():
            in_clock[0] += 1
            if in_clock[0] > 1:
                overlapped.append(True)
            if not first_entered.is_set():
                first_entered.set()
                second_started.wait(timeout=1.0)
                _time.sleep(0.05)
            in_clock[0] -= 1
            return 100.0

        pace.clock = clock
        t1 = threading.Thread(target=pace.take)
        t1.start()
        self.assertTrue(first_entered.wait(timeout=1.0))
        second_started.set()
        t2 = threading.Thread(target=pace.take)
        t2.start()
        t1.join(timeout=2.0)
        t2.join(timeout=2.0)
        self.assertEqual(overlapped, [])
        self.assertAlmostEqual(pace.tokens, float(WRITE_BURST - 2))


class CloseTest(unittest.TestCase):
    """A7: a card's chat-list preview stayed at 在做 or [生成中...]: a failed close was not tried again, a card disabled
    by failed writes was never closed, and a card a replacement took over from was left streaming."""

    def test_a_close_sends_only_what_changed_and_a_card_disabled_by_failed_writes_still_gets_it(self):
        stream = stream_card()
        progress = StreamingReply('card-c', 'm', summary='T1 在做 · 改代码')
        progress.disabled = progress.failed_off = True  # Three failed writes.
        with FakeCardKit() as lark:
            self.assertTrue(stream.close(None, progress))
            self.assertTrue(stream.close(None, progress))  # The card shows it: nothing sent.
            progress.summary = 'T1 有结果 · 用时 3 分'
            self.assertTrue(stream.close(None, progress))
        self.assertEqual([json.loads(call.data['settings'])['config'] for call in lark.calls],
                         [{'streaming_mode': False, 'summary': {'content': 'T1 在做 · 改代码'}},  # A card sent before B8.
                          {'summary': {'content': 'T1 有结果 · 用时 3 分'}}])
        progress.failed_off = False  # Closed for good (app/turns/turn_delivery.py close_streaming_reply_async).
        progress.summary = 'T1 已停止'
        with FakeCardKit() as lark:
            self.assertFalse(stream.close(None, progress))
        self.assertEqual(lark.calls, [])

    def test_a_failed_close_is_sent_again_by_the_next(self):
        stream = stream_card()
        progress = StreamingReply('card-c', 'm', summary='T1 有结果')
        with FakeCardKit(side_effect=[None, {'code': 0}]) as lark:
            self.assertFalse(stream.close(None, progress))
            self.assertIsNone(progress.closed_summary)
            self.assertTrue(stream.close(None, progress))
        self.assertEqual(len(lark.calls), 2)
        self.assertEqual(progress.closed_summary, 'T1 有结果')

    def test_the_card_a_replacement_took_over_from_is_closed_once_with_the_run_s_preview(self):
        stream = stream_card()
        job = BridgeReplyJob(job_id=1, user_text='x', chat_id='c', message_id='m', timeout=0,
                             progress=StreamingReply('card-old', 'm', summary='T1 在做 · x'))
        old = job.progress
        with mock.patch.object(StreamingCard, 'create',
                               side_effect=lambda profile, copy, content: StreamingReply('card-new', 'm2')):
            self.assertTrue(stream.replace_card(None, job, 'D', 'failed', 'test'))
        self.assertEqual(job.progress.replaced, [old])
        self.assertTrue(old.disabled)
        job.progress.summary = 'T1 有结果 · 用时 1 分'
        with FakeCardKit() as lark:
            self.assertTrue(stream.close(None, job.progress))
            stream.close_replaced(None, job.progress)
            stream.close_replaced(None, job.progress)  # Once.
        closed = {'streaming_mode': False, 'summary': {'content': 'T1 有结果 · 用时 1 分'}}
        self.assertEqual([(call.path.split('/')[-2], json.loads(call.data['settings'])['config']) for call in lark.calls],
                         [('card-new', closed), ('card-old', closed)])

    def test_a_card_sent_out_of_streaming_mode_closes_with_its_preview_alone(self):
        # B8: a new card is born with ``closed_summary`` (its sent preview): a close writes only a preview that changed,
        # and never turns streaming off; a replaced card gets the run's preview the same way.
        stream = stream_card()
        born = StreamingReply('card-n', 'm', summary='T1 在做 · x', closed_summary='T1 在做 · x')
        old = StreamingReply('card-o', 'm', summary='T1 在做 · x', closed_summary='T1 在做 · x')
        born.replaced = [old]
        with FakeCardKit() as lark:
            self.assertTrue(stream.close(None, born))  # Same preview as sent: nothing to write.
            stream.close_replaced(None, born)
        self.assertEqual(lark.calls, [])
        born.summary = old.summary = 'T1 有结果 · 用时 1 分'
        born.replaced = [old]
        with FakeCardKit() as lark:
            self.assertTrue(stream.close(None, born))
            stream.close_replaced(None, born)
        self.assertEqual([json.loads(call.data['settings'])['config'] for call in lark.calls],
                         [{'summary': {'content': 'T1 有结果 · 用时 1 分'}}] * 2)
        with FakeCardKit() as lark:  # No preview at all and nothing to turn off: no empty write.
            self.assertTrue(stream.close(None, StreamingReply('card-e', 'm', closed_summary='x')))
        self.assertEqual(lark.calls, [])

    def test_a_created_card_is_recorded_as_out_of_streaming_mode(self):
        messenger = mock.Mock(create_card=mock.Mock(return_value={'data': {'card_id': 'card-n'}}))
        stream = StreamingCard('test', 'test', 'answer', StreamingReply, lambda *a: None, lambda x: x,
                               mock.Mock(return_value=True), lambda s, n: s, messenger,
                               lambda *a, **k: ('om_n', False), card_limit=10000, update_interval=0)
        job = BridgeReplyJob(job_id=1, user_text='x', chat_id='c', message_id='m', timeout=0)
        progress = stream.create(None, job, '正文')
        self.assertEqual(progress.closed_summary, progress.summary)
        self.assertTrue(progress.summary)
        self.assertIs(messenger.create_card.call_args.args[1]['config']['streaming_mode'], False)
