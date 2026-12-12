"""Lightweight per-model availability probing (gateway HTTP ping or minimal CLI turn) into core/model_health.py."""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request

from covey.core import agy_home, gateways, http_upstream, model_health
from covey.core.process_env import child_process_env

PROMPT = "Reply with the single word: ok"
DEFAULT_TIMEOUT = 35
GATEWAY_TIMEOUT = 20
MAX_BATCH = 8
_NO_REDIRECT = http_upstream.opener()

_REGION_RE = re.compile(r"region|country|territory|not available in your|unsupported location|geo.?block|ineligib", re.I)
_AUTH_RE = re.compile(r"authenticat|\bsign(ed)? ?in|\blog(ged)? ?in|unauthori[sz]ed|\b401\b|credential", re.I)
_LIMIT_RE = re.compile(
    r"\b429\b|rate.?limit|resource.?exhausted|too many requests|(?:model[_ ])?capacity[_ ]exhausted|no capacity available",
    re.I,
)
_QUOTA_RE = re.compile(
    r"quota|credits?\b.*(exhausted|insufficient|out)|out of credits|usage limit|exhausted your capacity",
    re.I,
)
_WINDOW_RE = re.compile(
    r"\b(?:reset|refresh)\w*\s+(?:after|in|at|on)\b|\btry again (?:in|after|at)\b|"
    r"\bretry (?:after|in)\b|per minute|\buntil\s+\d|\b[TR]PM\b",
    re.I,
)
_FAULT_CODES = re.compile(r"\b(?:UNAVAILABLE|INTERNAL|DEADLINE_EXCEEDED)\b|\(code 50[0234]\)")
_FAULT_RE = re.compile(
    r"\b50[0234] (?:internal|bad gateway|service unavailable|gateway time-?out)|overloaded|"
    r"high demand|temporarily unavailable|service unavailable|connection reset|\beconnreset\b|"
    r"broken pipe|unexpected eof|\bgoaway\b|i/o timeout|tls handshake timeout|deadline exceeded|"
    r"stream (?:error|closed|disconnected|ended)|network (?:issue|error)",
    re.I,
)
_SPENT_RE = re.compile(r"quota exceeded|billing details|insufficient_quota|upgrade to plus", re.I)
_POLICY_RE = re.compile(r"\binvalid prompt\b|flagged as potentially violating", re.I)
_MODEL_MISSING_RE = re.compile(r"model_not_found|model not found|does not exist|unknown model", re.I)


def _classify_text(harness: str, text: str, status_code: int | None = None, gateway=None) -> str:
    """Map probe output / HTTP status to a canonical error_code in model_health.FAILOVER_CODES or root_failed."""
    body = str(text or "")
    if harness == "agy":
        if _REGION_RE.search(body):
            return "region_blocked"
        if _AUTH_RE.search(body):
            return "authentication_error"
        if _LIMIT_RE.search(body):
            return "rate_limited"
        if _QUOTA_RE.search(body):
            return "rate_limited" if _WINDOW_RE.search(body) else "quota_exhausted"
        if _FAULT_CODES.search(body) or _FAULT_RE.search(body):
            return "server_fault"
        return "root_failed"
    if status_code == 429:
        return "quota_exhausted" if _SPENT_RE.search(body) else "rate_limited"
    if status_code == 401:
        return "authentication_error"
    if status_code == 403:
        if gateway is not None and gateway.quota_text(body):
            return "quota_exhausted"
        return "authentication_error"
    if status_code in (500, 502, 503, 504, 529):
        return "server_fault"
    if _SPENT_RE.search(body):
        return "quota_exhausted"
    if _AUTH_RE.search(body):
        return "authentication_error"
    if _POLICY_RE.search(body):
        return "policy_refusal"
    if _MODEL_MISSING_RE.search(body):
        return "model_unavailable"
    if _LIMIT_RE.search(body):
        return "rate_limited"
    if _FAULT_CODES.search(body) or _FAULT_RE.search(body):
        return "server_fault"
    return "root_failed"


def _probe_gateway(gateway, model: str, *, timeout: int = GATEWAY_TIMEOUT) -> tuple[bool, str]:
    """Direct 1-token Responses API probe against a configured model gateway (1-3s, no subprocess)."""
    try:
        key = gateways.api_key(gateway)
    except ValueError:
        return False, "authentication_error"
    if not key:
        return False, "authentication_error"
    bare = model[len(gateway.prefix):] if gateway.prefix and model.startswith(gateway.prefix) else model
    payload = json.dumps({
        "model": bare,
        "input": PROMPT,
        "max_output_tokens": 16,
    }).encode("utf-8")
    req = urllib.request.Request(
        gateway.url() + "/v1/responses",
        data=payload,
        method="POST",
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            **gateway.header_dict(),
        },
    )
    try:
        with _NO_REDIRECT.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            body = resp.read(64 * 1024).decode("utf-8", "replace")
            if 200 <= status < 300:
                return True, ""
            return False, _classify_text("codex", body, status_code=status, gateway=gateway)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(64 * 1024).decode("utf-8", "replace")
        except OSError:
            body = ""
        code = _classify_text("codex", body, status_code=exc.code, gateway=gateway)
        return False, code if code != "root_failed" else "server_fault"
    except (OSError, TimeoutError, urllib.error.URLError):
        return False, "server_fault"


def _run_cli(argv: list[str], *, harness: str, env: dict, cwd: Path, timeout: int) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "server_fault"
    except OSError:
        return False, "root_failed"
    output = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
    if proc.returncode == 0 and str(proc.stdout or "").strip():
        return True, ""
    code = _classify_text(harness, output)
    return False, code


def _executable(topics, harness: str, env: dict) -> tuple[str, Path]:
    app = getattr(topics, "apps", {}).get(harness)
    ctx = getattr(getattr(app, "harness", None), "context", None)
    cmd = list(getattr(ctx, "backend_cmd", None) or [harness])
    exe = shutil.which(cmd[0], path=env.get("PATH")) or ""
    workdir = Path(getattr(ctx, "default_workdir", None) or getattr(ctx, "workdir", None) or Path.cwd())
    if not workdir.is_dir():
        workdir = Path.cwd()
    return exe, workdir


def probe_one(topics, state_dir, harness: str, model: str, *, timeout: int = DEFAULT_TIMEOUT) -> dict:
    """Run one lightweight availability probe for ``(harness, model)`` and record the result in model_health."""
    state = Path(state_dir)
    started = time.monotonic()
    harness = str(harness or "").strip().lower()
    model = str(model or "").strip()
    if not harness or not model:
        raise ValueError("需要指定 harness 和 model")

    ok = False
    error = "root_failed"

    gateway = gateways.for_model(harness, model) if harness in ("codex", "pi") else None
    if gateway is not None:
        ok, error = _probe_gateway(gateway, model, timeout=min(timeout, GATEWAY_TIMEOUT))
    else:
        app = getattr(topics, "apps", {}).get(harness)
        harness_obj = getattr(app, "harness", None)
        backend = getattr(harness_obj, "backend", None)
        ctx = getattr(harness_obj, "context", None)
        probe_fn = getattr(backend, "probe_model", None)
        custom = probe_fn(ctx, model, timeout=timeout) if callable(probe_fn) and ctx is not None else None
        if custom is not None:
            ok, error = bool(custom[0]), "" if custom[0] else str(custom[1] or "root_failed")
        else:
            base_env = child_process_env(Path.cwd())
            exe, workdir = _executable(topics, harness, base_env)
            env = child_process_env(workdir)
            if not exe:
                ok, error = False, "root_failed"
            elif harness == "agy":
                if not agy_home.signed_in(env):
                    ok, error = False, "authentication_error"
                else:
                    with agy_home.ScratchHome(state / "tmp", env) as home:
                        ok, error = _run_cli(
                            [exe, "-p", PROMPT, "--output-format", "text", "--disable-slash-commands", "--model", model],
                            harness="agy",
                            env={**env, "HOME": str(home)},
                            cwd=workdir,
                            timeout=timeout,
                        )
            elif harness == "codex":
                ok, error = _run_cli(
                    [exe, "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-m", model, PROMPT],
                    harness="codex",
                    env=env,
                    cwd=workdir,
                    timeout=timeout,
                )
            elif harness == "claude":
                ok, error = _run_cli(
                    [exe, "-p", PROMPT, "--output-format", "text", "--no-session-persistence", "--model", model],
                    harness="claude",
                    env=env,
                    cwd=workdir,
                    timeout=timeout,
                )
            else:
                ok, error = False, "root_failed"

    elapsed_ms = int(round((time.monotonic() - started) * 1000))
    row = model_health.observe(
        state,
        harness,
        model,
        status="responded" if ok else "failed",
        error="" if ok else error,
        cooldown=not ok,
    )
    info = model_health.badge_from_state(model_health.evaluate(row))
    return {
        "ok": ok,
        "harness": harness,
        "model": model,
        "error": "" if ok else error,
        "elapsed_ms": elapsed_ms,
        "badge": info,
    }


def probe_many(topics, state_dir, targets: list[tuple[str, str]], *, max_workers: int = 4, timeout: int = DEFAULT_TIMEOUT) -> list[dict]:
    """Probe up to ``MAX_BATCH`` ``(harness, model)`` pairs concurrently, returning results in target order."""
    deduped: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for h, m in targets:
        pair = (str(h or "").strip().lower(), str(m or "").strip())
        if pair[0] and pair[1] and pair not in seen:
            seen.add(pair)
            deduped.append(pair)
        if len(deduped) >= MAX_BATCH:
            break
    if not deduped:
        return []
    if len(deduped) == 1:
        return [probe_one(topics, state_dir, deduped[0][0], deduped[0][1], timeout=timeout)]
    results: dict[tuple[str, str], dict] = {}
    with ThreadPoolExecutor(max_workers=min(max_workers, len(deduped))) as pool:
        futures = {pool.submit(probe_one, topics, state_dir, h, m, timeout=timeout): (h, m) for h, m in deduped}
        for fut in as_completed(futures):
            pair = futures[fut]
            try:
                results[pair] = fut.result()
            except Exception as exc:  # isolate probe failures per model
                logging.getLogger(__name__).warning("model probe worker failed: %s", type(exc).__name__)
                results[pair] = {
                    "ok": False,
                    "harness": pair[0],
                    "model": pair[1],
                    "error": "root_failed",
                    "elapsed_ms": 0,
                    "badge": model_health.badge(state_dir, pair[0], pair[1]),
                    "exception": type(exc).__name__,
                }
    return [results[pair] for pair in deduped]
