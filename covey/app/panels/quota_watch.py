"""账号与额度 at the Bridge (docs/quota.md): one thread that keeps the quota snapshots (core/quota.py) current, unless
COVEY_QUOTA=0. Every TICK seconds the sources that are due are read (core/quota_sources.py ``refresh``: an enabled Harness's
own sign-in, Codex's, app/account_pools.py ``sources``; the extensions' sources, the commands and addresses of
quota-sources.json, each at its own interval) and the snapshots of a Harness's pool of
accounts are written from the accounts' state (app/account_pools.py: Antigravity's ``snapshots``, no account is asked). The page and the
failure cards read the files; the one thing sent from here is the owner's notice when a source has no account left to use or an
account needs a sign-in again (app/panels/quota_notice.py), after each look. The page's 刷新 reads at once (app/web/web_quota.py Refresher).

The thread always runs: with nothing to read (no Harness that reads its own sign-in, no extension's or plugin's source, no
quota-sources.json, fewer than two agy accounts) a look reads nothing. A plugin with a quota source installed, enabled or set up while the Bridge runs is read at
once (``wake``, app/unified.py's plugin lifecycle), not at the next restart. ``wanted`` still tells the page whether there
is anything to refresh. A quota-sources.json that may not be used (another user's, or others may write it) is written to
the log once a change.
"""
from __future__ import annotations

import hashlib
import threading
import time

from covey.app import account_pools
from covey.app.channels.plain_presenter import deliver_system_notice
from covey.app.harnesses import declared
from covey.app.panels import pins, quota_notice
from covey.core import gates, quota, quota_sources

TICK = 60  # Seconds between looks.
START_WAIT = 20  # Seconds after the Bridge starts before the first.


def wanted(environ=None) -> bool:
    """Whether there is anything to read (see the module docstring): a Harness that reads its own sign-in counts whether
    or not it is signed in here (its read says; the page shows a source only once it has given a snapshot)."""
    if not quota_sources.enabled(environ):
        return False
    found, problem = quota_sources.sources(environ)
    return bool(found or problem or declared(gates.QUOTA_SOURCE)
                or any(pool.configured(environ) for _, pool in account_pools.pools()))


class QuotaWatch:
    """The feature object (app/unified.py): its thread, and ``wake`` for a source that should be read now."""
    name = "quota"

    def __init__(self, runtime, messenger=None, voice=None, apps=None) -> None:
        self.runtime, self.messenger, self.voice = runtime, messenger, voice
        self.apps = {} if apps is None else apps  # The Bridge's apps by Harness (live): whose sign-in to read.
        self.problem = ""
        self.notice = None
        self.failing = {}  # Source id -> why its last read failed, for the log line when that changes.
        self.woken = threading.Event()
        self.lock = threading.Lock()
        self.forced: set[str] = set()  # Source ids to read at the next look whatever their time.

    def threads(self):
        return ((self.name, self.run),)

    def wake(self, source_ids=()) -> None:
        """Look now (a plugin with a quota source came, went or changed its settings), reading ``source_ids`` whatever
        their time: a source that said "absent" an hour ago is read again once its key is set up."""
        with self.lock:
            self.forced.update(source_ids)
        self.woken.set()

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        while not self.runtime.shutdown.is_set():
            self.woken.clear()
            try:
                self.tick(ctx)
            except Exception as exc:  # noqa: BLE001 - one look's failure is logged; the next look tries again
                self.runtime.log(f"{self.name} look failed: {type(exc).__name__}: {exc}")
            # The next look in TICK seconds, sooner when ``wake`` asks; a second's slices so a shutdown is seen at once.
            for _ in range(TICK):
                if self.woken.wait(1) or self.runtime.shutdown.is_set():
                    break

    def tick(self, ctx) -> list:
        """One look: the due sources read (and the ones ``wake`` asked for) and the agy snapshots written; the source ids
        written."""
        if not quota_sources.enabled():
            return []
        with self.lock:
            forced, self.forced = self.forced, set()
        found, problem = account_pools.sources(self.apps)
        if problem != self.problem:
            self.problem = problem
            if problem:
                self.runtime.log(f"quota: {quota_sources.CONFIG_FILE} not used: {problem}")
        quota_sources.forget_gone(ctx.state_dir, found)
        done = quota_sources.refresh(ctx.state_dir, found)
        known = {source.id for source in found}
        if forced & known:
            done += [sid for sid in quota_sources.refresh(ctx.state_dir, found, only=tuple(forced & known), force=True)
                     if sid not in done]
        self.note(ctx.state_dir, done)
        for _, pool in account_pools.pools():
            done += pool.snapshots(ctx.state_dir)
        self.tell(ctx)
        return done

    def note(self, state_dir, ids) -> None:
        """One log line when a source's reads begin to fail (and why) and one when it reads again: what the page shows as
        上次读取没成功 can be looked up afterwards."""
        store = quota.Store(state_dir)
        for source in ids:
            why = str(store.read(source).get("error") or "")
            if why != self.failing.get(source, ""):
                self.runtime.log(f"quota source {source}: " + (f"read failed: {why}" if why else "read again"))
                self.failing[source] = why

    def tell(self, ctx) -> str:
        """The owner's notice of what turned true since the last look (app/panels/quota_notice.py); never raises. The text sent."""
        if self.messenger is None or self.voice is None:
            return ""
        if self.notice is None:
            self.notice = quota_notice.Notice(ctx.state_dir, lambda text: self.send(ctx, text), self.runtime.log)
        try:
            return self.notice.step()
        except Exception as exc:  # noqa: BLE001 - the next look tries again
            self.runtime.log(f"quota notice failed: {type(exc).__name__}")
            return ""

    def send(self, ctx, text):
        """``text`` to the notify channel (Feishu or external plain-text, with 3-min cross-channel dedup):
        True when sent or deduplicated, False when failed, None with no reachable channel."""
        digest = hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:12]
        key = self.voice.safe_key(f"quota-notice-{int(time.time())}")
        channel_used, plain_ok = deliver_system_notice(self.runtime, f"quota-notice:{digest}", text, key)
        if channel_used == "deduped":
            return True
        if channel_used == "none":
            return None
        if channel_used != "feishu":
            return plain_ok
        chat = self.runtime.access.notify_chat()
        if not chat:
            return None
        return self.messenger.send_message(ctx.profile, chat, text, key, voice=self.voice,
                                           on_sent=lambda message: pins.remember_notice(ctx.state_dir, chat, message))
