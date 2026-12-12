"""A figure's state button (cards/rich_body.py figure, FIGURE_KIND): the card shows that state's picture.

A figure of several states (core/rich_md.py figure, ``covey figure render --vary``) is a picture with a button for each
state under it; each button carries its state's uploaded picture. The card as it went out is kept by its message
(app/kept_cards.py ``remember``), and an answer card whose 产物 are kept up to date is read from app/turns/answer_cards.py
instead, so no write takes back another's. A click
writes the card again with the figure's picture the clicked state's and that state's button the primary one: nothing
runs, no task starts, no lock is held across the Feishu call (rule 1). A card no longer kept (sent before this release,
or past maintenance's days) keeps its picture. The owner's click alone, as every button of a topic's card.
"""
from __future__ import annotations

import copy
import functools

from covey.app.card_lanes import after_ack
from covey.app import kept_cards
from covey.app.turns import answer_cards
from covey.cards.rich_body import FIGURE_KIND, STATE_TYPES, figure_buttons
from covey.core.state import read_for_write, write_json


def _value(button) -> dict:
    return next(b["value"] for b in button["behaviors"] if (b.get("value") or {}).get("kind") == FIGURE_KIND)


def _picture(node, picture_id):
    """The figure picture ``picture_id`` under ``node``, or None."""
    if isinstance(node, dict):
        if node.get("tag") == "img" and node.get("element_id") == picture_id:
            return node
        nodes = node.values()
    elif isinstance(node, list):
        nodes = node
    else:
        return None
    return next((found for child in nodes if (found := _picture(child, picture_id)) is not None), None)


def flipped(card, picture_id, key, index) -> dict | None:
    """``card`` with the figure ``picture_id`` showing the picture ``key`` and its state ``index``'s button chosen (two
    states may show one picture); None when the card has no such figure or no button of it is that state."""
    card = copy.deepcopy(card)
    picture = _picture(card, picture_id)
    buttons = [button for button in figure_buttons(card) if _value(button).get("fig") == picture_id]
    if picture is None or not any(_value(button).get("i") == index and _value(button).get("key") == key for button in buttons):
        return None
    picture["img_key"] = key
    for button in buttons:
        button["type"] = STATE_TYPES[_value(button).get("i") == index]
    return card


class FigureFlip:
    def __init__(self, runtime, messenger) -> None:
        self.runtime, self.messenger = runtime, messenger

    @staticmethod
    def matches(raw) -> bool:
        return isinstance(raw, dict) and raw.get("kind") == FIGURE_KIND

    def claim(self, ctx, event, raw, owner):
        """A click on a figure's state button (app/unified.py PANELS), else None."""
        if not self.matches(raw):
            return None
        if not owner:
            return "owner_only"
        message_id = str(event.get("message_id") or "")
        if not message_id:
            return "figure_stale"
        index = raw.get("i") if isinstance(raw.get("i"), int) else -1
        after_ack(functools.partial(self.flip, ctx, message_id, str(raw.get("fig") or ""), str(raw.get("key") or ""), index))
        return "figure_flip"

    def flip(self, ctx, message_id, picture_id, key, index) -> None:
        """Write the card ``message_id`` again with its figure ``picture_id`` showing ``key``. Never raises: the card keeps
        the picture it shows."""
        try:
            path = kept_cards.path_of(ctx.state_dir, message_id)
            saved = read_for_write(path)
            if not saved:
                self.runtime.log(f"figure card not kept message={message_id[-10:]}")
                return
            job = str(saved.get("key") or "")
            kept = answer_cards.kept_card(ctx.state_dir, job, message_id) if job else None
            card = flipped(kept if kept is not None else saved.get("card"), picture_id, key, index)
            if card is None:
                return
            if not answer_cards.patched(self.messenger, ctx.profile, message_id, card):
                self.runtime.log(f"figure not flipped message={message_id[-10:]}")
                return
            write_json(path, {**saved, "card": card}, ensure_ascii=False)
            if kept is not None:
                answer_cards.keep_card(ctx.state_dir, job, message_id, card)
        except Exception as exc:  # noqa: BLE001
            self.runtime.log(f"figure flip failed: {type(exc).__name__}")
