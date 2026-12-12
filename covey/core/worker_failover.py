"""普通话题自动备用: which equivalent model an ordinary topic moves to when its route is out, and the records that say so.

The rules are the owner's (core/butler_settings.py WorkerFailover, off by default, set on the web page's 设置 「模型」). A
topic whose turn failed on a lasting limit of its route moves to the target of the first rule that matches the route
(``rule_for``): a quota spent or a rate limit that holds on, judged as the butler's backup is (core/scheduler_failover.py
``should_failover``: the error is the route's own pool, the limit was retried already or resets minutes off), or a server
fault (404, 5xx, a dropped connection) twice in a row (``decide``). The route it left rests for a while (``rest``,
``<state>/worker-failover.json``), and no topic moves onto a route that rests. A topic moves once a round at most: the
turns that retried one another (``retry_of``) are one round, and one of them that moved already (``switched_in_round``)
keeps the rest where they are, so a topic never goes back and forth. One that would move to another Harness while a
repository it writes has uncommitted changes (``unsaved``) does not move by itself: its card says what to check first,
and 用备用模型接着做 moves it with that check in the handoff (app/launch/switch_handoff.py).

On record: the topic's ``worker_failover`` (FIELD: the binding it left and the one it is on, why, when, whether by
itself; the web page's bar and 切回原模型 read it through ``status``), the failed job's ``worker_failover_state`` (STATE:
switched, held, skipped) with ``worker_failover_note``. The Bridge's side (the move itself, the clicks) is
app/turns/worker_failover.py.
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import time
from pathlib import Path

from covey.core import butler, butler_settings, devices, failure, scheduler_failover, turn_source
from covey.core.butler_settings import WorkerFailover, WorkerRoute, WorkerRule
from covey.core.jobs import find_job_record
from covey.core.locks import resource_lock
from covey.core.model_names import model_name
from covey.core.process import kill_group
from covey.core.state import Unreadable, read_for_write, read_object, write_json
from covey.core.topic_repos import of_topic
from covey.core.topics import topic_file

FILE = "worker-failover.json"
LOCK_NAME = "worker-failover"
FIELD = "worker_failover"  # topic.json: the move a topic is on now.
STATE, NOTE = "worker_failover_state", "worker_failover_note"  # The failed job's record: what became of its move.
SWITCHED, HELD, SKIPPED = "switched", "held", "skipped"
LIMITS = ("rate_limited", "quota_exhausted", "server_fault")
REFUSALS = ("policy", "policy_refusal")  # core/failure.py failure_code of a safety refusal: Claude Code's stop, a backend's error.
FAULT_STREAK = 2  # Server faults in a row on one route before a topic moves off it.
# How long a route rests after a topic moved off it, when its limit said no reset time.
REST_SECONDS = {"rate_limited": 15 * 60, "server_fault": 10 * 60, "quota_exhausted": 60 * 60}
CHAIN_STEPS = 40  # Of a round's turns (``chain``), at most these are read back.
STATUS_SECONDS = 5  # One ``git status`` of a repository a topic writes.
REASONS = {"rate_limited": "限流", "quota_exhausted": "额度用完", "server_fault": "上游连续出错",
           "policy": "安全拒答", "policy_refusal": "安全拒答"}


def triple(route) -> dict:
    """{harness, model, effort} of a WorkerRoute, as the records and the web page hold a binding."""
    return {"harness": route.harness, "model": route.model, "effort": route.effort}


def rule_for(pool: WorkerFailover, harness: str, model: str) -> WorkerRule | None:
    """The first of ``pool``'s rules whose source is ``harness`` with ``model`` (a source with no model: any of its models)
    and whose target is another route; None when none is."""
    for rule in pool.rules:
        if rule.source.harness != harness or (rule.source.model and rule.source.model != model):
            continue
        if (rule.target.harness, rule.target.model) != (harness, model):
            return rule
    return None


def offer(pool: WorkerFailover, record) -> WorkerRoute | None:
    """The route 用备用模型接着做 moves ``record``'s topic to, or None: the pool is on, the turn failed on a limit or a safety
    refusal and has not gone on since, its topic can be switched (it names its Harness and binding) and a rule matches the
    route it ran on."""
    if not pool.enabled or not record or record.get("retried_by"):
        return None
    if failure.failure_code(record) not in LIMITS + REFUSALS:
        return None
    if not (record.get("topic_id") and record.get("backend") and record.get("binding_revision")):
        return None
    rule = rule_for(pool, str(record["backend"]), str(record.get("model") or ""))
    return rule.target if rule else None


STALE = "switched since"  # ``unfit``: the topic changed its binding after the turn ran (its card is stale).


def unfit(record, topic) -> str:
    """Why ``record``'s topic (its topic.json, ``topic``) is none the 备用池 moves; '' when it is an ordinary topic still on
    the binding the turn ran on. The butler, a project's lead (their backup is the 备用调度模型, app/turns/scheduler_failover.py),
    a 咨询通道, a 代答 topic (its model is the 代答 setting's), one on a device (its Harnesses are the device's), a frozen one and a
    协作 ask's turn are not; nor a topic switched since (STALE)."""
    if butler.traits(record.get("topic_id"), record.get("chat_id")) is not butler.TOPIC:
        return "not an ordinary topic"
    if not turn_source.behavior(record).own_delivery:
        return "a collaboration ask"
    if not topic:
        return "no topic"
    if topic.get("proxy"):
        return "a proxy topic"
    if topic.get("retired"):
        return "a retired topic"
    if devices.device_shaped(str(topic.get("workdir") or "")):  # Whether the device switch is on now or not.
        return "on a device"
    if (topic.get("harness_id") != record.get("backend")
            or int(topic.get("binding_revision") or 1) != int(record.get("binding_revision") or 0)):
        return STALE
    return ""


def chain(state_dir, record) -> list:
    """``record`` and the turns it retried, back to the round's first (``retry_of``), at most CHAIN_STEPS."""
    found, seen = [record], {record.get("key")}
    while len(found) < CHAIN_STEPS:
        earlier = str(found[-1].get("retry_of") or "")
        if not earlier or earlier in seen:
            break
        previous = find_job_record(Path(state_dir), earlier)
        if not isinstance(previous, dict):
            break
        seen.add(earlier)
        found.append(previous)
    return found


def switched_in_round(state_dir, record) -> bool:
    """Whether a turn of ``record``'s round (``chain``) already moved its topic to a backup model."""
    return any(item.get(STATE) == SWITCHED for item in chain(state_dir, record))


def decide(state_dir, record, target: WorkerRoute, *, claude_snapshot=None, now=None) -> tuple[bool, str]:
    """(whether ``record``'s failure takes its topic off its route to ``target``, why): a spent quota or a lasting rate limit of
    the route's own pool (core/scheduler_failover.py should_failover), or the route's second server fault in a row (this
    turn was itself the automatic retry after one, ``auto_fault``, or the pool's streak has two)."""
    now = time.time() if now is None else now
    harness, model = str(record.get("backend") or ""), str(record.get("model") or "")
    code = failure.failure_code(record)
    if code in ("quota_exhausted", "rate_limited"):
        return scheduler_failover.should_failover(state_dir, harness, model, record, triple(target),
                                                  claude_snapshot=claude_snapshot, now=now)
    if code != "server_fault":
        return False, f"unsupported_code:{code or 'none'}"
    active = scheduler_failover.pool_identity(state_dir, harness, model)
    if active["key"] and active["key"] == scheduler_failover.pool_identity(state_dir, target.harness, target.model)["key"]:
        return False, "same_pool_backup"
    if int(record.get("auto_fault") or 0) >= 1:
        return True, "repeated_server_fault"
    hits = scheduler_failover.note_hit(state_dir, f"{active['key']}#fault", str(record.get("key") or ""), now)
    return (True, "repeated_server_fault") if hits >= FAULT_STREAK else (False, "single_server_fault")


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def _pool_key(state_dir, harness, model) -> str:
    return scheduler_failover.pool_identity(state_dir, harness, model)["key"] or f"{harness}:{model}"


def rest(state_dir, harness: str, model: str, code: str, reset_at=None, now=None) -> float:
    """Put the route ``harness``/``model`` to rest after a topic moved off it on ``code``: until its limit's reset when one is
    known, else REST_SECONDS; until when. Routes whose rest is over are dropped. 0 when the file cannot be read now."""
    now = time.time() if now is None else now
    known = isinstance(reset_at, (int, float)) and not isinstance(reset_at, bool) and float(reset_at) > now
    until = float(reset_at) if known else now + REST_SECONDS.get(code, REST_SECONDS["rate_limited"])
    with resource_lock(LOCK_NAME, state_dir):
        try:
            saved = read_for_write(path(state_dir))
        except Unreadable:
            return 0.0
        resting_now = {key: entry for key, entry in (saved.get("resting") or {}).items()
                       if isinstance(entry, dict) and float(entry.get("until") or 0) > now}
        resting_now[_pool_key(state_dir, harness, model)] = {"until": until, "code": code, "at": now,
                                                             "harness": harness, "model": model}
        write_json(path(state_dir), {"schema_version": 1, "resting": resting_now}, ensure_ascii=False, indent=1)
    return until


def resting(state_dir, harness: str, model: str, now=None) -> float:
    """Until when the route ``harness``/``model`` rests (``rest``); 0 when it does not."""
    now = time.time() if now is None else now
    entry = (read_object(path(state_dir)).get("resting") or {}).get(_pool_key(state_dir, harness, model))
    until = float(entry.get("until") or 0) if isinstance(entry, dict) else 0.0
    return until if until > now else 0.0


def _status(directory: str) -> dict:
    """What ``git status`` says of ``directory``: ``changes`` (entries in all), ``staged``, ``unstaged`` (a conflict among
    them), ``untracked`` and ``head`` (its commit's first 8 characters, '' before the first commit); {"changes": -1} when git
    could not tell. It takes no lock (``--no-optional-locks``: the directory may be a checkout another topic is committing
    in), and at STATUS_SECONDS its whole process group is stopped."""
    unread = {"changes": -1}
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        proc = subprocess.Popen(["git", "--no-optional-locks", "-C", directory, "status", "--porcelain=v2", "--branch"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                env=env, start_new_session=True)
    except OSError:
        return unread
    try:
        out, _ = proc.communicate(timeout=STATUS_SECONDS)
    except subprocess.TimeoutExpired:
        kill_group(proc.pid)
        with contextlib.suppress(subprocess.TimeoutExpired, OSError, ValueError):
            proc.communicate(timeout=5)
        return unread
    if proc.returncode != 0:
        return unread
    found = {"changes": 0, "staged": 0, "unstaged": 0, "untracked": 0, "head": ""}
    for line in (out or "").splitlines():
        if line.startswith("# branch.oid "):
            head = line.split()[-1]
            found["head"] = "" if head == "(initial)" else head[:8]
        elif line.startswith("? "):
            found["changes"] += 1
            found["untracked"] += 1
        elif line[:2] in ("1 ", "2 ", "u ") and len(line) > 4:
            found["changes"] += 1
            found["staged"] += line[2] != "." and line[0] != "u"
            found["unstaged"] += line[3] != "." or line[0] == "u"
    return found


def unsaved(topic) -> list:
    """The repositories the topic (its topic.json, ``topic``) writes that have uncommitted changes now: its write worktrees
    (core/topic_repos.py) and its own directory when that is a git checkout; [{name, path, changes, staged, unstaged,
    untracked, head}] (``_status``: what the handoff tells apart, and the commit they sat on when the move was made),
    ``changes`` -1 alone where git could not tell (counted as changed: nothing moves blind). Directories that are gone are
    left out."""
    places = [(repo.name, repo.worktree or repo.path) for repo in of_topic(topic) if repo.mode == "write"]
    workdir = str(topic.get("workdir") or "")
    if workdir and (Path(workdir) / ".git").exists():
        places.append((Path(workdir).name, workdir))
    found, seen = [], set()
    for name, where in places:
        if not where or where in seen or not Path(where).is_dir():
            continue
        seen.add(where)
        state = _status(where)
        if state["changes"]:
            found.append({"name": name, "path": where, **state})
    return found


def tree_words(trees) -> str:
    """Where the changes to check are, in a few words: 'covey（3 处没提交）、notes（状态未读到）'."""
    return "、".join(f"{tree['name']}（{'状态未读到' if tree['changes'] < 0 else str(tree['changes']) + ' 处没提交'}）"
                    for tree in trees)


def _kinds(tree) -> str:
    """A repository's uncommitted entries by kind and the commit they sat on, as a move recorded them (one recorded before
    the kinds were has its count alone: a topic.json's ``failover`` outlives the release that wrote it)."""
    if "staged" not in tree:
        return f"{tree['changes']} 处"
    kinds = "、".join(f"{word} {tree[key]} 处" for key, word in (("staged", "已暂存"), ("unstaged", "未暂存"),
                                                                ("untracked", "未跟踪的新文件")) if tree[key])
    return kinds + (f"，切换时 HEAD 在 {tree['head']}" if tree.get("head") else "")


def check_line(trees) -> str:
    """The handoff's lines (app/launch/switch_handoff.py failover_lines) for the write repositories the move found not
    clean. Whose the changes are is not known: the turn before may have left them, or the owner's hand, or another topic
    sharing the checkout. So they are never said to be the previous model's: the next one sorts them against this task,
    staged, unstaged and new files apart, and goes on only with what it can tell is this task's. A repository whose state
    git could not read (``changes`` -1) is said apart: nothing is known of it."""
    read = [tree for tree in trees if tree["changes"] > 0]
    unread = [tree for tree in trees if tree["changes"] < 0]
    lines = ""
    if read:
        places = "；".join(f"{tree['name']}：{tree['path']}（{_kinds(tree)}）" for tree in read)
        lines += ("- 这些写仓里有没提交的内容，来源待核实，不一定是上一个模型留的（" + places + "）。开工前在每个目录分别看"
                  "已暂存（git diff --cached）、未暂存（git diff）和未跟踪的新文件（git status），对照本轮任务只续做能确认属于"
                  "本任务的部分；确认不了的不动，也不要整个回滚或覆盖。\n")
    if unread:
        places = "；".join(f"{tree['name']}：{tree['path']}" for tree in unread)
        lines += ("- 这些写仓的状态未读到（" + places + "）：开工前先跑 git status 看有没有没提交的内容，有就照样对照本轮任务"
                  "核实归属。\n")
    return lines


BINDING = (("harness", "harness_id"), ("model", "model"), ("effort", "effort"), ("work_mode", "work_mode"))


def mark(outgoing: dict, incoming: dict, code: str, *, automatic: bool, job_id, now=None) -> dict:
    """The topic.json FIELD of a move from the binding ``outgoing`` to ``incoming`` (app/binding.py switch_topic's), each
    side's work mode too, so 切回原模型 puts back the mode it left."""
    return {"from": {key: str(outgoing.get(name) or "") for key, name in BINDING},
            "to": {key: str(incoming.get(name) or "") for key, name in BINDING},
            "reason": code, "auto": bool(automatic), "job_id": job_id, "at": time.time() if now is None else now}


def status(topic) -> dict | None:
    """The move ``topic`` (its topic.json) is on now: its FIELD while the topic still runs on the backup it moved to, else
    None (it was switched back, or the owner switched it to something else since)."""
    found = topic.get(FIELD) if isinstance(topic, dict) else None
    if not isinstance(found, dict) or not isinstance(found.get("to"), dict) or not isinstance(found.get("from"), dict):
        return None
    if (str(topic.get("harness_id") or ""), str(topic.get("model") or "")) != (found["to"].get("harness"),
                                                                                found["to"].get("model")):
        return None
    return found


def route_words(harness: str, model: str) -> str:
    """A route as cards name it: 'Antigravity · Gemini 4 Neon', a provider's route kept ('Antigravity · flux/Gemini 4 Neon')
    so two routes of one model read apart."""
    name = model_name(model) or model
    prefix = model.rsplit("/", 1)[0] + "/" if "/" in model else ""
    return " · ".join(part for part in (failure.HARNESS_NAMES.get(harness, harness), prefix + name) if part)


def offered(state_dir, record) -> WorkerRoute | None:
    """``offer`` by the 备用池 as main-thread.json says it now, to a topic it may move (``unfit``, its topic.json read only
    once a rule matches): what every way to the move asks, the cards' button, the page's and the click itself."""
    found = offer(butler_settings.load(state_dir).worker_failover, record)
    if found is None or unfit(record, read_object(topic_file(state_dir, record["topic_id"]))):
        return None
    return found
