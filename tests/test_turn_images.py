"""Images a running task shows its owner at once (app/turns/turn_images.py; T476, 2026-11-10: its QR codes, sent by the
model itself with lark-cli, landed in the thread of a relay card, not the topic's, and the owner never saw them;
T1124, 2026-12-01: 8 QR codes refreshed into the same file with the checkpoint unchanged, only the first sent)."""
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
from covey.app.turns import turn_images
from covey.app.turns.turn_images import FIELD, MOST, TurnImages, wanted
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

    def images(self, topic="t476", message="om_turn", wall=None, *, chat=CHAT, access=None):
        """The sender of a turn; ``wall`` says when its readings are (now, unset)."""
        job = make_job(job_id=3690, message_id=message, chat_id=chat, topic_id=topic)
        return TurnImages(self.ctx, job, messenger=self.messenger, voice=mock.Mock(), log=self.logs.append,
                          link=self.links, **({"wall": wall} if wall else {}),
                          **({"access": access} if access is not None else {}))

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

    def test_card_fallback_rocket_placeholder_image_is_filtered_out(self):
        import hashlib
        from covey.feishu import message_parts

        rocket = self.root / "rocket.png"
        rocket_bytes = b"\x89PNG\r\n\x1a\nrocket-fallback"
        rocket.write_bytes(rocket_bytes)
        rocket_sha = hashlib.sha256(rocket_bytes).hexdigest()
        with (mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_SIZES", frozenset({len(rocket_bytes)})),
              mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_SHA256S", frozenset({rocket_sha}))):
            self.assertEqual(wanted({FIELD: [str(rocket), str(self.image)]}), [(self.image, "", False)])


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

    def test_waiting_user_promotes_at_most_one_confirmation_image_to_top_level(self):
        from covey.core import butler

        second = self.root / "extra.png"
        second.write_bytes(PNG + b" 2")
        # A butler-opened 话题区 mirrors its question card to the top level, so one confirmation image is promoted there.
        write_json(self.ctx.state_dir / "topics" / "t476" / "topic.json",
                   {"chat_id": CHAT, "root_id": "om_topic_root", "topic_number": 476,
                    "origin": {"kind": "main", "request": "req1", "job_key": "k1", "message_id": "om_owner"}})
        prev = butler.configure_state(self.ctx.state_dir)
        self.addCleanup(butler.configure_state, prev)
        with mock.patch.dict(os.environ, {butler.ENV: "1"}):
            # Case 1: already sent to thread mid-turn, then final=True with requires_user promotes first image top-only.
            sender = self.images(message="om_wait_1")
            sender({FIELD: [{"path": str(self.image), "note": "确认图 1"}, {"path": str(second), "note": "确认图 2"}]})
            self.assertEqual(self.sent(), [
                ("om_topic_root", "note: 确认图 1"), ("om_topic_root", "qr.png"),
                ("om_topic_root", "note: 确认图 2"), ("om_topic_root", "extra.png"),
            ])
            sender({FIELD: [{"path": str(self.image), "note": "确认图 1"}, {"path": str(second), "note": "确认图 2"}],
                    "requires_user": True}, final=True)
            top_sends = [item for item in self.sent() if item[0] == ""]
            self.assertEqual([what for _, what in top_sends if not what.startswith("note: ")], ["qr.png"])
            self.assertEqual(len([item for item in self.sent() if item[0] == "om_topic_root"]), 4)

            # Case 2: fresh images first seen at final=True + requires_user promote only the first to top level.
            self.messenger.reset_mock()
            fresh_sender = self.images(message="om_wait_2")
            fresh_sender({FIELD: [str(self.image), str(second)], "requires_user": True}, final=True)
            top_fresh = [what for where, what in self.sent() if where == "" and not what.startswith("note: ")]
            thread_fresh = [what for where, what in self.sent() if where == "om_topic_root" and not what.startswith("note: ")]
            self.assertEqual(top_fresh, ["qr.png"])
            self.assertEqual(thread_fresh, ["qr.png", "extra.png"])

        # Case 3: with butler off (question_copy == NONE), no top-level promotion occurs.
        self.messenger.reset_mock()
        with mock.patch.dict(os.environ, {butler.ENV: "0"}):
            self.images(message="om_wait_3")({FIELD: [str(self.image)], "requires_user": True}, final=True)
            self.assertEqual([where for where, _ in self.sent() if where == ""], [])

    def test_private_topic_without_question_mirror_target_does_not_promote(self):
        from covey.core import butler, projects

        prev = butler.configure_state(self.ctx.state_dir)
        self.addCleanup(butler.configure_state, prev)
        with mock.patch.dict(os.environ, {butler.ENV: "1", projects.ENV: "1"}):
            # An un-relayed direct topic (no butler/web origin, not a project member) mirrors no question card.
            self.images(message="om_direct")({FIELD: [str(self.image)], "requires_user": True}, final=True)
            self.assertEqual([where for where, _ in self.sent() if where == ""], [])

            # A project member topic does mirror its question card to the private chat's top level, so it promotes one.
            self.messenger.reset_mock()
            write_json(self.ctx.state_dir / "topics" / "t476" / "topic.json",
                       {"chat_id": CHAT, "root_id": "om_topic_root", "topic_number": 476,
                        "project": {"id": "proj01", "role": projects.MEMBER}})
            self.images(message="om_member")({FIELD: [str(self.image)], "requires_user": True}, final=True)
            self.assertEqual([what for where, what in self.sent() if where == "" and not what.startswith("note: ")], ["qr.png"])

    def test_group_topics_never_send_images_to_chat_top_level(self):
        from covey.app.access import Access
        from covey.core import butler, groups, spaces

        team = "oc_team_group"
        write_json(self.ctx.state_dir / "topics" / "t_group" / "topic.json",
                   {"chat_id": team, "root_id": "om_topic_root", "topic_number": 501})
        groups.save_group(self.ctx.state_dir, team, lambda rec: {**rec, "active": True, "external": False})

        runtime = SimpleNamespace(state_dir=self.ctx.state_dir, owner_open_id="ou_owner", log=self.logs.append)
        access = Access(runtime)
        access.remember_owner_chat(CHAT)
        prev = butler.configure_state(self.ctx.state_dir)
        self.addCleanup(butler.configure_state, prev)

        with mock.patch.dict(os.environ, {butler.ENV: "1"}):
            # 1. Waiting-user promotion stays in the group topic's thread only, nothing at the group's top level.
            for label, acc in (("disk_only", None), ("with_access", access)):
                with self.subTest(label):
                    self.messenger.reset_mock()
                    sender = self.images(topic="t_group", message=f"om_grp_{label}", chat=team, access=acc)
                    sender({FIELD: [{"path": str(self.image), "note": "图 1 · 方案 A", "urgent": False}]})
                    sender({FIELD: [{"path": str(self.image), "note": "图 1 · 方案 A", "urgent": False}],
                            "requires_user": True}, final=True)
                    self.assertEqual(self.sent(), [("om_topic_root", "note: 图 1 · 方案 A"), ("om_topic_root", "qr.png")])

            # 2. Urgent images in a team group also stay in the topic's thread only.
            self.messenger.reset_mock()
            self.images(topic="t_group", message="om_grp_urgent", chat=team, access=access)(
                {FIELD: [{"path": str(self.image), "note": "扫码登录", "urgent": True}]})
            self.assertEqual(self.sent(), [("om_topic_root", "note: 扫码登录"), ("om_topic_root", "qr.png")])

            # 3. Even when the thread image send fails, a group topic never falls back to the group's top level.
            self.messenger.reset_mock()
            self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: ""
            self.images(topic="t_group", message="om_grp_fail", chat=team, access=access)({FIELD: [str(self.image)]})
            self.assertEqual([where for where, _ in self.sent()], ["om_topic_root", "om_topic_root"])
            self.assertTrue(any("thread=- top=-" in line for line in self.logs), self.logs)

            # 4. A proxy topic never sends to the proxy group's top level either.
            self.messenger.reset_mock()
            self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: "om_img_1"
            proxy_dir = self.ctx.state_dir / "topics" / "t_proxy"
            write_json(proxy_dir / "topic.json", {"chat_id": "oc_proxy", "root_id": "om_topic_root", "proxy": "p2p:ou_x"})
            proxy_ctx = make_context(self.root, reply_to_message_id="om_topic_root")
            proxy_ctx.history_path = proxy_dir / "history.jsonl"
            proxy_job = make_job(job_id=3691, message_id="om_proxy_urgent", chat_id="oc_proxy", topic_id="t_proxy")
            TurnImages(proxy_ctx, proxy_job, messenger=self.messenger, voice=mock.Mock(), log=self.logs.append,
                       link=self.links, access=access)({FIELD: [{"path": str(self.image), "note": "扫码", "urgent": True}]})
            self.assertEqual([where for where, _ in self.sent()], ["om_topic_root", "om_topic_root"])

            # 5. A personal group (spaces.personal_groups) still allows top-level urgent & promoted images.
            personal = "oc_personal_group"
            write_json(self.ctx.state_dir / "topics" / "t_personal" / "topic.json",
                       {"chat_id": personal, "root_id": "om_topic_root", "topic_number": 500,
                        "origin": {"kind": "main", "request": "req2", "job_key": "k2", "message_id": "om_owner"}})
            access.spaces = spaces.Settings(personal_groups=frozenset({personal}))
            self.messenger.reset_mock()
            self.images(topic="t_personal", message="om_personal_wait", chat=personal, access=access)(
                {FIELD: [{"path": str(self.image), "note": "个人群样张"}], "requires_user": True}, final=True)
            self.assertEqual([where for where, _ in self.sent()], ["om_topic_root", "om_topic_root", "", ""])

    def test_top_level_allowed_fails_closed_for_unknown_groups_stale_spaces_and_proxy_groups(self):
        from covey.app.access import Access, OWNER_CHAT, OWNER_CHATS, top_level_allowed
        from covey.core import groups, proxy, spaces

        runtime = SimpleNamespace(state_dir=self.ctx.state_dir, owner_open_id="ou_owner", log=self.logs.append)
        access = Access(runtime)
        access.spaces = spaces.Settings(owner_accounts=frozenset({"ou_other"}))
        access.remember_owner_chat(CHAT)
        access.remember_account_chat("ou_other", "oc_alias_dm")

        # 1. An unrecorded multi-person group (no groups/*.json or spaces/*.json yet) is blocked once owner chat exists.
        unknown_group = "oc_new_topic_group"
        self.assertFalse(top_level_allowed(self.ctx.state_dir, unknown_group, self.ctx, access))
        self.assertFalse(top_level_allowed(self.ctx.state_dir, unknown_group, self.ctx, None))

        # 2. The owner's primary and alias private chats stay allowed with or without Access.
        self.assertTrue(top_level_allowed(self.ctx.state_dir, CHAT, self.ctx, access))
        self.assertTrue(top_level_allowed(self.ctx.state_dir, CHAT, self.ctx, None))
        self.assertTrue(top_level_allowed(self.ctx.state_dir, "oc_alias_dm", self.ctx, access))
        self.assertTrue(top_level_allowed(self.ctx.state_dir, "oc_alias_dm", self.ctx, None))

        # 3. A group removed from personal_groups is not allowed by a stale spaces/*.json personal record.
        former = "oc_former_personal"
        spaces.save_space(self.ctx.state_dir, former, spaces.PERSONAL, title="旧个人群")
        self.assertFalse(top_level_allowed(self.ctx.state_dir, former, self.ctx, access))
        # Even without owner_chat recorded yet, Access does not trust stale personal space records over settings.
        (self.ctx.state_dir / OWNER_CHAT).unlink()
        (self.ctx.state_dir / OWNER_CHATS).unlink()
        access.files.clear()
        groups.save_group(self.ctx.state_dir, former, lambda rec: {**rec, "active": True, "external": False})
        self.assertFalse(top_level_allowed(self.ctx.state_dir, former, self.ctx, access))
        self.assertFalse(top_level_allowed(self.ctx.state_dir, former, self.ctx, None))

        # 4. Proxy groups are blocked even when Access is None and ctx is not a proxy_topic.
        proxy.write_settings(self.ctx.state_dir, {"group_chat_id": "oc_proxy_group"})
        self.assertFalse(top_level_allowed(self.ctx.state_dir, "oc_proxy_group", self.ctx, None))

        # 5. Missing state_dir without an authoritative Access match fails closed.
        self.assertFalse(top_level_allowed(None, CHAT, self.ctx, None))

    def test_batch_urgent_images_send_in_order_and_throttle_top_level_to_one(self):
        shots = []
        for idx in range(1, 5):
            shot = self.root / f"shot_{idx}.png"
            shot.write_bytes(PNG + f" {idx}".encode())
            shots.append(shot)

        starts = []
        with mock.patch.object(turn_images.background, "start",
                               side_effect=lambda kind, fn, *args: (starts.append(kind), fn(*args))):
            sender = self.images(message="om_batch_urgent")
            sender({FIELD: [{"path": str(p), "note": f"验收图 {i}", "urgent": True}
                            for i, p in enumerate(shots, 1)]})

        # All 4 images go in one serialized background batch so note + image pairs stay strictly paired.
        self.assertEqual(len(starts), 1)
        sent = self.sent()
        thread_items = [what for where, what in sent if where == "om_topic_root"]
        self.assertEqual(thread_items, [
            "note: 验收图 1", "shot_1.png",
            "note: 验收图 2", "shot_2.png",
            "note: 验收图 3", "shot_3.png",
            "note: 验收图 4", "shot_4.png",
        ])
        top_items = [what for where, what in sent if where == ""]
        self.assertEqual(len(top_items), 2)
        self.assertIn("T476 · 验收图 1 · 另有 3 张在话题里", top_items[0])
        self.assertEqual(top_items[1], "shot_1.png")
        self.assertEqual(sum("throttled=True" in line for line in self.logs), 3)

    def test_distinct_urgent_paths_are_capped_per_turn_while_same_path_refreshes_keep_going(self):
        qr1 = self.root / "qr1.png"
        qr2 = self.root / "qr2.png"
        qr3 = self.root / "qr3.png"
        for i, path in enumerate((qr1, qr2, qr3), 1):
            path.write_bytes(PNG + f" p{i}".encode())

        sender = self.images(message="om_urgent_cap")
        sender({FIELD: [{"path": str(qr1), "note": "登录码 1", "urgent": True}]})
        sender({FIELD: [{"path": str(qr2), "note": "登录码 2", "urgent": True}]})
        sender({FIELD: [{"path": str(qr3), "note": "普通图误标急", "urgent": True}]})
        top_before_refresh = [what for where, what in self.sent() if where == "" and not what.startswith("note: ")]
        self.assertEqual(top_before_refresh, ["qr1.png", "qr2.png"])

        # Refreshing qr1 in place (new digest, same path) still mirrors to top level so QR login stays usable.
        qr1.write_bytes(PNG + b" refreshed")
        at = time.time() - 5.0
        os.utime(qr1, (at, at))
        sender({FIELD: [{"path": str(qr1), "note": "登录码 1", "urgent": True}]})
        top_after_refresh = [what for where, what in self.sent() if where == "" and not what.startswith("note: ")]
        self.assertEqual(top_after_refresh, ["qr1.png", "qr2.png", "qr1.png"])

    def test_explicit_urgent_wins_over_waiting_user_promotion_in_same_batch(self):
        from covey.core import butler

        qr = self.root / "login_qr.png"
        qr.write_bytes(PNG + b" qr")
        write_json(self.ctx.state_dir / "topics" / "t476" / "topic.json",
                   {"chat_id": CHAT, "root_id": "om_topic_root", "topic_number": 476,
                    "origin": {"kind": "main", "request": "req1", "job_key": "k1", "message_id": "om_owner"}})
        prev = butler.configure_state(self.ctx.state_dir)
        self.addCleanup(butler.configure_state, prev)
        with mock.patch.dict(os.environ, {butler.ENV: "1"}):
            self.images(message="om_prio")({FIELD: [
                {"path": str(self.image), "note": "普通预览"},
                {"path": str(qr), "note": "扫码登录", "urgent": True},
            ], "requires_user": True}, final=True)
        top_images = [what for where, what in self.sent() if where == "" and not what.startswith("note: ")]
        self.assertEqual(top_images, ["login_qr.png"])

    def test_thread_send_failures_cap_top_level_fallback_to_one_per_batch(self):
        second = self.root / "second.png"
        second.write_bytes(PNG + b" 2")
        self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: (
            "" if kwargs.get("reply_to_message_id") else "om_top")
        self.images(message="om_fallback_cap")({FIELD: [str(self.image), str(second)]})
        top_images = [what for where, what in self.sent() if where == "" and not what.startswith("note: ")]
        self.assertEqual(top_images, ["qr.png"])

    def test_concurrent_batches_serialize_note_and_image_pairs(self):
        import threading

        second = self.root / "second.png"
        second.write_bytes(PNG + b" 2")
        events = []
        entered_first = threading.Event()
        release_first = threading.Event()

        def slow_note(profile, chat, text, key, **kwargs):
            events.append(("note", text))
            if text == "第一张":
                entered_first.set()
                release_first.wait(timeout=2.0)

        def record_image(profile, chat, path, key, **kwargs):
            events.append(("image", path.name))
            return "om_img"

        self.messenger.send_message.side_effect = slow_note
        self.messenger.send_image.side_effect = record_image
        sender = self.images(message="om_serial")

        threads = []
        with mock.patch.object(turn_images.background, "start",
                               side_effect=lambda kind, fn, *args: threads.append(
                                   threading.Thread(target=fn, args=args)) or threads[-1].start()):
            sender({FIELD: [{"path": str(self.image), "note": "第一张"}]})
            self.assertTrue(entered_first.wait(timeout=2.0))
            sender({FIELD: [{"path": str(second), "note": "第二张"}]})
            time.sleep(0.02)
            release_first.set()
            for t in threads:
                t.join(timeout=2.0)

        self.assertEqual(events, [("note", "第一张"), ("image", "qr.png"), ("note", "第二张"), ("image", "second.png")])

    def test_top_level_sent_state_persists_across_restarts_and_thread_fallback_writes_sent_top(self):
        from covey.core import butler

        write_json(self.ctx.state_dir / "topics" / "t476" / "topic.json",
                   {"chat_id": CHAT, "root_id": "om_topic_root", "topic_number": 476,
                    "origin": {"kind": "main", "request": "req1", "job_key": "k1", "message_id": "om_owner"}})
        prev = butler.configure_state(self.ctx.state_dir)
        self.addCleanup(butler.configure_state, prev)

        # 1. Urgent mirror persists shown_images_top & shown_images_top_paths; a restarted runner restores both.
        qr1 = self.root / "qr_p1.png"
        qr2 = self.root / "qr_p2.png"
        qr3 = self.root / "qr_p3.png"
        for idx, path in enumerate((qr1, qr2, qr3), 1):
            path.write_bytes(PNG + f" r{idx}".encode())
        with mock.patch.dict(os.environ, {butler.ENV: "1"}):
            sender1 = self.images(message="om_persist_top")
            sender1({FIELD: [{"path": str(qr1), "note": "登录 1", "urgent": True}]})
            sender1({FIELD: [{"path": str(qr2), "note": "登录 2", "urgent": True}]})
            rec = find_job_record(self.ctx.state_dir, job_key("om_persist_top", 3690))
            self.assertEqual(len(rec[turn_images.SHOWN_TOP]), 2)
            self.assertEqual(set(rec[turn_images.SHOWN_TOP_PATHS]), {str(qr1), str(qr2)})

            self.messenger.reset_mock()
            restarted = self.images(message="om_persist_top")
            restarted({FIELD: [{"path": str(qr3), "note": "第 3 路径被限流", "urgent": True}]})
            self.assertEqual([where for where, _ in self.sent() if where == ""], [],
                             "restarted runner must keep TOP_URGENT_PATHS cap from disk")
            restarted({FIELD: [{"path": str(qr1), "note": "登录 1"}], "requires_user": True}, final=True)
            self.assertEqual([where for where, _ in self.sent() if where == ""], [],
                             "restarted runner must not re-promote when sent_top is already persisted")

            # 2. Thread-send failure top-level fallback in send() persists sent_top so a restarted runner does not re-promote.
            self.messenger.reset_mock()
            self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: (
                "" if kwargs.get("reply_to_message_id") else "om_top_fb")
            fb_sender = self.images(message="om_fb_persist")
            fb_sender({FIELD: [{"path": str(self.image), "note": "普通预览"}]})
            fb_rec = find_job_record(self.ctx.state_dir, job_key("om_fb_persist", 3690))
            mark = turn_images.digest(self.image)
            self.assertIn(mark, fb_rec.get(turn_images.SHOWN_TOP, []))

            self.messenger.reset_mock()
            self.messenger.send_image.side_effect = lambda profile, chat, path, key, **kwargs: "om_img_ok"
            fb_restarted = self.images(message="om_fb_persist")
            fb_restarted({FIELD: [{"path": str(self.image), "note": "普通预览"}], "requires_user": True}, final=True)
            self.assertEqual([where for where, _ in self.sent() if where == ""], [],
                             "persisted sent_top from send() fallback must block duplicate top-level promotion")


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
