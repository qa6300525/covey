"""Storage maintenance (core/maintenance.py) and archives and backups that stay readable (core/backup.py)."""
from __future__ import annotations

import fnmatch
import gzip
import json
import os
import re
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from covey.app.artifacts import artifact_key
from covey.core.history_storage import history_lines
from covey.core.checkpoint import read_checkpoint
from covey.core.backup import restore_backup, verify_backup
from covey.core.maintenance import maintain
from covey.core.history_storage import recent_history
from support import REPO
from support.records import write_job


def user_questions(path):
    rows = (json.loads(line) for line in history_lines(path) if line.strip())
    return [row["content"] for row in rows if row.get("role") == "user"]


class ArchiveTest(unittest.TestCase):
    def test_archives_remain_readable_and_backup_restores(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            topic = state / "topics" / "topic"
            topic.mkdir(parents=True)
            history = topic / "history.jsonl"
            rows = [{"role": "user", "content": f"问题{i}"} for i in range(20)]
            history.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            checkpoint = state / "checkpoints" / "one.json"
            checkpoint.parent.mkdir()
            checkpoint.write_text('{"phase":"done"}')
            os.utime(checkpoint, (1, 1))
            jobs = state / "jobs"
            write_job(state, "one", job_id=1, topic_id="topic", status="done", checkpoint_path=str(checkpoint))
            preview = maintain(state, history_bytes=1)
            self.assertTrue(preview["archive"])
            self.assertTrue(history.exists())
            report = maintain(state, apply=True, history_bytes=1)
            self.assertEqual(user_questions(history), [r["content"] for r in rows])
            self.assertEqual(len(recent_history(history)), 12)
            record = json.loads((jobs / "one.json").read_text())
            self.assertEqual(read_checkpoint(Path(record["checkpoint_path"]))["phase"], "done")
            archive = Path(report["backup"])
            self.assertTrue(verify_backup(archive))
            restored = root / "restored"
            restore_backup(archive, restored)
            restored_job = json.loads((restored / "jobs" / "one.json").read_text())
            self.assertTrue(Path(restored_job["checkpoint_path"]).is_relative_to(restored))
            self.assertTrue(Path(restored_job["checkpoint_path"]).exists())
            with self.assertRaises(ValueError):
                restore_backup(archive, restored)

    def test_compressing_a_checkpoint_keeps_the_jobs_updated_at(self):
        # 2026-12-02 T1155: the compression stamped updated_at, and 84 month-old topics came back on the web page.
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            checkpoint = state / "checkpoints" / "old.json"
            checkpoint.parent.mkdir()
            checkpoint.write_text('{"phase":"done"}')
            os.utime(checkpoint, (1, 1))
            write_job(state, "old", job_id=1, topic_id="topic", status="done", checkpoint_path=str(checkpoint))
            path = state / "jobs" / "old.json"
            # Ended a month ago (write_job stamps now).
            path.write_text(json.dumps({**json.loads(path.read_text()), "updated_at": "2026-10-29T14:32:29Z",
                                        "revision": 7}))
            maintain(state, apply=True)
            record = json.loads(path.read_text())
            self.assertTrue(record["checkpoint_path"].endswith(".json.gz"))
            self.assertFalse(checkpoint.exists())
            self.assertEqual(read_checkpoint(Path(record["checkpoint_path"]))["phase"], "done")
            self.assertEqual(record["updated_at"], "2026-10-29T14:32:29Z")
            self.assertEqual(record["revision"], 8)

    def test_active_topics_are_not_archived(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            topic = state / "topics" / "a"
            topic.mkdir(parents=True)
            (topic / "history.jsonl").write_text("x" * 100)
            write_job(state, "one", job_id=1, topic_id="a", status="waiting_user")
            self.assertFalse(maintain(state, history_bytes=1)["archive"])

    def test_crash_left_raw_archive_is_read_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            folder = path.parent / (path.name + ".archive")
            folder.mkdir()
            content = json.dumps({"role": "user", "content": "once"}) + "\n"
            (folder / "001.jsonl").write_text(content)
            with gzip.open(folder / "001.jsonl.gz", "wt") as out:
                out.write(content)
            self.assertEqual(user_questions(path), ["once"])


DAY = 86400


class StorageMaintenanceTest(unittest.TestCase):
    """Daily maintenance: a backup copied without the global lock, and bounded storage."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve() / "state"
        (self.state / "jobs").mkdir(parents=True)

    def write(self, rel, text):
        # A state tree as maintenance finds it, records of any age and release with their own updated_at and
        # mtimes (upsert_job_record would stamp them now): by hand, not through support/records.py.
        path = self.state / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_each_kind_of_stored_data_is_one_rule_the_cleanup_and_the_dry_run_take_once(self):
        """Guard (D4): the plan's keys are the rules' keys in RULES' order; the cleanup carries out every rule
        that acts once, and the dry run lists every rule in the plan once."""
        from covey.core import maintenance_rules
        rules = maintenance_rules.RULES
        self.assertEqual(list(maintain(self.state)), [key for rule in rules for key in rule.keys] + ["backup"])
        acting = [rule for rule in rules if type(rule).apply is not maintenance_rules.Rule.apply]
        cleanup = [rule for rule in maintenance_rules.CLEANUP if rule in rules]
        self.assertEqual((len(cleanup), set(cleanup)), (len(acting), set(acting)))
        self.assertEqual((len(maintenance_rules.DRY_RUN), set(maintenance_rules.DRY_RUN)),
                         (len([r for r in rules if r.keys]), {r for r in rules if r.keys}))

    def test_the_backup_is_copied_without_the_global_lock_and_leaves_out_job_diffs(self):
        from covey.core import backup
        from covey.core.history_storage import HISTORY_LOCK
        from covey.core.locks import LOCK
        self.write("jobs/one.json", json.dumps({"key": "one", "job_id": 1, "topic_id": "t", "status": "done"}))
        # A history being appended to: the copy ends at its last complete line.
        self.write("topics/t/history.jsonl", '{"role": "user", "content": "a"}\n{"role": "us')
        self.write("job-diffs/one/diff.md", "+changed")
        free = []

        def probe():
            if LOCK.acquire(timeout=1):  # Another thread: a submission registering its job.
                LOCK.release()
                with HISTORY_LOCK.shared():  # A history read or append.
                    free.append(True)

        def copy(path):
            thread = threading.Thread(target=probe)
            thread.start()
            thread.join(5)
            return original(path)

        original = backup._backup_bytes
        with mock.patch.object(backup, "_backup_bytes", copy):
            archive = Path(maintain(self.state, apply=True, history_bytes=1 << 30)["backup"])
        self.assertTrue(free)
        self.assertEqual(len(free), len(backup.backup_paths(self.state)))
        manifest = verify_backup(archive)
        self.assertNotIn("job-diffs/one/diff.md", manifest)
        restored = archive.parent.parent.parent / "restored"
        restore_backup(archive, restored)
        self.assertEqual((restored / "topics/t/history.jsonl").read_text(), '{"role": "user", "content": "a"}\n')

    def test_a_job_registered_meanwhile_leaves_the_rest_for_the_next_day(self):
        history = self.write("topics/t/history.jsonl", '{"role": "user", "content": "a"}\n')
        plan = maintain(self.state, apply=True, history_bytes=1, idle=lambda: False, close_stale=mock.Mock())
        self.assertTrue(plan["deferred"] and plan["backup"])
        self.assertTrue(history.exists())  # Not archived while a job may append to it.
        self.assertEqual(plan["closed"], [])
        status = json.loads((self.state / "maintenance-status.json").read_text())
        self.assertTrue(status["last_completed"])  # Today's backup is not repeated every hour.

    def test_proxy_backs_up_only_its_settings_and_ages_out_shots_and_ended_batches(self):
        # 2026-10-27, the owner: back up 代答's settings, whitelist and style note, never its web login;
        # screenshots go after a week, ended batches after 30 days, open ones never.
        import time
        self.write("proxy/settings.json", json.dumps({"enabled": True}))
        self.write("proxy/contacts/a.json", json.dumps({"key": "p2p:ou_a"}))
        self.write("proxy/style.md", "很短")
        self.write("proxy/owner-context.md", "炼化：把人沉淀进 Agent")  # T571: what the owner works on.
        self.write("proxy/web/profile/Default/Cookies", "secret")
        shot = self.write("proxy/shots/old-verify.png", "x")
        old_sent = self.write("proxy/batches/old-sent.json", json.dumps({"id": "old-sent", "status": "sent"}))
        old_held = self.write("proxy/batches/old-held.json", json.dumps({"id": "old-held", "status": "held"}))
        new_sent = self.write("proxy/batches/new-sent.json", json.dumps({"id": "new-sent", "status": "sent"}))
        later = time.time() + 31 * DAY
        os.utime(new_sent, (later, later))
        with mock.patch('covey.core.maintenance_rules.open_paths_under', return_value=set()):
            plan = maintain(self.state, apply=True, now=later)
        self.assertEqual(plan["remove_proxy_batches"], [str(old_sent)])
        self.assertIn(str(shot), plan["remove_temporary"])
        self.assertFalse(old_sent.exists() or shot.exists())
        self.assertTrue(old_held.exists() and new_sent.exists())
        with tarfile.open(plan["backup"], "r:gz") as tar:
            names = sorted(m.name for m in tar.getmembers() if m.name.startswith("proxy/"))
        self.assertEqual(names, ["proxy/contacts/a.json", "proxy/owner-context.md", "proxy/settings.json", "proxy/style.md"])

    def test_temporary_entries_untouched_for_a_week_go_unless_a_process_uses_them(self):
        old = self.write("tmp/old-cache/deep/file", "x")
        held = self.write("tmp/held/file", "x")
        fresh = self.write("tmp/fresh/file", "x")
        seen = self.write("inbound-messages/om_seen", "")
        told = self.write("stranger-replies/2026-11-21-ab12", "")  # app/strangers.py: a day's mark.
        # feishu/event_spool.py: an event no SDK-mode start handed over (switched back to lark-cli, an older release).
        spooled = self.write("event-spool/1795419554915-000001-message-0123456789abcdef.json", "{}")
        later = __import__("time").time() + 8 * DAY
        os.utime(fresh, (later, later))
        with held.open() as handle:  # Open in this process.
            plan = maintain(self.state, apply=True, now=later)
            self.assertTrue(handle.readable())
        self.assertEqual(sorted(Path(p).name for p in plan["remove_temporary"]),
                         ["1795419554915-000001-message-0123456789abcdef.json", "2026-11-21-ab12", "old-cache", "om_seen"])
        self.assertFalse(old.parent.parent.exists() or seen.exists() or told.exists() or spooled.exists())
        self.assertTrue(held.exists() and fresh.exists())

    def test_node_cache_leaves_subagent_scratch_and_index_writers_age_separately(self):
        import time
        from covey.core import maintenance_rules as rules
        old = self.write('tmp/node-compile-cache/v22.16.0-arm64-9e3ad1fa-501/abcde001', 'cache')
        fresh = self.write(str(old.parent.relative_to(self.state) / 'abcde002'), 'fresh')
        later = time.time() + 8 * DAY
        os.utime(fresh, (later, later))
        scratch = self.write('subagents/runs/at-ended/history.jsonl', 'scratch').parent
        self.write('subagents/at-ended.json', json.dumps(dict(thread_id='at-ended', status='completed',
                                                             source='invited', ended_at=later - 8 * DAY)))
        self.write('subagents/runs/at-live/file', 'x')
        self.write('subagents/at-live.json', json.dumps(dict(thread_id='at-live', status='running', source='invited')))
        index_tmp = self.write('jobs/.index.ab12cd34.tmp', 'x')
        keep = [self.write(f, '{}') for f in ('jobs/.index', 'jobs/.other.ab12cd34.tmp',
                'delivery-receipts/one.json', 'native-session-guards/one.json')]
        run = rules.Run(self.state, later, 30)
        with mock.patch.object(rules, 'open_paths_under', return_value=set()):
            plan = rules.TEMPORARY.select(run)
        self.assertEqual(set(plan), set(map(str, (old, scratch, index_tmp))))
        # A task resumed since the preview. Its directory stays along with the durable records.
        self.write('subagents/at-ended.json', json.dumps(dict(thread_id='at-ended', status='running', source='invited')))
        os.utime(index_tmp, (later, later))
        with mock.patch.object(rules, 'open_paths_under', return_value=set()):
            rules.TEMPORARY.apply(run, {'remove_temporary': plan})
        self.assertFalse(old.exists())
        self.assertTrue(all(p.exists() for p in (fresh, scratch, index_tmp, *keep)))

    def test_run_selection_uses_exit_evidence_and_rechecks_when_applying(self):
        import time
        from covey.core import maintenance_rules as rules
        later = time.time() + 8 * DAY
        ended = self.write('runs/ended/exit.json', json.dumps(dict(status='finished', finished_at=later - 8 * DAY)))
        self.write('runs/incomplete/runner.json', '{}')
        run = rules.Run(self.state, later, 30)
        with mock.patch.object(rules, 'open_paths_under', return_value=set()), \
                mock.patch.object(Path, 'rglob', side_effect=AssertionError('recursive runner scan')):
            planned = rules.RUNS_DIRS.select(run)
        self.assertEqual(planned, [str(ended.parent)])
        os.utime(ended, (later, later))
        with mock.patch.object(rules, 'open_paths_under', return_value=set()):
            rules.RUNS_DIRS.apply(run, {'remove_runs': planned})
        self.assertTrue(ended.exists())

    def test_unknown_process_usage_keeps_expired_scratch(self):
        import subprocess
        import time
        from covey.core import maintenance_rules as rules, process
        path = self.write('tmp/old/file', 'x').parent
        run = rules.Run(self.state, time.time() + 8 * DAY, 30)
        real_isdir = os.path.isdir
        with mock.patch.object(process.os.path, 'isdir', side_effect=lambda p: str(p) != '/proc' and real_isdir(p)), \
                mock.patch.object(subprocess, 'run', side_effect=OSError('occupancy check unavailable')):
            self.assertEqual(rules.TEMPORARY.select(run), [])
            rules.TEMPORARY.apply(run, {'remove_temporary': [str(path)]})
        self.assertTrue(path.exists())

    def test_each_diff_is_kept_once_and_job_diffs_stay_bounded(self):
        from covey.core import maintenance_rules
        data = {"files": [{"path": "a.py", "status": "M", "additions": 1, "deletions": 0}]}
        index = self.write("job-diffs/new/diff.json", json.dumps(data))
        self.write("job-diffs/new/diff.md", "+x" * 100)
        gone = self.write("job-diffs/old/diff.md", "+y")
        now = __import__("time").time()
        os.utime(gone, (now - 31 * DAY, now - 31 * DAY))
        plan = maintain(self.state, apply=True, now=now)
        self.assertEqual(plan["remove_diffs"], [str(gone.parent)])
        self.assertNotIn("slim_diffs", plan)
        self.assertFalse(gone.parent.exists())
        self.assertEqual(json.loads(index.read_text())["files"],
                         [{"path": "a.py", "status": "M", "additions": 1, "deletions": 0}])
        # Over the total size the oldest uploaded ones go first, but never one written in the last day.
        week = self.write("job-diffs/week/diff.md", "+z" * 100)
        os.utime(week, (now - 3 * DAY, now - 3 * DAY))
        with mock.patch.object(maintenance_rules, "DIFF_BYTES", 10), \
                mock.patch.object(maintenance_rules, "diff_uploaded", lambda state, folder: True):
            self.assertEqual(maintain(self.state, now=now)["remove_diffs"], [str(week.parent)])

    def test_lock_files_of_records_untouched_for_a_week_go_unless_held(self):
        from covey.core.locks import shared_file_lock
        now = __import__("time").time() + 8 * DAY
        record = self.write("jobs/old.json", json.dumps({"key": "old", "status": "done"}))
        held = self.write("questions/held.json", json.dumps({"token": "held", "status": "answered"}))
        with shared_file_lock(record):
            pass
        orphan = self.write("interaction-deliveries/.locks/gone.json.lock", "")
        with shared_file_lock(held):
            plan = maintain(self.state, apply=True, now=now)
        self.assertEqual(len(plan["remove_locks"]), 3)
        self.assertFalse((record.parent / ".locks" / "old.json.lock").exists())
        self.assertFalse(orphan.exists())
        self.assertTrue((held.parent / ".locks" / "held.json.lock").exists())  # Its holder keeps it.
        with shared_file_lock(record):  # Created again on demand.
            self.assertTrue((record.parent / ".locks" / "old.json.lock").exists())

    def test_lock_files_of_cards_go_unless_held(self):
        # Repo review E4: cards/ holds only card lock files, one per card written; none stays once unheld.
        from covey.core import locks
        self.addCleanup(locks.configure_card_locks, locks.configure_card_locks(self.state))
        with locks.resource_lock("card", "c1"):
            pass
        with locks.resource_lock("card", "c2"):
            plan = maintain(self.state, apply=True)
        folder = self.state / "cards" / ".locks"
        self.assertEqual(sorted(Path(name).name for name in plan["remove_locks"]), ["c1", "c2"])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["c2.lock"])  # Its holder keeps it.

    def test_a_lock_file_removed_while_waiting_for_it_is_not_taken_as_held(self):
        from covey.core import locks
        record = self.write("jobs/r.json", "{}")
        lockfile = record.parent / ".locks" / "r.json.lock"
        real, waited = locks.fcntl.flock, []

        def flock(fd, operation):
            real(fd, operation)
            if not waited:  # Maintenance removed it, and another process made it again, meanwhile.
                waited.append(fd)
                lockfile.unlink()
                lockfile.touch()

        with mock.patch.object(locks.fcntl, "flock", flock), locks.shared_file_lock(record) as lock:
            self.assertEqual(os.fstat(lock.fd).st_ino, lockfile.stat().st_ino)
        self.assertEqual(len(waited), 1)

    def loop_once(self, busy, **kwargs):
        """One pass of the Bridge's maintenance loop; its log lines."""
        from covey.core.maintenance import maintenance_loop
        logs = []
        runtime = mock.Mock(log=logs.append)
        runtime.shutdown.is_set.side_effect = [False, True]
        runtime.shutdown.wait.return_value = True
        runtime.jobs.busy.return_value = busy
        maintenance_loop(runtime, mock.Mock(state_dir=self.state), **kwargs)
        return logs

    def status(self):
        return json.loads((self.state / "maintenance-status.json").read_text())

    def test_the_daily_backup_is_made_while_jobs_run_and_the_cleanup_waits_for_none(self):
        # Repo review E6: maintenance waited for no job, backups included; #1051's 6 hours and the like left
        # 10-26 without one. The backup only reads.
        import time
        history = self.write("topics/t/history.jsonl", '{"role": "user", "content": "a"}\n')
        os.utime(history, (time.time() - 31 * DAY, time.time() - 31 * DAY))  # Due for its archive.
        before = time.time()
        prune = mock.Mock()
        logs = self.loop_once(busy=True, prune_web=prune)
        prune.assert_called_once_with()  # The web login's caches are looked at each pass, jobs or not.
        [backup] = list((self.state / "backups").glob("*.tar.gz"))
        verify_backup(backup)
        self.assertEqual(logs, [f"maintenance backup completed: {backup.name}; jobs are running, the cleanup waits "
                                "until none is"])
        self.assertGreaterEqual(self.status()["last_backup"], before)
        self.assertNotIn("last_completed", self.status())
        self.assertTrue(history.exists())  # Not archived while a job may append to it.
        # Busy again within the day: nothing more.
        self.assertEqual(self.loop_once(busy=True), [])
        # Idle: the cleanup, without a second backup today.
        logs = self.loop_once(busy=False)
        self.assertEqual(logs[0], "idle maintenance archive completed (today's backup was made already)")
        self.assertEqual(len(list((self.state / "backups").glob("*.tar.gz"))), 1)
        self.assertFalse(history.exists())
        status = self.status()
        self.assertGreaterEqual(status["last_completed"], status["last_backup"])
        self.assertIsNone(status["plan"]["backup"])
        # A day later, idle: both again in one run, as before.
        later = status["last_completed"] + DAY + 1
        with mock.patch("covey.core.maintenance.time.time", return_value=later):
            logs = self.loop_once(busy=False)
        self.assertEqual(logs[0], "idle maintenance backup/archive completed")
        self.assertEqual((self.status()["last_backup"], self.status()["last_completed"]), (later, later))

    def test_an_older_status_without_a_backup_time_counts_its_maintenance_as_the_backup(self):
        import time
        self.write("maintenance-status.json", json.dumps({"last_completed": time.time() - 3600, "plan": {}}))
        self.assertEqual(self.loop_once(busy=True), [])
        self.write("maintenance-status.json", json.dumps({"last_completed": time.time() - DAY - 1, "plan": {}}))
        self.assertTrue(self.loop_once(busy=True)[0].startswith("maintenance backup completed: bridge-"))

    def test_the_web_logins_caches_go_past_their_cap_and_nothing_else_does(self):
        # Repo review E6: proxy/web/profile, the owner's only kept web login, grew to 780 MB in a day.
        from covey.core.web_profile import WEB_CACHE_BYTES, prune_web_caches, web_profile
        profile = web_profile(self.state)
        self.assertEqual(profile, self.state / "proxy" / "web" / "profile")
        kept = ["Default/Cookies", "Default/Local Storage/leveldb/000003.log", "Default/IndexedDB/x.leveldb/000005.ldb",
                "Default/Session Storage/LOG", "Default/Preferences", "Local State"]
        caches = ["Default/Cache/Cache_Data/f_000001", "Default/Code Cache/js/abc", "Default/GPUCache/data_0",
                  "Default/Service Worker/CacheStorage/x/y", "Default/Service Worker/Database/LOG",
                  "GrShaderCache/data_1"]
        for rel in kept + caches:
            self.write(f"proxy/web/profile/{rel}", "x" * 1000)
        self.assertEqual(prune_web_caches(profile), 0)  # Below WEB_CACHE_BYTES: nothing goes.
        self.assertTrue(all((profile / rel).exists() for rel in caches))
        self.assertEqual(prune_web_caches(profile, cap=6000), 6000)
        self.assertEqual([rel for rel in kept if not (profile / rel).exists()], [])
        self.assertEqual([rel for rel in caches if (profile / rel).exists()], [])
        self.assertEqual(sorted(p.name for p in (profile / "Default").iterdir()),
                         ["Cookies", "IndexedDB", "Local Storage", "Preferences", "Session Storage"])
        self.assertEqual(WEB_CACHE_BYTES, 200 * 1024 * 1024)

    def test_the_dry_run_says_when_the_backup_is_due_and_what_the_web_login_holds(self):
        from covey.core.maintenance import dry_run_report
        now = 1_800_000_000.0
        self.write("maintenance-status.json", json.dumps({"last_completed": now - 2 * DAY, "last_backup": now - 3600}))
        self.write("proxy/web/profile/Default/Cache/data", "x" * 2048)
        self.write("proxy/web/profile/Default/IndexedDB/a.ldb", "x" * 4096)
        with mock.patch("covey.core.maintenance.WEB_CACHE_BYTES", 1024):
            report = dry_run_report(self.state, now=now).splitlines()
        when = lambda at: __import__("datetime").datetime.fromtimestamp(at).isoformat(timespec="seconds")
        self.assertEqual(report[2], f"上次备份 {when(now - 3600)}，下次 {when(now - 3600 + DAY)}；有任务运行也照做（只读）。")
        self.assertEqual(report[3], f"上次清理 {when(now - 2 * DAY)}；Bridge 在距上次满一天且没有任务时执行，"
                                    "有任务开始时其余清理顺延。")
        self.assertEqual(report[4], "代答网页端登录 proxy/web/profile：缓存类目录共 2.0 KiB（上限 1.0 KiB，超过，Bridge 在"
                                    "没有 sending 批次、浏览器不在用时删除）：Default/Cache 2.0 KiB；其余（cookie、"
                                    "Local Storage、IndexedDB 等）4.0 KiB 不动。")

    def test_a_browser_on_the_web_login_is_seen(self):
        from covey.core.web_profile import browser_on
        profile = self.state / "proxy" / "web" / "profile"
        cookies = self.write("proxy/web/profile/Default/Cookies", "x")
        # The processes of this user as /proc lists them: this machine's own may be sending a 代答 reply now.
        procs = self.state / "proc"
        self.write("proc/101/cmdline", "bash\0-c\0sleep 30; true # covey_feishu_web.py named in a command\0")
        with mock.patch("covey.core.web_profile.PROC", procs):
            self.assertFalse(browser_on(profile))
            with cookies.open():  # Chromium holds its files open (read from the real /proc).
                self.assertTrue(browser_on(profile))
            self.write("proc/102/cmdline", "/venv/bin/python\0-B\0/r/bin/covey_feishu_web.py\0send\0--home\0/w\0")
            self.assertTrue(browser_on(profile))

    def test_backups_are_bounded_by_count_and_total_size_keeping_the_newest(self):
        from covey.core.backup import old_backups
        folder = self.state / "backups"
        folder.mkdir()
        for n, size in enumerate([5, 5, 5, 50]):  # The newest is the largest.
            (folder / f"bridge-{n + 10}.tar.gz").write_bytes(b"x" * size)
        names = lambda paths: [Path(p).name for p in paths]
        self.assertEqual(names(old_backups(self.state, keep=2, max_bytes=1000)), ["bridge-11.tar.gz", "bridge-10.tar.gz"])
        self.assertEqual(names(old_backups(self.state, keep=7, max_bytes=58)),
                         ["bridge-11.tar.gz", "bridge-10.tar.gz"])
        self.assertEqual(names(old_backups(self.state, keep=7, max_bytes=1)),
                         ["bridge-12.tar.gz", "bridge-11.tar.gz", "bridge-10.tar.gz"])

    def test_waiting_records_with_a_week_of_no_activity_are_stale(self):
        from covey.core.stale import stale_records
        now = 1_800_000_000
        old, recent = "2026-10-01T00:00:00Z", "2027-01-15T08:00:00Z"  # now is 2027-01-15 08:00 UTC
        records = [{"key": "launch", "status": "waiting_workspace", "updated_at": old},
                   {"key": "asked", "status": "waiting_user", "updated_at": old},
                   {"key": "recent-q", "status": "waiting_user", "updated_at": old},
                   {"key": "live", "status": "waiting_user", "updated_at": old},
                   {"key": "running", "status": "running", "updated_at": old},
                   {"key": "done", "status": "continued", "updated_at": old},
                   {"key": "fresh", "status": "waiting_workspace", "updated_at": recent}]
        records.append({"key": "unsure", "status": "waiting_user", "updated_at": old})
        for token, key, status, created in (("q1", "asked", "pending", 1), ("q2", "recent-q", "pending", now - 60),
                                            ("q3", "running", "pending", 1), ("q4", "done", "uncertain", 1),
                                            ("q5", "done", "answered", 1), ("q6", "unsure", "uncertain", 1)):
            self.write(f"questions/{token}.json", json.dumps({"token": token, "job_key": key, "status": status,
                                                              "created_at": created}))
        stale = stale_records(self.state, records, {"live"}, now)
        # An answer whose delivery is unconfirmed is never closed as 未处理, nor the job it answers.
        self.assertEqual((stale["jobs"], stale["questions"]), (["launch", "asked"], ["q1"]))
        self.assertEqual(list(stale["since"]["questions"]), ["q1"])
        self.assertLess(stale["since"]["jobs"]["asked"], now - 7 * DAY)

    def test_a_waiting_message_whose_launch_card_never_arrived_is_stale_after_a_day(self):
        from covey.core.maintenance import dry_run_report
        from covey.core.stale import stale_records
        now = 1_800_000_000
        two_days = "2027-01-13T08:00:00Z"  # now is 2027-01-15 08:00 UTC
        error = {"launch_delivery_error": "2200 Something went wrong"}
        records = [{"key": key, "job_id": n, "status": "waiting_workspace", "topic_id": topic, "chat_id": "c",
                    "updated_at": two_days, "created_at": two_days, **extra}
                   for n, (key, topic, extra) in enumerate((
                       ("lost", "t1", error), ("shown", "t2", {}), ("lost-but-startable", "t3", error),
                       ("startable-elsewhere", "t5", error), ("before-the-field", "t6", {}),
                       ("cut-off-publish", "t7", error), ("failed-then-shown", "t9", {})), 1)]
        # t3 has a launch card that did arrive (a later message's): it waits the full week. t5's is in
        # another chat, so it cannot start t5's message. t6 and t9 only have the form's delivery_failed (an
        # older release, live #1774); t9 also has a card that arrived. t7's publish stopped two days ago.
        for name, topic, chat, status in (("f3", "t3", "c", "ready"), ("f5", "t5", "d", "ready"),
                                          ("f6", "t6", "c", "delivery_failed"), ("f7", "t7", "c", "publishing"),
                                          ("f9a", "t9", "c", "delivery_failed"), ("f9b", "t9", "c", "ready")):
            path = self.write(f"launch-forms/{name}.json",
                              json.dumps({"topic_id": topic, "chat_id": chat, "status": status}))
            os.utime(path, (now - 2 * DAY, now - 2 * DAY))
        stale = stale_records(self.state, records, set(), now)
        picked = ["lost", "startable-elsewhere", "before-the-field", "cut-off-publish"]
        self.assertEqual(stale["jobs"], picked)
        self.assertEqual(stale["undelivered"], picked)
        for record in records:
            self.write(f"jobs/{record['key']}.json", json.dumps(record))
        report = dry_run_report(self.state, now=now)
        self.assertIn("任务 #1 waiting_workspace 话题 t1 2.0 天无动静 启动卡未送达（1 天规则） → ", report)

    def test_any_use_of_the_topic_counts_as_activity(self):
        from covey.core.stale import stale_records
        now = __import__("time").time()
        old = now - 30 * DAY
        records = [{"key": key, "status": status, "topic_id": topic, "updated_at": old, "created_at": old}
                   for key, status, topic in (("held", "waiting_user", "t1"), ("edited", "waiting_workspace", "t2"),
                                              ("steered", "waiting_user", "t3"), ("idle", "waiting_user", "t4"))]
        # Yesterday: a note held in t1, the launch card of t2 edited, a 补充 message in t3.
        for rel, topic, when in (("held-notes/n1.json", "t1", now - DAY), ("launch-forms/f2.json", "t2", now - DAY),
                                 ("interaction-deliveries/d3.json", "t3", now - DAY), ("launch-forms/f4.json", "t4", old)):
            path = self.write(rel, json.dumps({"topic_id": topic, "chat_id": "c", "created_at": old}))
            os.utime(path, (when, when))
        self.assertEqual(stale_records(self.state, records, set(), now)["jobs"], ["idle"])

    def test_an_interrupted_backup_never_looks_complete_and_its_leftovers_go(self):
        from covey.core import backup
        self.write("jobs/one.json", json.dumps({"key": "one", "status": "done"}))
        real = Path.replace

        def stop_at_the_archive(path, target):
            if str(target).endswith(".tar.gz"):
                raise KeyboardInterrupt  # The Bridge stopped mid-backup.
            return real(path, target)

        with mock.patch.object(Path, "replace", stop_at_the_archive), self.assertRaises(KeyboardInterrupt):
            backup.create_backup(self.state)
        folder = self.state / "backups"
        self.assertEqual(sorted(p.suffix for p in folder.iterdir()), [".json", ".json", ".tmp"])
        [left] = folder.glob("*.tmp")
        base = left.name.removesuffix(".tmp")
        now = __import__("time").time()
        # While it may still be in progress it is never removed, but its size counts.
        (folder / "bridge-10.tar.gz").write_bytes(b"x" * 5)
        (folder / "bridge-11.tar.gz").write_bytes(b"x" * 5)
        size = sum(p.stat().st_size for p in folder.glob(base + ".*"))
        self.assertEqual([Path(n).name for n in backup.old_backups(self.state, max_bytes=size + 5, now=now)],
                         ["bridge-10.tar.gz"])
        self.assertEqual(backup.old_backups(self.state, now=now), [])
        later = now + 2 * DAY
        self.assertEqual(backup.old_backups(self.state, now=later), [str(folder / base)])
        plan = maintain(self.state, apply=True, now=later)
        self.assertIn(str(folder / base), plan["remove_backups"])
        self.assertFalse(list(folder.glob(base + ".*")))
        newest = Path(plan["backup"])  # Complete: renamed only once its manifest was written and checked.
        self.assertTrue(verify_backup(newest))

    def test_the_size_cap_keeps_a_diff_whose_upload_is_not_confirmed(self):
        import hashlib
        from covey.core import maintenance_rules
        from covey.feishu.delivery import safe_idempotency_key
        now = __import__("time").time()
        long_key = "om_" + "x" * 60  # Its ledger is named by a digest.
        for key, text, upload in (("uploaded", "+a", "same"), (long_key, "+b", "same"), ("failed", "+c", None),
                                  ("changed", "+d", "other"), ("ancient", "+e", None)):
            diff = self.write(f"job-diffs/{key}/diff.md", text)
            age = 31 if key == "ancient" else 3
            os.utime(diff, (now - age * DAY, now - age * DAY))
            self.write(f"jobs/{key}.json", json.dumps({"key": key, "status": "done", "diff_artifact_path": str(diff)}))
            files = {} if upload is None else {artifact_key(str(diff)): {"sha256": hashlib.sha256(
                (text if upload == "same" else "+old").encode()).hexdigest(), "url": "u"}}
            ledger = safe_idempotency_key(key, fallback="codex-lark")
            self.write(f"artifact-drive/{ledger}.json", json.dumps({"status": "done" if files else "failed",
                                                                   "files": files}))
        with mock.patch.object(maintenance_rules, "DIFF_BYTES", 1):
            removed = maintain(self.state, now=now)["remove_diffs"]
        self.assertEqual(sorted(Path(n).name for n in removed), sorted(["ancient", "uploaded", long_key]))

    def test_lock_files_go_whatever_release_a_live_runner_has(self):
        # Repo review R2: lock files stayed while a runner of a release without the re-check (af89642)
        # ran; 10-28 no live runner was one (scripts/compat_report.py lock-recheck), so that wait is gone.
        from covey.core import maintenance_rules
        old = self.write("releases/af89642/covey/core/locks.py", "def _open_locked(self): pass\n").parents[2]
        self.write("jobs/.locks/old.json.lock", "")
        run = self.write("runs/k/runner.json", json.dumps({"key": "k", "release": str(old)})).parent
        later = __import__("time").time() + 8 * DAY
        with mock.patch.object(maintenance_rules, "runner_alive", lambda path: path == run):
            plan = maintain(self.state, now=later)
        self.assertEqual(([Path(n).name for n in plan["remove_locks"]], "old_release_runners" in plan), (["old.json"], False))

    def test_finished_tasks_process_records_a_month_old_are_gzipped_and_still_read(self):
        """REVIEW2 batch 2: traces/ grew 5-10 MB a day. They are task records, so only compressed."""
        import time
        from covey.core import maintenance, maintenance_rules
        from covey.core.trace_store import load_trace, save_trace, trace_path
        later = time.time() + 31 * DAY
        snapshot = {"steps": {"s": {"status": "done", "detail": "读取文件"}}, "started_at": 1.0}
        for key, status in (("done", "done"), ("busy", "running"), ("asked", "waiting_user"), ("fresh", "done"),
                            ("runner", "cancelled")):
            self.write(f"jobs/{key}.json", json.dumps({"key": key, "job_id": 1, "topic_id": key, "status": status}))
            save_trace(self.state, key, snapshot)
        os.utime(trace_path(self.state, "fresh"), (later - DAY, later - DAY))
        self.write("runs/runner/runner.json", json.dumps({"key": "runner"}))
        alive = lambda run: Path(run).name == "runner"
        with mock.patch.object(maintenance_rules, "runner_alive", side_effect=alive):
            planned = maintain(self.state, now=later)["compress_traces"]
            self.assertEqual(planned, [("done", str(trace_path(self.state, "done")))])
            plan = maintain(self.state, apply=True, idle=lambda: True, now=later)
        self.assertEqual(sorted(p.name for p in (self.state / "traces").iterdir()),
                         ["asked.jsonl", "busy.jsonl", "done.jsonl.gz", "fresh.jsonl", "runner.jsonl"])
        self.assertEqual(load_trace(self.state, {"key": "done"}), load_trace(self.state, {"key": "busy"}))
        self.assertFalse(plan["deferred"])
        # A task that became active again after the plan keeps its plain file.
        save_trace(self.state, "again", snapshot)
        self.write("jobs/again.json", json.dumps({"key": "again", "job_id": 2, "topic_id": "a", "status": "done"}))
        planned = maintain(self.state, now=later)["compress_traces"]
        self.write("jobs/again.json", json.dumps({"key": "again", "job_id": 2, "topic_id": "a", "status": "queued"}))
        maintenance._cleanup(self.state, {**maintain(self.state, now=later), "compress_traces": planned},
                             lambda: True, later)
        self.assertTrue(trace_path(self.state, "again").is_file())

    def test_a_dry_run_lists_what_a_run_would_do_and_writes_nothing(self):
        import contextlib
        import hashlib
        import io
        import sys
        from covey.core import maintenance, stale
        later = __import__("time").time() + 31 * DAY  # When the run happens: everything is a month old.
        old = self.write("topics/h/history.jsonl", '{"role": "user", "content": "a"}\n')
        self.write("topics/t/topic.json", json.dumps({"topic_id": "t", "topic_number": 3}))
        checkpoint = self.write("checkpoints/c.json", "{}")
        self.write("jobs/done.json", json.dumps({"key": "done", "job_id": 1, "topic_id": "u", "status": "done",
                                                 "checkpoint_path": str(checkpoint)}))
        self.write("jobs/asked.json", json.dumps({"key": "asked", "job_id": 2, "topic_id": "t", "chat_id": "c",
                                                  "status": "waiting_user", "card_id": "tc",
                                                  "updated_at": "2026-01-01T00:00:00Z", "created_at": 1}))
        self.write("jobs/.locks/done.json.lock", "")
        self.write("traces/done.jsonl", '{"v": 1, "set": [], "full": true}\n')
        self.write("tmp/cache/file", "x" * 10)
        self.write("runs/ended/runner.log", "log")
        self.write("runs/ended/exit.json", json.dumps({"finished_at": later - 31 * DAY, "status": "finished"}))
        self.write("job-diffs/gone/diff.md", "+x")
        for n in range(8):
            self.write(f"backups/bridge-{n + 10}.tar.gz", "x" * 3)
        for folder in [self.state, *self.state.rglob("*")]:  # Not private yet whatever the umask: a chmod shows.
            if folder.is_dir():
                folder.chmod(0o755)

        def content(path):  # Read without touching its access time, which tmp/ cleanup counts as use.
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOATIME", 0))
            with os.fdopen(fd, "rb") as handle:
                return hashlib.sha256(handle.read()).hexdigest()

        def snapshot():
            rows = {}
            for path in [self.state, *self.state.rglob("*")]:
                info = path.lstat()
                rows[str(path)] = (info.st_mode, info.st_size, info.st_mtime_ns, content(path) if path.is_file() else None)
            return rows

        before = snapshot()
        out = io.StringIO()
        argv = ["covey_maintenance.py", "--state-dir", str(self.state), "--dry-run"]
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(out), \
                mock.patch.object(maintenance.time, "time", return_value=later):
            maintenance.main()
        self.assertEqual(snapshot(), before)  # Not a lock file, backup or status file more.
        report = out.getvalue()
        plan = maintain(self.state, now=later)
        self.assertIn("压缩已结束任务的过程记录（traces/ 转 .jsonl.gz）：1 个", report)
        for rel in ("topics/h/history.jsonl", "checkpoints/c.json", "traces/done.jsonl", "tmp/cache", "runs/ended",
                    "job-diffs/gone", "backups/bridge-10.tar.gz", "backups/bridge-11.tar.gz"):
            self.assertIn(rel, report)
        self.assertNotIn("bridge-12.tar.gz", report)  # 7 kept, counting the run's new backup.
        self.assertIn("删除锁文件：1 个", report)
        self.assertIn("任务 #2 asked waiting_user 话题 t（#3）", report)
        self.assertIn(f"任务卡顶部状态行改为“{stale.STALE_NOTE}”", report)
        self.assertEqual((len(plan["archive"]), plan["stale_jobs"]), (1, ["asked"]))
        self.assertTrue(old.exists())


def listed_entries():
    """The top-level names docs/operations.md's 状态目录 lists, as written there ("bridge.log*", "<网关名>")."""
    text = (REPO / "docs" / "operations.md").read_text(encoding="utf-8")
    block = text.split("### 状态目录", 1)[1].split("```text", 1)[1].split("```", 1)[0]
    names = set()
    for line in block.splitlines():
        found = re.match(r"^[│ ]+[├└]─ (\S+)", line)  # An entry: indented under its group's line.
        if found:
            names.update(item.split("/", 1)[0] for item in found.group(1).split("、"))
    return names


# A state directory, then / "a name": what the code puts right under one (a name kept in a constant is not seen).
STATE_JOIN = re.compile(r'(?:Path\((?:(?:self\.)?(?:ctx|runtime|app)\.|self\.)?state_dir\)|(?:(?:self\.)?(?:ctx|runtime|app)\.'
                        r'|self\.)?\bstate_dir|\bstate)\s*/\s*"([^"/]+)"')
# Names the code joins to a variable named so that are no entry of a state directory: a context's defaults before its
# topic is known (app/harnesses.py BridgeContext); each topic keeps its own under topics/<话题>/.
ELSEWHERE = {"history.jsonl": "a context's default history, before its topic is known (app/harnesses.py)",
             "incoming_media": "a context's default attachments folder, beside that history",
             "model-settings.json": "a context's default model settings (core/model_settings.py); the Bridge's are in "
                                    "model-settings/"}


class BackupListTest(unittest.TestCase):
    """Every entry of a state directory says whether a backup holds it (core/backup.py): the owner's principles,
    knowledge entries, the butler's settings, the term list and the projects were left out of every backup until
    T604 found it, with nothing to say so."""

    def decided(self, name):
        from covey.core import backup
        kept = backup.BACKUP_DIRS | backup.BACKUP_FILES
        return (name in kept or name in backup.NOT_BACKED_UP
                or any(entry.startswith(name + "/") for entry in kept))

    def test_every_entry_of_the_state_directory_is_backed_up_or_says_why_not(self):
        from covey.core import backup
        listed = listed_entries()
        self.assertGreater(len(listed), 60)  # The tree was read.
        self.assertEqual(sorted(name for name in listed if not self.decided(name)), [])
        self.assertEqual([name for name, why in backup.NOT_BACKED_UP.items() if not why.strip()], [])

    def test_the_lists_name_only_what_the_state_directory_lists(self):
        from covey.core import backup
        listed = listed_entries()
        named = {entry.split("/", 1)[0] for entry in backup.BACKUP_DIRS | backup.BACKUP_FILES | set(backup.NOT_BACKED_UP)}
        self.assertEqual(sorted(named - listed), [])
        self.assertEqual(sorted((backup.BACKUP_DIRS | backup.BACKUP_FILES) & set(backup.NOT_BACKED_UP)), [])

    def test_every_name_the_code_puts_under_a_state_directory_is_listed(self):
        listed = listed_entries()
        found = {}
        for path in sorted((REPO / "covey").rglob("*.py")):
            for name in STATE_JOIN.findall(path.read_text(encoding="utf-8")):
                found.setdefault(name, path.relative_to(REPO).as_posix())
        self.assertGreater(len(found), 30)  # The code was read.
        missing = {name: where for name, where in found.items()
                   if name not in ELSEWHERE and not any(fnmatch.fnmatch(name, entry) for entry in listed)}
        self.assertEqual(missing, {}, "name it in docs/operations.md 状态目录 and decide its backup (core/backup.py)")

    def test_a_name_kept_in_a_constant_is_listed_too(self):
        # The search index's file name is a module constant (core/search_index.py DB_FILENAME): the scan of
        # ``state / "name"`` never saw it, so it was in no list (T86 体检第 7 条).
        from covey.core import backup, search_index
        listed = listed_entries()
        for name in (search_index.DB_FILENAME,):
            self.assertTrue(any(fnmatch.fnmatch(name, entry) for entry in listed), name)
            self.assertTrue(self.decided(name) or any(fnmatch.fnmatch(name, entry) for entry in backup.NOT_BACKED_UP), name)

    def test_a_backup_holds_no_key_no_deploy_mirror_and_no_live_database_files(self):
        # T86 体检第 1 条: web/repo/ (the 妙搭 deploy's checkout, node_modules and all: 92% of a backup), the page's key
        # web/web-openapi.key and the record caches' SQLite file, WAL and shared memory, read one after the other, were
        # in every backup; 7 days of backups no longer fitted in BACKUP_BYTES.
        import sqlite3
        from covey.core import backup
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            kept = ["web/inbox.json", "web/launches/op1/a.txt", "subagents/at-op-1.json", "subagents/at-op-1.turns.json",
                    "jobs/k-1.json"]
            left = ["web/repo/app_x/node_modules/react/index.js", "web/repo/app_x/package.json", "web/web-openapi.key",
                    "subagents/runs/at-op-1/history.jsonl", "jobs/.store.sqlite3", "jobs/.store.sqlite3-wal",
                    "jobs/.store.sqlite3-shm", "questions/.store.sqlite3", "knowledge/notes.sqlite3-wal",
                    "knowledge/notes.sqlite3-shm", "proxy/contacts/tls.pem"]
            for name in kept + left:
                (state / name).parent.mkdir(parents=True, exist_ok=True)
                (state / name).write_text("{}", encoding="utf-8")
            # A database in a backed-up directory, its last rows still in the WAL (a writer holds it open).
            for name in ("knowledge/notes.sqlite3-wal", "knowledge/notes.sqlite3-shm"):
                (state / name).unlink()
            writer = sqlite3.connect(state / "knowledge" / "notes.sqlite3")
            self.addCleanup(writer.close)
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("CREATE TABLE notes (text TEXT)")
            writer.executemany("INSERT INTO notes VALUES (?)", [(f"n{i}",) for i in range(50)])
            writer.commit()
            self.assertGreater((state / "knowledge" / "notes.sqlite3-wal").stat().st_size, 0)
            archive = backup.create_backup(state)
            held = set(verify_backup(archive))
            self.assertEqual(sorted(set(kept) - held), [])
            self.assertEqual(sorted(name for name in held if name.startswith("web/repo/") or name.endswith((".key", ".pem"))
                                    or ".store.sqlite3" in name or name.endswith(("-wal", "-shm"))), [])
            restore_backup(archive, state / "restored")
            restored = sqlite3.connect(state / "restored" / "knowledge" / "notes.sqlite3")
            self.addCleanup(restored.close)
            self.assertEqual(restored.execute("SELECT count(*) FROM notes").fetchone()[0], 50)

    def test_bad_database_aborts_backup_without_rotating_the_last_good_copy(self):
        import sqlite3
        from covey.core import backup
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / 'knowledge').mkdir()
            good = backup.back_up(state, keep=1, now=1)
            (state / 'knowledge' / 'notes.sqlite3').write_bytes(b'SQLite format 3\0' + b'X' * 512)
            with self.assertRaises(sqlite3.DatabaseError):
                backup.back_up(state, keep=1, now=2)
            self.assertEqual(list(good.parent.glob('*.tar.gz')), [good])
            self.assertEqual(backup.last_backup(json.loads((state / 'maintenance-status.json').read_text())), 1)

    def test_extensionless_database_and_uri_characters_use_the_committed_wal(self):
        import sqlite3
        from contextlib import closing
        from covey.core import backup
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / 'state'
            (state / 'knowledge').mkdir(parents=True)
            (state / 'knowledge' / 'travel-journal').write_text('note')
            db = state / 'knowledge' / 'notes?#1'
            with closing(sqlite3.connect(db)) as writer:
                writer.execute('PRAGMA journal_mode=WAL')
                writer.execute('CREATE TABLE records(n)')
                writer.execute('INSERT INTO records VALUES (42)')
                writer.commit()
                archive = backup.create_backup(state)
            self.assertEqual(set(backup.verify_backup(archive)), {'knowledge/notes?#1', 'knowledge/travel-journal'})
            restored = Path(folder) / 'restore'
            backup.restore_backup(archive, restored)
            with closing(sqlite3.connect(restored / 'knowledge' / db.name)) as reader:
                self.assertEqual(reader.execute('SELECT n FROM records').fetchall(), [(42,)])

    def test_the_owners_records_go_into_a_backup_and_a_projects_library_files_do_not(self):
        from covey.core import backup
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            kept = ["principles.json", "main-thread.json", "redaction/config.json", "knowledge/owner.jsonl",
                    "knowledge/workspaces/app.jsonl", "projects/abc123def456.json", "projects/abc123def456/memory.json",
                    "projects/abc123def456/library.json", "projects/tidy/state.json", "owner-chat.json",
                    "pinned-topics.json", "status-cards/x.json", "held-notes/y.json", "web/inbox.json", "digest.json"]
            left = ["projects/abc123def456/library/f/report.pdf", "redaction/card-key", "redaction/turns.jsonl",
                    "projects/.locks/abc123def456.lock", "tmp/x", "bridge.log"]
            for name in kept + left:
                (state / name).parent.mkdir(parents=True, exist_ok=True)
                (state / name).write_text("{}", encoding="utf-8")
            held = {path.relative_to(state).as_posix() for path in backup.backup_paths(state) if path.exists()}
            self.assertEqual(sorted(set(kept) - held), [])
            self.assertEqual(sorted(set(left) & held), [])
            archive = backup.create_backup(state)
            restore_backup(archive, state / "restored")
            self.assertEqual((state / "restored" / "principles.json").read_text(encoding="utf-8"), "{}")
