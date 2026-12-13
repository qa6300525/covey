"""Antigravity's custom agents, which agy bills at four times the quota of its default agent since 1.5.17
(google-antigravity/antigravity-cli#1890, closed as intended: "Conversations run by a custom agent (`.agents/agents/*`,
plugin agents, and their subagents) are billed as custom-agent requests … The default agent and built-in agents are
unchanged."). Covey runs agy with no ``--agent`` (tests/test_agy.py holds each of its commands to that) and its rules in
GEMINI.md, the standard rate; this says when a custom one comes in all the same.

- ``custom_subagent(tool, parameters, subagents)``: the custom agent a ``define_subagent`` or ``invoke_subagent`` step is
  about ("" for any other step, or one of agy's own subagents, BUILTIN_SUBAGENTS), for the step's line in 执行过程
  (backends/agy/bridge.py).
- ``found(home, directories)``: where agy would find a custom agent: the ``agents/`` of a customization root, a plugin's
  ``agents/``, or an ``agents.json``/``plugins.json`` naming more; for the doctor (service/doctor.py), which also asks
  ``names_agent`` of the agy command harnesses.json sets. Only looks at those few paths, never walks a tree.

agy's customization roots (its built-in agy-customizations skill, 1.5.20): ``~/.gemini/config/`` and, from the directory a
turn starts in up to its repository root, each ``.agents/`` (or ``.agent/``, ``_agents/``, ``_agent/``); plugins are
``<root>/plugins/<name>/`` (``agy plugin install`` puts them in ``~/.gemini/config/plugins/``). A custom agent is
``agents/<name>.md`` or ``agents/<name>/agent.md``. Standard library only.
"""
from __future__ import annotations

from pathlib import Path

# The subagents agy has of its own, billed as the default agent: its prompt's "Available subagents" on 1.5.20 (self, research,
# image-generator; browser when that one is on). Any other type an invoke_subagent names is a custom agent's.
BUILTIN_SUBAGENTS = frozenset({"self", "research", "browser", "image-generator"})
ROOT_NAMES = (".agents", ".agent", "_agents", "_agent")
GLOBAL_ROOT = Path(".gemini") / "config"  # Under the HOME.
MANIFESTS = ("agents.json", "plugins.json")
NAMES_SHOWN = 5  # Of one directory's agents, named in the doctor's line.
UP_LEVELS = 12  # Directories looked at above one that is not in a repository, at most.
# What to do instead, as agy's maintainers say for the standard rate: the default agent, with the instructions as rules or skills.
ADVICE = "改用默认 agent：不加 --agent，指令写进 AGENTS.md、GEMINI.md 或 skills"


def names_agent(argv) -> bool:
    """Whether an agy command line ``argv`` (a list) picks an agent: ``--agent`` (or ``--agent=…``), billed as a custom
    agent's."""
    return any(str(arg) == "--agent" or str(arg).startswith("--agent=") for arg in argv or ())


def custom_subagent(tool, parameters, subagents=None) -> str:
    """The name of the custom agent a ``tool`` call defines (``define_subagent``: its ``Name``) or runs (``invoke_subagent``:
    a type that is not one of BUILTIN_SUBAGENTS); "" for any other call. agy's stream-json gives an invoke_subagent step no
    parameters but its ``subagent_info`` (``subagents``: ``{"subagents": [{"type_name", "role", …}]}``, seen on 1.5.20), so
    the type is its ``TypeName`` parameter or a subagent's ``type_name``, the first custom one. A define_subagent without a
    name says "?" (it is custom whatever its name); an invoke_subagent without a type is agy's own."""
    parameters = parameters if isinstance(parameters, dict) else {}
    if tool == "define_subagent":
        return str(parameters.get("Name") or "").strip() or "?"
    if tool != "invoke_subagent":
        return ""
    listed = (subagents or {}).get("subagents") if isinstance(subagents, dict) else None
    names = [parameters.get("TypeName"), *(one.get("type_name") for one in listed or () if isinstance(one, dict))]
    for name in names:
        name = str(name or "").strip()
        if name and name not in BUILTIN_SUBAGENTS:
            return name
    return ""


def agent_names(folder) -> list:
    """The custom agents in an ``agents/`` directory: ``<name>.md`` and ``<name>/agent.md``, sorted; [] when it cannot be
    read."""
    names = []
    try:
        for entry in Path(folder).iterdir():
            if entry.name.startswith("."):
                continue
            if entry.is_file() and entry.suffix == ".md":
                names.append(entry.stem)
            elif entry.is_dir() and (entry / "agent.md").is_file():
                names.append(entry.name)
    except OSError:
        return []
    return sorted(names)


def in_root(root) -> list:
    """What one customization root ``root`` brings: its custom agents, each plugin's, and its manifests; a line each,
    {path, agents (names), kind: agents|plugin|manifest}."""
    rows = []
    root = Path(root)
    names = agent_names(root / "agents")
    if names:
        rows.append({"path": str(root / "agents"), "agents": names, "kind": "agents"})
    try:
        plugins = sorted(entry for entry in (root / "plugins").iterdir() if entry.is_dir() and not entry.name.startswith("."))
    except OSError:
        plugins = []
    for plugin in plugins:
        names = agent_names(plugin / "agents")
        if names:
            rows.append({"path": str(plugin / "agents"), "agents": names, "kind": "plugin"})
    for name in MANIFESTS:
        if (root / name).is_file():
            rows.append({"path": str(root / name), "agents": [], "kind": "manifest"})
    return rows


def roots_from(directory) -> list:
    """The workspace customization roots a turn that starts in ``directory`` reads: each ROOT_NAMES directory from it up to
    its repository root (the first with a ``.git``), at most UP_LEVELS directories up when there is none."""
    found, here = [], Path(directory)
    for _ in range(UP_LEVELS + 1):
        found += [here / name for name in ROOT_NAMES if (here / name).is_dir()]
        if (here / ".git").exists() or here.parent == here:
            break
        here = here.parent
    return found


def found(home, directories=()) -> list:
    """Where agy on this machine would find a custom agent (``in_root`` rows): ``<home>/.gemini/config`` and the workspace
    roots of each of ``directories`` (``roots_from``), each root once, in that order. [] when there is none."""
    roots, seen, rows = [], set(), []
    if home:
        roots.append(Path(home) / GLOBAL_ROOT)
    for directory in directories:
        if directory:
            roots += roots_from(directory)
    for root in roots:
        try:
            key = root.resolve()
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        rows += in_root(root)
    return rows


def said(row) -> str:
    """One ``found`` row in words: the path and the agents in it (NAMES_SHOWN of them), what a manifest is, or a command
    that picks an agent (``names_agent``, kind ``command``)."""
    if row.get("kind") == "command":
        return f"{row.get('path')} 里 agy 的命令带了 --agent"
    if row.get("kind") == "manifest":
        return f"{row.get('path')}（清单里可能声明了自定义 agent 或插件）"
    names = [str(name) for name in row.get("agents") or ()]
    more = f" 等 {len(names)} 个" if len(names) > NAMES_SHOWN else ""
    return f"{row.get('path')}（{'、'.join(names[:NAMES_SHOWN])}{more}）"
