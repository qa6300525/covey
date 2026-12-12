"""Antigravity's custom agents, billed at four times the quota since agy 1.5.17 (google-antigravity/antigravity-cli#1890):
Covey never starts agy with ``--agent``, a turn's step about a custom agent says so in 执行过程, and the 诊断 tab says where
agy on this machine would find one (backends/agy/custom_agents.py, backends/agy/events.py, service/doctor.py)."""
import ast
import json
from pathlib import Path
import tempfile
import unittest

from covey.backends.agy import custom_agents
from covey.backends.agy.bridge import AntigravityEventAdapter
from covey.backends.agy.compaction import compact_argv
from covey.backends.agy.judge import argv as judge_argv
from covey.service import doctor as doctor_module
from covey.service.doctor_words import service_rows

ROOT = Path(__file__).resolve().parents[1]
# Where Covey makes an agy command line: the backend (each turn, the background model's questions, the compaction, the
# accounts' /usage), the scratch home and agy-as; not custom_agents.py, which looks for the flag.
AGY_SOURCES = (*sorted(path for path in (ROOT / "covey/backends/agy").glob("*.py") if path.name != "custom_agents.py"),
               ROOT / "covey/core/agy_home.py", ROOT / "bin/agy_as.py")


def agent_flags(path) -> list:
    """The string constants of ``path`` that are agy's ``--agent`` (or ``--agent=…``), with their lines."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [node.lineno for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and custom_agents.names_agent([node.value])]


class NoAgentFlagTests(unittest.TestCase):
    def test_no_agy_command_covey_makes_picks_an_agent(self):
        """``--agent`` runs the whole conversation as a custom agent: four times the quota (antigravity-cli#1890)."""
        self.assertTrue(AGY_SOURCES and all(path.is_file() for path in AGY_SOURCES))
        for path in AGY_SOURCES:
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertEqual(agent_flags(path), [], "agy bills a custom agent's requests at four times the quota")

    def test_the_command_lines_it_builds(self):
        class Ctx:
            backend_cmd = ["agy"]
        turn = ["agy", "--output-format", "stream-json", "--input-format", "stream-json", "--disable-slash-commands",
                "--dangerously-skip-permissions", "--conversation", "c", "--model", "gemini-4-neon", "--effort", "high"]
        for argv in (judge_argv(Ctx(), "gemini-4-neon", "high", {"permissions": {}}), compact_argv(turn)):
            with self.subTest(argv=argv):
                self.assertFalse(custom_agents.names_agent(argv))
        self.assertTrue(custom_agents.names_agent(["agy", "--agent", "x"]))
        self.assertTrue(custom_agents.names_agent(["agy", "--agent=x"]))
        self.assertFalse(custom_agents.names_agent(["agy", "--agents-dir"]))


class CustomSubagentTests(unittest.TestCase):
    def test_agys_own_subagents_are_not_custom_and_any_other_or_a_defined_one_is(self):
        for name in ("research", "self", "image-generator", "browser", ""):
            with self.subTest(name=name):
                self.assertEqual(custom_agents.custom_subagent("invoke_subagent", {"TypeName": name, "Prompt": "看看"}), "")
                self.assertEqual(custom_agents.custom_subagent("invoke_subagent", {}, subagents(name)), "")
        self.assertEqual(custom_agents.custom_subagent("invoke_subagent", {"TypeName": "reviewer"}), "reviewer")
        self.assertEqual(custom_agents.custom_subagent("invoke_subagent", {}, subagents("research", "reviewer")), "reviewer")
        self.assertEqual(custom_agents.custom_subagent("define_subagent", {"Name": "reviewer", "Description": "审"}),
                         "reviewer")
        self.assertEqual(custom_agents.custom_subagent("define_subagent", {}), "?")
        self.assertEqual(custom_agents.custom_subagent("run_command", {"TypeName": "reviewer"}), "")
        self.assertEqual(custom_agents.custom_subagent("invoke_subagent", None, {"subagents": "not a list"}), "")

    def run_steps(self, steps):
        """``steps`` as agy 1.5.20 streams them: a define_subagent is a tool step with its parameters, an invoke_subagent a
        subagent step without any, its type in ``subagent_info``."""
        adapter = AntigravityEventAdapter(lambda kind, data: None)
        for index, (name, value) in enumerate(steps):
            row = {"step_index": index, "state": "ACTIVE", "tool_name": name}
            if name == "invoke_subagent":
                row.update(step_type="subagent", tool_info=None, subagent_info=subagents(value))
            else:
                row.update(step_type="tool", tool_info={"name": name, "parameters": value})
            adapter.accept({"event": "step_update", "step_update": row}, 1.0)
        return adapter.tools

    def test_a_step_about_a_custom_agent_says_it_takes_four_times_the_quota_and_the_log_says_it_once(self):
        with self.assertLogs("covey.backends.agy.events", "WARNING") as logged:
            steps = self.run_steps([("invoke_subagent", "research"),
                                    ("define_subagent", {"Description": "审", "Name": "reviewer"}),
                                    ("invoke_subagent", "reviewer"), ("invoke_subagent", "reviewer")])
        self.assertEqual((steps["step-0"]["name"], steps["step-0"]["detail"]), ("agent", ""))
        self.assertEqual((steps["step-1"]["name"], steps["step-1"]["detail"]),
                         ("定义子 agent", "自定义 agent「reviewer」，按 4 倍扣额度"))
        self.assertEqual(steps["step-2"]["detail"], "自定义 agent「reviewer」，按 4 倍扣额度")
        self.assertEqual(len(logged.records), 1)
        self.assertIn("'reviewer'", logged.output[0])

    def test_a_turn_without_one_logs_nothing(self):
        with self.assertNoLogs("covey.backends.agy.events", "WARNING"):
            steps = self.run_steps([("invoke_subagent", "image-generator"), ("invoke_subagent", "research")])
        self.assertEqual((steps["step-0"]["detail"], steps["step-1"]["detail"]), ("", ""))


def subagents(*names):
    """A subagent step's ``subagent_info`` as agy 1.5.20 streams it (its conversation and paths left out)."""
    return {"subagents": [{"type_name": name, "role": "File Lister", "initial_prompt": "列出文件"} for name in names]}


class FoundTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()

    def write(self, relative, text="---\nname: x\n---\n# X\n"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_nothing_found_is_nothing_said(self):
        (self.home / ".gemini/config").mkdir(parents=True)
        self.write("home/.gemini/config/GEMINI.md", "规则")  # Rules and skills are the standard rate.
        self.write("repo/.agents/skills/a/SKILL.md")
        (self.root / "repo/.git").mkdir()
        self.assertEqual(custom_agents.found(self.home, [self.root / "repo"]), [])

    def test_the_global_root_a_plugins_agents_and_a_workspace_up_to_its_repository(self):
        self.write("home/.gemini/config/agents/reviewer.md")
        self.write("home/.gemini/config/agents/planner/agent.md")
        self.write("home/.gemini/config/agents/notes/README.md")  # Not an agent: no agent.md.
        self.write("home/.gemini/config/plugins/team/agents/fixer.md")
        self.write("home/.gemini/config/plugins/plain/skills/s/SKILL.md")  # A plugin without agents is fine.
        (self.root / "repo/.git").mkdir(parents=True)
        self.write("repo/.agents/agents.json", "{}")
        self.write("repo/sub/_agents/agents/deep.md")
        self.write(".agents/agents/above.md")  # Above the repository: agy stops at its root.
        rows = custom_agents.found(self.home, [self.root / "repo/sub", self.root / "repo/sub"])
        self.assertEqual([(Path(row["path"]).relative_to(self.root).as_posix(), row["agents"], row["kind"]) for row in rows],
                         [("home/.gemini/config/agents", ["planner", "reviewer"], "agents"),
                          ("home/.gemini/config/plugins/team/agents", ["fixer"], "plugin"),
                          ("repo/sub/_agents/agents", ["deep"], "agents"),
                          ("repo/.agents/agents.json", [], "manifest")])
        self.assertEqual(custom_agents.said(rows[0]), f"{rows[0]['path']}（planner、reviewer）")
        self.assertIn("清单", custom_agents.said(rows[3]))
        # A directory in no repository: its ancestors are looked at, as agy walks up.
        self.assertEqual([row["agents"] for row in custom_agents.found(None, [self.root / "plain/deep"])], [["above"]])


class DoctorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home, self.workdir, self.state = self.root / "home", self.root / "work", self.root / "state"
        for path in (self.home, self.workdir, self.state):
            path.mkdir()

    def manifest(self, names=None, agy_args=None):
        config = {"enabled_harnesses": names} if names else {}
        if agy_args is not None:
            config["harnesses"] = {"agy": {"args": agy_args}}
        path = self.root / "harnesses.json"
        path.write_text(json.dumps(config))
        return {"command": ["/absolute/python", "bridge", "--harness-config", str(path)], "workdir": str(self.workdir),
                "state_dir": str(self.state), "environment": {"HOME": str(self.home)}}

    def test_none_found_or_no_agy_harness_is_the_report_as_before(self):
        self.assertIsNone(doctor_module.agy_custom_row(self.manifest()))
        (self.workdir / ".agents/agents").mkdir(parents=True)
        (self.workdir / ".agents/agents/x.md").write_text("# X\n")
        self.assertIsNone(doctor_module.agy_custom_row(self.manifest(["claude", "codex"])))

    def test_where_they_are_and_what_to_do_instead(self):
        (self.workdir / ".agents/agents").mkdir(parents=True)
        (self.workdir / ".agents/agents/x.md").write_text("# X\n")
        repo = self.root / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / ".agents/agents/y").mkdir(parents=True)
        (repo / ".agents/agents/y/agent.md").write_text("# Y\n")
        (self.state / "repos.json").write_text(json.dumps({"repos": [{"name": "repo", "path": str(repo)}]}))
        row = doctor_module.agy_custom_row(self.manifest(["agy"], ["--agy-cmd", "agy --agent y"]))
        self.assertEqual(len(row["found"]), 3)
        self.assertEqual(row["found"][0], f"{self.root / 'harnesses.json'} 里 agy 的命令带了 --agent")
        self.assertTrue(row["found"][1].endswith("（x）"))
        self.assertTrue(row["found"][2].endswith("（y）"))
        self.assertIn("AGENTS.md", row["advice"])
        self.assertIsNotNone(doctor_module.agy_custom_row(self.manifest(None, ["--agy-cmd", "agy"])))

    def test_the_terminal_says_it(self):
        found = {"found": ["/a/.agents/agents（x）", "/b/.agents/agents（y）", "/c/x", "/d/y"], "advice": custom_agents.ADVICE}
        words = service_rows({"status": "ready", "agy_custom_agents": found}, "/absolute/state", "")
        self.assertTrue(any("按 4 倍扣额度" in what and "/d/y" in what for _level, what, _next in words))


if __name__ == "__main__":
    unittest.main()
