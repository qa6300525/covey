"""托管's watcher at the Bridge (docs/usage.md 夜间自动推进, core/night_auto_advance.py): one thread that answers the topics' question
cards stamped to go on by themselves, once their wait is over, with their recommended options, as the Bridge (party ``bridge``,
channel ``auto``): the same answer path as the web page's (app/web/web_ops.py answer), never the owner's word.

Every TICK seconds it first ends what is over (``expire``: 忙碌托管 of an older file back to the mode it was turned on from; the
temporary window and 全部暂停 of a file with ``autonomy_v2``; the page's 设置 follows the file's stat, app/web/web_sync.py
``settings_items``), then reads the pending question records that carry a stamp, and while a window is open with
``retroactive_stamp`` on, those a window could stamp. For each stamped one, the settings decide (``verdict``): its time come, it
is answered, unless its topic's cards went on ``cap`` times in the window or 信任's hours ran out (``limit``); not yet, it waits;
its window goes on otherwise (another level or wait: MOVED), it is stamped again with its whole wait from now, or loses its stamp
when the new level does not allow it; else (paused, out of 范围, its window over, the topic no longer one a card can answer) its
stamp is dropped. A card already waiting for the owner when a window opens is stamped with its whole wait from now. Either way
its card is painted again. An answer that fails is tried again at the next look, MAX_TRIES times, then the stamp is dropped
and the card marked (``FAILED``): it waits for the owner as any, never stamped again.
"""
from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from covey.app.answers import AUTO, AnswerBy
from covey.core import butler_settings, night_auto_advance, turn_source, waiting
from covey.core.loops import every
from covey.core.store import directory_store, update_question

TICK = 30  # Seconds between looks: a card goes on at most this late, and a change of the settings shows on its card as late.
START_WAIT = 30  # Seconds after the Bridge starts before the first.
MAX_TRIES = 3
EVENT_PREFIX = "night-auto-"  # The answer's event id: its question's token after it.


class NightAutoAdvance:
    """The feature object (app/unified.py): its thread."""
    name = "night-auto-advance"

    def __init__(self, runtime, topics) -> None:
        self.runtime, self.topics = runtime, topics
        self.tries: dict[str, int] = {}  # Failed answers by token, for MAX_TRIES.

    def threads(self):
        return ((self.name, self.run),)

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def tick(self, ctx, now=None) -> list:
        """One look at ``now``: the tokens answered."""
        state = Path(ctx.state_dir)
        now = time.time() if now is None else now
        settings = self.expire(state, now)
        opened = night_auto_advance.window(settings, now)
        retro = opened is not None and night_auto_advance.autonomy_of(settings).retroactive_stamp
        store = directory_store(state / "questions")
        rows = store.query(lambda record: night_auto_advance.plan(record) is not None
                           or (retro and night_auto_advance.stampable(record)), status="pending")
        tokens = {row.get("token") for _, row in rows}
        self.tries = {token: n for token, n in self.tries.items() if token in tokens}
        pasts: dict[str, list] = {}  # A topic's answered cards, read once a look; dropped once one of its cards is answered.
        answered = []
        for path, record in sorted(rows, key=lambda row: (night_auto_advance.plan(row[1]) or {"at": now})["at"]):
            if self.runtime.shutdown.is_set():
                break
            found, topic = night_auto_advance.plan(record), str(record.get("topic_id") or "")
            if found is None:
                if opened is not None and opened.mode == night_auto_advance.BUSY:
                    from covey.app import lane_routing
                    if lane_routing.should_suppress_busy_autonomy(
                            state, topic_id=topic, chat_id=str(record.get("chat_id") or ""), now=now):
                        continue
                self.stamp_waiting(state, store, pasts, path, record, opened, now)
                continue
            said = night_auto_advance.verdict(record, settings, now)
            if (said in (night_auto_advance.DUE, night_auto_advance.WAIT)
                    and night_auto_advance.stamped_mode(found) == night_auto_advance.BUSY):
                from covey.app import lane_routing
                if lane_routing.should_suppress_busy_autonomy(
                        state, topic_id=topic, chat_id=str(record.get("chat_id") or ""), now=now):
                    said = "副线工作日静默优先于忙碌托管"
            if said == night_auto_advance.WAIT:
                continue
            target = self.target(state, record)
            if target is None:
                self.drop(path, record, None, "话题已结束或不能在卡上作答")
                continue
            current = night_auto_advance.holding(found, settings, now)
            if said == night_auto_advance.MOVED:
                why = night_auto_advance.admission(record, current, now, self.past(store, pasts, topic))
                if why:
                    self.drop(path, record, target, why)
                else:
                    self.restamp(path, record, target, current, now, "托管设置变了，从现在重新起算等待")
                continue
            why = said if said != night_auto_advance.DUE else night_auto_advance.limit(
                record, current, now, self.past(store, pasts, topic))
            if why:
                self.drop(path, record, target, why)
            elif self.answer(path, record, target, now):
                pasts.pop(topic, None)
                answered.append(record["token"])
        return answered

    def past(self, store, pasts, topic) -> list:
        """``topic``'s answered cards, read once a look (``pasts``)."""
        if topic not in pasts:
            pasts[topic] = [row for _, row in store.query(topic_id=topic, status="answered", readonly=True)] if topic else []
        return pasts[topic]

    def stamp_waiting(self, state, store, pasts, path, record, opened, now) -> None:
        """``record``, a card already waiting for the owner when the window ``opened`` is open (``retroactive_stamp``), stamped
        with its whole wait from ``now`` when it may go on in it (``admission``) and its topic is one a card can answer."""
        if (night_auto_advance.refusal(record, opened) or not waiting.classify_question(record).asks_owner
                or night_auto_advance.admission(record, opened, now,
                                                self.past(store, pasts, str(record.get("topic_id") or "")))):
            return
        target = self.target(state, record)
        if target is not None:
            self.restamp(path, record, target, opened, now, "开窗时已在等你，从现在起算等待")

    def expire(self, state, now):
        """The butler's settings at ``now``, what is over ended first (core/night_auto_advance.py ``expired``, written under the
        settings' lock only while the file still says it, core/butler_settings.py ``revise``)."""
        settings = butler_settings.load(state)
        if not night_auto_advance.expired(settings, now):
            return settings
        after = butler_settings.revise(state, lambda current: night_auto_advance.expired(current, now))
        if after is None:
            return butler_settings.load(state)
        self.runtime.log(f"autonomy over: temporary window or pause ended, or a window's end brought back, "
                         f"mode {after.autonomy_mode}")
        return after

    def target(self, state, record):
        """(app, ctx) of the ordinary topic ``record`` asks in, as a click on its card reaches it (app/topics.py ``target``:
        none for the butler's, a lead's, a retired or a 代答 topic's); None for none."""
        topic, chat = str(record.get("topic_id") or ""), str(record.get("chat_id") or "")
        found = self.topics.target(state, topic, chat)
        if found is None or found[2].get("proxy"):
            return None
        app, ctx, _ = found
        return app, dataclasses.replace(ctx, topic_id=topic)

    def restamp(self, path, record, target, found, now, why) -> None:
        """``record`` stamped to go on in the window ``found`` with its whole wait from ``now``, under its lock only while
        its stamp is still the one this look read and the owner did not hold it; its card painted again."""
        seen = night_auto_advance.plan(record)
        stamp = {night_auto_advance.RECORD: night_auto_advance.planned(found, now)}

        def change(current):
            if (night_auto_advance.plan(current) != seen or current.get(night_auto_advance.HELD) is True
                    or current.get(night_auto_advance.FAILED) is True):
                return None
            return {**current, **stamp}
        stamped = update_question(path, change, expected={"pending"})
        if stamped is None:
            return
        self.runtime.log(f"night auto-advance stamped token={str(record.get('token') or '')[:10]} "
                         f"level={found.level} at=+{found.wait}s: {why}")
        app, ctx = target
        app.questions.paint_question_state(ctx, stamped)

    def drop(self, path, record, target, why, failed=False) -> None:
        """``record``'s stamp dropped (it waits for the owner as any card; ``failed``: marked never to be stamped again) and
        its card painted again without the line."""
        token = str(record.get("token") or "")
        self.tries.pop(token, None)

        def change(current):
            if night_auto_advance.plan(current) is None:
                return None
            left = night_auto_advance.dropped(current)
            return {**left, night_auto_advance.FAILED: True} if failed else left
        dropped = update_question(path, change, expected={"pending"})
        self.runtime.log(f"night auto-advance dropped token={token[:10]}: {why}")
        if dropped is not None and target is not None:
            app, ctx = target
            app.questions.paint_question_state(ctx, dropped)

    def answer(self, path, record, target, now) -> bool:
        """``record`` answered with its recommended options (app/answers.py submitted_answer, FIELD) as the look at ``now``
        chose it (AT: read again under the card's lock); whether it was."""
        app, ctx = target
        token = str(record["token"])
        fields = {**night_auto_advance.picks(record), night_auto_advance.FIELD: True, night_auto_advance.AT: now}
        try:
            app.questions.submit_answer(ctx, str(record["chat_id"]), token, fields, EVENT_PREFIX + token,
                                        by=AnswerBy(party=turn_source.PARTY_BRIDGE, channel=AUTO))
        except Exception as exc:  # noqa: BLE001 - one card's failure is logged and tried again; the others go on
            tries = self.tries.get(token, 0) + 1
            self.tries[token] = tries
            self.runtime.log(f"night auto-advance failed token={token[:10]} try={tries}: {type(exc).__name__}: {exc}")
            if tries >= MAX_TRIES:
                self.drop(path, record, target, f"试了 {tries} 次没答上", failed=True)
            return False
        self.tries.pop(token, None)
        self.runtime.log(f"night auto-advance answered token={token[:10]} topic={str(record.get('topic_id'))[:12]} "
                         f"job=#{record.get('job_id')}")
        return True
