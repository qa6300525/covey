"""Publish the configured Resource Quota collector's display data."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

from covey.core import web_sync
from covey.core.paths import data_home

INTERVAL_SECONDS = 3600.0
STALE_GRACE_SECONDS = 60.0
DEFAULT_ORDER = ("antigravity", "claude", "codex", "llmbox", "claude_ny", "claude_share")
SKIP_FILE = "covey-web-skip.json"
_AUTO_LOCK = threading.Lock()

ADAPTER_SPECS: dict[str, dict] = {
    "antigravity": {
        "defaultName": "Antigravity",
        "fields": [
            {"key": "agyCmd", "label": "agy CLI 路径", "kind": "local_path", "placeholder": "~/.local/bin/agy"},
        ],
    },
    "claude": {
        "defaultName": "Claude",
        "fields": [
            {"key": "host", "label": "SSH 主机别名", "kind": "token", "placeholder": "quota-claude"},
            {"key": "sshConfig", "label": "SSH 配置路径", "kind": "local_path",
             "placeholder": "~/Library/Application Support/Resource Quota/ssh_config"},
            {"key": "remoteBridge", "label": "远端脚本路径", "kind": "remote_path",
             "placeholder": "/path/to/remote_bridge.py"},
        ],
    },
    "codex": {
        "defaultName": "Codex",
        "fields": [
            {"key": "codexAuth", "label": "auth.json 路径", "kind": "local_path", "placeholder": "~/.codex/auth.json"},
        ],
    },
    "llmbox": {
        "defaultName": "LLMBOX",
        "fields": [
            {"key": "bytedcli", "label": "bytedcli 路径", "kind": "local_path", "placeholder": "/opt/homebrew/bin/bytedcli"},
        ],
    },
    "claude_ny": {
        "defaultName": "Claude · 纽约",
        "fields": [
            {"key": "host", "label": "SSH 主机", "kind": "token", "placeholder": "user@host"},
            {"key": "account", "label": "Magpie 账号", "kind": "token", "placeholder": "username"},
        ],
    },
    "claude_share": {
        "defaultName": "Claude Share",
        "fields": [
            {"key": "claudeShareConfig", "label": "分享配置路径", "kind": "local_path",
             "placeholder": "~/.local/claude-share-magpie/config.json"},
        ],
    },
}

_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._@:-]{1,128}\Z")
_SAFE_REMOTE_PATH_RE = re.compile(r"^(?:/|~/)[A-Za-z0-9._/ -]{1,240}\Z")


def config_path() -> Path:
    return data_home() / "resource-quota.json"


def _load_bridge_config() -> dict | None:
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


def _state_dir(bridge_cfg: dict | None = None) -> Path | None:
    cfg = _load_bridge_config() if bridge_cfg is None else bridge_cfg
    if cfg is None:
        return None
    raw = str(cfg.get("state_dir") or "").strip()
    return Path(raw) if raw else None


def cache_path(bridge_cfg: dict | None = None) -> Path | None:
    folder = _state_dir(bridge_cfg)
    return folder / "cache.json" if folder is not None else None


def quota_config_path(bridge_cfg: dict | None = None) -> Path | None:
    folder = _state_dir(bridge_cfg)
    return folder / "config.json" if folder is not None else None


def _read_quota_config(folder: Path) -> dict:
    try:
        data = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp = tempfile.mkstemp(prefix=".quota-cfg-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def stamp() -> int:
    folder = _state_dir()
    if folder is None:
        return 0
    total = 0
    for name in ("cache.json", "config.json"):
        try:
            total ^= (folder / name).stat().st_mtime_ns
        except OSError:
            pass
    return total


def _clean_skip(skip) -> list[str]:
    if not isinstance(skip, (list, tuple, set)):
        return []
    out: list[str] = []
    for item in skip:
        key = str(item or "").strip()
        if key in ADAPTER_SPECS and key not in out:
            out.append(key)
    return out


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


def _disabled_set(quota_cfg: dict) -> set[str]:
    raw = quota_cfg.get("disabled")
    if not isinstance(raw, (list, tuple, set)):
        return set()
    return {str(k).strip() for k in raw if str(k).strip() in ADAPTER_SPECS}


def _display_name(resource_id: str, quota_cfg: dict, fallback: str = "") -> str:
    names = quota_cfg.get("names")
    if isinstance(names, dict):
        custom = str(names.get(resource_id) or "").strip()
        if custom:
            return custom
    spec = ADAPTER_SPECS.get(resource_id) or {}
    return str(fallback or spec.get("defaultName") or resource_id)


def _abbrev_home(raw: str) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    home = str(Path.home()).rstrip("/")
    if home and (val == home or val.startswith(home + "/")):
        return "~" + val[len(home):]
    return val


def _extract_field_value(resource_id: str, field_key: str, quota_cfg: dict) -> str:
    if resource_id == "claude":
        sub = quota_cfg.get("claude") if isinstance(quota_cfg.get("claude"), dict) else {}
        return _abbrev_home(str(sub.get(field_key) or ""))
    if resource_id == "claude_ny":
        sub = quota_cfg.get("claudeNY") if isinstance(quota_cfg.get("claudeNY"), dict) else {}
        return str(sub.get(field_key) or "").strip()
    return _abbrev_home(str(quota_cfg.get(field_key) or ""))


def build_catalog(quota_cfg: dict) -> list[dict]:
    off = _disabled_set(quota_cfg)
    out: list[dict] = []
    for rid in DEFAULT_ORDER:
        spec = ADAPTER_SPECS[rid]
        default_name = spec["defaultName"]
        out.append({
            "id": rid,
            "defaultName": default_name,
            "name": _display_name(rid, quota_cfg, default_name),
            "removed": rid in off,
            "fields": [
                {
                    "key": f["key"],
                    "label": f["label"],
                    "value": _extract_field_value(rid, f["key"], quota_cfg),
                    "placeholder": f["placeholder"],
                }
                for f in spec["fields"]
            ],
        })
    return out


def _format_row(row: dict, now: float, quota_cfg: dict) -> dict:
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
        "name": _display_name(resource_id, quota_cfg, str(row.get("name") or "")),
        "status": status,
        "updatedAt": success,
        "stale": stale,
        "windows": windows,
        "balances": balances,
    }


def _empty_display_row(resource_id: str, quota_cfg: dict) -> dict:
    return {
        "id": resource_id,
        "name": _display_name(resource_id, quota_cfg),
        "status": "unavailable",
        "updatedAt": None,
        "stale": False,
        "windows": [],
        "balances": [],
    }


def read_cached(now: float | None = None) -> dict | None:
    """Read the collector's local ``cache.json`` and ``config.json`` without spawning a subprocess; None when unconfigured."""
    bridge_cfg = _load_bridge_config()
    folder = _state_dir(bridge_cfg)
    if bridge_cfg is None or folder is None:
        return None
    now_ts = time.time() if now is None else float(now)
    quota_cfg = _read_quota_config(folder)
    off = _disabled_set(quota_cfg)
    catalog = build_catalog(quota_cfg)
    cpath = folder / "cache.json"
    raw_map: dict = {}
    if cpath.is_file():
        try:
            cache = json.loads(cpath.read_text(encoding="utf-8"))
            if isinstance(cache, dict) and isinstance(cache.get("resources"), dict):
                raw_map = cache["resources"]
        except (OSError, ValueError):
            raw_map = {}
    ordered_keys = [k for k in DEFAULT_ORDER if k not in off] + [
        k for k in raw_map if k not in DEFAULT_ORDER and k not in off
    ]
    resources = []
    for key in ordered_keys:
        if isinstance(raw_map.get(key), dict):
            resources.append(_format_row({"resource": key, **raw_map[key]}, now_ts, quota_cfg))
        elif raw_map:
            resources.append(_empty_display_row(key, quota_cfg))
    return {"resources": resources, "catalog": catalog}


def auto_due(now: float | None = None) -> bool:
    """Whether any active non-skipped resource in ``cache.json`` is past its hourly automatic refresh interval."""
    bridge_cfg = _load_bridge_config()
    folder = _state_dir(bridge_cfg)
    if bridge_cfg is None or folder is None:
        return False
    now_ts = time.time() if now is None else float(now)
    quota_cfg = _read_quota_config(folder)
    off = _disabled_set(quota_cfg)
    active_ids = [k for k in DEFAULT_ORDER if k not in off]
    if not active_ids:
        return False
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
    for key in active_ids:
        if key in skip_set:
            continue
        row = raw_map.get(key)
        if not isinstance(row, dict):
            return True
        attempt = float(row.get("lastAttemptAt") or 0.0)
        retry = float(row.get("retryAt") or 0.0)
        if now_ts >= max(attempt + INTERVAL_SECONDS, retry):
            return True
    return False


def run_auto_refresh(*, log=lambda _: None) -> bool:
    """Run ``collector.py automatic`` synchronously; updates ``cache.json`` so ``stamp()`` triggers a push."""
    bridge_cfg = _load_bridge_config()
    folder = _state_dir(bridge_cfg)
    if bridge_cfg is None or folder is None:
        return False
    skip = _read_saved_skip(folder)
    try:
        subprocess.run(
            [sys.executable, bridge_cfg["collector"], "automatic", "--state-dir", str(folder),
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


def _push_current(request, folder: Path, snapshot_rows: list[dict] | None = None) -> list[dict]:
    now_ts = time.time()
    quota_cfg = _read_quota_config(folder)
    off = _disabled_set(quota_cfg)
    if snapshot_rows is not None:
        formatted = [_format_row(row, now_ts, quota_cfg) for row in snapshot_rows if str(row.get("resource") or row.get("id") or "") not in off]
        ordered_map = {r["id"]: r for r in formatted}
        ordered = [ordered_map[k] for k in DEFAULT_ORDER if k in ordered_map] + [
            r for r in formatted if r["id"] not in DEFAULT_ORDER
        ]
        payload = {"resources": ordered, "catalog": build_catalog(quota_cfg)}
    else:
        payload = read_cached(now_ts) or {"resources": [], "catalog": build_catalog(quota_cfg)}
        ordered = payload["resources"]
    item = web_sync.item("settings", web_sync.QUOTA_KEY, payload)
    request("POST", "/sync/upsert", {"items": [item], "deleted": []})
    return ordered


def _validate_field_value(kind: str, label: str, raw_val: str) -> str:
    val = str(raw_val or "").strip()
    if not val:
        return ""
    if any(ch in val for ch in ("\x00", "\r", "\n", "\t")):
        raise ValueError(f"{label} 不能包含换行或控制字符")
    if val.startswith("-"):
        raise ValueError(f"{label} 格式不合法（不能以 - 开头）")
    if kind == "token":
        if not _SAFE_TOKEN_RE.match(val):
            raise ValueError(f"{label} 包含不支持的字符或过长")
        return val
    if kind == "remote_path":
        if not _SAFE_REMOTE_PATH_RE.match(val) or ".." in val.split("/"):
            raise ValueError(f"{label} 须为合法的远端绝对路径（以 / 或 ~/ 开头）")
        return val
    if kind == "local_path":
        if len(val) > 260:
            raise ValueError(f"{label} 路径过长")
        expanded = Path(val).expanduser()
        if not expanded.is_absolute() or ".." in expanded.parts:
            raise ValueError(f"{label} 须为本机绝对路径或 ~/ 开头路径")
        return str(expanded)
    raise ValueError(f"未知字段类型：{kind}")


def _with_quota_lock(folder: Path, fn):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_file = folder / "refresh.lock"
    with lock_file.open("a") as lock:
        os.chmod(lock_file, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return fn()
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _reset_source_cooldown(folder: Path, resource_id: str, *, new_name: str | None = None, prune: bool = False) -> None:
    cpath = folder / "cache.json"
    if not cpath.is_file():
        return
    try:
        cache = json.loads(cpath.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(cache, dict) or not isinstance(cache.get("resources"), dict):
        return
    resources = cache["resources"]
    if prune:
        if resource_id in resources:
            resources.pop(resource_id, None)
            _atomic_write_json(cpath, cache)
        return
    row = resources.get(resource_id)
    if isinstance(row, dict):
        changed = False
        if new_name and row.get("name") != new_name:
            row["name"] = new_name
            changed = True
        if row.get("lastAttemptAt") or row.get("retryAt"):
            row["lastAttemptAt"] = 0
            row["retryAt"] = 0
            changed = True
        if changed:
            _atomic_write_json(cpath, cache)


def _update_cached_name_only(folder: Path, resource_id: str, new_name: str) -> None:
    cpath = folder / "cache.json"
    if not cpath.is_file():
        return
    try:
        cache = json.loads(cpath.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(cache, dict) or not isinstance(cache.get("resources"), dict):
        return
    row = cache["resources"].get(resource_id)
    if isinstance(row, dict) and row.get("name") != new_name:
        row["name"] = new_name
        _atomic_write_json(cpath, cache)


def configure(request, payload: dict) -> str:
    """Persist ``remove`` / ``restore`` / ``update`` changes to ``config.json`` & ``cache.json`` and sync to the web page."""
    bridge_cfg = _load_bridge_config()
    folder = _state_dir(bridge_cfg)
    if bridge_cfg is None or folder is None:
        raise ValueError("此部署未配置资源额度")
    if not isinstance(payload, dict):
        raise ValueError("配置参数格式不正确")
    action = str(payload.get("action") or "").strip()
    rid = str(payload.get("id") or "").strip()
    if rid not in ADAPTER_SPECS:
        raise ValueError(f"不认识的资源标识：{rid[:24]}")
    spec = ADAPTER_SPECS[rid]

    if action == "remove":
        def _do_remove() -> str:
            cfg = _read_quota_config(folder)
            off = sorted(_disabled_set(cfg) | {rid})
            cfg["disabled"] = off
            _atomic_write_json(folder / "config.json", cfg)
            _reset_source_cooldown(folder, rid, prune=True)
            return _display_name(rid, cfg, spec["defaultName"])

        shown_name = _with_quota_lock(folder, _do_remove)
        _push_current(request, folder)
        return f"已删除「{shown_name}」监控"

    if action == "restore":
        def _do_restore() -> str:
            cfg = _read_quota_config(folder)
            off = [k for k in sorted(_disabled_set(cfg)) if k != rid]
            if off:
                cfg["disabled"] = off
            else:
                cfg.pop("disabled", None)
            _atomic_write_json(folder / "config.json", cfg)
            cur_skip = [k for k in _read_saved_skip(folder) if k != rid]
            _save_skip(folder, cur_skip)
            _reset_source_cooldown(folder, rid)
            return _display_name(rid, cfg, spec["defaultName"])

        shown_name = _with_quota_lock(folder, _do_restore)
        snapshot_rows = _run_single_source_collect(bridge_cfg, folder, rid)
        ordered = _push_current(request, folder, snapshot_rows)
        target = next((r for r in ordered if r["id"] == rid), None)
        if target and target.get("status") != "ok":
            return f"已添加「{shown_name}」（当前暂不可用，可点编辑核对参数）"
        return f"已添加「{shown_name}」并更新额度"

    if action == "update":
        raw_name = payload.get("name")
        clean_name: str | None = None
        if raw_name is not None:
            if not isinstance(raw_name, str):
                raise ValueError("显示名称格式不正确")
            clean_name = re.sub(r"[\x00-\x1f\x7f]+", "", raw_name).strip()
            if len(clean_name) > 32:
                raise ValueError("显示名称最多 32 个字")

        raw_fields = payload.get("fields")
        validated_fields: dict[str, str] = {}
        if raw_fields is not None:
            if not isinstance(raw_fields, dict):
                raise ValueError("连接参数格式不正确")
            spec_by_key = {f["key"]: f for f in spec["fields"]}
            for k, v in raw_fields.items():
                if k not in spec_by_key:
                    raise ValueError(f"不支持的参数项：{str(k)[:24]}")
                fmeta = spec_by_key[k]
                validated_fields[k] = _validate_field_value(fmeta["kind"], fmeta["label"], v)

        def _do_update() -> tuple[str, bool]:
            cfg = _read_quota_config(folder)
            conn_changed = False

            if clean_name is not None:
                names = dict(cfg.get("names")) if isinstance(cfg.get("names"), dict) else {}
                if not clean_name or clean_name == spec["defaultName"]:
                    names.pop(rid, None)
                else:
                    names[rid] = clean_name
                if names:
                    cfg["names"] = names
                else:
                    cfg.pop("names", None)

            if validated_fields:
                if rid == "claude":
                    sub = dict(cfg.get("claude")) if isinstance(cfg.get("claude"), dict) else {}
                    for k, val in validated_fields.items():
                        old_val = str(sub.get(k) or "")
                        if val != old_val:
                            conn_changed = True
                            if val:
                                sub[k] = val
                            else:
                                sub.pop(k, None)
                    if sub.get("host") and sub.get("sshConfig") and sub.get("remoteBridge") and "verified" not in sub:
                        sub["verified"] = True
                    cfg["claude"] = sub
                elif rid == "claude_ny":
                    sub = dict(cfg.get("claudeNY")) if isinstance(cfg.get("claudeNY"), dict) else {}
                    for k, val in validated_fields.items():
                        old_val = str(sub.get(k) or "")
                        if val != old_val:
                            conn_changed = True
                            if val:
                                sub[k] = val
                            else:
                                sub.pop(k, None)
                    cfg["claudeNY"] = sub
                else:
                    for k, val in validated_fields.items():
                        old_val = str(cfg.get(k) or "")
                        if val != old_val:
                            conn_changed = True
                            if val:
                                cfg[k] = val
                            else:
                                cfg.pop(k, None)

            _atomic_write_json(folder / "config.json", cfg)
            final_name = _display_name(rid, cfg, spec["defaultName"])
            if conn_changed:
                _reset_source_cooldown(folder, rid, new_name=final_name)
            else:
                _update_cached_name_only(folder, rid, final_name)
            return final_name, conn_changed

        final_name, conn_changed = _with_quota_lock(folder, _do_update)
        if conn_changed:
            snapshot_rows = _run_single_source_collect(bridge_cfg, folder, rid)
            ordered = _push_current(request, folder, snapshot_rows)
            target = next((r for r in ordered if r["id"] == rid), None)
            if target and target.get("status") != "ok":
                return f"已保存「{final_name}」参数，但重采暂不可用（请核对路径或登录态）"
            return f"已保存「{final_name}」并更新额度"
        _push_current(request, folder)
        return f"已保存「{final_name}」设置"

    raise ValueError(f"不支持的配置动作：{action[:20]}")


def _run_single_source_collect(bridge_cfg: dict, folder: Path, rid: str) -> list[dict] | None:
    try:
        result = subprocess.run(
            [sys.executable, bridge_cfg["collector"], "manual", "--state-dir", str(folder), "--source", rid],
            capture_output=True, timeout=40, check=True,
        )
        snap = json.loads(result.stdout)
        if isinstance(snap, dict) and isinstance(snap.get("resources"), list) and not snap.get("refreshInProgress"):
            return snap["resources"]
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def refresh(request, skip):
    """``skip``: resources the owner hid on the usage page; the collector does not fetch them."""
    bridge_cfg = _load_bridge_config()
    folder = _state_dir(bridge_cfg)
    if bridge_cfg is None or folder is None:
        raise ValueError("此部署未配置资源额度") from None
    clean_skip = _clean_skip(skip)
    _save_skip(folder, clean_skip)
    try:
        result = subprocess.run(
            [sys.executable, bridge_cfg["collector"], "manual", "--state-dir", str(folder),
             *(arg for resource in clean_skip for arg in ("--skip", resource))],
            capture_output=True, timeout=40, check=True,
        )
    except subprocess.SubprocessError:
        raise ValueError("资源额度采集未完成") from None
    snapshot = json.loads(result.stdout)
    if snapshot.get("refreshInProgress"):
        raise ValueError("额度采集器正在刷新")
    ordered = _push_current(request, folder, snapshot["resources"])
    if any(row["status"] != "ok" for row in ordered):
        return "已读取额度，部分资源暂不可用"
    return "已读取额度"
