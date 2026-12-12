"""The butler's compaction requests: its next turn compacts its native session first.

A turn of the butler that ends past its ``compact_tokens`` records a request in the topic's
``compact-next.json`` (app/butler/butler.py compact_butler). The next turn, when it resumes the session, takes the
request (``turn_context``, in the task runner) and runs with ``compact_first``: a backend with the ``compaction``
capability compacts the session before the turn and shows it in 执行过程 (backends/claude/compaction.py). In older
releases a topic's finished card had a 📦 压缩上下文 button that recorded the same request; a request one left is
still taken by its topic's next turn.

The butler's own task runner marks its request ``idle`` (with the context's ``tokens`` and the
``threshold``): the Bridge compacts the session while the topic is idle (app/butler/idle_compaction.py), and a turn leaves
such a request to it. A turn still takes one that failed there (``failed``), and one whose context reached FALLBACK
times the threshold, so the context never grows on while the idle compaction keeps being stopped.

A request names the Harness and the session it was made for (``harness``, ``session_id``), as a 回退 marker does
(app/launch/rewind.py): after 🔁 换配置, the butler's own change of Harness, a new session or a switch back, the topic's
session is another one and the request is dropped, never taken by a session that has not grown (T1198's gap). One without
them (an older release's, or made while the topic had no session) is any session's, as before.
"""
from __future__ import annotations

import dataclasses
import time

from covey.core import gates
from covey.core.harness import backend_capabilities
from covey.core.jobs import upsert_job_record
from covey.core.locks import resource_lock
from covey.core.session_state import read_session_id
from covey.core.state import read_object, write_json

FLAG = "compact-next.json"
FAILS_FLAG = "compact-fails.json"
FALLBACK = 1.5  # A context this many times the threshold compacts before the next turn, idle or not.


def left_for_idle(request) -> bool:
    """Whether a turn leaves ``request`` to the idle compaction: marked ``idle``, not ``failed`` there, and its
    context under FALLBACK times its threshold."""
    tokens, threshold = request.get("tokens"), request.get("threshold")
    if not request.get("idle") or request.get("failed"):
        return False
    return not (type(tokens) is int and type(threshold) is int and threshold > 0 and tokens >= FALLBACK * threshold)


class Compaction:
    """One Harness's compaction requests.

    - ``harness``: whether its backend can compact (``HarnessCapabilities.compaction``).
    - ``runtime``: the log.
    """

    def __init__(self, harness, *, runtime) -> None:
        self.harness = harness
        self.runtime = runtime

    def supported(self, ctx):
        return gates.allows(backend_capabilities(self.harness.backend, ctx), gates.COMPACT, ctx)

    def auto_supported(self, ctx):
        return backend_capabilities(self.harness.backend, ctx).auto_compaction

    @staticmethod
    def path(ctx):
        return ctx.history_path.parent / FLAG

    def _pointer(self, ctx) -> str:
        """The topic's session on this Harness now ('' for none)."""
        spec = getattr(self.harness, "spec", None)
        if spec is None:
            return ""
        try:
            return read_session_id(ctx.session_path, spec.session_pattern) or ""
        except (OSError, ValueError, AttributeError, TypeError):
            return ""

    def stale(self, request, ctx, session_id=None) -> bool:
        """Whether ``request`` is another Harness's, or another session's than ``session_id`` (None: the topic's
        pointer now). One that names neither belongs to any."""
        harness = str(request.get("harness") or "")
        spec = getattr(self.harness, "spec", None)
        if harness and spec is not None and harness != spec.name:
            return True
        wanted = str(request.get("session_id") or "")
        return bool(wanted) and wanted != (self._pointer(ctx) if session_id is None else str(session_id or ""))

    def request(self, ctx, session_id=None):
        """The waiting request ({at, job_id, click, harness, session_id}) of this Harness's session (``session_id``,
        None: the topic's pointer now), or None."""
        value = read_object(self.path(ctx))
        return value if value.get("at") and not self.stale(value, ctx, session_id) else None

    def will_compact(self, ctx, session_id) -> bool:
        """Read-only peek: whether ``turn_context`` will take a waiting compaction request and set ``compact_first``
        for this turn (so ``_prompt`` sends full rules/memory on the compacting turn itself)."""
        if not session_id or not ctx.topic_id or not self.supported(ctx) or ctx.options.get("resume_at"):
            return False
        marker = read_object(ctx.history_path.parent / "rewind-next.json")
        if marker.get("token") and marker.get("session_id") == session_id and marker.get("keep"):
            return False
        request = self.request(ctx)
        return request is not None and not left_for_idle(request)

    def set_requested(self, ctx, job_id=0, **sizes):
        """Record the request; a repeated request keeps the first one's time. ``sizes``: the butler's
        ``tokens``, ``threshold`` and ``idle`` (app/butler/butler.py compact_butler), which a repeated request
        updates. The file's ``click`` (always "") is still written: an older release reads the same file."""
        path = self.path(ctx)
        spec = getattr(self.harness, "spec", None)
        stamp = {"harness": spec.name, "session_id": self._pointer(ctx)} if spec is not None else {}
        with resource_lock("record", path.absolute()):
            current = self.request(ctx)  # Another session's is replaced.
            if not current:
                write_json(path, {"at": time.time(), "job_id": job_id, "click": "", **stamp, **sizes}, ensure_ascii=False)
            elif sizes and any(current.get(key) != value for key, value in sizes.items()):
                write_json(path, {**current, **sizes}, ensure_ascii=False)
        self.runtime.log(f"compaction requested topic={ctx.topic_id[:12]} job=#{job_id}")

    def turn_context(self, ctx, job, session_id):
        """The run's context: with ``compact_first`` when a request waits and the turn resumes a session,
        whose request it then takes. A fresh or forked session has nothing to compact and leaves it."""
        if not session_id or not ctx.topic_id or not self.supported(ctx) or ctx.options.get("resume_at"):
            return ctx  # A turn after ↩️ 回退 (app/launch/rewind.py) leaves the request to the next.
        path = self.path(ctx)
        with resource_lock("record", path.absolute()):
            fails_file = path.parent / FAILS_FLAG
            fails_data = read_object(fails_file)
            if fails_data.get("count") and self.stale(fails_data, ctx, session_id):
                fails_file.unlink(missing_ok=True)
            found = read_object(path)
            if found.get("at") and self.stale(found, ctx, session_id):
                path.unlink(missing_ok=True)
                self.runtime.log(f"compaction dropped job=#{job.job_id} topic={ctx.topic_id[:12]}: the session changed")
                return ctx
            request = self.request(ctx, session_id)
            if request is None:
                return ctx
            if left_for_idle(request):
                self.runtime.log(f"compaction left for idle job=#{job.job_id} topic={ctx.topic_id[:12]}")
                return ctx
            path.unlink(missing_ok=True)
        upsert_job_record(ctx.state_dir, job.message_id, compaction_requested=request)
        self.runtime.log(f"compaction taken by job=#{job.job_id} topic={ctx.topic_id[:12]}")
        options = {**ctx.options, "compact_first": True}
        if isinstance(request.get("why"), str) and request["why"].strip():
            options["compact_why"] = request["why"].strip()  # What its step says instead of the card's arrangement.
        return dataclasses.replace(ctx, options=options)
