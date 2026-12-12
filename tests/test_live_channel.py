"""The 本机实时通道's socket and messages (core/live_channel.py): off unless asked for, never waiting, checked."""
import json
import os
from pathlib import Path
import socket
import stat
import tempfile
import time
import unittest
from unittest import mock

from covey.core import live_channel as live
from covey.core.process import service_key


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class LiveChannelCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        self.state = self.root / "state"
        self.state.mkdir()
        self.locks = self.root / "lr"
        env = {k: v for k, v in os.environ.items() if not k.endswith(("LIVE_CHANNEL", "LOCK_ROOT"))}
        env.update(COVEY_LIVE_CHANNEL="1", COVEY_LOCK_ROOT=str(self.locks))
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(live.reset)

    def receiver(self):
        receiver = live.Receiver(self.state).bind()
        self.addCleanup(receiver.close)
        return receiver

    def drain(self, receiver, timeout=0.2):
        got = []
        while (one := receiver.receive(timeout)) is not None:
            got.append(one)
        return got


class SwitchTest(LiveChannelCase):
    def test_off_without_the_switch_or_without_a_lock_root(self):
        os.environ.pop("COVEY_LIVE_CHANNEL")
        self.assertTrue(live.enabled())  # Auto-enabled whenever COVEY_LOCK_ROOT is set.
        os.environ.pop("COVEY_LOCK_ROOT")
        self.assertFalse(live.enabled())
        self.assertIsNone(live.connect(self.state))
        live.wrote(self.state / "jobs", "a.json", b"{}")  # No role: returns at once.
        self.assertIsNone(live.sender())
        self.assertFalse(self.locks.exists())

    def test_the_old_spelling_turns_it_on_too(self):
        os.environ.pop("COVEY_LIVE_CHANNEL")
        os.environ["LARK_BRIDGE_LIVE_CHANNEL"] = "1"
        self.assertTrue(live.enabled())

    def test_the_key_is_the_service_key_and_the_socket_is_in_the_lock_root(self):
        self.assertEqual(live.state_key(self.state), service_key(self.state))
        self.assertEqual(live.address(self.state), self.locks / f"live-{service_key(self.state)}.sock")


class SocketTest(LiveChannelCase):
    def test_the_socket_is_private_and_goes_with_its_receiver(self):
        receiver = self.receiver()
        info = os.lstat(receiver.path)
        self.assertTrue(stat.S_ISSOCK(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.locks).st_mode), 0o700)
        receiver.close()
        self.assertFalse(receiver.path.exists())

    def test_a_stale_socket_is_replaced_and_anything_else_refused(self):
        path = live.address(self.state)
        self.receiver().close()
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        with live.reachable(path) as target:
            stale.bind(target)
        stale.close()  # Left behind, as by a Bridge that died.
        self.assertTrue(path.exists())
        self.receiver()
        live.Receiver(self.state)  # A second object only; the first still owns the file.
        other = self.root / "other"
        other.mkdir(mode=0o700)
        (other / "x.sock").write_text("not a socket")
        with self.assertRaises(ValueError):
            live.Receiver(self.state, path=other / "x.sock").bind()
        self.assertEqual((other / "x.sock").read_text(), "not a socket")

    def test_a_long_path_goes_through_the_folder(self):
        deep = self.root / ("d" * 60) / ("e" * 60)
        deep.mkdir(parents=True, mode=0o700)
        os.chmod(deep.parent, 0o700)
        path = deep / "live-x.sock"
        receiver = live.Receiver(self.state, path=path).bind()
        self.addCleanup(receiver.close)
        sender = live.Sender(self.state, path=path)
        self.addCleanup(sender.close)
        self.assertTrue(sender.send({"t": "run", "key": "k1", "what": "done", "m": 1}))
        header, _, pid = receiver.receive(1)
        self.assertEqual((header["t"], header["what"], pid), ("run", "done", os.getpid()))


class SendTest(LiveChannelCase):
    def test_a_record_goes_with_its_revision_and_bytes(self):
        receiver = self.receiver()
        sender = live.Sender(self.state)
        self.addCleanup(sender.close)
        data = json.dumps({"status": "running", "revision": 7}).encode()
        sender.record("jobs", "om_1.json", data, 42)
        header, body, pid = receiver.receive(1)
        self.assertEqual((header["t"], header["f"], header["r"], header["rev"], header["m"]), ("rec", "jobs", "om_1.json", 7, 42))
        self.assertEqual((body, pid), (data, os.getpid()))

    def test_with_no_bridge_nothing_waits_and_the_newest_of_each_record_is_kept(self):
        clock = Clock()
        sender = live.Sender(self.state, clock=clock)
        self.addCleanup(sender.close)
        begun = time.monotonic()
        for revision in (1, 2, 3):
            sender.record("jobs", "a.json", json.dumps({"revision": revision}).encode(), revision)
        sender.record("questions", "q.json", b"{}", 4)
        self.assertLess(time.monotonic() - begun, 0.5)
        self.assertEqual(list(sender.pending), [("rec", "jobs", "a.json"), ("rec", "questions", "q.json")])
        self.locks.mkdir(mode=0o700, exist_ok=True)
        receiver = self.receiver()
        sender.trace("k", 0, 5, False, b"line\n")  # Within BACKOFF: not tried, and a trace line is not kept.
        self.assertEqual(sender.dropped, 1)
        clock.now += live.BACKOFF + 0.1
        sender.run("k", "done")
        got = [(h["t"], h.get("r") or h.get("what"), h.get("rev")) for h, _, _ in self.drain(receiver)]
        self.assertEqual(got, [("rec", "a.json", 3), ("rec", "q.json", None), ("run", "done", None)])

    def test_a_full_socket_never_waits_and_flush_sends_what_was_kept(self):
        receiver = self.receiver()
        sender = live.Sender(self.state)
        self.addCleanup(sender.close)
        body = b"x" * 20000
        slowest = 0.0
        for index in range(240):  # 4.8 MB: past the sender's buffer (SNDBUF, doubled by the kernel)
            begun = time.monotonic()
            sender.record("jobs", f"j{index % 20}.json", json.dumps({"revision": index, "pad": body.decode()}).encode(), index)
            slowest = max(slowest, time.monotonic() - begun)
        self.assertLess(slowest, 0.2)
        self.assertTrue(sender.pending)
        latest = {}
        for header, _, _ in self.drain(receiver, 0.05):
            latest[header["r"]] = max(latest.get(header["r"], -1), header["rev"])
        self.assertTrue(sender.flush(2))
        for header, _, _ in self.drain(receiver, 0.05):
            latest[header["r"]] = max(latest.get(header["r"], -1), header["rev"])
        self.assertEqual(latest, {f"j{n}.json": 220 + n for n in range(20)})

    def test_flush_gives_up_at_once_with_no_bridge(self):
        sender = live.Sender(self.state)
        self.addCleanup(sender.close)
        sender.run("k", "exit")
        begun = time.monotonic()
        self.assertFalse(sender.flush(5))
        self.assertLess(time.monotonic() - begun, 1)

    def test_a_large_message_goes_in_parts(self):
        receiver = self.receiver()
        sender = live.Sender(self.state)
        self.addCleanup(sender.close)
        data = json.dumps({"revision": 1, "pad": "y" * 300_000}).encode()
        sender.record("jobs", "big.json", data, 1)
        header, body, _ = receiver.receive(1)
        self.assertEqual((header["r"], body), ("big.json", data))
        self.assertFalse(sender.send({"t": "run", "key": "k", "what": "done", "m": 1}, b"z" * (live.MAX_PACKET + 1)))

    def test_parts_not_all_in_are_dropped(self):
        clock = Clock()
        assembler = live.Assembler(clock)
        parts = live.split(b"a" * (3 * live.CHUNK), 9)
        self.assertEqual(len(parts), 4)
        for data in parts[:3]:
            header, body = live.unpack(data)
            self.assertIsNone(assembler.add(1, header, body))
        clock.now += live.PART_TTL + 1
        header, body = live.unpack(parts[3])
        self.assertIsNone(assembler.add(1, header, body))  # Its group was dropped: this starts a new one.
        with self.assertRaises(ValueError):
            assembler.add(1, {"id": 1, "i": 5, "of": 2}, b"")

    def test_resync_sends_the_last_record_and_checkpoint_again(self):
        receiver = self.receiver()
        sender = live.Sender(self.state)
        self.addCleanup(sender.close)
        sender.record("jobs", "a.json", b'{"revision": 2}', 5)
        sender.checkpoint("a", "/abs/checkpoints/a.json", (1, 2, 3), b'{"phase": "p"}', 6)
        self.drain(receiver, 0.05)
        sender.resync("a")
        got = [(h["t"], h.get("m")) for h, _, _ in self.drain(receiver)]
        self.assertEqual(got[0][0], "hello")
        self.assertEqual(sorted(got[1:]), [("cp", 6), ("rec", 5)])


class CheckTest(LiveChannelCase):
    def test_what_is_not_a_message_of_this_state_directory_is_refused_and_counted(self):
        receiver = self.receiver()
        raw = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(raw.close)
        good = {"v": 1, "k": receiver.key, "p": 1, "n": 1, "m": 1}
        bad = [b"nonsense",
               live.pack({**good, "v": 2, "t": "run", "key": "k", "what": "done"}),
               live.pack({**good, "k": "0" * 24, "t": "run", "key": "k", "what": "done"}),
               live.pack({**good, "t": "nope"}),
               live.pack({**good, "t": "rec", "f": "topics", "r": "a.json", "rev": 1}),
               live.pack({**good, "t": "rec", "f": "jobs", "r": "../a.json", "rev": 1}),
               live.pack({**good, "t": "rec", "f": "jobs", "r": ".journal", "rev": 1}),
               live.pack({**good, "t": "trace", "key": "k", "s": 5, "e": 1, "full": False}),
               live.pack({**good, "t": "cp", "key": "k", "path": "relative.json"}),
               live.pack({**good, "t": "run", "key": "../k", "what": "done"})]
        with live.reachable(receiver.path) as target:
            for data in bad:
                raw.sendto(data, target)
            raw.sendto(live.pack({**good, "t": "run", "key": "k", "what": "done"}), target)
        got = self.drain(receiver)
        self.assertEqual([h["what"] for h, _, _ in got], ["done"])
        self.assertEqual(sum(receiver.refused.values()), len(bad))
        self.assertEqual(receiver.refused["format"], 1)

    def test_another_users_datagram_is_refused(self):
        receiver = self.receiver()
        sender = live.Sender(self.state)
        self.addCleanup(sender.close)
        sender.run("k", "done")
        with mock.patch.object(live.os, "geteuid", return_value=os.geteuid() + 1):
            self.assertIsNone(receiver.receive(0.2))
        self.assertEqual(receiver.refused["uid"], 1)


class RoleTest(LiveChannelCase):
    def test_the_bridge_takes_its_own_writes_of_its_state_directory_only(self):
        seen = []
        live.serve_local(self.state, lambda *args: seen.append(args))
        live.wrote(self.state / "jobs", "a.json", b'{"revision": 1}')
        live.wrote(self.state / "topics", "a.json", b"{}")
        live.wrote(self.root / "other" / "jobs", "a.json", b"{}")
        self.assertEqual([(folder, name, data) for folder, name, data, _ in seen], [("jobs", "a.json", b'{"revision": 1}')])

    def test_a_runner_sends_its_writes_and_a_failing_send_never_raises(self):
        receiver = self.receiver()
        sender = live.connect(self.state)
        self.assertIsNotNone(sender)
        live.wrote(self.state / "held-notes", "n.json", b'{"a": 1}')
        live.wrote(self.state / "checkpoints", "n.json", b"{}")
        header, body, _ = receiver.receive(1)
        self.assertEqual((header["f"], header["r"], header["rev"], body), ("held-notes", "n.json", None, b'{"a": 1}'))
        self.assertIsNone(receiver.receive(0.1))
        with mock.patch.object(sender, "record", side_effect=RuntimeError("boom")):
            live.wrote(self.state / "jobs", "a.json", b"{}")


if __name__ == "__main__":
    unittest.main()
