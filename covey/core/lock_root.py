"""The lock directory (COVEY_LOCK_ROOT, docs/runtime-locks.md) a process takes from the service manifests, so that it
locks where the services do: the management commands, the Manager (service/manager.py) and the commands a person runs
in a terminal (adopt_for_command)."""
import os
import sys

from covey.core import env as cenv
from covey.core.file_lock import LOCK_ROOT_ENV
from covey.core.state import read_json


def adopt_lock_root(root, environ=None, say=lambda line: print(line, file=sys.stderr)):
    """Take the lock directory (COVEY_LOCK_ROOT, docs/runtime-locks.md) the service manifests under ``root`` keep, before
    a command here takes a lock (config.lock, the data home's extension list): on a cloud file system where flock fails
    (ENOSYS) the services lock in that directory, and a command that did not would fail, or lock apart from them. Read
    without a lock (as the Manager reads them). This shell's value wins only when no manifest keeps another one; with none
    in this shell and the manifests agreeing on one, it goes into ``environ`` under every spelling (so a Manager
    ensure_manager starts has it too) and one line says so. ValueError when the manifests disagree (config.lock is the whole
    service root's: one setting for all), or when this shell's differs from theirs: two lock directories exclude nothing.
    Returns the directory now in use, None for none."""
    environ = os.environ if environ is None else environ
    kept = {}
    for path in sorted((root / "services").glob("*.json")):
        manifest = read_json(path, None)
        if not isinstance(manifest, dict):
            continue
        saved = manifest.get("environment") if isinstance(manifest.get("environment"), dict) else {}
        kept[str(manifest.get("id") or path.stem)] = cenv.get(LOCK_ROOT_ENV, None, saved)
    values = {value for value in kept.values() if value is not None}
    mine = cenv.get(LOCK_ROOT_ENV, None, environ)
    listed = "; ".join(f"{key[:12]}: {value if value is not None else '(none)'}" for key, value in sorted(kept.items()))
    if mine is not None:
        if values - {mine}:
            raise ValueError(f"{LOCK_ROOT_ENV}={mine} in this shell, but the service manifests keep another ({listed}): "
                             "both would lock apart. Run this again without it in this shell, or with the manifests' value")
        return mine
    if not values:
        return None
    if len(values) > 1 or None in kept.values():
        raise ValueError(f"the service manifests in {root} do not agree on {LOCK_ROOT_ENV} ({listed}): config.lock is "
                         f"the whole service root's. Run this with {LOCK_ROOT_ENV} set in this shell to the value the "
                         "running services use (docs/runtime-locks.md)")
    [value] = values
    cenv.put(environ, LOCK_ROOT_ENV, value)
    say(f"用服务清单里的锁目录 {LOCK_ROOT_ENV}={value}（docs/runtime-locks.md）")
    return value


def adopt_for_command(say=lambda line: print(line, file=sys.stderr)):
    """adopt_lock_root for a command a person runs in a terminal (covey repo, covey history, covey memory, ...): one
    without COVEY_LOCK_ROOT locked the files themselves while the services locked in the manifests' directory, and the
    two did not exclude each other (T1136). Under a service (COVEY_MANAGED: the Bridge and everything it starts, whose
    environment comes from its manifest) nothing is read. ValueError as adopt_lock_root's."""
    if cenv.has("COVEY_MANAGED"):
        return cenv.get(LOCK_ROOT_ENV, None)
    from covey.core.paths import service_root
    return adopt_lock_root(service_root(), say=say)
