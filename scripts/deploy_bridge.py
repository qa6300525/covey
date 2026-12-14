#!/usr/bin/env python3
"""Deploy Covey from a git checkout (invoked by scripts/deploy_bridge.sh).

Prints one JSON line on stdout (exit 0: ok, 1: a check failed, 2: bad arguments, 3: another deploy is running).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import glob
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path


class _Finish(Exception):
    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


@contextlib.contextmanager
def _with_env(env: dict[str, str] | None):
    if env is None:
        yield
        return
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _in_process_helpers_ok(code_dir: Path, root: Path) -> bool:
    """True when ``code_dir`` is this checkout (or shares its covey package) so pre-check helpers can run in-process."""
    try:
        return (code_dir.resolve() / "covey" / "service" / "manager.py").is_file() and (
            code_dir.resolve() == root.resolve()
            or (code_dir.resolve() / "covey").resolve() == (root.resolve() / "covey").resolve()
        )
    except OSError:
        return False


def main(argv: list[str] | None = None, *, root: Path | str | None = None,
         env: dict[str, str] | None = None, gate_poll: float = 1.0,
         helpers_in_process: bool | None = None) -> int:
    if argv is None:
        root_dir = Path(sys.argv[1]).resolve()
        cli_args = sys.argv[2:]
    else:
        root_dir = Path(root).resolve() if root is not None else Path(__file__).resolve().parent.parent
        cli_args = list(argv)

    run_env = dict(os.environ if env is None else env)
    run_env.pop("HTTPS_PROXY", None)
    result: dict = {"ok": False}

    def finish(code=None, **kw):
        result.update(kw)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        raise _Finish(code if code is not None else 0 if result["ok"] else 1)

    try:
        ap = argparse.ArgumentParser(prog="deploy_bridge.sh")
        ap.add_argument("--check-only", action="store_true")
        ap.add_argument("--repo", default=str(root_dir))
        ap.add_argument("--commit", default="HEAD")
        ap.add_argument("--run-dir")
        ap.add_argument("--allow-command-change", action="store_true")
        ap.add_argument("--ext-repo", action="append", default=[])
        ap.add_argument("--ext-commit", action="append", default=[])
        ap.add_argument("--allow-core-mismatch", action="store_true")
        ap.add_argument("--allow-rollback", action="store_true")
        ap.add_argument("--allow-extension-checks", action="store_true")
        ap.add_argument("--restart-gate")
        ap.add_argument("--app-id", default=run_env.get("APP_ID"))
        ap.add_argument("--state-dir", default=run_env.get("STATE_DIR"))
        ap.add_argument("--workdir")
        ap.add_argument("--profile")
        ap.add_argument("--harness-config")
        ap.add_argument("bridge_options", nargs="*")
        args = ap.parse_args(cli_args)
        if len(args.ext_commit) > len(args.ext_repo):
            finish(2, error="--ext-commit needs a --ext-repo before it")

        # COVEY_DATA_HOME, or the old name LARK_BRIDGE_DATA_HOME (core/env.py): either one does.
        DATA_HOME = next((run_env[k] for k in ("COVEY_DATA_HOME", "LARK_BRIDGE_DATA_HOME") if run_env.get(k)), "")
        if not DATA_HOME:
            finish(2, error="set COVEY_DATA_HOME (docs/operations.md)")
        DATA = Path(DATA_HOME)
        missing = [name for name, value in (("--app-id or APP_ID", args.app_id), ("--workdir", args.workdir),
                                            ("--profile", args.profile)) if not value]
        if missing:
            finish(2, error=f"missing {', '.join(missing)}")
        if not Path(args.workdir).is_dir():
            finish(2, error=f"--workdir {args.workdir} is not a directory")
        if not args.run_dir and not run_env.get("TMPDIR"):
            finish(2, error="set --run-dir or TMPDIR (the run dir holds the logs)")
        S = Path(args.state_dir or DATA / f"harness-{args.app_id}")
        HARNESS_CONFIG = args.harness_config or str(DATA / "harnesses.json")
        run = Path(args.run_dir or Path(run_env["TMPDIR"]) / f"bridge-deploy-{time.strftime('%Y%m%d-%H%M%S')}").absolute()
        (run / "tmp").mkdir(parents=True, exist_ok=True)
        run_env["TMPDIR"] = str(run / "tmp")
        BOOTSTRAP = ["--workdir", args.workdir, "--profile", args.profile, "--app-id", args.app_id, "--state-dir", str(S),
                     "--harness-config", HARNESS_CONFIG, *args.bridge_options]
        BRIDGE_ARGS = ["--harness", "unified", "--state-dir", str(S), "--workdir", args.workdir, "--profile", args.profile,
                       "--app-id", args.app_id, "--sandbox", "danger-full-access",
                       "--harness-config", HARNESS_CONFIG, *args.bridge_options]
        result.update(run_dir=str(run), state_dir=str(S), bootstrap=BOOTSTRAP)

        def sh(cmd, cwd=None, timeout=120, log=None, env=None):
            p = subprocess.run(cmd, cwd=cwd, env=run_env if env is None else env, capture_output=True, text=True,
                               timeout=timeout)
            if log:
                (run / log).write_text(f"$ {' '.join(cmd)}\nexit={p.returncode}\n--- stdout\n{p.stdout}\n--- stderr\n{p.stderr}")
            return p

        def json_of(cmd, cwd, what, env=None):
            p = sh(cmd, cwd=cwd, timeout=60, env=env)
            try:
                return json.loads(p.stdout)
            except ValueError:
                finish(error=f"{what} failed (exit {p.returncode}): {(p.stderr or p.stdout).strip()[-300:]}")

        repo = Path(args.repo).absolute()
        in_proc = _in_process_helpers_ok(repo, root_dir) if helpers_in_process is None else bool(helpers_in_process)

        def status(code_dir):
            if in_proc and _in_process_helpers_ok(Path(code_dir), root_dir):
                try:
                    from covey.core import run_dir as core_run_dir
                    from covey.core.state import read_json
                    from covey.service.manager import is_owned, manifest_path, service_key, status_path
                    key = service_key(S)
                    manifest_rec = read_json(manifest_path(service_root, key), None)
                    st_rec = read_json(status_path(service_root, key), {})
                    state_res = S.resolve()
                    return {
                        "registered": manifest_rec is not None,
                        "desired_state": (manifest_rec or {}).get("desired_state"),
                        "state_dir": str(state_res),
                        "status": st_rec,
                        "alive": is_owned(st_rec.get("process")),
                        "restart_blockers": core_run_dir.restart_blockers(state_res, core_run_dir.live_keys(state_res)),
                    }
                except _Finish:
                    raise
                except Exception as exc:
                    finish(error=f"status failed: {exc}")
            return json_of(["python3", "-B", "bin/covey_service.py", "status", "--state-dir", str(S)], code_dir, "status")

        def _pid_alive(pid):
            if not isinstance(pid, int) or pid <= 0:
                return False
            if os.path.isdir("/proc"):
                return os.path.exists(f"/proc/{pid}")
            try:
                os.kill(pid, 0)
                return True
            except ProcessLookupError:
                return False
            except PermissionError:
                return True

        def _pid_cmdline(pid):
            if not isinstance(pid, int) or pid <= 0:
                return []
            if os.path.isdir("/proc"):
                try:
                    return [a.decode(errors="replace") for a in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if a]
                except OSError:
                    return []
            try:
                out = subprocess.check_output(["ps", "-ww", "-o", "args=", "-p", str(pid)], text=True,
                                              stderr=subprocess.DEVNULL, timeout=5).strip()
                return out.split() if out else []
            except (OSError, subprocess.SubprocessError):
                return []

        def runners():
            """pid -> job number of live task runners whose --run-dir is under this bot's runs/."""
            found = {}
            if os.path.isdir("/proc"):
                for proc in glob.glob("/proc/[0-9]*/cmdline"):
                    try:
                        argv_p = Path(proc).read_bytes().split(b"\0")
                    except OSError:
                        continue
                    argv_p = [a.decode(errors="replace") for a in argv_p]
                    if not any(a.endswith("/covey_runner.py") for a in argv_p) or "--run-dir" not in argv_p:
                        continue
                    rdir = Path(argv_p[argv_p.index("--run-dir") + 1])
                    if rdir.parent != S / "runs":
                        continue
                    try:
                        job = json.loads((rdir / "runner.json").read_text()).get("job_id")
                    except (OSError, ValueError):
                        job = None
                    found[int(proc.split("/")[2])] = job
                return found
            try:
                out = subprocess.check_output(["ps", "-axww", "-o", "uid=,pid=,args="], text=True,
                                              stderr=subprocess.DEVNULL, timeout=5)
            except (OSError, subprocess.SubprocessError):
                return found
            uid = os.getuid()
            for line in out.splitlines():
                parts = line.strip().split(None, 2)
                if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit() or int(parts[0]) != uid:
                    continue
                argv_p = parts[2].split()
                if not any(a.endswith("/covey_runner.py") for a in argv_p) or "--run-dir" not in argv_p:
                    continue
                idx = argv_p.index("--run-dir")
                if idx + 1 >= len(argv_p):
                    continue
                rdir = Path(argv_p[idx + 1])
                if rdir.parent != S / "runs":
                    continue
                try:
                    job = json.loads((rdir / "runner.json").read_text()).get("job_id")
                except (OSError, ValueError):
                    job = None
                found[int(parts[1])] = job
            return found

        def log_after_start(release_id_arg):
            try:
                lines = (S / "bridge.log").read_text(errors="replace").splitlines()
            except OSError:
                return None, None
            for i in range(len(lines) - 1, -1, -1):
                if "bridge started pid=" in lines[i]:
                    return (lines[i], lines[i + 1:]) if f"release={release_id_arg}" in lines[i] else (None, None)
            return None, None

        commit = sh(["git", "rev-parse", "--verify", f"{args.commit}^{{commit}}"], cwd=repo).stdout.strip()
        if not commit:
            finish(2, error=f"{args.commit} is not a commit in {repo}")
        exts = []  # (checkout, full commit, core.lock's commit or None)
        for number, ext_dir in enumerate(args.ext_repo):
            ext_path = Path(ext_dir).absolute()
            rev = args.ext_commit[number] if number < len(args.ext_commit) else "HEAD"
            if not ext_path.is_dir() or sh(["git", "rev-parse", "--git-dir"], cwd=ext_path).returncode:
                finish(2, error=f"--ext-repo {ext_dir} is not a git checkout")
            ext_sha = sh(["git", "rev-parse", "--verify", f"{rev}^{{commit}}"], cwd=ext_path).stdout.strip()
            if not ext_sha:
                finish(2, error=f"{rev} is not a commit in {ext_path}")
            lock = sh(["git", "show", f"{ext_sha}:core.lock"], cwd=ext_path)
            words = [ln.split()[0] for ln in lock.stdout.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
            exts.append((ext_path, ext_sha, words[0] if lock.returncode == 0 and words else None))
        release_id = "-".join([commit[:8], *(sha[:8] for _, sha, _ in exts)]) if exts else commit
        release = DATA / "releases" / release_id
        result.update(commit=commit, release=str(release))
        if exts:
            result.update(ext_commits=[sha for _, sha, _ in exts], release_id=release_id)
        packed_env = None
        if exts:
            ext_paths = [str(p) for p, _, _ in exts]
            prev = next((run_env[k] for k in ("COVEY_EXTENSION_PATH", "LARK_BRIDGE_EXTENSION_PATH") if run_env.get(k)), "")
            if prev:
                ext_paths.extend(p for p in prev.split(os.pathsep) if p and p not in ext_paths)
            packed_env = {**run_env, "COVEY_EXTENSION_PATH": os.pathsep.join(ext_paths)}

        if packed_env is not None:
            # --ext-repo overrides COVEY_EXTENSION_PATH; avoid in-process @cache pollution in extensions.manifests().
            in_proc = False
        if in_proc and str(root_dir) not in sys.path:
            sys.path.insert(0, str(root_dir))

        if in_proc:
            try:
                from covey.core.paths import service_root as _service_root
                with _with_env(run_env):
                    service_root = Path(_service_root()).expanduser().resolve()
            except _Finish:
                raise
            except Exception as exc:
                finish(error=f"service-root failed: {exc}")
        else:
            raw_root = sh(["python3", "-B", "bin/covey_paths.py", "service-root"], cwd=repo).stdout.strip()
            if not raw_root:
                finish(error="service-root failed: empty output")
            service_root = Path(raw_root).expanduser().resolve()

        def deploy_lock():
            path = service_root / "deploy.lock"
            try:
                fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
            except OSError as exc:
                finish(error=f"cannot open {path}: {exc}")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                try:
                    said = json.loads(os.pread(fd, 4096, 0) or b"null")
                except ValueError:
                    said = None
                os.close(fd)
                return None, said if isinstance(said, dict) else {"holder": "unknown (it is starting)"}
            return fd, None

        # ---- one deploy at a time
        held, running = deploy_lock()
        try:
            if args.check_only:
                if held is not None:
                    os.close(held)
                    held = None
            elif held is not None:
                os.ftruncate(held, 0)
                os.pwrite(held, json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "commit": commit,
                                            "release_id": release_id, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                            "run_dir": str(run), "task": run_env.get("COVEY_TASK_DIR")},
                                           ensure_ascii=False).encode(), 0)
            else:
                finish(3, deploy_running=running, error="another deploy is running (deploy_running): wait and run this again")

            # ---- pre-checks
            pre = {"deploy_running": running}
            before = status(repo)
            pre["restart_blockers"] = before.get("restart_blockers")
            pre["creating_worktree"] = [Path(p).name for p in glob.glob(str(S / "launch-forms" / "*.json"))
                                        if '"status": "creating_worktree"' in Path(p).read_text(errors="replace")]
            sending = []
            for p in glob.glob(str(S / "proxy" / "batches" / "*.json")):
                try:
                    if json.loads(Path(p).read_text()).get("status") == "sending":
                        sending.append(Path(p).stem)
                except (OSError, ValueError):
                    sending.append(Path(p).stem + ":unreadable")
            pre["proxy_sending"] = sending
            manifests, others = [], {}
            for p in glob.glob(str(service_root / "services" / "*.json")):
                try:
                    found = json.loads(Path(p).read_text())
                    if found.get("state_dir") == str(S.resolve()):
                        manifests.append(p)
                    elif found.get("desired_state") == "running":
                        env_m = found.get("environment")
                        others[str(found.get("id") or Path(p).stem)] = env_m if isinstance(env_m, dict) else {}
                except (OSError, ValueError, AttributeError):
                    pass
            if len(manifests) != 1:
                finish(pre=pre, error=f"expected one manifest for {S} in {service_root}/services, found {manifests}")
            manifest = json.loads(Path(manifests[0]).read_text())

            if in_proc and packed_env is None:
                try:
                    from covey.core import env as core_env
                    from covey.core.ignored_env import loosened
                    from covey.service.manager import runtime_environment
                    mine = runtime_environment(run_env)
                    theirs = core_env.canonical(manifest.get("environment") or {})
                    with _with_env(run_env):
                        pre["permission_env"] = (
                            sorted(set(loosened(theirs) + loosened(mine)))
                            + [f"service {name}: {line}" for name, env_o in sorted(others.items()) for line in loosened(env_o)]
                        )
                except _Finish:
                    raise
                except Exception as exc:
                    finish(error=f"env pre-check failed: {exc}")
            else:
                env_code = ("import json; from covey.service.manager import runtime_environment; "
                            "print(json.dumps(runtime_environment()))")
                mine = json_of(["python3", "-B", "-c", env_code], repo, "runtime_environment()")
                canon_code = "import json, sys; from covey.core import env; print(json.dumps(env.canonical(json.loads(sys.argv[1]))))"
                theirs = json_of(["python3", "-B", "-c", canon_code, json.dumps(manifest.get("environment") or {})],
                                 repo, "env.canonical()")
                loose_code = ("import json, sys; from covey.core.ignored_env import loosened; "
                              "print(json.dumps(sorted(set(loosened(json.loads(sys.argv[1])) + loosened(json.loads(sys.argv[2]))))"
                              " + [f'service {name}: {line}' for name, env in sorted(json.loads(sys.argv[3]).items())"
                              " for line in loosened(env)]))")
                pre["permission_env"] = json_of(["python3", "-B", "-c", loose_code, json.dumps(theirs), json.dumps(mine),
                                                 json.dumps(others)], repo, "loosened()", env=packed_env)

            pre["env_names"] = len(theirs)
            pre["env_missing"] = sorted(set(theirs) - set(mine))
            pre["env_extra"] = sorted(set(mine) - set(theirs))
            pre["env_value_diff"] = sorted(k for k in set(mine) & set(theirs) if mine[k] != theirs[k])
            live = manifest.get("command") or []
            planned = [shutil.which("python3", path=run_env.get("PATH")) or "python3", "-B"]
            same = live[:2] == planned and live[3:] == BRIDGE_ARGS
            pre["command_diff"] = {} if same else {"live": live[:2] + live[3:], "planned": planned + BRIDGE_ARGS}
            if exts:
                pre["core_lock_mismatch"] = [f"{path.name}: core.lock {lock} vs --commit {commit[:8]}" for path, _, lock in exts
                                             if lock and not commit.startswith(lock) and not lock.startswith(commit[:len(lock)])]
                pre["extension_env"] = sorted({name for env_e in (manifest.get("environment") or {}, mine) for name in env_e
                                               if name.removeprefix("COVEY_").removeprefix("LARK_BRIDGE_")
                                               in ("EXTENSION_PATH", "EXTENSIONS")})
                if pre["extension_env"]:
                    pre["extension_env_note"] = ("COVEY_EXTENSION_PATH / COVEY_EXTENSIONS override the release's extensions/: "
                                                 "unset them in the shell and re-register without them")

            def extension_checks():
                probe = release if (release / "bin" / "covey_bridge.py").exists() else run / "tmp" / "extension-check-release"
                try:
                    if probe != release:
                        shutil.rmtree(probe, ignore_errors=True)
                        cmd = ["python3", "-B", "-I", str(root_dir / "scripts" / "assemble_release.py"), "--core", str(repo),
                               "--core-ref", commit, "--out", str(probe), "--no-code-map"]
                        for path, sha, _ in exts:
                            cmd += ["--ext", str(path), "--ext-ref", sha]
                        built = sh(cmd, timeout=600, log="extension-check-assemble.log")
                        if built.returncode:
                            return [f"assembling the release to check failed: {(built.stderr or built.stdout).strip()[-300:]}"], []
                    if "deploy-check" not in sh(["python3", "-B", "bin/covey_plugins.py", "--help"], cwd=probe).stdout:
                        return [], ["this release's core has no covey_plugins.py deploy-check: extensions not checked"]
                    done = sh(["python3", "-B", "bin/covey_plugins.py", "deploy-check", "--harness-config", HARNESS_CONFIG],
                              cwd=probe, timeout=300, log="extension-check.log")
                    try:
                        said = json.loads(done.stdout.strip().splitlines()[-1])
                        return list(said.get("problems") or []), list(said.get("notes") or [])
                    except (ValueError, IndexError, AttributeError):
                        return [f"deploy-check failed (exit {done.returncode}): {(done.stderr or done.stdout).strip()[-300:]}"], []
                except subprocess.TimeoutExpired as exc:
                    return [f"extension checks timed out: {exc}"], []
                finally:
                    if probe != release:
                        shutil.rmtree(probe, ignore_errors=True)

            if exts:
                pre["extension_checks"], pre["extension_notes"] = extension_checks()

            def live_commits(entry):
                try:
                    rel = Path(entry).resolve().relative_to((DATA / "releases").resolve())
                except (ValueError, OSError, TypeError):
                    return None, []
                rid = rel.parts[0] if len(rel.parts) > 1 else None
                if not rid:
                    return None, []
                try:
                    lines = (DATA / "releases" / rid / "RELEASE_MANIFEST").read_text().splitlines()
                    found = [ln.split()[1] for ln in lines if ln.split()[:1] in (["core"], ["extension"]) and len(ln.split()) > 1]
                except OSError:
                    found = []
                return rid, found or rid.split("-")

            def not_after(live_sha, checkout, new_sha, what):
                full = sh(["git", "rev-parse", "--verify", "--quiet", f"{live_sha}^{{commit}}"], cwd=checkout).stdout.strip()
                if not full:
                    return f"{what}: the live {live_sha[:12]} is not in {checkout} (fetch it first)"
                if sh(["git", "merge-base", "--is-ancestor", full, new_sha], cwd=checkout).returncode:
                    return f"{what}: {new_sha[:8]} does not contain the live {full[:8]} (an older or another line)"
                return None

            live_id, live_shas = live_commits(live[2] if len(live) > 2 else None)
            pre["live_release"] = live_id
            pairs = [(live_shas[0], repo, commit, "core")] if live_shas else []
            if live_shas and len(live_shas) - 1 == len(exts):
                pairs += [(sha, path, new, f"extension {path.name}") for sha, (path, new, _) in zip(live_shas[1:], exts)]
            pre["rollback"] = [why for why in (not_after(*pair) for pair in pairs) if why]
            old = before.get("status") or {}
            result.update(pre=pre, old={"generation": old.get("generation"), "pid": (old.get("process") or {}).get("pid")})
            blocked = [k for k in ("restart_blockers", "creating_worktree", "proxy_sending",
                                   "env_missing", "env_extra", "env_value_diff", "permission_env", "command_diff",
                                   "extension_env", "core_lock_mismatch", "extension_checks", "rollback") if pre.get(k)
                       and not (k == "command_diff" and args.allow_command_change)
                       and not (k == "extension_checks" and args.allow_extension_checks)
                       and not (k == "rollback" and args.allow_rollback)
                       and not (k == "core_lock_mismatch" and args.allow_core_mismatch)]
            if blocked:
                finish(error=f"pre-checks failed: {blocked}")
            if args.check_only:
                finish(ok=True, note="check only, nothing deployed")

            # ---- pack and bootstrap
            live_runners = runners()
            result["runners_before"] = {str(pid): job for pid, job in sorted(live_runners.items())}
            if not (release / "bin" / "covey_bridge.py").exists():
                release.mkdir(parents=True, exist_ok=True)
                if exts:
                    cmd = ["python3", "-B", "-I", str(root_dir / "scripts" / "assemble_release.py"), "--core", str(repo),
                           "--core-ref", commit, "--out", str(release)]
                    for path, sha, _ in exts:
                        cmd += ["--ext", str(path), "--ext-ref", sha]
                    pack = sh(cmd, timeout=600, log="assemble.log")
                    what = "assemble_release.py"
                else:
                    pack = subprocess.run(f"git archive {commit} | tar -x -C '{release}'", shell=True, cwd=repo,
                                          env=run_env, capture_output=True, text=True, timeout=300)
                    what = "git archive"
                if pack.returncode:
                    finish(error=f"{what} failed: {pack.stderr[-500:]}")
            GATE_SECONDS = 300
            gate = Path(args.restart_gate) if args.restart_gate else None
            if gate is not None:
                gate.mkdir(parents=True, exist_ok=True)
                (gate / ".ready").write_text(json.dumps({"release_id": release_id, "release": str(release)}))
                os.replace(gate / ".ready", gate / "ready")
            try:
                if in_proc and Path(planned[0]).resolve() == Path(sys.executable).resolve():
                    scripts_dir = str(root_dir / "scripts")
                    if scripts_dir not in sys.path:
                        sys.path.insert(0, scripts_dir)
                    import precompile_release  # noqa: E402
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                        info = precompile_release.precompile(release)
                    log_text = buf.getvalue()
                    if not info["ok"]:
                        log_text += f"precompile_release: warning, not compiled: {info['failed']}\n"
                    log_text += json.dumps(info, ensure_ascii=False) + "\n"
                    (run / "precompile.log").write_text(log_text, encoding="utf-8")
                    result["precompile"] = info
                else:
                    comp = sh([planned[0], "-B", "-I", str(root_dir / "scripts" / "precompile_release.py"), str(release)],
                              timeout=600, log="precompile.log")
                    try:
                        result["precompile"] = json.loads(comp.stdout.strip().splitlines()[-1])
                    except (ValueError, IndexError):
                        result["precompile"] = {"ok": False, "exit": comp.returncode,
                                                "failed": [(comp.stderr or comp.stdout)[-200:]]}
            except _Finish:
                raise
            except Exception as exc:
                result["precompile"] = {"ok": False, "failed": [str(exc)]}
            if gate is not None:
                held_at = time.monotonic()
                while not (gate / "restart").exists() and time.monotonic() - held_at < GATE_SECONDS:
                    time.sleep(gate_poll)
                result["restart_gate"] = {"waited": round(time.monotonic() - held_at, 1),
                                          "timed_out": not (gate / "restart").exists()}
            boot = sh(["./scripts/bootstrap_harness_bridge.sh", *BOOTSTRAP], cwd=release, timeout=300, log="bootstrap.log")
            result["bootstrap_exit"] = boot.returncode
            if boot.returncode:
                finish(error="bootstrap failed, see bootstrap.log")

            # ---- post-checks
            DOCTOR_SETTLE = 90
            post = {}
            deadline = time.time() + 240
            started, after = None, None
            while time.time() < deadline:
                started, after = log_after_start(release_id)
                if started and sum("ready event_key=" in line for line in after) >= 2:
                    break
                time.sleep(3)
            post["started_line"] = started
            post["ready_lines"] = sum("ready event_key=" in line for line in after or [])
            pending = {}
            while started and time.time() < deadline:
                _, after = log_after_start(release_id)
                text = "\n".join(after or [])
                pending = {pid: job for pid, job in live_runners.items()
                           if f"adopted task runner job=#{job} pid={pid}" not in text and _pid_alive(pid)}
                if not pending:
                    break
                time.sleep(3)
            text = "\n".join(after or [])
            post["adopted"] = sorted(int(m) for m in re.findall(r"adopted task runner job=#(\d+)", text))
            post["not_adopted_alive"] = {str(pid): job for pid, job in pending.items()}
            post["ended_meanwhile"] = sorted(job for pid, job in live_runners.items() if not _pid_alive(pid))
            now = status(release)
            st = now.get("status") or {}
            pid = (st.get("process") or {}).get("pid")
            cmdline = _pid_cmdline(pid)
            post.update(generation=st.get("generation"), pid=pid, health=(st.get("health") or {}).get("status"),
                        cmdline_release=any(a.startswith(str(release) + "/") for a in cmdline))
            workers = (st.get("health") or {}).get("workers") or {}
            post["workers_proxy"] = workers.get("proxy") if "proxy" in workers else "absent"
            doctor_until = time.time() + DOCTOR_SETTLE
            tries = 0
            while True:
                tries += 1
                doctor = sh(["python3", "-B", "bin/covey_doctor.py", "--runtime-only"], cwd=release, timeout=180, log="doctor.log")
                if doctor.returncode == 0 or time.time() >= doctor_until:
                    break
                time.sleep(10)
            post["doctor_exit"] = doctor.returncode
            post["doctor_tries"] = tries
            check = sh(["python3", "-B", "bin/covey_app_setup.py", "check", "--profile", args.profile, "--app-id", args.app_id,
                        "--json"], cwd=release, timeout=120, log="app-check.log")
            try:
                post["app_config"] = json.loads(check.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError, AttributeError):
                post["app_config"] = {"exit": check.returncode}
            post["errors_after_start"] = [(line[:297] + "..." if len(line) > 300 else line) for line in after or []
                                          if "Traceback" in line or " failed" in line or "ERROR" in line][:10]
            ok = (bool(started) and post["ready_lines"] >= 2 and post["cmdline_release"] and doctor.returncode == 0
                  and post["workers_proxy"] in (True, "absent") and not pending)
            finish(ok=ok, post=post)
        finally:
            if held is not None:
                with contextlib.suppress(OSError):
                    os.close(held)
    except _Finish as done:
        return done.code


if __name__ == "__main__":
    sys.exit(main())
