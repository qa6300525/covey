"""Codex remote-execution support: persistent isolated CODEX_HOME, CLI version/feature gate, and per-turn MCP configs."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

from covey.backends.codex import consult
from covey.core import exec_targets
from covey.core.harness import LEAD, LOOK, PROXY, READ, TOOL_LIMIT
from covey.core.process import device_of
from covey.core.state import ensure_private_dir

REMOTE_MCP_BRIDGE = (Path(__file__).resolve().parents[2] / "core" / "remote_mcp_bridge.py").resolve()
REMOTE_TURN_FILES = (Path(__file__).resolve().parent / "remote_turn_files.py").resolve()
REMOTE_HOME_DIRNAME = "codex-remote-home"
REMOTE_READ_ONLY_LIMITS = (READ, LEAD, LOOK)

MIN_CLI_VERSION = (0, 177, 0)
CLI_GATE_TIMEOUT_SECONDS = 5.0
CLI_GATE_CACHE_TTL_SECONDS = 60.0
_VERSION_RE = re.compile(r"^codex(?:-cli)?\s+v?(\d+)\.(\d+)\.(\d+)(?:[-+.\s]|$)", re.IGNORECASE)
_FEATURE_ROW_RE = re.compile(
    r"^([a-zA-Z0-9_.-]+)\s+(?:stable|experimental|under development|deprecated|removed|beta|alpha)\s+(true|false)$"
)
_SAFE_TOPIC_RE = re.compile(r"[^A-Za-z0-9._-]+")

# Local tools, execution, browser, hooks, plugins, memories, apps, host daemon/update, and automation flags forced off.
# Note: code_mode_host* is intentionally NOT disabled here because gpt-6-* models run with tool_mode=code_mode_only
# and invoke MCP tools (win_exec, bridge_turn_files) through Codex's in-process JS orchestration sandbox (which has
# no local filesystem, network, or shell APIs and can only invoke registered tools under sandbox="read-only").
DISABLED_FEATURES = (
    "apps",
    "browser_annotation_api",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "computer_use",
    "daemon_auto_start",
    "daemon_updates",
    "defer_goal_tools",
    "goals",
    "hooks",
    "image_generation",
    "in_app_browser",
    "in_app_local_automation",
    "in_app_updates",
    "mcp_connection_sharing",
    "memories",
    "multi_agent",
    "multi_agent_v2",
    "pets",
    "pets_creation",
    "plugin_sharing",
    "plugins",
    "remote_plugin",
    "shell_snapshot",
    "shell_tool",
    "skill_mcp_dependency_install",
    "skill_search",
    "sleep_tool",
    "tool_suggest",
    "unified_exec",
    "unified_exec_tty",
    "view_image",
)

# Complete audited set of default-enabled features on codex-cli 0.177.1 (empty CODEX_HOME).
# Every entry is either disabled in DISABLED_FEATURES above or audited as non-tool protocol/UI/auth/network plumbing
# (or code_mode_host*, the sandboxed in-process JS MCP tool router required by code_mode_only models).
# Any newly added default-enabled feature on a future CLI version causes check_cli_gate() to fail closed.
KNOWN_ENABLED_FEATURES = frozenset({
    *DISABLED_FEATURES,
    "api_key_cyber_access_programs",
    "api_key_model_discovery",
    "auth_elicitation",
    "bedrock_setup_wizard",
    "cli_daybreak",
    "code_mode_host",
    "code_mode_host_output_truncation",
    "code_mode_interrupt",
    "collaboration_modes",
    "command_sessions_world_state",
    "compaction_image_budget",
    "concurrent_reasoning_summaries",
    "content_item_kinds",
    "defer_async_user_messaging",
    "deferred_tool_world_state",
    "enable_request_compression",
    "fast_mode",
    "gateway_setup_wizard",
    "gcp_setup_wizard",
    "guardian_approval",
    "guardian_include_additional_context",
    "guardian_reuse_parent_compaction",
    "hide_model_catalog_in_context",
    "in_app_chat",
    "in_app_dictation",
    "in_app_voice",
    "incremental_tools",
    "incremental_tools_legacy",
    "incremental_tools_legacy_gcp",
    "instant_interrupt",
    "item_ids",
    "mcp_lazy_stdio_startup",
    "mcp_oauth_refresh_coordination",
    "mcp_shared_repl_cwd",
    "mentions_v2",
    "model_catalog_in_context",
    "model_catalog_lookup",
    "omit_skill_descriptions",
    "prediction_preserve_parent_tools",
    "realtime_conversation",
    "reasoning_effort_override",
    "resize_all_images",
    "retain_client_tool_outputs",
    "sqlite",
    "steer",
    "system_proxy_fallback",
    "terminal_resize_reflow",
    "tool_call_mcp_elicitation",
    "tool_search_always_defer_mcp_tools",
    "tui_app_server",
    "tui_workspace",
    "ultrafast_mode",
    "unbounded_connection_retries",
    "unified_image_budget",
    "untrusted_as_tool_output",
    "workspace_dependencies",
    "worktrees",
    "write_stdin_approval",
})

# Only auth.json stays linked (atomically via temp symlink + os.replace); non-auth metadata is copied into
# codex-remote-home (0600 private copies, never symlinked) so remote Codex never writes back to the owner's CODEX_HOME.
HOME_AUTH_FILE = "auth.json"
HOME_COPY_FILES = (
    "models_cache.json",
    "installation_id",
    "version.json",
)
HOME_COPY_DIRS = (
    "model-catalogs",
)

# Forbidden host artifacts actively scrubbed if ever found inside codex-remote-home.
HOME_FORBIDDEN_ENTRIES = (
    "AGENTS.md",
    "AGENTS.override.md",
    "history.jsonl",
    "rules",
    "hooks",
    "hooks.json",
    "plugins",
    "skills",
    "automations",
    "browser",
    "computer-use",
)

_GATE_LOCK = threading.Lock()
_GATE_CACHE: dict[tuple[tuple[str, ...], str, int, int, int, int], float] = {}
_HOME_LOCK = threading.Lock()


class RemoteConfigError(RuntimeError):
    """Raised when a remote-execution Codex turn cannot be safely isolated; never falls back to local execution."""


def remote_resolution(ctx) -> tuple[exec_targets.ExecTarget | None, str]:
    """Return ``(target, error)`` for a Codex turn; only ``PROXY`` and device turns are exempt."""
    if device_of(ctx):
        return None, ""
    options = getattr(ctx, "options", None) or {}
    if options.get(TOOL_LIMIT) == PROXY:
        return None, ""
    return exec_targets.resolve(getattr(ctx, "workdir", None))


def remote_target(ctx) -> exec_targets.ExecTarget | None:
    target, error = remote_resolution(ctx)
    return target if target is not None and not error else None


def remote_read_only(ctx) -> bool:
    options = getattr(ctx, "options", None) or {}
    return options.get(TOOL_LIMIT) in REMOTE_READ_ONLY_LIMITS


def remote_home_path(state_dir: str | Path) -> Path:
    return Path(state_dir) / REMOTE_HOME_DIRNAME


def remote_rollout_dir(state_dir: str | Path) -> Path:
    return remote_home_path(state_dir) / "sessions"


def _write_mode_0600(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        handle = os.fdopen(fd, "w", encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise
    with handle:
        handle.write(text)
    os.chmod(path, 0o600)


def _write_atomic_0600(path: Path, text: str) -> None:
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".cfg-", suffix=".tmp", dir=str(path.parent))
    try:
        try:
            handle = os.fdopen(tmp_fd, "w", encoding="utf-8")
        except BaseException:
            os.close(tmp_fd)
            raise
        with handle:
            handle.write(text)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def parse_cli_version(output: str) -> tuple[int, int, int] | None:
    """Parse anchored ``codex`` / ``codex-cli`` version from stdout only; conflicting or missing lines return None."""
    versions: set[tuple[int, int, int]] = set()
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _VERSION_RE.match(line)
        if match:
            versions.add((int(match.group(1)), int(match.group(2)), int(match.group(3))))
    if len(versions) != 1:
        return None
    return next(iter(versions))


def parse_enabled_features(output: str) -> tuple[set[str], int, list[str]]:
    """Parse ``codex features list`` output strictly; returns ``(enabled_names, parsed_rows, unparsed_lines)``."""
    enabled: set[str] = set()
    parsed = 0
    unparsed: list[str] = []
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "\x1b" in raw_line:
            unparsed.append(line)
            continue
        match = _FEATURE_ROW_RE.match(line)
        if not match:
            unparsed.append(line)
            continue
        name, flag = match.group(1), match.group(2)
        parsed += 1
        if flag == "true":
            enabled.add(name)
    return enabled, parsed, unparsed


def _is_script_file(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"#!"
    except OSError:
        return True


def _cache_key_for_cmd(
    cmd: tuple[str, ...],
    env: dict[str, str] | None,
) -> tuple[tuple[str, ...], str, int, int, int, int] | None:
    """Return a binary fingerprint cache key using ``env['PATH']``, or None for uncacheable wrapper commands."""
    if len(cmd) != 1 or not cmd[0]:
        return None
    search_path = (env if env is not None else os.environ).get("PATH")
    resolved = shutil.which(cmd[0], path=search_path)
    if not resolved:
        return None
    real = os.path.realpath(resolved)
    if _is_script_file(real):
        return None
    try:
        st = os.stat(real)
    except OSError:
        return None
    return (cmd, real, int(st.st_dev), int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))


def clear_cli_gate_cache() -> None:
    with _GATE_LOCK:
        _GATE_CACHE.clear()


def check_cli_gate(backend_cmd: list[str] | tuple[str, ...] | None, *, env: dict[str, str] | None = None,
                   use_cache: bool = True) -> str:
    """Fail-closed CLI version and default-feature gate for Codex remote execution.

    Caches only passing checks on single-binary commands with a short TTL; never caches failures, timeouts, or wrappers.
    Returns ``""`` when the installed Codex CLI passes version & known-feature checks, or a Chinese refusal reason.
    """
    cmd = tuple(backend_cmd or ("codex",))
    cache_key = _cache_key_for_cmd(cmd, env) if use_cache else None
    now = time.monotonic()
    if cache_key is not None:
        with _GATE_LOCK:
            expires_at = _GATE_CACHE.get(cache_key)
        if expires_at is not None and now < expires_at:
            return ""

    reason = _run_cli_gate_checks(cmd, env=env)
    if cache_key is not None:
        with _GATE_LOCK:
            if not reason:
                _GATE_CACHE[cache_key] = time.monotonic() + CLI_GATE_CACHE_TTL_SECONDS
            else:
                _GATE_CACHE.pop(cache_key, None)
    return reason


def _run_cli_gate_checks(cmd: tuple[str, ...], *, env: dict[str, str] | None = None) -> str:
    probe_env = dict(os.environ if env is None else env)
    with tempfile.TemporaryDirectory(prefix="codex-gate-") as empty_home:
        probe_env["CODEX_HOME"] = empty_home
        try:
            ver_proc = subprocess.run(
                [*cmd, "--version"],
                env=probe_env,
                capture_output=True,
                text=True,
                timeout=CLI_GATE_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return (
                f"无法检查 Codex CLI 版本（{type(exc).__name__}），"
                "远端执行已拒绝启动，不会回退到本机执行。"
            )
        if ver_proc.returncode != 0:
            return (
                f"Codex CLI 版本检查失败（退出码 {ver_proc.returncode}），"
                "远端执行已拒绝启动，不会回退到本机执行。"
            )
        version = parse_cli_version(ver_proc.stdout or "")
        if version is None:
            return (
                "无法从 stdout 解析锚定的 Codex CLI 版本号，为防止绕过远端隔离已拒绝启动；"
                "不会回退到本机执行。"
            )
        if version < MIN_CLI_VERSION:
            min_str = ".".join(str(x) for x in MIN_CLI_VERSION)
            got_str = ".".join(str(x) for x in version)
            return (
                f"Codex CLI 版本过旧（当前 {got_str}，最低要求 {min_str}），"
                "远端执行已拒绝启动，不会回退到本机执行。"
            )

        try:
            feat_proc = subprocess.run(
                [*cmd, "features", "list"],
                env=probe_env,
                capture_output=True,
                text=True,
                timeout=CLI_GATE_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return (
                f"无法检查 Codex CLI 默认特性列表（{type(exc).__name__}），"
                "远端执行已拒绝启动，不会回退到本机执行。"
            )
        if feat_proc.returncode != 0:
            return (
                f"Codex CLI 特性清单检查失败（退出码 {feat_proc.returncode}），"
                "远端执行已拒绝启动，不会回退到本机执行。"
            )
        enabled, total, unparsed = parse_enabled_features(feat_proc.stdout or "")
        if unparsed:
            sample = unparsed[0][:80]
            return (
                f"Codex CLI 特性清单包含 {len(unparsed)} 行无法识别的格式（如：{sample}），"
                "为防止绕过远端隔离已拒绝启动；不会回退到本机执行。"
            )
        if total == 0:
            return (
                "Codex CLI 特性清单输出为空或格式无法识别，为防止绕过远端隔离已拒绝启动；"
                "不会回退到本机执行。"
            )
        unknown = sorted(enabled - KNOWN_ENABLED_FEATURES)
        if unknown:
            got_str = ".".join(str(x) for x in version)
            preview = "、".join(unknown[:8]) + (" 等" if len(unknown) > 8 else "")
            return (
                f"Codex CLI {got_str} 存在未登记的默认启用特性（{preview}），"
                "为防止绕过远端隔离已拒绝启动；不会回退到本机执行，请审计并登记后再试。"
            )
    return ""


@contextmanager
def _home_prepare_lock(home: Path):
    lock_path = home / ".prepare.lock"
    with _HOME_LOCK:
        if fcntl is None:
            yield
            return
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _atomic_symlink_replace(src: Path, dst: Path) -> None:
    tmp_link = dst.parent / f".link-{dst.name}-{os.getpid()}-{threading.get_ident()}-{time.monotonic_ns()}.tmp"
    try:
        os.symlink(src, tmp_link)
        os.replace(tmp_link, dst)
    except BaseException:
        try:
            os.unlink(tmp_link)
        except OSError:
            pass
        raise


def _atomic_copy_private_file(src: Path, dst: Path) -> None:
    data = src.read_bytes()
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=f".copy-{dst.name}-", suffix=".tmp", dir=str(dst.parent))
    try:
        try:
            handle = os.fdopen(tmp_fd, "wb")
        except BaseException:
            os.close(tmp_fd)
            raise
        with handle:
            handle.write(data)
        os.chmod(tmp_name, 0o600)
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst, ignore_errors=True)
        os.replace(tmp_name, dst)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _sync_private_dir_copy(src: Path, dst: Path) -> None:
    staging = Path(tempfile.mkdtemp(prefix=f".dir-{dst.name}-", dir=str(dst.parent)))
    os.chmod(staging, 0o700)
    old_backup: Path | None = None
    try:
        for root_str, dirnames, filenames in os.walk(src, followlinks=False):
            rel_root = Path(root_str).relative_to(src)
            target_dir = staging / rel_root
            target_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(target_dir, 0o700)
            dirnames[:] = [d for d in dirnames if not (Path(root_str) / d).is_symlink()]
            for fname in filenames:
                src_file = Path(root_str) / fname
                if src_file.is_symlink() or not src_file.is_file():
                    continue
                dst_file = target_dir / fname
                dst_file.write_bytes(src_file.read_bytes())
                os.chmod(dst_file, 0o600)
        if dst.is_symlink():
            dst.unlink(missing_ok=True)
        elif dst.exists():
            old_backup = dst.parent / f".old-{dst.name}-{os.getpid()}-{time.monotonic_ns()}"
            os.replace(dst, old_backup)
        os.replace(staging, dst)
        staging = None
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        if old_backup is not None:
            if old_backup.is_dir() and not old_backup.is_symlink():
                shutil.rmtree(old_backup, ignore_errors=True)
            else:
                old_backup.unlink(missing_ok=True)


def prepare_remote_home(state_dir: str | Path, env: dict[str, str] | None = None) -> Path:
    """Prepare persistent isolated ``<state>/codex-remote-home`` for multi-turn remote Codex sessions.

    Refuses if real CODEX_HOME equals the isolated home; atomically links only ``auth.json``; copies non-auth
    metadata into private ``0600`` copies (never symlinks) so remote turns never write back into the owner's
    CODEX_HOME; writes a stripped ``0600`` ``config.toml`` via ``consult.minimal_config``; scrubs forbidden host
    artifacts; preserves ``sessions/`` and SQLite state DBs under a process+thread lock.
    """
    home = remote_home_path(state_dir)
    real = consult.real_home(env)
    if real.resolve(strict=False) == home.resolve(strict=False):
        raise RemoteConfigError("远端隔离 CODEX_HOME 与宿主 CODEX_HOME 重合，拒绝启动以保护宿主配置。")
    ensure_private_dir(home)

    with _home_prepare_lock(home):
        if real.resolve(strict=False) == home.resolve(strict=False):
            raise RemoteConfigError("远端隔离 CODEX_HOME 与宿主 CODEX_HOME 重合，拒绝启动以保护宿主配置。")

        # Actively scrub any forbidden host artifacts.
        try:
            existing = list(os.scandir(home))
        except OSError:
            existing = []
        for entry in existing:
            if entry.name in HOME_FORBIDDEN_ENTRIES or entry.name.startswith("memories"):
                entry_path = Path(entry.path)
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    entry_path.unlink(missing_ok=True)
                else:
                    shutil.rmtree(entry_path, ignore_errors=True)

        # Auth token stays live via atomic temp symlink + os.replace (also recovers if overwritten by a regular file).
        auth_src = real / HOME_AUTH_FILE
        auth_dst = home / HOME_AUTH_FILE
        if auth_src.exists():
            if not (auth_dst.is_symlink() and os.readlink(auth_dst) == str(auth_src)):
                _atomic_symlink_replace(auth_src, auth_dst)
        elif auth_dst.is_symlink() or auth_dst.exists():
            auth_dst.unlink(missing_ok=True)

        # Non-auth metadata files are copied into private isolated copies (never symlinked back to owner's CODEX_HOME).
        for name in HOME_COPY_FILES:
            src = real / name
            dst = home / name
            if src.is_file():
                _atomic_copy_private_file(src, dst)
            elif dst.is_symlink() or dst.exists():
                if dst.is_dir() and not dst.is_symlink():
                    shutil.rmtree(dst, ignore_errors=True)
                else:
                    dst.unlink(missing_ok=True)

        # Non-auth metadata directories are copied into private isolated copies (never symlinked).
        for name in HOME_COPY_DIRS:
            src = real / name
            dst = home / name
            if src.is_dir():
                _sync_private_dir_copy(src, dst)
            elif dst.is_symlink():
                dst.unlink(missing_ok=True)
            elif dst.exists():
                shutil.rmtree(dst, ignore_errors=True)

        try:
            config_text = (real / "config.toml").read_text(encoding="utf-8")
        except OSError:
            config_text = ""
        minimal = consult.minimal_config(config_text)
        _write_atomic_0600(home / "config.toml", minimal)
    return home


def remote_handoff_flags() -> tuple[str, ...]:
    """Extra ``-c`` feature flags merged into ``handoff.summarize`` for remote-execution Codex threads."""
    return tuple(f"features.{name}=false" for name in DISABLED_FEATURES)


def remote_server_flags(ctx) -> list[str]:
    """The ``-c`` flags for a remote Codex app-server: disable all local tools, browser, hooks, plugins, memories, apps."""
    flags = [f"features.{name}=false" for name in DISABLED_FEATURES]
    flags.extend([
        "memories.generate_memories=false",
        "memories.use_memories=false",
        'web_search="disabled"',
        "features.default_mode_request_user_input=false" if ctx.options.get(TOOL_LIMIT) == LEAD else
        "features.default_mode_request_user_input=true",
    ])
    return [part for flag in flags for part in ("-c", flag)]


def remote_developer_instructions(target: exec_targets.ExecTarget, *, read_only: bool, checkpoint_path: str = "") -> str:
    """Developer instructions appended on remote Codex turns so the model routes all work through win_exec."""
    root = target.remote_root or "远端默认根目录"
    lines = [
        f"【远端执行模式：目标机器 {target.node}，远端根目录 {root}】",
        "你运行在 Mac 主节点上，但当前话题的目标执行环境在远端机器。Mac 本机已通过只读沙箱和工具裁剪锁死，禁止在本机写入或执行命令。",
        "1. 一切查看目录、读写/编辑文件、搜索、执行命令、拉回大文件或截图，必须通过 MCP 服务器 `win_exec` 的工具完成（`win_info` / `win_list` / `win_read` / `win_grep` / `win_pull_file`"
        + ("" if read_only else " / `win_write` / `win_edit` / `win_exec`")
        + "）。",
    ]
    if read_only:
        lines.append("2. 当前轮次为只读模式：禁止任何文件写入、命令执行或修改检查点。")
    else:
        cp_hint = f"（路径已绑定为 `{checkpoint_path}`）" if checkpoint_path else ""
        lines.append(
            f"2. 本机白名单文件（`incoming_media`、`remote-pull`、`handoff`）通过 `bridge_turn_files.turn_read_file` / `turn_list_dir` 读取；"
            f"更新任务检查点必须调用 `bridge_turn_files.turn_write_checkpoint`{cp_hint}，不要尝试直接写本机文件。"
        )
    lines.append("3. 若远端写操作或命令返回 `[uncertain]` 与 `call_id`，严禁盲目重发，先只读核查远端状态再决定后续步骤。")
    return "\n".join(lines)


class RemoteTurnFiles:
    """Per-turn temporary directory (0700) holding ``remote-exec.json`` and ``turn-files.json`` (0600)."""

    def __init__(self, ctx, target: exec_targets.ExecTarget, *, checkpoint_path: str = "", read_only: bool = False):
        self.ctx = ctx
        self.target = target
        self.checkpoint_path = str(checkpoint_path or "").strip()
        self.read_only = bool(read_only)
        self.temp_dir: Path | None = None
        self.remote_exec_path: Path | None = None
        self.turn_files_path: Path | None = None

    def __enter__(self) -> RemoteTurnFiles:
        refused = exec_targets.harness_refusal(self.target, "codex")
        if refused:
            raise RemoteConfigError(refused)
        state_dir = Path(self.ctx.state_dir)
        tmp_parent = state_dir / "tmp"
        ensure_private_dir(tmp_parent)
        self.temp_dir = Path(tempfile.mkdtemp(prefix="codex-remote-turn-", dir=str(tmp_parent)))
        os.chmod(self.temp_dir, 0o700)
        try:
            raw_topic = str(getattr(self.ctx, "topic_id", "") or "").strip()
            safe_topic = _SAFE_TOPIC_RE.sub("_", raw_topic).strip("._") or "turn"
            pull_dir = state_dir / "tmp" / "remote-pull" / safe_topic
            ensure_private_dir(pull_dir)
            remote_cfg: dict[str, Any] = {
                "relay_url": self.target.relay_url,
                "key_file": str(self.target.key_file),
                "node": self.target.node,
                "remote_root": self.target.remote_root,
                "direct_relay": self.target.direct_relay,
                "timeout_seconds": int(self.target.timeout_seconds),
                "pull_dir": str(pull_dir),
                "read_only": self.read_only,
            }
            self.remote_exec_path = self.temp_dir / "remote-exec.json"
            _write_mode_0600(self.remote_exec_path, json.dumps(remote_cfg, ensure_ascii=False, indent=2) + "\n")

            topic_dir = Path(self.ctx.history_path).parent
            allow_read_dirs = [
                str(topic_dir / "incoming_media"),
                str(pull_dir),
                str(topic_dir / "handoff"),
            ]
            turn_files_cfg = {
                "read_only": self.read_only,
                "checkpoint_path": "" if self.read_only else self.checkpoint_path,
                "allow_read_dirs": allow_read_dirs,
            }
            self.turn_files_path = self.temp_dir / "turn-files.json"
            _write_mode_0600(self.turn_files_path, json.dumps(turn_files_cfg, ensure_ascii=False, indent=2) + "\n")
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def mcp_config_entries(self) -> dict[str, Any]:
        """Thread ``config`` entries mounting ``win_exec`` and ``bridge_turn_files`` with auto-approval."""
        if self.remote_exec_path is None or self.turn_files_path is None:
            raise RemoteConfigError("Codex 远端执行配置尚未初始化，拒绝启动。")
        return {
            "mcp_servers.win_exec.command": sys.executable,
            "mcp_servers.win_exec.args": ["-I", "-B", str(REMOTE_MCP_BRIDGE), str(self.remote_exec_path)],
            "mcp_servers.win_exec.enabled": True,
            "mcp_servers.win_exec.tool_timeout_sec": float(self.target.timeout_seconds),
            "mcp_servers.win_exec.default_tools_approval_mode": "approve",
            "mcp_servers.bridge_turn_files.command": sys.executable,
            "mcp_servers.bridge_turn_files.args": ["-I", "-B", str(REMOTE_TURN_FILES), str(self.turn_files_path)],
            "mcp_servers.bridge_turn_files.enabled": True,
            "mcp_servers.bridge_turn_files.tool_timeout_sec": 30.0,
            "mcp_servers.bridge_turn_files.default_tools_approval_mode": "approve",
        }

    def __exit__(self, *exc) -> None:
        if self.temp_dir is not None:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None
            self.remote_exec_path = None
            self.turn_files_path = None
