"""The owner's own Claude Code and Codex sessions on this machine, read for 首次导入 (core/first_import.py) and the history index
(core/history_index.py): cut into turns (one request of the owner's and what the agent did after it), each with the
directory it ran in. Read only; standard library only (a Codex session more than a week old is ``.jsonl.zst``, read when the
``zstandard`` module is there, else counted as skipped).

Where: Claude Code's ``$CLAUDE_CONFIG_DIR`` (else ``~/.claude``) ``projects/<encoded cwd>/<session>.jsonl`` (its subagents'
transcripts are left out), Codex's ``$CODEX_HOME`` (else ``~/.codex``) ``sessions/YYYY/MM/DD/rollout-*.jsonl[.zst]`` and
``archived_sessions/``: only files changed in the last ``days``, newest first, at most MAX_FILES. A session Covey ran itself is
left out (``covey_session``): one whose directory is under the data root (a topic's worktree, a seed home), whose id the state
directory's ``session_index.jsonl`` lists, or whose first request carries a Bridge marker (COVEY_MARKERS). The cutting is the
owner's history tool's (kb-history ``parse.py``), its Bridge markers made general. Nothing here is written anywhere."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
from pathlib import Path

DAYS = 90
MAX_FILES = 20000  # Session files one look reads at most (newest first).
WINDOW = 600  # Characters of one window of a turn (what the history index finds a passage by).
STEP_CHARS = 200
COVEY_MARKERS = ("本任务检查点文件", "[Bridge 说明]", "[Bridge 唤醒]", "用户最新的飞书消息", "Latest Feishu user message:")
REQ_MARKERS = ("Latest Feishu user message:", "Latest user message:")
REQ_ENDS = ("\nContinue the current topic", "\nCurrent workspace:", "\nReply only with", "\nKeep reports local")
NOISE_USER = ("<task-notification>", "<system-reminder>", "[Image:", "<local-command", "<command-name>",
              "Caveat: The messages below", "[Request interrupted",
              "This session is being continued from a previous conversation")  # Claude Code's summary after a compaction
CODEX_INJECT = ("# AGENTS.md", "<environment_context>", "<user_instructions>", "<permissions", "<turn_aborted>")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CLAUDE, CODEX = "claude", "codex"


def claude_root(environ=None) -> Path:
    environ = os.environ if environ is None else environ
    home = str(environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(home).expanduser() if home else Path(str(environ.get("HOME") or Path.home())) / ".claude"


def codex_root(environ=None) -> Path:
    environ = os.environ if environ is None else environ
    home = str(environ.get("CODEX_HOME") or "").strip()
    return Path(home).expanduser() if home else Path(str(environ.get("HOME") or Path.home())) / ".codex"


def _files(root, depth, ends):
    """The files under ``root`` exactly ``depth`` directories down whose names end with ``ends``: (path, mtime, size)."""
    level = [Path(root)]
    for _ in range(depth):
        nxt = []
        for folder in level:
            try:
                with os.scandir(folder) as found:
                    nxt += [Path(entry.path) for entry in found if entry.is_dir(follow_symlinks=False)]
            except OSError:
                continue
        level = nxt
    for folder in level:
        try:
            with os.scandir(folder) as found:
                for entry in found:
                    if entry.name.endswith(ends) and entry.is_file(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        yield Path(entry.path), st.st_mtime, st.st_size
        except OSError:
            continue


def sources(days=DAYS, *, environ=None, now=None, limit=MAX_FILES) -> list[tuple[Path, str, float, int]]:
    """(path, kind, mtime, size) of the session files changed in the last ``days``, newest first, at most ``limit``."""
    cut = (time.time() if now is None else now) - days * 86400
    found = [(path, CLAUDE, mtime, size) for path, mtime, size in _files(claude_root(environ) / "projects", 1, (".jsonl",))]
    codex = codex_root(environ)
    found += [(path, CODEX, mtime, size) for path, mtime, size in _files(codex / "sessions", 3, (".jsonl", ".jsonl.zst"))]
    found += [(path, CODEX, mtime, size) for path, mtime, size in
              _files(codex / "archived_sessions", 0, (".jsonl", ".jsonl.zst"))]
    found = [row for row in found if row[2] >= cut]
    found.sort(key=lambda row: -row[2])
    return found[:limit]


def short(text, limit) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def clean_request(text) -> str:
    text = text or ""
    for marker in REQ_MARKERS:
        at = text.rfind(marker)
        if at >= 0:
            text = text[at + len(marker):]
            text = text[:min([text.find(end) for end in REQ_ENDS if text.find(end) >= 0] or [len(text)])]
            break
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.DOTALL)
    return text.strip()


def fingerprint(text) -> str:
    """The request without whitespace and punctuation, its first 200 characters hashed; '' for one too short."""
    key = re.sub(r"[\s\W_]+", "", text or "")[:200]
    return hashlib.sha1(key.encode()).hexdigest()[:16] if len(key) >= 6 else ""


def _text_of(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_text_of(item) for item in value)
    if isinstance(value, dict):
        return _text_of(value.get("text") or value.get("content") or value.get("output") or "")
    return ""


def _tool_step(name, args) -> str:
    if not isinstance(args, dict):
        return short(f"{name} {args}", STEP_CHARS)
    if name == "Bash":
        said = args.get("description")
        return short(f"$ {args.get('command', '')}" + (f"  # {said}" if said else ""), STEP_CHARS)
    for key in ("file_path", "path", "notebook_path"):
        if key in args:
            return short(f"{name} {args[key]}", STEP_CHARS)
    if name in ("Agent", "Task"):
        return short(f"{name}: {args.get('description', '')}", STEP_CHARS)
    if name in ("Grep", "Glob"):
        return short(f"{name} {args.get('pattern', '')} {args.get('path', '')}", STEP_CHARS)
    return short(f"{name} {json.dumps(args, ensure_ascii=False)}", STEP_CHARS)


class _Turn:
    def __init__(self, kind, path, line, ts, request, cwd, branch, session):
        self.d = {"src": kind, "file": str(path), "start": line, "end": line, "ts": ts or "", "cwd": cwd or "",
                  "branch": branch or "", "session": session, "request": request, "steps": [], "final": "", "model": ""}
        self.stream = [("请求", line, request)]

    def add(self, kind, line, text):
        self.d["end"] = max(self.d["end"], line)
        if not text:
            return
        if kind == "步骤":
            self.d["steps"].append(text)
        elif kind == "AI":
            self.d["final"] = text
        self.stream.append((kind, line, text))

    def done(self):
        d = self.d
        if not d["request"] or (not d["steps"] and not d["final"]):
            return None
        d["fp"] = fingerprint(d["request"])
        d["id"] = hashlib.sha1(f"{d['file']}:{d['start']}".encode()).hexdigest()[:12]
        windows, buf, at = [], "", self.stream[0][1]
        for kind, line, text in self.stream:
            piece = f"[{kind}] {short(text, 1500)}\n"
            if buf and len(buf) + len(piece) > WINDOW:
                windows.append((at, buf))
                buf, at = "", line
            buf += piece
        if buf:
            windows.append((at, buf))
        d["windows"] = windows
        return d


def _lines(path):
    if path.name.endswith(".zst"):
        import zstandard  # ImportError: the caller counts the file as skipped.
        with open(path, "rb") as fh:
            stream = zstandard.ZstdDecompressor().stream_reader(fh)
            yield from enumerate(io.TextIOWrapper(stream, encoding="utf-8", errors="replace"), 1)
        return
    with open(path, encoding="utf-8", errors="replace") as fh:
        yield from enumerate(fh, 1)


def _records(path):
    for number, line in _lines(path):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield number, record


def _marked(raw) -> bool:
    return any(marker in raw for marker in COVEY_MARKERS)


def claude_turns(path):
    current, cwd, branch, model = None, "", "", ""
    session = Path(path).stem
    for number, record in _records(Path(path)):
        cwd = record.get("cwd") or cwd
        branch = record.get("gitBranch") or branch
        kind, message, ts = record.get("type"), record.get("message") or {}, record.get("timestamp", "")
        content = message.get("content") if isinstance(message, dict) else None
        if kind == "user" and not record.get("isMeta") and not record.get("isSidechain"):
            texts = [content] if isinstance(content, str) else \
                [block.get("text", "") for block in content or [] if isinstance(block, dict) and block.get("type") == "text"]
            raw = "\n".join(texts).strip()
            if raw and not raw.startswith(NOISE_USER) and (request := clean_request(raw)):
                if current and (done := current.done()):
                    yield done
                current = _Turn(CLAUDE, path, number, ts, request, cwd, branch, session)
                current.d["covey"] = _marked(raw)
                continue
            if current and isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        current.add("输出", number, short(_text_of(block.get("content")), 300))
        elif kind == "assistant" and current and isinstance(content, list):
            model = message.get("model") or model
            current.d["model"] = model
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    current.add("AI", number, block.get("text", ""))
                elif block.get("type") == "tool_use":
                    current.add("步骤", number, _tool_step(block.get("name"), block.get("input")))
    if current and (done := current.done()):
        yield done


def codex_turns(path):
    found = UUID.search(Path(path).name)
    session = found.group(0) if found else Path(path).name
    current, cwd, model = None, "", ""
    for number, record in _records(Path(path)):
        payload, ts = record.get("payload") or {}, record.get("timestamp", "")
        if record.get("type") in ("session_meta", "turn_context") and isinstance(payload, dict):
            cwd = payload.get("cwd") or cwd
            model = payload.get("model") or model
            continue
        if record.get("type") != "response_item" or not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if kind == "message" and payload.get("role") == "user":
            raw = _text_of(payload.get("content")).strip()
            if raw and not raw.startswith(CODEX_INJECT) and (request := clean_request(raw)):
                if current and (done := current.done()):
                    yield done
                current = _Turn(CODEX, path, number, ts, request, cwd, "", session)
                current.d.update(model=model, covey=_marked(raw))
            continue
        if not current:
            continue
        if kind == "message" and payload.get("role") == "assistant":
            current.add("AI", number, _text_of(payload.get("content")))
        elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
            arg = payload.get("arguments") or payload.get("input") or payload.get("action") or ""
            try:
                arg = json.loads(arg) if isinstance(arg, str) and arg.startswith("{") else arg
            except ValueError:
                pass
            if isinstance(arg, dict) and ("cmd" in arg or "command" in arg):
                command = arg.get("cmd") or arg.get("command")
                current.add("步骤", number, short("$ " + (" ".join(command) if isinstance(command, list) else str(command)),
                                                 STEP_CHARS))
            elif isinstance(arg, str) and "*** Begin Patch" in arg:
                files = re.findall(r"\*\*\* (?:Update|Add|Delete) File: (\S+)", arg)
                current.add("步骤", number, short("改文件 " + " ".join(files), STEP_CHARS))
            else:
                current.add("步骤", number, short(f"{payload.get('name')} {arg}", STEP_CHARS))
        elif kind in ("function_call_output", "custom_tool_call_output"):
            current.add("输出", number, short(_text_of(payload.get("output")), 300))
    if current and (done := current.done()):
        yield done


def turns(path, kind):
    """The turns of one session file (``kind`` CLAUDE or CODEX), in order. ImportError for a ``.zst`` without ``zstandard``."""
    return claude_turns(path) if kind == CLAUDE else codex_turns(path)


def covey_sessions(state_dir) -> set[str]:
    """The native session ids the state directory's ``session_index.jsonl`` says Covey ran."""
    found = set()
    try:
        with open(Path(state_dir) / "session_index.jsonl", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    sid = json.loads(line).get("session_id")
                except (ValueError, AttributeError):
                    continue
                if isinstance(sid, str) and sid:
                    found.add(sid)
    except OSError:
        pass
    return found


def _under(path, root) -> bool:
    path, root = os.path.normpath(str(path)), os.path.normpath(str(root))
    return path == root or path.startswith(root.rstrip("/") + "/")


def covey_session(found, *, data_root="", known=()) -> bool:
    """Whether the turns ``found`` of one session (the first is enough) are of a session Covey ran itself."""
    if not found:
        return False
    first = found[0]
    if first.get("session") in known:
        return True
    if data_root and first.get("cwd") and _under(first["cwd"], data_root):
        return True
    return bool(first.get("covey"))
