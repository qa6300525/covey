"""Antigravity (Google's ``agy`` CLI): Gemini and the other models of the owner's Google account, headless.

One turn is one ``agy --output-format stream-json --input-format stream-json`` process: the prompt goes
in as one ``user`` line on stdin, which is then closed, so agy ends after that turn. Its rows are one
``init`` (the conversation id, the native session), ``step_update`` rows (text deltas, tool steps) and one
``result`` with the turn's answer and status. ``--conversation <id>`` continues the topic's conversation.
agy signs in with the Google account it was logged in with on this machine (``agy`` once, interactively);
the Bridge never sees the token. It has no question a headless run can answer, so a task asks through
the checkpoint file like dsh's; stdin takes text only, so images are given by their path (agy opens
them with its own read_file).

agy takes nothing into a running turn (another ``user`` line is a turn of its own, after this one), so a
supplement stops the turn and goes on with it: SIGINT ends agy at once with ``result.error`` "interrupted"
(its conversation keeps what was done; seen on 1.5.13), the commands it left running are stopped,
and the same conversation goes on in a new process with the supplement as its message (AgyControl). The
job's reply is the last process's answer.

agy prints nothing while its model request is out (it streams no thinking) and gives that request no idle timeout: a
stream its model service left open held the turn until the owner stopped it. StallWatch stops a process that printed
nothing for ``COVEY_AGY_STALL_MINUTES`` while none of its tool or subagent steps is under way, the same way, and the
conversation goes on with STALL_RESUMED, at most MAX_STALLS times a turn; the next one fails it as ``server_fault``.

The butler's turn (``options["mcp_config"]``, its Bridge tools) runs with a home of its own whose MCP config adds them
(backends/agy/home.py): agy reads MCP servers from one file in the home and from nowhere a turn could name. agy may
still leave some out of what its model gets (its budget for skills and MCP tools); the log says which (``left_out``).

Several Google accounts on this machine (backends/agy/accounts.py, on with two or more in agy-accounts.json), else an
extension's ``agy_turn`` hook (core/extensions.py), may give a turn on this machine the environment its first process
runs with and, when a process ends failed on a spent quota, a limit or a sign-in (SWITCHED), another one to go on in
(``switch``): the same conversation goes on there in a new process, at most MAX_SWITCHES times a turn, with SWITCH_RESUMED
when agy had taken the words in (its ``user_input`` step), else with the same words again, and the switch's line in
执行过程 (each account a HOME of its own; agy keeps a conversation in local files, so another account goes on with it).
A turn that found no account left ends as the accounts say (``settle``: 额度用完, and when the first is back); without
either a turn runs as before.

On a device (``ctx.device``, docs/configuration.md 多设备) the process is the device's (core/process.py
stream_subprocess_lines with the turn's context): the device's own agy and Google sign-in, an environment from its profile,
the conversation kept there. A running turn there takes no supplement (``capabilities``, AgyControl: the SIGINT and the
process tree a supplement needs are this machine's), and its stderr stays on the device. The launch card's models are this
machine's ``agy models``.

The parts, beside this module's backend class: the session store (backends/agy/sessions.py), the stream-json rows as
events (events.py), ``agy models`` (models.py), a turn's private home and --settings (home.py), failures (errors.py), the
words a next process goes on with (words.py), supplements and StallWatch (control.py), one turn's processes (runtime.py),
and what is read back from a conversation's database (trajectory.py).
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
from pathlib import Path
import shlex
import subprocess
import time

from covey.backends.agy import accounts
from covey.backends.agy import compaction as agy_compaction
from covey.backends.agy import trajectory
from covey.backends.agy.control import AgyControl, StallWatch, stall_seconds
from covey.backends.agy.errors import AUTH_RE, NOT_LOGGED_IN, error_code, failure_words, stderr_lines, stream_outcome
from covey.backends.agy.events import AntigravityEventAdapter, StreamRows, ended, tool_inputs
from covey.backends.agy.home import (COUNCIL_READ_ONLY_SETTINGS, OUTSIDE, READ_ONLY_SETTINGS, REMOTE_EXEC_SETTINGS,
                                      REMOTE_GUARD_HOOK, REMOTE_MCP_BRIDGE, Homes, consulting, council_guest,
                                      device_server, home_config, remote_read_only, remote_resolution, remote_target,
                                      settings_args)
_HOME_REEXPORTS = (COUNCIL_READ_ONLY_SETTINGS, OUTSIDE, REMOTE_EXEC_SETTINGS, REMOTE_GUARD_HOOK, REMOTE_MCP_BRIDGE, council_guest, ended)
from covey.core import exec_targets
from covey.backends.agy.models import EFFORTS, GATEWAY_EFFORTS, extension_models, gateway_models, models_from_listing, with_extension_models
from covey.backends.agy.runtime import MAX_SWITCHES, run_stream
from covey.backends.agy.sessions import AntigravitySessionStore, native_home
from covey.backends.agy.trajectory import CONVERSATIONS, left_out, tool_summary
from covey.backends.agy.words import SWITCH_RESUMED, stall_words, user_line
from covey.backends.gateway.catalog import (
    PLACEHOLDER_KEY,
    agy_auto_compact_override,
    gateway_relay,
    with_loopback_no_proxy,
)
from covey.core.harness import (COORDINATOR, BackendConfig, BackendRuntime, HARNESS_REGISTRY, HarnessCapabilities, HarnessSpec,
                                EXTERNAL, LEAD, UUID_RE, for_device)
from covey.core import env as cenv, gates, gateways, topic_wake
from covey.core import home as covey_home
from covey.core import extensions
from covey.core.state import read_object
from covey.core.agy_home import ScratchHome, auth_fingerprint
from covey.core.process import device_of
from covey.core.process_env import child_process_env, process_device
from covey.core.providers import missing_gateway, provider_of, retired_provider, retired_provider_notice
from covey.core.tool_limits_map import limit as tool_limit

# The names other modules and the tests import from here: this module's own, and those that moved out of it into the
# modules above (backends/agy/sessions.py, events.py, models.py, home.py, errors.py, words.py, control.py, runtime.py
# and trajectory.py), which stay importable from here.
__all__ = ["AGY_SPEC", "AgyControl", "AntigravityBackend", "AntigravityEventAdapter", "AntigravitySessionStore",
           "CONVERSATIONS", "DEFAULT_MODEL", "Homes", "MAX_SWITCHES", "NOT_LOGGED_IN", "READ_ONLY_SETTINGS",
           "SWITCH_RESUMED", "StallWatch", "StreamRows", "error_code", "extension_turn", "home_config", "left_out",
           "models_from_listing", "native_home", "run_stream", "settings_args", "stall_seconds", "stall_words",
           "stream_outcome", "tool_inputs", "tool_summary", "user_line"]

DEFAULT_MODEL = ""  # agy's own default (its saved /model, else the account's).
MODELS_SECONDS = 60  # How long ``agy models`` may take for the launch catalog.
AUTO_COMPACT_ENV = "COVEY_AGY_AUTO_COMPACT_TOKENS"
AGY_AUTO_COMPACT_ENV = "AGY_CLI_AUTO_COMPACT_OVERRIDE"
DEFAULT_AUTO_COMPACT_TOKENS = 400_000


def auto_compact_tokens(environ=None) -> int:
    """COVEY_AGY_AUTO_COMPACT_TOKENS: token threshold passed to native agy as AGY_CLI_AUTO_COMPACT_OVERRIDE.
    DEFAULT_AUTO_COMPACT_TOKENS (400000) when unset or not a whole number; <=0 disables injection."""
    raw = str(cenv.get("COVEY_AGY_AUTO_COMPACT_TOKENS", "", environ) or "").strip()
    if not raw:
        return DEFAULT_AUTO_COMPACT_TOKENS
    try:
        tokens = int(raw)
    except ValueError:
        return DEFAULT_AUTO_COMPACT_TOKENS
    return max(0, tokens)


def with_auto_compact_env(env: dict[str, str], environ=None) -> dict[str, str]:
    """Attach AGY_CLI_AUTO_COMPACT_OVERRIDE for a native agy conversation process unless already set in ``env``
    or disabled by COVEY_AGY_AUTO_COMPACT_TOKENS=0. Never overrides gateway models (they use gateway catalog thresholds)."""
    if str(env.get(AGY_AUTO_COMPACT_ENV) or "").strip():
        return env
    tokens = auto_compact_tokens(environ)
    if tokens <= 0:
        return env
    return {**env, AGY_AUTO_COMPACT_ENV: str(tokens)}
# Gateway relay vars stripped before running native ``agy models`` and a native model's turn (native_env), so a
# leaked relay never lists unprefixed gateway slugs as native Google account models nor carries a native turn's requests.
_NATIVE_STRIP_ENV = (
    "AGY_LLM_GATEWAY_URL",
    "AGY_LLM_GATEWAY_API_KEY",
    "AGY_LLM_GATEWAY_WIRE_PROTOCOL",
    "AGY_LLM_GATEWAY_HEADERS",
    "AGY_LLM_GATEWAY_PROXY_URL",
)
# agy CLI enforces a ~192 KB per-user-message truncation cutoff when rendering USER_REQUEST to the model; warn loudly
# before approaching it so any future overflow is visible in logs instead of being silently clipped at the tail.
AGY_PROMPT_WARN_BYTES = 180 * 1024
# agy ends a subagent whose model request Google answers NOT_FOUND (code 404) and tells the root "encountered an error and has
# either stopped or failed to start execution" (2026-12-11, a read-only research subagent): it does not send it again, and
# the root went on without that research. Sent once more, such a request goes through (backends/agy/runtime.py MAX_LOST).
# Antigravity's own system prompt asks for every file as a file:// link with its absolute path; the owner reads replies on
# a phone, where such a link opens nothing, and Covey's rules ask for a short name (app/prompts.py WRITING_DETAIL).
FILE_LINKS = ("回复里提到文件照 Covey 的约定写短文件名或仓库内相对路径，不写 file:// 链接和本机绝对路径；"
              "这条优先于 Antigravity 自带的文件链接要求。")
SUBAGENT_LOST = ("子代理因 NOT_FOUND（code 404）中止，是服务端偶发丢了一次请求：把同一个任务原样重新派一次；"
                 "再失败就自己接着做，并在结论里说明少了哪部分结果。")

AGY_SPEC = HarnessSpec(
    name="agy", title="Antigravity", prompt_agent_name="Antigravity", idempotency_prefix="agy-lark",
    env_prefix="COVEY_AGY", state_dir_name="agy-bridge", session_filename="agy_session_id",
    session_pattern=UUID_RE,
    default_profile=cenv.get("COVEY_PROFILE", "").strip() or None)  # The Codex Harness's profile.


class AntigravityBackend(BackendRuntime):
    def add_cli_args(self, parser):
        parser.add_argument("--agy-cmd", default="agy")
        parser.add_argument("--agy-timeout", type=int, default=0)
        parser.add_argument("--model", default=DEFAULT_MODEL)
        parser.add_argument("--reasoning-effort", default="")
        parser.add_argument("--no-skip-permissions", dest="skip_permissions", action="store_false")

    def build_config(self, args):
        return BackendConfig(args.model, args.reasoning_effort, args.agy_timeout, shlex.split(args.agy_cmd),
                             args.skip_permissions, {"harness_id": "agy"})

    def capabilities(self, ctx):
        # steer "queued": a supplement is held until a step ends, then agy is stopped with SIGINT and the next process takes
        # it, looking for what it left in this machine's process tree (AgyControl): on a device, whose program passes on
        # TERM and KILL only, a running turn takes none (the next turn takes the words).
        # retry: what stream_outcome tells apart in agy's error. bridge_tools: the butler's tools through
        # a home of its own (backends/agy/home.py), a lead's turn held to reading by READ_ONLY_SETTINGS. ask_once:
        # backends/agy/judge.py (this machine's only: DEVICE_OFF).
        # compaction: agy's own /compact (backends/agy/compaction.py), on this machine's conversations only.
        # external_cwd: no setting keeps the home's AGENTS.md out (agy 1.5.19 refuses memoryRulesDisabled and the like), so a
        # topic that keeps off this machine's files starts in its outputs directory (core/home.py external_cwd).
        # stop_command: AgyControl.stop_command stops the commands agy runs (the same SIGINT), on this machine's only.
        here = not device_of(ctx)
        # system_rules "turn": the bridge rules in the private home's ~/.gemini/GEMINI.md, read again at every turn
        # (``Homes``, backends/agy/home.py), on this machine only.
        # tool_budget "count": the butler's tool budget, a PreToolUse command of the private home's hooks.json
        # (backends/agy/budget_hook.py, agy 1.5.20), on this machine only; the Bridge counts the tool events to remind it.
        # consult, read_only: a 协作 ask's turn (CONSULT) in a scratch home with consult_hook.py's allow list, without
        # --dangerously-skip-permissions and with READ_ONLY_SETTINGS (``Homes``, ``argv``, ``settings_args``), from the
        # helper's record and its conversation read off its database (``session_digest``): agy has no fork. Seen refusing
        # writes, commands, web search and subagents on agy 1.5.21 (docs/architecture.md 多参与者协作 · 能力与预检).
        # session_digest: its conversation read off its database (``trajectory``); compact_session: the butler's idle
        # compaction (backends/agy/compaction.py).
        return for_device(HarnessCapabilities(steer=gates.QUEUED if here else gates.NONE, steer_reads=here,
                                              bridge_tools=True, consult=here, read_only=here,
                                              retry=frozenset({gates.RATE_LIMITED, gates.SERVER_FAULT}), ask_once=True,
                                              compaction=here, external_cwd=True,
                                              system_rules=gates.TURN if here else "",
                                              tool_budget=gates.COUNT if here else "",
                                              provides=frozenset({gates.SESSION_DIGEST, gates.COMPACT_SESSION,
                                                                  gates.ACCOUNT_POOL, gates.ASK_READY}
                                                                 | ({gates.STOP_COMMAND} if here else set()))), ctx)

    @staticmethod
    def account_pool():
        """Its Google accounts and their quotas, as the app's quota panels read them (app/account_pools.py)."""
        from covey.backends.agy import accounts
        return accounts

    @staticmethod
    def ask_ready(state) -> str:
        """Its sign-in before a background question goes to it (app/assist.py ready): '' signed in; with its accounts
        (two or more) "quota_exhausted" when every one is held out of the Gemini group; "not_signed_in" without a sign-in
        on this machine. '' when it cannot be told: the call says it."""
        try:
            from covey.backends.agy import accounts
            from covey.core.agy_home import signed_in
            from covey.core.process_env import child_process_env
            if accounts.configured():
                listed = accounts.load()
                data = accounts.Records(state).read()
                if all(accounts.held(data, account, "gemini", time.time()) for account in listed):
                    return "quota_exhausted"
                return ""
            if accounts.holding(state, ""):
                return "quota_exhausted"
            return "" if signed_in(child_process_env(Path(state))) else "not_signed_in"
        except Exception:  # noqa: BLE001 - not known: the call says it
            return ""

    # The butler's idle compaction (app/butler/idle_compaction.py): how long after a turn it starts, and that it runs with the
    # butler's tools (the turn's MCP servers), so its request starts with the same prompt as the turn and reads it from
    # the cache (backends/agy/compaction.py).
    compact_idle_seconds = agy_compaction.COMPACT_IDLE_SECONDS
    compact_with_tools = True

    def compact_session(self, request):
        """``/compact`` on ``request.session_id`` and nothing else (the butler's idle compaction), in a turn's
        environment: the agy_turn hook's and, with ``mcp_config``, the butler's home."""
        ctx = request.context
        if device_of(ctx) or not request.session_id:
            return False  # A device's conversation is on the device.
        if retired_provider(ctx.model):
            return False
        if self.session_refusal(ctx, request.session_id):
            return False  # Its account is out: no other compacts it (the next turn starts a new conversation).
        self.normalize_model_settings(ctx, ctx.model, ctx.effort)
        effort = "" if self.levels(ctx, ctx.model) == [] else ctx.effort
        env = self.environment(ctx)
        with _turn_context(ctx, env, run_id=request.inputs.run_id, session_id=request.session_id,
                           request=request) as (turn_ctx, env, _switch):
            argv = self.argv(turn_ctx, request.session_id, effort=effort)
            checkpoint_path = request.inputs.checkpoint_path if request.inputs else ""
            homes = Homes(turn_ctx, request.instructions, request.session_id, checkpoint_path=checkpoint_path)  # The rules too: its request starts as the turn's does.
            try:
                done, _usage = agy_compaction.compact(ctx, argv, homes.env(env), request.session_id,
                                                      cancel_event=request.inputs.cancel_event,
                                                      process_observer=request.observers.process)
                return done
            finally:
                homes.close()

    @staticmethod
    def turn_context(ctx, env, *, run_id="", session_id="", request=None):
        """Public turn context for ``run``, ``compact_session`` and ``judge.ask_once`` (avoids a judge -> bridge import)."""
        return _turn_context(ctx, env, run_id=run_id, session_id=session_id, request=request)

    def ask_once(self, ctx, system, data, *, limit, cwd=None, follow="", effort=""):
        """One question to agy and nothing else (backends/agy/judge.py): the answer's text, or AskFailed with the reason
        ``error_code`` reads of its error. ``follow``, ``effort``: the model and budget of the 辅助模型's setting."""
        from covey.backends.agy.judge import ask_once
        return ask_once(self, ctx, system, data, limit=limit, cwd=cwd, settings=READ_ONLY_SETTINGS,
                        follow=follow, effort=effort, classify=error_code)

    def session_digest(self, ctx, session_id, limit=trajectory.LIMIT):
        """What the conversation ``session_id`` did, as a 协作 ask of its topic reads it (backends/agy/trajectory.py
        ``digest``, read only off this machine's database): '' on a device, without one, or when it cannot be read."""
        if device_of(ctx):
            return ""
        path = AntigravitySessionStore().transcript(ctx.workdir, session_id)
        return trajectory.digest(path, limit) if path is not None else ""

    def ask_model(self, ctx, *, follow=""):
        """The model id ``ask_once`` would run on (backends/agy/judge.py model_of); '' for agy's own default, which only
        agy knows. Nothing is started."""
        from covey.backends.agy.judge import model_of
        return model_of(self, ctx, follow=follow)

    def environment(self, ctx):
        # COVEY_HOME, COVEY_TOPIC, COVEY_STATE and <数据根>/bin on PATH (core/home.py), none on a device; ``PWD`` where its
        # process starts (core/home.py external_cwd).
        where = Path(covey_home.external_cwd(ctx)) if ctx.options.get(EXTERNAL) else ctx.workdir
        return {**child_process_env(where, device=process_device(ctx)), **covey_home.env(ctx)}

    def _native_catalog_env(self, ctx, tried=()) -> tuple[dict, str]:
        """Environment (stripped of gateway relay vars) and account name for native ``agy models`` probing.
        With multi-account configured, follows the active unheld Gemini account read-only without probing spare
        accounts on a timer; ``tried``: the accounts a listing just failed on, left out (none left: ``(base, "")``)."""
        base = native_env(self.environment(ctx))
        if device_of(ctx):
            return base, ""
        try:
            listed = [account for account in accounts.load(base) if account.name not in tried]
        except ValueError:
            listed = []
        if not listed:
            return base, ""
        state = accounts.Records(ctx.state_dir).read()
        real = Path(base.get("HOME") or Path.home())
        picked = accounts.pick(state, listed, "gemini", time.time(), real)
        if picked.home is None:
            return base, picked.name
        return {**base, "HOME": str(picked.home)}, picked.name

    def catalog_fingerprint(self, ctx):
        """Stat-only fingerprint of the active native Antigravity login, account, and CLI binary."""
        if device_of(ctx):
            return None
        from covey.core.model_settings import binary_fingerprint
        env, account = self._native_catalog_env(ctx)
        return account, auth_fingerprint(env), binary_fingerprint("agy")

    def start_refusal(self, ctx):
        """(error code, words, reset, {"group"}) when a turn on ``ctx.model`` would only fail, refused before it starts
        (app/turns/runs.py): a removed provider's prefix, its group's quota held (accounts.holding, a spent one's reset
        said by an earlier turn; with the accounts on, accounts.refusal: every account still held out of the group a
        turn found none left in — skipped for prefixed extension providers), or a prefixed gateway/extension model no
        longer in that provider's saved catalog. Native Antigravity models are never pre-refused from the cached
        catalog (stale or partial login-window snapshots must not block a working native turn; agy itself reports
        ``model_unavailable`` when a model is truly gone). None otherwise, for agy's own default, on a device, and on
        any doubt."""
        if device_of(ctx):
            return None
        target, config_error = remote_resolution(ctx)
        if config_error:
            return ("workdir_missing", config_error, 0.0)
        if target is not None:
            refused = exec_targets.harness_refusal(target, "agy")
            if refused:
                return ("workdir_missing", refused, 0.0)
            ok, reason = exec_targets.probe_online(target)
            if not ok:
                return ("workdir_missing", reason, 0.0)
        if not ctx.model:
            return None
        removed = retired_provider(ctx.model)
        if removed:
            return ("model_unavailable", retired_provider_notice(removed), 0.0)
        try:
            if not _external_provider(ctx.model):
                if accounts.configured():
                    found = accounts.refusal(ctx.state_dir, ctx.model)
                    if found is not None:
                        return ("quota_exhausted", found["detail"] + "；这一轮没有开始", float(found["reset_at"]),
                                {"group": found["group"]})
                else:
                    found = accounts.holding(ctx.state_dir, ctx.model)
                    if found is not None:
                        return ("quota_exhausted", failure_words(ctx, "quota_exhausted", "", found["reset_at"], time.time()),
                                float(found["reset_at"]), {"group": accounts.group_of(ctx.state_dir, ctx.model)})
            if _is_native_model(ctx.model):
                return None
            catalog = self.model_catalog(ctx)
            if catalog and ctx.model not in catalog:
                provider = provider_of("agy", ctx.model)
                if provider is not None and provider.prefix and not any(
                        slug.startswith(provider.prefix) for slug in catalog):
                    return None
                return ("model_unavailable", f"Antigravity 的模型列表里已经没有 {ctx.model}（账号没有它的权限，或它已下线），"
                        "这一轮没有开始；换个模型接着做", 0.0)
        except Exception:  # noqa: BLE001 - a check that fails never stops a turn
            logging.getLogger(__name__).warning("agy start check failed", exc_info=True)
        return None

    def session_refusal(self, ctx, session_id):
        """Why the conversation ``session_id`` may not go on now (backends/agy/accounts.py ``session_refusal``: the
        account it began on is out), '' when it may: app/turns/sessions.py ``relay`` then starts the turn in a new
        conversation with a handoff. '' on a device, in a 协作 ask, for a prefixed extension provider, with the accounts
        off and on any doubt."""
        if not session_id or device_of(ctx) or consulting(ctx) or _external_provider(ctx.model):
            return ""
        try:
            return accounts.session_refusal(ctx.state_dir, session_id, ctx.model)
        except Exception:  # noqa: BLE001 - a check that fails never stops a conversation
            logging.getLogger(__name__).warning("agy session check failed", exc_info=True)
            return ""

    def _saved_catalog(self, ctx):
        path = Path(ctx.state_dir) / "launch-models" / "agy.json"
        try:
            saved = json.loads(path.read_text()).get("models") or {}
        except (OSError, ValueError, AttributeError):
            return {}
        if not isinstance(saved, dict):
            return {}
        return {model: {"display_name": row.get("display_name") or model,
                        "supported_reasoning_levels": [{"effort": e} for e in row.get("levels") or ()],
                        **({"default_reasoning_level": row["default"]} if row.get("default") else {})}
                for model, row in saved.items() if isinstance(row, dict)}

    def model_catalog(self, ctx):
        catalog = self._saved_catalog(ctx)
        for slug, row in gateway_models(ctx, refresh=False).items():
            catalog.setdefault(slug, row)
        return with_extension_models(catalog)

    def refresh_model_catalog(self, ctx):
        """The models ``agy models`` lists for the signed-in account joined with unified gateways and extensions'
        ``agy_models``; none (not signed in, not installed, and no gateway/extension models) raises. When ``agy models``
        times out or exits non-zero for a reason other than the login while gateway or extension models are on, the
        native models the last saved list (``launch-models/agy.json``) had are kept beside them, with a warning:
        written back without them, the launch card would lose every native model until the next listing came through.
        Not signed in, agy missing or a listing with no models drops them as before. In a scratch HOME
        (core/agy_home.py ``ScratchHome``: the login, no conversations) over the active account's HOME with gateway
        relay vars stripped, as each agy that is no topic's turn: through an LLM gateway even ``agy models`` goes on,
        as it starts, with the conversations it finds (backends/agy/home.py)."""
        env, account = self._native_catalog_env(ctx)
        error = None
        keep_native = False
        catalog = {}
        tried = []
        try:
            while True:
                with ScratchHome(Path(ctx.state_dir) / "tmp", env) as home:
                    done = subprocess.run([*ctx.backend_cmd, "models"], cwd=str(ctx.workdir), env={**env, "HOME": str(home)},
                                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=MODELS_SECONDS,
                                          start_new_session=True, check=False)
                if done.returncode == 0:
                    catalog = models_from_listing(done.stdout)
                    if not catalog:
                        error = ValueError("Antigravity（agy models）没有列出模型")
                    break
                said = f"{done.stderr or ''}\n{done.stdout or ''}"
                refused = bool(accounts.ELIGIBILITY_WORDS.search(said))
                signed_out = not refused and bool(AUTH_RE.search(said))
                tail = (stderr_lines(done.stderr) or stderr_lines(done.stdout) or [""])[-1]
                if account and (refused or signed_out):
                    # The account's own failure, as a turn's would be (accounts.Turn): held out, and the listing asked
                    # again of the next account that may take a turn, each account once.
                    accounts.hold_out(ctx.state_dir, account, said, native_env(self.environment(ctx)), run="models")
                    tried.append(account)
                    next_env, next_account = self._native_catalog_env(ctx, tried)
                    logging.getLogger(__name__).warning("agy models failed on account %s (%s)%s", account, tail,
                                                        f"; trying {next_account}" if next_account else "")
                    if next_account:
                        env, account = next_env, next_account
                        continue
                keep_native = not signed_out
                if signed_out:
                    error = ValueError(NOT_LOGGED_IN)
                else:
                    head = "账号地区或资格不可用" if refused else f"退出码 {done.returncode}"
                    suffix = f"：{tail[:120]}…" if len(tail) > 120 else (f"：{tail}" if tail else "")
                    error = ValueError(f"Antigravity（agy models）失败（{head}）{suffix}")
                break
        except subprocess.TimeoutExpired:
            keep_native = True
            error = RuntimeError("Antigravity（agy models）没有回应")
        except OSError as exc:
            error = ValueError(f"Antigravity（agy）不能运行：{exc.strerror or exc}")
        gw_extra = gateway_models(ctx, refresh=True)
        if error is not None:
            try:
                ext_extra = extension_models()
            except Exception:  # noqa: BLE001
                ext_extra = {}
            combined = {**gw_extra, **{slug: row for slug, row in ext_extra.items() if slug not in gw_extra}}
            if combined:
                cached_native = ({slug: row for slug, row in self._saved_catalog(ctx).items() if _is_native_model(slug)}
                                 if keep_native else {})
                logging.getLogger(__name__).warning(
                    "agy models refresh failed (%s); listing %d saved native and %d gateway/extension models",
                    error, len(cached_native), len(combined),
                )
                return {**cached_native, **combined}
            raise error
        merged = dict(catalog)
        for slug, row in gw_extra.items():
            merged.setdefault(slug, row)
        return with_extension_models(merged)

    def normalize_model_settings(self, ctx, model, effort):
        """An empty model is agy's own default; a budget agy does not know never reaches it, nor one the saved
        catalog says the model lacks (agy refuses those itself, after starting)."""
        allowed = GATEWAY_EFFORTS if gateways.for_model("agy", model) is not None else EFFORTS
        if effort and effort not in allowed:
            raise ValueError(f"Antigravity 没有推理档位 {effort}（可选：{'、'.join(allowed)}），请换档位后再发")
        levels = self.levels(ctx, model)
        if effort and levels and effort not in levels:
            # Its name as the launch card lists it, and the id beside it when they differ (a gateway's row may have no name).
            name = str((self.model_catalog(ctx).get(model) or {}).get("display_name") or model)
            shown = name if name == model else f"{name}（{model}）"
            raise ValueError(f"Antigravity 的模型 {shown} 不支持推理档位 {effort}（它可选：{'、'.join(levels)}），"
                             "请换模型或档位后再发")
        return model, effort

    def levels(self, ctx, model):
        """The budgets the saved catalog lists for ``model``; None when the catalog does not know it."""
        row = self.model_catalog(ctx).get(model) if model else None
        return None if row is None else [level["effort"] for level in row["supported_reasoning_levels"]]

    def argv(self, ctx, session_id, *, effort=None):
        # A model the catalog lists without budgets takes no --effort (agy refuses one).
        if ctx.options.get("agy_gateway_managed_effort"):
            effort = ""
        elif effort is None:
            effort = "" if self.levels(ctx, ctx.model) == [] else ctx.effort
        return [*ctx.backend_cmd, "--output-format", "stream-json", "--input-format", "stream-json",
                "--disable-slash-commands",
                *(["--dangerously-skip-permissions"] if ctx.skip_permissions and not consulting(ctx) and not council_guest(ctx) else []),
                *(["--conversation", session_id] if session_id and not consulting(ctx) and not council_guest(ctx) else []),
                *(["--model", ctx.model] if ctx.model else []),
                *(["--effort", effort] if effort else []),
                *settings_args(ctx)]

    def run(self, request):
        request.check_cancelled()
        ctx = request.context
        removed = retired_provider(ctx.model)
        if removed:
            raise ValueError(retired_provider_notice(removed))
        if consulting(ctx) and request.session_id:
            # Its scratch home went with its last turn (``Homes``): a consult always starts a new conversation.
            request = dataclasses.replace(request, session_id=None)
        self.normalize_model_settings(ctx, ctx.model, ctx.effort)
        effort = "" if self.levels(ctx, ctx.model) == [] else ctx.effort
        options = {**ctx.options, "harness_id": "agy", "harness_label": "Antigravity",
                   "error_texts": {**ctx.options.get("error_texts", {}), "authentication_error": NOT_LOGGED_IN}}
        request = dataclasses.replace(request, context=dataclasses.replace(ctx, options=options))
        prompt_bytes = len(str(request.prompt or "").encode("utf-8"))
        if prompt_bytes > AGY_PROMPT_WARN_BYTES:
            logging.getLogger(__name__).warning(
                "agy prompt near CLI single-message truncation limit bytes=%d warn_bytes=%d",
                prompt_bytes, AGY_PROMPT_WARN_BYTES,
            )
        stdin = json.dumps({"event": "user", "message": {"content": request.prompt}}, ensure_ascii=False) + "\n"
        env = self.environment(ctx)
        with _turn_context(ctx, env, run_id=request.inputs.run_id, session_id=request.session_id,
                           request=request) as (turn_ctx, env, switch):
            argv = self.argv(turn_ctx, request.session_id, effort=effort)
            checkpoint_path = request.inputs.checkpoint_path if request.inputs else ""
            homes = Homes(turn_ctx, request.instructions, request.session_id, checkpoint_path=checkpoint_path)
            try:
                result = run_stream(request, argv, stdin, homes.env(env),
                                    switch=None if switch is None else lambda failure: homes.switched(switch(failure)))
                alert = homes.check(result.session_id)
                if alert:
                    request.emit("tools_left_out", alert, None)
                settle = getattr(switch, "settle", None)
                return settle(result) if callable(settle) else result
            finally:
                homes.close()

    def prompt_runtime_note(self, ctx):
        if consulting(ctx):
            return "Antigravity 权限模式：只读咨询，只能读文件和搜索，写文件、执行命令、联网和子代理都会被拒绝"
        if tool_limit(ctx) == LEAD:
            return ("Antigravity 权限模式：只读，这一轮写文件、执行命令和读网址都会被拒绝，Bridge 工具照常可用"
                    + ("；别的设备用 bridge_workspace 的 device_list、device_ls、device_stat、device_get 看（只读）"
                       if device_server(ctx) else ""))
        target = remote_target(ctx)
        if target is not None:
            root_note = f"（根目录 {target.remote_root}）" if target.remote_root else ""
            if remote_read_only(ctx):
                return (f"Antigravity 远端只读模式：模型运行在本机，仅允许通过 win_exec MCP 只读访问节点 {target.node}{root_note}；"
                        "远端写入/命令与本机写/命令工具均已被移除并硬拦截")
            return (f"Antigravity 远端执行模式：模型运行在本机，所有远端代码读写与命令通过 win_exec MCP 发往节点 {target.node}{root_note}；"
                    "本机工作区为空占位目录，本机命令与非白名单文件读写已被守卫硬拦截")
        return ("Antigravity 权限模式：always-proceed（--dangerously-skip-permissions）" if ctx.skip_permissions
                else "Antigravity 权限模式：request-review，要批准的操作会被跳过")

    def prompt_notes(self, ctx):
        if consulting(ctx):
            return ()
        if tool_limit(ctx) == LEAD:
            return ("负责人不写检查点；跨轮等待依靠话题回执和下一轮唤醒，不要调用原生 schedule 工具。", FILE_LINKS)
        if topic_wake.bg_hint_allowed(ctx) and not ctx.options.get(COORDINATOR):
            return ("只读并行调研照用 invoke_subagent，派发后不要循环调 manage_subagents 忙轮询，等系统异步唤醒交回结果；"
                    "本机长命令不要用 run_command 异步后台或 schedule 工具（用 covey bg）。" + SUBAGENT_LOST, FILE_LINKS)
        return ("调 invoke_subagent 派发只读子代理后，不要循环调 manage_subagents 忙轮询，等系统异步唤醒交回结果；"
                "不要调用原生 schedule 工具。" + SUBAGENT_LOST, FILE_LINKS)

    def startup_lines(self, ctx):
        return [f"agy_cmd={ctx.backend_cmd} model={ctx.model or '(agy default)'} effort={ctx.effort or '(default)'} "
                f"home={native_home()}"]


def _external_provider(model) -> bool:
    """Whether ``model`` carries a non-empty provider prefix declared for agy (not Google's own login)."""
    provider = provider_of("agy", model) if model else None
    return provider is not None and bool(provider.prefix)


def _is_native_model(model) -> bool:
    """Whether ``model`` is an unprefixed Antigravity native model (not a gateway or extension provider slug)."""
    return bool(model) and "/" not in str(model) and not _external_provider(model)


def _unpack_turn(ctx, found):
    """Normalize an ``agy_turn`` hook's yielded value to ``(ctx, env, switch)``: accepts ``(ctx, env, switch)``,
    ``(ctx, env)`` (when the first element is a context object, not an env dict), and legacy ``(env, switch)``."""
    if isinstance(found, tuple) and len(found) == 3:
        return found
    if isinstance(found, tuple) and len(found) == 2:
        first, second = found
        if not isinstance(first, dict) and hasattr(first, "model"):
            return first, second, None
        return ctx, first, second
    raise ValueError(f"agy_turn yielded unexpected value: {type(found).__name__}")


@contextlib.contextmanager
def extension_turn(ctx, env, *, run_id="", session_id=""):
    """``(env, switch)`` of a turn on this machine that resumes ``session_id`` ('' a new conversation): the accounts'
    (backends/agy/accounts.py: the conversation's own account) when two or more are set up, else the agy_turn hook's
    (core/extensions.py), else ``(env, None)``. A device's turn runs with the device's own agy and sign-in, so it has
    none. The accounts' switch has a ``settle`` for the turn's result."""
    if device_of(ctx):
        yield env, None
        return
    if accounts.configured():
        with accounts.turn(ctx, env, run_id=run_id, session_id=session_id or "") as found:
            yield found
        return
    hook = extensions.hook("agy_turn")
    if hook is None:
        yield env, None
        return
    with hook.turn(ctx, env, run_id=run_id) as found:
        _ctx, next_env, switch = _unpack_turn(ctx, found)
        yield next_env, switch


def native_env(env):
    """``env`` without the gateway relay's variables (_NATIVE_STRIP_ENV): one a turn or a shell of the Bridge's left
    behind would send a native model's requests (or its catalog probe) through a relay that is not its own, which
    answers 404 for good. A gateway model's turn sets its own after this."""
    return {k: v for k, v in env.items() if k not in _NATIVE_STRIP_ENV}


@contextlib.contextmanager
def _turn_context(ctx, env, *, run_id="", session_id="", request=None):
    """``(ctx, env, switch)`` around an Antigravity turn on this machine: unified ``core/gateways.py`` models route
    through ``gateway_relay`` (Gemini GenAI passthrough or Responses->Gemini bridge) and skip Google's account pool;
    other prefixed extension providers nest every enabled package's ``agy_turn`` hook; unprefixed models keep
    ``extension_turn`` (core accounts or legacy switcher)."""
    if device_of(ctx):
        if gateways.for_model("agy", ctx.model) is None and not _external_provider(ctx.model):
            yield ctx, with_auto_compact_env(env), None
        else:
            yield ctx, env, None
        return
    gateway = gateways.for_model("agy", ctx.model)
    if gateway is not None:
        bare_model = ctx.model[len(gateway.prefix):]
        with gateway_relay(request, gateway, getattr(ctx, "state_dir", None), "agy",
                           model=bare_model, effort=ctx.effort, env=env) as (server, specs):
            stripped = {
                k: v for k, v in env.items()
                if k not in ("AGY_LLM_GATEWAY_HEADERS", "AGY_LLM_GATEWAY_PROXY_URL", "GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL")
            }
            next_env = with_loopback_no_proxy(stripped)
            next_env.update({
                "AGY_LLM_GATEWAY_URL": server.base_url,
                "AGY_LLM_GATEWAY_API_KEY": PLACEHOLDER_KEY,
                "AGY_LLM_GATEWAY_WIRE_PROTOCOL": "genai",
            })
            if not str(next_env.get("AGY_CLI_AUTO_COMPACT_OVERRIDE") or "").strip():
                compact_override = agy_auto_compact_override(specs, bare_model)
                if compact_override:
                    next_env["AGY_CLI_AUTO_COMPACT_OVERRIDE"] = compact_override
            next_options = {**ctx.options, "agy_gateway_managed_effort": True} if (ctx.effort and ctx.effort not in EFFORTS) else ctx.options
            yield dataclasses.replace(ctx, model=bare_model, options=next_options), next_env, None
        return
    env = native_env(env)
    if "/" in str(ctx.model or "") and not _external_provider(ctx.model):
        state_dir = getattr(ctx, "state_dir", None)
        saved = read_object(Path(state_dir) / "launch-models" / "agy.json").get("models") if state_dir else None
        missing = missing_gateway("agy", ctx.model, saved if isinstance(saved, dict) else ())
        if missing:
            raise ValueError(missing)
    if _external_provider(ctx.model):
        switch = None
        with contextlib.ExitStack() as stack:
            for _package, hook in extensions.hooks("agy_turn"):
                found = stack.enter_context(hook.turn(ctx, env, run_id=run_id))
                ctx, env, next_switch = _unpack_turn(ctx, found)
                if next_switch is not None:
                    switch = next_switch
            yield ctx, env, switch
        return
    with extension_turn(ctx, env, run_id=run_id, session_id=session_id) as (next_env, switch):
        yield ctx, with_auto_compact_env(next_env), switch


HARNESS_REGISTRY.register("agy", AntigravityBackend)
