"""The butler's settings (docs/butler.md): <state>/main-thread.json. Only the owner changes them, on the
web page's 设置 (app/web/web_rules.py); the butler cannot change its own. A missing or bad field reads as
its default, so an older or hand-edited file still loads.

A topic the butler opens always starts at once (its only wait is a worktree's launch card). The settings 直接开工
(``start``) and 记住的工作区 (``trusted``) that decided it are retired (docs/legacy.md): a file that still has them
loads, they are not read and not written back. 独立复核 is retired too (docs/legacy.md): its model (``review``) is not
read, and a write keeps what the file has (``KEPT``) so an older release goes on reading it. So is 敏感词脱敏: ``redaction``
and ``topic_defaults.redaction`` are not read, and a write keeps them as the file has them (``KEPT``, ``KEPT_TOPIC``).
So is the private chat mode (私聊顶层的消息, ``mode`` and ``enabled``): whether the butler serves the chat is COVEY_BUTLER's
alone (core/butler.py ``enabled``); the file's mode is kept, unread. So is 专项负责人 (``lead``, T982): a project's lead runs on
the butler's Harness, model and budget, one setting for both (app/project/lead_harness.py); the file's ``lead`` is kept, unread.
"""
from __future__ import annotations

import dataclasses
import re
from pathlib import Path

from covey.core import butler as contract
from covey.core.locks import resource_lock
from covey.core.roster import RETIRED
from covey.core.state import read_for_write, read_object, write_json

FILE = contract.SETTINGS_FILE
SCHEMA = 1
COMPACT_TOKENS = 200_000
RUN_MODES = ("direct", "worktree")  # core/workspaces.py RUN_MODES: 原目录, 独立 worktree.
# Which models Claude Code's subagents run on, in every Claude Code turn the Bridge starts (topics and the butler
# ; backends/claude/subagents.py): "light" Sonnet, with a read-only Explore on Haiku; "same" Claude Code's own
# way (each on the turn's model). Bot-wide, under 更多 on the 设置 card's 配置; missing or unknown reads as "light".
SUBAGENTS = ("light", "same")
COUNCIL_PRESETS = ("", "quick", "debate", "deep")
COUNCIL_MODES = ("", "chatroom", "classic")
COUNCIL_MAX_MODELS = 4
COUNCIL_TIMEOUT_MIN = 60
COUNCIL_TIMEOUT_MAX = 600
COUNCIL_TIMEOUT_DEFAULT = 180
COUNCIL_TIMEOUT_PRESETS = (180, 240, 300, 420, 600)


@dataclasses.dataclass(frozen=True)
class CouncilDefaults:
    """Default form, invited models and per-turn timeout for multi-model councils (app/model_council.py): "" / () / 0
    keeps built-in defaults (debate / chatroom / auto-pick healthy diverse models / 180s built-in timeout)."""
    preset: str = ""
    mode: str = ""
    models: tuple[str, ...] = ()
    timeout: int = 0
# 长回答 (app/turns/reply_docs.py 全文文档): "card" a reply whole on its card (docs/ui.md U10), "doc" a long one in a cloud
# document with its conclusion on the card. Bot-wide, under 更多 on the 设置 card's 模型 and on the web page's; missing or
# unknown reads as "card".
REPLY_DOCS = ("card", "doc")
DIGEST_DEFAULT = "09:30,21:30"
DIGEST_MAX = 6
# 夜间自动推进 (core/night_auto_advance.py): how many minutes a question card waits in the quiet hours before it goes on with
# its recommended options. Off unless the owner turns it on in web settings; one of these, or a value a newer release wrote.
NIGHT_AUTO_MINUTES = (5, 10, 20, 30)
NIGHT_AUTO_MAX = 120
# 托管模式 (core/night_auto_advance.py): 严格手动 (no card goes on by itself), 夜间托管 (in the quiet hours, as 夜间自动推进 ever did)
# and 忙碌托管 (until ``busy_until``, day or night, then back to the mode it was turned on from, ``busy_return_mode``).
AUTONOMY_MODES = ("manual", "night", "busy")
BUSY_RETURN_MODES = ("manual", "night")
BUSY_WAIT_MINUTES = (5, 10, 20, 30)  # 忙碌托管's wait, offered on the page; any whole minutes 1..NIGHT_AUTO_MAX read.
MAX_PER_TOPIC = (1, 2, 3)  # How many cards of one topic may go on by themselves in one window (a night, one 忙碌托管).
TIME_RE = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
OFF_VALUES = frozenset({"off", "0", "no", "none", "false"})


def parse_digest_times(raw) -> str | None:
    """Canonical digest schedule string: 'off', or sorted comma-separated HH:MM (up to DIGEST_MAX); None when invalid."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.lower() in OFF_VALUES:
        return "off"
    minutes = set()
    for part in text.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        match = TIME_RE.fullmatch(part)
        if match is None:
            return None
        minutes.add(int(match.group(1)) * 60 + int(match.group(2)))
    if not minutes or len(minutes) > DIGEST_MAX:
        return None
    return ",".join(f"{m // 60:02d}:{m % 60:02d}" for m in sorted(minutes))


def parse_quiet_hours(raw) -> str | None:
    """Canonical quiet hours: '' (follow digest times), 'off', or 'HH:MM-HH:MM'; None when invalid."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text.lower() == "follow":
        return ""
    if text.lower() in OFF_VALUES:
        return "off"
    start, dash, end = text.replace("～", "-").replace("~", "-").replace("–", "-").replace("—", "-").partition("-")
    if not dash:
        return None
    m1, m2 = TIME_RE.fullmatch(start.strip()), TIME_RE.fullmatch(end.strip())
    if m1 is None or m2 is None:
        return None
    first = int(m1.group(1)) * 60 + int(m1.group(2))
    last = int(m2.group(1)) * 60 + int(m2.group(2))
    if first == last:
        return None
    return f"{first // 60:02d}:{first % 60:02d}-{last // 60:02d}:{last % 60:02d}"


def parse_night_auto_advance(raw) -> int | None:
    """夜间自动推进's wait: 0 (off: 'off', '0', False) or whole minutes 1..NIGHT_AUTO_MAX (an int or its digits); None when
    invalid."""
    if raw is False:
        return 0
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in OFF_VALUES:
            return 0
        raw = int(text) if text.isdigit() else None
    if type(raw) is not int or not 0 <= raw <= NIGHT_AUTO_MAX:
        return None
    return raw


def parse_autonomy_mode(raw) -> str | None:
    """托管模式: one of AUTONOMY_MODES; None when invalid."""
    return raw if raw in AUTONOMY_MODES else None


def parse_busy_wait(raw) -> int | None:
    """忙碌托管's wait: whole minutes 1..NIGHT_AUTO_MAX (an int or its digits); None when invalid (no 'off': the mode is the
    switch)."""
    minutes = parse_night_auto_advance(raw) if raw is not False else None
    return minutes or None


def parse_max_per_topic(raw) -> int | None:
    """How many cards of one topic may go on by themselves in one window: one of MAX_PER_TOPIC (an int or its digits); None
    when invalid."""
    if isinstance(raw, str) and raw.strip().isdigit():
        raw = int(raw.strip())
    return raw if type(raw) is int and raw in MAX_PER_TOPIC else None


def _epoch(raw) -> float:
    """Epoch seconds as main-thread.json holds them (``busy_until``, ``busy_since``); 0 for none or anything else."""
    return float(raw) if type(raw) in (int, float) and raw > 0 else 0.0


def parse_auto_upgrade(raw) -> str | None:
    """Canonical daily automatic upgrade time: '' (off) or 'HH:MM'; None when invalid."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text.lower() in OFF_VALUES:
        return ""
    match = TIME_RE.fullmatch(text)
    if match is None:
        return None
    return f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"


@dataclasses.dataclass(frozen=True)
class TopicDefaults:
    """What a topic the butler opens runs with when the call does not say: "" is the Bridge's own default."""
    harness: str = ""  # A Harness name (core/roster.py NAMES); "" the Bridge's default Harness.
    model: str = ""
    effort: str = ""
    run_mode: str = "direct"
    workspace: str = ""  # "" the butler picks one; else always this workspace.


@dataclasses.dataclass(frozen=True)
class AssistChoice:
    """辅助模型 (app/assist.py): what the background model calls (分流, 整理专项 and its 补话题要点, 记忆自己长) run on, one
    setting for all of them, set on the 设置 card's 配置 and the web page as the sections above it. ``harness`` "" and
    ``off`` false: 自动（跟随管家）, the butler's Harness, model and budget; ``off``: 不用模型 (no call at all, the rules
    alone); else only this Harness, never another one (one it cannot use now says why), on ``model`` with ``effort`` (""
    each: the Harness's own default). A Harness named here that is retired or not enabled stays named: the calls then say it
    cannot be used instead of picking another one."""
    harness: str = ""
    off: bool = False
    model: str = ""
    effort: str = ""


@dataclasses.dataclass(frozen=True)
class FallbackChoice:
    """Optional backup scheduler model for the butler and project leads when the primary pool hits quota/rate limit.
    Empty ``harness`` disables automatic failover (default, matching existing behavior)."""
    harness: str = ""
    model: str = ""
    effort: str = ""


WORKER_RULES_MAX = 2  # 干活话题备用池: at most this many rules of equivalent models.
ROUTE_TEXT_MAX = 200  # Of a rule's Harness, model or effort, as main-thread.json holds them.


@dataclasses.dataclass(frozen=True)
class WorkerRoute:
    """One side of a 备用池 rule: a Harness and its model (``model`` "" in a rule's ``source``: any model of that Harness;
    ``effort`` only on the ``target``, "" the model's own default)."""
    harness: str = ""
    model: str = ""
    effort: str = ""


@dataclasses.dataclass(frozen=True)
class WorkerRule:
    """A 备用池 rule: a topic running on ``source`` goes on, when its route is out, on ``target``."""
    source: WorkerRoute
    target: WorkerRoute


@dataclasses.dataclass(frozen=True)
class WorkerFailover:
    """干活话题备用池 (core/worker_failover.py, app/turns/worker_failover.py): off unless the owner turns it on in web
    settings. ``enabled``: a topic whose route hit a lasting limit (rate_limited held on, quota_exhausted, server_fault twice
    in a row) moves to the first matching rule's target and goes on there, and the failure and safety refusal cards offer
    用备用模型接着做; ``on_refusal``: a safety refusal moves it too, without a click. ``rules``: WorkerRule, at most
    WORKER_RULES_MAX, in the owner's order."""
    enabled: bool = False
    on_refusal: bool = False
    rules: tuple = ()


def _route(raw, target) -> WorkerRoute | None:
    """A rule's side as main-thread.json or the web page's row holds it ({harness, model, effort}); None when it names no
    Harness, a retired one (core/roster.py RETIRED), or a field that is no short string. A target names its model."""
    if not isinstance(raw, dict):
        return None
    fields = {name: raw.get(name, "") for name in ("harness", "model", "effort")}
    if any(not isinstance(value, str) or len(value) > ROUTE_TEXT_MAX for value in fields.values()):
        return None
    harness, model, effort = (value.strip() for value in fields.values())
    if not harness or harness in RETIRED or (target and not model):
        return None
    return WorkerRoute(harness, model, effort if target else "")


def worker_rules(raw) -> tuple | None:
    """The 备用池 rules of ``raw`` (a list of {from, to}), or None when it is no list, holds more than WORKER_RULES_MAX or
    a rule that does not read (``_route``), or one whose target is its own source."""
    if not isinstance(raw, list) or len(raw) > WORKER_RULES_MAX:
        return None
    rules = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        source, target = _route(item.get("from"), False), _route(item.get("to"), True)
        if source is None or target is None or (source.harness, source.model) == (target.harness, target.model):
            return None
        rules.append(WorkerRule(source, target))
    return tuple(rules)


def worker_failover_of(raw) -> WorkerFailover:
    """``worker_failover`` of main-thread.json read as WorkerFailover: the default (off) when missing or bad; a bad list of
    rules reads as none, the switches as they say."""
    if not isinstance(raw, dict):
        return WorkerFailover()
    return WorkerFailover(enabled=raw.get("enabled") is True, on_refusal=raw.get("on_refusal") is True,
                          rules=worker_rules(raw.get("rules")) or ())


def worker_rules_json(rules) -> list:
    """WorkerRule ``rules`` as main-thread.json and the web page hold them: [{from: {harness, model}, to: {harness, model,
    effort}}]."""
    return [{"from": {"harness": rule.source.harness, "model": rule.source.model},
             "to": dataclasses.asdict(rule.target)} for rule in rules]


@dataclasses.dataclass(frozen=True)
class Settings:
    # The butler's own Harness (core/roster.py NAMES; "" follows what is enabled: Claude Code while it can run the butler,
    # else the first enabled Harness that can, app/butler_harness.py), model and budget; "" the Harness's default model. A
    # Harness named here that cannot run the butler (no Bridge tools, not enabled) is not replaced: app/butler/butler.py says so
    # and the chat's messages open topics. A project's lead runs on the same (app/project/lead_harness.py ``butler_choice``).
    harness: str = ""
    model: str = ""
    effort: str = ""
    # The Harness ``model`` and ``effort`` were picked for while ``harness`` names none (app/butler_harness.py model_of):
    # "" in a file from before it (2026-12), whose model is the first of the butler order's (core/butler.py HARNESS).
    model_harness: str = ""
    workspace: str = ""  # Where the butler runs; "" the default workspace.
    compact_tokens: int = COMPACT_TOKENS  # Its context is compacted between turns past this; 0 never.
    topic_defaults: TopicDefaults = TopicDefaults()
    workspace_notes: tuple = ()  # (workspace name, one line on what it is for), in the owner's order.
    subagents: str = SUBAGENTS[0]  # SUBAGENTS.
    reply_doc: str = REPLY_DOCS[0]  # REPLY_DOCS.
    assist: AssistChoice = AssistChoice()  # 辅助模型 (AssistChoice); saved as ``assist``, an older release ignores it.
    fallback: FallbackChoice = FallbackChoice()  # 备用调度模型 (FallbackChoice); empty harness disables failover.
    worker_failover: WorkerFailover = WorkerFailover()  # 干活话题备用池 (WorkerFailover); off by default.
    digest_times: str = DIGEST_DEFAULT  # 早晚汇总时间（HH:MM 逗号分隔，或 "off"）
    quiet_hours: str = ""  # 夜间免打扰时段（"" 跟随早晚汇总、"off" 关闭、或 "HH:MM-HH:MM"）
    auto_upgrade: str = ""  # 定时自动升级时间（"" 关闭，或 "HH:MM"）
    # 夜间自动推进 (core/night_auto_advance.py): minutes a question card that allows it waits in the quiet hours before it goes on
    # with its recommended options; 0 the owner turned it off, None never set (off, and not written: a later default reaches
    # him, ``to_json``).
    night_auto_advance: int | None = None
    # 托管模式 (core/night_auto_advance.py ``mode``): AUTONOMY_MODES; None never set, read from ``night_auto_advance`` as a file
    # from before it says (on: 夜间托管, else 严格手动). Written whole by the page's mode row (``switch``), which keeps
    # ``night_auto_advance`` in step (0 unless the night part is on) so an older release reading the file does what it says.
    autonomy_mode: str | None = None
    # 忙碌托管 while ``autonomy_mode`` is busy: on from ``busy_since`` until ``busy_until`` (epoch seconds), then back to
    # ``busy_return_mode`` (the Bridge's watcher writes it, app/panels/night_auto_advance.py). Written only while busy.
    busy_until: float = 0.0
    busy_since: float = 0.0
    busy_return_mode: str = "manual"
    busy_wait_minutes: int | None = None  # 忙碌托管's wait; None never set (night_auto_advance.BUSY_WAIT_DEFAULT).
    max_per_topic: int | None = None  # MAX_PER_TOPIC; None never set (night_auto_advance.MAX_PER_TOPIC_DEFAULT).
    council: CouncilDefaults = CouncilDefaults()  # 多模型讨论室 defaults (CouncilDefaults); saved as ``council``.
    # Retired: main-thread.json's desk_topics opened front-desk topics in older releases, frozen since
    # (core/migrate.py desk-retire). It is no longer read, so every topic the butler
    #  opens is a 话题区; a file that says true gets one warning line at the Bridge's start
    # (``desk_topics_left``), and ``save`` keeps the value it has for an older release. Not a field: no one can set it.

    @property
    def butler_harness(self) -> str:
        """``harness``, or Claude Code: what the file says, knowing nothing of what is enabled. The Harness the butler runs
        on is app/butler_harness.py's (name_of, chosen), which fills an empty one from the enabled Harnesses."""
        return self.harness or contract.HARNESS

    def note(self, workspace: str) -> str:
        return dict(self.workspace_notes).get(workspace, "")


def _text(value, default=""):
    return value.strip() if isinstance(value, str) else default


def _council_from_json(raw) -> CouncilDefaults:
    if not isinstance(raw, dict):
        return CouncilDefaults()
    preset = _text(raw.get("preset")).lower()
    mode = _text(raw.get("mode")).lower()
    raw_models = raw.get("models")
    models: list[str] = []
    if isinstance(raw_models, (list, tuple)):
        seen: set[str] = set()
        for item in raw_models:
            key = _text(item)
            if not key or key.lower() == "auto" or key in seen:
                continue
            seen.add(key)
            models.append(key)
            if len(models) >= COUNCIL_MAX_MODELS:
                break
    raw_timeout = raw.get("timeout")
    timeout = (
        raw_timeout
        if type(raw_timeout) is int and COUNCIL_TIMEOUT_MIN <= raw_timeout <= COUNCIL_TIMEOUT_MAX
        else 0
    )
    return CouncilDefaults(
        preset=preset if preset in COUNCIL_PRESETS else "",
        mode=mode if mode in COUNCIL_MODES else "",
        models=tuple(models),
        timeout=timeout,
    )


def _choice(row):
    """(harness, model, effort) of a settings section ``row``; all "" when its Harness is retired (core/roster.py
    RETIRED: Pi, chosen before it went), so the Bridge picks as if none were chosen instead of a Harness it has no more."""
    harness = _text(row.get("harness"))
    if harness in RETIRED:
        return "", "", ""
    return harness, _text(row.get("model")), _text(row.get("effort"))


def from_json(data) -> Settings:
    data = data if isinstance(data, dict) else {}
    base, topic = Settings(), data.get("topic_defaults") if isinstance(data.get("topic_defaults"), dict) else {}
    run_mode = _text(topic.get("run_mode"), "direct")
    compact = data.get("compact_tokens")
    notes = data.get("workspace_notes")
    assist = data.get("assist") if isinstance(data.get("assist"), dict) else {}
    fallback = data.get("fallback") if isinstance(data.get("fallback"), dict) else {}
    fb_harness, fb_model, fb_effort = _choice(fallback)
    harness, model, effort = _choice(data)
    digest = parse_digest_times(data.get("digest_times"))
    quiet = parse_quiet_hours(data.get("quiet_hours"))
    auto = parse_auto_upgrade(data.get("auto_upgrade"))
    night = parse_night_auto_advance(data.get("night_auto_advance")) if "night_auto_advance" in data else None
    busy = parse_autonomy_mode(data.get("autonomy_mode")) == "busy"
    return Settings(
        harness=harness, model=model, effort=effort, model_harness=_text(data.get("model_harness")) if model else "",
        workspace=_text(data.get("workspace")),
        compact_tokens=compact if type(compact) is int and compact >= 0 else base.compact_tokens,
        topic_defaults=TopicDefaults(
            **dict(zip(("harness", "model", "effort"), _choice(topic))),
            run_mode=run_mode if run_mode in RUN_MODES else "direct",
            workspace=_text(topic.get("workspace"))),
        workspace_notes=tuple((str(k), str(v)) for k, v in notes.items() if isinstance(v, str))
        if isinstance(notes, dict) else (),
        subagents=data["subagents"] if data.get("subagents") in SUBAGENTS else base.subagents,
        reply_doc=data["reply_doc"] if data.get("reply_doc") in REPLY_DOCS else base.reply_doc,
        # Not through _choice: a retired Harness named here stays named (the calls say it is gone), never 自动.
        assist=AssistChoice(harness=_text(assist.get("harness")), off=assist.get("off") is True,
                            **({"model": _text(assist.get("model")), "effort": _text(assist.get("effort"))}
                               if _text(assist.get("harness")) else {})),
        fallback=FallbackChoice(harness=fb_harness, model=fb_model if fb_harness else "",
                                effort=fb_effort if fb_harness else ""),
        worker_failover=worker_failover_of(data.get("worker_failover")),
        digest_times=digest if digest is not None else base.digest_times,
        quiet_hours=quiet if quiet is not None else base.quiet_hours,
        auto_upgrade=auto if auto is not None else base.auto_upgrade,
        night_auto_advance=night,
        autonomy_mode=parse_autonomy_mode(data.get("autonomy_mode")),
        busy_until=_epoch(data.get("busy_until")) if busy else 0.0,
        busy_since=_epoch(data.get("busy_since")) if busy else 0.0,
        busy_return_mode=data["busy_return_mode"] if busy and data.get("busy_return_mode") in BUSY_RETURN_MODES
        else base.busy_return_mode,
        busy_wait_minutes=parse_busy_wait(data.get("busy_wait_minutes")),
        max_per_topic=parse_max_per_topic(data.get("max_per_topic")),
        council=_council_from_json(data.get("council")))


def to_json(settings: Settings) -> dict:
    data = dataclasses.asdict(settings)
    data.update(schema_version=SCHEMA, workspace_notes=dict(settings.workspace_notes))
    if not data.get("model_harness"):
        data.pop("model_harness", None)  # Written only when it says something: a file stays as an older release wrote it.
    if not settings.fallback.harness:
        data.pop("fallback", None)  # Omitted when disabled so existing configs stay unchanged.
    if settings.worker_failover == WorkerFailover():
        data.pop("worker_failover", None)  # Never set or all off: the file stays as an older release wrote it.
    else:
        pool = settings.worker_failover
        data["worker_failover"] = {"enabled": pool.enabled, "on_refusal": pool.on_refusal,
                                   "rules": worker_rules_json(pool.rules)}
    if settings.night_auto_advance is None:
        data.pop("night_auto_advance", None)  # Never set: the file keeps no default of its own (off now).
    for key in ("autonomy_mode", "busy_wait_minutes", "max_per_topic"):
        if data.get(key) is None:
            data.pop(key, None)  # Never set: a later default reaches the owner.
    if settings.autonomy_mode != "busy":
        for key in ("busy_until", "busy_since", "busy_return_mode"):
            data.pop(key, None)  # 忙碌托管's own, only while it is on.
    if settings.council == CouncilDefaults():
        data.pop("council", None)
    else:
        c = settings.council
        data["council"] = {
            **({"preset": c.preset} if c.preset else {}),
            **({"mode": c.mode} if c.mode else {}),
            **({"models": list(c.models)} if c.models else {}),
            **({"timeout": c.timeout} if c.timeout else {}),
        }
    return data


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def load(state_dir) -> Settings:
    return from_json(read_object(path(state_dir)))


# The Bridge's start logs it once when main-thread.json still says desk_topics true (app/unified.py).
DESK_TOPICS_RETIRED = ("warning: main-thread.json desk_topics is retired and read as false: topics the "
                       "main thread opens hang under the owner's question; old front-desk topics are frozen (core/migrate.py desk-retire)")


def desk_topics_left(state_dir) -> bool:
    """Whether main-thread.json still says desk_topics true, which no longer counts (no Settings field reads it): the
    Bridge logs a warning line at its start (app/unified.py). Never raises."""
    try:
        return read_object(path(state_dir)).get("desk_topics") is True
    except Exception:  # noqa: BLE001 - nothing to warn of
        return False


# What a write of the settings says when the file is there but cannot be read now (core/state.py Unreadable: nothing is
# written, so a network disk's passing error never resets them to the defaults). The web page's 设置 shows it.
UNREADABLE = "设置文件暂时读不出，未改动：稍后再试"


def _for_write(state_dir) -> dict:
    """What main-thread.json holds, read under the caller's lock for a write: {} without a file; Unreadable when it is
    there and cannot be read (the write is refused)."""
    return read_for_write(path(state_dir))


# Keys of retired settings no Settings field reads, written back as the file has them so an older release goes on
# reading what it wrote: desk_topics (front-desk topics), review (独立复核's model), redaction (敏感词脱敏 of the butler),
# the private chat mode (``mode``, and ``enabled`` an older release wrote beside it) and 专项负责人 (``lead``: a lead runs on
# the butler's, T982).
KEPT = ("desk_topics", "review", "redaction", "mode", "enabled", "lead")
KEPT_TOPIC = ("redaction",)  # The same inside topic_defaults (敏感词脱敏 of the topics it opens).


def _topic_kept(out: dict, data: dict) -> dict:
    """``out`` with the KEPT_TOPIC keys of ``data``'s topic_defaults put back into its own (rewritten whole)."""
    old = data.get("topic_defaults")
    if isinstance(old, dict) and isinstance(out.get("topic_defaults"), dict):
        out = {**out, "topic_defaults": {**{key: old[key] for key in KEPT_TOPIC if key in old}, **out["topic_defaults"]}}
    return out


def _write(state_dir, settings: Settings, data: dict) -> None:
    """``settings`` written, under the caller's lock, with the KEPT keys as the file has them (``data``, read by
    ``_for_write``; not Settings fields): an older release goes on reading what it wrote."""
    kept = {key: value for key, value in data.items() if key in KEPT}
    write_json(path(state_dir), _topic_kept({**kept, **to_json(settings)}, data), ensure_ascii=False, indent=1)


# Called after every write of the settings with (state directory, the settings before, after), outside the lock: what
# keeps something of the settings in memory (app/assist.py on_settings_changed) hears of it. A listener that raises is
# skipped.
_listeners: list = []


def listen(listener) -> None:
    """``listener(state_dir, before, after)`` after each ``save`` and ``update`` (once however often it is given)."""
    if listener not in _listeners:
        _listeners.append(listener)


def _told(state_dir, before, after) -> None:
    for listener in list(_listeners):
        try:
            listener(state_dir, before, after)
        except Exception:  # noqa: BLE001 - the write is done; a listener's trouble is its own
            pass


def save(state_dir, settings: Settings) -> None:
    """``settings`` written whole. Unreadable (nothing written) when the file is there and cannot be read now."""
    with resource_lock("main-thread-settings", str(path(state_dir))):
        data = _for_write(state_dir)
        before = from_json(data)
        _write(state_dir, settings, data)
    _told(state_dir, before, settings)


def update(state_dir, **changes) -> Settings:
    """Read, change the fields given, write; the new settings. One writer at a time (the web page's 设置). Unreadable
    (nothing written: the fields not given would go back to their defaults) when the file is there and cannot be read now."""
    with resource_lock("main-thread-settings", str(path(state_dir))):
        data = _for_write(state_dir)
        before = from_json(data)
        settings = dataclasses.replace(before, **changes)
        _write(state_dir, settings, data)
    _told(state_dir, before, settings)
    return settings


def revise(state_dir, decide) -> Settings | None:
    """Read, ``decide(settings)`` the fields to change, write them: the new settings; None when ``decide`` changed nothing
    (nothing written). Under the same lock as ``update``, so a change that depends on what the file says now (忙碌托管 over,
    app/panels/night_auto_advance.py) never writes over a change the page made in between. Unreadable as ``update``."""
    with resource_lock("main-thread-settings", str(path(state_dir))):
        data = _for_write(state_dir)
        before = from_json(data)
        changes = decide(before)
        if not changes:
            return None
        settings = dataclasses.replace(before, **changes)
        _write(state_dir, settings, data)
    _told(state_dir, before, settings)
    return settings


def preset_harness(state_dir, harness) -> bool:
    """The butler's Harness written into a settings file that names none yet, the rest of the file left as it is: what
    ./install does for a new service where Claude Code did not answer and this Harness did (service/installer.py
    butler_preset, docs/install.md 没有 Claude Code 时). A file that names a Harness (the owner chose it on the 设置 card) stays as it is. Whether it was written."""
    with resource_lock("main-thread-settings", str(path(state_dir))):
        data = _for_write(state_dir)
        if _text(data.get("harness")):
            return False
        write_json(path(state_dir), {**data, "harness": harness}, ensure_ascii=False, indent=1)
    _told(state_dir, None, None)
    return True
