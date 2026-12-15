"""The indexed record store (core/store.py directory_store, one_scan, invalidate_directory) under concurrent
writers, and state recovered from what is on disk."""
from __future__ import annotations

import copy
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from covey.app import outbox
from covey.app.runtime import JobRegistry
from covey.core.jobs import job_file, upsert_job_record
from covey.core.state import write_private_text
from covey.core.history_storage import recent_history
from covey.core import store as store_module
from covey.core.store import directory_store, invalidate_directory, one_scan
from covey.core.topics import workspace_locked


class IndexedStorageTest(unittest.TestCase):
    def test_bad_record_isolated_and_repeat_query_avoids_parsing(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            write_private_text(path/'a.json', json.dumps({'topic_id':'a','job_id':1}))
            write_private_text(path/'b.json', '{broken')
            store = directory_store(path)
            self.assertEqual(len(store.query(topic_id='a')), 1)
            self.assertIn('b.json', store.invalid)
            with mock.patch('covey.core.store.json.loads', side_effect=AssertionError('unnecessary read')):
                self.assertEqual(len(store.query(topic_id='a')), 1)
            write_private_text(path/'a.json', json.dumps({'topic_id':'b','job_id':1}))
            self.assertEqual(store.query(topic_id='a'), [])
            self.assertEqual(len(store.query(topic_id='b')), 1)

    def copies(self):
        """The store's deepcopy, recording the key (or job_id) of each record it copies."""
        copied, real = [], copy.deepcopy
        fake = SimpleNamespace(deepcopy=lambda value: copied.append(value.get('key', value.get('job_id'))) or real(value))
        return copied, mock.patch('covey.core.store.copy', fake)

    def test_a_where_filter_copies_only_the_records_it_accepts(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            for number in (1, 2, 3):
                write_private_text(path / f'{number}.json', json.dumps({'topic_id': 't', 'job_id': number, 'tags': []}))
            store = directory_store(path)
            copied, patched = self.copies()
            with patched:
                found = store.query(lambda record: record['job_id'] != 2, topic_id='t')
            self.assertEqual(([record['job_id'] for _, record in found], copied), ([1, 3], [1, 3]))
            found[0][1]['tags'].append('changed')  # A copy: the cached record stays as it was.
            self.assertEqual(store.query(topic_id='t')[0][1]['tags'], [])

    def test_one_message_scans_a_directory_once_and_sees_this_process_writes(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            write_private_text(path / 'a.json', json.dumps({'topic_id': 't'}))
            store, clock, scans = directory_store(path), [100.0], []
            real_list = type(store)._list

            def listing(self):
                scans.append(self.directory)
                return real_list(self)

            def names():
                return [p.name for p, _ in store.query(topic_id='t')]
            with mock.patch('covey.core.store.time.monotonic', lambda: clock[0]), \
                    mock.patch.object(type(store), '_list', listing):
                with one_scan():
                    self.assertEqual(names(), ['a.json'])
                    (path / 'b.json').write_text(json.dumps({'topic_id': 't'}))  # Another process's write.
                    write_private_text(path / 'c.json', json.dumps({'topic_id': 't'}))  # This process's.
                    clock[0] += 0.5
                    self.assertEqual(names(), ['a.json', 'c.json'])
                    self.assertEqual(len(scans), 1)  # c.json was read by name.
                    clock[0] += 0.6  # The scan is over a second old: redone, as without the block.
                    self.assertEqual(names(), ['a.json', 'b.json', 'c.json'])
                    self.assertEqual(len(scans), 2)
                    invalidate_directory(path)  # A write it cannot name: rescanned at once.
                    self.assertEqual(names(), ['a.json', 'b.json', 'c.json'])
                    self.assertEqual(len(scans), 3)
                write_private_text(path / 'd.json', json.dumps({'topic_id': 't'}))
                self.assertEqual(names(), ['a.json', 'b.json', 'c.json', 'd.json'])
                self.assertEqual(len(scans), 4)  # Outside the block every write still means a rescan.

    def test_a_scan_of_many_files_reads_them_in_parallel_with_the_same_result(self):
        # S35: a task runner's first query read 927 job records one by one from NAS, 2.3 s.
        from covey.core import store as store_module
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            for number in range(3 * store_module.SCAN_THREADS):
                write_private_text(path / f'{number}.json', json.dumps({'topic_id': 't', 'job_id': number}))
            write_private_text(path / 'broken.json', '{broken')
            write_private_text(path / 'list.json', '[]')
            store, threads, real = directory_store(path), set(), store_module.JsonDirectoryStore._read

            def read(self, file):
                threads.add(threading.current_thread().name)
                return real(self, file)
            with mock.patch.object(store_module.JsonDirectoryStore, '_read', read):
                found = store.query(topic_id='t')
            self.assertEqual(sorted(r['job_id'] for _, r in found), list(range(3 * store_module.SCAN_THREADS)))
            self.assertEqual(store.invalid, {'broken.json', 'list.json'})
            self.assertTrue(threads and all(name.startswith('store-scan') for name in threads), threads)
            write_private_text(path / '0.json', json.dumps({'topic_id': 'u', 'job_id': 0}))
            invalidate_directory(path)
            loads, real_loads = [], json.loads
            with mock.patch('covey.core.store.json.loads', lambda text: loads.append(text) or real_loads(text)):
                self.assertEqual([r['job_id'] for _, r in store.query(topic_id='u')], [0])
            self.assertEqual(len(loads), 1)  # Only the changed file: unchanged ones, broken or not, are not read again.

    def test_a_rescan_reads_only_the_files_whose_inode_changed(self):
        # S39: a stat per file cost 0.3-0.9 s for 976 job records on NFS; one listing 1.3 ms.
        from covey.core import store as store_module
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'records'  # Not a JOURNALED name: every look lists it.
            for number in (1, 2, 3):
                write_private_text(path / f'{number}.json', json.dumps({'topic_id': 't', 'job_id': number}))
            store, real = directory_store(path), store_module.JsonDirectoryStore._read
            self.assertEqual(len(store.query(topic_id='t')), 3)
            write_private_text(path / '2.json', json.dumps({'topic_id': 't', 'job_id': 22}))  # A new inode.
            (path / '3.json').unlink()
            write_private_text(path / '4.json', json.dumps({'topic_id': 't', 'job_id': 4}))
            (path / '.5.json.tmp').write_text('{}')  # A writer's temp file: not a record.
            read = []
            with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                                   lambda self, file: read.append(file.name) or real(self, file)):
                self.assertEqual([r['job_id'] for _, r in store.query(topic_id='t')], [1, 22, 4])
            self.assertEqual(sorted(read), ['2.json', '4.json'])
            shutil.rmtree(path)
            invalidate_directory(path)
            self.assertEqual(store.query(), [])

    def test_a_journaled_directory_catches_up_from_its_journal_and_lists_only_when_it_must(self):
        # S45: a changed directory's listing took about 100 ms on NFS with ~1000 job records; the journal 1-3 ms.
        from covey.core import store as store_module
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'jobs'
            write_private_text(path / 'a.json', json.dumps({'topic_id': 't'}))
            write_private_text(Path(root) / 'other' / 'x.json', '{}')
            self.assertTrue(store_module.flush_notes())  # Appended by this process's journal thread.
            self.assertEqual((path / '.journal').read_text(), 'a.json\n')
            self.assertFalse((Path(root) / 'other' / '.journal').exists())  # Only the record directories keep one.
            store, clock, listings = directory_store(path), [100.0], []
            real_list = type(store)._list

            def names():
                clock[0] += 2  # Past FRESH_SECONDS: each query catches up.
                return [p.name for p, _ in store.query(topic_id='t')]

            def elsewhere(name, note=True):  # Another process's write_private_text.
                temp = path / f'.{name}.tmp'
                temp.write_text(json.dumps({'topic_id': 't'}))
                temp.replace(path / name)
                if note:
                    store_module.note_change(path, name)
                    self.assertTrue(store_module.flush_notes())
            with mock.patch('covey.core.store.time.monotonic', lambda: clock[0]), \
                    mock.patch.object(type(store), '_list', lambda self: listings.append(1) or real_list(self)):
                self.assertEqual((names(), len(listings)), (['a.json'], 1))
                elsewhere('b.json')
                self.assertEqual((names(), len(listings)), (['a.json', 'b.json'], 1))  # From the new line.
                elsewhere('c.json', note=False)
                with (path / '.journal').open('a') as journal:
                    journal.write('c.js')  # A line still being appended: read next time, whole.
                self.assertEqual((names(), len(listings)), (['a.json', 'b.json'], 1))
                with (path / '.journal').open('a') as journal:
                    journal.write('on\n../escape.json\n.c.json.tmp\n')  # Not record names: ignored.
                self.assertEqual((names(), len(listings)), (['a.json', 'b.json', 'c.json'], 1))
                (path / '.journal').unlink()  # Started again (maintenance): listed once, then read anew.
                elsewhere('d.json')
                self.assertEqual((names(), len(listings)), (['a.json', 'b.json', 'c.json', 'd.json'], 2))
                elsewhere('e.json')
                self.assertEqual((names()[-1], len(listings)), ('e.json', 2))
                elsewhere('f.json', note=False)  # A write the journal missed: seen at the next full listing.
                self.assertEqual((names()[-1], len(listings)), ('e.json', 2))
                clock[0] += store_module.LIST_SECONDS
                self.assertEqual((names()[-1], len(listings)), ('f.json', 3))

    def test_a_new_process_starts_from_the_saved_index_and_reads_only_what_it_asks_for(self):
        # S46: a task runner read all ~1000 job records at its start; parsing them slowed it by 0.3-0.8 s.
        from covey.core import store as store_module
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'jobs'
            for number in range(1, 21):
                write_private_text(path / f'{number}.json', json.dumps({'topic_id': f't{number % 4}', 'job_id': number}))
            self.assertTrue(store_module.flush_notes())  # As another process finds them: in the journal.
            bridge = store_module.JsonDirectoryStore(path)  # Not directory_store: each one is another process.
            self.assertEqual(len(bridge.query()), 20)
            self.assertTrue(bridge.save_index(every=0))
            self.assertFalse(bridge.save_index(every=0))  # Nothing changed since.
            write_private_text(path / '21.json', json.dumps({'topic_id': 't1', 'job_id': 21}))  # After .index.
            write_private_text(path / '5.json', json.dumps({'topic_id': 't1', 'job_id': 55}))
            read, real = [], store_module.JsonDirectoryStore._read
            with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                                   lambda self, file: read.append(file.name) or real(self, file)):
                runner = store_module.JsonDirectoryStore(path)
                runner.catch_up()
                self.assertEqual(sorted(read), ['21.json', '5.json'])  # Only what the journal names since .index.
                self.assertEqual(sorted(r['job_id'] for _, r in runner.query(topic_id='t1')), [1, 9, 13, 17, 21, 55])
                self.assertEqual(sorted(read), ['1.json', '13.json', '17.json', '21.json', '5.json', '9.json'])
                self.assertEqual(len(runner.query(topic_id='t2')), 5)
                self.assertEqual(len(read), 11)
                self.assertEqual(len(runner.query()), 21)  # Asking for all reads them all, as before.
            (path / '.index').write_text('{broken')
            fresh = store_module.JsonDirectoryStore(path)
            self.assertEqual(len(fresh.query(topic_id='t3')), 5)  # No usable .index: reads every record.
            self.assertEqual(len(fresh.records), 21)
            bridge.catch_up()  # The Bridge's next look, then its next save.
            self.assertTrue(bridge.save_index(every=0))
            (path / '.journal').unlink()  # Replaced since .index: listed, reading only changed inodes.
            write_private_text(path / '2.json', json.dumps({'topic_id': 't0', 'job_id': 22}))
            read.clear()
            with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                                   lambda self, file: read.append(file.name) or real(self, file)):
                later = store_module.JsonDirectoryStore(path)
                later.catch_up()
            self.assertEqual(read, ['2.json'])
            self.assertEqual(later.fields['2.json']['job_id'], 22)

    def test_a_runner_takes_the_bridges_newer_index_instead_of_listing_the_folder(self):
        # UP-10① (9051e2fe): a task runner listed jobs/ at its first query LIST_SECONDS after the .index it started from;
        # the Bridge lists every LIST_SECONDS and saves .index after: the runner takes that, reading only what changed.
        from covey.core import store as store_module
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'jobs'
            for number in range(1, 6):
                write_private_text(path / f'{number}.json', json.dumps({'topic_id': 't', 'job_id': number}))
            self.assertTrue(store_module.flush_notes())
            clock, wall, listings, read = [1000.0], [1_800_000_000.0], [], []
            real_list, real_read = store_module.JsonDirectoryStore._list, store_module.JsonDirectoryStore._read

            def later():
                clock[0] += store_module.LIST_SECONDS + 1
                wall[0] += store_module.LIST_SECONDS + 1

            with mock.patch('covey.core.store.time.monotonic', lambda: clock[0]), \
                    mock.patch('covey.core.store.time.time', lambda: wall[0]), \
                    mock.patch.object(store_module.JsonDirectoryStore, '_list',
                                      lambda self: listings.append(self) or real_list(self)), \
                    mock.patch.object(store_module.JsonDirectoryStore, '_read',
                                      lambda self, file: read.append((self, file.name)) or real_read(self, file)):
                bridge = store_module.JsonDirectoryStore(path)  # Not directory_store: each one is another process.
                self.assertEqual(len(bridge.query()), 5)
                self.assertTrue(bridge.save_index(every=0))
                runner = store_module.JsonDirectoryStore(path)
                self.assertEqual(len(runner.query(topic_id='t')), 5)
                self.assertEqual(listings, [bridge])  # The runner started from .index.
                # Writes the journal missed (a process killed before its notes): one record made, one gone.
                (path / '6.json').write_text(json.dumps({'topic_id': 't', 'job_id': 6}))
                (path / '2.json').unlink()
                write_private_text(path / '3.json', json.dumps({'topic_id': 't', 'job_id': 33}))  # Noted.
                self.assertTrue(store_module.flush_notes())
                later()
                self.assertEqual(sorted(r['job_id'] for _, r in bridge.query(topic_id='t')), [1, 4, 5, 6, 33])
                self.assertEqual(listings, [bridge, bridge])  # The Bridge lists, as every LIST_SECONDS.
                self.assertTrue(bridge.save_index(every=0))
                read.clear()
                self.assertEqual(sorted(r['job_id'] for _, r in runner.query(topic_id='t')), [1, 4, 5, 6, 33])
                self.assertEqual(listings, [bridge, bridge])  # Not the runner: it took the Bridge's newer .index.
                self.assertEqual(sorted(name for store, name in read if store is runner), ['3.json', '6.json'])
                # A runner started late in the Bridge's round: does not list either, nor re-read unchanged .index.
                step = store_module.LIST_SECONDS + store_module.INDEX_SECONDS / 2
                clock[0] += step
                wall[0] += step
                late, real_index = store_module.JsonDirectoryStore(path), store_module.JsonDirectoryStore._index_file
                indexes = []
                with mock.patch.object(store_module.JsonDirectoryStore, '_index_file',
                                       lambda self: indexes.append(self) or real_index(self)):
                    self.assertEqual(len(late.query(topic_id='t')), 5)
                    self.assertEqual(len(late.query(topic_id='t')), 5)
                self.assertEqual((listings, indexes), ([bridge, bridge], [late]))
                later()  # No newer .index since (no Bridge) for longer than LIST_SECONDS + INDEX_SECONDS: lists.
                self.assertEqual(len(runner.query(topic_id='t')), 5)
                self.assertEqual(listings, [bridge, bridge, runner])
                later()  # The Bridge keeps .index: it lists for itself even with one newer than its own around.
                (path / store_module.INDEX).write_text((path / store_module.INDEX).read_text().replace(
                    '"saved_at":', '"saved_at":9', 1))
                self.assertEqual(len(bridge.query(topic_id='t')), 5)
                self.assertEqual(listings[-1], bridge)

    def test_a_new_process_finds_jobs_by_a_set_of_statuses_and_the_last_job_number_from_the_index(self):
        # Repo review R4: the Bridge's start and a deploy's status read every job record (2.6 s for 1185 on
        # NFS) for the few running ones and the largest job number.
        from covey.app.detached import restart_blockers
        from covey.core import jobs, store as store_module
        from covey.core.statuses import RUNNING
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            statuses = ['done', 'running', 'queued', 'cancel_requested', 'failed', 'waiting_user', 'continued']
            # By hand: each record with its own updated_at, and one malformed (status 7) that no writer makes.
            for number in range(1, 22):
                write_private_text(job_file(state, f'k{number}'), json.dumps({
                    'key': f'k{number}', 'job_id': number, 'status': statuses[number % 7], 'backend': 'codex',
                    'updated_at': f'2026-10-28T10:{number:02}:00'}))
            write_private_text(job_file(state, 'odd'), json.dumps({'key': 'odd', 'job_id': '30', 'status': 7}))
            self.assertTrue(store_module.flush_notes())  # As another process finds them: in the journal.
            bridge = store_module.JsonDirectoryStore(state / 'jobs')
            self.assertEqual(len(bridge.query()), 22)
            self.assertTrue(bridge.save_index(every=0))
            read, real = [], store_module.JsonDirectoryStore._read
            with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                                   lambda self, file: read.append(file.name) or real(self, file)), \
                    mock.patch.dict(store_module._stores, clear=True):
                self.assertEqual(jobs.max_job_id(state), 30)  # The digits of a string job_id count too.
                self.assertEqual(read, [])
                running = jobs.running_job_records(state)
                self.assertEqual([r['job_id'] for r in running], [17, 16, 15, 10, 9, 8, 3, 2, 1])  # Newest first.
                self.assertEqual(sorted(read), sorted(f'k{r["job_id"]}.json' for r in running))
                self.assertEqual(running, [r for r in jobs.list_job_records(state, limit=0)
                                           if r.get('status') in RUNNING])
            read.clear()
            with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                                   lambda self, file: read.append(file.name) or real(self, file)), \
                    mock.patch.dict(store_module._stores, clear=True), \
                    mock.patch('covey.app.detached.live_keys', return_value={'k2'}):
                blockers = restart_blockers(state)  # A deploy's status: another process.
            self.assertEqual([b['job_id'] for b in blockers], [16, 15, 9, 8, 1])  # Not k2's: its runner lives.
            self.assertEqual(len(read), 9)
            self.assertEqual(sorted(bridge.query(status={'failed', 'continued'})),
                             sorted(bridge.query(status='failed') + bridge.query(status='continued')))
            self.assertEqual(bridge.query(status=set()), [])

    def test_count_reads_no_record_and_warm_reads_each_once_for_the_queries_after_it(self):
        # The Bridge's start: how many answered questions there are (a count) without copying them, and every job record
        # read on a thread while it checks its identity, for the recovery that reads them all.
        from covey.core import store as store_module
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'jobs'
            for number in range(1, 13):
                write_private_text(path / f'{number}.json', json.dumps(
                    {'topic_id': 't', 'job_id': number, 'status': 'failed' if number % 3 == 0 else 'done'}))
            self.assertTrue(store_module.flush_notes())  # As another process finds them: in the journal.
            bridge = store_module.JsonDirectoryStore(path)
            self.assertEqual(len(bridge.query()), 12)
            self.assertTrue(bridge.save_index(every=0))
            read, real = [], store_module.JsonDirectoryStore._read
            with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                                   lambda self, file: read.append(file.name) or real(self, file)):
                started = store_module.JsonDirectoryStore(path)
                self.assertEqual((started.count(status='failed'), started.count(status={'done', 'failed'}),
                                  started.count(topic_id='t', status='queued')), (4, 12, 0))
                self.assertEqual(read, [])
                started.warm()
                self.assertEqual(read, [])  # Metadata-only warm does not eagerly read full JSON bodies.
                self.assertEqual(len(started.query()), 12)
                self.assertEqual(sorted(read), sorted(f'{n}.json' for n in range(1, 13)))
                self.assertEqual(len(started.query()), 12)
                self.assertEqual(len(read), 12)  # The query after it reads none again.

    def test_read_each_keeps_the_order_and_raises_what_a_read_raises(self):
        from covey.core import state
        with mock.patch.object(state, 'READ_THREADS', 4):
            self.assertEqual(state.read_each(range(40), lambda n: n * n), [n * n for n in range(40)])
            with self.assertRaises(ZeroDivisionError):
                state.read_each([1, 0, 2], lambda n: 1 / n)
        self.assertEqual((state.read_each([], str), state.read_each([7], str)), ([], ['7']))

    def test_the_boards_read_leaves_old_records_unread_and_says_the_same_as_reading_them_all(self):
        # P1: the butler's snapshot read ~3400 job records in a new process for the ~150 written within three
        # days; updated_at rides in .index (store.CARRIED) so board_read.read does not read the rest.
        import datetime
        from covey.core import board_read, store as store_module
        from covey.core.jobs import select_job_records
        from covey.core.butler import butler_topic_id
        now = time.time()

        def stamp(days):
            return datetime.datetime.fromtimestamp(now - days * 86400).isoformat()
        chat = 'chat-1'
        rows = [('old', 'done', 10, 't1'), ('recent', 'done', 1, 't1'), ('running', 'running', 20, 't2'),
                ('old-kept', 'done', 10, 't3'), ('main', 'done', 1, butler_topic_id(chat)), ('other', 'done', 1, 't4'),
                ('no-time', 'done', None, 't5'), ('odd-time', 'done', 7, 't6'), ('queued', 'queued', 2, 't7')]
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            for number, (key, status, days, topic) in enumerate(rows, 1):
                record = {'key': key, 'job_id': number, 'status': status, 'topic_id': topic,
                          'chat_id': 'chat-2' if key == 'other' else chat}
                if days is not None:
                    record['updated_at'] = stamp(days)
                if key == 'odd-time':
                    record['updated_at'] = 12345  # Not an ISO time: ``fresh`` takes it as now.
                write_private_text(job_file(state, key), json.dumps(record))
            self.assertTrue(store_module.flush_notes())  # As another process finds them: in the journal.
            bridge = store_module.JsonDirectoryStore(state / 'jobs')
            self.assertEqual(len(bridge.query()), len(rows))
            self.assertTrue(bridge.save_index(every=0))
            saved = json.loads((state / 'jobs' / '.index').read_text())
            self.assertEqual(saved['entries']['recent.json'][1]['updated_at'], stamp(1))
            self.assertEqual(saved['entries']['odd-time.json'][1]['updated_at'], 12345)
            self.assertNotIn('updated_at', saved['entries']['no-time.json'][1])
            self.assertNotIn(('updated_at', stamp(1)), bridge.index)  # Carried, not indexed.

            def run(keep=frozenset()):
                """(keys read, keys board_read.read returns, the same without ``narrow``), in a new process."""
                read, real = [], store_module.JsonDirectoryStore._read
                with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                                       lambda self, file: read.append(file.name) or real(self, file)), \
                        mock.patch.dict(store_module._stores, clear=True):
                    got = board_read.read(state, chat, now, keep=keep).jobs
                    asked = sorted(read)
                with mock.patch.dict(store_module._stores, clear=True):
                    every = select_job_records(state, lambda r: board_read.listed(r.get('topic_id'), chat) and (
                        board_read.fresh(r, now) or r.get('topic_id') in keep), chat_id=chat)
                self.assertEqual(got, every)
                return asked, [r['key'] for r in got]
            asked, keys = run()
            self.assertEqual(sorted(keys), ['no-time', 'odd-time', 'queued', 'recent', 'running'])
            # Not read: the old one, the one of another chat, the butler's, and the not-kept old one.
            self.assertEqual(asked, ['no-time.json', 'odd-time.json', 'queued.json', 'recent.json', 'running.json'])
            asked, keys = run(keep=frozenset({'t3', 't1'}))
            self.assertEqual(sorted(keys), ['no-time', 'odd-time', 'old', 'old-kept', 'queued', 'recent', 'running'])
            self.assertEqual(len(asked), 7)
            # An .index from before updated_at was carried: the records decide, the answer is the same.
            for _, fields in saved['entries'].values():
                fields.pop('updated_at', None)
            (state / 'jobs' / '.index').write_text(json.dumps(saved))
            asked, keys = run()
            self.assertEqual(sorted(keys), ['no-time', 'odd-time', 'queued', 'recent', 'running'])
            self.assertEqual(len(asked), len(rows) - 2)  # All but the other chat's (indexed) and the butler's.
            # A ``narrow`` that cannot tell leaves the record to ``where``.
            def broken(fields):
                raise TypeError('cannot tell')
            with mock.patch.dict(store_module._stores, clear=True):
                self.assertEqual(len(select_job_records(state, None, narrow=broken)), len(rows))

    def test_a_private_write_skips_repeated_steps_but_remakes_a_removed_directory(self):
        # S39: each step of a write is a NAS round trip; about 20 ms a write.
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'acks'
            write_private_text(folder / 'a.json', '{}')
            shutil.rmtree(folder)
            with mock.patch.object(Path, 'unlink', autospec=True) as unlink:
                write_private_text(folder / 'b.json', '{"ok": true}')
            unlink.assert_not_called()  # The temp file became b.json: nothing to remove.
            self.assertEqual(stat.S_IMODE((folder / 'b.json').stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
            with mock.patch.object(Path, 'replace', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    write_private_text(folder / 'c.json', '{}')
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ['b.json'])

    def test_a_workspace_check_copies_only_its_topics_records(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            upsert_job_record(state, 'mine', job_id=1, topic_id='t', status='waiting_workspace')
            for number in range(2, 12):
                upsert_job_record(state, f'other-{number}', job_id=number, topic_id='u', status='running')
            topic = write_topic(state, topic_id='t').parent
            ctx = SimpleNamespace(state_dir=state, topic_id='t', history_path=topic / 'history.jsonl',
                                  session_path=topic / 'codex_session_id')
            copied, patched = self.copies()
            with patched:
                self.assertFalse(workspace_locked(ctx))  # Another topic's running jobs do not settle this one.
                upsert_job_record(state, 'ran', job_id=12, topic_id='t', status='done')
                self.assertTrue(workspace_locked(ctx))
            self.assertEqual(copied, ['mine', 'mine', 'ran'])

    def test_the_outbox_tick_copies_only_the_results_it_sends_now(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            due = dict(outbox_version=1, delivery_ok=False, outbox_state='pending', outbox_next_at=0, backend='gone',
                       verified_reply_authorized=True, verified_reply_state='authorized')
            upsert_job_record(state, 'due', job_id=1, **due)
            upsert_job_record(state, 'later', job_id=2, **dict(due, outbox_next_at=time.time() + 60))
            upsert_job_record(state, 'paused', job_id=3, **dict(due, outbox_state='paused'))
            for number in range(4, 24):
                upsert_job_record(state, f'sent-{number}', job_id=number, outbox_version=1, delivery_ok=True)
            jobs = JobRegistry()
            copied, patched = self.copies()
            with patched:  # No Harness owns 'gone': the due result is read and left as it is.
                outbox.tick(SimpleNamespace(runtime=SimpleNamespace(jobs=jobs, log=print), apps={}),
                            SimpleNamespace(state_dir=state))
            self.assertEqual(copied, ['due'])

    def test_a_malformed_record_is_skipped_once_logged_and_the_tick_goes_on(self):
        # A field of the wrong type made due() raise: the tick stopped before any record (S21 review).
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            due = dict(outbox_version=1, delivery_ok=False, outbox_state='pending', outbox_next_at=0, backend='gone',
                       verified_reply_authorized=True, verified_reply_state='authorized')
            upsert_job_record(state, 'bad', job_id=1, **dict(due, outbox_next_at='soon'))
            upsert_job_record(state, 'due', job_id=2, **due)
            logs = []
            gateway = SimpleNamespace(runtime=SimpleNamespace(jobs=JobRegistry(),
                                                              log=logs.append), apps={})
            copied, patched = self.copies()
            with patched:
                for _ in range(2):
                    outbox.tick(gateway, SimpleNamespace(state_dir=state))
                self.assertEqual(copied, ['due', 'due'])
                self.assertEqual(logs, ['record jobs/bad.json skipped: TypeError'])  # Once, not every 5 s.
                upsert_job_record(state, 'bad', outbox_next_at='later')
                outbox.tick(gateway, SimpleNamespace(state_dir=state))
            self.assertEqual(logs, ['record jobs/bad.json skipped: TypeError'] * 2)  # Changed since: said again.

    def test_terminal_job_cannot_be_reopened_by_heartbeat(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            upsert_job_record(state, 'job', status='done', status_message='finished')
            record = upsert_job_record(state, 'job', status='running', status_message='heartbeat')
            self.assertEqual(record['status'], 'done')
            self.assertEqual(record['status_message'], 'finished')
            self.assertEqual(record['schema_version'], 1)

    def test_recent_history_does_not_open_old_archive(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'history.jsonl'
            archive = Path(str(path)+'.archive'); archive.mkdir()
            (archive/'old.jsonl.gz').write_bytes(b'not needed')
            path.write_text('\n'.join(json.dumps({'role':'user','content':str(i)}) for i in range(10000)))
            with mock.patch('covey.core.history_storage.gzip.open', side_effect=AssertionError('old archive read')):
                self.assertEqual([r['content'] for r in recent_history(path, 2)], ['9998','9999'])

    def test_reverse_history_preserves_unicode_and_reset(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'history.jsonl'
            values=[{'role':'user','content':'旧'}, {'type':'session_reset'}, {'role':'user','content':'长说明\n'+'中文'*6000}]
            path.write_text('\n'.join(json.dumps(r,ensure_ascii=False) for r in values))
            self.assertEqual(recent_history(path), values[-1:])

    def test_history_reader_does_not_hold_other_topic(self):
        from covey.core.history_storage import history_lines
        with tempfile.TemporaryDirectory() as root:
            a, b = Path(root)/'a.jsonl', Path(root)/'b.jsonl'
            a.write_text('{"role":"user","content":"A"}\n')
            b.write_text('{"role":"user","content":"B"}\n')
            reader = history_lines(a)
            next(reader)
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(recent_history, b)
                try:
                    self.assertEqual(future.result(1)[0]['content'], 'B')
                finally:
                    reader.close()


def statuses(rows):
    """{file name: status} of a query's rows."""
    return {path.name: record.get('status') for path, record in rows}


class StuckDiskTest(unittest.TestCase):
    """T677: an NFS open of jobs/.journal hung 1-5 minutes under the store's lock, and every reader and writer of the
    records waited with it (T673: a lead's topic_read 113 s, several web pushes behind it). Now no read of the disk
    holds that lock: one thread catches up, the others answer from its last catch-up and this process's writes,
    a write is never held up, and once the stuck read ends nothing is lost and nothing older comes back."""

    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix='store-stuck-'))
        self.addCleanup(shutil.rmtree, root, True)
        self.root, self.path, self.threads = root, root / 'jobs', []
        self.addCleanup(lambda: [thread.join(10) for thread in self.threads])
        # Each query tries to catch up: a directory's time may not show a write within its tick (tmpfs, NFS). A catch-up
        # under way is stuck once it is 0.2 s old.
        for name, value in (('FRESH_SECONDS', 0.0), ('PATIENCE', 0.2)):
            patched = mock.patch.object(store_module, name, value, create=True)  # PATIENCE: none before T677.
            patched.start()
            self.addCleanup(patched.stop)

    def write(self, name, path=None, **record):
        """This process's write (write_private_text tells the store, invalidate_directory), its note in the journal."""
        write_private_text((path or self.path) / name, json.dumps(record))
        self.assertTrue(store_module.flush_notes())

    def elsewhere(self, name, path=None, **record):
        """Another process's write: noted in the journal of a journaled folder, not told to this process's store."""
        folder = path or self.path
        temp = folder / f'.{name}.tmp'
        temp.write_text(json.dumps(record))
        temp.replace(folder / name)
        store_module.note_change(folder, name)
        self.assertTrue(store_module.flush_notes())  # In the journal, as that process's note would be.

    def background(self, target, into=None):
        """(thread, its result list): ``target`` running on a thread of its own, put in ``into`` before it starts."""
        result = []
        thread = threading.Thread(target=lambda: result.append(target()), daemon=True)
        for each in (self.threads, into if into is not None else []):
            each.append(thread)
        thread.start()
        return thread, result

    def promptly(self, target, seconds=3):
        """``target()``, which must be done within ``seconds``: before T677 it waited for the stuck read."""
        thread, result = self.background(target)
        thread.join(seconds)
        self.assertFalse(thread.is_alive(), 'held up behind a read stuck on the disk')
        return result[0]

    @contextmanager
    def stuck_journal(self):
        """(entered, release): each open of a journal blocks until ``release`` is set, as the live NFS open did."""
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        real = open

        def slow(file, *args, **kwargs):
            if Path(file).name == store_module.JOURNAL:
                entered.set()
                release.wait(20)
            return real(file, *args, **kwargs)
        with mock.patch('covey.core.store.open', slow, create=True):
            yield entered, release
        release.set()

    def held(self, method, threads, name=None, first=False):
        """(held, release, asked, patch): ``method`` (``_read`` or ``_list``) of the stores does its read, then on one of
        ``threads`` (for ``_read``, of file ``name`` only) blocks until ``release``: a read slow to come back (``first``:
        slow to begin). ``asked`` lists the files ``_read`` was asked for."""
        held, release, asked = threading.Event(), threading.Event(), []
        self.addCleanup(release.set)
        real = getattr(store_module.JsonDirectoryStore, method)

        def slow(store, *args):
            asked.extend(each.name for each in args)
            mine = threading.current_thread() in threads and (name is None or args[0].name == name)
            found = None if first else real(store, *args)
            if mine:
                held.set()
                release.wait(20)
            return real(store, *args) if first else found
        return held, release, asked, mock.patch.object(store_module.JsonDirectoryStore, method, slow)

    def test_readers_and_writers_go_on_while_a_catch_up_is_stuck_on_the_journal(self):
        self.write('a.json', topic_id='t', status='running', job_id=1)
        store = directory_store(self.path)
        self.assertEqual(statuses(store.query(topic_id='t')), {'a.json': 'running'})
        self.elsewhere('b.json', topic_id='t', status='queued', job_id=2)  # The next catch-up reads it from the journal.
        with self.stuck_journal() as (entered, release):
            leader, found = self.background(lambda: store.query(topic_id='t'))
            self.assertTrue(entered.wait(5))
            # Others answer from the last catch-up, which b.json is not in yet.
            self.assertEqual(statuses(self.promptly(lambda: store.query(topic_id='t'))), {'a.json': 'running'})
            self.assertEqual(self.promptly(lambda: store.count(topic_id='t')), 1)
            self.assertEqual(self.promptly(lambda: store.max_field('job_id')), 1)
            # This process's writes are not held up, and are read back at once, by name.
            self.promptly(lambda: self.write('a.json', topic_id='t', status='done', job_id=1))
            self.promptly(lambda: self.write('c.json', topic_id='t', status='running', job_id=3))
            self.assertEqual(statuses(self.promptly(lambda: store.query(topic_id='t'))),
                             {'a.json': 'done', 'c.json': 'running'})
            self.assertEqual(self.promptly(lambda: store.max_field('job_id')), 3)
            self.assertEqual([p.name for p, _ in self.promptly(lambda: store.query(status='running'))], ['c.json'])
            with one_scan():
                self.assertEqual(statuses(self.promptly(lambda: store.query(status='done'))), {'a.json': 'done'})
            self.assertTrue(leader.is_alive())
            release.set()
            leader.join(5)
        self.assertFalse(leader.is_alive())
        everything = {'a.json': 'done', 'b.json': 'queued', 'c.json': 'running'}
        self.assertEqual(statuses(found[0]), everything)  # Its catch-up kept what was read while it was stuck.
        self.assertEqual(statuses(store.query(topic_id='t')), everything)
        self.assertEqual([p.name for p, _ in store.query(status='running')], ['c.json'])

    def test_a_reader_waits_for_a_young_catch_up_and_leaves_a_stuck_one_behind(self):
        self.write('a.json', topic_id='t')
        store = directory_store(self.path)
        store.query()
        self.elsewhere('b.json', topic_id='t')
        with mock.patch.object(store_module, 'PATIENCE', 1.0, create=True), self.stuck_journal() as (entered, release):
            leader, _ = self.background(store.query)
            self.assertTrue(entered.wait(5))
            waiting, found = self.background(lambda: store.query(topic_id='t'))
            waiting.join(0.1)
            self.assertTrue(waiting.is_alive())  # A catch-up a moment old: waited for, as before.
            release.set()
            waiting.join(5)
            leader.join(5)
        self.assertEqual([p.name for p, _ in found[0]], ['a.json', 'b.json'])  # What that catch-up found.
        self.elsewhere('c.json', topic_id='t')
        with self.stuck_journal() as (entered, release):
            leader, _ = self.background(store.query)
            self.assertTrue(entered.wait(5))
            time.sleep(0.3)  # Older than PATIENCE: stuck.
            began = time.monotonic()
            self.assertEqual([p.name for p, _ in self.promptly(lambda: store.query(topic_id='t'))], ['a.json', 'b.json'])
            self.assertLess(time.monotonic() - began, 1)
            release.set()
            leader.join(5)
        self.assertEqual([p.name for p, _ in store.query(topic_id='t')], ['a.json', 'b.json', 'c.json'])

    def test_one_thread_reads_the_journal_while_the_others_answer_from_the_last_catch_up(self):
        self.write('a.json', topic_id='t')
        store = directory_store(self.path)
        store.query()
        self.elsewhere('b.json', topic_id='t')
        calls, real = [], store_module.JsonDirectoryStore._from_journal

        def counted(store, *args):
            calls.append(threading.current_thread().name)
            return real(store, *args)
        with mock.patch.object(store_module.JsonDirectoryStore, '_from_journal', counted), \
                self.stuck_journal() as (entered, release):
            leader, _ = self.background(store.query)
            self.assertTrue(entered.wait(5))
            readers = [self.background(lambda: store.query(topic_id='t')) for _ in range(8)]
            for thread, found in readers:
                thread.join(3)
                self.assertFalse(thread.is_alive(), 'held up behind a read stuck on the disk')
                self.assertEqual([p.name for p, _ in found[0]], ['a.json'])
            self.assertEqual(len(calls), 1)  # None of them piled up behind it on the same open.
            release.set()
            leader.join(5)
        self.assertEqual([p.name for p, _ in store.query(topic_id='t')], ['a.json', 'b.json'])

    def test_a_slow_read_of_an_older_version_never_puts_it_back(self):
        self.write('a.json', topic_id='t', status='running', n=1)
        store = directory_store(self.path)
        store.query()
        self.elsewhere('a.json', topic_id='t', status='running', n=2)  # The next catch-up reads it, from the journal.
        leaders = []
        held, release, _, patched = self.held('_read', leaders, 'a.json')
        with patched:
            leader, found = self.background(lambda: store.query(topic_id='t'), leaders)
            self.assertTrue(held.wait(5))  # It has read n=2 and is not back yet.
            self.promptly(lambda: self.write('a.json', topic_id='t', status='done', n=3))
            self.assertEqual([r['n'] for _, r in self.promptly(lambda: store.query(topic_id='t'))], [3])
            release.set()
            leader.join(5)
        self.assertFalse(leader.is_alive())
        self.assertEqual([r['n'] for _, r in found[0]], [3])  # Its own answer, after its catch-up: not n=2 again.
        self.assertEqual([r['n'] for _, r in store.query(topic_id='t')], [3])
        self.assertEqual([p.name for p, _ in store.query(status='done')], ['a.json'])
        self.assertEqual(store.query(status='running'), [])

    def test_two_reads_at_about_the_same_time_that_disagree_are_read_again(self):
        self.write('a.json', topic_id='t', status='running', n=1)
        store = directory_store(self.path)
        store.query()
        self.write('a.json', topic_id='t', status='running', n=2)  # Read back by name, and in the journal.
        leaders = []
        held, release, _, patched = self.held('_read', leaders, 'a.json', first=True)
        with patched:
            leader, found = self.background(lambda: store.query(topic_id='t'), leaders)
            self.assertTrue(held.wait(5))  # Its read of a.json has begun, and has not opened the file yet.
            self.assertEqual([r['n'] for _, r in self.promptly(lambda: store.query(topic_id='t'))], [2])
            self.elsewhere('a.json', topic_id='t', status='done', n=3)  # What the slow read then finds.
            release.set()
            leader.join(5)
        self.assertFalse(leader.is_alive())
        # The slow read began first and saw the newer file: neither read can tell, so the file was read again.
        self.assertEqual([r['n'] for _, r in found[0]], [3])
        self.assertEqual(store.fields['a.json']['status'], 'done')

    def test_a_write_made_while_a_listing_is_under_way_is_not_dropped_by_it(self):
        path = self.root / 'records'  # Not journaled: each catch-up lists it.
        self.write('a.json', path, topic_id='t')
        store = directory_store(path)
        store.query()
        self.elsewhere('b.json', path, topic_id='t')
        leaders = []
        listed, release, _, patched = self.held('_list', leaders)
        with patched:
            leader, found = self.background(lambda: store.query(topic_id='t'), leaders)
            self.assertTrue(listed.wait(5))  # It listed a.json and b.json, and is not back yet.
            self.promptly(lambda: self.write('c.json', path, topic_id='t'))
            self.assertEqual([p.name for p, _ in self.promptly(lambda: store.query(topic_id='t'))], ['a.json', 'c.json'])
            release.set()
            leader.join(5)
        self.assertFalse(leader.is_alive())
        self.assertEqual([p.name for p, _ in found[0]], ['a.json', 'b.json', 'c.json'])  # Its listing missed c.json.
        self.assertIn('c.json', store.fields)

    def test_while_the_start_reads_every_record_a_count_answers_and_a_query_waits_for_the_records(self):
        for number in (1, 2, 3):
            self.write(f'{number}.json', topic_id='t', job_id=number)
        bridge = store_module.JsonDirectoryStore(self.path)  # Not directory_store: each one is another process.
        bridge.query()
        self.assertTrue(bridge.save_index(every=0))
        started, readers = store_module.JsonDirectoryStore(self.path), []
        started.warm()
        # Its fields came from .index without reading bodies: a count needs no record and answers immediately.
        self.assertEqual(self.promptly(lambda: started.count(topic_id='t')), 3)
        self.assertEqual(self.promptly(lambda: started.max_field('job_id')), 3)
        held, release, asked, patched = self.held('_read', readers, '1.json')
        with patched:
            first, found1 = self.background(lambda: started.query(topic_id='t'), readers)
            self.assertTrue(held.wait(5))
            self.assertEqual(self.promptly(lambda: started.count(topic_id='t')), 3)
            waiting, found2 = self.background(lambda: started.query(topic_id='t'))
            waiting.join(0.3)
            self.assertTrue(waiting.is_alive())  # A concurrent query waits for the single reader.
            release.set()
            first.join(5)
            waiting.join(5)
        self.assertEqual(sorted(r['job_id'] for _, r in found1[0]), [1, 2, 3])
        self.assertEqual(sorted(r['job_id'] for _, r in found2[0]), [1, 2, 3])
        self.assertEqual(sorted(asked), ['1.json', '2.json', '3.json'])  # Each read once across both queries.

    def test_a_new_process_waits_for_its_first_catch_up_and_a_bounded_query_gives_up(self):
        for number in (1, 2, 3):
            self.write(f'{number}.json', topic_id='t', job_id=number)
        bridge = store_module.JsonDirectoryStore(self.path)
        bridge.query()
        self.assertTrue(bridge.save_index(every=0))
        self.elsewhere('4.json', topic_id='t', job_id=4)
        runner = store_module.JsonDirectoryStore(self.path)  # Another process: nothing to answer from yet.
        with self.stuck_journal() as (entered, release):
            warm, _ = self.background(runner.catch_up)  # app/runner.py warm_records
            self.assertTrue(entered.wait(5))
            with store_module.bounded(0.2), self.assertRaises(store_module.Busy):
                runner.query(topic_id='t')
            with store_module.bounded(0.2), self.assertRaises(store_module.Busy):
                runner.count(topic_id='t')
            waiting, found = self.background(lambda: runner.query(topic_id='t'))
            waiting.join(0.3)
            self.assertTrue(waiting.is_alive())  # It waits for the first catch-up, as before.
            release.set()
            waiting.join(5)
            warm.join(5)
        self.assertEqual(sorted(r['job_id'] for _, r in found[0]), [1, 2, 3, 4])


class AsyncJournalNotesTest(unittest.TestCase):
    """UP-10① (9051e2fe): writers never block on .journal append; notes coalesce in order, same-process stores see
    unwritten notes, overflow/failure emits RELIST, and shutdown falls back to inline append."""

    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix='store-notes-'))
        self.addCleanup(shutil.rmtree, root, True)
        self.path = root / 'jobs'
        self.clock = [1000.0]
        patched = mock.patch('covey.core.store.time.monotonic', lambda: self.clock[0])
        patched.start()
        self.addCleanup(patched.stop)

    def stuck_append(self):
        entered, release, opens, real_open = threading.Event(), threading.Event(), [], os.open
        self.addCleanup(release.set)

        def slow(file, *args, **kwargs):
            if Path(file).name == store_module.JOURNAL:
                opens.append((len(opens), args[0] if args else 0))
                if len(opens) == 1:
                    entered.set()
                    release.wait(10)
            return real_open(file, *args, **kwargs)
        return entered, release, opens, mock.patch('covey.core.store.os.open', side_effect=slow)

    def test_no_writer_waits_for_a_stuck_journal_append_and_the_notes_go_in_one_append_in_order(self):
        self.path.mkdir(parents=True, exist_ok=True)
        entered, release, opens, patch = self.stuck_append()
        returned = []
        with patch:
            store_module.note_change(self.path, 'job-0.json')
            self.assertTrue(entered.wait(5))
            writers = [threading.Thread(target=lambda idx=idx: returned.append(
                store_module.note_change(self.path, f'job-{idx}.json') or idx)) for idx in range(1, 12)]
            for thread in writers:
                thread.start()
            for thread in writers:
                thread.join(2)
            self.assertEqual(sorted(returned), list(range(1, 12)))  # Each returned with the append still stuck.
            self.assertFalse(store_module.flush_notes(0.05))
            release.set()
            self.assertTrue(store_module.flush_notes())
        lines = (self.path / store_module.JOURNAL).read_text().splitlines()
        self.assertEqual(lines[0], 'job-0.json')
        self.assertEqual(sorted(lines), sorted(f'job-{idx}.json' for idx in range(12)))
        self.assertLessEqual(len(opens), 3, f'expected the waiting notes in one append, got {len(opens)}')
        # Once the journal exists, the subsequent append opens it without O_CREAT to avoid directory-lock stalls.
        self.assertEqual(opens[-1][1] & os.O_CREAT, 0)

    def test_a_store_of_this_process_sees_its_notes_the_journal_does_not_have_yet(self):
        write_private_text(self.path / 'a.json', json.dumps({'topic_id': 't', 'job_id': 1}))
        self.assertTrue(store_module.flush_notes())
        fresh = store_module.JsonDirectoryStore(self.path)
        self.assertEqual([p.name for p, _ in fresh.query(topic_id='t')], ['a.json'])
        entered, release, _, patch = self.stuck_append()
        with patch:
            write_private_text(self.path / 'b.json', json.dumps({'topic_id': 't', 'job_id': 2}))
            self.assertTrue(entered.wait(5))
            self.clock[0] += 2
            self.assertEqual([p.name for p, _ in fresh.query(topic_id='t')], ['a.json', 'b.json'])
            release.set()
            self.assertTrue(store_module.flush_notes())
        self.assertEqual((self.path / store_module.JOURNAL).read_text().splitlines()[-1], 'b.json')

    def test_a_backlog_past_pending_max_and_a_failed_append_put_relist_before_the_next_note(self):
        self.path.mkdir(parents=True, exist_ok=True)
        entered, release, _, patch = self.stuck_append()
        with patch, mock.patch.object(store_module, 'PENDING_MAX', 3):
            store_module.note_change(self.path, 'a.json')
            self.assertTrue(entered.wait(5))
            for name in ('b.json', 'c.json', 'd.json', 'e.json'):  # The fourth one waiting drops the three before it.
                store_module.note_change(self.path, name)
            release.set()
            self.assertTrue(store_module.flush_notes())
        self.assertEqual((self.path / store_module.JOURNAL).read_text().splitlines(),
                         ['a.json', store_module.RELIST, 'e.json'])
        real_open = os.open

        def failing(file, *args, **kwargs):
            if Path(file).name == store_module.JOURNAL:
                raise OSError(5, 'Input/output error')
            return real_open(file, *args, **kwargs)
        with mock.patch('covey.core.store.os.open', side_effect=failing):
            store_module.note_change(self.path, 'f.json')
            self.assertTrue(store_module.flush_notes())
        self.assertIn(str(self.path.absolute()), store_module._missed)
        store_module.note_change(self.path, 'g.json')
        self.assertTrue(store_module.flush_notes())
        self.assertEqual((self.path / store_module.JOURNAL).read_text().splitlines()[-2:], [store_module.RELIST, 'g.json'])
        self.assertNotIn(str(self.path.absolute()), store_module._missed)

    def test_a_note_without_a_thread_to_append_it_is_appended_by_its_writer(self):
        # At interpreter shutdown (an exit handler's record write) no thread can be started: the writer appends, as before.
        self.path.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(store_module.threading.Thread, 'start', side_effect=RuntimeError("can't create new thread")):
            store_module.note_change(self.path, 'a.json')
        self.assertEqual((self.path / store_module.JOURNAL).read_text().splitlines(), ['a.json'])
        store_module.note_change(self.path, 'b.json')  # A thread again for the next one.
        self.assertTrue(store_module.flush_notes())
        self.assertEqual((self.path / store_module.JOURNAL).read_text().splitlines(), ['a.json', 'b.json'])


class MemoryBoundsTests(unittest.TestCase):
    def test_store_lru_keeps_memory_bounded_while_query_stays_complete(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            for idx in range(10):
                write_private_text(
                    path / f'r{idx}.json',
                    json.dumps({'chat_id': 'c1', 'topic_id': f't{idx}', 'workspace_name': 'covey', 'job_id': idx}),
                )
            store = directory_store(path)
            store.set_max_records(3)
            store.warm()
            self.assertLessEqual(len(store.records), 3)
            found = store.query(chat_id='c1')
            self.assertEqual(len(found), 10)
            self.assertLessEqual(len(store.records), 3)
            indexed = store.indexed_fields(chat_id='c1')
            self.assertEqual(len(indexed), 10)
            self.assertTrue(all(meta.get('workspace_name') == 'covey' for _, meta in indexed))

    def test_trace_store_written_cache_is_bounded(self):
        from covey.core import trace_store
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            orig_max = trace_store.WRITTEN_CACHE_MAX
            trace_store._written.clear()
            try:
                trace_store.WRITTEN_CACHE_MAX = 3
                for idx in range(6):
                    trace_store.save_trace(state, f'k{idx}', {'turn': idx})
                self.assertLessEqual(len(trace_store._written), 3)
            finally:
                trace_store.WRITTEN_CACHE_MAX = orig_max
                trace_store._written.clear()

    def test_web_room_refreshes_incrementally_by_file_stamp(self):
        from covey.app import web_room
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            opened_dir = state / 'main-thread' / 'opened'
            opened_dir.mkdir(parents=True)
            write_private_text(opened_dir / 'a.json', json.dumps({'job_key': 'j1', 'answer': {'ok': True}, 'topic_id': 't1', 'at': 1.0}))
            room = web_room.Room()
            room.refresh(state)
            self.assertEqual(len(room.opened['j1']), 1)
            write_private_text(opened_dir / 'b.json', json.dumps({'job_key': 'j1', 'answer': {'ok': True}, 'topic_id': 't2', 'at': 2.0}))
            reads = []
            real_read = web_room.read_object
            with mock.patch.object(web_room, 'read_object', side_effect=lambda p: reads.append(p.name) or real_read(p)):
                room.refresh(state)
            self.assertEqual(reads, ['b.json'])
            self.assertEqual(len(room.opened['j1']), 2)

    def test_carried_outbox_fields_avoid_cold_scans_and_upgrade_legacy_index(self):
        from covey.app import auto_retry, limit_notice, outbox, policy_retry
        from covey.core import board_read

        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            jobs_path = state / 'jobs'
            jobs_path.mkdir(parents=True)
            for idx in range(6):
                write_private_text(
                    jobs_path / f'j{idx}.json',
                    json.dumps({
                        'key': f'j{idx}', 'message_id': f'j{idx}', 'chat_id': 'c1', 'topic_id': f't{idx}',
                        'job_id': idx + 1, 'status': 'done', 'updated_at': '2026-12-15T10:00:00+08:00',
                        'outbox_version': 1, 'outbox_state': 'delivered', 'delivery_ok': True,
                    }),
                )
            with mock.patch.dict(store_module._stores, clear=True):
                bridge = directory_store(jobs_path)
                bridge.warm()
                self.assertTrue(bridge.save_index(every=0))
                saved = json.loads((jobs_path / '.index').read_text())
                self.assertIn('auto_retry_state', saved['carried'])

            # Fresh process seeded from upgraded .index: outbox/retry/limit_notice & metadata-only topic_jobs do 0 disk reads.
            with mock.patch.dict(store_module._stores, clear=True):
                fresh = directory_store(jobs_path)
                fresh.set_max_records(2)
                self.assertTrue(fresh.carries('auto_retry_state', 'policy_retry_state', 'outbox_state'))
                with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                                       side_effect=AssertionError('should not read cold jobs')) as _:
                    gw = mock.Mock(runtime=mock.Mock(log=lambda *a: None))
                    ctx = mock.Mock(state_dir=state)
                    outbox.tick(gw, ctx)
                    auto_retry.tick(gw, ctx)
                    policy_retry.tick(gw, ctx)
                    self.assertEqual(limit_notice.stops(state, 'c1'), [])
                    topics_map = board_read.topic_jobs(state, 'c1', columns=('topic_id', 'job_id', 'updated_at'))
                    self.assertEqual(len(topics_map), 6)

            # Legacy .index without "carried": auto-promotes after one full query and persists upgraded carried list.
            saved.pop('carried', None)
            (jobs_path / '.index').write_text(json.dumps(saved))
            with mock.patch.dict(store_module._stores, clear=True):
                legacy = directory_store(jobs_path)
                self.assertFalse(legacy.carries('auto_retry_state'))
                self.assertEqual(len(legacy.query()), 6)
                self.assertTrue(legacy.carries('auto_retry_state', 'outbox_state'))
                self.assertTrue(legacy.save_index(every=0))
                upgraded = json.loads((jobs_path / '.index').read_text())
                self.assertIn('auto_retry_state', upgraded['carried'])

    def test_copy_json_isolates_nested_dicts_and_lists(self):
        original = {'a': 1, 'b': 'x', 'c': [1, {'d': [2, 3]}], 'flag': True, 'none': None}
        cloned = store_module.copy_json(original)
        self.assertEqual(cloned, original)
        cloned['c'][1]['d'].append(99)
        self.assertEqual(original['c'][1]['d'], [2, 3])

    def test_legacy_index_auto_upgrade_recalls_all_positive_outbox_retry_and_limit_samples(self):
        from covey.app import limit_notice, outbox
        from covey.core.jobs import select_job_records

        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            jobs_path = state / 'jobs'
            jobs_path.mkdir(parents=True)
            rows = [
                {'key': 'ok', 'message_id': 'ok', 'chat_id': 'c1', 'topic_id': 't_ok', 'job_id': 1, 'status': 'done',
                 'outbox_version': 1, 'outbox_state': 'delivered', 'delivery_ok': True},
                {'key': 'ob_pend', 'message_id': 'ob_pend', 'chat_id': 'c1', 'topic_id': 't_ob', 'job_id': 2,
                 'status': 'done', 'outbox_version': 1, 'outbox_state': 'pending', 'delivery_ok': False,
                 'verified_reply_authorized': True, 'verified_reply_state': 'authorized', 'outbox_next_at': 0},
                {'key': 'ob_wait', 'message_id': 'ob_wait', 'chat_id': 'c1', 'topic_id': 't_wu', 'job_id': 3,
                 'status': 'waiting_user', 'outbox_version': 1, 'outbox_state': 'pending', 'delivery_ok': True,
                 'execution_status': 'waiting_user', 'question_delivery_ok': False,
                 'verified_reply_authorized': True, 'verified_reply_state': 'authorized', 'outbox_next_at': 0},
                {'key': 'ar_pend', 'message_id': 'ar_pend', 'chat_id': 'c1', 'topic_id': 't_ar', 'job_id': 4,
                 'status': 'failed', 'auto_retry_state': 'pending', 'auto_retry_kind': 'rate_limited',
                 'auto_retry_at': 100.0},
                {'key': 'pr_pend', 'message_id': 'pr_pend', 'chat_id': 'c1', 'topic_id': 't_pr', 'job_id': 5,
                 'status': 'failed', 'policy_retry_state': 'pending'},
            ]
            for row in rows:
                write_private_text(jobs_path / f"{row['key']}.json", json.dumps(row))

            with mock.patch.dict(store_module._stores, clear=True):
                seed = directory_store(jobs_path)
                seed.warm()
                self.assertTrue(seed.save_index(every=0))
            saved = json.loads((jobs_path / '.index').read_text())
            saved.pop('carried', None)
            for _, fields in saved['entries'].values():
                for k in ('outbox_version', 'outbox_state', 'delivery_ok', 'execution_status',
                          'question_delivery_ok', 'auto_retry_state', 'policy_retry_state'):
                    fields.pop(k, None)
            (jobs_path / '.index').write_text(json.dumps(saved))

            # Cold start from legacy .index: auto-promotes on first full scan and persists upgraded carried list.
            with mock.patch.dict(store_module._stores, clear=True):
                upgrading = directory_store(jobs_path)
                upgrading.set_max_records(2)
                self.assertFalse(upgrading.carries('auto_retry_state'))
                self.assertEqual(len(upgrading.query()), len(rows))
                self.assertTrue(upgrading.carries(*outbox._CARRIED_OUTBOX, 'auto_retry_state', 'policy_retry_state'))
                self.assertTrue(upgrading.save_index(every=0))

            # Fresh process seeded from upgraded .index with tiny LRU: narrow recalls 100% of positive samples.
            with mock.patch.dict(store_module._stores, clear=True):
                fresh = directory_store(jobs_path)
                fresh.set_max_records(2)
                self.assertTrue(fresh.carries(*outbox._CARRIED_OUTBOX, 'auto_retry_state', 'policy_retry_state'))
                ob_due = select_job_records(state, lambda r: outbox.due(r, 1000.0), narrow=outbox._may_be_due)
                self.assertEqual(sorted(r['key'] for r in ob_due), ['ob_pend', 'ob_wait'])
                ar_due = select_job_records(
                    state,
                    lambda r: r.get('auto_retry_state') in ('submitting', 'pending'),
                    narrow=lambda f: f.get('auto_retry_state') in ('submitting', 'pending'),
                )
                self.assertEqual([r['key'] for r in ar_due], ['ar_pend'])
                pr_due = select_job_records(
                    state,
                    lambda r: r.get('policy_retry_state') in ('submitting', 'pending'),
                    narrow=lambda f: f.get('policy_retry_state') in ('submitting', 'pending'),
                )
                self.assertEqual([r['key'] for r in pr_due], ['pr_pend'])
                self.assertEqual([r['key'] for r in limit_notice.stops(state, 'c1')], ['ar_pend'])
