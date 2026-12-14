"""网页工作台的设置页 (app/web_settings.py; app/web_ops.py ``settings``; app/web_sync.py's ``settings`` item, COVEY_WEB=1): the page reads the
设置 card's tabs as the card draws them, and the few changes it may make go through the card's own code, so the card shows them too (and a
change on the card shows on the page). Only the owner; the rows the owner kept to Feishu are refused; no redaction term leaves the machine."""
from __future__ import annotations

import json
import os
import time

FIXTURE = os.environ.get("COVEY_WEB_SETTINGS_FIXTURE", "")  # Writes the snapshot there (the page's local mirror uses it).
from unittest import mock

from support.world import UnifiedCase
from covey.app import butler_panel, web_settings, web_switch as web_switch_words
from covey.app.butler_env import ButlerEnv
from covey.app.web_ops import Ops
from covey.app.web_sync import WebSync
from covey.cards import butler_panel as cards
from covey.core import butler_settings as settings, groups as group_records, projects, redaction, web_sync
from covey.core.state import write_json
from covey.core.workspaces import config_path
from covey.core.defaults import RECOMMENDED



class WebSettingsTest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.app.runtime.access.remember_owner_chat("dm")
        write_json(config_path(self.ctx.state_dir), {"default": "project", "workspaces": {
            "project": str(self.work), "docs": str(self.root), "gone": str(self.root / "nope")}})
        settings.update(self.ctx.state_dir, enabled=True)
        self.env = ButlerEnv(runtime=self.app.runtime, topics=self.app.topics, messenger=self.app.messenger, voice=self.app.voice,
                             state_dir=self.ctx.state_dir, profile=self.ctx.profile, settings=self.app.settings_hub)
        self.ops = Ops(self.env)
        self.web = self.ops.web_settings

    def snap(self):
        return self.web.snapshot("dm")

    def row(self, tab, kind, data=None):
        data = (data or self.snap())["config"]  # 配置 (v22): its sections topic, main and review, and 更多.
        found = [r for r in (data[tab]["rows"] if tab in data else []) + data["more"] if r["kind"] == kind]
        self.assertEqual(len(found), 1, kind)
        return found[0]

    def op(self, operator="", **payload):
        """The page's ``settings`` op as Ops.run does it; ``operator``: someone the Bridge knows instead of the owner."""
        access = self.app.runtime.access
        with mock.patch.object(access, "owner_chat", return_value="oc_dm"), \
                mock.patch.object(self.app.runtime, "owner_open_id", operator or self.app.runtime.owner_open_id), \
                mock.patch.object(access, "is_owner", side_effect=lambda user, real=access.is_owner: real(user) and not operator):
            return self.ops.run({"kind": "settings", "op_id": "op1", "payload": payload})

    def test_the_tabs_are_the_cards_in_its_order_and_say_what_holds(self):
        data = self.snap()
        if FIXTURE:
            with open(FIXTURE, "w") as out:
                json.dump(data, out, ensure_ascii=False, indent=1)
        from covey.app.proxy_send import available
        # 设备 only with nodes; 代答 only where a sender is (an extension, covey_internal).
        # T619: the card's 配置 is one page here too, every section open (no card's size to keep to).
        self.assertEqual([t["label"] for t in data["tabs"]], ["配置", "工作区", "脱敏", "群聊"] + (["代答"] if available() else []))
        # Data contract v34: the operations this Covey does, so the page shows 收尾、停止 and 不对 only where they are done.
        self.assertTrue({"project_finish", "project_stop", "memory_undo", "recover", "topic_pin", "topic_archive", "quota_config"} <= set(data["ops"]))
        from covey.core import web_sync as core_web_sync
        self.assertEqual(core_web_sync.CONTRACT_VERSION, 62)
        if "contract" in data:
            self.assertEqual(data["contract"], 62)
        self.assertNotIn("nodes", data)
        config = data["config"]
        self.assertEqual([config[part]["title"] for part in ("topic", "main")], ["新话题", "管家"])
        self.assertNotIn("review", config)  # COVEY_REVIEW unset.
        self.assertTrue(config["summary"].startswith("新话题 "))
        topic = config["topic"]
        self.assertEqual([r["label"] for r in topic["rows"]][:1] + [r["label"] for r in topic["rows"]][-3:],
                         ["Harness", "工作区", "运行方式", "脱敏"])
        self.assertEqual(sorted(topic), ["note", "rows", "title"])  # v24: no 直接开工 row, start_note or trusted.
        self.assertEqual({r["label"]: r["line"] for r in topic["rows"]}.get("Harness"), 1)
        self.assertEqual({r["label"]: r["line"] for r in topic["rows"]}.get("工作区"), 2)
        self.assertTrue(all(r["editable"] for r in topic["rows"] + config["more"]))
        self.assertEqual(config["more"][0]["label"], "子 Agent")
        butler = config["main"]
        self.assertEqual([r["label"] for r in butler["rows"]][0], "Harness")
        self.assertEqual([r["label"] for r in butler["rows"]][-2:], ["压缩阈值", "私聊顶层的消息"])
        mode = butler["rows"][-1]
        self.assertEqual((mode["text"], mode["editable"]), ("交给管家", True))  # T554 2nd round: with a confirm on the page.
        self.assertEqual(mode["confirm"], {"topics": cards.MODE_CONFIRM})
        names = [w["name"] for w in data["workspace"]["items"]]
        self.assertEqual(names[0], "project")  # The default first, as on the card.
        gone = next(w for w in data["workspace"]["items"] if w["name"] == "gone")
        self.assertIn({"text": "目录不存在", "tone": "red"}, gone["tags"])
        self.assertEqual(data["groups"]["summary"], "还没有群")

    def test_the_review_section_is_the_cards_and_its_model_changes_on_the_page(self):
        """T619 (the owner, 2026-11-21: 也都设置成一样对齐): with COVEY_REVIEW=1 配置 has 独立复核 as the card does, its rows
        changed on the page through the card's code."""
        with mock.patch.dict(os.environ, {"COVEY_REVIEW": "1"}):
            review = self.snap()["config"]["review"]
            self.assertEqual((review["title"], review["note"]), ("独立复核", cards.REVIEW_NOTE))
            harness, = review["rows"]  # Picked by itself: the Harness row alone.
            self.assertEqual((harness["kind"], harness["current"], harness["editable"]), (cards.REVIEW_HARNESS, "", True))
            self.assertEqual(harness["options"][0]["text"], cards.REVIEW_AUTO)
            self.assertEqual(self.op(what="row", kind=cards.REVIEW_HARNESS, option="claude"),
                             ("done", "已保存：之后点的独立复核照这个来。"))
            chosen = settings.load(self.ctx.state_dir).review
            self.assertEqual((chosen.harness, chosen.model), ("claude", "claude-model"))
            self.assertEqual([r["kind"] for r in self.snap()["config"]["review"]["rows"]],
                             [cards.REVIEW_HARNESS, cards.REVIEW_PROVIDER, cards.REVIEW_MODEL, cards.REVIEW_EFFORT])
            self.assertIn("复核 ", self.snap()["config"]["summary"])
            self.assertEqual(self.op(what="row", kind=cards.REVIEW_HARNESS, option="")[0], "done")
            self.assertEqual(settings.load(self.ctx.state_dir).review, settings.ReviewModel())

    @mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"})
    def test_steward_profile_round_trip_and_model_are_independent(self):
        state = self.ctx.state_dir
        section = self.snap()["config"]["steward"]
        self.assertEqual([section[k] for k in ("name", "persona", "traits")], ["", "", ""])
        self.assertEqual([s["value"] for s in section["styles"]], ["", "库克", "肖特韦尔", "格鲁夫", "贝索斯", "芒格", "荀彧", "张良"])
        for style in section["styles"]:
            self.assertNotRegex(style["text"] + style["hint"], r"[A-Za-z\n]")
            self.assertTrue(style["hint"])
        self.assertEqual(self.op(what="row", kind=cards.STEWARD_HARNESS, option="codex")[0], "done")
        model = settings.load(state).steward
        values = dict(what="steward_profile", name=" \n子房\n", persona="张良", traits=" 先报\x00证据\n再说\u202e建议 ")
        self.assertEqual(self.op(**values)[0], "done")
        self.assertEqual(settings.load(state).steward, model)
        saved = json.loads(settings.path(state).read_text())
        self.assertNotIn("steward_profile", saved)
        self.assertNotIn("name", saved["lead"])
        self.assertEqual(saved["steward"]["name"], "子房")
        self.assertEqual(self.op(what="row", kind=cards.STEWARD_HARNESS, option="")[0], "done")
        current = self.snap()["config"]["steward"]
        self.assertEqual([current[k] for k in ("name", "persona", "traits")], ["子房", "张良", "先报证据 再说建议"])
        self.assertEqual(self.op(what="steward_profile", name="", persona="", traits="")[0], "done")
        self.assertEqual(settings.load(state).steward_profile.title, "幕僚长")

    @mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"})
    def test_bad_or_conflicting_names_and_untrusted_edits_do_not_change_settings(self):
        state = self.ctx.state_dir
        projects.create(state, projects.new_record(chat_id="oc_dm", name="看板"))
        good = dict(what="steward_profile", name="莫愁", persona="荀彧", traits="查" * 300)
        self.assertEqual(self.op(**good)[0], "done")
        saved = settings.path(state).read_bytes()
        for name in ("管家", "负责人", "专项负责人", "话题", "看板", "先别", "能否", "不要幕僚长", "跟进", "暂缓",
                     "莫", "莫要", "如何", "怎么", "问问", "稍后", "晚点", "如果", "建议", "何时", "谁来",
                     "子", "子 房", "子\t房", "子\r房", "子\n房", "子\r\n房", "无需", "无须", "还没", "尚未", "没有",
                     "禁止", "拒绝", "放弃", "撤销", "中止", "终止", "切莫", "待会", "之后", "以后", "明天", "下周",
                     "已经", "正在", "考虑", "试试", "评估", "可能", "也许", "或许", "你先", "我想问", "咱再", "明天再",
                     "「荀彧」", "@张良", "军师.*", ".*|管家", "Cook", "长" * 13, ["文若"]):
            with self.subTest(name=name):
                self.assertEqual(self.op(**{**good, "name": name})[0], "failed")
        for patch in ({"traits": "查" * 301}, {"persona": "不存在"}, {"persona": None}, {"operator": "other", "name": ""}):
            self.assertEqual(self.op(**{**good, **patch})[0], "failed")
        self.assertEqual(settings.path(state).read_bytes(), saved)

    def test_steward_section_edits_the_same_defaults_as_the_card(self):
        self.assertNotIn("steward", self.snap()["config"])
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            section = self.snap()["config"]["steward"]
            self.assertEqual(section["title"], "幕僚长")
            harness, = section["rows"]
            self.assertEqual(harness["options"][0], {"value": "", "text": "跟随专项负责人"})
            self.assertEqual(self.op(what="row", kind=cards.STEWARD_HARNESS, option="codex"),
                             ("done", butler_panel.SAVED[butler_panel.STEWARD]))
            rows = self.snap()["config"]["steward"]["rows"]
            self.assertEqual([r["key"] for r in rows], ["s_harness", "s_provider", "s_model", "s_effort"])
            self.assertTrue(all(r["editable"] for r in rows))
            effort = next(o["value"] for o in rows[-1]["options"] if o["value"] != rows[-1]["current"])
            self.assertEqual(self.op(what="row", kind=cards.STEWARD_EFFORT, option=effort)[0], "done")
            self.assertEqual(settings.load(self.ctx.state_dir).steward.effort, effort)
            self.assertEqual(settings.load(self.ctx.state_dir).lead, settings.LeadModel())
            self.assertEqual(self.op(what="row", kind=cards.STEWARD_HARNESS, option="")[0], "done")
            self.assertEqual(settings.load(self.ctx.state_dir).steward, settings.LeadModel())
            from covey.core.harness import HarnessCapabilities
            settings.update(self.ctx.state_dir, redaction=True)
            with mock.patch("covey.backends.dsh.bridge.DshBackend.capabilities",
                            lambda self, ctx: HarnessCapabilities(bridge_tools=True, redaction=False)):
                self.assertEqual(self.op(what="row", kind=cards.STEWARD_HARNESS, option="dsh"), ("failed", web_settings.GONE))
            self.assertEqual(settings.load(self.ctx.state_dir).steward, settings.LeadModel())

    def test_the_lead_section_is_the_cards_and_its_model_changes_on_the_page(self):
        """T700: with COVEY_PROJECTS=1 配置 has 专项负责人 as the card does (data contract v36 ``lead``), changed on the page
        through the card's code; without it there is none."""
        self.assertNotIn("lead", self.snap()["config"])
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            lead = self.snap()["config"]["lead"]
            self.assertEqual((lead["title"], lead["note"]), ("专项负责人", cards.LEAD_NOTE))
            harness, = lead["rows"]  # Following the butler: the Harness row alone.
            self.assertEqual((harness["kind"], harness["current"], harness["editable"]), (cards.LEAD_HARNESS, "", True))
            from covey.core.roster import CORE_HARNESSES  # An enabled extension's (covey_internal's MASO) may be among them.
            self.assertEqual([o["value"] for o in harness["options"] if not o["value"] or o["value"] in CORE_HARNESSES],
                             ["", "claude", "codex", "dsh", "pi", "agy"])
            self.assertEqual(self.op(what="row", kind=cards.LEAD_HARNESS, option="agy"),
                             ("done", butler_panel.SAVED[butler_panel.LEAD]))
            self.assertEqual(settings.load(self.ctx.state_dir).lead.harness, "agy")
            self.assertEqual([r["kind"] for r in self.snap()["config"]["lead"]["rows"]],
                             [cards.LEAD_HARNESS, cards.LEAD_PROVIDER, cards.LEAD_MODEL, cards.LEAD_EFFORT])
            self.assertIn("负责人 ", self.snap()["config"]["summary"])
            # One that cannot take the Bridge's tools is not offered (DeepSeek Harness made one for the test).
            from covey.core.harness import HarnessCapabilities
            with mock.patch("covey.backends.dsh.bridge.DshBackend.capabilities", lambda self, ctx: HarnessCapabilities()):
                self.assertEqual(self.op(what="row", kind=cards.LEAD_HARNESS, option="dsh"), ("failed", web_settings.GONE))
        self.assertEqual(self.op(what="row", kind=cards.LEAD_HARNESS, option="claude"), ("failed", web_settings.GONE))

    def test_a_row_changed_on_the_page_is_the_cards_change_and_shows_on_both(self):
        state, words = self.op(what="row", kind=cards.TOPIC_RUN_MODE, option="worktree")
        self.assertEqual((state, words), ("done", "已保存：之后新开的话题照这个来。"))
        self.assertEqual(settings.load(self.ctx.state_dir).topic_defaults.run_mode, "worktree")
        self.assertEqual(self.row("topic", cards.TOPIC_RUN_MODE)["current"], "worktree")
        state, words = self.op(what="row", kind=cards.COMPACT, option="100000")
        self.assertEqual((state, words), ("done", "已保存：管家下一轮起照这个来。"))
        self.assertEqual(settings.load(self.ctx.state_dir).compact_tokens, 100000)
        # Changed on the card: the page's next snapshot says it.
        settings.update(self.ctx.state_dir, compact_tokens=300000)
        self.assertEqual(self.row("main", cards.COMPACT)["current"], "300000")

    def test_rows_kept_to_feishu_an_option_gone_and_anyone_else_are_refused(self):
        self.assertEqual(self.op(what="row", kind=cards.MODE, option="topics"), ("failed", "改成每条直接开一个话题要先确认"))
        self.assertEqual(self.op(what="row", kind=cards.ENABLE, option="on"), ("failed", web_settings.READ_ONLY))
        self.assertEqual(self.op(what="row", kind=cards.TOPIC_WORKSPACE, option="nowhere"), ("failed", web_settings.GONE))
        self.assertEqual(self.op(operator="ou_other", what="row", kind=cards.TOPIC_RUN_MODE, option="worktree"),
                         ("failed", web_settings.OWNER_ONLY))
        self.assertEqual(self.op(what="nope", kind=cards.TOPIC_RUN_MODE), ("failed", "不认识的设置改动"))
        self.assertTrue(settings.load(self.ctx.state_dir).enabled)
        self.assertEqual(settings.load(self.ctx.state_dir).topic_defaults.run_mode, "direct")
        settings.update(self.ctx.state_dir, enabled=False)  # 纯话题: the butler's rows count for nothing.
        self.assertEqual(self.op(what="row", kind=cards.COMPACT, option="0")[0], "failed")
        self.assertEqual([r["kind"] for r in self.snap()["config"]["main"]["rows"]], [cards.MODE])

    def test_a_workspaces_use_the_retired_untrust_and_the_redaction_switches(self):
        self.assertEqual(self.op(what="note", workspace="docs", note="  文档 和 手册 "), ("done", "已保存。"))
        self.assertEqual(settings.load(self.ctx.state_dir).note("docs"), "文档 和 手册")
        self.assertEqual(next(w for w in self.snap()["workspace"]["items"] if w["name"] == "docs")["note"], "文档 和 手册")
        self.assertEqual(self.op(what="note", workspace="docs", note=""), ("done", "已保存。"))
        self.assertEqual(settings.load(self.ctx.state_dir).note("docs"), "")
        self.assertEqual(self.op(what="note", workspace="elsewhere", note="x"), ("failed", "没有这个工作区"))
        self.assertEqual(self.op(what="untrust", key="project|edit"), ("failed", "记住的工作区已下线：管家开的话题一律直接开工"))
        redaction.update_config(self.ctx.state_dir, lambda config: config["terms"].append(
            {"term": "Secretproj", "stand_in": "", "anywhere": False}))
        data = self.snap()["redaction"]
        self.assertEqual((data["terms"], data["ignore_case"]), (["Secretproj"], True))  # The owner, T567: the page edits the list.
        self.assertTrue(data["summary"].startswith("1 个词"))
        self.assertEqual(self.op(what="redaction", name="restore", on=False), ("done", "「回复还原」关掉了。"))
        self.assertFalse(redaction.load_config(self.ctx.state_dir)["restore"])
        self.assertFalse(next(s for s in self.snap()["redaction"]["switches"] if s["name"] == "restore")["on"])

    def test_terms_are_added_and_removed_at_once_and_the_receipt_names_none(self):
        def terms():
            return [row["term"] for row in redaction.load_config(self.ctx.state_dir)["terms"]]

        redaction.save_config(self.ctx.state_dir, {"terms": [  # An older version saved a stand-in of the owner's own.
            {"term": "Old Project", "stand_in": "", "anywhere": False}, {"term": "legacy", "stand_in": "ZQ-77", "anywhere": False}]})
        state, words = self.op(what="terms", add=["Blue Harbor 二期", " ACME Corp ", "", "blue harbor 二期", "LEGACY"],
                               remove=["old project", "gone already"])
        self.assertEqual((state, words), ("done", "已保存：加 2 个、删 1 个（2 个已在词表里，1 个已经不在词表里）。下一轮起生效。"))
        self.assertEqual(terms(), ["legacy", "Blue Harbor 二期", "ACME Corp"])
        self.assertNotIn("ZQ-77", json.dumps(self.snap()["redaction"], ensure_ascii=False))  # Never a stand-in.
        # A term written again in another case: removed first, then added.
        self.assertEqual(self.op(what="terms", add=["Acme Corp"], remove=["ACME Corp"])[1], "已保存：加 1 个、删 1 个。下一轮起生效。")
        self.assertEqual(terms(), ["legacy", "Blue Harbor 二期", "Acme Corp"])
        # One term the list cannot take saves nothing, and the words say which by its place, not by itself.
        state, words = self.op(what="terms", add=["Fine term", "X", "a => b", "Y"], remove=["legacy"])
        self.assertEqual(state, "failed")
        self.assertEqual(words, "没有保存：新加的第 2、4 个词原词至少要 2 个字；新加的第 3 个词替身词自动生成，不用写 =>")
        self.assertEqual(terms(), ["legacy", "Blue Harbor 二期", "Acme Corp"])
        self.assertEqual(self.op(what="terms", add=[], remove=[]), ("done", "没有变化"))
        self.assertEqual(self.op(what="terms", add="Fine term", remove=[]), ("failed", web_settings.TERMS_SHAPE))
        self.assertEqual(self.op(operator="ou_other", what="terms", add=["Fine term"], remove=[]),
                         ("failed", web_settings.OWNER_ONLY))
        redaction.config_path(self.ctx.state_dir).write_text('{"terms": [{"term": "Leaky", "stand_in": ""}, '
                                                             '{"term": "leaky", "stand_in": ""}]}')
        self.assertEqual(self.op(what="terms", add=["Fine term"], remove=[]), ("failed", web_settings.TERMS_UNREADABLE))
        data = json.dumps(self.snap()["redaction"], ensure_ascii=False)
        self.assertIn("error", data)
        self.assertNotIn("eaky", data)

    def test_a_group_is_turned_off_and_on_by_a_key_that_is_no_chat_id(self):
        chat = "oc_group0123456789"
        group_records.save_group(self.ctx.state_dir, chat, lambda record: {**record, "chat_id": chat, "active": True, "external": False})
        data = self.snap()["groups"]
        item, = data["items"]
        self.assertNotIn(chat, json.dumps(data))
        self.assertEqual((item["state"]["text"], item["switch"]), ("已启用", "off"))
        self.assertEqual(self.op(what="group", group=item["key"], on=False)[0], "done")
        self.assertFalse(self.app.runtime.access.group(chat).get("active"))
        self.assertEqual(self.snap()["groups"]["items"][0]["switch"], "on")
        self.assertEqual(self.op(what="group", group="nope", on=True), ("failed", "没有这个群的记录了"))

    def test_the_push_sends_the_item_once_and_again_after_a_change(self):
        with mock.patch.dict(os.environ, {web_sync.ENV: "1"}):
            sync = WebSync(self.app.runtime, self.env)
            first = sync.settings_items("dm", 0.0, False)
            self.assertEqual([(i["type"], i["key"]) for i in first], [("settings", "settings")])
            self.assertEqual(sync.settings_items("dm", 1.0, False), [])  # Nothing changed, no full look.
            settings.update(self.ctx.state_dir, compact_tokens=0)  # The card wrote main-thread.json.
            again = sync.settings_items("dm", 2.0, False)
            self.assertNotEqual(again[0]["rev"], first[0]["rev"])
            self.assertEqual(sync.settings_items("dm", 3.0, True)[0]["rev"], again[0]["rev"])  # A full look: the same rev.
            redaction.update_config(self.ctx.state_dir, lambda config: config["terms"].append(  # The card added a term.
                {"term": "Fresh term", "stand_in": "", "anywhere": False}))
            third, = sync.settings_items("dm", 4.0, False)
            self.assertEqual(third["data"]["redaction"]["terms"], ["Fresh term"])
            from covey.app.launch_models import refresh_catalog
            app = self.app.apps[self.app.topics.default]
            with mock.patch.object(app.backend, "refresh_model_catalog", return_value={"replacement": {
                    "display_name": "Replacement", "supported_reasoning_levels": [
                        {"effort": "high", "provider": "replacement"}], "default_reasoning_level": "high"}}):
                refresh_catalog(app, app.harness.context)
            catalog_update, = sync.settings_items("dm", 5.0, False)
            self.assertIn(f"{self.app.topics.default}:replacement",
                          [model["key"] for model in catalog_update["data"]["launch"]["models"]])

    def test_a_change_from_the_page_is_pushed_before_its_ack_and_one_on_the_card_within_a_second(self):
        """2026-11-19 T554 on the live page: the push thread's full look took minutes, so the page's own change came back 3 min 40 s later
        and a second click on the old option did nothing. The inbox thread posts the settings itself, before the ack."""
        with mock.patch.dict(os.environ, {web_sync.ENV: "1"}):
            sync = WebSync(self.app.runtime, self.env)
        calls, outbox = [], [{"seq": 1, "op_id": "op-1", "kind": "settings", "topic_key": "", "project_key": "",
                              "payload": {"what": "row", "kind": cards.TOPIC_RUN_MODE, "option": "worktree"}}]

        def request(method, path, body=None):
            calls.append((path.split("?")[0], body))
            return {"items": outbox} if path.startswith("/sync/inbox") else {"ok": True}

        sync.client.request = request
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            sync.inbox_once()
            paths = [path for path, _ in calls]
            self.assertEqual(paths, ["/sync/inbox", "/sync/upsert", "/sync/ack"])
            pushed, = calls[1][1]["items"]
            run_mode, = [r for r in pushed["data"]["config"]["topic"]["rows"] if r["kind"] == cards.TOPIC_RUN_MODE]
            self.assertEqual(run_mode["current"], "worktree")
            outbox.clear()
            calls.clear()
            sync.inbox_once()  # Nothing changed: no post.
            self.assertEqual([path for path, _ in calls], ["/sync/inbox"])
            settings.update(self.ctx.state_dir, subagents="same")  # The card wrote main-thread.json.
            sync.inbox_once()  # An empty poll reads no file now (T673: the inbox stuck 60 s on these stats).
            self.assertEqual([path for path, _ in calls], ["/sync/inbox", "/sync/inbox"])
            sync.last_full = time.time()  # No pass due: the pass thread's step looks at the settings' files alone.
            sync.pass_once()
            self.assertEqual([path for path, _ in calls][2:], ["/sync/upsert"])

    # -- T554 second round (2026-11-19): what the page could only look at -------------------------------------------------------

    def test_the_private_chat_mode_and_the_butlers_redaction_change_on_the_page(self):
        self.assertEqual(self.op(what="row", kind=cards.MODE, option="topics", confirm=True),
                         ("done", butler_panel.MODE_NOTICES[False]))
        self.assertFalse(settings.load(self.ctx.state_dir).enabled)
        mode, = self.snap()["config"]["main"]["rows"]
        self.assertTrue(mode["editable"])  # 纯话题: the row that turns the butler on again.
        self.assertEqual(self.op(what="row", kind=cards.MODE, option="agent"), ("done", butler_panel.MODE_NOTICES[True]))
        self.assertTrue(settings.load(self.ctx.state_dir).enabled)
        self.assertEqual(self.op(what="row", kind=cards.REDACTION, option="off")[0], "done")

    def test_workspaces_added_by_path_removed_and_pruned_as_on_the_card(self):
        extra = self.root / "extra"
        extra.mkdir()
        self.assertEqual(self.op(what="workspace_add", path=str(extra)), ("done", "已添加工作区 extra"))
        self.assertEqual(self.op(what="workspace_add", path=str(extra)), ("done", "该目录已在列表中：extra"))
        self.assertEqual(self.op(what="workspace_add", path=str(self.root / "nowhere"))[0], "failed")
        self.assertEqual(self.op(what="workspace_add", path="relative/dir")[0], "failed")
        data = self.snap()["workspace"]
        self.assertEqual(data["missing"], 1)  # "gone"
        self.assertFalse(next(w for w in data["items"] if w["name"] == "project")["removable"])  # The default.
        self.assertEqual(self.op(what="workspace_remove", workspace="project")[0], "failed")
        self.assertEqual(self.op(what="workspace_remove", workspace="extra"), ("done", "已从列表移除 extra，磁盘目录未删除"))
        self.assertTrue(extra.is_dir())
        self.assertEqual(self.op(what="workspace_prune"), ("done", "已从列表移除 1 项，磁盘目录未删除"))
        self.assertEqual(sorted(w["name"] for w in self.snap()["workspace"]["items"]), ["docs", "project"])

    def test_free_talk_only_tighter_on_the_page(self):
        chat = "oc_group0123456789"
        group_records.save_group(self.ctx.state_dir, chat, lambda record: {**record, "chat_id": chat, "active": True,
                                                                            "external": False, "free_talk": "all"})
        with mock.patch.dict(os.environ, {"COVEY_GROUP_ALL_MESSAGES": "1"}):
            item, = self.snap()["groups"]["items"]
            self.assertEqual(item["free_mode"], "all")
            self.assertEqual([c["value"] for c in item["free_choices"]], ["", "owner"])
            self.assertEqual(self.op(what="free", group=item["key"], mode="all")[0], "failed")
            self.assertEqual(self.op(what="free", group=item["key"], mode="owner")[0], "done")
            self.assertEqual(self.app.runtime.access.group(chat).get("free_talk"), "owner")
        self.assertEqual(self.op(what="free", group=item["key"], mode="")[0], "failed")  # Without 免@ in this deployment.

    def test_nodes_added_by_ssh_off_the_inbox_and_removed(self):
        from covey.app import web_panels
        from covey.core import nodes
        ran = []
        gateway = mock.Mock(tls=mock.Mock(spki="pin"), address="hub:7443")
        panel = mock.Mock(gateway=gateway, ssh_join=lambda alias, args, command: ran.append((alias, args, command)) or f"✅ {alias} 已装好")
        ctx = self.web.context()
        started = []
        with mock.patch.object(nodes, "open_join", return_value="tok") as opened:
            words = web_panels.node_add(ctx, panel, {"name": "box1", "ssh": "me@box1 -p 22"}, start=started.append)
        self.assertIn("正在经 ssh 登上 box1", words)
        opened.assert_called_once_with(ctx.state_dir, "box1", "box1", via="ssh")
        self.assertEqual(web_panels.read_joins(ctx.state_dir)["box1"]["state"], "joining")
        self.assertEqual(ran, [])  # Not in the inbox's thread.
        started[0]()
        self.assertEqual(ran[0][1], ["me@box1", "-p", "22"])
        self.assertEqual(web_panels.read_joins(ctx.state_dir)["box1"]["state"], "done")
        with self.assertRaisesRegex(ValueError, "只能经 ssh"):
            web_panels.node_add(ctx, panel, {"name": "box2", "ssh": ""})
        with self.assertRaisesRegex(ValueError, "本机执行命令"):
            web_panels.node_add(ctx, panel, {"name": "box2", "ssh": "-oProxyCommand=sh me@x"})
        with self.assertRaisesRegex(ValueError, "本机不能移除"):
            web_panels.node_remove(ctx, panel, {"alias": nodes.LOCAL})
        with mock.patch.object(nodes, "revoke", return_value=True):
            self.assertIn("已移除 box1", web_panels.node_remove(ctx, panel, {"alias": "box1"}))
        gateway.revoke_now.assert_called_once_with("box1")
        self.assertEqual(web_panels.node_row({"alias": "box1", "title": "box1", "line": "🟠 box1 · CPU 3% · 内存 90%", "local": False}),
                         {"alias": "box1", "title": "box1", "dot": "tight", "line": "CPU 3% · 内存 90%", "grey": "", "local": False})

    def test_the_proxy_changes_are_the_cards(self):
        from covey.app import web_panels
        from covey.cards import proxy_panel as proxy_cards
        commands = mock.Mock(cmd_disable=lambda *a: "代答已关闭", set_paused=lambda ctx, key, paused: f"{key} paused={paused}")
        proxy = mock.Mock(commands=commands, settings=lambda ctx: {"enabled": True})
        panel = mock.Mock(proxy=proxy, pick=lambda ctx, kind, option: "⚠️ 这个模型已不在可选目录中，请重新选择。")
        ctx = self.web.context()
        self.assertEqual(web_panels.proxy_change(ctx, panel, {"op": "disable"}), "代答已关闭")
        self.assertEqual(web_panels.proxy_change(ctx, panel, {"op": "enable"}), "代答已经是开启的")
        with self.assertRaisesRegex(ValueError, "不在可选目录"):
            web_panels.proxy_change(ctx, panel, {"op": "row", "kind": proxy_cards.TIER_MODEL, "option": "x"})
        with self.assertRaisesRegex(ValueError, "白名单里已经没有"):
            web_panels.proxy_change(ctx, panel, {"op": "pause", "contact": "nobody"})

    def test_the_usage_item_is_the_cards_count(self):
        from covey.app import weekly_usage
        with mock.patch.object(weekly_usage, "summarize", wraps=weekly_usage.summarize) as summarize:
            found = self.web.usage(now=1_800_000_000)
        summarize.assert_called_once()
        self.assertEqual((found["days"], found["tasks"]), (weekly_usage.WINDOW_DAYS, 0))
        # v24: the same count by local day and by the page's ranges, for its 用量 page.
        self.assertEqual(len(found["history"]["days"]), weekly_usage.HISTORY_DAYS)
        self.assertEqual([span["days"] for span in found["history"]["spans"]], list(weekly_usage.SPANS))
        json.dumps(found)  # Pushed as JSON: no Counter left.
        with mock.patch.dict(os.environ, {web_sync.ENV: "1"}):
            sync = WebSync(self.app.runtime, self.env)
        self.assertEqual([i["key"] for i in sync.settings_items("oc_dm", 0.0, True)], ["settings", "usage"])
        self.assertEqual([i["key"] for i in sync.settings_items("oc_dm", 1.0, False)], [])

    def test_dismiss_on_the_page_takes_the_topic_off_the_board_as_the_card_does(self):
        from support.records import write_topic
        from covey.app import overview, pins
        topic = "e" * 32
        write_topic(self.ctx.state_dir, topic_id=topic, chat_id="oc_dm", harness_id="claude", topic_number=9)

        def run(**row):
            with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
                return self.ops.run({"kind": "dismiss", "op_id": "op9", "payload": {}, **row})

        with mock.patch.object(overview, "dismissable", return_value=False):
            self.assertEqual(run(topic_key=topic)[0], "failed")
        with mock.patch.object(overview, "dismissable", return_value=True):
            self.assertEqual(run(topic_key=topic), ("done", "已从看板拿掉"))
            self.assertEqual(run(topic_key=topic), ("done", "已经拿掉了"))
            self.assertEqual(run(topic_key="f" * 32)[0], "failed")
        record = json.loads(pins.record_path(self.ctx.state_dir, "oc_dm").read_text())
        self.assertIn(topic, record["dismissed"])

    def test_the_proxy_pages_model_rows_are_the_pages_to_change(self):
        """2026-11-19 live: the rows came out read only (the 设置 rows' EDITABLE knows no 代答 kind)."""
        from covey.app import web_panels
        from covey.cards import proxy_panel as proxy_cards
        from covey.cards.launch_config import Setting
        proxy = mock.Mock(settings=lambda ctx: {"enabled": True, "user_profile": "me"}, web_login=mock.Mock(login_seen=(True, 1.0)),
                          web=mock.Mock(problems=lambda ctx, settings: []))
        panel = mock.Mock(proxy=proxy, current=lambda settings, choices: None)
        rows = [Setting("p_model", "模型", proxy_cards.TIER_MODEL, "m1", [("m1", "M1"), ("m2", "M2")])]
        with mock.patch("covey.app.launch_models.available_models", return_value={}), \
                mock.patch("covey.cards.proxy_panel.model_rows", return_value=rows):
            data = web_panels.proxy_tab(self.web.context(), panel, web_settings.row, web_settings.LIMIT)
        self.assertEqual([(r["kind"], r["editable"]) for r in data["rows"]], [(proxy_cards.TIER_MODEL, True)])
        self.assertTrue(data["login_ok"])

    # -- 网页开新话题 (data contract v16, T554 round three) -----------------------------------------------------------

    def test_the_launch_catalog_is_the_launch_cards_reading(self):
        data = self.snap()["launch"]
        if FIXTURE:
            with open(FIXTURE.replace(".json", "-launch.json"), "w") as out:
                json.dump(data, out, ensure_ascii=False, indent=1)
        keys = [m["key"] for m in data["models"]]
        self.assertIn(data["preselect"]["model"], keys)
        for model in data["models"]:
            self.assertIn(model["start_budget"], [b["value"] for b in model["budgets"]], model["key"])
            # The budgets by name, as the 设置 card lists them (T615): no 推荐, no 模型原生默认; the default one is a level too.
            self.assertNotIn(RECOMMENDED, [b["value"] for b in model["budgets"]], model["key"])
            self.assertNotIn("推荐", " ".join(b["text"] for b in model["budgets"]), model["key"])
            self.assertIn(model["default_budget"], [b["value"] for b in model["budgets"]], model["key"])
            self.assertTrue(model["harness_title"])
        chosen = next(m for m in data["models"] if m["key"] == data["preselect"]["model"])
        self.assertIn(data["preselect"]["effort"], [b["value"] for b in chosen["budgets"]])
        self.assertEqual(data["preselect"]["workspace"], "project")
        self.assertEqual([w["name"] for w in data["workspaces"]][0:1] and sorted(w["name"] for w in data["workspaces"]),
                         ["docs", "gone", "project"])
        self.assertEqual([r["value"] for r in data["run_modes"]], ["direct", "worktree"])
        self.assertFalse(any("exec_node" in row for row in data["workspaces"]))
        targets = self.root / "exec_targets.json"
        write_json(targets, {"other": {"workdir": str(self.work), "node": "build-box",
                                      "relay_url": "http://127.0.0.1:18765", "key_file": "test.key"}})
        with mock.patch.dict(os.environ, COVEY_EXEC_TARGETS=str(targets)):
            spaces = {w["name"]: w for w in self.snap()["launch"]["workspaces"]}
            self.assertEqual(spaces["project"]["exec_node"], "build-box")
            self.assertEqual(spaces["project"]["harnesses"], ["agy", "claude", "codex"])
            self.assertNotIn("exec_node", spaces["docs"])

    def launch(self, op_id="op-l1", **payload):
        access = self.app.runtime.access
        with mock.patch.object(access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "launch", "op_id": op_id, "payload": payload})

    def test_steward_launch_rejected_before_card_or_topic(self):
        from covey.core import projects

        state = self.ctx.state_dir
        group = projects.new_record(chat_id="oc_dm", name="幕僚长")
        projects.create(state, {**group, "coordinating": {}})
        model = self.snap()["launch"]["models"][-1]
        sent = self.app.messenger.create_and_send_card = mock.Mock(return_value=("card1", "om_root1"))
        before = set((state / "topics").glob("*/topic.json"))
        status, words = self.launch(text="不该开", project_key=group["id"], model=model["key"],
                                    effort=model["start_budget"], workspace="docs", run_mode="direct", redaction="off")
        self.assertNotEqual(status, "done")
        self.assertIn("幕僚长", words)
        sent.assert_not_called()
        self.assertFalse((state / "web" / "launches" / "op-l1.json").exists())
        self.assertEqual(set((state / "topics").glob("*/topic.json")), before)

    def test_a_launch_from_the_page_opens_a_topic_that_starts_at_once_and_is_remembered(self):
        from covey.app.launch import launch_defaults
        from covey.core.jobs import find_job_record
        catalog = self.snap()["launch"]
        model = catalog["models"][-1]
        sent = []
        self.app.messenger.create_and_send_card = mock.Mock(side_effect=lambda *a, **k: (sent.append(a[2]), ("card1", "om_root1"))[1])
        state, words = self.launch(text="把账单整理一下\n第二行", model=model["key"], effort=model["start_budget"], workspace="docs",
                                   run_mode="direct", redaction="off")
        self.assertEqual(state, "done", words)
        self.assertRegex(words, r"已开 .*「把账单整理一下」：直接开工")
        record = json.loads((self.ctx.state_dir / "web" / "launches" / "op-l1.json").read_text())
        topic = json.loads((self.ctx.state_dir / "topics" / record["topic_id"] / "topic.json").read_text())
        self.assertEqual((topic["harness_id"], topic["workspace_name"], topic["origin"]["kind"]),
                         (model["harness"], "docs", "web"))
        job = find_job_record(self.ctx.state_dir, "web-op-l1")
        self.assertEqual(job["topic_id"], record["topic_id"])
        self.assertEqual(launch_defaults(self.ctx.state_dir, "oc_dm")["model_choice"], model["key"])
        self.assertEqual(self.snap()["launch"]["preselect"]["model"], model["key"])  # The next one preselects it.
        # The same operation again: the same topic, nothing sent again.
        self.assertEqual(self.launch(text="把账单整理一下", model=model["key"], effort=model["start_budget"], workspace="docs"),
                         ("done", words))
        self.assertEqual(len(sent), 1)

    def test_a_launch_with_files_gives_the_first_turn_its_attachments_and_one_that_cannot_be_taken_opens_nothing(self):
        """T616 21:46 (data contract v25): the new-topic page's + and pasted screenshots go with the first turn, as a say's files do."""
        import base64
        from covey.core.jobs import find_job_record
        from covey.app.web_push_client import WebError
        model = self.snap()["launch"]["models"][0]
        uploads = {"a" * 32: ("图.png", "image/png", b"png-bytes"), "b" * 32: ("计划.md", "text/markdown", "- 一\n".encode())}

        def fetch(method, path):
            query = dict(part.split("=", 1) for part in path.split("?", 1)[1].split("&"))
            if query["id"] not in uploads:
                raise WebError("http 404", 404)
            name, mime, data = uploads[query["id"]]
            if path.startswith("/sync/upload/part"):
                return {"n": 0, "data": base64.b64encode(data).decode()}
            return {"id": query["id"], "name": name, "mime": mime, "size": len(data), "parts": 1, "done": True}
        self.ops.fetch = fetch
        sent = []
        self.app.messenger.create_and_send_card = mock.Mock(side_effect=lambda *a, **k: (sent.append(a[2]), ("card1", "om_rootf"))[1])
        base = dict(text="看看这两个", model=model["key"], effort=model["start_budget"], workspace="docs", run_mode="direct", redaction="off")
        state, words = self.launch("op-lf0", **base, files=[{"id": "c" * 32, "name": "过期.pdf", "mime": "application/pdf"}])
        self.assertEqual((state, words), ("failed", "附件 过期.pdf 取不到：已过期或没传完"))
        self.assertEqual(sent, [])  # Nothing opened.
        state, words = self.launch("op-lf1", **base, files=[{"id": "a" * 32, "name": "图.png", "mime": "image/png"},
                                                            {"id": "b" * 32, "name": "计划.md", "mime": "text/markdown"}])
        self.assertEqual(state, "done", words)
        record = json.loads((self.ctx.state_dir / "web" / "launches" / "op-lf1.json").read_text())
        media = self.ctx.state_dir / "topics" / record["topic_id"] / "incoming_media"
        saved = sorted(media.iterdir())
        self.assertEqual([p.read_bytes() for p in saved], [b"png-bytes", "- 一\n".encode()])
        job = find_job_record(self.ctx.state_dir, "web-op-lf1")
        history = (self.ctx.state_dir / "topics" / record["topic_id"] / "history.jsonl").read_text()
        self.assertIn("收到的附件（已下载到本地）", history)
        self.assertIn(str(saved[0]), history)
        self.assertEqual(job["topic_id"], record["topic_id"])
        self.assertFalse((self.ctx.state_dir / "web" / "launches" / "op-lf1.files").exists())  # Moved, and the empty folder gone.

    def test_a_launch_is_checked_as_the_cards_start_checks_it(self):
        model = self.snap()["launch"]["models"][0]
        base = dict(text="x", model=model["key"], effort=model["start_budget"], workspace="docs", run_mode="direct")
        self.assertEqual(self.launch("op-b1", **{**base, "model": "nope:none"}), ("failed", "这个模型已不在可选目录中，请重新选"))
        self.assertEqual(self.launch("op-b2", **{**base, "effort": "nope"}), ("failed", "这个模型没有这一档思考预算，请重新选"))
        self.assertEqual(self.launch("op-b3", **{**base, "workspace": "elsewhere"}), ("failed", "没有登记工作区「elsewhere」，请重新选"))
        self.assertEqual(self.launch("op-b4", **{**base, "text": " "}), ("failed", "要先写这个话题做什么"))
        if not model["redaction"]:
            self.assertEqual(self.launch("op-b5", **{**base, "redaction": "on"}), ("failed", "这个模型不能脱敏"))
        targets = self.root / "exec_targets.json"
        write_json(targets, {"build-box": {"workdir": str(self.root), "relay_url": "http://127.0.0.1:18765",
                                           "key_file": "test.key", "harnesses": ["agy", "claude"]}})
        with mock.patch.dict(os.environ, COVEY_EXEC_TARGETS=str(targets)):
            models = self.snap()["launch"]["models"]
            other = next(m for m in models if m["harness"] not in ("agy", "claude"))
            status, reason = self.launch("op-b6", text="x", workspace="docs", model=other["key"], effort=other["start_budget"])
            self.assertEqual(status, "failed")
            self.assertIn("远端执行 build-box 只能使用 Antigravity / Claude Code 和原目录", reason)
            claude_model = next((m for m in models if m["harness"] == "claude"), None)
            if claude_model is not None:
                self.app.messenger.create_and_send_card = mock.Mock(return_value=("card-rc", "om_root_rc"))
                ok_status, ok_words = self.launch(
                    "op-b7", text="远端测试", workspace="docs",
                    model=claude_model["key"], effort=claude_model["start_budget"], run_mode="direct",
                )
                self.assertEqual(ok_status, "done", ok_words)
        # Default target (without explicit harnesses restriction) also allows Codex.
        write_json(targets, {"build-box": {"workdir": str(self.root), "relay_url": "http://127.0.0.1:18765",
                                           "key_file": "test.key"}})
        with mock.patch.dict(os.environ, COVEY_EXEC_TARGETS=str(targets)):
            models = self.snap()["launch"]["models"]
            codex_model = next((m for m in models if m["harness"] == "codex"), None)
            if codex_model is not None:
                self.app.messenger.create_and_send_card = mock.Mock(return_value=("card-rx", "om_root_rx"))
                ok_status, ok_words = self.launch(
                    "op-b8", text="Codex 远端测试", workspace="docs",
                    model=codex_model["key"], effort=codex_model["start_budget"], run_mode="direct",
                )
                self.assertEqual(ok_status, "done", ok_words)

    def test_the_topic_a_launch_opened_is_built_on_the_next_push(self):
        """2026-11-20 live (T576): the page waited over a minute for the topic it had just opened; the inbox now touches it."""
        model = self.snap()["launch"]["models"][0]
        self.app.messenger.create_and_send_card = mock.Mock(return_value=("card1", "om_root9"))
        with mock.patch.dict(os.environ, {web_sync.ENV: "1"}):
            sync = WebSync(self.app.runtime, self.env)
        outbox = [{"seq": 1, "op_id": "op-l9", "kind": "launch", "topic_key": "", "project_key": "",
                   "payload": {"text": "看一眼", "model": model["key"], "effort": model["start_budget"], "workspace": "docs",
                               "run_mode": "direct", "redaction": "off"}}]
        sync.client.request = lambda method, path, body=None: {"items": outbox} if path.startswith("/sync/inbox") else {"ok": True}
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            sync.inbox_once()
        record = json.loads((self.ctx.state_dir / "web" / "launches" / "op-l9.json").read_text())
        self.assertIn(record["topic_id"], sync.collector.dirty)

    # -- 网页换配置 (data contract v21, T616): the topic page's 工作区 · Harness · 模型 line is 🔁 换配置 ------------------------

    def opened(self, model, done=True):
        """A topic the page opened with ``model`` in 'docs', its first task done (else queued); (topic id, its topic.json path)."""
        from covey.core.jobs import find_job_record, upsert_job_record
        self.app.messenger.create_and_send_card = mock.Mock(return_value=("card1", "om_root1"))
        state, words = self.launch("op-s0", text="整理账单", model=model["key"], effort=model["start_budget"], workspace="docs",
                                   run_mode="direct", redaction="off")
        self.assertEqual(state, "done", words)
        job = find_job_record(self.ctx.state_dir, "web-op-s0")
        if done:
            upsert_job_record(self.ctx.state_dir, job["key"], status="done")
        topic = job["topic_id"]
        return topic, self.ctx.state_dir / "topics" / topic / "topic.json"

    def switch(self, topic, op_id="op-s1", **payload):
        """The page's ``switch``; the first task's job is no longer in the in-memory queue (it ran)."""
        access = self.app.runtime.access
        with mock.patch.object(access, "owner_chat", return_value="oc_dm"), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            return self.ops.run({"kind": "switch", "op_id": op_id, "topic_key": topic, "payload": payload})

    def test_a_switch_from_the_page_rebinds_the_topic_and_says_so_in_feishu(self):
        from covey.app import web_switch
        models = self.snap()["launch"]["models"]
        first = models[0]
        other = next(m for m in models if m["key"] != first["key"])
        topic, path = self.opened(first)
        before = json.loads(path.read_text())
        config = web_switch.topic_config(before)
        self.assertEqual((config["model"], config["workspace"], config["run_mode"]), (first["key"], "docs", "direct"))
        replies = []
        for app in self.app.topics.apps.values():
            app.messenger.reply = mock.Mock(side_effect=lambda *a, **k: replies.append(a[2]))
        self.assertEqual(self.switch(topic, op_id="op-s9", **config), ("failed", "配置没有变化"))
        state, words = self.switch(topic, model=other["key"], effort=other["start_budget"], work_mode="", workspace="project",
                                   run_mode="direct", redaction="off")
        self.assertEqual(state, "done", words)
        self.assertRegex(words, r"^已换配置：.* → .*；工作区 docs → project，下一句话起由新会话接着做$")
        after = json.loads(path.read_text())
        self.assertEqual((after["harness_id"], after["workspace_name"], after["binding_revision"]),
                         (other["harness"], "project", before.get("binding_revision", 1) + 1))
        self.assertEqual(len(replies), 1)
        self.assertIn("🔁 已换配置", replies[0])
        self.assertEqual(web_switch.topic_config(after)["model"].split(":")[0], other["harness"])

    def test_a_switch_is_refused_while_a_task_runs_for_a_new_worktree_and_for_choices_not_offered(self):
        model = self.snap()["launch"]["models"][0]
        topic, _ = self.opened(model, done=False)
        base = dict(model=model["key"], effort=model["start_budget"], workspace="docs", run_mode="direct", redaction="off")
        self.assertEqual(self.switch(topic, "op-r1", **{**base, "run_mode": "worktree"}), ("failed", web_switch_words.WORKTREE_ON_CARD))
        self.assertEqual(self.switch(topic, "op-r2", **{**base, "model": "nope:none"}), ("failed", "这个模型已不在可选目录中，请重新选"))
        self.assertEqual(self.switch(topic, "op-r3", **{**base, "workspace": "elsewhere"}), ("failed", "没有登记工作区「elsewhere」，请重新选"))
        self.assertEqual(self.switch("f" * 32, "op-r4", **base)[0], "failed")
        state, words = self.switch(topic, "op-r5", **{**base, "workspace": "project"})
        self.assertEqual(state, "failed")
        self.assertIn("还有任务在排队或执行，请先停止", words)
        with mock.patch.object(self.app.runtime.access, "is_owner", return_value=False):
            self.assertEqual(self.switch(topic, "op-r6", **base), ("failed", "只有主人能换配置"))

    def test_settings_snapshot_exposes_degraded_worker_health_and_clears_on_recovery(self):
        self.assertNotIn("worker_health", self.snap())
        before_stamp = self.web.stamps()
        self.app.runtime.worker_health["scheduled-topics"] = {
            "name": "scheduled-topics",
            "state": "retrying",
            "consecutive_failures": 5,
            "total_failures": 5,
            "backoff_seconds": 80,
            "last_error": "AttributeError",
            "last_failed_at": 1700000000.0,
            "last_started_at": 1700000000.0,
        }
        after_stamp = self.web.stamps()
        self.assertNotEqual(before_stamp, after_stamp)
        snap = self.snap()
        self.assertEqual(len(snap.get("worker_health") or ()), 1)
        self.assertEqual(snap["worker_health"][0]["name"], "scheduled-topics")
        self.assertEqual(snap["worker_health"][0]["backoff_seconds"], 80)

        self.app.runtime.worker_health["scheduled-topics"]["consecutive_failures"] = 0
        self.app.runtime.worker_health["scheduled-topics"]["state"] = "ok"
        self.app.runtime.worker_health["scheduled-topics"]["backoff_seconds"] = 0
        self.assertNotIn("worker_health", self.snap())

    def test_settings_snapshot_exposes_project_memory_health_and_updates_stamp(self):
        from covey.core import project_memory, projects
        self.assertNotIn("project_memory_health", self.snap())
        before_stamp = self.web.stamps()
        now = time.time()
        rec = projects.new_record(chat_id="dm", name="结项待归档", project_id="p00021", now=now - 3 * 86400)
        rec["state"] = projects.DONE
        projects.create(self.ctx.state_dir, rec)
        project_memory.add(self.ctx.state_dir, "p00021", "待归档事实", "fact", now=now - 3 * 86400)
        after_stamp = self.web.stamps()
        self.assertNotEqual(before_stamp, after_stamp)
        snap = self.web.snapshot("dm", now=now)
        health = snap.get("project_memory_health")
        self.assertIsInstance(health, dict)
        self.assertEqual((health["scanned"], health["over_waterline_count"], health["needs_archive_count"], health["flagged_count"]),
                         (1, 0, 1, 1))
        self.assertEqual(health["needs_archive"][0]["project_id"], "p00021")
        self.assertEqual(health["needs_archive"][0]["reason"], "done")
