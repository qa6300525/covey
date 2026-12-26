"""Sessions: one Harness's native-session pointer of a topic.

A topic remembers the native session its Harness last ran in (``ctx.session_path``).
A job captures the pointer before it runs, records the session the backend reported
afterwards (compare-and-set, so a concurrent /new wins), and claims every native
session it saw until the result is settled; a blocked session is never resumed.

A native session keeps the system prompt (Claude) or developer instructions (Codex)
of its first invocation; later ones are not applied. Sessions that started with the
bridge rules there are marked per (Harness, session ID) in ``system-rules-sessions/``
of the state directory, which releases before the mark never touch; an unmarked,
unreadable or lost mark means the rules must travel in the message.
"""

from __future__ import annotations

import dataclasses
import logging
import hashlib
import json
from pathlib import Path

from covey.core.harness import BridgeContext, backend_capabilities
from covey.core.jobs import RECALLED
from covey.core.look import OWNER_STOPS
from covey.core.session_guard import claim_native_session, finish_native_session, session_is_blocked
from covey.core.state import read_json, utc_now_iso, write_json
from covey.core.logs import append_private_text
from covey.core.session_state import capture_session_state, compare_and_set_session
from covey.core.session_state import read_session_id as state_read_session_id

SYSTEM_RULES_DIR = "system-rules-sessions"
# A turn ended by these keeps its native session where the Harness can resume it (``resume_interrupted``): the owner's
# own stops (a recall is not one: its message is gone) and the failures below, which say nothing of the session.
KEPT_STOPS = OWNER_STOPS - {RECALLED}
KEPT_FAILURES = frozenset({"claude_compaction_timeout", "rate_limited", "server_fault"})


def _rules_mark(ctx, backend: str, sid: str) -> Path:
    folder = Path(ctx.state_dir) / SYSTEM_RULES_DIR
    if folder.is_symlink():
        raise ValueError("会话规则标记目录无效")
    return folder / (hashlib.sha256(json.dumps([backend, sid]).encode()).hexdigest() + ".json")


def started_with_system_rules(ctx, backend: str, sid: str | None) -> bool:
    """The session started with the bridge rules at system level; anything unreadable is False."""
    if not sid:
        return False
    try:
        saved = read_json(_rules_mark(ctx, backend, sid))
        return isinstance(saved, dict) and saved.get("backend") == backend and saved.get("session_id") == sid
    except (OSError, ValueError):
        return False


def pinned_system_rules(ctx, backend: str, sid: str | None) -> str | None:
    """The exact system-level rules text ``sid`` was pinned to when started (or backfilled); None when unmarked,
    unpinned (a v1 mark without ``rules_text``), or unreadable."""
    if not sid:
        return None
    try:
        saved = read_json(_rules_mark(ctx, backend, sid))
    except (OSError, ValueError):
        return None
    if not (isinstance(saved, dict) and saved.get("backend") == backend and saved.get("session_id") == sid):
        return None
    text = saved.get("rules_text")
    return text if isinstance(text, str) and text else None


def mark_system_rules(ctx, backend: str, sid: str, rules_text: str = "") -> None:
    path = _rules_mark(ctx, backend, sid)
    if not path.is_file():
        payload: dict[str, object] = {"version": 1, "backend": backend, "session_id": sid, "marked_at": utc_now_iso()}
        if rules_text:
            payload["rules_text"] = rules_text
        write_json(path, payload)
        return
    if not rules_text:
        return
    try:
        saved = read_json(path)
    except (OSError, ValueError):
        return
    if not (isinstance(saved, dict) and saved.get("backend") == backend and saved.get("session_id") == sid):
        return
    if not (isinstance(saved.get("rules_text"), str) and saved["rules_text"]):
        write_json(path, {**saved, "rules_text": rules_text})


def session_model_path(session_path: Path) -> Path:
    """Sidecar file recording which model created/owns the session stored in ``session_path``."""
    path = Path(session_path)
    return path.with_name(path.name + ".model")


def write_session_model(session_path: Path, session_id: str, model: str) -> None:
    """Record ``model`` as the owner of ``session_id`` next to ``session_path`` (best-effort)."""
    if not session_id or not model:
        return
    try:
        write_json(session_model_path(session_path), {"session_id": str(session_id), "model": str(model)})
    except OSError:
        pass


def read_session_model(session_path: Path, session_id: str | None) -> str:
    """Return the model recorded for ``session_id`` beside ``session_path``, or '' when unknown/mismatched."""
    if not session_id:
        return ""
    try:
        data = json.loads(session_model_path(session_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return ""
    if isinstance(data, dict) and data.get("session_id") == session_id:
        return str(data.get("model") or "")
    return ""


class Sessions:
    """- ``harness``: whose session pattern and name the pointers use.
    - ``runtime``: the process-wide session lock and the log."""

    def __init__(self, harness, *, runtime) -> None:
        self.harness = harness
        self.runtime = runtime

    def read_session_id(self, path: Path) -> str | None:
        return state_read_session_id(path, self.harness.spec.session_pattern)

    def capture_session(self, ctx: BridgeContext) -> tuple[int, str | None]:
        with self.runtime.session_lock:
            for _ in range(3):
                revision, sid = capture_session_state(ctx.session_path, self.harness.spec.session_pattern)
                if not sid or not session_is_blocked(ctx, self.harness.spec.name, sid):
                    return revision, sid
                # Clear only this unchanged pointer, not a concurrent /new choice.
                compare_and_set_session(ctx.session_path, self.harness.spec.session_pattern, revision, sid, None)
            raise ValueError("会话状态正在变化，请稍后重试")

    def clear_session(self, ctx: BridgeContext, revision: int, session_id: str | None) -> bool:
        """Drop the topic's session pointer when it is still ``session_id`` at ``revision`` (the caller holds the
        runtime's session lock): the next turn starts a new session. Whether it was cleared."""
        return compare_and_set_session(ctx.session_path, self.harness.spec.session_pattern, revision, session_id, None)

    def append_session_index(self, ctx: BridgeContext, session_id: str) -> None:
        if not ctx.workspace_name or not session_id:
            return
        record = {
            "time": utc_now_iso(),
            "backend": self.harness.spec.name,
            "session_id": session_id,
            "workspace_id": ctx.workspace_name,
            "topic_id": ctx.topic_id,
            "root_id": ctx.reply_to_message_id,
            "workdir": str(ctx.workdir),
        }
        append_private_text(ctx.state_dir / "session_index.jsonl", json.dumps(record, ensure_ascii=False) + "\n")

    def record_session_from_worker(
        self,
        ctx: BridgeContext,
        old_session_id: str | None,
        new_session_id: str | None,
        revision: int,
    ) -> None:
        if not new_session_id:
            return
        with self.runtime.session_lock:
            if not compare_and_set_session(ctx.session_path, self.harness.spec.session_pattern,
                                           revision, old_session_id, new_session_id):
                return
            write_session_model(ctx.session_path, new_session_id, str(ctx.model or ""))
            self.runtime.log(f"recorded {self.harness.spec.name} session {new_session_id}")
        self.append_session_index(ctx, new_session_id)

    def finalize_session_from_worker(self, ctx, job, old_sid, new_sid, revision, *, allow_resume, clear_pointer=True):
        claims = job.native_session_claims
        if new_sid and new_sid not in claims:
            if not self.harness.spec.session_pattern.fullmatch(new_sid):
                return False
            claim_native_session(ctx, self.harness.spec.name, new_sid, job.bridge_run_id)
            claims.add(new_sid)
            job.native_session_claims = claims
        # One verified root cannot authorize releasing several native identities.
        # Keep every claim blocked rather than partially unlinking a group.
        multiple_roots = allow_resume and len(claims) > 1
        protected = not multiple_roots
        for sid in sorted(claims):
            try:
                confirmed = finish_native_session(ctx, self.harness.spec.name, sid, job.bridge_run_id,
                                                  allow_resume and not multiple_roots)
            except Exception as exc:  # Unknown protection status must still seal every claim and clear the pointer.
                logging.getLogger(__name__).warning("native session protection failed: %s", type(exc).__name__)
                confirmed = False
            protected = protected and confirmed
        dropped_dirty = bool(getattr(job, "session_dropped", False) and not getattr(job, "session_dropped_untouched", False))
        if (not allow_resume or not protected) and clear_pointer and (claims or dropped_dirty):
            # The native identity remains blocked even if /new changed this pointer.
            compare_and_set_session(ctx.session_path, self.harness.spec.session_pattern, revision, old_sid, None)
        return protected

    def keeps(self, ctx, job, outcome, old_sid, new_sid) -> bool:
        """Whether the turn's one native session stays resumable although the turn did not complete: the owner stopped
        it (not by a recall) or a recoverable backend failure ended it (``KEPT_FAILURES``), on a Harness that
        resumes such a session (``resume_interrupted``); never after a SIGTERM to the task runner, a paused native
        question, a policy stop, or with more than one root session."""
        try:
            if not backend_capabilities(getattr(self.harness, "backend", None), ctx).resume_interrupted:
                return False
        except Exception as exc:  # a Harness that cannot say keeps nothing
            logging.getLogger(__name__).warning("backend resume capabilities failed: %s", type(exc).__name__)
            return False
        if job.interrupted or job.native_question_deferred:
            return False
        if outcome is not None and outcome.policy_event is not None:
            return False
        if job.cancel_event.is_set():
            if job.cancel_requested_by not in KEPT_STOPS:
                return False
        elif not (outcome is not None and outcome.status == "failed" and outcome.error_code in KEPT_FAILURES):
            return False
        if (outcome is not None and outcome.error_code == "claude_compaction_timeout"
                and not (outcome.cleanup_confirmed and outcome.identity_confirmed and outcome.protection_confirmed)):
            return False
        return len({sid for sid in (*job.native_session_claims, old_sid, new_sid) if sid}) == 1

    def keep_session_from_worker(self, ctx, job, old_sid, new_sid, revision) -> bool:
        """Release the guard of the turn's one native session (``keeps``) without a verified reply, and point the topic
        at it when the turn started it. Whether it was kept: when not, the caller blocks it as before."""
        entered_sid = None if getattr(job, "session_dropped", False) else old_sid
        roots = {sid for sid in (*job.native_session_claims, entered_sid, new_sid) if sid}
        if len(roots) != 1:
            return False
        sid = next(iter(roots))
        try:
            claims = job.native_session_claims
            if sid not in claims:
                if not self.harness.spec.session_pattern.fullmatch(sid):
                    return False
                claim_native_session(ctx, self.harness.spec.name, sid, job.bridge_run_id)
                claims.add(sid)
                job.native_session_claims = claims
            if not finish_native_session(ctx, self.harness.spec.name, sid, job.bridge_run_id, True):
                return False
            if sid != old_sid:
                job_model = str(getattr(job, "model", "") or "")
                record_ctx = dataclasses.replace(ctx, model=job_model) if job_model and job_model != ctx.model else ctx
                self.record_session_from_worker(record_ctx, old_sid, sid, revision)
        except Exception as exc:  # noqa: BLE001 - the caller blocks the session instead
            self.runtime.log(f"{self.harness.spec.name} session not kept: {type(exc).__name__}")
            return False
        self.runtime.log(f"kept {self.harness.spec.name} session {sid} after an unfinished turn")
        return True
