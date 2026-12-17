"""Unit and regression tests for T386 Batch 1 stability hardening (R1-R4, H4, C1-C4)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import urllib.error

from covey.app import auto_retry, digest, harnesses, launch_models, turn_settle, worker
from covey.backends.agy import bridge as agy_bridge
from covey.backends.claude.bridge import ClaudeBackend
from covey.backends.codex import appserver as codex_appserver, turn as codex_turn
from covey.backends.codex.bridge import CodexBackend
from covey.cards import digest as digest_cards
from covey.core import exec_targets, failure, model_health
from covey.core.harness import BridgeContext, RunResult
from covey.core.result import ERROR_CODES, ExecutionOutcome
from covey.core.state import write_json


def _ctx(root: Path, *, model: str = "gemini-4-neon", effort: str = "high", cmd=None) -> BridgeContext:
    return BridgeContext(
        profile=None,
        workspace_name="ws",
        default_workdir=root,
        workdir=root,
        state_dir=root,
        history_path=root / "history.jsonl",
        session_path=root / "sid",
        sessions_dir=root / "sessions",
        model=model,
        effort=effort,
        timeout=30,
        backend_cmd=cmd or ["agy"],
        skip_permissions=True,
        options={"harness_id": "agy", "harness_label": "Antigravity"},
    )


class R1FallbackFilterTests(unittest.TestCase):
    def test_filter_listed_fallbacks_warns_and_drops_unlisted_models(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            write_json(state / "launch-models" / "codex.json", {
                "updated_at": time.time(),
                "models": {"gpt-5.4": {"display_name": "GPT-5.4"}, "gpt-5.3-codex": {"display_name": "GPT-5.3"}},
            })
            write_json(state / "launch-models" / "agy.json", {
                "updated_at": time.time(),
                "models": {"gemini-4-hydrogen": {"display_name": "Hydrogen", "levels": ["high"]}},
            })
            logs: list[str] = []
            filtered = harnesses.filter_listed_fallbacks(
                state,
                "agy",
                ("gemini-4-hydrogen-high", "codex:gpt-6-astra", "codex:gpt-5.4", "claude:claude-opus-4-6"),
                log=logs.append,
            )
            # agy listed (after effort normalization), codex:gpt-6-astra dropped + warned,
            # codex:gpt-5.4 kept, claude kept because claude catalog does not exist yet (cold boot).
            self.assertEqual(filtered, ("gemini-4-hydrogen-high", "codex:gpt-5.4", "claude:claude-opus-4-6"))
            self.assertEqual(len(logs), 1)
            self.assertIn("gpt-6-astra", logs[0])


class R2AgyModelCatalogAndOutcomeTests(unittest.TestCase):
    def test_parse_available_models_and_contains(self):
        stderr = (
            "error: model gemini-4-neon-high is not recognized as a known model or custom model in settings\n"
            "Available models:\n"
            "  gemini-4-hydrogen-high (Gemini 4 Hydrogen (High))\n"
            "  Gemini 4 Carbon (Medium)\n"
        )
        avail = agy_bridge.parse_available_models(stderr)
        self.assertEqual(len(avail), 2)
        self.assertTrue(agy_bridge.available_models_contains(avail, "gemini-4-hydrogen-high"))
        self.assertTrue(agy_bridge.available_models_contains(avail, "gemini-4-carbon-medium"))
        self.assertFalse(agy_bridge.available_models_contains(avail, "gemini-4-neon-high"))

        inline = "Available models: gemini-4-hydrogen-high, gemini-4-carbon-high\n"
        self.assertEqual(agy_bridge.parse_available_models(inline), ["gemini-4-hydrogen-high", "gemini-4-carbon-high"])

    def test_non_empty_available_models_omitting_target_never_rewrites_to_server_fault(self):
        stderr = (
            "error: model gemini-4-neon-high is not recognized as a known model or custom model in settings\n"
            "Available models:\n"
            "  gemini-4-hydrogen-high (Gemini 4 Hydrogen (High))\n"
        )
        rows = SimpleNamespace(sid=None, result=None, invalid=False, kinds={})
        status, code = agy_bridge.outcome(rows, 1, stderr, threading.Event(), listed_model="gemini-4-neon-high")
        self.assertEqual((status, code), ("failed", "model_unavailable"))
        self.assertFalse(
            agy_bridge.is_transient_model_map(
                agy_bridge.error_words(rows, stderr), stderr=stderr, listed_model="gemini-4-neon-high"
            )
        )

    def test_missing_or_matching_available_models_allows_transient_map_retry(self):
        stderr_no_list = "error: model gemini-4-neon-high is not recognized as a known model or custom model in settings\n"
        rows = SimpleNamespace(sid=None, result=None, invalid=False, kinds={})
        self.assertTrue(
            agy_bridge.is_transient_model_map(
                agy_bridge.error_words(rows, stderr_no_list), stderr=stderr_no_list, listed_model="gemini-4-neon-high"
            )
        )
        stderr_with_match = (
            "error: model gemini-4-neon-high is not recognized as a known model or custom model in settings\n"
            "Available models:\n"
            "  gemini-4-neon-high (Gemini 4 Neon (High))\n"
        )
        self.assertTrue(
            agy_bridge.is_transient_model_map(
                agy_bridge.error_words(rows, stderr_with_match), stderr=stderr_with_match, listed_model="gemini-4-neon-high"
            )
        )

    def test_model_catalog_enforces_ttl_and_refresh_hint_bumps_fingerprint(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            backend = agy_bridge.AntigravityBackend()
            ctx = _ctx(root)
            cat_path = root / "launch-models" / "agy.json"
            write_json(cat_path, {"updated_at": time.time() - 7200, "models": {"gemini-4-neon": {"levels": ["high"]}}})
            self.assertEqual(backend.model_catalog(ctx), {})

            write_json(cat_path, {"updated_at": time.time(), "models": {"gemini-4-neon": {"levels": ["high"]}}})
            self.assertIn("gemini-4-neon", backend.model_catalog(ctx))

            fp1 = backend.catalog_fingerprint(ctx)
            agy_bridge._touch_catalog_refresh_hint(root)
            fp2 = backend.catalog_fingerprint(ctx)
            self.assertNotEqual(fp1, fp2)

    def test_run_stream_fast_fails_removed_model_and_touches_refresh_hint(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls = root / "calls.txt"
            cli = root / "fake_agy.py"
            cli.write_text(
                "import sys\n"
                f"open({str(calls)!r}, 'a').write('1\\n')\n"
                "sys.stderr.write('error: model gemini-4-neon-high is not recognized as a known model or custom model in settings\\n')\n"
                "sys.stderr.write('Available models:\\n  gemini-4-hydrogen-high (Gemini 4 Hydrogen (High))\\n')\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            ctx = _ctx(root, cmd=[sys.executable, str(cli)])
            req = SimpleNamespace(
                context=ctx,
                prompt="hi",
                session_id=None,
                instructions="",
                publish=lambda *a, **kw: None,
                inputs=SimpleNamespace(
                    run_id="00000000-0000-4000-8000-000000000099",
                    attachments=(),
                    cancel_event=threading.Event(),
                    progress=lambda *a, **kw: None,
                ),
                observers=SimpleNamespace(
                    control=lambda c: None,
                    session=lambda s: None,
                    process=lambda p: None,
                    verified_reply=lambda r: None,
                ),
                emit=lambda name, data, cb=None: None,
            )
            res = agy_bridge.run_stream(
                req,
                [sys.executable, str(cli)],
                '{"event":"user","message":{"content":"hi"}}\n',
                dict(os.environ),
                listed_model="gemini-4-neon-high",
            )
            self.assertTrue(res.is_error)
            self.assertEqual(res.outcome.error_code, "model_unavailable")
            self.assertEqual(len(calls.read_text().splitlines()), 1)
            self.assertTrue((root / "launch-models" / agy_bridge.REFRESH_HINT_FILE).is_file())


class R3AgyTransientAuthTimeoutTests(unittest.TestCase):
    def test_signed_in_transient_auth_timeout_classifies_as_server_fault(self):
        rows = SimpleNamespace(sid=None, result={"status": "ERROR", "error": "authentication failed or timed out"}, invalid=False, kinds={})
        stderr = "Post https://oauth2.googleapis.com/token: TLS handshake timeout\nerror: authentication failed or timed out\n"
        self.assertEqual(agy_bridge.outcome(rows, 1, stderr, threading.Event(), signed_in=True), ("failed", "server_fault"))
        # Without local credentials, bare auth timeout stays authentication_error.
        rows_bare = SimpleNamespace(sid=None, result={"status": "ERROR", "error": "authentication failed or timed out"}, invalid=False, kinds={})
        self.assertEqual(
            agy_bridge.outcome(rows_bare, 1, "error: authentication failed or timed out\n", threading.Event(), signed_in=False),
            ("failed", "authentication_error"),
        )
        # Signed-in account that still prints interactive login URL prompt stays authentication_error.
        stderr_prompt = (
            "Authentication required. Please visit the URL to log in:\n"
            "  https://accounts.google.com/o/oauth2/auth?x=1\n"
            "error: authentication failed or timed out\n"
        )
        self.assertEqual(agy_bridge.outcome(rows_bare, 1, stderr_prompt, threading.Event(), signed_in=True), ("failed", "authentication_error"))


class R4RemoteRelayTransientTests(unittest.TestCase):
    def _target(self, root: Path) -> exec_targets.ExecTarget:
        kf = root / "key.txt"
        kf.write_text("dummy-test-key\n", encoding="utf-8")
        return exec_targets.ExecTarget(
            name="mac",
            workdir=root,
            node="mac-node",
            relay_url="https://relay.example.invalid",
            key_file=kf,
            remote_root="/Users/test/repo",
            direct_relay="on",
        )

    def test_probe_online_detail_distinguishes_transient_vs_permanent(self):
        with tempfile.TemporaryDirectory() as td:
            target = self._target(Path(td))
            exec_targets.invalidate_probe_cache(target)
            with mock.patch("urllib.request.build_opener") as m_open:
                m_open.return_value.open.side_effect = urllib.error.HTTPError(
                    target.relay_url, 502, "Bad Gateway", {}, None
                )
                ok, _reason, code = exec_targets.probe_online_detail(target, retry_delays=())
                self.assertFalse(ok)
                self.assertEqual(code, "remote_relay_transient")

                m_open.return_value.open.side_effect = urllib.error.URLError("TLS handshake timeout")
                ok, _reason, code = exec_targets.probe_online_detail(target, retry_delays=())
                self.assertFalse(ok)
                self.assertEqual(code, "remote_relay_transient")

                m_open.return_value.open.side_effect = urllib.error.HTTPError(
                    target.relay_url, 401, "Unauthorized", {}, None
                )
                ok, _reason, code = exec_targets.probe_online_detail(target, retry_delays=())
                self.assertFalse(ok)
                self.assertEqual(code, "workdir_missing")

            self.assertIn("remote_relay_transient", ERROR_CODES)
            view = failure.failure_view({
                "status": "failed",
                "failure_code": "remote_relay_transient",
                "topic_id": "t1",
                "auto_retry_state": "pending",
                "auto_retry_kind": "remote_relay_transient",
                "auto_retry_attempt": 1,
                "auto_retry_at": time.time() + 15,
            }, now=time.time())
            self.assertIsNotNone(view)
            self.assertIn("自动重试", view["title"])

    def test_three_backends_propagate_remote_relay_transient_in_start_refusal(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = self._target(root)
            ctx = _ctx(root)
            with mock.patch.object(exec_targets, "probe_online_detail", return_value=(False, "relay 502", "remote_relay_transient")):
                with mock.patch("covey.backends.claude.bridge.remote_resolution", return_value=(target, "")):
                    self.assertEqual(ClaudeBackend().start_refusal(ctx)[0], "remote_relay_transient")
                with mock.patch("covey.backends.codex.remote_exec.remote_resolution", return_value=(target, "")), \
                     mock.patch("covey.backends.codex.remote_exec.check_cli_gate", return_value=""):
                    self.assertEqual(CodexBackend().start_refusal(ctx)[0], "remote_relay_transient")
                with mock.patch("covey.backends.agy.bridge.remote_resolution", return_value=(target, "")):
                    self.assertEqual(agy_bridge.AntigravityBackend().start_refusal(ctx)[0], "remote_relay_transient")


class H4CodexMagpieStreamCutTests(unittest.TestCase):
    def test_can_continue_stream_cut_enforces_zero_side_effects_and_rule6(self):
        err = {"message": "reading OpenAI's stream failed: unexpected EOF"}
        self.assertTrue(codex_turn.is_magpie_stream_cut(err))
        self.assertEqual(codex_turn.codex_failure_code(err), "server_fault")

        rpc = SimpleNamespace(
            side_effect_seen=False,
            input_lock=threading.Lock(),
            input_ids=[],
            user_requests=set(),
            control_error=False,
            pause_for_question=None,
            process=SimpleNamespace(poll=lambda: None),
            turn_error=err,
        )
        self.assertTrue(codex_turn.can_continue_stream_cut(rpc, "failed", "server_fault"))
        # Rule 6: any accepted steer input blocks replay.
        rpc.input_ids = ["steer-1"]
        self.assertFalse(codex_turn.can_continue_stream_cut(rpc, "failed", "server_fault"))
        rpc.input_ids = []
        # Any non-readonly item blocks continuation.
        rpc.side_effect_seen = True
        self.assertFalse(codex_turn.can_continue_stream_cut(rpc, "failed", "server_fault"))

    def test_run_appserver_continues_once_on_zero_side_effect_magpie_stream_cut(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_cli = root / "fake_codex.py"
            fake_cli.write_text(
                "import json, sys\n"
                "turns = 0\n"
                "for raw in sys.stdin:\n"
                "    msg = json.loads(raw)\n"
                "    m = msg.get('method')\n"
                "    mid = msg.get('id')\n"
                "    if m == 'initialize':\n"
                "        print(json.dumps({'id': mid, 'result': {}}), flush=True)\n"
                "    elif m == 'thread/start':\n"
                "        print(json.dumps({'id': mid, 'result': {'thread': {'id': 'thr-1'}}}), flush=True)\n"
                "    elif m == 'turn/start':\n"
                "        turns += 1\n"
                "        tid = f'turn-{turns}'\n"
                "        print(json.dumps({'id': mid, 'result': {'turn': {'id': tid}}}), flush=True)\n"
                "        if turns == 1:\n"
                "            print(json.dumps({'method': 'item/started', 'params': {'threadId': 'thr-1', 'turnId': tid, 'item': {'id': 'r1', 'type': 'reasoning'}}}), flush=True)\n"
                "            print(json.dumps({'method': 'turn/completed', 'params': {'threadId': 'thr-1', 'turn': {'id': tid, 'status': 'failed', 'error': {'message': \"reading OpenAI's stream failed\"}}}}), flush=True)\n"
                "        else:\n"
                "            item = {'id': 'msg-2', 'type': 'agentMessage', 'phase': 'final_answer', 'text': '续接成功'}\n"
                "            print(json.dumps({'method': 'turn/completed', 'params': {'threadId': 'thr-1', 'turn': {'id': tid, 'status': 'completed', 'error': None, 'itemsView': 'full', 'items': [item]}}}), flush=True)\n",
                encoding="utf-8",
            )
            ctx = _ctx(root, model="gpt-5.4", effort="", cmd=[sys.executable, str(fake_cli)])
            ctx = BridgeContext(**{**ctx.__dict__, "options": {"harness_id": "codex"}})
            events = []
            req = SimpleNamespace(
                context=ctx,
                prompt="hello",
                user_message=None,
                session_id=None,
                instructions="",
                publish=lambda *a, **kw: None,
                inputs=SimpleNamespace(
                    run_id="00000000-0000-4000-8000-000000000101",
                    attachments=(),
                    cancel_event=threading.Event(),
                    progress=lambda *a, **kw: None,
                ),
                observers=SimpleNamespace(
                    control=lambda c: None,
                    session=lambda s: None,
                    process=lambda p: None,
                    event=lambda *a: events.append((a[0], a[1])),
                ),
            )
            with mock.patch.object(codex_appserver, "STREAM_CUT_RETRY_DELAY", 0.01):
                res = codex_appserver.run_appserver(req, dict(os.environ))
            self.assertFalse(res.is_error, res.text)
            self.assertEqual(res.text, "续接成功")
            self.assertTrue(any(k == "progress_note" and "无感续接" in str(d.get("text", "")) for k, d in events))

    def test_run_appserver_never_continues_stream_cut_after_command_side_effect(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls = root / "turns.txt"
            fake_cli = root / "fake_codex_se.py"
            fake_cli.write_text(
                "import json, sys\n"
                "turns = 0\n"
                "for raw in sys.stdin:\n"
                "    msg = json.loads(raw)\n"
                "    m = msg.get('method')\n"
                "    mid = msg.get('id')\n"
                "    if m == 'initialize':\n"
                "        print(json.dumps({'id': mid, 'result': {}}), flush=True)\n"
                "    elif m == 'thread/start':\n"
                "        print(json.dumps({'id': mid, 'result': {'thread': {'id': 'thr-se'}}}), flush=True)\n"
                "    elif m == 'turn/start':\n"
                "        turns += 1\n"
                f"        open({str(calls)!r}, 'a').write(f'{{turns}}\\n')\n"
                "        tid = f'turn-{turns}'\n"
                "        print(json.dumps({'id': mid, 'result': {'turn': {'id': tid}}}), flush=True)\n"
                "        print(json.dumps({'method': 'item/started', 'params': {'threadId': 'thr-se', 'turnId': tid, 'item': {'id': 'cmd-1', 'type': 'commandExecution', 'command': 'ls'}}}), flush=True)\n"
                "        print(json.dumps({'method': 'turn/completed', 'params': {'threadId': 'thr-se', 'turn': {'id': tid, 'status': 'failed', 'error': {'message': \"reading OpenAI's stream failed\"}}}}), flush=True)\n",
                encoding="utf-8",
            )
            ctx = _ctx(root, model="gpt-5.4", effort="", cmd=[sys.executable, str(fake_cli)])
            ctx = BridgeContext(**{**ctx.__dict__, "options": {"harness_id": "codex"}})
            req = SimpleNamespace(
                context=ctx,
                prompt="hello",
                user_message=None,
                session_id=None,
                instructions="",
                publish=lambda *a, **kw: None,
                inputs=SimpleNamespace(
                    run_id="00000000-0000-4000-8000-000000000102",
                    attachments=(),
                    cancel_event=threading.Event(),
                    progress=lambda *a, **kw: None,
                ),
                observers=SimpleNamespace(
                    control=lambda c: None,
                    session=lambda s: None,
                    process=lambda p: None,
                    event=lambda *a: None,
                ),
            )
            with mock.patch.object(codex_appserver, "STREAM_CUT_RETRY_DELAY", 0.01):
                res = codex_appserver.run_appserver(req, dict(os.environ))
            self.assertTrue(res.is_error)
            self.assertEqual(res.outcome.error_code, "server_fault")
            self.assertEqual(len(calls.read_text().splitlines()), 1)


class C1ToC4HealthRetryDigestTests(unittest.TestCase):
    def test_c1_model_health_cooldowns_normalization_and_catalog_clear(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            now = 1_800_000_000.0
            self.assertEqual(model_health.normalize_model_key("agy", "gemini-4-neon-high"), "gemini-4-neon")
            # Codex real model suffix "-max" must NOT be stripped.
            self.assertEqual(model_health.normalize_model_key("codex", "gpt-5.1-codex-max"), "gpt-5.1-codex-max")

            model_health.observe(state, "agy", "gemini-4-neon-high", status="failed", error="model_unavailable", now=now)
            cooling, info = model_health.is_cooling_down(state, "agy", "gemini-4-neon", now=now + 10)
            self.assertTrue(cooling)
            self.assertEqual(info["error"], "model_unavailable")
            self.assertAlmostEqual(info["cooldown_remaining"], 290, delta=2)

            cleared = model_health.clear_unavailable_if_listed(state, "agy", ["gemini-4-neon"], now=now + 20)
            self.assertEqual(cleared, 1)
            cooling2, _ = model_health.is_cooling_down(state, "agy", "gemini-4-neon", now=now + 21)
            self.assertFalse(cooling2)

            model_health.observe(state, "codex", "gpt-5.4", status="failed", error="timeout", now=now)
            cooling_t, info_t = model_health.is_cooling_down(state, "codex", "gpt-5.4", now=now + 10)
            self.assertTrue(cooling_t)
            self.assertEqual(info_t["error"], "timeout")
            self.assertAlmostEqual(info_t["cooldown_remaining"], 110, delta=2)

            # refresh_catalog calls clear_unavailable_if_listed automatically.
            model_health.observe(state, "agy", "gemini-4-neon", status="failed", error="model_unavailable", now=time.time())
            fake_app = SimpleNamespace(
                spec=SimpleNamespace(name="agy"),
                backend=SimpleNamespace(refresh_model_catalog=lambda _ctx: {"gemini-4-neon": {"display_name": "Neon", "supported_reasoning_levels": []}}),
                models=SimpleNamespace(),
            )
            launch_models.refresh_catalog(fake_app, _ctx(state))
            cooling3, _ = model_health.is_cooling_down(state, "agy", "gemini-4-neon")
            self.assertFalse(cooling3)

    def test_c2_reset_at_forwarded_and_worker_timeout_records_health_and_outcome(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            ctx = _ctx(state, model="gemini-4-neon")
            now = time.time()
            reset_at = now + 900.0
            job = SimpleNamespace(
                job_id=7,
                message_id="m7",
                topic_id="t7",
                chat_id="c7",
                model="gemini-4-neon",
                result_backend="agy",
                session_id=None,
                session_dropped=False,
                cancel_event=threading.Event(),
                interrupted=False,
                native_session_claims=set(),
                verified_result_key="",
                tool_trace=SimpleNamespace(total=0),
                timeout=30,
            )
            result = RunResult(
                text="rate limited",
                session_id=None,
                is_error=True,
                public_reply=None,
                outcome=ExecutionOutcome("failed", "rate_limited", cleanup_confirmed=True, protection_confirmed=True),
                limit={"reset_at": reset_at},
            )
            turn = turn_settle.TurnResult()
            turn_settle._turn_facts(
                turn, result, ctx, job, session_id=None, runtime=SimpleNamespace(log=lambda *_: None), prefix="agy"
            )
            info = model_health.model_state(state, "agy", "gemini-4-neon", now=now + 1)
            self.assertEqual(info["health_state"], "cooldown")
            self.assertGreater(info["cooldown_remaining"], 800)

            # _turn_from_exception produces ExecutionOutcome("timed_out", "timeout") for TimeoutExpired.
            exc = subprocess.TimeoutExpired("agy", 30)
            fields = worker._turn_from_exception(exc, job, settling=False)
            self.assertEqual(fields["outcome"].status, "timed_out")
            self.assertEqual(fields["outcome"].error_code, "timeout")

            # auto_retry.plan retries zero-progress timeout once, skips when tool steps > 0.
            harness = SimpleNamespace(spec=SimpleNamespace(name="agy"), backend=agy_bridge.AntigravityBackend())
            t_timeout = SimpleNamespace(outcome=fields["outcome"], verified_delivery=None, limit=None)
            with mock.patch.object(auto_retry, "jitter", return_value=0.0):
                planned = auto_retry.plan(harness, ctx, job, t_timeout, now=now)
                self.assertIsNotNone(planned)
                self.assertEqual(planned.kind, auto_retry.TIMEOUT)
                job.tool_trace = SimpleNamespace(total=2)
                self.assertIsNone(auto_retry.plan(harness, ctx, job, t_timeout, now=now))

    def test_c4_digest_stability_view_and_card_line(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            now = time.time()
            jobs_dir = state / "jobs"
            jobs_dir.mkdir(parents=True, exist_ok=True)
            # 1) Normal done
            write_json(jobs_dir / "j1.json", {"kind": "chat", "status": "done", "updated_at": now - 100})
            # 2) Failed attempt superseded by retried_by (intermediate, excluded from logical turn count)
            write_json(jobs_dir / "j2.json", {"kind": "chat", "status": "failed", "retried_by": "j3", "updated_at": now - 90})
            # 3) Auto-healed retry that succeeded
            write_json(jobs_dir / "j3.json", {"kind": "chat", "status": "done", "auto_fault": 1, "updated_at": now - 80})
            # 4) Terminal failure
            write_json(jobs_dir / "j4.json", {"kind": "chat", "status": "failed", "updated_at": now - 70})
            # 5) Owner-cancelled (excluded)
            write_json(jobs_dir / "j5.json", {"kind": "chat", "status": "cancelled", "cancel_requested_by": "owner", "updated_at": now - 60})
            # 6) In-turn failover succeeded
            write_json(jobs_dir / "j6.json", {"kind": "chat", "status": "done", "in_turn_failovers": 1, "updated_at": now - 50})

            view = digest.stability_view(state, now)
            self.assertEqual(view["total"], 4)
            self.assertEqual(view["succeeded"], 3)
            self.assertEqual(view["failed"], 1)
            self.assertEqual(view["auto_healed"], 2)
            self.assertAlmostEqual(view["rate"], 75.0)

            lines = digest_cards.daily_lines({"stability": view})
            self.assertEqual(len(lines), 1)
            self.assertIn("75.0%", lines[0])
            self.assertIn("自动自愈 2 轮", lines[0])


if __name__ == "__main__":
    unittest.main()
