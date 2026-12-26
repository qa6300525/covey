"""The doctor's report (service/doctor.py ``diagnose``) said in plain Chinese for a person at a terminal, with the next step.

``covey_doctor.py`` prints these lines instead of its JSON when its output is a terminal (or with ``--summary``); a pipe, a
script and ``--json`` get the JSON as before. ``lines(report, ...)``: a title, the conclusion (都正常, or how many parts need a
look), one row a part (the Manager, each service of the root, its switches, how long Claude Code keeps sessions, its
devices, the self-hosted page, start at boot, each Harness's last probe), each fault or warning followed by ``下一步：`` and a command to run, and
where the full report is. A row's mark: ``✓`` fine, ``✗`` a fault, ``!`` to know, ``·`` only said.

Only the report's fields are read: nothing is asked of a process, a model or Feishu here, and no value of an environment
variable is shown but the switches' (core/switches.py ``shown`` already hides what may be a secret). The 设置 card's 诊断 tab
(app/doctor_panel.py, cards/doctor_card.py) says the same parts for one bot in the same words. Standard library only.
"""
from __future__ import annotations

import time

from covey.core import keychain

OK, FAULT, NOTE, INFO = "✓", "✗", "!", "·"
ENTRY = "python3 -B bin/covey_doctor.py"
SERVICE = "python3 -B bin/covey_service.py"
HARNESS_NAMES = {"claude": "Claude Code", "codex": "Codex"}
BOOT_MODES = {"systemd-user": "systemd 用户服务", "launchd": "launchd 用户代理", "cron": "crontab 的 @reboot 一行"}
LOST = {"stalled": "卡住了", "disconnected": "断开了", "unresponsive": "没有回应"}
REQUIRED = ("im.message.receive_v1", "card.action.trigger")
# What to do about a Harness probe that did not get through, by core/harness_probe.py's reason.
LOGIN = {"claude": "在这台机器的终端里运行 claude，按提示登录（用 API key 的写进 ~/.claude/settings.json 的 env）",
         "codex": "在这台机器的终端里运行 codex login"}
PROBE_NEXT = {
    "not_installed": "装法见 docs/harnesses.md「安装和登录 Harness」",
    "network": "设好代理再试：export HTTPS_PROXY=http://主机:端口，服务里也要有，见 docs/troubleshooting.md「机器要代理才能连模型」",
    "timeout": "多半是网络或代理：见 docs/troubleshooting.md「机器要代理才能连模型」",
}


def clock(stamp) -> str:
    """HH:MM today, MM-DD HH:MM before; '' without a time."""
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or stamp <= 0:
        return ""
    today = time.localtime(stamp)[:3] == time.localtime()[:3]
    return time.strftime("%H:%M" if today else "%m-%d %H:%M", time.localtime(stamp))


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def manager_row(manager, root_arg, state="") -> tuple:
    lag = _dict(manager).get("lag")
    if isinstance(lag, (int, float)) and not isinstance(lag, bool) and lag < 120:
        kc = _dict(_dict(manager).get("keychain"))
        if kc and kc.get("ok") is False and kc.get("reason") not in ("probe_unavailable", "no_keychain_dir"):
            return (NOTE, f"服务管理器在运行（巡检延迟 {round(lag, 1)} 秒），但当前拿不到 macOS 登录钥匙串（{kc.get('reason')}）",
                    "确认本机桌面已登录解锁后，在终端运行：launchctl kickstart -k gui/$(id -u)/com.covey.manager")
        return OK, f"服务管理器在运行（巡检延迟 {round(lag, 1)} 秒）", ""
    return (FAULT, "服务管理器没有回应：机器人退出了没人拉起",
            f"{SERVICE}{root_arg} start --state-dir {state or '<状态目录>'}（顺带拉起服务管理器）")


def bridge_problems(row) -> list:
    """What is wrong with a running service, in words, from its row of the report."""
    problems = []
    bridge = row.get("bridge") if isinstance(row.get("bridge"), dict) else None
    if not row.get("alive"):
        problems.append("进程不在")
    elif bridge is None:
        problems.append("进程在，但没有回应健康检查")
    if bridge:
        lost = _dict(bridge.get("remote_connection")).get("status")
        if lost in LOST:
            problems.append(f"和飞书的连接{LOST[lost]}")
        consumers = _dict(bridge.get("consumers"))
        down = [key for key in REQUIRED if consumers and not _dict(consumers.get(key)).get("ready")]
        if down:
            problems.append("收" + "和".join("消息" if key == REQUIRED[0] else "卡片点击" for key in down) + "的连接没就绪")
        stopped = sorted(name for name, alive in _dict(bridge.get("workers")).items() if alive is False)
        if stopped:
            problems.append("后台部件停了：" + "、".join(stopped))
        retrying = [
            row for row in (bridge.get("worker_health") or ())
            if isinstance(row, dict) and int(row.get("consecutive_failures") or 0) > 0
        ]
        if retrying:
            items = [
                f"{row.get('name')}（连续 {row.get('consecutive_failures')} 次，退避 {row.get('backoff_seconds')}s，{row.get('last_error') or '异常'}）"
                for row in retrying[:5]
            ]
            problems.append("后台部件连续出错退避中：" + "、".join(items))
    events = _dict(row.get("events"))
    if events.get("status") == "unavailable":
        problems.append("读不到 lark-cli 的事件状态" + (f"（退出码 {events['exit_code']}）" if events.get("exit_code") else ""))
    elif events.get("owned_required_consumers") is False and not any("连接没就绪" in p for p in problems):
        problems.append("收消息或卡片点击的连接没就绪")
    if events.get("dropped"):
        problems.append(f"丢了 {events['dropped']} 个事件")
    if row.get("permission_env"):
        problems.append("清单里留着已不生效的权限变量")
    if row.get("keychain_stale"):
        problems.append(keychain.reason_words(row["keychain_stale"]))
    if not problems and _dict(bridge).get("status") == "degraded":
        problems.append("有部件不正常")
    if not problems and bridge and _dict(bridge).get("status") == "ready":
        problems.append("新的一代还没接上（刚改过设置或升级过时会这样）")
    return problems


def service_rows(row, state, root_arg) -> list:
    """The rows of one service of the report: itself, then what it has (switches, Claude Code's sessions, devices)."""
    state_arg = f" --state-dir {state}" if state else " --state-dir <状态目录>"
    log = f"{state}/bridge.log" if state else "<状态目录>/bridge.log"
    name = state.rstrip("/").rsplit("/", 1)[-1] if state else str(row.get("id") or "?")[:12]
    generation = f"第 {row['generation']} 代，" if row.get("generation") is not None else ""
    permission = "；".join(str(line) for line in row.get("permission_env") or ())
    fix_permission = "按 docs/troubleshooting.md「权限变量让诊断或部署失败」去掉它们，再重新注册服务"
    rows = []
    if row.get("status") == "stopped":
        if permission:
            rows.append((NOTE, f"机器人 {name} 已停用，清单里留着已不生效的权限变量：{permission}", fix_permission))
        else:
            rows.append((INFO, f"机器人 {name} 已停用", f"要启用：{SERVICE}{root_arg} start{state_arg}"))
    elif row.get("status") == "ready":
        rows.append((OK, f"机器人 {name} 正常：{generation}收消息和卡片点击都连着", ""))
    else:
        problems = bridge_problems(row)
        if permission:
            next_step = fix_permission + f"（{permission}）"
        elif row.get("keychain_stale"):
            next_step = f"确认无在途任务阻塞后重启机器人：{SERVICE}{root_arg} restart{state_arg}（空闲时管理器也会自动重启）"
        elif any(p.startswith("新的一代") for p in problems):
            next_step = f"半分钟后再运行一次 {ENTRY}"
        else:
            next_step = (f"看日志最后几行：tail -n 50 {log}；一直不好就 {SERVICE}{root_arg} restart{state_arg}"
                         "（见 docs/troubleshooting.md）")
        rows.append((FAULT, f"机器人 {name} 有问题：{generation}{'；'.join(problems)}", next_step))
    pairs = [pair for pair in row.get("switches") or () if isinstance(pair, (list, tuple)) and len(pair) == 2]
    if pairs:
        rows.append((INFO, f"设了 {len(pairs)} 个可选开关：" + "、".join(f"{key}={value}" for key, value in pairs),
                     ""))
    else:
        rows.append((INFO, "没设可选开关，功能都按代码默认", ""))
    cleanup = _dict(row.get("claude_cleanup"))
    if cleanup.get("state") in ("low", "missing"):
        hint = str(cleanup.get("hint") or "")
        rows.append((NOTE, f"Claude Code 只保留最近 {cleanup.get('days')} 天的会话：更早的话题接不上、回退不了",
                     hint.split("；", 1)[-1]))
    elif cleanup.get("state") == "ok":
        rows.append((OK, f"Claude Code 会话保留 {cleanup.get('days')} 天", ""))
    elif cleanup:
        rows.append((INFO, "没读出 Claude Code 保留会话几天（它默认只留 30 天）", ""))
    rows += model_overrides_rows(_dict(row.get("model_overrides")))
    devices = _dict(row.get("devices"))
    if devices:
        found = _dict(devices.get("devices"))
        failed = sorted(alias for alias, one in found.items() if not _dict(_dict(one).get("check")).get("ok"))
        if devices.get("status") == "ready":
            rows.append((OK, f"设备自检都通过（{len(found)} 台）", ""))
        elif failed:
            rows.append((NOTE, "设备自检没通过：" + "、".join(failed),
                         f"python3 -B bin/covey_devices.py{state_arg} check {failed[0]}"))
        else:
            rows.append((NOTE, "设备读不出来", "看 docs/operations.md「多设备」"))
    rows += web_rows(_dict(row.get("web_selfhost")))
    custom = _dict(row.get("agy_custom_agents"))
    if custom.get("found"):  # service/doctor.py agy_custom_row: agy bills these agents' requests at four times the quota.
        rows.append((NOTE, "Antigravity 有自定义 agent，用到它的对话按 4 倍扣额度：" + "；".join(map(str, custom["found"])),
                     str(custom.get("advice") or "")))
    rows += project_memory_rows(_dict(row.get("project_memory")))
    return rows


def model_overrides_rows(found) -> list:
    """External model overrides row (service/doctor.py ``model_overrides_row``); [] when clean."""
    items = [item for item in (found or {}).get("items") or () if isinstance(item, dict)]
    if not items:
        return []
    headline = str(found.get("headline") or "检测到外部配置固定了 Claude Code 模型版本")
    parts = []
    for item in items:
        summary = str(item.get("summary") or "").strip()
        src = str(item.get("source_label") or "").strip()
        var = str(item.get("var") or "").strip()
        where = f"{src} {var}".strip() if var else src
        if summary and where:
            parts.append(f"{summary}（{where}）")
        elif summary or where:
            parts.append(summary or where)
    steps = [str(step).strip() for step in (found.get("steps") or ()) if str(step).strip()]
    next_step = " ".join(f"{idx}. {text}" for idx, text in enumerate(steps, 1)) if steps else "按设置页「模型」区指引手动解除外部覆写"
    return [(NOTE, f"{headline}：{'；'.join(parts)}", next_step)]


def project_memory_rows(found) -> list:
    """Project memory waterline diagnostics (service/doctor.py ``project_memory_row``): read-only NOTE lines when
    active projects exceed the effective-memory waterline or ended/long-paused projects still have unarchived memory."""
    if not found:
        return []
    rows = []
    over = [one for one in (found.get("over_waterline") or ()) if isinstance(one, dict)]
    if over:
        limit = int(_dict(found.get("thresholds")).get("active_entries") or 50)
        shown = "、".join(
            f"{one.get('name') or one.get('project_id') or '?'}（{int(one.get('active_entries') or 0)} 条）"
            for one in over[:3]
        )
        more = f" 等 {len(over)} 个" if len(over) > 3 else ""
        rows.append((
            NOTE,
            f"有 {len(over)} 个活跃专项的有效记忆超过 {limit} 条水位：{shown}{more}",
            "确认后在网页「记忆」或专项页压实清理（只读诊断，不会自动删改）",
        ))
    archive = [one for one in (found.get("needs_archive") or ()) if isinstance(one, dict)]
    if archive:
        done_n = sum(1 for one in archive if one.get("reason") == "done")
        paused_n = sum(1 for one in archive if one.get("reason") == "long_paused")
        parts = []
        if done_n:
            parts.append(f"已结项 {done_n} 个")
        if paused_n:
            parts.append(f"长期暂停 {paused_n} 个")
        summary = "、".join(parts) or f"共 {len(archive)} 个"
        shown = "、".join(
            f"{one.get('name') or one.get('project_id') or '?'}（{int(one.get('active_entries') or 0)} 条）"
            for one in archive[:3]
        )
        more = f" 等 {len(archive)} 个" if len(archive) > 3 else ""
        rows.append((
            NOTE,
            f"有 {len(archive)} 个待归档专项仍保留未归档有效记忆（{summary}）：{shown}{more}",
            "确认后在网页「记忆」或专项页压实归档（只读诊断，不会自动删改）",
        ))
    return rows


def web_rows(web) -> list:
    """The self-hosted page's rows (service/web_selfhost.py ``check``): one line when all is well, else one a problem; [] when the
    service does not run one."""
    if not web:
        return []
    problems = [p for p in web.get("problems") or () if isinstance(p, dict)]
    rows = [(NOTE if p.get("level") == "note" else FAULT, str(p.get("what") or "自托管网页有问题"), str(p.get("next") or "")) for p in problems]
    if any(mark == FAULT for mark, _, _ in rows):
        return rows
    public = _dict(web.get("public"))
    text = f"自托管网页在运行：本机 {web.get('url')}"
    if public:
        names = public.get("names") or ["?"]
        host = f"[{names[0]}]" if ":" in str(names[0]) else names[0]
        until = str(public.get("not_after") or "")[:10]
        text += f"，公网 https://{host}:{public.get('port')}/（{'自签证书' if public.get('tls') == 'self-signed' else '自己的证书'}"
        text += f"到 {until}）" if until else "）"
    return [(OK, text, ""), *rows]


def boot_row(boot, root_arg) -> tuple:
    status, mode = boot.get("status"), boot.get("mode")
    hint = boot.get("hint") if isinstance(boot.get("hint"), str) else ""
    linger = hint.rsplit(": ", 1)[-1] if "enable-linger" in hint else ""  # service/install.py linger_hint's command
    if status == "ready" and boot.get("autostart") is False:
        return NOTE, "开机不会自动拉起：这台机器没有可用的托管方式", "重启机器后要重新运行 ./install"
    if status == "ready" and linger:
        return NOTE, "开机自启注册好了，但退出登录后用户服务会停、开机也不起", f"运行 {linger}"
    if status == "ready":
        return OK, "开机会自动拉起（" + BOOT_MODES.get(mode, "扩展提供的托管") + "）", ""
    if status == "degraded":
        more = f"；还要运行 {linger}" if linger else ""
        return FAULT, "开机自启没装好", f"重新运行 ./install 装好它{more}（docs/operations.md「服务托管」）"
    return (NOTE, "开机自启没核实：没找到托管的回执",
            f"./install 会注册；或 python3 -B bin/covey_service_install.py{root_arg} --mode auto --activate")


def harness_rows(probes, probed) -> list:
    rows = []
    for name, probe in sorted(_dict(probes).items()):
        probe = _dict(probe)
        shown, when = HARNESS_NAMES.get(name, name), clock(probe.get("checked_at"))
        at = f"（{when} 测的）" if when else ""
        if probe.get("ok"):
            rows.append((OK, f"{shown} 能调通{at}", ""))
            continue
        reason = probe.get("reason")
        detail = f"：{probe['detail']}" if probe.get("detail") else ""
        advice = probe.get("advice") or "调用失败"
        if reason == "not_logged_in":
            next_step = LOGIN.get(name, f"在这台机器上登录 {shown}")
        else:
            next_step = PROBE_NEXT.get(reason, "看上面它说了什么")
        rows.append((FAULT, f"{shown} 调不通{at}：{advice}{detail}", f"{next_step}；好了再运行 {ENTRY} --probe-harnesses"))
    if not rows:
        rows.append((INFO, "还没测过模型能不能调通", f"{ENTRY} --probe-harnesses（各真实调用一次，花一点点额度）"))
    elif not probed:
        rows.append((INFO, "上面是上次测的结果", f"现在再测：{ENTRY} --probe-harnesses"))
    return rows


def lines(report, *, root="", states=None, root_arg="") -> list:
    """The summary of ``report`` (service/doctor.py ``diagnose``) as lines to print. ``root``: the service root it read;
    ``states``: {service id: its state directory} (the manifests', so the commands name the real directory); ``root_arg``:
    ' --root <root>' when the root is not the default one, for the commands."""
    states = states or {}
    services = [row for row in report.get("services") or () if isinstance(row, dict)]
    only = states.get(services[0].get("id"), "") if len(services) == 1 else ""
    rows = [manager_row(report.get("manager"), root_arg, only)]
    if not services:
        rows.append((FAULT, "这个服务根下没有注册的机器人",
                     "还没装就运行 ./install；装在别处的，用 --root <数据根>/bridge-services 指过去"))
    for row in services:
        rows += service_rows(row, states.get(row.get("id"), ""), root_arg)
    rows.append(boot_row(_dict(report.get("boot")), root_arg))
    rows += harness_rows(report.get("harness_probe"), report.get("model_access") == "probed")
    if report.get("events_checked") is False:
        rows.append((INFO, "这次没查事件连接（--skip-events）", ""))
    faults = sum(1 for mark, _, _ in rows if mark == FAULT)
    notes = sum(1 for mark, _, _ in rows if mark == NOTE)
    if not faults:
        verdict = "都正常" + (f"，有 {notes} 条提示" if notes else "")
    elif report.get("runtime_status") == "ready":
        verdict = f"机器人在运行；有 {faults} 项要看"
    else:
        verdict = f"有 {faults} 项要看"
    out = [f"Covey 诊断（服务根 {root}）" if root else "Covey 诊断", f"结论：{verdict}", ""]
    for mark, what, next_step in rows:
        out.append(f"{mark} {what}")
        if next_step:
            out.append(f"    下一步：{next_step}")
    out += ["", f"完整报告（JSON）：{ENTRY}{root_arg} --json"]
    return out


def unavailable_lines(root, root_arg="") -> list:
    """What the summary says when the service configuration could not be read at all (the report's 'unavailable')."""
    return [f"Covey 诊断（服务根 {root}）", "结论：没查成", "",
            f"{FAULT} 读服务配置时出错：清单或状态文件读不出来",
            "    下一步：确认 --root 指向 <数据根>/bridge-services（不给时用 COVEY_SERVICE_ROOT，或数据根下的 bridge-services）；"
            f"{ENTRY}{root_arg} --json 看原始结果"]
