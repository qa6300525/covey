"""ACP ``session/update`` notifications as public Harness events (AcpEventAdapter).

The agent's words (``agent_message_chunk``) are the answer so far; once a tool call starts they become a progress note, as
on every Harness, and what it says after its last tool call is the reply. Its thoughts (``agent_thought_chunk``) are never
published. A tool call is a step (``tool_call``, ``tool_call_update``), the agent's plan one step of its own that follows the
plan, and what the agent reports of its token use (``usage_update`` and the prompt answer's ``usage``) is the turn's
token_usage. A compaction the agent runs (``compaction_update``, once the client said ``session.compaction``) is a 压缩上下文
step, a subagent (``subagent_update``, once it said ``subagents``) a subtask of the turn, and a notice (``notice``, once it
said ``session.notices``) a progress note whose words are kept (``notices``) for what they may say of a spent quota. Every
other kind of update (the title, the commands, the mode, a subagent's own messages) is not shown.
"""
from __future__ import annotations

import re

from covey.core.steps import AnswerNotes, Steps
from covey.core.text import tool_detail
from covey.core.usage import TurnTokens

# ACP's tool kinds by the step names the cards know (core/protocol.py STEP_TITLES); any other shows as its kind.
STEP_NAMES = {"execute": "bash", "read": "read", "edit": "edit", "delete": "edit", "move": "edit", "search": "grep",
              "fetch": "webfetch", "think": "think"}
DETAIL_KEYS = ("command", "path", "file_path", "filePath", "pattern", "query", "url")
PLAN = "acp-plan"
PLAN_MARKS = {"completed": "✓", "in_progress": "→", "pending": "·"}
COMPACT = "acp-compact-"
COMPACT_ENDS = {"completed": True, "failed": False, "cancelled": False}
# A subagent's state (subagent_update ``state.state``) as a subtask's status (core/protocol.py agent_state); any other
# (requires_action, unknown, one the protocol adds) is running.
AGENT_STATES = {"running": "running", "idle": "completed"}
NOTICE_CHARS = 300
SNAPSHOT_SECONDS = 0.25  # The answer so far goes out at most this often; the last words always do.
DETAIL_CHARS = 500


class AcpEventAdapter:
    def __init__(self, emit, clock):
        self.emit, self.clock = emit, clock
        self.steps = Steps(emit)
        self.notes = AnswerNotes(emit)
        self.tokens = TurnTokens()
        self.segments = []  # The agent's texts, split where a tool call began.
        self.current = ""
        self.sent_at = None
        self.context = {}  # What usage_update said: context_tokens and context_window.
        self.reported = False
        self.seen = False  # Any update of the turn at all (a prompt refused before any is one the agent never ran).
        self.agents = {}  # A subagent's session id -> its agent_state.
        self.notices = []  # The words of the turn's notices, for what they may say of a spent quota.

    # What the turn's reply is: the last of the agent's texts that says anything.
    def final(self) -> str:
        return next((text.strip() for text in reversed([*self.segments, self.current]) if text.strip()), "")

    def accept(self, update):
        kind = update.get("sessionUpdate")
        now = self.clock()
        self.seen = True
        if kind == "agent_message_chunk":
            content = update.get("content")
            if isinstance(content, dict) and content.get("type") == "text" and isinstance(content.get("text"), str):
                self.current += content["text"]
                self.show(now)
        elif kind == "tool_call":
            self.tool_call(update, now)
        elif kind == "tool_call_update":
            self.tool_update(update, now)
        elif kind == "plan":
            self.plan(update, now)
        elif kind == "usage_update":
            self.usage_update(update)
        elif kind == "compaction_update":
            self.compaction(update, now)
        elif kind == "subagent_update":
            self.subagent(update, now)
        elif kind == "notice":
            self.notice(update, now)

    def show(self, now, force=False):
        self.notes.text("text-%d" % (len(self.segments) + 1), self.current, show=False)
        if force or self.sent_at is None or now - self.sent_at >= SNAPSHOT_SECONDS:
            self.sent_at = now
            self.emit("answer_snapshot", {"text": self.current})

    def close_text(self, now):
        """The words before a tool call become a progress note; the answer is empty again."""
        if self.current.strip():
            self.segments.append(self.current)
            self.notes.text("text-%d" % len(self.segments), self.current, show=False)
            self.notes.to_notes(now)
        else:
            self.notes.clear()
        self.current = ""

    @staticmethod
    def key_of(update):
        """The step's key: the agent's tool call id on one line (Cursor's has a line break in it), bounded."""
        key = update.get("toolCallId")
        return re.sub(r"\s+", "_", key)[:120] if isinstance(key, str) and key else ""

    def tool_call(self, update, now):
        key = self.key_of(update)
        if not key:
            return
        self.close_text(now)
        self.steps.start(key, self.name(update), self.detail(update), now)
        self.progress(update, key, now)

    def tool_update(self, update, now):
        key = self.key_of(update)
        if not key:
            return
        if key not in self.steps:  # An update of a call the agent never announced: a step if it is still going, else nothing.
            if update.get("status") in ("completed", "failed"):
                return
            self.close_text(now)
            self.steps.start(key, self.name(update), self.detail(update), now)
        else:
            detail = self.detail(update)
            if detail:
                self.steps.update(key, detail=detail)
        self.progress(update, key, now)

    def progress(self, update, key, now):
        status = update.get("status")
        if status in ("completed", "failed"):
            self.steps.finish(key, status == "completed", now)

    @staticmethod
    def name(update) -> str:
        kind = update.get("kind")
        return STEP_NAMES.get(kind) or (kind if isinstance(kind, str) and kind and kind != "other" else "tool")

    @staticmethod
    def detail(update) -> str:
        found = tool_detail(update.get("rawInput"), DETAIL_KEYS)
        if not found:
            locations = update.get("locations")
            first = locations[0] if isinstance(locations, list) and locations and isinstance(locations[0], dict) else {}
            found = str(first.get("path") or "") or str(update.get("title") or "")
        return found[:DETAIL_CHARS]

    def plan(self, update, now):
        entries = [entry for entry in update.get("entries") or () if isinstance(entry, dict) and entry.get("content")]
        if not entries:
            return
        detail = "；".join(f"{PLAN_MARKS.get(entry.get('status'), '·')} {entry['content']}" for entry in entries)[:DETAIL_CHARS]
        if PLAN in self.steps:
            self.steps.update(PLAN, detail=detail)
        else:
            self.steps.start(PLAN, "计划", detail, now)

    def usage_update(self, update):
        used, size = update.get("used"), update.get("size")
        if type(used) is int and used > 0:
            self.context["context_tokens"] = used
        if type(size) is int and size > 0:
            self.context["context_window"] = size

    def compaction(self, update, now):
        """A compaction the agent runs: a 压缩上下文 step by its id, ended by its last status."""
        cid = update.get("compactionId")
        if not isinstance(cid, str) or not cid:
            return
        key = COMPACT + re.sub(r"\s+", "_", cid)[:80]
        status = update.get("status")
        if key not in self.steps:
            self.close_text(now)
            self.steps.start(key, "context_compaction", "agent 自己压缩了上下文", now)
        if status in COMPACT_ENDS:
            error = update.get("error") if isinstance(update.get("error"), str) else ""
            self.steps.finish(key, COMPACT_ENDS[status], now, **({"detail": error[:DETAIL_CHARS]} if error else {}))

    def subagent(self, update, now):
        """A subagent of the turn (its own session): a subtask, its title the name, idle its end."""
        sid = update.get("sessionId")
        if not isinstance(sid, str) or not sid:
            return
        state = update.get("state") if isinstance(update.get("state"), dict) else {}
        known = self.agents.get(sid)
        row = dict(known) if known else {"id": "acp-agent-" + re.sub(r"\s+", "_", sid)[:80], "name": "子任务",
                                         "status": "running", "started_at": now}
        if isinstance(update.get("title"), str) and update["title"].strip():
            row["name"] = update["title"].strip()[:120]
        if isinstance(update.get("description"), str) and update["description"].strip():
            row["description"] = update["description"].strip()[:DETAIL_CHARS]
        status = AGENT_STATES.get(state.get("state"), "running") if state else row["status"]
        if status == "running" and row["status"] != "running":
            row["started_at"] = now  # It runs again.
            row.pop("ended_at", None)
        elif status != "running" and row["status"] == "running":
            row["ended_at"] = now
        row["status"] = status
        if row != known:
            self.agents[sid] = row
            self.emit("agent_state", dict(row))

    def notice(self, update, now):
        """A notice of the agent's: a progress note of its title and description."""
        words = " — ".join(str(update.get(key) or "").strip() for key in ("title", "description") if str(update.get(key) or "").strip())
        if not words:
            return
        self.notices.append(words)
        self.emit("progress_note", {"id": f"acp-notice-{len(self.notices)}", "text": words[:NOTICE_CHARS], "received_at": now})

    def finish(self, now, ok, usage=None):
        """End the turn: the last words out, every step still running ended, the token use said."""
        self.show(now, force=True)
        for key in self.steps.running():
            self.steps.finish(key, ok, now)
        for sid, row in list(self.agents.items()):
            if row["status"] == "running":
                self.agents[sid] = {**row, "status": "completed" if ok else "interrupted", "ended_at": now}
                self.emit("agent_state", dict(self.agents[sid]))
        if isinstance(usage, dict):
            counts = [usage.get(name) for name in ("outputTokens", "inputTokens", "cachedReadTokens", "cachedWriteTokens")]
            if self.tokens.add(*counts):
                self.reported = True
        if self.reported or self.context:
            self.emit("token_usage", self.tokens.payload(**self.context))
