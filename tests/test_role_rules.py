"""What the owner adds to the butler's and the lead's rules (core/role_rules.py, 我的追加), and where the turns say it."""
from __future__ import annotations

import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from covey.app.butler import butler as butler_app
from covey.app.project import project_lead
from covey.app.prompts import butler_rules
from covey.core import role_rules


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        patcher = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                               if not k.startswith(("COVEY_", "LARK_BRIDGE_"))}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)


class StoreTest(Case):
    def test_nothing_added_is_nothing_said(self):
        for role in role_rules.ROLES:
            self.assertEqual(role_rules.read(self.state, role), "")
            self.assertEqual(role_rules.block(self.state, role), "")
            self.assertEqual(role_rules.with_addition("规则", self.state, role), "规则")
        self.assertEqual(role_rules.with_addition("规则", None, "lead"), "规则")
        self.assertEqual(role_rules.read(self.state, "nobody"), "")
        with self.assertRaises(ValueError):
            role_rules.path(self.state, "nobody")

    def test_a_save_says_it_after_the_rules_and_keeps_what_it_replaces(self):
        done = role_rules.save(self.state, "lead", "  - 估工期给区间。\n", now=1_800_000_000)
        self.assertEqual(done, {"changed": True, "kept": ""})
        self.assertEqual((self.state / "rules" / "lead.md").read_text(), "- 估工期给区间。\n")
        self.assertEqual(role_rules.with_addition("规则", self.state, "lead"),
                         "规则\n" + role_rules.HEADS["lead"] + role_rules.NOTE + "\n- 估工期给区间。")
        self.assertEqual(role_rules.save(self.state, "lead", "- 估工期给区间。"), {"changed": False, "kept": ""})
        again = role_rules.save(self.state, "lead", "- 额度快用完时说一声。", now=1_800_000_100)
        self.assertTrue(again["changed"])
        self.assertEqual((self.state / "rules" / "history" / again["kept"]).read_text(), "- 估工期给区间。\n")
        self.assertEqual(role_rules.block(self.state, "butler"), "", "one role's addition is not the other's")

    def test_reset_is_the_role_s_own_rules_again(self):
        role_rules.save(self.state, "butler", "- 先报结论。", now=1_800_000_000)
        done = role_rules.reset(self.state, "butler", now=1_800_000_200)
        self.assertTrue(done["changed"])
        self.assertFalse((self.state / "rules" / "butler.md").exists())
        self.assertEqual(role_rules.block(self.state, "butler"), "")
        self.assertEqual(role_rules.reset(self.state, "butler"), {"changed": False, "kept": ""})

    def test_past_the_limit_a_save_is_refused_and_a_hand_written_file_is_cut(self):
        with self.assertRaises(ValueError):
            role_rules.save(self.state, "lead", "字" * (role_rules.LIMIT + 1))
        (self.state / "rules").mkdir()
        (self.state / "rules" / "lead.md").write_text("字" * (role_rules.LIMIT + 50))
        self.assertEqual(len(role_rules.read(self.state, "lead")), role_rules.LIMIT)

    def test_only_the_last_copies_are_kept(self):
        for n in range(role_rules.KEPT + 3):
            role_rules.save(self.state, "lead", f"- 第 {n} 版", now=1_800_000_000 + n)
        self.assertEqual(len(list((self.state / "rules" / "history").glob("lead-*.md"))), role_rules.KEPT)

    def test_history_lists_the_kept_copies_and_restore_brings_one_back(self):
        self.assertEqual(role_rules.history(self.state, "lead"), [])
        role_rules.save(self.state, "lead", "- 第一版", now=1_800_000_000)
        role_rules.save(self.state, "lead", "- 第二版", now=1_800_000_100)
        rows = role_rules.history(self.state, "lead")
        self.assertEqual([(row["at"], row["chars"]) for row in rows], [(1_800_000_100, 5)])
        self.assertEqual(role_rules.kept(self.state, "lead", rows[0]["name"]), "- 第一版")
        done = role_rules.restore(self.state, "lead", rows[0]["name"], now=1_800_000_200)
        self.assertTrue(done["changed"])
        self.assertEqual(role_rules.read(self.state, "lead"), "- 第一版")
        self.assertEqual(len(role_rules.history(self.state, "lead")), 2, "the text it replaced is kept too")
        for bad in ("../lead.md", "butler-20270115-160140.md", "nothing.md"):
            with self.assertRaises(ValueError):
                role_rules.kept(self.state, "lead", bad)
        self.assertEqual(role_rules.history(self.state, "nobody"), [])

    def test_a_save_on_a_base_changed_elsewhere_writes_nothing(self):
        self.assertEqual(role_rules.sha(""), "")
        role_rules.save(self.state, "butler", "- 先报结论。", base="")
        read = role_rules.sha(role_rules.read(self.state, "butler"))
        (self.state / "rules" / "butler.md").write_text("- 终端里改的。\n")
        for change in (lambda: role_rules.save(self.state, "butler", "- 网页上改的。", base=read),
                       lambda: role_rules.reset(self.state, "butler", base=read)):
            with self.assertRaises(role_rules.Conflict):
                change()
        self.assertEqual(role_rules.read(self.state, "butler"), "- 终端里改的。")
        self.assertFalse((self.state / "rules" / "history").exists(), "nothing kept: nothing was written")
        done = role_rules.save(self.state, "butler", "- 网页上改的。", base=role_rules.sha("- 终端里改的。"))
        self.assertTrue(done["changed"])


class TurnsTest(Case):
    def test_the_leads_rules_end_with_the_owners_addition(self):
        base = project_lead.lead_rules()
        self.assertEqual(project_lead.lead_rules(state_dir=self.state), base, "nothing added: as before")
        role_rules.save(self.state, "lead", "- 估工期给区间。")
        rules = project_lead.lead_rules(state_dir=self.state)
        self.assertTrue(rules.startswith(base + "\n"))
        self.assertTrue(rules.endswith(role_rules.HEADS["lead"] + role_rules.NOTE + "\n- 估工期给区间。"))
        self.assertNotIn(role_rules.HEADS["lead"], project_lead.lead_rules(), "no state directory: no addition")

    def test_the_butlers_rules_end_with_the_owners_addition(self):
        ctx = types.SimpleNamespace(state_dir=self.state)
        self.assertEqual(butler_app.own_rules(ctx), butler_rules(), "nothing added: as before")
        role_rules.save(self.state, "butler", "- 先报结论。")
        self.assertEqual(butler_app.own_rules(ctx),
                         butler_rules() + "\n" + role_rules.HEADS["butler"] + role_rules.NOTE + "\n- 先报结论。")
        self.assertNotIn("先报结论", project_lead.lead_rules(state_dir=self.state), "the butler's is not the lead's")

    def test_reply_style_override_reaches_topic_lead_and_butler_but_not_proxy(self):
        from covey.app.turns.runs import Runs
        from covey.core.harness import BridgeContext

        self.assertEqual(role_rules.read(self.state, role_rules.REPLY_STYLE), "")
        self.assertEqual(role_rules.block(None, role_rules.REPLY_STYLE), "")
        done = role_rules.save(self.state, role_rules.REPLY_STYLE, "- 用列表缩进，关键判断句加粗。", now=1_800_000_000)
        self.assertTrue(done["changed"])
        self.assertEqual((self.state / "rules" / "reply-style.md").read_text(), "- 用列表缩进，关键判断句加粗。\n")
        expected_block = role_rules.HEADS[role_rules.REPLY_STYLE] + role_rules.STYLE_NOTE + "\n- 用列表缩进，关键判断句加粗。"
        self.assertEqual(role_rules.block(self.state, role_rules.REPLY_STYLE), expected_block)

        harness = types.SimpleNamespace(
            spec=types.SimpleNamespace(prompt_agent_name="Claude Code"),
            backend=types.SimpleNamespace(prompt_runtime_note=lambda _ctx: "权限由桥接器控制"),
        )
        runs = Runs(harness, runtime=types.SimpleNamespace(), interaction=None, forks=None, switch=None,
                    cards=None, questions=None, compaction=None, rewinds=None, record_job_state=lambda *_: None)
        base_ctx = BridgeContext(
            profile=None, workspace_name="ws", default_workdir=self.state, workdir=self.state,
            state_dir=self.state, history_path=self.state / "h.jsonl", session_path=self.state / "s",
            sessions_dir=self.state / "sessions", model="claude", effort="high", timeout=60,
            backend_cmd=["claude"], skip_permissions=True, topic_id="t1",
        )
        with mock.patch.object(runs, "backend_notes", return_value=()), \
                mock.patch.object(runs, "principles", return_value=""), \
                mock.patch.object(runs, "owner_turn", return_value=True), \
                mock.patch.object(runs, "checkpoint_rules", return_value=""), \
                mock.patch.object(runs, "waits_of", return_value=""):
            with mock.patch("covey.app.turns.runs.proxy_topic", return_value=False):
                for is_lead, is_slim in ((False, False), (True, False), (False, True)):
                    with mock.patch.object(runs, "lead_turn", return_value=is_lead), \
                            mock.patch.object(runs, "slim", return_value=is_slim):
                        rules = runs._rules_text(base_ctx, None, fresh=False, library=True)
                        self.assertIn(expected_block, rules)
            with mock.patch("covey.app.turns.runs.proxy_topic", return_value=True), \
                    mock.patch.object(runs, "lead_turn", return_value=False), \
                    mock.patch.object(runs, "slim", return_value=False):
                proxy_rules = runs._rules_text(base_ctx, None, fresh=False, library=True)
                self.assertNotIn(expected_block, proxy_rules)

        reset = role_rules.reset(self.state, role_rules.REPLY_STYLE, now=1_800_000_100)
        self.assertTrue(reset["changed"])
        self.assertEqual(role_rules.block(self.state, role_rules.REPLY_STYLE), "")
        self.assertEqual(len(role_rules.history(self.state, role_rules.REPLY_STYLE)), 1)


if __name__ == "__main__":
    unittest.main()
