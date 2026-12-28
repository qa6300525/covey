#!/usr/bin/env python3
"""Anti-entropy hard gates and zero-regression verification entrypoint.

Enforces three machine-checked gates for repository evolution:
1. Zero new resident processes or daemon threads (AST scan + runtime worker_targets).
2. Non-increasing default prompt injection byte budgets across ordinary topic, butler, and lead turns.
3. Zero-regression replay and unit test verification via golden_trace.py and test_map.py.

Usage:
    python3 -B scripts/refinement_gate.py measure [--json]
    python3 -B scripts/refinement_gate.py check [--diff REV] [--why TEXT] [--skip-map-run] [--skip-pyflakes]
    python3 -B scripts/refinement_gate.py replay-baseline --out DIR [--jobs N] MODULE [MODULE ...]
    python3 -B scripts/refinement_gate.py replay-verify --out DIR [--jobs N] [--op] MODULE [MODULE ...]
"""
from __future__ import annotations

import argparse
import ast
import dataclasses
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "covey"
BIN = REPO / "bin"
BASELINE_PATH = REPO / "tests" / "golden" / "anti_entropy_gates.json"

# Resident service scripts under bin/ that run as long-lived daemons or stdio servers.
RESIDENT_BIN_ENTRIES = (
    "covey_bridge.py",
    "covey_browser.py",
    "covey_browser_mcp.py",
    "covey_butler_mcp.py",
    "covey_feishu_web.py",
    "covey_memguard.py",
    "covey_service.py",
)

# Modules allowed to spawn long-lived detached resident processes (scanned for Popen with start_new_session=True
# or service supervision spawns).
RESIDENT_PROCESS_MODULES = (
    "covey/service/boot.py",
    "covey/service/browser_host.py",
    "covey/service/manager.py",
    "covey/service/memguard.py",
    "covey/feishu/web_service.py",
    "covey/core/node_agent.py",
)

SUPERVISED_CALLS = frozenset({"supervised", "Worker", "serve_thread"})
FORBIDDEN_CONCURRENCY_CALLS = frozenset({"Process", "ProcessPoolExecutor", "start_new_thread"})
RESIDENT_TARGET_NAMES = frozenset({"serve_forever", "keep_log", "supervise", "serve", "health_server"})
ALLOWED_PYFLAKES_WARNINGS = 2  # Intentional unused imports documented in AGENTS.md.
REAL_DIFF_RE = re.compile(r"^real differences:\s*(\d+)\s*$", re.M)


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _call_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


def _has_loop_or_serve(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.While):
            return True
        if isinstance(child, ast.Call):
            fn = _call_name(child.func)
            tail = fn.split(".")[-1]
            if tail in ("serve_forever", "keep_log", "supervise") or fn in ("serve", "boot.serve"):
                return True
    return False


def _collect_defs(tree: ast.AST) -> dict[str, ast.AST]:
    defs: dict[str, ast.AST] = {}
    stack: list[str] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.append(node.name)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defs[".".join(stack)] = node
                defs.setdefault(node.name, node)
            for child in ast.iter_child_nodes(node):
                visit(child)
            stack.pop()
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return defs


def _iter_python_sources(repo: Path = REPO) -> list[tuple[str, str]]:
    sources: list[tuple[str, str]] = []
    for folder in (repo / "covey", repo / "bin"):
        if not folder.is_dir():
            continue
        pattern = "*.py" if folder.name == "bin" else "**/*.py"
        for path in sorted(folder.glob(pattern)):
            if "__pycache__" in path.parts or not path.is_file():
                continue
            sources.append((path.relative_to(repo).as_posix(), path.read_text(encoding="utf-8")))
    return sources


def scan_resident_concurrency(sources: list[tuple[str, str]]) -> dict:
    """Scan Python sources for resident thread providers, supervised workers, daemon loops, and resident spawners."""
    thread_providers: list[str] = []
    supervised_workers: list[str] = []
    daemon_loop_threads: list[str] = []
    forbidden_primitives: list[str] = []
    resident_process_spawners: list[str] = []

    for rel, source in sources:
        tree = ast.parse(source, filename=rel)
        defs = _collect_defs(tree)
        stack: list[str] = []
        is_proc_module = rel in RESIDENT_PROCESS_MODULES

        def visit(node: ast.AST) -> None:
            scoped = isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            if scoped:
                stack.append(node.name)
            if isinstance(node, ast.FunctionDef) and node.name == "threads":
                owner = ".".join(stack[:-1]) or "<module>"
                thread_providers.append(f"{rel}::{owner}")
            if isinstance(node, ast.Call):
                fn = _call_name(node.func)
                tail = fn.split(".")[-1]
                scope = ".".join(stack) or "<module>"
                if tail in FORBIDDEN_CONCURRENCY_CALLS:
                    forbidden_primitives.append(f"{rel}::{scope}::{tail}")
                elif tail in SUPERVISED_CALLS:
                    supervised_workers.append(f"{rel}::{scope}::{tail}")
                elif tail == "Thread":
                    target_expr = ""
                    for kw in node.keywords:
                        if kw.arg == "target":
                            target_expr = ast.unparse(kw.value)
                    if not target_expr and len(node.args) >= 2:
                        target_expr = ast.unparse(node.args[1])
                    t_tail = target_expr.split(".")[-1]
                    is_resident = t_tail in RESIDENT_TARGET_NAMES
                    if not is_resident and t_tail:
                        cls = stack[0] if stack else ""
                        cand = None
                        for candidate_key in (f"{cls}.{t_tail}", ".".join([*stack, t_tail]), t_tail):
                            if candidate_key in defs:
                                cand = defs[candidate_key]
                                break
                        is_resident = cand is not None and _has_loop_or_serve(cand)
                    if is_resident:
                        daemon_loop_threads.append(f"{rel}::{scope}::{t_tail or 'target'}")
                elif is_proc_module and tail == "Popen":
                    resident_process_spawners.append(f"{rel}::{scope}")
            for child in ast.iter_child_nodes(node):
                visit(child)
            if scoped:
                stack.pop()

        visit(tree)

    return {
        "thread_providers": sorted(set(thread_providers)),
        "supervised_workers": dict(sorted(Counter(supervised_workers).items())),
        "daemon_loop_threads": dict(sorted(Counter(daemon_loop_threads).items())),
        "forbidden_primitives": dict(sorted(Counter(forbidden_primitives).items())),
        "resident_process_spawners": dict(sorted(Counter(resident_process_spawners).items())),
    }


def _clean_core_env(home_dir: Path) -> dict[str, str]:
    """Isolated environment with core defaults active, no COVEY_/LARK_BRIDGE_ overrides, and extensions disabled."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("COVEY_", "LARK_BRIDGE_", "AGY_LLM_GATEWAY_"))
    }
    env["COVEY_EXTENSIONS"] = ""
    env["COVEY_FEISHU_DIRECT"] = "0"
    env["HOME"] = str(home_dir)
    return env


def measure_runtime_worker_targets(repo: Path = REPO) -> dict[str, list[str]]:
    """Instantiate UnifiedBridgeApp in a clean default core environment and enumerate worker_targets."""
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    from covey.app.unified import UnifiedBridgeApp

    with tempfile.TemporaryDirectory(prefix="covey-gate-workers-") as tmp:
        home_dir = Path(tmp) / "home"
        home_dir.mkdir()
        with mock.patch.dict(os.environ, _clean_core_env(home_dir), clear=True):
            app = UnifiedBridgeApp(script_path=repo / "bin" / "covey_bridge.py")
            app.runtime.feishu_enabled = True
            feishu = [name for name, _ in app.worker_targets()]
            app.runtime.feishu_enabled = False
            local = [name for name, _ in app.worker_targets()]
    return {"feishu_enabled": feishu, "local_only": local}


def measure_default_prompt_injection(repo: Path = REPO) -> dict:
    """Measure UTF-8 byte sizes of default prompt injections along real assembly paths for three standard roles."""
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    from covey.app import project_lead as app_project_lead, prompts as app_prompts
    from covey.app.unified import UnifiedBridgeApp
    from covey.core import butler as core_butler, projects as core_projects
    from covey.core.jobs import BridgeReplyJob
    from covey.core.state import write_json
    from covey.core.topics import topic_file

    with tempfile.TemporaryDirectory(prefix="covey-gate-prompts-") as tmp:
        root = Path(tmp)
        home_dir = root / "home"
        state = root / "state"
        work = root / "work"
        for folder in (home_dir, state, work):
            folder.mkdir()
        prev_state = getattr(core_butler, "_state", None)
        with mock.patch.dict(os.environ, _clean_core_env(home_dir), clear=True):
            core_butler.configure_state(state)
            try:
                app = UnifiedBridgeApp(script_path=repo / "bin" / "covey_bridge.py")
                claude_app = app.apps["claude"]
                chat = "oc_baseline"
                app.runtime.owner_open_id = "ou_owner"
                lead_tid = core_projects.lead_topic_id(chat, "proj0001")
                core_projects.create(
                    state,
                    {
                        "id": "proj0001",
                        "chat_id": chat,
                        "name": "基线专项",
                        "goal": "验证基线",
                        "lead_topic_id": lead_tid,
                        "status": "active",
                    },
                )
                write_json(
                    topic_file(state, lead_tid),
                    {
                        "topic_id": lead_tid,
                        "chat_id": chat,
                        "project": {"id": "proj0001", "role": "lead", "chat_id": chat},
                    },
                )

                replacements = sorted(
                    [
                        (str(work.resolve()), "/absolute/work/covey"),
                        (str(work), "/absolute/work/covey"),
                        (str(state.resolve()), "/absolute/state"),
                        (str(state), "/absolute/state"),
                        (str(repo.resolve()), "/absolute/repo/covey"),
                        (str(repo), "/absolute/repo/covey"),
                        (str(home_dir.resolve()), "/absolute/home"),
                        (str(home_dir), "/absolute/home"),
                    ],
                    key=lambda item: -len(item[0]),
                )

                def norm(text: str) -> str:
                    for old, new in replacements:
                        if old:
                            text = text.replace(old, new)
                    return text

                def utf8_bytes(text: str) -> int:
                    return len(norm(text).encode("utf-8"))

                parsed = claude_app.harness.build_parser().parse_args(
                    ["--state-dir", str(state), "--workdir", str(work), "--profile", "bot"]
                )
                base_ctx = claude_app.harness.build_context(parsed)

                roles = (
                    ("ordinary_topic", "om_topic1", False, False),
                    ("butler", core_butler.butler_topic_id(chat), False, True),
                    ("project_lead", lead_tid, True, False),
                )
                system_rules: dict[str, int] = {}
                resume_fallback: dict[str, int] = {}
                checkpoint_notes: dict[str, int] = {}
                for label, tid, is_lead, is_butler in roles:
                    opts = {**base_ctx.options, **({"tool_limit": "lead"} if is_lead else {})}
                    ctx = dataclasses.replace(
                        base_ctx,
                        workspace_name="covey",
                        topic_id=tid,
                        reply_to_message_id="om_root",
                        options=opts,
                    )
                    job = BridgeReplyJob(
                        job_id=1,
                        user_text="帮我看一下现状",
                        chat_id=chat,
                        message_id="om_msg1",
                        timeout=600,
                        prompt_text="帮我看一下现状",
                        topic_id=tid,
                        reply_to_message_id="om_root",
                        checkpoint_path=state / "checkpoints" / "job1.json",
                        sender_id="ou_owner",
                    )
                    base_rules = claude_app.runs.bridge_rules(ctx, job, fresh=True)
                    if is_butler:
                        role_extra = app_prompts.butler_rules()
                        rem = app_prompts.butler_resume_rules()
                    elif is_lead:
                        role_extra = app_project_lead.lead_rules(state_dir=state)
                        rem = app_project_lead.lead_resume_rules(state_dir=state)
                    else:
                        role_extra = ""
                        rem = app_prompts.resume_reminders()
                    full_rules = f"{base_rules}\n\n{role_extra}" if role_extra else base_rules
                    system_rules[label] = utf8_bytes(full_rules)
                    cp_res = claude_app.runs.checkpoint_rules(ctx, job, resumed=True)
                    resume_fallback[label] = utf8_bytes(rem) + utf8_bytes(cp_res)
                    checkpoint_notes[label] = utf8_bytes(claude_app.runs._checkpoint_note(ctx, job))

                with mock.patch("covey.app.prompts._now", return_value="2026-01-01 00:00:00 CST"):
                    first_shell = utf8_bytes(app_prompts.first_turn_message("", []))
                    resume_shell = utf8_bytes(app_prompts.resume_message(""))

                shells = {
                    "first_turn_shell": first_shell,
                    "resume_shell": resume_shell,
                    "resume_rules_same": utf8_bytes(app_prompts.RESUME_RULES_SAME),
                }
            finally:
                core_butler.configure_state(prev_state)

    sys_total = sum(system_rules.values())
    fb_total = sum(resume_fallback.values())
    cp_total = sum(checkpoint_notes.values())
    shell_total = sum(shells.values())
    return {
        "system_rules": {**system_rules, "total": sys_total},
        "resume_fallback": {**resume_fallback, "total": fb_total},
        "checkpoint_notes": {**checkpoint_notes, "total": cp_total},
        "turn_shells_and_rules_sent": {**shells, "total": shell_total},
        "grand_total_bytes": sys_total + fb_total + cp_total + shell_total,
    }


def collect_snapshot(repo: Path = REPO) -> dict:
    """Collect the complete current measurements for Gates 1 and 2."""
    static_scan = scan_resident_concurrency(_iter_python_sources(repo))
    runtime_workers = measure_runtime_worker_targets(repo)
    bin_present = sorted(name for name in RESIDENT_BIN_ENTRIES if (repo / "bin" / name).is_file())
    prompt_bytes = measure_default_prompt_injection(repo)
    return {
        "resident_concurrency": {
            "bin_resident_entries": bin_present,
            "runtime_worker_targets": runtime_workers,
            **static_scan,
        },
        "default_prompt_injection": prompt_bytes,
    }


def compare_count_maps(actual: dict[str, int], allowed: dict[str, int]) -> tuple[dict[str, tuple[int, int]], dict[str, tuple[int, int]]]:
    """Return (growths, shrinkages) where each value is (actual, allowed)."""
    growths: dict[str, tuple[int, int]] = {}
    shrinkages: dict[str, tuple[int, int]] = {}
    for key in sorted(set(actual) | set(allowed)):
        a, b = actual.get(key, 0), allowed.get(key, 0)
        if a > b:
            growths[key] = (a, b)
        elif a < b:
            shrinkages[key] = (a, b)
    return growths, shrinkages


def compare_prompt_budgets(actual: dict, baseline: dict) -> tuple[list[str], list[str]]:
    """Compare measured default prompt injection byte sizes against baseline (allow decrease, forbid net increase)."""
    violations: list[str] = []
    savings: list[str] = []
    for section in ("system_rules", "resume_fallback", "checkpoint_notes", "turn_shells_and_rules_sent"):
        act_sec = actual.get(section) or {}
        base_sec = baseline.get(section) or {}
        for key in sorted(set(act_sec) | set(base_sec)):
            if key not in base_sec:
                violations.append(f"{section}.{key}: unbaselined metric ({act_sec[key]} B)")
                continue
            if key not in act_sec:
                violations.append(f"{section}.{key}: missing from measurement")
                continue
            a, b = int(act_sec[key]), int(base_sec[key])
            if a > b:
                violations.append(f"{section}.{key}: {a} B > baseline {b} B (+{a - b} B)")
            elif a < b:
                savings.append(f"{section}.{key}: {a} B < baseline {b} B ({a - b} B)")
    a_grand = int(actual.get("grand_total_bytes", 0))
    b_grand = int(baseline.get("grand_total_bytes", 0))
    if a_grand > b_grand:
        violations.append(f"grand_total_bytes: {a_grand} B > baseline {b_grand} B (+{a_grand - b_grand} B)")
    elif a_grand < b_grand:
        savings.append(f"grand_total_bytes: {a_grand} B < baseline {b_grand} B ({a_grand - b_grand} B)")
    return violations, savings


def parse_golden_compare_output(output: str) -> int | None:
    """Extract the integer count from golden_trace.py compare's 'real differences: N' line."""
    match = REAL_DIFF_RE.search(output or "")
    return int(match.group(1)) if match else None


def _resolve_pyflakes_cmd(targets: list[str]) -> list[str] | None:
    exe = shutil.which("pyflakes")
    if exe:
        return [exe, *targets]
    if importlib.util.find_spec("pyflakes") is not None:
        return [sys.executable, "-m", "pyflakes", *targets]
    uvx = shutil.which("uvx")
    if uvx:
        return [uvx, "pyflakes", *targets]
    return None


def _run_cmd(argv: list[str], cwd: Path = REPO, label: str = "") -> subprocess.CompletedProcess:
    print(f"[gate] {label}: {' '.join(argv)}", flush=True)
    return subprocess.run(argv, cwd=cwd, text=True, capture_output=True)


def _cmd_measure(args) -> int:
    snap = collect_snapshot(REPO)
    if args.write_baseline:
        payload = {
            "about": (
                "Anti-entropy hard gate baselines (Gate 1: zero new resident processes/threads; "
                "Gate 2: non-increasing default prompt injection byte budgets across ordinary topic, "
                "butler, and project lead). Enforced by tests/test_anti_entropy_gates.py."
            ),
            **snap,
        }
        BASELINE_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote baseline to {BASELINE_PATH.relative_to(REPO)}")
    if args.json:
        print(json.dumps(snap, ensure_ascii=False, indent=2))
        return 0
    rc = snap["resident_concurrency"]
    pi = snap["default_prompt_injection"]
    print("=== Gate 1: Resident Concurrency ===")
    print(f"  bin resident entries   : {len(rc['bin_resident_entries'])}")
    print(f"  runtime workers (feishu): {len(rc['runtime_worker_targets']['feishu_enabled'])}")
    print(f"  runtime workers (local) : {len(rc['runtime_worker_targets']['local_only'])}")
    print(f"  def threads() providers : {len(rc['thread_providers'])}")
    print(f"  supervised/Worker calls : {sum(rc['supervised_workers'].values())} ({len(rc['supervised_workers'])} sites)")
    print(f"  daemon loop threads     : {sum(rc['daemon_loop_threads'].values())} ({len(rc['daemon_loop_threads'])} sites)")
    print(f"  resident Popen spawners : {sum(rc['resident_process_spawners'].values())} ({len(rc['resident_process_spawners'])} sites)")
    print(f"  forbidden primitives    : {sum(rc['forbidden_primitives'].values())}")
    print("=== Gate 2: Default Prompt Injection (UTF-8 bytes, normalized paths) ===")
    for sec in ("system_rules", "resume_fallback", "checkpoint_notes", "turn_shells_and_rules_sent"):
        items = ", ".join(f"{k}={v}" for k, v in pi[sec].items())
        print(f"  {sec}: {items}")
    print(f"  grand_total_bytes: {pi['grand_total_bytes']} B")
    return 0


def _cmd_check(args) -> int:
    failures: list[str] = []
    steps: list[tuple[str, list[str]]] = [
        ("gate1+2 anti-entropy tests", [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_anti_entropy_gates.py"]),
    ]
    if (REPO / "tests" / "test_prompt_budget.py").is_file():
        steps.append(("prompt budget tests", [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_prompt_budget.py"]))
    else:
        print("[SKIP] prompt budget tests (tests/test_prompt_budget.py absent on this branch)")
    if (REPO / "scripts" / "concepts.py").is_file():
        steps.append(("concepts check", [sys.executable, "-B", "scripts/concepts.py", "--check"]))
    else:
        print("[SKIP] concepts check (scripts/concepts.py absent on this branch)")
    steps.append(("code map check", [sys.executable, "-B", "scripts/code_map.py", "--check"]))
    if not args.skip_map_run:
        map_cmd = [sys.executable, "-B", "scripts/test_map.py", "run", "--why", args.why]
        if args.jobs:
            map_cmd += ["--jobs", str(args.jobs)]
        if args.diff:
            map_cmd += ["--diff", args.diff]
        if args.paths:
            map_cmd += list(args.paths)
        steps.append(("test_map regression run", map_cmd))

    for label, cmd in steps:
        proc = _run_cmd(cmd, label=label)
        if proc.returncode != 0:
            failures.append(label)
            print(f"[FAIL] {label} (exit {proc.returncode})", file=sys.stderr)
            if proc.stdout.strip():
                print(proc.stdout.strip()[-2000:], file=sys.stderr)
            if proc.stderr.strip():
                print(proc.stderr.strip()[-2000:], file=sys.stderr)
        else:
            print(f"[PASS] {label}")

    if not args.skip_pyflakes:
        changed_py: list[str] = []
        if args.diff:
            diff_proc = subprocess.run(
                ["git", "diff", "--name-only", "--diff-filter=ACMR", args.diff],
                cwd=REPO,
                text=True,
                capture_output=True,
            )
            if diff_proc.returncode == 0:
                changed_py.extend(
                    ln.strip()
                    for ln in diff_proc.stdout.splitlines()
                    if ln.strip().endswith(".py") and (REPO / ln.strip()).is_file()
                )
            untracked = subprocess.run(
                ["git", "ls-files", "--others", "--exclude-standard"],
                cwd=REPO,
                text=True,
                capture_output=True,
            )
            if untracked.returncode == 0:
                changed_py.extend(
                    ln.strip()
                    for ln in untracked.stdout.splitlines()
                    if ln.strip().endswith(".py") and (REPO / ln.strip()).is_file()
                )
        if args.paths:
            for p in args.paths:
                if p.endswith(".py") and (REPO / p).is_file():
                    changed_py.append(p)
        changed_py = sorted(set(changed_py))
        if args.diff or args.paths:
            pyflakes_targets = changed_py
            allowed = 0
            label = f"pyflakes (changed {len(changed_py)} files)"
        else:
            pyflakes_targets = ["covey", "bin", "tests"]
            if (REPO / "extensions").is_dir():
                pyflakes_targets.append("extensions")
            allowed = ALLOWED_PYFLAKES_WARNINGS
            label = "pyflakes"
        if not pyflakes_targets:
            print("[PASS] pyflakes (no changed python files)")
        else:
            pyflakes_cmd = _resolve_pyflakes_cmd(pyflakes_targets)
            if pyflakes_cmd is None:
                failures.append("pyflakes")
                print("[FAIL] pyflakes not installed in current PATH or Python environment", file=sys.stderr)
            else:
                proc = _run_cmd(pyflakes_cmd, label=label)
                lines = [ln for ln in (proc.stdout + "\n" + proc.stderr).splitlines() if ln.strip()]
                if len(lines) > allowed:
                    failures.append("pyflakes")
                    print(
                        f"[FAIL] {label} found {len(lines)} issues (allowed <= {allowed})",
                        file=sys.stderr,
                    )
                    shown_limit = 30
                    for ln in lines[:shown_limit]:
                        print("  " + ln, file=sys.stderr)
                    if len(lines) > shown_limit:
                        print(f"  ... ({len(lines) - shown_limit} more issues omitted)", file=sys.stderr)
                else:
                    print(f"[PASS] {label} ({len(lines)} <= {allowed} allowed)")

    if BASELINE_PATH.is_file():
        baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
        snap = collect_snapshot(REPO)
        _, savings = compare_prompt_budgets(snap["default_prompt_injection"], baseline["default_prompt_injection"])
        if savings:
            print("[HINT] Prompt bytes decreased below baseline (run measure --write-baseline to lock in savings):")
            for line in savings:
                print(f"  {line}")

    if failures:
        print(f"Refinement gate FAILED: {', '.join(failures)}", file=sys.stderr)
        return 1
    print("Refinement gate PASSED.")
    return 0


def _cmd_replay_baseline(args) -> int:
    out = Path(args.out).absolute()
    for slot in ("before", "before2"):
        cmd = [
            sys.executable,
            "-B",
            "scripts/golden_trace.py",
            "record",
            str(out / slot),
            "--jobs",
            str(args.jobs),
            *args.modules,
        ]
        proc = _run_cmd(cmd, label=f"golden_trace record {slot}")
        if proc.returncode != 0:
            print(proc.stdout[-2000:], file=sys.stderr)
            print(proc.stderr[-2000:], file=sys.stderr)
            return proc.returncode
    print(f"Baseline recorded in {out / 'before'} and {out / 'before2'}")
    return 0


def _cmd_replay_verify(args) -> int:
    out = Path(args.out).absolute()
    before, before2, after = out / "before", out / "before2", out / "after"
    for req in (before, before2):
        if not req.is_dir():
            print(f"Missing baseline directory: {req} (run replay-baseline first)", file=sys.stderr)
            return 2
    rec_cmd = [
        sys.executable,
        "-B",
        "scripts/golden_trace.py",
        "record",
        str(after),
        "--jobs",
        str(args.jobs),
        *args.modules,
    ]
    rec = _run_cmd(rec_cmd, label="golden_trace record after")
    if rec.returncode != 0:
        print(rec.stdout[-2000:], file=sys.stderr)
        print(rec.stderr[-2000:], file=sys.stderr)
        return rec.returncode

    cmp_cmd = [
        sys.executable,
        "-B",
        "scripts/golden_trace.py",
        "compare",
        str(before),
        str(after),
        "--noise",
        str(before2),
    ]
    if args.op:
        cmp_cmd.append("--op")
    cmp_proc = _run_cmd(cmp_cmd, label="golden_trace compare")
    if cmp_proc.stdout.strip():
        print(cmp_proc.stdout.strip())
    if cmp_proc.stderr.strip():
        print(cmp_proc.stderr.strip(), file=sys.stderr)
    real_diffs = parse_golden_compare_output(cmp_proc.stdout)
    if cmp_proc.returncode != 0 or real_diffs != 0:
        print(f"[FAIL] golden_trace replay detected real differences ({real_diffs})", file=sys.stderr)
        return 1
    print("[PASS] golden_trace replay: real differences = 0")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Anti-entropy hard gates and zero-regression verifier.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_measure = sub.add_parser("measure", help="Measure Gate 1 & Gate 2 baselines")
    p_measure.add_argument("--json", action="store_true", help="Print full measurement JSON")
    p_measure.add_argument("--write-baseline", action="store_true", help="Write measurements to tests/golden/anti_entropy_gates.json")

    p_check = sub.add_parser("check", help="Run all static, prompt budget, concept, and test_map regression gates")
    p_check.add_argument("--diff", default="", help="Git revision range passed to scripts/test_map.py run --diff")
    p_check.add_argument("--jobs", type=int, default=0, help="Optional worker count forwarded to scripts/test_map.py run")
    p_check.add_argument("--why", default="refinement-gate", help="Reason logged into test_map ledger")
    p_check.add_argument("--skip-map-run", action="store_true", help="Skip scripts/test_map.py run")
    p_check.add_argument("--skip-pyflakes", action="store_true", help="Skip pyflakes scan")
    p_check.add_argument("paths", nargs="*", help="Optional paths forwarded to scripts/test_map.py run")

    p_base = sub.add_parser("replay-baseline", help="Record before & before2 golden traces for noise-calibrated replay")
    p_base.add_argument("--out", required=True, help="Output directory outside repo, $HOME, and /tmp")
    p_base.add_argument("--jobs", type=int, default=4, help="Parallel worker count for golden_trace.py")
    p_base.add_argument("modules", nargs="+", help="Test modules to record")

    p_ver = sub.add_parser("replay-verify", help="Record after trace and assert real differences == 0 against baseline")
    p_ver.add_argument("--out", required=True, help="Same output directory passed to replay-baseline")
    p_ver.add_argument("--jobs", type=int, default=4, help="Parallel worker count for golden_trace.py")
    p_ver.add_argument("--op", action="store_true", help="Fold random op ids during comparison")
    p_ver.add_argument("modules", nargs="+", help="Test modules to record and compare")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "measure":
        return _cmd_measure(args)
    if args.command == "check":
        return _cmd_check(args)
    if args.command == "replay-baseline":
        return _cmd_replay_baseline(args)
    if args.command == "replay-verify":
        return _cmd_replay_verify(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
