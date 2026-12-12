"""The indexed record store (core/store.py directory_store, one_scan, invalidate_directory) under concurrent
writers, and state recovered from what is on disk."""
from __future__ import annotations

import copy
import json
import os
import random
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
from covey.app.turns import outbox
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

    def test_a_lookup_reads_the_records_the_index_names_by_name_and_lists_nothing(self):
        # A4: a click on a task card read its job's record through a query, whose catch-up lists jobs/ once a minute
        # (4-6 s on the network disk, T1130), inside the click.
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'jobs'
            record = {'topic_id': 't', 'chat_id': 'c', 'job_id': 1, 'status': 'running'}
            write_private_text(path / 'a.json', json.dumps(record))
            store, clock, listings = directory_store(path), [100.0], []
            real_list = type(store)._list
            with mock.patch('covey.core.store.time.monotonic', lambda: clock[0]), \
                    mock.patch.object(type(store), '_list', lambda self: listings.append(1) or real_list(self)):
                self.assertEqual([r['status'] for _, r in store.lookup(job_id=1)], ['running'])  # Nothing known yet: a query.
                self.assertEqual(len(listings), 1)
                clock[0] += store_module.LIST_SECONDS + 1  # A query now lists jobs/ again.
                write_private_text(path / 'a.json', json.dumps({**record, 'status': 'done'}))
                self.assertEqual([(p.name, r['status']) for p, r in store.lookup(topic_id='t', chat_id='c', job_id=1)],
                                 [('a.json', 'done')])  # Read again by its name.
                self.assertEqual(len(listings), 1)
                self.assertEqual(store.lookup(topic_id='t', job_id=1, chat_id='other'), [])  # Named by nothing: a query.
                self.assertEqual(len(listings), 2)
                (path / 'a.json').unlink()  # Archived since: gone by its name, and the query that follows says so too.
                clock[0] += store_module.LIST_SECONDS + 1
                self.assertEqual(store.lookup(job_id=1), [])
                self.assertEqual(len(listings), 3)

    def test_a_failed_note_makes_the_next_reader_list_and_the_listing_interval_is_settable(self):
        # T1138: with 9,600 job records a listing of jobs/ took 1-8 s on NFS, its journal 40 ms, and every process
        # listed once a minute. COVEY_LIST_SECONDS lists less often; a writer one of whose notes failed puts RELIST
        # before its next one, so a reader does not wait the whole interval for what the journal missed.
        from covey.core import store as store_module
        self.assertEqual((store_module.LIST_SECONDS, store_module.INDEX_SECONDS, store_module.MARK_MISSES),
                         (600.0, 300.0, True))
        self.assertFalse(store_module._record_name(store_module.RELIST))  # An older release skips the line.
        for marked in (True, False):
            with tempfile.TemporaryDirectory() as root, self.subTest(marked=marked):
                path = Path(root) / 'jobs'
                write_private_text(path / 'a.json', json.dumps({'topic_id': 't'}))
                self.assertTrue(store_module.flush_notes())
                store = store_module.JsonDirectoryStore(path)  # Not directory_store: this process only reads.
                listings, real_list, clock = [], store_module.JsonDirectoryStore._list, [1000.0]
                names = lambda: sorted(p.name for p, _ in store.query())

                def elsewhere(name, fails=False):  # Another process's write and its note.
                    (path / name).write_text(json.dumps({'topic_id': 't'}))
                    real_open = os.open

                    def failing(file, *args, **kwargs):
                        if fails and Path(file).name == store_module.JOURNAL:
                            raise OSError(5, 'Input/output error')
                        return real_open(file, *args, **kwargs)
                    with mock.patch('covey.core.store.os.open', failing):
                        store_module.note_change(path, name)
                        self.assertTrue(store_module.flush_notes())  # Appended, or failed, by the journal thread.
                    clock[0] += 2
                with mock.patch('covey.core.store.time.monotonic', lambda: clock[0]), \
                        mock.patch.object(store_module, 'LIST_SECONDS', 600.0), \
                        mock.patch.object(store_module, 'MARK_MISSES', marked), \
                        mock.patch.object(type(store), '_list', lambda self: listings.append(1) or real_list(self)):
                    self.assertEqual((names(), len(listings)), (['a.json'], 1))
                    elsewhere('b.json', fails=True)
                    self.assertEqual((names(), len(listings)), (['a.json'], 1))  # Missed, and 600 s are far off.
                    elsewhere('c.json')
                    journal = (path / store_module.JOURNAL).read_text().splitlines()
                    self.assertEqual(journal, ['a.json', store_module.RELIST, 'c.json'] if marked else ['a.json', 'c.json'])
                    # Marked: listed at once, b.json with it. Unmarked (COVEY_LIST_SECONDS unset): as before.
                    self.assertEqual((names(), len(listings)),
                                     (['a.json', 'b.json', 'c.json'], 2) if marked else (['a.json', 'c.json'], 1))
                    elsewhere('d.json')
                    self.assertEqual((names()[-1], len(listings)), ('d.json', 2 if marked else 1))  # The journal again.
                    clock[0] += 600
                    self.assertEqual((names()[-2:], len(listings)), (['c.json', 'd.json'], 3 if marked else 2))
                self.assertNotIn(str(path), store_module._missed)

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
        # 2026-12-12: a task runner listed jobs/ at its first query LIST_SECONDS after the .index it started from, 7-28 s
        # for 14,000 records on NFS with the folder's lock held, and a record write behind it waited. The Bridge lists
        # every LIST_SECONDS and saves .index after: the runner takes that, reading again only what it changed.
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
                # A runner started late in the Bridge's round (an idle Bridge saves .index after each listing alone):
                # its first query does not list either, nor read .index again while it is the one it read.
                clock[0] += store_module.LIST_SECONDS + 100
                wall[0] += store_module.LIST_SECONDS + 100
                late, real_index = store_module.JsonDirectoryStore(path), store_module.JsonDirectoryStore._index_file
                indexes = []
                with mock.patch.object(store_module.JsonDirectoryStore, '_index_file',
                                       lambda self: indexes.append(self) or real_index(self)):
                    self.assertEqual(len(late.query(topic_id='t')), 5)
                    self.assertEqual(len(late.query(topic_id='t')), 5)
                self.assertEqual((listings, indexes), ([bridge, bridge], [late]))
                later()  # No newer .index since (no Bridge) for longer than it takes to list and save one: lists.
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
        from covey.app.turns.detached import restart_blockers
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
                    mock.patch('covey.app.turns.detached.live_keys', return_value={'k2'}):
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

    def test_a_task_record_its_runner_moves_on_is_seen_while_a_catch_up_is_stuck(self):
        """T1133: the jobs catch-up stuck for minutes, the Bridge answered from it and its own writes, and a task its runner had
        started stayed queued: the web page put the topic under 排队, out of 在做, while its turn showed the steps. A record
        another process may be writing (not ended) is now read again by name; an ended one, and a new one, wait as before."""
        self.write('a.json', topic_id='t', status='queued', job_id=2)  # The Bridge queued it.
        self.write('b.json', topic_id='t', status='done', job_id=1)
        store = directory_store(self.path)
        self.assertEqual(statuses(store.query(topic_id='t')), {'a.json': 'queued', 'b.json': 'done'})
        store_module.note_change(self.path, 'b.json')  # The next catch-up opens the journal, and hangs there.
        self.assertTrue(store_module.flush_notes())
        with self.stuck_journal() as (entered, release):
            leader, _ = self.background(store.query)
            self.assertTrue(entered.wait(5))
            time.sleep(0.3)  # Older than PATIENCE: stuck.
            self.elsewhere('a.json', topic_id='t', status='running', job_id=2)  # Its runner.
            self.elsewhere('b.json', topic_id='t', status='failed', job_id=1)  # Not done after all: the catch-up's to read.
            self.elsewhere('c.json', topic_id='t', status='queued', job_id=3)  # Made by another process.
            deadline, found = time.monotonic() + 5, {}
            while time.monotonic() < deadline:
                found = statuses(self.promptly(lambda: store.query(topic_id='t')))
                if found.get('a.json') == 'running':
                    break
                time.sleep(0.05)
            self.assertEqual(found, {'a.json': 'running', 'b.json': 'done'})
            self.assertEqual([p.name for p, _ in self.promptly(lambda: store.query(status='running'))], ['a.json'])
            self.assertTrue(leader.is_alive())
            release.set()
            leader.join(5)
        self.assertEqual(statuses(store.query(topic_id='t')), {'a.json': 'running', 'b.json': 'failed', 'c.json': 'queued'})

    def test_one_read_of_the_live_records_at_a_time_and_no_query_waits_for_it(self):
        self.write('a.json', topic_id='t', status='queued', job_id=1)
        store = directory_store(self.path)
        store.query()
        store_module.note_change(self.path, 'a.json')
        self.assertTrue(store_module.flush_notes())
        live = []
        held, release, asked, patched = self.held('_read', live, 'a.json')
        real_thread = threading.Thread

        def kept(*args, **kwargs):  # The live read's thread, so that ``held`` stops it at a.json.
            thread = real_thread(*args, **kwargs)
            if str(kwargs.get('name', '')).startswith('store-live-'):
                live.append(thread)
            return thread
        with self.stuck_journal() as (entered, done), patched, \
                mock.patch.object(store_module, 'LIVE_EVERY', 0.0), mock.patch.object(store_module.threading, 'Thread', kept):
            leader, _ = self.background(store.query)
            self.assertTrue(entered.wait(5))
            time.sleep(0.3)  # Older than PATIENCE: stuck.
            self.elsewhere('a.json', topic_id='t', status='running', job_id=1)
            self.promptly(store.query)
            self.assertTrue(held.wait(5))  # The live read hangs on the disk too.
            for _ in range(5):  # Queries go on, from what they have, and start no other live read meanwhile.
                self.assertEqual(statuses(self.promptly(store.query, 1)), {'a.json': 'queued'})
            self.assertEqual(len(live), 1)
            release.set()
            live[0].join(5)
            self.assertEqual(statuses(self.promptly(store.query)), {'a.json': 'running'})
            done.set()
            leader.join(5)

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
        started, warmers = store_module.JsonDirectoryStore(self.path), []
        held, release, asked, patched = self.held('_read', warmers, '1.json')
        with patched:
            warm, _ = self.background(started.warm, warmers)  # app/unified.py warm_records
            self.assertTrue(held.wait(5))
            # Its fields came from .index: a count needs no record and does not wait.
            self.assertEqual(self.promptly(lambda: started.count(topic_id='t')), 3)
            self.assertEqual(self.promptly(lambda: started.max_field('job_id')), 3)
            waiting, found = self.background(lambda: started.query(topic_id='t'))
            waiting.join(0.3)
            self.assertTrue(waiting.is_alive())  # The records are being read: it waits for them, as before.
            release.set()
            waiting.join(5)
            warm.join(5)
        self.assertEqual(sorted(r['job_id'] for _, r in found[0]), [1, 2, 3])
        self.assertEqual(sorted(asked), ['1.json', '2.json', '3.json'])  # Each read once, by the start alone.

    def test_a_new_process_waits_for_its_first_catch_up_and_a_bounded_query_gives_up(self):
        for number in (1, 2, 3):
            self.write(f'{number}.json', topic_id='t', job_id=number)
        bridge = store_module.JsonDirectoryStore(self.path)
        bridge.query()
        self.assertTrue(bridge.save_index(every=0))
        self.elsewhere('4.json', topic_id='t', job_id=4)
        runner = store_module.JsonDirectoryStore(self.path)  # Another process: nothing to answer from yet.
        with self.stuck_journal() as (entered, release):
            warm, _ = self.background(runner.catch_up)  # app/turns/runner.py warm_records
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


class IndexKeptTest(unittest.TestCase):
    """The index moves with the records that changed (JsonDirectoryStore._reindex) and stays what a rebuild makes; a
    selection starts from the smallest of its sets (_selected); a readonly query copies nothing and hands out records
    no one may change (support/readonly_records.py checks that in every test); a selection's stamp moves with its records."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'jobs'
        self.clock = [100.0]
        self.enterContext(mock.patch('covey.core.store.time.monotonic', lambda: self.clock[0]))
        self.enterContext(mock.patch.dict(store_module._stores, clear=True))

    def write(self, name, record):
        write_private_text(self.path / name, record if isinstance(record, str) else json.dumps(record))
        self.assertTrue(store_module.flush_notes())  # In the journal: the stores here stand for other processes too.

    def later(self):
        self.clock[0] += 2  # Past FRESH_SECONDS: the next query catches up.

    def same_as_rebuilt(self, store):
        with store.lock:
            self.assertEqual(store.index, store_module._built(store.fields))

    def test_a_change_moves_its_record_in_the_index_and_leaves_the_others_entries_as_they_were(self):
        # The whole index was rebuilt on each catch-up that read a record: 20 ms for 12000 job records, under the lock.
        self.write('1.json', {'topic_id': 'a', 'job_id': 1, 'status': 'running'})
        self.write('2.json', {'topic_id': 'b', 'job_id': 2, 'status': 'done'})
        store = directory_store(self.path)
        store.query()
        other = store.index[('topic_id', 'b')]
        self.write('1.json', {'topic_id': 'a', 'job_id': 1, 'status': 'done'})
        self.later()
        self.assertEqual(statuses(store.query(topic_id='a')), {'1.json': 'done'})
        self.assertIs(store.index[('topic_id', 'b')], other)  # Not made again: only 1.json's entries moved.
        self.assertEqual(store.index[('status', 'done')], {'1.json', '2.json'})
        self.assertNotIn(('status', 'running'), store.index)
        self.same_as_rebuilt(store)

    def test_the_index_stays_what_a_rebuild_makes_through_writes_moves_removals_bad_files_and_the_channel(self):
        rng = random.Random(1785)
        store = directory_store(self.path)
        store.query()
        for step in range(240):
            name = f'{rng.randrange(14)}.json'
            draw = rng.random()
            if draw < 0.12:  # Gone: another process removed it.
                (self.path / name).unlink(missing_ok=True)
                store_module.note_change(self.path, name)
            elif draw < 0.2:
                self.write(name, '{broken')
            else:
                record = {key: rng.choice(values) for key, values in (
                    ('topic_id', 'abc'), ('chat_id', ('c1', 'c2')), ('status', ('running', 'done', 'failed', 3)),
                    ('job_id', (1, 2, '3', None)), ('updated_at', ('2026-12-09T10:00:00', '2026-12-09T11:00:00')))
                    if rng.random() < 0.9}
                if draw < 0.35 and store.known:  # By the 本机实时通道: put in before the disk says it.
                    store.apply(name, record, origin='local')
                else:
                    self.write(name, record)
            if rng.random() < 0.6:  # Else several changes pile up for one catch-up.
                self.later()
            if step == 120:  # A new process from the .index the Bridge saves, going on from there.
                store.save_index(every=0)
                store_module._stores.clear()
                store = directory_store(self.path)
            filters = rng.choice(({'topic_id': 'a'}, {'chat_id': 'c1', 'status': frozenset({'done', 3})},
                                  {'topic_id': frozenset('bc'), 'job_id': 1}, {'status': 'running', 'job_id': 'nope'}, {}))
            found = {path.name for path, _ in store.query(**filters)}
            self.same_as_rebuilt(store)
            with store.lock:
                matching = {each for each, fields in store.fields.items() if all(
                    fields.get(key) in (value if isinstance(value, frozenset) else {value}) for key, value in filters.items())}
                self.assertEqual(store._selected(filters), matching)
            self.assertLessEqual(found, matching)  # Those known by their fields alone are read by the query.

    def test_a_selection_starts_from_its_smallest_set_and_copies_no_other_name(self):
        for number in range(42):
            self.write(f'{number}.json', {'topic_id': 'big' if number < 40 else 'small', 'chat_id': 'c', 'job_id': number,
                                          'status': 'done'})
        store = directory_store(self.path)
        store.query()

        class Untouched(dict):
            def __iter__(self):
                raise AssertionError('every name was copied')

        class Large(set):
            def __iter__(self):
                raise AssertionError('a larger set was copied first')
        with store.lock:
            store.fields = Untouched(store.fields)
            for key in (('chat_id', 'c'), ('topic_id', 'big'), ('status', 'done')):
                store.index[key] = Large(store.index[key])
        selected = store._selected({'chat_id': 'c', 'topic_id': 'small', 'status': frozenset({'done', 'failed'})})
        self.assertEqual(selected, {'40.json', '41.json'})
        selected.add('mine.json')  # The caller's own set: the index is not changed by it.
        self.assertEqual(set.__len__(store.index[('topic_id', 'small')]), 2)
        self.assertEqual(store._selected({'topic_id': 'small', 'status': 'running'}), set())  # One empty: none at all.
        self.assertEqual(store._selected({'topic_id': 'gone', 'chat_id': 'c'}), set())

    def copies(self):
        copied, real = [], copy.deepcopy
        fake = SimpleNamespace(deepcopy=lambda value: copied.append(value.get('job_id')) or real(value))
        return copied, mock.patch('covey.core.store.copy', fake)

    def test_a_readonly_query_copies_nothing_and_no_one_may_change_what_it_hands_out(self):
        from support.readonly_records import RecordChanged
        self.write('1.json', {'topic_id': 't', 'job_id': 1, 'steps': [{'n': 1}], 'timings': {'received': 1.0}})
        store = directory_store(self.path)
        copied, patched = self.copies()
        with patched:
            (_, record), = store.query(topic_id='t', readonly=True)
        self.assertEqual(copied, [])
        self.assertEqual(record, {'topic_id': 't', 'job_id': 1, 'steps': [{'n': 1}], 'timings': {'received': 1.0}})
        for change in (lambda: record.update(status='done'), lambda: record['steps'][0].update(n=2),
                       lambda: record['steps'].append({'n': 2}), lambda: record['timings'].setdefault('ended', 2.0)):
            with self.assertRaises(RecordChanged):
                change()
        (_, mine), = store.query(topic_id='t')  # A copy, the caller's own.
        mine['steps'].append({'n': 2})
        mine['timings']['ended'] = 2.0
        self.assertEqual(store.records['1.json'], {'topic_id': 't', 'job_id': 1, 'steps': [{'n': 1}],
                                                   'timings': {'received': 1.0}})

    def test_a_record_handed_out_readonly_stays_as_it_was_read_when_the_disk_or_the_channel_brings_a_new_one(self):
        query = store_module.JsonDirectoryStore.query.unchecked  # The store's own, without the tests' view.
        self.write('1.json', {'topic_id': 't', 'job_id': 1, 'status': 'running', 'steps': [{'n': 1}]})
        store = directory_store(self.path)
        (_, first), = query(store, topic_id='t', readonly=True)
        self.assertIs(first, store.records['1.json'])
        self.write('1.json', {'topic_id': 't', 'job_id': 1, 'status': 'done', 'steps': [{'n': 1}, {'n': 2}]})
        self.later()
        (_, second), = query(store, topic_id='t', readonly=True)
        store.apply('1.json', {'topic_id': 't', 'job_id': 1, 'status': 'failed'}, origin='local')
        (_, third), = query(store, topic_id='t', readonly=True)
        self.assertEqual([first['status'], second['status'], third['status']], ['running', 'done', 'failed'])
        self.assertEqual(first['steps'], [{'n': 1}])  # Replaced whole each time, never changed in place.

    def test_the_stamp_of_a_selection_moves_with_its_own_records_alone(self):
        self.write('1.json', {'topic_id': 'a', 'job_id': 1, 'status': 'running'})
        self.write('2.json', {'topic_id': 'b', 'job_id': 2, 'status': 'running'})
        store = directory_store(self.path)
        both = frozenset('ab')
        stamps = [(store.stamp(topic_id='a'), store.stamp(topic_id=both))]

        def step(change):
            change()
            self.later()
            stamps.append((store.stamp(topic_id='a'), store.stamp(topic_id=both)))
            return stamps[-2], stamps[-1]
        (a0, ab0), (a1, ab1) = step(lambda: None)
        self.assertEqual((a1, ab1), (a0, ab0))  # Nothing changed.
        (a0, ab0), (a1, ab1) = step(lambda: self.write('2.json', {'topic_id': 'b', 'job_id': 2, 'status': 'done'}))
        self.assertEqual(a1, a0)  # Another topic's record.
        self.assertNotEqual(ab1, ab0)
        for change in (lambda: self.write('1.json', {'topic_id': 'a', 'job_id': 1, 'status': 'done'}),
                       lambda: self.write('3.json', {'topic_id': 'a', 'job_id': 3}),
                       lambda: ((self.path / '1.json').unlink(), store_module.note_change(self.path, '1.json')),
                       lambda: store.apply('3.json', {'topic_id': 'a', 'job_id': 3, 'status': 'done'}, origin='local'),
                       lambda: self.write('2.json', {'topic_id': 'a', 'job_id': 2})):  # Moved into the selection.
            (a0, _), (a1, _) = step(change)
            self.assertNotEqual(a1, a0)
        self.assertEqual(store.stamp(topic_id='none'), (0, 0))

    def test_the_boards_read_asks_whether_a_topic_is_listed_once_a_topic_not_twice_a_record(self):
        # Each ``listed`` looks at the topic's topic.json (a stamp under the file cache's lock): three days of a busy chat
        # are 1600 records of 300 topics, asked twice a record by the narrow and the where of each read of the board.
        from covey.core import board_read
        for number in range(12):
            upsert_job_record(self.root, f'k{number}', job_id=number, status='done', topic_id=f't{number % 3}',
                              chat_id='chat-1')
        asked, real = [], board_read.listed
        with mock.patch.object(board_read, 'listed', side_effect=lambda topic, chat: asked.append(topic) or real(topic, chat)):
            found = board_read.read(self.root, 'chat-1', time.time()).jobs
        self.assertEqual(len(found), 12)
        self.assertEqual(sorted(asked), ['t0', 't1', 't2'])

    def test_auto_retry_state_is_indexed_saved_and_compatible_with_legacy_index(self):
        # Fresh cold start (no .index): auto_retry_state is indexed and updates across transitions and live apply.
        for number in range(1, 11):
            rec = {'topic_id': f't{number % 3}', 'chat_id': 'c1', 'job_id': number, 'status': 'done'}
            if number == 3:
                rec.update(status='failed', auto_retry_state='pending')
            elif number == 7:
                rec.update(status='interrupted', auto_retry_state='submitting')
            self.write(f'{number}.json', rec)
        store = directory_store(self.path)
        active = frozenset({'pending', 'submitting'})
        self.assertEqual(sorted(p.name for p, _ in store.query(auto_retry_state=active)), ['3.json', '7.json'])
        self.same_as_rebuilt(store)
        self.assertTrue(store.save_index(every=0))
        saved = json.loads((self.path / store_module.INDEX).read_text())
        self.assertIn('auto_retry_state', saved['indexed'])
        self.assertEqual(saved['entries']['3.json'][1]['auto_retry_state'], 'pending')
        self.assertNotIn('auto_retry_state', saved['entries']['1.json'][1])

        # New process seeding from upgraded .index reads ONLY the matching auto_retry_state records.
        read, real = [], store_module.JsonDirectoryStore._read
        with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                               lambda self, file: read.append(file.name) or real(self, file)):
            fresh = store_module.JsonDirectoryStore(self.path)
            self.assertEqual(fresh.count(auto_retry_state=active), 2)
            self.assertEqual(read, [])
            self.assertEqual(sorted(p.name for p, _ in fresh.query(auto_retry_state=active)), ['3.json', '7.json'])
            self.assertEqual(sorted(read), ['3.json', '7.json'])
        # Transitioning out via write and via live apply removes from index cleanly.
        self.write('3.json', {'topic_id': 't0', 'chat_id': 'c1', 'job_id': 3, 'status': 'failed',
                              'auto_retry_state': 'queued'})
        self.later()
        self.assertEqual([p.name for p, _ in fresh.query(auto_retry_state=active)], ['7.json'])
        fresh.apply('7.json', {'topic_id': 't1', 'chat_id': 'c1', 'job_id': 7, 'status': 'interrupted',
                               'auto_retry_state': 'uncertain'}, origin='local')
        self.assertEqual(fresh.query(auto_retry_state=active), [])
        self.same_as_rebuilt(fresh)

        # Legacy .index (no "indexed" key, no auto_retry_state in entries): legacy-indexed queries read only matching
        # files, while auto_retry_state query / count / field_values hydrate without missing records and upgrade .index.
        self.write('3.json', {'topic_id': 't0', 'chat_id': 'c1', 'job_id': 3, 'status': 'failed',
                              'auto_retry_state': 'pending'})
        self.write('7.json', {'topic_id': 't1', 'chat_id': 'c1', 'job_id': 7, 'status': 'interrupted',
                              'auto_retry_state': 'uncertain'})
        self.later()
        fresh.query()
        self.assertTrue(fresh.save_index(every=0))
        legacy = json.loads((self.path / store_module.INDEX).read_text())
        legacy.pop('indexed', None)
        for _, fields in legacy['entries'].values():
            fields.pop('auto_retry_state', None)
        (self.path / store_module.INDEX).write_text(json.dumps(legacy))

        read.clear()
        with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                               lambda self, file: read.append(file.name) or real(self, file)):
            upgraded = store_module.JsonDirectoryStore(self.path)
            # Legacy-indexed field query stays selective without reading unrelated records.
            self.assertEqual(upgraded.count(topic_id='t2'), 3)
            self.assertEqual(read, [])
            self.assertEqual(upgraded.query(auto_retry_state=set()), [])
            self.assertEqual(read, [])
            # Querying the new field hydrates seeded entries and finds 3.json without losing it.
            self.assertEqual([p.name for p, _ in upgraded.query(auto_retry_state=active)], ['3.json'])
            self.assertEqual(len(read), 10)
            self.assertEqual(upgraded.indexed_fields, frozenset(store_module.INDEXED))
            self.assertTrue(upgraded.save_index(every=0))
        rewritten = json.loads((self.path / store_module.INDEX).read_text())
        self.assertIn('auto_retry_state', rewritten['indexed'])
        self.assertEqual(rewritten['entries']['3.json'][1]['auto_retry_state'], 'pending')

        # Legacy .index count/stamp/field_values on auto_retry_state also hydrate accurately.
        (self.path / store_module.INDEX).write_text(json.dumps(legacy))
        counted = store_module.JsonDirectoryStore(self.path)
        self.assertEqual(counted.count(auto_retry_state='pending'), 1)
        self.assertEqual(counted.field_values('auto_retry_state', topic_id='t0'), {'pending'})
        self.assertEqual(counted.stamp(auto_retry_state='pending')[0], 1)

    def test_active_subsets_avoid_full_scan_and_preserve_index_format(self):
        due = dict(outbox_version=1, delivery_ok=False, outbox_state='pending', outbox_next_at=0, backend='gone',
                   verified_reply_authorized=True, verified_reply_state='authorized')
        self.write('outbox-due.json', {'topic_id': 't1', 'chat_id': 'c1', 'job_id': 1, 'status': 'done', **due})
        self.write('outbox-later.json', {'topic_id': 't1', 'chat_id': 'c1', 'job_id': 2, 'status': 'done',
                                         **{**due, 'outbox_next_at': time.time() + 120}})
        self.write('policy-p.json', {'topic_id': 't2', 'chat_id': 'c1', 'job_id': 3, 'status': 'cancelled',
                                     'policy_retry_state': 'pending'})
        self.write('policy-s.json', {'topic_id': 't2', 'chat_id': 'c1', 'job_id': 4, 'status': 'cancelled',
                                     'policy_retry_state': 'submitting'})
        for number in range(5, 26):
            self.write(f'done-{number}.json', {'topic_id': f't{number % 4}', 'chat_id': 'c1', 'job_id': number,
                                               'status': 'done', 'outbox_version': 1, 'delivery_ok': True})
        store = directory_store(self.path)
        store.query()

        visited_outbox = []
        found_outbox = store.query(lambda r: visited_outbox.append(r['job_id']) or True,
                                   active='outbox_pending', readonly=True)
        self.assertEqual(sorted(p.name for p, _ in found_outbox), ['outbox-due.json', 'outbox-later.json'])
        self.assertEqual(sorted(visited_outbox), [1, 2])

        visited_policy = []
        found_policy = store.query(lambda r: visited_policy.append(r['job_id']) or True,
                                   active='policy_retry_active', readonly=True)
        self.assertEqual(sorted(p.name for p, _ in found_policy), ['policy-p.json', 'policy-s.json'])
        self.assertEqual(sorted(visited_policy), [3, 4])

        with self.assertRaises(ValueError):
            store.query(active='unknown_subset')

        # Saved .index keeps the existing format (no active subset keys persisted, auto_retry_state intact).
        self.assertTrue(store.save_index(every=0))
        saved = json.loads((self.path / store_module.INDEX).read_text())
        self.assertEqual(set(saved['indexed']), set(store_module.INDEXED))
        self.assertNotIn('outbox_pending', saved['indexed'])
        self.assertNotIn('policy_retry_active', saved['indexed'])
        self.assertNotIn('outbox_pending', saved['entries']['outbox-due.json'][1])

        # Cold process seeded from .index hydrates unknown entries on first active query, then stays selective.
        fresh = store_module.JsonDirectoryStore(self.path)
        self.assertEqual(sorted(p.name for p, _ in fresh.query(active='outbox_pending', readonly=True)),
                         ['outbox-due.json', 'outbox-later.json'])
        read, real_read = [], store_module.JsonDirectoryStore._read
        with mock.patch.object(store_module.JsonDirectoryStore, '_read',
                               lambda s, f: read.append(f.name) or real_read(s, f)):
            again = []
            self.assertEqual(len(fresh.query(lambda r: again.append(r['job_id']) or True,
                                             active='outbox_pending', readonly=True)), 2)
        self.assertEqual(read, [])
        self.assertEqual(sorted(again), [1, 2])

        # Transitions via disk write, local apply, and deletion remove entries from active subsets.
        self.write('outbox-due.json', {'topic_id': 't1', 'chat_id': 'c1', 'job_id': 1, 'status': 'done',
                                       'outbox_version': 1, 'delivery_ok': True})
        self.later()
        self.assertEqual([p.name for p, _ in fresh.query(active='outbox_pending', readonly=True)], ['outbox-later.json'])
        fresh.apply('outbox-later.json', {'topic_id': 't1', 'chat_id': 'c1', 'job_id': 2, 'status': 'done',
                                          'outbox_version': 1, 'outbox_state': 'delivered'}, origin='local')
        self.assertEqual(fresh.query(active='outbox_pending', readonly=True), [])
        (self.path / 'policy-p.json').unlink()
        store_module.note_change(self.path, 'policy-p.json')
        self.later()
        self.assertEqual([p.name for p, _ in fresh.query(active='policy_retry_active', readonly=True)], ['policy-s.json'])

    def test_outbox_tick_skips_due_check_when_no_jobs_are_pending(self):
        for number in range(1, 21):
            upsert_job_record(self.root, f'done-{number}', job_id=number, topic_id='t1', chat_id='c1',
                              status='done', outbox_version=1, delivery_ok=True)
        gateway = SimpleNamespace(runtime=SimpleNamespace(jobs=JobRegistry(), log=lambda *a: None), apps={})
        real_due = outbox.due
        checked = []
        with mock.patch.object(outbox, 'due', side_effect=lambda rec, now: checked.append(rec['job_id']) or real_due(rec, now)):
            outbox.tick(gateway, SimpleNamespace(state_dir=self.root))
        self.assertEqual(checked, [])

    def test_merge_and_put_update_records_in_place_without_copying_entire_dict(self):
        query = store_module.JsonDirectoryStore.query.unchecked
        for number in range(1, 25):
            self.write(f'{number}.json', {'topic_id': 't', 'job_id': number, 'status': 'done'})
        store = directory_store(self.path)
        (_, first), = query(store, job_id=1, readonly=True)
        before_records = store.records
        self.write('1.json', {'topic_id': 't', 'job_id': 1, 'status': 'failed'})
        self.later()
        (_, second), = query(store, job_id=1, readonly=True)
        self.assertIs(store.records, before_records)
        store.apply('1.json', {'topic_id': 't', 'job_id': 1, 'status': 'cancelled'}, origin='local')
        (_, third), = query(store, job_id=1, readonly=True)
        self.assertIs(store.records, before_records)
        self.assertEqual([first['status'], second['status'], third['status']], ['done', 'failed', 'cancelled'])

    def stuck_append(self):
        """(entered, release, opens, patch): the first open of a journal blocks until ``release``, as an O_CREAT open
        did on NFS while another process listed the folder; ``opens`` counts the journal's opens."""
        entered, release, opens, real_open = threading.Event(), threading.Event(), [], os.open
        self.addCleanup(release.set)

        def slow(file, *args, **kwargs):
            if Path(file).name == store_module.JOURNAL:
                opens.append(1)
                if len(opens) == 1:
                    entered.set()
                    release.wait(10)
            return real_open(file, *args, **kwargs)
        return entered, release, opens, mock.patch('covey.core.store.os.open', side_effect=slow)

    def test_no_writer_waits_for_a_stuck_journal_append_and_the_notes_go_in_one_append_in_order(self):
        # 2026-12-12: an answer's follow-up waited 33 s behind the note of the record write before it; 76 s on 12-11.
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

    def test_a_store_of_this_process_sees_its_notes_the_journal_does_not_have_yet(self):
        self.write('a.json', {'topic_id': 't', 'job_id': 1})
        fresh = store_module.JsonDirectoryStore(self.path)  # Another store of this process (core/device_access.py).
        self.assertEqual([p.name for p, _ in fresh.query(topic_id='t')], ['a.json'])
        entered, release, _, patch = self.stuck_append()
        with patch:
            write_private_text(self.path / 'b.json', json.dumps({'topic_id': 't', 'job_id': 2}))
            self.assertTrue(entered.wait(5))
            self.later()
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

    def test_history_lines_releases_locks_before_yielding(self):
        from covey.core import history_storage

        hist = self.path / 'history.jsonl'
        hist.parent.mkdir(parents=True, exist_ok=True)
        hist.write_text('{"role":"user","content":"one"}\n{"role":"assistant","content":"two"}\n', encoding='utf-8')
        gen = history_storage.history_lines(hist, newest_first=False)
        first = next(gen)
        self.assertIn('one', first)
        # Shared history lock must be released before yielding so writers are never blocked mid-iteration.
        self.assertEqual(history_storage.HISTORY_LOCK.readers, 0)
        gen.close()
