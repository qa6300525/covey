"""Ark Connector 兼容承载层：在无 systemd 用户态的 Linux（如 Debian 12 + runit）或标准 systemd 宿主上统一管理 ark-keyring、ark-agentd、ark-connector-broker。

默认关闭（不注册后台线程、不改动现有 Manager/Bridge 与官方凭据流程）；仅在显式调用
``python3 -B -m covey.service.ark_hosting <subcommand>`` 时运行。不读取、不打印也不写入任何凭据或密钥。
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import grp
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time

from covey.core import env as cenv
from covey.core import paths
from covey.core.state import read_json, write_durable_json

BACKEND_ENV = "COVEY_ARK_HOSTING"
DIR_ENV = "COVEY_ARK_HOSTING_DIR"
RUNTIME_DIR_ENV = "COVEY_ARK_RUNTIME_DIR"
STATE_HOME_ENV = "COVEY_ARK_STATE_HOME"
ARK_ROOT_ENV = "COVEY_ARK_ROOT"
SYSTEM_RUNIT_DIR_ENV = "COVEY_ARK_RUNIT_SYSTEM_DIR"

DEFAULT_ARK_ROOT = Path("/usr/lib/ark-connector-headless/runtime/current")
DEFAULT_SYSTEM_RUNIT_DIR = Path("/etc/service")
DEFAULT_FOLDER = "ark-connector"

DBUS_SERVICE = "ark-dbus"
KEYRING_SERVICE = "ark-keyring"
AGENTD_SERVICE = "ark-agentd"
BROKER_SERVICE = "ark-connector-broker"

ARK_SERVICES = (KEYRING_SERVICE, AGENTD_SERVICE, BROKER_SERVICE)
ALL_RUNIT_SERVICES = (DBUS_SERVICE, KEYRING_SERVICE, AGENTD_SERVICE, BROKER_SERVICE)

SYSTEMD_UNITS = {
    KEYRING_SERVICE: "ark-keyring.service",
    AGENTD_SERVICE: "ark-agentd.service",
    BROKER_SERVICE: "ark-connector-broker.service",
}

HOSTING_RECEIPT = "hosting.json"
SUPERVISOR_META = "supervisor.json"
ENV_SCRIPT = "env.sh"

_SV_STATUS_RE = re.compile(r"^(run|down|finish):\s+([^:]+):\s*(.*)$")
_SV_PID_RE = re.compile(r"\(pid\s+(\d+)\)\s+(\d+)s")
_SENSITIVE_KEY_RE = re.compile(r"(token|secret|password|key|cookie|auth|credential)", re.I)
_LOOPBACK_NO_PROXY = ("127.0.0.1", "localhost", "::1")


@dataclass(frozen=True)
class ServiceSpec:
    name: str
    description: str
    argv: tuple[str, ...]
    restart_delay_sec: int
    wait_dbus: bool = True
    wait_secrets: bool = False
    wait_broker_sock: bool = False
    include_user_bin: bool = False


@dataclass(frozen=True)
class HostingConfig:
    backend: str
    hosting_dir: Path
    runtime_dir: Path
    state_home: Path
    ark_root: Path
    system_runit_dir: Path
    user: str
    uid: int
    gid: int
    home: Path
    dbus_address: str
    manage_dbus: bool
    python_bin: str = "/usr/bin/python3"
    dbus_bin: str = "/usr/bin/dbus-daemon"
    gdbus_bin: str = "/usr/bin/gdbus"
    ark_cli_bin: str = "/usr/bin/ark-connector"


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _run(run, argv, *, env=None, timeout=15):
    return run(argv, capture_output=True, text=True, env=env, timeout=timeout, check=False)


def _merged_no_proxy(existing: str = "") -> str:
    items = [part.strip() for part in existing.split(",") if part.strip()]
    for host in _LOOPBACK_NO_PROXY:
        if host not in items:
            items.append(host)
    return ",".join(items)


def _is_safe_private_dir(path: Path, uid: int) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == uid and (stat.S_IMODE(st.st_mode) & 0o077) == 0


def ensure_private_dir(path: Path, uid: int) -> Path:
    """Create or validate a user-owned 0700 directory without following symlinks."""
    path = Path(path)
    if not path.is_absolute():
        raise ValueError(f"managed directory must be absolute: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
        raise ValueError(f"managed path is not a real directory: {path}")
    if st.st_uid != uid:
        raise ValueError(f"managed directory owner mismatch ({st.st_uid} != {uid}): {path}")
    if stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(path, 0o700)
    return path


def _parse_unix_bus_path(address: str) -> Path | None:
    if not address or not address.startswith("unix:"):
        return None
    for part in address[5:].split(","):
        if part.startswith("path="):
            raw = part[5:]
            return Path(raw) if raw.startswith("/") else None
    return None


def _socket_connectable(path: Path, timeout: float = 1.0) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    if not stat.S_ISSOCK(st.st_mode):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(path))
            return True
    except OSError:
        return False


def _user_info(user: str | None = None) -> tuple[str, int, int, Path]:
    if user:
        entry = pwd.getpwnam(user)
    else:
        entry = pwd.getpwuid(os.getuid())
    if entry.pw_uid == 0:
        raise ValueError("Ark Connector services require an ordinary non-root user")
    return entry.pw_name, entry.pw_uid, entry.pw_gid, Path(entry.pw_dir)


def user_systemd_usable(run=subprocess.run, environ=None) -> bool:
    if not shutil.which("systemctl"):
        return False
    env = dict(os.environ if environ is None else environ)
    try:
        proc = _run(run, ["systemctl", "--user", "show-environment"], env=env, timeout=5)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def runit_usable() -> bool:
    return all(shutil.which(cmd) for cmd in ("runsvdir", "runsv", "sv"))


def detect_backend(requested: str = "auto", *, run=subprocess.run, environ=None) -> tuple[str, str]:
    """Select hosting backend without hardcoding systemd as the only path."""
    env = os.environ if environ is None else environ
    choice = (requested or "").strip().lower()
    if not choice or choice == "auto":
        env_choice = str(cenv.get(BACKEND_ENV, "", env)).strip().lower()
        if env_choice in ("runit", "systemd"):
            choice = env_choice
        else:
            choice = "auto"
    if choice == "systemd":
        if user_systemd_usable(run=run, environ=env):
            return "systemd", "explicitly requested and user systemd manager responded"
        raise ValueError("requested backend 'systemd' is unavailable: systemctl --user cannot reach a user manager")
    if choice == "runit":
        if runit_usable():
            return "runit", "explicitly requested and runit toolchain (runsvdir/runsv/sv) is present"
        raise ValueError("requested backend 'runit' is unavailable: runsvdir/runsv/sv not found in PATH")
    if choice != "auto":
        raise ValueError(f"unsupported backend {choice!r}; expected auto, runit or systemd")
    if user_systemd_usable(run=run, environ=env):
        return "systemd", "user systemd manager responded to systemctl --user"
    if runit_usable():
        return "runit", "no user systemd manager; runit toolchain (runsvdir/runsv/sv) is available"
    raise ValueError("no supported hosting backend found (neither user systemd nor runit runsvdir/runsv/sv)")


def resolve_config(
    *,
    backend: str = "auto",
    hosting_dir: str | Path | None = None,
    runtime_dir: str | Path | None = None,
    state_home: str | Path | None = None,
    ark_root: str | Path | None = None,
    system_runit_dir: str | Path | None = None,
    user: str | None = None,
    manage_dbus: bool | None = None,
    run=subprocess.run,
    environ=None,
) -> tuple[HostingConfig, str]:
    env = os.environ if environ is None else environ
    picked_backend, reason = detect_backend(backend, run=run, environ=env)
    uname, uid, gid, home = _user_info(user)
    if not home.is_dir():
        env_home = (env.get("HOME") or "").strip()
        if env_home and Path(env_home).is_dir():
            home = Path(env_home)

    raw_hosting = hosting_dir or cenv.get(DIR_ENV, "", env).strip()
    resolved_hosting = Path(raw_hosting).expanduser().resolve() if raw_hosting else (paths.data_home() / DEFAULT_FOLDER).resolve()

    raw_state = state_home or cenv.get(STATE_HOME_ENV, "", env).strip()
    resolved_state = Path(raw_state).expanduser().resolve() if raw_state else Path(f"/var/lib/ark-connector/users/{uid}/state")

    raw_ark_root = ark_root or cenv.get(ARK_ROOT_ENV, "", env).strip()
    resolved_ark_root = Path(raw_ark_root).expanduser() if raw_ark_root else DEFAULT_ARK_ROOT

    raw_sys_dir = system_runit_dir or cenv.get(SYSTEM_RUNIT_DIR_ENV, "", env).strip()
    resolved_sys_dir = Path(raw_sys_dir).expanduser() if raw_sys_dir else DEFAULT_SYSTEM_RUNIT_DIR

    raw_runtime = runtime_dir or cenv.get(RUNTIME_DIR_ENV, "", env).strip()
    if raw_runtime:
        resolved_runtime = Path(raw_runtime).expanduser().resolve()
    else:
        env_xdg_runtime = (env.get("XDG_RUNTIME_DIR") or "").strip()
        std_run_user = Path(f"/run/user/{uid}")
        if env_xdg_runtime and _is_safe_private_dir(Path(env_xdg_runtime), uid):
            resolved_runtime = Path(env_xdg_runtime).resolve()
        elif _is_safe_private_dir(std_run_user, uid):
            resolved_runtime = std_run_user
        else:
            resolved_runtime = (resolved_hosting / "run" / str(uid)).resolve()

    existing_bus = (env.get("DBUS_SESSION_BUS_ADDRESS") or "").strip()
    existing_bus_sock = _parse_unix_bus_path(existing_bus)
    bus_sock = resolved_runtime / "bus"
    if picked_backend == "systemd":
        dbus_address = existing_bus or f"unix:path={bus_sock}"
        need_dbus = False
    else:
        if manage_dbus is False:
            dbus_address = existing_bus or f"unix:path={bus_sock}"
            need_dbus = False
        elif manage_dbus is True:
            dbus_address = f"unix:path={bus_sock}"
            need_dbus = True
        elif existing_bus_sock and _socket_connectable(existing_bus_sock):
            dbus_address = existing_bus
            need_dbus = False
        else:
            dbus_address = f"unix:path={bus_sock}"
            need_dbus = True

    cfg = HostingConfig(
        backend=picked_backend,
        hosting_dir=resolved_hosting,
        runtime_dir=resolved_runtime,
        state_home=resolved_state,
        ark_root=resolved_ark_root,
        system_runit_dir=resolved_sys_dir,
        user=uname,
        uid=uid,
        gid=gid,
        home=home,
        dbus_address=dbus_address,
        manage_dbus=need_dbus,
        python_bin=shutil.which("python3") or "/usr/bin/python3",
        dbus_bin=shutil.which("dbus-daemon") or "/usr/bin/dbus-daemon",
        gdbus_bin=shutil.which("gdbus") or "/usr/bin/gdbus",
        ark_cli_bin=shutil.which("ark-connector") or "/usr/bin/ark-connector",
    )
    return cfg, reason


def service_specs(cfg: HostingConfig) -> dict[str, ServiceSpec]:
    """Exact official Ark Connector service commands derived from ark-connector-headless 0.2.53 units."""
    keyring_script = cfg.ark_root / "libexec" / "ark-keyring.py"
    agentd_bin = cfg.ark_root / "bin" / "ark-agentd"
    cli_bin = cfg.ark_root / "bin" / "ark-connector-cli"
    specs = {
        KEYRING_SERVICE: ServiceSpec(
            name=KEYRING_SERVICE,
            description="Ark Connector headless keyring",
            argv=(cfg.python_bin, "-I", str(keyring_script)),
            restart_delay_sec=5,
            wait_dbus=True,
        ),
        AGENTD_SERVICE: ServiceSpec(
            name=AGENTD_SERVICE,
            description="Ark Connector agent daemon and LLM proxy",
            argv=(str(agentd_bin),),
            restart_delay_sec=2,
            wait_dbus=True,
            wait_secrets=True,
        ),
        BROKER_SERVICE: ServiceSpec(
            name=BROKER_SERVICE,
            description="Ark Connector user command broker",
            argv=(str(cli_bin), "--arkcli-broker"),
            restart_delay_sec=2,
            wait_dbus=True,
            wait_broker_sock=True,
            include_user_bin=True,
        ),
    }
    if cfg.manage_dbus:
        specs = {
            DBUS_SERVICE: ServiceSpec(
                name=DBUS_SERVICE,
                description="User session D-Bus for Ark Connector",
                argv=(cfg.dbus_bin, "--session", f"--address={cfg.dbus_address}", "--nofork", "--nopidfile"),
                restart_delay_sec=2,
                wait_dbus=False,
            ),
            **specs,
        }
    return specs


def service_runtime_env(cfg: HostingConfig, *, base_env=None, include_user_bin: bool = True) -> dict[str, str]:
    """Clean, credential-free environment required by Ark Connector daemons and CLI."""
    src = os.environ if base_env is None else base_env
    path_parts = []
    if include_user_bin:
        for candidate in (cfg.home / ".local/bin", cfg.home / ".local/share/byted-arkcli/bin"):
            path_parts.append(str(candidate))
    for p in (src.get("PATH") or "/usr/local/bin:/usr/bin:/bin").split(":"):
        if p and p not in path_parts:
            path_parts.append(p)
    no_proxy = _merged_no_proxy(src.get("NO_PROXY") or src.get("no_proxy") or "")
    env = {
        "HOME": str(cfg.home),
        "USER": cfg.user,
        "LOGNAME": cfg.user,
        "PATH": ":".join(path_parts),
        "LANG": src.get("LANG") or "C.UTF-8",
        "XDG_RUNTIME_DIR": str(cfg.runtime_dir),
        "XDG_STATE_HOME": str(cfg.state_home),
        "DBUS_SESSION_BUS_ADDRESS": cfg.dbus_address,
        "NO_PROXY": no_proxy,
        "no_proxy": no_proxy,
    }
    if src.get("XDG_CONFIG_HOME"):
        env["XDG_CONFIG_HOME"] = src["XDG_CONFIG_HOME"]
    return env


def probe_dbus(cfg: HostingConfig, *, run=subprocess.run) -> dict:
    """Read-only probe of D-Bus session bus and org.freedesktop.secrets unlock state."""
    bus_path = _parse_unix_bus_path(cfg.dbus_address)
    socket_ready = _socket_connectable(bus_path) if bus_path else False
    result = {
        "address": cfg.dbus_address,
        "socket_exists": bool(bus_path and bus_path.exists()),
        "socket_connectable": socket_ready,
        "bus_ready": False,
        "secrets_owned": False,
        "secrets_unlocked": False,
    }
    if not Path(cfg.gdbus_bin).is_file():
        result["error"] = f"gdbus not found: {cfg.gdbus_bin}"
        return result
    env = service_runtime_env(cfg)
    try:
        ping = _run(
            run,
            [cfg.gdbus_bin, "call", "--session", "--dest", "org.freedesktop.DBus",
             "--object-path", "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.GetId"],
            env=env,
            timeout=5,
        )
        result["bus_ready"] = ping.returncode == 0
        if not result["bus_ready"]:
            return result
        owned = _run(
            run,
            [cfg.gdbus_bin, "call", "--session", "--dest", "org.freedesktop.DBus",
             "--object-path", "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.NameHasOwner",
             "org.freedesktop.secrets"],
            env=env,
            timeout=5,
        )
        result["secrets_owned"] = owned.returncode == 0 and owned.stdout.strip() == "(true,)"
        if result["secrets_owned"]:
            locked = _run(
                run,
                [cfg.gdbus_bin, "call", "--session", "--dest", "org.freedesktop.secrets",
                 "--object-path", "/org/freedesktop/secrets/aliases/default",
                 "--method", "org.freedesktop.DBus.Properties.Get",
                 "org.freedesktop.Secret.Collection", "Locked"],
                env=env,
                timeout=5,
            )
            result["secrets_unlocked"] = locked.returncode == 0 and locked.stdout.strip() == "(<false>,)"
    except (OSError, subprocess.SubprocessError) as exc:
        result["error"] = type(exc).__name__
    return result


def probe_ipc_sockets(cfg: HostingConfig) -> dict:
    """Read-only check of ark-agentd and broker Unix domain sockets under XDG_RUNTIME_DIR."""
    ipc_dir = cfg.runtime_dir / "ark-connector"
    agentd_sock = ipc_dir / "agentd.sock"
    broker_sock = ipc_dir / "agentd-broker.sock"
    return {
        "ipc_dir": str(ipc_dir),
        "agentd_sock": {
            "path": str(agentd_sock),
            "exists": agentd_sock.exists(),
            "connectable": _socket_connectable(agentd_sock),
        },
        "broker_sock": {
            "path": str(broker_sock),
            "exists": broker_sock.exists(),
            "connectable": _socket_connectable(broker_sock),
        },
    }


def _redact_cli_payload(obj):
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            if _SENSITIVE_KEY_RE.search(str(k)):
                cleaned[k] = "<redacted>"
            else:
                cleaned[k] = _redact_cli_payload(v)
        return cleaned
    if isinstance(obj, list):
        return [_redact_cli_payload(item) for item in obj]
    return obj


def probe_ark_cli_proxy(cfg: HostingConfig, *, run=subprocess.run) -> dict:
    """Optional read-only probe via official `ark-connector proxy status --json`; redacts any key-like fields."""
    if not Path(cfg.ark_cli_bin).is_file():
        return {"available": False, "error": f"cli_not_found:{cfg.ark_cli_bin}"}
    env = service_runtime_env(cfg)
    try:
        proc = _run(run, [cfg.ark_cli_bin, "proxy", "status", "--json", "--no-input"], env=env, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"available": False, "error": type(exc).__name__}
    if proc.returncode != 0:
        return {"available": True, "ok": False, "exit_code": proc.returncode}
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return {"available": True, "ok": False, "error": "invalid_json"}
    data = payload.get("data") if isinstance(payload, dict) else {}
    safe_data = _redact_cli_payload(data) if isinstance(data, dict) else {}
    return {
        "available": True,
        "ok": bool(isinstance(payload, dict) and payload.get("ok")),
        "state": safe_data.get("state"),
        "proxyState": safe_data.get("proxyState"),
        "baseUrl": safe_data.get("baseUrl"),
    }


def render_env_script(cfg: HostingConfig) -> str:
    """Credential-free POSIX shell snippet exporting the runtime paths Ark Connector expects."""
    exported = service_runtime_env(cfg, base_env={}, include_user_bin=True)
    lines = [
        "#!/bin/sh",
        "# Generated by covey.service.ark_hosting — contains paths only, never credentials.",
        "umask 077",
        "unset LD_LIBRARY_PATH",
        "unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy",
        f"export HOME={shlex.quote(exported['HOME'])}",
        f"export USER={shlex.quote(exported['USER'])}",
        f"export LOGNAME={shlex.quote(exported['LOGNAME'])}",
        f"export XDG_RUNTIME_DIR={shlex.quote(exported['XDG_RUNTIME_DIR'])}",
        f"export XDG_STATE_HOME={shlex.quote(exported['XDG_STATE_HOME'])}",
        f"export DBUS_SESSION_BUS_ADDRESS={shlex.quote(exported['DBUS_SESSION_BUS_ADDRESS'])}",
        f"export NO_PROXY={shlex.quote(exported['NO_PROXY'])}",
        f"export no_proxy={shlex.quote(exported['no_proxy'])}",
        f"export PATH={shlex.quote(str(cfg.home / '.local/bin'))}:{shlex.quote(str(cfg.home / '.local/share/byted-arkcli/bin'))}:\"${{PATH:-/usr/local/bin:/usr/bin:/bin}}\"",
    ]
    return "\n".join(lines) + "\n"


def _write_executable(path: Path, content: str, mode: int = 0o700) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, mode)


def _render_runit_run(cfg: HostingConfig, spec: ServiceSpec, env_file: Path) -> str:
    lines = [
        "#!/bin/sh",
        "set -eu",
        "exec 2>&1",
        "umask 077",
        "ulimit -c 0 2>/dev/null || true",
        f". {shlex.quote(str(env_file))}",
        'mkdir -p "$XDG_RUNTIME_DIR"',
        'chmod 700 "$XDG_RUNTIME_DIR"',
    ]
    if spec.name == DBUS_SERVICE:
        bus_path = _parse_unix_bus_path(cfg.dbus_address)
        if bus_path is not None:
            lines.append(f"rm -f {shlex.quote(str(bus_path))}")
    if spec.wait_dbus:
        bus_path = _parse_unix_bus_path(cfg.dbus_address)
        if bus_path is not None:
            quoted_bus = shlex.quote(str(bus_path))
            lines += [
                "i=0",
                f'while [ ! -S {quoted_bus} ] && [ "$i" -lt 40 ]; do',
                "  i=$((i + 1))",
                "  sleep 0.25",
                "done",
            ]
    if spec.wait_secrets and Path(cfg.gdbus_bin).is_file():
        gdbus = shlex.quote(cfg.gdbus_bin)
        lines += [
            "i=0",
            'while [ "$i" -lt 40 ]; do',
            f'  if {gdbus} call --session --dest org.freedesktop.secrets '
            '--object-path /org/freedesktop/secrets/aliases/default '
            '--method org.freedesktop.DBus.Properties.Get '
            'org.freedesktop.Secret.Collection Locked 2>/dev/null | grep -q "(<false>,)"; then',
            "    break",
            "  fi",
            "  i=$((i + 1))",
            "  sleep 0.25",
            "done",
        ]
    if spec.wait_broker_sock:
        lines += [
            "i=0",
            'while [ ! -S "$XDG_RUNTIME_DIR/ark-connector/agentd-broker.sock" ] && [ "$i" -lt 20 ]; do',
            "  i=$((i + 1))",
            "  sleep 0.25",
            "done",
        ]
    lines.append("exec " + shlex.join(spec.argv))
    return "\n".join(lines) + "\n"


def _render_runit_finish(spec: ServiceSpec) -> str:
    delay = max(1, int(spec.restart_delay_sec))
    return (
        "#!/bin/sh\n"
        f"# Restart backoff matching official unit (RestartSec={delay})\n"
        f"sleep {delay}\n"
    )


def _render_runit_check(cfg: HostingConfig, spec: ServiceSpec, env_file: Path) -> str:
    lines = [
        "#!/bin/sh",
        "set -eu",
        f". {shlex.quote(str(env_file))}",
    ]
    gdbus = shlex.quote(cfg.gdbus_bin)
    if spec.name == DBUS_SERVICE:
        bus_path = _parse_unix_bus_path(cfg.dbus_address)
        if bus_path is not None:
            lines.append(f"[ -S {shlex.quote(str(bus_path))} ]")
        lines.append(
            f"{gdbus} call --session --dest org.freedesktop.DBus "
            "--object-path /org/freedesktop/DBus --method org.freedesktop.DBus.GetId >/dev/null 2>&1"
        )
    elif spec.name == KEYRING_SERVICE:
        lines.append(
            f"{gdbus} call --session --dest org.freedesktop.secrets "
            "--object-path /org/freedesktop/secrets/aliases/default "
            "--method org.freedesktop.DBus.Properties.Get "
            'org.freedesktop.Secret.Collection Locked 2>/dev/null | grep -q "(<false>,)"'
        )
    elif spec.name == AGENTD_SERVICE:
        py = shlex.quote(cfg.python_bin)
        lines.append(
            f'{py} -c "import os, socket, sys; '
            "p = os.path.join(os.environ['XDG_RUNTIME_DIR'], 'ark-connector', 'agentd.sock'); "
            's = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(1.0); '
            's.connect(p); s.close()" >/dev/null 2>&1'
        )
    else:
        lines.append('[ -S "$XDG_RUNTIME_DIR/ark-connector/agentd-broker.sock" ] || exit 0')
    return "\n".join(lines) + "\n"


def _render_runit_log(log_dir: Path) -> str:
    quoted = shlex.quote(str(log_dir))
    return (
        "#!/bin/sh\n"
        "set -eu\n"
        "umask 077\n"
        f"mkdir -p {quoted}\n"
        f"chmod 700 {quoted}\n"
        "if command -v svlogd >/dev/null 2>&1; then\n"
        f"  exec svlogd -tt {quoted}\n"
        "fi\n"
        f"exec cat >> {quoted}/current\n"
    )


def parse_sv_status(text: str) -> dict:
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    matched = _SV_STATUS_RE.match(line)
    if not matched:
        return {"state": "unknown", "running": False, "pid": None, "uptime_sec": None, "raw": line}
    state, _name, rest = matched.groups()
    pid, uptime = None, None
    pid_match = _SV_PID_RE.search(rest)
    if pid_match:
        pid = int(pid_match.group(1))
        uptime = int(pid_match.group(2))
    return {
        "state": state,
        "running": state == "run",
        "pid": pid,
        "uptime_sec": uptime,
        "raw": line,
    }


def _pid_matches_runsvdir(pid: int, services_dir: Path) -> bool:
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    cmdline_path = Path(f"/proc/{pid}/cmdline")
    if cmdline_path.is_file():
        try:
            parts = cmdline_path.read_bytes().split(b"\0")
            args = [p.decode("utf-8", "replace") for p in parts if p]
            return any("runsvdir" in a for a in args) and str(services_dir) in args
        except OSError:
            return False
    return True


def _validate_service_selection(names: list[str] | None, available: dict[str, ServiceSpec]) -> list[str]:
    if not names:
        return list(available.keys())
    unknown = [n for n in names if n not in available]
    if unknown:
        raise ValueError(f"unknown service(s): {', '.join(unknown)}; expected one of {', '.join(available)}")
    return [n for n in available if n in names]


class ServiceBackend:
    """Common interface for hosting Ark Connector services across init systems."""

    def __init__(self, cfg: HostingConfig, *, run=subprocess.run, popen=subprocess.Popen):
        self.cfg = cfg
        self.run = run
        self.popen = popen

    def install(self, *, activate: bool = False, attach_system: bool = False) -> dict:
        raise NotImplementedError

    def start(self, services: list[str] | None = None) -> dict:
        raise NotImplementedError

    def stop(self, services: list[str] | None = None, *, stop_supervisor: bool = False) -> dict:
        raise NotImplementedError

    def restart(self, services: list[str] | None = None) -> dict:
        raise NotImplementedError

    def status(self) -> dict:
        raise NotImplementedError

    def health(self, *, probe_cli: bool = False) -> dict:
        raise NotImplementedError

    def rollback(self) -> dict:
        raise NotImplementedError


class SystemdUserBackend(ServiceBackend):
    """Delegate directly to official systemd user units when a user systemd manager is active."""

    def _systemctl(self, *args):
        env = service_runtime_env(self.cfg)
        return _run(self.run, ["systemctl", "--user", *args], env=env, timeout=20)

    def _units(self, services: list[str] | None) -> list[str]:
        if not services:
            return [SYSTEMD_UNITS[s] for s in ARK_SERVICES]
        unknown = [s for s in services if s not in SYSTEMD_UNITS]
        if unknown:
            raise ValueError(f"unsupported systemd service(s): {', '.join(unknown)}")
        return [SYSTEMD_UNITS[s] for s in ARK_SERVICES if s in services]

    def install(self, *, activate: bool = False, attach_system: bool = False) -> dict:
        ensure_private_dir(self.cfg.hosting_dir, self.cfg.uid)
        env_file = self.cfg.hosting_dir / ENV_SCRIPT
        _write_executable(env_file, render_env_script(self.cfg), mode=0o600)
        self._systemctl("daemon-reload")
        units = self._units(None)
        enabled = self._systemctl("enable", *units)
        started = False
        if activate:
            res = self._systemctl("start", *units)
            if res.returncode != 0:
                raise RuntimeError(f"systemctl --user start failed: {res.stderr.strip()}")
            started = True
        receipt = {
            "backend": "systemd",
            "installed_at": _now_iso(),
            "hosting_dir": str(self.cfg.hosting_dir),
            "runtime_dir": str(self.cfg.runtime_dir),
            "state_home": str(self.cfg.state_home),
            "ark_root": str(self.cfg.ark_root),
            "env_file": str(env_file),
            "units": units,
            "enabled": enabled.returncode == 0,
            "started": started,
            "attach_system_ignored": bool(attach_system),
        }
        write_durable_json(self.cfg.hosting_dir / HOSTING_RECEIPT, receipt)
        return receipt

    def start(self, services: list[str] | None = None) -> dict:
        units = self._units(services)
        proc = self._systemctl("start", *units)
        return {"backend": "systemd", "action": "start", "ok": proc.returncode == 0,
                "units": units, "stderr": proc.stderr.strip()}

    def stop(self, services: list[str] | None = None, *, stop_supervisor: bool = False) -> dict:
        units = list(reversed(self._units(services)))
        proc = self._systemctl("stop", *units)
        return {"backend": "systemd", "action": "stop", "ok": proc.returncode == 0,
                "units": units, "stderr": proc.stderr.strip()}

    def restart(self, services: list[str] | None = None) -> dict:
        units = self._units(services)
        proc = self._systemctl("restart", *units)
        return {"backend": "systemd", "action": "restart", "ok": proc.returncode == 0,
                "units": units, "stderr": proc.stderr.strip()}

    def status(self) -> dict:
        rows = {}
        for name, unit in SYSTEMD_UNITS.items():
            proc = self._systemctl("show", unit, "--no-pager", "--property=LoadState,ActiveState,SubState,MainPID")
            fields = {}
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    k, sep, v = line.partition("=")
                    if sep:
                        fields[k] = v
            active = fields.get("ActiveState") == "active"
            pid_raw = fields.get("MainPID") or ""
            pid = int(pid_raw) if pid_raw.isdigit() and int(pid_raw) > 0 else None
            rows[name] = {
                "unit": unit,
                "state": fields.get("ActiveState", "unknown"),
                "substate": fields.get("SubState", "unknown"),
                "running": active,
                "pid": pid,
            }
        return {
            "backend": "systemd",
            "hosting_dir": str(self.cfg.hosting_dir),
            "runtime_dir": str(self.cfg.runtime_dir),
            "state_home": str(self.cfg.state_home),
            "services": rows,
        }

    def health(self, *, probe_cli: bool = False) -> dict:
        st = self.status()
        dbus = probe_dbus(self.cfg, run=self.run)
        ipc = probe_ipc_sockets(self.cfg)
        cli = probe_ark_cli_proxy(self.cfg, run=self.run) if probe_cli else None
        all_running = all(item["running"] for item in st["services"].values())
        healthy = all_running and dbus["bus_ready"] and dbus["secrets_unlocked"] and ipc["agentd_sock"]["connectable"]
        return {
            "backend": "systemd",
            "healthy": healthy,
            "services": st["services"],
            "dbus": dbus,
            "ipc": ipc,
            "cli_proxy": cli,
        }

    def rollback(self) -> dict:
        units = list(reversed(self._units(None)))
        stop_res = self._systemctl("stop", *units)
        disable_res = self._systemctl("disable", *units)
        removed = []
        for fname in (ENV_SCRIPT, HOSTING_RECEIPT):
            target = self.cfg.hosting_dir / fname
            if target.exists():
                target.unlink()
                removed.append(str(target))
        return {
            "backend": "systemd",
            "action": "rollback",
            "ok": stop_res.returncode == 0,
            "disabled": disable_res.returncode == 0,
            "removed": removed,
            "preserved_official_state": str(self.cfg.state_home),
        }


class RunitBackend(ServiceBackend):
    """User-owned runit supervision tree for non-systemd hosts (Debian 12 + runit)."""

    def __init__(self, cfg: HostingConfig, *, run=subprocess.run, popen=subprocess.Popen):
        super().__init__(cfg, run=run, popen=popen)
        self._supervisor_proc = None

    @property
    def sv_root(self) -> Path:
        return self.cfg.hosting_dir / "sv"

    @property
    def services_dir(self) -> Path:
        return self.cfg.hosting_dir / "services"

    @property
    def logs_dir(self) -> Path:
        return self.cfg.hosting_dir / "logs"

    @property
    def env_file(self) -> Path:
        return self.cfg.hosting_dir / ENV_SCRIPT

    @property
    def supervisor_meta_file(self) -> Path:
        return self.cfg.hosting_dir / SUPERVISOR_META

    @property
    def system_service_name(self) -> str:
        return f"ark-connector-{self.cfg.user}"

    @property
    def system_service_dir(self) -> Path:
        return self.cfg.system_runit_dir / self.system_service_name

    def _sv(self, action: str, service_name: str, *, wait_sec: int = 10):
        target = str(self.services_dir / service_name)
        env = service_runtime_env(self.cfg)
        return _run(self.run, ["sv", "-w", str(wait_sec), action, target], env=env, timeout=wait_sec + 5)

    def _supervisor_pid(self) -> int | None:
        meta = read_json(self.supervisor_meta_file, {})
        pid = meta.get("pid") if isinstance(meta, dict) else None
        if isinstance(pid, int) and _pid_matches_runsvdir(pid, self.services_dir):
            return pid
        return None

    def ensure_supervisor(self) -> dict:
        existing = self._supervisor_pid()
        if existing is not None:
            return {"running": True, "pid": existing, "started": False}
        ensure_private_dir(self.services_dir, self.cfg.uid)
        ensure_private_dir(self.logs_dir, self.cfg.uid)
        runsvdir_bin = shutil.which("runsvdir") or "/usr/bin/runsvdir"
        log_path = self.logs_dir / "runsvdir.log"
        env = service_runtime_env(self.cfg)
        with log_path.open("ab") as sink:
            proc = self.popen(
                [runsvdir_bin, "-P", str(self.services_dir)],
                stdin=subprocess.DEVNULL,
                stdout=sink,
                stderr=sink,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
        self._supervisor_proc = proc
        write_durable_json(self.supervisor_meta_file, {
            "pid": proc.pid,
            "services_dir": str(self.services_dir),
            "started_at": _now_iso(),
        })
        return {"running": True, "pid": proc.pid, "started": True}

    def stop_supervisor(self, timeout: float = 8.0) -> dict:
        pid = self._supervisor_pid()
        if pid is None:
            if self._supervisor_proc is not None:
                try:
                    self._supervisor_proc.wait(timeout=1.0)
                except (OSError, subprocess.SubprocessError):
                    pass
                self._supervisor_proc = None
            self.supervisor_meta_file.unlink(missing_ok=True)
            return {"stopped": True, "was_running": False}
        try:
            # SIGHUP tells runsvdir to exit cleanly after sending TERM to its runsv children.
            os.kill(pid, signal.SIGHUP)
        except OSError:
            pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._supervisor_proc is not None and self._supervisor_proc.pid == pid:
                if self._supervisor_proc.poll() is not None:
                    break
            if not _pid_matches_runsvdir(pid, self.services_dir):
                break
            time.sleep(0.1)
        if _pid_matches_runsvdir(pid, self.services_dir):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
            time.sleep(0.3)
        if self._supervisor_proc is not None and self._supervisor_proc.pid == pid:
            try:
                self._supervisor_proc.wait(timeout=2.0)
            except (OSError, subprocess.SubprocessError):
                pass
            self._supervisor_proc = None
        self.supervisor_meta_file.unlink(missing_ok=True)
        return {"stopped": not _pid_matches_runsvdir(pid, self.services_dir), "was_running": True, "pid": pid}

    def _wait_supervise_ready(self, service_name: str, timeout: float = 8.0) -> bool:
        ok_pipe = self.services_dir / service_name / "supervise" / "ok"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if ok_pipe.exists():
                return True
            time.sleep(0.15)
        return ok_pipe.exists()

    def _render_service(self, spec: ServiceSpec, *, start_down: bool = True) -> Path:
        svc_dir = ensure_private_dir(self.sv_root / spec.name, self.cfg.uid)
        log_dir = ensure_private_dir(self.logs_dir / spec.name, self.cfg.uid)
        _write_executable(svc_dir / "run", _render_runit_run(self.cfg, spec, self.env_file), mode=0o700)
        _write_executable(svc_dir / "finish", _render_runit_finish(spec), mode=0o700)
        _write_executable(svc_dir / "check", _render_runit_check(self.cfg, spec, self.env_file), mode=0o700)
        _write_executable(svc_dir / "log" / "run", _render_runit_log(log_dir), mode=0o700)
        down_flag = svc_dir / "down"
        if start_down:
            down_flag.touch(exist_ok=True)
            os.chmod(down_flag, 0o600)
        else:
            down_flag.unlink(missing_ok=True)
        link = self.services_dir / spec.name
        if link.is_symlink() or link.exists():
            if not (link.is_symlink() and link.resolve() == svc_dir.resolve()):
                if link.is_dir() and not link.is_symlink():
                    shutil.rmtree(link)
                else:
                    link.unlink()
        if not link.exists():
            link.symlink_to(svc_dir)
        return svc_dir

    def _attach_system_runit(self) -> dict:
        """Optionally register a single chpst-demoted user runsvdir service in /etc/service."""
        group_name = grp.getgrgid(self.cfg.gid).gr_name
        svc_dir = self.system_service_dir
        svc_dir.mkdir(parents=True, exist_ok=True, mode=0o755)
        log_dir = ensure_private_dir(self.logs_dir / "system-supervisor", self.cfg.uid)
        runsvdir_bin = shutil.which("runsvdir") or "/usr/bin/runsvdir"
        chpst_bin = shutil.which("chpst") or "/usr/bin/chpst"
        run_script = (
            "#!/bin/sh\n"
            "set -eu\n"
            "exec 2>&1\n"
            f"exec {shlex.quote(chpst_bin)} -u {shlex.quote(f'{self.cfg.user}:{group_name}')} "
            f"{shlex.quote(runsvdir_bin)} -P {shlex.quote(str(self.services_dir))}\n"
        )
        _write_executable(svc_dir / "run", run_script, mode=0o755)
        _write_executable(svc_dir / "log" / "run", _render_runit_log(log_dir), mode=0o755)
        return {"attached": True, "service_dir": str(svc_dir)}

    def _detach_system_runit(self) -> dict:
        svc_dir = self.system_service_dir
        if not svc_dir.exists() and not svc_dir.is_symlink():
            return {"detached": False, "service_dir": str(svc_dir)}
        if shutil.which("sv"):
            _run(self.run, ["sv", "force-stop", str(svc_dir)], timeout=10)
        if svc_dir.is_symlink():
            svc_dir.unlink()
        else:
            shutil.rmtree(svc_dir)
        return {"detached": True, "service_dir": str(svc_dir)}

    def install(self, *, activate: bool = False, attach_system: bool = False) -> dict:
        ensure_private_dir(self.cfg.hosting_dir, self.cfg.uid)
        ensure_private_dir(self.cfg.runtime_dir, self.cfg.uid)
        ensure_private_dir(self.sv_root, self.cfg.uid)
        ensure_private_dir(self.services_dir, self.cfg.uid)
        ensure_private_dir(self.logs_dir, self.cfg.uid)

        _write_executable(self.env_file, render_env_script(self.cfg), mode=0o600)
        specs = service_specs(self.cfg)
        rendered = {}
        for name, spec in specs.items():
            svc_dir = self._render_service(spec, start_down=not activate)
            rendered[name] = {"sv_dir": str(svc_dir), "argv": list(spec.argv)}

        system_attach = self._attach_system_runit() if attach_system else {"attached": False}
        started = None
        if activate and not attach_system:
            started = self.start(list(specs.keys()))

        receipt = {
            "backend": "runit",
            "installed_at": _now_iso(),
            "hosting_dir": str(self.cfg.hosting_dir),
            "sv_root": str(self.sv_root),
            "services_dir": str(self.services_dir),
            "runtime_dir": str(self.cfg.runtime_dir),
            "state_home": str(self.cfg.state_home),
            "ark_root": str(self.cfg.ark_root),
            "dbus_address": self.cfg.dbus_address,
            "manage_dbus": self.cfg.manage_dbus,
            "env_file": str(self.env_file),
            "services": rendered,
            "system_attach": system_attach,
            "activated": bool(activate),
            "start_result": started,
            "official_state_untouched": True,
        }
        write_durable_json(self.cfg.hosting_dir / HOSTING_RECEIPT, receipt)
        return receipt

    def start(self, services: list[str] | None = None) -> dict:
        specs = service_specs(self.cfg)
        targets = _validate_service_selection(services, specs)
        if not self.env_file.is_file():
            self.install(activate=False, attach_system=False)
        sup = self.ensure_supervisor()
        results = {}
        all_ok = True
        for name in targets:
            (self.sv_root / name / "down").unlink(missing_ok=True)
            ready = self._wait_supervise_ready(name, timeout=8.0)
            if not ready:
                results[name] = {"ok": False, "error": "supervise_not_ready"}
                all_ok = False
                continue
            proc = self._sv("start", name, wait_sec=10)
            st = parse_sv_status(self._sv("status", name, wait_sec=5).stdout)
            ok = proc.returncode == 0 and st["running"]
            results[name] = {"ok": ok, "exit_code": proc.returncode, "status": st}
            if not ok:
                all_ok = False
        return {"backend": "runit", "action": "start", "ok": all_ok, "supervisor": sup, "services": results}

    def stop(self, services: list[str] | None = None, *, stop_supervisor: bool = False) -> dict:
        specs = service_specs(self.cfg)
        targets = list(reversed(_validate_service_selection(services, specs)))
        results = {}
        all_ok = True
        for name in targets:
            down_flag = self.sv_root / name / "down"
            if down_flag.parent.is_dir():
                down_flag.touch(exist_ok=True)
                os.chmod(down_flag, 0o600)
            if not (self.services_dir / name / "supervise" / "ok").exists():
                results[name] = {"ok": True, "state": "not_supervised"}
                continue
            proc = self._sv("stop", name, wait_sec=10)
            st = parse_sv_status(self._sv("status", name, wait_sec=5).stdout)
            ok = proc.returncode == 0 and not st["running"]
            results[name] = {"ok": ok, "exit_code": proc.returncode, "status": st}
            if not ok:
                all_ok = False
        sup = self.stop_supervisor() if stop_supervisor else {"running": self._supervisor_pid() is not None}
        return {"backend": "runit", "action": "stop", "ok": all_ok, "supervisor": sup, "services": results}

    def restart(self, services: list[str] | None = None) -> dict:
        specs = service_specs(self.cfg)
        # By default restart the Ark daemons while keeping ark-dbus alive (mirrors install-layout.py restart semantics).
        default_targets = [s for s in ARK_SERVICES if s in specs]
        targets = _validate_service_selection(services, specs) if services else default_targets
        if self._supervisor_pid() is None:
            return self.start(list(specs.keys()))
        before_pids = {}
        for name in targets:
            if (self.services_dir / name / "supervise" / "ok").exists():
                before_pids[name] = parse_sv_status(self._sv("status", name, wait_sec=5).stdout).get("pid")
        # Stop in reverse dependency order first so old sockets/processes exit cleanly, then start in dependency order.
        stop_res = self.stop(targets, stop_supervisor=False)
        start_res = self.start(targets)
        merged = {}
        for name in targets:
            row = dict(start_res["services"].get(name, {}))
            row["previous_pid"] = before_pids.get(name)
            row["stopped_ok"] = stop_res["services"].get(name, {}).get("ok", False)
            merged[name] = row
        return {
            "backend": "runit",
            "action": "restart",
            "ok": stop_res["ok"] and start_res["ok"],
            "services": merged,
        }

    def status(self) -> dict:
        specs = service_specs(self.cfg)
        sup_pid = self._supervisor_pid()
        rows = {}
        for name in specs:
            if (self.services_dir / name / "supervise" / "ok").exists():
                proc = self._sv("status", name, wait_sec=5)
                rows[name] = parse_sv_status(proc.stdout)
            else:
                rows[name] = {
                    "state": "not_running",
                    "running": False,
                    "pid": None,
                    "uptime_sec": None,
                    "installed": (self.sv_root / name / "run").is_file(),
                }
        return {
            "backend": "runit",
            "hosting_dir": str(self.cfg.hosting_dir),
            "runtime_dir": str(self.cfg.runtime_dir),
            "state_home": str(self.cfg.state_home),
            "supervisor": {"running": sup_pid is not None, "pid": sup_pid},
            "system_attached": self.system_service_dir.exists(),
            "services": rows,
        }

    def health(self, *, probe_cli: bool = False) -> dict:
        st = self.status()
        dbus = probe_dbus(self.cfg, run=self.run)
        ipc = probe_ipc_sockets(self.cfg)
        cli = probe_ark_cli_proxy(self.cfg, run=self.run) if probe_cli else None
        ark_running = all(st["services"].get(name, {}).get("running", False) for name in ARK_SERVICES)
        dbus_svc_ok = (not self.cfg.manage_dbus) or st["services"].get(DBUS_SERVICE, {}).get("running", False)
        healthy = (
            ark_running
            and dbus_svc_ok
            and dbus["bus_ready"]
            and dbus["secrets_unlocked"]
            and ipc["agentd_sock"]["connectable"]
        )
        return {
            "backend": "runit",
            "healthy": healthy,
            "supervisor": st["supervisor"],
            "services": st["services"],
            "dbus": dbus,
            "ipc": ipc,
            "cli_proxy": cli,
            "note": (
                "official `ark-connector doctor` checks systemd units directly and will report "
                "ark-*.service as unavailable on runit hosts; use this health output and "
                "user_bus/sdk_agentd/proxy status as the authoritative signal"
            ),
        }

    def rollback(self) -> dict:
        """Stop all managed services and remove only compatibility hosting artifacts; preserve official state/keyring."""
        stop_res = self.stop(stop_supervisor=True)
        detach_res = self._detach_system_runit()
        removed = []
        for path in (self.services_dir, self.sv_root, self.env_file, self.supervisor_meta_file,
                     self.cfg.hosting_dir / HOSTING_RECEIPT):
            if path.is_symlink() or path.is_file():
                path.unlink(missing_ok=True)
                removed.append(str(path))
            elif path.is_dir():
                shutil.rmtree(path)
                removed.append(str(path))
        return {
            "backend": "runit",
            "action": "rollback",
            "ok": stop_res["ok"] and stop_res["supervisor"].get("stopped", True),
            "stop": stop_res,
            "system_detach": detach_res,
            "removed": removed,
            "preserved_official_state": str(self.cfg.state_home),
        }


def make_backend(cfg: HostingConfig, *, run=subprocess.run, popen=subprocess.Popen) -> ServiceBackend:
    if cfg.backend == "systemd":
        return SystemdUserBackend(cfg, run=run, popen=popen)
    if cfg.backend == "runit":
        return RunitBackend(cfg, run=run, popen=popen)
    raise ValueError(f"unsupported backend: {cfg.backend}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -B -m covey.service.ark_hosting",
        description="Ark Connector multi-init compatibility hosting (runit / systemd user).",
    )
    parser.add_argument("action", choices=["install", "start", "stop", "restart", "status", "health", "env", "rollback"])
    parser.add_argument("--backend", choices=["auto", "runit", "systemd"], default="auto",
                        help="service backend (default: auto-detect systemd user or runit)")
    parser.add_argument("--hosting-dir", default="",
                        help=f"compatibility hosting root (env {DIR_ENV}; default <data_home>/{DEFAULT_FOLDER})")
    parser.add_argument("--runtime-dir", default="",
                        help=f"XDG_RUNTIME_DIR for bus/sockets (env {RUNTIME_DIR_ENV})")
    parser.add_argument("--state-home", default="",
                        help=f"official XDG_STATE_HOME (env {STATE_HOME_ENV}; default /var/lib/ark-connector/users/<uid>/state)")
    parser.add_argument("--ark-root", default="",
                        help=f"official Ark runtime root (env {ARK_ROOT_ENV}; default {DEFAULT_ARK_ROOT})")
    parser.add_argument("--system-runit-dir", default="",
                        help=f"optional system runit directory for --attach-system (env {SYSTEM_RUNIT_DIR_ENV}; default {DEFAULT_SYSTEM_RUNIT_DIR})")
    parser.add_argument("--service", action="append", default=None,
                        help="target service name (repeatable: ark-dbus, ark-keyring, ark-agentd, ark-connector-broker)")
    parser.add_argument("--activate", action="store_true",
                        help="with install: start services immediately after rendering")
    parser.add_argument("--attach-system", action="store_true",
                        help="with install (runit): register a chpst-demoted user runsvdir entry in --system-runit-dir")
    parser.add_argument("--stop-supervisor", action="store_true",
                        help="with stop (runit): also stop the user-owned runsvdir supervisor")
    parser.add_argument("--probe-cli", action="store_true",
                        help="with health: also run read-only `ark-connector proxy status --json`")
    parser.add_argument("--no-manage-dbus", action="store_true",
                        help="do not manage ark-dbus (reuse an existing DBUS_SESSION_BUS_ADDRESS)")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help="emit JSON output")
    return parser


def _format_summary(payload: dict) -> str:
    action = payload.get("action") or ("health" if "healthy" in payload else "status")
    backend = payload.get("backend", "unknown")
    lines = [f"Ark Connector hosting ({backend}) — {action}"]
    if "healthy" in payload:
        lines.append(f"  healthy: {payload['healthy']}")
    if "ok" in payload:
        lines.append(f"  ok: {payload['ok']}")
    services = payload.get("services")
    if isinstance(services, dict):
        for name, info in services.items():
            if isinstance(info, dict):
                state = info.get("state") or ("ok" if info.get("ok") else "failed")
                pid = info.get("pid")
                extra = f" (pid {pid})" if pid else ""
                lines.append(f"  - {name}: {state}{extra}")
    dbus = payload.get("dbus")
    if isinstance(dbus, dict):
        lines.append(
            f"  dbus: bus_ready={dbus.get('bus_ready')} secrets_owned={dbus.get('secrets_owned')} "
            f"secrets_unlocked={dbus.get('secrets_unlocked')}"
        )
    ipc = payload.get("ipc")
    if isinstance(ipc, dict):
        a = ipc.get("agentd_sock", {})
        b = ipc.get("broker_sock", {})
        lines.append(
            f"  ipc: agentd_sock={a.get('connectable')} broker_sock={b.get('connectable')}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg, reason = resolve_config(
            backend=args.backend,
            hosting_dir=args.hosting_dir or None,
            runtime_dir=args.runtime_dir or None,
            state_home=args.state_home or None,
            ark_root=args.ark_root or None,
            system_runit_dir=args.system_runit_dir or None,
            manage_dbus=False if args.no_manage_dbus else None,
        )
    except ValueError as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ark-hosting: {exc}", file=sys.stderr)
        return 2

    if args.action == "env":
        if args.as_json:
            print(json.dumps({
                "backend": cfg.backend,
                "backend_reason": reason,
                "env": service_runtime_env(cfg, base_env={}, include_user_bin=True),
            }, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(render_env_script(cfg))
        return 0

    backend = make_backend(cfg)
    if args.action == "install":
        result = backend.install(activate=args.activate, attach_system=args.attach_system)
        result["backend_reason"] = reason
        exit_code = 0 if (not args.activate or not isinstance(result.get("start_result"), dict)
                          or result["start_result"].get("ok", True)) else 1
    elif args.action == "start":
        result = backend.start(args.service)
        exit_code = 0 if result.get("ok") else 1
    elif args.action == "stop":
        result = backend.stop(args.service, stop_supervisor=args.stop_supervisor)
        exit_code = 0 if result.get("ok") else 1
    elif args.action == "restart":
        result = backend.restart(args.service)
        exit_code = 0 if result.get("ok") else 1
    elif args.action == "status":
        result = backend.status()
        result["backend_reason"] = reason
        exit_code = 0
    elif args.action == "health":
        result = backend.health(probe_cli=args.probe_cli)
        result["backend_reason"] = reason
        exit_code = 0 if result.get("healthy") else 1
    else:
        result = backend.rollback()
        exit_code = 0 if result.get("ok") else 1

    if args.as_json or not sys.stdout.isatty():
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(_format_summary(result))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
