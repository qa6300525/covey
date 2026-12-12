---
name: covey-mac-use
description: 借用户在 Covey 登记的 Mac（devices.json 里的可写设备）做两类事：一是静默打开网页，在 Mac 开着的 Chrome / Edge / Brave 里后台开临时标签页读正文、截图、跑 JS，用完关掉，不抢前台、不拷贝证书或 Cookie，只认本机或企业设备证书、开发机无头浏览器打不开的网页用它，别的插件遇到证书拦截也会转交到这里；二是在用户切到桌面操控档的 Mac 上经桌面助手看屏幕、读控件树、点按和输入，操作桌面软件。高危 App 和办公主力机上的写操作每次都要用户批准。
---

# Mac Use

所有命令都用本目录的脚本（下文写作 `mac_use`）：

```bash
python3 <本 SKILL.md 所在目录>/scripts/mac_use.py <命令>
```

`mac_use devices` 列出找到的 Mac、各自的档位（静默档 / 桌面操控档）和默认用哪台。还没接入 Mac 时，请用户去网页工作台 设置 › 插件 › Mac Use 的「我的 Mac」页点「添加 Mac」（填 Mac 用户名，拿一条在 Mac 终端里粘贴的命令）。

## 静默档：读网页、截图、跑 JS

```bash
mac_use browser doctor [--device <别名>]
mac_use browser read <URL> [--device <别名>] [--wait-text 文字] [--screenshot <产物目录>/x.png]
mac_use browser shot <URL> --out <产物目录>/x.png
mac_use browser eval <URL> --js '<页面里跑的 JS>' [--keep-tab]
mac_use browser windows
```

- 默认后台读；有的页面在后台不渲染时会临时切到那个标签读一下再切回。`--visible` 切到前面读，`--window-id` 指定窗口。
- `eval` 要返回对象请 `JSON.stringify(...)`。
- 退出码：0 正常；1 用法错；2 被条件访问或设备证书拦截；3 要登录；4 Mac 链路或环境没就绪（先跑 `doctor`）；5 浏览器运行失败。加 `--json` 打印固定字段的 JSON（`ok engine device mode status title url final_url text screenshot notes error_code hint`）。

## 桌面操控档：看屏幕、读控件、操作 App

只在用户已经在设置页把那台 Mac 切到桌面操控档、并在 Mac 上装好桌面助手时能用。静默档的 Mac 上这些命令一律返回退出码 2（`silent_mode`）：这时请用户去设置页开启，**不要自己改配置文件，也没有命令能切档位**。

```bash
mac_use desktop doctor [--device <别名>]          # 助手在不在、辅助功能和屏幕录制权限、档位
mac_use desktop state                             # 屏幕、最前面的 App、屏幕上的窗口（含窗口 id）
mac_use desktop screenshot --app <bundle ID> --out <产物目录>/x.jpg   # 原分辨率截这个 App 的窗口
mac_use desktop screenshot --full --out <产物目录>/x.jpg              # 整块屏幕
mac_use desktop tree --app <bundle ID> [--query 文字] [--window-id N] [--menus]
mac_use desktop act <动作> --app <bundle ID> …
```

- **先后台、再前台**：能用控件编号就用后台动作 `press`、`confirm`、`show-menu`、`raise`、`focus`、`set-value`（`--element <tree 给的编号> --role <它的角色>`，两个都要给，角色对不上就不动），不抢焦点、不动鼠标；后台不行再用前台动作 `click`、`double-click`、`right-click`、`scroll`、`type`、`key`（被挡住时会把那个 App 提到前面）。
- **目标 App 必须写明**：每个动作都要 `--app <bundle ID>`；按坐标点之前助手会核对这一点落在这个 App 最上面的窗口里，被挡住或在窗口外都会拒绝（退出码 2）。
- **坐标**：优先用控件树里 `frame` 的屏幕坐标（点）。按截图点时给原图的像素：`act click --app … --shot <screenshot 存的图> --x <像素> --y <像素>`；不要缩放或裁剪截图（缩过的图会被拒绝），如果你看到的是被缩小显示的图，先按图片的真实宽高换算回原图像素。截图以后窗口挪过会被拒绝（`window_moved`），重新截一张。
- **输入文字只从标准输入**：`printf '%s' '要输入的字' | mac_use desktop act type --app … --text-stdin`（`set-value` 同理）。没有 `--text` 参数，文字不进命令行。文字里的换行在聊天类 App 里多半等于按回车发送，要发多行先问用户；中途焦点被抢走会停下（`interrupted`），先截图看清再决定。
- **要用户批准的操作**：终端类（含脚本编辑器、快捷指令、带终端的编辑器）、系统设置和系统授权框、钥匙串和密码管理器每次都要批准；办公主力机上每个写操作都要批准；别的 App 第一次操作要批准；读密码类 App 的控件、截它的窗口、屏幕上开着它时整屏截图，也要批准。被拦下时（退出码 2、`needs_approval`）先用问题卡问用户：
  - 题面写明要在哪个 App 里做什么，**题面里要有它的 bundle ID**（整屏截图写「整屏」）；
  - 选项原样用「仅这次允许」「允许此 App（以后免确认，可在设置页撤销）」「不允许」（高危 App 只给「允许」「不允许」），用户的回答整句是同意的选项才算，自己写的话不算；
  - 检查点写 `requires_user` 和 `questions`，这道题给一个 id；用户同意后带 `--approved <那道题的 id>` 重跑，用户选了「允许此 App」再加 `--remember-app`；
  - **每个批准只放行一次操作**，2 小时内有效；要做几步就先说清楚，一步一问或改走免确认的普通 App。
- 锁屏或屏幕前没人登录时退出码 4（`screen_locked` / `screen_away`）：请用户解锁，不要试图唤醒或改锁屏设置。
- 助手没装或缺权限时：跑 `mac_use desktop helper-install-cmd --device <别名>` 拿一条命令原样转给用户，请用户在 **Mac 本机的终端**里运行（会弹系统授权框，要用户自己点）；不要经 `covey device run` 替用户装助手、不要经 ssh 运行 `launchctl`，也不要直接调用 Mac 上的助手程序。
- 退出码：0 正常；1 用法错；2 被护栏拦下；4 Mac、助手或权限没就绪；5 操作没成功（多半界面变了，重新读控件树）。`--json` 的字段：`ok engine(mac-desktop) device mode action error_code hint notes` 加各命令自己的结果。

## 规矩与安全边界

- 不跨机拷贝证书、钥匙串或浏览器 Cookie；Mac 上的登录态只在 Mac 上用。
- 在页面或桌面软件里点按钮、填表、以用户身份发消息、删除、花钱或改别人看得到的东西，照 Covey 平常的规矩先问用户，即使那个 App 已经免确认。
- Mac 合盖、离线或隧道断了时按 `doctor` 的提示请用户处理，不反复重试。反向隧道没在听（`tunnel_down`）时跑 `mac_use reconnect --device <别名> --json`，把 `mac_command` 原样交给用户在 Mac 终端粘贴一次（命令里有「你连开发机的ssh名」的，请用户换成自己连开发机用的名字）。
- 能走接口拿数据的先走接口；开发机无头浏览器能打开的网页不用借 Mac。
