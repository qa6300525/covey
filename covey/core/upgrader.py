"""Where a bot's upgrader is (docs/deploy.md 定时自动升级): ``upgrade.json``, ``{"by", "status": [argv], "run": [argv]}``, how the
page's 版本与更新 and the daily COVEY_AUTO_UPGRADE check and upgrade one bot. app/panels/self_upgrade.py reads it; the installer that can
upgrade the bot writes it (service/installer.py and scripts/upgrade.sh for a core checkout, an extension's own installer for a
release).

One data home can hold several bots, each with a state directory of its own under one service root. A bot's upgrader is
``<its state dir>/upgrade.json``; ``<data home>/upgrade.json`` is the one from before (read by a Bridge whose state directory has
none, and by a Bridge of an older release). An installer writes the bot's own every time and the data home's only while that bot
is the only one of its service root: upgrading one bot of several never turns how another checks and upgrades itself into its
own (T1091). Stdlib and core/state.py only.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

from covey.core.state import atomic_write_bytes

NAME = "upgrade.json"
# What a bot's upgrades leave in its state directory, under FOLDER: the last check (app/panels/self_upgrade.py ``check``), the last
# upgrade from the page or CLI (``start`` / ``record_cli_upgrade``) and the day's attempt of the daily automatic upgrade
# (app/panels/auto_upgrade.py).
FOLDER, STATUS, RUN, AUTO = "upgrade", "status.json", "run.json", "auto.json"
SPAWN_SECONDS = 30
TAIL_LINES = 8
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_URL_CREDS = re.compile(r"(https?://)([^/@\s]+)@")
_SSH_AUTH_HINTS = (
    "permission denied (publickey)",
    "host key verification failed",
    "could not read from remote repository",
    "sign_and_send_pubkey",
    "no such identity",
    "key verification failed",
)
_HTTPS_AUTH_HINTS = (
    "terminal prompts disabled",
    "could not read username",
    "could not read password",
    "authentication failed",
    "invalid username or token",
    "invalid username or password",
    "returned error: 401",
    "returned error: 403",
)
_NETWORK_HINTS = (
    "timed out",
    "failed to connect",
    "could not resolve host",
    "connection refused",
    "connection reset",
    "recv failure",
    "unable to access",
    "network is unreachable",
    "temporary failure in name resolution",
    "proxy",
    "ssl",
    "gnutls",
    "openssl",
)
_PROXY_CMD = "git -C <仓库> config http.https://github.com.proxy http://127.0.0.1:<端口>"
BLOCKER_JSON_PREFIX = "[拦下JSON] "
PRECHECK_SAID_ONLY = frozenset({
    "deploy_running", "env_names", "live_release", "extension_env_note", "extension_notes", "extension_disable",
    "personal_notes", "switches_on", "shell_startup_env", "shell_startup_note", "deprecated_in_use",
})
# Authoritative mapping of deploy_bridge.sh blocking pre-check keys -> (title, suggested action), shared by self_upgrade and installers.
PRECHECK_META = {
    "rollback": ("当前运行版本与目标版本存在分叉或回退", "先确认本地分叉提交，再在终端执行升级或显式回滚"),
    "restart_blockers": ("仍有任务或操作阻断服务重启", "等待当前任务结束或处理完阻断项后再试"),
    "creating_worktree": ("有工作区正在创建", "等待工作区创建完成后再重试"),
    "proxy_sending": ("本地代理正在发送消息", "稍候片刻再重试"),
    "env_missing": ("服务缺少现网已有的环境变量", "核对服务环境变量配置，补齐后再试"),
    "env_extra": ("当前环境多出未登记的环境变量", "清理多余环境变量后再试"),
    "env_value_diff": ("服务环境变量值与现网不一致", "核对服务环境变量值，确认一致后再试"),
    "permission_env": ("权限环境变量与现网不一致", "核对服务权限配置后再试"),
    "command_diff": ("服务启动命令与现网配置不一致", "核对启动参数后再试"),
    "core_lock_mismatch": ("核心与扩展版本锁定不一致", "先同步扩展与核心仓库后再升级"),
    "extension_env": ("扩展所需的环境变量不完整", "补齐扩展所需环境变量后再试"),
    "extension_checks": ("扩展自检未通过", "修复报错扩展，或先暂时停用该扩展后再升级"),
    "personal_problems": ("个人扩展仓库状态异常", "修复数据根扩展目录下的异常仓库后再试"),
    "dropped_config": ("服务配置包含已废弃参数", "移除已废弃配置项后再升级"),
    "archive": ("现网目录或归档校验未通过", "在终端核对现网发布目录状态后再试"),
}


def blocker_detail(value, limit: int = 200) -> str:
    """Format one deploy_bridge.sh pre-check value into a bounded plain string with explicit ellipsis on truncation."""
    if isinstance(value, str):
        text = value.strip()
    elif isinstance(value, list):
        text = "；".join(str(item).strip() for item in value if str(item).strip())
    elif isinstance(value, dict):
        text = "；".join(f"{k}: {v}" for k, v in value.items() if v not in (None, "", [], {}))
    else:
        text = "" if value is True else str(value).strip()
    return (text[:limit - 1].rstrip() + "…") if len(text) > limit else text


def precheck_blockers(result: dict) -> list[dict]:
    """Build structured blocker entries ({code, title, detail, action}) from a deploy_bridge.sh pre-check JSON result."""
    pre = result.get("pre") or {}
    items = []
    for key, value in pre.items():
        if not value or key in PRECHECK_SAID_ONLY:
            continue
        title, action = PRECHECK_META.get(str(key), (f"升级前检查未通过（{key}）", "展开升级日志查看具体原因"))
        items.append({"code": str(key), "title": title, "detail": blocker_detail(value), "action": action})
    if not items and result.get("error"):
        items.append({"code": "precheck_error", "title": "升级前检查失败", "detail": blocker_detail(result["error"]),
                      "action": "展开升级日志查看具体原因"})
    return items


def places(home, state_dir=None) -> list:
    """Where the Bridge of ``state_dir`` looks for its upgrader, in order: the first of them that exists is it."""
    return ([Path(state_dir) / NAME] if state_dir else []) + [Path(home) / NAME]


def used(home, state_dir=None) -> Path | None:
    """The upgrader the Bridge of ``state_dir`` goes by (``places``: the first that exists); None when there is none."""
    return next((path for path in places(home, state_dir) if path.exists()), None)


def only_one(service_root, state_dir) -> bool:
    """Whether the service root registers no bot but the one of ``state_dir`` (``services/*.json`` with a ``state_dir``)."""
    mine = os.path.realpath(str(state_dir))
    for path in Path(service_root).joinpath("services").glob("*.json"):
        try:
            found = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(found, dict) and found.get("state_dir") and os.path.realpath(str(found["state_dir"])) != mine:
            return False
    return True


def write(home, state_dir, record, *, alone, keep=lambda found: False) -> list:
    """``record`` as the upgrader of the bot of ``state_dir``, and as the data home's when the bot is ``alone`` in it. Nothing when
    the one the bot uses now (its own, else the data home's while it is alone there) is one ``keep(found)`` (its JSON object) says
    to leave, another installer's; never over such a file either. The paths written; OSError when one cannot be."""
    own = Path(state_dir) / NAME if state_dir else None
    shared = Path(home) / NAME

    def kept(path):
        try:
            found = json.loads(path.read_text())
        except (OSError, ValueError):
            return False
        return isinstance(found, dict) and bool(keep(found))

    used = own if own is not None and own.exists() else shared if alone else None
    if used is not None and kept(used):
        return []
    written = []
    for path in ([own] if own is not None else []) + ([shared] if alone else []):
        if kept(path):
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        # Not write_private_text: the data home's folder keeps its mode. No store note: not a record.
        atomic_write_bytes(path, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), notify=False)
        written.append(path)
    return written


def _has_ssh_override(src, repo=None) -> bool:
    """Whether the environment or git ``core.sshCommand`` already configures a custom SSH command."""
    if str(src.get("GIT_SSH_COMMAND") or "").strip() or str(src.get("GIT_SSH") or "").strip():
        return True
    cmd = ["git", *(["-C", str(repo)] if repo else []), "config", "--get", "core.sshCommand"]
    probe_env = {**src, "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat"}
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            env=probe_env,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0 and bool(res.stdout.strip())


def non_interactive_git_env(base=None, repo=None, inject_ssh: bool = True) -> dict[str, str]:
    """Environment for background git commands: fails fast instead of waiting on terminal prompts or pagers.

    Respects existing ``GIT_SSH_COMMAND``, ``GIT_SSH``, or repo/global ``core.sshCommand`` without overriding them.
    Pass ``inject_ssh=False`` when the target git repository is unknown so a parent process does not shadow a
    child repository's own ``core.sshCommand``.
    """
    src = os.environ if base is None else base
    env = {
        **src,
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        "GIT_PAGER": "cat",
    }
    if inject_ssh and not _has_ssh_override(src, repo=repo):
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=15"
    return env


def sanitize_git_text(text: str, limit: int = 240) -> str:
    """Collapse git output to one line, redact URL credentials, and mark truncation explicitly."""
    cleaned = _URL_CREDS.sub(r"\1***@", " ".join(str(text or "").split()))
    if len(cleaned) <= limit:
        return cleaned
    return "…" + cleaned[-(limit - 1):].lstrip()


def classify_fetch_error(stderr: str, returncode: int = 1) -> dict[str, str]:
    """Classify a non-interactive git fetch failure into actionable SSH or repo-scoped proxy guidance."""
    detail = sanitize_git_text(stderr, 220)
    low = detail.lower()
    if any(hint in low for hint in _SSH_AUTH_HINTS):
        code = "fetch_auth"
        title = "SSH 非交互鉴权失败，无法拉取远端更新"
        action = f"请配置免密 SSH 密钥与 known_hosts（可用 ssh -T git@github.com 验证），或改用 HTTPS 并配仓库级局部代理（{_PROXY_CMD}）"
    elif any(hint in low for hint in _HTTPS_AUTH_HINTS):
        code = "fetch_auth"
        title = "HTTPS 非交互鉴权失败（后台无法弹窗输入密码）"
        action = f"请改用免密 SSH 远端地址，或为仓库配置免交互凭据与仓库级局部代理（{_PROXY_CMD}）"
    elif "another git process seems to be running" in low or "cannot lock ref" in low or (
            "unable to create" in low and ".lock" in low):
        code = "fetch_lock"
        title = "仓库正被另一个 git 进程拉取（锁冲突）"
        action = "稍候片刻重试即可，无需手动清理"
    elif returncode == 124 or any(hint in low for hint in _NETWORK_HINTS):
        code = "fetch_network"
        title = "无法连接远端仓库（超时或网络/代理不通）"
        action = f"请配置免密 SSH，或为该仓库配置仓库级局部代理（{_PROXY_CMD}），无需改全局代理；仅用本地提交可加 --no-fetch"
    else:
        code = "fetch_failed"
        title = "git fetch 拉取远端更新失败"
        action = f"请检查 SSH 密钥、网络连接或仓库级局部代理（{_PROXY_CMD}）后再试；仅用本地提交可加 --no-fetch"
    summary = f"{title}（{detail}）" if detail else title
    return {"code": code, "title": title, "detail": detail, "action": action, "message": f"{summary}；{action}"}


def normalize_release(release) -> str:
    """Shorten a bare 40-character core commit SHA to 8 characters to match upgrader status fields."""
    text = str(release or "").strip()
    return text[:8] if _FULL_SHA.fullmatch(text) else text


def record_cli_upgrade(state_dir, home, release, previous="", code=0, log="", tail=(), scope="all", now=None) -> bool:
    """Record a completed CLI or hot-update upgrade into ``<state>/upgrade/run.json`` so the web settings page clears
    older failure notices. Skips when no upgrader or prior run record exists, or while a page/auto wrapper is active."""
    state = Path(state_dir)
    run_path = state / FOLDER / RUN
    if not run_path.exists() and used(Path(home), state) is None:
        return False
    now = time.time() if now is None else float(now)
    try:
        existing = json.loads(run_path.read_text())
    except (OSError, ValueError):
        existing = {}
    if isinstance(existing, dict) and existing.get("state") == "running" and "code" not in existing:
        pid = existing.get("pid")
        if pid:
            try:
                os.kill(int(pid), 0)
                return False
            except (OSError, ValueError, TypeError):
                pass
        elif now - float(existing.get("started_at") or 0) < SPAWN_SECONDS:
            return False
    outcome_state = "done" if code == 0 else "partial" if code == 4 else "failed"
    record = {
        "state": outcome_state,
        "by": "cli",
        "scope": str(scope or "all"),
        "from": normalize_release(previous),
        "to": normalize_release(release),
        "code": int(code),
        "finished_at": now,
        "log": str(log or ""),
        "tail": [str(line).rstrip() for line in tail if str(line).strip()][-TAIL_LINES:],
    }
    run_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(run_path, (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"), notify=False)
    return True
