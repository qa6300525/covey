"""Shared test support: fixtures, fakes and the slow tier.

Nothing here is named ``test_*.py``, so ``discover`` never collects it. Test
modules import from here and never from each other.
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path



def enter_context(case: unittest.TestCase, manager):
    """``case.enterContext(manager)`` (Python 3.11+): enter ``manager``, leave it at cleanup, return its value."""
    value = type(manager).__enter__(manager)
    case.addCleanup(type(manager).__exit__, manager, None, None, None)
    return value


if not hasattr(unittest.TestCase, "enterContext"):  # Python 3.10
    unittest.TestCase.enterContext = enter_context

REPO = Path(__file__).resolve().parents[2]
TESTS = REPO / "tests"
FIXTURES = TESTS / "fixtures"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

SLOW = os.environ.get("BRIDGE_TESTS_SLOW") == "1"

# A shell inside a running Bridge or task runner carries its settings (card transport,
# data home, required mount ...). Tests never inherit them. ``discover`` imports this
# package before any test module, so this runs before covey reads them.
# The extension switches stay: a run with LARK_BRIDGE_EXTENSIONS='' checks the core without extensions.
_KEPT = {"LARK_BRIDGE_EXTENSIONS", "LARK_BRIDGE_EXTENSION_PATH", "COVEY_EXTENSIONS", "COVEY_EXTENSION_PATH"}
for _name in [name for name in os.environ if (name.startswith("COVEY_") or name.startswith("LARK_") and "BRIDGE" in name)
              and name not in _KEPT]:
    del os.environ[_name]
# Nor do they reach Feishu: a Bridge's startup would try a direct connection and add the host to this
# process's no_proxy (feishu/sdk.py lark_cli_direct). The tests of direct turn it on themselves.
os.environ["COVEY_FEISHU_DIRECT"] = "0"
os.environ["COVEY_AVATARS"] = "0"  # No test uploads an avatar to Feishu (covey/feishu/avatars.py); the tests of avatars switch it on.
# Isolate git subprocesses in tests from host user ~/.gitconfig (corporate commit hooks, init.templatedir, trace2).
if "GIT_CONFIG_NOSYSTEM" not in os.environ:
    os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
if "GIT_CONFIG_GLOBAL" not in os.environ:
    os.environ["GIT_CONFIG_GLOBAL"] = os.devnull

# The enabled extensions' own tests: their tests/support/ files join this package (``from support.x import ...``), and
# their tests/ directories are where scripts/test_map.py finds their test modules.
from covey.core import extensions as _extensions  # noqa: E402

EXTENSION_TESTS = [d / "tests" for d in _extensions.package_dirs() if (d / "tests").is_dir()]
__path__.extend(str(d / "support") for d in EXTENSION_TESTS if (d / "support").is_dir())
sys.path.extend(str(d) for d in EXTENSION_TESTS)
if _extensions.enabled():
    _extensions.prepare_path(_extensions.search_path())  # Test modules import the extension before any Bridge module loads it.

# Every form status change the tests make is one FORM_TRANSITIONS lists (support/form_transitions.py).
from . import form_transitions  # noqa: E402

form_transitions.install()

# A record's journal note is appended on a thread of its own (covey/core/store.py note_change): a test's temporary directory
# removed meanwhile got its journal made again and would not go (Directory not empty). A removal waits for the notes first.
import atexit as _atexit  # noqa: E402
import itertools as _itertools  # noqa: E402
import shutil as _shutil  # noqa: E402
from covey.core import store as _store  # noqa: E402

_RMTREE, _FLUSH_NOTES = _shutil.rmtree, getattr(_store, "flush_notes", None)  # None: a release before it (prove --base).
_TRASH_SEQ = _itertools.count(1)
_TRASH_DIRS: dict[str, Path] = {}
_EXEC_CACHE_LOCK = threading.Lock()
_EXEC_CACHE_DIRS: dict[str, Path] = {}
_EXEC_CACHE_FILES: dict[tuple[str, str], Path] = {}


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _sweep_stale_exec_dirs(parent: Path) -> None:
    """Best-effort cleanup of cv-exec-<pid>-* left behind by SIGKILLed workers."""
    try:
        entries = list(parent.iterdir())
    except OSError:
        return
    me = os.getpid()
    for entry in entries:
        name = entry.name
        if not name.startswith("cv-exec-") or not entry.is_dir():
            continue
        parts = name.split("-", 3)
        if len(parts) < 4 or not parts[2].isdigit():
            continue
        pid = int(parts[2])
        if pid == me or _pid_alive(pid):
            continue
        _RMTREE(entry, ignore_errors=True)


def _drain_trash() -> None:
    roots = list(_TRASH_DIRS.values())
    _TRASH_DIRS.clear()
    for root in roots:
        # test_map's parent runner removes the entire cv-tm-* / test_map-jobs-* tree at exit;
        # skipping redundant per-file rmtree here keeps persistent worker shutdown instant.
        text = str(root)
        if "/cv-tm-" in text or "/test_map-jobs-" in text:
            continue
        if root.exists():
            _RMTREE(root, ignore_errors=True)
    with _EXEC_CACHE_LOCK:
        exec_roots = list(_EXEC_CACHE_DIRS.values())
        _EXEC_CACHE_DIRS.clear()
        _EXEC_CACHE_FILES.clear()
    for root in exec_roots:
        if root.exists():
            _RMTREE(root, ignore_errors=True)


_atexit.register(_drain_trash)


def _before_fork() -> None:
    _EXEC_CACHE_LOCK.acquire()


def _after_fork_parent() -> None:
    _EXEC_CACHE_LOCK.release()


def _reset_trash_in_child() -> None:
    global _TRASH_SEQ, _EXEC_CACHE_LOCK
    _EXEC_CACHE_LOCK = threading.Lock()
    _TRASH_DIRS.clear()
    _TRASH_SEQ = _itertools.count(1)
    _EXEC_CACHE_DIRS.clear()
    _EXEC_CACHE_FILES.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(
        before=_before_fork,
        after_in_parent=_after_fork_parent,
        after_in_child=_reset_trash_in_child,
    )


def _rmtree_after_the_notes(path, ignore_errors=False, onerror=None, *, onexc=None, dir_fd=None):
    if _FLUSH_NOTES is not None:
        _FLUSH_NOTES()
    # Defer TemporaryDirectory removal on macOS via O(1) rename into a per-process trash folder drained in parallel
    # at exit: path disappears immediately for the test while avoiding synchronous per-file APFS/EDR unlink stalls.
    if sys.platform == "darwin" and onerror is None and onexc is None and dir_fd is None:
        try:
            target = Path(os.fsdecode(path))
            tmp_root = Path(tempfile.gettempdir())
            parent = target.parent
            if (
                (parent == tmp_root or parent.resolve() == tmp_root.resolve())
                and target.is_dir()
                and not target.is_symlink()
            ):
                key = str(parent)
                trash = _TRASH_DIRS.get(key)
                if trash is None or not trash.is_dir():
                    trash = parent / f".cv-trash-{os.getpid()}"
                    trash.mkdir(exist_ok=True)
                    _TRASH_DIRS[key] = trash
                if target != trash:
                    os.rename(target, trash / str(next(_TRASH_SEQ)))
                    return
        except (OSError, TypeError):
            pass
    kwargs = {"ignore_errors": ignore_errors}
    if onerror is not None:
        kwargs["onerror"] = onerror
    if onexc is not None:
        kwargs["onexc"] = onexc
    if dir_fd is not None:
        kwargs["dir_fd"] = dir_fd
    return _RMTREE(path, **kwargs)


_shutil.rmtree = _rmtree_after_the_notes


# Prevent unit tests on developer hosts with a real ``lark-cli`` installed on PATH from accidentally spawning it
# and sending real Feishu RPCs (e.g. via topic_links._read_message). Tests that mock subprocess.run, pass a fake
# runner, or prepend a fake lark-cli inside a temporary directory on PATH are unaffected.
import subprocess as _subprocess  # noqa: E402
from covey.feishu import transport as _feishu_transport  # noqa: E402

_ORIG_SUBPROCESS_RUN = _subprocess.run
_ORIG_RUN_CLI = _feishu_transport.run_cli
_ORIG_TRANSPORT_CALL = _feishu_transport._call


def _is_temp_cli(binary: str) -> bool:
    real = os.path.realpath(binary)
    tmp_real = os.path.realpath(tempfile.gettempdir())
    for root in (tmp_real, "/tmp", "/private/tmp", "/var/folders", "/private/var/folders", "/dev/shm"):
        if real.startswith(root + os.sep):
            return True
    return False


def _host_lark_cli_blocked(argv, runner, env=None) -> bool:
    effective = runner if runner is not None else _feishu_transport.subprocess.run
    if effective is _ORIG_SUBPROCESS_RUN and argv and str(argv[0]) == "lark-cli":
        which = _shutil.which("lark-cli", path=(env or os.environ).get("PATH"))
        return which is None or not _is_temp_cli(which)
    return False


def _missing_lark_cli(*_args, **_kwargs):
    raise FileNotFoundError(2, "No such file or directory: 'lark-cli'")


def _guarded_run_cli(argv, *, runner=None, **kwargs):
    if _host_lark_cli_blocked(argv, runner, kwargs.get("env")):
        raise FileNotFoundError(2, "No such file or directory: 'lark-cli'")
    return _ORIG_RUN_CLI(argv, runner=runner, **kwargs)


def _guarded_transport_call(argv, *, timeout, log, uuid, retry_safe, runner, clock):
    if _host_lark_cli_blocked(argv, runner):
        runner = _missing_lark_cli
    return _ORIG_TRANSPORT_CALL(argv, timeout=timeout, log=log, uuid=uuid, retry_safe=retry_safe,
                                runner=runner, clock=clock)


_feishu_transport.run_cli = _guarded_run_cli
_feishu_transport._call = _guarded_transport_call


# The gateway the tests run on is this stand-in, configured the way a deployment would in harnesses.json
# (core/gateways.py). An enabled extension's own gateways are left out of the tests' view, so the core's tests
# run the same with or without an extension.
ACME_TEST_GATEWAY = {
    "display": "Acme", "prefix": "acme/", "base_url": "https://gateway.example.com",
    "base_url_env": "ACME_BASE_URL", "key_env": "ACME_API_KEY", "key_file_env": "ACME_API_KEY_FILE",
    "key_file": "harness-bridge/acme-api-key", "headers": {"x-source": "bridge-tests"},
    "header_envs": {"x-source": "ACME_SOURCE"}, "quota_pattern": r"quota exceeded|daily limits? exceeded",
    "busy_hint": "一直如此时到 Acme 个人仪表盘看一下当日额度", "access": "Acme 个人密钥"}


def ensure_acme_gateway() -> None:
    """Add the test gateway and keep it through the Bridge's own ``gateways.configure`` (app/unified.py reads
    harnesses.json's gateways, none in the tests); the enabled extensions' gateways are not merged in."""
    from dataclasses import replace
    from covey.core import gateways
    if getattr(gateways.configure, "keeps_acme", False):
        return
    original = gateways.configure
    gateways.manifests = lambda: tuple(replace(e, gateways={}) for e in _extensions.manifests())

    def configure(rows):
        original({"acme": ACME_TEST_GATEWAY, **(rows or {})} if rows is None or isinstance(rows, dict) else rows)
    configure.keeps_acme = True
    gateways.configure = configure
    configure(None)


def acme():
    """The test gateway named acme (core/gateways.py)."""
    from covey.core import gateways
    ensure_acme_gateway()
    return gateways.named("acme")


def extension_enabled(package: str = "covey_internal") -> bool:
    return package in [extension.package for extension in _extensions.manifests()]


def requires_extension(package: str = "covey_internal"):
    """Mark a test that needs the company extension: it is skipped when that extension is not enabled
    (``LARK_BRIDGE_EXTENSIONS=''`` runs the core without it)."""
    return unittest.skipUnless(extension_enabled(package), f"needs the {package} extension (LARK_BRIDGE_EXTENSIONS)")


def require_extension(package: str = "covey_internal") -> None:
    """For a test module that imports the extension at the top: skips the whole module when it is not enabled."""
    if not extension_enabled(package):
        raise unittest.SkipTest(f"needs the {package} extension (LARK_BRIDGE_EXTENSIONS)")


def slow(reason: str):
    """Mark a test that starts real processes or waits on the real clock.

    It runs only with ``BRIDGE_TESTS_SLOW=1``. Use it only where a default-tier
    test already proves the same invariant without the real boundary.
    """
    return unittest.skipUnless(SLOW, "slow tier, set BRIDGE_TESTS_SLOW=1: " + reason)


def exec_tempdir() -> tempfile.TemporaryDirectory:
    """A temporary directory whose files may be executed directly.

    ``scripts/test_map.py`` puts test temp files on /dev/shm, which is mounted noexec, and
    names the previous temp dir in ``BRIDGE_TEST_EXEC_TMPDIR``. Tests that copy scripts or
    write fake CLIs and run them directly take their directory from here.
    """
    return tempfile.TemporaryDirectory(dir=os.environ.get("BRIDGE_TEST_EXEC_TMPDIR") or None)


def cached_exec_script(name: str, content: str) -> Path:
    """Write an immutable executable script once per worker process and reuse its vnode across tests.

    Avoids repeatedly creating fresh chmod-0755 scripts inside per-test temp directories (each new
    inode triggers a fresh macOS Endpoint Security / Defender AUTH_EXEC scan).
    """
    base_key = os.environ.get("BRIDGE_TEST_EXEC_TMPDIR") or ""
    digest = hashlib.sha256(f"{name}\0{content}".encode("utf-8")).hexdigest()[:16]
    cache_key = (base_key, digest)
    with _EXEC_CACHE_LOCK:
        cached = _EXEC_CACHE_FILES.get(cache_key)
        if cached is not None and cached.is_file():
            return cached
        folder = _EXEC_CACHE_DIRS.get(base_key)
        if folder is None or not folder.is_dir():
            parent = Path(base_key) if base_key else Path(tempfile.gettempdir())
            _sweep_stale_exec_dirs(parent)
            folder = Path(tempfile.mkdtemp(prefix=f"cv-exec-{os.getpid()}-", dir=base_key or None))
            _EXEC_CACHE_DIRS[base_key] = folder
        safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name)
        target = folder / f"{digest}-{safe}"
        if not target.is_file():
            tmp = folder / f".{digest}-{os.getpid()}-{threading.get_ident()}.tmp"
            tmp.write_text(content, encoding="utf-8")
            tmp.chmod(0o755)
            os.replace(tmp, target)
        _EXEC_CACHE_FILES[cache_key] = target
        return target


def make_context(root: Path, profile: str | None = "unit", **overrides):
    """A BridgeContext whose state, history and sessions all live under ``root``."""
    from covey.core.harness import BridgeContext

    fields = dict(
        profile=profile,
        workspace_name="ws",
        default_workdir=root,
        workdir=root,
        state_dir=root / "state",
        history_path=root / "history.jsonl",
        session_path=root / "session",
        sessions_dir=root / "sessions",
        model="m",
        effort="max",
        timeout=0,
        backend_cmd=["backend"],
        skip_permissions=True,
    )
    fields.update(overrides)
    return BridgeContext(**fields)


def make_job(**fields):
    """A BridgeReplyJob with placeholder identity; any field, declared state included, can be given."""
    from covey.core.jobs import BridgeReplyJob

    init = {f.name for f in dataclasses.fields(BridgeReplyJob) if f.init}
    base = dict(job_id=1, user_text="task", chat_id="oc_chat", message_id="om_test", timeout=0)
    base.update({k: v for k, v in fields.items() if k in init})
    job = BridgeReplyJob(**base)
    for name, value in fields.items():
        if name not in init:
            setattr(job, name, value)
    return job


def quiet(app, logs: list | None = None) -> list:
    """Collect the Bridge log lines of ``app`` (anything holding its Runtime) in a list
    instead of printing them; every Harness of a Bridge shares that one Runtime."""
    logs = [] if logs is None else logs
    app.runtime.log_sink = logs.append
    return logs


ensure_acme_gateway()  # Before any test reads the gateways (core/gateways.py).
