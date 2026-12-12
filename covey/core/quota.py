"""额度快照 (docs/quota.md): every quota source (agy's accounts, the gateway Claude Code signs in to, a command or an
address the owner names) gives Covey one JSON of the same shape (format 1); the 账号与额度 page, the reminders, the
failure cards and the retry times read it and nothing else. Pure functions and the files under ``<state>/quota/``;
standard library only (backends read it).

- ``parse(data)``: a snapshot as a source gave it, checked and kept to the fields the format names (others dropped), its
  texts scrubbed (``scrub``: an e-mail, an address, a path, an IP or a key-like run becomes …): ValueError says why not.
  Whether an account can be used and when it can again are the source's to say (``state``, ``available_at``: a gateway
  has per-key reserves and exclusions); Covey never works it out from a percentage.
- ``Store(state_dir)``: one file a source, ``<state>/quota/<source>.json`` {source, kind, title, snapshot, read_at,
  ok_at, error, absent}. A failed read keeps the last snapshot and says why (``failed``): the page marks it 读数过旧,
  never 0.
- ``freshness``: FRESH within the snapshot's ``ttl``, STALE within twice it, OLD beyond (no figures shown then).
- ``pool``: how many accounts of a snapshot can be used, of how many, and when one can again when none can;
  ``none_signed_in``: none can, and none will by itself (each needs a sign-in, has expired or is paused).
- ``accounts[].login`` (optional, W1b): the e-mail an account signed in with, kept only when it looks like one and is at most
  LOGIN_CHARS long; the one text the page and the push do not scrub (every other text of a snapshot is).
"""
from __future__ import annotations

import datetime
import math
import re
import time
from pathlib import Path

from covey.core.state import ensure_private_dir, read_json, write_json

SCHEMA = 1
FOLDER = "quota"  # Under the state directory.
MAX_BYTES = 64 * 1024  # A snapshot as the source gives it.
MAX_ACCOUNTS, MAX_WINDOWS = 50, 8
TITLE_CHARS, ALIAS_CHARS, LABEL_CHARS = 20, 20, 12
WARNING_CHARS = 160
LOGIN_CHARS = 80  # ``login``: the Google e-mail an account of agy signed in with (W1b): the one text that is not scrubbed.
EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
MIN_TTL, MAX_TTL = 30, 7 * 86400
DEFAULT_PLUGIN_TTL = 300.0
OK, SPENT, COOLING, PAUSED, LOGIN, EXPIRED, UNKNOWN = ("ok", "spent", "cooling", "paused", "login_required", "expired",
                                                       "unknown")
STATES = (OK, SPENT, COOLING, PAUSED, LOGIN, EXPIRED, UNKNOWN)
PROBE_STATUSES = ("ok", "degraded", "error")
# States that end by themselves at ``available_at``; the others wait on someone (a sign-in, a renewal, the owner).
WAITING = (SPENT, COOLING, UNKNOWN)
WINDOW_KINDS = ("5h", "7d", "day", "other")
SOURCE_KINDS = ("agy", "gateway", "command", "url")
FRESH, STALE, OLD, NONE = "fresh", "stale", "old", "none"
SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,40}")
CUT = "…"
# What may not leave a source's texts (QUOTA-FORMAT: no e-mail, IP, address, key or token), in the order replaced.
SCRUB = (
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),  # An e-mail (an agy account named after one).
    re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I),  # An address.
    re.compile(r"(?:~|\.{0,2})/[\w.@-]+(?:/[\w.@-]*)+"),  # A path of two parts or more.
    re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"),  # An IPv4 address.
    re.compile(r"\b[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){3,}\b", re.I),  # An IPv6 one.
    re.compile(r"\b(?:sk|ak|pk|key|tok|token)[-_][\w-]{6,}", re.I),  # A key's or a token's spelling.
    re.compile(r"[A-Za-z0-9_+/=-]{24,}"),  # Any long run a key or an id would be.
)


def scrub(text, limit) -> str:
    """``text`` with what may not leave a source replaced by CUT (SCRUB), on one line, at most ``limit`` characters."""
    text = " ".join(str(text or "").split())
    for pattern in SCRUB:
        text = pattern.sub(CUT, text)
    text = re.sub(re.escape(CUT) + r"(?:\s*" + re.escape(CUT) + ")+", CUT, text)
    return text[:limit].strip()


def login_ok(value) -> bool:
    """Whether ``value`` is an e-mail of at most LOGIN_CHARS characters (``login`` keeps nothing else)."""
    return isinstance(value, str) and len(value) <= LOGIN_CHARS and EMAIL.fullmatch(value) is not None


def _time(value, what):
    """Epoch seconds of ``value`` (a number or ISO-8601 timestamp string; None for none); ValueError for anything else."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            dt = datetime.datetime.fromisoformat(iso)
        except ValueError:
            raise ValueError(f"{what} 要是 epoch 秒或 ISO 时间") from None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        epoch = dt.timestamp()
        if not math.isfinite(epoch) or epoch < 0:
            raise ValueError(f"{what} 要是有效时间")
        return float(epoch) or None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{what} 要是 epoch 秒")
    return float(value) or None


def _fraction(value, what):
    """A fraction 0..1 (clamped), None for none (a window not read: never 0); ValueError for anything else."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} 要是 0 到 1 的数")
    return min(1.0, max(0.0, float(value)))


def _window(row, where) -> dict:
    if not isinstance(row, dict):
        raise ValueError(f"{where} 要是对象")
    kind = row.get("kind")
    if not isinstance(kind, str):
        raise ValueError(f"{where}.kind 缺了")
    if "used" not in row:
        raise ValueError(f"{where}.used 缺了（读不到写 null，不要写 0）")
    window = {"kind": kind if kind in WINDOW_KINDS else "other",
              "used": _fraction(row.get("used"), f"{where}.used")}
    label = scrub(row.get("label"), LABEL_CHARS) if row.get("label") is not None else ""
    if label:
        window["label"] = label
    for key in ("resets_at", "checked_at"):
        at = _time(row.get(key), f"{where}.{key}")
        if at:
            window[key] = at
    ceiling = _fraction(row.get("ceiling"), f"{where}.ceiling")
    if ceiling is not None:
        window["ceiling"] = ceiling
    return window


def _account(row, number) -> dict:
    where = f"accounts[{number}]"
    if not isinstance(row, dict):
        raise ValueError(f"{where} 要是对象")
    alias = scrub(row.get("alias"), ALIAS_CHARS)
    if not alias or alias == CUT:
        raise ValueError(f"{where}.alias 缺了，或只有不能显示的内容（邮箱、地址、密钥）")
    state = row.get("state")
    if state not in STATES:
        raise ValueError(f"{where}.state 要是 {'、'.join(STATES)} 之一")
    windows = row.get("windows", [])
    if not isinstance(windows, list) or len(windows) > MAX_WINDOWS:
        raise ValueError(f"{where}.windows 要是不超过 {MAX_WINDOWS} 个的列表")
    account = {"alias": alias, "state": state,
               "available_at": None if state == OK else _time(row.get("available_at"), f"{where}.available_at"),
               "windows": [_window(w, f"{where}.windows[{n}]") for n, w in enumerate(windows)]}
    if row.get("active") is True:
        account["active"] = True
    if login_ok(row.get("login")):
        account["login"] = row["login"]  # Not scrubbed: the page shows who signed in (agy: the Google e-mail).
    expires = _time(row.get("expires_at"), f"{where}.expires_at")
    if expires:
        account["expires_at"] = expires
    return account


def _pool(row) -> dict | None:
    if row is None:
        return None
    if not isinstance(row, dict):
        raise ValueError("pool 要是对象")
    counts = {}
    for key in ("usable", "total"):
        value = row.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"pool.{key} 要是非负整数")
        counts[key] = value
    return {**counts, "next_available_at": _time(row.get("next_available_at"), "pool.next_available_at")}


def link_ok(url) -> bool:
    url = str(url or "")
    return url.startswith("https://") and len(url) <= 300 and not any(ch.isspace() for ch in url)


def parse(data) -> dict:
    """The snapshot in ``data`` (the source's JSON, decoded), as Covey keeps it; ValueError says why it is not one."""
    if not isinstance(data, dict):
        raise ValueError("快照要是 JSON 对象")
    if data.get("schema") != SCHEMA:
        raise ValueError(f"schema 要是 {SCHEMA}")
    collected = _time(data.get("collected_at"), "collected_at")
    if not collected:
        raise ValueError("collected_at 缺了")
    ttl = data.get("ttl")
    if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not math.isfinite(ttl) or ttl <= 0:
        raise ValueError("ttl 要是正数（秒）")
    accounts = data.get("accounts")
    if not isinstance(accounts, list):
        raise ValueError("accounts 要是列表")
    if len(accounts) > MAX_ACCOUNTS:
        raise ValueError(f"号不能超过 {MAX_ACCOUNTS} 个")
    snapshot = {"schema": SCHEMA, "collected_at": collected, "ttl": min(MAX_TTL, max(MIN_TTL, float(ttl))),
                "accounts": [_account(row, n) for n, row in enumerate(accounts)]}
    title = scrub(data.get("title"), TITLE_CHARS) if data.get("title") is not None else ""
    if title and title != CUT:
        snapshot["title"] = title
    pool = _pool(data.get("pool"))
    if pool is not None:
        snapshot["pool"] = pool
    if data.get("link") is not None and link_ok(data.get("link")):
        snapshot["link"] = str(data["link"])
    if data.get("pooled") is False:
        snapshot["pooled"] = False  # Each account its own quota (a model's daily one): none stands in for another.
    if "status" in data and data["status"] is not None:
        status = data["status"]
        if status not in PROBE_STATUSES:
            raise ValueError(f"status 要是 {'、'.join(PROBE_STATUSES)} 之一")
        snapshot["status"] = status
    if data.get("warning") is not None:
        warn = scrub(data.get("warning"), WARNING_CHARS)
        if warn and warn != CUT:
            snapshot["warning"] = warn
    if data.get("stale") is True:
        snapshot["stale"] = True
    return snapshot


def _plugin_window(row, where) -> tuple[dict, dict, bool]:
    if not isinstance(row, dict):
        raise ValueError(f"{where} 要是对象")
    raw_kind = row.get("kind", "other")
    if not isinstance(raw_kind, str):
        raise ValueError(f"{where}.kind 要是字符串")
    kind = raw_kind if raw_kind in WINDOW_KINDS else "other"

    used = None
    if "used" in row:
        used = _fraction(row.get("used"), f"{where}.used")
    elif "remaining_pct" in row and row.get("remaining_pct") is not None:
        pct = row.get("remaining_pct")
        if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(pct):
            raise ValueError(f"{where}.remaining_pct 要是 0 到 100 的数")
        clamped = min(100.0, max(0.0, float(pct)))
        used = round(1.0 - clamped / 100.0, 6)

    window: dict = {"kind": kind, "used": used}
    label = scrub(row.get("label"), LABEL_CHARS) if row.get("label") is not None else ""
    if label and label != CUT:
        window["label"] = label
    raw_reset = row["resets_at"] if "resets_at" in row else row.get("reset_at")
    reset_at = _time(raw_reset, f"{where}.resets_at")
    if reset_at:
        window["resets_at"] = reset_at
    checked = _time(row.get("checked_at"), f"{where}.checked_at")
    if checked:
        window["checked_at"] = checked
    ceiling = _fraction(row.get("ceiling"), f"{where}.ceiling")
    if ceiling is not None:
        window["ceiling"] = ceiling

    pool_window = dict(window)
    if used is not None:
        pool_window["remaining_pct"] = round((1.0 - used) * 100.0, 2)
    if isinstance(row.get("enforcing"), bool):
        pool_window["enforcing"] = row["enforcing"]
    over = row.get("over") is True or (used is not None and used >= 1.0)
    if isinstance(row.get("over"), bool):
        pool_window["over"] = row["over"]
    return window, pool_window, over


def _plugin_pool_item(row, index) -> tuple[dict, dict]:
    where = f"pools[{index}]"
    if not isinstance(row, dict):
        raise ValueError(f"{where} 要是对象")
    raw_alias = ""
    for key in ("alias", "label", "name", "id"):
        candidate = row.get(key)
        if isinstance(candidate, str) and candidate.strip():
            raw_alias = candidate
            break
    alias = scrub(raw_alias, ALIAS_CHARS)
    if not alias or alias == CUT:
        raise ValueError(f"{where} 缺少合法名称（alias/label/name/id）")

    raw_windows = row.get("windows", [])
    if not isinstance(raw_windows, list) or len(raw_windows) > MAX_WINDOWS:
        raise ValueError(f"{where}.windows 要是不超过 {MAX_WINDOWS} 个的列表")
    account_windows = []
    pool_windows = []
    any_over = False
    for w_idx, w_row in enumerate(raw_windows):
        acc_w, pool_w, is_over = _plugin_window(w_row, f"{where}.windows[{w_idx}]")
        account_windows.append(acc_w)
        pool_windows.append(pool_w)
        if is_over:
            any_over = True

    if "state" in row and row["state"] is not None:
        state = row["state"]
        if state not in STATES:
            raise ValueError(f"{where}.state 要是 {'、'.join(STATES)} 之一")
    else:
        state = SPENT if any_over else OK

    available_at = None
    if state != OK:
        available_at = _time(row.get("available_at"), f"{where}.available_at")
        if available_at is None:
            reset_times = [w["resets_at"] for w in account_windows if w.get("resets_at")]
            if reset_times:
                available_at = min(reset_times)

    account_row: dict = {
        "alias": alias,
        "state": state,
        "available_at": available_at,
        "windows": account_windows,
    }
    if row.get("active") is True:
        account_row["active"] = True
    if login_ok(row.get("login")):
        account_row["login"] = row["login"]
    expires = _time(row.get("expires_at"), f"{where}.expires_at")
    if expires:
        account_row["expires_at"] = expires

    pool_id = scrub(row.get("id"), ALIAS_CHARS) if isinstance(row.get("id"), str) and row.get("id") else alias
    pool_entry = {
        "id": pool_id if pool_id and pool_id != CUT else alias,
        "alias": alias,
        "state": state,
        "available_at": available_at,
        "windows": pool_windows,
    }
    return account_row, pool_entry


def parse_plugin_payload(data, default_title="", default_pooled=True, now=None) -> dict:
    """Parse a generic plugin quota probe JSON payload (``status``, ``warning``, ``pools``, ``pooled``) or native
    schema-1 snapshot into a normalized Covey snapshot dict.

    Returns ``{"status": "error", "error": ..., "warning": ...}`` when the probe explicitly reports ``status="error"``
    so callers never treat an error response with exit code 0 as a healthy snapshot.
    """
    if not isinstance(data, dict):
        raise ValueError("额度探针输出要是 JSON 对象")

    raw_status = data.get("status", "ok")
    if raw_status not in PROBE_STATUSES:
        raise ValueError(f"status 要是 {'、'.join(PROBE_STATUSES)} 之一")

    warning = scrub(data.get("warning"), WARNING_CHARS) if data.get("warning") is not None else ""
    if warning == CUT:
        warning = ""
    err_text = scrub(data.get("error"), 120) if data.get("error") is not None else ""
    if err_text == CUT:
        err_text = ""

    if raw_status == "error":
        reason = err_text or warning or "额度探针返回错误状态"
        return {"status": "error", "error": reason, "warning": warning}

    if data.get("schema") == SCHEMA and isinstance(data.get("accounts"), list):
        snapshot = parse(data)
        snapshot["status"] = raw_status
        if warning:
            snapshot["warning"] = warning
        if "pooled" not in data and default_pooled is False:
            snapshot["pooled"] = False
        return snapshot

    raw_pools = data.get("pools")
    if raw_pools is None:
        if raw_status == "degraded":
            raw_pools = []
        else:
            raise ValueError("pools 缺了（应为额度池列表）")
    if not isinstance(raw_pools, list):
        raise ValueError("pools 要是列表")
    if len(raw_pools) > MAX_ACCOUNTS:
        raise ValueError(f"pools 不能超过 {MAX_ACCOUNTS} 个")

    accounts = []
    pools = []
    for idx, item in enumerate(raw_pools):
        acc_row, pool_row = _plugin_pool_item(item, idx)
        accounts.append(acc_row)
        pools.append(pool_row)

    collected = _time(data.get("collected_at"), "collected_at")
    if not collected:
        collected = float(time.time() if now is None else now)
    raw_ttl = data.get("ttl", DEFAULT_PLUGIN_TTL)
    if isinstance(raw_ttl, bool) or not isinstance(raw_ttl, (int, float)) or not math.isfinite(raw_ttl) or raw_ttl <= 0:
        raise ValueError("ttl 要是正数（秒）")

    payload: dict = {
        "schema": SCHEMA,
        "collected_at": collected,
        "ttl": min(MAX_TTL, max(MIN_TTL, float(raw_ttl))),
        "accounts": accounts,
        "status": raw_status,
    }
    raw_title = data.get("title") if data.get("title") is not None else default_title
    if raw_title:
        payload["title"] = raw_title
    if data.get("link") is not None:
        payload["link"] = data["link"]
    if warning:
        payload["warning"] = warning
    pooled_val = data.get("pooled") if isinstance(data.get("pooled"), bool) else default_pooled
    if pooled_val is False:
        payload["pooled"] = False
    snapshot = parse(payload)
    snapshot["pools"] = pools
    snapshot["stale"] = False
    return snapshot


def freshness(snapshot, now=None) -> str:
    """FRESH, STALE or OLD as the snapshot's ``ttl`` says of its age; NONE without one."""
    if not isinstance(snapshot, dict) or not snapshot.get("collected_at"):
        return NONE
    age = (time.time() if now is None else now) - float(snapshot["collected_at"])
    ttl = float(snapshot.get("ttl") or MIN_TTL)
    return FRESH if age <= ttl else STALE if age <= 2 * ttl else OLD


def pool(snapshot) -> dict:
    """{usable, total, next_available_at}: the source's ``pool`` when it gave one, else counted from its accounts (the
    earliest ``available_at`` of those that come back by themselves, when none can be used)."""
    given = snapshot.get("pool") if isinstance(snapshot, dict) else None
    if isinstance(given, dict):
        return dict(given)
    accounts = snapshot.get("accounts") or [] if isinstance(snapshot, dict) else []
    usable = sum(1 for a in accounts if a.get("state") == OK)
    times = [a["available_at"] for a in accounts if a.get("state") in WAITING and a.get("available_at")]
    return {"usable": usable, "total": len(accounts), "next_available_at": min(times) if times and not usable else None}


def none_signed_in(snapshot) -> bool:
    """Whether no account of ``snapshot`` can be used and none will be by itself: each needs a sign-in, has expired or is
    paused (a gateway's 503 no_account: no retry helps until its owner sees to it)."""
    accounts = snapshot.get("accounts") or [] if isinstance(snapshot, dict) else []
    return bool(accounts) and all(a.get("state") in (LOGIN, EXPIRED, PAUSED) for a in accounts)


class Store:
    """``<state>/quota/``: one file a source (see the module docstring)."""

    def __init__(self, state_dir):
        self.folder = Path(state_dir) / FOLDER

    def path(self, source) -> Path:
        if not SOURCE_ID.fullmatch(str(source or "")):
            raise ValueError(f"来源 id 不对：{source!r}")
        return self.folder / f"{source}.json"

    def read(self, source) -> dict:
        try:
            entry = read_json(self.path(source), {})
        except (OSError, ValueError):
            return {}
        return entry if isinstance(entry, dict) else {}

    def entries(self) -> list:
        """Every source's entry, by its id."""
        try:
            names = sorted(p.stem for p in self.folder.glob("*.json"))
        except OSError:
            return []
        found = []
        for name in names:
            entry = self.read(name) if SOURCE_ID.fullmatch(name) else {}
            if entry.get("source") == name:
                found.append(entry)
        return found

    def _write(self, source, entry) -> dict:
        ensure_private_dir(self.folder)
        write_json(self.path(source), entry, ensure_ascii=False, indent=1)
        return entry

    def saved(self, source, kind, snapshot, *, title="", now=None, **extra) -> dict:
        """Keep ``snapshot`` (parsed) as ``source``'s latest; the entry as written."""
        now = time.time() if now is None else now
        clean_snapshot = dict(snapshot)
        clean_snapshot.pop("stale", None)
        if snapshot.get("stale") is True:
            clean_snapshot["stale"] = True
        entry = {
            "source": source,
            "kind": kind,
            "title": title or clean_snapshot.get("title") or "",
            "snapshot": clean_snapshot,
            "read_at": now,
            "ok_at": now,
            "error": "",
            "absent": False,
            "stale": bool(clean_snapshot.get("stale", False)),
            "status": str(clean_snapshot.get("status") or "ok"),
            "warning": str(clean_snapshot.get("warning") or ""),
            **extra,
        }
        return self._write(source, entry)

    def degraded(self, source, kind, warning, *, title="", snapshot=None, now=None, **extra) -> dict:
        """Record a degraded probe result: use fresh ``snapshot`` when provided, else retain last valid snapshot as stale."""
        now = time.time() if now is None else now
        clean_warn = scrub(warning, WARNING_CHARS)
        if clean_warn == CUT:
            clean_warn = ""
        if isinstance(snapshot, dict) and bool(snapshot.get("accounts")):
            merged = {**snapshot, "status": "degraded", "stale": False}
            if clean_warn:
                merged["warning"] = clean_warn
            return self.saved(source, kind, merged, title=title, now=now, status="degraded", warning=clean_warn, **extra)
        prev = self.read(source)
        prev_snapshot = prev.get("snapshot") if isinstance(prev.get("snapshot"), dict) else None
        kept_snapshot = None
        if prev_snapshot is not None:
            kept_snapshot = {**prev_snapshot, "stale": True, "status": "degraded"}
            if clean_warn:
                kept_snapshot["warning"] = clean_warn
            if isinstance(snapshot, dict) and link_ok(snapshot.get("link")):
                kept_snapshot["link"] = snapshot["link"]  # The link the source gives now, with its warning.
        elif isinstance(snapshot, dict):
            kept_snapshot = {**snapshot, "status": "degraded", "stale": False}
            if clean_warn:
                kept_snapshot["warning"] = clean_warn
        entry = {
            **prev,
            "source": source,
            "kind": kind,
            "read_at": now,
            "error": "",
            "absent": False,
            "stale": prev_snapshot is not None,
            "status": "degraded",
            "warning": clean_warn,
            "snapshot": kept_snapshot,
            **extra,
        }
        entry.setdefault("ok_at", now if kept_snapshot is not None and prev_snapshot is None else 0)
        if title:
            entry["title"] = title
        elif kept_snapshot and kept_snapshot.get("title"):
            entry.setdefault("title", kept_snapshot["title"])
        return self._write(source, entry)

    def failed(self, source, kind, why, *, title="", absent=False, now=None, warning="", **extra) -> dict:
        """A read of ``source`` that gave no snapshot: the last valid one stays with ``stale=True`` and ``why``."""
        now = time.time() if now is None else now
        prev = self.read(source)
        prev_snapshot = prev.get("snapshot") if isinstance(prev.get("snapshot"), dict) else None
        kept_snapshot = {**prev_snapshot, "stale": True} if prev_snapshot is not None else None
        clean_warn = scrub(warning, WARNING_CHARS) if warning else ""
        if clean_warn == CUT:
            clean_warn = ""
        entry = {
            **prev,
            "source": source,
            "kind": kind,
            "read_at": now,
            "error": scrub(why, 120),
            "absent": bool(absent),
            "stale": kept_snapshot is not None,
            "status": "error",
            "warning": clean_warn,
            "snapshot": kept_snapshot,
            **extra,
        }
        entry.setdefault("ok_at", 0)
        if title:
            entry["title"] = title
        return self._write(source, entry)

    def forget(self, source) -> None:
        try:
            self.path(source).unlink()
        except (OSError, ValueError):
            pass
