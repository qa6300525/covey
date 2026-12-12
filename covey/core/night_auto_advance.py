"""夜间自动推进 and 托管 (docs/usage.md 夜间自动推进): a topic's question card nobody answers goes on with its recommended options
once the owner's wait is over, inside a window 托管 opens (core/butler_settings.py ``Autonomy``, main-thread.json ``autonomy_v2``):

- 托管时段 (``schedules``): weekly spans, apart from 夜间免打扰 (core/quiet_hours.py keeps only the notices it holds back). Several
  may overlap: the time is their union, the rest the safest of those that hold now (the lowest level, the longest wait, the
  smallest cap: ``schedule_window``). A schedule only ever lowers the default level.
- 临时专注窗 (``temp_window``, 忙碌托管 on the older rows): on until its end, above the schedules while it is (``window``); it may
  name its own level, 信任 too once the owner confirmed it.
- 全部暂停 (``paused_until``) and 范围 (``scope_mode``) close every window. 只托勾选 lists no project or topic yet (picking them
  comes with the per-project and per-topic settings), so under it nothing goes on; 全量托管 takes every ordinary topic.
- 三档程度 (LEVELS, ``levels``): the wait, the cap a topic has in one window (``max_per_topic``; over a window longer than ROLLING,
  of its last ROLLING seconds) and what else than a single question may go on (``allow_multi_q``, ``allow_blocked``); 信任 stops
  a topic's cards ``max_hours`` after the first that went on since the owner last answered one (``limit``).

A file without ``autonomy_v2`` is read from the 托管模式 fields it has (``migrated``: 严格手动 MANUAL, 夜间托管 NIGHT in its 夜间免打扰
hours, 忙碌托管 BUSY a temporary window), and its rows keep working on those fields (``switch``, ``night_switch``) until the block
is written; once it is, a change of those rows is made on the block (``from_v1``) and the fields are written from it (``legacy``),
so an older Bridge reading the file never goes on more than this one.

An allow list, never a guess from the words: only a card whose every question the asking turn marked ``night_auto`` true
(core/checkpoint.py NIGHT_AUTO_RULE, given to a topic's turn while 托管 is on: ``on``) goes on, and only when each is safe to
pick for at the window's level (``refusal``): a single choice whose options mark exactly one 推荐 (``recommended`` true, or the
label's “（推荐）”; a multiple choice is the owner's to pick), never one of the five kinds the owner is always asked, by its words
or its kind, nor owner_asked; a blocked one only where the level allows it, an ``other`` one declared so; no word of what is
never done unattended (UNATTENDED_WORDS: 合入主干, 推远端, 批量换配置, a command on another device), no approval (``deploy``,
``approval``, an option's ``grants_approval``) and no secret, whatever the level. A card's extra question
(app/questions/question_dedup.py) is left unanswered.

- ``stamp``: when the record is saved (app/questions/native_questions.py register) in a window (``window``), a card that may go on
  (``admission``) gets ``auto_advance`` {at, wait, until, mode, level, label, multi, blocked}: it goes on at ``at`` (saved + wait).
- The Bridge's watcher (app/panels/night_auto_advance.py) looks again every half minute (``verdict``): a card whose window closed
  (paused, out of 范围, its time over) loses its stamp; one whose window goes on otherwise than it was stamped (another level,
  wait or kind of window: MOVED) is stamped again with its whole wait from then, or loses its stamp when the new level does not
  allow it; with ``retroactive_stamp`` on, a card already waiting when a window opens is stamped with its whole wait from then.
- ``on_show``: a card first shown well after it was saved (handed on by a project's lead, sent again) gets its whole wait from then.
- The answer is the Bridge's (app/answers.py: party ``bridge``, channel ``auto``, response_kind KIND, its 补充说明 NOTE): never the
  owner's word, never noted as his decision, never an approval (core/device_access.py, app/project/project_approvals.py take his
  own answer only).

Standard library and core modules only."""
from __future__ import annotations

import dataclasses
import datetime
import re
from collections.abc import Iterable, Mapping

from covey.core import ask_kinds, butler_settings, look, project_gates, quiet_hours, turn_source, waiting
from covey.core.butler_settings import (ALL_EXCEPT, ALLOWLIST, DAY_END, LEVEL_NAMES, LEVELS, UNTIL_RESUMED, Autonomy, Schedule,
                                        TempWindow)
from covey.core.state import epoch_seconds
from covey.core.statuses import RUNNING, TERMINAL

FLAG = "night_auto"  # A question's: the asking turn allows it to go on unanswered at night.
# A question record's while it may go on: {at, wait, until, mode, level, label, multi, blocked} (``planned``); a stamp from before
# the levels has {at, wait, until} and maybe ``mode``, and reads as 标准 with neither switch.
RECORD = "auto_advance"
FAILED = "auto_advance_failed"  # A question record's: the Bridge's answer failed MAX_TRIES times; it is never stamped again.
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
NIGHT_WAIT_DEFAULT = 10  # Minutes, 夜间托管 turned on from the mode row while ``night_auto_advance`` says none.
BUSY_WAIT_DEFAULT = 10  # Minutes, ``busy_wait_minutes`` never set.
MAX_PER_TOPIC_DEFAULT = 2  # ``max_per_topic`` never set.
# The mode row's busy choices (``switch``): how long 忙碌托管 stays on from the click; None to the end of the day (Asia/Shanghai).
BUSY_SPANS = {"busy_2h": 2 * 3600, "busy_4h": 4 * 3600, "busy_today": None}
# The mode row's 「+1 小时」 while 忙碌托管 is on (``switch``): its end moves on by EXTEND_SECONDS, never past EXTEND_MOST from the
# click. Clicked once it is over, nothing changes and the page is told so (EXTEND_OVER): it is turned on again by a span, not by
# a button that was drawn while it was on.
BUSY_EXTEND = "busy_extend_1h"
EXTEND_SECONDS = 3600
EXTEND_MOST = 12 * 3600
EXTEND_OVER = "忙碌托管已经到点结束了，这次没有延长；要接着托管，请重新选一个忙碌时长"
EXTEND_CAPPED = "忙碌托管最多开到现在起 12 小时，已经到头了，这次没有延长"
SLACK = 60  # A card shown within this of when it was saved keeps its time (the card already says it).
# ``verdict``'s words for a card that goes on now, one that waits and one whose window goes on otherwise than it was stamped
# (stamped again, ``holding``); anything else is why not.
DUE, WAIT, MOVED = "due", "wait", "moved"
NOTE = ("（{words}：用户{wait}没回，Bridge 按推荐项替用户选的。不是用户本人的回答，不算同意或授权，也不写进长期决定；"
        "后面碰到要用户定的事照常问。）")
# How the note starts, whatever the window was called (``words``): app/web/web_said.py reads past it.
NOTE_START = re.compile(r"（[^（）：:\n]{1,120}自动推进：用户")

# 托管 v2 (core/butler_settings.py Autonomy).
LEGACY_ID, LEGACY_LABEL = "legacy_night", "夜间"  # 夜间托管 of an older file: a schedule every day in its 夜间免打扰 hours.
FALLBACK_NIGHT = ("21:30", "09:30")  # Its hours when 夜间免打扰 is off: what 夜间免打扰 follows by default (早晚汇总).
BUSY_LABEL = "忙碌托管"  # A temporary window's name when the owner gave none (the 托管模式 row's 忙碌托管).
ROLLING = 12 * 3600  # A window longer than this counts a topic's cards over its last ROLLING seconds (``count_span``).
HORIZON_DAYS = 8  # How far either side of now the schedules' spans are joined (a whole-week schedule has no end to find).
TEMP_SPANS = {"2h": 2 * 3600, "4h": 4 * 3600, "today": None}  # 临时专注窗's quick spans (None: to the end of the day).
TEMP_MINUTES = (15, 12 * 60)  # Its own span, in minutes.
TEMP_MOST = 24 * 3600  # The furthest from when it is written a window the pages open ends: 「到今天结束」 just after midnight.
PAUSE_SPANS = ("until_resumed", "1h", "tomorrow")  # 全部暂停: until resumed, an hour, or the next MORNING.
MORNING = 9 * 60
SCHEDULE_FULL = f"周期时段最多 {butler_settings.SCHEDULES_MAX} 条，先删掉一条再加"
TRUST_CONFIRM = "信任档会连续替你推进多张卡，要再确认一次（confirm）才开"
TRUST_DEFAULT = "信任档不能设成默认程度：请开一个信任档的临时窗"
TEMP_OVER = "临时窗已经到点结束了，这次没有延长；要接着托管，请重新开一个临时窗"
TEMP_CAPPED = "临时窗最多开到现在起 12 小时，已经到头了，这次没有延长"
ALLOWLIST_EMPTY = "范围是「只托勾选」，还没有勾选的专项或话题，暂时不会自动推进"
# The page's 托管 v2 operations (``edit``; web/shared/api.interface.ts AUTONOMY_OPS is the same list).
OPS = ("pause", "resume", "temp_start", "temp_extend", "temp_end", "temp_level", "default_level", "level_rule", "scope",
       "schedule_save", "schedule_remove")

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
    """The 托管模式 the older rows read at ``now`` (compat: the 托管与等待 page before contract 101, until it is gone):
    ``autonomy_mode``, or for a file from before it ``night_auto_advance`` (minutes on: NIGHT); 忙碌托管 whose ``busy_until`` is
    past is the mode it returns to, already before the watcher writes it back (``expired``). Once ``autonomy_v2`` is written
    these fields are written from it (``legacy``)."""
    stored = settings.autonomy_mode or (NIGHT if settings.night_auto_advance else MANUAL)
    if stored == BUSY and not now < settings.busy_until:
        return settings.busy_return_mode
    return stored


def night_on(settings, now) -> bool:
    """Whether 夜间托管's part is on at ``now`` as the 托管模式 fields say: its own mode, or 忙碌托管 that returns to it."""
    current = mode(settings, now)
    return current == NIGHT or (current == BUSY and settings.busy_return_mode == NIGHT)


def night_minutes(settings) -> int:
    """夜间托管's wait in minutes (``night_auto_advance``, NIGHT_WAIT_DEFAULT when it says none)."""
    return settings.night_auto_advance or NIGHT_WAIT_DEFAULT


def busy_minutes(settings) -> int:
    """忙碌托管's wait in minutes (``busy_wait_minutes``, BUSY_WAIT_DEFAULT never set)."""
    return settings.busy_wait_minutes or BUSY_WAIT_DEFAULT


def cap(settings) -> int:
    """How many cards of one topic may go on by themselves in one window as the 托管模式 fields say (``max_per_topic``,
    MAX_PER_TOPIC_DEFAULT never set)."""
    return settings.max_per_topic or MAX_PER_TOPIC_DEFAULT


# -- 托管 v2: what holds, its windows and levels ---------------------------------------------------------------------------------

def autonomy_of(settings) -> Autonomy:
    """托管 as it holds: the file's ``autonomy_v2``, or for a file without it what its 托管模式 fields say (``migrated``)."""
    return settings.autonomy_v2 if settings.autonomy_v2 is not None else migrated(settings)


def clock_of(minute) -> str:
    """"22:00" of minutes after midnight."""
    return f"{minute // 60:02d}:{minute % 60:02d}"


def legacy_schedule(settings, enabled) -> Schedule:
    """夜间托管 of an older file as a 托管时段: every day in its 夜间免打扰 hours as they are now (FALLBACK_NIGHT while those are
    off), on as ``enabled`` says."""
    hours = quiet_hours.window(settings=settings)
    start, end = (clock_of(hours[0]), clock_of(hours[1])) if hours else FALLBACK_NIGHT
    return Schedule(LEGACY_ID, LEGACY_LABEL, enabled, (1, 2, 3, 4, 5, 6, 7), start, end)


def migrated(settings) -> Autonomy:
    """``autonomy_v2`` of a file that has none, from its 托管模式 fields, nothing lost: 严格手动 (or nothing set) is a new file's
    (只托勾选, every schedule off); 夜间托管 is 全量托管 with a schedule every day in its 夜间免打扰 hours (off while those are off,
    as it never went on then); 忙碌托管 a temporary window with its wait, the schedule on as the mode it returns to says. 标准, the
    default level, waits ``night_auto_advance`` minutes and takes ``max_per_topic``. Read again at each read until the block is
    written, so until then 夜间托管 follows the 夜间免打扰 hours as it always did."""
    stored = settings.autonomy_mode or (NIGHT if settings.night_auto_advance else MANUAL)
    night = stored == NIGHT or (stored == BUSY and settings.busy_return_mode == NIGHT)
    base = Autonomy()
    standard = dataclasses.replace(base.levels.standard, wait_minutes=night_minutes(settings), max_per_topic=cap(settings))
    temp = (TempWindow(settings.busy_since, settings.busy_until, BUSY_LABEL, None, busy_minutes(settings))
            if stored == BUSY and settings.busy_until else None)
    legacy = (() if stored == MANUAL
              else (legacy_schedule(settings, night and quiet_hours.window(settings=settings) is not None),))
    return dataclasses.replace(base, scope_mode=ALLOWLIST if stored == MANUAL else ALL_EXCEPT, schedules=legacy + base.schedules,
                               temp_window=temp, levels=dataclasses.replace(base.levels, standard=standard))


def paused(autonomy, now) -> bool:
    """Whether 全部暂停 holds at ``now``."""
    return autonomy.paused_until == UNTIL_RESUMED or now < autonomy.paused_until


def closed(autonomy, now) -> str:
    """Why no window opens at ``now`` whatever the times say: 全部暂停, or a 范围 that takes no topic; '' when one may."""
    if paused(autonomy, now):
        return "托管已全部暂停"
    if autonomy.scope_mode != ALL_EXCEPT:
        return ALLOWLIST_EMPTY  # 只托勾选: the projects and topics it takes are picked with the per-project settings, none yet.
    return ""


def minute_of(text) -> int:
    """Minutes after midnight of a schedule's 'HH:MM' (DAY_END: 1440)."""
    return 24 * 60 if text == DAY_END else int(text[:2]) * 60 + int(text[3:])


def occurrences(schedule, now, days=HORIZON_DAYS) -> list:
    """(start, end) epoch seconds of each time ``schedule`` runs that starts on a day within ``days`` either side of ``now``'s
    (Asia/Shanghai): from its start on each of its days to its end that day, or the next day's when the end is not after it."""
    first = minute_of(schedule.start)
    length = ((minute_of(schedule.end) - first) % (24 * 60) or 24 * 60) * 60
    today = datetime.datetime.fromtimestamp(now, quiet_hours.ZONE).date()
    found = []
    for offset in range(-days, days + 1):
        day = today + datetime.timedelta(days=offset)
        if day.isoweekday() in schedule.days:
            begin = datetime.datetime.combine(day, datetime.time(), quiet_hours.ZONE).timestamp() + first * 60
            found.append((begin, begin + length))
    return found


def merged_spans(schedules, now) -> list:
    """(start, end) of the enabled ``schedules``' times starting within HORIZON_DAYS either side of ``now``, in order, joined
    where they touch or overlap."""
    merged: list = []
    for start, end in sorted(span for each in schedules if each.enabled for span in occurrences(each, now)):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


@dataclasses.dataclass(frozen=True)
class Window:
    """Where a card goes on: the kind (``mode``: NIGHT a 托管时段, BUSY the temporary window, the stamp's as the page and an
    older Bridge read it), start and end (epoch seconds), wait (seconds), level, cap, name (``label``: the schedules that hold,
    or the window's), whether a card of several questions (``multi``) and a blocked one may go on, and 信任's hours."""
    mode: str
    start: float
    end: float
    wait: int
    level: str
    cap: int
    label: str
    multi: bool
    blocked: bool
    max_hours: int


def lower(*levels) -> str:
    """The safest of ``levels`` (LEVELS' order)."""
    return min(levels, key=LEVELS.index)


def temp_window(autonomy, now) -> Window | None:
    """The temporary window while it is on at ``now``, at its level (the default one when it names none)."""
    temp = autonomy.temp_window
    if temp is None or not temp.since <= now < temp.until:
        return None
    level = temp.level or autonomy.default_level
    rule = autonomy.levels.of(level)
    return Window(BUSY, temp.since or now, temp.until, (temp.wait_minutes or rule.wait_minutes) * 60, level, rule.max_per_topic,
                  temp.label, rule.allow_multi_q, rule.allow_blocked, rule.max_hours)


def schedule_window(autonomy, now) -> Window | None:
    """The 托管时段 ``now`` is in, from the start to the end of its stretch (``merged_spans``), with the safest of the schedules
    that hold now: each at its own level never above the default one, then the lowest of them, the longest wait and the
    smallest cap. None outside every one."""
    holding_now = [each for each in autonomy.schedules
                   if each.enabled and any(start <= now < end for start, end in occurrences(each, now, days=1))]
    if not holding_now:
        return None
    parts = []
    for each in holding_now:
        level = lower(each.level or autonomy.default_level, autonomy.default_level)
        rule = autonomy.levels.of(level)
        parts.append((level, (each.wait_minutes or rule.wait_minutes) * 60, rule.max_per_topic))
    level = lower(*(part[0] for part in parts))
    rule = autonomy.levels.of(level)
    start, end = next(span for span in merged_spans(autonomy.schedules, now) if span[0] <= now < span[1])
    return Window(NIGHT, start, end, max(part[1] for part in parts), level, min(part[2] for part in parts),
                  "、".join(each.label for each in holding_now), rule.allow_multi_q, rule.allow_blocked, rule.max_hours)


def windows(settings, now) -> tuple:
    """(the temporary window, the 托管时段) open at ``now``, each None when it is not; both None while ``closed``."""
    autonomy = autonomy_of(settings)
    if closed(autonomy, now):
        return None, None
    return temp_window(autonomy, now), schedule_window(autonomy, now)


def window(settings, now) -> Window | None:
    """The window a card saved at ``now`` goes on in: the temporary window while it is on, else the 托管时段 ``now`` is in;
    None for none."""
    temp, schedule = windows(settings, now)
    return temp or schedule


def holding(found, settings, now) -> Window | None:
    """The window the plan ``found`` goes on in at ``now``: the kind it was stamped in while that is open (a night card stays one
    under a temporary window), else the other (a temporary window over inside a 托管时段: its cards go on in that); None when
    neither is."""
    temp, schedule = windows(settings, now)
    return (temp or schedule) if stamped_mode(found) == BUSY else (schedule or temp)


def on(settings, now) -> bool:
    """Whether a topic's turn is told how a question may say it can go on by itself (core/checkpoint.py NIGHT_AUTO_RULE,
    app/turns/runs.py): the 范围 takes topics, and a schedule is on or the temporary window has not ended. 全部暂停 leaves it:
    a card marked meanwhile goes on once 托管 is resumed."""
    autonomy = autonomy_of(settings)
    temp = autonomy.temp_window
    return autonomy.scope_mode == ALL_EXCEPT and (any(each.enabled for each in autonomy.schedules)
                                                  or (temp is not None and now < temp.until))


def covered(schedules, hours, now) -> bool:
    """Whether the enabled ``schedules`` hold through each night of ``hours`` ((start, end) minutes after midnight) in the week
    around ``now``."""
    merged, length = merged_spans(schedules, now), ((hours[1] - hours[0]) % (24 * 60) or 24 * 60) * 60
    today = datetime.datetime.fromtimestamp(now, quiet_hours.ZONE).date()
    starts = (datetime.datetime.combine(today + datetime.timedelta(days=offset), datetime.time(), quiet_hours.ZONE).timestamp()
              + hours[0] * 60 for offset in range(-1, 7))
    return all(any(start <= begin and begin + length <= end for start, end in merged) for begin in starts)


def night_covered(settings, autonomy, now) -> bool:
    """Whether an older Bridge's 夜间托管 may be written beside ``autonomy``: it goes on in every 夜间免打扰 night, so the enabled
    schedules must hold through each of the week around ``now`` (``covered``). Never while those hours are off: it does not go
    on then, and once they are on again (早晚汇总 set again, or the file read back by it without the block) it would go on every
    night the block does not."""
    hours = quiet_hours.window(settings=settings)
    return hours is not None and covered(autonomy.schedules, hours, now)


def legacy(settings, now) -> dict:
    """The 托管模式 fields written beside ``settings.autonomy_v2`` at ``now`` ({} for a file without it), so an older Bridge
    reading the file never opens a window this one does not, waits less or goes on more times in one: 严格手动 while paused or
    under 只托勾选 (it knows no picked topic); 夜间托管 only while the schedules on hold through every 夜间免打扰 night
    (``night_covered``), with their longest wait; 忙碌托管 while the temporary window is on, back to that; the smallest cap of
    the levels that may hold, within what it reads. What each card may be is not said here: an older Bridge lets a card of
    several questions go on as before the levels (docs/configuration.md 夜间自动推进). Written at every write of the block and of the settings
    it reads (``written``; app/web/web_settings.py ``apply``: the 夜间免打扰 hours and 早晚汇总 they follow by default)."""
    autonomy = settings.autonomy_v2
    if autonomy is None:
        return {}
    off = bool(closed(autonomy, now))
    enabled = [each for each in autonomy.schedules if each.enabled]
    night = not off and bool(enabled) and night_covered(settings, autonomy, now)
    temp = None if off else autonomy.temp_window
    busy = temp is not None and now < temp.until
    held = [(each.wait_minutes, autonomy.levels.of(lower(each.level or autonomy.default_level, autonomy.default_level)))
            for each in enabled]
    if busy:
        held.append((temp.wait_minutes, autonomy.levels.of(temp.level or autonomy.default_level)))
    fields = {"night_auto_advance": min(max(wait or rule.wait_minutes for wait, rule in held[:len(enabled)]),
                                        butler_settings.NIGHT_AUTO_MAX) if night else 0,
              "max_per_topic": min(autonomy.levels.of(autonomy.default_level).max_per_topic,
                                   *(rule.max_per_topic for _, rule in held), max(butler_settings.MAX_PER_TOPIC)),
              "autonomy_mode": BUSY if busy else NIGHT if night else MANUAL,
              "busy_until": temp.until if busy else 0.0, "busy_since": temp.since if busy else 0.0}
    if busy:
        fields.update(busy_return_mode=NIGHT if night else MANUAL, busy_wait_minutes=held[-1][0] or held[-1][1].wait_minutes)
    return fields


def written(settings, autonomy, now) -> dict:
    """The settings fields that write ``autonomy`` over ``settings`` at ``now``: the block and the 托管模式 fields from it
    (``legacy``)."""
    return {"autonomy_v2": autonomy, **legacy(dataclasses.replace(settings, autonomy_v2=autonomy), now)}


def end_of_day(now) -> float:
    """Midnight after ``now`` (Asia/Shanghai, quiet_hours.ZONE): when 忙碌托管 「至今日结束」 is over."""
    local = datetime.datetime.fromtimestamp(now, quiet_hours.ZONE)
    return (local.replace(hour=0, minute=0, second=0, microsecond=0) + datetime.timedelta(days=1)).timestamp()


def switch(settings, option, now) -> dict | None:
    """The 托管模式 fields the older mode row's ``option`` sets at ``now`` ({} for none, None for an option not offered):
    严格手动 and 夜间托管 end 忙碌托管; 夜间托管 keeps its minutes (NIGHT_WAIT_DEFAULT when none); 严格手动 writes
    ``night_auto_advance`` 0, so an older release reading the file never goes on either. A busy choice (BUSY_SPANS) turns 忙碌托管
    on from now, or moves its end while it is on (its start and the mode it returns to stay). BUSY_EXTEND moves the end of
    忙碌托管 that is on by EXTEND_SECONDS (``extend``); once it is over it is not offered (None). With ``autonomy_v2`` written
    the rows are made on it instead (``from_v1``)."""
    current = mode(settings, now)
    if option == BUSY_EXTEND:
        return extend(settings, now) if current == BUSY else None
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


def extend(settings, now) -> dict:
    """The end of 忙碌托管 that is on at ``now`` moved on by EXTEND_SECONDS, never past EXTEND_MOST from ``now`` (it may run past
    midnight: 「+1 小时」 at 23:30 of 「到今天结束」 is 00:30); its start and the mode it returns to stay. {} when the end is there
    already."""
    until = min(settings.busy_until + EXTEND_SECONDS, now + EXTEND_MOST)
    return {"busy_until": until} if until > settings.busy_until else {}


def night_switch(settings, minutes, now) -> dict:
    """The 托管模式 fields 夜间自动推进's own row (its minutes, 0 off) sets at ``now``: 夜间托管 on with them, or off. Under
    忙碌托管 only what it returns to changes (the row says nothing of it); else the mode follows the row."""
    if mode(settings, now) == BUSY:
        return {"night_auto_advance": minutes, "busy_return_mode": NIGHT if minutes else MANUAL}
    return {"night_auto_advance": minutes, "autonomy_mode": NIGHT if minutes else MANUAL}


def clamp(value, low, high) -> int:
    return min(max(value, low), high)


# -- compat: the 托管与等待 page before contract 101, until it is gone: its 托管模式 rows on ``autonomy_v2`` --------------------

OLDER_FULL = (f"周期时段已经有 {butler_settings.SCHEDULES_MAX} 条，这一页加不了夜间时段：请到新版托管页删掉一条，或把已有的时段"
              "改到夜里")


def older_view(settings, now):
    """``settings`` with its 托管模式 fields as ``autonomy_v2`` means them at ``now``: what the older page shows. 严格手动 while
    托管 is closed or nothing is on; 忙碌托管 while the temporary window is on, back to 夜间托管 while a schedule is on; else
    夜间托管 while any schedule is on, whatever its hours (the page never says 严格手动 while something may go on); the default
    level's wait and cap. The fields in the file are a floor for an older Bridge (``legacy``), not what holds. ``settings``
    itself without the block."""
    autonomy = settings.autonomy_v2
    if autonomy is None:
        return settings
    off = bool(closed(autonomy, now))
    temp = None if off else temp_window(autonomy, now)
    night = not off and any(each.enabled for each in autonomy.schedules)
    rule = autonomy.levels.of(autonomy.default_level)
    return dataclasses.replace(settings, autonomy_mode=BUSY if temp else NIGHT if night else MANUAL,
                               night_auto_advance=rule.wait_minutes if night else 0, max_per_topic=rule.max_per_topic,
                               busy_until=temp.end if temp else 0.0, busy_since=temp.start if temp else 0.0,
                               busy_return_mode=NIGHT if night else MANUAL,
                               busy_wait_minutes=temp.wait // 60 if temp else settings.busy_wait_minutes)


def nights_on(settings, autonomy, now) -> tuple:
    """``autonomy``'s schedules once the older rows' 夜间托管 holds: as they are when the enabled ones hold through each night of
    the 夜间免打扰 hours (FALLBACK_NIGHT while those are off, ``legacy_schedule``); else 夜间托管 of the older file on, every day
    in those hours, its level and wait as they were (added when there is none). ValueError OLDER_FULL with no room for it."""
    night = legacy_schedule(settings, True)
    if covered(autonomy.schedules, (minute_of(night.start), minute_of(night.end)), now):
        return autonomy.schedules
    if any(each.id == LEGACY_ID for each in autonomy.schedules):
        return tuple(dataclasses.replace(each, enabled=True, days=night.days, start=night.start, end=night.end)
                     if each.id == LEGACY_ID else each for each in autonomy.schedules)
    if len(autonomy.schedules) >= butler_settings.SCHEDULES_MAX:
        raise ValueError(OLDER_FULL)
    return (night, *autonomy.schedules)


def from_v1(before, row, value, now) -> dict | None:
    """What a choice on the older page's 托管模式 rows does once ``autonomy_v2`` is there, made at ``now`` on the block as the
    owner meant it (what ``older_view`` shows), never worked out from the 托管模式 fields (a floor for an older Bridge):
    ``row`` "mode" (``value`` an option of its), "night" (夜间自动推进's minutes, 0 off), "busy_wait" or "cap" (minutes, a
    number). 严格手动 turns every schedule off and ends the temporary window; 夜间托管 holds the nights (``nights_on``) and ends
    it; 夜间自动推进 on holds them and sets the default level's wait, off turns every schedule off. A busy span (BUSY_SPANS)
    opens the window from now, or moves the end of the one on, never at 信任 (which only the new page opens, confirmed); 「+1
    小时」 (BUSY_EXTEND) moves that end by EXTEND_SECONDS, never past EXTEND_MOST from now. 忙碌托管's wait is the open window's
    and the next one's; the cap is the default level's (each within its range). Whatever turns something on is 全量托管 and ends
    全部暂停 (the older page has neither). The fields to write (``written``, and ``busy_wait_minutes`` the next busy span reads);
    {} for none (「+1 小时」 at its cap); None for a choice not offered (「+1 小时」 or 忙碌托管 with no window on, as the page
    shows it). ValueError OLDER_FULL."""
    autonomy = before.autonomy_v2
    stored = None if closed(autonomy, now) or temp_window(autonomy, now) is None else autonomy.temp_window
    level = autonomy.default_level
    rule, ranges = autonomy.levels.of(level), butler_settings.LEVEL_RANGES[level]
    schedules, temp, extra, on_now = autonomy.schedules, autonomy.temp_window, {}, False
    if row == "mode" and value in (BUSY, BUSY_EXTEND):
        if stored is None:
            return None
        until = min(stored.until + EXTEND_SECONDS, now + EXTEND_MOST)
        if value == BUSY or until <= stored.until:
            return {}
        temp = dataclasses.replace(stored, until=until)
    elif row == "mode" and value in BUSY_SPANS:
        until = end_of_day(now) if BUSY_SPANS[value] is None else now + BUSY_SPANS[value]
        temp = (TempWindow(now, until, BUSY_LABEL, None, busy_minutes(before)) if stored is None
                else dataclasses.replace(stored, until=until, level=None if stored.level == "trust" else stored.level))
        on_now = True
    elif (row == "mode" and value in (MANUAL, NIGHT)) or row == "night":
        on_now = value == NIGHT or (row == "night" and value > 0)
        schedules = (nights_on(before, autonomy, now) if on_now
                     else tuple(dataclasses.replace(each, enabled=False) for each in schedules))
        temp = None if row == "mode" else temp
        if row == "night" and on_now:
            rule = dataclasses.replace(rule, wait_minutes=clamp(value, *ranges["wait_minutes"]))
    elif row == "busy_wait":
        extra = {"busy_wait_minutes": value}
        temp = temp if stored is None else dataclasses.replace(stored, wait_minutes=value)
    elif row == "cap":
        rule = dataclasses.replace(rule, max_per_topic=clamp(value, *ranges["max_per_topic"]))
    else:
        return None
    after = dataclasses.replace(autonomy, schedules=schedules, temp_window=temp,
                                levels=dataclasses.replace(autonomy.levels, **{level: rule}),
                                **({"scope_mode": ALL_EXCEPT, "paused_until": 0.0} if on_now else {}))
    if after == autonomy and all(getattr(before, key) == changed for key, changed in extra.items()):
        return {}
    return {**extra, **written(before, after, now)}


def expired(settings, now) -> dict:
    """The fields that end what is over at ``now`` (the watcher writes them, core/butler_settings.py ``revise``): of a file without
    ``autonomy_v2``, 忙碌托管 whose ``busy_until`` is past goes back to the mode it was turned on from; of one with it, the
    temporary window over and a 全部暂停 whose time is past are taken out, and a window that ends further than TEMP_MOST from
    ``now`` (no page writes one so: a hand edit's) ends EXTEND_MOST from now; the 托管模式 fields are written again with them.
    {} when nothing is over."""
    if settings.autonomy_v2 is None:
        if settings.autonomy_mode != BUSY or now < settings.busy_until:
            return {}
        return {"autonomy_mode": settings.busy_return_mode, "busy_until": 0.0, "busy_since": 0.0}
    autonomy, changes = settings.autonomy_v2, {}
    if autonomy.temp_window is not None and now >= autonomy.temp_window.until:
        changes["temp_window"] = None
    elif autonomy.temp_window is not None and autonomy.temp_window.until > now + TEMP_MOST:
        changes["temp_window"] = dataclasses.replace(autonomy.temp_window, until=now + EXTEND_MOST)
    if autonomy.paused_until > 0 and now >= autonomy.paused_until:
        changes["paused_until"] = 0.0
    return written(settings, dataclasses.replace(autonomy, **changes), now) if changes else {}


def recommended(question) -> list:
    """The indexes of ``question``'s options marked 推荐 that an answer picks: exactly one for a single choice, one or more
    for a multiple choice; [] when there is none to pick (no options, none marked, several marked on a single choice)."""
    options = question.get("options") if isinstance(question, Mapping) else None
    if not isinstance(options, (list, tuple)):
        return []
    marked = [index for index, option in enumerate(options) if look.is_recommended(option)]
    several = question.get("multiple") is True or question.get("multiSelect") is True
    return marked if marked and (several or len(marked) == 1) else []


def _question_refusal(question, blocked=False) -> str:
    if not isinstance(question, Mapping) or question.get(FLAG) is not True:
        return "提问时没写明允许自动推进"
    if question.get("isSecret"):
        return "要密钥"
    if question.get("multiple") is True or question.get("multiSelect") is True:
        return "多选题要用户本人选"
    kind = ask_kinds.question_kind(question)
    if kind != ask_kinds.OTHER and not (blocked and kind == ask_kinds.BLOCKED):
        return "要用户本人定"
    if ask_kinds.declared(question) != kind:
        # Only one the asking turn itself said is none of the five goes on: left to its words, a way of saying a deploy or
        # a delete the word list does not know (热升, 切正式版, 收掉 worktree before they were added) picked for the owner.
        return f'提问时没写明 "kind":"{kind}"'
    options = question.get("options") if isinstance(question.get("options"), (list, tuple)) else ()
    if ask_kinds.is_high_risk(question) or any(isinstance(o, Mapping) and "grants_approval" in o for o in options):
        return "是授权题"
    gates = project_gates.hits([dict(question)])
    if blocked and kind == ask_kinds.BLOCKED:  # Only its declared kind, which a level that takes blocked ones allows.
        gates = [word for word in gates if word != project_gates.DECLARED[ask_kinds.BLOCKED]]
    if gates or unattended_gate_hits(question):
        return "涉及需用户本人确认的操作"
    if not recommended(question):
        return "没有唯一的推荐项"
    return ""


def refusal(record, found=None) -> str:
    """Why the question card ``record`` may not go on by itself ('' when it may): each of its questions marked ``night_auto`` by
    the asking turn and safe to pick for (this module's docstring) at the level of the window ``found`` (None: the level the card
    was stamped at, its ``plan``): a blocked one only where the level allows those, several on one card only where it allows
    them. The five kinds, owner_asked, approvals, secrets and what is never done unattended stay the owner's at every level."""
    if not isinstance(record, Mapping):
        return "没有题目"
    if record.get(HELD) is True:
        return "用户已暂停本题自动推进"
    if record.get(OVERRIDE_OF):
        return "改选重发的问题卡不自动推进"
    if record.get(FAILED) is True:
        return "自动推进试了几次没答上，等用户本人回"
    questions = record.get("questions")
    if not isinstance(questions, (list, tuple)) or not questions:
        return "没有题目"
    stamped = plan(record) or {}
    multi = found.multi if found is not None else stamped.get("multi") is True
    blocked = found.blocked if found is not None else stamped.get("blocked") is True
    why = next((why for why in (_question_refusal(question, blocked) for question in questions) if why), "")
    if why or len(questions) == 1 or multi:
        return why
    return "一张卡有几道题，这一档要用户本人看"


def picks(record) -> dict:
    """The form fields of ``record``'s recommended options, as a click on them sends (app/answers.py form_answers): one
    option's index per question, a list of them for a multiple choice. Only for a card ``refusal`` allows."""
    fields = {}
    for index, question in enumerate(record["questions"]):
        marked = [str(i) for i in recommended(question)]
        several = question.get("multiple") is True or question.get("multiSelect") is True
        fields[f"option_{index}"] = marked if several else marked[0]
    return fields


def count_span(found, now) -> tuple:
    """(start, end) a topic's cards that went on are counted over in the window ``found`` at ``now``: the window, or of one
    longer than ROLLING its last ROLLING seconds."""
    return max(found.start, now - ROLLING), found.end


def answered_epoch(record) -> float | None:
    """When ``record`` was answered (epoch seconds): ``answered_at`` as a record of this release holds it (core/store.py
    SETTLED_STAMPS), or the ISO time of an older record's; None for none."""
    raw = record.get("answered_at")
    return float(raw) if type(raw) in (int, float) else epoch_seconds(raw)


def owner_answered(record) -> bool:
    """Whether the answered ``record`` holds the owner's own answer, as app/questions/questions.py ``owner_submitted`` tells it
    when it is given: his party (his click, his message, the web page), or the butler's on a message of his. Not a group
    member's (``answer_by_id``: his party is none, so ``answer_by`` keeps nothing), a lead's, a topic's, the Bridge's, nor one
    whose ``answer_by`` is not known."""
    by = record.get("answer_by")
    if not isinstance(by, Mapping) or record.get("answer_by_id"):
        return False
    return by.get("party") == turn_source.PARTY_OWNER or (by.get("party") == turn_source.PARTY_BUTLER
                                                          and bool(by.get("message_id")))


def streak_since(records: Iterable[Mapping], topic_id: str, start: float) -> float | None:
    """When the first of ``topic_id``'s cards that went on by themselves since the owner last answered one of its cards
    (``owner_answered``), and since ``start`` (the window's), went on (epoch seconds; ``records``: its answered cards); None when
    none has. The window's start bounds it: a card that went on in an earlier window, the owner having only written since, does
    not stop the first of this one."""
    floor, went = start, []
    for row in records:
        if not isinstance(row, Mapping) or row.get("topic_id") != topic_id:
            continue
        at = answered_epoch(row)
        if at is None:
            continue
        if auto_answered(row):
            went.append(at)
        elif owner_answered(row):
            floor = max(floor, at)
    since = [at for at in went if at >= floor]
    return min(since) if since else None


def limit(record, found, now, past=()) -> str:
    """Why ``record`` may not go on in the window ``found`` at ``now`` for what its topic's cards already did (``past``: its
    answered cards): ``found.cap`` of them went on in it (``count_span``), or 信任's ``max_hours`` ran out since the first that
    went on in it after the owner last answered (``streak_since``); '' else."""
    topic = str(record.get("topic_id") or "")
    if topic_window_count(past, topic, *count_span(found, now)) >= found.cap:
        where = "这次忙碌托管" if found.mode == BUSY else f"这段{found.label}"
        return f"{where}已自动推进 {found.cap} 次，停下来等你把关"
    since = streak_since(past, topic, found.start) if found.max_hours and topic else None
    if since is not None and now - since >= found.max_hours * 3600:
        return f"已连续自动推进 {found.max_hours} 小时，停下来等你把关"
    return ""


def admission(record, found, now, past=()) -> str:
    """Why ``record`` may not be stamped at ``now`` to go on in the window ``found`` ('' when it may): ``refusal`` at its level,
    its whole wait not over before the window ends, or ``limit``."""
    why = refusal(record, found)
    if why:
        return why
    if now + found.wait >= found.end:
        return "这段托管等不完一整段等待时间"
    return limit(record, found, now, past)


def planned(found, now) -> dict:
    """The stamp of a card that goes on in the window ``found`` with its whole wait from ``now``."""
    return {"at": now + found.wait, "wait": found.wait, "until": found.end, "mode": found.mode, "level": found.level,
            "label": found.label, "multi": found.multi, "blocked": found.blocked}


def stamp(record, settings, now, past=()) -> dict:
    """{RECORD: ``planned``} for a question card saved at ``now`` that may go on in the window ``now`` is in (``window``,
    ``admission``; ``settings``: the butler's, already read; ``past``: its topic's answered cards); {} else."""
    found = window(settings, now)
    if found is None or admission(record, found, now, past):
        return {}
    return {RECORD: planned(found, now)}


def stamped_mode(found) -> str:
    """The mode a plan (``plan``) was stamped in: NIGHT for one from before the modes, which has none."""
    return BUSY if isinstance(found, Mapping) and found.get("mode") == BUSY else NIGHT


def topic_window_count(records: Iterable[Mapping], topic_id: str, win_start: float, win_end: float) -> int:
    """How many times ``topic_id`` was already auto-answered inside window ``[win_start, win_end)``."""
    if not topic_id:
        return 0
    count = 0
    for row in records:
        if not isinstance(row, Mapping) or row.get("topic_id") != topic_id or not auto_answered(row):
            continue
        at = answered_epoch(row)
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
    """``record``'s stamp while it may go on; None for none (never stamped, dropped, or written by hand wrong)."""
    found = record.get(RECORD) if isinstance(record, Mapping) else None
    if not isinstance(found, Mapping) or not all(isinstance(found.get(k), (int, float)) for k in ("at", "wait", "until")):
        return None
    return dict(found)


def dropped(record) -> dict:
    """``record`` without its stamp: the card no longer goes on by itself."""
    return {key: value for key, value in record.items() if key != RECORD}


def stampable(record) -> bool:
    """Whether the pending card ``record`` is one a window that opens may stamp (``retroactive_stamp``): not stamped now, a
    question marked ``night_auto``, and the owner did not hold it, choose it again or see the Bridge fail on it."""
    questions = record.get("questions") if isinstance(record, Mapping) else None
    return (plan(record) is None and isinstance(questions, (list, tuple))
            and any(isinstance(question, Mapping) and question.get(FLAG) is True for question in questions)
            and record.get(HELD) is not True and not record.get(OVERRIDE_OF) and record.get(FAILED) is not True)


def on_show(record, now) -> dict:
    """``record`` as it is shown at ``now``: a stamped card shown more than SLACK after it would have had its whole wait gets
    it from now (its ``at`` moved), or loses its stamp when that runs past its window; else ``record`` itself."""
    found = plan(record)
    if found is None or record.get("status", "pending") != "pending":
        return record
    at = now + found["wait"]
    if at <= found["at"] + SLACK:
        return record
    return {**record, RECORD: {**found, "at": at}} if at < found["until"] else dropped(record)


def moved(found, current) -> bool:
    """Whether the window ``current`` goes on with the plan ``found`` otherwise than it was stamped: another kind of window,
    level, wait or switch (a plan from before the levels: 标准, neither switch)."""
    level = found.get("level") if found.get("level") in LEVELS else "standard"
    return ((stamped_mode(found), level, int(found["wait"]), found.get("multi") is True, found.get("blocked") is True)
            != (current.mode, current.level, current.wait, current.multi, current.blocked))


def verdict(record, settings, now) -> str:
    """What the watcher does with the stamped pending ``record`` at ``now`` (``settings``: the butler's): DUE, it goes on now;
    WAIT, not yet (its wait is not over, or the owner does not see it yet: held for a project's lead, its card not sent);
    MOVED, its window goes on otherwise than it was stamped (``holding``, ``moved``: stamped again from now); else why it no
    longer may, and its stamp is dropped: 托管 paused, out of 范围, its window over or closed (one that ended before the window
    open now began too: no look came between them, the Bridge was down; with ``retroactive_stamp`` on the next look stamps it
    with its whole wait in this one), or no longer allowed. "The owner sees it" is the 等你 test every reader takes
    (core/waiting.py ``asks_owner``: the web page shows it too)."""
    found = plan(record)
    if found is None or record.get("status", "pending") != "pending":
        return "没有待推进的安排"
    current = holding(found, settings, now)
    if current is None:
        autonomy = autonomy_of(settings)
        if closed(autonomy, now):
            return closed(autonomy, now)
        if stamped_mode(found) == BUSY:
            return "忙碌托管已结束"
        return "托管时段已过" if any(each.enabled for each in autonomy.schedules) else "托管时段都关了"
    if found["until"] <= current.start:
        return "打标的那段托管已经结束"
    if moved(found, current):
        return MOVED
    why = refusal(record, current)
    if why:
        return why
    if not waiting.classify_question(record).asks_owner:
        return WAIT
    return DUE if now >= found["at"] else WAIT


# -- 托管 v2: the page's changes (``edit``) and what 此刻生效 says (``state``) --------------------------------------------------

def morning_after(now) -> float:
    """The next MORNING (Asia/Shanghai) after ``now``: 全部暂停's 「到明早 09:00」."""
    local = datetime.datetime.fromtimestamp(now, quiet_hours.ZONE)
    at = local.replace(hour=MORNING // 60, minute=MORNING % 60, second=0, microsecond=0)
    return (at if at > local else at + datetime.timedelta(days=1)).timestamp()


def confirmed_level(payload) -> str | None:
    """``payload``'s level (None: the default one); 信任 only with ``confirm`` true. ValueError else."""
    level = butler_settings.parse_level(payload.get("level"))
    if level == "trust" and payload.get("confirm") is not True:
        raise ValueError(TRUST_CONFIRM)
    return level


def _pause(autonomy, payload, now):
    span = payload.get("span")
    if span not in PAUSE_SPANS:
        raise ValueError("暂停只能选：到手动恢复、1 小时、到明早 09:00")
    until = UNTIL_RESUMED if span == "until_resumed" else now + 3600 if span == "1h" else morning_after(now)
    when = "手动恢复前不会自动推进" if until == UNTIL_RESUMED else f"到 {quiet_hours.clock_words(until, now)} 自动恢复"
    return (dataclasses.replace(autonomy, paused_until=until),
            f"已全部暂停托管，{when}；打上自动推进的卡不会再推进，卡片半分钟内更新")


def _temp_start(autonomy, payload, now):
    span, (low, high) = payload.get("span"), TEMP_MINUTES
    if type(span) is str and span in TEMP_SPANS:
        until = end_of_day(now) if TEMP_SPANS[span] is None else now + TEMP_SPANS[span]
    elif type(span) is int and low <= span <= high:
        until = now + span * 60
    else:
        raise ValueError(f"临时窗只能开 2 小时、4 小时、到今天结束，或 {low} 到 {high} 分钟")
    level = confirmed_level(payload)
    label = butler_settings.parse_label(payload["label"]) if payload.get("label") is not None else BUSY_LABEL
    since = autonomy.temp_window.since if temp_window(autonomy, now) is not None else now
    temp = TempWindow(since, until, label, level, butler_settings.parse_wait(payload.get("wait_minutes")))
    resumed = "（已一并恢复托管）" if paused(autonomy, now) else ""
    return (dataclasses.replace(autonomy, temp_window=temp, paused_until=0.0),
            f"已开临时窗「{label}」：{LEVEL_NAMES[level or autonomy.default_level]}托管到 {clock(until)}{resumed}")


def _temp_extend(autonomy, payload, now):
    temp = autonomy.temp_window
    if temp_window(autonomy, now) is None:
        raise ValueError(TEMP_OVER)
    until = min(temp.until + EXTEND_SECONDS, now + EXTEND_MOST)
    if until <= temp.until:
        raise ValueError(TEMP_CAPPED)
    gained = until - temp.until
    after = dataclasses.replace(autonomy, temp_window=dataclasses.replace(temp, until=until))
    if gained >= EXTEND_SECONDS:
        return after, f"已延长 1 小时：临时窗到 {clock(until)}"
    words = f"{int(gained // 60)} 分钟" if gained >= 60 else "不到 1 分钟"
    return after, f"只延长了 {words}：临时窗最多开到现在起 12 小时，已延到上限 {clock(until)}"


def _temp_end(autonomy, payload, now):
    if autonomy.temp_window is None:
        return autonomy, ""
    after = dataclasses.replace(autonomy, temp_window=None)
    schedule = None if closed(after, now) else schedule_window(after, now)
    return after, "已提前结束临时窗，" + (f"回到「{schedule.label}」时段" if schedule else "回到待机")


def _temp_level(autonomy, payload, now):
    if temp_window(autonomy, now) is None:
        raise ValueError("没有开着的临时窗")
    level = confirmed_level(payload)
    return (dataclasses.replace(autonomy, temp_window=dataclasses.replace(autonomy.temp_window, level=level)),
            f"临时窗改成{LEVEL_NAMES[level or autonomy.default_level]}托管，已在等的卡半分钟内按新档重算")


def _default_level(autonomy, payload, now):
    level = payload.get("level")
    if level == "trust":
        raise ValueError(TRUST_DEFAULT)
    if level not in butler_settings.DEFAULT_LEVELS:
        raise ValueError("默认程度只能是轻度或标准")
    return dataclasses.replace(autonomy, default_level=level), f"默认托管程度改成{LEVEL_NAMES[level]}，已在等的卡半分钟内按新档重算"


RULE_NAMES = {"wait_minutes": "等待分钟数", "max_per_topic": "单话题上限", "max_hours": "连续托管小时数"}
SWITCHES = ("allow_multi_q", "allow_blocked")


def _level_rule(autonomy, payload, now):
    level = payload.get("level")
    if level not in LEVELS:
        raise ValueError("托管程度只能是轻度、标准或信任")
    ranges, name = butler_settings.LEVEL_RANGES[level], LEVEL_NAMES[level]
    unknown = set(payload) - {"op", "level", *ranges, *SWITCHES}
    if unknown:
        raise ValueError(f"{name}档没有这一项：{'、'.join(sorted(unknown))}")
    changes = {}
    for key, (low, high) in ranges.items():
        if key in payload:
            if type(payload[key]) is not int or not low <= payload[key] <= high:
                raise ValueError(f"{name}档的{RULE_NAMES[key]}要在 {low} 到 {high} 之间")
            changes[key] = payload[key]
    for key in SWITCHES:
        if key in payload:
            if type(payload[key]) is not bool:
                raise ValueError(f"{key} 要是 true 或 false")
            if level == "light" and payload[key]:
                raise ValueError("轻度档只放行单题、常规的确认，不能打开这一项")
            changes[key] = payload[key]
    if not changes:
        raise ValueError("没有要改的项")
    rule = dataclasses.replace(autonomy.levels.of(level), **changes)
    return dataclasses.replace(autonomy, levels=dataclasses.replace(autonomy.levels, **{level: rule})), f"已保存{name}档"


SCOPE_WORDS = {ALLOWLIST: "范围改成只托勾选的专项和话题", ALL_EXCEPT: "范围改成全量托管，排除少数"}


def _scope(autonomy, payload, now):
    changes = {}
    if "default_mode" in payload:
        if payload["default_mode"] not in butler_settings.SCOPE_MODES:
            raise ValueError("范围只能是只托勾选（allowlist）或全量托管排除少数（all_except）")
        changes["scope_mode"] = payload["default_mode"]
    if "retroactive_stamp" in payload:
        if type(payload["retroactive_stamp"]) is not bool:
            raise ValueError("retroactive_stamp 要是 true 或 false")
        changes["retroactive_stamp"] = payload["retroactive_stamp"]
    if not changes:
        raise ValueError("没有要改的项")
    after = dataclasses.replace(autonomy, **changes)
    retro = ("开窗时已在等的卡也补上，从开窗那刻起算等待" if after.retroactive_stamp else "只对开窗后新发的问题卡生效")
    return after, f"{SCOPE_WORDS[after.scope_mode]}；{retro}"


def _schedule_save(autonomy, payload, now):
    schedule = butler_settings.parse_schedule(payload.get("schedule"))
    ids = [each.id for each in autonomy.schedules]
    if schedule.id in ids:
        schedules = tuple(schedule if each.id == schedule.id else each for each in autonomy.schedules)
    elif len(ids) >= butler_settings.SCHEDULES_MAX:
        raise ValueError(SCHEDULE_FULL)
    else:
        schedules = (*autonomy.schedules, schedule)
    return dataclasses.replace(autonomy, schedules=schedules), f"已保存周期时段「{schedule.label}」"


def _schedule_remove(autonomy, payload, now):
    found = next((each for each in autonomy.schedules if each.id == payload.get("id")), None)
    if found is None:
        raise ValueError("没有这个周期时段")
    return (dataclasses.replace(autonomy, schedules=tuple(each for each in autonomy.schedules if each.id != found.id)),
            f"已删掉周期时段「{found.label}」")


EDITS = {"pause": _pause,
         "resume": lambda autonomy, payload, now: (dataclasses.replace(autonomy, paused_until=0.0), "已恢复托管"),
         "temp_start": _temp_start, "temp_extend": _temp_extend, "temp_end": _temp_end, "temp_level": _temp_level,
         "default_level": _default_level, "level_rule": _level_rule, "scope": _scope, "schedule_save": _schedule_save,
         "schedule_remove": _schedule_remove}  # OPS' order.


def edit(settings, payload, now) -> tuple:
    """A 托管 change of the page (``payload``: {op, ...}, OPS) made at ``now`` on ``settings`` as the file holds them under the
    settings' lock: (the fields to write, ``written``; {} when nothing changes) and the receipt. ValueError says why not. A
    window opened or a schedule saved under 只托勾选 says it does nothing yet (ALLOWLIST_EMPTY)."""
    op = payload.get("op")
    if op not in EDITS:
        raise ValueError("不认识的托管改动")
    before = autonomy_of(settings)
    after, receipt = EDITS[op](before, payload, now)
    if after == before:
        return {}, "没有变化"
    if op in ("temp_start", "schedule_save") and after.scope_mode == ALLOWLIST:
        receipt += "；" + ALLOWLIST_EMPTY
    return written(settings, after, now), receipt


def next_start(autonomy, now) -> float | None:
    """When the next enabled schedule starts after ``now`` (epoch seconds), None when none does in HORIZON_DAYS."""
    starts = [start for each in autonomy.schedules if each.enabled for start, _ in occurrences(each, now) if start > now]
    return min(starts) if starts else None


def overlaps(autonomy, now) -> list:
    """The pairs of enabled schedules ([id, id]) whose times overlap in the week around ``now``: the page says so on their row
    (the safer of the two holds there)."""
    shown = [each for each in autonomy.schedules if each.enabled]
    spans = {each.id: occurrences(each, now, days=7) for each in shown}
    return [[first.id, second.id] for index, first in enumerate(shown) for second in shown[index + 1:]
            if any(a < d and c < b for a, b in spans[first.id] for c, d in spans[second.id])]


def state(settings, now) -> dict:
    """What 托管 does at ``now`` as the page's 此刻生效 says it: ``on`` with the window's kind (``source``: temp or schedule),
    name, level, wait, cap, end and switches; or off with ``why`` and when the next schedule starts (``next_start``)."""
    autonomy, found = autonomy_of(settings), window(settings, now)
    if found is None:
        return {"on": False, "why": closed(autonomy, now) or "现在不在托管时段里", "next_start": next_start(autonomy, now)}
    return {"on": True, "source": "temp" if found.mode == BUSY else "schedule", "label": found.label, "level": found.level,
            "wait_minutes": found.wait // 60, "max_per_topic": found.cap, "until": found.end, "max_hours": found.max_hours,
            "allow_multi_q": found.multi, "allow_blocked": found.blocked}


def hours_words(settings) -> str:
    """The hours 夜间托管 works in as the older 托管模式 rows show them ('HH:MM-HH:MM', '、' between several): the enabled
    schedules'; with none, those turning it on would give (``from_v1``, or the 夜间免打扰 hours of a file without
    ``autonomy_v2``); '' when there are none (夜间免打扰 off, nothing written)."""
    autonomy = autonomy_of(settings)
    shown = [each for each in autonomy.schedules if each.enabled]
    if not shown and settings.autonomy_v2 is not None:
        shown = [next((each for each in autonomy.schedules if each.id == LEGACY_ID), None) or legacy_schedule(settings, True)]
    if not shown:
        hours = quiet_hours.window(settings=settings)
        return f"{clock_of(hours[0])}-{clock_of(hours[1])}" if hours else ""
    return "、".join(f"{each.start}-{each.end}" for each in shown)


def clock(at) -> str:
    """"03:20": the time ``at`` (epoch seconds) in the quiet hours' zone."""
    return datetime.datetime.fromtimestamp(at, quiet_hours.ZONE).strftime("%H:%M")


def wait_words(wait) -> str:
    """"10 分钟": a wait in seconds as the owner set it (whole minutes)."""
    return f"{max(1, round(int(wait) / 60))} 分钟"


HELD_HINT = "已暂停本题自动推进，会一直等你回复"


def label_of(found) -> str:
    """The name of the window the plan ``found`` was stamped in: BUSY_LABEL for the temporary window, else its ``label``
    (LEGACY_LABEL for a plan from before the names)."""
    if stamped_mode(found) == BUSY:
        return BUSY_LABEL
    label = found.get("label") if isinstance(found, Mapping) else None
    return label if isinstance(label, str) and label else LEGACY_LABEL


def level_of(found) -> str:
    """The level the plan ``found`` was stamped at (标准 for one from before the levels)."""
    level = found.get("level") if isinstance(found, Mapping) else None
    return level if level in LEVELS else "standard"


def hint(record) -> str:
    """The open card's grey line while it may go on (or after the owner paused it); '' for none: the window's name, its level
    when it is not 标准, and when it goes on. Under 忙碌托管 it says when that is over too: the card is not repainted as the time
    goes by, so both are clock times."""
    if not isinstance(record, Mapping) or record.get("status", "pending") != "pending":
        return ""
    if record.get(HELD) is True:
        return HELD_HINT
    found = plan(record)
    if found is None:
        return ""
    level = level_of(found)
    if stamped_mode(found) == BUSY:
        how = f"{LEVEL_NAMES[level]}档，" if level != "standard" else ""
        return f"忙碌托管中（{how}到 {clock(found['until'])}）：{clock(found['at'])} 前没人回，就按推荐项继续"
    how = f"（{LEVEL_NAMES[level]}托管）" if level != "standard" else ""
    return f"{words(record)}{how}：{clock(found['at'])} 前没人回，就按推荐项继续"


SETTLED = "夜间已自动推进"  # A card it answered in 夜间托管, in its title and the line under the question (cards/question_cards.py).


def words(record) -> str:
    """What the card ``record`` that went on by itself calls it: its window's name (``label_of``) and 自动推进."""
    return f"{label_of(plan(record))}自动推进"


def settled(record) -> str:
    """The card's title and the line under its question once it went on: its window's name and 已自动推进."""
    return f"{label_of(plan(record))}已自动推进"


def when_words(found) -> str:
    """When, in the words a card it answered says it: 忙碌托管期间, 夜里 (夜间托管 of an older file), or the schedule's 时段."""
    label = label_of(found)
    if stamped_mode(found) == BUSY:
        return "忙碌托管期间"
    return "夜里" if label == LEGACY_LABEL else f"「{label}」时段"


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
    when = when_words(found)
    waited = f"{when} {wait_words(found['wait'])}没人回" if found else f"{when}没人回"
    return waited + "，已按推荐项自动推进：不算你同意，也不写进长期决定"


def note(record) -> str:
    """The 补充说明 the Bridge's answer carries (NOTE): what the topic's next turn and the owner read of who answered."""
    found = plan(record)
    return NOTE.format(words=words(record), wait=" " + wait_words(found["wait"]) if found else "")


def auto_answered(record) -> bool:
    """Whether ``record`` was answered by 夜间自动推进 (either mode)."""
    return isinstance(record, Mapping) and record.get("response_kind") == KIND


def pick_summary(record) -> str:
    """The options the Bridge picked on ``record`` (a card that went on by itself), " / " between them: the 早晚汇总's 自动推进 rows
    and the page's 设置 (``recent``) say the same."""
    answers = record.get("answers") if isinstance(record.get("answers"), Mapping) else {}
    ids = [q.get("id") for q in record.get("questions") or () if isinstance(q, Mapping) and q.get("id")]

    def picked(entries) -> list:
        values = [entry.get("answers") if isinstance(entry, Mapping) else entry for entry in entries]
        return [str(one).strip() for each in values if isinstance(each, list) for one in each if str(one).strip()]
    # By the card's questions in order; an answer keyed otherwise (an older record) is read as it is.
    return " / ".join(picked([answers[qid] for qid in ids if qid in answers]) or picked(answers.values()))


# Where a card that went on by itself stands now (``settled_state``), and its words: 改选, 停下来 (the owner's controls, CONTROL), then
# the turn it started (its job's status): 在做, 已做完, 已停住; ADVANCED when its turn is not known (its record gone, or between).
RUNNING_STATE, DONE_STATE, STOPPED_STATE, OVERRIDDEN_STATE, FAILED_STATE, ADVANCED = (
    "running", "done", "stopped", "overridden", "failed", "advanced")
STATE_WORDS = {RUNNING_STATE: "在做", DONE_STATE: "已做完", STOPPED_STATE: "已停下来", OVERRIDDEN_STATE: "已改选",
               FAILED_STATE: "已停住", ADVANCED: "已自动推进"}


def settled_state(record, job_status) -> str:
    """STATE_WORDS' key of the card ``record`` that went on by itself: its controls first, then ``job_status``, the status of the
    turn its answer started (``continuation_job_id``; "" when that record is not at hand: the card's ``delivery_state`` then)."""
    ctrl = control(record)
    if ctrl.get("overridden_at"):
        return OVERRIDDEN_STATE
    if ctrl.get("stopped_at"):
        return STOPPED_STATE
    status = job_status or str(record.get("delivery_state") or "")
    if status == "done":
        return DONE_STATE
    if status in TERMINAL:
        return FAILED_STATE
    return RUNNING_STATE if status in RUNNING else ADVANCED


def controls(record, job_status) -> dict:
    """What the page draws of the card ``record`` that went on by itself, the same on its topic's settled card (``auto_control``,
    app/web/web_pairing.py) and on 设置's list of the cards that went on lately (app/web/web_autonomy.py): ``state`` and
    ``state_label`` (``settled_state``), when the owner stopped it or chose again and the new card's token, ``can_stop`` (its turn
    still runs, or is not known to have ended, and neither was clicked) and ``can_override`` (not chosen again yet)."""
    ctrl, state = control(record), settled_state(record, job_status)
    out = {"state": state, "state_label": STATE_WORDS[state], "can_stop": state in (RUNNING_STATE, ADVANCED),
           "can_override": not ctrl.get("overridden_at")}
    for key in ("stopped_at", "overridden_at"):
        if isinstance(ctrl.get(key), (int, float)):
            out[key] = float(ctrl[key])
    if ctrl.get("override_token"):
        out["override_token"] = str(ctrl["override_token"])
    return out
