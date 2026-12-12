"""What of a task's artifacts may be published: the denylist of configuration and credential names, where on this machine an
artifact may be, resolving a recorded path, packing a directory.

Judged on the hub, and for a device's artifacts through the device program (app/nodes/device_files.py). Names are compared
case-folded: a case-insensitive volume (macOS) opens ``.SSH/config`` as ``.ssh/config``. Nothing under /proc, /sys or /dev is
ever an artifact (``/proc/self/environ`` is a "regular file" of size 0). The page opens a file of this machine only from below one
of ``local_roots`` (the task's working directory, its topic's home, the data root, agents' worktrees), as a device's only from its
working directory; the cloud-space upload still takes a file the task recorded anywhere else (``resolve_artifact``).
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
import zipfile
from pathlib import Path, PurePosixPath

from covey.app.nodes import device_files
from covey.core import acp_agents, extensions, home
from covey.core.checkpoint import artifact_key, artifact_paths
from covey.core.paths import data_home_for
from covey.core.state import read_json

MAX_ARTIFACT_BYTES = 20 * 1024 * 1024
MAX_DRIVE_ARTIFACT_BYTES = 200 * 1024 * 1024
MAX_DIRECTORY_FILES = 5000
AGENT_DIRS = {".claude", *extensions.agent_dirs()}  # Where an agent keeps its worktrees (an extension adds its own).
# Directories (and files) never published from, by any part of a path: the tools' own login and key stores.
SENSITIVE_NAMES = {".git", ".ssh", ".codex", ".aws", ".kube", ".docker", ".gnupg", ".azure", ".lark-cli", "credentials.json",
                   "auth.json", *AGENT_DIRS}
# The same, for a store that is a directory of ``~/.config`` (judged as two parts in a row).
SENSITIVE_PAIRS = ((".config", "gh"), (".config", "gcloud"), (".config", "lark-cli"))
# Key and login files by their own name wherever they are (a model may list ``deploy/server.key`` or ``~/.netrc``):
# ``*.pem`` and ``*.key`` (the page's ``web-openapi.key`` too), keystores, SSH private keys, the package managers' and
# databases' login files, a shell's history, a Terraform state and ``.env`` files.
SECRET_FILES = {".netrc", ".npmrc", ".pypirc", ".git-credentials", ".pgpass", ".htpasswd", ".vault-token", ".dockercfg",
                ".s3cfg", ".boto", "kubeconfig", ".envrc", ".env"}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".tfstate", ".tfstate.backup")
SECRET_PREFIXES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".env.", ".env-", ".env_")
# Kernel and device files: never an artifact, whatever their name. /dev/shm holds plain files of memory (tests, caches).
PSEUDO_ROOTS = (PurePosixPath("/proc"), PurePosixPath("/sys"), PurePosixPath("/dev"))
PSEUDO_KEPT = (PurePosixPath("/dev/shm"),)
DIFF_PRUNED = "差异报告已过期清理"
# A 代答 contact's notes (core/proxy.py session_dir_name) and the run data the model keeps beside them:
# every 代答 turn recorded its README.md, and the card uploaded it again each time (UI review P8).
# Where they are kept is a deployment's (the extension's ``contact_notes`` setting, a regex); none by default.
CONTACT_NOTES = re.compile(extensions.setting("contact_notes", r"(?!)"))


def _local_path(record, raw):
    """``raw`` resolved against the task's workdir; ValueError for one that cannot be resolved
    (a symlink loop, ``~nosuchuser``), which the card then shows as that file's error. A path of a device
    (app/nodes/device_files.py) is never resolved here, the hub's links and home are not the device's: it is folded
    as text, against the device's working directory."""
    if device_files.is_remote(record, raw):
        return device_files.remote_path(record, raw)
    try:
        root = Path(record["workdir"]).resolve()
        path = Path(raw).expanduser()
        resolved = (path if path.is_absolute() else root / path).resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError("产物路径无法解析") from exc
    if resolved.is_symlink():  # Python 3.13's resolve() leaves a link loop as it is instead of raising.
        raise ValueError("产物路径无法解析")
    return resolved


def _entry_name(name):
    """A zip entry name for a file name that may hold bytes that are not UTF-8 (os.fsdecode keeps them
    as surrogates, which a zip cannot store): those bytes become U+FFFD."""
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _secret_name(name, sensitive_names=None):
    denied = SENSITIVE_NAMES | acp_agents.agent_dirs() if sensitive_names is None else sensitive_names
    folded = name.casefold()
    return (folded in {item.casefold() for item in denied} or folded in SECRET_FILES or folded.endswith(SECRET_SUFFIXES)
            or folded.startswith(SECRET_PREFIXES) or (folded.startswith(".") and folded.endswith("_history")))


def _denied_parts(parts, sensitive_names):
    """Whether a path of ``parts`` (``_judged_parts``) runs through a store of keys or logins: one of ``sensitive_names``,
    ``.local-state`` or a SENSITIVE_PAIRS directory, all case-folded."""
    folded = [part.casefold() for part in parts]
    names = {name.casefold() for name in sensitive_names} | {".local-state"}
    return any(part in names for part in folded) or any(pair in zip(folded, folded[1:]) for pair in SENSITIVE_PAIRS)


def _pseudo(path):
    """Whether ``path`` (resolved) is below /proc, /sys or /dev (other than /dev/shm)."""
    pure = PurePosixPath(path)
    return any(pure.is_relative_to(root) for root in PSEUDO_ROOTS) and not any(pure.is_relative_to(kept) for kept in PSEUDO_KEPT)


def _judged_parts(path, agent_dirs=None):
    """The parts the denylist judges. Below an agent worktree (``<agent dir>/worktrees/<name>/``, as
    ``.claude/worktrees/<name>/``) the path is the agent's working copy, so the agent dir
    and ``worktrees`` are left out; everything else, the worktree name included, is still judged."""
    dirs = AGENT_DIRS | acp_agents.agent_dirs() if agent_dirs is None else agent_dirs
    parts = path.parts
    for i, part in enumerate(parts[:-3]):
        if part in dirs and parts[i + 1] == "worktrees":
            return parts[:i] + parts[i + 2:]
    return parts


def device_policy():
    """The denylist a device's ``stat`` is given and the hub's own rule over the real path it reports back
    (app/nodes/device_files.py): the names and directories this module never publishes."""
    extra_dirs = acp_agents.agent_dirs()
    agent_dirs = AGENT_DIRS | extra_dirs
    sensitive_names = SENSITIVE_NAMES | extra_dirs

    def denied(path):
        return _pseudo(path) or _denied_parts(_judged_parts(path, agent_dirs), sensitive_names) or _secret_name(path.name, sensitive_names)

    patterns = {*SECRET_FILES, *("*" + suffix for suffix in SECRET_SUFFIXES), *(prefix + "*" for prefix in SECRET_PREFIXES), ".*_history"}
    homes = {".ssh", ".codex", ".aws", ".kube", ".docker", ".gnupg", ".azure", *agent_dirs, *("/".join(pair) for pair in SENSITIVE_PAIRS)}
    return device_files.Policy(tuple(sorted({*sensitive_names, *patterns, ".local-state"})),
                               tuple(sorted("~/" + name for name in homes)), denied)


def config_path(record, raw):
    """A configuration or credential path: never published, and left off the card."""
    if _own_file(record, raw):
        return False
    try:
        path = _local_path(record, raw)  # Resolved first, so ../ and links are judged where they lead.
    except ValueError:
        return False  # Not judged here: resolve_artifact reports it on the card.
    if _pseudo(path):
        return True
    extra_dirs = acp_agents.agent_dirs()
    agent_dirs = AGENT_DIRS | extra_dirs
    sensitive_names = SENSITIVE_NAMES | extra_dirs
    parts = _judged_parts(path, agent_dirs)
    # A device's paths are not the hub's: its artifacts never live in the checkpoint's artifacts/ here.
    if (record.get("checkpoint_path") and not device_files.is_remote(record, raw)
            and path.is_relative_to(Path(record["checkpoint_path"]).resolve().parent / "artifacts")):
        parts = tuple(part for part in parts if part.casefold() != ".local-state")
    return _denied_parts(parts, sensitive_names) or _secret_name(path.name, sensitive_names)


def proxy_task(record):
    """Whether ``record`` is a 代答 task: the topic.json beside its history names the contact it answers."""
    try:
        return bool(read_json(Path(record["history_path"]).parent / "topic.json").get("proxy"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def contact_notes(record, raw):
    """A file of a 代答 contact's notes or their run data, judged where it resolves to."""
    try:
        path = _local_path(record, raw)
    except ValueError:
        path = Path(raw)
    return bool(CONTACT_NOTES.search(path.as_posix()))


def drive_paths(record):
    """The artifacts the Drive upload and its panel deal with: configuration and credential paths are
    skipped quietly, and so are, for a 代答 task, its contact's notes."""
    notes = proxy_task(record)
    return [raw for raw in artifact_paths(record)
            if not config_path(record, raw) and not (notes and contact_notes(record, raw))]


def local_size(record, raw):
    """The size of the artifact ``raw`` when it is a regular file of this machine (the page's list of a turn's 产物 before they are
    up, app/web/web_turns.py artifacts_of); None for a device's file, a directory, or one that is gone or cannot be read."""
    if device_files.is_remote(record, raw):
        return None
    try:
        info = _local_path(record, raw).stat()
    except (OSError, ValueError, KeyError):
        return None
    return info.st_size if stat.S_ISREG(info.st_mode) else None


def _own_file(record, raw):
    """Whether ``raw`` is a file the Bridge itself wrote for the job (its long reply, its diff, the reply before polishing)."""
    return raw in {record.get("diff_artifact_path"), record.get("result_file_path"), record.get("raw_reply_artifact_path")}


def local_roots(record, state_dir=None):
    """Where on this machine an artifact of the job ``record`` may be, each resolved: its working directory; its topic's working
    directory and home (topic.json beside its history; the home's runs and sessions are below it) and the root of the home's runs
    (``home.json``'s ``runs_template`` may put them elsewhere); the state directory and the data root (the checkpoint's artifacts/,
    a worktree ``covey repo use`` made); an agent's worktrees in the user's home (``~/.codex/worktrees/…``). As a device's artifact
    must be in its working directory (app/nodes/device_files.py ``escapes``): a path a model lists is never read from anywhere else."""
    try:
        topic = read_json(Path(record["history_path"]).parent / "topic.json")
    except (OSError, ValueError, KeyError, TypeError):
        topic = {}  # No topic.json (a job of no topic, one removed): its working directory and the data root are left.
    topic = topic if isinstance(topic, dict) else {}
    topic_home = home.started_in(topic) or home.pinned(topic)
    found = [record.get("workdir"), topic.get("workdir"), topic_home]
    if state_dir:
        found += [state_dir, data_home_for(Path(state_dir))]
        if topic_home:
            runs = home.render(home.for_topic(home.read(state_dir), topic).runs_template, home=topic_home)
            head = runs[:runs.index("{")] if "{" in runs else runs
            found.append(head if head.endswith("/") else os.path.dirname(head))
    found += [Path.home() / name / "worktrees" for name in sorted(AGENT_DIRS | acp_agents.agent_dirs())]
    roots = []
    for item in found:
        if not item or not os.path.isabs(str(item)):
            continue  # A device topic's ``alias:/path``, a value never set.
        try:
            root = Path(item).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if root != Path(root.anchor) and root not in roots:  # A working directory of / would let anything through.
            roots.append(root)
    return tuple(roots)


def local_root(record, raw, path, state_dir=None):
    """The deepest of ``local_roots`` the resolved ``path`` of ``raw`` is below; a file the Bridge wrote, its own directory. None
    when it is below none of them."""
    if _own_file(record, raw):
        return path.parent
    below = [root for root in local_roots(record, state_dir) if path.is_relative_to(root)]
    return max(below, key=lambda root: len(root.parts)) if below else None


def _open_below(root, path, missing):
    """A read-only descriptor of ``path``, opened from ``root`` one directory at a time without following a link (``openat`` with
    ``O_NOFOLLOW``): a directory on the way swapped for a link after the path was judged is refused, not followed; the last part
    is opened without waiting on a pipe (``O_NONBLOCK``). ``missing`` is what a file that is not there says."""
    parts = path.relative_to(root).parts
    if not parts:
        raise Unavailable("is_dir", IS_DIR_WORDS)
    try:
        folder = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        raise Unavailable("not_found", missing) from None
    except OSError:
        raise Unavailable("unreadable", "产物文件读不了") from None
    try:
        for name in parts[:-1]:
            try:
                inner = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            except FileNotFoundError:
                raise Unavailable("not_found", missing) from None
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise Unavailable("denied", "产物路径中间有软链，不能在网页上打开") from None
                raise Unavailable("unreadable", "产物文件读不了") from None
            os.close(folder)
            folder = inner
        try:
            return os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        except FileNotFoundError:
            raise Unavailable("not_found", missing) from None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise Unavailable("denied", "产物是软链，不能在网页上打开") from None
            raise Unavailable("unreadable", "产物文件读不了") from None
    finally:
        os.close(folder)


class Unavailable(ValueError):
    """Why an artifact cannot be opened for the page (app/web/web_artifacts.py): ``reason`` is one of FETCH_REASONS, the
    message the words it shows."""

    def __init__(self, reason, words):
        super().__init__(words)
        self.reason = reason


FETCH_REASONS = ("too_large", "is_dir", "not_found", "denied", "unreadable")
# What device_files.fetch_artifact says, by the start of its words, as the reason the page is told; any other (the device did not
# answer) is ``unreadable``.
DEVICE_REASONS = (("该文件属于配置或凭据目录", "denied"), ("该文件在设备", "denied"), ("产物文件不存在", "not_found"),
                  ("设备上的目录", "is_dir"), ("仅支持非空", "too_large"))
IS_DIR_WORDS = "这是目录，网页上打不开，请在飞书云空间打开它的打包文件"
OUTSIDE_WORDS = "该文件不在话题的工作区、主目录或数据目录里，不能在网页上打开"


def find_artifact(record, key="", name=""):
    """The recorded path of the artifact ``key`` (core/checkpoint.py artifact_key) among those ``record`` may publish (``drive_paths``),
    never a path the asker says. Without a key, the only one whose file name is ``name`` (a turn the page got before keys); None when
    there is none, or two of that name."""
    paths = drive_paths(record)
    if key:
        return next((raw for raw in paths if artifact_key(raw) == key), None)
    named = [raw for raw in paths if Path(raw).name == name]
    return named[0] if len(named) == 1 else None


def open_artifact(record, raw, state_dir):
    """(a read-only descriptor, its ``os.stat_result``) of the artifact ``raw`` of ``record`` (one ``find_artifact`` gave), judged
    once more: a configuration or credential path is refused; a device's file is copied here through the device program first
    (``device_files.fetch_artifact``, its own denylist and working directory, at most MAX_ARTIFACT_BYTES), never opened by its path
    on this machine; a file of this machine must be below one of ``local_roots`` and is opened from there without following any
    link on the way (``_open_below``: one swapped in after the path was resolved is refused) and without waiting on a pipe; only a
    regular file is handed back. Unavailable otherwise. The caller closes the descriptor."""
    if config_path(record, raw):
        raise Unavailable("denied", "该文件属于配置或凭据目录，不能在网页上打开")
    missing = DIFF_PRUNED if raw == record.get("diff_artifact_path") else "产物文件不存在，可能已被清理"
    if device_files.is_remote(record, raw):
        try:
            path = Path(device_files.fetch_artifact(state_dir, record, raw, MAX_ARTIFACT_BYTES, device_policy()))
        except ValueError as exc:
            words = str(exc)
            raise Unavailable(next((why for start, why in DEVICE_REASONS if words.startswith(start)), "unreadable"), words) from None
        fd = _open_below(path.parent, path, missing)  # The hub's own copy, in the job's run directory.
    else:
        try:
            path = _local_path(record, raw)
        except ValueError as exc:
            raise Unavailable("unreadable", str(exc)) from None
        root = local_root(record, raw, path, state_dir)
        if root is None:
            raise Unavailable("denied", OUTSIDE_WORDS)
        fd = _open_below(root, path, missing)
    info = os.fstat(fd)
    if stat.S_ISREG(info.st_mode):
        return fd, info
    os.close(fd)
    if stat.S_ISDIR(info.st_mode):
        raise Unavailable("is_dir", IS_DIR_WORDS)
    raise Unavailable("unreadable", "该产物不是普通文件，网页上打不开")


def resolve_artifact(record, key, max_bytes=MAX_ARTIFACT_BYTES, directories=False, state_dir=None):
    """The hub file for the artifact ``key`` of ``record``. A device's artifact is copied here first, through the
    device program (app/nodes/device_files.py; ``state_dir`` is where its copy goes, ValueError without it): a directory
    of a device is not one yet."""
    raw = next((p for p in artifact_paths(record) if artifact_key(p) == key), None)
    if raw is None:
        raise ValueError("产物记录已变化，请重新打开产物列表")
    path = _local_path(record, raw)
    if config_path(record, raw):
        raise ValueError("该文件属于配置或凭据目录，不能作为产物发送")
    if device_files.is_remote(record, raw):
        if state_dir is None:
            raise ValueError("设备上的产物需要状态目录才能取回")
        return device_files.fetch_artifact(state_dir, record, raw, max_bytes, device_policy())
    if path.is_dir():
        if directories:
            return path
        raise ValueError("这是目录，暂不支持发送")
    if not path.exists():
        # Maintenance bounds job-diffs/; the copy uploaded with the task's artifacts stays in Drive.
        raise ValueError(DIFF_PRUNED if raw == record.get("diff_artifact_path") else "产物文件不存在")
    if not path.is_file():
        raise ValueError("该产物不是普通文件，暂不支持发送")
    if not 0 < path.stat().st_size <= max_bytes:
        raise ValueError(f"仅支持非空且不超过 {max_bytes // (1024 * 1024)} MB 的文件")
    return path


def zip_directory(source, dest, max_bytes=MAX_DRIVE_ARTIFACT_BYTES, max_files=MAX_DIRECTORY_FILES):
    """Pack a registered directory as ``dest`` and return its SHA-256.

    Configuration and credential entries, symbolic links and special files are left out. Both caps
    are checked before anything is written. Entries are sorted and carry a fixed time and mode, so an
    unchanged directory packs to the same bytes and is uploaded once.
    """
    too_big = f"目录超过 {max_bytes // (1024 * 1024)} MB，未打包"
    sensitive_names = SENSITIVE_NAMES | acp_agents.agent_dirs()
    entries, total, pending = [], 0, [(source, _entry_name(source.name or "artifact"))]
    try:
        while pending:
            folder, prefix = pending.pop()
            with os.scandir(folder) as listing:
                for entry in listing:
                    if (_secret_name(entry.name, sensitive_names) or _denied_parts((Path(folder).name, entry.name), sensitive_names)
                            or entry.is_symlink()):
                        continue
                    name = f"{prefix}/{_entry_name(entry.name)}"
                    if entry.is_dir(follow_symlinks=False):
                        pending.append((entry.path, name))
                    elif entry.is_file(follow_symlinks=False):
                        size = entry.stat(follow_symlinks=False).st_size
                        entries.append((name, entry.path, size))
                        total += size
                        if len(entries) > max_files:
                            raise ValueError(f"目录超过 {max_files} 个文件，未打包")
                        if total > max_bytes:
                            raise ValueError(too_big)
        if not entries:
            raise ValueError("目录里没有可打包的文件")
        written = 0
        with zipfile.ZipFile(dest, "w") as archive:
            for name, path, size in sorted(entries):
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type, info.create_system, info.external_attr = zipfile.ZIP_DEFLATED, 3, 0o100644 << 16
                info.file_size = size
                with open(path, "rb") as incoming, archive.open(info, "w") as out:
                    for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
                        written += len(chunk)
                        if written > max_bytes:
                            raise ValueError(too_big)
                        out.write(chunk)
        digest = hashlib.sha256()
        with dest.open("rb") as packed:
            for chunk in iter(lambda: packed.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError as exc:
        raise ValueError("目录里有读不了的文件，未打包") from exc
