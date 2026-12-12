"""The butler's tool channel (docs/butler.md). Standard library only.

The MCP server in the butler's session (core/butler_mcp.py through bin/covey_butler_mcp.py) writes each tool
call as <state>/main-thread/requests/<id>.json and waits. The Bridge's ButlerTools loop (app/butler/butler_tools.py) claims it
(<id>.taken), runs it in the Bridge's own process (a task process changes only its own task's cards and records,
AGENTS.md rule 8) and writes <id>.answer.json; the server reads the answer and removes the three files.

Never run twice (rules 1 and 6): a request claimed but never answered (the Bridge restarted while running it) is
not run again; ``orphans`` gives it, and the Bridge answers UNCERTAIN so the butler checks with topics_list
before it acts again. A request nobody claimed in STALE seconds, and an answer nobody read, are removed.
"""
from __future__ import annotations

import dataclasses
import json
import os
import socket
import time
import uuid
from pathlib import Path

from covey.core.butler_tool_specs import current_name
from covey.core.state import atomic_write_bytes

DIR = Path("main-thread") / "requests"
SOCK_REL = Path("main-thread") / "t.sock"
STALE = 600.0
UNCERTAIN = {"ok": False, "text": "Bridge 在执行这次调用时重启了，结果不确定：先用 topics_list 或 topic_read 核对，别直接重做。",
             "data": {"uncertain": True}}


def sock_path(state_dir) -> Path:
    base = Path(state_dir) / SOCK_REL.parent
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    return Path(state_dir) / SOCK_REL


def can_bind_socket(path: Path) -> bool:
    return hasattr(socket, "AF_UNIX") and len(os.fsencode(path)) <= 100


@dataclasses.dataclass(frozen=True)
class Request:
    id: str
    tool: str
    args: dict
    job_key: str
    created_at: float


def folder(state_dir) -> Path:
    path = Path(state_dir) / DIR
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _write(path: Path, value) -> None:
    atomic_write_bytes(path, json.dumps(value, ensure_ascii=False).encode("utf-8"), notify=False)


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _request(path: Path):
    data = _read(path)
    if not isinstance(data, dict) or not isinstance(data.get("args"), dict):
        return None
    try:
        return Request(str(data["id"]), current_name(str(data["tool"])), data["args"], str(data.get("job_key") or ""),
                       float(data.get("created_at") or 0))
    except (KeyError, TypeError, ValueError):
        return None


def _remove(*paths: Path) -> None:
    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _notify_and_wait(state_dir, request_id: str, answer_path: Path, deadline: float):
    """Connect to ButlerTools' local Unix socket so it executes immediately and signals completion without sleep polling."""
    spath = sock_path(state_dir)
    if not can_bind_socket(spath) or not spath.exists():
        return None
    rem = deadline - time.time()
    if rem <= 0:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(min(1.0, rem))
            s.connect(str(spath))
            s.sendall(request_id.encode("ascii", "ignore") + b"\n")
            s.settimeout(max(0.05, deadline - time.time()))
            while time.time() < deadline:
                chunk = s.recv(64)
                if not chunk:
                    break
                answer = _read(answer_path)
                if isinstance(answer, dict):
                    return answer
        return _read(answer_path)
    except OSError:
        return None


def submit(state_dir, tool: str, args: dict, *, job_key: str, timeout: float = 120.0, poll: float = 0.25,
           clock=time.time, sleep=time.sleep) -> dict:
    """The server's side: one call, its answer ({"ok", "text", "data"}). When no answer comes in ``timeout``
    seconds: an unclaimed request is withdrawn (nothing ran); a claimed one is left to the Bridge and the answer
    says the outcome is unknown."""
    base = folder(state_dir)
    request_id = uuid.uuid4().hex
    request, taken, answer_path = base / f"{request_id}.json", base / f"{request_id}.taken", base / f"{request_id}.answer.json"
    _write(request, {"id": request_id, "tool": tool, "args": args, "job_key": job_key, "created_at": clock()})
    deadline = clock() + timeout
    if clock is time.time and sleep is time.sleep:
        fast = _notify_and_wait(state_dir, request_id, answer_path, deadline)
        if isinstance(fast, dict):
            _remove(request, taken, answer_path)
            return fast
    step = 0
    fast_polls = (0.015, 0.03, 0.06, 0.12)
    while clock() < deadline:
        answer = _read(answer_path)
        if isinstance(answer, dict):
            _remove(request, taken, answer_path)
            return answer
        wait_s = fast_polls[step] if (sleep is time.sleep and poll >= 0.15 and step < len(fast_polls)) else poll
        step += 1
        sleep(wait_s)
    if taken.exists():
        return {"ok": False, "text": f"Bridge 已开始执行 {tool}，{int(timeout)} 秒内没有结果：先用 topics_list 或 topic_read 核对，别直接重做。",
                "data": {"uncertain": True}}
    _remove(request)
    running = busy(state_dir)
    if running:  # Not a restart: the Bridge's workers were on other calls (app/butler/butler_tools.py WORKERS, one a turn).
        return {"ok": False, "text": f"Bridge 在 {int(timeout)} 秒内没排上这次调用（它正在执行另外 {running} 个还没做完的调用），"
                                     "没有执行；稍后再试。", "data": {"busy": running}}
    return {"ok": False, "text": f"Bridge 在 {int(timeout)} 秒内没有接这次调用（可能在重启），没有执行；稍后再试。", "data": {}}


def busy(state_dir) -> int:
    """How many requests are claimed and not answered yet: the calls the Bridge is running now."""
    base = Path(state_dir) / DIR
    try:
        with os.scandir(base) as entries:
            names = [entry.name for entry in entries]
    except FileNotFoundError:
        return 0
    answered = {name[:-len(".answer.json")] for name in names if name.endswith(".answer.json")}
    return sum(1 for name in names if name.endswith(".taken") and name[:-len(".taken")] not in answered)


def pending(state_dir, *, now: float | None = None) -> list[Request]:
    """The Bridge's side: requests neither claimed nor answered, oldest first. Removes those older than STALE
    that nobody claimed, and answers older than STALE that nobody read."""
    now = time.time() if now is None else now
    base = Path(state_dir) / DIR
    try:
        with os.scandir(base) as it:
            entries = list(it)
    except FileNotFoundError:
        return []
    if not entries:
        return []
    taken: set[str] = set()
    answered: set[str] = set()
    request_entries = []
    for entry in entries:
        name = entry.name
        if name.endswith(".answer.json"):
            req_id = name[:-len(".answer.json")]
            answered.add(req_id)
            try:
                if now - entry.stat().st_mtime > STALE:
                    _remove(Path(entry.path), base / f"{req_id}.json", base / f"{req_id}.taken")
            except FileNotFoundError:
                continue
        elif name.endswith(".taken"):
            taken.add(name[:-len(".taken")])
        elif name.endswith(".json"):
            request_entries.append((name[:-len(".json")], Path(entry.path)))
    found = []
    for stem, path in request_entries:
        if stem in taken or stem in answered:
            continue
        request = _request(path)
        if request is None:
            continue
        if request.id != stem and (request.id in taken or request.id in answered):
            continue
        if now - request.created_at > STALE:
            _remove(path)
            continue
        found.append(request)
    return sorted(found, key=lambda request: request.created_at)


def claim(state_dir, request_id: str) -> bool:
    """True for the one caller that may run this request."""
    try:
        os.close(os.open(folder(state_dir) / f"{request_id}.taken", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        return True
    except FileExistsError:
        return False


def orphans(state_dir) -> list[Request]:
    """Requests claimed and never answered: at the Bridge's start, those a previous process was running."""
    base = Path(state_dir) / DIR
    try:
        with os.scandir(base) as entries:
            names = [entry.name for entry in entries]
    except FileNotFoundError:
        return []
    answered = {name[:-len(".answer.json")] for name in names if name.endswith(".answer.json")}
    found = []
    for name in names:
        if not name.endswith(".taken"):
            continue
        request_id = name[:-len(".taken")]
        if request_id in answered:
            continue
        request = _request(base / f"{request_id}.json")
        if request is not None:
            found.append(request)
        else:
            _remove(base / name)
    return found


def answer(state_dir, request_id: str, result: dict) -> None:
    _write(folder(state_dir) / f"{request_id}.answer.json", result)
