"""网页工作台的设置页 (docs/web.md; data contract v7 ``settings``): the settings as one item the page draws (``snapshot``),
and the changes the page may make (``change``, app/web/web_ops.py's ``settings``). The rows and what a choice on one saves are
cards/settings_rows.py and app/web/web_rules.py; nothing here is a second copy of a rule. The Feishu 设置 card that once
showed the same tabs was taken out: the page is the one place the owner changes the settings.

- What is pushed: the tabs (``web_tabs``): 配置 (v22 ``config``: its sections 新话题, 管家 unless COVEY_BUTLER=0 and projects off
  (titled 管家和负责人 with COVEY_PROJECTS=1: a lead runs on the same; the v36 ``lead`` section is no longer pushed), and 更多,
  all open), 常用路径 (v43 ``repos``: the home, the repository map, the worktrees; v46 a plain directory's
  ``kind`` and a device's path, the devices a path may be added on; the old 工作区 page ``workspace`` is still pushed, for a page that
  draws it, but is no tab), 设备 with COVEY_NODE_LISTEN, with devices on or with a node (v46 ``devices_page``: devices.json
  and the nodes as one row a machine, app/web/web_panels.py), each with its rows (cards/settings_rows.py ``topic_settings``,
  ``butler_setting_list``, ``subagent_setting``: label, kind, the chosen option and every option offered), the workspaces with their
  tags and 用途 (cards/workspace_manager.py ``list_entries``, ``tag_words``) on the old 工作区 page and the nodes' lines
  (app/web/web_panels.py ``node_facts``). 记忆 is the ``memory`` items' (app/web/web_memory.py), 能做什么 a part of this item
  (``about``). The 群聊 page is gone: no ``groups`` is pushed, and an older page's ``group`` (停用 / 启用) and ``free`` (免@) are
  refused, GROUPS_RETIRED. ``editable`` says which rows the page may change (EDITABLE); ``feishu`` is the bot's applink.
- What the page may change: every row of 新话题; 管家's 供应商, 模型, 思考预算 and
  压缩阈值; a workspace's 用途.
  Data contract v46: a device of devices.json added (checked first), changed, removed or checked (``device_add``, ``device_set``,
  ``device_remove``, ``device_check``: app/web/web_panels.py), and a path added on a device (``repos_add``'s ``device``).
  Data contract v43: a repository's 用途, 状态 and 写法 (``repos_set``), one added by its path (``repos_add``) or taken out of the map
  (``repos_remove``; the directory stays), and the worktrees the owner named removed (``worktrees_prune``: no --force, only those;
  the scan and the rule are app/worktrees.py's). The old ``workspace_add``, ``workspace_remove`` and ``workspace_prune`` still change the workspace list and are mirrored into the map
  (a directory with ``.git`` is added to it). The map is repos.json (core/repomap.py); before it exists the page shows the old workspace
  list as a read-only view, and the first change makes the file (``edit_repos``). The 新话题 and 管家 rows have no 工作区 or 运行方式
  row any more (app/card_actions.py WORKSPACE_KINDS: a page drawn before that sends one is told so).
  Data contract v15: a workspace added by its path, removed, the missing ones removed, and the 设备 and 代答
  pages (app/web/web_panels.py); 本周用量 as the card counts it (``usage``, the item key USAGE_KEY).
  敏感词脱敏 is retired: the page no longer draws it, and a change of its two switches (``redaction``) or its terms (``terms``) from a
  page drawn before is refused, REDACTION_RETIRED. So is the butler's 私聊顶层的消息 (v15, 每条直接开一个话题 with ``confirm``): a
  page that still sends it is told so (cards/settings_rows.py MODE_KINDS, MODE_RETIRED), and 长回答 (cards/settings_rows.py
  REPLY_DOC, REPLY_DOC_RETIRED): 新话题 no longer ends with its row.
  A row's change is app/web/web_rules.py SettingsRules ``changes`` then core/butler_settings.py ``update``, the one
  main-thread.json every reader takes; the receipt is ``saved_notice``. Only the owner: app/access.py
  ``is_owner`` of the owner the Bridge knows (the page's own check is its login).
- What is built for a push (T970): each part of the item (a tab, ``launch``, the old 工作区 page) is kept with the stamps of the files it
  reads (``part_sources``), and a push between two full looks builds only the parts whose files moved, so a change of one tab (a 代答
  model, a device) is on the page without the others' reads (the jobs, the model menus); a full look
  builds them all. The worktrees of 常用路径 are scanned once in the build, then again in a thread of their own once WORKTREE_CACHE old
  (``worktree_view``: seconds on the network disk); a scan that found something new moves ``stamps``, so it is pushed. The parts are
  built side by side and waited for PART_SECONDS: a read on the network disk that hangs for minutes holds its own part (shown as last
  built), not the settings' lock, and what it read is pushed when it comes back.
- The home (data contract v52, ``home``: no tab of the card): the home block (core/home_files.py ``page``: where the home is, its
  kind, home.json, AGENTS.md's metadata, .ignore, the skills) is a part of its own, its state file home.json a source of
  ``stamps`` and the home's own files (on the network disk) stamped at most every HOME_SECONDS in a thread of its own, a look
  slower than HOME_STAT_SECONDS left to that thread (``home_stamps``); it is built once in the background as the Bridge starts
  (``warm``), so the first push before a setting's ack does not wait PART_SECONDS on it. AGENTS.md's text and the
  repositories' previews are the ``home_files`` item (``home_files``, app/web/web_sync.py push_home_files), never this one. The
  page's changes ``home_config`` (home.json's templates), ``home_file_save``, ``home_file_restore`` (core/home_files.py: the
  hash checked, the old text kept, outside LOCK) and ``repo_rules_peek`` (a local repository's AGENTS.md, its first lines);
  ``home_snapshot_peek`` (v55) a snapshot's text, read when the page's 历史 compares it with the file now (SHOTS_KEPT, the
  ``home_files`` item's ``shots``), never pushed before it is asked for.
- The roles' rules (v57, the ``home_files`` item's ``roles``, app/memory/rule_layers.py): the butler's and the lead's own rules (read only),
  what the owner added to them with its kept copies, and how many characters each layer of a turn's rules is; rules/ and the
  memory's rev are its stamps. ``role_rule_save``, ``role_rule_reset`` and ``role_rule_restore`` change an addition
  (core/role_rules.py: the sha the page read checked, the text it replaces kept).
"""
from __future__ import annotations

import bisect
import collections
import contextlib
import dataclasses
import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from covey.app import butler_harness
from covey.app.web import web_rules
from covey.cards import settings_rows
from covey.cards.workspace_manager import list_entries, tag_words, tail
from covey.app.panels import quota_watch, self_upgrade
from covey.app.web import web_autonomy, web_launch, web_panels
from covey.app.card_actions import GROUPS_RETIRED, REVIEW_KINDS, REVIEW_RETIRED, WORKSPACE_KINDS, WORKSPACE_RETIRED
from covey.app.launch.workspace_manager import derived_repos, repo_entries
from covey.core import assist as assist_records
from covey.core import budgets, butler, butler_settings, file_cache, home as homes, home_files, night_auto_advance, projects, repomap, web_sync
from covey.core.defaults import EFFORT_ORDER
from covey.core import home_switch as switch_records
from covey.core import memstore, project_memory, role_rules
from covey.app import worktrees
from covey.app.launch import home_switch
from covey.app.memory import rule_layers
from covey.app.worktrees import PRUNE_MAX, remove_worktree, worktree_target, worktrees_page
from covey.app.turns import scheduler_failover as turn_failover
from covey.app.turns import worker_failover
from covey.core import scheduler_failover as core_failover
from covey.core.jobs import running_job_records
from covey.core.menu_choice import entry_of
from covey.core.state import Unreadable, read_object
from covey.core.topics import topic_file
from covey.core.workspaces import add_workspace, load_config, missing_workspaces, remove_workspaces

LIMIT = 60  # The most options a row lists.
# The page's tabs and the item's parts by key (data contract v7), and the tabs' words.
CONFIG, REPOS, NODES, WORKSPACE, ABOUT = "config", "repos", "nodes", "workspace", "about"
LABELS = {CONFIG: "模型", REPOS: "常用路径", NODES: "设备"}
COARSE_SECONDS = 60  # WebSettings.stamps: a file that changes as the bot works moves its stamp once this long.
NOTE_LENGTH = settings_rows.NOTE_LENGTH
TOPIC_KEY = re.compile(r"[0-9a-f]{16,128}")  # 切回原模型's option: a topic's key, as the page's operations name it.
EDITABLE = frozenset({settings_rows.TOPIC_HARNESS, settings_rows.TOPIC_PROVIDER, settings_rows.TOPIC_MODEL, settings_rows.TOPIC_EFFORT,
                      settings_rows.SUBAGENTS,
                      settings_rows.DIGEST_TIMES, settings_rows.QUIET_HOURS, settings_rows.AUTO_UPGRADE,
                      settings_rows.NIGHT_AUTO_ADVANCE, *settings_rows.AUTONOMY_KINDS, settings_rows.WAIT_REMIND,
                      settings_rows.HARNESS, settings_rows.PROVIDER, settings_rows.MODEL, settings_rows.EFFORT, settings_rows.COMPACT,
                      settings_rows.BACKUP_HARNESS, settings_rows.BACKUP_PROVIDER, settings_rows.BACKUP_MODEL, settings_rows.BACKUP_EFFORT,
                      settings_rows.BACKUP_RESTORE,
                      settings_rows.ASSIST,
                      settings_rows.ASSIST_PROVIDER, settings_rows.ASSIST_MODEL, settings_rows.ASSIST_EFFORT,
                      *settings_rows.WORKER_KINDS})
BUTLER_KINDS = frozenset({settings_rows.HARNESS, settings_rows.PROVIDER, settings_rows.MODEL, settings_rows.EFFORT, settings_rows.COMPACT,
                          settings_rows.BACKUP_HARNESS, settings_rows.BACKUP_PROVIDER, settings_rows.BACKUP_MODEL, settings_rows.BACKUP_EFFORT,
                          settings_rows.BACKUP_RESTORE})
CHANGES = ("row", "extension", "untrust", "note", "redaction", "terms", "group", "free", "workspace_add", "workspace_remove", "workspace_prune",
           "node_add", "node_remove", "refresh", "proxy", "repos_set", "repos_add", "repos_remove",
           "worktrees_prune", "device_add", "device_set", "device_remove", "device_check",
           "home_config", "home_file_save", "home_file_restore", "repo_rules_peek",
           "home_check", "home_set", "home_switch_cancel", "home_snapshot_peek",
           "role_rule_save", "role_rule_reset", "role_rule_restore", "autonomy",
           "council", "lane_quiet")  # payload["what"].
PROXY_TAB, PROXY_LABEL = "proxy", "代答"  # The bot menu's own 代答 card, a tab of the page's 设置 (``parts``' ``proxy``).
HOME = "home"  # The home block (data contract v52, SettingsHomePage): a part of the item, no tab of the card.
ABOUT_PART = ABOUT  # 能做什么 (``about``): a part of the item like the home block, no tab.
OPTIONAL_PARTS = ("launch", ABOUT_PART)  # Parts that are left out of the item when they cannot be read, not pushed as {"error"}.
HOME_SECONDS = 10.0  # ``home_stamps``: the home's files (on the network disk) are looked at this often,
HOME_STAT_SECONDS = 0.5  # and a look slower than this is left to its thread: the round keeps the stamps it had.
PEEKS_KEPT = 20  # The repositories' previews (repo_rules_peek) the ``home_files`` item carries, the latest asked.
SHOTS_KEPT = 3  # The snapshots' texts (home_snapshot_peek, v55) the ``home_files`` item carries, the latest asked.
APPLINK = "https://applink.feishu.cn/client/bot/open?appId="
OWNER_ONLY = "只有本人能改设置"
GONE = "这个选项已经失效，页面会自动刷新"
READ_ONLY = "这一项不能在这里改"
# 敏感词脱敏 is retired: what a page drawn before it was taken out asks for is refused with this (the rows' kinds as the cards had them).
REDACTION_RETIRED = "敏感词脱敏已下线，这次没有改任何设置"
REDACTION_KINDS = frozenset({"bridge_main_redaction", "bridge_main_topic_redaction"})


def devices_page(state_dir=None) -> bool:
    """Whether the page has a 设备 tab with COVEY_NODE_LISTEN unset: devices on (COVEY_DEVICES=1, so the
    first one can be added) or a node in the registry besides the hub's own."""
    from covey.core import devices, nodes
    if devices.enabled():
        return True
    try:
        return bool(state_dir) and any(alias != nodes.LOCAL for alias in nodes.active(state_dir))
    except OSError:
        return False


def web_tabs(state_dir=None) -> list:
    """The page's tabs: 模型 and 常用路径 always, 设备 with COVEY_NODE_LISTEN (core/nodes.py) or ``devices_page``."""
    from covey.core import nodes
    return [CONFIG, REPOS, *([NODES] if nodes.enabled() or devices_page(state_dir) else [])]


@dataclasses.dataclass(frozen=True)
class Parts:
    """What the page's settings read and change through, built once by app/unified.py (app/butler/butler_env.py ButlerEnv
    ``settings``): the rules of 配置, the 代答 card's panel, the workspace manager (its ``status`` of the old 工作区 page's
    directories) and the nodes' gateway (app/nodes/node_gateway.py: 添加 and 移除 of a node)."""
    rules: Any  # app/web/web_rules.py SettingsRules.
    proxy: Any  # app/proxy/proxy_panel.py ProxyPanel.
    workspaces: Any  # app/launch/workspace_manager.py WorkspaceManager.
    gateway: Any  # app/nodes/node_gateway.py Gateway.


def row(setting, editable=False, follow="") -> dict:
    """A cards/launch_config.py Setting as the page reads it."""
    options = [{"value": str(value), "text": str(text)} for value, text in setting.options]
    return {"key": setting.key, "kind": setting.kind, "label": setting.label, "current": str(setting.current),
            "text": setting.text, "options": options, "editable": bool(editable and setting.kind in EDITABLE)}


def autonomy(settings, now, window, recent=None) -> dict:
    """``config.autonomy``: 托管模式 as the page draws it (docs/web.md 数据约定 ``settings``; optional, a page that does not know it
    leaves it out). ``mode`` (manual, night, busy) and ``words`` the mode at ``now`` (core/night_auto_advance.py ``mode``: 忙碌托管
    over is already the mode it returns to), ``busy_until`` (epoch seconds, None unless busy: the page counts down to it) and
    ``busy_return_mode``; the waits and the cap as numbers; ``window`` the hours 夜间托管 works in (core/night_auto_advance.py
    ``hours_words``: the 托管时段 on, "" when there are none);
    ``rows`` the mode, 忙碌托管's wait and the cap as settings rows the page changes like any (``{what: "row", kind, option}``; the
    mode row also takes ``busy_extend_1h``, 「+1 小时」 while 忙碌托管 is on); ``wait_remind`` 超时提醒's row with its ``minutes`` (0
    off, core/wait_remind.py); ``recent`` and ``recent_total`` the cards that went on by themselves lately (app/web/web_autonomy.py),
    left out when they could not be read."""
    current = night_auto_advance.mode(settings, now)
    busy = current == night_auto_advance.BUSY
    rows = [settings_rows.autonomy_setting(settings, now), settings_rows.busy_wait_setting(settings),
            settings_rows.auto_cap_setting(settings)]
    remind = settings_rows.wait_remind_setting(settings)
    return {"mode": current, "words": settings_rows.autonomy_words(settings, now),
            "busy_until": settings.busy_until if busy else None,
            "busy_return_mode": settings.busy_return_mode if busy else None,
            "night_minutes": night_auto_advance.night_minutes(settings),
            "busy_wait_minutes": night_auto_advance.busy_minutes(settings),
            "max_per_topic": night_auto_advance.cap(settings), "window": window,
            "rows": [{**row(each, True), "when": web_rules.takes_effect(each.kind)} for each in rows],
            "wait_remind": {**row(remind, True), "when": web_rules.takes_effect(remind.kind),
                            "minutes": settings.wait_remind_minutes or 0},
            **(recent or {})}


def autonomy_v2(settings, now) -> dict:
    """``config.autonomy_v2`` (data contract v101, docs/web.md): 托管 as it holds (core/butler_settings.py ``autonomy_json``:
    ``paused_until``, ``default_level``, ``scope``, ``schedules``, ``temp_window``, ``levels``), whether the file has it written
    (``materialized``; false: read from the 托管模式 fields, core/night_auto_advance.py ``migrated``), whether 全部暂停 holds
    (``paused``), what 此刻生效 says (``now``, ``state``), the schedules whose times overlap (``overlaps``), each level's ranges
    (``limits``: [low, high]) and how many schedules there may be (``schedules_max``). The page changes it with
    ``{what: "autonomy", op, ...}`` (``WebSettings.change_autonomy``)."""
    found = night_auto_advance.autonomy_of(settings)
    return {**butler_settings.autonomy_json(found), "materialized": settings.autonomy_v2 is not None,
            "paused": night_auto_advance.paused(found, now), "now": night_auto_advance.state(settings, now),
            "overlaps": night_auto_advance.overlaps(found, now),
            "limits": {level: {key: list(span) for key, span in ranges.items()}
                       for level, ranges in butler_settings.LEVEL_RANGES.items()},
            "schedules_max": butler_settings.SCHEDULES_MAX}


def rows_of(settings_) -> list:
    """``settings_`` as the page's rows, in the order of their lines, each with its ``line`` (1, 2, ...: the
    model's rows and the others, cards/settings_rows.py ``lines``): the page may lay a line out as it likes. Each says ``when`` its
    change takes effect (app/web/web_rules.py ``takes_effect``: the grey line under it; '' when that is not known)."""
    return [{**row(each, True), "line": number, "when": web_rules.takes_effect(each.kind)}
            for number, line in enumerate(settings_rows.lines(settings_), 1) for each in line]


# The parts of the item a change from the page shows in (``parts_of``), by its ``what``: the push before its ack waits for these
# alone (T1001: it waited for every part, the slowest seconds behind, so a Harness pick took seconds to settle).
PARTS_OF = {"row": (CONFIG,), "extension": (CONFIG,), "untrust": (CONFIG,), "proxy": (PROXY_TAB,), "note": (WORKSPACE, REPOS),
            "workspace_add": (WORKSPACE, REPOS), "workspace_remove": (WORKSPACE, REPOS), "workspace_prune": (WORKSPACE, REPOS),
            "repos_set": (REPOS,), "repos_add": (REPOS,), "repos_remove": (REPOS,), "worktrees_prune": (REPOS,),
            "device_add": (NODES,), "device_set": (NODES,), "device_remove": (NODES,), "device_check": (NODES,),
            "node_add": (NODES,), "node_remove": (NODES,),
            # v52: the home's (its files and home.json are the home block's alone; app/web/web_sync.py pushes ``home_files`` too).
            "home_config": (HOME,), "home_file_save": (HOME,), "home_file_restore": (HOME,), "repo_rules_peek": (),
            # v54: the change of home (app/launch/home_switch.py): its record is the home block's ``switch``. The 常用路径 page and the launch
            # move with the home only once the Bridge restarted in it, and the new Bridge pushes everything.
            "home_check": (HOME,), "home_set": (HOME,), "home_switch_cancel": (HOME,),
            # v55: a snapshot's text for the page's 历史, in the ``home_files`` item alone.
            "home_snapshot_peek": (),
            # v57: the owner's additions to the roles' rules, the ``home_files`` item's ``roles`` alone.
            "role_rule_save": (), "role_rule_reset": (), "role_rule_restore": (),
            # v101: 托管 (core/night_auto_advance.py ``edit``), ``config.autonomy_v2``.
            "autonomy": (CONFIG,)}
HOME_FILES_WHATS = ("home_file_save", "home_file_restore", "repo_rules_peek", "home_snapshot_peek",
                    "role_rule_save", "role_rule_reset", "role_rule_restore")  # Their ack waits for ``home_files``.


def parts_of(payload):
    """The parts a ``settings`` operation's ``payload`` changes (PARTS_OF), None when that is not known (every part waited for)."""
    what = payload.get("what") if isinstance(payload, dict) else None
    found = PARTS_OF.get(what) if isinstance(what, str) else None
    return frozenset(found) if found is not None else None


def assist_current(settings) -> str:
    """辅助模型's Harness row's current option under ``settings`` (app/assist.py ``current``)."""
    from covey.app import assist
    return assist.current(settings)


def page_ops(state_dir=None) -> list:
    """The page's operations this Covey does (``ops``, v34): core/web_sync.py KINDS, ``upgrade`` (v39) only with an upgrader set up
    for the bot of ``state_dir`` (app/panels/self_upgrade.py config), so a page draws 版本与更新 only then; ``quota_refresh`` (v42) only
    with a quota source to read (app/panels/quota_watch.py ``wanted``), so a page draws 账号与额度 only then; ``schedule_save`` and ``schedule_remove`` (v48) unless
    COVEY_SCHEDULES or the butler (who routes each of their turns) is off, so a page draws 周期任务 only then; ``owner_send_act`` (v79) only when 代发 is enabled."""
    from covey.app.proxy import owner_send
    from covey.core import butler, lanes, projects, schedules

    return [kind for kind in web_sync.KINDS if (kind != "upgrade" or self_upgrade.config(state_dir=state_dir) is not None)
            and (kind != "quota_refresh" or quota_watch.wanted())
            and (kind not in ("schedule_save", "schedule_remove") or (schedules.enabled() and butler.enabled()))
            and (kind not in ("topic_move", "project_rename", "project_avatar", "project_pin", "project_lane") or projects.enabled())
            and (kind != "project_lane" or lanes.enabled())
            and (kind != "owner_send_act" or owner_send.enabled())]


# -- 仓库 (data contract v43 ``repos``): the repository map and the worktrees ---------------------------------------------------

NOTE_MAX, NAME_MAX = 200, 64  # core/web_sync.py's check of the payloads (the server's reposSettingsError) is the same (PRUNE_MAX too).
PATH_SIZE = 80  # Characters of a path the page gets: its tail (cards/workspace_manager.py ``tail``).
WORKTREE_CACHE = 30.0  # Seconds the scan is kept (the settings are pushed more often than worktrees come and go).
SLOW_BUILD = 1.0  # Seconds past which a build of the item says where its time went (``snapshot``), one line.
# A build waits this long for its parts (each in a thread of its own); one still reading then (a read on the network disk can hang for
# minutes) is shown as it was last built and goes on by itself: one at a time a part (``running``), and its late result moves ``stamps``.
PART_SECONDS = 3.0
# T1001: how long a build waits for a part built before that it is not for (``need``): one that reads in time is current, a slow one
# (设备 read for minutes on the live page) no longer holds the push before a setting's ack, or the settings' lock, for PART_SECONDS.
PART_GRACE = 0.3
SLOW_PART = "这一块读得有点慢，稍后再试"
DIR_SECONDS = 5  # The check of a directory added as a repository.
NOT_CHANGED = "没有改动"


def clean_line(text, limit) -> str:
    """``text`` on one line (white space collapsed), at most ``limit`` characters."""
    return " ".join(str(text).split())[:limit]


def _update_settings(state_dir, changes) -> None:
    """core/butler_settings.py ``update`` of ``changes``; ValueError (the page's receipt) when the settings file is there
    and cannot be read now: nothing written, never the defaults over it (W1-F)."""
    try:
        butler_settings.update(state_dir, **changes)
    except Unreadable:
        raise ValueError(butler_settings.UNREADABLE) from None


def edit_repos(state_dir, home, change) -> str:
    """One change of the repository map: ``change(repos)`` returns (the repos now, the receipt) or raises ValueError. It is
    core/repomap.py ``update``'s, the map's one writer (its file lock, the keys and entries a newer release wrote kept as they
    were); a deployment without repos.json starts from the old workspace list (``derived_repos``, with the butler's 用途) and
    this is where the file is made; one that cannot be read is never written over. Then ``repos.md`` (``render``), so the next
    turn reads the map as it is now."""
    receipt = []

    def apply(repos):
        repos, said = change(repos)
        receipt.append(said)
        return repos
    try:
        repomap.update(state_dir, apply, start=lambda: derived_repos(state_dir, home))
    except repomap.Unreadable as exc:
        raise ValueError(("常用路径配置读坏了，" if str(exc) == "format" else "常用路径配置读不出来，")
                         + NOT_CHANGED) from None
    except OSError:
        raise ValueError("常用路径配置写不进去，" + NOT_CHANGED) from None
    repomap.render(state_dir, home)  # None when it cannot be written: the map is changed, the next turn's render tries again.
    return receipt[0]


def checked_directory(text, timeout=DIR_SECONDS):
    """(the directory as resolved, whether it holds ``.git``) of the absolute path ``text``, asked for at most ``timeout`` seconds so a
    slow disk holds up this call alone; ValueError says why not (no absolute path, no such directory, no answer in time). A directory
    without ``.git`` is one too: the 常用路径 page adds it as a 目录 (``kind`` dir)."""
    path = Path(text.strip())
    if not path.is_absolute():
        raise ValueError("请填写目录的绝对路径，例如 /home/me/project")
    found = {}

    def check():
        try:
            resolved = path.resolve()
            found["path"] = resolved if resolved.is_dir() else None
            found["git"] = found["path"] is not None and (resolved / ".git").exists()
        except OSError:
            found["path"], found["git"] = None, False

    worker = threading.Thread(target=check, name="repo-add", daemon=True)
    worker.start()
    worker.join(timeout)
    if "git" not in found:
        raise ValueError(f"目录 {timeout:g} 秒内打不开，稍后再试")
    if found["path"] is None:
        raise ValueError(f"目录不存在：{path}")
    return found["path"], found["git"]


README_RULES = ("README.md",)  # A 目录's rules when it has no AGENTS.md or CLAUDE.md but a README.md (e.g. a scripts folder).


def dir_rules(directory) -> tuple:
    """The ``rules`` a 目录 added here gets: README.md when that is its only guide, else the default (AGENTS.md, then CLAUDE.md)."""
    try:
        if not any((Path(directory) / name).is_file() for name in ("AGENTS.md", "CLAUDE.md")) and (Path(directory) / "README.md").is_file():
            return README_RULES
    except OSError:
        pass
    return repomap.Repo.__dataclass_fields__["rules"].default


def device_target(text, device=""):
    """(alias, the absolute path on it) of what the page asked to add on a device: ``device`` with an absolute path, or a path typed
    ``<别名>:/abs``; ('', '') for a path of this machine. ValueError: a device's path that is not absolute, an alias not listed."""
    from covey.core import devices
    text = str(text or "").strip()
    if device:
        if not devices.ALIAS.match(str(device)):
            raise ValueError("设备名不对")
        if not text.startswith("/"):
            raise ValueError(f"请填写设备 {device} 上的绝对路径，例如 /home/me/project")
        return str(device), devices.normalize_remote(text)
    alias, where = repomap.device_path(text)
    if not alias and devices.device_shaped(text):
        raise ValueError("设备上的路径要写成 设备名:/绝对路径")
    return alias, where


def add_repo(state_dir, home, text, name="", note="", device="") -> str:
    """repos_add: the directory ``text`` into the map as ``name`` (the directory's name by default, then ``<名字>-<设备>``, -2, -3 on a
    clash; a ``name`` given that is taken is refused), with ``note``. On this machine an existing absolute directory: a 仓库 (``kind``
    git) when it holds ``.git``, else a 目录 (``dir``, written in place, its rules README.md when that is its only guide). On a device
    (``device``, or the path typed ``<别名>:/abs``) the device is asked (core/devices.py ``inspect_dir``, DIR_SECONDS) and the entry
    is ``<别名>:/abs``, written in place. One already in the map by its path changes nothing. The receipt."""
    from covey.core import devices
    alias, where = device_target(text, device)
    if alias:
        if not devices.enabled():
            raise ValueError("还没开设备功能，暂时加不了远端路径")
        state, kind, why = devices.inspect_dir(state_dir, alias, where, timeout=DIR_SECONDS)
        if state != "ok":
            raise ValueError(why or f"设备 {alias} 上查不了 {where}")
        path, base, rules = f"{alias}:{where}", (where.rstrip("/").rpartition("/")[2] or "dir"), None
    else:
        resolved, git = checked_directory(text)  # Before the lock: a slow disk waits here.
        path, base, kind = str(resolved), resolved.name or "repo", "git" if git else "dir"
        rules = None if git else dir_rules(resolved)
    name, note = clean_line(name, NAME_MAX), clean_line(note, NOTE_MAX)
    if "/" in name:
        raise ValueError("名字里不能有 /")
    word = repomap.KIND_WORDS.get(kind, "仓库")

    def change(repos):
        same = next((repo for repo in repos if repo.path.rstrip("/") == path.rstrip("/")), None)
        if same is not None:
            return repos, f"这个路径已在常用路径里：{same.name}"
        taken = {repo.name for repo in repos}
        if name:
            if name in taken:
                raise ValueError(f"已经有叫 {name} 的常用路径")
            chosen = name
        else:
            stem = base[:NAME_MAX - 3]
            chosen, number = stem, 2
            if alias and chosen in taken:
                chosen = f"{stem}-{alias}"[:NAME_MAX - 3]
                stem = chosen
            while chosen in taken:
                chosen, number = f"{stem}-{number}", number + 1
        mode = "worktree" if not alias and kind == "git" and any(repo.write_mode == "worktree" for repo in repos) and not any(
            repo.write_mode == "inplace" and not repo.device and repo.kind == "git" for repo in repos) else "inplace"
        added = repomap.Repo(name=chosen, path=path, note=note, write_mode=mode, added_by="owner", kind=kind, device=alias,
                             **({"rules": rules} if rules else {}))
        return [*repos, added], f"已加入常用路径：{chosen}（{('设备 ' + alias + ' 上的') if alias else ''}{word}）"

    return edit_repos(state_dir, home, change)


def set_repo(state_dir, home, name, *, note=None, status=None, write_mode=None) -> str:
    """repos_set: ``note``, ``status`` (repomap.STATUSES) and ``write_mode`` (repomap.WRITE_MODES) of the repository ``name``, those given. The receipt."""
    if status is not None and status not in repomap.STATUSES:
        raise ValueError("状态只能选可用（active）、只读（readonly）或已冻结（frozen）")
    if write_mode is not None and write_mode not in repomap.WRITE_MODES:
        raise ValueError("写入方式只能选独立 worktree（worktree）或原目录（inplace）")
    if note is None and status is None and write_mode is None:
        raise ValueError("没有要改的项")

    def change(repos):
        index = next((i for i, repo in enumerate(repos) if repo.name == name), None)
        if index is None:
            raise ValueError(f"没有叫 {name} 的常用路径")
        if write_mode == "worktree" and (repos[index].kind == "dir" or repos[index].device):
            raise ValueError("目录和设备上的路径只能原地改")
        fields = {key: value for key, value in (("note", None if note is None else clean_line(note, NOTE_MAX)),
                                                ("status", status), ("write_mode", write_mode)) if value is not None}
        # What the owner sets here is the value from now on, not one of a newer release's this one could not read (repomap.to_json).
        repos[index] = dataclasses.replace(repos[index], **fields, extra={k: v for k, v in repos[index].extra.items() if k not in fields})
        words = {"note": "用途", "status": "状态", "write_mode": "写入方式"}
        return repos, f"已改 {name}：" + "、".join(words[key] for key in fields)

    return edit_repos(state_dir, home, change)


def remove_repo(state_dir, home, name) -> str:
    """repos_remove: the repository ``name`` out of the map; the directory stays. The receipt."""
    def change(repos):
        if not any(repo.name == name for repo in repos):
            raise ValueError(f"没有叫 {name} 的常用路径")
        return [repo for repo in repos if repo.name != name], f"已从常用路径去掉 {name}，目录没有动"

    return edit_repos(state_dir, home, change)


def forget_repos(state_dir, home, pairs) -> None:
    """The old 移除 of a workspace, mirrored: the repositories of the map that are one of ``pairs`` ((name, path) of what was removed)
    out of it. Only when repos.json exists (the old calls make no file); a failure is the caller's to say."""
    if not repomap.path(state_dir).exists() or not pairs:
        return

    def change(repos):
        kept = [repo for repo in repos if (repo.name, repo.path) not in pairs]
        return kept, ""

    edit_repos(state_dir, home, change)


def live_counts(state_dir, repos) -> dict:
    """{repository name: topics running with a workdir in it}, from the running jobs' records (core/jobs.py ``running_job_records``:
    only those are read, no lock); 0 for all when they cannot be read."""
    try:
        records = running_job_records(Path(state_dir))[:500]
    except Exception:  # noqa: BLE001 - a count the page can do without
        return {}
    pairs = {(str(record.get("workdir") or ""), str(record.get("topic_id") or record.get("key") or "")) for record in records}
    return {repo.name: len({topic for workdir, topic in pairs if workdir == repo.path.rstrip("/")
                            or workdir.startswith(repo.path.rstrip("/") + "/")}) for repo in repos}


def prune_worktrees(paths) -> str:
    """worktrees_prune: exactly the worktrees ``paths`` name (absolute, or under worktree_root() as the page's ``tail``), one by one
    through app/worktrees.py ``remove_worktree``; nothing else is touched, not a directory around one, not a branch. The receipt
    lists them and each one's result; with none removed it is a refusal (ValueError)."""
    root = worktrees.worktree_root()
    lines, removed = [], 0
    for text in dict.fromkeys(paths):
        try:
            target = worktree_target(root, text)
        except ValueError as exc:
            lines.append(f"- {tail(str(text), PATH_SIZE)}：{exc}")
            continue
        why = remove_worktree(target)
        removed += not why
        lines.append(f"- {tail(str(target), PATH_SIZE)}：" + ("已删除" if not why else "没删，" + why))
    receipt = f"要删 {len(lines)} 个 worktree，删掉 {removed} 个：\n" + "\n".join(lines)
    if not removed:
        raise ValueError(receipt)
    return receipt


def proxy_replacement_page(state_dir) -> dict | None:
    """Return ``{plugin_id, page_id, title}`` when an enabled v1 plugin declares a settings page replacing top-level proxy."""
    try:
        from covey.core import app_manifest, plugin_cache, plugin_store
        paths = app_manifest.plugin_paths_for(state_dir)

        def build() -> dict | None:
            if not plugin_cache.present(paths.registry_file):
                return None
            plugins_map = plugin_store.read_registry(paths)
            if not isinstance(plugins_map, dict):
                return None
            for pid in sorted(plugins_map):
                rec = plugins_map.get(pid)
                if not isinstance(rec, dict) or not rec.get("enabled"):
                    continue
                ver = str(rec.get("current_version") or "").strip()
                if not ver:
                    continue
                try:
                    mf = plugin_store.installed_manifest(paths.plugin_version_dir(pid, ver))
                except Exception:  # noqa: BLE001 - skip unreadable plugin manifest
                    continue
                if mf is None:
                    continue
                for page in mf.settings_pages:
                    if page.replaces == PROXY_TAB:
                        return {"plugin_id": pid, "page_id": page.id, "title": page.title}
            return None

        hit = plugin_cache.kept(("proxy_replacement_page", str(paths.root)), build)
        return dict(hit) if isinstance(hit, dict) else None
    except Exception:  # noqa: BLE001 - read-only lookup never breaks settings snapshot
        return None


def build_model_catalog(choices: dict) -> list[dict]:
    """Build a compact 4-level Harness -> provider -> model -> effort tree from ``available_models`` choices (U5: no Default/推荐)."""
    from covey.core import menu_choice

    named = menu_choice.explicit(choices or {})
    if not named:
        return []
    harnesses, _, _ = menu_choice.tiers(named, next(iter(named)).partition(":")[0])
    catalog: list[dict] = []
    for harness_id, harness_label in harnesses.items():
        _, providers, _ = menu_choice.tiers(named, harness_id)
        prov_rows: list[dict] = []
        for prov_id, prov_label in providers.items():
            _, _, models = menu_choice.tiers(named, harness_id, prov_id)
            model_rows: list[dict] = []
            for key, model_label in models.items():
                entry = named.get(key) or {}
                model_id = key.partition(":")[2] or key
                efforts = [
                    {"value": val, "label": lbl}
                    for val, lbl in menu_choice.plain_budgets(entry)
                ]
                default_effort = menu_choice.plain_budget(entry)
                # A saved level the model does not list is drawn as the level it runs (core/budgets.py), as every other
                # 思考预算 row draws it: the page looks it up here instead of keeping its own order of levels.
                registered = budgets.of(entry)
                runs = {word: registered.runs(word) for word in (*EFFORT_ORDER, *budgets.RETIRED_OPTIONS)
                        if registered.levels and word not in registered.levels}
                model_rows.append({
                    "id": model_id,
                    "label": model_label,
                    "default_effort": default_effort,
                    "efforts": efforts,
                    **({"runs": runs} if runs else {}),
                })
            if model_rows:
                prov_rows.append({"id": prov_id, "label": prov_label, "models": model_rows})
        if prov_rows:
            catalog.append({"harness": harness_id, "label": harness_label, "providers": prov_rows})
    return catalog


class WebSettings:
    """The page's settings (``snapshot``) and its changes (``change``). ``env``: app/butler/butler_env.py ButlerEnv, whose ``settings``
    is ``Parts``: what they read and change through (None in a task runner, which has no page)."""

    def __init__(self, env) -> None:
        self.env = env
        self.node_aliases = None  # ((state dir, registry mtime), aliases) of node_files.
        self.project_memory_ids = None  # ((state dir, projects mtime), ids) of project_memory_files.
        self.worktrees = None  # (when, state dir, the page) of the last worktree scan (WORKTREE_CACHE).
        self.scan_lock, self.scanning = threading.Lock(), False  # A scan of the worktrees in its own thread (``worktree_view``).
        self.worktree_gen = 0  # Moved by a scan that found something new and by a prune: a source of ``stamps`` and of 常用路径's.
        self.built = {}  # part -> (its key, its data): each part of ``snapshot`` as last built (``part_key``).
        self.running = {}  # part -> its build's thread while it reads past a build's PART_SECONDS (``snapshot``).
        self.late_gen = 0  # Moved by a part built after its build had gone on without it: a source of ``stamps``.
        self.read_lock = threading.Lock()  # The parts built side by side read the butler's settings and the model choices once.
        # The home (v52): its files read again only when they moved (core/home_files.py Reader), shared with the home_files item;
        # the stamps of its files (``home_stamps``: (monotonic when, the home, stamps)) and whether a look at them is under way;
        # ``home_gen`` moved by each write of the page's to them or to home.json; the repositories' previews (repo_rules_peek); the
        # last save's or restore's outcome (the home_files item's ``result``); the snapshots' texts the 历史 compares (v55).
        self.reader = home_files.Reader()
        self.home_lock, self.home_seen, self.home_looking, self.home_gen = threading.Lock(), None, False, 0
        self.autonomy_seen = None  # (minute, key) of ``autonomy_stamp``.
        self.peeks, self.home_result, self.shots = {}, None, {}
        self.usage_lock, self.usage_cache = threading.Lock(), None

    @property
    def parts(self):
        return getattr(self.env, "settings", None)

    def apps(self) -> dict:
        """The Bridge's Harness apps by name ({} without them)."""
        return getattr(getattr(self.env, "topics", None), "apps", {}) or {}

    def context(self):
        """The Bridge's default Harness's context (state_dir, profile, default_workdir), as a card's click gets one."""
        topics = self.env.topics
        apps = getattr(topics, "apps", {}) or {}
        app = apps.get(getattr(topics, "default", "")) or next(iter(apps.values()), None)
        base = getattr(getattr(app, "harness", None), "context", None)
        return SimpleNamespace(state_dir=Path(self.env.state_dir), profile=getattr(base, "profile", None) or self.env.profile,
                               default_workdir=getattr(base, "default_workdir", None))

    def sources(self, ctx) -> list:
        """Every path the page's settings read their state from, all tabs together (``tab_sources``), each once, in the tabs' order:
        what ``stamps`` stats each second. A directory stands for the records in it (a group, a 代答 contact, a launch form: every
        write there is a rename, which moves the directory's mtime), so a tab never lists a folder's files one by one."""
        found = []
        for paths in self.tab_sources(ctx).values():
            found.extend(path for path in paths if path not in found)
        return found

    def tab_sources(self, ctx) -> dict:
        """{tab: [path]}: the state a tab of ``snapshot`` reads (``CONFIG`` also the 新话题 choices the page's chat box takes, ``launch``),
        fixed paths only: nothing is listed or read here, so ``stamps`` stays a few stats. 设备's per-node files come from the
        registry (read again only when its mtime moved)."""
        from covey.app.web.web_panels import checks_path, joins_path
        from covey.core import app_manifest, devices, lanes, nodes, proxy as proxy_records
        from covey.core.workspaces import config_path
        state = Path(ctx.state_dir)
        plugin_registry = app_manifest.plugin_paths_for(state).registry_file
        lane_paths = [lanes.config_path(state)] if lanes.enabled() else []
        return {
            # 管家 and 新话题 rows, 辅助模型 (its record), the model choices (the launch card's forms, last launches, the model menu's
            # cache, the recent selections) and what the 工作区 names list reads; this bot's upgrader (``ops``' ``upgrade``, page_ops).
            CONFIG: [butler_settings.path(state), core_failover.path(state), worker_failover.pool_rules.path(state), assist_records.path(state), config_path(state), state / "launch-defaults.json",
                     state / "launch-defaults", state / "launch-models", state / "model-settings", state / "model-usage.json",
                     state / self_upgrade.CONFIG, plugin_registry, *lane_paths, *self.extension_paths(state)],
            REPOS: [repomap.path(state), config_path(state), state / "jobs" / ".index",  # The topics that run in a repository.
                    devices.config_path()],  # The devices a path may be added on.
            NODES: [nodes.nodes_dir(state) / "registry.json", joins_path(state), *self.node_files(state),
                    devices.config_path(), checks_path(state), *self.device_files(state)],
            PROXY_TAB: [proxy_records.proxy_dir(state) / "settings.json", proxy_records.proxy_dir(state) / "contacts",
                        proxy_records.proxy_dir(state) / "web-login.json",  # The page's QR login (T1001).
                        proxy_records.proxy_dir(state) / "batches"],  # The replies held back each contact's row carries (v95).
            # home.json and the change of home's record (v54); the home's own files are ``home_sources``, stamped coarsely (``home_stamps``).
            HOME: [homes.path(state), switch_records.path(state)],
            # 能做什么 reads each feature's own switch (the environment: fixed while the Bridge runs) and the butler's and 代答's settings.
            ABOUT_PART: [butler_settings.path(state), proxy_records.proxy_dir(state) / "settings.json",
                         *self.project_memory_files(state)],
        }

    def node_files(self, state) -> list:
        """The link and latest sample of each node of the registry (the 设备 lines) and its folder of minute rows (the charts, data
        contract v50: a new day's file moves it; the rows a minute brings come with the latest sample's stamp, ``coarse``): the
        aliases are read from the registry only when its mtime moved, kept in between (``node_aliases``)."""
        from covey.core import nodes
        registry = nodes.nodes_dir(state) / "registry.json"
        try:
            stamp = registry.stat().st_mtime_ns
        except OSError:
            stamp = 0
        kept = self.node_aliases
        if kept is None or kept[0] != (str(state), stamp):
            kept = self.node_aliases = ((str(state), stamp), [alias for alias in nodes.active(state) if nodes.ALIAS.match(alias)])  # Never raises: read_object.
        return [nodes.node_dir(state, alias) / name for alias in kept[1] for name in ("link.json", "latest.json", "minutes")]

    def project_memory_files(self, state) -> list:
        """The state paths read by ``project_memory.diagnose_waterline`` (projects/ and each project's directory, plus
        memory/.rev): cached on the ``projects`` directory mtime so idle polls stay a single stat."""
        root = projects.folder(state)
        try:
            stamp = root.stat().st_mtime_ns
        except OSError:
            stamp = 0
        kept = self.project_memory_ids
        if kept is None or kept[0] != (str(state), stamp):
            ids = []
            try:
                for entry in sorted(root.iterdir(), key=lambda p: p.name):
                    if entry.name.endswith(".json") and not entry.is_symlink():
                        pid = entry.name[:-5]
                        if projects.valid_id(pid):
                            ids.append(pid)
            except OSError:
                ids = []
            kept = self.project_memory_ids = ((str(state), stamp), ids)
        return [root, memstore.rev_path(state), *(root / pid for pid in kept[1])]

    @staticmethod
    def device_files(state) -> list:
        """The last look and the last 体检 of each device of devices.json (the 设备 rows): its aliases from core/devices.py ``current``,
        which reads the file again only when it changed; none with devices off or a file that cannot be read."""
        from covey.core import devices
        try:
            config = devices.current()
        except devices.DeviceConfigError:
            return []
        return [devices.device_dir(state, alias) / name for alias in sorted({*config.devices, *config.watched})
                for name in ("health.json", "profile.json")]

    def stamps(self) -> tuple:
        """What a change of the settings shows in, read each second (the pass thread, app/web/web_sync.py settings_items): one stat of each
        path ``sources`` lists, for every tab, so a change of a group, a node, the 代答 or the 新话题 choices moves it as the butler's
        own settings do. A path's stamp is (mtime_ns, size), 0 for one that is not there; never raises. Three files change all the
        time while the bot works, and one stamp each per COARSE_SECONDS keeps them from pushing the item every second: the jobs'
        index (a repository's running topics) and a node's latest sample (``coarse``). The home's own files (on the network disk)
        last: ``home_stamps``, at most every HOME_SECONDS."""
        ctx = SimpleNamespace(state_dir=Path(self.env.state_dir), default_workdir=self.workdir())
        out = [self.stamp(path) for path in self.sources(ctx)]
        from covey.core import loops
        degraded = tuple(
            (row["name"], row["consecutive_failures"], row["backoff_seconds"], row["last_error"])
            for row in loops.degraded_workers(self.env.runtime)
        )
        return (*out, self.worktree_gen, (self.late_gen, degraded) if degraded else self.late_gen,
                self.home_stamps(ctx), self.recent_stamp(ctx), self.autonomy_stamp(ctx))

    def workdir(self):
        """The home (the default Harness's ``default_workdir``), None when it cannot be told."""
        try:
            return self.context().default_workdir
        except Exception:  # noqa: BLE001 - no home block then
            return None

    @staticmethod
    def home_sources(home) -> list:
        """The home's own files the home block reads (core/home_files.py ``page``): AGENTS.md, CLAUDE.md, .ignore, the mark of a
        home Covey made and ``.skills`` (a skill two levels down is seen by the full look's build, once a minute)."""
        home = Path(home)
        return [home / home_files.AGENTS, home / home_files.CLAUDE, home / home_files.IGNORE, home / homes.SEED_MARK,
                home / ".skills"]

    def home_stamps(self, ctx, wait=HOME_STAT_SECONDS) -> tuple:
        """(``home_gen``, the stamps of ``home_sources``): the home is on the network disk, so its files are stat'ed at most every
        HOME_SECONDS, in a thread of their own waited for ``wait`` seconds; one slower than that keeps this round's stamps as they
        were and brings its own when it ends (the next round has them). Never raises."""
        home = getattr(ctx, "default_workdir", None)
        if not home:
            return (self.home_gen,)
        home, clock = str(home), time.monotonic()
        with self.home_lock:
            kept = self.home_seen if self.home_seen is not None and self.home_seen[1] == home else None
            if (kept is not None and 0 <= clock - kept[0] < HOME_SECONDS) or self.home_looking:
                return (self.home_gen, *(kept[2] if kept else ()))
            self.home_looking = True
        done = threading.Event()

        def look():
            found = None
            try:
                found = tuple(self.stamp(path) for path in self.home_sources(home))  # ``stamp`` never raises.
            finally:
                with self.home_lock:
                    self.home_looking = False
                    if found is not None:
                        self.home_seen = (time.monotonic(), home, found)
                done.set()
        threading.Thread(target=look, name="web-settings-home-stamps", daemon=True).start()
        done.wait(wait)
        with self.home_lock:
            kept = self.home_seen if self.home_seen is not None and self.home_seen[1] == home else None
            return (self.home_gen, *(kept[2] if kept else ()))

    def home_moved(self) -> None:
        """A write of the page's to the home's files or home.json: the home block and the home_files item are built again."""
        with self.home_lock:
            self.home_gen += 1
            self.home_seen = None

    def recent_stamp(self, ctx):
        """What 托管与等待's list of the cards that went on by themselves is built from (app/web/web_autonomy.py ``stamp``): the
        questions' and the jobs' indexes in memory, not a path, so ``stamps`` stays a few stats and 配置 is built again only when
        a card went on, was stopped or chosen again, or its turn moved. 0 when the indexes cannot be read now (the next look tries)."""
        try:
            return web_autonomy.stamp(ctx.state_dir)
        except Exception as exc:  # noqa: BLE001 - ``stamps`` never raises; the list is read at the next build
            self.env.runtime.log(f"web settings autonomy stamp unreadable: {type(exc).__name__}")
            return 0

    def autonomy_stamp(self, ctx):
        """What 托管's 此刻生效 (``config.autonomy_v2``'s ``now``) shows, read once a minute: it moves as a window opens or ends with
        the file unchanged (a change of the file moves its own stamp). 0 when the settings cannot be read now (the next minute
        tries again)."""
        now = time.time()
        if self.autonomy_seen is not None and self.autonomy_seen[0] == int(now // 60):
            return self.autonomy_seen[1]
        try:
            found = night_auto_advance.window(butler_settings.load(ctx.state_dir), now)
        except Exception as exc:  # noqa: BLE001 - ``stamps`` never raises; 此刻生效 is read at the next build
            self.env.runtime.log(f"web settings autonomy state unreadable: {type(exc).__name__}")
            return 0
        key = None if found is None else (found.mode, found.level, found.label, found.start, found.end)
        self.autonomy_seen = (int(now // 60), key)
        return key

    @classmethod
    def stamp(cls, path):
        """One path's stamp as ``stamps`` has it: (mtime_ns, size), the minute for one that changes all the time (``coarse``), 0 when
        it is not there."""
        try:
            stat = path.stat()
        except OSError:
            return 0
        return stat.st_mtime_ns // (COARSE_SECONDS * 10 ** 9) if cls.coarse(path) else (stat.st_mtime_ns, stat.st_size)

    @staticmethod
    def coarse(path) -> bool:
        return path.name in ("latest.json", "link.json", projects.FOLDER) or path.parts[-2:] == ("jobs", ".index")

    def part_sources(self, ctx) -> dict:
        """{part: [path]}: the files each part of ``snapshot`` reads (``tab_sources``): 代答 also the model choices (配置's), the
        page's chat box's ``launch`` and the old 工作区 page also 常用路径's (the workspaces, the devices)."""
        tabs = self.tab_sources(ctx)
        both = [*tabs[CONFIG], *tabs[REPOS]]
        return {**tabs, PROXY_TAB: [*tabs[PROXY_TAB], *tabs[CONFIG]], "launch": both, WORKSPACE: both}

    def part_key(self, ctx, part, chat, sources, path_stamps=None, home_stamp=None) -> tuple:
        """What a part was built from: the state directory, the chat, its sources' stamps (``sources``: part_sources) and, for
        常用路径, the worktrees' scan (``worktree_gen``); for 配置 also the cards that went on lately (``recent_stamp``) and the
        托管 window open now (``autonomy_stamp``: it opens and ends with the file as it was)."""
        if path_stamps is None:
            stamps = tuple(self.stamp(path) for path in sources.get(part, ()))
        else:
            stamps = tuple(path_stamps[path] for path in sources.get(part, ()))
        home_part = (self.home_stamps(ctx) if home_stamp is None else home_stamp) if part == HOME else 0
        recent = (self.recent_stamp(ctx), self.autonomy_stamp(ctx)) if part == CONFIG else 0
        return (str(ctx.state_dir), chat, stamps, self.worktree_gen if part == REPOS else 0, home_part, recent)

    # -- the snapshot ------------------------------------------------------------------------------------------------------------

    def snapshot(self, chat, now=None, fresh=True, background=False, wait=PART_SECONDS, need=None) -> dict:
        """The item's data: {tabs: [{key, label}], feishu, <tab key>: what it shows}. ``fresh``: every part built again (a full look; a
        caller that wants the settings as they are now); else only the parts whose files moved since they were built (``part_key``),
        the others as they were. ``background``: the worktrees, once scanned, are scanned again in a thread of their own
        (``worktree_view``), not in this build. The parts are built side by side, each in a thread of its own, waited for ``wait``
        seconds in all: one still reading then is shown as last built (SLOW_PART before it ever was) and is not built again while its
        thread lives; when it ends it keeps what it read and moves ``stamps`` (``late_gen``), so the next push has it. ``need``
        (T1001): the parts this build is for (``parts_of`` an operation's, or none for a look of the pass thread); a part built before
        that is not among them is waited for PART_GRACE at most, else shown as last built and pushed again once it is read. None:
        every part waited for ``wait``, as before."""
        now = time.time() if now is None else now
        began = time.monotonic()
        ctx = self.context()
        tabs = web_tabs(ctx.state_dir)
        labels = {**LABELS, PROXY_TAB: PROXY_LABEL}
        proxy_redirect = proxy_replacement_page(ctx.state_dir)
        # 代答's part is built whenever this deployment has 代答: the chat area reads its contacts' targets and held replies (v95).
        # Only its tab goes when an enabled plugin's settings page replaces it (``proxy_redirect``).
        proxy_part = [PROXY_TAB] if self.proxy_panel() is not None else []
        shown = [*tabs, *(proxy_part if proxy_redirect is None else [])]
        # ``ops``: the page's operations this Covey does (core/web_sync.py KINDS, data contract v34), so a page shows a button only
        # for what is done (收尾、停止 of a project, 不对 on a memory line) and an older Covey's page stays as it was. ``contract``: the
        # data contract version this Covey speaks (core/web_sync.py CONTRACT_VERSION), so a page knows which Covey it shows.
        from covey.core import loops
        degraded = loops.degraded_workers(self.env.runtime)
        data = {"tabs": [{"key": tab, "label": labels[tab]} for tab in shown], "feishu": self.feishu(),
                "feishu_enabled": bool(getattr(self.env.runtime, "feishu_enabled", True)),
                "ops": page_ops(ctx.state_dir), "contract": web_sync.CONTRACT_VERSION,
                **({"worker_health": degraded} if degraded else {}),
                **({"proxy_redirect": proxy_redirect} if proxy_redirect is not None else {})}
        read = {}  # What the parts built now share: the butler's settings and the model choices, read once.
        shared_lock = threading.Lock()

        def shared(name, load):
            with shared_lock:
                if name not in read:
                    read[name] = load()
                return read[name]

        def settings():
            return shared("settings", lambda: butler_harness.drawn(butler_settings.load(ctx.state_dir), self.apps()))  # Never saved.

        def choices():
            return shared("choices", lambda: self.choices(ctx))
        build = {"launch": lambda: web_launch.catalog(self.env, ctx, chat, choices=choices()),  # 开新话题's choices for the page's chat box (v17), not a tab.
                 CONFIG: lambda: self.config(ctx, settings(), choices(), chat),
                 REPOS: lambda: self.repos(ctx, now, background),
                 NODES: lambda: self.nodes(ctx),
                 PROXY_TAB: lambda: web_panels.proxy_tab(ctx, self.proxy_panel(), row, LIMIT),
                 # The old 工作区 page, for a page that still draws it (v43: ``repos`` is the tab now). Old contract R2: retire when every
                 # page in use says ``contract`` 43 or newer (core/web_sync.py CONTRACT_VERSION, docs/compat.md 弃用预告), with change_workspace_* below.
                 WORKSPACE: lambda: self.workspaces(ctx, settings()),
                 HOME: lambda: self.home(ctx),  # The home block (v52), no tab.
                 ABOUT_PART: lambda: self.about(ctx)}  # 能做什么 (optional), no tab.
        all_parts = ("launch", *tabs, *proxy_part, WORKSPACE, HOME, ABOUT_PART)
        sources = self.part_sources(ctx)
        path_stamps = {}
        for part in all_parts:
            for path in sources.get(part, ()):
                if path not in path_stamps:
                    path_stamps[path] = self.stamp(path)
        cache_active = file_cache.active() is not None
        cache_keep = file_cache._keeping() if cache_active else False
        done = threading.Event()  # Set once this build has gone on: a part that ends after it is late.
        found, took = {}, {}

        def one(part, key):
            start = time.monotonic()
            scope = file_cache.reading(keep=cache_keep) if cache_active else contextlib.nullcontext()
            try:
                with scope:
                    try:
                        made = build[part]()
                    except Exception as exc:  # noqa: BLE001 - one part that cannot be read leaves the others
                        self.env.runtime.log(f"web settings tab {part} unreadable: {type(exc).__name__}")
                        self.built.pop(part, None)  # Built again next time.
                        found[part] = None
                        return
                    self.built[part] = (key, made)
                    found[part] = made
                    took[part] = f"{part}={(time.monotonic() - start) * 1000:.0f}ms"
            finally:
                with self.read_lock:
                    if self.running.get(part) is threading.current_thread():
                        del self.running[part]
                    if done.is_set():  # It ended after its build: the next push has what it read.
                        self.late_gen += 1
                        self.env.runtime.log(f"web settings tab {part} came back after {time.monotonic() - start:.0f} s")
        started = []
        for part in all_parts:
            with self.read_lock:
                busy = self.running.get(part)
            if busy is not None and busy.is_alive():
                continue  # Still reading from an earlier build: shown as it was.
            home_stamp = self.home_stamps(ctx) if part == HOME else None
            key = self.part_key(ctx, part, chat, sources, path_stamps=path_stamps, home_stamp=home_stamp)
            kept = self.built.get(part)
            if not fresh and kept is not None and kept[0] == key:
                found[part] = kept[1]
                continue
            worker = threading.Thread(target=one, args=(part, key), name=f"web-settings-{part}", daemon=True)
            with self.read_lock:
                self.running[part] = worker
            worker.start()
            started.append((part, worker))
        deadline = began + wait
        grace = began + min(wait, PART_GRACE)
        waited = set()
        for part, worker in started:
            if need is not None and part not in need and part in self.built:
                # Not what this build is for: a moment (PART_GRACE), then as last built, pushed again once it is read (late_gen).
                worker.join(max(0.0, grace - time.monotonic()))
                continue
            waited.add(part)
            worker.join(max(0.0, deadline - time.monotonic()))
        with self.read_lock:
            done.set()
            late = [part for part in all_parts if part not in found and (part in waited or need is None)]
        for part in all_parts:
            if part in found and found[part] is not None:
                data[part] = found[part]
            elif part in found:  # Could not be read.
                if part not in OPTIONAL_PARTS:
                    data[part] = {"error": "这一页现在读不出来，稍后刷新再看"}
            else:  # Still reading: as it was last built.
                kept = self.built.get(part)
                if kept is not None:
                    data[part] = kept[1]
                elif part not in OPTIONAL_PARTS:
                    data[part] = {"error": SLOW_PART}
        if late:
            self.env.runtime.log(f"web settings tabs {' '.join(late)} still reading after {wait:g} s: shown as last built")
        spent = time.monotonic() - began
        if spent >= SLOW_BUILD:
            words = [took[part] for part in all_parts if part in took] + [f"{part}=late" for part in late]
            self.env.runtime.log(f"web settings built in {spent * 1000:.0f}ms: {' '.join(words) or 'nothing new'}")
        return data

    def about(self, ctx) -> dict:
        """What this deployment can do (``about``): app/panels/about_panel.py ``facts`` ({host, harnesses, down, groups, features,
        extensions, state_dir}), but ``state_dir`` as its tail (PATH_SIZE characters, as the 常用路径's), not the whole local path."""
        from covey.app.panels import about_panel
        found = about_panel.facts(ctx.state_dir, self.apps(), self.env.runtime)
        out = {**found, "state_dir": tail(str(found.get("state_dir") or ""), PATH_SIZE)}
        try:
            diag = project_memory.diagnose_waterline(ctx.state_dir)
            if diag.get("flagged_count"):
                out["project_memory"] = diag
        except (OSError, ValueError, TypeError):
            pass
        return out

    def home(self, ctx) -> dict:
        """The home block (v52, SettingsHomePage): core/home_files.py ``page`` of the home (``default_workdir``), its files read
        through ``reader`` (again only when they moved)."""
        if not ctx.default_workdir:
            return {"error": "这个部署没有主目录"}
        page = home_files.page(ctx.state_dir, homes.home_dir(ctx.default_workdir), self.reader)
        # v54: the change of home (app/launch/home_switch.py): where it is, and whether this deployment's Manager can make one.
        page["switch"] = home_switch.view(ctx.state_dir)
        page["can"] = {**page["can"], "switch": home_switch.can_switch(ctx.state_dir, ctx.default_workdir)}
        return page

    def warm(self) -> bool:
        """The home block built once in the background as the Bridge starts (app/web/web_sync.py ``threads``): a part never built is
        waited for PART_SECONDS by the push before a setting's ack, and the home is on the network disk. Kept as ``snapshot``
        keeps a part (``built``, the key it was built from); nothing when a build of it is under way. Whether it was built."""
        if self.parts is None:
            return False
        with self.read_lock:
            busy = self.running.get(HOME)
            if busy is not None and busy.is_alive():
                return False
            self.running[HOME] = threading.current_thread()
        try:
            ctx = self.context()
            key = self.part_key(ctx, HOME, self.owner_chat(), self.part_sources(ctx))
            self.built[HOME] = (key, self.home(ctx))
            return True
        except Exception as exc:  # noqa: BLE001 - the first push builds it then
            self.env.runtime.log(f"web settings home not warmed: {type(exc).__name__}")
            return False
        finally:
            with self.read_lock:
                if self.running.get(HOME) is threading.current_thread():
                    del self.running[HOME]

    def owner_chat(self) -> str:
        """The owner's primary space, as the pushes build the item for it ('' when not known yet)."""
        try:
            return str(self.env.runtime.access.owner_space() or "")
        except Exception:  # noqa: BLE001
            return ""

    def home_files(self) -> dict | None:
        """The ``home_files`` item (v52, HomeFiles: core/home_files.py ``files``): AGENTS.md's text and its owner's part, the
        snapshots, the log, the repositories' previews, the snapshots' texts asked for (v55), the last save's outcome and the
        roles' rules (v57, ``roles``: app/memory/rule_layers.py); None without a home."""
        home = self.workdir()
        if not home:
            return None
        with self.home_lock:
            peeks, result, shots = dict(self.peeks), self.home_result, dict(self.shots)
        item = home_files.files(self.env.state_dir, homes.home_dir(home), self.reader, peeks, result, shots)
        agents = item.get("agents") or {}
        text = agents.get("text") if agents and not agents.get("error") else None
        agent, butler_agent = self.agent_names()
        try:
            item["roles"] = rule_layers.roles(self.env.state_dir, agents=text, own=agents.get("own") if text is not None else None,
                                              agent=agent, butler_agent=butler_agent)
        except Exception:  # noqa: BLE001 - the home's files are pushed without it
            pass
        return item

    def agent_names(self) -> tuple[str, str]:
        """(a topic's and a lead's, the butler's) Harness as the rules call it (its spec's ``prompt_agent_name``); Claude Code
        when not known."""
        def name(app):
            return str(getattr(getattr(getattr(app, "harness", None), "spec", None), "prompt_agent_name", "") or "")
        apps = self.apps()
        default = apps.get(getattr(getattr(self.env, "topics", None), "default", "")) or next(iter(apps.values()), None)
        try:
            _, butler_app = butler_harness.chosen(self.env.state_dir, apps)
        except Exception:  # noqa: BLE001
            butler_app = None
        topic = name(default) or "Claude Code"
        return topic, name(butler_app) or topic

    def role_stamps(self) -> tuple:
        """What the ``home_files`` item's ``roles`` is read from: the additions, their kept copies and the memory's rev."""
        state = Path(self.env.state_dir)
        return tuple(self.stamp(path) for path in (*(role_rules.path(state, role) for role in role_rules.ROLES),
                                                     state / role_rules.FOLDER / role_rules.HISTORY, memstore.rev_path(state)))

    def home_files_stamps(self) -> tuple:
        """What the ``home_files`` item is built from: the home's stamps (``home_stamps``, coarse), log.jsonl's, the previews, the
        snapshots' texts asked for and the last outcome. Never raises."""
        state = Path(self.env.state_dir)
        ctx = SimpleNamespace(state_dir=state, default_workdir=self.workdir())
        home = self.home_stamps(ctx)
        with self.home_lock:
            peeks = tuple((name, peek.get("sha"), peek.get("at")) for name, peek in self.peeks.items())
            shots = tuple((key, shot.get("sha")) for key, shot in self.shots.items())
            result = dict(self.home_result or {})
        return (home, self.stamp(state / home_files.FOLDER / home_files.LOG), peeks, shots, result.get("op"), result.get("at"),
                self.role_stamps())

    def feishu(self) -> str:
        app_id = str(getattr(self.env.runtime.access, "app_id", "") or "")
        return APPLINK + app_id if app_id else ""

    def choices(self, ctx):
        from covey.app.launch_models import available_models
        return available_models(self.env.topics, ctx)

    def panel(self):
        """The rules of 配置 (app/web/web_rules.py SettingsRules)."""
        return self.parts.rules

    def proxy_panel(self):
        """The 代答 card's panel (app/proxy/proxy_panel.py) when this deployment has a sender, else None."""
        from covey.app.proxy.proxy_send import available
        state_dir = getattr(self.env, "state_dir", None)
        if not available(state_dir) or self.parts is None:
            return None
        return self.parts.proxy

    def _usage_scan(self, now: float) -> dict:
        from covey.app.panels import weekly_usage
        from covey.cards.weekly_usage import total_tokens
        from covey.core.jobs import jobs_dir
        from covey.core.model_names import model_name
        from covey.core.state import epoch_seconds
        from covey.core.store import directory_store

        state = Path(self.env.state_dir)
        titles = {name: harness.spec.title for name, harness in (getattr(self.env.topics, "harnesses", {}) or {}).items()}
        store = directory_store(jobs_dir(state))
        cache_key = (str(state), store.stamp(), tuple(sorted(titles.items())), float(now))
        with self.usage_lock:
            cached = self.usage_cache
            if cached is not None and cached[0] == cache_key:
                return cached[1]

        week_since = now - weekly_usage.WINDOW_DAYS * 86400
        labels, starts = zip(*weekly_usage.local_days(now, weekly_usage.HISTORY_DAYS))
        start = starts[0]
        days = [weekly_usage.figures(date=label, topics=set()) for label in labels]
        spans = [weekly_usage.figures(days=n, since=labels[-n], topics=set(), harnesses={}) for n in weekly_usage.SPANS]
        oldest = {"at": None, "before": False}
        by_topic = [collections.defaultdict(lambda: [0, 0]) for _ in labels]
        by_model = [collections.defaultdict(lambda: [0, 0, 0, 0]) for _ in labels]
        chats = {}
        week_records = []

        def recent(fields):
            if (at := epoch_seconds(fields.get("updated_at"))) is not None and at < start:
                oldest["before"] = True
                return False
            return True

        def take(record):
            at = weekly_usage.created_at(record)
            if at is None:
                return False
            oldest["at"] = at if oldest["at"] is None else min(oldest["at"], at)
            oldest["before"] = oldest["before"] or at < start
            if at >= week_since:
                week_records.append(record)
            if not weekly_usage.counted(record, start, now, titles):
                return False
            day = bisect.bisect_right(starts, at) - 1
            counts = weekly_usage.job_tokens(record)
            topic = record.get("topic_id") if isinstance(record.get("topic_id"), str) else None
            weekly_usage.add(days[day], counts, topic)
            for span in spans:
                if day >= weekly_usage.HISTORY_DAYS - span["days"]:
                    weekly_usage.add(span, counts, topic)
                    weekly_usage.add(span["harnesses"].setdefault(weekly_usage.harness_of(record), weekly_usage.figures()), counts)
            tokens = total_tokens(counts) if counts else 0
            t_row = by_topic[day][topic or ""]
            t_row[0], t_row[1] = t_row[0] + 1, t_row[1] + tokens
            chats.setdefault(topic or "", str(record.get("chat_id") or ""))
            m_row = by_model[day][(weekly_usage.harness_of(record), model_name(record.get("model")))]
            m_row[0], m_row[1] = m_row[0] + 1, m_row[1] + tokens
            if counts:
                m_row[2], m_row[3] = m_row[2] + counts["input_tokens"], m_row[3] + counts["cache_read_tokens"]
            return False

        store.query(take, narrow=recent, readonly=True)
        for row in days + spans:
            row["topics"] = len(row["topics"])
        for span in spans:
            span["harnesses"] = sorted(
                ({"title": titles.get(name, name), **row} for name, row in span["harnesses"].items()),
                key=lambda row: (-row["tasks"], -row["tokens"], row["title"]),
            )
        first = None if oldest["before"] or oldest["at"] is None else time.strftime("%Y-%m-%d", time.localtime(oldest["at"]))
        bundle = {
            "state": state,
            "titles": titles,
            "week_records": week_records,
            "days": days,
            "spans": spans,
            "first": first,
            "by_topic": by_topic,
            "by_model": by_model,
            "chats": chats,
            "detail": None,
        }
        with self.usage_lock:
            self.usage_cache = (cache_key, bundle)
        return bundle

    def usage(self, now=None) -> dict:
        """本周用量 as the bot menu's card counts it (app/panels/weekly_usage.py ``summarize`` over the job records of the window), for the
        page's own 本周用量 (the page summed its pushed turns, 8.41B against the card's 9.43B); ``history`` (v26): the same count by
        local day and the page's ranges, for its 用量 page (weekly_usage.py ``history``)."""
        from covey.app.panels import weekly_usage
        now = time.time() if now is None else now
        bundle = self._usage_scan(now)
        found = weekly_usage.summarize(bundle["week_records"], now, bundle["titles"])
        history = {
            "days": [dict(d) for d in bundle["days"]],
            "spans": [dict(s) for s in bundle["spans"]],
            "first": bundle["first"],
        }
        return {**found, "outcomes": dict(found["outcomes"]), "ended": dict(found["ended"]), "at": now, "history": history}

    def usage_detail(self, now=None) -> dict:
        """用量明细 (data contract v51) for the 用量 page: the same days as ``usage``'s ``history`` (weekly_usage.py ``history`` with
        ``detail``), each with its tasks by topic and by model, and the topics, models and projects they point at; no ``spans``, as
        the page sums whichever days it shows. ``at``: when it was counted."""
        from covey.app.panels import weekly_usage
        now = time.time() if now is None else now
        bundle = self._usage_scan(now)
        with self.usage_lock:
            detail = bundle["detail"]
        if detail is None:
            detail_days = [dict(d) for d in bundle["days"]]
            extra = weekly_usage.detail_of(
                bundle["state"],
                detail_days,
                bundle["by_topic"],
                bundle["by_model"],
                bundle["chats"],
                bundle["titles"],
            )
            detail = {"days": detail_days, "first": bundle["first"], **extra}
            with self.usage_lock:
                bundle["detail"] = detail
        return {"at": now, **detail}

    # -- the extensions' sections of 配置 (data contract v64) ---------------------------------------------------------------------

    def features(self) -> tuple:
        """The enabled extensions' feature objects that add a section to 配置: each has ``web_settings(ctx)`` (its section, or
        None while it shows none) and ``web_change(ctx, row, value)`` (one change; its receipt, ValueError why not), and may have
        ``web_settings_paths(state_dir)`` (the files its section reads, so the part is built again when they move)."""
        return tuple(f for f in getattr(self.env, "features", ()) or ()
                     if callable(getattr(f, "web_settings", None)) and callable(getattr(f, "web_change", None)))

    def extension_paths(self, state) -> list:
        found = []
        for feature in self.features():
            try:
                found += [Path(path) for path in getattr(feature, "web_settings_paths", lambda _: ())(state)]
            except Exception as exc:  # noqa: BLE001 - its section is then built on the other files' moves alone
                self.env.runtime.log(f"web settings extension paths unreadable: {type(exc).__name__}")
        return found

    def extensions(self, ctx) -> list:
        """配置's sections the extensions add (v64): [{key, title, note, rows: [{id, label, kind: text|select, value, options:
        [{value, label}], hint}]}], each as its feature draws it; one that fails or is not well formed is left out."""
        found = []
        for feature in self.features():
            try:
                section = feature.web_settings(ctx)
            except Exception as exc:  # noqa: BLE001 - the rest of 配置 goes on
                self.env.runtime.log(f"web settings extension section unreadable: {type(exc).__name__}")
                continue
            if isinstance(section, dict) and isinstance(section.get("key"), str) and isinstance(section.get("rows"), list):
                found.append(section)
        return found

    def change_extension(self, ctx, payload) -> str:
        """One row of an extension's section of 配置 changed on the page: {section, row, value}, handed to the feature whose
        section it is (``web_change``)."""
        key, row, value = (str(payload.get(name) or "") for name in ("section", "row", "value"))
        if not key or not row:
            raise ValueError(GONE)
        for feature in self.features():
            try:
                section = feature.web_settings(ctx)
            except Exception:  # noqa: BLE001 - not this one (``extensions`` logged it)
                continue
            if isinstance(section, dict) and section.get("key") == key:
                return feature.web_change(ctx, row, value)
        raise ValueError(GONE)

    def config(self, ctx, settings, choices, chat) -> dict:
        """配置 (v22) with every section open: ``topic`` (新话题), ``main``
        (管家, unless COVEY_BUTLER=0 and projects off; titled 管家和负责人 with COVEY_PROJECTS=1, its ``note``
        ROLES_NOTE; no ``lead`` any more, no ``review`` since 独立复核 was taken out),
        ``assist`` (辅助模型, always: ``assist``; an older page leaves it out), each with its ``title``; under 更多 (``more``) 子
        Agent while a default role runs on Claude Code (app/web/web_rules.py ``claude_used``), else none; ``summary`` one line
        of each use's model (cards/settings_rows.py ``config_subtitle``)."""
        on, leads = butler.enabled(), projects.enabled()
        found = {"summary": settings_rows.config_subtitle(settings, choices, on, leads),
                 "topic": {"title": settings_rows.SECTIONS[settings_rows.TOPIC_PART], **self.topic(ctx, settings, choices, chat)}}
        if on or leads:
            found["main"] = {"title": settings_rows.section_title(settings_rows.BUTLER_PART, on, leads), **self.butler(ctx, settings, choices),
                             **({"note": settings_rows.ROLES_NOTE} if leads else {})}
            found["backup"] = self.backup(ctx, settings, choices)
        try:  # 干活话题备用池: whether the butler is on or not (it is topics' own).
            found["worker_failover"] = self.worker_failover(ctx, settings)
        except Exception as exc:  # noqa: BLE001 - the rest of 配置 goes on
            self.env.runtime.log(f"web settings worker failover unreadable: {type(exc).__name__}")
        try:  # 辅助模型: whether the butler is on or not (the background calls run without it).
            found["assist"] = self.assist(ctx, settings, choices)
        except Exception as exc:  # noqa: BLE001 - the rest of 配置 goes on
            self.env.runtime.log(f"web settings assist unreadable: {type(exc).__name__}")
        # 子 Agent only while a default role runs on Claude Code (T1001: another Harness's owner saw it and it meant nothing to him).
        sub = self.panel().claude_used(ctx, settings, choices, chat)
        try:  # What each Harness pick would show, so the page swaps it in at once (T1001); without it the page waits for the push.
            ahead = self.harness_next(ctx, found, choices, chat)
        except Exception as exc:  # noqa: BLE001 - the page then waits for the save as before
            self.env.runtime.log(f"web settings harness_next unreadable: {type(exc).__name__}")
            ahead = {}
        extensions = self.extensions(ctx)  # The extensions' own sections (v64): a page before it leaves them out.
        reminders = rows_of([settings_rows.digest_times_setting(settings), settings_rows.quiet_hours_setting(settings)])
        auto_upgrade = {**row(settings_rows.auto_upgrade_setting(settings), True),
                        "when": web_rules.takes_effect(settings_rows.AUTO_UPGRADE)}
        # 夜间自动推进 (core/night_auto_advance.py): its row, and the hours it works in (``hours_words``: the 托管时段 on; ""
        # when there are none). Its own key, beside the reminders: a page that does not know it leaves it out.
        window = night_auto_advance.hours_words(settings)
        now = time.time()
        shown = night_auto_advance.older_view(settings, now)  # The older page's 托管模式, of the block once it is written.
        night_row = settings_rows.night_auto_advance_setting(shown, now)
        busy = night_auto_advance.mode(shown, now) == night_auto_advance.BUSY
        night_auto = {**row(night_row, True),
                      "when": web_rules.WHEN_NIGHT_AUTO_BUSY if busy else web_rules.takes_effect(settings_rows.NIGHT_AUTO_ADVANCE),
                      "minutes": 0 if night_row.current == "off" else int(night_row.current), "window": window}
        found["council"] = self.council(settings)
        from covey.core import lanes, placement
        if lanes.enabled():
            found["lane_quiet"] = lanes.load_config(ctx.state_dir, feishu_default=placement.feishu_quiet_env())
        catalog = build_model_catalog(choices)
        try:  # The cards that went on by themselves lately: the rest of 托管与等待 goes on without them.
            recent = web_autonomy.recent(ctx.state_dir, chat, now)
        except Exception as exc:  # noqa: BLE001 - the page draws 托管与等待 without its list
            self.env.runtime.log(f"web settings autonomy recent unreadable: {type(exc).__name__}")
            recent = None
        return {**found, "more": rows_of([settings_rows.subagent_setting(settings)]) if sub else [],
                "more_note": settings_rows.SUBAGENT_NOTE if sub else "", "locked": settings_rows.LOCKED if on else "",
                "reminders": reminders, "auto_upgrade": auto_upgrade, "night_auto_advance": night_auto,
                "autonomy": autonomy(shown, now, window, recent), "autonomy_v2": autonomy_v2(settings, now),
                **({"model_catalog": catalog} if catalog else {}),
                **({"next": ahead} if ahead else {}), **({"extensions": extensions} if extensions else {})}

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
        if not isinstance(start, str) or not isinstance(end, str):
            raise ValueError("静默时间格式不对，请填写 HH:MM")
        days = payload.get("days")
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

    def harness_next(self, ctx, found, choices, chat) -> dict:
        """``next`` (T1001): {section: {Harness option: the section's rows once it is picked}} for 新话题 (``topic``), 管家和负责人
        (``main``) and 辅助模型 (``assist``), each worked out by the very rules a save goes through (app/web/web_rules.py
        ``changes``) on a copy of the settings, nothing written; an option that changes nothing or is not offered is left out. A pick
        of a Harness waited for its save and the push of the new settings (seconds: the push waited on the slowest part); the page
        now draws these rows the moment the owner picks and takes the pushed ones when they come."""
        panel = self.panel()
        saved = butler_settings.load(ctx.state_dir)
        sections = {"topic": settings_rows.TOPIC_HARNESS, "assist": settings_rows.ASSIST}
        if "main" in found:
            sections["main"] = settings_rows.HARNESS
        if "backup" in found:
            sections["backup"] = settings_rows.BACKUP_HARNESS
        offered = None
        ahead = {}
        for section, kind in sections.items():
            rows = found[section]["rows"] if section in found else []
            head = next((r for r in rows if r["kind"] == kind), None)
            if head is None:
                continue
            picks = {}
            for option in (o["value"] for o in head["options"]):
                if option == head["current"]:
                    continue
                fields = panel.changes(ctx, {}, {"kind": kind, "option": option}, saved=saved, choices=choices)
                if not fields:
                    continue
                moved = butler_harness.drawn(dataclasses.replace(saved, **fields), self.apps())
                if section == "topic":
                    picks[option] = self.topic(ctx, moved, choices, chat)["rows"]
                elif section == "main":
                    picks[option] = self.butler(ctx, moved, choices)["rows"]
                elif section == "backup":
                    picks[option] = rows_of(settings_rows.backup_setting_list(moved, choices, LIMIT))
                else:
                    if offered is None:
                        from covey.app import assist
                        offered = assist.offered(panel.topics, state=ctx.state_dir)
                    row = {"options": offered, "current": assist_current(moved), "words": ""}
                    picks[option] = rows_of(settings_rows.assist_setting_list(moved, choices, LIMIT, row))
            if picks:
                ahead[section] = picks
        return ahead

    def assist(self, ctx, settings, choices=None) -> dict:
        """配置's 辅助模型 (app/assist.py): its rows (Harness: 自动, each Harness that answers one
        question by itself, 不用模型; with a Harness named its 供应商, 模型 and 思考预算; the page may change them with the butler
        off too), ``note`` the line under them, ``words`` what it runs on now, and ``recent`` the
        background calls' latest outcome, a row a feature (app/assist.py recent: who, ok or the reason's code and words, ms, at;
        never a word the owner or a model said)."""
        from covey.app import assist
        found = self.panel().assist_row(ctx, settings)
        return {"title": settings_rows.SECTIONS[settings_rows.ASSIST_PART], "note": settings_rows.ASSIST_NOTE, "words": found["words"],
                "rows": rows_of(settings_rows.assist_setting_list(settings, self.choices(ctx) if choices is None else choices,
                                                              LIMIT, found)),
                "recent": assist.recent(ctx.state_dir)}

    def topic(self, ctx, settings, choices, chat) -> dict:
        """配置's 新话题: its rows (every one the page may change), in two lines (``rows_of``)."""
        panel, defaults = self.panel(), settings.topic_defaults
        found = settings_rows.topic_settings(defaults, choices, web_rules.workspace_names(ctx.state_dir), LIMIT,
                                     panel.follows(ctx, defaults, choices, chat), LIMIT, panel.fallback(ctx, defaults, choices, chat),
                                     butler=butler.enabled())
        return {"note": settings_rows.TOPIC_NOTE, "rows": rows_of(found)}

    def butler(self, ctx, settings, choices) -> dict:
        """配置's 管家, its rows (Harness first, 压缩阈值 where it counts); the page may change
        them all. ``on`` is always true (an older page drew the retired 私聊顶层的消息's 每条直接开一个话题 by it)."""
        own = settings_rows.butler_setting_list(settings, choices, LIMIT, web_rules.workspace_names(ctx.state_dir))
        return {"on": True, "rows": rows_of(own)}

    def backup(self, ctx, settings, choices) -> dict:
        """配置's 管家与负责人备用 (optional failover model for butler and project leads) plus active failover status."""
        status = None
        if core_failover.path(ctx.state_dir).exists():
            apps = self.apps()
            primary = butler_harness.configured(ctx.state_dir, apps)
            backup = butler_harness.backup_configured(ctx.state_dir, apps)
            titles = {name: getattr(getattr(app, "spec", None), "title", name) for name, app in apps.items()}
            status = core_failover.status_view(
                ctx.state_dir, primary, backup=backup, titles=titles, restore_kind=settings_rows.BACKUP_RESTORE,
            )
        own = settings_rows.backup_setting_list(settings, choices, LIMIT)
        return {
            "title": settings_rows.BACKUP_TITLE,
            "note": settings_rows.BACKUP_NOTE,
            "rows": rows_of(own),
            **({"status": status} if status is not None else {}),
        }

    def worker_failover(self, ctx, settings) -> dict:
        """配置's 普通话题自动备用 (core/butler_settings.py WorkerFailover; docs/web.md): its two switches (``enabled``,
        ``on_refusal``), its ``rules`` ({from, to}, each side with the ``label`` cards name it by), at most ``max_rules``, the
        row ``kinds`` that change them and 切回原模型, and the routes ``resting`` now (core/worker_failover.py rest). The page
        picks the models from ``model_catalog``."""
        pool = settings.worker_failover
        rules = [{side: {**route, "label": worker_failover.label_of(route)} for side, route in rule.items()}
                 for rule in butler_settings.worker_rules_json(pool.rules)]
        now = time.time()
        resting = [{"harness": str(entry.get("harness") or ""), "model": str(entry.get("model") or ""),
                    "label": worker_failover.label_of(entry), "code": str(entry.get("code") or ""),
                    "until": float(entry.get("until") or 0)}
                   for entry in (read_object(worker_failover.pool_rules.path(ctx.state_dir)).get("resting") or {}).values()
                   if isinstance(entry, dict) and float(entry.get("until") or 0) > now]
        return {"title": settings_rows.WORKER_TITLE, "note": settings_rows.WORKER_NOTE, "enabled": pool.enabled,
                "on_refusal": pool.on_refusal, "rules": rules, "max_rules": butler_settings.WORKER_RULES_MAX,
                "kinds": {"enabled": settings_rows.WORKER_BACKUP, "on_refusal": settings_rows.WORKER_BACKUP_REFUSAL,
                          "rules": settings_rows.WORKER_BACKUP_RULES, "restore": settings_rows.WORKER_BACKUP_RESTORE},
                "resting": resting}

    def apply_worker(self, ctx, kind, option) -> str:
        """A row of 干活话题备用池 (settings_rows.WORKER_KINDS): a switch on or off, the whole list of rules as JSON (each
        target a model on the menu, its budget one that model offers), or 切回原模型 of the topic ``option``; the receipt.
        ValueError for one that does not read."""
        if kind == settings_rows.WORKER_BACKUP_RESTORE:
            topic = read_object(topic_file(ctx.state_dir, option)) if TOPIC_KEY.fullmatch(option) else {}
            if not topic:
                raise ValueError("没有这个话题")
            return worker_failover.restore(self.env.topics, ctx.state_dir, option, str(topic.get("chat_id") or ""))
        if kind == settings_rows.WORKER_BACKUP_RULES:
            try:
                rules = butler_settings.worker_rules(json.loads(option))
            except ValueError:
                rules = None
            if rules is None:
                raise ValueError(f"规则不对：最多 {butler_settings.WORKER_RULES_MAX} 条，每条写原模型的 Harness（模型可空，空是这个 "
                                 "Harness 的所有模型）和备用模型的 Harness、模型，两边不能是同一个")
            field = {"rules": self.check_worker_rules(ctx, rules)}
        elif option in ("on", "off"):
            field = {"enabled" if kind == settings_rows.WORKER_BACKUP else "on_refusal": option == "on"}
        else:
            raise ValueError("只能是 on 或 off")

        def decide(saved):
            moved = dataclasses.replace(saved.worker_failover, **field)
            return {} if moved == saved.worker_failover else {"worker_failover": moved}
        try:
            after = butler_settings.revise(ctx.state_dir, decide)
        except Unreadable:
            raise ValueError(butler_settings.UNREADABLE) from None
        return "没有变化" if after is None else "已保存，下一次失败起按新的备用池处理"

    def check_worker_rules(self, ctx, rules) -> tuple:
        """``rules`` as they are saved: a target's budget 'default' (模型自动管理, all the page offers for a model without levels,
        core/menu_choice.py plain_budgets) is the model's own default, '' (as menu_choice.budget_effort reads it). ValueError
        when a rule names a Harness not enabled here, or its target is no model on the menu or asks a budget that model does
        not offer."""
        apps, choices = self.apps(), self.choices(ctx)
        saved = []
        for number, rule in enumerate(rules, 1):
            for side in (rule.source, rule.target):
                if side.harness not in apps:
                    raise ValueError(f"第 {number} 条规则的 Harness {side.harness} 没启用")
            entry = entry_of(choices, rule.target.harness, rule.target.model)
            if entry is None:
                raise ValueError(f"第 {number} 条规则的备用模型 {rule.target.model} 不在模型目录里")
            effort = "" if rule.target.effort == "default" else rule.target.effort
            if effort and effort not in budgets.of(entry).levels:
                raise ValueError(f"第 {number} 条规则的备用模型不支持思考预算 {effort}")
            saved.append(dataclasses.replace(rule, target=dataclasses.replace(rule.target, effort=effort)))
        return tuple(saved)

    def nodes(self, ctx) -> dict:
        """设备: app/web/web_panels.py ``nodes_tab`` (adding a node needs the gateway, which listens only with COVEY_NODE_LISTEN)."""
        return web_panels.nodes_tab(ctx.state_dir, self.gateway())

    def workspaces(self, ctx, settings) -> dict:
        """工作区: the list in its order, each row's tags, path's tail, last use and 用途 (with the butler)."""
        config = load_config(ctx.state_dir, ctx.default_workdir)
        status = self.parts.workspaces.status(config)
        notes = butler.available()
        items = [{"name": entry["name"], "path": tail(entry["path"], 80),
                  "tags": [{"text": text, "tone": colour} for text, colour in tag_words(entry, config["default"])],
                  "used": entry.get("used") or None, "removable": entry["name"] != config["default"],
                  **({"note": settings.note(entry["name"])} if notes else {})}
                 for entry in list_entries(config, status)]
        return {"summary": f"{len(items)} 个工作区", "items": items, "notes": notes,
                "note": settings_rows.WORKSPACE_NOTE if notes else "", "note_length": NOTE_LENGTH,
                "missing": len(missing_workspaces(config, status))}

    def repos(self, ctx, now, background=False) -> dict:
        """仓库 (v43 ``repos``, SettingsReposPage): ``home`` (the tail of the home), the map's repositories (repo_entries: repos.json,
        or before it exists the old workspace list read only) each with how many topics run in it (``live_counts``), and the worktrees
        (``worktree_view``). A path is its tail (PATH_SIZE)."""
        repos, _ = repo_entries(ctx.state_dir, ctx.default_workdir)
        repos = repos[:200]
        live = live_counts(ctx.state_dir, [repo for repo in repos if not repo.device])
        items = [{"name": repo.name, "tail": tail(repomap.device_path(repo.path)[1] if repo.device else repo.path, PATH_SIZE),
                  "note": repo.note, "status": repo.status, "write_mode": repo.write_mode, "branch": repo.branch, "rules": list(repo.rules),
                  "kind": repo.kind, "device": repo.device,
                  **({"last_used": int(repo.last_used)} if repo.last_used else {}), "live_topics": live.get(repo.name, 0)}
                 for repo in repos]
        return {"home": {"tail": tail(str(ctx.default_workdir or ""), PATH_SIZE)}, "items": items,
                "worktrees": self.worktree_view(ctx.state_dir, now, background), "devices": self.path_devices()}

    def worktree_view(self, state_dir, now, background=False) -> dict:
        """The worktrees (``worktrees_page``) as last scanned, kept WORKTREE_CACHE seconds. Older, or none yet, they are scanned again
        in this build; with ``background`` and a scan to show they are shown as they were and scanned again in a thread of its own
        (one at a time, ``rescan``), so a push does not wait seconds on the network disk for them."""
        with self.scan_lock:
            kept = self.worktrees
            mine = kept is not None and kept[1] == str(state_dir)
            if mine and 0 <= now - kept[0] < WORKTREE_CACHE:
                return kept[2]
            if mine and background:
                if not self.scanning:
                    self.scanning = True
                    threading.Thread(target=self.rescan, args=(state_dir, kept[2]), name="web-worktrees", daemon=True).start()
                return kept[2]
        found = worktrees_page(state_dir, now)
        with self.scan_lock:
            self.worktrees = (now, str(state_dir), found)
        return found

    def rescan(self, state_dir, before) -> None:
        """``worktree_view``'s scan in its own thread: kept as the last scan; one that differs from ``before`` moves ``worktree_gen``
        (a source of ``stamps``), so the next push has it. Never raises."""
        now = time.time()
        try:
            found = worktrees_page(state_dir, now)
        except Exception as exc:  # noqa: BLE001 - the last scan stays; the next build tries again
            self.env.runtime.log(f"web settings worktrees not scanned: {type(exc).__name__}")
            found = None
        with self.scan_lock:
            self.scanning = False
            if found is not None and self.worktrees is not None and self.worktrees[1] == str(state_dir):
                self.worktrees = (now, str(state_dir), found)
                if found != before:
                    self.worktree_gen += 1

    @staticmethod
    def path_devices() -> list:
        """The devices a path may be added on (v46 ``devices``): devices.json's with ssh, {alias, title, access}; [] with devices off or a
        devices.json that cannot be read (the page then adds paths of this machine only)."""
        from covey.core import devices
        if not devices.enabled():
            return []
        try:
            found = devices.current().devices
        except devices.DeviceConfigError:
            return []
        return [{"alias": alias, "title": device.title, "access": device.access} for alias, device in sorted(found.items())]

    # -- a change from the page ------------------------------------------------------------------------------------------------

    def change(self, payload, owner, op_id="") -> str:
        """One change the page asked for (``payload["what"]``, CHANGES); the receipt. ValueError says why it was not made.
        ``op_id``: the page's operation (the ``home_files`` item's ``result`` names it)."""
        if not owner:
            raise ValueError(OWNER_ONLY)
        if self.parts is None:
            raise ValueError("设置暂时改不了，请稍后再试")
        what = str(payload.get("what") or "")
        if what not in CHANGES:
            raise ValueError("不认识的设置改动")
        ctx = self.context()
        ctx.op_id = str(op_id or "")
        return getattr(self, "change_" + what)(ctx, payload)

    def apply(self, ctx, kind, value) -> str:
        """``value`` ({option}) of a row of ``kind`` through the rules' ``changes``, written under the settings' lock
        (core/butler_settings.py ``revise``); the receipt."""
        changes = self.panel().changes(ctx, {}, {"kind": kind, **value})
        if changes is None:
            raise ValueError(GONE)
        if not changes:
            return "没有变化"
        # Beside ``autonomy_v2`` the 托管模式 fields an older Bridge reads are written again from the settings as they are then
        # (core/night_auto_advance.py ``legacy``, {} without the block), under the lock: its 夜间托管 works in the 夜间免打扰 hours,
        # and those follow 早晚汇总 by default, so a change of either moves what it may say.
        try:
            butler_settings.revise(ctx.state_dir, lambda saved: {
                **changes, **night_auto_advance.legacy(dataclasses.replace(saved, **changes), time.time())})
        except Unreadable:
            raise ValueError(butler_settings.UNREADABLE) from None
        return web_rules.saved_notice(kind)

    def apply_autonomy(self, ctx, kind, option) -> str:
        """``option`` of 托管模式's rows, 夜间自动推进's own or 超时提醒's, worked out and written under the settings' lock from the
        file as it is then (core/butler_settings.py ``revise``, app/web/web_rules.py ``autonomy_changes``): a click racing 忙碌托管's
        end never writes a mode the watcher's write already went past, and 「+1 小时」 (``busy_extend_1h``) clicked as it ends
        extends nothing (core/night_auto_advance.py EXTEND_OVER). The receipt; ValueError for a choice not offered."""
        was_busy = []  # Whether 忙碌托管 was on as the file said under the lock: the night row's receipt says so.
        was_until = []  # Its end then: 「+1 小时」's receipt says how far it really moved.
        extending = kind == settings_rows.AUTONOMY_MODE and option == night_auto_advance.BUSY_EXTEND

        def decide(saved):
            now = time.time()
            seen = night_auto_advance.older_view(saved, now)  # What the page shows, of the block once it is written.
            was_busy.append(night_auto_advance.mode(seen, now) == night_auto_advance.BUSY)
            was_until.append(seen.busy_until)
            changes = web_rules.autonomy_changes(saved, kind, option, now)
            if changes is None:
                raise ValueError(night_auto_advance.EXTEND_OVER if extending else GONE)
            if extending and not changes:
                raise ValueError(night_auto_advance.EXTEND_CAPPED)
            return changes
        try:
            after = butler_settings.revise(ctx.state_dir, decide)
        except Unreadable:
            raise ValueError(butler_settings.UNREADABLE) from None
        if after is None:
            return "没有变化"
        if extending:
            after = night_auto_advance.older_view(after, time.time())
            back = night_auto_advance.MODE_NAMES[after.busy_return_mode]
            until = night_auto_advance.clock(after.busy_until)
            moved = after.busy_until - was_until[-1]
            if moved < night_auto_advance.EXTEND_SECONDS:  # Stopped at the cap (``extend``): say how much it really moved.
                gained = f"{int(moved // 60)} 分钟" if moved >= 60 else "不到 1 分钟"
                return f"只延长了 {gained}：忙碌托管最多开到现在起 12 小时，已延到上限 {until}，到点回到{back}。"
            return f"已延长 1 小时：忙碌托管到 {until}，到点回到{back}。"
        if kind == settings_rows.NIGHT_AUTO_ADVANCE and was_busy[-1]:
            return web_rules.SAVED_NIGHT_AUTO_BUSY
        return web_rules.saved_notice(kind)

    def change_autonomy(self, ctx, payload) -> str:
        """A 托管 change (data contract v101: ``{what: "autonomy", op, ...}``, core/night_auto_advance.py OPS), worked out and
        written under the settings' lock from the file as it is then (``edit``, core/butler_settings.py ``revise``): a pause
        racing the watcher's end of a temporary window never writes back what it ended. The receipt; ValueError says why not."""
        receipts, change = [], {key: value for key, value in payload.items() if key != "what"}

        def decide(saved):
            fields, receipt = night_auto_advance.edit(saved, change, time.time())
            receipts.append(receipt)
            return fields
        try:
            butler_settings.revise(ctx.state_dir, decide)
        except Unreadable:
            raise ValueError(butler_settings.UNREADABLE) from None
        return receipts[-1]

    # Old contract R4 (the refusals below and change_untrust, change_redaction, change_terms, change_group, change_free: rows and
    # operations of pages drawn before they were taken out): retire each with the page code that still sends it (web/ R3, R4) once
    # every page in use says a ``contract`` without it (core/web_sync.py CONTRACT_VERSION, docs/compat.md 弃用预告); CHANGES and the page's SETTINGS_WHATS go in step.
    def change_row(self, ctx, payload) -> str:
        kind, option = str(payload.get("kind") or ""), payload.get("option")
        if kind in WORKSPACE_KINDS:  # The 工作区 and 运行方式 rows on a page drawn before they were taken out.
            raise ValueError(WORKSPACE_RETIRED)
        if kind in REDACTION_KINDS:  # 敏感词脱敏's rows on a page drawn before it was taken out.
            raise ValueError(REDACTION_RETIRED)
        if kind in REVIEW_KINDS:  # 独立复核's rows on a page drawn before it was taken out (app/card_actions.py).
            raise ValueError(REVIEW_RETIRED)
        if kind in settings_rows.MODE_KINDS:  # 私聊顶层的消息 on a page drawn before it was taken out.
            raise ValueError(settings_rows.MODE_RETIRED)
        if kind in settings_rows.LEAD_KINDS:  # 专项负责人's own rows on a page drawn before T982.
            raise ValueError(settings_rows.LEAD_RETIRED)
        if kind == settings_rows.REPLY_DOC:  # 长回答 on a page drawn before it was taken out.
            raise ValueError(settings_rows.REPLY_DOC_RETIRED)
        if kind not in EDITABLE:
            raise ValueError(READ_ONLY)
        if not isinstance(option, str):
            raise ValueError(GONE)
        if kind in BUTLER_KINDS and not butler.enabled() and not projects.enabled():
            raise ValueError("管家没开，这一项现在不起作用")
        if kind == settings_rows.BACKUP_RESTORE:
            return turn_failover.restore_primary(ctx.state_dir, self.apps(), runtime=self.env.runtime)
        if kind in settings_rows.WORKER_KINDS:
            return self.apply_worker(ctx, kind, option)
        if kind == settings_rows.DIGEST_TIMES and butler_settings.parse_digest_times(option) is None:
            raise ValueError("时间格式不对，请填逗号分隔的 24 小时制时间（如 09:30,21:30）或 off")
        if kind == settings_rows.QUIET_HOURS and butler_settings.parse_quiet_hours(option) is None:
            raise ValueError("时段格式不对，请填起止时间（如 23:00-08:30）、留空跟随早晚汇总，或填 off")
        if kind == settings_rows.AUTO_UPGRADE and butler_settings.parse_auto_upgrade(option) is None:
            raise ValueError("时间格式不对，请填 24 小时制时间（如 05:00）或留空关闭")
        if kind == settings_rows.NIGHT_AUTO_ADVANCE and butler_settings.parse_night_auto_advance(option) is None:
            raise ValueError(f"请填 off 关闭，或 1 到 {butler_settings.NIGHT_AUTO_MAX} 之间的分钟数")
        if kind == settings_rows.AUTONOMY_MODE and option not in settings_rows.AUTONOMY_OPTIONS:
            raise ValueError("托管模式只能选严格手动、夜间托管或忙碌 2 小时、4 小时、到今天结束")
        if kind == settings_rows.BUSY_WAIT and butler_settings.parse_busy_wait(option) is None:
            raise ValueError(f"请填 1 到 {butler_settings.NIGHT_AUTO_MAX} 之间的分钟数")
        if kind == settings_rows.AUTO_CAP and butler_settings.parse_max_per_topic(option) is None:
            raise ValueError("单话题上限只能是 1、2 或 3 次")
        if kind == settings_rows.WAIT_REMIND and butler_settings.parse_wait_remind(option) is None:
            low, high = butler_settings.WAIT_REMIND_RANGE
            raise ValueError(f"请填 off 关闭，或 {low} 到 {high} 之间的分钟数")
        if kind in settings_rows.AUTONOMY_KINDS or kind in (settings_rows.NIGHT_AUTO_ADVANCE, settings_rows.WAIT_REMIND):
            return self.apply_autonomy(ctx, kind, option)
        scheduler_kinds = (settings_rows.HARNESS, settings_rows.PROVIDER, settings_rows.MODEL, settings_rows.EFFORT,
                           settings_rows.BACKUP_HARNESS, settings_rows.BACKUP_PROVIDER, settings_rows.BACKUP_MODEL, settings_rows.BACKUP_EFFORT)
        was_failover = kind in scheduler_kinds and core_failover.read(ctx.state_dir).get("active") is True
        receipt = self.apply(ctx, kind, {"option": option})
        if kind in scheduler_kinds:
            apps = self.apps()
            primary = butler_harness.configured(ctx.state_dir, apps)
            backup = butler_harness.backup_configured(ctx.state_dir, apps)
            cleared = core_failover.clear_if_primary_changed(ctx.state_dir, primary, backup=backup)
            if cleared or (was_failover and core_failover.active(ctx.state_dir, primary, backup=backup) is None):
                turn_failover.rebind_failover_topics(ctx.state_dir, apps, primary, runtime=self.env.runtime)
        return receipt

    def change_untrust(self, ctx, payload) -> str:
        raise ValueError("记住的工作区已下线：管家开的话题一律直接开工")

    def change_note(self, ctx, payload) -> str:
        """A workspace's 用途 (SettingsRules ``notes``): empty removes it."""
        name, text = str(payload.get("workspace") or ""), payload.get("note")
        if not butler.available():
            raise ValueError("管家没开，没有工作区用途")
        if name not in web_rules.workspace_names(ctx.state_dir) or not isinstance(text, str):
            raise ValueError("没有这个工作区")
        changes = web_rules.SettingsRules.notes(butler_settings.load(ctx.state_dir), {"workspaces": [name]}, {"note_0": text})
        _update_settings(ctx.state_dir, changes)
        return web_rules.SAVED_NOTE

    def change_redaction(self, ctx, payload) -> str:
        """敏感词脱敏's two switches, from a page drawn before it was retired: refused."""
        raise ValueError(REDACTION_RETIRED)

    def change_terms(self, ctx, payload) -> str:
        """敏感词脱敏's terms, from a page drawn before it was retired: refused."""
        raise ValueError(REDACTION_RETIRED)

    def change_group(self, ctx, payload) -> str:
        """停用 / 启用 of a group, from a page drawn before the 群聊 page was taken out (T987): refused."""
        raise ValueError(GROUPS_RETIRED)

    def change_free(self, ctx, payload) -> str:
        """A group's 免@, from a page drawn before the 群聊 page was taken out (T987): refused."""
        raise ValueError(GROUPS_RETIRED)

    # Old contract R2 (the old 工作区 page's 添加、移除、清理 and 保存用途 above): retire when every page in use says ``contract``
    # 43 or newer (core/web_sync.py CONTRACT_VERSION, docs/compat.md 弃用预告), with the WORKSPACE part of snapshot.
    def change_workspace_add(self, ctx, payload) -> str:
        """添加 by the path typed (or ``设备别名:路径``), the card's ``add_workspace``: the directory checked for at most 5 seconds. A
        directory with ``.git`` goes into the repository map as well (v43)."""
        text = payload.get("path")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("请填写目录的绝对路径")
        name, added = add_workspace(ctx.state_dir, ctx.default_workdir, text.strip()[:1000])
        words = f"已添加工作区 {name}" if added else f"该目录已在列表中：{name}"
        value = str(load_config(ctx.state_dir, ctx.default_workdir)["workspaces"].get(name) or "")
        if value.startswith("/") and Path(value).joinpath(".git").exists():
            try:
                self.mirror_repo(ctx, value, name)
                words += "，也加进了常用路径" if added else ""
            except ValueError as exc:  # The workspace list is changed; the map says why it is not.
                words += f"（常用路径没有加：{exc}）"
        return words

    def mirror_repo(self, ctx, path, name) -> str:
        """A workspace's directory into the repository map, as ``name`` when it is free (repos_add); its receipt."""
        shown = clean_line(name, NAME_MAX)
        taken = {repo.name for repo in repo_entries(ctx.state_dir, ctx.default_workdir)[0]}
        return add_repo(ctx.state_dir, ctx.default_workdir, path, name=shown if shown not in taken else "")

    def mirrored_removal(self, ctx, names, config) -> str:
        """The repositories that were these workspaces (the same name and path) out of the map too, when it exists; '' or a line."""
        pairs = {(name, str(config["workspaces"].get(name) or "")) for name in names}
        try:
            forget_repos(ctx.state_dir, ctx.default_workdir, pairs)
        except ValueError as exc:
            return f"（常用路径没有改：{exc}）"
        return ""

    def change_workspace_remove(self, ctx, payload) -> str:
        """移除 of one entry (confirmed on the page first): the list only, the directory and the topics on it stay; the map's repository of
        the same name and path goes too."""
        name = str(payload.get("workspace") or "")
        config = load_config(ctx.state_dir, ctx.default_workdir)
        removed = remove_workspaces(ctx.state_dir, ctx.default_workdir, [name])
        if not removed:
            raise ValueError("该工作区已不在列表中")
        return f"已从列表移除 {name}，磁盘目录未删除" + self.mirrored_removal(ctx, removed, config)

    def change_workspace_prune(self, ctx, payload) -> str:
        """移除不存在的: every entry whose directory is confirmed gone (never the default, never one that did not answer)."""
        config = load_config(ctx.state_dir, ctx.default_workdir)
        removed = remove_workspaces(ctx.state_dir, ctx.default_workdir, missing_workspaces(config))
        if not removed:
            return "没有目录不存在的工作区"
        return f"已从列表移除 {len(removed)} 项，磁盘目录未删除" + self.mirrored_removal(ctx, removed, config)

    @staticmethod
    def text_of(payload, key, limit, *, need=False):
        """The text ``payload[key]`` (a string of at most ``limit`` characters), None when it is not given; ValueError when it is not text,
        too long, or ``need`` and empty."""
        value = payload.get(key)
        if value is None and not need:
            return None
        if not isinstance(value, str) or len(value) > limit or need and not value.strip():
            label = {"name": "名称", "note": "用途", "path": "路径", "text": "内容", "device": "设备"}.get(key, key)
            raise ValueError(f"{label}不能超过 {limit} 字" if not need else f"请填写{label}（最多 {limit} 字）")
        return value

    def change_repos_set(self, ctx, payload) -> str:
        """repos_set: a repository's 用途 (``note``), ``status`` and ``write_mode``, those given."""
        name = self.text_of(payload, "name", NAME_MAX, need=True)
        note = self.text_of(payload, "note", NOTE_MAX)
        status, mode = payload.get("status"), payload.get("write_mode")
        if status is not None and not isinstance(status, str) or mode is not None and not isinstance(mode, str):
            raise ValueError("status 和 write_mode 要是文字")
        return set_repo(ctx.state_dir, ctx.default_workdir, name, note=note, status=status, write_mode=mode)

    def change_repos_add(self, ctx, payload) -> str:
        """repos_add: an existing absolute directory into the map, a 仓库 with ``.git`` and a 目录 without; v46 one on a device (``device``,
        or the path typed ``<别名>:/abs``)."""
        path = self.text_of(payload, "path", 500, need=True)
        return add_repo(ctx.state_dir, ctx.default_workdir, path, name=self.text_of(payload, "name", NAME_MAX) or "",
                        note=self.text_of(payload, "note", NOTE_MAX) or "", device=self.text_of(payload, "device", 24) or "")

    def change_repos_remove(self, ctx, payload) -> str:
        """repos_remove: a repository out of the map; its directory stays."""
        return remove_repo(ctx.state_dir, ctx.default_workdir, self.text_of(payload, "name", NAME_MAX, need=True))

    def change_worktrees_prune(self, ctx, payload) -> str:
        """worktrees_prune: the worktrees the owner named (``paths``, at most PRUNE_MAX), removed without --force: the receipt lists
        each and its result; the ones not named are not touched."""
        paths = payload.get("paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and 0 < len(p) <= 500 for p in paths):
            raise ValueError("请先选好要清理的 worktree")
        if len(paths) > PRUNE_MAX:
            raise ValueError(f"一次最多删 {PRUNE_MAX} 个")
        with self.scan_lock:
            self.worktrees = None  # The next page is scanned again,
            self.worktree_gen += 1  # and built again.
        return prune_worktrees(paths)

    def gateway(self):
        """The nodes' gateway (Parts ``gateway``), None in a task runner."""
        return getattr(self.parts, "gateway", None)

    def nodes_gateway(self):
        from covey.core import nodes
        if not nodes.enabled() or self.gateway() is None:
            raise ValueError("当前没开设备功能")
        return self.gateway()

    def change_node_add(self, ctx, payload) -> str:
        return web_panels.node_add(ctx, self.nodes_gateway(), payload, self.env.runtime.log)

    def change_node_remove(self, ctx, payload) -> str:
        return web_panels.node_remove(ctx, self.nodes_gateway(), payload)

    def change_device_add(self, ctx, payload) -> str:
        return web_panels.device_add(ctx, payload)

    def change_device_set(self, ctx, payload) -> str:
        return web_panels.device_set(ctx, payload)

    def change_device_remove(self, ctx, payload) -> str:
        return web_panels.device_remove(ctx, self.gateway(), payload)

    def change_device_check(self, ctx, payload) -> str:
        return web_panels.device_check(ctx, payload)

    def change_refresh(self, ctx, payload) -> str:
        """刷新: nothing changes; the settings are pushed again now (app/web/web_sync.py makes them due after any settings op)."""
        return "已刷新"

    def change_proxy(self, ctx, payload) -> str:
        panel = self.proxy_panel()
        if panel is None:
            raise ValueError("这个部署没有代答")
        return web_panels.proxy_change(ctx, panel, payload)

    # -- the home (data contract v52) ------------------------------------------------------------------------------------------

    def home_of(self, ctx) -> Path:
        if not ctx.default_workdir:
            raise ValueError("这个部署没有主目录")
        return homes.home_dir(ctx.default_workdir)

    def change_home_config(self, ctx, payload) -> str:
        """home_config: home.json's templates, its cache switch and run scope, those given, each checked (core/home_files.py
        ``check_config``); a taken-over home without home.json gets one. Only the topics' outputs follow it (their directories)."""
        self.home_of(ctx)
        config = home_files.check_config(dict(payload), homes.read(ctx.state_dir))
        made = not homes.configured(ctx.state_dir)
        try:
            homes.write(ctx.state_dir, config)
        except OSError:
            raise ValueError("主目录配置写不进去，" + NOT_CHANGED) from None
        self.home_moved()
        return "已配好产物目录" if made else "已保存产物目录设置"

    def home_outcome(self, ctx, file, *, ok, sha, conflict=False, claude="", message="") -> None:
        """The ``home_files`` item's ``result``: what the page's save or restore ``ctx.op_id`` came to."""
        found = {"op": getattr(ctx, "op_id", ""), "file": file, "ok": ok, "conflict": conflict, "sha": sha,
                 "claude": claude, "message": message[:200], "at": round(time.time(), 3)}
        with self.home_lock:
            self.home_result = found

    def home_written(self, ctx, file, done, verb) -> str:
        """The receipt of a save or restore that went through (``done``: core/home_files.py ``save``'s), its outcome kept."""
        claude = {"same": "，CLAUDE.md 已同步", "differs": "；CLAUDE.md 和 AGENTS.md 内容不同，没有同步",
                  "symlink": "", "absent": ""}.get(done.get("claude") or "", "")
        words = (f"{verb} {file}" + claude + "（对之后新开的话题生效）") if done["changed"] else f"{file} {NOT_CHANGED}"
        self.home_outcome(ctx, file, ok=True, sha=done["sha"], claude=done.get("claude") or "", message=words)
        if done["changed"]:
            self.home_moved()
        return words

    def home_refused(self, ctx, file, exc) -> None:
        """A save or restore that was not made: a conflict (the disk's text is the ``home_files`` item's) or another refusal."""
        if isinstance(exc, home_files.Conflict):
            self.home_outcome(ctx, file, ok=False, conflict=True, sha=exc.sha, message=str(exc))
            self.home_moved()  # The page gets the disk's text with the item before the ack.
        else:
            self.home_outcome(ctx, file, ok=False, sha="", message=str(exc))

    def change_home_file_save(self, ctx, payload) -> str:
        """home_file_save: the home's AGENTS.md or .ignore written as the page asked (core/home_files.py ``save``: the hash it
        opened the file at checked against the disk, the old text kept, the file replaced whole, CLAUDE.md after it), outside
        LOCK. A conflict changes nothing and is a refusal; the disk's text is in the ``home_files`` item pushed before the ack."""
        file = str(payload.get("file") or "")
        home = self.home_of(ctx)
        try:
            done = home_files.save(ctx.state_dir, home, file, base_sha=payload.get("base_sha"), own=payload.get("own"),
                                   text=payload.get("text"))
        except ValueError as exc:
            self.home_refused(ctx, file, exc)
            raise
        except OSError:
            refusal = ValueError(f"{file} 写不进去，{NOT_CHANGED}")
            self.home_refused(ctx, file, refusal)
            raise refusal from None
        return self.home_written(ctx, file, done, "已保存")

    def change_home_file_restore(self, ctx, payload) -> str:
        """home_file_restore: the file set back to one of its snapshots (core/home_files.py ``restore``), itself a save."""
        file = str(payload.get("file") or "")
        home = self.home_of(ctx)
        try:
            done = home_files.restore(ctx.state_dir, home, file, payload.get("snapshot"), base_sha=payload.get("base_sha"))
        except ValueError as exc:
            self.home_refused(ctx, file, exc)
            raise
        except OSError:
            refusal = ValueError(f"{file} 写不进去，{NOT_CHANGED}")
            self.home_refused(ctx, file, refusal)
            raise refusal from None
        return self.home_written(ctx, file, done, "已换回")

    def change_home_check(self, ctx, payload) -> str:
        """home_check (v54): a path checked for the new home (app/launch/home_switch.py ``checked``: read only, a probe file written and
        removed), its items the home block's ``switch.check`` CHECK_FRESH seconds."""
        done = home_switch.checked(ctx.state_dir, homes.home_dir(ctx.default_workdir) if ctx.default_workdir else None, payload)
        self.home_moved()
        return done

    def change_home_set(self, ctx, payload) -> str:
        """home_set (v54): the change of home asked for, checked and recorded (app/launch/home_switch.py ``requested``); the restart only after
        this receipt (``after_ack``: ``go``), so the operation is done before any Bridge goes (rule 6)."""
        from covey.app.card_lanes import after_ack
        if not ctx.default_workdir:
            raise ValueError("这个部署没有主目录")
        chat = self.env.runtime.access.owner_space() if getattr(self.env, "runtime", None) is not None else ""
        record = home_switch.requested(ctx.state_dir, homes.home_dir(ctx.default_workdir), dict(payload),
                                       op=getattr(ctx, "op_id", ""), owner_chat=chat)
        self.home_moved()
        state, switch_id = ctx.state_dir, record["id"]
        after_ack(lambda: home_switch.go(state, switch_id))
        return f"已记下：主目录换到 {tail(record['to'], PATH_SIZE)}。没有会被打断的任务时 Covey 重启一次，在跑的话题留在原目录跑完"

    def change_home_switch_cancel(self, ctx, payload) -> str:
        """home_switch_cancel (v54): a change still queued or waiting cancelled, an ended one put away (app/launch/home_switch.py ``cancelled``)."""
        done = home_switch.cancelled(ctx.state_dir, payload)
        self.home_moved()
        return done

    def change_repo_rules_peek(self, ctx, payload) -> str:
        """repo_rules_peek: the first lines of a repository's AGENTS.md (its ``rules``) on this machine, read for at most
        DIR_SECONDS and kept in the ``home_files`` item's ``peek`` (PEEKS_KEPT, the latest asked); nothing is written. A
        device's repository is not read (the page says so)."""
        name = self.text_of(payload, "name", NAME_MAX, need=True)
        repos, _ = repo_entries(ctx.state_dir, ctx.default_workdir)
        repo = next((each for each in repos if each.name == name), None)
        if repo is None:
            raise ValueError(f"没有叫 {name} 的常用路径")
        if repo.device:
            raise ValueError(f"{name} 在 {repo.device} 上，网页不读远端文件")
        found = {}

        def read():
            try:
                found["peek"] = home_files.peek(repo.path, tuple(repo.rules) or (home_files.AGENTS,))
            except ValueError as exc:
                found["error"] = str(exc)
        worker = threading.Thread(target=read, name="repo-rules-peek", daemon=True)
        worker.start()
        worker.join(DIR_SECONDS)
        if "peek" not in found:
            raise ValueError(found.get("error") or f"{DIR_SECONDS} 秒内没读出来，稍后再试")
        with self.home_lock:
            self.peeks.pop(name, None)
            self.peeks[name] = {**found["peek"], "at": int(time.time())}
            while len(self.peeks) > PEEKS_KEPT:
                self.peeks.pop(next(iter(self.peeks)))
        return f"已读 {name} 的 {found['peek']['file']} 前 {min(found['peek']['lines'], home_files.PEEK_LINES)} 行"

    @staticmethod
    def role_of(payload) -> str:
        role = payload.get("role")
        if role not in role_rules.ROLES:
            raise ValueError("role 要是 butler（管家）或 lead（负责人）")
        return role

    def role_changed(self, ctx, role, change) -> dict:
        """``change`` (a core/role_rules.py write) made: the ``home_files`` item built again either way, so the page reads the
        addition as the disk has it (a conflict's too) before the ack."""
        try:
            return change()
        except OSError:
            raise ValueError(f"{rule_layers.WORDS[role]}的追加写不进去，{NOT_CHANGED}") from None
        finally:
            self.home_moved()

    @staticmethod
    def base_of(payload):
        base = payload.get("base_sha")
        if not isinstance(base, str) or not re.fullmatch(r"([0-9a-f]{64})?", base):
            raise ValueError("缺少文件版本校验信息，请刷新页面后再保存")
        return base

    def change_role_rule_save(self, ctx, payload) -> str:
        """role_rule_save (v57): the owner's addition to the butler's or the lead's rules written as the page asked
        (core/role_rules.py ``save``: the sha the page read checked, the text it replaces kept); '' takes it away."""
        role = self.role_of(payload)
        text = self.text_of(payload, "text", 64 * 1024)
        base = self.base_of(payload)
        done = self.role_changed(ctx, role, lambda: role_rules.save(ctx.state_dir, role, text or "", base=base))
        word = rule_layers.WORDS[role]
        if not done["changed"]:
            return f"{word}的追加{NOT_CHANGED}"
        size = len(role_rules.read(ctx.state_dir, role))
        if not size:
            return f"已清空{word}的追加，{word}回到默认规则；清空前的存进了历史"
        return f"已保存{word}的追加（{size} 字），{word}下一轮起照着做"

    def change_role_rule_reset(self, ctx, payload) -> str:
        """role_rule_reset (v57): the role back to its own rules alone, the addition kept in history first."""
        role = self.role_of(payload)
        base = self.base_of(payload)
        done = self.role_changed(ctx, role, lambda: role_rules.reset(ctx.state_dir, role, base=base))
        word = rule_layers.WORDS[role]
        if not done["changed"]:
            return f"{word}本来就是默认规则"
        return f"已恢复{word}的默认规则，原来的追加存进了历史"

    def change_role_rule_restore(self, ctx, payload) -> str:
        """role_rule_restore (v57): the addition back to one of its kept copies (``name``), the text now kept first."""
        role = self.role_of(payload)
        name = str(payload.get("name") or "")
        base = self.base_of(payload)
        done = self.role_changed(ctx, role, lambda: role_rules.restore(ctx.state_dir, role, name, base=base))
        word = rule_layers.WORDS[role]
        if not done["changed"]:
            return f"{word}的追加已经是这一版"
        return f"已换回{word}追加的这一版（{len(role_rules.read(ctx.state_dir, role))} 字），换之前的存进了历史"

    def change_home_snapshot_peek(self, ctx, payload) -> str:
        """home_snapshot_peek (v55): one snapshot of the home's AGENTS.md or .ignore read (core/home_files.py ``shot``) for at most
        DIR_SECONDS and kept in the ``home_files`` item's ``shots`` (SHOTS_KEPT, the latest asked), the page's 历史 comparing it with
        the file now; nothing is written."""
        file = str(payload.get("file") or "")
        name = payload.get("snapshot")
        found = {}

        def read():
            try:
                found["shot"] = home_files.shot(ctx.state_dir, file, name)
            except ValueError as exc:
                found["error"] = str(exc)
        worker = threading.Thread(target=read, name="home-snapshot-peek", daemon=True)
        worker.start()
        worker.join(DIR_SECONDS)
        if "shot" not in found:
            raise ValueError(found.get("error") or f"{DIR_SECONDS} 秒内没读出来，稍后再试")
        key = f"{file}/{name}"
        with self.home_lock:
            self.shots.pop(key, None)
            self.shots[key] = {**found["shot"], "at": int(time.time())}
            while len(self.shots) > SHOTS_KEPT:
                self.shots.pop(next(iter(self.shots)))
        return f"已读 {file} 的这一版（{name[:8]} {name[9:11]}:{name[11:13]}）"
