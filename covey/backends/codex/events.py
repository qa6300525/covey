"""Codex App Server items as public Harness events.

Subagent lifecycle tracking uses a commutative Fact Ledger per child thread paired with a
deterministic projection (`project_ledger`). Events from the parent thread channel
(`collabAgentToolCall`, `subAgentActivity`) and the child thread channel (`turn/started`,
`item/*`, `turn/completed`) are merged idempotently without positional guessing; any arrival
order of the same event set yields the same final projection while strictly preserving the
single-candidate anti-cross-binding rule.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import time

from covey.backends.codex.usage import CodexTurnUsage
from covey.core.protocol import STEP_ENDED
from covey.core.steps import Steps
from covey.core.text import command_purpose
from covey.core.usage import SubtaskReporter

_LOG = logging.getLogger(__name__)

# The items published as steps, by type, and each one's step name.
STEP_NAMES = {"commandExecution": "bash", "fileChange": "edit", "webSearch": "websearch", "mcpToolCall": "调用工具",
              "dynamicToolCall": "调用工具", "plan": "更新计划"}
# The Bridge's own workspace tools (server bridge_workspace), named for what they do, their path as the detail.
WORKSPACE_TOOLS = {"workspace_read_file": "读取文件", "workspace_list_directory": "浏览目录"}
TURN_FILE_TOOLS = {"turn_read_file": "读取文件", "turn_list_dir": "浏览目录", "turn_write_checkpoint": "更新检查点"}
REMOTE_EXEC_TOOLS = {
    "win_info": "远端环境",
    "win_list": "远端目录",
    "win_read": "远端读文件",
    "win_grep": "远端搜索",
    "win_write": "远端写文件",
    "win_edit": "远端改文件",
    "win_exec": "远端执行",
    "win_pull_file": "远端拉回文件",
}
FAILED = {"failed", "declined", "errored", "interrupted", "cancelled"}

_TERMINAL_AGENT_STATES = frozenset({"completed", "errored", "interrupted", "shutdown"})
_LIVE_AGENT_STATES = frozenset({"pendingInit", "running"})

_PENDING_BUFFER_MAX = 64
_PENDING_RESUMES_MAX = 32
_PENDING_RESUME_TIMEOUT_SECONDS = 300.0

# Tool causal roles verified against openai/codex multi_agents/*.rs & multi_agents_v2/*.rs:
# - trigger: starts/steers a child turn immediately after item/started (before item/completed)
# - gated_reopen: reloads a thread (resumeAgent); requires item/completed confirmation before advancing epoch
# - conditional: sendMessage (V2 QueueOnly vs V3 WakeWorker); only reopens when explicitly active or child turn runs
# - observer: wait/waitAgent; read-only snapshot, never opens a new epoch or resurrects terminal state
# - close: closeAgent; explicit shutdown, never resurrects from pre-close running snapshot
_TOOL_ROLES = {
    "spawnAgent": "trigger",
    "sendInput": "trigger",
    "followupTask": "trigger",
    "resumeAgent": "gated_reopen",
    "sendMessage": "conditional",
    "wait": "observer",
    "waitAgent": "observer",
    "closeAgent": "close",
    "interruptAgent": "close",
    "listAgents": "observer",
}
_REOPEN_TOOLS = frozenset({"resumeAgent", "sendInput", "followupTask", "sendMessage"})
_CHILD_TURN_STATUS_MAP = {
    "completed": "completed",
    "failed": "errored",
    "errored": "errored",
    "interrupted": "interrupted",
    "cancelled": "interrupted",
    "inProgress": "running",
    "running": "running",
}


def _normalize_child_status(raw: str | None) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    if val in _TERMINAL_AGENT_STATES or val in _LIVE_AGENT_STATES:
        return val
    return _CHILD_TURN_STATUS_MAP.get(val, "")


def apply_agent_event(agents, item, now=None, *, method=None):
    """Pure single-item helper kept for direct callers and unit tests."""
    now = time.time() if now is None else now
    ids = item.get("receiverThreadIds") or []
    states = item.get("agentsStates") or {}
    tool = str(item.get("tool") or "").strip()
    item_status = str(item.get("status") or "").strip()
    is_started = method == "item/started" or item_status == "inProgress"
    is_failed = item_status in FAILED
    if item.get("type") == "subAgentActivity":
        ids = [item["agentThreadId"]]
        status = {"started": "running", "interrupted": "interrupted", "completed": "completed"}.get(item.get("kind"))
        states = {ids[0]: {"status": status}} if status else {}
    for sid in dict.fromkeys([*ids, *states]):
        existed = sid in agents
        agent = agents.setdefault(
            sid,
            {"name": item.get("agentPath") or f"子任务 {len(agents) + 1}", "started_at": now, "status": "pendingInit"},
        )
        if item.get("agentPath"):
            agent["name"] = item["agentPath"]
        if tool == "spawnAgent" and item.get("prompt"):
            agent["description"] = " ".join(item["prompt"].split())[:180]
        state = states.get(sid) or {}
        if state.get("message"):
            agent["summary"] = state["message"][:1000]
        cur_status = agent.get("status")
        cur_terminal = cur_status in _TERMINAL_AGENT_STATES
        if tool == "closeAgent":
            if is_started or is_failed:
                continue
            agent["status"] = "shutdown"
            agent["explicit_close"] = True
            agent.setdefault("ended_at", now)
            continue
        incoming_status = _normalize_child_status(state.get("status"))
        if not incoming_status:
            continue
        if tool in {"wait", "waitAgent"}:
            if cur_terminal and incoming_status in _LIVE_AGENT_STATES:
                continue
            if incoming_status in _TERMINAL_AGENT_STATES and not cur_terminal:
                agent["status"] = incoming_status
                agent.setdefault("ended_at", now)
            elif not existed:
                agent["status"] = incoming_status
            continue
        if tool in _REOPEN_TOOLS:
            if is_started or is_failed:
                continue
            if cur_terminal and incoming_status in _LIVE_AGENT_STATES:
                agent["run_epoch"] = int(agent.get("run_epoch") or 0) + 1
                agent["resumed"] = True
                agent["status"] = incoming_status
                agent.pop("ended_at", None)
                agent["started_at"] = max(now, float(agent.get("started_at") or 0) + 0.000001)
                continue
        if cur_terminal and incoming_status in _LIVE_AGENT_STATES:
            continue
        agent["status"] = incoming_status
        if incoming_status in _TERMINAL_AGENT_STATES:
            agent.setdefault("ended_at", now)
        elif incoming_status == "running" and agent.pop("ended_at", None) is not None:
            agent["started_at"] = max(now, float(agent.get("started_at") or 0) + 0.000001)
    return agents


@dataclass
class ChildTurnFact:
    """Monotonic semilattice fact for one native child turn (keyed by turn_id)."""
    turn_id: str
    phase: str = "running"  # "running" < {"completed", "errored", "interrupted"}
    started_at: float = 0.0
    ended_at: float = 0.0
    explicit_call_id: str = ""
    order: int = 0
    seen_non_terminal: int = 0

    def merge(self, phase: str, at: float, explicit_call_id: str = "") -> None:
        if explicit_call_id and not self.explicit_call_id:
            self.explicit_call_id = explicit_call_id
        if phase in _TERMINAL_AGENT_STATES:
            if self.phase not in _TERMINAL_AGENT_STATES:
                self.phase = phase
                self.ended_at = at
            elif not self.ended_at:
                self.ended_at = at
        else:
            if not self.started_at:
                self.started_at = at
            else:
                self.started_at = min(self.started_at, at)


@dataclass
class ParentCallFact:
    """Monotonic semilattice fact for one parent collabAgentToolCall (keyed by call_id)."""
    call_id: str
    tool: str
    role: str
    phase: str = "waiting"  # "waiting" < {"confirmed", "failed", "interrupted"}
    child_status: str = ""
    explicit_turn_id: str = ""
    started_at: float = 0.0
    completed_at: float = 0.0
    timeout_at: float = 0.0
    seen_started: bool = False
    order: int = 0
    assigned_epoch: int | None = None


@dataclass
class _Projection:
    status: str
    run_epoch: int
    active_turn_id: str | None
    turn_id: str | None
    started_at: float
    ended_at: float
    resumed: bool = False
    resume_id: str | None = None
    explicit_close: bool = False
    call_id: str | None = None
    fold_call_id: str | None = None
    fold_turn_id: str | None = None
    fold_anon: bool = False
    fold_close: bool = False


@dataclass
class SubagentLedger:
    """Per-child commutative Fact Ledger for one parent turn."""
    sid: str
    name: str
    created: bool = False
    base_epoch: int = 0
    base_status: str = ""
    base_active_turn: str | None = None
    base_started_at: float = 0.0
    base_ended_at: float = 0.0
    description: str = ""
    summary: str = ""
    parent_id: str = ""
    parent_calls: dict[str, ParentCallFact] = field(default_factory=dict)
    child_turns: dict[str, ChildTurnFact] = field(default_factory=dict)
    anon_terminals: list[tuple[str, float]] = field(default_factory=list)
    interacted_in_progress: set[str] = field(default_factory=set)
    has_interacted: bool = False
    has_started_activity: bool = False
    explicit_close_status: str = ""
    explicit_close_at: float = 0.0
    saw_gated_reopen: bool = False
    ambiguous: bool = False
    parent_ended: bool = False
    closed_turn_ids: set[str] = field(default_factory=set)
    settled_call_ids: set[str] = field(default_factory=set)
    rejected_call_ids: set[str] = field(default_factory=set)
    all_turn_ids: dict[str, None] = field(default_factory=dict)
    emitted_turn_events: set[tuple[str, str]] = field(default_factory=set)
    seq: int = 0
    last_emitted: tuple | None = None
    last_emitted_epoch: int = -1
    last_emitted_status: str = ""
    last_emitted_summary: str = ""

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    def active_calls(self) -> list[ParentCallFact]:
        out: list[ParentCallFact] = []
        for call in self.parent_calls.values():
            if call.phase in {"failed", "interrupted"}:
                continue
            if call.role in {"observer", "close"}:
                continue
            if (
                call.role == "conditional"
                and call.phase == "confirmed"
                and call.child_status not in _LIVE_AGENT_STATES
                and not self.child_turns
            ):
                continue
            out.append(call)
        return out

    def waiting_calls(self) -> dict[str, ParentCallFact]:
        return {
            cid: call for cid, call in self.parent_calls.items()
            if call.phase == "waiting" and call.role in {"trigger", "gated_reopen", "conditional"}
        }


def _match_wave(ledger: SubagentLedger) -> tuple[
    list[tuple[ParentCallFact, ChildTurnFact]],
    list[ParentCallFact],
    list[ChildTurnFact],
    ChildTurnFact | None,
]:
    """Pure bipartite matcher enforcing explicit-key first, then strict single-candidate binding.

    Returns ``(pairs, unbound_calls, unbound_turns, base_bound_turn)``.
    """
    calls = ledger.active_calls()
    turns = list(ledger.child_turns.values())

    # 0. Check if a child turn belongs to the already-active baseline run.
    base_bound: ChildTurnFact | None = None
    if ledger.created and ledger.base_status in _LIVE_AGENT_STATES:
        if ledger.base_active_turn:
            for t in turns:
                if t.turn_id == ledger.base_active_turn:
                    base_bound = t
                    break
        elif not calls and not ledger.ambiguous and len(turns) == 1:
            base_bound = turns[0]

    remaining_turns = [t for t in turns if t is not base_bound]
    remaining_calls = list(calls)
    pairs: list[tuple[ParentCallFact, ChildTurnFact]] = []

    # 1. Explicit key matching (call_id <-> turn_id).
    matched_call_ids: set[str] = set()
    matched_turn_ids: set[str] = set()
    for call in remaining_calls:
        for turn in remaining_turns:
            if turn.turn_id in matched_turn_ids:
                continue
            if (turn.explicit_call_id and turn.explicit_call_id == call.call_id) or (
                call.explicit_turn_id and call.explicit_turn_id == turn.turn_id
            ):
                pairs.append((call, turn))
                matched_call_ids.add(call.call_id)
                matched_turn_ids.add(turn.turn_id)
                break

    u_calls = [c for c in remaining_calls if c.call_id not in matched_call_ids]
    u_turns = [t for t in remaining_turns if t.turn_id not in matched_turn_ids]

    # Count open baseline slot if baseline is active without a bound turn_id.
    base_open_slot = 1 if (ledger.created and ledger.base_status in _LIVE_AGENT_STATES and not ledger.base_active_turn and base_bound is None) else 0
    total_candidates = len(u_calls) + base_open_slot

    # 2. Strict single-candidate binding (anti-cross-binding invariant).
    if not ledger.ambiguous and total_candidates == 1 and len(u_calls) == 1 and len(u_turns) == 1:
        sole_call = u_calls[0]
        sole_turn = u_turns[0]
        # Do not cross-bind an anonymous child turn onto an unconfirmed resumeAgent while V2 interacted is present.
        interacted_present = ledger.has_interacted or bool(ledger.interacted_in_progress)
        if not (sole_call.role == "gated_reopen" and sole_call.phase == "waiting" and interacted_present):
            pairs.append((sole_call, sole_turn))
            u_calls = []
            u_turns = []

    return pairs, u_calls, u_turns, base_bound


def project_ledger(ledger: SubagentLedger) -> _Projection | None:
    """Deterministic pure projection from the current Fact Ledger to the public subagent state."""
    pairs, u_calls, u_turns, base_bound = _match_wave(ledger)
    now = time.time()

    # Priority 1: Explicit close (closeAgent completed or V2 subAgentActivity interrupted).
    if ledger.explicit_close_status:
        # Only override when no newer confirmed call is open in the same wave.
        if not any(c.phase == "confirmed" for c in u_calls) and not any(c.phase == "confirmed" for c, _ in pairs):
            started = ledger.base_started_at or ledger.explicit_close_at or now
            return _Projection(
                status=ledger.explicit_close_status,
                run_epoch=ledger.base_epoch,
                active_turn_id=None,
                turn_id=None,
                started_at=started,
                ended_at=ledger.explicit_close_at or now,
                explicit_close=True,
                fold_close=True,
            )

    # Priority 2: Paired (call, child_turn) where call is confirmed OR is an immediate trigger tool (spawn/sendInput/followupTask).
    active_pairs = [
        (c, t) for c, t in pairs
        if c.phase == "confirmed" or c.role == "trigger"
    ]
    if active_pairs:
        active_pairs.sort(key=lambda pair: (pair[0].order, pair[1].order))
        call, turn = active_pairs[-1]
        is_reopen = (
            (ledger.created and ledger.base_status in _TERMINAL_AGENT_STATES)
            or (not ledger.created and call.tool in _REOPEN_TOOLS)
        )
        if call.assigned_epoch is not None:
            epoch = call.assigned_epoch
        elif ledger.created and ledger.base_status in _TERMINAL_AGENT_STATES:
            if ledger.last_emitted_status in _TERMINAL_AGENT_STATES and ledger.last_emitted_epoch > ledger.base_epoch:
                epoch = max(ledger.base_epoch + 1, ledger.last_emitted_epoch + 1)
            else:
                epoch = ledger.base_epoch + 1
        else:
            epoch = ledger.base_epoch
        started = max(
            turn.started_at or call.started_at or call.completed_at or now,
            (ledger.base_started_at + 0.000001) if is_reopen else 0.0,
        )
        if turn.phase in _TERMINAL_AGENT_STATES:
            status = turn.phase
            ended = turn.ended_at or call.completed_at or now
            active_tid = None
        else:
            status = "interrupted" if ledger.parent_ended else "running"
            ended = (now if ledger.parent_ended else 0.0)
            active_tid = None if ledger.parent_ended else turn.turn_id
        # Fold when both sides are finalized (or parent turn ended) and no other active calls remain.
        can_fold = (
            status in _TERMINAL_AGENT_STATES
            and (call.phase == "confirmed" or ledger.parent_ended)
            and not u_calls
            and not ledger.ambiguous
        )
        return _Projection(
            status=status,
            run_epoch=epoch,
            active_turn_id=active_tid,
            turn_id=turn.turn_id,
            started_at=started,
            ended_at=ended,
            resumed=is_reopen,
            resume_id=call.call_id if is_reopen else None,
            call_id=call.call_id,
            fold_call_id=call.call_id if can_fold else None,
            fold_turn_id=turn.turn_id if can_fold else None,
        )

    # Priority 3: Confirmed parent call with no bound child turn yet.
    confirmed_calls = [c for c in u_calls if c.phase == "confirmed"]
    if confirmed_calls:
        confirmed_calls.sort(key=lambda c: c.order)
        call = confirmed_calls[-1]
        is_reopen = (
            (ledger.created and ledger.base_status in _TERMINAL_AGENT_STATES)
            or (not ledger.created and call.tool in _REOPEN_TOOLS)
        )
        if call.assigned_epoch is not None:
            epoch = call.assigned_epoch
        elif ledger.created and ledger.base_status in _TERMINAL_AGENT_STATES:
            if ledger.last_emitted_status in _TERMINAL_AGENT_STATES and ledger.last_emitted_epoch > ledger.base_epoch:
                epoch = max(ledger.base_epoch + 1, ledger.last_emitted_epoch + 1)
            else:
                epoch = ledger.base_epoch + 1
        else:
            epoch = ledger.base_epoch
        started = max(
            call.completed_at or call.started_at or now,
            (ledger.base_started_at + 0.000001) if is_reopen else 0.0,
        )
        # Allow an anonymous terminal only when there is no ambiguity and no competing waiting call.
        if (
            ledger.anon_terminals
            and not ledger.ambiguous
            and len(u_calls) == 1
            and not u_turns
        ):
            term_status, term_at = ledger.anon_terminals[-1]
            return _Projection(
                status=term_status,
                run_epoch=epoch,
                active_turn_id=None,
                turn_id=None,
                started_at=started,
                ended_at=term_at,
                resumed=is_reopen,
                resume_id=call.call_id if is_reopen else None,
                call_id=call.call_id,
                fold_call_id=call.call_id,
                fold_anon=True,
            )
        # Initial spawnAgent/activity may report a terminal status directly (rare) or running/pendingInit.
        eff_status = call.child_status or "running"
        if eff_status not in _TERMINAL_AGENT_STATES and eff_status not in _LIVE_AGENT_STATES:
            eff_status = "running"
        ended = (call.completed_at or now) if eff_status in _TERMINAL_AGENT_STATES else 0.0
        # For spawnAgent, fold immediately into baseline so subsequent child turns bind cleanly to baseline.
        can_fold_spawn = (call.tool == "spawnAgent" and len(u_calls) == 1 and not ledger.ambiguous)
        return _Projection(
            status=eff_status,
            run_epoch=epoch,
            active_turn_id=None,
            turn_id=None,
            started_at=started,
            ended_at=ended,
            resumed=is_reopen,
            resume_id=call.call_id if is_reopen else None,
            call_id=call.call_id,
            fold_call_id=call.call_id if can_fold_spawn else None,
        )

    # Priority 4a: Child turn updating an already-active baseline run.
    if base_bound is not None:
        if base_bound.phase in _TERMINAL_AGENT_STATES:
            return _Projection(
                status=base_bound.phase,
                run_epoch=ledger.base_epoch,
                active_turn_id=None,
                turn_id=base_bound.turn_id,
                started_at=ledger.base_started_at or base_bound.started_at or now,
                ended_at=base_bound.ended_at or now,
                fold_turn_id=base_bound.turn_id,
            )
        return _Projection(
            status="interrupted" if ledger.parent_ended else "running",
            run_epoch=ledger.base_epoch,
            active_turn_id=None if ledger.parent_ended else base_bound.turn_id,
            turn_id=base_bound.turn_id,
            started_at=ledger.base_started_at or base_bound.started_at or now,
            ended_at=now if ledger.parent_ended else 0.0,
            fold_turn_id=base_bound.turn_id if ledger.parent_ended else None,
        )

    # Priority 4b: No active ParentCall competing (u_calls empty and not ambiguous), with fresh ChildTurn(s)
    # triggered by V2 subAgentActivity(interacted) or truncated before parent hint arrived at parent_ended.
    if not u_calls and not ledger.ambiguous and u_turns:
        allow_live_interacted = (
            ledger.has_interacted
            and not ledger.interacted_in_progress
            and not ledger.saw_gated_reopen
        )
        if allow_live_interacted or ledger.parent_ended:
            u_turns.sort(key=lambda t: t.order)
            turn = u_turns[-1]
            is_reopen = ledger.created and ledger.base_status in _TERMINAL_AGENT_STATES
            epoch = (ledger.base_epoch + 1) if is_reopen else ledger.base_epoch
            started = max(
                turn.started_at or turn.ended_at or now,
                (ledger.base_started_at + 0.000001) if is_reopen else 0.0,
            )
            if turn.phase in _TERMINAL_AGENT_STATES:
                status = turn.phase
                ended = turn.ended_at or now
                active_tid = None
            else:
                status = "interrupted" if ledger.parent_ended else "running"
                ended = now if ledger.parent_ended else 0.0
                active_tid = None if ledger.parent_ended else turn.turn_id
            can_fold = status in _TERMINAL_AGENT_STATES
            return _Projection(
                status=status,
                run_epoch=epoch,
                active_turn_id=active_tid,
                turn_id=turn.turn_id,
                started_at=started,
                ended_at=ended,
                resumed=is_reopen,
                resume_id=None,  # Never stamp interacted id as resume_id.
                fold_turn_id=turn.turn_id if can_fold else None,
            )

    # Priority 5: Baseline active run settled by an unambiguous anonymous terminal, or keep baseline unchanged.
    if (
        ledger.created
        and ledger.base_status in _LIVE_AGENT_STATES
        and not ledger.base_active_turn
        and not u_calls
        and not ledger.ambiguous
        and ledger.anon_terminals
    ):
        term_status, term_at = ledger.anon_terminals[-1]
        return _Projection(
            status=term_status,
            run_epoch=ledger.base_epoch,
            active_turn_id=None,
            turn_id=None,
            started_at=ledger.base_started_at or term_at,
            ended_at=term_at,
            fold_anon=True,
        )

    if ledger.created:
        return _Projection(
            status=ledger.base_status,
            run_epoch=ledger.base_epoch,
            active_turn_id=ledger.base_active_turn,
            turn_id=ledger.base_active_turn,
            started_at=ledger.base_started_at,
            ended_at=ledger.base_ended_at,
        )
    return None


class CodexEventAdapter:
    def __init__(self, emit, main_thread=""):
        self.emit = emit
        # The turn's own thread is no subtask: a subtask that messages it (sendInput to /root) names it among the
        # receivers. Otherwise /root is listed under each subtask until the two hold each other.
        self.main_thread = main_thread
        self.steps = Steps(emit)
        self.agent_states = {}  # subtask thread -> projected public agent_state
        self._ledgers: dict[str, SubagentLedger] = {}
        self.child_turn_ids = {}  # Compatibility view: sid -> {turn_id: None}
        self.active_child_turns = {}  # Compatibility view: sid -> active turn_id
        self.child_usage = {}  # child thread -> CodexTurnUsage over its native cumulative counters
        self.reporter = SubtaskReporter(emit)
        self._agent_counter = 0

    @property
    def pending_resumes(self) -> dict[str, dict[str, dict]]:
        """Read-only view of currently waiting reopen/trigger requests per child thread."""
        out: dict[str, dict[str, dict]] = {}
        for sid, ledger in self._ledgers.items():
            waiting = ledger.waiting_calls()
            if not waiting:
                continue
            pairs, _u_calls, _u_turns, _base = _match_wave(ledger)
            pair_map = {c.call_id: t for c, t in pairs}
            buckets: dict[str, dict] = {}
            for cid, call in waiting.items():
                bound_turn = pair_map.get(cid)
                buckets[cid] = {
                    "call_id": cid,
                    "tool": call.tool,
                    "turn_id": bound_turn.turn_id if bound_turn else call.explicit_turn_id,
                    "events": [bound_turn.turn_id] if bound_turn else [],
                    "started_at": call.started_at,
                }
            out[sid] = buckets
        return out

    @property
    def unclaimed_child_turns(self) -> dict[str, dict[str, dict]]:
        """Read-only view of child turns parked without an unambiguous owner."""
        out: dict[str, dict[str, dict]] = {}
        for sid, ledger in self._ledgers.items():
            _pairs, _u_calls, u_turns, _base = _match_wave(ledger)
            if not u_turns:
                continue
            out[sid] = {
                t.turn_id: {"turn_id": t.turn_id, "phase": t.phase, "started_at": t.started_at, "ended_at": t.ended_at}
                for t in u_turns
            }
        return out

    def _ledger_for(self, sid: str, agent_path: str = "") -> SubagentLedger:
        ledger = self._ledgers.get(sid)
        if ledger is None:
            self._agent_counter += 1
            ledger = SubagentLedger(sid=sid, name=agent_path or f"子任务 {self._agent_counter}")
            self._ledgers[sid] = ledger
        elif agent_path:
            ledger.name = agent_path
        return ledger

    def _sync_and_emit(self, ledger: SubagentLedger, now: float) -> bool:
        proj = project_ledger(ledger)
        if proj is None:
            return False
        sid = ledger.sid
        state: dict = {
            "name": ledger.name,
            "started_at": proj.started_at or ledger.base_started_at or now,
            "status": proj.status,
            "run_epoch": proj.run_epoch,
        }
        if ledger.description:
            state["description"] = ledger.description
        if ledger.summary:
            state["summary"] = ledger.summary
        if ledger.parent_id:
            state["parent_id"] = ledger.parent_id
        if proj.status in _TERMINAL_AGENT_STATES:
            state["ended_at"] = proj.ended_at or now
        if proj.turn_id:
            state["turn_id"] = proj.turn_id
        if ledger.all_turn_ids:
            state["turn_ids"] = list(ledger.all_turn_ids)
        if proj.resumed and (
            ledger.last_emitted_epoch < 0
            or proj.run_epoch > ledger.last_emitted_epoch
        ):
            state["resumed"] = True
        if proj.resume_id:
            state["resume_id"] = proj.resume_id
        if proj.explicit_close:
            state["explicit_close"] = True

        # Do not re-emit an already-emitted identical terminal state (e.g. sibling on parent_ended).
        if (
            proj.status in _TERMINAL_AGENT_STATES
            and ledger.last_emitted_status == proj.status
            and ledger.last_emitted_epoch == proj.run_epoch
            and ledger.last_emitted_summary == ledger.summary
        ):
            if proj.call_id and proj.call_id in ledger.parent_calls:
                ledger.parent_calls[proj.call_id].assigned_epoch = proj.run_epoch
            self._fold_if_needed(ledger, proj)
            return True

        sig = (
            proj.status,
            proj.run_epoch,
            proj.active_turn_id,
            proj.turn_id,
            ledger.name,
            ledger.description,
            ledger.summary,
            tuple(ledger.all_turn_ids),
            proj.explicit_close,
        )
        if sig == ledger.last_emitted:
            self._fold_if_needed(ledger, proj)
            return True

        # Keep clean public snapshot in agent_states (without transient control flags).
        # Publish subtask_usage before the first agent_state of a newly spawned child so the card
        # already knows the backend reports subtask usage when rendering the child.
        public = {k: v for k, v in state.items() if k not in {"resumed", "resume_id", "explicit_close"}}
        prev_public = self.agent_states.get(sid)
        self.agent_states[sid] = public
        if prev_public is None:
            self.publish_subtasks(now)

        res = self.emit("agent_state", {"id": sid, **state})
        if res is False:
            if prev_public is None:
                self.agent_states.pop(sid, None)
            else:
                self.agent_states[sid] = prev_public
            return False
        if proj.active_turn_id:
            self.active_child_turns[sid] = proj.active_turn_id
        else:
            self.active_child_turns.pop(sid, None)
        if ledger.all_turn_ids:
            self.child_turn_ids[sid] = dict(ledger.all_turn_ids)
        ledger.last_emitted = sig
        ledger.last_emitted_epoch = proj.run_epoch
        ledger.last_emitted_status = proj.status
        ledger.last_emitted_summary = ledger.summary
        if proj.call_id and proj.call_id in ledger.parent_calls:
            ledger.parent_calls[proj.call_id].assigned_epoch = proj.run_epoch

        # Update baseline on live progress or fold on wave completion.
        if not ledger.created:
            ledger.created = True
            ledger.base_epoch = proj.run_epoch
            ledger.base_status = proj.status
            ledger.base_active_turn = proj.active_turn_id
            ledger.base_started_at = state["started_at"]
            ledger.base_ended_at = state.get("ended_at", 0.0)
        elif proj.turn_id and proj.status in _LIVE_AGENT_STATES and not ledger.active_calls():
            ledger.base_active_turn = proj.active_turn_id
            ledger.base_status = proj.status
            ledger.base_epoch = proj.run_epoch
            ledger.base_started_at = state["started_at"]
            ledger.base_ended_at = 0.0
        self._fold_if_needed(ledger, proj)
        return True

    def _fold_if_needed(self, ledger: SubagentLedger, proj: _Projection) -> None:
        folded = False
        if proj.fold_close:
            ledger.explicit_close_status = ""
            ledger.explicit_close_at = 0.0
            folded = True
        if proj.fold_call_id:
            ledger.parent_calls.pop(proj.fold_call_id, None)
            ledger.settled_call_ids.add(proj.fold_call_id)
            folded = True
        if proj.fold_turn_id:
            ledger.child_turns.pop(proj.fold_turn_id, None)
            ledger.closed_turn_ids.add(proj.fold_turn_id)
            folded = True
        if proj.fold_anon:
            ledger.anon_terminals.clear()
            folded = True
        if folded:
            ledger.created = True
            ledger.base_epoch = proj.run_epoch
            ledger.base_status = proj.status
            ledger.base_active_turn = proj.active_turn_id
            ledger.base_started_at = proj.started_at or ledger.base_started_at
            ledger.base_ended_at = proj.ended_at if proj.status in _TERMINAL_AGENT_STATES else 0.0
            if proj.status in _TERMINAL_AGENT_STATES:
                ledger.has_interacted = False
                ledger.saw_gated_reopen = False
                if not ledger.waiting_calls() and not ledger.child_turns:
                    ledger.ambiguous = False

    def expire_stale_pending_resumes(self, now: float | None = None) -> int:
        """Expire waiting reopen calls past _PENDING_RESUME_TIMEOUT_SECONDS."""
        now_ts = time.time() if now is None else float(now)
        expired = 0
        for sid, ledger in list(self._ledgers.items()):
            for cid, call in list(ledger.parent_calls.items()):
                if call.phase == "waiting" and call.timeout_at > 0 and now_ts >= call.timeout_at:
                    call.phase = "failed"
                    ledger.parent_calls.pop(cid, None)
                    ledger.settled_call_ids.add(cid)
                    ledger.ambiguous = True
                    expired += 1
                    _LOG.warning(
                        "expired stale codex subagent request sid=%s call_id=%s tool=%s",
                        sid, cid, call.tool,
                    )
        return expired

    def clear_pending_resumes(self, reason: str = "turn_ended") -> int:
        """Finalize ledger boundary when the parent turn ends or is stopped, then clear waiting tables."""
        now = time.time()
        removed = 0
        for sid, ledger in list(self._ledgers.items()):
            ledger.parent_ended = True
            # First run final projection so already-received terminal child turns (e.g. sendInput child failure
            # before parent receipt, or V2 interacted failure after sibling resumeAgent failed) are preserved.
            self._sync_and_emit(ledger, now)
            for cid, call in list(ledger.parent_calls.items()):
                if call.phase == "waiting":
                    removed += 1
                    ledger.settled_call_ids.add(cid)
                    _LOG.info(
                        "clearing waiting codex %s sid=%s resume_id=%s reason=%s",
                        call.tool, sid, cid, reason,
                    )
                    ledger.parent_calls.pop(cid, None)
            for tid, turn in list(ledger.child_turns.items()):
                ledger.closed_turn_ids.add(tid)
                _LOG.info(
                    "clearing unclaimed codex child turn sid=%s turn_id=%s reason=%s phase=%s",
                    sid, tid, reason, turn.phase,
                )
                ledger.child_turns.pop(tid, None)
            ledger.interacted_in_progress.clear()
            ledger.has_interacted = False
            ledger.saw_gated_reopen = False
            ledger.ambiguous = False
        return removed

    def item(self, method, item, received_at=None, child_id=None):
        kind, key = item.get("type"), item.get("id")
        if kind not in STEP_NAMES or not key:
            return
        now = received_at or time.time()
        old = self.steps.get(key) or {}
        done = method == "item/completed"
        failed = (
            item.get("status") in FAILED
            or bool(item.get("error"))
            or item.get("success") is False
            or item.get("exitCode") not in (None, 0)
        )
        if old.get("status") in STEP_ENDED and not done:
            return  # Before reading the rest: a late start of an ended item is dropped whatever it holds.
        name, detail = STEP_NAMES[kind], item.get("command") or item.get("query") or item.get("tool") or ""
        if kind == "mcpToolCall" and item.get("server") == "bridge_workspace":
            name = WORKSPACE_TOOLS.get(item.get("tool"), name)
            args = item.get("arguments")
            if item.get("tool") in WORKSPACE_TOOLS and isinstance(args, dict) and isinstance(args.get("path"), str):
                detail = args["path"]
        elif kind == "mcpToolCall" and item.get("server") == "bridge_turn_files":
            name = TURN_FILE_TOOLS.get(item.get("tool"), name)
            args = item.get("arguments")
            if isinstance(args, dict) and isinstance(args.get("path"), str):
                detail = args["path"]
        elif kind == "mcpToolCall" and item.get("server") == "win_exec":
            tool_name = item.get("tool")
            name = REMOTE_EXEC_TOOLS.get(tool_name, name)
            args = item.get("arguments")
            if isinstance(args, dict):
                detail = str(args.get("command") or args.get("path") or args.get("query") or detail)[:160]
        if kind == "fileChange":
            detail = ", ".join(str(c.get("path", "")) for c in (item.get("changes") or []))
        if kind == "webSearch":
            detail = (item.get("action") or {}).get("query") or detail
        if kind == "commandExecution" and isinstance(detail, str):
            # A command has no field for what it is for: the bridge rules ask Codex for a comment at its start
            # (app/prompts.py LANGUAGE_RULE), which leads the detail as Claude Code's description does ("<purpose> · <command>").
            purpose = command_purpose(detail)
            detail = f"{purpose} · {detail}" if purpose else detail
        duration = item.get("durationMs")
        start = old.get("started_at", now - duration / 1000 if done and isinstance(duration, (int, float)) else now)
        self.steps.put({
            "id": key,
            "name": name,
            "detail": detail or old.get("detail", ""),
            "status": ("failed" if failed else "done") if done else "running",
            "started_at": start,
            "ended_at": now if done else None,
            "exit_code": item.get("exitCode"),
            "child_id": child_id,
        })

    def _extract_explicit_turn_id(self, item: dict, sid: str) -> str:
        states = item.get("agentsStates") or {}
        st = states.get(sid) if isinstance(states, dict) else None
        if isinstance(st, dict):
            tid = str(st.get("turnId") or st.get("turn_id") or st.get("childTurnId") or "").strip()
            if tid:
                return tid
        if sid == item.get("agentThreadId"):
            tid = str(item.get("agentTurnId") or "").strip()
            if tid:
                return tid
        return str(item.get("childTurnId") or "").strip()

    def _ingest_subagent_activity(self, item: dict, now: float, parent_id: str | None, method: str | None) -> None:
        sid = str(item.get("agentThreadId") or "").strip()
        if not sid or sid == self.main_thread:
            return
        kind = str(item.get("kind") or "").strip()
        act_id = str(item.get("id") or "").strip() or f"_act_{kind}"
        agent_path = str(item.get("agentPath") or "").strip()
        ledger = self._ledger_for(sid, agent_path)
        if parent_id and sid != parent_id and not ledger.parent_id:
            ledger.parent_id = parent_id
        explicit_tid = self._extract_explicit_turn_id(item, sid)
        if explicit_tid:
            ledger.all_turn_ids[explicit_tid] = None
        is_started = method == "item/started" or item.get("status") == "inProgress"
        is_failed = item.get("status") in FAILED

        if kind == "interacted":
            if is_started:
                ledger.interacted_in_progress.add(act_id)
                ledger.has_interacted = True
                return
            ledger.interacted_in_progress.discard(act_id)
            if not is_failed:
                ledger.has_interacted = True
            self._sync_and_emit(ledger, now)
            return

        if kind == "started":
            ledger.has_started_activity = True
            if is_failed:
                return
            call = ledger.parent_calls.get(act_id)
            if call is None and act_id not in ledger.settled_call_ids:
                call = ParentCallFact(
                    call_id=act_id,
                    tool="spawnAgent",
                    role="trigger",
                    phase="confirmed",
                    child_status="running",
                    explicit_turn_id=explicit_tid,
                    started_at=now,
                    completed_at=now,
                    seen_started=True,
                    order=ledger.next_seq(),
                )
                ledger.parent_calls[act_id] = call
            self._sync_and_emit(ledger, now)
            return

        if kind == "interrupted":
            if is_started or is_failed:
                return
            ledger.explicit_close_status = "interrupted"
            ledger.explicit_close_at = now
            self._sync_and_emit(ledger, now)
            return

        if kind == "completed":
            if is_started or is_failed:
                return
            ledger.anon_terminals.append(("completed", now))
            self._sync_and_emit(ledger, now)

    def agents(self, item, received_at=None, parent_id=None, *, method=None):
        now = time.time() if received_at is None else float(received_at)
        self.expire_stale_pending_resumes(now)

        if item.get("type") == "subAgentActivity":
            self._ingest_subagent_activity(item, now, parent_id, method)
            self.publish_subtasks(now)
            return

        ids = list(item.get("receiverThreadIds") or [])
        states = item.get("agentsStates") if isinstance(item.get("agentsStates"), dict) else {}
        touched = list(dict.fromkeys([*ids, *states.keys()]))
        if item.get("agentThreadId"):
            touched.append(item["agentThreadId"])
            touched = list(dict.fromkeys(touched))
        touched = [sid for sid in touched if sid and sid != self.main_thread]

        tool = str(item.get("tool") or "").strip()
        role = _TOOL_ROLES.get(tool, "observer" if tool else "direct")
        item_status = str(item.get("status") or "").strip()
        raw_call_id = str(item.get("id") or "").strip()
        is_started = method == "item/started" or item_status == "inProgress"
        is_failed = item_status in FAILED

        for sid in touched:
            ledger = self._ledger_for(sid, str(item.get("agentPath") or "").strip())
            if parent_id and sid != parent_id and not ledger.parent_id:
                ledger.parent_id = parent_id
            if tool == "spawnAgent" and item.get("prompt"):
                ledger.description = " ".join(str(item["prompt"]).split())[:180]
            st = states.get(sid) if isinstance(states.get(sid), dict) else {}
            if st.get("message"):
                ledger.summary = str(st["message"])[:1000]
            child_status = _normalize_child_status(st.get("status"))
            explicit_tid = self._extract_explicit_turn_id(item, sid)
            if explicit_tid:
                ledger.all_turn_ids[explicit_tid] = None

            if role == "close":
                if is_started or is_failed:
                    continue
                ledger.explicit_close_status = "shutdown" if tool == "closeAgent" else "interrupted"
                ledger.explicit_close_at = now
                self._sync_and_emit(ledger, now)
                continue

            if role == "observer":
                # wait / waitAgent: read-only snapshot; never reopens terminal state or opens a new epoch.
                if not ledger.created and child_status:
                    ledger.created = True
                    ledger.base_status = child_status
                    ledger.base_started_at = now
                    ledger.base_ended_at = now if child_status in _TERMINAL_AGENT_STATES else 0.0
                    self._sync_and_emit(ledger, now)
                elif ledger.created and ledger.base_status in _LIVE_AGENT_STATES and child_status in _TERMINAL_AGENT_STATES:
                    ledger.anon_terminals.append((child_status, now))
                    self._sync_and_emit(ledger, now)
                elif ledger.created and ledger.summary:
                    self._sync_and_emit(ledger, now)
                continue

            if role == "direct":
                # Synthetic / direct agentsStates snapshot (e.g. turn/completed without tool name).
                if child_status in _TERMINAL_AGENT_STATES:
                    ledger.anon_terminals.append((child_status, now))
                    self._sync_and_emit(ledger, now)
                elif child_status in _LIVE_AGENT_STATES and not ledger.created:
                    ledger.created = True
                    ledger.base_status = child_status
                    ledger.base_started_at = now
                    self._sync_and_emit(ledger, now)
                continue

            # Trigger / gated_reopen / conditional collab tools.
            if role == "gated_reopen":
                ledger.saw_gated_reopen = True

            # Reject anonymous inProgress requests (no id) to prevent unmatchable waiting slots.
            if is_started and not raw_call_id:
                _LOG.warning("ignoring anonymous inProgress codex %s for sid=%s", tool, sid)
                continue

            call_id = raw_call_id or f"_anon_{tool}_{ledger.next_seq()}"

            if call_id in ledger.settled_call_ids or call_id in ledger.rejected_call_ids:
                continue

            if is_started:
                if call_id in ledger.parent_calls:
                    continue
                waiting_count = len(ledger.waiting_calls())
                if waiting_count >= _PENDING_RESUMES_MAX:
                    ledger.rejected_call_ids.add(call_id)
                    ledger.ambiguous = True
                    _LOG.warning(
                        "codex subagent waiting table overflow sid=%s call_id=%s tool=%s max=%d",
                        sid, call_id, tool, _PENDING_RESUMES_MAX,
                    )
                    continue
                ledger.parent_calls[call_id] = ParentCallFact(
                    call_id=call_id,
                    tool=tool,
                    role=role,
                    phase="waiting",
                    child_status=child_status,
                    explicit_turn_id=explicit_tid,
                    started_at=now,
                    timeout_at=now + _PENDING_RESUME_TIMEOUT_SECONDS,
                    seen_started=True,
                    order=ledger.next_seq(),
                )
                self._sync_and_emit(ledger, now)
                continue

            # Completion (confirmed or failed) of a collab tool call.
            existing = ledger.parent_calls.get(call_id)

            if is_failed:
                if existing is not None:
                    existing.phase = "failed"
                    ledger.parent_calls.pop(call_id, None)
                ledger.settled_call_ids.add(call_id)
                self._sync_and_emit(ledger, now)
                continue

            # Whitelist rule for gated_reopen (resumeAgent) under two-phase item/started -> item/completed protocol:
            # an unannounced item/completed without a matching active waiting item/started is rejected as stale replay.
            if role == "gated_reopen" and method == "item/completed":
                if existing is None or not existing.seen_started:
                    _LOG.info(
                        "rejecting unannounced codex resumeAgent completion sid=%s call_id=%s",
                        sid, call_id,
                    )
                    continue

            if existing is None:
                # Single-phase completion (spawnAgent, or direct adapter.agents() without method).
                existing = ParentCallFact(
                    call_id=call_id,
                    tool=tool,
                    role=role,
                    phase="confirmed",
                    child_status=child_status,
                    explicit_turn_id=explicit_tid,
                    started_at=now,
                    completed_at=now,
                    seen_started=(method is None),
                    order=ledger.next_seq(),
                )
                ledger.parent_calls[call_id] = existing
            else:
                existing.phase = "confirmed"
                existing.completed_at = now
                if child_status:
                    existing.child_status = child_status
                if explicit_tid and not existing.explicit_turn_id:
                    existing.explicit_turn_id = explicit_tid

            self._sync_and_emit(ledger, now)

        self.publish_subtasks(now)
        if tool in {"wait", "waitAgent", "sendInput", "resumeAgent", "closeAgent"}:
            labels = {"wait": "等待子任务", "waitAgent": "等待子任务", "sendInput": "补充子任务", "resumeAgent": "恢复子任务", "closeAgent": "关闭子任务"}
            self.emit("progress_note", {"id": "collab-" + str(item.get("id") or tool),
                "text": labels[tool] + "：" + "、".join(item.get("receiverThreadIds") or []),
                "received_at": received_at, "child_id": parent_id})

    def child_tokens(self, sid, usage, received_at=None):
        """A child thread's ``thread/tokenUsage/updated``: its counters less what it had used before its
        first request seen here (a resumed child keeps its earlier turns), as CodexTurnUsage does."""
        if sid and isinstance(usage, dict):
            self.child_usage.setdefault(sid, CodexTurnUsage()).update(usage, True)
            self.publish_subtasks(received_at or time.time())

    def subtask_report(self):
        states = self.agent_states
        agents = {}
        for sid, counter in self.child_usage.items():
            counts = counter.last
            if not counts:
                continue
            level, parent = 1, states.get(sid, {}).get("parent_id")
            while parent and parent in states and level < 20:
                level, parent = level + 1, states[parent].get("parent_id")
            agents[sid] = {"name": states.get(sid, {}).get("name") or "子任务", "level": level,
                           "input_tokens": counts.get("input_tokens"), "cache_read_tokens": counts.get("cache_read_tokens"),
                           "cache_write_tokens": None, "output_tokens": counts["output_tokens"]}
        if not agents and not states:
            return None
        return {"agents": agents, "unreported": sum(1 for sid in states if sid not in agents), "pending": 0}

    def publish_subtasks(self, now, force=False):
        """Sub-agent usage, when the turn has sub-agents; those without any usage are unreported."""
        report = self.subtask_report()
        if report is not None:
            self.reporter.publish(report, now, force)

    def child(self, method, params, received_at=None):
        sid = str(params.get("threadId") or "").strip()
        item = params.get("item") or {}
        if not sid or sid == self.main_thread:
            return
        now = time.time() if received_at is None else float(received_at)
        self.expire_stale_pending_resumes(now)
        ledger = self._ledger_for(sid)

        turn_obj = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        turn_id = str(turn_obj.get("id") or params.get("turnId") or "").strip()
        explicit_call_id = str(params.get("resumeId") or params.get("callId") or "").strip()

        if turn_id:
            ledger.all_turn_ids[turn_id] = None
            self.child_turn_ids[sid] = dict(ledger.all_turn_ids)

        if method == "thread/tokenUsage/updated":
            self.child_tokens(sid, params.get("tokenUsage"), received_at)
            return

        if method in {"item/started", "item/completed"}:
            self.item(method, item, received_at, sid)
            if item.get("type") in {"collabAgentToolCall", "subAgentActivity"}:
                self.agents(item, received_at, sid, method=method)
            elif method == "item/completed" and item.get("type") == "agentMessage" and item.get("text"):
                self.emit("progress_note", {"id": str(item.get("id")), "text": item["text"], "child_id": sid, "received_at": received_at})
            return

        if method == "turn/started":
            if not turn_id or turn_id in ledger.closed_turn_ids:
                return
            fact = ledger.child_turns.get(turn_id)
            if fact is None:
                fact = ChildTurnFact(turn_id=turn_id, phase="running", started_at=now, explicit_call_id=explicit_call_id, order=ledger.next_seq())
                ledger.child_turns[turn_id] = fact
            else:
                fact.merge("running", now, explicit_call_id)
            self._sync_and_emit(ledger, now)
            return

        if method == "turn/completed":
            status = _CHILD_TURN_STATUS_MAP.get(str(turn_obj.get("status") or "").strip(), "completed")
            if not turn_id:
                ledger.anon_terminals.append((status, now))
                self._sync_and_emit(ledger, now)
                return
            if turn_id in ledger.closed_turn_ids:
                return
            fact = ledger.child_turns.get(turn_id)
            if fact is None:
                fact = ChildTurnFact(turn_id=turn_id, phase=status, started_at=now, ended_at=now, explicit_call_id=explicit_call_id, order=ledger.next_seq())
                ledger.child_turns[turn_id] = fact
            else:
                fact.merge(status, now, explicit_call_id)
            self._sync_and_emit(ledger, now)
