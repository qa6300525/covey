"""Process-shared persistent local helper for running real ``device_shim.py`` one-shot commands in tests.

Spawns at most ONE warm Python helper subprocess per test process (restarted only on crash/timeout)
and dispatches one-shot commands (``hello``, ``ls``, ``stat``, ``get``, ``put``, ``status``,
``send``, ``stop``, ``reap``, ``gc``, ``exec``) over framed stdin/stdout pipes using the exact
``device_shim.COMMANDS`` handlers and ``Wire`` protocol under each device's exact ``env``.

All filesystem checks on the device's ``HOME`` happen strictly inside the helper subprocess so
hub-side audit hooks (e.g. ``test_device_files``) never observe hub access to device paths.
The helper restores its own environment to a clean baseline after every call, so its live
``environ`` never retains a test device's ``HOME`` after a call returns. Standard library only.
"""
from __future__ import annotations

import atexit
import contextlib
import json
import os
import select
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

FAST_COMMANDS = frozenset({"hello", "ls", "stat", "get", "put", "status", "send", "stop", "reap", "gc", "exec"})

_HELPER_CODE = r"""
import contextlib, hashlib, importlib.util, io, json, os, sys, traceback

base_env = os.environ.copy()
loaded_by_sha = {}

def load_shim(shim_path: str, expected_sha: str):
    try:
        with open(shim_path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    sha = hashlib.sha256(data).hexdigest()
    if expected_sha and sha != expected_sha:
        return None
    mod = loaded_by_sha.get(sha)
    if mod is None:
        spec = importlib.util.spec_from_file_location("device_shim_live_" + sha[:12], shim_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        loaded_by_sha[sha] = mod
    mod.__file__ = shim_path
    return mod

proto_in = sys.stdin.buffer
proto_out = sys.stdout.buffer

def read_exact(n: int) -> bytes:
    chunks = []
    left = n
    while left > 0:
        part = proto_in.read(left)
        if not part:
            raise EOFError
        chunks.append(part)
        left -= len(part)
    return b"".join(chunks)

while True:
    header = proto_in.readline()
    if not header:
        break
    meta = json.loads(header.decode("utf-8"))
    if meta.get("op") == "quit":
        break
    cmd = meta["cmd"]
    payload = read_exact(meta["len"])
    shim_path = meta["shim_path"]
    expected_sha = meta.get("expected_sha") or ""
    req_env = meta["env"]
    mod = load_shim(shim_path, expected_sha)
    if mod is None:
        proto_out.write(b'{"fallback":true}\n')
        proto_out.flush()
        continue

    class BufWire(mod.Wire):
        def __init__(self, data: bytes):
            self.buf = bytearray(data)
            self.scanned = 0
            self.eof = True
            self.out = io.BytesIO()

        def fill(self, timeout):
            return True

    wire = BufWire(payload)
    err_buf = io.StringIO()
    request_id = None
    os.environ.clear()
    os.environ.update(req_env)
    try:
        with contextlib.redirect_stderr(err_buf):
            wire.send({"k": "hi", "proto": mod.PROTO, "shim": mod.own_id()})
            line = wire.line(timeout=30)
            if line is None and wire.buf:
                line = bytes(wire.buf)
            try:
                req = json.loads(line.decode("utf-8")) if line else {}
            except ValueError:
                raise mod.Fail("bad_request", "the request is not JSON")
            if not isinstance(req, dict):
                raise mod.Fail("bad_request", "the request must be a JSON object")
            request_id = req.get("id")
            if req.get("cmd") not in (None, cmd):
                raise mod.Fail("bad_request", "cmd %r does not match the command line %r" % (req.get("cmd"), cmd))
            if cmd not in mod.COMMANDS:
                raise mod.Fail("bad_request", "unknown command %r" % cmd)
            answer = mod.COMMANDS[cmd](req, wire)
            if isinstance(answer, mod.Raw):
                wire.write(mod.encode(answer.header).rstrip(b"\n") + b"\n" + answer.body + b"\n")
            elif answer is not None:
                wire.send(dict(answer, ok=True, id=request_id))
    except mod.Fail as exc:
        with contextlib.suppress(mod.Gone):
            wire.send({"ok": False, "id": request_id, "err": exc.code, "msg": exc.msg})
    except mod.Gone:
        pass
    except Exception as exc:
        err_buf.write(traceback.format_exc())
        with contextlib.suppress(mod.Gone):
            wire.send({"ok": False, "id": request_id, "err": "internal", "msg": "%s: %s" % (type(exc).__name__, exc)})
    finally:
        os.environ.clear()
        os.environ.update(base_env)
    out_bytes = wire.out.getvalue()
    err_bytes = err_buf.getvalue().encode("utf-8", "replace")
    resp = json.dumps({"code": 0, "out": len(out_bytes), "err": len(err_bytes)}).encode("ascii") + b"\n"
    proto_out.write(resp)
    proto_out.write(out_bytes)
    proto_out.write(err_bytes)
    proto_out.flush()
"""


def _device_guard_active() -> bool:
    """Return True when ``tests/support/device_guard.DeviceGuard`` is actively auditing ``subprocess.Popen``."""
    dg = sys.modules.get("support.device_guard")
    return bool(dg is not None and getattr(dg, "_active", None))


class _SharedHelper:
    def __init__(self, python: str = sys.executable):
        self.python = python
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def _ensure_started(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._kill_locked()
        clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                     "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C"}
        for key in ("TEST_MAP_RUN", "TEST_MAP_SCOPE"):
            if os.environ.get(key):
                clean_env[key] = os.environ[key]
        self._proc = subprocess.Popen(
            [self.python, "-B", "-c", _HELPER_CODE],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=clean_env, start_new_session=True,
        )
        return self._proc

    def _kill_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        for stream in (proc.stdin, proc.stdout):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            proc.wait(timeout=5)

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is not None and proc.poll() is None:
                with contextlib.suppress(OSError, ValueError):
                    assert proc.stdin is not None
                    proc.stdin.write(b'{"op":"quit"}\n')
                    proc.stdin.flush()
                    proc.wait(timeout=2)
            self._kill_locked()

    @staticmethod
    def _read_exact_timed(fd: int, buf: bytearray, count: int, deadline: float) -> bytes | None:
        while len(buf) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            ready = select.select([fd], [], [], min(remaining, 0.5))[0]
            if not ready:
                continue
            chunk = os.read(fd, max(65536, count - len(buf)))
            if not chunk:
                return None
            buf += chunk
        out = bytes(buf[:count])
        del buf[:count]
        return out

    @staticmethod
    def _read_line_timed(fd: int, buf: bytearray, deadline: float) -> bytes | None:
        while True:
            nl = buf.find(b"\n")
            if nl >= 0:
                line = bytes(buf[:nl])
                del buf[:nl + 1]
                return line
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            ready = select.select([fd], [], [], min(remaining, 0.5))[0]
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                return None
            buf += chunk

    def run(self, shim_file: Path, env: dict[str, str], cmd: str, payload: bytes,
            patience: float, expected_sha: str = "") -> tuple[int, bytes, bytes] | None:
        with self._lock:
            # Never spawn the helper subprocess while DeviceGuard is actively auditing subprocess.Popen
            # (e.g. test_device_gates asserts every spawned process is ``sh -c .../.covey/shim/...``).
            if _device_guard_active() and (self._proc is None or self._proc.poll() is not None):
                return None
            proc = self._ensure_started()
            assert proc.stdin is not None and proc.stdout is not None
            header = json.dumps({
                "cmd": cmd, "len": len(payload),
                "shim_path": str(shim_file), "expected_sha": expected_sha,
                "env": dict(env),
            }).encode("ascii") + b"\n"
            try:
                proc.stdin.write(header)
                proc.stdin.write(payload)
                proc.stdin.flush()
            except OSError:
                self._kill_locked()
                return None
            deadline = time.monotonic() + max(0.5, float(patience))
            fd = proc.stdout.fileno()
            buf = bytearray()
            meta_line = self._read_line_timed(fd, buf, deadline)
            if meta_line is None:
                self._kill_locked()
                if time.monotonic() >= deadline:
                    raise TimeoutError(patience)
                return None
            try:
                meta = json.loads(meta_line.decode("ascii"))
            except ValueError:
                self._kill_locked()
                return None
            if meta.get("fallback"):
                return None
            out_bytes = self._read_exact_timed(fd, buf, meta["out"], deadline)
            err_bytes = self._read_exact_timed(fd, buf, meta["err"], deadline) if out_bytes is not None else None
            if out_bytes is None or err_bytes is None:
                self._kill_locked()
                if time.monotonic() >= deadline:
                    raise TimeoutError(patience)
                return None
            return int(meta["code"]), out_bytes, err_bytes


_SHARED: _SharedHelper | None = None
_SHARED_INIT_LOCK = threading.Lock()


def _shared() -> _SharedHelper:
    global _SHARED
    if _SHARED is None:
        with _SHARED_INIT_LOCK:
            if _SHARED is None:
                _SHARED = _SharedHelper(sys.executable)
    return _SHARED


def run_shared(shim_file: Path, env: dict[str, str], cmd: str, payload: bytes,
               patience: float, expected_sha: str = "") -> tuple[int, bytes, bytes] | None:
    return _shared().run(shim_file, env, cmd, payload, patience, expected_sha=expected_sha)


def live_pids() -> set[int]:
    srv = _SHARED
    if srv is not None and srv._proc is not None and srv._proc.poll() is None:
        return {srv._proc.pid}
    return set()


def close_shared() -> None:
    global _SHARED
    srv = _SHARED
    _SHARED = None
    if srv is not None:
        srv.close()


atexit.register(close_shared)
