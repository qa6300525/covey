"""Regression tests for fast web-op K5 patches, light patch_topic, lock splitting, throttling, and WAL ledger."""
from __future__ import annotations

import json
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from covey.app import card_lanes
from covey.app.web import web_collect, web_ops, web_sync as app_web
from covey.cards import settings_rows
from covey.core import board_read, topic_pins, web_sync
from covey.core import worker_failover as worker_rules
from covey.core.state import write_json
from covey.core.topics import set_topic_title, topic_file
from test_web_sync import CHAT, T0, TOPIC, WebCase


class FastPushAndLightPatchTest(WebCase):
    def test_patches_include_switch_queue_edit_recover_stop(self):
        for kind in ("switch", "queue_edit", "recover", "stop"):
            self.assertIn(kind, app_web.PATCHES, f"{kind} should push topic patch before ack")

    def test_answer_and_restore_push_only_the_question_with_ack_and_touch_the_topic(self):
        """The page reads the question when it sees done; its topic, built from the network disk (the push before the ack
        took 1.8 s at the median on 2026-12-12, 10.6 s at most, with it), goes up with the touch that starts beside the ack."""
        self.topic(lines=())
        self.sync.push_once(T0)
        token = "q" * 12
        q_path = self.state / "questions" / f"{token}.json"
        q_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(q_path, {
            "token": token,
            "chat_id": CHAT,
            "topic_id": TOPIC,
            "question_message_id": "om_q1",
            "status": "set_aside",
            "created_at": T0,
            "questions": [{"id": "q1", "question": "继续吗？", "options": [{"label": "继续"}]}],
        })
        self.web.writes_acks = True
        self.sync.ack_items = True

        # restore flips status back to pending; push_question must NOT filter it out.
        def fake_restore(ctx, chat, tok, event):
            write_json(q_path, {
                "token": tok,
                "chat_id": chat,
                "topic_id": TOPIC,
                "question_message_id": "om_q1",
                "status": "pending",
                "created_at": T0,
                "questions": [{"id": "q1", "question": "继续吗？", "options": [{"label": "继续"}]}],
            })
            return True

        self.app.questions.restore = fake_restore
        self.web.op("answer", 1, "op-restore-1", TOPIC, token=token, restore=True)
        self.assertEqual(self.sync.inbox_once(), 1)
        ack_items = self.web.ack_items[-1] if self.web.ack_items else []
        types = {it["type"] for it in ack_items}
        self.assertIn("question", types, f"restore must push open question with ack, got {ack_items}")
        self.assertNotIn("topic", types, f"the topic is the touch's to push, got {ack_items}")
        q_item = next(it for it in ack_items if it["type"] == "question")
        self.assertEqual(q_item["data"]["state"], "open")
        self.assertIn(TOPIC, self.sync.touch_due)
        self.assertGreater(self.sync.touch_once(T0 + 1), 0)
        self.assertTrue(any(line.startswith("web op answer seq=1 touch=") for line in self.logs))

    def test_launch_pushes_new_topic_with_ack(self):
        self.sync.push_once(T0)
        new_topic = "b" * 32
        self.topic(topic=new_topic, lines=())
        self.web.writes_acks = True
        self.sync.ack_items = True
        self.web.op("launch", 1, "op-launch-1", "", text="新建任务")
        with mock.patch.object(self.sync.ops, "run", return_value=("done", "已开 T99「新建任务」：直接开工")), \
                mock.patch.object(self.sync.ops, "opened_topic", return_value=new_topic), \
                mock.patch.object(self.sync.ops, "pop_touched_projects", return_value=[]):
            self.assertEqual(self.sync.inbox_once(), 1)
        ack_items = self.web.ack_items[-1] if self.web.ack_items else []
        self.assertTrue(
            any(it["type"] == "topic" and it["key"] == new_topic for it in ack_items),
            f"launch ack must carry the newly opened topic item, got {ack_items}",
        )

    def test_restore_to_the_original_model_pushes_its_topic_with_the_ack_with_or_without_its_topic_key(self):
        """切回原模型 is a settings row naming its topic in ``option``: the topic's bar goes with the ack, not a full pass later."""
        self.topic(lines=())
        tfile = topic_file(self.state, TOPIC)
        moved = {**json.loads(tfile.read_text()), "harness_id": "codex", "model": "codex-model",
                 "worker_failover": worker_rules.mark({"harness_id": "claude", "model": "opus"},
                                                      {"harness_id": "codex", "model": "codex-model"},
                                                      "quota_exhausted", automatic=True, job_id=7, now=T0)}
        self.web.writes_acks = True
        self.sync.ack_items = True
        payload = {"what": "row", "kind": settings_rows.WORKER_BACKUP_RESTORE, "option": TOPIC}

        def restore(row):
            back = {key: value for key, value in moved.items() if key != "worker_failover"}
            write_json(tfile, {**back, "harness_id": "claude", "model": "opus"})
            return "done", "已切回原模型 Claude Code · Opus，下一条消息起生效。"

        for seq, topic_key in ((1, ""), (2, TOPIC)):
            write_json(tfile, moved)
            self.sync.push_once(T0 + seq * 100)
            self.assertIn("worker_failover", self.sync.topic_items[TOPIC]["data"])
            self.assertEqual(self.sync.ops.chat_for(self.state, CHAT, "settings", {"topic_key": topic_key}), CHAT)
            touched = []
            self.web.outbox.append({"seq": seq, "op_id": f"op-restore-{seq}", "kind": "settings", "topic_key": topic_key,
                                    "project_key": "", "payload": payload})
            with mock.patch.object(self.sync.ops, "run", side_effect=restore), \
                    mock.patch.object(web_collect.Collector, "build", side_effect=AssertionError("a light patch")), \
                    mock.patch.object(self.sync, "touch_soon", side_effect=touched.append):
                self.assertEqual(self.sync.inbox_once(), 1)
            ack_items = [it for it in self.web.ack_items[-1] if it["type"] == "topic"]
            self.assertEqual([it["key"] for it in ack_items], [TOPIC], topic_key)
            self.assertNotIn("worker_failover", ack_items[0]["data"])
            self.assertEqual((ack_items[0]["data"]["harness"], ack_items[0]["data"]["model"]), ("claude", "opus"))
            self.assertEqual(touched, [[TOPIC]])

        failed = {**payload, "option": "0" * 16}  # One that did not go through pushes nothing of a topic.
        self.web.outbox.append({"seq": 3, "op_id": "op-restore-3", "kind": "settings", "topic_key": "", "project_key": "",
                                "payload": failed})
        with mock.patch.object(self.sync.ops, "run", return_value=("failed", "没有这个话题")), \
                mock.patch.object(self.sync, "patch_topic", side_effect=AssertionError("nothing to patch")):
            self.assertEqual(self.sync.inbox_once(), 1)

    def test_touch_soon_starts_before_ack_http(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        order = []
        orig_touch = self.sync.touch_soon
        orig_request = self.sync.client.request

        def tracked_touch(topics):
            if TOPIC in topics:
                order.append("touch")
            return orig_touch(topics)

        def tracked_request(method, path, body=None):
            if path == "/sync/ack":
                order.append("ack")
            return orig_request(method, path, body)

        self.web.op("seen", 1, "op-touch-order", TOPIC)
        with mock.patch.object(self.sync, "touch_soon", side_effect=tracked_touch), \
                mock.patch.object(self.sync.client, "request", side_effect=tracked_request):
            self.assertEqual(self.sync.inbox_once(), 1)
        self.assertIn("touch", order)
        self.assertIn("ack", order)
        self.assertLess(order.index("touch"), order.index("ack"), f"touch_soon should precede ack HTTP, got {order}")

    def test_queue_edit_card_refresh_runs_in_after_ack_beside(self):
        self.topic(lines=())
        target = SimpleNamespace(
            job_id=7,
            message_id="web-q7",
            user_text="旧排队内容",
            prompt_text="旧排队内容",
            history_snapshot=[{"role": "user", "message_id": "web-q7", "content": "旧排队内容"}],
            history_path=self.state / "topics" / TOPIC / "history.jsonl",
            execution_lock=threading.Lock(),
            execution_started=False,
            cancelled_before_start=False,
            cancel_event=threading.Event(),
            progress={"card_id": "c-1"},
        )
        refreshed = []
        self.app.cards = SimpleNamespace(refresh_queued_request=lambda ctx, job: refreshed.append(job.job_id))
        self.sync.runtime.jobs.topic_jobs = lambda tid, chat: [target] if tid == TOPIC else []
        with mock.patch.object(web_ops, "job_stage", return_value="queued"), \
                mock.patch.object(web_ops, "is_answer_continuation", return_value=False), \
                mock.patch.object(web_ops, "upsert_job_record"), \
                mock.patch.object(web_ops.detached, "update_queued"), \
                mock.patch.object(web_ops, "update_history_message"):
            with card_lanes.collecting() as later:
                msg = self.sync.ops.queue_edit(
                    self.state, CHAT, {"op_id": "op-qe-1", "topic_key": TOPIC}, {"job_id": "7", "text": "新排队内容"},
                )
        self.assertIn("#7", msg)
        self.assertEqual(refreshed, [], "queue_edit must not call Feishu card PUT synchronously before ack")
        self.assertEqual(len(later), 1)
        self.assertTrue(later[0][2], "queue_edit card refresh should run in beside lane")
        card_lanes.run_follow_ups(later, lambda _m: None)
        self.assertEqual(refreshed, [7])

    def test_light_patch_topic_skips_full_collector_build_for_metadata_ops(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.assertIn(TOPIC, self.sync.topic_items)

        # 1) topic_pin
        topic_pins.set_pin(self.state, CHAT, TOPIC, True, at=T0 + 5)
        with mock.patch.object(web_collect.Collector, "build", side_effect=AssertionError("must not rebuild all turns")):
            self.assertEqual(self.sync.patch_topic(TOPIC, "topic_pin"), 1)
        latest = self.web.items("topic")[-1]
        self.assertEqual(latest["data"].get("pinned_at"), T0 + 5)

        # 2) topic_rename
        set_topic_title(self.state, TOPIC, "轻更新新标题")
        with mock.patch.object(web_collect.Collector, "build", side_effect=AssertionError("must not rebuild all turns")):
            self.assertEqual(self.sync.patch_topic(TOPIC, "topic_rename"), 1)
        latest = self.web.items("topic")[-1]
        self.assertEqual(latest["data"]["title"], "轻更新新标题")
        self.assertTrue(latest["data"].get("title_custom"))

        # 3) seen
        board_read.mark_seen(self.state, CHAT, TOPIC, T0 + 10)
        self.sync.shared.mark_seen(TOPIC)
        with mock.patch.object(web_collect.Collector, "build", side_effect=AssertionError("must not rebuild all turns")):
            self.assertEqual(self.sync.patch_topic(TOPIC, "seen"), 1)
        latest = self.web.items("topic")[-1]
        self.assertFalse(latest["data"]["unseen"])
        self.assertEqual(latest["data"]["tone"], "done")
        self.assertEqual((latest["data"].get("view") or {}).get("tone"), "done")

        # 4) dismiss
        self.sync.shared.mark_dismissed(TOPIC)
        with mock.patch.object(web_collect.Collector, "build", side_effect=AssertionError("must not rebuild all turns")):
            self.assertEqual(self.sync.patch_topic(TOPIC, "dismiss"), 1)
        latest = self.web.items("topic")[-1]
        self.assertEqual(latest["data"].get("board"), "")

        # 5) switch
        tfile = topic_file(self.state, TOPIC)
        tdata = json.loads(tfile.read_text())
        tdata["model"] = "claude-sonnet-4-6"
        tdata["effort"] = "high"
        write_json(tfile, tdata)
        with mock.patch.object(web_collect.Collector, "build", side_effect=AssertionError("must not rebuild all turns")):
            self.assertEqual(self.sync.patch_topic(TOPIC, "switch"), 1)
        latest = self.web.items("topic")[-1]
        self.assertEqual(latest["data"]["model"], "claude-sonnet-4-6")
        self.assertEqual((latest["data"].get("config") or {}).get("effort"), "high")

        # 6) switch across Harnesses to a default model ("") and cleared repos must not keep the old Harness's model or repos
        tdata = json.loads(tfile.read_text())
        tdata["repos"] = [{"name": "covey", "mode": "write"}]
        write_json(tfile, tdata)
        self.assertEqual(self.sync.patch_topic(TOPIC, "switch"), 1)
        self.assertTrue(self.web.items("topic")[-1]["data"].get("repos"))

        tdata["harness_id"] = "codex"
        tdata["model"] = ""
        tdata["effort"] = ""
        tdata["repos"] = []
        tdata["switches"] = [{"at": T0 + 20, "revision": 2, "from": {"harness_id": "claude"}, "to": {"harness_id": "codex"}}]
        write_json(tfile, tdata)
        with mock.patch.object(web_collect.Collector, "build", side_effect=AssertionError("must not rebuild all turns")):
            self.assertEqual(self.sync.patch_topic(TOPIC, "switch"), 1)
        latest = self.web.items("topic")[-1]["data"]
        self.assertEqual(latest["harness"], "codex")
        self.assertEqual(latest["model"], "")
        self.assertEqual(latest["model_name"], "")
        self.assertNotIn("repos", latest)


class LockThrottleArchiveAndLedgerTest(WebCase):
    def test_plugins_and_settings_locks_not_held_across_http(self):
        self.sync.page_contract = web_sync.CONTRACT_VERSION
        plugin_builder = SimpleNamespace(
            stamps=lambda: ("s1",),
            build_all=lambda: {"plugin:index": {"v": 1, "items": []}},
        )
        self.sync.ops._web_plugins = plugin_builder

        lock_during_http = {}
        concurrent_skipped = []
        entered_plugins_http = threading.Event()
        release_plugins_http = threading.Event()
        self.addCleanup(release_plugins_http.set)
        orig_request = self.sync.client.request

        def spy_request(method, path, body=None):
            items = (body or {}).get("items") or []
            keys = {it.get("key") for it in items}
            if "plugin:index" in keys:
                lock_during_http["plugins"] = self.sync.plugins_lock.locked()
                entered_plugins_http.set()
                release_plugins_http.wait(2.0)
            if web_sync.SETTINGS_KEY in keys:
                lock_during_http["settings"] = self.sync.settings_lock.locked()
            return orig_request(method, path, body)

        with mock.patch.object(self.sync.client, "request", side_effect=spy_request):
            t = threading.Thread(target=self.sync.push_plugins, kwargs={"full": True}, daemon=True)
            t.start()
            self.assertTrue(entered_plugins_http.wait(2.0))
            # While thread 1 is inside HTTP upsert, thread 2 must NOT see plugins_lock held or log skipped.
            logs_before = len(self.logs)
            self.sync.push_plugins(full=False)
            concurrent_skipped.extend(line for line in self.logs[logs_before:] if "plugins skipped" in line)
            release_plugins_http.set()
            t.join(5.0)

            self.sync.settings_due = True
            with mock.patch.object(
                self.sync,
                "settings_items",
                return_value=[web_sync.item("settings", web_sync.SETTINGS_KEY, {"v": 1}, ver=1)],
            ):
                self.sync.push_settings(CHAT, T0, full=True)

        self.assertIs(lock_during_http.get("plugins"), False, "plugins_lock must be released before HTTP upsert")
        self.assertIs(lock_during_http.get("settings"), False, "settings_lock must be released before HTTP upsert")
        self.assertEqual(concurrent_skipped, [], f"must not log plugins skipped during HTTP: {concurrent_skipped}")

    def test_plugins_lock_not_held_during_build_all_and_pass_tick_coalesces(self):
        self.sync.page_contract = web_sync.CONTRACT_VERSION
        entered_build = threading.Event()
        release_build = threading.Event()
        self.addCleanup(release_build.set)
        lock_during_build = {}
        build_calls = []

        def slow_build_all():
            build_calls.append(1)
            lock_during_build["plugins"] = self.sync.plugins_lock.locked()
            entered_build.set()
            release_build.wait(2.0)
            return {"plugin:index": {"v": 1, "items": []}}

        self.sync.ops._web_plugins = SimpleNamespace(stamps=lambda: ("s1",), build_all=slow_build_all)

        t = threading.Thread(target=self.sync.push_plugins, kwargs={"force": True}, daemon=True)
        t.start()
        self.assertTrue(entered_build.wait(2.0))
        logs_before = len(self.logs)
        # Background pass tick during slow disk build must coalesce cleanly without logging plugins skipped.
        self.assertEqual(self.sync.push_plugins(full=False), 0)
        skipped = [line for line in self.logs[logs_before:] if "plugins skipped" in line]
        release_build.set()
        t.join(5.0)

        self.assertIs(lock_during_build.get("plugins"), False, "plugins_lock must not be held during builder.build_all()")
        self.assertEqual(skipped, [], f"background pass tick must coalesce without logging skipped: {skipped}")
        self.assertEqual(len(build_calls), 1, "background pass tick should not trigger duplicate concurrent build_all()")

    def test_heard_throttles_traces_and_checkpoints_but_not_jobs_or_questions(self):
        clock = [100.0]
        with mock.patch.object(app_web.time, "monotonic", side_effect=lambda: clock[0]):
            self.sync._last_stream_wake = 100.0
            self.sync.wake.clear()

            clock[0] = 100.2
            self.sync.heard("traces", "j1.jsonl")
            self.assertFalse(self.sync.wake.is_set(), "traces within throttle window must not wake push_hot at 4Hz")
            self.sync.heard("checkpoints", "j1.json")
            self.assertFalse(self.sync.wake.is_set(), "checkpoints within throttle window must not wake push_hot at 4Hz")

            # jobs and questions stay immediate (0.25s HOT_GAP)
            self.sync.heard("jobs", "j1.json")
            self.assertTrue(self.sync.wake.is_set(), "jobs must still wake immediately")
            self.sync.wake.clear()

            self.sync.heard("questions", "q1.json")
            self.assertTrue(self.sync.wake.is_set(), "questions must still wake immediately")
            self.sync.wake.clear()

            # Once throttle interval (1.0-1.5s) elapses, traces wakes once and resets window
            clock[0] = 101.6
            self.sync.heard("traces", "j1.jsonl")
            self.assertTrue(self.sync.wake.is_set(), "traces after throttle window should wake")
            self.sync.wake.clear()
            clock[0] = 101.8
            self.sync.heard("traces", "j1.jsonl")
            self.assertFalse(self.sync.wake.is_set(), "subsequent trace inside new window stays throttled")

    def test_push_archive_skips_rehash_and_pass_once_skips_unchanged_version(self):
        self.sync.page_contract = web_sync.CONTRACT_VERSION
        archived = {"a" * 32: T0 - 40 * 86400}
        self.assertEqual(self.sync.push_archive(CHAT, archived), 1)
        with mock.patch.object(web_sync, "rev", side_effect=AssertionError("unchanged archive must not re-serialize")):
            self.assertEqual(self.sync.push_archive(CHAT, archived), 0)

    def test_ledger_readonly_skips_disk_and_wal_avoids_full_inbox_rewrites(self):
        base_url = self.web.server.base_url
        ledger = web_sync.Ledger(self.state, base_url)
        # Initial write creates inbox.json once
        ledger.take("op-0", 1)
        ledger.finish("op-0", "done", "ok")
        ledger.acked(["op-0"])

        # Subsequent writes append to WAL instead of rewriting full inbox.json every time
        with mock.patch.object(web_sync, "write_json", wraps=web_sync.write_json) as spy_full:
            for idx in range(2, 22):
                op_id = f"op-{idx}"
                ledger.take(op_id, idx)
                ledger.finish(op_id, "done", f"msg-{idx}")
                ledger.acked([op_id])
            self.assertEqual(
                spy_full.call_count,
                0,
                f"20 normal write ops should append WAL instead of rewriting full inbox.json (got {spy_full.call_count})",
            )

        # Fresh Ledger instance replays snapshot + WAL accurately
        reloaded = web_sync.Ledger(self.state, base_url)
        self.assertEqual(reloaded.after(), 21)
        self.assertEqual(reloaded.get("op-21")["state"], "done")
        self.assertTrue(reloaded.get("op-21")["acked"])

        # Read-only ops (persist=False) write neither inbox.json nor WAL
        wal_path = self.state / web_sync.FOLDER / web_sync.LEDGER_WAL
        wal_before = wal_path.stat().st_size if wal_path.exists() else 0
        with mock.patch.object(web_sync, "write_json", side_effect=AssertionError("readonly must not write inbox.json")):
            ledger.take("ro-1", 22, persist=False)
            ledger.finish("ro-1", "done", "steps", persist=False)
            ledger.acked(["ro-1"], persist=False)
        wal_after = wal_path.stat().st_size if wal_path.exists() else 0
        self.assertEqual(wal_after, wal_before, "readonly ops must not write WAL either")
        self.assertEqual(ledger.get("ro-1")["state"], "done")

    def test_batches_and_ack_fits_reuse_cached_item_size_without_json_dumps(self):
        items = [web_sync.item("turn", f"t:{i}", {"body": "测试内容" * 10, "seq": i}) for i in range(5)]
        with mock.patch.object(web_sync.json, "dumps", side_effect=AssertionError("should reuse cached size")):
            groups = web_sync.batches(items, 1_000_000)
            fits = web_sync.ack_fits(items)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 5)
        self.assertTrue(fits)


if __name__ == "__main__":
    unittest.main()
