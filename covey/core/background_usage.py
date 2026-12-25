"""Private counts for project sorting and council calls that have no ordinary job record."""
from __future__ import annotations

import contextlib
import contextvars
import json
import time
from pathlib import Path

from covey.core.logs import append_private_text

FILE = "background-usage.jsonl"
_active = contextvars.ContextVar("background_usage", default=None)


def _count(*values):
    return next((n for n in values if type(n) is int and n >= 0), None)


def _buckets(raw, wire):
    """Return inclusive input, read, write, output. Null aliases do not hide known counts."""
    inp = _count(raw.get("input_tokens"), raw.get("prompt_tokens"))
    out = _count(raw.get("output_tokens"), raw.get("completion_tokens"))
    details = (raw.get("input_tokens_details"), raw.get("prompt_tokens_details"))
    read = _count(raw.get("cache_read_tokens"), raw.get("cache_read_input_tokens"), raw.get("cached_input_tokens"),
                  *(d.get("cached_tokens") for d in details if isinstance(d, dict)))
    write = _count(raw.get("cache_write_tokens"), raw.get("cache_creation_input_tokens"))
    if wire in ("claude", "agy") and inp is not None:
        inp += (read or 0) + (write or 0)
    return dict(input_tokens=inp, cache_read_tokens=read, cache_write_tokens=write, output_tokens=out)


class Meter:
    def __init__(self, caller, backend, model):
        self.started = time.monotonic()
        self.row = dict(caller=caller, backend=backend, model=str(model or "")[:200],
                        status="failed", **_buckets({}, ""))

    def report(self, raw, wire="normalized"):
        if isinstance(raw, dict):
            self.row.update((k, v) for k, v in _buckets(raw, wire).items() if v is not None)

    def envelope(self, raw):
        """Claude's JSON result. The native CLI and gateway record before wrapping their text."""
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            return
        if isinstance(data, dict) and isinstance(data.get("usage"), dict):
            self.report(data["usage"], "claude")

    def finish(self, state):
        if not state:
            return
        self.row.update(at=time.time(), elapsed_ms=round((time.monotonic() - self.started) * 1000),
                        unreported=any(self.row[k] is None for k in ("input_tokens", "output_tokens")))
        try:
            append_private_text(Path(state) / FILE, json.dumps(self.row, ensure_ascii=False, separators=(",", ":")) + "\n")
        except (TypeError, OSError, ValueError):
            pass  # The log must not interrupt a call or expose a response.


@contextlib.contextmanager
def call(state, caller, backend, model):
    meter = Meter(caller, backend, model)
    token = _active.set(meter)
    try:
        yield meter
    finally:
        _active.reset(token)
        meter.finish(state)


def observe(payload, wire, *, backend="", model=""):
    """Used before the one-shot adapters discard the response envelope. Off outside a measured call."""
    meter = _active.get()
    if meter is None:
        return
    if backend and backend != meter.row["backend"]:
        meter.row["backend"] = backend
        meter.row["model"] = ""  # The old route's model says nothing about a native default.
    if model:
        meter.row["model"] = str(model)[:200]
    if isinstance(payload, dict):
        meter.report(payload.get("usage"), wire)


def observe_rows(rows, backend, model):
    if _active.get() is None:
        return
    observe(None, backend, backend=backend, model=model)
    for row in rows:
        if not isinstance(row, dict):
            continue
        if backend == "agy" and row.get("event") == "result":
            observe(row.get("result"), backend)
        elif backend == "codex" and row.get("type") == "turn.completed":
            observe(row, backend)


def entries(state, since, now):
    if not state:
        return
    try:
        with (Path(state) / FILE).open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(row, dict) and type(row.get("at")) in (int, float)
                        and since <= row["at"] <= now and isinstance(row.get("backend"), str)
                        and row.get("caller") in ("project_tidy", "model_council")):
                    yield row
    except OSError:
        return
