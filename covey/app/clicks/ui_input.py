"""A choice on a ui block's input (智能 UI, cards/ui_card.py UI_KIND): the card shows the block worked out at it.

The card as it went out is kept by its message with the specs of its reply's ui blocks (app/kept_cards.py ``remember``);
an answer card whose 产物 or memory lines are kept up to date is read from app/turns/answer_cards.py instead, so no write
takes back another's. A click takes the block's values so far (the record's ``ui_state``) with the one chosen, draws the
block again under its next version (a fold it was made in closes) in place of its run of elements and writes the card
again: nothing runs, no task starts, no lock is held across the Feishu call (rule 1). A choice that is none of the
input's, a spec or card no longer kept: the card stays as it is. The owner's click alone, as every button of a topic's card.
"""
from __future__ import annotations

import functools

from covey.app import kept_cards
from covey.app.card_lanes import after_ack
from covey.app.turns import answer_cards
from covey.cards import ui_card
from covey.core import ui_spec
from covey.core.state import read_for_write, write_json


def chosen(spec, ident, value):
    """``value`` as the input ``ident`` of ``spec`` takes it (one of its choices, of the same type), else None."""
    node = next((node for node in ui_spec.inputs(spec["root"]) if node["id"] == ident), None)
    if node is None:
        return None
    return next((choice for _, choice in ui_card.choices(node) if ui_spec.same_value(choice, value)), None)


class UiInput:
    def __init__(self, runtime, messenger) -> None:
        self.runtime, self.messenger = runtime, messenger

    @staticmethod
    def matches(raw) -> bool:
        return isinstance(raw, dict) and raw.get("kind") == ui_card.UI_KIND

    def claim(self, ctx, event, raw, owner):
        """A choice on a ui block's input (app/unified.py PANELS), else None."""
        if not self.matches(raw):
            return None
        if not owner:
            return "owner_only"
        message_id = str(event.get("message_id") or "")
        if not message_id:
            return "ui_stale"
        after_ack(functools.partial(self.change, ctx, message_id, dict(raw)))
        return "ui_input"

    def change(self, ctx, message_id, raw) -> None:
        """Write the card ``message_id`` again with the ui block ``raw["ui"]`` at the choice ``raw`` carries. Never
        raises: the card stays as it is."""
        try:
            path = kept_cards.path_of(ctx.state_dir, message_id)
            saved = read_for_write(path)
            spec = (saved.get("ui") or {}).get(str(raw.get("spec") or "")) if saved else None
            if not spec:
                self.runtime.log(f"ui card not kept message={message_id[-10:]}")
                return
            block, ident = str(raw.get("ui") or ""), str(raw.get("input") or "")
            value = chosen(spec, ident, raw.get("value"))
            if value is None:
                return
            state = dict(saved.get("ui_state") or {})
            mine = state.get(block) or {"values": {}, "version": 0}
            values, version = {**mine["values"], ident: value}, int(mine["version"]) + 1
            job = str(saved.get("key") or "")
            kept = answer_cards.kept_card(ctx.state_dir, job, message_id) if job else None
            card = ui_card.replaced(kept if kept is not None else saved.get("card"), block,
                                    ui_card.elements(spec, values, block, version))
            if card is None:
                return
            if not answer_cards.patched(self.messenger, ctx.profile, message_id, card):
                self.runtime.log(f"ui block not redrawn message={message_id[-10:]}")
                return
            state[block] = {"values": values, "version": version}
            write_json(path, {**saved, "card": card, "ui_state": state}, ensure_ascii=False)
            if kept is not None:
                answer_cards.keep_card(ctx.state_dir, job, message_id, card)
        except Exception as exc:  # noqa: BLE001
            self.runtime.log(f"ui input failed: {type(exc).__name__}")
