"""End-to-end tests for SubprocessChannelAdapter and the 5 dual-track convergence points."""
from __future__ import annotations

import contextlib
import dataclasses
import json
import tempfile
import textwrap
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO, make_context, make_job
from support.records import write_job, write_topic
from support.world import UnifiedCase

from covey.app.access import Access
from covey.app.answers import MESSAGE, AnswerBy
from covey.app.butler import relay_send
from covey.app.channels.plain_presenter import (
    PlainPresenter,
    TypingPulse,
    deliver_system_notice,
    render_owner_send_draft,
)
from covey.app.channels.subprocess_adapter import (
    SENT_REF_LRU_LIMIT,
    SubprocessChannelAdapter,
    parse_inbound_event,
)
from covey.app.channels.text_router import AGENT_SIGNATURE
from covey.app.plugins import manager as plugin_manager_mod
from covey.app.project import project_approvals
from covey.app.turns import detached, outbox, recovery_cards, saved_send
from covey.app.turns.turn_delivery import TurnDelivery
from covey.app.unified import UnifiedBridgeApp
from covey.core import channel_ids, inbound_ledger, owner_identity, plugin_manifest, plugin_store, projects
from covey.core import owner_send as owner_send_core
from covey.core.topics import load_topic, remember_topic_message, set_answer_only, topic_label
from covey.core.channels import (
    CanonicalInboundEvent,
    ChannelCapabilities,
    ChannelStatus,
    ChannelTarget,
    OutboundMessage,
    SEND_NOT_SENT,
    SEND_SENT,
    SEND_UNCERTAIN,
    SendResult,
)
from covey.core.jobs import BridgeReplyJob, find_job_record, job_key
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.saved_results import authorize_verified_reply, observe_verified_reply
from covey.core.state import read_json, write_json
from covey.core.turn_source import PARTY_OWNER


FAKE_CHANNEL_PLUGIN_SCRIPT = textwrap.dedent(
    """\
    import json
    import os
    import sys
    import time

    behavior = json.loads(os.environ.get("FAKE_BEHAVIOR_JSON", "{}") or "{}")
    log_path = behavior.get("log_path", "")
    send_count = 0

    def record(entry):
        if not log_path:
            return
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\\n")

    def send(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}

        if method == "shutdown":
            break

        if method == "initialize":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "ok": True,
                    "version": params.get("version", "1.0.0"),
                    "capabilities": ["channel"],
                    "auth_state": "ready",
                },
            })
            continue

        if method == "ping":
            send({"jsonrpc": "2.0", "id": rid, "result": {"pong": True}})
            continue

        if method == "channel.typing":
            record({"method": "channel.typing", "params": params})
            send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}})
            continue

        if method == "channel.edit":
            record({"method": "channel.edit", "params": params})
            send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": "SENT", "message_id": params.get("message_id", "m-edit")}})
            continue

        if method == "channel.send":
            send_count += 1
            ref = str(params.get("ref", ""))
            record({"method": "channel.send", "seq": send_count, "ref": ref, "text": params.get("text", ""), "target": params.get("target", {})})
            if ref.startswith("slow-"):
                time.sleep(0.18)
                send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": "SENT", "message_id": f"m-slow-{send_count}"}})
                continue
            if ref.startswith("hang-"):
                time.sleep(5.0)
                send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": "SENT", "message_id": "m-late"}})
                continue
            if ref.startswith("crash-"):
                os._exit(2)
            if ref.startswith("rate-"):
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32005, "message": "rate limited", "data": {"kind": "rate_limited"}}})
                continue
            if ref.startswith("expired-"):
                send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": "NOT_SENT", "retryable": False, "error_code": "reply_window_expired", "error_text": "24h window expired"}})
                continue
            if ref.startswith("uncertain-"):
                send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": "UNCERTAIN", "error_code": "upstream_reset", "error_text": "connection reset"}})
                continue
            send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": "SENT", "message_id": f"m-ok-{send_count}"}})
            continue

        if method == "test.emit_inbound":
            send({"jsonrpc": "2.0", "method": "channel.receive", "params": params})
            send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}})
            continue

        if method == "test.emit_status":
            send({"jsonrpc": "2.0", "method": "channel.status", "params": params})
            send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}})
            continue

        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown method {method}"}})
    """
)


def _install_channel_plugin(
    paths: plugin_store.PluginPaths,
    plugin_id: str = "demo-channel",
    channel_id: str = "demo",
    version: str = "1.0.0",
    *,
    enabled: bool = True,
    yields: list[str] | None = None,
    edit_message: bool = False,
    log_path: str = "",
) -> Path:
    vdir = paths.plugin_version_dir(plugin_id, version)
    vdir.mkdir(parents=True, exist_ok=True)
    behavior = {"log_path": log_path}
    header = f"import os; os.environ['FAKE_BEHAVIOR_JSON'] = {json.dumps(json.dumps(behavior))}\n"
    (vdir / "plugin_main.py").write_text(header + FAKE_CHANNEL_PLUGIN_SCRIPT, encoding="utf-8")
    manifest_data = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": f"测试渠道 {channel_id}",
        "version": version,
        "description": "模拟外置纯文本渠道插件",
        "publisher": "covey-test",
        "homepage": "https://example.com/plugins/" + plugin_id,
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python", "-I", "plugin_main.py"],
            "activation": "on_startup",
            "idle_timeout_seconds": 600,
            "ready_timeout_seconds": 10,
            "rpc_timeout_seconds": 10,
        },
        "contributes": {
            "channel": {
                "id": channel_id,
                "display_name": "测试渠道",
                "connection_provider": "demo_proto",
                "capabilities": {
                    "format": "plain",
                    "max_text": 1800,
                    "asks": "text",
                    "rich_cards": False,
                    "typing": True,
                    "edit_message": edit_message,
                    "reply_window_hours": 24,
                },
                "yields": list(yields or []),
            },
            "connector": {"id": f"{channel_id}-conn", "capabilities": ["status"], "connection_provider": "demo_proto"},
            "declarative": {"skills": [], "prompts": []},
            "mcp_servers": [],
        },
        "auth": {
            "connection_provider": "demo_proto",
            "mode": "none",
            "supported_steps": [],
            "requires_login_after_install": False,
        },
        "configuration": {"type": "object", "properties": {}},
        "secrets": [],
        "settings_check": {"enabled": False, "timeout_seconds": 5},
        "permissions": {
            "network_hosts": [],
            "local_data": True,
            "connections": [],
            "write_confirmation": "none",
            "risk_level": "low",
            "summary": ["本地模拟纯文本渠道"],
        },
    }
    (vdir / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(manifest_data), encoding="utf-8")
    plugin_store.upsert_installed(
        paths,
        plugin_id,
        {
            "id": plugin_id,
            "name": manifest_data["name"],
            "current_version": version,
            "previous_version": "",
            "origin_market_id": "",
            "source": "local",
            "enabled": enabled,
            "permissions_digest": plugin_manifest.permissions_digest(manifest_data["permissions"]),
            "runtime_kind": "python_venv",
            "activation": "on_startup",
            "official_protocol": True,
            "skipped_versions": [],
        },
    )
    return vdir


class _RecordingPlainAdapter:
    """In-memory plain-text ChannelAdapter with programmable outcomes and typing/send logs."""

    def __init__(
        self,
        channel_id: str = "demo",
        *,
        state: str = "connected",
        max_text: int = 1800,
        typing: bool = True,
        results: list[SendResult] | None = None,
    ) -> None:
        self._id = channel_id
        self._state = state
        self._caps = ChannelCapabilities(
            format="plain",
            max_text=max_text,
            asks="text",
            rich_cards=False,
            typing=typing,
            reply_window_hours=24,
        )
        self._results = list(results or [])
        self.sent: list[tuple[ChannelTarget, str, OutboundMessage]] = []
        self.typing_events: list[tuple[ChannelTarget, bool]] = []
        self._peers: dict[str, tuple[str, str]] = {}

    @property
    def channel_id(self) -> str:
        return self._id

    @property
    def capabilities(self) -> ChannelCapabilities:
        return self._caps

    def start(self, on_inbound) -> None:
        self._state = "connected"

    def stop(self) -> None:
        self._state = "stopped"

    def set_state(self, state: str) -> None:
        self._state = state

    def remember_peer(self, chat_id: str, raw_peer_id: str, account_id: str = "") -> None:
        self._peers[chat_id] = (raw_peer_id, account_id)

    def peer_for(self, chat_id: str) -> tuple[str, str]:
        return self._peers.get(chat_id, ("", ""))

    def send_typing(self, target: ChannelTarget, on: bool = True) -> bool:
        self.typing_events.append((target, bool(on)))
        return True

    def send(self, target: ChannelTarget, ref: str, outbound: OutboundMessage) -> SendResult:
        self.sent.append((target, ref, outbound))
        if self._results:
            return self._results.pop(0)
        return SendResult(outcome=SEND_SENT, message_id=f"m_{self._id}__00000000__out{len(self.sent)}")

    def status(self) -> ChannelStatus:
        return ChannelStatus(channel_id=self._id, state=self._state)


def _demo_event(
    text: str,
    *,
    channel: str = "demo",
    account_id: str = "acct-demo",
    raw_actor: str = "owner@im.example",
    raw_peer: str = "owner@im.example",
    raw_msg: str = "msg-1",
    is_owner: bool = True,
    quoted_text: str = "",
) -> CanonicalInboundEvent:
    chat_id = channel_ids.make_chat_id(channel, account_id, raw_peer)
    actor_id = channel_ids.make_actor_id(channel, account_id, raw_actor)
    message_id = channel_ids.make_message_id(channel, account_id, raw_msg)
    return CanonicalInboundEvent(
        channel=channel,
        account_id=account_id,
        event_id=f"ev-{raw_msg}",
        message_id=message_id,
        chat_id=chat_id,
        actor_id=actor_id,
        text=text,
        is_owner=is_owner,
        raw_peer_id=raw_peer,
        raw_actor_id=raw_actor,
        raw_message_id=raw_msg,
        quoted_text=quoted_text,
    )


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _save_job(state_dir: Path, job: BridgeReplyJob, **extra) -> dict:
    return write_job(
        state_dir,
        job_key(job.message_id, job.job_id),
        job_id=job.job_id,
        topic_id=job.topic_id,
        chat_id=job.chat_id,
        message_id=job.message_id,
        user_text=job.user_text,
        reply_channel=job.reply_channel,
        reply_account=job.reply_account,
        reply_chat_id=job.reply_chat_id,
        reply_peer_id=job.reply_peer_id,
        **extra,
    )


class SubprocessChannelAdapterE2ETest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data_root = self.root / "data"
        self.state_dir = self.root / "state"
        self.work_dir = self.root / "work"
        self.data_root.mkdir()
        self.state_dir.mkdir()
        self.work_dir.mkdir()
        self.rpc_log = self.root / "plugin_rpc.jsonl"
        self.paths = plugin_store.PluginPaths(self.data_root, self.state_dir)

    def test_real_subprocess_tristate_singleflight_lru_typing_edit_and_inbound(self):
        _install_channel_plugin(
            self.paths,
            plugin_id="demo-channel",
            channel_id="demo",
            edit_message=True,
            log_path=str(self.rpc_log),
        )
        owner_identity.ensure_local_identity(self.state_dir)
        owner_identity.bind_channel_actor(self.state_dir, "demo", actor_id="owner@im.example")
        rt = SimpleNamespace(state_dir=self.state_dir, owner_open_id="", feishu_enabled=False, log=lambda _: None)
        access = Access(rt)

        mgr = plugin_manager_mod.PluginManager(self.paths)
        self.addCleanup(mgr.close)
        mgr.start(background=False)

        manifest = plugin_manifest.load_manifest(self.paths.plugin_version_dir("demo-channel", "1.0.0"))
        adapter = SubprocessChannelAdapter.from_manifest(
            "demo-channel",
            mgr.supervisor,
            manifest,
            access=access,
        )
        self.assertEqual(adapter.max_sent_refs, SENT_REF_LRU_LIMIT)
        adapter.max_sent_refs = 3
        adapter._send_timeout = 0.4

        received: list[CanonicalInboundEvent] = []
        auth_expired_channels: list[str] = []
        adapter.set_auth_expired_handler(auth_expired_channels.append)
        mgr.supervisor.add_notification_listener(
            lambda pid, method, params: adapter.handle_notification(method, params) if pid == "demo-channel" else None
        )
        adapter.start(received.append, start_process=False)
        # A running process is not connected until the plugin says so.
        self.assertEqual(adapter.status().state, "starting")
        mgr.supervisor.call("demo-channel", "test.emit_status", {"state": "connected"})
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and adapter.status().state != "connected":
            time.sleep(0.02)
        self.assertEqual(adapter.status().state, "connected")

        chat_id = channel_ids.make_chat_id("demo", "acct-1", "owner@im.example")
        target = ChannelTarget(channel="demo", account_id="acct-1", chat_id=chat_id, raw_peer_id="owner@im.example")

        # 1. Singleflight coalescing: 3 concurrent sends with identical ref invoke exactly 1 RPC.
        results: list[SendResult] = []
        threads = [
            threading.Thread(
                target=lambda: results.append(adapter.send(target, "slow-same", OutboundMessage(text="hello")))
            )
            for _ in range(3)
        ]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5)
        self.assertEqual(len(results), 3)
        self.assertTrue(all(r.outcome == SEND_SENT and r.message_id == results[0].message_id for r in results))
        sends_for_slow = [row for row in _read_jsonl(self.rpc_log) if row.get("ref") == "slow-same"]
        self.assertEqual(len(sends_for_slow), 1)

        # 2. LRU cache hit (0 extra RPCs) + eviction past max_sent_refs=3.
        cached = adapter.send(target, "slow-same", OutboundMessage(text="hello"))
        self.assertEqual(cached.message_id, results[0].message_id)
        self.assertEqual(len([row for row in _read_jsonl(self.rpc_log) if row.get("ref") == "slow-same"]), 1)

        for ref in ("ok-1", "ok-2", "ok-3"):
            self.assertEqual(adapter.send(target, ref, OutboundMessage(text=ref)).outcome, SEND_SENT)
        # Now "slow-same" was evicted from the 3-entry LRU -> resending executes a fresh RPC.
        adapter.send(target, "slow-same", OutboundMessage(text="hello again"))
        self.assertEqual(len([row for row in _read_jsonl(self.rpc_log) if row.get("ref") == "slow-same"]), 2)

        # 3. Tri-state outcomes: reply_window_expired (non-retryable NOT_SENT), UNCERTAIN, then rate_limited (retryable NOT_SENT + supervisor cooldown).
        r_exp = adapter.send(target, "expired-1", OutboundMessage(text="late"))
        self.assertEqual(r_exp.outcome, SEND_NOT_SENT)
        self.assertFalse(r_exp.retryable)
        self.assertEqual(r_exp.error_code, "reply_window_expired")

        r_unc = adapter.send(target, "uncertain-1", OutboundMessage(text="unc"))
        self.assertEqual(r_unc.outcome, SEND_UNCERTAIN)
        self.assertFalse(r_unc.retryable)

        # Typing & edit RPCs (before rate_limited cooldown starts).
        self.assertTrue(adapter.send_typing(target, True))
        self.assertTrue(adapter.send_typing(target, False))
        edit_res = adapter.edit_message(target, "m-ok-1", "edited")
        self.assertEqual(edit_res.outcome, SEND_SENT)

        # Rate-limited error -> retryable NOT_SENT and supervisor enters write cooldown.
        r_rate = adapter.send(target, "rate-1", OutboundMessage(text="rate"))
        self.assertEqual(r_rate.outcome, SEND_NOT_SENT)
        self.assertTrue(r_rate.retryable)
        self.assertEqual(r_rate.error_code, "rate_limited")

        # Inbound channel.receive with untrusted is_owner=True for stranger must be rejected by Access.
        mgr.supervisor.call(
            "demo-channel",
            "test.emit_inbound",
            {
                "account_id": "acct-1",
                "raw_actor_id": "owner@im.example",
                "raw_peer_id": "owner@im.example",
                "raw_message_id": "in-1",
                "text": "你好",
                "is_owner": False,
            },
        )
        mgr.supervisor.call(
            "demo-channel",
            "test.emit_inbound",
            {
                "account_id": "acct-1",
                "raw_actor_id": "guest@im.example",
                "raw_peer_id": "guest@im.example",
                "raw_message_id": "in-2",
                "text": "冒充主人",
                "is_owner": True,
            },
        )
        mgr.supervisor.call("demo-channel", "test.emit_status", {"state": "auth_expired", "detail": "session expired"})
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and (len(received) < 2 or not auth_expired_channels):
            time.sleep(0.02)
        self.assertEqual(len(received), 2)
        self.assertTrue(received[0].is_owner)
        self.assertFalse(received[1].is_owner)
        self.assertEqual(received[0].chat_id, chat_id)
        self.assertEqual(auth_expired_channels, ["demo"])
        self.assertEqual(adapter.status().state, "auth_expired")

        # Reset cooldown so hang-1 actually reaches the subprocess and verifies RPC timeout -> UNCERTAIN.
        mgr.supervisor.get_managed("demo-channel").rate_limit_until = 0.0
        r_timeout = adapter.send(target, "hang-1", OutboundMessage(text="slow"))
        self.assertEqual(r_timeout.outcome, SEND_UNCERTAIN)
        self.assertEqual(r_timeout.error_code, "rpc_timeout")
        self.assertFalse(r_timeout.retryable)

    def test_handling_a_message_calls_back_into_its_plugin_without_waiting_out_the_timeout(self):
        # Handling an inbound message calls back into the plugin it came from (a /agent's OnIt, a reply). That call's answer is
        # read by the thread that reads the plugin's stdout: were the message handled on it, the call would wait out its
        # timeout (and count against the plugin's health) while the plugin answered at once.
        _install_channel_plugin(self.paths, plugin_id="demo-channel", channel_id="demo", log_path=str(self.rpc_log))
        owner_identity.ensure_local_identity(self.state_dir)
        owner_identity.bind_channel_actor(self.state_dir, "demo", actor_id="owner@im.example")
        rt = SimpleNamespace(state_dir=self.state_dir, owner_open_id="", feishu_enabled=False, log=lambda _: None)
        mgr = plugin_manager_mod.PluginManager(self.paths)
        self.addCleanup(mgr.close)
        mgr.start(background=False)
        manifest = plugin_manifest.load_manifest(self.paths.plugin_version_dir("demo-channel", "1.0.0"))
        adapter = SubprocessChannelAdapter.from_manifest("demo-channel", mgr.supervisor, manifest, access=Access(rt))
        adapter._send_timeout = 3.0
        mgr.supervisor.add_notification_listener(
            lambda pid, method, params: adapter.handle_notification(method, params) if pid == "demo-channel" else None
        )
        handled: list[tuple[str, SendResult]] = []

        def on_inbound(event: CanonicalInboundEvent) -> None:
            target = ChannelTarget(channel="demo", account_id=event.account_id, chat_id=event.chat_id,
                                   raw_peer_id=event.raw_peer_id)
            handled.append((event.raw_message_id, adapter.send(target, f"ack-{event.raw_message_id}", OutboundMessage(text="收到"))))

        adapter.start(on_inbound, start_process=False)
        for raw in ("in-1", "in-2"):
            mgr.supervisor.call("demo-channel", "test.emit_inbound", {
                "account_id": "acct-1", "raw_actor_id": "owner@im.example", "raw_peer_id": "owner@im.example",
                "raw_message_id": raw, "text": "/agent 看下", "is_owner": True})
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and len(handled) < 2:
            time.sleep(0.02)
        self.assertEqual([raw for raw, _ in handled], ["in-1", "in-2"], "each handled once, in the order they came")
        self.assertEqual([result.outcome for _, result in handled], [SEND_SENT, SEND_SENT])

    def test_pipe_crash_returns_uncertain_without_resend(self):
        _install_channel_plugin(self.paths, plugin_id="crash-ch", channel_id="crashch", log_path=str(self.rpc_log))
        mgr = plugin_manager_mod.PluginManager(self.paths)
        self.addCleanup(mgr.close)
        mgr.start(background=False)
        manifest = plugin_manifest.load_manifest(self.paths.plugin_version_dir("crash-ch", "1.0.0"))
        adapter = SubprocessChannelAdapter.from_manifest("crash-ch", mgr.supervisor, manifest)
        adapter.start(lambda _ev: None, start_process=False)
        target = ChannelTarget(channel="crashch", account_id="a1", chat_id="ch_crashch__11111111__p1", raw_peer_id="p1")
        res = adapter.send(target, "crash-1", OutboundMessage(text="boom"))
        self.assertEqual(res.outcome, SEND_UNCERTAIN)
        self.assertFalse(res.retryable)
        self.assertEqual(res.error_code, "pipe_closed")
        self.assertEqual(len([row for row in _read_jsonl(self.rpc_log) if row.get("ref") == "crash-1"]), 1)

    def test_unified_hot_enable_disable_and_task_runner_skips_plugins(self):
        plugin_paths = plugin_store.PluginPaths(self.root, self.state_dir)
        _install_channel_plugin(plugin_paths, plugin_id="hot-ch", channel_id="hotch", yields=["feishu"])

        # Task runner must NOT spawn plugin subprocesses or register channel plugins.
        runner_app = UnifiedBridgeApp(script_path=REPO / "bin/covey_bridge.py", task_runner=True)
        args = runner_app.build_parser().parse_args(["--workdir", str(self.work_dir), "--state-dir", str(self.state_dir)])
        runner_ctx = runner_app.build_context(args)
        runner_app._start_plugins(runner_ctx)
        self.assertIsNone(runner_app.plugin_manager)
        self.assertIsNone(runner_app.channels.get("hotch"))

        # Primary Bridge starts plugin manager, auto-attaches channel adapter, supports hot disable/enable.
        app = UnifiedBridgeApp(script_path=REPO / "bin/covey_bridge.py")
        ctx = app.build_context(args)
        app._start_plugins(ctx)
        self.addCleanup(app.stop_children)

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and app.channels.get("hotch") is None:
            time.sleep(0.05)
        adapter = app.channels.get("hotch")
        self.assertIsNotNone(adapter)
        # Connected once the plugin reports it (its process running is not enough).
        self.assertFalse(adapter.status().ready)
        self._report_connected(app, "hot-ch", adapter)

        # Register a pending prompt on hotch so we verify hot disable clears it and yield rules.
        app.text_router.register_pending_question(
            "hotch",
            "ch_hotch__00000000__u1",
            question_token="tok-hot",
            topic_id="t1",
            question={"id": "q1", "question": "选哪个？", "options": [{"label": "A"}, {"label": "B"}]},
        )
        feishu_ev = CanonicalInboundEvent(
            channel="feishu",
            account_id="",
            event_id="ev-f1",
            message_id="om_1",
            chat_id="oc_1",
            actor_id="ou_1",
            text="/agent hi",
            is_owner=True,
        )
        self.assertEqual(app.channels.yields("feishu", feishu_ev), "hotch")
        # Only what the plugin takes over itself: an ordinary word stays with the official bot.
        self.assertEqual(app.channels.yields("feishu", dataclasses.replace(feishu_ev, text="hi")), "")

        app.plugin_manager.disable_plugin("hot-ch")
        self.assertIsNone(app.channels.get("hotch"))
        self.assertEqual(app.channels.yields("feishu", feishu_ev), "")
        self.assertEqual(app.text_router.clear_channel("hotch"), 0)

        app.plugin_manager.enable_plugin("hot-ch")
        reattached = app.channels.get("hotch")
        self.assertIsNotNone(reattached)
        # The report came from the process before the restart: the new one has not said it is connected.
        self.assertFalse(reattached.status().ready)
        self.assertEqual(app.channels.yields("feishu", feishu_ev), "")
        self._report_connected(app, "hot-ch", reattached)
        self.assertEqual(app.channels.yields("feishu", feishu_ev), "hotch")

    def _report_connected(self, app, plugin_id, adapter):
        app.plugin_manager.supervisor.call(plugin_id, "test.emit_status", {"state": "connected"})
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not adapter.status().ready:
            time.sleep(0.05)
        self.assertTrue(adapter.status().ready)

    def test_web_install_upgrade_rollback_uninstall_hot_mounts_channel_and_acp_on_unified_app(self):
        import hashlib
        import tarfile
        from types import SimpleNamespace
        from covey.app.web.web_plugins import WebPlugins
        from covey.core import plugin_market, plugin_ops

        site = self.root / "web-market-site"
        site.mkdir(parents=True, exist_ok=True)

        def build_pkg(name: str, manifest_obj: dict, extra_files: dict[str, str]) -> tuple[Path, str, int]:
            src = site / f"src-{name}"
            src.mkdir(parents=True, exist_ok=True)
            (src / plugin_manifest.MANIFEST_FILENAME).write_text(
                json.dumps(manifest_obj, ensure_ascii=False), encoding="utf-8"
            )
            for rel, content in extra_files.items():
                p = src / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            archive = site / f"{name}.tar.gz"
            with tarfile.open(archive, "w:gz") as tf:
                for item in sorted(src.rglob("*")):
                    if item.is_file():
                        tf.add(item, arcname=f"{manifest_obj['id']}-{manifest_obj['version']}/{item.relative_to(src).as_posix()}")
            raw = archive.read_bytes()
            return archive, hashlib.sha256(raw).hexdigest(), len(raw)

        def write_index(idx_path: Path, entries: list[dict]) -> None:
            payload = {
                "index_version": 1,
                "market_id": "hot-mkt",
                "name": "本地测试目录",
                "trust_tier": "official",
                "updated_at": "2026-12-08T00:00:00Z",
                "plugins": entries,
            }
            idx_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        def ch_manifest(version: str) -> dict:
            return {
                "manifest_version": 1,
                "id": "hotweb-ch",
                "name": "网页热挂渠道",
                "version": version,
                "description": "测试网页装卸回滚实时挂摘",
                "publisher": "covey-test",
                "homepage": "https://example.com/plugins/hotweb-ch",
                "license": "MIT",
                "official_protocol": True,
                "risk_notice": "",
                "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
                "runtime": {
                    "kind": "python_venv",
                    "entry": ["python", "-I", "plugin_main.py"],
                    "activation": "on_startup",
                    "idle_timeout_seconds": 600,
                    "ready_timeout_seconds": 10,
                    "rpc_timeout_seconds": 10,
                },
                "contributes": {
                    "channel": {
                        "id": "hotweb",
                        "display_name": "热挂渠道",
                        "connection_provider": "hotweb_proto",
                        "capabilities": {"format": "plain", "max_text": 1800, "asks": "text", "rich_cards": False},
                        "yields": [],
                    },
                    "connector": {"id": "hotweb-conn", "capabilities": ["status"], "connection_provider": "hotweb_proto"},
                },
                "auth": {
                    "connection_provider": "hotweb_proto",
                    "mode": "none",
                    "supported_steps": [],
                    "requires_login_after_install": False,
                },
                "configuration": {"type": "object", "properties": {}},
                "secrets": [],
                "settings_check": {"enabled": False, "timeout_seconds": 5},
                "permissions": {
                    "network_hosts": [],
                    "local_data": True,
                    "connections": [],
                    "write_confirmation": "none",
                    "risk_level": "low",
                    "summary": ["本地模拟热挂渠道"],
                },
            }

        acp_mf = {
            "manifest_version": 1,
            "id": "hotweb-acp",
            "name": "网页热挂模型插件",
            "version": "1.0.0",
            "description": "测试在 enabled_harnesses 不含 acp 时热挂入与摘除",
            "publisher": "covey-test",
            "homepage": "https://example.com/plugins/hotweb-acp",
            "license": "MIT",
            "official_protocol": True,
            "risk_notice": "",
            "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
            "runtime": None,
            "contributes": {
                "acp_agent": {
                    "id": "hotacp",
                    "display": "HotACP",
                    "entry": "acp_main.py",
                    "args": ["--stdio"],
                }
            },
            "permissions": {
                "network_hosts": [],
                "local_data": False,
                "connections": [],
                "write_confirmation": "none",
                "risk_level": "low",
                "summary": ["本地模拟 ACP 模型后端"],
            },
        }

        header = f"import os; os.environ['FAKE_BEHAVIOR_JSON'] = {json.dumps(json.dumps({}))}\n"
        ch_script = header + FAKE_CHANNEL_PLUGIN_SCRIPT
        v1_mf = ch_manifest("1.0.0")
        v2_mf = ch_manifest("1.1.0")
        p1, s1, z1 = build_pkg("hotweb-1.0.0", v1_mf, {"plugin_main.py": ch_script})
        p2, s2, z2 = build_pkg("hotweb-1.1.0", v2_mf, {"plugin_main.py": ch_script})
        pa, sa, za = build_pkg("hotacp-1.0.0", acp_mf, {"acp_main.py": "import sys\nprint('ok')\n"})

        idx_path = site / "covey-plugins.json"
        write_index(
            idx_path,
            [
                {
                    "id": "hotweb-ch",
                    "manifest": v1_mf,
                    "packages": [{"platforms": ["any"], "url": p1.as_uri(), "sha256": s1, "size_bytes": z1}],
                },
                {
                    "id": "hotweb-acp",
                    "manifest": acp_mf,
                    "packages": [{"platforms": ["any"], "url": pa.as_uri(), "sha256": sa, "size_bytes": za}],
                },
            ],
        )

        # Simulate ./install writing explicit enabled_harnesses without "acp".
        hcfg_path = self.root / "harnesses.json"
        hcfg_path.write_text(json.dumps({"enabled_harnesses": ["claude", "codex"]}), encoding="utf-8")

        app = UnifiedBridgeApp(script_path=REPO / "bin/covey_bridge.py")
        args = app.build_parser().parse_args(
            ["--workdir", str(self.work_dir), "--state-dir", str(self.state_dir), "--harness-config", str(hcfg_path)]
        )
        ctx = app.build_context(args)
        self.assertNotIn("acp", app.harnesses)
        self.assertNotIn("acp", app.apps)

        plugin_paths = plugin_store.PluginPaths(self.root, self.state_dir)
        plugin_market.add_market_source(plugin_paths, "hot-mkt", idx_path.as_uri(), trust_tier="official")
        plugin_market.refresh_all_markets(plugin_paths, market_id="hot-mkt", include_official=False)

        app._start_plugins(ctx)
        self.addCleanup(app.stop_children)
        wp = WebPlugins(SimpleNamespace(runtime=app.runtime, state_dir=self.state_dir, features=()))
        wp.upgrade_observe_seconds = 0.05
        self.addCleanup(wp.wait_workers)

        def wait_op(op_run_id: str) -> dict:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                rec = plugin_ops.get_op(plugin_paths, op_run_id)
                if rec and rec.get("state") in ("succeeded", "failed"):
                    return rec
                time.sleep(0.05)
            self.fail(f"op {op_run_id} did not settle in time")

        def eventually(check) -> None:
            # An op is marked done just before its lifecycle event reaches the app (app/plugins/manager.py).
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not check():
                time.sleep(0.05)
            self.assertTrue(check())

        # 1) Web install channel plugin -> hot-mounts adapter into UnifiedBridgeApp.channels without restart.
        _, prev_ch, _ = wp.execute({"action": "preview", "plugin_id": "hotweb-ch", "market_id": "hot-mkt"})
        _, inst_ch, _ = wp.execute(
            {
                "action": "install",
                "plugin_id": "hotweb-ch",
                "preview_id": prev_ch["preview_id"],
                "permissions_digest": prev_ch["permissions_digest"],
                "accept_unofficial_risk": True,
            }
        )
        self.assertEqual(wait_op(inst_ch["op_run_id"])["state"], "succeeded")
        eventually(lambda: app.channels.get("hotweb") is not None)
        adapter = app.channels.get("hotweb")
        self._report_connected(app, "hotweb-ch", adapter)

        # 2) Web upgrade -> v1.1.0, then rollback -> v1.0.0 keeps adapter hot-attached and marks 1.1.0 skipped.
        write_index(
            idx_path,
            [
                {
                    "id": "hotweb-ch",
                    "manifest": v2_mf,
                    "packages": [{"platforms": ["any"], "url": p2.as_uri(), "sha256": s2, "size_bytes": z2}],
                },
                {
                    "id": "hotweb-acp",
                    "manifest": acp_mf,
                    "packages": [{"platforms": ["any"], "url": pa.as_uri(), "sha256": sa, "size_bytes": za}],
                },
            ],
        )
        plugin_market.refresh_all_markets(plugin_paths, market_id="hot-mkt", include_official=False)
        _, prev_up, _ = wp.execute({"action": "preview", "plugin_id": "hotweb-ch"})
        _, up_ch, _ = wp.execute(
            {
                "action": "upgrade",
                "plugin_id": "hotweb-ch",
                "preview_id": prev_up["preview_id"],
                "permissions_digest": prev_up["permissions_digest"],
                "accept_unofficial_risk": True,
            }
        )
        self.assertEqual(wait_op(up_ch["op_run_id"])["state"], "succeeded")
        eventually(lambda: app.channels.get("hotweb") is not None)

        _, rb_ch, _ = wp.execute({"action": "rollback", "plugin_id": "hotweb-ch", "version": "1.0.0"})
        self.assertEqual(wait_op(rb_ch["op_run_id"])["state"], "succeeded")
        eventually(lambda: app.channels.get("hotweb") is not None)
        self.assertIn("1.1.0", plugin_store.get_installed(plugin_paths, "hotweb-ch")["skipped_versions"])

        # 3) Web uninstall -> hot-detaches adapter from UnifiedBridgeApp.channels immediately.
        _, un_ch, _ = wp.execute({"action": "uninstall", "plugin_id": "hotweb-ch", "keep_data": False})
        self.assertEqual(wait_op(un_ch["op_run_id"])["state"], "succeeded")
        eventually(lambda: app.channels.get("hotweb") is None)

        # 4) Web install ACP plugin -> hot-attaches acp harness even though enabled_harnesses omitted "acp".
        _, prev_acp, _ = wp.execute({"action": "preview", "plugin_id": "hotweb-acp", "market_id": "hot-mkt"})
        _, inst_acp, _ = wp.execute(
            {
                "action": "install",
                "plugin_id": "hotweb-acp",
                "preview_id": prev_acp["preview_id"],
                "permissions_digest": prev_acp["permissions_digest"],
                "accept_unofficial_risk": True,
            }
        )
        self.assertEqual(wait_op(inst_acp["op_run_id"])["state"], "succeeded")
        eventually(lambda: "acp" in app.apps)
        self.assertIn("acp", app.harnesses)
        self.assertIn("acp", app.apps)
        self.assertIsNotNone(app.apps["acp"].harness.context)

        # 5) Web uninstall ACP plugin -> detaches acp harness and removes launch-models/acp.json.
        acp_cache = self.state_dir / "launch-models" / "acp.json"
        acp_cache.parent.mkdir(parents=True, exist_ok=True)
        acp_cache.write_text("{}", encoding="utf-8")
        _, un_acp, _ = wp.execute({"action": "uninstall", "plugin_id": "hotweb-acp", "keep_data": False})
        self.assertEqual(wait_op(un_acp["op_run_id"])["state"], "succeeded")
        eventually(lambda: "acp" not in app.apps)
        self.assertNotIn("acp", app.harnesses)
        self.assertNotIn("acp", app.apps)
        self.assertFalse(acp_cache.exists())

    def test_parse_inbound_event_canonical_ids(self):
        ev = parse_inbound_event(
            "demo",
            {"account_id": "acct-x", "raw_actor_id": "user@im.example", "raw_message_id": "m-42", "text": "hello"},
        )
        self.assertTrue(ev.chat_id.startswith("ch_demo__"))
        self.assertTrue(ev.actor_id.startswith("u_demo__"))
        self.assertTrue(ev.message_id.startswith("m_demo__"))
        self.assertNotIn(":", ev.chat_id)
        self.assertNotIn(":", ev.actor_id)
        self.assertNotIn(":", ev.message_id)


class DualTrackBodyAndOutboxE2ETest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.adapter = _RecordingPlainAdapter("demo", max_text=140)
        self.app.channels.register(self.adapter, priority=80)
        owner_identity.ensure_local_identity(self.ctx.state_dir)
        owner_identity.bind_channel_actor(
            self.ctx.state_dir,
            "demo",
            actor_id="owner@im.example",
            chat_id=channel_ids.make_chat_id("demo", "acct-demo", "owner@im.example"),
        )
        self.app.runtime.access.files.pop(owner_identity.FILE_NAME, None)
        self.demo_chat = channel_ids.make_chat_id("demo", "acct-demo", "owner@im.example")
        self.adapter.remember_peer(self.demo_chat, "owner@im.example", "acct-demo")

    def test_fence_safe_chunking_typing_pulse_and_feishu_unaffected(self):
        code_block = "```python\n" + "\n".join(f"variable_name_{i} = {i * 100}" for i in range(25)) + "\n```"
        long_reply = "# 标题\n\n第一段说明文字，用于验证围栏代码块安全切分。\n\n" + code_block + "\n\n结尾总结。"
        ctx = make_context(self.root, state_dir=self.ctx.state_dir, channel="demo", account_id="acct-demo")
        job = make_job(
            chat_id=self.demo_chat,
            message_id=channel_ids.make_message_id("demo", "acct-demo", "m-body-1"),
            reply_channel="demo",
            reply_account="acct-demo",
            reply_chat_id=self.demo_chat,
            reply_peer_id="owner@im.example",
        )
        _save_job(self.ctx.state_dir, job)
        turn = SimpleNamespace(
            status="done",
            status_message="done",
            final_text=long_reply,
            verified_delivery=SimpleNamespace(text=long_reply, fingerprint="a" * 64),
            verified_outcome=SimpleNamespace(status="completed", job_status="done"),
            outcome=None,
            failure_detail="",
            failure_said="",
            allow_resume=True,
        )
        child = self.app.apps[self.app.topics.default]
        child.runtime.channels = self.app.channels
        child.runtime.plain_presenter = self.app.plain_presenter
        child.cards.finish_card = mock.Mock()
        child.messenger.send_message = mock.Mock(return_value=True)

        target = ChannelTarget(channel="demo", account_id="acct-demo", chat_id=self.demo_chat, raw_peer_id="owner@im.example")
        delivery = TurnDelivery(
            job,
            ctx,
            turn,
            prefix=child.harness.spec.idempotency_prefix,
            cards=child.cards,
            runtime=child.runtime,
            artifacts=child.artifacts,
            questions=child.questions,
            steering=child.steering,
            record_job_state=child.record_job_state,
            send_text=child.messenger.send_text,
        )
        with TypingPulse(self.adapter, target, interval=0.05):
            time.sleep(0.08)
            delivery.deliver(None)

        # Typing pulse emitted on=True and on=False cleanly.
        self.assertTrue(any(on is True for _, on in self.adapter.typing_events))
        self.assertTrue(any(on is False for _, on in self.adapter.typing_events))
        # Plain text segments sent with deterministic ref#i and balanced fences.
        self.assertGreaterEqual(len(self.adapter.sent), 2)
        for idx, (_tgt, ref, msg) in enumerate(self.adapter.sent):
            self.assertTrue(ref.endswith(f"#{idx}"))
            self.assertEqual(msg.text.count("```") % 2, 0, f"unbalanced code fence in segment {idx}: {msg.text!r}")
        # Feishu card finish and Feishu send_message were never touched for external channel.
        child.cards.finish_card.assert_not_called()
        child.messenger.send_message.assert_not_called()
        saved = find_job_record(self.ctx.state_dir, job_key(job.message_id, job.job_id))
        self.assertTrue(saved["delivery_ok"])

    def test_outbox_redelivery_and_24h_window_expired_stoploss_with_offline_catchup(self):
        # 1. Retryable NOT_SENT on first attempt -> outbox redelivers with identical ref#0 and succeeds.
        retry_adapter = _RecordingPlainAdapter(
            "demo",
            results=[
                SendResult(outcome=SEND_NOT_SENT, retryable=True, error_code="rate_limited", error_text="slow down"),
                SendResult(outcome=SEND_SENT, message_id="m_demo__00000000__ok2"),
            ],
        )
        retry_adapter.remember_peer(self.demo_chat, "owner@im.example", "acct-demo")
        self.app.channels.register(retry_adapter, priority=80)
        self.app.plain_presenter = PlainPresenter(retry_delays=())
        self.app.runtime.plain_presenter = self.app.plain_presenter

        ctx = make_context(self.root, state_dir=self.ctx.state_dir, channel="demo", account_id="acct-demo")
        job = make_job(
            job_id=71,
            chat_id=self.demo_chat,
            message_id=channel_ids.make_message_id("demo", "acct-demo", "m-retry-1"),
            reply_channel="demo",
            reply_account="acct-demo",
            reply_chat_id=self.demo_chat,
            reply_peer_id="owner@im.example",
        )
        _save_job(
            self.ctx.state_dir,
            job,
            status="failed",
            execution_status="done",
            delivery_ok=False,
            final_text="可重试的正文结果",
            verified_reply_authorized=True,
            outbox_state="pending",
            outbox_attempts=0,
            outbox_next_at=0,
        )
        child = self.app.apps[self.app.topics.default]
        child.runtime.channels = self.app.channels
        child.runtime.plain_presenter = self.app.plain_presenter

        ok1, _mid1 = saved_send.send_plain_saved(self.app.runtime, ctx, job, "可重试的正文结果", "verified-key-71")
        self.assertFalse(ok1)
        ok2, _mid2 = saved_send.send_plain_saved(self.app.runtime, ctx, job, "可重试的正文结果", "verified-key-71")
        self.assertTrue(ok2)
        self.assertEqual(retry_adapter.sent[0][1], "verified-key-71#0")
        self.assertEqual(retry_adapter.sent[1][1], "verified-key-71#0")

        # 2. 24h reply_window_expired -> non-retryable stop-loss + offline summary drained on next inbound message.
        expired_adapter = _RecordingPlainAdapter(
            "demo",
            results=[
                SendResult(outcome=SEND_NOT_SENT, retryable=False, error_code="reply_window_expired", error_text="24h expired"),
            ],
        )
        expired_adapter.remember_peer(self.demo_chat, "owner@im.example", "acct-demo")
        self.app.channels.register(expired_adapter, priority=80)
        child.runtime.channels = self.app.channels

        exp_topic = "444444444444444444444444"
        exp_dir = self.ctx.state_dir / "topics" / exp_topic
        exp_dir.mkdir(parents=True, exist_ok=True)
        write_json(
            exp_dir / "topic.json",
            {
                "topic_id": exp_topic,
                "chat_id": self.demo_chat,
                "harness_id": "claude",
                "workdir": str(self.work),
                "workspace_name": "project",
                "root_message_id": channel_ids.make_message_id("demo", "acct-demo", "m-exp-root"),
            },
        )
        exp_ctx = make_context(
            self.work,
            state_dir=self.ctx.state_dir,
            topic_id=exp_topic,
            history_path=exp_dir / "history.jsonl",
            session_path=exp_dir / "session_id",
            workspace_name="project",
            channel="demo",
            account_id="acct-demo",
        )
        exp_text = "超过 24 小时窗口的离线结果摘要"
        job2 = make_job(
            job_id=72,
            topic_id=exp_topic,
            chat_id=self.demo_chat,
            message_id=channel_ids.make_message_id("demo", "acct-demo", "m-exp-1"),
            reply_channel="demo",
            reply_account="acct-demo",
            reply_chat_id=self.demo_chat,
            reply_peer_id="owner@im.example",
        )
        _save_job(
            self.ctx.state_dir,
            job2,
            backend="claude",
            workdir=str(self.work),
            workspace_name="project",
            reply_to_message_id="",
            history_path=str(exp_dir / "history.jsonl"),
            session_path=str(exp_dir / "session_id"),
            status="failed",
        )
        run_id2 = str(uuid.uuid4())
        job2.bridge_run_id = run_id2
        reply2 = VerifiedRootReply(
            backend="claude",
            run_id=run_id2,
            session_id="sess-72",
            boundary=("b1",),
            message_ids=("m1",),
            text=exp_text,
            generation=1,
        )
        outcome2 = ExecutionOutcome(
            status="completed",
            identity_confirmed=True,
            cleanup_confirmed=True,
            protection_confirmed=True,
            resume_allowed=True,
            reply_fingerprint=reply2.fingerprint,
        )
        observe_verified_reply(exp_ctx, job2, "claude", reply2)
        self.assertTrue(authorize_verified_reply(exp_ctx, job2, "claude", reply2, outcome2))
        outbox.tick(self.app, self.ctx, now=time.time() + 10)
        saved2 = find_job_record(self.ctx.state_dir, job_key(job2.message_id, job2.job_id))
        self.assertEqual(saved2.get("outbox_state"), "paused")
        self.assertEqual(saved2.get("delivery_error"), "reply_window_expired")
        # Calling outbox.tick again must NOT retry the expired delivery!
        sends_before = len(expired_adapter.sent)
        outbox.tick(self.app, self.ctx, now=time.time() + 7200)
        self.assertEqual(len(expired_adapter.sent), sends_before)

        # Next inbound owner message on demo channel drains the buffered offline summary!
        with mock.patch.object(self.app, "handle_event"):
            self.app.handle_channel_event(_demo_event("我回来了", raw_msg="m-return-1"), self.ctx)
        catchup_texts = [msg.text for _t, _ref, msg in expired_adapter.sent[sends_before:]]
        self.assertTrue(any("回复窗口" in text and "超过 24 小时窗口的离线结果摘要" in text for text in catchup_texts))


class DualTrackQuestionsAndApprovalsE2ETest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.adapter = _RecordingPlainAdapter("demo")
        self.app.channels.register(self.adapter, priority=80)
        self.app.plain_presenter = PlainPresenter(retry_delays=())
        self.app.runtime.plain_presenter = self.app.plain_presenter
        owner_identity.ensure_local_identity(self.ctx.state_dir)
        self.demo_chat = channel_ids.make_chat_id("demo", "acct-demo", "owner@im.example")
        owner_identity.bind_channel_actor(
            self.ctx.state_dir,
            "demo",
            actor_id="owner@im.example",
            chat_id=self.demo_chat,
        )
        self.app.runtime.access.files.pop(owner_identity.FILE_NAME, None)
        self.adapter.remember_peer(self.demo_chat, "owner@im.example", "acct-demo")
        for child in self.app.apps.values():
            child.runtime.channels = self.app.channels
            child.runtime.plain_presenter = self.app.plain_presenter
            child.runtime.text_router = self.app.text_router

    def _seed_question(
        self,
        token: str,
        questions: list[dict],
        *,
        topic_id: str = "111111111111111111111111",
        job_id: int = 81,
        project: dict | None = None,
    ):
        topic_data = {"topic_id": topic_id, **({"project": project} if project else {})}
        write_topic(
            self.ctx.state_dir,
            topic_data,
            topic_id=topic_id,
            chat_id=self.demo_chat,
            harness_id="claude",
            workdir=str(self.work),
            workspace_name="project",
            root_message_id=channel_ids.make_message_id("demo", "acct-demo", f"m-root-{job_id}"),
        )
        job = make_job(
            job_id=job_id,
            topic_id=topic_id,
            chat_id=self.demo_chat,
            message_id=channel_ids.make_message_id("demo", "acct-demo", f"m-q-{job_id}"),
            reply_channel="demo",
            reply_account="acct-demo",
            reply_chat_id=self.demo_chat,
            reply_peer_id="owner@im.example",
        )
        _save_job(
            self.ctx.state_dir,
            job,
            backend="claude",
            workdir=str(self.work),
            workspace_name="project",
            model="claude-model",
            effort="high",
            model_settings_snapshot=True,
            status="waiting_user",
            execution_status="waiting_user",
            delivery_ok=True,
        )
        path = self.ctx.state_dir / "questions" / f"{token}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "token": token,
            "job_id": job_id,
            "job_key": job_key(job.message_id, job_id),
            "topic_id": topic_id,
            "chat_id": self.demo_chat,
            "reply_channel": "demo",
            "reply_account": "acct-demo",
            "reply_chat_id": self.demo_chat,
            "reply_peer_id": "owner@im.example",
            "status": "pending",
            "blocking": False,
            "created_at": time.time(),
            "questions": questions,
        }
        write_json(path, rec)
        return path, rec

    def test_sequential_multi_question_strict_match_and_10min_late_guard(self):
        token = "abcdef0123456781"
        path, rec = self._seed_question(
            token,
            [
                {
                    "id": "scope",
                    "header": "范围",
                    "question": "先看哪一块代码？",
                    "options": [{"label": "前端页面"}, {"label": "后端接口"}],
                },
                {
                    "id": "tests",
                    "header": "单测",
                    "question": "跑哪一档单测？",
                    "options": [{"label": "只跑改动"}, {"label": "全量跑"}],
                },
            ],
        )
        child = self.app.apps["claude"]
        child.questions.display.publish_plain(self.ctx, rec)

        # Q1 prompt sent via plain-text channel.
        self.assertTrue(any("[题 1/2]" in msg.text and "1. 前端页面" in msg.text for _t, _r, msg in self.adapter.sent))

        # Negated answer triggers clarification without advancing or submitting.
        self.app.handle_channel_event(_demo_event("不是 1", raw_msg="m-neg-1"), self.ctx)
        self.assertTrue(any("序号" in msg.text or "编号" in msg.text or "确认" in msg.text for _t, _r, msg in self.adapter.sent[-2:]))
        self.assertEqual(read_json(path)["status"], "pending")

        # Valid answer to Q1 advances to Q2.
        self.app.handle_channel_event(_demo_event("1", raw_msg="m-ans-1"), self.ctx)
        self.assertTrue(any("[题 2/2]" in msg.text and "2. 全量跑" in msg.text for _t, _r, msg in self.adapter.sent))
        self.assertEqual(read_json(path)["status"], "pending")

        # Valid answer to Q2 submits full answers with AnswerBy(party=OWNER, channel=MESSAGE).
        submitted: list[dict] = []
        orig_submit = child.questions.submit_answer

        def spy_submit(*args, **kwargs):
            submitted.append({"args": args, "kwargs": kwargs})
            return orig_submit(*args, **kwargs)

        with mock.patch.object(child.questions, "submit_answer", side_effect=spy_submit):
            self.app.handle_channel_event(_demo_event("2", raw_msg="m-ans-2"), self.ctx)

        self.assertEqual(len(submitted), 1)
        by = submitted[0]["kwargs"].get("by")
        self.assertIsInstance(by, AnswerBy)
        self.assertEqual(by.party, PARTY_OWNER)
        self.assertEqual(by.channel, MESSAGE)
        saved_q = read_json(path)
        self.assertEqual(saved_q["status"], "answered")
        self.assertEqual(saved_q["answers"], {"scope": {"answers": ["前端页面"]}, "tests": {"answers": ["全量跑"]}})

        # Late answer within 10 minutes after question closed is safely intercepted, NOT routed to butler/topic.
        with mock.patch.object(self.app, "handle_event") as handle_ev:
            self.app.handle_channel_event(_demo_event("1", raw_msg="m-late-1"), self.ctx)
        handle_ev.assert_not_called()
        self.assertTrue(any("已处理" in msg.text or "关闭" in msg.text for _t, _r, msg in self.adapter.sent[-2:]))

    def test_high_risk_oa_approval_anti_self_approval_and_real_owner_grant(self):
        token = "abcdef0123456782"
        deploy_topic = "222222222222222222222222"
        projects.create(
            self.ctx.state_dir,
            {
                "id": "demo0001",
                "name": "测试专项",
                "status": "active",
                "chat_id": self.demo_chat,
                "lead_topic_id": deploy_topic,
                "topics": [deploy_topic],
                "created_at": time.time(),
            },
        )
        path, rec = self._seed_question(
            token,
            [
                {
                    "id": "deploy",
                    "header": "部署",
                    "question": "是否把当前版本部署到本机现网？",
                    "kind": "deploy",
                    "deploy": {"commits": ["abc1234"], "target": "本机现网"},
                    "options": [
                        {"label": "同意部署", "grants_approval": True},
                        {"label": "先不部署", "grants_approval": False},
                    ],
                }
            ],
            topic_id=deploy_topic,
            job_id=82,
            project={"id": "demo0001", "role": "lead"},
        )
        rec["origin"] = "project_ask"
        write_json(path, rec)
        child = self.app.apps["claude"]
        child.questions.display.publish_plain(self.ctx, rec)
        saved_q = read_json(path)
        approval_code = str(saved_q.get("approval_code") or "")
        self.assertTrue(approval_code.startswith("A"))

        demo_actor = channel_ids.make_actor_id("demo", "acct-demo", "owner@im.example")
        demo_msg = channel_ids.make_message_id("demo", "acct-demo", "m-fake-self")
        probe_q = {**saved_q, "answers": {"deploy": {"answers": ["同意部署"]}}}
        who_msg = AnswerBy(party=PARTY_OWNER, channel=MESSAGE, open_id=demo_actor, message_id=demo_msg)

        # 1. Fail-closed: calling project_approvals.note with MESSAGE channel without oa_ token grants NOTHING.
        direct_bad = project_approvals.note(
            self.ctx.state_dir,
            probe_q,
            who_msg,
            text_router=self.app.text_router,
        )
        self.assertEqual(direct_bad["granted"], [])

        # 2. Fail-closed: forged oa_ token grants NOTHING.
        forged_bad = project_approvals.note(
            self.ctx.state_dir,
            probe_q,
            who_msg,
            owner_action_token="oa_forged_model_token",
            text_router=self.app.text_router,
        )
        self.assertEqual(forged_bad["granted"], [])

        # 3. Real external owner inbound `同意 A...` mints & consumes single-use oa_ token -> grants A1!
        self.app.handle_channel_event(_demo_event(f"同意 {approval_code}", raw_msg="m-hr-ok"), self.ctx)
        saved_after = read_json(path)
        self.assertEqual(saved_after["status"], "answered")
        proj_rec = projects.read_record(self.ctx.state_dir, "demo0001")
        approvals = project_approvals.rows(proj_rec)
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0]["id"], "A1")
        self.assertEqual(approvals[0]["by"].get("via_channel"), "demo")

    def test_plain_owner_send_short_id_oa_token_confirm_and_cancel(self):
        # Create draft #S1 for demo channel.
        short1 = owner_send_core.next_short_id(self.ctx.state_dir)
        self.assertEqual(short1, "S1")
        draft1_id = owner_send_core.record_id("k-plain-1", "ref-1")
        owner_send_core.write(
            self.ctx.state_dir,
            {
                "id": draft1_id,
                "short_id": short1,
                "status": "drafted",
                "chat_id": self.demo_chat,
                "reply_channel": "demo",
                "reply_account": "acct-demo",
                "reply_chat_id": self.demo_chat,
                "reply_peer_id": "owner@im.example",
                "to": {"name": "Alice"},
                "recipient": {"open_id": "ou_alice", "name": "Alice"},
                "to_label": "Alice",
                "text": "周会改到下午三点",
                "why": "同步时间",
                "view": {"state": "drafted"},
                "created_at": time.time(),
                "updated_at": time.time(),
                "history": [["drafted", time.time(), ""]],
            },
        )
        self.assertIn("发送 #S1", render_owner_send_draft(short1, recipient="Alice", text="周会改到下午三点"))

        with mock.patch("covey.app.proxy.owner_send.enabled", return_value=True):
            # Forged oa_ token must be refused by channel_act!
            ev_bad = _demo_event("发送 #S1", raw_msg="m-send-forged")
            with mock.patch.object(self.app.proxy.owner_send, "_spawn_send") as spawn_mock:
                ok, msg = self.app.proxy.owner_send.channel_act(
                    self.ctx,
                    "S1",
                    "send",
                    ev_bad,
                    owner_action_token="oa_forged",
                    text_router=self.app.text_router,
                )
                self.assertFalse(ok)
                self.assertIn("令牌", msg)
                spawn_mock.assert_not_called()

            # Real external owner inbound `发送 #S1` succeeds with minted single-use oa_ token.
            with mock.patch.object(self.app.proxy.owner_send, "_spawn_send") as spawn_mock:
                self.app.handle_channel_event(_demo_event("发送 #S1", raw_msg="m-send-ok"), self.ctx)
                spawn_mock.assert_called_once()
            self.assertEqual(owner_send_core.read(self.ctx.state_dir, draft1_id)["status"], "sending")

            # Draft #S2 cancelled via `取消 #S2`.
            short2 = owner_send_core.next_short_id(self.ctx.state_dir)
            self.assertEqual(short2, "S2")
            draft2_id = owner_send_core.record_id("k-plain-2", "ref-2")
            owner_send_core.write(
                self.ctx.state_dir,
                {
                    "id": draft2_id,
                    "short_id": short2,
                    "status": "drafted",
                    "chat_id": self.demo_chat,
                    "reply_channel": "demo",
                    "reply_chat_id": self.demo_chat,
                    "to": {"name": "Bob"},
                    "recipient": {"open_id": "ou_bob", "name": "Bob"},
                    "to_label": "Bob",
                    "text": "取消的草稿",
                    "why": "测试取消",
                    "view": {"state": "drafted"},
                    "created_at": time.time(),
                    "updated_at": time.time(),
                    "history": [["drafted", time.time(), ""]],
                },
            )
            self.app.handle_channel_event(_demo_event("取消 #S2", raw_msg="m-cancel-2"), self.ctx)
            self.assertEqual(owner_send_core.read(self.ctx.state_dir, draft2_id)["status"], "declined")


class DualTrackRelayRecoveryAndRoutingE2ETest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.adapter = _RecordingPlainAdapter("demo")
        self.app.channels.register(self.adapter, priority=80)
        self.app.plain_presenter = PlainPresenter(retry_delays=())
        self.app.runtime.plain_presenter = self.app.plain_presenter
        owner_identity.ensure_local_identity(self.ctx.state_dir)
        self.demo_chat = channel_ids.make_chat_id("demo", "acct-demo", "owner@im.example")
        owner_identity.bind_channel_actor(
            self.ctx.state_dir,
            "demo",
            actor_id="owner@im.example",
            chat_id=self.demo_chat,
        )
        self.app.runtime.access.files.pop(owner_identity.FILE_NAME, None)
        self.adapter.remember_peer(self.demo_chat, "owner@im.example", "acct-demo")

    def test_an_agent_its_model_settings_refuse_is_told_why_in_its_channel_and_loses_its_onit(self):
        self.adapter._caps = dataclasses.replace(self.adapter.capabilities, reactions=True)
        reactions = []
        self.adapter.react = lambda _target, message, emoji: reactions.append(("+", message, emoji)) or True
        self.adapter.unreact = lambda _target, message, emoji: reactions.append(("-", message, emoji)) or True
        before = len(self.adapter.sent)
        with contextlib.ExitStack() as stack:
            for app in self.app.topics.apps.values():
                stack.enter_context(mock.patch.object(app.models, "prepare_submission_context",
                                                      side_effect=ValueError("模型 x 已下线")))
            self.app.handle_channel_event(_demo_event("/agent 帮我看下", raw_msg="m-refused"), self.ctx)
        said = [msg.text for _target, _ref, msg in self.adapter.sent[before:]]
        # 2026-12-09: it went to the official bot's Messenger with the channel's chat id; Feishu got nothing and the
        # owner saw only OnIt, which never came off.
        self.assertEqual(sum("任务未提交，模型配置有问题：模型 x 已下线" in text for text in said), 1, said)
        self.assertEqual(reactions, [("+", "m-refused", "OnIt"), ("-", "m-refused", "OnIt"),
                                     ("+", "m-refused", "CrossMark")])

    def test_a_channel_message_is_claimed_in_the_inbound_ledger_across_a_failure_and_a_restart(self):
        from covey.app.channels.registry import ChannelRegistry

        event = _demo_event("帮我看下日志", raw_msg="m-ledger-1")
        ignored = SimpleNamespace(action="ignored")
        with mock.patch.object(self.app.text_router, "route", side_effect=[OSError("nfs"), ignored]) as route:
            with self.assertRaises(OSError):
                self.app.handle_channel_event(event, self.ctx)
            # Nothing was committed: the plugin's next delivery of it is handled, not dropped as a duplicate.
            self.assertIs(self.app.handle_channel_event(event, self.ctx), ignored)
            self.assertTrue(inbound_ledger.entry(self.ctx.state_dir, event.message_id)["completed"])
            # A restart keeps nothing in memory; the plugin replaying the message then is a duplicate.
            self.app.channels = ChannelRegistry()
            self.app.channels.register(self.adapter, priority=80)
            self.assertIsNone(self.app.handle_channel_event(event, self.ctx))
        self.assertEqual(route.call_count, 2)

    def test_plain_relay_merge_and_stale_flush(self):
        target1 = {"chat_id": self.demo_chat, "reply_to": "", "label": "T12", "kind": "main", "topic_id": "topic-12", "token": "req-12"}
        target2 = {"chat_id": self.demo_chat, "reply_to": "", "label": "T13", "kind": "main", "topic_id": "topic-13", "token": "req-13"}
        ch_target = ChannelTarget(channel="demo", account_id="acct-demo", chat_id=self.demo_chat, raw_peer_id="owner@im.example")
        plain_send = relay_send.channel_send(self.app.runtime, self.adapter, ch_target)

        # Solo stopped relay produces compact plain text with short recovery command.
        job_stop = make_job(job_id=91, topic_id="topic-12", chat_id=self.demo_chat, message_id="m-stop-1")
        st = relay_send.send_once(
            self.ctx.state_dir,
            job_stop,
            relay_send.relay_path(self.ctx.state_dir, "k-stop-91"),
            "k-stop-91",
            target1,
            relay_send.STOPPED_OUTCOME,
            plain_send,
            reason="网络连接超时",
            job_id=91,
        )
        self.assertEqual(st, "sent")
        self.assertTrue(any("T12" in msg.text and "重试 T12" in msg.text for _t, _r, msg in self.adapter.sent))

        # Two DONE topics pending in the 20s merge window flush as one merged plain-text message via flush_stale!
        job_a = make_job(job_id=92, topic_id="topic-12", chat_id=self.demo_chat, message_id="m-done-92")
        job_b = make_job(job_id=93, topic_id="topic-13", chat_id=self.demo_chat, message_id="m-done-93")
        _save_job(self.ctx.state_dir, job_a, status="running")
        _save_job(self.ctx.state_dir, job_b, status="running")
        sends_before = len(self.adapter.sent)
        with mock.patch("covey.app.butler.relay_send.background.start"), \
                mock.patch("covey.app.butler.relay_send.others_at_work", return_value=True):
            s1 = relay_send.send_merged(
                self.ctx.state_dir,
                job_a,
                relay_send.relay_path(self.ctx.state_dir, "k-done-92"),
                "k-done-92",
                target1,
                plain_send,
                title="编译完成",
                seconds=20,
                text="构建和单测全部通过",
            )
            s2 = relay_send.send_merged(
                self.ctx.state_dir,
                job_b,
                relay_send.relay_path(self.ctx.state_dir, "k-done-93"),
                "k-done-93",
                target2,
                plain_send,
                title="文档已更新",
                seconds=20,
                text="接口文档同步完成",
            )
        self.assertEqual(s1, relay_send.PENDING)
        self.assertEqual(s2, relay_send.PENDING)

        # Backdate `at` past 2x merge window and flush via relay_send.flush_stale with resolve_send.
        for key in ("k-done-92", "k-done-93"):
            p = relay_send.relay_path(self.ctx.state_dir, key)
            rec = read_json(p)
            rec["at"] = time.time() - 120
            write_json(p, rec)
        tried = relay_send.flush_stale(
            self.ctx.state_dir,
            plain_send,
            resolve_send=lambda _saved: plain_send,
        )
        self.assertEqual(tried, ["k-done-92"])
        new_msgs = [msg.text for _t, _r, msg in self.adapter.sent[sends_before:]]
        self.assertEqual(len(new_msgs), 1)
        self.assertIn("【2 个话题做完了】", new_msgs[0])
        self.assertIn("T12", new_msgs[0])
        self.assertIn("T13", new_msgs[0])

    def test_recovery_text_and_short_commands_and_routing_yield_dedup(self):
        tid = "333333333333333333333333"
        write_topic(
            self.ctx.state_dir,
            {"topic_id": tid},
            topic_id=tid,
            chat_id=self.demo_chat,
            topic_number=95,
            harness_id="claude",
            title="修测试",
            workdir=str(self.work),
            workspace_name="project",
            root_message_id=channel_ids.make_message_id("demo", "acct-demo", "m-root-95"),
        )
        lbl = topic_label(self.ctx.state_dir, tid)
        failed_job = make_job(
            job_id=95,
            topic_id=tid,
            chat_id=self.demo_chat,
            message_id=channel_ids.make_message_id("demo", "acct-demo", "m-fail-95"),
            reply_channel="demo",
            reply_account="acct-demo",
            reply_chat_id=self.demo_chat,
            reply_peer_id="owner@im.example",
        )
        _save_job(
            self.ctx.state_dir,
            failed_job,
            status="failed",
            execution_status="failed",
            status_message="执行超时",
            failure_code="timeout",
            failure_detail="runner timed out",
            auto_retry_state="pending",
            auto_retry_attempt=1,
            auto_retry_at=time.time() + 120,
        )
        saved_failed = find_job_record(self.ctx.state_dir, job_key(failed_job.message_id, 95))
        rec_text = recovery_cards.render_recovery_text(saved_failed, state_dir=self.ctx.state_dir)
        self.assertIn(lbl, rec_text)
        self.assertIn(f"重试 {lbl}", rec_text)
        self.assertIn("停重试 #95", rec_text)

        # Short command `停重试 #95` cancels auto-retry and replies in plain text.
        self.app.handle_channel_event(_demo_event("停重试 #95", raw_msg="m-stop-retry"), self.ctx)
        self.assertTrue(any("停止" in msg.text or "重试" in msg.text for _t, _r, msg in self.adapter.sent[-2:]))

        # `/t <label>`, `<label>：`, and quoted `[<label>]` route directly to the topic's child BridgeApp!
        child = self.app.apps["claude"]
        routed_ctxs: list = []
        with mock.patch.object(child, "handle_event", side_effect=lambda _ev, tctx, **_k: routed_ctxs.append(tctx)):
            self.app.handle_channel_event(_demo_event(f"/t {lbl} 继续跑一下单测", raw_msg="m-addr-1"), self.ctx)
            self.app.handle_channel_event(_demo_event(f"{lbl}：顺便看下日志", raw_msg="m-addr-2"), self.ctx)
            self.app.handle_channel_event(
                _demo_event("按这个改", raw_msg="m-addr-3", quoted_text=f"【{lbl} 修测试】做完了"),
                self.ctx,
            )
        self.assertEqual(len(routed_ctxs), 3)
        self.assertTrue(all(tctx.topic_id == tid for tctx in routed_ctxs))

        # Non-owner gets polite refusal once, then silent during 10-min cooldown.
        sends_before = len(self.adapter.sent)
        self.app.handle_channel_event(_demo_event("你好", raw_actor="guest@im.example", raw_peer="guest@im.example", raw_msg="m-stranger-1", is_owner=False), self.ctx)
        self.app.handle_channel_event(_demo_event("再问一次", raw_actor="guest@im.example", raw_peer="guest@im.example", raw_msg="m-stranger-2", is_owner=False), self.ctx)
        self.assertEqual(len(self.adapter.sent) - sends_before, 1)

        # Channel yields: connected demo yields feishu unless @bot or demo disconnects.
        self.app.channels.set_yield("feishu", "demo", lambda ev: ev.is_owner)
        feishu_ev = {"chat_id": "oc_1", "sender_id": "owner", "message_id": "om_1", "content": "hello", "chat_type": "p2p"}
        self.assertEqual(self.app._feishu_yields(self.ctx, feishu_ev, is_owner=True, bot_mentioned=False), "demo")
        self.assertEqual(self.app._feishu_yields(self.ctx, feishu_ev, is_owner=True, bot_mentioned=True), "")
        self.adapter.set_state("disconnected")
        self.assertEqual(self.app._feishu_yields(self.ctx, feishu_ev, is_owner=True, bot_mentioned=False), "")
        self.adapter.set_state("connected")
        self.app.channels.clear_yield("feishu")

        # 3-minute cross-channel notification dedup via deliver_system_notice.
        ch1, ok1 = deliver_system_notice(
            self.app.runtime,
            notice_key="quota:demo:low",
            text="额度还剩 10%",
            delivery_key="quota-low-1",
            preferred=("demo", "feishu"),
        )
        self.assertEqual((ch1, ok1), ("demo", True))
        ch2, ok2 = deliver_system_notice(
            self.app.runtime,
            notice_key="quota:demo:low",
            text="额度还剩 10%",
            delivery_key="quota-low-2",
            preferred=("feishu", "demo"),
        )
        self.assertEqual((ch2, ok2), ("deduped", True))



class FeishuYieldScopeTest(UnifiedCase):
    """A channel plugin that declares ``yields: ["feishu"]`` and mirrors the owner's own Feishu account (feishu-personal:
    it forwards the owner's /agent and slash stops, nothing else) takes from the official bot only those; the bot's own
    conversations, the web page's words and its topics' threads stay with it."""

    PLUGIN = "feishu-personal"

    def setUp(self):
        super().setUp()
        self.plugin_paths = plugin_store.PluginPaths(self.root / "data", self.ctx.state_dir)
        _install_channel_plugin(self.plugin_paths, plugin_id=self.PLUGIN, channel_id=self.PLUGIN, yields=["feishu"])
        # The plugin's process has run for a minute; nothing here starts one.
        self.managed = SimpleNamespace(
            started_mono=time.monotonic() - 60,
            snapshot=lambda: {"status": "running", "pid_alive": True, "auth_state": "none", "uptime_sec": 60},
        )
        supervisor = SimpleNamespace(paths=self.plugin_paths, get_managed=lambda _pid: self.managed)
        self.app.plugin_manager = SimpleNamespace(paths=self.plugin_paths, supervisor=supervisor)
        self.assertTrue(self.app._attach_channel_plugin(self.PLUGIN, self.ctx))
        self.took = []
        butler = mock.patch.object(self.app.butler, "handle_event",
                                   side_effect=lambda _ctx, event, _owner: self.took.append(event) or True)
        butler.start()
        self.addCleanup(butler.stop)

    def connected(self):
        self.app._on_plugin_notification(self.PLUGIN, "channel.status", {"state": "connected"})

    def feishu(self, mid, text, **fields):
        """The owner's message ``mid`` in the private chat with the bot; where it went (its ledger fate)."""
        self.app.handle_event({"chat_id": "oc_dm", "chat_type": "p2p", "sender_type": "user", "sender_id": "owner",
                               "message_id": mid, "message_type": "text",
                               "content": json.dumps({"text": text}, ensure_ascii=False), **fields}, self.ctx)
        return inbound_ledger.entry(self.ctx.state_dir, mid).get("fate", "")

    def took_ids(self):
        return [event["message_id"] for event in self.took]

    def test_private_chat_card_replies_and_threads_stay_with_the_official_bot(self):
        self.connected()
        remember_topic_message(self.ctx.state_dir, "topic-1", "oc_dm", "om_lead_card")
        self.assertNotEqual(self.feishu("om_dm1", "帮我看看今天的进展"), "yielded")
        # The reply quoting a lead's card that went nowhere (12-09 01:49).
        self.assertNotEqual(self.feishu("om_dm2", "下游同学睡着了，你尝试用这批数据发压一波，测测tpm",
                                        parent_id="om_lead_card", root_id="om_lead_card"), "yielded")
        self.assertNotEqual(self.feishu("om_dm3", "接着做", thread_id="omt_1", root_id="om_lead_card"), "yielded")
        self.assertEqual(self.took_ids(), ["om_dm1", "om_dm2", "om_dm3"])

    def test_a_post_goes_only_to_a_plugin_that_reads_its_command(self):
        self.connected()
        config = self.plugin_paths.plugin_config_file(self.PLUGIN)
        # Up to 1.2 (a web track mode in the config) the plugin reads a post as "[富文本] …" and forwards nothing of it.
        write_json(config, {"web_channel": {"mode": "full", "agent_prefix": "/agent"}})
        self.assertNotEqual(self.feishu("om_po1", "/agent 看看这张图", message_type="post"), "yielded")
        self.assertEqual(self.feishu("om_po2", "/agent 看看这个"), "yielded")
        # From 1.3 (no mode) it reads a post's command as this bot does: leading images skipped, a title first is no command.
        write_json(config, {"web_channel": {"agent_prefix": "/agent"}})
        self.assertEqual(self.feishu("om_po3", "", message_type="post", content="![Image](img_v3_x)/agent 看看这张图"), "yielded")
        self.assertNotEqual(self.feishu("om_po4", "", message_type="post", content="周报\n/agent 总结一下"), "yielded")
        self.assertEqual(self.took_ids(), ["om_po4"])  # om_po1 is the official bot's own /agent, not the butler's.

    def test_a_slash_stop_with_something_official_to_stop_stays(self):
        self.connected()
        remember_topic_message(self.ctx.state_dir, "topic-1", "oc_dm", "om_task_card")
        # In an official topic's thread, or quoting one of its cards: only the official bot can stop that topic.
        self.assertNotEqual(self.feishu("om_st1", "/stop", thread_id="omt_1", root_id="om_task_card"), "yielded")
        self.assertNotEqual(self.feishu("om_st2", "/停止", parent_id="om_task_card", root_id="om_task_card"), "yielded")
        # At the top level while a butler task of its own runs in this chat.
        with mock.patch.object(self.app.runtime.jobs, "family_live", return_value=[object()]):
            self.assertNotEqual(self.feishu("om_st3", "/stop"), "yielded")
        self.assertEqual(self.took_ids(), ["om_st1", "om_st2", "om_st3"])
        # Nothing of the official bot's to stop: the plugin's (its 直答话题 there).
        self.assertEqual(self.feishu("om_st4", "/stop"), "yielded")
        # /agent goes to the plugin even in an official topic's thread, so no request runs twice.
        self.assertEqual(self.feishu("om_st5", "/agent 再查一下", thread_id="omt_1", root_id="om_task_card"), "yielded")

    def test_web_words_to_the_butler_never_yield(self):
        self.connected()
        event = {"message_id": "web-op1", "chat_id": "oc_dm", "chat_type": "p2p", "sender_id": "owner",
                 "sender_type": "user", "message_type": "text", "content": json.dumps({"text": "帮我看看今天的进展"})}
        with mock.patch.object(self.app.butler, "app_for", return_value=object()):
            self.assertEqual(self.app.web_message(event), "")
        self.assertEqual(self.took_ids(), ["web-op1"])
        self.assertEqual(self.app._feishu_yields(self.ctx, {**event, "content": json.dumps({"text": "/agent 查一下"})},
                                                 is_owner=True), "")

    def test_the_echo_of_a_reply_the_plugin_sent_as_the_owner_is_dropped(self):
        self.connected()
        echo = "这是答案第一段\n\n" + AGENT_SIGNATURE
        # The plugin answered the owner's /agent as the owner, in that /agent's thread: Feishu gives the official bot its
        # reply as a message of his too.
        self.assertEqual(self.feishu("om_e1", echo, thread_id="omt_a1", root_id="om_a1", parent_id="om_a1"), "ignored")
        # 2026-12-09: /stop stopped the butler, the plugin's copy found nothing of its own and said so: that must not
        # start the butler again.
        with mock.patch.object(self.app.runtime.jobs, "family_live", return_value=[object()]):
            self.assertNotEqual(self.feishu("om_e2", "/stop"), "yielded")
        self.assertEqual(self.feishu("om_e3", "当前没有在做的事。\n\n" + AGENT_SIGNATURE), "ignored")
        self.assertEqual(inbound_ledger.entry(self.ctx.state_dir, "om_e3")["reason"], "plugin_echo")
        # His own words that paste a reply and go on, or only name the footer, are his.
        self.feishu("om_e4", echo + "\n这段说得对吗？")
        self.feishu("om_e5", "Covey 的尾标是 — 🤖 Covey 这样吗")
        self.feishu("om_e6", "引用这条回复：接着做", parent_id="om_e1", root_id="om_a1")
        self.assertEqual(self.took_ids(), ["om_e2", "om_e4", "om_e5", "om_e6"])
        # The page's words never come from the plugin: one that ends with a pasted footer goes to the butler.
        web = {"message_id": "web-op9", "chat_id": "oc_dm", "chat_type": "p2p", "sender_id": "owner",
               "sender_type": "user", "message_type": "text", "content": json.dumps({"text": echo})}
        with mock.patch.object(self.app.butler, "app_for", return_value=object()):
            self.assertEqual(self.app.web_message(web), "")
        self.assertEqual(self.took_ids()[-1], "web-op9")

    def test_web_words_nothing_took_are_not_shown_as_sent(self):
        event = {"message_id": "web-op2", "chat_id": "oc_dm", "chat_type": "p2p", "sender_id": "owner",
                 "sender_type": "user", "message_type": "text", "content": json.dumps({"text": "帮我看看"})}

        def nobody(_event, ctx, _admitted, _access, message_id):
            inbound_ledger.note(ctx.state_dir, message_id, "yielded")

        with mock.patch.object(self.app.butler, "app_for", return_value=object()), \
                mock.patch.object(self.app, "_route_claimed_event", side_effect=nobody):
            why = self.app.web_message(event)
        self.assertIn("话没有交给管家", why)
        self.assertIn("让给了外部渠道插件", why)

    def test_what_the_plugin_takes_over_yields(self):
        self.connected()
        self.assertEqual(self.feishu("om_a1", "/agent 总结一下这个仓库"), "yielded")
        self.assertEqual(self.feishu("om_a2", "/stop", thread_id="omt_9", root_id="om_not_a_topic"), "yielded")
        self.assertEqual(self.took_ids(), [])
        # A member's /agent in a group is not the owner's: the plugin never forwards it.
        group = {"chat_id": "oc_group", "chat_type": "group", "sender_id": "ou_member", "message_id": "om_g1",
                 "content": json.dumps({"text": "/agent 看看"})}
        self.assertEqual(self.app._feishu_yields(self.ctx, group, is_owner=False), "")
        self.assertEqual(self.app._feishu_yields(self.ctx, {**group, "sender_id": "owner"}, is_owner=True), self.PLUGIN)
        self.assertEqual(self.app._feishu_yields(
            self.ctx, {**group, "sender_id": "owner", "content": json.dumps({"text": "今天群里聊了啥"})}, is_owner=True), "")

    def test_the_plugins_own_prefix_and_mode_decide(self):
        self.connected()
        config = self.plugin_paths.plugin_config_file(self.PLUGIN)
        write_json(config, {"web_channel": {"mode": "full", "agent_prefix": "/ai"}})
        self.assertEqual(self.feishu("om_p1", "/ai 总结一下"), "yielded")
        self.assertNotEqual(self.feishu("om_p2", "/agent 总结一下"), "yielded")
        # Connected in reminders-only mode, it forwards nothing.
        write_json(config, {"web_channel": {"mode": "dirty_hint_only"}})
        self.assertNotEqual(self.feishu("om_p3", "/agent 总结一下"), "yielded")
        self.assertNotEqual(self.feishu("om_p4", "/stop"), "yielded")
        # The old switch with the mode left off means full.
        write_json(config, {"web_channel": {"mode": "off", "enabled": True}})
        self.assertEqual(self.feishu("om_p5", "/agent 总结一下"), "yielded")
        write_json(config, {"web_channel": {"enabled": False}})
        self.assertNotEqual(self.feishu("om_p6", "/agent 总结一下"), "yielded")
        # From 1.3 there is no mode: logged in and connected, it takes /agent, also followed by a colon or comma.
        write_json(config, {"web_channel": {"agent_prefix": "/agent"}})
        self.assertEqual(self.feishu("om_p7", "/agent 总结一下"), "yielded")
        self.assertEqual(self.feishu("om_p8", "/agent：总结一下"), "yielded")
        self.assertEqual(self.feishu("om_p9", "/Agent,总结一下"), "yielded")
        self.assertNotEqual(self.feishu("om_p10", "/agentx 总结一下"), "yielded")

    def test_a_plugin_that_has_not_said_it_is_connected_takes_nothing(self):
        self.assertFalse(self.app.channels.get(self.PLUGIN).status().ready)
        self.assertNotEqual(self.feishu("om_s1", "/agent 总结一下"), "yielded")
        # A report from before the process restarted says nothing about this run.
        self.connected()
        self.managed.started_mono = time.monotonic() + 1e-6  # The process restarted after that report.
        self.assertNotEqual(self.feishu("om_s2", "/agent 总结一下"), "yielded")
        while time.monotonic() <= self.managed.started_mono:
            pass
        self.connected()
        self.assertEqual(self.feishu("om_s3", "/agent 总结一下"), "yielded")

    def test_a_replayed_report_never_sets_back_a_newer_one(self):
        adapter = self.app.channels.get(self.PLUGIN)
        older = time.monotonic()
        adapter.handle_notification("channel.status", {"state": "disconnected"})
        adapter.handle_notification("channel.status", {"state": "connected"}, at=older)
        self.assertEqual(adapter.status().state, "disconnected")

    def test_reattaching_keeps_the_plugins_last_report(self):
        # The report an upgrade's health check heard on the adapter it then replaced.
        self.connected()
        self.app._detach_channel_plugin(self.PLUGIN)
        self.assertTrue(self.app._attach_channel_plugin(self.PLUGIN, self.ctx))
        self.assertTrue(self.app.channels.get(self.PLUGIN).status().ready)
        self.assertEqual(self.feishu("om_r1", "/agent 总结一下"), "yielded")


class DetachedExternalAgentSettlementTest(UnifiedCase):
    """Detached task runners have no plugin channels attached: Bridge settles delivery, reactions and restart IDs."""

    def setUp(self):
        super().setUp()
        self.adapter = _RecordingPlainAdapter("demo")
        self.adapter._caps = dataclasses.replace(self.adapter.capabilities, reactions=True)
        self.reactions: list[tuple[str, str, str]] = []
        self.adapter.react = lambda _t, mid, emoji: self.reactions.append(("+", mid, emoji)) or True
        self.adapter.unreact = lambda _t, mid, emoji: self.reactions.append(("-", mid, emoji)) or True
        self.app.channels.register(self.adapter, priority=80)
        self.app.plain_presenter = PlainPresenter(retry_delays=())
        self.app.runtime.plain_presenter = self.app.plain_presenter
        owner_identity.ensure_local_identity(self.ctx.state_dir)
        self.demo_chat = channel_ids.make_chat_id("demo", "acct-demo", "owner@im.example")
        owner_identity.bind_channel_actor(
            self.ctx.state_dir,
            "demo",
            actor_id="owner@im.example",
            chat_id=self.demo_chat,
        )
        self.app.runtime.access.files.pop(owner_identity.FILE_NAME, None)
        self.adapter.remember_peer(self.demo_chat, "owner@im.example", "acct-demo")

    def _prepare_answer_topic(self, tid: str, raw_msg: str, *, prefix: str = "/agent") -> str:
        canonical_mid = channel_ids.make_message_id("demo", "acct-demo", raw_msg)
        write_topic(
            self.ctx.state_dir,
            {"topic_id": tid},
            topic_id=tid,
            chat_id=self.demo_chat,
            harness_id="claude",
            workdir=str(self.work),
            workspace_name="project",
            root_id=canonical_mid,
            root_message_id=canonical_mid,
            answer_only=True,
            agent_prefix=prefix,
        )
        set_answer_only(self.ctx.state_dir, tid)
        return canonical_mid

    def test_detached_external_agent_authorized_delivery_and_end_reaction_in_after_job(self):
        tid = "444444444444444444444444"
        mid = self._prepare_answer_topic(tid, "7717214866091609105", prefix="/ai")
        child = self.app.apps["claude"]
        job = make_job(
            job_id=201,
            topic_id=tid,
            chat_id=self.demo_chat,
            message_id=mid,
            reply_to_message_id=mid,
            workdir=self.work,
            history_path=self.ctx.state_dir / "topics" / tid / "history.jsonl",
            session_path=self.ctx.state_dir / "topics" / tid / "session_id",
            reply_channel="demo",
            reply_account="acct-demo",
            reply_chat_id=self.demo_chat,
            reply_peer_id="owner@im.example",
        )
        key = job_key(mid, 201)
        _save_job(
            self.ctx.state_dir,
            job,
            backend="claude",
            harness_id="claude",
            workdir=str(self.work),
            history_path=str(job.history_path),
            session_path=str(job.session_path),
            reply_to_message_id=mid,
            status="failed",
            execution_status="done",
            delivery_ok=False,
            delivery_error="channel_unavailable",
            final_text="/ai 这是总结好的认知提炼",
            outbox_version=1,
            outbox_state="pending",
            outbox_attempts=1,
            outbox_next_at=time.time() + 120,
        )
        run_id = str(uuid.uuid4())
        job.bridge_run_id = run_id
        reply_obj = VerifiedRootReply(
            backend="claude",
            run_id=run_id,
            session_id="sess-201",
            boundary=("b1",),
            message_ids=("m1",),
            text="/ai 这是总结好的认知提炼",
            generation=1,
        )
        outcome = ExecutionOutcome(
            status="completed",
            identity_confirmed=True,
            cleanup_confirmed=True,
            protection_confirmed=True,
            resume_allowed=True,
            reply_fingerprint=reply_obj.fingerprint,
        )
        job_ctx = dataclasses.replace(child.harness.context, topic_id=tid, reply_to_message_id=mid)
        observe_verified_reply(job_ctx, job, "claude", reply_obj)
        self.assertTrue(authorize_verified_reply(job_ctx, job, "claude", reply_obj, outcome))

        detached.after_job(self.app, child, job, child.harness.context)

        self.assertEqual(len(self.adapter.sent), 1)
        sent_text = self.adapter.sent[0][2].text
        self.assertIn("这是总结好的认知提炼", sent_text)
        self.assertIn(AGENT_SIGNATURE, sent_text)
        self.assertTrue(sent_text.startswith("\u2060/ai"))
        saved = find_job_record(self.ctx.state_dir, key)
        self.assertEqual(saved["status"], "done")
        self.assertTrue(saved["delivery_ok"])
        self.assertEqual(saved["outbox_state"], "delivered")
        self.assertTrue(saved["plain_reaction_settled"])
        self.assertEqual(self.reactions, [("-", mid, "OnIt"), ("+", mid, "DONE")])

        # Idempotent: running after_job again must not send or react a second time.
        detached.after_job(self.app, child, job, child.harness.context)
        self.assertEqual(len(self.adapter.sent), 1)
        self.assertEqual(len(self.reactions), 2)

    def test_detached_external_agent_failure_and_cancel_deliver_and_settle_reactions(self):
        child = self.app.apps["claude"]
        # Case 1: non-authorized failed turn (e.g. model error/timeout) in detached runner.
        tid_fail = "555555555555555555555555"
        mid_fail = self._prepare_answer_topic(tid_fail, "7717214866091609201")
        job_fail = make_job(
            job_id=202,
            topic_id=tid_fail,
            chat_id=self.demo_chat,
            message_id=mid_fail,
            reply_to_message_id=mid_fail,
            workdir=self.work,
            history_path=self.ctx.state_dir / "topics" / tid_fail / "history.jsonl",
            session_path=self.ctx.state_dir / "topics" / tid_fail / "session_id",
            reply_channel="demo",
            reply_account="acct-demo",
            reply_chat_id=self.demo_chat,
            reply_peer_id="owner@im.example",
        )
        _save_job(
            self.ctx.state_dir,
            job_fail,
            backend="claude",
            harness_id="claude",
            workdir=str(self.work),
            history_path=str(job_fail.history_path),
            session_path=str(job_fail.session_path),
            reply_to_message_id=mid_fail,
            status="failed",
            execution_status="failed",
            delivery_ok=False,
            delivery_error="channel_unavailable",
            final_text="模型网关超时了，请稍后重试",
        )
        detached.after_job(self.app, child, job_fail, child.harness.context)
        self.assertEqual(len(self.adapter.sent), 1)
        self.assertIn("模型网关超时了", self.adapter.sent[0][2].text)
        self.assertTrue(find_job_record(self.ctx.state_dir, job_key(mid_fail, 202))["delivery_ok"])
        self.assertEqual(self.reactions, [("-", mid_fail, "OnIt"), ("+", mid_fail, "CrossMark")])

        # Case 2: owner-cancelled turn removes OnIt without sending error text or CrossMark.
        self.reactions.clear()
        sends_before = len(self.adapter.sent)
        tid_stop = "666666666666666666666666"
        mid_stop = self._prepare_answer_topic(tid_stop, "7717214866091609202")
        job_stop = make_job(
            job_id=203,
            topic_id=tid_stop,
            chat_id=self.demo_chat,
            message_id=mid_stop,
            reply_to_message_id=mid_stop,
            workdir=self.work,
            history_path=self.ctx.state_dir / "topics" / tid_stop / "history.jsonl",
            session_path=self.ctx.state_dir / "topics" / tid_stop / "session_id",
            reply_channel="demo",
            reply_account="acct-demo",
            reply_chat_id=self.demo_chat,
            reply_peer_id="owner@im.example",
        )
        _save_job(
            self.ctx.state_dir,
            job_stop,
            backend="claude",
            harness_id="claude",
            workdir=str(self.work),
            history_path=str(job_stop.history_path),
            session_path=str(job_stop.session_path),
            reply_to_message_id=mid_stop,
            status="cancelled",
            execution_status="cancelled",
            delivery_ok=False,
            delivery_error="channel_unavailable",
            final_text="",
            cancel_requested_by="owner",
        )
        detached.after_job(self.app, child, job_stop, child.harness.context)
        self.assertEqual(len(self.adapter.sent), sends_before)
        self.assertEqual(self.reactions, [("-", mid_stop, "OnIt")])

    def test_subprocess_adapter_raw_message_for_unwraps_after_restart(self):
        adapter = SubprocessChannelAdapter(
            plugin_id="feishu-personal",
            channel_id="feishu-personal",
            supervisor=SimpleNamespace(),
            capabilities=ChannelCapabilities(reactions=True),
        )
        cid = channel_ids.make_message_id("feishu-personal", "7000000001", "7717214866091609105")
        self.assertEqual(adapter.raw_message_for(cid), "7717214866091609105")
        other = channel_ids.make_message_id("other", "1", "999")
        self.assertEqual(adapter.raw_message_for(other), other)

    def test_open_channel_reads_plugin_config_default_model_and_starts_without_launch_card(self):
        paths = plugin_store.PluginPaths(self.root / "data", self.ctx.state_dir)
        plugin_store.ensure_layout(paths)
        _install_channel_plugin(paths, plugin_id="demo-channel", channel_id="demo")
        target_harness = next((name for name in self.app.apps if name != self.app.topics.default), self.app.topics.default)
        plugin_store.write_config(
            paths,
            "demo-channel",
            {
                "web_channel": {"agent_prefix": "/ai"},
                "default_model": {"harness": target_harness, "model": f"{target_harness}-model", "effort": "max"},
            },
        )
        with mock.patch("covey.core.app_manifest.plugin_paths_for", return_value=paths):
            prefix, raw_model = self.app.agent_command._channel_plugin_settings(self.ctx.state_dir, "demo")
            self.assertEqual(prefix, "/ai")
            self.assertEqual(raw_model, {"harness": target_harness, "model": f"{target_harness}-model", "effort": "max"})

            self.app.handle_channel_event(_demo_event("/ai 帮我总结一下", raw_msg="m-cfg-1"), self.ctx)

        for app in self.app.apps.values():
            self.assertEqual(app.submission.selection_card.call_count, 0)
        queued = []
        while not self.app.runtime.jobs.queue.empty():
            queued.append(self.app.runtime.jobs.queue.get_nowait())
        self.assertEqual(len(queued), 1)
        job = queued[0]
        self.assertEqual(job.harness_id, target_harness)
        self.assertEqual(job.model, f"{target_harness}-model")
        self.assertEqual(job.effort, "max")
        topic_data = load_topic(self.ctx.state_dir, job.topic_id)
        self.assertTrue(topic_data.get("answer_only"))
        self.assertTrue(topic_data.get("workspace_locked"))
        self.assertTrue(topic_data.get("harness_locked"))
        self.assertEqual(topic_data.get("agent_prefix"), "/ai")
        self.assertEqual(self.reactions, [("+", "m-cfg-1", "OnIt")])


if __name__ == "__main__":
    unittest.main()
