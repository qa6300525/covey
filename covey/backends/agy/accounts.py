"""Several Google accounts for Antigravity on this machine: when a turn's account has spent its 5-hour or weekly quota
of the model's group, or its login stopped working, the turn goes on in the same conversation on another account
(backends/agy/bridge.py ``switch``).

Off unless the data home's ``agy-accounts.json`` (or the file COVEY_AGY_ACCOUNTS names) lists two accounts or more::

    {"accounts": [{"name": "主号"}, {"name": "副号", "home": "/absolute/.agy-accounts/b"}]}

The account without ``home`` is this machine's own login (the real HOME); each ``home`` is an account directory signed
in with ``agy-as`` (``homes``, below), whose turns run in a HOME made for the turn (``AccountHome``: the real home's
entries linked, the login the account's, the conversations shared).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass
import datetime as dt
import errno
import fcntl
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from covey.core import env as cenv
from covey.core.agy_home import ScratchHome, TOKEN, TOKENS, UNIFIED_TOKEN
from covey.core.file_lock import file_lock
from covey.core.logs import line_log
from covey.core.paths import data_home
from covey.core.state import ensure_private_dir, read_json, write_json

GEMINI, CLI, CONFIG_DIR, AGY_CONFIG = ".gemini", "antigravity-cli", ".config", "antigravity"
ACCOUNT_PATHS = ((GEMINI, CLI), (CONFIG_DIR, AGY_CONFIG))
SHARED = ("conversations", "brain", "implicit", "presence", "persistent_terminals")
ACCOUNTS_DIR = ".agy-accounts"
HOMES = ".homes"
PREFIX = "agy-account-"
LOCK = ".agy-account.lock"
COMMAND = "agy-as"
SHEBANG = "#!/usr/bin/env python3\n"
OLD_PLACE = "/".join(("covey_internal", "bin", "agy_as.py"))
USAGE = """usage: {prog} 账号名 [agy 的参数]   以这个账号运行 agy（第一次运行时建账号目录，在 agy 里登录）
       {prog} --list               列出账号和是否已登录
       {prog} --install [目录]     把 agy-as 装进目录（默认 ~/.local/bin），装的是自带全部代码的一份，升级后不会失效
账号目录是 ~/.agy-accounts/<账号名>（环境变量 AGY_ACCOUNTS_DIR 可以换）；直接运行 agy 仍是本机原来的登录。"""


def private_dir(path) -> Path:
    """``path``, made owner-only when missing, and so each missing directory above it."""
    path = Path(path)
    if not path.is_dir():
        if not path.parent.is_dir():
            private_dir(path.parent)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
    return path


def signed_in(own: Path) -> bool:
    cli = Path(own) / GEMINI / CLI
    return any((cli / name).is_file() for name in TOKENS)


def prepare(own, real) -> list[str]:
    """Make ``own`` an account directory that shares the conversations of ``real`` (a home)."""
    own, real = Path(own), Path(real)
    for parts in ACCOUNT_PATHS:
        private_dir(own.joinpath(*parts))
    cli, shared = own / GEMINI / CLI, real / GEMINI / CLI
    moved = []
    with open(own / LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for name in SHARED:
            link, target = cli / name, shared / name
            if os.path.islink(link) and os.readlink(link) == str(target):
                continue
            private_dir(target)
            if os.path.islink(link):
                os.unlink(link)
            elif link.is_dir():
                try:
                    link.rmdir()
                except OSError as exc:
                    if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                        raise
                    aside = cli / f"{name}.own-{time.strftime('%Y%m%d%H%M%S')}"
                    link.rename(aside)
                    moved.append(str(aside))
            elif os.path.lexists(link):
                aside = cli / f"{name}.own-{time.strftime('%Y%m%d%H%M%S')}"
                link.rename(aside)
                moved.append(str(aside))
            os.symlink(target, link)
    return moved


def _links(target: Path, source: Path, skip) -> None:
    try:
        entries = list(os.scandir(source))
    except OSError:
        return
    for entry in entries:
        if entry.name not in skip:
            os.symlink(entry.path, target / entry.name)


def compose(target: Path, real: Path, own: Path) -> None:
    """``target`` (made, empty): every entry of ``real`` linked, but each of ACCOUNT_PATHS a link to ``own``'s."""
    tree = {}
    for first, second in ACCOUNT_PATHS:
        tree.setdefault(first, set()).add(second)
    _links(target, real, set(tree))
    for first, names in tree.items():
        inner = target / first
        inner.mkdir(mode=0o700)
        _links(inner, real / first, names)
        for name in names:
            os.symlink(own / first / name, inner / name)


class AccountHome:
    """``with AccountHome(parent, real, own) as home``: a HOME (a Path under ``parent``) in which agy runs as ``own``."""

    def __init__(self, parent, real, own, *, prefix=PREFIX):
        self.parent, self.real, self.own, self.prefix = Path(parent), Path(real), Path(own), prefix
        self.path, self.moved = None, []

    def __enter__(self) -> Path:
        self.moved = prepare(self.own, self.real)
        private_dir(self.parent)
        self.path = Path(tempfile.mkdtemp(prefix=self.prefix, dir=str(self.parent)))
        try:
            compose(self.path, self.real, self.own)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self.path

    def __exit__(self, *exc) -> None:
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)
            self.path = None


def accounts_dir(environ=None) -> Path:
    environ = os.environ if environ is None else environ
    value = str(environ.get("AGY_ACCOUNTS_DIR") or "").strip()
    return Path(value).expanduser() if value else Path(environ.get("HOME") or Path.home()) / ACCOUNTS_DIR


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def sweep(parent: Path) -> None:
    """Remove the HOMEs of agy-as runs whose PID is gone (POSIX-portable across macOS and Linux)."""
    try:
        entries = list(os.scandir(parent))
    except OSError:
        return
    for entry in entries:
        pid = entry.name.removeprefix(PREFIX).split("-", 1)[0]
        if entry.name.startswith(PREFIX) and pid.isdigit() and not _pid_alive(int(pid)):
            shutil.rmtree(entry.path, ignore_errors=True)


_STANDALONE_AGY_AS = '''#!/usr/bin/env python3
from __future__ import annotations
import errno, fcntl, os, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path

GEMINI, CLI, CONFIG_DIR, AGY_CONFIG = ".gemini", "antigravity-cli", ".config", "antigravity"
TOKEN = "antigravity-oauth-token"
UNIFIED_TOKEN = "antigravity-oauth-token-unified"
TOKENS = (TOKEN, UNIFIED_TOKEN)
ACCOUNT_PATHS = ((GEMINI, CLI), (CONFIG_DIR, AGY_CONFIG))
SHARED = ("conversations", "brain", "implicit", "presence", "persistent_terminals")
ACCOUNTS_DIR, HOMES, PREFIX, LOCK, COMMAND = ".agy-accounts", ".homes", "agy-account-", ".agy-account.lock", "agy-as"
USAGE = """usage: {prog} 账号名 [agy 的参数]   以这个账号运行 agy（第一次运行时建账号目录，在 agy 里登录）
       {prog} --list               列出账号和是否已登录
       {prog} --install [目录]     把 agy-as 装进目录（默认 ~/.local/bin），装的是自带全部代码的一份，升级后不会失效
账号目录是 ~/.agy-accounts/<账号名>（环境变量 AGY_ACCOUNTS_DIR 可以换）；直接运行 agy 仍是本机原来的登录。"""


def private_dir(path) -> Path:
    path = Path(path)
    if not path.is_dir():
        if not path.parent.is_dir():
            private_dir(path.parent)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
    return path


def signed_in(own: Path) -> bool:
    cli = Path(own) / GEMINI / CLI
    return any((cli / name).is_file() for name in TOKENS)


def prepare(own, real) -> list[str]:
    own, real = Path(own), Path(real)
    for parts in ACCOUNT_PATHS:
        private_dir(own.joinpath(*parts))
    cli, shared = own / GEMINI / CLI, real / GEMINI / CLI
    moved = []
    with open(own / LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for name in SHARED:
            link, target = cli / name, shared / name
            if os.path.islink(link) and os.readlink(link) == str(target):
                continue
            private_dir(target)
            if os.path.islink(link):
                os.unlink(link)
            elif link.is_dir():
                try:
                    link.rmdir()
                except OSError as exc:
                    if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                        raise
                    aside = cli / f"{name}.own-{time.strftime('%Y%m%d%H%M%S')}"
                    link.rename(aside)
                    moved.append(str(aside))
            elif os.path.lexists(link):
                aside = cli / f"{name}.own-{time.strftime('%Y%m%d%H%M%S')}"
                link.rename(aside)
                moved.append(str(aside))
            os.symlink(target, link)
    return moved


def _links(target: Path, source: Path, skip) -> None:
    try:
        entries = list(os.scandir(source))
    except OSError:
        return
    for entry in entries:
        if entry.name not in skip:
            os.symlink(entry.path, target / entry.name)


def compose(target: Path, real: Path, own: Path) -> None:
    tree = {}
    for first, second in ACCOUNT_PATHS:
        tree.setdefault(first, set()).add(second)
    _links(target, real, set(tree))
    for first, names in tree.items():
        inner = target / first
        inner.mkdir(mode=0o700)
        _links(inner, real / first, names)
        for name in names:
            os.symlink(own / first / name, inner / name)


class AccountHome:
    def __init__(self, parent, real, own, *, prefix=PREFIX):
        self.parent, self.real, self.own, self.prefix = Path(parent), Path(real), Path(own), prefix
        self.path = None

    def __enter__(self) -> Path:
        prepare(self.own, self.real)
        private_dir(self.parent)
        self.path = Path(tempfile.mkdtemp(prefix=self.prefix, dir=str(self.parent)))
        try:
            compose(self.path, self.real, self.own)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self.path

    def __exit__(self, *exc) -> None:
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)
            self.path = None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def sweep(parent: Path) -> None:
    try:
        entries = list(os.scandir(parent))
    except OSError:
        return
    for entry in entries:
        pid = entry.name.removeprefix(PREFIX).split("-", 1)[0]
        if entry.name.startswith(PREFIX) and pid.isdigit() and not _pid_alive(int(pid)):
            shutil.rmtree(entry.path, ignore_errors=True)


def install(folder=None) -> Path:
    folder = Path(folder).expanduser() if folder else Path.home() / ".local" / "bin"
    if not folder.is_dir():
        private_dir(folder)
    text = Path(__file__).read_text(encoding="utf-8")
    target = folder / COMMAND
    staging = folder / f".{COMMAND}.{os.getpid()}"
    staging.write_text(text, encoding="utf-8")
    os.chmod(staging, 0o755)
    os.replace(staging, target)
    return target


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    value = str(os.environ.get("AGY_ACCOUNTS_DIR") or "").strip()
    root = Path(value).expanduser() if value else Path(os.environ.get("HOME") or Path.home()) / ACCOUNTS_DIR
    if not argv or argv[0] in ("-h", "--help"):
        prog = COMMAND if Path(__file__).name == COMMAND else "agy_as.py"
        print(USAGE.format(prog=prog), file=sys.stderr if not argv else sys.stdout)
        return 0 if argv else 2
    if argv[0] == "--install":
        target = install(argv[1] if len(argv) > 1 else None)
        print(f"已装好 {target}")
        return 0
    if argv[0] == "--list":
        names = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")) if root.is_dir() else []
        for name in names:
            print(f"{name}\\t{'已登录' if signed_in(root / name) else '未登录'}\\t{root / name}")
        if not names:
            print(f"{root} 下还没有账号：第一次运行 agy-as 账号名 时创建", file=sys.stderr)
        return 0
    name, args = argv[0], argv[1:]
    if not name or name.startswith((".", "-")) or "/" in name:
        print(f"账号名不能是 {name!r}", file=sys.stderr)
        return 2
    own = root / name
    if not signed_in(own):
        print(f"账号 {name} 还没有登录：在 agy 里选 Google OAuth，用这个账号登录（登录存在 {own}）", file=sys.stderr)
    real = Path(os.environ.get("HOME") or Path.home())
    homes = private_dir(root / HOMES)
    sweep(homes)
    child = None

    def forward(signum, _frame):
        if child is not None:
            child.send_signal(signum)
    signal.signal(signal.SIGINT, lambda *_: None)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, forward)
    with AccountHome(homes, real, own, prefix=f"{PREFIX}{os.getpid()}-") as home:
        try:
            child = subprocess.Popen([os.environ.get("AGY_CMD") or "agy", *args], env={**os.environ, "HOME": str(home)})
        except OSError as exc:
            print(f"agy 不能运行：{exc.strerror or exc}", file=sys.stderr)
            return 127
        return child.wait()


if __name__ == "__main__":
    sys.exit(main())
'''


def install(folder=None) -> Path:
    """Write ``agy-as`` as a standalone executable into ``folder`` (default ~/.local/bin)."""
    folder = Path(folder).expanduser() if folder else Path.home() / ".local" / "bin"
    if not folder.is_dir():
        private_dir(folder)
    target = folder / COMMAND
    staging = folder / f".{COMMAND}.{os.getpid()}"
    staging.write_text(_STANDALONE_AGY_AS, encoding="utf-8")
    os.chmod(staging, 0o755)
    os.replace(staging, target)
    return target


def link_problem(folder=None) -> str:
    """Why ``agy-as`` in ``folder`` needs installing again; '' when fine or absent."""
    target = (Path(folder).expanduser() if folder else Path.home() / ".local" / "bin") / COMMAND
    if os.path.islink(target):
        if not target.exists():
            return f"{target} 指向的文件已经没有了"
        if "covey_internal" in os.readlink(target):
            return f"{target} 还指向扩展里的旧文件"
        return ""
    try:
        with open(target, encoding="utf-8", errors="replace") as found:
            head = found.read(4096)
    except OSError:
        return ""
    return f"{target} 还在找扩展里的旧文件" if OLD_PLACE in head else ""


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    root = accounts_dir()
    if not argv or argv[0] in ("-h", "--help"):
        prog = COMMAND if Path(__file__).name == COMMAND else "agy_as.py"
        print(USAGE.format(prog=prog), file=sys.stderr if not argv else sys.stdout)
        return 0 if argv else 2
    if argv[0] == "--install":
        target = install(argv[1] if len(argv) > 1 else None)
        print(f"已装好 {target}")
        return 0
    if argv[0] == "--list":
        names = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")) if root.is_dir() else []
        for name in names:
            print(f"{name}\t{'已登录' if signed_in(root / name) else '未登录'}\t{root / name}")
        if not names:
            print(f"{root} 下还没有账号：第一次运行 agy-as 账号名 时创建", file=sys.stderr)
        return 0
    name, args = argv[0], argv[1:]
    if not name or name.startswith((".", "-")) or "/" in name:
        print(f"账号名不能是 {name!r}", file=sys.stderr)
        return 2
    own = root / name
    if not signed_in(own):
        print(f"账号 {name} 还没有登录：在 agy 里选 Google OAuth，用这个账号登录（登录存在 {own}）", file=sys.stderr)
    real = Path(os.environ.get("HOME") or Path.home())
    homes_dir = private_dir(root / HOMES)
    sweep(homes_dir)
    child = None

    def forward(signum, _frame):
        if child is not None:
            child.send_signal(signum)
    signal.signal(signal.SIGINT, lambda *_: None)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, forward)
    with AccountHome(homes_dir, real, own, prefix=f"{PREFIX}{os.getpid()}-") as home:
        try:
            child = subprocess.Popen([os.environ.get("AGY_CMD") or "agy", *args], env={**os.environ, "HOME": str(home)})
        except OSError as exc:
            print(f"agy 不能运行：{exc.strerror or exc}", file=sys.stderr)
            return 127
        return child.wait()


homes = SimpleNamespace(
    GEMINI=GEMINI, CLI=CLI, TOKEN=TOKEN, UNIFIED_TOKEN=UNIFIED_TOKEN, TOKENS=TOKENS, SHARED=SHARED, PREFIX=PREFIX,
    AccountHome=AccountHome, prepare=prepare, compose=compose, signed_in=signed_in,
    sweep=sweep, accounts_dir=accounts_dir, install=install, link_problem=link_problem, main=main,
)


# Self-contained quota snapshot schema and store (<state>/quota/agy.<group>.json).
_Q_SCHEMA = 1
_Q_FOLDER = "quota"
_Q_MAX_ACCOUNTS, _Q_MAX_WINDOWS = 50, 8
_Q_TITLE_CHARS, _Q_ALIAS_CHARS, _Q_LABEL_CHARS, _Q_LOGIN_CHARS = 20, 20, 12, 80
_Q_MIN_TTL, _Q_MAX_TTL = 30, 7 * 86400
_Q_OK, _Q_SPENT, _Q_COOLING, _Q_PAUSED, _Q_LOGIN, _Q_EXPIRED, _Q_UNKNOWN = (
    "ok", "spent", "cooling", "paused", "login_required", "expired", "unknown"
)
_Q_STATES = (_Q_OK, _Q_SPENT, _Q_COOLING, _Q_PAUSED, _Q_LOGIN, _Q_EXPIRED, _Q_UNKNOWN)
_Q_WAITING = (_Q_SPENT, _Q_COOLING, _Q_UNKNOWN)
_Q_WINDOW_KINDS = ("5h", "7d", "day", "other")
_Q_SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,40}")
_Q_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_Q_CUT = "…"
_Q_SCRUB = (
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I),
    re.compile(r"(?:~|\.{0,2})/[\w.@-]+(?:/[\w.@-]*)+"),
    re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"),
    re.compile(r"\b[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){3,}\b", re.I),
    re.compile(r"\b(?:sk|ak|pk|key|tok|token)[-_][\w-]{6,}", re.I),
    re.compile(r"[A-Za-z0-9_+/=-]{24,}"),
)


def _q_scrub(text, limit) -> str:
    text = " ".join(str(text or "").split())
    for pattern in _Q_SCRUB:
        text = pattern.sub(_Q_CUT, text)
    text = re.sub(re.escape(_Q_CUT) + r"(?:\s*" + re.escape(_Q_CUT) + ")+", _Q_CUT, text)
    return text[:limit].strip()


def _q_login_ok(value) -> bool:
    return isinstance(value, str) and len(value) <= _Q_LOGIN_CHARS and _Q_EMAIL.fullmatch(value) is not None


def _q_time(value, what):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{what} 要是 epoch 秒")
    return float(value) or None


def _q_fraction(value, what):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} 要是 0 到 1 的数")
    return min(1.0, max(0.0, float(value)))


def _q_window(row, where) -> dict:
    if not isinstance(row, dict):
        raise ValueError(f"{where} 要是对象")
    kind = row.get("kind")
    if not isinstance(kind, str):
        raise ValueError(f"{where}.kind 缺了")
    if "used" not in row:
        raise ValueError(f"{where}.used 缺了（读不到写 null，不要写 0）")
    window = {"kind": kind if kind in _Q_WINDOW_KINDS else "other",
              "used": _q_fraction(row.get("used"), f"{where}.used")}
    label = _q_scrub(row.get("label"), _Q_LABEL_CHARS) if row.get("label") is not None else ""
    if label:
        window["label"] = label
    for key in ("resets_at", "checked_at"):
        at = _q_time(row.get(key), f"{where}.{key}")
        if at:
            window[key] = at
    ceiling = _q_fraction(row.get("ceiling"), f"{where}.ceiling")
    if ceiling is not None:
        window["ceiling"] = ceiling
    return window


def _q_account(row, number) -> dict:
    where = f"accounts[{number}]"
    if not isinstance(row, dict):
        raise ValueError(f"{where} 要是对象")
    alias = _q_scrub(row.get("alias"), _Q_ALIAS_CHARS)
    if not alias or alias == _Q_CUT:
        raise ValueError(f"{where}.alias 缺了，或只有不能显示的内容（邮箱、地址、密钥）")
    state = row.get("state")
    if state not in _Q_STATES:
        raise ValueError(f"{where}.state 要是 {'、'.join(_Q_STATES)} 之一")
    windows = row.get("windows", [])
    if not isinstance(windows, list) or len(windows) > _Q_MAX_WINDOWS:
        raise ValueError(f"{where}.windows 要是不超过 {_Q_MAX_WINDOWS} 个的列表")
    account = {"alias": alias, "state": state,
               "available_at": None if state == _Q_OK else _q_time(row.get("available_at"), f"{where}.available_at"),
               "windows": [_q_window(w, f"{where}.windows[{n}]") for n, w in enumerate(windows)]}
    if row.get("active") is True:
        account["active"] = True
    if _q_login_ok(row.get("login")):
        account["login"] = row["login"]
    expires = _q_time(row.get("expires_at"), f"{where}.expires_at")
    if expires:
        account["expires_at"] = expires
    return account


def _q_parse(data) -> dict:
    if not isinstance(data, dict) or data.get("schema") != _Q_SCHEMA:
        raise ValueError(f"schema 要是 {_Q_SCHEMA}")
    collected = _q_time(data.get("collected_at"), "collected_at")
    if not collected:
        raise ValueError("collected_at 缺了")
    ttl = data.get("ttl")
    if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not math.isfinite(ttl) or ttl <= 0:
        raise ValueError("ttl 要是正数（秒）")
    rows = data.get("accounts")
    if not isinstance(rows, list) or len(rows) > _Q_MAX_ACCOUNTS:
        raise ValueError("accounts 要是列表")
    snap = {"schema": _Q_SCHEMA, "collected_at": collected, "ttl": min(_Q_MAX_TTL, max(_Q_MIN_TTL, float(ttl))),
            "accounts": [_q_account(row, n) for n, row in enumerate(rows)]}
    title = _q_scrub(data.get("title"), _Q_TITLE_CHARS) if data.get("title") is not None else ""
    if title and title != _Q_CUT:
        snap["title"] = title
    return snap


def _q_pool(snap) -> dict:
    given = snap.get("pool") if isinstance(snap, dict) else None
    if isinstance(given, dict):
        return dict(given)
    rows = snap.get("accounts") or [] if isinstance(snap, dict) else []
    usable = sum(1 for a in rows if a.get("state") == _Q_OK)
    times = [a["available_at"] for a in rows if a.get("state") in _Q_WAITING and a.get("available_at")]
    return {"usable": usable, "total": len(rows), "next_available_at": min(times) if times and not usable else None}


class _QuotaStore:
    def __init__(self, state_dir):
        self.folder = Path(state_dir) / _Q_FOLDER

    def path(self, source) -> Path:
        if not _Q_SOURCE_ID.fullmatch(str(source or "")):
            raise ValueError(f"来源 id 不对：{source!r}")
        return self.folder / f"{source}.json"

    def read(self, source) -> dict:
        try:
            entry = read_json(self.path(source), {})
        except (OSError, ValueError):
            return {}
        return entry if isinstance(entry, dict) else {}

    def entries(self) -> list:
        try:
            names = sorted(p.stem for p in self.folder.glob("*.json"))
        except OSError:
            return []
        found = []
        for name in names:
            entry = self.read(name) if _Q_SOURCE_ID.fullmatch(name) else {}
            if entry.get("source") == name:
                found.append(entry)
        return found

    def saved(self, source, kind, snap, *, title="", now=None, **extra) -> dict:
        now = time.time() if now is None else now
        entry = {"source": source, "kind": kind, "title": title or snap.get("title") or "", "snapshot": snap,
                 "read_at": now, "ok_at": now, "error": "", "absent": False, **extra}
        ensure_private_dir(self.folder)
        write_json(self.path(source), entry, ensure_ascii=False, indent=1)
        return entry

    def forget(self, source) -> None:
        with contextlib.suppress(OSError, ValueError):
            self.path(source).unlink()


quota = SimpleNamespace(
    SCHEMA=_Q_SCHEMA, OK=_Q_OK, SPENT=_Q_SPENT, PAUSED=_Q_PAUSED, LOGIN=_Q_LOGIN, UNKNOWN=_Q_UNKNOWN,
    WINDOW_KINDS=_Q_WINDOW_KINDS, ALIAS_CHARS=_Q_ALIAS_CHARS, CUT=_Q_CUT,
    scrub=_q_scrub, login_ok=_q_login_ok, parse=_q_parse, pool=_q_pool, Store=_QuotaStore,
)


ACCOUNTS_CONFIG_ENV = "COVEY_AGY_ACCOUNTS"
CONFIG_FILE = "agy-accounts.json"
FOLDER = "agy-accounts"  # Under the state directory.
NAME_LIMIT = 20
SPENT = 0.01  # A bucket with this fraction left or less is spent.
NEAR = 0.1  # When agy's own words say a spent quota, /usage may lag by a request or two: this much left is spent too.
UNKNOWN_HOLD = 3600  # Seconds a spent account is held out when /usage says no reset.
UNKNOWN_AVOID = 3600  # Seconds a recently unprobeable active account yields to a healthy peer.
PROBE_SECONDS = 30
LOG_LIMIT = 1024 * 1024
TURNS_LIMIT = 1024 * 1024
SNAPSHOT_TTL = 600
QUOTA_WORDS = re.compile(r"exhausted your (?:quota|capacity)|out of quota|quota.?exhausted|individual quota reached",
                         re.I)
RESET_WORDS = re.compile(r"reset after\s+((?:\d+\s*[dhms]\s*)+)", re.I)
GROUPS = ("gemini", "3p")
GROUP_LABELS = {"gemini": "Gemini", "3p": "Claude/GPT"}
PROBE_PARALLEL = 4
GROUP_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,20}")
LOGIN_WORDS = re.compile(r"OAuth: authenticated successfully as (\S+)")
LOG_TAIL = 256 * 1024
RECENT_DAYS = 7
FRESH_READ = 120
NEVER = float("inf")
EXHAUSTED = "exhausted"
WINDOW_LABELS = {"5h": "5 小时额度", "weekly": "周额度"}
WINDOW_KINDS = {"5h": ("5h", "5 小时"), "weekly": ("7d", "周")}


@dataclass(frozen=True)
class Account:
    name: str
    home: Path | None  # None: this machine's own login, the real HOME.


def config_path(environ=None) -> Path:
    value = str(cenv.get(ACCOUNTS_CONFIG_ENV, "", environ) or "").strip()
    return Path(value).expanduser() if value else data_home() / CONFIG_FILE


def load(environ=None) -> list[Account]:
    """The configured accounts; [] when there is no file, it is turned off or lists fewer than two."""
    path = config_path(environ)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} 读不了：{type(exc).__name__}") from None
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        raise ValueError(f"{path} 要有 accounts 列表")
    if data.get("enabled") is False:
        return []
    accounts, names = [], set()
    for row in data["accounts"]:
        name = str(row.get("name") or "").strip() if isinstance(row, dict) else ""
        home = row.get("home") if isinstance(row, dict) else None
        if not name or len(name) > NAME_LIMIT or name in names:
            raise ValueError(f"{path}：每个账号要有不重复的 name（{NAME_LIMIT} 字以内）")
        if home is not None and (not isinstance(home, str) or not Path(home).expanduser().is_absolute()):
            raise ValueError(f"{path}：{name} 的 home 要是绝对路径")
        names.add(name)
        if row.get("enabled") is not False:
            accounts.append(Account(name, Path(home).expanduser() if home else None))
    if sum(account.home is None for account in accounts) > 1:
        raise ValueError(f"{path}：只能有一个账号不写 home（本机原来的登录）")
    return accounts if len(accounts) >= 2 else []


def configured(environ=None) -> bool:
    """Whether the accounts are on (two or more); False for a file that cannot be used too."""
    try:
        return bool(load(environ))
    except ValueError:
        return False


def epoch(value) -> float:
    """Seconds of an RFC 3339 time (agy's ``2026-11-30T02:53:56Z``); 0 for none."""
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def buckets(text) -> dict | None:
    """Every bucket of ``agy -p /usage --output-format json``'s output."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    groups = (((data.get("command") or {}).get("data") or {}).get("groups")
              if isinstance(data, dict) and data.get("status") == "SUCCESS" else None)
    if not isinstance(groups, list):
        return None
    found = {}
    for group in groups:
        rows = [b for b in (group.get("buckets") or ()) if isinstance(b, dict)
                and isinstance(b.get("remaining_fraction"), (int, float))] if isinstance(group, dict) else []
        if not rows:
            continue
        key = str(rows[0].get("id") or "").rpartition("-")[0] or str(group.get("name") or "")
        found[key] = {"name": str(group.get("name") or key), "models": str(group.get("description") or ""),
                      "buckets": [{"window": str(b.get("window") or ""), "left": float(b["remaining_fraction"]),
                                   "reset": epoch(b.get("reset_time"))} for b in rows]}
    return found or None


def tightest(group) -> dict:
    rows = group["buckets"]
    lowest = min(rows, key=lambda b: b["left"])
    spent = [b for b in rows if b["left"] <= SPENT]
    last = max(spent, key=lambda b: b["reset"]) if spent else None
    return {"name": group["name"], "models": group["models"], "left": lowest["left"], "reset": (last or lowest)["reset"],
            "window": (last or lowest)["window"]}


def reset_in(words) -> int:
    found = RESET_WORDS.search(str(words or ""))
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(int(n) * units[u.lower()] for n, u in re.findall(r"(\d+)\s*([dhms])", found.group(1), re.I)) if found else 0


HOLD_KEY = "hold"
HOLD_RECHECK = 600


def hold(state_dir, model, reset_at, now=None) -> None:
    """With no accounts listed (``configured`` False): hold this machine's login out of ``model``'s group."""
    now = time.time() if now is None else now
    group = group_of(state_dir, model)
    try:
        Records(state_dir).change(lambda state: state.update({HOLD_KEY: {
            **(state.get(HOLD_KEY) if isinstance(state.get(HOLD_KEY), dict) else {}),
            group: {"reset_at": float(reset_at), "seen_at": now, "model": str(model or "")}}}))
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("agy hold not written: %s", type(exc).__name__)


def holding(state_dir, model, now=None) -> dict | None:
    """The hold of ``model``'s group a new turn is refused for ({reset_at, seen_at, model}), or None."""
    now = time.time() if now is None else now
    held_map = Records(state_dir).read().get(HOLD_KEY)
    row = held_map.get(group_of(state_dir, model)) if isinstance(held_map, dict) else None
    if not isinstance(row, dict) or not all(isinstance(row.get(k), (int, float)) for k in ("reset_at", "seen_at")):
        return None
    return row if row["reset_at"] > now and now - row["seen_at"] < HOLD_RECHECK else None


def display_name(state_dir, model) -> str:
    try:
        row = read_json(Path(state_dir) / "launch-models" / "agy.json").get("models", {}).get(model)
    except (OSError, ValueError, AttributeError):
        return ""
    return str(row.get("display_name") or "") if isinstance(row, dict) else ""


def group_of(state_dir, model, usage=None) -> str:
    name = display_name(state_dir, model) if model else ""
    for key, group in (usage or {}).items():
        if name and re.search(r"(?<![\w.])" + re.escape(name) + r"(?![\w.])", group["models"], re.I):
            return key
    low = str(model or "").lower()
    return "3p" if low.startswith(("claude", "gpt", "o1", "o3", "o4", "opus", "sonnet", "haiku", "codex")) else "gemini"


def login_mark(account, real=None):
    home = account.home if account.home is not None else Path(real or Path.home())
    cli = Path(home) / GEMINI / CLI
    marks = []
    for name in TOKENS:
        try:
            info = (cli / name).stat()
        except OSError:
            continue
        marks.append([name, info.st_mtime_ns, info.st_size])
    if not marks:
        return None
    if len(marks) == 1 and marks[0][0] == TOKEN:
        return marks[0][1:]
    return marks


def active_of(state, group) -> str:
    active = state.get("active")
    if isinstance(active, str):
        return active
    return str(active.get(group) or "") if isinstance(active, dict) else ""


def signed_out(state, account, now, real=None) -> bool:
    row = (state.get("login") or {}).get(account.name)
    if isinstance(row, (int, float)) and not isinstance(row, bool):
        if row > now:
            return True
    elif isinstance(row, dict) and row.get("mark", False) == login_mark(account, real):
        return True
    return account.home is not None and not signed_in(account.home)


def recent_unknown(state, name: str, now: float) -> bool:
    """Whether ``name``'s latest /usage probe failed more recently than its last successful read and within UNKNOWN_AVOID."""
    unknown_at = float((state.get("unknown") or {}).get(name) or 0)
    read_at = float(((state.get("usage") or {}).get(name) or {}).get("at") or 0)
    return unknown_at > read_at and now - unknown_at < UNKNOWN_AVOID


def held(state, account, group, now, real=None) -> bool:
    if (state.get("spent", {}).get(account.name) or {}).get(group, 0) > now:
        return True
    if account.name in (state.get("paused") or {}):
        return True
    return signed_out(state, account, now, real)


def only_of(state, accounts):
    name = state.get("only")
    return next((a for a in accounts if a.name == name), None) if name else None


def standing(state, account, group, now) -> tuple:
    read = (state.get("usage") or {}).get(account.name)
    found = ((read.get("groups") or {}).get(group) if isinstance(read, dict) else None) or {}
    lefts, resets = [], []
    for bucket in (found.get("buckets") or ()) if isinstance(found, dict) else ():
        try:
            left, reset = float(bucket.get("left", 0)), float(bucket.get("reset") or 0)
        except (AttributeError, TypeError, ValueError):
            continue
        if 0 < reset <= now:
            left = 1.0
        lefts.append(left)
        if reset > now and left < 1.0:
            resets.append(reset)
    return (min(lefts) if lefts else None), min(resets, default=NEVER)


def rank(state, account, group, now) -> tuple:
    left, reset = standing(state, account, group, now)
    return (2 if left is None else 1 if left <= NEAR else 0), reset


def standing_words(state, account, group, now) -> str:
    left, reset = standing(state, account, group, now)
    if left is None:
        return ""
    share = f"剩 {max(0, min(100, int(left * 100 + 1e-9)))}%"
    if reset != NEVER:
        return f"（{share}，{when(reset, now)} 重置）"
    return f"（{share}，还没开始计时）" if left >= 1.0 else f"（{share}）"


def coming_back(state, accounts, group, now, real=None) -> list:
    only = only_of(state, accounts)
    found = []
    for account in ([only] if only else accounts):
        until = (state.get("spent", {}).get(account.name) or {}).get(group, 0)
        if (until > now and account.name not in (state.get("paused") or {})
                and not signed_out(state, account, now, real)):
            found.append((until, account))
    return sorted(found, key=lambda row: row[0])


def pick(state, accounts, group, now, real=None) -> Account:
    only = only_of(state, accounts)
    if only is not None:
        return only
    active = next((a for a in accounts if a.name == active_of(state, group)), accounts[0])
    if not held(state, active, group, now, real):
        if not recent_unknown(state, active.name, now):
            return active
        healthy = [a for a in accounts if a != active and not held(state, a, group, now, real)
                   and not recent_unknown(state, a.name, now)]
        if healthy:
            return min(healthy, key=lambda a: rank(state, a, group, now))
        return active
    free = [a for a in accounts if not held(state, a, group, now, real)]
    if free:
        healthy = [a for a in free if not recent_unknown(state, a.name, now)]
        pool = healthy or free
        return min(pool, key=lambda a: rank(state, a, group, now))
    back = coming_back(state, accounts, group, now, real)
    return back[0][1] if back else active


def back_at(state, accounts, group, now, real=None) -> float:
    back = coming_back(state, accounts, group, now, real)
    return back[0][0] if back else 0.0


def exhausted_words(group, back, count, only="", now=None) -> str:
    label = label_of(group)
    whom = f"只用{only}：它的 {label} 额度用完了" if only else f"{count} 个号的 {label} 额度都用完了或要重新登录"
    return whom + (f"，最早 {when(back, now)} 恢复" if back else "，没有会自己恢复的号（要重新登录的号登录后再试）")


def when(seconds, now=None) -> str:
    moment = dt.datetime.fromtimestamp(seconds)
    today = dt.datetime.fromtimestamp(time.time() if now is None else now).date()
    return f"{moment:%H:%M}" if moment.date() == today else f"{moment.month}月{moment.day}日 {moment:%H:%M}"


def groups_of(state) -> list:
    found = list(GROUPS)
    for read in (state.get("usage") or {}).values():
        for key in ((read or {}).get("groups") or {}) if isinstance(read, dict) else ():
            if isinstance(key, str) and key not in found and GROUP_ID.fullmatch(key):
                found.append(key)
    return found


def label_of(group, state=None) -> str:
    if group in GROUP_LABELS:
        return GROUP_LABELS[group]
    for read in ((state or {}).get("usage") or {}).values():
        name = ((((read or {}).get("groups") or {}) if isinstance(read, dict) else {}).get(group) or {}).get("name")
        if isinstance(name, str) and name.strip():
            return " ".join(name.split())[:20]
    return group


class Records:
    """``<state>/agy-accounts/``: the state every task runner shares, the log and the turns' accounts."""

    def __init__(self, state_dir):
        self.folder = Path(state_dir) / FOLDER
        self.log = line_log(self.folder / "accounts.log", max_bytes=LOG_LIMIT, keep=2, live=True)

    def read(self) -> dict:
        try:
            state = read_json(self.folder / "state.json", {})
        except (OSError, ValueError):
            return {}
        return state if isinstance(state, dict) else {}

    def change(self, change) -> dict:
        ensure_private_dir(self.folder)
        with file_lock(self.folder / "state.lock"):
            state = self.read()
            for key in ("spent", "login", "groups", "unknown", "usage", "paused", "switched", "logins", EXHAUSTED):
                if not isinstance(state.get(key), dict):
                    state[key] = {}
            if not isinstance(state.get("active"), dict):
                old = state.get("active")
                state["active"] = {group: old for group in GROUPS} if isinstance(old, str) and old else {}
            change(state)
            write_json(self.folder / "state.json", state, ensure_ascii=False, indent=1)
        return state

    @contextlib.contextmanager
    def switching(self, group):
        ensure_private_dir(self.folder)
        with file_lock(self.folder / f"switch-{re.sub(r'[^a-z0-9]', '', group.lower()) or 'group'}.lock"):
            yield

    def turn(self, row) -> None:
        path = self.folder / "turns.jsonl"
        try:
            ensure_private_dir(self.folder)
            with contextlib.suppress(FileNotFoundError):
                if path.stat().st_size > TURNS_LIMIT:
                    os.replace(path, path.with_suffix(".jsonl.1"))
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as out:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as exc:
            self.log(f"turns-error {type(exc).__name__}")


def probe(command, home, cwd, environ) -> dict | None:
    """``buckets`` of ``agy -p /usage`` as the account whose HOME is ``home``; runs in a ScratchHome (T1167)."""
    try:
        scratch = ScratchHome(cwd, {"HOME": str(home)})
        path = scratch.__enter__()
    except OSError:
        return None
    try:
        try:
            process = subprocess.Popen([*command, "-p", "/usage", "--output-format", "json"], cwd=str(cwd),
                                       env={**environ, "HOME": str(path)}, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                       start_new_session=True)
        except OSError:
            return None
        try:
            out, _ = process.communicate(timeout=PROBE_SECONDS)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            return None
        return buckets(out)
    finally:
        scratch.__exit__(None, None, None)


def read_usage(records, command, account, real, environ, run="") -> dict | None:
    cwd = records.folder / "probe"
    ensure_private_dir(cwd)
    started = time.monotonic()
    found = probe(command, real if account.home is None else account.home, cwd, environ)
    now = time.time()
    left = ",".join("%s:%.3f" % (key, tightest(group)["left"]) for key, group in (found or {}).items())
    records.log(f"probe run={run} account={account.name} ok={int(found is not None)} "
                f"ms={round((time.monotonic() - started) * 1000)} left={left}")

    def keep(state):
        if found is None:
            state["unknown"][account.name] = now
            return
        state["unknown"].pop(account.name, None)
        state["usage"][account.name] = {"at": now, "groups": found}
        login = state["login"].get(account.name)
        if isinstance(login, dict) or isinstance(login, (int, float)):
            state["login"].pop(account.name, None)
        for key, group in found.items():
            low = tightest(group)
            if low["left"] <= SPENT:
                until = low["reset"] if low["reset"] > now else now + UNKNOWN_HOLD
                state["spent"].setdefault(account.name, {})[key] = max(
                    until, (state["spent"].get(account.name) or {}).get(key, 0))
            elif (state["spent"].get(account.name) or {}).get(key, 0) > now:
                state["spent"][account.name].pop(key, None)
    records.change(keep)
    return found


class Turn:
    """One turn's accounts: the one it starts on (``first``), ``__call__`` (switch), and ``settle``."""

    def __init__(self, ctx, env, accounts, stack, records, run_id=""):
        self.ctx, self.env, self.accounts, self.stack, self.records = ctx, env, accounts, stack, records
        self.real = Path(env.get("HOME") or Path.home())
        self.group = group_of(ctx.state_dir, ctx.model)
        self.run = str(run_id or "")
        self.current = None
        self.exhausted = None

    def first(self) -> dict:
        now = time.time()
        state = self.records.read()
        self.group = str((state.get("groups") or {}).get(self.ctx.model or "") or self.group)
        self.current = pick(state, self.accounts, self.group, now, self.real)
        if active_of(state, self.group) != self.current.name and only_of(state, self.accounts) is None:
            self.records.change(lambda s: s["active"].__setitem__(self.group, self.current.name))
        self.records.log(f"turn run={self.run[:8]} account={self.current.name} group={self.group}")
        self.records.turn({"at": round(now), "run": self.run, "account": self.current.name, "group": self.group,
                           "model": str(self.ctx.model or "")})
        return self.env_of(self.current)

    def env_of(self, account) -> dict:
        if account.home is None:
            return self.env
        tmp = Path(self.ctx.state_dir) / "tmp"
        sweep(tmp)
        home = self.stack.enter_context(AccountHome(tmp, self.real, account.home, prefix=f"{PREFIX}{os.getpid()}-"))
        return {**self.env, "HOME": str(home)}

    def usage(self, account) -> dict | None:
        found = read_usage(self.records, self.ctx.backend_cmd, account, self.real, self.env, self.run[:8])
        return None if found is None else {key: tightest(group) for key, group in found.items()}

    def __call__(self, failure):
        try:
            return self._switch(failure if isinstance(failure, dict) else {})
        except Exception as exc:
            self.records.log(f"switch-error run={self.run[:8]} {type(exc).__name__}: {str(exc)[:200]}")
            return None

    switch = __call__

    def _spent(self, failure, now):
        current, code = self.current, str(failure.get("code") or "")
        if code == "authentication_error":
            mark = login_mark(current, self.real)
            self.records.change(lambda s: s["login"].__setitem__(current.name, {"at": now, "mark": mark}))
            return f"{current.name}的登录用不了了，要重新登录"
        usage, words = self.usage(current), str(failure.get("error") or "")
        if usage is not None:
            self.group = group_of(self.ctx.state_dir, self.ctx.model, usage)
            spent = [key for key, group in usage.items() if group["left"] <= SPENT]
            if self.group not in usage and len(spent) == 1:
                self.group = spent[0]
            if self.group in usage:
                self.records.change(lambda s: s["groups"].__setitem__(self.ctx.model or "", self.group))
        group = (usage or {}).get(self.group) or {}
        by_usage = usage is not None and group.get("left", 1.0) <= SPENT
        by_words = bool(QUOTA_WORDS.search(words)) and (usage is None or group.get("left", 1.0) <= NEAR)
        if not (by_usage or by_words):
            why = "quota-left" if usage is not None else "no-usage"
            self.records.log(f"stay run={self.run[:8]} account={current.name} code={code} group={self.group} why={why}")
            return None
        back = group.get("reset", 0) if by_usage else (now + reset_in(words) if reset_in(words) else
                                                       group.get("reset", 0))
        until = back if back > now else now + UNKNOWN_HOLD
        self.records.change(lambda s: s["spent"].setdefault(current.name, {}).__setitem__(
            self.group, max(until, (s["spent"].get(current.name) or {}).get(self.group, 0))))
        window = WINDOW_LABELS.get(group.get("window"), "额度")
        label = label_of(self.group)
        return (f"{current.name}的 {label} {window}用完了（{when(until, now)} 恢复）" if back > now
                else f"{current.name}的 {label} 额度用完了")

    def _switch(self, failure):
        now, current, code = time.time(), self.current, str(failure.get("code") or "")
        with self.records.switching(self.group):
            state = self.records.read()
            only = only_of(state, self.accounts)
            moved = next((a for a in self.accounts if a.name == active_of(state, self.group)), None)
            if (only is None and moved is not None and moved != current and not held(state, moved, self.group, now,
                                                                                     self.real)
                    and held(state, current, self.group, now, self.real)):
                return self._go(moved, self.why_held(state, now), code, now, "followed")
            known = (code != "authentication_error"
                     and (state.get("spent", {}).get(current.name) or {}).get(self.group, 0) > now)
            if known:
                self.records.log(f"known run={self.run[:8]} account={current.name} code={code} group={self.group}")
            head = self.why_held(state, now) if known else self._spent(failure, now)
            if head is None:
                return None
            if only is not None:
                return self._none_left(code, now, head)
            found = self._next(now)
            if found is None:
                return self._none_left(code, now, head)
            candidate, said = found
            return self._go(candidate, head, code, now, "switch", said)

    def _next(self, now):
        state = self.records.read()
        order = self.accounts.index(self.current) if self.current in self.accounts else -1
        others = [a for a in self.accounts[order + 1:] + self.accounts[:max(order, 0)]
                  if a != self.current and not held(state, a, self.group, now, self.real)]
        asked = [a for a in others
                 if now - float(((state.get("usage") or {}).get(a.name) or {}).get("at") or 0) >= FRESH_READ]
        silent = set()
        if asked:
            with ThreadPoolExecutor(max_workers=min(PROBE_PARALLEL, len(asked)), thread_name_prefix="agy-usage") as pool:
                silent = {a.name for a, found in zip(asked, pool.map(self.usage, asked)) if found is None}
        state = self.records.read()
        free = [a for a in others if not held(state, a, self.group, now, self.real)]
        if not free:
            return None
        ranks = {a.name: (a.name in silent, *rank(state, a, self.group, now)) for a in free}
        best = min(free, key=lambda a: ranks[a.name])
        self.records.log(f"rank run={self.run[:8]} group={self.group} to={best.name} " + " ".join(
            f"{name}:" + ("silent" if quiet else f"{tier}/{'never' if reset == NEVER else round(reset)}")
            for name, (quiet, tier, reset) in ranks.items()))
        return best, "" if best.name in silent else standing_words(state, best, self.group, now)

    def why_held(self, state, now) -> str:
        name, until = self.current.name, (state.get("spent", {}).get(self.current.name) or {}).get(self.group, 0)
        if until > now:
            return f"{name}的 {label_of(self.group)} 额度用完了（{when(until, now)} 恢复）"
        if name in (state.get("paused") or {}):
            return f"{name}暂停了"
        return f"{name}的登录用不了了，要重新登录"

    def _go(self, candidate, head, code, now, why, said=""):
        env = self.env_of(candidate)
        current = self.current

        def note(state):
            state["active"][self.group] = candidate.name
            state["switched"][self.group] = {"at": now, "from": current.name, "to": candidate.name, "why": head}
        self.records.change(note)
        self.records.log(f"{why} run={self.run[:8]} from={current.name} to={candidate.name} code={code} "
                         f"group={self.group}")
        self.records.turn({"at": round(now), "run": self.run, "account": candidate.name, "group": self.group,
                           "model": str(self.ctx.model or ""), "from": current.name})
        self.current = candidate
        return env, f"{head}，换{candidate.name}接着做{said}"

    def _none_left(self, code, now, head):
        state = self.records.read()
        only = only_of(state, self.accounts)
        back = back_at(state, self.accounts, self.group, now, self.real)
        self.exhausted = {"group": self.group, "back": back, "count": len(self.accounts),
                          "only": only.name if only else "", "head": head}
        self.records.change(lambda s: s[EXHAUSTED].__setitem__(self.group, {"at": now, "back": back}))
        self.records.log(f"stay run={self.run[:8]} account={self.current.name} code={code} group={self.group} "
                         f"why={'only' if only else 'none-left'}")
        return None

    def settle(self, result):
        found, outcome = self.exhausted, getattr(result, "outcome", None)
        if (found is None or outcome is None or outcome.status != "failed"
                or outcome.error_code not in ("quota_exhausted", "rate_limited", "authentication_error")):
            return result
        import dataclasses

        back = found["back"]
        detail = exhausted_words(found["group"], back, found["count"], found["only"])
        code = "quota_exhausted" if back or outcome.error_code != "authentication_error" else "authentication_error"
        changed = dataclasses.replace(outcome, error_code=code)
        limit = {**(result.limit or {}), "reset_at": back, "group": found["group"]} if back else result.limit
        return dataclasses.replace(result, text=changed.summary(detail), outcome=changed, failure_detail=detail,
                                   limit=limit)


def refusal(state_dir, model, environ=None, now=None) -> dict | None:
    """With the accounts on, ``{"reset_at", "group", "detail"}`` when a new turn on ``model`` would only fail."""
    now = time.time() if now is None else now
    try:
        accounts = load(environ)
    except ValueError:
        return None
    if not accounts:
        return None
    state = Records(state_dir).read()
    group = str((state.get("groups") or {}).get(model or "") or group_of(state_dir, model))
    mark = (state.get(EXHAUSTED) or {}).get(group) if isinstance(state.get(EXHAUSTED), dict) else None
    try:
        since = now - float(mark["at"])
    except (TypeError, KeyError, ValueError):
        return None
    if not 0 <= since < HOLD_RECHECK:
        return None
    real = Path((os.environ if environ is None else environ).get("HOME") or Path.home())
    only = only_of(state, accounts)
    if any(not held(state, account, group, now, real) for account in ([only] if only else accounts)):
        return None
    back = back_at(state, accounts, group, now, real)
    if back <= now:
        return None
    Records(state_dir).log(f"refuse model={model or ''} group={group} back={round(back)}")
    return {"reset_at": back, "group": group,
            "detail": exhausted_words(group, back, len(accounts), only.name if only else "", now)}


@contextlib.contextmanager
def turn(ctx, env, *, run_id=""):
    """``(env, switch)`` of one turn on this machine; ``(env, None)`` when it is off."""
    records = Records(ctx.state_dir)
    try:
        accounts = load()
    except ValueError as exc:
        records.log(f"off: {exc}")
        accounts = []
    if not accounts:
        yield env, None
        return
    with contextlib.ExitStack() as stack:
        session = Turn(ctx, env, accounts, stack, records, run_id)
        try:
            found = session.first(), session
        except Exception as exc:
            records.log(f"first-error run={session.run[:8]} {type(exc).__name__}: {str(exc)[:200]}")
            found = env, None
        yield found


def recheck(state_dir, command, environ, name) -> bool:
    accounts = load(environ)
    account = next((a for a in accounts if a.name == name), None)
    if account is None:
        return False
    real = Path(environ.get("HOME") or Path.home())
    return read_usage(Records(state_dir), command, account, real, environ) is not None


def probe_accounts(state_dir, command, environ, *, which="active", fresh=0, now=None) -> list:
    accounts = load(environ)
    if not accounts:
        return []
    records = Records(state_dir)
    state, now = records.read(), time.time() if now is None else now
    real = Path(environ.get("HOME") or Path.home())
    names = ({active_of(state, g) or accounts[0].name for g in GROUPS} if which == "active"
             else {a.name for a in accounts})
    asked = [account for account in accounts if account.name in names
             and now - float(((state.get("usage") or {}).get(account.name) or {}).get("at") or 0) >= fresh
             and not (account.home and not signed_in(account.home))]
    with ThreadPoolExecutor(max_workers=max(1, min(PROBE_PARALLEL, len(asked))), thread_name_prefix="agy-usage") as pool:
        list(pool.map(lambda account: read_usage(records, command, account, real, environ), asked))
    return [account.name for account in asked]


def login_email(home) -> str:
    try:
        with open(Path(home) / GEMINI / CLI / "cli.log", "rb") as log:
            size = os.fstat(log.fileno()).st_size
            log.seek(max(0, size - LOG_TAIL))
            text = log.read().decode("utf-8", "replace")
    except OSError:
        return ""
    found = LOGIN_WORDS.findall(text)
    email = found[-1].rstrip(".,;:)") if found else ""
    return email if quota.login_ok(email) else ""


def logins(records, state, accounts, real) -> dict:
    kept, found, changed = dict(state.get("logins") or {}), {}, {}
    for account in accounts:
        email = login_email(real if account.home is None else account.home)
        if email and kept.get(account.name) != email:
            changed[account.name] = email
        if email or kept.get(account.name):
            found[account.name] = email or kept[account.name]
    if changed:
        records.change(lambda s: s["logins"].update(changed))
    return found


def recent_use(state_dir, now, days=RECENT_DAYS) -> dict:
    found, folder = {}, Path(state_dir) / FOLDER
    for name in ("turns.jsonl.1", "turns.jsonl"):
        try:
            lines = (folder / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
                if float(row["at"]) >= now - days * 86400 and row["group"] and row["account"]:
                    found.setdefault(str(row["group"]), set()).add(str(row["account"]))
            except (ValueError, TypeError, KeyError):
                continue
    return found


def alias_of(account, number) -> str:
    alias = quota.scrub(account.name, quota.ALIAS_CHARS)
    return alias if alias and alias != quota.CUT else f"号 {number}"


def snapshot(state, accounts, group, now, real=None, emails=None) -> dict:
    only = only_of(state, accounts)
    active = only.name if only else active_of(state, group) or accounts[0].name
    rows = []
    for number, account in enumerate(accounts, 1):
        spent_until = (state.get("spent", {}).get(account.name) or {}).get(group, 0)
        if account.name in (state.get("paused") or {}):
            row = {"state": quota.PAUSED}
        elif signed_out(state, account, now, real):
            row = {"state": quota.LOGIN}
        elif spent_until > now:
            row = {"state": quota.SPENT, "available_at": spent_until}
        else:
            read = ((state.get("usage") or {}).get(account.name) or {})
            unknown = float((state.get("unknown") or {}).get(account.name) or 0) > float(read.get("at") or 0)
            row = {"state": quota.UNKNOWN if unknown else quota.OK}
        read = (state.get("usage") or {}).get(account.name) or {}
        windows = []
        for bucket in ((read.get("groups") or {}).get(group) or {}).get("buckets") or ():
            kind, label = WINDOW_KINDS.get(bucket.get("window"), ("other", str(bucket.get("window") or "")[:12]))
            window = {"kind": kind, "label": label, "used": round(1 - float(bucket.get("left", 0)), 4),
                      "checked_at": float(read.get("at") or now)}
            if float(bucket.get("reset") or 0) > 0:
                window["resets_at"] = float(bucket["reset"])
            windows.append(window)
        windows.sort(key=lambda w: quota.WINDOW_KINDS.index(w["kind"]))
        rows.append({"alias": alias_of(account, number), **row, "windows": windows,
                     **({"active": True} if account.name == active else {}),
                     **({"login": emails[account.name]} if (emails or {}).get(account.name) else {})})
    data = {"schema": quota.SCHEMA, "title": f"Antigravity · {label_of(group, state)}", "collected_at": now,
            "ttl": SNAPSHOT_TTL, "accounts": rows}
    return quota.parse(data)


def snapshots(state_dir, environ=None, now=None) -> list:
    store = quota.Store(state_dir)
    try:
        accounts = load(environ)
    except ValueError:
        accounts = []
    if not accounts:
        for entry in store.entries():
            if entry.get("kind") == "agy":
                store.forget(entry["source"])
        return []
    records, now = Records(state_dir), time.time() if now is None else now
    state = records.read()
    environ = os.environ if environ is None else environ
    real = Path(environ.get("HOME") or Path.home())
    emails, used, written = logins(records, state, accounts, real), recent_use(state_dir, now), []
    for group in groups_of(state):
        source = f"agy.{group}"
        moved = (state.get("switched") or {}).get(group) or {}
        last = ({"at": moved.get("at"), "from": quota.scrub(moved.get("from"), quota.ALIAS_CHARS),
                 "to": quota.scrub(moved.get("to"), quota.ALIAS_CHARS),
                 "why": quota.scrub(moved.get("why"), 80)} if moved.get("at") else None)
        recent = [alias_of(account, number) for number, account in enumerate(accounts, 1)
                  if account.name in used.get(group, ())]
        store.saved(source, "agy", snapshot(state, accounts, group, now, real, emails),
                    title=f"Antigravity · {label_of(group, state)}", now=now, group=group, switched=last, recent=recent)
        written.append(source)
    return written


if __name__ == "__main__":
    sys.exit(main())
