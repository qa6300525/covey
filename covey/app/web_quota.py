"""Publish the configured Resource Quota collector's display data."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import threading
import time

from covey.core import web_sync
from covey.core.paths import data_home

INTERVAL_SECONDS = 3600.0
STALE_GRACE_SECONDS = 60.0
DEFAULT_ORDER = ("antigravity", "claude", "codex", "llmbox", "claude_ny", "claude_share")
SKIP_FILE = "covey-web-skip.json"
_AUTO_LOCK = threading.Lock()


def config_path() -> Path:
    return data_home() / "resource-quota.json"


def _load_config() -> dict | None:
    path = config_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("collector") or not data.get("state_dir"):
        return None
    return data


def _state_dir(config: dict | None = None) -> Path | None:
    cfg = _load_config() if config is None else config
    if cfg is None:
        return None
    raw = str(cfg.get("state_dir") or "").strip()
    return Path(raw) if raw else None


def cache_path(config: dict | None = None) -> Path | None:
    folder = _state_dir(config)
    return folder / "cache.json" if folder is not None else None


def stamp() -> int:
    path = cache_path()
    if path is None:
        return 0
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _clean_skip(skip) -> list[str]:
    if not isinstance(skip, (list, tuple, set)):
        return []
    out: list[str] = []
    for item in skip:
        key = str(item or "").strip()
        if key and key not in out and len(key) <= 64:
            out.append(key)
    return out[:32]


def _read_saved_skip(folder: Path) -> list[str]:
    try:
        data = json.loads((folder / SKIP_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ["claude_share"]
    return _clean_skip(data.get("skip")) if isinstance(data, dict) else ["claude_share"]


def _save_skip(folder: Path, skip: list[str]) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / SKIP_FILE).write_text(json.dumps({"skip": _clean_skip(skip)}, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError:
        pass


def _format_row(row: dict, now: float) -> dict:
    resource_id = str(row.get("resource") or row.get("id") or "")
    success = row.get("lastSuccessAt") if "lastSuccessAt" in row else row.get("updatedAt")
    status = str(row.get("status") or "unavailable")
    if "stale" in row and isinstance(row.get("stale"), bool):
        stale = row["stale"]
    else:
        stale = bool(success and (status != "ok" or now - float(success) > INTERVAL_SECONDS + STALE_GRACE_SECONDS))
    windows = []
    for window in row.get("windows") or ():
        if isinstance(window, dict):
            windows.append({
                "id": str(window.get("id") or ""),
                "label": str(window.get("label") or ""),
                "remainingPct": window.get("remainingPct"),
                "resetsAt": window.get("resetsAt"),
            })
    balances = []
    for balance in row.get("balances") or ():
        if isinstance(balance, dict):
            balances.append({
                "label": str(balance.get("label") or ""),
                "remaining": balance.get("remaining", 0),
            })
    return {
        "id": resource_id,
        "name": str(row.get("name") or resource_id),
        "status": status,
        "updatedAt": success,
        "stale": stale,
        "windows": windows,
        "balances": balances,
    }


def read_cached(now: float | None = None) -> dict | None:
    """Read the collector's local ``cache.json`` without spawning a subprocess; None when unconfigured."""
    cfg = _load_config()
    if cfg is None:
        return None
    now_ts = time.time() if now is None else float(now)
    cpath = cache_path(cfg)
    if cpath is None or not cpath.is_file():
        return {"resources": []}
    try:
        cache = json.loads(cpath.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"resources": []}
    raw_map = cache.get("resources") if isinstance(cache, dict) else None
    if not isinstance(raw_map, dict):
        return {"resources": []}
    ordered_keys = [k for k in DEFAULT_ORDER if k in raw_map] + [k for k in raw_map if k not in DEFAULT_ORDER]
    resources = [
        _format_row({"resource": key, **raw_map[key]}, now_ts)
        for key in ordered_keys
        if isinstance(raw_map.get(key), dict)
    ]
    return {"resources": resources}


def auto_due(now: float | None = None) -> bool:
    """Whether any non-skipped resource in ``cache.json`` is past its hourly automatic refresh interval."""
    cfg = _load_config()
    folder = _state_dir(cfg)
    if cfg is None or folder is None:
        return False
    now_ts = time.time() if now is None else float(now)
    cpath = folder / "cache.json"
    if not cpath.is_file():
        return True
    try:
        cache = json.loads(cpath.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    raw_map = cache.get("resources") if isinstance(cache, dict) else None
    if not isinstance(raw_map, dict) or not raw_map:
        return True
    skip_set = set(_read_saved_skip(folder))
    checked = 0
    for key, row in raw_map.items():
        if key in skip_set or not isinstance(row, dict):
            continue
        checked += 1
        attempt = float(row.get("lastAttemptAt") or 0.0)
        retry = float(row.get("retryAt") or 0.0)
        if now_ts >= max(attempt + INTERVAL_SECONDS, retry):
            return True
    return checked == 0 and len(skip_set) == 0


def run_auto_refresh(*, log=lambda _: None) -> bool:
    """Run ``collector.py automatic`` synchronously; updates ``cache.json`` so ``stamp()`` triggers a push."""
    cfg = _load_config()
    folder = _state_dir(cfg)
    if cfg is None or folder is None:
        return False
    skip = _read_saved_skip(folder)
    try:
        subprocess.run(
            [sys.executable, cfg["collector"], "automatic", "--state-dir", str(folder),
             *(arg for resource in skip for arg in ("--skip", resource))],
            capture_output=True, timeout=45, check=True,
        )
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"web quota automatic refresh skipped: {type(exc).__name__}")
        return False


def maybe_start_auto_refresh(*, now: float | None = None, log=lambda _: None) -> bool:
    """Kick off a non-blocking daemon refresh when the hourly window is due."""
    if _AUTO_LOCK.locked() or not auto_due(now):
        return False

    def _worker() -> None:
        if not _AUTO_LOCK.acquire(blocking=False):
            return
        try:
            run_auto_refresh(log=log)
        finally:
            _AUTO_LOCK.release()

    threading.Thread(target=_worker, name="web-quota-auto", daemon=True).start()
    return True


def refresh(request, skip):
    """``skip``: resources the owner hid on the usage page; the collector does not fetch them."""
    cfg = _load_config()
    if cfg is None:
        raise ValueError("此部署未配置资源额度") from None
    clean_skip = _clean_skip(skip)
    folder = _state_dir(cfg)
    if folder is not None:
        _save_skip(folder, clean_skip)
    try:
        result = subprocess.run(
            [sys.executable, cfg["collector"], "manual", "--state-dir", cfg["state_dir"],
             *(arg for resource in clean_skip for arg in ("--skip", resource))],
            capture_output=True, timeout=40, check=True,
        )
    except subprocess.SubprocessError:
        raise ValueError("资源额度采集未完成") from None
    snapshot = json.loads(result.stdout)
    if snapshot.get("refreshInProgress"):
        raise ValueError("额度采集器正在刷新")
    now_ts = time.time()
    resources = [_format_row(row, now_ts) for row in snapshot["resources"]]
    ordered_map = {r["id"]: r for r in resources}
    ordered = [ordered_map[k] for k in DEFAULT_ORDER if k in ordered_map] + [
        r for r in resources if r["id"] not in DEFAULT_ORDER
    ]
    item = web_sync.item("settings", web_sync.QUOTA_KEY, {"resources": ordered})
    request("POST", "/sync/upsert", {"items": [item], "deleted": []})
    if any(row["status"] != "ok" for row in ordered):
        return "已读取额度，部分资源暂不可用"
    return "已读取额度"
