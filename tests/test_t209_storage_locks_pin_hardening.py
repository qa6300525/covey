"""Regression tests for T209 (T206 batch 3): U2 storage/FD bounds, U6 lock-free Feishu I/O & web_sync slow pools,
U8 history_lines lock safety, and C5 pinned-project tidy exemptions."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.parse

from covey.app import butler_asks, model_picker, project_sorter, projects as app_projects
from covey.app import record_cards, review, rewind, tidy_apply, tidy_clicks, tidy_facts, tidy_web, web_sync
from covey.app.butler_env import ButlerEnv
from covey.app.form_cards import LAUNCH_FORM_LOCK
from covey.core import history_storage, project_proposals as proposals, projects, sqlite_cache, store
from covey.core.locks import resource_lock
from covey.core.state import read_json, write_json
from covey.core.topics import _first_user_message, topic_file
from support.records import state_dir


def _lock_is_free_from_other_thread(kind: str, target) -> bool:
    """Verify ``resource_lock(kind, target)`` is not currently held by the caller thread."""
    acquired = threading.Event()

    def probe() -> None:
        with resource_lock(kind, target):
            acquired.set()

    t = threading.Thread(target=probe, daemon=True)
    t.start()
    return acquired.wait(timeout=1.5)


class U2SqliteCacheAndJournalTest(unittest.TestCase):
    def tearDown(self) -> None:
        sqlite_cache.close_all()

    def test_sqlite_cache_isolated_outside_state_dir_and_bounded_across_32_dirs(self) -> None:
        sqlite_cache.close_all()
        with tempfile.TemporaryDirectory() as root:
            dirs: list[Path] = []
            for i in range(32):
                d = Path(root) / f"s{i}" / "jobs"
                d.mkdir(parents=True)
                p = d / "j1.json"
                raw = json.dumps({"key": "j1", "job_id": i, "status": "done"}).encode()
                p.write_bytes(raw)
                st = p.stat()
                sqlite_cache.put_record(d, "j1.json", st.st_ino, st.st_mtime_ns, st.st_size, raw)
                dirs.append(d)
                # state_dir remains pure atomic JSON: no .store.sqlite3 beside JSON files.
                self.assertFalse((d / sqlite_cache.DB_FILENAME).exists())
                self.assertTrue(sqlite_cache.db_path(d).is_file())
            self.assertLessEqual(len(sqlite_cache._POOL), sqlite_cache._MAX_CONNS)

            # Multi-threaded reads/writes across 32 dirs also stay bounded by _MAX_CONNS.
            errors: list[BaseException] = []

            def worker(idx: int) -> None:
                try:
                    for offset in range(16):
                        d = dirs[(idx * 5 + offset) % len(dirs)]
                        p = d / "j1.json"
                        st = p.stat()
                        got = sqlite_cache.get_many(d, {"j1.json": (st.st_ino, st.st_mtime_ns, st.st_size)})
                        if "j1.json" not in got:
                            raise AssertionError(f"cache miss for {d}")
                except BaseException as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15)
            self.assertEqual(errors, [])
            self.assertLessEqual(len(sqlite_cache._POOL), sqlite_cache._MAX_CONNS)

    def test_journal_atomic_rotation_on_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            jobs_dir = Path(root) / "jobs"
            jobs_dir.mkdir()
            with mock.patch.object(store, "JOURNAL_MAX_BYTES", 96):
                write_json(jobs_dir / "job-000.json", {"key": "job-000", "job_id": 0, "status": "done"})
                self.assertTrue(store.flush_notes())
                first_inode = (jobs_dir / store.JOURNAL).stat().st_ino
                rotated = False
                for i in range(1, 25):
                    write_json(jobs_dir / f"job-{i:03d}.json", {"key": f"job-{i:03d}", "job_id": i, "status": "done"})
                    self.assertTrue(store.flush_notes())
                    st = (jobs_dir / store.JOURNAL).stat()
                    if st.st_ino != first_inode:
                        rotated = True
                self.assertTrue(rotated, ".journal never rotated after exceeding JOURNAL_MAX_BYTES")
                self.assertLess((jobs_dir / store.JOURNAL).stat().st_size, 96)
                rows = store.JsonDirectoryStore(jobs_dir).query()
                self.assertEqual(len(rows), 25)


class U6LockFreeNetworkAndSlowPoolTest(unittest.TestCase):
    def test_model_picker_process_does_not_hold_form_lock_during_replace_card(self) -> None:
        state = state_dir(self)
        path = state / "launch-forms" / "tok123.json"
        write_json(path, {
            "token": "tok123",
            "topic_id": "om_topic1",
            "chat_id": "oc_chat1",
            "status": "ready",
            "config_revision": 2,
            "card_id": "card_1",
            "message_id": "om_msg1",
            "models": {"m1": {"label": "M1"}},
            "selected_model": "m1",
        })
        lock_free_during_replace: list[bool] = []
        lock_free_during_notice: list[bool] = []

        def fake_send(*args, **kwargs):
            lock_free_during_notice.append(_lock_is_free_from_other_thread(LAUNCH_FORM_LOCK, path))
            return "om_notice"

        topics = SimpleNamespace(
            runtime=SimpleNamespace(log=lambda _m: None, card_queues=[], access=SimpleNamespace(allows=lambda *a: True)),
            messenger=SimpleNamespace(send_message=fake_send),
            voice=SimpleNamespace(key=lambda *a: "k"),
        )
        picker = model_picker.LaunchModelPicker(topics)
        ctx = SimpleNamespace(state_dir=state, profile="main")

        def fake_replace(_ctx, _path, _record):
            lock_free_during_replace.append(_lock_is_free_from_other_thread(LAUNCH_FORM_LOCK, path))
            return False

        with mock.patch.object(picker, "replace_card", side_effect=fake_replace), \
             mock.patch.object(model_picker, "form_topic_root", return_value="om_root"):
            picker.process(ctx, path, 2)

        self.assertEqual(lock_free_during_replace, [True])
        self.assertEqual(lock_free_during_notice, [True])

    def test_rewind_open_does_not_hold_rewind_lock_during_feishu_send(self) -> None:
        state = state_dir(self)
        lock_free_during_send: list[bool] = []
        path_holder: list[Path] = []

        def fake_create_and_send(*args, **kwargs):
            lock_free_during_send.append(_lock_is_free_from_other_thread("rewind-form", path_holder[0]))
            return ("card_rw", "om_rw")

        app = SimpleNamespace(
            messenger=SimpleNamespace(create_and_send_card=fake_create_and_send, reply=lambda *a, **kw: None),
            backend=SimpleNamespace(rewind_point=lambda *a, **kw: {"files": []}),
            key=lambda *a: "k",
            voice=SimpleNamespace(),
        )
        target = SimpleNamespace(topic_id="om_t1", workdir=state, reply_to_message_id="om_root")
        topics = SimpleNamespace(runtime=SimpleNamespace(log=lambda _m: None, card_queues=[]))
        cards_mgr = rewind.RewindCards(topics)
        ctx = SimpleNamespace(state_dir=state, profile="main")
        event = {"chat_id": "oc_c1", "event_id": "ev1"}
        raw = {"topic_id": "om_t1", "job_id": 7}
        token = rewind.click_token("om_t1", "rewind", "ev1")
        path_holder.append(cards_mgr.path(ctx, token))

        with mock.patch.object(cards_mgr, "topic_context", return_value=(app, target, {})), \
             mock.patch.object(rewind, "check_rewind", return_value=({"prompt_uuid": "u1", "user_text": "hi"}, "sess1")), \
             mock.patch.object(rewind, "remember_topic_message"):
            cards_mgr.open(ctx, event, raw)

        self.assertEqual(lock_free_during_send, [True])
        saved = read_json(path_holder[0])
        self.assertEqual(saved["status"], "ready")
        self.assertEqual(saved["card_id"], "card_rw")

    def test_record_cards_update_elements_does_not_hold_card_lock_during_write_card(self) -> None:
        state = state_dir(self)
        job_path = state / "jobs" / "job1.json"
        write_json(job_path, {"key": "job1", "job_id": 1, "card_id": "card_rc", "card_sequence": 0})
        lock_states: list[bool] = []
        sequences: list[int] = []

        def fake_write_card(profile, method, cid, part, body, *, sequence, key):
            lock_states.append(_lock_is_free_from_other_thread("card", cid))
            sequences.append(sequence)
            return {"ok": True}

        cards_obj = SimpleNamespace(
            messenger=SimpleNamespace(write_card=fake_write_card),
            voice=SimpleNamespace(key=lambda *a: "k"),
            runtime=SimpleNamespace(log=lambda _m: None),
        )
        rc = record_cards.RecordCards(cards_obj)
        ctx = SimpleNamespace(state_dir=state, profile="main")
        record = {"key": "job1", "card_id": "card_rc"}
        ok = rc.update_record_elements(ctx, record, [
            {"element_id": "e1", "tag": "markdown", "content": "a"},
            {"element_id": "e2", "tag": "markdown", "content": "b"},
        ])
        self.assertTrue(ok)
        self.assertEqual(lock_states, [True, True])
        self.assertEqual(len(sequences), 2)
        self.assertGreater(sequences[1], sequences[0])

    def test_web_sync_splits_probe_and_write_pools_and_avoids_in_flight_64_truncation(self) -> None:
        state = state_dir(self)
        runtime = SimpleNamespace(
            log=lambda _m: None,
            shutdown=threading.Event(),
            access=SimpleNamespace(owner_chat=lambda: "oc_owner"),
        )
        env = ButlerEnv(
            runtime=runtime,
            messenger=SimpleNamespace(),
            voice=SimpleNamespace(),
            state_dir=state,
            profile="main",
            topics=None,
        )
        syncer = web_sync.WebSync(runtime, env)
        syncer.PROBE_OP_TIMEOUT_SECONDS = 0.25

        probe_block = threading.Event()
        acked: list[dict] = []
        ack_events: dict[str, threading.Event] = {"op_probe": threading.Event(), "op_write": threading.Event()}
        inbox_urls: list[str] = []

        def fake_request(method: str, path: str, body=None):
            if method == "GET" and path.startswith("/sync/inbox"):
                inbox_urls.append(path)
                if len(inbox_urls) == 1:
                    return {
                        "items": [
                            {"op_id": "op_probe", "seq": 1, "kind": "quota_refresh", "payload": {}},
                            {"op_id": "op_write", "seq": 2, "kind": "settings", "payload": {}},
                        ],
                        "waited": False,
                    }
                return {"items": [{"op_id": "op_in_000", "seq": 3, "kind": "settings", "payload": {}}], "waited": True}
            if method == "POST" and path == "/sync/ack":
                for r in (body or {}).get("results") or ():
                    acked.append(r)
                    ev = ack_events.get(r["op_id"])
                    if ev:
                        ev.set()
                return {"ok": True}
            return {"ok": True}

        def fake_ops_run(row: dict):
            if row["kind"] == "quota_refresh":
                probe_block.wait(timeout=5.0)
                return "done", "probe_ok"
            return "done", "write_ok"

        syncer.client.request = fake_request
        syncer.ops.run = fake_ops_run
        syncer.push_settings = lambda *a, **kw: None
        syncer.ops.drain_queued_inputs = lambda *a, **kw: []

        try:
            syncer.inbox_once(async_slow=True, wait_ms=0)
            # Write op must finish and ack quickly even while quota_refresh probe is blocked.
            self.assertTrue(ack_events["op_write"].wait(timeout=2.0), "settings write op was blocked by quota_refresh")
            self.assertFalse(ack_events["op_probe"].is_set())
            # Probe op must time out via hard timeout instead of hanging indefinitely.
            self.assertTrue(ack_events["op_probe"].wait(timeout=2.0), "stalled probe did not time out")
            probe_ack = next(r for r in acked if r["op_id"] == "op_probe")
            self.assertEqual(probe_ack["state"], "failed")

            # Verify >64 in-flight ops are not truncated to 64 and all-in-flight response clears inbox_waited.
            with syncer._in_flight_lock:
                syncer._in_flight_ops.clear()
                for i in range(70):
                    syncer._in_flight_ops.add(f"op_in_{i:03d}")
            syncer.inbox_once(async_slow=True, wait_ms=1000)
            parsed = urllib.parse.parse_qs(urllib.parse.urlparse(inbox_urls[-1]).query)
            sent_ids = parsed.get("in_flight", [""])[0].split(",")
            self.assertEqual(len(sent_ids), 70)
            self.assertFalse(syncer.inbox_waited)
        finally:
            probe_block.set()
            if syncer._slow_inbox_pool:
                syncer._slow_inbox_pool.shutdown(wait=False)
            if syncer._probe_inbox_pool:
                syncer._probe_inbox_pool.shutdown(wait=False)

    def test_tidy_web_decide_returns_ack_before_async_feishu_card_creation(self) -> None:
        state = state_dir(self)
        t1, t2 = "a" * 32, "b" * 32
        for tid in (t1, t2):
            write_json(topic_file(state, tid), {"topic_id": tid, "chat_id": "oc_owner", "workspace_name": "ws", "workdir": str(state)})
        prop = proposals.new_proposal(proposals.CREATE, topics=[t1, t2], name="新专项", goal="完成测试目标", why="同主题")
        prop["card"] = {"message_id": "om_prop_card"}
        proposals.put_proposal(state, prop)

        feishu_gate = threading.Event()
        feishu_called = threading.Event()
        feishu_done = threading.Event()

        runtime = SimpleNamespace(log=lambda _m: None, access=SimpleNamespace(owner_chat=lambda: "oc_owner"))
        messenger = SimpleNamespace(send_message=lambda *a, **kw: "om_m", patch_card=lambda *a, **kw: True)
        voice = SimpleNamespace(key=lambda *a: "k", safe_key=lambda k: k)
        env = ButlerEnv(
            runtime=runtime,
            messenger=messenger,
            voice=voice,
            state_dir=state,
            profile="main",
            topics=SimpleNamespace(apps={}),
        )
        proj_mgr = app_projects.Projects(env)

        def slow_step_card(record):
            feishu_called.set()
            feishu_gate.wait(timeout=5.0)
            feishu_done.set()
            return True

        proj_mgr.step_lead = lambda record: True
        proj_mgr.step_card = slow_step_card
        env.projects = proj_mgr

        applier = tidy_apply.Applier(runtime, messenger, voice, env)
        proposal_cards = SimpleNamespace(patch_own=lambda *a, **kw: True)
        words = SimpleNamespace(topic_rows=lambda *a, **kw: [])
        shared = SimpleNamespace(busy=threading.Lock(), handed={}, progress={})
        clicks = tidy_clicks.Clicks(runtime, messenger, voice, shared, words, applier, proposal_cards, SimpleNamespace())
        web = tidy_web.WebSide(runtime, env, shared, words, clicks)

        # Even though step_card is blocked on feishu_gate, tidy_web.decide must return immediately after local persistence.
        started = time.monotonic()
        ok, note = web.decide(prop["id"], "ok")
        elapsed = time.monotonic() - started
        self.assertTrue(ok, note)
        self.assertLess(elapsed, 1.5)
        after = proposals.read_proposal(state, prop["id"])
        self.assertEqual(after["state"], proposals.DONE)
        pid = after["project_made"]
        self.assertTrue(projects.read_record(state, pid))
        self.assertEqual(set(projects.read_record(state, pid).get("threads") or ()), {t1, t2})
        # Async Feishu card creation runs in background and finishes once released.
        self.assertTrue(feishu_called.wait(timeout=2.0))
        feishu_gate.set()
        self.assertTrue(feishu_done.wait(timeout=2.0))


class U8HistoryLinesLockSafetyTest(unittest.TestCase):
    def test_history_lines_early_break_and_cross_thread_close_never_leaks_or_raises(self) -> None:
        state = state_dir(self)
        hpath = state / "topics" / "om_hist" / "history.jsonl"
        for i in range(30):
            history_storage.append_history(
                hpath,
                "user",
                f"message {i}",
                {"message_id": f"om_m{i}"},
            )

        gen = history_storage.history_lines(hpath, newest_first=True)
        first_line = next(gen)
        self.assertIn("message 29", first_line)
        # Must not hold HISTORY_LOCK.shared() across yield.
        self.assertEqual(history_storage.HISTORY_LOCK.readers, 0)

        # Closing the paused generator from another thread must never raise RuntimeError.
        close_errors: list[BaseException] = []

        def closer() -> None:
            try:
                gen.close()
            except BaseException as exc:
                close_errors.append(exc)

        t = threading.Thread(target=closer, daemon=True)
        t.start()
        t.join(timeout=5)
        self.assertEqual(close_errors, [])
        self.assertEqual(history_storage.HISTORY_LOCK.readers, 0)

        # Verify external early-exit callers also leave readers == 0.
        self.assertEqual(_first_user_message(hpath), "message 0")
        self.assertEqual(butler_asks.owner_words(state, "om_hist", "om_m28", "k1"), "message 28")
        self.assertTrue(review.owner_words(hpath, "om_m29", rows=2))
        self.assertEqual(history_storage.HISTORY_LOCK.readers, 0)


class C5PinnedProjectTidyExemptionTest(unittest.TestCase):
    def test_pinned_empty_project_exempt_from_foldable_and_fold_if_empty(self) -> None:
        state = state_dir(self)
        rec = projects.new_record(chat_id="oc_1", name="长期置顶专项", goal="长期推进", project_id="pinproj1")
        rec["pinned_at"] = time.time()
        projects.create(state, rec)

        self.assertFalse(tidy_facts.foldable(state, "pinproj1"))
        applier = tidy_apply.Applier(SimpleNamespace(log=lambda _m: None), None, None, SimpleNamespace())
        self.assertFalse(applier.fold_if_empty(state, "pinproj1"))
        self.assertEqual(projects.read_record(state, "pinproj1").get("state"), projects.ACTIVE)

    def test_project_sorter_parse_blocks_fold_and_pinned_cancel_in_merge(self) -> None:
        now = time.time()
        p_norm = {"id": "p_norm", "name": "普通专项", "state": projects.ACTIVE, "threads": ["om_t1"]}
        p_pin1 = {"id": "p_pin1", "name": "置顶专项A", "state": projects.ACTIVE, "threads": ["om_t2"], "pinned_at": now}
        p_pin2 = {"id": "p_pin2", "name": "置顶专项B", "state": projects.ACTIVE, "threads": ["om_t3"], "pinned_at": now}
        records = [p_norm, p_pin1, p_pin2]
        items = [
            SimpleNamespace(topic="om_t1", label="T1", title="一", gist="", owner="", conclusions=[], project="p_norm", days=0.1, turns=1, workspace="ws"),
            SimpleNamespace(topic="om_t2", label="T2", title="二", gist="", owner="", conclusions=[], project="p_pin1", days=0.1, turns=1, workspace="ws"),
            SimpleNamespace(topic="om_t3", label="T3", title="三", gist="", owner="", conclusions=[], project="p_pin2", days=0.1, turns=1, workspace="ws"),
        ]
        raw_output = json.dumps({
            "suggestions": [
                {"kind": "fold", "project": 2, "why": "空了", "confidence": 0.9},
                {"kind": "merge", "projects": [1, 2], "why": "把置顶并进普通", "confidence": 0.9},
                {"kind": "merge", "projects": [2, 3], "why": "两个置顶合并", "confidence": 0.9},
                {"kind": "merge", "projects": [2, 1], "why": "把普通并进置顶", "confidence": 0.9},
            ]
        }, ensure_ascii=False)

        parsed = project_sorter.parse(raw_output, records, items)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["kind"], proposals.MERGE)
        self.assertEqual(parsed[0]["projects"], ["p_pin1", "p_norm"])


if __name__ == "__main__":
    unittest.main()
