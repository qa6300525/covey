"""agy's private home for one turn that takes the Bridge's tools (``options["mcp_config"]``, the butler's) or the rules
at system level (an ordinary topic's, ``rules``).

agy reads its MCP servers from ``~/.gemini/config/mcp_config.json`` alone (and from its plugins): ``--settings``
refuses ``mcpServers`` and no flag names another file; it has no system prompt flag either, and puts
``~/.gemini/GEMINI.md`` in its system prompt as the user's rules, read again by each process. A turn with tools or rules
therefore runs with ``HOME`` a directory of its own under ``<state>/tmp/agy-home-*`` (owner-only, removed when the turn
ends) in which every entry of the real home is a symbolic link to it, ``.gemini`` and its ``config`` too but for
``config/mcp_config.json`` and ``GEMINI.md``: those are this turn's, the owner's own servers (when the file reads as
JSON) with the Bridge's beside them, and the owner's own GEMINI.md with the rules after it. The login, the
conversations and everything else agy or a command writes go through the links to where they always are; only a new
file at the top of the home (or of those two directories) stays in the private one and goes with it.

Each Bridge server waits for its tools longer than core/butler_requests.py waits for an answer (``TOOL_SECONDS``).
Its tools stay lazy (no ``tools.<name>.eager``): agy drops and disables any eager MCP tool whose schema exceeds its
per-tool context budget (such as ``project_topic_start``, ``project_checklist`` and ``topic_start``), leaving the
model unable to see or invoke it. When left lazy, agy exposes every Bridge tool under ``Lazy:``, writes its full JSON
schema to ``<appDataDir>/mcp/<server>/<tool>.json``, and allows the model to read the schema and call it even under
``READ_ONLY_SETTINGS``.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from covey.core.file_lock import open_lock
from covey.core.state import ensure_private_dir

TOOL_SECONDS = 150  # Above core/butler_requests.py's 120 seconds.
GEMINI, CONFIG, MCP_FILE, RULES_FILE = ".gemini", "config", "mcp_config.json", "GEMINI.md"
# agy's own state (its conversations) under ~/.gemini: made in the real home when it is not there yet, so a first turn's
# conversation goes through the link to where the next turn finds it, not into the private home that goes with the turn.
STATE_DIR = "antigravity-cli"


def agy_servers(config, env=None) -> dict:
    """``config`` (an --mcp-config: {"mcpServers": {name: {command, args, env}}}) as agy's mcp_config.json entries.
    Bridge tools are left lazy (no ``tools.<name>.eager``) so agy never drops large schemas under its eager budget."""
    servers = {}
    for name, server in ((config or {}).get("mcpServers") or {}).items():
        servers[name] = {"command": server["command"], "args": list(server.get("args") or ()),
                         "env": dict(server.get("env") or {}), "timeoutSeconds": TOOL_SECONDS}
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


def home_name(key, home) -> str:
    """The private home's name for ``key`` (a topic) over the real ``home``: the same at each of its turns."""
    return "agy-home-" + hashlib.sha256(f"{key}\0{home}".encode()).hexdigest()[:16]


class PrivateHome:
    """``with PrivateHome(state_dir, home, config, env, key, rules) as path``: the turn's HOME, removed on the way out.
    ``home`` is the real one, ``config`` the turn's --mcp-config (None: none), ``env`` the turn's environment (the
    servers start with it), ``key`` the topic whose turns share the name (``home_name``; "": a name of its own),
    ``rules`` the text for GEMINI.md ("": the owner's file as it is). ``note``: why the owner's own servers are not
    there, "" when they are (or there are none)."""

    def __init__(self, state_dir, home, config, env, key="", rules="", budget=None, *, name_home=None):
        self.state_dir, self.home, self.config, self.env = Path(state_dir), Path(home), config, env
        self.name_home = Path(name_home) if name_home else self.home
        self.key = str(key or "")
        self.rules = str(rules or "")
        self.budget = budget
        self.path = None
        self.lock = None  # The descriptor that holds the topic's name while the turn runs.
        self.note = ""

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
            linked(self.home, self.path, GEMINI)
            (self.path / GEMINI).mkdir(mode=0o700)
            linked(real, self.path / GEMINI, *([CONFIG] if self.config else []), *([RULES_FILE] if self.rules else []))
            if self.config:
                (self.path / GEMINI / CONFIG).mkdir(mode=0o700)
                linked(real / CONFIG, self.path / GEMINI / CONFIG, MCP_FILE)
                own = self.owner_servers(real / CONFIG / MCP_FILE)
                data = {"mcpServers": {**own, **agy_servers(self.config, self.env)}}
                create(self.path / GEMINI / CONFIG / MCP_FILE, json.dumps(data, ensure_ascii=False, indent=2))
            if self.rules:
                try:
                    own_rules = (real / RULES_FILE).read_text(encoding="utf-8-sig").strip()
                except FileNotFoundError:
                    own_rules = ""
                create(self.path / GEMINI / RULES_FILE, (own_rules + "\n\n" if own_rules else "") + self.rules + "\n")
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self.path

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
