"""夜间自动推进 (docs/usage.md 夜间自动推进): a topic's question card nobody answers goes on with its recommended options once
the owner's wait is over, in the window his 托管模式 (``mode``, main-thread.json ``autonomy_mode``: core/butler_settings.py) opens:
严格手动 (MANUAL, the default) none; 夜间托管 (NIGHT) his 夜间免打扰 (core/quiet_hours.py, no second one), with the minutes of
``night_auto_advance``; 忙碌托管 (BUSY) from when he turned it on until ``busy_until``, day or night, with ``busy_wait_minutes``,
then back to the mode he turned it on from (``busy_return_mode``: the Bridge's watcher writes it, ``expired``). A file from before
the modes says only ``night_auto_advance``: its minutes on is 夜间托管, else 严格手动. At most ``max_per_topic`` cards of one topic go
on in one window (a night, one 忙碌托管; ``cap``). The page's mode row writes the fields together (``switch``).

An allow list, never a guess from the words, the same in both modes: only a card whose every question the asking turn marked
``night_auto`` true (core/checkpoint.py NIGHT_AUTO_RULE, given to a topic's turn while a mode other than 严格手动 is on) goes on,
and only when each is safe to pick for (``refusal``): a single choice whose options mark exactly one 推荐 (``recommended`` true, or
the label's “（推荐）”; a multiple choice is the owner's to pick), none of the five kinds the owner is always asked, by its words or
its kind, nor owner_asked or blocked (core/ask_kinds.py ``question_kind`` is ``other``), no word of what is never done unattended
(UNATTENDED_WORDS: 合入主干, 推远端, 批量换配置, a command on another device), and no approval (``deploy``, ``approval``, an
option's ``grants_approval``) and no secret. A card's extra question (app/questions/question_dedup.py) is left unanswered.

- ``stamp``: when the record is saved (app/questions/native_questions.py register) in a window (``window``), a card that may go on
  gets ``auto_advance`` {at, wait, until, mode}: it goes on at ``at`` (saved + wait), and only before ``until``, the end of the
  window it was asked in. Not stamped then, it never goes on, whatever the settings say later.
- ``on_show``: a card first shown well after it was saved (handed on by a project's lead, sent again) gets its whole wait from then.
- ``verdict``: what the Bridge's watcher (app/panels/night_auto_advance.py) does with a stamped pending card now; it drops the
  stamp of a card that may no longer go on (its mode turned off or over, the quiet hours over) and paints the card again.
- The answer is the Bridge's (app/answers.py: party ``bridge``, channel ``auto``, response_kind KIND, its 补充说明 NOTE): never the
  owner's word, never noted as his decision, never an approval (core/device_access.py, app/project/project_approvals.py take his
  own answer only).

Standard library and core modules only."""
from __future__ import annotations

import dataclasses
import datetime
import re
from collections.abc import Iterable, Mapping

from covey.core import ask_kinds, butler_settings, look, project_gates, quiet_hours, waiting
from covey.core.state import epoch_seconds

FLAG = "night_auto"  # A question's: the asking turn allows it to go on unanswered at night.
RECORD = "auto_advance"  # A question record's: {at, wait, until} (epoch seconds, seconds, epoch seconds) while it may go on.
KIND = "night_auto"  # The answered record's response_kind.
FIELD = "_night_auto"  # The form the Bridge submits: its recommended options, as the Bridge's (app/answers.py submitted_answer).
# The form's time of the look that chose the card: under the card's lock, ``verdict`` is read again at it with the settings
# as they are then (app/questions/questions.py), not as they were before the cards ahead of it were answered.
AT = "_night_auto_at"
CHANNEL = "auto"  # app/answers.py AnswerBy.channel of that answer.
HELD = "night_auto_held"  # Owner clicked 「先等我」 on a pending card: never auto-advance this card.
OVERRIDE_OF = "night_auto_override_of"  # Token of an auto-answered card replaced by 「改选」.
CONTROL = "night_auto_control"  # {stopped_at?, overridden_at?, override_token?} on an auto-answered card.
MANUAL, NIGHT, BUSY = butler_settings.AUTONOMY_MODES  # 托管模式: 严格手动, 夜间托管, 忙碌托管.
MODE_NAMES = {MANUAL: "严格手动", NIGHT: "夜间托管", BUSY: "忙碌托管"}
# What a card that went on by itself is called, by the mode it was stamped in (``stamped_mode``): its hint, title and notes.
WORDS = {NIGHT: "夜间自动推进", BUSY: "忙碌托管自动推进"}
NIGHT_WAIT_DEFAULT = 10  # Minutes, 夜间托管 turned on from the mode row while ``night_auto_advance`` says none.
BUSY_WAIT_DEFAULT = 10  # Minutes, ``busy_wait_minutes`` never set.
MAX_PER_TOPIC_DEFAULT = 2  # ``max_per_topic`` never set.
# The mode row's busy choices (``switch``): how long 忙碌托管 stays on from the click; None to the end of the day (Asia/Shanghai).
BUSY_SPANS = {"busy_2h": 2 * 3600, "busy_4h": 4 * 3600, "busy_today": None}
SLACK = 60  # A card shown within this of when it was saved keeps its time (the card already says it).
DUE, WAIT = "due", "wait"  # ``verdict``'s words for a card that goes on now and one that waits; anything else is why not.
NOTE = ("（{words}：用户{wait}没回，Bridge 按推荐项替用户选的。不是用户本人的回答，不算同意或授权，也不写进长期决定；"
        "后面碰到要用户定的事照常问。）")
NOTE_PREFIXES = tuple(f"（{words}：" for words in WORDS.values())  # How the note starts (app/web/web_said.py reads past it).

# Additional unattended-only guardrails (kept out of project_gates so question_dedup / lead rules stay unaffected): what is
# never picked with nobody there, however it is put: 合入主干, 推远端, 批量换配置, a command on another machine, 切换话题. A word
# caught here that meant something else only makes the card wait for the owner. ``(?<![A-Za-z])``, not ``\b``: a CJK
# character is a word character, so "要push到" has no word boundary before "push".
UNATTENDED_WORDS = ("批量换配置", "合入主干", "合进主干", "合并到主干", "合到主干", "推到远端", "推送到远端")
_ASCII = r"(?<![A-Za-z]){}(?![A-Za-z])"
UNATTENDED_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"(?:合入|合进|合并|合到|并入|提交|推送|推到|推上|" + _ASCII.format("merge") + r")[^，。,;；\n]{0,8}?"
    r"(?:主干|主分支|" + _ASCII.format("(?:main|master|trunk)") + ")",
    r"(?:推送|推到|推上|推至|" + _ASCII.format("push") + r")[^，。,;；\n]{0,8}?"
    r"(?:远端|远程|上游|" + _ASCII.format("(?:origin|remote|upstream)") + ")",
    _ASCII.format(r"git\s+push"),
    r"批量[^，。,;；\n]{0,6}?(?:配置|" + _ASCII.format("config") + ")",
    _ASCII.format(r"covey\s+device"),
    _ASCII.format("ssh"),
    r"另一台|别的机器|其他机器|其它机器|别的设备|其他设备|其它设备|远端机器|远程机器|远程执行",
    _ASCII.format("topics_switch"),
))


def unattended_gate_hits(question: Mapping) -> list[str]:
    """Words or patterns in ``question`` that unattended night auto-advance must never pick automatically."""
    found: list[str] = []
    for text in project_gates.texts([dict(question)]):
        found.extend(word for word in UNATTENDED_WORDS if word in text)
        found.extend(match.group(0) for pattern in UNATTENDED_PATTERNS for match in pattern.finditer(text))
    return list(dict.fromkeys(found))


def mode(settings, now) -> str:
    """The 托管模式 at ``now``: ``autonomy_mode``, or for a file from before it ``night_auto_advance`` (minutes on: NIGHT); 忙碌托管
    whose ``busy_until`` is past is the mode it returns to, already before the watcher writes it back (``expired``)."""
    stored = settings.autonomy_mode or (NIGHT if settings.night_auto_advance else MANUAL)
    if stored == BUSY and not now < settings.busy_until:
        return settings.busy_return_mode
    return stored


def on(settings, now) -> bool:
    """Whether a card asked at ``now`` may be told it can go on by itself (any mode but 严格手动): a topic's turn then has
    core/checkpoint.py NIGHT_AUTO_RULE (app/turns/runs.py)."""
    return mode(settings, now) != MANUAL


def night_on(settings, now) -> bool:
    """Whether 夜间托管's part is on at ``now``: its own mode, or 忙碌托管 that returns to it (a night card stamped before stays)."""
    current = mode(settings, now)
    return current == NIGHT or (current == BUSY and settings.busy_return_mode == NIGHT)


def night_minutes(settings) -> int:
    """夜间托管's wait in minutes (``night_auto_advance``, NIGHT_WAIT_DEFAULT when it says none)."""
    return settings.night_auto_advance or NIGHT_WAIT_DEFAULT


def busy_minutes(settings) -> int:
    """忙碌托管's wait in minutes (``busy_wait_minutes``, BUSY_WAIT_DEFAULT never set)."""
    return settings.busy_wait_minutes or BUSY_WAIT_DEFAULT


def cap(settings) -> int:
    """How many cards of one topic may go on by themselves in one window (``max_per_topic``, MAX_PER_TOPIC_DEFAULT never set)."""
    return settings.max_per_topic or MAX_PER_TOPIC_DEFAULT


@dataclasses.dataclass(frozen=True)
class Window:
    """Where a card saved now may go on: its mode, the window's start and end (epoch seconds) and the wait (seconds)."""
    mode: str
    start: float
    end: float
    wait: int


def window(settings, now) -> Window | None:
    """The window a card saved at ``now`` may go on in: 忙碌托管's while it is on (the quiet hours too), else the quiet hours
    ``now`` is in while 夜间托管 is; None for none (严格手动, a day under 夜间托管, 夜间免打扰 off)."""
    current = mode(settings, now)
    if current == BUSY:
        return Window(BUSY, settings.busy_since or now, settings.busy_until, busy_minutes(settings) * 60)
    found = quiet_hours.bounds(now, settings=settings) if current == NIGHT else None
    return Window(NIGHT, found[0], found[1], night_minutes(settings) * 60) if found else None


def end_of_day(now) -> float:
    """Midnight after ``now`` (Asia/Shanghai, quiet_hours.ZONE): when 忙碌托管 「至今日结束」 is over."""
    local = datetime.datetime.fromtimestamp(now, quiet_hours.ZONE)
    return (local.replace(hour=0, minute=0, second=0, microsecond=0) + datetime.timedelta(days=1)).timestamp()


def switch(settings, option, now) -> dict | None:
    """The settings fields the page's mode row's ``option`` sets at ``now`` ({} for none, None for an option not offered):
    严格手动 and 夜间托管 end 忙碌托管; 夜间托管 keeps its minutes (NIGHT_WAIT_DEFAULT when none); 严格手动 writes
    ``night_auto_advance`` 0, so an older release reading the file never goes on either. A busy choice (BUSY_SPANS) turns 忙碌托管
    on from now, or moves its end while it is on (its start and the mode it returns to stay)."""
    current = mode(settings, now)
    if option == MANUAL:
        changes = {"autonomy_mode": MANUAL, "night_auto_advance": 0, "busy_until": 0.0, "busy_since": 0.0}
    elif option == NIGHT:
        changes = {"autonomy_mode": NIGHT, "night_auto_advance": night_minutes(settings), "busy_until": 0.0, "busy_since": 0.0}
    elif option == BUSY:  # The row's current value while 忙碌托管 is on: picking it again changes nothing.
        return {} if current == BUSY else None
    elif option in BUSY_SPANS:  # Written whole: the mode it returns to is said even when it is the default.
        until = end_of_day(now) if BUSY_SPANS[option] is None else now + BUSY_SPANS[option]
        if current == BUSY:
            return {"busy_until": until}
        return {"autonomy_mode": BUSY, "busy_until": until, "busy_since": now, "busy_return_mode": current}
    else:
        return None
    return {key: value for key, value in changes.items() if getattr(settings, key) != value}


def night_switch(settings, minutes, now) -> dict:
    """The settings fields 夜间自动推进's own row (its minutes, 0 off) sets at ``now``: 夜间托管 on with them, or off. Under
    忙碌托管 only what it returns to changes (the row says nothing of it); else the mode follows the row."""
    if mode(settings, now) == BUSY:
        return {"night_auto_advance": minutes, "busy_return_mode": NIGHT if minutes else MANUAL}
    return {"night_auto_advance": minutes, "autonomy_mode": NIGHT if minutes else MANUAL}


def expired(settings, now) -> dict:
    """The fields that end 忙碌托管 once its ``busy_until`` is past at ``now``: back to the mode it was turned on from; {} while
    it is on or another mode is (the watcher writes these, core/butler_settings.py ``revise``)."""
    if settings.autonomy_mode != BUSY or now < settings.busy_until:
        return {}
    return {"autonomy_mode": settings.busy_return_mode, "busy_until": 0.0, "busy_since": 0.0}


def recommended(question) -> list:
    """The indexes of ``question``'s options marked 推荐 that an answer picks: exactly one for a single choice, one or more
    for a multiple choice; [] when there is none to pick (no options, none marked, several marked on a single choice)."""
    options = question.get("options") if isinstance(question, Mapping) else None
    if not isinstance(options, (list, tuple)):
        return []
    marked = [index for index, option in enumerate(options) if look.is_recommended(option)]
    several = question.get("multiple") is True or question.get("multiSelect") is True
    return marked if marked and (several or len(marked) == 1) else []


def _question_refusal(question) -> str:
    if not isinstance(question, Mapping) or question.get(FLAG) is not True:
        return "提问时没写明允许自动推进"
    if question.get("isSecret"):
        return "要密钥"
    if question.get("multiple") is True or question.get("multiSelect") is True:
        return "多选题要用户本人选"
    if ask_kinds.question_kind(question) != ask_kinds.OTHER:
        return "要用户本人定"
    if ask_kinds.declared(question) != ask_kinds.OTHER:
        # Only one the asking turn itself said is none of the five goes on: left to its words, a way of saying a deploy or
        # a delete the word list does not know (热升, 切正式版, 收掉 worktree before they were added) picked for the owner.
        return '提问时没写明 "kind":"other"'
    options = question.get("options") if isinstance(question.get("options"), (list, tuple)) else ()
    if ask_kinds.is_high_risk(question) or any(isinstance(o, Mapping) and "grants_approval" in o for o in options):
        return "是授权题"
    if project_gates.hits([dict(question)]) or unattended_gate_hits(question):
        return "涉及需用户本人确认的操作"
    if not recommended(question):
        return "没有唯一的推荐项"
    return ""


def refusal(record) -> str:
    """Why the question card ``record`` may not go on by itself ('' when it may): each of its questions marked ``night_auto``
    by the asking turn and safe to pick for (this module's docstring)."""
    if not isinstance(record, Mapping):
        return "没有题目"
    if record.get(HELD) is True:
        return "用户已暂停本题自动推进"
    if record.get(OVERRIDE_OF):
        return "改选重发的问题卡不自动推进"
    questions = record.get("questions")
    if not isinstance(questions, (list, tuple)) or not questions:
        return "没有题目"
    return next((why for why in map(_question_refusal, questions) if why), "")


def picks(record) -> dict:
    """The form fields of ``record``'s recommended options, as a click on them sends (app/answers.py form_answers): one
    option's index per question, a list of them for a multiple choice. Only for a card ``refusal`` allows."""
    fields = {}
    for index, question in enumerate(record["questions"]):
        marked = [str(i) for i in recommended(question)]
        several = question.get("multiple") is True or question.get("multiSelect") is True
        fields[f"option_{index}"] = marked if several else marked[0]
    return fields


def stamp(record, settings, now, window_count: int = 0) -> dict:
    """{RECORD: {at, wait, until, mode}} for a question card saved at ``now`` that may go on (``refusal``) in the window ``now`` is
    in (``window``; ``settings``: the butler's, already read), with its wait over before it ends and its topic gone on fewer
    than ``cap`` times in it (``window_count``, ``topic_window_count``); {} else."""
    found = window(settings, now)
    if found is None or window_count >= cap(settings) or refusal(record) or now + found.wait >= found.end:
        return {}
    return {RECORD: {"at": now + found.wait, "wait": found.wait, "until": found.end, "mode": found.mode}}


def stamped_mode(found) -> str:
    """The mode a plan (``plan``) was stamped in: NIGHT for one from before the modes, which has none."""
    return BUSY if isinstance(found, Mapping) and found.get("mode") == BUSY else NIGHT


def span(found, settings, now) -> tuple[float, float] | None:
    """(start, end) of the window the plan ``found`` goes on in, as ``cap`` counts it at ``now``: this 忙碌托管's, or the quiet
    hours ``now`` is in; None when out of them."""
    if stamped_mode(found) == BUSY:
        return settings.busy_since or found["at"] - found["wait"], max(settings.busy_until, found["until"])
    return quiet_hours.bounds(now, settings=settings)


def topic_window_count(records: Iterable[Mapping], topic_id: str, win_start: float, win_end: float) -> int:
    """How many times ``topic_id`` was already auto-answered inside quiet window ``[win_start, win_end)``."""
    if not topic_id:
        return 0
    count = 0
    for row in records:
        if not isinstance(row, Mapping) or row.get("topic_id") != topic_id or not auto_answered(row):
            continue
        at = epoch_seconds(row.get("answered_at"))
        if at is not None and win_start <= at < win_end:
            count += 1
            continue
        found = plan(row)
        if found is not None and (win_start <= found["at"] < win_end or abs(found["until"] - win_end) < 60.0):
            count += 1
    return count


def control(record) -> dict:
    """The post-auto-advance control metadata ({stopped_at?, overridden_at?, override_token?}) on ``record``."""
    found = record.get(CONTROL) if isinstance(record, Mapping) else None
    return dict(found) if isinstance(found, Mapping) else {}


# Prefix added to the model prompt when the owner overrides an earlier pick (``override_notice``); the first is what this release
# writes, the rest what an earlier one wrote in a topic's history, still read past (app/web/web_said.py).
OVERRIDE_NOTICES = ("原自动推进的推荐项已撤回，请先核查上一步未完成或已落盘的改动，再按以下用户亲自选择的方案继续：",
                    "原夜间自动推进的推荐项已撤回，请先核查上一步未完成或已落盘的改动，再按以下用户亲自选择的方案继续：")


def override_notice() -> str:
    """Prefix added to the model prompt when the owner overrides an earlier auto-advance pick."""
    return OVERRIDE_NOTICES[0]


def plan(record) -> dict | None:
    """``record``'s {at, wait, until} while it may go on; None for none (never stamped, dropped, or written by hand wrong)."""
    found = record.get(RECORD) if isinstance(record, Mapping) else None
    if not isinstance(found, Mapping) or not all(isinstance(found.get(k), (int, float)) for k in ("at", "wait", "until")):
        return None
    return dict(found)


def dropped(record) -> dict:
    """``record`` without its stamp: the card no longer goes on by itself."""
    return {key: value for key, value in record.items() if key != RECORD}


def on_show(record, now) -> dict:
    """``record`` as it is shown at ``now``: a stamped card shown more than SLACK after it would have had its whole wait gets
    it from now (its ``at`` moved), or loses its stamp when that runs past its quiet hours; else ``record`` itself."""
    found = plan(record)
    if found is None or record.get("status", "pending") != "pending":
        return record
    at = now + found["wait"]
    if at <= found["at"] + SLACK:
        return record
    return {**record, RECORD: {**found, "at": at}} if at < found["until"] else dropped(record)


def verdict(record, settings, now) -> str:
    """What the watcher does with the stamped pending ``record`` at ``now`` (``settings``: the butler's): DUE, it goes on now; WAIT,
    not yet (its wait is not over, or the owner does not see it yet: held for a project's lead, its card not sent); else why it
    no longer may, and its stamp is dropped: the mode it was stamped in is off or over (a night card stays under 忙碌托管 that
    returns to 夜间托管, ``night_on``), or its window is. "The owner sees it" is the 等你 test every reader takes
    (core/waiting.py ``asks_owner``: the web page shows it too)."""
    found = plan(record)
    if found is None or record.get("status", "pending") != "pending":
        return "没有待推进的安排"
    if stamped_mode(found) == BUSY:
        if mode(settings, now) != BUSY:
            return "忙碌托管已结束"
        if now >= found["until"]:
            return "忙碌托管时段已过"
    elif not night_on(settings, now):
        return "夜间托管已关闭"
    elif now >= found["until"] or not quiet_hours.quiet(now, settings=settings):
        return "夜间免打扰时段已过"
    why = refusal(record)
    if why:
        return why
    if not waiting.classify_question(record).asks_owner:
        return WAIT
    return DUE if now >= found["at"] else WAIT


def clock(at) -> str:
    """"03:20": the time ``at`` (epoch seconds) in the quiet hours' zone."""
    return datetime.datetime.fromtimestamp(at, quiet_hours.ZONE).strftime("%H:%M")


def wait_words(wait) -> str:
    """"10 分钟": a wait in seconds as the owner set it (whole minutes)."""
    return f"{max(1, round(int(wait) / 60))} 分钟"


HELD_HINT = "已暂停本题自动推进，会一直等你回复"


def hint(record) -> str:
    """The open card's grey line while it may go on (or after the owner paused it); '' for none. Under 忙碌托管 it says the
    mode and when it is over too: the card is not repainted as the time goes by, so both are clock times."""
    if not isinstance(record, Mapping) or record.get("status", "pending") != "pending":
        return ""
    if record.get(HELD) is True:
        return HELD_HINT
    found = plan(record)
    if found is None:
        return ""
    if stamped_mode(found) == BUSY:
        return f"忙碌托管中（到 {clock(found['until'])}）：{clock(found['at'])} 前没人回，就按推荐项继续"
    return f"夜间自动推进：{clock(found['at'])} 前没人回，就按推荐项继续"


SETTLED = "夜间已自动推进"  # A card it answered at night, in its title and the line under the question (cards/question_cards.py).
SETTLED_OF = {NIGHT: SETTLED, BUSY: "忙碌托管已自动推进"}


def words(record) -> str:
    """What the card ``record`` that went on by itself calls it (WORDS, by the mode it was stamped in)."""
    return WORDS[stamped_mode(plan(record))]


def settled(record) -> str:
    """SETTLED_OF of the mode ``record`` was stamped in: the card's title and the line under its question."""
    return SETTLED_OF[stamped_mode(plan(record))]


def settled_title_phrase(record) -> str:
    """Short title suffix on a card answered by auto-advance (reflecting stop / override when acted on)."""
    state = control(record)
    if state.get("overridden_at"):
        return f"原{words(record)}已撤回，已发新卡改选"
    if state.get("stopped_at"):
        return f"已停掉{words(record)}"
    return settled(record)


def settled_words(record) -> str:
    """What a card it answered says to the owner of how."""
    state = control(record)
    if state.get("overridden_at"):
        return f"原{words(record)}的推荐项已撤回，请在新发的问题卡上重新选择"
    if state.get("stopped_at"):
        return f"已停掉这次{words(record)}的续跑；如需继续，直接在话题里说明"
    found = plan(record)
    when = "忙碌托管期间" if stamped_mode(found) == BUSY else "夜里"
    waited = f"{when} {wait_words(found['wait'])}没人回" if found else f"{when}没人回"
    return waited + "，已按推荐项自动推进：不算你同意，也不写进长期决定"


def note(record) -> str:
    """The 补充说明 the Bridge's answer carries (NOTE): what the topic's next turn and the owner read of who answered."""
    found = plan(record)
    return NOTE.format(words=words(record), wait=" " + wait_words(found["wait"]) if found else "")


def auto_answered(record) -> bool:
    """Whether ``record`` was answered by 夜间自动推进 (either mode)."""
    return isinstance(record, Mapping) and record.get("response_kind") == KIND
