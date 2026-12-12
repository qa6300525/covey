"""The bot's Feishu slash commands (/usage, /board, /proxy, /settings), synced as the bot through the official API (no browser).

Feishu exposes slash commands over OpenAPI (``application/v7/app_slash_commands``) using the bot's own
``application:app_slash_command:read`` and ``application:app_slash_command:write`` scopes — no developer
console login, no headless Chromium and no version publish. ``sync`` lists the app's current commands,
creates or updates only Covey's missing or changed ones (``--force`` keeps an existing ``command_id``),
and never removes other commands on the app.
"""
from __future__ import annotations

import subprocess
import time

from covey.core import app_manifest
from covey.core.text import cut
from covey.feishu.app_config import ApiError
from covey.feishu.transport import CliFailed, cli_json, lark_argv, last_json

TIMEOUT = 30
CREATE_STEP_SECONDS = 1.1  # Space creates across Feishu's 1-second create_time resolution so order stays exact.
UNSUPPORTED_HINTS = ("unknown command", "unknown flag", "unknown shorthand")
_TRANSIENT_CODES = frozenset({
    401, 403, 408, 429,
    20026, 20037, 20050, 20064, 20073,
    230020, 230027, 230429,
    99991400, 99991661, 99991662, 99991663, 99991668, 99991671,
    99991672, 99991673, 99991676, 99991677, 99991679,
})
_TRANSIENT_TYPES = frozenset({"auth", "authentication", "authorization", "permission", "rate_limit", "network"})
_TRANSIENT_SUBTYPES = frozenset({"app_scope_not_applied", "rate_limit", "rate_limited"})
_PERMANENT_SUBTYPES = frozenset({"invalid_content", "invalid_param", "message_too_large"})


def _as_int(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def is_permanent_rejection(exc: ApiError) -> bool:
    """Whether ``exc`` is a per-item permanent 4xx rejection (such as Feishu sensitive-word 40000030) that retrying
    the same spec unchanged can never fix. Auth, scope, rate-limit, timeout and 5xx errors stay retryable."""
    if exc.scope:
        return False
    err_type = exc.error_type.strip().lower()
    subtype = exc.subtype.strip().lower()
    if err_type in _TRANSIENT_TYPES or subtype in _TRANSIENT_SUBTYPES:
        return False
    status = _as_int(exc.status_code)
    code = _as_int(exc.code)
    if status in (401, 403, 408, 429) or (status is not None and status >= 500):
        return False
    if code in _TRANSIENT_CODES or (code is not None and 500 <= code < 600):
        return False
    if code is not None and (40000000 <= code < 40001000 or code == 230028 or 400 <= code < 500):
        return True
    if status is not None and 400 <= status < 500:
        return True
    return err_type == "validation" or subtype in _PERMANENT_SUBTYPES


class UnsupportedError(RuntimeError):
    """This lark-cli binary does not provide ``application +slash-command-*`` yet."""


def _run_json(argv, *, runner=None):
    """Run one lark-cli slash-command shortcut and return its ``data`` dict."""
    try:
        payload = cli_json(argv, timeout=TIMEOUT, runner=runner or subprocess.run, expect=dict)
    except CliFailed as exc:
        payload = last_json(exc.proc.stdout) or last_json(exc.proc.stderr)
        if not payload:
            combined = f"{exc.proc.stderr or ''} {exc.proc.stdout or ''}".lower()
            if any(hint in combined for hint in UNSUPPORTED_HINTS):
                raise UnsupportedError(exc.reason()) from None
            raise
    if payload.get("ok") is False or payload.get("code") not in (None, 0):
        error = payload.get("error") if isinstance(payload.get("error"), dict) else payload
        msg = error.get("message")
        if not msg:
            msg = error.get("msg")
        raw_status = error.get("status_code")
        if raw_status is None:
            raw_status = error.get("status")
        raise ApiError(
            error.get("code"),
            str(msg or ""),
            status_code=raw_status,
            error_type=str(error.get("type") or ""),
            subtype=str(error.get("subtype") or ""),
        )
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def list_commands(profile, *, runner=None):
    """The app's registered slash commands (list of dicts) via ``lark-cli application +slash-command-list``."""
    argv = lark_argv(profile, "application", "+slash-command-list", "--as", "bot", "--format", "json")
    data = _run_json(argv, runner=runner)
    return [item for item in (data.get("items") or []) if isinstance(item, dict)]


def icon_of(item):
    """An existing slash-command item's icon_key (handles both nested ``icon.icon_key`` and flat ``icon_key``)."""
    icon = item.get("icon")
    if isinstance(icon, dict) and icon.get("icon_key"):
        return str(icon["icon_key"])
    return str(item.get("icon_key") or "")


def matches(item, spec):
    """Whether an online slash-command item already matches ``spec`` (no write call needed)."""
    if str(item.get("command") or "") != spec.command:
        return False
    desc = item.get("description") if isinstance(item.get("description"), dict) else {}
    if str(desc.get("default_value") or "") != spec.description:
        return False
    i18n = desc.get("i18n") if isinstance(desc.get("i18n"), dict) else {}
    if str(i18n.get("zh_cn") or "") != spec.description:
        return False
    if spec.en_description and str(i18n.get("en_us") or "") != spec.en_description:
        return False
    return (icon_of(item) or app_manifest.SLASH_ICON) == spec.icon_key


def upsert_command(profile, spec, *, runner=None):
    """Create or update one slash command in place (``--force`` preserves ``command_id`` on name collision)."""
    argv = lark_argv(
        profile, "application", "+slash-command-create",
        "--as", "bot", "--force",
        "--command", spec.command,
        "--description", spec.description,
        "--description-i18n", f"zh_cn={spec.description}",
        *(["--description-i18n", f"en_us={spec.en_description}"] if spec.en_description else []),
        "--icon-key", spec.icon_key,
        "--format", "json",
    )
    return _run_json(argv, runner=runner)


def delete_command(profile, command_id, runner=None):
    """Delete one managed slash command by ``command_id``; treats ``not found`` as already deleted."""
    argv = lark_argv(
        profile, "application", "+slash-command-delete",
        "--as", "bot", "--command-id", str(command_id), "--yes", "--format", "json",
    )
    try:
        return _run_json(argv, runner=runner)
    except ApiError as exc:
        if "not found" in str(exc).lower():
            return {"action": "deleted", "command_id": str(command_id)}
        raise


def _recreate_count(desired_order: list[str], online_order: list[str], by_name: dict[str, dict],
                    bottom_anchor: str = "") -> tuple[int, list[str]]:
    """Smallest prefix of ``desired_order`` that must be created/recreated so Feishu's ``create_time``-desc list
    matches ``desired_order`` (and sits above ``bottom_anchor`` when present online), plus the untouched suffix."""
    anchor_online = bool(bottom_anchor and bottom_anchor in by_name)
    target = [*desired_order, bottom_anchor] if anchor_online else list(desired_order)
    for idx in range(len(target)):
        suffix = target[idx:]
        if not all(cmd in by_name for cmd in suffix):
            continue
        suffix_set = set(suffix)
        if [cmd for cmd in online_order if cmd in suffix_set] == suffix:
            return min(idx, len(desired_order)), suffix
    return len(desired_order), []


def sync_dynamic(profile, desired_specs, managed_commands, *, fixed_names=(), bottom_anchor="", runner=None):
    """Incrementally sync dynamic project slash commands without touching fixed or unrelated commands.

    Aligns Feishu's ``create_time``-desc list to ``desired_specs`` order (and keeps dynamic commands above
    ``bottom_anchor`` when present online) by recreating only the minimal missing or out-of-order prefix from
    oldest to newest, updating drifted descriptions in place on the aligned suffix, and removing stale commands
    only when they appear in ``managed_commands`` and not in ``fixed_names``. Never raises."""
    fixed = frozenset(str(name) for name in fixed_names)
    managed_set = frozenset(str(name) for name in managed_commands)
    specs = [spec for spec in desired_specs if spec.command and spec.command not in fixed]
    try:
        current = list_commands(profile, runner=runner)
    except ApiError as exc:
        return {**_error_result(specs, "no_scope" if exc.scope else "failed", exc), "reordered": [], "deleted": [], "ids": {}}
    except UnsupportedError as exc:
        return {**_error_result(specs, "unsupported", exc), "reordered": [], "deleted": [], "ids": {}}
    except (CliFailed, ValueError, OSError, subprocess.SubprocessError) as exc:
        detail = exc.reason() if isinstance(exc, CliFailed) else f"{type(exc).__name__}: {exc}"
        return {**_error_result(specs, "failed", detail), "reordered": [], "deleted": [], "ids": {}}

    by_name = {str(item.get("command") or ""): item for item in current if item.get("command")}
    online_order = [str(item.get("command") or "") for item in current if item.get("command")]
    desired_names = {spec.command for spec in specs}
    recreate_n, untouched_cmds = _recreate_count(
        [spec.command for spec in specs], online_order, by_name, bottom_anchor=str(bottom_anchor or ""),
    )
    recreate_specs = specs[:recreate_n]
    aligned_specs = specs[recreate_n:]

    synced_set, unchanged_set, reordered_set, deleted, failed = set(), set(), set(), [], []
    ids: dict[str, str] = {}
    permanent_failed: dict[str, dict] = {}
    scope_missing = False

    max_untouched_ts = 0
    for cmd in untouched_cmds:
        item = by_name.get(cmd)
        if item:
            try:
                ts = int(item.get("create_time") or 0)
            except (TypeError, ValueError):
                ts = 0
            if ts > max_untouched_ts:
                max_untouched_ts = ts
    if recreate_specs and max_untouched_ts > 0:
        wait = max_untouched_ts + CREATE_STEP_SECONDS - time.time()
        if 0 < wait <= CREATE_STEP_SECONDS + 1.0:
            time.sleep(wait)

    # Create or recreate the minimal out-of-order/missing prefix from oldest-desired to newest-desired so
    # Feishu's create_time-desc list places fresher projects on top above the untouched aligned suffix.
    last_create_mono: float | None = None
    for spec in reversed(recreate_specs):
        existing = by_name.get(spec.command)
        recreating = existing is not None
        if recreating:
            cid = str(existing.get("command_id") or "")
            if cid:
                try:
                    delete_command(profile, cid, runner=runner)
                except ApiError as exc:
                    if exc.scope:
                        scope_missing = True
                    failed.append((spec.command, cut(str(exc), 200)))
                    continue
                except UnsupportedError as exc:
                    reordered = [s.command for s in specs if s.command in reordered_set]
                    return {**_error_result(specs, "unsupported", exc), "reordered": reordered, "deleted": deleted, "ids": ids}
                except (CliFailed, ValueError, OSError, subprocess.SubprocessError) as exc:
                    detail = exc.reason() if isinstance(exc, CliFailed) else f"{type(exc).__name__}: {exc}"
                    failed.append((spec.command, cut(detail, 200)))
                    continue
        if last_create_mono is not None:
            gap = CREATE_STEP_SECONDS - (time.monotonic() - last_create_mono)
            if gap > 0:
                time.sleep(gap)
        try:
            data = upsert_command(profile, spec, runner=runner)
            last_create_mono = time.monotonic()
            synced_set.add(spec.command)
            if recreating:
                reordered_set.add(spec.command)
            cid = str(data.get("command_id") or "")
            if not cid and existing is not None and not recreating:
                cid = str(existing.get("command_id") or "")
            if cid:
                ids[spec.command] = cid
        except ApiError as exc:
            if exc.scope:
                scope_missing = True
            elif is_permanent_rejection(exc):
                permanent_failed[spec.command] = {
                    "code": exc.code,
                    "status_code": exc.status_code,
                    "message": cut(str(exc), 200),
                }
            failed.append((spec.command, cut(str(exc), 200)))
        except UnsupportedError as exc:
            reordered = [s.command for s in specs if s.command in reordered_set]
            return {**_error_result(specs, "unsupported", exc), "reordered": reordered, "deleted": deleted, "ids": ids}
        except (CliFailed, ValueError, OSError, subprocess.SubprocessError) as exc:
            detail = exc.reason() if isinstance(exc, CliFailed) else f"{type(exc).__name__}: {exc}"
            failed.append((spec.command, cut(detail, 200)))

    # Keep already-aligned suffix items in place; --force updates drifted descriptions without touching create_time.
    for spec in aligned_specs:
        existing = by_name[spec.command]
        if matches(existing, spec):
            unchanged_set.add(spec.command)
            if existing.get("command_id"):
                ids[spec.command] = str(existing["command_id"])
            continue
        try:
            data = upsert_command(profile, spec, runner=runner)
            synced_set.add(spec.command)
            cid = str(data.get("command_id") or "")
            if not cid:
                cid = str(existing.get("command_id") or "")
            if cid:
                ids[spec.command] = cid
        except ApiError as exc:
            if exc.scope:
                scope_missing = True
            elif is_permanent_rejection(exc):
                permanent_failed[spec.command] = {
                    "code": exc.code,
                    "status_code": exc.status_code,
                    "message": cut(str(exc), 200),
                }
            failed.append((spec.command, cut(str(exc), 200)))
        except UnsupportedError as exc:
            reordered = [s.command for s in specs if s.command in reordered_set]
            return {**_error_result(specs, "unsupported", exc), "reordered": reordered, "deleted": deleted, "ids": ids}
        except (CliFailed, ValueError, OSError, subprocess.SubprocessError) as exc:
            detail = exc.reason() if isinstance(exc, CliFailed) else f"{type(exc).__name__}: {exc}"
            failed.append((spec.command, cut(detail, 200)))

    synced = [spec.command for spec in specs if spec.command in synced_set]
    unchanged = [spec.command for spec in specs if spec.command in unchanged_set]
    reordered = [spec.command for spec in specs if spec.command in reordered_set]

    for cmd, item in by_name.items():
        if cmd in fixed or cmd in desired_names or cmd not in managed_set:
            continue
        cid = str(item.get("command_id") or "")
        if not cid:
            continue
        try:
            delete_command(profile, cid, runner=runner)
            deleted.append(cmd)
        except ApiError as exc:
            if exc.scope:
                scope_missing = True
            failed.append((cmd, cut(str(exc), 200)))
        except UnsupportedError as exc:
            return {**_error_result(specs, "unsupported", exc), "reordered": reordered, "deleted": deleted, "ids": ids}
        except (CliFailed, ValueError, OSError, subprocess.SubprocessError) as exc:
            detail = exc.reason() if isinstance(exc, CliFailed) else f"{type(exc).__name__}: {exc}"
            failed.append((cmd, cut(detail, 200)))

    error = "no_scope" if scope_missing else ("failed" if failed else "")
    detail = cut("; ".join(f"/{cmd}: {msg}" for cmd, msg in failed[:4]), 200)
    return {"ok": not failed, "error": error, "detail": detail, "wanted": [s.command for s in specs],
            "synced": synced, "unchanged": unchanged, "reordered": reordered, "deleted": deleted,
            "failed": failed, "permanent_failed": permanent_failed, "ids": ids}


def _error_result(wanted, error, detail):
    return {"ok": False, "error": error, "detail": cut(str(detail), 200), "wanted": [s.command for s in wanted],
            "synced": [], "unchanged": [], "deleted": [], "failed": [], "permanent_failed": {}}


def missing(profile, env=None, *, runner=None):
    """Read-only check: ``(missing_specs, error_code)`` against the app's registered slash commands."""
    wanted = app_manifest.slash_commands(env)
    try:
        current = list_commands(profile, runner=runner)
    except ApiError as exc:
        return [], ("no_scope" if exc.scope else "failed")
    except UnsupportedError:
        return [], "unsupported"
    except (CliFailed, ValueError, OSError, subprocess.SubprocessError):
        return [], "failed"
    by_name = {str(item.get("command") or ""): item for item in current if item.get("command")}
    return [spec for spec in wanted if spec.command not in by_name or not matches(by_name[spec.command], spec)], ""


def sync(profile, env=None, *, runner=None):
    """Idempotently register/update wanted Covey slash commands and remove retired legacy menu ones. Never raises;
    never removes unrelated or dynamic project commands."""
    wanted = app_manifest.slash_commands(env)
    retired = app_manifest.retired_slash_commands(env)
    try:
        current = list_commands(profile, runner=runner)
    except ApiError as exc:
        return _error_result(wanted, "no_scope" if exc.scope else "failed", exc)
    except UnsupportedError as exc:
        return _error_result(wanted, "unsupported", exc)
    except (CliFailed, ValueError, OSError, subprocess.SubprocessError) as exc:
        detail = exc.reason() if isinstance(exc, CliFailed) else f"{type(exc).__name__}: {exc}"
        return _error_result(wanted, "failed", detail)

    by_name = {str(item.get("command") or ""): item for item in current if item.get("command")}
    wanted_names = {spec.command for spec in wanted}
    synced, unchanged, deleted, failed = [], [], [], []
    scope_missing = False
    for spec in wanted:
        existing = by_name.get(spec.command)
        if existing is not None and matches(existing, spec):
            unchanged.append(spec.command)
            continue
        try:
            upsert_command(profile, spec, runner=runner)
            synced.append(spec.command)
        except ApiError as exc:
            if exc.scope:
                scope_missing = True
            failed.append((spec.command, cut(str(exc), 200)))
        except UnsupportedError as exc:
            return _error_result(wanted, "unsupported", exc)
        except (CliFailed, ValueError, OSError, subprocess.SubprocessError) as exc:
            detail = exc.reason() if isinstance(exc, CliFailed) else f"{type(exc).__name__}: {exc}"
            failed.append((spec.command, cut(detail, 200)))

    for spec in retired:
        if spec.command in wanted_names or spec.command not in by_name:
            continue
        cid = str(by_name[spec.command].get("command_id") or "")
        if not cid:
            continue
        try:
            delete_command(profile, cid, runner=runner)
            deleted.append(spec.command)
        except ApiError as exc:
            if exc.scope:
                scope_missing = True
            failed.append((spec.command, cut(str(exc), 200)))
        except UnsupportedError as exc:
            return _error_result(wanted, "unsupported", exc)
        except (CliFailed, ValueError, OSError, subprocess.SubprocessError) as exc:
            detail = exc.reason() if isinstance(exc, CliFailed) else f"{type(exc).__name__}: {exc}"
            failed.append((spec.command, cut(detail, 200)))

    error = "no_scope" if scope_missing else ("failed" if failed else "")
    detail = cut("; ".join(f"/{cmd}: {msg}" for cmd, msg in failed[:4]), 200)
    return {"ok": not failed, "error": error, "detail": detail,
            "wanted": [s.command for s in wanted], "synced": synced, "unchanged": unchanged,
            "deleted": deleted, "failed": failed}
