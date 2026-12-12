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
            with mock.patch("covey.core.job_archive.days", return_value=None):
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

    def test_a_job_registered_meanwhile_leaves_only_the_locked_steps(self):
        # T1138: the whole cleanup waited for a moment with no job, which busy days never had (11-25 to 12-01), and
        # runs/ grew to 5,000 directories. Only the steps under LOCK wait now; the rest check each item again.
        import time
        history = self.write("topics/t/history.jsonl", '{"role": "user", "content": "a"}\n')
        stale = time.time() - 8 * DAY
        ended = self.write("runs/old/exit.json", "{}").parent
        recent = self.write("runs/recent/exit.json", "{}").parent
        self.write("runs/recent/inbox/1-aa.json", "{}")  # A message newer than the runner's own files keeps it.
        os.utime(ended / "exit.json", (stale, stale))
        os.utime(recent / "exit.json", (stale, stale))
        plan = maintain(self.state, apply=True, history_bytes=1, idle=lambda: False, close_stale=mock.Mock())
        self.assertTrue(plan["deferred"] and plan["backup"])
        self.assertTrue(history.exists())  # Not archived while a job may append to it.
        self.assertEqual(plan["closed"], [])
        self.assertEqual((ended.exists(), recent.exists()), (False, True))  # Removed whatever runs.
        status = json.loads((self.state / "maintenance-status.json").read_text())
        self.assertTrue(status["last_completed"])  # Today's backup is not repeated every hour.
        self.assertTrue(status["plan"]["deferred"])  # The Bridge tries the locked steps again once no job is registered.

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
        told = self.write("stranger-replies/2026-11-21-ab12", "")  # app/panels/strangers.py: a day's mark.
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

    def test_job_diffs_stay_bounded(self):
        from covey.core import maintenance_rules
        # An older diff.json that repeats its diff text is left as it is (slimming it went after 0.2.0).
        fat = {"files": [{"path": "a.py", "status": "M", "diff_text": "+x" * 100, "additions": 1, "deletions": 0,
                          "inline_text": ""}], "summary": {"file_count": 1}}
        index = self.write("job-diffs/new/diff.json", json.dumps(fat, indent=2))
        self.write("job-diffs/new/diff.md", "+x" * 100)
        gone = self.write("job-diffs/old/diff.md", "+y")
        now = __import__("time").time()
        os.utime(gone, (now - 31 * DAY, now - 31 * DAY))
        plan = maintain(self.state, apply=True, now=now)
        self.assertEqual(plan["remove_diffs"], [str(gone.parent)])
        self.assertNotIn("slim_diffs", plan)
        self.assertFalse(gone.parent.exists())
        self.assertEqual(json.loads(index.read_text()), fat)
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
        self.assertEqual(len(plan["remove_locks"]), 2)  # The ones removed: the held one stays out (T1136).
        self.assertFalse((record.parent / ".locks" / "old.json.lock").exists())
        self.assertFalse(orphan.exists())
        self.assertTrue((held.parent / ".locks" / "held.json.lock").exists())  # Its holder keeps it.
        with shared_file_lock(record):  # Created again on demand.
            self.assertTrue((record.parent / ".locks" / "old.json.lock").exists())

    def test_with_runtime_locks_the_lock_rule_lists_nothing_and_says_why(self):
        """With COVEY_LOCK_ROOT the locks are in that directory: the rule listed the ~17,000 .locks/ files left from
        before every day, removed none (remove_unused_lock) and the log said locks=7607 (T1136). Nothing is listed or
        removed now, and the dry run says why; without it, as before."""
        from covey.core import maintenance, maintenance_rules
        now = __import__("time").time() + 8 * DAY
        self.write("jobs/old.json", json.dumps({"key": "old", "status": "done"}))
        left = [self.write("jobs/.locks/old.json.lock", ""), self.write("cards/.locks/c1.lock", "")]
        self.assertEqual(len(maintain(self.state, now=now)["remove_locks"]), 2)  # Without it: listed, as before.
        with mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(self.state.parent / "runtime")}), \
                mock.patch.object(maintenance_rules, "remove_unused_lock", side_effect=AssertionError("removed")):
            plan = maintain(self.state, now=now)
            self.assertEqual(plan["remove_locks"], [])
            report = maintenance.dry_run_report(self.state, now=now)
            listed = {"remove_locks": [str(self.state / "jobs" / "old.json")]}
            with mock.patch.object(maintenance_rules, "remove_unused_lock", return_value=False):
                maintenance_rules.LOCKS.apply(None, listed)
        self.assertIn("删除锁文件：不扫（开着本机运行锁", report)
        self.assertEqual(listed["remove_locks"], [])  # Planned before it was set: none went, none is said to.
        self.assertTrue(all(path.exists() for path in left))
        self.assertFalse((self.state.parent / "runtime").exists())  # Dry-run scan must not create missing lock root.

    def test_a_runtime_lock_opened_just_before_maintenance_still_excludes_the_next_taker(self):
        """flock leaves a lock file's mtime alone, so a lock taken every minute looks untouched a week after it was
        made. A process that opened it after maintenance looked at /proc, and locks it after the unlink, holds the
        removed file while the next one makes a new file and locks that: both hold the same lock."""
        import fcntl
        import time
        from covey.core import maintenance_rules
        from covey.core.file_lock import open_lock

        runtime_dir = self.state.parent / "runtime-locks"
        runtime_dir.mkdir(mode=0o700)
        record_lock = self.state / "jobs" / ".locks" / "task-7.json.lock"
        with mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(runtime_dir)}):
            waiting = open_lock(record_lock)  # Opened, not locked yet: SharedFileLock._open_locked between the two.
            self.addCleanup(os.close, waiting)
            # Its look at /proc was made before the file was opened.
            with mock.patch.object(maintenance_rules, "paths_in_use", return_value=set()):
                maintain(self.state, apply=True, now=time.time() + 10 * DAY)
            fcntl.flock(waiting, fcntl.LOCK_EX | fcntl.LOCK_NB)
            next_taker = open_lock(record_lock)
            self.addCleanup(os.close, next_taker)
            with self.assertRaises(BlockingIOError):
                fcntl.flock(next_taker, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_the_plan_after_apply_names_only_the_lock_files_removed(self):
        """The log's locks= and maintenance-status.json said how many were planned, held ones too (T1136)."""
        from covey.core import maintenance_rules
        plan = {"remove_locks": ["/s/jobs/a.json", "/s/jobs/b.json", "/s/cards/c"]}
        with mock.patch.object(maintenance_rules, "remove_unused_lock", side_effect=[True, False, True]) as remove:
            maintenance_rules.LOCKS.apply(None, plan)
        self.assertEqual(remove.call_count, 3)
        self.assertEqual(plan["remove_locks"], ["/s/jobs/a.json", "/s/cards/c"])

    def test_lock_files_of_cards_go_unless_held(self):
        # Repo review E4: cards/ holds only card lock files, one per card written; none stays once unheld.
        from covey.core import locks
        self.addCleanup(locks.configure_card_locks, locks.configure_card_locks(self.state))
        with locks.resource_lock("card", "c1"):
            pass
        with locks.resource_lock("card", "c2"):
            plan = maintain(self.state, apply=True)
        folder = self.state / "cards" / ".locks"
        self.assertEqual(sorted(Path(name).name for name in plan["remove_locks"]), ["c1"])  # Removed ones only.
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["c2.lock"])  # Its holder keeps it.

    def test_saved_results_lock_files_go_with_their_jobs_index(self):
        # T769: a job's saved results have a lock of their own beside its index, one file a job; it goes a week
        # after the index last changed, unless held, as a record's would.
        from covey.core.locks import shared_file_lock
        now = __import__("time").time() + 8 * DAY
        old = self.write("verified-results/index-" + "a" * 64 + ".json", "{}")
        fresh = self.write("verified-results/index-" + "b" * 64 + ".json", "{}")
        for index in (old, fresh):
            with shared_file_lock(index):
                pass
        os.utime(fresh, (now, now))
        maintain(self.state, apply=True, now=now)
        self.assertEqual(sorted(p.name for p in (self.state / "verified-results" / ".locks").iterdir()),
                         [fresh.name + ".lock"])

    def test_inbound_messages_lock_files_are_reclaimed_unless_held(self):
        from covey.core import maintenance_rules
        from covey.core.locks import shared_file_lock

        self.assertIn("inbound-messages", maintenance_rules.LOCK_DIRS)
        now = __import__("time").time() + 8 * DAY
        old = self.write("inbound-messages/old_hash", "{}")
        fresh = self.write("inbound-messages/fresh_hash", "{}")
        held = self.write("inbound-messages/held_hash", "{}")
        for marker in (old, fresh, held):
            with shared_file_lock(marker):
                pass
        orphan = self.write("inbound-messages/.locks/gone_hash.lock", "")
        os.utime(fresh, (now, now))
        with shared_file_lock(held):
            plan = maintain(self.state, apply=True, now=now)
        self.assertEqual(sorted(Path(name).name for name in plan["remove_locks"]), ["gone_hash", "old_hash"])
        self.assertFalse((self.state / "inbound-messages" / ".locks" / "old_hash.lock").exists())
        self.assertFalse(orphan.exists())
        self.assertEqual(sorted(p.name for p in (self.state / "inbound-messages" / ".locks").iterdir()),
                         ["fresh_hash.lock", "held_hash.lock"])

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

    def test_the_daily_backup_and_cleanup_run_while_jobs_run_and_the_locked_steps_wait_for_none(self):
        # Repo review E6: maintenance waited for no job, backups included; #1051's 6 hours and the like left
        # 10-26 without one. The backup only reads. T1138: so does the cleanup's every step outside LOCK.
        import time
        history = self.write("topics/t/history.jsonl", '{"role": "user", "content": "a"}\n')
        os.utime(history, (time.time() - 31 * DAY, time.time() - 31 * DAY))  # Due for its archive.
        ended = self.write("runs/old/exit.json", "{}").parent
        os.utime(ended / "exit.json", (time.time() - 8 * DAY, time.time() - 8 * DAY))
        before = time.time()
        prune = mock.Mock()
        logs = self.loop_once(busy=True, prune_web=prune)
        prune.assert_called_once_with()  # The web login's caches are looked at each pass, jobs or not.
        [backup] = list((self.state / "backups").glob("*.tar.gz"))
        verify_backup(backup)
        self.assertEqual(logs[0], "maintenance backup/cleanup completed; jobs are running, the history archives and "
                                  "checkpoint compressions wait until none is")
        self.assertTrue(logs[1].startswith("maintenance removed ") and " runs=1 " in logs[1])
        self.assertGreaterEqual(self.status()["last_backup"], before)
        self.assertGreaterEqual(self.status()["last_completed"], before)
        self.assertTrue(history.exists())  # Not archived while a job may append to it.
        self.assertFalse(ended.exists())  # Not kept waiting for a day with no job.
        # Busy again within the day: nothing more.
        self.assertEqual(self.loop_once(busy=True), [])
        # Idle: the locked steps left, without a second backup today.
        logs = self.loop_once(busy=False)
        self.assertEqual(logs[0], "maintenance cleanup completed (today's backup was made already)")
        self.assertEqual(len(list((self.state / "backups").glob("*.tar.gz"))), 1)
        self.assertFalse(history.exists())
        status = self.status()
        self.assertGreaterEqual(status["last_completed"], status["last_backup"])
        self.assertIsNone(status["plan"]["backup"])
        self.assertFalse(status["plan"]["deferred"])
        # Idle again within the day: nothing is left, nothing runs.
        self.assertEqual(self.loop_once(busy=False), [])
        # A day later, idle: both again in one run, as before.
        later = status["last_completed"] + DAY + 1
        with mock.patch("covey.core.maintenance.time.time", return_value=later):
            logs = self.loop_once(busy=False)
        self.assertEqual(logs[0], "maintenance backup/cleanup completed")
        self.assertEqual((self.status()["last_backup"], self.status()["last_completed"]), (later, later))

    def test_an_older_status_without_a_backup_time_counts_its_maintenance_as_the_backup(self):
        import time
        self.write("maintenance-status.json", json.dumps({"last_completed": time.time() - 3600, "plan": {}}))
        self.assertEqual(self.loop_once(busy=True), [])
        self.write("maintenance-status.json", json.dumps({"last_completed": time.time() - DAY - 1, "plan": {}}))
        self.assertEqual(self.loop_once(busy=True)[0], "maintenance backup/cleanup completed")
        self.assertEqual(len(list((self.state / "backups").glob("bridge-*.tar.gz"))), 1)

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
        self.assertEqual(report[3], f"上次清理 {when(now - 2 * DAY)}；Bridge 在距上次满一天时执行，有任务也做；"
                                    "只有历史归档和检查点压缩等没有任务时再做（每小时看一次）。")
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
        records.append({"key": "unsure-fresh", "status": "waiting_user", "updated_at": old})
        records.append({"key": "unsure-old", "status": "waiting_user", "updated_at": old})
        for token, key, status, created in (("q1", "asked", "pending", 1), ("q2", "recent-q", "pending", now - 60),
                                            ("q3", "running", "pending", 1), ("q4", "done", "uncertain", 1),
                                            ("q5", "done", "answered", 1), ("q6", "unsure-fresh", "uncertain", now - 60),
                                            ("q7", "unsure-old", "uncertain", 1)):
            self.write(f"questions/{token}.json", json.dumps({"token": token, "job_key": key, "status": status,
                                                              "created_at": created}))
        stale = stale_records(self.state, records, {"live"}, now)
        # Fresh uncertain answers protect their waiting job; abandoned uncertain questions past STALE_DAYS are surfaced too.
        self.assertEqual((stale["jobs"], sorted(stale["questions"])),
                         (["launch", "asked", "unsure-old"], ["q1", "q4", "q7"]))
        self.assertEqual(sorted(stale["since"]["questions"]), ["q1", "q4", "q7"])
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
        self.write("job-diffs/gone/diff.md", "+x")
        for n in range(8):
            self.write(f"backups/bridge-{n + 10}.tar.gz", "x" * 3)
        for folder in [self.state, *self.state.rglob("*")]:  # Not private yet whatever the umask: a chmod shows.
            if folder.is_dir():
                folder.chmod(0o755)

        def content(path):  # Read without touching its access time, which tmp/ cleanup counts as use.
            fd = os.open(path, os.O_RDONLY | os.O_NOATIME)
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

    def test_runs_with_running_bg_command_are_skipped_in_select_and_apply(self):
        import time
        from covey.core import bg, maintenance_rules

        stale = time.time() - 8 * DAY
        active_run = self.write("runs/with_bg/exit.json", "{}").parent
        ended_bg_run = self.write("runs/ended_bg/exit.json", "{}").parent
        plain_run = self.write("runs/plain_old/exit.json", "{}").parent
        for folder in (active_run, ended_bg_run, plain_run):
            os.utime(folder / "exit.json", (stale, stale))
            os.utime(folder, (stale, stale))

        running_item = bg.BgCommand(
            id="bg-aaa111",
            kind=bg.KIND_MANAGED,
            label="train",
            command=("python3", "train.py"),
            command_text="python3 train.py",
            cwd="/tmp",
            log_path=str(active_run / "bg" / "bg-aaa111" / "out.log"),
            task_dir=str(active_run),
            pid=99991,
            start_ticks="1234",
            boot_id="boot-1",
            pgid=99992,
            started_at=stale,
            state=bg.STATE_RUNNING,
        )
        ended_item = bg.BgCommand(
            id="bg-bbb222",
            kind=bg.KIND_MANAGED,
            label="done-job",
            command=("python3", "eval.py"),
            command_text="python3 eval.py",
            cwd="/tmp",
            log_path=str(ended_bg_run / "bg" / "bg-bbb222" / "out.log"),
            task_dir=str(ended_bg_run),
            pid=99993,
            start_ticks="1235",
            boot_id="boot-1",
            pgid=99994,
            started_at=stale,
            state=bg.STATE_EXITED,
            rc=0,
            ended_at=stale + 10,
            end_reason=bg.END_OK,
        )
        bg.change_topic_record(
            self.state,
            "topic_bg",
            lambda _cur: bg.TopicBgRecord(topic_id="topic_bg", chat_id="oc_owner", items=(running_item, ended_item)),
        )

        plan = maintain(self.state)
        self.assertNotIn(str(active_run), plan["remove_runs"])
        self.assertIn(str(ended_bg_run), plan["remove_runs"])
        self.assertIn(str(plain_run), plan["remove_runs"])

        # apply() also re-checks bg records even if an older plan still lists active_run.
        run_obj = maintenance_rules.Run(self.state, time.time(), 30)
        maintenance_rules.RUNS_DIRS.apply(
            run_obj,
            {"remove_runs": [str(active_run), str(ended_bg_run), str(plain_run)]},
        )
        self.assertTrue(active_run.exists())
        self.assertFalse(ended_bg_run.exists())
        self.assertFalse(plain_run.exists())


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

    def test_the_owners_records_go_into_a_backup_and_a_projects_library_files_do_not(self):
        from covey.core import backup
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            kept = ["principles.json", "main-thread.json", "knowledge/owner.jsonl",
                    "knowledge/workspaces/app.jsonl", "projects/abc123def456.json", "projects/abc123def456/memory.json",
                    "projects/abc123def456/library.json", "projects/tidy/state.json", "owner-chat.json",
                    "pinned-topics.json", "topic-pins.json", "status-cards/x.json", "held-notes/y.json", "web/inbox.json", "digest.json",
                    "memory/global.json", "memory/review.json", "memory/log.jsonl", "memory/codes.json",
                    "projects/abc123def456/memory-v2.json", "projects/abc123def456/decisions.jsonl",
                    "topics/t1/memory-v2.json", "topics/t1/decisions.jsonl", "repos.json", "home.json"]
            left = ["projects/abc123def456/library/f/report.pdf", "redaction/config.json", "redaction/card-key",
                    "redaction/turns.jsonl", "claude-upstream.json",
                    "projects/.locks/abc123def456.lock", "tmp/x", "bridge.log", "repos.md", "memory/.locks/global.json.lock"]
            for name in kept + left:
                (state / name).parent.mkdir(parents=True, exist_ok=True)
                (state / name).write_text("{}", encoding="utf-8")
            held = {path.relative_to(state).as_posix() for path in backup.backup_paths(state) if path.exists()}
            self.assertEqual(sorted(set(kept) - held), [])
            self.assertEqual(sorted(set(left) & held), [])
            archive = backup.create_backup(state)
            restore_backup(archive, state / "restored")
            self.assertEqual((state / "restored" / "principles.json").read_text(encoding="utf-8"), "{}")


class StorageGuardAndExtendedMaintenanceTest(unittest.TestCase):
    """COVEY_WORKTREE_ROOT, COVEY_TMPDIR and automatic cleanup of idle worktrees, releases and deploy-runs."""

    def _init_repo(self, repo: Path) -> None:
        import subprocess
        repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
        (repo / "a.txt").write_text("hello\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
        subprocess.run(["git", "-C", str(repo), "branch", "-M", "main"], check=True)

    def _stamp_job(self, state: Path, key: str, tid: str, *, status: str = "done",
                   updated_at: str = "2026-10-01T00:00:00Z") -> None:
        (state / "topics" / tid).mkdir(parents=True, exist_ok=True)
        write_job(state, key, job_id=1, topic_id=tid, status=status)
        jf = state / "jobs" / f"{key}.json"
        data = json.loads(jf.read_text(encoding="utf-8"))
        data["updated_at"] = updated_at
        jf.write_text(json.dumps(data), encoding="utf-8")

    def test_worktree_root_and_tmpdir_default_and_override_behavior(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from covey.core import env as cenv, home, paths, topic_repos, workspaces

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data = root / "data"
            state = data / "state"
            home_dir = root / "home"
            home_dir.mkdir(parents=True)
            ctx = SimpleNamespace(device="", default_workdir=str(home_dir), workdir=str(home_dir),
                                  topic_id="abcdef01", state_dir=state)
            # Unset: identical to default data_home/worktrees, state/tmp, and home.env leaves TMPDIR unset.
            with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(data)}, clear=True):
                self.assertEqual(paths.worktree_root(), data / "worktrees")
                self.assertEqual(workspaces.worktree_root(), data / "worktrees")
                self.assertEqual(topic_repos.topic_worktrees(954, "abcdef012345"),
                                 data / "worktrees" / "T954-abcdef01")
                self.assertEqual(topic_repos.read_worktrees(), data / "worktrees" / "_read")
                self.assertEqual(paths.tmpdir(state), state / "tmp")
                default_env = home.env(ctx)
                self.assertEqual(default_env["GIT_PAGER"], "cat")
                for var in ("TMPDIR", "TMP", "TEMP"):
                    self.assertNotIn(var, default_env)

            # Set via COVEY_* overrides all worktree and tmpdir callers, including home.env().
            wt_override = root / "ext-worktrees"
            tmp_override = root / "ext-tmp"
            with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(data),
                                              "COVEY_WORKTREE_ROOT": str(wt_override),
                                              "COVEY_TMPDIR": str(tmp_override)}, clear=True):
                self.assertEqual(paths.worktree_root(), wt_override)
                self.assertEqual(workspaces.worktree_root(), wt_override)
                self.assertEqual(topic_repos.topic_worktrees(954, "abcdef012345"), wt_override / "T954-abcdef01")
                self.assertEqual(topic_repos.read_worktrees(), wt_override / "_read")
                self.assertEqual(paths.tmpdir(state), tmp_override)
                env_out = home.env(ctx)
                self.assertEqual(env_out["GIT_PAGER"], "cat")
                self.assertEqual(env_out["TMPDIR"], str(tmp_override))
                self.assertEqual(env_out["TMP"], str(tmp_override))
                self.assertEqual(env_out["TEMP"], str(tmp_override))
                self.assertTrue(tmp_override.is_dir())
                # Device turns never receive hub paths or TMPDIR.
                device_ctx = SimpleNamespace(device="gpu1", default_workdir=str(home_dir), workdir=str(home_dir),
                                             topic_id="abcdef01", state_dir=state)
                self.assertEqual(home.env(device_ctx), {})

            # Canonical LARK_BRIDGE_* spelling works without deprecation warning (BORN_NEW).
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, {"LARK_BRIDGE_WORKTREE_ROOT": str(wt_override),
                                              "LARK_BRIDGE_TMPDIR": str(tmp_override)}, clear=True), \
                    contextlib.redirect_stderr(stderr):
                self.assertEqual(paths.worktree_root(), wt_override)
                self.assertEqual(paths.tmpdir(state), tmp_override)
            self.assertEqual(stderr.getvalue(), "")
            self.assertIn("WORKTREE_ROOT", cenv.BORN_NEW)
            self.assertIn("TMPDIR", cenv.BORN_NEW)

            # Uncreatable COVEY_TMPDIR leaves home.env() usable without setting TMPDIR.
            blocking_file = root / "not-a-dir"
            blocking_file.write_text("x", encoding="utf-8")
            with mock.patch.dict(os.environ, {"COVEY_TMPDIR": str(blocking_file / "sub")}, clear=True):
                fallback_env = home.env(ctx)
                for var in ("TMPDIR", "TMP", "TEMP"):
                    self.assertNotIn(var, fallback_env)

    def test_manager_start_uses_covey_tmpdir_from_manifest(self):
        from covey.service.manager import Manager, persistable, runtime_environment

        self.assertTrue(persistable("COVEY_WORKTREE_ROOT"))
        self.assertTrue(persistable("COVEY_TMPDIR"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            svc_root = root / "bridge-services"
            state = root / "state"
            custom_tmp = root / "local-cache" / "covey-tmp"
            persisted = runtime_environment({"COVEY_TMPDIR": str(custom_tmp),
                                             "COVEY_WORKTREE_ROOT": str(root / "wt")})
            self.assertEqual(persisted["LARK_BRIDGE_TMPDIR"], str(custom_tmp))
            self.assertEqual(persisted["LARK_BRIDGE_WORKTREE_ROOT"], str(root / "wt"))

            seen_env = {}

            class FakeChild:
                pid = os.getpid()

            def fake_popen(cmd, **kwargs):
                seen_env.update(kwargs["env"])
                return FakeChild()

            mgr = Manager(svc_root)
            manifest = {
                "id": "svc-1",
                "generation": 1,
                "state_dir": str(state),
                "workdir": str(root),
                "log": str(state / "bridge-console.log"),
                "command": ["python3", "-B", "/rel/bin/covey_bridge.py"],
                "environment": persisted,
            }
            with mock.patch("covey.service.manager.subprocess.Popen", side_effect=fake_popen), \
                    mock.patch("covey.service.manager.process_identity", return_value={"pid": 1, "start_ticks": "1", "boot_id": "b"}):
                mgr._start(manifest, "svc-1", svc_root / "status" / "svc-1.json", {}, 100.0)
            self.assertEqual(seen_env["TMPDIR"], str(custom_tmp))
            self.assertEqual(seen_env["TMP"], str(custom_tmp))
            self.assertEqual(seen_env["TEMP"], str(custom_tmp))
            self.assertTrue(custom_tmp.is_dir())

    def test_releases_protects_live_boot_manifest_lock_and_recent_rollbacks(self):
        import time
        from covey.core import maintenance_rules
        from covey.core.state import DAY

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data = root / "covey-data"
            # Nested state layout (e.g. <data>/claude-console/state) must still find <data>/releases.
            state = data / "claude-console" / "state"
            (state / "jobs").mkdir(parents=True)
            svc = data / "bridge-services"
            (svc / "services").mkdir(parents=True)
            fake_home = root / "home"
            boot_cfg = fake_home / ".config" / "lark-bridge-service" / "boot.json"
            boot_cfg.parent.mkdir(parents=True)
            boot_cfg.write_text(json.dumps({
                "enabled": True,
                "root": str(svc),
                "command": ["/usr/bin/python3", "-B", str(data / "releases" / "rel-boot" / "bin" / "covey_service.py")],
            }), encoding="utf-8")
            alt_boot = root / "custom-boot.json"
            alt_boot.write_text(json.dumps({
                "enabled": True,
                "command": ["/usr/bin/python3", "-B", str(data / "releases" / "rel-receipt" / "bin" / "covey_service.py")],
            }), encoding="utf-8")
            (svc / "boot-installation.json").write_text(json.dumps({"config": str(alt_boot)}), encoding="utf-8")
            (svc / "services" / "bot.json").write_text(json.dumps({
                "command": ["/usr/bin/python3", "-B", str(data / "releases" / "rel-manifest" / "bin" / "covey_bridge.py")],
            }), encoding="utf-8")
            (svc / "deploy.lock").write_text(json.dumps({"release_id": "rel-deploying"}), encoding="utf-8")
            (data / "install.json").write_text(json.dumps({"repo": str(data / "releases" / "rel-live")}), encoding="utf-8")

            releases = data / "releases"
            releases.mkdir()
            names = ("rel-old-1", "rel-old-2", "rel-boot", "rel-receipt", "rel-manifest", "rel-deploying",
                     "rel-keep-1", "rel-keep-2", "rel-live")
            for idx, name in enumerate(names):
                d = releases / name
                d.mkdir()
                (d / "marker.txt").write_text(name, encoding="utf-8")
                os.utime(d, (1000 + idx * 100, 1000 + idx * 100))
            later = time.time() + 15 * DAY
            fresh_rel = releases / "rel-just-built"
            fresh_rel.mkdir()
            os.utime(fresh_rel, (later - 60, later - 60))

            with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(data)}), \
                    mock.patch("pathlib.Path.home", return_value=fake_home):
                plan = maintain(state, apply=True, backup=False, now=later)

            self.assertEqual(sorted(Path(p).name for p in plan["remove_releases"]), ["rel-old-1", "rel-old-2"])
            self.assertFalse((releases / "rel-old-1").exists())
            self.assertFalse((releases / "rel-old-2").exists())
            for kept in ("rel-live", "rel-boot", "rel-receipt", "rel-manifest", "rel-deploying",
                         "rel-keep-1", "rel-keep-2", "rel-just-built"):
                self.assertTrue((releases / kept).is_dir(), f"{kept} must be protected")

            # Apply re-checks boot.json even if an older plan listed a release that boot.json now references.
            rel_extra = releases / "rel-switch-boot"
            rel_extra.mkdir()
            os.utime(rel_extra, (500, 500))
            boot_cfg.write_text(json.dumps({
                "enabled": True,
                "root": str(svc),
                "command": ["/usr/bin/python3", "-B", str(rel_extra / "bin" / "covey_service.py")],
            }), encoding="utf-8")
            stale_plan = {"remove_releases": [str(rel_extra)]}
            with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(data)}), \
                    mock.patch("pathlib.Path.home", return_value=fake_home):
                maintenance_rules.RELEASES.apply(maintenance_rules.Run(state, later, 30), stale_plan)
            self.assertTrue(rel_extra.is_dir())
            self.assertEqual(stale_plan["remove_releases"], [])

            # Without any anchored live release in releases/, Releases refuses to delete anything.
            unanchored = root / "unanchored-data"
            unanchored_state = unanchored / "state"
            (unanchored_state / "jobs").mkdir(parents=True)
            unanchored_releases = unanchored / "releases"
            unanchored_releases.mkdir()
            for idx, name in enumerate(("r1", "r2", "r3", "r4")):
                d = unanchored_releases / name
                d.mkdir()
                os.utime(d, (1000 + idx * 100, 1000 + idx * 100))
            with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(unanchored)}), \
                    mock.patch("pathlib.Path.home", return_value=fake_home):
                safe_plan = maintain(unanchored_state, apply=True, backup=False, now=later)
            self.assertEqual(safe_plan["remove_releases"], [])
            for name in ("r1", "r2", "r3", "r4"):
                self.assertTrue((unanchored_releases / name).is_dir())

    def test_deploy_runs_and_extra_tmpdir_maintenance(self):
        import time
        from covey.core import maintenance_rules
        from covey.core.state import DAY

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp).resolve()
            state = data / "state"
            (state / "jobs").mkdir(parents=True)
            svc = data / "bridge-services"
            svc.mkdir()
            deploy_runs = data / "deploy-runs"
            deploy_runs.mkdir()

            old_deploy = deploy_runs / "20261101-old"
            locked_deploy = deploy_runs / "20261102-locked"
            open_deploy = deploy_runs / "20261103-open"
            fresh_deploy = deploy_runs / "20261207-fresh"
            for folder in (old_deploy, locked_deploy, open_deploy, fresh_deploy):
                folder.mkdir()
                (folder / "log.txt").write_text(folder.name, encoding="utf-8")
                os.utime(folder / "log.txt", (1, 1))
                os.utime(folder, (1, 1))

            later = time.time() + 15 * DAY
            os.utime(fresh_deploy / "log.txt", (later, later))
            os.utime(fresh_deploy, (later, later))
            (svc / "deploy.lock").write_text(json.dumps({"run_dir": str(locked_deploy)}), encoding="utf-8")

            extra_tmp = data / "local-tmp"
            extra_tmp.mkdir()
            stale_cache = extra_tmp / "node-compile-cache"
            stale_cache.mkdir()
            (stale_cache / "a").write_text("x", encoding="utf-8")

            with (open_deploy / "log.txt").open("r", encoding="utf-8"), \
                    mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(data), "COVEY_TMPDIR": str(extra_tmp)}):
                plan = maintain(state, apply=True, backup=False, now=later)

            self.assertEqual([Path(p).name for p in plan["remove_deploy_runs"]], ["20261101-old"])
            self.assertFalse(old_deploy.exists())
            self.assertTrue(locked_deploy.is_dir())
            self.assertTrue(open_deploy.is_dir())
            self.assertTrue(fresh_deploy.is_dir())
            self.assertFalse(stale_cache.exists())

            # apply() also re-checks deploy.lock even when a stale plan listed the locked run dir.
            stale_plan = {"remove_deploy_runs": [str(locked_deploy)]}
            with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(data)}):
                maintenance_rules.DEPLOY_RUNS.apply(maintenance_rules.Run(state, later, 30), stale_plan)
            self.assertTrue(locked_deploy.is_dir())
            self.assertEqual(stale_plan["remove_deploy_runs"], [])

            # Shared system roots (like /tmp) are never scanned by Temporary even if misconfigured.
            with mock.patch.dict(os.environ, {"COVEY_TMPDIR": "/tmp"}):
                tmp_plan = maintain(state, apply=False, backup=False, now=later)
            self.assertFalse(any(Path(p).parent == Path("/tmp").resolve() for p in tmp_plan["remove_temporary"]))

    # The guards are what this checks, not git's speed: under a full parallel run on a loaded machine one git check
    # took over the rule's 5 seconds, its worktree was kept as the rule intends, and the test failed.
    @mock.patch("covey.core.maintenance_rules._WORKTREE_GIT_TIMEOUT", 120)
    def test_worktrees_maintenance_guards_active_dirty_unmerged_locked_and_revisit(self):
        import subprocess
        import time
        from covey.core import bg, maintenance_rules

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / "state"
            wt_root = root / "worktrees"
            repo = root / "repo"
            self._init_repo(repo)

            clean_id = "11111111aaaa"
            old_layout_id = "22222222bbbb"
            dirty_id = "33333333cccc"
            unmerged_id = "44444444dddd"
            running_id = "55555555eeee"
            recent_id = "66666666ffff"
            locked_id = "777777770000"
            revisit_id = "888888881111"
            bg_id = "999999992222"

            # clean_id uses a 3-day-old hot record; old_layout_id uses a >30-day record that ArchiveJobs archives
            # before Worktrees.apply() runs, verifying both hot and archived ended topics are reclaimed cleanly.
            three_days_ago = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3 * 86400))
            self._stamp_job(state, f"job-{clean_id}", clean_id, status="done", updated_at=three_days_ago)
            for tid in (old_layout_id, dirty_id, unmerged_id, locked_id, revisit_id, bg_id):
                self._stamp_job(state, f"job-{tid}", tid, status="done", updated_at="2026-10-01T00:00:00Z")
            self._stamp_job(state, f"job-{running_id}", running_id, status="running", updated_at="2026-10-01T00:00:00Z")
            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self._stamp_job(state, f"job-{recent_id}", recent_id, status="done", updated_at=now_iso)

            # Pending revisit and active bg command keep otherwise ended topics' worktrees.
            (state / "revisits").mkdir(parents=True)
            (state / "revisits" / f"{revisit_id}.json").write_text(
                json.dumps({"topic_id": revisit_id, "state": "pending"}), encoding="utf-8")
            bg.change_topic_record(
                state, bg_id,
                lambda _cur: bg.TopicBgRecord(
                    topic_id=bg_id, chat_id="oc_owner",
                    items=(bg.BgCommand(
                        id="bg-dead01", kind=bg.KIND_MANAGED, label="eval", command=("python3", "eval.py"),
                        command_text="python3 eval.py", cwd=str(root), log_path=str(root / "out.log"),
                        task_dir=str(state / "runs" / "r1"), pid=99991, start_ticks="1", boot_id="b",
                        pgid=99991, started_at=1.0, state=bg.STATE_RUNNING,
                    ),),
                ),
            )

            clean_wt = wt_root / f"T101-{clean_id[:8]}" / "repo"
            old_wt = wt_root / f"repo-20261001-{old_layout_id[:8]}"
            dirty_wt = wt_root / f"T103-{dirty_id[:8]}" / "repo"
            unmerged_wt = wt_root / f"T104-{unmerged_id[:8]}" / "repo"
            running_wt = wt_root / f"T105-{running_id[:8]}" / "repo"
            recent_wt = wt_root / f"T106-{recent_id[:8]}" / "repo"
            locked_wt = wt_root / f"T107-{locked_id[:8]}" / "repo"
            revisit_wt = wt_root / f"T108-{revisit_id[:8]}" / "repo"
            bg_wt = wt_root / f"T109-{bg_id[:8]}" / "repo"
            read_wt = wt_root / "_read" / "repo" / "abcdef123456"

            for idx, wt in enumerate((clean_wt, old_wt, dirty_wt, unmerged_wt, running_wt, recent_wt,
                                      locked_wt, revisit_wt, bg_wt), start=1):
                wt.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", f"topic/t{idx}", str(wt)],
                               check=True)
            read_wt.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(read_wt), "HEAD"],
                           check=True)

            # Dirty uncommitted file.
            (dirty_wt / "uncommitted.txt").write_text("keep me", encoding="utf-8")
            # Clean working tree but unmerged commit ahead of main.
            (unmerged_wt / "feature.txt").write_text("not merged yet\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(unmerged_wt), "add", "feature.txt"], check=True)
            subprocess.run(["git", "-C", str(unmerged_wt), "commit", "-q", "-m", "unmerged work"], check=True)
            # Locked worktree.
            subprocess.run(["git", "-C", str(repo), "worktree", "lock", str(locked_wt)], check=True)

            with mock.patch.dict(os.environ, {"COVEY_WORKTREE_ROOT": str(wt_root)}):
                plan = maintain(state, apply=True, backup=False)

            self.assertEqual(sorted(Path(p).resolve() for p in plan["remove_worktrees"]),
                             sorted([clean_wt.resolve(), old_wt.resolve()]))
            self.assertFalse(clean_wt.exists())
            self.assertFalse(clean_wt.parent.exists())
            self.assertFalse(old_wt.exists())
            for kept in (dirty_wt, unmerged_wt, running_wt, recent_wt, locked_wt, revisit_wt, bg_wt, read_wt):
                self.assertTrue(kept.is_dir(), f"{kept.name} must not be removed")

            # Once unmerged commit IS merged into main, apply() removes it; if topic restarts first, apply() skips it.
            subprocess.run(["git", "-C", str(repo), "merge", "-q", "--ff-only", "topic/t4"], check=True)
            with mock.patch.dict(os.environ, {"COVEY_WORKTREE_ROOT": str(wt_root)}):
                preview = maintain(state, apply=False, backup=False)
            self.assertEqual([Path(p).resolve() for p in preview["remove_worktrees"]], [unmerged_wt.resolve()])
            # Topic gets a new running job before apply(): apply() must abort removal.
            self._stamp_job(state, f"job-{unmerged_id}-2", unmerged_id, status="running", updated_at=now_iso)
            with mock.patch.dict(os.environ, {"COVEY_WORKTREE_ROOT": str(wt_root)}):
                maintenance_rules.WORKTREES.apply(maintenance_rules.Run(state, time.time(), 30), preview)
            self.assertTrue(unmerged_wt.is_dir())
            self.assertEqual(preview["remove_worktrees"], [])
