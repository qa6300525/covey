"""How a state looks on all three surfaces (docs/ui.md 夜航): the chat's cards, the bot menu's panels and the web page.

One table, ``STATES``: a state's word, its group, its Feishu colours, its colour on the dark web page and its icon. The
cards read it through cards/ui.py, the web page through ``export`` (scripts/export_look.py writes it as look.json) and
the ``tone`` each web item carries (data contract v5). The words and colours of the five states the 看板 shows are its
own (cards/board.py LOOKS), so that it can move here without a change (tests/test_look.py checks they agree).

- ``tone``: a record's status (and whether its result was seen, whether it may be stuck, who stopped it) as a key of
  STATES. A failed, interrupted, timed-out or refused turn is 停住了, the reason on its second line; one the
  owner or lead explicitly ended is 已停止, background.
- ``owner_stopped``: whether a cancelled record was stopped by the owner, from ``cancel_requested_by``
  (core/jobs.py STOP_SOURCES); one cancelled while queued is his. An older running one without it is not known to be.
- ``pressing``: the most pressing state there is (``PRESSING``): what a summary leads with; ``ACT_KEYS`` the states of
  要你处理 (等你, 停住了, 可能卡住), the ones every card counts as asking for the owner.
- ``BAND``, ``band_colors``: the conclusion band's background, a vertical gradient in steps too fine to see (no
  orb, no glow around the edge, no visible stripes). A Feishu container
  takes one solid colour, so the band is rows, each a step lighter than the one above, inside one thin line. The
  colours are the card's own (``config.style.color``), each with a light and a dark mode value.
- ``TOPIC_COLORS``, ``topic_color``: a topic's own colour, picked by its T number, the ground of the badge that
  carries the number (cards/ui.py topic_badge); it tells topics apart and says nothing of a state.
- ``RETIRED``: words the surfaces said before for these states, to be replaced as each surface moves.

Standard library only, importing nothing of the Bridge's."""
from __future__ import annotations

from typing import NamedTuple

# What a state asks of the owner: ACT 要你处理, TELL 告诉你一声, BACK 背景.
ACT, TELL, BACK = "act", "tell", "back"


class Look(NamedTuple):
    word: str  # The word every surface says.
    group: str  # ACT, TELL or BACK.
    color: str  # Feishu's colour name: text_tag, <font> and standard_icon.
    tint: str  # Feishu's background_style of a block in this state.
    web: str  # Its colour on the web page's dark background.
    icon: str  # Feishu's standard_icon token ("" for none).


STATES = {
    "waiting": Look("等你", ACT, "orange", "orange-50", "#F5A524", "time_outlined"),
    "stopped": Look("停住了", ACT, "red", "red-50", "#F2555A", "warning_outlined"),
    "stuck": Look("可能卡住", ACT, "orange", "orange-50", "#F5A524", "warning_outlined"),
    "result": Look("有结果", TELL, "green", "green-50", "#3DD68C", "yes_outlined"),
    "running": Look("在做", BACK, "blue", "blue-50", "#4C9AFF", "loading_outlined"),
    "queued": Look("排队", BACK, "neutral", "grey-50", "#5B6270", ""),
    "done": Look("做完", BACK, "neutral", "grey-50", "#5B6270", "yes_outlined"),
    "cancelled": Look("已停止", BACK, "neutral", "grey-50", "#5B6270", ""),
    "idle": Look("空闲", BACK, "neutral", "grey-50", "#5B6270", ""),
}
# A heading of a group of blocks where it differs from the state's word.
GROUP_WORDS = {"result": "有结果没看"}
# Objects, not states.
PROJECT = Look("专项", BACK, "violet", "violet-50", "#A78BFA", "folder_outlined")
# The most pressing state first: what a summary (the 看板's conclusion, the web page's first screen) leads with.
PRESSING = ("waiting", "stopped", "stuck", "result", "running")
# 要你处理 (docs/ui.md 1.2, 5.1): the states of group ACT, most pressing first. Every card that counts what asks for the
# owner counts these (core/board_read.py Asks, act_count).
ACT_KEYS = tuple(key for key in PRESSING if STATES[key].group == ACT)

# The brand: the visual centre and what can be clicked. Cards in Feishu's colour names (light and dark mode are
# Feishu's), the web page in its own colours.
BRAND = {"color": "indigo", "web": "#7C83FF"}
# The conclusion band: rows from ``top`` alpha down by ``step`` (never under ``floor``) of ``rgb`` in light mode, ``dark``
# times as strong of ``dark_rgb`` in dark mode, inside a ``line`` (light, dark) alpha border. A step of 1% shows no
# stripe; 3% did (the third sample card).
BAND = {"rgb": (94, 106, 210), "dark_rgb": (124, 131, 255), "top": 0.085, "step": 0.01, "floor": 0.035, "dark": 2.0,
        "line": (0.20, 0.38), "rows": 6}
# A topic's own colour (docs/ui.md 4 话题头像): the ground of the badge that carries its T number where a picture was,
# white words on it. Twelve deep tones round the colour wheel, each at least 4.9:1 against white (WCAG AA) in light
# and dark mode alike, so the number reads at any length (T7, T1234, T12345). A colour says which topic, never its state:
# the states are tags, a light ground under coloured words. ``topic_color``: the colour of a T number.
TOPIC_COLORS = ("#BE185D", "#C2410C", "#A16207", "#4D7C0F", "#15803D", "#0F766E",
                "#0369A1", "#1D4ED8", "#4F46E5", "#6D28D9", "#A21CAF", "#475569")
# Consecutive numbers TOPIC_STEP apart on the wheel (coprime with its 12): neighbours never share a colour, and twelve in
# a row never repeat one.
TOPIC_STEP = 5
# The web page's own neutrals (夜航 v2): three grounds, two lines, four text greys. Layers come from having a ground
# or not, not from borders; the brightest grey is for conclusions and titles, long answers read in ``read``.
WEB = {"surface": "#07080B", "panel": "#0C0E13", "raised": "#12141B", "line": "#171A21", "line2": "#232733",
       "ink": "#EDEEF1", "read": "#D0D3DA", "body": "#B3B7C1", "muted": "#7A7F8C", "faint": "#4E535F"}

# core/jobs.py STOP_SOURCES that are the owner's own: his card's 停止, his stop word to the butler, his stop on
# the web page, his stop of a project on its card, his recall of the task's message. The lead's, the guard's and 代答's
# are not.
OWNER_STOPS = frozenset({"card", "word", "web", "project", "recall"})

RETIRED = {
    "done": ("已完成", "完成", "✅ 完成", "✅ 已完成"),
    "waiting": ("等你回答", "需要你回答", "❓ 需要你回答"),
    "running": ("进行中",),
    "result": ("有结果未看", "做完没看"),
    "stopped": ("失败", "执行失败", "❌ 失败", "⚠️ 失败", "⚠️ 执行失败", "中断", "已中断"),
    # Not a state: how a revisit's rows read before (the page and the 看板): they did not say who looks, and "约好回来看" read as the
    # owner's to do. Now "Covey 将于 21:40 自动回看" (docs/glossary.md 到点回来看).
    "revisit": ("约好回来看", "该回来看了"),
}

STOPPED = frozenset({"failed", "interrupted"})
FINISHED = frozenset({"done", "continued"})
RUNS = frozenset({"running", "cancel_requested"})
WAITS = frozenset({"waiting_user", "waiting_workspace"})


# 说话人 (docs/ui.md 第 4 节 speaker, 5.3): who speaks on a message at the private chat's top level. The butler, a
# project's lead (its project's name) and a topic (its T number and title) all send as the one bot.
SPEAKERS = {"butler": "管家", "lead": "专项「{name}」· 负责人", "topic": "{label} {title}"}
SPEAKER_TITLE = 24  # Characters of a topic's title a speaker shows.
SCOPED_SPEAKER_TITLE = 40  # Characters when a topic's title leads with "专项名 › …".


def speaker(role, *, name="", label="", title="") -> str:
    """The words of ``role`` (a key of SPEAKERS) as a speaker: "管家", "专项「发布」· 负责人", "T31 统一 UI 规范";
    '' for an unknown role or a topic with neither number nor title."""
    title = " ".join(str(title or "").split())
    limit = SCOPED_SPEAKER_TITLE if " › " in title else SPEAKER_TITLE
    title = title if len(title) <= limit else title[:limit - 1] + "…"
    if role == "topic" and not (label or title):
        return ""
    words = SPEAKERS.get(role, "").format(name=" ".join(str(name or "").split()) or "专项", label=label or "",
                                          title=title)
    return " ".join(words.split()) if role == "topic" else words


def owner_stopped(record) -> bool | None:
    """Whether the owner stopped this cancelled record himself: True, False, or None when the record does not say. One
    taken out of the queue or merged into a running task as a supplement (``never_started``, ``merged_into_job_id``)
    without a ``cancel_requested_by`` is his: only his click on a queued task's card or his message does that."""
    record = record or {}
    by = str(record.get("cancel_requested_by") or "")
    if by:
        return by in OWNER_STOPS
    return True if record.get("never_started") or record.get("merged_into_job_id") else None


def tone(status, *, seen=False, stuck=False, by_owner=None) -> str:
    """The STATES key of a record in ``status``. ``seen``: its result was seen; ``stuck``: it runs but may be stuck
    (core/progress.py maybe_stuck); ``by_owner``: ``owner_stopped`` of a cancelled one, which is 停住了 unless the owner is
    known to have stopped it (the 看板's reading until each stop says who). A status this does not know is idle."""
    if status in WAITS:
        return "waiting"
    if status in RUNS:
        return "stuck" if stuck else "running"
    if status == "queued":
        return "queued"
    if status in FINISHED:
        return "done" if seen else "result"
    if status in STOPPED:
        return "stopped"
    if status == "cancelled":
        return "cancelled" if by_owner else "stopped"
    return "idle"


def record_tone(record, *, seen=False, stuck=False) -> str:
    """``tone`` of a job record. A lead's explicit end is 已停止, without changing owner-only behavior."""
    record = record or {}
    if record.get("status") == "done" and record.get("status_message") == "本轮受阻":
        return "stopped"
    if record.get("status") == "cancelled" and record.get("cancel_requested_by") == "lead":
        return "cancelled"
    return tone(str(record.get("status") or ""), seen=seen, stuck=stuck, by_owner=owner_stopped(record))


def word(key) -> str:
    return STATES[key].word


def group_word(key) -> str:
    return GROUP_WORDS.get(key, STATES[key].word)


def pressing(counts) -> str | None:
    """The most pressing state of ``counts`` ({key: how many}, or an iterable of keys): the first of PRESSING there
    is, None when there is none of them."""
    if not isinstance(counts, dict):
        found: dict = {}
        for key in counts or ():
            found[key] = found.get(key, 0) + 1
        counts = found
    return next((key for key in PRESSING if counts.get(key)), None)


def _rgba(rgb, alpha) -> str:
    return f"rgba({rgb[0]},{rgb[1]},{rgb[2]},{min(alpha, 1.0):.3f})"


def band_alpha(row) -> float:
    """The light mode alpha of the band's row ``row`` (0 at the top)."""
    return max(BAND["floor"], BAND["top"] - BAND["step"] * row)


def band_colors() -> dict:
    """The card colours the band uses (``config.style.color``): ``band-0`` .. ``band-<rows-1>`` and ``band-line``."""
    rgb, dark_rgb, dark = BAND["rgb"], BAND["dark_rgb"], BAND["dark"]
    colors = {f"band-{row}": {"light_mode": _rgba(rgb, band_alpha(row)), "dark_mode": _rgba(dark_rgb, band_alpha(row) * dark)}
              for row in range(BAND["rows"])}
    colors["band-line"] = {"light_mode": _rgba(rgb, BAND["line"][0]), "dark_mode": _rgba(dark_rgb, BAND["line"][1])}
    return colors


def topic_color(label) -> int:
    """The place in TOPIC_COLORS of a topic's colour, from its T number (``label``: "T12", or the number itself);
    -1 for a label with no number in it."""
    digits = "".join(ch for ch in str(label or "") if ch.isdigit())
    return int(digits) * TOPIC_STEP % len(TOPIC_COLORS) if digits else -1


def export() -> dict:
    """The table as the web page reads it (look.json): each state's word, group and colours, the order of the most
    pressing, the brand, the band's gradient, the topics' colours (``topic_color`` picks one: number × step, modulo
    their count), the web page's own colours and the words retired for each state (``RETIRED``: the page's test keeps
    them off the page from this one list)."""
    return {"version": 1,
            "states": {key: {**look._asdict(), "heading": group_word(key)} for key, look in STATES.items()},
            "project": PROJECT._asdict(), "pressing": list(PRESSING), "brand": dict(BRAND),
            "band": {**BAND, "rgb": list(BAND["rgb"]), "dark_rgb": list(BAND["dark_rgb"]), "line": list(BAND["line"])},
            "topics": {"colors": list(TOPIC_COLORS), "step": TOPIC_STEP}, "web": dict(WEB),
            "retired": {key: list(words) for key, words in RETIRED.items()}}
