"""Resolve service storage independently of the execution workspace.

Path resolution is read-only. A component's store is under the data home unless an operator explicitly
supplies --state-dir or the backend STATE_DIR.
"""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path
import covey.core.env as cenv


REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_DIR = REPO_ROOT / "bin"


def expand_user(text) -> Path | None:
    """``text`` as a path, a leading ``~`` or ``~user`` expanded; None when it cannot be one: pathlib raises
    RuntimeError ("Could not determine home directory") for ``~`` of no user, such as "~$预算表.docx", the name of an
    Office lock file, which a topic's history held in backquotes and which would fail every turn of a topic at
    its start; a NUL byte is no path either."""
    text = str(text)
    if "\0" in text:
        return None
    try:
        return Path(text).expanduser()
    except RuntimeError:
        return None


def tool_root() -> Path:
    return REPO_ROOT


def entry_script(name: str) -> Path:
    """An entry script in bin/. Package modules are never run as scripts:
    their directory would land on sys.path and shadow the standard library."""
    path = BIN_DIR / name
    if path.parent != BIN_DIR or path.suffix != ".py":
        raise ValueError("entry scripts live directly in bin/")
    return path


def configured_data_home(environ=None) -> Path | None:
    """Explicit COVEY_DATA_HOME path, or None when unset or invalid."""
    override = cenv.get("COVEY_DATA_HOME", "", environ).strip()
    if not override:
        return None
    expanded = expand_user(override)
    return expanded.resolve() if expanded is not None else None


def data_home(repo_root: Path | None = None) -> Path:
    configured = configured_data_home()
    if configured is not None:
        return configured
    root = (repo_root or tool_root()).resolve()
    # A deployed release lives at <data_home>/releases/<rel>; walk up two levels instead of inventing releases/<rel>-data.
    if (root.parent.name == "releases" and len(root.parents) >= 3
            and ((root / "RELEASE_MANIFEST").is_file() or not (root / ".git").exists())):
        return root.parents[1]
    # Stay on the same storage volume as the tool checkout, outside its source.
    return root.with_name(root.name + "-data")


def data_home_for(state_dir: Path, repo_root: Path | None = None) -> Path | None:
    """The data home ``state_dir`` belongs to: COVEY_DATA_HOME when set, the default sibling data home when
    ``state_dir`` lives under it, or an ancestor within two levels holding a data-home marker (install.json,
    harnesses.json or bridge-services/). None for an isolated temporary directory outside any data home."""
    configured = configured_data_home()
    if configured is not None:
        return configured
    resolved = Path(state_dir).expanduser().resolve()
    default_home = data_home(repo_root=repo_root)
    if resolved.is_relative_to(default_home):
        return default_home
    for ancestor in resolved.parents[:2]:
        if ((ancestor / "install.json").is_file() or (ancestor / "harnesses.json").is_file()
                or (ancestor / "bridge-services").is_dir()):
            return ancestor
    return None


def main_checkout(path) -> Path:
    """The main checkout of the git checkout at ``path``: ``path`` itself, or for a linked worktree (``git worktree add``, a
    topic's, gone with its topic and on a branch with no upstream) the checkout it was added from. What upgrades follow
    (``<data home>/upgrade.json``); ``path`` when git cannot say."""
    path = Path(path).resolve()
    try:
        done = subprocess.run(["git", "-C", str(path), "rev-parse", "--git-common-dir"], capture_output=True, text=True,
                              timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return path
    common = (path / done.stdout.strip()).resolve() if done.returncode == 0 and done.stdout.strip() else None
    return common.parent if common is not None and common.name == ".git" else path


def component_dir(name: str, *, repo_root: Path | None = None) -> Path:
    if not name or Path(name).name != name or name in {".", ".."}:
        raise ValueError("storage component must be a directory name")
    return data_home((repo_root or tool_root()).resolve()) / name


def service_root(repo_root: Path | None = None) -> Path:
    """The Manager's root (manifests, manager.json): COVEY_SERVICE_ROOT, else
    <data-home>/bridge-services."""
    override = cenv.get("COVEY_SERVICE_ROOT")
    return Path(override) if override else component_dir("bridge-services", repo_root=repo_root)


def worktree_root_override(environ=None) -> Path | None:
    """Explicit COVEY_WORKTREE_ROOT path, or None when unset or invalid."""
    override = cenv.get("COVEY_WORKTREE_ROOT", "", environ).strip()
    if not override:
        return None
    expanded = expand_user(override)
    return expanded.resolve() if expanded is not None else None


def worktree_root(repo_root: Path | None = None) -> Path:
    """Topic worktrees root: COVEY_WORKTREE_ROOT, else <data-home>/worktrees."""
    override = worktree_root_override()
    if override is not None:
        return override
    return component_dir("worktrees", repo_root=repo_root)


def tmpdir_override(environ=None) -> Path | None:
    """Explicit COVEY_TMPDIR path, or None when unset or invalid."""
    override = cenv.get("COVEY_TMPDIR", "", environ).strip()
    if not override:
        return None
    expanded = expand_user(override)
    return expanded.resolve() if expanded is not None else None


def tmpdir(state_dir: Path, environ=None) -> Path:
    """Service and task scratch root: COVEY_TMPDIR, else <state-dir>/tmp."""
    override = tmpdir_override(environ)
    return override if override is not None else Path(state_dir) / "tmp"


def main() -> None:
    parser = argparse.ArgumentParser(prog="covey_paths.py", description=__doc__)
    parser.add_argument("component", nargs="?",
                        help="e.g. codex-lark-bridge or <name>-runtime; service-root is the Manager's root")
    args = parser.parse_args()
    if args.component == "service-root":
        print(service_root())
        return
    print(component_dir(args.component) if args.component else data_home())


def codex_home() -> Path:
    """Codex's home: CODEX_HOME, else ~/.codex. Its rollouts (backends/codex/sessions.py) are under it."""
    home = os.environ.get("CODEX_HOME", "").strip()
    return Path(home).expanduser() if home else Path.home() / ".codex"


if __name__ == "__main__":
    main()
