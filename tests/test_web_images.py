"""网页工作台的图片 (app/web/web_images.py, data contract v19): the images the owner sent and the ones a task showed him go up to the page once
each (a thumbnail and a large one, POST /sync/image) and the turn carries their ids; no local path is ever in what is pushed (the attachment
block becomes its "附件：…" line); only received files of this state directory are read; an image of a message older than KEEP_DAYS is
``gone`` and not sent; a page that does not take images holds them back and the items go on."""
from __future__ import annotations

import base64
import io
import json
import struct
import threading
import unittest
import zlib
from unittest import mock

try:  # Pillow is optional (app/web/web_images.py): without it the tests of what it makes skip, the rest still run.
    from PIL import Image
except ImportError:  # pragma: no cover - depends on the machine
    Image = None

needs_pillow = unittest.skipUnless(Image, "needs Pillow (optional): the thumbnail and the large image are made by it")

from covey.app.answers import SKIPPED, answer_message
from covey.app.web import web_images
from covey.app.steer.source_watch import EDIT_HEAD
from covey.core.attachments import ATTACHMENTS_HEADER, ATTACHMENTS_HINT, FAILED_HEADER, attachment_line
from covey.core.history_storage import append_history
from covey.core.state import write_json
from support.records import write_job, write_topic

from test_project_lead import CHAT
from test_web_sync import KEY, T0, TOPIC, Web, WebCase


class ImageWeb(Web):
    """The fake page, which also takes images: ``images`` (id, v) -> the request; ``have`` the ids it says it has; ``refuse``
    a status for the image paths alone."""

    def __init__(self, test):
        self.images, self.have, self.refuse, self.refuse_image, self.refuse_batch = {}, set(), 0, 0, 0
        super().__init__(test)

    def handle(self, handler, body):
        if handler.path.startswith("/sync/image") and handler.headers.get("Authorization") == "Bearer " + KEY:
            request = json.loads(body)
            is_batch_body = isinstance(request, dict) and isinstance(request.get("items"), list)
            self.seen.append((handler.command, handler.path, "batch" if is_batch_body else None))
            status, answer = 200, {"ok": True}
            if self.refuse or (self.refuse_image and handler.path == "/sync/image" and not is_batch_body):
                status, answer = self.refuse or self.refuse_image, {"ok": False}
            elif handler.path == "/sync/images/batch" or (handler.path == "/sync/image" and is_batch_body):
                if self.refuse_batch:
                    status, answer = self.refuse_batch, {"ok": False}
                else:
                    uploaded = []
                    for item in request.get("items") or ():
                        self.images[(item["id"], item["v"])] = item
                        uploaded.append(item["id"])
                    answer = {"ok": True, "uploaded": uploaded}
            elif handler.path.startswith("/sync/images/have"):
                answer = {"have": [each for each in request["ids"] if each in self.have]}
                if self.limits is not None:  # Web.limits: a page of data contract v44 says what it takes here too.
                    answer["limits"] = self.limits
            else:
                self.images[(request["id"], request["v"])] = request
            payload = json.dumps(answer).encode()
            handler.send_response(status)
            handler.send_header("Content-Length", str(len(payload)))
            handler.end_headers()
            handler.wfile.write(payload)
            return
        super().handle(handler, body)


def png(path, size=(1200, 800), color=(30, 120, 200)):
    """A one-colour RGB PNG at ``path``, written with the standard library so a machine without Pillow has it too."""
    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = size

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    row = b"\0" + bytes(color) * width
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))
    return path


class ImagesCase(WebCase):
    def setUp(self):
        super().setUp()
        self.web = ImageWeb(self)
        write_json(self.state / "web.json", {"base_url": self.web.server.base_url, "key_file": str(self.state / "key.txt")})
        self.media = self.state / "topics" / TOPIC / "incoming_media"

    def said_with(self, *paths, words="看这张图", display=True, time=None):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, origin={"title": "截图"},
                    workspace_name="ws1")
        write_job(self.state, "k-img", topic_id=TOPIC, chat_id=CHAT, job_id=7, status="done", model="opus", message_id="om_1")
        block = [ATTACHMENTS_HEADER, *(attachment_line("image", n, path) for n, path in enumerate(paths, 1)), ATTACHMENTS_HINT]
        content = words + "\n\n" + "\n\n".join(block)
        event = {"message_id": "om_1", **({"display_content": f"{words}\n附件：图片 {len(paths)} 张"} if display else {})}
        history = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(history, "user", content, event)
        if time is not None:  # An older message: its line's time.
            rows = history.read_text().splitlines()
            row = json.loads(rows[-1])
            row["time"] = time
            history.write_text("\n".join([*rows[:-1], json.dumps(row, ensure_ascii=False)]) + "\n")
        append_history(history, "assistant", "看到了", {"message_id": "om_a"})

    def owner_turn(self):
        return [item for item in self.web.items("turn") if item["data"]["role"] == "owner"][-1]["data"]

    def pushed_text(self):
        return json.dumps([batch for batch in self.web.upserts], ensure_ascii=False)


class ScrubTest(ImagesCase):
    def test_the_attachment_block_becomes_its_line_and_other_paths_a_word(self):
        path = "/x/state/topics/ab/incoming_media/om_1-1-img.png"
        block = "\n".join([ATTACHMENTS_HEADER, "", attachment_line("image", 1, path), attachment_line("file", 1, "/x/a.pdf", "a.pdf"),
                           "", ATTACHMENTS_HINT])
        self.assertEqual(web_images.scrub("看看\n\n" + block), "看看\n\n附件：图片 1 张、文件 1 个")
        self.assertEqual(web_images.scrub("看看\n附件：图片 1 张\n" + block), "看看\n附件：图片 1 张")  # A display text has the line already.
        self.assertEqual(web_images.scrub(f"截图: {path}\n再看 `{path}`"), "截图: （图片）\n再看 （图片）")
        self.assertEqual(web_images.scrub("好\n" + FAILED_HEADER + "\n- 图片 1: timeout"), "好\n附件：1 个下载失败")
        self.assertEqual(web_images.scrub("没有附件的话"), "没有附件的话")


class SentImageTest(ImagesCase):
    @needs_pillow
    def test_an_image_the_owner_sent_goes_up_once_and_its_turn_carries_its_id_not_its_path(self):
        path = png(self.media / "om_1-1-img_v3.png")
        self.said_with(path, display=False)  # An answer's line has no display text: its words were pushed whole, path and all.
        self.sync.push_once(T0)
        # The pass's step read it and sent the image; the quick look after it built the topic again, now with it (T673: before, the
        # turn went out without it and got it a step later).
        ident = web_images.file_id(path)
        self.assertEqual(self.owner_turn()["images"], [{"id": ident, "kind": "sent", "w": 1200, "h": 800}])
        self.assertEqual(len([item for item in self.web.items("turn") if item["key"] == f"{TOPIC}:1"]), 1)  # Only that read of it.
        self.assertEqual(sorted(self.web.images), [(ident, "full"), (ident, "thumb")])
        thumb = self.web.images[(ident, "thumb")]
        self.assertEqual((thumb["mime"], thumb["w"], thumb["h"]), ("image/webp", 1200, 800))
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(thumb["data"]))).size, (480, 320))
        self.sync.push_once(T0 + 1)  # Its topic is built again, now with it.
        turn = self.owner_turn()
        self.assertEqual(turn["images"], [{"id": ident, "kind": "sent", "w": 1200, "h": 800}])
        self.assertEqual(turn["body"], "看这张图\n\n附件：图片 1 张")
        self.assertNotIn(str(self.state), self.pushed_text())
        self.assertNotIn("incoming_media", self.pushed_text())
        sent = len(self.web.images)
        self.sync.collector.touch(TOPIC)
        self.sync.push_once(T0 + 2)
        self.assertEqual(len(self.web.images), sent)  # Never twice.
        again = web_images.WebImages(self.state)  # A restart: the ledger knows it is on the page.
        self.assertEqual(again.sent(f"`{path}`", TOPIC, T0, T0)[0]["id"], ident)
        self.assertEqual(again.pending, {})

    def test_an_image_the_page_has_already_is_not_sent_again(self):
        path = png(self.media / "om_1-1-img.png")
        self.web.have.add(web_images.file_id(path))
        self.said_with(path)
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        self.assertEqual(self.web.images, {})
        self.assertEqual(self.owner_turn()["images"][0]["id"], web_images.file_id(path))

    def test_only_received_files_of_this_state_directory_are_read(self):
        outside = png(self.state / "secret.png")
        elsewhere = png(self.state / "other" / "incoming_media" / "x.png")
        self.said_with(outside, elsewhere)
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        self.assertEqual(self.web.images, {})
        self.assertNotIn("images", self.owner_turn())
        self.assertNotIn(str(self.state), self.pushed_text())

    def test_the_image_of_a_message_older_than_the_page_keeps_is_gone_and_not_sent(self):
        path = png(self.media / "om_1-1-img.png")
        self.said_with(path, time="2020-01-01T00:00:00+08:00")
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        self.assertEqual(self.web.images, {})
        self.assertEqual(self.owner_turn()["images"], [{"id": "", "kind": "sent", "gone": True}])

    def test_a_page_without_images_holds_them_back_and_the_items_go_on(self):
        path = png(self.media / "om_1-1-img.png")
        self.said_with(path)
        self.web.refuse = 404
        self.assertGreater(self.sync.push_once(T0), 0)
        self.assertEqual(len([line for line in self.logs if "web sync images failed" in line]), 1)
        self.web.refuse = 0
        self.sync.push_once(T0 + 10)  # Held back IMAGES_WAIT seconds.
        self.assertEqual(self.web.images, {})
        self.sync.push_once(T0 + 400)
        self.assertEqual(len(self.web.images), 2)

    def test_an_image_the_page_refuses_is_not_sent_again(self):
        path = png(self.media / "om_1-1-img.png")
        self.said_with(path)
        self.web.refuse_image = 413
        self.sync.push_once(T0)
        self.sync.collector.touch(TOPIC)
        self.sync.push_once(T0 + 1)
        self.sync.push_once(T0 + 2)
        self.assertEqual(sum(1 for each in self.web.seen if each[1] == "/sync/image"), 1)
        self.assertNotIn("images", self.owner_turn())
        self.assertEqual([line for line in self.logs if "web sync images failed" in line], [])  # Not the page's failure: one image's.

    def test_without_pillow_a_small_image_goes_as_it_is_and_a_large_one_not_at_all(self):
        small = png(self.media / "om_1-1-small.png", size=(40, 30))
        large = self.media / "om_1-2-large.png"
        large.write_bytes(b"\x89PNG" + b"0" * (web_images.MAX_PART + 10))
        self.said_with(small, large)
        with mock.patch.object(web_images, "Image", None):
            self.sync.push_once(T0)
            self.sync.push_once(T0 + 1)
        ident = web_images.file_id(small)
        self.assertEqual(sorted(self.web.images), [(ident, "full"), (ident, "thumb")])
        self.assertEqual(self.web.images[(ident, "full")]["mime"], "image/png")
        self.assertEqual([each["id"] for each in self.owner_turn()["images"]], [ident])

    def test_a_page_that_says_it_takes_larger_images_gets_them(self):
        """Data contract v44: the page's ``limits.image_bytes`` (here 4 MiB) lifts MAX_PART; without Pillow an image of 800 KB, which
        an older page would not get, goes up as it is."""
        large = self.media / "om_1-1-large.png"
        large.parent.mkdir(parents=True, exist_ok=True)
        large.write_bytes(b"\x89PNG" + b"0" * 800_000)
        self.said_with(large)
        self.web.limits = {"body_bytes": 8 * 1024 * 1024, "image_bytes": 4 * 1024 * 1024, "store": "file"}
        self.sync.client.rate = 50_000_000  # A fast way to the page (T876: a slow one keeps images smaller).
        with mock.patch.object(web_images, "Image", None):
            self.sync.push_once(T0)
            self.sync.push_once(T0 + 1)
        ident = web_images.file_id(large)
        self.assertEqual(self.sync.client.image_bytes(), 3_000_000)
        self.assertEqual(sorted(self.web.images), [(ident, "full"), (ident, "thumb")])
        self.assertEqual(len(base64.b64decode(self.web.images[(ident, "full")]["data"])), 800_004)


class Recorder:
    """A client that takes every image (``sent`` (id, v, expires_at)) and says the page has the ids of ``have``."""

    def __init__(self, have=()):
        self.sent, self.have = [], set(have)

    def request(self, method, path, body=None):
        if path == "/sync/images/have":
            return {"have": [each for each in body["ids"] if each in self.have]}
        self.sent.append((body["id"], body["v"], body["expires_at"]))
        return {"ok": True}


class ExpiryTest(ImagesCase):
    """The page keeps an image until KEEP_DAYS after the message it first came with: the same image in a later message goes up again
    with the later expiry (else the page drops it while that message is young and shows it as gone), and a ref to an image the page has
    already dropped waits for that upload instead of sending the page to a 404."""

    def ledger(self, path, until):
        images = web_images.WebImages(self.state)
        ident = images.known(path, stable=True)
        images.ids[ident] = [1200, 800, int(until)]
        return images, ident

    @needs_pillow
    def test_the_same_image_in_a_much_later_message_goes_up_again_with_the_later_expiry_and_its_ref_stays(self):
        path = png(self.media / "om_1-1-img.png")
        images, ident = self.ledger(path, T0 + 2 * 86400)  # The first message's: the page drops it in two days.
        refs = images.refs([(path, "")], "sent", TOPIC, T0, T0, stable=True)
        self.assertEqual([ref["id"] for ref in refs], [ident])  # Still on the page meanwhile.
        self.assertEqual(images.pending, {str(path): (TOPIC, T0 + web_images.KEEP_DAYS * 86400)})
        client = Recorder(have={ident})  # The page has it (until its old expiry): the have shortcut must not skip the upload.
        self.assertEqual(images.upload(client, T0), {TOPIC})
        later = int(T0 + web_images.KEEP_DAYS * 86400)
        self.assertEqual(sorted(client.sent), [(ident, "full", later), (ident, "thumb", later)])
        self.assertEqual(images.ids[ident][2], later)
        images.refs([(path, "")], "sent", TOPIC, T0, T0, stable=True)
        self.assertEqual(images.pending, {})  # Lasts now: not again.

    def test_an_image_of_two_messages_minutes_apart_goes_up_once(self):
        path = png(self.media / "om_1-1-img.png")
        images, ident = self.ledger(path, T0 + web_images.KEEP_DAYS * 86400)
        refs = images.refs([(path, "")], "sent", TOPIC, T0 + 600, T0 + 600, stable=True)
        self.assertEqual([ref["id"] for ref in refs], [ident])
        self.assertEqual(images.pending, {})

    @needs_pillow
    def test_an_image_the_page_has_dropped_waits_for_its_upload_instead_of_a_ref_the_page_cannot_answer(self):
        path = png(self.media / "om_1-1-img.png")
        images, ident = self.ledger(path, T0 - 3600)  # Dropped an hour ago with the first message; this one is young.
        self.assertEqual(images.refs([(path, "")], "sent", TOPIC, T0, T0, stable=True), [])
        client = Recorder()
        self.assertEqual(images.upload(client, T0), {TOPIC})
        self.assertEqual(len(client.sent), 2)
        self.assertEqual([ref["id"] for ref in images.refs([(path, "")], "sent", TOPIC, T0, T0, stable=True)], [ident])

    def test_a_refused_upload_of_a_later_expiry_keeps_the_ref_and_is_not_asked_again(self):
        path = png(self.media / "om_1-1-img.png")
        images, ident = self.ledger(path, T0 + 2 * 86400)
        images.refs([(path, "")], "sent", TOPIC, T0, T0, stable=True)
        with mock.patch.object(web_images.WebImages, "send", side_effect=web_images.BadImage("refused 413")):
            images.upload(Recorder(), T0)
        self.assertNotIn(ident, images.bad)
        self.assertEqual([ref["id"] for ref in images.refs([(path, "")], "sent", TOPIC, T0, T0, stable=True)], [ident])
        self.assertEqual(images.pending, {})


class ShownImageTest(ImagesCase):
    @needs_pillow
    def test_the_images_a_task_showed_go_under_its_answer_with_their_notes(self):
        shot = png(self.state / "runs-out" / "shot.png", size=(800, 1000))
        checkpoint = self.state / "checkpoints" / "answer-1.json"
        write_json(checkpoint, {"show_images": [{"path": str(shot), "note": "线上深色"}, {"path": "/no/such.png"}]})
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, origin={"title": "截图"},
                    workspace_name="ws1")
        write_job(self.state, "k-shown", topic_id=TOPIC, chat_id=CHAT, job_id=7, status="done", model="opus", message_id="om_1",
                  checkpoint_path=str(checkpoint))
        history = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(history, "user", "截个图", {"message_id": "om_1"})
        append_history(history, "assistant", "截好了", {"message_id": "om_a", "job_id": 7})
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        agent = [item for item in self.web.items("turn") if item["data"]["role"] == "agent"][-1]["data"]
        self.assertEqual(agent["images"], [{"id": web_images.file_id(shot), "kind": "shown", "note": "线上深色", "w": 800, "h": 1000}])
        self.assertNotIn(str(shot), self.pushed_text())

    def test_a_task_on_a_device_shows_none_on_the_page(self):
        shot = png(self.state / "runs-out" / "shot.png")
        checkpoint = self.state / "checkpoints" / "answer-2.json"
        write_json(checkpoint, {"show_images": [str(shot)]})
        images = web_images.WebImages(self.state)
        self.assertEqual(images.shown({"checkpoint_path": str(checkpoint), "device": "gpu1"}, TOPIC, T0, T0), [])
        self.assertEqual(images.shown({"checkpoint_path": str(checkpoint)}, TOPIC, T0, T0), [])  # Not on the page yet: pending.
        self.assertEqual(list(images.pending), [str(shot)])


class BackfillTest(ImagesCase):
    def test_the_first_pass_looks_at_every_topic_once_and_the_next_does_not_delete_the_old_ones(self):
        self.topic()  # Its task was written now: 40 days on it is not one a full look takes any more.
        later = T0 + 40 * 86400
        self.sync.push_once(later)
        self.assertIn(TOPIC, [item["key"] for item in self.web.items("topic")])
        self.assertTrue(self.sync.images.backfilled)
        self.sync.push_once(later + 61)  # The next full pass: recent topics only, and none deleted.
        self.assertEqual([batch["deleted"] for batch in self.web.upserts if batch["deleted"]], [])
        pushed = len(self.web.items("topic"))
        fresh = type(self.sync)(self.runtime, self.env)  # A restart: the ledger says it was done, so no pass over every topic again.
        fresh.client.opener = self.sync.client.opener
        fresh.push_once(later + 200)
        self.assertEqual(len(self.web.items("topic")), pushed)


class TouchImageTest(ImagesCase):
    """2026-11-28 T932: the owner opened a topic on the page with a screenshot; 20 s on, his line there still said 附件：图片 1 张 and
    showed none. Only the pass's thread sent images, a step of it after reading 25 topics on the network disk (images.json had it
    40 s after his words). The touch, which pushes what the page just acted on, sends that topic's images itself and pushes it again."""

    def touched(self, now):
        self.sync.load_sent()
        self.sync.touch_soon({TOPIC})
        return self.sync.touch_once(now)

    def test_an_image_sent_on_the_page_goes_up_with_the_touch_and_its_turn_is_pushed_again_with_it(self):
        path = png(self.media / "web-0123456789abcdef-shot.png")
        self.said_with(path)
        self.assertGreater(self.touched(T0), 0)
        self.assertEqual(self.owner_turn()["body"], "看这张图\n附件：图片 1 张")  # His words at once, before the image is up.
        ident = web_images.file_id(path)
        self.assertEqual(sorted(self.web.images), [(ident, "full"), (ident, "thumb")])  # No pass step ran.
        self.assertTrue(self.sync.touch_event.is_set())  # Built and pushed again by the next touch.
        self.assertGreater(self.sync.touch_once(T0 + 1), 0)
        self.assertEqual([image["id"] for image in self.owner_turn()["images"]], [ident])
        self.assertEqual(self.sync.images.pending, {})
        self.assertFalse(self.sync.touch_event.is_set())  # Nothing more to send: no touch after it.

    def test_an_image_said_on_the_page_goes_up_before_the_touch_builds_so_its_first_push_carries_it(self):
        """2026-11-28 T933 acceptance: the touch built the topic, pushed the words bare, sent the image, built it again: 14 s for one
        screenshot on a long topic. The say's images wait to go up as soon as it is done, and the touch sends them first."""
        self.topic()
        data = png(self.state / "src" / "shot.png").read_bytes()
        ident = "e" * 32
        self.web.uploads[ident] = ({"name": "shot.png", "mime": "image/png", "size": len(data), "done": True}, [data])
        self.web.op("say", 1, "op-img", TOPIC, text="看这张", files=[{"id": ident, "name": "shot.png", "mime": "image/png", "size": len(data)}])
        self.sync.load_sent()
        self.sync.inbox_once()
        self.assertEqual([(r["op_id"], r["state"]) for r in self.web.acks], [("op-img", "done")])
        [saved] = sorted(self.media.glob(f"web-{ident[:16]}-*"))
        self.assertIn(str(saved), self.sync.images.pending)  # Waiting before any build asked for it.
        [(_, message, content)] = self.app.queued
        append_history(self.state / "topics" / TOPIC / "history.jsonl", "user", content, {"message_id": message})  # As the app does.
        self.assertTrue(self.sync.touch_event.is_set())
        self.assertGreater(self.sync.touch_once(T0), 0)
        owner = [item["data"] for item in self.web.items("turn") if item["data"]["role"] == "owner" and "看这张" in item["data"]["body"]]
        self.assertEqual([image["id"] for image in owner[0]["images"]], [web_images.file_id(saved)])  # The first push has it.
        self.assertEqual(self.sync.images.pending, {})
        self.assertFalse(self.sync.touch_event.is_set())  # Not built a second time for it.

    def test_an_operation_without_image_files_waits_for_no_image(self):
        self.topic()
        self.sync.expect_images({"payload": {"files": [{"id": "f" * 32, "name": "a.md", "mime": "text/markdown"}]}}, [TOPIC])
        self.sync.expect_images({"payload": {"text": "只有字"}}, [TOPIC])
        self.sync.expect_images({"payload": {"files": "坏的"}}, [TOPIC])
        self.assertEqual(self.sync.images.pending, {})

    def test_the_touch_sends_only_the_images_of_the_topics_the_page_acted_on(self):
        other = png(self.state / "topics" / "other-topic" / "incoming_media" / "om_9-1-img.png", color=(200, 30, 30))
        self.sync.images.sent(f"`{other}`", "other-topic", T0, T0)
        path = png(self.media / "web-0123456789abcdef-shot.png")
        self.said_with(path)
        self.touched(T0)
        self.assertEqual({ident for ident, _ in self.web.images}, {web_images.file_id(path)})
        self.assertIn(str(other), self.sync.images.pending)  # Left to the pass's step.

    def test_while_the_pass_sends_images_the_touch_leaves_them_to_it(self):
        path = png(self.media / "web-0123456789abcdef-shot.png")
        self.said_with(path)
        held, done = threading.Event(), threading.Event()

        def pass_uploading():
            with self.sync.images.upload_lock:
                held.set()
                done.wait(5)
        thread = threading.Thread(target=pass_uploading, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(done.set)
        self.assertTrue(held.wait(5))
        self.assertGreater(self.touched(T0), 0)
        self.assertEqual(self.web.images, {})
        self.assertIn(str(path), self.sync.images.pending)  # The pass sends it, then the quick look builds the topic again.
        done.set()
        thread.join(5)
        self.sync.push_images(self.sync.passer, T0 + 1)
        self.assertEqual(len(self.web.images), 2)
        self.assertIn(TOPIC, self.sync.collector.dirty)


class LateStateTest(ImagesCase):
    def test_images_go_up_when_the_state_directory_is_known_only_after_the_sync_was_made(self):
        # The unified Bridge makes WebSync before build_context fills the butler env's state directory in.
        self.env.state_dir = None
        late = type(self.sync)(self.runtime, self.env)
        late.client.opener = self.sync.client.opener
        self.env.state_dir = self.state
        path = png(self.media / "om_1-1-img.png")
        self.said_with(path)
        late.push_once(T0)
        late.push_once(T0 + 1)
        self.assertEqual(len(self.web.images), 2)
        self.assertEqual(self.owner_turn()["images"][0]["id"], web_images.file_id(path))


class HandOnTest(ImagesCase):
    """T584, 2026-11-20: the line the butler hands on keeps the owner's words and their "附件：图片 1 张"; the images are in the
    prompt of the task it started, and the page showed none. An edit of the message carried in the same line showed both texts."""

    def handed(self, content, prompt):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, origin={"title": "截图"},
                    workspace_name="ws1")
        write_job(self.state, "k-hand", topic_id=TOPIC, chat_id=CHAT, job_id=7, status="done", model="opus", message_id="main-abc",
                  prompt_text=prompt, user_text=content)
        history = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(history, "user", content, {"message_id": "main-abc"})
        append_history(history, "assistant", "看到了", {"message_id": "om_a", "job_id": 7})

    def test_a_handed_on_line_shows_the_images_its_task_was_given(self):
        path = png(self.media / "om_1-1-img.png")
        prompt = "\n".join(["[Bridge 说明] 管家转来", "附件：图片 1 张（见下方“收到的附件”）", "", ATTACHMENTS_HEADER,
                            attachment_line("image", 1, path), ATTACHMENTS_HINT])
        self.handed("帮我看看这张图\n附件：图片 1 张", prompt)
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        turn = self.owner_turn()
        self.assertEqual([each["id"] for each in turn["images"]], [web_images.file_id(path)])
        self.assertEqual(turn["body"], "帮我看看这张图\n附件：图片 1 张")
        self.assertNotIn(str(self.state), self.pushed_text())

    def test_a_merged_forward_shows_its_image_and_not_the_topic_roots(self):
        # T1186 (2026-12-02, 信宇): "[合并转发 2 条，图片 1 张]" showed "[图片: （图片）]" and no picture.
        path = png(self.media / "om_fwd-1-img.png")
        root = png(self.media / "om_root-1-img.png")
        prompt = "\n".join(["合并转发消息，共 2 条记录。", "", "[1] 发送者：user (39a84383)", f"[图片: {path}]", "",
                            "话题起始消息（背景参考）：", f"[被回复图片: {root}]"])
        self.handed("[合并转发 2 条，图片 1 张]", prompt)
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        turn = self.owner_turn()
        self.assertEqual([each["id"] for each in turn["images"]], [web_images.file_id(path)])
        self.assertNotIn(str(self.state), self.pushed_text())

    def test_a_line_with_no_attachment_line_takes_no_image_from_its_prompt(self):
        path = png(self.media / "om_1-1-img.png")
        self.handed("没有图的话", "\n".join([ATTACHMENTS_HEADER, attachment_line("image", 1, path), ATTACHMENTS_HINT]))
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        self.assertNotIn("images", self.owner_turn())

    def test_a_line_that_carries_the_message_and_its_edit_shows_the_edited_text_alone(self):
        self.handed("原来的话\n" + EDIT_HEAD + "\n\n改过的话\n附件：图片 1 张", "")
        self.sync.push_once(T0)
        turn = self.owner_turn()
        self.assertEqual((turn["display"], turn["edited"]), ("改过的话\n附件：图片 1 张", True))
        self.assertTrue(turn["body"].startswith("原来的话"))  # What the task was sent stays as it was.

    def test_an_edit_sent_on_its_own_line_goes_onto_the_line_it_edits(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, origin={"title": "截图"},
                    workspace_name="ws1")
        write_job(self.state, "k-edit", topic_id=TOPIC, chat_id=CHAT, job_id=7, status="done", model="opus", message_id="om_x1")
        history = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(history, "user", "原来的话", {"message_id": "om_x1"})
        append_history(history, "user", EDIT_HEAD + "\n\n改过的话", {"message_id": "edit-om_x1-1795150000"})
        append_history(history, "assistant", "好", {"message_id": "om_a", "job_id": 7})
        self.sync.push_once(T0)
        first, edit = [item["data"] for item in self.web.items("turn") if item["data"]["role"] == "owner"]
        self.assertEqual((first["body"], first["display"], first["edited"]), ("原来的话", "改过的话", True))
        self.assertTrue(edit["merged"])

    def test_media_paths_skips_topic_root_and_handles_parenthesized_filenames(self):
        root_img = png(self.media / "om_root-1.png")
        paren_en = png(self.media / "web-0123456789abcdef-截图(1).png")
        paren_zh = png(self.media / "web-0123456789abcdef-图（2）.png")
        reply = "\n".join(("好的", "", "话题起始消息（背景参考）：", "- parent_id: `om_root`",
                           f"[被回复图片: {root_img}]"))
        self.assertEqual(web_images.media_paths(reply, self.state), [])
        text = "\n".join((f"看 `{paren_en}` 和 {paren_zh}", f"（见 {paren_en}）"))
        self.assertEqual(web_images.media_paths(text, self.state), [paren_en.resolve(), paren_zh.resolve()])
        scrubbed = web_images.scrub(text)
        self.assertNotIn("(1).png", scrubbed)
        self.assertNotIn("（2）.png", scrubbed)
        self.assertEqual(scrubbed, "看 （图片） 和 （图片）\n（见 （图片））")

    def test_owner_row_fallback_ignores_merged_supplements_topic_root_and_inline_media(self):
        from covey.app.butler.butler_handoff import MERGED
        from covey.app.web.web_collect import Collector

        sup_only = png(self.media / "sup-only.png")
        root_only = png(self.media / "root-only.png")
        inline_only = png(self.media / "inline-only.png")
        col = Collector.__new__(Collector)
        col.state = self.state
        col.now = T0 + 300
        seen_srcs = []

        class FakeImages:
            def sent_with_dropped(self, txt, *_args, **_kwargs):
                seen_srcs.append(txt)
                return [], 0

        col.images = FakeImages()
        col.owner_row(
            {"message_id": "om_wc", "content": "纯文字回复"},
            TOPIC, T0 + 299,
            job={"message_id": "om_wc",
                 "prompt_text": (f"纯文字回复\n\n话题起始消息（背景参考）：\n[被回复图片: {root_only}]"
                                 f"{MERGED}补充图\n\n{ATTACHMENTS_HEADER}\n{attachment_line('image', 1, sup_only)}")},
        )
        self.assertFalse(any(str(sup_only) in s or str(root_only) in s for s in seen_srcs), seen_srcs)

        # When content already carries inline /incoming_media/ paths (e.g. still pending upload),
        # owner_row must not fall back to re-scanning prompt_text.
        seen_srcs.clear()
        col.owner_row(
            {"message_id": "om_wc2", "content": f"看图\n附件：图片 1 张\n`{inline_only}`"},
            TOPIC, T0 + 299,
            job={"message_id": "om_wc2",
                 "prompt_text": f"看图\n\n{ATTACHMENTS_HEADER}\n{attachment_line('image', 1, inline_only)}"},
        )
        self.assertEqual(len(seen_srcs), 1, "inline media line must not trigger fallback scan of prompt_text")


class AnswerFilesShownTest(ImagesCase):
    """问题卡里带的图片和文件 after a reload (data contract v100): the answer's turn shows its images as a say's does and the line
    of its files apart from the answers (``attachments``), no local path; files that were the whole answer are its answer."""

    TOKEN = "tok-files-0001"
    QUESTION = "页面哪里不对？"

    def answered(self, given, *items, supplement=""):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, origin={"title": "排版"},
                    workspace_name="ws1")
        write_job(self.state, "k-ask", topic_id=TOPIC, chat_id=CHAT, job_id=7, status="done", model="opus", message_id="om_1")
        counts = {"image": 0, "file": 0}
        lines = [ATTACHMENTS_HEADER]
        for kind, path, name in items:
            counts[kind] += 1
            lines.append(attachment_line(kind, counts[kind], path, name))
        block = "\n".join([*lines, ATTACHMENTS_HINT])
        record = {"token": self.TOKEN, "chat_id": CHAT, "topic_id": TOPIC, "job_id": 7, "status": "answered",
                  "created_at": T0 - 60, "answered_at": T0 - 30, "answer_event": "web-op-1", "attachments": block,
                  "questions": [{"id": "q1", "header": "哪里不对", "question": self.QUESTION, "options": []}],
                  "answers": {"q1": {"answers": [given]}}, **({"supplement": supplement} if supplement else {})}
        write_json(self.state / "questions" / f"{self.TOKEN}.json", record)
        _, text, _ = answer_message(record, record["answers"], "", [])
        history = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(history, "user", "改一下排版", {"message_id": "om_1"})
        append_history(history, "assistant", "有个问题要你答", {"message_id": "om_a", "job_id": 7})
        append_history(history, "user", text, {"source_op": "op-1"})

    def answer_turn(self):
        return [item["data"] for item in self.web.items("turn") if item["data"].get("answers")][-1]

    def test_words_an_image_and_a_file_show_the_image_and_the_files_line_under_the_answer(self):
        path = png(self.media / "web-aaaaaaaaaaaaaaaa-shot.png")
        doc = self.media / "web-bbbbbbbbbbbbbbbb-steps.md"
        doc.write_text("1. 打开")
        self.answered("标题和按钮错位", ("image", path, ""), ("file", doc, "steps.md"))
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        turn = self.answer_turn()
        self.assertEqual(turn["answers"], [{"question": self.QUESTION, "choice": "标题和按钮错位"}])
        self.assertEqual(turn["attachments"], ["附件：图片 1 张、文件 1 个"])
        self.assertEqual([each["id"] for each in turn["images"]], [web_images.file_id(path)])
        self.assertEqual(turn["display"], "答了 1 题：标题和按钮错位\n附件：图片 1 张、文件 1 个")
        self.assertNotIn(str(self.state), self.pushed_text())
        self.assertNotIn("incoming_media", self.pushed_text())

    def test_files_that_were_the_whole_answer_are_its_answer_and_no_second_line(self):
        path = png(self.media / "web-cccccccccccccccc-shot.png")
        self.answered("附件：图片 1 张", ("image", path, ""))
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        turn = self.answer_turn()
        self.assertEqual(turn["answers"], [{"question": self.QUESTION, "choice": "附件：图片 1 张"}])
        self.assertNotIn("attachments", turn)
        self.assertEqual([each["id"] for each in turn["images"]], [web_images.file_id(path)])
        self.assertNotIn(str(self.state), self.pushed_text())

    def test_a_note_written_beside_the_files_stays_the_answers_note(self):
        path = png(self.media / "web-dddddddddddddddd-shot.png")
        self.answered("标题和按钮错位", ("image", path, ""), supplement="手机上也一样")
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        turn = self.answer_turn()
        self.assertEqual(turn["answers"], [{"question": self.QUESTION, "choice": "标题和按钮错位"}])
        self.assertEqual((turn.get("note"), turn.get("attachments")), ("手机上也一样", ["附件：图片 1 张"]))
        self.assertEqual(turn["display"], "答了 1 题：标题和按钮错位\n补充：手机上也一样\n附件：图片 1 张")

    def test_files_sent_to_leave_every_question_are_its_note_once(self):
        path = png(self.media / "web-eeeeeeeeeeeeeeee-shot.png")
        self.answered(SKIPPED, ("image", path, ""), supplement="附件：图片 1 张")
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        turn = [item["data"] for item in self.web.items("turn") if item["data"].get("note")][-1]
        self.assertEqual((turn["note"], turn["display"]), ("附件：图片 1 张", "没答，补充：附件：图片 1 张"))
        self.assertNotIn("attachments", turn)
        self.assertEqual([each["id"] for each in turn["images"]], [web_images.file_id(path)])

    def test_an_answer_written_in_feishu_with_its_line_keeps_it_and_gets_no_second_one(self):
        # A reply in the topic's thread answers with the message's display text, its "附件：…" line in it (app/clicks/interaction.py).
        path = png(self.media / "om_2-1-img.png")
        self.answered("看这个\n附件：图片 1 张", ("image", path, ""))
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        turn = self.answer_turn()
        self.assertEqual(turn["answers"], [{"question": self.QUESTION, "choice": "看这个 附件：图片 1 张"}])  # One line in the table.
        self.assertNotIn("attachments", turn)
        self.assertEqual([each["id"] for each in turn["images"]], [web_images.file_id(path)])

class CardFallbackDisplayTest(ImagesCase):
    """Web workbench display filters Feishu card downgrade copy and default rocket placeholder images
    while keeping genuine card images and user discussions intact."""

    def test_clean_card_fallback_strips_standalone_copy_and_adjusts_attachment_count(self):
        self.assertEqual(
            web_images.clean_card_fallback("请升级至最新版本客户端，以查看内容\n看看这个问题\n附件：图片 1 张", dropped_images=1),
            "看看这个问题",
        )
        self.assertEqual(
            web_images.clean_card_fallback("请升级至最新版本客户端，以查看内容\n附件：图片 1 张", dropped_images=1),
            web_images.CARD_PLACEHOLDER_WORD,
        )
        self.assertEqual(
            web_images.clean_card_fallback("请升级至最新版本客户端，以查看内容\n看看截图\n附件：图片 2 张", dropped_images=1),
            "看看截图\n附件：图片 1 张",
        )
        self.assertEqual(
            web_images.clean_card_fallback("附件：图片 1 张、文件 1 个（a.pdf）", dropped_images=1),
            "附件：文件 1 个（a.pdf）",
        )
        # Ordinary sentences mentioning the fallback wording stay untouched.
        sentence = "排查转发卡片时为什么会出现“请升级至最新版本客户端，以查看内容”"
        self.assertEqual(web_images.clean_card_fallback(sentence), sentence)

    def test_handed_downgraded_card_hides_rocket_image_and_keeps_genuine_chart(self):
        import hashlib
        from covey.feishu import message_parts

        rocket = png(self.media / "om_card-1-img_v3_rocket.png", size=(64, 32), color=(180, 180, 180))
        chart = png(self.media / "om_card-2-img_v3_chart.png", size=(320, 80), color=(20, 120, 220))
        rocket_bytes = rocket.read_bytes()
        rocket_sha = hashlib.sha256(rocket_bytes).hexdigest()
        rocket_id = rocket_sha[:32]

        with (mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_SIZES", frozenset({len(rocket_bytes)})),
              mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_SHA256S", frozenset({rocket_sha})),
              mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_IDS", frozenset({rocket_id}))):
            write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, origin={"title": "排查"},
                        workspace_name="ws1")
            prompt_rocket_only = "\n".join([
                "[Bridge 说明] 管家转来", "附件：图片 1 张（见下方“收到的附件”）", "", ATTACHMENTS_HEADER,
                attachment_line("image", 1, rocket), ATTACHMENTS_HINT,
            ])
            write_job(self.state, "k-rocket", topic_id=TOPIC, chat_id=CHAT, job_id=7, status="done", model="opus",
                      message_id="main-rocket", prompt_text=prompt_rocket_only,
                      user_text="请升级至最新版本客户端，以查看内容\n帮我看看这个问题\n附件：图片 1 张")
            prompt_mixed = "\n".join([
                "[Bridge 说明] 管家转来", "附件：图片 2 张（见下方“收到的附件”）", "", ATTACHMENTS_HEADER,
                attachment_line("image", 1, rocket), attachment_line("image", 2, chart), ATTACHMENTS_HINT,
            ])
            write_job(self.state, "k-mixed", topic_id=TOPIC, chat_id=CHAT, job_id=8, status="done", model="opus",
                      message_id="main-mixed", prompt_text=prompt_mixed,
                      user_text="报警详情\n请升级至最新版本客户端，以查看内容\n附件：图片 2 张")
            history = self.state / "topics" / TOPIC / "history.jsonl"
            append_history(history, "user", "请升级至最新版本客户端，以查看内容\n帮我看看这个问题\n附件：图片 1 张",
                           {"message_id": "main-rocket"})
            append_history(history, "assistant", "好的", {"message_id": "om_a1", "job_id": 7})
            append_history(history, "user", "报警详情\n请升级至最新版本客户端，以查看内容\n附件：图片 2 张",
                           {"message_id": "main-mixed"})
            append_history(history, "assistant", "已看图表", {"message_id": "om_a2", "job_id": 8})

            self.sync.push_once(T0)
            self.sync.push_once(T0 + 1)
            owners = [item["data"] for item in self.web.items("turn") if item["data"]["role"] == "owner"]
            first, second = owners[-2], owners[-1]
            self.assertEqual(first["body"], "帮我看看这个问题")
            self.assertNotIn("images", first)
            self.assertEqual(second["body"], "报警详情\n附件：图片 1 张")
            self.assertEqual([each["id"] for each in second["images"]], [web_images.file_id(chart)])
            self.assertNotIn((rocket_id, "thumb"), self.web.images)
            self.assertNotIn((rocket_id, "full"), self.web.images)

    def test_cached_image_id_skips_disk_fallback_check(self):
        import hashlib
        from covey.feishu import message_parts

        chart = png(self.media / "om_cached-1-chart.png", size=(64, 32), color=(20, 120, 220))
        rocket = png(self.media / "om_cached-2-rocket.png", size=(64, 32), color=(180, 180, 180))
        chart_id = web_images.file_id(chart)
        rocket_bytes = rocket.read_bytes()
        rocket_sha = hashlib.sha256(rocket_bytes).hexdigest()
        rocket_id = rocket_sha[:web_images.ID_CHARS]

        images = web_images.WebImages(self.state)
        images.files[str(chart.resolve())] = [chart.stat().st_size, chart.stat().st_mtime_ns, chart_id]
        images.files[str(rocket.resolve())] = [rocket.stat().st_size, rocket.stat().st_mtime_ns, rocket_id]
        images.ids[chart_id] = [64, 32, int(T0 + 86400)]

        with (mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_IDS", frozenset({rocket_id})),
              mock.patch.object(web_images, "is_card_fallback_image_file",
                                side_effect=AssertionError("cached ident must not re-stat disk"))):
            refs, dropped = images.sent_with_dropped(f"`{chart}` `{rocket}`", TOPIC, T0, T0)
        self.assertEqual([ref["id"] for ref in refs], [chart_id])
        self.assertEqual(dropped, 1)

    def test_batch_upload_404_fallback_path_cache_async_full_and_off_lock(self):
        self.sync.images_ready()
        images = self.sync.images
        assert images is not None
        self.addCleanup(images.wait_background, 5.0)

        # 1) Background topic upload holding upload_lock must NOT block interactive put_bytes / put_batch.
        av1 = png(self.media / "av_1.png", size=(64, 64), color=(10, 40, 200))
        av2 = png(self.media / "av_2.png", size=(64, 64), color=(200, 40, 10))
        with images.upload_lock:
            got = images.put_batch(
                self.sync.client,
                [(av1.read_bytes(), "image/png"), (av2.read_bytes(), "image/png")],
                thumb_only=True,
                now=T0,
            )
        self.assertEqual(len(got), 2)
        self.assertTrue(all(row and row["id"] for row in got))
        batch_posts = [p for _, p, kind in self.web.seen if p == "/sync/image" and kind == "batch"]
        single_posts = [p for _, p, kind in self.web.seen if p == "/sync/image" and kind != "batch"]
        self.assertEqual(len(batch_posts), 1, "thumbnails should pack into one batch POST /sync/image")
        self.assertEqual(len(single_posts), 0)
        images.wait_background(5.0)

        # 2) Older server or restricted gateway returning 400/403/404 on batch POST /sync/image cools down 600s and falls back to single uploads.
        for idx, refuse_code in enumerate((400, 403, 404)):
            self.web.seen.clear()
            self.web.refuse_batch = refuse_code
            images._batch_unsupported_until = 0.0
            av_a = png(self.media / f"av_fb_{refuse_code}_a.png", size=(64, 64), color=(20 + idx * 15, 180, 60))
            av_b = png(self.media / f"av_fb_{refuse_code}_b.png", size=(64, 64), color=(180, 180 - idx * 15, 20))
            got_fb = images.put_batch(
                self.sync.client,
                [(av_a.read_bytes(), "image/png"), (av_b.read_bytes(), "image/png")],
                thumb_only=True,
                now=T0,
            )
            self.assertEqual(len(got_fb), 2)
            self.assertTrue(all(row and row["id"] for row in got_fb))
            self.assertEqual(len([p for _, p, k in self.web.seen if p == "/sync/image" and k == "batch"]), 1)
            self.assertEqual(len([p for _, p, k in self.web.seen if p == "/sync/image" and k != "batch"]), 2)
            self.assertGreater(images._batch_unsupported_until, 0.0, f"HTTP {refuse_code} must trigger 600s batch cooldown")
            # During cooldown, subsequent batches skip probing batch body altogether.
            self.web.seen.clear()
            av_c = png(self.media / f"av_fb_{refuse_code}_c.png", size=(64, 64), color=(90 + idx * 20, 40, 140))
            got_cool = images.put_batch(self.sync.client, [(av_c.read_bytes(), "image/png")], thumb_only=True, now=T0)
            self.assertEqual(len(got_cool), 1)
            self.assertEqual(len([p for _, p, k in self.web.seen if p == "/sync/image" and k == "batch"]), 0)
            self.assertEqual(len([p for _, p, k in self.web.seen if p == "/sync/image" and k != "batch"]), 1)
        av3 = self.media / "av_fb_404_a.png"
        self.web.refuse_batch = 0
        images._batch_unsupported_until = 0.0

        # 3) put_batch_files reuses images.json files cache to skip disk read & hashing on hot avatars.
        reads = []
        st3 = av3.stat()
        av5 = png(self.media / "av_5.png", size=(64, 64), color=(90, 90, 220))
        st5 = av5.stat()

        def load_file(p):
            reads.append(p.name)
            return p.read_bytes(), "image/png"

        first_files = images.put_batch_files(
            self.sync.client,
            [
                (str(av5), st5.st_size, st5.st_mtime_ns, lambda: load_file(av5)),
                (str(av3), st3.st_size, st3.st_mtime_ns, lambda: load_file(av3)),
            ],
            thumb_only=True,
            now=T0,
        )
        self.assertEqual(len(first_files), 2)
        self.assertEqual(set(reads), {"av_5.png", av3.name})
        images.wait_background(5.0)
        reads.clear()
        self.web.seen.clear()
        second_files = images.put_batch_files(
            self.sync.client,
            [
                (str(av5), st5.st_size, st5.st_mtime_ns, lambda: load_file(av5)),
                (str(av3), st3.st_size, st3.st_mtime_ns, lambda: load_file(av3)),
            ],
            thumb_only=True,
            now=T0 + 1,
        )
        self.assertEqual([r["id"] for r in second_files], [r["id"] for r in first_files])
        self.assertEqual(reads, [], "hot avatars cached by (path, size, mtime_ns) must skip disk read & hash")
        self.assertEqual(self.web.seen, [], "hot avatars must not hit network again")

        # 4) put_bytes sends the thumbnail alone (no have first, no full size behind it); the full size goes up only when asked,
        #    without the thumbnail again; thumb_only state persists across images.json reload.
        big = png(self.media / "chat_big.png", size=(800, 600), color=(40, 140, 180))
        raw_big = big.read_bytes()
        sent = []
        orig_req = self.sync.client.request

        def traced(method, path, body=None):
            sent.append((path, body.get("v") if isinstance(body, dict) else None))
            return orig_req(method, path, body)

        with mock.patch.object(self.sync.client, "request", side_effect=traced):
            shown = images.put_bytes(self.sync.client, raw_big, "image/png", now=T0)
            ident = shown["id"]
            self.assertEqual(sent, [("/sync/image", "thumb")])
            self.assertIn((ident, "thumb"), self.web.images)
            self.assertNotIn((ident, "full"), self.web.images)
            self.assertIn(ident, images.thumb_only_ids)
            images.save(T0)
            reloaded = web_images.WebImages(self.state)
            self.assertIn(ident, reloaded.thumb_only_ids)
            self.assertEqual(images.put_bytes(self.sync.client, raw_big, "image/png", now=T0 + 60)["id"], ident)
            self.assertEqual(len(sent), 1, "a thumbnail the page has is not sent again")
            full = images.put_bytes(self.sync.client, raw_big, "image/png", now=T0 + 60, full=True)
        self.assertEqual(full["id"], ident)
        self.assertEqual(sent[1:], [("/sync/image", "full")])
        self.assertIn((ident, "full"), self.web.images)
        self.assertNotIn(ident, images.thumb_only_ids)

    def test_remote_fallback_is_paced_and_429_retries_batch_without_fanout(self):
        from covey.app.web.web_push_client import WebError

        self.sync.images_ready()
        images = self.sync.images
        assert images is not None
        self.addCleanup(images.wait_background, 5.0)

        # 1) HTTP 429 on batch upload retries the single batch request once rather than fanning out into N single requests.
        imgs = [png(self.media / f"rl_{i}.png", size=(48, 48), color=(30 * i, 100, 200)) for i in range(4)]
        calls = []
        orig_req = self.sync.client.request
        first_batch_429 = {"hit": False}

        def flaky_429(method, path, body=None):
            calls.append((path, isinstance(body, dict) and isinstance(body.get("items"), list)))
            if path == "/sync/image" and isinstance(body, dict) and isinstance(body.get("items"), list) and not first_batch_429["hit"]:
                first_batch_429["hit"] = True
                raise WebError("http 429", 429)
            return orig_req(method, path, body)

        with (mock.patch.object(self.sync.client, "request", side_effect=flaky_429),
              mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as slept):
            res = images.put_batch(self.sync.client, [(p.read_bytes(), "image/png") for p in imgs], thumb_only=True, now=T0)
        self.assertEqual(len(res), 4)
        self.assertTrue(all(r and r["id"] for r in res))
        self.assertEqual(calls, [("/sync/images/have", False), ("/sync/image", True), ("/sync/image", True)])
        self.assertEqual(images._batch_unsupported_until, 0.0, "429 must not mark batch as unsupported")
        slept.assert_any_call(web_images.BATCH_429_RETRY_WAIT)  # No Retry-After given: the default, cut short by shutdown.

        # 2) On remote HTTPS pages, single-image fallback spaces requests via SmoothPacer and caps concurrency at FALLBACK_SINGLE_WORKERS.
        imgs2 = [png(self.media / f"rl_fb_{i}.png", size=(48, 48), color=(200, 30 * i, 60)) for i in range(3)]
        images._batch_unsupported_until = web_images.time.monotonic() + 300.0
        paced = []

        def fake_wait(stop_event=None):
            paced.append(stop_event)
            return 0.0

        with (mock.patch.object(self.sync.client, "is_remote", return_value=True),
              mock.patch.object(images._fallback_pacer, "wait", side_effect=fake_wait)):
            res2 = images.put_batch(self.sync.client, [(p.read_bytes(), "image/png") for p in imgs2], thumb_only=True, now=T0)
        self.assertEqual(len(res2), 3)
        self.assertTrue(all(r and r["id"] for r in res2))
        self.assertEqual(len(paced), 3, "every remote single-image fallback must go through SmoothPacer")


class ImageChannelRetryTest(WebCase):
    """The image channel of a plugin's chat pictures: the full size sent after the thumbnail keeps the owner's urgency, and a
    request the gateway refused with 429 goes once more after its Retry-After (2026-12-11: the page gave up waiting for the full
    size of a picture the owner opened and showed the thumbnail)."""

    class Client:
        def __init__(self, refuse):
            import contextlib

            self.local = threading.local()
            self.calls = []
            self.refuse = set(refuse)  # Paths refused once with 429.
            self.contextlib = contextlib

        def urgent(self):
            @self.contextlib.contextmanager
            def block():
                before = getattr(self.local, "urgent", False)
                self.local.urgent = True
                try:
                    yield
                finally:
                    self.local.urgent = before
            return block()

        def request(self, method, path, body=None):
            from covey.app.web.web_push_client import WebError

            self.calls.append((path, bool(getattr(self.local, "urgent", False))))
            if path in self.refuse:
                self.refuse.discard(path)
                raise WebError("http 429", 429, retry_after=0.25)
            return {"have": []} if path == "/sync/images/have" else {"ok": True}

    def test_a_chat_picture_goes_up_once_and_a_429_is_retried_after_its_retry_after(self):
        stop = threading.Event()
        images = web_images.WebImages(self.state, stop=stop)
        client = self.Client(refuse=("/sync/image",))
        waited = []
        real_wait = stop.wait
        with mock.patch.object(web_images, "encode_bytes", return_value=(8, 8, b"t", b"f", "image/png")), \
                mock.patch.object(stop, "wait", side_effect=lambda s: waited.append(s) or real_wait(0)):
            shown = images.put_bytes(client, b"png", "image/png", now=T0)
        self.assertEqual([path for path, _ in client.calls], ["/sync/image", "/sync/image"])
        self.assertEqual(waited, [0.25], "the 429 waited the page's Retry-After once")
        self.assertEqual(images.ids[shown["id"]][:2], [8, 8])

    def test_plugin_pictures_are_remembered_by_what_they_are_until_the_page_drops_them(self):
        images = web_images.WebImages(self.state)
        client = self.Client(refuse=())
        with mock.patch.object(web_images, "encode_bytes", return_value=(8, 6, b"t", b"f", "image/png")):
            shown = images.put_bytes(client, b"picture", "image/png", now=T0)
        ident = shown["id"]
        images.remember("demo-im", "thumb", {"img_key": shown})
        images.remember("demo-im", "avatar", {"av_key": {"id": ident}})
        images.remember("demo-im", "bogus", {"x": {"id": ident}})  # Not a kind: nothing kept.
        self.assertEqual(images.recall("demo-im", "thumb", ["img_key", "other"], now=T0), {"img_key": {"id": ident, "w": 8, "h": 6}})
        self.assertEqual(images.recall("demo-im", "full", ["img_key"], now=T0), {}, "a thumbnail is not the full size")
        self.assertEqual(images.recall("other-im", "thumb", ["img_key"], now=T0), {}, "another plugin's key is another picture")
        self.assertEqual(images.recall("demo-im", "avatar", ["av_key"], now=T0)["av_key"]["id"], ident)
        # Kept across a restart; not handed out once less than a day of it is left on the page.
        images.save(T0)
        reloaded = web_images.WebImages(self.state)
        self.assertEqual(reloaded.recall("demo-im", "thumb", ["img_key"], now=T0)["img_key"]["id"], ident)
        late = T0 + web_images.PLUGIN_KEEP_DAYS * 86400 - 3600
        self.assertEqual(reloaded.recall("demo-im", "thumb", ["img_key"], now=late), {})
        # The page said it no longer has it (410/404): forgotten, the next put sends it again, and the resources go with the id.
        self.assertTrue(reloaded.forget(ident))
        self.assertFalse(reloaded.forget(ident))
        self.assertEqual(reloaded.recall("demo-im", "thumb", ["img_key"], now=T0), {})
        reloaded.save(T0)
        self.assertEqual(web_images.WebImages(self.state).resources, {})

    def test_a_429_is_not_retried_once_the_bridge_is_stopping(self):
        stop = threading.Event()
        stop.set()
        client = self.Client(refuse=("/sync/images/have",))
        with self.assertRaises(Exception) as caught:
            web_images._request_429(client, "POST", "/sync/images/have", {"ids": []}, stop)
        self.assertEqual(getattr(caught.exception, "status", 0), 429)
        self.assertEqual(len(client.calls), 1)
