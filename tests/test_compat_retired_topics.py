"""core/migrate.py retired-topics (P2-3): a topic bound to a removed Harness or on a removed provider's model is frozen
(topic.json ``retired``: "harness" or "provider", every other field as it was), and a removed provider's model leaves the
launch defaults and the recent model choices. The files it changes are copied to backups/ first; the dry run lists them
without writing; a Harness or provider removed later runs the step again. Records as older releases left them, by hand."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from covey.core import migrate
from covey.core.maintenance import dry_run_report
from covey.core.topics import RETIRED_TEXTS, retired_text, retired_topic

GONE_HARNESS, GONE_MODEL, LIVE_MODEL = "neeko-next", "kiro-shared/claude-opus", "claude-opus-5-5"
HARNESS_TOPIC, PROVIDER_TOPIC, LIVE_TOPIC, DESK_TOPIC, OFF_TOPIC = "a1" * 32, "b2" * 32, "c3" * 32, "d4" * 32, "e5" * 32


class RetiredTopicsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.topics = {
            HARNESS_TOPIC: {"chat_id": "oc_dm", "root_id": "om_h", "harness_id": GONE_HARNESS, "model": "", "title": "旧"},
            PROVIDER_TOPIC: {"chat_id": "oc_dm", "root_id": "om_p", "harness_id": "claude", "model": GONE_MODEL,
                             "effort": "high", "binding_revision": 3},
            LIVE_TOPIC: {"chat_id": "oc_dm", "root_id": "om_l", "harness_id": "claude", "model": LIVE_MODEL},
            DESK_TOPIC: {"chat_id": "oc_dm", "harness_id": GONE_HARNESS, "retired": "desk"},
            # A Harness this release neither has nor lists as removed (an extension switched off): never frozen for good.
            OFF_TOPIC: {"chat_id": "oc_dm", "root_id": "om_o", "harness_id": "extharness", "model": ""},
        }
        for topic, data in self.topics.items():
            self.write(f"topics/{topic}/topic.json", data)
        self.write("launch-defaults/aa.json", {"chat_id": "oc_dm", "model_choice": f"claude:{GONE_MODEL}", "effort": "high",
                                               "workdir": "/absolute/home", "work_mode": "plan"})
        self.write("launch-defaults/bb.json", {"chat_id": "oc_g", "model_choice": f"claude:{LIVE_MODEL}", "effort": "low",
                                               "workdir": "/absolute/home"})
        self.write("launch-defaults.json", {"model_choice": "codex:magpie/gpt-x", "effort": "", "workdir": "/absolute/home"})
        self.write("model-usage.json", {"events": [
            {"at": 1.0, "chat": "oc_dm", "model": f"claude:{GONE_MODEL}", "effort": "high", "kind": "launch"},
            {"at": 2.0, "chat": "oc_dm", "model": f"claude:{LIVE_MODEL}", "effort": "low", "kind": "switch"},
            {"at": 3.0, "chat": "oc_g", "model": "claude:traex/claude-x", "effort": "", "kind": "launch"}]})

    def write(self, name, value):
        path = self.state / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False))
        return path

    def read(self, name):
        return json.loads((self.state / name).read_text())

    def test_the_plan_and_the_dry_run_list_what_it_would_change_and_write_nothing(self):
        before = {path: path.read_bytes() for path in self.state.rglob("*.json")}
        found = migrate.plan(self.state)
        self.assertEqual(found, {"harness": [HARNESS_TOPIC], "provider": [PROVIDER_TOPIC],
                                 "defaults": ["launch-defaults/aa.json", "launch-defaults.json"], "choices": 2})
        self.assertEqual(migrate.pending(self.state)[migrate.RETIRED_TOPICS], 6)
        report = dry_run_report(self.state)
        self.assertIn("retired-topics 还没做完，待冻结的话题 2 个（Harness 已下架 1、供应商已下线 1），"
                      "待去掉已下线供应商模型的启动默认 2 个、最近选择 2 条", report)
        self.assertIn(f"\n  Harness 已下架：topics/{HARNESS_TOPIC}", report)
        self.assertIn(f"\n  供应商已下线：topics/{PROVIDER_TOPIC}", report)
        self.assertIn("\n  启动默认：launch-defaults/aa.json", report)
        self.assertEqual({path: path.read_bytes() for path in self.state.rglob("*.json")}, before)
        self.assertFalse((self.state / "backups").exists())

    def test_the_topics_are_frozen_with_every_field_kept_and_the_choices_lose_the_removed_models(self):
        with mock.patch.object(migrate.time, "strftime", return_value="20261202-140000"):
            summary = migrate.migrate(self.state)
        self.assertEqual(summary[migrate.RETIRED_TOPICS], {"written": 5, "failed": 0})
        self.assertEqual(self.read(f"topics/{HARNESS_TOPIC}/topic.json"), {**self.topics[HARNESS_TOPIC], "retired": "harness"})
        self.assertEqual(self.read(f"topics/{PROVIDER_TOPIC}/topic.json"), {**self.topics[PROVIDER_TOPIC], "retired": "provider"})
        for untouched in (LIVE_TOPIC, DESK_TOPIC, OFF_TOPIC):
            self.assertEqual(self.read(f"topics/{untouched}/topic.json"), self.topics[untouched])
        self.assertEqual((retired_topic(self.state, HARNESS_TOPIC), retired_topic(self.state, PROVIDER_TOPIC)),
                         ("harness", "provider"))
        # A launch default keeps what is not its model: its place, its work mode, its chat.
        self.assertEqual(self.read("launch-defaults/aa.json"), {"chat_id": "oc_dm", "workdir": "/absolute/home",
                                                                "work_mode": "plan"})
        self.assertEqual(self.read("launch-defaults/bb.json")["model_choice"], f"claude:{LIVE_MODEL}")
        self.assertEqual(self.read("launch-defaults.json"), {"workdir": "/absolute/home"})
        self.assertEqual([e["model"] for e in self.read("model-usage.json")["events"]], [f"claude:{LIVE_MODEL}"])
        # Every file it changed, as it found it, under backups/ (the restore is a copy back).
        backup = self.state / "backups" / "retired-topics-20261202-140000"
        self.assertEqual(sorted(str(p.relative_to(backup)) for p in backup.rglob("*.json")),
                         sorted([f"topics/{HARNESS_TOPIC}/topic.json", f"topics/{PROVIDER_TOPIC}/topic.json",
                                 "launch-defaults/aa.json", "launch-defaults.json", "model-usage.json"]))
        self.assertEqual(json.loads((backup / f"topics/{PROVIDER_TOPIC}/topic.json").read_text()), self.topics[PROVIDER_TOPIC])
        mark = self.read(migrate.MIGRATIONS)[migrate.RETIRED_TOPICS]
        self.assertEqual((mark["done"], mark["written"]), (True, 5))
        self.assertIn(f"harness:{GONE_HARNESS}", mark["covers"])
        self.assertIn("provider:kiro-shared/", mark["covers"])
        # Done: the next start reads migrations.json alone and lists nothing.
        self.assertEqual(migrate.migrate(self.state), {})
        self.assertNotIn(migrate.RETIRED_TOPICS, migrate.pending(self.state))

    def test_nothing_is_changed_without_the_backup_and_the_next_start_tries_again(self):
        with mock.patch.object(migrate.shutil, "copy2", side_effect=OSError("disk full")):
            self.assertEqual(migrate.migrate(self.state)[migrate.RETIRED_TOPICS], {"written": 0, "failed": 1})
        self.assertEqual(self.read(f"topics/{HARNESS_TOPIC}/topic.json"), self.topics[HARNESS_TOPIC])
        self.assertNotIn(migrate.RETIRED_TOPICS, migrate.done(self.state))
        self.assertEqual(migrate.migrate(self.state)[migrate.RETIRED_TOPICS], {"written": 5, "failed": 0})

    def test_a_harness_or_provider_removed_later_runs_the_step_again(self):
        migrate.migrate(self.state)
        later = {**self.topics[LIVE_TOPIC], "harness_id": "extharness2"}
        self.write(f"topics/{LIVE_TOPIC}/topic.json", later)
        self.assertEqual(migrate.migrate(self.state), {})  # Not a removed Harness yet: nothing to do.
        with mock.patch.dict("covey.core.roster.RETIRED", {"extharness2": "Ext 2"}):
            self.assertNotIn(migrate.RETIRED_TOPICS, migrate.done(self.state))
            self.assertEqual(migrate.migrate(self.state)[migrate.RETIRED_TOPICS], {"written": 1, "failed": 0})
            self.assertEqual(self.read(f"topics/{LIVE_TOPIC}/topic.json"), {**later, "retired": "harness"})
            self.assertIn("harness:extharness2", self.read(migrate.MIGRATIONS)[migrate.RETIRED_TOPICS]["covers"])

    def test_each_kind_of_frozen_topic_is_told_why(self):
        self.assertIn("前台话题", retired_text("desk"))
        self.assertIn("Harness 已下架", retired_text("harness"))
        self.assertIn("已下线的供应商", retired_text("provider"))
        self.assertTrue(all("新话题" in text for text in (retired_text("harness"), retired_text("provider"))))
        self.assertEqual(retired_text("something-newer"), "这个话题已停用，不能继续；请在主聊天发送新消息开始新话题。")
        self.assertEqual(set(RETIRED_TEXTS), {"desk", migrate.RETIRED_HARNESS, migrate.RETIRED_PROVIDER})


if __name__ == "__main__":
    unittest.main()
