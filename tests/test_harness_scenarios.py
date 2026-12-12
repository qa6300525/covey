"""跨 Harness 场景矩阵: the same scenario asked of every core Harness, one test class a scenario, one subTest a cell.

The scenarios (the harness unification plan's §7): 换配置与分叉 (``SwitchScenarioTest``), 协作与只读 (``ReadOnlyScenarioTest``),
超时、中断、补充与提问 (``InterruptScenarioTest``), 隔离 HOME (``HomeScenarioTest``), 双端能力位 (``SurfaceScenarioTest``) and 模型来源
(``SourceScenarioTest``); the columns are core/roster.py CORE_HARNESSES. ``CapabilityProofTest`` holds each
HarnessCapabilities field to what it claims: a backend that declares one names the tests that prove it does it (``PROOFS``),
and where it does not, the Bridge's own gate for it offers nothing (``GATES``, or a named test that asks every core Harness,
``GATED_ELSEWHERE``).

Two layers run here, by default:
- layer 1, pure functions and configuration, no process;
- layer 2, the real backend code driven through the scripted CLIs of tests/fixtures/harness and Codex's FakeRpc, each set up
  the way support/backend_drivers.py's contract drivers set it up; what each scripted CLI shows of a turn is its ``Column``.
Layer 3 (the installed CLI against a scripted local model) is tests/test_harness_real_cli.py; layer 4 (real models, before a
release) tests/test_harness_smoke.py.

Each cell is a ``check_*`` function of (case, the Harnesses to ask, their ``Cells``, their ``Column``s): the test classes here
ask it of the core Harnesses, and an extension asks the same of its own Harness in its own tests, with its own gaps and
columns. A cell that does not hold on a Harness is in its ``Cells``' gaps with why, and asserted not to hold: once it holds the
test fails, so the list stays true. A Harness added to the roster fails ``test_every_core_harness_has_its_rows`` until every
table here has its row.
"""
from __future__ import annotations

import ast
import dataclasses
import json
import os
import queue
import re
import subprocess
import sys
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO, UNSET_OFF, quiet
from support.backend_drivers import DRIVERS
from support.cards import sample_job
from support.fake_backends import CLAUDE_JSONL, SID, TURN, FakeRpc, agent, codex_server, finished, turn
from support.records import write_topic
from support.sessions import write_session_id
from support.world import UnifiedCase

from covey.app import binding, butler_harness, prompts
from covey.app.butler import track_judge
from covey.app.butler.butler_env import ButlerEnv
from covey.app.butler.compaction import Compaction
from covey.app.clicks.task_card import card_look
from covey.app.collab import collab_channel
from covey.app.harnesses import components
from covey.app.launch import switch_handoff
from covey.app.launch.rewind import Rewinds
from covey.app.launch_models import available_models
from covey.app.project import lead_harness
from covey.app.steer.steering import Steering
from covey.app.submission import queue_hint
from covey.app.turns import auto_retry, repos_turn, subagent_recovery, tool_limits
from covey.app.web import web_launch, web_switch
from covey.backends.acp.bridge import session_of, session_ref
from covey.backends.agy import bridge as agy_bridge
from covey.backends.agy import home as agy_home
from covey.backends.claude import argv as claude_argv
from covey.backends.claude import tool_guard
from covey.backends.dsh import bridge as dsh_bridge
from covey.cards.streaming import STEER_ELEMENT_ID, build_stop_action_row
from covey.cards.topic_actions import topic_panel
from covey.core import acp_agents, extensions, gates, gateways, providers, roster
from covey.core.harness import (CONSULT, LEAD, PROXY, READ, TOOL_LIMIT, TOOL_NOTES, HarnessCapabilities, JobCancelled,
                                RunCallbacks, RunInputs, RunRequest, backend_capabilities)
from covey.core.jobs import job_path, list_job_records
from covey.core.roster import CORE_HARNESSES
from covey.core.state import write_json
from covey.core.steer import SteerRefused
from covey.core.store import invalidate_directory
from covey.core.topics import read_topic, topic_file

CORE = tuple(CORE_HARNESSES)
# What a Harness may declare, one item each (``declared``): a field of HarnessCapabilities, and for its two set fields each
# member (``retry:rate_limited``, ``provides:handoff_summary``).
FIELDS = tuple(item for field in dataclasses.fields(HarnessCapabilities)
               for item in ([f"retry:{code}" for code in gates.RETRIES] if field.name == "retry" else
                            [f"provides:{method}" for method in gates.PROVIDABLE] if field.name == "provides" else
                            [field.name]))
HERE = SimpleNamespace(device="", options={})
THERE = SimpleNamespace(device="testbox", options={})  # A turn on a device: only roster.DEVICE_HARNESSES run there.
RUN = "33333333-3333-4333-8333-333333333333"
DRIVER = {driver.name: driver for driver in DRIVERS}  # The core's, and an enabled extension's (support.backend_drivers).
TESTS = Path(__file__).resolve().parent


def backend_of(name):
    return components(name)[1]


def capabilities(name, ctx=HERE):
    return backend_capabilities(backend_of(name), ctx)


def places(name):
    """Where ``name``'s turns run: this machine, and a device for a Harness of roster.DEVICE_HARNESSES."""
    return (("本机", HERE), *((("设备", THERE),) if name in roster.DEVICE_HARNESSES else ()))


# The cells. A cell is asked of every Harness the same way; a matrix's ``Cells`` say where it does not hold.
SWITCH_POINTER = "换配置 · 切过去从新会话开始，切回来也不续别家的或漏了几轮的会话"
SWITCH_SUMMARY = "换配置 · 离开时写交接摘要"
SWITCH_FRESH = "换配置 · 切过去的第一轮在原生边界开新会话"
SWITCH_COMPACT = "换配置 · 换走前要的压缩不带到新 Harness 的会话"
SWITCH_REWIND = "换配置 · 回退标记不带到别的 Harness，也不带到切回来的新会话"
FORK_NATIVE = "分叉 · 有原生分叉的复制会话，没有的从记录开新会话"
LIMIT_GATE = "只读 · 守不住的受限轮开跑前就拒绝（代答轮不拦）"
LIMIT_HELD = "只读 · 开跑的受限轮在 CLI 启动参数里守住"
PROXY_HELD = "代答 · 代答轮的工具在 CLI 启动参数里收窄（只许写联系人笔记）"
CONSULT_HELD = "协作 · 咨询轮在分叉或私有目录里只读开跑，跑完不留"
STOP_BEFORE = "中断 · 开跑前停止：不起进程"
STOP_RUNNING = "中断 · 运行中停止：结果是已停止，整组进程退出"
TIMEOUT = "超时 · 总超时：结果是超时，整组进程退出"
STEER_HANDLE = "补充 · 运行句柄接不接补充和能力位一致"
STEER_LATE = "补充 · 回合结束后再补充，句柄说没发出，不悄悄算发出"
QUESTION_WAY = "提问 · 原生提问的接法和能力位一致"
QUESTION_ASKED = "提问 · 原生提问在一轮里问到并拿到回答（live 当场续，paused 停下后续接）"
HOME_KEPT = "隔离 HOME · 跑完真实 HOME 不变，私有目录清掉"
HOME_APART = "隔离 HOME · 两个话题不共用会话指针和私有目录"
CARD_STEER = "双端 · 卡片上的补充按钮"
CARD_REWIND = "双端 · 卡片上的回退按钮"
WEB_KNOWS = "双端 · 网页知道这个 Harness 能做什么"
# Data contract v62: a topic item carries what the gate table allows its Harness (``actions``) and the spec's title
# (``harness_title``), as the cards read them (app/web/web_switch.py harness_fields).
WEB_TOPIC = "双端 · 网页的话题条目按门控表带 actions、按 spec.title 带名字，和卡片读同一张表"
TITLE = "双端 · 卡片和网页都用 spec.title 称呼它"
CARD_FROM_RUN = "双端 · 一轮的任务卡按后端声明的能力位画"
SOURCE_PREFIX = "来源 · 模型 id 的前缀只归到自己 Harness 的来源，ACP 的会话指针带 agent 名"
PROOF = "能力位 · "  # + a field: declared, it has its proof; not declared, its gate offers nothing.

NO_SUMMARY = ("{} 没有 handoff_summary：换走时新会话带完整记录和最近 3 轮原文，任务卡的交接块写“原来的 Harness 不会写交接摘要”"
              "（app/launch/switch_handoff.py WHY_WORDS），不是静默；离开方有了摘要再接")
NO_WEB = ("网页的模型目录（app/web/web_launch.py catalog）只带 bridge_tools、compaction，不带每个 Harness 能做什么；"
          "v62 起网页按话题条目的 actions 知道（WEB_TOPIC 格逐格比两端）。扩展去掉这一格的缺口后，这一格并进 WEB_TOPIC")
GAPS = {
    (SWITCH_SUMMARY, "dsh"): NO_SUMMARY.format("dsh"),
    (SWITCH_SUMMARY, "agy"): NO_SUMMARY.format("Antigravity"),
    (SWITCH_SUMMARY, "acp"): NO_SUMMARY.format("ACP"),
    (PROXY_HELD, "codex"): "代答轮要用 lark-cli 读聊天（要联网、刷新登录），Codex 的沙箱不收成只读（backends/codex/appserver.py "
                           "sandbox_mode）：只关了 Codex 的 memories，联系人笔记以外的写只靠提示词",
    (PROXY_HELD, "agy"): "agy 的代答轮和普通轮一样起（core/tool_limits_map.py READING 不含 PROXY，没有 deny），只靠提示词",
    (PROXY_HELD, "dsh"): "dsh 只给负责人轮上 read-only 预设，代答轮只靠提示词",
    (PROXY_HELD, "acp"): "ACP agent 的工具和权限不归 Covey 管，代答轮只靠提示词",
    **{(WEB_KNOWS, name): NO_WEB for name in CORE},
}
# What a turn may leave in the real HOME on purpose (HOME_KEPT): Antigravity keeps each topic's conversations in a store of
# its own there (backends/agy/home.py STORES), which the topic's next turn resumes from.
HOME_ADDS = {"agy": (".gemini/antigravity-cli", ".gemini/covey-agy-topics")}
# What a turn may leave in the state directory's tmp on purpose: the empty lock file beside agy's private home of a topic
# (backends/agy/home.py: the home has the same name at each turn of the topic, found under that lock), made again if gone.
SCRATCH_KEPT = {"agy": re.compile(r"agy-home-[0-9a-f]{16}\.lock")}


class Cells:
    """Where the cells of one matrix do not hold: ``gaps`` maps (cell, Harness) to why."""

    def __init__(self, gaps):
        self.gaps = gaps

    def held(self, cell, name) -> bool:
        return (cell, name) not in self.gaps

    def words(self, cell, name) -> str:
        if self.held(cell, name):
            return f"{cell} × {name} 不成立了：修好，或写进 GAPS 并写明原因"
        return f"{cell} × {name} 已经成立：从 GAPS 去掉"

    def check(self, case, cell, name, holds):
        """``holds`` is what the cell does on ``name`` now: it must be what the gaps say."""
        case.assertEqual(bool(holds), self.held(cell, name), self.words(cell, name))


CELLS = Cells(GAPS)


def held(cell, name) -> bool:
    return CELLS.held(cell, name)


def gap_words(cell, name) -> str:
    return CELLS.words(cell, name)


def test_roots():
    """tests/ and each enabled extension's tests/ (a proof may be an extension's test)."""
    return (TESTS, *(d / "tests" for d in extensions.package_dirs() if (d / "tests").is_dir()))


def test_names(dotted) -> bool:
    """Whether ``module.Class.method`` is a test method defined in <module>.py of a test root (read, not imported)."""
    module, cls, method = dotted.split(".")
    for root in test_roots():
        path = root / f"{module}.py"
        if path.is_file():
            for node in ast.parse(path.read_text()).body:
                if isinstance(node, ast.ClassDef) and node.name == cls:
                    return any(isinstance(item, ast.FunctionDef) and item.name == method for item in node.body)
    return False


# ---- Layer 2: the scripted CLIs, as the contract drivers set them up.

def launched_codex(run):
    if not run.rpcs:
        return {"started": False}
    requests = run.rpcs[-1].requests
    return {"started": True, "methods": [method for method, _ in requests], "requests": requests}


def launched_claude(run):
    if not run.claude.called:
        return {"started": False}
    return {"started": True, "argv": list(run.claude.call_args.args[0])}


def launched_acp(run):
    record = run.root / "acp-record.jsonl"
    if not record.exists():
        return {"started": False}
    rows = [json.loads(line) for line in record.read_text().splitlines()]
    return {"started": True, "methods": [row.get("method") for row in rows]}


def launched_record(name):
    def launched(run):
        record = run.root / name
        if not record.exists():
            return {"started": False}
        return {"started": True, **json.loads(record.read_text())}
    return launched


def hang_codex(run, timeout):
    rpc = FakeRpc([])
    rpc.events = queue.Queue()  # No turn/completed and no bridge/closed: read_turn only polls.
    run.rpcs.append(rpc)
    run.stack.enter_context(codex_server(rpc))
    return dataclasses.replace(run.ctx, timeout=timeout)


def hang_claude(run, timeout):
    return dataclasses.replace(run.ctx, timeout=timeout, backend_cmd=[sys.executable, str(CLAUDE_JSONL), "timeout"])


def hang_by(variable, scenario):
    def hang(run, timeout):
        os.environ[variable] = scenario
        return dataclasses.replace(run.ctx, timeout=timeout)
    return hang


def fresh_at_codex(seen, sid):
    return seen["methods"].count("thread/start") == 1 and "thread/resume" not in seen["methods"]


def fresh_in_argv(flag):
    return lambda seen, sid: flag not in seen["argv"] and sid not in seen["argv"]


def claude_holds(seen, limit):
    argv = seen["argv"]
    return "--tools" in argv and argv[argv.index("--tools") + 1] == ",".join(claude_argv.READ_TOOLS)


def codex_holds(seen, limit):
    params = dict(seen["requests"])
    return (params["thread/start"].get("sandbox") == "read-only"
            and params["turn/start"].get("sandboxPolicy") == {"type": "readOnly"})


def agy_holds(seen, limit):
    argv = seen["argv"]
    return "--settings" in argv and json.loads(argv[argv.index("--settings") + 1]) == agy_bridge.READ_ONLY_SETTINGS


def dsh_holds(seen, limit):
    argv, (flag, mode, *_) = seen["argv"], dsh_bridge.LEAD_ARGS
    return flag in argv and argv[argv.index(flag) + 1] == mode == "read-only"


NOTES = "/absolute/contact-notes"


def claude_proxy(seen):
    argv = seen["argv"]
    if "--settings" not in argv or "--tools" not in argv:
        return False
    hooks = json.loads(argv[argv.index("--settings") + 1]).get("hooks", {}).get("PreToolUse") or []
    commands = [hook.get("command", "") for entry in hooks for hook in entry.get("hooks") or []]
    return (argv[argv.index("--tools") + 1] == ",".join(tool_guard.TOOLS) and "--strict-mcp-config" in argv
            and any(command.endswith(f"--notes {NOTES}") for command in commands))


def codex_proxy(seen):
    params = dict(seen["requests"])
    return params["thread/start"].get("sandbox") == "read-only"


def codex_rows(run):
    """Codex's scripted App Server for a limited turn: one that also takes thread/memoryMode/set (a 代答 turn's)."""
    def factory(argv, cwd, env):
        rpc = FakeRpc([finished(turn([agent("final", "Synthetic limited answer.")]))])
        rpc.post = lambda method, params: rpc.requests.append((method, params))
        run.rpcs.append(rpc)
        return rpc
    run.stack.enter_context(codex_server(factory=factory))


@dataclasses.dataclass(frozen=True)
class Column:
    """What one Harness's scripted turns show at layer 2. ``launched(run)``: what its scripted CLI was last started with
    ({"started": False} when nothing started); ``hang(run, timeout)``: ``run``'s context with a CLI that says nothing after
    its start; ``started_fresh(seen, sid)``: ``launched`` shows a new native session, not ``sid``; ``holds(seen, limit)``: the
    CLI was started held to reading; ``proxy(seen)``: a 代答 turn's tools were narrowed; ``before(run)``: what a limited turn
    needs set up first; ``raises``: a stop or a timeout ends ``backend.run`` with JobCancelled or TimeoutExpired instead of
    a result whose outcome says it; ``driver`` and ``hang_scenario``: the contract driver and its scenario a turn that
    ``hang`` makes silent starts from (an extension's Harness whose scripted transport cannot hang: a real process)."""
    launched: Callable
    hang: Callable
    started_fresh: Callable
    holds: Callable = lambda seen, limit: False
    proxy: Callable = lambda seen: False
    before: Callable = lambda run: None
    raises: bool = False
    driver: object = None
    hang_scenario: str = "complete"


COLUMNS = {
    "codex": Column(launched_codex, hang_codex, fresh_at_codex, codex_holds, codex_proxy, codex_rows),
    "claude": Column(launched_claude, hang_claude, fresh_in_argv("--resume"), claude_holds, claude_proxy),
    "dsh": Column(launched_record("record.json"), hang_by("FAKE_DSH_SCENARIO", "slow"), fresh_in_argv("--session-id"),
                  dsh_holds),
    # A tool step under way in "slow": its StallWatch does not take it for hung.
    "agy": Column(launched_record("agy-record.json"), hang_by("FAKE_AGY_SCENARIO", "slow"), fresh_in_argv("--conversation"),
                  agy_holds),
    # "cancel": answers session/cancel, nothing before it.
    "acp": Column(launched_acp, hang_by("FAKE_ACP_SCENARIO", "cancel"),
                  lambda seen, sid: "session/new" in seen["methods"] and "session/load" not in seen["methods"]),
}


def launched(run, columns=COLUMNS):
    return columns[run.driver.name].launched(run)


def one_turn(run, ctx, *, cancel=None, processes=None, controls=None, events=None, session_id=None,
             prompt="Synthetic scenario turn."):
    """One turn of ``run``'s backend itself (no worker), observed: the run's processes, controls and events."""
    callbacks = RunCallbacks(process=(processes if processes is not None else []).append,
                             control=(controls if controls is not None else []).append,
                             event=(lambda kind, data, control: events.append((kind, data, control))) if events is not None
                             else (lambda *args: None))
    return run.app.backend.run(RunRequest(ctx, prompt, session_id, callbacks=callbacks,
                                          inputs=RunInputs(cancel or threading.Event(), run_id=RUN)))


def limited(run, limit, **options):
    return dataclasses.replace(run.ctx, options={**run.ctx.options, TOOL_LIMIT: limit, **options})


class ScenarioCase(UnifiedCase):
    """The UnifiedBridgeApp with every Harness (an ACP agent configured: the Harness is off without one)."""

    def bridge(self):
        from covey.app.unified import UnifiedBridgeApp

        config = self.root / "harnesses.json"
        write_json(config, {"acp_agents": {"fake": {"display": "Fake", "command": ["/absolute/bin/fake-acp", "acp"]}}})
        app = UnifiedBridgeApp(script_path=REPO / "bin/covey_bridge.py")
        ctx = app.build_context(app.build_parser().parse_args(
            ["--workdir", str(self.work), "--state-dir", str(self.root / "state"), "--profile", "test-bot",
             "--harness-config", str(config)]))
        quiet(app, self.logs)
        app.runtime.owner_open_id = "owner"
        self.built.append(app)
        return app, ctx

    def setUp(self):
        env = {name: value for name, value in os.environ.items() if not name.startswith(("COVEY_", "LARK_BRIDGE_"))}
        patch = mock.patch.dict(os.environ, {**env, **UNSET_OFF}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.assertEqual(sorted(set(CORE) - set(self.app.apps)), [], "every core Harness is on in this Bridge")


class SwitchCase(ScenarioCase):
    """A topic of message ``src`` to bind and switch, with no task of it queued or running (a switch would wait for it)."""

    def setUp(self):
        super().setUp()
        self.receive("src", "first question")
        for record in list_job_records(self.ctx.state_dir, limit=0):
            job_path(self.ctx.state_dir, record["key"]).unlink()
        invalidate_directory(job_path(self.ctx.state_dir, "x").parent)
        self.app.runtime.jobs.by_id.clear()

    def topic_on(self, name, mid="src"):
        """The topic of message ``mid`` bound to ``name``: its app and context."""
        _, ctx = self.route(mid)
        data = read_topic(ctx)
        data.update(harness_id=name, model=name + "-model", effort="high", model_settings_snapshot=True,
                    workspace_locked=True, harness_locked=True)
        write_topic(ctx, data)
        return self.route(mid)

    def pointer(self, ctx, name):
        app = self.app.apps[name]
        return app.sessions.read_session_id(ctx.history_path.parent / app.spec.session_filename)

    def switch(self, ctx, name):
        topic = read_topic(ctx)
        binding.switch_topic(self.app.topics, ctx, "chat", {"harness_id": topic["harness_id"],
                             "binding_revision": topic.get("binding_revision", 1)}, name, name + "-model", "high")
        return self.route("src")


class RowsTest(unittest.TestCase):
    def test_every_core_harness_has_its_rows(self):
        self.assertLessEqual(set(CORE), set(DRIVER), "a core Harness without its contract driver "
                             "(support/backend_drivers.py): the layer-2 scenarios start nothing for it")
        self.assertEqual(sorted(COLUMNS), sorted(CORE), "a core Harness without its Column: how layer 2 sees its turns")
        self.assertEqual(sorted(CONSULT_SEEN), sorted(name for name in CORE if capabilities(name).consult))
        self.assertEqual(sorted(QUESTION_TURNS), sorted(name for name in CORE
                                                        if capabilities(name).question_mode != gates.NONE))
        self.assertLessEqual({name for _, name in GAPS}, set(CORE))
        self.assertTrue(all(why.strip() for why in GAPS.values()))
        self.assertLessEqual(set(HOME_ADDS) | set(SCRATCH_KEPT), set(CORE))


# ---- 换配置与分叉

def check_switch_pairs(case, names, partners, cells=CELLS):
    """Layer 1 (the real binding, no CLI), every pair of ``names`` and ``partners``: the Harness switched to starts a new
    session even where it kept a pointer of an earlier binding; switched back, the first one does too (its session missed
    the turns between), and never reads the other's (each keeps its pointer in a file of its own, spec.session_filename)."""
    every = tuple(dict.fromkeys((*names, *partners)))
    case.assertEqual(len({case.app.apps[name].spec.session_filename for name in every}), len(every))
    sid = {name: DRIVER[name].sid for name in every}
    pairs = [(a, b) for a in every for b in every if a != b and (a in names or b in names)]
    for first, second in pairs:
        with case.subTest(f"{first} → {second} → {first}"):
            _, ctx = case.topic_on(first)
            folder = ctx.history_path.parent
            for name in (first, second):
                write_session_id(folder / case.app.apps[name].spec.session_filename, sid[name])
            _, ctx = case.switch(ctx, second)
            after = (case.pointer(ctx, first), case.pointer(ctx, second))
            write_session_id(folder / case.app.apps[second].spec.session_filename, sid[second])
            _, ctx = case.switch(ctx, first)
            back = (case.pointer(ctx, first), case.pointer(ctx, second))
            case.assertEqual(after, (sid[first], None))
            case.assertEqual(back, (None, sid[second]))
            cells.check(case, SWITCH_POINTER, first, after == (sid[first], None) and back == (None, sid[second]))


def check_summary(case, names, cells=CELLS):
    """Layer 1: a summary from the Harness left (``handoff_summary``) where it writes one; where it does not (gaps), the
    handoff says so on the card and carries the record and the last rounds instead."""
    case.assertTrue(switch_handoff.WHY_WORDS["not supported"].strip())
    for name in names:
        with case.subTest(name):
            cells.check(case, SWITCH_SUMMARY, name, callable(getattr(backend_of(name), "handoff_summary", None)))


def check_fork(case, names, cells=CELLS):
    """Layer 1, the 协作 channel's plan (app/collab/collab_channel.py fork_plan) with its reads stubbed: a fork of the
    helper's session where native_fork holds (this machine), the helper's record otherwise and on a device."""
    for name in names:
        for place, ctx in places(name):
            with case.subTest(name, place=place):
                native = capabilities(name, ctx).native_fork
                cells.check(case, FORK_NATIVE, name, fork_offered(name, backend_of(name), ctx) == native)


def check_switch_fresh(case, names, cells=CELLS, columns=COLUMNS):
    """Layer 2: the Harness switched to kept a pointer of an earlier binding; the switch clears it (as switch_topic does
    the incoming side's) and its next turn starts a new session at the scripted CLI."""
    for name in names:
        with case.subTest(name), DRIVER[name].run(case, "complete") as run:
            binding._clear_pointer(run.app, run.ctx.session_path)
            run.app.process_reply_job(run.job, run.ctx)
            case.assertIsNone(run.backend_run.call_args.args[0].session_id)
            cells.check(case, SWITCH_FRESH, name, columns[name].started_fresh(launched(run, columns), run.driver.sid))


def check_switch_compaction(case, names, cells=CELLS):
    """Layer 1 (the real binding and compaction requests): the topic's Harness asked for its session to be compacted
    before its next turn (compact-next.json), then the topic switched to ``name``: neither the new session's first turn nor
    its second compacts on that request, nor does the idle compaction take it, nor, switched back, the source Harness's
    new session (the request was its old session's)."""
    for name in names:
        source = "agy" if name == "claude" else "claude"
        with case.subTest(name):
            app, ctx = case.topic_on(source)
            write_session_id(ctx.session_path, DRIVER[source].sid)
            app.compaction.set_requested(ctx, 5, tokens=70000, threshold=60000, idle=False)
            target, ctx = case.switch(ctx, name)
            job = SimpleNamespace(job_id=9, message_id="om-after-switch")
            first = target.compaction.turn_context(ctx, job, None).options.get("compact_first")
            second = target.compaction.turn_context(ctx, job, DRIVER[name].sid).options.get("compact_first")
            idle = target.compaction.request(ctx) is not None
            back_app, back_ctx = case.switch(ctx, source)
            back = back_app.compaction.turn_context(back_ctx, job, RUN).options.get("compact_first")
            case.assertFalse(first)  # A new session has nothing to compact.
            cells.check(case, SWITCH_COMPACT, name, not (second or idle or back))
            (ctx.history_path.parent / "compact-next.json").unlink(missing_ok=True)


def check_switch_rewind(case, names, cells=CELLS):
    """Layer 1: a 回退 waits for Claude Code's session (rewind-next.json, with that session), then the topic switches to
    ``name``: its turn on its own session takes nothing of it, and switched back the new Claude Code session does not
    either."""
    for name in names:
        with case.subTest(name):
            app, ctx = case.topic_on("claude")
            write_session_id(ctx.history_path.parent / app.spec.session_filename, DRIVER["claude"].sid)
            write_json(binding.marker_path(ctx), {"session_id": DRIVER["claude"].sid, "keep": "u-keep", "job_id": 4,
                                                  "token": "t-rewind"})
            job = SimpleNamespace(job_id=9, message_id="om-after-switch")
            taken = []
            if name != "claude":
                target, ctx = case.switch(ctx, name)
                taken.append(target.rewinds.turn_context(ctx, job, DRIVER[name].sid).options.get("resume_at"))
                app, ctx = case.switch(ctx, "claude")
            taken.append(app.rewinds.turn_context(ctx, job, case.pointer(ctx, "claude")).options.get("resume_at"))
            if name == "claude":  # Its own session: the 回退 is taken, as it should.
                case.assertEqual(taken, ["u-keep"])
                cells.check(case, SWITCH_REWIND, name, True)
            else:
                cells.check(case, SWITCH_REWIND, name, taken == [None, None])
            binding.marker_path(ctx).unlink(missing_ok=True)


def fork_offered(name, backend, ctx):
    """Whether fork_plan forks the helper's native session (the topic files, its session and its transcript there)."""
    ctx = SimpleNamespace(state_dir="/absolute/state", topic_id="t" * 32, workdir="/absolute/work", device=ctx.device,
                          options={})
    harness = SimpleNamespace(backend=backend, spec=components(name)[0])
    with mock.patch.object(collab_channel, "read_object", return_value={"workdir": "/absolute/work"}), \
            mock.patch.object(collab_channel, "helper_session", return_value="helper-session"), \
            mock.patch.object(collab_channel, "_transcript", return_value=True), \
            mock.patch.object(collab_channel, "topic_job_records", return_value=[]):
        return collab_channel.fork_plan(harness, ctx, "h" * 32, "chat").get("fork_session") == "helper-session"


class SwitchScenarioTest(SwitchCase):
    def test_a_switch_starts_afresh_and_switching_back_resumes_neither_the_other_nor_a_stale_session(self):
        check_switch_pairs(self, CORE, CORE)

    def test_leaving_a_harness_hands_over_its_summary_or_says_it_writes_none(self):
        check_summary(self, CORE)

    def test_a_fork_copies_the_native_session_only_where_the_harness_can(self):
        check_fork(self, CORE)
        for name in CORE:  # Which do now: a Harness that starts forking is one more row here.
            self.assertEqual(capabilities(name).native_fork, name in ("claude", "codex"))

    def test_the_first_turn_after_a_switch_starts_a_new_native_session(self):
        check_switch_fresh(self, CORE)

    def test_a_compaction_asked_for_before_a_switch_does_not_compact_the_new_harness_session(self):
        check_switch_compaction(self, CORE)

    def test_a_rewind_waiting_before_a_switch_goes_to_no_other_session(self):
        check_switch_rewind(self, CORE)


# ---- 协作与只读

LIMITS = (READ, LEAD, CONSULT, PROXY)


def check_limit_gate(case, names, cells=CELLS):
    """Layer 1, tool_limits.refusal (app/turns/runs.py asks it before the backend starts): READ wants read_only, CONSULT
    read_only and collab, LEAD the Bridge's tools; a 代答 turn (PROXY) is never refused there; on a device what DEVICE_OFF
    and agy take away is refused."""
    for name in names:
        for place, where in places(name):
            caps = capabilities(name, where)
            wants = {READ: caps.read_only, CONSULT: caps.read_only and caps.collab, LEAD: caps.bridge_tools, PROXY: True}
            for limit in LIMITS:
                with case.subTest(name, place=place, limit=limit):
                    refused = tool_limits.refusal(SimpleNamespace(options={TOOL_LIMIT: limit}), caps, name)
                    cells.check(case, LIMIT_GATE, name, (not refused) == wants[limit])


def check_limit_held(case, names, cells=CELLS, columns=COLUMNS):
    """Layer 2: a READ or LEAD turn the gate lets through starts its scripted CLI held to reading (Claude Code's --tools
    Read,Grep,Glob; Codex's read-only sandbox for the thread and the turn; agy's deny rules; dsh's read-only permission
    preset for a lead)."""
    for name in names:
        for limit in (READ, LEAD):
            if tool_limits.refusal(SimpleNamespace(options={TOOL_LIMIT: limit}), capabilities(name), name):
                continue  # Refused before it starts: check_limit_gate.
            with case.subTest(name, limit=limit), DRIVER[name].run(case, "complete", resume=False) as run:
                columns[name].before(run)
                one_turn(run, limited(run, limit))
                cells.check(case, LIMIT_HELD, name, columns[name].holds(launched(run, columns), limit))


def check_proxy_held(case, names, cells=CELLS, columns=COLUMNS):
    """Layer 2: a 代答 turn (PROXY, its contact's notes TOOL_NOTES) starts its scripted CLI with its tools narrowed to
    reading, searching and writing those notes (Claude Code: tool_guard's tools and its PreToolUse guard); where nothing
    narrows them the turn's rules are its only limit (gaps)."""
    for name in names:
        with case.subTest(name), DRIVER[name].run(case, "complete", resume=False) as run:
            columns[name].before(run)
            one_turn(run, limited(run, PROXY, **{TOOL_NOTES: NOTES}))
            cells.check(case, PROXY_HELD, name, columns[name].proxy(launched(run, columns)))


def consult_claude(case, run):
    one_turn(run, limited(run, CONSULT, fork_session="s-helper"))
    argv = launched(run)["argv"]
    return (argv[argv.index("--tools") + 1] == ",".join(claude_argv.READ_TOOLS) and "--strict-mcp-config" in argv
            and "--fork-session" in argv and argv[argv.index("--resume") + 1] == "s-helper")


def consult_codex(case, run):
    homes = []

    def factory(argv, cwd, env):
        home = Path(env["CODEX_HOME"])
        homes.append((home, home.is_dir()))
        rpc = FakeRpc([finished(turn([agent("final", "Synthetic consult answer.")]))])
        run.rpcs.append(rpc)
        return rpc

    run.stack.enter_context(codex_server(factory=factory))
    one_turn(run, limited(run, CONSULT))
    [(home, there)] = homes
    params = dict(run.rpcs[-1].requests)
    return (home.parent == run.ctx.state_dir / "tmp" and home.name.startswith("codex-consult-") and there
            and not home.exists() and params["thread/start"].get("sandbox") == "read-only"
            and params["turn/start"].get("sandboxPolicy") == {"type": "readOnly"})


def consult_agy(case, run):
    one_turn(run, limited(run, CONSULT))
    seen = launched(run)
    home, argv = Path(seen["home"]), seen["argv"]
    return (home.parent == run.ctx.state_dir / "tmp" and not home.exists() and "--conversation" not in argv
            and "--dangerously-skip-permissions" not in argv and "--settings" in argv
            and json.loads(argv[argv.index("--settings") + 1]) == {**agy_bridge.READ_ONLY_SETTINGS,
                                                                    "allowNonWorkspaceAccess": True}
            and not list((run.ctx.state_dir / "tmp").iterdir()))


# How each Harness that runs a 协作 ask (``collab``) is seen to start it held to reading, apart from the helper's own
# session: Claude Code in a fork with Read, Grep and Glob and no MCP server; Codex in a private CODEX_HOME gone after the
# turn, read-only sandbox; Antigravity in a scratch HOME gone after the turn, deny rules, no conversation of the helper's.
CONSULT_SEEN = {"claude": consult_claude, "codex": consult_codex, "agy": consult_agy}


def check_consult_held(case, names, cells=CELLS, seen=CONSULT_SEEN):
    for name in names:
        if tool_limits.refusal(SimpleNamespace(options={TOOL_LIMIT: CONSULT}), capabilities(name), name):
            continue  # No ask runs on it: check_limit_gate.
        with case.subTest(name), DRIVER[name].run(case, "complete", resume=False) as run:
            cells.check(case, CONSULT_HELD, name, seen[name](case, run))


class ReadOnlyScenarioTest(unittest.TestCase):
    def test_a_turn_held_to_reading_runs_only_where_the_harness_can_hold_it(self):
        check_limit_gate(self, CORE)

    def test_a_held_turns_cli_is_started_held_to_reading(self):
        check_limit_held(self, CORE)

    def test_a_proxy_turns_tools_are_narrowed_where_the_harness_can(self):
        check_proxy_held(self, CORE)

    def test_a_consult_runs_held_to_reading_apart_from_the_helpers_session(self):
        check_consult_held(self, CORE)


# ---- 超时、中断、补充与提问

def ended(run, columns, call):
    """(status, code) of a turn that ended on a stop or a timeout, whichever way its backend says it."""
    if not columns[run.driver.name].raises:
        result = call()
        return result.outcome.status, result.outcome.error_code, result.outcome.resume_allowed
    try:
        call()
    except JobCancelled:
        return "cancelled", "cancelled", False
    except subprocess.TimeoutExpired:
        return "timed_out", "timeout", False
    raise AssertionError("the turn ended on its own")


def group_gone(case, run, processes):
    if run.driver.name == "codex":  # FakeRpc is no process: its connection is closed.
        return run.rpcs[-1].closed
    case.assertTrue(processes)
    for process in processes:
        if process.poll() is None:
            return False
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            continue
        return False  # Something of its group is left.
    return True


def check_stop_before(case, names, cells=CELLS, columns=COLUMNS):
    """Layer 2: a turn stopped before it starts raises JobCancelled and its CLI never starts."""
    for name in names:
        with case.subTest(name), DRIVER[name].run(case, "complete") as run:
            cancel = threading.Event()
            cancel.set()
            with case.assertRaises(JobCancelled):
                one_turn(run, run.ctx, cancel=cancel)
            cells.check(case, STOP_BEFORE, name, launched(run, columns) == {"started": False})


def check_timeout(case, names, cells=CELLS, columns=COLUMNS):
    """Layer 2: a CLI that says nothing after its start, a one-second limit: the turn ends timed out (``timeout``, not
    resumable) and its whole process group has exited. A loaded machine may take longer than the limit to start the CLI
    (ACP's agent is handed over only once it answered initialize): the limit ran out before any process was handed over,
    so the turn is asked once more with room for the start (the 23:12 auto-release's full run, T1198)."""
    for name in names:
        with case.subTest(name):
            for limit in (1, 15):
                with (columns[name].driver or DRIVER[name]).run(case, columns[name].hang_scenario) as run:
                    processes = []
                    ctx = columns[name].hang(run, limit)
                    how = ended(run, columns, lambda: one_turn(run, ctx, processes=processes))
                    if processes or limit == 15:
                        gone = group_gone(case, run, processes)
                        break
            cells.check(case, TIMEOUT, name, how == ("timed_out", "timeout", False) and gone)


def check_stop_running(case, names, cells=CELLS, columns=COLUMNS):
    """Layer 2: 停止 half a second after the CLI of a turn that says nothing started: the turn ends cancelled, not
    resumable, and its whole process group has exited."""
    for name in names:
        column = columns[name]
        with case.subTest(name), (column.driver or DRIVER[name]).run(case, column.hang_scenario) as run:
            cancel = threading.Event()
            timer = threading.Timer(0.5, cancel.set)
            case.addCleanup(timer.cancel)

            class Started(list):  # The stop comes once the CLI is there, however long it took to start.
                def append(self, process):
                    super().append(process)
                    if len(self) == 1:
                        timer.start()

            processes = Started()
            ctx = columns[name].hang(run, 30)
            how = ended(run, columns, lambda: one_turn(run, ctx, cancel=cancel, processes=processes))
            cells.check(case, STOP_RUNNING, name,
                        how == ("cancelled", "cancelled", False) and group_gone(case, run, processes))


def check_steer_handle(case, names, cells=CELLS):
    """Layer 2: the control a turn hands out takes a supplement (``supports_steer``, which app/steer/steering.py reads,
    absent read as True) exactly where the Harness declares steering; one that hands none takes none. Layer 1: the card
    of a message queued behind it says the same (app/submission.py queue_hint)."""
    for name in names:
        with case.subTest(name), DRIVER[name].run(case, "complete") as run:
            controls = []
            one_turn(run, run.ctx, controls=controls)
            handed = [control for control in controls if control is not None]
            takes = bool(handed) and all(getattr(control, "supports_steer", True) for control in handed)
            steering = capabilities(name, run.ctx).steering
            cells.check(case, STEER_HANDLE, name,
                        takes == steering and steering == steers_offered(name, backend_of(name), run.ctx))


def check_steer_late(case, names, cells=CELLS):
    """Layer 2: once the turn has ended (its last control handed is None), a supplement sent to the control it handed out
    is refused (SteerRefused, SteerNotReady among them: not sent, app/steer/steering.py requeues it), never taken as sent;
    a Harness that hands no control takes none."""
    for name in names:
        with case.subTest(name), DRIVER[name].run(case, "complete") as run:
            controls = []
            one_turn(run, run.ctx, controls=controls)
            handed = [control for control in controls if control is not None]
            refused = []
            for control in handed:
                try:
                    control.steer("Too late for that turn.", "late-1")
                except SteerRefused:
                    refused.append(control)
            last_none = not controls or controls[-1] is None
            caps = capabilities(name, run.ctx)
            expects_control = caps.steering or caps.question_mode == gates.LIVE
            cells.check(case, STEER_LATE, name, last_none and len(refused) == len(handed)
                        and bool(handed) == expects_control)


def check_question_way(case, names, cells=CELLS):
    """Layer 1: a Harness with native questions keeps its turn open for the answer (roster live_questions: Claude Code, ACP)
    or pauses it and resumes it with the answer (paused_questions: Codex), and its rules name its question tool when it
    runs the butler; one without asks in the checkpoint's ``questions`` (app/prompts.py ask_words)."""
    for name in names:
        for place, ctx in places(name):
            with case.subTest(name, place=place):
                caps = capabilities(name, ctx)
                entry = roster.HARNESSES[name]
                tool_ok = (bool(caps.question_tool) == caps.questions) if caps.bridge_tools else (
                    not caps.question_tool or caps.questions
                )
                cells.check(case, QUESTION_WAY, name,
                            caps.questions == (entry.live_questions or entry.paused_questions)
                            and not (entry.live_questions and entry.paused_questions)
                            and tool_ok
                            and prompts.ask_words(caps)["tool"] == caps.question_tool)


def asked_claude(case, run):
    """Claude Code keeps the turn open on its AskUserQuestion: answered, the same turn goes on to its reply."""
    events = []

    def event(kind, data, control):
        events.append(kind)
        if kind == "question":
            control.answer(data["request_id"], {"0": {"answers": ["A", "B"]}})

    ctx = dataclasses.replace(run.ctx, backend_cmd=[sys.executable, str(CLAUDE_JSONL), "question"])
    result = run.app.backend.run(RunRequest(ctx, "Ask me.", callbacks=RunCallbacks(event=event),
                                            inputs=RunInputs(threading.Event(), run_id=RUN)))
    return (not result.is_error and result.text == "Answered correctly" and result.outcome.status == "completed"
            and "question" in events and "question_resolved" in events)


def asked_codex(case, run):
    """Codex's request_user_input pauses the turn (the control's wait_for_answer interrupts it, no reply, no outcome);
    the answer goes in a turn that resumes the same thread."""
    question = {"id": 7, "method": "item/tool/requestUserInput", "params": {
        "threadId": SID, "turnId": TURN, "questions": [{"id": "q", "question": "Continue?"}]}}
    rpcs = []

    def factory(argv, cwd, env):
        rows = ([question, finished(turn([], status="interrupted"))] if not rpcs
                else [finished(turn([agent("final", "After the answer.")]))])
        rpcs.append(FakeRpc(rows))
        return rpcs[-1]

    run.stack.enter_context(codex_server(factory=factory))
    first = run.app.backend.run(RunRequest(run.ctx, "Ask me.", callbacks=RunCallbacks(
        event=lambda kind, data, control: kind == "question" and control.wait_for_answer("Continue?")),
        inputs=RunInputs(threading.Event(), run_id=RUN)))
    second = run.app.backend.run(RunRequest(run.ctx, "The answer: yes.", SID, callbacks=RunCallbacks(),
                                            inputs=RunInputs(threading.Event(), run_id=RUN)))
    return ((first.is_error, first.text, first.public_reply, first.outcome) == (False, "Continue?", None, None)
            and [m for m, _ in rpcs[0].requests][-1] == "turn/interrupt"
            and [m for m, _ in rpcs[1].requests][:3] == ["initialize", "thread/resume", "turn/start"]
            and not second.is_error)


def asked_acp(case, run):
    """ACP keeps the turn open on ``elicitation/create``: answered live, the same turn goes on to its reply."""
    events = []

    def event(kind, data, control):
        events.append(kind)
        if kind == "question":
            answers = {"0": {"answers": ["Postgres"]}, "1": {"answers": ["A", "B"]},
                       "2": {"answers": ["是"]}, "3": {"answers": ["3"]}}
            threading.Thread(target=control.answer, args=(data["request_id"], answers), daemon=True).start()

    run.stack.enter_context(mock.patch.dict(os.environ, {"FAKE_ACP_SCENARIO": "elicit"}))
    result = run.app.backend.run(RunRequest(run.ctx, "Ask me.", callbacks=RunCallbacks(event=event),
                                            inputs=RunInputs(threading.Event(), run_id=RUN)))
    return (not result.is_error and "表单回答：" in result.text and result.outcome.status == "completed"
            and "question" in events and "question_resolved" in events)


# How each Harness with native questions is seen to ask one and take its answer at layer 2.
QUESTION_TURNS = {"claude": asked_claude, "codex": asked_codex, "acp": asked_acp}


def check_question_asked(case, names, cells=CELLS, turns=QUESTION_TURNS):
    """Layer 2: a Harness with native questions asks one in its turn and takes the answer (live: the same turn goes on;
    paused: the turn stops and the next one resumes the session with it); one without never asks in a turn (its questions
    go in the checkpoint, check_question_way)."""
    for name in names:
        with case.subTest(name), DRIVER[name].run(case, "complete", resume=False) as run:
            if capabilities(name).questions:
                cells.check(case, QUESTION_ASKED, name, turns[name](case, run))
            else:
                events = []
                one_turn(run, run.ctx, events=events)
                cells.check(case, QUESTION_ASKED, name, not [kind for kind, *_ in events if kind == "question"])


def steers_offered(name, backend, ctx):
    """Whether a message queued behind a running turn of ``backend`` is offered as a supplement (app/submission.py)."""
    job = SimpleNamespace(harness_capabilities=backend_capabilities(backend, ctx), steer_target_job_id=0)
    return "“补充”" in queue_hint(job)


class InterruptScenarioTest(unittest.TestCase):
    def test_a_stop_before_the_start_starts_nothing(self):
        check_stop_before(self, CORE)

    def test_a_turn_past_its_time_ends_as_a_timeout_with_its_process_group_gone(self):
        check_timeout(self, CORE)

    def test_a_stop_while_it_runs_ends_cancelled_with_its_process_group_gone(self):
        check_stop_running(self, CORE)

    def test_a_running_turn_takes_a_supplement_exactly_where_its_harness_steers(self):
        check_steer_handle(self, CORE)

    def test_a_supplement_after_the_turn_ended_is_refused_not_taken_as_sent(self):
        check_steer_late(self, CORE)

    def test_a_native_question_is_taken_the_way_its_harness_asks(self):
        check_question_way(self, CORE)

    def test_a_native_question_is_asked_and_answered_in_a_turn(self):
        check_question_asked(self, CORE)


# ---- 隔离 HOME

def tree(root):
    """Every file and directory under ``root`` (links not followed) with a file's size: what a turn may not change."""
    found = {}
    for folder, dirs, files in os.walk(root):
        for item in dirs + files:
            path = Path(folder) / item
            found[path.relative_to(root).as_posix()] = None if path.is_dir() and not path.is_symlink() else (
                path.lstat().st_size)
    return found


def check_home_apart(case, names, cells=CELLS):
    """Layer 1: two topics on the same Harness keep their session pointers in their own folders (core/topics.py
    topic_file, spec.session_filename), and the one core Harness with a private home a turn (Antigravity,
    backends/agy/home.py) names it and the topic's conversation store after the topic: the same at each of its turns,
    never another's."""
    state, home = Path("/absolute/state"), Path("/absolute/home")
    first, second = "a" * 32, "b" * 32
    for name in names:
        with case.subTest(name):
            spec = components(name)[0]
            pointers = {topic: topic_file(state, topic).parent / spec.session_filename for topic in (first, second)}
            apart = pointers[first] != pointers[second] and all(path.is_relative_to(state) for path in pointers.values())
            if name == "agy":
                apart = apart and (agy_home.home_name(first, home) == agy_home.home_name(first, home)
                                   and agy_home.home_name(first, home) != agy_home.home_name(second, home)
                                   and agy_home.store(first, home) != agy_home.store(second, home))
            cells.check(case, HOME_APART, name, apart)


def check_home_kept(case, names, cells=CELLS, adds=HOME_ADDS, scratch=SCRATCH_KEPT):
    """Layer 2: one turn of a topic with its own HOME (apart from the state directory): what was there is there as it
    was, only what ``adds`` says a Harness keeps there on purpose was added, and the state directory's tmp keeps no
    private home, patch or scratch directory of the turn but what ``scratch`` says."""
    for name in names:
        with case.subTest(name), DRIVER[name].run(case, "complete") as run:
            home = run.root / "home"
            (home / ".gemini" / "config").mkdir(parents=True)
            (home / ".gemini" / "config" / "mcp_config.json").write_text('{"mcpServers": {}}')
            (home / "notes.txt").write_text("the owner's own file")
            run.stack.enter_context(mock.patch.dict(os.environ, {"HOME": str(home)}))
            before = tree(home)
            run.process()
            after = tree(home)
            added = sorted(path for path in after if path not in before)
            kept = scratch.get(name)
            folder = run.ctx.state_dir / "tmp"
            left = [path.name for path in (sorted(folder.iterdir()) if folder.is_dir() else [])
                    if not (kept and kept.fullmatch(path.name) and path.is_file())]
            case.assertEqual({path: after.get(path) for path in before}, before)
            case.assertEqual([path for path in added if not path.startswith(adds.get(name, ()))], [])
            case.assertEqual(left, [])
            cells.check(case, HOME_KEPT, name, True)


class HomeScenarioTest(unittest.TestCase):
    def test_two_topics_on_one_harness_share_neither_a_session_nor_a_private_home(self):
        check_home_apart(self, CORE)

    def test_a_turn_leaves_the_real_home_as_it_was_and_no_private_home_behind(self):
        check_home_kept(self, CORE)


# ---- 双端能力位

def check_card_buttons(case, names, cells=CELLS):
    """Layer 1: a task card's 补充 (cards/streaming.py, from the job's recorded capabilities) and the topic panel's 回退
    (app/launch/rewind.py Rewinds.supported) as each Harness declares them, here and on a device."""
    for name in names:
        for place, ctx in places(name):
            with case.subTest(name, place=place):
                caps = capabilities(name, ctx)
                job = sample_job(harness_id=name, harness_capabilities=caps)
                look = card_look(job)
                row = json.dumps(build_stop_action_row(job, look.steer, switch=look.switch), ensure_ascii=False)
                cells.check(case, CARD_STEER, name, (STEER_ELEMENT_ID in row) == caps.steering)
                rewind = Rewinds(SimpleNamespace(backend=backend_of(name)), runtime=None).supported(ctx)
                panel = json.dumps(topic_panel("t" * 32, 7, (name, 1), rewind=rewind), ensure_ascii=False)
                cells.check(case, CARD_REWIND, name, ("rewind_action" in panel) == caps.rewind)


def check_titles(case, names, cells=CELLS):
    """Layer 1: the launch card's models (app/launch_models.py available_models) and the web page's launch catalog
    (app/web/web_launch.py) name each Harness by spec.title; WEB_KNOWS: the catalog tells the page what the Harness can do
    (its supplement and 回退, the card's two capability buttons); WEB_TOPIC: a topic item tells it (data contract v62)."""
    env = ButlerEnv(runtime=case.app.runtime, topics=case.app.topics, messenger=case.app.messenger,
                    voice=case.app.voice, state_dir=case.ctx.state_dir, profile="test-bot")
    choices = available_models(case.app.topics, case.ctx)
    catalog = web_launch.catalog(env, case.ctx, "chat")["models"]
    for name in names:
        with case.subTest(name):
            title = case.app.apps[name].spec.title
            cards = {entry.get("title") for entry in choices.values() if entry.get("harness") == name}
            web = [entry for entry in catalog if entry["harness"] == name]
            case.assertTrue(cards and web)
            cells.check(case, TITLE, name, cards == {title} and {entry["harness_title"] for entry in web} == {title})
            knows = all({"steering", "rewind"} <= set(entry) or "actions" in entry for entry in web)
            cells.check(case, WEB_KNOWS, name, knows)
            # v62: the topic item's actions are the gate table's for the Harness's context, the same the task card's 补充 and
            # the 能做什么 read, and its name is the spec's.
            app = case.app.apps[name]
            ctx = app.harness.context
            gate = list(gates.actions(backend_capabilities(app.backend, ctx), ctx))
            fields = web_switch.harness_fields(case.app.apps, name, "", None)
            cells.check(case, WEB_TOPIC, name, fields == {"harness_title": title, "actions": gate}
                        and ("steer" in fields["actions"]) == gates.allows(backend_capabilities(app.backend, ctx), gates.STEER, ctx))


def check_card_from_run(case, names, cells=CELLS):
    """Layer 2: a real turn whose task card's facts were taken as a card going out takes them (app/clicks/cards.py
    card_facts): the job the card draws from carries the capabilities its backend declared for the turn's context, and
    its 补充 follows them."""
    for name in names:
        with case.subTest(name), DRIVER[name].run(case, "complete") as run:
            run.app.cards.card_facts(run.ctx, run.job)
            run.process()
            caps = capabilities(name, run.ctx)
            cells.check(case, CARD_FROM_RUN, name,
                        run.job.harness_capabilities == caps and card_look(run.job).steer == caps.steering)


class SurfaceScenarioTest(ScenarioCase):
    def test_the_card_offers_a_supplement_and_a_rewind_exactly_where_the_harness_can(self):
        check_card_buttons(self, CORE)

    def test_both_surfaces_name_a_harness_by_its_title_and_the_web_knows_what_it_can_do(self):
        check_titles(self, CORE)

    def test_a_turns_card_is_drawn_from_what_its_backend_declared(self):
        check_card_from_run(self, CORE)


# ---- 模型来源

def check_source_prefix(case, names, cells=CELLS):
    """Layer 1 (core/providers.py provider_of): a model id of a Harness's own goes to that Harness's own source, one with
    a gateway's prefix to the gateway where the Harness takes it, one with an ACP agent's prefix to that agent; none goes
    to a source of another Harness. ACP's session pointer names its agent (backends/acp/bridge.py session_ref), and one of
    another agent is not this agent's session."""
    case.addCleanup(gateways.configure, None)
    case.addCleanup(acp_agents.configure, None)
    gateways.configure({"scenegw": {"display": "SceneGW", "prefix": "scenegw/", "base_url": "https://gw.example",
                                    "key_env": "SCENEGW_KEY", "harnesses": ["codex", "dsh"]}})
    acp_agents.configure({"fake": {"display": "Fake", "command": ["/absolute/bin/fake-acp", "acp"]},
                          "gem": {"command": ["/absolute/bin/gem"]}})
    of = providers.provider_of
    for name in names:
        with case.subTest(name):
            own = of(name, "plain-model")
            prefixed = [of(name, model) for model in ("scenegw/m", "fake/m", "gem/m")]
            alone = own is not None and own.harness == name and not own.prefix
            apart = all(found is None or found.harness == name for found in prefixed)
            if name == "codex":
                apart = apart and of(name, "scenegw/m").key == "scenegw"
            if name == "acp":
                agent = acp_agents.agents()["fake"]
                apart = (apart and of(name, "fake/m").key == "fake" and of(name, "gem/m").key == "gem"
                         and of(name, "other/m") is None and session_ref(agent, "s1") == "fake:s1"
                         and session_of(agent, "fake:s1") == "s1" and session_of(agent, "gem:s1") == "")
                alone = True  # Every ACP model names its agent: there is no model of the Harness alone.
            cells.check(case, SOURCE_PREFIX, name, alone and apart)


class SourceScenarioTest(unittest.TestCase):
    def test_a_models_prefix_names_a_source_of_its_own_harness_and_acp_pointers_name_their_agent(self):
        check_source_prefix(self, CORE)


# ---- 能力位: declared, proved; not declared, not offered

PROOFS = {
    "question_mode": {"claude": "test_claude.ClaudeAlignmentTests.test_native_question_multiselect_and_ack",
                      "codex": "test_native_questions.CodexNativeQuestionDeliveryTests."
                               "test_native_question_successful_delivery_allows_answer_resume",
                      "acp": "test_acp.NegotiationTests.test_elicitation_form_end_to_end_through_native_questions_card_and_answer"},
    "question_tool": {name: "test_matrix.RulesRowTest.test_how_its_turn_asks_the_owner" for name in ("claude", "codex")},
    "question_refusal": {},
    "steer": {"claude": "test_claude.ClaudeAlignmentTests.test_steer_waits_for_accepted_supplement",
              "codex": "test_codex.CodexVerifiedReplyTests.test_steering_revokes_and_advances_generation_before_input",
              "agy": "test_agy.AntigravityTests.test_a_supplement_stops_the_turn_and_the_conversation_goes_on_with_it"},
    "steer_reads": {"claude": "test_steer.ClaudeSteerTest.test_the_replayed_supplement_reports_that_the_model_took_it",
                    "codex": "test_codex.CodexVerifiedReplyTests.test_codex_steer_read_and_tail_unread_contract",
                    "agy": "test_agy.AntigravityTests."
                           "test_a_supplement_waits_for_the_running_step_and_the_next_process_reads_it_after_it"},
    "system_rules": {"claude": "test_rules_sent.ChannelTest.test_claude_code_appends_them_on_every_invocation",
                     "codex": "test_rules_sent.ChannelTest.test_codex_keeps_the_threads_and_tells_a_turns_own_in_its_input",
                     "dsh": "test_rules_sent.ChannelTest.test_dsh_puts_them_after_its_persona_with_no_prompt_variables_left",
                     "agy": "test_rules_sent.ChannelTest.test_agy_reads_them_from_its_private_homes_gemini_md"},
    "retry:rate_limited": {
        "claude": "test_claude.ClaudeAlignmentTests.test_every_rate_limit_ends_as_rate_limited",
        "codex": "test_auto_retry.AutoRetryTest."
                 "test_a_codex_turn_that_hit_a_limit_or_a_passing_fault_is_retried_and_a_refused_one_is_not",
        "dsh": "test_dsh.DshTests.test_failures_map_to_bridge_codes_without_native_text",
        "agy": "test_agy.AntigravityTests.test_a_limit_and_a_passing_fault_are_told_from_what_no_retry_gets_past",
        "acp": "test_acp.FailureTests.test_non_auth_rate_limit_and_server_fault_trigger_auto_retry"},
    "retry:server_fault": {
        "claude": "test_claude.ClaudeAlignmentTests.test_every_rate_limit_ends_as_rate_limited",
        "codex": "test_auto_retry.AutoRetryTest."
                 "test_a_codex_turn_that_hit_a_limit_or_a_passing_fault_is_retried_and_a_refused_one_is_not",
        "dsh": "test_dsh.DshTests.test_failures_map_to_bridge_codes_without_native_text",
        "agy": "test_agy.AntigravityTests.test_a_limit_and_a_passing_fault_are_told_from_what_no_retry_gets_past",
        "acp": "test_acp.FailureTests.test_non_auth_rate_limit_and_server_fault_trigger_auto_retry"},
    "retry:incomplete": {"claude": "test_claude.ClaudeAlignmentTests.test_a_settle_wait_with_no_finished_turn_is_still_a_settle_timeout"},
    # C8: the installed CLI refused a real write (BRIDGE_C8_REAL_CLI=1); Antigravity's hook, short of that.
    "consult": {"claude": "test_collab_c8.ClaudeC8.test_a_consult_fork_refuses_every_write_and_leaves_the_forked_session_as_it_was",
                "codex": "test_collab_c8.CodexC8."
                         "test_a_consult_fork_in_a_private_home_refuses_every_write_and_leaves_the_owners_home_as_it_was",
                "agy": "test_collab_backends.AntigravityConsultTest."
                       "test_the_hook_lets_reading_tools_through_and_refuses_the_rest_and_what_it_cannot_read"},
    "read_only": {"claude": "test_tool_limits.ClaudeArgvTests.test_a_read_turn_has_read_grep_and_glob_and_no_mcp_server",
                  "codex": "test_tool_limits.CodexSandboxTests."
                           "test_a_read_turn_runs_in_the_read_only_sandbox_for_the_thread_and_the_turn",
                  "agy": "test_harness_scenarios.ReadOnlyScenarioTest.test_a_held_turns_cli_is_started_held_to_reading"},
    "bridge_tools": {name: "test_matrix.LeadRowTest.test_a_leads_turn_is_held_to_reading_with_its_tools_on_every_harness"
                     for name in ("claude", "codex", "dsh", "agy")},
    "native_fork": {"claude": "test_native_fork.NativeForkTests.test_claude_resumes_the_source_into_a_new_session_only_before_its_own",
                    "codex": "test_native_fork.NativeForkTests.test_codex_forks_the_source_thread_and_keeps_the_new_one"},
    "rewind": {"claude": "test_rewind.ClaudeRuntimeTest.test_a_rewound_session_resumes_at_the_kept_entry_and_compacts_on_the_next_turn"},
    "session_files": {"claude": "test_subagent_recovery.ReadTest.test_each_subagent_with_its_end_and_last_text"},
    "compaction": {"claude": "test_claude.ClaudeCompactionTests.test_compacting_alone_runs_one_process_and_shows_nothing",
                   "agy": "test_agy.AntigravityTests.test_a_turn_asked_to_compact_first_compacts_then_runs"},
    "ask_once": {"codex": "test_native_judge.CodexJudgeTest."
                          "test_one_question_is_an_ephemeral_read_only_exec_with_its_words_on_standard_input",
                 "agy": "test_native_judge.AgyJudgeTest."
                        "test_one_question_in_a_scratch_home_with_the_deny_rules_and_its_words_on_standard_input"},
    "external_cwd": {"agy": "test_matrix.ExternalRowTest."
                            "test_an_external_topic_is_told_nothing_of_the_homes_repositories_and_each_harness_leaves_its_files_out"},
    "model_requests": {},
    # "hook" (Claude Code: its hooks remind and refuse), "count" (agy: it refuses, the Bridge reminds).
    "tool_budget": {"claude": "test_tool_budget.ClaudeHookTest.test_the_call_past_the_budget_is_refused_naming_its_tool",
                    "agy": "test_tool_budget.AgyHookTest.test_the_call_past_the_budget_is_refused_and_every_other_passes"},
    "images": {"claude": "test_claude.ClaudeAlignmentTests.test_native_image_uses_message_block",
               "codex": "test_device_gates.DeviceTurn.test_the_image_the_hub_reads_for_claude_has_its_device_path_for_codex"},
    "provides:handoff_summary": {
        "claude": "test_claude.ClaudeHandoffSummaryTests.test_the_old_model_summarizes_a_fork_of_the_old_session_which_stays_as_it_was",
        "codex": "test_codex.CodexHandoffSummaryTests.test_the_summary_is_an_ephemeral_read_only_fork_with_no_tool"},
    "provides:session_digest": {"agy": "test_collab_backends.TrajectoryTest.test_the_text_of_each_step_in_order_ids_left_out"},
    "provides:subagent_report": {"claude": "test_subagent_recovery.ReadTest.test_each_subagent_with_its_end_and_last_text"},
    "provides:fork_at": {"claude": "test_rewind.ClaudeSideTest."
                                   "test_the_kept_entry_is_the_prompts_parent_and_the_files_are_those_a_file_rewind_would_change"},
    "provides:stop_command": {
        "claude": "test_steer_interrupt.CommandStopTest.test_the_foreground_command_is_found_and_stopped_with_what_it_started",
        "agy": "test_agy.AgyControlStagingTests.test_stop_command_stops_the_step_with_the_note_ahead_of_the_supplement"},
    "provides:policy_signals": {"claude": "test_claude_policy.PolicyTests.test_only_explicit_live_envelopes_trigger"},
    "provides:quota_refine": {"claude": "test_quota.GatewayFailure."
                                        "test_a_spent_pool_is_a_spent_quota_with_the_sources_time_whatever_the_status"},
    "provides:compact_session": {
        "claude": "test_claude.ClaudeCompactionTests.test_compacting_alone_runs_one_process_and_shows_nothing",
        "agy": "test_agy.AntigravityTests.test_the_idle_compaction_is_agys_own_compact_with_slash_commands_on"},
    "provides:one_shot": {"claude": "test_assist.ClaudeEnvelopeTest."
                                    "test_the_one_shot_runs_inside_the_backends_one_shot_with_its_settings"},
    "provides:account_pool": {"agy": "test_agy_accounts.MovedRulesTests.test_the_snapshots_are_made_from_the_state_one_a_group"},
    "provides:ask_ready": {"agy": "test_gates.ReadersTest."
                                  "test_a_harness_says_its_sign_in_before_a_question_only_where_it_declares_it"},
    "provides:quota_source": {"codex": "test_codex_quota.ReadTest.test_the_quota_watch_reads_it_like_any_command_source"},
}


def _app(backend, ctx):
    return SimpleNamespace(backend=backend, harness=SimpleNamespace(context=ctx, backend=backend))


def _retries(kind):
    def offered(name, backend, ctx):
        with mock.patch.object(auto_retry, "long_ladder", return_value=True):
            return auto_retry.applies(_app(backend, ctx), ctx, kind)
    return offered


def _steering(method):
    def offered(name, backend, ctx):
        steering = object.__new__(Steering)
        steering.harness = SimpleNamespace(backend=backend)
        return getattr(steering, method)(ctx)
    return offered


def _limit(limit):
    def offered(name, backend, ctx):
        return not tool_limits.refusal(SimpleNamespace(options={TOOL_LIMIT: limit}, device=ctx.device),
                                       backend_capabilities(backend, ctx), name)
    return offered


def _subagents(name, backend, ctx):
    """Whether a failed turn's subagents are read from its session files (app/turns/subagent_recovery.py)."""
    record = {"status": "failed", "session_id": "s", "created_at": 1.0}
    harness = SimpleNamespace(backend=backend)
    if getattr(backend, "subagent_report", None) is None:
        return subagent_recovery.collect(harness, ctx, record) is not None
    item = [{"id": "a1", "description": "d", "end": "completed", "text": "x"}]
    with mock.patch.object(type(backend), "subagent_report", return_value=item):
        return subagent_recovery.collect(harness, ctx, record) is not None


def _external_cwd(name, backend, ctx):
    """Whether a topic keeping off this machine's files starts in its outputs directory (app/turns/repos_turn.py)."""
    job = SimpleNamespace(harness_capabilities=backend_capabilities(backend, ctx))
    turn = SimpleNamespace(workdir=Path("/absolute/work"))
    with mock.patch.object(repos_turn.home_turn, "external", return_value={"dir": "/absolute/outputs"}), \
            mock.patch.object(repos_turn.home, "external_start", return_value="/absolute/outputs"):
        return repos_turn.start_of(turn, job, {}) == "/absolute/outputs"


# The Bridge's own gate for a declared item, asked with the real backend: what it offers (name, backend, ctx) -> bool.
# Declared, it offers it; not declared, it offers nothing.
GATES = {
    "question_mode": lambda name, backend, ctx: roster.HARNESSES[name].question_mode != gates.NONE,
    "question_tool": lambda name, backend, ctx: bool(prompts.ask_words(backend_capabilities(backend, ctx))["tool"]),
    "steer": lambda name, backend, ctx: steers_offered(name, backend, ctx),
    "native_fork": fork_offered,
    "retry:rate_limited": _retries(auto_retry.RATE_LIMITED),
    "retry:server_fault": _retries(auto_retry.SERVER_FAULT),
    "retry:incomplete": _retries(auto_retry.INCOMPLETE),
    "steer_reads": _steering("reports_reads"),
    "provides:stop_command": _steering("stops_commands"),
    "compaction": lambda name, backend, ctx: Compaction(SimpleNamespace(backend=backend), runtime=None).supported(ctx),
    "session_files": _subagents,
    "provides:subagent_report": _subagents,
    "rewind": lambda name, backend, ctx: Rewinds(SimpleNamespace(backend=backend), runtime=None).supported(ctx),
    "bridge_tools": lambda name, backend, ctx: (butler_harness.takes_tools(_app(backend, ctx))
                                                and lead_harness.runs_lead(_app(backend, ctx))),
    "read_only": _limit(READ),
    "consult": _limit(CONSULT),
    "external_cwd": _external_cwd,
    "ask_once": lambda name, backend, ctx: track_judge.native(backend, ctx),
}
# Items whose gate is inside a larger flow: the test that asks it of every core Harness (and GAPS-like lists of its own
# where it does not hold), or why there is no gate.
GATED_ELSEWHERE = {
    "system_rules": "test_harness_scenarios.CapabilityProofTest.test_a_real_turn_hands_its_backend_only_what_it_declared",
    "model_requests": "test_harness_scenarios.CapabilityProofTest.test_a_real_turn_hands_its_backend_only_what_it_declared",
    "tool_budget": "test_matrix.RulesRowTest.test_the_butlers_working_call_past_its_tool_budget_is_refused",
    "question_refusal": "test_gates.ReadersTest.test_a_question_refused_ends_the_run_where_the_harness_says_so",
    "provides:handoff_summary": "test_gates.ReadersTest.test_a_switch_asks_for_a_summary_only_of_a_harness_that_writes_one",
    "provides:session_digest": "test_gates.ReadersTest.test_a_digest_is_read_only_of_a_harness_that_provides_it",
    "provides:fork_at": "test_gates.ReadersTest.test_a_fork_at_a_point_only_on_a_harness_that_provides_it",
    "provides:compact_session": "test_gates.ReadersTest.test_the_idle_compaction_starts_only_for_a_harness_that_compacts_alone",
    "provides:policy_signals": "test_gates.ReadersTest.test_the_policy_guard_reads_only_a_harness_that_gives_signals",
    "provides:quota_refine": "test_gates.ReadersTest.test_a_spent_quota_is_refined_only_where_the_harness_says_so",
    "provides:one_shot": "test_gates.ReadersTest.test_the_bridges_one_shot_answers_only_for_a_harness_that_declares_it",
    "provides:account_pool": "test_gates.TableTest.test_a_declaration_asked_by_name_reads_the_backend",
    "provides:ask_ready": "test_gates.ReadersTest.test_a_harness_says_its_sign_in_before_a_question_only_where_it_declares_it",
    "provides:quota_source": "test_codex_quota.SourceTest.test_an_enabled_codex_is_read_with_the_command_its_turns_run",
}
NO_GATE = {
    "images": "没有要拦的入口：图片照样按路径写进这一轮的消息；images 只决定随提示词附上原图和它的上限"
              "（app/turns/runs.py _fit_images，(0, 0) 是附上但不知道上限）",
}


def declared(caps, term) -> bool:
    """Whether ``caps`` declare ``term`` (TERMS): a field on (not "none", "", "continue", (), False), or a member of a set
    field (``retry:rate_limited``, ``provides:handoff_summary``)."""
    field, _, member = term.partition(":")
    value = gates.value(caps, field)
    if member:
        return isinstance(value, (frozenset, set, tuple, list)) and member in value
    if field == "question_refusal":
        return value == gates.ENDS_RUN
    return gates.has(caps, field)


def check_proofs(case, names, proofs=PROOFS, cells=CELLS):
    """Declared on this machine, an item (TERMS) has its proof for that Harness, or its gap; a proof for one no longer
    declared fails too. Every proof names a test that is there. A row of ``proofs`` for an item this release does not
    have (an older name) is not read."""
    for field in FIELDS:
        for name in names:
            with case.subTest(field, harness=name):
                is_declared = declared(capabilities(name), field)
                proved = name in proofs.get(field, {})
                if is_declared:
                    cells.check(case, PROOF + field, name, proved)
                else:
                    case.assertFalse(proved, f"{field} × {name}: not declared, its proof row goes")
                if proved:
                    case.assertTrue(test_names(proofs[field][name]), proofs[field][name])


def check_gates(case, names, cells=CELLS):
    """Layer 1: each item's gate, asked with the real backend here and on a device, offers it exactly where the backend
    declares it."""
    for field, offered in GATES.items():
        for name in names:
            for place, ctx in places(name):
                with case.subTest(field, harness=name, place=place):
                    backend = backend_of(name)
                    is_declared = declared(backend_capabilities(backend, ctx), field)
                    consistent = bool(offered(name, backend, ctx)) == is_declared
                    if place == "本机":
                        cells.check(case, PROOF + field, name, consistent)
                    else:
                        case.assertTrue(consistent)


def check_handed(case, names):
    """Layer 2, the gates inside the worker: a turn's bridge rules go at the system level (RunRequest.instructions) only
    to a backend that declares system_instructions, and the task card waits for the first model request
    (_task_monitor's ``starting``) only of one that declares model_requests."""
    from covey.app.turns import worker
    for name in names:
        with case.subTest(name), DRIVER[name].run(case, "complete") as run:
            monitor = run.stack.enter_context(mock.patch.object(worker, "_task_monitor", wraps=worker._task_monitor))
            run.process()
            caps = capabilities(name, run.ctx)
            request = run.backend_run.call_args.args[0]
            case.assertEqual(bool(request.instructions), caps.system_instructions)
            case.assertEqual(bool(monitor.call_args.kwargs["starting"]), caps.model_requests)


# ACP lights its negotiated capabilities from what each agent offered in its last turn (backends/acp/offer.py), on top
# of its always-on live questions and rate-limit/server-fault retry. Here an agent has offered everything ACP can
# (resume, images, the system prompt, steering, a fork, MCP) and is verified for both holds: each field it lights has
# its proof, and each gate offers exactly what it lights.
NEGOTIATED = "test_acp.NegotiationTests."
ACP_PROOFS = {
    "question_mode": {"acp": PROOFS["question_mode"]["acp"]},
    "retry:rate_limited": {"acp": PROOFS["retry:rate_limited"]["acp"]},
    "retry:server_fault": {"acp": PROOFS["retry:server_fault"]["acp"]},
    **{field: {"acp": NEGOTIATED + test} for field, test in (
        ("images", "test_images_go_with_the_prompt_when_offered_and_not_dropped"),
        ("steer", "test_a_supplement_goes_into_the_running_turn_over_steering_when_offered"),
        ("native_fork", "test_a_fork_copies_the_source_session_when_offered_else_starts_afresh_and_says_so"),
        ("system_rules", "test_the_rules_go_at_the_system_level_when_offered_else_ahead_of_the_prompt"),
        ("read_only", "test_a_held_turn_runs_only_on_a_verified_agent_and_lets_only_reading_through"),
        ("consult", "test_a_held_turn_runs_only_on_a_verified_agent_and_lets_only_reading_through"))},
}


class AcpNegotiatedProofTest(unittest.TestCase):
    def setUp(self):
        from covey.backends.acp import bridge as acp_bridge, offer as acp_offer
        self.addCleanup(acp_agents.configure, None)
        acp_agents.configure({"fake": {"command": ["/absolute/bin/fake-acp", "acp"], "verified": ["read_only", "consult"]}})
        everything = acp_offer.Offer(**{name: True for name in acp_offer.Offer.__dataclass_fields__})
        patch = mock.patch.object(acp_bridge.AcpBackend, "offer_of", staticmethod(lambda ctx, agent: everything))
        patch.start()
        self.addCleanup(patch.stop)

    def test_what_an_agent_offered_is_proved_and_its_gates_offer_it(self):
        caps = capabilities("acp")
        self.assertTrue(caps.questions and caps.rate_limit_retry and caps.fault_retry
                        and caps.steering and caps.native_fork and caps.system_instructions and caps.read_only and caps.collab)
        self.assertFalse(caps.bridge_tools or caps.compaction, "lit by an offer only where ACP says it")
        check_proofs(self, ["acp"], proofs=ACP_PROOFS, cells=Cells({}))
        check_gates(self, ["acp"], cells=Cells({}))

    def test_a_real_turn_hands_the_agent_its_rules_at_the_system_level_once_offered(self):
        check_handed(self, ["acp"])


class CapabilityProofTest(unittest.TestCase):
    def test_every_field_says_how_it_is_proved_and_gated(self):
        self.assertEqual(sorted(PROOFS), sorted(FIELDS), "a HarnessCapabilities field without its row in PROOFS")
        ways = [set(GATES), set(GATED_ELSEWHERE), set(NO_GATE)]
        self.assertEqual(sorted(set().union(*ways)), sorted(FIELDS), "a field without its gate (GATES, GATED_ELSEWHERE "
                         "or NO_GATE)")
        self.assertEqual(sum(len(way) for way in ways), len(FIELDS), "a field in two of GATES, GATED_ELSEWHERE, NO_GATE")
        self.assertTrue(all(why.strip() for why in NO_GATE.values()))

    def test_a_declared_capability_names_the_tests_that_prove_it(self):
        check_proofs(self, CORE)
        for dotted in GATED_ELSEWHERE.values():
            with self.subTest(dotted):
                self.assertTrue(test_names(dotted), dotted)

    def test_an_undeclared_capability_is_not_offered_and_a_declared_one_is(self):
        check_gates(self, CORE)

    def test_a_real_turn_hands_its_backend_only_what_it_declared(self):
        check_handed(self, CORE)


if __name__ == "__main__":
    unittest.main()
