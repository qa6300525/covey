"""Images a running task shows its owner at once (app/turn_images.py; T476, 2026-11-10: its QR codes, sent by the
model itself with lark-cli, landed in the thread of a relay card, not the topic's, and the owner never saw them)."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context, make_job
from covey.app import turn_images
from covey.app.turn_images import FIELD, MOST, TurnImages, wanted
from covey.core.jobs import find_job_record, job_key
from covey.core.longtask import TaskMonitor
from covey.core.butler import butler_topic_id
from covey.core.state import write_json
from covey.feishu.messenger import Messenger, Voice

CHAT = "oc_owner"
PNG = b"\x89PNG\r\n\x1a\n fake"


class Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ctx = make_context(self.root, reply_to_message_id="om_topic_root")
        self.ctx.state_dir.mkdir(parents=True)
        write_json(self.ctx.state_dir / "topics" / "t476" / "topic.json",
                   {"chat_id": CHAT, "root_id": "om_topic_root", "topic_number": 476})
        self.image = self.root / "qr.png"
        self.image.write_bytes(PNG)
        self.messenger = mock.Mock()
        self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: f"om_img_{len(self.sent())}"
        self.links = mock.Mock(return_value="https://applink.feishu.cn/client/thread/open?open_thread_id=omt_t476")
        sync = mock.patch.object(turn_images.background, "start", side_effect=lambda kind, fn, *args: fn(*args))
        sync.start()
        self.addCleanup(sync.stop)
        self.logs = []

    def images(self, topic="t476", message="om_turn", wall=None):
        """The sender of a turn; ``wall`` says when its readings are (now, unset)."""
        job = make_job(job_id=3690, message_id=message, chat_id=CHAT, topic_id=topic)
        return TurnImages(self.ctx, job, messenger=self.messenger, voice=mock.Mock(), log=self.logs.append,
                          link=self.links, **({"wall": wall} if wall else {}))

    def rewrite(self, data, ago=5.0):
        """A new picture in the same file (a QR code refreshed), written ``ago`` seconds before now."""
        self.image.write_bytes(data)
        at = time.time() - ago
        os.utime(self.image, (at, at))

    def images_sent(self):
        return [what for _, what in self.sent() if not what.startswith("note: ")]

    def sent(self):
        """(where, what) of each send: where the reply goes ('' the top level), what ("note: …" or the image's name)."""
        calls = []
        for call in self.messenger.mock_calls:
            name, args, kwargs = call
            if name == "send_message":
                calls.append((kwargs.get("reply_to_message_id", ""), "note: " + args[2]))
            elif name == "send_image":
                calls.append((kwargs.get("reply_to_message_id", ""), args[2].name))
        return calls


class WantedTest(Case):
    def test_only_absolute_image_files_there_and_not_too_many(self):
        (self.root / "notes.txt").write_text("x")
        big = self.root / "big.png"
        with big.open("wb") as handle:
            handle.truncate(turn_images.MAX_BYTES + 1)
        listed = [str(self.image), {"path": str(self.image), "note": "  扫码  登录 ", "urgent": True},
                  "qr.png", str(self.root / "notes.txt"), str(self.root / "gone.png"), str(big), {"note": "x"}, 7]
        self.assertEqual(wanted({FIELD: listed}), [(self.image, "", False), (self.image, "扫码 登录", True)])
        self.assertEqual(len(wanted({FIELD: [str(self.image)] * (MOST + 3)})), MOST)
        self.assertEqual(wanted({FIELD: "x"}), [])
        self.assertEqual(wanted({}), [])


class SendTest(Case):
    def test_a_topic_turns_image_goes_to_its_thread_with_its_line(self):
        self.images()({FIELD: [{"path": str(self.image), "note": "SeedHarbor 登录二维码（5 分钟有效）"}]})
        self.assertEqual(self.sent(), [("om_topic_root", "note: SeedHarbor 登录二维码（5 分钟有效）"),
                                       ("om_topic_root", "qr.png")])

    def test_an_urgent_one_goes_to_the_chat_too_naming_and_linking_its_topic(self):
        self.images()({FIELD: [{"path": str(self.image), "note": "扫码登录", "urgent": True}]})
        sent = self.sent()
        self.assertEqual(sent[:2], [("om_topic_root", "note: 扫码登录"), ("om_topic_root", "qr.png")])
        (where, line), image = sent[2], sent[3]
        self.assertEqual(where, "")
        self.assertTrue(line.startswith("note: T476 · 扫码登录（[到话题里看 ›](https://applink.feishu.cn/"), line)
        self.assertEqual(image, ("", "qr.png"))

    def test_a_thread_send_that_failed_goes_to_the_chat(self):
        self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: (
            "" if kwargs.get("reply_to_message_id") else "om_top")
        self.images()({FIELD: [str(self.image)]})
        self.assertEqual([where for where, _ in self.sent()], ["om_topic_root", "om_topic_root", "", ""])
        self.assertTrue(any("thread=- top=om_top" in line for line in self.logs), self.logs)

    def test_the_butlers_own_go_to_the_chat_only(self):
        self.images(topic=butler_topic_id(CHAT))({FIELD: [{"path": str(self.image), "note": "看这张", "urgent": True}]})
        self.assertEqual(self.sent(), [("", "note: 看这张"), ("", "qr.png")])  # No thread under his message (D1).

    def test_each_image_once_a_restart_too_and_a_file_written_again_is_new(self):
        checkpoint = {FIELD: [str(self.image)]}
        sender = self.images()
        sender(checkpoint)
        sender(checkpoint)
        self.assertEqual(len(self.sent()), 2)
        record = find_job_record(self.ctx.state_dir, job_key("om_turn", 3690))
        self.assertEqual(len(record["shown_images"]), 1)
        self.images()(checkpoint)  # A restarted runner: the record says it went.
        self.assertEqual(len(self.sent()), 2)
        self.rewrite(PNG + b" new")  # A new QR code in the same file.
        sender(checkpoint)
        self.assertEqual(len(self.sent()), 4)

    def test_a_qr_code_refreshed_into_the_same_file_is_sent_with_the_checkpoint_unchanged(self):
        sender = self.images()
        sender({FIELD: [str(self.image)], "updated_at": "15:00"})
        self.rewrite(PNG + b" refreshed")
        sender({FIELD: [str(self.image)], "updated_at": "15:00"})  # The same checkpoint, read again.
        sender({FIELD: [str(self.image)], "updated_at": "15:00"})  # The file as the last reading saw it: not again.
        self.assertEqual(self.images_sent(), ["qr.png", "qr.png"])
        self.rewrite(PNG + b" refreshed again")
        sender({FIELD: [str(self.image)], "updated_at": "15:01"})  # Only the time touched.
        self.assertEqual(len(self.images_sent()), 3)
        self.assertEqual(len(find_job_record(self.ctx.state_dir, job_key("om_turn", 3690))["shown_images"]), 3)

    def test_a_file_written_just_now_waits_for_the_next_reading_unless_the_turn_ends(self):
        now = [time.time()]
        sender = self.images(wall=lambda: now[0])
        checkpoint = {FIELD: [str(self.image)]}
        sender(checkpoint)  # A changed checkpoint was written after its images: taken at once.
        self.assertEqual(len(self.images_sent()), 1)
        self.rewrite(PNG + b" half", ago=0.2)
        now[0] = time.time()
        sender(checkpoint)  # Maybe still being written.
        self.assertEqual(len(self.images_sent()), 1)
        sender(checkpoint)  # The same as the reading before: whole.
        self.assertEqual(len(self.images_sent()), 2)
        self.rewrite(PNG + b" last", ago=0.2)
        now[0] = time.time()
        sender(checkpoint, final=True)  # The reading as the turn ends takes it.
        self.assertEqual(len(self.images_sent()), 3)

    def test_a_failure_never_reaches_the_turn(self):
        self.messenger.send_message.side_effect = RuntimeError("boom")
        self.images()({FIELD: [str(self.image)]})
        self.assertTrue(any("turn image failed" in line for line in self.logs))


class DeliveryTest(Case):
    """Images are claimed in memory and written to shown_images / shown_images_top* only once delivered,
    so failed sends retry (up to TRIES) and never exhaust top-level urgent quota; shown_image_files keeps
    the turn's paths even after a later checkpoint drops show_images."""

    def record(self):
        return find_job_record(self.ctx.state_dir, job_key("om_turn", 3690)) or {}

    def test_an_image_that_reached_nobody_takes_no_place_and_goes_again_at_the_next_reading(self):
        self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: ""
        sender = self.images()
        checkpoint = {FIELD: [str(self.image)]}
        sender(checkpoint)
        self.assertEqual(self.record().get(turn_images.SHOWN, []), [])
        self.assertTrue(any("turn image not delivered" in line and f"try 1/{turn_images.TRIES}" in line for line in self.logs),
                        self.logs)
        self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: "om_img_ok"
        sender(checkpoint)  # The same checkpoint read again: sent again, and this time it went.
        self.assertEqual(self.record()[turn_images.SHOWN], [turn_images.digest(self.image)])
        sent = len(self.images_sent())
        sender(checkpoint)
        self.images()(checkpoint)  # A restarted runner: the record says it went.
        self.assertEqual(len(self.images_sent()), sent)

    def test_one_that_never_goes_is_sent_tries_times_then_left(self):
        self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: ""
        sender = self.images()
        for _ in range(turn_images.TRIES + 2):
            sender({FIELD: [str(self.image)]})
        in_thread = [what for where, what in self.sent() if where and what == "qr.png"]
        self.assertEqual(len(in_thread), turn_images.TRIES)
        self.assertTrue(any(f"try {turn_images.TRIES}/{turn_images.TRIES}: left" in line for line in self.logs), self.logs)
        self.assertEqual(self.record().get(turn_images.SHOWN, []), [])

    def test_urgent_images_that_never_reached_the_top_level_leave_its_room_to_the_next(self):
        qrs = []
        for n in (1, 2, 3):
            qrs.append(self.root / f"qr{n}.png")
            qrs[-1].write_bytes(PNG + f" {n}".encode())
        self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: (
            "om_thread" if kwargs.get("reply_to_message_id") else "")  # The top level refuses them.
        sender = self.images()
        for qr in qrs[:2]:
            sender({FIELD: [{"path": str(qr), "note": "登录码", "urgent": True}]})
        self.assertNotIn(turn_images.SHOWN_TOP_PATHS, self.record())
        self.assertNotIn(turn_images.SHOWN_TOP, self.record())
        self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: "om_img_ok"
        sender({FIELD: [{"path": str(qrs[2]), "note": "登录码", "urgent": True}]})
        top = [what for where, what in self.sent() if where == "" and not what.startswith("note: ")]
        self.assertEqual(top, ["qr1.png", "qr2.png", "qr3.png"])  # Not held back by the two that never got there.
        self.assertEqual(self.record()[turn_images.SHOWN_TOP_PATHS], [str(qrs[2])])
        self.assertEqual(self.record()[turn_images.SHOWN_TOP], [turn_images.digest(qrs[2])])

    def test_urgent_top_quota_blocks_third_distinct_path_after_two_succeed(self):
        qrs = []
        for n in (1, 2, 3):
            qrs.append(self.root / f"u{n}.png")
            qrs[-1].write_bytes(PNG + f" u{n}".encode())
        sender = self.images()
        for qr in qrs:
            sender({FIELD: [{"path": str(qr), "note": "登录码", "urgent": True}]})
        top = [what for where, what in self.sent() if where == "" and not what.startswith("note: ")]
        self.assertEqual(top, ["u1.png", "u2.png"])
        self.assertEqual(self.record()[turn_images.SHOWN_TOP_PATHS], sorted([str(qrs[0]), str(qrs[1])]))
        # Same-path QR refresh still reaches the top level without consuming a new path slot.
        qrs[0].write_bytes(PNG + b" u1 refreshed")
        at = time.time() - 5.0
        os.utime(qrs[0], (at, at))
        sender({FIELD: [{"path": str(qrs[0]), "note": "登录码", "urgent": True}]})
        top_after = [what for where, what in self.sent() if where == "" and not what.startswith("note: ")]
        self.assertEqual(top_after, ["u1.png", "u2.png", "u1.png"])

    def test_what_a_reading_took_stays_in_the_record_after_the_checkpoint_drops_it(self):
        """The page's turn draws them from here (app/web_images.py shown) once the checkpoint asks a question instead."""
        from covey.core import shown_images

        sender = self.images()
        sender({FIELD: [{"path": str(self.image), "note": "扫码登录"}]})
        sender({"phase": "等你回答", "requires_user": True})
        self.assertEqual(self.record()[shown_images.RECORD], [{"path": str(self.image), "note": "扫码登录"}])
        self.images()({"phase": "等你回答"})  # A restarted runner keeps them too.
        self.assertEqual(shown_images.remembered(self.record()), [(str(self.image), "扫码登录")])

    def test_feishu_quiet_and_suppress_dm_still_record_web_files_without_retrying_or_using_top_quota(self):
        """Local feishu_quiet and lane_routing.should_suppress_dm customizations stay intact: suppressed turns do
        not log delivery failures or burn top-level urgent quota, while keeping shown_image_files for the web page."""
        from covey.core import shown_images

        with mock.patch("covey.core.placement.feishu_quiet", return_value=True), \
             mock.patch("covey.core.placement.feishu_owner_turn", return_value=False):
            sender = self.images(message="web-quiet-1")
            sender({FIELD: [{"path": str(self.image), "note": "网页二维码", "urgent": True}]})
            self.assertEqual(self.sent(), [])
            self.assertFalse(any("turn image not delivered" in line for line in self.logs), self.logs)
            rec = find_job_record(self.ctx.state_dir, job_key("web-quiet-1", 3690)) or {}
            self.assertEqual(rec.get(shown_images.RECORD), [{"path": str(self.image), "note": "网页二维码"}])
            self.assertNotIn(turn_images.SHOWN_TOP_PATHS, rec)

        self.logs.clear()
        with mock.patch("covey.app.lane_routing.should_suppress_dm", return_value=True):
            sender = self.images(message="om_side_1")
            sender({FIELD: [{"path": str(self.image), "note": "副线截图", "urgent": True}]})
            self.assertEqual([where for where, _ in self.sent()], ["om_topic_root", "om_topic_root"])
            rec = find_job_record(self.ctx.state_dir, job_key("om_side_1", 3690)) or {}
            self.assertNotIn(turn_images.SHOWN_TOP_PATHS, rec)
            self.assertEqual(rec.get(turn_images.SHOWN), [turn_images.digest(self.image)])


class MonitorTest(Case):
    def monitor(self, checkpoint, images):
        job = make_job(backend_process=SimpleNamespace(poll=lambda: None))
        return TaskMonitor(job, checkpoint, lambda *_: None, lambda **_: None, lambda *_: True, lambda _: None,
                           lambda: None, images=images)

    def test_the_monitor_tells_each_reading_changed_or_not_and_once_more_as_it_stops(self):
        checkpoint = self.root / "checkpoint.json"
        seen = []
        monitor = self.monitor(checkpoint, lambda cp, final=False: seen.append((cp.get("phase"), final)))
        write_json(checkpoint, {"phase": "等扫码", FIELD: [str(self.image)]})
        monitor.tick()
        monitor.tick()  # Unchanged: told again, its file may have been written again.
        self.assertEqual(seen, [("等扫码", False), ("等扫码", False)])
        write_json(checkpoint, {"phase": "已发二维码", FIELD: [str(self.image)]})  # Written after the last tick.
        monitor.thread.start()
        monitor.stop()
        self.assertEqual(seen[-1], ("已发二维码", True))

    def test_each_qr_code_refreshed_into_the_same_file_reaches_the_owner_once(self):
        """T1124: the model listed one file, refreshed the code into it again and again and touched nothing of the
        checkpoint, or only its time; the monitor told the sender of a changed checkpoint only, and one code went."""
        checkpoint = self.root / "checkpoint.json"
        monitor = self.monitor(checkpoint, self.images())
        write_json(checkpoint, {"phase": "等你扫码", "updated_at": "14:57", FIELD: [
            {"path": str(self.image), "note": "扫码登录", "urgent": True}]})
        monitor.tick()
        self.assertEqual(self.images_sent(), ["qr.png", "qr.png"])  # The topic's thread and the chat.
        self.rewrite(PNG + b" 14:58")
        monitor.tick()
        monitor.tick()
        self.assertEqual(len(self.images_sent()), 4)
        self.rewrite(PNG + b" 14:59")
        write_json(checkpoint, {"phase": "等你扫码", "updated_at": "14:59", FIELD: [
            {"path": str(self.image), "note": "扫码登录", "urgent": True}]})
        monitor.tick()
        self.assertEqual(len(self.images_sent()), 6)
        monitor.thread.start()
        monitor.stop()
        self.assertEqual(len(self.images_sent()), 6)  # Nothing sent twice as it stops.


class MessengerTest(unittest.TestCase):
    def test_an_image_goes_in_the_thread_of_its_reply_under_a_key_run_in_its_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qr.png"
            path.write_bytes(PNG)
            done = subprocess.CompletedProcess([], 0, json.dumps({"data": {"message_id": "om_image"}}), "")
            with mock.patch("covey.feishu.messenger.subprocess.run", return_value=done) as run:
                got = Messenger(lambda _: None).send_image("unit", CHAT, path, "img-1", voice=Voice("lark", "LARK"),
                                                           reply_to_message_id="om_root")
            self.assertEqual(got, "om_image")
            argv, kwargs = run.call_args.args[0], run.call_args.kwargs
            self.assertEqual(kwargs["cwd"], directory)
            for part in ("+messages-reply", "--reply-in-thread", "--image", "qr.png", "--idempotency-key"):
                self.assertIn(part, argv)
            failed = subprocess.CompletedProcess([], 1, "", "boom")
            with mock.patch("covey.feishu.messenger.subprocess.run", return_value=failed):
                self.assertEqual(Messenger(lambda _: None).send_image("unit", CHAT, path, "img-2", voice=Voice("lark", "LARK")), "")


if __name__ == "__main__":
    unittest.main()
