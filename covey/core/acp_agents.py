"""ACP agents of harnesses.json (``acp_agents``): the programs the ACP Harness drives, each a provider of it.

ACP (Agent Client Protocol) is the JSON-RPC over stdio that Cursor CLI, Gemini CLI, Qwen Code and others speak. One ACP
agent is one provider of the Harness ``acp`` (core/providers.py): its models carry its name as a prefix
(``cursor/composer-2.5``), the way a model gateway's do. Nothing is configured by default: with no ``acp_agents`` the
Harness is not started, offers no model and runs no process (app/harnesses.py ``enabled_names``).

An entry (name: lower-case letters, digits and hyphens) has these fields, all but ``command`` optional:

- ``command``: the program and its arguments, a list of strings (``["/absolute/bin/cursor-agent", "acp"]``).
  ``"{approve_args}"`` and ``"{model_args}"`` may stand in it as items of their own: where the arguments of the two fields
  below go (a program that wants them before its ``acp``); without them, they go on the end.
- ``display``: its name on the cards (default: the name).
- ``env``: environment variables for its process, name to text (no credential: those stay in the service's own
  environment, which the process inherits).
- ``approve_args``: arguments added when the turn runs fully automatic (a program that has a flag to skip its own
  confirmations); ``model_args``: arguments that choose the model, ``{model}`` the model's id in them.
- ``models``: the models, a list of ids or an id-to-name object, when the agent does not say them in ``session/new``;
  ``models_command``: a program that prints them (one id a line, or a JSON list/object) as the other way.
- ``auth_method``: the ``authenticate`` method to use when the agent asks for authentication (default: its first).
- ``error_map``: regular expression of an error's message to one of core/result.py's failure codes, tried before the
  built-in words (``AGENT_WORDS`` in core/failure_rules.py, backends/acp/errors.py); ``stderr_ignore``: regular
  expressions of stderr lines that are noise and never show as the agent's words.
- ``permission``: ``"auto"`` or ``"safe"``, overriding the Harness's own setting for this agent (default: follow it).

What an agent says in its own words, where ACP has no code for it (its dialect; each a list of regular expressions,
matched as written, no flags):

- ``quota_notice``: the words of a spent quota, wherever they come (an error, the last stderr lines, a reply that is only
  the notice): the turn is ``quota_exhausted``. A named group ``reset`` is when it is back ("2h31m10s", "4:20pm (UTC)",
  an ISO time), read by backends/acp/errors.py ``quota_reset``.
- ``session_lost``: the words of a session the agent no longer has (to ``session/load``, ``session/resume`` or the
  prompt): the turn goes on in a new session and says the earlier conversation did not come along, never a silent one.
- ``question_requests``: the ``session/request_permission`` requests that are the agent asking the owner (its tool call's
  ``kind``, ``title`` or ``toolCallId`` matches), shown as a question with the request's options, not approved or refused.

``drops_images``: true for an agent that says it takes images (``promptCapabilities.image``) and drops them: they go as
paths in the prompt, as before. ``verified``: what this agent was seen to hold on a real refused write (C8,
docs/harnesses.md ACP), of ``VERIFIABLE``: ``read_only`` (a turn held to reading runs on it) and ``consult`` (a 协作 ask
does). Nothing an agent says in ``initialize`` turns these two on: only this list does.

Only the standard library: the deploy checks and the task runner import this.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from covey.core import plugin_cache, plugin_manifest, plugin_store

LOG = logging.getLogger(__name__)

NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
FIELDS = {"command", "display", "env", "approve_args", "model_args", "models", "models_command", "auth_method", "error_map",
          "stderr_ignore", "permission", "quota_notice", "drops_images", "session_lost", "question_requests", "verified"}
APPROVE, MODEL = "{approve_args}", "{model_args}"
PERMISSIONS = ("auto", "safe")
# The holds an agent may be verified to keep (``verified``): never turned on by what it negotiates.
VERIFIABLE = ("read_only", "consult")


@dataclass(frozen=True)
class Agent:
    name: str
    command: tuple
    display: str = ""
    env: tuple = ()  # ((name, text), ...)
    approve_args: tuple = ()
    model_args: tuple = ()
    models: tuple = ()  # ((id, name), ...)
    models_command: tuple = ()
    auth_method: str = ""
    error_map: tuple = ()  # ((regular expression, failure code), ...)
    stderr_ignore: tuple = ()
    permission: str = ""
    quota_notice: tuple = ()  # Regular expressions (text), a ``reset`` group in each optional.
    drops_images: bool = False
    session_lost: tuple = ()
    question_requests: tuple = ()
    verified: tuple = ()  # Of VERIFIABLE.

    @property
    def prefix(self) -> str:
        return self.name + "/"

    @property
    def title(self) -> str:
        return self.display or self.name

    def argv(self, model="", auto=False) -> list:
        """The command of a turn: the placeholders filled, or the arguments on the end; ``model`` is the agent's own id of it."""
        approve = list(self.approve_args) if auto else []
        chosen = [part.replace("{model}", model) for part in self.model_args] if model else []
        argv = []
        for part in self.command:
            if part == APPROVE:
                argv += approve
            elif part == MODEL:
                argv += chosen
            else:
                argv.append(part)
        if APPROVE not in self.command:
            argv += approve
        if MODEL not in self.command:
            argv += chosen
        return argv

    def auto(self, harness_auto: bool) -> bool:
        """Whether its turns approve every request: its own ``permission`` else the Harness's (skip_permissions)."""
        return harness_auto if not self.permission else self.permission == "auto"

    def quota(self, text):
        """The match of ``quota_notice`` in ``text`` (its ``reset`` group, if any, says when the quota is back); None."""
        return _first(self.quota_notice, text)

    def lost(self, text) -> bool:
        """Whether ``text`` says the session is gone (``session_lost``)."""
        return _first(self.session_lost, text) is not None

    def asks(self, call) -> bool:
        """Whether a permission request's tool call (``kind``, ``title``, ``toolCallId``) is a question (``question_requests``)."""
        if not isinstance(call, dict):
            return False
        return any(_first(self.question_requests, call.get(key)) is not None for key in ("kind", "title", "toolCallId"))

    def verifies(self, hold) -> bool:
        """Whether ``hold`` (one of VERIFIABLE) is in ``verified``."""
        return hold in self.verified


def _first(expressions, text):
    """The first match of ``expressions`` in ``text`` (a string; anything else matches nothing), None for none."""
    if not isinstance(text, str) or not text:
        return None
    return next((found for found in (re.search(each, text) for each in expressions) if found), None)


def parse(name, fields) -> Agent:
    """An Agent from its harnesses.json entry, checked for shape; a bad one raises ValueError."""
    def bad(why):
        return ValueError(f"acp_agents {name!r}: {why}")

    def strings(key, *, need=False):
        value = fields.get(key, [])
        if not isinstance(value, (list, tuple)) or not all(isinstance(each, str) and each for each in value) or (need and not value):
            raise bad(f"{key} must be a list of strings" + (" and not empty" if need else ""))
        return tuple(value)

    def pairs(key):
        value = fields.get(key, {})
        if not isinstance(value, dict) or not all(isinstance(k, str) and k and isinstance(v, str) for k, v in value.items()):
            raise bad(f"{key} must map strings to strings")
        return tuple(value.items())

    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise bad("the name must be lower-case letters, digits and hyphens")
    if not isinstance(fields, dict) or set(fields) - FIELDS:
        raise bad(f"must be a dict with the fields {sorted(FIELDS)}")
    command = strings("command", need=True)
    models = fields.get("models", [])
    if isinstance(models, (list, tuple)) and all(isinstance(each, str) and each for each in models):
        models = tuple((each, each) for each in models)
    elif isinstance(models, dict) and all(isinstance(k, str) and k and isinstance(v, str) for k, v in models.items()):
        models = tuple((k, v or k) for k, v in models.items())
    else:
        raise bad("models must be a list of ids or an object of id to name")
    for key in ("display", "auth_method", "permission"):
        if not isinstance(fields.get(key, ""), str):
            raise bad(f"{key} must be a string")
    if fields.get("permission", "") not in ("", *PERMISSIONS):
        raise bad(f"permission must be one of {list(PERMISSIONS)}")
    error_map = pairs("error_map")
    ignore = strings("stderr_ignore")
    quota, lost, asks = strings("quota_notice"), strings("session_lost"), strings("question_requests")
    for expression in [*(k for k, _ in error_map), *ignore, *quota, *lost, *asks]:
        try:
            re.compile(expression)
        except re.error:
            raise bad(f"{expression!r} is not a regular expression") from None
    if not isinstance(fields.get("drops_images", False), bool):
        raise bad("drops_images must be true or false")
    verified = strings("verified")
    if set(verified) - set(VERIFIABLE):
        raise bad(f"verified may only name {list(VERIFIABLE)}")
    return Agent(name=name, command=command, display=fields.get("display", ""), env=pairs("env"),
                 approve_args=strings("approve_args"), model_args=strings("model_args"), models=models,
                 models_command=strings("models_command"), auth_method=fields.get("auth_method", ""), error_map=error_map,
                 stderr_ignore=ignore, permission=fields.get("permission", ""), quota_notice=quota,
                 drops_images=fields.get("drops_images", False), session_lost=lost, question_requests=asks,
                 verified=tuple(dict.fromkeys(verified)))


_configured: dict = {}  # name -> Agent: harnesses.json's acp_agents, taken when the Bridge starts (``configure``).


def _plugin_venv_dir(paths: plugin_store.PluginPaths, plugin_id: str, record: dict) -> Path | None:
    venv_name = str(record.get("venv_name", "")).strip()
    if not venv_name or "/" in venv_name or "\\" in venv_name or ".." in Path(venv_name).parts:
        return None
    install_root = paths.plugin_install_root(plugin_id).resolve()
    candidate = (install_root / venv_name).resolve()
    if not candidate.is_relative_to(install_root) or not candidate.is_dir():
        return None
    return candidate


def plugin_agents(paths: plugin_store.PluginPaths | None = None) -> dict[str, Agent]:
    """ACP agents contributed by enabled v1 plugins (``contributes.acp_agent``), validated within each plugin dir. Asked for on
    every model label and web page look (core/providers.py): built again only when a plugin file changed (core/plugin_cache.py)."""
    resolved_paths = paths if paths is not None else plugin_store.resolve_paths()
    return dict(plugin_cache.kept(("acp_agents", resolved_paths), lambda: _plugin_agents(resolved_paths)))


def _plugin_agents(resolved_paths: plugin_store.PluginPaths) -> dict[str, Agent]:
    if not plugin_cache.present(resolved_paths.registry_file):
        return {}
    found: dict[str, Agent] = {}
    for plugin_id, record in sorted(plugin_store.read_registry(resolved_paths).items()):
        if not isinstance(record, dict) or not record.get("enabled"):
            continue
        version = str(record.get("current_version", "")).strip()
        if not version:
            continue
        version_dir = resolved_paths.plugin_version_dir(plugin_id, version).resolve()
        try:
            manifest = plugin_store.installed_manifest(version_dir)
        except plugin_manifest.ManifestError as exc:
            LOG.warning("skipping unreadable plugin manifest %s for acp_agent: %s", plugin_id, exc)
            continue
        if manifest is None:
            continue
        spec = manifest.acp_agent
        if spec is None:
            continue
        if spec.id in found:
            LOG.warning("skipping duplicate acp_agent %s from plugin %s", spec.id, plugin_id)
            continue
        venv_dir = _plugin_venv_dir(resolved_paths, plugin_id, record)
        try:
            command = plugin_manifest.resolve_plugin_command(spec.entry, spec.args, version_dir, venv_dir)
            models_command = (
                plugin_manifest.resolve_plugin_command(
                    spec.models_command[0],
                    spec.models_command[1:],
                    version_dir,
                    venv_dir,
                )
                if spec.models_command
                else ()
            )
        except (ValueError, plugin_manifest.ManifestError, OSError) as exc:
            LOG.warning("skipping invalid acp_agent %s from plugin %s: %s", spec.id, plugin_id, exc)
            continue
        config = plugin_store.read_config(resolved_paths, plugin_id)
        env_pairs = plugin_manifest.resolve_plugin_env(spec.env_from_config, config, manifest.configuration())
        found[spec.id] = Agent(
            name=spec.id,
            command=command,
            display=spec.display or manifest.name,
            env=env_pairs,
            approve_args=spec.approve_args,
            model_args=spec.model_args,
            models=spec.models,
            models_command=models_command,
            auth_method=spec.auth_method,
            error_map=spec.error_map,
            stderr_ignore=spec.stderr_ignore,
            permission=spec.permission,
            quota_notice=spec.quota_notice,
            drops_images=spec.drops_images,
            session_lost=spec.session_lost,
            question_requests=spec.question_requests,
            verified=spec.verified,
        )
    return found


def configure(rows) -> None:
    """Take harnesses.json's ``acp_agents`` (name -> fields; None for none); a bad entry raises ValueError."""
    if rows is None:
        rows = {}
    if not isinstance(rows, dict):
        raise ValueError("harnesses.json acp_agents must be an object")
    found = {name: parse(name, fields) for name, fields in rows.items()}
    _configured.clear()
    _configured.update(found)


def agents(paths: plugin_store.PluginPaths | None = None) -> dict:
    """name -> Agent, combining harnesses.json (priority on name conflict) and enabled v1 plugins; {} when none."""
    merged = dict(_configured)
    for name, agent in plugin_agents(paths=paths).items():
        if name not in merged:
            merged[name] = agent
    return merged


def configured(config, paths: plugin_store.PluginPaths | None = None) -> bool:
    """Whether ``config`` (harnesses.json) or enabled v1 plugins define at least one ACP agent."""
    has_explicit = isinstance(config, dict) and isinstance(config.get("acp_agents"), dict) and bool(config["acp_agents"])
    return has_explicit or bool(plugin_agents(paths=paths))


def agent_dirs(paths: plugin_store.PluginPaths | None = None) -> set[str]:
    """Hidden agent directories (e.g. ``.<agent_id>``) belonging to configured or installed ACP agents. Asked for on every 产物
    the web page lists (app/artifact_policy.py): the installed ones' built again only when a plugin file changed
    (core/plugin_cache.py)."""
    resolved_paths = paths if paths is not None else plugin_store.resolve_paths()
    installed = plugin_cache.kept(("agent_dirs", resolved_paths), lambda: _installed_agent_dirs(resolved_paths))
    return {f".{name}" for name in _configured} | installed


def _installed_agent_dirs(resolved_paths: plugin_store.PluginPaths) -> frozenset[str]:
    if not plugin_cache.present(resolved_paths.registry_file):
        return frozenset()
    found: set[str] = set()
    for plugin_id, record in sorted(plugin_store.read_registry(resolved_paths).items()):
        if not isinstance(record, dict):
            continue
        version = str(record.get("current_version", "")).strip()
        if not version:
            continue
        version_dir = resolved_paths.plugin_version_dir(plugin_id, version).resolve()
        try:
            manifest = plugin_store.installed_manifest(version_dir)
        except plugin_manifest.ManifestError as exc:
            LOG.debug("skipping unreadable plugin manifest %s for agent_dirs: %s", plugin_id, exc)
            continue
        spec = manifest.acp_agent if manifest is not None else None
        if spec is None:
            continue
        found.add(f".{spec.id}")
        found.update(spec.agent_dirs)
    return frozenset(found)


def for_model(model, paths: plugin_store.PluginPaths | None = None):
    """(Agent, the agent's own id of the model) for a model id carrying an agent's prefix; (None, model) otherwise."""
    text = str(model or "")
    for agent in agents(paths=paths).values():
        if text.startswith(agent.prefix):
            return agent, text[len(agent.prefix):]
    return None, text
