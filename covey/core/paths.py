"""Resolve service storage independently of the execution workspace.

Defaults live under the data home. An explicit --state-dir or backend STATE_DIR takes precedence.
"""

from __future__ import annotations

import argparse
import os
import sys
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


def data_home(repo_root: Path | None = None) -> Path:
    root = (repo_root or tool_root()).resolve()
    override = cenv.get("COVEY_DATA_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    # Stay on the same storage volume as the tool checkout, outside its source.
    return root.with_name(root.name + "-data")


def warn_legacy(path: Path, home: Path | None = None) -> None:
    """Report an outgoing image resolved from legacy media storage."""
    print(f"warning: legacy .local-state path resolved: {path}; move it under the data home "
          f"({home or data_home()}); a later release no longer reads it", file=sys.stderr, flush=True)


def component_dir(name: str, *, repo_root: Path | None = None, preserve_legacy: bool = True,
                  legacy_root: Path | None = None) -> Path:
    """The external component directory. Installed extensions may still supply the retired discovery keywords."""
    if not name or Path(name).name != name or name in {".", ".."}:
        raise ValueError("storage component must be a directory name")
    root = (repo_root or tool_root()).resolve()
    return data_home(root) / name


def service_root(repo_root: Path | None = None) -> Path:
    """The Manager's root (manifests, manager.json): COVEY_SERVICE_ROOT, else
    <data-home>/bridge-services. Never a legacy .local-state copy."""
    override = cenv.get("COVEY_SERVICE_ROOT")
    return Path(override) if override else component_dir("bridge-services", repo_root=repo_root)


def main() -> None:
    parser = argparse.ArgumentParser(prog="covey_paths.py", description=__doc__)
    parser.add_argument("component", nargs="?",
                        help="e.g. codex-lark-bridge or <name>-runtime; service-root is the Manager's root")
    parser.add_argument("--new", action="store_true", help=argparse.SUPPRESS)  # Called by installed bootstraps.
    args = parser.parse_args()
    if args.component == "service-root":
        print(service_root())
        return
    print(component_dir(args.component)
          if args.component else data_home())


def codex_home() -> Path:
    """Codex's home: CODEX_HOME, else ~/.codex. Its rollouts (backends/codex/sessions.py) and the login Pi
    borrows (backends/pi/home.py) are under it."""
    home = os.environ.get("CODEX_HOME", "").strip()
    return Path(home).expanduser() if home else Path.home() / ".codex"


if __name__ == "__main__":
    main()
