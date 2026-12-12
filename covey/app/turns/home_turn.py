"""The home's part of a turn: the static home block of the rules and what the Harness's environment adds.

``static_block`` is what app/prompts.py bridge_rules puts where the workspace block was, for a topic that started in
the home (core/topics.py ``home_start``): the home, the repo map's path, the topic's outputs directory when
``home.json`` names one, and the rules of working from the home. It never changes within a topic, so the rules stay
one cacheable prefix; what changes turn by turn is app/turns/repos_turn.py's. The home and the outputs directory are those it
started with (core/home.py ``of`` and ``outputs_for``), so a service moved to another home after leaves it as it was. A
topic from before the home gets '' and keeps its workspace block. ``env`` is what every Harness process gets (core/home.py ``env``: ``COVEY_HOME``, ``COVEY_TOPIC``,
``COVEY_STATE``, ``<数据根>/bin`` first on ``PATH``), and the cache variables in the run's directory when ``home.json``
says ``cache_env`` (docs/configuration.md 主目录与常用路径).

A topic the butler or a lead opened with ``local`` false (topic.json ``origin.local``, app/butler/butler_topics.py bind_topic)
keeps off this machine's repositories and files: its home block is ``EXTERNAL`` (its outputs directory, the line that it
works from what it was given and from outside, ``covey repo use`` for when the owner names local code), never the repo
map, the home's AGENTS.md or the write command; and its turns carry ``external`` (core/harness.py EXTERNAL), with which
each Harness leaves the home's own instruction files out. Decided once when it opens, so its rules never change. A topic
without the field (every one before it) is local.

With COVEY_DEVICES on and a device listed, a local topic's home block ends with ``DEVICE_RULE``: how to use another device (core/device_access.py,
``covey device``). The devices themselves are listed at the end of ``repos.md``, read on demand, so a change of the list
changes no rules; an EXTERNAL topic is not told (``covey device`` still works there when the owner names a device).
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

from covey.core import device_access, home, repomap, topic_repos
from covey.core.harness import EXTERNAL as EXTERNAL_OPTION
from covey.core.state import read_json
from covey.core.topics import home_start

# Only the turn-only repo-map management line stays here: search, read_guide, repo_use and repo_write are already in the
# home's AGENTS.md standard block, which every local Harness reads on startup.
RULES = home.rule_lines("turn", ("repo_map",), bullet="- ")
# The home block of a topic that keeps off this machine's files (``local``), after its outputs directory's line.
EXTERNAL = home.rule_lines("external", ("scope", "repo_use", "search"))
OUTPUTS_LINE = home.RULE_LINES["outputs"]["turn"]
# The home block's line on devices (core/device_access.py), with COVEY_DEVICES on; never in an EXTERNAL topic's block. A
# project's lead runs no command: its line names its read-only device tools (core/device_tools.py), and it has no RULES.
DEVICE_RULE = home.rule_lines("turn", ("device",), bullet="- ")
LEAD_DEVICE_RULE = home.rule_lines("lead", ("device",), bullet="- ")


def _topic(ctx) -> dict:
    try:
        data = read_json(ctx.history_path.parent / "topic.json")
    except (OSError, ValueError, AttributeError):
        return {}
    return data if isinstance(data, dict) else {}


def local(data) -> bool:
    """Whether a topic (its topic.json ``data``) may use this machine's repositories and files: false only for one opened
    with ``local`` false (``origin.local``, written once when it opened); one without the field is local."""
    origin = data.get("origin") if isinstance(data, dict) else None
    return not (isinstance(origin, dict) and origin.get("local") is False)


def light(data) -> bool:
    """Whether a topic (its topic.json ``data``) opened on 轻量档 (``origin.light``, written once when the butler opened it
    for a quick read-only check, app/butler/butler_model_choice.py LIGHT): its turns carry the shorter rules
    (app/turns/runs.py checkpoint_rules) and no recent topics of the home."""
    origin = data.get("origin") if isinstance(data, dict) else None
    return isinstance(origin, dict) and origin.get("light") is True


def light_topic(ctx) -> bool:
    """``light`` of ctx's topic.json; False when it cannot be read."""
    return light(_topic(ctx))


def outputs_dir(ctx, data=None) -> str:
    """The topic's outputs directory (core/home.py ``outputs_for``: by the template it started with, in the home it started
    in) when it recorded a template or ``home.json`` is there; '' else."""
    return home.outputs_for(ctx, _topic(ctx) if data is None else data)


def static_block(ctx, lead: bool = False) -> str:
    """The home block of ``ctx``'s rules: '' for a topic that did not start in the home, or one on a device (its
    workspace block, as before; app/prompts.py home_section). A project's ``lead`` runs no command: no repo-map commands
    (RULES), and its device line names its tools (LEAD_DEVICE_RULE)."""
    if getattr(ctx, "device", ""):
        return ""
    data = _topic(ctx)
    if not home_start(data):
        return ""
    if not local(data):  # Its outputs directory and EXTERNAL: no repo map, no home AGENTS.md, no write command.
        return OUTPUTS_LINE.format(outputs_of(ctx, data)) + "\n" + EXTERNAL
    where = home.of(ctx, data)  # The one it started in: a service moved to another home leaves this block as it was.
    rendered = repomap.render(ctx.state_dir, where) or repomap.rendered_path(ctx.state_dir, where)
    lines = [home.RULE_LINES["home"]["turn"].format(where), home.RULE_LINES["map"]["turn"].format(rendered)]
    outputs = outputs_dir(ctx, data)
    if outputs:
        lines.append(OUTPUTS_LINE.format(outputs))
    # Whether there is a device at all, not which: the line stays the same while the list changes, so the rules do too
    # (only the first device listed, or the last one taken off, changes them once).
    device = (LEAD_DEVICE_RULE if lead else DEVICE_RULE) if device_access.listed() else ""
    return "\n".join([*lines, *(() if lead else (RULES,)), *((device,) if device else ())])


def outputs_of(ctx, data=None) -> str:
    """The topic's outputs directory, never '': the home's (``outputs_dir``), else ``<state>/topics/<id>/outputs`` (a
    taken-over home without ``home.json``). For what must name one anyway: an EXTERNAL topic's block and ``external``'s
    ``dir``, and the one ``covey device get`` writes into on a device turn (app/turns/repos_turn.py start_devices)."""
    found = outputs_dir(ctx, data)
    return found or str(Path(ctx.state_dir) / "topics" / (ctx.topic_id or "topic") / "outputs")


def external(ctx, data=None, *, make=True) -> dict:
    """The ``options[EXTERNAL]`` (core/harness.py) of a turn of ``ctx``'s topic when it keeps off this machine's files: it
    started in the home with ``local`` false, on this machine. {"home": the home, "dir": its outputs directory (made, with
    ``make``; '' when it cannot be)}; {} for any other topic, and on a device (its block is the device's workspace)."""
    if getattr(ctx, "device", ""):
        return {}
    data = _topic(ctx) if data is None else data
    if not home_start(data) or local(data):
        return {}
    folder = outputs_of(ctx, data)
    if make:
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
        except OSError:
            folder = ""
    return {"home": str(home.of(ctx, data)), "dir": folder}


def isolated(ctx):
    """``ctx`` with ``external`` in its options when its topic keeps off this machine's files; ``ctx`` itself otherwise."""
    found = external(ctx)
    return dataclasses.replace(ctx, options={**ctx.options, EXTERNAL_OPTION: found}) if found else ctx


def env(ctx) -> dict:
    """The variables the Harness process of ``ctx``'s turn gets on top of the Bridge's (core/home.py ``env``), with the
    cache variables of the topic's run directory when ``home.json`` says ``cache_env`` and the directory is writable."""
    found = home.env(ctx)
    if not found or not home.configured(ctx.state_dir):
        return found
    config = home.read(ctx.state_dir)
    if not config.cache_env:
        return found
    data = _topic(ctx)
    if not home_start(data):
        return found
    task = topic_repos.task_dir_of(ctx.state_dir)
    run = home.outputs_for(ctx, data, config=config, task_key=task.name if task else "")
    return {**found, **home.cache_env(run)}
