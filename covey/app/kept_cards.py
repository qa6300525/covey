"""The cards a click writes again, kept by their message: a relay's fold that closes on its text (app/clicks/fold_close.py)
and a figure's state buttons (app/clicks/figure_flip.py) on an answer card or a relay. What went out is kept under
<state>/fold-cards/ with the job whose answer it is (``remember``, from app/turns/saved_send.py and app/butler/relay_send.py;
gone after maintenance's TEMPORARY_DAYS untouched); a card of an answer whose 产物 are kept up to date is read from
app/turns/answer_cards.py instead by the click, so no write takes back another's."""
from __future__ import annotations

import hashlib
from pathlib import Path

from covey.cards.review import FOLD_CLOSE_KIND
from covey.cards.rich_body import has_inputs
from covey.cards.ui_card import spec_key
from covey.core import rich_md
from covey.core.state import write_json

FOLDER = "fold-cards"
NAME_HEX = 32  # A kept card's file name: the first hex digits of its message id's sha256.


def path_of(state_dir, message_id) -> Path:
    return Path(state_dir) / FOLDER / (hashlib.sha256(str(message_id).encode()).hexdigest()[:NAME_HEX] + ".json")


def fold_value(element) -> dict | None:
    """The value of ``element``'s click when it is the text of a fold that closes on it."""
    for behavior in (element.get("behaviors") or []) if isinstance(element, dict) else ():
        if isinstance(behavior, dict) and (behavior.get("value") or {}).get("kind") == FOLD_CLOSE_KIND:
            return behavior["value"]
    return None


def folds(node, found=None) -> list:
    """The collapsible panels under ``node`` whose text is a button of FOLD_CLOSE_KIND."""
    found = [] if found is None else found
    if isinstance(node, dict):
        if node.get("tag") == "collapsible_panel" and any(fold_value(e) for e in node.get("elements") or ()):
            found.append(node)
        for value in node.values():
            folds(value, found)
    elif isinstance(node, list):
        for value in node:
            folds(value, found)
    return found


def has_fold(card) -> bool:
    """Whether ``card`` holds a fold that closes on its text."""
    return bool(folds(card))


def ui_specs(text) -> dict:
    """The specs of ``text``'s ui blocks by their key (cards/ui_card.py spec_key): what a click on one draws again."""
    return {spec_key(block.spec): block.spec for block in rich_md.blocks(text or "") if block.kind == rich_md.UI}


def remember(state_dir, message_id, card, key="", text="") -> None:
    """Keep ``card``, sent as ``message_id`` for the job ``key``, when a click changes it: a fold that closes on its text,
    a figure's state buttons, a ui block's inputs (with the specs of ``text``'s ui blocks, the reply the card shows).
    Never raises: without it the fold closes at its title alone, the figure keeps its picture, the block its values."""
    try:
        if message_id and isinstance(card, dict) and (has_fold(card) or has_inputs(card)):
            write_json(path_of(state_dir, message_id), {"message_id": message_id, "key": key, "card": card,
                                                        **({"ui": specs} if (specs := ui_specs(text)) else {})},
                       ensure_ascii=False)
    except Exception:  # noqa: BLE001 - the card is out
        pass
