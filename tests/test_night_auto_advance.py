"""夜间自动推进 (core/night_auto_advance.py, app/panels/night_auto_advance.py): off unless the owner turns it on in web settings; only
a card whose every question the asking turn marked ``night_auto`` and that is safe to pick for goes on, in the quiet hours, with
its recommended options, as the Bridge's answer (never the owner's word, decision or approval)."""
from __future__ import annotations

import contextlib
import dataclasses
import datetime
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import answers
from covey.app.answers import AUTO, AnswerBy, answer_message, continuation_source, submitted_answer
from covey.app.panels import digest as digest_panel
from covey.app.panels.night_auto_advance import NightAutoAdvance
from covey.app.web import web_autonomy, web_ops, web_pairing, web_rules, web_said
from covey.cards import digest as digest_cards, settings_rows
from covey.cards.question_cards import (HOLD_AUTO_KIND, OVERRIDE_AUTO_KIND, STOP_AUTO_KIND, question_card,
                                        question_element, settled_buttons, settled_line, settled_summary, settled_title)
from covey.core import ask_kinds, butler_settings, checkpoint, night_auto_advance as night, quiet_hours, turn_source
from covey.core.state import write_json
from test_questions import QuestionFixture, text_of
from test_web_settings import SettingsCase

ZONE = quiet_hours.ZONE
NIGHT = datetime.datetime(2026, 12, 11, 2, 0, tzinfo=ZONE).timestamp()  # Inside 22:00-09:00.
DAY = datetime.datetime(2026, 12, 11, 14, 0, tzinfo=ZONE).timestamp()
END = datetime.datetime(2026, 12, 11, 9, 0, tzinfo=ZONE).timestamp()
ON = butler_settings.Settings(quiet_hours="22:00-09:00", night_auto_advance=10)


def allowed(**extra):
    """One question the asking turn allowed to go on, its first option marked 推荐."""
    return {"id": "fmt", "header": "格式", "question": "导出用哪种格式？", "night_auto": True, "kind": "other",
            "options": [{"label": "CSV（推荐）", "description": "表格软件直接打开"}, {"label": "JSON"}], **extra}


def went_on(count, at, topic="t" * 16):
    """``count`` cards of ``topic`` that went on by themselves at ``at``: its answered cards as the cap counts them."""
    when = datetime.datetime.fromtimestamp(at, ZONE).isoformat()
    return [{"topic_id": topic, "status": "answered", "response_kind": night.KIND, "answered_at": when,
             "answer_by": {"party": "bridge", "channel": "auto"}} for _ in range(count)]


def planned(at, wait, until, mode="night", label="夜间", level="standard"):
    """A stamp as ``stamp`` writes it (an older file's 夜间托管 is the schedule 夜间, its 忙碌托管 the temporary window)."""
    return {"at": at, "wait": wait, "until": until, "mode": mode, "level": level, "label": label, "multi": False,
            "blocked": False}


def record(*questions, **extra):
    return {"token": "b" * 16, "topic_id": "t" * 16, "chat_id": "oc_chat", "job_id": 7, "status": "pending",
            "blocking": True, "created_at": NIGHT, "questions": list(questions or [allowed()]), **extra}


class RulesTest(unittest.TestCase):
    def test_only_questions_marked_by_the_asking_turn_and_safe_to_pick_for_may_go_on(self):
        self.assertEqual(night.refusal(record()), "")
        refused = {
            "not marked": {k: v for k, v in allowed().items() if k != "night_auto"},
            "marked false": allowed(night_auto=False),
            "deploy by kind": allowed(kind="deploy"),
            # Only a question the asking turn said is none of the five: left to its words, one they miss picked for him.
            "kind left to the words": {k: v for k, v in allowed().items() if k != "kind"},
            "unknown kind": allowed(kind="urgent"),
            "热升 said other": allowed(question="批准立即热升到同事开发机吗？"),
            "install upgrade said other": allowed(question="要不要在同事开发机上执行 ./install upgrade？"),
            "正式版 said other": allowed(question="是否把本机已验的版本切出正式版？"),
            "清缓存 said other": allowed(question="要不要顺手清一下旧缓存目录？"),
            "收掉 worktree said other": allowed(question="旧的 worktree 要不要都收掉？"),
            "重启 Manager said other": allowed(question="要不要重启一下 Manager？"),
            "land said other": allowed(question="要不要直接 land 到 main？"),
            "转给 said other": allowed(question="要不要把这份报告转给同事看看？"),
            "owner_asked": allowed(kind="owner_asked"),
            "blocked": allowed(kind="blocked"),
            # Its words raise it whatever it declares: the allow list never lowers what the words say.
            "push to remote words": allowed(question="要不要 git push 到 main？"),
            "delete words": allowed(question="清理旧目录用哪种方式？"),
            "approval option": allowed(options=[{"label": "同意（推荐）", "grants_approval": True}, {"label": "不同意"}]),
            "approval payload": allowed(approval={"kind": "deploy"}),
            "secret": allowed(isSecret=True),
            "free text": allowed(options=[]),
            "no recommended": allowed(options=[{"label": "CSV"}, {"label": "JSON"}]),
            "two recommended": allowed(options=[{"label": "CSV（推荐）"}, {"label": "JSON（推荐）"}]),
            # A multiple choice is the owner's to pick, even with one option marked 推荐.
            "multiple choice": allowed(multiple=True),
            "multiSelect": allowed(multiSelect=True, options=[{"label": "CSV（推荐）"}, {"label": "JSON（推荐）"}]),
        }
        for name, question in refused.items():
            with self.subTest(name):
                self.assertTrue(night.refusal(record(question)))
        # One question of the card not allowed holds the whole card.
        self.assertTrue(night.refusal(record(allowed(), {**allowed(), "id": "b", "night_auto": False})))

    def test_the_picks_are_the_recommended_options_as_a_click_sends_them(self):
        several = allowed(id="cols", multiple=True, options=[{"label": "名字（推荐）"}, {"label": "邮箱"},
                                                              {"label": "电话", "recommended": True}])
        found = night.picks(record(allowed(), several))
        self.assertEqual(found, {"option_0": "0", "option_1": ["0", "2"]})
        given = answers.form_answers(record(allowed(), several)["questions"], found)
        self.assertEqual(given, {"fmt": {"answers": ["CSV（推荐）"]}, "cols": {"answers": ["名字（推荐）", "电话"]}})

    def test_a_card_is_stamped_only_in_the_quiet_hours_with_the_setting_on_and_time_left(self):
        stamped = night.stamp(record(), ON, NIGHT)
        self.assertEqual(stamped, {"auto_advance": planned(NIGHT + 600, 600, END)})
        self.assertEqual(night.stamp(record(), butler_settings.Settings(quiet_hours="22:00-09:00"), NIGHT), {})  # Never set.
        self.assertEqual(night.stamp(record(), butler_settings.Settings(quiet_hours="22:00-09:00", night_auto_advance=0), NIGHT), {})
        self.assertEqual(night.stamp(record(), ON, DAY), {})
        self.assertEqual(night.stamp(record(), ON, END - 300), {})  # Its wait would run past the quiet hours.
        self.assertEqual(night.stamp(record(), butler_settings.Settings(quiet_hours="off", night_auto_advance=10), NIGHT), {})
        self.assertEqual(night.stamp(record(allowed(kind="spend")), ON, NIGHT), {})

    def test_a_card_shown_late_gets_its_whole_wait_from_then_or_loses_its_stamp(self):
        stamped = {**record(), **night.stamp(record(), ON, NIGHT)}
        self.assertIs(night.on_show(stamped, NIGHT + 30), stamped)  # Shown at once: the card already says its time.
        later = night.on_show(stamped, NIGHT + 1800)
        self.assertEqual(later["auto_advance"]["at"], NIGHT + 2400)
        self.assertNotIn("auto_advance", night.on_show(stamped, END - 120))
        self.assertEqual(night.on_show(record(), NIGHT), record())  # Never stamped: nothing to move.

    def test_the_verdict_waits_answers_or_drops(self):
        shown = {**record(question_message_id="om_q"), **night.stamp(record(), ON, NIGHT)}
        self.assertEqual(night.verdict(shown, ON, NIGHT + 60), night.WAIT)
        self.assertEqual(night.verdict(shown, ON, NIGHT + 600), night.DUE)
        self.assertEqual(night.verdict({**shown, "question_message_id": ""}, ON, NIGHT + 600), night.WAIT)  # Not sent yet.
        self.assertEqual(night.verdict({**shown, "display_pending": True}, ON, NIGHT + 600), night.WAIT)
        for settings in (butler_settings.Settings(quiet_hours="22:00-09:00", night_auto_advance=0),
                         butler_settings.Settings(quiet_hours="off", night_auto_advance=10)):
            with self.subTest(settings):
                self.assertNotIn(night.verdict(shown, settings, NIGHT + 600), (night.DUE, night.WAIT))
        self.assertNotIn(night.verdict(shown, ON, END + 1), (night.DUE, night.WAIT))

    def test_the_open_card_says_when_and_the_answered_one_how(self):
        shown = {**record(), **night.stamp(record(), ON, NIGHT)}
        self.assertEqual(night.hint(shown), "夜间自动推进：02:10 前没人回，就按推荐项继续")
        self.assertEqual(night.hint(record()), "")
        self.assertIn("用户 10 分钟没回", night.note(shown))
        self.assertIn("夜里 10 分钟没人回", night.settled_words(shown))


class SettingsFileTest(unittest.TestCase):
    def test_off_by_default_and_never_written_until_the_owner_sets_it(self):
        self.assertIsNone(butler_settings.Settings().night_auto_advance)
        self.assertNotIn("night_auto_advance", butler_settings.to_json(butler_settings.Settings()))
        self.assertEqual(butler_settings.to_json(butler_settings.Settings(night_auto_advance=0))["night_auto_advance"], 0)
        self.assertEqual(butler_settings.from_json({"night_auto_advance": 20}).night_auto_advance, 20)
        self.assertEqual(butler_settings.from_json({"night_auto_advance": "off"}).night_auto_advance, 0)
        self.assertIsNone(butler_settings.from_json({}).night_auto_advance)
        self.assertIsNone(butler_settings.from_json({"night_auto_advance": "soon"}).night_auto_advance)
        for raw, want in (("10", 10), (False, 0), ("0", 0), (999, None), (-1, None), ("1.5", None), (True, None)):
            with self.subTest(raw):
                self.assertEqual(butler_settings.parse_night_auto_advance(raw), want)

    def test_the_quiet_hours_read_from_settings_already_read(self):
        self.assertEqual(quiet_hours.window(settings=ON), (22 * 60, 9 * 60))
        self.assertEqual(quiet_hours.ends(NIGHT, settings=ON), END)
        self.assertFalse(quiet_hours.quiet(DAY, settings=ON))


class PromptTest(unittest.TestCase):
    def test_the_rule_is_given_only_while_the_setting_is_on(self):
        self.assertNotIn(checkpoint.NIGHT_AUTO_RULE, checkpoint.checkpoint_rules())
        self.assertIn(checkpoint.NIGHT_AUTO_RULE, checkpoint.checkpoint_rules(night_auto=True))
        self.assertIn('"night_auto":true', checkpoint.NIGHT_AUTO_RULE)

    def test_a_topics_turn_is_told_once_the_owner_turned_it_on(self):
        from covey.app.turns.runs import Runs

        runs, job = Runs.__new__(Runs), SimpleNamespace(topic_id="ab" * 16, chat_id="oc")
        with tempfile.TemporaryDirectory() as tmp, mock.patch("covey.app.turns.runs.is_lead", return_value=False), \
                mock.patch("covey.app.turns.runs.traits", return_value=SimpleNamespace(own_turn=False)):
            ctx = SimpleNamespace(options={}, topic_id="ab" * 16, state_dir=Path(tmp))
            self.assertNotIn(checkpoint.NIGHT_AUTO_RULE, Runs.checkpoint_rules(runs, ctx, job))
            write_json(Path(tmp) / butler_settings.FILE, {"night_auto_advance": 10})
            self.assertIn(checkpoint.NIGHT_AUTO_RULE, Runs.checkpoint_rules(runs, ctx, job))
            self.assertIn(checkpoint.NIGHT_AUTO_RULE, Runs.checkpoint_rules(runs, ctx, job, resumed=True))


class AnswerTest(QuestionFixture, unittest.TestCase):
    def save(self, **extra):
        saved = {**self.record, "questions": [allowed()], "created_at": NIGHT, **night.stamp(record(), ON, NIGHT),
                 "question_message_id": "om_q", **extra}
        self.path.write_text(json.dumps(saved, ensure_ascii=False))
        return saved

    def bridge(self):
        return AnswerBy(party=turn_source.PARTY_BRIDGE, channel=AUTO)

    def test_the_bridge_answers_with_the_recommended_options_never_as_the_owner(self):
        self.save()
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "night_auto_advance": 10})
        fields = {**night.picks(self.save()), night.FIELD: True, night.AT: NIGHT + 600}
        with mock.patch("covey.app.project.project_context.memstore.add_decision") as decided:
            self.app.questions.submit_answer(self.ctx_topic, "oc_chat", self.token, fields, "night-auto-x", by=self.bridge())
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "answered")
        self.assertEqual(saved["response_kind"], night.KIND)
        self.assertEqual(saved["answers"], {"fmt": {"answers": ["CSV（推荐）"]}})
        self.assertEqual(saved["answer_by"], {"party": "bridge", "channel": "auto"})
        self.assertNotIn("chose_recommended", saved)
        self.assertIn("夜间自动推进", saved["supplement"])
        decided.assert_not_called()  # Never noted as the owner's decision.
        source = continuation_source(saved)
        self.assertEqual((source["kind"], source["asserted_by"], source["level"]),
                         (turn_source.ANSWER_FOR, turn_source.PARTY_BRIDGE, turn_source.LEVEL_AGENT))
        shown, text, _ = answer_message(saved, saved["answers"], "", [])
        self.assertTrue(shown.startswith(answers.ANSWER_START))  # The answer's parsers read it as any answer.
        self.assertIn("不算同意或授权", text)
        self.assertTrue(answers.answer_title(saved, saved["answers"]).startswith("夜间自动推进："))

    def test_only_the_bridge_may_submit_it_and_only_on_a_card_it_may_answer(self):
        self.save()
        fields = {"option_0": "0", night.FIELD: True}
        owner = AnswerBy(party=turn_source.PARTY_OWNER, channel="card", open_id="ou_user")
        with self.assertRaises(ValueError):
            self.app.questions.submit_answer(self.ctx_topic, "oc_chat", self.token, fields, "night-auto-x", by=owner)
        self.save(questions=[allowed(night_auto=False)])
        with self.assertRaises(ValueError):
            self.app.questions.submit_answer(self.ctx_topic, "oc_chat", self.token, fields, "night-auto-y", by=self.bridge())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["status"], "pending")

    def test_submitted_answer_ignores_other_fields_of_the_bridges_form(self):
        saved = self.save()
        given, response = submitted_answer(saved, {night.FIELD: True, "option_0": "1", "answer_0": "随便"})
        self.assertEqual(given, {"fmt": {"answers": ["CSV（推荐）"]}})
        self.assertEqual(response["response_kind"], night.KIND)

    def watcher(self, minutes):
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "night_auto_advance": minutes})
        topics = SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, {"chat_id": chat}))
        return NightAutoAdvance(self.app.runtime, topics), SimpleNamespace(state_dir=self.ctx_topic.state_dir)

    def test_the_watcher_answers_a_due_card_and_waits_on_one_not_due(self):
        self.save()
        watcher, ctx = self.watcher(10)
        self.assertEqual(watcher.tick(ctx, now=NIGHT + 60), [])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["status"], "pending")
        with mock.patch.object(self.app.questions, "submit_answer", wraps=self.app.questions.submit_answer) as submit:
            self.assertEqual(watcher.tick(ctx, now=NIGHT + 600), [self.token])
        by = submit.call_args.kwargs["by"]
        self.assertEqual((by.party, by.channel), ("bridge", "auto"))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["response_kind"], night.KIND)

    def test_the_watcher_drops_the_stamp_once_the_owner_turned_it_off(self):
        self.save()
        watcher, ctx = self.watcher(0)
        with mock.patch.object(self.app.questions, "paint_question_state") as paint:
            self.assertEqual(watcher.tick(ctx, now=NIGHT + 60), [])
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "pending")
        self.assertNotIn("auto_advance", saved)
        paint.assert_called_once()
        self.assertNotIn("夜间自动推进", text_of(question_element(paint.call_args.args[1])))

    def test_a_topic_no_card_can_answer_drops_the_stamp(self):
        self.save()
        watcher = NightAutoAdvance(self.app.runtime, SimpleNamespace(target=lambda *args: None))
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "night_auto_advance": 10})
        self.assertEqual(watcher.tick(SimpleNamespace(state_dir=self.ctx_topic.state_dir), now=NIGHT + 600), [])
        self.assertNotIn("auto_advance", json.loads(self.path.read_text(encoding="utf-8")))

    def test_a_card_saved_at_night_is_stamped_when_registered(self):
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "night_auto_advance": 10})
        with mock.patch("covey.app.questions.native_questions.time.time", return_value=NIGHT):
            path, saved, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-x", "isBlocking": True, "questions": [allowed()]},
                None, defer_question=True)
        self.assertEqual(saved["auto_advance"]["at"], NIGHT + 600)
        self.assertEqual(json.loads(Path(path).read_text(encoding="utf-8"))["auto_advance"]["until"], END)
        with mock.patch("covey.app.questions.native_questions.time.time", return_value=NIGHT), \
                mock.patch("covey.app.questions.native_questions.butler_settings.load") as load:
            _, plain, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-y", "isBlocking": True,
                                           "questions": [{**allowed(), "night_auto": False}]}, None, defer_question=True)
        self.assertNotIn("auto_advance", plain)
        load.assert_not_called()  # No file read for a card nobody allowed to go on.


class CardTest(unittest.TestCase):
    def test_the_open_card_has_one_grey_line_and_the_answered_card_says_it_went_on_by_itself(self):
        stamped = {**record(), **night.stamp(record(), ON, NIGHT)}
        self.assertIn("夜间自动推进：02:10 前没人回，就按推荐项继续", text_of(question_card(stamped, "T70")))
        self.assertIn("夜间自动推进：02:10 前没人回", text_of(question_element(stamped, "tag", headed=True)))
        self.assertNotIn("夜间自动推进", text_of(question_card(record(), "T70")))
        done = {**stamped, "status": "answered", "response_kind": night.KIND, "answers": {"fmt": {"answers": ["CSV（推荐）"]}},
                "answer_by": {"party": "bridge", "channel": "auto"}, "supplement": night.note(stamped),
                "continuation_job_id": 8, "delivery_state": "running"}
        self.assertTrue(settled_title(done).startswith("#7 的提问 · 夜间已自动推进 → #8"))
        self.assertIn("夜间已自动推进：选了「CSV（推荐）」", settled_line(done)["content"])
        summary = settled_summary(done)
        self.assertIn("不算你同意", summary)
        self.assertNotIn("替他选", summary)  # The note for the model stays off the owner's card.
        self.assertNotIn("夜间自动推进：02:10", text_of(question_card(done, "T70")))


class WebTest(unittest.TestCase):
    def test_the_question_item_carries_when_it_goes_on_and_how_it_closed(self):
        stamped = {**record(question_message_id="om_q"), **night.stamp(record(), ON, NIGHT)}
        self.assertEqual(web_pairing.question(stamped, "t" * 16, 1)["auto_advance_at"], NIGHT + 600)
        self.assertIsNone(web_pairing.question(record(question_message_id="om_q"), "t" * 16, 1)["auto_advance_at"])
        done = {**stamped, "status": "answered", "response_kind": night.KIND, "answered_at": NIGHT + 600,
                "answers": {"fmt": {"answers": ["CSV（推荐）"]}}}
        item = web_pairing.question(done, "t" * 16, 1)
        self.assertEqual((item["closed_by"], item["auto_advance_at"]), ("night_auto", None))
        self.assertIn("按推荐项自动推进", web_pairing.settled_words(done))


class WebSettingsTest(SettingsCase):
    def op(self, **payload):
        """The page's ``settings`` op as Ops.run does it, from the owner (test_web_settings.py's)."""
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": "op1", "payload": payload})

    def test_the_config_reads_and_writes_the_switch_and_its_minutes(self):
        found = self.snap()["config"]["night_auto_advance"]
        self.assertEqual((found["kind"], found["current"], found["minutes"], found["editable"]),
                         (settings_rows.NIGHT_AUTO_ADVANCE, "off", 0, True))
        self.assertEqual(found["options"][0], {"value": "off", "text": "关闭（默认）"})
        self.assertTrue(found["window"])  # The 夜间免打扰 hours it works in (following 早晚汇总 by default).
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="10")[0], "done")
        self.assertEqual(butler_settings.load(self.ctx.state_dir).night_auto_advance, 10)
        found = self.snap()["config"]["night_auto_advance"]
        self.assertEqual((found["current"], found["minutes"]), ("10", 10))
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="off")[0], "done")
        self.assertEqual(json.loads((self.ctx.state_dir / butler_settings.FILE).read_text())["night_auto_advance"], 0)
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="abc")[0], "failed")


class GuardrailsAndControlsTest(QuestionFixture, unittest.TestCase):
    def save(self, token=None, **extra):
        tok = token or self.token
        saved = {**self.record, "token": tok, "questions": [allowed()], "created_at": NIGHT,
                 **night.stamp(record(), ON, NIGHT), "question_message_id": "om_q", **extra}
        path = self.ctx_topic.state_dir / "questions" / f"{tok}.json"
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        return path, saved

    def test_extra_ask_kinds_and_unattended_guardrails(self):
        self.assertEqual(ask_kinds.question_kind(allowed(question="要不要现在跑全量跑批？")), "occupy")
        self.assertEqual(ask_kinds.question_kind(allowed(question="Run full eval now?")), "occupy")
        self.assertEqual(ask_kinds.question_kind(allowed(question="是否立即创建 PR？")), "send")
        self.assertEqual(ask_kinds.question_kind(allowed(question="Should we open PR on GitHub?")), "send")
        self.assertEqual(ask_kinds.question_kind(allowed(question="验证完合进主干吗？")), "other")
        for label, q in (
            ("全量跑批", allowed(question="要不要跑全量跑批？")),
            ("创建 PR", allowed(question="要不要创建 PR？")),
            ("合入主干", allowed(question="测完直接合入主干吗？")),
            ("推到远端", allowed(question="把分支推到远端吗？")),
            ("批量换配置", allowed(question="要不要批量换配置？")),
            ("covey device", allowed(question="在远端用 covey device 重启吗？")),
            ("topics_switch", allowed(question="要不要调 topics_switch 切模型？")),
        ):
            with self.subTest(label):
                self.assertTrue(night.refusal(record(q)))

    def test_quiet_hours_bounds_and_single_topic_per_window_cap(self):
        bounds = quiet_hours.bounds(NIGHT, settings=ON)
        self.assertIsNotNone(bounds)
        self.assertEqual(bounds[1], END)
        self.assertLess(bounds[0], NIGHT)
        self.assertIsNone(quiet_hours.bounds(DAY, settings=ON))
        self.assertIsNone(quiet_hours.bounds(NIGHT, settings=butler_settings.Settings(quiet_hours="off")))
        day_win = quiet_hours.bounds(
            datetime.datetime(2026, 12, 11, 3, 0, tzinfo=ZONE).timestamp(),
            settings=butler_settings.Settings(quiet_hours="01:00-06:00"),
        )
        self.assertIsNotNone(day_win)
        self.assertEqual(day_win[1] - day_win[0], 5 * 3600)
        self.assertTrue(night.stamp(record(), ON, NIGHT, went_on(1, NIGHT - 60)))  # Two a night by default.
        self.assertEqual(night.stamp(record(), ON, NIGHT, went_on(2, NIGHT - 60)), {})
        self.assertEqual(night.stamp(record(), dataclasses.replace(ON, max_per_topic=1), NIGHT, went_on(1, NIGHT - 60)), {})
        self.assertTrue(night.stamp(record(), ON, NIGHT, went_on(2, NIGHT - 86400)))  # The night before is another window.

    def test_watcher_enforces_the_owners_cap_of_one_per_topic_per_night(self):
        p1, _ = self.save("a" * 16)
        p2, _ = self.save("c" * 16)
        write_json(self.ctx_topic.state_dir / butler_settings.FILE,
                   {"quiet_hours": "22:00-09:00", "night_auto_advance": 10, "max_per_topic": 1})
        topics = SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, {"chat_id": chat}))
        watcher = NightAutoAdvance(self.app.runtime, topics)
        acted = watcher.tick(SimpleNamespace(state_dir=self.ctx_topic.state_dir), now=NIGHT + 600)
        self.assertEqual(len(acted), 1)
        r1 = json.loads(p1.read_text(encoding="utf-8"))
        r2 = json.loads(p2.read_text(encoding="utf-8"))
        statuses = {r1["status"], r2["status"]}
        self.assertEqual(statuses, {"answered", "pending"})
        pending_rec = r1 if r1["status"] == "pending" else r2
        self.assertNotIn("auto_advance", pending_rec)

    def test_hold_stop_and_override_lifecycle(self):
        path, stamped = self.save()
        card_json = json.dumps(question_card(stamped, "T70"), ensure_ascii=False)
        self.assertIn(HOLD_AUTO_KIND, card_json)
        self.assertTrue(self.app.questions.hold_night_auto(self.ctx_topic, "oc_chat", self.token, "ev-hold-1"))
        self.assertFalse(self.app.questions.hold_night_auto(self.ctx_topic, "oc_chat", self.token, "ev-hold-2"))
        held = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(held[night.HELD])
        self.assertNotIn("auto_advance", held)
        self.assertIn("已暂停本题自动推进", night.hint(held))
        self.assertNotIn(HOLD_AUTO_KIND, json.dumps(question_card(held, "T70"), ensure_ascii=False))
        item = web_pairing.question(held, self.ctx_topic.topic_id, 1)
        self.assertIn("已暂停本题自动推进", item["auto_advance_hint"])
        self.assertNotIn("auto_advance_holdable", item)

        # Auto-answered card offers 停下来 + 改选, and supports both controls cleanly.
        path2, stamped2 = self.save("d" * 16)
        done = {**stamped2, "status": "answered", "response_kind": night.KIND,
                "answers": {"fmt": {"answers": ["CSV（推荐）"]}},
                "answer_by": {"party": "bridge", "channel": "auto"},
                "answered_at": NIGHT + 600, "continuation_job_id": 8, "delivery_state": "running"}
        path2.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        btn_kinds = [b["behaviors"][0]["value"]["kind"] for b in settled_buttons(done)]
        self.assertEqual(btn_kinds, [STOP_AUTO_KIND, OVERRIDE_AUTO_KIND])

        stopped = self.app.questions.mark_night_auto_stopped(self.ctx_topic, "oc_chat", "d" * 16, "ev-stop-1")
        self.assertIn("已停掉夜间自动推进", settled_title(stopped))
        self.assertIn("已停掉夜间自动推进", settled_line(stopped)["content"])
        self.assertEqual([b["behaviors"][0]["value"]["kind"] for b in settled_buttons(stopped)], [OVERRIDE_AUTO_KIND])

        old_rec, new_rec = self.app.questions.open_night_auto_override(self.ctx_topic, "oc_chat", "d" * 16, "ev-ov-1")
        self.assertIsNotNone(new_rec)
        self.assertTrue(old_rec[night.CONTROL]["overridden_at"])
        self.assertEqual(settled_buttons(old_rec), [])
        self.assertTrue(new_rec[night.HELD])
        self.assertEqual(new_rec[night.OVERRIDE_OF], "d" * 16)
        self.assertNotIn("auto_advance", new_rec)
        shown, prompt_text, _ = answer_message(new_rec, {"fmt": {"answers": ["JSON"]}}, "", [])
        self.assertTrue(prompt_text.startswith(night.override_notice()))
        self.assertFalse(shown.startswith(night.override_notice()))
        parsed_ov = web_said.said({"content": prompt_text}, new_rec)
        self.assertEqual(parsed_ov["by"], "owner")
        self.assertIn("JSON", parsed_ov["display"])
        matched = web_said.answer_record({"content": prompt_text, "time": NIGHT + 900},
                                         [{**new_rec, "answers": {"fmt": {"answers": ["JSON"]}}}])
        self.assertEqual(matched["token"], new_rec["token"])

    def test_web_said_and_morning_digest_audit(self):
        _, stamped = self.save("e" * 16)
        done = {**stamped, "status": "answered", "response_kind": night.KIND,
                "answers": {"fmt": {"answers": ["CSV（推荐）"]}},
                "answer_by": {"party": "bridge", "channel": "auto"},
                "supplement": night.note(stamped), "answered_at": NIGHT + 600}
        (self.ctx_topic.state_dir / "questions" / f"{'e' * 16}.json").write_text(
            json.dumps(done, ensure_ascii=False), encoding="utf-8"
        )
        _, text, _ = answer_message(done, done["answers"], "", [])
        view = web_said.said({"content": text}, done)
        self.assertEqual(view["by"], "auto")
        self.assertNotIn("note", view)  # Model-only instruction stays off the user bubble.

        open_item = web_pairing.question(stamped, self.ctx_topic.topic_id, 1)
        self.assertTrue(open_item["auto_advance_holdable"])
        self.assertIn("02:10", open_item["auto_advance_hint"])

        collected = digest_panel.collect(self.ctx_topic.state_dir, "oc_chat", END + 1800, NIGHT - 3600, END + 1800)
        self.assertEqual(len(collected.get("auto_advanced") or []), 1)
        self.assertEqual(collected["auto_advanced"][0]["pick"], "CSV（推荐）")
        card = json.dumps(digest_cards.digest_card(collected), ensure_ascii=False)
        self.assertIn("**自动推进**", card)
        self.assertIn("夜里按推荐选了「CSV（推荐）」", card)
        self.assertIn("夜里按推荐选了「CSV（推荐）」", digest_cards.digest_text(collected))


# 忙碌托管 on from 13:50 until 16:00 (Asia/Shanghai), back to 夜间托管 then; its cards wait 5 minutes.
BUSY_UNTIL = DAY + 2 * 3600
BUSY = butler_settings.Settings(quiet_hours="22:00-09:00", night_auto_advance=10, autonomy_mode="busy", busy_since=DAY - 600,
                                busy_until=BUSY_UNTIL, busy_return_mode="night", busy_wait_minutes=5)


class AutonomyModeTest(unittest.TestCase):
    """托管模式 (core/night_auto_advance.py ``mode``, ``switch``, ``expired``): one field in main-thread.json, read from an older file's
    ``night_auto_advance`` when it has none; 忙碌托管 is on for a while, day or night, then back to the mode it was turned on from."""

    def test_an_older_file_reads_as_the_mode_it_meant_and_the_mode_field_wins(self):
        self.assertEqual(night.mode(butler_settings.from_json({}), DAY), night.MANUAL)
        self.assertEqual(night.mode(butler_settings.from_json({"night_auto_advance": 0}), NIGHT), night.MANUAL)
        self.assertEqual(night.mode(butler_settings.from_json({"night_auto_advance": 10}), NIGHT), night.NIGHT)
        # A hand edit that disagrees: the mode field is the one source.
        self.assertEqual(night.mode(butler_settings.from_json({"autonomy_mode": "manual", "night_auto_advance": 10}), NIGHT),
                         night.MANUAL)
        self.assertEqual(night.mode(butler_settings.from_json({"autonomy_mode": "bogus", "night_auto_advance": 10}), NIGHT),
                         night.NIGHT)
        self.assertFalse(night.on(butler_settings.Settings(), DAY))
        self.assertTrue(night.on(ON, DAY))  # 夜间托管's turns are told all day, as before.

    def test_the_file_keeps_only_what_was_set_and_busy_fields_only_while_busy(self):
        data = butler_settings.to_json(butler_settings.Settings())
        for key in ("autonomy_mode", "busy_until", "busy_since", "busy_return_mode", "busy_wait_minutes", "max_per_topic"):
            self.assertNotIn(key, data)
        data = butler_settings.to_json(BUSY)
        self.assertEqual((data["autonomy_mode"], data["busy_until"], data["busy_return_mode"], data["busy_wait_minutes"]),
                         ("busy", BUSY_UNTIL, "night", 5))
        self.assertEqual(butler_settings.from_json(data), BUSY)
        back = dataclasses.replace(BUSY, autonomy_mode="night", busy_until=0.0, busy_since=0.0)
        self.assertNotIn("busy_until", butler_settings.to_json(back))
        # busy fields of a file that is not busy are not read.
        self.assertEqual(butler_settings.from_json({"autonomy_mode": "night", "busy_until": BUSY_UNTIL}).busy_until, 0.0)
        for raw, want in ((1, 1), ("3", 3), (0, None), (4, None), (True, None), ("x", None)):
            with self.subTest(cap=raw):
                self.assertEqual(butler_settings.parse_max_per_topic(raw), want)
        for raw, want in ((5, 5), ("10", 10), ("off", None), (0, None), (False, None), (999, None)):
            with self.subTest(wait=raw):
                self.assertEqual(butler_settings.parse_busy_wait(raw), want)

    def test_switching_modes_sets_the_fields_together(self):
        manual = butler_settings.Settings()
        on = night.switch(manual, "busy_2h", DAY)
        self.assertEqual(on, {"autonomy_mode": "busy", "busy_until": DAY + 7200, "busy_since": DAY, "busy_return_mode": "manual"})
        self.assertEqual(night.switch(ON, "busy_4h", DAY)["busy_return_mode"], "night")
        self.assertEqual(night.switch(ON, "busy_today", DAY)["busy_until"],
                         datetime.datetime(2026, 12, 12, 0, 0, tzinfo=ZONE).timestamp())
        # Already busy: only its end moves; its start and the mode it returns to stay.
        self.assertEqual(night.switch(BUSY, "busy_4h", DAY), {"busy_until": DAY + 4 * 3600})
        self.assertEqual(night.switch(BUSY, "busy", DAY), {})
        self.assertIsNone(night.switch(ON, "busy", DAY))
        self.assertIsNone(night.switch(ON, "always", DAY))
        # 严格手动 writes the old field 0, so an older release reading the file never goes on either.
        self.assertEqual(night.switch(BUSY, "manual", DAY),
                         {"autonomy_mode": "manual", "night_auto_advance": 0, "busy_until": 0.0, "busy_since": 0.0})
        self.assertEqual(night.switch(manual, "night", DAY), {"autonomy_mode": "night", "night_auto_advance": 10})
        self.assertEqual(night.switch(dataclasses.replace(ON, autonomy_mode="night"), "night", DAY), {})
        # 夜间自动推进's own row: under 忙碌托管 it changes what it returns to, else the mode.
        self.assertEqual(night.night_switch(BUSY, 0, DAY), {"night_auto_advance": 0, "busy_return_mode": "manual"})
        self.assertEqual(night.night_switch(manual, 20, DAY), {"night_auto_advance": 20, "autonomy_mode": "night"})

    def test_busy_falls_back_to_the_mode_it_was_turned_on_from_once_over(self):
        self.assertEqual(night.mode(BUSY, BUSY_UNTIL - 1), night.BUSY)
        self.assertEqual(night.mode(BUSY, BUSY_UNTIL), night.NIGHT)  # Before the watcher writes it back too.
        self.assertEqual(night.expired(BUSY, BUSY_UNTIL - 1), {})
        self.assertEqual(night.expired(BUSY, BUSY_UNTIL), {"autonomy_mode": "night", "busy_until": 0.0, "busy_since": 0.0})
        self.assertEqual(night.expired(ON, BUSY_UNTIL), {})
        manual_after = dataclasses.replace(BUSY, busy_return_mode="manual")
        self.assertEqual(night.mode(manual_after, BUSY_UNTIL + 60), night.MANUAL)
        self.assertFalse(night.on(manual_after, BUSY_UNTIL + 60))

    def test_busy_stamps_by_day_with_its_own_wait_and_end(self):
        stamped = night.stamp(record(created_at=DAY), BUSY, DAY)
        self.assertEqual(stamped, {"auto_advance": planned(DAY + 300, 300, BUSY_UNTIL, "busy", "忙碌托管")})
        self.assertEqual(night.stamp(record(), BUSY, BUSY_UNTIL - 200), {})  # Its wait would run past 忙碌托管's end.
        self.assertEqual(night.stamp(record(), ON, DAY), {})  # 夜间托管 by day: none.
        self.assertEqual(night.stamp(record(), dataclasses.replace(BUSY, autonomy_mode="manual"), DAY), {})
        found = night.window(BUSY, DAY)
        self.assertEqual((found.mode, found.start, found.end, found.wait), ("busy", DAY - 600, BUSY_UNTIL, 300))
        self.assertTrue(night.stamp(record(), BUSY, DAY, went_on(1, DAY - 60)))
        self.assertEqual(night.stamp(record(), BUSY, DAY, went_on(2, DAY - 60)), {})

    def test_a_busy_card_goes_on_only_while_busy_and_a_night_card_only_while_the_night_part_is_on(self):
        busy_card = {**record(question_message_id="om_q"), **night.stamp(record(), BUSY, DAY)}
        self.assertEqual(night.verdict(busy_card, BUSY, DAY + 60), night.WAIT)
        self.assertEqual(night.verdict(busy_card, BUSY, DAY + 300), night.DUE)
        self.assertEqual(night.verdict(busy_card, dataclasses.replace(BUSY, autonomy_mode="night"), DAY + 300), "忙碌托管已结束")
        self.assertEqual(night.verdict(busy_card, BUSY, BUSY_UNTIL), "忙碌托管已结束")
        night_card = {**record(question_message_id="om_q"), **night.stamp(record(), ON, NIGHT)}
        busy_at_night = dataclasses.replace(BUSY, busy_since=NIGHT + 60, busy_until=NIGHT + 7200)
        self.assertEqual(night.verdict(night_card, busy_at_night, NIGHT + 600), night.DUE)  # Busy returns to 夜间托管.
        self.assertNotIn(night.verdict(night_card, dataclasses.replace(busy_at_night, busy_return_mode="manual"), NIGHT + 600),
                         (night.DUE, night.WAIT))


class BusyGuardrailsTest(unittest.TestCase):
    """The same allow list in 忙碌托管 as at night, never wider: only a single choice of kind other with one 推荐; the five kinds,
    owner_asked, blocked and what is never done unattended are the owner's whatever the turn marked."""

    def test_only_a_safe_single_choice_goes_on_under_busy(self):
        self.assertTrue(night.stamp(record(), BUSY, DAY))
        held = {
            "deploy": allowed(kind="deploy"), "delete": allowed(kind="delete"), "spend": allowed(kind="spend"),
            "send": allowed(kind="send"), "occupy": allowed(kind="occupy"), "owner_asked": allowed(kind="owner_asked"),
            "blocked": allowed(kind="blocked"),
            "deploy words": allowed(question="要不要部署上线到本机？"), "delete words": allowed(question="删掉旧分支吗？"),
            "spend words": allowed(question="要不要买更多额度？"), "send words": allowed(question="要不要发到群里通知大家？"),
            "occupy words": allowed(question="要不要现在跑全量跑批？"),
            "merge words": allowed(question="测完直接合入主干吗？"), "push words": allowed(question="把分支推到远端吗？"),
            "batch config": allowed(question="要不要批量换配置？"), "device": allowed(question="在远端用 covey device 重启吗？"),
            # The same, put another way: never only the literal words.
            "git push": allowed(question="要不要 git push 到 origin？"), "push remote": allowed(question="push 到远端吗？"),
            "push up": allowed(question="把分支推上远端吗？"), "push origin": allowed(header="推送到 origin 吗"),
            "merge": allowed(question="要不要 merge 进主干？"), "commit to trunk": allowed(question="直接提交到主干吗？"),
            "batch edit": allowed(question="批量修改配置吗？"), "ssh": allowed(question="要不要 ssh 到 n175 上跑？"),
            "another machine": allowed(question="到另一台开发机上执行重启吗？"),
            "in an option": allowed(options=[{"label": "合进 main（推荐）"}, {"label": "先留在分支"}]),
            "multiple": allowed(multiple=True), "no recommended": allowed(options=[{"label": "CSV"}, {"label": "JSON"}]),
            "approval": allowed(options=[{"label": "同意（推荐）", "grants_approval": True}, {"label": "不同意"}]),
            "secret": allowed(isSecret=True), "not marked": allowed(night_auto=False),
        }
        for name, question in held.items():
            with self.subTest(name):
                self.assertEqual(night.stamp(record(question), BUSY, DAY), {})
                self.assertTrue(night.refusal(record(question)))
        # Words that only look alike stay allowed: the card still goes on.
        for question in ("要不要把推荐项改成 JSON？", "main 函数里先打印日志吗？", "按主题分组还是按时间？"):
            with self.subTest(question):
                self.assertTrue(night.stamp(record(allowed(question=question)), BUSY, DAY))
        # A card stamped before the modes (no ``mode``: a night card) never goes on by day under 忙碌托管 as it was stamped: its
        # window goes on otherwise (MOVED), and the watcher stamps it again with 忙碌托管's whole wait from then.
        old = {**record(question_message_id="om_q"), "auto_advance": {"at": DAY + 60, "wait": 600, "until": BUSY_UNTIL}}
        self.assertEqual(night.verdict(old, BUSY, DAY + 120), night.MOVED)
        # A stamped card whose question changed to one of them is dropped, not answered.
        stamped = {**record(question_message_id="om_q"), **night.stamp(record(), BUSY, DAY)}
        self.assertNotIn(night.verdict({**stamped, "questions": [allowed(kind="owner_asked")]}, BUSY, DAY + 300),
                         (night.DUE, night.WAIT))


class BusyBridgeTest(QuestionFixture, unittest.TestCase):
    def settings(self, **fields):
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {
            "quiet_hours": "22:00-09:00", "night_auto_advance": 10, "autonomy_mode": "busy", "busy_since": DAY - 600,
            "busy_until": BUSY_UNTIL, "busy_return_mode": "night", "busy_wait_minutes": 5, **fields})

    def save(self, token=None, **extra):
        tok = token or self.token
        saved = {**self.record, "token": tok, "questions": [allowed()], "created_at": DAY,
                 **night.stamp(record(), BUSY, DAY), "question_message_id": "om_q", **extra}
        path = self.ctx_topic.state_dir / "questions" / f"{tok}.json"
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        return path, saved

    def watcher(self):
        topics = SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, {"chat_id": chat}))
        return NightAutoAdvance(self.app.runtime, topics), SimpleNamespace(state_dir=self.ctx_topic.state_dir)

    def test_a_card_saved_while_busy_by_day_is_stamped_when_registered(self):
        self.settings()
        with mock.patch("covey.app.questions.native_questions.time.time", return_value=DAY):
            _, saved, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-b", "isBlocking": True, "questions": [allowed()]},
                None, defer_question=True)
        self.assertEqual(saved["auto_advance"], planned(DAY + 300, 300, BUSY_UNTIL, "busy", "忙碌托管"))

    def test_the_bridge_answers_a_busy_card_as_itself_never_as_the_owners_decision(self):
        self.settings()
        path, _ = self.save()
        watcher, ctx = self.watcher()
        with mock.patch("covey.app.project.project_context.memstore.add_decision") as decided, \
                mock.patch.object(self.app.questions, "submit_answer", wraps=self.app.questions.submit_answer) as submit:
            self.assertEqual(watcher.tick(ctx, now=DAY + 300), [self.token])
        by = submit.call_args.kwargs["by"]
        self.assertEqual((by.party, by.channel), ("bridge", "auto"))
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["response_kind"], saved["answer_by"]), (night.KIND, {"party": "bridge", "channel": "auto"}))
        self.assertNotIn("chose_recommended", saved)
        self.assertTrue(saved["supplement"].startswith("（忙碌托管自动推进：用户 5 分钟没回"))
        decided.assert_not_called()
        self.assertTrue(answers.answer_title(saved, saved["answers"]).startswith("忙碌托管自动推进："))
        view = web_said.said({"content": answer_message(saved, saved["answers"], "", [])[1]}, saved)
        self.assertEqual(view["by"], "auto")
        self.assertNotIn("note", view)

    def test_the_watcher_ends_busy_on_time_and_drops_its_stamped_cards(self):
        self.settings()
        path, _ = self.save()
        heard = []
        butler_settings.listen(heard_of := lambda state, before, after: heard.append((before, after)))
        self.addCleanup(butler_settings._listeners.remove, heard_of)
        watcher, ctx = self.watcher()
        with mock.patch.object(self.app.questions, "paint_question_state") as paint:
            self.assertEqual(watcher.tick(ctx, now=BUSY_UNTIL + 5), [])
        written = json.loads((self.ctx_topic.state_dir / butler_settings.FILE).read_text(encoding="utf-8"))
        self.assertEqual(written["autonomy_mode"], "night")
        self.assertNotIn("busy_until", written)
        self.assertEqual(written["night_auto_advance"], 10)
        self.assertEqual(heard[-1][1].autonomy_mode, "night")  # The settings' listeners are told.
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "pending")
        self.assertNotIn("auto_advance", saved)
        paint.assert_called_once()
        self.assertNotIn("忙碌托管", text_of(question_element(paint.call_args.args[1])))
        # The next look finds nothing more to end: the file is not written again.
        with mock.patch("covey.core.butler_settings.revise") as revise:
            watcher.tick(ctx, now=BUSY_UNTIL + 40)
        revise.assert_not_called()

    def test_the_owner_going_back_to_manual_during_a_look_stops_the_cards_it_has_not_answered(self):
        # The look read the settings once: the cards after the switch were answered for him all the same.
        self.settings()
        paths = [self.save(token)[0] for token in ("a" * 16, "c" * 16)]
        watcher, ctx = self.watcher()
        real = self.app.questions.submit_answer

        def answered_then_switched(*args, **kwargs):
            try:
                return real(*args, **kwargs)
            finally:
                self.settings(autonomy_mode="manual", night_auto_advance=0)

        with mock.patch.object(self.app.questions, "submit_answer", side_effect=answered_then_switched), \
                mock.patch.object(self.app.questions, "paint_question_state"):
            self.assertEqual(len(watcher.tick(ctx, now=DAY + 300)), 1)
        statuses = sorted(json.loads(p.read_text(encoding="utf-8"))["status"] for p in paths)
        self.assertEqual(statuses, ["answered", "pending"])

    def test_the_owner_leaving_busy_early_drops_its_cards_at_the_next_look(self):
        self.settings(autonomy_mode="manual", night_auto_advance=0)
        path, _ = self.save()
        watcher, ctx = self.watcher()
        with mock.patch.object(self.app.questions, "paint_question_state"):
            self.assertEqual(watcher.tick(ctx, now=DAY + 300), [])
        self.assertNotIn("auto_advance", json.loads(path.read_text(encoding="utf-8")))

    def test_the_cap_per_topic_counts_one_busy_window(self):
        self.settings()
        paths = [self.save(token)[0] for token in ("a" * 16, "c" * 16, "e" * 16)]
        watcher, ctx = self.watcher()
        with mock.patch.object(self.app.questions, "paint_question_state"):
            self.assertEqual(len(watcher.tick(ctx, now=DAY + 300)), 2)  # The default: two.
        statuses = sorted(json.loads(p.read_text(encoding="utf-8"))["status"] for p in paths)
        self.assertEqual(statuses, ["answered", "answered", "pending"])
        # The same topic's next card in the same 忙碌托管 is not stamped any more.
        with mock.patch("covey.app.questions.native_questions.time.time", return_value=DAY + 400):
            _, later, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-c", "isBlocking": True, "questions": [allowed()]},
                None, defer_question=True)
        self.assertNotIn("auto_advance", later)

    def test_the_owners_cap_of_three(self):
        self.settings(max_per_topic=3)
        for token in ("a" * 16, "c" * 16, "e" * 16):
            self.save(token)
        watcher, ctx = self.watcher()
        self.assertEqual(len(watcher.tick(ctx, now=DAY + 300)), 3)

    def test_the_turn_is_told_while_busy_and_not_once_it_is_over(self):
        from covey.app.turns.runs import Runs

        runs, job = Runs.__new__(Runs), SimpleNamespace(topic_id="ab" * 16, chat_id="oc")
        ctx = SimpleNamespace(options={}, topic_id="ab" * 16, state_dir=self.ctx_topic.state_dir)
        self.settings(busy_return_mode="manual", night_auto_advance=0)
        with mock.patch("covey.app.turns.runs.is_lead", return_value=False), \
                mock.patch("covey.app.turns.runs.traits", return_value=SimpleNamespace(own_turn=False)):
            with mock.patch("covey.app.turns.runs.time.time", return_value=DAY):
                self.assertIn(checkpoint.NIGHT_AUTO_RULE, Runs.checkpoint_rules(runs, ctx, job))
            with mock.patch("covey.app.turns.runs.time.time", return_value=BUSY_UNTIL + 1):
                self.assertNotIn(checkpoint.NIGHT_AUTO_RULE, Runs.checkpoint_rules(runs, ctx, job))
        self.assertIn("多选题", checkpoint.NIGHT_AUTO_RULE)
        self.assertIn("忙碌托管", checkpoint.NIGHT_AUTO_RULE)


class BusyCardTest(unittest.TestCase):
    def test_the_open_card_says_the_mode_when_it_ends_and_when_it_goes_on(self):
        stamped = {**record(created_at=DAY), **night.stamp(record(), BUSY, DAY)}
        self.assertEqual(night.hint(stamped), "忙碌托管中（到 16:00）：14:05 前没人回，就按推荐项继续")
        card = json.dumps(question_card(stamped, "T70"), ensure_ascii=False)
        self.assertIn("忙碌托管中（到 16:00）：14:05 前没人回", card)
        self.assertIn(HOLD_AUTO_KIND, card)  # 先等我 as at night.

    def test_the_answered_card_says_busy_and_keeps_stop_and_override(self):
        stamped = {**record(created_at=DAY), **night.stamp(record(), BUSY, DAY)}
        done = {**stamped, "status": "answered", "response_kind": night.KIND, "answers": {"fmt": {"answers": ["CSV（推荐）"]}},
                "answer_by": {"party": "bridge", "channel": "auto"}, "supplement": night.note(stamped),
                "continuation_job_id": 8, "delivery_state": "running", "answered_at": DAY + 300}
        self.assertTrue(settled_title(done).startswith("#7 的提问 · 忙碌托管已自动推进 → #8"))
        self.assertIn("忙碌托管已自动推进：选了「CSV（推荐）」", settled_line(done)["content"])
        self.assertIn("忙碌托管期间 5 分钟没人回", settled_summary(done))
        self.assertEqual([b["behaviors"][0]["value"]["kind"] for b in settled_buttons(done)], [STOP_AUTO_KIND, OVERRIDE_AUTO_KIND])
        stopped = {**done, night.CONTROL: {"stopped_at": DAY + 400}}
        self.assertIn("已停掉忙碌托管自动推进", settled_title(stopped))
        self.assertIn("已停掉忙碌托管自动推进", settled_line(stopped)["content"])
        # The page: the open card says which mode, the answered one how it closed.
        open_item = web_pairing.question({**stamped, "question_message_id": "om_q"}, "t" * 16, 1)
        self.assertEqual((open_item["auto_advance_mode"], open_item["auto_advance_at"]), ("busy", DAY + 300))
        self.assertTrue(open_item["auto_advance_hint"].startswith("忙碌托管中"))
        item = web_pairing.question(done, "t" * 16, 1)
        self.assertEqual((item["closed_by"], item["auto_advance_mode"]), ("night_auto", "busy"))
        # One stamped at night, and one from before the modes (its stamp has no mode), are night's; the owner's own has none.
        at_night = {**done, night.RECORD: {**done[night.RECORD], "mode": night.NIGHT}}
        before_modes = {**done, night.RECORD: {k: v for k, v in done[night.RECORD].items() if k != "mode"}}
        for row in (at_night, before_modes):
            self.assertEqual(web_pairing.question(row, "t" * 16, 1)["auto_advance_mode"], "night")
        self.assertNotIn("auto_advance_mode", web_pairing.question({**done, "response_kind": ""}, "t" * 16, 1))
        self.assertIn("忙碌托管期间没人回", web_pairing.settled_words(done))
        self.assertEqual(digest_cards.auto_pick({"pick": "CSV", "mode": "busy"}), "忙碌托管时按推荐选了「CSV」")


class ExtendAndControlsTest(unittest.TestCase):
    def test_plus_one_hour_moves_busys_end_never_past_twelve_hours_and_not_once_it_is_over(self):
        self.assertEqual(night.switch(BUSY, night.BUSY_EXTEND, DAY), {"busy_until": BUSY_UNTIL + 3600})
        far = dataclasses.replace(BUSY, busy_until=DAY + 11.5 * 3600)
        self.assertEqual(night.switch(far, night.BUSY_EXTEND, DAY), {"busy_until": DAY + 12 * 3600})
        self.assertEqual(night.switch(dataclasses.replace(BUSY, busy_until=DAY + 12 * 3600), night.BUSY_EXTEND, DAY), {})
        late = dataclasses.replace(BUSY, busy_until=datetime.datetime(2026, 12, 11, 23, 59, tzinfo=ZONE).timestamp())
        self.assertEqual(night.clock(night.switch(late, night.BUSY_EXTEND, DAY)["busy_until"]), "00:59")  # Past midnight.
        self.assertIsNone(night.switch(BUSY, night.BUSY_EXTEND, BUSY_UNTIL + 1))  # Over: not turned on again by it.
        self.assertIsNone(night.switch(ON, night.BUSY_EXTEND, DAY))

    def test_where_a_card_that_went_on_stands_and_what_can_still_be_done(self):
        done = {**record(), "status": "answered", "response_kind": night.KIND, "continuation_job_id": 8,
                "delivery_state": "running"}
        stopped = {**done, night.CONTROL: {"stopped_at": DAY}}
        chosen = {**done, night.CONTROL: {"stopped_at": DAY, "overridden_at": DAY + 60, "override_token": "c" * 16}}
        for card, status, state, can_stop, can_override in (
                (done, "", "running", True, True), (done, "queued", "running", True, True),
                (done, "done", "done", False, True), (done, "interrupted", "failed", False, True),
                ({**done, "delivery_state": ""}, "", "advanced", True, True),
                (stopped, "running", "stopped", False, True), (chosen, "cancelled", "overridden", False, False)):
            with self.subTest(state=state, status=status):
                found = night.controls(card, status)
                self.assertEqual((found["state"], found["can_stop"], found["can_override"]), (state, can_stop, can_override))
                self.assertEqual(found["state_label"], night.STATE_WORDS[state])
        found = night.controls(chosen, "")
        self.assertEqual((found["stopped_at"], found["overridden_at"], found["override_token"]), (DAY, DAY + 60, "c" * 16))
        self.assertNotIn("override_token", night.controls(done, ""))


class WebControlsTest(QuestionFixture, unittest.TestCase):
    """The page's 停下来 and 改选 of a card that went on by itself (app/web/web_ops.py ``auto_control``), as its card's buttons."""

    def setUp(self):
        super().setUp()
        self.state = self.ctx_topic.state_dir
        topics = SimpleNamespace(target=lambda _state, _key, _chat: (self.app, self.ctx_topic, None))
        self.ops = web_ops.Ops(SimpleNamespace(runtime=self.app.runtime, topics=topics, state_dir=self.state))
        self.done = "d" * 16
        saved = {**self.record, "token": self.done, "questions": [allowed()], "created_at": NIGHT,
                 **night.stamp(record(), ON, NIGHT), "question_message_id": "om_q", "status": "answered",
                 "response_kind": night.KIND, "answers": {"fmt": {"answers": ["CSV（推荐）"]}},
                 "answer_by": {"party": "bridge", "channel": "auto"}, "answered_at": NIGHT + 600,
                 "continuation_job_id": 8, "delivery_state": "running"}
        write_json(self.state / "questions" / f"{self.done}.json", saved)

    def answer(self, op, token=None, **payload):
        return self.ops.answer(Path(self.state), "oc_chat", {"op_id": op, "topic_key": self.ctx_topic.topic_id},
                               {"token": token or self.done, **payload})

    def saved(self, token=None):
        return json.loads((self.state / "questions" / f"{token or self.done}.json").read_text(encoding="utf-8"))

    @contextlib.contextmanager
    def stopping(self):
        """No task runner has the turn: it is stopped here (TaskControls.cancel_reply_job_from_card, its call kept)."""
        with mock.patch("covey.app.runner_ipc.runner_for", return_value=None), \
                mock.patch.object(self.app.controls, "cancel_reply_job_from_card", return_value=True) as cancel:
            yield cancel

    def test_the_pages_stop_marks_the_card_and_stops_the_turn_it_started(self):
        listed = web_autonomy.recent(self.state, "oc_chat", NIGHT + 3600)["recent"]
        self.assertEqual([(each["token"], each["state"], each["can_stop"]) for each in listed], [(self.done, "running", True)])
        before = web_autonomy.stamp(self.state)
        with self.stopping() as cancel:
            said = self.answer("op-stop-1", stop_auto=True)
        self.assertTrue(said.startswith("已停下来"), said)
        value = cancel.call_args.args[1]
        self.assertEqual((value["job_id"], value["by"]), ("8", "web"))
        self.assertTrue(self.saved()[night.CONTROL]["stopped_at"])
        found = web_pairing.question(self.saved(), self.ctx_topic.topic_id, 1)["auto_control"]
        self.assertEqual((found["state"], found["can_stop"], found["can_override"]), ("stopped", False, True))
        # 设置's list is read again: the index moved.
        self.assertNotEqual(web_autonomy.stamp(self.state), before)
        self.assertEqual(web_autonomy.recent(self.state, "oc_chat", NIGHT + 3600)["recent"][0]["state"], "stopped")
        with self.stopping() as cancel:
            self.assertEqual(self.answer("op-stop-2", stop_auto=True), "这次自动推进之前已经停下来了")
        cancel.assert_not_called()

    def test_the_pages_override_takes_the_pick_back_with_a_new_card_and_stops_the_turn(self):
        with self.stopping() as cancel:
            said = self.answer("op-ov-1", override_auto=True)
        self.assertTrue(said.startswith("已撤回自动选的推荐项"), said)
        self.assertEqual(cancel.call_args.args[1]["by"], "web")
        control = self.saved()[night.CONTROL]
        fresh = self.saved(control["override_token"])
        self.assertEqual((fresh["status"], fresh[night.HELD], fresh[night.OVERRIDE_OF]), ("pending", True, self.done))
        found = web_pairing.question(self.saved(), self.ctx_topic.topic_id, 1)["auto_control"]
        self.assertEqual((found["state"], found["can_stop"], found["can_override"], found["override_token"]),
                         ("overridden", False, False, control["override_token"]))
        with self.stopping() as cancel:
            self.assertEqual(self.answer("op-ov-2", override_auto=True), "之前已经改选过了，新问题卡在等你重选")
            self.assertEqual(self.answer("op-stop-3", stop_auto=True), "这次自动推进之前已经停下来了")
        cancel.assert_not_called()

    def test_the_cards_own_stop_stops_the_turn_too(self):
        # The card's 停下来 and the page's go one way (TaskControls.stop_auto): the card's names who clicked, not "web".
        event = {"chat_id": "oc_chat", "event_id": "ev-stop", "operator_id": "ou_user",
                 "action_value": {"kind": STOP_AUTO_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.done}}
        with self.stopping() as cancel:
            self.assertTrue(self.app.controls.auto_advance_action(self.ctx_topic, event))
        value = cancel.call_args.args[1]
        self.assertEqual((value["job_id"], "by" in value, cancel.call_args.kwargs["operator"]), ("8", False, "ou_user"))
        self.assertTrue(self.saved()[night.CONTROL]["stopped_at"])

    def test_a_card_that_did_not_go_on_by_itself_has_nothing_to_stop(self):
        for flag in ("stop_auto", "override_auto"):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                self.answer("op-x", token=self.token, **{flag: True})
        self.assertEqual(self.saved(self.token)["status"], "pending")
        self.assertNotIn("auto_control", web_pairing.question({**self.saved(self.token), "question_message_id": "om_q"},
                                                             self.ctx_topic.topic_id, 1))

    def test_the_turn_it_started_says_where_the_card_stands(self):
        job = {"job_id": 8, "status": "done"}
        found = web_pairing.question(self.saved(), self.ctx_topic.topic_id, 1, records=[job])["auto_control"]
        self.assertEqual((found["state"], found["state_label"], found["can_stop"]), ("done", "已做完", False))


class AutonomySettingsTest(SettingsCase):
    def op(self, **payload):
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": "op1", "payload": payload})

    def autonomy(self):
        return self.snap()["config"]["autonomy"]

    def test_the_config_carries_the_mode_and_its_rows(self):
        found = self.autonomy()
        self.assertEqual((found["mode"], found["words"], found["busy_until"], found["busy_return_mode"]),
                         ("manual", "严格手动", None, None))
        self.assertEqual((found["night_minutes"], found["busy_wait_minutes"], found["max_per_topic"]), (10, 10, 2))
        rows = {row["kind"]: row for row in found["rows"]}
        self.assertEqual(set(rows), set(settings_rows.AUTONOMY_KINDS))
        mode = rows[settings_rows.AUTONOMY_MODE]
        self.assertEqual((mode["current"], mode["editable"]), ("manual", True))
        self.assertEqual([o["value"] for o in mode["options"]], ["manual", "night", "busy_2h", "busy_4h", "busy_today"])
        self.assertTrue(mode["when"])

    def test_the_page_turns_busy_on_and_off_and_sets_its_wait_and_the_cap(self):
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="20")[0], "done")
        self.assertEqual(butler_settings.load(self.ctx.state_dir).autonomy_mode, "night")
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="busy_2h")[0], "done")
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual((saved.autonomy_mode, saved.busy_return_mode, saved.night_auto_advance), ("busy", "night", 20))
        found = self.autonomy()
        self.assertEqual(found["mode"], "busy")
        self.assertEqual(found["busy_until"], saved.busy_until)
        self.assertTrue(found["words"].startswith("忙碌托管中，到 ") and found["words"].endswith("回到夜间托管"))
        self.assertEqual({row["kind"]: row for row in found["rows"]}[settings_rows.AUTONOMY_MODE]["current"], "busy")
        self.assertEqual(self.op(what="row", kind=settings_rows.BUSY_WAIT, option="5")[0], "done")
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTO_CAP, option="3")[0], "done")
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual((saved.busy_wait_minutes, saved.max_per_topic), (5, 3))
        for kind, option in ((settings_rows.AUTO_CAP, "9"), (settings_rows.BUSY_WAIT, "off"),
                             (settings_rows.AUTONOMY_MODE, "always")):
            with self.subTest(kind=kind, option=option):
                self.assertEqual(self.op(what="row", kind=kind, option=option)[0], "failed")
        # 夜间自动推进's own row under 忙碌托管: only what it returns to.
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="off")[0], "done")
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual((saved.autonomy_mode, saved.busy_return_mode, saved.night_auto_advance), ("busy", "manual", 0))
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="manual")[0], "done")
        written = json.loads((self.ctx.state_dir / butler_settings.FILE).read_text())
        self.assertEqual((written["autonomy_mode"], written["night_auto_advance"]), ("manual", 0))
        self.assertNotIn("busy_until", written)

    def test_a_click_racing_busys_end_is_worked_out_from_the_file_under_the_lock(self):
        # The watcher already wrote 忙碌托管 back to 夜间托管; the page's click read the settings just before that.
        write_json(self.ctx.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "autonomy_mode": "night",
                                                               "night_auto_advance": 10})
        stale = dataclasses.replace(BUSY, busy_until=9e9)
        with mock.patch("covey.core.butler_settings.load", return_value=stale), \
                mock.patch("covey.app.web.web_rules.butler_settings.load", return_value=stale):
            self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="off")[0], "done")
        written = json.loads((self.ctx.state_dir / butler_settings.FILE).read_text())
        self.assertEqual((written["autonomy_mode"], written["night_auto_advance"]), ("manual", 0))

    def test_plus_one_hour_extends_busy_and_says_why_not_once_it_is_over_or_at_its_cap(self):
        extend = dict(what="row", kind=settings_rows.AUTONOMY_MODE, option=night.BUSY_EXTEND)
        self.assertEqual(self.op(**extend), ("failed", night.EXTEND_OVER))  # 严格手动: nothing to extend.
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="busy_2h")[0], "done")
        until = butler_settings.load(self.ctx.state_dir).busy_until
        status, said = self.op(**extend)
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual((status, saved.busy_until, saved.autonomy_mode), ("done", until + 3600, "busy"))
        self.assertEqual(said, f"已延长 1 小时：忙碌托管到 {night.clock(saved.busy_until)}，到点回到严格手动。")
        butler_settings.update(self.ctx.state_dir, busy_until=time.time() + 13 * 3600)
        self.assertEqual(self.op(**extend), ("failed", night.EXTEND_CAPPED))

    def test_plus_one_hour_near_its_cap_says_how_far_it_really_went(self):
        extend = dict(what="row", kind=settings_rows.AUTONOMY_MODE, option=night.BUSY_EXTEND)
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="busy_2h")[0], "done")
        for short, gained in ((150, "2 分钟"), (20, "不到 1 分钟")):
            with self.subTest(short=short):
                butler_settings.update(self.ctx.state_dir, busy_until=time.time() + 12 * 3600 - short)
                status, said = self.op(**extend)
                saved = butler_settings.load(self.ctx.state_dir)
                self.assertEqual(status, "done")
                self.assertEqual(said, f"只延长了 {gained}：忙碌托管最多开到现在起 12 小时，"
                                       f"已延到上限 {night.clock(saved.busy_until)}，到点回到严格手动。")

    def test_plus_one_hour_racing_busys_end_extends_nothing(self):
        # The watcher already wrote 忙碌托管 back to 夜间托管; the page's click read the settings just before that.
        write_json(self.ctx.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "autonomy_mode": "night",
                                                               "night_auto_advance": 10})
        stale = dataclasses.replace(BUSY, busy_since=time.time() - 600, busy_until=time.time() + 600)
        with mock.patch("covey.core.butler_settings.load", return_value=stale):
            self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option=night.BUSY_EXTEND),
                             ("failed", night.EXTEND_OVER))
        written = json.loads((self.ctx.state_dir / butler_settings.FILE).read_text())
        self.assertEqual(written["autonomy_mode"], "night")
        self.assertNotIn("busy_until", written)

    def test_the_config_lists_the_cards_that_went_on_lately_newest_first(self):
        questions, now, topic = self.ctx.state_dir / "questions", time.time(), "ab" * 16
        stamp = {"at": now - 86400, "wait": 600, "until": now, "mode": "busy"}

        def went_on(n, at, **extra):
            write_json(questions / f"{n:016x}.json", {
                "token": f"{n:016x}", "topic_id": topic, "chat_id": "dm", "status": "answered", "response_kind": night.KIND,
                "questions": [allowed()], "answers": {"fmt": {"answers": ["CSV（推荐）"]}}, "answered_at": at,
                night.RECORD: stamp, "continuation_job_id": 100 + n, "delivery_state": "running", **extra})
        for n in range(web_autonomy.RECENT_MOST + 2):
            went_on(n, now - 3600 - n * 60)
        went_on(99, now - 8 * 86400)  # Older than a week.
        went_on(98, now - 60, response_kind="answer")  # The owner's own answer.
        found = self.autonomy()
        self.assertEqual((found["recent_total"], len(found["recent"])), (web_autonomy.RECENT_MOST + 2, web_autonomy.RECENT_MOST))
        first = found["recent"][0]
        self.assertEqual((first["token"], first["topic_key"], first["pick"], first["mode"], first["state"], first["can_stop"]),
                         (f"{0:016x}", topic, "CSV（推荐）", "busy", "running", True))
        self.assertEqual(first["at"], now - 3600)
        self.assertEqual([each["at"] for each in found["recent"]], sorted((each["at"] for each in found["recent"]), reverse=True))
        # Stopped from its card: 设置 is pushed again, and lists it stopped.
        stamps = self.web.stamps()
        went_on(0, now - 3600, **{night.CONTROL: {"stopped_at": now}})
        self.assertNotEqual(self.web.stamps(), stamps)
        self.assertEqual(self.autonomy()["recent"][0]["state"], "stopped")

    def test_the_night_row_says_what_goes_on_and_under_busy_what_it_changes(self):
        # A hand edit that disagrees: the row says what the mode does (off), not the number alone.
        write_json(self.ctx.state_dir / butler_settings.FILE, {"autonomy_mode": "manual", "night_auto_advance": 20})
        found = self.snap()["config"]["night_auto_advance"]
        self.assertEqual((found["current"], found["minutes"]), ("off", 0))
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="busy_2h")[0], "done")
        found = self.snap()["config"]["night_auto_advance"]
        self.assertEqual(found["when"], web_rules.WHEN_NIGHT_AUTO_BUSY)
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="10"),
                         ("done", web_rules.SAVED_NIGHT_AUTO_BUSY))
        self.assertEqual(self.snap()["config"]["night_auto_advance"]["current"], "10")  # 忙碌托管 returns to 夜间托管 now.


class SideQuietOverBusyAutonomyTest(QuestionFixture, unittest.TestCase):
    """NEW-W50-4 guardrail: weekday 09:30-18:30 side-lane quiet (T233) takes precedence over 忙碌托管 (OBS-2 busy)."""

    MON_QUIET_TS = datetime.datetime(2026, 12, 7, 10, 30, tzinfo=ZONE).timestamp()
    MON_PRE_QUIET_TS = datetime.datetime(2026, 12, 7, 9, 25, tzinfo=ZONE).timestamp()
    MON_JUST_IN_QUIET_TS = datetime.datetime(2026, 12, 7, 9, 35, tzinfo=ZONE).timestamp()
    SAT_DAYTIME_TS = datetime.datetime(2026, 12, 12, 14, 0, tzinfo=ZONE).timestamp()

    def _set_topic_lane(self, lane: str) -> None:
        from covey.core.topics import topic_file

        path = topic_file(self.ctx_topic.state_dir, self.job.topic_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, {
            "topic_id": self.job.topic_id,
            "chat_id": self.job.chat_id,
            "root_id": "om_root_lane",
            "thread_id": "omt_lane",
            "workspace_name": "covey",
            "workdir": "/tmp",
            "lane": lane,
        })

    def _enable_busy(self, *, since: float, until: float) -> None:
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {
            "autonomy_mode": night.BUSY,
            "busy_since": since,
            "busy_until": until,
            "busy_wait_minutes": 10,
            "busy_return_mode": night.MANUAL,
            "quiet_hours": "22:00-09:00",
        })

    def test_side_lane_not_stamped_during_weekday_quiet_while_main_lane_and_weekend_are(self):
        import os

        self._enable_busy(since=self.MON_QUIET_TS - 600, until=self.MON_QUIET_TS + 7200)
        self._set_topic_lane("side")
        with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1"}, clear=False), \
                mock.patch("covey.app.questions.native_questions.time.time", return_value=self.MON_QUIET_TS):
            _, saved_side, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-side-busy", "isBlocking": True,
                                           "questions": [allowed()]}, None, defer_question=True)
        self.assertNotIn("auto_advance", saved_side)

        # Main-lane topic in the exact same weekday window IS stamped under busy autonomy.
        self._set_topic_lane("main")
        with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1"}, clear=False), \
                mock.patch("covey.app.questions.native_questions.time.time", return_value=self.MON_QUIET_TS):
            _, saved_main, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-main-busy", "isBlocking": True,
                                           "questions": [allowed()]}, None, defer_question=True)
        self.assertEqual(saved_main["auto_advance"]["mode"], night.BUSY)

        # Side-lane topic on Saturday (outside weekday quiet window) IS stamped under busy autonomy.
        self._set_topic_lane("side")
        self._enable_busy(since=self.SAT_DAYTIME_TS - 600, until=self.SAT_DAYTIME_TS + 7200)
        with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1"}, clear=False), \
                mock.patch("covey.app.questions.native_questions.time.time", return_value=self.SAT_DAYTIME_TS):
            _, saved_sat, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-sat-busy", "isBlocking": True,
                                           "questions": [allowed()]}, None, defer_question=True)
        self.assertEqual(saved_sat["auto_advance"]["mode"], night.BUSY)

        # Feature default-off (COVEY_SIDE_QUIET=0) preserves upstream busy behavior unchanged.
        self._enable_busy(since=self.MON_QUIET_TS - 600, until=self.MON_QUIET_TS + 7200)
        with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "0"}, clear=False), \
                mock.patch("covey.app.questions.native_questions.time.time", return_value=self.MON_QUIET_TS):
            _, saved_off, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-off-busy", "isBlocking": True,
                                           "questions": [allowed()]}, None, defer_question=True)
        self.assertEqual(saved_off["auto_advance"]["mode"], night.BUSY)

    def test_watcher_and_submit_block_pre_stamped_busy_card_on_side_lane_during_weekday_quiet(self):
        import os

        self._set_topic_lane("side")
        self._enable_busy(since=self.MON_PRE_QUIET_TS - 60, until=self.MON_PRE_QUIET_TS + 7200)
        pre_stamped = {
            **self.record,
            "questions": [allowed()],
            "created_at": self.MON_PRE_QUIET_TS,
            "question_message_id": "om_q_side",
            "auto_advance": {
                "at": self.MON_JUST_IN_QUIET_TS,
                "wait": 600,
                "until": self.MON_PRE_QUIET_TS + 7200,
                "mode": night.BUSY,
            },
        }
        self.path.write_text(json.dumps(pre_stamped, ensure_ascii=False))
        topics = SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, {"chat_id": chat}))
        watcher = NightAutoAdvance(self.app.runtime, topics)
        ctx = SimpleNamespace(state_dir=self.ctx_topic.state_dir)

        with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1"}, clear=False):
            # Defense-in-depth: direct submit_answer under lock refuses busy auto-advance during weekday side quiet.
            fields = {**night.picks(pre_stamped), night.FIELD: True, night.AT: self.MON_JUST_IN_QUIET_TS}
            with self.assertRaisesRegex(ValueError, "副线工作日静默优先于忙碌托管"):
                self.app.questions.submit_answer(
                    self.ctx_topic, "oc_chat", self.token, fields, "night-auto-" + self.token,
                    by=AnswerBy(party=turn_source.PARTY_BRIDGE, channel=AUTO))

            # Watcher tick must NOT answer, must drop the busy stamp, and must NOT push any new Feishu card.
            with mock.patch.object(self.app.questions, "submit_answer") as submit, \
                    mock.patch.object(self.app.messenger, "publish_card") as pub_card:
                answered = watcher.tick(ctx, now=self.MON_JUST_IN_QUIET_TS)
            self.assertEqual(answered, [])
            submit.assert_not_called()
            pub_card.assert_not_called()
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "pending")
            self.assertNotIn("auto_advance", saved)

    def test_auto_answered_continuation_never_pushes_side_lane_to_feishu_card_in_quiet_window(self):
        import os
        from covey.app import lane_routing
        from covey.app.butler import butler_relay

        self._set_topic_lane("side")
        auto_q = {
            **self.record,
            "status": "answered",
            "answer_event": "night-auto-" + self.token,
            "response_kind": night.KIND,
            "answer_by": {"party": turn_source.PARTY_BRIDGE, "channel": AUTO},
        }
        self.path.write_text(json.dumps(auto_q, ensure_ascii=False))
        cont_job = SimpleNamespace(
            job_id=99,
            topic_id=self.job.topic_id,
            chat_id=self.job.chat_id,
            message_id="answer-" + self.token,
            sender_id="",
            turn_source=turn_source.ANSWER_FOR,
            status="waiting_user",
        )
        with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_BUTLER": "1", "COVEY_FEISHU_QUIET": "0"}):
            self.assertFalse(lane_routing.owner_initiated_turn(self.ctx_topic.state_dir, cont_job))
            self.assertTrue(lane_routing.should_suppress_dm(
                self.ctx_topic.state_dir, cont_job, now=self.MON_QUIET_TS))
            with mock.patch("covey.core.lanes.in_quiet_window", return_value=True):
                # Standalone top-level question card is suppressed.
                q_rec = {"chat_id": self.job.chat_id, "topic_id": self.job.topic_id, "token": "tok_sup",
                         "status": "pending", "job_key": cont_job.message_id}
                from covey.core.jobs import upsert_job_record
                upsert_job_record(self.ctx_topic.state_dir, cont_job.message_id, job_id=99,
                                  topic_id=self.job.topic_id, chat_id=self.job.chat_id,
                                  turn_source=turn_source.ANSWER_FOR, status="waiting_user")
                top_ctx = dataclasses.replace(self.ctx_topic, reply_to_message_id="")
                with mock.patch.object(self.app.messenger, "publish_card") as pub_card:
                    self.assertTrue(self.app.questions.display.publish(top_ctx, q_rec))
                    self.assertEqual(self.app.questions.display.mirror(self.ctx_topic, q_rec, "请定", job=cont_job), "")
                    pub_card.assert_not_called()
                # Relay after_turn is also suppressed.
                delivery = SimpleNamespace(
                    job=cont_job,
                    turn=SimpleNamespace(status="waiting_user", verified_delivery=None),
                    ctx=SimpleNamespace(state_dir=self.ctx_topic.state_dir),
                    retry=None,
                    runtime=SimpleNamespace(log=lambda *a, **k: None),
                )
                with mock.patch("covey.app.butler.butler_relay.mirror_questions") as m_mirror, \
                        mock.patch("covey.app.butler.butler_relay.relay") as m_relay:
                    self.assertIsNone(butler_relay.after_turn(
                        delivery, True, "waiting_user", messenger=mock.Mock(), profile=mock.Mock(), voice=mock.Mock()))
                    m_mirror.assert_not_called()
                    m_relay.assert_not_called()

    def test_checkpoint_rules_omit_night_auto_for_side_lane_under_busy_in_weekday_quiet(self):
        import os
        from covey.app.turns.runs import Runs

        self._enable_busy(since=self.MON_QUIET_TS - 600, until=self.MON_QUIET_TS + 7200)
        self._set_topic_lane("side")
        runs = Runs.__new__(Runs)
        with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1"}, clear=False), \
                mock.patch("covey.app.turns.runs.time.time", return_value=self.MON_QUIET_TS), \
                mock.patch("covey.app.turns.runs.is_lead", return_value=False), \
                mock.patch("covey.app.turns.runs.traits", return_value=SimpleNamespace(own_turn=False)):
            self.assertNotIn(checkpoint.NIGHT_AUTO_RULE, Runs.checkpoint_rules(runs, self.ctx_topic, self.job))
            self._set_topic_lane("main")
            self.assertIn(checkpoint.NIGHT_AUTO_RULE, Runs.checkpoint_rules(runs, self.ctx_topic, self.job))


if __name__ == "__main__":
    unittest.main()
