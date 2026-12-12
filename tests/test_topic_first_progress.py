"""话题优先's 进度一行 (COVEY_TOPIC_FIRST=1, core/topic_first.py; T993, the owner chose 样张 A): what a project does now, what it
waits on the owner for or why it stopped, its next step and when Covey looks again, read off the records by the Bridge
(app/project/project_facts.py progress_line) and said in one way on the 专项卡's head (cards/project_card.py ``pj_now``), in the
早晚汇总's 专项 part (cards/digest.py progress_part, app/panels/digest.py progress_view), in the butler's snapshot and projects_list
(app/butler/butler.py project_rows, app/butler/butler_projects.py) and on the web page's project item (app/web/web_collect.py ``progress``).

A project with a 项目简报, one with only a 目标检查表 and one with neither; 等你 → 停住了 → 在做; a 到点回来看 pending, being looked
at, and none; the cards within what a card takes. Off, none of it is there and every card is as before."""
from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from test_project_cards import CHAT, LEAD, PID, T1, T2, CardCase, thread

from covey.app import prompts
from covey.app.panels import digest as digest_app
from covey.app.butler import butler, butler_projects
from covey.app.project import project_facts
from covey.app.web.web_collect import Collector, checkpoint_fields
from covey.cards import board
from covey.cards import project_card as view
from covey.cards.digest import digest_card, digest_text
from covey.cards.elements import CARD_BYTES, CARD_NODES, element_count, find_element, json_size
from covey.core import butler_tool_specs, project_checklist, projects, topic_first
from covey.core import revisits as revisit_records
from covey.core.state import write_json

ON = {topic_first.SWITCH: "1", revisit_records.SWITCH: "1"}  # 到点回来看 is off in the tests unless a test switches it on.
NOW = 1100.0


def text(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def markdown(card) -> list:
    """Every Markdown of ``card`` in order, at any depth."""
    found = []

    def walk(value):
        if isinstance(value, dict):
            if value.get("tag") == "markdown":
                found.append(value.get("content", ""))
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(card)
    return found


class Case(CardCase):
    """A project (推理服务) with one member topic T1 (T1209) and a second one T2 (T1210) to add, the switch on."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, ON)
        patcher.start()
        self.addCleanup(patcher.stop)
        write_topic(self.state, {"topic_number": 1209, "title": "整理 P99 延迟对比表"}, topic_id=T1)
        write_topic(self.state, {"topic_number": 1210, "title": "压测新版"}, topic_id=T2)
        projects.update(self.state, PID, lambda record: record.update(name="推理服务"))

    def change(self, **fields):
        projects.update(self.state, PID, lambda record: record.update(fields))

    def brief(self, *actions, items=()):
        """The 项目简报's actions (core/project_actions.py) and the 目标检查表's items, written as the lead's tool leaves them."""
        if actions:
            self.change(actions={"items": [{"id": f"a{n}", "state": "open", "note": "", "items": [], "topics": [], **action}
                                           for n, action in enumerate(actions, 1)], "next": f"a{len(actions) + 1}"})
        if items:
            self.change(checklist={"items": [{"id": f"c{n}", "state": "open", **item} for n, item in enumerate(items, 1)],
                                   "next": f"c{len(items) + 1}"})

    def checkpoint(self, topic, number, **fields):
        path = self.state / f"checkpoint-{number}.json"
        path.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
        self.job(topic, number, "running", phase="整理对比表", checkpoint_path=str(path))

    def revisit(self, topic, due, state=revisit_records.PENDING, look="看压测跑完没有"):
        write_json(revisit_records.path(self.state, topic), {"topic_id": topic, "chat_id": CHAT, "state": state, "due_at": due,
                                                             "minutes": 30, "look": look, "set_at": NOW - 60, "set_by": "k",
                                                             "round": 1, "tries": 0})

    def line(self, now=NOW):
        return project_facts.progress_line(self.state, self.record(), now)

    def facts(self, now=NOW):
        return project_facts.facts(self.state, self.record(), now)


class LineTest(Case):
    """Each part of the line and where it is read from."""

    def test_a_brief_says_the_action_under_way_and_the_next_one(self):
        self.job(T1, 2, "running", phase="整理对比表")
        self.brief({"title": "压测新版", "note": "压测在集群上跑", "topics": [T1], "items": ["c1"]},
                   {"title": "比 P99 延迟再定上不上线", "items": ["c2"]},
                   items=({"criterion": "压测跑完"}, {"criterion": "P99 不比旧版差", "title": "P99 达标"}))
        line = self.line()
        self.assertEqual((line["state"], line["lead"]), ("running", "现在"))
        self.assertEqual(line["text"], "压测在集群上跑，T1209 整理对比表")
        self.assertEqual(line["next"], "比 P99 延迟再定上不上线")  # The brief's, not the checklist's next item.
        self.assertEqual(view.progress_lines(line), ("现在：压测在集群上跑，T1209 整理对比表", ("下一步：比 P99 延迟再定上不上线",)))

    def test_an_action_whose_topics_all_ended_is_to_be_checked(self):
        self.job(T1, 2, "done")
        self.brief({"title": "压测新版", "topics": [T1], "items": ["c1"]}, {"title": "定上不上线"}, items=({"criterion": "压测跑完"},))
        self.assertEqual(self.line()["next"], "压测新版（待核对）")

    def test_only_a_checklist_its_first_item_not_met(self):
        self.job(T1, 2, "running", phase="跑压测")
        self.brief(items=({"criterion": "压测脚本能跑", "state": "done", "evidence": "abc123"},
                          {"criterion": "P99 延迟不比旧版差", "title": "P99 达标"}, {"criterion": "上线"}))
        line = self.line()
        self.assertEqual(line["text"], "T1209 跑压测")
        self.assertEqual(line["next"], "P99 达标")

    def test_neither_the_running_topics_own_next_step(self):
        self.checkpoint(T1, 2, next_step="跑完比 P99 延迟")
        self.assertEqual(self.line()["next"], "跑完比 P99 延迟")
        self.checkpoint(T1, 3, next_step="检查任务要求与已有状态")  # The seed's: nothing.
        line = self.line()
        self.assertEqual(line["next"], "")
        self.assertEqual(view.progress_lines(line), ("现在：T1209 整理对比表", ()))

    def test_nothing_runs_and_nothing_is_written(self):
        self.job(T1, 2, "done")
        line = self.line()
        self.assertEqual((line["state"], line["text"], line["next"], line["revisit"]), ("running", "没有话题在跑", "", ""))

    def test_the_leads_newest_note_when_no_topic_runs(self):
        self.job(T1, 2, "done")
        self.change(notes=[{"id": "n1", "at": 1000.0, "text": "旧的", "kind": "note"},
                           {"id": "n2", "at": 1050.0, "text": "等集群空出来再压测", "kind": "milestone"}])
        self.assertEqual(self.line()["text"], "等集群空出来再压测")

    def test_waiting_says_what_he_is_to_decide_and_who_asks(self):
        self.job(T1, 2, "waiting_user", status_message="首批抽检 5% 还是 10%")
        self.brief({"title": "压测新版", "topics": [T1]}, {"title": "你定了就开第二批"})
        line = self.line()
        self.assertEqual((line["state"], line["lead"]), ("waiting", "要你定"))
        self.assertEqual(line["text"], "首批抽检 5% 还是 10%（T1209）")
        self.assertEqual(line["next"], "你定了就开第二批")

    def test_a_member_that_stopped_says_why(self):
        self.job(T1, 2, "failed", status_message="压测机器连不上")
        line = self.line()
        self.assertEqual((line["state"], line["lead"]), ("stopped", "原因"))
        self.assertTrue(line["text"].startswith("T1209 "), line["text"])

    def test_a_guards_pause_and_the_owners_stop(self):
        self.change(state=projects.PAUSED, state_reason="tokens")
        self.assertEqual((self.line()["state"], self.line()["lead"], self.line()["text"]), ("stopped", "原因", "token 用完了"))
        self.change(state_reason=projects.OWNER_STOP)
        self.assertEqual((self.line()["state"], self.line()["text"]), ("cancelled", project_facts.OWNER_STOPPED))

    def test_none_for_a_project_done_or_folded_away(self):
        self.change(state=projects.PAUSED, state_reason=projects.IDLE)
        self.assertEqual(self.line(), {})
        self.change(state=projects.DONE, state_reason="")
        self.assertEqual(self.line(), {})

    def test_the_soonest_revisit_of_its_topics(self):
        projects.add_member(self.state, PID, T2)
        self.job(T1, 2, "running", phase="整理对比表")
        self.revisit(T1, NOW + 3600)
        self.revisit(T2, NOW + 600)
        line = self.line()
        at = digest_app.clock_words(NOW + 600, NOW)
        self.assertEqual((line["revisit_at"], line["revisit"], line["revisit_fired"]), (NOW + 600, at, False))
        self.assertEqual(view.progress_lines(line)[1], (f"Covey 将于 {at} 自动回看",))

    def test_one_being_looked_at_now(self):
        self.revisit(T1, NOW - 60, state=revisit_records.FIRED)
        self.assertEqual(view.progress_lines(self.line())[1], ("Covey 正在自动回看",))

    def test_nothing_runs_but_a_revisit_waits(self):
        self.job(T1, 2, "done")
        self.revisit(T1, NOW + 600, look="看训练跑完没有")
        self.assertEqual(self.line()["text"], "在等外部结果：看训练跑完没有")

    def test_no_revisit_no_second_half(self):
        self.job(T1, 2, "running", phase="整理对比表")
        self.brief({"title": "压测新版", "topics": [T1]}, {"title": "定上不上线"})
        self.assertEqual(view.progress_lines(self.line())[1], ("下一步：定上不上线",))

    def test_long_words_are_cut(self):
        self.job(T1, 2, "running", phase="长" * 200)
        self.brief({"title": "动作"}, items=({"criterion": "条" * 200},))
        line = self.line()
        self.assertLessEqual(len(line["text"]), project_facts.PROGRESS_TEXT)
        self.assertTrue(line["text"].endswith("…"))

    def test_the_sentence_the_butler_reads(self):
        self.job(T1, 2, "running", phase="整理对比表")
        self.brief({"title": "压测新版", "topics": [T1]}, {"title": "定上不上线"})
        self.revisit(T1, NOW + 600)
        at = digest_app.clock_words(NOW + 600, NOW)
        self.assertEqual(project_facts.progress_sentence(self.line()),
                         f"现在：T1209 整理对比表；下一步：定上不上线；Covey 将于 {at} 自动回看")
        self.assertEqual(project_facts.progress_sentence({}), "")


class OffTest(Case):
    """Off: no line, the 专项卡 as before (its lead's line), the butler's rows, rules and tools as before."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {topic_first.SWITCH: "0"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.job(T1, 2, "running", phase="整理对比表")
        self.revisit(T1, NOW + 600)

    def test_no_line_and_the_card_as_before(self):
        self.assertEqual(self.line(), {})
        shown = self.facts()
        self.assertIsNone(shown.progress)
        card = view.project_card(shown)
        self.assertIsNotNone(find_element(card, "pj_lead"))
        self.assertIsNone(find_element(card, "pj_now"))

    def test_the_butler_reads_what_it_read(self):
        row = butler.project_rows(self.state, CHAT, NOW)[PID]
        self.assertNotIn("现在：", row)
        self.assertNotIn(prompts.PROGRESS_RULE, prompts.butler_rules())
        listed = butler_tool_specs.project_butler_tools((), first=False)
        self.assertIn(butler_tool_specs.LIST_NOTE, listed[0]["description"])

    def test_the_digest_and_the_web_page_have_none(self):
        feature = digest_app.Digest(SimpleNamespace(log=lambda _: None, access=SimpleNamespace(agent_groups=())), None, None)
        self.assertEqual(feature.progress_view(self.ctx, CHAT, NOW), {})
        (item,) = Collector(SimpleNamespace(state_dir=self.state)).project_items(self.state, CHAT)
        self.assertNotIn("progress", item["data"])


class CardTest(Case):
    """The 专项卡's head: 进度一行 in place of the lead's line, under the band, above the grey figures."""

    def ids(self, card):
        return [element.get("element_id") for element in card["body"]["elements"] if element.get("element_id")]

    def test_running_the_two_lines_under_the_speaker_row(self):
        self.job(T1, 2, "running", phase="整理对比表")
        self.brief({"title": "压测新版", "note": "压测在集群上跑", "topics": [T1]}, {"title": "比 P99 延迟再定上不上线"})
        self.revisit(T1, NOW + 600)
        card = view.project_card(self.facts())
        ids = self.ids(card)
        self.assertNotIn("pj_lead", ids)
        self.assertEqual(ids[:3], ["speaker_row", "pj_now", "pj_meta"])
        at = digest_app.clock_words(NOW + 600, NOW)
        self.assertEqual(find_element(card, "pj_now")["content"],
                         "现在：压测在集群上跑，T1209 整理对比表\n"
                         f"<font color='grey'>下一步：比 P99 延迟再定上不上线 ｜ Covey 将于 {at} 自动回看</font>")

    def test_waiting_the_band_says_it_and_the_line_only_its_grey_half(self):
        self.job(T1, 2, "waiting_user", status_message="首批抽检 5% 还是 10%")
        self.brief({"title": "压测新版", "topics": [T1]}, {"title": "你定了就开第二批"})
        card = view.project_card(self.facts())
        ids = self.ids(card)
        self.assertLess(ids.index("pj_need"), ids.index("pj_now"))
        self.assertLess(ids.index("pj_now"), ids.index("pj_meta"))
        self.assertEqual(find_element(card, "pj_now")["content"], "<font color='grey'>下一步：你定了就开第二批</font>")

    def test_waiting_with_nothing_more_no_line(self):
        self.job(T1, 2, "waiting_user", status_message="首批抽检 5% 还是 10%")
        self.assertNotIn("pj_now", self.ids(view.project_card(self.facts())))

    def test_a_full_card_with_the_line_still_fits(self):
        long = "长" * 300
        members = tuple(thread(f"{n:032x}", (view.WAITING, view.RUNNING, view.STOPPED)[n % 3], label=f"T{400 + n}", title=long,
                               body=long, harness="Claude Code") for n in range(12))
        built = view.project_card(view.Project(
            project_id=PID, lead_topic=LEAD, name=long, status=view.RUNNING, members=members, elapsed="3 天", tokens="1200 万",
            triage=tuple((long, "c" * 16) for _ in range(40)), memory=tuple((f"{n:06x}", long) for n in range(40)),
            library=tuple((long, f"{n:06x}") for n in range(40)), inputs=(long,), outputs=(long,), ask_text=long,
            progress={"state": "running", "lead": "现在", "text": long[:60], "next": long[:40], "revisit": "23:40"}))
        self.assertLessEqual(element_count(built), CARD_NODES)
        self.assertLessEqual(json_size(built), CARD_BYTES)
        self.assertIsNotNone(find_element(built, "pj_now"))


def row(state, name, lead, words, step="", at="", fired=False, url=""):
    return {"id": name, "name": name, "state": state, "lead": lead, "text": words, "next": step, "revisit": at,
            "revisit_fired": fired, "url": url or f"https://applink.example/{len(name)}"}


VIEW = {"slot": 1793790000.0, "since": 1793790000.0 - 9.5 * 3600, "waiting": [], "stale": [], "done": [],
        "running": [{"topic": "t1", "label": "T1203", "title": "改汇总", "line": "现在：改汇总", "meta": [], "url": "https://a/t"}]}
ROWS = [row("waiting", "报表", "要你定", "首批抽检 5% 还是 10%（T1188）", "你定了就开第二批 300 个"),
        row("stopped", "数据清洗", "原因", "T1301 这一轮没有成功"),
        row("running", "推理服务", "现在", "压测在集群上跑，T1209 在整理对比表", "压测跑完比 P99 延迟，再定上不上线", at="23:40"),
        row("running", "Covey 体验与开发", "现在", "T1203 在改汇总的专项块（3/5 步）", "截图验收后合进主干")]


class DigestCardTest(unittest.TestCase):
    """The 早晚汇总's 专项 part (样张 A): after 在做, a topic row a project, the whole row opening its card."""

    def test_the_part_and_its_rows(self):
        card = digest_card({**VIEW, "progress": ROWS})
        found = markdown(card)
        heading = found.index("**专项**  <font color='grey'>4 个</font>")
        self.assertGreater(heading, found.index("**在做**  <font color='grey'>1</font>"))
        self.assertEqual(found[heading + 1], "<font color='orange'>●</font> <font color='orange'>**等你**</font> **报表**　"
                                             "<font color='grey'>›</font>\n要你定：首批抽检 5% 还是 10%（T1188）")
        self.assertEqual(found[heading + 2], "<font color='grey'>下一步：你定了就开第二批 300 个</font>")
        self.assertTrue(found[heading + 3].endswith("**数据清洗**　<font color='grey'>›</font>\n原因：T1301 这一轮没有成功"))
        self.assertTrue(found[heading + 4].endswith("\n现在：压测在集群上跑，T1209 在整理对比表"))  # No 下一步: no grey line.
        self.assertEqual(found[heading + 5], "<font color='grey'>下一步：压测跑完比 P99 延迟，再定上不上线 ｜ Covey 将于 23:40 自动回看</font>")
        self.assertIn('"default_url": "https://applink.example/2"', text(card))  # The whole row opens 报表's card.

    def test_off_or_an_older_view_no_part(self):
        self.assertEqual(digest_card(VIEW), digest_card({**VIEW, "progress": []}))
        self.assertNotIn("**专项**", "\n".join(markdown(digest_card(VIEW))))

    def test_the_markdown_when_the_card_is_refused(self):
        words = digest_text({**VIEW, "progress": ROWS})
        self.assertIn("**专项（4）**", words)
        self.assertIn("推理服务 · 现在：压测在集群上跑，T1209 在整理对比表 · 下一步：压测跑完比 P99 延迟，再定上不上线 ｜ Covey 将于 23:40 自动回看",
                      words)

    def test_a_busy_evening_fits_with_fewer_rows_a_part(self):
        def topic(n, **fields):
            return {"topic": f"t{n}", "label": f"T{n}", "title": "长" * 30, "line": "现在：" + "长" * 60,
                    "meta": ["4/7 步", "预计还要约 40 分钟", "2 分钟前有动静", "已跑 1 小时 5 分"], "url": f"https://a/t{n}" + "u" * 60,
                    **fields}
        busy = {**VIEW, "waiting": [topic(n, kind="question", card=f"om_{n}") for n in range(2)],
                "running": [topic(n) for n in range(10, 24)], "done": [topic(n, tone="result") for n in range(30, 42)],
                "progress": [row("running", f"专项{n}" + "长" * 20, "现在", "长" * 60, "长" * 40, at="23:40") for n in range(7)]}
        card = digest_card(busy)
        self.assertLessEqual(element_count(card), CARD_NODES)
        self.assertLessEqual(json_size(card), CARD_BYTES)
        found = markdown(card)
        self.assertTrue(any("在专项卡上看" in line for line in found), found[-12:])  # Fewer rows, the rest named.


class DigestViewTest(Case):
    """app/panels/digest.py progress_view: the projects at work, 等你 → 停住了 → 在做, each with its card's link."""

    def setUp(self):
        super().setUp()
        self.feature = digest_app.Digest(SimpleNamespace(log=lambda _: None, access=SimpleNamespace(agent_groups=())), None, None)
        self.feature.url = lambda ctx, topic, card="": f"https://link/{topic}"

    def add(self, name, member, number, status, **fields):
        record = projects.new_record(chat_id=CHAT, name=name, project_id=name, now=NOW - number)
        projects.create(self.state, record)
        projects.add_member(self.state, name, member)
        write_topic(self.state, {"topic_number": 1300 + number}, topic_id=member)
        self.job(member, 10 + number, status, **fields)

    def test_waiting_then_stopped_then_running_and_not_paused_ones(self):
        self.job(T1, 2, "running", phase="整理对比表")  # 推理服务 (PID) is at work.
        self.add("b" * 12, "d" * 16, 1, "waiting_user", status_message="选哪个模型")
        self.add("c" * 12, "e" * 16, 2, "failed", status_message="连不上")
        self.add("f" * 12, "a" * 16, 3, "running", phase="x")
        projects.update(self.state, "f" * 12, lambda record: record.update(state=projects.PAUSED, state_reason="tokens"))
        found = self.feature.progress_view(self.ctx, CHAT, NOW)["progress"]
        self.assertEqual([(entry["id"], entry["state"]) for entry in found],
                         [("b" * 12, "waiting"), ("c" * 12, "stopped"), (PID, "running")])
        self.assertEqual(found[-1]["url"], f"https://link/{LEAD}")
        self.assertEqual(found[-1]["text"], "T1209 整理对比表")
        card = digest_card({**VIEW, "progress": found})
        self.assertIn("**专项**  <font color='grey'>3 个</font>", markdown(card))

    def test_the_weeks_reworks_of_the_chats_projects_are_one_line_under_the_part(self):
        self.job(T1, 2, "running", phase="整理对比表")
        self.add("b" * 12, "d" * 16, 1, "running", phase="x")
        projects.update(self.state, "b" * 12, lambda record: record.update(state=projects.DONE))
        for pid, at in ((PID, NOW - 3600), (PID, NOW - 8 * 86400), ("b" * 12, NOW - 86400)):
            project_checklist.note_rework(self.state, pid, project_checklist.Rework(at=at, topic=T1, items=("c1",), reuse="rework",
                                                                                    job="lead-job"))
        view = self.feature.progress_view(self.ctx, CHAT, NOW)
        self.assertEqual(view["progress_rework"], 2)  # The one a week and a day ago is not this week's; a done project's is.
        line = "本周返工 2 次（负责人把同一件事派回原话题的次数，另开话题重做的不算）"
        self.assertIn(f"<font color='grey'>{line}</font>", "\n".join(markdown(digest_card({**VIEW, **view}))))
        self.assertIn(line, digest_text({**VIEW, **view}))
        project_checklist.rework_path(self.state, "b" * 12).unlink()
        project_checklist.rework_path(self.state, PID).write_text("")
        self.assertNotIn("progress_rework", self.feature.progress_view(self.ctx, CHAT, NOW))
        self.assertNotIn("本周返工", digest_text({**VIEW, **self.feature.progress_view(self.ctx, CHAT, NOW)}))

    def test_none_in_a_group_or_with_none_at_work(self):
        self.feature.runtime.access.agent_groups = ("oc_group",)
        self.assertEqual(self.feature.progress_view(self.ctx, "oc_group", NOW), {})
        projects.update(self.state, PID, lambda record: record.update(state=projects.DONE))
        self.assertEqual(self.feature.progress_view(self.ctx, CHAT, NOW), {})

    def test_a_project_that_cannot_be_read_is_left_out(self):
        logs = []
        self.feature.runtime.log = logs.append
        with mock.patch.object(project_facts, "progress_line", side_effect=OSError("nfs")):
            self.assertEqual(self.feature.progress_view(self.ctx, CHAT, NOW), {})
        self.assertTrue(any("digest progress unreadable" in line for line in logs))


class ButlerTest(Case):
    """The butler reads the line first: its snapshot's 专项 and projects_list, and its rule to answer from it."""

    def test_the_snapshot_row_ends_with_the_line(self):
        self.job(T1, 2, "running", phase="整理对比表")
        self.brief({"title": "压测新版", "topics": [T1]}, {"title": "定上不上线"})
        row = butler.project_rows(self.state, CHAT, NOW)[PID]
        self.assertTrue(row.startswith(f"{PID} · 推理服务 · 在做"), row)
        self.assertTrue(row.endswith(" · 现在：T1209 整理对比表；下一步：定上不上线"), row)

    def test_a_line_that_changes_is_said_again(self):
        self.job(T1, 2, "running", phase="整理对比表")
        before = butler.project_rows(self.state, CHAT, NOW)
        self.job(T1, 2, "running", phase="写结论")
        after = butler.project_rows(self.state, CHAT, NOW)
        text = butler.render_snapshot({"waiting": {}, "result": {}, "running": {}, "opened": {}, "projects": after},
                                      {"projects": before}, full=False, at="11-29 21:30", receipts=True)
        self.assertIn("现在：T1209 写结论", text)

    def test_projects_list_says_the_line_not_the_last_note(self):
        self.job(T1, 2, "running", phase="整理对比表")
        self.change(lead_note="旧的一句")
        env = SimpleNamespace(state_dir=self.state, chat=lambda: CHAT)
        with mock.patch.object(butler_projects, "butler_only", return_value=None):
            answer = butler_projects.projects_list(env, SimpleNamespace(args={}))
        words = text(answer)
        self.assertIn("现在：T1209 整理对比表", words)
        self.assertNotIn("最近：旧的一句", words)

    def test_the_rule_and_the_tool_say_so(self):
        self.assertIn(prompts.PROGRESS_RULE, prompts.butler_rules())
        self.assertIn(prompts.PROGRESS_RULE, prompts.project_rules())
        for words in ("快照", "projects_list", "不要只为问进度", "project_send"):
            self.assertIn(words, prompts.PROGRESS_RULE)
        listed = butler_tool_specs.project_butler_tools((), first=True)
        self.assertIn(butler_tool_specs.LIST_NOTE_FIRST, listed[0]["description"])


class WebTest(Case):
    """The web page's project item carries the line (``progress``, v49), the same as the cards'."""

    def test_the_item_has_it(self):
        self.job(T1, 2, "running", phase="整理对比表")
        self.revisit(T1, NOW + 600)
        (item,) = Collector(SimpleNamespace(state_dir=self.state)).project_items(self.state, CHAT)
        line = item["data"]["progress"]
        self.assertEqual(set(line), {"state", "lead", "text", "next", "revisit_at", "revisit", "revisit_fired"})
        self.assertEqual((line["state"], line["lead"], line["text"], line["revisit_at"]), ("running", "现在", "T1209 整理对比表", NOW + 600))

    def test_the_checkpoints_next_step_reads_as_before(self):
        path = self.state / "cp.json"
        for step, said in (("跑完比延迟", {"next_step": "跑完比延迟"}), ("无。", {}), ("检查任务要求与已有状态", {})):
            path.write_text(json.dumps({"next_step": step}, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(checkpoint_fields({"checkpoint_path": str(path)}), said)


class SizesTest(unittest.TestCase):
    """The 看板's limits the 早晚汇总 is measured with are the ones a card takes (cards/board.py NODES, BYTES)."""

    def test_the_limits(self):
        self.assertLessEqual(board.NODES, CARD_NODES)
        self.assertLessEqual(board.BYTES, CARD_BYTES)


if __name__ == "__main__":
    unittest.main()
