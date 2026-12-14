"""The butler's settings (docs/butler.md): <state>/main-thread.json. Only the owner changes them, on the
settings card (app/butler_panel.py); the butler cannot change its own. A missing or bad field reads as
its default, so an older or hand-edited file still loads. The private chat mode (``enabled``) is read through
core/butler.py ``agent_mode``, the one rule every process (task runners, the MCP server) shares.

A topic the butler opens always starts at once (its only wait is a worktree's launch card). The settings 直接开工
(``start``) and 记住的工作区 (``trusted``) that decided it are retired (docs/legacy.md): a file that still has them
loads, they are not read and not written back.
"""
from __future__ import annotations

import dataclasses
import re
import unicodedata
from pathlib import Path

from covey.core import butler as contract
from covey.core.locks import resource_lock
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
AUTO_FALLBACK_MAX_RETRIES = 10

STEWARD_STYLES = {
    "": ("标准幕僚长", "守住承诺，查实证据；可逆的事自主协调，触及红线先请示。"),
    "库克": ("库克 · 严核交付", "盯跨线瓶颈和终态证据，只问卡点、证据和解决时间，不干预单线实现。"),
    "肖特韦尔": ("肖特韦尔 · 多线护航", "多条高风险研发线并行时守住各自承诺，稳妥收尾，冲突前摆清利害。"),
    "格鲁夫": ("格鲁夫 · 抓瓶颈提效", "优先解决对全局影响最大的瓶颈，尽早报坏消息，不粉饰进度，不做形式工作。"),
    "贝索斯": ("贝索斯 · 双向门决策", "区分可逆和不可逆决策，前者直接协调，后者请示，用书面事实和终态指标说话。"),
    "芒格": ("芒格 · 反向挑刺", "从失败路径和反面代价倒推，找盲区，拦下伪需求和不必要的扩张。"),
    "荀彧": ("荀彧 · 中枢守界", "统筹跨线衔接和现有资源，不抢一线指挥权，触及原则红线直言请示。"),
    "张良": ("张良 · 极简决断", "平时静默，只在关键拐点直说症结和最优解。"),
}


@dataclasses.dataclass(frozen=True)
class StewardProfile:
    """与模型选择分开更新，落盘时共用 steward 段。"""
    name: str = ""
    persona: str = ""
    traits: str = ""

    @property
    def title(self) -> str:
        return self.name or "幕僚长"

    @property
    def style(self) -> tuple[str, str]:
        return STEWARD_STYLES[self.persona]


def steward_profile(name, persona, traits, *, loading=False) -> StewardProfile:
    """网页拒绝错误字段；读取手改或旧配置时仅还原无效的那一项。"""
    if not loading and not all(isinstance(v, str) for v in (name, persona, traits)):
        raise ValueError("称呼、行事风格和补充特性都应为文字。")
    name = _text(name)
    if name == "幕僚长":
        name = ""
    # 称呼会进入授权口令，不能让“先别跟进”等原本的非指令变成授权。
    if name and (not re.fullmatch(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,12}", name)
                 or re.search(r"管家|负责人|专项|话题|幕僚长|主人|跟进|交办|暂停|暂缓|讨论|取消|停止|"
                              r"[不别勿否吗谁]|可以|如何|怎么|何时|问问|建议|如果|假如|稍后|晚点|回头|"
                              r"无需|无须|还没|尚未|没有|禁止|拒绝|放弃|撤销|中止|终止|切莫|"
                              r"待会|之后|以后|明天|下周|已经|正在|考虑|试试|评估|可能|也许|或许|"
                              r"你先|想问|咱再|^(?:请|让|先|暂|等|再|莫[要让再])", name)):
        if not loading:
            raise ValueError("称呼请用 2 至 12 个连续汉字，不能用角色名、指令或有歧义的说法（如「明天」「试试」）。")
        name = ""
    persona = _text(persona)
    if persona not in STEWARD_STYLES:
        if not loading:
            raise ValueError("请选择列表中的行事风格。")
        persona = ""
    traits = "".join(c for c in " ".join(_text(traits).splitlines()) if not unicodedata.category(c).startswith("C")).strip()
    if len(traits) > 300:
        if not loading:
            raise ValueError("补充特性最多三百字。")
        traits = ""
    return StewardProfile(name, persona, traits)


@dataclasses.dataclass(frozen=True)
class TopicDefaults:
    """What a topic the butler opens runs with when the call does not say: "" is the Bridge's own default."""
    harness: str = ""  # A Harness name (core/roster.py NAMES); "" the Bridge's default Harness.
    model: str = ""
    effort: str = ""
    run_mode: str = "direct"
    redaction: bool = False
    workspace: str = ""  # "" the butler picks one; else always this workspace.


@dataclasses.dataclass(frozen=True)
class ReviewModel:
    """What 独立复核 (app/review.py) runs on, set on the 设置 card's 模型 page: "" harness picks by itself (another
    vendor's model first, the chat's most used); else this Harness's ``model`` with ``effort`` while it can (usable now,
    on the menu, redacting where the reviewed topic redacts), the pick otherwise."""
    harness: str = ""
    model: str = ""
    effort: str = ""


@dataclasses.dataclass(frozen=True)
class LeadModel:
    """What a new project's lead (core/projects.py, COVEY_PROJECTS=1) runs on, set on the 设置 card's 配置, 专项负责人: ""
    harness follows the butler (its Harness, model and budget as they are when the project is made); else this Harness's
    ``model`` with ``effort`` while it can run a lead (enabled, takes the Bridge's tools, and redacts where the butler
    does), the butler's otherwise (app/lead_harness.py). A lead that is there keeps its own: 换配置 on the 专项卡 changes it."""
    harness: str = ""
    model: str = ""
    effort: str = ""


@dataclasses.dataclass(frozen=True)
class CouncilDefaults:
    """Default form, invited models and per-turn timeout for multi-model councils (app/model_council.py): "" / () / 0
    keeps built-in defaults (debate / chatroom / auto-pick healthy diverse models / 180s built-in timeout)."""
    preset: str = ""
    mode: str = ""
    models: tuple[str, ...] = ()
    timeout: int = 0


@dataclasses.dataclass(frozen=True)
class AutoFallbackSettings:
    """Owner-configured automatic model fallback on resource unavailability (app/auto_fallback.py).
    ``enabled=None`` means not yet explicitly saved in main-thread.json, so COVEY_AUTO_FALLBACK* env vars apply.
    When ``enabled`` is a bool, main-thread.json overrides env defaults."""
    enabled: bool | None = None
    retries: int | None = None
    harness: str = ""
    model: str = ""
    effort: str = ""


@dataclasses.dataclass(frozen=True)
class Settings:
    # The private chat mode (docs/butler.md 私聊模式): True 管家, False 纯话题, the chat's top level
    # opening topics as before. Saved as ``mode``, and as ``enabled`` for an older release.
    enabled: bool = True
    # The butler's own Harness (core/roster.py NAMES; "" follows what is enabled: Claude Code while it can run the butler,
    # else the first enabled Harness that can, app/butler_harness.py), model and budget; "" the Harness's default model. A
    # Harness named here that cannot run the butler (no Bridge tools, not enabled) is not replaced: app/butler.py says so
    # and the chat's messages open topics.
    harness: str = ""
    model: str = ""
    effort: str = ""
    # Its own turns through the term relay (core/redaction.py), from the next one: app/butler.py keep_topic
    # writes it into its topic.json, which the relay reads. Each request goes through whole, so the session goes on.
    redaction: bool = False
    workspace: str = ""  # Where the butler runs; "" the default workspace.
    compact_tokens: int = COMPACT_TOKENS  # Its context is compacted between turns past this; 0 never.
    topic_defaults: TopicDefaults = TopicDefaults()
    workspace_notes: tuple = ()  # (workspace name, one line on what it is for), in the owner's order.
    subagents: str = SUBAGENTS[0]  # SUBAGENTS.
    review: ReviewModel = ReviewModel()  # 独立复核's model (ReviewModel); saved as ``review``.
    lead: LeadModel = LeadModel()  # A new project's lead's model (LeadModel); saved as ``lead``.
    steward: LeadModel = LeadModel()  # Empty: follow the lead's choice at creation.
    steward_profile: StewardProfile = StewardProfile()
    council: CouncilDefaults = CouncilDefaults()  # 多模型讨论室 defaults (CouncilDefaults); saved as ``council``.
    auto_fallback: AutoFallbackSettings = AutoFallbackSettings()  # Resource-unavailable auto fallback override.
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


def _auto_fallback_from_json(raw) -> AutoFallbackSettings:
    if not isinstance(raw, dict):
        return AutoFallbackSettings()
    raw_enabled = raw.get("enabled")
    enabled = raw_enabled if isinstance(raw_enabled, bool) else None
    raw_retries = raw.get("retries")
    retries = raw_retries if type(raw_retries) is int and 0 <= raw_retries <= AUTO_FALLBACK_MAX_RETRIES else None
    return AutoFallbackSettings(
        enabled=enabled,
        retries=retries,
        harness=_text(raw.get("harness")).lower(),
        model=_text(raw.get("model")),
        effort=_text(raw.get("effort")),
    )


def _lead_model(value) -> LeadModel:
    if not isinstance(value, dict):
        return LeadModel()
    return LeadModel(harness=_text(value.get("harness")), model=_text(value.get("model")), effort=_text(value.get("effort")))


def from_json(data) -> Settings:
    data = data if isinstance(data, dict) else {}
    base, topic = Settings(), data.get("topic_defaults") if isinstance(data.get("topic_defaults"), dict) else {}
    run_mode = _text(topic.get("run_mode"), "direct")
    compact = data.get("compact_tokens")
    notes = data.get("workspace_notes")
    review = data.get("review") if isinstance(data.get("review"), dict) else {}
    steward = data.get("steward") if isinstance(data.get("steward"), dict) else {}
    return Settings(
        enabled=contract.agent_mode(data),
        harness=_text(data.get("harness")),
        model=_text(data.get("model")), effort=_text(data.get("effort")), redaction=data.get("redaction") is True,
        workspace=_text(data.get("workspace")),
        compact_tokens=compact if type(compact) is int and compact >= 0 else base.compact_tokens,
        topic_defaults=TopicDefaults(
            harness=_text(topic.get("harness")), model=_text(topic.get("model")), effort=_text(topic.get("effort")),
            run_mode=run_mode if run_mode in RUN_MODES else "direct",
            redaction=topic.get("redaction") is True, workspace=_text(topic.get("workspace"))),
        workspace_notes=tuple((str(k), str(v)) for k, v in notes.items() if isinstance(v, str))
        if isinstance(notes, dict) else (),
        subagents=data["subagents"] if data.get("subagents") in SUBAGENTS else base.subagents,
        review=ReviewModel(harness=_text(review.get("harness")), model=_text(review.get("model")),
                           effort=_text(review.get("effort"))),
        lead=_lead_model(data.get("lead")), steward=_lead_model(steward),
        steward_profile=steward_profile(steward.get("name"), steward.get("persona"), steward.get("traits"), loading=True),
        council=_council_from_json(data.get("council")),
        auto_fallback=_auto_fallback_from_json(data.get("auto_fallback")))


def to_json(settings: Settings) -> dict:
    data = dataclasses.asdict(settings)
    data["steward"].update({k: v for k, v in data.pop("steward_profile").items() if v})
    data.update(schema_version=SCHEMA, mode=contract.AGENT if settings.enabled else contract.TOPICS,
                workspace_notes=dict(settings.workspace_notes),
                council={
                    "preset": settings.council.preset,
                    "mode": settings.council.mode,
                    "models": list(settings.council.models),
                    "timeout": settings.council.timeout,
                })
    fb = settings.auto_fallback
    if fb.enabled is None and fb.retries is None and not (fb.harness or fb.model or fb.effort):
        data.pop("auto_fallback", None)
    else:
        data["auto_fallback"] = {
            "enabled": fb.enabled,
            "retries": fb.retries,
            "harness": fb.harness,
            "model": fb.model,
            "effort": fb.effort,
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
# written, so a network disk's passing error never resets them to the defaults). The settings card and the web page show it.
UNREADABLE = "设置文件暂时读不出，未改动：稍后再试"


def _for_write(state_dir) -> dict:
    """What main-thread.json holds, read under the caller's lock for a write: {} without a file; Unreadable when it is
    there and cannot be read (the write is refused)."""
    return read_for_write(path(state_dir))


def _write(state_dir, settings: Settings, data: dict) -> None:
    """``settings`` written, under the caller's lock, with desk_topics as the file has it (``data``, read by ``_for_write``;
    not a Settings field): an older release goes on reading what it wrote."""
    kept = {key: value for key, value in data.items() if key == "desk_topics"}
    write_json(path(state_dir), {**kept, **to_json(settings)}, ensure_ascii=False, indent=1)


def save(state_dir, settings: Settings) -> None:
    """``settings`` written whole. Unreadable (nothing written) when the file is there and cannot be read now."""
    with resource_lock("main-thread-settings", str(path(state_dir))):
        data = _for_write(state_dir)
        _write(state_dir, settings, data)
    contract.forget_mode()


def update(state_dir, **changes) -> Settings:
    """Read, change the fields given, write; the new settings. One writer at a time (the settings card). Unreadable
    (nothing written: the fields not given would go back to their defaults) when the file is there and cannot be read now."""
    with resource_lock("main-thread-settings", str(path(state_dir))):
        data = _for_write(state_dir)
        settings = dataclasses.replace(from_json(data), **changes)
        _write(state_dir, settings, data)
    contract.forget_mode()
    return settings


def merge_topic_defaults(state_dir, **fields) -> None:
    """``fields`` of topic_defaults written as they are, the rest of the file left as it is (no field it lacks, the mode
    least of all: ``settle_mode`` writes that), for a migration (core/migrate.py redaction-default)."""
    with resource_lock("main-thread-settings", str(path(state_dir))):
        data = _for_write(state_dir)
        topic = data.get("topic_defaults") if isinstance(data.get("topic_defaults"), dict) else {}
        write_json(path(state_dir), {**data, "topic_defaults": {**topic, **fields}}, ensure_ascii=False, indent=1)
    contract.forget_mode()


def preset_harness(state_dir, harness) -> bool:
    """The butler's Harness written into a settings file that names none yet, the rest of the file left as it is (no mode:
    ``settle_mode`` writes that at the Bridge's first start, 管家 for a new deployment): what ./install does for a new service
    where Claude Code did not answer and this Harness did (service/installer.py butler_preset, docs/install.md 没有 Claude
    Code 时). A file that names a Harness (the owner chose it on the 设置 card) stays as it is. Whether it was written."""
    with resource_lock("main-thread-settings", str(path(state_dir))):
        data = _for_write(state_dir)
        if _text(data.get("harness")):
            return False
        write_json(path(state_dir), {**data, "harness": harness}, ensure_ascii=False, indent=1)
    contract.forget_mode()
    return True


def _fresh(state_dir) -> bool:
    """No job and no topic yet: a new deployment's first start."""
    jobs, topics = Path(state_dir) / "jobs", Path(state_dir) / "topics"
    return not (jobs.is_dir() and any(jobs.glob("*.json"))) \
        and not (topics.is_dir() and any(p.name != "aliases" and p.is_dir() for p in topics.iterdir()))


def settle_mode(state_dir):
    """Write the private chat mode once, at the Bridge's start (core/migrate.py private-mode): 管家 for a new
    deployment, else what the settings said without one (``agent_mode``: on only with COVEY_BUTLER=1 and
    the card's 开启), so a deployment the owner had keeps its way. From then on the mode alone decides, whatever the
    switch says (but 0). The mode written, or None when the file has one already."""
    with resource_lock("main-thread-settings", str(path(state_dir))):
        data = _for_write(state_dir)
        if data.get("mode") in contract.MODES:
            return None
        settings = dataclasses.replace(from_json(data), enabled=_fresh(state_dir) or contract.agent_mode(data))
        write_json(path(state_dir), {**data, **to_json(settings)}, ensure_ascii=False, indent=1)
    contract.forget_mode()
    return contract.AGENT if settings.enabled else contract.TOPICS
