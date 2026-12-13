"""Regression tests for T287 Feishu card Covey links (80e2152e & 25592b2c):
unified ``web_sync.page_link`` (trailing slash on home URL for installed PWA ./ scope),
``ui.OPEN_COVEY`` / ``ui.covey_home_button`` across board/digest/overview/project/streaming cards,
and trailing-slash normalization on question cards' WEB_URL."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.questions import question_display
from covey.cards import board, digest, overview, project_card, streaming, ui
from covey.cards.question_cards import WEB_URL
from covey.core import web_sync


class CoveyPageLinkTests(unittest.TestCase):
    def test_page_link_appends_trailing_slash_for_home_and_keeps_explicit_query_or_hash(self):
        self.assertEqual(web_sync.page_link("https://example.invalid/app/demo"),
                         "https://example.invalid/app/demo/")
        self.assertEqual(web_sync.page_link("https://example.invalid/app/demo/"),
                         "https://example.invalid/app/demo/")
        self.assertEqual(web_sync.page_link("https://example.invalid/app/demo", "projects/p1"),
                         "https://example.invalid/app/demo/projects/p1")
        self.assertEqual(web_sync.page_link("https://example.invalid/app/demo?view=1"),
                         "https://example.invalid/app/demo?view=1")
        self.assertEqual(web_sync.page_link("https://example.invalid/app/demo#top"),
                         "https://example.invalid/app/demo#top")

    def test_project_and_topic_urls_route_through_page_link_and_skip_query_or_fragment(self):
        with mock.patch("covey.core.web_sync.page_url", return_value="https://example.invalid/app/demo"):
            self.assertEqual(web_sync.project_url("pj/1"),
                             "https://example.invalid/app/demo/projects/pj%2F1")
            self.assertEqual(web_sync.topic_url("t/1"),
                             "https://example.invalid/app/demo/topics/t%2F1")
            self.assertEqual(web_sync.topic_url("t/1", project_id="pj/1"),
                             "https://example.invalid/app/demo/projects/pj%2F1/graph?sel=t%2F1")
        with mock.patch("covey.core.web_sync.page_url", return_value="https://example.invalid/app/demo?x=1"):
            self.assertEqual(web_sync.project_url("pj1"), "")
            self.assertEqual(web_sync.topic_url("t1"), "")


class CoveyCardButtonTests(unittest.TestCase):
    def test_covey_home_button_uses_open_covey_label_and_trailing_slash(self):
        button = ui.covey_home_button("https://example.invalid/app/demo")
        self.assertEqual(button["text"]["content"], ui.OPEN_COVEY)
        self.assertEqual(button["text"]["content"], "打开 Covey")
        self.assertEqual(button["behaviors"], [{"type": "open_url", "default_url": "https://example.invalid/app/demo/"}])

    def test_board_digest_overview_cards_render_open_covey_with_trailing_slash(self):
        base_url = "https://example.invalid/app/demo"
        board_view = {"waiting": [], "running": [], "done": [], "stamp": "12:00", "web": base_url}
        board_json = json.dumps(board.board_card(board_view, now=1793790000.0), ensure_ascii=False)
        self.assertIn('"content": "打开 Covey"', board_json)
        self.assertIn('"default_url": "https://example.invalid/app/demo/"', board_json)

        digest_view = {"slot": 1793790000.0, "since": 1793700000.0, "waiting": [], "running": [], "done": [],
                       "web": base_url}
        digest_json = json.dumps(digest.digest_card(digest_view), ensure_ascii=False)
        self.assertIn('"content": "打开 Covey"', digest_json)
        self.assertIn('"default_url": "https://example.invalid/app/demo/"', digest_json)

        overview_view = {"waiting": [], "stopped": [], "stuck": [], "running": [], "ended": [], "web": base_url}
        overview_json = json.dumps(overview.overview_card(overview_view, 1793790000.0, "12:00"), ensure_ascii=False)
        self.assertIn('"content": "打开 Covey"', overview_json)
        self.assertIn('"default_url": "https://example.invalid/app/demo/"', overview_json)

    def test_project_card_separates_open_covey_row_above_dismiss_row(self):
        project = mock.Mock(project_id="pj_alpha", lead_topic="t" * 32, status="running", lead_running=False)
        folder = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or None)
        self.addCleanup(folder.cleanup)
        config = Path(folder.name) / "web.json"
        config.write_text(json.dumps({"page_url": "https://example.invalid/app/demo"}))
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(config)}):
            rows = project_card.buttons(project)
        self.assertEqual([row.get("element_id") for row in rows], ["pj_btns", "pj_open", "pj_btns_more"])
        open_btn = rows[1]["columns"][0]["elements"][0]
        self.assertEqual(open_btn["element_id"], "pj_web")
        self.assertEqual(open_btn["text"]["content"], "打开 Covey")
        self.assertEqual(open_btn["behaviors"][0]["default_url"], "https://example.invalid/app/demo/projects/pj_alpha")

    def test_streaming_task_card_button_uses_open_covey_label(self):
        self.assertEqual(streaming.WEB_LABEL, "打开 Covey")
        job = SimpleNamespace(job_id=7, message_id="m", chat_id="c", topic_id="e" * 32, user_text="x",
                              title="", harness_id="claude", kind="chat", topic_label="T7", binding_revision=1)
        row = streaming.build_stop_action_row(job, include_steer=True, web="https://example.invalid/app/demo/topics/x")[0]
        labels = [col["elements"][0]["text"]["content"] for col in row["columns"]]
        self.assertEqual(labels[-1], "打开 Covey")

    def test_question_display_owner_view_normalizes_web_url_with_trailing_slash(self):
        folder = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or None)
        self.addCleanup(folder.cleanup)
        ctx = SimpleNamespace(state_dir=Path(folder.name))
        record = {"topic_id": "t" * 32, "chat_id": "oc_chat", "status": "pending", "questions": []}
        with mock.patch("covey.core.web_sync.page_url", return_value="https://example.invalid/app/demo"):
            view = question_display.owner_view(ctx, record)
        self.assertEqual(view.get(WEB_URL), "https://example.invalid/app/demo/")


if __name__ == "__main__":
    unittest.main()
