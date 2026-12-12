#!/usr/bin/env python3
"""Mac Use：借已登记的 Mac 静默打开要本机证书的网页，或在桌面操控档下看屏幕、读控件、操作桌面软件。

静默档经 ``covey device run`` 在 Mac 上跑系统自带的 osascript（同目录 ``mac_browser.js``）：在用户开着的 Chrome / Edge /
Brave 窗口里后台开临时标签页，读完按标签 id 关掉，不把浏览器提到前台，不跨机拷贝证书或 Cookie。在线和锁屏只用只读的
``ioreg -n Root -d1`` 看，并且限时；不在 ssh 里问 System Events（非图形会话里它会一直卡到超时）。

桌面操控档经 Mac 上的桌面助手 CoveyMacHelper（插件根下 ``helper/``，用户在 Mac 本机终端装一次）：ssh 只负责传话，
辅助功能和屏幕录制权限只给助手。四道护栏在这里和助手里各查一遍：静默档一律拒绝；高危 App 每次都要用户批准；办公主力机
切桌面操控档只给 30 分钟、每个写操作都要批准，锁屏或屏幕前没人时中止；要输入的文字只从标准输入读、经文件和 socket 交给
助手，按截图原分辨率换算坐标，审计只记脱敏字段。

命令：
  browser doctor|windows|read|shot|eval   静默档网页通道；--json 的字段和退出码是给别的插件转交用的稳定契约
  desktop doctor|state|screenshot|tree|act|sync|helper-install-cmd   桌面操控档
  setup                                   开发机这一侧接入一台 Mac：专用钥匙、ssh 别名、登记设备，给出 Mac 上粘一次的命令
  reconnect                               经反向隧道接的 Mac 断了：沿用原来的设备名和端口，再给一条 Mac 上粘一次的命令
  devices                                 列出找到的 Mac 设备和各自的偏好

退出码：0 正常；1 命令用法错；2 被拦截（网页被条件访问或设备证书拦截，或桌面操控被护栏拦下）；3 要登录；
4 Mac 链路或环境没就绪；5 运行失败。配置在 ``<数据根>/plugins/config/mac-use.json``，锁按设备放在插件数据目录下。
只用标准库，不导入 covey.*。
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import time
import urllib.parse
import uuid
from pathlib import Path

VERSION = "1.1.2"
HELPER_VERSION = "1.1.0"             # Mac 上的桌面助手该是哪版：helper/ 源码变了才升，插件小版本不逼用户重装
PLUGIN_ID = "mac-use"
MAC_SCRIPT = Path(__file__).resolve().with_name("mac_browser.js")

EXIT_OK, EXIT_USAGE, EXIT_BLOCKED, EXIT_LOGIN, EXIT_SETUP, EXIT_BROWSER = 0, 1, 2, 3, 4, 5
STATUS_EXIT = {"ok": EXIT_OK, "blocked": EXIT_BLOCKED, "login": EXIT_LOGIN}

DEFAULT_ALIAS = "office-mac"         # 设置页向导默认登记的设备名，也是 ssh 别名
DEFAULT_PORT = 2222                  # 开发机上反向隧道的端口（转到 Mac 的 22）
KEY_NAME = "covey_office_mac"        # 开发机上专用的 ssh 钥匙 ~/.ssh/covey_office_mac；老的接入沿用同一把，不用重配 Mac
MODES = ("silent", "desktop")        # 静默档只开浏览器后台标签；桌面操控档要 Mac 上装桌面助手
APPS = ("auto", "Google Chrome", "Microsoft Edge", "Brave Browser")   # 只认这几个 Chromium 浏览器，不让 osascript 碰别的 App
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
LOCK_WAIT = 90                       # 同一台 Mac 上别的话题在用浏览器时最多等多久
POLL = 1.0
TUNNEL_PROBE_SECONDS = 3             # 反向隧道端口没在听就马上说，不等 ssh 超时
IOREG_SECONDS = 8                    # ioreg 只读一层注册表，正常不到一秒
MAC_TMP = "/tmp/covey-mac-use"       # Mac 上放临时截图的地方，取回后删掉

ALIAS_RE = re.compile(r"[a-z][a-z0-9-]{0,23}")
MAC_USER_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
PLUGIN_REF_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
BLOCK_MARKS = ("conditionalaccess", "conditional access", "根据企业安全策略", "设备信息授权")
CERT_MARKS = ("客户端证书", "设备证书", "受信任设备", "certificate required", "client certificate")
LOGIN_WORDS = ("扫码登录", "请登录", "sign in to", "log in to")
LOGIN_URL_RE = re.compile(
    r"^https?://(?:(?:sso|login|passport|accounts|signin|auth)\.[^/]+|[^/]+/(?:login|signin|sign-in|sso|cas|saml|oauth2?/authorize))"
    r"(?:[/?#]|$)", re.I)
SCREEN_WORDS = {"active": "未锁屏", "locked": "已锁屏", "away": "屏幕前没人登录", "unknown": "看不出锁屏状态"}
STATUS_WORDS = {"ok": "正常打开", "blocked": "被条件访问或设备证书拦截", "login": "要登录"}


class Problem(Exception):
    """一件没做成的事：退出码、给调用方看的错误码和下一步怎么办。"""

    def __init__(self, message: str, code: int = EXIT_SETUP, error_code: str = "error", fix=()) -> None:
        super().__init__(message)
        self.code = code
        self.error_code = error_code
        self.fix = [str(line) for line in fix]
        self.device = ""          # 选定了哪台 Mac 之后出的错，记下是哪台（转交方要告诉用户哪台离线）


def say(text: str = "", err: bool = False) -> None:
    print(text, file=sys.stderr if err else sys.stdout, flush=True)


# ---------------------------------------------------------------- 路径

@dataclasses.dataclass(frozen=True)
class Paths:
    """数据根、状态目录（可没有）和本插件的数据目录：入口处定一次，之后都从这里拿。"""

    data_home: Path
    state_dir: Path | None
    plugin_data: Path

    @property
    def config_file(self) -> Path:
        return self.data_home / "plugins" / "config" / f"{PLUGIN_ID}.json"

    @property
    def devices_file(self) -> Path:
        custom = os.environ.get("COVEY_DEVICES_FILE", "").strip()
        return Path(custom).expanduser() if custom else self.data_home / "devices.json"


def find_paths() -> Paths:
    """数据根：COVEY_DATA_HOME，没有就按脚本装在 ``<数据根>/plugins/installed/mac-use/<版本>/…`` 里推出来。"""
    raw = os.environ.get("COVEY_DATA_HOME", "").strip()
    here = Path(__file__).resolve().parents
    if raw:
        home = Path(raw).expanduser()
    elif len(here) > 7 and here[5].name == "installed" and here[6].name == "plugins":
        home = here[7]
    else:
        raise Problem("找不到 Covey 的数据根", EXIT_SETUP, "no_data_home",
                      ["在 Covey 话题里运行，或用 COVEY_DATA_HOME 指向数据根。"])
    state = os.environ.get("COVEY_STATE", "").strip()
    data = os.environ.get("COVEY_PLUGIN_DATA_DIR", "").strip()
    return Paths(home, Path(state) if state else None,
                 Path(data) if data else home / "plugins" / "data" / PLUGIN_ID)


def write_private(path: Path, text: str) -> None:
    """0600 原子写：先写同目录临时文件再换名，读的人看不到写了一半的文件。"""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


@contextlib.contextmanager
def held(path: Path, wait: float, busy: str):
    """在 ``path`` 上拿排他锁，最多等 ``wait`` 秒；等不到就报 ``busy``。"""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                    raise Problem(f"{path.parent} 不支持文件锁（{exc.strerror}）", EXIT_SETUP, "lock_unsupported") from exc
                if time.monotonic() > deadline:
                    raise Problem(busy, EXIT_BROWSER, "busy", ["稍后再试；用户自己在这台 Mac 的浏览器上操作不受影响。"])
                time.sleep(POLL)
        yield
    finally:
        os.close(fd)


def device_lock(paths: Paths, alias: str, wait: float = LOCK_WAIT):
    """同一台 Mac 同时只让一个话题动浏览器；不同的 Mac 互不等。"""
    return held(paths.plugin_data / f"device-{alias}.lock", wait,
                f"另一个话题正在用 {alias} 上的浏览器，等了 {int(wait)} 秒还没用完")


# ---------------------------------------------------------------- 配置

@dataclasses.dataclass(frozen=True)
class DevicePrefs:
    """一台 Mac 的偏好：档位（桌面操控档的限时）、浏览器、选窗口提示词、是不是平时在用的办公主力机、用户允许过的普通
    App，以及接入时填的 ssh 参数。"""

    alias: str
    mode: str = "silent"
    app: str = "auto"
    window_hint: str = ""
    is_workstation: bool = False
    mac_user: str = ""
    port: int = DEFAULT_PORT
    dev_ssh: str = ""                   # Mac 连开发机用的 ssh 名（添加 Mac 时用户填的），重连命令要用
    desktop_until: float = 0.0          # 桌面操控档到这个时刻自动回落静默档；0 是不限时（办公主力机不允许）
    allowed_apps: tuple = ()            # 用户选过「允许此 App」的普通 App 的 bundle ID，设置页能撤销

    def to_json(self) -> dict:
        row = dataclasses.asdict(self)
        row.pop("alias")
        row["allowed_apps"] = list(self.allowed_apps)
        return row


def default_prefs(alias: str) -> DevicePrefs:
    return DevicePrefs(alias, is_workstation=alias == DEFAULT_ALIAS)


@dataclasses.dataclass(frozen=True)
class Config:
    default_browser_device: str
    devices: tuple[DevicePrefs, ...]
    default_desktop_device: str = ""

    def prefs(self, alias: str) -> DevicePrefs:
        return next((p for p in self.devices if p.alias == alias), default_prefs(alias))

    def to_json(self) -> dict:
        return {"default_browser_device": self.default_browser_device,
                "default_desktop_device": self.default_desktop_device,
                "devices": {p.alias: p.to_json() for p in self.devices}}


def _prefs_from(alias: str, raw: dict) -> DevicePrefs:
    base = default_prefs(alias)
    hint = raw.get("window_hint")
    user = raw.get("mac_user")
    port = raw.get("port")
    until = raw.get("desktop_until")
    apps = raw.get("allowed_apps") if isinstance(raw.get("allowed_apps"), list) else []
    return DevicePrefs(
        alias=alias,
        mode=raw.get("mode") if raw.get("mode") in MODES else base.mode,
        app=raw["app"] if raw.get("app") in APPS else base.app,
        window_hint=hint if isinstance(hint, str) and not CONTROL_RE.search(hint) and len(hint) <= 80 else base.window_hint,
        is_workstation=raw["is_workstation"] if isinstance(raw.get("is_workstation"), bool) else base.is_workstation,
        mac_user=user if isinstance(user, str) and MAC_USER_RE.fullmatch(user) else base.mac_user,
        dev_ssh=raw["dev_ssh"] if isinstance(raw.get("dev_ssh"), str) and DEV_SSH_RE.fullmatch(raw["dev_ssh"]) else "",
        port=port if isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535 else base.port,
        desktop_until=float(until) if isinstance(until, (int, float)) and not isinstance(until, bool) and until > 0 else 0.0,
        # 高危 App 永远不进免审清单，手改进来的也不认
        allowed_apps=tuple(sorted({a for a in apps if isinstance(a, str) and BUNDLE_RE.fullmatch(a) and not risk_of(a)})),
    )


def load_config(paths: Paths) -> Config:
    """读 mac-use.json 并整理成 Config：没有就是默认值；手改坏了的字段回到默认值，整个文件不是 JSON 才报错。"""
    try:
        raw = json.loads(paths.config_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError) as exc:
        raise Problem(f"Mac Use 的配置 {paths.config_file} 读不了：{exc}", EXIT_SETUP, "bad_config",
                      ["在插件设置页重新保存一次，或手工改成合法 JSON。"]) from exc
    if not isinstance(raw, dict):
        raise Problem(f"Mac Use 的配置 {paths.config_file} 不是 JSON 对象", EXIT_SETUP, "bad_config")
    rows = raw.get("devices") if isinstance(raw.get("devices"), dict) else {}
    prefs = tuple(_prefs_from(alias, row) for alias, row in sorted(rows.items())
                  if ALIAS_RE.fullmatch(str(alias)) and isinstance(row, dict))
    default = raw.get("default_browser_device")
    desktop = raw.get("default_desktop_device")
    return Config(default if isinstance(default, str) and ALIAS_RE.fullmatch(default) else "", prefs,
                  desktop if isinstance(desktop, str) and ALIAS_RE.fullmatch(desktop) else "")


def update_config(paths: Paths, change) -> Config:
    """在插件数据目录的 config.lock 下读、改、原子写回 mac-use.json（清单没有 configuration，核心不会写这个文件）。"""
    with held(paths.plugin_data / "config.lock", 10, "Mac Use 的配置正被另一个进程写，稍后再试"):
        cfg = change(load_config(paths))
        write_private(paths.config_file, json.dumps(cfg.to_json(), ensure_ascii=False, indent=2) + "\n")
    return cfg


def save_device_prefs(paths: Paths, alias: str, **changes) -> Config:
    if not ALIAS_RE.fullmatch(alias):
        raise Problem(f"设备名 {alias!r} 不对", EXIT_USAGE, "bad_args")

    def change(cfg: Config) -> Config:
        merged = dataclasses.replace(cfg.prefs(alias), **changes)
        rest = tuple(p for p in cfg.devices if p.alias != alias)
        return dataclasses.replace(cfg, devices=tuple(sorted(rest + (merged,), key=lambda p: p.alias)))

    return update_config(paths, change)


def save_default_device(paths: Paths, alias: str, desktop: bool = False) -> Config:
    """默认用哪台开网页（desktop=False）或做桌面操控（desktop=True）；桌面操控的默认设备可以清空。"""
    if not ALIAS_RE.fullmatch(alias) and not (desktop and alias == ""):
        raise Problem(f"设备名 {alias!r} 不对", EXIT_USAGE, "bad_args")
    field = "default_desktop_device" if desktop else "default_browser_device"
    return update_config(paths, lambda cfg: dataclasses.replace(cfg, **{field: alias}))


# ---------------------------------------------------------------- 找 Mac 设备

@dataclasses.dataclass(frozen=True)
class MacDevice:
    alias: str
    title: str
    ssh_host: str
    writable: bool
    os_name: str          # 设备自检记下的系统（Darwin）；从没自检过是空的
    ssh_options: tuple = ()   # devices.json 里这台登记的额外 ssh 参数（如 -F 另一份配置），解 ssh 设置时一起带上


def read_devices(paths: Paths) -> dict:
    """devices.json 里的 devices 对象（只读）；没有这个文件就是空的。"""
    try:
        raw = json.loads(paths.devices_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise Problem(f"devices.json 读不了：{exc}", EXIT_SETUP, "bad_devices",
                      ["在网页设置的「工作空间 › 常用设备」里改好设备清单。"]) from exc
    rows = raw.get("devices") if isinstance(raw, dict) else None
    return rows if isinstance(rows, dict) else {}


def profile_os(paths: Paths, alias: str) -> str:
    """设备上次自检记下的系统名（``<状态目录>/devices/<别名>/profile.json`` 的 os）；没记过是空的。"""
    if paths.state_dir is None:
        return ""
    try:
        profile = json.loads((paths.state_dir / "devices" / alias / "profile.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    name = profile.get("os") if isinstance(profile, dict) else ""
    return name if isinstance(name, str) else ""


def mac_devices(paths: Paths, cfg: Config) -> list[MacDevice]:
    """devices.json 里的 Mac：自检记下是 Darwin 的；没自检过的，名字或标题带 mac、或在 Mac Use 里配过的也算。"""
    configured = {p.alias for p in cfg.devices}
    found = []
    for alias, entry in sorted(read_devices(paths).items()):
        if not isinstance(entry, dict) or not ALIAS_RE.fullmatch(str(alias)):
            continue
        title = entry.get("title") if isinstance(entry.get("title"), str) else alias
        os_name = profile_os(paths, alias)
        guessed = alias in configured or "mac" in f"{alias} {title}".lower()
        if os_name != "Darwin" and (os_name or not guessed):
            continue
        ssh = entry.get("ssh") if isinstance(entry.get("ssh"), dict) else {}
        host = ssh.get("host") if isinstance(ssh.get("host"), str) and ssh.get("host") else alias
        options = ssh.get("options") if isinstance(ssh.get("options"), list) else []
        found.append(MacDevice(alias, title, host, entry.get("access") == "write", os_name,
                               tuple(o for o in options if isinstance(o, str))))
    return found


def default_alias(cfg: Config, macs: list[MacDevice]) -> str:
    """默认用哪台：设置里选的；没选就 office-mac；再没有就第一台。一台都没有是空的。"""
    names = [m.alias for m in macs]
    for alias in (cfg.default_browser_device, DEFAULT_ALIAS):
        if alias in names:
            return alias
    return names[0] if names else ""


def pick_device(paths: Paths, cfg: Config, alias: str = "") -> MacDevice:
    macs = mac_devices(paths, cfg)
    wanted = alias or default_alias(cfg, macs)
    found = next((m for m in macs if m.alias == wanted), None)
    if found is not None:
        return found
    if not wanted:
        raise Problem("还没有接入 Mac", EXIT_SETUP, "no_mac_device", setup_fix())
    if wanted in read_devices(paths):
        raise Problem(f"设备 {wanted} 不是 Mac（自检记下的系统是 {profile_os(paths, wanted) or '未知'}）", EXIT_SETUP,
                      "not_a_mac", ["换一台 Mac：mac_use.py devices 看找到了哪些。"])
    raise Problem(f"设备清单里没有 {wanted}", EXIT_SETUP, "device_not_registered", setup_fix(wanted))


# ---------------------------------------------------------------- 下一步怎么办

def public_key(home: Path) -> str:
    """开发机专用钥匙的公钥（只读 .pub，私钥从不读出）；还没生成时为空。"""
    pub = home / ".ssh" / f"{KEY_NAME}.pub"
    return pub.read_text(encoding="utf-8").strip() if pub.is_file() else ""


def setup_fix(alias: str = DEFAULT_ALIAS) -> list:
    return ["在网页工作台 设置 › 插件 › Mac Use 里填 Mac 用户名添加一台 Mac（约 3 分钟）。",
            f"也可以在开发机上运行：python3 {Path(__file__).resolve()} setup --device {alias} "
            "--mac-user <Mac 的用户名> --register"]


def mac_steps(port: int, key: str) -> list:
    """Mac 那一侧做一次的事：静默档只要远程登录、公钥、反向隧道和浏览器的 JS 开关，不要辅助功能、完全磁盘访问。"""
    return ["在 Mac 上做一次：",
            "1. 系统设置 › 通用 › 共享：打开「远程登录」。",
            f"2. Mac 的 ~/.ssh/config 里你连开发机的那段加两行 `RemoteForward {port} 127.0.0.1:22` 和 "
            "`ServerAliveInterval 30`，再重新 ssh 连一次开发机（`ssh -fN <别名>` 挂在后台最省心）。",
            "3. 把开发机公钥追加到 Mac 的 ~/.ssh/authorized_keys（这是公钥，不是秘密）："
            + (f"`echo '{key}' >> ~/.ssh/authorized_keys`" if key else "先在开发机运行 setup 生成。"),
            "4. 浏览器菜单勾上「允许 Apple 事件中的 JavaScript」：Chrome 在 查看 › 开发者，Edge 在 查看 › 开发人员。",
            "5. 回来点「重新检查」；Mac 上第一次弹「想要控制 …浏览器」时点允许。"]


def reach_fix(dev: MacDevice) -> list:
    return [f"开发机经 ssh 连不上 {dev.alias}：确认 Mac 醒着、远程登录开着；经反向隧道接的，那条 ssh 要一直连着。",
            f"开发机上可以直接试：ssh {dev.ssh_host} true"]


def tunnel_fix(port: int) -> list:
    return [f"开发机 127.0.0.1:{port} 没有在监听：Mac 那条带 RemoteForward 的 ssh 现在没连着这台开发机。",
            "在网页工作台 设置 › 插件 › Mac Use 里点这台 Mac 的「重连命令」，在 Mac 终端粘贴一次：会装好登录后自启、"
            "断了自动重连的隧道（命令行：mac_use.py reconnect --device <设备名>）。",
            f"确认 Mac 连的是这台开发机（{socket.gethostname()}）；出现 “remote port forwarding failed” 就是端口被占或转发没成。"]


def permission_fix() -> list:
    return ["Mac 上第一次从 ssh 控制浏览器会弹「sshd-keygen-wrapper（或 sshd-session）想要控制 …」，点「允许」；"
            "点过不允许的，到 系统设置 › 隐私与安全性 › 自动化 里勾上那个浏览器。"]


def js_fix() -> list:
    return ["Mac 的浏览器菜单里打开「允许 Apple 事件中的 JavaScript」：Chrome 在 查看 › 开发者，Edge 在 查看 › 开发人员"
            "（没有它只能读到标题和网址）。"]


def screen_fix() -> list:
    return ["截图要屏幕录制权限：Mac 上 系统设置 › 隐私与安全性 › 屏幕与系统录音 里打开 sshd-keygen-wrapper"
            "（不在列表里就点 +，按 ⌘⇧G 输入 /usr/libexec/sshd-keygen-wrapper）。只读正文用不到它。"]


def register_fix(dev: MacDevice) -> list:
    return [f"把 {dev.alias} 改成可写设备（osascript 不在只读设备的白名单里）：网页设置 › 工作空间 › 常用设备。"]


# ---------------------------------------------------------------- 经 covey device 用 Mac

def covey_cli(paths: Paths) -> str:
    """covey 命令：COVEY_BIN、PATH 里的 covey、数据根的 bin/covey。"""
    for item in (os.environ.get("COVEY_BIN", "").strip(), shutil.which("covey") or "",
                 str(paths.data_home / "bin" / "covey")):
        if item and Path(item).is_file() and os.access(item, os.X_OK):
            return item
    return ""


def ssh_settings(mac: MacDevice) -> dict:
    """``ssh -G`` 解出来的这台 Mac 最终的 ssh 设置（带上 devices.json 里登记的 ssh 参数，只解析不连接）；解不出来是空的。"""
    try:
        done = subprocess.run(["ssh", "-G", *mac.ssh_options, mac.ssh_host], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        say(f"ssh -G {mac.ssh_host} 没跑成：{exc}", err=True)
        return {}
    if done.returncode != 0:
        say(f"ssh -G {mac.ssh_host} 解不出 ssh 设置：{(done.stderr or '').strip()}", err=True)
        return {}
    return {key: value.strip() for key, value in
            (line.split(" ", 1) for line in (done.stdout or "").splitlines() if " " in line)}


def loopback_port(mac: MacDevice):
    """这台 Mac 的 ssh 指向本机回环地址（经反向隧道）时返回端口；不是或看不出来时 None。"""
    conf = ssh_settings(mac)
    if conf.get("hostname") not in LOOPBACK_HOSTS or not conf.get("port", "").isdigit():
        return None
    return int(conf["port"])


def tunnel_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=TUNNEL_PROBE_SECONDS):
            return True
    except OSError:
        return False


def parse_screen(text: str) -> str:
    """``ioreg -n Root -d1`` 的输出 → active / locked / away / unknown。锁屏时根节点 IOConsoleLocked=Yes、
    控制台会话带 CGSSessionScreenIsLocked=Yes；没人登录在屏幕前时没有 kCGSSessionOnConsoleKey=Yes 的会话。"""
    if '"IOConsoleUsers"' not in text:
        return "unknown"
    if re.search(r'"IOConsoleLocked"\s*=\s*Yes', text) or '"CGSSessionScreenIsLocked"=Yes' in text:
        return "locked"
    if '"kCGSSessionOnConsoleKey"=Yes' not in text or '"kCGSessionLoginDoneKey"=No' in text:
        return "away"
    return "active"


class Device:
    """一台 Mac：run 一条命令、get 一个文件，都走 covey device（审计、护栏、谁能用都按核心的）。"""

    def __init__(self, paths: Paths, mac: MacDevice, prefs: DevicePrefs) -> None:
        self.mac_device = mac
        self.prefs = prefs
        self.alias = mac.alias
        self.cli = covey_cli(paths)

    def _covey(self, args: list, timeout: float):
        if not self.cli:
            raise Problem("找不到 covey 命令", EXIT_SETUP, "covey_missing",
                          ["在 Covey 话题里运行，或用 COVEY_BIN 指向 <数据根>/bin/covey。"])
        try:
            return subprocess.run([self.cli, "device", *args], capture_output=True, text=True, timeout=timeout + 30)
        except subprocess.TimeoutExpired as exc:
            raise Problem(f"covey device {args[0]} {int(timeout) + 30} 秒没返回", EXIT_SETUP, "device_offline",
                          reach_fix(self.mac_device)) from exc

    def run(self, argv: list, timeout: float = 60) -> dict:
        done = self._covey(["run", "--json", "--timeout", str(int(timeout)), self.alias, "--", *argv], timeout)
        try:
            body = json.loads((done.stdout or "").strip() or "{}")
        except ValueError:
            body = {}
        if isinstance(body, dict) and "code" in body:
            return body
        text = (done.stderr or done.stdout or "").strip()
        tail = ("…" + text[-400:]) if len(text) > 400 else text
        if done.returncode == 4:
            raise Problem(f"{self.alias} 没有答复：{tail}", EXIT_SETUP, "device_offline", reach_fix(self.mac_device))
        if done.returncode == 3:
            raise Problem(f"covey device 拦下了：{tail}", EXIT_SETUP, "device_refused", register_fix(self.mac_device))
        raise Problem(f"covey device run 失败（退出码 {done.returncode}）：{tail}", EXIT_SETUP, "device_error")

    def reach(self) -> str:
        """连得上就返回屏幕状态（active / locked / away / unknown）：经反向隧道的先 3 秒探端口，再跑只读的 ioreg。"""
        port = loopback_port(self.mac_device)
        if port is not None and not tunnel_open(port):
            raise Problem(f"{self.alias} 的反向隧道 127.0.0.1:{port} 没有在监听", EXIT_SETUP, "tunnel_down", tunnel_fix(port))
        body = self.run(["/usr/sbin/ioreg", "-n", "Root", "-d1"], IOREG_SECONDS)
        if body.get("timed_out"):
            raise Problem(f"{self.alias} 上 ioreg {IOREG_SECONDS} 秒没跑完", EXIT_SETUP, "device_offline",
                          reach_fix(self.mac_device))
        return parse_screen(body.get("out") or "") if body.get("code") == 0 else "unknown"

    def mac(self, action: str, limit: float = 60, **payload) -> dict:
        """在 Mac 上跑 mac_browser.js 的一个动作（最多 limit 秒），返回它打印的 JSON。"""
        payload.update(action=action, app=self.prefs.app, bundle="")
        body = self.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", MAC_SCRIPT.read_text(encoding="utf-8"),
                         json.dumps(payload, ensure_ascii=False)], limit)
        if body.get("timed_out"):
            raise Problem(f"Mac 上 {int(limit)} 秒没跑完（多半在等「想要控制浏览器」的授权）", EXIT_BROWSER, "mac_timeout",
                          permission_fix())
        out = (body.get("out") or "").strip()
        try:
            result = json.loads(out[out.find("{"):]) if "{" in out else None
        except ValueError:
            result = None
        if isinstance(result, dict):
            return result
        err = (body.get("err") or out).strip()
        tail = ("…" + err[-400:]) if len(err) > 400 else err
        denied = "-1743" in err or "not authori" in err.lower() or "不允许" in err
        raise Problem(f"Mac 上的脚本出错（退出码 {body.get('code')}）：{tail}", EXIT_BROWSER,
                      "not_authorized" if denied else "script_error", permission_fix() if denied else [])

    def put(self, local: Path, remote: str, overwrite: bool = False) -> None:
        """传一个文件到 Mac（经 covey device put：内容走 ssh 的数据流，不进命令行和审计）；overwrite 才覆盖已有的。"""
        done = self._covey(["put", "--json", *(["--write"] if overwrite else []), self.alias, str(local), remote], 60)
        if done.returncode != 0:
            text = (done.stderr or done.stdout or "").strip()
            tail = ("…" + text[-300:]) if len(text) > 300 else text
            raise Problem(f"往 {self.alias} 传文件没成功：{tail}", EXIT_SETUP, "put_failed", reach_fix(self.mac_device))

    def fetch(self, remote: str, local: Path) -> Path:
        local.parent.mkdir(parents=True, exist_ok=True)
        done = self._covey(["get", "--json", self.alias, remote, str(local)], 120)
        if done.returncode != 0 or not local.is_file():
            text = (done.stderr or done.stdout or "").strip()
            raise Problem(f"从 Mac 取截图失败：{text[-300:]}" + ("…" if len(text) > 300 else ""), EXIT_BROWSER, "fetch_failed")
        with contextlib.suppress(Problem):
            self.run(["/bin/rm", "-f", remote], 30)
        return local


def browser_problem(got: dict, alias: str) -> Problem:
    """mac_browser.js 报的错 → Problem（错误码原样带回，退出码按是环境没就绪还是运行失败分开）。"""
    code = str(got.get("code") or "error")
    message = f"{alias} 上的浏览器：{code}: {got.get('message')}"
    if code == "chrome_missing":
        return Problem(message, EXIT_SETUP, "browser_missing", ["Mac 上要装 Chrome、Edge 或 Brave 之一。"])
    if code == "chrome_not_running":
        return Problem(message, EXIT_SETUP, "browser_not_running", ["在 Mac 上打开工作用的浏览器窗口。"])
    if code == "not_authorized":
        return Problem(message, EXIT_SETUP, "not_authorized", permission_fix())
    if code == "js_disabled":
        return Problem(message, EXIT_SETUP, "js_disabled", js_fix())
    if code == "screen_recording":
        return Problem(message, EXIT_BROWSER, "screen_recording", screen_fix())
    return Problem(message, EXIT_BROWSER, "browser_failed", [])


# ---------------------------------------------------------------- 自检

def doctor(paths: Paths, cfg: Config, alias: str = "", screenshots: bool = True) -> dict:
    """静默档逐项自检：设备登记且可写、ssh 连得上（含锁屏状态）、浏览器允许从 ssh 控制、可用窗口、页面 JS、截图权限。"""
    checks: list = []

    def add(key, title, ok, detail="", fix=()):
        checks.append({"key": key, "title": title, "ok": ok, "detail": detail, "fix": list(fix)})
        return ok

    def report(dev=None, screen="unknown", window=None):
        failed = next((c for c in checks if c["ok"] is False), None)
        prefs = cfg.prefs(dev.alias) if dev else None
        return {"ok": failed is None, "device": dev.alias if dev else alias, "title": dev.title if dev else "",
                "mode": prefs.mode if prefs else "silent", "is_workstation": bool(prefs and prefs.is_workstation),
                "screen": screen, "window": window, "checks": checks,
                "error_code": failed.get("error_code", "") if failed else "",
                "hint": next(iter(failed["fix"]), failed["detail"]) if failed else ""}

    try:
        mac = pick_device(paths, cfg, alias)
    except Problem as exc:
        add("device", "设备登记", False, str(exc), exc.fix)
        checks[-1]["error_code"] = exc.error_code
        return report()
    if not mac.writable:
        add("device", "设备登记", False, f"{mac.alias} 是只读设备", register_fix(mac))
        checks[-1]["error_code"] = "device_read_only"
        return report(mac)
    add("device", "设备登记", True, f"{mac.title}（{mac.alias}）· 可写")
    dev = Device(paths, mac, cfg.prefs(mac.alias))
    try:
        screen = dev.reach()
    except Problem as exc:
        add("ssh", "经 ssh 连接", False, str(exc), exc.fix)
        checks[-1]["error_code"] = exc.error_code
        return report(mac)
    add("ssh", "经 ssh 连接", True, f"在线 · {SCREEN_WORDS[screen]}")
    shot = f"{MAC_TMP}/probe-{uuid.uuid4().hex[:8]}.png" if screenshots else ""
    try:
        got = dev.mac("probe", 60, shot_path=shot, hint=dev.prefs.window_hint)
    except Problem as exc:
        got = {"ok": False, "code": exc.error_code, "message": str(exc), "fix": exc.fix}
    if not got.get("ok"):
        problem = browser_problem(got, mac.alias)
        add("browser", "浏览器允许从 ssh 控制", False, str(problem), got.get("fix") or problem.fix)
        checks[-1]["error_code"] = problem.error_code
        return report(mac, screen)
    if not got.get("running"):
        add("browser", "浏览器允许从 ssh 控制", False, f"Mac 上 {got.get('browser') or '浏览器'} 没开",
            ["在 Mac 上打开工作用的浏览器窗口。"])
        checks[-1]["error_code"] = "browser_not_running"
        return report(mac, screen)
    windows = got.get("windows") or []
    add("browser", "浏览器允许从 ssh 控制", True, f"{got.get('browser') or '浏览器'}，{len(windows)} 个窗口")
    window = None
    try:
        picked = pick_window(windows, dev.prefs.window_hint)
        window = {"id": picked.get("id"), "title": picked.get("title")}
        add("window", "可用的浏览器窗口", True, f"默认用 {window['id']}「{window['title']}」")
    except Problem as exc:
        add("window", "可用的浏览器窗口", False, str(exc), exc.fix)
        checks[-1]["error_code"] = exc.error_code
    if "js" in got:
        add("js", "读正文（Apple 事件里的 JavaScript）", bool(got["js"]),
            "开着" if got["js"] else f"没开（{got.get('js_error')}）", [] if got["js"] else js_fix())
        if not got["js"]:
            checks[-1]["error_code"] = "js_disabled"
    if screenshots and "shot" in got:
        fine = bool(got["shot"])
        add("screen", "截图（屏幕录制）权限", fine, "能截到窗口" if fine else str(got.get("shot_error")),
            [] if fine else screen_fix())
        if not fine:
            checks[-1]["error_code"] = "screen_recording"
    return report(mac, screen, window)


# ---------------------------------------------------------------- 选窗口、读网页

def pick_window(windows: list, hint: str = "", window_id=None) -> dict:
    """可用的窗口：普通（不是无痕）、没最小化、看得见。有提示词时只要带提示词的；再优先已经开着目标域名的
    （多半是登录着的那个 Profile），再优先不是最前面的那个（用户可能正在用）。"""
    if window_id is not None:
        for w in windows:
            if str(w.get("id")) == str(window_id):
                return w
        raise Problem(f"浏览器没有 id 为 {window_id} 的窗口，先运行 browser windows 看现有窗口", EXIT_SETUP, "no_window")
    usable = [w for w in windows if w.get("mode", "normal") == "normal" and not w.get("minimized")
              and w.get("visible", True)]
    if hint:
        usable = [w for w in usable if w.get("has_hint")]
        if not usable:
            raise Problem(f"没有哪个可用的浏览器窗口里有含“{hint}”的标签", EXIT_SETUP, "no_window",
                          ["在 Mac 上打开工作 Profile 的窗口（不要最小化），或在设置页改选窗口提示词。"])
    if not usable:
        raise Problem("Mac 上没有能用的浏览器窗口（都最小化了、是无痕窗口，或者没开）", EXIT_SETUP, "no_window",
                      ["在 Mac 上打开一个浏览器普通窗口（工作 Profile），不要最小化；放在别的窗口后面没关系。"])
    usable.sort(key=lambda w: (not w.get("has_host"), w.get("index") == 1, -(w.get("index") or 0)))
    return usable[0]


def classify(title: str, url: str, text: str) -> str:
    """ok / blocked（条件访问、要设备证书）/ login（落到登录页）。"""
    low_url = (url or "").lower()
    blob = f"{title}\n{url}\n{text}".lower()
    if any(mark in blob for mark in BLOCK_MARKS) or "err_bad_ssl_client_auth_cert" in low_url or "client_cert" in low_url:
        return "blocked"
    short = len(text or "") < 800
    if short and any(mark in blob for mark in CERT_MARKS):
        return "blocked"
    if LOGIN_URL_RE.match(url or "") or (short and any(word in blob for word in LOGIN_WORDS)):
        return "login"
    return "ok"


def check_url(url: str) -> str:
    if not re.match(r"^https?://[^\s\x00-\x1f\x7f]+$", url or ""):
        raise Problem("地址要以 http:// 或 https:// 开头，不能有空白或控制字符", EXIT_USAGE, "bad_url")
    host = urllib.parse.urlsplit(url).hostname or ""
    if not host:
        raise Problem("地址里没有域名", EXIT_USAGE, "bad_url")
    return host


@dataclasses.dataclass(frozen=True)
class BrowseRequest:
    """read / shot / eval 一次要做的事，命令行在入口处整理好。"""

    url: str
    wait_text: str = ""
    timeout: float = 30.0
    max_chars: int = 30000
    shot_out: str = ""
    eval_js: str = ""
    keep_tab: bool = False
    visible: bool = False
    window_id: int | None = None


def browse(paths: Paths, dev: Device, req: BrowseRequest) -> dict:
    """在 Mac 的浏览器窗口里后台开临时标签页读正文，按要求截图或跑 JS，用完按标签 id 关掉。"""
    host = check_url(req.url)
    screen = dev.reach()
    with device_lock(paths, dev.alias):
        listed = dev.mac("windows", 60, host=host, hint=dev.prefs.window_hint)
        if not listed.get("ok"):
            raise browser_problem(listed, dev.alias)
        window = pick_window(listed.get("windows") or [], dev.prefs.window_hint, req.window_id)
        remote_shot = f"{MAC_TMP}/{uuid.uuid4().hex}.png" if req.shot_out else ""
        got = dev.mac("browse", int(req.timeout) * 2 + 90, window_id=window.get("id"), url=req.url,
                      visible=req.visible, wait_text=req.wait_text, timeout=req.timeout, max_chars=req.max_chars,
                      shot_path=remote_shot, eval_js=req.eval_js, keep_tab=req.keep_tab)
        shot_path = ""
        if got.get("shot") and req.shot_out:
            shot_path = str(dev.fetch(remote_shot, Path(req.shot_out)))
    notes = [str(n) for n in got.get("notes") or ()]
    if not got.get("ok"):
        problem = browser_problem(got, dev.alias)
        if got.get("closed") is False:
            problem.fix.append("临时标签页没关上，请用户在 Mac 上手动关掉它。")
        problem.fix.extend(notes)
        raise problem
    if screen == "locked":
        notes.append("Mac 已锁屏：后台标签照常打开，截图可能是黑的")
    page = got.get("page") or {}
    if page.get("js") is False:
        notes.append("浏览器没开「允许 Apple 事件中的 JavaScript」，只读到标题和网址。" + js_fix()[0])
    kept = got.get("kept")
    if kept is not None:
        notes.append(f"按要求留着这个标签页（标签 id {kept}）")
    elif not got.get("closed"):
        notes.append("临时标签页没关上，请用户在 Mac 上手动关掉它。")
    status = classify(page.get("title", ""), page.get("url", ""), page.get("text", ""))
    return {"ok": status == "ok", "engine": "mac", "device": dev.alias, "mode": dev.prefs.mode, "status": status,
            "title": page.get("title", ""), "url": req.url, "final_url": page.get("url", ""),
            "text": page.get("text", ""), "screenshot": shot_path, "eval": got.get("eval"), "window": window.get("id"),
            "closed": bool(got.get("closed")) and kept is None, "kept_tab": kept, "screen": screen, "notes": notes,
            "error_code": "" if status == "ok" else status, "hint": "" if status == "ok" else STATUS_WORDS[status]}


# ---------------------------------------------------------------- 桌面操控档

HELPER_ROOT = Path(__file__).resolve().parents[3] / "helper"     # 插件根下随包分发的助手源码和安装脚本
# 随包文件 → 推到 Mac 上的位置：安装脚本放一个短路径，用户在 Mac 终端里只敲 bash ~/.covey/install-mac-helper.sh
HELPER_FILES = {"install.sh": "~/.covey/install-mac-helper.sh",
                "CoveyMacHelper/main.swift": "~/.covey/mac-helper/src/CoveyMacHelper/main.swift",
                "CoveyMacHelper/Info.plist": "~/.covey/mac-helper/src/CoveyMacHelper/Info.plist"}
HELPER_BIN = "Applications/CoveyMacHelper.app/Contents/MacOS/CoveyMacHelper"   # 相对 Mac 家目录（covey device run 在家目录跑）
HELPER_POLICY = "~/.covey/mac-helper/policy.json"               # 助手自己认的档位，只在用户切档位时由开发机改
HELPER_INBOX = "~/.covey/mac-helper/inbox"                      # 带输入文字的请求文件：助手的 call 读完就删
HELPER_SECONDS = 10.0          # 助手一次操作的上限；外层 covey device run 再多给 10 秒，不把慢当成离线
HELPER_LONG_SECONDS = 15.0     # 截屏、读控件树的上限
WORKSTATION_MINUTES = 30       # 办公主力机切到桌面操控档后多久自动回落静默档
TEXT_MAX = 20000               # 一次最多输入这么多字
APPROVAL_HOURS = 2             # 用户的批准多久内有效
AUDIT_MAX = 2 << 20            # 审计日志超过 2 MiB 换一个文件
SKIPPED_START = "用户选择不回答此题"   # 问题卡上点了不回答时记下的话，不算批准
BUNDLE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
APPROVAL_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
QUESTION_TOKEN_RE = re.compile(r"([0-9a-f]{16})(?:-([0-9]{1,3}))?")
CAPTURE_PATH_RE = re.compile(r"/[^\x00-\x1f]*/\.covey/mac-helper/out/cap-[0-9a-f-]{36}\.jpg")

# 高危 App：真实 bundle ID（小写）→ 类别。和助手 main.swift 的 highRiskBundles 是同一张表（有测试核对两边一致）。
# 终端类也包括能直接跑脚本的（脚本编辑器、自动操作、快捷指令）和带终端面板的编辑器；系统类包括系统授权框和「仍要打开」框。
HIGH_RISK_BUNDLES = {
    "com.apple.terminal": "terminal",
    "com.googlecode.iterm2": "terminal",
    "dev.warp.warp-stable": "terminal",
    "com.mitchellh.ghostty": "terminal",
    "org.alacritty": "terminal",
    "net.kovidgoyal.kitty": "terminal",
    "com.github.wez.wezterm": "terminal",
    "com.apple.scripteditor2": "terminal",
    "com.apple.automator": "terminal",
    "com.apple.shortcuts": "terminal",
    "com.microsoft.vscode": "terminal",
    "com.todesktop.230313mzl4w4u92": "terminal",
    "com.apple.systempreferences": "system",
    "com.apple.securityagent": "system",
    "com.apple.usernotificationcenter": "system",
    "com.apple.coreservices.uiagent": "system",
    "com.apple.keychainaccess": "secrets",
    "com.apple.passwords": "secrets",
    "com.1password.1password": "secrets",
    "com.agilebits.onepassword7": "secrets",
    "com.bitwarden.desktop": "secrets",
    "com.lastpass.lastpass": "secrets",
    "com.dashlane.dashlane": "secrets",
    "org.keepassxc.keepassxc": "secrets",
}
# 同一批 App 的进程名（小写）；开发机这一侧拿 bundle ID 的最后一段比对，助手那边按真实进程名比对
HIGH_RISK_NAMES = {
    "terminal": "terminal", "iterm2": "terminal", "iterm": "terminal", "warp": "terminal", "ghostty": "terminal",
    "alacritty": "terminal", "kitty": "terminal", "wezterm": "terminal", "wezterm-gui": "terminal",
    "script editor": "terminal", "automator": "terminal", "shortcuts": "terminal", "visual studio code": "terminal",
    "cursor": "terminal",
    "system settings": "system", "system preferences": "system", "systempreferences": "system",
    "securityagent": "system", "usernotificationcenter": "system", "coreservicesuiagent": "system",
    "keychain access": "secrets", "passwords": "secrets", "1password": "secrets", "1password 7": "secrets",
    "bitwarden": "secrets", "lastpass": "secrets", "dashlane": "secrets", "keepassxc": "secrets",
}
RISK_WORDS = {"terminal": "终端", "system": "系统设置", "secrets": "钥匙串或密码管理器"}
# 命令行写法 → 助手的动作名。后台的经辅助功能直接投给控件，不抢焦点；前台的要先把 App 提到前面
AX_OPS = {"press": "press", "confirm": "confirm", "show-menu": "show_menu", "raise": "raise", "focus": "focus",
          "set-value": "set_value"}
GUI_OPS = {"click": "click", "double-click": "double_click", "right-click": "right_click", "scroll": "scroll",
           "type": "type", "key": "key"}
TEXT_OPS = ("set-value", "type")
POINT_OPS = ("click", "double-click", "right-click", "scroll")
# 用户在问题卡上的回答只认固定的选项文字（整句比对，自己写的话一律不算，"不能允许"这类否定也就不会被当成同意）；
# 选的是「允许此 App…」才记住这个 App
APPROVE_ANSWERS = ("允许", "仅这次允许")
REMEMBER_PREFIX = "允许此 App"
REMEMBER_OPTION = "允许此 App（以后免确认，可在设置页撤销）"
SCREEN_WORDS_FOR_APPROVAL = ("整屏", "全屏", "整个屏幕")   # 整屏截图的批准，题面里要说明是整屏
HELPER_LEASE = 12 * 3600       # 闲置 Mac 的桌面操控档在助手那边一次给 12 小时，开发机用的时候自动续
HELPER_EXITS = {"blocked": EXIT_BLOCKED, "not_ready": EXIT_SETUP, "failed": EXIT_BROWSER, "bad_request": EXIT_USAGE}


def risk_of(bundle: str) -> str:
    """高危 App 的类别（terminal / system / secrets），不是就空的。"""
    low = bundle.lower()
    if low in HIGH_RISK_BUNDLES:
        return HIGH_RISK_BUNDLES[low]
    return HIGH_RISK_NAMES.get(low.rsplit(".", 1)[-1], "")


def effective_mode(prefs: DevicePrefs, now: float | None = None) -> str:
    """真正生效的档位：桌面操控档的限时过了就回到静默档；办公主力机的桌面操控档必须带限时（手改出来的不限时不算）。
    助手那边按同一条规矩再算一遍（main.swift 的 Policy.desktop）。"""
    if prefs.mode != "desktop":
        return "silent"
    now = time.time() if now is None else now
    if prefs.desktop_until:
        capped = not prefs.is_workstation or prefs.desktop_until - now <= WORKSTATION_MINUTES * 60 + 120
        return "desktop" if now < prefs.desktop_until and capped else "silent"
    return "silent" if prefs.is_workstation else "desktop"


def switch_mode(paths: Paths, alias: str, mode: str, now: float | None = None) -> Config:
    """切档位：只有用户在设置页点才会切，命令行不提供（不让话题里的 Agent 自己打开桌面操控）。办公主力机切到桌面操控档
    只给 WORKSTATION_MINUTES 分钟，到点两边各自回落静默档。"""
    if mode not in MODES:
        raise Problem(f"档位只有 {'、'.join(MODES)}", EXIT_USAGE, "bad_args")
    workstation = load_config(paths).prefs(alias).is_workstation
    until = (time.time() if now is None else now) + WORKSTATION_MINUTES * 60 if mode == "desktop" and workstation else 0.0
    return save_device_prefs(paths, alias, mode=mode, desktop_until=until)


def helper_policy(prefs: DevicePrefs, now: float | None = None) -> dict:
    """写给助手的档位：期限用相对秒数（ttl），助手按它自己那台 Mac 上文件的修改时间算到期，两台机器的钟差不影响。
    办公主力机给剩下的限时；闲置 Mac 一次给 HELPER_LEASE，开发机用的时候自动续，切回仅网页没同步上也最多留这么久。"""
    now = time.time() if now is None else now
    if effective_mode(prefs, now) != "desktop":
        return {"mode": "silent", "ttl": 0, "workstation": prefs.is_workstation}
    ttl = prefs.desktop_until - now if prefs.desktop_until else HELPER_LEASE
    return {"mode": "desktop", "ttl": round(ttl), "workstation": prefs.is_workstation}


def default_desktop_alias(cfg: Config, macs: list[MacDevice]) -> str:
    """默认用哪台做桌面操控：明确选过的；没选过就看默认那台在不在桌面操控档；再不然第一台处在桌面操控档的 Mac（闲置的
    优先）；都没有是空的。"""
    names = [m.alias for m in macs]
    if cfg.default_desktop_device in names:
        return cfg.default_desktop_device
    on = [m.alias for m in macs if effective_mode(cfg.prefs(m.alias)) == "desktop"]
    if cfg.default_browser_device in on:
        return cfg.default_browser_device
    idle = [alias for alias in on if not cfg.prefs(alias).is_workstation]
    return (idle or on or [""])[0]


def install_fix(alias: str) -> list:
    return [f"请用户在 Mac 本机的「终端」里装一次桌面助手：先在开发机运行 mac_use.py desktop helper-install-cmd --device {alias} "
            "拿到命令，再把命令原样转给用户；装的时候系统会弹两次授权框，要用户自己点。"]


def approval_fix(app: str, remember_ok: bool) -> list:
    options = f"「仅这次允许」「{REMEMBER_OPTION}」「不允许」" if remember_ok else "「允许」「不允许」"
    return [f"先用问题卡问用户：题面写明要在 {app} 里做什么（题面里要有 {app} 这串字），选项就用 {options}，检查点写 "
            "requires_user 和 questions，这道题给一个 id；用户选了同意的选项后带 --approved <那道题的 id> 重跑，每个批准只放行"
            "一次操作" + ("；用户选了「允许此 App」再加 --remember-app。" if remember_ok else "。这类 App 每次都要问，不能记住。")]


HELPER_FIXES = {
    "helper_not_running": "助手没在跑：请用户在 Mac 本机终端重跑一次桌面助手的安装命令（desktop helper-install-cmd 拿）。",
    "no_accessibility": "请用户在 Mac 的 系统设置 › 隐私与安全性 › 辅助功能 里打开 CoveyMacHelper（或在 Mac 终端重跑安装命令）。",
    "no_screen_recording": "请用户在 Mac 的 系统设置 › 隐私与安全性 › 屏幕与系统录音 里打开 CoveyMacHelper，再重跑安装命令。",
    "silent_mode": "助手那边还是静默档：请用户在设置页把这台 Mac 重新切一次桌面操控档（切的时候会同步给助手）。",
    "outside_window": "先截图（desktop screenshot）或读控件树确认目标在哪，按截图像素（带 --shot）或控件编号操作。",
    "occluded": "目标被别的窗口挡住了：先截图看清楚，或改用控件编号走后台操作。",
    "not_frontmost": "没能把目标 App 提到前面：请用户看一下 Mac 上是不是有弹框。",
    "scale_mismatch": "重新截一张图再按它的像素点，不要缩放截图。",
    "element_stale": "界面变了：重新读控件树（desktop tree）拿新的控件编号。",
    "screen_locked": "请用户解锁 Mac 后再试；不要试图唤醒或改锁屏设置。",
    "screen_away": "Mac 屏幕前没人登录：请用户登录桌面后再试。",
    "screen_unknown": "看不出 Mac 的登录会话：请用户确认 Mac 开着、已登录桌面，再跑 desktop doctor。",
    "window_moved": "截图以后窗口挪过：重新截一张，再按新截图的像素点。",
    "interrupted": "打字中途焦点离开了目标 App：先截图看看 Mac 上发生了什么，再决定要不要接着打剩下的字。",
    "expired": "助手排队太久，这次没做：稍后重试，先确认上一个操作的结果。",
}


@dataclasses.dataclass(frozen=True)
class Approval:
    answer: str        # 用户答的那道题的 id（记进审计）
    key: str           # 答案号:题目 id，用过一次就作废
    remember: bool     # 用户选的是「允许此 App」


def current_topic() -> str:
    """当前话题：Bridge 开工时写进任务目录 device-turn.json 的 topic（和设备通道认的是同一个）。"""
    task = os.environ.get("COVEY_TASK_DIR", "").strip()
    if not task:
        return ""
    try:
        turn = json.loads((Path(task) / "device-turn.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    topic = turn.get("topic") if isinstance(turn, dict) else ""
    return topic if isinstance(topic, str) else ""


def question_records(folder: Path, given: str, topic: str, now: float) -> list:
    """given 可能指的本话题问题记录，最近答的在前：答案号（16 位十六进制）直接读那一份；题目 id 就在最近
    APPROVAL_HOURS 小时里改过的记录里找。"""
    match = QUESTION_TOKEN_RE.fullmatch(given)
    if match:
        files = [folder / f"{match.group(1)}.json"]
    else:
        cutoff = now - APPROVAL_HOURS * 3600
        with os.scandir(folder) as found:
            files = [Path(e.path) for e in found if e.name.endswith(".json") and e.stat().st_mtime >= cutoff]
    records = []
    for path in files:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and record.get("topic_id") == topic:
            records.append(record)
    return sorted(records, key=lambda r: float(r.get("answered_at") or 0), reverse=True)


def owner_words(record: dict, question: dict) -> list:
    """用户对这道题的回答（点了不回答的不算），每项去掉首尾空白。"""
    answers = record.get("answers") if isinstance(record.get("answers"), dict) else {}
    entry = answers.get(str(question.get("id") or ""))
    found = entry.get("answers") if isinstance(entry, dict) else None
    return [str(w).strip() for w in found or () if str(w).strip() and not str(w).startswith(SKIPPED_START)]


def used_approvals(paths: Paths) -> Path:
    return paths.plugin_data / "approvals-used.json"


def check_approval(paths: Paths, given: str, subjects: tuple, now: float | None = None) -> Approval:
    """--approved 指的那道题：本话题的、用户本人答的（不是管家、负责人或群里别人）、APPROVAL_HOURS 小时内、还没用过；
    题面（标题、问题、补充说明）里写着这次要操作的对象（bundle ID，整屏截图是「整屏」），答案整句是固定的同意选项。
    和设备通道核对危险命令同一套记录（``<状态目录>/questions/``）。只核对，不作废：真去做之前调 consume_approval。"""
    now = time.time() if now is None else now
    if not APPROVAL_RE.fullmatch(given):
        raise Problem("--approved 要写问题卡里那道题的 id", EXIT_USAGE, "bad_args")
    topic = current_topic()
    if paths.state_dir is None or not topic:
        raise Problem("不在 Covey 话题里，核对不了用户的批准", EXIT_BLOCKED, "approval_unverifiable",
                      ["要在话题里先用问题卡问用户，用户答了再带 --approved 重跑。"])
    try:
        records = question_records(paths.state_dir / "questions", given, topic, now)
        used = json.loads(used_approvals(paths).read_text(encoding="utf-8")) if used_approvals(paths).is_file() else {}
    except (OSError, ValueError) as exc:
        raise Problem(f"读不了问题记录：{exc}", EXIT_BLOCKED, "approval_unverifiable") from exc
    match = QUESTION_TOKEN_RE.fullmatch(given)
    why = f"本话题里没有 id 是「{given}」的问题"
    for record in records:
        questions = [q for q in record.get("questions") or () if isinstance(q, dict)]
        if match and match.group(2):
            chosen = questions[int(match.group(2)) - 1:int(match.group(2))]
        elif match:
            chosen = questions
        else:
            chosen = [q for q in questions if q.get("id") == given]
        if not chosen:
            continue
        if len(chosen) > 1:
            why = f"答案号 {given} 对应好几道题：用「{given}-<第几题>」或那道题的 id"
            continue
        question = chosen[0]
        key = f"{record.get('token') or ''}:{question.get('id') or ''}"
        words = owner_words(record, question)
        text = " ".join(str(question.get(k) or "") for k in ("header", "question", "context")).lower()
        by = record.get("answer_by") if isinstance(record.get("answer_by"), dict) else {}
        if record.get("status") != "answered":
            why = f"「{given}」用户还没答"
        elif by.get("party") != "owner":
            why = f"「{given}」不是用户本人答的"
        elif record.get("response_kind") in ("feedback", "set_aside") or not words:
            why = f"用户没有答「{given}」（只写了补充说明、点了不处理或不回答）"
        elif now - float(record.get("answered_at") or 0) > APPROVAL_HOURS * 3600:
            why = f"「{given}」是 {APPROVAL_HOURS} 小时以前批准的，重新问一次"
        elif key in used:
            why = f"「{given}」已经用过一次了：每个批准只放行一次操作，重新问"
        elif not any(subject.lower() in text for subject in subjects):
            why = f"「{given}」的题面里没写这次要操作的 {subjects[0]}：题面要写明是哪个 App"
        elif not all(w in APPROVE_ANSWERS or w.startswith(REMEMBER_PREFIX) for w in words):
            said = "、".join(words)
            why = f"用户对「{given}」的回答不是同意的选项（{said if len(said) <= 40 else said[:39] + '…'}）"
        else:
            return Approval(given, key, any(w.startswith(REMEMBER_PREFIX) for w in words))
    raise Problem(f"--approved {given} 没通过：{why}", EXIT_BLOCKED, "approval_invalid",
                  ["照问题卡的规矩重新问用户，用户选了同意的选项再用那道题的 id。"])


def consume_approval(paths: Paths, approval: Approval) -> None:
    """真去做之前把这个批准记成用过（每个批准只放行一次操作）；APPROVAL_HOURS 以前的记录顺手清掉。"""
    now = time.time()
    with held(paths.plugin_data / "approvals.lock", 10, "批准记录正被另一个进程写，稍后再试"):
        path = used_approvals(paths)
        try:
            used = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except (OSError, ValueError):
            used = {}
        if approval.key in used:
            raise Problem(f"「{approval.answer}」刚被另一个操作用掉了，重新问用户", EXIT_BLOCKED, "approval_invalid")
        kept = {k: v for k, v in used.items() if isinstance(v, (int, float)) and now - v < APPROVAL_HOURS * 3600}
        kept[approval.key] = round(now, 3)
        write_private(path, json.dumps(kept) + "\n")


def audit(paths: Paths, row: dict) -> None:
    """开发机这一侧的审计：只记设备、档位、动作、目标 bundle ID、输入的字节数、结果和批准的题号，绝不记输入的文字、
    截图或控件内容。写不进去只在标准错误说一句，不挡操作。"""
    path = paths.plugin_data / "desktop-audit.jsonl"
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size > AUDIT_MAX:
            os.replace(path, path.with_name(path.name + ".1"))
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(dict(row, at=round(time.time(), 3)), ensure_ascii=False) + "\n")
    except OSError as exc:
        say(f"桌面操控的审计没写进去：{exc}", err=True)


def jpeg_size(path: Path) -> tuple[int, int]:
    """JPEG 的像素宽高（读文件头的 SOF 段）；不是 JPEG 或读不出来报错。"""
    data = path.read_bytes()
    if data[:2] != b"\xff\xd8":
        raise Problem(f"{path} 不是 JPEG 截图", EXIT_USAGE, "bad_shot")
    at = 2
    while at + 9 < len(data):
        if data[at] != 0xFF:
            at += 1
            continue
        marker = data[at + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return width, height
        if marker in (0xFF, 0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            at += 1 if marker == 0xFF else 2      # 填充字节和不带长度的标记
            continue
        at += 2 + struct.unpack(">H", data[at + 2:at + 4])[0]
    raise Problem(f"{path} 读不出尺寸", EXIT_USAGE, "bad_shot")


@dataclasses.dataclass(frozen=True)
class ShotFrame:
    """一张桌面截图在屏幕上的位置：左上角（点）、原分辨率像素宽高和缩放（像素 / 点）。截图时和图片一起存成旁边的 .json。"""

    device: str
    kind: str
    bundle_id: str
    origin_x: float
    origin_y: float
    width_px: int
    height_px: int
    scale: float
    window_id: int | None = None
    width_pt: float = 0.0
    height_pt: float = 0.0

    def to_point(self, x: float, y: float) -> tuple[float, float]:
        """截图像素 → 屏幕坐标（点）：按原分辨率的缩放换算，截图不能被缩过（读图前已核对文件的像素尺寸）。"""
        if not (0 <= x < self.width_px and 0 <= y < self.height_px):
            raise Problem(f"像素坐标 ({x:g}, {y:g}) 不在截图里（{self.width_px}×{self.height_px}）", EXIT_BLOCKED,
                          "outside_window", [HELPER_FIXES["outside_window"]])
        return round(self.origin_x + x / self.scale, 2), round(self.origin_y + y / self.scale, 2)


def load_shot(path: Path, alias: str) -> ShotFrame:
    """读截图旁边的 .json，并核对图片的像素尺寸没变：截图被缩放过，按它的像素换算出来的坐标就会错位，直接拒绝。"""
    try:
        raw = json.loads(path.with_name(path.name + ".json").read_text(encoding="utf-8"))
        frame = ShotFrame(device=str(raw["device"]), kind=str(raw["kind"]), bundle_id=str(raw.get("bundle_id") or ""),
                          origin_x=float(raw["origin"][0]), origin_y=float(raw["origin"][1]),
                          width_px=int(raw["width_px"]), height_px=int(raw["height_px"]), scale=float(raw["scale"]),
                          window_id=int(raw["window_id"]) if raw.get("window_id") is not None else None,
                          width_pt=float(raw["size"][0]), height_pt=float(raw["size"][1]))
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise Problem(f"{path} 不是 desktop screenshot 截的图（旁边没有它的 .json）", EXIT_USAGE, "bad_shot",
                      ["先用 mac_use.py desktop screenshot 截一张，再按那张图的像素给坐标。"]) from exc
    if frame.device != alias:
        raise Problem(f"这张截图是 {frame.device} 上的，不是 {alias}", EXIT_BLOCKED, "shot_device_mismatch")
    if frame.scale <= 0 or jpeg_size(path) != (frame.width_px, frame.height_px):
        raise Problem("截图被缩放或改过，按它的像素点会错位", EXIT_BLOCKED, "scaled_shot", [HELPER_FIXES["scale_mismatch"]])
    return frame


class Desktop:
    """选定的一台 Mac 上的桌面助手：每个请求先过开发机这一层护栏，再经 covey device 交给 Mac 上的助手（它再查一遍）。"""

    def __init__(self, paths: Paths, dev: Device, prefs: DevicePrefs) -> None:
        self.paths = paths
        self.dev = dev
        self.prefs = prefs
        self.alias = dev.alias
        self.mode = effective_mode(prefs)

    def require_desktop(self) -> None:
        """护栏一：静默档一律不碰桌面（不连 Mac 就拒绝）。"""
        if self.mode == "desktop":
            return
        lapsed = "（桌面操控档的限时已过，自动回到了静默档）" if self.prefs.mode == "desktop" else ""
        raise Problem(f"{self.alias} 是静默档{lapsed}，不看屏幕、不动桌面", EXIT_BLOCKED, "silent_mode",
                      ["要用桌面操控，请用户在网页设置 › 插件 › Mac Use 里把这台 Mac 切到桌面操控档；不要自己改配置文件。"])

    def require_screen(self) -> str:
        """护栏三：动手之前先用只读的 ioreg 看锁屏，锁屏或屏幕前没人登录就中止。"""
        screen = self.dev.reach()
        if screen in ("locked", "away"):
            raise Problem(f"{self.alias} {SCREEN_WORDS[screen]}，没动", EXIT_SETUP, f"screen_{screen}",
                          [HELPER_FIXES[f"screen_{screen}"]])
        return screen

    def gate_read(self, app: str, approved: str) -> Approval | None:
        """读控件树、截某个 App 的窗口：密码类 App 要用户批准，别的直接读。返回要用掉的批准（没有是 None）。"""
        if risk_of(app) != "secrets":
            return None
        if not approved:
            raise Problem(f"{app} 是密码类 App，读它的控件或截它的窗口要用户批准", EXIT_BLOCKED, "needs_approval",
                          approval_fix(app, False))
        return check_approval(self.paths, approved, (app,))

    def gate_write(self, app: str, approved: str, remember: bool) -> tuple[Approval | None, bool]:
        """护栏二和三的写操作放行：高危 App、办公主力机每次都要用户批准；别的 App 第一次要批准，用户选了「允许此 App」
        才记住（设置页能撤销）。批准要写明是这个 App、只放行一次。返回 (要用掉的批准, 这次有没有记住这个 App)。"""
        risk = risk_of(app)
        if not approved:
            if risk:
                raise Problem(f"{app} 是高危 App（{RISK_WORDS[risk]}），每次操作都要用户批准", EXIT_BLOCKED,
                              "needs_approval", approval_fix(app, False))
            if self.prefs.is_workstation:
                raise Problem(f"{self.alias} 是办公主力机，桌面上的每个写操作都要用户批准", EXIT_BLOCKED, "needs_approval",
                              approval_fix(app, False))
            if app in self.prefs.allowed_apps:
                return None, False
            raise Problem(f"第一次在 {self.alias} 上操作 {app}，要用户批准", EXIT_BLOCKED, "needs_approval",
                          approval_fix(app, True))
        approval = check_approval(self.paths, approved, (app,))
        keep = remember and approval.remember and not risk and not self.prefs.is_workstation
        if keep and app not in self.prefs.allowed_apps:
            self.prefs = save_device_prefs(self.paths, self.alias,
                                           allowed_apps=tuple(sorted({*self.prefs.allowed_apps, app}))).prefs(self.alias)
        return approval, keep

    def call(self, request: dict, seconds: float = HELPER_SECONDS, renew: bool = True) -> dict:
        """把一个请求交给助手，返回它的回答（ok 为真）；被拦下或出错转成 Problem。带输入文字的请求先写成 0600 的请求文件
        经 covey device put 传过去（内容不进命令行、ps 和设备审计；带一个随机 nonce，审计里记的文件 sha256 也撞不出短
        密码），助手的 call 读完立刻删；这一步之后出任何错都顺手删一次。助手说是静默档、开发机这边是桌面操控档时，
        多半是助手那边的期限到了：续一次再试。"""
        request = dict(request, timeout=seconds)
        name = ""
        if "text" in request:
            name = f"{uuid.uuid4().hex}.json"
            request["nonce"] = uuid.uuid4().hex
            local = self.paths.plugin_data / "outbox" / name
            write_private(local, json.dumps(request, ensure_ascii=False))
            try:
                self.dev.put(local, f"{HELPER_INBOX}/{name}")
            finally:
                local.unlink()
            argv = [HELPER_BIN, "call", "--file", f"{HELPER_INBOX}/{name}"]
        else:
            argv = [HELPER_BIN, "call", json.dumps(request, ensure_ascii=False, separators=(",", ":"))]
        try:
            body = self.dev.run(argv, seconds + 10)
        except Problem as exc:
            if name:     # 请求文件可能没人读：删掉，不把要输入的文字留在 Mac 上
                with contextlib.suppress(Problem):
                    self.dev.run(["/bin/rm", "-f", f".covey/mac-helper/inbox/{name}"], 30)
            if "SpawnFailed" not in str(exc) and "No such file" not in str(exc):
                raise
            raise Problem(f"{self.alias} 上还没装桌面助手", EXIT_SETUP, "helper_not_installed", install_fix(self.alias)) from exc
        out = (body.get("out") or "").strip()
        try:
            reply = json.loads(out[out.find("{"):]) if "{" in out else None
        except ValueError:
            reply = None
        if not isinstance(reply, dict):
            raise Problem(f"桌面助手的回答读不了（退出码 {body.get('code')}）", EXIT_BROWSER, "helper_error",
                          [HELPER_FIXES["helper_not_running"]])
        if reply.get("ok") is True:
            return reply
        code = str(reply.get("error_code") or "helper_error")
        if code == "silent_mode" and renew and self.mode == "desktop":
            self.sync_policy()
            return self.call({k: v for k, v in request.items() if k not in ("timeout", "nonce")}, seconds, renew=False)
        if code == "needs_approval":
            fix = approval_fix(str(request.get("bundle_id") or "这个 App"), False)
        else:
            fix = [HELPER_FIXES[code]] if code in HELPER_FIXES else []
        raise Problem(str(reply.get("message") or code), HELPER_EXITS.get(str(reply.get("kind")), EXIT_BROWSER), code, fix)

    def sync_policy(self) -> dict:
        """把开发机这边的档位写给助手（~/.covey/mac-helper/policy.json，0600）。同一台 Mac 的同步排队做，写之前重新读配置：
        用户刚点了开启又马上切回时，晚到的那次同步也写最新的档位，不会把旧档位盖回去。"""
        with held(self.paths.plugin_data / f"sync-{self.alias}.lock", 60, f"{self.alias} 的档位正在同步，稍后再试"):
            self.prefs = load_config(self.paths).prefs(self.alias)
            self.mode = effective_mode(self.prefs)
            policy = helper_policy(self.prefs)
            local = self.paths.plugin_data / "outbox" / f"policy-{uuid.uuid4().hex}.json"
            write_private(local, json.dumps(policy) + "\n")
            try:
                self.dev.put(local, HELPER_POLICY, overwrite=True)
            finally:
                local.unlink()
        return policy


@dataclasses.dataclass(frozen=True)
class ActRequest:
    """一次桌面写操作，命令行在入口处整理好：op 是命令行写法；坐标要么是屏幕上的点，要么是截图里的像素（shot）。"""

    op: str
    app: str
    element: str = ""
    role: str = ""
    x: float | None = None
    y: float | None = None
    shot: str = ""
    keys: str = ""
    dx: int = 0
    dy: int = -3
    text: str = ""


def desktop_doctor(paths: Paths, cfg: Config, alias: str = "") -> dict:
    """桌面操控档逐项自检：档位、设备、ssh（含锁屏）、助手装了没、在不在跑、版本、两项系统权限、助手认的档位对不对。"""
    checks: list = []

    def add(key, title, ok, detail="", fix=(), code=""):
        checks.append({"key": key, "title": title, "ok": ok, "detail": detail, "fix": list(fix), "error_code": code})

    def report(mac=None, mode="silent", screen="unknown"):
        failed = next((c for c in checks if c["ok"] is False), None)
        return {"ok": failed is None, "engine": "mac-desktop", "device": mac.alias if mac else alias,
                "title": mac.title if mac else "", "mode": mode, "screen": screen, "checks": checks,
                "error_code": failed["error_code"] if failed else "",
                "hint": next(iter(failed["fix"]), failed["detail"]) if failed else ""}

    try:
        macs = mac_devices(paths, cfg)
        mac = pick_device(paths, cfg, alias or default_desktop_alias(cfg, macs))
    except Problem as exc:
        add("device", "设备登记", False, str(exc), exc.fix, exc.error_code)
        return report()
    prefs = cfg.prefs(mac.alias)
    mode = effective_mode(prefs)
    if mode == "desktop":
        until = f"，{time.strftime('%H:%M', time.localtime(prefs.desktop_until))} 自动回落静默档" if prefs.desktop_until else ""
        add("mode", "档位", True, "桌面操控档" + until)
    else:
        add("mode", "档位", False, "静默档：桌面操控关着", ["要用桌面操控，请用户在网页设置 › 插件 › Mac Use 里切到桌面操控档。"],
            "silent_mode")
    if not mac.writable:
        add("device", "设备登记", False, f"{mac.alias} 是只读设备", register_fix(mac), "device_read_only")
        return report(mac, mode)
    dev = Device(paths, mac, prefs)
    try:
        screen = dev.reach()
    except Problem as exc:
        add("ssh", "经 ssh 连接", False, str(exc), exc.fix, exc.error_code)
        return report(mac, mode)
    add("ssh", "经 ssh 连接", True, f"在线 · {SCREEN_WORDS[screen]}")
    try:
        got = Desktop(paths, dev, prefs).call({"action": "permissions"})
    except Problem as exc:
        add("helper", "桌面助手", False, str(exc), exc.fix, exc.error_code)
        return report(mac, mode, screen)
    version = str(got.get("version") or "")
    add("helper", "桌面助手", version == HELPER_VERSION, f"在跑，版本 {version}",
        [] if version == HELPER_VERSION else [f"助手是旧版（要 {HELPER_VERSION}）：" + install_fix(mac.alias)[0]],
        "helper_outdated")
    add("accessibility", "辅助功能权限", got.get("accessibility") is True,
        "有" if got.get("accessibility") else "没有", [HELPER_FIXES["no_accessibility"]], "no_accessibility")
    add("screen_recording", "屏幕录制权限", got.get("screen_recording") is True,
        "有" if got.get("screen_recording") else "没有", [HELPER_FIXES["no_screen_recording"]], "no_screen_recording")
    policy = got.get("policy") if isinstance(got.get("policy"), dict) else {}
    seen = "桌面操控档" if policy.get("effective") == "desktop" else "静默档"
    add("policy", "助手认的档位", policy.get("effective") == mode, seen,
        ["请用户在设置页把这台 Mac 重新切一次档位（会同步给助手）。"], "policy_mismatch")
    return report(mac, mode, screen)


def shot_sidecar(out: Path, alias: str, got: dict) -> dict:
    """截图旁边存的 .json：之后按这张图的像素点击时，用它换算屏幕坐标、核对图没被缩放。"""
    frame = {"device": alias, "kind": got.get("kind"), "bundle_id": got.get("bundle_id") or "",
             "window_id": got.get("window_id"), "display_id": got.get("display_id"), "origin": got.get("origin"),
             "size": got.get("size"), "width_px": got.get("width_px"), "height_px": got.get("height_px"),
             "scale": got.get("scale"), "taken_at": round(time.time(), 3)}
    write_private(out.with_name(out.name + ".json"), json.dumps(frame, ensure_ascii=False) + "\n")
    return frame


def desktop_act(desk: Desktop, req: ActRequest, approved: str, remember: bool) -> dict:
    """一次桌面写操作：开发机这一层护栏（档位、高危 App、主力机、截图缩放）都过了，再看锁屏，最后交给助手。"""
    request: dict = {"bundle_id": req.app, "approval": ""}
    if req.op in AX_OPS:
        if not req.element or not req.role:
            raise Problem(f"{req.op} 要给 --element <控件编号> 和 --role <它的角色>（都在 desktop tree 里）", EXIT_USAGE, "bad_args")
        request.update(action="ax_act", op=AX_OPS[req.op], element=req.element, role=req.role)
    else:
        request.update(action="gui_act", op=GUI_OPS[req.op])
    if req.op in POINT_OPS:
        if req.x is None or req.y is None:
            raise Problem(f"{req.op} 要给 --x --y（屏幕上的点；带 --shot 时是那张截图里的像素）", EXIT_USAGE, "bad_args")
        x, y = req.x, req.y
        if req.shot:
            frame = load_shot(Path(req.shot), desk.alias)
            if frame.kind == "window" and frame.bundle_id and frame.bundle_id != req.app:
                raise Problem(f"这张截图是 {frame.bundle_id} 的窗口，不是 {req.app}", EXIT_BLOCKED, "shot_app_mismatch")
            x, y = frame.to_point(req.x, req.y)
            request["shot_scale"] = frame.scale
            if frame.kind == "window" and frame.window_id is not None:
                # 助手核对这个窗口现在还在原处、原大小，点落在它里面；窗口挪过换算出来的点就不对了
                request.update(shot_window=frame.window_id, shot_x=frame.origin_x, shot_y=frame.origin_y,
                               shot_w=frame.width_pt, shot_h=frame.height_pt)
        request.update(x=x, y=y, dx=req.dx, dy=req.dy)
    if req.op == "key":
        if not req.keys:
            raise Problem("key 要给 --keys（如 cmd+s、return）", EXIT_USAGE, "bad_args")
        request["keys"] = req.keys
    if req.op in TEXT_OPS:
        request["text"] = req.text
    approval, kept = desk.gate_write(req.app, approved, remember)
    request["approval"] = approval.answer if approval else ""
    desk.require_screen()
    if approval:
        consume_approval(desk.paths, approval)
    got = desk.call(request)
    return {"ok": True, "engine": "mac-desktop", "device": desk.alias, "mode": desk.mode, "action": "act", "op": req.op,
            "app": req.app, "foreground": bool(got.get("foreground")), "element": got.get("element") or req.element,
            "role": got.get("role") or "", "approved": request["approval"], "remembered_app": kept,
            "error_code": "", "hint": "", "notes": []}


def push_helper(desk: Desktop) -> list:
    """把随包的助手源码和安装脚本推到 Mac（只是文件：不编译、不注册、不弹框，这些由用户在 Mac 终端里运行安装脚本时做）。"""
    missing = [rel for rel in HELPER_FILES if not (HELPER_ROOT / rel).is_file()]
    if missing:
        raise Problem(f"插件里缺助手文件：{'、'.join(missing)}", EXIT_SETUP, "helper_missing", ["重新安装 Mac Use 插件。"])
    for rel, remote in HELPER_FILES.items():
        desk.dev.put(HELPER_ROOT / rel, remote, overwrite=True)
    return list(HELPER_FILES.values())


def helper_command() -> str:
    return f"bash {HELPER_FILES['install.sh']}"


def run_desktop(args, paths: Paths) -> int:
    """desktop 子命令：入口处把命令行整理好，过护栏，交给助手，按动作记审计。"""
    cfg = load_config(paths)
    if args.action == "doctor":
        report = desktop_doctor(paths, cfg, args.device)
        if args.json:
            say(json.dumps(report, ensure_ascii=False))
        else:
            print_doctor(report, "桌面操控档")
        return EXIT_OK if report["ok"] else EXIT_SETUP
    if args.action == "helper-install-cmd" and args.no_push:
        report = {"ok": True, "engine": "mac-desktop", "device": args.device, "command": helper_command(), "pushed": []}
        say(json.dumps(report, ensure_ascii=False) if args.json else report["command"])
        return EXIT_OK
    macs = mac_devices(paths, cfg)
    mac = pick_device(paths, cfg, args.device or default_desktop_alias(cfg, macs))
    if not mac.writable:
        raise Problem(f"{mac.alias} 是只读设备", EXIT_SETUP, "device_read_only", register_fix(mac))
    desk = Desktop(paths, Device(paths, mac, cfg.prefs(mac.alias)), cfg.prefs(mac.alias))
    row = {"device": mac.alias, "mode": desk.mode, "action": args.action, "op": getattr(args, "op", ""),
           "app": getattr(args, "app", "") or "", "payload_bytes": 0, "approved": getattr(args, "approved", "") or ""}
    try:
        report = desktop_command(args, desk)
    except Problem as exc:
        exc.device = mac.alias
        if args.action in ("state", "screenshot", "tree", "act"):
            audit(paths, dict(row, ok=False, error_code=exc.error_code))
        raise
    if args.action in ("state", "screenshot", "tree", "act"):
        audit(paths, dict(row, ok=True, error_code="", payload_bytes=report.pop("payload_bytes", 0),
                          approved=report.get("approved", ""), remembered=report.get("remembered_app", False)))
    if args.json:
        say(json.dumps(report, ensure_ascii=False))
    else:
        print_desktop(report)
    return EXIT_OK


def desktop_command(args, desk: Desktop) -> dict:
    base = {"ok": True, "engine": "mac-desktop", "device": desk.alias, "mode": desk.mode, "action": args.action,
            "error_code": "", "hint": "", "notes": []}
    if args.action == "sync":      # 不先跑 ioreg：只传一个小文件，Mac 连不上 put 自己会报
        return dict(base, policy=desk.sync_policy())
    if args.action == "helper-install-cmd":
        desk.dev.reach()
        pushed = push_helper(desk)
        desk.sync_policy()
        return dict(base, command=helper_command(), pushed=pushed,
                    notes=["这条命令要用户在 Mac 本机的「终端」里运行（不能经 ssh）：会编译助手、注册成登录后自动运行，并弹两次系统授权框。"])
    desk.require_desktop()
    if args.action == "state":
        desk.require_screen()
        return dict(base, **{k: v for k, v in desk.call({"action": "screen_state"}).items() if k != "ok"})
    if args.action == "screenshot":
        if bool(args.full) == bool(args.app):
            raise Problem("screenshot 要么 --app <bundle ID> 截这个 App 的窗口，要么 --full 截整块屏幕", EXIT_USAGE, "bad_args")
        if args.app:
            approval = desk.gate_read(args.app, args.approved)
        else:     # 整屏截图：屏幕上开着密码类 App 时助手会要批准，带来的题号先在这里核对过
            approval = check_approval(desk.paths, args.approved, SCREEN_WORDS_FOR_APPROVAL) if args.approved else None
        approved = approval.answer if approval else ""
        desk.require_screen()
        if approval:
            consume_approval(desk.paths, approval)
        request = {"action": "capture", "full": bool(args.full), "approval": approved}
        if args.app:
            request["bundle_id"] = args.app
        for key, value in (("window_id", args.window_id), ("display_id", args.display)):
            if value is not None:
                request[key] = value
        got = desk.call(request, HELPER_LONG_SECONDS)
        remote = str(got.get("path") or "")
        if not CAPTURE_PATH_RE.fullmatch(remote):     # 只取、只删助手截图目录里的文件
            raise Problem("助手给的截图路径不对，没取", EXIT_BROWSER, "helper_error")
        out = Path(args.out).resolve()
        desk.dev.fetch(remote, out)
        frame = shot_sidecar(out, desk.alias, got)
        return dict(base, screenshot=str(out), approved=approved, **{k: frame[k] for k in (
            "kind", "bundle_id", "window_id", "display_id", "origin", "size", "width_px", "height_px", "scale")},
            notes=["按坐标点时带 --shot 这张图、坐标给这张图里的像素；不要缩放或裁剪截图。"])
    if args.action == "tree":
        approval = desk.gate_read(args.app, args.approved)
        approved = approval.answer if approval else ""
        desk.require_screen()
        if approval:
            consume_approval(desk.paths, approval)
        request = {"action": "ax_tree", "bundle_id": args.app, "query": args.query, "max_nodes": args.max_nodes,
                   "max_depth": args.max_depth, "menus": args.menus, "approval": approved}
        if args.window_id is not None:
            request["window_id"] = args.window_id
        got = desk.call(request, HELPER_LONG_SECONDS)
        notes = [f"控件树没读完（{got.get('stopped')}），只列了前 {len(got.get('nodes') or ())} 个：用 --query 或 --window-id 缩小范围。"] \
            if got.get("truncated") else []
        return dict(base, app=args.app, approved=approved, nodes=got.get("nodes") or [], visited=got.get("visited"),
                    truncated=bool(got.get("truncated")), stopped=got.get("stopped") or "", notes=notes)
    text = ""
    if args.op in TEXT_OPS:
        if not args.text_stdin:
            raise Problem(f"{args.op} 要输入的文字只从标准输入读：加 --text-stdin，再把文字经管道或文件喂进来", EXIT_USAGE,
                          "bad_args")
        text = sys.stdin.read(TEXT_MAX + 2)
        text = text[:-1] if text.endswith("\n") else text
        if not text or len(text) > TEXT_MAX:
            raise Problem(f"要输入的文字是空的或超过 {TEXT_MAX} 字", EXIT_USAGE, "bad_args")
    req = ActRequest(op=args.op, app=args.app, element=args.element, role=args.role, x=args.x, y=args.y,
                     shot=args.shot, keys=args.keys, dx=args.dx, dy=args.dy, text=text)
    report = desktop_act(desk, req, args.approved, args.remember_app)
    report["payload_bytes"] = len(text.encode("utf-8"))
    return report


def print_desktop(report: dict) -> None:
    head = f"{report['device']} · {'桌面操控档' if report['mode'] == 'desktop' else '静默档'}"
    if report["action"] == "state":
        front = report.get("frontmost") or {}
        say(f"{head} · {SCREEN_WORDS.get(report.get('session'), report.get('session'))} · 最前面：{front.get('name') or '看不出'}")
        for display in report.get("displays") or ():
            say(f"屏幕 {display.get('id')}{'（主屏）' if display.get('main') else ''}：{display.get('pixel_width')}×"
                f"{display.get('pixel_height')} 像素，缩放 {display.get('scale')}")
        for window in report.get("windows") or ():
            say(f"窗口 {window['id']}\t{window['bundle_id'] or window['app']}\t{window['frame']}\t{window.get('title', '')}")
        if report.get("windows_omitted"):
            say(f"…还有 {report['windows_omitted']} 个窗口没列")
    elif report["action"] == "screenshot":
        say(f"{head} · 截图 {report['screenshot']}（{report['width_px']}×{report['height_px']} 像素，缩放 {report['scale']}）")
    elif report["action"] == "tree":
        for node in report["nodes"]:
            # 控件的名字按这个顺序取第一个有的：标题、说明、值、标识
            label = next((node[k] for k in ("title", "description", "value", "identifier") if node.get(k) not in (None, "")), "")
            say(f"{'  ' * int(node.get('depth') or 0)}{node.get('id')} {node.get('role')}"
                f"{'「' + str(label) + '」' if label != '' else ''} {node.get('frame') or ''} {' '.join(node.get('actions') or ())}")
    elif report["action"] == "act":
        say(f"{head} · {report['app']} 上 {report['op']} 做了（{'前台' if report['foreground'] else '后台'}）"
            + ("，以后这个 App 免确认" if report.get("remembered_app") else ""))
    elif report["action"] == "sync":
        say(f"{head} · 已把档位同步给助手")
    else:
        say(report["command"])
    for note in report.get("notes") or ():
        say(f"注意：{note}")


# ---------------------------------------------------------------- setup：开发机这一侧

SSH_MARK = "# covey mac-use：经反向隧道连 Mac（mac_use.py setup 写的）"   # 移除时只认带这行的那段
SSH_BLOCK = """
""" + SSH_MARK + """
Host {alias}
    HostName 127.0.0.1
    Port {port}
    User {user}
    IdentityFile {key}
    IdentitiesOnly yes
    ServerAliveInterval 30
"""


DEV_SSH_RE = re.compile(r"[A-Za-z0-9._-]+(?:@[A-Za-z0-9._-]+)?")
DEV_SSH_PLACEHOLDER = "你连开发机的ssh名"      # 不知道 Mac 上连开发机用哪个名字时，命令里留这个占位让用户换掉
CONNECT_TEMPLATE = Path(__file__).resolve().parents[3] / "helper" / "mac-connect.sh"


def connect_script_path(home: Path, alias: str) -> Path:
    """开发机上给 Mac 取的接入脚本：Mac 经 ssh cat 它再交给 bash，所以放在开发机家目录下一个短路径里。"""
    return home / ".config" / "covey" / f"mac-connect-{alias}.sh"


def write_connect_script(home: Path, alias: str, key: str, port: int) -> Path:
    """按随包模板填好开发机公钥和隧道端口，写成 0600 的接入脚本（不含任何私钥）。"""
    if not key:
        raise Problem("开发机的专用公钥还没生成", EXIT_SETUP, "no_public_key")
    text = CONNECT_TEMPLATE.read_text(encoding="utf-8")
    script = connect_script_path(home, alias)
    write_private(script, text.replace("__COVEY_PUBLIC_KEY__", key).replace("__COVEY_TUNNEL_PORT__", str(int(port))))
    return script


def connect_command(alias: str, dev_ssh: str) -> str:
    """Mac 终端里粘一次的命令：经用户平时连开发机的 ssh 取回接入脚本交给 bash。没填 ssh 名时留一个中文占位，脚本会再问。"""
    source = f"'cat ~/.config/covey/mac-connect-{alias}.sh'"
    if dev_ssh:
        return f"ssh {dev_ssh} {source} | bash -s -- {dev_ssh}"
    return f"ssh {DEV_SSH_PLACEHOLDER} {source} | bash"


def next_alias(paths: Paths) -> str:
    """新 Mac 的设备名：office-mac 没被占就用它，否则 mac-2、mac-3……"""
    taken = set(read_devices(paths)) | {p.alias for p in load_config(paths).devices}
    if DEFAULT_ALIAS not in taken:
        return DEFAULT_ALIAS
    number = 2
    while f"mac-{number}" in taken:
        number += 1
    return f"mac-{number}"


def next_port(paths: Paths) -> int:
    """新 Mac 的隧道端口：从 2222 往上找一个别的 Mac 没用、开发机本机也没在听的（最多找 100 个）。别的 Mac 用着的端口
    既看偏好里记的，也看它的 ssh 配置：早先接入的 Mac 偏好里没记端口，隧道一断就不在听，不能当成空闲的再分出去。"""
    cfg = load_config(paths)
    used = {p.port for p in cfg.devices} | {loopback_port(m) for m in mac_devices(paths, cfg)}
    for port in range(DEFAULT_PORT, DEFAULT_PORT + 100):
        if port not in used and not tunnel_open(port):
            return port
    raise Problem(f"{DEFAULT_PORT} 起的 100 个隧道端口都被占了", EXIT_SETUP, "no_free_port",
                  ["在 setup 里用 --port 指定一个空闲端口。"])


def has_host(config_text: str, alias: str) -> bool:
    for line in config_text.splitlines():
        match = re.match(r"^\s*Host\s+(.+)$", line)
        if match and alias in match.group(1).split():
            return True
    return False


def setup(paths: Paths, home: Path, alias: str, mac_user: str, port: int = 0, register: bool = False,
          dev_ssh: str = "") -> dict:
    """开发机这一侧：专用钥匙（已有就不动）、~/.ssh/config 里的 Host 别名（已有就不动）、可选登记设备、记下偏好；
    设备名和隧道端口不填就自动挑。最后写好接入脚本，给一条 Mac 终端里粘一次的命令（connect_command），用户不用手改
    任何 ssh 配置。"""
    alias = alias or next_alias(paths)
    port = port or next_port(paths)
    if dev_ssh and not DEV_SSH_RE.fullmatch(dev_ssh):
        raise Problem("连开发机的 ssh 名只能有字母、数字、点、下划线、短横线和一个 @", EXIT_USAGE, "bad_args")
    if not ALIAS_RE.fullmatch(alias or ""):
        raise Problem("设备名要小写字母开头，只含小写字母、数字和短横线（最多 24 个字）", EXIT_USAGE, "bad_args")
    if not MAC_USER_RE.fullmatch(mac_user or ""):
        raise Problem("Mac 用户名不对（在 Mac 终端运行 whoami 看）", EXIT_USAGE, "bad_args")
    if not 1024 <= int(port) <= 65535:
        raise Problem("隧道端口要在 1024 到 65535 之间", EXIT_USAGE, "bad_args")
    done = [ensure_key(home), ensure_host(home, alias, int(port), mac_user)]
    save_device_prefs(paths, alias, mac_user=mac_user, port=int(port), dev_ssh=dev_ssh)
    if register:
        done.append(register_device(paths, alias))
    pub = public_key(home)
    write_connect_script(home, alias, pub, int(port))
    return {"ok": True, "device": alias, "port": int(port), "done": done, "public_key": pub,
            "mac_command": connect_command(alias, dev_ssh), "mac_steps": mac_steps(int(port), pub)}


def ensure_key(home: Path) -> str:
    """开发机上的专用钥匙：已有就不动，没有就生成（私钥只在开发机，不读出来）。"""
    ssh_dir = home / ".ssh"
    ssh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = ssh_dir / KEY_NAME
    if key.is_file():
        return f"专用钥匙 ~/.ssh/{KEY_NAME} 已有，没动"
    made = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "covey-mac-use", "-f", str(key)],
                          capture_output=True, text=True, timeout=60)
    if made.returncode != 0:
        raise Problem(f"生成钥匙失败：{(made.stderr or '').strip()[-200:]}", EXIT_SETUP, "keygen_failed")
    return f"生成专用钥匙 ~/.ssh/{KEY_NAME}（私钥只在这台开发机）"


def ensure_host(home: Path, alias: str, port: int, mac_user: str) -> str:
    """~/.ssh/config 里经反向隧道连这台 Mac 的 Host 别名：已有就不动，没有就在末尾加一段（改之前留一份备份）。"""
    config = home / ".ssh" / "config"
    text = config.read_text(encoding="utf-8") if config.is_file() else ""
    if has_host(text, alias):
        return f"~/.ssh/config 里已有 Host {alias}，没动"
    if text:
        shutil.copy2(str(config), str(config) + ".bak-covey-mac-use")
    block = SSH_BLOCK.format(alias=alias, port=port, user=mac_user, key=home / ".ssh" / KEY_NAME)
    write_private(config, text.rstrip("\n") + ("\n" if text else "") + block)
    return f"~/.ssh/config 加了 Host {alias}（127.0.0.1:{port}，用户 {mac_user}）"


def reconnect(paths: Paths, home: Path, alias: str) -> dict:
    """经反向隧道接的 Mac 断了以后重新接上：沿用原来的设备名和隧道端口，重写接入脚本，给一条 Mac 终端里粘一次的命令
    （和添加时同一个脚本：装登录后自启、断了自动重连的隧道）。用户名和端口先按 ssh 配置（早先接入、偏好里没记的 Mac
    也认得），ssh 配置里那段被删了的再按在这里添加时记下的偏好补回来；都不是经反向隧道接的就说没有重连命令。"""
    cfg = load_config(paths)
    mac = pick_device(paths, cfg, alias)
    prefs = cfg.prefs(mac.alias)
    conf = ssh_settings(mac)
    lost_host = False
    if conf.get("hostname") in LOOPBACK_HOSTS and conf.get("port", "").isdigit():
        user, port = prefs.mac_user or conf.get("user", ""), int(conf["port"])
    elif prefs.mac_user and conf.get("hostname") == mac.ssh_host == mac.alias and not mac.ssh_options:
        user, port, lost_host = prefs.mac_user, prefs.port, True
    else:
        raise Problem(f"{mac.title} 不是经反向隧道接的，没有重连命令", EXIT_SETUP, "not_a_tunnel", reach_fix(mac))
    if not MAC_USER_RE.fullmatch(user) or not 1024 <= port <= 65535:
        raise Problem(f"{mac.title} 的 ssh 配置里用户名或隧道端口不对（{user}，{port}）", EXIT_SETUP, "bad_tunnel",
                      [f"在 ~/.ssh/config 的 Host {mac.ssh_host} 里改好 User 和 Port，或在设置页移除后重新添加。"])
    done = [ensure_key(home)] + ([ensure_host(home, mac.alias, port, user)] if lost_host else [])
    save_device_prefs(paths, mac.alias, mac_user=user, port=port)
    write_connect_script(home, mac.alias, public_key(home), port)
    return {"ok": True, "device": mac.alias, "port": port, "done": done,
            "mac_command": connect_command(mac.alias, prefs.dev_ssh)}


def drop_host_block(text: str, alias: str) -> str | None:
    """去掉 setup 写的那段 Host <别名>（只认紧跟在本插件标记行后面的），别的原样留着；没有这段返回 None。"""
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines[:-1]):
        if line.strip() != SSH_MARK or lines[index + 1].split() != ["Host", alias]:
            continue
        end = index + 2
        while end < len(lines) and lines[end].startswith((" ", "\t")):
            end += 1
        start = index - 1 if index and not lines[index - 1].strip() else index     # setup 在这段前面空了一行
        return "".join(lines[:start] + lines[end:])
    return None


def remove_device(paths: Paths, home: Path, alias: str) -> list:
    """移除一台 Mac，好删了重新添加：devices.json 里的登记（改前留一份备份）、本插件的偏好和默认设备、给它生成的接入
    脚本、setup 写的那段 ssh 别名。别处写的 ssh 配置、开发机的专用钥匙和 Mac 上的文件都不动。返回做了哪些事。"""
    if not ALIAS_RE.fullmatch(alias):
        raise Problem(f"设备名 {alias!r} 不对", EXIT_USAGE, "bad_args")
    done = [unregister_device(paths, alias)]
    update_config(paths, lambda cfg: dataclasses.replace(
        cfg, devices=tuple(p for p in cfg.devices if p.alias != alias),
        default_browser_device="" if cfg.default_browser_device == alias else cfg.default_browser_device,
        default_desktop_device="" if cfg.default_desktop_device == alias else cfg.default_desktop_device))
    done.append("清掉了 Mac Use 里这台的偏好")
    script = connect_script_path(home, alias)
    if script.is_file():
        script.unlink()
        done.append(f"删了接入脚本 ~/.config/covey/{script.name}")
    config = home / ".ssh" / "config"
    text = config.read_text(encoding="utf-8") if config.is_file() else ""
    kept = drop_host_block(text, alias)
    if kept is not None:
        shutil.copy2(str(config), str(config) + ".bak-covey-mac-use")
        write_private(config, kept)
        done.append(f"~/.ssh/config 去掉了 Mac Use 写的 Host {alias}")
    elif has_host(text, alias):
        done.append(f"~/.ssh/config 里的 Host {alias} 不是 Mac Use 写的，没动")
    return done


def _lock_root(paths: Paths) -> str | None:
    """服务加锁的目录（COVEY_LOCK_ROOT）：本进程有就用；没有就看服务清单里记的，几份说法不一就不写，免得各锁各的。"""
    own = os.environ.get("COVEY_LOCK_ROOT", "").strip()
    if own:
        return own
    service_root = os.environ.get("COVEY_SERVICE_ROOT", "").strip()
    services = (Path(service_root) if service_root else paths.data_home / "bridge-services") / "services"
    kept = []
    for path in sorted(services.glob("*.json")):
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        env = manifest.get("environment") if isinstance(manifest, dict) else None
        env = env if isinstance(env, dict) else {}
        # 清单里这个设置可能还是改名前的写法（前缀不同），按 _LOCK_ROOT 结尾认
        kept.append(next((str(value) for key, value in sorted(env.items()) if key.endswith("_LOCK_ROOT") and value), None))
    values = {value for value in kept if value}
    if len(values) > 1 or (values and None in kept):
        raise Problem(f"{services} 里几份服务清单的锁目录不一致，没敢写 devices.json", EXIT_SETUP, "lock_root_conflict",
                      ["在网页设置 › 工作空间 › 常用设备 里手动添加这台 Mac。"])
    return values.pop() if values else None


def _private_dir_fd(root: Path) -> int:
    """逐级打开锁目录（不跟软链接），最后一级不在就建成 0700；祖先目录别人可写又没有粘滞位就拒绝。"""
    if not root.is_absolute() or ".." in root.parts or len(root.parts) < 2:
        raise Problem("锁目录必须是绝对路径", EXIT_SETUP, "lock_root_conflict")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(root.anchor, flags)
    try:
        for index, part in enumerate(root.parts[1:], 1):
            parent = os.fstat(fd)
            if parent.st_uid not in (0, os.geteuid()) or (parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX):
                raise Problem(f"锁目录 {root} 的上级目录别人能改", EXIT_SETUP, "lock_root_conflict")
            if index == len(root.parts) - 1:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextlib.contextmanager
def devices_lock(paths: Paths):
    """和核心改 devices.json 时拿同一把锁：有锁目录时是锁目录里按路径哈希命名的文件，否则是旁边的 devices.json.lock。"""
    target = paths.devices_file.with_name(paths.devices_file.name + ".lock")
    root = _lock_root(paths)
    if root is None:
        fd = os.open(str(target), os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_CREAT, 0o600)
    else:
        root_fd = _private_dir_fd(Path(root))
        try:
            name = hashlib.sha256(os.fsencode(target.resolve())).hexdigest() + ".lock"
            fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_CREAT, 0o600, dir_fd=root_fd)
        finally:
            os.close(root_fd)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def register_device(paths: Paths, alias: str) -> str:
    """把这台 Mac 登记成可写设备（ssh 走同名别名）；已登记就不动。"""
    path = paths.devices_file
    path.parent.mkdir(parents=True, exist_ok=True)
    with devices_lock(paths):
        try:
            before = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            before = {"schema": 1, "devices": {}}
        except (OSError, ValueError) as exc:
            raise Problem(f"devices.json 读不了，没敢改：{exc}", EXIT_SETUP, "bad_devices") from exc
        if not isinstance(before, dict) or before.get("schema", 1) != 1 or not isinstance(before.get("devices", {}), dict):
            raise Problem("devices.json 的格式不认识，没敢改", EXIT_SETUP, "bad_devices",
                          ["在网页设置 › 工作空间 › 常用设备 里手动添加这台 Mac。"])
        if alias in before.get("devices", {}):
            return f"devices.json 里已有 {alias}，没动"
        after = dict(before, schema=1, devices=dict(before.get("devices", {})))
        title = "办公 Mac" if alias == DEFAULT_ALIAS else f"Mac {alias.rsplit('-', 1)[-1]}" if alias.startswith("mac-") else alias
        after["devices"][alias] = {"title": title, "ssh": {"host": alias},
                                   "access": "write", "note": "Mac Use：静默打开要本机证书的网页"}
        write_private(path, json.dumps(after, ensure_ascii=False, indent=2) + "\n")
    return f"devices.json 登记了 {alias}（可写）"


def unregister_device(paths: Paths, alias: str) -> str:
    """把这台从 devices.json 去掉（和登记拿同一把锁）；改之前把原文件留成 devices.json.bak-covey-mac-use。"""
    path = paths.devices_file
    with devices_lock(paths):
        try:
            raw = path.read_text(encoding="utf-8")
            before = json.loads(raw)
        except FileNotFoundError:
            return f"devices.json 里没有 {alias}"
        except (OSError, ValueError) as exc:
            raise Problem(f"devices.json 读不了，没敢改：{exc}", EXIT_SETUP, "bad_devices") from exc
        rows = before.get("devices") if isinstance(before, dict) else None
        if not isinstance(rows, dict) or alias not in rows:
            return f"devices.json 里没有 {alias}，没动"
        write_private(path.with_name(path.name + ".bak-covey-mac-use"), raw)
        after = dict(before, devices={name: row for name, row in rows.items() if name != alias})
        write_private(path, json.dumps(after, ensure_ascii=False, indent=2) + "\n")
    return f"devices.json 里去掉了 {alias}（原文件留在 devices.json.bak-covey-mac-use）"


# ---------------------------------------------------------------- 命令行

class Parser(argparse.ArgumentParser):
    """用法错退出码 1：2 在契约里是“被拦截”，不能和 argparse 默认的 2 撞。"""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: 用法错：{message}\n")


def build_parser() -> argparse.ArgumentParser:
    top = Parser(prog="mac_use.py", description="Mac Use：借已登记的 Mac 静默打开要本机证书的网页")
    subs = top.add_subparsers(dest="cmd", required=True, parser_class=Parser)

    browser = subs.add_parser("browser", help="静默档网页通道")
    bsubs = browser.add_subparsers(dest="action", required=True, parser_class=Parser)

    def common(p):
        p.add_argument("--device", default="", help="用哪台 Mac（默认设置页里选的）")
        p.add_argument("--from-plugin", default="", help="转交方插件 id（写进结果，方便排查）")
        p.add_argument("--json", action="store_true", help="打印一个 JSON 对象")
        return p

    doc = common(bsubs.add_parser("doctor", help="逐项自检这台 Mac 的静默网页通道"))
    doc.add_argument("--no-screenshot", action="store_true", help="不试截图权限")
    common(bsubs.add_parser("windows", help="列出 Mac 上浏览器的窗口"))
    for name, text in (("read", "后台开临时标签页读正文"), ("shot", "截这个网页所在窗口"), ("eval", "在临时标签页里跑一段 JS")):
        p = common(bsubs.add_parser(name, help=text))
        p.add_argument("url")
        p.add_argument("--wait-text", default="", help="等页面出现这段文字再读")
        p.add_argument("--timeout", type=float, default=30.0, help="等页面加载的上限（秒）")
        p.add_argument("--max-chars", type=int, default=30000, help="最多读多少字正文")
        p.add_argument("--out", default="", help="shot：截图存到哪")
        p.add_argument("--screenshot", default="", help="read / eval 顺手截图存到哪")
        p.add_argument("--js", default="", help="eval：在页面里跑的 JS")
        p.add_argument("--keep-tab", action="store_true", help="用完不关临时标签页")
        p.add_argument("--visible", action="store_true", help="切到前面读（默认后台读）")
        p.add_argument("--window-id", type=int, default=None, help="指定浏览器窗口 id（browser windows 看）")

    desk = subs.add_parser("desktop", help="桌面操控档：经 Mac 上的桌面助手看屏幕、读控件、操作 App")
    dsubs = desk.add_subparsers(dest="action", required=True, parser_class=Parser)

    def dcommon(p):
        p.add_argument("--device", default="", help="用哪台 Mac（默认设置页里选的桌面操控设备）")
        p.add_argument("--json", action="store_true", help="打印一个 JSON 对象")
        return p

    dcommon(dsubs.add_parser("doctor", help="逐项自检桌面操控档：助手、两项系统权限、档位"))
    dcommon(dsubs.add_parser("state", help="屏幕、最前面的 App 和屏幕上的窗口"))
    shot = dcommon(dsubs.add_parser("screenshot", help="原分辨率截某个 App 的窗口或整块屏幕"))
    shot.add_argument("--app", default="", help="截这个 App（bundle ID）最前面的窗口")
    shot.add_argument("--window-id", type=int, default=None, help="截这个窗口（desktop state 看 id）")
    shot.add_argument("--full", action="store_true", help="截整块屏幕")
    shot.add_argument("--display", type=int, default=None, help="--full 时截哪块屏幕（默认主屏）")
    shot.add_argument("--out", required=True, help="截图存到哪（JPEG，旁边另存一份同名 .json 记坐标换算）")
    shot.add_argument("--approved", default="", help="用户批准的问题卡题目 id（密码类 App 要）")
    tree = dcommon(dsubs.add_parser("tree", help="读某个 App 的控件树（有预算，超了明确说没读完）"))
    tree.add_argument("--app", required=True, help="App 的 bundle ID")
    tree.add_argument("--window-id", type=int, default=None, help="只读这个窗口")
    tree.add_argument("--query", default="", help="只列标题、说明、值或标识里含这段字的控件")
    tree.add_argument("--max-nodes", type=int, default=400, help="最多列多少个控件")
    tree.add_argument("--max-depth", type=int, default=30, help="最深读几层")
    tree.add_argument("--menus", action="store_true", help="连菜单栏一起读")
    tree.add_argument("--approved", default="", help="用户批准的问题卡题目 id（密码类 App 要）")
    act = dcommon(dsubs.add_parser("act", help="操作一个 App：后台控件动作优先，不行再前台点按"))
    act.add_argument("op", choices=sorted({*AX_OPS, *GUI_OPS}), help="press/confirm/show-menu/raise/focus/set-value 后台；"
                     "click/double-click/right-click/scroll/type/key 前台")
    act.add_argument("--app", required=True, help="目标 App 的 bundle ID（必须写明）")
    act.add_argument("--element", default="", help="后台动作的控件编号（desktop tree 看）")
    act.add_argument("--role", default="", help="控件应该是什么角色（如 AXButton），对不上就不动")
    act.add_argument("--x", type=float, default=None, help="屏幕上的点；带 --shot 时是那张截图里的像素")
    act.add_argument("--y", type=float, default=None, help="同上")
    act.add_argument("--shot", default="", help="坐标是这张截图（desktop screenshot 截的）里的像素")
    act.add_argument("--keys", default="", help="key：按键组合，如 cmd+s、return")
    act.add_argument("--dx", type=int, default=0, help="scroll：横向滚几行")
    act.add_argument("--dy", type=int, default=-3, help="scroll：纵向滚几行（负数往下）")
    act.add_argument("--text-stdin", action="store_true", help="type / set-value：要输入的文字从标准输入读（不经命令行）")
    act.add_argument("--approved", default="", help="用户批准的问题卡题目 id")
    act.add_argument("--remember-app", action="store_true", help="用户选了「允许此 App」时记住，以后这个 App 免确认")
    dcommon(dsubs.add_parser("sync", help="把设置页里的档位同步给 Mac 上的助手"))
    inst = dcommon(dsubs.add_parser("helper-install-cmd", help="把助手源码推到 Mac，给出在 Mac 终端里运行的安装命令"))
    inst.add_argument("--no-push", action="store_true", help="只打印命令，不推源码")

    st = subs.add_parser("setup", help="开发机这一侧接入一台 Mac")
    st.add_argument("--device", default="", help=f"设备名，也是 ssh 别名（不填自动挑：{DEFAULT_ALIAS}、mac-2……）")
    st.add_argument("--mac-user", required=True, help="Mac 的登录用户名（Mac 终端运行 whoami 看）")
    st.add_argument("--port", type=int, default=0, help=f"开发机上反向隧道的端口（不填从 {DEFAULT_PORT} 起自动挑空闲的）")
    st.add_argument("--register", action="store_true", help="同时把这台 Mac 登记成可写的 Covey 设备")
    st.add_argument("--dev-ssh", default="", help="Mac 上平时连这台开发机用的 ssh 名（可不填，Mac 上运行时再问）")
    st.add_argument("--json", action="store_true", help="打印一个 JSON 对象")

    rc = subs.add_parser("reconnect", help="经反向隧道接的 Mac 断了：沿用设备名和端口，再给一条 Mac 上粘一次的命令")
    rc.add_argument("--device", default="", help="哪台 Mac（默认设置页里选的）")
    rc.add_argument("--json", action="store_true", help="打印一个 JSON 对象")

    dv = subs.add_parser("devices", help="列出找到的 Mac 设备和各自的偏好")
    dv.add_argument("--json", action="store_true", help="打印一个 JSON 对象")
    return top


def devices_report(paths: Paths, home: Path) -> dict:
    cfg = load_config(paths)
    macs = mac_devices(paths, cfg)
    rows = [dict(cfg.prefs(m.alias).to_json(), alias=m.alias, title=m.title, writable=m.writable, os=m.os_name,
                 effective_mode=effective_mode(cfg.prefs(m.alias))) for m in macs]
    return {"ok": True, "default_browser_device": default_alias(cfg, macs),
            "default_desktop_device": default_desktop_alias(cfg, macs), "devices": rows, "public_key": public_key(home)}


def print_doctor(report: dict, mode: str = "静默档") -> None:
    marks = {True: "✅", False: "❌", None: "⏸"}
    ready = "能用，可以 read / shot / eval 了" if mode == "静默档" else "能用，可以看屏幕、读控件、操作了"
    say(f"Mac Use 自检（{report['device'] or '未选设备'}，{mode}）：{ready if report['ok'] else '还没就绪'}")
    for check in report["checks"]:
        say(f"{marks[check['ok']]} {check['title']}：{check['detail']}")
    failed = [c for c in report["checks"] if c["ok"] is False]
    if failed:
        say("")
        say("下一步：")
        for number, check in enumerate(failed, 1):
            say(f"{number}. {check['title']}")
            for line in check["fix"]:
                say(f"   {line}")


def print_browse(report: dict, max_chars: int) -> None:
    say(f"页面：{report['title'] or '（无标题）'}（{STATUS_WORDS[report['status']]}）")
    say(f"地址：{report['final_url'] or report['url']} · {report['device']} 浏览器窗口 {report['window']} · "
        f"临时标签页{'已关' if report['closed'] else '没关'}")
    if report.get("screenshot"):
        say(f"截图：{report['screenshot']}")
    if report.get("eval") is not None:
        say("JS 结果：" + (report["eval"] if isinstance(report["eval"], str)
                          else json.dumps(report["eval"], ensure_ascii=False)))
    for note in report["notes"]:
        say(f"注意：{note}")
    body = report["text"]
    if body:
        more = f"，这里只印前 {max_chars} 字" if len(body) > max_chars else ""
        say(f"正文（{len(body)} 字{more}）：")
        say(body[:max_chars] + ("…" if len(body) > max_chars else ""))


def run_browser(args, paths: Paths) -> int:
    if args.from_plugin and not PLUGIN_REF_RE.fullmatch(args.from_plugin):
        raise Problem("--from-plugin 要写插件 id", EXIT_USAGE, "bad_args")
    if args.action in ("read", "shot", "eval"):
        check_url(args.url)       # 地址不对的请求不碰 Mac
        if args.action == "shot" and not args.out:
            raise Problem("shot 要给 --out <截图路径>", EXIT_USAGE, "bad_args")
        if args.action == "eval" and not args.js:
            raise Problem("eval 要给 --js '<页面里跑的 JS>'", EXIT_USAGE, "bad_args")
    cfg = load_config(paths)
    if args.action == "doctor":
        report = doctor(paths, cfg, args.device, screenshots=not args.no_screenshot)
        if args.json:
            say(json.dumps(report, ensure_ascii=False))
        else:
            print_doctor(report)
        return EXIT_OK if report["ok"] else EXIT_SETUP
    mac = pick_device(paths, cfg, args.device)
    try:
        return use_device(args, paths, Device(paths, mac, cfg.prefs(mac.alias)))
    except Problem as exc:
        exc.device = mac.alias
        raise


def use_device(args, paths: Paths, dev: Device) -> int:
    """选定的那台 Mac 上的 windows / read / shot / eval。"""
    mac = dev.mac_device
    if not mac.writable:
        raise Problem(f"{mac.alias} 是只读设备", EXIT_SETUP, "device_read_only", register_fix(mac))
    if args.action == "windows":
        dev.reach()
        listed = dev.mac("windows", 60, hint=dev.prefs.window_hint)
        if not listed.get("ok"):
            raise browser_problem(listed, mac.alias)
        if args.json:
            say(json.dumps(dict(listed, device=mac.alias), ensure_ascii=False))
        else:
            for w in listed.get("windows") or ():
                say(f"{w.get('id')}\t{'无痕' if w.get('mode') == 'incognito' else '普通'}\t{w.get('tabs')} 个标签\t{w.get('title')}")
        return EXIT_OK
    shot_out = args.out if args.action == "shot" else args.screenshot
    req = BrowseRequest(url=args.url, wait_text=args.wait_text, timeout=max(1.0, args.timeout),
                        max_chars=max(1, args.max_chars), shot_out=str(Path(shot_out).resolve()) if shot_out else "",
                        eval_js=args.js if args.action == "eval" else "", keep_tab=args.keep_tab, visible=args.visible,
                        window_id=args.window_id)
    report = browse(paths, dev, req)
    if args.from_plugin:
        report["from_plugin"] = args.from_plugin
        report["notes"].insert(0, f"由 {args.from_plugin} 转交给 Mac Use（{mac.alias}）")
    if args.json:
        say(json.dumps(report, ensure_ascii=False))
    else:
        print_browse(report, req.max_chars)
    return STATUS_EXIT[report["status"]]


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else EXIT_USAGE
        if code == EXIT_USAGE and "--json" in argv:   # 转交方按 --json 解析，用法错也给它一个 JSON 错误体
            say(json.dumps({"ok": False, "engine": "mac", "device": "", "mode": "silent", "status": "error", "title": "",
                            "url": "", "final_url": "", "text": "", "screenshot": "", "notes": [],
                            "error_code": "bad_args", "hint": "命令行写错了，用法见标准错误"}, ensure_ascii=False))
        return code
    home = Path.home()
    try:
        paths = find_paths()
        if args.cmd == "browser":
            return run_browser(args, paths)
        if args.cmd == "desktop":
            return run_desktop(args, paths)
        if args.cmd in ("setup", "reconnect"):
            if args.cmd == "setup":
                done = setup(paths, home, args.device, args.mac_user, args.port, register=args.register,
                             dev_ssh=args.dev_ssh)
            else:
                done = reconnect(paths, home, args.device)
            if args.json:
                say(json.dumps(done, ensure_ascii=False))
            else:
                for line in done["done"]:
                    say(f"· {line}")
                say("在 Mac 的「终端」里粘贴运行这一条（加开发机公钥、挂反向隧道，远程登录没开会打开它的设置页）：")
                say(done["mac_command"])
            return EXIT_OK
        report = devices_report(paths, home)
        if args.json:
            say(json.dumps(report, ensure_ascii=False))
        else:
            for row in report["devices"]:
                mark = "（默认）" if row["alias"] == report["default_browser_device"] else ""
                mode = "桌面操控档" if row["effective_mode"] == "desktop" else "静默档"
                say(f"{row['alias']}{mark}\t{row['title']}\t{'可写' if row['writable'] else '只读'}\t"
                    f"{mode}\t浏览器 {row['app']}")
            if not report["devices"]:
                say("还没有接入 Mac。" + setup_fix()[0])
        return EXIT_OK
    except Problem as exc:
        if getattr(args, "json", False) and args.cmd == "desktop":
            say(json.dumps({"ok": False, "engine": "mac-desktop", "device": exc.device or args.device, "mode": "",
                            "action": args.action, "error_code": exc.error_code, "hint": next(iter(exc.fix), str(exc)),
                            "message": str(exc), "fix": exc.fix, "notes": []}, ensure_ascii=False))
        elif getattr(args, "json", False):   # 和成功时同一组字段，转交方不用分两种解析
            say(json.dumps({"ok": False, "engine": "mac", "device": exc.device or getattr(args, "device", ""),
                            "mode": "silent",
                            "status": "error", "title": "", "url": getattr(args, "url", ""), "final_url": "",
                            "text": "", "screenshot": "", "notes": [], "error_code": exc.error_code,
                            "hint": next(iter(exc.fix), str(exc)), "message": str(exc), "fix": exc.fix,
                            "from_plugin": getattr(args, "from_plugin", "")}, ensure_ascii=False))
        say(f"没做成：{exc}", err=True)
        for line in exc.fix:
            say(f"  {line}", err=True)
        return exc.code


if __name__ == "__main__":
    raise SystemExit(main())
