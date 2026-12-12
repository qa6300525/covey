"""Shared test support: fixtures, fakes and the slow tier.

Nothing here is named ``test_*.py``, so ``discover`` never collects it. Test
modules import from here and never from each other.
"""
from __future__ import annotations

import dataclasses
import os
import sys
import tempfile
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
# The machine's data root as the shell had it, for the real-model smoke alone: it reads the machine's plugin gateways from
# there, read-only (tests/test_harness_smoke.py plugin_view); the 常驻浏览器's live test finds Playwright's interpreter there
# (tests/test_browser_live.py). No other test reads it.
INHERITED_DATA_HOME = os.environ.get("COVEY_DATA_HOME", "")
for _name in [name for name in os.environ
              if ((name.startswith("COVEY_") or name.startswith("LARK_") and "BRIDGE" in name)
                  and name not in _KEPT) or name.startswith("AGY_LLM_GATEWAY_")]:
    del os.environ[_name]
# Nor do they reach Feishu: a Bridge's startup would try a direct connection and add the host to this
# process's no_proxy (feishu/sdk.py lark_cli_direct). The tests of direct turn it on themselves.
os.environ["COVEY_FEISHU_DIRECT"] = "0"


def without_covey_shims(path: str) -> str:
    """``path`` without the directories of a Harness's shims (core/home.py ensure_shim: ``<数据根>/bin`` first on its PATH,
    with git, rg, find … as shell scripts). Each of a run's thousands of git calls started one more process from there, on
    the data root's disk, a network one on some machines: while it was slow a 20 s module took 90 to 470 s and others ran
    into test_map.py's 600 s. Tests run the system's tools, as CI does; a test of the shims writes its own."""
    from covey.core.home import GIT_SHIM, GIT_SHIM_MARK, SEARCH_SHIMS, SHIM_MARK

    def shims(entry):
        for name, mark in ((GIT_SHIM, GIT_SHIM_MARK), (SEARCH_SHIMS[0], SHIM_MARK)):
            try:
                with open(os.path.join(entry, name), encoding="utf-8", errors="replace") as handle:
                    if mark in handle.read(400):
                        return True
            except OSError:
                pass
        return False

    return os.pathsep.join(entry for entry in path.split(os.pathsep) if not (entry and shims(entry)))


os.environ["PATH"] = without_covey_shims(os.environ.get("PATH", ""))
# No test uploads an avatar to Feishu (covey/feishu/avatars.py); the tests of avatars restore AVATAR_IMAGE_KEY.
from covey.feishu import avatars as _avatars  # noqa: E402

AVATAR_IMAGE_KEY = _avatars.image_key
_avatars.image_key = lambda *a, **k: ""
# A record's journal note is appended on a thread of its own (covey/core/store.py note_change): a test's temporary directory
# removed meanwhile got its journal made again and would not go (Directory not empty). A removal waits for the notes first.
import shutil as _shutil  # noqa: E402
from covey.core import store as _store  # noqa: E402

_RMTREE, _FLUSH_NOTES = _shutil.rmtree, getattr(_store, "flush_notes", None)  # None: a release before it (prove --base).


def _rmtree_after_the_notes(*args, **kwargs):
    if _FLUSH_NOTES is not None:
        _FLUSH_NOTES()
    return _RMTREE(*args, **kwargs)


_shutil.rmtree = _rmtree_after_the_notes
# The switches on unset (core/switches.py DEFAULTS, T813) are off here, as they were unset before: a test of a feature
# switches it on itself, and tests/test_switches.py checks what each holds unset in an environment without them. A test
# that clears the COVEY_ names puts these back (``UNSET_OFF``). The butler (COVEY_BUTLER, on unless 0) too: the tests were
# written with it off unset (the private chat mode it once had, 私聊顶层的消息, read so); a test of it switches it on
# (support/butler.py switch_on). So is COVEY_GROUP_CONTEXT, which reads the group's chat from Feishu (tests/test_group_context.py).
UNSET_OFF = {"COVEY_BUTLER": "0", "COVEY_GROUP_CONTEXT": "0", "COVEY_PROJECT_TIDY": "off", "COVEY_PROJECT_UPGRADE": "off",
             **{name: "0" for name in ("COVEY_PROJECTS", "COVEY_PROJECT_AUTOWAKE", "COVEY_PROJECT_ASK", "COVEY_PROJECT_MEMORY",
                                       "COVEY_PROJECT_TRIAGE", "COVEY_TOPIC_FIRST", "COVEY_REVISIT", "COVEY_SCHEDULES",
                                       "COVEY_MEMORY", "COVEY_MEMORY_LEARN", "COVEY_KNOWLEDGE",
                                       "COVEY_PINNED_OVERVIEW", "COVEY_PINNED_TOPICS", "COVEY_DISPATCH_CARD",
                                       "COVEY_BUTLER_TRACKS", "COVEY_BUTLER_RULES", "COVEY_WORKSPACE_GISTS",
                                       "COVEY_COLLAB", "COVEY_DEVICES")}}
os.environ.update(UNSET_OFF)

# Old import paths of the modules moved into app/'s subpackages (covey/app/old_paths.py), as the Bridge and the task
# runner have them: before any extension's test module or code imports one.
from covey.app import old_paths as _old_paths  # noqa: E402

_old_paths.install()

# The enabled extensions' own tests: their tests/support/ files join this package (``from support.x import ...``), and
# their tests/ directories are where scripts/test_map.py finds their test modules.
from covey.core import extensions as _extensions  # noqa: E402

EXTENSION_TESTS = [d / "tests" for d in _extensions.package_dirs() if (d / "tests").is_dir()]
_plugin_test_bases = [_extensions.ROOT]
for _ext_dir in _extensions.search_path():
    _ext_path = Path(_ext_dir).resolve()
    _plugin_test_bases.append(_ext_path)
    if _ext_path.name == _extensions.DEFAULT_DIR:
        _plugin_test_bases.append(_ext_path.parent)
_seen_ext_tests = {d.resolve() for d in EXTENSION_TESTS}
for _base in _plugin_test_bases:
    _plugins_root = _base / "plugins"
    if not _plugins_root.is_dir():
        continue
    for _child in sorted(_plugins_root.iterdir()):
        _tests_dir = _child / "tests"
        if _tests_dir.is_dir() and _tests_dir.resolve() not in _seen_ext_tests:
            _seen_ext_tests.add(_tests_dir.resolve())
            EXTENSION_TESTS.append(_tests_dir)
__path__.extend(str(d / "support") for d in EXTENSION_TESTS if (d / "support").is_dir())
sys.path.extend(str(d) for d in EXTENSION_TESTS)
if _extensions.enabled():
    _extensions.prepare_path(_extensions.search_path())  # Test modules import the extension before any Bridge module loads it.

# Every form status change the tests make is one FORM_TRANSITIONS lists (support/form_transitions.py).
from . import form_transitions  # noqa: E402

form_transitions.install()

# Nothing changes a record a readonly query of the store handed out: the Bridge shares it between threads
# (support/readonly_records.py).
from . import readonly_records  # noqa: E402

readonly_records.install()


# The gateway the tests run on is this stand-in, configured the way a deployment would in harnesses.json
# (core/gateways.py). An enabled extension's own gateways are left out of the tests' view, so the core's tests
# run the same with or without an extension.
ACME_TEST_GATEWAY = {
    "display": "Acme", "prefix": "acme/", "base_url": "https://gateway.example.com",
    "base_url_env": "ACME_BASE_URL", "key_env": "ACME_API_KEY", "key_file_env": "ACME_API_KEY_FILE",
    "key_file": "harness-bridge/acme-api-key", "headers": {"x-source": "bridge-tests"},
    "header_envs": {"x-source": "ACME_SOURCE"}, "harnesses": ["codex", "dsh"],
    "quota_pattern": r"quota exceeded|daily limits? exceeded",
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


def extension_enabled(package: str) -> bool:
    return package in [extension.package for extension in _extensions.manifests()]


def requires_extension(package: str):
    """Mark an extension's own test (in that extension's tests): it is skipped when ``package`` is not enabled
    (``COVEY_EXTENSIONS=''`` runs the core without it). The core's tests name no extension: see ``requires_hook``."""
    return unittest.skipUnless(extension_enabled(package), f"needs the {package} extension (COVEY_EXTENSIONS)")


def require_extension(package: str) -> None:
    """For an extension's test module that imports it at the top: skips the whole module when it is not enabled."""
    if not extension_enabled(package):
        raise unittest.SkipTest(f"needs the {package} extension (COVEY_EXTENSIONS)")


def hook_provided(name: str) -> bool:
    """Whether an enabled extension provides hook ``name`` (core/extensions.py HOOK_NAMES), read from the manifests."""
    return any(name in extension.hooks for extension in _extensions.manifests())


def requires_hook(name: str):
    """Mark a core test that runs through an extension's hook (代答 through ``proxy_sender``): skipped without one."""
    return unittest.skipUnless(hook_provided(name), f"needs an extension that provides the {name} hook")


def require_hook(name: str) -> None:
    """For a core test module that runs through an extension's hook: skips the whole module without one."""
    if not hook_provided(name):
        raise unittest.SkipTest(f"needs an extension that provides the {name} hook")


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
