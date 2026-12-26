#!/usr/bin/env python3
"""Pre-release model review preflight (T159): baseline green snapshot cache + parallel candidate verification.

Replaces serial double full-suite runs during pre-release review:
- Caches green baseline verification results keyed by (base_sha, scope, python_version) outside the repo.
- Runs candidate Python tests (selected by diff via scripts/test_map.py, or --full), conditional web tests/build
  (only when web/ files changed), and conditional cross-release checks concurrently.
- Only runs a targeted baseline check on base_sha for the specific failing module(s) if the candidate fails,
  to separate newly introduced regressions from pre-existing baseline failures.
- Standard library only; always cleans up temporary worktrees and child processes on exit.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import test_host  # noqa: E402

CROSS_RELEASE_PATHS = (
    "covey/core/run_dir.py",
    "covey/core/deliveries.py",
    "covey/core/saved_results.py",
    "covey/app/detached.py",
    "covey/app/runner.py",
    "covey/app/runner_ipc.py",
    "covey/app/runner_spawn.py",
    "tests/golden/run_dir.json",
)
CORE_INVARIANT_PATHS = (
    "covey/core/statuses.py",
    "covey/core/scheduler.py",
    "covey/core/run_dir.py",
    "covey/app/card_routing.py",
)
CORE_INVARIANT_MODULES = (
    "test_core_invariants",
)
MAX_SHOWN_FILES = 50
# Node's default --test concurrency uses host os.availableParallelism() (e.g. 216 on a cgroup-capped container),
# launching every test file at once and triggering CPU throttling; cap multi-file runs by test_host.JOBS.
WEB_TEST_JOBS: int | None = None


@dataclass(frozen=True)
class PreflightOptions:
    """Configuration for ``preflight()``."""

    base: str | None = None
    candidate_ref: str | None = None
    full: bool = False
    jobs: int | None = None
    isolated: bool = False
    cache_dir: Path | None = None
    web_build: tuple[str, ...] = ()
    force_web: bool = False
    live_release: str | Path | None = None
    verify_baseline_on_miss: bool = False


def default_cache_dir() -> Path:
    data_home = os.environ.get("COVEY_DATA_HOME") or os.environ.get("LARK_BRIDGE_DATA_HOME")
    if data_home:
        return Path(data_home) / "review-baselines"
    return Path(tempfile.gettempdir()) / f"covey-review-baselines-{os.getuid()}"


def git_out(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, timeout=60)
    return proc.stdout.strip()


def resolve_base(repo: Path, base: str | None) -> str:
    if base:
        return git_out(repo, "rev-parse", "--verify", f"{base}^{{commit}}")
    for candidate in ("origin/cmy/main", "cmy/main", "origin/main", "main"):
        proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"],
                              capture_output=True, text=True, timeout=30)
        if proc.returncode == 0 and proc.stdout.strip():
            mb = subprocess.run(["git", "-C", str(repo), "merge-base", "HEAD", proc.stdout.strip()],
                                capture_output=True, text=True, timeout=30)
            if mb.returncode == 0 and mb.stdout.strip():
                return mb.stdout.strip()
    return git_out(repo, "rev-parse", "HEAD")


def changed_files(repo: Path, base_sha: str, head_ref: str | None = None) -> list[str]:
    args = ["diff", "--name-only", f"{base_sha}...{head_ref}"] if head_ref else ["diff", "--name-only", base_sha]
    tracked = [ln.strip() for ln in git_out(repo, *args).splitlines() if ln.strip()]
    if head_ref is None:
        untracked = [ln.strip() for ln in git_out(repo, "ls-files", "--others", "--exclude-standard").splitlines()
                     if ln.strip()]
        return sorted(set(tracked) | set(untracked))
    return sorted(set(tracked))


def scope_digest(full: bool, modules: list[str] | None = None) -> str:
    if full:
        return "full"
    if modules:
        raw = "\n".join(sorted(set(modules))).encode("utf-8")
        return "sel-" + hashlib.sha256(raw).hexdigest()[:12]
    return "diff"


def cache_path(cache_dir: Path, base_sha: str, scope_key: str) -> Path:
    py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"
    return cache_dir / f"{base_sha[:16]}-{scope_key}-{py_tag}.json"


def load_baseline_cache(cache_dir: Path, base_sha: str, scope_key: str) -> dict | None:
    keys = ("full",) if scope_key == "full" else (scope_key, "full")
    for key in keys:
        path = cache_path(cache_dir, base_sha, key)
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("base_sha") == base_sha and data.get("ok") is True:
            return {**data, "cache_file": str(path), "matched_scope": key}
    return None


def save_baseline_cache(cache_dir: Path, base_sha: str, scope_key: str, payload: dict) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_path(cache_dir, base_sha, scope_key)
    tmp = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
    record = {
        "schema": 1,
        "base_sha": base_sha,
        "scope": scope_key,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        **payload,
    }
    try:
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()
    return path


@contextlib.contextmanager
def temp_worktree(repo: Path, ref: str, link_node_modules: bool = True):
    """Create a detached temporary git worktree for ``ref`` and remove it cleanly on exit."""
    root = Path(tempfile.mkdtemp(prefix="covey-preflight-wt-"))
    wt = root / "tree"
    added = False
    try:
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", "--quiet", str(wt), ref],
                       check=True, capture_output=True, text=True, timeout=120)
        added = True
        if link_node_modules:
            src_nm = repo / "web" / "client" / "node_modules"
            dst_nm = wt / "web" / "client" / "node_modules"
            if src_nm.is_dir() and not dst_nm.exists() and dst_nm.parent.is_dir():
                dst_nm.symlink_to(src_nm)
        yield wt
    finally:
        if added:
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)],
                           capture_output=True, text=True, timeout=60)
        shutil.rmtree(root, ignore_errors=True)


def select_modules_for_diff(tree: Path, base_sha: str) -> list[str] | None:
    """Ask ``scripts/test_map.py select --diff <base_sha>`` which modules apply. None means full suite."""
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    cmd = [sys.executable, "-B", str(tree / "scripts" / "test_map.py"), "select", "--diff", base_sha]
    proc = subprocess.run(cmd, cwd=tree, env=env, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        return None
    line = proc.stdout.strip()
    if "-k '" not in line:
        return None
    modules: list[str] = []
    for chunk in line.split("-k '")[1:]:
        token = chunk.split("'", 1)[0]
        if token.endswith(".*"):
            modules.append(token[:-2])
    return sorted(set(modules))


def _parse_failing_modules(combined: str) -> list[str]:
    """Extract unique ``test_*`` module names from unittest ``FAIL:`` / ``ERROR:`` header lines."""
    failing_mods: list[str] = []
    for line in combined.splitlines():
        if line.startswith(("FAIL: ", "ERROR: ")):
            # e.g. FAIL: test_foo (test_bar.Cls.test_foo)
            #      ERROR: tearDownModule (test_harness_switch)
            #      ERROR: setUpClass (test_bar.Cls)
            parts = line.split("(")
            if len(parts) > 1:
                inner = parts[-1].split(")", 1)[0].strip()
                tokens = [t.strip() for t in inner.split(".") if t.strip()]
                mod = tokens[1] if len(tokens) > 1 and tokens[0] == "tests" else (tokens[0] if tokens else "")
                if mod.startswith("test_") and mod not in failing_mods:
                    failing_mods.append(mod)
    return failing_mods


def run_python_tests(tree: Path, *, base_sha: str | None = None, full: bool = False,
                     modules: list[str] | None = None, jobs: int | None = None,
                     isolated: bool = False, timeout: int = 1800) -> dict:
    t0 = time.perf_counter()
    jobs = jobs or test_host.JOBS
    cmd = [sys.executable, "-B", str(tree / "scripts" / "test_map.py"), "run", "--why", "review-preflight", "--jobs", str(jobs)]
    if isolated:
        cmd.append("--isolated")
    if full:
        cmd.extend(["--full", "--force"])
    elif modules:
        cmd.extend(["--force", *(f"tests/{m}.py" for m in modules)])
    else:
        if base_sha:
            cmd.extend(["--diff", base_sha])
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    proc = subprocess.run(cmd, cwd=tree, env=env, capture_output=True, text=True, timeout=timeout)
    wall = round(time.perf_counter() - t0, 2)
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    failing_mods = _parse_failing_modules(combined)
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "wall_seconds": wall,
        "command": cmd,
        "failing_modules": failing_mods,
        "tail": "\n".join(combined.strip().splitlines()[-25:]),
    }


def web_test_concurrency(file_count: int, jobs: int | None = None) -> int | None:
    """Return ``--test-concurrency`` cap for multi-file ``node --test`` runs, or None for a single file."""
    if file_count <= 1:
        return None
    cap = WEB_TEST_JOBS if WEB_TEST_JOBS is not None else test_host.JOBS
    limit = min(int(jobs), int(cap)) if (jobs is not None and jobs > 0) else int(cap)
    return max(1, min(limit, file_count))


def run_web_checks(tree: Path, build_targets: tuple[str, ...] = (), *, jobs: int | None = None) -> dict:
    t0 = time.perf_counter()
    scripts_dir = tree / "web" / "scripts"
    test_files = sorted(str(p) for p in scripts_dir.glob("*.test.mjs")) if scripts_dir.is_dir() else []
    steps = []
    ok = True
    node = shutil.which("node")
    if test_files and node:
        concurrency = web_test_concurrency(len(test_files), jobs=jobs)
        cmd = [node, "--test"]
        if concurrency is not None:
            cmd.append(f"--test-concurrency={concurrency}")
        cmd.extend(test_files)
        p = subprocess.run(cmd, cwd=tree, capture_output=True, text=True, timeout=300)
        step = {
            "step": "node_test",
            "ok": p.returncode == 0,
            "files": len(test_files),
            "tail": "\n".join((p.stdout + "\n" + p.stderr).strip().splitlines()[-15:]),
        }
        if concurrency is not None:
            step["concurrency"] = concurrency
        steps.append(step)
        if p.returncode != 0:
            ok = False
    npm = shutil.which("npm")
    client_dir = tree / "web" / "client"
    if build_targets and npm and (client_dir / "node_modules").exists():
        for target in build_targets:
            p = subprocess.run([npm, "run", target], cwd=client_dir, capture_output=True, text=True, timeout=300)
            steps.append({"step": f"npm_{target}", "ok": p.returncode == 0,
                          "tail": "\n".join((p.stdout + "\n" + p.stderr).strip().splitlines()[-15:])})
            if p.returncode != 0:
                ok = False
    return {"ok": ok, "wall_seconds": round(time.perf_counter() - t0, 2), "steps": steps}


def _resolve_cross_release_ref(tree: Path, live_release: str | Path) -> str:
    """Resolve ``live_release`` (git ref, release directory named by SHA, or git checkout) to a git ref."""
    raw = str(live_release).strip()
    path = Path(raw)
    if path.exists():
        if (path / ".git").exists():
            with contextlib.suppress(subprocess.SubprocessError):
                return git_out(path, "rev-parse", "HEAD")
        candidate = path.name
        proc = subprocess.run(["git", "-C", str(tree), "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"],
                              capture_output=True, text=True, timeout=30)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    return raw


def _cross_release_out_dir(tree: Path) -> Path:
    """Pick a temporary output directory outside checkout, $HOME and /tmp as required by cross_release.py."""
    home = Path.home().resolve()
    tree_resolved = tree.resolve()
    tmp_resolved = Path("/tmp").resolve()
    candidates = []
    for env_key in ("COVEY_DATA_HOME", "LARK_BRIDGE_DATA_HOME"):
        val = os.environ.get(env_key)
        if val:
            candidates.append(Path(val).resolve() / "tmp")
    candidates.append(Path(tempfile.gettempdir()).resolve())
    for base in candidates:
        if any(base == bad or base.is_relative_to(bad) for bad in (home, tree_resolved, tmp_resolved)):
            continue
        base.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=f"covey-xrel-{os.getpid()}-", dir=str(base)))
    return Path(tempfile.mkdtemp(prefix=f"covey-xrel-{os.getpid()}-"))


def run_cross_release(tree: Path, live_release: str | Path, jobs: int | None = None) -> dict:
    t0 = time.perf_counter()
    script = tree / "scripts" / "cross_release.py"
    if not script.is_file():
        return {"ok": True, "skipped": True, "reason": "scripts/cross_release.py absent", "wall_seconds": 0.0}
    if not Path("/proc").is_dir():
        return {"ok": True, "skipped": True, "reason": "cross_release.py requires Linux /proc", "wall_seconds": 0.0}
    old_ref = _resolve_cross_release_ref(tree, live_release)
    out_dir = _cross_release_out_dir(tree)
    try:
        run_cmd = [sys.executable, "-B", str(script), "run", "--old", old_ref, "--out", str(out_dir)]
        if jobs:
            run_cmd.extend(["--jobs", str(jobs)])
        p_run = subprocess.run(run_cmd, cwd=tree, capture_output=True, text=True, timeout=600)
        if p_run.returncode != 0:
            return {
                "ok": False,
                "stage": "run",
                "old_ref": old_ref,
                "wall_seconds": round(time.perf_counter() - t0, 2),
                "tail": "\n".join((p_run.stdout + "\n" + p_run.stderr).strip().splitlines()[-15:]),
            }
        cmp_cmd = [sys.executable, "-B", str(script), "compare", str(out_dir)]
        p_cmp = subprocess.run(cmp_cmd, cwd=tree, capture_output=True, text=True, timeout=120)
        return {
            "ok": p_cmp.returncode == 0,
            "stage": "compare",
            "old_ref": old_ref,
            "wall_seconds": round(time.perf_counter() - t0, 2),
            "tail": "\n".join((p_cmp.stdout + "\n" + p_cmp.stderr).strip().splitlines()[-15:]),
        }
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def needs_web(files: list[str]) -> bool:
    return any(f.startswith("web/") for f in files)


def needs_cross_release(files: list[str]) -> bool:
    return any(f in CROSS_RELEASE_PATHS for f in files)


def needs_core_invariants(files: list[str]) -> bool:
    return any(f in CORE_INVARIANT_PATHS for f in files)


def merge_required_modules(
    selected_modules: list[str] | None,
    files: list[str],
    *,
    tree: Path | None = None,
) -> tuple[list[str] | None, list[str]]:
    """Auto-include lightweight core invariant gate modules whenever core state/scheduler/routing paths change."""
    if not needs_core_invariants(files):
        return selected_modules, []
    required = [
        mod for mod in CORE_INVARIANT_MODULES
        if tree is None or (tree / "tests" / f"{mod}.py").is_file()
    ]
    if not required or selected_modules is None:
        return selected_modules, required
    return sorted(set(selected_modules) | set(required)), required


def _format_changed_files(files: list[str]) -> tuple[list[str], bool]:
    if len(files) <= MAX_SHOWN_FILES:
        return list(files), False
    omitted = len(files) - MAX_SHOWN_FILES
    return [*files[:MAX_SHOWN_FILES], f"... (+{omitted} more files truncated)"], True


def preflight(repo: Path, options: PreflightOptions | None = None) -> dict:
    opts = options or PreflightOptions()
    t0 = time.perf_counter()
    cache_root = opts.cache_dir or default_cache_dir()
    base_sha = resolve_base(repo, opts.base)
    files = changed_files(repo, base_sha, opts.candidate_ref)

    run_web = opts.force_web or needs_web(files)
    run_xrel = bool(opts.live_release) and needs_cross_release(files)

    selected_modules: list[str] | None = None
    required_invariants: list[str] = []
    ctx_mgr = temp_worktree(repo, opts.candidate_ref) if opts.candidate_ref else contextlib.nullcontext(repo)
    with ctx_mgr as target_tree:
        if not opts.full:
            selected_modules = select_modules_for_diff(target_tree, base_sha)
        selected_modules, required_invariants = merge_required_modules(
            selected_modules, files, tree=target_tree,
        )
        effective_full = opts.full or (selected_modules is None)
        scope_key = scope_digest(effective_full, selected_modules)
        cached_base = load_baseline_cache(cache_root, base_sha, scope_key)

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_py = pool.submit(run_python_tests, target_tree, base_sha=base_sha if not effective_full else None,
                               full=effective_full, modules=selected_modules if not effective_full else None,
                               jobs=opts.jobs, isolated=opts.isolated)
            f_web = pool.submit(run_web_checks, target_tree, opts.web_build, jobs=opts.jobs) if run_web else None
            f_xrel = pool.submit(run_cross_release, target_tree, opts.live_release, opts.jobs) if run_xrel else None

            py_res = f_py.result()
            web_res = f_web.result() if f_web else {"ok": True, "skipped": True, "reason": "no web/ changes", "wall_seconds": 0.0}
            xrel_res = f_xrel.result() if f_xrel else {"ok": True, "skipped": True, "reason": "no protocol changes", "wall_seconds": 0.0}

    baseline_res: dict
    if cached_base:
        baseline_res = {"source": "cache", "ok": True, "wall_seconds": 0.0,
                        "cache_file": cached_base["cache_file"], "matched_scope": cached_base["matched_scope"]}
    elif not py_res["ok"] and py_res["failing_modules"]:
        # Targeted baseline verification ONLY on the candidate's failing modules.
        with temp_worktree(repo, base_sha, False) as base_tree:
            base_failing = [
                m for m in py_res["failing_modules"]
                if m not in required_invariants or (base_tree / "tests" / f"{m}.py").is_file()
            ]
            if base_failing:
                targeted = run_python_tests(base_tree, modules=base_failing, jobs=opts.jobs, isolated=opts.isolated)
            else:
                targeted = {"ok": True, "skipped": True, "reason": "failing invariant module absent on base", "wall_seconds": 0.0}
        baseline_res = {"source": "targeted_diff", "modules": py_res["failing_modules"], **targeted}
    elif opts.verify_baseline_on_miss:
        if not effective_full and not selected_modules:
            baseline_res = {"source": "skipped_empty_scope", "ok": True, "wall_seconds": 0.0}
        else:
            with temp_worktree(repo, base_sha, False) as base_tree:
                base_modules = None if effective_full else [
                    m for m in selected_modules
                    if m not in required_invariants or (base_tree / "tests" / f"{m}.py").is_file()
                ]
                if not effective_full and not base_modules:
                    base_run = {"ok": True, "skipped": True, "reason": "selected invariant module absent on base", "wall_seconds": 0.0}
                else:
                    base_run = run_python_tests(
                        base_tree,
                        full=effective_full,
                        modules=base_modules,
                        jobs=opts.jobs,
                        isolated=opts.isolated,
                    )
            if base_run["ok"] and not base_run.get("skipped") and (effective_full or base_modules):
                saved = save_baseline_cache(cache_root, base_sha, scope_key,
                                            {"ok": True, "wall_seconds": base_run["wall_seconds"]})
                base_run["cache_file"] = str(saved)
            baseline_res = {"source": "fresh_run", **base_run}
    else:
        baseline_res = {"source": "skipped_candidate_green", "ok": True, "wall_seconds": 0.0}

    overall_ok = bool(py_res["ok"] and web_res["ok"] and xrel_res["ok"])
    shown_files, files_truncated = _format_changed_files(files)
    return {
        "ok": overall_ok,
        "base_sha": base_sha,
        "candidate_ref": opts.candidate_ref or "WORKTREE",
        "changed_files_count": len(files),
        "changed_files_truncated": files_truncated,
        "changed_files": shown_files,
        "wall_seconds": round(time.perf_counter() - t0, 2),
        "python": py_res,
        "core_invariants": {
            "triggered": needs_core_invariants(files),
            "modules": required_invariants,
        },
        "web": web_res,
        "cross_release": xrel_res,
        "baseline": baseline_res,
    }


def cmd_baseline_record(args) -> int:
    repo = Path(args.repo).resolve()
    sha = git_out(repo, "rev-parse", "--verify", f"{args.ref}^{{commit}}")
    cache_root = Path(args.cache_dir) if args.cache_dir else default_cache_dir()
    with temp_worktree(repo, sha, False) as tree:
        res = run_python_tests(tree, full=True, jobs=args.jobs, isolated=args.isolated)
    if res["ok"]:
        saved = save_baseline_cache(cache_root, sha, "full", {"ok": True, "wall_seconds": res["wall_seconds"]})
        res["cache_file"] = str(saved)
    print(json.dumps({"base_sha": sha, **res}, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


def cmd_run(args) -> int:
    repo = Path(args.repo).resolve()
    web_build = tuple(t.strip() for t in (args.web_build or "").split(",") if t.strip())
    options = PreflightOptions(
        base=args.base,
        candidate_ref=args.candidate,
        full=args.full,
        jobs=args.jobs,
        isolated=args.isolated,
        cache_dir=Path(args.cache_dir) if args.cache_dir else None,
        web_build=web_build,
        force_web=args.force_web,
        live_release=args.live_release,
        verify_baseline_on_miss=args.verify_baseline,
    )
    report = preflight(repo, options)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run", help="run parallel pre-release preflight with baseline snapshot cache")
    run_p.add_argument("--repo", default=str(REPO), help="repository checkout path")
    run_p.add_argument("--base", help="base commit/ref (default: nearest origin/cmy/main or main merge-base)")
    run_p.add_argument("--candidate", help="candidate commit/ref (default: current working tree)")
    run_p.add_argument("--full", action="store_true", help="run full Python suite instead of diff-selected subset")
    run_p.add_argument("--jobs", type=int, default=None, help="parallel test workers (default: host auto)")
    run_p.add_argument("--isolated", action="store_true", help="disable persistent worker pool")
    run_p.add_argument("--cache-dir", help="baseline snapshot cache directory")
    run_p.add_argument("--web-build", default="", help="comma-separated npm run targets under web/client (e.g. build)")
    run_p.add_argument("--force-web", action="store_true", help="run web checks even if web/ did not change")
    run_p.add_argument("--live-release", help="live release ref or checkout path for conditional cross_release.py")
    run_p.add_argument("--verify-baseline", action="store_true", help="run baseline check on cache miss even if candidate passes")
    run_p.set_defaults(func=cmd_run)

    rec_p = sub.add_parser("record-baseline", help="run full suite on a commit and save green baseline snapshot cache")
    rec_p.add_argument("ref", help="commit/ref to verify and cache")
    rec_p.add_argument("--repo", default=str(REPO), help="repository checkout path")
    rec_p.add_argument("--jobs", type=int, default=None, help="parallel test workers (default: host auto)")
    rec_p.add_argument("--isolated", action="store_true", help="disable persistent worker pool")
    rec_p.add_argument("--cache-dir", help="baseline snapshot cache directory")
    rec_p.set_defaults(func=cmd_baseline_record)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
