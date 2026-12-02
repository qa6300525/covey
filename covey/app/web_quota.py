"""Publish the configured Resource Quota collector's display data."""
import json
import subprocess
import sys

from covey.core import web_sync
from covey.core.paths import data_home


def config_path():
    return data_home() / "resource-quota.json"


def refresh(request, skip):
    """``skip``: resources the owner hid on the usage page; the collector does not fetch them."""
    try:
        config = json.loads(config_path().read_text())
    except FileNotFoundError:
        raise ValueError("此部署未配置资源额度") from None
    try:
        result = subprocess.run(
            [sys.executable, config["collector"], "manual", "--state-dir", config["state_dir"],
             *(arg for resource in skip for arg in ("--skip", resource))],
            capture_output=True, timeout=40, check=True,
        )
    except subprocess.SubprocessError:
        raise ValueError("资源额度采集未完成") from None
    snapshot = json.loads(result.stdout)
    if snapshot.get("refreshInProgress"):
        raise ValueError("额度采集器正在刷新")
    resources = []
    for row in snapshot["resources"]:
        resources.append({
            "id": row["resource"],
            "name": row["name"],
            "status": row["status"],
            "updatedAt": row.get("lastSuccessAt"),
            "stale": row["stale"],
            "windows": [{key: window[key] for key in ("id", "label", "remainingPct", "resetsAt")}
                        for window in row["windows"]],
            "balances": [{"label": balance["label"], "remaining": balance["remaining"]}
                         for balance in row["balances"]],
        })
    item = web_sync.item("settings", web_sync.QUOTA_KEY, {"resources": resources})
    request("POST", "/sync/upsert", {"items": [item], "deleted": []})
    if any(row["status"] != "ok" for row in resources):
        return "已读取额度，部分资源暂不可用"
    return "已读取额度"
