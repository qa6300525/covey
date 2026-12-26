"""agy's private home for one turn that takes a topic's own conversation store, the Bridge's tools
(``options["mcp_config"]``, the butler's) or the rules at system level (an ordinary topic's, ``rules``).

agy reads its MCP servers from ``~/.gemini/config/mcp_config.json`` alone (and from its plugins): ``--settings``
refuses ``mcpServers`` and no flag names another file; it has no system prompt flag either, and puts
``~/.gemini/GEMINI.md`` (and ``~/.gemini/config/GEMINI.md``) in its system prompt as the user's rules, read again by
each process. A turn therefore runs with ``HOME`` a directory of its own under ``<state>/tmp/agy-home-*`` (owner-only,
removed when the turn ends) in which every entry of the real home is a symbolic link to it, ``.gemini`` and its
``config`` too but for ``config/mcp_config.json`` and ``GEMINI.md``: those are this turn's, the owner's own servers
(when the file reads as JSON) with the Bridge's beside them, and the owner's own GEMINI.md with the rules after it;
what of the rules does not fit ``RULES_BYTES`` beside the owner's own (agy cuts a rules file at 24,000 bytes, by lines)
goes to ``config/GEMINI.md`` after the owner's own there, and past both the log states how many bytes agy cuts.

Each Bridge server waits for its tools longer than core/butler_requests.py waits for an answer (``TOOL_SECONDS``).
Its tools stay lazy (no ``tools.<name>.eager``): agy drops and disables any eager MCP tool whose schema exceeds its
per-tool context budget (such as ``project_topic_start``, ``project_checklist`` and ``topic_start``), leaving the
model unable to see or invoke it. When left lazy, agy exposes every Bridge tool under ``Lazy:``, writes its full JSON
schema to ``<appDataDir>/mcp/<server>/<tool>.json``, and allows the model to read the schema and call it even under
``READ_ONLY_SETTINGS``.

A topic's conversations are its own (T1167). agy keeps them in ``~/.gemini/antigravity-cli/conversations/<id>.db``, and
an agy that runs through an LLM gateway (``AGY_LLM_GATEWAY_URL``; 1.5.20 and 1.5.21) goes on, as it starts, with each
conversation there it takes for one a server restart cut short ("Resuming N conversation(s) interrupted by server
restart"): one another agy process is running at that moment is such a conversation too. So a turn with a topic
(``key``) runs with the topic's own ``antigravity-cli`` under ``~/.gemini/covey-agy-topics/`` (``store``): ``OWN`` is
the topic's (its conversations, ``presence/``, and the summaries agy lists them from), and every other entry of its
HOME's ``antigravity-cli`` (the login, the logs, ``brain/``, the caches) is a link to it, made again at each turn
(``sync``). A conversation the topic resumes that is still in the shared directory is moved into the topic's first
(``adopt``). A turn without a topic keeps the whole directory as before.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import time

from covey.core import env as cenv
from covey.core.attachments import MEDIA_DIR
from covey.core.file_lock import open_lock
from covey.core.harness import CONSULT, LEAD, READ, TOOL_LIMIT
from covey.core.paths import entry_script
from covey.core.process import device_of
from covey.core.state import ensure_private_dir

TOOL_SECONDS = 150  # Above core/butler_requests.py's 120 seconds.
GEMINI, CONFIG, MCP_FILE, RULES_FILE, HOOKS_FILE = ".gemini", "config", "mcp_config.json", "GEMINI.md", "hooks.json"
CONSULT_HOOK = Path(__file__).with_name("consult_hook.py")
CONSULT_NAME = "covey-consult"  # consult_hook.py HOOK_NAME.
# agy's own state (its conversations) under ~/.gemini: made in the real home when it is not there yet, so a first turn's
# conversation goes through the link to where the next turn finds it, not into the private home that goes with the turn.
STATE_DIR = "antigravity-cli"
# Of STATE_DIR, what a topic keeps for itself (the module's docstring), never a link: its conversations, which processes
# have them open, its MCP lazy-schema cache (never shared across topics or left stale across turns), and the summaries agy
# lists them from.
OWN_DIRS = ("conversations", "presence", "mcp")
OWN = (*OWN_DIRS, "conversation_summaries.db", "conversation_summaries.db-wal", "conversation_summaries.db-shm",
       "conversation_summaries.db-journal", "jetbox_summaries_proto.pb")
STORES = "covey-agy-topics"  # Under the real ~/.gemini: a topic's antigravity-cli each (``store``).
# Beside a conversation's database: what SQLite keeps with it (moved first, so a database is never without its journal).
DB_PARTS = ("-wal", "-shm", "")
RULES_BYTES = 23000  # Of one rules file: agy 1.5.18 cuts one at 24000 bytes, by lines.
EAGER_ENV = "COVEY_AGY_EAGER_BYTES"
TRIM_SKILLS_ENV = "COVEY_AGY_TRIM_SKILLS"
AGENTS_DIR = ".agents"
PICO_PLUGIN_PREFIX = "pico-"
_UNITY_MARKERS = ("ProjectSettings/ProjectVersion.txt", "vibelab.yaml", ".pico-cli.json", "pico.json")
# Domain-specific skills skipped on non-Unity workspaces when COVEY_AGY_TRIM_SKILLS=1 to cut cold-start tokens.
_UNITY_SKILL_NAMES = frozenset({
    "build-gtk", "build-live-game", "build-multiplayer-game", "configure-2d-pixel-perfect",
    "craft-game-floors", "create-2d-physics", "create-tile-palette-or-rule-tiles", "create-ui",
    "create-xr", "fix-3d-physics-collisions", "generate-editor-search-query",
    "implement-in-app-purchases", "import-and-optimize-cad-models", "initialize-ai-navigation",
    "instrument-game-telemetry", "levelplay-unity-integration", "light-scene",
    "localize-unity-project", "manage-cloud-build", "manage-sprite-atlas", "migrate-birp-to-urp",
    "new-unity-project", "optimize-audio", "optimize-text-mesh-pro", "optimize-web",
    "project-auditor-fixes", "route-audio-to-mixer-groups", "setup-vivox-voice-chat",
    "shader-graph-create-custom-node", "sprite-editor", "sprite-segment-3x3grid",
    "transform-cli", "unity-cli", "unity-package-management", "unity-pipeline",
    "urp-postprocessing", "validate-urp-render-graph-renderer-feature",
})
_MEDIA_SKILL_NAMES = frozenset({
    "character-design", "generate-image-by-seedream", "generate-video-by-seedance",
    "jimeng-skill", "nano-banana-pro", "novel-reader", "novel-to-video",
    "storyboard-prompt-generator", "storyboard-to-seedance-prompt", "text-storyboard",
})


def workspace_needs_pico_plugins(workdir) -> bool:
    """Whether ``workdir`` shows PICO/Unity project markers (or explicit workspace plugin config).
    Ordinary non-PICO workspaces skip inheriting heavy PICO plugins (graphify/unity-mcp) per AGY turn."""
    if not workdir:
        return False
    root = Path(workdir)
    try:
        if not root.is_dir():
            return False
        if any((root / marker).exists() for marker in _UNITY_MARKERS):
            return True
        if (root / "Assets").is_dir() and (root / "Packages" / "manifest.json").is_file():
            return True
        if (root / ".gemini" / "config" / "plugins").is_dir():
            return True
        gradle_files = (
            "settings.gradle", "settings.gradle.kts",
            "build.gradle", "build.gradle.kts",
            "app/build.gradle", "app/build.gradle.kts",
        )
        for gradle in gradle_files:
            path = root / gradle
            if path.is_file():
                with path.open("r", encoding="utf-8", errors="ignore") as handle:
                    text = handle.read(8192).lower()
                if "picoxr" in text or "pico.spatial" in text or "com.pico" in text:
                    return True
    except OSError:
        return False
    return False


def agy_servers(config, env=None, *, timeouts: dict[str, int] | None = None) -> dict:
    """``config`` (an --mcp-config: {"mcpServers": {name: {command, args, env}}}) as agy's mcp_config.json entries.
    Bridge tools are left lazy (no ``tools.<name>.eager``) so agy never drops large schemas under its eager budget.
    Custom timeouts apply only to servers explicitly named in ``timeouts``; ordinary MCP servers always use TOOL_SECONDS."""
    servers = {}
    for name, server in ((config or {}).get("mcpServers") or {}).items():
        override = (timeouts or {}).get(name)
        timeout_s = (int(override) if not isinstance(override, bool) and isinstance(override, (int, float))
                     and override > 0 else TOOL_SECONDS)
        servers[name] = {
            "command": server["command"],
            "args": list(server.get("args") or ()),
            "env": dict(server.get("env") or {}),
            "timeoutSeconds": timeout_s,
        }
    return servers


def linked(source: Path, target: Path, *keep: str) -> None:
    """``target`` (made, empty) with a link to every entry of ``source`` but those named ``keep``."""
    try:
        entries = list(os.scandir(source))
    except OSError:
        return  # No such directory yet: agy makes what it needs in the private one.
    for entry in entries:
        if entry.name not in keep:
            os.symlink(entry.path, target / entry.name)


def create(path: Path, text: str) -> None:
    """A new owner-only file ``path`` holding ``text``."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


write_private = create


def joined_rules(owners: str, rules: str) -> str:
    """A rules file of the private home: the owner's own, then Covey's."""
    return "\n\n".join(part for part in (owners, rules) if part)


def rules_parts(rules: str, owners: str = "") -> tuple[str, str]:
    """``rules`` as (what fits ``GEMINI.md`` after ``owners``, the owner's own there, within ``RULES_BYTES``; the rest for
    ``config/GEMINI.md``), cut between lines. ('', all of it) when the owner's own leaves no room."""
    head, size = [], len(joined_rules(owners, " ").encode("utf-8")) - 1
    lines = str(rules or "").splitlines(keepends=True)
    for index, line in enumerate(lines):
        size += len(line.encode("utf-8"))
        if size > RULES_BYTES:
            return "".join(head), "".join(lines[index:])
        head.append(line)
    return "".join(head), ""


def write_consult_hooks(home: Path) -> None:
    """A 协作 ask's scratch home (core/agy_home.py ScratchHome, no hook of the owner's): ``config/hooks.json`` with
    consult_hook.py as its one PreToolUse hook, the allow list of reading tools. Raises OSError when it cannot be written:
    the turn must not run without it."""
    config = Path(home) / GEMINI / CONFIG
    config.mkdir(parents=True, mode=0o700, exist_ok=True)
    command = " ".join(shlex.quote(str(part)) for part in (sys.executable, "-I", "-B", CONSULT_HOOK))
    data = {CONSULT_NAME: {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "timeout": 10, "command": command}]}]}}
    create(config / HOOKS_FILE, json.dumps(data, ensure_ascii=False, indent=2))


def write_scratch_rules(home: Path, rules: str) -> None:
    """Write a council guest turn's rules into its clean ScratchHome (``.gemini/GEMINI.md`` and ``.gemini/config/GEMINI.md``
    when split across ``RULES_BYTES``), without inheriting any of the owner's MCP servers, plugins, hooks or global rules."""
    first, rest = rules_parts(rules)
    if first:
        gemini = Path(home) / GEMINI
        gemini.mkdir(parents=True, mode=0o700, exist_ok=True)
        create(gemini / RULES_FILE, first.rstrip("\n") + "\n")
    if rest:
        config = Path(home) / GEMINI / CONFIG
        config.mkdir(parents=True, mode=0o700, exist_ok=True)
        rest_text = rest.rstrip("\n") + "\n"
        over = len(rest_text.encode("utf-8")) - RULES_BYTES
        if over > 0:
            logging.getLogger(__name__).warning(
                "agy rules: %s/%s is %d bytes past %d and agy cuts its end",
                CONFIG, RULES_FILE, over, RULES_BYTES)
        create(config / RULES_FILE, rest_text)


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


class PrivateHome:
    """``with PrivateHome(state_dir, home, config, env, key, rules) as path``: the turn's HOME, removed on the way out.
    ``home`` is the real one, ``config`` the turn's --mcp-config (None: none), ``env`` the turn's environment (the
    servers start with it), ``key`` the topic whose turns share the name (``home_name``; "": a name of its own),
    ``rules`` the text for GEMINI.md ("": the owner's file as it is). ``note``: why the owner's own servers are not
    there, "" when they are (or there are none). ``conversation``: the one the turn resumes ('' a new one), moved into
    the topic's store when it is not there yet (``adopt``)."""

    def __init__(self, state_dir, home, config, env, key="", rules="", budget=None, *, name_home=None,
                 conversation="", hooks=None, isolated_mcp: bool = False, extra_files=None, server_timeouts=None,
                 workdir=None):
        self.state_dir, self.home, self.config, self.env = Path(state_dir), Path(home), config, env
        self.name_home = Path(name_home) if name_home else self.home
        self.key = str(key or "")
        self.rules = str(rules or "")
        self.budget = budget
        self.conversation = str(conversation or "")
        self.hooks = hooks
        self.isolated_mcp = bool(isolated_mcp)
        self.extra_files = extra_files
        self.server_timeouts = dict(server_timeouts) if isinstance(server_timeouts, dict) else None
        self.workdir = Path(workdir) if workdir else None
        self.path = None
        self.lock = None  # The descriptor that holds the topic's name while the turn runs.
        self.stored = None
        self.note = ""
        self.listed = {}
        self.required_servers: tuple[str, ...] = ()
        self.mcp_started_at: float = 0.0
        self.mcp_isolated_dir: Path | None = None

    def claim(self, tmp: Path):
        """The topic's home, made empty, with its lock held; None without a key or when another turn holds it."""
        if not self.key:
            return None
        name = home_name(self.key, self.name_home)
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

    def __enter__(self) -> Path:
        tmp = self.state_dir / "tmp"
        ensure_private_dir(tmp)
        self.path = self.claim(tmp) or Path(tempfile.mkdtemp(prefix="agy-home-", dir=str(tmp)))  # mkdtemp is 0700.
        try:
            real = self.home / GEMINI
            try:
                (real / STATE_DIR).mkdir(parents=True, mode=0o700, exist_ok=True)
            except OSError:
                pass  # A home that cannot take it: agy makes it where it can, as before.
            own_rules = self._read_rules(real / RULES_FILE) if self.rules else ""
            first, rest = rules_parts(self.rules, own_rules)
            skipped_plugins = self._skipped_plugins(real / CONFIG / "plugins")
            skipped_skills = self._skipped_skills(self.home / AGENTS_DIR / "skills")
            need_config = bool(self.config or rest or self.hooks or self.extra_files
                               or self.isolated_mcp or skipped_plugins)
            linked(self.home, self.path, GEMINI, *([AGENTS_DIR] if skipped_skills else []))
            if skipped_skills and (self.home / AGENTS_DIR).is_dir():
                agents_dst = self.path / AGENTS_DIR
                agents_dst.mkdir(mode=0o700)
                linked(self.home / AGENTS_DIR, agents_dst, "skills")
                skills_dst = agents_dst / "skills"
                skills_dst.mkdir(mode=0o700)
                linked(self.home / AGENTS_DIR / "skills", skills_dst, *skipped_skills)
            (self.path / GEMINI).mkdir(mode=0o700)
            self.stored = self.topic_store()
            linked(real, self.path / GEMINI,
                   *([CONFIG] if need_config else []),
                   *([RULES_FILE] if first else []),
                   *([STATE_DIR] if self.stored else []))
            if self.stored:
                self.sync(real / STATE_DIR)
                os.symlink(self.stored, self.path / GEMINI / STATE_DIR)
            if need_config:
                cfg_dir = self.path / GEMINI / CONFIG
                cfg_dir.mkdir(mode=0o700)
                extras = self.extra_files(self.path, cfg_dir) if callable(self.extra_files) else (self.extra_files or {})
                skip_cfg = [
                    *([MCP_FILE] if (self.config or self.isolated_mcp) else []),
                    *([RULES_FILE] if rest else []),
                    *([HOOKS_FILE] if self.hooks else []),
                    *(["plugins"] if (self.isolated_mcp or skipped_plugins) else []),
                    *(["skills", "rules"] if self.isolated_mcp else []),
                    *list(extras.keys()),
                ]
                linked(real / CONFIG, cfg_dir, *skip_cfg)
                if skipped_plugins and not self.isolated_mcp:
                    plugins_dir = cfg_dir / "plugins"
                    plugins_dir.mkdir(mode=0o700)
                    linked(real / CONFIG / "plugins", plugins_dir, *skipped_plugins)
                for fname, content in extras.items():
                    create(cfg_dir / fname, content)
                resolved_config = self.config(self.path, cfg_dir) if callable(self.config) else self.config
                if resolved_config or self.isolated_mcp:
                    injected = agy_servers(resolved_config, self.env, timeouts=self.server_timeouts)
                    self.required_servers = tuple(sorted(injected.keys()))
                    own = {} if self.isolated_mcp else self.owner_servers(real / CONFIG / MCP_FILE)
                    data = {"mcpServers": {**own, **injected}}
                    create(cfg_dir / MCP_FILE, json.dumps(data, ensure_ascii=False, indent=2))
                    if self.required_servers:
                        self.mcp_started_at = time.time()
                        self._clean_injected_mcp_schemas()
                if self.hooks:
                    resolved_hooks = self.hooks(self.path, cfg_dir) if callable(self.hooks) else self.hooks
                    create(cfg_dir / HOOKS_FILE, json.dumps(resolved_hooks, ensure_ascii=False, indent=2))
            if first:
                create(self.path / GEMINI / RULES_FILE, joined_rules(own_rules, first))
            if rest:
                own_cfg_rules = self._read_rules(real / CONFIG / RULES_FILE)
                text = joined_rules(own_cfg_rules, rest)
                over = len(text.encode("utf-8")) - RULES_BYTES
                if over > 0:
                    logging.getLogger(__name__).warning(
                        "agy rules: %s/%s is %d bytes past %d and agy cuts its end; the owner's own rules files leave too little room",
                        CONFIG, RULES_FILE, over, RULES_BYTES)
                create(self.path / GEMINI / CONFIG / RULES_FILE, text)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self.path

    def _skipped_skills(self, skills_root: Path) -> tuple[str, ...]:
        """Return non-applicable domain skill directory names to skip when COVEY_AGY_TRIM_SKILLS=1."""
        if str(cenv.get(TRIM_SKILLS_ENV, "") or "").strip() != "1":
            return ()
        if self.isolated_mcp or self.workdir is None or workspace_needs_pico_plugins(self.workdir):
            return ()
        skip_set = _UNITY_SKILL_NAMES | _MEDIA_SKILL_NAMES
        try:
            return tuple(entry.name for entry in os.scandir(skills_root) if entry.name in skip_set)
        except OSError:
            return ()

    def _skipped_plugins(self, plugins_root: Path) -> tuple[str, ...]:
        """Return heavy PICO plugin names to skip when this turn's workspace has no PICO/Unity markers."""
        if self.isolated_mcp or self.workdir is None or workspace_needs_pico_plugins(self.workdir):
            return ()
        try:
            return tuple(
                entry.name
                for entry in os.scandir(plugins_root)
                if entry.name == "pico-general-agentic-tools" or entry.name.startswith(PICO_PLUGIN_PREFIX)
            )
        except OSError:
            return ()

    @staticmethod
    def _read_rules(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeDecodeError):
            return ""

    def topic_store(self):
        """The topic's store (``store``, ``OWN_DIRS`` made in it, the turn's ``conversation`` moved in when it was still
        in the shared directory); None without a topic, or when it cannot be made: the turn shares agy's directory as
        before, ``note`` says why."""
        if not self.key:
            return None
        path = store(self.key, self.name_home)
        try:
            for name in OWN_DIRS:
                target = path / name
                if os.path.islink(target):
                    os.unlink(target)
                private_dirs(target, self.name_home)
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

    def _clean_injected_mcp_schemas(self) -> None:
        """Clear stale per-server lazy schema directories in the topic's own ``mcp/`` before launch.

        Only runs when the topic owns ``self.stored`` AND holds ``self.lock`` (never if another turn
        holds the topic lock), and only touches Covey-injected servers (e.g. ``bridge``, ``win_exec``),
        never the owner's shared ``~/.gemini``. This prevents a turn whose MCP server failed to mount
        from reading stale ``mcp/<server>/*.json`` schemas left behind by an earlier turn.
        """
        if self.stored is None or self.lock is None or not self.required_servers:
            return
        mcp_root = self.stored / "mcp"
        if os.path.islink(mcp_root):
            return
        self.mcp_isolated_dir = mcp_root
        for server in self.required_servers:
            if not server or "/" in server or "\\" in server or server in (".", ".."):
                continue
            target = mcp_root / server
            try:
                if os.path.islink(target) or target.is_file():
                    os.unlink(target)
                elif target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
            except OSError:
                pass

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
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)  # Links are removed, never followed.
            self.path = None
        if self.lock is not None:  # After the removal: the next turn of the topic makes it again.
            os.close(self.lock)
            self.lock = None


_READ_ONLY_LIMITS = (LEAD, READ, CONSULT)


def attachments_out_of_reach(ctx) -> Path | None:
    """The topic's incoming_media (the files sent to it and the words a hand-on kept whole, core/attachments.py) when a turn on
    this machine cannot read it: agy's file tools stop at the workspace, its commands are refused (READ_ONLY_SETTINGS) or
    skipped, and the folder is outside the workdir (a lead that works in a repository, a data root of its own). None for any
    other: a turn that runs commands reads it as it reads any file, a consult turn has OUTSIDE."""
    options = getattr(ctx, "options", None) or {}
    limit = options.get(TOOL_LIMIT)
    if device_of(ctx) or limit == CONSULT or options.get("council_read_only"):
        return None
    if getattr(ctx, "skip_permissions", False) and limit not in _READ_ONLY_LIMITS:
        return None
    topic, workdir, state_dir = (
        str(getattr(ctx, "topic_id", "") or ""),
        getattr(ctx, "workdir", None),
        getattr(ctx, "state_dir", None),
    )
    if not topic or not workdir or not state_dir or "/" in topic or "\\" in topic or topic in (".", ".."):
        return None
    media = Path(state_dir).absolute() / "topics" / topic / MEDIA_DIR
    try:
        return media if not media.resolve().is_relative_to(Path(workdir).resolve()) else None
    except (OSError, RuntimeError, ValueError):
        return None


def workspace_server(ctx) -> dict:
    """When a turn's attachments are out of its reach (``attachments_out_of_reach``), a read-only ``bridge_workspace``
    MCP server scoped solely to that topic's ``incoming_media`` folder; {} otherwise. agy's own reach stays as it was:
    no ``allowNonWorkspaceAccess``."""
    media = attachments_out_of_reach(ctx)
    if media is None:
        return {}
    return {"command": sys.executable, "args": ["-B", str(entry_script("covey_workspace_reader.py")), "--extra-root", str(media)]}


def home_config(ctx) -> dict | None:
    """The --mcp-config of a turn's private home: existing ``options['mcp_config']`` plus ``bridge_workspace`` when this
    turn's attachments are out of reach (``workspace_server``); None when there are none."""
    base = (getattr(ctx, "options", None) or {}).get("mcp_config")
    servers = dict((base or {}).get("mcpServers") or {})
    workspace = workspace_server(ctx)
    if workspace and "bridge_workspace" not in servers:
        servers["bridge_workspace"] = workspace
    if not servers:
        return None
    return {**(base or {}), "mcpServers": servers}
