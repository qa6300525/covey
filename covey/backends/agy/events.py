"""agy's stream-json rows as public Harness events (AntigravityEventAdapter), and what one agy process printed
(StreamRows): its conversation, its result, the root conversation's steps and what StallWatch reads
(backends/agy/control.py). Thinking and tool output are never published."""
from __future__ import annotations

import json
import logging
import threading
import time

from covey.backends.agy.compaction import context_of
from covey.backends.agy.custom_agents import BUILTIN_SUBAGENTS, custom_subagent
from covey.backends.agy.trajectory import tool_summary
from covey.core.harness import UUID_RE
from covey.core.steps import AnswerNotes, Steps
from covey.core.text import short_count, tool_detail
from covey.core.usage import TurnTokens

# agy's tools by the step names the cards know (core/protocol.py STEP_TITLES); any other shows as it is. agy 1.5 renamed some
# (write_file, edit_file); its timer (schedule: wait DurationSeconds, then go on with Prompt), its plan (update_steps) and its
# background commands (manage_task) are named for what they do.
TOOL_NAMES = {"run_command": "bash", "view_file": "read", "read_file": "read", "view_file_outline": "read", "view_code_item": "read",
              "write_to_file": "write", "write_file": "write", "replace_file_content": "edit", "multi_replace_file_content": "edit",
              "edit_file": "edit", "grep_search": "grep", "find_by_name": "glob", "list_dir": "glob", "read_url_content": "webfetch",
              "search_web": "websearch", "invoke_subagent": "agent", "schedule": "定时等待", "update_steps": "更新计划",
              "manage_task": "后台任务", "define_subagent": "定义子 agent"}
# A define_subagent or invoke_subagent step about a custom agent (backends/agy/custom_agents.py): what its line in 执行过程
# leads with, since agy bills that agent's requests at four times the quota (antigravity-cli#1890).
CUSTOM_AGENT_WORDS = "自定义 agent「{name}」，按 4 倍扣额度"


# agy's states that end a step. Besides DONE, agy 1.5.20 ends a tool that failed ERROR (with tool_info.error, "file does
# not exist") and one whose command was stopped CANCELED; the others are the ending words its binary has. Only DONE without
# an error is a success. Waiting for DONE alone, a read_file of a missing AGENTS.md stayed 运行中 for the 41 minutes of its
# turn, the step its card said it was on, and would have held a supplement until the turn ended (AgyControl.steer; T1051).
# Any other state keeps its step under way: one taken for ended while its command runs would let a supplement or StallWatch
# stop that command. A state neither here nor ACTIVE is logged once.
ENDED = frozenset({"DONE", "ERROR", "CANCELED", "CANCELLED", "FAILED", "INTERRUPTED", "HALTED"})
_new_states = set()


def ended(state) -> bool:
    """Whether a step_update's ``state`` ends its step (``ENDED``); a row without one does not."""
    state = str(state or "")
    if state and state not in ENDED and state != "ACTIVE" and state not in _new_states:
        _new_states.add(state)
        logging.getLogger(__name__).warning("agy step state %r not seen before: its step is taken as still under way",
                                            state)
    return state in ENDED


def schedule_words(parameters):
    """A schedule call (agy's timer) as 执行过程 says it: what it comes back to do and when, "查看波次 2C 的结果（3 分钟后）"."""
    prompt = " ".join(str((parameters or {}).get("Prompt") or "").split())
    seconds = (parameters or {}).get("DurationSeconds")
    when = ""
    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0:
        when = (f"{round(seconds)} 秒后" if seconds < 90 else f"{round(seconds / 60)} 分钟后" if seconds < 5400
                else f"{seconds / 3600:.1f} 小时后".replace(".0 ", " "))
    return f"{prompt}（{when}）" if prompt and when else prompt or (f"{when}回来接着做" if when else "")
# A tool parameter by the key tool_detail reads.
PARAMETER_KEYS = {"commandline": "command", "command": "command", "absolutepath": "path", "targetfile": "path",
                  "file": "path", "path": "path", "searchpath": "path", "directorypath": "path",
                  "searchdirectory": "path", "query": "query", "pattern": "pattern", "url": "url"}
DETAIL_KEYS = ("command", "path", "pattern", "query", "url")
# Of a step's detail kept: a script's first lines often only set it up (strict mode, the proxy variables, assignments), and
# what it runs (core/text.py command_core) comes after them; at 500 it was cut before it (T738).
DETAIL_CHARS = 4000


def tool_inputs(parameters):
    """agy's parameters (``CommandLine``, ``AbsolutePath``…) under the keys tool_detail reads."""
    if not isinstance(parameters, dict):
        return {}
    found = {}
    for key, value in parameters.items():
        name = PARAMETER_KEYS.get(str(key).replace("_", "").lower())
        if name and name not in found and isinstance(value, (str, int, float)) and str(value).strip():
            found[name] = str(value)
    return found


def usage_counts(usage):
    """(output, uncached input, cache reads) of agy's usage: its ``input_tokens`` leaves the cache reads out
    (``total_tokens`` is input plus output; seen on 1.5.13), its output counts the thinking."""
    if not isinstance(usage, dict):
        return None
    output, uncached, read = (usage.get(k) for k in ("output_tokens", "input_tokens", "cache_read_tokens"))
    if type(output) is not int:
        return None
    return output, uncached, read


class AntigravityEventAdapter:
    """``step_update`` rows to public Harness events. Thinking and tool output are never published."""

    def __init__(self, emit):
        self.emit = emit
        self.steps = Steps(emit)
        self.notes = AnswerNotes(emit)
        # Where the process that runs now keeps its conversations (its HOME), None on a device (``tool_summary``), and the
        # conversation its init row named: a tool step's detail leads with its call's toolSummary when they find it.
        self.home, self.conversation = None, None
        self.summarized = set()  # The step keys whose detail has the call's toolSummary.
        self.custom = set()  # The custom agents (custom_subagent) the turn's steps named, each written to the log once.
        self.texts = {}  # step key -> the text streamed so far
        self.segment = 0  # Which agy process of the turn (a supplement starts the next one).
        self.tokens = TurnTokens()
        self.counted = False  # Whether a model request's usage was added.
        # Whether the process that runs now started its conversation (run_stream sets it for each): agy's result.usage
        # is the whole conversation's, so it is this turn's only then (T776: a butler turn stopped for a supplement
        # before its first request had ended took the conversation's 164M as its own).
        self.fresh = True
        self.first_output = False
        # The turn's AgyControl (run_stream sets it): told when a tool or subagent step starts and ends, so a supplement
        # waits for the running step instead of stopping it (AgyControl.steer).
        self.control = None
        self.open = set()  # The step keys the control was told are running (``step_started``) and not yet ended.
        # backends/agy/transcript.py NoteWatch publishes from its own thread what agy holds back of the stream
        # (``early_note``): ``accept`` and it take this lock. ``top``: the highest step_index the running process
        # printed; ``early``: the step keys whose note came from the transcript, whose rows add nothing.
        self.lock = threading.Lock()
        self.top = None
        self.early = set()

    @property
    def tools(self):
        return self.steps.steps

    def key(self, index):
        """The step key of step ``index`` of the running process: a supplement's next process starts keys of its own."""
        return f"step-{index}" if not self.segment else f"step-{self.segment}-{index}"

    def early_note(self, index, text, now):
        """``text``, what the model wrote before the tool calls of step ``index``, as that step's progress note now,
        while agy still holds the step's rows back (backends/agy/transcript.py): only for a step after the last one
        the running process printed, and once. True when it was published. Under ``lock``."""
        key = self.key(index)
        if self.top is None or index <= self.top or key in self.early:
            return False
        self.early.add(key)
        if self.notes.held:  # Written before it: its note goes first.
            self.notes.to_notes(now)
        self.emit("progress_note", {"id": key, "text": text, "received_at": now})
        return True

    def accept(self, row, now):
        if row.get("event") == "result":
            if not self.counted and self.fresh:  # No model request said its usage: the turn's total, untimed, no context.
                self.add_usage((row.get("result") or {}).get("usage") if isinstance(row.get("result"), dict) else None,
                               context=False)
            return
        step = row.get("step_update")
        if row.get("event") != "step_update" or not isinstance(step, dict):
            return
        kind, index = step.get("step_type"), step.get("step_index")
        key = self.key(index)
        if type(index) is int:
            self.top = index if self.top is None else max(self.top, index)
        if kind == "agent_response":
            delta = step.get("text_delta")
            if isinstance(delta, str) and delta and key not in self.early:
                if not self.first_output:
                    self.first_output = True
                    self.emit("model_output", {"received_at": now})
                self.texts[key] = self.texts.get(key, "") + delta
                if self.texts[key].strip():
                    self.notes.text(key, self.texts[key])
            if step.get("state") == "DONE":
                # One model request: its usage and the time it took (thinking and text, no tool).
                seconds = step.get("duration_seconds")
                self.add_usage(step.get("usage"), seconds if isinstance(seconds, (int, float)) else None)
        elif kind == "system_message":
            self.notes.to_notes(now)  # A subagent came back: what the model wrote before it is a progress note.
        elif kind == "checkpoint":
            state = step.get("state")
            if key not in self.steps:
                self.notes.to_notes(now)
                self.steps.start(key, "context_compaction", "Antigravity 自动压缩", now)
            if ended(state) and (self.steps.get(key) or {}).get("status") == "running":
                ok = state == "DONE"
                usage = step.get("usage")
                if ok:
                    seconds = step.get("duration_seconds")
                    self.add_usage(usage, seconds if isinstance(seconds, (int, float)) else None, context=False)
                before = context_of(usage)
                detail = (f"Antigravity 自动压缩 · 压缩前上下文 {short_count(before)} token" if before
                          else "Antigravity 自动压缩") if ok else "Antigravity 自动压缩没有成功"
                self.steps.finish(key, ok, now, detail=detail)
        elif kind in ("tool", "subagent"):
            info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
            native = str(step.get("tool_name") or info.get("name") or "tool")
            parameters = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
            if key not in self.steps:
                self.notes.to_notes(now)
                self.steps.start(key, TOOL_NAMES.get(native, native),
                                 self.detail(key, native, parameters, index, step.get("subagent_info")), now)
            state = step.get("state")
            if not ended(state):
                if self.control is not None and key not in self.open:
                    self.open.add(key)
                    # The command a shell tool runs (``keeps_running`` looks at it); "" for any other step.
                    command = tool_inputs(parameters).get("command", "") if TOOL_NAMES.get(native) == "bash" else ""
                    self.control.step_started(key, command)
            else:
                # A call agy had not written down when it started: its summary is looked for once more.
                again = ({} if key in self.summarized
                         else {"detail": self.detail(key, native, parameters, index, step.get("subagent_info"))})
                self.steps.finish(key, state == "DONE" and not info.get("error"), now, **again)
                self.open.discard(key)
                if self.control is not None:
                    self.control.step_done(key)

    def detail(self, key, native, parameters, index, subagents=None):
        """A tool step's detail: a schedule's words (``schedule_words``), else its parameter (core/text.py tool_detail),
        led by what the model said the call is for (``tool_summary``, when it is found); a step about a custom agent
        (``custom_subagent``, ``subagents`` a subagent step's ``subagent_info``) leads with CUSTOM_AGENT_WORDS, and the log
        says it once a turn."""
        if native == "schedule":
            return schedule_words(parameters)[:DETAIL_CHARS]
        said = tool_summary(self.home, self.conversation, index, parameters) if self.home else None
        if said:
            self.summarized.add(key)
        text = tool_detail(tool_inputs(parameters), DETAIL_KEYS, said or "", said=said or "")
        custom = custom_subagent(native, parameters, subagents)
        if custom:
            if custom not in self.custom:
                self.custom.add(custom)
                logging.getLogger(__name__).warning(
                    "agy %s custom agent %r: its requests take four times the quota of the default agent's "
                    "(antigravity-cli#1890); agy's own subagents are %s", native, custom, ", ".join(sorted(BUILTIN_SUBAGENTS)))
            text = CUSTOM_AGENT_WORDS.format(name=custom) + (f"：{text}" if text else "")
        return text[:DETAIL_CHARS]

    def stopped(self, now):
        """The process was stopped for a supplement, or failed and the turn goes on in another environment: its steps
        still running end failed (their command was stopped), what it wrote becomes a note, and the next process's
        steps get keys of their own."""
        for key in self.steps.running():
            self.steps.finish(key, False, now)
        self.open.clear()
        self.notes.to_notes(now)
        self.segment += 1
        self.top = None

    def add_usage(self, usage, seconds=None, *, context=True):
        """One request's usage into the turn's counts. ``context``: the request is the root conversation's, so what it
        read and wrote is the context the next request starts from (``context_tokens``, which the butler's compaction
        threshold reads, app/butler/butler.py compact_butler)."""
        counts = usage_counts(usage)
        if counts is not None and self.tokens.add(*counts, 0, seconds=seconds):
            self.counted = True
            size = sum(value for value in counts if type(value) is int) if context else 0
            self.emit("token_usage", self.tokens.payload(**({"context_tokens": size} if size > 0 else {})))


MAX_TIMER_SECONDS = 86400  # Longest wait of a timer (schedule) StallWatch allows for.


class StreamRows:
    """What one run printed, fed line by line by the shared reader."""

    def __init__(self, request, adapter, expected_session, control=None, *, resumed=False):
        self.request, self.adapter, self.expected_session = request, adapter, expected_session
        self.control, self.resumed = control, resumed
        self.sid = self.result = None
        self.invalid = False
        self.process = None
        self.kinds = {}  # step_index -> step_type, of the root conversation's steps
        self.texts = {}  # step_index -> what an agent_response step wrote
        # For StallWatch: when the process last printed a line (time.monotonic), the tool and subagent steps of any
        # conversation under way ((conversation, step_index); a background command's stays under way until it ends,
        # seen on 1.5.20), and until when a timer (schedule) of its waits.
        self.last = time.monotonic()
        self.under_way = set()
        self.quiet_until = 0.0
        self.subagents_out = False  # A subagent sent off in the background has not come back (its system_message).

    def reply(self):
        """The turn's answer: what the model wrote after its last step that was not writing (a tool, a subagent, a
        system message such as a subagent's return). agy's ``result.response`` joins everything the model wrote in
        the turn: the progress lines GEMINI.md asks for and the "waiting for the subagents" lines before the answer.
        '' when the answer is not the end of ``response`` (then ``response`` is taken as it is)."""
        response = str((self.result or {}).get("response") or "").strip()
        last = max((index for index, kind in self.kinds.items() if kind != "agent_response"), default=-1)
        answer = "".join(self.texts[index] for index in sorted(self.texts) if index > last).strip()
        return answer if answer and response.endswith(answer) else response

    def observe(self, p):
        self.process = p
        self.last = time.monotonic()  # Quiet from its start: not the compaction before it (compact_before_turn).
        if self.control is not None:
            self.control.started(p)
        try:
            self.request.observers.process(p)
        except Exception:
            pass

    def track(self, step):
        """``under_way``, ``quiet_until`` and ``subagents_out`` after a step_update of any conversation."""
        conversation = step.get("conversation_id") or self.sid
        kind = step.get("step_type")
        if conversation == self.sid and kind == "system_message":
            self.subagents_out = False
        if kind not in ("tool", "subagent"):
            return
        if conversation == self.sid and kind == "subagent" and ended(step.get("state")):
            self.subagents_out = True
        key = (conversation, step.get("step_index"))
        if ended(step.get("state")):
            self.under_way.discard(key)
        else:
            self.under_way.add(key)
        info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
        parameters = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
        seconds = parameters.get("DurationSeconds")
        if (str(step.get("tool_name") or info.get("name") or "") == "schedule" and isinstance(seconds, (int, float))
                and not isinstance(seconds, bool) and seconds > 0):
            self.quiet_until = max(self.quiet_until, time.monotonic() + min(float(seconds), MAX_TIMER_SECONDS))

    def on_line(self, line):
        # Never raise here: the shared reader still owns draining and reaping the process.
        self.last = time.monotonic()
        try:
            row = json.loads(line)
        except ValueError:
            self.invalid = True
            return
        if not isinstance(row, dict):
            self.invalid = True
            return
        kind = row.get("event")
        if kind == "init":
            init = row.get("init") if isinstance(row.get("init"), dict) else {}
            value = row.get("conversation_id") or init.get("conversation_id")
            if (self.sid is not None or not isinstance(value, str) or not UUID_RE.fullmatch(value)
                    or (self.expected_session is not None and value != self.expected_session)):
                self.invalid = True
                return
            self.sid = value
            self.adapter.conversation = value
            if not self.resumed:  # A process after a supplement goes on with the conversation already reported.
                try:
                    self.request.observers.session(value)
                except Exception:
                    pass
            return
        if kind == "result":
            result = row.get("result")
            if self.result is not None or not isinstance(result, dict):
                self.invalid = True
                return
            if self.sid is not None and result.get("conversation_id") not in (None, "", self.sid):
                self.invalid = True
                return
            self.result = result
        elif kind == "step_update":
            step = row.get("step_update")
            if self.sid is None or self.result is not None or not isinstance(step, dict):
                self.invalid = True
                return
            try:
                self.track(step)
            except Exception:
                pass  # Only StallWatch reads it.
            if step.get("conversation_id") not in (None, self.sid):
                # A subagent's steps carry their own conversation; never the root's answer.
                return
            index = step.get("step_index")
            if type(index) is int:
                self.kinds[index] = str(step.get("step_type") or "")
                if self.kinds[index] == "user_input" and self.control is not None:
                    # Only now has agy taken this process's words in. At ``init`` it is still sending them to the
                    # conversation: a supplement's SIGINT then made that send fail as agy shut down (1.5.30, 12-12), and
                    # the next process went on with the supplement alone, the words never in the conversation.
                    with self.control.lock:
                        self.control.ready = not self.control.closing
                if self.kinds[index] == "agent_response" and isinstance(step.get("text_delta"), str):
                    self.texts[index] = self.texts.get(index, "") + step["text_delta"]
        try:
            with self.adapter.lock:
                self.adapter.accept(row, time.time())
        except Exception:
            pass  # Observability never decides the outcome.
