"""Tests for Bridge 长命令 (covey bg): claiming, 2 s /proc monitor, 3 s batched wake-ups, stop policy and APIs."""
from __future__ import annotations

import dataclasses
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO
from support.processes import leftover_check
from support.world import UnifiedCase

from covey.app.butler import butler_relay, relay_targets
from covey.app.panels import bg_commands
from covey.app.questions import provenance
from covey.app.turns import detached, worker
from covey.core import bg, bg_cli, message_ref, procfs, projects, revisits as revisit_records, topic_first, turn_source
from covey.core.board_read import ended_at
from covey.core.harness import JobCancelled
from covey.core.jobs import find_job_record, job_key, upsert_job_record
from covey.core.process import process_identity
from covey.core.run_dir import HANDOFF, run_dir
from covey.core.state import write_json
from covey.core.topic_seen import read_seen, record_reads
from covey.core.topics import set_topic_project, topic_file

setUpModule, tearDownModule = leftover_check(timeout=5)
BIN_BG = REPO / "bin" / "covey_bg.py"


def _spawn_managed_bg(state: Path, task_dir: Path, topic_id: str, chat_id: str,
                      argv: list[str], *, label: str = "job", bg_id: str | None = None) -> bg.BgCommand:
    """Spawn a real detached bash-wrapped 长命令 under ``task_dir/bg/<id>/`` and write ``bg.json``."""
    cid = bg_id or bg.new_id(task_dir)
    bg_dir = bg.run_bg_dir(task_dir, cid)
    log_path = (bg_dir / bg.DEFAULT_LOG).absolute()
    env = {**os.environ, "COVEY_TASK_DIR": str(task_dir.absolute()), "COVEY_STATE": str(state),
           "COVEY_TOPIC": topic_id}
    ident = bg_cli.spawn_detached(bg_dir, log_path, argv, task_dir, environ=env)
    pgid = 0
    deadline = time.monotonic() + 3.0
    while pgid <= 0 and time.monotonic() < deadline:
        pgid = bg.read_pgid(bg_dir)
        if pgid <= 0:
            time.sleep(0.02)
    item = bg.BgCommand(
        id=cid,
        kind=bg.KIND_MANAGED,
        label=label,
        command=tuple(argv),
        command_text=" ".join(argv),
        cwd=str(task_dir),
        log_path=str(log_path),
        task_dir=str(task_dir.absolute()),
        pid=int(ident["pid"]),
        start_ticks=str(ident["start_ticks"]),
        boot_id=str(ident["boot_id"]),
        pgid=pgid,
        started_at=time.time(),
    )
    bg.write_bg_meta(bg_dir, item)
    return item


def _cleanup_item(item: bg.BgCommand) -> None:
    if item.pgid > 0:
        try:
            os.killpg(item.pgid, signal.SIGKILL)
        except OSError:
            pass
    try:
        os.kill(item.pid, signal.SIGKILL)
    except OSError:
        pass


class BgCase(UnifiedCase):
    """Unified Bridge with one started local private-chat topic and helper methods for 长命令 tests."""

    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir
        write_json(self.state / "owner-chat.json", {"owner": "ou_owner", "chat_id": "chat"})
        os.utime(self.state / "owner-chat.json", ns=(time.time_ns(), time.time_ns() + 1))
        self.receive("src", "跑一下评测")
        app, ctx = self.route("src")
        app.submission.start_workspace(ctx, "chat", ctx.workspace_name)
        self.first = self.app.runtime.jobs.queue.get_nowait()
        self.topic = ctx.topic_id
        self.topic_ctx = ctx
        self._spawned: list[bg.BgCommand] = []
        self._procs: list[subprocess.Popen] = []

    def tearDown(self):
        for item in self._spawned:
            _cleanup_item(item)
        for proc in self._procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        super().tearDown()

    def track_item(self, item: bg.BgCommand) -> bg.BgCommand:
        self._spawned.append(item)
        return item

    def task_dir_of(self, job) -> Path:
        path = run_dir(self.state, job_key(job.message_id, job.job_id))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def end_job(self, job, status: str = "done", *, checkpoint: dict | None = None,
                extra_fields: dict | None = None, now: float | None = None):
        cp_path = self.root / f"cp-{job.job_id}-{job.message_id}.json"
        write_json(cp_path, checkpoint or {}, ensure_ascii=False)
        ts = time.time() if now is None else now
        fields = {"status": status, "checkpoint_path": str(cp_path),
                  "timings": {"backend_requested": ts - 5, "execution_finished": ts}}
        if extra_fields:
            fields.update(extra_fields)
        upsert_job_record(self.state, job_key(job.message_id, job.job_id), **fields)
        self.app.runtime.unregister_reply_job(job)
        butler_relay.after_runner(self.app, job, self.ctx)

    def next_owner_turn(self, mid: str = "next", text: str = "接着看"):
        self.receive(mid, text, root="src")
        return self.app.runtime.jobs.queue.get_nowait()

    def restarted(self):
        app, ctx = self.bridge()
        for name in ("send_message", "send_text", "recall", "react", "unreact"):
            setattr(app.messenger, name, mock.Mock(return_value=""))
        for harness_app in app.apps.values():
            harness_app.submission.selection_card = mock.Mock()
            harness_app.cards.create_streaming_reply = mock.Mock(return_value=None)
            harness_app.harness.started = True
            harness_app.models.prepare_submission_context = lambda c: c
        return app, ctx


class ClaimAndOwnershipTest(BgCase):
    def test_claims_from_turn_dir_pins_authoritative_ownership_and_skips_seen(self):
        tdir = self.task_dir_of(self.first)
        live = self.track_item(_spawn_managed_bg(
            self.state, tdir, self.topic, "chat", [sys.executable, "-c", "import time; time.sleep(30)"],
            label="eval-1", bg_id="bg-111111",
        ))
        # Tamper bg.json's task_dir to try to spoof another turn's directory.
        spoofed = dataclasses.replace(live, task_dir="/spoofed/other/turn")
        bg.write_bg_meta(bg.run_bg_dir(tdir, live.id), spoofed)

        # Also add a fast-failed command with seen.json: must NOT be claimed.
        seen_item = bg.BgCommand(
            id="bg-222222", kind=bg.KIND_MANAGED, label="fast-fail", command=("false",),
            command_text="false", cwd=str(tdir), log_path=str(tdir / "fast.log"), task_dir=str(tdir),
            pid=999999, start_ticks="1", boot_id="boot-x", pgid=0, started_at=time.time(),
            state=bg.STATE_EXITED, rc=1, end_reason=bg.END_NONZERO, seen=False,
        )
        bg.write_bg_meta(bg.run_bg_dir(tdir, seen_item.id), seen_item)
        bg.write_seen_mark(tdir, seen_item.id, rc=1)

        self.end_job(self.first)

        rec = bg.read_topic_record(self.state, self.topic)
        self.assertEqual(rec.topic_id, self.topic)
        self.assertEqual(rec.chat_id, "chat")
        self.assertEqual([item.id for item in rec.items], ["bg-111111"])
        # Authoritative task_dir from Bridge job record overwrote the spoofed value.
        self.assertEqual(rec.items[0].task_dir, str(tdir.absolute()))

    def test_refuses_ineligible_topics_and_non_own_delivery_turns(self):
        tdir = self.task_dir_of(self.first)
        item = bg.BgCommand(
            id="bg-333333", kind=bg.KIND_MANAGED, label="nope", command=("sleep", "10"),
            command_text="sleep 10", cwd=str(tdir), log_path="", task_dir=str(tdir),
            pid=os.getpid(), start_ticks="1", boot_id="b", pgid=0, started_at=time.time(),
        )
        bg.write_bg_meta(bg.run_bg_dir(tdir, item.id), item)
        # Mark turn as collab_ask (own_delivery=False): must not claim.
        ask_source = turn_source.make(turn_source.ASK, asserted_by=turn_source.PARTY_TOPIC,
                                      origin={"chat": "chat", "topic": self.topic})
        self.end_job(self.first, extra_fields={turn_source.FIELD: ask_source})
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items, ())

    def test_end_stranded_claims_bg_commands_after_bridge_restart(self):
        tdir = self.task_dir_of(self.first)
        live = self.track_item(_spawn_managed_bg(
            self.state, tdir, self.topic, "chat", [sys.executable, "-c", "import time; time.sleep(30)"],
            label="stranded-1", bg_id="bg-444444",
        ))
        key = job_key(self.first.message_id, self.first.job_id)
        upsert_job_record(self.state, key, status="done")
        # Write handoff.json & turn-ends/<key>.json as detached runner does while Bridge was down.
        write_json(tdir / HANDOFF, {
            "harness": self.app.topics.default,
            "job": detached.dump_job(self.first),
        })
        write_json(self.state / detached.ENDS / f"{key}.json", {"key": key, "job_id": self.first.job_id, "at": time.time()})
        self.app.runtime.unregister_reply_job(self.first)

        app2, ctx2 = self.restarted()
        detached.end_stranded(app2, ctx2)

        rec = bg.read_topic_record(self.state, self.topic)
        self.assertEqual([i.id for i in rec.items], [live.id])

    def test_pending_bridge_stop_mark_verifies_and_stops_cross_turn_command(self):
        tdir1 = self.task_dir_of(self.first)
        live = self.track_item(_spawn_managed_bg(
            self.state, tdir1, self.topic, "chat", [sys.executable, "-c", "import time; time.sleep(60)"],
            label="cross-stop", bg_id="bg-555555",
        ))
        self.end_job(self.first)
        self.assertEqual([i.id for i in bg.read_topic_record(self.state, self.topic).items], [live.id])

        turn2 = self.next_owner_turn("m2", "停掉刚才那条")
        tdir2 = self.task_dir_of(turn2)
        bg.write_stop_mark(tdir2, live.id, stopped=False, pending_bridge=True, note="sandbox EPERM")
        self.end_job(turn2)

        # Process group must be dead and record removed (no wakeup).
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            alive, _ = bg.probe_identity(live)
            if not alive:
                break
            time.sleep(0.05)
        self.assertFalse(bg.probe_identity(live)[0])
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items, ())
        self.app.bg_commands.tick(self.ctx, now=time.time() + 10)
        self.assertTrue(self.app.runtime.jobs.queue.empty())


class MonitorAndBatchWakeTest(BgCase):
    def test_poll_reads_only_proc_while_running_and_batches_within_3s_window(self):
        tdir = self.task_dir_of(self.first)
        now = time.time()
        boot = procfs.boot_id()
        log_a = tdir / "a.log"
        log_b = tdir / "b.log"
        log_a.write_bytes(b"output-a" * 200)
        log_b.write_bytes(b"output-b" * 100)
        item_a = bg.BgCommand(
            id="bg-aaaaaa", kind=bg.KIND_MANAGED, label="eval-a", command=("python3", "eval_a.py"),
            command_text="python3 eval_a.py", cwd=str(tdir), log_path=str(log_a), task_dir=str(tdir),
            pid=11111, start_ticks="100", boot_id=boot, pgid=11112, started_at=now - 120,
        )
        item_b = bg.BgCommand(
            id="bg-bbbbbb", kind=bg.KIND_MANAGED, label="eval-b", command=("python3", "eval_b.py"),
            command_text="python3 eval_b.py", cwd=str(tdir), log_path=str(log_b), task_dir=str(tdir),
            pid=22222, start_ticks="200", boot_id=boot, pgid=22223, started_at=now - 90,
        )
        bg.write_bg_meta(bg.run_bg_dir(tdir, item_a.id), item_a)
        bg.write_bg_meta(bg.run_bg_dir(tdir, item_b.id), item_b)
        self.end_job(self.first, now=now)
        # First tick loads state; while both are alive, subsequent ticks must NOT touch disk.
        with mock.patch.object(bg, "probe_identity", return_value=(True, False)):
            self.app.bg_commands.tick(self.ctx, now=now + 1)
            with mock.patch.object(bg, "read_topic_record", side_effect=AssertionError("must not read disk")), \
                    mock.patch.object(bg, "all_topic_records", side_effect=AssertionError("must not scan disk")), \
                    mock.patch.object(bg, "read_exit_steady", side_effect=AssertionError("must not read exit.json")):
                self.app.bg_commands.tick(self.ctx, now=now + 3)

        # Command A finishes at now+10 with rc=0; Command B finishes at now+12 with rc=137 (SIGKILL).
        write_json(bg.run_bg_dir(tdir, item_a.id) / bg.EXIT_FILE, {"rc": 0, "ended_at": now + 10})
        with mock.patch.object(bg, "probe_identity", side_effect=lambda it, b=None: (it.id != "bg-aaaaaa", False)):
            self.app.bg_commands.tick(self.ctx, now=now + 10.5)
        self.assertTrue(self.app.runtime.jobs.queue.empty())

        write_json(bg.run_bg_dir(tdir, item_b.id) / bg.EXIT_FILE, {"rc": 137, "ended_at": now + 12})
        with mock.patch.object(bg, "probe_identity", return_value=(False, False)):
            # At now+13.5: 3.5s past A, but only 1.5s past B -> still coalescing!
            self.app.bg_commands.tick(self.ctx, now=now + 13.5)
            self.assertTrue(self.app.runtime.jobs.queue.empty())
            # At now+15.2: >= 3s past latest end (B) -> fires ONE batched wake!
            self.app.bg_commands.tick(self.ctx, now=now + 15.2)

        turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertTrue(self.app.runtime.jobs.queue.empty())
        self.assertTrue(bg.is_bg_wake(turn.message_id))
        self.assertTrue(message_ref.is_synthetic_message_id(turn.message_id))
        self.assertFalse(message_ref.is_feishu_message_id(turn.message_id))
        self.assertEqual(message_ref.feishu_reply_id(turn.message_id), "")
        self.assertEqual(turn_source.kind(turn), turn_source.BRIDGE_WAKE)
        self.assertEqual(turn.turn_source["asserted_by"], turn_source.PARTY_BRIDGE)
        self.assertEqual(turn_source.level(turn), turn_source.LEVEL_AGENT)
        self.assertTrue(provenance.synthetic(turn))
        self.assertFalse(provenance.owner_said(turn, self.app.runtime.access))
        # Wake prompt includes both commands, signal-9 hint, log path + stat size/age, no revisit instruction.
        self.assertIn("bg-aaaaaa「eval-a」", turn.user_text)
        self.assertIn("退出码 0", turn.user_text)
        self.assertIn("bg-bbbbbb「eval-b」", turn.user_text)
        self.assertIn("退出码 137", turn.user_text)
        self.assertIn("信号 9", turn.user_text)
        self.assertIn(str(log_a), turn.user_text)
        self.assertIn("KB", turn.user_text)
        self.assertIn("最后写入", turn.user_text)
        self.assertIn("不用写 revisit", turn.user_text)
        # relay_targets recognizes abnormal stop on BRIDGE_WAKE turn.
        upsert_job_record(self.state, job_key(turn.message_id, turn.job_id), status="failed")
        target = relay_targets.asked_outside(self.state, turn, self.topic, "chat", outcome="stopped")
        self.assertIsNotNone(target)

    def test_fail_closed_exit_classification_reboot_watch_and_restart_recovery(self):
        tdir = self.task_dir_of(self.first)
        now = time.time()
        boot = procfs.boot_id()
        cases = [
            ("bg-c00001", bg.KIND_MANAGED, "missing", None),
            ("bg-c00002", bg.KIND_MANAGED, "corrupt", "{bad json"),
            ("bg-c00003", bg.KIND_MANAGED, "oversized", '{"rc":0,"pad":"' + "x" * (bg.MAX_JSON_BYTES + 32) + '"}'),
            ("bg-c00004", bg.KIND_MANAGED, "symlink", "SYMLINK"),
            ("bg-c00005", bg.KIND_WATCH, "ext-watch", None),
        ]
        real_exit = self.root / "fake_ok_exit.json"
        write_json(real_exit, {"rc": 0, "ended_at": now - 10})
        for cid, kind, label, payload in cases:
            folder = bg.run_bg_dir(tdir, cid)
            item = bg.BgCommand(
                id=cid, kind=kind, label=label, command=("cmd",), command_text="cmd",
                cwd=str(tdir), log_path="", task_dir=str(tdir),
                pid=999991, start_ticks="1", boot_id=boot, pgid=0, started_at=now - 100,
            )
            bg.write_bg_meta(folder, item)
            if payload == "SYMLINK":
                (folder / bg.EXIT_FILE).symlink_to(real_exit)
            elif payload is not None:
                (folder / bg.EXIT_FILE).write_text(payload, encoding="utf-8")
        self.end_job(self.first, now=now - 50)

        # Simulate Bridge restart: fresh BgCommands restores <state>/bg/*.json on first tick!
        app2, ctx2 = self.restarted()
        with mock.patch.object(bg, "probe_identity", return_value=(False, False)):
            app2.bg_commands.tick(ctx2, now=now)
        rec = bg.read_topic_record(self.state, self.topic)
        by_id = {i.id: i for i in rec.items}
        self.assertEqual((by_id["bg-c00001"].state, by_id["bg-c00001"].end_reason, by_id["bg-c00001"].rc),
                         (bg.STATE_ABNORMAL, bg.END_WRAPPER_KILLED, None))
        self.assertEqual((by_id["bg-c00002"].state, by_id["bg-c00002"].end_reason, by_id["bg-c00002"].rc),
                         (bg.STATE_ABNORMAL, bg.END_EXIT_CORRUPT, None))
        self.assertEqual((by_id["bg-c00003"].state, by_id["bg-c00003"].end_reason, by_id["bg-c00003"].rc),
                         (bg.STATE_ABNORMAL, bg.END_EXIT_UNSAFE, None))
        self.assertEqual((by_id["bg-c00004"].state, by_id["bg-c00004"].end_reason, by_id["bg-c00004"].rc),
                         (bg.STATE_ABNORMAL, bg.END_EXIT_UNSAFE, None))
        self.assertEqual((by_id["bg-c00005"].state, by_id["bg-c00005"].end_reason, by_id["bg-c00005"].rc),
                         (bg.STATE_EXITED, bg.END_WATCH_GONE, None))

        # Reboot case: boot_id mismatch turns both managed and watch into END_REBOOTED.
        reboot_item = bg.BgCommand(
            id="bg-c00006", kind=bg.KIND_WATCH, label="reboot-watch", command=("cmd",), command_text="cmd",
            cwd=str(tdir), log_path="", task_dir=str(tdir),
            pid=999992, start_ticks="1", boot_id="old-boot-id", pgid=0, started_at=now - 200,
        )
        bg.change_topic_record(self.state, self.topic,
                               lambda cur: bg.TopicBgRecord(self.topic, "chat", (reboot_item,)))
        app3, ctx3 = self.restarted()
        app3.bg_commands.tick(ctx3, now=now)
        rec3 = bg.read_topic_record(self.state, self.topic)
        self.assertEqual((rec3.items[0].state, rec3.items[0].end_reason), (bg.STATE_ABNORMAL, bg.END_REBOOTED))

    def test_wake_text_truncates_at_8_and_never_opens_log_file(self):
        now = time.time()
        log_path = self.root / "secret.log"
        log_path.write_text("TOP SECRET LOG CONTENT\n", encoding="utf-8")
        ended = [
            bg.BgCommand(
                id=f"bg-00000{idx}", kind=bg.KIND_MANAGED, label=f"job-{idx}", command=("echo", str(idx)),
                command_text=f"echo {idx}", cwd=str(self.root), log_path=str(log_path), task_dir=str(self.root),
                pid=100 + idx, start_ticks="1", boot_id="b", pgid=0, started_at=now - 100,
                state=bg.STATE_EXITED, rc=0, ended_at=now - 5, end_reason=bg.END_OK,
            )
            for idx in range(10)
        ]
        running = [
            bg.BgCommand(
                id="bg-999999", kind=bg.KIND_MANAGED, label="still-run", command=("train",),
                command_text="train", cwd=str(self.root), log_path=str(log_path), task_dir=str(self.root),
                pid=999, start_ticks="1", boot_id="b", pgid=0, started_at=now - 600,
                state=bg.STATE_RUNNING,
            )
        ]
        with mock.patch("builtins.open", side_effect=AssertionError("wake_text must never open logs")), \
                mock.patch("os.open", side_effect=AssertionError("wake_text must never os.open logs")):
            text = bg_commands.wake_text(ended, running, now=now)
        self.assertNotIn("TOP SECRET", text)
        self.assertIn("bg-000000", text)
        self.assertIn("bg-000007", text)
        self.assertNotIn("bg-000008", text)
        self.assertIn("还有 2 条", text)
        self.assertIn("bg-999999「still-run」", text)
        self.assertIn('"unchanged": true', text)

    def test_waiting_on_blocks_on_owner_question_but_not_on_pending_revisit_or_set_aside(self):
        from covey.core.store import invalidate_directory

        now = time.time()
        with mock.patch.dict(os.environ, {revisit_records.SWITCH: "1"}):
            self.end_job(self.first, checkpoint={"revisit": {"minutes": 30, "look": "看训练"}}, now=now - 20)
            self.assertEqual(revisit_records.read(self.state, self.topic)["state"], revisit_records.PENDING)

            # Seed an ended bg command ready to fire.
            ended_item = bg.BgCommand(
                id="bg-d11111", kind=bg.KIND_MANAGED, label="eval", command=("eval",), command_text="eval",
                cwd=str(self.root), log_path="", task_dir=str(self.root),
                pid=100, start_ticks="1", boot_id="b", pgid=0, started_at=now - 100,
                state=bg.STATE_EXITED, rc=0, ended_at=now - 10, end_reason=bg.END_OK,
            )
            bg.change_topic_record(self.state, self.topic,
                                   lambda _: bg.TopicBgRecord(self.topic, "chat", (ended_item,)))
            self.app.bg_commands.reload(self.state)

            # Pending owner question blocks wake.
            qdir = self.state / "questions"
            qpath = qdir / ("a" * 16 + ".json")
            write_json(qpath, {"token": "a" * 16, "topic_id": self.topic, "chat_id": "chat",
                               "job_key": "k_done", "status": "pending", "question_message_id": "om_q1",
                               "created_at": now})
            invalidate_directory(qdir)
            self.app.bg_commands.tick(self.ctx, now=now)
            self.assertTrue(self.app.runtime.jobs.queue.empty())

            # Set aside question does NOT block, AND pending revisit does NOT deadlock!
            write_json(qpath, {"token": "a" * 16, "topic_id": self.topic, "chat_id": "chat",
                               "job_key": "k_done", "status": "set_aside", "created_at": now,
                               "questions": [{"id": "q1", "question": "要继续吗？"}]})
            invalidate_directory(qdir)
            self.app.bg_commands.tick(self.ctx, now=now)
            wake_turn = self.app.runtime.jobs.queue.get_nowait()
            self.assertTrue(bg.is_bg_wake(wake_turn.message_id))

            # Completing the bg wake turn must NOT wipe out the pending revisit (even if overdue).
            revisit_records.change(self.state, self.topic,
                                   lambda d: {**d, "set_at": now - 600, "due_at": now - 60})
            self.end_job(wake_turn, status="done", now=now + 5)
            self.assertEqual(revisit_records.read(self.state, self.topic)["state"], revisit_records.PENDING)
            self.assertEqual(bg.read_topic_record(self.state, self.topic).items, ())


class FailureSafetyAndQuietRuleTest(BgCase):
    def test_failed_or_interrupted_wake_keeps_records_and_retries_after_backoff(self):
        now = time.time()
        self.end_job(self.first, now=now - 20)
        ended_item = bg.BgCommand(
            id="bg-e11111", kind=bg.KIND_MANAGED, label="train", command=("train",), command_text="train",
            cwd=str(self.root), log_path="", task_dir=str(self.root),
            pid=100, start_ticks="1", boot_id="b", pgid=0, started_at=now - 100,
            state=bg.STATE_EXITED, rc=0, ended_at=now - 10, end_reason=bg.END_OK,
        )
        bg.change_topic_record(self.state, self.topic, lambda _: bg.TopicBgRecord(self.topic, "chat", (ended_item,)))
        self.app.bg_commands.reload(self.state)

        # Wake attempt #1 fires.
        self.app.bg_commands.tick(self.ctx, now=now)
        wake1 = self.app.runtime.jobs.queue.get_nowait()
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items[0].wake_message_id, wake1.message_id)

        # Wake attempt #1 hits rate limit / error (no auto_retry pending) -> record NOT deleted, backed off!
        self.end_job(wake1, status="failed", now=now + 5)
        rec = bg.read_topic_record(self.state, self.topic)
        self.assertEqual(len(rec.items), 1)
        self.assertEqual(rec.items[0].wake_message_id, "")
        self.assertEqual(rec.items[0].wake_tries, 1)
        self.assertIsNotNone(rec.items[0].wake_after)

        # Before backoff expires -> does not fire.
        self.app.bg_commands.tick(self.ctx, now=now + 30)
        self.assertTrue(self.app.runtime.jobs.queue.empty())

        # After backoff expires -> attempt #2 fires.
        self.app.bg_commands.tick(self.ctx, now=now + 70)
        wake2 = self.app.runtime.jobs.queue.get_nowait()
        self.assertNotEqual(wake2.message_id, wake1.message_id)

        # Interrupted wake (restart crash) ALSO keeps record and reschedules.
        self.end_job(wake2, status="interrupted", now=now + 75)
        rec2 = bg.read_topic_record(self.state, self.topic)
        self.assertEqual((len(rec2.items), rec2.items[0].wake_tries, rec2.items[0].wake_message_id), (1, 2, ""))

        # Attempt #3 succeeds normally -> record finally deleted!
        self.app.bg_commands.tick(self.ctx, now=now + 300)
        wake3 = self.app.runtime.jobs.queue.get_nowait()
        self.end_job(wake3, status="done", now=now + 305)
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items, ())

    def test_auto_retry_pending_holds_settlement_until_retry_ends(self):
        now = time.time()
        self.end_job(self.first, now=now - 20)
        ended_item = bg.BgCommand(
            id="bg-e22222", kind=bg.KIND_MANAGED, label="eval", command=("eval",), command_text="eval",
            cwd=str(self.root), log_path="", task_dir=str(self.root),
            pid=100, start_ticks="1", boot_id="b", pgid=0, started_at=now - 100,
            state=bg.STATE_EXITED, rc=0, ended_at=now - 10, end_reason=bg.END_OK,
        )
        bg.change_topic_record(self.state, self.topic, lambda _: bg.TopicBgRecord(self.topic, "chat", (ended_item,)))
        self.app.bg_commands.reload(self.state)

        self.app.bg_commands.tick(self.ctx, now=now)
        wake1 = self.app.runtime.jobs.queue.get_nowait()
        # Wake1 fails with auto_retry pending -> must keep wake_message_id and NOT enqueue duplicate!
        self.end_job(wake1, status="failed", extra_fields={"auto_retry_state": "pending", "auto_retry_at": now + 60},
                     now=now + 5)
        rec = bg.read_topic_record(self.state, self.topic)
        self.assertEqual(rec.items[0].wake_message_id, wake1.message_id)
        self.app.bg_commands.tick(self.ctx, now=now + 20)
        self.assertTrue(self.app.runtime.jobs.queue.empty())

        # Auto-retry child job completes done -> settles and clears the reported record.
        orig_key = job_key(wake1.message_id, wake1.job_id)
        upsert_job_record(self.state, orig_key, auto_retry_state="queued")
        retry_job = SimpleNamespace(
            job_id=999, message_id="auto-retry-1", topic_id=self.topic, chat_id="chat",
            turn_source=wake1.turn_source,
        )
        upsert_job_record(self.state, job_key("auto-retry-1", 999), job_id=999, message_id="auto-retry-1",
                          topic_id=self.topic, chat_id="chat", status="done", retry_of=orig_key,
                          turn_source=wake1.turn_source)
        butler_relay.after_runner(self.app, retry_job, self.ctx)
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items, ())

    def test_lost_wake_and_enqueue_failure_both_recover_with_backoff(self):
        now = time.time()
        self.end_job(self.first, now=now - 30)
        ended_item = bg.BgCommand(
            id="bg-e33333", kind=bg.KIND_MANAGED, label="eval", command=("eval",), command_text="eval",
            cwd=str(self.root), log_path="", task_dir=str(self.root),
            pid=100, start_ticks="1", boot_id="b", pgid=0, started_at=now - 100,
            state=bg.STATE_EXITED, rc=0, ended_at=now - 10, end_reason=bg.END_OK,
        )
        # 1. Enqueue raises/fails -> reverts wake_message_id and sets backoff wake_after.
        bg.change_topic_record(self.state, self.topic, lambda _: bg.TopicBgRecord(self.topic, "chat", (ended_item,)))
        self.app.bg_commands.reload(self.state)
        with mock.patch.object(self.app.bg_commands, "enqueue", return_value=False):
            self.app.bg_commands.tick(self.ctx, now=now)
        rec = bg.read_topic_record(self.state, self.topic)
        self.assertEqual((rec.items[0].wake_message_id, rec.items[0].wake_tries), ("", 1))
        self.assertIsNotNone(rec.items[0].wake_after)

        # 2. Lost wake (marked fired, no job record after LOST seconds) -> released and re-queued!
        lost_item = dataclasses.replace(ended_item, wake_message_id="bg-wake-lost-1", wake_tries=1,
                                        wake_fired_at=now - bg_commands.LOST - 5, wake_after=None)
        bg.change_topic_record(self.state, self.topic, lambda _: bg.TopicBgRecord(self.topic, "chat", (lost_item,)))
        self.app.bg_commands.reload(self.state)
        self.app.bg_commands.tick(self.ctx, now=now)
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items[0].wake_message_id, "")
        self.app.bg_commands.tick(self.ctx, now=now + 1)
        recovered = self.app.runtime.jobs.queue.get_nowait()
        self.assertTrue(bg.is_bg_wake(recovered.message_id))
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items[0].wake_tries, 2)

    def test_quiet_allowed_while_others_running_and_forbidden_on_last_command(self):
        now = time.time()
        self.end_job(self.first, now=now - 30)
        tdir = self.task_dir_of(self.first)
        still_running = self.track_item(_spawn_managed_bg(
            self.state, tdir, self.topic, "chat", [sys.executable, "-c", "import time; time.sleep(60)"],
            label="still", bg_id="bg-f11111",
        ))
        done_item = bg.BgCommand(
            id="bg-f22222", kind=bg.KIND_MANAGED, label="done-1", command=("echo", "ok"), command_text="echo ok",
            cwd=str(tdir), log_path="", task_dir=str(tdir),
            pid=100, start_ticks="1", boot_id=still_running.boot_id, pgid=0, started_at=now - 100,
            state=bg.STATE_EXITED, rc=0, ended_at=now - 10, end_reason=bg.END_OK,
        )
        bg.change_topic_record(self.state, self.topic,
                               lambda _: bg.TopicBgRecord(self.topic, "chat", (done_item, still_running)))
        self.app.bg_commands.reload(self.state)

        self.app.bg_commands.tick(self.ctx, now=now)
        wake_turn = self.app.runtime.jobs.queue.get_nowait()
        cp_path = self.root / "cp-quiet.json"
        write_json(cp_path, {"unchanged": True})
        wake_turn.checkpoint_path = str(cp_path)
        delivery = SimpleNamespace(
            job=wake_turn,
            ctx=self.topic_ctx,
            runtime=self.app.runtime,
            turn=SimpleNamespace(
                status="done",
                verified_delivery=SimpleNamespace(text="没变化"),
                verified_outcome=SimpleNamespace(status="completed"),
            ),
        )
        # Another command (still_running) is alive -> quiet IS allowed!
        self.assertTrue(bg_commands.silent(delivery))
        record_reads(self.state, {self.topic: ended_at(find_job_record(self.state, job_key(self.first.message_id, self.first.job_id)))})
        self.end_job(wake_turn, status="done", checkpoint={"unchanged": True}, now=now + 5)
        wake_rec = find_job_record(self.state, job_key(wake_turn.message_id, wake_turn.job_id))
        self.assertTrue(bg_commands.quiet_turn(self.state, wake_rec))
        self.assertEqual(read_seen(self.state)[self.topic], ended_at(wake_rec))
        # Reported done_item cleared; still_running remains!
        self.assertEqual([i.id for i in bg.read_topic_record(self.state, self.topic).items], [still_running.id])

        # Now stop still_running so it becomes the FINAL command to finish -> quiet MUST be False!
        _cleanup_item(still_running)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and bg.probe_identity(still_running)[0]:
            time.sleep(0.05)
        self.app.bg_commands.tick(self.ctx, now=now + 20)
        self.app.bg_commands.tick(self.ctx, now=now + 25)
        final_wake = self.app.runtime.jobs.queue.get_nowait()
        final_wake.checkpoint_path = str(cp_path)
        self.assertIn("不会静音", final_wake.user_text)
        final_delivery = SimpleNamespace(
            job=final_wake,
            ctx=self.topic_ctx,
            runtime=self.app.runtime,
            turn=SimpleNamespace(
                status="done",
                verified_delivery=SimpleNamespace(text="最后一条完了"),
                verified_outcome=SimpleNamespace(status="completed"),
            ),
        )
        self.assertFalse(bg_commands.silent(final_delivery))
        self.end_job(final_wake, status="done", checkpoint={"unchanged": True}, now=now + 30)
        final_rec = find_job_record(self.state, job_key(final_wake.message_id, final_wake.job_id))
        self.assertFalse(bg_commands.quiet_turn(self.state, final_rec))


class OwnerStopPolicyAndApiTest(BgCase):
    def test_owner_stop_stops_only_this_turn_commands_and_keeps_earlier_turns_with_receipt_note(self):
        # Turn 1 launches bg-prev and finishes normally.
        tdir1 = self.task_dir_of(self.first)
        bg_prev = self.track_item(_spawn_managed_bg(
            self.state, tdir1, self.topic, "chat", [sys.executable, "-c", "import time; time.sleep(60)"],
            label="earlier", bg_id="bg-100001",
        ))
        self.end_job(self.first)
        self.assertEqual([i.id for i in bg.read_topic_record(self.state, self.topic).items], [bg_prev.id])

        # Turn 2 launches bg-curr, then owner stops Turn 2.
        turn2 = self.next_owner_turn("m_stop", "启动第二个")
        tdir2 = self.task_dir_of(turn2)
        bg_curr = self.track_item(_spawn_managed_bg(
            self.state, tdir2, self.topic, "chat", [sys.executable, "-c", "import time; time.sleep(60)"],
            label="current", bg_id="bg-200002",
        ))

        # Before Turn 2 finishes, remaining_stop_note excludes Turn 2's own bg_curr and reports N=1 (bg_prev).
        note = bg_commands.remaining_stop_note(self.state, self.topic, exclude_task_dir=tdir2)
        self.assertEqual(note, "这个话题还有 1 条长命令在跑，跑完会叫醒；要停在网页上点停掉或在话题里说一声。")

        # Verify worker stop receipt includes that exact sentence when N=1 and omits it when N=0.
        turn2.cancel_requested_by = "card"
        turn2.cancel_event.set()
        harness_app = self.app.apps[self.app.topics.default]
        with mock.patch.object(worker, "_generate_reply", side_effect=JobCancelled("stopped")):
            res_turn, _ = worker._run_turn(
                turn2, self.topic_ctx, harness=harness_app.harness, runtime=self.app.runtime,
                cards=harness_app.cards, sessions=harness_app.sessions, runs=harness_app.runs,
                record_job_state=harness_app.record_job_state, send_text=mock.Mock(),
                capabilities=SimpleNamespace(model_requests=False), revision=0, session_id=None,
            )
        self.assertIn("这个话题还有 1 条长命令在跑，跑完会叫醒；要停在网页上点停掉或在话题里说一声", res_turn.final_text)

        # Turn 2 settles as owner-stopped: bg_curr is killed & NOT registered; bg_prev stays alive!
        self.end_job(turn2, status="cancelled", extra_fields={"cancel_requested_by": "card"})
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and bg.probe_identity(bg_curr)[0]:
            time.sleep(0.05)
        self.assertFalse(bg.probe_identity(bg_curr)[0])
        self.assertTrue(bg.probe_identity(bg_prev)[0])
        self.assertEqual([i.id for i in bg.read_topic_record(self.state, self.topic).items], [bg_prev.id])

        # Also test reusable stop_command & list_topic_commands APIs!
        views = self.app.bg_commands.list_topic_commands(self.topic)
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0].item.id, bg_prev.id)
        self.assertTrue(views[0].can_stop)
        self.assertTrue(views[0].log_activity.exists)

        res = self.app.bg_commands.stop_command(self.topic, bg_prev.id)
        self.assertTrue(res.ok and res.stopped)
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items, ())
        # With N=0, remaining_stop_note is empty (preserves all existing stop receipts unchanged).
        self.assertEqual(bg_commands.remaining_stop_note(self.state, self.topic), "")

    def test_queued_stop_receipt_appends_remaining_bg_note_only_when_nonzero(self):
        tdir1 = self.task_dir_of(self.first)
        bg_prev = self.track_item(_spawn_managed_bg(
            self.state, tdir1, self.topic, "chat", [sys.executable, "-c", "import time; time.sleep(60)"],
            label="bg-keep", bg_id="bg-300003",
        ))
        self.end_job(self.first)

        # Cancel a queued turn while bg_prev is running -> receipt includes the remaining note.
        queued_job = self.next_owner_turn("m_q1", "排队消息")
        harness_app = self.app.apps[self.app.topics.default]
        harness_app.messenger.reply = mock.Mock()
        harness_app.controls.cancel_reply_job_from_card(
            self.topic_ctx, {"job_id": str(queued_job.job_id), "message_id": queued_job.message_id},
            "chat", "ev_stop_1",
        )
        sent_with_bg = harness_app.messenger.reply.call_args.args[2]
        self.assertIn("这个话题还有 1 条长命令在跑，跑完会叫醒；要停在网页上点停掉或在话题里说一声", sent_with_bg)

        # Stop bg_prev so N=0, then cancel another queued turn -> receipt has NO bg note.
        self.assertTrue(self.app.bg_commands.stop_command(self.topic, bg_prev.id).ok)
        queued_job2 = self.next_owner_turn("m_q2", "排队消息2")
        harness_app.messenger.reply.reset_mock()
        harness_app.controls.cancel_reply_job_from_card(
            self.topic_ctx, {"job_id": str(queued_job2.job_id), "message_id": queued_job2.message_id},
            "chat", "ev_stop_2",
        )
        sent_without_bg = harness_app.messenger.reply.call_args.args[2]
        self.assertNotIn("长命令", sent_without_bg)

    def test_stop_command_refuses_external_watch_and_spoofed_target(self):
        tdir = self.task_dir_of(self.first)
        ext = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self._procs.append(ext)
        ident = process_identity(ext.pid)
        watch_item = bg.BgCommand(
            id="bg-777777", kind=bg.KIND_WATCH, label="ext", command=("python3",), command_text="python3",
            cwd=str(tdir), log_path="", task_dir=str(tdir),
            pid=ext.pid, start_ticks=str(ident["start_ticks"]), boot_id=str(ident["boot_id"]),
            pgid=0, started_at=time.time(),
        )
        # Spoofed managed item pointing at ext (not a session leader, missing COVEY_TASK_DIR).
        spoof_managed = dataclasses.replace(watch_item, id="bg-888888", kind=bg.KIND_MANAGED, pgid=os.getpgid(ext.pid))
        bg.write_bg_meta(bg.run_bg_dir(tdir, watch_item.id), watch_item)
        bg.write_bg_meta(bg.run_bg_dir(tdir, spoof_managed.id), spoof_managed)
        self.end_job(self.first)

        views = self.app.bg_commands.list_topic_commands(self.topic)
        by_id = {v.item.id: v for v in views}
        self.assertFalse(by_id["bg-777777"].can_stop)

        res_watch = self.app.bg_commands.stop_command(self.topic, "bg-777777")
        self.assertFalse(res_watch.ok)
        self.assertIn("外部进程", res_watch.message)
        self.assertIsNone(ext.poll())

        res_spoof = self.app.bg_commands.stop_command(self.topic, "bg-888888")
        self.assertFalse(res_spoof.ok)
        self.assertIn("拒绝停掉", res_spoof.message)
        self.assertIsNone(ext.poll())

    def test_drop_for_project_and_purge_keep_member_and_drop_lead_or_retired_without_killing(self):
        tdir = self.task_dir_of(self.first)
        live = self.track_item(_spawn_managed_bg(
            self.state, tdir, self.topic, "chat", [sys.executable, "-c", "import time; time.sleep(60)"],
            label="proj-live", bg_id="bg-900001",
        ))
        self.end_job(self.first)

        # Member topic with topic_first on: keeps its record.
        set_topic_project(self.state, self.topic, "proj1234", projects.MEMBER)
        with mock.patch.object(topic_first, "enabled", return_value=True):
            self.assertFalse(bg_commands.drop_for_project(self.state, self.topic, self.app.runtime.log))
        self.assertEqual(len(bg.read_topic_record(self.state, self.topic).items), 1)

        # Becoming a lead drops the record, logs once, and leaves the process running!
        set_topic_project(self.state, self.topic, "proj1234", projects.LEAD)
        with mock.patch.object(projects, "enabled", return_value=True):
            self.assertTrue(bg_commands.drop_for_project(self.state, self.topic, self.app.runtime.log))
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items, ())
        self.assertTrue(bg.probe_identity(live)[0])
        self.assertTrue(any("bg records removed" in line for line in self.logs))

        # Retired topic is also purged cleanly without killing process.
        bg.change_topic_record(self.state, self.topic, lambda _: bg.TopicBgRecord(self.topic, "chat", (live,)))
        data = json.loads(topic_file(self.state, self.topic).read_text(encoding="utf-8"))
        data.pop("project", None)
        data["retired"] = "harness"
        write_json(topic_file(self.state, self.topic), data)
        self.app.bg_commands.reload(self.state)
        self.app.bg_commands.tick(self.ctx, now=time.time() + 10)
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items, ())
        self.assertTrue(bg.probe_identity(live)[0])

    def test_web_collect_includes_bg_commands_and_ops_bg_stop_enforces_verification(self):
        from covey.app.web import web_collect, web_ops

        # No active bg commands -> topic item omits bg_commands for old-frontend compatibility.
        self.assertEqual(web_collect.bg_commands_of(self.state, self.topic), [])

        tdir = self.task_dir_of(self.first)
        live = self.track_item(_spawn_managed_bg(
            self.state, tdir, self.topic, "chat", [sys.executable, "-c", "import time; time.sleep(60)"],
            label="web-eval", bg_id="bg-910001",
        ))
        Path(live.log_path).write_text("epoch 1\n", encoding="utf-8")
        ext = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda p=ext: (p.kill() if p.poll() is None else None, p.wait()))
        ident = process_identity(ext.pid)
        watch_item = bg.BgCommand(
            id="bg-910002", kind=bg.KIND_WATCH, label="ext-watch", command=("python3",), command_text="python3",
            cwd=str(tdir), log_path="", task_dir=str(tdir),
            pid=ext.pid, start_ticks=str(ident["start_ticks"]), boot_id=str(ident["boot_id"]),
            pgid=0, started_at=time.time(),
        )
        bg.write_bg_meta(bg.run_bg_dir(tdir, watch_item.id), watch_item)
        self.end_job(self.first)

        rows = web_collect.bg_commands_of(self.state, self.topic)
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(set(by_id), {"bg-910001", "bg-910002"})
        self.assertTrue(by_id["bg-910001"]["can_stop"])
        self.assertTrue(by_id["bg-910001"]["log_activity"]["exists"])
        self.assertGreater(by_id["bg-910001"]["log_activity"]["size_bytes"], 0)
        self.assertFalse(by_id["bg-910002"]["can_stop"])

        self.app.runtime.owner_open_id = "ou_owner"
        self.app.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        self.app.runtime.access.remember_owner_chat("chat")
        ops = web_ops.Ops(self.app.butler_env)

        # External watch process is refused by bg_stop.
        state_w, msg_w = ops.run({"kind": "bg_stop", "topic_key": self.topic, "payload": {"bg_id": "bg-910002"}})
        self.assertEqual(state_w, web_ops.FAILED)
        self.assertIn("外部进程", msg_w)
        self.assertIsNone(ext.poll())

        # Managed bg command stops cleanly through 4-point verification and is removed from records.
        state_m, msg_m = ops.run({"kind": "bg_stop", "topic_key": self.topic, "payload": {"bg_id": "bg-910001"}})
        self.assertEqual(state_m, web_ops.DONE)
        self.assertIn("停", msg_m)
        after = {row["id"] for row in web_collect.bg_commands_of(self.state, self.topic)}
        self.assertEqual(after, {"bg-910002"})


class UnwatchAndTimeoutHookTest(BgCase):
    def test_unwatch_settle_and_api_remove_watch_only_without_signalling(self):
        tdir1 = self.task_dir_of(self.first)
        ext1 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        ext2 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self._procs.extend([ext1, ext2])
        ident1, ident2 = process_identity(ext1.pid), process_identity(ext2.pid)
        w1 = bg.BgCommand(
            id="bg-a10001", kind=bg.KIND_WATCH, label="ext-1", command=("python3",), command_text="python3",
            cwd=str(tdir1), log_path="", task_dir=str(tdir1), pid=ext1.pid,
            start_ticks=str(ident1["start_ticks"]), boot_id=str(ident1["boot_id"]), pgid=0, started_at=time.time(),
        )
        w2 = bg.BgCommand(
            id="bg-a10002", kind=bg.KIND_WATCH, label="ext-2", command=("python3",), command_text="python3",
            cwd=str(tdir1), log_path="", task_dir=str(tdir1), pid=ext2.pid,
            start_ticks=str(ident2["start_ticks"]), boot_id=str(ident2["boot_id"]), pgid=0, started_at=time.time(),
        )
        managed = self.track_item(_spawn_managed_bg(
            self.state, tdir1, self.topic, "chat", [sys.executable, "-c", "import time; time.sleep(60)"],
            label="managed-stay", bg_id="bg-a10003",
        ))
        bg.write_bg_meta(bg.run_bg_dir(tdir1, w1.id), w1)
        bg.write_bg_meta(bg.run_bg_dir(tdir1, w2.id), w2)
        self.end_job(self.first)
        self.assertEqual({i.id for i in bg.read_topic_record(self.state, self.topic).items},
                         {w1.id, w2.id, managed.id})

        # Turn 2 unwatches w1 and tries to spoof an unwatch mark for managed; also watches + unwatches a same-turn pid.
        turn2 = self.next_owner_turn("m_unw", "取消外部监听")
        tdir2 = self.task_dir_of(turn2)
        bg.write_unwatch_mark(tdir2, w1.id)
        bg.write_unwatch_mark(tdir2, managed.id)  # Must be ignored by Bridge for KIND_MANAGED.
        same_turn_w = dataclasses.replace(w1, id="bg-a10004", task_dir=str(tdir2))
        bg.write_bg_meta(bg.run_bg_dir(tdir2, same_turn_w.id), same_turn_w)
        bg.write_unwatch_mark(tdir2, same_turn_w.id)
        self.end_job(turn2)

        ids_after = {i.id for i in bg.read_topic_record(self.state, self.topic).items}
        self.assertEqual(ids_after, {w2.id, managed.id})
        self.assertIsNone(ext1.poll())

        # Bridge API unwatch_command refuses managed and removes external watch without signalling.
        refused = self.app.bg_commands.unwatch_command(self.topic, managed.id)
        self.assertFalse(refused.ok)
        ok_unw = self.app.bg_commands.unwatch_command(self.topic, w2.id)
        self.assertTrue(ok_unw.ok)
        self.assertFalse(ok_unw.stopped)
        self.assertIsNone(ext2.poll())
        self.assertEqual([i.id for i in bg.read_topic_record(self.state, self.topic).items], [managed.id])

    def test_timeout_hook_fires_non_terminal_wake_keeps_listening_folds_and_allows_quiet(self):
        tdir = self.task_dir_of(self.first)
        now = time.time()
        boot = procfs.boot_id()
        log_path = tdir / "train.log"
        log_path.write_text("epoch 1\n", encoding="utf-8")
        item = bg.BgCommand(
            id="bg-b20001", kind=bg.KIND_MANAGED, label="train-1", command=("python3", "train.py"),
            command_text="python3 train.py", cwd=str(tdir), log_path=str(log_path), task_dir=str(tdir),
            pid=31111, start_ticks="100", boot_id=boot, pgid=31112, started_at=now,
            timeout_hook_seconds=60,
        )
        bg.write_bg_meta(bg.run_bg_dir(tdir, item.id), item)
        self.end_job(self.first, now=now)

        # Before timeout expires -> zero disk I/O while running.
        with mock.patch.object(bg, "probe_identity", return_value=(True, False)):
            self.app.bg_commands.tick(self.ctx, now=now + 10)
            with mock.patch.object(bg, "change_topic_record", side_effect=AssertionError("must not write disk")):
                self.app.bg_commands.tick(self.ctx, now=now + 30)
            self.assertTrue(self.app.runtime.jobs.queue.empty())

            # At now+65: first timeout expires -> marks hook_due_at, waits 3s batch window, then fires BRIDGE_WAKE.
            self.app.bg_commands.tick(self.ctx, now=now + 65)
            self.assertTrue(self.app.runtime.jobs.queue.empty())
            with mock.patch("builtins.open", side_effect=AssertionError("must never read log body")):
                self.app.bg_commands.tick(self.ctx, now=now + 69)

        wake1 = self.app.runtime.jobs.queue.get_nowait()
        self.assertEqual(turn_source.kind(wake1), turn_source.BRIDGE_WAKE)
        self.assertIn("已超时未结束", wake1.user_text)
        self.assertIn("第 1 次超时提醒", wake1.user_text)
        self.assertIn("bg-b20001「train-1」", wake1.user_text)
        self.assertIn(str(log_path), wake1.user_text)
        self.assertIn('"unchanged": true', wake1.user_text)

        # Pure timeout-hook turn allows quiet ("unchanged": true) while command is still alive.
        cp_path = self.root / "cp-hook-quiet.json"
        write_json(cp_path, {"unchanged": True})
        wake1.checkpoint_path = str(cp_path)
        delivery = SimpleNamespace(
            job=wake1, ctx=self.topic_ctx, runtime=self.app.runtime,
            turn=SimpleNamespace(
                status="done",
                verified_delivery=SimpleNamespace(text="正常推进中"),
                verified_outcome=SimpleNamespace(status="completed"),
            ),
        )
        with mock.patch.object(bg, "probe_identity", return_value=(True, False)):
            self.assertTrue(bg_commands.silent(delivery))
        record_reads(self.state, {self.topic: ended_at(find_job_record(self.state, job_key(self.first.message_id, self.first.job_id)))})
        self.end_job(wake1, status="done", checkpoint={"unchanged": True}, now=now + 75)

        # After hook turn completes, command stays STATE_RUNNING with cleared wake & hook_due_at.
        rec = bg.read_topic_record(self.state, self.topic)
        self.assertEqual(len(rec.items), 1)
        kept = rec.items[0]
        self.assertEqual(kept.state, bg.STATE_RUNNING)
        self.assertEqual(kept.wake_message_id, "")
        self.assertEqual(kept.wake_kind, "")
        self.assertIsNone(kept.hook_due_at)
        self.assertEqual(kept.hook_count, 1)
        self.assertGreaterEqual(kept.last_hook_at, now + 65)

        # While topic is busy across multiple timeout periods, reminders fold into a single wake.
        from covey.core.store import invalidate_directory

        qdir = self.state / "questions"
        qpath = qdir / ("b" * 16 + ".json")
        write_json(qpath, {"token": "b" * 16, "topic_id": self.topic, "chat_id": "chat",
                           "job_key": "k_wait", "status": "pending", "question_message_id": "om_qb",
                           "created_at": now + 80})
        invalidate_directory(qdir)
        with mock.patch.object(bg, "probe_identity", return_value=(True, False)):
            self.app.bg_commands.tick(self.ctx, now=now + 140)
            self.app.bg_commands.tick(self.ctx, now=now + 210)
            self.assertTrue(self.app.runtime.jobs.queue.empty())
            qpath.unlink()
            invalidate_directory(qdir)
            self.app.bg_commands.tick(self.ctx, now=now + 215)
        wake2 = self.app.runtime.jobs.queue.get_nowait()
        self.assertTrue(self.app.runtime.jobs.queue.empty())
        self.assertIn("第 3 次超时提醒", wake2.user_text)

    def test_terminal_exit_supersedes_hook_survives_exit_during_hook_and_batches_mixed(self):
        tdir = self.task_dir_of(self.first)
        now = time.time()
        boot = procfs.boot_id()

        # Case 1: unconsumed timeout hook is superseded when the command exits before wake fires.
        cmd_a = bg.BgCommand(
            id="bg-c30001", kind=bg.KIND_MANAGED, label="supersede", command=("run",), command_text="run",
            cwd=str(tdir), log_path="", task_dir=str(tdir), pid=41111, start_ticks="100", boot_id=boot,
            pgid=41112, started_at=now, timeout_hook_seconds=60,
        )
        bg.write_bg_meta(bg.run_bg_dir(tdir, cmd_a.id), cmd_a)
        self.end_job(self.first, now=now)
        with mock.patch.object(bg, "probe_identity", return_value=(True, False)):
            self.app.bg_commands.tick(self.ctx, now=now + 65)
        self.assertIsNotNone(bg.read_topic_record(self.state, self.topic).items[0].hook_due_at)

        write_json(bg.run_bg_dir(tdir, cmd_a.id) / bg.EXIT_FILE, {"rc": 0, "ended_at": now + 66})
        with mock.patch.object(bg, "probe_identity", return_value=(False, False)):
            self.app.bg_commands.tick(self.ctx, now=now + 66.5)
            self.assertIsNone(bg.read_topic_record(self.state, self.topic).items[0].hook_due_at)
            self.app.bg_commands.tick(self.ctx, now=now + 70)
        wake_a = self.app.runtime.jobs.queue.get_nowait()
        self.assertIn("有结束的了", wake_a.user_text)
        self.assertNotIn("已超时未结束", wake_a.user_text)
        self.end_job(wake_a, status="done", now=now + 72)
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items, ())

        # Case 2: command exits WHILE its timeout-hook wake turn is running -> settle keeps it for terminal wake!
        cmd_b = bg.BgCommand(
            id="bg-c30002", kind=bg.KIND_MANAGED, label="race-exit", command=("run2",), command_text="run2",
            cwd=str(tdir), log_path="", task_dir=str(tdir), pid=42222, start_ticks="200", boot_id=boot,
            pgid=42223, started_at=now + 100, timeout_hook_seconds=60,
        )
        bg.change_topic_record(self.state, self.topic, lambda _: bg.TopicBgRecord(self.topic, "chat", (cmd_b,)))
        self.app.bg_commands.reload(self.state)
        with mock.patch.object(bg, "probe_identity", return_value=(True, False)):
            self.app.bg_commands.tick(self.ctx, now=now + 165)
            self.app.bg_commands.tick(self.ctx, now=now + 170)
        hook_turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertIn("已超时未结束", hook_turn.user_text)

        # While hook_turn is still running, cmd_b exits cleanly!
        write_json(bg.run_bg_dir(tdir, cmd_b.id) / bg.EXIT_FILE, {"rc": 0, "ended_at": now + 172})
        with mock.patch.object(bg, "probe_identity", return_value=(False, False)):
            self.app.bg_commands.tick(self.ctx, now=now + 173)
        self.end_job(hook_turn, status="done", now=now + 174)
        # Must NOT have been deleted by hook_turn settlement!
        rec_b = bg.read_topic_record(self.state, self.topic)
        self.assertEqual(len(rec_b.items), 1)
        self.assertEqual((rec_b.items[0].state, rec_b.items[0].wake_message_id), (bg.STATE_EXITED, ""))

        self.app.bg_commands.tick(self.ctx, now=now + 178)
        term_turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertIn("有结束的了", term_turn.user_text)
        self.assertIn("退出码 0", term_turn.user_text)
        self.end_job(term_turn, status="done", now=now + 180)
        self.assertEqual(bg.read_topic_record(self.state, self.topic).items, ())

        # Case 3: mixed batch (one ended + one timed-out) wakes once; settle deletes ended and keeps timed-out running.
        cmd_c = bg.BgCommand(
            id="bg-c30003", kind=bg.KIND_MANAGED, label="mix-end", command=("c",), command_text="c",
            cwd=str(tdir), log_path="", task_dir=str(tdir), pid=43333, start_ticks="300", boot_id=boot,
            pgid=43334, started_at=now + 200, state=bg.STATE_EXITED, rc=0,
            ended_at=now + 265, end_reason=bg.END_OK,
        )
        cmd_d = bg.BgCommand(
            id="bg-c30004", kind=bg.KIND_MANAGED, label="mix-hook", command=("d",), command_text="d",
            cwd=str(tdir), log_path="", task_dir=str(tdir), pid=44444, start_ticks="400", boot_id=boot,
            pgid=44445, started_at=now + 200, timeout_hook_seconds=60, hook_count=1,
            last_hook_at=now + 266, hook_due_at=now + 266,
        )
        bg.change_topic_record(self.state, self.topic, lambda _: bg.TopicBgRecord(self.topic, "chat", (cmd_c, cmd_d)))
        self.app.bg_commands.reload(self.state)
        with mock.patch.object(bg, "probe_identity", return_value=(True, False)):
            self.app.bg_commands.tick(self.ctx, now=now + 270)
        mix_turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertIn("bg-c30003「mix-end」", mix_turn.user_text)
        self.assertIn("bg-c30004「mix-hook」", mix_turn.user_text)
        self.assertIn("已超时未结束", mix_turn.user_text)
        self.end_job(mix_turn, status="done", now=now + 272)
        after_mix = bg.read_topic_record(self.state, self.topic)
        self.assertEqual([i.id for i in after_mix.items], ["bg-c30004"])
        self.assertEqual(after_mix.items[0].state, bg.STATE_RUNNING)

        # Case 4: timeout-hook wake failing MAX_TRIES times drops only the hook reminder, never the running command.
        exhausted = dataclasses.replace(
            after_mix.items[0], wake_message_id="bg-wake-fail-5", wake_kind=bg.WAKE_HOOK,
            wake_tries=bg_commands.MAX_TRIES, wake_fired_at=now + 280, hook_due_at=now + 280,
        )
        bg.change_topic_record(self.state, self.topic, lambda _: bg.TopicBgRecord(self.topic, "chat", (exhausted,)))
        self.app.bg_commands.reload(self.state)
        with mock.patch.object(bg, "probe_identity", return_value=(True, False)):
            self.app.bg_commands.tick(self.ctx, now=now + 280 + bg_commands.LOST + 5)
        kept_after_drop = bg.read_topic_record(self.state, self.topic)
        self.assertEqual(len(kept_after_drop.items), 1)
        self.assertEqual((kept_after_drop.items[0].state, kept_after_drop.items[0].wake_message_id,
                          kept_after_drop.items[0].hook_due_at, kept_after_drop.items[0].wake_tries),
                         (bg.STATE_RUNNING, "", None, 0))


if __name__ == "__main__":
    unittest.main()
