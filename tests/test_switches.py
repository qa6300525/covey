"""The optional switches a service has set, said to whoever helps with it (core/switches.py): in the 复制诊断 block
(app/turns/diag_summary.py) and by the doctor (service/doctor.py). Only
known names, never a credential-like name or value."""
from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_structure import inventory_rows
from covey.app.turns.diag_summary import summary
from covey.core import switches

REPO = Path(__file__).resolve().parents[1]


class SwitchesTests(unittest.TestCase):
    def test_known_names_are_the_ones_the_switch_table_names_and_each_has_its_inventory_row(self):
        lines = (REPO / "docs" / "configuration.md").read_text().splitlines()
        table = lines[lines.index("## 环境变量与选项一览"):]
        named = set(re.findall(r"`(COVEY_[A-Z0-9_]+)`", "\n".join(table)))
        self.assertEqual([name for name in switches.KNOWN if name not in named], [])
        rows = inventory_rows()
        self.assertEqual([name for name in switches.KNOWN if name not in rows], [])
        self.assertEqual([name for name in switches.KNOWN if switches.SECRET_NAME.search(name)], [])
        self.assertFalse(set(switches.KNOWN) & set(switches.RETIRED_MANIFEST_ENV))
        self.assertFalse(set(switches.KNOWN) & set(switches.MIGRATED_PREF_ENV))
        self.assertFalse(set(switches.KNOWN) & set(switches.REDUNDANT_DEFAULT_ENV))

    def test_slash_command_switches_are_in_known_and_visible_in_shown(self):
        self.assertNotIn("COVEY_MENU_SLASH_COMMANDS", switches.KNOWN)
        self.assertNotIn("COVEY_PROJECT_SLASH_TOP", switches.KNOWN)
        self.assertEqual(switches.shown({"LARK_BRIDGE_MAX_WORKERS": "6", "COVEY_MENU_SLASH_COMMANDS": "0",
                                         "COVEY_FEISHU_DIRECT": "0"}),
                         [("COVEY_MAX_WORKERS", "6"), ("COVEY_FEISHU_DIRECT", "0")])

    def test_each_switch_on_unset_is_on_where_its_feature_reads_it_and_off_at_0(self):
        """Core capabilities are on by default without environment switches; triage is off by default."""
        from covey.app import prompts
        from covey.app.launch import workspace_gists
        from covey.app.project import dispatch_cards
        from covey.app.project import projects as upgrade
        from covey.app.project import topic_promote
        from covey.app.panels.overview import Overview
        from covey.core import (butler_tracks, devices, env as cenv, figure, knowledge, memory, project_proposals,
                                projects, repo_check, revisits, schedules, topic_first, topic_seen, triage,
                                turn_source)
        readers = {
            "COVEY_PROJECTS": projects.enabled, "COVEY_PROJECT_AUTOWAKE": projects.autowake_enabled,
            "COVEY_PROJECT_ASK": projects.ask_enabled, "COVEY_PROJECT_MEMORY": projects.memory_enabled,
            "COVEY_TOPIC_FIRST": topic_first.enabled, "COVEY_PROJECT_TIDY": project_proposals.mode,
            "COVEY_PROJECT_UPGRADE": upgrade.mode, "COVEY_REVISIT": revisits.enabled, "COVEY_SCHEDULES": schedules.enabled,
            "COVEY_MEMORY": memory.enabled, "COVEY_MEMORY_LEARN": memory.learning, "COVEY_KNOWLEDGE": knowledge.enabled,
            "COVEY_PINNED_OVERVIEW": Overview.enabled, "COVEY_PINNED_TOPICS": topic_seen.enabled,
            "COVEY_DISPATCH_CARD": dispatch_cards.enabled, "COVEY_BUTLER_TRACKS": butler_tracks.enabled,
            "COVEY_BUTLER_RULES": prompts.butler_on, "COVEY_WORKSPACE_GISTS": workspace_gists.count,
            "COVEY_COLLAB": turn_source.enabled, "COVEY_DEVICES": devices.enabled,
            "COVEY_PROJECT_NUDGE": topic_promote.enabled, "COVEY_REPO_CHECK": repo_check.enabled,
            "COVEY_FIGURES": figure.enabled}
        spelled = {spelling for name in (*readers, "COVEY_PROJECT_TRIAGE") for spelling in cenv.spellings(name)}
        clean = {key: value for key, value in os.environ.items() if key not in spelled}
        with mock.patch.dict(os.environ, clean, clear=True):
            for name, read in readers.items():
                with self.subTest(name=name):
                    self.assertTrue(read())
            self.assertFalse(triage.enabled())

    def test_a_manifest_environment_in_its_stored_spellings_gives_names_and_values(self):
        found = switches.shown({"LARK_BRIDGE_MAX_WORKERS": "8", "COVEY_FEISHU_DIRECT": "0",
                                "COVEY_WEB_CONFIG": "/absolute/web.json", "COVEY_EXTENSIONS": "",
                                "COVEY_REVISIT": "1", "PATH": "/usr/bin", "COVEY_NOT_A_SWITCH": "1"})
        self.assertEqual(found, [("COVEY_MAX_WORKERS", "8"), ("COVEY_FEISHU_DIRECT", "0"),
                                 ("COVEY_WEB_CONFIG", switches.HIDDEN), ("COVEY_EXTENSIONS", switches.EMPTY)])
        self.assertEqual(switches.words(found[:2]), "COVEY_MAX_WORKERS=8；COVEY_FEISHU_DIRECT=0")

    def test_classify_prunable_separates_retired_migrated_redundant_and_kept_entries(self):
        self.assertEqual(switches.classify_prunable("COVEY_FIGURES", "1"), ("retired", "COVEY_FIGURES"))
        self.assertEqual(switches.classify_prunable("LARK_BRIDGE_EVENT_TRANSPORT", "sdk"),
                         ("retired", "COVEY_EVENT_TRANSPORT"))
        self.assertEqual(switches.classify_prunable("LARK_BRIDGE_DIGEST_TIMES", "09:30,21:30"),
                         ("migrated_pref", "COVEY_DIGEST_TIMES"))
        self.assertEqual(switches.classify_prunable("COVEY_PROJECTS", "1"), ("redundant_default", "COVEY_PROJECTS"))
        self.assertEqual(switches.classify_prunable("COVEY_PROJECT_TIDY", "suggest"),
                         ("redundant_default", "COVEY_PROJECT_TIDY"))
        self.assertEqual(switches.classify_prunable("COVEY_PROJECTS", "0"), ("keep", "COVEY_PROJECTS"))
        self.assertEqual(switches.classify_prunable("COVEY_WEB_CONFIG", "/a/web.json"), ("keep", "COVEY_WEB_CONFIG"))

    def test_a_path_an_address_a_long_or_secret_looking_value_is_not_shown(self):
        for value in ("/absolute/path/x.json", "https://example.com/hook", "a" * 40,
                      "sk-live-1234567890abcdef",  # privacy: allow a fake secret-shaped value that must stay hidden
                      "token=abc12345", "x y"):
            with self.subTest(value=value):
                self.assertEqual(switches.shown_value(value), switches.HIDDEN)
        self.assertEqual(switches.shown({"COVEY_WEB_CONFIG": "/absolute/web.json"}), [("COVEY_WEB_CONFIG", switches.HIDDEN)])

    def test_a_credential_like_name_is_never_read_even_if_it_were_listed(self):
        with mock.patch.object(switches, "KNOWN", ("COVEY_API_TOKEN", "COVEY_SERVICE_KEY", "COVEY_REVISIT")):
            found = switches.shown({"COVEY_API_TOKEN": "1", "COVEY_SERVICE_KEY": "1", "COVEY_REVISIT": "1"})
        self.assertEqual(found, [("COVEY_REVISIT", "1")])

    def test_the_process_environment_is_the_default(self):
        with mock.patch.dict(os.environ, {"COVEY_FEISHU_DIRECT": "0", "COVEY_API_TOKEN": "x"}):
            self.assertIn(("COVEY_FEISHU_DIRECT", "0"), switches.shown())
            self.assertNotIn("COVEY_API_TOKEN", dict(switches.shown()))


class WhereTheyAreSaidTests(unittest.TestCase):
    def test_the_diagnosis_block_says_the_bridges_switches(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"COVEY_FEISHU_DIRECT": "0", "COVEY_WEB_CONFIG": "/a/b"}):
            block = summary(Path(tmp), {"key": "k", "job_id": 7, "status": "interrupted"}, bridge_release="covey")
        self.assertIn("部署参数：", block)
        self.assertIn("COVEY_FEISHU_DIRECT=0", block)
        self.assertIn("COVEY_WEB_CONFIG=已设", block)
        self.assertNotIn("/a/b", block)

    def test_the_doctor_reads_them_from_the_manifest(self):
        from covey.core.process import service_key
        from covey.service.doctor import diagnose
        from covey.service.manager import process_identity, register, save
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            register(root, state, [sys.executable, "-c", "pass"], workdir=root,
                     environment={"COVEY_MAX_WORKERS": "4", "COVEY_WEB_CONFIG": "/a/b"})
            identity = process_identity(os.getpid())
            save(root / "status" / (service_key(state) + ".json"), {"process": identity, "generation": 0})
            with mock.patch("covey.service.doctor.manager_health", return_value={"process": identity, "lag": 0}), \
                 mock.patch("covey.service.doctor.query", return_value={"process": identity, "status": "ready"}):
                found = diagnose(root, check_events=False)
        [service] = found["services"]
        self.assertEqual(service["switches"], [["COVEY_MAX_WORKERS", "4"], ["COVEY_WEB_CONFIG", "已设"]])


if __name__ == "__main__":
    unittest.main()
