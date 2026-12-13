# 配置

本文写给部署机器人的人：Covey 的默认能力与配置边界、配置文件放在哪、如何调整部署参数，以及全部环境变量和命令行选项一览。旧配置还能不能用见[已下线的功能与旧配置](legacy.md)，服务怎么注册、部署和维护见[运维指南](operations.md)，排障见[排障](troubleshooting.md)，各 Harness 的参数见 [Harness 说明](harnesses.md)。

## 默认能力与配置边界

Covey 不向使用者暴露“功能开关”或“演示套餐”，所有部署默认共享同一套完整体验：

- **默认一致生效的能力**：管家（含同时做几件事、管家规则、派发卡与合并回带）、专项与负责人（含负责人话题串、项目简报与目标检查表、停住问用户、自动唤醒、专项记忆与资料库、转成专项提醒）、话题优先（话题选择题直接发给用户）、整理专项（只提议）、多参与者协作与忙时快问、`/p` 与活跃专项动态斜杠、直答话题 `/agent`、主目录与常用路径、到点回来看与条件回看、周期任务（中文定时与条件触发）、记忆（含记忆自己长与每日整理）、知识条目、看板、手上的事与话题自动 Pin、等用户的账与自动补卡、早晚汇总与夜里不打扰、撤回与编辑消息联动、任务在跑时自动补充、追问只发答案卡、回答图解、仓库出口检查提示、账号与额度监控、限流与临时故障自动恢复、欢迎卡、飞书应用待补检查、机器人停了发通知、别人私聊回一句与群聊上下文。
- **自动探测生效的能力**：飞书 SDK 长连接和卡片接口在服务的 Python 里装有 `lark-oapi` 且使用显式 profile 时自动启用（没装时自动走 lark-cli，`./install` 会尽力补装）；设了 `COVEY_LOCK_ROOT` 后本机实时通道自动启用；配了 `COVEY_WEB_CONFIG` 后网页工作台同步自动启用；配了 `COVEY_WEB_SELFHOST_DIR` 后自托管网页进程自动托管；有代答发送器扩展时，代答和代发自动就绪；`devices.json` 配有远端设备时多设备通道即生效；升级时检测到全局安装的 `lark-cli` 自动顺带更新。
- **个人偏好放在网页设置**：早晚汇总时间、夜里不打扰时段、每天定时自动升级时间、代答发前检查模式，都放在网页工作台设置页（存在 `<状态目录>/main-thread.json`，实时生效），不用环境变量管理。老服务清单里之前设过对应环境变量的，升级后首次启动会由 `core/migrate.py` 的 `prefs_v1` 一次性迁进 `main-thread.json`。
- **只有部署环境确实不同时才设环境变量**：例如数据根（`COVEY_DATA_HOME`）、网页配置文件（`COVEY_WEB_CONFIG`）、自托管目录与公网 HTTPS 参数（`COVEY_WEB_SELFHOST_*`）、常驻监控节点监听地址（`COVEY_NODE_LISTEN`）、本机运行锁（`COVEY_LOCK_ROOT`）、历史检索脚本（`COVEY_HISTORY_CMD`）、代答 profile（`COVEY_PROXY_PROFILE`）、并发上限（`COVEY_MAX_WORKERS`）、网络直连或代理（`COVEY_FEISHU_DIRECT`、`HTTPS_PROXY` 等）。

### 调整部署参数

环境变量写在服务清单里，Bridge 只认清单，不认你登录终端里后来设的变量。调整部署参数用 `covey_service.py set` / `unset`，清理旧版本残留的退役变量用 `covey_service.py prune-env`，在服务正在运行的代码目录里操作（`STATE_DIR` 见[运维 · 找到数据根和 APP_ID](operations.md#找到数据根和-app_id)）：

1. **先看会改什么**：`python3 -B bin/covey_service.py set --state-dir "$STATE_DIR" --dry-run COVEY_NODE_LISTEN='[::]:18900'`，打印一行 JSON，`changed` 里是每个变量的 `from` 和 `to`，什么都不改。
2. **改或删**：去掉 `--dry-run` 再跑一次生效；去掉一个参数用 `unset`：`python3 -B bin/covey_service.py unset --state-dir "$STATE_DIR" COVEY_HISTORY_CMD`。一次可以写几个。
3. **确认**：输出的 `generation` 加了一，`bridge.log` 有新的 `bridge started`。
4. **清理旧清单残留（可选）**：升级上来以后，清单里以前留下的退役功能开关或与默认一致的旧变量不会影响启动；想把清单清干净，先预览 `python3 -B bin/covey_service.py prune-env --state-dir "$STATE_DIR" --dry-run`，核对无误后再加 `--apply`（只有 `prefs_v1` 已完成迁移后才会清理那 4 个已迁入网页设置的旧环境变量，且跳过 Manager 自身环境仍在继承的变量）。

服务清单里设了 `COVEY_LOCK_ROOT`（[本机运行锁](runtime-locks.md)）时，`set`、`unset`、`prune-env`、`start`、`stop`、`restart` 和 `covey_plugins.py enable|disable` 自己用清单里的锁目录，终端里不用再设；标准错误输出一行“用服务清单里的锁目录 …”。终端里设了另一个值、或几份清单不一致时它拒绝，什么都不改。`set`、`unset` 这个变量本身只在服务停着、任务进程都结束后才改（见[本机运行锁 · 切换锁目录](runtime-locks.md#切换锁目录)）。

`set`、`unset` 和 `prune-env` 做的就是[改设置后重新注册](deploy.md#改设置后重新注册)那几步，只是不经过终端：读出清单里现在的变量，只改给出的这几个（存成清单用的旧名 `LARK_BRIDGE_<X>`，见[环境变量的旧名](compat.md#环境变量的旧名)），按清单原样的启动命令、工作目录、profile、日志和健康超时重新注册，代次加一，Manager 换一个 Bridge 进程。所以终端里有什么变量都不影响它，清单里的代理等变量也不会丢；它不换代码（换代码是升级，见[升级与回滚](deploy.md#升级与回滚)）。值没变时什么都不做。

它拒绝、什么都不改的情况：

- 名字像凭据的（含 `SECRET`、`TOKEN`、`PASSWORD`、`CREDENTIAL`，或以 `KEY` 为一段；`COVEY_WEB_SELFHOST_TLS_KEY` 作为私钥文件路径本身允许保存）、不归清单管的（只收 `COVEY_*`、`LARK_*_BRIDGE_*`、`PATH`、`LANG`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`DSH_HOME` 和代理变量）、Manager 和开机守护自己设的（`COVEY_MANAGED` 等）；值带换行，或代理带用户名密码。
- 部署预检（[部署新版本](deploy.md#部署新版本)）会挡的：已经不生效的权限变量设成了收紧的值、重启会打断的任务、正在建 worktree 的启动卡、正在发的代答批次、另一个部署正在进行（`deploy.lock`）。
- `unset` 的变量 Manager 自己的环境里也有（第一次 `launch` 时那个终端带进去的）：只删清单里的，Bridge 照样拿到它，所以拒绝并提示先清掉 Manager 环境，见[服务清单里的环境变量](#服务清单里的环境变量)。
- 服务 `stop` 着：先 `covey_service.py start`。

`set` 管不到的，比如改 Codex 等写在服务命令行上的参数，照手工的做法：按[载入服务清单的环境](deploy.md#载入服务清单的环境)把清单里的变量载入一个新终端，改好后按[改设置后重新注册](deploy.md#改设置后重新注册)重新注册（检出运行的重跑 `./install`，release 运行的在那个 release 目录里跑 bootstrap）。

`covey_service.py restart` 只换进程、不换清单，所以改环境变量不能只 `restart`；`harnesses.json` 和 `devices.json` 才是改完文件 `restart` 就行。

## 配置放在哪

| 放在哪 | 管什么 | 怎么改 |
| --- | --- | --- |
| 服务命令行 | Bridge 自己的参数（`--workdir`、`--profile`、`--app-id`、`--state-dir`、`--owner`、`--harness-config`）和默认 Harness（Codex）的参数 | 重新注册（`scripts/bootstrap_harness_bridge.sh` 或 `scripts/deploy_bridge.sh`） |
| `harnesses.json`（`--harness-config`） | 其余 Harness 的参数、模型顺序、ACP agent 和空间配置 | 改文件后重启（`restart` 或重新注册） |
| `devices.json`（`$COVEY_DATA_HOME/devices.json`，或 `COVEY_DEVICES_FILE` 指的文件） | 多设备：每台设备怎么 ssh、能跑哪些 Harness、给任务的环境和谁能用 | 网页「工作空间」里改，或改文件后重启 |
| 服务清单里的环境变量 | 部署与运行参数（路径、端口、网络、节点、网页配置、Harness 的 `PATH`/`CODEX_HOME`/代理等） | `covey_service.py set`（[调整部署参数](#调整部署参数)），或在终端里设好后重新注册，见下文 |
| 状态目录里的设置文件 | 用户在飞书和网页里改的设置：管家与新话题配置、早晚汇总、夜里不打扰、自动升级时间、代答与发前检查、常用路径等 | 在网页工作台设置页改，实时生效 |

服务清单不保存 App Secret、访问令牌和 Harness 凭据。它们留在 lark-cli 和各 CLI 自己的配置里。

## harnesses.json

`--harness-config` 指向一个 JSON 文件。服务只记路径，每次启动时读，所以文件要放在持久位置（建议 `$COVEY_DATA_HOME/harnesses.json`）。文件里不放凭据。

```json
{"harnesses": {
  "<扩展 Harness id>": {"args": ["--<扩展参数>", "/absolute/runtime/venv/bin/python"]},
  "dsh": {"args": ["--dsh-cmd", "/absolute/bin/dsh"], "models_first": ["<模型 ID>"]}
}}
```

- `args`：这个 Harness 的命令行参数，可用的参数见 [配置 Harness 参数](harnesses.md#配置-harness-参数)。
- `models_first`：启动卡上这个 Harness 的模型里，写着的排在段首；不写时按模型目录的顺序（`app/launch_models.py` 的 `first_models`）。
- `acp_agents`（顶层，和 `harnesses` 并列）：ACP Harness 接的 agent，每个一项，没写就没有 ACP（[ACP](harnesses.md#acp)）。
- 不在当前名单里的键（包括已下架的 Harness）忽略，日志记 `harness config ignores Harnesses not in the roster: …`。
- 扩展可以另有自己的参数、环境变量和档位文件，列在扩展自己的 README 里（公司部署的扩展也是）。

文件格式的完整说明见 [`--harness-config` 文件](harnesses.md#--harness-config-文件)。

## 空间（`spaces`）

私聊和每个绑定的群都是一个“空间”（`core/spaces.py`）：**个人空间**只有用户（和用户的其他账号），私聊是默认的个人空间；**团队空间**是已激活的群，同事 @ 机器人开话题；**代答空间**是代答用的群。`harnesses.json` 的 `spaces` 段设置这些，没有这一段时行为和没有空间概念之前完全一样。

```json
{"spaces": {
  "owner_accounts": ["ou_<用户的另一个账号>"],
  "notify_space": "oc_<通知发到的群或私聊>",
  "allow_team_spaces": false,
  "personal_groups": ["oc_<用户自己的项目群>"]
}}
```

| 字段 | 默认 | 作用 |
| --- | --- | --- |
| `owner_accounts` | `[]` | 用户在这个应用里的其他 open_id；每个都按用户处理（消息、点击、菜单、已读）。记录里仍只有一个 `owner_open_id`；只有用户本人的私聊算“用户私聊”，另一个账号的私聊按普通私聊处理 |
| `notify_space` | `""`（用户私聊） | Bridge 自己发的通知去哪个 chat：早晚汇总、手上的事和话题看板、已读事件对应的聊天、没有任务可回的内存看门狗告警、应用待补卡、代答登录提示（扩展）。设了以后，它们对应的话题也按这个 chat 算 |
| `allow_team_spaces` | `true` | `false`：没有群对群成员开放，群里只服务用户。`true` 时用户在群里 @ 过、或群成员 @ 时群成员里有用户，群就对群成员开放（见[在群里用](usage.md#在群里用)） |
| `personal_groups` | `[]` | chat_id 列表：这些群是用户的个人空间，只服务用户（含 `owner_accounts`），不会被激活。个人群和私聊一样有自己的管家、置顶菜单卡（用量、看板、设置）、手上的事、话题看板和早晚汇总；用户在群里不用 @ 机器人（要应用有 `im:message.group_msg` 权限，没有时仍要 @） |

- `owner_accounts` 里的账号私聊机器人时也走管家，点机器人菜单回在它自己的私聊里。
- `notify_space` 是个人群时，它的看板就是默认那一份。
- 类型不对（比如 `allow_team_spaces` 不是布尔，`notify_space` 不是 chat_id）时启动报错。
- 旧键 `owner_only`（取反即 `allow_team_spaces`）、`owner_aliases`、`home_chat`、`agent_groups` 仍可读，各映射到上表的字段，`spaces` 里写了同名字段时以它为准，启动日志每个旧键记一行 `… is deprecated: write spaces.…`。`group_menu`、`group_boards`、`owner_headed` 不再是开关（个人群自带），只读入并记一行说明。
- 判断和记录怎么存见[架构 · 谁被服务](architecture.md#谁被服务)。

## 服务清单里的环境变量

`launch` 每次都从执行它的终端取下面这些变量，整组替换清单里的旧值：

| 类别 | 变量 |
| --- | --- |
| 保存：固定白名单 | `PATH`、`LANG`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`DSH_HOME`，以及 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`、`NO_PROXY` 和它们的小写形式 |
| 保存：本项目的设置 | 所有 `COVEY_*` 和 `LARK_<名称>_BRIDGE_*`（部署参数），例如 `COVEY_DATA_HOME`、`COVEY_WEB_CONFIG`、`COVEY_WEB_SELFHOST_TLS_KEY` |
| 不保存 | `COVEY_MANAGED`（Manager 启动 Bridge 时设置）、`COVEY_REQUIRED_MOUNT`（开机守护设置）、`COVEY_SERVICE_ROOT`（也不传给 Bridge）；名字像凭据的（含 `SECRET`、`TOKEN`、`PASSWORD`、`CREDENTIAL`，或以 `KEY` 为一段，`COVEY_WEB_SELFHOST_TLS_KEY` 路径参数除外）；其他所有变量 |

- **终端里没有的变量，清单里也就没了。** 在没有代理变量的终端里重新注册，清单里的代理就会丢；终端里多出的 `LARK_*BRIDGE_*` 也会被保存。所以先[载入服务清单的环境](deploy.md#载入服务清单的环境)再改，重新注册前对比一遍（[部署新版本](deploy.md#部署新版本)第 3 步）。只改部署参数时用 `covey_service.py set`（[调整部署参数](#调整部署参数)），它从清单读、不看终端。
- **清理 Manager 环境里的旧变量。** Bridge 的环境是 Manager 自己的环境加上清单里的变量（再加 `PYTHONDONTWRITEBYTECODE=1`、`COVEY_MANAGED=1`、`TMPDIR=<state>/tmp`）。Manager 是第一次 `launch` 时从那个终端拉起的，带着当时的变量一直跑；之后的 `launch` 只换清单，所以终端里去掉的变量还留在 Manager 的环境里。要清掉 Manager 环境里的旧变量：取 `"$SERVICE_ROOT/manager.json"` 里 `process.pid`，`kill -TERM -- -<pid>` 结束它的进程组（Bridge 和任务进程各在自己的会话里，不受影响），`pgrep -g <pid>` 确认没有残留，再在干净的终端里 `launch`。systemd 等托管方式拉起的 Manager 不带终端变量，重启单元即可。
- **`restart` 不补变量。** 开机后 Manager 由开机守护拉起，不读交互 shell 的初始化文件，所以 `PATH`、代理和本项目的设置只能靠清单；清单里缺的变量要重新 `launch`。
- 变量值不能含换行。代理 URL 只能是 `http`、`https`、`socks4`、`socks4a`、`socks5`、`socks5h`，要有主机名，不能带用户名、密码、路径、查询参数或片段（`NO_PROXY` 不校验）。不符合时 `launch` 拒绝写入，报 `only explicit non-secret runtime paths/settings can be persisted` 或 `only non-secret proxy URLs without credentials can be persisted`。带凭据的代理不能托管。
- 常用的变量：`COVEY_PROFILE`（Bridge 的 lark-cli profile，所有 Harness 共用）、`COVEY_OUTGOING_MEDIA_DIRS`（回复里本地 Markdown 图片额外查找的目录，用 `:` 分隔）。

**不再读取的变量**：以前给后端参数设默认值的 `LARK_BRIDGE_CODEX_*`、`LARK_CLAUDE_BRIDGE_*` 等变量现在不读，设了启动日志记一行 `env <名字> is no longer read; put <参数> in …`；其中两个权限变量设了非默认值会让诊断和部署预检失败。换成哪个参数、怎么清掉，见[已下线的功能与旧配置 · 不再读取的变量](legacy.md#不再读取的变量)。

## 核心能力与配置说明

下表列主要功能的后台线程和触发前提，方便运维核对：核心能力默认一致开启，只有依赖外部配置、监听端口或扩展的能力在配好对应参数后才启动对应后台线程。

| 功能 | 触发条件 / 怎么配 | 多出哪些后台线程或记录 |
| --- | --- | --- |
| [代答](#代答) | `COVEY_PROXY_PROFILE` 和发送器扩展 | `proxy`、`proxy-in` 后台线程；代答卡与网页「代答」可用 |
| [手上的事与话题看板](#手上的事与话题看板) | 默认开启 | `overview` 后台线程；Pin 话题时多已读事件处理 |
| [早晚汇总](#早晚汇总) | 默认 `09:30,21:30`（网页设置「模型」页可改或关闭） | `digest` 后台线程；菜单「看板」始终存在 |
| [知识条目与历史搜索](#知识条目与历史搜索) | 知识条目默认开启；历史搜索配 `COVEY_HISTORY_CMD=/absolute/path/to/搜索命令` | 设了 `COVEY_HISTORY_CMD` 时管家多 `history_search` 工具、规则多一行查历史的命令；旧会话调旧名 `knowledge_*` 工具照常执行 |
| [记忆](#记忆)与记忆自己长 | 默认开启 | 每轮规则里带“记忆”块；一轮结束后记下长期要求并按触发词后台学习；`memory-tidy` 后台线程每天按规则整理资料和决定、每周汇总反复说的偏好 |
| [新话题带上最近话题的要点](#新话题带上最近话题的要点) | 默认开启（3 条） | 不多线程；新会话的规则多一块同工作区最近话题的要点 |
| [管家](#管家)、[管家规则](#管家规则)、[同时做几件事](butler.md#同时做几件事)与[派发卡](#派发卡) | 默认开启 | `main-tools`、`main-search`、`dispatch_cards` 后台线程；网页设置「模型」页带管家一段 |
| [专项](projects.md)、[整理专项](#整理专项)与[负责人话题串](projects.md#负责人话题串) | 默认开启（整理专项为只提议） | `projects/` 记录、`project_tidy` 后台线程、负责人话题与 `project_*` 工具、看板并格、负责人话题串 |
| [网页工作台](web.md) | `COVEY_WEB_CONFIG=/absolute/path/to/web.json`（自托管另配 `COVEY_WEB_SELFHOST_DIR`） | `web-push`、`web-pass`、`web-inbox`、`web-touch`、`web-reread` 后台线程；配了 `COVEY_WEB_SELFHOST_DIR` 时 Manager 托管自托管网页进程 |
| [多设备](#多设备)与[设备通道](#设备通道) | `devices.json`（配了远端设备即生效） | `devices` 后台线程（有设备时才起）；话题用 `covey device` 去设备上看和干活；Codex 可写设备自动挂原生快路 |
| [节点与机器状况](#节点与机器状况) | `COVEY_NODE_LISTEN=<监听地址>` | `nodes-gateway`、`nodes-alerts`、`nodes-local` 后台线程；机器状况告警卡，网页「工作空间」里的本机与设备 |
| [飞书 SDK 与直连](#飞书-sdk-与直连) | 服务的 Python 装有 `lark-oapi` 且使用显式 profile 时自动启用；直连默认开 | `event-websocket` 线程和 `event-spool/` 代替 lark-cli 事件消费者，卡片和消息走常驻 SDK 客户端 |
| [自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | 默认开启 | `app-setup` 后台线程 |
| [欢迎卡](usage.md#第一次使用) | 默认开启（新部署仅发一次） | 启动时欢迎卡还没发出才有 `welcome` 后台线程，发出后不再做事 |
| [限流和临时故障后自动继续](reference.md#自动重试)与合并提示 | 默认开启 | 不多线程；任务记录记恢复时间与重试进度，多话题同因停下合并提示 |
| [直答话题](usage.md#直答话题) | 默认开启 | 不多线程；顶层 `/agent …` 开直答话题（`topic.json` 的 `answer_only`），话题串里认 `/stop` |
| [别人私聊时回一句](usage.md#基本概念)与[群聊上下文](reference.md#群聊) | 默认开启 | 不多线程；别人私聊每人每天回一句（可配 `COVEY_INVITE_URL`）；群里 @ 机器人开新话题时带上前面的聊天 |
| [内存看门狗](operations.md#内存看门狗) | `bin/covey_memguard.py enable` | 独立进程；`memguard` 后台线程转发告警 |
| [本机运行锁](runtime-locks.md)与[本机实时通道](runtime-locks.md#本机实时通道) | `COVEY_LOCK_ROOT`（设了锁根自动开启实时通道） | 同机共用锁；Bridge 多 `live-channel`、`file-cache` 和 `store-follow-*` 线程，锁根里建 socket，网页同步与看板从内存读 |
| [到点回来看](usage.md#到点回来看)、[条件回看](usage.md#条件回看)与[周期任务](usage.md#周期任务) | 默认开启 | `revisits`、`schedules` 后台线程（带检查命令时各最多 2 个检查短线程）；管家带 `schedules_list`/`schedule_set` 工具 |
| [多参与者协作](architecture.md#多参与者协作开发中默认关)与[负责人对照目标跟进](projects.md#负责人对照目标跟进) | 默认开启 | `collab` 后台线程、`collab/` 记录与咨询通道、项目简报与目标检查表、忙时快问 |
| [话题优先](projects.md#话题优先) | 默认开启（专项问题分流默认关，话题选择题直接发给用户） | 不多线程；单线话题自闭环、专项话题支持到点回来看、问题按三档分级 |
| [仓库出口检查](#仓库出口检查) | 提示版默认开启；提交前强拦截仅开发机按需开启（`COVEY_REPO_GUARD=1`） | 不多线程；每轮发出前查非 Covey 仓库新增行与提交说明，查到时答案卡底部提示并记 `repo-checks.jsonl` |
| [图解](#图解) | 默认开启 | 不多线程；普通话题规则带 `covey figure` 提示（历史消息里的旧 `ui` 块仍只读显示，见[智能 UI](#智能-ui)） |

### 代答

[代答](usage.md#代答)要两样东西（实现见[代答](proxy.md)）：

- `COVEY_PROXY_PROFILE`：带用户本人登录的 lark-cli profile，要有 `im:message.p2p_msg:get_as_user`、`im:message.group_msg:get_as_user`、`search:message`、`contact:user:search` 和 `offline_access`。user token 的刷新期是 7 天；轮询每分钟都在用它，正常会一直续上，代答关掉超过 7 天会过期。过期后 `lark-cli --profile <它> auth login` 重新授权。第一次授权：`lark-cli --profile <它> auth login --scope "im:message.p2p_msg:get_as_user im:message.group_msg:get_as_user search:message contact:user:search offline_access"`，用用户自己的飞书账号确认；可以就用 `./install` 建的那个 profile（它已有用户的登录，补上这些权限即可）。权限要先在应用的权限管理里开通，「飞书应用待补」卡不管这些。
- 发送器（扩展钩子 `proxy_sender`，见[发送器](proxy.md#发送器)）：没有发送器就没有代答入口。发送器的安装与配置见提供它的扩展的 README；开代答的完整步骤见[代答 · 前置条件与怎么开](proxy.md#前置条件与怎么开)。

代发（[话题以用户身份发消息](proxy.md#代发)）跟着发送器自动生效。它用同一个 `COVEY_PROXY_PROFILE` 找收件人，另要 `contact:user:search`。

验收页面（`bin/covey_feishu_web.py serve|accept`，见[浏览器服务](testing.md#浏览器服务)）另用一个装了 Playwright 的 Python，例如 `$COVEY_DATA_HOME/proxy-web/venv/bin/python`，代答发送不用它。用户的网页端登录只留 `<state>/proxy/web/profile`（0700）一份，不进备份：

- 别的工具要用就复制一份到自己的运行目录，不要直接打开它（同一个 profile 只能有一个 Chromium）。
- 复制前确认 `<state>/proxy/batches/` 里没有 `status` 为 `sending` 的批次，并排除 `Cache`、`Code Cache`、`Service Worker`、`GPUCache`、`Dawn*Cache`、`IndexedDB`、`Singleton*`。
- 它的缓存超过 200 MiB 时由维护删掉（日志 `proxy web login caches removed: N MiB`），cookie 和登录不受影响；条件见[架构 · 代答](architecture.md#代答)。

发前检查（[代答 · 发前闸门](proxy.md#发前闸门)）：默认 `count`（只记命中，日志 `proxy reply check …`、`<state>/proxy/reply-checks.json`，回复照常发）；在网页设置「代答」页可切到 `hold`（命中的回复不发，留给你在重新发送卡上看）或 `off`（不查），存在 `main-thread.json` 的 `proxy_reply_check`。旧清单设了 `COVEY_PROXY_REPLY_CHECK` 时，首次启动由 `core/migrate.py` 的 `prefs_v1` 一次性迁入。

代答的日志行见[排障 · 代答](troubleshooting.md#代答没有回复或没有发出)。

### 手上的事与话题看板

- **手上的事**：默认开启，在用户私聊里置顶一张「手上的事」汇总卡（见[手上的事](usage.md#手上的事)）。用户的私聊取 `<state>/owner-chat.json`（用户最近一次私聊机器人时记下），还没有就不发。卡片记录在 `<state>/pinned-overview.json`。置顶用 `im pins create`，机器人发消息的权限就够。日志：`pinned overview sent|pinned|retired …`，失败是 `pinned overview not sent|pin failed|update failed`。
- **话题自动 Pin**：默认开启，在「手上的事」上面自动 Pin 话题（见[话题看板](reference.md#看板自动-pin-话题)），由「手上的事」的后台线程管，它那张卡置顶之后才开始 Pin。最多 10 个话题（`app/panels/pins.py` 的 `MAX_PINS`），顺序变了才动，最多每 60 秒一轮。私聊的 `im pins list` 读不到东西，Bridge 只信自己的记录 `<state>/pinned-topics.json`。`<state>/board-priority.json`（话题 → 时间）让话题在本组排最前，由管家的工具写。看板从不撤回消息。日志：`pinned board pin|unpin|move|dismissed message=… topic=… group=…`，失败是 `pinned board failed op=… failures=N`。
- **已读事件**：Bridge 订阅 `im.message.message_read_v1`（`app/panels/topic_seen.py`，走 SDK 时复用事件长连接，走 lark-cli 时另起消费线程）。只认用户读的消息；每条在用户私聊的话题别名里查，查到的话题记下最近一次读到的时间，写进 `<state>/topic-seen.json`（90 天没读的和超出 2000 个的较早话题删掉）。开发者后台要订阅「消息已读」事件，应用要有 `im:message` 和 `im:message:readonly`（「飞书应用待补」卡会提示补齐）；缺了只记日志并退避重试，其余功能照常，健康检查不看它。

「不管了」（把话题从看板撤下）在网页、飞书卡片和管家对话里都可用：撤下的话题在网页、菜单「看板」、「手上的事」、早晚汇总和管家的快照里都不算，有了新问题或新结果会自己回来。

### 早晚汇总

早晚汇总默认按每天 `09:30,21:30`（Asia/Shanghai）在用户私聊顶层发一张汇总卡（`app/panels/digest.py`、`cards/digest.py`；用户看到什么见[早晚汇总](usage.md#早晚汇总)）。在网页设置「模型」页可随时改时间点或关掉（存在 `main-thread.json` 的 `digest_times`，设成 `off` 即停发，实时生效；菜单「看板」始终可用）。旧清单设了 `COVEY_DIGEST_TIMES` 时，首次启动由 `core/migrate.py` 的 `prefs_v1` 一次性迁入。

- 记录在 `<state>/digest.json`：最后发出的时间点 `last_slot`、发送中的 `pending`、最近 6 张发出的卡 `sent`。一个时间点只发一次：Bridge 在时间点停着、60 分钟内起来就补发一次，超过就跳过。卡先存再发；没确认的 60 秒后用同一个幂等键再发，最多 3 次。
- 数据从记录读（`questions/`、`jobs/` 的索引），不持记录锁、不调模型，管家话题不列。
- 一天里最后一个时间点是晚间汇总（`last_of_day`），私聊那张多“本周找你 N 次”（`app/panels/weekly_usage.py` 的 `reached`）和有代答发送器时的“今天代答发出 N 条”（`proxy_view`）；当天整理记忆收起了东西时再多“整理记忆”，另有一行“记忆：待审核 N 条”，见下文。群里的汇总没有这几样。
- 菜单「看板」（事件 key `digest_board`）每个部署都有：发同一张卡、按现在取数，不改 `last_slot`；汇总关了时“做完”列最近一天的。卡的记录在 `<state>/digest-boards/`。开发者后台的机器人菜单、`/p` 固定命令与前 10 个专项（活跃与停住优先于近 14 天刚收尾、组内按最近真实活动倒序）的 `/p<id4>` 短码直达命令会自动同步并随排序变化节流对齐（旧菜单斜杠命令已统一清掉，见[机器人菜单](usage.md#机器人菜单)）。
- 两个时间同时作为[夜里不打扰](usage.md#早晚汇总)的默认时段（网页设置里没单独设 `quiet_hours` 时），整理专项的定时也按它们。[夜间自动推进](usage.md#夜间自动推进)也用这个时段，不另设一套。
- 日志：`digest sent slot=HH:MM`、`digest not sent: nothing to list`、`digest not sent try=N`、`digest not sent after N tries; given up`、`digest card redrawn message=… cleared=N`、`digest board sent`。

### 夜间自动推进

默认关（托管模式默认严格手动），是每个人在网页设置里自己开的个人偏好，不是环境变量（用户看到什么见[夜间自动推进](usage.md#夜间自动推进)，规则见[使用参考](reference.md#夜间自动推进的规则)）。存在 `main-thread.json`：`autonomy_mode` 是托管模式（`manual`、`night`、`busy`），`night_auto_advance` 是夜间托管等待的分钟数（1–120，`0` 是关掉），忙碌托管开着时另有 `busy_until`、`busy_since`、`busy_return_mode`，`busy_wait_minutes`（忙碌托管等多久）和 `max_per_topic`（单话题每段上限 1–3，默认 2）没设过不写，以后默认值变了也不会被旧文件钉住。没有 `autonomy_mode` 的旧文件按 `night_auto_advance` 读：开着是夜间托管，关着是严格手动。夜间托管只在[夜间免打扰](usage.md#早晚汇总)时段里起作用，免打扰设成 `off` 时不会自动推进；忙碌托管白天也生效，到点回到开之前的档。不是严格手动时话题每一轮的规则里多一段说明，告诉模型哪些题可以标 `night_auto`；严格手动时这段不给。待答卡支持点「先等我」暂停，推进后支持「停下来」「改选」，早晚汇总单列「自动推进」区块查账。

托管 v2（网页数据约定 v101）另存一块 `autonomy_v2`，在新版托管页上改过才写；没有这一块时 Bridge 每次按上面的托管模式字段推出来（`core/night_auto_advance.py` 的 `migrated`：严格手动是「只托勾选」，夜间托管是「全量托管」加一条每天跟着夜间免打扰走的「夜间」时段，忙碌托管是临时窗），不落盘，所以只用旧网页的部署行为不变。这一块是 `{version: 2, paused_until, default_level, scope: {default_mode, retroactive_stamp}, schedules, temp_window, levels}`：`paused_until` 是全部暂停到几点（秒，`-1` 是到手动恢复，`0` 没暂停）；`default_level` 只能是 `light` 或 `standard`；`scope.default_mode` 是 `allowlist`（只托勾选，新装的默认）或 `all_except`（全量托管），`retroactive_stamp` 是托管开始时要不要给已经在等的卡补上倒计时（默认 `true`，从开始那一刻起算）；`schedules` 最多 8 条周期时段（`id`、`label`、`enabled`、`days` 1–7、`start`、`end`（`HH:MM`，`24:00` 只做结束）、`level`（`light`、`standard` 或 null）、`wait_minutes`）；`temp_window` 是临时窗（`since`、`until`、`label`、`level`、`wait_minutes`）；`levels` 是三档各自的 `wait_minutes`、`max_per_topic`、`allow_multi_q`、`allow_blocked`，信任档另有 `max_hours`。读不出的部分用默认值；`paused_until` 读不出时按暂停到手动恢复算（暂停是急停，宁可多停）；读不出的时段和临时窗跳过并记日志；临时窗结束时间离现在超过 24 小时的（网页开不出这样的窗，最长是零点刚过开的「到今天结束」），由巡检改成现在起 12 小时。写这一块时同时按它重写上面的托管模式字段，保证回滚到旧版 Bridge 时它开窗的时刻、等待和上限都不比新版宽松：暂停或只托勾选写严格手动；夜间免打扰开着、周期时段盖住其中每一夜才写夜间托管，等待取最长、上限取最小（免打扰关着时写严格手动：旧版那时本来不推进，一旦免打扰重新生效又会每晚推进）；临时窗开着时写忙碌托管。网页上改任何一行设置都会按当时的文件重写一次（夜间免打扰默认跟着早晚汇总走，两行都会挪动旧版的夜里）。旧版不认三档，一张卡几道题会照升级前的规矩放行。旧版 Bridge 自己写一次设置就会丢掉 `autonomy_v2`，那时按它留下的托管模式字段推回去。

### 超时提醒

默认关，是每个人在网页「设置 → 托管与等待」里自己开的个人偏好，不是环境变量（用户看到什么见[超时提醒](usage.md#超时提醒)，规则见[使用参考](reference.md#超时提醒的规则)）。存在 `main-thread.json`：`wait_remind_minutes` 是等多久提醒（15–480 分钟，`0` 是关，没设过不写），`wait_remind_since` 是打开的那一刻，只在开着时写；提醒过哪些卡记在 `<状态目录>/wait-remind.json`。

### 普通话题自动备用

默认关，是每个人在网页设置「模型」的「受限自动备用」区自己开的个人偏好，不是环境变量。存在 `main-thread.json` 的 `worker_failover`：`enabled`（开关）、`on_refusal`（安全拒答时自动交接）、`rules`（最多 2 条，每条 `{"from": {"harness", "model"}, "to": {"harness", "model", "effort"}}`，`from.model` 留空是这个 Harness 的所有模型，`to.effort` 留空是模型默认）；全关且没有规则时不写这个键。开了以后，普通话题撞上持续限流、额度用完或上游连续两次出错时，按第一条对得上的规则换到备用模型、带上交接摘要接着做这一轮，同一轮最多换一次，换了引擎而写仓有没提交的改动时只在卡上提醒核对、不自动换；开启后，失败卡和安全拒答卡上多一个「用备用模型接着做」。从哪条线路切走、冷却到几点记在 `<状态目录>/worker-failover.json`。管家和专项负责人用的是上方「管家与负责人备用」，不走这里。实现和护栏见[中断与恢复卡](architecture.md#中断与恢复卡)。

### 整理专项

整理专项默认按只提议（`suggest`）模式运行（用户看到什么见[整理专项](usage.md#整理专项)，机制见[专项 · 整理专项](projects.md#整理专项)）：

- 每轮结束时话题自己的模型更新话题要点；到早晚汇总的时间点或用户手动触发时整理一次（没写要点的话题在这时先补上）。没有实时归并：新话题、新专项该收进来的话题，都等下一次整理。能归进已有专项、把握很高的直接归，收起没事的专项也直接做；新建、合并、拆开、改名都发卡问，用户点了才做。
- 在提议卡上点「以后直接建」后，新建专项也会直接落盘（专项卡上留「不要专项」撤回）。

内置节奏参数固定为合理默认值：整理最近 7 天有过一轮的话题（专项内不限）、话题数不少于 5 个时触发、一次判断调用上限 1200 秒、补单个话题要点上限 300 秒。上限只防进程挂住，不当成慢模型的截止时间：重的一问用跟的那份设置的预算，超时不换别的 Harness 重问（不烧两份额度）。补话题要点和判断都是一问一答，去[辅助模型](#辅助模型)选的地方，用那里的模型和思考预算（自动跟随时就是管家的）。判断不了时整理卡写原因、用的是谁和下一步（「换辅助模型」「看诊断」）；补话题要点时遇到登录失效、额度用完这类模型那边的问题，不把话题标成“读不了”，整理在这里停下并说明。

### 记忆

- 记忆与记忆自己长默认开启（[管家 · 记忆](butler.md#记忆)）：规矩、资料、决定三类统一收在这里（旧版的原则和知识条目迁进来后只读，见[运维 · 记忆的存储与迁移](operations.md#记忆的存储与迁移)），专项记忆也并入；话题自己的记忆放在 `<state>/topics/<话题>/memory.json`，有记忆才会有。
- 看数、处理待审核和逐条管理都在网页设置的「记忆」（`app/web/web_memory.py`）；飞书里只剩答案卡上那一行（“不对”，待审核的有“采纳”）。飞书设置卡和它的「记忆」标签已下线，旧卡上的按钮只回一句去网页改。
- 升为全局：飞书上已下线。答案卡上“记下了”那一行只有“不对”（有网页时多一个“改”，打开网页设置里「记忆」的那一条，`/settings/memory?code=<短码>`）；要把一条提到更大的范围，到网页设置里的「记忆」做。旧卡片上点“升为全局”只回一句已下线，不改东西、不开任务。
- 晚间候选（晚间汇总时找“你反复说的”放进待审核）已下线：不再找、不再进待审核，`<state>/memory-candidates.json` 里旧版留下的行不再读；待审核里旧版放进去的候选按过期算、不再列出。
- 待审核：开着的项 14 天没处理，每天的维护（`core/maintenance_rules.py` 的 `MemoryFiles`，`memstore.upkeep`）关成过期，留着不删；同一条提议还开着、被拒过或采纳过时不再进来，过期的可以再提。负责人用 `project_remember` 记的规矩当场在专项里生效、标“负责人记的”，不进待审核。
- 用到才留：检查点 `memory_used` 里写了、`covey memory show` 看过、问前查重拿它答过，这三种才算用过，记进 `<state>/memory/usage.json` 的 `last`（整条带上、只列标题不算；旧的 `<state>/memory-usage.json` 只在整理记忆算闲置时一起读）。
- 整理记忆（`app/memory/memory_tidy.py`，自己的线程 `memory-tidy`，每天跑一次，只按规则、不调模型）：每个在做的专项（每天最多 4 个）里 30 天没用过的、问的事已经办完的、说的是别的专项的资料和决定（含 `decisions.jsonl`）收起，规矩一条不收。只收起不删除；开了早晚汇总时晚间汇总多一行“收起 N 条”带「撤销」。记录在 `<state>/memory-tidy.json`；日志 `memory tidy project=… put_away=N`、`memory tidy undo run=…`，不写原话。
- 日志：`memory lines written=N of M job=#…`、`memory lines ignored reason=… job=#…`、`memory lines failed job=#…`、`memory line refused by the gate reason=… job=#…`。
- **记忆自己长**（[管家 · 记忆自己长](butler.md#记忆自己长)）：
  - 每轮之后（`app/memory/memory_learn.py`）：用户自己的一轮正常结束，他原话里有纠正的字眼，就由 Bridge 用[辅助模型](#辅助模型)（最多 180 秒，回复发出后在后台读，不耽误你；一次只问一轮）读一遍，引用核对过的长期要求这样记：只对这件事的当场记到专项或话题，答案卡上一行“记下了”带“不对”；通用的、某个工作区的先放进待审核（`memory/review.json`，类型 `learn`，带他的原话），采纳后才成条目，答案卡上写“待审核”（同一条已在待审核里或处理过就不再写）。不读：代答话题、负责人的话题、管家转交的轮次、协作轮。这时规则里不再有“以后/别再”那句检查点约定；辅助模型选了“不用模型”时这一遍读不了，那句检查点约定照旧带上。
  - 每周一次（`app/memory/memory_weekly.py`）：没有触发词的你自己的一轮，像纠偏的至多 2 行记进 `<state>/memory/heard.json`（14 天）；整理记忆的线程每 7 天用[辅助模型](#辅助模型)看一次（各最多 240 秒），把你在 2 个以上话题、2 天以上、至少 3 次说的同一个要求，和已记下的里重复、过时、相反、AGENTS.md 里已有的，各至多 2 条放进待审核，采纳前什么都不改。细节见[管家 · 记忆自己长](butler.md#记忆自己长)。
  - 别处学到的（Harness 记忆导入）已下线：晚间不再读各 Harness 的记忆文件，网页上没有导入入口；`<state>/memory/imports.json` 原样留着，不再读写。
  - 查记忆：每轮的记忆块末尾多一行 `bin/covey_memory.py search` 的命令（设备上的话题没有），放不下的、收起的、答过的题都能查。
  - 日志：`memory learned written=N of M job=#…`、`memory learn skipped reason=… job=#…`、`memory learn failed reason=… job=#…`、`memory learn superseded …`、`memory learn dropped …`，都不写原话。

### 辅助模型

同时做几件事的分流、整理专项（判断，和整理时先补的话题要点）、记忆自己长是后台的一问一答：给一段 JSON，要一行 JSON，不用工具、不留会话，到点连进程组一起杀掉。它们只从一个出口出去（`app/assist.py`），由网页设置页「模型」的**辅助模型**一节决定问谁、用哪个模型和思考预算，所有后台活共用这一套，不再分轻重两套模型（存在 `main-thread.json` 的 `assist`：`harness`、`model`、`effort`、`off`；只有 `harness` 的旧文件照读，模型和预算按 Harness 自己的；旧版本读不到这个字段，回滚后这一项回到“自动”）：

- **自动（跟随管家）**，默认：候选按这个顺序排，只取设置里出现过的 Harness：管家的 Harness，再是新话题默认里点名的 Harness；这些都没点名时用 Bridge 默认的 Harness。跟着谁就连它的模型、思考预算和供应商一起跟（管家是 Antigravity 的 `gemini-4-neon`、`xhigh`，后台活就都用它、`xhigh`，不悄悄换低一档；管家在 Codex 的某个网关模型上，后台活也走那个网关；`ultra`、`ultracode` 这类编排档按它的思考预算 `xhigh` 问，一问一答用不上编排；跟的设置没写模型时模型和预算都用 Harness 自己的）。过滤掉不能一问一答的（DeepSeek Harness 和扩展里没声明 `ask_once` 的 Harness）、现在用不了的（可用性检查的最近一次结果和最近一轮的失败，只读内存不读盘）、Antigravity 没登录或多账号都被挡住的、正在熔断的，用剩下的第一个。
- **点名一个 Harness**：只用它，和上面几节一样再选供应商、模型、思考预算（选 Harness 时先填上它的第一个模型和那个模型的推荐档，能改）。它没启用、用不了、在熔断，这次就不调模型，各功能走自己的退路，原因写清（“设置里选的 Codex 现在用不了（登录失效）”），**绝不换到别的 Harness**。点名的 Harness 下线了也照旧显示点名，不悄悄改回自动。
- **不用模型（只按规则）**：后台活一律不调模型：分流按新开一件；整理专项没有只按规则的整理，定时整理不跑（不再每天发一张注定失败的卡），你手动点的整理卡写为什么；记忆自己长中，用户说“以后/别再”由话题自己在检查点里记。

用量战报的一句短评（`app/panels/report_view.py`，[用量战报](usage.md#用量战报)）也走这个出口：只交出几样脱敏的数，思考预算最高 `low`，上限 60 秒；后台每天给日报预热一条（同一期最多试两次，不用模型时直接跳过），写出来的过不了检查就不用，战报照旧用写好的句子。

网页聊天区的「AI 摘要」和「帮拟回复」（[数据约定 v93](web.md#数据约定-v93会话标记音视频资料卡置顶免打扰与聊天区-ai-辅助) 的 `im_assist`）也走这个出口：用页面手上的消息问一次，思考预算最高 `low`，上限 60 秒，算你自己点的；不用模型时按钮回一句原因，不留任何记录。

任务卡上的「看看」、晚间汇总的候选和整理记忆本来就只按规则，不调模型；实时归并、巡逻（“我本来想找你的事”）和分流的待命进程已下线（见 [legacy.md](legacy.md)）。

模型的先后：设置里的（点名时选的，或自动跟的那份设置的）> Harness 自己的默认模型（Claude Code 不带 `--model`，Codex 用 `config.toml` 的模型和它自己的预算，Antigravity 用 agy 自己的）。思考预算跟着设置里的模型走，那个模型没有这一档时用 Harness 自己的。网页这一节下面一行写着现在实际用的（“现在：跟随管家，Antigravity · gemini-4-neon · xhigh。”；网页上点名了 Harness 时按钮已经写着，不再写这一行）。

慢模型的代价：分流在你发消息的路上，内置上限 Claude Code 12 秒，Codex、Antigravity 40 秒，这段时间这句话等着分流；记忆自己长在回复发出后的后台读，上限 180 秒。到点没答的分流按新开一件，记忆这一轮不记，整理专项的上限见[整理专项](#整理专项)。想快就在这一节点名一个 Harness，选轻一些的模型或低一些的预算。

**失败了怎么办**（原因码和 `core/result.py` 的 `ERROR_CODES` 同一套，三家各自的报错都先按它们正式轮次的分类认一遍，原话脱敏截断后只进日志和卡上，记录里只留原因码）：

- 熔断、冷却和当天被拦次数都按**通道**记：Harness、这次跑的模型和走的模型网关三样一起算（`core/assist.py` 的 `Lane`），一个通道出事不连累别的（Claude Code 的两个模型、Codex 自己的登录和经网关的模型各是一条；所有后台活用同一个模型，一条通道出事，分流、整理、记忆一起停）。
- 登录失效、额度用完、程序没起来、连不上模型服务、模型在账号里用不了：这条通道 **熔断 15 分钟**，这段时间自动触发的后台活不找它（不影响正式话题）；你自己点的（✨ 整理、管家的 `projects_tidy`）可以越过熔断、冷却和当天的拒绝闸试一次，同一条通道 **1 分钟内只试一次**（1 分钟内再点，照旧说熔断、冷却或拒绝闸的原因，不起进程），成功就解除熔断。自动模式下这次会换下一个候选（一次最多两个）；**分流不换**，它在你消息的路上，只试一次，失败就按新开一件。
- 超时、限流、模型服务临时故障：不熔断，不换家，过一会儿再试。
- 被官方内容安全拦了：不换下一家（同样的内容不再发给你的另一个账号）。整理判断这类整批的，这条通道对这一项 **6 小时内不再送**，卡上说明并给「换辅助模型」；补一个话题的要点、记忆自己长这类单条的，只记这一条。同一条通道一天被拦到 3 次，当天后台不再找它。
- 你改了辅助模型，熔断和冷却立即清空。

熔断、冷却、当天被拦次数（按通道记在 `lanes` 里；旧版本按 Harness 记的 `breakers`、`cooling`、`refusals` 照旧读，到期为止对这个 Harness 的每条通道都算数，不再新写）和每项后台活的最近一次（功能、用了谁、模型、网关、结果、原因码、耗时、时间，不存原话）加锁写在 `<state>/assist-state.json`，重启不丢；网页设置页的“后台活最近一次”读它，它一变就推（`app/web/web_settings.py` 的 `stamps`）。这张表只有三行：分流、整理专项（补话题要点记在这一行）、记忆自己长（`app/assist.py` 的 `SHOWN`）；旧版本记下的其他行不再列出。首次导入卡上的「全部导入」（[安装 · 首次导入](install.md#首次导入)）也走辅助模型，是用户点的，不受熔断和当天次数拦，记在 `assist-state.json` 但不在这张表里。

**说了不用就不用**：所有后台活只能经 `app/assist.py`（`tests/test_structure.py` 的 `AssistExitTest` 封住直接调 `track_judge` 的 `ask`/`judge` 和后端的 `ask_once`）；起进程前出口再按当时的设置核一遍，不在允许的范围里就拒绝并记一行 `assist refused harness=… feature=…`；`tests/test_assist.py` 一格一格核对 Harness × 设置 × 功能，点名 Codex 和不用模型时 Claude Code 起进程的次数是 0。

**每问现起一个进程**：问之间不留任何进程。扩展的 `claude_turn` 钩子也包住后台的一次性 Claude Code 调用：它的地址合进 `--settings`，hook 照旧关着。日志只记原因、毫秒和问的是谁（`via=claude|codex|agy`），不记你的原话。

不归辅助模型管、也不是偷跑的后台进程：每 5 分钟刷新一次启动卡的模型目录（`app/launch_models.py`：Claude Code 起一次 `claude -p` 跑完 `initialize` 列网关的模型、不发对话；Antigravity 跑 `agy models`）；管家空闲时的压缩（`app/butler/idle_compaction.py`）跟着管家自己的 Harness；换配置后第一轮的交接摘要用离开的那个 Harness 和旧会话（`app/launch/switch_handoff.py`：旧会话末轮因登录、额度、模型不可用、安全拒绝、网关断开等停下，或它在后台熔断、额度被挡时直接把最近几轮原文交给新模型，不再等它；握手 30 秒没回应也一样）；每分钟的可用性检查（`claude auth status`）和 Antigravity 的额度查询（`agy -p /usage`）。

### 新话题带上最近话题的要点

一个话题的新会话开始时，规则里默认带一块同工作区最近 3 个话题的[话题要点](projects.md#整理专项)（本质和现在的目标，每个话题一行），让新话题知道这个工作区最近在忙什么（`app/launch/workspace_gists.py`，块的开头一句在 `app/prompts.py` 的 `WORKSPACE_GISTS_HEAD`）。

- 只给新会话的规则，续接的轮次不带，所以一个会话的规则不会跟着别的话题变。
- 只在用户自己的一轮、普通话题里带；管家的话题、代答话题不带。只看同一个聊天的话题：群里的话题不会读到私聊的要点，反过来也一样。
- 只看最近 14 天有过任务且已有要点的话题。

### 知识条目与历史搜索

知识条目默认开启，历史搜索通过 `COVEY_HISTORY_CMD` 指定命令（`./install` 新装的服务默认指向自带的本机历史检索，见[安装 · 首次导入](install.md#首次导入)）。设计和实现见[管家 · 知识库](butler.md#知识库)，用户怎么用见[使用指南 · 知识条目](usage.md#知识条目)。

- **知识条目**：记录在 `<state>/knowledge/`；管家的工具已统一为记忆工具（`memory_save`、`memory_revise`、`memory_search`，[butler.md 工具清单](butler.md#工具清单)），旧会话调旧名 `knowledge_*` 工具时照常转给记忆工具执行；晚间汇总展示“新记的知识”，网页「记忆」页展示知识条目。
- **`COVEY_HISTORY_CMD=/absolute/path/to/kb-history`**：历史搜索命令的**绝对路径**（相对路径等于没设）。设了以后，用户自己的话题规则里多一行“要查以前做过的事用 `<命令> search <一句话>`”，管家多 `history_search`（跑 `<命令> search [--workspace W] [--since Nd] -- <一句话>`，自己的进程组里最多等 70 秒，超时整组杀，输出最多 20 KB）。自带的一个是 `covey history`（`core/history_index.py`：本机 Claude Code、Codex 会话的全文检索，首次导入时建，新装的服务默认用它的包装脚本 `<状态目录>/history/covey-history`）；也可以换成自己的命令。
- 日志：`knowledge remember written=N job=#…`、`knowledge remember ignored reason=… job=#…`、`knowledge remember failed job=#…`；管家工具的 `main tool name=knowledge_save …`。

### 管家

管家默认开启，私聊顶层的消息统一交给它处理（见[管家](butler.md)和[使用指南 · 管家](usage.md#管家)）：

- 管家的设置在 `<state>/main-thread.json`，工具请求在 `<state>/main-thread/requests/`。管家的会话没选 Harness 时用 Claude Code，没启用 Claude Code 时用启用了的 Codex 或 Antigravity，再没有时 DeepSeek Harness（`app/butler_harness.py`）；网页设置「模型」页的管家一段可以换（`harness`，见[管家 · 换 Harness](butler.md#换-harness)）。Claude Code 没调通的新装，`./install` 在服务第一次启动前写好调通的那个，如 `"harness": "codex"`（`core/butler_settings.py` 的 `preset_harness`，文件里已经有 Harness 的不动）。
- `main-thread.json` 里旧的 `"mode"`、`"desk_topics": true` 已下线不再生效，见[已下线的功能与旧配置](legacy.md)。
- 话题能把只有管家能办的事转给管家（检查点 `ask_butler`，记录在 `<state>/butler-asks/`），见[在话题里说开专项](projects.md#在话题里说开专项)。

### 管家规则

管家的默认规则是只快答和分派：几秒能答完的直接答，要查、要跑、要改、预计超过半分钟的用 `topic_start`、`topic_send` 派给话题，对用户只说一句放到哪个 T 号、大概多久。用户明确说“你直接做”时例外。Claude Code 管家一轮里自己调满 6 次非 Bridge 工具时会收到提醒把剩下的交给话题；跑过 `CARD_AFTER`（90 秒）才出卡的兜底照旧。规则全文见[管家 · 管家规则](butler.md#管家规则)。

### 派发卡

管家用 `topic_send` 把一件事转给已有话题后，在用户那条提问下面发一张**活卡片**（回复到提问、进它的串，聊天区顶层只留管家的回答；`topic_start`、`topic_fork` 开新话题时不发：话题串挂在提问下面，或它的话题卡就在顶层；带 `project` 的转交照旧发在顶层，顶上“你问”块链到提问）：卡头是话题的 T 号和标题加状态（在做、等你、做完、失败、已停），一行灰字写开始时间和用时，折叠面板“进度”写工作区和当前步骤，下面是输入/输出灰框，按钮是补充、停止、打开话题。`dispatch_cards` 后台线程每秒读一次话题的任务记录，内容变了且离上次写超过 2.5 秒才整卡刷新一次。话题的结论回带发出后，卡缩成一行“✅ 做完 · 看结论 ›”（链到聊天区的结论），之后不再刷新。说明见[管家 · 派发卡](butler.md#派发卡)，记录在 `<state>/main-thread/dispatch/`，7 天没动的由维护删。

### 主目录与常用路径

主目录就是服务的 `--workdir`（参数名不变）。话题记录里写着 `home_start` 的话题从主目录启动；管家和负责人开的、启动卡和网页开的、专项负责人和分叉出来的话题都由 `core/topics.py` 的 `mark_home` 写它，同时只写一次 `started_at` 和 `slug`（话题产物目录按它们命名，之后不再变），以及开工时的主目录 `home` 和产物模板 `runs_template`（`home.json` 当时的值；没有 `home.json` 不写；分叉沿用源话题的，负责人不沿用管家的）。话题按开工时的主目录继续跑（`core/home.py` 的 `of`）：服务的 `--workdir` 换了以后，老话题的主目录段、`COVEY_HOME`、Claude Code 的主目录搜索 hook 和产物目录都还是开工时的（没记 `home` 的旧话题取它的 `workdir`，那就是当时的主目录；记了 `runs_template` 的按它算产物目录，没记的按现在的 `home.json`），每轮主目录段逐字节不变；新话题从新的主目录开工（`resolved`），整理记忆也按新的算。没换过主目录的部署三者相同，行为不变。设备上开的话题不算。从主目录启动不经工作区列表：话题记录的 `workspace_name` 写主目录的目录名、`workdir` 写主目录（给旧版任务进程读），`workspace-config.json` 不读也不写（不记 `recent`）。之前开的话题照它的 `workdir` 跑，规则里照旧是工作区那一段。第一次启动时 `core/migrate.py` 的 `home_v1`、`repos_v1` 两步写 `home.json` 和常用路径（只在文件不在时写；`--apply` 的维护没有主目录，留给 Bridge 启动时做）。

- **主目录**（`core/home.py`）：接管的已有目录（`./install --workdir` 给的、你装之前就有的）一个文件都不写，Bridge 启动和重跑 `./install` 也只看一眼有没有标记文件。Covey 新建的主目录（新装默认 `<数据根>/home`，普通目录，不 `git init`；`seed_home`）有标记文件 `.covey-home`、不超过 45 行的打理规范 `AGENTS.md`（同样内容的 `CLAUDE.md`）、`.ignore`、`.skills/`（`.claude/skills`、`.agents/skills` 指向它）和 `tasks/{sessions,runs,shared}/` 加一份 `tasks/README.md`。规范写目录分工（`tasks/sessions` 放临时脚本和交接说明，运行数据、日志、缓存和临时文件放本话题产物目录（每轮规则里写着，按 `home.json` 的模板算，标准段不写死目录；仓库或「自己的约定」另定了数据目录的照它的），`tasks/shared` 放复用工具，不写系统 `/tmp` 和主目录根）、仓库与设备（进仓先读它的规范，改仓用 `covey repo use <名字> --write`，正式代码回各自仓库；去别的机器用 `covey device`，守只读）、安全与搜索（不碰密钥，搜索限范围、设超时，超时或被截断就缩小范围、没搜完不说没有，停命令按进程组，写文件用带引号的 heredoc），以及经验写回哪（个人偏好、协作规矩和放行授权进记忆，本机环境：工具装在哪、数据和缓存放哪、目录约定写进主目录的 AGENTS.md，仓库的坑回仓库的 `AGENTS.md`，重复的流程做成 `.skills/` 里的 Skill；记忆这头的同一条分流见 [web.md 数据约定 v53](web.md#数据约定-v53记忆分流与-agentsmd-建议)）。换主目录前的路径校验是 `core/home.py` 的 `check_home`：要绝对路径；不是根、家目录、`/root`；不在临时和系统目录、数据根（`<数据根>/home` 除外；主目录包含数据根可以）、状态目录、release 和检出里；是目录，或父目录在；写得进（写一个探针再删）；和现在的不同；只能是本机路径。另报第一层的情况（空不空、几项、有没有 `AGENTS.md`、`CLAUDE.md`、`.covey-home`、`.git`）和剩余空间，不递归。它只给网页换主目录用（下一条），启动时不查：主目录就是家目录的老部署照样起得来。
- **换主目录**（网页设置的「工作空间」，数据约定 v54；`app/launch/home_switch.py`）：只在 Bridge 由 Manager 托管、服务清单的命令里有 `--workdir` 时能换（`home.can.switch`），手工起的 Bridge 网页上只读，照旧 `./install --workdir <目录>`。先 `home_check` 查路径（上一条的 `check_home`），再 `home_set` 选「Covey 新建」（目录不存在、空的或已有 `.covey-home`）或「接管」（原文件不动；可勾「在 AGENTS.md 开头加上 Covey 标准段」，加之前旧内容先存进 `<状态目录>/home-files/` 的快照，加完和新装的一样是标准段加“自己的约定”一节、原来的内容在这一节下面，之后随 Covey 升级），可顺手改 `home.json` 的四项。保存后 Covey 只等重启会打断的事（`service/manager.py` 的 `restart_refusals`：没有自己任务进程的任务、启动卡在建 worktree、代答批次在发送），每 30 秒看一次、最多 10 分钟，在自己任务进程里跑的话题不等；然后改清单、重启一次。服务清单的 `workdir` 和命令里的 `--workdir`、数据根 `install.json` 的 `workdir` 只经 `service/manager.py` 的 `move_home` 一起改（`covey_service.py set` 不收主目录），重跑 `./install` 不会改回旧的。在跑的话题由新 Bridge 接回、在原目录跑完；之后新开的从新目录开工；管家、它的并行线和各专项负责人这类不从主目录开工的长会话，换的那一刻还在旧主目录的，记下 `pinned_home`，之后 `COVEY_HOME` 和搜索 hook 跟着它们自己的目录和会话走（`core/home.py` 的 `pinned`）。新目录起不来会自动换回，细节和手工换回见[运维 · 换主目录](operations.md#换主目录)。
- **规范的标准段**：`AGENTS.md`、`CLAUDE.md` 里 `<!-- covey-home-rules:begin v<版本>… -->` 到 `<!-- covey-home-rules:end -->` 之间是 Covey 的，段外（默认的“自己的约定”一节）是你的。开始标记写着标准段的版本（`core/home.py` 的 `RULES_VERSION`，正文一改就加一；以前没写版本的旧标记算 0），找标记只认前缀，新旧版本互相都能换。Bridge 每次启动和重跑 `./install` 时对 Covey 新建的主目录做一次 `refresh`：标准段换成这一版的，段外一字不动；还和旧版 5 条模板逐字一样的整份换成新版；没有这两行标记、已经手改过的不动；缺的文件（如旧主目录没有的 `tasks/README.md`）补上，已有的不覆盖。接管的主目录只看 `AGENTS.md`、`CLAUDE.md`：是普通文件、标记恰好一对的（你自己加了标准段）同样换成这一版的标准段、权限位不变，别的一个字不写。内容没变就不写。标准段和每轮系统规则里“主目录的规矩”的原文都在 `core/home.py` 的 `RULE_LINES`（按条存，每条分标准段、本机话题、外部话题三处的说法），两边都从它拼；每轮那段是 Prompt 缓存的前缀，`tests/test_home_repos.py` 冻结了它的摘要。标准段里点名的两个目录（脚本和交接说明的 `tasks/sessions`、复用工具的 `tasks/shared`）按这个部署 `home.json` 的脚本目录模板写（`core/home.py` 的 `standard_part`：模板里第一个变量之前的目录，和它旁边的 `shared`；如模板 `{home}/misc-tasks/sessions/…` 写成 `misc-tasks/sessions`、`misc-tasks/shared`），用默认模板或没有 `home.json` 时文字和摘要都不变。
- **`<状态目录>/home.json`**：话题产物目录和会话目录的模板（`runs_template`、`sessions_template`，变量 `{home} {date} {no} {slug} {topic8} {run}`）、`run_scope`（`topic_day` 同一话题同一天共用一个运行目录，`turn` 每轮一个）、`cache_env`（`true` 时 Harness 进程的 `TMPDIR`、`XDG_CACHE_HOME`、`PIP_CACHE_DIR`、`UV_CACHE_DIR`、`npm_config_cache` 指到运行目录的 `tmp/`、`cache/`，写不进就不设，不悄悄退回 `/tmp`）。有这个文件时话题规则里才写“本话题产物目录”；Covey 新建的主目录第一次启动时写默认值，接管的目录不写（产物放哪由它自己的 `AGENTS.md` 说）。网页上也能改这四项（设置操作 `home_config`，模板先校验，接管的目录点了才新建这个文件，见 [web.md 数据约定 v52](web.md#数据约定-v52主目录块与主目录的文件)）；主目录的 AGENTS.md 和 `.ignore` 也能在网页上直接改，每次保存前比内容哈希、接管的目录先存快照到 `<状态目录>/home-files/`。
- **常用路径** `<状态目录>/repos.json`（`core/repomap.py`，唯一来源）：每一条的名字、路径、类型（`kind`：`git` 是仓库，没写的旧条目也是；`dir` 是没有 `.git` 的普通目录，比如放脚本的目录，只能原地改）、在哪台机器（本机的写绝对路径；[设备](#多设备)上的写 `别名:/绝对路径`，`device` 是别名，只能原地改，本机从不碰它）、用途、状态（`active`；`readonly`、`frozen` 不能改）、写入方式（`worktree` 按话题建 worktree，`inplace` 原地改；Covey 新建的主目录默认 `inplace`，接管的默认 `worktree`）、默认分支、规范文件（目录可以是 `README.md`：网页加目录时，它没有 `AGENTS.md`、`CLAUDE.md` 但有 `README.md` 就记它）。设备上的条目，不认它的旧版本（回滚一档）读不到也不误用：它的路径不以 `/` 开头，旧版本当它是“读不懂的条目”原样写回。第一次启动从旧的工作区列表（`workspace-config.json`，用途取 `main-thread.json` 的 `workspace_notes`，写着“冻结”的记成 `frozen`）和主目录下一层的 git 仓库（`.git` 是目录的；`.git` 是文件的是 worktree，不列）生成，旧文件保留。之后常用路径只在用户说了才变：话题里用户明说要记住、改用途或状态、去掉一个路径（`covey repo add|set|remove`，下面一条）、对管家说（`repos_edit`）、点答案卡上的「记下」或待审核里的「采纳」、网页设置里的「工作空间」里改。话题读过、写过而常用路径里没有的仓库，一轮结束时只记进观测账本 `<状态目录>/path-observations.json`（`core/path_ledger.py`：每个路径见过的话题（至多 8 个）、最近一次、读写和被你提到几次、类型、最后一次的任务；至多 200 条，60 天没再见到的下次写时去掉），不进常用路径（以前写过就补进来，话题的草稿和夹具也进去了）。话题用到常用路径里还没写用途的仓库时（开着记忆、能用本机文件的话题），这一轮的仓库段点出这些仓库，请它读过之后在检查点按固定格式交一句：`repo_purposes`，`[{"path": "<仓库绝对路径>", "note": "一句话，至多 60 字，只写它是做什么的"}]`（`app/turns/repos_turn.py` 的 `REPO_NOTE_RULE`）；一轮结束时 Bridge 只收这个话题用到的、常用路径里没写用途的本机仓库（写 worktree 的路径也记到仓库上），正文压成一行、至多 200 字，像密钥的不收，记进观测账本的 `purposes`（`app/launch/path_notes.py` 的 `purposes`）；整理记忆提「补用途」时先用这一句，没有才从 README 取，你采纳了才写进常用路径；一个仓库有了这一句，后面的轮次就不再请话题写。账本不收主目录本身和它的上级、数据根、主目录的运行和会话目录根（按 `home.json` 的两个模板算，Covey 新建的主目录是 `tasks/runs`、`tasks/sessions`，`core/topic_repos.py` 的 `skip_roots`）、worktree、`/tmp` 这类临时目录、`exclude` 里的、已登记的（和它下面的）和你说过「不用」的（`core/path_memory.py` 的 `eligible`）。常用路径还是空的时，一轮结束后你提到或话题用到一个这样的项目，答案卡底部多一行“发现新仓库 foo，要记进记忆里的常用路径吗？”和「记下」「不用」（不发问题卡；一个部署一共至多 2 次，同一路径只提一次；「不用」记进账本的忽略名单，以后不提也不推）。每天的[整理记忆](butler.md#记忆)顺带看一眼：账本里 2 个以上话题用过或写过的、登记了却没写用途而它的说明文件写了一句的、目录已经不在或 60 天没话题用（也不是 60 天内刚加）的，各至多 5 条进待审核，你「采纳」才改，设备上的条目不看、不加设备、不改可写。没写用途时补的那一句取自目录顶层的 `README.md`（`# 名字：一句话` 标题的后半句，或第一段的第一句），再是 `AGENTS.md`、`CLAUDE.md` 里说“这个仓库是……”的一句（每个至多读 4 KB，不读别的文件，像密钥的一行不取，没有就空着，`core/path_memory.py` 的 `describe`）。`repos.md` 由它渲染、不要手改：Covey 新建的主目录放主目录里，文件头写这个主目录；接管的放 `<状态目录>/repos.md`，文件头不写主目录（换过主目录后新旧两个主目录的话题共用这一份，写了会被轮流改来改去；主目录在每轮规则里已有）；表里每条写设备（本机或别名）和类型（仓库或目录），多设备开着时末尾再列「常用设备」（别名、名字、用途、可写还是只读；没有 ssh 的写“只能看状况，不能执行”）。它是 Harness 按需读的文件，不在一轮开头的系统规则里，名单变了不影响 Prompt 缓存。常用路径只经 `core/repomap.py` 的 `update` 写（文件锁 `repos.json.lock`；新版本写的键和读不懂的条目原样保留，读不出来的文件不覆盖），设置页每次改完立刻重新渲染 `repos.md`。
- **环境变量**：每个 Harness 进程（本机的，设备上的不给）都有 `COVEY_HOME`（本话题的主目录：从主目录启动的话题是开工时的那个）、`COVEY_TOPIC`（话题 id）、`COVEY_STATE`（状态目录），`PATH` 最前面是 `<数据根>/bin`；任务目录沿用 `COVEY_TASK_DIR`。`<数据根>/bin/covey` 是转发壳（`covey repo …` 到 `bin/covey_repo.py`，`covey memory …` 到 `bin/covey_memory.py`，`covey device …` 到 `bin/covey_device.py`，见[设备通道](#设备通道)），安装和每次部署（`scripts/deploy_bridge.sh`）时写成指向新 release。同一个目录里还有 `rg`、`find`、`fd`、`du`、`tree`、`grep`、`ls` 的搜索垫片（不限深度地递归搜整个主目录时拒绝，其余原样执行真程序），和 `covey` 一起写，规则见 [Harness · 执行权限](harnesses.md#执行权限)。
- **`covey repo`**：`list`（常用路径，标出本话题用到的）、`use <名字|路径> [--write]`、`status`（本话题用到的仓库、目录、分支、没提交的改动）、`add <路径> [用途]`、`set <名字> <用途|可用|只读|冻结>`、`remove <名字>`、`prune-plan [--legacy <目录>]`，都可加 `--json`。`add`、`set`、`remove` 是用户明说要改常用路径时用的：当场核对（目录在不在、是不是别的仓库的 worktree、名字在不在常用路径里），写进本任务 `runs/<任务键>/repos.json` 的 `edits`（和 `use` 的 `requests` 分开，旧版本不当它是 `use`）；一轮结束、确认是用户自己这一轮的话（结束得好、他的话、他的私聊、不是代答话题）后，Bridge 才改常用路径（`app/launch/path_notes.py`、`core/path_memory.py`），答案卡底部一行回执“已记下常用路径：foo（推荐服务）”，带「不对」（这条没被改过就撤销）和开了网页时的「去工作空间」（`/settings/workspace?path=foo`）。仓库里的子目录记成这个仓库（至多往上 3 层找 `.git`）；设备上的路径写 `别名:/绝对路径`，那台设备要已在设备名单里，设备本身的可写、只读不在这里改。一轮至多 3 条。`use` 打印目录和它的规范文件开头（`AGENTS.md`/`CLAUDE.md`，或这一条记的规范文件，至多 4 KB），只写本任务的 `runs/<任务键>/repos.json`（`core/run_dir.py` 的 `REPOS`），一轮结束时 Bridge 把它并进话题记录。规范被截到 4 KB 时不算读过（`rules_cut`），话题里仍记“未读”。目录（`dir`）不建 worktree，`--write` 就是原地改（和 `inplace` 的仓库一样进 Codex 的可写根）。同时有别的话题在写同一个地方时（`core/occupancy.py` 的占用快照：运行中或排队的任务，按它的工作目录、话题记录里要改的仓库和这一轮还没并进话题记录的 `use --write` 记录认）：按话题建 worktree 的仓库 `--write` 照常建，输出末尾列出这些话题（T 号、运行中还是排队中、分支改了的前 5 个文件），以及这个仓库最近一天有提交、还没合进主干、话题已不在跑的分支，本话题 worktree 改到同一个文件时多一行【撞文件】，只提醒不拦；原地改的仓库、目录和设备上的路径，另一个运行中的话题这一轮正在原地写时（这一轮 `use --write` 过，或这一轮就是管家点名它改这里时开的那一轮；以前某一轮写过的不算）`--write` 默认拒绝、不登记（退出码 4，报对方 T 号），问过用户后加 `--force-concurrent` 照样登记，输出里写明对方也在改。分支改了哪些文件用本机 git 只读地看（`GIT_OPTIONAL_LOCKS=0`，每条至多 5 秒，结果留 30 秒）：落地时被 cherry-pick 进主干的提交（主干上有作者时间和标题都一样的提交）、和主干内容一样的文件不算。设备上的路径：打印它在哪台设备上、本机读不到；规范开头经设备端小程序的 `get` 取（至多 4 KB、8 秒，多设备没开或连不上时写明没取到）；`--write` 只登记（话题记录里那一条带 `device`，本机的改动对比、可写根都不算它），设备是只读（`access: read`）时拒绝。
- **worktree**：`use --write` 在 `<数据根>/worktrees/T<号>-<话题 id 前 8 位>/<仓库>/` 建或复用本话题的 worktree，分支 `topic/T<号>-<id8>`，从远端主干开（`git fetch` 至多 20 秒，取不到用本地主干），同一话题同一仓库加锁，不会建两次；`git worktree add` 中途失败时删掉它刚建的分支。基线提交（`base_oid`）记进 `repos.json`，这一轮的改动对比从它算。`inplace` 的仓库不建 worktree，直接在仓库里改；`readonly`、`frozen` 的仓库 `--write` 被拒。
- **只读用仓库**：不带 `--write` 的 `use` 不读原仓库目录（它可能落后主干几十个提交），而是先 `git fetch`，在 `<数据根>/worktrees/_read/<仓库>/<提交前 12 位>/` 建或复用 `origin/<主干>` 的 detached 只读 worktree，打印它的路径、提交号和提交时间，规范开头也从它取；同一提交各话题共用。fetch 没成功时用本机上次取到的 `origin/<主干>`，写明“可能落后，未能确认是最新主干”；建不了（如 Codex 只读沙箱里还没有这个提交的只读 worktree）时读仓库目录本身，同样写明。没有 `origin` 的仓库和 `inplace` 的仓库照旧读仓库目录。话题记录里只读条目带这个 worktree，每轮的仓库清单写出它的提交号和时间；本话题已在改的仓库，只读不会换掉它自己的 worktree。
- **每轮提示**：从主目录启动的话题，系统规则里是主目录、常用路径文件 `repos.md` 的位置和主目录的规矩（话题内不变，能命中缓存）；每轮在消息末尾列本话题用到的仓库和规范读没读（`app/turns/repos_turn.py`）：派活时点名的、`covey repo use` 过的、写过的；只读过的照旧记在话题记录里，但不列（工作区要点按同样的口径找相关话题，`core/topic_repos.py` 的 `works_with`）。外部话题（`local: false`）的系统规则只有产物目录和外部版的规矩（[管家 · 外部话题](butler.md#外部话题)）。管家或负责人点名要改（`write`）的仓库，第一轮就把规范开头（至多 4 KB）放进消息，只读的只列一行路径和规范读没读；某一轮改了一个仓库却没读它的规范，下一轮也放。放进去的是全文才算读过；只放了开头的仍记“未读”，不会每轮重放，之后写了它却还没读，下一轮再放；改到了原仓库目录（不是本话题的 worktree），下一轮提醒改用 worktree。之前开的话题不列仓库清单，但后两条照样有（它自己 `workdir` 所在的仓库除外：那是它原来的工作方式）。一轮的结果发出之前，Bridge 把它用到的仓库并进话题记录，下一轮读得到。
- **改动对比**：一轮开始前对话题要写的每个仓库（它的 worktree，或原地改的仓库；worktree 还没建的不拍原仓库目录）各拍一次快照；这一轮中途新建的 worktree 从它的 `base_oid` 算（复用的不算，之前留下的改动不归这一轮）；写过却没有基线的仓库只列文件名，不出 git diff（`core/diff.py`）。别的话题的 worktree 不会记成本话题的。
- **Codex 的沙箱**：`workspace-write` 时可写根除检查点目录外，还有本任务的运行目录、话题产物目录（配置了主目录产物模板且落在工作目录外时，开轮前先建好）、`<数据根>/worktrees/T<号>-<id8>`（开轮前先建好）和本话题要写的每个仓库的 `.git`（原地改的仓库和目录连它本身）。可写根在一轮开头定下：这一轮才用 `covey repo use --write` 声明的仓库，下一轮才进可写根，命令会这样提示。`danger-full-access` 不受影响。数据根在主目录里面时，worktree 本来就在 Codex 能写的范围里。
- **清理**：只读 worktree 每个用到它的话题每轮结束时续期（旁边的 `<提交前 12 位>.used`）；`use` 建新的只读 worktree 时，同一仓库一天没被用过、干净的只读 worktree 用 `git worktree remove`（不加 `--force`）删掉，有改动或未跟踪文件的留着。被删了的，话题的仓库清单会提示重跑 `covey repo use`。按话题分目录的写 worktree 不自动删：话题结束超过一天的，晚间汇总里有一节“话题 worktree”带「清掉」，网页设置的「工作空间」里也能点名删，都不加 `--force`、不删分支（[使用参考 · 早晚汇总](reference.md#早晚汇总)）。`covey repo prune-plan [--legacy <目录>]` 只读，列出每个 worktree 干不干净、合没合进主干、多久没动，以及清理用的命令（干净、已合入、一天没动的才给），不执行。
- 记忆的同义词表 `<状态目录>/memory/synonyms.json` 可选，和核心自带的通用表合并。

### 图解

话题讲一个机制怎么运作、一个参数怎么影响结果时，在回答里放一张图解；多档的（比如 batch size 1、32、128、512）在飞书卡片上点按钮换图，网页工作台上也能切换。默认开启，写法和样式见 `covey figure guide`（`covey/assets/figure/guide.md`），解析在 `core/rich_md.py`，卡片在 `cards/rich_body.py`，换图在 `app/clicks/figure_flip.py`。

- **要什么**：有 Playwright 的 Python（`COVEY_PLAYWRIGHT_PYTHON`，不设用 `<数据根>/proxy-web/venv/bin/python`，就是代答、扫码补齐用的那个）和中文字体：系统字体里有就行，没有就把一个中文字体文件（ttf、otf、ttc，如 Noto Sans SC）放进 `<数据根>/fonts/`，出图时用自带的 fontconfig 文件（`<数据根>/fonts/.fontconfig/`）把它加进来。两样缺一样时命令退出 2 并说缺什么，模型改用文字。
- **出图**：`covey figure render <片段.html> --caption … [--vary 名字=值1,值2,… --default 值] [--theme light|dark]`。每档一张 PNG（宽 320px、3 倍像素）放在片段旁边，打印要放进回答的 figure 块。页面挂在一个不联网的地址下，除页面本身外的请求（别的网站、本机文件）都拒掉，域名一律解析不了、连 IP 也只能走一个不存在的代理（WebSocket 不走请求拦截）；一页 15 秒、整次（30 + 20×档数）秒出不来就停掉整个进程组。
- **只传它出的图**：出图成功后每张 PNG 旁边写一个隐藏的校验文件（`.<文件名>.figure`，内容是 PNG 的 sha256，`core/figure.py` 的 `made`）；图解里只有校验对得上的本地图会被上传到飞书和网页，别的文件、改过的图都不传，那一档不画。这样图解不会成为把机器上任意文件发出去的口子（正文里普通的图片链接照旧）。
- **发出去**：发卡前把每档的本地图上传换成图片 key（`feishu/outgoing_images.py` 的 `figure_images`，任务卡、单独的回答卡、私聊顶层的回带卡三条路都过它；保存的原文不改，重投重新上传）；一档传不上就少画那一档，全没传上只留说明。多档的卡带换图按钮、可更新，发出后记进 `<state>/fold-cards/`（`app/kept_cards.py`，维护按临时目录清理），点按钮整卡改写成那一档的图；记录不在了（旧卡、过了清理天数）按钮点了不变。

### 智能 UI

已停止向模型默认注入 `covey ui` 提示词，常规对比、数据图与排查表改由[图解](#图解)的结构化 JSON 原生视图承载；历史消息里已有的围栏 ```` ```ui ```` 交互界面照常只读展示（网页工作台、飞书卡片与分享降级均保留解析与渲染能力）。规格和表达式校验在 `core/ui_spec.py`（网页端 `web/client/src/cv/uiSpec.ts` 共用同一份样例），飞书卡片渲染在 `cards/ui_card.py`，回调重算在 `app/clicks/ui_input.py`。

- **校验与安全**：模型写完 JSON 先跑 `covey ui check <界面.json>` 检查，通过后打印单行 JSON 围栏块和按默认值算出的指标。两端都不执行 `eval` 和模型 HTML，只允许受限表达式（数字/字符串/布尔、输入 ID 和常量、算术比较逻辑、受限数学函数；`pow` 指数不超过 1000、`round`/`fixed` 小数位数不超过 12）；整块上限 24 KB、120 个组件、8 层嵌套、20 个输入，校验不通过整块退成普通代码块。
- **飞书卡片与网页**：飞书上按输入选项数画成按钮行（最多 6 项）或可点折叠行（滑块按步长离散最多 20 档，避开 iOS 下拉框限制），图表画成 VChart；发出后连同规格记进 `<state>/fold-cards/`（`app/kept_cards.py`，带输入的回答卡同时登记进回答卡记录，和产物、记忆行共享同一份卡面），点选后重算并整卡替换该块。网页工作台在数据约定 v67 起用原生组件在浏览器就地实时重算（[web.md 数据约定 v67](web.md#数据约定-v67智能-ui)）。

### 仓库出口检查

话题写进别的仓库的东西是给那个仓库里的其他人看的。这项检查看话题写进非 Covey 仓库的内容里有没有混进 Covey 自己的说法，分两层：每一轮结束、结果发出之前查这一轮写了什么，只提示（默认开启，`core/repo_check.py`）；`git commit` 之前查这次要提交什么，查到就不提交（仅开发自用，默认关闭，通过 `COVEY_REPO_GUARD=1` 显式开启，`core/git_guard.py`）。两层用同一套规则（`core/repo_words.py`），都不改写内容。

- **认哪些**：只收很少有别的意思的几类。任何文件和提交说明里：对使用者的旧称呼后面紧跟日期，或“答、定、批准、批复、同意、点头、授权、要求、拍板”；部署授权的凭证号（`凭证 A12`）；`[Bridge 说明`、`[Bridge 唤醒`。文档（`.md`、`.markdown`、`.mdx`、`.rst`、`.txt`、`.adoc` 和 `README` 这类）和提交说明里：记忆里有的短码。文档和提交说明的标题里：话题号（`T123`，小于话题计数才算；提交末尾的 `Covey-Topic:` 行就是写它的地方，不算）。文档里：这台机器上的绝对路径（`/mnt/<x>/…`、`/home/<x>/…`，`/mnt/<x>`、`/home/<x>` 在本机存在才算）。
- **不看哪些**：Covey 自己的仓库（名字是 `covey`、`covey-internal`，worktree 按它原仓库目录的名字算，或根目录里有 `covey/core/diff.py` 的）。引用别人原话的地方：代码块（围栏）、`>` 开头的行、文档里一行中间 ` > ` 之后的部分（`- 日期「问题」 > 原话` 这种逐条摘录），以及 “”「」『』 里的字（套着的也算；没合上的算到行尾）。记录类文件（`.jsonl`、`.ndjson`、`.csv`、`.tsv`、`.log`，原始语料、导出数据），以及仓库在 `.gitattributes` 里标了 `linguist-generated` 或 `linguist-vendored` 的文件（生成的、别处搬来的）：要让检查跳过某个目录，在那个仓库里加一行如 `raw/** linguist-generated`。
- **一轮结束时的提示**：看这一轮改动对比里的仓库（见上一节的「改动对比」），只算这一轮自己写的：还没提交的新增行，和这一轮在这个检出里提交的（`HEAD` 的 reflog 里快照之后的 `commit`、`rebase (pick)`、`cherry-pick` 这类，`core/diff.py` 的 `own_commits`；新增行用 `git blame` 认出处，`line_commits`）。`pull`、`merge`、`rebase` 到主干时带进来的别人的提交不算，哪怕是刚推上去的。提交说明也一样，只看这一轮自己的提交（最新 50 个，不含合并提交）。同一个仓库、同一个文件（或提交说明）、同一行字，14 天内日志里已经有了的不再报（rebase 会把这一轮之前的提交重放一遍）。reflog 读不出来时退回旧做法：改动对比里的新增行都算，提交只看快照之后提交的。
- **查到以后**：这一轮的答案卡底部多一行「仓库检查」，写哪个仓库、几处、前 3 处的位置和类型（结果写在任务卡上时接在改动摘要后面；记进这一轮的 `diff.json`，重新投递也带着）；每处一行记进 `<状态目录>/repo-checks.jsonl`（时间、话题、任务、仓库、位置、文件、类型和那一行的前 160 字，超过 4 MiB 换到 `repo-checks.jsonl.1`），`bridge.log` 记一行 `repo check`；同一行放进这个话题下一轮提示词的末尾（话题记录的 `repo_checks`，每轮结束时换成这一轮的结果，没查到就清掉），请它确实写进去了的就改掉，误报不用管。
- **提交前拦（开发机按需开启）**：`<数据根>/bin/git` 是 Covey 的 git 垫片（`core/home.py` 的 `GIT_SHIM_TEXT`，和搜索垫片一样每次部署写一遍、在每个本机 Harness 进程的 `PATH` 最前面；`bin` 里已有不是 Covey 写的 `git` 不覆盖）。没设 `COVEY_REPO_GUARD=1`、不是 Harness 进程（没有 `COVEY_HOME`）、不是 `git commit` 时，它在 sh 里直接转给真的 git。开着时先查这次要提交的新增行（`git diff --cached`；带 `-a` 或路径时是 `git diff HEAD` 的那些）和 `-m`、`-F <文件>` 给的提交说明；合并提交和 `-p` 交互提交只查说明。查到就在标准错误输出列出位置、类型和那一行，写明该怎么改，退出码 1，不提交；查的过程出错一律放行。确实是误报（逐字引用的原话、示例）时，那一条命令前加 `COVEY_REPO_GUARD_SKIP=1` 跳过。
- **已知限制**：文件里的新增行仍按改动对比找，提交出处靠 `git blame`，被改写过的行（冲突解决、整行替换）算到改写它的那次提交；飞书回复本身不在这里查，也不替换。

### 多设备

让话题能去另一台机器（Linux，经 ssh）上看和干活：话题仍从主目录启动，用 `covey device` 在设备上跑命令、取放文件（旧版开在设备上的话题还能续接）。设备上能跑 Claude Code、Codex 和 Antigravity；默认开启，在 `devices.json` 或网页「工作空间」里配上设备即生效。结构、连接、离线恢复和文件进出见[架构 · 设备](architecture.md#设备多设备默认关)，Harness 在设备上的差别见[Harness 说明](harnesses.md#在设备上运行)。

**配置**：在网页「工作空间」里添加远端设备，或直接写 `devices.json`（`$COVEY_DATA_HOME/devices.json`，或 `COVEY_DEVICES_FILE` 指的文件），改完文件重启。设备要能从 Bridge 所在的机器免密 ssh 过去，而且 `known_hosts` 里已经有它的主机密钥（先手动 `ssh` 一次）：Covey 从不问密码。

```json
{"schema": 1,
 "defaults": {"patience_minutes": 15, "waiting_patience_hours": 6, "connect_seconds": 5},
 "devices": {
   "gpu1": {"title": "GPU 1", "ssh": {"host": "gpu1", "options": ["-p", "2222"]},
            "harnesses": ["claude", "codex"], "env": {"HTTPS_PROXY": "http://proxy.example:3128"}}
 }}
```

| 字段 | 含义 |
| --- | --- |
| `schema` | 必填，现在是 `1`。写错的字段名、多出来的字段都会报错，不会悄悄忽略 |
| `defaults` | `patience_minutes`（断线多久后这一轮按中断处理，默认 15，1 到 1440）、`waiting_patience_hours`（Agent 在等你回答时放宽到多久，默认 6，1 到 168）、`connect_seconds`（ssh 连接超时，默认 5，1 到 60） |
| 设备的 `patience_minutes`、`waiting_patience_hours` | 可选，只改这台的耐心值（范围同 `defaults`） |
| `control_dir` | ssh 主连接套接字放的本地目录：绝对路径，不放网络盘，最长 41 字节（Unix 套接字路径有长度上限，太长时配置报错）。不写用 `/tmp/covey-ssh-<uid>` |
| 设备别名 | `devices` 的键，`[a-z][a-z0-9-]{0,23}`。工作区写成 `别名:路径`，例如 `gpu1:/home/me/proj`、`gpu1:~/work`（`~` 是设备上的家目录） |
| `title` | 卡片上显示的名字，默认就是别名 |
| `home` | 可选，设备上的主目录：`/` 开头的绝对路径，或 `~`、`~/…`（`~` 是设备上的家目录，不在 Bridge 这边展开）。不写时照旧 |
| `access`、`note` | 可选，`access` 是 `write`（可写）或 `read`（只读），`note` 是一行用途（至多 60 字，进 `repos.md` 的「常用设备」表）。网页设置里的「工作空间」写它们，新加的设备是 `read`。常用路径在只读设备上的条目 `covey repo use --write` 被拒；`covey device` 在只读设备上只能看，见[设备通道](#设备通道) |
| `ssh` | 可选。不写的机器只能看状况、不能执行（只装了监控节点、Bridge ssh 不过去的机器）：它出现在名单和网页里，开话题、目录浏览、自检都不认它 |
| `ssh.host` | `~/.ssh/config` 里的别名或 `user@host`。不能有空格，不能以 `-` 开头 |
| `ssh.options` | 追加的 ssh 参数（`-J` 跳板、`-p`、`-i` 等）。Covey 自己的选项排在前面，这里改不掉它们 |
| `ssh.python` | 设备上的解释器，默认 `python3`（3.9 起） |
| `harnesses` | 这台设备上要用的 Harness：`claude`、`codex`、`agy` 的子集（`core/roster.py` 里 `devices` 为真的，扩展的 Harness 也看这一列），不写时是 `claude`、`codex`。`dsh` 不能写，配置报错时点名（原因见 [Harness 说明](harnesses.md#在设备上运行)） |
| `env` | 只写要覆盖设备环境档案的变量（比如这台机器出网要的代理）。值里不能带 `user:密码@` |
| `login_shell` | `true` 时自检再用登录 shell 取一次环境变量（`.bashrc` 里设的代理）。默认 `false` |
| `spaces` | 谁可以用这台设备：`owner_private`（默认，用户私聊）、`personal_groups`、`team`（显式写才开）。代答群和没绑定的群永远不能用；`covey device` 也按它拦 |

**网页管理**（网页工作台设置里「工作空间」的「常用设备」，开着多设备或有监控节点就有；一台远端机器都没有时收成一行「＋ 添加远端设备」）：一台机器一行，`devices.json` 和监控节点（下一节）按别名并在一起：名字、用途、可写或只读、ssh 和 Bridge 上次经 ssh 连没连上（`<状态目录>/devices/<别名>/health.json`）、节点在不在线和最近一次样本（CPU、内存、磁盘画成三张监控图，近 1 小时或近 24 小时，读 `<状态目录>/nodes/<别名>/minutes/`）、最近一次体检。能添加（填了 ssh 先体检，过了才写进 `devices.json`，默认只读；不填 ssh 就是只看状况的机器）、改名字和用途和 ssh、切可写或只读、移除（只从 `devices.json` 去掉，`<状态目录>/devices/<别名>/` 的记录留着，同名的监控节点一起撤销）、体检、经 ssh 装监控节点。网页不收密码和私钥。`devices.json` 只经 `core/devices.py` 的 `update` 写：文件锁 `devices.json.lock`、整份校验后一次写回，没动到的键和条目原样保留，校验不过或读不出来时不写。**体检**是自检的前三步（ssh BatchMode 5 秒、推设备端小程序、`hello`），不查 Harness，结果记进 `profile.json` 的 `check`（`steps: 3`），设备原来的环境档案不动。在同一段的「常用路径」可以选一台设备、填它上面的绝对路径（或直接填 `别名:/绝对路径`）加常用路径：由那台设备查（至多 5 秒），有 `.git` 记成仓库，没有记成目录。

**用**：新话题已经不能开到设备上：启动卡和网页开新话题没有「执行设备」一项（已下线），旧卡上选了设备或设备工作区、管家和负责人开话题带 `别名:路径`，都当场拒绝，提示从主目录开、在话题里用 `covey device`（下面的[设备通道](#设备通道)）；换配置也只让已经在设备上的旧话题换到设备工作区。已经开在设备上的旧话题照旧续接，下面的字段、自检和限制对它们仍成立。以前的做法（目录浏览器里输入 `gpu1:/home/me/proj` 登记成设备工作区，开话题时选它）留作旧话题的记录，登记还能做，开话题时会被拒绝。

**自检**：`python3 -B bin/covey_devices.py --state-dir "$STATE_DIR" check gpu1`（`list` 只打印每台设备最近一次的结果），新加设备、改了 ssh 或代理设置后跑一次，见[运维 · 设备自检](operations.md#设备自检)。失败时写明是哪一步：连不上、没装、没登录、超时，或连不上模型服务（去哪里设 `HTTPS_PROXY`）。

**已知限制**：
- 只有 Linux 设备真机验证过；能上设备的是 Claude Code、Codex 和 Antigravity，dsh 不能。Antigravity 在设备上用设备自己的 Google 登录（没登录时这一轮当场拒绝），不能执行中补充（下一轮再说）。
- 设备上的话题没有回退、压缩和分叉（按钮不出现）。
- 管家自己的工作区不能是设备；以前开在设备工作区的专项，负责人留在 Bridge 本机，新话题从主目录开。不能用「独立 worktree」（管家设置是独立 worktree 时，设备话题出预选原目录的启动卡），换配置不生成旧模型的摘要。
- 任务卡和答案卡不显示改动摘要；产物只能是设备工作区里的文件（目录请打包）；回复里指向设备文件的 Markdown 图片不上传。
- 网页上设备的状态读的是最近一次自检的结果，不会自己去自检。

### 设备通道

主目录里的话题不搬到设备上，也能去设备上干活：Harness 留在 Bridge 这台机器上，从自己的 shell 调 `covey device`（`bin/covey_device.py`，经 `<数据根>/bin/covey` 转发，实现在 `core/device_cli.py` 和 `core/device_access.py`），命令在设备上跑、文件取回本机改。回退、压缩、Bridge 工具照常（Harness 没离开 Hub），设备上只要 Python 3.9 起和免密 ssh，不用装 Harness、不用登录。结构和护栏见[架构 · 设备通道](architecture.md#设备通道)，三家 Harness 的差别见 [Harness · 设备通道](harnesses.md#设备通道)。

**触发方式**：默认开启，在 `devices.json`（或网页「工作空间」）里配有远端设备即生效。没有配置任何设备时，一轮开始不写设备通道的文件、主目录段不加那句设备用法，结束时只看一眼本任务有没有 `devices.jsonl`（没有就什么都不做），提示词和原来一字不差。

```bash
covey device list                                              # 设备名单：能不能用、可写还是只读
covey device run gpu1 -- nvidia-smi                            # 一条命令（-- 后面原样是 argv，不经 shell）
covey device run gpu1 --dir ~/proj --timeout 600 -- make test  # 工作目录、最多等几秒（默认 120，最多 3600）
covey device run gpu1 -- sh -c 'cd ~/proj && git pull && make' # 要 shell 就自己写 sh -c，只有可写设备能跑
covey device ls gpu1 ~/proj                                    # 列目录
covey device stat gpu1 ~/proj/a.py ~/proj/b.py                 # 在不在、多大
covey device get gpu1 ~/proj/train.py                          # 取到本话题产物目录的 devices/gpu1/ 下
covey device put gpu1 ./train.py ~/proj/train.py               # 放回去（取回过的会核对没被改过）
covey device job start gpu1 --dir ~/proj -- python train.py    # 长任务，打印任务号 job-…
covey device job log gpu1 job-0123456789 [偏移]                # 按偏移补读输出，末尾给下一次的偏移
covey device job status gpu1 job-0123456789
covey device job stop gpu1 job-0123456789                      # 停整个进程组
```

- **谁能用哪台**（名单）：只认 `devices.json` 里带 `ssh` 的别名；没有 `ssh` 的只能看状况，`list` 里写明“不能执行”。设备的 `spaces` 决定哪些聊天能用：一轮开始时 Bridge 把这一轮聊天的空间（谁被服务照旧只经 `app/access.py`）写进 `runs/<任务键>/device-turn.json`，`covey device` 拿它和设备的 `spaces` 比；代答群和没开启的群什么都不能做。没有这个文件的任务（旧 release 起的任务进程）一律拒绝。不在任务里（终端里手动跑，没有 `COVEY_TASK_DIR`）按用户私聊算。
- **只读设备**（`access` 不是 `write`，网页新加的设备默认就是）：只能 `list`、`ls`、`stat`、`get` 和一条只读命令；`put`、`job` 和 `sh -c` 一律拒绝。只读命令是固定的一张表（`covey device --help` 列全）：`ls`、`cat`、`head`、`tail`（不带 `-f`）、`wc`、`stat`、`file`、`find`（要带 `-maxdepth`，不超过 4，不能 `-exec`、`-delete`）、`git status/log/diff/show/branch/rev-parse/ls-files/describe/blame/shortlog`（不能 `--output`，`branch` 只能列）、`ps`、`df`、`free`、`uptime`、`uname`、`nvidia-smi`（只能查）、`du`、`grep`、`rg`、`diff` 等，按 argv 跑、不经 shell。
- **只读的轮次**：专项负责人的轮（以及咨询轮、代答话题的轮）对所有设备都按只读设备处理，`get` 也只能取到本话题产物目录下。
- **钥匙和登录不出也不进**：`get`、`put` 不碰 `.ssh`、`.gnupg`、`.aws`、`.kube`、`.docker`、`.codex`、`.claude`、`.gemini`、`.git`、`.env*`、`auth.json`、`credentials.json`、`.netrc`、私钥和证书文件这类路径，只读命令的参数也不能指向它们。设备上的命令的环境从设备的环境档案加 `devices.json` 的 `env` 开始，Bridge 的 `LARK_*`、`FEISHU_*`、`COVEY_*` 和名字像令牌、密码、密钥的变量一律不给；ssh 客户端的环境也去掉这些。
- **`run`**：退出码就是设备上命令的；超时（设备端按进程组杀掉）退出 124；输出 stdout 和 stderr 合计至多 1 MiB，多了截断并在末尾写明。退出码非 0、超时、截断时 stderr 末尾多一行 `[covey device] …` 说明。危险命令见下一条。
- **一台设备同一时间只一个话题改**（`run` 和 `job start` 都管）：改动整台设备的命令（G4 的危险命令，加上装包或升级包、启动或重载服务、名字带 install、upgrade、deploy、restart、start、stop 的脚本如 `./install upgrade`、`bash scripts/upgrade.sh`，`make install`，`git pull`、`merge`、`rebase`、切分支，`supervisorctl`、`pm2` 的启停，`docker compose up`，`kubectl apply`），在另一个运行中话题这一轮 30 分钟内对同一台设备做过这类改动时直接拒绝（退出码 3），报对方 T 号和它做了什么，用户答应过的危险命令也一样。只读命令、`--dry-run` 这类只说不做的、只动自己文件的（单个 `rm`、`git checkout -- 文件`）照常。这类命令的审计行带 `change`，后来的话题据此判断。终端里不管。
- **危险命令要用户先答应**（G4，`run` 和 `job start` 都管）：删目录（`rm -r`、`find -delete`）、杀进程（`kill`、`pkill`、`killall`）、停或重启服务（`systemctl`、`launchctl`、`service` 的 stop、restart、disable 等）、关机重启、格式化或擦盘、删停容器（`docker rm/stop/kill/prune`、`compose down`）、`kubectl delete`、`git push --force`（含 `-f`、`--force-with-lease`、`+分支`、删远端分支）、`git reset --hard`、`git clean -f`、`git branch -D`、`crontab -r`、卸载或重装包，包在 `sudo`、`env`、`timeout`、`xargs`、`nohup` 里、写在 `sh -c '…'`、`bash -lc`、`eval`、`ssh 主机 '…'` 里的也算。命中就退出 3，提示先用问题卡问用户（检查点写 `requires_user` 和 `questions`，这道题给一个 `id`），用户同意后带 `--approved <那道题的 id>` 重跑（也可以写问题记录号或 `记录号-第几题`）。Bridge 核对这是本话题里用户本人答过的题：别的话题的、管家或负责人代答的、群成员答的、还没答的、只写了补充说明或点了不处理的、选了“不回答此题”的都不放行。放行时审计那行记下依据（`approved`），任务卡执行过程写“用户已同意（答案号）”。终端里（不在任务中）没有话题可核对，危险命令一律拒绝，要做就直接 ssh 过去。只读设备和只读轮先被只读规则拦下，带答案号也不行。`make clean`、自己写的脚本这类看不出里面做什么的命令不拦，照规则文字该问的仍要先问。
- **改设备上的文件**：`get` 到本机（默认 `<本话题产物目录>/devices/<别名>/<文件名>`，也可以给本机路径），用 Harness 自己的编辑工具改，再 `put` 回去。`put` 只给可写设备；设备上已经有这个文件时，只有本话题取回（或放过）它、而且它的 sha256 和那时一样才覆盖，变了就拒绝、让你重新 `get`；这个话题从没取回过的已有文件要加 `--write` 才整个覆盖。单个文件至多 64 MiB，权限沿用设备上原来的。
- **Codex 原生快路**：Codex 话题用过一台可写、装了和 Hub 同版 codex 的设备后，从下一轮起把它挂成 Codex 自己的执行环境，命令和改文件直接落在设备上（[Harness · Codex 原生快路](harnesses.md#codex-原生快路)）。不另加开关：和设备通道一起开着；设备上装同版的 codex CLI（不用登录），在网页设置「设备」页点一次体检（或 `bin/covey_devices.py check`）记下 `exec-server` 握手。挂过哪些设备记在话题的 `topic.json` 的 `device_envs`；话题不想再挂，删掉这个字段，或把设备切成只读。
- **长任务**（`job`）：交给设备端小程序守着（它自己的进程组，stdin 是 `/dev/null`，stdout 和 stderr 进任务的 journal），断线、`covey device` 退出、这一轮结束都不停；`job log` 从字节偏移补读，每次至多 1 MiB，末尾写下一次的偏移和是否已结束。用户点停止结束的一轮，会停掉这一轮起的 `job`；其他结束方式（做完、失败、中断）不停。
- **一轮结束时的清理**：`run` 带着这一轮的标记，设备记下它的进程组；`covey device` 被打断（比如 Harness 自己的命令超时杀了它）而设备上的命令还在跑的，一轮结束、答案发出后 Bridge 让设备按标记收割；设备当场连不上就登记进 `pending-reap.json`，后台每分钟重试（见[运维 · 设备通道的审计与收割](operations.md#设备通道的审计与收割)）。
- **审计**：每次调用（含被拒的）追加一行到 `runs/<任务键>/devices.jsonl`：时间、设备、操作、命令（遮掉像密钥的值，至多 400 字）、目录、退出码、字节数、耗时。一轮结束时 Bridge 把它并进话题记录 `topic.json` 的 `devices`（每台设备一条：首末次时间、次数、各操作次数、起过的任务号、取回或放过的文件的 sha256），任务卡的执行过程里多一条「设备」，列最近 12 次调用（「gpu1：run `make test`，退出 0（3.2 秒）」）。
- **每轮提示**：本机话题的主目录段多一句固定的话（“要用别的设备：设备和设备上的目录在常用路径末尾，用 covey device……只读设备只能看，不能改。”），设备名单本身在 `repos.md` 末尾的「常用设备」表里按需读，名单变了系统规则不变，缓存不破。外部话题（`local: false`）不加这一句、不提设备；用户点名要用时命令照样能用，护栏一样。
- **退出码**：`run` 是设备上命令的（超时 124）；3 被护栏拦下（原因在 stderr 的 `[covey device]` 行，给模型看的中文）；4 设备没有答复或出错；2 命令行写错。加 `--json` 打一个 JSON 对象。
- **只读轮的设备工具**：shell 够不着 `covey device` 的只读轮（Codex 的只读沙箱；Antigravity、Claude Code 的负责人轮没有 shell）改用 `bridge_workspace` 服务里的 `device_list`、`device_ls`、`device_stat`、`device_get`，护栏和审计同上，由 Bridge 自己挂（不用另配）；外部话题、没有这一轮聊天能用的设备时不挂，见 [Harness · 设备通道](harnesses.md#设备通道)。
- **已知限制**：设备上不建 worktree、不做改动对比；文件目录不能整个 `get`（先在设备上打包）；只读轮的工具只能看（列目录、查属性、读文本或取回），跑只读命令（`nvidia-smi`、`ps`、`git log`）还得用有 shell 的轮次。

### 节点与机器状况

设了 `COVEY_NODE_LISTEN` 才有：每台机器（本机和加进来的设备）上一个常驻的节点，每 10 秒报一次 CPU、内存、盘、GPU 和占用最多的进程，出事时发告警卡。结构、连接协议和记录见[架构 · 节点](architecture.md#节点默认关)。

- **监听**：`COVEY_NODE_LISTEN='[::]:$RESERVED_PORT'`（`[::]:端口`、`IPv4:端口` 或只写端口；`$名字`、`${名字}` 每次启动时从环境里取值，平台按机器分配端口时用单引号原样存进清单）。节点主动连这个端口（TLS，Hub 自签证书，节点按证书指纹认 Hub），设备上不开端口。设备连不到 Hub 推算的地址时用 `COVEY_NODE_ADDRESS=主机:端口` 指定。
- **本机**：开了就有一个本机节点（显示为“本机”），由 Bridge 每分钟确认在跑、没在跑就拉起；它独立于 Bridge 运行，样本先写本地盘（`~/.covey/node/data/`，最多 256 MiB、7 天）。
- **加设备**：在网页设置「工作空间」的本机与设备里填设备的 ssh 地址，Hub 经 ssh 登上去装好节点、写自启并连上来（一次性口令，30 分钟有效）。Hub 连不上 ssh 的设备没有别的加法：一行命令的口令会进网页的数据库，不在网页上给，飞书设置卡下线后也不再有。
- **告警**：内存工作集到上限的 90% 持续 1 分钟、发生 OOM、盘用到 90%、试写数据根失败、设备 10 分钟没消息。能对上任务的内存告警发到那个话题，其余发到私聊；恢复后原卡改成“已恢复”；每小时最多 6 张。开着时[内存看门狗](operations.md#内存看门狗)的“容器匿名内存”告警不再发（同一件事不收两张卡），它杀失控搜索进程的告警照发。
- **移除**：在网页设置「工作空间」里移除，节点下次连上来（或在线时立刻）删掉自启和 `~/.covey/node/` 后退出。

### 飞书 SDK 与直连

服务的 Python 环境装有 `lark-oapi` 且使用显式命名的 profile 时，Covey 自动启用飞书 SDK 传输（`feishu/sdk.py` 的 `available()`）：不需要额外开关，没装 `lark-oapi` 时自动走 lark-cli。`./install` 安装或重跑时会尽力通过 pip 补装 `lark-oapi`（装进用户目录或服务所在虚拟环境），装不上则照旧走 lark-cli、不影响使用，最后几行会说明怎么补装（`python3 -m pip install '.[feishu-sdk]'`）。

- **卡片与消息 SDK**：CardKit 卡片接口、消息的发送和回复、读消息详情都用常驻的 `lark-oapi` 客户端；上传文件和图片、转发话题等只有 lark-cli 做得了的仍走 lark-cli（见[投递、重投与 outbox](architecture.md#投递重投与-outbox)）。应用密钥只在内存里读取；请求发出前取不到凭据时自动退回 CLI（日志 `CardKit SDK unavailable locally; using CLI`），请求已发出后不换传输重发。
- **事件长连接 SDK**：Bridge 不起 lark-cli 的事件消费者，用一个 `lark_oapi` WebSocket 长连接收四类事件（消息、卡片点击、机器人菜单、已读回执），卡片点击在应答里立刻回 toast“收到”。Bridge 重启时在核对完身份后就连上，启动恢复期间的点击和消息先收下，恢复做完再处理；收下的事件处理完之前落盘在状态目录的 `event-spool/`，重启或崩溃时还没处理的下次启动补处理（消息 24 小时内、点击 10 分钟内、菜单 2 分钟内的），不重复建任务。同一个应用只能有一个事件长连接，因此不能在别处再跑同一个应用的 `lark-cli event consume`。细节见[事件长连接走 SDK](architecture.md#事件长连接走-sdk默认关)。
- `COVEY_FEISHU_DIRECT`：默认直连飞书开放平台，`0`（也认 `false`、`no`、`off`）时走环境里的代理。直连时 Bridge 启动先试一次连 `open.feishu.cn:443`（lark 品牌是 `open.larksuite.com`），连得上就把它加进本进程的 `no_proxy`、`NO_PROXY`，之后的子进程都继承，日志 `Feishu direct: lark-cli reaches open.feishu.cn without the proxy`；连不上记 `Feishu direct unavailable (<异常类型>); lark-cli keeps the proxy`，环境不动。事件长连接的主机不在其中，仍走代理。

### 其他

- `--health-timeout`：`launch` 的参数，默认 120 秒，0 关闭。Bridge 本地健康接口连续这么久没有响应就替换进程。bootstrap 不传它，所以经 bootstrap 注册的都是 120。
- `COVEY_PRIVACY_DENYLIST`（只给 `scripts/privacy_check.py` 读，Bridge 本身不读）：指向仓库外的文本文件，每行一个公司域名或内部名词，隐私检查按它查；不设就只查通用规则，扩展里放有一份，见[隐私检查](testing.md#隐私检查)。

## 环境变量与选项一览

**命名**：设置的名字是 `COVEY_<X>`，旧名 `LARK_BRIDGE_<X>` 照常生效，不用改任何配置（`covey/core/env.py` 的 `get` 先读新名；只设了旧名时 stderr 记一行弃用）。下表只写新名，每一行的旧名就是把 `COVEY_` 换成 `LARK_BRIDGE_`；管家改名时连名字一起改了的几个变量在行里注明旧名，读取顺序是 `COVEY_<新>`、`COVEY_MAIN_<旧>`、`LARK_BRIDGE_MAIN_<旧>`（`core/env.py` 的 `RENAMED`）。改名之后才有的参数（`core/env.py` 的 `BORN_NEW`）没有旧名。`LARK_<HARNESS>_BRIDGE_*` 这类 Harness 自己的前缀不变。服务清单为什么还存旧名、子进程拿到哪些写法，见[已下线的功能与旧配置 · 环境变量的旧名](compat.md#环境变量的旧名)。

代码在 `covey/` 和 `bin/` 里读的每个环境变量和命令行参数都列在这里，`tests/test_structure.py` 的 `InventoryTest` 核对：代码读了就要有一行，行里写出读它的文件；表里写了的代码也要读。所有非系统环境变量同时受 `tests/golden/concepts.json` 的 `env_categories` 永久分类白名单约束（`deploy`、`credentials_ref`、`internal_runtime`、`compat_migrate`、`dev_only` 以及只减不增的 `legacy_test_only`）。不列 `HOME`、`PATH`、`PYTHONPATH`、`XDG_CONFIG_HOME`、`NO_PROXY`/`no_proxy` 这类系统变量。不再读取的环境变量不在表里，只有两个权限变量还为拦截而读（见[不再读取的变量](legacy.md#不再读取的变量)）。

| 环境变量 | 谁读 | 默认 | 弃用 |
| --- | --- | --- | --- |
| `COVEY_DATA_HOME` | `core/paths.py`、`app/unified.py`（插件数据根）、`core/app_manifest.py`（`plugin_paths_for`：留下的插件目录按它分开记）、`service/doctor.py`（体检里自托管网页的数据根）、`service/web_selfhost.py`（`wanted`：自托管网页的数据放它下面的 `web/`）、`service/browser_host.py`（`wanted`：常驻浏览器在它下面的 `web-browser/`，Playwright 的解释器也按它找）、`core/devices.py`（找 `devices.json`）、`core/extensions.py`（找本部署启用、停用的扩展 `extensions/enabled`）、`service/manager.py`（`install_record`：换主目录时一起改的 `install.json` 在哪个数据根，读服务清单里的值） | 按 [数据目录](operations.md#数据目录) 推算 | 否 |
| `COVEY_WORKTREE_ROOT` | `core/paths.py`（`worktree_root`、`worktree_root_override`）、`core/workspaces.py`、`core/topic_repos.py`、`core/maintenance_rules.py` | `<数据根>/worktrees`；设了后话题 worktree 与只读镜像落到该目录（如大容量数据卷） | 否 |
| `COVEY_TMPDIR` | `core/paths.py`（`tmpdir`、`tmpdir_override`）、`service/manager.py`、`core/home.py`、`core/maintenance_rules.py` | `<状态目录>/tmp`；设了后服务与任务进程的 `TMPDIR`/`TMP`/`TEMP` 落到该本地目录并纳入维护清理 | 否 |
| `COVEY_SERVICE_ROOT` | `core/paths.py`、`core/maintenance_rules.py` | `<数据根>/bridge-services` | 否 |
| `COVEY_STATE_DIR`；`LARK_CLAUDE_BRIDGE_STATE_DIR`、`LARK_DSH_BRIDGE_STATE_DIR`、`COVEY_AGY_STATE_DIR`、`COVEY_ACP_STATE_DIR` | `app/harnesses.py`（只有默认 Harness 读，其余总用 Bridge 的 `--state-dir`） | `<数据根>/<Harness 的目录名>` | 否 |
| `COVEY_PROFILE` | `backends/codex/bridge.py`、`backends/dsh/bridge.py`、`backends/agy/bridge.py`、`backends/acp/bridge.py`（Bridge 的 `--profile`） | 空：lark-cli 的默认 profile | 否 |
| `COVEY_FEISHU_DIRECT` | `feishu/sdk.py` | 开：直连飞书，`0` 走代理 | 否 |
| `LARKSUITE_CLI_DATA_DIR` | `feishu/sdk.py`（找 lark-cli 的凭据） | `~/.local/share` | 否 |
| `COVEY_OUTGOING_MEDIA_DIRS` | `feishu/outgoing_images.py` | 空 | 否 |
| `COVEY_ACCEPT_CHATS` | `feishu/web_service.py`（验收页面，`accept_chats`） | 空：验收页面不打开、不操作任何会话。做真机验收时写验收用的会话标题，逗号分隔，设在起验收服务的那个进程的环境里 | 否 |
| `COVEY_FEISHU_WEB_HOST` | `feishu/web_client.py` | 扩展的 `web_tenant_domain`，没有时 `open.feishu.cn` | 否 |
| `PLAYWRIGHT_BROWSERS_PATH` | `core/browser_env.py`（定位与 `launch.json`，给验收、应用后台、安装器浏览器共用） | `<数据根>/browsers`（存在时），否则 `~/.cache/ms-playwright`（`./install` 设成 `<数据根>/browsers`） | 否 |
| `COVEY_BROWSER_EXECUTABLE` | `feishu/web_client.py`（`launch`）、`service/browser_host.py`（常驻浏览器起 Chromium）、`core/browser_env.py`、`service/browser_setup.py`、`core/figure.py`（`shoot`：图解出图用它） | 空：用 Playwright 下载的 Chromium；`./install` 发现机器上已有 Chrome/Chromium 时写进 `<数据根>/browsers/launch.json` | 否 |
| `COVEY_BROWSER_LIVE_PORT` | `service/browser_live.py`（`port_of`，常驻浏览器的直连实时通道） | 18766：直连实时通道只听的 127.0.0.1 端口（`0` 随便挑一个空闲的，测试用）；被占时这一档不能用、服务照常跑，见 [browser.md 直连实时通道](browser.md#直连实时通道) | 否 |
| `COVEY_PLAYWRIGHT_PYTHON` | `core/browser_env.py`（`playwright_python`：自动补齐和图解出图用的解释器） | `<数据根>/proxy-web/venv/bin/python` | 否 |
| `LD_LIBRARY_PATH` | `core/browser_env.py`、`service/browser_setup.py`（无 root 缺 Chromium 系统库时，把 `<数据根>/browsers/syslibs/` 下解出的库目录加在前面，只给浏览器进程） | 不动 | 否 |
| `TMPDIR` | `service/browser_setup.py`（监视浏览器下载有没有进展的临时目录；`./install` 设成 `<数据根>/tmp`） | `<数据根>/tmp` | 否 |
| `ANTHROPIC_BASE_URL`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_API_KEY` | `core/same_account.py`（只取摘要比对 Claude Code 自己的登录和模型网关是不是同一把密钥/账号，不存、不显示）；`backends/claude/turn_relay.py`（插件的轮次中继：这一轮环境里已有的地址优先当上游）；`service/manager.py`（在一轮的 shell 里拉起 Manager 时，指向本机的地址是那一轮自己的中继，连同旁边两把占位密钥都不带进 Manager） | 空 | 否 |
| `COVEY_CONSOLE_URL` | `app/panels/app_setup.py`（交给 `feishu/app_console.py` 的 `--console`） | `https://open.feishu.cn`（登录后跟着跳到租户的域名） | 否 |
| `COVEY_INVITE_URL` | `app/panels/strangers.py`（`invite_url`） | 扩展的 `invite_url`，都没有时空：别人私聊回的那句话不带链接；设了 http(s) 地址时末尾加“想要一个自己的：<地址>” | 否 |
| `COVEY_MAX_WORKERS` | `core/scheduler.py`（`worker_limit`：Bridge 起调度器时读一次） | 32：最多同时跑这么多个任务（每个话题一次一个），其中 2 个留给管家和专项负责人，写大于 0 的整数改它（最多 512） | 否 |
| `COVEY_EXTENSIONS` | `core/extensions.py` | 空：读仓库根和数据根的 `extensions/enabled`；设成空串表示一个都不要。逗号分隔的 Python 包名，见[扩展](architecture.md#扩展) | 否 |
| `COVEY_EXTENSION_PATH` | `core/extensions.py` | 空：仓库根的 `extensions/`。`os.pathsep` 分隔的目录，扩展包在这些目录里找 | 否 |
| `COVEY_HISTORY_CMD` | `core/knowledge.py`（`history_cmd`）、`core/butler.py`（`mcp_config`）、`core/butler_tool_specs.py`（`listed`：据此列 `history_search`）、`service/installer.py`（`history_command`：新服务没设时指向本机历史检索包装脚本 `<状态目录>/history/covey-history`，`--no-import` 不设） | 空：没有历史搜索；要绝对路径 | 否 |
| `COVEY_DEVICES_FILE` | `core/devices.py`（`config_path`） | 空：`<数据根>/devices.json` | 否 |
| `COVEY_NODE_LISTEN` | `core/nodes.py`（`enabled`、`listen_spec`） | 空：不启监控节点；设了就在这里等节点连上来（`[::]:端口`、`IPv4:端口` 或端口，`$变量` 取环境），见[节点与机器状况](#节点与机器状况) | 否 |
| `COVEY_NODE_ADDRESS` | `app/nodes/node_gateway.py`（`hub_address`） | 空：本机默认路由的 IPv6 地址加监听端口（没有 IPv6 时用完整主机名）；设备连不到这个地址时写成 `主机:端口` | 否 |
| `COVEY_NODE_AUTOSTART` | `core/node_agent.py`（`install_autostart`，设备上读） | 空：登录钩子、systemd 用户服务、launchd 有哪个装哪个；`hook`：只装登录钩子（测试用临时 HOME 时） | 否 |
| `XPC_SERVICE_NAME`、`INVOCATION_ID`、`SHELL` | `core/node_agent.py`（设备上读：前两个判断是否为 launchd/systemd 拉起，第三个用于判断 zsh 登录钩子） | 系统设的，不用配 | 否 |
| `COVEY_AGY_ACCOUNTS` | `backends/agy/accounts.py`（`config_path`） | 数据根的 `agy-accounts.json`；写了两个及以上的号才开 Antigravity 多账号，见 [quota.md Antigravity 多账号](quota.md#antigravity-多账号) | 否 |
| `COVEY_AGY_AUTO_COMPACT_TOKENS`、`AGY_CLI_AUTO_COMPACT_OVERRIDE` | `backends/agy/bridge.py`（`auto_compact_tokens`、`with_auto_compact_env`、`_turn_context`） | 400000：原生 Antigravity 模型的 `AGY_CLI_AUTO_COMPACT_OVERRIDE` 自动压缩阈值；设为 `0` 关闭注入；环境里已有 `AGY_CLI_AUTO_COMPACT_OVERRIDE` 时原样保留，也不影响统一网关模型自身的目录阈值 | 否 |
| `AGY_ACCOUNTS_DIR`、`AGY_CMD` | `backends/agy/account_homes.py`（终端命令 `agy-as` 的账号目录与 agy 路径） | `~/.agy-accounts`、`agy` | 否 |
| `COVEY_PROJECT_BUDGET` | `core/projects.py`（`token_limit`） | 空：没有上限；正整数：一个专项的 token 合计到了就停住（`state_reason` 是 `tokens`） | 否 |
| `COVEY_WEB_CONFIG` | `core/web_sync.py`（`load_config`、`enabled`：配了即启用网页工作台同步）、`core/web_backup.py`（`snapshot`）、`core/butler.py`（管家上下文）、`app/web/web_push_client.py`（`config_stamp`）、`core/delivery_pipeline.py`（`gather`：网页部署脚本的进度文件在配置旁边） | 空：不启网页同步。指向一个 JSON：`base_url`（`https://` 或本机回环）、`key_file`、`push_seconds`、`poll_seconds`、`direct` | 否 |
| `COVEY_WEB_SELFHOST_DIR` | `service/web_selfhost.py`（`spec`、`wanted`：配了即由 Manager 托管自托管网页进程）、`core/web_backup.py`（`snapshot`） | 空：不起自托管网页进程。自托管网页的构建产物目录（`dist-selfhost` 的绝对路径，里面有 `server/selfhost/main.js`） | 否 |
| `COVEY_WEB_SELFHOST_PORT` | `service/web_selfhost.py`（`port_of`） | 18650：自托管网页监听的本机端口（1 到 65535） | 否 |
| `COVEY_WEB_SELFHOST_PUBLIC` | `service/web_selfhost.py`（`public_problem`、`public_names`、`spec`、`check`） | 空：不开公网。一个或几个地址（IPv4、IPv6、域名，逗号分隔）：在回环 HTTP 外另开 HTTPS 监听，见[网页工作台 · 公网直连](web.md#公网直连自带-https) | 否 |
| `COVEY_WEB_SELFHOST_PUBLIC_PORT` | `service/web_selfhost.py`（`public_port_of`） | 18443：公网 HTTPS 端口（1 到 65535） | 否 |
| `COVEY_WEB_SELFHOST_BIND` | `service/web_selfhost.py`（`bind_of`） | `0.0.0.0`：公网 HTTPS 监听地址 | 否 |
| `COVEY_WEB_SELFHOST_TLS_CERT`、`COVEY_WEB_SELFHOST_TLS_KEY` | `service/web_selfhost.py`（`own_tls`、`spec`） | 空：用自动生成的自签证书（`<数据根>/web/tls/`）。两个都写绝对路径才用自己的证书，私钥权限要 600 | 否 |
| `COVEY_PROXY_PROFILE` | `app/proxy/proxy.py`、`feishu/docs.py` | 空：代答不可用；笔记飞书同步改探默认 profile | 否 |
| `COVEY_PROXY_GROUP_NAME` | `app/proxy/proxy.py` | `代答`：第一次开启代答时新建的群名 | 否 |
| `COVEY_LOCK_ROOT` | `core/file_lock.py`、`core/live_channel.py`（配了锁根即自动启用本机实时通道）、`core/lock_root.py`、`core/sqlite_cache.py`、`service/install.py`、`service/manager.py`、`service/doctor.py`、`backends/codex/appserver.py` | 不设：不用本机运行锁（见[本机运行锁](runtime-locks.md)）；设了后同机服务共用锁目录并自动启用本机实时通道 | 否 |
| `COVEY_ARTIFACT_UPLOAD` | `core/app_manifest.py`、`core/switches.py` | 0/空：关闭；设为 1 时开启大产物自动上传 | 否 |
| `COVEY_EXEC_TARGETS` | `core/exec_targets.py`、`core/switches.py`（`backends/agy/bridge.py`、`backends/claude/argv.py`、`backends/codex/remote_exec.py`） | 空：不启远端执行节点；填 `1` 或 JSON 配置路径后允许把工作区定向到远端节点执行（Antigravity、Claude Code、Codex 注入隔离 `win_exec` MCP 与本机守卫，Claude Code 远端禁用回退一步） | 否 |
| `COVEY_FEISHU_QUIET` | `core/placement.py`、`core/switches.py` | 0/空：正常推送飞书；设为 1 时仅在需要主人回应时推送飞书，其余留存在网页工作台 | 否 |
| `COVEY_SCHEDULED_TOPICS` | `core/scheduled_topics.py`、`core/switches.py` | 0/空：关闭定时话题；设为 1 时启用定时话题调度 | 否 |
| `COVEY_SIDE_QUIET` | `core/butler.py`、`core/lanes.py`、`core/switches.py` | 0/空：关闭主副线静默；设为 1 时副线专项在静默时段内不打扰飞书私聊顶层 | 否 |
| `COVEY_SIDE_QUIET_DAYS` | `core/lanes.py` | 默认 `1,2,3,4,5`：副线静默生效的星期几（1–7） | 否 |
| `COVEY_SIDE_QUIET_HOURS` | `core/lanes.py` | 默认 `09:30-18:30`：副线静默的时间段（HH:MM-HH:MM） | 否 |
| `COVEY_SIDE_QUIET_TZ` | `core/lanes.py` | 默认本机时区：副线静默计算所用 IANA 时区 | 否 |
| `COVEY_MANAGED` | `app/unified.py`、`app/launch/home_switch.py`、`core/lock_root.py` | Manager 启动 Bridge 时设成 `1`，不要手设 | 否 |
| `COVEY_REQUIRED_MOUNT` | `service/manager.py` | 开机守护设置，不要手设 | 否 |
| `COVEY_RUNNER_PYTHONPATH` | `app/turns/runner.py` | Bridge 交给任务进程，不要手设 | 否 |
| `COVEY_TASK_DIR` | `app/turns/leftovers.py`、`core/device_link.py`、`core/topic_repos.py`、`core/device_access.py`、`core/bg_cli.py`、`service/manager.py`（有它就是在一轮的 shell 里：拉起的 Manager 不带那一轮自己的标记和中继地址） | 任务进程给本轮命令设置，不要手设 | 否 |
| `COVEY_STATE` | `core/repomap.py`、`core/device_access.py`、`core/git_guard.py`、`core/bg_cli.py` | Bridge 给每个本机 Harness 进程设成状态目录，不要手设 | 否 |
| `COVEY_HOME` | `core/repomap.py`、`core/home_search.py` | Bridge 给每个本机 Harness 进程设成主目录，不要手设 | 否 |
| `COVEY_TOPIC` | `core/repomap.py`、`core/device_access.py`、`core/bg_cli.py` | Bridge 给每个本机 Harness 进程设成这一轮的话题 id，不要手设 | 否 |
| `COVEY_BUTLER_STATE`（旧名 COVEY_MAIN_STATE、LARK_BRIDGE_MAIN_STATE）、`COVEY_BUTLER_JOB`（旧名 COVEY_MAIN_JOB、LARK_BRIDGE_MAIN_JOB） | `core/butler_mcp.py`（管家任务的 MCP 配置写进去） | 运行时注入，不要手设 | 否 |
| `COVEY_PROJECT_LEAD` | `core/butler_tool_specs.py`（MCP 服务据此只列负责人的工具） | 运行时注入，不要手设 | 否 |
| `CODEX_HOME` | `core/paths.py`、`core/agent_history.py`、`core/model_settings.py`、`backends/codex/consult.py`、`core/same_account.py`、`app/model_council.py` | `~/.codex` | 否 |
| `CLAUDE_CONFIG_DIR` | `backends/claude/sessions.py`、`backends/claude/upstream.py`、`backends/claude/argv.py`、`core/maintenance_rules.py`、`core/claude_retention.py`、`core/agent_history.py`、`core/same_account.py`、`core/subagents.py` | `~/.claude` | 否 |
| `CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY`、`CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING` | `backends/claude/bridge.py`（Bridge 环境没设时给 claude 子进程设成 `1`） | `1` | 否 |
| `DSH_HOME` | `backends/dsh/bridge.py` | `~/.dsh` | 否 |
| `COVEY_REPO_GUARD`、`COVEY_REPO_GUARD_SKIP` | `core/git_guard.py`（仅开发自用：`COVEY_REPO_GUARD=1` 时在非 Covey 仓库 `git commit` 前检查；`COVEY_REPO_GUARD_SKIP=1` 单条跳过） | 空：关 | 否 |
| `COVEY_DIGEST_TIMES`、`COVEY_QUIET_HOURS`、`COVEY_AUTO_UPGRADE`、`COVEY_PROXY_REPLY_CHECK` | `core/migrate.py`（`prefs_v1` 一次性迁移：仅在首次升级启动时读入 `<state>/main-thread.json`，运行期只读网页设置文件） | 已迁入网页设置，不再作为运行期配置 | 是：已迁入网页设置（`prefs_v1` 一次性迁移） |
| `LARK_BRIDGE_CODEX_SANDBOX`、`LARK_CLAUDE_BRIDGE_SKIP_PERMISSIONS` | `core/ignored_env.py`（不再设默认值，只为拦截而读：Bridge 启动日志、`service/doctor.py`、`scripts/deploy_bridge.sh`、`scripts/bootstrap_harness_bridge.sh`） | 不设 | 是：已不生效；服务命令行写 `--sandbox`，`harnesses.json` 写 `--no-skip-permissions` |
| `COVEY_BUTLER`（旧名 COVEY_MAIN_THREAD、LARK_BRIDGE_MAIN_THREAD） | `core/butler.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_BUTLER_RULES`（旧名 COVEY_MAIN_BUTLER、LARK_BRIDGE_MAIN_BUTLER） | `app/prompts.py`、`core/butler.py`、`core/butler_tool_specs.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_BUTLER_TRACKS`（旧名 COVEY_MAIN_TRACKS、LARK_BRIDGE_MAIN_TRACKS） | `core/butler_tracks.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_COLLAB` | `core/turn_source.py`、`core/butler.py`、`core/butler_tool_specs.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_DEVICES` | `core/devices.py` | 内部过渡（默认开，配 `devices.json` 即生效，仅供历史单测隔离） | 是：内部过渡 |
| `COVEY_DISPATCH_CARD`（旧名 COVEY_MAIN_DISPATCH_CARD、LARK_BRIDGE_MAIN_DISPATCH_CARD） | `app/project/dispatch_cards.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_GROUP_CONTEXT` | `app/panels/group_context.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_KNOWLEDGE` | `core/knowledge.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_MEMORY`、`COVEY_MEMORY_LEARN` | `core/memory.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_PINNED_OVERVIEW` | `app/panels/overview.py`、`app/panels/pins.py`、`app/prompts.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_PINNED_TOPICS` | `core/topic_seen.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_PROJECTS` | `core/projects.py`、`core/butler.py`、`core/butler_tool_specs.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_PROJECT_ASK`、`COVEY_PROJECT_MEMORY` | `core/projects.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_PROJECT_AUTOWAKE` | `core/projects.py`、`core/butler.py`、`core/butler_tool_specs.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_PROJECT_TIDY` | `core/project_proposals.py`、`core/butler.py`、`core/butler_tool_specs.py` | 内部过渡（默认 `suggest`，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_PROJECT_TRIAGE` | `core/triage.py`、`core/butler_tool_specs.py` | 内部过渡（全员默认关，话题选择题直接发给用户，仅供历史单测隔离） | 是：内部过渡 |
| `COVEY_PROJECT_UPGRADE` | `app/project/projects.py` | 内部过渡（默认 `butler`，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_REVISIT` | `core/revisits.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_SCHEDULES` | `core/schedules.py`、`core/butler.py`、`core/butler_tool_specs.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_TOPIC_FIRST` | `core/topic_first.py` | 内部过渡（默认开，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |
| `COVEY_WORKSPACE_GISTS` | `app/launch/workspace_gists.py` | 内部过渡（默认 3，仅供历史单测隔离，不推荐手设） | 是：内部过渡 |

Bridge 的参数：默认 Harness（Codex）和 Bridge 自己的写在服务命令行，其余 Harness 的写进 `harnesses.json`（见 [Harness](harnesses.md)）。默认值以 `--help` 为准。

| 参数 | 谁读 | 默认 | 弃用 |
| --- | --- | --- | --- |
| `--harness` | `bin/covey_bridge.py` | `unified`（唯一的选项） | 否 |
| `--state-dir`、`--days`、`--home`、`--data-root`、`--covey`、`--again`、`--json` | `core/first_import.py`（`bin/covey_import.py run｜plan｜undo｜status`，[首次导入](install.md#首次导入)） | 无；`--days` 90，`--data-root` 取 `COVEY_DATA_HOME` | 否 |
| `--state-dir`、`--workspace`、`--since`、`--groups`、`--days`、`--json` | `core/history_index.py`（`covey history search｜build｜stats`，`bin/covey_history.py`；本机历史检索） | 无；`--groups` 5，`--days` 90 | 否 |
| `--no-import` | `service/installer.py`（`./install`：新服务不设本机历史命令、不在后台做首次导入） | 关 | 否 |
| `--state-dir`、`--workdir`、`--profile` | `app/harnesses.py`（每个 Harness；非默认的由 Bridge 填） | 状态目录、当前目录、`COVEY_PROFILE` | 否 |
| `--harness-config`、`--owner`、`--app-id`、`--pairing-file` | `app/unified.py`（`--harness-config` 另有 `service/plugins.py` 的 `deploy-check` 读，部署前扩展检查用） | 空 | 否 |
| `--run-dir`、`--await-handoff`、`--compact-only` | `app/turns/runner.py`（任务进程，Bridge 填；`--compact-only` 是管家空闲时的压缩进程，`app/butler/idle_compaction.py`） | 无 | 否 |
| `--model`、`--reasoning-effort`、`--sandbox`、`--codex-cmd`、`--codex-timeout` | `backends/codex/bridge.py` | `gpt-6-astra`、`max`、`danger-full-access`、`codex`、0（不限） | 否 |
| `--model`、`--effort`、`--claude-cmd`、`--claude-timeout`、`--no-skip-permissions`、`--claude-login-shell`、`--claude-auto-compact-window`、`--claude-compact-between-turns` | `backends/claude/bridge.py` | `claude-fable-5`、`xhigh`、`claude`、0、关、关、空、空 | 否 |
| `--claude-profiles` | `backends/claude/bridge.py` | 已下线，值被忽略，设了启动记一行；见[已下线的功能与旧配置](legacy.md) | 否 |
| `--claude-transport`、`--traex-ppe-env`、`--traex-site` | `backends/claude/bridge.py` | 值被忽略 | 只为旧 `harnesses.json` 能解析（`compat_report: removed-options`） |
| `--model`、`--reasoning-effort`、`--dsh-cmd`、`--dsh-timeout` | `backends/dsh/bridge.py` | 见 `--help` | 否 |
| `--model`、`--reasoning-effort`、`--agy-cmd`、`--agy-timeout`、`--no-skip-permissions` | `backends/agy/bridge.py` | 空（agy 自己的默认模型）、空、`agy`、0、关 | 否 |
| `--model`、`--reasoning-effort`、`--acp-timeout`、`--no-skip-permissions` | `backends/acp/bridge.py`（ACP Harness，要 `harnesses.json` 的 `acp_agents`，默认关；程序和参数写在每个 agent 里，不在命令行） | 空（取目录第一个模型）、空、0、关（全自动批准权限请求） | 否 |

`scripts/deploy_bridge.sh` 自己的参数不在这张表里（表只列 Bridge 读的）：`--ext-repo`、`--ext-commit`、`--allow-core-mismatch` 让它把核心检出和扩展检出拼成一个 release，不给时只部署 `--repo` 一个检出，`--ext-commit` 默认 `HEAD`；`--allow-rollback` 让它部署不包含现网提交的版本（有意回滚），`--allow-extension-checks` 放行没过的扩展自检（`pre.extension_checks`），`--restart-gate <目录>` 让旁边的步骤（如网页工作台的数据库迁移）排在重启之前（[重启前等旁边的步骤](deploy.md#重启前等旁边的步骤)），另一个部署正在跑时它退出码 3、不部署；用法见[部署新版本](deploy.md#部署新版本)。

`harnesses.json` 里除了 `args` 还读每个 Harness 的 `models_first`（`app/harnesses.py` 的 `models_first`，`app/unified.py` 读入，`app/launch_models.py` 的 `first_models` 排序；不写时顺序不变），见 [`--harness-config` 文件](harnesses.md#--harness-config-文件)。扩展的 Harness 另有的参数和档位文件见扩展自己的 README。

其他程序的参数，用法见各自的 `--help` 和对应文档：

| 参数 | 谁读 | 默认 | 弃用 |
| --- | --- | --- | --- |
| `--root`、`--state-dir`、`--workdir`、`--profile`、`--interval`、`--health-timeout`、`--log`、`--dry-run`、`--apply` | `service/manager.py`（`bin/covey_service.py`；`--dry-run` 是 `set`、`unset`、`prune-env` 的：只打印会改什么；`--apply` 是 `prune-env` 的：真正写回清理后的清单并重新注册，见[调整部署参数](#调整部署参数)） | 见 `--help` | 否 |
| `--root`、`--mode`、`--activate`、`--label`、`--status`、`--uninstall`、`--no-autostart` | `service/install.py` | 见 `--help`（`--mode` 有 `auto`、`systemd`、`launchd`、`cron`、`login-watchdog`、`manager`，扩展可加；`login-watchdog` 用于无 systemd 的 Linux 容器，写 `~/.bashrc` 看门狗块和独立 `boot.json`；`auto` 在没有 systemd/launchd 时给 crontab 加一行 `@reboot`，`--no-autostart` 跳过；`--label` 是 launchd 标签，默认 `com.covey.manager`；平台专属托管选项见对应扩展 README） | 否 |
| `--root`、`--runtime-only`、`--skip-events`、`--probe-harnesses`、`--json`、`--summary` | `service/doctor.py`（`bin/covey_doctor.py`；`--json` 打完整的 JSON 报告，`--summary` 打中文摘要和每项的下一步，见[排障 · 健康诊断](troubleshooting.md#健康诊断)） | 都不给时：输出是终端就打中文摘要，管道和脚本照旧拿到 JSON | 否 |
| `--data-root`、`--dir`、`--port`、`--page-url`、`--public`、`--public-port`、`--bind`、`--tls-cert`、`--tls-key`、`--restore-db` | `service/web_selfhost.py`（`python3 -B -m covey.service.web_selfhost`，不另设 `bin/` 入口） | 准备自托管网页：写开放接口密钥文件（600，已有的不覆盖）和 `web.json`，打印要在服务清单里设的部署参数。`--data-root` 默认数据根，`--dir` 自托管构建产物目录（`dist-selfhost` 的绝对路径），`--port` 默认 18650，`--page-url` 写进 `web.json` 的 `page_url`（飞书卡片「打开网页」的地址，默认 `http://127.0.0.1:<端口>/`，已有的不给参数时保留）；`--public ADDR[,ADDR]` 开公网 HTTPS 直连（`auto` 在终端里用本机的公网地址问一次确认），`--public-port`（默认 18443）、`--bind`（默认 `0.0.0.0`）、`--tls-cert` 和 `--tls-key`（自己的证书，绝对路径、一起给），并打印要放行的端口、网页地址、证书指纹、第一次信任的步骤和飞书确认登录三步；`--restore-db PATH` 只做恢复：从每日备份包或 `pglite.tar.gz` 恢复网页数据库 | 否 |
| `--data-root`、`--state-dir`、`--page-url`、`--json` | `service/web_cli.py`（`bin/covey_web.py`、`covey web approve\|deny\|pending\|login-link`） | 见 `--help`：自托管网页无飞书登录终端审批与 24 小时一次性 `/pair` 链接生成 | 否 |
| `--state-dir`、`--app-id` | `service/pairing.py` | 见 `--help` | 否 |
| `--config`、`--data-dir`、`--dry-run`、`--duration`、`--kill`、`--parent-pid`、`--target`、`--as-mib`、`--alert-levels-mib`、`--rg-guard`、`--search-kill-mib`、`--group-kill-mib`、`--group-protect` | `service/memguard.py` | 见[内存看门狗](operations.md#内存看门狗) | 否 |
| `--state-dir`、`--apply`、`--dry-run`、`--destination`、`--restore`、`--verify`、`--unarchive` | `core/maintenance.py` | 见 [备份、归档与维护](operations.md#备份归档与维护)；`--unarchive` 把按月归档的任务记录全部挪回 `jobs/`，换回不认归档的版本之前先跑 | 否 |
| `--state-dir` | `core/workspaces.py` | 见 `--help` | 否 |
| `--json`、`--dry-run`、`--yes`、`--purge`、`--market`、`--name`、`--token-file`、`--limit`、`--fix`、`--template`、`--dir`、`--with-market-meta`、`--force`、`--conformance`、`--apply`、`--home`、`--backup-dir`、`--manifest` | `service/plugins.py`（`bin/covey_plugins.py`） | 子命令 `list`、`enable`、`disable`、`doctor`、`deploy-check`、`market`（`list`/`add`/`remove`/`refresh`）、`preset`（`show`/`apply`）、`install`、`upgrade`、`rollback`、`uninstall`、`status`、`logs`、`login`、`new`、`validate`、`test`、`dev-install`、`migrate-legacy`；`--dry-run` 仅预览哈希、变更与权限不落盘，`--yes` 跳过交互确认，`--purge` 卸载时连同插件私有数据与配置一并删除（密钥始终强制清除），`--market` 指定来源市场源，`--name`/`--token-file` 为 `market add` 或 `new` 设名称与 0600 只读鉴权令牌文件，`--limit` 限 `logs` 输出行数（默认 200），`--fix` 令 `doctor` 清理数据根 `extensions/enabled` 中的旧包名别名与退役残留，`--template`/`--dir`/`--with-market-meta`/`--force` 为 `new` 指定模板（`tool`/`channel`/`acp-agent`/`connector`/`model-gateway`/`background-monitor`）、输出父目录、附带 `market-meta.json` 与覆盖已有目录，`--conformance` 令 `test` 跑黑盒协议一致性校验，`--apply`/`--home`/`--backup-dir`/`--manifest` 为 `migrate-legacy` 控制归档迁移、扫描家目录、可逆备份目录与附加声明文件；详见[插件开发](plugins.md)与[扩展](architecture.md#扩展) | 否 |
| `--state`、`--topic`、`--workspace`、`--owner`、`--limit`、`--json` | `core/memory_search.py`（`bin/covey_memory.py search`，记忆自己长的查记忆） | 状态目录（必填）、这一轮的话题、按哪个工作区查（默认话题自己的）、带上全局的、最多几条（8）、JSON 输出 | 否 |
| `--caption`、`--vary`、`--default`、`--theme` | `core/figure.py`（`bin/covey_figure.py render`，图解出图；子命令 `guide`、`render`） | `--caption` 必填；`--vary` 不写是一张图；`--default` 不写是第一档；`--theme` 默认 `light` | 否 |
| `--json`、`--write`、`--force-concurrent`、`--legacy` | `core/repomap.py`（`bin/covey_repo.py`：子命令 `list`、`use <仓库>`、`status`、`prune-plan`） | `--json` JSON 输出（放在子命令前后都行）；`--write` 是 `use` 的：要改这个仓库（建或复用本话题的 worktree）；`--force-concurrent` 是 `use --write` 的：原地改的目录另一个运行中的话题也在原地改时默认拒绝（退出码 4），问过用户后带它照样登记写；`--legacy` 是 `prune-plan` 的：另看一个目录下一层的旧 worktree，见[主目录与常用路径](#主目录与常用路径) | 否 |
| `--state-dir`、`--json` | `app/panels/owner_ledger.py`（`bin/covey_ledger.py`：等用户的账，只读） | 状态目录（必填）；`--json` JSON 输出。见[架构 · 等用户的账](architecture.md#等用户的账) | 否 |
| `--state`、`--limit`、`--json` | `core/inbound_ledger.py`（`bin/covey_inbound.py`，查用户消息的去向） | 状态目录（必填）、`recent` 最多列几条（10）、JSON 输出；子命令 `where <消息 id>`、`recent` | 否 |
| `--state-dir`、`--no-probe`、`--json` | `service/device_check.py`（`bin/covey_devices.py`） | 见 `--help`；见[多设备](#多设备)的「自检」 | 否 |
| `--json`、`--write`、`--dir`、`--timeout`、`--approved` | `core/device_cli.py`（`bin/covey_device.py`：子命令 `list`、`run`、`ls`、`stat`、`get`、`put`、`job`（`start`、`log`、`status`、`stop`）） | `--json` 打一个 JSON 对象；`--write` 是 `put` 的：设备上已有、这个话题又没取回过的文件确定整个覆盖；`--dir` 是 `run` 和 `job start` 的：设备上的工作目录（默认设备的家目录）；`--timeout` 是 `run` 的：最多等几秒（默认 120，1 到 3600），超时按进程组杀掉、退出 124；`--approved` 是 `run` 和 `job start` 的：用户回答的问题号，危险命令先被拦下，用户在问题卡上同意后带它重跑，只认本话题里用户本人的回答，也记进审计（见[设备通道](#设备通道)的“危险命令要用户先答应”）。见[设备通道](#设备通道) | 否 |
| `--label`、`--log`、`--cwd`、`--timeout-hook`、`--start-ticks`、`--all`、`--json` | `core/bg_cli.py`（`bin/covey_bg.py`：`covey bg start\|list\|stop\|watch\|unwatch`） | `--label` 给长命令或外部进程起短名字；`--log` 指定输出或关联日志路径（`start` 默认写在本轮运行目录 `out.log`，`watch` 只做 stat 活跃度检查不读正文）；`--cwd` 指定 `start` 的工作目录（默认当前目录）；`--timeout-hook` 设周期超时兜底提醒秒数（默认 3600，传 0 关闭，只叫醒巡检不杀进程）；`--start-ticks` 供 `watch` 核对目标进程启动时刻防 PID 复用；`--all` 供 `stop` 停掉全部可停长命令或供 `unwatch` 取消全部外部 watch 监听；`--json` 输出机器可读 JSON | 否 |
| `--root`、`--extra-root` | `backends/codex/workspace_reader.py` | 见 `--help`（不给 `--root` 时只有设备工具，要带 `--state`、`--run-dir`） | 否 |
| `--state`、`--run-dir` | `backends/codex/workspace_reader.py`：只读轮的设备工具（`core/device_tools.py`），给了这两个才多 `device_list`、`device_ls`、`device_stat`、`device_get`，Bridge 自己传，见 [Harness · 设备通道](harnesses.md#设备通道) | 空：没有设备工具 | 否 |
| `--mode`、`--notes`、`--home` | `backends/claude/tool_guard.py`（`bin/covey_tool_guard.py`：Claude Code 的 PreToolUse 钩子，Bridge 自己写进那一轮的 `--settings`。`--mode proxy` 是代答话题的，`--notes` 是联系人的笔记目录；`--mode home-search` 是从主目录启动的一轮的，`--home` 是主目录，只拦目标是主目录根（或它的上级）又没限深度的递归搜索，`cd <仓库> && rg`、具体子目录、`find -maxdepth` 照常跑，自己出错时放行；`--mode shim <命令名> <参数…>` 是 `<数据根>/bin` 里的搜索垫片问的（主目录取 `$COVEY_HOME`，规则同上，拒绝退出码 3，由垫片转成 2，出错一律放行）） | `proxy`；`--notes` 空：编辑工具哪里都不能写 | 否 |
| `--home`、`--start`、`--idle`、`--max`、`--dy` | `feishu/web_client.py`（`bin/covey_feishu_web.py`） | 见 [浏览器服务](testing.md#浏览器服务) | 否 |
| `--home`、`--topic` | `service/browser_host.py`（`bin/covey_browser.py serve｜status｜stop`：常驻浏览器，Manager 起它）、`core/browser_mcp.py`（`bin/covey_browser_mcp.py`：一个话题的浏览器工具，Bridge 给话题的每一轮配上） | `--home` 默认 `<数据根>/web-browser`；`--topic` 是话题的 topic_id，见[常驻浏览器](browser.md) | 否 |
| `--app-id`、`--home`、`--plan`、`--login-from`、`--console`、`--login-seconds` | `feishu/app_console.py`（`bin/covey_app_console.py`） | 见[自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | 否 |
| `--profile`、`--app-id`、`--review`、`--json`、`--python`、`--login-from`、`--work` | `service/app_check.py`（`bin/covey_app_setup.py`） | 见[自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | 否 |
| `--reconfigure`、`--skills`、`--non-interactive`、`--data-home`、`--workdir`、`--keep-login`、`--browser`、`--no-browser`、`--no-autostart`、`--profile`、`--app-name`、`--no-start`、`--web`、`--web-public`、`--no-feishu`、`--instance-id`、`--browser-login-dir`（验收用，隐藏，见[运维](operations.md#服务托管)） | `service/installer.py`（`./install`、`bin/covey_install.py`） | 见[安装](install.md#选项) | 否 |
| `--home`、`--console`、`--shots` | `feishu/install_browser.py`（`bin/covey_install_browser.py`，`./install` 起的浏览器会话） | 见[安装](install.md#它做了什么) | 否 |
| `--check` | `core/tokens.py`（`python3 -B -m covey.core.tokens --check`，校验网页浅深色板全部 WCAG AA 对比度） | 关（传了才执行校验并输出 `tokens ok`） | 否 |

## 已下架项与旧配置

已下架的 Harness 和供应商、不再读取的变量和参数、旧菜单键、旧卡片和旧安装方式现在会怎样，见[已下线的功能与旧配置](legacy.md)。只升级老部署时才用得到。

历史清单中保留的已退役功能开关与内部调参变量升级后一律静默忽略、不会阻塞启动；如需清理旧清单，可运行 `covey_service.py prune-env --state-dir "$STATE_DIR" --dry-run` 预览后再 `--apply`。早期版本起不再读的开关同样兼容忽略：`COVEY_REVIEW`、`COVEY_TURN_EXPORT`、`COVEY_HARNESS_PROBE`、`COVEY_JUDGE_GATEWAY`、`COVEY_BOARD`、`COVEY_PROJECT_STYLE_KEEP`，各自说明见[已下线的功能](legacy.md#已下线的功能)。
