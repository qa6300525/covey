"""W50 UI Wave 1 · UI-B1 Python tests: zero-SQL question answer attachments, pure-attachment submission,
idempotent retry without duplicate incoming_media writes, and history attachment rendering."""
from __future__ import annotations

import base64
import unittest
from pathlib import Path

from covey.app import answers as app_answers
from covey.app import web_images, web_said
from covey.app.web_ops import Ops
from covey.core.state import write_json
from test_web_sync import CHAT, T0, TOKEN, TOPIC, WebCase


PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2m0AAAAASUVORK5CYII="
)
PDF_SAMPLE = b"%PDF-1.4\n% UI-B1 sample attachment\n%%EOF\n"


class _UploadServer:
    """Fake /sync/upload endpoints counting every download call to assert zero duplicate fetches."""

    def __init__(self, files: dict[str, tuple[str, str, bytes]]) -> None:
        self.files = files
        self.calls: list[tuple[str, str]] = []

    def request(self, method: str, path: str, body=None):
        self.calls.append((method, path))
        if path.startswith("/sync/upload?id="):
            uid = path.split("id=", 1)[1]
            name, mime, data = self.files[uid]
            return {"id": uid, "name": name, "mime": mime, "size": len(data), "parts": 1, "done": True}
        if path.startswith("/sync/upload/part?id="):
            uid = path.split("id=", 1)[1].split("&", 1)[0]
            _, _, data = self.files[uid]
            return {"n": 0, "data": base64.b64encode(data).decode("ascii")}
        raise AssertionError(f"unexpected request: {method} {path}")


class UiB1QuestionAttachmentTest(WebCase):
    def setUp(self):
        super().setUp()
        self.img_id = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
        self.pdf_id = "09f8e7d6c5b4a39281706f5e4d3c2b1a"
        self.uploads = _UploadServer({
            self.img_id: ("bug-shot.png", "image/png", PNG_1X1),
            self.pdf_id: ("spec.pdf", "application/pdf", PDF_SAMPLE),
        })
        self.sync.ops.fetch = self.uploads.request

    def _media_files(self) -> list[Path]:
        media = self.state / "topics" / TOPIC / "incoming_media"
        return sorted(p for p in media.iterdir() if p.is_file()) if media.is_dir() else []

    def test_single_question_pure_attachment_submission_lands_in_incoming_media_and_scrubs_cleanly(self):
        self.topic()
        self.question()
        file_meta = {"id": self.img_id, "name": "bug-shot.png", "mime": "image/png", "size": len(PNG_1X1)}
        self.web.op("answer", 1, "op-b1-img-1", TOPIC, token=TOKEN, answers={}, note="", files=[file_meta])
        self.sync.inbox_once()

        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(self.web.acks[0]["message"], "答案已交给任务")
        files_on_disk = self._media_files()
        self.assertEqual(len(files_on_disk), 1)
        self.assertEqual(files_on_disk[0].read_bytes(), PNG_1X1)
        self.assertIn(self.img_id[:16], files_on_disk[0].name)

        fields = self.app.answers[0][2]
        self.assertEqual(fields["answer_0"], "附件：图片 1 张")
        self.assertEqual(fields["supplement"], "")
        self.assertIn(str(files_on_disk[0]), fields[app_answers.ATTACHMENTS])

        # Full roundtrip through submitted_answer -> answer_message -> web_images.scrub -> web_said
        record = {
            "token": TOKEN,
            "questions": [{"id": "q1", "header": "选哪个", "question": "用哪个库？", "options": [{"label": "A"}]}],
        }
        ans, resp = app_answers.submitted_answer(record, fields)
        saved_record = {**record, "answers": ans, **resp}
        shown, text, delivered = app_answers.answer_message(saved_record, ans, "", [])
        self.assertNotIn(str(files_on_disk[0]), shown)
        self.assertIn(str(files_on_disk[0]), text)
        self.assertTrue(any(str(files_on_disk[0]) in item for item in delivered["q1"]["answers"]))

        scrubbed = web_images.scrub(text)
        # web_images.scrub must NOT duplicate "附件：图片 1 张" when the answer already starts with 附件：
        self.assertEqual(scrubbed.count("附件：图片 1 张"), 1)
        view = web_said.answer_view(scrubbed, saved_record)
        self.assertEqual(view["answers"], [{"question": "用哪个库？", "choice": "附件：图片 1 张"}])

    def test_option_answer_with_non_image_file_splits_attachment_into_note_without_polluting_choice(self):
        self.topic()
        self.question()
        file_meta = {"id": self.pdf_id, "name": "spec.pdf", "mime": "application/pdf", "size": len(PDF_SAMPLE)}
        self.web.op("answer", 1, "op-b1-pdf-1", TOPIC, token=TOKEN, answers={"q1": "A"}, note="", files=[file_meta])
        self.sync.inbox_once()

        self.assertEqual(self.web.acks[0]["state"], "done")
        fields = self.app.answers[0][2]
        self.assertEqual(fields["option_0"], "0")
        self.assertIn("spec.pdf", fields[app_answers.ATTACHMENTS])

        record = {
            "token": TOKEN,
            "questions": [{"id": "q1", "header": "选哪个", "question": "用哪个库？", "options": [{"label": "A"}, {"label": "B"}]}],
        }
        ans, resp = app_answers.submitted_answer(record, fields)
        saved_record = {**record, "answers": ans, **resp}
        _, text, _ = app_answers.answer_message(saved_record, ans, "", [])
        scrubbed = web_images.scrub(text)
        view = web_said.answer_view(scrubbed, saved_record)
        self.assertEqual(view["answers"], [{"question": "用哪个库？", "choice": "A"}])
        self.assertEqual(view.get("note"), "附件：文件 1 个")

    def test_skip_all_with_pure_attachment_and_empty_note_succeeds(self):
        self.topic()
        self.question(questions=[
            {"id": "q1", "question": "第一题？", "options": [{"label": "A"}]},
            {"id": "q2", "question": "第二题？", "options": [{"label": "B"}]},
        ])
        file_meta = {"id": self.pdf_id, "name": "spec.pdf", "mime": "application/pdf", "size": len(PDF_SAMPLE)}
        self.web.op("answer", 1, "op-b1-skip-1", TOPIC, token=TOKEN, skip=True, note="", files=[file_meta])
        self.sync.inbox_once()

        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(self.web.acks[0]["message"], "补充说明已交给任务（题目算没答）")
        fields = self.app.answers[0][2]
        self.assertTrue(fields["skip_0"])
        self.assertTrue(fields["skip_1"])
        self.assertEqual(fields["supplement"], "")
        self.assertIn("spec.pdf", fields[app_answers.ATTACHMENTS])

        # Verify answer_title for attachment-only skipped answer is non-empty
        title = app_answers.answer_title(
            {"questions": [{"id": "q1", "question": "第一题？"}, {"id": "q2", "question": "第二题？"}],
             "attachments": fields[app_answers.ATTACHMENTS]},
            {"q1": {"answers": [app_answers.SKIPPED]}, "q2": {"answers": [app_answers.SKIPPED]}},
        )
        self.assertEqual(title, "回答：见附件")

    def test_idempotent_retry_with_same_op_id_never_downloads_or_lands_duplicate_attachments(self):
        self.topic()
        self.question()
        file_meta = {"id": self.img_id, "name": "bug-shot.png", "mime": "image/png", "size": len(PNG_1X1)}
        row = {
            "op_id": "op-b1-idem-1",
            "kind": "answer",
            "topic_key": TOPIC,
            "payload": {"token": TOKEN, "answers": {}, "note": "", "files": [file_meta]},
        }

        # Case 1: first call fails inside submit_answer after landing file -> retry with same op_id (same Ops AND fresh Ops)
        orig_submit = self.app.questions.submit_answer
        attempts = {"n": 0}

        def flaky_submit(*args, **kwargs):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise ValueError("瞬时故障，请重试")
            return orig_submit(*args, **kwargs)

        self.app.questions.submit_answer = flaky_submit
        state1, msg1 = self.sync.ops.run(row)
        self.assertEqual(state1, "failed")
        self.assertIn("瞬时故障", msg1)
        self.assertEqual(len(self._media_files()), 1)
        first_fetch_count = len(self.uploads.calls)
        self.assertGreater(first_fetch_count, 0)

        # Retry with same op_id on a brand-new Ops instance (simulating restart) must reuse landed file with ZERO extra downloads
        fresh_ops = Ops(self.env, fetch=self.uploads.request)
        state2, msg2 = fresh_ops.run(row)
        self.assertEqual(state2, "done")
        self.assertEqual(msg2, "答案已交给任务")
        self.assertEqual(len(self.uploads.calls), first_fetch_count)
        self.assertEqual(len(self._media_files()), 1)

        # Case 2: once question record is answered with answer_event == web-<op_id>, retrying again returns idempotent done with ZERO downloads
        write_json(self.state / "questions" / f"{TOKEN}.json", {
            "token": TOKEN,
            "chat_id": CHAT,
            "topic_id": TOPIC,
            "status": "answered",
            "answer_event": "web-op-b1-idem-1",
            "created_at": T0,
            "question_message_id": "om_q",
            "answers": {"q1": {"answers": ["附件：图片 1 张"]}},
            "questions": [{"id": "q1", "header": "选哪个", "question": "用哪个库？", "options": [{"label": "A"}]}],
        })
        state3, msg3 = fresh_ops.run(row)
        self.assertEqual(state3, "done")
        self.assertIn("没有重复发送", msg3)
        self.assertEqual(len(self.uploads.calls), first_fetch_count)
        self.assertEqual(len(self._media_files()), 1)

    def test_invalid_answer_with_files_fails_before_downloading_anything_then_valid_retry_succeeds(self):
        self.topic()
        self.question()
        file_meta = {"id": self.img_id, "name": "bug-shot.png", "mime": "image/png", "size": len(PNG_1X1)}
        bad_row = {
            "op_id": "op-b1-bad-1",
            "kind": "answer",
            "topic_key": TOPIC,
            "payload": {"token": TOKEN, "answers": {"unknown_q": "A"}, "note": "", "files": [file_meta]},
        }
        state, msg = self.sync.ops.run(bad_row)
        self.assertEqual(state, "failed")
        self.assertIn("没有题目", msg)
        self.assertEqual(self.uploads.calls, [])
        self.assertEqual(self._media_files(), [])

        # Fixing the answer with the same attachment then downloads once and succeeds (proves attachments are active)
        ok_row = {
            "op_id": "op-b1-bad-fixed-2",
            "kind": "answer",
            "topic_key": TOPIC,
            "payload": {"token": TOKEN, "answers": {"q1": "A"}, "note": "", "files": [file_meta]},
        }
        state2, _ = self.sync.ops.run(ok_row)
        self.assertEqual(state2, "done")
        self.assertGreater(len(self.uploads.calls), 0)
        self.assertEqual(len(self._media_files()), 1)


if __name__ == "__main__":
    unittest.main()
