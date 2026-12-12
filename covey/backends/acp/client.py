"""An ACP agent's process and its JSON-RPC over stdio (Connection): one request answered at a time, the agent's own
requests and notifications handed to the caller in between, nothing replayed.

ACP (Agent Client Protocol v1) is newline-delimited JSON-RPC 2.0 on the agent's stdin and stdout. The caller sends a
request (``request``) and ``wait``s for its answer; every row the agent sends meanwhile (a ``session/update`` notification,
a ``session/request_permission`` request) goes to ``on_message`` in the order it came, and the caller answers a request
with ``reply``. A request sent from another thread while one is waited for (a supplement, ``_session/steering``) names a
queue its answer goes to (``request(..., answer=)``), handed over by the waiting thread as it reads. ``tick`` runs between rows and at least every ``POLL`` seconds, so a stop or a timeout is seen while the
agent is silent. Stdout lines that are no JSON object are counted (``invalid``) and dropped; stderr is read on a thread and
its last lines kept for a failure no answer explains.
"""
from __future__ import annotations

import contextlib
import queue
import re

from covey.core.stdio_process import JsonRpcProcess

POLL = 0.2
STDERR_KEPT = 30
STDERR_CHARS = 300


class AcpError(Exception):
    """The agent answered a request with an error, or the connection ended: ``code`` is the JSON-RPC error code (None when
    there was no answer), ``data`` what it attached."""

    def __init__(self, message, code=None, data=None):
        super().__init__(message)
        self.code, self.data = code, data


class Closed(AcpError):
    """The agent's stdout ended before the answer came."""


class Connection(JsonRpcProcess):
    """The agent's process (core/stdio_process.py JsonRpcProcess): every row it sends queued in ``rows`` for ``wait``, its
    stderr's last lines (but those ``ignore`` matches) kept for ``said``."""
    STDERR_KEPT = STDERR_KEPT

    def __init__(self, argv, *, cwd, env, ctx=None, ignore=()):
        self.open(argv, cwd=cwd, env=env, ctx=ctx)
        self.rows = queue.Queue()
        self.answers = {}  # id -> the queue the answer of a request sent beside the waited one goes to
        self.ignore = [re.compile(each) for each in ignore]
        self.start()

    def received(self, row):
        self.rows.put(row)

    def ended(self):
        self.rows.put(None)
        for rid in list(self.answers):  # No answer comes any more: a request sent beside the waited one is not waited for.
            waiting = self.answers.pop(rid, None)
            if waiting is not None:
                waiting.put(None)

    def keep_stderr(self, line):
        line = line.strip()
        if line and not any(each.search(line) for each in self.ignore):
            return line[:STDERR_CHARS]
        return None

    def write_failed(self):
        return Closed("ACP agent 的输入已关闭")

    def request(self, method, params=None, *, answer=None) -> int:
        """Send a request; its id, for ``wait`` (or, with ``answer``, the queue its answer row is put in)."""
        rid = self.next_id()
        if answer is not None:
            self.answers[rid] = answer
        try:
            self.send(self.row(id=rid, method=method, params=params or {}))
        except Exception:
            self.answers.pop(rid, None)
            raise
        return rid

    def wait(self, rid, on_message, tick=None):
        """The result of request ``rid``; ``AcpError`` for its error answer, ``Closed`` when the agent's output ends first."""
        while True:
            try:
                row = self.rows.get(timeout=POLL)
            except queue.Empty:
                row = False
            if row is None:
                raise Closed("ACP agent 的输出已结束")
            if row is not False:
                if row.get("method"):
                    on_message(row)
                elif row.get("id") == rid:
                    error = row.get("error")
                    if isinstance(error, dict):
                        raise AcpError(str(error.get("message") or "ACP agent 返回错误"), error.get("code"), error.get("data"))
                    result = row.get("result")
                    return result if isinstance(result, dict) else {}
                elif row.get("id") in self.answers:
                    self.answers.pop(row["id"]).put(row)
            if tick is not None:
                tick()

    def said(self) -> str:
        """The agent's last stderr lines, for a failure no answer explains."""
        return " | ".join(list(self.stderr_tail)[-5:])

    def close(self) -> bool:
        """End the process: its input closed, a few seconds to leave by itself, then its whole group stopped and anything a
        command of it left in the group killed. Whether the process is gone."""
        gone = self.end(3)
        self.join_readers()
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            with contextlib.suppress(OSError, ValueError):
                stream.close()
        return gone
