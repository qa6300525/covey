"""网页设置页的设备和代答两页 (docs/web.md; data contract v15): what app/web/web_settings.py pushes and changes for 设备 (the
nodes the hub's gateway serves, app/nodes/nodes.py, and devices.json) and for the bot menu's 代答 card (app/proxy/proxy_panel.py),
through that card's own code.

- 设备 (shown when devices or nodes are active; data contract v46 ``rows``): devices.json and the node registry joined
  by alias into one row a machine (``device_rows``: name, 用途, 可写 / 只读, its ssh and whether the last look reached it
  (``devices/<别名>/health.json``), its node's state, the last 体检 (``profile.json`` ``check``)); 添加 (checked first: the 体检 runs off
  the inbox and the device is written only when it passed; one without ssh is only watched), 改, 移除 (the entry out of devices.json,
  its records kept, a node of the same alias revoked) and 体检 (core/device_probe.py ``checkup``: ssh, the shim, hello), each running
  体检's state in <state>/web/device-checks.json (``CHECKS``). The older keys stay for an older page: each node's state as a word the
  page colours (``dot``: ok, tight, down, never; the card's emoji is not a glyph every font has) and its line without the name; the
  joins the page started (``joins``). 添加 is by ssh only: the
  paste way's command carries a one-time join token, which would land in the page's database. The ssh
  runs in a thread of its own (up to SSH_SECONDS), never in the inbox's: its outcome is written to <state>/web/
  node-joins.json, whose mtime makes the settings item due (``JOINS``). 移除 revokes the node (nodes.revoke, the gateway's revoke_now),
  confirmed on the page first; the hub's own node is never removed. 刷新 changes nothing: it only makes the item due now.
- 代答 (a deployment with a sender, app/proxy/proxy_send.py ``available``): on or off, the web login's state, what keeps the sender from sending,
  the model rows (cards/proxy_panel.py ``model_rows``, the page may change them as the card's ``pick``), and the whitelist, each contact's
  name, kind and whether it is paused (their names go into the page's database). 开启, 关闭, 暂停, 恢复, 移除 are
  the card's (app/proxy/proxy_commands.py); finding and adding contacts and 去登录 stay on the card.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

from covey.core.state import Unreadable, read_object, update_json, write_json
from covey.core.text import cut

JOINS = "node-joins.json"  # <state>/web/: {alias: {state: joining|failed|done, at, message}}.
JOIN_KEPT = 1800  # A join that ended is shown this long.
CHECKS = "device-checks.json"  # <state>/web/: {alias: {state: checking|failed|done, at, message, adding}}: 体检 the page started.
CHECK_STUCK = 300  # A 体检 still "checking" after this long (the Bridge restarted under it) is shown as not finished.
NOTE_MAX, TITLE_MAX, SSH_MAX = 60, 40, 200  # core/devices.py NOTE_MAX; the page's boxes (core/web_sync.py checks the same).
DOTS = {"🟢": "ok", "🟠": "tight", "🔴": "down", "⚪": "never"}
SSH_SECONDS = 90  # The most an ssh join (``ssh_join``) runs.


def _read_node_facts(state_dir, now) -> tuple[list, dict]:
    from covey.cards.node_cards import machine_lines
    from covey.core import nodes
    rows, links = [], {}
    active = nodes.active(state_dir)
    for alias in sorted(active, key=lambda a: (a != nodes.LOCAL, a)):
        entry = active[alias]
        link, latest = nodes.read_link(state_dir, alias), nodes.read_latest(state_dir, alias)
        links[alias] = link
        title = '本机' if alias == nodes.LOCAL else (entry.get('title') or alias)
        if alias != nodes.LOCAL and title != alias:
            title = f'{title}（{alias}）'
        line, grey = machine_lines(title, link, latest, online=nodes.online(link, now), now=now)
        rows.append({'alias': alias, 'title': title, 'line': line, 'grey': grey, 'local': alias == nodes.LOCAL,
                     'gauges': nodes.gauges(latest)})
    return rows, links


def node_facts(state_dir, now=None) -> list:
    """The nodes and their state now, the hub's own node first, then the others by name: {alias, title, line, grey, local,
    gauges} each (``line`` and ``grey`` as cards/node_cards.py machine_lines says them; ``gauges`` the newest sample's numbers,
    core/nodes.py ``gauges``, for the page's charts)."""
    rows, _ = _read_node_facts(state_dir, time.time() if now is None else now)
    return rows


def ssh_join(log, alias, args, command) -> str:
    """The node's install line (app/nodes/node_gateway.py paste_command) run on the device over ssh with ``args`` (core/devices.py
    ``ssh_words``: split as a shell would, passed as arguments, never through a shell); what happened, in one line."""
    try:
        out = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', *args, command],
                             capture_output=True, text=True, timeout=SSH_SECONDS, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return f'⚠️ 经 ssh 安装 {alias} 超时。'
    except OSError as exc:
        return f'⚠️ 没能运行 ssh：{type(exc).__name__}'
    tail = (out.stdout.strip().splitlines() or [''])[-1]
    log(f'node ssh join alias={alias} rc={out.returncode}')
    if out.returncode == 0 and '"ok": true' in tail:
        return f'✓ {alias} 已装好节点并连上 Hub，之后不再经 ssh。'
    reason = cut((out.stderr.strip().splitlines() or [tail or f'退出码 {out.returncode}'])[-1], 200)
    return f'⚠️ 经 ssh 安装 {alias} 没成功：{reason}'


def joins_path(state_dir) -> Path:
    return Path(state_dir) / "web" / JOINS


def read_joins(state_dir, now=None) -> dict:
    now = time.time() if now is None else now
    joins = read_object(joins_path(state_dir))
    return {alias: row for alias, row in joins.items()
            if isinstance(row, dict) and (row.get("state") == "joining" or now - float(row.get("at") or 0) < JOIN_KEPT)}


_JOIN_LOCK = threading.Lock()


def write_join(state_dir, alias, **row) -> None:
    with _JOIN_LOCK:
        joins = read_joins(state_dir)
        joins[alias] = {**row, "at": time.time()}
        write_json(joins_path(state_dir), joins, ensure_ascii=False)


def node_row(row) -> dict:
    """A row of ``node_facts`` as the page draws it: the dot's word and the line without its emoji and name."""
    line = str(row.get("line") or "")
    emoji, _, rest = line.partition(" ")
    title = str(row.get("title") or "")
    rest = rest[len(title):].lstrip(" ·") if rest.startswith(title) else rest
    return {"alias": row["alias"], "title": title, "dot": DOTS.get(emoji, "never"), "line": rest, "grey": row.get("grey") or "",
            "local": bool(row.get("local"))}


def checks_path(state_dir) -> Path:
    return Path(state_dir) / "web" / CHECKS


def read_checks(state_dir, now=None) -> dict:
    """The 体检 the page started that are running, or ended within JOIN_KEPT; one "checking" past CHECK_STUCK reads as failed."""
    now = time.time() if now is None else now
    found = {}
    for alias, row in read_object(checks_path(state_dir)).items():
        if not isinstance(row, dict):
            continue
        age = now - float(row.get("at") or 0)
        if row.get("state") == "checking" and age > CHECK_STUCK:
            row = {**row, "state": "failed", "message": "连接检测中断（服务可能重启过），请重新检测"}
        if row.get("state") == "checking" or age < JOIN_KEPT:
            found[alias] = row
    return found


_CHECK_LOCK = threading.Lock()


def write_check(state_dir, alias, **row) -> None:
    """One 体检's state into CHECKS (read with ``update_json``: a file that cannot be read is left as it is); those that ended long
    ago dropped."""
    now = time.time()

    def change(checks):
        kept = {key: value for key, value in checks.items() if isinstance(value, dict)
                and (value.get("state") == "checking" or now - float(value.get("at") or 0) < JOIN_KEPT)}
        return {**kept, alias: {**row, "at": now}}
    with _CHECK_LOCK:
        try:
            update_json(checks_path(state_dir), change, ensure_ascii=False)
        except Unreadable:
            pass  # The page then shows no running 体检; its outcome is the device's profile.json all the same.


def _ago(at, now) -> str:
    from covey.core.device_probe import age_text
    return age_text(now - float(at)) if isinstance(at, (int, float)) and at else ""


def link_state(state_dir, alias, now) -> dict:
    """Whether the Bridge's last look reached a device over ssh (``devices/<别名>/health.json``, app/nodes/devices.py ``probe``)."""
    from covey.core import devices
    from covey.core.devices import OFFLINE_REASONS
    health = read_object(devices.device_dir(state_dir, alias) / "health.json")
    if not isinstance(health.get("at"), (int, float)):
        return {"state": "never", "text": "尚未连接"}
    when = _ago(health["at"], now)
    if health.get("ok"):
        return {"state": "ok", "text": f"在线 · {when}"}
    why = OFFLINE_REASONS.get(str(health.get("error") or ""), str(health.get("error") or "无响应"))
    return {"state": "down", "text": f"无法连接（{why}）· {when}"}


def check_state(state_dir, alias) -> dict | None:
    """The last 体检 or 自检 of a device (``profile.json`` ``check``): {ok, at, text, steps}; None before any."""
    from covey.core import devices
    check = devices.read_profile(state_dir, alias).get("check")
    if not isinstance(check, dict) or not isinstance(check.get("at"), (int, float)):
        return None
    return {"ok": bool(check.get("ok")), "at": check["at"], "text": " ".join(str(check.get("text") or "").split())[:300],
            **({"steps": check["steps"]} if isinstance(check.get("steps"), int) else {})}


def monitor(state_dir, alias, node, now, link=None) -> dict:
    """The charts of a node's row (data contract v50): ``now``, its newest sample's numbers (core/nodes.py ``gauges``, None before
    the first), and ``trend``, the last hour and the last day (``nodes.trend``, on the hub's clock however far the node's is;
    {} when the minute rows cannot be read)."""
    from covey.core import nodes
    try:
        link_data = nodes.read_link(state_dir, alias) if link is None else link
        trend = nodes.trend(state_dir, alias, now, skew=link_data.get("skew") or 0)
    except (OSError, ValueError):
        trend = {}
    return {"now": node.get("gauges"), "trend": trend}


def device_rows(state_dir, now=None, *, facts=None, links=None, checks=None) -> tuple[list, str]:
    """(the 设备 page's rows, why devices.json cannot be read or ''): the hub's own node first, then every machine of devices.json
    (its ssh entries and the watched ones) and of the node registry, joined by alias, by alias. A row: {alias, title, note, access,
    listed, ssh, runs, link, node, check, checking, local}; ``node`` is {dot, line, grey, now, trend} (``monitor``)."""
    from covey.core import devices, nodes
    now = time.time() if now is None else now
    try:
        config = devices.current()
        listed = {**{alias: (device, True) for alias, device in config.devices.items()},
                  **{alias: (device, False) for alias, device in config.watched.items()}}
        error = ""
    except devices.DeviceConfigError as exc:
        listed, error = {}, " ".join(str(exc).split())[:300]
    if facts is None:
        facts, read_links = _read_node_facts(state_dir, now)
        if links is None:
            links = read_links
    watched = {row["alias"]: row for row in facts}
    link_map = links or {}
    checks = read_checks(state_dir, now) if checks is None else checks
    rows = []
    for alias in sorted(set(listed) | set(watched), key=lambda a: (a != nodes.LOCAL, a)):
        device, runs = listed.get(alias, (None, False))
        node = watched.get(alias)
        local = alias == nodes.LOCAL and device is None
        title = device.title if device is not None else ("本机" if local else str((node or {}).get("title") or alias))
        if device is None and node is not None and not local and title.endswith(f"（{alias}）"):
            title = title[:-len(f"（{alias}）")]
        shown = node_row(node) if node is not None else None
        check = checks.get(alias)
        rows.append({"alias": alias, "title": title, "note": device.note if device is not None else "",
                     "access": device.access if device is not None else "", "listed": device is not None,
                     "ssh": devices.ssh_text(device) if device is not None else "", "runs": runs,
                     "link": link_state(state_dir, alias, now) if runs else None,
                     "node": {**{key: shown[key] for key in ("dot", "line", "grey")},
                              **monitor(state_dir, alias, node, now, link=link_map.get(alias))}
                     if shown else None,
                     "check": check_state(state_dir, alias) if device is not None else None,
                     "checking": {"state": check.get("state"), "message": check.get("message") or ""}
                     if check and not check.get("adding") else None, "local": local})
    return rows, error


def nodes_tab(state_dir, gateway, now=None) -> dict:
    """设备: the nodes (``node_facts``) and the joins the page started (``items``, ``joins``: an older page's); v46 the rows
    of devices.json and the nodes joined by alias (``rows``), the devices being added (``adding``), whether a device may be added
    here (``can_add_device``: devices on) and a node (``can_add``: the hub's ``gateway`` listens)."""
    from covey.core import devices
    now = time.time() if now is None else now
    rows, links = _read_node_facts(state_dir, now)
    known = {r["alias"] for r in rows}
    joins = [{"alias": alias, "state": row.get("state"), "message": row.get("message") or ""}
             for alias, row in sorted(read_joins(state_dir).items()) if not (row.get("state") == "done" and alias in known)]
    checks = read_checks(state_dir, now)
    merged, error = device_rows(state_dir, now, facts=rows, links=links, checks=checks)
    listed = {row["alias"] for row in merged if row["listed"]}
    adding = [{"alias": alias, "state": row.get("state"), "message": row.get("message") or ""}
              for alias, row in sorted(checks.items())
              if row.get("adding") and not (row.get("state") == "done" and alias in listed)]
    machines = [row for row in merged if not row["local"]]
    writable = sum(1 for row in machines if row["listed"] and row["access"] == "write")
    online = sum(1 for row in merged if row["node"] and row["node"]["dot"] in ("ok", "tight"))
    parts = [f"{len(machines)} 台设备" if machines else "还没有设备"]
    if any(row["listed"] for row in machines):
        parts.append(f"可写 {writable} 台")
    if any(row["node"] for row in merged):
        parts.append(f"监控在线 {online} 台")
    # ``items``, ``joins``: an older page's (before v46, old contract R4); retire when every page in use says ``contract`` 46 or newer
    # (core/web_sync.py CONTRACT_VERSION, docs/compat.md 弃用预告).
    return {"summary": " · ".join(parts), "items": [node_row(r) for r in rows], "joins": joins,
            "can_add": getattr(gateway, "tls", None) is not None,
            "rows": merged, "adding": adding, "can_add_device": devices.enabled(), **({"error": error} if error else {})}


# -- 设备 (v46): devices.json changed by the page --------------------------------------------------------------------------------

def _one_line(value, limit, what) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or "\n" in value or "\r" in value or len(value.strip()) > limit:
        raise ValueError(f"{what}要是一行、最多 {limit} 个字")
    return " ".join(value.split())


def _access(value, default="read") -> str:
    if value in (None, ""):
        return default
    if value not in ("write", "read"):
        raise ValueError("可写还是只读要是 write 或 read")
    return value


def _entry(alias, *, title="", note="", access="read", ssh=None) -> dict:
    """A devices.json entry the page writes: its title, use and access, and ``ssh`` ((host, options), or None: only watched)."""
    entry = {"title": title or alias, "access": access, **({"note": note} if note else {})}
    if ssh is not None:
        host, options = ssh
        entry["ssh"] = {"host": host, **({"options": list(options)} if options else {})}
    return entry


def _wanted(alias) -> str:
    from covey.core import devices
    alias = str(alias or "").strip().lower()
    if not devices.ALIAS.match(alias):
        raise ValueError("名字只用小写字母、数字和 -，小写字母开头，最多 24 个")
    return alias


def _listed(alias) -> bool:
    from covey.core import devices
    config = devices.current()
    return alias in config.devices or alias in config.watched


def _on():
    from covey.core import devices
    if not devices.enabled():
        raise ValueError("尚未开启多设备功能，无法管理设备列表")


def _start(start, work, name):
    (start or (lambda job: threading.Thread(target=job, name=name, daemon=True).start()))(work)


def device_add(ctx, payload, start=None) -> str:
    """添加: a device of devices.json from the page, ``access`` read unless the page says write. With an ssh address the 体检
    (core/device_probe.py ``checkup``) runs off this thread first and the entry is written only when it passed (its state in
    CHECKS); without one the machine is only watched (its node) and written at once. The receipt."""
    from covey.core import device_probe, devices
    _on()
    alias = _wanted(payload.get("name"))
    title = _one_line(payload.get("title"), TITLE_MAX, "名字")
    note = _one_line(payload.get("note"), NOTE_MAX, "用途")
    access = _access(payload.get("access"))
    typed = _one_line(payload.get("ssh"), SSH_MAX, "ssh 地址")
    try:
        if _listed(alias):
            raise ValueError(f"设备名单里已经有 {alias}")
    except devices.DeviceConfigError as exc:
        raise ValueError(f"设备配置解析失败：{' '.join(str(exc).split())[:200]}") from None
    if (read_checks(ctx.state_dir).get(alias) or {}).get("state") == "checking":
        raise ValueError(f"{alias} 正在进行连接检测，请稍候")
    if not typed:
        devices.update(lambda raw: {**raw, "devices": {**(raw.get("devices") or {}),
                                                       alias: _entry(alias, title=title, note=note, access=access)}})
        return f"已添加设备：{alias}（未填 SSH，仅支持监控）"
    ssh = devices.split_ssh(typed)  # ValueError: said as it is.
    entry = _entry(alias, title=title, note=note, access=access, ssh=ssh)
    try:
        current = devices.raw()
        candidate = devices.parse(json.dumps({**(current or {"schema": devices.SCHEMA}),
                                                            "devices": {**(current.get("devices") or {}), alias: entry}}))
    except (devices.DeviceConfigError, devices.Unwritable) as exc:
        raise ValueError(" ".join(str(exc).split())[:300]) from None
    write_check(ctx.state_dir, alias, state="checking", message="", adding=True)

    def work():
        try:
            result = device_probe.checkup(candidate, alias, state_dir=Path(ctx.state_dir))
            if not result.ok:
                write_check(ctx.state_dir, alias, state="failed", message=result.explain().replace("\n", " ")[:300], adding=True)
                return

            def add(raw):
                found = raw.get("devices") or {}
                return raw if alias in found else {**raw, "devices": {**found, alias: entry}}
            devices.update(add)
            write_check(ctx.state_dir, alias, state="done", message=result.explain()[:300], adding=True)
        except Exception as exc:  # noqa: BLE001 - said on the page
            write_check(ctx.state_dir, alias, state="failed", message=f"连接检测异常：{str(exc)[:200]}", adding=True)

    _start(start, work, f"web-device-add-{alias}")
    return f"正在检测 {alias} 的 SSH 连接，通过后将自动加入设备列表"


def device_set(ctx, payload) -> str:
    """改: a listed device's 名字, 用途, 可写 / 只读 and ssh, those given (an ssh only replaced, never taken away here). The receipt."""
    from covey.core import devices
    _on()
    alias = _wanted(payload.get("alias"))
    changes, words = {}, []
    if payload.get("title") is not None:
        changes["title"] = _one_line(payload.get("title"), TITLE_MAX, "名字") or alias
        words.append("名字")
    if payload.get("note") is not None:
        changes["note"] = _one_line(payload.get("note"), NOTE_MAX, "用途")
        words.append("用途")
    if payload.get("access") is not None:
        changes["access"] = _access(payload.get("access"))
        words.append("可写还是只读")
    ssh = None
    if payload.get("ssh") is not None:
        ssh = devices.split_ssh(_one_line(payload.get("ssh"), SSH_MAX, "ssh 地址"))
        words.append("ssh")
    if not words:
        raise ValueError("没有要改的项")

    def change(raw):
        found = dict(raw.get("devices") or {})
        if alias not in found or not isinstance(found[alias], dict):
            raise ValueError(f"设备名单里没有 {alias}")
        entry = {**found[alias], **changes}
        if not entry.get("note"):
            entry.pop("note", None)
        if ssh is not None:
            entry["ssh"] = {**(entry.get("ssh") if isinstance(entry.get("ssh"), dict) else {}), "host": ssh[0]}
            entry["ssh"].pop("options", None)
            if ssh[1]:
                entry["ssh"]["options"] = list(ssh[1])
        found[alias] = entry
        return {**raw, "devices": found}
    try:
        devices.update(change)
    except devices.Unwritable as exc:
        raise ValueError(" ".join(str(exc).split())[:300]) from None
    return f"已改 {alias}：" + "、".join(words)


def device_remove(ctx, gateway, payload) -> str:
    """移除: the device out of devices.json (its records under ``devices/<别名>/`` kept) and a node of the same alias revoked (the hub's
    ``gateway`` tells it at once when it is connected). The receipt."""
    from covey.core import devices, nodes
    alias = _wanted(payload.get("alias"))
    removed = False

    def change(raw):
        nonlocal removed
        found = dict(raw.get("devices") or {})
        removed = found.pop(alias, None) is not None
        return {**raw, "devices": found} if removed else raw
    try:
        if devices.config_path().exists():
            devices.update(change)
    except devices.Unwritable as exc:
        raise ValueError(" ".join(str(exc).split())[:300]) from None
    revoked = alias != nodes.LOCAL and alias in nodes.active(ctx.state_dir) and nodes.revoke(ctx.state_dir, alias)
    if revoked and gateway is not None:
        gateway.revoke_now(alias)
    if not removed and not revoked:
        raise ValueError(f"{alias} 已经不在了")
    words = (["已从设备名单去掉"] if removed else []) + (["撤销了它的监控节点"] if revoked else [])
    return f"{alias}：" + "，".join(words) + ("；它的记录留着" if removed else "")


def device_check(ctx, payload, start=None) -> str:
    """体检 of a listed device with ssh (core/device_probe.py ``checkup``), off this thread; its state in CHECKS, its outcome in the
    device's ``profile.json``. The receipt."""
    from covey.core import device_probe, devices
    _on()
    alias = _wanted(payload.get("alias"))
    try:
        config = devices.current()
    except devices.DeviceConfigError as exc:
        raise ValueError(f"设备配置解析失败：{' '.join(str(exc).split())[:200]}") from None
    if alias in config.watched:
        raise ValueError(f"{alias} 未配置 SSH，仅支持状态查看，无法检测")
    if alias not in config.devices:
        raise ValueError(f"设备列表中没有 {alias}")
    if (read_checks(ctx.state_dir).get(alias) or {}).get("state") == "checking":
        return f"{alias} 正在连接检测中"
    write_check(ctx.state_dir, alias, state="checking", message="")

    def work():
        try:
            result = device_probe.checkup(config, alias, state_dir=Path(ctx.state_dir))
            write_check(ctx.state_dir, alias, state="done" if result.ok else "failed",
                        message=result.explain().replace("\n", " ")[:300])
        except Exception:  # noqa: BLE001 - said on the page
            write_check(ctx.state_dir, alias, state="failed", message="连接检测异常")

    _start(start, work, f"web-device-check-{alias}")
    return f"正在检测 {alias} 的 SSH 连接，结果将显示在设备页"


def node_add(ctx, gateway, payload, log, start=None) -> str:
    """添加 by ssh through the hub's ``gateway``: the address checked (core/devices.py ``ssh_words``), the join opened, the ssh run off
    this thread (``ssh_join``, its lines to ``log``); the receipt says it started."""
    from covey.app.nodes.node_gateway import paste_command
    from covey.core import devices, nodes
    if gateway.tls is None:
        raise ValueError("监控服务尚未就绪，请稍后再试")
    alias = str(payload.get("name") or "").strip().lower()
    title = str(payload.get("title") or "").strip()[:40]
    typed = str(payload.get("ssh") or "").strip()
    if not typed:
        raise ValueError("只能通过 SSH 添加：请填这台设备的 SSH 地址")
    args = devices.ssh_words(typed)  # ValueError: said as it is.
    token = nodes.open_join(ctx.state_dir, alias, title or alias, via="ssh")
    command = paste_command(gateway.address, gateway.tls.spki, token)
    write_join(ctx.state_dir, alias, state="joining", message="")

    def join():
        try:
            notice = ssh_join(log, alias, args, command)
        except Exception:  # noqa: BLE001 - said on the page
            notice = f"⚠️ 经 SSH 安装 {alias} 失败"
        ok = notice.startswith(("✓", "✅"))
        write_join(ctx.state_dir, alias, state="done" if ok else "failed", message=notice.lstrip("✓✅⚠️ ").strip())

    (start or (lambda work: threading.Thread(target=work, name=f"web-node-join-{alias}", daemon=True).start()))(join)
    return f"正在经 SSH 登录 {alias} 安装监控节点（最多 {SSH_SECONDS} 秒），结果将显示在设备页"


def node_remove(ctx, gateway, payload) -> str:
    """移除: the node revoked and told at once by the hub's ``gateway`` when it is connected."""
    from covey.core import nodes
    alias = str(payload.get("alias") or "")
    if not alias or alias == nodes.LOCAL:
        raise ValueError("本机不能移除")
    if not nodes.revoke(ctx.state_dir, alias):
        raise ValueError(f"{alias} 已经不在了")
    gateway.revoke_now(alias)
    return f"已移除 {alias}（监控节点将在连接时自动卸载）"


# -- 代答 ------------------------------------------------------------------------------------------------------------------------

# When a model row of 代答 takes effect (``when``, T970): new contact topics are bound to it, idle ones moved over (app/proxy/proxy.py sync_topics).
PROXY_WHEN = "新联系人立即生效，已有对话空闲时切换"
PROXY_REPLY_CHECK = "proxy_reply_check"
REPLY_CHECK_OPTIONS = (("count", "仅记录，照常发送（默认）"), ("hold", "命中时先拦下，等你确认"), ("off", "关闭"))


def proxy_tab(ctx, panel, row, limit) -> dict:
    """代答, as the bot menu's card reads it: no contact's messages, only who is on the whitelist."""
    from covey.app.launch_models import available_models
    from covey.cards.proxy_panel import kind_label, model_rows
    from covey.core import proxy as records
    proxy = panel.proxy
    settings = proxy.settings(ctx)
    choices = available_models(proxy.topics, ctx)
    seen = proxy.web_login.login_seen
    problems = ([] if settings.get("user_profile") else ["代答还读不到你的消息：部署没配好你的飞书身份（COVEY_PROXY_PROFILE）"]) \
        + list(proxy.web.problems(ctx, settings) or ())
    contacts = records.read_contacts(ctx.state_dir)
    groups = {}
    for contact in contacts:
        source = records.source_of(contact)
        if source and contact.get("source_name"):
            groups[source] = contact["source_name"]
    enabled = bool(settings.get("enabled"))
    paused = sum(1 for c in contacts if c.get("paused"))
    held = proxy_held(records.read_batches(ctx.state_dir, statuses=("held",), readonly=True))

    def shown_rows(saved):
        return [{**row(each), "editable": True, "when": PROXY_WHEN}
                for each in model_rows(saved, choices, panel.current(saved, choices), limit)]
    check_mode = records.reply_check_mode(ctx.state_dir)
    reply_check = {"key": "p_reply_check", "kind": PROXY_REPLY_CHECK, "label": "发前检查",
                   "current": check_mode, "text": dict(REPLY_CHECK_OPTIONS).get(check_mode, check_mode),
                   "options": [{"value": v, "text": t} for v, t in REPLY_CHECK_OPTIONS],
                   "editable": True, "when": "下一条代答回复起生效"}
    return {"summary": " · ".join(["开着" if enabled else "关着", f"白名单 {len(contacts)} 个"] + ([f"暂停 {paused} 个"] if paused else [])),
            "enabled": enabled, "group": settings.get("group_name") or "", "login_ok": bool(enabled and seen and seen[0]),
            # T1001: ok, out (the sender's last +status said logged out) or unknown (off, or not checked yet).
            "login": "unknown" if not (enabled and seen) else "ok" if seen[0] else "out",
            # T1001: the page may start the QR login itself (a sender whose login takes on_qr), and how that login stands.
            "login_web": bool(getattr(proxy.web_login, "WEB_QR", False)), **web_login_state(ctx.state_dir),
            "problems": problems,
            # Every model row is the page's to change, through the card's ``pick`` (``proxy_change``), not the 设置 rows' EDITABLE.
            "rows": shown_rows(settings),
            "reply_check": reply_check,
            **({"next": ahead} if (ahead := proxy_next(panel, settings, choices, shown_rows)) else {}),
            "contacts": [{"key": c["key"], "name": c.get("name") or "", "kind": kind_label(c), "paused": bool(c.get("paused")),
                          "from": groups.get(records.source_of(c) or "", ""), **proxy_targets(c), **held.get(c["key"], {})}
                         for c in contacts]}


PROXY_HELD_SHOWN = 3  # The held replies a contact's row carries, newest first.
PROXY_HELD_CHARS = 2000


def proxy_targets(contact) -> dict:
    """A whitelisted contact's ``target_chat_id`` and ``target_open_id`` (data contract v95): the chat and the person as the platform
    names them, so the page's chat area knows which chat 代答 is on for (代答中 or 已暂停) and pauses it from there."""
    out = {}
    target, chat = str(contact.get("target") or ""), str(contact.get("chat_id") or "")
    if contact.get("kind") == "p2p" and target:
        out["target_open_id"] = target
    if chat or (contact.get("kind") == "group" and target):
        out["target_chat_id"] = chat or target
    return out


def proxy_held(batches) -> dict:
    """{contact key: {``held``: [{id, text, at, reason?}]}} of the 代答 replies held back and not sent (the 重新发送 card's, or
    those the reply check stopped), newest first, PROXY_HELD_SHOWN at most a contact (``held_more`` counts the rest), each text cut
    at PROXY_HELD_CHARS with an ellipsis: the page offers one in the chat's input box, for the owner to change and send himself."""
    found = {}
    for batch in sorted(batches, key=lambda b: b.get("updated_at") or 0, reverse=True):
        text = str(batch.get("reply") or "").strip()
        key = str(batch.get("contact") or "")
        if not text or not key:
            continue
        row = found.setdefault(key, {"held": []})
        if len(row["held"]) >= PROXY_HELD_SHOWN:
            row["held_more"] = row.get("held_more", 0) + 1
            continue
        at = batch.get("updated_at")  # A batch's every move stamps it (core/proxy.py new_batch, history).
        entry = {"id": str(batch.get("id") or ""),
                 "text": text if len(text) <= PROXY_HELD_CHARS else text[:PROXY_HELD_CHARS - 1] + "…",
                 "at": round(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else 0}
        reason = cut(batch.get("reason"), 200)
        if reason:
            entry["reason"] = reason
        row["held"].append(entry)
    return found


def proxy_next(panel, settings, choices, shown_rows) -> dict:
    """``next`` of 代答's model rows (T1001): {Harness option: the rows once it is picked}, as the card's ``pick`` and ``save`` work
    it out (app/proxy/proxy_panel.py ``harness_key``, ``saved_model``), nothing written; the page swaps them in the moment the owner picks.
    {} when none can be said (a panel of an older release, nothing offered)."""
    from covey.core.menu_choice import tiers
    if not hasattr(panel, "harness_key") or not hasattr(panel, "saved_model"):
        return {}
    current = panel.current(settings, choices)
    here = (current[0].partition(":")[0] if current else "") or settings.get("harness") or ""
    ahead = {}
    for option in tiers(choices, here)[0]:
        if option == here:
            continue
        key = panel.harness_key(settings, choices, option)
        if key not in choices or key == (current or ("",))[0]:
            continue
        harness, model, effort = panel.saved_model(choices[key], "")
        ahead[option] = shown_rows({**settings, "harness": harness, "model": model, "effort": effort})
    return ahead


def web_login_state(state_dir, now=None) -> dict:
    """``{"qr": {state, at, until?, image?, words?}}`` of the page's QR login (app/proxy/proxy_commands.py cmd_web_login) for an hour after it
    started, else {}; a QR past its ``until`` is said to have expired, its image left out."""
    from covey.app.proxy.proxy_commands import WEB_LOGIN
    from covey.core import proxy as records
    now = time.time() if now is None else now
    found = read_object(records.proxy_dir(state_dir) / WEB_LOGIN)
    if not isinstance(found, dict) or not isinstance(found.get("at"), (int, float)) or now - found["at"] > 3600:
        return {}
    state = str(found.get("state") or "")
    if state == "waiting" and now > float(found.get("until") or 0):
        return {"qr": {"state": "failed", "at": found["at"], "words": "二维码过期了，再点一次扫码登录"}}
    if state not in ("starting", "waiting", "ok", "failed"):
        return {}
    shown = {"state": state, "at": found["at"]}
    shown.update({key: found[key] for key in ("until", "words") if found.get(key)})
    if state == "waiting" and str(found.get("image") or "").startswith("data:image/png;base64,"):
        shown["image"] = found["image"]
    return {"qr": shown}


def proxy_add(ctx, panel, query, *, group_members: bool = False, email_only: bool = False) -> str:
    """添加联系人或群到代答白名单：兼容旧版 email 参数（严格邮箱校验）与新版 query 参数（姓名、邮箱、群名或 ou_/oc_ ID，可批量加入群成员）。"""
    from covey.app.proxy.proxy_commands import EMAIL
    from covey.core import proxy as records
    proxy = panel.proxy
    raw = str(query or "").strip()
    if email_only:
        if not EMAIL.fullmatch(raw) or len(raw) > 200:
            raise ValueError("邮箱格式不对")
    elif not raw or len(raw) > 200:
        raise ValueError("请输入姓名、邮箱、群名或 ou_/oc_ ID")
    settings = proxy.settings(ctx)
    if not settings.get("user_profile"):
        raise ValueError("部署没配好你的飞书身份（COVEY_PROXY_PROFILE），查不了联系人")
    profile = settings["user_profile"]
    if (email_only or EMAIL.fullmatch(raw)) and not group_members:
        item, = proxy.commands.lookup(profile, [(raw, [raw])])
        people = [c for c in item["candidates"] if c["kind"] == "p2p" and c.get("email", "").lower() == raw.lower()]
        if item["state"] == "error":
            raise ValueError(f"没查成：{item.get('error') or '通讯录查询失败'}")
        if len(people) != 1:
            raise ValueError("没找到这个邮箱" if not people else "这个邮箱对上了不止一个人，请改用姓名或飞书 ID")
        return proxy.commands.add_contact(ctx, settings, people[0])

    if len(records.parse_names(raw)) > 1:
        raise ValueError("一次只能添加一个联系人或群")
    item = proxy.commands.lookup(profile, [(raw, [raw])])[0]
    if item["state"] == "error":
        raise ValueError(f"没查成：{item.get('error') or '通讯录查询失败'}")
    candidates = item.get("candidates") or []
    if group_members:
        candidates = [c for c in candidates if c["kind"] == "group"]
    if not candidates:
        raise ValueError("没找到匹配的群" if group_members else f"没找到“{raw}”，请核对姓名、邮箱或飞书 ID")
    if item["state"] != "unique" or len(candidates) > 1:
        hints = []
        for c in candidates[:4]:
            tag = c["email"] if c["kind"] == "p2p" and "email" in c and c["email"] else c["target"]
            hints.append(f"{c['name']}（{tag}）" if tag else c["name"])
        more = f" 等 {len(candidates)} 个" if len(candidates) > 4 else ""
        prefix = "找到近似结果，请核对后输入完整姓名、邮箱或飞书 ID：" if len(candidates) == 1 else "匹配到多个结果，请填更精确的邮箱或飞书 ID："
        raise ValueError(prefix + "、".join(hints) + more)
    picked = candidates[0]
    if picked["kind"] == "group" and group_members:
        users, total, _bots, whole = proxy.commands.group_members(profile, picked["target"])
        owner_id = str(settings.get("owner_user_id") or "")
        founds = [{"kind": "p2p", "target": u["open_id"], "name": u["name"] or u["open_id"]}
                  for u in users if u["open_id"] != owner_id]
        if not founds:
            raise ValueError(f"群“{picked['name']}”里没有可加入的其他成员")
        source = {"chat_id": picked["target"], "name": picked["name"]}
        added, listed = proxy.commands.add_contacts(ctx, settings, founds, source=source)
        extra = f"（群共 {total} 人，列表未拉全）" if not whole else ""
        if not added:
            return f"群“{picked['name']}”的 {len(listed)} 位成员都已在白名单{extra}。"
        skipped = f"，另有 {len(listed)} 位已在白名单" if listed else ""
        return f"已从群“{picked['name']}”加入 {len(added)} 位成员{skipped}{extra}。"
    return proxy.commands.add_contact(ctx, settings, picked)


def proxy_change(ctx, panel, payload) -> str:
    """开启, 关闭, 添加 (by e-mail/query/group), 扫码登录, a model row, 暂停, 恢复, 移除: the card's own (app/proxy/proxy_panel.py, app/proxy/proxy_commands.py)."""
    from covey.cards import proxy_panel as cards
    proxy = panel.proxy
    op = str(payload.get("op") or "")
    try:
        if op == "enable":
            if proxy.settings(ctx).get("enabled"):
                return "代答已经是开启的"
            return proxy.commands.cmd_enable(ctx, "", "", "")
        if op == "disable":
            if not proxy.settings(ctx).get("enabled"):
                return "代答已经是关闭的"
            return proxy.commands.cmd_disable(ctx, "", "", "")
        if op == "add":
            has_query = payload.get("query") is not None
            target = payload.get("query") if has_query else payload.get("email")
            return proxy_add(ctx, panel, target, group_members=bool(payload.get("group_members")), email_only=not has_query)
        if op == "login":
            return proxy.commands.cmd_web_login(ctx)
        if op == "row":
            kind = payload.get("kind")
            if kind == PROXY_REPLY_CHECK:
                from covey.core import proxy as records
                mode = records.parse_reply_check(payload.get("option"))
                if mode is None:
                    raise ValueError("发前检查选项不合法")
                with records.LOCK:
                    saved = records.read_settings(ctx.state_dir)
                    records.write_settings(ctx.state_dir, {**saved, "reply_check": mode})
                return "已保存：下一条代答回复起照这个来"
            if kind not in (cards.HARNESS, cards.PROVIDER, cards.TIER_MODEL, cards.TIER_BUDGET):
                raise ValueError("没有这一行")
            words = panel.pick(ctx, kind, payload.get("option"))
            if words.startswith("⚠️"):
                raise ValueError(words.removeprefix("⚠️").strip())
            return words.removeprefix("✓").strip()
        if op in ("pause", "resume", "remove"):
            from covey.core import proxy as records
            key = str(payload.get("contact") or "")
            contact = next((c for c in records.read_contacts(ctx.state_dir) if c["key"] == key), None)
            if contact is None:
                raise ValueError("白名单里已经没有这个人了")
            if op == "remove":
                return proxy.commands.cmd_remove(ctx, key, "", "")
            if bool(contact.get("paused")) == (op == "pause"):
                return f"{contact.get('name') or '这个人'} 已经是{'暂停' if op == 'pause' else '运行中'}的了"
            return proxy.commands.set_paused(ctx, key, op == "pause")
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 - the card says the same: 未完成
        raise ValueError(f"没有完成：{exc}") from None
    raise ValueError("不认识的代答操作")
