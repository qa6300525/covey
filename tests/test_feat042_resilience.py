"""W52 W2-A (FEAT-042 裁剪版) 韧性加固与出站防毒回归测试。

覆盖四项手工移植点：
1. 日志满盘/配额毒 inode 自愈与句柄安全关闭（logs/process/state/manager/down_notice/unified/runner_spawn/connections）
2. 健康检查线程遇瞬态 OSError 不永久退出（service/boot.py）
3. 出站序列化路径剥离 NUL 字节 \\x00（core/web_sync.py、app/web_push_client.py 适配 T378 fast_json）
4. start_over_hot() 继承 marks/board_due 防止慢盘自激重扫（app/web_sync.py）
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import runner_spawn, unified, web_push_client, web_sync as app_web_sync
from covey.core import fast_json, logs, process, state, web_sync
from covey.feishu import connections
from covey.service import boot, down_notice, manager


class PoisonedInodeAndDiskFullTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_line_log_heals_poisoned_inode_on_edquot_and_enospc(self):
        for label, code, text, on_write in (
            ("edquot_close", errno.EDQUOT, "Disk quota exceeded", False),
            ("enospc_write", errno.ENOSPC, "No space left on device", True),
        ):
            with self.subTest(case=label):
                target = self.root / label / "relay.log"
                log = logs.line_log(target, max_bytes=1024 * 1024, keep=2, live=not on_write)
                log("seed")
                poisoned_ino = target.stat().st_ino

                real_open = os.open
                real_write = os.write
                real_close = os.close
                fd_inos: dict[int, int] = {}

                def fake_open(path, *args, **kwargs):
                    fd = real_open(path, *args, **kwargs)
                    if os.fsdecode(path) == str(target):
                        fd_inos[fd] = os.fstat(fd).st_ino
                    return fd

                def fake_write(fd, data):
                    if on_write and fd_inos.get(fd) == poisoned_ino:
                        raise OSError(code, text)
                    return real_write(fd, data)

                def fake_close(fd):
                    ino = fd_inos.pop(fd, None)
                    real_close(fd)
                    if not on_write and ino == poisoned_ino:
                        raise OSError(code, text)

                with mock.patch.object(logs.os, "open", side_effect=fake_open), \
                        mock.patch.object(logs.os, "write", side_effect=fake_write), \
                        mock.patch.object(logs.os, "close", side_effect=fake_close):
                    log("after-heal")

                self.assertNotEqual(target.stat().st_ino, poisoned_ino)
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
                self.assertIn("after-heal", target.read_text(encoding="utf-8"))
                archives = list(target.parent.glob("relay.log.quota-*"))
                self.assertEqual(len(archives), 1)
                self.assertEqual(archives[0].stat().st_ino, poisoned_ino)

    def test_log_to_heals_poisoned_inode_on_quota_close_error(self):
        target = self.root / "bridge.log"
        target.write_text("old\n", encoding="utf-8")
        poisoned_ino = target.stat().st_ino
        real_open = os.open
        real_close = os.close
        fd_inos: dict[int, int] = {}
        duped: list[int] = []

        def fake_open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if os.fsdecode(path) == str(target):
                fd_inos[fd] = os.fstat(fd).st_ino
            return fd

        def fake_fcntl(fd, cmd, arg):
            new_fd = os.dup(fd)
            if fd in fd_inos:
                fd_inos[new_fd] = fd_inos[fd]
            return new_fd

        def fake_close(fd):
            ino = fd_inos.pop(fd, None)
            real_close(fd)
            if ino == poisoned_ino:
                raise OSError(errno.EDQUOT, "Disk quota exceeded")

        def fake_dup2(src, dst):
            duped.append(dst)
            return dst

        with mock.patch.object(process.os, "open", side_effect=fake_open), \
                mock.patch.object(process.fcntl, "fcntl", side_effect=fake_fcntl), \
                mock.patch.object(process.os, "close", side_effect=fake_close), \
                mock.patch.object(process.os, "dup2", side_effect=fake_dup2):
            process.log_to(target)

        self.assertNotEqual(target.stat().st_ino, poisoned_ino)
        self.assertEqual(len(list(target.parent.glob("bridge.log.quota-*"))), 1)
        self.assertIn(1, duped)
        self.assertIn(2, duped)

    def test_open_log_fd_fallback_devnull_and_swallow_close_error(self):
        missing_parent = self.root / "file-as-dir"
        missing_parent.write_text("x", encoding="utf-8")
        with process.open_log_fd(missing_parent / "child.log") as fd:
            self.assertEqual(fd, subprocess.DEVNULL)

        target = self.root / "ok.log"
        real_close = os.close
        closed = []

        def failing_close(fd):
            closed.append(fd)
            real_close(fd)
            raise OSError(errno.EDQUOT, "Disk quota exceeded")

        with mock.patch.object(process.os, "close", side_effect=failing_close):
            with process.open_log_fd(target) as fd:
                self.assertIsInstance(fd, int)
                self.assertGreaterEqual(fd, 0)
        self.assertEqual(len(closed), 1)

    def test_rotate_stream_log_replaces_inode_and_rebinds_stdout(self):
        target = self.root / "stream.log"
        target.write_bytes(b"x" * 128)
        old_ino = target.stat().st_ino
        old_stat = os.stat(target)
        duped: list[int] = []

        def fake_fstat(num):
            return old_stat if num == 1 else os.stat(self.root)

        with mock.patch.object(logs.os, "fstat", side_effect=fake_fstat), \
                mock.patch.object(logs.os, "dup2", side_effect=lambda src, dst: duped.append(dst) or dst):
            rotated = logs.rotate_stream_log(target, max_bytes=64, keep=3)

        self.assertTrue(rotated)
        self.assertNotEqual(target.stat().st_ino, old_ino)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertTrue(Path(f"{target}.1").is_file())
        self.assertEqual(duped, [1])

    def test_atomic_write_bytes_closes_fd_when_fchmod_fails(self):
        target = self.root / "record.json"
        closed: list[int] = []
        real_close = os.close

        def spy_close(fd):
            closed.append(fd)
            return real_close(fd)

        with mock.patch.object(state, "_UMASK", None), \
                mock.patch.object(state.os, "fchmod", side_effect=OSError(errno.EDQUOT, "Disk quota exceeded")), \
                mock.patch.object(state.os, "close", side_effect=spy_close):
            with self.assertRaises(OSError):
                state.atomic_write_bytes(target, b"{}", notify=False)

        self.assertEqual(len(closed), 1)
        self.assertEqual(list(self.root.glob(".record.json.*")), [])

    def test_manager_rotate_failure_never_skips_health_check(self):
        mgr = manager.Manager(self.root / "svc")
        status_path = self.root / "svc" / "status.json"
        status_path.parent.mkdir(parents=True, exist_ok=True)
        identity = {"pid": os.getpid(), "start_ticks": "1", "boot_id": "b"}
        manifest = {"log": str(self.root / "bridge.log"), "health_timeout": 120}
        status = {"status": "running", "started_at": time.time()}
        health_payload = {"status": "ready", "process": identity}

        with mock.patch.object(manager, "rotate_live", side_effect=OSError(errno.EDQUOT, "Disk quota exceeded")), \
                mock.patch.object(manager, "query", return_value=health_payload) as q_mock, \
                mock.patch.object(manager, "save"), \
                mock.patch.object(manager, "say") as say_mock:
            mgr._check_running(manifest, "k1", status_path, status, identity, time.time())

        q_mock.assert_called_once()
        self.assertEqual(status["health"], health_payload)
        self.assertTrue(any("log rotate failed" in call.args[0] for call in say_mock.call_args_list))

    def test_down_notice_detects_edquot_and_enospc_hints(self):
        hint_err = down_notice.storage_failure_hint(failed="OSError: [Errno 122] Disk quota exceeded")
        self.assertIn("EDQUOT", hint_err)
        text = down_notice.down_text(down_notice.ERROR, {}, "OSError: [Errno 122] Disk quota exceeded", 180, storage_hint=hint_err)
        self.assertIn("磁盘配额已满（EDQUOT）", text)
        self.assertIn("清理磁盘空间或检查配额", text)

        state_dir = self.root / "state"
        state_dir.mkdir()
        (state_dir / "bridge-console.log").write_text(
            "Traceback (most recent call last):\nOSError: [Errno 28] No space left on device\n",
            encoding="utf-8",
        )
        hint_log = down_notice.storage_failure_hint(state_dir=state_dir, since=time.time() - 10)
        self.assertIn("ENOSPC", hint_log)

    def test_unified_init_target_skips_unchanged_and_tolerates_metadata_quota_error(self):
        state_dir = self.root / "bridge-state"
        state_dir.mkdir()
        identity_path = state_dir / "bot-identity.json"
        persisted = {
            "app_id": "cli_test123",
            "owner": "ou_owner1",
            "profile": "default",
            "schema_version": 1,
            "bot_open_id": "ou_bot1",
            "owner_name": "OldName",
        }
        identity_path.write_text(json.dumps(persisted), encoding="utf-8")

        app = object.__new__(unified.UnifiedBridgeApp)
        app.expected_app_id = ""
        app.owner = ""
        app.pairing_file = None
        logged: list[str] = []
        app.runtime = SimpleNamespace(
            owner_open_id="",
            access=SimpleNamespace(identify=lambda **kwargs: None),
            log=logged.append,
        )
        app.bot_open_id = lambda ctx: "ou_bot1"
        ctx = SimpleNamespace(state_dir=state_dir, profile="default")

        # 1) Unchanged binding does not even call write_json.
        same_status = {
            "appId": "cli_test123",
            "verified": True,
            "identities": {"user": {"openId": "ou_owner1", "status": "ready", "userName": "OldName"}},
        }
        with mock.patch.object(unified, "run_json", return_value=same_status), \
                mock.patch.object(unified, "write_json", side_effect=AssertionError("must not rewrite")):
            app.init_target(ctx)

        # 2) Metadata-only change (owner_name) tolerates EDQUOT and keeps persisted binding.
        changed_name_status = {
            "appId": "cli_test123",
            "verified": True,
            "identities": {"user": {"openId": "ou_owner1", "status": "ready", "userName": "NewName"}},
        }
        with mock.patch.object(unified, "run_json", return_value=changed_name_status), \
                mock.patch.object(unified, "write_json", side_effect=OSError(errno.EDQUOT, "Disk quota exceeded")):
            app.init_target(ctx)
        self.assertTrue(any("bot-identity.json update skipped" in line for line in logged))

    def test_runner_spawn_uses_open_log_fd_fallback(self):
        run_dir = self.root / "run-1"
        run_dir.mkdir()
        runtime = SimpleNamespace(script_path=str(Path(__file__).resolve()))
        fake_proc = mock.MagicMock()
        fake_proc.wait.return_value = 0

        @contextlib.contextmanager
        def fake_open_log_fd(_path):
            yield subprocess.DEVNULL

        with mock.patch.object(runner_spawn, "open_log_fd", side_effect=fake_open_log_fd), \
                mock.patch.object(runner_spawn.subprocess, "Popen", return_value=fake_proc) as popen_mock:
            proc, _ = runner_spawn._spawn(runtime, run_dir)
        self.assertIs(proc, fake_proc)
        self.assertEqual(popen_mock.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(popen_mock.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_connections_bus_sample_ignores_rotate_live_oserror(self):
        apps = [{"running": True, "pid": os.getpid(), "app_id": "cli_abc123", "consumers": []}]
        identity = {"pid": os.getpid(), "start_ticks": "1", "boot_id": "b"}
        with mock.patch.object(connections, "event_status_apps", return_value=apps), \
                mock.patch.object(connections, "process_identity", return_value=identity), \
                mock.patch.object(connections.subprocess, "run", side_effect=FileNotFoundError), \
                mock.patch.object(connections, "rotate_live", side_effect=OSError(errno.EDQUOT, "Disk quota exceeded")):
            sample = connections.bus_sample("default", os.getpid())
        self.assertEqual(sample["status"], "receiving")


class BootHealthServeResilienceTests(unittest.TestCase):
    def test_serve_survives_transient_accept_snapshot_and_close_errors(self):
        stop = threading.Event()
        logged: list[str] = []
        sent: list[bytes] = []

        class _FakeConn:
            def __init__(self, *, fail_close=False):
                self.fail_close = fail_close
                self.closed = False

            def settimeout(self, _t):
                pass

            def sendall(self, data):
                sent.append(data)

            def close(self):
                self.closed = True
                if self.fail_close:
                    raise OSError(errno.EIO, "close failed")

        conn_bad_snap = _FakeConn(fail_close=True)
        conn_ok = _FakeConn()
        events = [
            OSError(errno.EMFILE, "Too many open files"),
            (conn_bad_snap, None),
            (conn_ok, None),
        ]

        class _FakeSock:
            def listen(self, _n):
                pass

            def settimeout(self, _t):
                pass

            def fileno(self):
                return 42

            def accept(self):
                if events:
                    item = events.pop(0)
                    if isinstance(item, BaseException):
                        raise item
                    return item
                stop.set()
                raise socket.timeout()

        snap_calls = [0]

        def snapshot():
            snap_calls[0] += 1
            if snap_calls[0] == 1:
                raise RuntimeError("boom")
            return {"status": "ready", "ok": True}

        with mock.patch.object(boot, "_peer_uid", return_value=os.getuid()):
            boot.serve(_FakeSock(), snapshot, stop, log=logged.append)

        self.assertEqual(len(sent), 1)
        self.assertEqual(json.loads(sent[0].decode()), {"status": "ready", "ok": True})
        self.assertTrue(conn_bad_snap.closed)
        self.assertTrue(conn_ok.closed)
        self.assertTrue(any("health accept failed" in m for m in logged))
        self.assertTrue(any("health snapshot failed" in m for m in logged))
        self.assertTrue(any("health connection close failed" in m for m in logged))

    def test_serve_3arg_retries_after_transient_accept_oserror(self):
        stop = threading.Event()
        sent: list[bytes] = []

        class _FakeConn:
            def settimeout(self, _t):
                pass

            def sendall(self, data):
                sent.append(data)

            def close(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        events = [OSError(errno.EMFILE, "Too many open files"), (_FakeConn(), None)]

        class _FakeSock:
            def listen(self, _n):
                pass

            def settimeout(self, _t):
                pass

            def fileno(self):
                return 42

            def accept(self):
                if events:
                    item = events.pop(0)
                    if isinstance(item, BaseException):
                        raise item
                    return item
                stop.set()
                raise socket.timeout()

        with mock.patch.object(boot, "_peer_uid", return_value=os.getuid()):
            boot.serve(_FakeSock(), lambda: {"status": "ready"}, stop)

        self.assertEqual(len(sent), 1)
        self.assertEqual(json.loads(sent[0].decode()), {"status": "ready"})


class OutboundNulAndStartOverHotTests(unittest.TestCase):
    def test_core_web_sync_strip_nul_and_item_rev(self):
        raw_data = {"body": "a\x00b", "nested": ["x\x00y", ("p\x00q", 1)], "k\x00ey": "v\x00al", "lit": r"\u0000"}
        built = web_sync.item("turn", "k\x001", raw_data)
        wire = fast_json.dumps_bytes(built)
        self.assertNotIn(b"\x00", wire)
        self.assertEqual(built["key"], "k1")
        self.assertEqual(built["data"], {"body": "ab", "nested": ["xy", ("pq", 1)], "key": "val", "lit": r"\u0000"})
        self.assertEqual(built["rev"], web_sync.rev(built["data"]))

        clean = {"body": "plain", "escaped": r"\u0000", "items": [1, 2]}
        self.assertIs(web_sync.strip_nul(clean), clean)

    def test_web_push_client_strips_nul_at_http_boundary_with_fast_json(self):
        cfg = SimpleNamespace(base_url="https://example.invalid", key="secret-token", direct=False)
        captured: list[bytes] = []

        class _Resp:
            headers = {}

            def read(self):
                return b'{"ok":true}'

        def fake_send(_opener, _method, _url, payload, _headers, _timeout):
            captured.append(payload)
            return 200, _Resp()

        client = web_push_client.Client()
        client.settings = lambda: cfg
        client.opener = object()
        # Ensure T378 invariant: no post_lock restored on Client.
        self.assertFalse(hasattr(client, "post_lock"))

        with mock.patch.object(web_push_client.http_upstream, "send", side_effect=fake_send):
            client.request("POST", "/sync/ack", {"op_id": "op1", "message": "bad\x00msg"})
            client.request("POST", "/sync/ack", {"op_id": "op1b", "message": "bad\x00msg", "lit": r"\u0000"})

        self.assertEqual(len(captured), 2)
        self.assertNotIn(b"\\u0000", captured[0])
        self.assertEqual(json.loads(captured[0].decode("utf-8")), {"op_id": "op1", "message": "badmsg"})
        self.assertEqual(json.loads(captured[1].decode("utf-8")), {"op_id": "op1b", "message": "badmsg", "lit": r"\u0000"})

        # Literal 6-char "\u0000" without real NUL must not trigger a second dumps_bytes.
        with mock.patch.object(web_push_client.http_upstream, "send", side_effect=fake_send), \
                mock.patch.object(fast_json, "dumps_bytes", wraps=fast_json.dumps_bytes) as dumps_spy:
            client.request("POST", "/sync/ack", {"op_id": "op2", "message": r"literal \u0000 text"})
        self.assertEqual(dumps_spy.call_count, 1)
        self.assertEqual(json.loads(captured[-1].decode("utf-8"))["message"], r"literal \u0000 text")

    def test_start_over_hot_carries_marks_and_board_due(self):
        shared = app_web_sync.Shared()
        old = app_web_sync.Collector(SimpleNamespace(), None, None, None, shared=shared)
        old.marks = frozenset({"running"})
        old.board_due = False
        old.hot = {"t1"}
        old.left = {"t2"}
        old.projects_due = False
        old.projects_left = {"p1"}

        sync = object.__new__(app_web_sync.WebSync)
        sync.env = SimpleNamespace()
        sync.runtime = SimpleNamespace(log=lambda _m: None)
        sync.images = None
        sync.shared = shared
        sync.collector = old

        sync.start_over_hot()
        fresh = sync.collector
        self.assertIsNot(fresh, old)
        self.assertEqual(fresh.marks, frozenset({"running"}))
        self.assertFalse(fresh.board_due)
        self.assertEqual(fresh.hot, {"t1"})

        # Stuck inside read_board with an existing shared board: do not force immediate rescan.
        fresh.board_due = True
        fresh.board = {"t1": "running"}
        sync.start_over_hot()
        fresh2 = sync.collector
        self.assertFalse(fresh2.board_due)
        self.assertEqual(fresh2.board, {"t1": "running"})

        # Cold start (no shared board yet): replacement must keep board_due=True.
        fresh2.board_due = True
        fresh2.board = None
        sync.start_over_hot()
        self.assertTrue(sync.collector.board_due)


if __name__ == "__main__":
    unittest.main()
