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
from pathlib import Path
from typing import Any

from covey.backends.codex import consult
from covey.core import exec_targets
from covey.core.harness import CONSULT, LEAD, LOOK, PROXY, READ, TOOL_LIMIT
from covey.core.process import device_of
from covey.core.state import ensure_private_dir

REMOTE_MCP_BRIDGE = (Path(__file__).resolve().parents[2] / "core" / "remote_mcp_bridge.py").resolve()
REMOTE_TURN_FILES = (Path(__file__).resolve().parent / "remote_turn_files.py").resolve()
REMOTE_HOME_DIRNAME = "codex-remote-home"
REMOTE_READ_ONLY_LIMITS = (READ, LEAD, LOOK, CONSULT)

MIN_CLI_VERSION = (0, 177, 0)
CLI_GATE_TIMEOUT_SECONDS = 5.0
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")

# Local tools, execution, browser, hooks, plugins, memories, apps, and automation flags explicitly forced off.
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
    "defer_goal_tools",
    "goals",
    "hooks",
    "image_generation",
    "in_app_browser",
    "in_app_local_automation",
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
    "daemon_auto_start",
    "daemon_updates",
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
    "in_app_updates",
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

# Only auth & model catalog metadata are symlinked from the owner's CODEX_HOME; everything else is excluded.
HOME_SYMLINK_ALLOWLIST = (
    "auth.json",
    "models_cache.json",
    "model-catalogs",
    "installation_id",
    "version.json",
)

# Forbidden host artifacts actively scrubbed if ever found inside codex-remote-home.
HOME_FORBIDDEN_ENTRIES = (
    "AGENTS.md",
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
_GATE_CACHE: dict[tuple[tuple[str, ...], str, float, int], str] = {}


class RemoteConfigError(RuntimeError):
    """Raised when a remote-execution Codex turn cannot be safely isolated; never falls back to local execution."""


def remote_resolution(ctx) -> tuple[exec_targets.ExecTarget | None, str]:
    """Return ``(target, error)`` for a Codex turn; ``CONSULT``, ``PROXY``, and device turns never mount remote."""
    if device_of(ctx):
        return None, ""
    options = getattr(ctx, "options", None) or {}
    if options.get(TOOL_LIMIT) in (CONSULT, PROXY):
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
    match = _VERSION_RE.search(output or "")
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def parse_enabled_features(output: str) -> tuple[set[str], int]:
    """Parse ``codex features list`` output; returns ``(enabled_names, total_parsed_rows)``."""
    enabled: set[str] = set()
    parsed = 0
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        flag = parts[-1].lower()
        if flag not in ("true", "false"):
            continue
        name = parts[0]
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", name):
            continue
        parsed += 1
        if flag == "true":
            enabled.add(name)
    return enabled, parsed


def _binary_fingerprint(cmd: tuple[str, ...]) -> tuple[str, float, int]:
    exe = cmd[0] if cmd else "codex"
    resolved = shutil.which(exe) or exe
    try:
        st = os.stat(resolved)
        return (str(resolved), float(st.st_mtime), int(st.st_size))
    except OSError:
        return (str(resolved), -1.0, -1)


def clear_cli_gate_cache() -> None:
    with _GATE_LOCK:
        _GATE_CACHE.clear()


def check_cli_gate(backend_cmd: list[str] | tuple[str, ...] | None, *, env: dict[str, str] | None = None,
                   use_cache: bool = True) -> str:
    """Fail-closed CLI version and default-feature gate for Codex remote execution.

    Returns ``""`` when the installed Codex CLI passes version & known-feature checks, or a Chinese refusal reason.
    """
    cmd = tuple(backend_cmd or ("codex",))
    fp = _binary_fingerprint(cmd)
    cache_key = (cmd, *fp)
    if use_cache and fp[1] >= 0:
        with _GATE_LOCK:
            cached = _GATE_CACHE.get(cache_key)
        if cached is not None:
            return cached

    reason = _run_cli_gate_checks(cmd, env=env)
    if use_cache and fp[1] >= 0:
        with _GATE_LOCK:
            _GATE_CACHE[cache_key] = reason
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
        ver_text = (ver_proc.stdout or "") + "\n" + (ver_proc.stderr or "")
        version = parse_cli_version(ver_text)
        if version is None:
            return (
                "无法解析 Codex CLI 版本号，为防止绕过远端隔离已拒绝启动；"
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
        enabled, total = parse_enabled_features(feat_proc.stdout)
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


def prepare_remote_home(state_dir: str | Path, env: dict[str, str] | None = None) -> Path:
    """Prepare persistent isolated ``<state>/codex-remote-home`` for multi-turn remote Codex sessions.

    Symlinks only auth/catalog files from the owner's real CODEX_HOME, writes a stripped ``config.toml``
    via ``consult.minimal_config``, scrubs any forbidden host artifacts, and keeps ``sessions/`` + state DBs
    persistent inside ``codex-remote-home`` so ``thread/resume`` works across turns.
    """
    home = remote_home_path(state_dir)
    ensure_private_dir(home)
    real = consult.real_home(env)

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

    # Symlink only explicit allowlist entries from real CODEX_HOME (never rules/hooks/plugins/skills/memories/AGENTS.md).
    if real.resolve(strict=False) != home.resolve(strict=False):
        for name in HOME_SYMLINK_ALLOWLIST:
            src = real / name
            dst = home / name
            if src.exists():
                if dst.is_symlink():
                    if os.readlink(dst) != str(src):
                        dst.unlink(missing_ok=True)
                        os.symlink(src, dst)
                elif not dst.exists():
                    os.symlink(src, dst)
            elif dst.is_symlink():
                dst.unlink(missing_ok=True)

    try:
        config_text = (real / "config.toml").read_text(encoding="utf-8")
    except OSError:
        config_text = ""
    minimal = consult.minimal_config(config_text)
    _write_atomic_0600(home / "config.toml", minimal)
    return home


def remote_server_flags(ctx) -> list[str]:
    """The ``-c`` flags for a remote Codex app-server: disable all local tools, browser, hooks, plugins, memories, apps."""
    allow_questions = "false" if (getattr(ctx, "options", None) or {}).get(TOOL_LIMIT) == CONSULT else "true"
    flags = [f"features.{name}=false" for name in DISABLED_FEATURES]
    flags.extend([
        "memories.generate_memories=false",
        "memories.use_memories=false",
        'web_search="disabled"',
        f"features.default_mode_request_user_input={allow_questions}",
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
            topic_key = str(getattr(self.ctx, "topic_id", "") or "topic").replace("/", "_")
            pull_dir = state_dir / "remote-pull" / topic_key
            pull_dir.mkdir(parents=True, exist_ok=True)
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
