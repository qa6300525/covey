"""Feishu-free startup, logical owner identity, pure-web topic lifecycle, login approval, and service/health decoupling."""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO, make_context, make_job
from support.records import write_job, write_topic
from support.world import UnifiedCase

from covey.app.access import Access
from covey.app.health import bridge_snapshot
from covey.app.runtime import Runtime
from covey.app.turns import outbox
from covey.app.turns.turn_delivery import TurnDelivery
from covey.app.unified import UnifiedBridgeApp
from covey.app.web import web_launch
from covey.app.web.web_login import WebLogin
from covey.core import memory_words, owner_identity
from covey.core.backup import BACKUP_FILES
from covey.core.channel_ids import LOCAL_OWNER_ACTOR, WEB_OWNER_SPACE
from covey.app.channels.registry import ChannelRegistry
from covey.core.channels import ChannelStatus
from covey.core.jobs import find_job_record
from covey.core.state import read_json, write_json
from covey.service import doctor, doctor_words, down_notice, installer, manager, pairing, web_cli, web_selfhost


class OwnerIdentityScenariosTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir()

    def _runtime(self, feishu_enabled: bool = True, owner_open_id: str = ""):
        rt = Runtime(script_path=REPO / "bin/covey_bridge.py", log_sink=lambda _: None)
        rt.state_dir = self.state
        rt.owner_open_id = owner_open_id
        rt.feishu_enabled = feishu_enabled
        return rt

    def test_scenario_a_legacy_zero_migration(self):
        write_json(self.state / "bot-identity.json", {"owner": "ou_legacy_owner"})
        write_json(self.state / "owner-chat.json", {"owner": "ou_legacy_owner", "chat_id": "oc_legacy_dm"})
        ident = owner_identity.read_identity(self.state)
        self.assertEqual(ident.owner_id, "ou_legacy_owner")
        self.assertEqual(ident.primary_space, "oc_legacy_dm")
        self.assertEqual(ident.actors_for("feishu"), ("ou_legacy_owner",))
        self.assertEqual(ident.chat_for("feishu"), "oc_legacy_dm")
        self.assertFalse((self.state / "owner-identity.json").exists())
        self.assertEqual(memory_words.owner_chat(self.state), "oc_legacy_dm")

        rt = self._runtime(feishu_enabled=True, owner_open_id="ou_legacy_owner")
        access = Access(rt)
        self.assertEqual(access.owner_space(), "oc_legacy_dm")
        self.assertEqual(access.feishu_owner_chat(), "oc_legacy_dm")
        self.assertEqual(access.owner_chat(), "oc_legacy_dm")
        self.assertTrue(access.feishu_deliverable("oc_legacy_dm"))
        self.assertTrue(access.is_owner("ou_legacy_owner"))
        self.assertTrue(access.is_owner("feishu:ou_legacy_owner"))
        self.assertFalse(access.is_owner("ou_other"))

    def test_scenario_b_fresh_pure_web(self):
        ident = owner_identity.ensure_local_identity(self.state)
        self.assertEqual(ident.owner_id, LOCAL_OWNER_ACTOR)
        self.assertEqual(ident.primary_space, WEB_OWNER_SPACE)
        self.assertIn(LOCAL_OWNER_ACTOR, ident.all_actors())
        self.assertTrue((self.state / "owner-identity.json").is_file())
        self.assertEqual(memory_words.owner_chat(self.state), WEB_OWNER_SPACE)
        again = owner_identity.ensure_local_identity(self.state)
        self.assertEqual(again, ident)

        rt = self._runtime(feishu_enabled=False, owner_open_id=ident.owner_id)
        access = Access(rt)
        self.assertEqual(access.owner_space(), WEB_OWNER_SPACE)
        self.assertEqual(access.channel_owner_chat("web"), WEB_OWNER_SPACE)
        self.assertEqual(access.feishu_owner_chat(), "")
        self.assertEqual(access.owner_chat(), "")
        self.assertEqual(access.notify_chat(), "")
        self.assertFalse(access.feishu_deliverable(WEB_OWNER_SPACE))
        self.assertTrue(access.is_owner(LOCAL_OWNER_ACTOR))
        self.assertTrue(access.is_owner("web:" + LOCAL_OWNER_ACTOR))

    def test_scenario_c_legacy_feishu_disabled_preserves_space_and_blocks_feishu_send(self):
        write_json(self.state / "bot-identity.json", {"owner": "ou_legacy"})
        write_json(self.state / "owner-chat.json", {"owner": "ou_legacy", "chat_id": "oc_legacy"})
        ident = owner_identity.ensure_local_identity(self.state)
        self.assertEqual(ident.owner_id, "ou_legacy")
        self.assertEqual(ident.primary_space, "oc_legacy")
        self.assertEqual(ident.actors_for("feishu"), ("ou_legacy",))

        rt = self._runtime(feishu_enabled=False, owner_open_id="ou_legacy")
        access = Access(rt)
        self.assertEqual(access.owner_space(), "oc_legacy")
        self.assertEqual(access.feishu_owner_chat(), "")
        self.assertEqual(access.notify_chat(), "")
        self.assertFalse(access.feishu_deliverable("oc_legacy"))

    def test_scenario_d_pure_web_later_adds_feishu_keeps_primary_space(self):
        owner_identity.ensure_local_identity(self.state)
        updated = owner_identity.bind_channel_actor(self.state, "feishu", actor_id="ou_later", chat_id="oc_later")
        self.assertEqual(updated.primary_space, WEB_OWNER_SPACE)
        self.assertEqual(updated.owner_id, LOCAL_OWNER_ACTOR)
        self.assertEqual(updated.actors_for("feishu"), ("ou_later",))
        self.assertEqual(updated.chat_for("feishu"), "oc_later")

        rt = self._runtime(feishu_enabled=True, owner_open_id="ou_later")
        access = Access(rt)
        self.assertEqual(access.owner_space(), WEB_OWNER_SPACE)
        self.assertEqual(access.feishu_owner_chat(), "oc_later")
        self.assertEqual(access.owner_chat(), "oc_later")
        self.assertEqual(access.channel_owner_chat("web"), WEB_OWNER_SPACE)
        self.assertEqual(access.channel_owner_chat("feishu"), "oc_later")
        self.assertTrue(access.is_owner("ou_later"))
        self.assertTrue(access.is_owner("feishu:ou_later"))
        self.assertTrue(access.is_owner(LOCAL_OWNER_ACTOR))
        self.assertTrue(access.feishu_deliverable("oc_later"))
        self.assertFalse(access.feishu_deliverable(WEB_OWNER_SPACE))

    def test_owner_identity_in_backup_files(self):
        self.assertIn("owner-identity.json", BACKUP_FILES)


class BridgeFeishuFreeStartupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.work = self.root / "work"
        self.state = self.root / "state"
        self.work.mkdir()
        self.state.mkdir()

    def test_main_starts_and_shuts_down_cleanly_without_feishu_or_lark_cli(self):
        app = UnifiedBridgeApp(script_path=REPO / "bin/covey_bridge.py")
        args = app.build_parser().parse_args(["--workdir", str(self.work), "--state-dir", str(self.state)])
        entered = threading.Event()
        real_wait = app.runtime.shutdown.wait

        def wait_and_stop(timeout=None):
            entered.set()
            app.runtime.shutdown.set()
            return real_wait(timeout=0.01)

        started_workers = []

        def fake_supervised(rt, name, target, ctx):
            started_workers.append(name)
            return SimpleNamespace(is_alive=lambda: True, join=lambda timeout=None: None)

        with mock.patch("covey.app.unified.subprocess.run", side_effect=AssertionError("must not call subprocess")), \
                mock.patch("covey.feishu.sdk.warm_sdk", side_effect=AssertionError("must not warm feishu sdk")), \
                mock.patch("covey.app.launch_models.start_catalog_refresh"), \
                mock.patch("covey.app.launch.model_usage.start"), \
                mock.patch("covey.app.unified.supervised", side_effect=fake_supervised), \
                mock.patch("covey.service.boot.serve", return_value=None), \
                mock.patch.object(app.runtime.shutdown, "wait", side_effect=wait_and_stop):
            with mock.patch("sys.argv", ["covey_bridge.py", "--workdir", str(self.work), "--state-dir", str(self.state)]):
                rc = app.main()

        self.assertEqual(rc, 0)
        self.assertTrue(entered.is_set())
        self.assertFalse(app.runtime.feishu_enabled)
        self.assertIsNone(app.feishu_channel)
        self.assertEqual(app.runtime.owner_open_id, LOCAL_OWNER_ACTOR)
        self.assertEqual(app.runtime.connection_health, {"status": "none"})
        self.assertTrue((self.state / "owner-identity.json").is_file())
        self.assertEqual(app.runtime.access.owner_space(), WEB_OWNER_SPACE)
        # Verify worker_targets omitted Feishu-only threads while keeping core threads.
        for feishu_worker in ("cards", "menu", "connections", "app_setup", "welcome", "first_import",
                              "proxy", "owner_ledger", "topic_seen", "group_menu", "group_boards"):
            self.assertNotIn(feishu_worker, started_workers, feishu_worker)
        for core_worker in ("scheduler", "maintenance", "availability", "outbox", "policy"):
            self.assertIn(core_worker, started_workers, core_worker)
        # Health snapshot is ready without Feishu consumers.
        app.runtime.shutdown.clear()
        alive_thread = SimpleNamespace(is_alive=lambda: True)
        snap = bridge_snapshot(app.runtime, {"worker": alive_thread, "web_sync": alive_thread})
        self.assertEqual(snap["status"], "ready")
        self.assertEqual(snap["event_transport"], "none")
        self.assertEqual(snap["remote_connection"], {"status": "none"})
        # Clean up args reference
        self.assertFalse(args.profile)


class PureWebTopicAndDeliveryTest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.app.runtime.feishu_enabled = False
        self.app.runtime.profile = ""
        ident = owner_identity.ensure_local_identity(self.ctx.state_dir)
        self.app.runtime.owner_open_id = ident.owner_id
        self.chat = WEB_OWNER_SPACE

    def test_web_launch_opens_local_root_and_queues_without_feishu(self):
        self.app.messenger.send_card = mock.Mock(side_effect=AssertionError("must not call Feishu send_card"))
        self.app.messenger.send_message = mock.Mock(side_effect=AssertionError("must not call Feishu send_message"))
        with mock.patch("covey.app.submission.prestart_runner"), \
                mock.patch("covey.app.launch_models.available_models",
                           return_value={"codex:gpt-6-astra": {
                               "harness": "codex", "model": "gpt-6-astra", "label": "GPT", "work_modes": ["home"],
                               "levels": ["medium", "high"], "recommended": "high",
                           }}):
            receipt = web_launch.launch(
                self.app.butler_env,
                "op-web-1",
                self.chat,
                {"text": "帮我看下这个报错", "model": "codex:gpt-6-astra", "effort": "high", "work_mode": "home"},
            )
        self.assertIn("直接开工", receipt)
        record = read_json(web_launch.record_path(self.ctx.state_dir, "op-web-1"), {})
        self.assertEqual(record["root_message_id"], "web-op-web-1")
        self.assertEqual(record["chat_id"], self.chat)
        job = find_job_record(self.ctx.state_dir, "web-op-web-1")
        self.assertIsNotNone(job)
        self.assertEqual(job["chat_id"], self.chat)

    def test_turn_delivery_and_outbox_settle_pure_web_locally_without_feishu(self):
        topic_id = "w" * 32
        write_topic(self.ctx.state_dir, topic_id=topic_id, chat_id=self.chat, harness_id="codex", topic_number=1)
        history_path = self.ctx.state_dir / "topics" / topic_id / "history.jsonl"
        ctx = make_context(self.root, state_dir=self.ctx.state_dir, workdir=self.work, default_workdir=self.work,
                           history_path=history_path, topic_id=topic_id)
        job = make_job(job_id=7, message_id="web-turn-1", topic_id=topic_id, chat_id=self.chat,
                       user_text="纯网页提问", history_path=history_path)
        write_job(self.ctx.state_dir, "web-turn-1", topic_id=topic_id, chat_id=self.chat, job_id=7,
                  status="running", message_id="web-turn-1")

        cards = SimpleNamespace(
            render_stream_final=mock.Mock(return_value={"card": True}),
            send_card=mock.Mock(side_effect=AssertionError("must not touch Feishu cards")),
            finish_card=mock.Mock(side_effect=AssertionError("must not finish Feishu card")),
        )
        turn = SimpleNamespace(
            status="done", status_message="已完成", final_text="纯网页结论在这里", allow_resume=True,
            verified_delivery="saved", verified_outcome=SimpleNamespace(status="completed"), outcome=None,
        )

        def record_job_state(c, j, status, status_message, **kw):
            from covey.core.jobs import upsert_job_record
            upsert_job_record(c.state_dir, j.message_id, status=status, status_message=status_message, **kw)

        delivery = TurnDelivery(
            job, ctx, turn, prefix="结论", cards=cards, runtime=self.app.runtime,
            artifacts=SimpleNamespace(send=mock.Mock(side_effect=AssertionError("no feishu artifacts"))),
            questions=SimpleNamespace(deliver_checkpoint_questions=mock.Mock(return_value=True)),
            steering=SimpleNamespace(close_task_controls=mock.Mock()),
            record_job_state=record_job_state,
            send_text=mock.Mock(side_effect=AssertionError("must not call send_text")),
        )
        delivery.deliver(None)
        self.assertIn("纯网页结论在这里", history_path.read_text(encoding="utf-8"))
        saved = find_job_record(self.ctx.state_dir, "web-turn-1")
        self.assertTrue(saved["delivery_ok"])
        self.assertEqual(saved["outbox_state"], "delivered")

        # Simulate an orphaned pending pure-web record (and Scenario C oc_ chat with feishu disabled).
        for key, chat_id in (("web-orphan-1", self.chat), ("web-scen-c-1", "oc_old_feishu")):
            write_job(self.ctx.state_dir, key, topic_id=topic_id, chat_id=chat_id, job_id=9,
                      status="done", execution_status="done", message_id=key, delivery_ok=False,
                      outbox_version=1, outbox_state="pending", outbox_next_at=0.0,
                      verified_reply_authorized=True, verified_reply_state="authorized",
                      result_excerpt="遗留结果")
        ended_topics = []
        self.app.web_sync = SimpleNamespace(task_ended=lambda tid: ended_topics.append(tid))
        with mock.patch.object(self.app.apps["codex"].controls, "redeliver_verified_result",
                               side_effect=AssertionError("must not call Feishu")):
            outbox.tick(self.app, self.ctx)
        for key in ("web-orphan-1", "web-scen-c-1"):
            row = find_job_record(self.ctx.state_dir, key)
            self.assertTrue(row["delivery_ok"])
            self.assertEqual(row["outbox_state"], "delivered")
            self.assertEqual(int(row.get("outbox_attempts") or 0), 1)
        self.assertEqual(ended_topics, [topic_id, topic_id])


class WebLoginWithoutFeishuTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"
        self.state = self.data / "harness-local"
        self.state.mkdir(parents=True)
        (self.data / "web").mkdir(parents=True)
        key_file = self.data / "web" / "openapi.key"
        key_file.write_text("test-secret-key\n", encoding="utf-8")
        write_json(self.data / "web" / "web.json", {
            "base_url": "http://127.0.0.1:18650",
            "page_url": "http://127.0.0.1:18650/",
            "key_file": str(key_file),
        })

    def test_web_login_saves_pending_without_feishu_and_cli_approves_it(self):
        rt = Runtime(script_path=REPO / "bin/covey_bridge.py", log_sink=lambda _: None)
        rt.state_dir = self.state
        rt.feishu_enabled = False
        owner_identity.ensure_local_identity(self.state)
        messenger = SimpleNamespace(send_message=mock.Mock(side_effect=AssertionError("must not call Feishu")))
        voice = SimpleNamespace(reply=mock.Mock())
        login = WebLogin(rt, messenger, voice, lambda *a, **k: {"ok": True, "upserted": 1})
        now = time.time()
        msg = login.send(self.state, "", "", {
            "request_id": "a" * 32,
            "code": "ABCD1234",
            "browser": "Chrome",
            "os": "Linux",
            "ip": "127.0.0.1",
            "at": now,
        })
        self.assertIn("covey web approve ABCD1234", msg)
        pending = web_selfhost.pending_logins(self.state, now=now + 1)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["code"], "ABCD1234")

        with mock.patch("covey.service.web_selfhost._openapi_request", return_value={"ok": True, "upserted": 1}) as req:
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = web_cli.main(["--data-root", str(self.data), "--state-dir", str(self.state),
                                   "--json", "approve", "abcd1234"])
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["decision"], "approved")
        req.assert_called_once()
        self.assertEqual(web_selfhost.pending_logins(self.state, now=now + 2), [])

    def test_pair_login_link_one_time_and_expiry(self):
        t0 = 1_700_000_000.0
        out = io.StringIO()
        with mock.patch("covey.service.pairing.time.time", return_value=t0), mock.patch("sys.stdout", out):
            rc = web_cli.main(["--data-root", str(self.data), "--state-dir", str(self.state), "--json", "login-link"])
        self.assertEqual(rc, 0)
        info = json.loads(out.getvalue())
        self.assertTrue(info["url"].startswith("http://127.0.0.1:18650/pair?token="))
        token = info["url"].split("token=", 1)[1]
        self.assertFalse(pairing.verify_web_pair(self.state, "wrong-token", now=t0 + 10))
        self.assertFalse(pairing.verify_web_pair(self.state, token, now=t0 + pairing.WEB_PAIR_TTL + 1))
        self.assertTrue(pairing.verify_web_pair(self.state, token, now=t0 + 10))
        # One-time token cannot be replayed.
        self.assertFalse(pairing.verify_web_pair(self.state, token, now=t0 + 11))

    def test_public_lines_web_only_words(self):
        lines = web_selfhost.public_lines({
            "public": {"bind": "0.0.0.0", "port": 18443, "names": ["example.com"], "tls": "self-signed"},
            "open_ports": [18443],
            "fingerprint": "AA:BB",
        }, feishu_enabled=False)
        text = "\n".join(lines)
        self.assertIn("covey web approve", text)
        self.assertIn("covey web login-link", text)
        self.assertNotIn("用飞书确认登录", text)


class InstallServiceHealthDoctorDownNoticeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_bootstrap_script_rejects_half_feishu_args_and_missing_workdir(self):
        script = str(REPO / "scripts" / "bootstrap_harness_bridge.sh")
        work = self.root / "work"
        work.mkdir()
        r1 = subprocess.run(["bash", script], capture_output=True, text=True, timeout=15)
        self.assertEqual(r1.returncode, 2)
        r2 = subprocess.run(["bash", script, "--workdir", str(work), "--profile", "p1"],
                            capture_output=True, text=True, timeout=15)
        self.assertEqual(r2.returncode, 2)
        r3 = subprocess.run(["bash", script, "--workdir", str(work), "--app-id", "cli_a"],
                            capture_output=True, text=True, timeout=15)
        self.assertEqual(r3.returncode, 2)

    def test_manager_register_allows_multiple_empty_profile_services(self):
        srv_root = self.root / "services"
        work = self.root / "work"
        work.mkdir()
        s1, s2 = self.root / "state-a", self.root / "state-b"
        s1.mkdir()
        s2.mkdir()
        m1 = manager.register(srv_root, s1, ["/usr/bin/python3", "-V"], workdir=work, profile="")
        m2 = manager.register(srv_root, s2, ["/usr/bin/python3", "-V"], workdir=work, profile="")
        self.assertNotEqual(m1["id"], m2["id"])
        # Non-empty duplicate profile is still rejected.
        s3, s4 = self.root / "state-c", self.root / "state-d"
        s3.mkdir()
        s4.mkdir()
        manager.register(srv_root, s3, ["/usr/bin/python3", "-V"], workdir=work, profile="bot-a")
        with self.assertRaises(ValueError):
            manager.register(srv_root, s4, ["/usr/bin/python3", "-V"], workdir=work, profile="bot-a")

    def test_installer_no_feishu_skips_lark_and_prints_pair_instructions(self):
        data = self.root / "data"
        work = self.root / "home"
        args = installer.parser().parse_args([
            "--no-feishu", "--instance-id", "dev1", "--non-interactive", "--no-import",
            "--data-home", str(data), "--workdir", str(work),
        ])
        said = []
        ran = []
        inst = installer.Installer(
            args,
            env={"PATH": "/usr/bin:/bin", "HOME": str(self.root)},
            say=said.append,
            interactive=False,
            probe=lambda name, env, **kw: SimpleNamespace(ok=(name == "codex"), kind="ok", detail=""),
            feishu_sdk=mock.Mock(side_effect=AssertionError("must not install feishu sdk")),
        )
        inst.which = lambda name: "/usr/bin/" + name if name in ("codex", "python3") else None
        inst.precompile = lambda: None
        inst.service_up = lambda: True

        def fake_run_logged(name, argv, **kw):
            ran.append((name, argv))
            if name == "service-install":
                inst.log(name).write_text('{"mode": "manager", "autostart": false}\n', encoding="utf-8")
            return 0, ""

        inst.run_logged = fake_run_logged
        inst.registered_environment = lambda app_id="": {"COVEY_WEB_SELFHOST_DIR": "/fake/dist-selfhost"}
        rc = inst.run()
        self.assertEqual(rc, 0)
        self.assertEqual(inst.service_state(), data / "harness-dev1")
        boot_argv = next(argv for name, argv in ran if name == "bootstrap")
        self.assertIn("--instance-id", boot_argv)
        self.assertIn("dev1", boot_argv)
        self.assertNotIn("--profile", boot_argv)
        self.assertNotIn("--app-id", boot_argv)
        joined = "\n".join(said)
        self.assertIn("跳过 lark-cli", joined)
        self.assertIn("/pair?token=", joined)
        self.assertIn("covey web approve <4位对照码>", joined)
        self.assertNotIn("8位对照码", joined)
        self.assertNotIn("去飞书私聊", joined)

    def test_health_doctor_and_down_notice_in_web_only_mode(self):
        srv_root = self.root / "srv"
        state = self.root / "harness-local"
        work = self.root / "work"
        state.mkdir()
        work.mkdir()
        rt = Runtime(script_path=REPO / "bin/covey_bridge.py", log_sink=lambda _: None)
        rt.state_dir = state
        rt.feishu_enabled = False
        rt.channels = ChannelRegistry()
        alive = SimpleNamespace(is_alive=lambda: True)
        snap = bridge_snapshot(rt, {"worker": alive, "web_sync": alive})
        self.assertEqual(snap["status"], "ready")
        self.assertEqual(snap["event_transport"], "none")
        self.assertFalse(down_notice.offline(snap))

        # A degraded registered channel turns bridge_snapshot degraded.
        bad_channel = SimpleNamespace(
            channel_id="wechat",
            status=lambda: ChannelStatus(channel_id="wechat", state="error", detail="expired", error_code="AUTH"),
        )
        rt.channels.register(bad_channel)
        bad_snap = bridge_snapshot(rt, {"worker": alive})
        self.assertEqual(bad_snap["status"], "degraded")
        self.assertFalse(bad_snap["channels"]["wechat"]["ready"])
        self.assertEqual(bad_snap["channels"]["wechat"]["error_code"], "AUTH")

        # Doctor diagnoses web-only service as ready without calling lark-cli event_report.
        manifest = manager.register(srv_root, state, ["/usr/bin/python3", "-V"], workdir=work, profile="")
        proc_id = {"pid": 12345, "start_ticks": 1}
        write_json(srv_root / "status" / f"{manifest['id']}.json", {
            "status": "running", "generation": manifest["generation"], "process": proc_id,
        })
        snap_owned = {**snap, "process": proc_id}
        with mock.patch("covey.service.doctor.manager_health", return_value={"process": proc_id, "lag": 0.1}), \
                mock.patch("covey.service.doctor.is_owned", return_value=True), \
                mock.patch("covey.service.doctor.query", return_value=snap_owned), \
                mock.patch("covey.service.doctor.boot_report", return_value={"status": "ready", "mode": "manager", "autostart": False}), \
                mock.patch("covey.service.doctor.event_report", side_effect=AssertionError("must not call lark-cli")):
            report = doctor.diagnose(srv_root, check_events=True)
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["services"][0]["events"]["scope"], "web_only")
        self.assertEqual(report["services"][0]["todo"], [])
        summary = "\n".join(doctor_words.lines(report, states={manifest["id"]: str(state)}))
        self.assertIn("纯网页模式运行中", summary)
        self.assertNotIn("收消息和卡片点击都连着", summary)

        # DownNotice records local banner and never calls lark-cli when profile is empty.
        logs = []
        now = [10000.0]
        notice = down_notice.DownNotice(srv_root, logs.append, lambda m: {}, clock=lambda: now[0])
        with mock.patch("covey.service.down_notice.subprocess.run", side_effect=AssertionError("must not call lark-cli")):
            notice.check(manifest, {"status": "backoff", "failures": 3}, alive=False)
            saved = notice.load(manifest["id"])
            self.assertEqual(saved["told"]["mode"], "local")
            self.assertIn("banner", saved)
            self.assertTrue(any("recorded local notice" in line for line in logs))
            notice.check(manifest, {"status": "running", "health": snap_owned}, alive=True)
            now[0] += down_notice.BACK_AFTER + 1
            notice.check(manifest, {"status": "running", "health": snap_owned}, alive=True)
            cleared = notice.load(manifest["id"])
            self.assertNotIn("told", cleared)
            self.assertNotIn("banner", cleared)
            self.assertTrue(any("cleared local notice" in line for line in logs))

    def test_web_settings_snapshot_exposes_feishu_enabled_flag(self):
        from covey.app.web.web_settings import WebSettings

        rt_off = Runtime(script_path=REPO / "bin/covey_bridge.py", log_sink=lambda _: None)
        rt_off.state_dir = self.root / "state-web-only"
        rt_off.state_dir.mkdir(parents=True)
        rt_off.feishu_enabled = False
        env = SimpleNamespace(
            runtime=rt_off,
            state_dir=rt_off.state_dir,
            topics=SimpleNamespace(default=""),
            apps={},
            settings=SimpleNamespace(rules=None, proxy=None, nodes=None, workspaces=None),
        )
        ws = WebSettings(env)
        ws.context = lambda: SimpleNamespace(state_dir=rt_off.state_dir, default_workdir="", profile="")
        ws.part_sources = lambda ctx: {}
        ws.choices = lambda ctx: {}
        ws.config = lambda *a, **k: {}
        ws.repos = lambda *a, **k: {}
        ws.nodes = lambda *a, **k: {}
        ws.workspaces = lambda *a, **k: {}
        ws.home = lambda *a, **k: {}
        ws.about = lambda *a, **k: {}
        with mock.patch("covey.app.web.web_launch.catalog", return_value={}):
            snap_off = ws.snapshot("")
            self.assertIs(snap_off["feishu_enabled"], False)
            rt_off.feishu_enabled = True
            snap_on = ws.snapshot("")
            self.assertIs(snap_on["feishu_enabled"], True)


if __name__ == "__main__":
    unittest.main()
