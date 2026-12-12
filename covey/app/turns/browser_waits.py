"""请人接手提醒 (docs/browser.md 请人接手提醒): while a topic's turn runs, its page of the 常驻浏览器 may wait for the owner: the
Harness asked them to take over (``browser_ask_human``: a QR code to scan, a code to type), or a click or Enter that changes
data waits for their yes. The turn's monitor (app/turns/worker.py) looks at the service's ``state.json`` at each tick; each
request it has not told of yet becomes one message in the topic's thread with the page as it is now, the reason, and a link
straight to the topic's 网页签 (app/turns/turn_images.py TurnImages ``send``, urgent: in personal spaces the top level gets it
too), and the task card's chat-list preview says 等你 while one waits.

- Told once a request, by this turn's runner (the requests' ids kept in memory: the runner lives as long as the turn), and
  only one that came up while this turn ran (the view's time less the request's age): one an earlier turn left waiting was
  told by that turn.
- Only for a turn that carries the browser tools (core/browser_client.py ``takes_tools``: not on a device, not a read-only,
  协作, 代答 or lead's turn).
- The picture is the service's ``snap`` (the page as a viewer sees it; the drive stays whose it is), saved in the service's
  ``shots/`` folder, which keeps a day; without it the message goes alone.
- The state file is read only when it changed (its modification time and size); never for a turn on a device.
"""
from __future__ import annotations

import base64
import os
import secrets
import time
from pathlib import Path

from covey.cards import web_links
from covey.core import background, browser_client
from covey.core.browser_drive import CONFIRM, clip
from covey.core.state import read_json

STATE = "state.json"  # service/browser_host.py STATE, read here without importing the service.
SHOTS = "shots"
SNAP_SECONDS = 15
REASON_CHARS = 120
SLACK = 5  # Seconds before the turn's start a request may have come up and still be this turn's (clocks, the file's write).


def pending(view, topic: str) -> list:
    """The requests waiting for the owner on ``topic``'s page in the service's view (state.json), oldest first."""
    for row in view.get("pages") or () if isinstance(view, dict) else ():
        if isinstance(row, dict) and row.get("topic") == topic:
            found = (row.get("drive") or {}).get("requests") if isinstance(row.get("drive"), dict) else None
            return [request for request in found or () if isinstance(request, dict) and request.get("id")]
    return []


def words(request: dict, topic: str) -> str:
    """The line the message says: what the page waits for, and where to do it."""
    reason = clip(request.get("reason") or "", REASON_CHARS)
    what = f"网页上要你确认：{reason}" if request.get("kind") == CONFIRM else f"请你接手网页：{reason}"
    url = web_links.browser_url(topic)
    return f"{what}（[到网页签里处理 ›]({url})）" if url else f"{what}（网页工作台没配，接手要在网页签里做）"


class BrowserWaits:
    """One turn's watch of its topic's page for requests that wait for the owner. ``images``: the turn's TurnImages (its
    ``send`` and messenger); ``waiting(on)``: told True when a request starts waiting and False when none waits any more."""

    def __init__(self, ctx, job, *, images, log, waiting=None, home=None):
        self.ctx, self.job, self.images, self.log, self.waiting = ctx, job, images, log, waiting
        self.topic = str(getattr(job, "topic_id", "") or "")
        self.home = Path(home) if home is not None else browser_client.home()
        self.path = browser_client.service_dir(self.home) / STATE
        self.stamp = None
        self.told: set = set()
        self.on = False
        self.started = time.time()

    def check(self) -> None:
        """One look at the state file; a new request is told on a card-updates thread. Never raises."""
        try:
            stat = self.path.stat()
        except OSError:
            self.settle([])  # The service stopped: nothing waits on it any more.
            return
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp == self.stamp:
            return
        self.stamp = stamp
        try:
            view = read_json(self.path, {})
        except (OSError, ValueError):
            return  # Being written again; the next tick reads it.
        requests = pending(view, self.topic)
        at = float(view.get("at") or 0) if isinstance(view, dict) else 0.0
        for request in requests:
            if request["id"] in self.told:
                continue
            self.told.add(request["id"])
            if at - float(request.get("age") or 0) >= self.started - SLACK:
                background.start(background.CARD_UPDATES, self.tell, dict(request))
        self.settle(requests)

    def settle(self, requests) -> None:
        on = bool(requests)
        if on == self.on:
            return
        self.on = on
        if self.waiting is not None:
            try:
                self.waiting(on)
            except Exception as exc:  # noqa: BLE001 - the card's preview is a nicety; the message is what counts
                self.log(f"browser wait preview not shown job=#{self.job.job_id}: {type(exc).__name__}")

    def tell(self, request: dict) -> None:
        """The message of one request: the page's picture with the line, or the line alone. Never raises."""
        note = words(request, self.topic)
        path = self.snap(request["id"])
        try:
            if path is not None:
                self.images.send(path, note, True, f"browser-{request['id']}")
            else:
                self.images.messenger.send_message(self.ctx.profile, str(self.job.chat_id or ""), note,
                                                   f"browser-{self.job.message_id}-{request['id']}",
                                                   voice=self.images.voice,
                                                   reply_to_message_id=self.ctx.reply_to_message_id)
            self.log(f"browser wait told job=#{self.job.job_id} request={request['id']} kind={request.get('kind')}"
                     f" picture={path is not None}")
        except Exception as exc:  # noqa: BLE001 - logged; the web page's 网页签 still shows the request
            self.log(f"browser wait not told job=#{self.job.job_id} request={request['id']}: {type(exc).__name__}")

    def snap(self, request_id: str):
        """The topic's page as a JPEG file in the service's shots folder (kept a day), None when it cannot be had."""
        try:
            got = browser_client.call(self.home, {"cmd": "snap", "topic": self.topic}, timeout=SNAP_SECONDS)
        except OSError as exc:
            self.log(f"browser wait picture not taken job=#{self.job.job_id}: {type(exc).__name__}")
            return None
        if not got.get("ok") or not got.get("data"):
            return None
        folder = browser_client.service_dir(self.home) / SHOTS
        try:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            path = folder / f"ask-{request_id}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}.jpg"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(base64.b64decode(got["data"]))
        except (OSError, ValueError) as exc:
            self.log(f"browser wait picture not saved job=#{self.job.job_id}: {type(exc).__name__}")
            return None
        return path
