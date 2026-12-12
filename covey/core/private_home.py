"""A HOME of its own for a CLI's run (a whole HOME, or a Harness's directory like CODEX_HOME): a directory of the owner's
alone in which entries of the real one are symbolic links to them, but those left out, beside files Covey writes itself.
Standard library only, like the rest of the Harnesses' shared ground (core/failure_rules.py): a runtime in an isolated
interpreter (an extension's) may take it as it is.

- ``TempHome`` (``with … as found``): a new directory under ``parent`` (made owner-only), filled by the subclass's
  ``fill`` (what the ``with`` gives), removed on the way out and when ``fill`` fails, its links removed and never
  followed. ``claim`` may give a directory of a name of its own instead (the same at each turn of a topic).
  The homes: core/agy_home.py ScratchHome, backends/codex/consult.py ConsultHome and ReadingHome (and the question's
  JudgeHome), backends/agy/home.py PrivateHome. backends/agy/account_homes.py keeps its own: agy-as is a copy of that
  one file, with nothing of Covey beside it.
- ``link_entries``: a link in a directory to each entry of another but the ones left out (names, or a test of a name);
  ``link_named``: a link to each of some names the other has.
- ``write_private``: a new file of the owner's alone, never over one that is there nor through a link.
- A home that is kept (backends/codex/device_home.py) is brought up to date instead: ``mirror`` links each entry of the
  real one but those left out and removes a link whose entry went; ``relink`` makes one link name its target.
"""
from __future__ import annotations

import contextlib
import os
import pwd
import shutil
import tempfile
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

SPARE = ".covey-link"  # A link being put in place of another (``relink``).
SANDBOX_HOME_PREFIXES = ("agy-home-", "agy-scratch-", "agy-account-")
_SKIP_LINK_NAMES = frozenset({".gemini", ".config"})


def is_sandbox_home(home) -> bool:
    """Whether ``home`` is empty or points inside an isolated Antigravity sandbox HOME."""
    if not home or not str(home).strip():
        return True
    return any(part.startswith(SANDBOX_HOME_PREFIXES) for part in Path(str(home)).parts)


def _linked_real_home(sandbox_dir: Path) -> Path | None:
    """Infer a persistent backing HOME from top-level symlinks inside ``sandbox_dir`` (preserving non-passwd homes)."""
    try:
        entries = list(os.scandir(sandbox_dir))
    except OSError:
        return None
    parents: Counter[Path] = Counter()
    for entry in entries:
        if (not entry.name.startswith(".") or entry.name in _SKIP_LINK_NAMES
                or entry.name.endswith(SPARE) or not entry.is_symlink()):
            continue
        target: Path | None = Path(entry.path)
        for _ in range(4):
            try:
                raw = os.readlink(target)
            except OSError:
                target = None
                break
            nxt = Path(raw)
            joined = nxt if nxt.is_absolute() else (target.parent / nxt)
            target = Path(os.path.normpath(str(joined)))
            if not is_sandbox_home(target.parent):
                break
        if target is None:
            continue
        parent = target.parent
        if parent == target or is_sandbox_home(parent) or not parent.is_dir():
            continue
        parents[parent] += 1
    if not parents:
        return None
    return parents.most_common(1)[0][0]


def real_home(home=None) -> Path:
    """Return the user's real home, preserving linked multi-account/custom homes and falling back to passwd."""
    candidate = os.environ.get("HOME") if home is None else str(home)
    if not is_sandbox_home(candidate):
        return Path(candidate)
    if candidate and str(candidate).strip():
        inferred = _linked_real_home(Path(candidate))
        if inferred is not None:
            return inferred
    try:
        pw_dir = pwd.getpwuid(os.getuid()).pw_dir
        if pw_dir:
            return Path(pw_dir)
    except (KeyError, OSError):
        pass
    return Path.home()


def _rebase_path(raw: str, old_home: str, new_home: str) -> str:
    """Replace a leading ``old_home`` directory prefix in ``raw`` with ``new_home`` on path-component boundaries."""
    if not raw:
        return raw
    norm = os.path.normpath(raw)
    if norm == old_home:
        return new_home
    if norm.startswith(old_home + os.sep):
        return new_home + norm[len(old_home):]
    return raw


def restore_sandbox_env(environ: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of ``environ`` with ephemeral sandbox HOME, XDG_CONFIG_HOME and PATH segments restored."""
    env = dict(environ)
    current_home = str(env.get("HOME") or "")
    if not current_home or not is_sandbox_home(current_home):
        return env
    old_home = os.path.normpath(current_home)
    new_home = str(real_home(current_home))
    env["HOME"] = new_home
    if old_home and old_home != new_home:
        xdg = env.get("XDG_CONFIG_HOME")
        if xdg:
            env["XDG_CONFIG_HOME"] = _rebase_path(xdg, old_home, new_home)
        path_val = env.get("PATH")
        if path_val:
            env["PATH"] = os.pathsep.join(_rebase_path(part, old_home, new_home) for part in path_val.split(os.pathsep))
    return env


def private_dir(path) -> Path:
    """``path`` made owner-only (with any missing above it), or made owner-only again when it is there (core/state.py
    ensure_private_dir's way)."""
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        path.chmod(0o700)
    return path


def _skip(leave_out):
    if callable(leave_out):
        return leave_out
    names = (leave_out,) if isinstance(leave_out, str) else tuple(leave_out)
    return lambda name: name in names


def link_entries(source, target, leave_out=()) -> None:
    """A link in ``target`` (there, without them) to each entry of ``source`` but those ``leave_out`` names (a name,
    several, or a test of a name); none when ``source`` cannot be listed (not there yet: the CLI makes what it needs)."""
    skip = _skip(leave_out)
    try:
        entries = list(os.scandir(source))
    except OSError:
        return
    for entry in entries:
        if not skip(entry.name):
            os.symlink(entry.path, Path(target) / entry.name)


def link_named(source, target, names) -> None:
    """A link in ``target`` to each of ``names`` that ``source`` has (a dangling link of its counts)."""
    for name in names:
        if os.path.lexists(Path(source) / name):
            os.symlink(Path(source) / name, Path(target) / name)


def write_private(path, text: str) -> None:
    """``text`` as a new file at ``path``, the owner's alone (0600); FileExistsError when something is there already."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


class TempHome:
    """``with Home(…) as found`` (the module docstring): ``path`` the directory while it is there, None after."""

    PREFIX = "home-"

    def __init__(self, parent):
        self.parent, self.path = Path(parent), None

    def make(self) -> Path:
        """The home's directory: ``parent`` made owner-only, then the one ``claim`` gives, else a new one (mkdtemp: 0700)."""
        private_dir(self.parent)
        return self.claim() or Path(tempfile.mkdtemp(prefix=self.PREFIX, dir=str(self.parent)))

    def claim(self):
        """A directory of a name of its own under ``parent`` (made, empty), or None for a new one."""
        return None

    def fill(self, path: Path):
        """The links and files of the home at ``path``; what the ``with`` gives (``path`` here)."""
        return path

    def __enter__(self):
        self.path = self.make()
        try:
            return self.fill(self.path)
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *exc) -> None:
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)  # Links are removed, never followed.
            self.path = None


def relink(target: str, path: Path) -> None:
    """``path`` a symbolic link to ``target``: made, or replaced when it names another (a link only, never a file)."""
    try:
        if os.readlink(path) == target:
            return
    except FileNotFoundError:
        try:
            os.symlink(target, path)
        except FileExistsError:  # Another run made it at the same moment.
            pass
        return
    except OSError:  # Not a link: something the CLI made here, left as it is.
        return
    spare = path.with_name(path.name + SPARE)
    try:
        os.unlink(spare)
    except FileNotFoundError:
        pass
    os.symlink(target, spare)
    os.replace(spare, path)


def mirror(source: Path, folder: Path, leave_out) -> None:
    """Each entry of ``source`` but ``leave_out`` (names) a link in ``folder`` (``relink``); a link there whose entry
    went, removed."""
    try:
        names = {entry.name: entry.path for entry in os.scandir(source) if entry.name not in leave_out}
    except OSError:
        names = {}
    for name, target in names.items():
        relink(target, folder / name)
    for entry in os.scandir(folder):
        if entry.is_symlink() and entry.name not in names and not entry.name.endswith(SPARE):
            try:
                os.unlink(entry.path)
            except FileNotFoundError:
                pass
