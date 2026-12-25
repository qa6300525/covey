"""Local allowlist and immutable topic workspace bindings. LOCK and topic_lock live in core/locks.py
and the topic.json helpers in core/topics.py; the names stay importable from here."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

from covey.core import devices, env as cenv
from covey.core.locks import LOCK, topic_lock
from covey.core.state import read_json, write_json
from covey.core.paths import component_dir, expand_user
from covey.core.topics import bind_topic, context_for_topic, proxy_topic, read_topic, workspace_locked

__all__ = ["LOCK", "RUN_MODES", "WorktreeConflictError", "add_topic_worktree", "add_workspace", "bind_topic", "config_path",
           "default_context", "directory_status", "inspect_managed_worktrees", "load_config", "main", "missing_workspaces",
           "plan_topic_worktree", "proxy_topic", "read_topic", "remove_topic_worktree", "remove_workspaces",
           "resolve_binding", "resolve_selection", "resolve_worktree_base", "set_default_workspace", "topic_context",
           "topic_lock", "touch_workspace", "visible_workspaces", "workspace", "workspace_locked",
           "worktree_branch_exists", "worktree_root"]


class WorktreeConflictError(ValueError):
    """Raised when a target worktree path or branch already exists before creation; callers must never delete it."""
RUN_MODES = {"direct": "原目录", "worktree": "独立 worktree"}
AUTO_WORKTREE_BASE_ENV = "COVEY_AUTO_WORKTREE_BASE"
AUTO_WORKTREE_TRUNK_CANDIDATES = ("origin/HEAD", "origin/main", "main", "master", "HEAD")


def _trunk_candidates() -> tuple[str, ...]:
    raw = str(cenv.get(AUTO_WORKTREE_BASE_ENV, "") or "").strip()
    if not raw:
        return AUTO_WORKTREE_TRUNK_CANDIDATES
    custom = [item.strip() for item in raw.replace("，", ",").split(",") if item.strip()]
    return tuple(dict.fromkeys([*custom, *AUTO_WORKTREE_TRUNK_CANDIDATES]))


def worktree_root() -> Path:
    return component_dir("worktrees")


def _git(*args, cwd, timeout=300):
    try:
        with subprocess.Popen(
            ["git", *args], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True,
        ) as proc:
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except BaseException:  # Kill the whole process group so git checkout children stop writing immediately.
                if hasattr(os, "killpg") and hasattr(signal, "SIGKILL"):
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        proc.kill()
                else:
                    proc.kill()
                proc.wait()
                raise
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"git 执行失败（{type(exc).__name__}）") from None
    if proc.returncode:
        detail = (stderr or stdout).strip()
        raise ValueError(detail.splitlines()[-1][:300] if detail else f"git 退出码 {proc.returncode}")
    return stdout.strip()


def resolve_worktree_base(repo_dir: Path, base_ref: str = "", *, timeout: int = 30) -> tuple[str, str, bool]:
    """Resolve ``(base_commit, resolved_ref, dirty_source)`` for creating a topic worktree.

    When ``base_ref`` is given, resolves it strictly; otherwise tries trunk refs before falling back to ``HEAD``.
    ``dirty_source`` is True when ``repo_dir`` has uncommitted tracked or untracked changes.
    """
    ref = str(base_ref or "").strip()
    if ref:
        try:
            commit = _git("--no-optional-locks", "rev-parse", "--verify", f"{ref}^{{commit}}", cwd=repo_dir, timeout=timeout)
            resolved_ref = ref
        except ValueError as exc:
            raise ValueError(f"找不到指定的建树起点「{ref}」：{exc}") from None
    else:
        commit, resolved_ref = "", ""
        for candidate in _trunk_candidates():
            try:
                commit = _git("--no-optional-locks", "rev-parse", "--verify", f"{candidate}^{{commit}}", cwd=repo_dir, timeout=timeout)
                resolved_ref = candidate
                break
            except ValueError:
                continue
        if not commit:
            raise ValueError("无法解析仓库建树起点提交")
    try:
        dirty = bool(_git("--no-optional-locks", "status", "--porcelain", cwd=repo_dir, timeout=min(timeout, 15)))
    except ValueError:
        dirty = False
    return commit, resolved_ref, dirty


def plan_topic_worktree(directory: Path, topic_id: str, root: Path | None = None, *,
                        base_commit: str = "", suffix: str = "") -> dict:
    """Name a topic worktree without creating it; refuses a directory outside a git repository.

    Fast (one rev-parse), so a card callback can call it before the slow checkout.
    """
    try:
        top = Path(_git("rev-parse", "--show-toplevel", cwd=directory, timeout=30)).resolve()
    except ValueError:
        raise ValueError("所选目录不在 git 仓库中，只能用原目录运行") from None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    tag = f"{stamp}-{topic_id[:8]}" + (f"-{suffix}" if suffix else "")
    plan = {"top": str(top), "branch": f"bridge/{tag}",
            "dest": str((root or worktree_root()) / f"{top.name}-{tag}"),
            "subdir": str(directory.resolve().relative_to(top))}
    if base_commit:
        plan["base_commit"] = str(base_commit).strip()
    return plan


def worktree_branch_exists(top: str | Path, branch: str, *, timeout: int = 15) -> bool:
    """Whether ``refs/heads/<branch>`` already exists in ``top``; raises ValueError if git cannot verify."""
    name = str(branch or "").strip()
    if not name:
        return False
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "show-ref", "--verify", "--quiet", f"refs/heads/{name}"],
            cwd=top, capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"检查分支状态失败（{type(exc).__name__}）") from None
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    detail = (proc.stderr or proc.stdout).strip()
    raise ValueError(detail.splitlines()[-1][:300] if detail else f"git show-ref 退出码 {proc.returncode}")


def add_topic_worktree(plan: dict, *, timeout: int = 300) -> tuple[Path, str]:
    """Check out a new branch at ``plan['base_commit']`` (or HEAD) in its own worktree; the selected subdirectory maps
    into it. Uncommitted changes in the source checkout are not carried over. The NAS is latency-bound per file, so the
    checkout writes files in parallel.

    Refuses with ``WorktreeConflictError`` (never touching disk or git refs) if ``dest`` or ``branch`` already exists.
    """
    dest = Path(plan["dest"])
    branch = str(plan["branch"])
    top = Path(plan["top"])
    if dest.exists() or dest.is_symlink():
        raise WorktreeConflictError(f"目标 worktree 目录已存在：{dest}")
    if worktree_branch_exists(top, branch, timeout=min(timeout, 15)):
        raise WorktreeConflictError(f"目标 worktree 分支已存在：{branch}")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"创建 worktree 父目录失败：{exc}") from None
    start_point = str(plan.get("base_commit") or "").strip() or "HEAD"
    try:
        _git("-c", "checkout.workers=8", "worktree", "add", "-b", branch, str(dest), start_point,
             cwd=top, timeout=timeout)
    except ValueError as exc:
        raise ValueError(f"创建 worktree 失败：{exc}") from None
    return dest / plan["subdir"], branch


def remove_topic_worktree(top: str | Path, dest: str | Path, branch: str = "", *, force: bool = False,
                          remove_dest: bool = True, remove_branch: bool = True, timeout: int = 60) -> None:
    """Best-effort cleanup of a failed or aborted topic worktree and its branch; never raises.

    Only deletes what the caller explicitly owns (``remove_dest`` / ``remove_branch``). Uses ``--force --force`` when
    ``force=True`` so a worktree left in ``locked initializing`` after a SIGKILL timeout is unlocked and removed
    cleanly alongside its branch."""
    import shutil
    top_path = Path(str(top))
    dest_path = Path(str(dest))
    if remove_dest:
        try:
            args = ["worktree", "remove", *(["--force", "--force"] if force else []), str(dest_path)]
            _git(*args, cwd=top_path, timeout=timeout)
        except (ValueError, OSError):
            if force and dest_path.exists():
                shutil.rmtree(dest_path, ignore_errors=True)
            try:
                _git("worktree", "prune", cwd=top_path, timeout=min(timeout, 30))
            except (ValueError, OSError):
                pass
    if remove_branch and branch:
        try:
            _git("branch", "-D", str(branch), cwd=top_path, timeout=min(timeout, 30))
        except (ValueError, OSError):
            pass


def _is_under_path(candidate: str, root: Path) -> bool:
    if not candidate or not str(candidate).startswith("/"):
        return False
    try:
        Path(candidate).resolve().relative_to(root)
        return True
    except (OSError, ValueError):
        return False


def _worktree_trunk_ref(top: Path, timeout: int = 15) -> str:
    for candidate in _trunk_candidates():
        try:
            _git("--no-optional-locks", "rev-parse", "--verify", f"{candidate}^{{commit}}", cwd=top, timeout=timeout)
            return candidate
        except ValueError:
            continue
    return "HEAD"


def _worktree_merged(top: Path, dest: Path, branch: str, timeout: int = 20) -> tuple[bool, str]:
    """Whether the worktree's actual ``HEAD`` (and recorded branch) are merged into trunk (via ``git cherry``).

    Checking ``dest``'s ``HEAD`` catches commits made after ``git checkout -b`` or ``git branch -m`` inside the
    worktree; a missing recorded branch is treated as unknown rather than merged."""
    if not branch:
        return False, "缺少分支名"
    try:
        head_sha = _git("--no-optional-locks", "rev-parse", "--verify", "HEAD^{commit}", cwd=dest, timeout=timeout)
    except ValueError as exc:
        return False, f"无法读取 worktree 当前 HEAD（{exc}）"
    trunk = _worktree_trunk_ref(top, timeout=min(timeout, 15))
    try:
        head_out = _git("--no-optional-locks", "cherry", trunk, head_sha, cwd=top, timeout=timeout)
    except ValueError as exc:
        return False, f"当前 HEAD 合并检查失败（{exc}）"
    head_unmerged = [line for line in head_out.splitlines() if line.startswith("+ ")]
    if head_unmerged:
        return False, f"当前 HEAD 仍有 {len(head_unmerged)} 个提交未合入 {trunk}"
    try:
        _git("--no-optional-locks", "rev-parse", "--verify", f"refs/heads/{branch}", cwd=top, timeout=timeout)
    except ValueError:
        return False, f"登记分支 {branch} 不存在（状态未知）"
    try:
        out = _git("--no-optional-locks", "cherry", trunk, branch, cwd=top, timeout=timeout)
    except ValueError as exc:
        return False, f"合并检查失败（{exc}）"
    unmerged = [line for line in out.splitlines() if line.startswith("+ ")]
    if unmerged:
        return False, f"仍有 {len(unmerged)} 个提交未合入 {trunk}"
    return True, f"已合入 {trunk}"


def inspect_managed_worktrees(state_dir: Path, *, idle_days: int = 7, now: float | None = None) -> dict:
    """Read-only inventory of Bridge-managed worktrees (``topic.json['worktree']['managed'] == True``) and orphan
    planned directories. Never deletes anything on disk and never takes ``LOCK``.

    A managed worktree is listed as reclaimable only when all 6 safety conditions hold:
    1. Recorded as ``managed: true`` by Bridge (manual worktrees are never touched).
    2. No topic bound to ``dest`` (including forks) has a ``RUNNING`` or ``waiting_user`` job.
    3. Every bound topic has been idle for at least ``idle_days`` days.
    4. Its branch commits are all merged into trunk (``git cherry`` has no ``+ `` lines).
    5. ``git status --porcelain --ignored`` inside ``dest`` is completely empty.
    6. No active (non-purged) project library ``path`` entry points into ``dest``.
    """
    from covey.core.jobs import select_job_records
    from covey.core.state import DAY, epoch_seconds, read_object
    from covey.core.statuses import RUNNING

    state = Path(state_dir)
    now = time.time() if now is None else now
    cutoff = now - max(0, int(idle_days)) * DAY

    topics_dir = state / "topics"
    all_topics: dict[str, dict] = {}
    managed_by_dest: dict[Path, dict] = {}
    if topics_dir.is_dir():
        for entry in sorted(topics_dir.iterdir()):
            if not entry.is_dir():
                continue
            data = read_object(entry / "topic.json")
            if not data:
                continue
            tid = str(data.get("topic_id") or entry.name)
            all_topics[tid] = data
            wt = data.get("worktree")
            if isinstance(wt, dict) and wt.get("managed") is True and wt.get("dest"):
                try:
                    dest_path = Path(str(wt["dest"])).resolve()
                except OSError:
                    continue
                if dest_path not in managed_by_dest:
                    managed_by_dest[dest_path] = {
                        "dest": str(dest_path),
                        "top": str(wt.get("top") or ""),
                        "branch": str(wt.get("branch") or ""),
                        "base_commit": str(wt.get("base_commit") or ""),
                        "created_at": float(wt.get("created_at") or 0),
                    }

    # Orphan directories planned in main-thread/opened/ that never bound a topic and have no live intent.
    from covey.core import butler_opened
    orphans: list[dict] = []
    opened_dir = butler_opened.folder(state)
    if opened_dir.is_dir():
        for rec_file in sorted(opened_dir.glob("*.json")):
            rec = read_object(rec_file)
            planned = rec.get("worktree_planned")
            if not isinstance(planned, dict) or not planned.get("dest") or rec.get("topic_id"):
                continue
            try:
                dest_path = Path(str(planned["dest"])).resolve()
            except OSError:
                continue
            if dest_path in managed_by_dest or not dest_path.exists():
                continue
            at = float(rec.get("at") or 0)
            if at and now - at < 3600:
                continue
            orphans.append({
                "dest": str(dest_path),
                "top": str(planned.get("top") or ""),
                "branch": str(planned.get("branch") or ""),
                "record": rec_file.name,
                "reason": "未绑定话题的孤儿建树目录",
            })

    if not managed_by_dest:
        return {"reclaimable": [], "kept": [], "orphans": orphans}

    # Active jobs (RUNNING or waiting_user) and latest job activity per topic.
    active_statuses = frozenset(set(RUNNING) | {"waiting_user"})
    active_topics = {
        str(rec.get("topic_id") or "")
        for rec in select_job_records(state, None, readonly=True, status=active_statuses)
        if rec.get("topic_id")
    }
    latest_activity: dict[str, float] = {}
    for rec in select_job_records(state, None, readonly=True):
        tid = str(rec.get("topic_id") or "")
        if not tid:
            continue
        ts = epoch_seconds(str(rec.get("updated_at") or rec.get("created_at") or ""))
        if ts is not None and ts > latest_activity.get(tid, 0.0):
            latest_activity[tid] = ts

    # Project library non-purged path references.
    library_paths: list[str] = []
    proj_dir = state / "projects"
    if proj_dir.is_dir():
        for lib_file in proj_dir.glob("*/library.json"):
            lib = read_object(lib_file)
            for row in lib.get("entries") or ():
                if isinstance(row, dict) and row.get("kind") == "path" and not row.get("purged") and row.get("ref"):
                    library_paths.append(str(row["ref"]))

    reclaimable: list[dict] = []
    kept: list[dict] = []
    for dest_path, info in sorted(managed_by_dest.items(), key=lambda kv: str(kv[0])):
        bound = [tid for tid, tdata in all_topics.items() if _is_under_path(str(tdata.get("workdir") or ""), dest_path)]
        entry = {**info, "topics": bound}
        if not dest_path.exists():
            kept.append({**entry, "reason": "目录已不存在"})
            continue
        busy = [tid for tid in bound if tid in active_topics]
        if busy:
            kept.append({**entry, "reason": f"有活跃任务（{len(busy)} 个话题）"})
            continue
        last_active = max(
            [info["created_at"]]
            + [latest_activity.get(tid, 0.0) for tid in bound]
            + [float((all_topics[tid].get("origin") or {}).get("at") or 0) for tid in bound],
            default=0.0,
        )
        if last_active > cutoff:
            days_ago = max(0.0, (now - last_active) / DAY)
            kept.append({**entry, "reason": f"静默不足 {idle_days} 天（已静默 {days_ago:.1f} 天）"})
            continue
        ref_hit = next((ref for ref in library_paths if _is_under_path(ref, dest_path)), "")
        if ref_hit:
            kept.append({**entry, "reason": f"专项资料库引用了目录内路径（{ref_hit}）"})
            continue
        top_path = Path(info["top"]) if info["top"] else dest_path
        if not top_path.is_dir():
            kept.append({**entry, "reason": "主仓库目录不存在"})
            continue
        merged, merge_note = _worktree_merged(top_path, dest_path, info["branch"])
        if not merged:
            kept.append({**entry, "reason": merge_note})
            continue
        try:
            dirty_out = _git("--no-optional-locks", "status", "--porcelain", "--ignored", cwd=dest_path, timeout=20)
        except ValueError as exc:
            kept.append({**entry, "reason": f"工作区状态检查失败（{exc}）"})
            continue
        if dirty_out:
            kept.append({**entry, "reason": "工作区存在未提交改动或忽略文件"})
            continue
        reclaimable.append({**entry, "reason": f"已满足全部 6 项回收条件（{merge_note}）"})

    return {"reclaimable": reclaimable, "kept": kept, "orphans": orphans}


def config_path(state: Path) -> Path:
    return state / "workspace-config.json"


def load_config(state: Path, fallback: Path) -> dict:
    """The workspace list (workspace-config.json), made with ``fallback`` as the default one when missing. Read without
    LOCK: its writers replace it whole (core/state.py atomic_write_bytes) under LOCK, so a read sees one version, and a
    read hung on the network disk holds up no other thread (T680). Only making the missing file takes LOCK."""
    path = config_path(state)
    try:
        data = read_json(path)
    except FileNotFoundError:
        with LOCK:
            if not path.exists():
                data = {"default": fallback.name, "workspaces": {fallback.name: str(fallback.resolve())}}
                write_json(path, data, ensure_ascii=False, indent=2)
            data = read_json(path)
    if not isinstance(data.get("workspaces"), dict) or data.get("default") not in data["workspaces"]:
        raise ValueError("工作区配置需要有效的 default 和 workspaces")
    return data


def device_binding(state: Path, value: str, timeout: float = devices.CHECK_SECONDS) -> devices.Binding:
    """The ``Binding`` of a device workspace value (``gpu1:/home/me/proj``) once the directory is seen to be there:
    one shim ``stat`` within ``timeout`` seconds (core/devices.py ``check_dir``). ValueError says why not: an alias
    devices.json does not list, a directory that is not there, a device that did not answer."""
    try:
        binding = devices.bind_workdir(state, value)
    except devices.UnknownDevice as exc:
        raise ValueError(f"{exc}（设备要先写进 devices.json）") from None
    if not binding.device:
        raise ValueError(f"不是设备工作区：{value}")
    found, why = devices.check_dir(state, binding.device, binding.remote_workdir, timeout=timeout)
    if found != "ok":
        raise ValueError(why or f"设备目录不可用：{value}")
    return binding


def workspace(data: dict, name: str, state: Path | None = None) -> Path:
    """The directory of the listed workspace ``name``; for a device workspace (needs ``state``) its stand-in, once the
    device answers that the directory is there."""
    if name not in data["workspaces"]:
        raise ValueError("工作区不在本机允许列表中")
    if state is not None and devices.is_device_value(data["workspaces"][name]):
        return device_binding(state, data["workspaces"][name]).workdir
    path = Path(data["workspaces"][name]).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"工作区目录不存在：{name}")
    return path


def resolve_selection(state: Path, fallback: Path, selection: str) -> tuple[str, Path]:
    """Resolve a saved name or register an explicitly supplied existing absolute path. For a device workspace the
    path is its stand-in (``resolve_binding`` gives the device too)."""
    name, binding = resolve_binding(state, fallback, selection)
    return name, binding.workdir


def resolve_binding(state: Path, fallback: Path, selection: str) -> tuple[str, devices.Binding]:
    """``resolve_selection`` with the whole ``Binding`` (core/devices.py): ``workdir``, and for a device workspace
    (a saved name whose value is ``gpu1:/home/me/proj``, or such a value typed) also ``device``, ``remote_workdir``
    and ``value``, the text to store in topic.json. A device's directory is checked outside LOCK (the device may
    take 5 seconds)."""
    with LOCK:
        data = load_config(state, fallback)
        value = data["workspaces"].get(selection)
        if value is None and not devices.is_device_value(selection):
            return _resolve_here(state, data, selection)
        if value is not None and not devices.is_device_value(value):
            path = workspace(data, selection)
            return selection, devices.Binding(path, "", "", str(path))
    binding = device_binding(state, value if value is not None else selection.strip())
    if value is not None:
        return selection, binding
    with LOCK:
        data = load_config(state, fallback)
        name, added = _register_device(data, binding)
        if added:
            _save_config(state, data)
    return name, binding


def _resolve_here(state: Path, data: dict, selection: str) -> tuple[str, devices.Binding]:
    """A directory on this machine typed as a path: listed once, when it exists (the caller holds LOCK)."""
    path = expand_user(selection)
    if path is None or not path.is_absolute():
        raise ValueError("未找到该工作区，可能已从列表移除；请重新选择工作区或填写绝对目录路径")
    path = path.resolve()
    if not path.is_dir():
        raise ValueError(f"工作区目录不存在：{path}")
    name, added = _register(data, path)
    if added:
        _save_config(state, data)
    return name, devices.Binding(path, "", "", str(path))


def _register_device(data: dict, binding: devices.Binding) -> tuple[str, bool]:
    """The name a device workspace is listed under (an existing entry with the same value, else ``gpu1-proj``,
    with -2, -3 on a clash) and whether it was just added. The caller holds LOCK and saves an addition."""
    for name, existing in data["workspaces"].items():
        if existing == binding.value:
            return name, False
    base = ("%s-%s" % (binding.device, PurePosixPath(binding.remote_workdir).name or "home"))[:32]
    name, suffix = base, 2
    while name in data["workspaces"]:
        name = f"{base}-{suffix}"
        suffix += 1
    data["workspaces"][name] = binding.value
    return name, True


def _register(data: dict, path: Path) -> tuple[str, bool]:
    """The name a resolved directory is listed under, and whether it was just added: a new one is named
    after its directory, with -2, -3 on a clash. The caller holds LOCK and saves an addition."""
    for name, existing in data["workspaces"].items():
        if Path(existing).expanduser().resolve() == path:
            return name, False
    base = (path.name or "root")[:32]
    name, suffix = base, 2
    while name in data["workspaces"]:
        name = f"{base}-{suffix}"
        suffix += 1
    data["workspaces"][name] = str(path)
    return name, True


def add_workspace(state: Path, fallback: Path, text: str, timeout: float = 5) -> tuple[str, bool]:
    """List an existing directory given by its absolute path: (its name, whether it is new). The directory
    is checked before LOCK is taken and for at most ``timeout`` seconds, so a slow NAS holds up only this call."""
    if devices.is_device_value(text):
        binding = device_binding(state, text.strip(), timeout)  # Checked before LOCK, like a directory here.
        with LOCK:
            data = load_config(state, fallback)
            name, added = _register_device(data, binding)
            if added:
                _save_config(state, data)
            return name, added
    path = expand_user(text.strip())
    if path is None or not path.is_absolute():
        raise ValueError("请填写目录的绝对路径，例如 /home/me/project")
    found = {}

    def check():
        try:
            resolved = path.resolve()
            found["path"] = resolved if resolved.is_dir() else None
        except OSError:
            found["path"] = None

    worker = threading.Thread(target=check, name="workspace-add", daemon=True)
    worker.start()
    worker.join(timeout)
    if "path" not in found:
        raise ValueError(f"目录 {timeout:g} 秒内没有答复，请稍后重试")
    if found["path"] is None:
        raise ValueError(f"目录不存在：{path}")
    with LOCK:
        data = load_config(state, fallback)
        name, added = _register(data, found["path"])
        if added:
            _save_config(state, data)
        return name, added


def _save_config(state: Path, data: dict) -> None:
    write_json(config_path(state), data, ensure_ascii=False, indent=2)


def directory_status(paths, timeout: float = 1.5) -> dict:
    """True/False per path, None when the NAS did not answer in time; never waits longer."""
    result = {}

    def check():
        for path in paths:
            if devices.is_device_value(path):
                continue  # Not a directory here: None, never False (missing_workspaces and prune must leave it).
            try:
                result[path] = Path(path).expanduser().is_dir()
            except OSError:
                result[path] = False

    worker = threading.Thread(target=check, name="workspace-status", daemon=True)
    worker.start()
    worker.join(timeout)
    return {path: result.get(path) for path in paths}


def remove_workspaces(state: Path, fallback: Path, names) -> list[str]:
    """Drop entries from the list; directories and topics already bound to them stay as they are."""
    with LOCK:
        data = load_config(state, fallback)
        if data["default"] in names:
            raise ValueError(f"默认工作区 {data['default']} 不能移除，请先把其他工作区设为默认")
        removed = [name for name in data["workspaces"] if name in names]
        for name in removed:
            del data["workspaces"][name]
            data.get("recent", {}).pop(name, None)
        if removed:
            _save_config(state, data)
        return removed


def visible_workspaces(data: dict, allows) -> dict:
    """``data`` (the config) without the device workspaces ``allows(alias)`` refuses: what a launch or 换配置 card of a
    chat may list. Without any device workspace it is ``data`` itself. A default that goes is replaced by the first
    that stays; with nothing staying nothing goes."""
    hidden = [name for name, value in data["workspaces"].items()
              if devices.is_device_value(value) and not allows(value.split(":", 1)[0])]
    if not hidden:
        return data
    kept = {name: value for name, value in data["workspaces"].items() if name not in hidden}
    if not kept:
        return data
    default = data["default"] if data["default"] in kept else next(iter(kept))
    return {**data, "default": default, "workspaces": kept}


def missing_workspaces(data: dict, status: dict | None = None) -> list[str]:
    """Names whose directory is confirmed gone; an unanswered check is never counted."""
    if status is None:
        status = directory_status(list(dict.fromkeys(data["workspaces"].values())))
    return [name for name, path in data["workspaces"].items()
            if status.get(path) is False and name != data["default"]]


def set_default_workspace(state: Path, fallback: Path, name: str) -> None:
    with LOCK:
        data = load_config(state, fallback)
        workspace(data, name, state)
        data["default"] = name
        _save_config(state, data)


def topic_context(ctx: Any, event: dict[str, Any], sessions_dir: Any, *, legacy_harness_id: str | None = None) -> Any:
    """``ctx`` in the topic of ``event``; a topic seen for the first time starts in the
    configured default workspace. The workspace list is read only for such a topic (core/topics.py context_for_topic
    asks ``default``): a message or a click in a topic that is there takes its workspace from its topic.json (T680)."""
    if not str(event.get("chat_id") or "") or not str(event.get("message_id") or event.get("id") or ""):
        return default_context(ctx)  # No topic to look up: the default workspace, as ever.
    return context_for_topic(ctx, event, sessions_dir, legacy_harness_id=legacy_harness_id,
                             default=lambda: default_context(ctx))


def default_context(ctx: Any) -> Any:
    """``ctx`` in the configured default workspace: where a new topic starts."""
    config = load_config(ctx.state_dir, ctx.default_workdir)
    default = config["default"]
    if devices.is_device_value(config["workspaces"][default]):
        # A default workspace on a device: the new topic starts there (its topic.json gets the value, not the stand-in).
        return devices.with_binding(ctx, devices.bind_workdir(ctx, config["workspaces"][default], strict=False),
                                    workspace_name=default)
    return dataclasses.replace(
        ctx, workspace_name=default, workdir=Path(config["workspaces"][default]).expanduser().resolve()
    )


def main():
    parser = argparse.ArgumentParser(prog="covey_workspaces.py", description="配置机器人允许使用的工作区，仅影响新话题")
    parser.add_argument("--state-dir", type=Path, required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    add = sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("path", type=Path)
    default = sub.add_parser("default")
    default.add_argument("name")
    remove = sub.add_parser("remove", help="从列表移除，不删除目录")
    remove.add_argument("names", nargs="+")
    sub.add_parser("prune", help="移除目录已不存在的工作区")
    sub.add_parser("list")
    args = parser.parse_args()
    with LOCK:
        data = load_config(args.state_dir, Path.cwd())
        if args.action == "add":
            path = args.path.expanduser().resolve()
            if not path.is_dir():
                parser.error("path must be an existing directory")
            if not args.name.strip() or len(args.name) > 40:
                parser.error("name must contain 1–40 characters")
            data["workspaces"][args.name] = str(path)
        elif args.action == "default":
            workspace(data, args.name)
            data["default"] = args.name
        elif args.action in ("remove", "prune"):
            names = args.names if args.action == "remove" else missing_workspaces(data)
            unknown = [name for name in names if name not in data["workspaces"]]
            if unknown:
                parser.error("unknown workspace: " + ", ".join(unknown))
            try:
                remove_workspaces(args.state_dir, Path.cwd(), names)
            except ValueError as exc:
                parser.error(str(exc))
            data = load_config(args.state_dir, Path.cwd())
        if args.action not in ("list", "remove", "prune"):
            write_json(config_path(args.state_dir), data, ensure_ascii=False, indent=2)
        print(json.dumps(data, ensure_ascii=False, indent=2))


def touch_workspace(state, fallback, name):
    import time

    with LOCK:
        data = load_config(state, fallback)
        if name in data["workspaces"]:
            data.setdefault("recent", {})[name] = time.time()
            write_json(config_path(state), data, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
