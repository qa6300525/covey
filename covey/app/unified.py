"""The Bridge: channel-agnostic core, optional Feishu ingress, immutable topic routes, one app per Harness.

UnifiedBridgeApp is the composition root. It builds the process-wide Runtime and
Messenger, one Harness and one BridgeApp for each roster entry, and the card
controllers; it routes every message, click and job to the app of its topic's
Harness (app/clicks/card_routing.py CardRouting, app/turns/job_dispatch.py JobDispatch, both parts of
UnifiedBridgeApp) and runs the process. No Harness app has a mutable backend selector.
Topics recorded by the retired single-harness Codex bot stay readable in place.
A task runner (app/turns/runner.py) builds it with ``task_runner=True``: the controllers, features and bot menu that only
the Bridge uses (``PARTS``) are built, and their modules imported, on first use, since a runner starts for every turn.
"""
from __future__ import annotations

import contextlib
import dataclasses
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from typing import Any

from covey.core import env as cenv, inbound_ledger, owner_identity, paths, plugin_store
from covey.app import old_paths
from covey.app.app import BridgeApp
from covey.app.channels.plain_presenter import PlainPresenter
from covey.app.channels.registry import ChannelRegistry
from covey.app.channels.text_router import TextInteractionRouter
from covey.core.plugin_inject import PluginStaticView
from covey.app.panels import auto_upgrade, quota_return
from covey.app.turns import auto_retry, limit_notice, live, policy_retry
from covey.app.availability import watch as watch_availability
from covey.app.card_lanes import CardLanes
from covey.app.clicks.card_routing import INBOUND_DIR, CardRouting
from covey.app.turns.job_dispatch import JobDispatch
from covey.app.clicks.agent_command import AgentCommand
from covey.app.butler.butler import Butler
from covey.app.harnesses import Harness, components, enabled_names, models_first, retired_enabled
from covey.app.turns.outbox import run as run_outbox
from covey.app.panels.pins import configure_boards
from covey.app.turns.policy_guard import run as run_policy_guard
from covey.app.questions.questions import fold_older_questions, recover_question_delivery
from covey.app.runtime import Runtime
from covey.app.topics import DEFAULT, Topics
from covey.core import extensions
from covey.core.harness import BridgeContext, format_timeout
from covey.core import acp_agents, gateways, plugin_gateways
from covey.core import spaces
from covey.core.locks import configure_card_locks
from covey.core.loops import supervised
from covey.core.process import instance_lock, log_to, service_key, stop_processes
from covey.core.scheduler import WorkspaceScheduler
from covey.feishu import ws_intake
from covey.feishu.events import (CARD_ACTION_EVENT_KEY, MENU_EVENT_KEY, MESSAGE_EVENT_KEY, SUBSCRIPTIONS,
                                          consume, consumer)
from covey.feishu.messenger import Messenger
from covey.feishu.transport import CliFailed, cli_json, configure_receipts, lark_argv
from covey.core.jobs import max_job_id
from covey.core.roster import NAMES
from covey.core.state import write_private_text, read_json, write_json
from covey.core import background, butler_settings, timing
from covey.core.store import directory_store, save_indexes

# An extension's code may import a moved module by its old path (app/old_paths.py): every process that builds the
# Bridge imports this module before an extension's features or hooks load, the task runner's included.
old_paths.install()

# A task runner (``task_runner=True``) imports what the Bridge alone uses only when it first needs it: the
# Bridge's controllers (_build_parts), and below, the startup and maintenance parts of main().

CARD_ACTION_RETRY_SECONDS = 300
INTAKE_WAIT_SECONDS = 3.0  # How long the start waits for the SDK connection before its recovery (start_intake).
# A plugin's model gateways are read again at most this often on its gateways.dirty: a background probe that says so
# after each model it checks costs one re-read at once and one at the end of the stretch, not one per model.
GATEWAYS_DIRTY_SECONDS = 5.0


def run_json(argv: list[str], timeout: int = 30) -> dict[str, Any]:
    try:
        return cli_json(argv, timeout=timeout, runner=subprocess.run)
    except CliFailed as exc:
        raise RuntimeError(f"{argv[0]} failed: {exc.proc.stderr or exc.proc.stdout}") from None


def remove_pid(path):
    """The Bridge's pid file, unless another process has written its own there since."""
    try:
        if path.read_text(encoding="utf-8", errors="replace").strip() == str(os.getpid()):
            path.unlink()
    except OSError:
        pass


def save_record_indexes(gateway, ctx):
    """An outbox-loop step: the record directories' .index, for the task runners this Bridge starts."""
    save_indexes(ctx.state_dir)


def warm_records(state_dir, then=None):
    """Read the job and question records on a background thread while the start checks its identity (init_target, a
    second of Feishu calls): the recovery after it reads all of them (recover_question_delivery), 3-4 s from NAS for
    5900 job records (T648). A query meanwhile waits for it; a failed one changes nothing, the next query catches up.
    ``then()`` after it, whatever came of it: the 本机实时通道's stores start following the disk (app/turns/live.py Hub.follow)."""
    def warm():
        try:
            for folder in (state_dir / "jobs", state_dir / "questions"):
                directory_store(folder).warm()
        except Exception:  # noqa: BLE001 - only a head start
            pass
        if then is not None:
            then()
    threading.Thread(target=warm, daemon=True, name=background.RECORDS).start()


def fold_questions(gateway, ctx):
    """An outbox-loop step: a question card a task runner showed folds its topic's older ones within a poll."""
    fold_older_questions(ctx, [app.questions for app in list(gateway.apps.values())])


def settle_syntheses(gateway, ctx):
    from covey.app.model_council import settle_pending
    settle_pending(gateway, ctx)


# What the outbox loop does each round after resuming saved deliveries (app/turns/outbox.py run).
OUTBOX_STEPS = (auto_retry.tick, policy_retry.tick, limit_notice.tick, quota_return.tick, fold_questions, save_record_indexes, settle_syntheses)


class UnifiedBridgeApp(CardRouting, JobDispatch):
    """The Bridge process. Public entry points: main, handle_event, handle_card_action_event,
    process_reply_job (the scheduler's worker), and the parser/context builders a task runner
    reuses. Everything shared lives on ``runtime`` and ``messenger``; ``topics`` holds the
    Harnesses and their apps by name (``harnesses`` and ``apps`` are the same dicts) and the
    topic routes. The card controllers receive ``topics``."""

    # The card controllers a click meets before topic routing, in order (_handle_card_action_event), by
    # attribute: each claim(ctx, event, raw, owner) returns the click's outcome, or None when it is not
    # its own. EARLY match the event (a form button's name or the value's kind); PANELS, the value
    # once it passed the closed set of kinds (app/card_actions.py ACTIONS).
    EARLY = ('workspace_manager', 'launch_model_picker', 'directory_picker', 'harness_switch', 'rewind')
    PANELS = ('proxy.panel', 'proxy.resend', 'proxy.owner_send', 'memory_accept', 'overview', 'digest', 'app_setup', 'welcome',
              'group_menu', 'project_talk', 'project_slash', 'project_tidy', 'topic_promote', 'collab.cards', 'council_cards', 'quick_ask', 'web_login',
              'fold_close', 'figure_flip', 'ui_input', 'batch_switch', 'first_import')

    # What only the Bridge uses, built by _build_parts: at once in the Bridge (the default), on first use in a
    # task runner (``task_runner=True``), which rarely meets any of it.
    PARTS = ('directory_picker', 'launch_model_picker', 'workspace_manager', 'harness_switch', 'rewind', 'proxy',
             'weekly_usage', 'usage_report', 'memory_accept', 'overview', 'butler_env', 'butler_tools', 'butler_search', 'memguard_alerts', 'storage_alerts', 'home_switch', 'digest', 'memory_tidy',
             'topic_seen', 'app_setup', 'dispatch_cards', 'project_cards', 'project_talk', 'project_slash', 'projects', 'project_tidy', 'topic_promote',
             'project_loop', 'devices', 'nodes', 'web_sync', 'web_login', 'source_watch', 'extension_features', 'features', 'menu', 'group_menu', 'group_boards',
             'welcome', 'revisits', 'scheduled_topics', 'bg_commands', 'schedules', 'collab', 'council_cards', 'council_after', 'quick_ask', 'fold_close', 'figure_flip', 'ui_input', 'owner_ledger', 'quota_watch', 'night_auto_advance', 'wait_remind',
             'batch_switch', 'first_import')

    # Feishu-only panels and consumers whose background threads stay off when Feishu is not configured.
    FEISHU_ONLY_FEATURES = ('proxy', 'overview', 'topic_seen', 'digest', 'app_setup', 'welcome', 'first_import',
                            'dispatch_cards', 'project_cards', 'project_slash', 'source_watch')

    def __init__(self, *, script_path, component_factory=components, task_runner=False):
        self.runtime = Runtime(script_path=script_path)
        self.messenger = Messenger(self.runtime.log)
        self._component_factory = component_factory
        self.harnesses = {name: Harness(*component_factory(name)) for name in NAMES}
        # The service command line stays Codex-compatible even when a bot enables only another Harness.
        self.argument_harness = self.harnesses[DEFAULT]
        self.topics = Topics(self.harnesses, runtime=self.runtime, messenger=self.messenger)
        self.apps = self.topics.apps
        for name, harness in self.harnesses.items():
            self.apps[name] = BridgeApp(harness, runtime=self.runtime, messenger=self.messenger, topics=self.topics)
        self.voice = self.topics.voice
        self.butler = Butler(self.topics)  # 管家 (docs/butler.md).
        # 直答话题 (docs/usage.md): /agent at a chat's top level, and the messages in such a topic's thread.
        self.agent_command = AgentCommand(self.runtime, self.topics, self.messenger, self.voice)
        self.owner = ''
        self.expected_app_id = ''
        self.pairing_file = None
        self.event_procs = {}  # Each event key's running lark-cli consumer (feishu/events.py SUBSCRIPTIONS).
        self.card_lanes = None
        # As the Harnesses were when the Bridge was built: build_context drops the ones a bot does not enable.
        self.titles = {name: h.spec.title for name, h in self.harnesses.items()}
        self.butler_paths = None  # (state directory, profile) for the butler's tools, set by build_context
        self.task_runner = bool(task_runner)
        self.channels = ChannelRegistry()
        self.plain_presenter = PlainPresenter()
        self.text_router = TextInteractionRouter()
        self.runtime.channels = self.channels
        self.runtime.plain_presenter = self.plain_presenter
        self.runtime.text_router = self.text_router
        self.plugin_manager = None
        self.feishu_channel = None
        self._plugin_ctx = None
        self._plugin_paths = None
        self._harness_config: dict[str, Any] = {}
        self._base_ctx = None
        self._acp_allowed_by_config = True
        self._catalog_refresh_active = False
        self._gateway_plugins: set = set()  # Plugins whose model gateways the Bridge last saw (_sync_plugin_gateways).
        # Each plugin's latest re-read of its gateways on its gateways.dirty (time.monotonic, done or due), and the
        # plugins with one due (_on_gateways_dirty).
        self._gateways_reread: dict[str, float] = {}
        self._gateways_waiting: set = set()
        self._gateways_dirty_lock = threading.Lock()
        self._acp_lock = threading.RLock()
        self._channel_plugins: dict[str, Any] = {}
        # Each plugin's last ``channel.status`` and when (time.monotonic) it came, for an adapter attached after it: at
        # startup, or after an upgrade's health check heard it on the adapter it replaced.
        self._channel_reports: dict[str, tuple[dict[str, Any], float]] = {}
        self._channel_plugins_lock = threading.RLock()
        self.parts_lock = threading.RLock()
        if task_runner:
            # Task runners skip resident extension features and resident plugins; they use PluginStaticView only.
            self.extension_features = ()
        else:
            self._build_parts()

    def __getattr__(self, name):
        """A part not built yet (``PARTS``): built now, with all the others."""
        if name in self.PARTS and 'parts_lock' in self.__dict__:
            self._build_parts()
            try:
                return self.__dict__[name]
            except KeyError:
                pass
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def _build_parts(self):
        """The Bridge's controllers, the optional features and the bot menu, in the order they depend on each
        other. Built once."""
        from covey.app.panels.app_setup import AppSetup
        from covey.app.panels.bot_menu import BotMenu, Panels, known_chats
        from covey.app.panels.digest import Digest
        from covey.app.memory.memory_tidy import MemoryTidy
        from covey.app.launch.directory_picker import DirectoryPicker
        from covey.app.project.dispatch_cards import DispatchCards
        from covey.app.project.project_cards import ProjectCards
        from covey.app.project.project_clicks import stop_tasks
        from covey.app.project.project_talk import ProjectTalk
        from covey.app.project.project_slash import ProjectSlash
        from covey.app.butler.butler_projects import TOOLS as PROJECT_BUTLER_TOOLS
        from covey.app.project.projects import Projects
        from covey.app.project.project_loop import ProjectLoop
        from covey.app.project.project_tidy import ProjectTidy
        from covey.app.project.topic_promote import TopicPromote
        from covey.app.nodes.devices import Devices
        from covey.app.nodes.nodes import Nodes
        from covey.app.web.web_sync import WebSync
        from covey.app.web.web_login import WebLogin
        from covey.app.panels.group_boards import GroupBoards
        from covey.app.panels.group_menu import GroupMenu
        from covey.app.launch.harness_switch import HarnessSwitch
        from covey.app.panels import schedules, usage_report
        from covey.app import butler_peer
        from covey.app.butler import (
            batch_switch, butler_knowledge, butler_memory, butler_search, butler_tools, butler_topics,
        )
        from covey.app.butler.butler_env import ButlerEnv
        from covey.app.web.web_rules import SettingsRules
        from covey.app.butler.butler_tools import ButlerTools
        from covey.app.panels.memguard_alerts import MemguardAlerts
        from covey.app.panels.storage_alerts import StorageAlerts
        from covey.app.launch.home_switch import HomeSwitch
        from covey.app.launch.model_picker import LaunchModelPicker
        from covey.app.panels.overview import Overview
        from covey.app.proxy.proxy import Proxy
        from covey.app.launch.rewind import RewindCards
        from covey.app.memory.memory_collect import AcceptLine
        from covey.app.web.web_settings import Parts as SettingsParts
        from covey.app.steer.source_watch import SourceWatch
        from covey.app.panels.topic_seen import TopicSeen
        from covey.app.panels.weekly_usage import WeeklyUsage
        from covey.app.panels.welcome import Welcome
        from covey.app.panels.revisits import Revisits
        from covey.app.panels.bg_commands import BgCommands
        from covey.app.panels.schedules import Schedules
        from covey.app.panels.owner_ledger import Reconcile as OwnerLedger
        from covey.app.panels.quota_watch import QuotaWatch
        from covey.app.panels.night_auto_advance import NightAutoAdvance
        from covey.app.panels.wait_remind import WaitRemind
        from covey.app.collab.collab_flow import Collaboration
        from covey.app.launch.workspace_manager import WorkspaceManager
        with self.parts_lock:
            if 'features' in self.__dict__:
                return
            self.directory_picker = DirectoryPicker(self.topics)
            self.launch_model_picker = LaunchModelPicker(self.topics)
            self.workspace_manager = WorkspaceManager(self.topics, self.directory_picker.cache)
            self.harness_switch = HarnessSwitch(self.topics)
            self.rewind = RewindCards(self.topics)
            self.proxy = Proxy(self.topics)
            self.weekly_usage = WeeklyUsage(self.runtime, self.messenger, self.voice, self.titles)
            # 用量战报 (app/panels/usage_report.py): a thread that keeps the periods cached for the web page and warms the
            # day's short line through the 辅助模型, sending nothing; /report and the butler's usage_report_send draw one as a
            # picture on demand.
            self.usage_report = usage_report.UsageReport(self.runtime, self.messenger, self.voice, self.topics)
            # 采纳 under an answer card's line that waits in 待审核 (app/memory/memory_collect.py AcceptLine).
            self.memory_accept = AcceptLine(self.runtime, self.messenger, self.voice)
            # 节点 (app/nodes/nodes.py): the gateway the nodes dial, the hub's own node, their alerts; no thread unless
            # COVEY_NODE_LISTEN is set.
            self.nodes = Nodes(self.runtime, self.messenger, self.voice)
            # What the web page's 设置 reads and changes through (app/web/web_settings.py Parts): settings are changed there alone.
            settings_parts = SettingsParts(rules=SettingsRules(self.topics), proxy=self.proxy.panel,
                                           workspaces=self.workspace_manager, gateway=self.nodes.gateway)
            # 手上的事 (app/panels/overview.py): the card pinned in the owner's private chat, when COVEY_PINNED_OVERVIEW=1.
            self.overview = Overview(self.runtime, self.messenger, self.voice, self.titles)
            # The butler's tools (app/butler/butler_tools.py), unless COVEY_BUTLER=0: the state directory and
            # profile are filled in by build_context, before any thread runs.
            self.butler_env = ButlerEnv(self.runtime, self.topics, self.messenger, self.voice, state_dir=None, profile='',
                                    settings=settings_parts, owner_send=self.proxy.owner_send)
            if self.butler_paths is not None:
                self.butler_env.state_dir, self.butler_env.profile = self.butler_paths
            # Every tool core/butler_tool_specs.py names, by the module that runs it.
            self.butler_tools = ButlerTools(self.butler_env, handlers={**butler_tools.TOOLS, **butler_search.TOOLS,
                                                                 **butler_topics.TOOLS,
                                                                 **butler_memory.TOOLS, **butler_knowledge.TOOLS,
                                                                 **batch_switch.TOOLS, **schedules.TOOLS,
                                                                 **usage_report.TOOLS, **butler_peer.TOOLS,
                                                                 **PROJECT_BUTLER_TOOLS})
            self.butler_search = butler_search.ButlerSearch(self.butler_env)  # Reads the checkpoints topics_search looks into.
            # A fold closed by a click on its text (app/clicks/fold_close.py).
            from covey.app.clicks.fold_close import FoldClose
            self.fold_close = FoldClose(self.runtime, self.messenger)
            # A figure's state button: the card shows that state's picture (app/clicks/figure_flip.py).
            from covey.app.clicks.figure_flip import FigureFlip
            self.figure_flip = FigureFlip(self.runtime, self.messenger)
            # A choice on a ui block's input: the block worked out at it (app/clicks/ui_input.py).
            from covey.app.clicks.ui_input import UiInput
            self.ui_input = UiInput(self.runtime, self.messenger)
            # 批量换配置 (app/butler/batch_switch.py): the card the butler's or a lead's topics_switch sends, and the owner's clicks on it.
            from covey.app.butler.batch_switch import BatchSwitch
            self.batch_switch = BatchSwitch(self.runtime, self.topics, self.messenger)
            # The memory watchdog's alerts (service/memguard.py), to a task's topic or the owner's private chat.
            self.memguard_alerts = MemguardAlerts(self.runtime, self.messenger, self.voice)
            # The state directory's disk (app/panels/storage_alerts.py): slow locks and reads watched, a refused write told once.
            self.storage_alerts = StorageAlerts(self.runtime, self.messenger, self.voice)
            # 换主目录 (app/launch/home_switch.py): the web page's change of home moved on, a new home checked at the start, the owner told.
            self.home_switch = HomeSwitch(self.runtime, self.messenger, self.voice)
            # 早晚汇总 (app/panels/digest.py), when COVEY_DIGEST_TIMES is set: a card in the owner's private chat.
            self.digest = Digest(self.runtime, self.messenger, self.voice)
            # 整理记忆 (app/memory/memory_tidy.py), COVEY_MEMORY on: once a day by rules alone, shown on the evening digest.
            self.memory_tidy = MemoryTidy(self.runtime, self.topics)  # Its clock also runs 记忆自己长's weekly look (app/memory/memory_weekly.py).
            self.digest.memory_tidy = self.memory_tidy
            # Its line of old questions has 手上的事's 这些都不用回答了: the click is 手上的事's, then the digest card's.
            self.overview.handed[self.digest.origin] = self.digest.dismissed
            self.overview.unhanded[self.digest.origin] = self.digest.undismissed  # 撤销 under its 已撤下 line.
            # Which topics the owner has seen (app/panels/topic_seen.py): read receipts, when COVEY_PINNED_TOPICS=1.
            self.topic_seen = TopicSeen(self.runtime, lambda ctx, key, handle: self.consume_events(ctx, key, handle))
            # The Feishu app kept up with the Bridge (app/panels/app_setup.py): what it lacks offered in the owner's private
            # chat, added by the developer console after a QR login.
            self.app_setup = AppSetup(self.runtime, self.messenger, self.voice)
            # The welcome card (app/panels/welcome.py): once per new deployment, at the top of the owner's private chat; its
            # examples are taken as the owner's own messages, through handle_event.
            self.welcome = Welcome(self.runtime, self.messenger, self.voice, self.topics, self.handle_event)
            # The 首次导入 card (app/panels/first_import.py): after a new deployment's import, what it took and 全部导入; its
            # project and 接着做 messages are taken as the owner's own, through handle_event.
            from covey.app.panels.first_import import FirstImport
            self.first_import = FirstImport(self.runtime, self.messenger, self.voice, self.topics, self.handle_event)
            # The 派发卡 (app/project/dispatch_cards.py), when COVEY_DISPATCH_CARD=1: the thread that keeps the cards of
            # the work the butler handed to topics up to date; without the switch it has no thread.
            self.dispatch_cards = DispatchCards(self.runtime, self.messenger, self.voice, self.titles)
            self.project_cards = ProjectCards(self.runtime, self.messenger, self.voice, self.titles)  # 专项卡 (COVEY_PROJECTS=1)
            self.project_talk = ProjectTalk(self.butler_env)  # 1-click 找负责人 / 发消息 direct conversation form.
            self.project_slash = ProjectSlash(self.butler_env, self.project_talk, butler=self.butler)  # /p & dynamic active-project slash shortcuts.
            self.projects = Projects(self.butler_env)  # 专项的升级、直接开、降级 (COVEY_PROJECTS=1): the thread that finishes a crashed upgrade
            self.butler_env.projects = self.projects  # What topic_start's ``project`` and the 派发卡's upgrade call (app/butler/butler_topics.py).
            # 整理专项 (app/project/project_tidy.py), COVEY_PROJECT_TIDY: 话题要点, the real-time and scheduled 整理, its cards' clicks.
            self.project_tidy = ProjectTidy(self.runtime, self.messenger, self.voice, self.butler_env)
            self.butler_env.tidy = self.project_tidy  # The butler's projects_tidy and the web page's ``tidy``.
            # A proposal decided on the 看板 or on 手上的事 (its rows are the 看板's): that card is redrawn.
            self.project_tidy.handed["board"] = self.proposal_decided
            # 转成专项提醒 (app/project/topic_promote.py), COVEY_PROJECT_NUDGE with 专项 on: after a turn of an ordinary topic grown big,
            # a card in its thread, once; its clicks. No thread of its own.
            self.topic_promote = TopicPromote(self.runtime, self.messenger, self.voice, self.butler_env)
            # Wakes a project's lead when receipts wait and applies the guards (app/project/project_loop.py), COVEY_PROJECTS=1.
            self.project_loop = ProjectLoop(self.runtime, self.butler_env, stop_tasks)
            # The optional features: each says itself which worker threads (``threads()``: (name, target), each run as
            # ``target(ctx)``) and bot menu items (``menu_items()``: event key -> action) it adds; one off by default adds
            # none of its threads. The order is the threads' (worker_targets) and the menu's. The enabled extensions'
            # (core/extensions.py) come last.
            # The enabled extensions' feature objects also take a top-level message and a card click before the core's
            # (card_routing.py: handle_event, claim) and are closed when the Bridge stops (close).
            if 'extension_features' not in self.__dict__:
                self.extension_features = extensions.features(self)
            self.butler_env.features = tuple(self.extension_features)  # Their sections of the web page's 配置 (app/web/web_settings.py).
            # The devices thread (app/nodes/devices.py): probes, replays the pending reaps, gc; none while COVEY_DEVICES is off.
            self.devices = Devices(self.runtime)
            # The web workbench's sync (app/web/web_sync.py): two threads with COVEY_WEB=1, none without.
            # The 网页登录确认 card (app/web/web_login.py): the page's ``login`` operation, and the owner's 允许 / 不是我 told back to it.
            self.web_login = WebLogin(self.runtime, self.messenger, self.voice,
                                      lambda *args, **kwargs: self.web_sync.client.request(*args, **kwargs))
            self.web_sync = WebSync(self.runtime, self.butler_env, self.web_message, login=self.web_login)
            self.butler_env.web_client = self.web_sync.client
            self.topic_seen.on_seen = self.web_sync.topics_seen
            self.proxy.owner_send.on_change = self.web_sync.owner_send_changed
            # The owner's recalled or edited messages (app/steer/source_watch.py): one thread unless COVEY_SOURCE_WATCH=0.
            self.source_watch = SourceWatch(self.runtime, self.topics, self.messenger, self.voice)
            # 到点回来看 (app/panels/revisits.py): the thread that queues a topic's turn at the time it asked, COVEY_REVISIT=1.
            self.revisits = Revisits(self.runtime, self.topics)
            self.butler_env.revisits = self.revisits
            # 按星期定时自动开启新会话 (app/scheduled_topics.py): default off, zero threads unless COVEY_SCHEDULED_TOPICS is on.
            from covey.app.scheduled_topics import ScheduledTopics
            self.scheduled_topics = ScheduledTopics(self.runtime, self.butler_env)
            # 长命令 (app/panels/bg_commands.py): single-thread /proc monitor and 3 s batched BRIDGE_WAKE dispatcher.
            self.bg_commands = BgCommands(self.runtime, self.topics)
            self.bg_commands.on_change = self.web_sync.bg_changed
            # 周期任务 (app/panels/schedules.py): the thread that starts a turn of the butler or a topic at each time a schedule's rule
            # names, unless COVEY_SCHEDULES=0.
            self.schedules = Schedules(self.runtime, self.topics, self.messenger, self.voice, self.butler)
            # 协作 (app/collab/collab_flow.py), COVEY_COLLAB=1: the thread that dispatches, expires and reconciles its asks, and the
            # API the web page and cards call; without the switch it has no thread.
            self.collab = Collaboration(self.runtime, self.topics, self.messenger, self.voice)
            # The web page's say/stop with a collaboration (app/web/web_ops.py) reach it through the butler's env, as WebSync's Ops does.
            self.butler_env.collab = self.collab
            # 多模型讨论室 (app/model_council.py, app/council_cards.py): 网页或飞书原生讨论室编排与实况卡。
            from covey.app import model_council
            from covey.app.council_cards import CouncilCards
            self.council_cards = CouncilCards(self.runtime, self.topics, self.messenger, self.voice)
            self.council_cards.env = self.butler_env
            self.butler_env.council_cards = self.council_cards
            self.butler_env.council_start = model_council.start_council
            self.council_after = model_council.after_runner
            self.butler_env.web_touch = getattr(self.web_sync, "_touch_topic", None)
            self.topics.butler_env = self.butler_env
            # 忙时快问 (app/steer/quick_ask.py, COVEY_QUICK_ASK with 协作 on): a question in a running topic's thread that only asks
            # how it stands is answered by a read-only look; its turn settles and its records are looked at in 协作's thread.
            from covey.app.steer.quick_ask import QuickAsk
            self.quick_ask = QuickAsk(self.runtime, self.topics, self.messenger, self.voice, self.collab)
            self.collab.quick = self.quick_ask
            for app in self.apps.values():
                app.quick_ask = self.quick_ask.take
            # 等用户的账's 对账 (app/panels/owner_ledger.py): one thread unless COVEY_LEDGER_RECONCILE=0, sending again a card the
            # ledger has and the chat lacks.
            self.owner_ledger = OwnerLedger(self.runtime, self.butler_env)
            # 账号与额度 (app/panels/quota_watch.py): one thread that keeps the quota snapshots current, none with nothing to read.
            self.quota_watch = QuotaWatch(self.runtime, self.messenger, self.voice, self.apps)
            # 夜间自动推进 (app/panels/night_auto_advance.py): one thread; it reads only the question records stamped when asked.
            self.night_auto_advance = NightAutoAdvance(self.runtime, self.topics)
            # 超时提醒 (app/panels/wait_remind.py): one thread; it sends nothing unless the owner turned it on in web settings.
            self.wait_remind = WaitRemind(self.runtime, self.messenger, self.voice)
            features = (self.weekly_usage, self.usage_report, self.workspace_manager, self.memguard_alerts, self.storage_alerts, self.home_switch,
                        self.proxy,
                        self.overview, self.topic_seen, self.butler_tools,
                        self.butler_search, self.butler, self.digest, self.memory_tidy, self.app_setup,
                        self.welcome, self.first_import,
                        self.dispatch_cards, self.project_cards, self.project_slash, self.projects, self.project_tidy,
                        self.project_loop, self.devices, self.nodes, self.web_sync, self.source_watch,
                        self.revisits, self.scheduled_topics, self.bg_commands, self.schedules, self.collab, self.owner_ledger, self.quota_watch,
                        self.night_auto_advance, self.wait_remind, *self.extension_features)
            # The bot menu's items (app/panels/bot_menu.py): each answers in the owner's private chat, its card
            # replacing the one it sent before, or folding and unfolding it while it is the newest (``menu_folds()``).
            self.menu = BotMenu(self.runtime, INBOUND_DIR,
                                {key: action for feature in features
                                 for key, action in getattr(feature, 'menu_items', dict)().items()},
                                Panels(self.runtime, self.messenger), hints=lambda ctx: known_chats(self.proxy.panel, ctx),
                                folds={key: fold for feature in features
                                       for key, fold in getattr(feature, 'menu_folds', dict)().items()})
            # The menu card pinned in each personal group (app/panels/group_menu.py, core/spaces.py personal_groups).
            self.group_menu = GroupMenu(self.runtime, self.messenger, self.voice, self.menu)
            # 手上的事, the pinned board and 早晚汇总 in each of those groups too (app/panels/group_boards.py).
            self.group_boards = GroupBoards(self.runtime, self.messenger, self.voice, self.titles, self.overview,
                                            digest=self.digest)
            self.features = features  # Last: 'features' in the instance says the build is done.

    def proposal_decided(self, ctx, message_id):
        """A proposal of 整理专项 decided on a card that lists it under 等你 (cards/board.py proposal_block, ``from`` board): the
        看板 card ``message_id`` redrawn from a fresh view, else 手上的事 now (it lists them too; no wait for its next look)."""
        if not self.digest.board_refresh(ctx, message_id) and self.overview.enabled():
            self.overview.tick(ctx, redraw=True)

    def web_message(self, event) -> str:
        """The owner's words from the web page (app/web/web_ops.py tell_butler) as the message of a Feishu event at the top level of the
        private chat: the same ``handle_event`` (access, the duplicate check on its id, the extensions, the butler). '' when it went in,
        else why not: the butler cannot take it, so it must not become a topic of its own; or the butler's turn was refused
        before anything of it was written (app/app.py: its model settings, why kept in the message's ledger entry), which the
        page shows on its op since nothing of it is said in Feishu."""
        ctx = self.topics.apps[self.topics.default].harness.context
        if self.butler.app_for(ctx, event, self.runtime.access.is_owner(str(event.get('sender_id') or ''))) is None:
            return '管家现在没有开（部署关了管家，或管家的 Harness 不可用），话没有发出'
        self.handle_event(event, ctx)
        fate = inbound_ledger.entry(ctx.state_dir, str(event.get('message_id') or ''))
        if fate.get('fate') == 'not_queued':
            return str(fate.get('why') or '')
        if fate.get('fate') in ('yielded', 'ignored'):
            # Nothing took it in: the page must not show it as sent.
            why = inbound_ledger.REASONS.get(str(fate.get('reason') or ''), inbound_ledger.FATES[fate['fate']])
            return f'话没有交给管家（{why}），请再发一次'
        return ''

    def main(self, argv=None):
        # Task runners rebuild this Bridge from the same arguments.
        self.runtime.cli_argv = list(sys.argv[1:] if argv is None else argv)
        args = self.build_parser().parse_args(argv)
        ctx = self.build_context(args)
        instance = instance_lock("state-" + service_key(ctx.state_dir))
        if instance is None:
            raise SystemExit("another bridge already owns this state directory")
        if cenv.get("COVEY_MANAGED") == "1":
            # Its own log, kept by size: the Manager's file (any release's rotates at each start) keeps only what came
            # before this (repo review E3).
            from covey.core.logs import keep_log
            log = ctx.state_dir / "bridge.log"
            log_to(log)
            threading.Thread(target=keep_log, args=(log, self.runtime.shutdown), name="bridge-log", daemon=True).start()
        self.log_start(ctx)
        # A new release takes over by a restart (the Manager's or a deploy's); there is no in-place reload.
        signal.signal(signal.SIGTERM, self.shutdown_handler)
        signal.signal(signal.SIGINT, self.shutdown_handler)

        from covey.app.health import bridge_snapshot
        from covey.service.boot import serve
        pid_path = ctx.state_dir / "bridge.pid"
        write_private_text(pid_path, str(os.getpid()))
        workers = {}
        threading.Thread(target=serve, args=(instance, lambda: bridge_snapshot(self.runtime, workers, state_dir=ctx.state_dir),
                                             self.runtime.shutdown),
                         kwargs={'log': self.runtime.log}, name='bridge-health', daemon=True).start()
        previous_receipts = configure_receipts(ctx.state_dir)
        # Its task runners lock the same cards (repo review E4).
        previous_card_locks = configure_card_locks(ctx.state_dir)
        previous_timing = timing.configure(self.runtime.log)  # Millisecond timing lines (core/timing.py).
        scheduler = None  # Joined only once every worker has started.
        hub = None  # The 本机实时通道's (app/turns/live.py), when it is on.

        def stop():
            # How a start that got this far stops, finished or failed (target/auth, backend hook, ...), in this
            # order; a step that raises ends the stop there, leaving the ones after it undone.
            # The pid write is undone here, so a failed startup cannot leave a stale pid file behind.
            for step in (
                    self.runtime.shutdown.set,
                    # 提交回答 said its answer is being sent: its follow-up queues the task (saved, so the next
                    # start runs it) before this process goes, rather than leaving that card wrong.
                    lambda: self.card_lanes is not None and self.card_lanes.drain(queues=self.runtime.card_queues),
                    lambda: self.runtime.jobs.cancel_all(),
                    lambda: self.stop_children(),
                    lambda: scheduler is not None and scheduler.join(timeout=15),
                    lambda: remove_pid(pid_path),
                    lambda: hub is not None and live.stop_hub(),
                    instance.close,
                    lambda: configure_receipts(previous_receipts),
                    lambda: configure_card_locks(previous_card_locks),
                    lambda: timing.flush(),
                    lambda: timing.configure(previous_timing)):
                step()
        with contextlib.ExitStack() as stopping:
            stopping.callback(stop)
            # Old records migrated before anything reads them (core/migrate.py); once done, one file read.
            from covey.core.migrate import migrate
            migrate(ctx.state_dir, log=self.runtime.log, workdir=ctx.default_workdir)  # The home's steps too.
            # A home Covey made gets this release's standard rules (core/home.py refresh); a taken-over one nothing.
            from covey.core import home as homes
            synced = homes.refresh(homes.of(ctx), homes.read(ctx.state_dir))
            if synced:
                self.runtime.log(f"home refreshed: {', '.join(synced)}")
            # The channel's socket before the records are read: a runner's write is on the disk the read finds, or a
            # message waiting on the socket (docs/runtime-locks.md 本机实时通道).
            hub = live.start_hub(ctx.state_dir, self.runtime.log)
            # Read meanwhile: the recovery below reads every job and question record.
            warm_records(ctx.state_dir, then=hub.follow if hub is not None else None)
            self.butler.settle(ctx, self.runtime.log)  # An idle compaction the last Bridge left (app/butler/butler.py).
            if butler_settings.desk_topics_left(ctx.state_dir):  # Retired (docs/butler.md 会话).
                self.runtime.log(butler_settings.DESK_TOPICS_RETIRED)
            self._start_plugins(ctx)
            if self.runtime.feishu_enabled:
                self.welcome.settle(ctx)  # Whether this deployment gets its welcome card, once (app/panels/welcome.py).
                from covey.feishu.sdk import enabled, lark_cli_direct
                lark_cli_direct(ctx.profile, self.runtime.log)  # Before any child starts: they inherit it (S48).
                if enabled():
                    try:
                        from covey.feishu.sdk import client
                        # Import and credentials here, before card clicks are taken (a task runner builds it on a thread
                        # instead: feishu/sdk.py warm_sdk); its connection and token beside (S48).
                        threading.Thread(target=client(ctx.profile).warm, daemon=True, name=background.WARMUP).start()
                    except (OSError, ValueError, ImportError):
                        self.runtime.log('CardKit SDK warmup unavailable; CLI remains available')
                self.start_intake(ctx, connect=False)  # Its modules imported meanwhile, on its own thread.
                self.init_target(ctx)
                self.start_intake(ctx)  # Events come in from here; handled once the workers start (below).
                self._register_feishu_channel(ctx)
            else:
                self.init_local_target(ctx)
                self.runtime.connection_health = {'status': 'none'}
            self.harnesses[self.topics.default].ensure_started(ctx)  # The first job does not check again.
            self.log_startup(ctx)
            self.runtime.jobs.counter = max_job_id(ctx.state_dir)
            recover_question_delivery(ctx, [app.questions for app in self.apps.values()], self.runtime.log)
            try:  # Questions an earlier run held for a project's lead, with the question triage off now: the owner's (app/project/triage.py).
                from covey.app.project import triage as triage_flow
                triage_flow.settle_closed(self.butler_env)
            except Exception as exc:  # noqa: BLE001 - the start does not depend on it
                self.runtime.log(f"held questions not settled at start: {type(exc).__name__}")
            try:  # 批量换配置 an earlier run left switching (app/butler/batch_switch.py settle_all): its card says what is left.
                self.batch_switch.settle_all(ctx)
            except Exception as exc:  # noqa: BLE001 - the start does not depend on it; the next click settles it
                self.runtime.log(f"batch switch not settled at start: {type(exc).__name__}")
            self.notify_stale_jobs(ctx)

            for name, target in self.worker_targets():
                workers[name] = supervised(self.runtime, name, target, ctx)
            scheduler = workers['scheduler']
            self.consume_loop(ctx)
        self.runtime.log("bridge stopped")
        return 0

    def build_parser(self):
        parser = self.argument_harness.build_parser()
        parser.add_argument('--harness-config', type=Path)
        parser.add_argument('--owner', default='', help='owner open_id in this exact Feishu application')
        parser.add_argument('--app-id', default='', help='pin the expected Feishu application identity')
        parser.add_argument('--pairing-file', type=Path, help='one-time owner pairing record issued by covey_pairing.py')
        return parser

    def build_context(self, args):
        config = read_json(args.harness_config) if args.harness_config else {}
        acp_agents.configure(config.get('acp_agents'))  # Before enabled_names: the ACP Harness is on with an agent (core/acp_agents.py).
        gateways.configure(config.get('gateways'))  # Before any Harness reads its gateways (core/gateways.py).
        gateways.configure_quotas(config.get('gateway_quotas'))  # Routes sharing a gateway's quota (core/quota_hold.py).
        ctx = self.argument_harness.context = self.argument_harness.build_context(args)
        self.owner, self.expected_app_id = args.owner, args.app_id
        self.pairing_file = args.pairing_file
        self.runtime.state_dir = ctx.state_dir
        self.runtime.feishu_enabled = bool((ctx.profile or '').strip() or self.expected_app_id or self.pairing_file)
        data_root = paths.data_home() if cenv.get('COVEY_DATA_HOME', '').strip() else ctx.state_dir.parent
        plugin_paths = plugin_store.PluginPaths(data_root, ctx.state_dir)
        self._plugin_paths = plugin_paths
        self._harness_config = dict(config)
        self._base_ctx = ctx
        self._acp_allowed_by_config = 'acp' in (config.get('enabled_harnesses') or NAMES)
        names = enabled_names(config, paths=plugin_paths)
        self.runtime.plugins = PluginStaticView(plugin_paths)
        if not self.runtime.feishu_enabled:
            ctx = dataclasses.replace(ctx, channel='web')
            self.argument_harness.context = ctx
        self.runtime.access.spaces, notes = spaces.parse(config)  # core/spaces.py: the ``spaces`` section.
        for note in notes:
            self.runtime.log(note)
        configure_boards(self.runtime.access.board_groups())  # Each keeps a board record of its own (app/panels/pins.py).
        self.butler_paths = ctx.state_dir, ctx.profile or ''
        if 'butler_env' in self.__dict__:  # Built already (the Bridge's); a task runner's is built later, with these.
            self.butler_env.state_dir, self.butler_env.profile = self.butler_paths
        self.butler.configure(ctx)  # Here, so a task runner's replies stay where the Bridge's do.
        ignored = sorted(set(config.get('harnesses', {})) - set(NAMES))
        if ignored:
            self.runtime.log('harness config ignores Harnesses not in the roster: ' + ', '.join(ignored))
        if 'acp' in (config.get('enabled_harnesses') or ()) and 'acp' not in names:
            self.runtime.log('harness config enables acp without acp_agents, left out')
        retired = retired_enabled(config)
        if retired:
            self.runtime.log('harness config enables retired Harnesses, left out: ' + ', '.join(retired))
        for name in NAMES[1:]:
            if name not in names:
                continue
            harness = self.harnesses[name]
            options = config.get('harnesses', {}).get(name, {}).get('args', [])
            if not isinstance(options, list) or not all(isinstance(x, str) for x in options):
                raise ValueError('Harness args must be an argv list: ' + name)
            parsed = harness.build_parser().parse_args(options + ['--state-dir', str(ctx.state_dir),
                     '--workdir', str(ctx.default_workdir), '--profile', ctx.profile or ''])
            harness.context = harness.build_context(parsed)
            if not self.runtime.feishu_enabled:
                harness.context = dataclasses.replace(harness.context, channel='web')
        for name in names:
            first = models_first(config, name)
            if first:
                self.harnesses[name].context.options['models_first'] = first
        # Controllers share these dictionaries: pruning them also restricts launch/switch choices,
        # native catalog probes, old card routes and task-runner reconstruction.
        for name in set(self.harnesses) - set(names):
            del self.harnesses[name]
            del self.apps[name]
        self.topics.default = names[0]
        return self.harnesses[self.topics.default].context

    def init_target(self, ctx):
        path = ctx.state_dir / 'bot-identity.json'
        persisted = read_json(path) if path.exists() else {}
        try:
            status = run_json(lark_argv(ctx.profile, 'auth', 'status', '--verify', '--json'))
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            transient = (isinstance(exc, subprocess.TimeoutExpired)
                         or 'keychain get failed: keychain access blocked' in str(exc).lower())
            if (not transient or persisted.get('profile') != ctx.profile or not persisted.get('owner')
                    or not persisted.get('app_id') or (self.expected_app_id and persisted['app_id'] != self.expected_app_id)):
                raise
            self.runtime.log(f'auth status unavailable at start ({type(exc).__name__}): using the saved profile binding')
            status = {'appId': persisted['app_id'], 'verified': False, 'identities': {}}
        actual = status.get('appId', '')
        if not actual or (self.expected_app_id and actual != self.expected_app_id):
            raise ValueError('profile application identity does not match --app-id')
        if persisted and persisted.get('app_id') != actual:
            raise ValueError('state belongs to another Feishu application; use a separate state directory')
        user = status.get('identities', {}).get('user', {})
        owner = self.owner or persisted.get('owner') or (user.get('openId') if status.get('verified') and user.get('status') == 'ready' else '')
        if persisted.get('owner') and owner != persisted['owner']:
            raise ValueError('explicit owner conflicts with the existing bot binding')
        if not owner and not self.pairing_file:
            raise ValueError('owner is not verified; authenticate this profile or supply its explicit --owner')
        if not owner:
            pair = read_json(self.pairing_file)
            if pair.get('app_id') != actual or pair.get('expires_at', 0) <= time.time():
                raise ValueError('pairing record is expired or belongs to another application')
        self.runtime.owner_open_id = owner
        bot_open_id = self.bot_open_id(ctx) or persisted.get('bot_open_id') or ''
        self.runtime.access.identify(app_id=actual, bot_open_id=bot_open_id)
        # The owner's name as his login here gives it, else as an earlier start kept it: app/panels/strangers.py's line.
        named = user.get('userName') if user.get('openId') == owner else None
        name = next((n.strip() for n in (named, persisted.get('owner_name')) if isinstance(n, str) and n.strip()), '')
        save = {'app_id': actual, 'owner': owner, 'profile': ctx.profile, 'schema_version': 1,
                **({'bot_open_id': bot_open_id} if bot_open_id else {}), **({'owner_name': name} if name else {})}
        write_json(path, save)
        if owner and (ctx.state_dir / owner_identity.FILE_NAME).exists():
            owner_identity.bind_channel_actor(ctx.state_dir, 'feishu', owner)
            self.runtime.access.files.pop(owner_identity.FILE_NAME, None)

    def init_local_target(self, ctx):
        """Initialize logical owner identity and primary space without Feishu or lark-cli."""
        ident = owner_identity.ensure_local_identity(ctx.state_dir)
        self.runtime.owner_open_id = ident.owner_id
        self.runtime.access.files.pop(owner_identity.FILE_NAME, None)

    def _start_plugins(self, ctx) -> None:
        """Attach PluginManager, bind channel plugin lifecycle hooks, and start enabled plugins."""
        if self.task_runner:
            return
        from covey.app.plugins.manager import PluginManager
        data_root = paths.data_home() if cenv.get('COVEY_DATA_HOME', '').strip() else ctx.state_dir.parent
        self._plugin_ctx = ctx
        self.plugin_manager = PluginManager(plugin_store.PluginPaths(data_root, ctx.state_dir))
        self.runtime.plugins = self.plugin_manager
        self.plugin_manager.supervisor.add_notification_listener(self._on_plugin_notification)
        web_sync = getattr(self, 'web_sync', None)
        if web_sync is not None:
            web_sync.ops.web_plugins.bind_live()
        self.plugin_manager.add_lifecycle_listener(self._on_plugin_lifecycle)
        from covey.app.plugins.plugin_alerts import PluginAlerts
        # A background plugin's alerts to the owner (host.alert.*), and the supervisor's own about a plugin.
        alerts = PluginAlerts(self.runtime, self.messenger, self.voice, self.plugin_manager.paths, ctx)
        self.plugin_manager.supervisor.set_request_handler(alerts.handle)
        self.plugin_manager.supervisor.set_alert_handler(alerts.host_alert)
        self._gateway_plugins = self._plugins_with_gateways()
        try:
            self.plugin_manager.start(background=True)
            self._sync_channel_plugins(ctx)
            self._sync_acp_harness(ctx)
        except Exception as exc:  # noqa: BLE001 - plugin failure must not block Bridge startup
            self.runtime.log(f"plugin manager start failed: {type(exc).__name__}: {exc}")

    def _on_plugin_notification(self, plugin_id: str, method: str, params: dict[str, Any]) -> None:
        """Forward plugin NDJSON notifications to the matching ``SubprocessChannelAdapter``; a ``gateways.dirty`` has
        the plugin's model gateways read again."""
        if method == 'gateways.dirty':
            self._on_gateways_dirty(plugin_id)
            return
        at = time.monotonic()
        with self._channel_plugins_lock:
            if method == 'channel.status':
                self._channel_reports[plugin_id] = (dict(params), at)
            adapter = self._channel_plugins.get(plugin_id)
        if adapter is not None:
            adapter.handle_notification(method, params, at=at)

    def _on_plugin_lifecycle(self, event: str, plugin_id: str) -> None:
        """Hot-register or hot-unload channel adapters and ACP harness when plugins transition; a plugin's model gateways
        and quota source are seen at once too (also when only its settings changed: ``configured``)."""
        ctx = self._plugin_ctx
        if ctx is None:
            return
        if event in ('disabled', 'uninstalled'):
            self._detach_channel_plugin(plugin_id)
        elif event in ('enabled', 'rolled_back'):
            self._detach_channel_plugin(plugin_id)
            self._attach_channel_plugin(plugin_id, ctx)
        if event != 'configured':
            self._sync_acp_harness(ctx)
        plugin_gateways.invalidate_resolve_cache(plugin_id)
        self._sync_plugin_gateways(plugin_id)
        quota = self.__dict__.get('quota_watch')
        if quota is not None:
            quota.wake(self._plugin_quota_ids(plugin_id))

    def _on_gateways_dirty(self, plugin_id: str) -> None:
        """``plugin_id`` says its gateways answer differently now (say, its background probe of the models ended): its
        kept ``resolve`` answers go at once, and the gateway Harnesses read their model menus again
        (_sync_plugin_gateways) at once when the last such re-read was GATEWAYS_DIRTY_SECONDS ago, else once when
        they are up, for all the notices that came meanwhile."""
        plugin_gateways.invalidate_resolve_cache(plugin_id)
        now = time.monotonic()
        with self._gateways_dirty_lock:
            if plugin_id in self._gateways_waiting:
                return
            delay = max(0.0, self._gateways_reread.get(plugin_id, now - GATEWAYS_DIRTY_SECONDS) + GATEWAYS_DIRTY_SECONDS - now)
            self._gateways_waiting.add(plugin_id)
            self._gateways_reread[plugin_id] = now + delay

        def reread():
            if self.runtime.shutdown.wait(delay):
                return
            with self._gateways_dirty_lock:
                self._gateways_waiting.discard(plugin_id)
            self.runtime.log(f"plugin {plugin_id} gateways.dirty: its model gateways are read again")
            plugin_gateways.invalidate_resolve_cache(plugin_id)
            self._sync_plugin_gateways(plugin_id)

        threading.Thread(target=reread, daemon=True, name='gateways-dirty').start()

    def _plugins_with_gateways(self) -> set:
        return {g.plugin.plugin_id for g in gateways.all_gateways() if g.plugin is not None}

    def _sync_plugin_gateways(self, plugin_id: str) -> None:
        """A plugin whose gateways came, went or changed: the gateway Harnesses read their model menus again now."""
        before, self._gateway_plugins = self._gateway_plugins, self._plugins_with_gateways()
        if plugin_id not in before | self._gateway_plugins or not self._catalog_refresh_active or self.task_runner:
            return
        from covey.app.launch_models import ensure_catalog_refresh
        for name in gateways.GATEWAY_HARNESSES:
            app = self.apps.get(name)
            if app is not None:
                ensure_catalog_refresh(self.topics, name, app, trigger_now=True)

    def _plugin_quota_ids(self, plugin_id: str) -> tuple:
        """The id of ``plugin_id``'s quota source, () when it has none (or is gone: its entry goes at the next look)."""
        from covey.core import plugin_manifest
        record = plugin_store.get_installed(self.plugin_manager.paths, plugin_id) if self.plugin_manager else None
        if not record:
            return ()
        try:
            manifest = plugin_manifest.load_manifest(
                self.plugin_manager.paths.plugin_version_dir(plugin_id, str(record.get('current_version', ''))))
        except (plugin_manifest.ManifestError, OSError) as exc:
            self.runtime.log(f"plugin {plugin_id} manifest unreadable for its quota source: {type(exc).__name__}")
            return ()
        return (manifest.quota_source.id,) if manifest.quota_source is not None else ()

    def _sync_acp_harness(self, ctx) -> bool:
        """Hot-attach or detach the ``acp`` Harness as plugin-contributed ACP agents appear or disappear."""
        if 'acp' not in NAMES:
            return False
        plugin_paths = self.plugin_manager.paths if self.plugin_manager is not None else self._plugin_paths
        has_plugin_acp = bool(acp_agents.plugin_agents(paths=plugin_paths))
        has_config_acp = self._acp_allowed_by_config and bool(self._harness_config.get('acp_agents'))
        want_acp = has_plugin_acp or has_config_acp
        refresh_app = None
        attached_now = False
        with self._acp_lock:
            if want_acp:
                if 'acp' not in self.apps:
                    base = self._base_ctx or ctx
                    harness = Harness(*self._component_factory('acp'))
                    options = self._harness_config.get('harnesses', {}).get('acp', {}).get('args', [])
                    if not isinstance(options, list) or not all(isinstance(x, str) for x in options):
                        options = []
                    parsed = harness.build_parser().parse_args(
                        options
                        + [
                            '--state-dir', str(base.state_dir),
                            '--workdir', str(base.default_workdir),
                            '--profile', base.profile or '',
                        ]
                    )
                    harness.context = harness.build_context(parsed)
                    if not self.runtime.feishu_enabled:
                        harness.context = dataclasses.replace(harness.context, channel='web')
                    first = models_first(self._harness_config, 'acp')
                    if first:
                        harness.context.options['models_first'] = first
                    app = BridgeApp(harness, runtime=self.runtime, messenger=self.messenger, topics=self.topics)
                    if 'quick_ask' in self.__dict__:
                        app.quick_ask = self.quick_ask.take
                    self.titles.setdefault('acp', harness.spec.title)
                    self.harnesses['acp'] = harness
                    self.apps['acp'] = app
                    attached_now = True
                    refresh_app = app
                    self.runtime.log('acp harness hot-attached from enabled acp_agent plugin')
                else:
                    refresh_app = self.apps.get('acp')
            elif 'acp' in self.apps and self.topics.default != 'acp':
                self.apps.pop('acp', None)
                self.harnesses.pop('acp', None)
                try:
                    (ctx.state_dir / 'launch-models' / 'acp.json').unlink(missing_ok=True)
                except OSError as exc:
                    self.runtime.log(f'acp launch-models cleanup failed: {exc}')
                self.runtime.log('acp harness detached (no active acp_agent)')
        if refresh_app is not None and self._catalog_refresh_active and not self.task_runner:
            from covey.app.launch_models import ensure_catalog_refresh
            ensure_catalog_refresh(self.topics, 'acp', refresh_app, trigger_now=True)
        return attached_now

    def _on_channel_auth_expired(self, channel_id: str) -> None:
        """Invalidate pending plain-text prompts and approval tokens when a channel loses authentication."""
        cleared = self.text_router.clear_channel(channel_id)
        self.runtime.log(f"channel auth expired channel={channel_id} cleared_prompts={cleared}")

    def _sync_channel_plugins(self, ctx) -> list[str]:
        """Attach ``SubprocessChannelAdapter`` instances for all installed enabled channel plugins."""
        if self.plugin_manager is None:
            return []
        attached: list[str] = []
        for plugin_id, record in sorted(plugin_store.read_registry(self.plugin_manager.paths).items()):
            if not record.get('enabled'):
                continue
            if self._attach_channel_plugin(plugin_id, ctx):
                attached.append(plugin_id)
        return attached

    def _attach_channel_plugin(self, plugin_id: str, ctx) -> bool:
        """Register one enabled ``contributes.channel`` plugin on ``ChannelRegistry`` and wire its yield rules."""
        if self.plugin_manager is None:
            return False
        from covey.app.channels.subprocess_adapter import SubprocessChannelAdapter
        from covey.core import plugin_manifest
        record = plugin_store.get_installed(self.plugin_manager.paths, plugin_id)
        if not record or not record.get('enabled'):
            return False
        version = str(record.get('current_version', '')).strip()
        if not version:
            return False
        try:
            manifest = plugin_manifest.load_manifest(self.plugin_manager.paths.plugin_version_dir(plugin_id, version))
        except Exception as exc:  # noqa: BLE001 - isolate broken plugin manifest
            self.runtime.log(f"channel plugin manifest unreadable plugin={plugin_id}: {type(exc).__name__}")
            return False
        if 'channel' not in manifest.contributes():
            return False
        adapter = SubprocessChannelAdapter.from_manifest(
            plugin_id,
            self.plugin_manager.supervisor,
            manifest,
            access=self.runtime.access,
        )
        adapter.set_auth_expired_handler(self._on_channel_auth_expired)
        # Started before notifications reach it, so its start cannot set back a report: one that came before is in
        # ``_channel_reports`` (taken with it under the lock), one after goes to it.
        adapter.start(lambda ev: self.handle_channel_event(ev, ctx), start_process=False)
        with self._channel_plugins_lock:
            self._channel_plugins[plugin_id] = adapter
            report = self._channel_reports.get(plugin_id)
        if report is not None:
            adapter.handle_notification('channel.status', report[0], at=report[1])
        self.channels.register(adapter, priority=80)
        for loser in adapter.yields_channels:
            if loser != adapter.channel_id:
                # Only what the plugin also receives and acts on itself; every other message stays with ``loser``.
                self.channels.set_yield(loser, adapter.channel_id, adapter.takes_over)
        self.runtime.log(f"channel plugin attached plugin={plugin_id} channel={adapter.channel_id}")
        return True

    def _detach_channel_plugin(self, plugin_id: str) -> None:
        """Stop and unregister one channel plugin adapter on hot disable or uninstall."""
        with self._channel_plugins_lock:
            adapter = self._channel_plugins.pop(plugin_id, None)
        if adapter is None:
            return
        try:
            adapter.stop()
        except Exception as exc:  # noqa: BLE001 - continue detaching channel state
            self.runtime.log(f"channel plugin stop failed plugin={plugin_id}: {type(exc).__name__}")
        self.channels.unregister(adapter.channel_id)
        self.text_router.clear_channel(adapter.channel_id)
        self.runtime.log(f"channel plugin detached plugin={plugin_id} channel={adapter.channel_id}")

    def _register_feishu_channel(self, ctx) -> None:
        """Register the built-in FeishuOfficialChannel on ChannelRegistry when Feishu is enabled."""
        from covey.app.channels.feishu_official import FeishuOfficialChannel
        self.feishu_channel = FeishuOfficialChannel(
            self.messenger,
            profile=ctx.profile,
            voice=self.voice,
            account_id=self.expected_app_id or ctx.profile or '',
        )
        self.channels.register(self.feishu_channel, priority=100)
        self.feishu_channel.start(lambda _ev: None)

    def bot_open_id(self, ctx):
        """This bot's open_id from Feishu: group messages count only when they @ it. '' when unread
        (the saved one is used; without one, group messages are ignored until a restart reads it)."""
        try:
            info = run_json(lark_argv(ctx.profile, 'api', 'GET', '/open-apis/bot/v3/info', '--as', 'bot'), timeout=20)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.runtime.log(f'bot identity unavailable: {type(exc).__name__}')
            return ''
        bot = (info.get('data') or info.get('bot')) if isinstance(info, dict) else None
        open_id = bot.get('open_id') if isinstance(bot, dict) else ''
        return open_id if isinstance(open_id, str) and open_id.startswith('ou_') else ''

    def worker_targets(self):
        """The Bridge's worker threads: (name, target), each target run as ``target(ctx)``."""
        feishu = bool(self.runtime.feishu_enabled)
        core_threads = [('scheduler', self.reply_worker_loop)]
        if feishu:
            core_threads += [('cards', self.card_action_loop), ('menu', self.menu_loop)]
        core_threads.append(('maintenance', self.maintenance_target))
        if feishu:
            core_threads.append(('connections', self.connections_target))
        core_threads += [
            ('availability', lambda ctx: watch_availability(self, ctx)),
            ('outbox', lambda ctx: run_outbox(self, ctx, *OUTBOX_STEPS)),
            ('policy', lambda ctx: run_policy_guard(self, ctx)),
        ]
        feishu_only = ({getattr(self, name) for name in self.FEISHU_ONLY_FEATURES if name in self.__dict__}
                       if not feishu else set())
        feature_threads = [
            thread
            for feature in self.features
            if feature not in feishu_only
            for thread in getattr(feature, 'threads', tuple)()
        ]
        group_threads = [*self.group_menu.threads(), *self.group_boards.threads()] if feishu else []
        return [*core_threads, *feature_threads, *group_threads, *auto_upgrade.targets(self)]

    def maintenance_target(self, ctx):
        """The maintenance thread. Its modules are imported when the thread starts, not when the targets are listed:
        a task runner never lists them, and a test that patches the loop after listing still reaches it."""
        from covey.app.stale import close_stale_records
        from covey.core.maintenance import maintenance_loop
        return maintenance_loop(self.runtime, ctx, close_stale=lambda plan: close_stale_records(self, ctx, plan),
                                prune_web=lambda: self.proxy.web_login.prune_web_caches(ctx))

    def connections_target(self, ctx):
        """The event bus watchdog thread, imported when it starts (as ``maintenance_target``)."""
        from covey.feishu.connections import watch
        return watch(self.runtime, ctx)

    def log_start(self, ctx):
        """The first line of a start: the process, its Manager generation and its code. A start in the same
        generation as the one before is the Manager replacing a Bridge that exited or stopped answering; a
        new one is a deploy or restart (repo review E3: only "received signal 15" was left of it)."""
        from covey.service import manager
        try:
            generation = manager.generation(ctx.state_dir)
        except (OSError, ValueError, KeyError, TypeError):
            generation = "-"  # Not run by a Manager.
        self.runtime.log(f"bridge started pid={os.getpid()} generation={generation} "
                         f"release={self.runtime.script_path.resolve().parents[1].name}")

    def log_startup(self, ctx):
        default = self.apps[self.topics.default]
        self.runtime.log(f"profile={ctx.profile or 'none'} active_workspace={ctx.workspace_name} workdir={ctx.workdir}")
        self.runtime.log("conversation_mode=topic (one Feishu topic per Harness session)"
                         if self.runtime.feishu_enabled else "conversation_mode=topic (channel-agnostic local core)")
        enabled_channels = ','.join(c.channel_id for c in self.channels.list_channels()) or 'web-only'
        self.runtime.log(f"channels_enabled={enabled_channels}")
        from covey.core.ignored_env import ignored_env
        from covey.app.launch_models import start_catalog_refresh
        from covey.app.launch import model_usage
        for line in ignored_env():  # Only here: a task runner builds its context without logging this.
            self.runtime.log(line)
        for line in extensions.unused_env():  # Variables of a feature that was taken out.
            self.runtime.log(line)
        # Which extensions this Bridge runs with, so a deploy check can see them (none: the open core alone).
        self.runtime.log("extensions loaded=" + (",".join(ext.package for ext in extensions.manifests()) or "none"))
        self.runtime.log(
            f"{default.spec.name}_timeout={format_timeout(ctx.timeout)} async_replies=true "
            f"streaming_card={default.cards.streaming}"
        )
        for line in default.backend.startup_lines(ctx):
            self.runtime.log(line)
        self.runtime.log(f"sessions_dir={ctx.sessions_dir} (exists={ctx.sessions_dir.exists()})")
        self.runtime.log(f"target open_id={self.runtime.access.owner_id() or '(will learn from first message)'}")
        self.runtime.log(f"primary_space={self.runtime.access.owner_space() or '(unbound)'}")
        self.runtime.log(f"history={ctx.history_path}")
        self.runtime.log(f"session_path={ctx.session_path}")
        self.runtime.log(f"state_dir={ctx.state_dir}")
        note = self.butler.harness_note(ctx.state_dir)
        if note:
            self.runtime.log(note)
        self._catalog_refresh_active = True
        start_catalog_refresh(self.topics)
        model_usage.start(ctx.state_dir, self.runtime.log)  # The model selects' order (app/launch/model_usage.py).

    def reply_worker_loop(self, ctx):
        WorkspaceScheduler(self.runtime.shutdown, self.runtime.jobs.queue, lambda job: self.process_reply_job(job, ctx),
                           self.runtime.log, state_dir=ctx.state_dir).run()

    def consume_events(self, ctx: BridgeContext, key: str, handle) -> None:
        if ws_intake.enabled(ctx.profile):  # Auto-detected SDK WebSocket for all four keys, no lark-cli consumer.
            return ws_intake.consume(ctx, key, handle=handle, shutdown=self.runtime.shutdown, log=self.runtime.log,
                                     retry_seconds=CARD_ACTION_RETRY_SECONDS)
        consume(ctx, key, handle=handle, set_process=lambda proc: self.event_procs.__setitem__(key, proc),
                shutdown=self.runtime.shutdown, log=self.runtime.log, retry_seconds=CARD_ACTION_RETRY_SECONDS)

    def start_intake(self, ctx: BridgeContext, *, connect=True) -> None:
        """When the SDK transport is available, connect as soon as the app's identity is checked (init_target): the clicks
        and messages that come while the start recovers (until the workers below) are taken in and wait for their
        consumers, a click answered at once (feishu/ws_intake.py HELD_TOAST), where without a connection Feishu refused
        them. ``connect=False`` (before init_target): only its thread, importing what it connects with meanwhile.
        lark-cli's consumers start with the workers when the SDK is unavailable."""
        if ws_intake.enabled(ctx.profile):
            intake = ws_intake.intake(ctx, self.runtime.shutdown, self.runtime.log, CARD_ACTION_RETRY_SECONDS)
            if not connect:
                intake.prepare()
                return
            intake.start()
            # The recovery keeps the connection thread from the CPU until it is over: give it a moment first, so clicks
            # and messages are taken in from here (a few seconds sooner), the recovery starting at most that much later.
            intake.wait_connected(INTAKE_WAIT_SECONDS)

    def consume_loop(self, ctx: BridgeContext) -> None:
        if not self.runtime.feishu_enabled:
            self.runtime.shutdown.wait()
            return
        feishu_thread = supervised(
            self.runtime,
            'feishu-messages',
            lambda c: self.consume_events(c, MESSAGE_EVENT_KEY, self.handle_event),
            ctx,
        )
        try:
            self.runtime.shutdown.wait()
        finally:
            feishu_thread.join(timeout=5)

    def card_action_loop(self, ctx: BridgeContext) -> None:
        if self.card_lanes is None:
            health = consumer(CARD_ACTION_EVENT_KEY)
            health.inline_durations = False  # The lanes report each click's own time.
            self.card_lanes = CardLanes(self.handle_card_action_event, self.card_lane_key, self.runtime.log,
                                        self.runtime.shutdown, health, self.tell_click_failed)
        self.consume_events(ctx, CARD_ACTION_EVENT_KEY, self.card_lanes.submit)

    def menu_loop(self, ctx: BridgeContext) -> None:
        self.consume_events(ctx, MENU_EVENT_KEY, self.handle_menu_event)

    def stop_children(self) -> None:
        for feature in (self.butler, *self.extension_features):
            if hasattr(feature, 'close'):
                feature.close()
        for name in ('revisits', 'schedules'):  # 条件回看's and 条件触发's checks still running (their close).
            if name in self.__dict__:
                self.__dict__[name].close()
        self.channels.stop_all()
        if self.plugin_manager is not None:
            try:
                self.plugin_manager.close()
            except Exception as exc:  # noqa: BLE001 - continue stopping remaining children
                self.runtime.log(f"plugin manager close failed: {type(exc).__name__}")
        stop_processes([(sub.stop_label, self.event_procs.get(key)) for key, sub in SUBSCRIPTIONS.items()],
                       self.runtime.log)
        ws_intake.stop()  # The SDK connection of COVEY_EVENT_TRANSPORT=sdk; nothing when this process opened none.

    def shutdown_handler(self, signum: int, _frame: Any) -> None:
        self.runtime.log(f"received signal {signum}; shutting down")
        self.runtime.shutdown.set()
        self.stop_children()
