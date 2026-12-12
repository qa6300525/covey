"""How a turn that a Harness ran in a process of its own ends, the same for every backend (agy, dsh, ACP, Codex).

What the exception that ended it means as (status, code) (``ended``): its owner's stop or its time limit (``stopped_by``),
raised as before under the old protocol, when the turn has no verified reply (``old_protocol``); its process failing
(``process_failure``); anything else (``broken``). Its process stopped if an exceptional exit left it running (``reap``)
and whether it is known gone (``cleaned_up``); the ``backend_failure`` event of a turn that did not complete
(``failure_data``); and what the Harness said of a failure, on its result (``with_said``). Standard library only.
"""
from __future__ import annotations

import dataclasses
import subprocess

from covey.core.process import GRACE, JobCancelled, stop_group

CANCELLED = ("cancelled", "cancelled")
TIMED_OUT = ("timed_out", "timeout")


def stopped(why=None):
    """(status, code) of a turn its owner stopped (``why`` None or "cancelled") or its time limit did ("timeout")."""
    return TIMED_OUT if why == "timeout" else CANCELLED


def stopped_by(exc, why=None):
    """(status, code) of a turn ``exc`` stopped: JobCancelled is a stop (``stopped(why)``: a backend that sent its own stop
    for the time limit says so), TimeoutExpired the time limit; None for any other exception."""
    if isinstance(exc, JobCancelled):
        return stopped(why)
    if isinstance(exc, subprocess.TimeoutExpired):
        return TIMED_OUT
    return None


def old_protocol(exc, label, timeout):
    """What a turn ``exc`` stopped raises under the old protocol (no verified reply, ``state.enabled`` false): the
    JobCancelled itself, its time limit as TimeoutExpired(``label``, ``timeout``)."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return subprocess.TimeoutExpired(label, timeout)
    return exc


def broken(state) -> str:
    """The code of a turn something unforeseen ended: storage_failed when saving its reply failed, else protocol_error."""
    return "storage_failed" if state.storage_failed else "protocol_error"


def process_failure(rc) -> str:
    """The code of a turn an OSError of its process ended: process_exit before its exit code was read (``rc`` None),
    transport_error after."""
    return "process_exit" if rc is None else "transport_error"


def ended(exc, state, status, *, rc=None, label="", timeout=0, why=None):
    """(status, code) of a turn ``exc`` ended, ``status`` what it had come to: a stop or its time limit (``stopped_by``,
    raised as ``old_protocol`` says under the old protocol), an OSError of its process (``process_failure``) or anything
    else (``broken``), the last two leaving ``status`` as it was."""
    stop = stopped_by(exc, why)
    if stop is not None:
        if not state.enabled:
            legacy = old_protocol(exc, label, timeout)
            if legacy is exc:
                raise exc
            raise legacy from None
        return stop
    if isinstance(exc, OSError):
        return status, process_failure(rc)
    return status, broken(state)


def reap(process, grace=GRACE) -> bool:
    """Stop ``process`` (the turn's, None before one started) and its group when an exceptional exit left it running;
    whether it had to be."""
    if process is not None and process.poll() is None:
        stop_group(process, grace)
        return True
    return False


def cleaned_up(process, rc, forced) -> bool:
    """Whether the turn's process is known gone as the turn ends: not stopped by ``reap`` (``forced``), its exit code
    read, and the one its reader saw (``rc``; None when it saw none)."""
    observed = process.poll() if process is not None else None
    return not forced and type(observed) is int and (rc is None or observed == rc)


def failure_data(status, code, stage="turn", *, rc=None, stderr=(), **details) -> dict:
    """The ``backend_failure`` event's data (core/protocol.py) of a turn that did not complete: its status and code, the
    stage it failed in, ``details`` (what its transport knew), its exit code (``rc``, unless ``details`` has the
    process's) and its last stderr lines."""
    data = {"status": status, "code": code, "stage": stage, **details}
    if "process_exit_code" not in data and type(rc) is int:
        data["exit_code"] = rc
    data["stderr"] = list(stderr)
    return data


def with_said(result, said="", detail=""):
    """``result`` of a failed turn with what its Harness said of the failure (``backend_said``) and the detail its card
    shows (``detail``, else the result's own); as it is for a turn that did not fail, or with neither to add."""
    if not result.is_error or not (said or detail):
        return result
    return dataclasses.replace(result, failure_detail=detail or result.failure_detail,
                               backend_said=said or result.backend_said)
