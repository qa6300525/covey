"""Chat plugins' pictures by what they are (app/web/web_plugin_images.py): which pictures a page of messages shows, the ids the page
has put on them in place, and the prewarm that fetches the rest one at a time behind the owner's own fetches."""
from __future__ import annotations

import threading
import time
import unittest

from covey.app.web import web_plugin_images as wpi, web_plugins
from covey.core import plugin_logs


def page() -> list[dict]:
    return [
        {
            "msg_id": "m1",
            "sender": {"id": "u1", "name": "林屿", "avatar_key": "av_lin"},
            "attachments": [
                {"kind": "image", "name": "图片", "resource_key": "img_1"},
                {"kind": "sticker", "name": "表情", "resource_key": "stk_1"},
                {"kind": "file", "name": "a.pdf", "resource_key": "file_1"},  # A file is not a picture.
            ],
            "reactions": [{"key": "THUMBSUP", "emoji": "👍", "label": "赞", "count": 2}],
        },
        {
            "msg_id": "m2",
            "sender": {"id": "u2", "name": "张骞", "avatar_key": "av_z"},
            "rich_blocks": [
                {"type": "paragraph", "spans": [{"type": "emotion", "key": "SMILE", "emoji": "🙂", "label": "笑"}]},
                {"type": "image", "resource_key": "img_2", "width": 800, "height": 600},
            ],
            "card": {"blocks": [{"type": "container", "blocks": [{"type": "image", "resource_key": "img_card"}]}]},
            "thread_preview": [{"msg_id": "r1", "sender_name": "林屿", "avatar_key": "av_lin", "text": "好"}],
        },
    ]


class FoundAndAttachTest(unittest.TestCase):
    def test_the_pictures_avatars_and_emoji_a_page_shows(self):
        seen = wpi.found(page())
        self.assertEqual(seen.pictures, {"img_1": ("m1", "image"), "stk_1": ("m1", "sticker"), "img_2": ("m2", "image"),
                                         "img_card": ("m2", "image")})
        self.assertEqual(list(seen.avatars), ["av_lin", "av_z"])
        self.assertEqual(list(seen.emojis), ["THUMBSUP", "SMILE"])

    def test_the_known_ids_go_in_place_and_nothing_else_changes(self):
        messages = page()
        count = wpi.attach(messages, {"img_1": {"id": "a" * 32}, "img_card": {"id": "c" * 32}}, {"av_lin": {"id": "b" * 32}},
                           {"THUMBSUP": {"id": "d" * 32}})
        self.assertEqual(count, 5)
        first, second = messages
        self.assertEqual(first["attachments"][0]["image_id"], "a" * 32)
        self.assertNotIn("image_id", first["attachments"][1])
        self.assertNotIn("image_id", first["attachments"][2])
        self.assertEqual(first["sender"]["avatar_image_id"], "b" * 32)
        self.assertEqual(first["reactions"][0]["image_id"], "d" * 32)
        self.assertNotIn("avatar_image_id", second["sender"])
        self.assertEqual(second["thread_preview"][0]["avatar_image_id"], "b" * 32)
        self.assertEqual(second["card"]["blocks"][0]["blocks"][0]["image_id"], "c" * 32)
        self.assertNotIn("image_id", second["rich_blocks"][1])
        self.assertEqual(wpi.attach(messages, {}, {}, {}), 0)

    def test_a_cards_picture_gets_its_own_size_beside_the_size_the_card_draws_it_at(self):
        messages = [{"msg_id": "m1", "attachments": [{"kind": "image", "resource_key": "img_att"}],
                     "rich_blocks": [{"type": "image", "resource_key": "img_rich", "width": 800, "height": 600}],
                     "card": {"blocks": [
                         {"type": "image", "resource_key": "img_avatar", "width": 28, "height": 28},
                         {"type": "image", "resource_key": "img_said", "natural_width": 300, "natural_height": 200},
                         {"type": "image", "resource_key": "img_unknown_size"},
                     ]}}]
        known = {"img_att": {"id": "a" * 32, "w": 1024, "h": 768}, "img_rich": {"id": "b" * 32, "w": 800, "h": 600},
                 "img_avatar": {"id": "c" * 32, "w": 640, "h": 640}, "img_said": {"id": "d" * 32, "w": 900, "h": 600},
                 "img_unknown_size": {"id": "e" * 32, "w": 0, "h": 0}}
        self.assertEqual(wpi.attach(messages, known, {}, {}), 5)
        avatar, said, unknown = messages[0]["card"]["blocks"]
        self.assertEqual(avatar, {"type": "image", "resource_key": "img_avatar", "width": 28, "height": 28, "image_id": "c" * 32,
                                  "natural_width": 640, "natural_height": 640}, "the 28 px the card says stays")
        self.assertEqual((said["natural_width"], said["natural_height"]), (300, 200), "what the plugin said is kept")
        self.assertNotIn("natural_width", unknown)
        self.assertNotIn("natural_width", messages[0]["attachments"][0], "only a card's pictures")
        self.assertNotIn("natural_width", messages[0]["rich_blocks"][0])

    def test_a_picture_as_deep_as_a_card_keeps_one_gets_its_id(self):
        redactor = plugin_logs.PluginLogRing("chat-im")
        block = {"type": "rich", "blocks": [{"type": "image", "resource_key": "img_deep"}]}
        for _ in range(web_plugins.IM_CARD_MAX_DEPTH):
            block = {"type": "columns", "columns": [{"blocks": [block]}]}
        card = web_plugins._normalize_im_card({"blocks": [block]}, redactor)
        self.assertNotIn("truncated", card)
        threads = [{"thread_id": "t1", "root_message": {"msg_id": "m1", "card": card}}]
        shown = [threads]  # As WebPlugins._attach_known_images walks a page of threads.
        self.assertEqual(wpi.found(shown).pictures, {"img_deep": ("m1", "image")})
        self.assertEqual(wpi.attach(shown, {"img_deep": {"id": "f" * 32, "w": 64, "h": 64}}, {}, {}), 1)
        deep = card["blocks"][0]
        for _ in range(web_plugins.IM_CARD_MAX_DEPTH):
            deep = deep["columns"][0]["blocks"][0]
        self.assertEqual(deep["blocks"][0]["image_id"], "f" * 32)


class FlightsTest(unittest.TestCase):
    def test_the_second_fetch_waits_for_the_first(self):
        flights = wpi.Flights()
        mine = flights.claim(("p", "thumb", "k"))
        self.assertIsNotNone(mine)
        self.assertIsNone(flights.claim(("p", "thumb", "k")))
        self.assertIsNotNone(flights.claim(("p", "full", "k")), "another size is another fetch")
        done = []
        waiter = threading.Thread(target=lambda: (flights.wait(("p", "thumb", "k"), 5.0), done.append(True)))
        waiter.start()
        time.sleep(0.05)
        self.assertEqual(done, [])
        flights.release(("p", "thumb", "k"), mine)
        waiter.join(2.0)
        self.assertEqual(done, [True])
        self.assertIsNotNone(flights.claim(("p", "thumb", "k")))


class PrewarmTest(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.fetched: list[str] = []
        self.faces: list[tuple] = []
        self.busy = False
        self.gate = threading.Event()
        self.gate.set()
        self.lines: list[str] = []

    def picture(self, task):
        self.gate.wait(5.0)
        if task.resource_key == "boom":
            raise ValueError("bad picture")
        with self.lock:
            self.fetched.append(task.resource_key)

    def avatars(self, task):
        with self.lock:
            self.faces.append(task.keys)

    def make(self) -> wpi.Prewarm:
        return wpi.Prewarm(self.picture, self.avatars, lambda: self.busy, self.lines.append)

    def drained(self, warm: wpi.Prewarm) -> None:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with warm.lock:
                if not warm.running:
                    return
            time.sleep(0.01)
        self.fail("prewarm did not drain")

    def test_the_newest_pictures_of_a_page_first_and_its_avatars_before_them(self):
        warm = self.make()
        self.gate.clear()
        pictures = {f"k{i}": (f"m{i}", "image") for i in range(20)}  # Oldest first, as a page of messages comes.
        self.assertEqual(warm.want("p", "", "c1", pictures, ["av1"]), wpi.PREWARM_PER_PAGE + 1)
        self.gate.set()
        self.drained(warm)
        self.assertEqual(self.faces, [("av1",)])
        self.assertEqual(self.fetched, [f"k{i}" for i in range(19, 19 - wpi.PREWARM_PER_PAGE, -1)])

    def test_a_later_page_goes_first_the_same_picture_is_queued_once_and_a_failure_is_logged(self):
        warm = self.make()
        self.gate.clear()
        warm.want("p", "", "c1", {"a": ("m1", "image"), "boom": ("m2", "image")}, [])
        time.sleep(0.05)  # The worker holds the first task ("boom", the newest) at the gate.
        warm.want("p", "", "c2", {"b": ("m3", "image"), "a": ("m1", "image")}, [])
        self.gate.set()
        self.drained(warm)
        self.assertEqual(self.fetched, ["b", "a"])  # "a" stayed where the first page put it.
        self.assertEqual(len(self.lines), 1)
        self.assertIn("prewarm skipped one", self.lines[0])

    def test_it_waits_for_the_owners_own_fetches_and_drops_a_plugin_that_said_wait(self):
        warm = self.make()
        self.busy = True
        warm.want("q", "", "c2", {"b": ("m2", "image")}, [])  # Taken by the worker, which waits for the owner's fetches.
        warm.want("p", "", "c1", {"a": ("m1", "image")}, [])
        time.sleep(0.2)
        self.assertEqual(self.fetched, [], "nothing in front of what the owner is looking at")
        self.assertEqual(warm.drop_plugin("p"), 1)
        self.busy = False
        self.drained(warm)
        self.assertEqual(self.fetched, ["b"])

    def test_it_waits_a_moment_after_each_page_of_messages_the_owner_reads(self):
        warm = self.make()
        warm.want("p", "", "c1", {"a": ("m1", "image")}, [])
        time.sleep(0.2)
        self.assertEqual(self.fetched, [], "the page asks for what it shows next first")
        warm.want("p", "", "c2", {"b": ("m2", "image")}, [])  # The owner opened another chat.
        time.sleep(0.2)
        self.assertEqual(self.fetched, [], "a chat read just now holds it back again")
        self.drained(warm)
        self.assertEqual(self.fetched, ["a", "b"])

    def test_the_queue_keeps_the_newest_pages(self):
        warm = self.make()
        self.gate.clear()
        for n in range(6):
            warm.want("p", "", f"c{n}", {f"c{n}-k{i}": (f"m{i}", "image") for i in range(wpi.PREWARM_PER_PAGE)}, [])
        with warm.lock:
            waiting = len(warm.queue)
            dropped = warm.dropped
        self.assertLessEqual(waiting, wpi.PREWARM_QUEUE_MAX)
        self.assertGreater(dropped, 0)
        self.gate.set()
        self.drained(warm)
        self.assertTrue(all(key.startswith(("c5-", "c4-", "c3-", "c2-", "c0-")) for key in self.fetched))
        self.assertTrue(any(key.startswith("c5-") for key in self.fetched))


if __name__ == "__main__":
    unittest.main()
