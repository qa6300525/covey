"""Tests for T192 council agy anti-timeout hardening: council-only deny policy, effort convergence, empty cwd, and stagger."""
from __future__ import annotations

import contextlib
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from covey.app import model_council as app_mc
from covey.backends.agy import bridge as agy_bridge
from covey.backends.agy import home as agy_home_mod
from covey.core.harness import BridgeContext, CONSULT, LEAD, READ, RunResult, TOOL_LIMIT


def _agy_ctx(state: Path, workdir: Path, *, options: dict | None = None, effort: str = "high") -> BridgeContext:
    return BridgeContext(
        profile="prof_test",
        workspace_name="covey",
        default_workdir=workdir,
        workdir=workdir,
        state_dir=state,
        history_path=state / "history.jsonl",
        session_path=state / "session_id",
        sessions_dir=state / "sessions",
        model="gemini-4-neon",
        effort=effort,
        timeout=180,
        backend_cmd=["agy"],
        skip_permissions=True,
        options=dict(options or {}),
    )


class CouncilAgyTimeoutHardeningTests(unittest.TestCase):
    def test_council_read_only_settings_denies_search_web_and_keeps_ordinary_read_only_intact(self) -> None:
        ordinary_deny = agy_bridge.READ_ONLY_SETTINGS["permissions"]["deny"]
        council_deny = agy_bridge.COUNCIL_READ_ONLY_SETTINGS["permissions"]["deny"]

        self.assertNotIn("search_web(*)", ordinary_deny)
        self.assertIn("search_web(*)", council_deny)
        self.assertIn("invoke_subagent(*)", council_deny)
        self.assertIn("define_subagent(*)", council_deny)
        self.assertIn("run_workflow(*)", council_deny)
        for rule in ordinary_deny:
            self.assertIn(rule, council_deny)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Ordinary READ / LEAD stay on READ_ONLY_SETTINGS
            for limit in (READ, LEAD):
                args = agy_bridge.settings_args(_agy_ctx(root, root, options={TOOL_LIMIT: limit}))
                self.assertEqual(json.loads(args[1]), agy_bridge.READ_ONLY_SETTINGS)

            # CONSULT keeps OUTSIDE + READ_ONLY_SETTINGS
            consult_args = agy_bridge.settings_args(_agy_ctx(root, root, options={TOOL_LIMIT: CONSULT}))
            self.assertEqual(json.loads(consult_args[1]), {**agy_bridge.READ_ONLY_SETTINGS, **agy_bridge.OUTSIDE})

            # Council guest gets COUNCIL_READ_ONLY_SETTINGS, clean ScratchHome, and no --conversation
            council_ctx = _agy_ctx(root, root, options={TOOL_LIMIT: READ, "council_read_only": True})
            council_args = agy_bridge.settings_args(council_ctx)
            self.assertEqual(json.loads(council_args[1]), agy_bridge.COUNCIL_READ_ONLY_SETTINGS)
            self.assertTrue(agy_bridge.council_guest(council_ctx))
            self.assertFalse(agy_bridge.council_guest(_agy_ctx(root, root, options={TOOL_LIMIT: READ})))

            backend = agy_bridge.AntigravityBackend()
            with patch.object(backend, "levels", return_value=[]):
                argv = backend.argv(council_ctx, "11111111-1111-1111-1111-111111111111")
            self.assertNotIn("--conversation", argv)
            self.assertIn("--disable-slash-commands", argv)

            homes = agy_bridge.Homes(council_ctx, rules="ignored", conversation="11111111-1111-1111-1111-111111111111")
            try:
                env_out = homes.env({"HOME": str(root)})
                self.assertIn("agy-scratch-", Path(env_out["HOME"]).name)
            finally:
                homes.close()

    def test_normalize_agy_council_model_effort_converges_carbon_and_neon(self) -> None:
        # Carbon always converges to -low regardless of prompt length or explicit effort
        for slug in ("gemini-4-carbon", "gemini-4-carbon-high", "gemini-4-carbon-medium", "gemini-4-carbon-low"):
            self.assertEqual(app_mc._normalize_agy_council_model_effort(slug, 200), ("gemini-4-carbon-low", ""))
            self.assertEqual(app_mc._normalize_agy_council_model_effort(slug, 200, "high"), ("gemini-4-carbon-low", ""))

        # Neon defaults to -low; allows explicit medium on short input, forces -low on long input
        self.assertEqual(app_mc._normalize_agy_council_model_effort("gemini-4-neon", 200), ("gemini-4-neon-low", ""))
        self.assertEqual(app_mc._normalize_agy_council_model_effort("gemini-4-neon-high", 200), ("gemini-4-neon-low", ""))
        self.assertEqual(app_mc._normalize_agy_council_model_effort("gemini-4-neon", 200, "medium"), ("gemini-4-neon-medium", ""))
        self.assertEqual(app_mc._normalize_agy_council_model_effort("gemini-4-neon", 20000, "medium"), ("gemini-4-neon-low", ""))

        # Other agy models cap at low unless explicitly low/medium
        self.assertEqual(app_mc._normalize_agy_council_model_effort("gemini-4-other", 200), ("gemini-4-other", "low"))
        self.assertEqual(app_mc._normalize_agy_council_model_effort("gemini-4-other", 200, "high"), ("gemini-4-other", "low"))
        self.assertEqual(app_mc._normalize_agy_council_model_effort("gemini-4-other", 200, "medium"), ("gemini-4-other", "medium"))

    def test_ask_council_model_agy_uses_council_settings_low_model_and_empty_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            state.mkdir()
            workdir.mkdir()
            captured: list[dict] = []

            class _FakeScratch:
                def __init__(self, base, _env):
                    self.path = Path(base) / "scratch-home"
                    self.path.mkdir(parents=True, exist_ok=True)

                def __enter__(self):
                    return self.path

                def __exit__(self, *args):
                    return False

            def fake_run_lines(cmd, line, *, env, cwd, limit, done, skip=()):
                captured.append({"cmd": cmd, "line": line, "cwd": cwd, "limit": limit})
                return [{"event": "result", "text": "ok"}]

            env = SimpleNamespace(topics=SimpleNamespace(apps={}))
            with (
                patch.object(app_mc.gateways, "for_model", return_value=None),
                patch.object(app_mc.model_probe, "_executable", return_value=("/usr/bin/agy", workdir)),
                patch.object(app_mc.agy_home, "signed_in", return_value=True),
                patch.object(app_mc.agy_home, "ScratchHome", _FakeScratch),
                patch.object(app_mc, "run_lines", side_effect=fake_run_lines),
                patch.object(app_mc.agy_judge, "answer_of", return_value="观点一"),
                patch.object(app_mc, "AGY_LAUNCH_STAGGER_SECS", 0.0),
            ):
                ok1, txt1, code1 = app_mc.ask_council_model(
                    env, state, "agy", "gemini-4-neon", "你是评审", "混合现实进攻神国游戏怎么设计核心循环", workdir=workdir
                )
                ok2, txt2, code2 = app_mc.ask_council_model(
                    env, state, "agy", "gemini-4-carbon-high", "你是评审", "请核查 covey/app/model_council.py 超时逻辑", workdir=workdir
                )

            self.assertTrue(ok1)
            self.assertEqual(txt1, "观点一")
            self.assertEqual(code1, "")
            self.assertTrue(ok2)
            self.assertEqual(code2, "")

            c1, c2 = captured[0], captured[1]
            self.assertEqual(c1["cmd"][c1["cmd"].index("--model") + 1], "gemini-4-neon-low")
            self.assertEqual(json.loads(c1["cmd"][c1["cmd"].index("--settings") + 1]), agy_bridge.COUNCIL_READ_ONLY_SETTINGS)
            self.assertIn("禁止执行命令与联网搜索", json.loads(c1["line"])["message"]["content"])
            self.assertTrue(Path(c1["cwd"]).name == "empty_cwd")

            # Repo-reading prompt keeps real workdir, while carbon-high still converges to carbon-low
            self.assertEqual(c2["cmd"][c2["cmd"].index("--model") + 1], "gemini-4-carbon-low")
            self.assertEqual(Path(c2["cwd"]), workdir)

    def test_run_council_guest_turn_agy_policy_effort_and_empty_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            state.mkdir()
            workdir.mkdir()
            seen_requests = []

            class _FakeAgyBackend:
                def normalize_model_settings(self, _ctx, model, effort):
                    return model, effort

                def run(self, req):
                    seen_requests.append(req)
                    return RunResult("嘉宾发言", "sid-1", False)

            base_ctx = _agy_ctx(state, workdir, effort="high")
            agy_app = SimpleNamespace(harness=SimpleNamespace(backend=_FakeAgyBackend(), context=base_ctx))
            env = SimpleNamespace(topics=SimpleNamespace(apps={"agy": agy_app}))

            with patch.object(app_mc, "AGY_LAUNCH_STAGGER_SECS", 0.0):
                # 1) Neon with catalog default_effort="high" on open-ended product question -> neon-low + empty_cwd
                ok1, txt1, _, _ = app_mc.run_council_guest_turn(
                    env, state, "mc-1", 1,
                    {"key": "agy:gemini-4-neon", "harness": "agy", "model": "gemini-4-neon", "default_effort": "high"},
                    "系统提示", "混合现实游戏的战斗反馈怎么设计？", workdir=workdir,
                )
                # 2) Carbon with catalog default_effort="high" on repo-reading question -> carbon-low + real workdir
                ok2, txt2, _, _ = app_mc.run_council_guest_turn(
                    env, state, "mc-1", 2,
                    {"key": "agy:gemini-4-carbon", "harness": "agy", "model": "gemini-4-carbon", "default_effort": "high"},
                    "系统提示", "请看 covey/app/model_council.py 的并发启动代码", workdir=workdir,
                )

            self.assertTrue(ok1 and txt1 == "嘉宾发言")
            self.assertTrue(ok2 and txt2 == "嘉宾发言")

            r1, r2 = seen_requests[0], seen_requests[1]
            self.assertEqual(r1.context.model, "gemini-4-neon-low")
            self.assertEqual(r1.context.effort, "")
            self.assertTrue(r1.context.options.get("council_read_only"))
            self.assertIn("禁止执行命令与联网搜索", r1.instructions)
            self.assertEqual(r1.context.workdir.name, "empty_cwd")

            self.assertEqual(r2.context.model, "gemini-4-carbon-low")
            self.assertEqual(r2.context.effort, "")
            self.assertTrue(r2.context.options.get("council_read_only"))
            self.assertEqual(r2.context.workdir, workdir)

    def test_multi_agy_launch_stagger_and_stop_event(self) -> None:
        with (
            patch.object(app_mc, "AGY_LAUNCH_STAGGER_SECS", 0.08),
            patch.object(app_mc, "_AGY_NEXT_LAUNCH_MONO", 0.0),
        ):
            barrier = threading.Barrier(2)
            stamps: list[float] = []

            def _worker() -> bool:
                barrier.wait(timeout=2.0)
                ok = app_mc._wait_agy_launch_slot()
                stamps.append(time.monotonic())
                return ok

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: _worker(), range(2)))

            self.assertEqual(results, [True, True])
            stamps.sort()
            self.assertGreaterEqual(stamps[1] - stamps[0], 0.06)

        # Waiting slot returns False promptly when stop_event is set
        stop_ev = threading.Event()
        with (
            patch.object(app_mc, "AGY_LAUNCH_STAGGER_SECS", 2.0),
            patch.object(app_mc, "_AGY_NEXT_LAUNCH_MONO", time.monotonic() + 2.0),
        ):
            timer = threading.Timer(0.05, stop_ev.set)
            timer.start()
            t0 = time.monotonic()
            allowed = app_mc._wait_agy_launch_slot(stop_ev)
            elapsed = time.monotonic() - t0
            timer.cancel()
            self.assertFalse(allowed)
            self.assertLess(elapsed, 0.5)

    def test_council_guest_scratch_home_writes_rules_without_owner_mcp_or_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            owner_home = root / "owner_home"
            (owner_home / ".gemini" / "config" / "plugins").mkdir(parents=True)
            (owner_home / ".gemini" / "antigravity-cli").mkdir(parents=True)
            (owner_home / ".gemini" / "config" / "mcp_config.json").write_text(
                json.dumps({"mcpServers": {"owner_mcp": {"command": "echo"}}}), encoding="utf-8"
            )
            (owner_home / ".gemini" / "config" / "plugins" / "p.json").write_text("{}", encoding="utf-8")
            (owner_home / ".gemini" / "GEMINI.md").write_text("OWNER_GLOBAL_RULE_SECRET\n", encoding="utf-8")

            state = root / "state"
            state.mkdir()
            council_ctx = _agy_ctx(state, root, options={TOOL_LIMIT: READ, "council_read_only": True})
            marker = "T192_ROLE_AND_FORMAT_MARKER"
            turn_rules = f"{marker}\n{app_mc._COUNCIL_RO_SYSTEM_NOTE}"

            homes = agy_bridge.Homes(council_ctx, rules=turn_rules, conversation="")
            try:
                env_out = homes.env({"HOME": str(owner_home)})
                scratch_home = Path(env_out["HOME"])
                self.assertIn("agy-scratch-", scratch_home.name)
                rules_file = scratch_home / ".gemini" / "GEMINI.md"
                self.assertTrue(rules_file.is_file())
                written = rules_file.read_text(encoding="utf-8")
                self.assertIn(marker, written)
                self.assertIn("禁止执行命令与联网搜索", written)
                self.assertNotIn("OWNER_GLOBAL_RULE_SECRET", written)
                self.assertFalse((scratch_home / ".gemini" / "config" / "mcp_config.json").exists())
                self.assertFalse((scratch_home / ".gemini" / "config" / "plugins").exists())
            finally:
                homes.close()

            # Overflowing rules (> RULES_BYTES) split across .gemini/GEMINI.md and .gemini/config/GEMINI.md
            long_rules = ("L" * 100 + "\n") * 260 + "TAIL_MARKER\n"
            homes_long = agy_bridge.Homes(council_ctx, rules=long_rules, conversation="")
            try:
                env_long = homes_long.env({"HOME": str(owner_home)})
                scratch_long = Path(env_long["HOME"])
                main_rules = (scratch_long / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
                cfg_rules = (scratch_long / ".gemini" / "config" / "GEMINI.md").read_text(encoding="utf-8")
                self.assertGreater(len(main_rules.encode("utf-8")), 0)
                self.assertLessEqual(len(main_rules.encode("utf-8")), agy_home_mod.RULES_BYTES + 2)
                self.assertIn("TAIL_MARKER", cfg_rules)
            finally:
                homes_long.close()

    def test_stateless_direct_stop_event_cancels_queued_agy_launch_with_zero_spawns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            env = SimpleNamespace(topics=SimpleNamespace(apps={}))
            part = {"harness": "agy", "model": "gemini-4-neon", "key": "agy:gemini-4-neon"}

            stop_ev = threading.Event()
            entered = threading.Event()
            seen_events: list[bool] = []
            launches: list[dict] = []
            real_wait = app_mc._wait_agy_launch_slot

            def _observe_wait(event=None, *, stagger=None):
                seen_events.append(event is stop_ev)
                app_mc._AGY_NEXT_LAUNCH_MONO = time.monotonic() + 1.0
                entered.set()
                return real_wait(event, stagger=stagger)

            def _forbidden_spawn(*args, **kwargs):
                launches.append({"args": args, "kwargs": kwargs})
                return [{"event": "result", "text": "unexpected"}]

            with (
                patch.object(app_mc, "_wait_agy_launch_slot", side_effect=_observe_wait),
                patch.object(app_mc.agy_home, "signed_in", return_value=True),
                patch.object(app_mc.agy_home, "ScratchHome", return_value=contextlib.nullcontext(root)),
                patch.object(app_mc.model_probe, "_executable", return_value=("/usr/bin/agy", root)),
                patch.object(app_mc, "run_lines", side_effect=_forbidden_spawn),
                patch.object(app_mc.agy_judge, "answer_of", return_value="unexpected"),
                ThreadPoolExecutor(max_workers=1) as pool,
            ):
                fut = pool.submit(
                    app_mc.run_council_guest_turn,
                    env, state, "mc-stop", 1, part, "系统提示", "背景包讨论",
                    workdir=root, stop_event=stop_ev, stateless_direct=True,
                )
                self.assertTrue(entered.wait(3.0))
                stop_ev.set()
                ok, txt, code, sid = fut.result(timeout=5.0)

            self.assertEqual(seen_events, [True])
            self.assertEqual(launches, [])
            self.assertFalse(ok)
            self.assertEqual(txt, "")
            self.assertEqual(code, "stopped")
            self.assertEqual(sid, "")

    def test_run_council_guest_turn_non_agy_keeps_original_readonly_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            state.mkdir()
            workdir.mkdir()
            seen: dict[str, str] = {}

            class _FakeBackend:
                def __init__(self, tag: str) -> None:
                    self.tag = tag

                def normalize_model_settings(self, _ctx, model, effort):
                    return model, effort

                def run(self, req):
                    seen[self.tag] = str(req.instructions or "")
                    return RunResult("ok", f"sid-{self.tag}", False)

            codex_ctx = _agy_ctx(state, workdir, effort="medium")
            agy_ctx = _agy_ctx(state, workdir, effort="high")
            env = SimpleNamespace(
                topics=SimpleNamespace(
                    apps={
                        "codex": SimpleNamespace(harness=SimpleNamespace(backend=_FakeBackend("codex"), context=codex_ctx)),
                        "agy": SimpleNamespace(harness=SimpleNamespace(backend=_FakeBackend("agy"), context=agy_ctx)),
                    }
                )
            )
            with (
                patch.object(app_mc.gateways, "for_model", return_value=None),
                patch.object(app_mc, "AGY_LAUNCH_STAGGER_SECS", 0.0),
            ):
                ok_c, _, _, _ = app_mc.run_council_guest_turn(
                    env, state, "mc-non-agy", 1,
                    {"key": "codex:gpt-6-astra", "harness": "codex", "model": "gpt-6-astra"},
                    "请核对项目实现", "请查看 README.md", workdir=workdir,
                )
                ok_a, _, _, _ = app_mc.run_council_guest_turn(
                    env, state, "mc-non-agy", 2,
                    {"key": "agy:gemini-4-neon", "harness": "agy", "model": "gemini-4-neon"},
                    "请核对项目实现", "请查看 README.md", workdir=workdir,
                )

            self.assertTrue(ok_c)
            self.assertTrue(ok_a)
            self.assertNotIn("禁止执行命令与联网搜索", seen["codex"])
            self.assertNotIn(app_mc._COUNCIL_RO_SYSTEM_NOTE, seen["codex"])
            self.assertIn("只能只读查看代码或文件", seen["codex"])
            self.assertIn("禁止执行命令与联网搜索", seen["agy"])


if __name__ == "__main__":
    unittest.main()
