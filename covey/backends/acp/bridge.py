"""The ACP Harness: any coding agent that speaks Agent Client Protocol v1 (Cursor CLI, Gemini CLI, Qwen Code ...), each a
provider of it (core/acp_agents.py, harnesses.json ``acp_agents``).

One turn is one agent process: ``initialize``, the session (``session/resume`` of the topic's native session when the agent
offers it, else ``session/load``, else a new session and a note saying so; ``session/fork`` of a fork's source), the model
chosen on the session, ``session/prompt``, and the agent's ``session/update`` notifications read until the prompt is
answered. The agent's ``session/request_permission`` is answered at once by the turn's permission (全自动 approves every
request, 默认 only reading and searching); a stop is ``session/cancel``.

What ``initialize`` offered lights the rest (backends/acp/offer.py): rules at the system level, images with the prompt, a
supplement into the running turn (backends/acp/control.py), a fork of the session, the turn's MCP servers; questions are
asked live once the roster keeps an ACP turn open on them, else they go through the checkpoint as on dsh and Antigravity.
A turn held to reading (READ) or a 协作 ask (CONSULT) runs only on an agent whose ``verified`` names that hold, never by
what it offers; the butler and a project's lead do not run on ACP. What an agent says in words where ACP has no code (a
spent quota, a lost session, a permission request that is a question) is its dialect (core/acp_agents.py).
The session pointer reads ``<agent>:<session id>``, so a topic switched to another agent starts a new session there.
"""
from __future__ import annotations

import dataclasses
import json
import re
import subprocess
import time
from pathlib import Path

from covey.backends.acp import client, errors, offer as offers
from covey.backends.acp.control import AcpControl, form_questions, permission_question
from covey.backends.acp.events import AcpEventAdapter
from covey.core import acp_agents, env as cenv, home, plugin_inject, roster, tool_limits_map
from covey.core.attachments import MAX_IMAGE_BYTES, read_images
from covey.core.failure import said_of
from covey.core import turn_outcome
from covey.core.harness import (CONSULT, READ, BackendConfig, BackendRuntime, HARNESS_REGISTRY, HarnessSpec,
                                JobCancelled, for_device)
from covey.core.paths import data_home
from covey.core.process import deadline, expired
from covey.core.process_env import child_process_env
from covey.core.reply_state import ReplyState
from covey.core.result import MAX_REPLY_BYTES
from covey.core.state import ensure_private_dir, read_json, write_json

SESSION_RE = re.compile(r"[a-z][a-z0-9-]{0,30}:[^\s]{1,200}")
NO_AGENT = "没有配置 ACP agent（harnesses.json 的 acp_agents），ACP Harness 不可用"
PROTOCOL = 1
CLIENT = {"name": "covey", "title": "Covey", "version": "1"}
CANCEL_GRACE = 8  # Seconds the agent has to answer its prompt after a stop before its process group is stopped.
CATALOG_FRESH = 3600  # Seconds a probe's models are used without asking the agent again.
PROBE_SECONDS = 60
# A reply that is an error the agent printed as its words (Cursor's "Error: RetriableError: ..." ends a turn with end_turn).
ERROR_REPLY = re.compile(r"\A\s*Error:\s+(?:[A-Za-z]+Error\b|\[internal\])")
# What the default permission lets through: reading and searching, never a change or a command.
SAFE_KINDS = frozenset({"read", "search", "think", "fetch"})
# What a turn held to reading (a verified agent's READ or CONSULT turn) lets through: no change, no command, no network.
HELD_KINDS = frozenset({"read", "search", "think"})
# The verified holds a limited turn runs on (core/acp_agents.py VERIFIABLE): READ and LEAD read only, CONSULT (a 协作 ask)
# both, as app/turns/tool_limits.py refusal asks of the capabilities they light.
HOLDS = {READ: ("read_only",), tool_limits_map.LEAD: ("read_only",), CONSULT: ("read_only", "consult")}


def native_home() -> Path:
    return data_home() / "acp"


ACP_SPEC = HarnessSpec(
    name="acp", title="ACP", prompt_agent_name="ACP agent", idempotency_prefix="acp-lark", env_prefix="COVEY_ACP",
    state_dir_name="acp-lark-bridge", session_filename="acp_session_id", session_pattern=SESSION_RE,
    default_profile=cenv.get("COVEY_PROFILE", "").strip() or None, native_default_model=False)  # The Codex Harness's profile.


class AcpSessionStore:
    def sessions_dir(self, workdir):
        return native_home()  # The sessions are each agent's own, wherever it keeps them.

    def transcript(self, workdir, session_id):
        return None


def session_ref(agent, session_id):
    """The pointer text of agent ``agent``'s session ``session_id``."""
    return f"{agent.name}:{session_id}"


def session_of(agent, pointer):
    """The agent's own session id in ``pointer`` when it is this agent's, else ''."""
    head, _, rest = str(pointer or "").partition(":")
    return rest if head == agent.name else ""


# --- models -------------------------------------------------------------------------------------------------------


def _normalize_reasoning_levels(raw) -> list[dict]:
    """Normalize reasoning levels from strings or ``{"effort": ...}`` objects into catalog rows."""
    levels: list[str] = []
    if not isinstance(raw, (list, tuple)):
        return []
    for item in raw:
        effort = item.get("effort") if isinstance(item, dict) else item
        if isinstance(effort, str):
            cleaned = effort.strip()
            if cleaned and cleaned not in levels:
                levels.append(cleaned)
    return [{"effort": level} for level in levels]


def _model_entry(display_name: str, levels=(), default_level: str = "") -> dict:
    """Build a normalized per-model metadata entry with optional reasoning levels."""
    normalized = _normalize_reasoning_levels(levels)
    allowed = {row["effort"] for row in normalized}
    cleaned_default = str(default_level).strip() if isinstance(default_level, str) else ""
    return {
        "display_name": display_name,
        "supported_reasoning_levels": normalized,
        "default_reasoning_level": cleaned_default if cleaned_default in allowed else "",
    }


def _select_option_values(option: dict) -> list[tuple[str, str]]:
    """Flatten a configOption's ``options`` (including option groups) into ``(value, name)`` pairs."""
    raw_options = option.get("options")
    if not isinstance(raw_options, list):
        return []
    pairs: list[tuple[str, str]] = []
    for row in raw_options:
        rows = row.get("options") if isinstance(row, dict) and isinstance(row.get("options"), list) else [row]
        for each in rows:
            if isinstance(each, dict) and isinstance(each.get("value"), str) and each["value"]:
                label = each["name"] if isinstance(each.get("name"), str) and each["name"] else each["value"]
                pairs.append((each["value"], label))
    return pairs


def thought_level_of(result) -> tuple[str, list[str], str]:
    """``(config_id, levels, current_value)`` for the ``thought_level`` configOption in a session answer."""
    if not isinstance(result, dict):
        return "", [], ""
    for option in result.get("configOptions") or ():
        if not isinstance(option, dict) or option.get("category") != "thought_level":
            continue
        opt_id = option["id"] if isinstance(option.get("id"), str) and option["id"] else "thought_level"
        levels: list[str] = []
        for value, _label in _select_option_values(option):
            if value not in levels:
                levels.append(value)
        raw_cur = option.get("currentValue")
        current = raw_cur.strip() if isinstance(raw_cur, str) else ""
        if current and not levels:
            levels.append(current)
        return opt_id, levels, current
    return "", [], ""


def models_of(result):
    """(id -> model metadata dict, current id) of what ``session/new`` or ``session/load`` said of the models and
    optional ``thought_level`` config option: the ``models`` state, else the config option of category ``model``."""
    _opt_id, thought_levels, thought_default = thought_level_of(result)
    state = result.get("models") if isinstance(result, dict) else None
    if isinstance(state, dict) and isinstance(state.get("availableModels"), list):
        found = {}
        for row in state["availableModels"]:
            if isinstance(row, dict) and isinstance(row.get("modelId"), str) and row["modelId"]:
                name = row["name"] if isinstance(row.get("name"), str) and row["name"] else row["modelId"]
                row_levels = row.get("supported_reasoning_levels") if "supported_reasoning_levels" in row else thought_levels
                row_default = row.get("default_reasoning_level") if "default_reasoning_level" in row else thought_default
                found[row["modelId"]] = _model_entry(name, row_levels, row_default)
        return found, str(state.get("currentModelId") or "")
    for option in (result.get("configOptions") if isinstance(result, dict) else None) or ():
        if isinstance(option, dict) and option.get("category") == "model" and isinstance(option.get("options"), list):
            found = {
                value: _model_entry(label, thought_levels, thought_default)
                for value, label in _select_option_values(option)
            }
            return found, str(option.get("currentValue") or "")
    return {}, ""


def model_option(result):
    """The id of the model config option of a session, '' when it has none."""
    for option in (result.get("configOptions") if isinstance(result, dict) else None) or ():
        if isinstance(option, dict) and option.get("category") == "model" and isinstance(option.get("id"), str):
            return option["id"]
    return ""


def _parse_model_object(row: dict, fallback_id: str = "") -> tuple[str, dict] | None:
    model_id = fallback_id
    if not model_id:
        for key in ("id", "modelId"):
            raw_id = row.get(key)
            if isinstance(raw_id, str) and raw_id.strip():
                model_id = raw_id.strip()
                break
    if not model_id:
        return None
    display = model_id
    for key in ("display_name", "name"):
        raw_name = row.get(key)
        if isinstance(raw_name, str) and raw_name.strip():
            display = raw_name.strip()
            break
    levels = row.get("supported_reasoning_levels")
    default_level = row.get("default_reasoning_level")
    return model_id, _model_entry(display, levels, default_level if isinstance(default_level, str) else "")


def listed(text):
    """id -> model metadata dict of a models command's output: JSON list/object (plain or structured with
    ``supported_reasoning_levels`` / ``default_reasoning_level``), else one id a line."""
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if isinstance(value, dict) and isinstance(value.get("models"), list):
        value = value["models"]
    if isinstance(value, list):
        found = {}
        for each in value:
            if isinstance(each, str) and each.strip():
                mid = each.strip()
                found[mid] = _model_entry(mid)
            elif isinstance(each, dict):
                parsed = _parse_model_object(each)
                if parsed is not None:
                    found[parsed[0]] = parsed[1]
        return found
    if isinstance(value, dict):
        found = {}
        for k, v in value.items():
            if not isinstance(k, str) or not k.strip():
                continue
            mid = k.strip()
            if isinstance(v, dict):
                parsed = _parse_model_object(v, fallback_id=mid)
                if parsed is not None:
                    found[parsed[0]] = parsed[1]
            else:
                found[mid] = _model_entry(str(v) if v else mid)
        return found
    found = {}
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if parts and not parts[0].startswith(("#", "-")):
            display = parts[1].strip(" -") if len(parts) > 1 else parts[0]
            found[parts[0]] = _model_entry(display)
    return found


def agent_env(agent, ctx):
    return {**child_process_env(ctx.workdir), **home.env(ctx), **dict(agent.env)}


def catalog_path(ctx, agent):
    return ctx.state_dir / "acp-models" / f"{agent.name}.json"


def _normalize_catalog_map(raw_models) -> dict[str, dict]:
    """Normalize either ``{id: name}`` or ``{id: {display_name, ...}}`` into uniform metadata entries."""
    out: dict[str, dict] = {}
    if not isinstance(raw_models, dict):
        return out
    for model_id, item in raw_models.items():
        if not isinstance(model_id, str) or not model_id:
            continue
        if isinstance(item, dict):
            parsed = _parse_model_object(item, fallback_id=model_id)
            if parsed is not None:
                out[parsed[0]] = parsed[1]
        else:
            out[model_id] = _model_entry(str(item) if item else model_id)
    return out


def read_catalog(ctx, agent):
    """The models a probe of ``agent`` saved: (id -> metadata dict, saved at); ({}, 0) for none."""
    try:
        saved = read_json(catalog_path(ctx, agent))
        details = saved.get("details")
        raw = details if isinstance(details, dict) else saved["models"]
        return _normalize_catalog_map(raw), float(saved["updated_at"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, 0.0


def read_catalog_binary(ctx, agent):
    """The CLI binary fingerprint saved alongside ``agent``'s cached catalog, or None."""
    try:
        saved = read_json(catalog_path(ctx, agent))
    except (OSError, ValueError):
        return None
    raw = saved.get("binary") if isinstance(saved, dict) else None
    return tuple(raw) if isinstance(raw, list) else None


def probe(agent, ctx):
    """The models of ``agent`` (id -> metadata dict): its ``models``, else its ``models_command``'s output, else what
    a session of its own process says (``session/new`` including ``thought_level`` configOptions). Raises ValueError
    when there are none."""
    if agent.models:
        return _normalize_catalog_map(dict(agent.models))
    env = agent_env(agent, ctx)
    if agent.models_command:
        try:
            done = subprocess.run(list(agent.models_command), capture_output=True, text=True, timeout=PROBE_SECONDS, env=env,
                                  cwd=str(ctx.workdir), check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"{agent.title} 的模型列表命令没有跑成（{type(exc).__name__}）") from None
        found = listed(done.stdout) if done.returncode == 0 else {}
        if not found:
            raise ValueError(f"{agent.title} 的模型列表命令没有给出模型")
        return found
    where = ctx.state_dir / "tmp" / "acp-probe"
    ensure_private_dir(where)
    deadline = time.monotonic() + PROBE_SECONDS

    def tick():
        if time.monotonic() > deadline:
            raise client.AcpError("等了太久没有回应")

    session = Session(agent, ctx, agent.argv(auto=False), env, where, tick=tick)
    try:
        session.start()
        offers.save(ctx, agent, session.offer)
        found, _ = models_of(session.opened(None))
    except (client.AcpError, OSError) as exc:
        raise ValueError(f"{agent.title} 没有给出模型：{said_of(exc) or type(exc).__name__}") from None
    finally:
        if session.conn is not None:
            session.conn.close()
    if not found:
        raise ValueError(f"{agent.title} 的会话里没有模型列表（给它配 models 或 models_command）")
    return found


# --- one turn -----------------------------------------------------------------------------------------------------


def permission_outcome(options, auto, kind, title, held=False):
    """(the answer to a session/request_permission, whether it refuses): ``auto`` approves with the option that allows once
    (else always); the default permission does for ``SAFE_KINDS`` and refuses the rest; a turn ``held`` to reading only for
    ``HELD_KINDS``, whatever ``auto`` says; with no option to say it, the request is cancelled."""
    def pick(*kinds):
        return next((o["optionId"] for want in kinds for o in options
                     if isinstance(o, dict) and o.get("kind") == want and isinstance(o.get("optionId"), str)), "")
    allow = kind in HELD_KINDS if held else auto or kind in SAFE_KINDS
    chosen = pick("allow_once", "allow_always") if allow else pick("reject_once", "reject_always")
    if chosen:
        return {"outcome": {"outcome": "selected", "optionId": chosen}}, not allow
    return {"outcome": {"outcome": "cancelled"}}, not allow


class Session:
    """One agent process with its connection, what it offered (``offer``) and the session on it."""

    def __init__(self, agent, ctx, argv, env, cwd, on_message=None, tick=None):
        self.agent, self.ctx, self.argv, self.env, self.cwd = agent, ctx, argv, env, cwd
        self.on_message, self.tick = on_message or (lambda row: None), tick
        self.conn = None
        self.caps = {}
        self.offer = offers.Offer()
        self.methods = []

    def call(self, method, params=None):
        return self.conn.wait(self.conn.request(method, params), self.on_message, self.tick)

    def start(self, questions=False):
        """Spawn the agent and ``initialize`` it; ``questions``: declare form questions (backends/acp/offer.py)."""
        self.conn = client.Connection(self.argv, cwd=str(self.cwd), env=self.env, ctx=self.ctx, ignore=self.agent.stderr_ignore)
        result = self.call("initialize", {"protocolVersion": PROTOCOL,
                                          "clientCapabilities": offers.client_capabilities(questions=questions),
                                          "clientInfo": CLIENT})
        if result.get("protocolVersion") != PROTOCOL:
            raise client.AcpError(f"ACP agent 的协议版本是 {result.get('protocolVersion')}，Covey 只接 {PROTOCOL}")
        self.caps = result.get("agentCapabilities") if isinstance(result.get("agentCapabilities"), dict) else {}
        self.offer = offers.Offer.of(result)
        self.methods = [m["id"] for m in result.get("authMethods") or () if isinstance(m, dict) and isinstance(m.get("id"), str)]

    def authed(self, method, params):
        """``method`` answered; an agent that asks for authentication (-32000) gets ``authenticate`` once, then it again."""
        try:
            return self.call(method, params)
        except client.AcpError as exc:
            chosen = self.agent.auth_method or (self.methods[0] if self.methods else "")
            if exc.code != errors.AUTH_REQUIRED or not chosen:
                raise
        self.call("authenticate", {"methodId": chosen})
        return self.call(method, params)

    def ruled(self, method, params):
        """``authed`` with the turn's rules as the session's system prompt (``self.rules``) when the agent offered it; an
        agent that cannot apply it (-32602) is asked again without, and the rules go in the prompt (``rules_in_prompt``)."""
        if self.rules and self.offer.system_prompt and not self.rules_in_prompt:
            try:
                return self.authed(method, {**params, "systemPrompt": {"mode": "append",
                                                                        "content": [{"type": "text", "text": self.rules}]}})
            except client.AcpError as exc:
                if exc.code != errors.INVALID_PARAMS:
                    raise
        self.rules_in_prompt = bool(self.rules)
        return self.authed(method, params)

    def opened(self, pointer, *, rules="", mcp=(), fork=""):
        """The session: a fork of ``fork`` (a pointer of this agent's session, a fork's first turn) when the agent offers
        ``session/fork``; else the agent's own id in ``pointer`` resumed (``session/resume``, no history replayed) or loaded
        when it can; else ``session/new``. ``rules`` go at the system level when the agent offered it, ``mcp`` are the
        session's MCP servers. The answer and, as ``self.note``, what was told of a session that could not be continued."""
        self.note, self.rules, self.rules_in_prompt = "", rules, False
        base = {"cwd": str(self.cwd), "mcpServers": list(mcp)}
        source = session_of(self.agent, fork) if fork and not pointer else ""
        if source and self.offer.fork:
            try:
                result = self.ruled("session/fork", {**base, "sessionId": source})
                if isinstance(result.get("sessionId"), str) and result["sessionId"]:
                    self.session_id = result["sessionId"]
                    return result
                self.note = "分叉没有拿到新会话，已开新会话，原会话的对话没有带过来"
            except client.AcpError as exc:
                if exc.code is None:
                    raise
                self.note = f"分叉失败（{said_of(errors.words_of(exc)) or 'session/fork 被拒绝'}），已开新会话，原会话的对话没有带过来"
        elif source:
            self.note = "这个 ACP agent 不支持分叉会话（没有 session/fork），已开新会话，原会话的对话没有带过来"
        wanted = session_of(self.agent, pointer) if pointer else ""
        way = "session/resume" if self.offer.resume else "session/load" if self.caps.get("loadSession") else ""
        if wanted and way:
            self.loading = way == "session/load"  # The agent replays the conversation as updates first: none of it is this turn's.
            try:
                result = self.ruled(way, {**base, "sessionId": wanted})
                self.session_id = wanted
                return result
            except client.AcpError as exc:
                if exc.code is None:  # No answer: the process ended (run_turn starts it again for a session it lost).
                    raise
                words = errors.words_of(exc)
                if errors.lost(self.agent, exc.code, *errors.parts(exc)):
                    self.note = "ACP agent 说原来的会话已经找不到了，已开新会话，之前的对话没有带过来"
                else:
                    self.note = f"续接失败（{said_of(words) or way + ' 被拒绝'}），已开新会话，之前的对话没有带过来"
            finally:
                self.loading = False
        elif wanted:
            self.note = "这个 ACP agent 不支持续接会话（没有 loadSession 或 session/resume），已开新会话，之前的对话没有带过来"
        elif pointer:
            self.note = "话题原来的会话属于别的 agent，已在这个 agent 上开新会话，之前的对话没有带过来"
        return self.fresh(base)

    def fresh(self, base=None):
        """``session/new``: the answer, its id in ``session_id``."""
        result = self.ruled("session/new", base or {"cwd": str(self.cwd), "mcpServers": []})
        self.session_id = result.get("sessionId") if isinstance(result.get("sessionId"), str) else ""
        if not self.session_id:
            raise client.AcpError("session/new 没有返回 sessionId")
        return result

    loading = False
    session_id = ""
    note = ""
    rules = ""
    rules_in_prompt = False

    def choose_model(self, result, model, effort=""):
        """Have the session on ``model`` (the agent's own id) and optional ``effort`` (``thought_level`` config option):
        ``session/set_model`` or the model config option, then ``session/set_config_option`` for ``thought_level`` when
        needed. Raises ValueError when the session rejects either. Returns whether the agent was asked."""
        available, current = models_of(result)
        changed = False
        latest = result
        if model and available and model != current:
            if model not in available:
                raise ValueError(f"{self.agent.title} 的会话里没有模型 {model}")
            option = model_option(result)
            try:
                if option:
                    updated = self.call("session/set_config_option",
                                        {"sessionId": self.session_id, "configId": option, "value": model})
                else:
                    updated = self.call("session/set_model", {"sessionId": self.session_id, "modelId": model})
                if isinstance(updated, dict) and isinstance(updated.get("configOptions"), list):
                    latest = updated
            except client.AcpError as exc:
                if exc.code is None:
                    raise
                raise ValueError(f"{self.agent.title} 不接受换到模型 {model}：{said_of(exc)}") from None
            changed = True

        cleaned_effort = str(effort or "").strip()
        if cleaned_effort:
            opt_id, levels, current_level = thought_level_of(latest)
            if not opt_id and latest is not result:
                opt_id, levels, current_level = thought_level_of(result)
            if opt_id and levels and cleaned_effort not in levels:
                raise ValueError(f"{self.agent.title} 的会话不支持思考强度 {cleaned_effort}")
            if not opt_id or cleaned_effort != current_level:
                target_id = opt_id or "thought_level"
                try:
                    self.call("session/set_config_option",
                              {"sessionId": self.session_id, "configId": target_id, "value": cleaned_effort})
                except client.AcpError as exc:
                    if exc.code is None:
                        raise
                    raise ValueError(f"{self.agent.title} 不接受思考强度 {cleaned_effort}：{said_of(exc)}") from None
                changed = True
        return changed


def mcp_servers(ctx, offer):
    """The session's MCP servers: the turn's (``options["mcp_config"]``, {"mcpServers": {name: {command, args, env} or
    {type, url, headers}}}) as ACP writes them, for an agent that offered ``mcpCapabilities`` (an http or sse one only
    where it said that transport), never on a 协作 ask (core/tool_limits_map.py bridge_tools) and never plugin MCPs on
    PROXY/READ; [] otherwise."""
    config = plugin_inject.effective_mcp_config(ctx)
    if not offer.mcp or not tool_limits_map.bridge_tools(ctx) or not isinstance(config, dict):
        return []
    servers = []
    for name, row in (config.get("mcpServers") or {}).items():
        if not isinstance(row, dict):
            continue
        kind = row.get("type")
        if kind in ("http", "sse") and isinstance(row.get("url"), str):
            if offer.mcp_http if kind == "http" else offer.mcp_sse:
                servers.append({"type": kind, "name": str(name), "url": row["url"],
                                "headers": [{"name": str(k), "value": str(v)} for k, v in (row.get("headers") or {}).items()]})
        elif isinstance(row.get("command"), str) and row["command"]:
            servers.append({"name": str(name), "command": row["command"], "args": [str(a) for a in row.get("args") or ()],
                            "env": [{"name": str(k), "value": str(v)} for k, v in (row.get("env") or {}).items()]})
    return servers


def prompt_blocks(agent, offer, text, attachments):
    """``session/prompt``'s content: the words, then each image whole (an agent that offered images and does not drop
    them); (blocks, the images left out). An image left out is named by its path in the words already."""
    blocks, skipped = [{"type": "text", "text": text}], 0
    if not attachments or not offer.image or agent.drops_images:
        return blocks, 0
    for item in attachments:
        try:
            blocks += [{"type": "image", "mimeType": mime, "data": data} for mime, data in read_images([item], limit=MAX_IMAGE_BYTES)]
        except (ValueError, OSError, KeyError, TypeError):
            skipped += 1
    return blocks, skipped


class AcpBackend(BackendRuntime):
    def add_cli_args(self, parser):
        parser.add_argument("--acp-timeout", type=int, default=0)
        parser.add_argument("--model", default="")
        parser.add_argument("--reasoning-effort", default="")
        parser.add_argument("--no-skip-permissions", dest="skip_permissions", action="store_false")

    def build_config(self, args):
        # backend_cmd names the Harness only: each agent's command is its own (acp_agents).
        return BackendConfig(args.model, args.reasoning_effort, args.acp_timeout, ["acp"], args.skip_permissions,
                             {"harness_id": "acp"})

    def capabilities(self, ctx):
        """What the turn's agent offered in its last turn lights (backends/acp/offer.py ``lit``); its ``verified`` holds
        alone light ``read_only`` and ``collab``. Automatic retry (rate limit, server fault) and live questions follow
        the Harness defaults even before any offer or configured agent."""
        agent = agent_of(ctx)
        offer = self.offer_of(ctx, agent) if agent is not None else None
        return for_device(offers.lit(agent, offer, live_questions=live_questions()), ctx)

    @staticmethod
    def offer_of(ctx, agent):
        """The offer ``agent`` made in its last turn (backends/acp/offer.py ``saved``), None before any."""
        return offers.saved(ctx, agent)

    @staticmethod
    def agents():
        found = acp_agents.agents()
        if not found:
            raise ValueError(NO_AGENT)
        return found

    def catalog_fingerprint(self, ctx):
        """Stat-only fingerprint of configured ACP agent binaries; changes wake catalog refresh."""
        from covey.core.model_settings import binary_fingerprint
        return tuple(
            (agent.name, binary_fingerprint(agent.command[0]) if agent.command else None)
            for agent in sorted(acp_agents.agents().values(), key=lambda a: a.name)
        )

    def model_catalog(self, ctx):
        rows = {}
        for agent in acp_agents.agents().values():
            models = dict(agent.models) or read_catalog(ctx, agent)[0]
            rows.update(catalog_rows(agent, models))
        return rows

    def refresh_model_catalog(self, ctx):
        from covey.core.model_settings import binary_fingerprint
        found, why = {}, ""
        for agent in self.agents().values():
            if agent.models:
                models = _normalize_catalog_map(dict(agent.models))
            else:
                models, saved = read_catalog(ctx, agent)
                fp = binary_fingerprint(agent.command[0]) if agent.command else None
                same_binary = (fp is None) or (read_catalog_binary(ctx, agent) == fp)
                if not (models and same_binary and time.time() - saved < CATALOG_FRESH):  # A failed probe leaves the older answer in use.
                    try:
                        models = probe(agent, ctx)
                        plain = {mid: row["display_name"] for mid, row in models.items()}
                        write_json(catalog_path(ctx, agent),
                                   {"updated_at": time.time(), "binary": list(fp) if fp else None,
                                    "models": plain, "details": models}, ensure_ascii=False)
                    except (ValueError, OSError) as exc:
                        why = why or str(exc)
            found.update(catalog_rows(agent, models))
        if not found:
            raise ValueError(why or "ACP agent 当前没有可用的模型")
        return found

    def normalize_model_settings(self, ctx, model, effort):
        agent, _ = acp_agents.for_model(model)
        if model and agent is None:
            raise ValueError(f"ACP 里没有 {model} 这个 agent 的模型，请选已配置的")
        catalog = self.model_catalog(ctx)
        if not model:
            if not catalog:
                raise ValueError("ACP 的模型目录还没有读到，稍后再试")
            model = next(iter(catalog))
            agent, _ = acp_agents.for_model(model)
        row = catalog.get(model)
        supported = [
            item["effort"]
            for item in (row.get("supported_reasoning_levels") if isinstance(row, dict) else ()) or ()
            if isinstance(item, dict) and isinstance(item.get("effort"), str) and item["effort"]
        ]
        default_level = str(row.get("default_reasoning_level") or "").strip() if isinstance(row, dict) else ""
        cleaned_effort = str(effort or "").strip()
        if not supported:
            return model, ""
        if not cleaned_effort:
            return model, default_level if default_level in supported else ""
        if cleaned_effort not in supported:
            label = agent.title if agent is not None else "ACP"
            raise ValueError(f"{label} 的模型 {model} 不支持思考强度 {cleaned_effort}（可选：{' / '.join(supported)}）")
        return model, cleaned_effort

    def prompt_runtime_note(self, ctx):
        if auto(ctx):
            return "ACP 权限：全自动：agent 的每个权限请求都批准"
        return "ACP 权限：默认：只批准读取和搜索，写文件、执行命令这类请求都会被拒绝"

    def startup_lines(self, ctx):
        return [f"acp agents={', '.join(acp_agents.agents()) or '(none)'} permission={'auto' if ctx.skip_permissions else 'safe'}"]

    def on_startup(self, ctx):
        self.agents()

    def run(self, request):
        request.check_cancelled()
        ctx = request.context
        agent, model = acp_agents.for_model(ctx.model)
        if agent is None:
            raise ValueError(NO_AGENT if not acp_agents.agents() else f"ACP agent 没有配置给这个模型：{ctx.model}")
        return run_turn(request, agent, model)


def auto(ctx, agent=None) -> bool:
    return agent.auto(ctx.skip_permissions) if agent is not None else bool(ctx.skip_permissions)


def agent_of(ctx):
    """The agent of the turn's model (``ctx.model``), the first configured one for no model (the catalog's first is the
    default, ``normalize_model_settings``); None when no agent is configured or the model is none of theirs."""
    model = str(getattr(ctx, "model", "") or "")
    if model:
        return acp_agents.for_model(model)[0]
    return next(iter(acp_agents.agents().values()), None)


def live_questions() -> bool:
    """Whether the roster keeps an ACP turn open on its questions (core/roster.py ``live_questions``): only then are an
    agent's questions asked live; until then they go through the checkpoint."""
    return ACP_SPEC.name in roster.LIVE_QUESTIONS


def catalog_rows(agent, models):
    """The menu's rows of ``agent``'s models; two with the same name are told apart by the parameters in their ids
    (Cursor's ``grok-4.7[fast=true]``)."""
    normalized = _normalize_catalog_map(models)
    names = [entry["display_name"] for entry in normalized.values()]
    rows = {}
    for model, entry in normalized.items():
        name = entry["display_name"]
        shown = f"{name} {model[model.index('['):]}" if names.count(name) > 1 and "[" in model else name
        rows[agent.prefix + model] = {
            "display_name": shown,
            "supported_reasoning_levels": [dict(level) for level in entry["supported_reasoning_levels"]],
            "default_reasoning_level": entry["default_reasoning_level"],
        }
    return rows


class Turn:
    """What one turn has seen: the stop, the clock and the permission, shared by the handlers the session calls.
    ``held``: the turn is held to reading (a verified agent's READ or CONSULT turn); ``asks``: its questions go to the
    owner live (backends/acp/control.py), else they are refused and go through the checkpoint."""

    def __init__(self, request, agent, session_getter, *, held=False, asks=False):
        self.request, self.agent = request, agent
        self.cancel = request.inputs.cancel_event
        self.auto = auto(request.context, agent) and not held
        self.held, self.asks = held, asks
        self.deadline = deadline(request.context.timeout)
        self.stopping = None  # None, or "cancelled" / "timeout": why session/cancel was sent.
        self.stopped_at = None
        self.adapter = AcpEventAdapter(lambda kind, data: request.emit(kind, data, None), time.time)
        self.session = session_getter
        self.prompting = False
        self.control = None  # The turn's AcpControl once the agent is up.
        self.state = None  # The turn's ReplyState (run_turn).
        self.handed = False  # Its control was handed to the Bridge (a supplement or a live question can go in).

    def message(self, row):
        """A notification or a request of the agent's."""
        method, params = row.get("method"), row.get("params") if isinstance(row.get("params"), dict) else {}
        session = self.session()
        conn = session.conn
        if method == "session/update":
            update = params.get("update")
            if isinstance(update, dict) and not session.loading and params.get("sessionId") == session.session_id:
                self.adapter.accept(update)
        elif method == "session/request_permission" and "id" in row:
            call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
            if self.agent.asks(call) and not self.stopping:
                self.question(row["id"], "permission", params, call)
                return
            if self.stopping:
                answer, refused = {"outcome": {"outcome": "cancelled"}}, True
            else:
                answer, refused = permission_outcome(params.get("options") or [], self.auto, call.get("kind"), call.get("title"),
                                                     held=self.held)
            conn.reply(row["id"], answer)
            if refused and not self.stopping:
                why = "只读限制拒绝了：" if self.held else "默认权限拒绝了："
                self.request.emit("progress_note", {"id": "acp-refused-" + str(call.get("toolCallId") or "")[:40],
                                                    "text": why + str(call.get("title") or call.get("kind") or "一个请求")[:120],
                                                    "received_at": time.time()}, None)
        elif method == "elicitation/create" and "id" in row:
            if params.get("sessionId") not in (None, session.session_id) or self.stopping:
                conn.reply(row["id"], {"action": "cancel"})
            else:
                self.question(row["id"], "form", params, {"toolCallId": params.get("toolCallId")})
        elif method == "$/cancel_request" and self.control is not None:
            self.control.cancelled(params.get("requestId", params.get("id")))
        elif "id" in row:  # fs/*, terminal/*, anything else: this client declared none.
            conn.reply(row["id"], error=(-32601, f"Covey 没有实现 {method}"))

    def question(self, rid, kind, params, call):
        """The agent asks the owner: a live question when the turn ``asks``, else declined with a note (the model writes it
        in the checkpoint instead)."""
        conn = self.session().conn
        try:
            if not self.asks or self.control is None:
                raise ValueError("这一轮不能当场提问")
            if kind == "form":
                questions, fields = form_questions(params)
                extra = {"fields": fields}
            else:
                question, options = permission_question(params)
                questions, extra = [question], {"options": options}
        except ValueError as exc:
            conn.reply(rid, {"action": "decline"} if kind == "form" else {"outcome": {"outcome": "cancelled"}})
            words = str(params.get("message") or call.get("title") or "")[:80]
            self.request.emit("progress_note", {"id": f"acp-question-{rid}", "text": f"agent 的提问没有转给你（{exc}）：{words}",
                                                "received_at": time.time()}, None)
            return
        self.control.ask(rid, kind, questions, extra, call_id=str(call.get("toolCallId") or ""))

    def tick(self):
        """Between rows: a stop or a timeout becomes ``session/cancel``; an agent that does not answer it is stopped."""
        now = time.monotonic()
        session = self.session()
        if self.stopping is None:
            why = "cancelled" if self.cancel.is_set() else "timeout" if expired(self.deadline, now) else None
            if why is None:
                return
            self.stopping, self.stopped_at = why, now
            if self.control is not None:
                self.control.close()
            if self.prompting and session.session_id:
                try:
                    session.conn.notify("session/cancel", {"sessionId": session.session_id})
                    return
                except client.AcpError:
                    pass
            raise JobCancelled("任务已停止")
        if now - self.stopped_at > CANCEL_GRACE:
            raise JobCancelled("任务已停止")


def held_refusal(agent, ctx):
    """Why a limited turn cannot run on ``agent`` ('' when it can): READ (LEAD) and CONSULT only on one whose ``verified``
    names the hold (app/turns/tool_limits.py refuses them before they start; this is the backend's own check)."""
    missing = [hold for hold in HOLDS.get(tool_limits_map.limit(ctx), ()) if not agent.verifies(hold)]
    if missing:
        return f"{agent.title} 没有验证过能守住只读（acp_agents 的 verified 没有 {'、'.join(missing)}），这一轮不能在它上面跑"
    return ""


def run_turn(request, agent, model):
    ctx, pointer = request.context, request.session_id
    state = ReplyState({**ctx.options, "harness_id": "acp", "harness_label": f"{agent.title}（ACP）"}, request.inputs.run_id, request.publish)
    refused = held_refusal(agent, ctx)
    if refused:
        result = state.finish("", pointer, "failed", "read_only_refused", identity=False, cleanup=True,
                              cancel_event=request.inputs.cancel_event, emit=request.emit)
        return turn_outcome.with_said(result, "", refused)
    limit = tool_limits_map.limit(ctx)
    held = limit in HOLDS
    holder = {}
    turn = Turn(request, agent, lambda: holder["session"], held=held, asks=live_questions() and limit != CONSULT)
    turn.state = state
    argv, env = agent.argv(model, turn.auto), agent_env(agent, ctx)
    session = holder["session"] = Session(agent, ctx, argv, env, ctx.workdir, turn.message, turn.tick)
    status, code, text, said, detail = "failed", "root_incomplete", "", "", ""
    stop, usage, identity, sid, limit_said = None, None, False, None, None
    try:
        state.invalidate()
        opened, session = start_session(request, turn, holder, session, pointer)
        sid = session_ref(agent, session.session_id)
        if request.observers.session:
            try:
                request.observers.session(sid)
            except Exception:
                pass
        if session.note:
            request.emit("progress_note", {"id": "acp-session", "text": session.note, "received_at": time.time()}, None)
        session.choose_model(opened, model, effort=ctx.effort)
        result = prompt(request, turn, session, model=model, effort=ctx.effort)
        sid = session_ref(agent, session.session_id)  # A session lost at the prompt went on in a new one.
        stop, usage = result.get("stopReason"), result.get("usage")
        text = turn.adapter.final()
        # A spent quota the agent said as a notice, or as its whole reply of one line (agy's "⚠ Individual quota reached").
        spent, reset = errors.quota(agent, [*turn.adapter.notices, *([text] if "\n" not in text.strip() else [])], time.time())
        if stop == "cancelled" or turn.stopping:
            status, code = turn_outcome.stopped(turn.stopping)
        elif spent:
            status, code, said, limit_said = "failed", "quota_exhausted", spent, reset
        elif stop == "end_turn":
            if ERROR_REPLY.match(text):
                status, code, said = "failed", errors.classify(agent, text), text
            elif not text or len(text.encode("utf-8")) > MAX_REPLY_BYTES:
                status, code = "failed", "output_missing"
            else:
                status, code, identity = "completed", "", True
                state.preserve(sid, ("acp-turn", sid, state.run_id), ("final:" + state.run_id,), text)
        else:  # max_tokens, max_turn_requests, refusal: the agent did not finish.
            status, code, detail = "failed", "root_failed", f"{agent.title} 本轮没有做完（stopReason={stop}）"
    except client.Closed:  # The agent's output ended before the answer: its last stderr words tell why, else it just exited.
        said = session.conn.said() if session.conn else ""
        spent, limit_said = errors.quota(agent, [said], time.time())
        guess = "quota_exhausted" if spent else errors.classify(agent, said, None, said) if said else "root_failed"
        status, code = turn_outcome.CANCELLED if turn.stopping else ("failed", guess if guess != "root_failed" else "process_exit")
    except client.AcpError as exc:
        words = errors.words_of(exc)
        stderr = session.conn.said() if session.conn else ""
        spent, limit_said = errors.quota(agent, [*errors.parts(exc), stderr], time.time())
        status, code = "failed", "quota_exhausted" if spent else errors.classify(agent, words, exc.code, stderr)
        said = str(exc)
    except ValueError as exc:  # A model the session does not offer, or one the agent would not change to.
        status, code, detail = "failed", "model_unavailable", str(exc)
    except Exception as exc:  # A stop or the time limit (raised as before when there is no verified reply), the process failing.
        status, code = turn_outcome.ended(exc, state, status, why=turn.stopping)
    finally:
        now = time.time()
        if turn.control is not None:
            turn.control.close()
        if turn.handed:
            try:
                request.observers.control(None)
            except Exception:
                pass
        turn.adapter.finish(now, status == "completed", usage if status == "completed" else None)
        gone = session.conn.close() if session.conn is not None else True
    result = state.finish(text, sid or pointer, status, code, identity=identity, cleanup=gone, cancel_event=request.inputs.cancel_event,
                          emit=request.emit)
    if result.is_error:
        result = turn_outcome.with_said(result, said_of(said or detail or (session.conn.said() if session.conn else "")), detail)
        if code == "quota_exhausted" and limit_said:
            result = dataclasses.replace(result, limit={**(result.limit or {}), "reset_at": float(limit_said)})
    return result


def start_session(request, turn, holder, session, pointer):
    """(the session's answer, the Session): the agent started and its session opened; an agent that ended on a session it
    says it lost is started once more on a new session, which says so."""
    ctx = request.context
    try:
        return opened_on(request, turn, session, pointer), session
    except client.Closed:
        said = session.conn.said() if session.conn else ""
        if not pointer or turn.stopping or not session.agent.lost(said):
            raise
    session.conn.close()
    again = holder["session"] = Session(session.agent, ctx, session.argv, session.env, session.cwd, turn.message, turn.tick)
    result = opened_on(request, turn, again, None)
    again.note = "ACP agent 说原来的会话已经找不到了，已开新会话，之前的对话没有带过来"
    return result, again


def opened_on(request, turn, session, pointer):
    """Start ``session``'s agent, hand its process and controls over, and open the turn's session on it."""
    ctx = request.context
    session.start(questions=turn.asks)
    offers.save(ctx, session.agent, session.offer)
    try:
        request.observers.process(session.conn.process)
    except Exception:
        pass
    turn.control = AcpControl(session.conn, turn.state, request.emit, steering=session.offer.steering, label=session.agent.title)
    if session.offer.steering or turn.asks:  # Handed over only where it takes something in; None again as the turn ends.
        turn.handed = True
        try:
            request.observers.control(turn.control)
        except Exception:
            pass
    opened = session.opened(pointer, rules=request.instructions, mcp=mcp_servers(ctx, session.offer),
                            fork=str(ctx.options.get("fork_session") or ""))
    turn.control.session_id = session.session_id
    return opened


def prompt(request, turn, session, model="", effort=""):
    """``session/prompt`` of the turn's words (the rules ahead of them when they could not go at the system level) and its
    images; a prompt the agent refuses before any of it ran, saying it lost the session, goes once more in a new session."""
    agent, ctx = session.agent, request.context
    words = f"{request.instructions}\n\n{request.prompt}" if request.instructions and not (
        session.offer.system_prompt and not session.rules_in_prompt) else request.prompt
    blocks, skipped = prompt_blocks(agent, session.offer, words, request.inputs.attachments)
    if skipped:
        request.emit("progress_note", {"id": "acp-images", "text": f"有 {skipped} 张图没能随消息发给 agent（格式或大小不合适），"
                                       "消息里写着它们的路径", "received_at": time.time()}, None)
    for attempt in (1, 2):
        turn.prompting = True
        turn.control.ready = True
        try:
            return session.call("session/prompt", {"sessionId": session.session_id, "prompt": blocks})
        except client.AcpError as exc:
            if (attempt == 2 or exc.code is None or turn.stopping or turn.adapter.seen
                    or not errors.lost(agent, exc.code, *errors.parts(exc))):
                raise
            fresh_opened = session.fresh({"cwd": str(session.cwd), "mcpServers": mcp_servers(ctx, session.offer)})
            turn.control.session_id = session.session_id
            sid = session_ref(agent, session.session_id)
            if request.observers.session:
                request.observers.session(sid)
            if model or effort:
                session.choose_model(fresh_opened, model, effort=effort)
            request.emit("progress_note", {"id": "acp-session-lost", "received_at": time.time(),
                                           "text": "ACP agent 说原来的会话已经找不到了，已开新会话，之前的对话没有带过来"}, None)
        finally:
            turn.prompting = False
            if turn.control is not None:
                turn.control.ready = False
    raise client.AcpError("ACP agent 没有接这一轮")  # Never reached: the second attempt returns or raises.


HARNESS_REGISTRY.register("acp", AcpBackend)
