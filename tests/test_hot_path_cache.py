"""Tests for mounted-disk hot-path caches, ByteFuse transient read retries,
corrupt checkpoint skip-caching, and web settings log-noise reduction."""
from __future__ import annotations

import copy
import errno
import gzip
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.panels import schedules as schedule_panel
from covey.app.project import project_lead
from covey.app.web import web_settings, web_sync as app_web
from covey.core import (
    board_read,
    butler_opened,
    checkpoint as cp_mod,
    file_cache,
    job_archive,
    jobs,
    projects,
    schedules as schedule_records,
    state as cstate,
    store as store_module,
)


def _age_path(path: Path, seconds: float = 10.0) -> None:
    past = time.time() - seconds
    os.utime(path, (past, past))


class HotDirAndJsonCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(file_cache.reset)
        env_patch = mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_SCHEDULES": "1"})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.state = Path(self.tmp.name)

    def test_file_cache_list_avoids_per_file_stat_while_detecting_rename_and_inplace_write(self):
        folder = self.state / "relays"
        folder.mkdir()
        for i in range(25):
            cstate.write_json(folder / f"r{i:02d}.json", {"i": i})

        real_scandir = os.scandir
        stat_calls = []

        class _NoStatEntry:
            def __init__(self, wrapped):
                self._wrapped = wrapped
                self.name = wrapped.name
                self.path = wrapped.path

            def inode(self):
                return self._wrapped.inode()

            def is_symlink(self):
                return self._wrapped.is_symlink()

            def is_dir(self, *, follow_symlinks=True):
                return self._wrapped.is_dir(follow_symlinks=follow_symlinks)

            def stat(self, *, follow_symlinks=True):
                stat_calls.append(self.name)
                return self._wrapped.stat(follow_symlinks=follow_symlinks)

        class _ScandirCtx:
            def __init__(self, p):
                self._ctx = real_scandir(p)

            def __enter__(self):
                return (_NoStatEntry(e) for e in self._ctx.__enter__())

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        cache = file_cache.enable()
        with mock.patch.object(file_cache.os, "scandir", side_effect=_ScandirCtx):
            with file_cache.reading():
                names = file_cache.names(folder)
                sample = cstate.read_object(folder / "r00.json")
        self.assertEqual(len(names), 25)
        self.assertEqual(sample, {"i": 0})
        self.assertEqual(stat_calls, [], "file_cache._list must not call entry.stat() per file")

        # External process atomic rename is picked up on refresh.
        tmp_file = folder / ".r00.json.ext"
        tmp_file.write_text(json.dumps({"i": 99}), encoding="utf-8")
        os.replace(tmp_file, folder / "r00.json")
        os.utime(folder, ns=(time.time_ns() + 2 * 10**9, time.time_ns() + 2 * 10**9))
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
        cache.round()
        with file_cache.reading():
            self.assertEqual(cstate.read_object(folder / "r00.json")["i"], 99)

        # In-place write keeping same inode on a kept file is still reloaded.
        target = folder / "r00.json"
        before_ino = target.stat().st_ino
        with target.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps({"i": 123, "extra": "in-place"}))
        self.assertEqual(target.stat().st_ino, before_ino)
        later = time.time_ns() + 4 * 10**9
        os.utime(target, ns=(later, later))
        os.utime(folder, ns=(later, later))
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
                entry.listed_at = 0.0
        cache.round()
        with file_cache.reading():
            self.assertEqual(cstate.read_object(target)["i"], 123)

    def test_dir_entries_caches_settled_dir_and_invalidates_on_cross_process_write(self):
        folder = self.state / "hot-dir"
        folder.mkdir()
        cstate.write_json(folder / "a.json", {"v": 1})
        _age_path(folder, 10.0)

        scandir_calls = 0
        real_scandir = os.scandir

        def counting_scandir(path):
            nonlocal scandir_calls
            if Path(path) == folder:
                scandir_calls += 1
            return real_scandir(path)

        clock = [100.0]
        with mock.patch.object(file_cache.os, "scandir", side_effect=counting_scandir), \
                mock.patch.object(file_cache.time, "monotonic", side_effect=lambda: clock[0]):
            first = file_cache.dir_entries(folder, ".json", dots=False)
            second = file_cache.dir_entries(folder, ".json", dots=False)
            self.assertEqual([e[0] for e in first], ["a.json"])
            self.assertEqual(first, second)
            self.assertEqual(scandir_calls, 1)

            # Simulate another process creating a file via atomic rename (bypasses file_cache.wrote).
            tmp_file = folder / ".b.json.tmp"
            tmp_file.write_text(json.dumps({"v": 2}), encoding="utf-8")
            os.replace(tmp_file, folder / "b.json")
            future = time.time_ns() + 2 * 10**9
            os.utime(folder, ns=(future, future))

            third = file_cache.dir_entries(folder, ".json", dots=False)
            self.assertEqual([e[0] for e in third], ["a.json", "b.json"])
            self.assertEqual(scandir_calls, 2)

            # Once settled again and past DIR_RECHECK_SECONDS, periodic recheck rescans once.
            _age_path(folder, 10.0)
            file_cache.dir_entries(folder, ".json", dots=False)
            before_recheck = scandir_calls
            clock[0] += file_cache.DIR_RECHECK_SECONDS + 1.0
            file_cache.dir_entries(folder, ".json", dots=False)
            self.assertEqual(scandir_calls, before_recheck + 1)

    def test_butler_opened_projects_and_inbox_avoid_repeat_scandir_and_json_loads(self):
        # Populate opened, projects, and project inbox; age folders past settle window.
        opened_dir = butler_opened.folder(self.state)
        opened_dir.mkdir(parents=True)
        for i in range(5):
            cstate.write_json(opened_dir / f"tok{i}.json", {
                "job_key": "bj1", "topic_id": f"t{i}", "at": 1000 + i, "answer": {"ok": True},
            })
        _age_path(opened_dir, 10.0)

        pid = projects.new_id()
        proj_rec = projects.new_record(chat_id="oc_dm", name="测试专项", goal="验证缓存", project_id=pid)
        proj_rec["threads"] = ["a" * 32]
        projects.create(self.state, proj_rec)

        inbox = project_lead.inbox_dir(self.state, pid)
        inbox.mkdir(parents=True)
        for i in range(5):
            cstate.write_json(inbox / f"170000000000{i}-aa{i:02x}.json", {
                "id": f"170000000000{i}-aa{i:02x}", "kind": "thread_end",
                "thread": "a" * 32, "text": f"done {i}", "at": 1000 + i, "taken_by": "",
            })
        _age_path(projects.folder(self.state), 10.0)
        _age_path(inbox, 10.0)

        # Warm caches outside file_cache.reading().
        self.assertEqual(len(butler_opened.records(self.state)), 5)
        self.assertEqual(len(projects.records(self.state, "oc_dm")), 1)
        self.assertEqual(len(projects.cells(self.state, "oc_dm")), 1)
        self.assertEqual(len(project_lead.inbox_items(self.state, pid)), 5)

        # Second reads must do ZERO scandir and ZERO json.loads on read-only paths.
        scandirs = []
        loads_calls = []
        real_scandir = os.scandir
        real_loads = json.loads

        def track_scandir(p):
            scandirs.append(str(p))
            return real_scandir(p)

        def track_loads(*args, **kwargs):
            loads_calls.append(1)
            return real_loads(*args, **kwargs)

        with mock.patch("os.scandir", side_effect=track_scandir), \
                mock.patch("json.loads", side_effect=track_loads):
            self.assertEqual(len(butler_opened.records(self.state)), 5)
            self.assertEqual(len(projects.cells(self.state, "oc_dm")), 1)
            self.assertEqual(projects.active_count(self.state), 1)
            self.assertEqual(len(project_lead.inbox_items(self.state, pid)), 5)

        self.assertEqual(scandirs, [], f"unexpected scandir on unchanged hot dirs: {scandirs}")
        self.assertEqual(loads_calls, [], f"unexpected json.loads on unchanged hot records: {len(loads_calls)}")

        # External process writes must be visible immediately.
        updated_proj = {**proj_rec, "name": "外部进程改名"}
        ext_tmp = projects.folder(self.state) / f".{pid}.json.ext"
        ext_tmp.write_text(json.dumps(updated_proj, ensure_ascii=False), encoding="utf-8")
        os.replace(ext_tmp, projects.record_path(self.state, pid))
        self.assertEqual(projects.read_record(self.state, pid)["name"], "外部进程改名")

        ext_rcpt = inbox / ".new.tmp"
        ext_rcpt.write_text(json.dumps({
            "id": "1700000000099-ffff", "kind": "thread_end", "thread": "a" * 32,
            "text": "from child", "at": 2000, "taken_by": "",
        }), encoding="utf-8")
        os.replace(ext_rcpt, inbox / "1700000000099-ffff.json")
        self.assertEqual(len(project_lead.inbox_items(self.state, pid)), 6)

    def test_multiprocess_real_subprocess_write_visibility(self):
        pid = projects.new_id()
        rec = projects.new_record(chat_id="oc_dm", name="初版", goal="g", project_id=pid)
        projects.create(self.state, rec)
        _age_path(projects.folder(self.state), 10.0)
        self.assertEqual(projects.read_record(self.state, pid)["name"], "初版")

        child_code = (
            "import json, os, pathlib, sys; "
            "p = pathlib.Path(sys.argv[1]); "
            "d = json.loads(p.read_text()); d['name'] = '子进程新名'; "
            "t = p.parent / ('.' + p.name + '.child'); "
            "t.write_text(json.dumps(d, ensure_ascii=False)); "
            "os.replace(t, p)"
        )
        subprocess.run([sys.executable, "-c", child_code, str(projects.record_path(self.state, pid))], check=True)
        self.assertEqual(projects.read_record(self.state, pid)["name"], "子进程新名")
        self.assertEqual(projects.records(self.state, "oc_dm")[0]["name"], "子进程新名")

    def test_schedules_list_reads_only_latest_run_and_avoids_jobs_chmod_and_has_topics_deepcopy(self):
        # Create 10 finished jobs and 1 schedule referencing all 10 runs.
        runs = []
        for i in range(10):
            key = f"sched-msg-{i}"
            jobs.upsert_job_record(
                self.state, key, job_id=i + 1, message_id=key, chat_id="oc_dm",
                topic_id="topic-1", status="done", final_text="ok",
            )
            runs.append({"at": 1000 + i, "fired_at": 1000 + i, "state": "fired", "message": key, "topic_id": "topic-1"})
        runs.reverse()  # newest first: sched-msg-9 at index 0

        sched = schedule_records.made(
            "oc_dm", "日报", "汇报", {"every": "day", "at": "09:00", "days": [], "hours": 0},
            by="web", now=2000.0,
        )
        sched["runs"] = runs
        sched["current"] = {"occurrence": 1009, "fired_at": 1009, "message": "sched-msg-9", "topic_id": "topic-1"}
        schedule_records.change(self.state, sched["id"], lambda _: sched)

        # Warm jobs store.
        _ = jobs.running_job_records(self.state)

        env = SimpleNamespace(state_dir=self.state, chat=lambda: "oc_dm")
        looked_up = []
        real_find = jobs.find_job_record
        chmod_calls = []
        real_chmod = Path.chmod

        def track_find(state_dir, ref):
            looked_up.append(ref)
            return real_find(state_dir, ref)

        def track_chmod(self_path, mode):
            if self_path.name == "jobs":
                chmod_calls.append(str(self_path))
            return real_chmod(self_path, mode)

        with mock.patch.object(schedule_panel, "find_job_record", side_effect=track_find), \
                mock.patch.object(Path, "chmod", track_chmod):
            ans = schedule_panel.schedules_list(env, SimpleNamespace(args={}))
        self.assertTrue(ans["ok"])
        self.assertEqual(chmod_calls, [], f"schedules_list should not chmod jobs/: {chmod_calls}")
        # Must NOT look up runs[1..9]; only latest run (sched-msg-9) is needed.
        self.assertFalse(any(r != "sched-msg-9" for r in looked_up), f"fetched unused historical runs: {looked_up}")

        # board_read.has_topics must not deepcopy job records or chmod jobs/.
        deepcopy_calls = []
        real_deepcopy = copy.deepcopy
        with mock.patch.object(store_module.copy, "deepcopy", side_effect=lambda x: deepcopy_calls.append(1) or real_deepcopy(x)), \
                mock.patch.object(Path, "chmod", track_chmod):
            self.assertTrue(board_read.has_topics(self.state, "oc_dm"))
        self.assertEqual(deepcopy_calls, [], "board_read.has_topics should read indexed fields without deepcopy")
        self.assertEqual(chmod_calls, [], "board_read.has_topics should not chmod jobs/")

    def test_job_archive_index_skips_reparse_when_manifests_unchanged(self):
        month_dir = self.state / "jobs" / "archive" / "2026-10"
        month_dir.mkdir(parents=True)
        manifest = month_dir / job_archive.MANIFEST
        manifest.write_text(json.dumps({
            "op": "in", "name": "j1.json", "key": "j1", "at": 1000.0,
            "traces": [], "fields": {"job_id": 42, "topic_id": "t1"},
        }) + "\n", encoding="utf-8")
        _age_path(month_dir.parent, 10.0)
        _age_path(manifest, 10.0)
        job_archive._forget(self.state)

        clock = [100.0]
        with mock.patch.object(job_archive.time, "monotonic", side_effect=lambda: clock[0]):
            self.assertEqual(job_archive.max_job_id(self.state), 42)
            # Expire TTL without changing manifest; must NOT re-parse manifest lines.
            clock[0] += job_archive.CACHE_SECONDS + 5.0
            with mock.patch.object(job_archive.json, "loads", side_effect=AssertionError("reparsed unchanged manifest")):
                self.assertEqual(job_archive.max_job_id(self.state), 42)

            # Appending to manifest (another process archiving) MUST be picked up immediately past TTL.
            with manifest.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "op": "in", "name": "j2.json", "key": "j2", "at": 1001.0,
                    "traces": [], "fields": {"job_id": 99, "topic_id": "t1"},
                }) + "\n")
            clock[0] += job_archive.CACHE_SECONDS + 5.0
            self.assertEqual(job_archive.max_job_id(self.state), 99)


class ByteFuseTransientRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(file_cache.reset)
        self.root = Path(self.tmp.name)

    def test_read_json_retries_transient_estale_and_fast_fails_missing_or_eio(self):
        target = self.root / "cfg.json"
        cstate.write_json(target, {"ok": True})
        real_read_text = Path.read_text
        attempts = [0]

        def flaky_estale(self_path, *args, **kwargs):
            if self_path == target and attempts[0] < 2:
                attempts[0] += 1
                raise OSError(errno.ESTALE, "Stale file handle")
            return real_read_text(self_path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", flaky_estale), \
                mock.patch.object(file_cache.time, "sleep") as slept:
            self.assertEqual(cstate.read_json(target), {"ok": True})
        self.assertEqual(attempts[0], 2)
        self.assertEqual(slept.call_count, 2)

        # Permanent ESTALE raises after bounded retries.
        def always_estale(self_path, *args, **kwargs):
            if self_path == target:
                raise OSError(errno.ESTALE, "Stale file handle")
            return real_read_text(self_path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", always_estale), \
                mock.patch.object(file_cache.time, "sleep") as slept:
            with self.assertRaises(OSError) as ctx:
                cstate.read_json(target)
        self.assertEqual(ctx.exception.errno, errno.ESTALE)
        self.assertEqual(slept.call_count, len(file_cache.TRANSIENT_PAUSES))

        # Genuine missing file fast-fails with zero sleeps; EIO is never retried.
        with mock.patch.object(file_cache.time, "sleep") as slept:
            self.assertIsNone(cstate.read_json(self.root / "missing.json", None))
        slept.assert_not_called()

        with mock.patch.object(Path, "read_text", side_effect=OSError(errno.EIO, "I/O error")), \
                mock.patch.object(file_cache.time, "sleep") as slept:
            with self.assertRaises(OSError) as ctx:
                cstate.read_json(target)
        self.assertEqual(ctx.exception.errno, errno.EIO)
        slept.assert_not_called()

    def test_store_read_retries_transient_enoent_and_estale_during_atomic_replace(self):
        folder = self.root / "jobs"
        folder.mkdir()
        target = folder / "j1.json"
        cstate.write_json(target, {"topic_id": "t1", "job_id": 1, "status": "running"})
        store = store_module.JsonDirectoryStore(folder)

        real_read_text = Path.read_text
        calls = [0]

        def transient_enoent(self_path, *args, **kwargs):
            if self_path == target and calls[0] < 1:
                calls[0] += 1
                raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(self_path))
            return real_read_text(self_path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", transient_enoent), \
                mock.patch.object(file_cache.time, "sleep") as slept:
            rows = store.query(topic_id="t1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1]["job_id"], 1)
        self.assertNotIn("j1.json", store.invalid)
        self.assertGreaterEqual(slept.call_count, 1)

    def test_cached_json_retries_transient_enoent_for_previously_seen_file(self):
        target = self.root / "proj.json"
        cstate.write_json(target, {"id": "p1", "v": 1})
        self.assertEqual(file_cache.read_object_cached(target)["v"], 1)

        real_stat = os.stat
        calls = [0]

        def flaky_stat(p, *args, **kwargs):
            if Path(p) == target and calls[0] < 1:
                calls[0] += 1
                raise FileNotFoundError(errno.ENOENT, "No such file", str(p))
            return real_stat(p, *args, **kwargs)

        with mock.patch.object(file_cache.os, "stat", side_effect=flaky_stat), \
                mock.patch.object(file_cache.time, "sleep") as slept:
            self.assertEqual(file_cache.read_object_cached(target)["v"], 1)
        self.assertEqual(slept.call_count, 1)

    def test_read_object_cached_pairs_bytes_and_stamp_atomically_under_concurrent_refresh(self):
        target = self.root / "race.json"
        cstate.write_json(target, {"v": 1})
        cache = file_cache.enable("test-atomic-json-cache")
        orig_read = file_cache._read_with_stamp
        fired = []

        def read_then_concurrent_update(p, retry_enoent=False):
            data, stamp = orig_read(p, retry_enoent=retry_enoent)
            if str(p) == str(target) and not fired:
                fired.append(1)
                tmp = self.root / ".race.tmp"
                tmp.write_text(json.dumps({"v": 2}), encoding="utf-8")
                os.replace(tmp, target)
            return data, stamp

        try:
            with mock.patch.object(file_cache, "_read_with_stamp", side_effect=read_then_concurrent_update):
                with file_cache.reading():
                    first = file_cache.read_object_cached(target)
            self.assertEqual(first, {"v": 1})
            # Refresh cache entry to v2; subsequent cached read MUST return v2, never poisoned v1.
            with cache.lock:
                entry = cache.entries.get(str(target))
            cache._look(str(target), entry)
            with file_cache.reading():
                self.assertEqual(file_cache.read_object_cached(target), {"v": 2})
        finally:
            file_cache.disable()


class CheckpointSkipCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_oversized_and_corrupt_checkpoints_logged_once_and_skipped_until_updated(self):
        huge = self.root / "huge.json"
        huge.write_bytes(b'{"phase":"' + b"x" * (cp_mod.MAX_CHECKPOINT_BYTES + 64) + b'"}')

        bomb = self.root / "bomb.json.gz"
        with gzip.open(bomb, "wb") as stream:
            stream.write(b'{"phase":"' + b"z" * (cp_mod.MAX_CHECKPOINT_BYTES + 128) + b'"}')

        bad = self.root / "bad.json"
        bad.write_text("{broken", encoding="utf-8")

        not_obj = self.root / "arr.json"
        not_obj.write_text("[1,2,3]", encoding="utf-8")

        real_target = self.root / "real.json"
        real_target.write_text('{"phase":"ok"}', encoding="utf-8")
        link = self.root / "link.json"
        link.symlink_to(real_target)

        for path in (huge, bomb, bad, not_obj, link):
            with self.subTest(case=path.name):
                with self.assertLogs(cp_mod.LOG, level="WARNING") as first_logs:
                    self.assertEqual(cp_mod.read_checkpoint(path), {})
                self.assertEqual(len(first_logs.output), 1)

                # Subsequent reads must NOT open the file or log again while unchanged.
                with mock.patch.object(cp_mod.os, "open", side_effect=AssertionError("reopened skipped checkpoint")), \
                        self.assertNoLogs(cp_mod.LOG, level="WARNING"):
                    self.assertEqual(cp_mod.read_checkpoint(path), {})
                    self.assertEqual(cp_mod.read_checkpoint(path), {})

        # Replacing bad file with valid JSON automatically clears the skip entry.
        tmp_ok = self.root / ".bad.json.new"
        tmp_ok.write_text(json.dumps({"phase": "恢复正常"}), encoding="utf-8")
        os.replace(tmp_ok, bad)
        self.assertEqual(cp_mod.read_checkpoint(bad), {"phase": "恢复正常"})

        # Transient EIO must NOT be added to the skip table.
        flaky = self.root / "flaky.json"
        flaky.write_text(json.dumps({"phase": "ok"}), encoding="utf-8")
        with mock.patch.object(cp_mod.os, "open", side_effect=OSError(errno.EIO, "disk hiccup")), \
                self.assertLogs(cp_mod.LOG, level="WARNING"):
            self.assertEqual(cp_mod.read_checkpoint(flaky), {})
        self.assertEqual(cp_mod.read_checkpoint(flaky), {"phase": "ok"})


class WebSyncSettingsLogNoiseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def _make_sync(self, logs, proxy=None):
        runtime = SimpleNamespace(
            log=logs.append,
            access=SimpleNamespace(owner_space=lambda: "oc_dm"),
        )
        env = SimpleNamespace(
            state_dir=self.state,
            runtime=runtime,
            settings=web_settings.Parts(rules=None, proxy=proxy, workspaces=None, gateway=None),
            topics=SimpleNamespace(apps={}, default=""),
            profile=None,
        )
        builder = web_settings.WebSettings(env)
        sync = app_web.WebSync.__new__(app_web.WebSync)
        sync.env = env
        sync.runtime = runtime
        sync.ops = SimpleNamespace(web_settings=builder)
        sync.settings_lock = __import__("threading").Lock()
        sync.backlog_lock = __import__("threading").Lock()
        sync.held = {}
        sync.held_logged = {}
        sync.settings_due = False
        sync.settings_stamps = None
        sync.sent = {}
        sync.sent_ver = {}
        sync.whose_ver = {}
        sync.ver_clock = app_web.PersistentVerClock()
        sync.mark_sent = lambda items: sync.sent.update({(i["type"], i["key"]): i["rev"] for i in items})
        sync.upsert = mock.MagicMock()
        sync.why = lambda exc: str(exc)
        return sync, builder

    def test_background_push_settings_uses_need_none_avoiding_zero_second_came_back_storm(self):
        logs = []
        sync, builder = self._make_sync(logs)

        def slow_config(_ctx, _settings, _choices, _chat):
            time.sleep(0.35)  # Exceeds PART_GRACE (0.3s) but well under PART_SECONDS (3.0s).
            return {"rows": []}

        # Pre-seed built cache so PART_GRACE branch triggers when need=().
        builder.built[web_settings.CONFIG] = (("old",), {"rows": []})
        with mock.patch.object(builder, "config", side_effect=slow_config), \
                mock.patch.object(builder, "repos", return_value={"rows": []}), \
                mock.patch.object(builder, "nodes", return_value={}), \
                mock.patch.object(builder, "workspaces", return_value={"rows": []}), \
                mock.patch.object(builder, "home", return_value={}), \
                mock.patch.object(builder, "about", return_value={}), \
                mock.patch.object(web_settings.web_launch, "catalog", return_value={}):
            sent = sync.push_settings("oc_dm", time.time(), full=True)
            time.sleep(0.45)  # Let any late daemon thread finish if PART_GRACE cut it off.
            self.assertEqual(sent, 2)  # settings + usage on full
            self.assertEqual(builder.late_gen, 0, "background push_settings must not self-trigger late_gen")
            came_back = [line for line in logs if "came back" in line]
            self.assertEqual(came_back, [], f"unexpected came back spam logs: {came_back}")
            build_errors = [line for line in logs if "not built" in line or "unreadable" in line]
            self.assertEqual(build_errors, [], f"unexpected settings build errors: {build_errors}")

            # Second non-full tick should do nothing (no late_gen ping-pong).
            self.assertEqual(sync.push_settings("oc_dm", time.time(), full=False), 0)

    def test_background_push_settings_handles_extension_proxy_tab_without_late_gen(self):
        logs = []
        sync, builder = self._make_sync(logs, proxy=SimpleNamespace())

        def slow_proxy(_ctx, _panel, _row, _limit):
            time.sleep(0.35)  # Exceeds PART_GRACE (0.3s) but well under PART_SECONDS (3.0s).
            return {"rows": []}

        builder.built[web_settings.PROXY_TAB] = (("old",), {"rows": []})
        with mock.patch("covey.app.proxy.proxy_send.available", return_value=True), \
                mock.patch.object(web_settings.web_panels, "proxy_tab", side_effect=slow_proxy), \
                mock.patch.object(builder, "config", return_value={"rows": []}), \
                mock.patch.object(builder, "repos", return_value={"rows": []}), \
                mock.patch.object(builder, "nodes", return_value={}), \
                mock.patch.object(builder, "workspaces", return_value={"rows": []}), \
                mock.patch.object(builder, "home", return_value={}), \
                mock.patch.object(builder, "about", return_value={}), \
                mock.patch.object(web_settings.web_launch, "catalog", return_value={}):
            sent = sync.push_settings("oc_dm", time.time(), full=True)
            time.sleep(0.45)
            self.assertEqual(sent, 2)
            self.assertEqual(builder.late_gen, 0, "proxy tab in background push_settings must not trigger late_gen")
            came_back = [line for line in logs if "came back" in line]
            self.assertEqual(came_back, [], f"unexpected came back spam logs: {came_back}")
            build_errors = [line for line in logs if "not built" in line or "unreadable" in line]
            self.assertEqual(build_errors, [], f"unexpected settings build errors: {build_errors}")
            self.assertEqual(sync.push_settings("oc_dm", time.time(), full=False), 0)

    def test_push_settings_failure_logs_are_rate_limited_and_reset_on_recovery(self):
        logs = []
        sync, builder = self._make_sync(logs)
        sync.upsert = mock.MagicMock(side_effect=RuntimeError("network down"))

        with mock.patch.object(builder, "snapshot", return_value={"tabs": []}), \
                mock.patch.object(builder, "stamps", return_value=("s1",)):
            for i in range(12):
                sync.push_settings("oc_dm", 100.0 + i, full=False)

        push_err_logs = [line for line in logs if "web settings not pushed" in line]
        self.assertEqual(len(push_err_logs), 2, f"expected rate-limited logs (1st & 10th), got {len(push_err_logs)}")

        # Recovery resets counter so a future failure logs immediately again.
        sync.upsert = mock.MagicMock()
        with mock.patch.object(builder, "snapshot", return_value={"tabs": []}), \
                mock.patch.object(builder, "stamps", return_value=("s2",)):
            self.assertEqual(sync.push_settings("oc_dm", 200.0, full=False), 1)
        sync.upsert = mock.MagicMock(side_effect=RuntimeError("down again"))
        with mock.patch.object(builder, "snapshot", return_value={"tabs": [{"key": "config"}]}), \
                mock.patch.object(builder, "stamps", return_value=("s3",)):
            sync.push_settings("oc_dm", 201.0, full=False)
        push_err_logs = [line for line in logs if "web settings not pushed" in line]
        self.assertEqual(len(push_err_logs), 3)

        # Build failures in settings_items are also rate-limited.
        logs.clear()
        with mock.patch.object(builder, "stamps", return_value=("s4",)), \
                mock.patch.object(builder, "snapshot", side_effect=RuntimeError("boom")):
            for i in range(12):
                sync.settings_items("oc_dm", 300.0 + i, full=True)
        build_err_logs = [line for line in logs if "web settings not built" in line]
        self.assertEqual(len(build_err_logs), 2, f"expected rate-limited build logs, got {len(build_err_logs)}")


class CheckpointTornReadSkipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(cp_mod.reset_skip_cache)
        self.root = Path(self.tmp.name)

    def test_torn_inplace_checkpoint_read_never_poisons_skip_cache_for_completed_file(self):
        target = self.root / "checkpoint.json"
        valid = json.dumps({"phase": "ask", "requires_user": True, "question": "选 A 还是 B？"}, ensure_ascii=False)
        torn = valid[:17]
        target.write_text(torn, encoding="utf-8")

        real_fdopen = os.fdopen
        fired = []

        def raced_fdopen(fd, *args, **kwargs):
            handle = real_fdopen(fd, *args, **kwargs)
            real_read = handle.read

            def read_then_writer_finishes(*rargs, **rkwargs):
                data = real_read(*rargs, **rkwargs)
                if not fired:
                    fired.append(1)
                    with open(target, "w", encoding="utf-8") as writer:
                        writer.write(valid)
                return data

            handle.read = read_then_writer_finishes
            return handle

        with mock.patch.object(os, "fdopen", side_effect=raced_fdopen):
            self.assertEqual(cp_mod.read_checkpoint(target), {})
        loaded = cp_mod.read_checkpoint(target)
        self.assertEqual(loaded.get("requires_user"), True)
        self.assertEqual(loaded.get("question"), "选 A 还是 B？")


if __name__ == "__main__":
    unittest.main()
