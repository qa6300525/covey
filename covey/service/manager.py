#!/usr/bin/env python3
"""Persistent single-host service management for all bridge entrypoints.

Manifests retain exact argv/state paths. A manager restart adopts its verified
children; a bridge restart never resubmits a model job. No credentials are copied
from the calling environment into manifests.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from covey.core import env as cenv
from covey.core import keychain, model_overrides
from covey.core.paths import entry_script, service_root
from covey.core.file_lock import file_lock
from covey.service import memguard, web_selfhost
from covey.service.boot import serve
from covey.service.down_notice import (DownNotice, enabled as notice_enabled, keychain_failed_text,
                                       keychain_recovered_text, running_tasks)
from covey.core.process import (cleanup_group, instance_lock, is_owned, log_to, open_log_fd, owned_state,
                                process_identity, query, service_key, terminate_owned)
from covey.core import procfs
from covey.core.state import read_json, write_durable_json as save
from covey.core.logs import LOG_BYTES, LOG_KEEP, rotate_live, rotate_stream_log, storage_error_reason
from covey.core.task_processes import OLD_TASK_DIR_ENV, OWNER_ENVS, TASK_DIR_ENV


RUNTIME_ENV_KEYS = frozenset({"PATH", "LANG", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "DSH_HOME"})
# This project's own settings (LARK_BRIDGE_*, LARK_<HARNESS>_BRIDGE_*): what was set when the
# service was registered is what runs after a reboot. The Manager sets the excluded ones itself.
BRIDGE_SETTING = re.compile(r"LARK_(?:[A-Z0-9]+_)*BRIDGE_[A-Z0-9_]+|COVEY_[A-Z0-9_]+")
MANAGER_ENV_KEYS = frozenset({"LARK_BRIDGE_MANAGED", "LARK_BRIDGE_SERVICE_ROOT", "LARK_BRIDGE_REQUIRED_MOUNT",
                              "COVEY_MANAGED", "COVEY_SERVICE_ROOT", "COVEY_REQUIRED_MOUNT"})
# A task's markers (core/task_processes.py): a launch from a task's shell (deploying from a task) never saves them.
TASK_ENV_KEYS = frozenset({
    TASK_DIR_ENV,
    *cenv.spellings(TASK_DIR_ENV),
    *(spelling for name in OWNER_ENVS for spelling in cenv.spellings(name)),
})
SECRET_NAME = re.compile(r"SECRET|TOKEN|PASSWORD|CREDENTIAL|(^|_)KEY($|_)")
PROXY_ENV_KEYS = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                          "http_proxy", "https_proxy", "all_proxy", "no_proxy"})
# What the Manager gives a service's process as its output by default: a Bridge appends its own log to
# <state>/bridge.log as soon as it owns the state directory, so this holds only what came before (a start
# that failed). An older Manager rotates this file at each start, no longer bridge.log (repo review E3).
CONSOLE_LOG = "bridge-console.log"
# Seconds the self-hosted page (COVEY_WEB_SELFHOST) gets after SIGTERM to close its database before SIGKILL; it ends itself at 8.
SELFHOST_STOP = 10
# macOS keychain stale-session auto-recovery guardrails: bounded attempts and cooldown prevent restart thrashing.
KEYCHAIN_MIN_INTERVAL = 30
KEYCHAIN_MAX_ATTEMPTS = 2
KEYCHAIN_COOLDOWN = 1800


def say(message):
    """One line of manager.log (the Manager's own output, ``log_to``). An output that cannot be written never
    stops what the Manager was about to do."""
    with contextlib.suppress(OSError, ValueError):
        print(f"[{datetime.datetime.now().astimezone().isoformat(timespec='milliseconds')}] {message}", flush=True)


def release_of(command):
    """The code folder a service's command runs from (a release's commit), or '-'."""
    script = next((Path(a) for a in command if str(a).endswith(".py")), None)
    return script.resolve().parents[1].name if script is not None and len(script.resolve().parents) > 1 else "-"


def persistable(key):
    return (key in RUNTIME_ENV_KEYS or key in PROXY_ENV_KEYS
            or (BRIDGE_SETTING.fullmatch(key) is not None and key not in MANAGER_ENV_KEYS | TASK_ENV_KEYS
                and not SECRET_NAME.search(key)))


def validate_environment(environment):
    if (not all(persistable(k) for k in environment)
            or not all(isinstance(v, str) and not any(c in v for c in "\r\n\0") for v in environment.values())):
        raise ValueError("only explicit non-secret runtime paths/settings can be persisted")
    for key in PROXY_ENV_KEYS & environment.keys():
        value = environment[key]
        if any(c in value for c in "\r\n\0"):
            raise ValueError("invalid proxy environment setting")
        if not value or key.lower() == "no_proxy":
            continue
        try:
            proxy = urlsplit(value)
            valid = (proxy.scheme in {"http", "https", "socks4", "socks4a", "socks5", "socks5h"}
                     and proxy.hostname and proxy.port != 0 and proxy.username is None and proxy.password is None
                     and proxy.path in {"", "/"} and not proxy.query and not proxy.fragment)
        except ValueError:
            valid = False
        if not valid:
            # Never include the value: a rejected proxy URL may contain credentials.
            raise ValueError("only non-secret proxy URLs without credentials can be persisted")


def runtime_environment(environ=None):
    environ = os.environ if environ is None else environ
    # COVEY_<X> is saved as LARK_BRIDGE_<X> (core/env.py canonical): an upgrade changes no manifest and the older
    # release a rollback starts reads the names it knows; the Manager mirrors both spellings into the service.
    settings = cenv.canonical({k: v for k, v in environ.items() if persistable(k)})
    validate_environment(settings)
    return settings


def service_environment(base, saved):
    """The environment of a service's process: ``base`` (the Manager's own, with stale model override variables
    stripped so a Bridge restart never inherits old pinned models) with the manifest's settings over it under
    either spelling, the Manager's marker, and both spellings of every setting (a task process of an older release
    reads only the LARK_BRIDGE_ names)."""
    env = dict(base)
    model_overrides.strip_model_override_env(env)
    for name in saved:
        for spelling in cenv.spellings(name):
            env.pop(spelling, None)
    env.update(saved)
    env.update(COVEY_MANAGED="1", LARK_BRIDGE_MANAGED="1")
    return cenv.mirrored(env)


def manifest_path(root, key):
    """The manifest of service ``key`` (the service_key of its state directory): how it runs, as registered."""
    return root / "services" / (key + ".json")


def status_path(root, key):
    """What the Manager last found of service ``key``: its process, generation, failures and health."""
    return root / "status" / (key + ".json")


def error_path(root, key):
    """The error service ``key``'s passes end with, while they do."""
    return root / "errors" / (key + ".json")


def generation(state):
    """The generation the Manager (service_root()) runs the service of ``state`` in. Raises OSError when it is not
    registered there, ValueError, KeyError or TypeError when its manifest does not say."""
    return read_json(manifest_path(service_root(), service_key(state)))["generation"]


@contextlib.contextmanager
def config_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with file_lock(root / "config.lock") as fd:
        os.fchmod(fd, 0o600)
        yield


def register(root, state, command, *, workdir, profile="", log=None, environment=None, health_timeout=None):
    state, workdir = state.expanduser().resolve(), workdir.expanduser().resolve()
    if not command or not Path(command[0]).is_absolute():
        raise ValueError("service command must start with an absolute executable path")
    if not workdir.is_dir():
        raise ValueError("workdir does not exist")
    environment = environment or {}
    validate_environment(environment)
    key = service_key(state)
    with config_lock(root):
        path = manifest_path(root, key)
        path.parent.mkdir(exist_ok=True, mode=0o700)
        for other_path in path.parent.glob("*.json"):
            other = read_json(other_path, None)
            if other["id"] != key and other["profile"] == profile and other["desired_state"] == "running":
                raise ValueError("another managed bridge already owns this profile")
        old = read_json(path, {})
        manifest = {"schema_version": 1, "id": key, "state_dir": str(state),
                    "workdir": str(workdir), "command": list(command), "profile": profile,
                    "log": str((log or state / CONSOLE_LOG).resolve()), "environment": environment,
                    "desired_state": "running", "generation": int(old.get("generation", 0)) + 1,
                    "health_timeout": max(0, float(health_timeout if health_timeout is not None else old.get('health_timeout', 0)))}
        save(path, manifest)
    return manifest


def set_desired(root, state, desired, *, restart=False):
    with config_lock(root):
        path = manifest_path(root, service_key(state))
        manifest = read_json(path, None)
        if manifest is None:
            raise ValueError("service is not registered")
        manifest["desired_state"] = desired
        if restart:
            manifest["generation"] += 1
        save(path, manifest)


class Manager:
    def __init__(self, root, *, interval=2, base_delay=5, max_delay=300):
        self.root = root
        self.interval, self.base_delay, self.max_delay = interval, base_delay, max_delay
        self.stop = threading.Event()
        self.children = {}
        self.last_tick = time.monotonic()
        self.unresponsive = {}
        self.keychain_recovery = {}  # service key -> {attempts, last_at, alerted_failed}.
        self.keychain_pending = {}  # service key -> {reason, old_pid, at} awaiting verified ready after restart.
        self.reported = {}  # The error last said for each service, for when it cannot be saved (a full disk).
        # The owner's word when a service stays down and when it is back (COVEY_DOWN_NOTICE), sent through the bot's
        # lark-cli profile in the service's own environment.
        # COVEY_WEB_SELFHOST's page process (ensure_selfhost); ``identity`` tells its session's leftovers from a later process's.
        self.selfhost = {"child": None, "identity": None, "spec": None, "failures": 0, "retry_at": 0.0, "started": 0.0}
        self.notices = DownNotice(root, say, lambda manifest: service_environment(os.environ, manifest["environment"]))

    def health_server(self, sock):
        def snapshot():
            kc = keychain.session_info()
            return {"process": process_identity(os.getpid()), "lag": time.monotonic() - self.last_tick,
                    **({"keychain": kc} if kc is not None else {})}
        serve(sock, snapshot, self.stop)

    def reconcile_all(self):
        for path in sorted((self.root / "services").glob("*.json")):
            error = error_path(self.root, path.name.removesuffix(".json"))
            manifest, failed, reconciled_alive = None, None, None
            try:
                manifest = read_json(path, None)
                reconciled_alive = self.reconcile(manifest)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError, TypeError) as exc:
                failed = str(exc)
                # A broken backend/config, or a manifest removed mid-pass, must not take other
                # services down: the boot watchdog would restart into the same file.
                if self.reported.get(path.name) != str(exc) and (read_json(error, None) or {}).get("error") != str(exc):
                    say(f"service {path.stem[:8]}: {exc}")  # Once, not at every pass while it lasts.
                    # A disk that takes no writes (a full quota) fails this save too: the error is said once
                    # all the same, and the Manager goes on supervising (it ended here instead).
                    with contextlib.suppress(OSError):
                        save(error, {"error": str(exc), "checked_at": time.time()})
                self.reported[path.name] = str(exc)
            else:
                self.reported.pop(path.name, None)
                with contextlib.suppress(OSError):  # It has ended: the same error again is news.
                    error.unlink()
            self.tell(manifest, failed, alive=reconciled_alive)

    def tell(self, manifest, failed, *, alive=None):
        """The owner's word on the service of ``manifest`` after its pass (service/down_notice.py); ``failed``: the error
        the pass ended with. Never a reason for the pass, or the Manager, to stop. Switched off, nothing is read or
        written: the pass is as it was."""
        if not isinstance(manifest, dict) or not isinstance(manifest.get("id"), str) or not notice_enabled(manifest):
            return
        try:
            status = read_json(status_path(self.root, manifest["id"]), {})
            status = status if isinstance(status, dict) else {}
            is_alive = (owned_state(status.get("process")) is not False) if alive is None else bool(alive)
            self.notices.check(manifest, status, failed, alive=is_alive)
        except Exception as exc:  # noqa: BLE001 - never the services' problem
            self.notices.once(manifest["id"], f"notice check failed: {type(exc).__name__}: {exc}")

    def reconcile(self, manifest):
        key = manifest["id"]
        path = status_path(self.root, key)
        status = read_json(path, {})
        identity = status.get("process")
        child = self.children.get(key)
        child_rc = child.poll() if child is not None else None  # reap exits, including during explicit stop
        state = owned_state(identity)
        alive = state is True
        if not alive and isinstance(identity, dict):
            if child is not None and child_rc is None and child.pid == identity.get("pid"):
                # Direct un-reaped child handle is kernel-proven alive even if macOS ps timed out under load.
                alive = True
            elif state is None:
                # Adopted across a Manager restart (`child is None`), and ps timed out while kernel says pid lives:
                # never treat indeterminate probe timeout as dead (health_timeout still replaces a truly hung service).
                alive = True
        if alive and (manifest["desired_state"] != "running" or status.get("generation") != manifest["generation"]):
            say(f"service {key[:8]} pid={identity['pid']}: "
                + ("stopping" if manifest["desired_state"] != "running"
                   else f"generation {status.get('generation')} -> {manifest['generation']}, replacing it"))
            terminate_owned(identity)
            if child is not None:
                child.wait(timeout=5)
            alive = False
            status = {}
        now = time.time()
        if manifest["desired_state"] != "running":
            self.keychain_pending.pop(key, None)
            self.keychain_recovery.pop(key, None)
            save(path, {"status": "stopped", "checked_at": now, "generation": manifest["generation"]})
            return False
        if alive:
            self._check_running(manifest, key, path, status, identity, now)
            return True if key not in self.unresponsive else None
        if status.get("process"):
            cleanup_group(identity)
            # An unexpected exit (including code zero) is different from desired stop.
            failures, delay = self._backoff(status)
            status.update(status="backoff", process=None, failures=failures, retry_at=now + delay,
                          returncode=child.poll() if child is not None else None)
            say(f"service {key[:8]} pid={identity['pid']} exited rc={status['returncode']} (failure {failures}); "
                f"starting again in {delay:.0f}s")
            save(path, status)
            return
        if now < status.get("retry_at", 0) and status.get("generation") == manifest["generation"]:
            return
        self._start(manifest, key, path, status, now)

    def _backoff(self, status):
        """(failures, seconds to wait) once a service whose status is ``status`` has failed once more."""
        failures = int(status.get("failures", 0)) + 1
        return failures, min(self.max_delay, self.base_delay * 2 ** min(failures - 1, 12))

    def _rotate_log(self, path, max_bytes=LOG_BYTES, keep=LOG_KEEP, *, stream=False):
        """Rotate ``path`` by size without letting a disk/quota OSError interrupt health checks or starts."""
        target = Path(path)
        key = f"rotate:{target}"
        try:
            if stream:
                rotate_stream_log(target, max_bytes, keep)
            else:
                rotate_live(target, max_bytes, keep)
        except OSError as exc:
            msg = str(exc)
            if self.reported.get(key) != msg:
                say(f"log rotate failed for {target.name}: {storage_error_reason(exc)}")
            self.reported[key] = msg
        else:
            self.reported.pop(key, None)

    def _check_running(self, manifest, key, path, status, identity, now):
        """Record a live child: its health, and replace it once it has been wholly unresponsive too long."""
        self._rotate_log(Path(manifest['log']), int(manifest.get('log_max_bytes', LOG_BYTES)), LOG_KEEP)
        status.update(status="running", checked_at=now)
        # A process being alive does not prove subscription readiness.
        # Consumer recovery happens inside the bridge, preserving active jobs.
        health = query('state-' + key, timeout=.5)
        if health and health.get('process') == identity:
            status['health'] = health
            self.unresponsive.pop(key, None)
            if self._check_keychain(manifest, key, path, status, identity, health, now):
                return
        else:
            status['health'] = {'status': 'unavailable'}
            if manifest.get('health_timeout', 0):
                previous = self.unresponsive.get(key)
                if not previous or previous[0] != identity:
                    previous = self.unresponsive[key] = (identity, time.monotonic())
                if time.monotonic() - previous[1] > manifest['health_timeout']:
                    # Readiness/auth failures with a responsive health server
                    # do not kill model tasks. Only a wholly unresponsive
                    # process is replaced, using the normal crash backoff.
                    say(f"service {key[:8]} pid={identity['pid']}: no health response for "
                        f"{manifest['health_timeout']:.0f}s, replacing it")
                    terminate_owned(identity)
                    self.unresponsive.pop(key, None)
                    status.update(status='unresponsive', checked_at=time.time())
        if now - status.get("started_at", now) > 300:
            status["failures"] = 0
        save(path, status)

    def _check_keychain(self, manifest, key, path, status, identity, health, now) -> bool:
        """Replace a macOS Bridge stuck in a stale keychain/GUI session once Manager holds a healthy GUI session and no
        in-flight tasks would be interrupted. Returns True when the Bridge was replaced."""
        bridge_kc = health.get("keychain")
        if not isinstance(bridge_kc, dict):
            return False
        manager_kc = keychain.session_info()
        reason = keychain.stale_session_reason(manager_kc, bridge_kc, now=now)
        defer_key = f"keychain-defer-{key}"
        if reason is None:
            self.reported.pop(defer_key, None)
            status.pop("keychain_recovery", None)
            pending = self.keychain_pending.get(key)
            if pending and identity.get("pid") != pending["old_pid"] and health.get("status") == "ready":
                self.keychain_pending.pop(key, None)
                self.keychain_recovery.pop(key, None)
                say(f"service {key[:8]} pid={identity['pid']}: macOS keychain recovery verified ({pending['reason']})")
                running = running_tasks(manifest["state_dir"], before=pending["at"])
                self.notices.notify_event(manifest, f"keychain-ok-{pending['reason']}",
                                          keychain_recovered_text(pending["reason"], running=running), since=pending["at"])
            return False
        rec = self.keychain_recovery.setdefault(key, {"attempts": 0, "last_at": 0.0, "alerted_failed": False})
        if rec["attempts"] > 0 and now - rec["last_at"] >= KEYCHAIN_COOLDOWN:
            rec["attempts"] = 0
            rec["alerted_failed"] = False
        if rec["attempts"] >= KEYCHAIN_MAX_ATTEMPTS:
            status["keychain_recovery"] = {"state": "cooldown", "reason": reason, "attempts": rec["attempts"]}
            if not rec["alerted_failed"]:
                rec["alerted_failed"] = True
                say(f"service {key[:8]} pid={identity['pid']}: macOS keychain still stale ({reason}) after "
                    f"{rec['attempts']} auto-restarts; cooling down for {KEYCHAIN_COOLDOWN}s")
                self.notices.notify_event(manifest, f"keychain-fail-{reason}", keychain_failed_text(reason),
                                          since=rec["last_at"] or now)
            return False
        if rec["last_at"] and now - rec["last_at"] < KEYCHAIN_MIN_INTERVAL:
            status["keychain_recovery"] = {"state": "waiting", "reason": reason, "attempts": rec["attempts"]}
            return False
        lock_cm = deploy_lock(self.root, take=True, what="keychain auto-recovery")
        try:
            lock_cm.__enter__()
        except ValueError:
            status["keychain_recovery"] = {"state": "deferred_deploy", "reason": reason}
            return False
        try:
            state = Path(manifest["state_dir"])
            refusals = restart_refusals(state)
            if refusals:
                msg = f"macOS keychain stale ({reason}), deferring restart while busy: {'; '.join(refusals[:3])}"
                if self.reported.get(defer_key) != msg:
                    say(f"service {key[:8]} pid={identity['pid']}: {msg}")
                    self.reported[defer_key] = msg
                status["keychain_recovery"] = {"state": "deferred", "reason": reason, "blockers": len(refusals)}
                return False
            from covey.core import run_dir
            with run_dir.restart_gate(state, reason=f"keychain:{reason}"):
                with run_dir.restart_gate_lock(state):
                    refusals = restart_refusals(state)
                if refusals:
                    msg = f"macOS keychain stale ({reason}), deferring restart while busy: {'; '.join(refusals[:3])}"
                    if self.reported.get(defer_key) != msg:
                        say(f"service {key[:8]} pid={identity['pid']}: {msg}")
                        self.reported[defer_key] = msg
                    status["keychain_recovery"] = {"state": "deferred", "reason": reason, "blockers": len(refusals)}
                    return False
                self.reported.pop(defer_key, None)
                say(f"service {key[:8]} pid={identity['pid']}: macOS keychain session stale ({reason}, "
                    f"bridge_asid={bridge_kc.get('session_id')}, manager_asid={manager_kc.get('session_id')}); "
                    "replacing Bridge in current GUI session")
                terminate_owned(identity)
                child = self.children.pop(key, None)
                if child is not None:
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        child.wait(timeout=5)
            self.unresponsive.pop(key, None)
            rec["attempts"] += 1
            rec["last_at"] = now
            self.keychain_pending[key] = {"reason": reason, "old_pid": identity["pid"], "at": now}
            self._start(manifest, key, path, {"generation": manifest["generation"], "failures": 0}, now)
            return True
        finally:
            lock_cm.__exit__(None, None, None)

    def _start(self, manifest, key, path, status, now):
        """Spawn the service and record it as running, or as backing off when it is gone at once."""
        state = Path(manifest["state_dir"])
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Refuse takeover of an unmanaged bridge or a reused PID. BridgeApp also
        # holds a local singleton lock, closing the spawn/status-write race.
        try:
            previous_pid = int((state / "bridge.pid").read_text())
        except (OSError, ValueError):
            previous_pid = 0
        prev_identity = process_identity(previous_pid) if previous_pid else None
        if prev_identity is None and previous_pid > 0 and procfs.is_zombie_or_gone(previous_pid) is None:
            health = query("state-" + key, timeout=1.0)
            cand = health.get("process") if isinstance(health, dict) else None
            if isinstance(cand, dict) and cand.get("pid") == previous_pid:
                prev_identity = cand
        if prev_identity:
            child = self.children.get(key)
            own_live_child = child is not None and child.pid == previous_pid and child.poll() is None
            health = query("state-" + key, timeout=1.0) if not own_live_child else None
            if own_live_child or (isinstance(health, dict) and health.get("process") == prev_identity):
                say(f"service {key[:8]} re-adopted live bridge pid={previous_pid} generation={manifest['generation']}")
                save(path, {
                    "status": "running",
                    "process": prev_identity,
                    "generation": manifest["generation"],
                    "started_at": status.get("started_at") or now,
                    "checked_at": now,
                    "failures": 0,
                    **({"health": health} if isinstance(health, dict) else {}),
                })
                return
            raise RuntimeError("state has a live unmanaged PID; stop/adopt its owner explicitly")
        log = Path(manifest["log"])
        self._rotate_log(log, int(manifest.get('log_max_bytes', LOG_BYTES)), LOG_KEEP)  # By size, not at each start.
        env = service_environment(os.environ, manifest["environment"])
        env.update(PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(state / "tmp"), TMP=str(state / "tmp"), TEMP=str(state / "tmp"))
        (state / "tmp").mkdir(exist_ok=True, mode=0o700)
        with open_log_fd(log) as fd:
            child = subprocess.Popen(manifest["command"], cwd=manifest["workdir"], env=env,
                                     stdin=subprocess.DEVNULL, stdout=fd, stderr=fd, start_new_session=True)
        self.children[key] = child
        identity = None
        for attempt in range(3):
            identity = process_identity(child.pid)
            if identity is not None or child.poll() is not None:
                break
            if attempt < 2:
                time.sleep(0.05)
        if identity is None:
            if child.poll() is None:
                # Never leave an unrecorded live Bridge behind holding bridge.pid when ps failed to read its identity.
                with contextlib.suppress(OSError):
                    os.killpg(child.pid, signal.SIGTERM)
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        os.killpg(child.pid, signal.SIGKILL)
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        child.wait(timeout=2)
            # The child may exit immediately. Keep a retry deadline even then.
            failures, delay = self._backoff(status)
            say(f"service {key[:8]} pid={child.pid} exited at once (failure {failures}); "
                f"starting again in {delay:.0f}s")
            save(path, {"status": "backoff", "generation": manifest["generation"], "failures": failures,
                        "retry_at": now + delay})
            return
        say(f"service {key[:8]} started pid={child.pid} generation={manifest['generation']} "
            f"release={release_of(manifest['command'])}")
        save(path, {"status": "running", "process": identity, "generation": manifest["generation"],
                    "started_at": now, "checked_at": now, "failures": status.get("failures", 0)})

    def ensure_memguard(self):
        """The memory watchdog runs on its own from a local copy once enabled (service/memguard.py); started again
        here when it is not running, so a container restart or a crash leaves it off for at most a minute."""
        try:
            outcome = memguard.ensure()
        except Exception as exc:  # noqa: BLE001 - never the services' problem
            outcome = f"check failed: {type(exc).__name__}"
        if outcome not in {"running", "disabled", "not_installed", "waiting"}:
            say(f"memory watchdog: {outcome}")

    def ensure_selfhost(self):
        """The self-hosted page's Node process (COVEY_WEB_SELFHOST=1 in a running service's manifest, service/web_selfhost.py): started
        here, started again after an exit with the services' backoff, stopped (its whole process group) when the switch goes off, its
        settings change or the Manager ends. Switched off, nothing is read beyond the manifests and nothing runs."""
        try:
            self._selfhost_pass()
        except Exception as exc:  # noqa: BLE001 - never the services' problem
            if self.reported.get("selfhost") != type(exc).__name__:
                say(f"web selfhost: pass failed: {type(exc).__name__}: {exc}")
            self.reported["selfhost"] = type(exc).__name__
        else:
            self.reported.pop("selfhost", None)

    def _selfhost_pass(self):
        state, now = self.selfhost, time.monotonic()
        want = web_selfhost.wanted(self.root, os.environ, service_environment)
        child = state["child"]
        if child is not None and child.poll() is not None:
            state["child"], state["failures"], delay = None, *self._backoff({"failures": state["failures"]})
            state["retry_at"] = now + delay
            say(f"web selfhost pid={child.pid} exited rc={child.returncode} (failure {state['failures']}); starting again in {delay:.0f}s")
            cleanup_group(state["identity"])  # Whatever it left in its own session.
            child = None
        if child is not None and (want is None or want != state["spec"]):
            self.stop_selfhost()
            child = None
        if want is None:
            state.update(spec=None, failures=0, retry_at=0.0)
            return
        if child is not None:
            self._rotate_log(Path(want["log"]), LOG_BYTES, LOG_KEEP)
            if now - state["started"] > 300:
                state["failures"] = 0
            return
        if now < state["retry_at"]:
            return
        self._start_selfhost(want, now)

    def _start_selfhost(self, want, now):
        state = self.selfhost
        node = shutil.which("node", path=want.get("path") or None)
        entry = Path(want["argv"][1])
        problem = "node 不在服务的 PATH 里" if not node else "" if entry.is_file() else f"{entry} 不存在"
        if problem:
            state["failures"], delay = self._backoff({"failures": state["failures"]})
            state.update(retry_at=now + delay, spec=want)
            if self.reported.get("selfhost-start") != problem:
                say(f"web selfhost not started: {problem}; trying again in {delay:.0f}s")
            self.reported["selfhost-start"] = problem
            return
        self.reported.pop("selfhost-start", None)
        log = Path(want["log"])
        Path(want["env"]["COVEY_WEB_DB_DIR"]).mkdir(parents=True, exist_ok=True, mode=0o700)
        self._rotate_log(log, LOG_BYTES, LOG_KEEP)
        # Not the Manager's whole environment: the page needs no setting or token of the services. PATH is the service's.
        keep = RUNTIME_ENV_KEYS | PROXY_ENV_KEYS | {"HOME", "USER", "TZ", "NODE_EXTRA_CA_CERTS"}
        env = {**{name: value for name, value in os.environ.items() if name in keep}, **({"PATH": want["path"]} if want.get("path") else {}),
               **want["env"], "COVEY_WEB_PARENT_PID": str(os.getpid())}  # The page ends itself once this Manager is gone (a SIGKILL).
        with open_log_fd(log) as fd:
            child = subprocess.Popen([node, *want["argv"][1:]], cwd=want["dir"], env=env, stdin=subprocess.DEVNULL,
                                     stdout=fd, stderr=fd, start_new_session=True)
        state.update(child=child, identity=process_identity(child.pid), spec=want, started=now)
        say(f"web selfhost started pid={child.pid} port={want['port']}")

    def stop_selfhost(self):
        """Stop the page's process group: SIGTERM, up to SELFHOST_STOP seconds (the page closes its database), then SIGKILL; and what
        it left in its session."""
        state = self.selfhost
        child, identity = state["child"], state["identity"]
        state["child"] = None
        if child is None:
            return
        if child.poll() is None:  # Not reaped yet: its PID (and group) is still its own.
            with contextlib.suppress(OSError):
                os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=SELFHOST_STOP)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    os.killpg(child.pid, signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=5)
        cleanup_group(identity)
        say(f"web selfhost stopped pid={child.pid}")

    def record(self):
        """Write manager.json (who the Manager is, for deploys and the status command); False when it cannot
        be written yet, and the next pass tries again."""
        try:
            save(self.root / "manager.json", {"process": process_identity(os.getpid()), "status": "running"})
        except OSError as exc:
            if self.reported.get('manager.json') != str(exc):
                say(f"manager.json not written: {exc}")
            self.reported['manager.json'] = str(exc)
            return False
        self.reported.pop('manager.json', None)
        return True

    def run(self):
        lock = instance_lock("manager-" + service_key(self.root))
        if lock is None:
            return 0
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        recorded = self.record()
        signal.signal(signal.SIGTERM, lambda *_: self.stop.set())
        signal.signal(signal.SIGINT, lambda *_: self.stop.set())
        threading.Thread(target=self.health_server, args=(lock,), daemon=True).start()
        say(f"manager started pid={os.getpid()} release={Path(__file__).resolve().parents[2].name}")
        dropped_models = model_overrides.strip_model_override_env(os.environ)
        if dropped_models:
            say(f"manager environment: stale model override {', '.join(dropped_models)} left out")
        try:
            while not self.stop.is_set():
                required_mount = cenv.get('COVEY_REQUIRED_MOUNT')
                if required_mount:
                    from covey.service.boot import mounted
                    if not mounted(str(self.root), required_mount):
                        self.last_tick = time.monotonic()
                        self.stop.wait(self.interval)
                        continue
                try:
                    recorded = recorded or self.record()
                    self.reconcile_all()
                    self.ensure_memguard()
                    self.ensure_selfhost()
                    self._rotate_log(self.root / 'manager.log', LOG_BYTES, LOG_KEEP, stream=True)
                except OSError as exc:
                    # Storage that takes no writes or reads for a while (a full quota, a stalled mount) is no
                    # reason to stop supervising: the services go on and the next pass tries again.
                    if self.reported.get('') != str(exc):
                        say(f"manager pass failed: {exc}")
                    self.reported[''] = str(exc)
                else:
                    self.reported.pop('', None)
                self.last_tick = time.monotonic()
                self.stop.wait(self.interval)
        finally:
            self.stop_selfhost()  # Unlike the services, the page's process goes with the Manager.
            # Services outlive a manager update and are adopted by its successor.
            say(f"manager stopping pid={os.getpid()}; its services go on")
            lock.close()
        return 0


SETTING_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def parse_settings(words, unset=False):
    """``KEY=VALUE`` words (``unset``: ``KEY`` words) as {name: value, or None to remove it}; ValueError for one that
    is neither, or a name given twice."""
    changes = {}
    for word in words:
        name, sep, value = word.partition("=")
        if not SETTING_NAME.fullmatch(name) or bool(sep) == unset:
            raise ValueError(f"{word!r}: write {'KEY' if unset else 'KEY=VALUE'}, e.g. "
                             + ("COVEY_DIGEST_TIMES" if unset else "COVEY_DIGEST_TIMES=09:30,21:30"))
        if any(set(cenv.spellings(name)) & set(cenv.spellings(other)) for other in changes):
            raise ValueError(f"{name} is given twice")
        changes[name] = None if unset else value
    return changes


# What a turn's environment has for that turn alone (app/runner.py, core/home.py, backends/claude/bridge.py and
# turn_relay.py): its markers and the per-turn knobs of its Claude Code; agy's gateway relay (AGY_LLM_GATEWAY_*) too.
TURN_ONLY_ENV = frozenset({TASK_DIR_ENV, OLD_TASK_DIR_ENV, *OWNER_ENVS, "CLAUDECODE", "COVEY_TOPIC",
                           "CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY", "COVEY_CLAUDE_RELAY_ENDPOINT",
                           "COVEY_CLAUDE_RELAY_UPSTREAM"})
# A Claude turn through a gateway: its relay's address on this machine and the placeholder keys set beside it.
TURN_RELAY_ENV = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def outside_turn(environ):
    """``environ`` for a Manager to start from, and so its Bridges: in a shell of a turn (it has a task directory, in
    either spelling: a task runner of an older release set only the old one), without what that turn alone had
    (TURN_ONLY_ENV, AGY_LLM_GATEWAY_*, an ANTHROPIC_BASE_URL on this machine and the keys beside it). Kept, every Harness
    of every service went on sending to a relay that ended with that turn. Anywhere else the owner's own settings (an
    upstream ANTHROPIC_BASE_URL) stay. Either way without stale Claude model override variables
    (ANTHROPIC_MODEL / ANTHROPIC_DEFAULT_*_MODEL / ANTHROPIC_SMALL_FAST_MODEL)."""
    kept = dict(environ)
    if TASK_DIR_ENV in environ:  # A task runner sets both spellings; one of an older release only the old one.
        relay = urlsplit(environ.get("ANTHROPIC_BASE_URL") or "").hostname in LOOPBACK_HOSTS
        kept = {name: value for name, value in environ.items()
                if name not in TURN_ONLY_ENV and not name.startswith("AGY_LLM_GATEWAY_")
                and not (relay and name in TURN_RELAY_ENV)}
    model_overrides.strip_model_override_env(kept)
    return kept


def manager_environment(root):
    """The environment a service's Bridge starts from besides its manifest (service_environment): that of the running
    Manager (core/procfs.py pid_environ: /proc, or on macOS what ``ps -E`` reads; before, a Mac never had it and
    ``set KEY`` with no value never said the Manager would still pass it on), else this process's own as a Manager
    ensure_manager would start has it (outside_turn); None when the running Manager's cannot be read."""
    identity = (read_json(root / "manager.json", None) or {}).get("process")
    if not is_owned(identity):
        return outside_turn(os.environ)
    try:
        return procfs.pid_environ(int(identity["pid"]))
    except (ValueError, KeyError, TypeError):
        return None


def restart_refusals(state):
    """What a restart of the Bridge of ``state`` would cut short now, as scripts/deploy_bridge.sh's pre-checks see it:
    jobs it would interrupt (restart_blockers), in-flight submitting intents (pending_intent_refusals), a launch form
    creating its worktree, or a 代答 batch being sent."""
    from covey.core import run_dir  # Only here: the Manager itself never loads the job records.
    refusals = [f"job #{row.get('job_id')} ({row.get('status')}) would be interrupted"
                for row in run_dir.restart_blockers(state, run_dir.live_keys(state))]
    refusals.extend(run_dir.pending_intent_refusals(state))
    for folder, status, what in (("launch-forms", "creating_worktree", "a launch form is creating its worktree"),
                                 ("proxy/batches", "sending", "a 代答 batch is being sent")):
        for path in sorted((state / folder).glob("*.json")):
            record = read_json(path, None)
            if isinstance(record, dict) and record.get("status") == status:
                refusals.append(f"{what} ({path.stem[:12]})")
    return refusals


@contextlib.contextmanager
def deploy_lock(root, take=True, *, what="covey_service.py set"):
    """<root>/deploy.lock, the one scripts/deploy_bridge.sh holds through a deploy, held while a setting changes
    or keychain auto-recovery replaces a Bridge (not kept when ``take`` is False: a dry run only looks);
    ValueError when a deploy holds it."""
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(root / "deploy.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            try:
                holder = json.loads(os.pread(fd, 4096, 0) or b"null")
            except ValueError:
                holder = None
            raise ValueError(f"a deploy is running ({json.dumps(holder, ensure_ascii=False)}): wait and run this again")\
                from None
        if take:
            import socket
            os.ftruncate(fd, 0)
            os.pwrite(fd, json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "command": what,
                                      "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}).encode(), 0)
        yield
    finally:
        os.close(fd)


def change_settings(root, state, changes, *, dry_run=False, preset=None):
    """Change the settings ``changes`` names ({name: value, None to remove it}) in the service manifest of ``state`` and
    register it again with its own command, workdir, profile, log and health timeout: what docs/deploy.md 改设置后重新注册
    does from a terminal that loaded the manifest's environment, without a terminal. The generation goes up by one and the
    Manager replaces the Bridge. Refused (ValueError): a service that is not registered or is stopped, a name the manifest
    does not keep (a credential's, anything but COVEY_*, LARK_*_BRIDGE_*, PATH, LANG, CODEX_HOME, CLAUDE_CONFIG_DIR, DSH_HOME
    and the proxy variables), a value it cannot keep, what scripts/deploy_bridge.sh's pre-check stops (a loosened
    permission variable, jobs a restart would interrupt, a deploy running), and an unset the Manager's own environment
    would undo. ``dry_run``: the report of what would change, nothing changed. ``preset`` (core/switches.py PRESETS, the
    演示套餐 ``showcase``) adds its switches the manifest does not set or sets off (switches.preset_changes); ``changes``
    win over it. The report: {state_dir, changed: {name: {from, to}}, dry_run, generation}, with ``preset`` when one was given."""
    from covey.core import switches
    from covey.core.ignored_env import loosened
    state = Path(state).expanduser().resolve()
    with deploy_lock(root, take=not dry_run):
        manifest = read_json(manifest_path(root, service_key(state)), None)
        if not isinstance(manifest, dict):
            raise ValueError(f"no service is registered for {state} in {root}: register it first (./install or "
                             "scripts/bootstrap_harness_bridge.sh)")
        if manifest.get("desired_state") != "running":
            raise ValueError("the service is stopped: start it first (covey_service.py start), then change the setting")
        old = dict(manifest.get("environment") or {})
        new, changed, inherited = dict(old), {}, None
        if preset:  # A switch ``changes`` names in any spelling is not the preset's to set.
            given = {spelling for name in changes for spelling in cenv.spellings(name)}
            changes = {**{name: value for name, value in switches.preset_changes(preset, old).items() if name not in given},
                       **changes}
        for name, value in changes.items():
            if not persistable(name):
                raise ValueError(f"{name} is not kept in a service manifest: " + (
                    "the Manager, the boot watchdog or a task sets it itself" if name in MANAGER_ENV_KEYS | TASK_ENV_KEYS
                    else "its name looks like a credential's, and credentials never go into one"
                    if SECRET_NAME.search(name) else
                    "only COVEY_* and LARK_*_BRIDGE_* settings, PATH, LANG, CODEX_HOME, CLAUDE_CONFIG_DIR, DSH_HOME "
                    "and the proxy variables are (docs/configuration.md 服务清单里的环境变量)"))
            spellings = cenv.spellings(name)
            before = next((old[spelling] for spelling in spellings if spelling in old), None)  # As cenv.get reads it.
            if value is None and before is not None:
                if inherited is None:
                    inherited = manager_environment(root) or {}
                kept = next((spelling for spelling in spellings if spelling in inherited), None)
                if kept:
                    raise ValueError(f"{kept} is also in the Manager's own environment, so the Bridge would still get it "
                                     f"once the manifest no longer has it: turn a switch off with its off value instead "
                                     f"(covey_service.py set {spellings[0]}=0, or the value docs/configuration.md gives)")
            for spelling in spellings:
                new.pop(spelling, None)
            if value is not None:
                new[spellings[-1]] = value  # The manifest's spelling (core/env.py canonical).
            if before != value:
                changed[spellings[-1]] = {"from": before, "to": value}
        report = {"state_dir": str(state), "changed": changed, "dry_run": dry_run,
                  "generation": manifest.get("generation"), **({"preset": preset} if preset else {})}
        if not changed:
            return report
        validate_environment(new)
        refusals = loosened(new) + restart_refusals(state)
        if refusals:
            raise ValueError("not changed: " + "; ".join(refusals))
        if dry_run:
            return report
        registered = register(root, state, manifest["command"], workdir=Path(manifest["workdir"]),
                              profile=manifest.get("profile", ""), log=Path(manifest["log"]), environment=new,
                              health_timeout=manifest.get("health_timeout"))
    ensure_manager(root)
    return {**report, "generation": registered["generation"]}


def ensure_manager(root):
    probe = instance_lock("manager-" + service_key(root))
    if probe is None:
        return
    probe.close()
    if sys.platform == "darwin":
        receipt = read_json(Path(root) / "boot-installation.json", {})
        if isinstance(receipt, dict) and receipt.get("mode") == "launchd":
            from covey.service import launchd
            label = str(receipt.get("label") or launchd.DEFAULT_LABEL)
            if launchd.kickstart(label):
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    check = instance_lock("manager-" + service_key(root))
                    if check is None:
                        return
                    check.close()
                    time.sleep(0.1)
            raise RuntimeError(
                f"launchd could not start manager {label} in the macOS GUI (Aqua) session; "
                "refusing direct fallback outside launchd. Log in to the macOS desktop or run "
                "`python3 -B bin/covey_service_install.py --mode launchd --activate` from a GUI terminal."
            )
    with open_log_fd(root / "manager.log") as fd:
        subprocess.Popen([sys.executable, "-B", str(entry_script("covey_service.py")), "--root", str(root), "run"],
                         env=outside_turn(os.environ), stdin=subprocess.DEVNULL, stdout=fd, stderr=fd,
                         start_new_session=True)


def main(argv=None):
    from covey.core.switches import PRESETS
    parser = argparse.ArgumentParser(prog="covey_service.py", description=__doc__)
    parser.add_argument("--root", type=Path, default=service_root())
    sub = parser.add_subparsers(dest="action", required=True)
    launch = sub.add_parser("launch", help="persist a service and start its manager")
    launch.add_argument("--state-dir", type=Path, required=True)
    launch.add_argument("--workdir", type=Path, required=True)
    launch.add_argument("--profile", default="")
    launch.add_argument("--log", type=Path)
    launch.add_argument("--health-timeout", type=float, default=120,
                        help="restart a bridge with no local health response after this many seconds; 0 disables")
    launch.add_argument("command", nargs=argparse.REMAINDER)
    for action in ("stop", "stop-if-registered", "start", "restart", "status"):
        p = sub.add_parser(action)
        p.add_argument("--state-dir", type=Path, required=True)
    for action, words in (("set", "KEY=VALUE"), ("unset", "KEY")):
        p = sub.add_parser(action, help=f"{action} settings in the service manifest and register it again "
                                         "(docs/configuration.md 改开关)")
        p.add_argument("--state-dir", type=Path, required=True)
        p.add_argument("--dry-run", action="store_true", help="print what would change; change nothing")
        if action == "set":
            p.add_argument("--preset", choices=sorted(PRESETS), help="also turn on a preset's switches the manifest does "
                           "not set or sets off: showcase is the 演示套餐 (docs/configuration.md 演示套餐)")
        p.add_argument("settings", nargs="*" if action == "set" else "+", metavar=words)
    run = sub.add_parser("run")
    run.add_argument("--interval", type=float, default=2, help=argparse.SUPPRESS)  # seconds between reconciles
    args = parser.parse_args(argv)
    root = args.root.expanduser().resolve()
    if args.action == "run":
        log_to(root / "manager.log")
        return Manager(root, interval=args.interval).run()
    if args.action in ("set", "unset"):
        preset = getattr(args, "preset", None)
        if not args.settings and not preset:
            parser.error("set needs KEY=VALUE or --preset")
        changes = parse_settings(args.settings, unset=args.action == "unset") if args.settings else {}
        print(json.dumps(change_settings(root, args.state_dir, changes, dry_run=args.dry_run, preset=preset),
                         ensure_ascii=False))
        return 0
    if args.action == "launch":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        paths = runtime_environment()
        register(root, args.state_dir, command, workdir=args.workdir, profile=args.profile, log=args.log,
                 environment=paths, health_timeout=args.health_timeout)
        ensure_manager(root)
    elif args.action == "status":
        # Only here: the Manager itself never loads the job records, so an import error there cannot stop it.
        from covey.core import run_dir
        key = service_key(args.state_dir)
        manifest = read_json(manifest_path(root, key), None)
        status = read_json(status_path(root, key), {})
        state = args.state_dir.resolve()
        print(json.dumps({"registered": manifest is not None, "desired_state": (manifest or {}).get("desired_state"),
                          "state_dir": str(state), "status": status,
                          "alive": is_owned(status.get("process")),
                          # Jobs a restart would interrupt now; tasks in their own runners are not among them.
                          "restart_blockers": run_dir.restart_blockers(state, run_dir.live_keys(state))}, ensure_ascii=False))
    else:
        if args.action == 'stop-if-registered':
            if not manifest_path(root, service_key(args.state_dir)).exists():
                return 0
            args.action = 'stop'
        set_desired(root, args.state_dir, "stopped" if args.action == "stop" else "running", restart=args.action == "restart")
        ensure_manager(root)
        if args.action == "stop":
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                status = read_json(status_path(root, service_key(args.state_dir)), {})
                if status.get("status") == "stopped":
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("service stop not confirmed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
