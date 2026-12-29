"""What the model says while agy holds its stream-json rows back behind a background command, read from the
conversation's transcript (NoteWatch).

agy prints a conversation's step_update rows in step order. A command it sent to the background (a ``run_command`` past
its ``WaitMsBeforeAsync``) keeps its step under way until it ends, and every later step's rows wait behind it, the
model's words among them: measured 2026-12-04 on agy 1.5.23 and 1.5.24, a 19-minute background command held 117 steps
and 33 notes the model wrote over those minutes, all printed in the two seconds after it ended, and 执行过程 looked
silent the whole time. agy still writes each step to the conversation's ``transcript.jsonl`` as it happens (the file its
hooks read as ``transcriptPath``, ``TRANSCRIPT`` under the process's HOME): one JSON object a line, ``step_index`` the
stream's, a model response a ``PLANNER_RESPONSE`` row with its text (``content``) and ``tool_calls``.

So once the process has printed nothing for ``QUIET`` seconds while a step is under way, NoteWatch reads the lines added
since its last look (at most ``READ_BYTES`` a look, the first one from the end of the file), and a response that ended
with text before its tool calls, the text a tool's start makes a progress note of (core/steps.py AnswerNotes), is
published as that note now (AntigravityEventAdapter.early_note), under the key the stream's row would have; that row adds
nothing when it comes. A response without tool calls may be the answer and waits for the stream. Read only; a line it
cannot parse, a file it cannot read or one rewritten shorter is left to the stream, as before."""
from __future__ import annotations

from datetime import datetime
import json
import logging
from pathlib import Path
import threading
import time

from covey.core.checkpoint import read_checkpoint

BLOCKED_SECONDS = 30.0
TRANSCRIPT = Path(".gemini") / "antigravity-cli" / "brain"  # <HOME>/TRANSCRIPT/<conversation>/LOG
LOG = Path(".system_generated") / "logs" / "transcript.jsonl"
QUIET = 3.0  # Seconds without a printed line, a step under way, before the transcript is read.
LOOK = 1.5  # Seconds between two looks.
READ_BYTES = 4 << 20  # Of the transcript read at most per look; a longer line (a tool's whole output) is skipped.
JOIN_SECONDS = 2.0  # How long ``stop`` waits for a look under way.


def note_of(row):
    """``(step_index, text)`` of a transcript row that is a progress note: a model response that ended (DONE) with text
    before its tool calls. None for any other row."""
    if not isinstance(row, dict) or row.get("type") != "PLANNER_RESPONSE" or row.get("status") != "DONE":
        return None
    index, text, calls = row.get("step_index"), row.get("content"), row.get("tool_calls")
    if type(index) is not int or not isinstance(text, str) or not text.strip() or not isinstance(calls, list) or not calls:
        return None
    return index, text.strip()


def thinking_of(row):
    """Latest thinking preview text from a PLANNER_RESPONSE transcript row, or ''."""
    if not isinstance(row, dict) or row.get("type") != "PLANNER_RESPONSE":
        return ""
    text = row.get("thinking")
    return text.strip() if isinstance(text, str) and text.strip() else ""


class NoteWatch:
    """One agy process's watch on its conversation's transcript (module docstring): every ``LOOK`` seconds, while the
    process has printed nothing for ``QUIET`` seconds with a step under way (``rows.under_way``) and no result yet, the
    model's notes written since are published through ``adapter.early_note``. None on a device (``adapter.home`` None:
    the transcript is there), ``stop`` waits for a look under way, so nothing is published once the process has ended."""
    name = "agy-note-watch"

    def __init__(self, adapter, rows):
        self.adapter, self.rows = adapter, rows
        self.done = threading.Event()
        self.thread = None
        self.path = None  # The transcript of the conversation the process said (``rows.sid``).
        self.offset = None  # Where the next read starts; None: at the end, ``READ_BYTES`` back.
        self.mid_line = False  # The bytes at ``offset`` are the rest of a line: skipped to the next one.
        self.candidate = None  # Only step numbers and a monotonic timestamp, never the answer.
        self.told = False  # Whether the log said once that this process's rows were held back.

    def start(self):
        if self.adapter.home is not None:
            self.thread = threading.Thread(target=self.run, name=self.name, daemon=True)
            self.thread.start()
        return self

    def stop(self):
        self.done.set()
        if self.thread is not None:
            self.thread.join(JOIN_SECONDS)

    def held(self, now):
        """Whether the process's rows may be held back: nothing printed for QUIET seconds while a step is under way."""
        rows = self.rows
        return (rows.sid is not None and rows.result is None and not rows.invalid and bool(rows.under_way)
                and now - rows.last >= QUIET)

    def run(self):
        while not self.done.wait(LOOK):
            if not self.held(time.monotonic()):
                continue
            try:
                self.look()
            except Exception:
                # Never the turn's outcome: the stream prints the notes when it goes on, as before.
                logging.getLogger(__name__).exception("agy transcript watch stopped")
                return

    def look(self):
        if self.path is None:
            self.path = Path(self.adapter.home) / TRANSCRIPT / self.rows.sid / LOG
        rows = self.read()
        self.check_blockage(rows)
        notes = [note for note in map(note_of, rows) if note is not None]
        thinking_texts = [t for t in map(thinking_of, rows) if t]
        if thinking_texts:
            latest = thinking_texts[-1]
            with self.adapter.lock:
                try:
                    self.adapter.emit("model_reasoning", {"preview": latest[-240:], "chars": len(latest)})
                except Exception:
                    pass
        if not notes:
            return
        with self.adapter.lock:
            published = [index for index, text in notes if self.adapter.early_note(index, text, time.time())]
        if published and not self.told:
            self.told = True
            logging.getLogger(__name__).info("agy held its rows back behind a step under way; the notes of steps %s on "
                                             "were read from its transcript", published[0])

    def blocker(self):
        rows = self.rows
        if rows.user_index is None or not rows.commands:
            return None
        command = min(rows.commands, default=None)
        if command is not None and rows.user_index < command and (rows.sid, command) in rows.under_way:
            return command
        return None

    def check_blockage(self, batch):
        """A later transcript row supersedes the candidate. Never settle a turn from the transcript."""
        rows = self.rows
        if self.adapter.blockage_reported:
            return
        now = time.monotonic()
        command = self.blocker()
        if command is None:
            self.candidate = None
            return
        if batch:
            self.candidate = None
            row = batch[-1]
            if (not isinstance(row, dict) or row.get("type") != "PLANNER_RESPONSE" or row.get("status") != "DONE"
                    or row.get("tool_calls") not in (None, []) or "tool_calls" in (row.get("truncated_fields") or [])
                    or not isinstance(row.get("content"), str) or not row["content"].strip()
                    or type(row.get("step_index")) is not int or row["step_index"] <= command):
                return
            # A resumed transcript can still contain an older turn, including after a rewind.
            try:
                created = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
                if created.timestamp() < rows.started_wall:
                    return
            except (AttributeError, KeyError, ValueError, OverflowError, OSError):
                return
            self.candidate = (command, row["step_index"], now)
        if not self.candidate or self.candidate[0] != command:
            return
        _, response, since = self.candidate
        elapsed = int(now - max(since, rows.last))
        if elapsed < BLOCKED_SECONDS:
            return
        inputs = rows.request.inputs
        path = inputs.checkpoint_path
        revisit = bool(path and read_checkpoint(Path(path)).get("revisit"))
        with self.adapter.lock:
            if (self.done.is_set() or self.adapter.blockage_reported or inputs.cancel_event.is_set()
                    or not self.held(time.monotonic()) or command != self.blocker()
                    or (rows.control and (rows.control.closing or rows.control.stopping))):
                return
            self.adapter.blockage_reported = True
            text = f"模型已写出答复，第 {command} 步命令还未结束，已等待 {elapsed} 秒。"
            if revisit:
                text += "自动回看尚未登记。"
            self.adapter.emit("progress_note", {"id": "agy-blocked", "received_at": time.time(), "text": text})
        logging.getLogger(__name__).warning("agy stream blocked command=%d response=%d waited_s=%d revisit=%s",
                                           command, response, elapsed, revisit)

    def read(self):
        """The transcript's rows in the lines completed since the last read, in order."""
        try:
            with open(self.path, "rb") as file:
                size = file.seek(0, 2)
                if self.offset is None or size < self.offset:
                    # The first look, or a file rewritten shorter: its last READ_BYTES, from the line that starts there.
                    self.offset = max(0, size - READ_BYTES)
                    self.mid_line = self.offset > 0
                file.seek(self.offset)
                data = file.read(READ_BYTES)
        except FileNotFoundError:
            return []  # Not written yet, or an agy without one.
        except OSError as exc:
            logging.getLogger(__name__).warning("agy transcript not readable: %s", type(exc).__name__)
            return []
        end = data.rfind(b"\n") + 1
        if not end:
            if len(data) == READ_BYTES:  # One line longer than a read: skipped.
                self.offset += len(data)
                self.mid_line = True
            return []
        self.offset += end
        lines = data[:end].split(b"\n")[:-1]
        if self.mid_line:
            lines, self.mid_line = lines[1:], False
        rows = []
        for line in lines:
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue  # Not a row (note_of reads the rows alone).
        return rows
