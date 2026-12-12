"""Optional extension packages: which are enabled, where they are found, the data and features they add.

An extension is a Python package outside covey/. Its ``manifest`` module is plain data (dict, list and str
only, no import of covey): ``HARNESSES`` (name -> the fields of core/roster.py's RosterEntry),
``PROVIDERS`` (a list of dicts with the fields of core/providers.py's Provider), ``RETIRED_PREFIXES`` and
``RETIRED_HARNESSES``, and the small tables the core reads for them: ``WORK_MODES`` (mode id -> [label, hint]) with
``DEFAULT_WORK_MODE`` (core/defaults.py), ``AGENT_DIRS`` (hidden directories an agent keeps in a workspace,
app/artifact_policy.py), ``IGNORED_ENV`` (variable -> [Harness, option], core/ignored_env.py) and ``GATEWAYS`` (name -> the
fields of core/gateways.py's Gateway: model gateways for Codex and dsh); each may be left out.
Two more tables hold what only some deployments have: ``HOOKS`` (hook name -> the dotted name of a module of the
package, imported when the core asks for it: ``hook``, or every package's: ``hooks``; the names are the
``HOOK_NAMES`` below) and ``SETTINGS``
(name -> str, the ``SETTING_NAMES`` and the package's own ``<package>.<name>``: ``setting``). With no extension enabled,
``hook`` is None and ``setting`` the default the caller gives. ``CARD_KINDS`` (card button kind -> label) names the
button kinds the package's cards carry: the Bridge accepts them (app/card_actions.py) and the package's features claim
the clicks. Its optional ``features`` module has ``features(app)``, returning the
feature objects app/unified.py appends to its own; a feature object may also have ``handle_event(ctx, event, owner)``
(a top-level message it takes before the butler and topic routing: True when taken), ``claim(ctx, event, raw,
owner)`` (a card click before the core's controllers: the outcome, or None when it is not its own) and ``close()``
(when the Bridge stops), besides ``threads()`` and ``menu_items()``. The core never names an extension
(docs/architecture.md, 扩展); ``RETIRED_ENV`` names features that were taken out, for their variables.
Standard library only: core/roster.py imports this and an extension's isolated interpreter imports roster.
"""

from __future__ import annotations

import ast
import importlib
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import covey.core.env as cenv

LOG = logging.getLogger(__name__)

ENABLED_ENV = "COVEY_EXTENSIONS"  # Comma-separated package names; set to '' for none.
PATH_ENV = "COVEY_EXTENSION_PATH"  # os.pathsep-separated directories the packages are found in.
ROOT = Path(__file__).resolve().parents[2]
ENABLED_FILE = "extensions/enabled"  # Under the repository root: one package per line, '#' comments.
# Under the data home (COVEY_DATA_HOME): the deployment's own choice over the release's list, kept across deploys and
# written by bin/covey_plugins.py: a line '+package' (or 'package') enables one, '-package' disables one, '#' comments.
CHOICE_FILE = "extensions/enabled"
DEFAULT_DIR = "extensions"
PACKAGE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")
# question_mode replaced live_questions and paused_questions (core/roster.py RosterEntry), both still taken for one release.
HARNESS_FIELDS = {"module", "store", "store_module", "question_mode", "live_questions", "paused_questions", "after", "devices",
                  "butler_rank", "title", "own_access"}
VISIBILITY_VALUES = ("user", "environment", "internal")
# The hooks the core calls: what a module must have is in the file that calls it.
HOOK_NAMES = {
    "proxy_sender": "app/proxy/proxy.py: the 代答 sender (ProxySend, ProxyLogin and the helpers app/proxy/proxy_send.py names)",
    "service_hosting": "service/install.py: other ways to host the Manager (MODES: name -> install(root, args); optional auto_mode() -> a mode name when it applies, for --mode auto)",
    "deploy_check": "service/plugins.py: the package's checks before a deploy, run in the release being deployed (check(harness_config) -> {'problems': [...], 'notes': [...]}; every package's, not only the first)",
    "claude_turn": "backends/claude/bridge.py: context manager around a Claude Code turn (turn(ctx, env, run_id=...) -> (ctx, env); every package's, nested in enabled order, the first outermost)",
    "claude_models": "backends/claude/models.py: models() -> list of backends/claude/models.py catalog_row dicts, added to the "
                     "Claude Harness's model catalog; each slug must start with a prefix the same package's PROVIDERS declare "
                     "for claude (else the row is dropped), and the package's claude_turn runs the chosen model",
    "quota_sources": "core/quota_sources.py: sources(environ) -> list of quota_sources.Source, quota sources the core reads "
                     "like its own (a command, or an https or loopback address with its headers); every package's",
    "agy_models": "backends/agy/models.py: models() -> list of catalog row dicts ({slug, display_name, "
                  "supported_reasoning_levels, default_reasoning_level?}), added to Antigravity's model catalog; each "
                  "slug must start with a prefix the same package's PROVIDERS declare for agy (else the row is "
                  "dropped), and the package's agy_turn runs the chosen model",
    "agy_turn": "backends/agy/bridge.py: context manager around an Antigravity turn on this machine (turn(ctx, env, "
                "run_id=...) -> (env, switch) for account switching, or (ctx, env, switch) / (ctx, env) for a "
                "prefixed provider that rewrites ctx.model/options and injects gateway env; prefixed providers nest "
                "in enabled order and run alongside core agy-accounts.json)",
}
SETTING_NAMES = {
    "web_tenant_domain": "feishu/web_client.py: the Feishu tenant's host name, for the web login",
    "contact_notes": "app/artifact_policy.py: a regex of the paths the 代答 contacts' notes are kept in",
    "contact_notes_hint": "core/proxy.py: what the 代答 prompt says about creating a missing notes directory",
    "contact_notes_dir": "app/proxy/proxy_commands.py: the notes directory under a workdir, with {task} for the task id",
    "invite_url": "app/panels/strangers.py: where a person who writes to someone else's bot gets one of their own",
    "search_rules": "app/prompts.py: optional override lines for scoped searches and stopping commands, one per line, "
                    "replacing DEFAULT_SEARCH_RULES",
    "search_reminder": "app/prompts.py: optional override sentence for resumed-turn search reminder (resume_reminders)",
    "deploy_notes": "app/butler/butler_handoff.py: optional extra deployment notes appended after MEMBER_DEPLOY_RULE and "
                    "DEFAULT_DEPLOY_NOTES; not for a read-only turn",
    "plugin_markets": "core/plugin_market.py: JSON array string of additional static plugin market definitions",
    "legacy_migrations": "service/plugin_migrate.py: JSON string or package-relative JSON path declaring legacy manual paths/skills to migrate",
}
# compat: variables of features that were taken out -> the feature; still set, they are ignored and the Bridge logs one
# line for each (``unused_env``). Paseo (the covey_paseo extension) was taken out.
RETIRED_ENV = {"COVEY_PASEO_FLEET": "Paseo"}
# Package-level rename aliases (old_name -> new_name) and retired packages (old_name -> reason).
# Extensions may also declare PACKAGE_ALIASES and RETIRED_PACKAGES in manifest.py so data-home choices
# migrate or skip retired packages cleanly across upgrades without hardcoding private names in core.
PACKAGE_ALIASES: dict[str, str] = {}
RETIRED_PACKAGES: dict[str, str] = {}
PROVIDER_FIELDS = {"key", "harness", "name", "prefix", "access", "menu", "own_login"}  # own_login: a bool (T786).


class ExtensionError(RuntimeError):
    """An enabled extension that cannot be loaded or collides with the core or another extension."""

    def __init__(self, package: str, message: str):
        super().__init__(f"extension {package!r}: {message}")
        self.package = package


@dataclass(frozen=True)
class Extension:
    package: str
    harnesses: dict
    providers: tuple
    retired_prefixes: dict
    retired_harnesses: dict
    work_modes: dict = field(default_factory=dict)  # mode id -> (label, hint)
    default_work_mode: str = ""
    agent_dirs: tuple = ()
    ignored_env: dict = field(default_factory=dict)  # variable -> (Harness, option or (when on, when off))
    hooks: dict = field(default_factory=dict)  # hook name -> dotted module name
    settings: dict = field(default_factory=dict)  # setting name -> str
    gateways: dict = field(default_factory=dict)  # name -> the fields of core/gateways.py's Gateway
    card_kinds: dict = field(default_factory=dict)  # card button kind -> label
    title: str = ""  # Optional human-readable display name shown in Plugin Center.
    summary: str = ""  # Optional short description shown in Plugin Center and CLI.
    visibility: str = "user"  # "user" (Plugin Center / About), "environment" (visible env adapter, no web toggle), or "internal" (CLI only).
    package_aliases: tuple[tuple[str, str], ...] = ()
    retired_packages: tuple[tuple[str, str], ...] = ()


def _normalize_aliases(raw) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for old, new in raw.items():
        if (isinstance(old, str) and isinstance(new, str) and old != new
                and PACKAGE_NAME.fullmatch(old) and PACKAGE_NAME.fullmatch(new)):
            out[old] = new
    return out


def _normalize_retired(raw) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for pkg, reason in raw.items():
            if isinstance(pkg, str) and PACKAGE_NAME.fullmatch(pkg):
                out[pkg] = str(reason or "").strip()
    elif isinstance(raw, (list, tuple, set, frozenset)):
        for pkg in raw:
            if isinstance(pkg, str) and PACKAGE_NAME.fullmatch(pkg):
                out[pkg] = ""
    return out


def _manifest_compat(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Statically extract literal PACKAGE_ALIASES and RETIRED_PACKAGES from a manifest.py without importing it."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        LOG.debug("skipping unreadable manifest during compat scan (%s): %s", path, exc)
        return {}, {}
    aliases: dict[str, str] = {}
    retired: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            value_node = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            targets = [node.target.id]
            value_node = node.value
        else:
            continue
        for target in targets:
            if target not in ("PACKAGE_ALIASES", "RETIRED_PACKAGES"):
                continue
            try:
                value = ast.literal_eval(value_node)
            except (ValueError, SyntaxError) as exc:
                LOG.debug("skipping non-literal %s in %s: %s", target, path, exc)
                continue
            if target == "PACKAGE_ALIASES":
                aliases.update(_normalize_aliases(value))
            else:
                retired.update(_normalize_retired(value))
    return aliases, retired


def package_compat(environ=None, root: Path = ROOT) -> tuple[dict[str, str], dict[str, str], set[str]]:
    """Return ``(aliases, retired, present_packages)`` merged from core tables and discovered manifest files."""
    aliases = _normalize_aliases(PACKAGE_ALIASES)
    retired = _normalize_retired(RETIRED_PACKAGES)
    present: set[str] = set()
    for directory in search_path(environ, root):
        try:
            children = sorted(Path(directory).iterdir())
        except OSError:
            continue
        for child in children:
            manifest_file = child / "manifest.py"
            if manifest_file.is_file() and PACKAGE_NAME.fullmatch(child.name):
                present.add(child.name)
                ext_aliases, ext_retired = _manifest_compat(manifest_file)
                for old, new in ext_aliases.items():
                    aliases.setdefault(old, new)
                for pkg, reason in ext_retired.items():
                    retired.setdefault(pkg, reason)
    return aliases, retired, present


def resolve_alias(name: str, aliases: dict[str, str]) -> str:
    """Follow ``PACKAGE_ALIASES`` chains safely without looping and return the canonical package name."""
    seen: set[str] = set()
    current = name
    while current in aliases and current not in seen:
        seen.add(current)
        target = aliases[current]
        if not target or not PACKAGE_NAME.fullmatch(target):
            break
        current = target
    return current


def _apply_compat_list(names: list[str], aliases: dict[str, str], retired: dict[str, str],
                       present: set[str], source: str) -> list[str]:
    resolved: list[str] = []
    for raw in names:
        canonical = resolve_alias(raw, aliases)
        if canonical != raw:
            LOG.info("extension %r in %s mapped to %r via PACKAGE_ALIASES", raw, source, canonical)
        if canonical in retired and canonical not in present:
            reason = f" ({retired[canonical]})" if retired[canonical] else ""
            LOG.info("skipping retired extension %r in %s%s", canonical, source, reason)
            continue
        if canonical not in resolved:
            resolved.append(canonical)
    return resolved


def enabled(environ=None, root: Path = ROOT) -> list[str]:
    """The enabled package names, in order, without repeats: ``COVEY_EXTENSIONS`` when set (even to ''), else the
    lines of ``extensions/enabled`` under ``root`` (none when the file is missing) with the data home's choices
    (``choices``) applied: a package it enables comes after the release's, one it disables is left out.
    Renamed packages declared in ``PACKAGE_ALIASES`` map automatically, and retired packages absent from the
    search path are logged and skipped instead of blocking startup or upgrade."""
    environ = os.environ if environ is None else environ
    aliases, retired, present = package_compat(environ, root)
    if cenv.has(ENABLED_ENV, environ):
        raw_names = _names(cenv.get(ENABLED_ENV, "", environ).split(","))
        return _apply_compat_list(raw_names, aliases, retired, present, ENABLED_ENV)
    names = _apply_compat_list(_names(_lines(root / ENABLED_FILE)), aliases, retired, present, str(root / ENABLED_FILE))
    on, off, _ = inspect_choices(environ, root, _compat=(aliases, retired, present))
    return [name for name in names + [n for n in on if n not in names] if name not in off]


def _lines(path: Path) -> list[str]:
    """The lines of ``path`` without their '#' comments, none when it is missing."""
    try:
        return [line.split("#", 1)[0] for line in path.read_text().splitlines()]
    except FileNotFoundError:
        return []


def _names(names) -> list[str]:
    found = []
    for name in (str(n).strip() for n in names):
        if not name:
            continue
        if not PACKAGE_NAME.fullmatch(name):
            raise ExtensionError(name, "not a Python package name")
        if name not in found:
            found.append(name)
    return found


def data_home(environ=None, root: Path = ROOT) -> Path:
    """The data home as core/paths.py ``data_home`` says (``COVEY_DATA_HOME``, ``<data_home>/releases/<rel>`` ->
    ``<data_home>``, else ``<root>-data``), read from ``environ``."""
    environ = os.environ if environ is None else environ
    home = cenv.get("COVEY_DATA_HOME", "", environ).strip()
    if home:
        return Path(home).expanduser().resolve()
    root = Path(root).resolve()
    if (root.parent.name == "releases" and len(root.parents) >= 3
            and ((root / "RELEASE_MANIFEST").is_file() or not (root / ".git").exists())):
        return root.parents[1]
    return root.with_name(root.name + "-data")


def choice_path(environ=None, root: Path = ROOT) -> Path:
    return data_home(environ, root) / CHOICE_FILE


def inspect_choices(environ=None, root: Path = ROOT,
                    _compat: tuple[dict[str, str], dict[str, str], set[str]] | None = None
                    ) -> tuple[list[str], list[str], list[dict[str, str]]]:
    """Return ``(enabled, disabled, migrations)`` from the data home's ``CHOICE_FILE`` with ``PACKAGE_ALIASES``
    mapping and missing ``RETIRED_PACKAGES`` skipping applied."""
    aliases, retired, present = package_compat(environ, root) if _compat is None else _compat
    path = choice_path(environ, root)
    chosen: dict[str, str] = {}
    migrations: list[dict[str, str]] = []
    for line in _lines(path):
        line = line.strip()
        if not line:
            continue
        sign, raw = (line[0], line[1:].strip()) if line[0] in "+-" else ("+", line)
        [raw] = _names([raw]) or [""]
        if not raw:
            continue
        canonical = resolve_alias(raw, aliases)
        if canonical != raw:
            LOG.info("extension choice %s%s in %s mapped to %s%s via PACKAGE_ALIASES", sign, raw, path, sign, canonical)
            migrations.append({"action": "alias", "sign": sign, "from": raw, "to": canonical})
        if canonical in retired and canonical not in present:
            reason = retired[canonical]
            note = f" ({reason})" if reason else ""
            LOG.info("skipping retired extension choice %s%s in %s%s", sign, canonical, path, note)
            migrations.append({"action": "retired", "sign": sign, "package": canonical, "reason": reason})
            continue
        chosen.pop(canonical, None)
        chosen[canonical] = sign
    return ([n for n, s in chosen.items() if s == "+"],
            [n for n, s in chosen.items() if s == "-"],
            migrations)


def choices(environ=None, root: Path = ROOT) -> tuple[list[str], list[str]]:
    """(enabled, disabled) by the data home's CHOICE_FILE, each in its order; a later line about a package
    replaces an earlier one. Both empty when the file is missing."""
    on, off, _ = inspect_choices(environ, root)
    return on, off


def choice_migrations(environ=None, root: Path = ROOT) -> list[dict[str, str]]:
    """Return alias-mapped or retired-skipped entries found in the data home's CHOICE_FILE."""
    _, _, migrations = inspect_choices(environ, root)
    return migrations


def search_path(environ=None, root: Path = ROOT) -> list[str]:
    """The directories the packages are found in: ``COVEY_EXTENSION_PATH``, else ``extensions/`` under ``root``.

    When an entry in ``COVEY_EXTENSION_PATH`` holds packages under ``<entry>/extensions/<pkg>/manifest.py``,
    that ``extensions/`` subdirectory is placed ahead of ``<entry>`` while keeping the root as fallback.
    """
    environ = os.environ if environ is None else environ
    if cenv.has(PATH_ENV, environ):
        expanded: list[str] = []
        seen: set[str] = set()
        for part in cenv.get(PATH_ENV, "", environ).split(os.pathsep):
            if not part:
                continue
            nested = Path(part) / DEFAULT_DIR
            if nested.is_dir() and any(nested.glob("*/manifest.py")):
                nested_str = str(nested)
                if nested_str not in seen:
                    seen.add(nested_str)
                    expanded.append(nested_str)
            if part not in seen:
                seen.add(part)
                expanded.append(part)
        return expanded
    return [str(root / DEFAULT_DIR)]


def package_dirs(environ=None, root: Path = ROOT) -> list[Path]:
    """The directories of the enabled packages that are found on the search path (the tests and tools find an
    extension's own files by them), in the enabled order."""
    found = []
    dirs = search_path(environ, root)
    for package in enabled(environ, root):
        parts = package.split(".")
        matched = next(
            (
                candidate
                for directory in dirs
                for candidate in (Path(directory).joinpath(*parts),)
                if (candidate / "manifest.py").is_file()
            ),
            None,
        )
        if matched is None:
            matched = next(
                (
                    candidate
                    for directory in dirs
                    for candidate in (Path(directory).joinpath(*parts),)
                    if candidate.is_dir()
                ),
                None,
            )
        if matched is not None:
            found.append(matched)
    return found


def prepare_path(directories) -> None:
    """Put ``directories`` in front of sys.path, in their order, each once."""
    for directory in reversed(list(directories)):
        if directory not in sys.path:
            sys.path.insert(0, directory)


def _import(package: str, module: str):
    name = f"{package}.{module}"
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        if error.name == name:
            raise
        raise ExtensionError(package, f"cannot import {name}: {error}") from error
    except Exception as error:
        raise ExtensionError(package, f"cannot import {name}: {type(error).__name__}: {error}") from error


def _mapping(package: str, data, field: str) -> dict:
    if not isinstance(data, dict) or not all(isinstance(k, str) for k in data):
        raise ExtensionError(package, f"manifest {field} must be a dict")
    return dict(data)


def _fields(package: str, entry, allowed: set, what: str) -> dict:
    if not isinstance(entry, dict) or set(entry) - allowed:
        raise ExtensionError(package, f"{what} must be a dict with the fields {sorted(allowed)}, got {entry!r}")
    return dict(entry)


def read(package: str) -> Extension:
    """``package``'s manifest, checked for shape (not yet for collisions: core/roster.py, core/providers.py)."""
    try:
        manifest = _import(package, "manifest")
    except ModuleNotFoundError as error:
        raise ExtensionError(package, f"has no manifest module ({error})") from error
    harnesses = _mapping(package, getattr(manifest, "HARNESSES", {}), "HARNESSES")
    for name, fields in harnesses.items():
        _fields(package, fields, HARNESS_FIELDS, f"HARNESSES[{name!r}]")
        if not isinstance(fields.get("module"), str) or not isinstance(fields.get("store"), str):
            raise ExtensionError(package, f"HARNESSES[{name!r}] needs the strings module and store")
        for opt_text in ("title", "own_access"):
            if opt_text in fields and not isinstance(fields[opt_text], str):
                raise ExtensionError(package, f"HARNESSES[{name!r}].{opt_text} must be a string")
    providers = getattr(manifest, "PROVIDERS", [])
    if not isinstance(providers, (list, tuple)):
        raise ExtensionError(package, "manifest PROVIDERS must be a list")
    providers = tuple(_fields(package, p, PROVIDER_FIELDS, "a PROVIDERS item") for p in providers)
    for provider in providers:
        if not all(isinstance(provider.get(k), str) for k in ("key", "harness", "name", "prefix", "access")):
            raise ExtensionError(package, f"a PROVIDERS item needs the strings key, harness, name, prefix, "
                                          f"access, got {provider!r}")
        if not isinstance(provider.get("own_login", False), bool):
            raise ExtensionError(package, f"a PROVIDERS item's own_login is true or false, got {provider!r}")
    modes = _mapping(package, getattr(manifest, "WORK_MODES", {}), "WORK_MODES")
    if not all(isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(t, str) for t in v)
               for v in modes.values()):
        raise ExtensionError(package, "manifest WORK_MODES must map a mode id to [label, hint]")
    default_mode = getattr(manifest, "DEFAULT_WORK_MODE", "")
    agent_dirs = getattr(manifest, "AGENT_DIRS", ())
    if not isinstance(default_mode, str) or (default_mode and default_mode not in modes):
        raise ExtensionError(package, "manifest DEFAULT_WORK_MODE must be one of WORK_MODES")
    if not isinstance(agent_dirs, (list, tuple)) or not all(isinstance(d, str) for d in agent_dirs):
        raise ExtensionError(package, "manifest AGENT_DIRS must be a list of names")
    ignored = _mapping(package, getattr(manifest, "IGNORED_ENV", {}), "IGNORED_ENV")
    if not all(isinstance(v, (list, tuple)) and len(v) == 2 for v in ignored.values()):
        raise ExtensionError(package, "manifest IGNORED_ENV must map a variable to [Harness, option]")
    hooks = _mapping(package, getattr(manifest, "HOOKS", {}), "HOOKS")
    settings = _mapping(package, getattr(manifest, "SETTINGS", {}), "SETTINGS")
    if set(hooks) - set(HOOK_NAMES) or not all(isinstance(v, str) for v in hooks.values()):
        raise ExtensionError(package, f"manifest HOOKS must map names of {sorted(HOOK_NAMES)} to module names")
    if any(name not in SETTING_NAMES and not name.startswith(package + ".") for name in settings) or not all(isinstance(v, str) for v in settings.values()):
        raise ExtensionError(package, f"manifest SETTINGS must map names of {sorted(SETTING_NAMES)} "
                                      f"or '{package}.<name>' to strings")
    kinds = _mapping(package, getattr(manifest, "CARD_KINDS", {}), "CARD_KINDS")
    if not all(isinstance(v, str) for v in kinds.values()):
        raise ExtensionError(package, "manifest CARD_KINDS must map a button kind to its label")
    title = getattr(manifest, "TITLE", "")
    if not isinstance(title, str):
        raise ExtensionError(package, "manifest TITLE must be a string")
    summary = getattr(manifest, "SUMMARY", "")
    if not isinstance(summary, str):
        raise ExtensionError(package, "manifest SUMMARY must be a string")
    visibility = getattr(manifest, "VISIBILITY", "user")
    if not isinstance(visibility, str) or visibility not in VISIBILITY_VALUES:
        raise ExtensionError(package, f"manifest VISIBILITY must be one of {list(VISIBILITY_VALUES)}, got {visibility!r}")
    raw_aliases = _mapping(package, getattr(manifest, "PACKAGE_ALIASES", {}), "PACKAGE_ALIASES")
    for old_pkg, new_pkg in raw_aliases.items():
        if not PACKAGE_NAME.fullmatch(old_pkg) or not isinstance(new_pkg, str) or not PACKAGE_NAME.fullmatch(new_pkg) or old_pkg == new_pkg:
            raise ExtensionError(package, f"manifest PACKAGE_ALIASES must map distinct valid package names, got {old_pkg!r}: {new_pkg!r}")
    raw_retired = getattr(manifest, "RETIRED_PACKAGES", ())
    retired_pairs: list[tuple[str, str]] = []
    if isinstance(raw_retired, dict):
        for old_pkg, reason in sorted(raw_retired.items()):
            if not isinstance(old_pkg, str) or not PACKAGE_NAME.fullmatch(old_pkg) or not isinstance(reason, str):
                raise ExtensionError(package, f"manifest RETIRED_PACKAGES must map valid package names to strings, got {old_pkg!r}: {reason!r}")
            retired_pairs.append((old_pkg, reason.strip()))
    elif isinstance(raw_retired, (list, tuple, set, frozenset)):
        for old_pkg in sorted(raw_retired, key=str):
            if not isinstance(old_pkg, str) or not PACKAGE_NAME.fullmatch(old_pkg):
                raise ExtensionError(package, f"manifest RETIRED_PACKAGES must contain valid package names, got {old_pkg!r}")
            retired_pairs.append((old_pkg, ""))
    else:
        raise ExtensionError(package, "manifest RETIRED_PACKAGES must be a dict, list, tuple or set of package names")
    return Extension(package, harnesses, providers,
                     _mapping(package, getattr(manifest, "RETIRED_PREFIXES", {}), "RETIRED_PREFIXES"),
                     _mapping(package, getattr(manifest, "RETIRED_HARNESSES", {}), "RETIRED_HARNESSES"),
                     {k: tuple(v) for k, v in modes.items()}, default_mode, tuple(agent_dirs),
                     {k: (v[0], tuple(v[1]) if isinstance(v[1], (list, tuple)) else v[1]) for k, v in ignored.items()},
                     hooks, settings, _mapping(package, getattr(manifest, "GATEWAYS", {}), "GATEWAYS"), kinds,
                     title.strip(), summary.strip(), visibility,
                     tuple(sorted(raw_aliases.items())), tuple(retired_pairs))


def load(environ=None, root: Path = ROOT) -> tuple[Extension, ...]:
    """The manifests of the enabled packages (uncached: ``manifests``). Importing one that is enabled but cannot be
    imported raises ExtensionError, so a Bridge with a broken extension does not start."""
    packages = enabled(environ, root)
    if not packages:
        return ()
    prepare_path(search_path(environ, root))
    return tuple(read(package) for package in packages)


@cache
def manifests() -> tuple[Extension, ...]:
    return load()


def features(app) -> list:
    """The feature objects of the enabled packages that have a ``features`` module: ``features(app)`` of each."""
    found = []
    for extension in manifests():
        try:
            module = _import(extension.package, "features")
        except ModuleNotFoundError as error:
            if error.name == f"{extension.package}.features":
                continue
            raise
        try:
            found += list(module.features(app))
        except Exception as error:
            raise ExtensionError(extension.package, f"features(app) failed: {type(error).__name__}: {error}") from error
    return found


def work_modes() -> tuple[dict, str]:
    """(mode id -> (label, hint), the default mode id) of the enabled packages, the first default winning."""
    modes, default = {}, ""
    for extension in manifests():
        modes.update(extension.work_modes)
        default = default or extension.default_work_mode
    return modes, default


def agent_dirs() -> frozenset:
    """The hidden directory names the enabled packages' agents keep in a workspace."""
    return frozenset(name for extension in manifests() for name in extension.agent_dirs)


def ignored_env() -> dict:
    """The enabled packages' ignored variables, merged into core/ignored_env.py's table."""
    return {name: value for extension in manifests() for name, value in extension.ignored_env.items()}


def card_kinds() -> dict:
    """The enabled packages' card button kinds (kind -> label), added to app/card_actions.py's table."""
    return {kind: label for extension in manifests() for kind, label in extension.card_kinds.items()}


def unused_env(environ=None) -> list[str]:
    """One line for each ``RETIRED_ENV`` variable that is still set."""
    environ = os.environ if environ is None else environ
    return [f"{name} is set but {feature} was taken out: ignored (remove it from the service's environment)"
            for name, feature in RETIRED_ENV.items() if cenv.get(name, "", environ).strip()]


def import_hook(extension: Extension, name: str):
    """The module of hook ``name`` of ``extension``; ExtensionError, with the package and the module, when it does not import."""
    module = extension.hooks[name]
    try:
        return importlib.import_module(module)
    except Exception as error:
        raise ExtensionError(extension.package, f"cannot import hook {name} ({module}): "
                                                f"{type(error).__name__}: {error}") from error


def import_problems(extension: Extension) -> list[str]:
    """What of ``extension`` does not import, one line each: every hook module its manifest names and its ``features``
    module when it has one. Only imported, nothing called: a hook is imported when the core
    first asks for it, so without this a broken one passes a deploy's check and fails the first turn that uses it
    (service/plugins.py ``deploy_check``)."""
    problems = []
    for name in extension.hooks:
        try:
            import_hook(extension, name)
        except ExtensionError as error:
            problems.append(str(error).split(": ", 1)[-1])
    try:
        _import(extension.package, "features")
    except ModuleNotFoundError as error:
        if error.name != f"{extension.package}.features":
            problems.append(f"cannot import {extension.package}.features: {error}")
    except ExtensionError as error:
        problems.append(str(error).split(": ", 1)[-1])
    return problems


def hook_module(package: str, name: str):
    """The module of hook ``name`` of the enabled package ``package``."""
    for extension in manifests():
        if extension.package == package and name in extension.hooks:
            return import_hook(extension, name)
    raise KeyError((package, name))


def hook(name: str):
    """The module of hook ``name`` from the first enabled package that has it, or None."""
    if name not in HOOK_NAMES:
        raise KeyError(name)
    for extension in manifests():
        if name in extension.hooks:
            return import_hook(extension, name)
    return None


def hooks(name: str) -> list[tuple[str, object]]:
    """(package, module) of hook ``name`` for every enabled package that has it, in order; for the hooks each package
    answers for itself (``deploy_check``)."""
    if name not in HOOK_NAMES:
        raise KeyError(name)
    return [(extension.package, import_hook(extension, name)) for extension in manifests() if name in extension.hooks]


def setting(name: str, default: str = "") -> str:
    """The value of setting ``name`` from the first enabled package that sets it, else ``default``."""
    if name not in SETTING_NAMES and "." not in name:
        raise KeyError(name)
    for extension in manifests():
        if name in extension.settings:
            return extension.settings[name]
    return default
