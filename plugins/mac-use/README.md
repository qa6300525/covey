# mac-use（Mac Use）

借你在 Covey 登记的 Mac 打开要本机或企业设备证书的网页，或者操作 Mac 上的桌面软件。标准 Covey v1 插件：随包技能 `skills/covey-mac-use` 给话题里的 Agent 用；按需运行时 `run.py`（`on_call`，闲置 600 秒由宿主回收）提供设置页「我的 Mac」；`helper/` 是放到 Mac 上的桌面助手源码和两个脚本。Python 部分只用标准库，不导入 `covey.*`。

每台 Mac 有两档，按设备分开设：

- **仅网页（静默档，默认）**：经 `covey device run` 在 Mac 上跑系统自带的 `osascript`，在你开着的 Chrome / Edge / Brave 里后台开临时标签页读正文、截图、跑 JS，用完按标签 id 关掉；不把浏览器提到前台，不跨机拷贝证书或 Cookie。Mac 上不用装任何东西，也不要辅助功能或完全磁盘访问。
- **桌面操控**：在设置页开启后，经 Mac 上的桌面助手 `CoveyMacHelper.app` 看屏幕、读控件树、点按和输入。

在线和锁屏只用只读的 `ioreg -n Root -d1` 看（限时 8 秒）；不在 ssh 会话里问 System Events，非图形会话里问它会一直卡到超时。

## 接入一台 Mac：一条命令

设置页底部「添加 Mac」只填 Mac 用户名和（可选）Mac 上平时连开发机的 ssh 名。开发机这一侧（`mac_use.py setup --register`）自动挑设备名（`office-mac`、`mac-2`……）和空闲的隧道端口（2222 起），生成专用钥匙 `~/.ssh/covey_office_mac`（已有就沿用）、写 ssh 别名、登记成可写设备，再按 `helper/mac-connect.sh` 模板写好接入脚本 `~/.config/covey/mac-connect-<设备名>.sh`（0600，只含公钥和端口）。页面给一条命令：

```bash
ssh <你连开发机的 ssh 名> 'cat ~/.config/covey/mac-connect-office-mac.sh' | bash -s -- <同一个 ssh 名>
```

在 Mac 的终端里粘贴运行：把开发机公钥加进 `~/.ssh/authorized_keys`；远程登录没开就打开它的设置页；能免密连开发机时装一个登录后自启、断了自动重连的反向隧道 LaunchAgent（`com.covey.mac-tunnel`），否则在这个终端里连一次挂到后台；看一眼浏览器的「允许 Apple 事件中的 JavaScript」开没开。不用 sudo，不改 Mac 的 ssh 配置，重跑是安全的。回设置页点「我已执行，检查连接」，连通后命令自动收起。

### 断了重连、移除

经反向隧道接的 Mac 离线时（自检报 `tunnel_down`，或是在这里添加的），行里有「重连命令」：`mac_use.py reconnect --device <设备名>` 沿用原来的设备名和隧道端口，用户名和端口先看 `ssh -G` 解出来的 ssh 配置（早先接入、偏好里没记用户名的 Mac 也认得），ssh 配置里那段被删了的再按偏好补回来；重写接入脚本，给同一条 Mac 终端命令。这次能免密连开发机的 Mac 会装上登录后自启、断了自动重连的隧道，以前手动 `ssh -fN` 挂的隧道睡眠或换网络后就断的问题不再有。经跳板直连、不走反向隧道的 Mac 没有重连命令。

每行最后有「移除」（原地确认一次）：去掉 `devices.json` 里的登记（改前留一份 `devices.json.bak-covey-mac-use`）、本插件的偏好和默认设备、接入脚本，以及 `setup` 写的那段 ssh 别名（只认带本插件标记行的那段，别的工具写的不动）。开发机的专用钥匙和 Mac 上的文件都不动。删空了页面回到添加表单，重新添加会沿用原来的设备名。

## 桌面操控档和桌面助手

经 ssh 跑的命令归在 sshd 名下，拿不到辅助功能和屏幕录制权限，所以桌面权限只给一个极薄的原生助手：

```
开发机 mac_use.py desktop …（第一层护栏）
  └─ covey device run（ssh 只传话）→ Mac 上 CoveyMacHelper call
        └─ ~/.covey/mac-helper.sock（0600，只认同一个用户）
              └─ CoveyMacHelper serve：LaunchAgent，ProcessType=Interactive，LimitLoadToSessionType=Aqua（第二层护栏）
                    permissions / screen_state / capture / ax_tree / ax_act / gui_act
```

- 开启桌面操控时，开发机经已有的 ssh 把 `helper/install.sh` 推成 `~/.covey/install-mac-helper.sh`、源码推到 `~/.covey/mac-helper/src/`，页面只给一条 `bash ~/.covey/install-mac-helper.sh`。用户在 **Mac 本机终端**运行：先用不弹窗的 `xcode-select -p` 确认有命令行工具，几秒钟本地编译、本机签名，注册 LaunchAgent，再以助手自己的身份弹一次系统授权并打开「辅助功能」「屏幕录制」两个开关页。经 ssh 运行会直接拒绝（经 ssh 注册的 LaunchAgent 不在图形会话里，也拿不到授权）。源码没变就不重编，系统给的权限不会掉。助手自己的版本（`mac_use.py` 的 `HELPER_VERSION`）只在 `helper/` 源码变了时才升，插件出小版本时 Mac 上装好的助手不会被当成旧版。`--uninstall` 停掉并删除。
- 截屏用 ScreenCaptureKit，窗口优先、原分辨率、JPEG 85，旁边存一份 `.json` 记窗口号、左上角坐标和缩放；控件树按节点数、深度、字数和时间预算读，超了明确说停在哪，窗口按屏幕窗口号编号（`w<窗口号>/…`，切换窗口顺序不会认错）；操作先走辅助功能的后台动作（`AXPress`、`AXSetValue` 等，不抢焦点，要带控件角色核对），不行再走前台的 CGEvent。操作期间 `caffeinate -dimsu -t 600 -w <助手 pid>`，助手退出或 10 分钟没操作自己结束；办公主力机只用 `-ims`，不压显示器休眠和自动锁屏。请求带截止时刻，助手排队等过了就不做，避免开发机重试变成重复点击。助手要 macOS 14 或更新。

### 四道护栏（开发机和助手各查一遍）

1. **静默档硬拦**：仅网页的 Mac 上，`desktop state|screenshot|tree|act` 一律退出码 2（`silent_mode`），不连 Mac。档位只有用户在设置页能切，命令行没有切档位的命令；助手自己读 `~/.covey/mac-helper/policy.json`（用户切档位时由开发机写入，同一台 Mac 的同步排队、写之前重读配置），没有、不是自己的、别人能写都当静默档。期限是相对秒数，助手按这台 Mac 上文件的修改时间自己算到期：办公主力机最多 30 分钟，闲置 Mac 一次 12 小时、开发机用的时候自动续，所以切回仅网页时 Mac 正好离线，助手那边最多留 12 小时（设置页记下没同步的，Mac 连上就在后台补）。
2. **高危 App 永不免审**：终端类（含脚本编辑器、自动操作、快捷指令、带终端面板的编辑器）、系统设置和系统授权框、钥匙串和密码管理器按真实 bundle ID 和进程名认（两边是同一张表，有测试核对）。对它们的每个写操作都要用户批准，绝不记住；读密码类 App 的控件或截它的窗口也要批准，屏幕上开着密码类窗口（任何一层）时整屏截图要批准；屏幕窗口列表里不给密码类窗口的标题。
3. **办公主力机和锁屏**：标成办公主力机的 Mac 开桌面操控要在设置页确认一次，只给 30 分钟（手改到更长也不算数），到点两边各自回落；期间每个写操作都要批准。动手之前先用 `ioreg` 看锁屏，锁屏或屏幕前没人登录就中止（退出码 4）；助手用 CGSession 再看一遍，打字时每段之前都核对焦点和锁屏。
4. **输入、坐标和日志**：要输入的文字只从标准输入读（`--text-stdin`），写成 0600 的请求文件（带随机 nonce）经 `covey device put` 传到 Mac（不进命令行、`ps` 和设备审计），助手读完立刻删，没人取的 60 秒后助手自己删、出错时开发机也会删；按截图像素点时按原分辨率换算，截图被缩放过、缩放和屏幕对不上、截图的窗口挪过、点不在目标 App 的窗口里或实际接收点击的不是它，都拒绝；两边的审计（插件数据目录 `desktop-audit.jsonl`、Mac 上 `~/.covey/mac-helper/audit.jsonl`）只记时间、设备、档位、动作、目标 bundle ID、输入字节数、结果和批准的题号。

**批准**：`--approved <题目 id>` 要指向本话题问题卡里用户本人答的一道题（不是管家、负责人或群里别人），2 小时内；题面里要写着这次操作的 bundle ID（整屏截图写「整屏」）；回答整句是固定的同意选项（「允许」「仅这次允许」「允许此 App…」），自己写的话一律不算；每个批准只放行一次操作。用户选了「允许此 App」时 `--remember-app` 才会记住这个普通 App，设置页能撤销。

**边界**：两层护栏防的是开发机脚本出错、Agent 绕过 `mac_use.py` 直接调 socket 这类误操作；话题里的 Agent 对可写设备本来就能 `covey device run` 任意命令，也能改 Mac 上的档位文件或推过去的助手源码，这一层防不住有意为之。真正收住的是系统权限只给助手，Agent 自己在 ssh 里跑的命令拿不到；要把这些文件也保护起来，需要核心的设备通道支持受保护路径。

## 设置页「我的 Mac」

一台 Mac 一行：一个状态（在线、离线用中性灰、待授权）、一句短副标题（默认 · 仅网页或桌面操控 · 锁屏状态，或卡在哪一步），行内只有要用的动作：两台以上时非默认的「设为默认」、「开启桌面操控」/「切回仅网页」、反向隧道断了时「重连命令」、「检查」和「移除」。浏览器和窗口自动挑（运行中的 Chromium 浏览器，优先已开着目标域名的普通窗口），不在页面上设置。用户允许过的普通 App 列在下面，能撤销。命令只放在卡片的复制框（`copy_text`）里，说明里不再贴一遍。

偏好存在 `<数据根>/plugins/config/mac-use.json`：

```json
{
  "default_browser_device": "office-mac",
  "default_desktop_device": "",
  "devices": {
    "office-mac": {"mode": "silent", "app": "auto", "window_hint": "", "is_workstation": true, "mac_user": "me",
                   "port": 2222, "dev_ssh": "devbox", "desktop_until": 0, "allowed_apps": []}
  }
}
```

自检、接入以子进程跑 `mac_use.py`，`HOME` 用宿主给的真实家目录（`permissions.home_read`），数据根和状态目录用 `initialize` 下发的（`permissions.local_data`）。自检放后台、按设备缓存 60 秒；推助手也放后台，单次请求不撞宿主 15 / 20 秒的上限。

## 转交契约（给别的插件调用）

别的插件（例如开发机上的内网浏览插件）在网页被设备证书拦下时，可以不导入本插件任何代码，直接以子进程调用它：

1. 发现：`covey plugins status mac-use --json` 里 `ok` 且 `plugin.enabled` 为真；入口固定在 `<数据根>/plugins/active-skills/mac-use-covey-mac-use/scripts/mac_use.py`（核心启用或升级时会改指向当前版本）。
2. 调用：

```bash
python3 <入口> browser read|shot|eval <URL> \
  [--device ALIAS] [--wait-text ...] [--timeout ...] [--max-chars ...] \
  [--out PATH] [--screenshot PATH] [--js EXPR] \
  [--keep-tab] [--visible] [--window-id ID] \
  --from-plugin <调用方插件 id> --json
```

3. 结果：标准输出一个 JSON 对象，成功和出错是同一组字段：`ok`、`engine`（恒为 `mac`）、`device`、`mode`、`status`（`ok` / `blocked` / `login` / `error`）、`title`、`url`、`final_url`、`text`、`screenshot`、`notes`、`error_code`、`hint`；成功时另有 `eval`、`window`、`closed`、`kept_tab`、`screen`，带了 `--from-plugin` 时回写 `from_plugin`。
4. 退出码：`0` 正常；`1` 命令用法错；`2` 页面被条件访问或设备证书拦截；`3` 要登录；`4` Mac 链路或环境没就绪（`error_code` 如 `no_mac_device`、`device_not_registered`、`tunnel_down`、`device_offline`、`browser_not_running`、`not_authorized`）；`5` 浏览器运行失败（如 `mac_timeout`、`browser_failed`、`busy`）。

这一段从 1.0.0 起没变，1.1.0 只加了 `desktop` 命令组，1.1.1 加了 `reconnect`，1.1.2 只把技能的作用域收成话题（管家和负责人本来就不装插件技能）。同一台 Mac 同时只让一个调用动浏览器：锁在插件数据目录下按设备分开（`device-<别名>.lock`），不同的 Mac 互不等。

## 测试

`tests/` 是本插件自带的隔离单测，用 `covey plugins test plugins/mac-use` 跑：`test_mac_use_cli.py` 用假的 `covey` 命令测静默档和接入，`test_mac_use_desktop.py` 测桌面操控的四道护栏、批准核对、文字只走文件、截图坐标换算和审计，`test_mac_use_runtime.py` 测设置页。`mac_browser.js` 和 Swift 助手只能在真 Mac 上跑，这里只做静态核对（两边的高危 App 名单一致、LaunchAgent 和护栏的关键写法、脚本语法）。核心仓库的 `tests/test_mac_use_plugin.py` 另查清单、V01–V11、协议一致性、官方市场归档和转交契约。
