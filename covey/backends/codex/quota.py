"""Codex 的额度 (docs/quota.md): the 5-hour and weekly limits of the ChatGPT account this machine's Codex signed in with,
read off its App Server's ``account/rateLimits/read`` (a read of the usage endpoint: no turn, no token) and printed as one
snapshot of format 1 (core/quota.py). The quota watch runs it as a command source (bin/covey_codex_quota.py, the backend's
``quota_source``, app/account_pools.py ``sources``), so the reads, the failures and the page are the ones every source has.

- ``snapshot(account, limits, now)``: the snapshot of an ``account/read`` and an ``account/rateLimits/read`` answer, None
  when there is nothing to show: no sign-in, or one with an API key or a cloud's credentials (they have no such limits).
  Whether the account can be used is the server's word (``ordinaryUsageAllowed``); a bucket it says nothing of is spent
  when it says a limit was reached or a window is full.
- ``read(command, seconds)``: asks a ``codex app-server`` of ``command`` both, within ``seconds``, and closes it.
- ``main``: prints the snapshot; ``{"status": "absent"}`` with nothing to show (no Codex here, no ChatGPT sign-in: the page
  draws no row and the watch asks again hours later); ``{"status": "error", "error": ...}`` when the read failed (the page
  keeps the last reading and says why). Nothing of the sign-in is printed but the readings: no e-mail, account id or plan.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from covey.backends.codex.rpc import AppServer, RpcError
from covey.core import quota

TITLE = "Codex"
ALIAS = "ChatGPT 账号"  # The signed-in account's row; another bucket's (a model of its own) is named by the server.
MAIN_LIMIT = "codex"
TTL = 600  # Seconds a reading counts as fresh: the watch reads every 300 (core/quota_sources.py INTERVAL).
READ_SECONDS = 25  # The whole read; the source's own timeout (``SOURCE_TIMEOUT``) stops the command later than this.
SOURCE_TIMEOUT = 40
# A window by its length in minutes; an App Server that does not give the length had the 5-hour window first.
KINDS = {300: ("5h", "5 小时"), 1440: ("day", "天"), 10080: ("7d", "周")}
SLOT_MINUTES = {"primary": 300, "secondary": 10080}


def window(row, slot) -> dict | None:
    """One window of a bucket (``slot`` primary or secondary) in the snapshot's words; None without a reading."""
    if not isinstance(row, dict):
        return None
    used, minutes, resets = row.get("usedPercent"), row.get("windowDurationMins"), row.get("resetsAt")
    if isinstance(used, bool) or not isinstance(used, (int, float)):
        return None
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes <= 0:
        minutes = SLOT_MINUTES[slot]
    kind, label = KINDS.get(minutes, ("other", f"{round(minutes / 60)} 小时"))
    shown = {"kind": kind, "label": label, "used": min(1.0, max(0.0, used / 100))}
    if not isinstance(resets, bool) and isinstance(resets, int) and resets > 0:
        shown["resets_at"] = resets
    return shown


def account(alias, bucket, allowed=None) -> dict:
    """One bucket as an account row. ``allowed``: the server's word on ordinary use (the signed-in account's bucket only)."""
    windows = [w for w in (window(bucket.get(slot), slot) for slot in SLOT_MINUTES) if w]
    full = [w for w in windows if w["used"] >= 1]
    spent = (allowed is False) if isinstance(allowed, bool) else bool(bucket.get("rateLimitReachedType") or full)
    resets = [w["resets_at"] for w in (full or windows) if w.get("resets_at")]
    return {"alias": alias, "state": "spent" if spent else "ok",
            "available_at": max(resets) if spent and resets else None, "windows": windows}


def snapshot(signed_in, limits, now) -> dict | None:
    """The snapshot of ``signed_in`` (``account/read``'s answer) and ``limits`` (``account/rateLimits/read``'s); None
    with nothing to show (see the module docstring)."""
    who = signed_in.get("account") if isinstance(signed_in, dict) else None
    if not isinstance(who, dict) or who.get("type") != "chatgpt" or not isinstance(limits, dict):
        return None
    main = limits.get("rateLimits") if isinstance(limits.get("rateLimits"), dict) else {}
    by_id = limits.get("rateLimitsByLimitId") if isinstance(limits.get("rateLimitsByLimitId"), dict) else {}
    main_id = main.get("limitId") or MAIN_LIMIT
    allowed = limits.get("ordinaryUsageAllowed")
    rows = [account(ALIAS, by_id.get(main_id) if isinstance(by_id.get(main_id), dict) else main, allowed)]
    others = [(limit, bucket) for limit, bucket in sorted(by_id.items()) if limit != main_id and isinstance(bucket, dict)]
    for number, (limit, bucket) in enumerate(others, 1):
        # The server's name of the model the bucket is for; one the page could not show (core/quota.py scrub) a number.
        name = quota.scrub(bucket.get("limitName") or limit, quota.ALIAS_CHARS)
        rows.append(account(name if name and name != quota.CUT else f"其他额度 {number}", bucket))
    rows = [row for row in rows if row["windows"] or row["state"] != "ok"]  # A bucket with no limit shows nothing.
    if not rows:
        return None
    shown = {"schema": 1, "title": TITLE, "collected_at": now, "ttl": TTL, "accounts": rows}
    if len(rows) > 1:
        shown["pooled"] = False  # A model's own limit: it does not stand in for the account's.
    return shown


def read(command, seconds) -> tuple:
    """(``account/read``'s answer, ``account/rateLimits/read``'s or None when the sign-in is not ChatGPT's) from an App
    Server of ``command``, closed before it returns. OSError when it cannot start, RpcError when it does not answer in time
    or answers with an error."""
    deadline = time.monotonic() + seconds

    def left():
        return max(0.1, deadline - time.monotonic())

    rpc = AppServer([*command, "app-server", "--stdio"], os.getcwd(), dict(os.environ))
    try:
        rpc.request("initialize", {"clientInfo": {"name": "covey_quota", "version": "1.0"}}, timeout=left())
        rpc.send({"method": "initialized"})
        signed_in = rpc.request("account/read", {"refreshToken": False}, timeout=left())
        who = signed_in.get("account") if isinstance(signed_in, dict) else None
        if not isinstance(who, dict) or who.get("type") != "chatgpt":
            return signed_in, None
        # A background poll: the reset credits' details are another request the page has no use for.
        return signed_in, rpc.request("account/rateLimits/read", {"excludeResetCreditDetails": True}, timeout=left())
    finally:
        rpc.close()


def outcome(command, now=None) -> dict:
    """What ``main`` prints for ``command`` (see the module docstring)."""
    try:
        signed_in, limits = read(command, READ_SECONDS)
    except FileNotFoundError:
        return {"status": "absent"}
    except OSError as exc:
        return {"status": "error", "error": f"Codex 启动不了（{type(exc).__name__}）"}
    except RpcError as exc:
        said = exc.rpc_error.get("message") if isinstance(exc.rpc_error, dict) else ""
        return {"status": "error", "error": f"Codex 读额度出错：{said}" if said else f"Codex {READ_SECONDS} 秒内没有读到额度"}
    found = snapshot(signed_in, limits, time.time() if now is None else now)
    return found if found is not None else {"status": "absent"}


def main(argv=None) -> int:
    """Print the outcome for the Codex command in ``argv`` (default ``codex``); always exits 0, the JSON says how it went."""
    parser = argparse.ArgumentParser(prog="covey_codex_quota.py",
                                     description="打印本机 Codex 登录的 ChatGPT 账号的额度快照（docs/quota.md）")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="话题跑 Codex 用的命令，默认 codex")
    command = parser.parse_args(argv).command or ["codex"]
    json.dump(outcome(command), sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
