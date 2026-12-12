"""条件回看 (docs/usage.md 条件回看): a revisit (core/revisits.py) that also names a
check, one command the Bridge runs every few minutes on its own, no model in it, and wakes the topic the moment it says
the thing waited on has happened; the revisit's minutes are then the latest it looks, met or not.

The check a topic writes, ``revisit.check`` in its checkpoint: ``{"run": [argv], "every": minutes, "when": "ok"|"changed",
"cwd": "/abs/dir"}``. ``run`` is an argument list run as it is, never through a shell (a shell as its program is refused,
``SHELLS``): exit 0 is met, 1 not yet, anything else (or no exit within TIMEOUT seconds, or no start) an error. With
``when`` ``changed`` the first result that is not an error is the baseline and a later one that differs (exit code and
output) is met: what was there when it was set counts as seen. ``every`` is kept within EVERY_MIN and EVERY_MAX minutes;
``cwd`` (absolute) defaults to the topic's home.

A 周期任务 may have a check too (core/schedules.py ``check_of``, app/panels/schedules.py): its time comes each time the result
turns met, not once (``edge``): with ``ok`` when exit 0 follows a run that was not, with ``changed`` when the result differs
from the one before; what is there when it is set counts as seen.

``parse`` reads the checkpoint's field (a dict, or a str that says what is wrong); ``armed`` is the record's ``check`` the
first time (run at once: a command that cannot start is known within a tick, and ``changed`` gets its baseline);
``judge`` turns one run into what the record keeps; ``run`` runs it: a session of its own, stdin closed, stdout and stderr
read as they come with at most OUTPUT_BYTES kept, the group stopped (core/process.py stop_group) past TIMEOUT. Standard
library and core only.
"""
from __future__ import annotations

import hashlib
import os
import select
import shlex
import subprocess
import time

from covey.core.process import stop_group

EVERY_MIN, EVERY_MAX, EVERY_DEFAULT = 1, 24 * 60, 5  # Minutes between two runs.
TIMEOUT = 30  # Seconds one run may take before its group is stopped.
OUTPUT_BYTES = 4096  # Of stdout and stderr, kept of one run; the rest is read and dropped.
SAID_CHARS = 300  # Of a run's output, kept in the record and told to the turn.
ERRORS_MAX = 3  # Errors in a row that end the check and wake the topic with the last one.
ARGS_MAX, ARG_CHARS = 32, 1000
WORKERS = 2  # Checks run at once.
OK, CHANGED = "ok", "changed"
MET, NOT_YET, ERROR = "met", "not", "error"
# Programs that are a shell or run their arguments as one: a check is one command, never a script.
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "mksh", "fish", "csh", "tcsh", "busybox", "env", "sudo", "su",
                    "xargs", "nohup", "setsid", "script", "eval", "exec", "osascript"})


def enabled() -> bool:
    """条件回看与条件触发默认开启。"""
    return True


def parse(raw) -> dict | str:
    """The checkpoint's ``revisit.check`` as {run, every, when, cwd}; a str (Chinese, told to the topic) that says what is
    wrong with it otherwise."""
    if not isinstance(raw, dict):
        return "check 要写成 {\"run\": [命令, 参数…]}"
    argv = raw.get("run")
    if isinstance(argv, str):
        return "run 要写成参数列表，不经 shell：如 [\"test\", \"-e\", \"/abs/path\"]"
    if not isinstance(argv, list) or not argv or len(argv) > ARGS_MAX \
            or any(not isinstance(arg, str) or len(arg) > ARG_CHARS or "\0" in arg for arg in argv):
        return f"run 要是 1–{ARGS_MAX} 个字符串的列表"
    program = os.path.basename(argv[0].strip())
    if not program:
        return "run 的第一项要是命令"
    if program in SHELLS:
        return f"run 不能是 shell 或替别人起命令的程序（{program}）：写成一条命令和它的参数"
    every = raw.get("every", EVERY_DEFAULT)
    if isinstance(every, bool) or not isinstance(every, (int, float)) or every != every:
        return "every 要是分钟数"
    when = raw.get("when", OK)
    if when not in (OK, CHANGED):
        return "when 只能是 \"ok\"（退出码 0 算满足）或 \"changed\"（结果变了算满足）"
    cwd = raw.get("cwd", "")
    if cwd not in ("", None) and (not isinstance(cwd, str) or not os.path.isabs(cwd)):
        return "cwd 要是绝对路径"
    return {"run": list(argv), "every": int(min(max(round(every), EVERY_MIN), EVERY_MAX)), "when": when,
            "cwd": cwd or ""}


def armed(spec, now, *, patient=False) -> dict:
    """A record's ``check`` for ``spec`` (``parse``), its first run due at ``now``. ``patient``: an error at its first run is
    one of ERRORS_MAX like any other (the turn that set it was woken by the error of the one before), not a wake at once."""
    return {**spec, "next_at": now, "runs": 0, "errors": 0, "base": None, "last": {}, "patient": bool(patient)}


def shown(argv, chars=80) -> str:
    """The command as a shell would read it, cut to ``chars``: what the 看板, the page and the turn are shown."""
    text = shlex.join(str(arg) for arg in argv or ())
    return text if len(text) <= chars else text[:chars - 1] + "…"


def said(out: bytes) -> str:
    """A run's output as words: decoded, on one line, at most SAID_CHARS."""
    text = " ".join(out.decode("utf-8", "replace").split())
    return text if len(text) <= SAID_CHARS else text[:SAID_CHARS - 1] + "…"


def judge(check, result, now) -> tuple:
    """(``check`` after the run ``result`` ({code, out, why}), what it found: MET, NOT_YET or ERROR, its words). The baseline
    of ``changed`` is taken from its first run that is not an error; ERRORS_MAX errors in a row, or one at the first run
    of a check that is not ``patient``, are ERROR, any fewer NOT_YET."""
    code, out, why = result.get("code"), result.get("out") or b"", result.get("why") or ""
    words = why or said(out) or f"退出码 {code}"
    runs = int(check.get("runs") or 0) + 1
    new = {**check, "runs": runs, "next_at": now + int(check.get("every") or EVERY_DEFAULT) * 60}
    if code is None or (check.get("when") != CHANGED and code not in (0, 1)):
        if code is not None:
            words = f"退出码 {code}：{said(out) or '没有输出'}"
        errors = int(check.get("errors") or 0) + 1
        new.update(errors=errors, last={"at": now, "found": ERROR, "said": words})
        first = runs == 1 and not check.get("patient")
        return new, (ERROR if errors >= ERRORS_MAX or first else NOT_YET), words
    new["errors"] = 0
    if check.get("when") == CHANGED:
        digest = hashlib.sha256(f"{code}\0".encode() + out).hexdigest()[:16]
        if check.get("base") is None:
            new.update(base=digest, last={"at": now, "found": NOT_YET, "said": words})
            return new, NOT_YET, words
        found = MET if digest != check.get("base") else NOT_YET
    else:
        found = MET if code == 0 else NOT_YET
    new["last"] = {"at": now, "found": found, "said": words}
    return new, found, words


def edge(check, result, now) -> tuple:
    """(``check`` of a 周期任务 after the run ``result``, what it found: MET (it turned met: a new one), NOT_YET or ERROR (ERRORS_MAX
    errors in a row), its words). Its first run that is not an error is the baseline (``met``, ``base``), never MET. MET's
    ``check`` takes the new result as seen; one that cannot be acted on now keeps the old (``met``, ``base``) to find it
    again at the next run."""
    code, out, why = result.get("code"), result.get("out") or b"", result.get("why") or ""
    words = why or said(out) or f"退出码 {code}"
    new = {**check, "runs": int(check.get("runs") or 0) + 1}
    changed = check.get("when") == CHANGED
    if code is None or (not changed and code not in (0, 1)):
        if code is not None:
            words = f"退出码 {code}：{said(out) or '没有输出'}"
        errors = int(check.get("errors") or 0) + 1
        new.update(errors=errors, last={"at": now, "found": ERROR, "said": words})
        return new, (ERROR if errors >= ERRORS_MAX else NOT_YET), words
    new["errors"] = 0
    if changed:
        digest = hashlib.sha256(f"{code}\0".encode() + out).hexdigest()[:16]
        found = MET if check.get("base") not in (None, digest) else NOT_YET
        new["base"] = digest
    else:
        met = code == 0
        found = MET if met and check.get("met") is False else NOT_YET
        new["met"] = met
    new["last"] = {"at": now, "found": found, "said": words}
    return new, found, words


def run(argv, *, cwd, env, timeout=TIMEOUT, cap=OUTPUT_BYTES, started=None, clock=time.monotonic) -> dict:
    """``argv`` run in ``cwd`` with ``env``: {code (None when it did not start or end in time), out (at most ``cap`` bytes of
    stdout and stderr), why (Chinese, '' when it ran)}. ``started(process)`` once it runs (to stop it on the Bridge's
    stop). Never raises for the command's sake."""
    if not os.path.isdir(cwd):
        return {"code": None, "out": b"", "why": f"目录不存在：{cwd}"}
    try:
        process = subprocess.Popen(list(argv), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    except FileNotFoundError:
        return {"code": None, "out": b"", "why": f"找不到命令：{argv[0]}"}
    except PermissionError:
        return {"code": None, "out": b"", "why": f"没有权限执行：{argv[0]}"}
    except (OSError, ValueError) as exc:
        return {"code": None, "out": b"", "why": f"起不来（{type(exc).__name__}）"}
    if started is not None:
        started(process)
    kept, deadline, late = bytearray(), clock() + timeout, f"超过 {timeout} 秒没跑完，已停"
    try:
        fd = process.stdout.fileno()
        while True:
            left = deadline - clock()
            if left <= 0:
                stop_group(process, grace=2)
                return {"code": None, "out": bytes(kept), "why": late}
            ready, _, _ = select.select([fd], [], [], min(left, 1.0))
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            if len(kept) < cap:
                kept.extend(chunk[:cap - len(kept)])
        try:
            code = process.wait(timeout=max(deadline - clock(), 0.1))
        except subprocess.TimeoutExpired:
            stop_group(process, grace=2)
            return {"code": None, "out": bytes(kept), "why": late}
    finally:
        process.stdout.close()
    return {"code": code, "out": bytes(kept), "why": ""}
