#!/usr/bin/env python3
"""日常升级（docs/deploy.md 日常升级）：由 scripts/upgrade.sh 调用，把 ./install 装的机器人换到上游的新提交。"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path


class _Stop(Exception):
    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


KNOWN = ("--harness", "--state-dir", "--workdir", "--profile", "--app-id", "--harness-config")
USERS = ("covey_runner.py", "covey_bridge.py", "covey_butler_mcp.py", "lark_task_runner.py", "lark_harness_bridge.py",
         "bridge_main_mcp.py", "covey_main_mcp.py")
PRE_WORDS = {
    "restart_blockers": "有任务重启会被打断：等它们结束再升级（python3 -B bin/covey_service.py status --state-dir {state} 的 restart_blockers）",
    "creating_worktree": "有启动卡正在建独立 worktree：等它建完再升级",
    "proxy_sending": "有代答批次正在发：等它发完再升级",
    "env_missing": "服务清单里有、这次没带上的变量：{value}",
    "env_extra": "这次多带了服务清单里没有的变量：{value}",
    "env_value_diff": "和服务清单的值不一样的变量：{value}",
    "permission_env": "清单里留着已不生效的权限变量：{value}；按 docs/troubleshooting.md「权限变量让诊断或部署失败」去掉后再升级",
    "command_diff": "这次要注册的启动命令和现网的不一样：照 docs/deploy.md「升级与回滚」手工部署",
    "rollback": "要部署的提交没包含现网的提交：{value}",
    "extension_env": "清单或终端里有 COVEY_EXTENSIONS / COVEY_EXTENSION_PATH：{value}",
}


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


def main(argv: list[str] | None = None, *, root: Path | str | None = None,
         env: dict[str, str] | None = None, deploy_runner=None) -> int:
    if argv is None:
        root_dir = Path(sys.argv[1]).resolve()
        cli_args = sys.argv[2:]
    else:
        root_dir = Path(root).resolve() if root is not None else Path(__file__).resolve().parent.parent
        cli_args = list(argv)

    if str(root_dir) not in sys.path:
        sys.path.insert(0, str(root_dir))
    from covey.core.paths import data_home, service_root
    from covey.service.manager import persistable

    run_env = dict(os.environ if env is None else env)

    def say(text=""):
        print(text, flush=True)

    def stop(code, why, next_step=""):
        say(f"升级停在这里：{why}")
        if next_step:
            say(f"下一步：{next_step}")
        raise _Stop(code)

    try:
        ap = argparse.ArgumentParser(prog="upgrade.sh", description="把 ./install 装的机器人升级到上游的新提交（docs/deploy.md 日常升级）")
        ap.add_argument("--dry-run", action="store_true", help="只取新提交、跑部署前的检查，不部署、不动检出")
        ap.add_argument("--state-dir", help="要升级的机器人的状态目录（服务根下只有一个机器人时不用给）")
        ap.add_argument("--ref", help="升级到哪个提交（默认当前分支的上游，没有上游时 origin/main）")
        ap.add_argument("--no-fetch", action="store_true", help="不 git fetch，只用本地已有的提交")
        ap.add_argument("--repo", default=str(root_dir), help=argparse.SUPPRESS)
        args = ap.parse_args(cli_args)
        repo = Path(args.repo).resolve()

        def git(*gargs, timeout=120):
            try:
                return subprocess.run(["git", *gargs], cwd=repo, env=run_env, capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                return subprocess.CompletedProcess(gargs, 124, "", f"git {gargs[0]} timed out after {timeout} s")

        def short(sha):
            return sha[:8]

        # ---- 1. the checkout and the commit to go to
        if not shutil.which("git", path=run_env.get("PATH")):
            stop(2, "找不到 git")
        if git("rev-parse", "--git-dir").returncode:
            stop(2, f"{repo} 不是 git 检出")
        dirty = [line for line in git("status", "--porcelain", "--untracked-files=no").stdout.splitlines() if line.strip()]
        if dirty:
            stop(1, "检出里有没提交的改动：" + "、".join(line[3:] for line in dirty[:5]),
                 "先提交或 git stash，再运行 scripts/upgrade.sh（升级部署的是提交，不含没提交的改动）")
        ref = args.ref
        if not ref:
            upstream = git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
            ref = upstream.stdout.strip() if upstream.returncode == 0 and upstream.stdout.strip() else "origin/main"
        if not args.no_fetch:
            remotes = git("remote").stdout.split()
            remote = ref.split("/", 1)[0] if "/" in ref and ref.split("/", 1)[0] in remotes else None
            fetched = git("fetch", "--quiet", *([remote] if remote else []))
            if fetched.returncode:
                stop(1, "git fetch 没成功：" + " ".join((fetched.stderr or fetched.stdout).split())[-300:],
                     "检查网络或代理后再试；只用本地已有的提交时加 --no-fetch")
        target = git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").stdout.strip()
        if not target:
            stop(2, f"找不到 {ref}", "用 --ref 指定要升级到的提交或分支（比如 origin/main）")
        head = git("rev-parse", "HEAD").stdout.strip()
        if git("merge-base", "--is-ancestor", head, target).returncode:
            ahead = git("rev-list", "--count", f"{target}..{head}").stdout.strip() or "?"
            stop(1, f"检出里有 {ref} 没有的提交（{ahead} 个）：升级会部署 {ref}，不含它们",
                 "要部署检出现在的提交：scripts/upgrade.sh --ref HEAD；要跟上游一致，先自己处理这些提交（本脚本不强制拉取、不重置）")
        newer = git("rev-list", "--count", f"{head}..{target}").stdout.strip() or "0"

        # ---- 2. the service
        with _with_env(run_env):
            sroot = Path(service_root())
            dhome_default = data_home()
        manifests = []
        for path in sorted((sroot / "services").glob("*.json")):
            try:
                found = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(found, dict) and found.get("state_dir") and isinstance(found.get("command"), list):
                manifests.append(found)
        if args.state_dir:
            wanted = os.path.realpath(os.path.expanduser(args.state_dir))
            manifests = [m for m in manifests if os.path.realpath(m["state_dir"]) == wanted]
            if not manifests:
                stop(2, f"服务根 {sroot} 里没有状态目录是 {wanted} 的机器人",
                     "看 python3 -B bin/covey_service.py status --state-dir <状态目录>")
        elif len(manifests) > 1:
            stop(2, f"服务根 {sroot} 里有 {len(manifests)} 个机器人",
                 "用 --state-dir 指定要升级的那个：" + "、".join(m["state_dir"] for m in manifests))
        if not manifests:
            stop(2, f"服务根 {sroot} 里没有注册的机器人",
                 "还没装就先 ./install；数据根不在默认位置时先 export COVEY_DATA_HOME=<数据根>（或 COVEY_SERVICE_ROOT）")
        manifest = manifests[0]
        state = manifest["state_dir"]
        if manifest.get("desired_state") != "running":
            stop(1, "这个机器人停着", f"先 python3 -B bin/covey_service.py start --state-dir {state}，再升级")
        saved = manifest.get("environment") if isinstance(manifest.get("environment"), dict) else {}
        data_val = next((saved[k] for k in ("LARK_BRIDGE_DATA_HOME", "COVEY_DATA_HOME") if saved.get(k)), dhome_default)
        data = Path(data_val).expanduser()
        command = [str(part) for part in manifest["command"]]
        entry = Path(command[2]) if len(command) > 2 else None
        live_id, live_core, with_extensions = None, None, False
        try:
            rel = entry.resolve().relative_to((data / "releases").resolve()) if entry else None
        except (ValueError, OSError):
            rel = None
        if rel is not None and len(rel.parts) > 1:
            live_id = rel.parts[0]
            try:
                rows = [line.split() for line in (data / "releases" / live_id / "RELEASE_MANIFEST").read_text().splitlines()]
            except OSError:
                rows = []
            live_core = next((row[1] for row in rows if row[:1] == ["core"] and len(row) > 1), None)
            with_extensions = any(row[:1] == ["extension"] for row in rows) or ("-" in live_id and not rows)
            if live_core is None and re.fullmatch(r"[0-9a-f]{40}", live_id):
                live_core = live_id
        if with_extensions:
            stop(1, f"这个机器人的现网 release（{live_id}）带着扩展",
                 "按扩展自己的升级说明做（它底下也用 scripts/deploy_bridge.sh，要加 --ext-repo）")

        def in_use():
            if live_id is not None:
                return False
            proc = Path("/proc")
            prefix = str(repo) + "/bin/"
            if not proc.is_dir():
                try:
                    out = subprocess.check_output(["ps", "-axww", "-o", "args="], text=True, stderr=subprocess.DEVNULL, timeout=5)
                except (OSError, subprocess.SubprocessError):
                    return True
                return any(any(a.startswith(prefix) and a.endswith(USERS) for a in line.split()) for line in out.splitlines())
            for item in proc.glob("[0-9]*/cmdline"):
                try:
                    argv_p = item.read_bytes().split(b"\0")
                except OSError:
                    continue
                if any(a.decode(errors="replace").startswith(prefix) and a.decode(errors="replace").endswith(USERS) for a in argv_p):
                    return True
            return False

        def fast_forward():
            if head == target:
                return
            if in_use():
                say(f"检出先不快进：还有任务进程用着检出里的代码。它们结束后运行 git -C {repo} merge --ff-only {short(target)}，"
                    "或下次运行 scripts/upgrade.sh 时自动补上")
                return
            merged = git("merge", "--ff-only", "--quiet", target)
            if merged.returncode:
                say(f"检出没能快进到 {short(target)}（{' '.join((merged.stderr or merged.stdout).split())[-200:]}）：机器人已经是新版本，"
                    f"检出自己运行 git -C {repo} merge --ff-only {short(target)}")
            else:
                say(f"检出已快进到 {short(target)}")

        say("升级 Covey")
        say(f"    检出      {repo}（{short(head)}）")
        say(f"    升到      {ref} = {short(target)}" + (f"（比检出新 {newer} 个提交）" if newer != "0" else ""))
        say(f"    机器人    {state}（现网：" + (f"release {live_id}" if live_id else "直接从检出运行") + "）")
        if (live_core if live_id is not None else head) == target:
            say(f"已经是最新（{short(target)}），不用升级。")
            if not args.dry_run:
                fast_forward()
            return 0

        # ---- 3. dependencies
        python = command[0] if command else "python3"
        try:
            same_py = Path(python).exists() and Path(python).resolve() == Path(sys.executable).resolve()
        except OSError:
            same_py = False
        if same_py:
            version = "True" if sys.version_info >= (3, 10) else "False"
        else:
            try:
                version = subprocess.run([python, "-c", "import sys; print(sys.version_info >= (3, 10))"], capture_output=True,
                                         text=True, timeout=30).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                version = ""
        if version != "True":
            stop(1, f"服务用的 Python 不能用或低于 3.10：{python}", "装好 Python 3.10+，用它重新运行 ./install 注册服务，再升级")
        if not shutil.which("lark-cli", path=saved.get("PATH", "")):
            say("提示：服务的 PATH 里找不到 lark-cli（机器人收发消息要用它）；升级照常做，之后用 ./install 检查")

        # ---- 4. the service's own environment and the pre-check
        deploy_env = {key: value for key, value in run_env.items() if not persistable(key)}
        deploy_env.update({key: value for key, value in saved.items() if isinstance(value, str)})
        values, options, rest = {}, [], command[3:]
        index, sandboxed = 0, False
        while index < len(rest):
            word = rest[index]
            value = rest[index + 1] if index + 1 < len(rest) else None
            if word in KNOWN and word not in values and value is not None:
                values[word] = value
                index += 2
            elif word == "--sandbox" and not sandboxed and value == "danger-full-access":
                sandboxed = True
                index += 2
            else:
                options.append(word)
                index += 1
        missing = [name for name in ("--workdir", "--profile", "--app-id") if name not in values]
        if missing:
            stop(2, "从服务清单的启动命令里读不出 " + "、".join(missing), "照 docs/deploy.md「升级与回滚」手工部署")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        deploy = [str(repo / "scripts" / "deploy_bridge.sh"), "--repo", str(repo), "--commit", target,
                  "--workdir", values["--workdir"], "--profile", values["--profile"], "--app-id", values["--app-id"],
                  "--state-dir", state, "--harness-config", values.get("--harness-config") or str(data / "harnesses.json")]
        tail = ["--", *options] if options else []

        def run_deploy(*extra, run_dir):
            deploy_args = [*deploy[1:], "--run-dir", str(run_dir), *extra, *tail]
            if deploy_runner is not None:
                return deploy_runner(deploy_args, deploy_env)
            try:
                done = subprocess.run(["bash", deploy[0], *deploy_args], env=deploy_env, capture_output=True,
                                      text=True, timeout=1800)
            except subprocess.TimeoutExpired:
                stop(1, "部署脚本半小时没结束", f"看 {run_dir} 里的日志")
            try:
                return done.returncode, json.loads(done.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                return done.returncode, {"ok": False, "error": " ".join((done.stderr or done.stdout).split())[-300:] or f"exit {done.returncode}"}

        def explain(code, result, run_dir):
            if code == 3:
                holder = result.get("deploy_running") or {}
                stop(3, "另一个部署正在跑" + (f"（pid {holder.get('pid')}，{holder.get('started')} 开始）" if holder.get("pid") else ""),
                     "等它结束再运行 scripts/upgrade.sh")
            pre = result.get("pre") or {}
            found = []
            for key, words in PRE_WORDS.items():
                value = pre.get(key)
                if value:
                    if isinstance(value, list):
                        shown = "、".join(map(str, value))
                    else:
                        raw = json.dumps(value, ensure_ascii=False)
                        shown = raw[:297] + "..." if len(raw) > 300 else raw
                    found.append(words.format(value=shown, state=state))
            if any("HTTPS_PROXY" in str(pre.get(key)) for key in ("env_missing", "env_value_diff")):
                found.append("清单里存的是大写的 HTTPS_PROXY：照 docs/deploy.md「升级与回滚」的已知限制改存成小写的 https_proxy 再升级")
            for line in found:
                say(f"    {line}")
            stop(code or 1, result.get("error") or "部署没成功", f"日志在 {run_dir}；处理好再运行 scripts/upgrade.sh")

        runs = data / "deploy-runs"
        check_dir = runs / f"{stamp}-check"
        code, result = run_deploy("--check-only", run_dir=check_dir)
        if code or not result.get("ok"):
            say("部署前的检查没过：")
            explain(code, result, check_dir)
        say("部署前的检查都过了。")
        if args.dry_run:
            say("--dry-run：什么都没换。去掉 --dry-run 就会部署 " + short(target) + "。")
            return 0

        # ---- 5. the deploy
        say("部署中：机器人会重启，几秒内收不到消息和卡片点击（之后收下的会照常处理）；在跑的任务不中断，新进程接管它们。")
        deploy_dir = runs / stamp
        code, result = run_deploy(run_dir=deploy_dir)
        if code or not result.get("ok"):
            say("部署没成功：")
            explain(code, result, deploy_dir)
        post = result.get("post") or {}
        release = result.get("release_id") or Path(str(result.get("release") or target)).name
        say(f"升级好了：机器人第 {post.get('generation') or '?'} 代，从 release {short(release) if len(release) == 40 else release} 运行。")
        if live_id is None:
            say("之后改配置用 python3 -B bin/covey_service.py set（不要再用 ./install 改）。")
        fast_forward()
        return 0
    except _Stop as done:
        return done.code


if __name__ == "__main__":
    sys.exit(main())
