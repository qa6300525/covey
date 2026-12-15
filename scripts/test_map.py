#!/usr/bin/env python3
"""Run the tests a change can affect, from a recorded map of what each test module runs.

    python3 -B scripts/test_map.py run --why TEXT [PATH ...]    # the uncommitted change, or PATHs
    python3 -B scripts/test_map.py run --why TEXT --diff REV    # everything that differs from REV
    python3 -B scripts/test_map.py run --why TEXT --full        # the whole default tier
    python3 -B scripts/test_map.py build [tests/test_x.py ...]  # everything incl. the slow tier, rewrites the map
    python3 -B scripts/test_map.py select [--diff REV] [PATH ...]  # only print the unittest command
    python3 -B scripts/test_map.py flaky                         # the tests the ledger's runs failed, how often
    python3 -B scripts/test_map.py prove --base REV [TEST ...]   # do the tests new since REV fail on REV's code?
    python3 -B scripts/test_map.py patches MODULE                # the tests that patch MODULE's names by its path

``run`` runs test modules across a pool of persistent worker processes (``worker``) and isolated child processes
(``child`` for process/signal-sensitive modules, ``--isolated``, or ``build`` coverage recording), ``--jobs`` at
a time (default JOBS, from the host CPU quota; 1 still works), the slowest of the last run first (TIMES next to
the ledger: each module's wall time). A module slower than SHARD_SECONDS last time runs as shards, one unit each.
Each worker/child holds one of the machine's test slots (scripts/test_host.py), watches a parent-liveness pipe so
it self-terminates if the parent dies, and on Linux tmpfs keeps compiled files in the checkout's cache. The parent
merges results into one, prints failures and errors as unittest does, and counts a module that crashes, cannot
start or exceeds MODULE_TIMEOUT as an error naming the test it was in. A timeout, Ctrl-C or SIGTERM kills the
children's process groups and reaps detached descendants marked with TEST_MAP_RUN/TEST_MAP_SCOPE. When at most
RETRY modules fail, they are retried once in isolated ``child`` processes to rule out worker-pool state bleed.

``build`` has each isolated child record the functions its tests ran (file and qualified name, ``sys.monitoring``,
Python 3.12+; the module loads before recording starts; Python processes they start report theirs through
CHILD_HOOK) and the non-Python files they opened. The map is tests/test_map.json. Without paths, build first
checks whether the map is stale (other test modules, test ids or covey/bin files than it recorded, or an older
format) and stops when it is current.

``select`` and ``run`` map a change to test modules. For a diff (default: uncommitted and untracked changes;
``--diff REV``, or ``A..B`` between two commits) each changed line counts in the innermost function around it
(decorators included), on the side of the diff it is on. ``guards()`` selects whole-tree guards (test_structure,
test_glossary, test_test_map, named_readers) only when the branch/diff touches what they read.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
try:
    import fcntl
except ImportError:
    fcntl = None
import hashlib
import importlib
import inspect
import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from typing import NamedTuple

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from covey.core import extensions  # noqa: E402 - standard library only

if str(REPO / "scripts") not in sys.path:
    sys.path.append(str(REPO / "scripts"))
import test_host  # noqa: E402 - standard library only

TESTS = REPO / "tests"
MAP = TESTS / "test_map.json"
VERSION = 2
FULL = "python3 -B -m unittest discover -s tests"
DIRS = ("covey", "bin", "tests", "scripts", "extensions")  # What the tests read (the map shows nothing else).
# What test_structure's DocReferenceTest also reads (a Markdown change takes it, see guards): a doc edit must not pass as tested.
DOCS = ("AGENTS.md", "README.md", "docs", "integrations", "skills")
PYTHON = ("covey", "bin", "tests", "extensions")  # What the import scan reads.
DOTTED = re.compile(r"[A-Za-z_][\w.]*")  # A string that may name a module attribute (mock.patch targets).
# Calls and attributes that read every field of an object: asdict(job), dataclasses.fields(job), row._fields.
LISTS_FIELDS = frozenset({"fields", "asdict", "astuple", "vars", "_asdict", "_fields", "__dict__"})
SCAN_CACHE = "test-map-scan.json"  # Next to the ledger: each file's import scan, see scan().
SUITE_CACHE = "test-map-suite.json"  # Next to the ledger (or per-user temp): cached test ids per content hash.
STRUCTURE, GLOSSARY = "test_structure", "test_glossary"
ALWAYS = (STRUCTURE,)  # Fallback when no branch base is available to evaluate guards().
# Paths test_structure reads as a whole or names in its tables, besides every Markdown file and any file added or removed
# under DIRS; a file tests/test_structure.py names (its registries) counts too.
STRUCTURE_PATHS = re.compile(
    r"^bin/|(?:^|/)__init__\.py$|^covey/core/(?:paths|roster|harness|providers|gateways|butler_tool_specs|extensions)\.py$"
    r"|^covey/app/(?:\w+/)?(?:card_actions|app|unified|assist|track_judge|prompts|project_lead|project_loop|old_paths)\.py$"
    r"|^covey/app/project/(?:tidy_\w+|project_tidy)\.py$"
    r"|^scripts/(?:code_map|concepts|test_host)\.py$"
    r"|^tests/golden/(?:concepts|midstates|state_writes)\.json$|^tests/(?:test_matrix|test_structure)\.py$"
    r"|^tests/support/source_cache\.py$")
# Added or removed Python lines test_structure checks across the package.
STRUCTURE_LINES = re.compile(
    r"^\s*(?:import|from)\s|environ|getenv|env_flag|\bcenv\b|add_argument\(|\benv\.get\("
    r"|\"kind\"\s*:\s*\"bridge_|[\"']tag[\"']\s*:|questions\._[a-z]|sequence\s*\+=|read_object|memstore|principles\.|memory_gate"
    r"|Proven|submit_answer|submit_question_feedback|turn_source|patch_card|put_card|track_judge|ask_once|standby"
    r"|claude_once|\"(?:sending|creating|running|submitting|uncertain)\"|[0-9a-f]{8}-[0-9a-f]{4}|\b[RDN][0-9][0-9A-Z]{2,6}\b"
    r"|^[A-Z_][A-Z0-9_]*\s*[:=]|\b(?:[rRbBuU]?[fF]|[fF][rRbBuU]?)\"[^\"\n]*\{[^}\n]*\"|\b(?:[rRbBuU]?[fF]|[fF][rRbBuU]?)'[^'\n]*\{[^}\n]*'")
UNREAD = ("tests/test_map.json",)  # Changes that no test reads.
# The build machinery runs inside every module, so the map leaves this script out; its tests are:
SELF, SELF_TESTS = "scripts/test_map.py", "test_test_map"
SYSTEM_TEMP_ROOTS = (Path("/tmp"), Path("/var/tmp"), Path("/dev/shm"))
FORBIDDEN = (Path.home(), *SYSTEM_TEMP_ROOTS)  # Never the ledger's place.
FAILED = 20  # Test ids a ledger line names at most, see failed_ids().
SHM = Path("/dev/shm")  # Default base for test temp files, see test_temp().
# Loaded by child Python processes during build (it is first on their PYTHONPATH).
CHILD_HOOK = """\
import atexit, importlib.util, os, sys
_here = os.path.realpath(os.path.dirname(__file__))
for _p in list(sys.path):
    _cand = os.path.join(_p, "sitecustomize.py")
    if os.path.realpath(_p) != _here and os.path.isfile(_cand):
        _spec = importlib.util.spec_from_file_location("_orig_sitecustomize", _cand)
        if _spec and _spec.loader:
            _spec.loader.exec_module(importlib.util.module_from_spec(_spec))
        break
out = os.environ.get("TEST_MAP_CHILD")
if out and hasattr(sys, "monitoring"):
    mon, ran = sys.monitoring, set()
    def started(code, _offset):
        if code.co_flags & 2:  # CO_NEWLOCALS: a function, not module or class-body code
            ran.add(code.co_filename + "\\t" + code.co_qualname)
        return mon.DISABLE
    try:
        mon.use_tool_id(mon.COVERAGE_ID, "test_map")
    except ValueError:
        pass
    else:
        mon.register_callback(mon.COVERAGE_ID, mon.events.PY_START, started)
        mon.set_events(mon.COVERAGE_ID, mon.events.PY_START)
        def report():
            lines = sorted(ran)  # A copy: the genexpr below is a new code object and adds itself to ran.
            with open(os.path.join(out, str(os.getpid())), "a") as f:
                f.write("".join(line + "\\n" for line in lines))
        atexit.register(report)
"""
# prove's child, in the copied tests/: python3 -c PROVE_CHILD MODULE OUT QUALNAME...; writes OUT (JSON).
PROVE_CHILD = """\
import importlib, json, sys, traceback, unittest
module, out, wanted = sys.argv[1], sys.argv[2], set(sys.argv[3:])
report = {"tests": {}, "skipped": {}, "fixtures": [], "missing": sorted(wanted)}
try:
    import support  # Scrubs a running Bridge's environment before covey loads.
    loaded = unittest.defaultTestLoader.loadTestsFromModule(importlib.import_module(module))
except BaseException:
    report["import"] = traceback.format_exc()
else:
    def flat(suite):
        for test in suite:
            yield from flat(test) if isinstance(test, unittest.TestSuite) else (test,)
    def owner(test):
        name = getattr(test, "_testMethodName", "")
        cls = next((cls for cls in type(test).__mro__ if name in vars(cls)), None)
        return f"{cls.__qualname__}.{name}" if cls and cls.__module__ == module else None
    picked = [test for test in flat(loaded) if owner(test) in wanted]
    report["missing"] = sorted(wanted - {owner(test) for test in picked})
    class Result(unittest.TestResult):
        def startTest(self, test):
            super().startTest(test)
            report["tests"].setdefault(test.id(), None)
    result = Result()
    unittest.TestSuite(picked).run(result)
    for test, text in result.failures + result.errors:
        name = getattr(test, "test_case", test).id()
        if name in report["tests"]:
            report["tests"][name] = report["tests"][name] or text
        else:
            report["fixtures"].append([str(test), text])
    report["skipped"] = {test.id(): reason for test, reason in result.skipped}
    report["picked"] = [test.id() for test in picked]
with open(out, "w") as f:
    json.dump(report, f)
"""
PROVE_TIMEOUT = 900  # Seconds per test module.
MAX_MOD_TMPDIR_LEN = 40  # Keep per-module TMPDIR short so AF_UNIX (104B on macOS) and card paths never truncate.
MAX_SHM_TMPDIR_LEN = 56  # Linux /dev/shm tmpfs tolerates 10-digit UIDs without losing tmpfs speed.
SHARD_SECONDS, MAX_SHARDS = 25, 6
# Modules whose cold-start/AST-scan fixture cost dominates: sharding multiplies redundant work across processes.
NO_SHARD_MODULES = frozenset({"test_structure", "test_upgrade_script"})
# Cold-start duration hints (seconds) for known heavy modules so even a first run without test-map-times.json
# shards and schedules slowest-first. Overridden by measured timings in test-map-times.json once recorded.
DEFAULT_SECONDS = {
    "test_device_process": 120,
    "test_device_shim": 75,
    "test_agy": 75,
    "test_device_gates": 60,
    "test_tooling_scripts": 55,
    "test_project_upgrade": 55,
    "test_device_offline": 50,
    "test_web_sync": 50,
    "test_devices": 46,
    "test_detached_runs": 42,
    "test_test_map": 38,
    "test_launch": 38,
    "test_harness_switch": 35,
    "test_butler": 34,
    "test_project_tidy": 34,
    "test_collab_flow": 31,
    "test_questions": 31,
    "test_device_browse": 28,
    "test_health": 30,
    "test_structure": 22,
    "test_upgrade_script": 25,
    "test_agy_accounts": 20,
    "test_claude": 15,
    "test_installer": 15,
    "test_service": 15,
    "test_track_standby": 20,
    "test_auto_retry": 18,
}
MODULE_TIMEOUT = 600  # Seconds per test module in run and build.
RETRY = 4  # Retry up to this many failing modules once (always isolated) to eliminate flakiness / worker bleed.
TIMES = "test-map-times.json"  # Next to the ledger: each module's last seconds, longest started first.
LIST_KINDS = ("failures", "errors", "skipped", "expectedFailures", "unexpectedSuccesses")  # unittest.TestResult's.
TEST_RUN_ENV = "TEST_MAP_RUN"  # Unique token per run_modules/prove invocation; catches detached (setsid) strays.
TEST_SCOPE_ENV = "TEST_MAP_SCOPE"  # Per-module token for immediate reaping on module timeout/crash.
HEAVY_RUN_MODULES = 30  # Retained for HeavyLockTest / opt-in serialization via TEST_MAP_LOCK.
LOCK_ENV = "TEST_MAP_LOCK"  # Opt-in heavy-run lock path (or "none" to bypass).
PARENT_GUARD_ENV = "TEST_MAP_PARENT_FD"  # Inherited read-end pipe fd: EOF means parent died -> killpg(self).
# Modules that mutate process-global state (signals, fds, imports, locks, subprocess/daemon groups, sys.modules)
# always run in their own isolated ``child`` process rather than the persistent worker pool.
ISOLATED_MODULES = frozenset({
    "test_test_map",
    "test_structure",
    "test_extensions",
    "test_installer",
    "test_health",
    "test_memguard",
    "test_memguard_supervisor",
    "test_service",
    "test_runtime_locks",
    "test_task_processes",
    "test_detached_runs",
    "test_procfs",
    "test_device_process",
    "test_device_shim",
    "test_tooling_scripts",
    "test_upgrade_script",
    "test_web_service",
    "test_sqlite_orjson",
    "test_form_transitions",
    "test_privacy_check",
    "test_review_preflight",
})
# Coverage frames emitted by test-harness cleanup/instrumentation wrappers rather than real domain coupling.
# Excluding these prevents ~90-99% false full-suite fanout when editing store.py or form_transitions.py.
HARNESS_NOISE_FRAMES = frozenset({
    ("tests/support/__init__.py", "_rmtree_after_the_notes"),
    ("covey/core/store.py", "flush_notes"),
    ("covey/core/store.py", "_Notes.flush"),
    ("tests/support/form_transitions.py", "install"),
    ("tests/support/form_transitions.py", "install.<locals>.checked_suite_run"),
    ("tests/support/form_transitions.py", "install.<locals>.checked_run"),
    ("tests/support/form_transitions.py", "install.<locals>.note_change"),
    ("tests/support/form_transitions.py", "install.<locals>.write_private_text"),
    ("tests/support/form_transitions.py", "check"),
    ("tests/support/form_transitions.py", "run"),
    ("tests/support/form_transitions.py", "write_private_text"),
    ("tests/support/form_transitions.py", "form_kind"),
    ("tests/support/form_transitions.py", "note_change"),
})
# Branch bases checked (nearest merge-base to HEAD wins) for guards().
BRANCH_BASES = ("origin/cmy/main", "cmy/main", "origin/main", "main")
# Dynamic test module markers: modules whose test IDs cannot be cached purely by file content + support hash.
DYNAMIC_SUITE_MARKERS = re.compile(
    r"\bload_tests\b|\brequire_(?:extension|hook)\(|\bsetattr\s*\(|def\s+_\w+\s*\(.*TestCase|for\s+.*\s+in\s+.*glob\(")
DYNAMIC_SUITE_MODULES = frozenset({"test_structure", "test_matrix", "test_glossary", "test_harness_scenarios"})


class Change(NamedTuple):
    """The removed (old side, at old_rev) and added lines (new side, at new_rev; None: the
    working tree) of one file, as line number -> text."""
    path: str
    old_rev: str
    new_rev: str | None
    old: dict
    new: dict


def git(*args, stdin=None) -> str:
    return subprocess.run(["git", *args], cwd=REPO, input=stdin, capture_output=True, text=True, check=True).stdout


def note(text) -> None:
    print("# " + text, file=sys.stderr)


def _plugin_test_dirs() -> list[Path]:
    """Locate ``plugins/*/tests`` in this repository and companion extension checkouts (deduplicated)."""
    bases: list[Path] = [REPO]
    for directory in extensions.search_path():
        path = Path(directory).resolve()
        bases.append(path)
        if path.name == extensions.DEFAULT_DIR:
            bases.append(path.parent)
    found: list[Path] = []
    seen: set[Path] = set()
    for base in bases:
        plugins_dir = base / "plugins"
        if not plugins_dir.is_dir():
            continue
        for child in sorted(plugins_dir.iterdir()):
            tests_dir = child / "tests"
            if tests_dir.is_dir():
                resolved = tests_dir.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    found.append(tests_dir)
    return found


def test_roots() -> list[Path]:
    """tests/, enabled extensions' tests/, then any ``plugins/*/tests`` directories."""
    roots: list[Path] = [TESTS]
    seen: set[Path] = {TESTS.resolve()}
    for candidate in [*(d / "tests" for d in extensions.package_dirs() if (d / "tests").is_dir()), *_plugin_test_dirs()]:
        resolved = candidate.resolve()
        if resolved not in seen:
            seen.add(resolved)
            roots.append(candidate)
    return roots


def test_modules() -> list[str]:
    return sorted(path.stem for root in test_roots() for path in root.glob("test*.py"))


GATED = re.compile(r"^require_(?:extension|hook)\(", re.MULTILINE)


_GATED_CACHE: dict[tuple[str, int], list[str]] = {}


def gated_modules() -> list[str]:
    """The core test modules that skip whole without an extension (a top-level require_hook(), or require_extension())."""
    try:
        key = (str(TESTS.resolve()), TESTS.stat().st_mtime_ns)
    except OSError:
        key = None
    if key is not None and key in _GATED_CACHE:
        return list(_GATED_CACHE[key])
    found = []
    for path in sorted(TESTS.glob("test*.py")):
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as f:
                head = f.read(4096)
            if GATED.search(head) or (len(head) == 4096 and GATED.search(path.read_text(encoding="utf-8"))):
                found.append(path.stem)
        except OSError:
            continue
    if key is not None:
        _GATED_CACHE[key] = found
    return list(found)


TEST_PATH = re.compile(r"(?:tests|(?:extensions|plugins)/[^/]+/tests)/test")
SUPPORT_PATH = re.compile(r"(?:tests|(?:extensions|plugins)/[^/]+/tests)/support/")


def is_test(path) -> bool:
    """A test module's path (tests/test_x.py, or an extension's/plugin's tests/test_x.py)."""
    return TEST_PATH.match(path) is not None


def is_support(path) -> bool:
    return SUPPORT_PATH.match(path) is not None


def prepare() -> None:
    os.chdir(REPO)
    for root in reversed(test_roots()):
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
    importlib.import_module("support")  # Scrubs a running Bridge's environment before covey loads.


def _suite_cache_path() -> Path | None:
    ledger = ledger_path(None)
    if ledger is not None:
        return ledger.parent / SUITE_CACHE
    local_tmp = Path("/tmp")
    if local_tmp.is_dir() and os.access(local_tmp, os.W_OK):
        return local_tmp / f"covey-suite-cache-{os.getuid()}.json"
    return None


def _module_files() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for root in test_roots():
        for path in sorted(root.glob("test*.py")):
            found.setdefault(path.stem, path)
    return found


def _support_signature() -> str:
    parts: list[str] = []
    for root in test_roots():
        sup = root / "support"
        if not sup.is_dir():
            continue
        for path in sorted(sup.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            parts.append(f"{path.relative_to(root).as_posix()}:{len(data)}:{hashlib.sha256(data).hexdigest()[:16]}")
    return digest(parts)


def suite_state(exact: bool = False):
    """The loaded test modules, and what a map built now would record about the suite.

    Uses a content-addressed disk cache (SUITE_CACHE) keyed by (module sha256, support signature, py version)
    when ``exact`` is False and ``TestLoader.loadTestsFromName`` is unmocked, cutting discovery from ~13 s
    to <0.05 s across runs and across worktrees while staying 100% identical to real TestLoader output.
    """
    unmocked = getattr(getattr(unittest.TestLoader, "loadTestsFromName", None), "__qualname__", "") == "TestLoader.loadTestsFromName"
    use_cache = (not exact) and unmocked and os.environ.get("BRIDGE_TESTS_SLOW") != "1"
    cache_path = _suite_cache_path() if use_cache else None
    cache_ver = f"v1:{sys.version_info[:2]}:{os.environ.get('COVEY_EXTENSIONS', '')}:{os.environ.get('LARK_BRIDGE_EXTENSIONS', '')}"
    by_sha: dict[str, list[str]] = {}
    stat_idx: dict[str, str] = {}
    support_sig = _support_signature() if use_cache else ""
    if cache_path and cache_path.exists():
        with contextlib.suppress(OSError, ValueError, TypeError):
            saved = json.loads(cache_path.read_text())
            if saved.get("version") == cache_ver and saved.get("support") == support_sig:
                by_sha = dict(saved.get("by_sha") or {})
                stat_idx = dict(saved.get("stat_idx") or {})

    files = _module_files() if use_cache else {}
    loader = unittest.TestLoader()
    suites, broken, ids = {}, {}, {}
    dirty = False

    for name in test_modules():
        cached_ids = None
        content_sha = None
        path = files.get(name) if use_cache else None
        if path is not None and name not in DYNAMIC_SUITE_MODULES:
            with contextlib.suppress(OSError):
                st = path.stat()
                skey = f"{path}:{st.st_mtime_ns}:{st.st_size}"
                content_sha = stat_idx.get(skey)
                if content_sha is None:
                    raw = path.read_bytes()
                    text = raw.decode("utf-8", errors="replace")
                    if not DYNAMIC_SUITE_MARKERS.search(text):
                        content_sha = hashlib.sha256(raw).hexdigest()
                        stat_idx[skey] = content_sha
                        dirty = True
                if content_sha and content_sha in by_sha:
                    cached_ids = by_sha[content_sha]
        if cached_ids is not None:
            suites[name] = unittest.TestSuite()
            ids[name] = list(cached_ids)
            continue
        errors = len(loader.errors)
        try:
            suite = loader.loadTestsFromName(name)
            suites[name] = suite
        except unittest.SkipTest:
            suite = unittest.TestSuite()
            suites[name] = suite
        if len(loader.errors) > errors:  # It cannot be imported here: unittest stands one failing case in for its tests.
            lines = [line for line in loader.errors[-1].splitlines() if line.strip()]
            broken[name] = lines[-1].strip() if lines else "import failed"
            ids[name] = sorted(test.id() for test in tests(suite))
        else:
            found_ids = sorted(test.id() for test in tests(suite))
            ids[name] = found_ids
            if content_sha:
                by_sha[content_sha] = found_ids
                dirty = True

    if cache_path and dirty:
        # Cap cache size so stale worktrees don't grow the file unboundedly.
        if len(by_sha) > 4000:
            by_sha = dict(list(by_sha.items())[-3000:])
        if len(stat_idx) > 4000:
            stat_idx = dict(list(stat_idx.items())[-3000:])
        temp = cache_path.with_name(f".{SUITE_CACHE}.{os.getpid()}")
        with contextlib.suppress(OSError):
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(json.dumps({"version": cache_ver, "support": support_sig,
                                        "by_sha": by_sha, "stat_idx": stat_idx}))
            temp.replace(cache_path)

    outside = sorted(name for root in test_roots() if not root.resolve().is_relative_to(REPO.resolve())
                     for name in (path.stem for path in root.glob("test*.py")))
    gated = set(gated_modules())
    sources = [path for path in git("ls-files", "--cached", "--others", "--exclude-standard", "--", "covey",
                                    "bin", "extensions").splitlines() if "/tests/" not in path]
    return suites, {"modules": {name: len(found) for name, found in ids.items()},
                    "tests": digest(test for name in ids if name not in outside and name not in gated
                                    for test in ids[name]),
                    "outside": outside, "broken": broken,
                    "sources": sorted(path for path in sources if path.endswith(".py"))}


def tests(suite):
    for test in suite:
        yield from tests(test) if isinstance(test, unittest.TestSuite) else (test,)


def digest(lines) -> str:
    return hashlib.sha256("".join(line + "\n" for line in lines).encode()).hexdigest()[:16]


def stale(data, state) -> list[str]:
    """Why the map no longer describes the suite; [] when it does."""
    if not data or data.get("version") != VERSION:
        return ["no map" if not data else f"format {data.get('version', 1)}, this script writes {VERSION}"]
    reasons = []
    now_modules = {name: n for name, n in state["modules"].items() if name not in state.get("outside", ())}
    for what, recorded, now in (("test modules", data["modules"], now_modules),
                                ("covey/bin files", data["sources"], state["sources"])):
        if set(recorded) != set(now):
            moved = [("+" if name in now else "-") + name for name in sorted(set(recorded) ^ set(now))]
            reasons.append(f"{what} {' '.join(moved[:6])}" + (f" and {len(moved) - 6} more" if len(moved) > 6 else ""))
    if data["tests"] != state["tests"] and not state.get("outside") and not state.get("broken"):
        gated = set(gated_modules())
        count = lambda modules: sum(n for name, n in modules.items() if name not in gated)
        reasons.append(f"test ids ({count(data['modules'])} recorded, {count(now_modules)} now)")
    return reasons


def folded(qualname) -> str:
    """co_qualname without its lambda, comprehension or <locals> tail: "f.<locals>.<lambda>" -> "f"."""
    parts = qualname.split(".")
    while parts and parts[-1].startswith("<"):
        parts.pop()
    return ".".join(parts)


def build(args) -> int:
    os.environ["BRIDGE_TESTS_SLOW"] = "1"  # The slow tier costs ~15 s more and its code belongs in the map.
    cache = compiled_cache()
    prepare()
    suites, state = suite_state(exact=True)
    if state["broken"]:  # The map would record a stand-in case for each, not its tests.
        print("refused: a map built where test modules cannot be imported: " + "; ".join(
            f"{name} ({error})" for name, error in sorted(state["broken"].items())), file=sys.stderr)
        return 2
    data = json.loads(args.map.read_text()) if args.map.exists() else None
    wanted = {Path(path).stem for path in args.paths}
    if not wanted:
        reasons = stale(data, state)
        if not reasons and not args.force:
            print(f"{args.map}: current (built at {data['built_at']}), nothing to rebuild; a full check of this tree "
                  "is `run --full`, `build --force` rebuilds anyway")
            return 0
        note("building, the map is stale: " + "; ".join(reasons) if reasons else "building (--force)")
    known = set(git("ls-files", "--cached", "--others", "--exclude-standard").splitlines())
    names: dict[str, str | None] = {}
    seen: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))

    def kept(text) -> str | None:
        return text if text in known and not text.startswith("tests/test") and text not in UNREAD and text != SELF else None

    def keep_frame(module: str, path: str, qualname: str) -> bool:
        if (path, qualname) not in HARNESS_NOISE_FRAMES:
            return True
        # Keep real coverage when testing form_transitions or store directly.
        if path == "tests/support/form_transitions.py" and module == "test_form_transitions":
            return True
        if path == "covey/core/store.py" and module in ("test_store", "test_store_index"):
            return True
        return False

    def record(module, path, qualname="") -> None:  # A grandchild's line: its path as the interpreter had it.
        if path not in names:
            names[path] = kept(repo_path(path))
        rel = names[path]
        if rel:
            q = folded(qualname)
            if keep_frame(module, rel, q):
                seen[module][rel].add(q)

    entry = ledger_entry(args, "build", sorted(wanted) or "build", slow=True)
    picked = [name for name in suites if not wanted or name in wanted]
    jobs = _resolve_jobs(args.jobs)
    opt_lock = bool(os.environ.get(LOCK_ENV, "").strip())
    lock_info = {"command": "build", "modules": len(picked), "jobs": jobs, "why": args.why}
    with heavy_run_lock(opt_lock, lock_info), test_temp(args.test_tmpdir) as temp:
        hooks = Path(tempfile.mkdtemp(prefix="test_map-"))
        (hooks / "sitecustomize.py").write_text(CHILD_HOOK)
        os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, (str(hooks), os.environ.get("PYTHONPATH"))))
        try:
            start = time.time()
            result, reports = run_retrying(picked, jobs, entry, temp, hooks, cache, isolated=True)
            for name in picked:
                seen[name]  # A module that runs nothing tracked still gets an entry.
                for line in reports[name]["coverage"]:  # The child resolved its paths in its working directory.
                    text, qualname = line.split("\t", 1)
                    if kept(text) and keep_frame(name, text, qualname):
                        seen[name][text].add(qualname)
                if (hooks / name).is_dir():
                    for report in (hooks / name).iterdir():
                        for line in report.read_text().splitlines():
                            record(name, *line.split("\t", 1))
        finally:
            shutil.rmtree(hooks, ignore_errors=True)

    modules = unpack(data) if wanted and data and data.get("version") == VERSION else {}
    for mod_name, files in modules.items():
        for rel_path, qnames in list(files.items()):
            cleaned = {q for q in qnames if keep_frame(mod_name, rel_path, q)}
            if cleaned:
                files[rel_path] = cleaned
            else:
                files.pop(rel_path, None)
    modules.update(seen)
    size = write_map(args.map, state, modules)
    print(f"{args.map.relative_to(REPO) if args.map.is_relative_to(REPO) else args.map}: {size}")
    return finish(args, entry, result, start)


def repo_path(path) -> str | None:
    """A path as the interpreter or open() had it -> relative to the repo (posix); None outside it."""
    try:
        return Path(path).resolve().relative_to(REPO).as_posix()
    except (ValueError, OSError):
        return None


def unpack(data) -> dict[str, dict[str, set[str]]]:
    """test module -> path -> qualified names, back from a written map."""
    names, out = list(data["modules"]), defaultdict(lambda: defaultdict(set))
    for name in names:
        out[name]
    for path, functions in data["files"].items():
        for qualname, number in functions.items():
            for index in data["sets"][number]:
                out[names[index]][path].add(qualname)
    return out


def write_map(path, state, modules) -> str:
    """One line per file: qualified name ("" for a file only opened) -> index into the module sets."""
    order = [name for name in state["modules"] if name in modules and name not in state.get("outside", ())]
    position = {name: index for index, name in enumerate(order)}
    files = defaultdict(lambda: defaultdict(set))
    for name in order:
        for file, qualnames in modules[name].items():
            for qualname in qualnames:
                files[file][qualname].add(position[name])
    sets: dict[tuple, int] = {}
    rows = [f"  {json.dumps(file)}: " + json.dumps({qualname: sets.setdefault(tuple(sorted(found)), len(sets))
                                                     for qualname, found in sorted(files[file].items())})
            for file in sorted(files)]
    head = {"version": VERSION, "built_at": git("rev-parse", "--short", "HEAD").strip(), "tests": state["tests"],
            "modules": {name: state["modules"][name] for name in order}, "sources": state["sources"]}
    path.write_text(json.dumps(head)[:-1] + ',\n "sets": [\n' + ",\n".join(f"  {list(found)}" for found in sets)
                    + '],\n "files": {\n' + ",\n".join(rows) + "\n}}\n")
    functions = sum(len(found) for found in files.values())
    return (f"{len(order)} modules, {len(files)} files, {functions} functions, {len(sets)} module sets, "
            f"{path.stat().st_size} bytes")


def parse_diff(text) -> dict[str, tuple[dict, dict]]:
    """``git diff -U0`` -> path -> (removed line number -> text, added line number -> text)."""
    found, path, header, old, new = {}, None, False, 0, 0
    for line in text.splitlines():
        if line.startswith("diff --git "):
            path, header = line.split(" b/", 1)[1], True
            found[path] = ({}, {})
        elif line.startswith("@@ "):
            removed, added = line.split(" ")[1:3]
            old, new, header = int(removed[1:].split(",")[0]), int(added[1:].split(",")[0]), False
        elif header or path is None:
            continue
        elif line.startswith("-"):
            found[path][0][old], old = line[1:], old + 1
        elif line.startswith("+"):
            found[path][1][new], new = line[1:], new + 1
    return found


def changes(args) -> dict[str, Change | None]:
    """Changed path -> its changed lines; None: no line information, the whole file counts."""
    if args.paths:
        paths = [Path(path) for path in args.paths]
        return {path.relative_to(REPO).as_posix() if path.is_relative_to(REPO) else str(path): None for path in paths}
    old, _, new = (args.diff or "HEAD").partition("..")
    diff = git("diff", "-U0", "--no-color", "--no-renames", "--no-ext-diff", old, *filter(None, [new]))
    out = {path: Change(path, old, new or None, *lines) if any(lines) else None
           for path, lines in parse_diff(diff).items()}
    if not new:
        out.update((path, None) for path in git("ls-files", "--others", "--exclude-standard").splitlines())
    return out


def source(rev, path) -> str:
    """The file's text at ``rev`` (None: the working tree), "" when it is not there; a binary file
    (an image under docs/) comes back with its undecodable bytes replaced."""
    if rev is None:
        return (REPO / path).read_text(errors="replace") if (REPO / path).is_file() else ""
    shown = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=REPO, capture_output=True, text=True,
                           errors="replace")
    return shown.stdout if shown.returncode == 0 else ""


def defined(tree) -> list[tuple[ast.AST, str, bool]]:
    """(node, qualified name as in co_qualname, is a function) per def and class, outer ones first."""
    found = []

    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                function = not isinstance(child, ast.ClassDef)
                found.append((child, prefix + child.name, function))
                walk(child, prefix + child.name + (".<locals>." if function else "."))
            else:
                walk(child, prefix)

    walk(tree, "")
    return found


def definitions(text) -> list[tuple[int, int, str, bool]]:
    """(first line with decorators, last line, qualified name as in co_qualname, is a function) per def and class."""
    return [(min([node.lineno] + [decorator.lineno for decorator in node.decorator_list]), node.end_lineno, name,
             function) for node, name, function in defined(ast.parse(text) if isinstance(text, str) else text)]


def docstrings(tree) -> list[tuple[int, int, str]]:
    """(first line, last line, its def or class; "" for the module's) per docstring."""
    owners = [(tree, "")] + [(node, name) for node, name, _ in defined(tree)]
    return [(node.body[0].lineno, node.body[0].end_lineno, name) for node, name in owners
            if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)]


def bound(node) -> set[str] | None:
    """The names an import or an assignment to plain names binds; None for other statements."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        names = {alias.asname or alias.name.split(".")[0] for alias in node.names}
        return None if "*" in names or getattr(node, "module", None) == "__future__" else names
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        items = [item for target in targets for item in (target.elts if isinstance(target, (ast.Tuple, ast.List))
                                                         else [target])]
        return {item.id for item in items} if all(isinstance(item, ast.Name) for item in items) else None
    return None


def statements(tree) -> list[ast.AST]:
    """The statements outside functions and classes, into if/try/with blocks."""
    found, stack = [], list(tree.body)
    while stack:
        node = stack.pop()
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.append(node)
            for field in ("body", "orelse", "finalbody", "handlers"):
                stack.extend(getattr(node, field, ()))
    return found


def origins(tree) -> dict[str, set[tuple]]:
    """Name -> (module, attribute or None, alias) per import outside functions that binds it."""
    found = defaultdict(set)
    for node in statements(tree):
        for alias in node.names if isinstance(node, (ast.Import, ast.ImportFrom)) else ():
            module = "." * node.level + (node.module or "") if isinstance(node, ast.ImportFrom) else alias.name
            found[alias.asname or alias.name.split(".")[0]].add(
                (module, alias.name if isinstance(node, ast.ImportFrom) else None, alias.asname))
    return found


def readers(tree) -> tuple[dict[str, set[str]], set[str], dict[str, set[str]]]:
    """The names each outermost function (a method counts) reads in its body; the names read outside
    function and class bodies; and those read by each class."""
    postponed = any(isinstance(node, ast.ImportFrom) and node.module == "__future__"
                    and any(alias.name == "annotations" for alias in node.names) for node in tree.body)
    functions, top, classes = {}, set(), {}

    def reads(*nodes):
        found = set()
        for child in (child for node in nodes for child in ast.walk(node)):
            if isinstance(child, ast.Name) and not isinstance(child.ctx, ast.Store):
                found.add(child.id)
            elif isinstance(child, (ast.Global, ast.Nonlocal)):
                found.update(child.names)
        return found

    def block(nodes, prefix, sink):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = node.args
                sink.update(reads(*node.decorator_list, *args.defaults, *filter(None, args.kw_defaults)))
                if not postponed:
                    every = (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
                    sink.update(reads(*(arg.annotation for arg in every if arg and arg.annotation),
                                      *filter(None, [node.returns])))
                functions.setdefault(prefix + node.name, set()).update(reads(*node.body))
            elif isinstance(node, ast.ClassDef):
                own = classes.setdefault(prefix + node.name, set())
                own.update(reads(*node.decorator_list, *node.bases, *node.keywords))
                block(node.body, prefix + node.name + ".", own)
            else:
                sink.update(reads(node))

    block(tree.body, "", top)
    return functions, top, classes


def attribute_uses(tree, names, listing=True) -> tuple[dict[str, set[str]], set[str]]:
    """Which of names each outermost function uses as an attribute, keyword or string, and outside functions."""
    functions, top = {}, set()

    def uses(*nodes):
        found = set()
        for child in (child for node in nodes for child in ast.walk(node)):
            word = (child.attr if isinstance(child, ast.Attribute) else child.arg if isinstance(child, ast.keyword)
                    else child.value if isinstance(child, ast.Constant) and isinstance(child.value, str) else None)
            called = child.func if isinstance(child, ast.Call) else None
            listed = (getattr(called, "id", None) or getattr(called, "attr", None) if called is not None
                      else word if isinstance(child, ast.Attribute) and word.startswith("_") else None)
            if listing and listed in LISTS_FIELDS:
                found |= names
            elif word in names:
                found.add(word)
        return found

    def block(nodes, prefix):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                top.update(uses(*node.decorator_list, *node.args.defaults, *filter(None, node.args.kw_defaults)))
                if found := uses(*node.body):
                    functions.setdefault(prefix + node.name, set()).update(found)
            elif isinstance(node, ast.ClassDef):
                top.update(uses(*node.decorator_list, *node.bases, *node.keywords))
                block(node.body, prefix + node.name + ".")
            else:
                top.update(uses(node))

    block(tree.body, "")
    return functions, top


def class_names(tree, qualname, number) -> set[str] | None:
    """The names a statement directly in the body of class qualname binds at line number."""
    node = next((node for node, name, _ in defined(tree) if name == qualname), None)
    statement = next((child for child in node.body if child.lineno <= number <= child.end_lineno), None) if node else None
    names = bound(statement) if statement is not None else None
    return None if not names or any(name.startswith("__") and name.endswith("__") for name in names) else names


def module_of(path) -> str | None:
    """The name the tests import a file by."""
    parts = list(Path(path).with_suffix("").parts)
    if not path.endswith(".py"):
        return None
    if parts[0] in ("extensions", "plugins") and len(parts) > 3 and parts[2] == "tests":
        parts = parts[2:]
    elif parts[0] == "extensions" and len(parts) > 2 and parts[2] not in ("scripts", "tests"):
        parts = parts[1:]
        return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
    if parts[:2] == ["tests", "support"] or (len(parts) == 2 and parts[0] == "tests" and parts[1].startswith("test")):
        parts = parts[1:]
    elif parts[0] != "covey":
        return None
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


class Facts(NamedTuple):
    """What the import scan knows about one Python file."""
    module: str | None
    imports: frozenset
    refs: frozenset
    strings: frozenset
    attributes: frozenset


def facts(path, text) -> Facts | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    module = module_of(path) or ""
    package = module.split(".") if path.endswith("__init__.py") else module.split(".")[:-1]
    imports, refs, strings, attributes, aliases = set(), set(), set(), set(), {}

    def add(name):
        parts = name.split(".")
        imports.update(".".join(parts[:n]) for n in range(1, len(parts) + 1))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add(alias.name)
                aliases[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(package[:len(package) + 1 - node.level] + ([base] if base else []))
            add(base)
            for alias in node.names:
                imports.add(f"{base}.{alias.name}")
                refs.add(f"{base}.{alias.name}")
                aliases[alias.asname or alias.name] = f"{base}.{alias.name}"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and DOTTED.fullmatch(node.value):
            strings.add(node.value)
        elif isinstance(node, (ast.Attribute, ast.keyword)) and (word := getattr(node, "attr", None) or node.arg):
            attributes.add(word)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in LISTS_FIELDS:
            attributes.add(node.func.id)
    for node in ast.walk(tree):  # Attribute chains, once every alias is known.
        if isinstance(node, ast.Attribute):
            parts, head = [node.attr], node.value
            while isinstance(head, ast.Attribute):
                parts.append(head.attr)
                head = head.value
            if isinstance(head, ast.Name) and head.id in aliases:
                refs.add(".".join([aliases[head.id], *reversed(parts)]))
    return Facts(module_of(path), frozenset(imports), frozenset(refs), frozenset(strings), frozenset(attributes))


def scan(rev) -> dict[str, Facts | None]:
    """facts() of each Python file under PYTHON at rev (None: the working tree), cached in SCAN_CACHE."""
    cache_path = ledger_path(None)
    cache_path = cache_path and cache_path.parent / SCAN_CACHE
    version = digest([inspect.getsource(facts), inspect.getsource(module_of), DOTTED.pattern, *sorted(LISTS_FIELDS)])
    try:
        saved = json.loads(cache_path.read_text()) if cache_path else {}
        cached = saved["entries"] if saved.get("version") == version else {}
    except (OSError, ValueError, KeyError, TypeError):
        cached = {}
    if rev is None:
        paths = [path for path in git("ls-files", "--cached", "--others", "--exclude-standard", "--", *PYTHON).splitlines()
                 if path.endswith(".py") and (REPO / path).is_file()]
        keys = {}
        for path in paths:
            stat = (REPO / path).stat()
            keys[path] = f"{REPO / path}:{stat.st_mtime_ns}:{stat.st_size}"
    else:
        listed = (line.split("\t", 1) for line in git("ls-tree", "-r", rev, "--", *PYTHON).splitlines())
        keys = {path: f"{meta.split()[2]}:{path}" for meta, path in listed if path.endswith(".py")}
    missing = [path for path, key in keys.items() if key not in cached]
    texts = tree_files(rev, missing) if missing else {}
    entries = {key: cached[key] for key in keys.values() if key in cached}
    for path in missing:
        found = facts(path, texts.get(path, ""))
        entries[keys[path]] = found and [found.module, *(sorted(field) for field in found[1:])]
    # Keep working-tree entries plus up to 4x commit blobs so multi-commit review/select stays warm.
    other = {key: value for key, value in cached.items() if key.startswith("/") != (rev is None)}
    if rev is not None:
        keep_limit = max(len(keys) * 4, 2000)
        other.update(list((key, value) for key, value in cached.items()
                          if not key.startswith("/") and key not in entries)[-keep_limit:])
    if cache_path and (missing or len(other) + len(entries) < len(cached)):
        temp = cache_path.with_name(f".{SCAN_CACHE}.{os.getpid()}")
        try:
            temp.write_text(json.dumps({"version": version, "entries": {**other, **entries}}))
            temp.replace(cache_path)
        except OSError:
            temp.unlink(missing_ok=True)
    return {path: entries[key] and Facts(entries[key][0], *map(frozenset, entries[key][1:])) for path, key in keys.items()}


def tree_files(rev, paths) -> dict[str, str]:
    """Path -> text of each of paths at rev (None: the working tree)."""
    if rev is None:
        return {path: (REPO / path).read_text(errors="replace") for path in paths}
    out = subprocess.run(["git", "cat-file", "--batch"], cwd=REPO, input="".join(f"{rev}:{path}\n" for path in paths).encode(),
                         capture_output=True, check=True).stdout
    texts, at = {}, 0
    for path in paths:  # "<sha> blob <size>\n<content>\n" per path.
        end = out.index(b"\n", at)
        size = int(out[at:end].split()[2])
        texts[path], at = out[end + 1:end + 1 + size].decode(errors="replace"), end + 2 + size
    return texts


def importers(files, module) -> list[str]:
    """The files that may import module."""
    return sorted(path for path, found in files.items() if found and module in found.imports and found.module != module)


def test_importers(files, module, through_support=True) -> set[str]:
    """The test modules that import module; through_support: also those importing a tests/support/ file that does."""
    out, seen, wanted = set(), set(), [module]
    while wanted:
        for path in importers(files, wanted.pop()):
            if is_test(path):
                out.add(Path(path).stem)
            elif through_support and is_support(path) and path not in seen:
                seen.add(path)
                wanted.append(files[path].module)
    return out


def mentions(files, module, name) -> list[str]:
    """The other files that import module and may use its name."""
    dotted = f"{module}.{name}"
    return sorted(path for path, found in files.items()
                  if found and found.module != module and module in found.imports
                  and (dotted in found.refs or f"{module}.*" in found.refs or name in found.strings
                       or any(text == dotted or text.startswith(dotted + ".") for text in found.strings)))


class Scope:
    """The map's modules per file, and the import scan of the new side of the change (rev None: the working tree)."""

    def __init__(self, data, rev):
        names = list(data["modules"])
        self.data, self.rev = data, rev
        self.sets = [{names[index] for index in members} for members in data["sets"]]

    def functions(self, path) -> dict[str, set[str]]:
        return {name: self.sets[number] for name, number in self.data["files"].get(path, {}).items()}

    def ran(self, path) -> set[str]:
        return set().union(*self.functions(path).values())

    @cached_property
    def files(self) -> dict[str, Facts | None]:
        return scan(self.rev)

    def whole(self, path) -> set[str]:
        """Every module that ran anything in path, and the test modules that import it."""
        module = module_of(path)
        return self.ran(path) | (test_importers(self.files, module, is_support(path)) if module else set())

    def deleted(self, path) -> set[str]:
        """The modules that ran anything in a deleted file or still import it."""
        modules, module = self.ran(path), module_of(path)
        if module:
            modules |= test_importers(self.files, module)
            for other in importers(self.files, module):
                modules |= self.ran(other)
        return modules

    def directory(self, path) -> tuple[str, set[str]] | None:
        """A path the map does not know: the modules that ran or read files under its nearest mapped folder."""
        parts = path.split("/")[:-1]
        while parts:
            folder = "/".join(parts) + "/"
            modules = set().union(*(self.ran(known) for known in self.data["files"] if known.startswith(folder)))
            if modules:
                return folder, modules
            parts.pop()
        return None

    def unmapped(self, path, new) -> set[str] | None:
        """A Python file the map does not know: test importers and modules that ran its importers."""
        module = module_of(path)
        if not module:
            return None
        tests = test_importers(self.files, module)
        if new and tests:
            return tests
        return tests.union(*(self.ran(other) for other in importers(self.files, module))) or None


def touched(functions, change, scope) -> tuple[set[str], str]:
    """Modules the changed lines can affect, and why the whole file counts too ("" when it does not)."""
    picked, names, imported, trees, members, defined_on = set(), set(), set(), {}, defaultdict(set), {}

    def exists(rev, qualname):
        if rev not in defined_on:
            try:
                defined_on[rev] = {name for *_, name, _ in definitions(source(rev, change.path))}
            except SyntaxError:
                defined_on[rev] = set()
        return qualname in defined_on[rev]

    for rev, lines in ((change.old_rev, change.old), (change.new_rev, change.new)):
        code = sorted(n for n, text in lines.items() if text.strip() and not text.lstrip().startswith("#"))
        if not code:
            continue
        text = source(rev, change.path)
        try:
            trees[rev] = tree = ast.parse(text)
        except SyntaxError:
            return picked, "does not parse"
        spans, docs, outside = definitions(tree), docstrings(tree), statements(tree)
        for number in code:
            doc = next((doc for doc in docs if doc[0] <= number <= doc[1]), None)
            if doc and not doc[2]:
                names.add("__doc__")
                continue
            if doc and not re.search(r"\.__doc__|getdoc", text):
                continue
            around = sorted((span for span in spans if span[0] <= number <= span[1]), reverse=True)
            if not around:
                inner = min((node for node in outside if node.lineno <= number <= node.end_lineno),
                            key=lambda node: node.end_lineno - node.lineno, default=None)
                if inner is None or bound(inner) is None:
                    return picked, f"line {number} is outside functions"
                (imported if isinstance(inner, (ast.Import, ast.ImportFrom)) else names).update(bound(inner))
                continue
            first, last, name, function = around[0]
            other = change.new_rev if rev == change.old_rev else change.old_rev
            if all(n in lines for n in range(first, last + 1)) or not exists(other, name):
                picked |= functions.get(name, set())
                continue
            if not function:
                if (bound_here := class_names(tree, name, number)) is None:
                    return picked, f"line {number} is in the body of class {name}"
                members[name] |= bound_here
                continue
            for _, _, outer, is_function in around:
                if not is_function:
                    return picked, f"{name} is not in the map"
                if outer in functions:
                    picked |= functions[outer]
                    break
            else:
                return picked, f"{name} is not in the map"
    if not (names or imported or members):
        return picked, ""
    for rev in (change.old_rev, change.new_rev):
        if rev not in trees and (text := source(rev, change.path)):
            try:
                trees[rev] = ast.parse(text)
            except SyntaxError:
                return picked, "does not parse"
    for qualname, attributes in sorted(members.items()):
        modules, why = class_members(functions, change, scope, trees, qualname, attributes)
        picked |= modules
        if why:
            return picked, why
    if not (names or imported):
        return picked, ""
    sides = [origins(trees[rev]) if rev in trees else {} for rev in (change.old_rev, change.new_rev)]
    if imported:
        names |= {name for name in imported if sides[0].get(name) != sides[1].get(name)} or imported
    loaded = [{found[0] for bound in side.values() for found in bound} for side in sides]
    used, module = [], module_of(change.path)
    for rev, tree in trees.items():
        lines = change.old if rev == change.old_rev else change.new
        whole = {name for first, last, name, _ in definitions(tree) if all(n in lines for n in range(first, last + 1))}
        used.append((rev, *readers(tree), whole))
    for name in sorted(names):
        read = False
        for rev, reading, top, classes, whole in used:
            other = change.new_rev if rev == change.old_rev else change.old_rev
            if name in top:
                return picked, f"{name} is read outside functions"
            for qualname in (qualname for qualname, found in classes.items() if name in found):
                if qualname not in whole and exists(other, qualname):
                    return picked, f"{name} is read by class {qualname}"
                read = True
            for qualname in (qualname for qualname, found in reading.items() if name in found):
                if (qualname in whole or not exists(other, qualname)) and qualname not in functions:
                    read = True
                    continue
                if qualname not in functions:
                    return picked, f"{qualname} reads {name} and is not in the map"
                picked |= functions[qualname]
                read = True
        for path in mentions(scope.files, module, name) if module and name != "__doc__" else ():
            picked |= {Path(path).stem} if is_test(path) else scope.whole(path)
            read = True
        modules = {found[0] for side in sides for found in side.get(name, ())}
        if not read and name != "__doc__" and not (modules and all(modules <= side for side in loaded)):
            return picked, f"nothing reads {name}"
    return picked, ""


def class_members(functions, change, scope, trees, qualname, attributes) -> tuple[set[str], str]:
    """Modules a change to the fields or class attributes ``attributes`` of class qualname can affect."""
    picked = set().union(*(modules for name, modules in functions.items() if name.startswith(qualname + ".")))
    fields = []
    for tree in trees.values():
        node = next((node for node, name, _ in defined(tree) if name == qualname), None)
        if node is None:
            continue
        body = [child for child in node.body if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))]
        decorations = [part for child in node.body if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                       for part in (*child.decorator_list, *child.args.defaults, *filter(None, child.args.kw_defaults))]
        if read := attributes & {child.id for part in (*body, *decorations) for child in ast.walk(part)
                                 if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load)}:
            return picked, f"{min(read)} is read in the body of class {qualname}"
        fields.append([child.target.id for child in node.body
                       if isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name)])
    if len(fields) == 2 and fields[0][:len(fields[1])] != fields[1][:len(fields[0])]:
        return picked, f"the fields of class {qualname} changed order"
    for rev, tree in trees.items():
        uses, top = attribute_uses(tree, attributes)
        if top:
            return picked, f"{min(top)} is used outside functions"
        lines = change.old if rev == change.old_rev else change.new
        whole = {name for first, last, name, _ in definitions(tree) if all(n in lines for n in range(first, last + 1))}
        for name in uses:
            if name in functions:
                picked |= functions[name]
            elif name not in whole:
                return picked, f"{name} uses {min(uses[name])} and is not in the map"
    module, simple = module_of(change.path), qualname.split(".")[0]
    for path, found in sorted(scope.files.items()):
        listing = bool(found) and (f"{module}.{simple}" in found.refs or simple in found.attributes | found.strings)
        if path == change.path or not found or not (attributes & (found.attributes | found.strings)
                                                    or listing and LISTS_FIELDS & found.attributes):
            continue
        try:
            uses, top = attribute_uses(ast.parse(source(scope.rev, path)), attributes, listing)
        except SyntaxError:
            uses, top = {}, {"?"}
        known = scope.functions(path)
        if is_test(path):
            picked |= {Path(path).stem} if uses or top else set()
        elif top or (uses and not known):
            picked |= scope.whole(path)
        else:
            picked |= set().union(*(known[name] for name in uses if name in known))
    return picked & scope.whole(change.path), ""


def affected(data, found) -> tuple[set[str], list[str]]:
    """Test modules for the changed paths, and the paths that need the full suite."""
    scope = Scope(data, next((change.new_rev for change in found.values() if change), None))
    picked, full = set(), []
    for path, change in sorted(found.items()):
        lines = list(change.old.values()) + list(change.new.values()) if change else []
        if change and path.endswith(".py") and all(not t.strip() or t.lstrip().startswith("#") for t in lines):
            note(f"{path}: comments and blank lines only")
        elif is_test(path) and path.endswith(".py"):
            picked.add(Path(path).stem)
        elif path == SELF:
            picked.add(SELF_TESTS)
        elif path.endswith(".md") or path.startswith("docs/") or path in UNREAD:
            note(f"{path}: selects no module (Markdown takes {STRUCTURE} and {GLOSSARY}, see guards)")
        elif (change is None or not change.new) and not source(change.new_rev if change else None, path):
            modules = scope.deleted(path)
            note(f"{path}: deleted, {len(modules)} modules ran or import it")
            picked |= modules
        elif path in data["files"]:
            if change and path.endswith(".py"):
                modules, why = touched(scope.functions(path), change, scope)
                if why:
                    note(f"{path}: whole file, {why}")
                    modules |= scope.whole(path)
            else:
                modules = scope.whole(path)
            picked |= modules
        elif (modules := scope.unmapped(path, new=not source(change.old_rev if change else "HEAD", path))) is not None:
            note(f"{path}: not in the map, {len(modules)} modules import it or ran its importers")
            picked |= modules
        elif found_under := scope.directory(path):
            folder, modules = found_under
            note(f"{path}: not in the map, {len(modules)} modules ran or read files under {folder}")
            picked |= modules
        else:
            full.append(path)
    return picked, full


def docstring_end(text) -> int:
    """The last line of the module docstring of ``text`` (0: none, or it does not parse)."""
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError):
        return 0
    first = body[0] if body else None
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        return first.end_lineno or 0
    return 0


def branch_base() -> str | None:
    """Nearest merge-base between HEAD and any known mainline ref (origin/cmy/main, cmy/main, origin/main, main)."""
    best: tuple[int, str] | None = None
    for ref in BRANCH_BASES:
        try:
            mb = git("merge-base", "HEAD", ref).strip()
            dist = int(git("rev-list", "--count", f"{mb}..HEAD").strip())
        except (subprocess.CalledProcessError, ValueError):
            continue
        if best is None or dist < best[0]:
            best = (dist, mb)
            if dist == 0:
                break
    return best[1] if best else None


def guards(diff_spec: str | None = None, explicit_paths=None) -> set[str]:
    """Whole-tree guard modules selected only when the branch, ``diff_spec``, or ``explicit_paths`` touches what they check."""
    explicit = [Path(p).relative_to(REPO).as_posix() if Path(p).is_relative_to(REPO) else str(p)
                for p in (explicit_paths or ())]
    base = None
    new_rev = None
    kinds: dict[str, str] = {}
    lines: dict[str, tuple[dict[int, str], dict[int, str]]] = {}
    try:
        if explicit:
            for path in explicit:
                kinds[path] = "M" if (REPO / path).exists() else "D"
        elif diff_spec:
            old, _, new = diff_spec.partition("..")
            base = old
            args_end = [new] if new else []
            status = git("diff", "--name-status", "--no-renames", base, *args_end)
            diff = git("diff", "-U0", "--no-color", "--no-renames", "--no-ext-diff", base, *args_end)
            others = [] if new else git("ls-files", "--others", "--exclude-standard").splitlines()
            new_rev = new or None
            kinds = {path: kind for kind, path in (line.split("\t", 1) for line in status.splitlines() if "\t" in line)}
            kinds.update((path, "A") for path in others)
            lines = parse_diff(diff)
        else:
            base = branch_base()
            if not base:
                note(f"no mainline ref to tell this branch's changes by: {', '.join(ALWAYS)} runs")
                return set(ALWAYS)
            status = git("diff", "--name-status", "--no-renames", base)
            diff = git("diff", "-U0", "--no-color", "--no-renames", "--no-ext-diff", base)
            others = git("ls-files", "--others", "--exclude-standard").splitlines()
            new_rev = None
            kinds = {path: kind for kind, path in (line.split("\t", 1) for line in status.splitlines() if "\t" in line)}
            kinds.update((path, "A") for path in others)
            lines = parse_diff(diff)
        named = (REPO / "tests" / "test_structure.py").read_text(errors="replace")
    except (subprocess.CalledProcessError, OSError):
        note(f"no mainline ref to tell this branch's changes by: {', '.join(ALWAYS)} runs")
        return set(ALWAYS)
    out, why = set(), {}
    for path, kind in sorted(kinds.items()):
        if (is_test(path) and path.endswith(".py") and kind in ("A", "D")) or is_support(path):
            out.add(SELF_TESTS)
            why.setdefault(SELF_TESTS, f"{path}: a test module added or removed, or tests/support/")
        if path.endswith(".md"):
            out |= {STRUCTURE, GLOSSARY}
            why.setdefault(STRUCTURE, f"{path}: Markdown")
            why.setdefault(GLOSSARY, f"{path}: Markdown")
            continue
        if path.startswith("covey/") and path.endswith(".py"):
            # test_glossary checks every string literal under covey/ (even unmapped or brand-new modules).
            out.add(GLOSSARY)
            why.setdefault(GLOSSARY, f"{path}: covey Python")
        if not path.startswith(tuple(f"{root}/" for root in DIRS)):
            continue
        relative = path.split("/", 1)[1] if path.startswith("covey/") else path
        dotted = path[:-3].replace("/", ".") if path.endswith(".py") else None
        if kind in ("A", "D"):
            reason = "added" if kind == "A" else "removed"
        elif STRUCTURE_PATHS.search(path) or f"{relative}" in named or (dotted and f"{dotted}" in named):
            reason = "read as a whole or named in its tables"
        elif path.endswith(".py"):
            if explicit and path not in lines:
                text = source(None, path)
                hit = next((ln for ln in text.splitlines() if STRUCTURE_LINES.search(ln)), None)
                if hit is not None:
                    stripped = hit.strip()
                    snippet = stripped if len(stripped) <= 60 else stripped[:57] + "..."
                    reason = f"a line it checks: {snippet}"
                else:
                    reason = None
            else:
                removed, added = lines.get(path, ({}, {}))
                hit = next((text for text in (*removed.values(), *added.values()) if STRUCTURE_LINES.search(text)), None)
                if hit is not None:
                    stripped = hit.strip()
                    snippet = stripped if len(stripped) <= 60 else stripped[:57] + "..."
                    reason = f"a line it checks: {snippet}"
                else:
                    reason = None
                if reason is None and min([*removed, *added] or [10 ** 9]) <= 60:
                    old_end = docstring_end(source(base, path)) if removed and base else 0
                    new_end = docstring_end(source(new_rev, path)) if added else 0
                    if any(n <= old_end for n in removed) or any(n <= new_end for n in added):
                        reason = "its module docstring"
        else:
            reason = None
        if reason:
            out.add(STRUCTURE)
            why.setdefault(STRUCTURE, f"{path}: {reason}")
    for module, path in named_readers([path for path in kinds if is_test(path) or is_support(path)]).items():
        out.add(module)
        why.setdefault(module, f"{path}: named in its source")
    note(f"{STRUCTURE}: " + (why[STRUCTURE] if STRUCTURE in why else "this branch touches nothing it reads, left out")
         + "".join(f"; {name}: {why[name]}" for name in sorted(why) if name != STRUCTURE))
    return out


def named_readers(paths) -> dict[str, str]:
    """The core test modules whose source names one of these test/support files."""
    patterns = {}
    for path in paths:
        if is_support(path):
            parts = path.split("/support/", 1)[1].split("/")
            patterns[path] = re.compile(r"\bsupport\W{1,8}" + r"\W{1,8}".join(map(re.escape, parts)))
        elif path.endswith(".py"):
            patterns[path] = re.compile(rf"\b{re.escape(Path(path).stem)}\b")
    found = {}
    for file in sorted((REPO / "tests").glob("test*.py")) if patterns else ():
        text = file.read_text(errors="replace")
        for path, pattern in patterns.items():
            if f"tests/{file.name}" != path and pattern.search(text):
                found.setdefault(file.stem, path)
    return found


def choose(args, data, state) -> list[str] | None:
    """The test modules for the change in args; None: the full suite. Reasons go to stderr."""
    if not data or data.get("version") != VERSION:
        note(f"full suite: {stale(data, state)[0]} (rebuild: build)")
        return None
    for reason in stale(data, state):
        note(f"the map is stale (rebuild: build): {reason}")
    new = {name for name in state["modules"] if name not in data["modules"]}
    if new:
        note("not in the map yet: " + " ".join(sorted(new)))
    picked, full = affected(data, changes(args))
    if full:
        note("full suite, no test module maps to: " + " ".join(full))
        return None
    explicit = getattr(args, "paths", None) or None
    diff_spec = getattr(args, "diff", None) if not explicit else None
    picked = sorted((picked | new | guards(diff_spec, explicit_paths=explicit)) & set(state["modules"]))
    note(f"{len(picked)} of {len(state['modules'])} modules, {sum(state['modules'][n] for n in picked)} of "
         f"{sum(state['modules'].values())} tests (map built at {data['built_at']})")
    return picked


def core_only(names) -> list[str]:
    """``names`` without the test modules of extensions and plugins."""
    core = {path.stem for path in TESTS.glob("test*.py")}
    kept = sorted(name for name in names if name in core)
    note(f"--core-only: {len(kept)} core modules, {len(set(names)) - len(kept)} of extensions and plugins left out")
    return kept


def select(args) -> int:
    prepare()
    _, state = suite_state()
    picked = choose(args, json.loads(args.map.read_text()) if args.map.exists() else None, state)
    if getattr(args, "core_only", False) and picked is not None:
        picked = core_only(picked)
    print(FULL + "".join(f" -k '{name}.*'" for name in picked) if picked is not None else FULL)
    return 0


def run(args) -> int:
    cache = compiled_cache()
    prepare()
    suites, state = suite_state()
    data = json.loads(args.map.read_text()) if args.map.exists() else None
    picked = None if args.full else choose(args, data, state)
    reasons = stale(data, state) if picked is None else []
    if getattr(args, "core_only", False):
        picked = core_only(list(suites) if picked is None else picked)
    for name, error in sorted(state.get("broken", {}).items()):
        if picked is None or name in picked:
            print(f"cannot import {name} here ({error}): it runs as one error, its cases are not compared with the map",
                  file=sys.stderr)
    if reasons and not args.force:
        print(f"refused: a full run on a stale map ({'; '.join(reasons)}). `build` runs the same tests plus the slow "
              "tier and refreshes the map: run `python3 -B scripts/test_map.py build --why ...` instead and commit "
              "tests/test_map.json (--force runs the full suite anyway)", file=sys.stderr)
        return 2
    entry = ledger_entry(args, "run", "full" if picked is None else picked,
                         slow=os.environ.get("BRIDGE_TESTS_SLOW") == "1")
    done = [] if args.force else [done for done in read_ledger(entry["ledger"]) if covers(done, entry)]
    hit = done[-1] if done else None
    if hit:
        print(f"skipped, this tree already passed: {json.dumps(hit, ensure_ascii=False)} (--force runs anyway)")
        append(entry, {"start": stamp(time.time()), **entry, "result": "skipped", "covered_by": hit["start"]})
        return 0
    selected = list(suites) if picked is None else picked
    jobs = _resolve_jobs(args.jobs)
    opt_lock = bool(os.environ.get(LOCK_ENV, "").strip())
    lock_info = {"command": "run", "modules": len(selected), "jobs": jobs, "why": args.why}
    isolated = bool(getattr(args, "isolated", False))
    with heavy_run_lock(opt_lock, lock_info), test_temp(args.test_tmpdir) as temp:
        start = time.time()
        result, _ = run_retrying(selected, jobs, entry, temp, cache=cache, isolated=isolated)
    return finish(args, entry, result, start)


def __getattr__(name: str):
    if name == "JOBS":
        return test_host.host_limits()[0]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _resolve_jobs(requested: int | None) -> int:
    """Apply host battery/low-power clamping and log when active."""
    default_jobs, slots = test_host.host_limits()
    power = test_host.current_power()
    jobs, reason = test_host.effective_jobs(default_jobs if requested is None else requested, power=power, slots=slots)
    if reason:
        note(reason)
    elif power.on_battery or power.low_power_mode:
        note(f"power-save ({power.describe()}): running with jobs={jobs}, host slots={slots}")
    return jobs


def _can_use_short_tmp() -> bool:
    return Path("/tmp").is_dir() and os.access("/tmp", os.W_OK)


def _is_under_shm(path: Path) -> bool:
    if not tmpfs(SHM):
        return False
    try:
        return path.resolve().is_relative_to(SHM.resolve())
    except OSError:
        return False


def _needs_short_tmp(base: Path) -> bool:
    """Whether per-module TMPDIRs under ``base`` should relocate to a short /tmp/cv-tm-* path."""
    if not _can_use_short_tmp():
        return False
    limit = MAX_SHM_TMPDIR_LEN if _is_under_shm(base) else MAX_MOD_TMPDIR_LEN
    return len(str(base.resolve())) > limit


class Ran(NamedTuple):
    """A test a child ran, back in the parent: ``id()`` the test's (a subtest's test), str the full name."""
    test: str
    shown: str

    def id(self) -> str:
        return self.test

    def __str__(self) -> str:
        return self.shown


def shards(seconds) -> int:
    """How many shards a module that took ``seconds`` last time runs as (see SHARD_SECONDS)."""
    return min(MAX_SHARDS, -(-int(seconds) // SHARD_SECONDS)) if seconds > SHARD_SECONDS else 1


def joined(reports) -> dict:
    """The reports of a module's shards as one; seconds are summed so the next run shards it alike."""
    if len(reports) == 1:
        return reports[0]
    seconds = [report["seconds"] for report in reports]
    return {"ran": sum(report["ran"] for report in reports),
            "lists": {kind: [item for report in reports for item in report["lists"][kind]] for kind in LIST_KINDS},
            "seconds": None if None in seconds else round(sum(seconds), 2),
            "coverage": sorted({line for report in reports for line in report["coverage"]})}


def merged(names, reports) -> unittest.TestResult:
    """The reports of ``names`` as one unittest result, in module order."""
    result = unittest.TestResult()
    for name in names:
        result.testsRun += reports[name]["ran"]
        for kind, items in reports[name]["lists"].items():
            getattr(result, kind).extend(items)
    return result


def failing(report) -> list[str]:
    """The ids of the tests a module's report lists with failures or errors, in order."""
    return [getattr(test, "test_case", test).id() for test, _ in report["lists"]["failures"] + report["lists"]["errors"]]


def start_parent_guard() -> None:
    """Watch inherited parent-liveness pipe fd; if the parent exits/crashes (EOF), kill our own process group."""
    raw = os.environ.pop(PARENT_GUARD_ENV, "")
    if not raw.isdigit():
        return
    fd = int(raw)
    with contextlib.suppress(OSError):
        os.set_inheritable(fd, False)

    def watch():
        try:
            while os.read(fd, 16):
                pass
        except OSError:
            pass
        # Parent closed the write end (normal shutdown after child exit won't reach here; crash/SIGKILL will).
        with contextlib.suppress(OSError):
            os.killpg(os.getpgrp(), signal.SIGKILL)
        os._exit(125)

    threading.Thread(target=watch, name="test-map-parent-guard", daemon=True).start()


def _parse_module_report(name: str, shard: tuple[int, int], out: Path, log: Path,
                         problem: str | None, took: float) -> dict:
    index, count = shard
    lists, ran, running, finished, coverage = {kind: [] for kind in LIST_KINDS}, 0, None, False, []
    for line in out.read_text(errors="replace").splitlines() if out.exists() else ():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if "start" in event:
            ran, running = ran + 1, event["start"]
        elif "kind" in event:
            test = Ran(event["test"], event["shown"])
            lists[event["kind"]].append(test if event["kind"] == "unexpectedSuccesses" else (test, event["text"]))
        elif "done" in event:
            finished, running, coverage = True, None, event.get("coverage", [])
    if not finished or problem:
        tail = log.read_text(errors="replace").splitlines()[-20:] if log.exists() else []
        where = f" in {running}" if running else " outside a test"
        which = f"shard {index + 1}/{count}, " if count > 1 else ""
        text = (f"{name}: no report from its child process ({which}{problem or 'it ended without one'}{where}, "
                f"after {took:.0f} s); its output ends:\n" + "\n".join(tail))
        lists["errors"].append((Ran(running or name, f"{name} ({which}{problem or 'no report'})"), text))
    return {"ran": ran, "lists": lists, "seconds": round(took, 2) if finished and not problem else None,
            "coverage": coverage}


def _should_isolate(name: str, hooks, isolated: bool) -> bool:
    if isolated or hooks is not None or MODULE_TIMEOUT <= 30:
        return True
    if name in ISOLATED_MODULES:
        return True
    return not name.startswith("test_")


class _PersistentWorker:
    """One persistent Python test worker process serving pooled modules sequentially over JSONL stdin/stdout."""

    def __init__(self, worker_id: int, work: Path, cache: Path | None, control):
        self.worker_id = worker_id
        self.work = work
        self.cache = cache
        self.control = control
        self.proc: subprocess.Popen | None = None
        self.guard_w: int | None = None
        self.stderr_handle = None

    def _start(self) -> str | None:
        live, lock, stop, run_token, _ = self.control
        env = {key: value for key, value in os.environ.items() if key != "TEST_MAP_CHILD"}
        env.setdefault("GIT_CONFIG_NOSYSTEM", "1")
        env.setdefault("GIT_CONFIG_GLOBAL", os.devnull)
        env[TEST_RUN_ENV] = run_token
        guard_r, guard_w = os.pipe()
        os.set_inheritable(guard_r, True)
        env[PARENT_GUARD_ENV] = str(guard_r)
        command = [sys.executable, "-B", *(("-X", f"pycache_prefix={self.cache}") if self.cache else ()),
                   str(Path(__file__).resolve()), "worker"]
        err_path = self.work / f"worker-{self.worker_id}.stderr"
        with lock:
            if stop.is_set():
                os.close(guard_r)
                os.close(guard_w)
                raise KeyboardInterrupt("stopped")
            try:
                self.stderr_handle = err_path.open("a")
                self.proc = subprocess.Popen(
                    command, cwd=REPO, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=self.stderr_handle, text=True, bufsize=1, start_new_session=True,
                    pass_fds=(guard_r,))
                live.add(self.proc)
                self.guard_w = guard_w
            except OSError as error:
                os.close(guard_w)
                if self.stderr_handle:
                    self.stderr_handle.close()
                    self.stderr_handle = None
                return f"could not start worker: {error}"
            finally:
                os.close(guard_r)
        return None

    def _kill(self) -> None:
        live, lock, *_ = self.control
        proc = self.proc
        self.proc = None
        if self.guard_w is not None:
            with contextlib.suppress(OSError):
                os.close(self.guard_w)
            self.guard_w = None
        if proc is not None:
            kill_group(proc)
            with contextlib.suppress(OSError):
                if proc.stdin:
                    proc.stdin.close()
                if proc.stdout:
                    proc.stdout.close()
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=5)
            with lock:
                live.discard(proc)
        if self.stderr_handle is not None:
            with contextlib.suppress(OSError):
                self.stderr_handle.close()
            self.stderr_handle = None

    def close(self) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(OSError, ValueError, subprocess.TimeoutExpired):
                assert proc.stdin is not None
                proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                proc.stdin.flush()
                proc.wait(timeout=3)
        self._kill()

    def run_task(self, name: str, shard: tuple[int, int], temp: Path | None) -> dict:
        _, _, stop, run_token, waited = self.control
        index, count = shard
        part = f"{name}.{index + 1}" if count > 1 else name
        out, log = self.work / f"{part}.jsonl", self.work / f"{part}.log"
        scope_token = f"{run_token}:{part}"
        short_id = hashlib.sha256(part.encode()).hexdigest()[:8]
        if temp is not None:
            mod_dir = temp / (short_id if "/cv-tm-" in str(temp) else part)
        else:
            mod_dir = self.work / "t" / short_id
        mod_dir.mkdir(parents=True, exist_ok=True)
        mod_markers = [f"{TEST_SCOPE_ENV}={scope_token}", *dict.fromkeys((str(mod_dir), str(mod_dir.resolve())))]

        def waiting():
            if not waited.is_set():
                waited.set()
                note(f"all {test_host.SLOTS} test slots of this machine are taken (other runs): waiting for one")

        problem = None
        tainted = False
        start = time.time()
        with test_host.slot(waiting, stop.is_set) as slot_number:
            start = time.time()
            if self.proc is None or self.proc.poll() is not None:
                self._kill()
                err = self._start()
                if err:
                    return _parse_module_report(name, shard, out, log, err, time.time() - start)

            req = {"cmd": "run", "module": name, "shard": [index + 1, count] if count > 1 else None,
                   "out": str(out), "log": str(log), "tmpdir": str(mod_dir), "scope": scope_token,
                   "slot": slot_number}
            try:
                assert self.proc is not None and self.proc.stdin is not None and self.proc.stdout is not None
                self.proc.stdin.write(json.dumps(req) + "\n")
                self.proc.stdin.flush()

                reply_box: list[str] = []

                def read_reply():
                    try:
                        assert self.proc is not None and self.proc.stdout is not None
                        reply_box.append(self.proc.stdout.readline())
                    except OSError:
                        reply_box.append("")

                reader = threading.Thread(target=read_reply, daemon=True)
                reader.start()
                reader.join(timeout=MODULE_TIMEOUT)
                if reader.is_alive():
                    problem = f"timed out after {MODULE_TIMEOUT} s"
                    tainted = True
                elif not reply_box or not reply_box[0]:
                    try:
                        code = self.proc.wait(timeout=2) if self.proc.poll() is None else self.proc.returncode
                    except subprocess.TimeoutExpired:
                        code = None
                    problem = (f"exit code {code}" if code and code > 0
                               else f"killed by signal {-code}" if code and code < 0
                               else "worker ended unexpectedly")
                    tainted = True
                else:
                    ack = json.loads(reply_box[0])
                    if ack.get("tainted"):
                        tainted = True
                    if ack.get("error"):
                        problem = ack["error"]
            except (OSError, ValueError) as exc:
                problem = f"worker communication error: {exc}"
                tainted = True
            finally:
                took = time.time() - start
                if tainted or stop.is_set():
                    self._kill()
                    reap_markers(mod_markers)
                elif temp is None:
                    shutil.rmtree(mod_dir, ignore_errors=True)
        return _parse_module_report(name, shard, out, log, problem, took)


def run_modules(names, jobs, entry, temp, hooks=None, cache=None, isolated=False) -> tuple[unittest.TestResult, dict[str, dict]]:
    """Run test modules across persistent workers (pooled) and isolated child processes, ``jobs`` at a time.

    Slowest modules start first (TIMES next to the ledger); modules slower than SHARD_SECONDS split into shards.
    With ``hooks`` (build) or ``isolated=True`` or process-sensitive modules, each runs in its own ``child``.
    """
    times_path = entry["ledger"].parent / TIMES if entry["ledger"] else None
    try:
        times = json.loads(times_path.read_text()) if times_path and times_path.exists() else {}
    except ValueError:
        times = {}
    counts = {name: index for index, name in enumerate(test_modules())}
    est = {name: times.get(name, DEFAULT_SECONDS.get(name, 0)) for name in names}
    split = {name: 1 if (jobs <= 1 or name in NO_SHARD_MODULES) else shards(est[name]) for name in names}
    order = sorted(((name, index) for name in names for index in range(split[name])),
                   key=lambda part: (-est[part[0]] / split[part[0]], -est[part[0]], counts.get(part[0], 0), part[1]))
    work: Path | None = None
    short_tmp: Path | None = None
    run_token = f"test-map-{os.getpid()}-{secrets.token_hex(8)}"
    run_markers = [f"{TEST_RUN_ENV}={run_token}"]
    if temp:
        run_markers.extend(dict.fromkeys((str(temp), str(temp.resolve()))))
    live, lock, stop, waited = set(), threading.Lock(), threading.Event(), threading.Event()
    control = (live, lock, stop, run_token, waited)
    parts: dict[tuple[str, int], dict] = {}
    workers: list[_PersistentWorker] = []
    pool: ThreadPoolExecutor | None = None
    previous = signal.signal(signal.SIGTERM, interrupted) if threading.current_thread() is threading.main_thread() else None

    try:
        work = Path(tempfile.mkdtemp(prefix="test_map-jobs-"))
        need_short = _needs_short_tmp(work) if temp is None else _needs_short_tmp(temp)
        if need_short:
            short_tmp = Path(tempfile.mkdtemp(prefix="cv-tm-", dir="/tmp")).resolve()
            run_markers.extend(dict.fromkeys((str(short_tmp), str(short_tmp.resolve()))))
            if temp is not None:
                temp_resolved = str(temp.resolve())
                note(f"test-tmpdir {temp} is too long ({len(temp_resolved)} chars > {MAX_MOD_TMPDIR_LEN}); "
                     f"using short {short_tmp} for module TMPDIRs to avoid AF_UNIX 104-byte and card path truncation")
        effective_temp = short_tmp if short_tmp is not None else temp

        pooled_tasks = [(name, index) for name, index in order if not _should_isolate(name, hooks, isolated)]

        # Use a unified work queue so threads pick the heaviest next task across both isolated and pooled work,
        # while reusing a per-thread persistent worker whenever a thread runs pooled tasks.
        task_q: queue.Queue[tuple[str, int, bool]] = queue.Queue()
        for name, index in order:
            task_q.put((name, index, _should_isolate(name, hooks, isolated)))

        n_threads = max(1, min(jobs, len(order) or 1))

        def thread_loop(worker_id: int):
            worker = _PersistentWorker(worker_id, work, cache, control) if pooled_tasks else None
            if worker is not None:
                with lock:
                    workers.append(worker)
            try:
                while not stop.is_set():
                    try:
                        name, index, is_iso = task_q.get_nowait()
                    except queue.Empty:
                        break
                    if is_iso or worker is None:
                        rep = run_module(name, (index, split[name]), work, effective_temp, hooks, cache, control)
                    else:
                        rep = worker.run_task(name, (index, split[name]), effective_temp)
                    with lock:
                        parts[(name, index)] = rep
            finally:
                if worker is not None:
                    worker.close()

        pool = ThreadPoolExecutor(n_threads)
        futures = [pool.submit(thread_loop, i) for i in range(n_threads)]
        for future in as_completed(futures):
            future.result()
    except BaseException:
        with lock:
            stop.set()
            for child in list(live):
                kill_group(child)
        if pool is not None:
            pool.shutdown(cancel_futures=True)
        raise
    finally:
        if pool is not None:
            pool.shutdown()
        for w in workers:
            w.close()
        strays = reap_markers(run_markers)
        if strays:
            note(f"reaped {len(strays)} detached test process(es): {' '.join(map(str, strays))}")
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
        if short_tmp is not None:
            shutil.rmtree(short_tmp, ignore_errors=True)

    reports = {name: joined([parts[(name, index)] for index in range(split[name])]) for name in names}
    if times_path:
        times.update((name, report["seconds"]) for name, report in reports.items() if report["seconds"] is not None)
        with contextlib.suppress(OSError):
            times_path.parent.mkdir(parents=True, exist_ok=True)
            times_path.write_text(json.dumps(dict(sorted(times.items())), indent=0) + "\n")
    result = merged(names, reports)
    for flavour, items in (("ERROR", result.errors), ("FAIL", result.failures)):
        for test, text in items:
            print(f"{'=' * 70}\n{flavour}: {test}\n{'-' * 70}\n{text}", file=sys.stderr)
    return result, reports


def run_retrying(names, jobs, entry, temp, hooks=None, cache=None, isolated=False) -> tuple[unittest.TestResult, dict[str, dict]]:
    """run_modules, then retry up to RETRY failed modules once in isolated child processes."""
    result, reports = run_modules(names, jobs, entry, temp, hooks, cache, isolated=isolated)
    failed = [name for name in names if failing(reports[name])]
    if not failed or len(failed) > RETRY:
        return result, reports
    first = {name: failing(reports[name]) for name in failed}
    print(f"retrying the failed module{'s' * (len(failed) > 1)} once (isolated): {' '.join(failed)}", file=sys.stderr)
    _, again = run_modules(failed, jobs, entry, temp, hooks, cache, isolated=True)
    reports.update(again)
    passed = [name for name in failed if not failing(again[name])]
    if passed:
        entry["flaky"] = [test for name in passed for test in first[name]]
        print(f"passed the second time: {' '.join(passed)} (failed the first time: {', '.join(entry['flaky'])})",
              file=sys.stderr)
    return merged(names, reports), reports


def interrupted(*_):
    raise KeyboardInterrupt("SIGTERM")


def kill_group(child) -> None:
    with contextlib.suppress(OSError):
        os.killpg(child.pid, signal.SIGKILL)


def find_marked_pids(markers) -> list[int]:
    """Live non-zombie PIDs whose command line or environment carries any non-empty marker string."""
    needles = tuple(m for m in dict.fromkeys(markers) if m)
    if not needles:
        return []
    exclude = {os.getpid(), os.getppid()}
    found = []
    if Path("/proc").is_dir():
        needles_b = tuple(m.encode("utf-8", "surrogateescape") for m in needles)
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid in exclude:
                continue
            try:
                state = (entry / "stat").read_text().rsplit(")", 1)[1].split()[0]
                if state in "ZX":
                    continue
                blob = (entry / "cmdline").read_bytes() + b"\0" + (entry / "environ").read_bytes()
            except (OSError, IndexError):
                continue
            if any(needle in blob for needle in needles_b):
                found.append(pid)
        return sorted(found)
    try:
        out = subprocess.run(["ps", "eww", "-ax", "-o", "pid=,state=,command="], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        pid, state, cmd = int(parts[0]), parts[1], parts[2]
        if pid in exclude or state.startswith(("Z", "X")):
            continue
        if any(needle in cmd for needle in needles):
            found.append(pid)
    return sorted(found)


def reap_markers(markers) -> list[int]:
    """SIGKILL any detached descendants matching ``markers`` (surviving os.setsid / double-fork)."""
    killed = set()
    for _ in range(3):
        pids = find_marked_pids(markers)
        if not pids:
            break
        for pid in pids:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
                killed.add(pid)
        time.sleep(0.05)
    return sorted(killed)


def run_module(name, shard, work, temp, hooks, cache, control) -> dict:
    """One test module (or shard) in an isolated child process holding a host test slot and parent-liveness pipe."""
    live, lock, stop, run_token, waited = control
    index, count = shard
    part = f"{name}.{index + 1}" if count > 1 else name
    out, log = work / f"{part}.jsonl", work / f"{part}.log"
    scope_token = f"{run_token}:{part}"
    env = {key: value for key, value in os.environ.items() if key != "TEST_MAP_CHILD"}
    env.setdefault("GIT_CONFIG_NOSYSTEM", "1")
    env.setdefault("GIT_CONFIG_GLOBAL", os.devnull)
    env[TEST_RUN_ENV] = run_token
    env[TEST_SCOPE_ENV] = scope_token
    mod_markers = [f"{TEST_SCOPE_ENV}={scope_token}"]
    short_id = hashlib.sha256(part.encode()).hexdigest()[:8]
    if temp:
        mod_dir = temp / (short_id if "/cv-tm-" in str(temp) else part)
        mod_dir.mkdir(exist_ok=True)
        env["TMPDIR"] = str(mod_dir)
        mod_markers.extend(dict.fromkeys((str(mod_dir), str(mod_dir.resolve()))))
    else:
        mod_dir = work / "t" / short_id
        mod_dir.mkdir(parents=True, exist_ok=True)
        env["TMPDIR"] = str(mod_dir)
        mod_markers.extend(dict.fromkeys((str(mod_dir), str(mod_dir.resolve()))))
    command = [sys.executable, "-B", *(("-X", f"pycache_prefix={cache}") if cache else ()),
               str(Path(__file__).resolve()), "child", name, str(out),
               *(("--shard", f"{index + 1}/{count}") if count > 1 else ())]
    if hooks:
        (hooks / name).mkdir(exist_ok=True)
        command += ["--hooks", str(hooks / name)]

    def waiting():
        if not waited.is_set():
            waited.set()
            note(f"all {test_host.SLOTS} test slots of this machine are taken (other runs): waiting for one")

    problem, child_proc, start, took = None, None, time.time(), 0.0
    guard_r, guard_w = os.pipe()
    os.set_inheritable(guard_r, True)
    env[PARENT_GUARD_ENV] = str(guard_r)
    try:
        with test_host.slot(waiting, stop.is_set) as number:
            if number is not None:
                env[test_host.SLOT_ENV] = str(number)
            start = time.time()
            with log.open("w") as sink, lock:
                if stop.is_set():
                    raise KeyboardInterrupt("stopped")
                try:
                    child_proc = subprocess.Popen(
                        command, cwd=REPO, env=env, stdin=subprocess.DEVNULL, stdout=sink,
                        stderr=subprocess.STDOUT, start_new_session=True, pass_fds=(guard_r,))
                    live.add(child_proc)
                except OSError as error:
                    problem = f"could not start: {error}"
            os.close(guard_r)
            guard_r = -1
            try:
                code = child_proc.wait(timeout=MODULE_TIMEOUT) if child_proc else None
                if code:
                    problem = f"exit code {code}" if code > 0 else f"killed by signal {-code}"
            except subprocess.TimeoutExpired:
                problem = f"timed out after {MODULE_TIMEOUT} s"
            finally:
                took = time.time() - start
                if child_proc:
                    kill_group(child_proc)
                    child_proc.wait()
                    with lock:
                        live.discard(child_proc)
                if problem or stop.is_set():
                    reap_markers(mod_markers)
    finally:
        if guard_r >= 0:
            with contextlib.suppress(OSError):
                os.close(guard_r)
        with contextlib.suppress(OSError):
            os.close(guard_w)
        if temp is None:
            shutil.rmtree(mod_dir, ignore_errors=True)
    return _parse_module_report(name, shard, out, log, problem, took)


def _execute_module(module_name: str, out_path: str, shard_spec: tuple[int, int] | None = None,
                    hooks_dir: str | None = None) -> None:
    """Load and run one test module (or shard), streaming JSONL events to out_path."""
    try:
        suite = unittest.defaultTestLoader.loadTestsFromName(module_name)
    except unittest.SkipTest:
        suite = unittest.TestSuite()
    if shard_spec:
        index, count = shard_spec
        cases = sorted(tests(suite), key=lambda test: test.id())
        # Strided (round-robin) slicing distributes heavy TestCase classes evenly across all shards.
        suite = unittest.TestSuite(cases[index - 1::count])
    sink = open(out_path, "a", buffering=1)
    sent = dict.fromkeys(LIST_KINDS, 0)

    def emit(**event) -> None:
        sink.write(json.dumps(event) + "\n")
        sink.flush()

    def flush(result) -> None:
        for kind in LIST_KINDS:
            items = getattr(result, kind)
            for item in items[sent[kind]:]:
                test, text = item if isinstance(item, tuple) else (item, "")
                emit(kind=kind, test=getattr(test, "test_case", test).id(), shown=str(test), text=text)
            sent[kind] = len(items)

    class Streamed(unittest.TestResult):
        def startTest(self, test):
            flush(self)
            super().startTest(test)
            emit(start=test.id())

        def stopTest(self, test):
            super().stopTest(test)
            flush(self)

    ran, names, active = set(), {}, [False]

    def record(path, qualname="") -> None:
        if path not in names:
            names[path] = repo_path(path)
        if names[path]:
            ran.add(names[path] + "\t" + folded(qualname))

    def started(code, _offset):
        if code.co_flags & inspect.CO_NEWLOCALS:
            record(code.co_filename, code.co_qualname)
        return sys.monitoring.DISABLE

    def audited(event, arguments):
        if event == "open" and active[0] and isinstance(arguments[0], (str, os.PathLike)):
            path = os.fspath(arguments[0])
            if isinstance(path, str) and not path.endswith(".py"):
                record(path)

    result, start, mon = Streamed(), time.time(), getattr(sys, "monitoring", None)
    if hooks_dir and mon is None:
        sys.exit("test_map build: recording coverage needs Python 3.12 (sys.monitoring)")
    if hooks_dir:
        os.environ["TEST_MAP_CHILD"] = hooks_dir
        mon.use_tool_id(mon.COVERAGE_ID, "test_map")
        mon.register_callback(mon.COVERAGE_ID, mon.events.PY_START, started)
        sys.addaudithook(audited)
        active[0] = True
        mon.set_events(mon.COVERAGE_ID, mon.events.PY_START)
    try:
        suite.run(result)
    finally:
        active[0] = False
        if hooks_dir:
            mon.set_events(mon.COVERAGE_ID, 0)
    flush(result)
    emit(done=round(time.time() - start, 2), coverage=sorted(ran))
    sink.close()


def child(args) -> int:
    """``child MODULE OUT [--hooks DIR] [--shard I/N]``: run one test module in an isolated process."""
    start_parent_guard()
    test_host.cache_writes(checkouts())
    prepare()
    shard_spec = tuple(int(n) for n in args.shard.split("/")) if args.shard else None
    _execute_module(args.module, args.out, shard_spec=shard_spec, hooks_dir=args.hooks)
    return 0


def worker(_args) -> int:
    """``worker``: persistent test worker reading JSONL module tasks on stdin and replying on stdout."""
    start_parent_guard()
    test_host.cache_writes(checkouts())
    prepare()
    # Keep private protocol handles separate from fd 1/2 and sys.stdout/sys.stderr so test prints or
    # child subprocesses writing to fd 1 can never corrupt JSONL protocol framing.
    proto_in = sys.stdin
    proto_fd = os.dup(1)
    os.set_inheritable(proto_fd, False)
    proto_out = os.fdopen(proto_fd, "w", buffering=1)
    devnull_fd = os.open(os.devnull, os.O_WRONLY)
    os.set_inheritable(devnull_fd, False)
    os.dup2(devnull_fd, 1)
    os.dup2(devnull_fd, 2)
    base_env = os.environ.copy()
    base_sys_path = list(sys.path)
    base_threads = {t.ident for t in threading.enumerate()}
    base_tombstones = {k for k, v in sys.modules.items() if v is None}
    import logging
    base_log_level = logging.getLogger().level

    try:
        for raw in proto_in:
            raw = raw.strip()
            if not raw:
                continue
            try:
                req = json.loads(raw)
            except ValueError:
                break
            if req.get("cmd") == "quit":
                break
            if req.get("cmd") != "run":
                continue
            module_name = req["module"]
            shard_spec = tuple(req["shard"]) if req.get("shard") else None
            out_path = req["out"]
            log_path = req["log"]
            mod_dir = req["tmpdir"]
            scope_token = req["scope"]
            slot_number = req.get("slot")

            tainted = False
            error_msg = None
            saved_out, saved_err = sys.stdout, sys.stderr
            try:
                os.chdir(REPO)
                os.environ["TMPDIR"] = tempfile.tempdir = mod_dir
                os.environ[TEST_SCOPE_ENV] = scope_token
                if slot_number is not None:
                    os.environ[test_host.SLOT_ENV] = str(slot_number)
                with open(log_path, "w") as sink:
                    os.dup2(sink.fileno(), 1)
                    os.dup2(sink.fileno(), 2)
                    sys.stdout = sink
                    sys.stderr = sink
                    try:
                        _execute_module(module_name, out_path, shard_spec=shard_spec, hooks_dir=None)
                    finally:
                        with contextlib.suppress(OSError, ValueError):
                            sys.stdout.flush()
                            sys.stderr.flush()
                        os.dup2(devnull_fd, 1)
                        os.dup2(devnull_fd, 2)
            except BaseException as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                tainted = True
            finally:
                sys.stdout, sys.stderr = saved_out, saved_err
                # Reset process state to clean snapshot between modules.
                with contextlib.suppress(OSError):
                    os.chdir(REPO)
                os.environ.clear()
                os.environ.update(base_env)
                sys.path[:] = base_sys_path
                tempfile.tempdir = None
                logging.getLogger().setLevel(base_log_level)
                # Detect leaked sys.modules None tombstones or fast_json global mutations.
                leaked_tombstones = {k for k, v in sys.modules.items() if v is None} - base_tombstones
                if leaked_tombstones:
                    tainted = True
                fj = sys.modules.get("covey.core.fast_json")
                if fj is not None and getattr(fj, "HAS_ORJSON", False) and getattr(fj, "_orjson", None) is None:
                    tainted = True
                # Clear cached form_transitions warnings if any leaked.
                ft = sys.modules.get("support.form_transitions")
                if ft is not None and hasattr(ft, "found"):
                    with contextlib.suppress(Exception):
                        if ft.found:
                            tainted = True
                            ft.found.clear()
                # If the module left behind any non-daemon thread, taint this worker so parent recycles it.
                lingering = [t for t in threading.enumerate()
                             if t.ident not in base_threads and t.is_alive() and not t.daemon]
                if lingering:
                    tainted = True
            proto_out.write(json.dumps({"done": True, "tainted": tainted, "error": error_msg}) + "\n")
            proto_out.flush()
            if tainted:
                break
    finally:
        with contextlib.suppress(OSError):
            os.close(devnull_fd)
        with contextlib.suppress(OSError):
            proto_out.close()
    return 0


def checkouts() -> list[Path]:
    """This checkout and those of the enabled extensions."""
    found = [REPO]
    for directory in extensions.search_path():
        path = Path(directory).resolve()
        found.append(path.parent if path.name == extensions.DEFAULT_DIR else path)
    return found


def compiled_cache() -> Path | None:
    """The children's compiled-file cache (Linux tmpfs only; None on macOS)."""
    cache = test_host.pyc_cache(REPO)
    if cache:
        test_host.seed(cache, checkouts())
        note(f"compiled files of the test processes in {cache} (scripts/test_host.py)")
    return cache


def tmpfs(path) -> bool:
    try:
        return any(line.split()[1:3] == [str(path), "tmpfs"] for line in Path("/proc/mounts").read_text().splitlines())
    except OSError:
        return False


def heavy_lock_path() -> Path | None:
    """Host-wide per-user advisory lock for heavy runs (opt-in via TEST_MAP_LOCK); None when disabled."""
    value = os.environ.get(LOCK_ENV, "").strip()
    if value.lower() in ("none", "0", "false"):
        return None
    if value:
        return Path(value)
    base = Path(os.environ["XDG_RUNTIME_DIR"]) if os.environ.get("XDG_RUNTIME_DIR") else Path("/tmp")
    return base / f"covey-test-map-heavy-{os.getuid()}.lock"


def describe_lock_holder(fd: int) -> str:
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        raw = os.read(fd, 8192).decode("utf-8", "replace").strip()
        info = json.loads(raw) if raw else {}
    except (OSError, ValueError):
        return "holder unknown"
    if not isinstance(info, dict) or not info:
        return "holder unknown"
    parts = [f"{k}={info[k]}" for k in ("pid", "command", "modules", "jobs", "repo", "why", "started") if info.get(k) not in (None, "")]
    return ", ".join(parts) or "holder unknown"


@contextlib.contextmanager
def heavy_run_lock(enabled: bool, info: dict):
    """Serialize heavy runs on the same host via kernel flock when enabled."""
    if not enabled or fcntl is None:
        yield
        return
    path = heavy_lock_path()
    if path is None:
        yield
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        note(f"heavy-run lock unavailable at {path}: {exc}")
        yield
        return
    locked = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except BlockingIOError:
            waited_start = time.monotonic()
            note(f"waiting for another heavy test_map run to finish ({describe_lock_holder(fd)}); "
                 f"set {LOCK_ENV}=none to bypass")
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
            note(f"acquired heavy test_map lock after {time.monotonic() - waited_start:.1f} s")
        payload = json.dumps({"pid": os.getpid(), "repo": str(REPO), **info, "started": stamp(time.time())},
                             ensure_ascii=False) + "\n"
        with contextlib.suppress(OSError):
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, payload.encode("utf-8"))
        yield
    finally:
        if locked:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)


@contextlib.contextmanager
def test_temp(value):
    """TMPDIR and tempfile point at a fresh directory for this run's test temp files; removed after."""
    base = value or os.environ.get("BRIDGE_TEST_TMPDIR") or ""
    if base == "inherit" or (not base and not (tmpfs(SHM) and os.access(SHM, os.W_OK))):
        yield None
        return
    previous = tempfile.gettempdir()
    saved = {name: os.environ.get(name) for name in ("TMPDIR", "BRIDGE_TEST_EXEC_TMPDIR")}
    path = Path(tempfile.mkdtemp(prefix=f"bridge-tests-{os.getuid()}-", dir=base or SHM))
    os.environ["TMPDIR"] = tempfile.tempdir = str(path)
    os.environ["BRIDGE_TEST_EXEC_TMPDIR"] = saved["BRIDGE_TEST_EXEC_TMPDIR"] or previous
    note(f"test temp files in {path} (removed afterwards); files to execute in {os.environ['BRIDGE_TEST_EXEC_TMPDIR']}")
    try:
        yield path
    finally:
        tempfile.tempdir = previous
        for name, old in saved.items():
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        shutil.rmtree(path, ignore_errors=True)


def _configured_data_home() -> Path | None:
    """Explicit COVEY_DATA_HOME / LARK_BRIDGE_DATA_HOME when safe for persistent ledger storage (even under $HOME on macOS)."""
    raw = (os.environ.get("COVEY_DATA_HOME") or os.environ.get("LARK_BRIDGE_DATA_HOME") or "").strip()
    if not raw:
        return None
    expanded = Path(raw).expanduser()
    if not expanded.is_absolute():
        return None
    candidate = Path(os.path.abspath(expanded))
    resolved = candidate.resolve()
    home, home_res = Path.home().absolute(), Path.home().resolve()
    if candidate == home or resolved == home_res:
        return None
    never = (REPO, *SYSTEM_TEMP_ROOTS)
    for root in (home, *never):
        for base in (root, root.resolve()):
            if base.is_relative_to(candidate) or base.is_relative_to(resolved):
                return None
    if any(place.is_relative_to(base) for place in (candidate, resolved)
           for root in never for base in (root, root.resolve())):
        return None
    return candidate


def ledger_path(value) -> Path | None:
    """--ledger, $BRIDGE_TEST_LEDGER, test-ledger.jsonl next to $TMPDIR, or $COVEY_DATA_HOME/test-ledger.jsonl.

    Never inside the repo, system temp (/tmp, /var/tmp, /dev/shm), or $HOME outside an explicit COVEY_DATA_HOME."""
    data_home = _configured_data_home()
    home_roots = {Path.home().absolute(), Path.home().resolve()}
    non_home_forbidden = tuple(
        root for root in FORBIDDEN
        if root.absolute() not in home_roots and root.resolve() not in home_roots
    )
    home_forbidden = len(non_home_forbidden) < len(FORBIDDEN)

    def _in_any(place: Path, roots) -> bool:
        return any(place.is_relative_to(base) for root in roots for base in (root, root.resolve()))

    def allowed(path: Path) -> bool:
        resolved = path.resolve()
        if _in_any(path, (REPO,)) or _in_any(resolved, (REPO,)):
            return False
        if _in_any(path, non_home_forbidden) or _in_any(resolved, non_home_forbidden):
            return False
        if data_home is not None:
            dh_bases = (data_home, data_home.resolve())
            if all(any(place.is_relative_to(base) for base in dh_bases) for place in (path, resolved)):
                return True
        if home_forbidden and (_in_any(path, (Path.home(),)) or _in_any(resolved, (Path.home(),))):
            return False
        return True

    value = value or os.environ.get("BRIDGE_TEST_LEDGER")
    if not value and os.environ.get("TMPDIR"):
        tmp_dir = Path(os.path.abspath(os.environ["TMPDIR"]))
        tmp_candidate = tmp_dir.parent / "test-ledger.jsonl"
        if allowed(tmp_dir) and allowed(tmp_candidate):
            value = str(tmp_candidate)
    if not value and data_home is not None:
        value = str(data_home / "test-ledger.jsonl")
    path = Path(os.path.abspath(Path(value).expanduser())) if value else None
    return path if path and allowed(path) else None


def ledger_entry(args, command, scope, slow) -> dict:
    path = ledger_path(args.ledger)
    if path is None:
        note("no ledger: set BRIDGE_TEST_LEDGER, COVEY_DATA_HOME, or a TMPDIR outside the repo, $HOME and /tmp "
             "to log runs and skip repeats")
    return {"why": args.why, "command": command, "scope": scope, "slow": slow,
            "head": git("rev-parse", "--short", "HEAD").strip(), "tree": fingerprint(), "ledger": path}


def fingerprint() -> str:
    """Hash of the content under DIRS and DOCS, not of HEAD: committing the tested tree keeps it."""
    blobs = {}
    for line in git("ls-tree", "-r", "HEAD", "--", *DIRS, *DOCS).splitlines():
        meta, path = line.split("\t", 1)
        blobs[path] = meta.split()[2]
    changed = (git("diff", "--name-only", "HEAD", "--", *DIRS, *DOCS).splitlines()
               + git("ls-files", "--others", "--exclude-standard", "--", *DIRS, *DOCS).splitlines())
    present = [path for path in changed if (REPO / path).is_file()]
    for path in changed:
        blobs.pop(path, None)
    if present:
        blobs.update(zip(present, git("hash-object", "--stdin-paths", stdin="\n".join(present) + "\n").split()))
    return digest(f"{path} {blob}" for path, blob in sorted(blobs.items()) if path not in UNREAD)


def covers(done, wanted) -> bool:
    """Did the passing run ``done``, on the same content, run every test ``wanted`` runs?"""
    whole = done.get("scope") in ("full", "build")
    return (done.get("result") == "pass" and done.get("tree") == wanted["tree"]
            and (done.get("slow") or not wanted["slow"])
            and (wanted["command"] == "run" or done.get("command") == "build")
            and (whole or (wanted["scope"] not in ("full", "build") and set(wanted["scope"]) <= set(done["scope"]))))


def read_ledger(path) -> list[dict]:
    entries = []
    for line in path.read_text().splitlines() if path and path.exists() else ():
        try:
            entries.append(json.loads(line))
        except ValueError:
            pass
    return entries


def stamp(when) -> str:
    return datetime.fromtimestamp(when, timezone.utc).astimezone().isoformat(timespec="seconds")


def append(entry, record) -> None:
    if entry["ledger"]:
        record = {key: value for key, value in record.items() if key != "ledger"}
        entry["ledger"].parent.mkdir(parents=True, exist_ok=True)
        with entry["ledger"].open("a") as ledger:
            ledger.write(json.dumps(record, ensure_ascii=False) + "\n")


def failed_ids(result) -> list[str]:
    """The ids of the tests with failures or errors, in order, FAILED at most."""
    found = []
    for test, _ in result.failures + result.errors:
        name = getattr(test, "test_case", test).id()
        if name not in found:
            found.append(name)
    return found[:FAILED]


def finish(args, entry, result, start) -> int:
    end, ok, failed = time.time(), result.wasSuccessful(), failed_ids(result)
    append(entry, {"start": stamp(start), "end": stamp(end), "seconds": round(end - start, 1), **entry,
                   "ran": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
                   "skipped": len(result.skipped), "result": "pass" if ok else "fail",
                   **({"failed": failed} if failed else {})})
    scope = entry["scope"] if isinstance(entry["scope"], str) else f"{len(entry['scope'])} modules"
    print(f"{entry['command']} {scope}: ran {result.testsRun} tests in {end - start:.0f}s, failures "
          f"{len(result.failures)}, errors {len(result.errors)}, skipped {len(result.skipped)}: "
          f"{'pass' if ok else 'FAIL'}; ledger {entry['ledger'] or '-'}")
    return 0 if ok else 1


def flaky(args) -> int:
    """Per test id the ledger's runs name in ``failed`` or ``flaky``, most often first."""
    path = ledger_path(args.ledger)
    if path is None or not path.exists():
        note(f"no ledger{f' at {path}' if path else ''}: set --ledger or BRIDGE_TEST_LEDGER (or a TMPDIR outside "
             "the repo, $HOME and /tmp)")
        return 2
    runs = [entry for entry in read_ledger(path) if entry.get("result") == "fail" or entry.get("flaky")]
    found: dict[str, dict] = {}
    for order, entry in enumerate(runs):
        for test in [*(entry.get("failed") or () if entry.get("result") == "fail" else ()), *(entry.get("flaky") or ())]:
            seen = found.setdefault(test, {"count": 0, "heads": []})
            seen.update(count=seen["count"] + 1, last=entry.get("start", "?"), order=order)
            if entry.get("head") and entry["head"] not in seen["heads"]:
                seen["heads"].append(entry["head"])
    unnamed = sum("failed" not in entry and not entry.get("flaky") for entry in runs)
    print(f"{path}: {len(runs)} failed runs" + (f" ({unnamed} logged before the ledger named tests)" if unnamed else "")
          + f", {len(found)} tests named")
    for test, seen in sorted(found.items(), key=lambda item: (-item[1]["count"], -item[1]["order"], item[0])):
        heads = seen["heads"]
        shown = " ".join(heads[-6:]) + (f" and {len(heads) - 6} more" if len(heads) > 6 else "")
        print(f"{seen['count']:4}  last {seen['last']}  {test}  (at {shown or '?'})")
    return 0


def dotted_name(node) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = dotted_name(node.value)
        return f"{head}.{node.attr}" if head else None
    return None


def named_module(node, modules) -> str | None:
    if isinstance(node, ast.Call) and (dotted_name(node.func) or "").endswith("import_module") and node.args:
        arg = node.args[0]
    elif isinstance(node, ast.Subscript) and dotted_name(node.value) == "sys.modules":
        arg = node.slice
    else:
        return None
    return arg.value if isinstance(arg, ast.Constant) and arg.value in modules else None


def module_aliases(tree, modules) -> dict[str, set[str]]:
    names = defaultdict(set)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname and alias.name in modules:
                    names[alias.asname].add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                if f"{node.module}.{alias.name}" in modules:
                    names[alias.asname or alias.name].add(f"{node.module}.{alias.name}")
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            found = named_module(node.value, modules)
            if found:
                names[node.targets[0].id].add(found)
    return names


def module_objects(node, aliases, modules) -> set[str]:
    found = named_module(node, modules)
    if found:
        return {found}
    name = dotted_name(node)
    if not name:
        return set()
    head, _, rest = name.partition(".")
    result = {name} & modules
    result |= {full for base in aliases.get(head, ()) for full in [base + (f".{rest}" if rest else "")] if full in modules}
    return result


def split_target(target, modules) -> tuple[str, str] | None:
    if target in modules:
        return None
    parts = target.split(".")
    for end in range(len(parts) - 1, 0, -1):
        if ".".join(parts[:end]) in modules:
            return ".".join(parts[:end]), ".".join(parts[end:])
    return None


def leading_text(node) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        text = ""
        for part in node.values:
            if not isinstance(part, ast.Constant):
                break
            text += part.value
        return text
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return leading_text(node.left)
    return None


def patch_sites(module, sources, modules) -> list[tuple[str, int, str, str, str]]:
    found = []
    leaf = module.rsplit(".", 1)[-1]
    parent_prefix = module.rsplit(".", 1)[0] + "." if "." in module else ""
    for path, text in sorted(sources.items()):
        if leaf not in text and (not parent_prefix or parent_prefix not in text) and module not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        aliases = module_aliases(tree, modules)
        used = set()

        def ours(node):
            return module in module_objects(node, aliases, modules)

        def by_string(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                split = split_target(node.value, modules)
                if split and split[0] == module:
                    used.add(id(node))
                    return split[1]
            return None

        def by_dynamic(node):
            start = leading_text(node)
            if not start or "." not in start:
                return None
            complete = start.rsplit(".", 1)[0]
            owner = complete if complete in modules else (split_target(complete, modules) or (None,))[0]
            if not (module.startswith(start) or owner == module):
                return None
            used.update(id(inner) for inner in ast.walk(node))
            return ast.unparse(node)

        def visit(node, where):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = f"{where}.{node.name}" if where else node.name
                for child in [*node.decorator_list, *node.body]:
                    visit(child, inner)
                return
            hits = []
            if isinstance(node, ast.Call):
                func = dotted_name(node.func) or ""
                last = func.rsplit(".", 1)[-1]
                args = node.args
                first = args[0] if args else None
                second = args[1].value if len(args) > 1 and isinstance(args[1], ast.Constant) else None
                if last == "patch" and first is not None:
                    name = by_string(first)
                    hits += [("patch", name)] if name else []
                elif func.endswith("patch.object") and first is not None and ours(first) and len(args) > 1:
                    hits.append(("patch.object", second) if isinstance(second, str) else ("dynamic", ast.unparse(args[1])))
                elif func.endswith("patch.multiple") and first is not None:
                    if ours(first) or (isinstance(first, ast.Constant) and first.value == module):
                        used.add(id(first))
                        hits += [("patch.multiple", keyword.arg) if keyword.arg else
                                 ("dynamic", f"**{ast.unparse(keyword.value)}") for keyword in node.keywords]
                elif func.endswith("patch.dict") and first is not None:
                    name = by_string(first)
                    if not name and isinstance(first, ast.Attribute) and ours(first.value):
                        name = first.attr
                    hits += [("patch.dict", name)] if name else []
                elif last == "setattr" and first is not None:
                    name = by_string(first)
                    if not name and ours(first) and len(args) > 1:
                        name = second if isinstance(second, str) else None
                        hits += [] if name else [("dynamic", ast.unparse(args[1]))]
                    hits += [("setattr", name)] if name else []
            elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if isinstance(target, ast.Attribute) and ours(target.value):
                        hits.append(("assign", target.attr))
            elif isinstance(node, ast.Constant) and id(node) not in used:
                name = by_string(node)
                hits += [("string", name)] if name else []
            elif isinstance(node, (ast.JoinedStr, ast.BinOp)) and id(node) not in used:
                name = by_dynamic(node)
                hits += [("dynamic", name)] if name else []
            for kind, name in hits:
                found.append((path, node.lineno, kind, name, where or "<module>"))
            for child in ast.iter_child_nodes(node):
                visit(child, where)

        visit(tree, "")
    return sorted(found)


def patches(args) -> int:
    files = [path for folder in ("covey", "tests/support") for path in (REPO / folder).rglob("*.py")
             if "__pycache__" not in path.parts]
    modules = {module_of(str(path.relative_to(REPO))) for path in files} - {None}
    wanted = args.module
    if wanted.endswith(".py"):
        wanted = module_of(os.path.relpath(os.path.abspath(wanted), REPO)) or wanted
    if wanted not in modules and f"covey.{wanted}" in modules:
        wanted = f"covey.{wanted}"
    if wanted not in modules:
        note(f"{args.module}: not a module under covey/ or tests/support/")
        return 2
    sources = {str(path.relative_to(REPO)): path.read_text() for path in
               [*TESTS.glob("test*.py"), *(TESTS / "support").rglob("*.py")] if "__pycache__" not in path.parts}
    sites = patch_sites(wanted, sources, modules)
    for path, line, kind, name, where in sites:
        print(f"{path}:{line}  {kind}  {name}  ({where})")
    print(f"{len(sites)} places in {len({site[0] for site in sites})} files patch names of {wanted}")
    return 0


def test_methods(text) -> dict[str, str]:
    lines = text.splitlines()
    try:
        found = definitions(text)
    except SyntaxError:
        return {}
    return {name: "\n".join(lines[first - 1:last]) for first, last, name, function in found
            if function and "." in name and "<locals>" not in name and name.rsplit(".", 1)[1].startswith("test")}


def new_tests(old, new) -> list[str]:
    before = test_methods(old)
    return [name for name, text in test_methods(new).items() if before.get(name) != text]


def first_line(text) -> str:
    block = text.rsplit("Traceback (most recent call last):", 1)[-1]
    found = [line for line in block.splitlines() if line.strip() and not line[0].isspace()]
    return (found or text.strip().splitlines() or ["?"])[0][:300]


def proof_tree(rev, target) -> None:
    for path in git("ls-files", "--cached", "--others", "--exclude-standard", "-z").split("\0"):
        if path and not path.startswith(("covey/", "bin/")) and (REPO / path).is_file():
            (target / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / path, target / path)
    present = git("ls-tree", "--name-only", rev, "--", "covey", "bin").split()
    if present:
        archive = subprocess.run(["git", "archive", rev, *present], cwd=REPO, capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(target)], input=archive, check=True)
    identity = ["-c", "user.name=prove", "-c", "user.email=prove@localhost", "-c", "commit.gpgsign=false"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--no-verify", "-m", f"prove on {rev}"]):
        subprocess.run(["git", *identity, *command], cwd=target, capture_output=True, check=True)


def prove_module(target, module, wanted, temp=None, run_token=None) -> dict[str, tuple[str, str]]:
    out, log = target / f"prove-{module}.json", target / f"prove-{module}.log"
    run_token = run_token or f"test-map-prove-{os.getpid()}-{secrets.token_hex(8)}"
    scope_token = f"{run_token}:{module}"
    env = {**os.environ, "PYTHONPATH": str(target), TEST_RUN_ENV: run_token, TEST_SCOPE_ENV: scope_token}
    mod_markers = [f"{TEST_SCOPE_ENV}={scope_token}"]
    if temp:
        mod_dir = temp / module
        mod_dir.mkdir(exist_ok=True)
        env["TMPDIR"] = str(mod_dir)
        mod_markers.extend(dict.fromkeys((str(mod_dir), str(mod_dir.resolve()))))
    child_proc = None
    timed_out = False
    try:
        with log.open("w") as sink:
            child_proc = subprocess.Popen([sys.executable, "-B", "-c", PROVE_CHILD, module, str(out), *wanted],
                                          cwd=target / "tests", env=env, stdin=subprocess.DEVNULL, stdout=sink,
                                          stderr=subprocess.STDOUT, start_new_session=True)
            child_proc.wait(timeout=PROVE_TIMEOUT)
        report = json.loads(out.read_text())
    except subprocess.TimeoutExpired:
        timed_out = True
        return {f"{module}.{name}": ("fail", f"timed out after {PROVE_TIMEOUT} s") for name in wanted}
    except (OSError, ValueError):
        tail = log.read_text(errors="replace").strip().splitlines()[-1:] if log.exists() else []
        return {f"{module}.{name}": ("fail", f"no report from the child: {tail[0] if tail else '?'}")
                for name in wanted}
    finally:
        if child_proc:
            kill_group(child_proc)
            child_proc.wait()
        if timed_out:
            reap_markers(mod_markers)
    if "import" in report:
        return {f"{module}.{name}": ("fail", first_line(report["import"])) for name in wanted}
    fixture = first_line(report["fixtures"][0][1]) if report["fixtures"] else ""
    found = {}
    for test in report["picked"]:
        if test in report["skipped"]:
            found[test] = ("skip", report["skipped"][test])
        elif test not in report["tests"]:
            found[test] = ("fail", fixture or "not run")
        elif report["tests"][test]:
            found[test] = ("fail", first_line(report["tests"][test]))
        else:
            found[test] = ("pass", "")
    found.update({f"{module}.{name}": ("missing", "not loaded as a test") for name in report["missing"]})
    return found


def prove(args) -> int:
    base = git("rev-parse", "--short", args.base).strip()
    picked = {}
    for module in test_modules():
        path = f"tests/{module}.py"
        names = [name for name in new_tests(source(args.base, path), source(None, path))
                 if not args.tests or any(f"{module}.{name}".startswith(test) for test in args.tests)]
        if names:
            picked[module] = names
    count = sum(map(len, picked.values()))
    if not count:
        print(f"prove: no test added or changed since {base}" + (f" among {' '.join(args.tests)}" if args.tests else ""))
        return 2
    target = Path(tempfile.mkdtemp(prefix="bridge-prove-"))
    run_token = f"test-map-prove-{os.getpid()}-{secrets.token_hex(8)}"
    run_markers = [f"{TEST_RUN_ENV}={run_token}", *dict.fromkeys((str(target), str(target.resolve())))]
    previous = signal.signal(signal.SIGTERM, interrupted) if threading.current_thread() is threading.main_thread() else None
    try:
        proof_tree(args.base, target)
        print(f"prove: {count} tests added or changed since {base} in {len(picked)} modules, on {base}'s "
              f"covey/ and bin/ in {target}", flush=True)
        with test_temp(args.test_tmpdir) as temp:
            short_prove: Path | None = None
            try:
                if temp is not None:
                    run_markers.extend(dict.fromkeys((str(temp), str(temp.resolve()))))
                    if _needs_short_tmp(temp):
                        short_prove = Path(tempfile.mkdtemp(prefix="cv-tm-", dir="/tmp")).resolve()
                        run_markers.extend(dict.fromkeys((str(short_prove), str(short_prove.resolve()))))
                eff_temp = short_prove if short_prove is not None else temp
                jobs = _resolve_jobs(args.jobs)
                with ThreadPoolExecutor(max(1, jobs)) as pool:
                    reports = list(pool.map(lambda item: prove_module(target, *item, temp=eff_temp, run_token=run_token),
                                            picked.items()))
            finally:
                if short_prove is not None:
                    shutil.rmtree(short_prove, ignore_errors=True)
    finally:
        strays = reap_markers(run_markers)
        if strays:
            note(f"reaped {len(strays)} detached prove process(es): {' '.join(map(str, strays))}")
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
        if not args.keep:
            shutil.rmtree(target, ignore_errors=True)
    results = {test: outcome for report in reports for test, outcome in report.items()}
    for test, (state, line) in sorted(results.items()):
        print(f"{state:7}  {test}" + (f"  {line.replace(str(target) + '/', '')}" if line else ""))
    held = sorted(test for test, (state, _) in results.items() if state != "fail")
    print(f"{len(results) - len(held)} of {len(results)} fail on {base}"
          + (f"; not failing there: {' '.join(held)}" if held else "") + (f"; kept {target}" if args.keep else ""))
    return 1 if held else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--map", type=Path, default=MAP, help="the map file (default: tests/test_map.json)")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="run the modules a change can affect, or --full, and log the run")
    build_parser = commands.add_parser("build", help="record what each test module runs (incl. the slow tier)")
    select_parser = commands.add_parser("select", help="print the command that runs the modules a change can affect")
    flaky_parser = commands.add_parser("flaky", help="the tests the ledger's failed runs name, most often first")
    flaky_parser.set_defaults(paths=[])
    prove_parser = commands.add_parser("prove", help="run the tests added or changed since --base on its source")
    prove_parser.add_argument("--base", required=True, metavar="REV", help="the commit whose covey/ and bin/ to run on")
    prove_parser.add_argument("--jobs", type=int, default=4, help="test modules run at once (default: 4)")
    prove_parser.add_argument("--keep", action="store_true", help="keep the copied tree and the module logs")
    prove_parser.add_argument("tests", nargs="*", help="only the ids starting with one of these (test_x, test_x.Class)")
    prove_parser.set_defaults(paths=[])
    patches_parser = commands.add_parser("patches", help="list the tests that patch a module's names by its import path")
    patches_parser.add_argument("module", help="covey.app.detached, app.detached or covey/app/detached.py")
    patches_parser.set_defaults(paths=[])
    child_parser = commands.add_parser("child", help="internal: one test module in this process, for run and build")
    child_parser.add_argument("module")
    child_parser.add_argument("out", help="JSON lines file to append to")
    child_parser.add_argument("--hooks", help="build: record what the module runs; its child processes report here")
    child_parser.add_argument("--shard", metavar="I/N", help="run the I-th of N parts of its tests (in id order)")
    child_parser.set_defaults(paths=[])
    worker_parser = commands.add_parser("worker", help="internal: persistent test worker process")
    worker_parser.set_defaults(paths=[])
    for sub in (run_parser, build_parser):
        sub.add_argument("--jobs", type=int, default=None, help="test modules run at once (default: host auto)")
        sub.add_argument("--why", help="what this run checks (goes to the ledger)")
        sub.add_argument("--force", action="store_true", help="run even if the ledger says it is not needed or the map is stale")
    for sub in (run_parser, build_parser, prove_parser):
        sub.add_argument("--test-tmpdir", metavar="DIR", help="base for test temp files (default: $BRIDGE_TEST_TMPDIR, else /dev/shm when it is a tmpfs; inherit: $TMPDIR)")
    for sub in (run_parser, build_parser, flaky_parser):
        sub.add_argument("--ledger", help="ledger file (default: $BRIDGE_TEST_LEDGER, else next to $TMPDIR)")
    run_parser.add_argument("--full", action="store_true", help="the whole default tier")
    run_parser.add_argument("--isolated", action="store_true", help="run every test module in its own fresh child process")
    for sub in (run_parser, select_parser):
        sub.add_argument("--core-only", action="store_true",
                         help="only the core's tests/ modules, not those of extensions and plugins")
        sub.add_argument("--diff", metavar="REV", help="compare with REV (REV..REV2: two commits) instead of HEAD")
        sub.add_argument("paths", nargs="*", help="changed paths instead of git (the whole file counts)")
    build_parser.add_argument("paths", nargs="*", help="test modules to refresh (default: all, when the map is stale)")
    args = parser.parse_args()
    if args.command == "run" and args.full and (args.diff or args.paths):
        parser.error("--full takes no --diff or paths")
    args.paths = [os.path.abspath(path) for path in args.paths]
    args.map = args.map.absolute()
    return {"run": run, "build": build, "select": select, "flaky": flaky, "prove": prove,
            "patches": patches, "child": child, "worker": worker}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
