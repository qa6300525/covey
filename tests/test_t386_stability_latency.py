"""Focused regression tests for T386 stability hardening, latency reduction, and T387 live-state v1 contract."""
from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import queue
import socket
import socketserver
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import urllib.error

from covey.app import auto_retry, patrol_rules, stale
from covey.backends.agy import bridge as agy_bridge, home as agy_home, transcript as agy_transcript
from covey.backends.claude import events as claude_events, runtime as claude_runtime
from covey.backends.codex import rpc as codex_rpc, turn as codex_turn
from covey.core import device_link, devices, exec_targets, harness as core_harness, jobs, longtask, model_health
from covey.core.result import ExecutionOutcome


class AgyAuthTimeoutClassificationTests(unittest.TestCase):
    def test_auth_timeout_classified_as_server_fault_not_backend_wide_auth_error(self):
        # Explicit proxy/network timeout during auth handshake -> transient server_fault
        self.assertEqual(
            agy_bridge.error_code("error: authentication failed or timed out (i/o timeout via proxy)"),
            "server_fault",
        )
        self.assertFalse(agy_bridge.auth_failure("error: authentication failed or timed out (dial tcp i/o timeout)"))
        # Bare logged-out message keeps canonical authentication_error for multi-account switching & relogin prompt
        self.assertEqual(agy_bridge.error_code("authentication failed or timed out"), "authentication_error")
        self.assertEqual(agy_bridge.error_code("Error: authentication required. Run 'agy' to log in"), "authentication_error")
        self.assertTrue(agy_bridge.auth_failure("Error: authentication required. Run 'agy' to log in"))

    def test_transient_auth_error_after_recent_healthy_uses_short_120s_cooldown(self):
        with tempfile.TemporaryDirectory() as td:
            now = 1_700_000_000.0
            model_health.observe(td, "agy", "gemini-4-neon", status="responded", now=now - 60)
            row = model_health.observe(td, "agy", "gemini-4-neon", status="failed", error="authentication_error", now=now)
            self.assertAlmostEqual(row["cooldown_until"] - now, 120.0, places=1)
            # Second consecutive authentication_error escalates to full 1800s cooldown
            row2 = model_health.observe(td, "agy", "gemini-4-neon", status="failed", error="authentication_error", now=now + 130)
            self.assertAlmostEqual(row2["cooldown_until"] - (now + 130), 1800.0, places=1)

    def test_first_event_stall_threshold_triggers_before_any_step(self):
        rows = types.SimpleNamespace(kinds={}, result=None, under_way=False, last=10.0, quiet_until=0.0, process=None)
        watch = agy_bridge.StallWatch(mock.MagicMock(), rows, seconds=600.0, first_event=90.0)
        self.assertEqual(watch.threshold(), 90.0)
        self.assertFalse(watch.hung(95.0))
        self.assertTrue(watch.hung(101.0))
        rows.kinds[1] = "user_input"
        self.assertEqual(watch.threshold(), 600.0)
        self.assertFalse(watch.hung(101.0))


class ModelHealthWeeklyResetTests(unittest.TestCase):
    def test_weekly_reset_cooldown_honored_up_to_7_days(self):
        now = 1_700_000_000.0
        reset_at = now + 3 * 86400
        dur = model_health.cooldown_duration("rate_limited", reset_at=reset_at, now=now)
        self.assertAlmostEqual(dur, 3 * 86400, places=1)
        too_far = now + 10 * 86400
        self.assertEqual(model_health.cooldown_duration("rate_limited", reset_at=too_far, now=now), 300.0)


class ExecTargetProbeRetryTests(unittest.TestCase):
    def test_probe_online_retries_transient_timeout_then_succeeds(self):
        with tempfile.TemporaryDirectory() as td:
            key_file = Path(td) / "relay.key"
            key_file.write_text("fake-relay-key", encoding="utf-8")
            target = exec_targets.ExecTarget(
                name="mac", node="mac", workdir=Path(td),
                relay_url="https://relay.example.invalid/openapi",
                key_file=key_file, direct_relay="on",
            )
            exec_targets.invalidate_probe_cache(target)
            calls = {"n": 0}

            class _Resp:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self):
                    return json.dumps({"nodes": [{"node": "mac", "online": True}]}).encode("utf-8")

            def _fake_open(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise TimeoutError("The handshake operation timed out")
                return _Resp()

            opener = types.SimpleNamespace(open=_fake_open)
            with mock.patch("urllib.request.build_opener", return_value=opener):
                ok, err = exec_targets.probe_online(target, retry_delays=(0.0, 0.0))
            self.assertTrue(ok)
            self.assertEqual(err, "")
            self.assertEqual(calls["n"], 2)


class EarlyProcessExitAutoRetryTests(unittest.TestCase):
    def test_zero_progress_short_process_exit_schedules_fast_server_fault_retry(self):
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            now = 1_700_000_010.0
            job = types.SimpleNamespace(
                job_id=7289, message_id="lead-x", topic_id="topic-1",
                cancel_event=threading.Event(), timeout=0,
                tool_trace=types.SimpleNamespace(total=0),
                started_at=now - 7.0, fault_retry=0, rate_limit_retry=0, incomplete_retry=0,
            )
            turn = types.SimpleNamespace(
                outcome=ExecutionOutcome("failed", "process_exit"),
                verified_delivery=None, limit=None,
            )
            ctx = types.SimpleNamespace(state_dir=state_dir, options={})
            harness = types.SimpleNamespace(
                spec=types.SimpleNamespace(name="agy"),
                backend=mock.MagicMock(),
            )
            with mock.patch.dict(os.environ, {"COVEY_EARLY_EXIT_RETRY": "1"}, clear=False), \
                 mock.patch.object(auto_retry, "applies", return_value=True), \
                 mock.patch.object(auto_retry, "jitter", return_value=0.0), \
                 mock.patch.object(auto_retry, "find_job_record", return_value={}):
                planned = auto_retry.plan(harness, ctx, job, turn, now=now)
            self.assertIsNotNone(planned)
            self.assertEqual(planned.kind, auto_retry.SERVER_FAULT)
            # Disabled by default to preserve generic process_exit contract.
            with mock.patch.dict(os.environ, {"COVEY_EARLY_EXIT_RETRY": "0"}, clear=False), \
                 mock.patch.object(auto_retry, "applies", return_value=True), \
                 mock.patch.object(auto_retry, "find_job_record", return_value={}):
                self.assertIsNone(auto_retry.plan(harness, ctx, job, turn, now=now))
            self.assertEqual(planned.attempt, 1)
            self.assertAlmostEqual(planned.due_at, now + 5.0, places=2)


class PatrolAndOrphanReapTests(unittest.TestCase):
    def test_patrol_stuck_uses_last_activity_at_not_fresh_updated_at(self):
        now = 1_700_020_000.0
        rec = {
            "job_id": 7217, "topic_id": "t1", "status": "running",
            "updated_at": "2026-12-16T16:10:00Z",  # refreshed by heartbeat
            "last_activity_at": now - 4 * 3600,    # actually silent for 4 hours
        }
        seen = types.SimpleNamespace(
            now=now, chat="oc_1", off=set(),
            read=types.SimpleNamespace(jobs=[rec], questions=[]),
        )
        reader = types.SimpleNamespace(
            seen=seen,
            label=lambda t: ("T378", "Test"),
            project_of=lambda t: "",
        )
        with mock.patch.object(patrol_rules, "epoch_seconds", return_value=now - 10):
            found = patrol_rules.stuck(reader, {"stall_minutes": 180})
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].kind, "stuck")

    def test_interrupted_fields_clears_process_alive_and_command_since(self):
        fields = jobs.interrupted_fields({"status": "running", "process_alive": True, "command_since": 123}, "interrupted")
        self.assertIs(fields["process_alive"], False)
        self.assertIsNone(fields["command_since"])

    def test_reap_orphan_running_closes_dead_runner_only(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            jobs.upsert_job_record(
                state, "k-orphan",
                job_id=101, status="running", process_alive=True,
                updated_at="2020-01-01T00:00:00Z", created_at="2020-01-01T00:00:00Z",
            )
            jobs.upsert_job_record(
                state, "k-active",
                job_id=102, status="running", process_alive=True,
                updated_at="2020-01-01T00:00:00Z", created_at="2020-01-01T00:00:00Z",
            )
            reaped = stale.reap_orphan_running(
                state, active_keys={"k-active"}, min_age_seconds=60.0, now=time.time() + 300.0,
            )
            self.assertEqual(reaped, ["k-orphan"])
            rec = jobs.find_job_record(state, "k-orphan")
            self.assertEqual(rec["status"], "interrupted")
            self.assertIs(rec["process_alive"], False)
            self.assertIsNone(rec["command_since"])
            self.assertEqual(jobs.find_job_record(state, "k-active")["status"], "running")


class LiveStateContractTests(unittest.TestCase):
    def test_task_monitor_writes_t387_v1_live_state_and_enforces_redaction(self):
        with tempfile.TemporaryDirectory() as td:
            cp = Path(td) / "cp.json"
            live_path = Path(td) / "live-state.json"
            job = types.SimpleNamespace(
                job_id=42, message_id="main-42", topic_id="topic-42", model="gemini-4-neon",
                cancel_event=threading.Event(), tool_trace=types.SimpleNamespace(
                    steps=[], children={}, output_tokens=120, generation_seconds=3.0,
                    context_tokens=10000, context_window=100000, ttft_seconds=4.2,
                ),
                timings={"backend_started": 1000.0}, backend_retry={},
                process=None, native_question_active=False, waiting_for_user=False,
            )
            mon = longtask.TaskMonitor(
                job, cp, lambda *a: None, lambda **k: None, lambda *a: None,
                lambda *a: None, lambda: None,
                live_state_path=live_path, harness_name="agy", redacted=False,
            )
            mon.request()
            d1 = json.loads(live_path.read_text(encoding="utf-8"))
            self.assertEqual(d1["v"], 1)
            self.assertEqual(d1["stage"], "waiting_ttft")
            self.assertEqual(d1["harness"], "agy")
            self.assertEqual(d1["ttft_ms"], 4200.0)
            self.assertEqual(d1["tokens_per_sec"], 40.0)
            self.assertEqual(d1["context_pct"], 10.0)

            mon.reasoning(preview="checking proxy timeout", chars=22)
            d2 = json.loads(live_path.read_text(encoding="utf-8"))
            self.assertEqual(d2["stage"], "reasoning")
            self.assertGreater(d2["live_seq"], d1["live_seq"])
            self.assertEqual(d2["reasoning_preview"], "checking proxy timeout")

            mon.mark_settling()
            d3 = json.loads(live_path.read_text(encoding="utf-8"))
            self.assertEqual(d3["stage"], "settling")

            # Redacted mode must never leak reasoning_preview or chars
            live_red = Path(td) / "live-redacted.json"
            mon_r = longtask.TaskMonitor(
                job, cp, lambda *a: None, lambda **k: None, lambda *a: None,
                lambda *a: None, lambda: None,
                live_state_path=live_red, harness_name="agy", redacted=True,
            )
            mon_r.reasoning(preview="SECRET_THOUGHT", chars=99)
            dr = json.loads(live_red.read_text(encoding="utf-8"))
            self.assertTrue(dr["redacted"])
            self.assertEqual(dr["reasoning_preview"], "")
            self.assertEqual(dr["reasoning_chars"], 0)


class InlineTurnContextAndSkillsTrimTests(unittest.TestCase):
    def test_split_turn_inlines_when_enabled_and_preserves_system_rules(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "agy_session_id"
            ctx = types.SimpleNamespace(session_path=sp, topic_id="topic-canary")
            prompt = (
                "当前时间：2026-12-17 00:30\n\n"
                "用户最新的消息：\n帮我看下延迟\n\n"
                "怎么用这些记忆：谁说了算...\n标它总结的默认照做\n\n"
                "本任务检查点文件：/tmp/cp.json"
            )
            req = types.SimpleNamespace(
                context=ctx, instructions="SYSTEM_RULES", prompt=prompt, user_message="帮我看下延迟",
            )
            # Default off -> writes file
            with mock.patch.dict(os.environ, {"COVEY_INLINE_TURN_CONTEXT": "0"}, clear=False):
                sys_off, msg_off = core_harness.split_turn(req, "agy-turn.md")
            self.assertEqual(msg_off, "帮我看下延迟")
            self.assertTrue((Path(td) / "agy-turn.md").exists())
            (Path(td) / "agy-turn.md").unlink()

            # Canary enabled for topic-canary -> inlines & keeps exact same system rules
            with mock.patch.dict(os.environ, {
                "COVEY_INLINE_TURN_CONTEXT": "1",
                "COVEY_INLINE_TURN_CONTEXT_TOPICS": "topic-canary",
                "COVEY_INLINE_TURN_MAX_BYTES": "4096",
            }, clear=False):
                sys_on, msg_on = core_harness.split_turn(req, "agy-turn.md")
            self.assertEqual(sys_on, sys_off)  # Prompt cache prefix preserved byte-for-byte
            self.assertFalse((Path(td) / "agy-turn.md").exists())
            self.assertIn("无需再读 agy-turn.md", msg_on)
            self.assertIn("/tmp/cp.json", msg_on)
            self.assertNotIn("怎么用这些记忆", msg_on)

    def test_agy_home_trims_unity_and_media_skills_when_enabled(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_home = root / "home"
            skills = fake_home / ".agents" / "skills"
            for name in ("unity-cli", "urp-postprocessing", "jimeng-skill", "lark-doc", "argos"):
                (skills / name).mkdir(parents=True)
            (fake_home / ".gemini" / "antigravity-cli").mkdir(parents=True)
            work = root / "repo"
            work.mkdir()
            state = root / "state"
            state.mkdir()

            with mock.patch.dict(os.environ, {"COVEY_AGY_TRIM_SKILLS": "1"}, clear=False):
                with agy_home.PrivateHome(state, fake_home, None, {}, workdir=work) as p:
                    kept = {e.name for e in (p / ".agents" / "skills").iterdir()}
            self.assertIn("lark-doc", kept)
            self.assertIn("argos", kept)
            self.assertNotIn("unity-cli", kept)
            self.assertNotIn("urp-postprocessing", kept)
            self.assertNotIn("jimeng-skill", kept)


class BackendStreamingAndStallTests(unittest.TestCase):
    def test_claude_thinking_delta_emits_throttled_model_reasoning(self):
        emitted = []
        adapter = claude_events.ClaudeEventAdapter(lambda kind, data: emitted.append((kind, data)))
        adapter.stream_delta({"delta": {"type": "thinking_delta", "thinking": "step 1"}})
        adapter.stream_delta({"delta": {"type": "thinking_delta", "thinking": "step 2"}})
        self.assertEqual(len([e for e in emitted if e[0] == "model_reasoning"]), 1)

    def test_note_watch_faster_defaults_and_thinking_extract(self):
        self.assertEqual(agy_transcript.QUIET, 3.0)
        self.assertEqual(agy_transcript.LOOK, 1.5)
        self.assertEqual(
            agy_transcript.thinking_of({"type": "PLANNER_RESPONSE", "thinking": "  analyzing  "}),
            "analyzing",
        )


class EgressFailoverProxyTests(unittest.TestCase):
    def _load_module(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "egress_failover_proxy.py"
        spec = importlib.util.spec_from_file_location("egress_failover_proxy", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_circuit_breaker_failover_and_80gib_hard_cap(self):
        mod = self._load_module()
        with tempfile.TemporaryDirectory() as td:
            qfile = Path(td) / "quota.json"
            now = [100.0]
            quota = mod.BackupQuotaLedger(qfile, limit_gib=0.0001)  # ~107 KB for fast test
            ctrl = mod.FailoverController(
                "http://u:secretpass@127.0.0.1:33002",
                "http://u:backuppass@127.0.0.1:33003",
                quota=quota, fail_threshold=2, cooldown_seconds=30.0, clock=lambda: now[0],
            )
            self.assertEqual(ctrl.choose()[0], "primary")
            ctrl.record_primary_failure()
            self.assertEqual(ctrl.choose()[0], "primary")
            ctrl.record_primary_failure()
            self.assertEqual(ctrl.choose()[0], "backup")

            # Exceeding monthly hard cap immediately forces traffic back to primary
            self.assertFalse(quota.add(200_000))
            self.assertEqual(ctrl.choose()[0], "primary")
            snap = json.dumps(ctrl.status())
            self.assertNotIn("secretpass", snap)
            self.assertNotIn("backuppass", snap)
            self.assertTrue(ctrl.status()["quota"]["exhausted"])


if __name__ == "__main__":
    unittest.main()
