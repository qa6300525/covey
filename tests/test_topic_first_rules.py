"""话题优先's rules (COVEY_TOPIC_FIRST=1, core/topic_first.py; T993 DIRECTION sections 3 and 4) and the lead's single-line
downgrade: a topic's checkpoint contract with the Harness's subagents, the three tiers of asking and a second model's look
(core/checkpoint.py TOPIC_FIRST_RULES, app/turns/runs.py checkpoint_rules); the butler's threshold for a project (app/prompts.py
OPEN_RULE, core/butler_tool_specs.py START_PROJECT_FIRST); the lead's rules (app/project/project_lead.py TOPIC_FIRST_LINES) and
project_downgrade (app/project/project_tools.py, by app/project/project_clicks.py downgrade), after which a topic the lead handed on while the
owner was there still relays its conclusion (app/butler/relay_targets.py). Off, every one of them is word for word as before."""
from __future__ import annotations

import itertools
import os
import re
import unittest
from types import SimpleNamespace
from unittest import mock

import test_butler_relay as relay_tests
import test_project_upgrade as upgrade_tests
from support import make_context
from support.butler import CHAT as RELAY_CHAT
from support.records import write_topic
from support.world import UnifiedCase

from covey.app import prompts
from covey.app.butler import butler_relay, relay_targets
from covey.app.project import project_clicks, project_lead, project_tools
from covey.app.project import projects as upgrades
from covey.app.turns.runs import LEAD_RULE, Runs
from covey.backends.agy import home as agy_home
from covey.cards.relay_card import DONE, STOPPED
from covey.core import butler, butler_mcp, butler_tool_specs, checkpoint, projects, topic_first
from covey.core.butler_requests import Request
from covey.core.checkpoint import ASK_GRANT, ASK_KINDS, ASK_SHORT
from covey.core.harness import CONSULT, TOOL_LIMIT
from covey.core.jobs import BridgeReplyJob, job_key, upsert_job_record

ON = {topic_first.SWITCH: "1"}
# The words the owner retired (tests/test_glossary.py RETIRED) and a short code as a prompt shows one (R7K2M).
RETIRED = re.compile("主线程|线程|话题区|长活|快事|路在做|一路(?!径)|多路(?!径)|Personal Agent|专项整理|约好回来看|该回来看了"
                     "|长期约定|当前决定|待核对参考|记忆中心|仓库地图")
CODE = re.compile(r"(?<![0-9A-Za-z_])[RDN][0-9][0-9A-Z]{2,6}(?![0-9A-Za-z_])")
NEW_TOPIC_TEXTS = (checkpoint.ASK_TIERS, checkpoint.PLAN_TIERS, checkpoint.PARALLEL_RULE, checkpoint.SECOND_LOOK_RULE)


def off():
    """os.environ with COVEY_TOPIC_FIRST=0 until the patch ends."""
    patch = mock.patch.dict(os.environ, {topic_first.SWITCH: "0"})
    patch.start()
    return patch


def topic_rules(*, resumed=False, lead=False, butler_turn=False, consult=False):
    """What app/turns/runs.py Runs.checkpoint_rules gives a topic's turn (or the lead's, the butler's, a consult's)."""
    runs = Runs.__new__(Runs)
    # No settings file there: 夜间自动推进 off, as a new deployment has it.
    ctx = SimpleNamespace(options={TOOL_LIMIT: CONSULT} if consult else {}, topic_id="ab" * 16, state_dir="/absolute/none")
    job = SimpleNamespace(topic_id="ab" * 16, chat_id="oc")
    with mock.patch("covey.app.turns.runs.is_lead", return_value=lead), \
            mock.patch("covey.app.turns.runs.traits", return_value=SimpleNamespace(own_turn=butler_turn)):
        return Runs.checkpoint_rules(runs, ctx, job, resumed=resumed)


def names(tools):
    return [tool["name"] for tool in tools]


def five_by_hand(text):
    """Whether ``text`` writes one of the five kinds by hand outside ASK_SHORT and ASK_KINDS (tests/test_ask_rule.py)."""
    rest = text.replace(ASK_KINDS, "").replace(ASK_SHORT, "")
    return [word for word in ("花钱", "占机器", "删东西") if word in rest]


class OffTest(unittest.TestCase):
    """The switch off: the rules, the tool lists and their descriptions as they were."""

    def setUp(self):
        self.addCleanup(off().stop)

    def test_a_topics_contract_is_the_one_before(self):
        self.assertFalse(topic_first.enabled())
        self.assertEqual(topic_rules(), checkpoint.checkpoint_rules())
        self.assertEqual(topic_rules(resumed=True), checkpoint.checkpoint_rules(images=False))
        self.assertIn(checkpoint.ASK_RULE, topic_rules())
        self.assertIn(checkpoint.PLAN_RULE, topic_rules())
        for text in NEW_TOPIC_TEXTS:
            self.assertNotIn(text, topic_rules())
        self.assertEqual(checkpoint.checkpoint_rules(topic_first=False), checkpoint.checkpoint_rules())

    def test_the_butlers_and_the_leads_rules_and_tools_are_the_ones_before(self):
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            self.assertEqual(prompts.project_rules(), (prompts.PROJECT_RULE, prompts.ASKED_RULE))
            self.assertNotIn(prompts.OPEN_RULE, prompts.butler_rules())
            rules = project_lead.lead_rules()
        self.assertIn(project_lead.IDENTITY[1], rules)
        self.assertIn(project_lead.TOOL_RULES[0], rules)
        self.assertNotIn("project_downgrade", rules)
        environ = {projects.ENV: "1", "COVEY_BUTLER_RULES": "1", topic_first.SWITCH: "0"}
        start = next(tool for tool in butler_tool_specs.listed(environ) if tool["name"] == "topic_start")
        self.assertIs(start["input_schema"]["properties"]["project"], butler_tool_specs.START_PROJECT)
        self.assertNotIn("project_downgrade", names(butler_tool_specs.lead_tools({butler_tool_specs.LEAD_ENV: "p1", topic_first.SWITCH: "0"})))
        self.assertNotIn("project_downgrade", names(butler_tool_specs.lead_tools()))
        config = butler.mcp_config("/absolute/release", "/absolute/state", "k", "python3", lead="p1")
        self.assertEqual(config["mcpServers"]["bridge"]["env"].get(topic_first.SWITCH), "0")

    def test_the_downgrade_tool_says_it_is_off(self):
        answer = project_tools.TOOLS["project_downgrade"](SimpleNamespace(state_dir="/absolute/none"),
                                                          Request("d1", "project_downgrade", {"why": "x"}, "k", 0.0))
        self.assertEqual((answer["ok"], answer["text"]), (False, project_tools.DOWNGRADE_OFF))
        server = butler_mcp.Server({butler_tool_specs.LEAD_ENV: "p1", butler.STATE_ENV: "/absolute/s", butler.JOB_ENV: "k",
                                    topic_first.SWITCH: "0"}, submit=mock.Mock())
        said = server.call({"name": "project_downgrade", "arguments": {"why": "x"}})
        self.assertTrue(said["isError"])
        self.assertIn("没有开 project_downgrade", said["content"][0]["text"])


class TopicRulesTest(unittest.TestCase):
    """A topic's turn, the switch on."""

    def setUp(self):
        patch = mock.patch.dict(os.environ, ON)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_topics_contract_has_the_subagents_the_three_tiers_and_a_second_look(self):
        for rules in (topic_rules(), topic_rules(resumed=True)):
            for text in NEW_TOPIC_TEXTS:
                self.assertIn(text, rules)
            self.assertNotIn(checkpoint.ASK_RULE, rules)
            self.assertNotIn(checkpoint.PLAN_RULE, rules)
            # The rest of the contract word for word.
            self.assertIn(checkpoint.KIND_RULE, rules)
            self.assertIn(checkpoint.STEPS_RULE, rules)
        self.assertEqual(topic_rules(), checkpoint.checkpoint_rules(topic_first=True))
        self.assertEqual(topic_rules(resumed=True), checkpoint.checkpoint_rules(images=False, topic_first=True))
        self.assertEqual(checkpoint.TOPIC_FIRST_RULES.count("什么时候问用户"), 1)  # One rule of asking, not two.

    def test_the_butler_the_lead_and_a_consult_keep_theirs(self):
        self.assertEqual(topic_rules(butler_turn=True), checkpoint.BUTLER_CHECKPOINT_RULE)
        self.assertEqual(topic_rules(lead=True), LEAD_RULE)
        self.assertNotIn(checkpoint.ASK_TIERS, topic_rules(consult=True))

    def test_the_three_tiers_are_the_owners_split(self):
        tiers = checkpoint.ASK_TIERS
        self.assertLess(tiers.index("一档："), tiers.index(ASK_KINDS))
        self.assertLess(tiers.index(ASK_KINDS), tiers.index(ASK_GRANT))
        self.assertLess(tiers.index(ASK_GRANT), tiers.index("二档："))
        self.assertLess(tiers.index("二档："), tiers.index("三档："))
        high, low = tiers[tiers.index("二档："):tiers.index("三档：")], tiers[tiers.index("三档："):]
        for words in ("资源规模", "实验设计", "一天以上", "找谁", "对外呈现", "一张问题卡", "最多 4 题", "推荐项排第一",
                      "开工前", "不在中途一题一题地问"):
            self.assertIn(words, high)
        for words in ("实现细节", "命名", "默认值", "几种做法挑一种", "文档和界面文案", "只读调研范围",
                      'kind="other"', "影响外部行为", "怎么改回", "不单起一节"):
            self.assertIn(words, low)
        self.assertIn("二档", checkpoint.PLAN_TIERS)
        self.assertIn("questions", checkpoint.PLAN_TIERS)

    def test_subagents_are_for_read_only_work_on_any_harness(self):
        rule = checkpoint.PARALLEL_RULE
        for words in ("子 Agent", "只读", "调研", "对比", "核查", "读日志", "测试", "只由你自己做", "几分钟以上"):
            self.assertIn(words, rule)
        for words in ("revisit", "covey bg"):  # Their rules say them, once each (app/panels/revisits.py, bg_commands.py).
            self.assertNotIn(words, rule)
        for harness in ("Claude", "Codex", "Antigravity", "agy", "subagent", "spawn"):
            self.assertNotIn(harness, rule)  # Not one Harness's tool: each has its own (app/prompts.py ask_words).
        look = checkpoint.SECOND_LOOK_RULE
        for words in ("collab_ask", "ask_butler", "只读", "别家模型"):
            self.assertIn(words, look)

    def test_the_new_words_name_the_five_kinds_once_and_no_retired_word_or_code(self):
        for text in NEW_TOPIC_TEXTS:
            self.assertEqual(five_by_hand(text), [], text[:40])
            self.assertIsNone(RETIRED.search(text), text[:40])
            self.assertEqual(CODE.findall(text), [], text[:40])


class SystemLevelTest(UnifiedCase):
    """The rules at the system level (app/memory/rules_sent.py) and a resumed turn's message take the contract from the same branch:
    with the switch on a topic's carry its version, the butler's does not."""

    def test_a_topics_rules_at_the_system_level_carry_it(self):
        from support import make_job

        runs, topic = self.app.apps["claude"].runs, "ab" * 16
        ctx = make_context(self.root, topic_id=topic, history_path=self.root / "state" / "topics" / topic / "history.jsonl")
        write_topic(ctx, {"binding_revision": 1})
        job = make_job(job_id=2, message_id="om-r2", topic_id=topic, chat_id="oc_owner_dm", result_backend="claude",
                       user_text="接着做")
        with mock.patch.dict(os.environ, ON):
            system = runs.bridge_rules(ctx, job, system=True)
            resumed = runs.checkpoint_rules(ctx, job, resumed=True)
        self.addCleanup(off().stop)
        before = runs.bridge_rules(ctx, job, system=True)
        self.assertIn(checkpoint.TOPIC_FIRST_RULES, system)
        self.assertIn(checkpoint.TOPIC_FIRST_RULES, resumed)
        self.assertNotIn(checkpoint.PARALLEL_RULE, before)
        self.assertIn(checkpoint.CHECKPOINT_RULES, before)
        self.assertEqual(system.replace(checkpoint.TOPIC_FIRST_RULES, checkpoint.CHECKPOINT_RULES), before)


class ButlerRulesTest(unittest.TestCase):
    """The butler opens a project only on the new threshold, the switch on."""

    ENV = {**ON, projects.ENV: "1", "COVEY_BUTLER_RULES": "1"}

    def setUp(self):
        patch = mock.patch.dict(os.environ, self.ENV)
        patch.start()
        self.addCleanup(patch.stop)

    def test_topic_start_and_topic_send_say_the_threshold(self):
        tools = {tool["name"]: tool for tool in butler_tool_specs.listed(self.ENV)}
        start = tools["topic_start"]["input_schema"]["properties"]["project"]
        send = tools["topic_send"]["input_schema"]["properties"]["project"]
        self.assertIs(start, butler_tool_specs.START_PROJECT_FIRST)
        self.assertIs(send, butler_tool_specs.SEND_PROJECT_FIRST)
        # The threshold is the butler's rules' (OPEN_RULE, said there once); the arguments say what to fill in.
        self.assertIn("开专项", start["description"])
        self.assertTrue(start["description"].endswith(butler_tool_specs.START_HOW))
        self.assertIn("转成专项", send["description"])
        for words in ("明确终点", "互相依赖", "单线活", "普通话题"):
            self.assertIn(words, prompts.OPEN_RULE)

    def test_the_butlers_rules_spell_the_threshold_out(self):
        rules = prompts.butler_rules()
        self.assertEqual(prompts.project_rules(), (prompts.OPEN_RULE, prompts.PROJECT_RULE, prompts.PROGRESS_RULE,
                                                   prompts.ASKED_RULE + prompts.ASKED_LOOK))
        self.assertIn(prompts.OPEN_RULE, rules)
        rule = prompts.OPEN_RULE
        for words in ("有明确终点", "互相依赖", "数小时到数天", "独立和用户来回", "换模型交叉做/审", "隔离",
                      "接力", "普通话题", "高频微调"):
            self.assertIn(words, rule)
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            self.assertEqual(prompts.project_rules(), ())

    def test_the_tools_the_rules_name_are_the_butlers_and_fit_agys_room(self):
        known = set(butler_tool_specs.ALL_NAMES) | set(butler_tool_specs.BUTLER_PROJECT_NAMES) | set(butler_tool_specs.PROJECT_NAMES)
        listed = set(names(butler_tool_specs.listed(self.ENV)))
        text = "\n".join((prompts.butler_rules(), *(tool["description"] for tool in butler_tool_specs.listed(self.ENV))))
        self.assertEqual({name for name in known if re.search(rf"(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])", text)} - listed,
                         set())
        for text in (prompts.OPEN_RULE, prompts.ASKED_LOOK, butler_tool_specs.START_PROJECT_FIRST["description"],
                     butler_tool_specs.SEND_PROJECT_FIRST["description"]):
            self.assertEqual(five_by_hand(text), [])
            self.assertIsNone(RETIRED.search(text))

    def test_the_server_hears_the_switch(self):
        config = butler.mcp_config("/absolute/release", "/absolute/state", "k", "python3")
        self.assertEqual(config["mcpServers"]["bridge"]["env"][topic_first.SWITCH], "1")


class AgyRoomTest(unittest.TestCase):
    """管家、负责人 × Antigravity with the switch on: every tool but SECONDARY still fits agy's room (T750), under every switch;
    project_downgrade is SECONDARY."""

    SWITCHES = {"COVEY_PROJECT_LEAD": ("", "p1"), "COVEY_KNOWLEDGE": ("0", "1"), "COVEY_HISTORY_CMD": ("", "/bin/true"),
                "COVEY_BUTLER_RULES": ("0", "1"), "COVEY_PROJECTS": ("0", "1"), "COVEY_PROJECT_TIDY": ("off", "suggest"),
                "COVEY_PROJECT_TRIAGE": ("0", "1"), "COVEY_COLLAB": ("0", "1"), "COVEY_PROJECT_AUTOWAKE": ("0", "1")}

    def test_every_tool_but_the_secondary_ones_fits(self):
        self.assertIn("project_downgrade", butler_tool_specs.SECONDARY)
        for values in itertools.product(*self.SWITCHES.values()):
            environ = {**dict(zip(self.SWITCHES, values)), **ON}
            tools = butler_mcp.tool_list(environ)
            used = sum(agy_home.tool_size(tool) for tool in tools if tool["name"] not in butler_tool_specs.SECONDARY)
            with self.subTest(**{key: value for key, value in environ.items() if value}):
                self.assertLess(used, agy_home.EAGER_BYTES)


class LeadRulesTest(unittest.TestCase):
    """The lead joins lines up, the switch on."""

    def setUp(self):
        patch = mock.patch.dict(os.environ, {**ON, projects.ENV: "1"})
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_lead_rules_are_the_new_version(self):
        rules = project_lead.lead_rules()
        for words in ("互相依赖的线合到一起", "不转述原话", "用户原话 Bridge 会附上，不用抄", "几百字以内",
                      "开工第一轮先拆分任务", "依赖关系", "派活前一次问清", "最多 4 题", "推荐项排第一", "跨线影响",
                      "方案冲突", "整体验收", "按代价分三档", "只读验收话题", "换模型", "project_downgrade",
                      "两个以上话题不能降"):
            self.assertIn(words, rules)
        self.assertNotIn(project_lead.IDENTITY[1], rules)
        self.assertEqual(rules.count(project_lead.TOOL_RULES[0]), 1)  # How to hand work out, once; the split follows it.
        self.assertNotIn("要用户定的事（范围、取舍、部署这一批、要不要停）用 project_ask 问", rules)
        self.assertIn(project_lead._line(project_lead.TOOL_RULES, "- 部署和其他要用户点头的事"), rules)  # 部署攒批 stays.
        self.assertIn(project_lead.FINISH_LINE, rules)  # The gate's words stay; the check before the end follows them.
        self.assertTrue(project_lead.WOKEN in rules or project_lead.NOT_WOKEN in rules)
        self.assertNotIn("project_checklist", rules)  # 协作 off: not the lead's tool.

    def test_the_switches_the_rules_follow_still_hold(self):
        with mock.patch.dict(os.environ, {projects.AUTOWAKE_ENV: "0"}):
            self.assertIn(project_lead.NOT_WOKEN, project_lead.lead_rules())
        with mock.patch.dict(os.environ, {projects.AUTOWAKE_ENV: "1"}):
            self.assertIn(project_lead.WOKEN, project_lead.lead_rules())
        self.assertIn(project_lead.LEAD_REMEMBER, project_lead.lead_rules(noted=True))
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_TRIAGE": "1"}):
            rules = project_lead.lead_rules()
            if project_lead.triage.enabled():
                self.assertIn(project_lead.TRIAGE_RULES[0], rules)
                self.assertNotIn(project_lead.NOT_YET, rules)

    def test_the_tools_the_rules_name_are_on_the_leads_list(self):
        known = set(butler_tool_specs.ALL_NAMES) | set(butler_tool_specs.BUTLER_PROJECT_NAMES) | set(butler_tool_specs.PROJECT_NAMES)
        for collab, triage in itertools.product(("0", "1"), ("0", "1")):
            environ = {**ON, projects.ENV: "1", "COVEY_COLLAB": collab, "COVEY_PROJECT_TRIAGE": triage,
                       butler_tool_specs.LEAD_ENV: "p1"}
            with self.subTest(collab=collab, triage=triage), mock.patch.dict(os.environ, environ):
                tools = butler_tool_specs.lead_tools(environ)
                self.assertEqual(names(tools)[-1], "project_downgrade")
                text = "\n".join((project_lead.lead_rules(), *(tool["description"] for tool in tools)))
                named = {name for name in known if re.search(rf"(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])", text)}
                self.assertEqual(named - set(names(tools)), set())
                self.assertEqual([word for word in ("requires_user", "本任务检查点文件", "next_step") if word in text], [])
                self.assertEqual(names(butler_mcp.tool_list(environ)), names(tools))

    def test_the_new_lines_name_the_five_kinds_once_and_no_retired_word_or_code(self):
        for lines in project_lead.TOPIC_FIRST_LINES.values():
            for text in lines:
                self.assertEqual(five_by_hand(text), [], text[:40])
                self.assertIsNone(RETIRED.search(text), text[:40])
                self.assertEqual(CODE.findall(text), [], text[:40])


class DowngradeToolTest(upgrade_tests.UpCase):
    """project_downgrade: a project of at most one topic becomes an ordinary topic as 不要专项 makes it one; its lead's calling
    turn goes on, its other tasks stop; a project of two or more is refused."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, ON)
        patch.start()
        self.addCleanup(patch.stop)
        self.claude = self.app.apps["claude"]
        self.claude.messenger.reply = mock.Mock(return_value=True)
        self.long()
        self.topic = self.dispatched()["data"]["topic_id"]
        self.dispatch = self.record()
        self.project = projects.read_record(self.state, upgrades.project_id("upgrade", self.dispatch["token"]))
        self.lead = self.project["lead_topic_id"]

    def lead_job(self, number, pid=None, lead=None, present=True):
        """The lead's job ``number``, registered and on disk (running): a turn the owner is in (his message to the lead),
        or with ``present`` false a wake-up of the lead's."""
        message = f"om_lead_{number}" if present else f"lead-{pid or self.project['id']}-{number}"
        job = BridgeReplyJob(job_id=number, user_text="x", chat_id=upgrade_tests.CHAT, message_id=message, timeout=0,
                             topic_id=lead or self.lead)
        job.execution_started = True
        self.app.runtime.jobs.register(job)
        upsert_job_record(self.state, job_key(message, number), job_id=number, message_id=message,
                          chat_id=upgrade_tests.CHAT, topic_id=lead or self.lead, status="running")
        return job_key(message, number)

    def call(self, key, why="拆下来只有一条线"):
        return project_tools.TOOLS["project_downgrade"](self.env, Request("d1", "project_downgrade", {"why": why}, key, 0.0))

    def test_a_wake_up_the_owner_is_not_in_does_not_downgrade(self):
        answer = self.call(self.lead_job(5, present=False))
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["text"], project_tools.DOWNGRADE_AWAY)
        self.assertEqual(projects.read_record(self.state, self.project["id"])["state"], projects.ACTIVE)

    def test_one_topic_the_project_is_an_ordinary_topic_again_and_the_calling_turn_goes_on(self):
        self.assertEqual(self.project["threads"], [self.topic])
        calling = self.lead_job(5)
        self.lead_job(6, present=False)  # Queued behind it: stopped as 不要专项 stops it.
        with mock.patch.object(self.claude.controls, "cancel_reply_job_from_card", return_value=True) as cancel:
            answer = self.call(calling)
        self.assertTrue(answer["ok"], answer)
        record = projects.read_record(self.state, self.project["id"])
        self.assertEqual((record["state"], record["state_reason"]), (projects.CANCELLED, projects.DOWNGRADED))
        self.assertEqual((record["downgrade_why"], record["downgrade_job"]), ("拆下来只有一条线", calling))
        self.assertFalse(projects.is_member_topic(self.state, self.topic))
        self.assertEqual([call.args[1]["job_id"] for call in cancel.call_args_list], ["6"])  # Not the calling turn.
        self.assertEqual(upgrade_tests.routed_topic(self.state, upgrade_tests.CHAT, self.dispatch["card_message_id"]), self.topic)
        self.assertIn("降为普通话题", answer["text"])
        self.assertEqual(len(answer["data"]["topics"]), 1)
        self.assertIn(answer["data"]["topics"][0], answer["text"])

    def test_two_topics_or_more_are_refused_and_nothing_changes(self):
        projects.add_member(self.state, self.project["id"], "cd" * 16)
        answer = self.call(self.lead_job(5))
        self.assertFalse(answer["ok"])
        self.assertIn("2 个话题", answer["text"])
        self.assertIn("不能降为普通话题", answer["text"])
        record = projects.read_record(self.state, self.project["id"])
        self.assertEqual(record["state"], projects.ACTIVE)
        self.assertTrue(projects.is_member_topic(self.state, self.topic))

    def test_a_project_with_no_topic_is_downgraded_and_says_nobody_does_it(self):
        pid = self.start("d1", project=True)["data"]["project_id"]
        record = projects.read_record(self.state, pid)
        self.assertEqual(record["threads"], [])
        answer = self.call(self.lead_job(7, pid=pid, lead=record["lead_topic_id"]))
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(projects.read_record(self.state, pid)["state"], projects.CANCELLED)
        self.assertIn("它没有话题", answer["text"])

    def test_only_a_leads_job_of_a_project_that_is_on(self):
        with self.assertRaises(ValueError):
            self.call("main-job")  # The butler's job.
        projects.set_state(self.state, self.project["id"], projects.DONE, "ok")
        with self.assertRaises(ValueError):
            self.call(self.lead_job(5))
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            self.assertEqual(self.call(self.lead_job(6))["text"], project_tools.DOWNGRADE_OFF)

    def test_the_why_is_needed(self):
        with self.assertRaises(ValueError):
            self.call(self.lead_job(5), why=" ")
        self.assertEqual(projects.read_record(self.state, self.project["id"])["state"], projects.ACTIVE)


class RelayAfterDowngradeTest(relay_tests.AwaitedCase):
    """A topic the lead handed on in a turn the owner was in relays its conclusion to him while it is a member
    (awaited_target); downgraded by project_downgrade, it is an ordinary topic and its conclusion still goes back to him,
    quoting the same card (relay_target)."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, ON)
        patch.start()
        self.addCleanup(patch.stop)
        previous = butler.configure_state(self.state)
        self.addCleanup(butler.configure_state, previous)
        projects.create(self.state, projects.new_record(chat_id=RELAY_CHAT, name="网页简报", goal="改简报", project_id=self.PID))
        projects.add_member(self.state, self.PID, relay_tests.TOPIC)
        self.lead_turn("main-lead1")  # The lead's turn the owner was in (its card at the top level) opened T410.
        self.lead_key = job_key("main-lead1", 7)
        upsert_job_record(self.state, self.lead_key, status="running")

    def downgrade(self):
        host = SimpleNamespace(runtime=SimpleNamespace(jobs=SimpleNamespace(open_in_topic=lambda topic, chat: [])))
        ctx = SimpleNamespace(state_dir=self.state)
        env = SimpleNamespace(state_dir=self.state, topics=None, runtime=SimpleNamespace(log=lambda line: None))
        target = mock.patch("covey.app.project.lead_harness.target",
                            return_value=(SimpleNamespace(controls=host), ctx, {}, projects.read_record(self.state, self.PID)))
        with target:
            return project_tools.TOOLS["project_downgrade"](env, Request("d1", "project_downgrade", {"why": "一条线"},
                                                                         self.lead_key, 0.0))

    def test_its_conclusion_and_its_stop_still_go_back_to_the_owner(self):
        before = relay_targets.awaited_target(self.state, self.job())
        self.assertEqual(before["reply_to"], "om_lead_card")
        answer = self.downgrade()
        self.assertTrue(answer["ok"], answer)
        self.assertFalse(projects.is_member_topic(self.state, relay_tests.TOPIC))
        self.assertIsNone(relay_targets.awaited_target(self.state, self.job()))  # Not a member any more,
        target = relay_targets.relay_target(self.state, self.job())  # an ordinary topic's relay, the same card.
        self.assertEqual((target["reply_to"], target["kind"], target["label"], target["main_key"]),
                         ("om_lead_card", "start", "T410", self.lead_key))
        send = self.send()
        self.assertEqual("sent", butler_relay.relay(self.state, self.job(), DONE, send=send, text=relay_tests.REPLY))
        self.opened("t2", plan={"start": True}, topic_id=relay_tests.TOPIC, job_key=self.lead_key)
        self.assertEqual("sent", butler_relay.relay(self.state, self.job("main-t2", 10), STOPPED, send=send, reason="任务失败"))
        self.assertEqual(2, send.call_count)

    def test_the_click_path_spares_nothing(self):
        """不要专项 on the card stops every task of the lead, as before (``spare`` empty)."""
        stopped = []
        jobs = [SimpleNamespace(job_id=7, message_id="main-lead1")]
        host = SimpleNamespace(runtime=SimpleNamespace(jobs=SimpleNamespace(open_in_topic=lambda topic, chat: jobs)))
        with mock.patch.object(project_clicks, "stop_task", lambda *args: stopped.append(args[4].job_id)):
            self.assertEqual(project_clicks.stop_lead(host, None, self.lead_topic, RELAY_CHAT, self.PID), 1)
            self.assertEqual(project_clicks.stop_lead(host, None, self.lead_topic, RELAY_CHAT, self.PID, spare=self.lead_key), 0)
        self.assertEqual(stopped, [7])


if __name__ == "__main__":
    unittest.main()
