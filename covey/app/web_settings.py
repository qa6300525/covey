"""网页工作台的设置页 (docs/web.md, COVEY_WEB=1; data contract v7 ``settings``, v14 its ``terms``): the 设置 card's tabs as one item the page
draws (``snapshot``), and the few changes the page may make (``change``, app/web_ops.py's ``settings``), both through the code the card
itself draws and writes with. Nothing here is a second copy of a rule.

- What is pushed: the tabs ``hub_tabs`` shows (app/menu_panel.py): 配置 as the card has it (v22 ``config``: its sections 新话题,
  管家 unless COVEY_BUTLER=0, 独立复核 with COVEY_REVIEW=1, 专项负责人 with COVEY_PROJECTS=1 (v36 ``lead``), and 更多, all open: the
  page has no card's size), 工作区, 脱敏, 群聊, 设备 with
  COVEY_NODE_LISTEN; not 记忆, 能做什么 and 诊断, the card's alone: CARD_ONLY, each with the rows the card draws (cards/butler_panel.py ``topic_settings``, ``butler_setting_list``, ``mode_setting``, ``subagent_setting``: label, kind, the chosen option and every option offered), the workspaces with their tags and 用途
  (cards/workspace_manager.py ``list_entries``, ``tag_words``), 脱敏's figures, the topics it is on in, its two switches (app/redaction_panel.py
  ``facts``) and its terms as they are (the page edits the list, so the terms go into the page's database;
  never a stand-in), the groups with their state and 免@
  (cards/group_manager.py ``state_words``, ``free_words``; a group is named by a hash of its chat id) and the nodes' lines (app/node_panel.py
  ``facts``). ``editable`` says which rows the page may change (EDITABLE); every other row says 去飞书改 (``feishu``: the bot's applink).
- What the page may change: every row of 新话题; 管家's 供应商, 模型, 思考预算 and
  压缩阈值 (its 脱敏 and 私聊顶层的消息 are read only); a workspace's 用途; 脱敏's two switches and terms; a group's 停用 / 启用 (its 免@ is read only).
  Data contract v15: the butler's 脱敏 and 私聊顶层的消息 (每条直接开一个话题 with
  ``confirm``), 免@ set to 关闭 or 只有你 (``free``), a workspace added by its path, removed, the missing ones removed, and the 设备 and 代答
  pages (app/web_panels.py); 本周用量 as the card counts it (``usage``, the item key USAGE_KEY).
  脱敏's terms, many at once: ``terms`` (``add`` and ``remove``, the terms as written) in one ``update_config``, its receipt counts and
  never names a term (it is kept in the page's outbox).
  A row's change is the card's own (app/butler_panel.py ButlerPanel ``changes`` then core/butler_settings.py ``update``), so both write the one
  main-thread.json and the card and the page show the same; the page's receipt is the card's (``SAVED``). Only the owner: app/access.py
  ``is_owner`` of the owner the Bridge knows (the page's own check is its login).
"""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from types import SimpleNamespace

from covey.app import butler_harness
from covey.app import butler_panel as panel_rules
from covey.app.menu_panel import hub_tabs
from covey.cards import butler_panel as cards
from covey.cards.group_manager import FREE_CHOICES, KIND_WORDS, PROXY_BLOCKED, free_limit, free_mode, free_words, name_of, ordered, state_words
from covey.cards.redaction_panel import SWITCH_ROWS, TOPICS
from covey.cards.settings_hub import (ABOUT, CONFIG, DOCTOR, GROUPS, LABELS, MEMORY, NODES, PROXY, REDACTION, TOPIC,
                                      WORKSPACE)
from covey.cards.workspace_manager import list_entries, tag_words, tail
from covey.app import web_launch, web_panels
from covey.app.access import free_talk_on
from covey.core import butler, butler_settings, claude_retention, model_overrides, projects, web_sync
from covey.core.state import Unreadable
from covey.core.workspaces import add_workspace, load_config, missing_workspaces, remove_workspaces

LIMIT = 60  # The most options a row lists (the card cuts to fit its size; the page need not).
CARD_ONLY = (MEMORY, ABOUT, DOCTOR)  # The 设置 card's tabs the page's data contract has no page for: not pushed.
NAMES_SECONDS = 1800  # A group's name, as Feishu gave it, is asked again after this long.
NOTE_LENGTH = cards.NOTE_LENGTH
EDITABLE = frozenset({cards.TOPIC_HARNESS, cards.TOPIC_PROVIDER, cards.TOPIC_MODEL, cards.TOPIC_EFFORT, cards.TOPIC_RUN_MODE,
                      cards.TOPIC_REDACTION, cards.TOPIC_WORKSPACE, cards.SUBAGENTS,
                      cards.HARNESS, cards.PROVIDER, cards.MODEL, cards.EFFORT, cards.COMPACT, cards.REDACTION, cards.SPACE,
                      cards.MODE, cards.REVIEW_HARNESS, cards.REVIEW_PROVIDER, cards.REVIEW_MODEL, cards.REVIEW_EFFORT,
                      cards.LEAD_HARNESS, cards.LEAD_PROVIDER, cards.LEAD_MODEL, cards.LEAD_EFFORT,
                      cards.STEWARD_HARNESS, cards.STEWARD_PROVIDER, cards.STEWARD_MODEL, cards.STEWARD_EFFORT})
BUTLER_KINDS = frozenset({cards.HARNESS, cards.PROVIDER, cards.MODEL, cards.EFFORT, cards.COMPACT, cards.REDACTION,
                          cards.SPACE})
CHANGES = ("row", "untrust", "note", "redaction", "terms", "group", "free", "workspace_add", "workspace_remove", "workspace_prune",
           "node_add", "node_remove", "refresh", "proxy", "probe_model", "model_pricing", "council", "lane_quiet",
           "auto_fallback", "steward_profile")  # payload["what"].
PROXY_TAB, PROXY_LABEL = "proxy", "代答"  # The bot menu's own 代答 card, a tab of the page's 设置 (not of the card's).
FREE_ON_PAGE = ("", "owner")  # 免@ the page may set: only ever tighter; 你和选中的人 and 群里所有人 stay on the card.
MODE_TOPICS = "topics"  # cards/butler_panel.py MODE_CHOICES: 每条直接开一个话题, saved only with ``confirm`` (the card's 确定改).
APPLINK = "https://applink.feishu.cn/client/bot/open?appId="
OWNER_ONLY = "只有机器人主人能改设置"
GONE = "这个选项已不可用，页面会按最新设置重画"
READ_ONLY = "这一项网页上只读，请到飞书设置卡上改"
TERMS_SHAPE = "词表改动的格式不对，页面会按最新词表重画"
TERMS_UNREADABLE = "词表读不出来，请到飞书设置卡上看"


def web_tabs() -> list:
    """The 设置 card's tabs (hub_tabs) as the page has them: the card's own tabs (CARD_ONLY) left out."""
    return [tab for tab in hub_tabs() if tab not in CARD_ONLY]


def group_key(chat_id) -> str:
    """How the page names a group: no chat id leaves the machine."""
    return hashlib.sha256(str(chat_id).encode()).hexdigest()[:16]


def row(setting, editable=False, follow="") -> dict:
    """A cards/launch_config.py Setting as the page reads it."""
    options = [{"value": str(value), "text": str(text)} for value, text in setting.options]
    return {"key": setting.key, "kind": setting.kind, "label": setting.label, "current": str(setting.current),
            "text": setting.text, "options": options, "editable": bool(editable and setting.kind in EDITABLE)}


def rows_of(settings_) -> list:
    """``settings_`` as the page's rows, in the order of the card's lines, each with its ``line`` (1, 2, ...: the rows the
    card draws side by side, cards/butler_panel.py ``lines``): the page may lay a line out as it likes."""
    return [{**row(each, True), "line": number} for number, line in enumerate(cards.lines(settings_), 1) for each in line]


def _update_settings(state_dir, changes) -> None:
    """core/butler_settings.py ``update`` of ``changes``; ValueError (the page's receipt) when the settings file is there
    and cannot be read now: nothing written, never the defaults over it (W1-F)."""
    try:
        butler_settings.update(state_dir, **changes)
    except Unreadable:
        raise ValueError(butler_settings.UNREADABLE) from None


class WebSettings:
    """The 设置 card's tabs for the page (``snapshot``) and the page's changes (``change``). ``env``: app/butler_env.py ButlerEnv, whose
    ``settings`` is the 设置 card (app/settings_hub.py SettingsHub: its panels draw and write)."""

    def __init__(self, env, web_terminal=None) -> None:
        self.env = env
        self.web_terminal = web_terminal
        self.names = {}  # chat id -> (name, when asked)
        self._usage_cache = None  # (cached_now, store_version, quota_flag, result_dict)

    @property
    def hub(self):
        return getattr(self.env, "settings", None)

    def apps(self) -> dict:
        """The Bridge's Harness apps by name ({} without them)."""
        return getattr(getattr(self.env, "topics", None), "apps", {}) or {}

    def context(self):
        """The Bridge's default Harness's context (state_dir, profile, default_workdir), as a panel's click gets one."""
        topics = self.env.topics
        apps = getattr(topics, "apps", {}) or {}
        app = apps.get(getattr(topics, "default", "")) or next(iter(apps.values()), None)
        base = getattr(getattr(app, "harness", None), "context", None)
        return SimpleNamespace(state_dir=Path(self.env.state_dir), profile=getattr(base, "profile", None) or self.env.profile,
                               default_workdir=getattr(base, "default_workdir", None))

    def stamps(self) -> tuple:
        """The settings files' mtimes, including model catalogs refreshed by the Harnesses."""
        from covey.core.workspaces import config_path
        state = Path(self.env.state_dir)
        out = []
        from covey.core.redaction import config_path as terms_path
        from covey.app.web_panels import joins_path
        catalogs = (state / "launch-models" / f"{name}.json" for name in self.apps())
        override_paths = (
            state / "native-models" / model_overrides.OVERRIDE_CACHE_FILE,
            claude_retention.settings_path(),
        )
        for path in (butler_settings.path(state), config_path(state), terms_path(state), joins_path(state), *catalogs, *override_paths):
            try:
                out.append(path.stat().st_mtime_ns)
            except OSError:
                out.append(0)
        out.append(tuple(sorted(model_overrides.extract_model_override_env(os.environ).items())))
        health_dir = state / "backend-health"
        try:
            health_stamp = max((p.stat().st_mtime_ns for p in health_dir.glob("*.json")), default=0) if health_dir.is_dir() else 0
        except OSError:
            health_stamp = 0
        out.append(health_stamp)
        from covey.app import auto_fallback, web_quota
        from covey.core import lanes, loops, model_pricing, project_memory
        from covey.core.redaction import stats_path as turns_path
        out.append(web_quota.stamp())
        out.append(model_pricing.stamp(state))
        out.append(lanes.stamp(state))
        out.append(project_memory.waterline_stamp(state))
        out.append(tuple(
            (row["name"], row["consecutive_failures"], row["backoff_seconds"], row["last_error"])
            for row in loops.degraded_workers(self.env.runtime)
        ))
        # Monitor groups, nodes, proxy, auto_fallback, and redaction turns so Feishu/runtime changes refresh the page promptly.
        def _dir_stamp(folder: Path, pattern: str = "*.json") -> tuple:
            try:
                if not folder.is_dir():
                    return (0, 0)
                files = list(folder.glob(pattern))
                return (len(files), max((p.stat().st_mtime_ns for p in files), default=0))
            except OSError:
                return (0, 0)
        out.append(_dir_stamp(state / "groups"))
        nodes_dir = state / "nodes"
        node_mtimes = []
        try:
            if nodes_dir.is_dir():
                for p in (nodes_dir / "registry.json", *nodes_dir.glob("*/link.json"), *nodes_dir.glob("*/latest.json")):
                    try:
                        node_mtimes.append(p.stat().st_mtime_ns)
                    except OSError:
                        pass
        except OSError:
            pass
        out.append((len(node_mtimes), max(node_mtimes, default=0)))
        proxy_dir = state / "proxy"
        try:
            proxy_cfg_mtime = (proxy_dir / "settings.json").stat().st_mtime_ns
        except OSError:
            proxy_cfg_mtime = 0
        proxy_panel = self.proxy_panel()
        login_seen = getattr(getattr(getattr(proxy_panel, "proxy", None), "web_login", None), "login_seen", None)
        out.append((proxy_cfg_mtime, _dir_stamp(proxy_dir / "contacts"), bool(login_seen and login_seen[0])))
        fb = auto_fallback.settings_status(state)
        out.append((fb["enabled"], fb["retries"], fb["harness"], fb["model"], fb["effort"], fb.get("source")))
        try:
            out.append(turns_path(state).stat().st_mtime_ns)
        except OSError:
            out.append(0)
        term_cfg = self.web_terminal.config() if self.web_terminal is not None else None
        out.append((bool(term_cfg), term_cfg.ws_url if term_cfg else ""))
        return tuple(out)

    # -- the snapshot ------------------------------------------------------------------------------------------------------------

    def snapshot(self, chat, now=None) -> dict:
        """The item's data: {tabs: [{key, label}], feishu, <tab key>: what it shows}."""
        now = time.time() if now is None else now
        ctx = self.context()
        tabs = web_tabs()
        settings = butler_harness.drawn(butler_settings.load(ctx.state_dir), self.apps())  # Never saved.
        choices = self.choices(ctx)
        labels = {**LABELS, PROXY_TAB: PROXY_LABEL}
        tabs = [*tabs, *([PROXY_TAB] if self.proxy_panel() is not None else [])]
        # ``ops``: the page's operations this Covey does (core/web_sync.py KINDS, data contract v34), so a page shows a button only
        # for what is done (收尾、停止 of a project, 不对 on a memory line) and an older Covey's page stays as it was.
        from covey.app import auto_fallback
        from covey.core import lanes, loops, project_memory
        term_cap = self.web_terminal.capability(ctx) if self.web_terminal is not None else None
        ops = [
            k for k in web_sync.KINDS
            if (k != "project_lane" or lanes.enabled())
            and (k != "terminal_ticket" or term_cap is not None)
        ]
        degraded = loops.degraded_workers(self.env.runtime)
        memory_health = None
        try:
            diag = project_memory.diagnose_waterline(ctx.state_dir, now=now)
            if diag.get("scanned"):
                memory_health = diag
        except Exception as exc:  # noqa: BLE001 - diagnostics never break settings snapshot
            self.env.runtime.log(f"web settings project_memory_health unreadable: {type(exc).__name__}")
        fallback_status = auto_fallback.settings_status(ctx.state_dir)
        data = {
            "tabs": [{"key": tab, "label": labels[tab]} for tab in tabs],
            "feishu": self.feishu(),
            "ops": ops,
            "auto_fallback": fallback_status,
            **({"capabilities": {"terminal": term_cap}} if term_cap is not None else {}),
            **({"worker_health": degraded} if degraded else {}),
            **({"project_memory_health": memory_health} if memory_health else {}),
        }
        build = {CONFIG: lambda: self.config(ctx, settings, choices, chat),
                 WORKSPACE: lambda: self.workspaces(ctx, settings), REDACTION: lambda: self.redaction(ctx),
                 GROUPS: lambda: self.groups(ctx, now), NODES: lambda: self.nodes(ctx),
                 PROXY_TAB: lambda: web_panels.proxy_tab(ctx, self.proxy_panel(), row, LIMIT)}
        try:  # 开新话题's choices for the page's chat box (data contract v17), not a tab.
            data["launch"] = web_launch.catalog(self.env, ctx, chat)
        except Exception as exc:  # noqa: BLE001 - the rest of the settings go on
            self.env.runtime.log(f"web settings launch unreadable: {type(exc).__name__}")
        for tab in tabs:
            try:
                data[tab] = build[tab]()
            except Exception as exc:  # noqa: BLE001 - one tab that cannot be read leaves the others
                self.env.runtime.log(f"web settings tab {tab} unreadable: {type(exc).__name__}")
                data[tab] = {"error": "这一页现在读不出来，请到飞书设置卡上看"}
        return data

    def feishu(self) -> str:
        app_id = str(getattr(self.env.runtime.access, "app_id", "") or "")
        return APPLINK + app_id if app_id else ""

    def choices(self, ctx):
        from covey.app.launch_models import available_models
        return available_models(self.env.topics, ctx)

    def panel(self):
        return self.hub.panel(TOPIC)

    def proxy_panel(self):
        """The 代答 card's panel (app/proxy_panel.py) when this deployment has a sender, else None."""
        from covey.app.proxy_send import available
        if not available():
            return None
        try:
            return self.hub.panel(PROXY)
        except KeyError:
            return None

    def usage(self, now=None) -> dict:
        """本周用量 as the bot menu's card counts it (app/weekly_usage.py ``summarize`` over the job records of the window), for the
        page's own 本周用量 (the page summed its pushed turns, 8.41B against the card's 9.43B); ``history`` (v26): the same count by
        local day and the page's ranges, for its 用量 page (weekly_usage.py ``history``)."""
        from covey.app import web_quota, weekly_usage
        from covey.core import model_pricing
        from covey.core.jobs import jobs_dir, select_job_records
        from covey.core.state import epoch_seconds
        from covey.core.store import directory_store
        now = time.time() if now is None else now
        state = Path(self.env.state_dir)
        quota_on = web_quota.config_path().is_file()
        pricing_stamp = model_pricing.stamp(state)
        jstore = directory_store(jobs_dir(state))
        jstore.count()  # Cheap index catch-up so version reflects recent writes.
        ver = jstore.version
        local_day = time.localtime(now)[:3]
        cache_key = (ver, quota_on, pricing_stamp, local_day)
        cached = self._usage_cache
        if (cached is not None and cached[1] == cache_key
                and 0.0 <= (now - cached[0]) < 300.0):
            return {**cached[2], "at": now}
        since = now - weekly_usage.WINDOW_DAYS * 86400
        titles = {name: harness.spec.title for name, harness in (getattr(self.env.topics, "harnesses", {}) or {}).items()}

        def _recent(fields):
            at = epoch_seconds(fields.get("updated_at"))
            return at is None or at >= since

        narrow = _recent if jstore.carries("updated_at") else None
        records = select_job_records(state, lambda r: (weekly_usage.created_at(r) or 0) >= since,
                                     narrow=narrow, readonly=True)
        found = weekly_usage.summarize(records, now, titles, state_dir=state)
        result = {**found, "outcomes": dict(found["outcomes"]), "ended": dict(found["ended"]), "at": now,
                  "history": weekly_usage.history(state, now, titles),
                  **({"resource_quota_enabled": True} if quota_on else {})}
        self._usage_cache = (now, cache_key, result)
        return {**result}

    def config(self, ctx, settings, choices, chat) -> dict:
        """配置 (v22), as the card's page (cards/butler_panel.py config_page) with every section open: ``topic`` (新话题), ``main``
        (管家, unless COVEY_BUTLER=0), ``review`` (独立复核, with COVEY_REVIEW=1), ``lead`` (专项负责人, with COVEY_PROJECTS=1, v36),
        each with its ``title``; under 更多 (``more``) 子 Agent; ``summary`` the card's title bar."""
        from covey.app import review
        on = butler.available() and settings.enabled
        found = {"summary": cards.config_subtitle(settings, choices, on, review.enabled(), butler.available(),
                                                  projects.enabled()),
                 "topic": {"title": cards.SECTIONS[cards.TOPIC_PART], **self.topic(ctx, settings, choices, chat)}}
        if butler.available():
            found["main"] = {"title": cards.SECTIONS[cards.BUTLER_PART], **self.butler(ctx, settings, choices)}
        if review.enabled():
            found["review"] = {"title": cards.SECTIONS[cards.REVIEW_PART], "note": cards.REVIEW_NOTE,
                               "rows": rows_of(cards.review_setting_list(settings, choices, LIMIT))}
        if projects.enabled():
            found["lead"] = {"title": cards.SECTIONS[cards.LEAD_PART], "note": cards.LEAD_NOTE,
                             "rows": rows_of(cards.lead_setting_list(settings, choices, LIMIT))}
            profile = settings.steward_profile
            found["steward"] = {
                "title": cards.SECTIONS[cards.STEWARD_PART], "note": cards.STEWARD_NOTE,
                "rows": rows_of(cards.lead_setting_list(settings, choices, LIMIT, steward=True)),
                "name": profile.name, "persona": profile.persona, "traits": profile.traits,
                "styles": [{"value": key, "text": label, "hint": hint}
                           for key, (label, hint) in butler_settings.STEWARD_STYLES.items()],
            }
        found["council"] = self.council(settings)
        from covey.core import lanes, placement
        if lanes.enabled():
            found["lane_quiet"] = lanes.load_config(ctx.state_dir, feishu_default=placement.feishu_quiet_env())
        overrides = self.model_overrides_view(ctx)
        return {**found,
                **({"model_overrides": overrides} if overrides is not None else {}),
                "more": rows_of([cards.subagent_setting(settings)]), "more_note": cards.SUBAGENT_NOTE,
                "locked": cards.LOCKED if on else ""}

    def model_overrides_view(self, ctx) -> dict | None:
        """Read-only report of external Claude model pins for the web Settings Model tab; None when clean."""
        if "claude" not in self.apps():
            return None
        try:
            return model_overrides.report(ctx.state_dir, environ=os.environ, bridge_env=os.environ)
        except Exception as exc:  # noqa: BLE001 - diagnostic banner never blocks settings snapshot
            self.env.runtime.log(f"web settings model overrides unreadable: {type(exc).__name__}")
            return None

    def council(self, settings) -> dict:
        """配置's 多模型讨论室 defaults (core/butler_settings.py CouncilDefaults)."""
        c = settings.council
        return {
            "title": "多模型讨论室",
            "note": "默认加入的模型留空时，每次发起会按实时健康状态自动挑选 2–3 个异构模型；单次发起讨论室时仍可临时调整。",
            "preset": c.preset,
            "mode": c.mode,
            "models": list(c.models),
            "max_models": butler_settings.COUNCIL_MAX_MODELS,
            "timeout": c.timeout,
            "default_timeout": butler_settings.COUNCIL_TIMEOUT_DEFAULT,
            "min_timeout": butler_settings.COUNCIL_TIMEOUT_MIN,
            "max_timeout": butler_settings.COUNCIL_TIMEOUT_MAX,
            "timeout_presets": list(butler_settings.COUNCIL_TIMEOUT_PRESETS),
            "presets": [
                {"value": "", "label": "默认（方案辩论）"},
                {"value": "quick", "label": "快速把关"},
                {"value": "debate", "label": "方案辩论"},
                {"value": "deep", "label": "深度共创"},
            ],
            "modes": [
                {"value": "", "label": "默认（主持讨论室）"},
                {"value": "chatroom", "label": "主持讨论室"},
                {"value": "classic", "label": "经典互评"},
            ],
        }

    def topic(self, ctx, settings, choices, chat) -> dict:
        """配置's 新话题: its rows (every one the page may change), in the card's two lines."""
        panel, defaults = self.panel(), settings.topic_defaults
        on = butler.available() and settings.enabled
        found = cards.topic_settings(defaults, choices, panel_rules.workspace_names(ctx.state_dir), LIMIT,
                                     panel.follows(ctx, defaults, choices, chat), LIMIT, panel.fallback(ctx, defaults, choices, chat),
                                     butler=on)
        return {"note": cards.TOPIC_NOTE, "rows": rows_of(found)}

    def butler(self, ctx, settings, choices) -> dict:
        """配置's 管家, its rows as the card's section has them: off (纯话题), the mode's row alone; else its own (Harness first,
        压缩阈值 where it counts) and the mode last. The page may change them all; 每条直接开一个话题 only after it asked
        ``mode_confirm`` (the card's 确定改). ``note``: MODE_OFF, or REDACT_FIRST when it counts."""
        mode = cards.mode_setting(settings)
        confirm = lambda rows: [{**each, "confirm": {MODE_TOPICS: cards.MODE_CONFIRM}} if each["key"] == mode.key else each
                                for each in rows]
        if not settings.enabled:
            return {"on": False, "rows": confirm(rows_of([mode])), "note": cards.MODE_OFF}
        own = cards.butler_setting_list(settings, choices, LIMIT, panel_rules.local_workspace_names(ctx.state_dir))
        return {"on": True, **({"note": cards.REDACT_FIRST} if cards.redact_first(settings, choices) else {}),
                "rows": confirm(rows_of(own + [mode]))}

    def nodes(self, ctx) -> dict:
        """设备: app/web_panels.py ``nodes_tab``."""
        return web_panels.nodes_tab(ctx.state_dir, self.hub.panel(NODES))

    def workspaces(self, ctx, settings) -> dict:
        """工作区: the list in the card's order, each row's tags, path's tail, last use and 用途 (with the butler)."""
        config = load_config(ctx.state_dir, ctx.default_workdir)
        status = self.hub.panel(WORKSPACE).status(config)
        notes = butler.available()
        items = [{"name": entry["name"], "path": tail(entry["path"], 80),
                  "tags": [{"text": text, "tone": colour} for text, colour in tag_words(entry, config["default"])],
                  "used": entry.get("used") or None, "removable": entry["name"] != config["default"],
                  **({"note": settings.note(entry["name"])} if notes else {})}
                 for entry in list_entries(config, status)]
        return {"summary": f"{len(items)} 个工作区", "items": items, "notes": notes,
                "note": cards.WORKSPACE_NOTE if notes else "", "note_length": NOTE_LENGTH,
                "missing": len(missing_workspaces(config, status))}

    def redaction(self, ctx) -> dict:
        """脱敏: the figures, the topics it is on in and the two switches, as the tab's ``facts`` read them, and the terms in the list's
        order (``terms``, oldest first; no stand-in) with what the page checks a line against before it saves."""
        from covey.app.redaction_panel import facts
        from covey.core.redaction import MAX_LENGTH, MAX_TERMS, load_config as terms_config
        data = facts(ctx.state_dir, b"web")
        if data.get("error"):
            return {"error": data["error"]}
        try:
            terms = [row["term"] for row in terms_config(ctx.state_dir)["terms"]]
        except ValueError:
            return {"error": TERMS_UNREADABLE}
        return {"summary": f"{data['count']} 个词 · 近 7 天替换 {data['week']} 次 · {len(data['topics'])} 个话题开着",
                "count": data["count"], "week": data["week"],
                # The card's first TOPICS, newest first; ``last`` in epoch seconds (the card's own words are its time of day).
                "topics": [{"number": t.get("number"), "title": t.get("title", ""), "hits": t.get("hits", 0), "last": t.get("at")}
                           for t in data["topics"][:TOPICS]],
                "switches": [{"name": name, "label": label, "hint": hint, "on": data["config"].get(name) is True, "editable": True}
                             for name, (label, hint) in SWITCH_ROWS.items()],
                # 记录: the relays' latest turns as the card's 记录 fold lists them (figures only).
                "records": [{"time": t["at"] if t.get("at") is not None else t.get("time", ""), "number": t.get("number"),
                             "model": t.get("model", ""), "requests": t.get("requests", 0), "replaced": t.get("replaced", 0)}
                            for t in data.get("turns") or ()],
                "terms": terms, "ignore_case": data["config"].get("ignore_case") is True, "max_terms": MAX_TERMS,
                "max_length": MAX_LENGTH}

    def groups(self, ctx, now) -> dict:
        """群聊: every group the card lists, active first, its state and 免@; 停用 / 启用 the page may do."""
        manager = self.hub.panel(GROUPS)
        records, kinds = manager.listed()
        names = self.group_names(ctx, manager, records, now)
        active = sum(1 for g in records if g.get("active"))
        items = []
        for record in ordered(records, names):
            kind = (kinds or {}).get(record["chat_id"]) or ""
            personal = kind == "personal"
            text, tone = state_words(record)
            # The card's buttons: none on a personal group or an external one, else 停用 or 启用.
            switch = "" if personal or record.get("external") is True else "off" if record.get("active") is True else "on"
            free = free_talk_on() and not personal
            # 免@ the page may set: 关闭 and 只有你, where the card offers them (never in the proxy's group).
            blocked = free and free_limit(record, self.env.runtime.access.proxy_chat(record["chat_id"])) == PROXY_BLOCKED
            items.append({"key": group_key(record["chat_id"]), "name": name_of(record, names), "space": KIND_WORDS.get(kind, ""),
                          "state": None if personal else {"text": text, "tone": tone},
                          "free": free_words(record) if free else "", "switch": switch,
                          "free_mode": free_mode(record) if free else None,
                          "free_choices": [{"value": mode, "text": FREE_CHOICES[mode][0]} for mode in FREE_ON_PAGE]
                          if free and not blocked else []})
        return {"summary": f"{len(records)} 个群 · 已启用 {active}" if records else "还没有群", "items": items}

    def group_names(self, ctx, manager, records, now) -> dict:
        """{chat id: name}: asked of Feishu (the card's own lookup) for a group not asked in NAMES_SECONDS, kept between looks."""
        stale = [g for g in records if now - self.names.get(g["chat_id"], ("", 0.0))[1] >= NAMES_SECONDS]
        if stale:
            found = manager.names(ctx, stale)
            for g in stale:
                self.names[g["chat_id"]] = (found.get(g["chat_id"]) or self.names.get(g["chat_id"], ("", 0.0))[0], now)
        return {chat: name for chat, (name, _) in self.names.items() if name}

    # -- a change from the page ------------------------------------------------------------------------------------------------

    def change(self, payload, owner) -> str:
        """One change the page asked for (``payload["what"]``, CHANGES); the card's receipt. ValueError says why it was not made."""
        if not owner:
            raise ValueError(OWNER_ONLY)
        if self.hub is None:
            raise ValueError("设置卡不可用")
        what = str(payload.get("what") or "")
        if what not in CHANGES:
            raise ValueError("不认识的设置改动")
        ctx = self.context()
        return getattr(self, "change_" + what)(ctx, payload)

    def apply(self, ctx, kind, value) -> str:
        """``value`` (a card button's value) through the card's ``changes``, written by ``update``; the card's receipt."""
        changes = self.panel().changes(ctx, {}, {"kind": kind, **value})
        if changes is None:
            raise ValueError(GONE)
        if not changes:
            return "没有变化"
        _update_settings(ctx.state_dir, changes)
        if kind in (cards.HARNESS, cards.PROVIDER, cards.MODEL, cards.EFFORT, cards.REDACTION):
            chat = self.env.runtime.access.owner_chat()
            if chat:
                butler_harness.sync_topic_binding(ctx.state_dir, self.apps(), chat, runtime=self.env.runtime)
        return panel_rules.MODE_NOTICES.get(changes.get("enabled")) or panel_rules.saved_notice(kind)

    def change_row(self, ctx, payload) -> str:
        kind, option = str(payload.get("kind") or ""), payload.get("option")
        if kind not in EDITABLE:
            raise ValueError(READ_ONLY)
        if not isinstance(option, str):
            raise ValueError(GONE)
        settings = butler_harness.drawn(butler_settings.load(ctx.state_dir), self.apps())  # Never saved.
        on = butler.available() and settings.enabled
        if kind in BUTLER_KINDS and not on:
            raise ValueError("管家没开，这一项现在不起作用")
        if kind == cards.MODE:
            if not butler.available():
                raise ValueError(READ_ONLY)
            if option == MODE_TOPICS and settings.enabled and payload.get("confirm") is not True:
                raise ValueError("改成每条直接开一个话题要先确认")
        return self.apply(ctx, kind, {"option": option})

    def change_steward_profile(self, ctx, payload) -> str:
        if not projects.enabled():
            raise ValueError(GONE)
        profile = butler_settings.steward_profile(payload.get("name"), payload.get("persona"), payload.get("traits"))
        if profile.name and any(p["name"] == profile.name and "coordinating" not in p and not p.get("expired")
                                and projects.state_of(p) in (projects.ACTIVE, projects.PAUSED)
                                for p in projects.records(ctx.state_dir, self.env.chat())):
            raise ValueError("称呼与已有专项重名，请换一个称呼。")
        _update_settings(ctx.state_dir, {"steward_profile": profile})
        return "已保存，幕僚长从下一轮起使用新偏好。"

    def change_untrust(self, ctx, payload) -> str:
        raise ValueError("记住的工作区已下线：管家开的话题一律直接开工")

    def change_note(self, ctx, payload) -> str:
        """A workspace's 用途, by the card's 保存用途 (ButlerPanel ``notes``): empty removes it."""
        name, text = str(payload.get("workspace") or ""), payload.get("note")
        if not butler.available():
            raise ValueError("管家没开，没有工作区用途")
        if name not in panel_rules.workspace_names(ctx.state_dir) or not isinstance(text, str):
            raise ValueError("没有这个工作区")
        changes = panel_rules.ButlerPanel.notes(butler_settings.load(ctx.state_dir), {"workspaces": [name]}, {"note_0": text})
        _update_settings(ctx.state_dir, changes)
        return panel_rules.SAVED[WORKSPACE]

    def change_redaction(self, ctx, payload) -> str:
        """不区分大小写 or 回复还原, by the tab's own switch (RedactionPanel ``switch``)."""
        from covey.core.redaction import Refused
        name, on = payload.get("name"), payload.get("on")
        if name not in SWITCH_ROWS or not isinstance(on, bool):
            raise ValueError("没有这个开关")
        try:
            notice = self.hub.redaction.switch(ctx, {"name": name, "on": on}).get("notice") or ""
        except Refused as exc:
            raise ValueError(str(exc)) from None
        return notice.lstrip("✓ ").strip() or "已保存。"

    def change_terms(self, ctx, payload) -> str:
        """Terms added and removed at once (``add``, ``remove``: lists of terms as written), in one save (core/redaction.py
        ``edit_terms``, ``whole``): the removed go first (a term written again in another case is a remove and an add), a term not in
        the list is passed over, as is an added one already there; an added term the list cannot take saves nothing. The receipt
        counts."""
        from covey.core.redaction import Refused, edit_terms
        add, remove = payload.get("add"), payload.get("remove")
        if not isinstance(add, list) or not isinstance(remove, list) or not all(isinstance(t, str) for t in add + remove):
            raise ValueError(TERMS_SHAPE)
        add = [t.strip() for t in add if t.strip()]
        remove = [t.strip() for t in remove if t.strip()]
        if not add and not remove:
            return "没有变化"

        try:
            edit = edit_terms(ctx.state_dir, add=add, remove=remove, whole=True)
        except Refused as exc:
            wrong = {}
            for number, why in exc.skipped:
                wrong.setdefault(why, []).append(number)
            raise ValueError("没有保存：" + "；".join(f"新加的第 {'、'.join(map(str, n[:5]))}{' 等' if len(n) > 5 else ''} 个词{why}"
                                                for why, n in wrong.items()) if wrong else str(exc)) from None
        except ValueError:  # Its words may quote a term, and the receipt is kept in the page's outbox.
            raise ValueError(TERMS_UNREADABLE) from None
        except OSError:
            raise ValueError("没有保存：词表写不进去") from None
        added, removed, there, missing = len(edit.added), len(edit.removed), len(edit.already), len(edit.missing)
        done = "、".join(f"{verb} {n} 个" for verb, n in (("加", added), ("删", removed)) if n)
        passed = "，".join(words for words, n in ((f"{there} 个已在词表里", there), (f"{missing} 个已经不在词表里", missing)) if n)
        words = (f"已保存：{done}" if done else "没有变化") + (f"（{passed}）" if passed else "")
        return words + ("。下一轮起生效。" if done else "。")

    def change_group(self, ctx, payload) -> str:
        """停用 / 启用 of one group (GroupManager ``switch``, the card's)."""
        key, on = str(payload.get("group") or ""), payload.get("on")
        if not isinstance(on, bool):
            raise ValueError("没说停用还是启用")
        manager = self.hub.panel(GROUPS)
        records, _ = manager.listed()
        chat = next((g["chat_id"] for g in records if group_key(g["chat_id"]) == key), "")
        if not chat:
            raise ValueError("没有这个群的记录了")
        words = manager.switch(ctx, chat, on, {c: n for c, (n, _) in self.names.items() if n})
        if words.startswith("⚠️"):
            raise ValueError(words.removeprefix("⚠️").strip())
        return words.removeprefix("✓").strip()

    def change_free(self, ctx, payload) -> str:
        """A group's 免@ set to 关闭 or 只有你 (FREE_ON_PAGE), by the card's own (GroupManager ``free``: its limits, its words)."""
        mode = payload.get("mode")
        if mode not in FREE_ON_PAGE:
            raise ValueError("网页上只能把免@ 改成关闭或只有你；“你和选中的人”“群里所有人”请到飞书设置卡上改")
        if not free_talk_on():
            raise ValueError("这个部署没有打开免@")
        chat = self.group_chat(payload)
        notice = self.hub.panel(GROUPS).free(ctx, chat, mode, {c: n for c, (n, _) in self.names.items() if n}, {}).get("notice") or ""
        if notice.startswith("⚠️"):
            raise ValueError(notice.removeprefix("⚠️").strip())
        return notice.removeprefix("✓").strip() or "已保存。"

    def group_chat(self, payload) -> str:
        key = str(payload.get("group") or "")
        records, _ = self.hub.panel(GROUPS).listed()
        chat = next((g["chat_id"] for g in records if group_key(g["chat_id"]) == key), "")
        if not chat:
            raise ValueError("没有这个群的记录了")
        return chat

    def change_workspace_add(self, ctx, payload) -> str:
        """添加 by the path typed (or ``设备别名:路径``), the card's ``add_workspace``: the directory checked for at most 5 seconds."""
        text = payload.get("path")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("请填写目录的绝对路径")
        name, added = add_workspace(ctx.state_dir, ctx.default_workdir, text.strip()[:1000])
        return f"已添加工作区 {name}" if added else f"该目录已在列表中：{name}"

    def _clear_removed_workspace_refs(self, state_dir, removed: list[str]) -> None:
        """Clear deleted workspace names from main-thread.json so topic_start/butler never stick on removed entries."""
        if not removed:
            return
        import dataclasses
        gone = set(removed)
        try:
            saved = butler_settings.load(state_dir)
            changes: dict = {}
            if saved.topic_defaults.workspace in gone:
                changes["topic_defaults"] = dataclasses.replace(saved.topic_defaults, workspace="")
            if saved.workspace in gone:
                changes["workspace"] = ""
            kept_notes = tuple((k, v) for k, v in saved.workspace_notes if k not in gone)
            if kept_notes != saved.workspace_notes:
                changes["workspace_notes"] = kept_notes
            if changes:
                _update_settings(state_dir, changes)
        except (ValueError, OSError):
            pass

    def change_workspace_remove(self, ctx, payload) -> str:
        """移除 of one entry (confirmed on the page first): the list only, the directory and the topics on it stay."""
        name = str(payload.get("workspace") or "")
        removed = remove_workspaces(ctx.state_dir, ctx.default_workdir, [name])
        if not removed:
            raise ValueError("该工作区已不在列表中")
        self._clear_removed_workspace_refs(ctx.state_dir, removed)
        return f"已从列表移除 {name}，磁盘目录未删除"

    def change_workspace_prune(self, ctx, payload) -> str:
        """移除不存在的: every entry whose directory is confirmed gone (never the default, never one that did not answer)."""
        config = load_config(ctx.state_dir, ctx.default_workdir)
        removed = remove_workspaces(ctx.state_dir, ctx.default_workdir, missing_workspaces(config))
        self._clear_removed_workspace_refs(ctx.state_dir, removed)
        return f"已从列表移除 {len(removed)} 项，磁盘目录未删除" if removed else "没有目录不存在的工作区"

    def nodes_panel(self):
        from covey.core import nodes
        if not nodes.enabled():
            raise ValueError("这个部署没有开设备（COVEY_NODE_LISTEN）")
        return self.hub.panel(NODES)

    def change_node_add(self, ctx, payload) -> str:
        return web_panels.node_add(ctx, self.nodes_panel(), payload)

    def change_node_remove(self, ctx, payload) -> str:
        return web_panels.node_remove(ctx, self.nodes_panel(), payload)

    def change_refresh(self, ctx, payload) -> str:
        """刷新: nothing changes; the settings are pushed again now (app/web_sync.py makes them due after any settings op)."""
        return "已刷新"

    def change_proxy(self, ctx, payload) -> str:
        panel = self.proxy_panel()
        if panel is None:
            raise ValueError("这个部署没有代答")
        return web_panels.proxy_change(ctx, panel, payload)

    def change_probe_model(self, ctx, payload) -> str:
        """Probe one or a few models on demand from the web picker and refresh backend-health immediately."""
        from covey.app import model_probe
        from covey.core import model_health
        raw_models = payload.get("models")
        targets = []
        if isinstance(raw_models, list):
            for item in raw_models[:model_probe.MAX_BATCH]:
                text = str(item or "").strip()
                if ":" in text:
                    h, _, m = text.partition(":")
                    if h.strip() and m.strip():
                        targets.append((h.strip().lower(), m.strip()))
        else:
            key = str(payload.get("model") or "").strip()
            if ":" in key:
                h, _, m = key.partition(":")
                if h.strip() and m.strip():
                    targets.append((h.strip().lower(), m.strip()))
            elif payload.get("harness") and key:
                targets.append((str(payload["harness"]).strip().lower(), key))
        if not targets:
            raise ValueError("请先选择要检测的模型")
        results = model_probe.probe_many(self.env.topics, ctx.state_dir, targets)
        if len(results) == 1:
            r = results[0]
            name = r["model"].rsplit("/", 1)[-1]
            secs = max(0.1, round(r["elapsed_ms"] / 1000, 1))
            if r["ok"]:
                return f"{name} 可用（{secs}s）"
            why = model_health.error_label(r.get("error", ""))
            return f"{name} 暂不可用：{why}（{secs}s）"
        ok_cnt = sum(1 for r in results if r["ok"])
        return f"已测 {len(results)} 个模型：可用 {ok_cnt}，异常 {len(results) - ok_cnt}"

    def change_model_pricing(self, ctx, payload) -> str:
        """Save or reset a model's custom USD/1M-token pricing from the 用量 page."""
        from covey.core import model_pricing
        model_key = str(payload.get("model_key") or "").strip().lower()
        action = str(payload.get("action") or "set").strip().lower()
        if action == "reset":
            return model_pricing.update_custom_rate(ctx.state_dir, model_key, None)
        if action != "set":
            raise ValueError("不支持的单价操作")
        rate_fields = payload.get("rate")
        if not isinstance(rate_fields, dict):
            raise ValueError("请填写完整的模型单价")
        return model_pricing.update_custom_rate(ctx.state_dir, model_key, rate_fields)

    def change_council(self, ctx, payload) -> str:
        """Save default multi-model council preset, mode and invited models into ``main-thread.json``."""
        raw_preset = payload.get("preset", "")
        raw_mode = payload.get("mode", "")
        raw_models = payload.get("models", [])
        if not isinstance(raw_preset, str) or raw_preset.strip().lower() not in butler_settings.COUNCIL_PRESETS:
            raise ValueError("不支持的默认讨论形式")
        if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in butler_settings.COUNCIL_MODES:
            raise ValueError("不支持的默认讨论模式")
        if not isinstance(raw_models, list) or not all(isinstance(item, str) for item in raw_models):
            raise ValueError("默认加入模型的格式不正确")
        preset = raw_preset.strip().lower()
        mode = raw_mode.strip().lower()
        models: list[str] = []
        seen: set[str] = set()
        for item in raw_models:
            key = item.strip()
            if not key or key.lower() == "auto" or key in seen:
                continue
            seen.add(key)
            models.append(key)
        if len(models) > butler_settings.COUNCIL_MAX_MODELS:
            raise ValueError(f"默认加入模型最多选 {butler_settings.COUNCIL_MAX_MODELS} 个")
        raw_timeout = payload.get("timeout", None)
        if raw_timeout is None or raw_timeout == "" or (type(raw_timeout) is int and raw_timeout == 0):
            timeout = 0
        elif type(raw_timeout) is int and butler_settings.COUNCIL_TIMEOUT_MIN <= raw_timeout <= butler_settings.COUNCIL_TIMEOUT_MAX:
            timeout = raw_timeout
        else:
            raise ValueError(
                f"单轮发言超时需为 0（默认）或 {butler_settings.COUNCIL_TIMEOUT_MIN}–{butler_settings.COUNCIL_TIMEOUT_MAX} 秒整数"
            )
        _update_settings(ctx.state_dir, {
            "council": butler_settings.CouncilDefaults(preset=preset, mode=mode, models=tuple(models), timeout=timeout),
        })
        preset_words = {"": "默认（方案辩论）", "quick": "快速把关", "debate": "方案辩论", "deep": "深度共创"}
        mode_words = {"": "默认（主持讨论室）", "chatroom": "主持讨论室", "classic": "经典互评"}
        model_word = f"默认模型 {len(models)} 个" if models else "自动按健康状态选模"
        timeout_word = f"单轮超时 {timeout}s" if timeout else f"默认超时（{butler_settings.COUNCIL_TIMEOUT_DEFAULT}s）"
        return f"已保存讨论室默认配置：{preset_words[preset]} · {mode_words[mode]} · {model_word} · {timeout_word}"

    def change_lane_quiet(self, ctx, payload) -> str:
        """Save side-lane quiet/notify schedule into ``lane-quiet.json`` (only when COVEY_SIDE_QUIET is enabled)."""
        from covey.core import lanes, placement
        if not lanes.enabled():
            raise ValueError("未开启主线/副线静默免打扰功能（COVEY_SIDE_QUIET）")
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("静默开关必须是布尔值")
        start = payload.get("start")
        end = payload.get("end")
        days = payload.get("days")
        if not enabled:
            # When side-lane quiet window is turned off, fall back to saved/default schedule so toggling
            # enabled=False or feishu_response_only is never blocked by disabled schedule inputs.
            current = lanes.load_config(ctx.state_dir, feishu_default=placement.feishu_quiet_env())
            if not isinstance(start, str) or not isinstance(end, str) or not start.strip() or not end.strip() or start.strip() == end.strip():
                start, end = current["start"], current["end"]
            if not isinstance(days, list) or not days:
                days = list(current["days"])
        else:
            if not isinstance(start, str) or not isinstance(end, str):
                raise ValueError("静默时间格式不对，请填写 HH:MM")
            if not isinstance(days, list) or not days:
                raise ValueError("请至少选择一天生效星期")
        tz = payload.get("tz")
        if tz is not None and not isinstance(tz, str):
            raise ValueError("时区格式不正确")
        fro = payload.get("feishu_response_only")
        if fro is not None and not isinstance(fro, bool):
            raise ValueError("仅需回应开关必须是布尔值")
        lanes.save_config(
            ctx.state_dir,
            enabled=enabled,
            start=start,
            end=end,
            days=days,
            tz=tz,
            feishu_response_only=fro,
        )
        saved = lanes.load_config(ctx.state_dir, feishu_default=placement.feishu_quiet_env())
        return f"已保存主副线静默配置：{saved['summary']}"

    def change_auto_fallback(self, ctx, payload) -> str:
        """Save owner-configured automatic model fallback settings into ``main-thread.json``."""
        from covey.app import auto_fallback
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("自动切备开关必须是布尔值")
        raw_retries = payload.get("retries", auto_fallback.DEFAULT_RETRIES)
        if type(raw_retries) is not int or not (0 <= raw_retries <= butler_settings.AUTO_FALLBACK_MAX_RETRIES):
            raise ValueError(f"重试次数需为 0–{butler_settings.AUTO_FALLBACK_MAX_RETRIES} 之间的整数")
        raw_harness = payload.get("harness", "")
        raw_model = payload.get("model", "")
        raw_effort = payload.get("effort", "")
        if not all(isinstance(v, str) for v in (raw_harness, raw_model, raw_effort)):
            raise ValueError("备用模型参数格式不正确")
        harness = raw_harness.strip().lower()
        model = raw_model.strip()
        effort = raw_effort.strip()
        # Allow combined model_key form ("agy:gemini-4-neon") when harness is omitted.
        if not harness and ":" in model:
            h, _, m = model.partition(":")
            harness, model = h.strip().lower(), m.strip()
        label = " · ".join(p for p in (harness, model, effort) if p)
        if enabled:
            if not harness:
                raise ValueError("开启自动切备时请先选择备用模型")
            apps = self.apps()
            if apps:
                new_app = apps.get(harness)
                if new_app is None:
                    raise ValueError(f"备用 Harness「{harness}」当前未启用或不可用")
                cfg = auto_fallback.FallbackConfig(
                    enabled=True, retries=raw_retries, harness=harness, model=model, effort=effort,
                )
                model, effort, label = auto_fallback.resolve_target_model(
                    self.env.topics, new_app, new_app.harness.context, cfg,
                )
        _update_settings(ctx.state_dir, {
            "auto_fallback": butler_settings.AutoFallbackSettings(
                enabled=enabled, retries=raw_retries, harness=harness, model=model, effort=effort,
            ),
        })
        if not enabled:
            return "已关闭自动切备（配置已保存）。"
        return f"已启用自动切备：连续重试 {raw_retries} 次仍受限后切至 {label or harness}"
