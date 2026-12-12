#!/usr/bin/env python3
"""The Codex Harness: its spec and backend.

All bridge behavior lives in the components of ``covey.app.app``; this file
only describes the Codex Harness: every turn runs over ``codex app-server --stdio``
(``backends/codex/appserver.py``).
"""

from __future__ import annotations

import dataclasses
import shlex
import sys
from typing import Any

from covey.core import env as cenv, gates, home
from covey.core.harness import BackendRuntime, HarnessCapabilities, HARNESS_REGISTRY, for_device

from covey.core.process_env import child_process_env, process_device
from covey.core.process import device_of
from covey.core.harness import BackendConfig, BridgeContext, HarnessSpec, RunRequest, RunResult, UUID_RE
from covey.core.providers import missing_gateway, retired_provider, retired_provider_notice
from covey.core.state import ensure_private_dir
from covey.backends.codex import gateway as gateway_models, remote_exec
from covey.backends.codex.appserver import QUESTION_TOOL, topic_data, run_appserver, sandbox_mode
from covey.backends.codex.consult import ConsultHome, ReadingHome
from covey.backends.codex import device_home
from covey.core import device_access, device_native, devices, exec_targets, topic_repos, topic_wake
from covey.core.topics import update_repos
from covey.core.harness import CONSULT, EXTERNAL, LEAD, READ, TOOL_LIMIT
from covey.backends.gateway.catalog import gateway_relay
from covey.core import gateways

STATE_DIR_NAME = "codex-lark-bridge"

# Literal defaults: the COVEY_CODEX_* variables that set them are no longer read (core/ignored_env.py).
DEFAULT_MODEL = ""
DEFAULT_REASONING_EFFORT = "max"
DEFAULT_SANDBOX = "danger-full-access"
DEFAULT_CODEX_CMD = "codex"
DEFAULT_CODEX_TIMEOUT = 0
# A 交接摘要 not asked for: the old model would read the old session again without the term relay.


CODEX_SPEC = HarnessSpec(
    name="codex",
    title="Codex",
    prompt_agent_name="Codex",
    idempotency_prefix="codex-lark",
    env_prefix="COVEY",  # Read as COVEY_<X>, else the old LARK_BRIDGE_<X> (core/env.py).
    state_dir_name=STATE_DIR_NAME,
    session_filename="codex_session_id",
    session_pattern=UUID_RE,
    default_profile=cenv.get("COVEY_PROFILE", "").strip() or None,
)


class CodexBackend(BackendRuntime):
    def add_cli_args(self, parser: Any) -> None:
        parser.add_argument(
            "--codex-timeout",
            type=int,
            default=DEFAULT_CODEX_TIMEOUT,
            help="maximum seconds for one background Codex job; <=0 disables the bridge timeout",
        )
        parser.add_argument(
            "--sandbox",
            choices=["read-only", "workspace-write", "danger-full-access"],
            default=DEFAULT_SANDBOX,
        )
        parser.add_argument("--model", default=DEFAULT_MODEL)
        parser.add_argument("--reasoning-effort", default=DEFAULT_REASONING_EFFORT)
        parser.add_argument("--codex-cmd", default=DEFAULT_CODEX_CMD, help="codex executable / wrapper command")

    def build_config(self, args: Any) -> BackendConfig:
        return BackendConfig(
            model=args.model,
            effort=args.reasoning_effort,
            timeout=args.codex_timeout,
            backend_cmd=shlex.split(args.codex_cmd),
            skip_permissions=True,
            options={"sandbox": args.sandbox},
        )

    def sandbox(self, ctx: BridgeContext) -> str:
        return sandbox_mode(ctx)

    def start_refusal(self, ctx: BridgeContext):
        """Refuse start when a remote target's config is invalid, CONSULT is requested, Codex is unsupported, CLI gate fails, or node is offline."""
        target, config_error = remote_exec.remote_resolution(ctx)
        if config_error:
            return ("workdir_missing", config_error, 0.0)
        if target is None:
            return None
        if (getattr(ctx, "options", None) or {}).get(TOOL_LIMIT) == CONSULT:
            return ("workdir_missing", "远端执行话题暂不支持协作咨询（CONSULT），拒绝回退本机执行。", 0.0)
        refused = exec_targets.harness_refusal(target, "codex")
        if refused:
            return ("workdir_missing", refused, 0.0)
        cli_err = remote_exec.check_cli_gate(getattr(ctx, "backend_cmd", None))
        if cli_err:
            return ("workdir_missing", cli_err, 0.0)
        ok, reason = exec_targets.probe_online(target)
        if not ok:
            return ("workdir_missing", reason, 0.0)
        return None

    _BASE_CAPABILITIES = HarnessCapabilities(
        question_mode=gates.PAUSED, question_tool=QUESTION_TOOL, steer=gates.LIVE,
        steer_reads=True, native_fork=True, bridge_tools=True, read_only=True,
        consult=True, retry=frozenset({gates.RATE_LIMITED, gates.SERVER_FAULT}),
        ask_once=True,
        # The bridge rules in a new thread's developerInstructions, kept from its
        # start through compactions (codex-cli 0.172.0, app/memory/rules_sent.py).
        system_rules=gates.START,
        # Its turn's localImage items (backends/codex/appserver.py), no limit known.
        images=(0, 0),
        # backends/codex/handoff.py; quota_source: backends/codex/quota.py
        provides=frozenset({gates.HANDOFF_SUMMARY, gates.QUOTA_SOURCE}),
    )

    def capabilities(self, ctx):
        # consult: a 协作 ask held to CONSULT in a private CODEX_HOME (backends/codex/consult.py; C8 on the installed CLI:
        # tests/test_collab_c8.py, the exec-policy, apps, network and memory checks). retry: what
        # backends/codex/turn.py codex_failure_code tells apart. ask_once: backends/codex/judge.py. question_mode "paused":
        # a request_user_input interrupts the turn, which resumes with the answer. No session_files: nothing here reads a
        # Codex turn's subagents off its rollout (no ``subagent_report``), so no gate needs them (core/gates.py SUBAGENTS).
        # Remote-execution turns disable consult (no fallback to host ConsultHome) and inline turn context (system_rules="").
        target, config_error = remote_exec.remote_resolution(ctx)
        is_remote = target is not None or bool(config_error)
        base = (dataclasses.replace(self._BASE_CAPABILITIES, consult=False, system_rules="")
                if is_remote else self._BASE_CAPABILITIES)
        return for_device(base, ctx)

    @staticmethod
    def quota_source(command):
        """The signed-in account's 5-hour and weekly limits as a quota source (app/account_pools.py ``sources``): the
        command bin/covey_codex_quota.py with ``command`` (the Codex command the turns run), read like any other."""
        from covey.backends.codex.quota import SOURCE_TIMEOUT, TITLE
        from covey.core.paths import entry_script
        from covey.core.quota_sources import Source
        return Source("codex", "command", argv=(sys.executable, "-B", str(entry_script("covey_codex_quota.py")), *command),
                      timeout=SOURCE_TIMEOUT, title=TITLE)

    def ask_once(self, ctx, system, data, *, limit, cwd=None, follow="", effort=""):
        """One question to Codex and nothing else (backends/codex/judge.py): the answer's text, or AskFailed. ``follow``:
        the model of the 辅助模型's setting (a model gateway's: the question goes to that gateway); ``effort``: its
        budget."""
        from covey.backends.codex.judge import ask_once
        return ask_once(ctx, system, data, limit=limit, cwd=cwd, follow=follow, effort=effort)

    def ask_model(self, ctx, *, follow=""):
        """The model id ``ask_once`` would run on (backends/codex/judge.py model_of: a gateway's with its prefix, Codex's own
        default as config.toml names it, '' when unknown); nothing is started or fetched."""
        from covey.backends.codex.judge import model_of
        return model_of(ctx, follow=follow)

    # The signed-in account's models plus the gateways' Responses models (<prefix><model>, core/gateways.py).
    def catalog_fingerprint(self, ctx: BridgeContext):
        """Stat-only fingerprint of the local Codex CLI binary and models_cache.json."""
        if device_of(ctx):
            return None
        from covey.core.model_settings import binary_fingerprint, codex_cache_fingerprint
        return binary_fingerprint("codex"), codex_cache_fingerprint()

    def model_catalog(self, ctx: BridgeContext) -> dict:
        account = self.account_models(ctx)
        return {**account, **gateway_models.cached(ctx, account)}

    def refresh_model_catalog(self, ctx: BridgeContext) -> dict:
        account = self.account_models(ctx, refresh=True)
        return {**account, **gateway_models.refresh(ctx, account)}

    @staticmethod
    def _refresh_local_models_cache() -> None:
        """Refresh ~/.codex/models_cache.json via a short-lived stdio app-server when missing or stale-version."""
        import json as _json
        import re as _re
        import select as _select
        import subprocess as _sub
        import time as _time
        from covey.core.model_settings import codex_cache_version

        try:
            ver_out = _sub.check_output(["codex", "--version"], text=True, stderr=_sub.STDOUT, timeout=5)
        except (OSError, _sub.SubprocessError):
            return
        match = _re.search(r"(\d+\.\d+\.\d+)", ver_out)
        if not match or codex_cache_version() == match.group(1):
            return
        try:
            proc = _sub.Popen(
                ["codex", "app-server", "--listen", "stdio://"],
                stdin=_sub.PIPE,
                stdout=_sub.PIPE,
                stderr=_sub.DEVNULL,
                text=True,
                bufsize=1,
            )
        except OSError:
            return
        try:
            def _send(payload):
                proc.stdin.write(_json.dumps(payload) + "\n")
                proc.stdin.flush()

            def _wait_id(target_id, timeout):
                end = _time.monotonic() + timeout
                while _time.monotonic() < end:
                    ready, _, _ = _select.select([proc.stdout], [], [], max(0.05, end - _time.monotonic()))
                    if not ready:
                        break
                    line = proc.stdout.readline()
                    if not line:
                        break
                    try:
                        if _json.loads(line).get("id") == target_id:
                            return True
                    except ValueError:
                        continue
                return False

            _send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"clientInfo": {"name": "covey-refresh", "version": "1.0"}}})
            if _wait_id(1, 10.0):
                _send({"jsonrpc": "2.0", "method": "initialized"})
                _send({"jsonrpc": "2.0", "id": 2, "method": "model/list", "params": {}})
                _wait_id(2, 15.0)
        except OSError:
            pass
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except _sub.TimeoutExpired:
                proc.kill()

    @classmethod
    def account_models(cls, ctx, refresh=False) -> dict:
        """The signed-in account's models: this machine's Codex home, or for a turn on a device (``ctx.device``) the
        device's own list, fetched with the shim's ``get`` (core/devices.py ``codex_root``)."""
        from covey.core.model_settings import model_catalog
        alias = device_of(ctx)
        if not alias:
            if refresh:
                cls._refresh_local_models_cache()
            return model_catalog()
        from covey.core import devices
        return model_catalog(devices.codex_root(ctx.state_dir, alias, refresh=refresh))

    def run(self, request: RunRequest) -> RunResult:
        request.check_cancelled()
        ctx = request.context
        env = child_process_env(ctx.workdir, device=process_device(ctx))
        env.update(home.env(ctx))  # COVEY_HOME, COVEY_TOPIC, COVEY_STATE and <数据根>/bin on PATH (core/home.py).
        removed = retired_provider(ctx.model)
        if removed:  # A job queued on a removed provider's model before (core/providers.py RETIRED_PREFIXES).
            raise ValueError(retired_provider_notice(removed))
        limit = ctx.options.get(TOOL_LIMIT)
        native = None if device_of(ctx) else self.native(ctx)
        if native is not None:  # The topic kept a device (Codex 原生快路): every turn names its environments.
            ctx = dataclasses.replace(ctx, options={**ctx.options, "environments": native["environments"]})
            request = dataclasses.replace(request, context=ctx)
        target, config_error = remote_exec.remote_resolution(ctx)
        if config_error:
            raise remote_exec.RemoteConfigError(config_error)
        if target is not None:
            if limit == CONSULT:
                raise remote_exec.RemoteConfigError("远端执行话题暂不支持协作咨询（CONSULT），拒绝回退本机执行。")
            refused = exec_targets.harness_refusal(target, "codex")
            if refused:
                raise remote_exec.RemoteConfigError(refused)
            cli_err = remote_exec.check_cli_gate(getattr(ctx, "backend_cmd", None), env=env)
            if cli_err:
                raise remote_exec.RemoteConfigError(cli_err)
            remote_home = remote_exec.prepare_remote_home(ctx.state_dir, env)
            env = {**env, "CODEX_HOME": str(remote_home)}
            with remote_exec.RemoteTurnFiles(
                ctx,
                target,
                checkpoint_path=getattr(request.inputs, "checkpoint_path", ""),
                read_only=remote_exec.remote_read_only(ctx),
            ) as remote_files:
                return self._run(request, ctx, env, remote_files=remote_files)
        if limit == CONSULT:
            # A 协作 ask: its app server in a CODEX_HOME of its own (backends/codex/consult.py), for this turn alone.
            with ConsultHome(ctx.state_dir, env) as env:
                return self._run(request, ctx, env)
        if limit in (READ, LEAD) and request.session_id and not device_of(ctx):
            # A group member's turn, or a project lead's, going on on the topic's thread: a home without the owner's
            # exec-policy rules (an allow rule runs a command outside the sandbox), hooks, plugins and memories
            # (ReadingHome). Only a resumed thread: one started or forked there is recorded under that home and never
            # found again once it is gone (tests/test_collab_c8.py), so a READ or LEAD turn starting the thread runs in the
            # owner's home, with READING_FLAGS alone. A device's home is the device's.
            with ReadingHome(ctx.state_dir, env) as env:
                return self._run(request, ctx, env)
        if native is not None and len(native["environments"]) > 1:
            # A device among the turn's environments: the app server in the device home (backends/codex/device_home.py),
            # whose environments.toml says how to reach each ready device; its G6 line in the task's devices.jsonl.
            env = device_home.prepare(ctx.state_dir, env, native["entries"])
            device_native.note_attached(native["turn"], native["environments"])
        try:
            return self._run(request, ctx, env)
        finally:
            if not device_of(ctx):
                self.keep_devices(ctx)

    @staticmethod
    def native(ctx):
        """The turn's Codex 原生快路 (core/device_native.py ``environments``): None for a topic that kept no device (and
        whenever the device switch is off), else ``{environments, entries, turn}``. Never raises: a turn that cannot
        tell runs as one whose topic kept nothing."""
        try:
            data = topic_data(ctx)
            if not devices.enabled() or not device_native.kept(data):
                return None
            config = devices.current()
            turn = device_native.turn_of(ctx.state_dir, topic_repos.task_dir_of(ctx.state_dir), ctx.topic_id)
            hub = device_native.hub_version(ctx.backend_cmd)
            local = not ctx.options.get(EXTERNAL) and device_native.topic_local(data)
            found = device_native.environments(turn, config, data, workdir=ctx.workdir, local=local, hub=hub)
            ready = {item["environmentId"] for item in found or ()}
            return {"environments": found, "turn": turn,
                    "entries": [item for item in device_native.entries(ctx.state_dir, config, hub) if item["id"] in ready]}
        except Exception:  # noqa: BLE001 - the turn runs on this machine alone, as before
            return None

    @staticmethod
    def keep_devices(ctx) -> None:
        """At the turn's end: the devices it used for the first time that a Codex turn may use as its environments
        (core/device_native.py ``due``) into ``topic.json`` ``device_envs``, so the topic's next turns have them. Nothing
        when the turn used no device; a failure changes nothing."""
        try:
            task_dir = topic_repos.task_dir_of(ctx.state_dir)
            data = topic_data(ctx)
            rows = device_access.read_audit(task_dir) if task_dir else []
            if not ctx.topic_id or not device_native.used(rows, data):
                return
            config = devices.current()
            if not config.devices:
                return
            turn = device_native.turn_of(ctx.state_dir, task_dir, ctx.topic_id)
            local = not ctx.options.get(EXTERNAL) and device_native.topic_local(data)
            added = device_native.due(turn, config, rows, data, local=local, hub=device_native.hub_version(ctx.backend_cmd))
            if added:
                update_repos(ctx.state_dir, ctx.topic_id,
                             lambda entries: device_native.kept({device_native.KEY: entries + added}),
                             key=device_native.KEY)
        except Exception:  # noqa: BLE001 - the topic keeps what it had
            pass

    def _run(self, request, ctx, env, *, remote_files=None):
        gateway = gateways.for_model("codex", ctx.model)
        if gateway is None and "/" in str(ctx.model or ""):
            missing = missing_gateway("codex", ctx.model, self.account_models(ctx))
            if missing:
                raise ValueError(missing)
        if gateway is not None:
            gateway_models.check(ctx, gateway, self.account_models(ctx))
            bare = ctx.model[len(gateway.prefix):]
            # Lives exactly as long as this turn; its waits show on the card like Codex's own retries.
            with gateway_relay(request, gateway, ctx.state_dir, "codex", model=bare, effort=ctx.effort, env=env) as (relay, _specs):
                ctx, env = gateway_models.bind(ctx, gateway, env, relay.base_url)
                next_req = dataclasses.replace(request, context=ctx)
                if remote_files is not None:
                    return run_appserver(next_req, env, remote_files=remote_files)
                return run_appserver(next_req, env)
        if remote_files is not None:
            return run_appserver(request, env, remote_files=remote_files)
        return run_appserver(request, env)

    def handoff_summary(self, ctx, session_id, prompt, *, cancel=None, run_id=""):
        """(text, outcome) of a handoff summary on an ephemeral fork of ``session_id`` (backends/codex/handoff.py), for
        the first run after 🔁 换配置 away from this thread (app/launch/switch_handoff.py). A gateway model's summary goes
        through a relay of its own, as a turn does. ``run_id``: unused."""
        from covey.backends.codex.handoff import HandoffHome, summarize
        if device_of(ctx):
            return "", "原会话在设备上"
        if retired_provider(ctx.model):
            return "", "原模型的供应商已下线"
        gateway = gateways.for_model("codex", ctx.model)
        try:
            base_env = child_process_env(ctx.workdir)
            target, config_error = remote_exec.remote_resolution(ctx)
            if config_error:
                return "", "远端执行配置异常，已拒绝交接摘要"
            extra_flags: tuple[str, ...] = ()
            if target is not None:
                refused = exec_targets.harness_refusal(target, "codex")
                if refused:
                    return "", "远端执行不支持 Codex，已拒绝交接摘要"
                cli_err = remote_exec.check_cli_gate(getattr(ctx, "backend_cmd", None), env=base_env)
                if cli_err:
                    return "", "Codex CLI 门禁未通过，已拒绝交接摘要"
                remote_home = remote_exec.prepare_remote_home(ctx.state_dir, base_env)
                base_env = {**base_env, "CODEX_HOME": str(remote_home)}
                extra_flags = remote_exec.remote_handoff_flags()
            with HandoffHome(ctx.state_dir, base_env) as env:
                if gateway is None:
                    if extra_flags:
                        return summarize(ctx, session_id, prompt, env, cancel=cancel, extra_flags=extra_flags)
                    return summarize(ctx, session_id, prompt, env, cancel=cancel)
                gateway_models.check(ctx, gateway, self.account_models(ctx))
                bare = ctx.model[len(gateway.prefix):]
                with gateway_relay(RunRequest(ctx, prompt), gateway, ctx.state_dir, "codex",
                                   model=bare, effort=ctx.effort, env=env) as (relay, _specs):
                    ctx, env = gateway_models.bind(ctx, gateway, env, relay.base_url)
                    if extra_flags:
                        return summarize(ctx, session_id, prompt, env, cancel=cancel, extra_flags=extra_flags)
                    return summarize(ctx, session_id, prompt, env, cancel=cancel)
        except ValueError as exc:  # A gateway model's catalog or budget, in the owner's words: their first sentence.
            return "", "出错（" + str(exc).split("；")[0].split("。")[0][:60] + "）"
        except (OSError, RuntimeError) as exc:
            return "", f"出错（{type(exc).__name__}）"

    def prompt_runtime_note(self, ctx: BridgeContext) -> str:
        target = remote_exec.remote_target(ctx)
        if target is not None:
            root = target.remote_root or "远端默认根目录"
            return (
                f"远端执行模式（目标机器：{target.node}，远端根目录：{root}）；"
                "Mac 本机已通过只读沙箱与工具裁剪锁死，所有文件读写与命令执行必须使用 win_exec MCP，"
                "任务检查点与拉回附件通过 bridge_turn_files MCP 读写。"
            )
        return f"Codex 沙箱模式：{self.sandbox(ctx)}"

    def prompt_notes(self, ctx: BridgeContext) -> tuple[str, ...]:
        """Codex's own tools for a long command, never the rules' word on which way to run one (app/prompts.py long_wait,
        which a turn in a sandbox of its own is told without 长命令: app/turns/runs.py _bg_allowed)."""
        if not topic_wake.bg_hint_allowed(ctx):
            return ()
        if not topic_wake.bg_runs_here(ctx):
            return ("这个沙箱里命令一结束，它留在后台的子进程也会被结束：不要用后台 PTY、nohup 或 sleep_tool 守着长命令。",)
        return ("不要用后台 PTY 或 sleep_tool 守着长命令。",)

    def startup_lines(self, ctx: BridgeContext) -> list[str]:
        return [
            f"codex_cmd={ctx.backend_cmd} model={ctx.model} "
            f"reasoning_effort={ctx.effort} sandbox={self.sandbox(ctx)}"
        ]

    def on_startup(self, ctx: BridgeContext) -> None:
        ensure_private_dir(ctx.state_dir / "tmp")


HARNESS_REGISTRY.register("codex", CodexBackend)
