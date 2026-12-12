"""用户消息的去向 (core/inbound_ledger.py, bin/covey_inbound.py): where a message the owner sent went, read from the job
records, the supplements' delivery records and the small entry each message keeps in inbound-messages/; the notes written
as it is decided (never raising), and the owner told of a message taken in and never handled."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support import REPO
from support.records import state_dir, write_job, write_topic

from covey.app.access import Access
from covey.app.clicks.card_routing import CardRouting
from covey.core import deliveries, inbound_ledger as ledger

CHAT, MESSAGE = "oc_owner_dm", "om_first"
EVENT = {"message_id": MESSAGE, "chat_id": CHAT, "chat_type": "p2p", "content": json.dumps({"text": "帮我看下日志"})}


class Case(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        write_topic(self.state, topic_id="t1", topic_number=12, chat_id=CHAT, origin={"title": "日志排查"})

    def says(self, message=MESSAGE, **options):
        return ledger.where(self.state, message, **options)


class ReadTest(Case):
    def test_a_message_nothing_is_known_of_says_so(self):
        found = self.says("om_nothing")
        self.assertEqual(found["kind"], "unknown")
        self.assertIn("查不到", found["says"])

    def test_reading_creates_nothing(self):
        self.says()
        ledger.recent(self.state)
        self.assertFalse((self.state / "inbound-messages").exists())
        self.assertFalse((self.state / "jobs").exists())

    def test_a_message_that_became_a_turn_names_its_topic_and_job(self):
        write_job(self.state, MESSAGE, job_id=34, topic_id="t1", chat_id=CHAT, status="running")
        found = self.says()
        self.assertEqual((found["kind"], found["job_id"], found["status"]), ("round", 34, "running"))
        self.assertIn("T12「日志排查」的任务 #34", found["says"])

    def test_a_message_merged_into_a_task_names_that_task(self):
        write_job(self.state, "om_target", job_id=33, topic_id="t1", chat_id=CHAT, status="running")
        write_job(self.state, MESSAGE, job_id=34, topic_id="t1", chat_id=CHAT, status="cancelled",
                  status_message="已并入上一任务 #33，开始后会一并处理；本条不再单独执行", merged_into_job_id=33)
        found = self.says()
        self.assertEqual((found["kind"], found["into"]), ("merged", 33))
        self.assertIn("没有单独成一轮", found["says"])
        self.assertIn("T12「日志排查」的任务 #33", found["says"])

    def test_a_supplement_to_the_butler_says_how_far_it_got(self):
        ledger.note(self.state, MESSAGE, "supplement", event=EVENT, topic_id="t1", job_id=7)
        deliveries.save_delivery(deliveries.delivery_path(self.state, "t1", MESSAGE), {"status": "read"})
        found = self.says()
        self.assertEqual(found["kind"], "supplement")
        self.assertIn("任务 #7（已读）", found["says"])

    def test_fates_with_no_job_say_why(self):
        for fate, reason, text in (("ignored", "no_text", "不支持的消息类型"), ("refused", "话题已冻结", "话题已冻结"),
                                   ("answer", "", "问题的回答"), ("held_note", "", "暂存"), ("not_queued", "", "没有排上队")):
            message = f"om_{fate}"
            ledger.note(self.state, message, fate, event={**EVENT, "message_id": message}, reason=reason, topic_id="t1")
            self.assertIn(text, self.says(message)["says"], fate)
        self.assertIn("T12", self.says("om_answer")["says"])

    def test_taken_in_and_never_handled_is_lost_after_a_while(self):
        ledger.received(self.state, EVENT)
        self.assertEqual(self.says()["kind"], "pending")
        late = time.time() + ledger.STALE_SECONDS + 1
        self.assertEqual(self.says(now=late)["kind"], "lost")
        self.assertTrue(ledger.lost_before(self.state, MESSAGE, now=late))
        self.assertFalse(ledger.lost_before(self.state, MESSAGE))
        ledger.note(self.state, MESSAGE, "lost")
        self.assertFalse(ledger.lost_before(self.state, MESSAGE, now=late))

    def test_a_turn_found_is_never_lost(self):
        ledger.received(self.state, EVENT)
        write_job(self.state, MESSAGE, job_id=1, topic_id="t1", chat_id=CHAT, status="queued")
        self.assertFalse(ledger.lost_before(self.state, MESSAGE, now=time.time() + 999))

    def test_recent_lists_the_owners_messages_newest_first_and_skips_empty_markers(self):
        (self.state / "inbound-messages").mkdir()
        (self.state / "inbound-messages" / "abc").write_text("")  # A menu click's marker.
        for index, at in enumerate((100, 300, 200)):
            message = f"om_{index}"
            ledger.note(self.state, message, "job", event={**EVENT, "message_id": message}, topic_id="t1", job_id=index)
            path = ledger.marker(self.state, message)
            path.write_text(json.dumps({**json.loads(path.read_text()), "at": at}))
        rows = ledger.recent(self.state, 2)
        self.assertEqual([row["message_id"] for row in rows], ["om_1", "om_2"])
        self.assertEqual(rows[0]["text"], "帮我看下日志")


class WriteTest(Case):
    def test_the_marker_is_the_one_the_duplicate_check_claims(self):
        self.assertEqual(ledger.marker(self.state, MESSAGE).name, hashlib.sha256(MESSAGE.encode()).hexdigest())

    def test_a_note_keeps_what_was_there_and_never_raises(self):
        ledger.received(self.state, EVENT)
        ledger.note(self.state, MESSAGE, "job", topic_id="t1", job_id=3)
        saved = ledger.entry(self.state, MESSAGE)
        self.assertEqual((saved["fate"], saved["job_id"], saved["chat_id"]), ("job", 3, CHAT))
        with mock.patch.object(ledger, "write_json", side_effect=OSError("disk")):
            ledger.note(self.state, MESSAGE, "error")
        ledger.note(None, MESSAGE, "error")
        ledger.note(self.state, "", "error")

    def test_a_long_message_is_cut(self):
        ledger.received(self.state, {**EVENT, "content": "字" * 100})
        self.assertEqual(len(ledger.entry(self.state, MESSAGE)["text"]), ledger.PREVIEW + 1)


class AccessTest(Case):
    def access(self):
        return Access(SimpleNamespace(state_dir=self.state, owner_open_id="ou_me", log=lambda _: None))

    def test_the_owners_ignored_message_is_noted_and_a_strangers_or_unaddressed_one_is_not(self):
        access = self.access()
        access.ignore({**EVENT, "sender_id": "ou_me"}, "empty")
        self.assertEqual(ledger.entry(self.state, MESSAGE)["fate"], "ignored")
        self.assertIn("没有内容", self.says()["says"])
        for other, sender, reason in (("om_a", "ou_me", "not_mentioned"), ("om_b", "ou_other", "empty")):
            access.ignore({**EVENT, "message_id": other, "sender_id": sender}, reason)
            self.assertEqual(ledger.entry(self.state, other), {})


class RoutingTest(Case):
    def test_a_replayed_message_that_was_never_handled_is_told_once_in_its_thread(self):
        sent = []
        messenger = SimpleNamespace(reply=lambda ctx, chat, text, key, voice=None: sent.append((ctx.reply_to_message_id, chat, text, key)))
        routing = CardRouting()
        routing.messenger, routing.voice = messenger, SimpleNamespace(key=lambda tag, ident: f"{tag}:{ident}")
        routing.runtime = SimpleNamespace(log=lambda _: None)
        ctx = SimpleNamespace(state_dir=self.state, reply_to_message_id="")
        routing.tell_lost = CardRouting.tell_lost.__get__(routing)
        with mock.patch("covey.app.clicks.card_routing.dataclasses.replace", lambda c, **kw: SimpleNamespace(**{**vars(c), **kw})):
            routing.tell_lost(ctx, EVENT, MESSAGE)
        self.assertEqual(sent[0][:2], (MESSAGE, CHAT))
        self.assertIn("再发一次", sent[0][2])
        self.assertEqual(ledger.entry(self.state, MESSAGE)["fate"], "lost")

    def test_uncommitted_in_flight_claim_is_released_on_error_and_reclaimed_after_dead_pid(self):
        outcome = ledger.claim_in_flight(self.state, MESSAGE, event=EVENT)
        self.assertEqual(outcome, ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
        # Marker immediately holds complete in-flight ownership JSON (never a 0-byte window).
        saved = ledger.entry(self.state, MESSAGE)
        self.assertEqual((saved["in_flight"], saved["completed"], saved["pid"], saved["message_id"]),
                         (True, False, os.getpid(), MESSAGE))
        # Same process still in-flight must report CLAIM_IN_FLIGHT (never CLAIM_COMPLETED or reclaimed).
        self.assertEqual(ledger.claim_in_flight(self.state, MESSAGE, event=EVENT),
                         ledger.ClaimOutcome(ledger.CLAIM_IN_FLIGHT, False))
        # Pre-side-effect handler error releases claim cleanly.
        self.assertTrue(ledger.release_if_uncommitted(self.state, MESSAGE))
        self.assertFalse(ledger.marker(self.state, MESSAGE).exists())
        # Dead PID left in-flight without fate/job IS reclaimed on replay.
        self.assertEqual(ledger.claim_in_flight(self.state, MESSAGE, event=EVENT),
                         ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
        path = ledger.marker(self.state, MESSAGE)
        saved = json.loads(path.read_text(encoding="utf-8"))
        saved["pid"] = 99999999
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        with mock.patch.object(ledger, "is_pid_alive", return_value=False):
            self.assertEqual(ledger.claim_in_flight(self.state, MESSAGE, event=EVENT),
                             ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, True))
        # Once completed (or once a job exists), replay reports CLAIM_COMPLETED and is never flagged as lost.
        ledger.finish_claim(self.state, MESSAGE)
        with mock.patch.object(ledger, "is_pid_alive", return_value=False):
            self.assertEqual(ledger.claim_in_flight(self.state, MESSAGE, event=EVENT),
                             ledger.ClaimOutcome(ledger.CLAIM_COMPLETED, False))
        self.assertFalse(ledger.lost_before(self.state, MESSAGE, now=time.time() + ledger.STALE_SECONDS + 10))

    def test_claim_and_reclaim_tolerate_missing_boot_id_and_reclaim_across_reboot(self):
        # On platforms without /proc/sys/kernel/random/boot_id (e.g. macOS), boot_id() raises FileNotFoundError.
        with mock.patch.object(ledger, "boot_id", side_effect=FileNotFoundError("no procfs")):
            self.assertEqual(ledger.claim_in_flight(self.state, "om_no_procfs", event={**EVENT, "message_id": "om_no_procfs"}),
                             ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
            self.assertEqual(ledger.entry(self.state, "om_no_procfs")["boot"], "")
            self.assertEqual(ledger.claim_in_flight(self.state, "om_no_procfs", event={**EVENT, "message_id": "om_no_procfs"}),
                             ledger.ClaimOutcome(ledger.CLAIM_IN_FLIGHT, False))
        # Different boot_id reclaims even if old_pid happens to match a live PID.
        with mock.patch.object(ledger, "boot_id", return_value="boot-old"):
            self.assertEqual(ledger.claim_in_flight(self.state, "om_reboot", event={**EVENT, "message_id": "om_reboot"}),
                             ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
        with mock.patch.object(ledger, "boot_id", return_value="boot-new"):
            self.assertEqual(ledger.claim_in_flight(self.state, "om_reboot", event={**EVENT, "message_id": "om_reboot"}),
                             ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, True))

    def test_empty_and_corrupt_partial_markers_are_reclaimed_unless_job_exists(self):
        path = ledger.marker(self.state, MESSAGE)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Empty 0-byte marker left by an interrupted claim is reclaimed cleanly.
        path.write_text("", encoding="utf-8")
        self.assertEqual(ledger.claim_in_flight(self.state, MESSAGE, event=EVENT),
                         ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, True))
        saved = ledger.entry(self.state, MESSAGE)
        self.assertEqual((saved["in_flight"], saved["pid"], saved["message_id"]), (True, os.getpid(), MESSAGE))
        # Corrupt partial JSON without a committed job is also reclaimed cleanly.
        path.write_text('{"in_flight": true', encoding="utf-8")
        self.assertEqual(ledger.claim_in_flight(self.state, MESSAGE, event=EVENT),
                         ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, True))
        # If a job record already exists alongside an empty marker, replay reports CLAIM_COMPLETED.
        path.write_text("", encoding="utf-8")
        write_job(self.state, MESSAGE, job_id=11, topic_id="t1", chat_id=CHAT, status="running")
        self.assertEqual(ledger.claim_in_flight(self.state, MESSAGE, event=EVENT),
                         ledger.ClaimOutcome(ledger.CLAIM_COMPLETED, False))

    def test_claim_storage_error_propagates_leaves_no_partial_file_and_keeps_spooled_event(self):
        import errno
        from covey.core.state import claim_once
        from covey.feishu import event_spool

        folder = self.state / ledger.INBOUND_DIR
        # Hard-link unsupported fallback still writes complete payload and rejects duplicates.
        with mock.patch("covey.core.state.os.link", side_effect=OSError(errno.EPERM, "no link")):
            self.assertTrue(claim_once(folder, "fallback-key", '{"ok":true}'))
            self.assertEqual((folder / "fallback-key").read_text(encoding="utf-8"), '{"ok":true}')
            self.assertFalse(claim_once(folder, "fallback-key", '{"ok":true}'))

        # Non-EEXIST OSError during claim propagates, leaves no target/temp file, and fails spool instead of settling.
        done_calls, fail_calls = [], []
        with mock.patch("covey.core.state.os.link", side_effect=OSError(errno.ENOSPC, "no space")):
            with self.assertRaises(OSError):
                with event_spool.settling(lambda: done_calls.append("done"), on_error=lambda: fail_calls.append("fail")):
                    ledger.claim_in_flight(self.state, "om_enospc", event={**EVENT, "message_id": "om_enospc"})
        self.assertEqual((done_calls, fail_calls), ([], ["fail"]))
        self.assertFalse(ledger.marker(self.state, "om_enospc").exists())
        self.assertEqual(list(folder.glob("*.claim")), [])

        # OSError during reclaim write also propagates so ws_intake retries instead of dropping.
        path = ledger.marker(self.state, "om_reclaim_err")
        path.write_text("", encoding="utf-8")
        with mock.patch.object(ledger, "write_json", side_effect=OSError(errno.EIO, "io error")):
            with self.assertRaises(OSError):
                ledger.claim_in_flight(self.state, "om_reclaim_err", event={**EVENT, "message_id": "om_reclaim_err"})
        # Once storage recovers, replay reclaims the empty marker cleanly.
        self.assertEqual(ledger.claim_in_flight(self.state, "om_reclaim_err", event={**EVENT, "message_id": "om_reclaim_err"}),
                         ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, True))

    def test_card_routing_claims_atomically_releases_on_error_reclaims_empty_and_propagates_io_error(self):
        routed = []
        routing = CardRouting()
        routing.pairing_file = None
        routing.runtime = SimpleNamespace(
            owner_open_id="ou_me",
            log=lambda _: None,
            access=SimpleNamespace(admit=lambda ev, c: SimpleNamespace(owner=True, group=False)),
        )
        routing._route_claimed_event = lambda ev, c, adm, acc, mid: routed.append(mid)
        ctx = SimpleNamespace(state_dir=self.state)
        path = ledger.marker(self.state, "om_route_empty")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        routing._handle_event({**EVENT, "message_id": "om_route_empty"}, ctx)
        self.assertEqual(routed, ["om_route_empty"])
        self.assertTrue(ledger.entry(self.state, "om_route_empty").get("completed"))
        # Second delivery after completion is skipped as duplicate.
        routing._handle_event({**EVENT, "message_id": "om_route_empty"}, ctx)
        self.assertEqual(routed, ["om_route_empty"])
        # Pre-side-effect handler error releases the uncommitted claim so event_spool retry succeeds.
        attempts = [0]

        def flaky_route(ev, c, adm, acc, mid):
            attempts[0] += 1
            if attempts[0] == 1:
                raise RuntimeError("transient route failure")
            routed.append(mid)

        routing._route_claimed_event = flaky_route
        with self.assertRaises(RuntimeError):
            routing._handle_event({**EVENT, "message_id": "om_route_retry"}, ctx)
        self.assertFalse(ledger.marker(self.state, "om_route_retry").exists())
        routing._handle_event({**EVENT, "message_id": "om_route_retry"}, ctx)
        self.assertEqual(routed[-1], "om_route_retry")
        self.assertTrue(ledger.entry(self.state, "om_route_retry").get("completed"))
        # Storage error during claim propagates out of _handle_event so ws_intake retries.
        with mock.patch("covey.core.state.os.link", side_effect=OSError("io fail")):
            with self.assertRaises(OSError):
                routing._handle_event({**EVENT, "message_id": "om_route_ioerr"}, ctx)

    def test_claim_once_succeeds_even_when_temp_cleanup_raises_oserror(self):
        from pathlib import Path
        from covey.core.state import claim_once

        folder = self.state / ledger.INBOUND_DIR
        real_unlink = Path.unlink

        def fail_claim_tmp(self_path, *args, **kwargs):
            if self_path.name.endswith(".claim"):
                raise OSError("stale nfs handle")
            return real_unlink(self_path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", fail_claim_tmp), self.assertLogs("covey.core.state", level="WARNING") as logs:
            self.assertTrue(claim_once(folder, "cleanup-ok", '{"ok":true}'))
            self.assertEqual(ledger.claim_in_flight(self.state, "om_cleanup_ok", event={**EVENT, "message_id": "om_cleanup_ok"}),
                             ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
        self.assertEqual((folder / "cleanup-ok").read_text(encoding="utf-8"), '{"ok":true}')
        self.assertEqual(ledger.entry(self.state, "om_cleanup_ok")["message_id"], "om_cleanup_ok")
        self.assertTrue(any("claim temp cleanup failed" in line for line in logs.output))

    def test_non_hardlink_fallback_shares_file_lock_with_reclaim_abandoned(self):
        import errno
        import threading

        opened_target = threading.Event()
        allow_write = threading.Event()
        real_open = os.open
        target_path = ledger.marker(self.state, "om_fallback_race")

        def slow_open(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if os.fspath(path) == str(target_path) and (flags & os.O_EXCL):
                opened_target.set()
                allow_write.wait(5)
            return fd

        second_result, reclaim_result = [], []
        second_finished = threading.Event()
        reclaim_finished = threading.Event()

        def replay_worker():
            second_result.append(ledger.claim_in_flight(
                self.state, "om_fallback_race", event={**EVENT, "message_id": "om_fallback_race"},
            ))
            second_finished.set()

        def reclaim_worker():
            reclaim_result.append(ledger.reclaim_abandoned(
                self.state, "om_fallback_race", event={**EVENT, "message_id": "om_fallback_race"},
            ))
            reclaim_finished.set()

        with mock.patch("covey.core.state.os.link", side_effect=OSError(errno.EPERM, "no link")), \
                mock.patch("covey.core.state.os.open", side_effect=slow_open):
            first_result = []
            t1 = threading.Thread(target=lambda: first_result.append(ledger.claim_in_flight(
                self.state, "om_fallback_race", event={**EVENT, "message_id": "om_fallback_race"},
            )))
            t1.start()
            self.assertTrue(opened_target.wait(5))
            t2 = threading.Thread(target=replay_worker)
            t3 = threading.Thread(target=reclaim_worker)
            t2.start()
            t3.start()
            # Both replay and direct reclaim_abandoned must block on shared_file_lock instead of reading 0-byte target.
            self.assertFalse(second_finished.wait(0.15))
            self.assertFalse(reclaim_finished.is_set())
            allow_write.set()
            t1.join(5)
            t2.join(5)
            t3.join(5)
        self.assertEqual(first_result, [ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False)])
        self.assertEqual(second_result, [ledger.ClaimOutcome(ledger.CLAIM_IN_FLIGHT, False)])
        self.assertEqual(reclaim_result, [False])
        self.assertEqual(ledger.entry(self.state, "om_fallback_race")["message_id"], "om_fallback_race")

    def test_reclaim_reuses_pid_across_container_restart_when_start_differs_and_falls_back_without_proc(self):
        msg = "om_pid_reuse"
        self.assertEqual(ledger.claim_in_flight(self.state, msg, event={**EVENT, "message_id": msg}),
                         ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
        saved = ledger.entry(self.state, msg)
        self.assertTrue(saved.get("start"))
        # Same host boot_id and same PID (even matching os.getpid()), but different process start ticks -> reclaimed.
        path = ledger.marker(self.state, msg)
        saved["start"] = "1" if saved["start"] != "1" else "2"
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(ledger.claim_in_flight(self.state, msg, event={**EVENT, "message_id": msg}),
                         ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, True))
        # Without /proc/self (non-Linux platforms), claim leaves start empty and falls back to pid check.
        msg2 = "om_no_proc_dir"
        with mock.patch("covey.core.inbound_ledger.os.path.isdir", return_value=False):
            self.assertEqual(ledger.claim_in_flight(self.state, msg2, event={**EVENT, "message_id": msg2}),
                             ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
            self.assertEqual(ledger.entry(self.state, msg2)["start"], "")
            self.assertEqual(ledger.claim_in_flight(self.state, msg2, event={**EVENT, "message_id": msg2}),
                             ledger.ClaimOutcome(ledger.CLAIM_IN_FLIGHT, False))
            path2 = ledger.marker(self.state, msg2)
            row2 = json.loads(path2.read_text(encoding="utf-8"))
            row2["pid"] = 99999999
            path2.write_text(json.dumps(row2, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(ledger, "is_pid_alive", return_value=False):
                self.assertEqual(ledger.claim_in_flight(self.state, msg2, event={**EVENT, "message_id": msg2}),
                                 ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, True))

    def test_where_and_lost_before_respect_completed_and_live_in_flight(self):
        msg = "om_long_route"
        self.assertEqual(ledger.claim_in_flight(self.state, msg, event={**EVENT, "message_id": msg}),
                         ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
        late = time.time() + ledger.STALE_SECONDS + 30
        # Live holder still in_flight past STALE_SECONDS is pending, not lost.
        self.assertFalse(ledger.lost_before(self.state, msg, now=late))
        self.assertEqual(self.says(msg, now=late)["kind"], "pending")
        # Once holder is dead (start mismatch), stale in_flight becomes lost.
        path = ledger.marker(self.state, msg)
        saved = json.loads(path.read_text(encoding="utf-8"))
        old_start = saved["start"]
        saved["start"] = "999999999" if old_start != "999999999" else "888888888"
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        self.assertTrue(ledger.lost_before(self.state, msg, now=late))
        self.assertEqual(self.says(msg, now=late)["kind"], "lost")
        # Restoring completed=True without a fate reports completed rather than lost.
        saved["start"] = old_start
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        ledger.finish_claim(self.state, msg)
        self.assertFalse(ledger.lost_before(self.state, msg, now=late))
        done = self.says(msg, now=late)
        self.assertEqual(done["kind"], "completed")
        self.assertIn("处理完了", done["says"])

    def test_finish_claim_and_release_log_warning_on_oserror(self):
        msg = "om_warn_log"
        self.assertEqual(ledger.claim_in_flight(self.state, msg, event={**EVENT, "message_id": msg}),
                         ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
        with mock.patch.object(ledger, "write_json", side_effect=OSError("disk full")), \
                self.assertLogs("covey.core.inbound_ledger", level="WARNING") as logs:
            ledger.finish_claim(self.state, msg)
        self.assertTrue(any("finish_claim failed" in line for line in logs.output))
        with mock.patch("pathlib.Path.unlink", side_effect=OSError("io error")), \
                self.assertLogs("covey.core.inbound_ledger", level="WARNING") as logs:
            self.assertFalse(ledger.release_if_uncommitted(self.state, msg))
        self.assertTrue(any("release_if_uncommitted failed" in line for line in logs.output))

    def test_live_claim_raises_retryable_claim_held_error_and_note_logs_warning(self):
        routed = []
        routing = CardRouting()
        routing.pairing_file = None
        routing.runtime = SimpleNamespace(
            owner_open_id="ou_me",
            log=lambda _: None,
            access=SimpleNamespace(admit=lambda ev, c: SimpleNamespace(owner=True, group=False)),
        )
        routing._route_claimed_event = lambda ev, c, adm, acc, mid: routed.append(mid)
        ctx = SimpleNamespace(state_dir=self.state)
        msg = "om_live_held"
        # Live uncommitted claim by current process must raise retryable ClaimHeldError instead of dropping silently.
        self.assertEqual(ledger.claim_in_flight(self.state, msg, event={**EVENT, "message_id": msg}),
                         ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
        self.assertTrue(ledger.held_by_live_holder(self.state, msg))
        with self.assertRaises(ledger.ClaimHeldError):
            routing._handle_event({**EVENT, "message_id": msg}, ctx)
        self.assertEqual(routed, [])
        # Once committed, subsequent delivery is skipped cleanly as duplicate (no exception).
        ledger.finish_claim(self.state, msg)
        self.assertFalse(ledger.held_by_live_holder(self.state, msg))
        routing._handle_event({**EVENT, "message_id": msg}, ctx)
        self.assertEqual(routed, [])
        # note() write failure logs a warning instead of being silently swallowed.
        with mock.patch.object(ledger, "write_json", side_effect=OSError("nfs down")), \
                self.assertLogs("covey.core.inbound_ledger", level="WARNING") as logs:
            ledger.note(self.state, msg, "skipped", detail="test")
        self.assertTrue(any("note failed" in line for line in logs.output))

    def test_three_state_claim_distinguishes_in_flight_completed_legacy_and_empty_fate(self):
        # Legacy marker written without in_flight/completed flags is treated as CLAIM_COMPLETED.
        legacy_msg = "om_legacy_done"
        ledger.received(self.state, {**EVENT, "message_id": legacy_msg})
        self.assertEqual(ledger.claim_in_flight(self.state, legacy_msg, event={**EVENT, "message_id": legacy_msg}),
                         ledger.ClaimOutcome(ledger.CLAIM_COMPLETED, False))
        # Empty-string fate on a live in_flight record must still be recognized as live in-flight, not completed.
        empty_fate_msg = "om_empty_fate"
        self.assertEqual(ledger.claim_in_flight(self.state, empty_fate_msg, event={**EVENT, "message_id": empty_fate_msg}),
                         ledger.ClaimOutcome(ledger.CLAIM_CLAIMED, False))
        path = ledger.marker(self.state, empty_fate_msg)
        row = json.loads(path.read_text(encoding="utf-8"))
        row["fate"] = ""
        path.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
        self.assertTrue(ledger.held_by_live_holder(self.state, empty_fate_msg))
        self.assertEqual(ledger.claim_in_flight(self.state, empty_fate_msg, event={**EVENT, "message_id": empty_fate_msg}),
                         ledger.ClaimOutcome(ledger.CLAIM_IN_FLIGHT, False))
        # A non-empty fate transitions the marker to CLAIM_COMPLETED.
        ledger.note(self.state, empty_fate_msg, "command")
        self.assertFalse(ledger.held_by_live_holder(self.state, empty_fate_msg))
        self.assertEqual(ledger.claim_in_flight(self.state, empty_fate_msg, event={**EVENT, "message_id": empty_fate_msg}),
                         ledger.ClaimOutcome(ledger.CLAIM_COMPLETED, False))


class CommandTest(Case):
    def run_cli(self, *args):
        env = {**os.environ, "PYTHONPATH": ""}
        done = subprocess.run([sys.executable, "-B", str(REPO / "bin" / "covey_inbound.py"), *args], capture_output=True,
                              text=True, env=env, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_where_and_recent(self):
        write_job(self.state, MESSAGE, job_id=34, topic_id="t1", chat_id=CHAT, status="done")
        ledger.received(self.state, EVENT)
        out = self.run_cli("where", MESSAGE, "--state", str(self.state))
        self.assertIn("T12「日志排查」的任务 #34", out)
        rows = json.loads(self.run_cli("recent", "--state", str(self.state), "--json"))
        self.assertEqual(rows[0]["message_id"], MESSAGE)
        self.assertIn("查不到", self.run_cli("where", "om_none", "--state", str(self.state)))


if __name__ == "__main__":
    unittest.main()
