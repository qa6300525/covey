"""超时提醒 (docs/usage.md 超时提醒): a question card that waits for the owner and will not go on by itself is told of once, in a
short message, when he has not answered it ``wait_remind_minutes`` after it was shown (main-thread.json, core/butler_settings.py;
off unless he turns it on in web settings). The Bridge's thread (app/panels/wait_remind.py) looks every 30 seconds; this module
decides which cards, keeps the ledger of the ones told of and words the message.

- Which cards (``due``): pending and in front of the owner (the thread asks ``asks_owner``, the 等你 test the 看板, the 早晚汇总 and
  the web page share), of a topic on the board (not the butler's own), not held for a project's lead, and with no 自动推进 stamp: a
  card stamped goes on by itself and needs no word; 「先等我」 drops its stamp, so a card he paused is told of like any.
- Never a nuisance: off by default; in the quiet hours nothing is sent and nothing recorded, and the first look after them tells
  of the cards still waiting in one message; turned on, a card that was already overdue then (``wait_remind_since``, ``switch``)
  is never told of, so the cards waiting for days do not all come at once; a card is told of once in its life (the ledger,
  ``claim``), and the cards one look finds go in one message (``words``).
- AGENTS.md rule 1: ``claim`` records the cards under the ledger's lock before the message goes, outside it; a send that failed
  outright gives them back (``release``) for the next look, one that may have gone out keeps them: never sent twice.

Standard library and core modules only."""
from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping
from pathlib import Path

from covey.core import night_auto_advance, triage
from covey.core.locks import resource_lock
from covey.core.progress import minutes_words
from covey.core.state import read_for_write, write_json

FILE = "wait-remind.json"  # <state>/: {"told": {token: when it was told of}}.
KEEP_SECONDS = 30 * 86400  # A card no longer waiting is forgotten this long after it was told of.
LISTED_MOST = 5  # Cards a message names; the rest are counted.
TITLE_MOST = 24  # Characters of a topic's title in the message.


def switch(settings, minutes, now) -> dict:
    """The settings fields the 超时提醒 row's ``minutes`` (0 off) sets at ``now``: turned on from off, ``wait_remind_since`` is
    ``now``; a change of minutes while on keeps it; off drops it. {} when nothing changes."""
    since = (settings.wait_remind_since if settings.wait_remind_minutes else now) if minutes else 0.0
    changes = {"wait_remind_minutes": minutes, "wait_remind_since": since}
    return {key: value for key, value in changes.items() if getattr(settings, key) != value}


def shown_at(record) -> float:
    """When the card ``record`` was put in front of the owner (``shown_at``, epoch seconds as the records hold them; ``created_at``
    for one without it), 0.0 when it says neither."""
    for key in ("shown_at", "created_at"):
        value = record.get(key)
        if type(value) in (int, float) and value > 0:
            return float(value)
    return 0.0


def due(record, settings, now) -> bool:
    """Whether the card ``record`` is one to tell the owner of at ``now`` (``settings``: the butler's, already read): 超时提醒
    on, pending, not held for a project's lead, no 自动推进 stamp, and overdue (``wait_remind_minutes`` after it was shown) at or
    after ``wait_remind_since``, by ``now``. Whether it is in front of him and of a topic on the board is the caller's."""
    minutes = settings.wait_remind_minutes
    if not minutes or not isinstance(record, Mapping) or record.get("status", "pending") != "pending":
        return False
    if triage.held(record) or night_auto_advance.plan(record) is not None:
        return False
    shown = shown_at(record)
    overdue = shown + minutes * 60
    return bool(shown) and settings.wait_remind_since <= overdue <= now


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def claim(state_dir, tokens: Iterable[str], now, waiting: Iterable[str]) -> list:
    """Of ``tokens``, the cards not told of yet, recorded as told of at ``now`` under the ledger's lock (the message goes after,
    outside it). ``waiting``: the tokens of every card still pending; one told of that is not among them is forgotten after
    KEEP_SECONDS. core/state.py Unreadable (nothing recorded) when the ledger is there and cannot be read now."""
    still = set(waiting)
    with resource_lock("wait-remind", str(path(state_dir))):
        data = read_for_write(path(state_dir))
        told = data.get("told") if isinstance(data.get("told"), dict) else {}
        kept = {token: at for token, at in told.items()
                if isinstance(at, (int, float)) and (token in still or now - at < KEEP_SECONDS)}
        new = [token for token in dict.fromkeys(tokens) if token not in kept]
        if new or kept != told:
            write_json(path(state_dir), {**data, "told": {**kept, **dict.fromkeys(new, now)}}, ensure_ascii=False, indent=1)
    return new


def release(state_dir, tokens: Iterable[str], at) -> None:
    """``tokens`` claimed at ``at`` taken back (their message failed outright): the next look tells of them again. One claimed
    again since (another time) stays."""
    gone = set(tokens)
    with resource_lock("wait-remind", str(path(state_dir))):
        data = read_for_write(path(state_dir))
        told = data.get("told") if isinstance(data.get("told"), dict) else {}
        write_json(path(state_dir), {**data, "told": {token: when for token, when in told.items()
                                                      if not (token in gone and when == at)}},
                   ensure_ascii=False, indent=1)


@dataclasses.dataclass(frozen=True)
class Card:
    """A card to tell the owner of: its token, its topic's key, T number ('' without one) and title, how long it waited (s), and
    the topic's page on the web ('' without the page)."""
    token: str
    topic: str
    label: str
    title: str
    waited: float
    url: str = ""


def named(card: Card) -> str:
    """"T12「改登录页」": the card's topic as the message names it."""
    title = card.title if len(card.title) <= TITLE_MOST else card.title[:TITLE_MOST - 1] + "…"
    return f"{card.label}「{title}」" if card.label else f"「{title}」"


def words(cards: list, minutes, url="") -> str:
    """The one message for ``cards`` (Card, the longest waiting first), ``minutes`` the owner's wait, ``url`` the web page's
    address ('' without one: the message says to answer on the card). One card links its topic's page, more the page."""
    if len(cards) == 1:
        card = cards[0]
        tail = f"去网页回：{card.url}" if card.url else "在原问题卡上回就行。"
        return f"{named(card)}的问题卡等你 {minutes_words(card.waited)}了，还没回。{tail}"
    listed = [f"{named(card)}等了 {minutes_words(card.waited)}" for card in cards[:LISTED_MOST]]
    more = len(cards) - LISTED_MOST
    if more > 0:
        listed.append(f"另有 {more} 张")
    tail = f"去网页看：{url}" if url else "在原问题卡上回就行。"
    return f"有 {len(cards)} 张问题卡等你超过 {minutes_words(minutes * 60)}还没回：{'；'.join(listed)}。{tail}"
