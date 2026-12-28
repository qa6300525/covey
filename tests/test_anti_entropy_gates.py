"""Anti-entropy hard gate tests (resident concurrency, default prompt byte budget, and replay gate contract).

Backed by ``tests/golden/anti_entropy_gates.json`` and shared scanners in ``scripts/refinement_gate.py``:
1. Zero new resident processes or daemon threads (runtime worker_targets + AST scan of covey/ and bin/).
2. Non-increasing default prompt injection bytes across ordinary topic, butler, and project lead turns
   (decrease allowed, net increase forbidden).
3. Replay gate contract and zero-regression verifier CLI checks.
"""
from __future__ import annotations

import importlib.util
import json
import tempfile
import textwrap
import unittest
from pathlib import Path

from support import REPO

BASELINE_PATH = REPO / "tests" / "golden" / "anti_entropy_gates.json"


def _load_gate_module():
    spec = importlib.util.spec_from_file_location("refinement_gate", REPO / "scripts" / "refinement_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GATE = _load_gate_module()


class ResidentConcurrencyGateTest(unittest.TestCase):
    """Gate 1: forbid any unregistered resident process, worker target, or daemon loop thread."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))["resident_concurrency"]

    def test_runtime_worker_targets_have_no_new_threads(self):
        actual = GATE.measure_runtime_worker_targets(REPO)
        allowed = self.baseline["runtime_worker_targets"]
        for mode in ("feishu_enabled", "local_only"):
            with self.subTest(mode=mode):
                added = sorted(set(actual[mode]) - set(allowed[mode]))
                self.assertEqual(
                    added,
                    [],
                    f"UnifiedBridgeApp.worker_targets({mode}) 新增了未登记常驻线程 {added}："
                    "请遵循零新增常驻线程门禁（先减一再加一，或显式评审更新 tests/golden/anti_entropy_gates.json）",
                )

    def test_static_resident_threads_and_processes_have_no_growth(self):
        actual_bin = sorted(name for name in GATE.RESIDENT_BIN_ENTRIES if (REPO / "bin" / name).is_file())
        self.assertEqual(
            sorted(set(actual_bin) - set(self.baseline["bin_resident_entries"])),
            [],
            "bin/ 新增了未登记常驻服务入口",
        )
        self.assertEqual(
            sorted(set(self.baseline["bin_resident_entries"]) - set(actual_bin)),
            [],
            "tests/golden/anti_entropy_gates.json 中存在已删除的 bin/ 常驻入口，请同步清理",
        )

        scan = GATE.scan_resident_concurrency(GATE._iter_python_sources(REPO))
        self.assertEqual(
            scan["forbidden_primitives"],
            {},
            "禁止在 covey/ 与 bin/ 引入 multiprocessing.Process / ProcessPoolExecutor / start_new_thread",
        )

        new_providers = sorted(set(scan["thread_providers"]) - set(self.baseline["thread_providers"]))
        self.assertEqual(
            new_providers,
            [],
            f"新增了未登记的 def threads() 常驻线程提供者 {new_providers}："
            "请复用到已有循环或先退役旧线程再评审更新基线",
        )

        for field, label in (
            ("supervised_workers", "supervised/Worker/serve_thread 常驻工作器"),
            ("daemon_loop_threads", "含长循环的守护线程（threading.Thread）"),
            ("resident_process_spawners", "常驻独立进程启动器（subprocess.Popen）"),
        ):
            with self.subTest(field=field):
                growths, _ = GATE.compare_count_maps(scan[field], self.baseline[field])
                self.assertEqual(
                    growths,
                    {},
                    f"新增了未登记的{label} {growths}："
                    "请遵循零新增常驻进程/线程门禁，禁止净增常驻执行体",
                )

    def test_resident_scanner_catches_new_thread_process_and_loop(self):
        sample = [
            (
                "covey/app/panels/demo.py",
                textwrap.dedent(
                    """\
                    import multiprocessing
                    import threading
                    from covey.core.loops import supervised

                    class DemoPanel:
                        def threads(self):
                            return [("demo", self.run)]

                        def run(self, ctx):
                            while not ctx.stop.wait(1):
                                pass

                        def start_loop(self):
                            threading.Thread(target=self.run, daemon=True).start()

                        def start_short(self):
                            def once():
                                return 1 + 1
                            threading.Thread(target=once, daemon=True).start()

                        def start_supervised(self, runtime, ctx):
                            supervised(runtime, "demo", self.run, ctx)

                        def start_proc(self):
                            multiprocessing.Process(target=self.run).start()
                    """
                ),
            ),
            (
                "covey/service/manager.py",
                textwrap.dedent(
                    """\
                    import subprocess

                    def spawn_extra():
                        return subprocess.Popen(["python3", "-m", "http.server"], start_new_session=True)
                    """
                ),
            ),
        ]
        found = GATE.scan_resident_concurrency(sample)
        self.assertEqual(found["thread_providers"], ["covey/app/panels/demo.py::DemoPanel"])
        self.assertEqual(
            found["supervised_workers"],
            {"covey/app/panels/demo.py::DemoPanel.start_supervised::supervised": 1},
        )
        # Only the while-loop thread is flagged; the one-shot short thread is not misclassified.
        self.assertEqual(
            found["daemon_loop_threads"],
            {"covey/app/panels/demo.py::DemoPanel.start_loop::run": 1},
        )
        self.assertEqual(
            found["forbidden_primitives"],
            {"covey/app/panels/demo.py::DemoPanel.start_proc::Process": 1},
        )
        self.assertEqual(
            found["resident_process_spawners"],
            {"covey/service/manager.py::spawn_extra": 1},
        )


class DefaultPromptInjectionGateTest(unittest.TestCase):
    """Gate 2: default prompt injection UTF-8 bytes may decrease, never net-increase."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))["default_prompt_injection"]

    def test_default_prompt_injection_bytes_never_exceed_baseline(self):
        actual = GATE.measure_default_prompt_injection(REPO)
        violations, _ = GATE.compare_prompt_budgets(actual, self.baseline)
        self.assertEqual(
            violations,
            [],
            "默认提示词注入总字节超出基线（进一退一门禁：允许下降，禁止净增）：\n  " + "\n  ".join(violations),
        )

    def test_prompt_budget_comparator_allows_decrease_and_blocks_growth(self):
        base = {
            "system_rules": {"ordinary_topic": 1000, "butler": 1000, "project_lead": 1000, "total": 3000},
            "resume_fallback": {"ordinary_topic": 500, "butler": 200, "project_lead": 100, "total": 800},
            "checkpoint_notes": {"ordinary_topic": 100, "butler": 50, "project_lead": 0, "total": 150},
            "turn_shells_and_rules_sent": {
                "first_turn_shell": 90,
                "resume_shell": 70,
                "resume_rules_same": 120,
                "total": 280,
            },
            "grand_total_bytes": 4230,
        }
        smaller = json.loads(json.dumps(base))
        smaller["system_rules"]["ordinary_topic"] = 990
        smaller["system_rules"]["total"] = 2990
        smaller["grand_total_bytes"] = 4220
        violations, savings = GATE.compare_prompt_budgets(smaller, base)
        self.assertEqual(violations, [])
        self.assertEqual(len(savings), 3)

        larger = json.loads(json.dumps(base))
        larger["system_rules"]["butler"] = 1001
        larger["system_rules"]["total"] = 3001
        larger["grand_total_bytes"] = 4231
        violations, _ = GATE.compare_prompt_budgets(larger, base)
        self.assertEqual(len(violations), 3)
        self.assertTrue(any("system_rules.butler" in v and "+1 B" in v for v in violations))


class RefinementReplayGateTest(unittest.TestCase):
    """Gate 3: verify golden_trace replay comparison parser and CLI argument contracts."""

    def test_golden_compare_parser_distinguishes_zero_and_nonzero(self):
        self.assertEqual(GATE.parse_golden_compare_output("modules 2 tests 10 events 42\nreal differences: 0\n"), 0)
        self.assertEqual(GATE.parse_golden_compare_output("CONTENT test_x\nreal differences: 3\n"), 3)
        self.assertIsNone(GATE.parse_golden_compare_output("no summary line"))

    def test_replay_verify_rejects_missing_baseline_dir(self):
        with tempfile.TemporaryDirectory(prefix="covey-replay-missing-") as tmp:
            code = GATE.main(["replay-verify", "--out", str(Path(tmp) / "absent"), "test_prompt_budget"])
            self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
