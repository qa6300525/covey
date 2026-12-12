#!/usr/bin/env python3
"""Mac Use 插件的按需 NDJSON JSON-RPC 2.0 运行时：设置页 ``mac_use``「我的 Mac」（``workbench.view`` / ``workbench.action``）。

页面照着能少就少来：
- 自动列出 devices.json 里的 Mac（自检记下是 Darwin 的，或名字带 mac 的），一台一行：一个状态徽章（在线、离线、待授权）、
  一句短副标题（默认 · 仅网页或桌面操控 · 锁屏状态，或者卡在哪一步）。合盖离线是常态，用中性灰，不标红。
- 行内动作只有要用的：两台以上时非默认的「设为默认」、「开启桌面操控」/「切回仅网页」（办公主力机原地确认一次，30 分钟
  自动关）、经反向隧道接的 Mac 离线时「重连命令」（早先接入、偏好里没记用户名的也有）、「检查」，和每行最后的「移除」
  （原地确认，清掉设备登记、本插件的偏好、接入脚本和它写的 ssh 别名，Mac 上的文件不动；删空了回到添加表单）。
  浏览器、窗口都自动挑，不在页面上设置。
- 底部「添加 Mac」：只填 Mac 用户名和可选的连开发机 SSH 别名，跑随包 ``mac_use.py setup --register``（设备名、隧道端口自动
  挑），给一条在 Mac 终端里粘一次的命令；连通后命令自动收起。一台 Mac 都没有时直接展开，不连 ssh、不报红。
- 开启桌面操控后在后台把助手的安装脚本推到 Mac，只给一条 ``bash ~/.covey/install-mac-helper.sh``；授权好了自动收起。
  命令只放在命令卡片的 ``copy_text`` 复制框里，说明里不再贴一遍。
- 用户允许过的普通 App 列在下面，能撤销（没有就不显示）。
"""
from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import os
import pwd
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Mapping

VERSION = "1.1.2"
PLUGIN_ID = "mac-use"
PAGE_ID = "mac_use"
RPC_WORKERS = 4
VIEW_BUDGET_BYTES = 28 * 1024

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INTERNAL = -32603

PLUGIN_ROOT = Path(__file__).resolve().parent
MAC_USE = PLUGIN_ROOT / "skills" / "covey-mac-use" / "scripts" / "mac_use.py"

DOCTOR_MAX_AGE = 60.0        # 自检结果超过这么久，打开设置页时后台重查
DOCTOR_TIMEOUT = 150.0       # 一台 Mac 的自检最多跑多久（不在线时要等 ssh 超时）
VIEW_WAIT = 6.0              # workbench.view 最多等自检这么久（宿主上限 15 秒）
RECHECK_WAIT = 12.0          # 「重新检查」最多等这么久（宿主上限 20 秒）
SETUP_TIMEOUT = 18.0         # 添加 Mac 最多等这么久（生成钥匙、写 ssh 别名、登记设备都在本机）
SYNC_TIMEOUT = 12.0          # 切档位后把档位同步给助手最多等这么久（宿主上限 20 秒）
HELPER_PUSH_TIMEOUT = 120.0  # 把助手源码推到 Mac 放后台做，最多这么久

PAGE_TITLE = "我的 Mac"
PAGE_SUMMARY = "借你的 Mac 打开证书网页或操作桌面软件"
EMPTY_TEXT = "还没有连接 Mac；需要打开要设备证书的网页或操作 Mac 软件时再添加"
SCREEN_SHORT = {"active": "未锁屏", "locked": "已锁屏", "away": "屏幕前没人登录"}
# 连上了但浏览器还差一步时，副标题只说这一步
WAIT_HINTS = {
    "js_disabled": "请在浏览器菜单勾上「允许 Apple 事件中的 JavaScript」",
    "not_authorized": "请在 Mac 弹窗点「允许」控制浏览器",
    "mac_timeout": "请在 Mac 弹窗点「允许」控制浏览器",
    "browser_not_running": "请在 Mac 上打开浏览器",
    "browser_missing": "请在 Mac 上装 Chrome、Edge 或 Brave",
    "no_window": "请在 Mac 上打开一个浏览器普通窗口",
    "screen_recording": "截图要在 Mac 上给屏幕录制权限",
}
CHECK_LABELS = {"device": "设备登记", "ssh": "经 ssh 连接", "browser": "浏览器", "window": "浏览器窗口",
                "js": "页面 JS", "screen": "截图权限", "helper": "桌面助手", "accessibility": "辅助功能权限",
                "screen_recording": "屏幕录制权限", "policy": "助手认的档位", "mode": "档位"}


def _load_cli():
    """以 importlib 加载随包 mac_use.py（python -I 下不能裸导入同目录模块）；先登记进 sys.modules，dataclass 要按模块名找它。"""
    spec = importlib.util.spec_from_file_location("covey_mac_use_cli", MAC_USE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cli = _load_cli()


class _RpcErr(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _log(msg: str) -> None:
    sys.stderr.write(f"[mac-use] {msg}\n")
    sys.stderr.flush()


def _clip(text: Any, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _fail(code: str, text: str) -> dict[str, Any]:
    return {"ok": False, "error_code": code, "error_text": text}


class MacCli:
    """以子进程跑随包的 mac_use.py；超时按进程组停掉，返回 (退出码, JSON 输出)。"""

    def __init__(self, env: Mapping[str, str]) -> None:
        self.env = dict(env)

    def run(self, args: list[str], timeout: float) -> tuple[int, dict | None]:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(MAC_USE), *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=self.env, start_new_session=True,
        )
        try:
            out, _err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError as exc:
                _log(f"stop mac_use.py {args[0]} failed: {exc}")
            proc.communicate()
            return 124, None
        out = (out or "").strip()
        try:
            body = json.loads(out[out.find("{"):]) if "{" in out else None
        except ValueError:
            body = None
        return proc.returncode, body if isinstance(body, dict) else None


class DeviceDoctors:
    """每台 Mac 一份后台自检（``mac_use.py browser doctor --device <别名>``），缓存最近一次结果。"""

    def __init__(self, runner: MacCli) -> None:
        self.runner = runner
        self.lock = threading.Lock()
        self.reports: dict[str, dict] = {}
        self.checked: dict[str, float] = {}
        self.threads: dict[str, threading.Thread] = {}
        self.again: dict[str, bool] = {}     # 正在查时又要强制重查的：查完按最新的档位再查一遍

    def refresh(self, aliases: list[str], force: bool = False, wait: float = 0.0, desktop: frozenset = frozenset()) -> None:
        """后台重查过期的设备；desktop 里的设备（处在桌面操控档）另查一遍桌面助手。"""
        started = []
        with self.lock:
            for alias in aliases:
                stale = force or alias not in self.reports or time.time() - self.checked.get(alias, 0) > DOCTOR_MAX_AGE
                if stale and alias in self.threads and force:
                    self.again[alias] = alias in desktop
                elif stale and alias not in self.threads:
                    self._start(alias, alias in desktop)
                if alias in self.threads:
                    started.append(self.threads[alias])
        deadline = time.monotonic() + wait
        for thread in started:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))

    def _start(self, alias: str, desktop: bool) -> None:
        thread = threading.Thread(target=self._run, args=(alias, desktop), name=f"mac-use-doctor-{alias}", daemon=True)
        self.threads[alias] = thread
        thread.start()

    def _run(self, alias: str, desktop: bool) -> None:
        try:
            code, body = self.runner.run(["browser", "doctor", "--device", alias, "--json", "--no-screenshot"],
                                         DOCTOR_TIMEOUT)
            if desktop and body is not None:
                body["desktop"] = self.runner.run(["desktop", "doctor", "--device", alias, "--json"], DOCTOR_TIMEOUT)[1]
        except Exception as exc:  # noqa: BLE001 - 一台 Mac 的自检起不来只记在这一台上，不能一直挂着“检查中”
            _log(f"doctor {alias} failed: {type(exc).__name__}: {exc}")
            code, body = -1, None
        if body is None or not isinstance(body.get("checks"), list):
            body = {"ok": False, "device": alias, "screen": "unknown",
                    "checks": [{"key": "device", "title": "自检", "ok": False,
                                "detail": f"自检没跑完（退出码 {code}）", "fix": []}]}
        with self.lock:
            self.reports[alias] = body
            self.checked[alias] = time.time()
            self.threads.pop(alias, None)
            if alias in self.again:
                self._start(alias, self.again.pop(alias))

    def snapshot(self, alias: str) -> tuple[dict | None, float, bool]:
        with self.lock:
            return self.reports.get(alias), self.checked.get(alias, 0.0), alias in self.threads


class HelperPushes:
    """开启桌面操控时在后台把助手的安装脚本和源码推到 Mac、把档位同步给助手（几次 covey device put，可能比宿主单次请求的
    上限久）；每台 Mac 记最近一次的结果：pushing / ready（带安装命令）/ failed（带原因）。"""

    def __init__(self, runner: MacCli) -> None:
        self.runner = runner
        self.lock = threading.Lock()
        self.states: dict[str, dict] = {}

    def start(self, alias: str, force: bool = False) -> None:
        with self.lock:
            if self.states.get(alias, {}).get("state") == "pushing" or (alias in self.states and not force):
                return
            self.states[alias] = {"state": "pushing"}
        threading.Thread(target=self._run, args=(alias,), name=f"mac-use-helper-{alias}", daemon=True).start()

    def _run(self, alias: str) -> None:
        try:
            code, body = self.runner.run(["desktop", "helper-install-cmd", "--device", alias, "--json"], HELPER_PUSH_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - 推不上只记在这一台上，页面给「重试」
            _log(f"helper push {alias} failed: {type(exc).__name__}: {exc}")
            code, body = -1, None
        if code == 0 and body and body.get("ok") and body.get("command"):
            state = {"state": "ready", "command": str(body["command"])}
        else:
            state = {"state": "failed", "error": str((body or {}).get("hint") or f"没传上（退出码 {code}），Mac 连上后点重试")}
        with self.lock:
            self.states[alias] = state

    def get(self, alias: str) -> dict | None:
        with self.lock:
            return self.states.get(alias)


class MacUseRuntime:
    """JSON-RPC 分发和设置页。"""

    def __init__(self, out_stream: Any = None, environ: Mapping[str, str] | None = None) -> None:
        self._emit_lock = threading.Lock()
        self._out = out_stream if out_stream is not None else sys.stdout
        self._environ = dict(os.environ if environ is None else environ)
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._initialized = False
        self._paths = None
        self._runner = MacCli(self._environ)
        self._doctors = DeviceDoctors(self._runner)
        self._pushes = HelperPushes(self._runner)
        self._adding = False                 # 点了「添加 Mac」，底部展开表单
        self._connect: dict[str, str] = {}   # 刚生成、还没连通的接入命令（设备名 → 命令），连通后自动收起
        self._unsynced: set[str] = set()     # 切了档位、还没同步给助手的 Mac（也记在插件数据目录，运行时回收了也不丢）
        self._syncing: set[str] = set()      # 正在后台补同步的

    # --- 帧收发 ---

    def _emit(self, frame: dict[str, Any]) -> None:
        raw = json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._emit_lock:
            self._out.write(raw)
            self._out.flush()

    # --- 握手 ---

    def _rpc_initialize(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """记下数据根、状态目录和插件数据目录；不连 Mac、不起自检（打开设置页时才查）。"""
        data_home = str(params.get("data_home") or "").strip()
        state_dir = str(params.get("state_dir") or "").strip()
        data_dir = str(params.get("data_dir") or "").strip()
        env = dict(self._environ)
        env["HOME"] = self._environ.get("COVEY_USER_HOME") or pwd.getpwuid(os.getuid()).pw_dir
        if data_dir:
            env["COVEY_PLUGIN_DATA_DIR"] = data_dir
        if data_home:
            env["COVEY_DATA_HOME"] = data_home
        if state_dir:
            env["COVEY_STATE"] = state_dir
        with self._lock:
            if data_home and data_dir:
                self._paths = cli.Paths(Path(data_home), Path(state_dir) if state_dir else None, Path(data_dir))
                self._unsynced = self._read_unsynced()
            self._runner = MacCli(env)
            self._doctors = DeviceDoctors(self._runner)
            self._pushes = HelperPushes(self._runner)
            self._initialized = True
        return {"ok": True, "version": VERSION, "capabilities": ["settings_pages"]}

    # --- 设置页 ---

    def _home(self) -> Path:
        return Path(self._runner.env["HOME"])

    def _load(self) -> tuple[Any, list]:
        cfg = cli.load_config(self._paths)
        return cfg, cli.mac_devices(self._paths, cfg)

    @staticmethod
    def _desktop_set(cfg, macs) -> frozenset:
        return frozenset(m.alias for m in macs if cli.effective_mode(cfg.prefs(m.alias)) == "desktop")

    def _device_row(self, mac, prefs, report: dict | None, running: bool, default: str, count: int) -> dict[str, Any]:
        """一台 Mac 一行：标题、一个状态徽章、一句短副标题（默认 · 仅网页或桌面操控 · 锁屏状态或卡在哪），和几个行内动作。
        合盖离线是常态，用中性灰「离线」；连上了但缺授权用「待授权」；不标红。"""
        mode = cli.effective_mode(prefs)
        lead = "默认 · " if mac.alias == default and count > 1 else ""
        kind = "桌面操控" if mode == "desktop" else "仅网页"
        if mode == "desktop" and prefs.desktop_until:
            kind += f"（{time.strftime('%H:%M', time.localtime(prefs.desktop_until))} 自动关）"
        check = {"action_id": "check", "label": "检查"}
        remove = {"action_id": "remove", "label": "移除", "danger": True,
                  "confirm_text": f"从 Covey 的常用设备里移除「{mac.title}」，清掉 Mac Use 给它生成的接入命令和 ssh 别名；"
                                  "Mac 上的文件不动，之后可以重新添加。"}
        row = {"id": mac.alias, "title": mac.title}
        if not mac.writable:
            return dict(row, badge="只读设备", tone="warn", subtitle="在 设置 › 工作空间 › 常用设备 里改成可写才能用",
                        actions=[check, remove])
        if report is None:
            return dict(row, badge="检查中" if running else "待检查", tone="run" if running else "stop",
                        subtitle=lead + kind, actions=[check, remove])
        failed = next((c for c in report.get("checks") or () if c.get("ok") is False), None)
        online = failed is None or failed.get("key") not in ("device", "ssh")
        if not online:
            # 自检认出是反向隧道没在听，或是在这里添加的：都能沿用原来的端口给一条重连命令
            tunnel = failed.get("error_code") == "tunnel_down" or bool(prefs.mac_user)
            actions = [{"action_id": "reconnect", "label": "重连命令"}] if tunnel else []
            return dict(row, badge="离线", tone="stop", subtitle=f"{lead}{kind} · 合盖或反向隧道未连接",
                        actions=actions + [check, remove])
        actions = []
        if count > 1 and mac.alias != default:
            actions.append({"action_id": "set_default", "label": "设为默认"})
        if mode == "desktop":
            actions.append({"action_id": "desktop_off", "label": "切回仅网页"})
        elif prefs.is_workstation:
            actions.append({"action_id": "desktop_on", "label": "开启桌面操控", "danger": True,
                            "confirm_text": "这是办公主力机：桌面操控开 30 分钟后自动关，期间每个写操作都先问你。"})
        else:
            actions.append({"action_id": "desktop_on", "label": "开启桌面操控"})
        actions += [check, remove]
        screen = SCREEN_SHORT.get(str(report.get("screen")), "")
        if mode == "desktop":
            desk = report.get("desktop") if isinstance(report.get("desktop"), dict) else None
            if desk is None or not desk.get("ok"):
                return dict(row, badge="待授权", tone="wait", subtitle=f"{lead}{kind} · 桌面助手还没装好", actions=actions)
            return dict(row, badge="在线", tone="done", subtitle=f"{lead}{kind} · {screen}".rstrip(" ·"), actions=actions)
        if failed is not None:
            hint = WAIT_HINTS.get(str(failed.get("error_code") or ""), "浏览器还没就绪，点「检查」看详情")
            return dict(row, badge="待授权", tone="wait", subtitle=hint, actions=actions)
        return dict(row, badge="在线", tone="done", subtitle=f"{lead}{kind} · {screen}".rstrip(" ·"), actions=actions)

    @staticmethod
    def _command_card(key: str, label: str, status: str, tone: str, command: str, after: str, button: str,
                      action: str) -> dict[str, Any]:
        """一条要用户在 Mac 终端里粘贴的命令：命令只放在 copy_text 复制框里，说明只讲执行完点什么，不再贴一遍命令。"""
        field = {"key": key, "type": "status", "label": label, "status_text": status, "tone": tone,
                 "description": after, "button_label": button, "button_action_id": action}
        if command:
            field.update(copy_text=command, copy_label="复制命令")
        return {"id": key, "kind": "fields", "fields": [field]}

    def _add_section(self, empty: bool) -> dict[str, Any]:
        return {"id": "connect_mac", "kind": "managed_list", "items": [],
                "empty_text": EMPTY_TEXT if empty else "填好后生成一条命令，在新 Mac 的终端里粘贴执行",
                "add": {"action_id": "setup_mac", "submit_label": "生成接入命令", "fields": [
                    {"name": "mac_user", "label": "Mac 用户名", "type": "text", "required": True,
                     "placeholder": "在 Mac 终端运行 whoami 看到的名字"},
                    {"name": "dev_ssh_host", "label": "连开发机的 SSH 别名（可选）", "type": "text",
                     "placeholder": "平时在 Mac 上 ssh 后面跟的那个名字"},
                ]}}

    def _rpc_workbench_view(self, params: Mapping[str, Any]) -> dict[str, Any]:
        entry_id = str(params.get("entry_id") or PAGE_ID).strip() or PAGE_ID
        if entry_id != PAGE_ID:
            raise _RpcErr(ERR_INVALID_REQUEST, f"未知设置页：{entry_id}")
        if self._paths is None:
            return {"ok": True, "title": PAGE_TITLE, "summary": PAGE_SUMMARY,
                    "sections": [{"id": "no_data", "kind": "notice", "tone": "warn",
                                  "text": "插件没拿到 Covey 的数据目录：重新安装并允许它读本机 Covey 数据后再打开。"}]}
        try:
            cfg, macs = self._load()
        except cli.Problem as exc:
            return {"ok": True, "title": PAGE_TITLE, "summary": PAGE_SUMMARY,
                    "sections": [{"id": "broken", "kind": "notice", "tone": "warn", "text": _clip(str(exc), 200)}]}
        if not macs:
            # 一台 Mac 都没有：静默待命，不连 ssh、不跑自检、不报红，直接给添加表单
            sections = [self._add_section(empty=True)] + self._connect_cards({})
            return {"ok": True, "title": PAGE_TITLE, "summary": PAGE_SUMMARY, "sections": sections}
        aliases = [m.alias for m in macs]
        fresh = [a for a in aliases if self._doctors.snapshot(a)[0] is None]
        self._doctors.refresh(aliases, wait=VIEW_WAIT if fresh else 0.0, desktop=self._desktop_set(cfg, macs))
        default = cli.default_alias(cfg, macs)
        items, titles = [], {}
        for mac in macs:
            report, _at, running = self._doctors.snapshot(mac.alias)
            titles[mac.alias] = mac.title
            ssh_ok = report is not None and any(c.get("key") == "ssh" and c.get("ok") for c in report.get("checks") or ())
            with self._lock:
                if ssh_ok:
                    self._connect.pop(mac.alias, None)    # 连通了，接入命令自动收起
                owed = ssh_ok and mac.alias in self._unsynced
            if owed:
                self._sync_later(mac.alias)
            items.append(self._device_row(mac, cfg.prefs(mac.alias), report, running, default, len(macs)))
        sections: list[dict[str, Any]] = [{"id": "macs", "kind": "managed_list", "items": items}]
        sections += self._connect_cards(titles)
        sections += self._helper_cards(cfg, macs)
        allowed = [{"id": f"{m.alias}|{app}", "title": app, "subtitle": m.title,
                    "actions": [{"action_id": "revoke_app", "label": "撤销", "danger": True,
                                 "confirm_text": f"撤销后在 {m.title} 上操作它又要先问你。"}]}
                   for m in macs for app in cfg.prefs(m.alias).allowed_apps]
        if allowed:
            sections.append({"id": "allowed_apps", "kind": "managed_list", "title": "免确认的 App", "items": allowed})
        with self._lock:
            adding = self._adding
        if adding:
            sections.append(self._add_section(empty=False))
        else:
            sections.append({"id": "add_entry", "kind": "fields", "fields": [
                {"key": "add_mac_entry", "type": "status", "label": "连接另一台 Mac",
                 "description": "生成一条 Mac 终端命令，自动写公钥、配隧道并打开系统开关",
                 "button_label": "添加 Mac", "button_action_id": "toggle_add_mac"}]})
        return self._fit_budget({"ok": True, "title": PAGE_TITLE, "summary": PAGE_SUMMARY, "sections": sections})

    def _connect_cards(self, titles: Mapping[str, str]) -> list[dict[str, Any]]:
        cards = []
        with self._lock:
            pending = sorted(self._connect.items())
        for alias, command in pending:
            label = "在 Mac 终端粘贴执行" if len(pending) == 1 else f"在 {titles.get(alias, alias)} 的终端粘贴执行"
            rename = (f"先把命令里的「{cli.DEV_SSH_PLACEHOLDER}」换成你在 Mac 上 ssh 开发机用的名字；"
                      if cli.DEV_SSH_PLACEHOLDER in command else "")
            cards.append(self._command_card(f"connect_{alias}", label, "待完成", "wait", command,
                                            f"{rename}执行完点「我已执行，检查连接」，连通后这里自动收起。",
                                            "我已执行，检查连接", "check_connect"))
        if cards:
            cards.append({"id": "connect_note", "kind": "notice", "tone": "info",
                          "text": "命令会自动写入专用公钥、配好反向隧道并打开「远程登录」设置页；首次控制浏览器时在 Mac 上点一次「允许」即可。"})
        return cards

    def _helper_cards(self, cfg, macs) -> list[dict[str, Any]]:
        """开了桌面操控、助手还没就绪的 Mac：给一条在 Mac 终端里运行的安装命令（源码先在后台推过去），就绪后自动收起。"""
        cards = []
        for mac in macs:
            report = self._doctors.snapshot(mac.alias)[0]
            desk = report.get("desktop") if isinstance(report, dict) and isinstance(report.get("desktop"), dict) else None
            if cli.effective_mode(cfg.prefs(mac.alias)) != "desktop" or (desk is not None and desk.get("ok")):
                continue
            push = self._pushes.get(mac.alias)
            if report is None and push is None:
                continue        # 还没查过这台：先等自检，别为装好了的助手白推一遍、白闪一下卡片
            if push is None:
                self._pushes.start(mac.alias)
                push = {"state": "pushing"}
            key, label = f"helper_{mac.alias}", f"{mac.title} · 安装桌面助手"
            if push["state"] == "pushing":
                cards.append(self._command_card(key, label, "准备中", "run", "", "正在把安装脚本传到这台 Mac，几秒后点刷新。",
                                                "刷新", "check_helper"))
            elif push["state"] == "failed":
                cards.append(self._command_card(key, label, "没传上", "stop", "", _clip(push.get("error"), 120) + " ",
                                                "重试", "retry_helper"))
            else:
                cards.append(self._command_card(key, label, "待授权", "wait", push["command"],
                                                f"在 {mac.title} 的终端粘贴执行，会打开「辅助功能」和「屏幕录制」开关页。",
                                                "检查权限", "check_helper"))
        return cards

    @staticmethod
    def _fit_budget(view: dict[str, Any]) -> dict[str, Any]:
        """超出 28 KiB 时先去掉提示条，再把每台设备的说明截短。"""
        def size() -> int:
            return len(json.dumps(view, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

        if size() > VIEW_BUDGET_BYTES:
            view["sections"] = [s for s in view["sections"] if s.get("kind") != "notice"]
        if size() > VIEW_BUDGET_BYTES:
            for sec in view["sections"]:
                for item in sec.get("items") or ():
                    item["subtitle"] = _clip(item.get("subtitle"), 60)
        return view

    def _rpc_workbench_action(self, params: Mapping[str, Any]) -> dict[str, Any]:
        entry_id = str(params.get("entry_id") or PAGE_ID).strip() or PAGE_ID
        if entry_id != PAGE_ID:
            return _fail("invalid_entry", f"未知设置页：{entry_id}")
        if self._paths is None:
            return _fail("no_data_home", "插件没拿到 Covey 的数据目录")
        action_id = str(params.get("action_id") or "").strip()
        payload = params.get("payload") if isinstance(params.get("payload"), Mapping) else {}
        handlers = {
            "check": self._action_check,
            "set_default": self._action_set_default,
            "desktop_on": self._action_desktop_on,
            "desktop_off": self._action_desktop_off,
            "reconnect": self._action_reconnect,
            "remove": self._action_remove,
            "revoke_app": self._action_revoke_app,
            "toggle_add_mac": self._action_toggle_add,
            "setup_mac": self._action_setup_mac,
            "check_connect": self._action_check_connect,
            "check_helper": self._action_check_helper,
            "retry_helper": self._action_retry_helper,
        }
        handler = handlers.get(action_id)
        if handler is None:
            return _fail("unknown_action", f"不支持的操作：{action_id}")
        try:
            return handler(payload)
        except cli.Problem as exc:
            return _fail(exc.error_code, _clip(f"{exc} {' '.join(exc.fix[:1])}", 300))

    def _target(self, payload: Mapping[str, Any], prefix: str = "") -> tuple[Any, Any]:
        """行内动作带的是 id，命令卡片上的按钮带的是 key（前缀加设备名）：找回那台 Mac 和当前配置。"""
        raw = str((payload.get("key") if prefix else payload.get("id")) or "")
        alias = raw[len(prefix):] if prefix and raw.startswith(prefix) else raw
        cfg, macs = self._load()
        mac = next((m for m in macs if m.alias == alias), None)
        if mac is None:
            raise cli.Problem(f"没有找到这台 Mac：{alias}", cli.EXIT_USAGE, "unknown_device")
        return mac, cfg

    def _recheck(self, alias: str, cfg, macs, started: float) -> dict | None:
        """重查一台，最多等到宿主 20 秒上限之前；返回查到的结果（还在查是 None）。"""
        self._doctors.refresh([alias], force=True, wait=max(0.0, RECHECK_WAIT - (time.monotonic() - started)),
                              desktop=self._desktop_set(cfg, macs))
        report, _at, running = self._doctors.snapshot(alias)
        return None if running else report

    def _unsynced_file(self) -> Path:
        return self._paths.plugin_data / "unsynced.json"

    def _read_unsynced(self) -> set[str]:
        try:
            raw = json.loads(self._unsynced_file().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return set()
        except (OSError, ValueError) as exc:
            _log(f"unsynced.json unreadable, starting empty: {exc}")
            return set()
        return {a for a in raw if isinstance(a, str) and cli.ALIAS_RE.fullmatch(a)} if isinstance(raw, list) else set()

    def _sync(self, alias: str) -> bool:
        """把设置页的档位同步给这台 Mac 上的助手；没同步上就记下来，Mac 连上以后在后台补。"""
        code, body = self._runner.run(["desktop", "sync", "--device", alias, "--json"], SYNC_TIMEOUT)
        synced = code == 0 and bool(body and body.get("ok"))
        with self._lock:
            if synced:
                self._unsynced.discard(alias)
            else:
                self._unsynced.add(alias)
            cli.write_private(self._unsynced_file(), json.dumps(sorted(self._unsynced)) + "\n")
        return synced

    def _sync_later(self, alias: str) -> None:
        with self._lock:
            if alias in self._syncing:
                return
            self._syncing.add(alias)

        def run() -> None:
            try:
                self._sync(alias)
            finally:
                with self._lock:
                    self._syncing.discard(alias)

        threading.Thread(target=run, name=f"mac-use-sync-{alias}", daemon=True).start()

    def _action_check(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        mac, cfg = self._target(payload)
        with self._lock:
            owed = mac.alias in self._unsynced
        if owed:
            self._sync(mac.alias)
        report = self._recheck(mac.alias, cfg, self._load()[1], started)
        if report is None:
            return {"ok": True, "toast": "还在查，过一会儿点刷新看结果"}
        failed = next((c for c in report.get("checks") or () if c.get("ok") is False), None)
        return {"ok": True, "toast": f"{mac.title} 能用" if failed is None else _clip(f"{mac.title}：{failed.get('detail')}", 80)}

    def _action_set_default(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        mac, _cfg = self._target(payload)
        cli.save_default_device(self._paths, mac.alias)
        return {"ok": True, "toast": f"默认用 {mac.title}"}

    def _action_desktop_on(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        mac, cfg = self._target(payload)
        cli.switch_mode(self._paths, mac.alias, "desktop")
        # 推安装脚本和源码、把档位同步给助手，都在后台；每次开启都重推一遍，关了再开、到点后重开助手那边才会跟上
        self._pushes.start(mac.alias, force=True)
        cfg, macs = self._load()
        self._doctors.refresh([mac.alias], force=True, desktop=self._desktop_set(cfg, macs))
        lapse = f"，{cli.WORKSTATION_MINUTES} 分钟后自动关" if cfg.prefs(mac.alias).is_workstation else ""
        return {"ok": True, "toast": f"已开启 {mac.title} 的桌面操控{lapse}；按下方命令装好桌面助手"}

    def _action_desktop_off(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        mac, _cfg = self._target(payload)
        cli.switch_mode(self._paths, mac.alias, "silent")
        if self._sync(mac.alias):
            return {"ok": True, "toast": f"{mac.title} 切回仅网页"}
        return {"ok": True, "toast": f"{mac.title} 切回仅网页；Mac 现在连不上，连上后点一次「检查」同步给桌面助手"}

    def _action_reconnect(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """沿用原来的设备名和隧道端口重写接入脚本（mac_use.py reconnect：用户名和端口按 ssh 配置或偏好认），给一条命令。"""
        mac, _cfg = self._target(payload)
        code, body = self._runner.run(["reconnect", "--device", mac.alias, "--json"], SETUP_TIMEOUT)
        if code != 0 or body is None or not body.get("ok"):
            why = (body or {}).get("message") or f"退出码 {code}"
            return _fail("reconnect_failed", _clip(f"没生成重连命令：{why}", 300))
        with self._lock:
            self._connect[mac.alias] = str(body["mac_command"])
        return {"ok": True, "toast": "在 Mac 终端粘贴下方命令，重新挂上隧道（以后断了会自动重连）"}

    def _action_remove(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """移除一台 Mac：清掉设备登记、偏好、接入脚本和本插件写的 ssh 别名（cli.remove_device），连同这里记着的状态。"""
        mac, _cfg = self._target(payload)
        done = cli.remove_device(self._paths, self._home(), mac.alias)
        with self._lock:
            self._connect.pop(mac.alias, None)
            if mac.alias in self._unsynced:
                self._unsynced.discard(mac.alias)
                cli.write_private(self._unsynced_file(), json.dumps(sorted(self._unsynced)) + "\n")
        with self._doctors.lock:
            for book in (self._doctors.reports, self._doctors.checked, self._doctors.again):
                book.pop(mac.alias, None)
        with self._pushes.lock:
            self._pushes.states.pop(mac.alias, None)
        _log(f"removed {mac.alias}: {'; '.join(done)}")
        ssh_config = self._home() / ".ssh" / "config"
        if ssh_config.is_file() and cli.has_host(ssh_config.read_text(encoding="utf-8"), mac.alias):
            return {"ok": True, "toast": f"已移除 {mac.title}，Mac 上的文件没动；~/.ssh/config 里的 Host {mac.alias} "
                                         "不是 Mac Use 写的，留着没动"}
        return {"ok": True, "toast": f"已移除 {mac.title}，Mac 上的文件没动"}

    def _action_revoke_app(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        alias, _sep, app = str(payload.get("id") or "").partition("|")
        mac, cfg = self._target({"id": alias})
        kept = tuple(a for a in cfg.prefs(mac.alias).allowed_apps if a != app)
        cli.save_device_prefs(self._paths, mac.alias, allowed_apps=kept)
        return {"ok": True, "toast": f"已撤销：在 {mac.title} 上操作 {app} 又要先问你"}

    def _action_toggle_add(self, _payload: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._adding = not self._adding
        return {"ok": True}

    def _action_setup_mac(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        user = str(payload.get("mac_user") or "").strip()
        dev = str(payload.get("dev_ssh_host") or "").strip()
        if not cli.MAC_USER_RE.fullmatch(user):
            return _fail("invalid_mac_user", "Mac 用户名只能有字母、数字、点、下划线和短横线（在 Mac 终端运行 whoami 看）")
        if dev and not cli.DEV_SSH_RE.fullmatch(dev):
            return _fail("invalid_dev_ssh", "SSH 别名只能有字母、数字、点、下划线、短横线和一个 @")
        code, body = self._runner.run(["setup", "--mac-user", user, *(["--dev-ssh", dev] if dev else []), "--register",
                                       "--json"], SETUP_TIMEOUT)
        if code != 0 or body is None or not body.get("ok"):
            why = (body or {}).get("message") or f"退出码 {code}"
            return _fail("setup_failed", _clip(f"没生成成功：{why}", 300))
        alias = str(body["device"])
        with self._lock:
            self._connect[alias] = str(body["mac_command"])
            self._adding = False
        self._doctors.refresh([alias], force=True)
        return {"ok": True, "toast": "命令生成好了：在 Mac 终端粘贴执行"}

    def _action_check_connect(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        mac, cfg = self._target(payload, "connect_")
        report = self._recheck(mac.alias, cfg, self._load()[1], started)
        if report is None:
            return {"ok": True, "toast": "还在查，过一会儿点刷新看结果"}
        ssh = next((c for c in report.get("checks") or () if c.get("key") == "ssh"), None)
        if ssh and ssh.get("ok"):
            with self._lock:
                self._connect.pop(mac.alias, None)
            return {"ok": True, "toast": f"{mac.title} 连上了"}
        failed = next((c for c in report.get("checks") or () if c.get("ok") is False), {})
        return {"ok": True, "toast": _clip(f"还没连上：{failed.get('detail') or '再等几秒点一次'}", 100)}

    def _action_check_helper(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        mac, cfg = self._target(payload, "helper_")
        report = self._recheck(mac.alias, cfg, self._load()[1], started)
        desk = report.get("desktop") if isinstance(report, dict) and isinstance(report.get("desktop"), dict) else None
        if desk is None:
            return {"ok": True, "toast": "还在查，过一会儿点刷新看结果"}
        if desk.get("ok"):
            return {"ok": True, "toast": f"{mac.title} 的桌面助手可以用了"}
        failed = next((c for c in desk.get("checks") or () if c.get("ok") is False), {})
        label = CHECK_LABELS.get(str(failed.get("key")), "桌面助手")
        return {"ok": True, "toast": _clip(f"还差{label}：{failed.get('detail') or ''}", 100)}

    def _action_retry_helper(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        mac, _cfg = self._target(payload, "helper_")
        self._pushes.start(mac.alias, force=True)
        return {"ok": True, "toast": "重新传安装脚本，几秒后点刷新"}

    # --- 分发与 NDJSON 循环 ---

    def handle_request(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            return self._rpc_initialize(params)
        if not self._initialized:
            raise _RpcErr(ERR_INVALID_REQUEST, "插件尚未完成 initialize 握手")
        if method == "ping":
            return {"ok": True, "version": VERSION}
        handlers = {"workbench.view": self._rpc_workbench_view, "workbench.action": self._rpc_workbench_action}
        handler = handlers.get(method)
        if handler is None:
            raise _RpcErr(ERR_METHOD_NOT_FOUND, f"不支持的方法：{method}")
        return handler(params)

    def _dispatch(self, req_id: Any, method: str, params: Mapping[str, Any]) -> None:
        try:
            result = self.handle_request(method, params)
        except _RpcErr as exc:
            self._emit({"jsonrpc": "2.0", "id": req_id, "error": {"code": exc.code, "message": str(exc)}})
        except Exception as exc:  # noqa: BLE001 - 单个请求出错只回错误帧，不拖垮运行时
            _log(f"request {method} failed: {type(exc).__name__}: {exc}")
            self._emit({"jsonrpc": "2.0", "id": req_id, "error": {"code": ERR_INTERNAL, "message": str(exc)}})
        else:
            self._emit({"jsonrpc": "2.0", "id": req_id, "result": result})

    def serve_stream(self, stream: Any) -> int:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=RPC_WORKERS, thread_name_prefix="mac-use-rpc")
        try:
            while not self._stop_event.is_set():
                line = stream.readline()
                if not line:
                    break
                text = line.strip()
                if not text:
                    continue
                try:
                    frame = json.loads(text)
                except ValueError:
                    self._emit({"jsonrpc": "2.0", "id": None, "error": {"code": ERR_PARSE, "message": "请求不是合法 JSON"}})
                    continue
                if not isinstance(frame, dict):
                    self._emit({"jsonrpc": "2.0", "id": None,
                                "error": {"code": ERR_INVALID_REQUEST, "message": "JSON-RPC 帧必须是对象"}})
                    continue
                method = frame.get("method")
                req_id = frame.get("id")
                params = frame.get("params") if isinstance(frame.get("params"), Mapping) else {}
                if not isinstance(method, str) or not method.strip():
                    if req_id is not None:
                        self._emit({"jsonrpc": "2.0", "id": req_id,
                                    "error": {"code": ERR_INVALID_REQUEST, "message": "缺少合法 method 字段"}})
                    continue
                if req_id is None:
                    if method == "shutdown":
                        break
                    continue
                if method in ("initialize", "ping"):
                    self._dispatch(req_id, method, params)
                else:
                    pool.submit(self._dispatch, req_id, method, params)
        finally:
            self._stop_event.set()
            pool.shutdown(wait=False, cancel_futures=True)
        return 0


def main() -> int:
    rpc_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    rpc_out = os.fdopen(rpc_fd, "w", encoding="utf-8", buffering=1)
    runtime = MacUseRuntime(out_stream=rpc_out)

    def _on_signal(_signum: int, _frame: Any) -> None:
        runtime._stop_event.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    try:
        return runtime.serve_stream(sys.stdin)
    finally:
        rpc_out.close()


if __name__ == "__main__":
    raise SystemExit(main())
