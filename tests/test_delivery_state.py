"""结果收件箱的层 (core/delivery_state.py, docs/web.md 话题条目 ``delivery_state``): a topic's result as 待拍板, 报错停住, 已生效可用
or 排队上线中 with where its commits are, measured from a real git checkout and the progress files (never over the network,
never waited on), carried on the page's topic item beside its unchanged four states, and tagged on 手上的事."""
from __future__ import annotations

import importlib.util
import json
import os
import threading
import time
from unittest import TestCase, mock

from support import REPO
from support.records import write_job
from test_delivery_pipeline import PipelineCase, git
from test_overview import NOW, OverviewCase, view
from test_web_sync import CHAT, OTHER, T0, TOPIC, WebCase

from covey.cards.overview import overview_card
from covey.core import delivery_pipeline as dp, delivery_state as ds
from covey.core.jobs import topic_job_records
from covey.core.topic_repos import branch_name

TOPIC_ID = "abcdef12" + "0" * 24
NUMBER = 7
FOREIGN = "abcdef1234567"  # A commit of another repository: no checkout here has it.
REPORT, BUSY = "e" * 32, "f" * 32


class LandNameTest(TestCase):
    def test_a_branch_is_named_in_covey_land_as_land_py_names_it(self):
        spec = importlib.util.spec_from_file_location("land_for_names", REPO / "scripts" / "land.py")
        land = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(land)
        for branch in ("topic/T2073-1ecd3e45", "fix/中文 名字", "-a/b.", "feature/x_y.z"):
            self.assertEqual(dp.land_name(branch), land.name_of(branch), branch)
        self.assertEqual(dp.land_name(""), "")


class LayerTest(TestCase):
    """``state_of`` alone: the layer by the topic's tone, then by where its delivery is."""

    def test_a_report_is_live_at_once_and_a_question_or_a_stop_keeps_its_own_layer(self):
        self.assertEqual(ds.state_of("result", {}), {"layer": ds.LIVE, "label": "已生效可用", "kind": ds.DOC})
        self.assertEqual(ds.state_of("done", {"commit": "", "deployed": "", "verified": "跑了 3 个用例"})["layer"], ds.LIVE)
        self.assertEqual(ds.state_of("waiting", {}), {"layer": ds.DECIDE, "label": "待拍板", "kind": ds.DOC})
        for tone in ("stopped", "stuck"):
            self.assertEqual(ds.state_of(tone, {})["label"], "报错停住")
        for tone in ("running", "queued", "idle", "cancelled"):  # Running, idle or stopped by the owner: in no layer.
            self.assertIsNone(ds.state_of(tone, {"commit": "abc1234"}, {"stage": dp.LIVE, "words": "本机已生效", "phase": "已生效"}))

    def test_commits_not_measured_yet_leave_a_result_out_rather_than_in_a_layer_it_would_leave(self):
        delivery = {"commit": "abc1234", "deployed": "", "verified": ""}
        self.assertIsNone(ds.state_of("result", delivery, None))
        self.assertEqual(ds.state_of("waiting", delivery, None), {"layer": ds.DECIDE, "label": "待拍板", "kind": ds.CODE})

    def test_commits_nothing_here_follows_are_said_as_the_topic_wrote_them(self):
        unknown = {"stage": ds.UNKNOWN}
        committed = ds.state_of("result", {"commit": FOREIGN, "deployed": "", "verified": ""}, unknown)
        self.assertEqual(committed, {"layer": ds.SHIPPING, "label": "排队上线中", "kind": ds.CODE, "stage": ds.COMMITTED,
                                     "phase": "已提交待部署", "measured": False, "detail": "写了提交，没写部署到哪",
                                     "commits": [FOREIGN[:12]]})
        for words in ("未部署", "无", "等下周发布"):
            self.assertEqual(ds.state_of("done", {"commit": FOREIGN, "deployed": words, "verified": ""}, unknown)["stage"],
                             ds.COMMITTED, words)
        claimed = ds.state_of("result", {"commit": FOREIGN, "deployed": "已部署到 /absolute/srv 测试环境", "verified": ""}, unknown)
        self.assertEqual((claimed["layer"], claimed["stage"], claimed["phase"], claimed["measured"]),
                         (ds.LIVE, ds.CLAIMED, "已部署", False))
        self.assertNotIn("/absolute", claimed["detail"])
        many = ds.state_of("result", {"commit": " ".join(f"{n:07x}" for n in range(1, 6)), "deployed": "", "verified": ""}, unknown)
        self.assertEqual((len(many["commits"]), many["commits_more"]), (3, 2))

    def test_a_turn_on_a_device_is_not_looked_for_here(self):
        looker = mock.Mock()
        records = [{"job_id": 1, "status": "done", "device": "gpu-box", "delivery": {"commit": "abc1234"}}]
        self.assertEqual(ds.topic_state(looker, "result", records, NUMBER, TOPIC_ID)["stage"], ds.COMMITTED)
        looker.stage.assert_not_called()


class FollowTest(TestCase):
    def test_a_delivery_older_than_the_days_followed_is_not_measured_and_its_result_has_no_layer(self):
        """A month of topics kept the measure running git for minutes after every restart: only recent deliveries are
        followed; an old one's result has no layer rather than a guessed one, a question keeps its own."""
        looker = mock.Mock()
        old = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - (ds.FOLLOW_DAYS + 1) * 86400))
        records = [{"job_id": 1, "status": "done", "updated_at": old, "delivery": {"commit": "abc1234"}}]
        self.assertIsNone(ds.topic_state(looker, "result", records, NUMBER, TOPIC_ID))
        self.assertEqual(ds.topic_state(looker, "waiting", records, NUMBER, TOPIC_ID),
                         {"layer": ds.DECIDE, "label": "待拍板", "kind": ds.CODE})
        looker.stage.assert_not_called()
        recent = [{**records[0], "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}]
        looker.stage.return_value = {"stage": dp.LIVE, "words": "本机已生效", "phase": "已生效"}
        self.assertEqual(ds.topic_state(looker, "result", recent, NUMBER, TOPIC_ID)["layer"], ds.LIVE)


class StageCase(PipelineCase):
    """PipelineCase's checkout (main c0..c3, a topic branch at h off c1, the release running c2) and a Looker on it; the
    topic T7 works on its branch (core/topic_repos.py branch_name)."""

    def setUp(self):
        super().setUp()
        self.name = dp.land_name(branch_name(NUMBER, TOPIC_ID))
        self.looker = ds.Looker(self.state, home=self.home)
        dp._RESULT_KEPT.clear()

    def land(self, queue=(), results=(), driver=None):
        folder = self.repo / ".git" / dp.LAND
        for sub in ("queue", "results"):
            (folder / sub).mkdir(parents=True, exist_ok=True)
        for row in queue:
            self.write(folder / "queue" / f"{row['name']}.json", row)
        for row in results:
            self.write(folder / "results" / f"{row['name']}.json", row)
        if driver:
            self.write(folder / "driver.json", driver)
        return folder

    def measured(self, tone="result", commit=None, deployed=""):
        """``topic_state`` of T7 whose newest delivery names ``commit`` (its branch's first commit by default), once the
        Looker measured it."""
        records = [{"job_id": 1, "status": "done", "delivery": {"commit": commit or self.h[:9], "deployed": deployed, "verified": ""}}]
        ds.topic_state(self.looker, tone, records, NUMBER, TOPIC_ID)  # Asks for its key.
        self.looker.measure()
        return ds.topic_state(self.looker, tone, records, NUMBER, TOPIC_ID)


class RideAlongTest(StageCase):
    def test_work_landed_long_ago_as_a_copy_is_live_once_the_release_has_the_copy(self):
        """The topic wrote its branch's commit and no ``deployed``; land.py landed a copy (c3) in a batch, its result older
        than the newest LANDED_SHOWN: the release now running c3 has it, so it is 已生效可用, measured, not 已合主干."""
        folder = self.land(results=[{"name": self.name, "handed_in": self.h, "commit": self.c3, "state": "merged"}],
                           queue=())
        for n in range(dp.LANDED_SHOWN + 2):  # Newer results of other branches: the topic's is out of the newest few.
            self.land(results=[{"name": f"topic-T{100 + n}-x", "handed_in": self.c0, "commit": self.c0, "state": "merged"}])
        old = time.time() - 86400
        os.utime(folder / "results" / f"{self.name}.json", (old, old))
        src = self.src()
        self.assertIsNone(dp.commit_stage(src, dp.context(src), self.h))  # What the answer card's look alone says.
        self.live(self.c3)
        found = self.measured()
        self.assertEqual((found["layer"], found["label"], found["stage"], found["phase"], found["measured"]),
                         (ds.LIVE, "已生效可用", dp.LIVE, "已生效", True))

    def test_an_earlier_commit_of_the_branch_rides_along_with_the_one_handed_in(self):
        git(self.repo, "checkout", "-q", "topic")
        later = self.commit("covey/b.py", "h2", "more topic work")
        git(self.repo, "checkout", "-q", "main")
        self.land(results=[{"name": self.name, "handed_in": later, "commit": self.c3, "state": "merged"}])
        self.live(self.c3)
        self.assertEqual(self.measured(commit=self.h)["stage"], dp.LIVE)
        self.assertEqual(self.measured(commit=f"{self.h[:9]} {later[:9]}")["layer"], ds.LIVE)


class ShippingTest(StageCase):
    def test_the_land_queue_and_its_batch(self):
        self.land(queue=[{"name": self.name, "commit": self.h}])
        found = self.measured()
        self.assertEqual((found["layer"], found["stage"], found["phase"]), (ds.SHIPPING, dp.QUEUED_LAND, "排队合入"))
        self.land(driver={"pid": os.getpid(), "batch": [self.name], "phase": "full suite"})
        self.assertEqual(self.measured()["phase"], "合入测试中")

    def test_a_land_that_did_not_merge_is_held(self):
        self.land(results=[{"name": self.name, "handed_in": self.h, "commit": "", "state": "conflict"}])
        found = self.measured()
        self.assertEqual((found["stage"], found["phase"], found.get("held")), (dp.QUEUED_LAND, "合入没成", True))

    def test_landed_then_tested_then_queued_then_paused_by_the_automatic_release(self):
        auto = self.home / dp.AUTO
        auto.mkdir()
        self.land(results=[{"name": self.name, "handed_in": self.h, "commit": self.c3, "state": "merged"}])
        self.assertEqual(self.measured()["phase"], "待上线")
        self.write(auto / dp.CURRENT, {"state": "running", "pid": os.getpid(), "core": self.c3, "step": "test-full",
                                       "steps": [{"key": "target", "label": "取目标提交", "state": "done"},
                                                 {"key": "test-full", "label": "带扩展核心测试", "state": "doing"}]})
        found = self.measured()
        self.assertEqual((found["layer"], found["stage"], found["phase"], found["detail"]),
                         (ds.SHIPPING, dp.RELEASING, "自动测试中", "自动上线中：带扩展核心测试"))
        self.write(auto / dp.CURRENT, {"state": "running", "pid": os.getpid(), "core": self.c3, "step": "deploy",
                                       "steps": [{"key": "deploy", "label": "换 Bridge", "state": "doing"}]})
        self.assertEqual(self.measured()["phase"], "自动上线中")
        self.write(auto / dp.CURRENT, {"state": "done", "core": self.c2, "steps": []})
        self.write(auto / dp.AGAIN, {"queue": [{"commit": self.c3, "batch": self.name}]})
        self.assertEqual(self.measured()["phase"], "排队测试")
        self.write(auto / dp.PAUSED, {"reason": "部署后没通过"})
        found = self.measured()
        self.assertEqual((found["stage"], found["phase"], found.get("held")), (dp.HELD, "自动上线暂停", True))

    def test_live_on_the_bridge_with_the_page_waiting_for_approval(self):
        self.land(results=[{"name": self.name, "handed_in": self.h, "commit": self.c3, "state": "merged"}])
        self.live(self.c3)
        self.peer(self.c1)
        self.deploy(state="approval", approval_url="https://example.invalid/approve")
        with mock.patch.dict(os.environ, {dp.WEB_CONFIG_ENV: str(self.web_config)}):
            found = self.measured()
        self.assertEqual((found["layer"], found["stage"], found["phase"]), (ds.SHIPPING, dp.BRIDGE_LIVE, "网页待审批"))

    def test_a_branch_commit_never_handed_in_and_a_member_machine_waiting_for_its_upgrade(self):
        found = self.measured()
        self.assertEqual((found["layer"], found["stage"], found["phase"]), (ds.SHIPPING, dp.UNLANDED, "待合入"))
        self.assertEqual(self.measured(commit=self.c3[:9])["phase"], "等本机升级")  # No auto-release/ here: a member's machine.

    def test_a_question_or_a_stop_keeps_its_layer_and_says_where_its_commits_are(self):
        self.land(queue=[{"name": self.name, "commit": self.h}])
        asking = self.measured(tone="waiting")
        self.assertEqual((asking["layer"], asking["label"], asking["phase"]), (ds.DECIDE, "待拍板", "排队合入"))
        self.assertEqual(self.measured(tone="stopped")["layer"], ds.ERROR)

    def test_another_repositorys_commit_is_said_as_written_and_not_asked_of_git_again_soon(self):
        self.assertEqual(self.measured(commit=FOREIGN)["phase"], "已提交待部署")
        self.assertEqual(self.measured(commit=FOREIGN, deployed="已上线到测试环境")["phase"], "已部署")
        with mock.patch.object(dp, "full", wraps=dp.full) as asked:
            self.looker.measure()
        self.assertFalse([call for call in asked.call_args_list if FOREIGN in call.args])


class LookerTest(StageCase):
    def test_a_look_never_waits_for_git_and_its_measure_is_read_after(self):
        key = (tuple(ds.commits_of({"commit": self.c3})), self.name)
        gate = threading.Event()
        gather = dp.gather

        def slow(*args, **kw):
            gate.wait(10)
            return gather(*args, **kw)
        self.assertIsNone(self.looker.stage(key))
        with mock.patch.object(dp, "gather", side_effect=slow):
            began = time.monotonic()
            self.looker.look()
            self.assertLess(time.monotonic() - began, 1.0)
            self.looker.look()  # One under way: no second one.
            self.assertIsNone(self.looker.stage(key))
            gate.set()
            self.looker.thread.join(10)
        self.assertEqual(self.looker.stage(key)["stage"], dp.LANDED)
        self.assertFalse(self.looker.due(time.time()))  # Nothing moved, nothing new asked.
        self.write(self.home / dp.AUTO / dp.PAUSED, {"reason": "x"})
        self.assertTrue(self.looker.due(time.time() + ds.LOOK_SECONDS))  # A file it read moved.

    def test_a_measure_that_fails_says_why_and_is_not_tried_again_at_once(self):
        said = []
        key = (("abc1234",), "")
        self.looker.stage(key)
        with mock.patch.object(dp, "gather", side_effect=ValueError("odd file")):
            self.looker.look(log=said.append)
            self.looker.thread.join(10)
        self.assertEqual(said, ["delivery state not measured: ValueError: odd file"])
        self.assertFalse(self.looker.due(time.time()))


class WebTopicTest(WebCase):
    """The page's topic item: ``delivery_state`` beside ``tone``, ``view`` and ``unseen``, which stay as they were."""

    STAGE = {"stage": dp.RELEASING, "words": "自动上线中：带扩展核心测试", "phase": "自动测试中"}

    def push(self, stage, now):
        with mock.patch.object(ds.Looker, "look"), mock.patch.object(ds.Looker, "stage", return_value=stage):
            self.sync.push_once(now)
        return [item["data"] for item in self.web.items("topic") if item["key"] == TOPIC][-1]

    def test_a_result_carries_its_layer_and_its_view_and_unread_stay_as_they_were(self):
        self.topic(status="done")
        write_job(self.state, f"k-{TOPIC[:4]}", delivery={"commit": "abc1234def", "deployed": "", "verified": "全过"})
        topic = self.push(self.STAGE, T0)
        self.assertEqual(topic["delivery_state"], {
            "layer": "shipping", "label": "排队上线中", "kind": "code", "stage": "releasing", "phase": "自动测试中",
            "measured": True, "detail": "自动上线中：带扩展核心测试", "commits": ["abc1234def"]})
        self.assertEqual((topic["tone"], topic["state"], topic["unseen"]), ("result", "做完", True))
        self.assertEqual(topic["view"], {"tone": "result", "group": "result", "pressing": False, "live": True,
                                         "unread_result": True, "sort_key": 5})

    def test_where_its_commits_are_is_in_what_its_item_is_built_from(self):
        """The pass leaves a topic unbuilt whose inputs did not change: its commits going live must change them."""
        self.topic(status="done")
        write_job(self.state, f"k-{TOPIC[:4]}", delivery={"commit": "abc1234def", "deployed": "", "verified": ""})
        self.push(self.STAGE, T0)
        collector = self.sync.collector
        records = sorted(topic_job_records(self.state, TOPIC, chat_id=CHAT, readonly=True), key=lambda r: int(r["job_id"]))
        prints = []
        for stage in (self.STAGE, {"stage": dp.LIVE, "words": "本机已生效", "phase": "已生效"}):
            with mock.patch.object(ds.Looker, "stage", return_value=stage):
                prints.append(collector.inputs(self.state, CHAT, TOPIC, records))
        self.assertIsNotNone(prints[0])
        self.assertNotEqual(prints[0], prints[1])

    def test_a_question_is_to_decide_a_failure_an_error_a_report_live_and_a_running_topic_in_none(self):
        self.topic(status="done")
        self.question()  # TOPIC asks: 等你.
        self.topic(topic=OTHER, number=8, title="跑测试", status="failed")
        self.topic(topic=REPORT, number=9, title="写报告", status="done", lines=())
        self.topic(topic=BUSY, number=10, title="在跑", status="running", lines=())
        self.push(None, T0)
        items = {item["key"]: item["data"] for item in self.web.items("topic")}
        self.assertEqual((items[TOPIC]["delivery_state"]["layer"], items[TOPIC]["view"]["group"]), ("decide", "act"))
        self.assertEqual(items[OTHER]["delivery_state"], {"layer": "error", "label": "报错停住", "kind": "doc"})
        self.assertEqual(items[OTHER]["view"], {"tone": "stopped", "group": "act", "pressing": True, "live": True,
                                                "unread_result": False, "sort_key": 1})
        self.assertEqual(items[REPORT]["delivery_state"], {"layer": "live", "label": "已生效可用", "kind": "doc"})
        self.assertEqual((items[REPORT]["view"]["group"], items[REPORT]["unseen"]), ("result", True))
        self.assertNotIn("delivery_state", items[BUSY])


class OverviewCardTest(TestCase):
    """手上的事's card: a result's tag says where its commits are; 待拍板 and 报错停住 are told apart."""

    @staticmethod
    def ended(n, **delivery):
        return {"label": f"T{n}", "title": "改看板", "status": "done", "at": NOW - 60, "tone": "result", "topic": f"t{n}",
                **({"delivery": delivery} if delivery else {})}

    def test_a_result_row_is_tagged_with_where_its_commits_are(self):
        card = json.dumps(overview_card(view(ended=[
            self.ended(1, layer="shipping", stage="releasing", phase="自动测试中"),
            self.ended(2, layer="live", stage="live", phase="已生效"),
            self.ended(3, layer="shipping", stage="held", phase="自动上线暂停", held=True),
            self.ended(4, layer="shipping", stage="committed", phase="已提交待部署"),
            self.ended(5)]), NOW, "14:40"), ensure_ascii=False)
        for tag in ("<text_tag color='blue'>自动测试中</text_tag>", "<text_tag color='green'>已生效</text_tag>",
                    "<text_tag color='red'>自动上线暂停</text_tag>", "<text_tag color='neutral'>已提交待部署</text_tag>"):
            self.assertIn(tag, card)
        self.assertEqual(card.count("<text_tag"), 4)  # A report's row has none.

    def test_what_waits_for_a_decision_and_what_broke_are_apart(self):
        waiting = [{"label": "T1", "title": "选库", "ask": "用哪个库？", "since": NOW - 60}]
        stopped = [{"label": "T2", "title": "跑测试", "status": "failed", "at": NOW - 30, "tone": "stopped", "line": "测试没过"}]
        for shown in ({**view(waiting=waiting), "stopped": stopped},
                      {**view(), "board": {"counts": {"waiting": 1, "stopped": 1}, "pinned": 0, "waiting": waiting,
                                           "stopped": stopped, "running": [], "result": [], "cancelled": [], "stale": []}}):
            elements = overview_card(shown, NOW, "14:40")["body"]["elements"]
            heads = {element["content"].split("**")[1]: (n, element["icon"]["color"]) for n, element in enumerate(elements)
                     if element.get("tag") == "markdown" and element.get("icon")}
            wait_at, wait_color = next(value for head, value in heads.items() if head.startswith("等你"))
            stop_at, stop_color = next(value for head, value in heads.items() if head.startswith("停住了"))
            self.assertEqual((wait_color, stop_color), ("orange", "red"))
            self.assertIn({"tag": "hr"}, elements[wait_at:stop_at])
        alone = overview_card(view(waiting=waiting), NOW, "14:40")["body"]["elements"]
        self.assertNotIn({"tag": "hr"}, alone)


class OverviewPanelTest(OverviewCase):
    def test_a_result_that_just_ended_is_tagged_from_its_topics_newest_delivery(self):
        self.topic("t2", 396, "改看板")
        self.job("om_b", 2, topic="t2", timings={"backend_started": NOW})
        with mock.patch.object(ds.Looker, "look"):
            self.overview.tick(self.ctx, NOW)
        self.job("om_b", 2, topic="t2", status="done", final_text="改好了", timings={"backend_started": NOW, "execution_finished": NOW + 20},
                 delivery={"commit": "abc1234def", "deployed": "", "verified": ""})
        stage = {"stage": dp.QUEUED_RELEASE, "words": "已合入，排队等自动上线", "phase": "排队测试"}
        with mock.patch.object(ds.Looker, "look") as look, mock.patch.object(ds.Looker, "stage", return_value=stage) as asked:
            self.overview.tick(self.ctx, NOW + 30)
        look.assert_called()
        self.assertEqual(asked.call_args.args[0], (("abc1234def",), dp.land_name(branch_name(396, "t2"))))
        card = json.dumps(self.card(self.app.messenger.put_card.call_args), ensure_ascii=False)
        self.assertIn("<text_tag color='blue'>排队测试</text_tag>", card)


class NoNetworkTest(StageCase):
    def test_a_measure_goes_over_no_network(self):
        with mock.patch("socket.socket", side_effect=AssertionError("network")):
            self.land(queue=[{"name": self.name, "commit": self.h}])
            self.assertEqual(self.measured()["stage"], dp.QUEUED_LAND)
