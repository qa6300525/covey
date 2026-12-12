"""整理专项 on the web page (app/project/tidy_web.py, T884): how the latest 整理 went is in the panel's view (``last_run``: its progress
while it reads, its reason in the card's words and the Harness it asked once it failed, never a CLI's own words), and the
panel is pushed again as the reading goes on (``stamps``). A 整理 started on the page says the panel follows it."""
from __future__ import annotations

from unittest import mock

from test_dispatch_cards import CHAT
from test_project_tidy import TidyCase
from covey.app.project import project_sorter as sorter
from covey.app.butler.track_judge import Failed
from covey.app.web.web_ops import Ops
from covey.core import project_proposals as proposals
from covey.core.state import write_json


SECRET = "sk" + "-fake-" + "0123456789abcdefghij"  # Made at run time: no secret-shaped literal in the source.


def refused_login(*args, **kwargs):
    exc = Failed("authentication_error", "401 Unauthorized: token " + SECRET)
    exc.via, exc.model = "codex", "gpt-6-astra"
    raise exc


class LastRunTest(TidyCase):
    def test_a_failed_tidy_shows_on_the_page_with_its_reason_and_the_harness_never_the_clis_words(self):
        topics = self.filler()
        self.see(lambda: topics)
        # Every topic has its gist already: the judge itself is asked, and refused.
        with mock.patch.object(sorter, "ask", side_effect=refused_login), mock.patch.object(sorter, "needs_gist", return_value=False):
            record = self.tidy.runs.whole(self.ctx, CHAT, "20261127170000-aaaaaa", "web", "")
        self.assertEqual((record["view"]["state"], record["view"]["why_code"]), ("failed", "authentication_error"))
        last = self.tidy.web_view()["last_run"]
        self.assertEqual({key: last[key] for key in ("run", "state", "why_code", "via", "model", "retry", "origin")},
                         {"run": "20261127170000-aaaaaa", "state": "failed", "why_code": "authentication_error", "via": "codex",
                          "model": "gpt-6-astra", "retry": False, "origin": "web"})
        self.assertIn("Codex", last["why"])
        self.assertNotIn("detail", last)
        self.assertNotIn(SECRET, str(self.tidy.web_view()))
        self.assertEqual(self.tidy.web_view()["proposals"], [])  # No suggestion: the page shows the failure all the same.

    def test_no_run_no_last_run_and_a_run_ended_without_saying_how_is_failed(self):
        self.assertNotIn("last_run", self.tidy.web_view())
        folder = proposals.folder(self.state) / "runs"
        import time
        now = time.time()
        write_json(folder / "20261127170100-bbbbbb.json", {"run": "20261127170100-bbbbbb", "origin": "scheduled",
                                                            "started_at": now - 60, "finished_at": now,
                                                            "view": {"state": "running", "progress": {"done": 2, "total": 5}}})
        last = self.tidy.web_view()["last_run"]
        self.assertEqual((last["state"], last["progress"]), ("failed", {"done": 2, "total": 5, "current": ""}))
        write_json(folder / "20261127170200-cccccc.json", {"run": "20261127170200-cccccc", "origin": "web", "started_at": now,
                                                            "view": {"state": "running",
                                                                     "progress": {"done": 1, "total": 4, "current": "T101 杂事"}}})
        last = self.tidy.web_view()["last_run"]
        self.assertEqual((last["run"], last["state"], last["progress"]["current"]), ("20261127170200-cccccc", "running", "T101 杂事"))

    def test_the_stamps_follow_the_reading_and_a_new_run_record(self):
        before = self.tidy.web_stamps()
        self.tidy.shared.progress = {"done": 3, "total": 9}
        moved = self.tidy.web_stamps()
        self.assertNotEqual(moved, before)
        write_json(proposals.folder(self.state) / "runs" / "20261127170300-dddddd.json", {"run": "20261127170300-dddddd"})
        self.assertNotEqual(self.tidy.web_stamps(), moved)

    def test_a_tidy_asked_on_the_page_says_the_panel_follows_it(self):
        self.filler()
        with mock.patch.object(self.tidy.runs, "guarded"):  # Not run here: the receipt is what the page shows.
            self.assertEqual(Ops(self.env).run({"kind": "tidy", "op_id": "o1", "payload": {"scope": ""}}),
                             ("done", proposals.WEB_STARTED_WORDS))
        self.tidy.shared.busy.release()

    def test_same_choice_on_already_decided_proposal_is_idempotent_done(self):
        self.filler(3)
        one, two = self.topic("网关失联"), self.topic("网关扩容")
        self.verdicts.append({"suggestions": [
            {"kind": "create", "topics": [1, 2], "name": "推理网关稳定", "goal": "一周不失联", "why": "同一个网关", "confidence": 0.8}]})
        self.see(lambda: [one, two])
        self.tidy.runs.whole(self.ctx, CHAT, "run-idem", "test", "")
        pid = self.tidy.web_view()["proposals"][0]["id"]
        self.assertEqual(Ops(self.env).run({"kind": "tidy_decide", "op_id": "o1", "payload": {"proposal": pid, "choice": "ok"}})[0], "done")
        # Repeating the same choice returns done without re-executing; the opposite choice still fails.
        same = Ops(self.env).run({"kind": "tidy_decide", "op_id": "o2", "payload": {"proposal": pid, "choice": "ok"}})
        self.assertEqual(same[0], "done")
        self.assertIn("之前已经照办了", same[1])
        other = Ops(self.env).run({"kind": "tidy_decide", "op_id": "o3", "payload": {"proposal": pid, "choice": "decline"}})
        self.assertEqual(other[0], "failed")
        self.assertIn("已经定过了", other[1])
        # Accepted (in-flight) and already-declined same choices are idempotent done as well.
        path = proposals.proposals_dir(self.state) / f"{pid}.json"
        saved = proposals.read_proposal(self.state, pid)
        write_json(path, {**saved, "state": proposals.ACCEPTED})
        in_flight = Ops(self.env).run({"kind": "tidy_decide", "op_id": "o4", "payload": {"proposal": pid, "choice": "ok"}})
        self.assertEqual(in_flight, ("done", "这条已经在照办中，没有重复执行"))
        write_json(path, {**saved, "state": proposals.DECLINED})
        declined_again = Ops(self.env).run({"kind": "tidy_decide", "op_id": "o5", "payload": {"proposal": pid, "choice": "decline"}})
        self.assertEqual(declined_again, ("done", "这条之前已经标为不用了"))
