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
from covey.core import home
from covey.core.paths import entry_script, service_root, tmpdir
from covey.core.file_lock import LOCK_ROOT_ENV, file_lock, open_lock
from covey.core.lock_root import adopt_lock_root
from covey.core import browser_client
from covey.service import browser_host, memguard, web_selfhost
from covey.service.boot import serve
from covey.service.down_notice import DownNotice
from covey.core.process import (cleanup_group, instance_lock, is_owned, log_to, owned_state, process_identity, query,
                                         service_key, terminate_owned)
from covey.core import procfs
from covey.core.state import read_json, write_durable_json as save
from covey.core.logs import LOG_BYTES, LOG_KEEP, rotate_live
from covey.core.task_processes import OLD_TASK_DIR_ENV, TASK_DIR_ENV


RUNTIME_ENV_KEYS = frozenset({"PATH", "LANG", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "DSH_HOME"})
# This project's own settings (LARK_BRIDGE_*, LARK_<HARNESS>_BRIDGE_*): what was set when the
# service was registered is what runs after a reboot. The Manager sets the excluded ones itself.
BRIDGE_SETTING = re.compile(r"LARK_(?:[A-Z0-9]+_)*BRIDGE_[A-Z0-9_]+|COVEY_[A-Z0-9_]+")
MANAGER_ENV_KEYS = frozenset({"LARK_BRIDGE_MANAGED", "LARK_BRIDGE_SERVICE_ROOT", "LARK_BRIDGE_REQUIRED_MOUNT",
                              "COVEY_MANAGED", "COVEY_SERVICE_ROOT", "COVEY_REQUIRED_MOUNT"})
# What a task runner sets for its own process and the Harness's (core/task_processes.py, core/home.py env): never a service's
# setting, so a shell of a task that registers or deploys the service carries none of them into its manifest (T872:
# after the home's turn variables came, a deploy run from a task stopped at env_extra and PATH's env_value_diff).
TASK_ENV_KEYS = frozenset({TASK_DIR_ENV, *cenv.spellings(TASK_DIR_ENV), *(spelling for name in home.TURN_ENV
                                                                          for spelling in cenv.spellings(name))})
SECRET_NAME = re.compile(r"SECRET|TOKEN|PASSWORD|CREDENTIAL|(^|_)KEY($|_)")
# File paths whose name ends in _KEY (TLS private-key file path, never the key material itself).
NON_SECRET_PATH_KEYS = frozenset({"COVEY_WEB_SELFHOST_TLS_KEY", "LARK_BRIDGE_WEB_SELFHOST_TLS_KEY"})
PROXY_ENV_KEYS = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                          "http_proxy", "https_proxy", "all_proxy", "no_proxy"})
# What the Manager gives a service's process as its output by default: a Bridge appends its own log to
# <state>/bridge.log as soon as it owns the state directory, so this holds only what came before (a start
# that failed). An older Manager rotates this file at each start, no longer bridge.log (repo review E3).
CONSOLE_LOG = "bridge-console.log"
# Seconds the self-hosted page (COVEY_WEB_SELFHOST_DIR) gets after SIGTERM to close its database before SIGKILL; it ends itself at 8.
SELFHOST_STOP = 10
# Seconds a Bridge started in a new home (docs/operations.md 换主目录) gets to answer its health check before the Manager puts
# the old home back, when its manifest has no health_timeout of its own.
HOME_SWITCH_GRACE = 120
# Seconds between the Manager's looks at the 常驻浏览器 (ensure_browser): a ping over its socket.
BROWSER_CHECK = 10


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
                and (key in NON_SECRET_PATH_KEYS or not SECRET_NAME.search(key))))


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
    if "PATH" in settings:
        # A task's PATH starts with <数据根>/bin (core/home.py env): the service's own does not.
        first = str(home.bin_dir())
        settings["PATH"] = os.pathsep.join(part for part in settings["PATH"].split(os.pathsep) if part != first)
    validate_environment(settings)
    return settings


def service_environment(base, saved):
    """The environment of a service's process: ``base`` (the Manager's own) with the manifest's settings over it under
    either spelling, the Manager's marker, and both spellings of every setting (a task process of an older release
    reads only the LARK_BRIDGE_ names)."""
    env = dict(base)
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


def adopt_service_lock_root(root):
    """The Manager's adopt_lock_root: one that systemd, cron or a boot hook started has no COVEY_LOCK_ROOT of its own, and
    rotated logs and took config.lock on the cloud file while its services locked in the manifests' lock directory. A
    refusal (another value of its own, manifests that disagree) or a directory it cannot use leaves it as it was: logged,
    never a reason not to supervise."""
    had = cenv.has(LOCK_ROOT_ENV)  # One of its own is never replaced (adopt_lock_root refuses), only one put there.
    try:
        if adopt_lock_root(root, say=say):
            os.close(open_lock(root / "config.lock"))
    except (OSError, ValueError) as exc:
        if not had:
            _set_lock_root(None)
        say(f"manager keeps its own lock directory ({cenv.get(LOCK_ROOT_ENV, None) or 'none'}): {exc}")


def _set_lock_root(value):
    """This process's COVEY_LOCK_ROOT under every spelling, None for none."""
    for spelling in cenv.spellings(LOCK_ROOT_ENV):
        if value is None:
            os.environ.pop(spelling, None)
        else:
            os.environ[spelling] = value


def state_processes(state):
    """This user's processes, other than this one and its parents, with an argument that is ``state`` or a path in it under
    any name (a data root reached through a link too): its Bridge, its task runners, a compacting runner, any other that
    runs on its files. ``"<pid> <program>"`` each; None when process list cannot be read."""
    state, mine, pid = Path(state).resolve(), set(), os.getpid()
    if not os.path.isdir("/proc"):
        ppids = procfs.all_ppids()
        while pid > 1 and pid not in mine:
            mine.add(pid)
            nxt = ppids.get(pid)
            if not nxt or nxt == pid:
                break
            pid = nxt
        found = []
        try:
            out = procfs.run_ps(["ps", "-u", str(os.getuid()), "-o", "pid=,command="], timeout=5)
        except OSError:
            return None
        for line in out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) < 2 or not parts[0].isdigit():
                continue
            other_pid = int(parts[0])
            argv = parts[1].split()
            if other_pid in mine or not argv:
                continue
            if any(arg.startswith("/") and Path(arg).resolve().is_relative_to(state) for arg in argv):
                found.append(f"{other_pid} {Path(next((arg for arg in argv[1:] if arg.endswith('.py')), argv[0])).name}")
        return found
    while pid > 1 and pid not in mine:
        mine.add(pid)
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    try:
        pids = sorted(int(name) for name in os.listdir("/proc") if name.isdigit())
    except OSError:
        return None
    found = []
    for pid in pids:
        try:
            if pid in mine or os.stat(f"/proc/{pid}").st_uid != os.getuid():
                continue
            argv = [os.fsdecode(arg) for arg in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if arg]
        except OSError:
            continue
        if any(arg.startswith("/") and Path(arg).resolve().is_relative_to(state) for arg in argv):
            found.append(f"{pid} {Path(next((arg for arg in argv[1:] if arg.endswith('.py')), argv[0])).name}")
    return found


def lock_root_refusals(root, state, manifest, value):
    """Why the lock directory (COVEY_LOCK_ROOT) of the service of ``state`` cannot become ``value`` (None: none) now. A
    process that started in one lock mode locks there until it ends, and two lock directories exclude nothing
    (docs/runtime-locks.md 切换锁目录): the service must be stopped (``stop``), its Bridge gone, no process left on its
    files (task runners of every release, under any name of the data root), and ``value`` a directory its locks open in."""
    if manifest.get("desired_state") == "running":
        return [f"stop the service first (covey_service.py stop --state-dir {state}), then wait for its task runners "
                f"to end: {LOCK_ROOT_ENV} changes only with every writer stopped"]
    refusals = []
    status = read_json(status_path(root, service_key(state)), None)
    process = status.get("process") if isinstance(status, dict) else None
    if is_owned(process):
        refusals.append(f"its Bridge (pid {process.get('pid')}) is still running")
    running = state_processes(state)
    if running is None:
        refusals.append("/proc cannot be listed to see what still runs on its files")
    elif running:
        refusals.append("still running on its files: " + ", ".join(running))
    if value is not None:
        before = cenv.get(LOCK_ROOT_ENV, None)
        _set_lock_root(value)
        try:
            os.close(open_lock(root / "config.lock"))
        except (OSError, ValueError) as exc:
            refusals.append(f"{LOCK_ROOT_ENV}={value} cannot be used: {exc}")
        finally:
            _set_lock_root(before)
    return refusals


@contextlib.contextmanager
def config_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with file_lock(root / "config.lock") as fd:
        os.fchmod(fd, 0o600)
        yield


def register(root, state, command, *, workdir, profile="", log=None, environment=None, health_timeout=None,
             desired_state="running"):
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
            if profile and other and other["id"] != key and other["profile"] == profile and other["desired_state"] == "running":
                raise ValueError("another managed bridge already owns this profile")
        old = read_json(path, {})
        manifest = {"schema_version": 1, "id": key, "state_dir": str(state),
                    "workdir": str(workdir), "command": list(command), "profile": profile,
                    "log": str((log or state / CONSOLE_LOG).resolve()), "environment": environment,
                    "desired_state": desired_state, "generation": int(old.get("generation", 0)) + 1,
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
        self.reported = {}  # The error last said for each service, for when it cannot be saved (a full disk).
        # The owner's word when a service stays down and when it is back (COVEY_DOWN_NOTICE), sent through the bot's
        # lark-cli profile in the service's own environment.
        # COVEY_WEB_SELFHOST's page process (ensure_selfhost); ``identity`` tells its session's leftovers from a later process's.
        self.selfhost = {"child": None, "identity": None, "spec": None, "failures": 0, "retry_at": 0.0, "started": 0.0}
        self.notices = DownNotice(root, say, lambda manifest: service_environment(os.environ, manifest["environment"]))
        # The 常驻浏览器 (ensure_browser): the process last started here, and its backoff.
        self.browser = {"child": None, "home": None, "checked": -BROWSER_CHECK, "failures": 0, "retry_at": 0.0, "started": 0.0}

    def health_server(self, sock):
        serve(sock, lambda: {"process": process_identity(os.getpid()), "lag": time.monotonic() - self.last_tick},
              self.stop, log=say)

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
        the pass ended with. Never a reason for the pass, or the Manager, to stop."""
        if not isinstance(manifest, dict) or not isinstance(manifest.get("id"), str):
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
        if self.settle_home_switch(manifest, status):
            return None  # Its manifest is the one before the change now: the next pass replaces the Bridge.
        identity = status.get("process")
        child = self.children.get(key)
        child_rc = child.poll() if child is not None else None  # reap exits, including during explicit stop
        state = owned_state(identity)
        alive = state is True
        if not alive and isinstance(identity, dict):
            if child is not None and child_rc is None and child.pid == identity.get("pid"):
                alive = True
            elif state is None:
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

    def settle_home_switch(self, manifest, status, now=None) -> bool:
        """A change of home (core/home_switch.py, docs/operations.md 换主目录) whose new Bridge did not come up: once the
        record has stayed ``restarting`` or ``verifying`` past the manifest's health_timeout (HOME_SWITCH_GRACE when it has
        none) with no health answer from a Bridge of this generation, the manifest is put back as it was (``restore_home``
        with the record's ``previous``) and the record says ``rolled_back``: once, the record's state being an end after
        it. Nothing is read while the Bridge answers its health check. Whether it restored."""
        identity = status.get("process") if isinstance(status, dict) else None
        health = status.get("health") if isinstance(status, dict) else None
        if (is_owned(identity) and status.get("generation") == manifest.get("generation") and isinstance(health, dict)
                and health.get("process") == identity):
            return False
        from covey.core import home_switch as switches
        state = Path(manifest["state_dir"])
        record = switches.read(state)
        if record is None or record.get("state") not in (switches.RESTARTING, switches.VERIFYING):
            return False
        now = time.time() if now is None else now
        wait = float(manifest.get("health_timeout") or 0) or HOME_SWITCH_GRACE
        if now - float(record.get("at") or 0) < wait or str(record.get("to")) != str(manifest.get("workdir")):
            return False  # Not yet; or the manifest is no longer the new home's (a deploy since): not the change's to undo.
        to = Path(str(record.get("to")))
        if not to.is_dir():
            why = "新目录不在了"
        elif not os.access(to, os.R_OK | os.X_OK):
            why = "新目录进不去（权限不够），新的 Bridge 起不来"
        elif status.get("status") == "backoff":
            why = "新的 Bridge 启动后就退出了"
        else:
            why = "新的 Bridge 一直没有健康响应"
        error = f"换到新主目录后 {wait:.0f} 秒内{why}，已自动换回原来的主目录"

        def restore(found):
            restore_home(self.root, state, found.get("previous"), what="restored by the Manager")
            return {"restored_by": "manager"}
        try:
            done = switches.move(state, record["id"], switches.ROLLED_BACK, now=now, change=restore, error=error, told=False)
        except ValueError as exc:  # A deploy holds deploy.lock, or nothing to restore: said once, tried again next pass.
            if self.reported.get("home-switch") != str(exc):
                say(f"service {manifest['id'][:8]}: home switch not restored: {exc}")
            self.reported["home-switch"] = str(exc)
            return False
        self.reported.pop("home-switch", None)
        if done is not None:
            say(f"service {manifest['id'][:8]}: home switch {record['id']} rolled back after {wait:.0f}s "
                f"(status {status.get('status') or 'none'})")
        return done is not None

    def _backoff(self, status):
        """(failures, seconds to wait) once a service whose status is ``status`` has failed once more."""
        failures = int(status.get("failures", 0)) + 1
        return failures, min(self.max_delay, self.base_delay * 2 ** min(failures - 1, 12))

    def _check_running(self, manifest, key, path, status, identity, now):
        """Record a live child: its health, and replace it once it has been wholly unresponsive too long."""
        rotate_live(Path(manifest['log']), int(manifest.get('log_max_bytes', LOG_BYTES)), LOG_KEEP)
        status.update(status="running", checked_at=now)
        # A process being alive does not prove subscription readiness.
        # Consumer recovery happens inside the bridge, preserving active jobs.
        health = query('state-' + key, timeout=.5)
        if health and health.get('process') == identity:
            status['health'] = health
            self.unresponsive.pop(key, None)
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
        log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        rotate_live(log, int(manifest.get('log_max_bytes', LOG_BYTES)), LOG_KEEP)  # By size, not at each start.
        env = service_environment(os.environ, manifest["environment"])
        tmp = tmpdir(state, env)
        tmp.mkdir(parents=True, exist_ok=True, mode=0o700)
        env.update(PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp))
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            child = subprocess.Popen(manifest["command"], cwd=manifest["workdir"], env=env,
                                     stdin=subprocess.DEVNULL, stdout=fd, stderr=fd, start_new_session=True)
        finally:
            os.close(fd)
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
            rotate_live(Path(want["log"]), LOG_BYTES, LOG_KEEP)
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
        log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        Path(want["env"]["COVEY_WEB_DB_DIR"]).mkdir(parents=True, exist_ok=True, mode=0o700)
        rotate_live(log, LOG_BYTES, LOG_KEEP)
        # Not the Manager's whole environment: the page needs no setting or token of the services. PATH is the service's.
        keep = RUNTIME_ENV_KEYS | PROXY_ENV_KEYS | {"HOME", "USER", "TZ", "NODE_EXTRA_CA_CERTS"}
        env = {**{name: value for name, value in os.environ.items() if name in keep}, **({"PATH": want["path"]} if want.get("path") else {}),
               **want["env"], "COVEY_WEB_PARENT_PID": str(os.getpid())}  # The page ends itself once this Manager is gone (a SIGKILL).
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            child = subprocess.Popen([node, *want["argv"][1:]], cwd=want["dir"], env=env, stdin=subprocess.DEVNULL,
                                     stdout=fd, stderr=fd, start_new_session=True)
        finally:
            os.close(fd)
        state.update(child=child, identity=process_identity(child.pid), spec=want, started=now)
        say(f"web selfhost started pid={child.pid} port={want['port']}")

    def ensure_browser(self):
        """The 常驻浏览器 (service/browser_host.py) runs while a service is meant to run on a data home with Playwright: started
        from the release the service's command runs when its socket does not answer (again after an exit, with the services'
        backoff), replaced once idle when it runs other code than that release's (a deploy), stopped when no service wants
        it. Not stopped with the Manager: a deploy keeps the topics' pages. Looked at every BROWSER_CHECK seconds."""
        try:
            self._browser_pass()
        except Exception as exc:  # noqa: BLE001 - never the services' problem
            if self.reported.get("browser") != type(exc).__name__:
                say(f"browser: pass failed: {type(exc).__name__}: {exc}")
            self.reported["browser"] = type(exc).__name__
        else:
            self.reported.pop("browser", None)

    def _browser_pass(self):
        state, now = self.browser, time.monotonic()
        if now - state["checked"] < BROWSER_CHECK:
            return
        state["checked"] = now
        child = state["child"]
        if child is not None and child.poll() is not None:
            state["child"] = None
            if now - state["started"] < 300:
                state["failures"], delay = self._backoff({"failures": state["failures"]})
                state["retry_at"] = now + delay
                say(f"browser pid={child.pid} exited rc={child.returncode} (failure {state['failures']}); starting again in {delay:.0f}s")
        elif child is not None and now - state["started"] >= 300:
            state["failures"] = 0  # Ran a while: the next exit backs off from the start.
        want = browser_host.wanted(self.root, os.environ, service_environment)
        home = want["home"] if want else state["home"]  # None wanted: the one looked after so far, if any, is stopped.
        if home is None:
            return
        state["home"] = home
        try:
            answer = browser_client.ping(home, timeout=3)
        except browser_client.Unreachable:
            answer = None
        except OSError:
            return  # It answers slowly (a page's work on its loop): left as it is.
        if answer and (want is None or (browser_host.runs_other_code(answer, want["release"]) and not answer.get("busy"))):
            browser_client.call(home, {"cmd": "stop"}, timeout=10)
            say(f"browser pid={answer.get('pid')} stopped: " + ("no service wants it" if want is None else
                                                                 f"code={answer.get('code')} version={answer.get('version')} -> "
                                                                 f"{browser_host.code_version(want['release'], browser_host.CODE_SOURCES)}"))
            return
        if answer or want is None or now < state["retry_at"]:
            return
        state.update(child=browser_host.start(want["python"], home, want["env"], want["release"]), started=now)
        say(f"browser started pid={state['child'].pid} home={home} release={Path(want['release']).name}")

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
        adopt_service_lock_root(self.root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        recorded = self.record()
        signal.signal(signal.SIGTERM, lambda *_: self.stop.set())
        signal.signal(signal.SIGINT, lambda *_: self.stop.set())
        threading.Thread(target=self.health_server, args=(lock,), daemon=True).start()
        say(f"manager started pid={os.getpid()} release={Path(__file__).resolve().parents[2].name}")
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
                    self.ensure_browser()
                    rotate_live(self.root / 'manager.log', LOG_BYTES, LOG_KEEP)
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
                             + ("COVEY_NODE_LISTEN" if unset else "COVEY_NODE_LISTEN=0.0.0.0:9800"))
        if any(set(cenv.spellings(name)) & set(cenv.spellings(other)) for other in changes):
            raise ValueError(f"{name} is given twice")
        changes[name] = None if unset else value
    return changes


# What a turn's environment has for that turn alone (app/turns/runner.py, core/home.py, backends/claude/bridge.py and
# turn_relay.py): its markers and the per-turn knobs of its Claude Code; agy's gateway relay (AGY_LLM_GATEWAY_*) too.
TURN_ONLY_ENV = frozenset({TASK_DIR_ENV, OLD_TASK_DIR_ENV, "CLAUDECODE", "COVEY_TOPIC",
                           "CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY", "COVEY_CLAUDE_RELAY_ENDPOINT",
                           "COVEY_CLAUDE_RELAY_UPSTREAM"})
# A Claude turn through a gateway: its relay's address on this machine and the placeholder keys set beside it.
TURN_RELAY_ENV = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def outside_turn(environ):
    """``environ`` for a Manager to start from, and so its Bridges: in a shell of a turn (it has a task directory),
    without what that turn alone had (TURN_ONLY_ENV, AGY_LLM_GATEWAY_*, an ANTHROPIC_BASE_URL on this machine and the
    keys beside it). Kept, every Harness of every service went on sending to a relay that ended with that turn.
    Anywhere else, as it is: the owner's own settings (an upstream ANTHROPIC_BASE_URL) stay."""
    if TASK_DIR_ENV not in environ:  # A task runner sets both spellings; one of an older release only the old one.
        return dict(environ)
    relay = urlsplit(environ.get("ANTHROPIC_BASE_URL") or "").hostname in LOOPBACK_HOSTS
    return {name: value for name, value in environ.items()
            if name not in TURN_ONLY_ENV and not name.startswith("AGY_LLM_GATEWAY_")
            and not (relay and name in TURN_RELAY_ENV)}


def manager_environment(root, mine=True):
    """The environment a service's Bridge starts from besides its manifest (service_environment): that of the running
    Manager (core/procfs.py pid_environ: /proc, or on macOS what ``ps -E`` reads), else this process's own as a Manager
    ensure_manager would start has it (outside_turn; ``mine`` False: {}); None when the running Manager's cannot be read."""
    identity = (read_json(root / "manager.json", None) or {}).get("process")
    if not is_owned(identity):
        return outside_turn(os.environ) if mine else {}
    try:
        pid = int(identity["pid"])
    except (ValueError, KeyError, TypeError):
        return None
    return procfs.pid_environ(pid)


def restart_refusals(state):
    """What a restart of the Bridge of ``state`` would cut short now, as scripts/deploy_bridge.sh's pre-checks see it:
    jobs it would interrupt (restart_blockers), a launch form creating its worktree, a 代答 batch being sent."""
    from covey.core import run_dir  # Only here: the Manager itself never loads the job records.
    refusals = [f"job #{row.get('job_id')} ({row.get('status')}) would be interrupted"
                for row in run_dir.restart_blockers(state, run_dir.live_keys(state))]
    for folder, status, what in (("launch-forms", "creating_worktree", "a launch form is creating its worktree"),
                                 ("proxy/batches", "sending", "a 代答 batch is being sent")):
        for path in sorted((state / folder).glob("*.json")):
            record = read_json(path, None)
            if isinstance(record, dict) and record.get("status") == status:
                refusals.append(f"{what} ({path.stem[:12]})")
    return refusals


@contextlib.contextmanager
def deploy_lock(root, take=True, what="covey_service.py set"):
    """<root>/deploy.lock, the one scripts/deploy_bridge.sh holds through a deploy, held while a setting changes (not
    kept when ``take`` is False: a dry run only looks; ``what`` the holder's line names); ValueError when a deploy holds it."""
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


def change_settings(root, state, changes, *, dry_run=False):
    """Change the deployment settings ``changes`` names ({name: value, None to remove it}) in the service manifest of
    ``state`` and register it again with its own command, workdir, profile, log and health timeout: what
    docs/deploy.md 改设置后重新注册 does from a terminal that loaded the manifest's environment, without a terminal.
    The generation goes up by one and the Manager replaces the Bridge. COVEY_LOCK_ROOT is the other way round: only on
    a stopped service with nothing left on its files (lock_root_refusals), which stays stopped. Refused (ValueError):
    a service that is not registered or is stopped, a name the manifest does not keep (a credential's, anything but
    COVEY_*, LARK_*_BRIDGE_*, PATH, LANG, CODEX_HOME, CLAUDE_CONFIG_DIR, DSH_HOME and the proxy variables), a value it
    cannot keep, what scripts/deploy_bridge.sh's pre-check stops (a loosened permission variable, jobs a restart would
    interrupt, a deploy running), and an unset the Manager's own environment would undo. ``dry_run``: the report of
    what would change, nothing changed. The report: {state_dir, changed: {name: {from, to}}, dry_run, generation}."""
    from covey.core.ignored_env import loosened
    state = Path(state).expanduser().resolve()
    with deploy_lock(root, take=not dry_run):
        manifest = read_json(manifest_path(root, service_key(state)), None)
        if not isinstance(manifest, dict):
            raise ValueError(f"no service is registered for {state} in {root}: register it first (./install or "
                             "scripts/bootstrap_harness_bridge.sh)")
        stopped = ValueError("the service is stopped: start it first (covey_service.py start), then change the setting")
        if manifest.get("desired_state") != "running" and not any(
                set(cenv.spellings(name)) & set(cenv.spellings(LOCK_ROOT_ENV)) for name in changes):
            raise stopped
        old = dict(manifest.get("environment") or {})
        new, changed, inherited = dict(old), {}, None
        for name, value in changes.items():
            if not persistable(name):
                raise ValueError(f"{name} is not kept in a service manifest: " + (
                    "the Manager, the boot watchdog or a task sets it itself" if name in MANAGER_ENV_KEYS | TASK_ENV_KEYS
                    else "its name looks like a credential's, and credentials never go into one"
                    if SECRET_NAME.search(name) and name not in NON_SECRET_PATH_KEYS else
                    "only COVEY_* and LARK_*_BRIDGE_* settings, PATH, LANG, CODEX_HOME, CLAUDE_CONFIG_DIR, DSH_HOME "
                    "and the proxy variables are (docs/configuration.md 服务清单里的环境变量)"))
            spellings = cenv.spellings(name)
            before = next((old[spelling] for spelling in spellings if spelling in old), None)  # As cenv.get reads it.
            if value is None and before is not None and LOCK_ROOT_ENV in spellings:
                # This command took the manifests' (adopt_lock_root), a Manager it starts takes theirs: only the running
                # Manager's own start (a boot command that names it) would put it back.
                kept = next((spelling for spelling in spellings if spelling in (manager_environment(root, False) or {})), None)
                if kept:
                    raise ValueError(f"{kept} is in the running Manager's own environment (its boot command), so the "
                                     "Bridge would still get it: install its boot configuration again without it and "
                                     "replace the Manager first")
            elif value is None and before is not None:
                if inherited is None:
                    inherited = manager_environment(root) or {}
                kept = next((spelling for spelling in spellings if spelling in inherited), None)
                if kept:
                    raise ValueError(f"{kept} is also in the Manager's own environment, so the Bridge would still get it "
                                     f"once the manifest no longer has it: clear it from the Manager's environment and "
                                     f"replace the Manager first")
            for spelling in spellings:
                new.pop(spelling, None)
            if value is not None:
                new[spellings[-1]] = value  # The manifest's spelling (core/env.py canonical).
            if before != value:
                changed[spellings[-1]] = {"from": before, "to": value}
        report = {"state_dir": str(state), "changed": changed, "dry_run": dry_run,
                  "generation": manifest.get("generation"),
                  **({"lock_root": cenv.get(LOCK_ROOT_ENV)} if cenv.has(LOCK_ROOT_ENV) else {})}
        if not changed:
            return report
        switch = next((changed[name]["to"] for name in cenv.spellings(LOCK_ROOT_ENV) if name in changed), False)
        if switch is False and manifest.get("desired_state") != "running":
            raise stopped
        validate_environment(new)
        # A lock directory changes on a stopped, drained service, which a restart cuts nothing of (lock_root_refusals).
        refusals = loosened(new) + (restart_refusals(state) if switch is False else
                                    lock_root_refusals(root, state, manifest, switch))
        if refusals:
            raise ValueError("not changed: " + "; ".join(refusals))
        if dry_run:
            return report
        registered = register(root, state, manifest["command"], workdir=Path(manifest["workdir"]),
                              profile=manifest.get("profile", ""), log=Path(manifest["log"]), environment=new,
                              health_timeout=manifest.get("health_timeout"),
                              desired_state="running" if switch is False else "stopped")
    if switch is not False:
        # Stays stopped: the running Manager keeps the lock directory it started with until it is replaced, and one this
        # command starts takes this one. Then start it (docs/runtime-locks.md 切换锁目录).
        _set_lock_root(switch)
        report["then"] = ("replace the running Manager (the process manager.json names), then covey_service.py start "
                          f"--state-dir {state}")
    ensure_manager(root)
    return {**report, "generation": registered["generation"]}


def _pref_migrated(state: Path, canonical: str) -> bool:
    """Whether a migrated preference variable has safely landed in web settings JSON."""
    from covey.core import migrate, switches
    if migrate.PREFS_V1 in migrate.done(state):
        return True
    rel, key = switches.MIGRATED_PREF_ENV[canonical]
    data = read_json(state / rel, {})
    return isinstance(data, dict) and key in data


def prune_environment(root, state, apply=False):
    """Inspect or remove retired, migrated-preference and redundant-default variables from a service manifest.

    Defaults to dry-run (``apply=False``): touches nothing and reports what would be pruned, skipped and kept.
    With ``apply=True`` (under deploy_lock), writes the pruned environment back through ``register`` so generation
    increments and the Manager restarts the Bridge cleanly.
    """
    from covey.core import switches
    from covey.core.ignored_env import loosened
    state = Path(state).expanduser().resolve()
    with deploy_lock(root, take=bool(apply), what="covey_service.py prune-env"):
        manifest = read_json(manifest_path(root, service_key(state)), None)
        if not isinstance(manifest, dict):
            raise ValueError(f"no service is registered for {state} in {root}: register it first (./install or "
                             "scripts/bootstrap_harness_bridge.sh)")
        old = dict(manifest.get("environment") or {})
        inherited = manager_environment(root, mine=False) or {}
        new, pruned, skipped = dict(old), {}, {}
        reasons = {
            "retired": "已退役，新版本不再读取",
            "migrated_pref": "已迁入网页设置",
            "redundant_default": "与默认生效值一致，无需再写进服务清单",
        }
        for key in sorted(old):
            kind, canonical = switches.classify_prunable(key, old[key])
            if kind == "keep":
                continue
            if kind == "migrated_pref" and not _pref_migrated(state, canonical):
                skipped[key] = {"reason": "尚未完成 prefs_v1 迁移，先重启服务让偏好迁入网页设置后再清理"}
                continue
            kept_in_mgr = next((sp for sp in cenv.spellings(key) if sp in inherited), None)
            if kept_in_mgr:
                skipped[key] = {"reason": f"运行中的 Manager 环境里也有 {kept_in_mgr}，只删清单仍会继承"}
                continue
            new.pop(key, None)
            pruned[key] = {"value": switches.shown_value(old[key]), "reason": reasons[kind]}
        report = {
            "state_dir": str(state),
            "apply": bool(apply),
            "dry_run": not apply,
            "generation": manifest.get("generation"),
            "before_count": len(old),
            "after_count": len(new),
            "pruned": pruned,
            "skipped": skipped,
            "kept": sorted(new),
        }
        if not apply or not pruned:
            return report
        validate_environment(new)
        refusals = loosened(new) + (restart_refusals(state) if manifest.get("desired_state") == "running" else [])
        if refusals:
            raise ValueError("not pruned: " + "; ".join(refusals))
        registered = register(root, state, manifest["command"], workdir=Path(manifest["workdir"]),
                              profile=manifest.get("profile", ""), log=Path(manifest["log"]), environment=new,
                              health_timeout=manifest.get("health_timeout"),
                              desired_state=manifest.get("desired_state", "running"))
    ensure_manager(root)
    return {**report, "generation": registered["generation"]}


class Refused(ValueError):
    """``move_home`` made no change: a restart now would cut short what ``refusals`` lists (restart_refusals)."""

    def __init__(self, refusals):
        self.refusals = list(refusals)
        super().__init__("not changed: " + "; ".join(self.refusals))


def with_workdir(command, workdir) -> list:
    """``command`` with the value of its ``--workdir`` (``--workdir X`` or ``--workdir=X``) set to ``workdir``; ValueError for
    one without it (a service registered by hand that takes its home some other way is never moved)."""
    out, found = list(command), False
    for index, word in enumerate(out):
        if word == "--workdir" and index + 1 < len(out):
            out[index + 1], found = str(workdir), True
        elif word.startswith("--workdir="):
            out[index], found = "--workdir=" + str(workdir), True
    if not found:
        raise ValueError("the service's command has no --workdir to change")
    return out


def install_record(root, manifest) -> Path:
    """The data root's install.json (service/installer.py ``recorded_workdir``: where a re-run of ./install takes the home from):
    in the data root the manifest's COVEY_DATA_HOME names, else the one ``root`` (<数据根>/bridge-services) is in."""
    saved = manifest.get("environment") if isinstance(manifest.get("environment"), dict) else {}
    named = cenv.get("COVEY_DATA_HOME", None, saved)
    return (Path(named).expanduser() if named else Path(root).parent) / "install.json"


def _set_home(root, state, workdir, command, install_workdir, *, what):
    """The manifest of ``state`` with ``workdir`` and ``command``, the generation up by one, and install.json's ``workdir`` set
    to ``install_workdir`` when it has one (never made); the new generation. Under deploy_lock (the caller's) and config_lock."""
    key = service_key(state)
    with config_lock(root):
        path = manifest_path(root, key)
        manifest = read_json(path, None)
        if not isinstance(manifest, dict):
            raise ValueError(f"no service is registered for {state} in {root}")
        record = install_record(root, manifest)
        manifest.update(workdir=str(workdir), command=list(command), generation=int(manifest.get("generation", 0)) + 1)
        save(path, manifest)
    if install_workdir is not None:
        installed = read_json(record, None) if record.is_file() else None
        if isinstance(installed, dict) and isinstance(installed.get("workdir"), str):
            installed["workdir"] = str(install_workdir)
            save(record, installed)
    say(f"service {key[:8]}: home -> {workdir} ({what}), generation {manifest['generation']}")
    return manifest["generation"]


def move_home(root, state, workdir, *, check=True, before=None) -> dict:
    """The one way a service's home (its ``--workdir``) changes (docs/operations.md 换主目录; app/launch/home_switch.py): under
    deploy_lock, the manifest's ``workdir`` and the ``--workdir`` of its command become ``workdir``, so does the data root's
    install.json ``workdir`` when it has one (else a re-run of ./install would register the old home again), and the
    generation goes up by one: the Manager replaces the Bridge. change_settings never takes the home. ValueError: not
    registered or stopped, ``workdir`` not a directory, a command without ``--workdir``, a deploy running; ``check`` (the
    default) also refuses (Refused) while restart_refusals lists something. ``before(previous)`` runs under the lock before
    anything is written, with what ``restore_home`` puts back to undo it ({workdir, command, generation, install_workdir});
    an exception of its own stops the change. {previous, generation, workdir}."""
    state, workdir = Path(state).expanduser().resolve(), Path(workdir).expanduser().resolve()
    if not workdir.is_dir():
        raise ValueError(f"the new home is not a directory: {workdir}")
    with deploy_lock(root, what="home switch"):
        manifest = read_json(manifest_path(root, service_key(state)), None)
        if not isinstance(manifest, dict):
            raise ValueError(f"no service is registered for {state} in {root}")
        if manifest.get("desired_state") != "running":
            raise ValueError("the service is stopped: start it first")
        command = with_workdir(manifest["command"], workdir)
        if check:
            refusals = restart_refusals(state)
            if refusals:
                raise Refused(refusals)
        installed = read_json(install_record(root, manifest), None) if install_record(root, manifest).is_file() else None
        previous = {"workdir": manifest["workdir"], "command": list(manifest["command"]),
                    "generation": manifest.get("generation"),
                    "install_workdir": installed.get("workdir") if isinstance(installed, dict)
                    and isinstance(installed.get("workdir"), str) else None}
        if before is not None:
            before(previous)
        generation = _set_home(root, state, workdir, command, str(workdir) if previous["install_workdir"] else None,
                               what="moved")
    ensure_manager(root)
    return {"previous": previous, "generation": generation, "workdir": str(workdir)}


def restore_home(root, state, previous, *, what="restored") -> int:
    """``previous`` (``move_home``'s) put back under deploy_lock: the manifest's ``workdir`` and command as they were, install.json's
    ``workdir`` when it had one, the generation up by one; never refused for what a restart would cut short (the new home
    did not come up). ValueError when a deploy runs or ``previous`` is not one. The new generation."""
    if not isinstance(previous, dict) or not isinstance(previous.get("workdir"), str) \
            or not isinstance(previous.get("command"), list) or not all(isinstance(word, str) for word in previous["command"]):
        raise ValueError("nothing to restore: the change kept no previous manifest")
    state = Path(state).expanduser().resolve()
    with deploy_lock(root, what="home switch restore"):
        generation = _set_home(root, state, previous["workdir"], previous["command"], previous.get("install_workdir"),
                               what=what)
    ensure_manager(root)
    return generation


def ensure_manager(root):
    probe = instance_lock("manager-" + service_key(root))
    if probe is None:
        return
    probe.close()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(root / "manager.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        subprocess.Popen([sys.executable, "-B", str(entry_script("covey_service.py")), "--root", str(root), "run"],
                         env=outside_turn(os.environ), stdin=subprocess.DEVNULL, stdout=fd, stderr=fd,
                         start_new_session=True)
    finally:
        os.close(fd)


def main(argv=None):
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
        p = sub.add_parser(action, help=f"{action} deployment settings in the service manifest and register it again "
                                         "(docs/configuration.md)")
        p.add_argument("--state-dir", type=Path, required=True)
        p.add_argument("--dry-run", action="store_true", help="print what would change; change nothing")
        p.add_argument("settings", nargs="+", metavar=words)
    prune = sub.add_parser("prune-env", help="inspect or remove retired/redundant environment variables from a service manifest")
    prune.add_argument("--state-dir", type=Path, required=True)
    prune.add_argument("--dry-run", action="store_true", help="print what would be pruned without changing the manifest (default)")
    prune.add_argument("--apply", action="store_true", help="write the pruned environment back to the service manifest")
    run = sub.add_parser("run")
    run.add_argument("--interval", type=float, default=2, help=argparse.SUPPRESS)  # seconds between reconciles
    args = parser.parse_args(argv)
    root = args.root.expanduser().resolve()
    if args.action == "run":
        log_to(root / "manager.log")
        return Manager(root, interval=args.interval).run()
    if args.action != "status" and not (args.action == "prune-env" and not args.apply):
        adopt_lock_root(root)
    if args.action in ("set", "unset"):
        changes = parse_settings(args.settings, unset=args.action == "unset")
        print(json.dumps(change_settings(root, args.state_dir, changes, dry_run=args.dry_run), ensure_ascii=False))
        return 0
    if args.action == "prune-env":
        if args.dry_run and args.apply:
            parser.error("prune-env takes --dry-run or --apply, not both")
        print(json.dumps(prune_environment(root, args.state_dir, apply=args.apply), ensure_ascii=False))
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
