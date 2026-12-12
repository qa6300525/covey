"""The butler's idle compaction runner (app/butler/idle_compaction.py): ``bin/covey_runner.py --compact-only``.

No job, no card: the Bridge rebuilt from the finished turn's handoff in ``compacting.json`` (the same arguments,
gateway and credentials), the backend's ``compact_session`` on the topic's session as its pointer names it now (the
session keeps its ID), then the request settled under its record lock: ``compacted.json`` in the topic's directory
when it compacted, else the request back (``failed`` unless it was stopped). SIGTERM stops it, as 停止 stops a turn.
Only app/turns/runner.py imports this module.
"""
from __future__ import annotations

import dataclasses
import signal
import sys
import threading
import time
import traceback
from pathlib import Path

from covey.app import runner_ipc
from covey.app.turns import runner_spawn
from covey.app.memory import rules_sent
from covey.app.butler import idle_compaction as idle
from covey.app.butler.butler import COMPACT_INSTRUCTIONS, RELEASE
from covey.app.unified import UnifiedBridgeApp
from covey.core import gates
from covey.core.harness import RunCallbacks, RunInputs, RunRequest, backend_capabilities
from covey.core.butler import mcp_config
from covey.core.jobs import context_for_job, job_key
from covey.core.locks import resource_lock
from covey.core.process import JobCancelled, process_identity
from covey.core.state import read_object, write_json
from covey.core.text import cut, error_reason, redact
from covey.core.topics import topic_file

def compact_main(directory) -> int:
    """The compaction runner (bin/covey_runner.py --compact-only): compact the session of the turn in
    ``compacting.json`` and settle its request. Its exit status is one of idle.OUTCOMES."""
    cancel = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: cancel.set())
    mark = Path(directory).absolute() / idle.MARK
    marker = read_object(mark)
    handoff = marker.get("handoff") or {}
    request_path = Path(marker.get("request_path") or "")
    if not marker.get("request_path"):
        return idle.NOTHING
    outcome, session, log, error_detail = idle.NOTHING, "", print, ""
    req_meta = marker.get("request") if isinstance(marker.get("request"), dict) else {}
    harness = str(handoff.get("harness") or "")
    if not harness:
        harness = str(req_meta.get("harness") or "")
    try:
        gateway = UnifiedBridgeApp(script_path=Path(handoff["script_path"]), task_runner=True)
        gateway.runtime.runner = runner_ipc.RunnerLink(mark.parent)  # In a runner: no job starts here.
        log = gateway.runtime.log
        gateway.build_context(gateway.build_parser().parse_args(handoff["argv"]))
        gateway.runtime.owner_open_id = handoff.get("owner") or None
        app = gateway.apps[handoff["harness"]]
        job = runner_spawn.load_job(handoff["job"])
        if not job.result_backend:
            job.result_backend = handoff["harness"]
        target = context_for_job(app.harness.context, job)
        session = app.sessions.read_session_id(target.session_path) or ""
        if target.device:
            session = ""  # On a device: its session file is not here, and its process has no pid (``observe``).
        if cancel.is_set():
            outcome = idle.CANCELLED
        elif session:
            tools = {}
            if getattr(app.backend, "compact_with_tools", False) is True:
                # The turn's own MCP servers (app/butler/butler.py butler_turn): the compaction's request then starts with the
                # turn's prompt, tools and all, and reads it from the cache (backends/agy/compaction.py).
                tools = {"mcp_config": mcp_config(RELEASE, target.state_dir, job_key(job.message_id, job.job_id),
                                                  sys.executable)}
            target = dataclasses.replace(target, options={**target.options, "compact_first": True,
                                                          "compact_instructions": COMPACT_INSTRUCTIONS, **tools})

            def observe(process):
                if process is not None:
                    with resource_lock("record", request_path):
                        current = read_object(mark)
                        if current.get("started_at") == marker.get("started_at"):
                            write_json(mark, {**current, "claude": process_identity(process.pid)}, ensure_ascii=False)
            log(f"idle compaction topic={job.topic_id[:12]} session={session}")
            # The rules at the system level as the turn has them (app/memory/rules_sent.py): Claude Code renders the session's
            # system prompt again from this process's, while a Harness that reads them again at every turn (agy, dsh) keeps the
            # session's pinned text so the compaction request reads the turn's prompt from cache instead of missing or splitting
            # the cache track. Without rules on Claude Code the session would lose its rules: the request goes back and the next
            # turn compacts first, with its own.
            caps = backend_capabilities(app.backend, target)
            rules = ""
            if gates.value(caps, "system_rules") and rules_sent.enabled():
                rules = (rules_sent.pinned_text(target, job, rules_sent.entry(target, job, session))
                         if rules_sent.refresh_of(caps) == rules_sent.REREAD else "")
                if not rules:
                    rules = app.runs.bridge_rules(target, job, system=True)
            done = app.backend.compact_session(RunRequest(target, "", session, callbacks=RunCallbacks(process=observe),
                                                          inputs=RunInputs(cancel), instructions=rules))
            outcome = idle.DONE if done else idle.CANCELLED if cancel.is_set() else idle.NOT_DONE
            if outcome == idle.NOT_DONE:
                error_detail = "compact_session returned False"
    except JobCancelled:
        outcome = idle.CANCELLED
    except Exception as exc:  # noqa: BLE001 - the request goes back, failed: the next turn compacts first
        error_detail = error_reason(exc, 300)
        tail = [cut(redact(line), 240, strip=True) for line in traceback.format_exc().splitlines() if line.strip()][-6:]
        log(f"idle compaction failed: {error_detail}" + (f" | trace: {' / '.join(tail)}" if tail else ""))
        outcome = idle.NOT_DONE
    paused_count = 0
    tracked_session = session or str(req_meta.get("session_id") or "")
    with resource_lock("record", request_path):
        if outcome == idle.DONE:
            topic = str(marker.get("topic_id") or "")
            write_json(topic_file(state_of(mark), topic).parent / idle.COMPACTED,
                       {"at": time.time(), "session_id": session, "job": marker.get("job")}, ensure_ascii=False)
            idle.clear_failures(request_path)
        elif outcome == idle.NOT_DONE:
            paused_count = idle.record_failure(request_path, harness, tracked_session,
                                               error=error_detail, started_at=marker.get("started_at"))
        if read_object(mark).get("started_at") == marker.get("started_at"):
            mark.unlink(missing_ok=True)
            if outcome != idle.DONE:
                idle.put_back(request_path, marker.get("request"), failed=outcome == idle.NOT_DONE)
    if paused_count >= idle.MAX_FAILS:
        log(f"idle compaction paused topic={str(marker.get('topic_id') or '')[:12]} session={tracked_session} "
            f"failures={paused_count}: {error_detail}")
    log(f"idle compaction {idle.OUTCOMES[outcome]} session={session}")
    return outcome


def state_of(mark: Path) -> Path:
    """<state>/main-thread/compacting/<topic>/compacting.json -> <state>."""
    return mark.parents[len(idle.DIR.parts) + 1]
