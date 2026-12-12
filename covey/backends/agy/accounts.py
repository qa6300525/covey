"""Several Google accounts for Antigravity on this machine (docs/quota.md Antigravity 多账号): when a turn's account has spent
its 5-hour or weekly quota of the model's group, or its login stopped working, the next account takes over, in a
conversation of its own: a conversation goes on only on the account it began on (T1208).

A conversation's account (``sessions.json``, ``Records.bind``) is the one its turns ran on; a turn that resumes it runs
there (``Turn.first``), whichever is the group's active one. When that account is held out (spent, signed out, paused),
no longer listed or not the one 只用这个号 names, the conversation does not go on (``session_refusal``, asked before the
turn starts: app/turns/sessions.py ``relay`` clears the topic's pointer, and its next turn starts a new conversation on
the account ``pick`` gives, handed what the topic did: app/launch/switch_handoff.py ``relay_note``). A turn whose account
runs out midway no longer goes on in another (``Turn.switch`` gives the core nothing): it ends as 额度用完 with the next
account already the group's active one and a reset a moment off (``Turn.settle``), so the core's retry starts it again
there within a minute or two (app/turns/auto_retry.py QUOTA), in a new conversation as above.

Off unless the data home's ``agy-accounts.json`` (or the file COVEY_AGY_ACCOUNTS names) lists two accounts or more::

    {"accounts": [{"name": "主号"}, {"name": "副号", "home": "/absolute/.agy-accounts/b"}]}

The account without ``home`` is this machine's own login (the real HOME); each ``home`` is an account directory signed
in with ``agy-as`` (backends/agy/account_homes.py), whose turns run in a HOME made for the turn (``AccountHome``: the
real home's entries linked, the login the account's, the conversations shared). The list's order breaks ties (``rank``);
with ``"switch": "order"`` (the default ``"reset"``) it is the order accounts are taken in (``ordered``, 名单顺序).
``"enabled": false`` turns the whole file off with it kept, ``"enabled": false`` on a row that account.

Which account a turn starts on (``pick``): the one 只用这个号 names when there is one (its quota spent, the turn fails and
waits for it); else the group's active one (Gemini and Claude/GPT each have their own: a model's group, ``group_of``),
unless it is held out (``held``: spent until its bucket resets, its login failed, paused, or an account directory not
signed in); then the one ``rank`` puts first of those that are not (重置时间最近: by their last /usage reads, nothing
asked), which becomes the group's active one; with every one held out, the one back first. An account stays the active
one until it fails, so accounts change only on a failure, never back and forth. By order, the list's first that is not
held out (more than NEAR left before the rest) is taken whichever is active: one before it back takes over again.

A failure (``Turn.switch``, under the group's switch lock: one topic picks, those failing beside it take its pick) is
the account's quota only when ``agy -p /usage --output-format json`` (no token spent) shows the group's 5-hour or weekly
bucket at SPENT or below, or agy's own words say a spent quota (QUOTA_WORDS) and /usage shows NEAR or less or says
nothing (it may lag a request behind), or the state already holds it spent (another topic's turn found it out: not
asked again); a passing 429 with quota left changes nothing (the core's retry takes it). The account is then held out
until that bucket resets, the others not held out are asked their /usage at once (one read less than FRESH_READ ago
stands) and the one ``rank`` puts first becomes the group's active one: of those with more than NEAR left, the one whose
quota resets soonest (what it has left is lost at its reset; an account whose window has not started keeps its quota
for later), then those with NEAR or less, then those /usage says nothing of. The next turn starts there, the failed
one's words saying whose bucket, until when, and what the next one has left. An account /usage says nothing of is not taken for signed out
(``unknown``: asked again the next time); an account whose own turn says its login failed is held out until it signs in
again (its login file changes) or a 重新检查 finds it working (``recheck``). With none left the turn fails as 额度用完
(``Turn.settle``), with when the first comes back: within six hours the core's retry waits for it (app/turns/auto_retry.py
QUOTA), later only the card says when. For HOLD_RECHECK after that, a new turn of the group whose accounts are all still
held out is refused before it starts (``refusal``, backends/agy/bridge.py ``start_refusal``) with the same words and
reset, instead of failing on a spent account again.

Every snapshot of the page (``snapshots``, one a model group, core/quota.py's format) is made from the state alone:
which account is active, spent until when, signed out or paused, and the last /usage read of each (taken at a switch or
when the owner asks, ``probe_accounts``); a spare account is never asked on a timer (Google may link accounts seen
taking turns from one machine).

All of it is fail-open: a configuration, state or probe that fails never fails a turn, it is written to the log.

Each account's snapshot row has ``login``, the Google e-mail its own ``cli.log`` last says it signed in as (``login_email``:
that log alone, never the token file; the last one seen is kept in the state's ``logins`` when a log says none), and each
agy entry in ``<state>/quota/`` has ``recent``: the accounts that ran a turn in its group in the last RECENT_DAYS days
(``recent_use``, from ``turns.jsonl``), for the page to draw only the model groups an account really uses.

Records under ``<state>/agy-accounts/``: ``state.json`` ({"active": {group: name}, "spent": {name: {group: epoch}},
"login": {name: {"at", "mark"}}, "unknown": {name: epoch}, "groups": {model: group}, "usage": {name: {"at", "groups"}},
"paused": {name: epoch}, "only": name, "switched": {group: {"at", "from", "to", "why"}}, "logins": {name: e-mail},
"exhausted": {group: {"at", "back"}}}; an older file's one ``active``
name is every group's, its ``login`` epochs hold until then), written under ``state.lock``; ``sessions.json``
({"sessions": {conversation id: {"account", "at"}}}, the latest SESSIONS_LIMIT, under ``sessions.lock``);
``accounts.log`` (each switch and probe; no token, no answer, no prompt) and ``turns.jsonl`` (which account each turn
ran on, its run id).
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
import datetime as dt
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess
import time

from covey.backends.agy.account_homes import CLI, GEMINI, PREFIX, TOKEN, AccountHome, signed_in, sweep
from covey.core import env as cenv
from covey.core import quota
from covey.core.agy_home import ScratchHome
from covey.core.file_lock import file_lock
from covey.core.logs import line_log
from covey.core.paths import data_home
from covey.core.process import kill_group
from covey.core.state import ensure_private_dir, read_json, write_json

ACCOUNTS_CONFIG_ENV = "COVEY_AGY_ACCOUNTS"
CONFIG_FILE = "agy-accounts.json"
FOLDER = "agy-accounts"  # Under the state directory.
NAME_LIMIT = 20
SPENT = 0.01  # A bucket with this fraction left or less is spent.
NEAR = 0.1  # When agy's own words say a spent quota, /usage may lag by a request or two: this much left is spent too.
UNKNOWN_HOLD = 3600  # Seconds a spent account is held out when /usage says no reset.
ELIGIBILITY_HOLD = 1800  # Seconds an account refused for region/eligibility is held out before a recheck.
UNKNOWN_AVOID = 3600  # Seconds a recently unprobeable active account yields to a healthy peer.
PROBE_SECONDS = 30
LOG_LIMIT = 1024 * 1024
TURNS_LIMIT = 1024 * 1024
SNAPSHOT_TTL = 600  # How long the page takes an agy snapshot for current (its windows say when each was read).
# agy's own words for a spent quota (1.5.14's strings: "You have exhausted your quota on this model.", "… your capacity
# on this model. Your quota will reset after 4h12m."), and how long until it is back.
QUOTA_WORDS = re.compile(r"exhausted your (?:quota|capacity)|out of quota|quota.?exhausted|individual quota reached",
                         re.I)
# agy refusing the account itself, not the request (agy 1.5.28's strings: "Eligibility check failed: Your current account
# is not eligible for Antigravity, because it is not currently available in your location.", "This account is not eligible
# for Antigravity.", "Your account is not eligible for Gemini Code Assist at this time.", "Ineligible tier: …"): held out
# ELIGIBILITY_HOLD (``login_row``). A bare "Eligibility check failed" is none of these: agy's own release notes say it
# printed that for a service briefly unavailable or rate-limited at launch too, and what follows it says which
# (backends/agy/errors.py reads a limit or a fault from it).
ELIGIBILITY_WORDS = re.compile(r"not eligible for (?:antigravity|gemini code assist|this service)|account is not eligible|"
                               r"not currently available in your location|\bineligible tier\b", re.I)
RESET_WORDS = re.compile(r"reset after\s+((?:\d+\s*[dhms]\s*)+)", re.I)
GROUPS = ("gemini", "3p")  # The groups agy's /usage has had (its buckets' ids: gemini-5h, 3p-weekly), first on the page.
GROUP_LABELS = {"gemini": "Gemini", "3p": "Claude/GPT"}
PROBE_PARALLEL = 4  # Accounts whose /usage is read at once (probe_accounts).
GROUP_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,20}")  # Another group /usage reports: a source id of its own (agy.<id>).
LOGIN_WORDS = re.compile(r"OAuth: authenticated successfully as (\S+)")  # The line agy's cli.log keeps of a sign-in.
LOG_TAIL = 256 * 1024  # How much of the end of cli.log is read for it.
RECENT_DAYS = 7  # A model group is drawn on the page for an account that ran a turn in it this recently.
FRESH_READ = 120  # Seconds a /usage read stands at a switch: an account read this recently is not asked again.
NEVER = float("inf")  # The reset of an account none of whose buckets' clocks runs (``standing``).
EXHAUSTED = "exhausted"  # In state.json: when a turn of a group last found no account left, and when the first is back.
SESSIONS_FILE, SESSIONS_LIMIT = "sessions.json", 4000  # Each conversation's account (``Records.bind``), the latest kept.
# A turn that ran out midway: its reset this far off, so the core's retry starts it again on the next account at once
# (app/turns/auto_retry.py QUOTA waits for a reset to come, then RESET_AFTER).
RELAY_AFTER = 30
WINDOW_LABELS = {"5h": "5 小时额度", "weekly": "周额度"}
WINDOW_KINDS = {"5h": ("5h", "5 小时"), "weekly": ("7d", "周")}  # /usage's window -> the snapshot's kind and label.


SWITCH_RULES = ("reset", "order")  # agy-accounts.json's "switch": 重置时间最近 (the default) or 名单顺序 (``rank``).


@dataclass(frozen=True)
class Account:
    name: str
    home: Path | None  # None: this machine's own login, the real HOME.


class Accounts(list):
    """``load``'s accounts in the file's order; ``by_order`` when its ``"switch"`` is ``"order"``: of those a turn may go
    on in, the first in the list is taken, not the one whose quota resets soonest (``rank``)."""
    by_order = False


def ordered(accounts) -> bool:
    """Whether ``accounts`` (``load``'s) take the next account by the list's order (名单顺序)."""
    return bool(getattr(accounts, "by_order", False))


def config_path(environ=None) -> Path:
    value = str(cenv.get(ACCOUNTS_CONFIG_ENV, "", environ) or "").strip()
    return Path(value).expanduser() if value else data_home() / CONFIG_FILE


def load(environ=None) -> list[Account]:
    """The configured accounts (``Accounts``, ``by_order`` with ``"switch": "order"``); [] when there is no file, it is
    turned off or lists fewer than two (one account is the machine's own login: nothing to switch to). ValueError when
    it cannot be used."""
    path = config_path(environ)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} 读不了：{type(exc).__name__}") from None
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        raise ValueError(f"{path} 要有 accounts 列表")
    if data.get("enabled") is False:
        return []
    rule = data.get("switch", SWITCH_RULES[0])
    if rule not in SWITCH_RULES:
        raise ValueError(f"{path}：switch 只能是 reset（重置时间最近）或 order（名单顺序）")
    accounts, names = Accounts(), set()
    accounts.by_order = rule == "order"
    for row in data["accounts"]:
        name = str(row.get("name") or "").strip() if isinstance(row, dict) else ""
        home = row.get("home") if isinstance(row, dict) else None
        if not name or len(name) > NAME_LIMIT or name in names:
            raise ValueError(f"{path}：每个账号要有不重复的 name（{NAME_LIMIT} 字以内）")
        if home is not None and (not isinstance(home, str) or not Path(home).expanduser().is_absolute()):
            raise ValueError(f"{path}：{name} 的 home 要是绝对路径")
        names.add(name)
        if row.get("enabled") is not False:
            accounts.append(Account(name, Path(home).expanduser() if home else None))
    if sum(account.home is None for account in accounts) > 1:
        raise ValueError(f"{path}：只能有一个账号不写 home（本机原来的登录）")
    return accounts if len(accounts) >= 2 else []


def configured(environ=None) -> bool:
    """Whether the accounts are on (two or more); False for a file that cannot be used too."""
    try:
        return bool(load(environ))
    except ValueError:
        return False


def epoch(value) -> float:
    """Seconds of an RFC 3339 time (agy's ``2026-11-30T02:53:56Z``; 3.10's fromisoformat takes no Z); 0 for none."""
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def buckets(text) -> dict | None:
    """Every bucket of ``agy -p /usage --output-format json``'s output (1.5.14: ``command.data.groups[].buckets[]`` with
    ``remaining_fraction``, ``reset_time``, ``window``): ``{group: {"name", "models", "buckets": [{"window", "left",
    "reset"}]}}``, a group's key its buckets' id before the window (``gemini``, ``3p``); an unused bucket resets at 1970
    (0). None when it is not such an output."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    groups = (((data.get("command") or {}).get("data") or {}).get("groups")
              if isinstance(data, dict) and data.get("status") == "SUCCESS" else None)
    if not isinstance(groups, list):
        return None
    found = {}
    for group in groups:
        rows = [b for b in (group.get("buckets") or ()) if isinstance(b, dict)
                and isinstance(b.get("remaining_fraction"), (int, float))] if isinstance(group, dict) else []
        if not rows:
            continue
        key = str(rows[0].get("id") or "").rpartition("-")[0] or str(group.get("name") or "")
        found[key] = {"name": str(group.get("name") or key), "models": str(group.get("description") or ""),
                      "buckets": [{"window": str(b.get("window") or ""), "left": float(b["remaining_fraction"]),
                                   "reset": epoch(b.get("reset_time"))} for b in rows]}
    return found or None


def tightest(group) -> dict:
    """``{"name", "models", "left", "reset", "window"}`` of a ``buckets`` group: ``left`` its lowest bucket, ``reset``
    and ``window`` those of its spent bucket that resets last, else of the lowest."""
    rows = group["buckets"]
    lowest = min(rows, key=lambda b: b["left"])
    spent = [b for b in rows if b["left"] <= SPENT]
    last = max(spent, key=lambda b: b["reset"]) if spent else None
    return {"name": group["name"], "models": group["models"], "left": lowest["left"], "reset": (last or lowest)["reset"],
            "window": (last or lowest)["window"]}


def reset_in(words) -> int:
    """Seconds until the quota is back, as agy's words say it ("reset after 1h2m3s"); 0 when they do not."""
    found = RESET_WORDS.search(str(words or ""))
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(int(n) * units[u.lower()] for n, u in re.findall(r"(\d+)\s*([dhms])", found.group(1), re.I)) if found else 0


HOLD_KEY = "hold"  # In state.json: this machine's own login held out of a group, when no accounts are listed (T872).
HOLD_RECHECK = 600  # Seconds after the quota was last found spent before one turn on it starts again to look.


def hold(state_dir, model, reset_at, now=None) -> None:
    """With no accounts listed (``configured`` False): hold this machine's login out of ``model``'s group until
    ``reset_at``, the spent quota's reset its own words said (backends/agy/errors.py ``failed_turn``). Fail-open."""
    now = time.time() if now is None else now
    group = group_of(state_dir, model)
    try:
        Records(state_dir).change(lambda state: state.update({HOLD_KEY: {
            **(state.get(HOLD_KEY) if isinstance(state.get(HOLD_KEY), dict) else {}),
            group: {"reset_at": float(reset_at), "seen_at": now, "model": str(model or "")}}}))
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("agy hold not written: %s", type(exc).__name__)


def holding(state_dir, model, now=None) -> dict | None:
    """The hold of ``model``'s group a new turn is refused for ({reset_at, seen_at, model}), or None: none, over, or
    found spent more than HOLD_RECHECK ago (that turn then starts, and its failure holds again)."""
    now = time.time() if now is None else now
    held = Records(state_dir).read().get(HOLD_KEY)
    row = held.get(group_of(state_dir, model)) if isinstance(held, dict) else None
    if not isinstance(row, dict) or not all(isinstance(row.get(k), (int, float)) for k in ("reset_at", "seen_at")):
        return None
    return row if row["reset_at"] > now and now - row["seen_at"] < HOLD_RECHECK else None


def display_name(state_dir, model) -> str:
    """The launch catalog's name of ``model`` (backends/agy/bridge.py model_catalog's file), '' when it has none."""
    try:
        row = read_json(Path(state_dir) / "launch-models" / "agy.json").get("models", {}).get(model)
    except (OSError, ValueError, AttributeError):
        return ""
    return str(row.get("display_name") or "") if isinstance(row, dict) else ""


def group_of(state_dir, model, usage=None) -> str:
    """The quota group of ``model``: the one of ``usage`` whose description names the model's catalog name, else by
    the id: Claude/GPT/OpenAI models are ``3p``, anything else (agy's own default too) ``gemini``."""
    name = display_name(state_dir, model) if model else ""
    for key, group in (usage or {}).items():
        if name and re.search(r"(?<![\w.])" + re.escape(name) + r"(?![\w.])", group["models"], re.I):
            return key
    low = str(model or "").lower()
    return "3p" if low.startswith(("claude", "gpt", "o1", "o3", "o4", "opus", "sonnet", "haiku", "codex")) else "gemini"


def login_mark(account, real=None):
    """What the account's login file is now ((mtime_ns, size)), None without one: a new login changes it."""
    home = account.home if account.home is not None else Path(real or Path.home())
    try:
        info = (Path(home) / GEMINI / CLI / TOKEN).stat()
    except OSError:
        return None
    return [info.st_mtime_ns, info.st_size]


def active_of(state, group) -> str:
    """The group's active account's name; an older file's one name is every group's."""
    active = state.get("active")
    if isinstance(active, str):
        return active
    return str(active.get(group) or "") if isinstance(active, dict) else ""


def login_row(account, words, now, real=None) -> dict:
    """The state's ``login`` row of ``account`` once a run of its own said it cannot be used (``words``: what agy said):
    refused for its region or eligibility (ELIGIBILITY_WORDS) until ELIGIBILITY_HOLD passes, for a sign-in changes nothing
    of a region; else until it signs in again (its login file changes, ``signed_out``)."""
    row = {"at": now, "mark": login_mark(account, real)}
    if ELIGIBILITY_WORDS.search(str(words or "")):
        row.update(reason="eligibility", until=now + ELIGIBILITY_HOLD)
    return row


def ineligible_until(state, account, now, real=None) -> float:
    """When ``account``'s hold for its region or eligibility (``login_row``) ends; 0 when it is not held so now (none
    noted, its time passed, or it signed in again since)."""
    row = (state.get("login") or {}).get(account.name)
    if not (isinstance(row, dict) and row.get("reason") == "eligibility"
            and row.get("mark", False) == login_mark(account, real)):
        return 0.0
    until = float(row.get("until") or 0)
    return until if until > now else 0.0


def signed_out(state, account, now, real=None) -> bool:
    """Whether ``account``'s login or eligibility is known not to work: its own run or /usage said so (``login_row``) and
    it has not signed in since (its login file unchanged), a region or eligibility refusal only until its time passes;
    an older file's epoch holds until then. An account directory without a login is too."""
    row = (state.get("login") or {}).get(account.name)
    if isinstance(row, (int, float)) and not isinstance(row, bool):
        if row > now:
            return True
    elif isinstance(row, dict) and row.get("reason") == "eligibility":
        if ineligible_until(state, account, now, real):
            return True
    elif isinstance(row, dict) and row.get("mark", False) == login_mark(account, real):
        return True
    return account.home is not None and not signed_in(account.home)


def recent_unknown(state, name: str, now: float) -> bool:
    """Whether ``name``'s latest /usage probe failed more recently than its last successful read and within UNKNOWN_AVOID."""
    unknown_at = float((state.get("unknown") or {}).get(name) or 0)
    read_at = float(((state.get("usage") or {}).get(name) or {}).get("at") or 0)
    return unknown_at > read_at and now - unknown_at < UNKNOWN_AVOID


def held(state, account, group, now, real=None) -> bool:
    """Whether ``account`` is held out of ``group`` now: spent until later, signed out, or paused."""
    if (state.get("spent", {}).get(account.name) or {}).get(group, 0) > now:
        return True
    if account.name in (state.get("paused") or {}):
        return True
    return signed_out(state, account, now, real)


def only_of(state, accounts):
    """The account 只用这个号 names, when it is one of ``accounts``."""
    name = state.get("only")
    return next((a for a in accounts if a.name == name), None) if name else None


def standing(state, account, group, now) -> tuple:
    """``(left, reset)`` of ``account`` in ``group`` by its last /usage read (``state["usage"]``): ``left`` its lowest
    bucket's fraction, a bucket whose reset has passed since the read counted full (None: no read of the group);
    ``reset`` the earliest reset of a bucket whose clock runs (some of it used, its reset still to come), NEVER when none
    runs (a window not started: agy says a full bucket resets at 1970, or a whole window from now)."""
    read = (state.get("usage") or {}).get(account.name)
    found = ((read.get("groups") or {}).get(group) if isinstance(read, dict) else None) or {}
    lefts, resets = [], []
    for bucket in (found.get("buckets") or ()) if isinstance(found, dict) else ():
        try:
            left, reset = float(bucket.get("left", 0)), float(bucket.get("reset") or 0)
        except (AttributeError, TypeError, ValueError):
            continue
        if 0 < reset <= now:
            left = 1.0  # Its window reset since the read.
        lefts.append(left)
        if reset > now and left < 1.0:
            resets.append(reset)
    return (min(lefts) if lefts else None), min(resets, default=NEVER)


def rank(state, account, group, now, place=None) -> tuple:
    """Where ``account`` comes among those a turn of ``group`` may go on in, lowest first (重置时间最近): those known to
    have more than NEAR left, the one whose quota resets soonest first (what it has left is lost at its reset; one whose
    window has not started keeps its quota for later); then those with NEAR or less (spent again in a request or two);
    then those no /usage read says anything of. Equals keep the order they are given in (``min`` takes the first).
    With ``place``, its place in a list taken by order (名单顺序, ``ordered``): those with NEAR or less after the rest,
    each part in the list's order (one no read says anything of is not put last: agy's own answer will say)."""
    left, reset = standing(state, account, group, now)
    if place is not None:
        return (1 if left is not None and left <= NEAR else 0), place
    return (2 if left is None else 1 if left <= NEAR else 0), reset


def standing_words(state, account, group, now) -> str:
    """What the 执行过程 line says of the account a turn went on in: （剩 53%，00:05 重置）; '' with no read."""
    left, reset = standing(state, account, group, now)
    if left is None:
        return ""
    share = f"剩 {max(0, min(100, int(left * 100 + 1e-9)))}%"
    if reset != NEVER:
        return f"（{share}，{when(reset, now)} 重置）"
    return f"（{share}，还没开始计时）" if left >= 1.0 else f"（{share}）"


def coming_back(state, accounts, group, now, real=None) -> list:
    """``(when, account)`` of each account of ``group`` that comes back by itself: spent until then, or held for its
    region or eligibility until it is tried again then (``ineligible_until``); not one signed out or paused. Soonest
    first; of the account 只用这个号 names alone when there is one."""
    only = only_of(state, accounts)
    found = []
    for account in ([only] if only else accounts):
        if account.name in (state.get("paused") or {}):
            continue
        until = (state.get("spent", {}).get(account.name) or {}).get(group, 0)
        refused = ineligible_until(state, account, now, real)
        if refused:
            found.append((max(until, refused), account))
        elif until > now and not signed_out(state, account, now, real):
            found.append((until, account))
    return sorted(found, key=lambda row: row[0])


def pick(state, accounts, group, now, real=None) -> Account:
    """The account a turn of ``group`` starts on (see the module docstring). One whose latest /usage said nothing
    (``recent_unknown``: a read that failed, or one just held out) gives way to one whose last read shows more than NEAR
    left, when there is such a one; never to one no read says anything of or one about to run out."""
    only = only_of(state, accounts)
    if only is not None:
        return only
    active = next((a for a in accounts if a.name == active_of(state, group)), accounts[0])
    by_order = ordered(accounts)
    free = [a for a in accounts if not held(state, a, group, now, real)]
    roomy = [a for a in free if not recent_unknown(state, a.name, now) and rank(state, a, group, now)[0] == 0]
    if not by_order and active in free:
        if roomy and recent_unknown(state, active.name, now):
            return min(roomy, key=lambda a: rank(state, a, group, now))
        return active
    if free:
        pool = [a for a in free if not recent_unknown(state, a.name, now)] if roomy else free
        return min(pool, key=lambda a: rank(state, a, group, now, accounts.index(a) if by_order else None))
    back = coming_back(state, accounts, group, now, real)
    return back[0][1] if back else active  # All held out: the one back first is the likeliest to answer.


def back_at(state, accounts, group, now, real=None) -> float:
    """When the first account of ``group`` that comes back by itself does (``coming_back``); 0 when none will."""
    back = coming_back(state, accounts, group, now, real)
    return back[0][0] if back else 0.0


def held_words(state, account, group, now, real=None) -> str:
    """Why ``account`` is held out of ``group``, as the 执行过程 line and a handoff say it."""
    name, until = account.name, (state.get("spent", {}).get(account.name) or {}).get(group, 0)
    if until > now:
        return f"{name}的 {label_of(group)} 额度用完了（{when(until, now)} 恢复）"
    if name in (state.get("paused") or {}):
        return f"{name}暂停了"
    if ineligible_until(state, account, now, real):
        return f"{name}当前地区或账号资格不可用"
    return f"{name}的登录用不了了，要重新登录"


def exhausted_words(group, back, count, only="", now=None, refused=False) -> str:
    """What a turn of ``group`` that found no account left says: whose quota (``refused``: one of them held for its region
    or eligibility), and when the first is back."""
    label = label_of(group)
    why = "额度都用完了、要重新登录或地区不可用" if refused else "额度都用完了或要重新登录"
    whom = f"只用{only}：它的 {label} 额度用完了" if only else f"{count} 个号的 {label} {why}"
    return whom + (f"，最早 {when(back, now)} 恢复" if back else "，没有会自己恢复的号（要重新登录的号登录后再试）")


def when(seconds, now=None) -> str:
    """A reset time as the owner reads it: 14:20 today, else 11月28日 16:49."""
    moment = dt.datetime.fromtimestamp(seconds)
    today = dt.datetime.fromtimestamp(time.time() if now is None else now).date()
    return f"{moment:%H:%M}" if moment.date() == today else f"{moment.month}月{moment.day}日 {moment:%H:%M}"


def groups_of(state) -> list:
    """The quota groups shown: GROUPS, then any other group an account's last /usage reported (agy adding one shows
    with the next reading, nothing to list here), in the order first seen."""
    found = list(GROUPS)
    for read in (state.get("usage") or {}).values():
        for key in ((read or {}).get("groups") or {}) if isinstance(read, dict) else ():
            if isinstance(key, str) and key not in found and GROUP_ID.fullmatch(key):
                found.append(key)
    return found


def label_of(group, state=None) -> str:
    """What the page calls ``group``: GROUP_LABELS', else the name agy's /usage gave it, else its id."""
    if group in GROUP_LABELS:
        return GROUP_LABELS[group]
    for read in ((state or {}).get("usage") or {}).values():
        name = ((((read or {}).get("groups") or {}) if isinstance(read, dict) else {}).get(group) or {}).get("name")
        if isinstance(name, str) and name.strip():
            return " ".join(name.split())[:20]
    return group


class Records:
    """``<state>/agy-accounts/``: the state every task runner shares, the log and the turns' accounts."""

    def __init__(self, state_dir):
        self.folder = Path(state_dir) / FOLDER
        self.log = line_log(self.folder / "accounts.log", max_bytes=LOG_LIMIT, keep=2, live=True)

    def read(self) -> dict:
        try:
            state = read_json(self.folder / "state.json", {})
        except (OSError, ValueError):
            return {}
        return state if isinstance(state, dict) else {}

    def change(self, change) -> dict:
        """``change(state)`` under the lock, then written; the state as written."""
        ensure_private_dir(self.folder)
        with file_lock(self.folder / "state.lock"):
            state = self.read()
            for key in ("spent", "login", "groups", "unknown", "usage", "paused", "switched", "logins", EXHAUSTED):
                if not isinstance(state.get(key), dict):
                    state[key] = {}
            if not isinstance(state.get("active"), dict):
                old = state.get("active")
                state["active"] = {group: old for group in GROUPS} if isinstance(old, str) and old else {}
            change(state)
            write_json(self.folder / "state.json", state, ensure_ascii=False, indent=1)
        return state

    @contextlib.contextmanager
    def switching(self, group):
        """The group's switch lock: one topic picks the next account, the others wait and take its pick."""
        ensure_private_dir(self.folder)
        with file_lock(self.folder / f"switch-{re.sub(r'[^a-z0-9]', '', group.lower()) or 'group'}.lock"):
            yield

    def sessions(self) -> dict:
        """{conversation id: {"account", "at"}} of ``sessions.json``; {} when there is none or it does not read."""
        try:
            found = read_json(self.folder / SESSIONS_FILE, {}).get("sessions")
        except (OSError, ValueError, AttributeError):
            return {}
        return found if isinstance(found, dict) else {}

    def owner(self, session_id) -> str:
        """The account the conversation ``session_id`` began on (ran its turns on); '' when none is known."""
        row = self.sessions().get(str(session_id or "")) if session_id else None
        return str(row.get("account") or "") if isinstance(row, dict) else ""

    def bind(self, session_id, account) -> None:
        """Note that the conversation ``session_id`` is ``account``'s (the latest SESSIONS_LIMIT kept). Fail-open."""
        if not session_id or not account:
            return
        try:
            ensure_private_dir(self.folder)
            with file_lock(self.folder / "sessions.lock"):
                rows = self.sessions()
                if (rows.get(session_id) or {}).get("account") == account:
                    return
                rows[str(session_id)] = {"account": str(account), "at": round(time.time())}
                if len(rows) > SESSIONS_LIMIT:
                    keep = sorted(rows, key=lambda sid: (rows[sid] or {}).get("at", 0) if isinstance(rows[sid], dict)
                                  else 0)[-SESSIONS_LIMIT:]
                    rows = {sid: rows[sid] for sid in keep}
                write_json(self.folder / SESSIONS_FILE, {"sessions": rows}, ensure_ascii=False)
        except (OSError, ValueError) as exc:
            self.log(f"bind-error {type(exc).__name__}")

    def turn(self, row) -> None:
        """Note which account a turn ran on (``turns.jsonl``, kept to TURNS_LIMIT bytes and one older file)."""
        path = self.folder / "turns.jsonl"
        try:
            ensure_private_dir(self.folder)
            with contextlib.suppress(FileNotFoundError):
                if path.stat().st_size > TURNS_LIMIT:
                    os.replace(path, path.with_suffix(".jsonl.1"))
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as out:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as exc:
            self.log(f"turns-error {type(exc).__name__}")


def probe(command, home, cwd, environ) -> tuple:
    """``(buckets, words)`` of ``agy -p /usage`` as the account whose HOME is ``home``: its ``buckets``, or None and what
    it printed instead (stderr, then stdout; '' when it does not answer in PROBE_SECONDS, its process group killed then)."""
    try:
        scratch = ScratchHome(cwd, {"HOME": str(home)})
        path = scratch.__enter__()
    except OSError:
        return None, ""
    try:
        try:
            process = subprocess.Popen([*command, "-p", "/usage", "--output-format", "json"], cwd=str(cwd),
                                       env={**environ, "HOME": str(path)}, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                       start_new_session=True)
        except OSError:
            return None, ""
        try:
            out, err = process.communicate(timeout=PROBE_SECONDS)
        except subprocess.TimeoutExpired:
            kill_group(process.pid)  # Its group, while it still leads it.
            process.communicate()
            return None, ""
        found = buckets(out)
        return found, "" if found is not None else f"{err or ''}\n{out or ''}"
    finally:
        scratch.__exit__(None, None, None)


def hold_out(state_dir, name, words, environ=None, now=None, run="") -> bool:
    """``unusable`` for the account ``name`` of agy-accounts.json (``environ``'s), from a run of its own outside a turn:
    its /usage, a background question, ``agy models``. False with the accounts off or ``name`` not listed."""
    try:
        listed = load(environ)
    except ValueError:
        return False
    account = next((a for a in listed if a.name == name), None)
    if account is None:
        return False
    real = Path((os.environ if environ is None else environ).get("HOME") or Path.home())
    return unusable(Records(state_dir), listed, account, words, time.time() if now is None else now, real, run)


def unusable(records, accounts, account, words, now, real=None, run="", but="") -> bool:
    """What a run of ``account``'s own does when agy said the account cannot be used (``words``: a login gone, or its
    region or eligibility refused): the account held out (``login_row``) and noted ``unknown`` (its last read is from
    before: back in turn, it is neither shown as it read then nor taken first until /usage answers again), and each group
    it is the active one of (but ``but``, which a turn moves itself after reading the others) goes on in the one ``pick``
    gives, from the state alone (no other account asked). Whether it was noted; False when the state cannot be written
    (logged)."""
    row = login_row(account, words, now, real)
    code = row.get("reason") or "login"
    why = f"{account.name}当前地区或账号资格不可用" if row.get("reason") else f"{account.name}的登录用不了了，要重新登录"
    moved = []

    def update(state):
        state["login"][account.name] = row
        state["unknown"][account.name] = now
        if only_of(state, accounts) is not None:
            return
        for group in groups_of(state):
            if group == but or active_of(state, group) != account.name:
                continue
            nxt = pick(state, accounts, group, now, real)
            if nxt.name != account.name:
                state["active"][group] = nxt.name
                state["switched"][group] = {"at": now, "from": account.name, "to": nxt.name, "why": why}
                moved.append((group, nxt.name))
    try:
        records.change(update)
    except (OSError, ValueError) as exc:
        records.log(f"hold-error run={run} account={account.name} code={code} {type(exc).__name__}")
        return False
    records.log(f"hold run={run} account={account.name} code={code}")
    for group, target in moved:
        records.log(f"switch run={run} from={account.name} to={target} code={code} group={group}")
    return True


def read_usage(records, command, account, real, environ, run="") -> dict | None:
    """/usage of ``account`` (``buckets``), kept in the state as its last read; None when it said nothing (then it
    is ``unknown``, never taken for signed out), or when agy refused the account's region or eligibility
    (ELIGIBILITY_WORDS: held out then, ``hold_out``)."""
    cwd = records.folder / "probe"
    ensure_private_dir(cwd)
    started = time.monotonic()
    found, said = probe(command, real if account.home is None else account.home, cwd, environ)
    now = time.time()
    refused = found is None and bool(ELIGIBILITY_WORDS.search(said))
    left = ",".join("%s:%.3f" % (key, tightest(group)["left"]) for key, group in (found or {}).items())
    records.log(f"probe run={run} account={account.name} ok={int(found is not None)} "
                f"ms={round((time.monotonic() - started) * 1000)} left={left}" + (" code=eligibility" if refused else ""))
    if refused:
        hold_out(records.folder.parent, account.name, said, environ, now, run)
        return None

    def keep(state):
        if found is None:
            state["unknown"][account.name] = now
            return
        state["unknown"].pop(account.name, None)
        state["usage"][account.name] = {"at": now, "groups": found}
        login = state["login"].get(account.name)
        if isinstance(login, dict) or isinstance(login, (int, float)):
            state["login"].pop(account.name, None)  # /usage answered: its login works.
        for key, group in found.items():
            low = tightest(group)
            if low["left"] <= SPENT:
                until = low["reset"] if low["reset"] > now else now + UNKNOWN_HOLD
                state["spent"].setdefault(account.name, {})[key] = max(
                    until, (state["spent"].get(account.name) or {}).get(key, 0))
            elif (state["spent"].get(account.name) or {}).get(key, 0) > now:
                state["spent"][account.name].pop(key, None)  # Back before its time (more quota, a reset).
    records.change(keep)
    return found


class Turn:
    """One turn's accounts: the one it runs on (``first``: its conversation's, else ``pick``'s), the next one when
    its own runs out (``__call__``, the core's switch: noted, never gone on in) and its result then (``settle``)."""

    def __init__(self, ctx, env, accounts, stack, records, run_id="", session_id=""):
        self.ctx, self.env, self.accounts, self.stack, self.records = ctx, env, accounts, stack, records
        self.real = Path(env.get("HOME") or Path.home())
        self.group = group_of(ctx.state_dir, ctx.model)
        self.run = str(run_id or "")
        self.session = str(session_id or "")  # The conversation the turn resumes; '' a new one.
        self.current = None
        self.exhausted = None  # {"group", "back", "count", "only", "head", "refused"} once none was left.
        self.relayed = None  # {"group", "to", "words"} once the next account took over, for the next turn.

    def first(self) -> dict:
        now = time.time()
        state = self.records.read()
        self.group = str((state.get("groups") or {}).get(self.ctx.model or "") or self.group)
        owner = self.records.owner(self.session) if self.session else ""
        mine = next((a for a in self.accounts if a.name == owner), None)
        if mine is not None:
            # The conversation goes on only where it began (app/turns/sessions.py ``relay`` started a new one before,
            # when that account was held out): the group's active account is left as it is.
            self.current = mine
        else:
            self.current = pick(state, self.accounts, self.group, now, self.real)
            was = next((a for a in self.accounts if a.name == active_of(state, self.group)), None)
            if was != self.current and only_of(state, self.accounts) is None:
                # The active one gave way though not held out (its /usage said nothing lately): said on the page, as a
                # failure's switch is.
                gave_way = (was is not None and not held(state, was, self.group, now, self.real)
                            and recent_unknown(state, was.name, now))

                def note(s):
                    s["active"][self.group] = self.current.name
                    if gave_way:
                        s["switched"][self.group] = {"at": now, "from": was.name, "to": self.current.name,
                                                     "why": f"{was.name}最近查不到 /usage"}
                self.records.change(note)
                if gave_way:
                    self.records.log(f"switch run={self.run[:8]} from={was.name} to={self.current.name} code=unknown "
                                     f"group={self.group}")
        self.records.log(f"turn run={self.run[:8]} account={self.current.name} group={self.group}"
                         + (" own=conversation" if mine is not None else ""))
        self.records.turn({"at": round(now), "run": self.run, "account": self.current.name, "group": self.group,
                           "model": str(self.ctx.model or "")})
        return self.env_of(self.current)

    def env_of(self, account) -> dict:
        if account.home is None:
            return self.env
        tmp = Path(self.ctx.state_dir) / "tmp"
        sweep(tmp)
        home = self.stack.enter_context(AccountHome(tmp, self.real, account.home, prefix=f"{PREFIX}{os.getpid()}-"))
        return {**self.env, "HOME": str(home)}

    def usage(self, account) -> dict | None:
        found = read_usage(self.records, self.ctx.backend_cmd, account, self.real, self.env, self.run[:8])
        return None if found is None else {key: tightest(group) for key, group in found.items()}

    def __call__(self, failure):
        """The core's ``switch``: always None, the turn goes on in no other account (its conversation is this one's).
        A failure that is the account's own makes the next account the group's active one, for ``settle``."""
        try:
            return self._switch(failure if isinstance(failure, dict) else {})
        except Exception as exc:  # Fail-open: the turn fails as it would have.
            self.records.log(f"switch-error run={self.run[:8]} {type(exc).__name__}: {str(exc)[:200]}")
            return None

    switch = __call__

    def _spent(self, failure, now):
        """Whether the current account's failure is its own (its quota spent, its login gone), noted in the state; the
        head of the 执行过程 line, or None (a passing limit with quota left: the core's retry takes it)."""
        current, code = self.current, str(failure.get("code") or "")
        if code == "authentication_error":
            # Every group it is the active one of moves off it now (this one by ``_next``, after reading the others):
            # left there, a group's next conversation would go on failing on it.
            said = "\n".join([str(failure.get("error") or ""), *(str(x) for x in (failure.get("stderr") or ()))])
            unusable(self.records, self.accounts, current, said, now, self.real, self.run[:8], self.group)
            refused = ELIGIBILITY_WORDS.search(said)
            return f"{current.name}当前地区或账号资格不可用" if refused else f"{current.name}的登录用不了了，要重新登录"
        usage, words = self.usage(current), str(failure.get("error") or "")
        if usage is not None:
            self.group = group_of(self.ctx.state_dir, self.ctx.model, usage)
            spent = [key for key, group in usage.items() if group["left"] <= SPENT]
            if self.group not in usage and len(spent) == 1:
                self.group = spent[0]
            if self.group in usage:
                self.records.change(lambda s: s["groups"].__setitem__(self.ctx.model or "", self.group))
        group = (usage or {}).get(self.group) or {}
        by_usage = usage is not None and group.get("left", 1.0) <= SPENT
        by_words = bool(QUOTA_WORDS.search(words)) and (usage is None or group.get("left", 1.0) <= NEAR)
        if not (by_usage or by_words):
            why = "quota-left" if usage is not None else "no-usage"
            self.records.log(f"stay run={self.run[:8]} account={current.name} code={code} group={self.group} why={why}")
            return None
        back = group.get("reset", 0) if by_usage else (now + reset_in(words) if reset_in(words) else
                                                      group.get("reset", 0))
        until = back if back > now else now + UNKNOWN_HOLD
        self.records.change(lambda s: s["spent"].setdefault(current.name, {}).__setitem__(
            self.group, max(until, (s["spent"].get(current.name) or {}).get(self.group, 0))))
        window = WINDOW_LABELS.get(group.get("window"), "额度")
        label = label_of(self.group)
        return (f"{current.name}的 {label} {window}用完了（{when(until, now)} 恢复）" if back > now
                else f"{current.name}的 {label} 额度用完了")

    def _switch(self, failure):
        now, current, code = time.time(), self.current, str(failure.get("code") or "")
        with self.records.switching(self.group):
            state = self.records.read()
            only = only_of(state, self.accounts)
            moved = next((a for a in self.accounts if a.name == active_of(state, self.group)), None)
            if (only is None and moved is not None and moved != current and not held(state, moved, self.group, now,
                                                                                    self.real)
                    and held(state, current, self.group, now, self.real)):
                # Another topic found this account out and picked the next one meanwhile: that one, nothing asked.
                return self._go(moved, self.why_held(state, now), code, now, "followed")
            known = (code != "authentication_error"
                     and (state.get("spent", {}).get(current.name) or {}).get(self.group, 0) > now)
            # Already held spent (another topic's turn on it found it out): its /usage is not asked again.
            if known:
                self.records.log(f"known run={self.run[:8]} account={current.name} code={code} group={self.group}")
            head = self.why_held(state, now) if known else self._spent(failure, now)
            if head is None:
                return None
            if only is not None:
                return self._none_left(code, now, head)
            found = self._next(now)
            if found is None:
                return self._none_left(code, now, head)
            candidate, said = found
            return self._go(candidate, head, code, now, "switch", said)

    def _next(self, now):
        """``(account, words)`` the turn goes on in, or None when none is left: of the others not held out (in turn after
        the current one; by order, from the list's first), each /usage read now, all at once (a read less than
        FRESH_READ ago stands), the one ``rank`` puts first; one whose /usage says nothing after all of them (not taken
        for signed out: agy's own answer will say), with no words."""
        state = self.records.read()
        by_order = ordered(self.accounts)
        order = self.accounts.index(self.current) if self.current in self.accounts and not by_order else -1
        others = [a for a in self.accounts[order + 1:] + self.accounts[:max(order, 0)]
                  if a != self.current and not held(state, a, self.group, now, self.real)]
        asked = [a for a in others
                 if now - float(((state.get("usage") or {}).get(a.name) or {}).get("at") or 0) >= FRESH_READ]
        silent = set()
        if asked:
            with ThreadPoolExecutor(max_workers=min(PROBE_PARALLEL, len(asked)), thread_name_prefix="agy-usage") as pool:
                silent = {a.name for a, found in zip(asked, pool.map(self.usage, asked)) if found is None}
        state = self.records.read()
        free = [a for a in others if not held(state, a, self.group, now, self.real)]  # read_usage held the spent ones.
        if not free:
            return None
        ranks = {a.name: (a.name in silent, *rank(state, a, self.group, now,
                                                  self.accounts.index(a) if by_order else None)) for a in free}
        best = min(free, key=lambda a: ranks[a.name])
        self.records.log(f"rank run={self.run[:8]} group={self.group}{' rule=order' if by_order else ''} "
                         f"to={best.name} " + " ".join(
            f"{name}:" + ("silent" if quiet else f"{tier}/{'never' if reset == NEVER else round(reset)}")
            for name, (quiet, tier, reset) in ranks.items()))
        return best, "" if best.name in silent else standing_words(state, best, self.group, now)

    def why_held(self, state, now) -> str:
        """Why the current account is held out of the group, as the 执行过程 line says it."""
        return held_words(state, self.current, self.group, now, self.real)

    def _go(self, candidate, head, code, now, why, said=""):
        """``candidate`` the group's active account, for the turn after this one (``settle``); None for the core: this
        turn's conversation is the current account's and goes on in no other."""
        current = self.current

        def note(state):
            state["active"][self.group] = candidate.name
            state["switched"][self.group] = {"at": now, "from": current.name, "to": candidate.name, "why": head}
        self.records.change(note)
        self.records.log(f"{why} run={self.run[:8]} from={current.name} to={candidate.name} code={code} "
                         f"group={self.group}")
        self.relayed = {"group": self.group, "to": candidate.name, "words": f"{head}，换{candidate.name}开新会话接着做{said}"}
        return None

    def _none_left(self, code, now, head):
        state = self.records.read()
        only = only_of(state, self.accounts)
        back = back_at(state, self.accounts, self.group, now, self.real)
        self.exhausted = {"group": self.group, "back": back, "count": len(self.accounts),
                          "only": only.name if only else "", "head": head,
                          "refused": any(ineligible_until(state, a, now, self.real) for a in self.accounts)}
        # New turns of the group are refused until it is back or HOLD_RECHECK passes (``refusal``).
        self.records.change(lambda s: s[EXHAUSTED].__setitem__(self.group, {"at": now, "back": back}))
        self.records.log(f"stay run={self.run[:8]} account={self.current.name} code={code} group={self.group} "
                         f"why={'only' if only else 'none-left'}")
        return None

    def settle(self, result):
        """``result`` (the turn's RunResult), its conversation noted as the account's (``Records.bind``), as 额度用完
        when the turn failed with its account out: with the next account taking over, a reset RELAY_AFTER off (the
        core's retry starts the turn again there, a new conversation); with none left, when the first comes back
        (``limit.reset_at``) and in whose words. Any other result as it is."""
        try:
            self.records.bind(getattr(result, "session_id", None) or self.session,
                              self.current.name if self.current is not None else "")
        except Exception as exc:  # Fail-open: an unnoted conversation goes on where the next turn starts.
            self.records.log(f"bind-error run={self.run[:8]} {type(exc).__name__}")
        found, outcome = self.exhausted, getattr(result, "outcome", None)
        if (outcome is None or outcome.status != "failed"
                or outcome.error_code not in ("quota_exhausted", "rate_limited", "authentication_error")):
            return result
        import dataclasses

        if self.relayed is not None:
            detail = self.relayed["words"]
            changed = dataclasses.replace(outcome, error_code="quota_exhausted")
            limit = {**(result.limit or {}), "reset_at": time.time() + RELAY_AFTER, "group": self.relayed["group"]}
            return dataclasses.replace(result, text=changed.summary(detail), outcome=changed, failure_detail=detail,
                                       limit=limit)
        if found is None:
            return result
        back = found["back"]
        detail = exhausted_words(found["group"], back, found["count"], found["only"], refused=found["refused"])
        code = "quota_exhausted" if back or outcome.error_code != "authentication_error" else "authentication_error"
        changed = dataclasses.replace(outcome, error_code=code)
        limit = {**(result.limit or {}), "reset_at": back, "group": found["group"]} if back else result.limit
        return dataclasses.replace(result, text=changed.summary(detail), outcome=changed, failure_detail=detail,
                                   limit=limit)


def refusal(state_dir, model, environ=None, now=None) -> dict | None:
    """With the accounts on, ``{"reset_at", "group", "detail"}`` when a new turn on ``model`` would only fail: a turn of
    its group found no account left less than HOLD_RECHECK ago, and every account (只用这个号's alone, when it names
    one) is still held out of the group, the first back by itself at ``reset_at``. None otherwise: an account free
    again (its reset passed, it signed in again, a 刷新 found quota), none that comes back by itself (the turn starts and
    says why), or HOLD_RECHECK passed (one turn starts again to look; failing, it marks the group again), and on any
    doubt."""
    now = time.time() if now is None else now
    try:
        accounts = load(environ)
    except ValueError:
        return None
    if not accounts:
        return None
    state = Records(state_dir).read()
    group = str((state.get("groups") or {}).get(model or "") or group_of(state_dir, model))
    mark = (state.get(EXHAUSTED) or {}).get(group) if isinstance(state.get(EXHAUSTED), dict) else None
    try:
        since = now - float(mark["at"])
    except (TypeError, KeyError, ValueError):
        return None
    if not 0 <= since < HOLD_RECHECK:
        return None
    real = Path((os.environ if environ is None else environ).get("HOME") or Path.home())
    only = only_of(state, accounts)
    if any(not held(state, account, group, now, real) for account in ([only] if only else accounts)):
        return None
    back = back_at(state, accounts, group, now, real)
    if back <= now:
        return None
    Records(state_dir).log(f"refuse model={model or ''} group={group} back={round(back)}")
    return {"reset_at": back, "group": group,
            "detail": exhausted_words(group, back, len(accounts), only.name if only else "", now,
                                      any(ineligible_until(state, a, now, real) for a in accounts))}


def session_refusal(state_dir, session_id, model, environ=None, now=None) -> str:
    """Why the conversation ``session_id`` may not go on in a turn on ``model`` now, in words for the handoff: the
    account it began on is held out of the model's group (spent, signed out, paused), no longer listed, or not the one
    只用这个号 names. '' when it may go on, for a conversation no account is known to have (one from before: the turn's
    account takes it, ``Turn.settle``), with the accounts off, and on any doubt."""
    if not session_id:
        return ""
    now = time.time() if now is None else now
    try:
        accounts = load(environ)
    except ValueError:
        return ""
    if not accounts:
        return ""
    records = Records(state_dir)
    name = records.owner(session_id)
    if not name:
        return ""
    account = next((a for a in accounts if a.name == name), None)
    if account is None:
        return f"原会话在{name}上，它已不在账号列表里"
    state = records.read()
    only = only_of(state, accounts)
    if only is not None and only != account:
        return f"原会话在{name}上，现在只用{only.name}"
    group = str((state.get("groups") or {}).get(model or "") or group_of(state_dir, model))
    real = Path((os.environ if environ is None else environ).get("HOME") or Path.home())
    if held(state, account, group, now, real):
        return f"原会话在{name}上，{held_words(state, account, group, now, real)}"
    return ""


@contextlib.contextmanager
def turn(ctx, env, *, run_id="", session_id=""):
    """``(env, switch)`` of one turn on this machine (backends/agy/bridge.py), resuming the conversation ``session_id``
    ('' a new one); ``(env, None)`` when it is off."""
    records = Records(ctx.state_dir)
    try:
        accounts = load()
    except ValueError as exc:
        records.log(f"off: {exc}")
        accounts = []
    if not accounts:
        yield env, None
        return
    with contextlib.ExitStack() as stack:
        session = Turn(ctx, env, accounts, stack, records, run_id, session_id)
        try:
            found = session.first(), session
        except Exception as exc:  # Fail-open: the turn runs as it would have.
            records.log(f"first-error run={session.run[:8]} {type(exc).__name__}: {str(exc)[:200]}")
            found = env, None
        yield found


def recheck(state_dir, command, environ, name) -> bool:
    """重新检查 one account: /usage asked once; when it answers, the account is signed in again (back in turn). Whether
    it answered."""
    accounts = load(environ)
    account = next((a for a in accounts if a.name == name), None)
    if account is None:
        return False
    real = Path(environ.get("HOME") or Path.home())
    return read_usage(Records(state_dir), command, account, real, environ) is not None


def probe_accounts(state_dir, command, environ, *, which="active", fresh=0, now=None) -> list:
    """Read /usage of the active accounts (one a group; ``which`` "all": every account), but not of one read less
    than ``fresh`` seconds ago; the names read. For the page's 刷新 and 查全部账号 alone, never on a timer."""
    accounts = load(environ)
    if not accounts:
        return []
    records = Records(state_dir)
    state, now = records.read(), time.time() if now is None else now
    real = Path(environ.get("HOME") or Path.home())
    names = ({active_of(state, g) or accounts[0].name for g in GROUPS} if which == "active"
             else {a.name for a in accounts})
    asked = [account for account in accounts if account.name in names
             and now - float(((state.get("usage") or {}).get(account.name) or {}).get("at") or 0) >= fresh
             and not (account.home and not signed_in(account.home))]
    # Every account's /usage at once (each its own HOME and process, the state written under its lock, records.change): the
    # page's 刷新 waits for the slowest, not for their sum. The same accounts are asked as one after the other; none more.
    with ThreadPoolExecutor(max_workers=max(1, min(PROBE_PARALLEL, len(asked))), thread_name_prefix="agy-usage") as pool:
        list(pool.map(lambda account: read_usage(records, command, account, real, environ), asked))
    return [account.name for account in asked]


def login_email(home) -> str:
    """The Google e-mail the account whose HOME is ``home`` signed in with: the last ``OAuth: authenticated successfully as
    <e-mail>`` line of its ``.gemini/antigravity-cli/cli.log`` (the end of it); '' when there is none or it does not look
    like an e-mail. Reads that log alone, never the token file (TOKEN)."""
    try:
        with open(Path(home) / GEMINI / CLI / "cli.log", "rb") as log:
            size = os.fstat(log.fileno()).st_size
            log.seek(max(0, size - LOG_TAIL))
            text = log.read().decode("utf-8", "replace")
    except OSError:
        return ""
    found = LOGIN_WORDS.findall(text)
    email = found[-1].rstrip(".,;:)") if found else ""
    return email if quota.login_ok(email) else ""


def logins(records, state, accounts, real) -> dict:
    """{account name: e-mail} of the accounts whose log says it; one it does not say keeps the e-mail seen last (kept in the
    state's ``logins``, written only when one changed)."""
    kept, found, changed = dict(state.get("logins") or {}), {}, {}
    for account in accounts:
        email = login_email(real if account.home is None else account.home)
        if email and kept.get(account.name) != email:
            changed[account.name] = email
        if email or kept.get(account.name):
            found[account.name] = email or kept[account.name]
    if changed:
        records.change(lambda s: s["logins"].update(changed))
    return found


def recent_use(state_dir, now, days=RECENT_DAYS) -> dict:
    """{group: {account names}} of the turns of the last ``days`` days (``turns.jsonl`` and the older file; a row that does
    not read is skipped)."""
    found, folder = {}, Path(state_dir) / FOLDER
    for name in ("turns.jsonl.1", "turns.jsonl"):
        try:
            lines = (folder / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
                if float(row["at"]) >= now - days * 86400 and row["group"] and row["account"]:
                    found.setdefault(str(row["group"]), set()).add(str(row["account"]))
            except (ValueError, TypeError, KeyError):
                continue
    return found


def alias_of(account, number) -> str:
    """The account's name as the page shows it: an e-mail or a path in it is no name (core/quota.py scrub)."""
    alias = quota.scrub(account.name, quota.ALIAS_CHARS)
    return alias if alias and alias != quota.CUT else f"号 {number}"


def snapshot(state, accounts, group, now, real=None, emails=None) -> dict:
    """The snapshot of ``group`` (core/quota.py's format) made from ``state`` alone, and ``emails`` ({account name: the
    e-mail it signed in with}, ``logins``) for each account's ``login``. An account held out for its region or eligibility
    is ``cooling`` until it is asked again, not one to sign in again (a sign-in changes nothing of a region), the
    snapshot's ``warning`` saying why; one whose latest /usage said nothing after its last read is ``unknown``, its
    windows that read's."""
    only = only_of(state, accounts)
    active = only.name if only else active_of(state, group) or accounts[0].name
    rows, refused = [], []
    for number, account in enumerate(accounts, 1):
        spent_until = (state.get("spent", {}).get(account.name) or {}).get(group, 0)
        recheck = ineligible_until(state, account, now, real)
        if account.name in (state.get("paused") or {}):
            row = {"state": quota.PAUSED}
        elif recheck:
            row = {"state": quota.COOLING, "available_at": recheck}
            refused.append(f"{alias_of(account, number)}当前地区或账号资格不可用（{when(recheck, now)} 再查）")
        elif signed_out(state, account, now, real):
            row = {"state": quota.LOGIN}
        elif spent_until > now:
            row = {"state": quota.SPENT, "available_at": spent_until}
        else:
            read = ((state.get("usage") or {}).get(account.name) or {})
            unknown = float((state.get("unknown") or {}).get(account.name) or 0) > float(read.get("at") or 0)
            row = {"state": quota.UNKNOWN if unknown else quota.OK}
        read = (state.get("usage") or {}).get(account.name) or {}
        windows = []
        for bucket in ((read.get("groups") or {}).get(group) or {}).get("buckets") or ():
            kind, label = WINDOW_KINDS.get(bucket.get("window"), ("other", str(bucket.get("window") or "")[:12]))
            window = {"kind": kind, "label": label, "used": round(1 - float(bucket.get("left", 0)), 4),
                      "checked_at": float(read.get("at") or now)}
            if float(bucket.get("reset") or 0) > 0:
                window["resets_at"] = float(bucket["reset"])
            windows.append(window)
        windows.sort(key=lambda w: quota.WINDOW_KINDS.index(w["kind"]))
        rows.append({"alias": alias_of(account, number), **row, "windows": windows,
                     **({"active": True} if account.name == active else {}),
                     **({"login": emails[account.name]} if (emails or {}).get(account.name) else {})})
    data = {"schema": quota.SCHEMA, "title": f"Antigravity · {label_of(group, state)}", "collected_at": now, "ttl": SNAPSHOT_TTL,
            "accounts": rows, **({"warning": "；".join(refused)} if refused else {})}
    return quota.parse(data)


def snapshots(state_dir, environ=None, now=None) -> list:
    """Write the agy snapshots (one a group, sources ``agy.<group>``) from the accounts' state; the source ids written.
    Off, every agy snapshot is removed."""
    store = quota.Store(state_dir)
    try:
        accounts = load(environ)
    except ValueError:
        accounts = []
    if not accounts:
        for entry in store.entries():
            if entry.get("kind") == "agy":
                store.forget(entry["source"])
        return []
    records, now = Records(state_dir), time.time() if now is None else now
    state = records.read()
    environ = os.environ if environ is None else environ
    real = Path(environ.get("HOME") or Path.home())
    emails, used, written = logins(records, state, accounts, real), recent_use(state_dir, now), []
    for group in groups_of(state):
        source = f"agy.{group}"
        moved = (state.get("switched") or {}).get(group) or {}
        last = ({"at": moved.get("at"), "from": quota.scrub(moved.get("from"), quota.ALIAS_CHARS),
                 "to": quota.scrub(moved.get("to"), quota.ALIAS_CHARS),
                 "why": quota.scrub(moved.get("why"), 80)} if moved.get("at") else None)
        recent = [alias_of(account, number) for number, account in enumerate(accounts, 1)
                  if account.name in used.get(group, ())]  # Who ran a turn in this group lately (the page draws only those).
        store.saved(source, "agy", snapshot(state, accounts, group, now, real, emails), title=f"Antigravity · {label_of(group, state)}",
                    now=now, group=group, switched=last, recent=recent)
        written.append(source)
    return written
