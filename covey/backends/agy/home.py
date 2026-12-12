"""agy's private home for one turn that takes the Bridge's tools (``options["mcp_config"]``, the butler's), or the bridge
rules at the system level (app/memory/rules_sent.py: ``rules``, written as the home's ``~/.gemini/GEMINI.md``).

agy reads its MCP servers from ``~/.gemini/config/mcp_config.json`` alone (and from its plugins): ``--settings``
refuses ``mcpServers`` and no flag names another file. A turn with tools therefore runs with ``HOME`` a directory of
its own under ``<state>/tmp/agy-home-*`` (owner-only, removed when the turn ends) in which every entry of the real home
is a symbolic link to it, ``.gemini`` and its ``config`` too but for ``config/mcp_config.json``: that one file is this
turn's, the owner's own servers (when the file reads as JSON) with the Bridge's beside them. The login, the
conversations and everything else agy or a command writes go through the links to where they always are; only a new
file at the top of the home (or of those two directories) stays in the private one and goes with it.

The directory has the same name at each turn of a topic (``home_name``): agy writes the HOME it runs in into the start
of its prompt (the App Data Directory and every skill's path), so a name of its own each turn made the prompt differ from
the previous turn's there and the model's cache served none of the conversation after it (T776: the butler's and the
leads' first request of a turn read nothing from the cache, at any interval; an idle compaction neither). A turn finds
it under a lock (``<name>.lock`` beside it); when another turn of the topic holds it (an idle compaction being stopped),
the turn takes a name of its own as before.

Each Bridge server waits for its tools longer than core/butler_requests.py waits for an answer (``TOOL_SECONDS``),
and lists the tools a turn works with eagerly (``tools.<name>.eager``): agy gives the model those as tools of their own,
and names the others in its prompt, in a file the model must read before it calls one, the way Claude Code's tool
search did, under which a Bridge tool was once called with no arguments. The tools are what the server answers to
``tools/list`` before the turn (``listed_tools``); when it says nothing in time, the ones it listed last with the same
command and environment are eager (``known_tools``, kept under the state directory), or, none kept, they are still
there, only not eager.

Not all of them, though: agy fits a turn's skills and MCP tools in one budget and, over it, drops the largest whole,
from the declarations and from the list in its prompt alike, without a word (1.5.16: 62 skills and the butler's 21
tools, and topic_start, 5.4 KB, was gone; the butler forked a finished topic for each new matter instead, T750). Eager
are therefore the tools a turn works with, those that hand work to topics first and core/butler_tool_specs.py
SECONDARY last (``eager_names``), until they would take more than ``EAGER_BYTES`` (``COVEY_AGY_EAGER_BYTES``); agy names
the rest, which costs it a line each.
``Homes.check`` (backends/agy/trajectory.py ``left_out``) says after the turn when agy dropped some all the same.

The rules written here are the turn's bridge rules whole, the home block's included: with COVEY_DEVICES on, its line on
using another device (app/turns/home_turn.py ``DEVICE_RULE``, ``covey device`` from agy's ``run_command``) is in the private
home's ``GEMINI.md`` as in every other Harness's rules; an external topic's has none.

The butler's tool budget (``budget``, app/prompts.py ``tool_budget``): the private home's ``config/hooks.json`` is the
owner's own hooks (when the file reads as a JSON object; else the budget is left out of the turn, never the owner's hooks)
and a PreToolUse hook of its own, backends/agy/budget_hook.py run by this Python with the home's ``STATE_FILE``; the count
starts again with each home, so with each turn.

The rules: agy puts ``~/.gemini/GEMINI.md`` and ``~/.gemini/config/GEMINI.md`` into its system instruction (its
``<user_rules>``), read again at every turn, after a ``/compact`` too (agy 1.5.18, measured 11-28 against a local fake
model service). The private home's ``GEMINI.md`` is the owner's own (when there is one) and the rules after it; past
``RULES_BYTES`` (agy cuts a rules file there, by lines) the rest goes to ``config/GEMINI.md``, after the owner's own.

A topic's conversations are its own (T1167). agy keeps them in ``~/.gemini/antigravity-cli/conversations/<id>.db``, and
an agy that runs through an LLM gateway (``AGY_LLM_GATEWAY_URL``; 1.5.20 and 1.5.21) goes on, as it starts, with each
conversation there it takes for one a server restart cut short ("Resuming N conversation(s) interrupted by server
restart"): one another agy process is running at that moment is such a conversation too. With every turn's
``antigravity-cli`` a link to the one directory, a turn that started took over the conversations of the turns running
beside it: it answered for them with its own tools and limits (a lead's read-only rules refused a topic's commands, a
topic had no Bridge tools for a lead's conversation, one lead's tools answered for another project's), and the process
the Bridge waited on never printed its result (a turn stayed 运行中 for 14 hours). Measured on one machine, 11-27 to
12-02: 328 of 453 gateway processes took some over, none of 2711 signed in to Google; again against a local fake
gateway, and none with a directory each. So a turn with a topic (``key``) runs with the topic's own
``antigravity-cli``: its private home's is a link to the topic's directory under ``~/.gemini/STORES`` (``store``: on the
real home's disk, where the conversations always were, and the same at each of its turns, as ``home_name``). There
``OWN`` is the topic's (its conversations, ``presence/``, and the summaries agy lists them from: made again each turn,
they cost each start 4 to 30 seconds of agy's reconciling, measured with the fake gateway), and every other entry of its
HOME's ``antigravity-cli`` (the login, the logs, ``brain/``, the caches) is a link to it, made again at each turn
(``sync``) where agy left something else. A conversation the topic resumes that is still in the shared directory (one
from before) is moved into the topic's first (``adopt``). A turn without a topic keeps the whole directory as before.

Which home each agy process of a turn runs in is ``Homes`` (a 协作 ask's a scratch home with consult_hook.py, every
other turn on this machine this private one), and what a turn held to reading may do is its ``--settings``
(``settings_args``, READ_ONLY_SETTINGS).
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

from covey.backends.agy import budget_hook, consult_hook  # Standard library only, run as scripts: only their names here.
from covey.backends.agy.trajectory import check_listed
from covey.core import agy_tools, device_tools, exec_targets, plugin_inject
from covey.core import env as cenv
from covey.core import home as covey_home
from covey.core.agy_home import ScratchHome
from covey.core.butler import JOB_ENV, MCP_SERVER
from covey.core.butler_tool_specs import HANDING, SECONDARY
from covey.core.file_lock import open_lock, runtime_path
from covey.core.harness import EXTERNAL
from covey.core.tool_limits_map import CONSULT, DEVICE_TOOLS, LEAD, limit as tool_limit, reading
from covey.core.private_home import TempHome, link_entries, write_private
from covey.core.process import device_of
from covey.core.state import atomic_write_bytes
from covey.core.text import cut

TOOL_SECONDS = 150  # Above core/butler_requests.py's 120 seconds.
LIST_SECONDS = 10  # How long the server may take to list its tools before the turn.
# Each server's tools as it last listed them (``known_tools``), one file a server's command and environment, under the
# state directory; past KEPT_LISTS files the oldest go. A new release is a new command (the release's path), a new list.
KEPT_DIR, KEPT_LISTS = "agy-tool-lists", 200
# What differs each turn in a server's environment and not in what it lists: the Bridge's job key.
TURN_KEYS = frozenset(cenv.spellings(JOB_ENV))
GEMINI, CONFIG, MCP_FILE, RULES_FILE, HOOKS_FILE, CONFIG_FILE = ".gemini", "config", "mcp_config.json", "GEMINI.md", "hooks.json", "config.json"
BUDGET_HOOK = Path(__file__).with_name("budget_hook.py")
BUDGET_STATE, BUDGET_COUNT = budget_hook.STATE_FILE, "covey-tool-budget.count"  # The hook's state; its count.
BUDGET_NAME = budget_hook.HOOK_NAME  # The hook's name in hooks.json.
CONSULT_HOOK = Path(__file__).with_name("consult_hook.py")
CONSULT_NAME = consult_hook.HOOK_NAME
# agy's own state (its conversations) under ~/.gemini: made in the real home when it is not there yet, so a first turn's
# conversation goes through the link to where the next turn finds it, not into the private home that goes with the turn.
STATE_DIR = "antigravity-cli"
# Of STATE_DIR, what a topic keeps for itself (the module's docstring), never a link: its conversations, which processes
# have them open, the summaries agy lists them from.
OWN_DIRS = ("conversations", "presence")
OWN = (*OWN_DIRS, "conversation_summaries.db", "conversation_summaries.db-wal", "conversation_summaries.db-shm",
       "conversation_summaries.db-journal", "jetbox_summaries_proto.pb")
STORES = "covey-agy-topics"  # Under the real ~/.gemini: a topic's antigravity-cli each (``store``).
# Beside a conversation's database: what SQLite keeps with it (moved first, so a database is never without its journal).
DB_PARTS = ("-wal", "-shm", "")
RULES_BYTES = 23000  # Of one rules file: agy 1.5.18 cuts one at 24000 bytes, by lines.
PROTOCOL = "2025-06-18"
# What a server's eager tools may take (``tool_size``). Measured against agy's combined skills + MCP tools budget:
# 59.2 KB passed without trimming while 60.2 KB dropped the largest tool whole. Dynamic eager room subtracts the
# isolated HOME's actual mounted skill description bytes plus a safety margin so excess tools demote to lazy instead.
EAGER_BYTES = 15000
AGY_BUDGET_BYTES = 59000
BUDGET_MARGIN_BYTES = 4000
SKILL_HEADER_BYTES = 400
SKILL_FRONTMATTER_READ_BYTES = 16384
PLUGIN_EAGER_BYTES = plugin_inject.PLUGIN_EAGER_BYTES
AGENTS_DIR = ".agents"
SKILLS_SUBDIR = "skills"
_SKILL_FIELD_RE = re.compile(r"^(name|description|disable-model-invocation)\s*:\s*(.*)$")


class Unlisted(Exception):
    """A server that did not list its tools before the turn; its words say why (how long it took, its exit code and
    first line of stderr)."""


def listed_tools(server, env, timeout=LIST_SECONDS) -> list:
    """The tools ({name, description, inputSchema}) a stdio MCP server ``server`` ({command, args, env}) lists, started
    with ``env`` and its own env on top; Unlisted when it does not answer in ``timeout``, does not start, or ends
    without answering ``tools/list``. Its stdin is closed after the three messages, so it ends."""
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "covey", "version": "1"}}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}]
    started = time.monotonic()
    try:
        done = subprocess.run([server["command"], *(server.get("args") or ())],
                              input="".join(json.dumps(line) + "\n" for line in lines),
                              env={**env, **(server.get("env") or {})}, capture_output=True, text=True,
                              timeout=timeout, start_new_session=True, check=False)
    except subprocess.TimeoutExpired as exc:
        raise Unlisted(f"no answer in {timeout} s") from exc
    except (OSError, subprocess.SubprocessError, KeyError, TypeError) as exc:
        raise Unlisted(f"not started after {time.monotonic() - started:.1f} s: {type(exc).__name__}: {exc}") from exc
    for row in done.stdout.splitlines():
        try:
            answer = json.loads(row)
        except ValueError:
            continue
        if isinstance(answer, dict) and answer.get("id") == 2:
            tools = (answer.get("result") or {}).get("tools") or []
            return [tool for tool in tools if isinstance(tool, dict) and isinstance(tool.get("name"), str)]
    first = next((line.strip() for line in str(done.stderr or "").splitlines() if line.strip()), "")
    raise Unlisted(f"ended after {time.monotonic() - started:.1f} s, exit code {done.returncode}, no tools/list answer"
                   + (f"; stderr: {cut(first, 200)}" if first else ""))


def kept_path(cache, name, server) -> Path:
    """Where ``cache`` keeps the tools ``server`` (named ``name``) listed: one file its name, command, arguments (a
    release's path among them, so its version) and environment, the job's key left out (TURN_KEYS), hashed."""
    env = {key: str(value) for key, value in (server.get("env") or {}).items() if key not in TURN_KEYS}
    words = json.dumps([name, str(server.get("command")), [str(arg) for arg in server.get("args") or ()], env],
                       sort_keys=True, ensure_ascii=False)
    return Path(cache) / f"{hashlib.sha256(words.encode()).hexdigest()}.json"


def keep_tools(path: Path, name, tools) -> None:
    """``tools`` as the ones ``name`` listed last, at ``path`` (``kept_path``), written only when they changed; past
    KEPT_LISTS files the oldest are removed. A cache that cannot be written is said and left as it is."""
    data = json.dumps({"server": name, "tools": tools}, ensure_ascii=False, sort_keys=True).encode()
    try:
        if path.is_file() and path.read_bytes() == data:
            return
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write_bytes(path, data, notify=False)
        kept = sorted(path.parent.glob("*.json"), key=lambda found: found.stat().st_mtime)
        for old in kept[:max(0, len(kept) - KEPT_LISTS)]:
            old.unlink(missing_ok=True)
    except OSError as exc:
        logging.getLogger(__name__).warning("agy MCP server %s: its tool list not kept at %s: %s", name, path, exc)


def kept_tools(path: Path, name) -> list | None:
    """The tools ``name`` listed last as ``keep_tools`` wrote them at ``path``; None when there are none to read."""
    try:
        tools = json.loads(path.read_text(encoding="utf-8")).get("tools")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError) as exc:
        logging.getLogger(__name__).warning("agy MCP server %s: its kept tool list at %s unread: %s", name, path, exc)
        return None
    if not isinstance(tools, list):
        return None
    return [tool for tool in tools if isinstance(tool, dict) and isinstance(tool.get("name"), str)]


def known_tools(name, server, env, cache) -> list:
    """The tools ``server`` lists before the turn (``listed_tools``), kept under ``cache`` (a directory; None keeps
    none). One that does not list them in time has those it listed last (``kept_path``), and a warning says why and what
    it has: with none its tools would all be lazy this turn, and a model that calls one by its name gets "unknown tool"
    (2026-12-12: all 23 of the Bridge's, a lead's turn went round through call_mcp_tool)."""
    try:
        tools = listed_tools(server, env)
    except Unlisted as exc:
        kept = kept_tools(kept_path(cache, name, server), name) if cache is not None else None
        logging.getLogger(__name__).warning(
            "agy MCP server %s listed no tools before the turn (%s); %s", name, exc,
            f"its {len(kept)} tools as it listed them last" if kept else "none kept: its tools are all lazy this turn")
        return kept or []
    if cache is not None:
        keep_tools(kept_path(cache, name, server), name, tools)
    return tools


def tool_size(tool) -> int:
    """About what ``tool`` takes of agy's budget: its description and input schema (compact JSON), in UTF-8 bytes."""
    schema = json.dumps(tool.get("inputSchema") or {}, ensure_ascii=False, separators=(",", ":"))
    return len(str(tool.get("description") or "").encode()) + len(schema.encode())


def eager_names(tools, room) -> list:
    """The names of ``tools`` agy is to load up front: those that hand work to topics (HANDING), then the others but
    SECONDARY, then SECONDARY, each in the server's order; one that would take the eager ones past ``room`` bytes
    (``tool_size``) is left out (it takes none of the room) and the smaller ones after it still go in."""
    names, used = [], 0
    for tool in sorted(tools, key=lambda tool: (tool["name"] in SECONDARY, tool["name"] not in HANDING)):  # Stable.
        size = tool_size(tool)
        if used + size > room:
            continue
        used += size
        names.append(tool["name"])
    return names


def eager_room(env) -> int:
    """Static upper bound in bytes for eager MCP tools."""
    return EAGER_BYTES


def available_eager_bytes(skill_bytes: int) -> int:
    """Dynamic byte budget left for eager MCP tools after subtracting mounted skill descriptions and safety margin."""
    return max(0, AGY_BUDGET_BYTES - BUDGET_MARGIN_BYTES - max(0, int(skill_bytes)))


def _parse_skill_frontmatter(skill_md: Path) -> tuple[str, str, bool]:
    """Read (name, description, model_invocation_disabled) from a SKILL.md YAML frontmatter header."""
    fallback = skill_md.parent.name
    try:
        with open(skill_md, "rb") as handle:
            text = handle.read(SKILL_FRONTMATTER_READ_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return fallback, "", False
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return fallback, "", False
    end = next((idx for idx in range(1, len(lines)) if lines[idx].strip() == "---"), -1)
    if end < 0:
        return fallback, "", False
    fm = lines[1:end]
    name, desc_parts, disabled, idx = fallback, [], False, 0
    while idx < len(fm):
        match = _SKILL_FIELD_RE.match(fm[idx])
        if match:
            key, val = match.group(1), match.group(2).strip()
            if key == "name" and val:
                name = val.strip("\"'")
            elif key == "disable-model-invocation" and val.lower() == "true":
                disabled = True
            elif key == "description":
                if val in (">", "|", ">-", "|-"):
                    idx += 1
                    block = []
                    while idx < len(fm) and (fm[idx].startswith((" ", "\t")) or not fm[idx].strip()):
                        block.append(fm[idx].strip())
                        idx += 1
                    desc_parts.append(" ".join(part for part in block if part))
                    continue
                if val:
                    desc_parts.append(val.strip("\"'"))
        idx += 1
    return name, " ".join(desc_parts), disabled


def home_skill_bytes(home: Path, workdir: Path | None = None) -> int:
    """Estimate the UTF-8 byte footprint of all skill descriptions agy will mount from ``home`` (and ``workdir``)."""
    roots = [
        Path(home) / GEMINI / STATE_DIR / "builtin" / SKILLS_SUBDIR,
        Path(home) / GEMINI / SKILLS_SUBDIR,
        Path(home) / GEMINI / CONFIG / SKILLS_SUBDIR,
        Path(home) / AGENTS_DIR / SKILLS_SUBDIR,
    ]
    if workdir is not None:
        wd = Path(workdir)
        roots.extend([
            wd / GEMINI / SKILLS_SUBDIR,
            wd / AGENTS_DIR / SKILLS_SUBDIR,
        ])
    seen: dict[str, int] = {}
    for root in roots:
        if not root.is_dir():
            continue
        try:
            entries = sorted(os.scandir(root), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            skill_md = Path(entry.path) / "SKILL.md"
            if not skill_md.is_file():
                continue
            name, desc, disabled = _parse_skill_frontmatter(skill_md)
            if disabled or name in seen:
                continue
            seen[name] = len(f"- {name} ({skill_md}): {desc}\n".encode("utf-8"))
    return (SKILL_HEADER_BYTES + sum(seen.values())) if seen else 0


def is_coordinator_turn(role_scope: str = "", config: dict | None = None, limit: str = "") -> bool:
    """Whether an agy turn is a coordinator role (butler or project lead) rather than a worker topic."""
    if role_scope in plugin_inject.COORDINATOR_SCOPES or limit == LEAD:
        return True
    servers = (config or {}).get("mcpServers") if isinstance(config, dict) else None
    return isinstance(servers, dict) and MCP_SERVER in servers


def agy_servers(config, env=None, plugin_meta=None, role_scope="", *, skill_bytes: int = 0,
                timeouts: dict[str, int] | None = None, cache: Path | None = None) -> tuple[dict, dict]:
    """``config`` (an --mcp-config: {"mcpServers": {name: {command, args, env}}}) as agy's mcp_config.json entries, and
    the names of the tools each server listed ({name: [tool]}; ``known_tools``, kept under ``cache``). Core servers
    (``bridge``, ``bridge_workspace``) always come first and share the dynamic eager budget
    (``min(EAGER_BYTES, available_eager_bytes(skill_bytes))``). Plugin MCP servers (those named in ``plugin_meta``) come
    strictly after core: on butler/lead turns they are forced lazy-only (0 eager bytes); on ordinary topic turns only
    servers with ``eager_hint == "eager"`` share ``min(PLUGIN_EAGER_BYTES, remaining_room)`` so excess tools demote to
    lazy instead of triggering agy truncation."""
    env = {} if env is None else env
    raw_servers = (config or {}).get("mcpServers") or {}
    meta = plugin_meta if isinstance(plugin_meta, dict) else {}
    ordered = plugin_inject.ordered_mcp_servers(raw_servers, meta)
    core_role = is_coordinator_turn(role_scope, {"mcpServers": ordered})
    servers, listed = {}, {}
    static_core = eager_room(env)
    static_plugin = min(PLUGIN_EAGER_BYTES, static_core)
    dynamic_cap = available_eager_bytes(skill_bytes)
    core_room = min(static_core, dynamic_cap)
    plugin_room = min(PLUGIN_EAGER_BYTES, core_room)
    for name, server in ordered.items():
        tools = known_tools(name, server, env, cache)
        listed[name] = [tool["name"] for tool in tools]
        is_plugin = name in meta
        if is_plugin:
            total_size = sum(tool_size(tool) for tool in tools)
            if total_size > plugin_inject.PLUGIN_TOOLS_WARN_BYTES:
                logging.getLogger(__name__).warning(
                    "plugin MCP server %s tools/list description size is %d B (> %d B)",
                    name, total_size, plugin_inject.PLUGIN_TOOLS_WARN_BYTES,
                )
            info = meta[name] if isinstance(meta[name], dict) else {}
            if core_role or info.get("eager_hint") != "eager":
                names = []
            else:
                names = eager_names(tools, plugin_room)
                if skill_bytes > 0 and plugin_room < static_plugin:
                    static_names = eager_names(tools, static_plugin)
                    if len(names) < len(static_names):
                        logging.getLogger(__name__).info(
                            "agy dynamic eager budget: skills=%d B, available=%d B, server=%s eager=%d/%d (demoted %d to lazy)",
                            skill_bytes, dynamic_cap, name, len(names), len(tools), len(static_names) - len(names),
                        )
                    static_plugin -= sum(tool_size(tool) for tool in tools if tool["name"] in static_names)
                plugin_room -= sum(tool_size(tool) for tool in tools if tool["name"] in names)
            timeout = int(info.get("timeout_seconds") or TOOL_SECONDS)
        else:
            names = eager_names(tools, core_room)
            if skill_bytes > 0 and core_room < static_core:
                static_names = eager_names(tools, static_core)
                if len(names) < len(static_names):
                    logging.getLogger(__name__).info(
                        "agy dynamic eager budget: skills=%d B, available=%d B, server=%s eager=%d/%d (demoted %d to lazy)",
                        skill_bytes, dynamic_cap, name, len(names), len(tools), len(static_names) - len(names),
                    )
                static_core -= sum(tool_size(tool) for tool in tools if tool["name"] in static_names)
                static_plugin = min(static_plugin, static_core)
            used = sum(tool_size(tool) for tool in tools if tool["name"] in names)
            core_room -= used
            plugin_room = min(plugin_room, core_room)
            timeout = TOOL_SECONDS
        override = (timeouts or {}).get(name)
        if not isinstance(override, bool) and isinstance(override, (int, float)) and override > 0:
            timeout = int(override)
        eager = {tool: {"eager": True} for tool in names}
        servers[name] = {"command": server["command"], "args": list(server.get("args") or ()),
                         "env": dict(server.get("env") or {}), "timeoutSeconds": timeout,
                         **({"tools": eager} if eager else {})}
    return servers, listed


def rules_parts(rules: str) -> tuple[str, str]:
    """``rules`` as (what fits ``RULES_BYTES`` in ``GEMINI.md``, the rest for ``config/GEMINI.md``), cut between lines."""
    head, size = [], 0
    lines = str(rules or "").splitlines(keepends=True)
    for index, line in enumerate(lines):
        size += len(line.encode("utf-8"))
        if size > RULES_BYTES and head:
            return "".join(head), "".join(lines[index:])
        head.append(line)
    return "".join(head), ""


def owners_rules(path: Path) -> str:
    """The owner's own rules file at ``path`` (followed through its link), '' when there is none or it cannot be read."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def write_consult_hooks(home: Path) -> None:
    """A 协作 ask's scratch home (core/agy_home.py ScratchHome, no hook of the owner's): ``config/hooks.json`` with
    consult_hook.py as its one PreToolUse hook, the allow list of reading tools. Raises OSError when it cannot be written:
    the turn must not run without it."""
    config = Path(home) / GEMINI / CONFIG
    config.mkdir(parents=True, mode=0o700, exist_ok=True)
    command = " ".join(shlex.quote(str(part)) for part in (sys.executable, "-I", "-B", CONSULT_HOOK))
    data = {CONSULT_NAME: {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "timeout": 10, "command": command}]}]}}
    write_private(config / HOOKS_FILE, json.dumps(data, ensure_ascii=False, indent=2))


def write_scratch_rules(home: Path, rules: str) -> None:
    """Write a council guest turn's rules into its clean ScratchHome (``.gemini/GEMINI.md`` and ``.gemini/config/GEMINI.md``
    when split across ``RULES_BYTES``), without inheriting any of the owner's MCP servers, plugins, hooks or global rules."""
    first, rest = rules_parts(rules)
    if first:
        gemini = Path(home) / GEMINI
        gemini.mkdir(parents=True, mode=0o700, exist_ok=True)
        write_private(gemini / RULES_FILE, first.rstrip("\n") + "\n")
    if rest:
        config = Path(home) / GEMINI / CONFIG
        config.mkdir(parents=True, mode=0o700, exist_ok=True)
        write_private(config / RULES_FILE, rest.rstrip("\n") + "\n")


def home_name(key, home) -> str:
    """The private home's name for ``key`` (a topic) over the real ``home``: the same at each of its turns."""
    return "agy-home-" + hashlib.sha256(f"{key}\0{home}".encode()).hexdigest()[:16]


def store(key, home) -> Path:
    """``key``'s (a topic's) antigravity-cli over the real ``home``: ``OWN`` in it, links for the rest."""
    return Path(home) / GEMINI / STORES / home_name(key, home)


def private_dirs(path: Path, top: Path) -> None:
    """``path`` made, owner-only, and each missing directory above it up to ``top``."""
    missing = []
    while not path.is_dir() and path != top and path.parent != path:
        missing.append(path)
        path = path.parent
    for each in reversed(missing):
        try:
            each.mkdir(mode=0o700)
        except FileExistsError:
            pass


def adopt(conversation, own: Path, shared) -> bool:
    """Move ``conversation`` (an ID) into ``own`` (a topic's conversations) from the first of ``shared`` (directories)
    that has its database, when ``own`` does not yet: its database and what SQLite keeps beside it (``DB_PARTS``, the
    database last), each one ``own`` lacks. Whether it moved one."""
    if not isinstance(conversation, str) or not conversation or "/" in conversation or conversation.startswith("."):
        return False
    if (own / f"{conversation}.db").exists():
        return False
    for source in dict.fromkeys(Path(path) for path in shared):
        if not (source / f"{conversation}.db").is_file():
            continue
        for part in DB_PARTS:
            name = f"{conversation}.db{part}"
            if os.path.lexists(source / name) and not os.path.lexists(own / name):
                shutil.move(str(source / name), str(own / name))
        return True
    return False


class PrivateHome(TempHome):
    """``with PrivateHome(state_dir, home, config, env, key, rules) as path``: the turn's HOME, removed on the way out
    (core/private_home.py; the topic's store and its conversations are agy's own: ``topic_store``, ``sync``, ``adopt``).
    ``home`` is the real one, ``config`` the turn's --mcp-config (None: the owner's MCP servers as they are), ``env`` the
    turn's environment (the servers start with it), ``key`` the topic whose turns share the name (``home_name``; "": a
    name of its own), ``rules`` the bridge rules for its GEMINI.md ('' none).
    ``note``: why the owner's own servers are not there, "" when they are (or there are none). ``listed``: the tools
    each of ``config``'s servers listed, {server: [name]}. ``conversation``: the one the turn resumes ('' a new one),
    moved into the topic's store when it is not there yet (``adopt``). ``stored``: the topic's store the turn's
    conversations are in, None when they are in the shared directory (no topic, or a store that could not be made)."""

    PREFIX = "agy-home-"

    def __init__(self, state_dir, home, config, env, key="", rules="", budget=None, *, name_home=None, conversation="",
                 plugin_meta=None, role_scope="", plugin_skills=(), strip_skills: bool | None = None, workdir=None,
                 hooks=None, isolated_mcp: bool = False, extra_files=None, server_timeouts=None):
        super().__init__(Path(state_dir) / "tmp")
        self.state_dir, self.home, self.config, self.env = Path(state_dir), Path(home), config, env
        self.name_home = Path(name_home) if name_home else self.home
        self.key = str(key or "")
        self.rules = str(rules or "")  # The bridge rules, at the system level (the module's docstring); '' none.
        # The butler's tool budget ({"calls", "text"}, app/prompts.py tool_budget); None: no hook of its own.
        self.budget = budget if isinstance(budget, dict) and type(budget.get("calls")) is int and budget["calls"] > 0 else None
        self.conversation = str(conversation or "")
        self.plugin_meta = dict(plugin_meta) if isinstance(plugin_meta, dict) else {}
        self.role_scope = str(role_scope or "")
        self.strip_skills = (
            is_coordinator_turn(self.role_scope, self.config) if strip_skills is None else bool(strip_skills)
        )
        self.plugin_skills = () if self.strip_skills else tuple(plugin_skills or ())
        self.workdir = Path(workdir) if workdir else None
        self.hooks = hooks
        self.isolated_mcp = bool(isolated_mcp)
        self.extra_files = extra_files
        self.server_timeouts = dict(server_timeouts) if isinstance(server_timeouts, dict) else None
        self.lock = None  # The descriptor that holds the topic's name while the turn runs.
        self.stored = None
        self.note = ""
        self.listed = {}
        self.skill_bytes = 0

    def claim(self):
        """The topic's home, made empty, with its lock held; None without a key or when another turn holds it."""
        if not self.key:
            return None
        tmp, name = self.parent, home_name(self.key, self.name_home)
        try:
            lock = open_lock(tmp / f"{name}.lock")
        except (OSError, ValueError):
            return None
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = tmp / name
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)  # What a turn that was killed left; links are removed, never followed.
            os.mkdir(path, 0o700)
        except OSError:
            os.close(lock)
            return None
        self.lock = lock
        return path

    def fill(self, path: Path) -> Path:
        real = self.home / GEMINI
        try:
            (real / STATE_DIR).mkdir(parents=True, mode=0o700, exist_ok=True)
        except OSError:
            pass  # A home that cannot take it: agy makes it where it can, as before.
        first, rest = rules_parts(self.rules)
        hooks = self.owner_hooks(real / CONFIG / HOOKS_FILE) if self.budget else None
        skip_top = (GEMINI, AGENTS_DIR) if (self.strip_skills or self.plugin_skills) else GEMINI
        link_entries(self.home, path, skip_top)
        if self.strip_skills:
            real_agents = self.home / AGENTS_DIR
            if real_agents.is_dir():
                priv_agents = path / AGENTS_DIR
                priv_agents.mkdir(parents=True, mode=0o700)
                link_entries(real_agents, priv_agents, SKILLS_SUBDIR)
        elif self.plugin_skills:
            self._fill_plugin_skills(path)
        (path / GEMINI / CONFIG).mkdir(parents=True, mode=0o700)
        self.stored = self.topic_store()
        link_entries(real, path / GEMINI, (CONFIG, *((SKILLS_SUBDIR,) if self.strip_skills else ()),
                                           *((RULES_FILE,) if first else ()),
                                           *((STATE_DIR,) if self.stored else ())))
        if self.stored:
            self.sync(real / STATE_DIR)
            os.symlink(self.stored, path / GEMINI / STATE_DIR)
        gateway_env = bool(str((self.env or {}).get("AGY_LLM_GATEWAY_URL") or "").strip())
        cfg_dir = path / GEMINI / CONFIG
        extras = self.extra_files(path, cfg_dir) if callable(self.extra_files) else (self.extra_files or {})
        link_entries(real / CONFIG, cfg_dir,
                     (*((SKILLS_SUBDIR,) if self.strip_skills else ()),
                      *((MCP_FILE,) if (self.config or self.isolated_mcp) else ()),
                      *((RULES_FILE,) if rest else ()),
                      *((HOOKS_FILE,) if (hooks is not None or self.hooks) else ()),
                      *(("plugins",) if self.isolated_mcp else ()),
                      *((CONFIG_FILE,) if gateway_env else ()),
                      *tuple(extras.keys())))
        for fname, content in extras.items():
            write_private(cfg_dir / fname, content)
        if self.hooks:
            resolved_hooks = self.hooks(path, cfg_dir) if callable(self.hooks) else self.hooks
            write_private(cfg_dir / HOOKS_FILE, json.dumps(resolved_hooks, ensure_ascii=False, indent=2))
        elif hooks is not None:
            self.write_budget(hooks)
        resolved_config = self.config(path, cfg_dir) if callable(self.config) else self.config
        if resolved_config or self.isolated_mcp:
            self.skill_bytes = home_skill_bytes(path, workdir=self.workdir)
            own = {} if self.isolated_mcp else self.owner_servers(real / CONFIG / MCP_FILE)
            servers, self.listed = agy_servers(resolved_config, self.env, plugin_meta=self.plugin_meta,
                                               role_scope=self.role_scope, skill_bytes=self.skill_bytes,
                                               timeouts=self.server_timeouts, cache=self.state_dir / KEPT_DIR)
            data = {"mcpServers": {**own, **servers}}
            write_private(cfg_dir / MCP_FILE, json.dumps(data, ensure_ascii=False, indent=2))
        if first:
            write_private(path / GEMINI / RULES_FILE,
                          "\n\n".join(part for part in (owners_rules(real / RULES_FILE), first) if part))
        if rest:
            write_private(path / GEMINI / CONFIG / RULES_FILE,
                          "\n\n".join(part for part in (owners_rules(real / CONFIG / RULES_FILE), rest) if part))
        return path

    def _fill_plugin_skills(self, path: Path) -> None:
        """Merge active plugin skill symlinks into ``<private_home>/.agents/skills/`` without touching real home."""
        real_agents = self.home / AGENTS_DIR
        priv_agents = path / AGENTS_DIR
        priv_skills = priv_agents / SKILLS_SUBDIR
        priv_skills.mkdir(parents=True, mode=0o700)
        link_entries(real_agents, priv_agents, SKILLS_SUBDIR)
        link_entries(real_agents / SKILLS_SUBDIR, priv_skills)
        for link_name, target in self.plugin_skills:
            dest = priv_skills / link_name
            if not os.path.lexists(dest):
                os.symlink(target, dest)

    def topic_store(self):
        """The topic's store (``store``, ``OWN_DIRS`` made in it, the turn's ``conversation`` moved in when it was still
        in the shared directory); None without a topic, or when it cannot be made: the turn shares agy's directory as
        before, ``note`` says why."""
        if not self.key:
            return None
        path = store(self.key, self.name_home)
        try:
            for name in OWN_DIRS:
                private_dirs(path / name, self.name_home)
        except OSError as exc:
            self.note = f"the topic's own agy conversations could not be made ({type(exc).__name__}): this turn shares agy's"
            return None
        shared = [home / GEMINI / STATE_DIR / OWN_DIRS[0] for home in (self.home, self.name_home)]
        try:
            adopt(self.conversation, path / OWN_DIRS[0], shared)
        except OSError as exc:  # Left where it was: agy says it does not find the conversation, nothing is lost.
            self.note = f"conversation {self.conversation} not moved to the topic's own ({type(exc).__name__})"
        return path

    def sync(self, source: Path) -> None:
        """The topic's store as agy's ``antigravity-cli`` for this turn: each entry of ``source`` (its HOME's) but
        ``OWN`` a link to it, made again where there is another link (a HOME of another account) or a file (one agy
        wrote over the link: a login it renewed is the HOME's again). A directory agy made there is left alone (one
        the HOME did not have yet), and so is anything else agy keeps there."""
        try:  # Where it really is: an account's HOME is made for the turn, its antigravity-cli a link to the account's.
            entries = list(os.scandir(os.path.realpath(source)))
        except OSError:
            return  # No such directory yet: agy makes what it needs in the store.
        for entry in entries:
            if entry.name in OWN:
                continue
            target = self.stored / entry.name
            try:
                if os.path.islink(target):
                    if os.readlink(target) == entry.path:
                        continue
                    os.unlink(target)
                elif target.is_dir():
                    continue
                elif os.path.lexists(target):
                    os.unlink(target)
                os.symlink(entry.path, target)
            except FileExistsError:
                pass  # Another turn of the topic made it just now.

    def owner_hooks(self, path: Path):
        """The owner's own hooks (``config/hooks.json``, {} when there is none) to write beside the budget's; None when
        the file cannot be read as a JSON object, and the budget is left out of the turn (``note``)."""
        try:
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            self.note = f"hooks.json unreadable: {type(exc).__name__}; the tool budget is left out of this turn"
            return None
        if not text.strip():
            return {}
        try:
            found = json.loads(text)
        except ValueError:
            found = None
        if not isinstance(found, dict):
            self.note = "hooks.json is not a plain JSON object: the tool budget is left out of this turn"
            return None
        return found

    def write_budget(self, hooks: dict) -> None:
        """The private ``config/hooks.json``: the owner's ``hooks`` and the budget's PreToolUse hook (budget_hook.py),
        its state at the top of the home and its count beside it, both gone with the home."""
        state, count = self.path / BUDGET_STATE, self.path / BUDGET_COUNT
        try:  # The count's lock in COVEY_LOCK_ROOT when set: the hook cannot flock it on a cloud disk without flock.
            lock = runtime_path(count)
        except (OSError, ValueError):
            lock = None
        write_private(state, json.dumps({**self.budget, "count": str(count), **({"lock": str(lock)} if lock else {})},
                                        ensure_ascii=False))
        command = " ".join(shlex.quote(str(part)) for part in (sys.executable, "-I", "-B", BUDGET_HOOK, state))
        own = {name: spec for name, spec in hooks.items() if name != BUDGET_NAME}
        data = {**own, BUDGET_NAME: {"PreToolUse": [
            {"matcher": "*", "hooks": [{"type": "command", "timeout": 10, "command": command}]}]}}
        write_private(self.path / GEMINI / CONFIG / HOOKS_FILE, json.dumps(data, ensure_ascii=False, indent=2))

    def owner_servers(self, path: Path) -> dict:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            self.note = f"mcp_config.json unreadable: {type(exc).__name__}"
            return {}
        if not text.strip():
            return {}  # agy leaves an empty file when the owner has none.
        try:
            servers = json.loads(text).get("mcpServers") or {}
            return servers if isinstance(servers, dict) else {}
        except (ValueError, AttributeError):
            # agy takes comments and trailing commas; this reader does not, and leaves them out for this turn.
            self.note = "mcp_config.json is not plain JSON: the owner's own MCP servers are left out of this turn"
            return {}

    def __exit__(self, *exc) -> None:
        super().__exit__(*exc)
        if self.lock is not None:  # After the removal: the next turn of the topic makes it again.
            os.close(self.lock)
            self.lock = None


# ---- A turn's homes and its --settings ----

# agy's tools that write or edit a file (1.5: write_file, edit_file; the older names it may still offer beside them).
FILE_WRITES = ["write_file(*)", "edit_file(*)", "write_to_file(*)", "replace_file_content(*)", "multi_replace_file_content(*)"]
# A turn held to reading (core/tool_limits_map.py READING: LEAD, READ, CONSULT): agy's own deny rules for this run alone (``--settings`` is
# never saved): no file written or edited, no command run, no URL read; its reading tools and its MCP tools (the Bridge's)
# stay. Seen on agy 1.5.14 with --dangerously-skip-permissions: write_file and a shell command were refused ("Matches
# user-configured deny rule"), a Bridge tool answered and a file was read. edit_file and the older names joined in W1-C:
# a LEAD turn could still edit a file through edit_file, and READ and CONSULT had no rule at all (they are refused before
# they start, app/turns/tool_limits.py refusal: the rules are the second wall).
READ_ONLY_SETTINGS = {"permissions": {"deny": [*FILE_WRITES, "command(*)", "read_url(*)"]}}
COUNCIL_READ_ONLY_SETTINGS = {"permissions": {"deny": [
    *READ_ONLY_SETTINGS["permissions"]["deny"],
    "search_web(*)", "invoke_subagent(*)", "define_subagent(*)",
    "run_workflow(*)", "schedule(*)", "manage_task(*)",
]}}
# A turn that starts in the topic's outputs directory (core/home.py external_cwd): agy's file tools reach only its
# workspace (the directory it starts in) without this; what it may do there is still its toolPermission's.
OUTSIDE = {"allowNonWorkspaceAccess": True}

REMOTE_MCP_BRIDGE = Path(exec_targets.__file__).with_name("remote_mcp_bridge.py")
REMOTE_GUARD_HOOK = Path(__file__).with_name("remote_guard_hook.py")
REMOTE_GUARD_HOOK_NAME = "covey-remote-exec"
REMOTE_EXEC_SETTINGS = {"permissions": {"deny": ["command(*)", "run_command(*)"]}}
CONTEXT_FILE = "agy-turn.md"
REMOTE_RULES_TEMPLATE = """# 远端执行模式（大脑在本机 · 执行环境在 {node}）

当前话题运行在 **模型与执行机器解耦模式**：
- 推理运行在本机，**真实文件与执行环境在远端节点 `{node}`**{root_hint}；本机工作目录仅为不含代码的空占位目录。
- **严禁**调用本机命令或读写本机代码（已被工具守卫硬拦截）；本机只放行当前话题上下文 `agy-turn.md`、本轮检查点文件、拉回的附件与 MCP schema。
- 所有远端操作必须经 `win_exec` MCP 服务器完成（Lazy 工具先用 `read_file` 读 `<appDataDir>/mcp/win_exec/<tool>.json` 再 `call_mcp_tool(ServerName="win_exec")`）：
  - `win_info` / `win_list` / `win_read` / `win_grep`：查环境、列目录、读和搜索远端文件；
  - `win_write` / `win_edit` / `win_exec`：修改远端文件或在远端执行命令（直接作用于远端机器，网络出错返回 `[uncertain]` 时禁止盲重试，须先只读核查远端状态）；
  - `win_pull_file`：把远端图片或日志拉回本机临时目录后再用 `read_file` 查看。
"""
REMOTE_RULES_READ_ONLY_TEMPLATE = """# 远端只读执行模式（大脑在本机 · 只读访问 {node}）

当前话题运行在 **远端只读模式（READ / LEAD）**：
- 推理运行在本机，**远端节点 `{node}`**{root_hint} 仅开放只读 MCP 工具（`win_info` / `win_list` / `win_read` / `win_grep` / `win_pull_file`）。
- **严禁**任何远端或本机写入、编辑或命令执行（`win_write`、`win_edit`、`win_exec` 与本机写/命令工具均已被移除并硬拦截）。
"""


def consulting(ctx) -> bool:
    """Whether ``ctx`` is a 协作 ask's turn on this machine (CONSULT; app/turns/tool_limits.py refuses one on a device)."""
    return tool_limit(ctx) == CONSULT and not device_of(ctx)


def council_guest(ctx) -> bool:
    """Whether ``ctx`` is a council guest turn on this machine: runs in a clean ScratchHome without owner MCP/plugins."""
    return bool((getattr(ctx, "options", None) or {}).get("council_read_only")) and not device_of(ctx)


def remote_read_only(ctx) -> bool:
    """Whether a remote-execution turn is restricted to read-only tools (e.g. READ or LEAD)."""
    return reading(ctx)


def remote_resolution(ctx):
    """Resolve ``(target, config_error)`` for ``ctx.workdir``; refuses unreadable primary or target config."""
    workdir = getattr(ctx, "workdir", None)
    if not workdir or device_of(ctx) or consulting(ctx) or council_guest(ctx):
        return None, ""
    return exec_targets.resolve(workdir)


def remote_target(ctx):
    """Configured remote execution target (core/exec_targets.py) for ``ctx.workdir``, or None."""
    target, _ = remote_resolution(ctx)
    return target


def settings_args(ctx) -> list:
    """agy's ``--settings`` of a turn: READ_ONLY_SETTINGS for one held to reading (LEAD, READ, CONSULT),
    COUNCIL_READ_ONLY_SETTINGS for council guests, REMOTE_EXEC_SETTINGS for remote execution targets,
    plus ``OUTSIDE`` for CONSULT or external_cwd."""
    limit = tool_limit(ctx)
    if limit == CONSULT:
        found = {**READ_ONLY_SETTINGS, **OUTSIDE}
    elif ctx.options.get("council_read_only"):
        found = COUNCIL_READ_ONLY_SETTINGS
    elif reading(ctx):
        found = READ_ONLY_SETTINGS
    else:
        target, config_error = remote_resolution(ctx)
        found = REMOTE_EXEC_SETTINGS if (target is not None or config_error) else None
    if ctx.options.get(EXTERNAL) and covey_home.external_cwd(ctx) != str(ctx.workdir):
        found = {**(found or {}), **OUTSIDE}
    extra = ctx.options.get("agy_settings")
    if isinstance(extra, dict):
        safe = {k: v for k, v in extra.items() if k != "permissions"}
        if safe:
            found = {**safe, **(found or {})}
    return ["--settings", json.dumps(found, separators=(",", ":"))] if found else []


def device_server(ctx) -> dict:
    """The device tools' MCP server of a turn held to core/tool_limits_map.py ``DEVICE_TOOLS`` (its shell refused by
    READ_ONLY_SETTINGS, so covey device is out of its reach; a CONSULT one gets none of the Bridge's) that may use the devices (core/device_tools.py
    ``server``: bin/covey_workspace_reader.py with them alone); {} for any other turn."""
    return device_tools.server(ctx, DEVICE_TOOLS)


def home_config(ctx) -> dict | None:
    """The --mcp-config of a turn's private home (``Homes``): core ``bridge`` and ``bridge_workspace`` first, then
    any allowed plugin MCP servers; None when there are none (and never plugin MCPs on restricted turns)."""
    effective = plugin_inject.effective_mcp_config(ctx)
    servers = dict((effective or {}).get("mcpServers") or {})
    devices = device_server(ctx)
    if devices:
        servers["bridge_workspace"] = devices
    if not servers:
        return None
    meta = ctx.options.get(plugin_inject.MCP_META_OPTION)
    return {"mcpServers": plugin_inject.ordered_mcp_servers(servers, meta if isinstance(meta, dict) else {})}


class Homes:
    """A turn of a topic on this machine, the butler's turn (``options["mcp_config"]``) and every turn with the bridge
    rules at the system level (``rules``, RunRequest.instructions: they go in the home's GEMINI.md) run each agy process
    in a home of its own (``PrivateHome``) over its environment's HOME: made again when the turn goes on in another
    environment, removed with the turn. A topic's conversations are its own there (the module docstring: another agy
    process that starts must not see them). Any other turn (a device's) runs in the environment as it is. ``conversation``: the one the
    turn resumes ('' a new one)."""

    def __init__(self, ctx, rules="", conversation="", *, checkpoint_path=""):
        self.ctx, self.home, self.rules = ctx, None, "" if device_of(ctx) else str(rules or "")
        self.conversation = str(conversation or "")
        self.checkpoint_path = str(checkpoint_path or "")

    def env(self, env):
        """``env`` for the next process, the home of the one before removed."""
        self.close()
        if consulting(self.ctx):
            return self.consult_env(env)
        if council_guest(self.ctx):
            scratch = ScratchHome(Path(self.ctx.state_dir) / "tmp", env)
            path = scratch.__enter__()
            self.home = scratch
            if self.rules:
                try:
                    write_scratch_rules(path, self.rules)
                except OSError:
                    self.close()
                    raise
            return {**env, "HOME": str(path)}
        target, config_error = remote_resolution(self.ctx)
        if config_error:
            raise RuntimeError(config_error)
        if target is not None:
            return self.remote_env(env, target)
        config = home_config(self.ctx)
        key = "" if device_of(self.ctx) else str(getattr(self.ctx, "topic_id", "") or "")
        gateway_env = not device_of(self.ctx) and bool(str((env or {}).get("AGY_LLM_GATEWAY_URL") or "").strip())
        role_scope = str(self.ctx.options.get(plugin_inject.TURN_SCOPE_OPTION) or "")
        strip_skills = is_coordinator_turn(role_scope, config, tool_limit(self.ctx) or "")
        plugin_skills = () if strip_skills else plugin_inject.agy_skill_links(self.ctx)
        if not config and not self.rules and not key and not gateway_env and not plugin_skills and not strip_skills:
            return env
        # The same name at each turn of the topic (even across AccountHome switches), so agy's prompt prefix stays cached.
        home = PrivateHome(
            self.ctx.state_dir, env.get("HOME") or Path.home(), config, env, key=key,
            rules=self.rules, budget=None if device_of(self.ctx) else self.ctx.options.get("tool_budget"),
            name_home=Path.home(), conversation=self.conversation,
            plugin_meta=self.ctx.options.get(plugin_inject.MCP_META_OPTION),
            role_scope=role_scope,
            plugin_skills=plugin_skills,
            strip_skills=strip_skills,
            workdir=None if device_of(self.ctx) else getattr(self.ctx, "workdir", None),
        )
        path = home.__enter__()
        self.home = home
        if home.note:
            logging.getLogger(__name__).warning("agy private home: %s", home.note)
        return {**env, "HOME": str(path)}

    def remote_env(self, env, target):
        """PrivateHome for a remote-execution workspace: isolated win_exec MCP + fail-closed PreToolUse guard."""
        refused = exec_targets.harness_refusal(target, "agy")
        if refused:
            raise RuntimeError(refused)
        read_only = remote_read_only(self.ctx)
        key = str(getattr(self.ctx, "topic_id", "") or "")
        real_home = Path(env.get("HOME") or Path.home())
        name_home = Path.home()
        state_dir = Path(self.ctx.state_dir)
        pull_dir = state_dir / "tmp" / "remote-pull" / (key or "turn")
        root_hint = f"（允许根目录 `{target.remote_root}`）" if target.remote_root else ""
        template = REMOTE_RULES_READ_ONLY_TEMPLATE if read_only else REMOTE_RULES_TEMPLATE
        remote_rules = template.format(node=target.node, root_hint=root_hint)
        full_rules = (self.rules.rstrip("\n") + "\n\n" + remote_rules) if self.rules else remote_rules
        base_servers = dict(((self.ctx.options.get("mcp_config") or {}).get("mcpServers")) or {})
        allow_servers = ["win_exec", *sorted(base_servers.keys())]

        def make_extra_files(home_path: Path, cfg_dir: Path) -> dict[str, str]:
            allow_read_dirs = [str(pull_dir)]
            for server_name in allow_servers:
                allow_read_dirs.append(str(home_path / ".gemini" / "antigravity-cli" / "mcp" / server_name))
                allow_read_dirs.append(str(real_home / ".gemini" / "antigravity-cli" / "mcp" / server_name))
                if key:
                    allow_read_dirs.append(str(store(key, name_home) / "mcp" / server_name))
            allow_read_files = []
            allow_write_files = []
            if key:
                topic_dir = state_dir / "topics" / key
                allow_read_dirs.append(str(topic_dir / "incoming_media"))
                allow_read_files.append(str(topic_dir / CONTEXT_FILE))
            if self.checkpoint_path:
                allow_read_files.append(self.checkpoint_path)
                if not read_only:
                    allow_write_files.append(self.checkpoint_path)
            exec_cfg = {
                "relay_url": target.relay_url,
                "key_file": str(target.key_file),
                "node": target.node,
                "pull_dir": str(pull_dir),
                "direct_relay": target.direct_relay,
                "read_only": read_only,
            }
            guard_cfg = {
                "node": target.node,
                "read_only": read_only,
                "allow_mcp_servers": allow_servers,
                "allow_read_dirs": allow_read_dirs,
                "allow_read_files": allow_read_files,
                "allow_write_files": allow_write_files,
            }
            return {
                "remote-exec.json": json.dumps(exec_cfg, ensure_ascii=False, indent=2),
                "remote-guard.json": json.dumps(guard_cfg, ensure_ascii=False, indent=2),
            }

        def make_config(home_path: Path, cfg_dir: Path) -> dict:
            servers = dict(base_servers)
            servers["win_exec"] = {
                "command": sys.executable,
                "args": ["-I", "-B", str(REMOTE_MCP_BRIDGE.resolve()), str(cfg_dir / "remote-exec.json")],
                "env": {},
            }
            return {"mcpServers": servers}

        def make_hooks(home_path: Path, cfg_dir: Path) -> dict:
            command = " ".join(
                shlex.quote(str(part))
                for part in (
                    sys.executable, "-I", "-B",
                    str(REMOTE_GUARD_HOOK.resolve()),
                    str(cfg_dir / "remote-guard.json"),
                )
            )
            return {
                REMOTE_GUARD_HOOK_NAME: {
                    "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "timeout": 10, "command": command}]}]
                }
            }

        home = PrivateHome(
            self.ctx.state_dir, real_home, make_config, env, key=key, rules=full_rules,
            name_home=name_home, conversation=self.conversation,
            hooks=make_hooks, isolated_mcp=True, extra_files=make_extra_files,
            server_timeouts={"win_exec": target.timeout_seconds},
        )
        try:
            path = home.__enter__()
        except OSError as exc:
            raise RuntimeError(f"远端执行工具守卫没有写好（{type(exc).__name__}），这一轮没有启动") from None
        self.home = home
        if home.note:
            logging.getLogger(__name__).warning("agy private home: %s", home.note)
        return {**env, "HOME": str(path)}

    def consult_env(self, env):
        """A 协作 ask's turn (CONSULT): a scratch home over ``env``'s HOME (core/agy_home.py ScratchHome: the login and
        the CLI's own files, no MCP server, hook, rule, plugin or setting of the owner's; its conversation goes with it)
        with consult_hook.py as its one hook. Raises when the hook cannot be written: the turn does not run without it."""
        scratch = ScratchHome(Path(self.ctx.state_dir) / "tmp", env)
        path = scratch.__enter__()
        self.home = scratch
        try:
            write_consult_hooks(path)
        except OSError as exc:
            self.close()
            raise RuntimeError(f"只读咨询的工具守卫没有写好（{type(exc).__name__}），这一轮没有启动") from None
        return {**env, "HOME": str(path)}

    def switched(self, found):
        """The hook's ``(env, note)`` with this turn's home over ``env``; None stays None."""
        if found is None:
            return None
        env, note = found
        return self.env(env), note

    def check(self, conversation):
        """Log and persist which Bridge tools agy left out of ``conversation``'s latest request (``check_listed``).

        Returns the alert payload dict when tools from the ``bridge`` server were dropped, else None.
        """
        home = self.home
        if home is None or device_of(self.ctx) or not getattr(home, "listed", None):
            return None
        try:  # Through the turn's own home: its conversations are the topic's (home.py).
            observed, missing = check_listed(home.path or home.home, conversation, home.listed)
        except Exception:  # Only a note: the turn's result stands.
            logging.getLogger(__name__).debug("agy tools check failed", exc_info=True)
            return None
        topic_id = str(getattr(self.ctx, "topic_id", "") or "")
        role = (plugin_inject.SCOPE_LEAD
                if tool_limit(self.ctx) == LEAD or home.role_scope == plugin_inject.SCOPE_LEAD
                else (plugin_inject.SCOPE_BUTLER
                      if MCP_SERVER in home.listed or home.role_scope == plugin_inject.SCOPE_BUTLER
                      else plugin_inject.SCOPE_TOPIC))
        for server, names in missing.items():
            logging.getLogger(__name__).warning(
                "agy left %d of the %s server's %d tools out of conversation %s: %s. agy fits a turn's skills and MCP "
                "tools in one budget and drops the largest first; fewer skills leave more room",
                len(names), server, len(home.listed[server]), conversation, ", ".join(names))
        bridge_missing = missing.get(MCP_SERVER)
        if bridge_missing:
            listed_count = len(home.listed[MCP_SERVER])
            alert = {
                "topic_id": topic_id,
                "role": role,
                "server": MCP_SERVER,
                "missing": list(bridge_missing),
                "core_missing": agy_tools.core_dropped(MCP_SERVER, bridge_missing),
                "listed_count": listed_count,
                "conversation": str(conversation or ""),
            }
            try:
                saved = agy_tools.record_left_out(
                    self.ctx.state_dir,
                    topic_id=topic_id,
                    role=role,
                    server=MCP_SERVER,
                    missing=bridge_missing,
                    listed_count=listed_count,
                    conversation=str(conversation or ""),
                )
                if saved is not None:
                    alert = saved
            except OSError:
                logging.getLogger(__name__).warning("agy tools alert not persisted", exc_info=True)
            return alert
        if observed and MCP_SERVER in home.listed:
            try:
                agy_tools.clear_left_out(self.ctx.state_dir, topic_id=topic_id, role=role)
            except OSError:
                logging.getLogger(__name__).debug("agy tools alert not cleared", exc_info=True)
        return None

    def close(self):
        home, self.home = self.home, None
        if home is not None:
            home.__exit__(None, None, None)
