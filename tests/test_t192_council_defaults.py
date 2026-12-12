"""T192 讨论室默认配置（默认加入模型与默认讨论形式）单测：
覆盖 butler_settings 读写与向后兼容、start_council 默认值生效与显式覆盖、部分默认模型不可用/冷却补齐、
web_settings 快照与单一真源写入。"""
from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from covey.app import model_council as app_mc
from covey.app.web import web_settings
from covey.core import butler_settings, model_council as core_mc, model_health
from covey.core.harness import BridgeContext, RunResult
from covey.core.state import write_json
from support.records import write_topic


def _fake_catalog() -> dict[str, dict[str, object]]:
    return {
        "claude:auto/claude-opus-5-5": {
            "harness": "claude",
            "model": "auto/claude-opus-5-5",
            "display_name": "Claude Opus 5.5",
        },
        "codex:gpt-6.2-astra": {
            "harness": "codex",
            "model": "gpt-6.2-astra",
            "display_name": "GPT-6.2 Astra",
        },
        "codex:maso-cowork/gemini-4-neon": {
            "harness": "codex",
            "model": "maso-cowork/gemini-4-neon",
            "display_name": "Gemini 4 Neon",
        },
        "agy:gemini-4-carbon-low": {
            "harness": "agy",
            "model": "gemini-4-carbon-low",
            "display_name": "Gemini 4 Carbon",
        },
    }


def _make_env(state: Path, chat_id: str, topic_id: str):
    class _Submission:
        def event_context(self, base_ctx, event):
            return SimpleNamespace(
                topic_id=topic_id,
                history_path=state / "topics" / topic_id / "history.jsonl",
                state_dir=state,
                chat_id=chat_id,
            )

    base_ctx = SimpleNamespace(state_dir=state, workdir=state, model="auto/claude-opus-5-5", topic_id="", root_id="")
    host_app = SimpleNamespace(
        spec=SimpleNamespace(name="claude"),
        harness=SimpleNamespace(context=base_ctx),
        submission=_Submission(),
    )
    jobs = SimpleNamespace(topic_jobs=lambda tid, cid: [])
    runtime = SimpleNamespace(in_runner=False, owner_open_id="ou_owner", jobs=jobs, log=lambda *_a, **_k: None)
    topics = SimpleNamespace(default="claude", apps={"claude": host_app})
    env = SimpleNamespace(runtime=runtime, topics=topics, council_cards=None, web_touch=None, state_dir=state, profile=None)
    return env, host_app


class CouncilDefaultsSettingsTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.state = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def test_butler_settings_council_roundtrip_and_backward_compat(self):
        # Missing council field in legacy file loads defaults cleanly
        write_json(butler_settings.path(self.state), {"schema_version": 1, "mode": "agent"})
        loaded = butler_settings.load(self.state)
        self.assertEqual(loaded.council, butler_settings.CouncilDefaults())

        # Corrupted / invalid values gracefully fall back without raising
        bad = butler_settings.from_json({
            "council": {
                "preset": "unknown_preset",
                "mode": "bogus",
                "models": ["codex:a", "", "auto", "codex:a", 123, "claude:b", "agy:c", "codex:d", "codex:e"],
            }
        })
        self.assertEqual(bad.council.preset, "")
        self.assertEqual(bad.council.mode, "")
        self.assertEqual(bad.council.models, ("codex:a", "claude:b", "agy:c", "codex:d"))

        # Persist and reload via update()
        updated = butler_settings.update(
            self.state,
            council=butler_settings.CouncilDefaults(
                preset="deep",
                mode="classic",
                models=("codex:gpt-6.2-astra", "agy:gemini-4-carbon-low"),
            ),
        )
        self.assertEqual(updated.council.preset, "deep")
        reloaded = butler_settings.load(self.state)
        self.assertEqual(reloaded.council.preset, "deep")
        self.assertEqual(reloaded.council.mode, "classic")
        self.assertEqual(reloaded.council.models, ("codex:gpt-6.2-astra", "agy:gemini-4-carbon-low"))

    def test_start_council_applies_defaults_and_allows_explicit_override_and_auto(self):
        chat_id, topic_id = "oc_cdef", "t_cdef_1"
        write_topic(self.state, topic_id=topic_id, chat_id=chat_id, root_id="om_root", harness_id="claude", model="auto/claude-opus-5-5", title="默认配置测试")
        butler_settings.update(
            self.state,
            council=butler_settings.CouncilDefaults(
                preset="quick",
                mode="classic",
                models=("codex:gpt-6.2-astra", "agy:gemini-4-carbon-low"),
            ),
        )
        env, host_app = _make_env(self.state, chat_id, topic_id)

        with (
            patch("covey.app.launch_models.available_models", return_value=_fake_catalog()),
            patch("covey.app.web.web_launch.base_app", return_value=(host_app, host_app.harness.context)),
            patch.object(app_mc, "_run_council_bg", return_value=None),
        ):
            # 1) Omitting preset/mode/models inherits saved defaults
            app_mc.start_council(env, host_app, self.state, chat_id, topic_id, "op1", {"text": "用默认配置开讨论"}, council_id_override="mc-def-1")
            rec1 = core_mc.load_council(self.state, topic_id, "mc-def-1")
            assert rec1 is not None
            self.assertEqual(rec1["preset"], "quick")
            self.assertEqual(rec1["mode"], "classic")
            self.assertEqual([p["key"] for p in rec1["participants"]], ["codex:gpt-6.2-astra", "agy:gemini-4-carbon-low"])
            rec1["status"] = "done"
            core_mc.save_council(self.state, topic_id, rec1)

            # 2) Explicit per-call override wins over defaults
            app_mc.start_council(
                env, host_app, self.state, chat_id, topic_id, "op2",
                {"text": "单次覆盖", "preset": "deep", "mode": "chatroom", "models": ["claude:auto/claude-opus-5-5", "codex:maso-cowork/gemini-4-neon"]},
                council_id_override="mc-def-2",
            )
            rec2 = core_mc.load_council(self.state, topic_id, "mc-def-2")
            assert rec2 is not None
            self.assertEqual(rec2["preset"], "deep")
            self.assertEqual(rec2["mode"], "chatroom")
            self.assertEqual([p["key"] for p in rec2["participants"]], ["claude:auto/claude-opus-5-5", "codex:maso-cowork/gemini-4-neon"])
            rec2["status"] = "done"
            core_mc.save_council(self.state, topic_id, rec2)

            # 3) Explicit models=["auto"] overrides saved default model list with live healthy auto-pick
            app_mc.start_council(
                env, host_app, self.state, chat_id, topic_id, "op3",
                {"text": "单次改回自动选模", "preset": "debate", "mode": "chatroom", "models": ["auto"]},
                council_id_override="mc-def-3",
            )
            rec3 = core_mc.load_council(self.state, topic_id, "mc-def-3")
            assert rec3 is not None
            self.assertEqual(rec3["preset"], "debate")
            self.assertGreaterEqual(len(rec3["participants"]), 2)

    def test_start_council_backfills_when_default_model_unavailable_or_cooling(self):
        chat_id, topic_id = "oc_cdef_fb", "t_cdef_fb"
        write_topic(self.state, topic_id=topic_id, chat_id=chat_id, root_id="om_root_fb", harness_id="claude", model="auto/claude-opus-5-5", title="降级补齐")
        butler_settings.update(
            self.state,
            council=butler_settings.CouncilDefaults(
                preset="debate",
                mode="chatroom",
                models=("codex:gpt-6.2-astra", "codex:removed-model", "agy:gemini-4-carbon-low"),
            ),
        )
        # Put one configured default model into cooldown too
        model_health.observe(self.state, "codex", "gpt-6.2-astra", status="failed", error="quota_exhausted", cooldown=True)
        env, host_app = _make_env(self.state, chat_id, topic_id)

        with (
            patch("covey.app.launch_models.available_models", return_value=_fake_catalog()),
            patch("covey.app.web.web_launch.base_app", return_value=(host_app, host_app.harness.context)),
            patch.object(app_mc, "_run_council_bg", return_value=None),
        ):
            receipt = app_mc.start_council(
                env, host_app, self.state, chat_id, topic_id, "op-fb", {"text": "测试默认模型降级补齐"}, council_id_override="mc-fb-1"
            )
        rec = core_mc.load_council(self.state, topic_id, "mc-fb-1")
        assert rec is not None
        keys = [p["key"] for p in rec["participants"]]
        self.assertIn("agy:gemini-4-carbon-low", keys)
        self.assertNotIn("codex:gpt-6.2-astra", keys)
        self.assertNotIn("codex:removed-model", keys)
        self.assertEqual(len(keys), 3)
        self.assertIn("不可用已跳过", receipt)

    def test_web_settings_change_council_persists_and_validates(self):
        env, _ = _make_env(self.state, "oc_ws", "t_ws")
        env.settings = SimpleNamespace()
        ws = web_settings.WebSettings(env)
        ws.context()

        msg = ws.change({"what": "council", "preset": "deep", "mode": "classic", "models": ["codex:gpt-6.2-astra", "agy:gemini-4-carbon-low"]}, owner=True)
        self.assertIn("深度共创", msg)
        self.assertIn("经典互评", msg)
        self.assertIn("默认模型 2 个", msg)

        saved = butler_settings.load(self.state)
        self.assertEqual(saved.council.preset, "deep")
        self.assertEqual(saved.council.mode, "classic")
        self.assertEqual(saved.council.models, ("codex:gpt-6.2-astra", "agy:gemini-4-carbon-low"))

        snap = ws.council(saved)
        self.assertEqual(snap["preset"], "deep")
        self.assertEqual(snap["mode"], "classic")
        self.assertEqual(snap["models"], ["codex:gpt-6.2-astra", "agy:gemini-4-carbon-low"])

        # Clearing models resets to auto-pick
        msg_clear = ws.change({"what": "council", "preset": "", "mode": "", "models": []}, owner=True)
        self.assertIn("自动按健康状态选模", msg_clear)
        self.assertEqual(butler_settings.load(self.state).council, butler_settings.CouncilDefaults())

        # Reject invalid inputs
        with self.assertRaises(ValueError):
            ws.change({"what": "council", "preset": "bad", "mode": "", "models": []}, owner=True)
        with self.assertRaises(ValueError):
            ws.change({"what": "council", "preset": "", "mode": "bad", "models": []}, owner=True)
        with self.assertRaises(ValueError):
            ws.change({"what": "council", "preset": "", "mode": "", "models": ["a", "b", "c", "d", "e"]}, owner=True)

    def test_council_timeout_settings_validation_and_resolution(self):
        # 1) butler_settings backward compat and validation for council.timeout
        bad = butler_settings.from_json({"council": {"timeout": 30}})
        self.assertEqual(bad.council.timeout, 0)
        bad_bool = butler_settings.from_json({"council": {"timeout": True}})
        self.assertEqual(bad_bool.council.timeout, 0)
        bad_hi = butler_settings.from_json({"council": {"timeout": 900}})
        self.assertEqual(bad_hi.council.timeout, 0)
        ok_cfg = butler_settings.from_json({"council": {"timeout": 300}})
        self.assertEqual(ok_cfg.council.timeout, 300)

        # 2) _resolve_council_timeouts matrix
        self.assertEqual(app_mc._resolve_council_timeouts(0), (180, 120, 75, 210))
        self.assertEqual(app_mc._resolve_council_timeouts(None), (180, 120, 75, 210))
        self.assertEqual(app_mc._resolve_council_timeouts(180), (180, 180, 75, 210))
        self.assertEqual(app_mc._resolve_council_timeouts(240), (240, 240, 120, 240))
        self.assertEqual(app_mc._resolve_council_timeouts(300), (300, 300, 150, 300))
        self.assertEqual(app_mc._resolve_council_timeouts(420), (420, 420, 180, 420))
        self.assertEqual(app_mc._resolve_council_timeouts(600), (600, 600, 180, 600))
        self.assertEqual(app_mc._resolve_council_timeouts(60), (60, 60, 60, 210))

        # 3) web_settings save / snapshot / reset / reject invalid timeout
        env, _ = _make_env(self.state, "oc_ws_t", "t_ws_t")
        env.settings = SimpleNamespace()
        ws = web_settings.WebSettings(env)
        msg = ws.change({"what": "council", "preset": "debate", "mode": "chatroom", "models": [], "timeout": 300}, owner=True)
        self.assertIn("300s", msg)
        saved = butler_settings.load(self.state)
        self.assertEqual(saved.council.timeout, 300)
        snap = ws.council(saved)
        self.assertEqual(snap["timeout"], 300)
        self.assertEqual(snap["default_timeout"], 180)
        self.assertEqual(snap["min_timeout"], 60)
        self.assertEqual(snap["max_timeout"], 600)
        self.assertEqual(snap["timeout_presets"], [180, 240, 300, 420, 600])

        msg_reset = ws.change({"what": "council", "preset": "", "mode": "", "models": [], "timeout": 0}, owner=True)
        self.assertIn("默认超时（180s）", msg_reset)
        self.assertEqual(butler_settings.load(self.state).council.timeout, 0)

        for bad_t in (59, 601, -10, True, False, "300", 180.5):
            if bad_t is False:
                with self.assertRaises(ValueError):
                    ws.change({"what": "council", "preset": "", "mode": "", "models": [], "timeout": bad_t}, owner=True)
            else:
                with self.assertRaises(ValueError):
                    ws.change({"what": "council", "preset": "", "mode": "", "models": [], "timeout": bad_t}, owner=True)

    def test_start_council_records_configured_timeout_and_gateway_respects_it(self):
        chat_id, topic_id = "oc_cto", "t_cto_1"
        write_topic(self.state, topic_id=topic_id, chat_id=chat_id, root_id="om_root", harness_id="claude", model="auto/claude-opus-5-5", title="超时配置测试")
        butler_settings.update(self.state, council=butler_settings.CouncilDefaults(timeout=300))
        env, host_app = _make_env(self.state, chat_id, topic_id)

        with (
            patch("covey.app.launch_models.available_models", return_value=_fake_catalog()),
            patch("covey.app.web.web_launch.base_app", return_value=(host_app, host_app.harness.context)),
            patch.object(app_mc, "_run_council_bg", return_value=None),
        ):
            app_mc.start_council(
                env, host_app, self.state, chat_id, topic_id, "op_to_1",
                {"text": "测试超时配置透传"},
                council_id_override="mc-to-1",
            )
            rec = core_mc.load_council(self.state, topic_id, "mc-to-1")
            assert rec is not None
            self.assertEqual(rec.get("timeout"), 300)
            self.assertEqual(app_mc._record_timeouts(rec, self.state), (300, 300, 150, 300))

            # Explicit per-launch timeout override works; invalid value rejected
            rec["status"] = "done"
            core_mc.save_council(self.state, topic_id, rec)
            app_mc.start_council(
                env, host_app, self.state, chat_id, topic_id, "op_to_2",
                {"text": "测试单次覆盖超时", "timeout": 420},
                council_id_override="mc-to-2",
            )
            rec2 = core_mc.load_council(self.state, topic_id, "mc-to-2")
            assert rec2 is not None
            self.assertEqual(rec2.get("timeout"), 420)
            self.assertEqual(app_mc._record_timeouts(rec2, self.state), (420, 420, 180, 420))

            rec2["status"] = "done"
            core_mc.save_council(self.state, topic_id, rec2)
            with self.assertRaises(ValueError):
                app_mc.start_council(
                    env, host_app, self.state, chat_id, topic_id, "op_to_3",
                    {"text": "非法超时", "timeout": 30},
                    council_id_override="mc-to-3",
                )

        # Gateway guest uses configured gateway_timeout when provided, else default 120s
        seen_gw_timeouts: list[int] = []

        def _fake_gw(gw, model, system, prompt, *, timeout=120):
            seen_gw_timeouts.append(timeout)
            return True, "ok", ""

        with (
            patch.object(app_mc.gateways, "for_model", return_value=SimpleNamespace(name="gw")),
            patch.object(app_mc, "_call_gateway", side_effect=_fake_gw),
        ):
            app_mc.ask_council_model(env, self.state, "codex", "gw/m", "sys", "usr")
            app_mc.ask_council_model(env, self.state, "codex", "gw/m", "sys", "usr", timeout=300, gateway_timeout=300)
        self.assertEqual(seen_gw_timeouts, [120, 300])

    def test_framing_timeouts_preserve_maso_default_180s_and_apply_configured_values(self):
        import threading

        chat_id, topic_id = "oc_maso_fr", "t_maso_fr"
        write_topic(
            self.state, topic_id=topic_id, chat_id=chat_id, root_id="om_root",
            harness_id="maso", model="maso-pro", title="Maso开场超时回归",
        )
        seen_maso_timeouts: list[int] = []

        class _FakeMasoBackend:
            def run(self, req):
                seen_maso_timeouts.append(req.context.timeout)
                return RunResult('```json\n{"title":"T","summary":"S","focus_points":["F"]}\n```', "", False)

        maso_ctx = BridgeContext(
            profile="p", workspace_name="covey", default_workdir=self.state, workdir=self.state,
            state_dir=self.state, history_path=self.state / "h.jsonl", session_path=self.state / "s",
            sessions_dir=self.state / "sessions", model="maso-pro", effort="", timeout=180,
            backend_cmd=["maso"], skip_permissions=True, options={"maso_port": 18888},
        )
        maso_app = SimpleNamespace(
            spec=SimpleNamespace(name="maso"),
            harness=SimpleNamespace(backend=_FakeMasoBackend(), context=maso_ctx),
        )
        env = SimpleNamespace(
            runtime=SimpleNamespace(log=lambda *_a, **_k: None),
            topics=SimpleNamespace(apps={"maso": maso_app}),
        )

        # 1) Maso moderator framing: default timeout=0 -> 180s; explicit timeout=300 -> 300s
        for cfg_t, cid in ((0, "mc-maso-def"), (300, "mc-maso-300")):
            rec = core_mc.make_council(
                council_id=cid, topic_id=topic_id, message_id="m1", prompt="讨论方案",
                participants=[{"key": "codex:a", "harness": "codex", "model": "a", "label": "A"}],
                rounds=1, mode="chatroom", moderator_harness="maso", moderator_model="maso-pro",
                moderator_key="maso:maso-pro", moderator_label="Maso",
            )
            if cfg_t > 0:
                rec["timeout"] = cfg_t
            core_mc.save_council(self.state, topic_id, rec)
            app_mc._chatroom_step_framing(
                env, maso_app, self.state, topic_id, "Maso开场超时回归", "讨论方案",
                "", "", "", self.state, rec, threading.Lock(), threading.Event(), None,
            )
        self.assertEqual(seen_maso_timeouts, [180, 300])

        # 2) Regular Stage 0 framing (non-Maso): default timeout=0 -> 75s; explicit timeout=300 -> 150s
        seen_stage0_timeouts: list[int] = []

        def _fake_ask(_env, _state, _h, _m, _sys, _usr, *, workdir=None, timeout=180):
            seen_stage0_timeouts.append(timeout)
            return True, '```json\n{"title":"T","summary":"S","focus_points":["F"]}\n```', ""

        claude_app = SimpleNamespace(
            spec=SimpleNamespace(name="claude"),
            harness=SimpleNamespace(context=SimpleNamespace(model="claude-opus-5-5")),
        )
        with (
            patch.object(app_mc.gateways, "for_model", return_value=None),
            patch.object(app_mc, "ask_council_model", side_effect=_fake_ask),
        ):
            for cfg_t, cid in ((0, "mc-s0-def"), (300, "mc-s0-300")):
                rec = core_mc.make_council(
                    council_id=cid, topic_id=topic_id, message_id="m2", prompt="讨论方案",
                    participants=[{"key": "codex:a", "harness": "codex", "model": "a", "label": "A"}],
                    rounds=1, mode="chatroom", moderator_harness="claude", moderator_model="claude-opus-5-5",
                    moderator_key="claude:claude-opus-5-5", moderator_label="Claude",
                )
                if cfg_t > 0:
                    rec["timeout"] = cfg_t
                core_mc.save_council(self.state, topic_id, rec)
                app_mc._chatroom_step_framing(
                    env, claude_app, self.state, topic_id, "常规Stage0", "讨论方案",
                    "", "", "", self.state, rec, threading.Lock(), threading.Event(), None,
                )
        self.assertEqual(seen_stage0_timeouts, [75, 150])


if __name__ == "__main__":
    unittest.main()
