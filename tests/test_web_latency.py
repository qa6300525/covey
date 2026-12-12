"""网页写操作的回执与同步不等无关的事 (2026-12-01 T1083, app/web/web_sync.py): what an operation changed rides on its ack when the page
writes it there (K5), each operation pushes before its ack only what the page reads with its done, a post holds the reads of its own
topics and no other thread's posting, the touch builds only the topics the page acted on, and the quick look reads a project or a
live turn's trace again only when its file changed."""
from __future__ import annotations

import threading
import time
from unittest import mock

from covey.app.web import web_collect as app_collect
from covey.app.web import web_sync as app_web
from covey.app.web.web_collect import Collector, Shared
from covey.app.web.web_push_client import WebError
from covey.core import projects, web_sync
from covey.core.state import write_json

from test_web_sync import CHAT, OTHER, T0, TOPIC, WebCase
from test_project_lead import LEAD as LEAD_, PID as PID_


class ContractTest(WebCase):
    def test_skip_names_the_lowest_seqs_and_nothing_else(self):
        self.assertEqual(web_sync.skip_param([]), "")
        self.assertEqual(web_sync.skip_param([3, 1, 2, 2, True, -1, "4"]), "&skip=1,2,3")
        many = web_sync.skip_param(range(1, 200))
        self.assertEqual(len(many.split("=")[1].split(",")), web_sync.SKIP_MOST)

    def test_an_ack_carries_ten_items_and_256_kib_at_most(self):
        small = [web_sync.item("settings", str(n), {"a": n}) for n in range(10)]
        self.assertTrue(web_sync.ack_fits(small))
        self.assertFalse(web_sync.ack_fits(small + small[:1]))
        self.assertFalse(web_sync.ack_fits([web_sync.item("settings", "x", {"a": "y" * (300 * 1024)})]))
        self.assertTrue(web_sync.ack_took({"ok": True, "updated": 1, "items_upserted": 0}))
        self.assertFalse(web_sync.ack_took({"ok": True, "updated": 1}))  # An older page.
        self.assertFalse(web_sync.ack_knows({"ok": True, "updated": 1}))
        self.assertFalse(web_sync.ack_took({"items_upserted": True}))
        failed = {"ok": True, "updated": 1, "items_error": "items 最多 10 条"}  # It knows them, wrote none: the ack itself is kept.
        self.assertEqual((web_sync.ack_took(failed), web_sync.ack_knows(failed)), (False, True))


class AckItemsTest(WebCase):
    """K5: 看过 on a topic whose result was not seen: the topic item the page has, unseen no more, goes with the ack."""

    def seen(self, seq):
        self.web.op("seen", seq, f"op-s{seq}", TOPIC)
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done")

    def unseen_again(self):
        """The page has the topic as a result not seen (its item kept as posted), whatever the board says now."""
        kept = self.sync.topic_items[TOPIC]
        made = web_sync.item("topic", TOPIC, {**kept["data"], "unseen": True, "tone": "result"})
        self.sync.topic_items[TOPIC] = made
        self.sync.sent[("topic", TOPIC)] = made["rev"]

    def test_a_page_that_writes_what_an_ack_carries_gets_it_there_alone_once_known(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.assertTrue(self.web.items("topic")[-1]["data"]["unseen"])
        self.web.writes_acks = True
        before = len(self.web.upserts)
        self.seen(1)  # Not known yet: the item goes by /sync/upsert as before, a copy on the ack, whose answer says the page wrote it.
        direct = [each for batch in self.web.upserts[before:] if not batch.get("ack") for each in batch["items"]]
        self.assertEqual([(each["key"], each["data"]["unseen"], each["data"]["tone"]) for each in direct], [(TOPIC, False, "done")])
        self.assertEqual([each["key"] for each in self.web.ack_items[-1]], [TOPIC])
        self.assertIs(self.sync.ack_items, True)
        self.unseen_again()
        before = len(self.web.upserts)
        self.seen(2)
        direct = [batch for batch in self.web.upserts[before:] if not batch.get("ack")]
        self.assertEqual(direct, [])  # On the ack alone.
        carried, = self.web.ack_items[-1]
        self.assertEqual((carried["key"], carried["data"]["unseen"]), (TOPIC, False))
        self.assertTrue(any(line.startswith("web op seen seq=2 ") and line.endswith("items=1") for line in self.logs))
        self.assertEqual(self.sync.sent[("topic", TOPIC)], carried["rev"])
        self.assertGreater(carried.get("ver", 0), 0)

    def test_an_older_page_gets_them_by_upsert_and_is_asked_again_only_later(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.seen(1)
        self.assertIs(self.sync.ack_items, False)
        self.assertTrue(self.web.items("topic")[-1]["data"]["unseen"] is False)
        self.unseen_again()
        self.seen(2)
        self.assertEqual(len(self.web.ack_items), 1)  # Not asked again before ACK_PROBE_SECONDS.
        self.assertFalse(self.web.items("topic")[-1]["data"]["unseen"])

    def test_items_an_ack_did_not_get_there_with_go_up_after_it(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.sync.ack_items = True
        real = self.sync.client.request

        def request(method, path, body=None):
            if path.startswith("/sync/ack") and body.get("items"):
                raise WebError("http 502", 502)
            return real(method, path, body)
        with mock.patch.object(self.sync.client, "request", side_effect=request):
            self.web.op("seen", 1, "op-s1", TOPIC)
            self.sync.inbox_once()
        self.assertFalse(self.web.items("topic")[-1]["data"]["unseen"])  # Posted on its own once the ack failed.
        self.assertTrue(any("ack failed" in line for line in self.logs))

    def test_a_page_that_could_not_write_them_gets_them_by_upsert_after_the_ack(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.sync.ack_items = True
        real = self.sync.client.request

        def request(method, path, body=None):
            answer = real(method, path, body)
            return {**answer, "items_error": "写条目出错"} if path.startswith("/sync/ack") else answer
        with mock.patch.object(self.sync.client, "request", side_effect=request):
            self.web.op("seen", 1, "op-s1", TOPIC)
            self.sync.inbox_once()
        self.assertFalse(self.web.items("topic")[-1]["data"]["unseen"])  # Posted on its own after the ack.
        self.assertIs(self.sync.ack_items, True)  # It knows them: the next ones ride on the ack again.
        self.assertTrue(any("ack items not written" in line for line in self.logs))

    def test_seen_op_followed_by_touch_once_does_not_revert_unseen(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.assertTrue(self.web.items("topic")[-1]["data"]["unseen"])
        self.web.writes_acks = True
        self.seen(1)
        self.assertFalse(self.web.items("topic")[-1]["data"]["unseen"])
        self.assertEqual(self.web.items("topic")[-1]["data"]["tone"], "done")
        # touch_once runs before the next quick look's read_board: it must keep unseen=False.
        self.sync.touch_once(T0 + 1)
        self.assertFalse(self.web.items("topic")[-1]["data"]["unseen"])
        self.assertEqual(self.web.items("topic")[-1]["data"]["tone"], "done")

    def test_seen_op_after_restart_without_topic_items_clears_unseen_via_touch_once(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.assertTrue(self.web.items("topic")[-1]["data"]["unseen"])
        # Simulate Bridge restart: sent.json is loaded, but in-memory topic_items is empty.
        self.sync.topic_items.clear()
        self.seen(1)
        self.sync.touch_once(T0 + 1)
        self.assertFalse(self.web.items("topic")[-1]["data"]["unseen"])
        self.assertEqual(self.web.items("topic")[-1]["data"]["tone"], "done")

    def test_stale_file_cache_history_is_bypassed_when_done_job_has_no_reply_turn(self):
        import json
        from covey.core import file_cache
        from covey.core.jobs import upsert_job_record
        self.addCleanup(file_cache.reset)
        self.topic(status="running", lines=(("user", "请检查"),))
        file_cache.enable()
        with file_cache.reading():
            self.sync.push_once(T0)
        # External detached runner appends reply line 2 without going through file_cache, then marks job done.
        history = self.state / "topics" / TOPIC / "history.jsonl"
        with history.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "role": "assistant", "content": "第5轮完整回复", "job_id": 7,
                "time": "2026-12-05T15:58:44+08:00",
            }, ensure_ascii=False) + "\n")
        upsert_job_record(self.state, f"k-{TOPIC[:4]}", status="done", delivery_ok=True,
                          updated_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(T0 + 5)))
        with file_cache.reading():
            self.sync.push_hot(T0 + 6)
        topic_data = self.web.items("topic")[-1]["data"]
        turns = [each["data"] for each in self.web.items("turn") if each["data"].get("topic_key") == TOPIC]
        self.assertEqual(topic_data["last_seq"], 2)
        self.assertTrue(any(t.get("seq") == 2 and t.get("role") == "agent" and "第5轮完整回复" in t.get("body", "") for t in turns))

    def test_collect_hot_pushes_quiet_topic_when_read_board_clears_unseen(self):
        from covey.core.topic_seen import record_reads
        self.topic(lines=())
        now = max(T0, time.time())
        self.sync.push_once(now)
        self.sync.push_hot(now + 1)
        self.assertTrue(self.web.items("topic")[-1]["data"]["unseen"])
        record_reads(self.state, {TOPIC: now + 10}, now=now + 10)
        self.sync.push_hot(now + app_collect.BOARD_SECONDS + 15)
        self.assertFalse(self.web.items("topic")[-1]["data"]["unseen"])
        self.assertEqual(self.web.items("topic")[-1]["data"]["tone"], "done")

    def test_the_inbox_says_once_whether_the_page_skips(self):
        release = threading.Event()
        self.web.waited, self.web.skips = True, True
        self.web.op("say", 1, "op-k1", TOPIC, text="a")
        with mock.patch.object(app_web, "OP_WAIT", 0), mock.patch.object(self.sync.ops, "run",
                                                                          side_effect=lambda row: release.wait(5) and ("done", "ok")):
            self.sync.inbox_once()
            self.sync.inbox_once()
            self.sync.inbox_once()
            release.set()
        self.assertEqual([line for line in self.logs if line.startswith("web sync inbox:")],
                         ["web sync inbox: the page skips what is still being done"])

    def test_one_that_never_got_there_is_the_pages_no_more(self):
        each = web_sync.item("settings", web_sync.TIDY_KEY, {"a": 1})
        self.sync.sent[("settings", web_sync.TIDY_KEY)] = each["rev"]
        self.sync.tidy_stamps = ("x",)
        self.sync.unbundle([each])
        self.assertNotIn(("settings", web_sync.TIDY_KEY), self.sync.sent)
        self.assertIsNone(self.sync.tidy_stamps)
        self.assertTrue(self.sync.settings_due)

    def test_a_newer_settings_build_goes_immediately_and_supersedes_older_ack_bundle(self):
        self.sync.ack_items = True
        bundle = app_web.AckBundle("ack")
        self.sync.bundle_local.bundle = bundle
        try:
            older = web_sync.item("settings", web_sync.TIDY_KEY, {"a": 1}, ver=100)
            self.assertTrue(self.sync.upsert({"items": [older], "deleted": []}).get("bundled"))
            with self.sync.backlog_lock:
                self.sync.mark_sent([older])
        finally:
            self.sync.bundle_local.bundle = None
        newer = web_sync.item("settings", web_sync.TIDY_KEY, {"a": 2}, ver=200)
        done = threading.Event()
        threading.Thread(target=lambda: (self.sync.post_batch([newer]), done.set()), daemon=True).start()
        self.assertTrue(done.wait(1.0))  # No blocking wait: monotonic ver protects ordering.
        self.assertEqual(self.web.items("settings")[-1]["data"], {"a": 2})
        self.assertEqual(self.sync.sent_ver[("settings", web_sync.TIDY_KEY)], 200)
        # When the older ack builds its payload, the superseded ver=100 item is omitted.
        self.sync.ledger = web_sync.Ledger(self.state, self.sync.client.settings().base_url)
        self.sync.ledger.take("op-tidy", 1)
        self.sync.ledger.finish("op-tidy", "done", "ok")
        self.sync.ack("tidy_decide", 1, "op-tidy", "done", self.sync.ledger, bundle)
        self.assertEqual(self.web.ack_items, [])


class BeforeAckTest(WebCase):
    """Each operation pushes before its ack what the page reads with its done, and nothing else (T1083: a setting pushed the
    settings, the tidy list and the memory one after the other, 3.5-6.6 s at p90)."""

    def pushes(self, kind, row=None):
        names = ("push_settings", "push_tidy", "push_memory", "push_memory_center", "push_home_files", "push_upgrade",
                 "push_quota", "push_schedules")
        mocks = {name: mock.patch.object(self.sync, name, return_value=0) for name in names}
        started = {name: patch.start() for name, patch in mocks.items()}
        try:
            self.sync.before_ack(kind, row)
        finally:
            for patch in mocks.values():
                patch.stop()
        return sorted(name for name, made in started.items() if made.called)

    def test_each_kind_pushes_its_own(self):
        self.assertEqual(self.pushes("settings", {"payload": {"what": "proxy"}}), ["push_settings"])
        self.assertEqual(self.pushes("settings", {"payload": {"what": "home_file_save"}}), ["push_home_files", "push_settings"])
        self.assertEqual(self.pushes("settings", {"payload": {"what": "role_rule_save"}}), ["push_home_files", "push_settings"])
        self.assertEqual(self.pushes("tidy_decide"), ["push_tidy"])
        self.assertEqual(self.pushes("memory_edit"), ["push_memory_center"])
        self.assertEqual(self.pushes("launch"), [])
        self.assertEqual(self.pushes("upgrade"), ["push_upgrade"])
        self.assertEqual(self.pushes("quota_refresh"), ["push_quota"])
        self.assertEqual(self.pushes("schedule_save"), ["push_schedules"])

    def test_what_is_left_to_the_pass_is_due_there(self):
        self.sync.settings_due, self.sync.tidy_stamps, self.sync.memory_stamps = False, ("t",), ("m",)
        self.pushes("launch")
        self.assertTrue(self.sync.settings_due)  # What the next launch preselects.
        self.pushes("memory_edit")
        self.assertIsNone(self.sync.memory_stamps)  # The 记忆 tab of v37, the pass's next step.
        self.sync.tidy_stamps, self.sync.memory_stamps = ("t",), ("m",)
        self.pushes("settings", {"payload": {"what": "proxy"}})
        self.assertEqual((self.sync.tidy_stamps, self.sync.memory_stamps), (("t",), ("m",)))
        self.pushes("settings", {"payload": {"what": "row"}})  # A row of 配置 may move them: the pass looks again.
        self.assertEqual((self.sync.tidy_stamps, self.sync.memory_stamps), (None, None))


class MonotonicVerTest(WebCase):
    """Monotonic ``ver`` replaces blocking per-topic claims: concurrent posts proceed freely without waiting, while stale reads never roll back local or server state."""

    def test_ver_clock_is_strictly_monotonic_even_when_wall_clock_steps_back(self):
        ticks = iter([1796500000.5, 1796500000.5, 1796500000.1, 1796500001.0])
        clock = web_sync.VerClock(clock=lambda: next(ticks))
        got = [clock.next() for _ in range(4)]
        self.assertEqual(got, sorted(got))
        self.assertEqual(len(set(got)), 4)
        self.assertLess(got[-1], (1 << 53) - 1)  # Fits JS Number.MAX_SAFE_INTEGER.

    def test_stale_ver_cannot_overwrite_newer_sent_ver_or_topic_items(self):
        newer = web_sync.item("topic", TOPIC, {"title": "新"}, ver=500)
        older = web_sync.item("topic", TOPIC, {"title": "旧"}, ver=300)
        self.assertEqual(self.sync.post_batch([newer]), 1)
        self.assertEqual(self.sync.post_batch([older]), 1)
        self.assertEqual(self.sync.sent_ver[("topic", TOPIC)], 500)
        self.assertEqual(self.sync.sent[("topic", TOPIC)], newer["rev"])
        self.assertEqual(self.sync.topic_items[TOPIC]["data"]["title"], "新")
        with self.sync.backlog_lock:
            self.assertEqual(self.sync.stamp_group_items([(TOPIC, 400, [older])]), [])

    def test_the_touch_goes_up_beside_a_quick_looks_long_batch(self):
        self.topic()
        self.sync.load_sent()
        gate, real = threading.Event(), self.sync.client.request
        self.addCleanup(gate.set)

        def slow(method, path, body=None):
            if path.startswith("/sync/upsert") and any(each["key"] == "slow-batch" for each in body.get("items") or ()):
                gate.wait(5)
            return real(method, path, body)
        batch = [web_sync.item("topic", "slow-batch", {"title": "x"}, ver=100)]
        with mock.patch.object(self.sync.client, "request", side_effect=slow):
            worker = threading.Thread(target=self.sync.post_batch, args=(batch,), daemon=True)
            worker.start()
            time.sleep(0.1)
            self.sync.touch_soon([TOPIC])
            began = time.monotonic()
            self.assertGreater(self.sync.touch_once(T0 + 1), 0)
            self.assertLess(time.monotonic() - began, 3)  # Not behind the other topic's batch.
            gate.set()
            worker.join(5)

    def test_ver_clock_persists_max_ver_floor_across_restart_even_when_wall_clock_steps_back(self):
        import json
        from covey.core import http_upstream
        self.topic()
        self.assertGreater(self.sync.push_once(T0), 0)
        sent_path = self.state / "web" / "sent.json"
        saved = json.loads(sent_path.read_text(encoding="utf-8"))
        floor = saved.get("max_ver", 0)
        self.assertGreater(floor, 0)
        # Simulate restart with wall clock stepped back 1 hour: next ver must stay strictly above persisted floor.
        again = app_web.WebSync(self.runtime, self.env)
        again.client.opener = http_upstream.opener(direct=True)
        again.ver_clock._clock = lambda: T0 - 3600
        self.assertGreater(again.ver_clock.next(), floor)
        # Even when sent.json is older than 24h (so sent rows are dropped), same base_url still restores max_ver floor.
        write_json(sent_path, {**saved, "since": T0 - 100_000, "max_ver": floor + 5000})
        expired = app_web.WebSync(self.runtime, self.env)
        expired.client.opener = http_upstream.opener(direct=True)
        expired.ver_clock._clock = lambda: T0 - 7200
        expired.load_sent(T0)
        self.assertGreater(expired.ver_clock.next(), floor + 5000)

    def test_prune_ver_maps_cleans_inactive_entries_without_evicting_active_ones(self):
        base_mono = 10_000.0
        with mock.patch("covey.app.web.web_sync.time.monotonic", return_value=base_mono):
            active_item = web_sync.item("topic", TOPIC, {"title": "活跃"}, ver=500)
            dead_item = web_sync.item("topic", "dead-topic", {"title": "已删"}, ver=700)
            self.sync.post_batch([active_item, dead_item])
            with self.sync.backlog_lock:
                self.sync.whose_ver[TOPIC] = 500
                self.sync.whose_ver_at[TOPIC] = base_mono
                self.sync.whose_ver["dead-topic"] = 700
                self.sync.whose_ver_at["dead-topic"] = base_mono
                self.sync.sent_ver[("collab", "c-live")] = 800
                self.sync.sent_ver_at[("collab", "c-live")] = base_mono
                self.sync.whose_ver["collab:c-live"] = 800
                self.sync.whose_ver_at["collab:c-live"] = base_mono
                with self.sync.shared.lock:
                    self.sync.shared.pushed_collabs.add("c-live")
                # Simulate dead-topic deleted from sent and topic_items.
                self.sync.sent.pop(("topic", "dead-topic"), None)
                self.sync.topic_items.pop("dead-topic", None)
                self.assertEqual(self.sync.prune_ver_maps(clock=base_mono + 10.0), 0)
                self.assertIn(("topic", "dead-topic"), self.sync.sent_ver)
                self.assertIn("dead-topic", self.sync.whose_ver)
                removed = self.sync.prune_ver_maps(clock=base_mono + app_web.VER_KEEP_SECONDS + 1.0)
                self.assertGreaterEqual(removed, 2)
                self.assertNotIn(("topic", "dead-topic"), self.sync.sent_ver)
                self.assertNotIn("dead-topic", self.sync.whose_ver)
                self.assertIn(("topic", TOPIC), self.sync.sent_ver)
                self.assertIn(TOPIC, self.sync.whose_ver)
                self.assertIn(("collab", "c-live"), self.sync.sent_ver)
                self.assertIn("collab:c-live", self.sync.whose_ver)

    def test_patch_topic_reads_fresh_disk_instead_of_stamping_stale_cache_with_new_ver(self):
        from covey.core.topics import set_topic_title
        self.topic(lines=())
        self.sync.push_once(T0)
        # Update title on disk while leaving stale cached dict in topic_items.
        set_topic_title(self.state, TOPIC, "磁盘最新标题")
        stale = self.sync.topic_items[TOPIC]
        self.sync.topic_items[TOPIC] = web_sync.item("topic", TOPIC, {**stale["data"], "title": "旧缓存标题"})
        self.sync.shared.mark_seen(TOPIC)
        self.assertEqual(self.sync.patch_topic(TOPIC, "seen"), 1)
        latest = self.web.items("topic")[-1]
        self.assertEqual(latest["data"]["title"], "磁盘最新标题")
        self.assertFalse(latest["data"]["unseen"])
        self.assertEqual(latest["data"]["tone"], "done")
        self.assertEqual((latest["data"].get("view") or {}).get("tone"), "done")

    def test_patch_projects_reads_fresh_disk_and_never_mutates_shared_project_cache(self):
        pid = "p123456789ab"
        projects.create(self.state, {
            "id": pid, "chat_id": CHAT, "name": "旧专项名", "goal": "目标",
            "state": projects.ACTIVE, "created_at": T0, "updated_at": T0,
        })
        self.sync.push_once(T0)
        cached_before = self.sync.shared.project_rows.get(pid)
        projects.set_name(self.state, pid, "新专项名")
        self.assertEqual(self.sync.patch_projects([pid], "project_rename"), 1)
        latest = next(item for item in reversed(self.web.items("project")) if item["key"] == pid)
        self.assertEqual(latest["data"]["title"], "新专项名")
        self.assertGreater(latest.get("ver", 0), 0)
        cached_after = self.sync.shared.project_rows.get(pid)
        self.assertIsNotNone(cached_after)
        self.assertNotIn("avatar", cached_after[1]["data"])
        if cached_before is not None:
            self.assertNotEqual(cached_before[1]["data"].get("title"), "新专项名")

    def test_patch_projects_reads_only_the_projects_it_was_given(self):
        """Before an operation's ack only the projects it changed are read, not every project of the chat."""
        pid = "p123456789ab"
        projects.create(self.state, {"id": pid, "chat_id": CHAT, "name": "专项", "goal": "目标", "state": projects.DONE,
                                     "created_at": T0, "updated_at": T0})
        with mock.patch.object(projects, "records", side_effect=AssertionError("every project read")):
            self.assertEqual(self.sync.patch_projects([pid, "nosuchproject"], "reopen"), 1)
        self.assertEqual([item["data"]["status"] for item in self.web.items("project") if item["key"] == pid], ["做完"])
        projects.create(self.state, {"id": "p0000000000f", "chat_id": "oc_other", "name": "别人的", "created_at": T0})
        self.assertEqual(self.sync.patch_projects(["p0000000000f"], "reopen"), 0)  # Not of this chat.

    def test_stamp_group_items_passes_aba_same_rev_while_different_rev_is_inflight(self):
        item_a = web_sync.item("topic", TOPIC, {"title": "状态A"}, ver=100)
        item_b = web_sync.item("topic", TOPIC, {"title": "状态B"}, ver=200)
        self.assertEqual(self.sync.post_batch([item_a]), 1)
        entered, gate, real = threading.Event(), threading.Event(), self.sync.client.request
        self.addCleanup(gate.set)

        def slow(method, path, body=None):
            if path.startswith("/sync/upsert") and any(each["rev"] == item_b["rev"] for each in body.get("items") or ()):
                entered.set()
                gate.wait(5)
            return real(method, path, body)

        with mock.patch.object(self.sync.client, "request", side_effect=slow):
            worker = threading.Thread(target=self.sync.post_batch, args=([item_b],), daemon=True)
            worker.start()
            self.assertTrue(entered.wait(2.0))
            with self.sync.backlog_lock:
                aba = self.sync.stamp_group_items([(TOPIC, 300, [item_a])])
            self.assertEqual(len(aba), 1)
            self.assertEqual((aba[0]["rev"], aba[0]["ver"]), (item_a["rev"], 300))
            gate.set()
            worker.join(5)


class TouchTest(WebCase):
    def test_the_touch_logs_from_the_operation_done_to_its_topic_on_the_page(self):
        self.topic()
        self.sync.load_sent()
        self.web.op("seen", 1, "op-t1", TOPIC)
        self.sync.inbox_once()
        self.sync.touch_once(T0 + 2)
        line = next(line for line in self.logs if line.startswith("web op seen seq=1 touch="))
        self.assertTrue(line.endswith("ms"))
        self.assertEqual(self.sync.touch_marks, {})

    def test_a_touch_takes_the_projects_the_quick_look_just_read(self):
        self.topic()
        self.sync.push_once(T0)
        reads = []
        real = Shared.project_records

        def counted(shared, state, chat=None):
            reads.append(chat)
            return real(shared, state, chat)
        with mock.patch.object(Shared, "project_records", counted):
            self.sync.touch_soon([TOPIC])
            self.sync.touch_once(T0 + 1)
            self.assertEqual(reads, [])  # The quick look's, a moment old.
            with self.sync.shared.lock:
                self.sync.shared.generation += 1  # An operation on a project since.
            self.sync.touch_soon([TOPIC])
            self.sync.touch_once(T0 + 2)
            self.assertEqual(reads, [CHAT])
            with mock.patch.object(app_collect, "TOUCH_REUSE_SECONDS", -1):  # Too old.
                self.sync.touch_soon([TOPIC])
                self.sync.touch_once(T0 + 3)
            self.assertEqual(reads, [CHAT, CHAT])

    def test_an_operation_on_a_project_has_the_touch_read_them_again(self):
        self.sync.ledger = web_sync.Ledger(self.state, self.web.server.base_url)
        with mock.patch.object(self.sync.ops, "run", return_value=("done", "ok")):
            self.sync.do_op({"op_id": "op-p1", "seq": 1, "kind": "project_stop", "project_key": "p" * 12}, time.time())
            self.assertEqual(self.sync.shared.generation, 1)
            self.sync.do_op({"op_id": "op-p2", "seq": 2, "kind": "seen", "topic_key": TOPIC}, time.time())
        self.assertEqual(self.sync.shared.generation, 1)  # 看过 changes no project.


class ReadCacheTest(WebCase):
    def test_a_project_is_read_again_only_when_its_file_changed(self):
        pid = "a1b2c3d4e5f6"
        path = projects.folder(self.state) / f"{pid}.json"
        write_json(path, {"id": pid, "chat_id": CHAT, "title": "一", "created_at": 1})
        shared = Shared()
        with mock.patch.object(app_collect, "read_object", wraps=app_collect.read_object) as read:
            self.assertEqual([r["title"] for r in shared.project_records(self.state, CHAT)], ["一"])
            self.assertEqual([r["title"] for r in shared.project_records(self.state, CHAT)], ["一"])
            self.assertEqual(read.call_count, 1)
            write_json(path, {"id": pid, "chat_id": CHAT, "title": "二", "created_at": 1})
            self.assertEqual([r["title"] for r in shared.project_records(self.state, CHAT)], ["二"])
            self.assertEqual(read.call_count, 2)
            with mock.patch.object(app_collect, "PROJECTS_SECONDS", -1):  # Every record read again at least this often.
                shared.project_records(self.state, CHAT)
            self.assertEqual(read.call_count, 3)
        self.assertEqual(shared.project_records(self.state, "oc_other"), [])
        with mock.patch.object(app_collect, "read_object", return_value={}) as broken:  # Read as nothing a moment: read again.
            write_json(path, {"id": pid, "chat_id": CHAT, "title": "三", "created_at": 1})
            self.assertEqual(shared.project_records(self.state, CHAT), [])
        self.assertEqual([r["title"] for r in shared.project_records(self.state, CHAT)], ["三"])
        self.assertEqual(broken.call_count, 1)
        self.assertEqual([r["id"] for r in shared.project_records(self.state)], [pid])

    def test_a_live_turns_trace_is_read_again_only_when_it_moved(self):
        from covey.core.trace_store import trace_path
        job = {"key": "k-live", "job_id": 3, "status": "running", "topic_id": TOPIC, "chat_id": CHAT}
        path = trace_path(self.state, "k-live")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
        collector = Collector(self.env, None, self.logs.append)
        with mock.patch.object(app_collect, "load_trace", return_value={"steps": {}}) as load:
            collector.trace_of(self.state, job)
            collector.trace_of(self.state, job)
            self.assertEqual(load.call_count, 1)
            with path.open("a") as handle:
                handle.write("{}\n")  # A step appended.
            collector.trace_of(self.state, job)
            self.assertEqual(load.call_count, 2)
            collector.trace_of(self.state, {**job, "key": "k-none"})  # No file: read as before.
            self.assertEqual(load.call_count, 3)
            load.return_value = None  # A read that came back with nothing (the network disk a moment): not kept.
            with path.open("a") as handle:
                handle.write("{}\n")
            collector.trace_of(self.state, job)
            collector.trace_of(self.state, job)
            self.assertEqual(load.call_count, 5)


class QuickLookReadsTest(WebCase):
    """二期 (2026-12-01): what the quick look read again each second though nothing had changed, now read once it changed."""

    def counted_glob(self):
        from pathlib import Path
        real, calls = Path.glob, []

        def glob(path, pattern):
            calls.append(str(path))
            return real(path, pattern)
        return mock.patch.object(Path, "glob", glob), calls

    @staticmethod
    def settle(folder):
        """The folder as one last written a while ago (its mtime SETTLE_SECONDS and more back)."""
        import os
        old = time.time() - 60
        os.utime(folder, (old, old))

    def test_the_collaborations_folder_is_listed_again_only_when_it_changed(self):
        from covey.core import collab_records
        folder = self.state / collab_records.FOLDER
        folder.mkdir()
        cid = "a" * 24
        write_json(folder / f"{cid}.json", {"id": cid, "chat_id": CHAT, "asks": []})
        self.settle(folder)
        collector = Collector(self.env, None, self.logs.append)
        patch, calls = self.counted_glob()
        listings = lambda: len([path for path in calls if path.endswith(collab_records.FOLDER)])  # noqa: E731
        with mock.patch.dict("os.environ", {"COVEY_COLLAB": "1"}), patch:
            collector.read_collabs(self.state, CHAT)
            self.assertEqual(list(collector.collab_now), [cid])
            collector.read_collabs(self.state, CHAT)  # Nothing written since: no listing, no stat of a file.
            self.assertEqual(listings(), 1)
            other = "b" * 24
            write_json(folder / f"{other}.json", {"id": other, "chat_id": CHAT, "asks": []})  # Renamed in: the folder moved.
            collector.read_collabs(self.state, CHAT)
            self.assertEqual(sorted(collector.collab_now), [cid, other])
            write_json(folder / f"{other}.json", {"id": other, "chat_id": "oc_else", "asks": []})  # Rewritten in the same tick, maybe.
            collector.read_collabs(self.state, CHAT)  # Listed again: the last listing saw a folder too young to trust.
            self.assertEqual(list(collector.collab_now), [cid])
            self.settle(folder)
            collector.read_collabs(self.state, CHAT)
            count = listings()
            collector.read_collabs(self.state, CHAT)
            self.assertEqual(listings(), count)  # Settled again: trusted.
            with mock.patch.object(app_collect, "COLLAB_SECONDS", -1):  # Listed again at least this often, moved or not.
                collector.read_collabs(self.state, CHAT)
            self.assertEqual(listings(), count + 1)

    def test_a_folder_listed_while_young_is_listed_again(self):
        stamp = (1, int((time.time() - 0.5) * 1e9), 64)
        self.assertFalse(app_collect.settled(stamp))
        self.assertTrue(app_collect.settled((1, int((time.time() - 10) * 1e9), 64)))
        self.assertTrue(app_collect.settled(None))

    def test_the_familys_pending_questions_are_one_query(self):
        from covey.core.store import directory_store
        lead, butler = "e" * 32, app_collect.butler_topic_id(CHAT)
        for token, topic in (("tokbutler01", butler), ("toklead0001", lead), ("tokother001", TOPIC)):
            write_json(self.state / "questions" / f"{token}.json", {"token": token, "chat_id": CHAT, "topic_id": topic,
                                                                    "status": "pending", "created_at": T0, "job_id": 1})
        store = directory_store(self.state / "questions")
        real, calls = store.query, []

        def query(*args, **filters):
            calls.append(filters)
            return real(*args, **filters)
        with mock.patch.object(store, "query", side_effect=query):
            live, marks = Collector.family_live(self.state, CHAT, [butler, lead, "f" * 32])
        self.assertEqual(live, {butler, lead})  # The other topic's question is not the family's.
        self.assertEqual(calls, [{"chat_id": CHAT, "status": "pending", "readonly": True}])

    def test_topic_json_is_read_again_only_when_it_changed_and_its_project_as_topic_project_says(self):
        from covey.core.topics import topic_file
        self.topic()
        path = topic_file(self.state, TOPIC)
        collector = Collector(self.env, None, self.logs.append)
        with mock.patch.object(app_collect, "read_object", wraps=app_collect.read_object) as read:
            first, stamp = collector.kept_json(path)
            again, same = collector.kept_json(path)
            self.assertEqual((first, stamp), (again, same))
            self.assertEqual(read.call_count, 1)
            again["harness_id"] = "changed"  # A copy: what is kept stays as read.
            self.assertNotEqual(collector.kept_json(path)[0]["harness_id"], "changed")
            write_json(path, {**first, "project": {"id": "a1b2c3d4e5f6", "role": projects.MEMBER}})
            data, moved = collector.kept_json(path)
            self.assertNotEqual(moved, stamp)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(collector.kept_json(self.state / "topics" / "none" / "topic.json"), ({}, None))  # No file: no read.
            self.assertEqual(read.call_count, 2)
        for field in ({"id": "a1b2c3d4e5f6", "role": projects.MEMBER}, {"id": "a1b2c3d4e5f6", "role": projects.LEAD},
                      {"id": "BAD id", "role": projects.MEMBER}, {"id": "a1b2c3d4e5f6", "role": "guest"}, "x", None):
            write_json(path, {**first, "project": field})
            self.assertEqual(app_collect.project_of(collector.kept_json(path)[0]), projects.topic_project(self.state, TOPIC), field)

    def test_a_gist_is_read_again_only_when_it_changed(self):
        from covey.core import topic_gist
        path = topic_gist.path(self.state, TOPIC)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, {"essence": "做账单", "goal": "月底前", "updated_at": 5})
        collector = Collector(self.env, None, self.logs.append)
        with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TIDY": "suggest"}), \
                mock.patch.object(app_collect, "read_object", wraps=app_collect.read_object) as read:
            self.assertEqual(collector.kept_gist(self.state, TOPIC), Collector.gist(self.state, TOPIC))
            self.assertIsNotNone(collector.kept_gist(self.state, TOPIC))
            self.assertEqual(read.call_count, 1)  # The first kept read alone (Collector.gist reads through core/topic_gist.py).
            write_json(path, {"essence": "做报表", "updated_at": 6})
            self.assertEqual(collector.kept_gist(self.state, TOPIC)["essence"], "做报表")

    def test_later_and_drafts_are_made_again_when_their_folders_or_the_topic_moved(self):
        from covey.core import revisits
        collector = Collector(self.env, None, self.logs.append)
        made = []
        with mock.patch.dict("os.environ", {"COVEY_REVISIT": "1"}), \
                mock.patch.object(app_collect, "later_and_drafts", side_effect=lambda state, topic: made.append(topic) or {}):
            collector.look_begins(CHAT, T0)
            collector.later_of(self.state, TOPIC, ("s", 1))
            collector.later_of(self.state, TOPIC, ("s", 1))
            self.assertEqual(made, [TOPIC])
            collector.later_of(self.state, TOPIC, ("s", 2))  # topic.json moved (whether it may have one).
            self.assertEqual(made, [TOPIC, TOPIC])
            folder = self.state / revisits.FOLDER
            folder.mkdir(exist_ok=True)
            write_json(folder / f"{TOPIC}.json", {"topic_id": TOPIC})  # Its 定时回看 written: the folder moved.
            self.settle(folder)
            collector.look_begins(CHAT, T0 + 1)
            collector.later_of(self.state, TOPIC, ("s", 2))
            self.assertEqual(len(made), 3)
            with mock.patch.object(app_collect, "LATER_SECONDS", -1):
                collector.later_of(self.state, TOPIC, ("s", 2))
            self.assertEqual(len(made), 4)

    def counted_builds(self):
        real, built = Collector.topic_items, []

        def topic_items(collector, state, chat, topic, records, now):
            built.append(topic)
            return real(collector, state, chat, topic, records, now)
        return mock.patch.object(Collector, "topic_items", topic_items), built

    def test_a_hot_topic_that_only_waits_is_not_built_again_each_look(self):
        self.topic(status="waiting_user")
        self.question()
        self.sync.push_once(T0)
        self.sync.push_hot(T0 + 1)  # Hot now: built with its inputs kept.
        posted = len(self.web.upserts)
        patch, built = self.counted_builds()
        with patch:
            self.sync.push_hot(T0 + 2)
            self.assertNotIn(TOPIC, built)  # Nothing it is built from moved.
            self.assertEqual(len(self.web.upserts), posted)  # And nothing new goes up.
            self.sync.collector.touch(TOPIC)  # The page acted on it.
            self.sync.push_hot(T0 + 3)
            self.assertEqual(built.count(TOPIC), 1)
            self.sync.push_hot(T0 + 4)
            self.sync.push_hot(T0 + 5)
            self.assertEqual(built.count(TOPIC), 2)  # The first look after the touch's build is a whole one, then none.
            self.question(status="answered")  # Answered on its card: its question's record moved.
            self.sync.push_hot(T0 + 6)
            self.assertEqual(built.count(TOPIC), 3)
            self.question()
            self.sync.push_hot(T0 + 7)
            self.sync.push_hot(T0 + 8)
            count = built.count(TOPIC)
            self.sync.push_hot(T0 + 8 + app_collect.HOT_REBUILD_SECONDS + 1)  # At the latest this long after its last build.
            self.assertEqual(built.count(TOPIC), count + 1)

    def test_a_running_topic_and_a_turn_still_timing_are_built_each_look(self):
        from support.records import write_job
        self.topic(status="running")
        self.sync.push_once(T0)
        self.sync.push_hot(T0 + 1)
        patch, built = self.counted_builds()
        with patch:
            self.sync.push_hot(T0 + 2)
            self.sync.push_hot(T0 + 3)
        self.assertEqual(built.count(TOPIC), 2)
        write_job(self.state, f"k-{TOPIC[:4]}", status="waiting_user", timings={"backend_requested": T0})  # Its run goes on.
        self.question()
        self.sync.push_hot(T0 + 4)
        with patch:
            self.sync.push_hot(T0 + 5)
            self.sync.push_hot(T0 + 6)
        self.assertEqual(built.count(TOPIC), 4)

    def test_a_kept_build_never_goes_up_after_a_newer_read(self):
        self.topic(status="waiting_user")
        self.question()
        self.sync.push_once(T0)
        self.sync.push_hot(T0 + 1)
        kept = self.sync.shared.hot_prints[TOPIC]
        with self.sync.backlog_lock:
            self.sync.whose_ver[TOPIC] = kept[1] + 100  # A touch's read went up since.
        before = len(self.web.upserts)
        self.sync.sent.clear()  # Whatever the page has: the kept items are older than its newest read.
        self.sync.push_hot(T0 + 2)
        sent = [each["key"] for batch in self.web.upserts[before:] for each in batch["items"]]
        self.assertNotIn(TOPIC, sent)


class FamilyBuildTest(WebCase):
    """三期 (2026-12-01): a running lead and the butler are built every look. What their turns name of other topics (a lead's members,
    the butler's hand-ons) was read again from the network disk each time: 62% of a live look at load ~330."""

    from test_web_sync import LeadTest as _Lead
    history = _Lead.history
    conversation = _Lead.conversation

    def lead_started(self):
        events = [item["data"] for item in self.web.items("turn") if item["data"]["topic_key"] == LEAD_
                  and item["data"].get("started_topics")]
        return events[-1]["started_topics"] if events else None

    def test_a_leads_members_are_read_once_and_said_as_before(self):
        from covey.app.web import web_pairing
        from covey.core.jobs import topic_job_records
        self.conversation()
        firsts, real = [], web_pairing.first_came

        def first_came(state, member):
            firsts.append(member)
            return real(state, member)
        with mock.patch.object(web_pairing, "first_came", first_came):
            self.sync.push_once(T0)
            self.assertEqual(self.lead_started(), [{"key": OTHER, "number": 831, "title": "页面改版", "harness": "claude"}])
            self.sync.collector.touch(LEAD_)
            self.sync.push_hot(T0 + 1)
            self.sync.collector.touch(LEAD_)
            self.sync.push_hot(T0 + 2)
        self.assertEqual(firsts.count(OTHER), 1)  # Its first run never changes once there is one.
        record = projects.read_record(self.state, PID_)
        records = topic_job_records(self.state, LEAD_)
        collector = self.sync.collector
        kept = web_pairing.lead_starts(self.state, record, records, came=lambda member: collector.first_came(self.state, member),
                                       label=lambda member: collector.label_of(self.state, member),
                                       topic=lambda member: collector.kept_json(app_collect.topic_file(self.state, member))[0])
        self.assertEqual(kept, web_pairing.lead_starts(self.state, record, records))  # The reading without anything kept.
        with mock.patch.object(app_collect, "FIRST_SECONDS", -1):  # Read again at least this often.
            collector.first_came(self.state, OTHER)
        self.assertEqual(firsts.count(OTHER), 1)  # (Patched out above: the real one ran.)

    def test_a_members_title_follows_its_topic_json(self):
        from covey.core.topics import topic_file
        self.conversation()
        collector = self.sync.collector
        self.assertEqual(collector.label_of(self.state, OTHER), ("T831", "页面改版"))
        with mock.patch.object(app_collect.board_read, "topic_label", side_effect=AssertionError("kept")):
            self.assertEqual(collector.label_of(self.state, OTHER), ("T831", "页面改版"))
        data = app_collect.read_object(topic_file(self.state, OTHER))
        write_json(topic_file(self.state, OTHER), {**data, "origin": {**(data.get("origin") or {}), "title": "页面重做"}})
        self.assertEqual(collector.label_of(self.state, OTHER), ("T831", "页面重做"))

    def test_the_butlers_hand_ons_are_said_as_before_without_the_project_read_each_look(self):
        from covey.core import butler_opened
        self.topic()
        self.butler_topic()
        write_json(self.state / butler_opened.OPENED / "r1.json", {"answer": {"ok": True, "data": {}}, "at": T0, "job_key": "om_b1",
                                                                  "topic_id": TOPIC, "plan": {"harness": "claude"}})
        write_json(self.state / butler_opened.OPENED / "r2.json", {"answer": {"ok": True, "data": {}}, "at": T0 + 1, "job_key": "om_b1",
                                                                  "lead_topic_id": LEAD_, "project_id": PID_})
        self.sync.push_once(T0)
        collector, job = self.sync.collector, {"message_id": "om_b1", "job_id": 3}
        collector.read_projects(self.state, CHAT)
        default = collector.room.handed(self.state, job)
        with mock.patch.object(app_collect.projects, "read_record", side_effect=AssertionError("read again")):
            kept = collector.room.handed(self.state, job, label=lambda topic: collector.label_of(self.state, topic),
                                         project=lambda pid: collector.project_of(self.state, pid),
                                         member=lambda topic: app_collect.project_of(collector.kept_json(app_collect.topic_file(self.state, topic))[0]))
        self.assertEqual(kept, default)
        self.assertEqual([row["key"] for row in kept], [TOPIC, LEAD_])

    def test_the_kept_builds_are_those_of_the_topics_the_look_builds(self):
        self.topic(status="waiting_user")
        self.question()
        self.sync.push_once(T0)
        self.sync.push_hot(T0 + 1)
        self.assertIn(TOPIC, self.sync.shared.hot_prints)
        self.sync.shared.hot_prints["gone" * 8] = ("x", 1, [], T0 + 999)  # A topic no longer hot.
        self.sync.push_hot(T0 + 2)
        self.assertEqual(set(self.sync.shared.hot_prints), {TOPIC})


class ProjectsBuildTest(WebCase):
    def test_every_project_built_again_after_a_pass_started_a_few_a_look(self):
        records = [{"id": f"{n:012x}", "chat_id": CHAT, "name": f"P{n}", "created_at": n} for n in range(1, 6)]
        collector = Collector(self.env, None, self.logs.append)
        collector.project_items(self.state, CHAT, records)
        built = []
        real = app_collect.project_memory.entries

        def entries(state, record):
            built.append(record["id"])
            return real(state, record)
        with mock.patch.object(app_collect.project_memory, "entries", entries):
            collector.project_items(self.state, CHAT, records)
            self.assertEqual(built, [])  # Nothing changed.
            collector.project_items(self.state, CHAT, records, force={records[0]["id"]})
            self.assertEqual(built, [records[0]["id"]])
            changed = [{**records[1], "name": "改名"}, *records[2:]]
            collector.project_items(self.state, CHAT, [records[0], *changed], force=set())
            self.assertEqual(built[1:], [records[1]["id"]])  # One that changed is built at once.
            collector.project_items(self.state, CHAT, records, force=True)
            self.assertEqual(len(built), 2 + 5)

    def test_the_quick_look_spreads_them(self):
        pids = [f"{n:012x}" for n in range(1, 6)]
        for n, pid in enumerate(pids, 1):
            write_json(projects.folder(self.state) / f"{pid}.json", {"id": pid, "chat_id": CHAT, "name": f"P{n}", "created_at": n})
        self.topic()
        self.sync.push_once(T0)
        collector = self.sync.collector
        collector.projects_due = True
        forced = []
        real = Collector.project_items

        def project_items(self_, state, chat, records=None, force=False):
            forced.append(set(force) if isinstance(force, set) else force)
            return real(self_, state, chat, records, force)
        with mock.patch.object(Collector, "project_items", project_items):
            for n in range(4):
                self.sync.push_hot(T0 + 1 + n)
        self.assertTrue(all(isinstance(each, set) and len(each) <= app_collect.PROJECTS_FORCED for each in forced))
        self.assertLessEqual(set(pids), set().union(*forced))  # Every one, a few a look.
        self.assertEqual(collector.projects_left, set())

    def test_cancelled_project_is_not_forced_or_restated_every_second(self):
        pid = "c0ffee654321"
        path = projects.folder(self.state) / f"{pid}.json"
        rec = {"id": pid, "chat_id": CHAT, "name": "已取消大专项", "state": projects.CANCELLED,
               "threads": [f"t{i:031x}" for i in range(10)], "created_at": 1}
        write_json(path, rec)
        self.topic()
        self.sync.push_once(T0)
        collector = self.sync.collector
        # Warm cache once.
        collector.project_items(self.state, CHAT, [rec])
        # projects_due does not schedule an already-cached cancelled project into projects_left.
        collector.projects_due = True
        rebuilt = []
        real_entries = app_collect.project_memory.entries

        def spy_entries(state, record):
            rebuilt.append(record["id"])
            return real_entries(state, record)

        with mock.patch.object(app_collect, "project_stamp", wraps=app_collect.project_stamp) as stamped, \
                mock.patch.object(app_collect.project_memory, "entries", side_effect=spy_entries):
            self.sync.push_hot(T0 + 1)
            self.sync.push_hot(T0 + 2)
        self.assertNotIn(pid, collector.projects_left)
        self.assertNotIn(pid, rebuilt)
        self.assertNotIn(pid, [call.args[1] for call in stamped.call_args_list])

        # Shared.project_records does not re-read an unchanged cancelled project file on full refresh.
        shared = Shared()
        with mock.patch.object(app_collect, "read_object", wraps=app_collect.read_object) as read:
            shared.project_records(self.state, CHAT)
            first_reads = sum(1 for call in read.call_args_list if str(call.args[0]).endswith(f"{pid}.json"))
            self.assertEqual(first_reads, 1)
            with mock.patch.object(app_collect, "PROJECTS_SECONDS", -1):
                shared.project_records(self.state, CHAT)
            after_reads = sum(1 for call in read.call_args_list if str(call.args[0]).endswith(f"{pid}.json"))
            self.assertEqual(after_reads, 1)

    def test_a_projects_receipts_are_read_again_only_when_they_changed(self):
        from covey.app.project import project_lead
        pid = "a1b2c3d4e5f6"
        project_lead.add_receipt(self.state, pid, "thread_end", "T1 完成", thread=TOPIC, at=T0)
        project_lead.add_receipt(self.state, pid, "stalled", "还有要做的", at=T0 + 1)
        collector = Collector(self.env, None, self.logs.append)
        self.assertEqual(collector.inbox_of(self.state, pid), project_lead.inbox_items(self.state, pid))
        with mock.patch.object(app_collect, "read_object", side_effect=AssertionError("read again")):
            self.assertEqual(len(collector.inbox_of(self.state, pid)), 2)
        project_lead.add_receipt(self.state, pid, "owner_said", "主人说好", thread=TOPIC, at=T0 + 2)
        self.assertEqual(collector.inbox_of(self.state, pid), project_lead.inbox_items(self.state, pid))

    def test_a_receipt_is_told_changed_by_the_inboxs_listing_not_a_stat_of_its_own(self):
        """The largest inboxes hold 400 to 650 receipts (2026-12-09), and a stat of each on the network disk held a project's
        build, and the ack of an operation on it, for seconds. One listing says which are new and which a writer replaced."""
        from covey.app.project import project_lead
        pid = "a1b2c3d4e5f6"
        for n in range(5):
            project_lead.add_receipt(self.state, pid, "thread_end", f"T{n} 完成", thread=TOPIC, at=T0 + n)
        folder = str(project_lead.inbox_dir(self.state, pid))
        collector = Collector(self.env, None, self.logs.append)
        with mock.patch.object(app_collect, "file_stamp", wraps=app_collect.file_stamp) as stamped:
            self.assertEqual(collector.inbox_of(self.state, pid), project_lead.inbox_items(self.state, pid))
            project_lead.take_receipts(self.state, pid, "k-lead")  # A lead's turn takes them: each file replaced whole.
            taken = collector.inbox_of(self.state, pid)
        self.assertEqual([call for call in stamped.call_args_list if str(call.args[0]).startswith(folder)], [])
        self.assertEqual(taken, project_lead.inbox_items(self.state, pid))
        self.assertEqual({item["taken_by"] for item in taken}, {"k-lead"})
        (project_lead.inbox_dir(self.state, pid) / f"{taken[0]['id']}.json").unlink()
        self.assertEqual([item["id"] for item in collector.inbox_of(self.state, pid)], [item["id"] for item in taken[1:]])


class RecordsFolderTest(WebCase):
    def test_reads_and_writes_of_the_records_make_sure_of_their_folder_once(self):
        """A mkdir and a chmod on the network disk for every read (2026-12-01) and twice for every write: the chmod waits for the
        folder's lock, which a listing of its 14,000 records holds for seconds (2026-12-12: marking an answered task continued
        took 33 s)."""
        from covey.core import jobs
        state = self.state / "fresh"
        with mock.patch.object(jobs, "ensure_private_dir", wraps=jobs.ensure_private_dir) as ensure:
            for n in range(3):
                jobs.topic_job_records(state, TOPIC)
                jobs.select_job_records(state, None)
                jobs.upsert_job_record(state, f"k{n}", topic_id=TOPIC, chat_id=CHAT, job_id=n + 1, status="waiting_user")
                self.assertIsNotNone(jobs.transition_job_record(state, f"k{n}", {"waiting_user"}, status="continued"))
            self.assertEqual(ensure.call_count, 1)
        self.assertEqual((state / "jobs").stat().st_mode & 0o777, 0o700)
        self.assertEqual(jobs.find_job_record(state, "k2")["status"], "continued")
