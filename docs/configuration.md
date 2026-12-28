# 配置

本文写给部署机器人的人：机器人从哪几处读配置、每个可选功能怎么打开、全部环境变量和参数。旧配置还能不能用见[已下线的功能与旧配置](legacy.md)，服务怎么注册、部署和维护见[运维指南](operations.md)，排障见[排障](troubleshooting.md)，各 Harness 的参数见 [Harness 说明](harnesses.md)。

## 开关速查

可选功能都靠服务清单里的环境变量开关。下面几张表回答“我这个机器人开了什么、还能开什么”；每个开关的全部取值和细节在后文各节和[一览](#环境变量与选项一览)里。

### 默认已开

`./install` 新装的服务就有这些。专项、整理专项、看板、独立复核、到点回来看、记忆、知识条目和专项的四个进阶开关是安装器写进服务清单的（`core/switches.py` 的 `INSTALL`；没有 Claude Code、只有 Codex 或 Antigravity 调通时也一样，见[安装 · 没有 Claude Code 时](install.md#没有-claude-code-时)），代码本身的默认是关，所以装这个版本之前注册的服务不变（重跑 `./install` 也只保留服务清单里已有的设置，不加新默认），要的照[改开关三步](#改开关三步)打开，或一次打开[演示套餐](#演示套餐)；其余是代码默认开。安装器在补飞书应用之前就定好这些开关，所以它们要的菜单和权限（菜单「看板」、置顶）一次补齐。

| 功能 | 开关 | 怎么确认开着 | 怎么关 |
| --- | --- | --- | --- |
| [管家](#管家) | `COVEY_BUTLER`（不设即允许） | 私聊发一句话由管家回答或开话题；设置卡「配置」页有管家一段。管家没选 Harness 时用 Claude Code，没启用 Claude Code 时用启用了的 Codex 或 Antigravity（再没有时 Pi、DeepSeek Harness）；设置卡「配置」页的“管家”一段可换；选的 Harness 没启用时私聊照旧开话题 | `COVEY_BUTLER=0`；或主人在设置卡「配置」页的“管家”一段把私聊顶层改成“每条直接开一个话题” |
| [专项](projects.md) | `COVEY_PROJECTS=1`（`./install` 写） | 管家把长期要跟进的事开成专项时，私聊出现专项卡 | `COVEY_PROJECTS=0` |
| [整理专项](#整理专项)（只提议） | `COVEY_PROJECT_TIDY=suggest`（`./install` 写，要 `COVEY_PROJECTS=1`） | 话题多了以后私聊出现“建个专项？”的提议卡；有菜单「看板」时看板卡上有「整理专项」 | `COVEY_PROJECT_TIDY=off` |
| [菜单「看板」](usage.md#看板) | `COVEY_BOARD=1`（`./install` 写） | 菜单里有「看板」，随时点开看现在等你、停住、在做的事；不用开早晚汇总（应用里还没有这一项时，「飞书应用待补」卡会补上） | `COVEY_BOARD=0`（开了早晚汇总时「看板」照旧跟着它） |
| [独立复核](usage.md#答案在哪里) | `COVEY_REVIEW=1`（`./install` 写） | 改了代码的答案卡下面多「独立复核」：点了才开一个只读话题，换一家的模型只看你的原话、完成标准和这一轮的改动 | `COVEY_REVIEW=0` |
| [到点回来看](usage.md#到点回来看) | `COVEY_REVISIT=1`（`./install` 写；看和取消在菜单「看板」） | 话题要等训练、CI 这类外部的事时，这一轮说好几点回来看就结束，到点自己再起一轮；菜单「看板」里有“到点回来看”一组 | `COVEY_REVISIT=0` |
| [记忆](#记忆) | `COVEY_MEMORY=1`（`./install` 写） | 你在话题里说的长期要求一轮结束后记下，答案卡底部露一行和“升为全局”“不对”按钮；设置卡多「记忆」标签 | `COVEY_MEMORY=0` |
| [知识条目](#知识条目与历史搜索) | `COVEY_KNOWLEDGE=1`（`./install` 写） | 说“记一下”的事记成条目，那一轮结束时卡上说记下了；话题首轮带上，汇总多一节 | `COVEY_KNOWLEDGE=0` |
| [专项的进阶](projects.md#使用者概览) | `COVEY_PROJECT_AUTOWAKE=1`、`COVEY_PROJECT_ASK=1`、`COVEY_PROJECT_MEMORY=1`、`COVEY_PROJECT_TRIAGE=1`（`./install` 写，都要 `COVEY_PROJECTS=1`） | 依次是：话题一轮结束就叫醒负责人（负责人多跑几轮，多花些 token）；专项停住时发卡问你继续、收尾还是停；专项有自己的记忆和资料库；话题的选择题先给负责人分流 | 各设成 `0` |
| 撤回与编辑 | `COVEY_SOURCE_WATCH`（默认开） | 撤回一条已变成任务的消息，任务跟着停；编辑后任务收到改后的内容 | `COVEY_SOURCE_WATCH=0` |
| [任务在跑时发的话补充给它](usage.md#追问排队与并行) | `COVEY_TOPIC_STEER`（默认开） | 话题里任务在跑时发一句，那张卡变成回执“已补充到 #N，不另开一轮”，你那句话上加一个 ✅ 表情（DONE），不再排成下一轮 | `COVEY_TOPIC_STEER=0`（照旧排成下一轮） |
| [追问只发答案卡](usage.md#追问排队与并行) | `COVEY_QUICK_ANSWER_SECONDS`（默认 3） | 话题里追问一句、它不用工具几秒内就答完时，串里只有答案卡，没有任务卡 | `COVEY_QUICK_ANSWER_SECONDS=0`（每轮先出任务卡） |
| [夜里不打扰](usage.md#早晚汇总) | `COVEY_QUIET_HOURS`（没设时按早晚汇总的时间，汇总只有一个时间或没开时没有） | 夜里整理专项自己发现的提议卡、不严重的机器告警攒到早上再发 | `COVEY_QUIET_HOURS=off` |
| [连着做完的回带合成一条](butler.md#结论回到顶层) | `COVEY_RELAY_MERGE_SECONDS`（默认 20，要管家开着） | 别的话题还在做时，“完成”的回带等 20 秒，这期间做完的合成一张「N 个话题做完了」 | `COVEY_RELAY_MERGE_SECONDS=0`（每条马上发） |
| [自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | `COVEY_APP_CHECK`（默认开） | 应用缺权限、事件或菜单时私聊出现「飞书应用待补」卡 | `COVEY_APP_CHECK=0` |
| [子 Agent 守则](harnesses.md#claude-code) | `COVEY_CLAUDE_HOOKS`（默认开） | Claude Code 的子 Agent（Explore 除外）开工时带上四句守则；子 Agent 调 Bridge 的工具（开话题、转交）被拒；管家这一轮自己调满 6 次别的工具时被提醒一次交给话题 | `COVEY_CLAUDE_HOOKS=0`（不注册这些 hook，和原来一样） |
| [欢迎卡](usage.md#第一次使用) | `COVEY_WELCOME`（默认开） | 新部署第一次启动后私聊里有一张「欢迎使用 Covey」卡；升级前已在用的部署不发 | `COVEY_WELCOME=0` |
| [限流和临时故障后自动继续](reference.md#自动重试) | `COVEY_AUTO_RETRY_LONG`（默认开） | 限流后的自动重试最久等约 3 小时（Claude 说了恢复时间就等到那时），529/5xx/断连也自动重试几次，每次另加 0–30 秒随机；任务卡上写着几点自动继续 | `COVEY_AUTO_RETRY_LONG=0`（照旧限流只重试两次、临时故障不重试、没有随机） |
| [几个话题同因停下的合并提示](reference.md#自动重试) | `COVEY_LIMIT_NOTICE`（默认开） | 几个话题差不多同时因限流或临时故障停下、各自排好自动重试时，私聊里多一条提示，列出每个话题几点继续 | `COVEY_LIMIT_NOTICE=0`（没有这条提示，各话题的任务卡照旧） |
| [别人私聊时回一句](usage.md#基本概念) | `COVEY_STRANGER_REPLY`（默认开） | 让同事私聊你的机器人：他收到“这是你的个人助手，只处理你的消息”，同一个人每天最多一次；设了 `COVEY_INVITE_URL` 时后面带上安装说明的链接 | `COVEY_STRANGER_REPLY=0`（照旧不回） |
| [机器人停了告诉你](operations.md#机器人停了会告诉主人) | `COVEY_DOWN_NOTICE`（默认开） | Manager 连续 3 次拉不起机器人、启动出错持续 2 分钟，或机器人 10 分钟收不到飞书消息时，私聊里收到一条“⚠️ 机器人没起来…”，好了再收到一条“✅ 机器人恢复了” | `COVEY_DOWN_NOTICE=0` |
| 产物上传飞书云空间 | `COVEY_ARTIFACT_UPLOAD`（默认开） | 话题一轮产出文件时，后台自动上传一份到机器人的飞书云空间并在飞书任务卡、答案卡挂出链接（网页工作台直接读本机文件预览，不依赖它） | `COVEY_ARTIFACT_UPLOAD=0` |
| [敏感词脱敏](#敏感词脱敏) | 没有开关 | 设置卡有「脱敏」标签；话题开了脱敏才替换，只支持 Claude 的模型 | 设置卡上关 |
| [代发](proxy.md#代发) | `COVEY_OWNER_SEND`（默认开） | 只在有代答发送器时才有：话题能起草“以主人身份发出”的消息，主人在卡上确认后发 | `COVEY_OWNER_SEND=0` |
| [代答发前检查](proxy.md#发前闸门)（只记） | `COVEY_PROXY_REPLY_CHECK`（默认 `count`） | 只在有代答发送器时才有：回复里有本机路径、内部编号、像密钥的字符串、没填的占位符时，`bridge.log` 有 `proxy reply check`，`<state>/proxy/reply-checks.json` 计数；回复照常发。设 `hold` 才拦 | `COVEY_PROXY_REPLY_CHECK=off` |

### 推荐打开

不需要别的东西，设上变量、重新注册就有；想一次都打开，用[演示套餐](#演示套餐)。

| 功能 | 开关 | 打开后多什么、怎么确认 |
| --- | --- | --- |
| [早晚汇总](#早晚汇总) | `COVEY_DIGEST_TIMES=09:30,21:30`（按 Asia/Shanghai） | 到点在私聊发汇总卡；没设 `COVEY_BOARD=1` 时菜单也多「看板」（应用里还没有这一项时，「飞书应用待补」卡会补上） |
| [手上的事与话题看板](#手上的事与话题看板) | `COVEY_PINNED_OVERVIEW=1`，再加 `COVEY_PINNED_TOPICS=1` | 私聊置顶一张「手上的事」；后者再把等你、在做、有结果的话题自动 Pin 上（要置顶权限和“消息已读”事件，「飞书应用待补」卡会提示） |
| [同时做几件事](butler.md#同时做几件事开关默认关) | `COVEY_BUTLER_TRACKS=1` | 管家在做一件事时，你的下一句可以并进去或另起一件，不用等 |
| [派发卡](#派发卡) | `COVEY_DISPATCH_CARD=1` | 管家把事转给已有话题后，你的提问下面挂一张实时刷新的卡 |
| [群成员只读](#群成员只读) | `COVEY_GROUP_MEMBERS=read` | 没在群聊卡上单独选过的群，群成员开的任务只能读文件和搜索；群聊卡上这些群写着「群成员只读」，启用确认卡也照这个写 |
| 派出的事转成专项 | `COVEY_PROJECT_UPGRADE=butler`（要 `COVEY_PROJECTS=1` 和派发卡） | 管家派出去的话题要长期跟进时，能静默转成专项。说明见[专项 · 使用者概览](projects.md#使用者概览) |

### 按需打开

要额外准备东西，或只有部分人用得上。

| 功能 | 要准备什么 | 开关 |
| --- | --- | --- |
| [代答](#代答) | 带发送器的扩展（核心没有发送器）、主人本人登录的 lark-cli profile | `COVEY_PROXY_PROFILE`，见[代答 · 前置条件与怎么开](proxy.md#前置条件与怎么开) |
| 小模型判断走模型网关 | harnesses.json 里或扩展提供的模型网关，和你在这个网关上的密钥 | `COVEY_JUDGE_GATEWAY=<网关名>:<模型>`：整理专项、“我本来想找你的事”、同时做几件事这几个一问一答的判断都改走网关，Claude Code 开着也一样（见[小模型判断](#小模型判断)）。不设时有 Claude Code 问它，没有时问 Codex 或 Antigravity 自己的命令行；管家和专项负责人都不靠它 |
| [网页工作台](web.md) | 自托管：Node 22 以上和 npm，装的时候加 `./install --web`（[安装 · 网页工作台](install.md#网页工作台可选)）；或一个配套的网页应用和它的开放接口密钥 | `COVEY_WEB=1`、`COVEY_WEB_CONFIG`；自托管再加 `COVEY_WEB_SELFHOST=1`、`COVEY_WEB_SELFHOST_DIR`、`COVEY_WEB_SELFHOST_PORT`，公网直连再加 `COVEY_WEB_SELFHOST_PUBLIC`、`COVEY_WEB_SELFHOST_PUBLIC_PORT`、`COVEY_WEB_SELFHOST_BIND` |
| [多设备](#多设备开发中默认关)（开发中） | 能 ssh 过去的其他机器、`devices.json` | `COVEY_DEVICES=1` |
| [节点与机器状况](#节点与机器状况默认关) | 一个设备能连进来的监听地址 | `COVEY_NODE_LISTEN` |
| [群聊免@](#群聊免) | 应用要有收群里全部消息的权限（要管理员审核） | `COVEY_GROUP_ALL_MESSAGES=1` |
| [历史搜索](#知识条目与历史搜索) | 一个能按一句话搜历史的命令 | `COVEY_HISTORY_CMD=/absolute/path/to/搜索命令` |
| [管家规则](#管家规则) | 想让管家只快答和分派、不自己干活 | `COVEY_BUTLER_RULES=1` |
| [我本来想找你的事](butler.md#我本来想找你的事开关默认关只记不打扰) | 只记不打扰，看看管家会提醒你什么 | `COVEY_PATROL=shadow` |
| [新话题带上最近话题的要点](#新话题带上最近话题的要点) | 要先有话题要点（整理专项开着时才写） | `COVEY_WORKSPACE_GISTS=3` |
| [飞书 SDK](#飞书-sdk-与直连) | 在运行 Bridge 的 Python 里装 `.[feishu-sdk]` | `COVEY_CARD_TRANSPORT=sdk`、`COVEY_EVENT_TRANSPORT=sdk` |
| [内存看门狗](operations.md#内存看门狗) | 不是环境变量 | `python3 -B bin/covey_memguard.py enable` |
| [本机运行锁](runtime-locks.md) | 同一台机器上有几个服务要共用锁 | `COVEY_LOCK_ROOT` |

### 演示套餐

演示、截图或想一次看全时用：[默认已开](#默认已开)里安装器写的那些之外，再开下面几项（`core/switches.py` 的 `SHOWCASE`）。它只是一组开关，不装别的东西。

| 功能 | 开关 |
| --- | --- |
| [多参与者协作](architecture.md#多参与者协作开发中默认关)（开发中）和[负责人对照目标跟进](projects.md#负责人对照目标跟进) | `COVEY_COLLAB=1` |
| [手上的事与话题看板](#手上的事与话题看板) | `COVEY_PINNED_OVERVIEW=1`、`COVEY_PINNED_TOPICS=1` |
| [早晚汇总](#早晚汇总) | `COVEY_DIGEST_TIMES=09:30,21:30` |
| [同时做几件事](butler.md#同时做几件事开关默认关) | `COVEY_BUTLER_TRACKS=1` |
| [派发卡](#派发卡) | `COVEY_DISPATCH_CARD=1` |

- **新装**：`./install --showcase`。和安装器写的别的开关一样，终端里已经设了的（新名旧名都算）不动；没有 Claude Code 时也是整套。已经装好的服务再跑一次 `./install --showcase` 也行：服务清单里已有的设置照旧，只打开套餐里清单没有或关着的开关，效果和下一条一样。
- **已经装好的**：`python3 -B bin/covey_service.py set --state-dir "$STATE_DIR" --preset showcase`，先加 `--dry-run` 看会改什么（见[改开关三步](#改开关三步)）。它打开套餐里服务清单还没设、或设成关闭值（空、`0`、`off`、`false`、`no`）的开关，安装器写的那些也算在内，所以装这个版本之前注册的服务一条命令就补齐；设了别的值的不动（比如你自己的汇总时间、`COVEY_PROJECT_TIDY=auto`）；同一条命令里另写的 `KEY=VALUE` 盖过套餐。管家和专项负责人在 Codex、Antigravity 上也能跑，所以只有它们能用的机器也照用（安装器最后几行给的就是这条命令）。
- 置顶和自动 Pin 要应用有置顶权限和“消息已读”事件，「飞书应用待补」卡会提示；汇总的两个时间也是[夜里不打扰](usage.md#早晚汇总)的时段（没设 `COVEY_QUIET_HOURS` 时）。
- 套餐没有一键关：不要哪一项，照[改开关三步](#改开关三步)把它设成关闭值。

### 话题优先

`COVEY_TOPIC_FIRST=1` 让单线任务优先用普通话题，默认关闭，也不在演示套餐里。主人明确点名让[幕僚长](projects.md#幕僚长)跟进多个专项时，管家仍按名单开专项。

### 改开关三步

环境变量写在服务清单里，Bridge 只认清单，不认你登录终端里后来设的变量。改开关用 `covey_service.py set`，在服务正在运行的代码目录里（`STATE_DIR` 见[运维 · 找到数据根和 APP_ID](operations.md#找到数据根和-app_id)）：

1. **先看会改什么**：`python3 -B bin/covey_service.py set --state-dir "$STATE_DIR" --dry-run COVEY_DIGEST_TIMES=09:30,21:30`，打印一行 JSON，`changed` 里是每个变量的 `from` 和 `to`，什么都不改。
2. **改**：去掉 `--dry-run` 再跑一次。关一个开关时把它设成关闭值（多数是 `0`，各自的取值见上表和[一览](#环境变量与选项一览)），如 `set … COVEY_BUTLER_TRACKS=0`；去掉一个设置用 `unset`：`python3 -B bin/covey_service.py unset --state-dir "$STATE_DIR" COVEY_HISTORY_CMD`。一次可以写几个。
3. **确认**：输出的 `generation` 加了一，`bridge.log` 有新的 `bridge started`；再在飞书里按上表“怎么确认”那一列看一眼。

`set` 和 `unset` 做的就是[改设置后重新注册](deploy.md#改设置后重新注册)那几步，只是不经过终端：读出清单里现在的变量，只改给出的这几个（存成清单用的旧名 `LARK_BRIDGE_<X>`，见[环境变量的旧名](compat.md#环境变量的旧名)），按清单原样的启动命令、工作目录、profile、日志和健康超时重新注册，代次加一，Manager 换一个 Bridge 进程。所以终端里有什么变量都不影响它，清单里的代理等变量也不会丢；它不换代码（换代码是升级，见[升级与回滚](deploy.md#升级与回滚)）。值没变时什么都不做。

它拒绝、什么都不改的情况：

- 名字像凭据的（含 `SECRET`、`TOKEN`、`PASSWORD`、`CREDENTIAL`，或以 `KEY` 为一段）、不归清单管的（只收 `COVEY_*`、`LARK_*_BRIDGE_*`、`PATH`、`LANG`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`DSH_HOME` 和代理变量）、Manager 和开机守护自己设的（`COVEY_MANAGED` 等）；值带换行，或代理带用户名密码。
- 部署预检（[部署新版本](deploy.md#部署新版本)）会挡的：已经不生效的权限变量设成了收紧的值、重启会打断的任务、正在建 worktree 的启动卡、正在发的代答批次、另一个部署正在进行（`deploy.lock`）。
- `unset` 的变量 Manager 自己的环境里也有（第一次 `launch` 时那个终端带进去的）：只删清单里的，Bridge 照样拿到它，所以拒绝并提示改用关闭值，见[服务清单里的环境变量](#服务清单里的环境变量)。
- 服务 `stop` 着：先 `covey_service.py start`。

`set` 管不到的，比如改 Codex 等写在服务命令行上的参数，照手工的做法：按[载入服务清单的环境](deploy.md#载入服务清单的环境)把清单里的变量载入一个新终端，改好后按[改设置后重新注册](deploy.md#改设置后重新注册)重新注册（检出运行的重跑 `./install`，release 运行的在那个 release 目录里跑 bootstrap）。

`covey_service.py restart` 只换进程、不换清单，所以改开关不能只 `restart`；`harnesses.json` 和 `devices.json` 才是改完文件 `restart` 就行。

## 配置放在哪

| 放在哪 | 管什么 | 怎么改 |
| --- | --- | --- |
| 服务命令行 | Bridge 自己的参数（`--workdir`、`--profile`、`--app-id`、`--state-dir`、`--owner`、`--harness-config`）和默认 Harness（Codex）的参数 | 重新注册（`scripts/bootstrap_harness_bridge.sh` 或 `scripts/deploy_bridge.sh`） |
| `harnesses.json`（`--harness-config`） | 其余 Harness 的参数和模型顺序 | 改文件后重启（`restart` 或重新注册） |
| `devices.json`（`$COVEY_DATA_HOME/devices.json`，或 `COVEY_DEVICES_FILE` 指的文件） | 多设备（开发中，默认关）：每台设备怎么 ssh、能跑哪些 Harness、给任务的环境和谁能用；`COVEY_DEVICES=1` 才读 | 改文件后重启 |
| 服务清单里的环境变量 | 可选功能的开关、Harness 的环境（`PATH`、`CODEX_HOME`、代理等） | `covey_service.py set`（[改开关三步](#改开关三步)），或在终端里设好后重新注册，见下文 |
| 状态目录里的设置文件 | 主人在飞书里改的设置：工作区列表、私聊模式、代答、脱敏词表等 | 在飞书的设置卡上改，实时生效 |

服务清单不保存 App Secret、访问令牌和 Harness 凭据。它们留在 lark-cli 和各 CLI 自己的配置里。

## harnesses.json

`--harness-config` 指向一个 JSON 文件。服务只记路径，每次启动时读，所以文件要放在持久位置（建议 `$COVEY_DATA_HOME/harnesses.json`）。文件里不放凭据。

```json
{"harnesses": {
  "<扩展 Harness id>": {"args": ["--<扩展参数>", "/absolute/runtime/venv/bin/python"]},
  "pi": {"args": ["--pi-cmd", "/absolute/pi/node_modules/.bin/pi"], "models_first": ["<模型 ID>"]}
}}
```

- `args`：这个 Harness 的命令行参数，可用的参数见 [配置 Harness 参数](harnesses.md#配置-harness-参数)。
- `models_first`：启动卡上这个 Harness 的模型里，写着的排在段首；不写时按模型目录的顺序（`app/launch_models.py` 的 `first_models`）。
- 不在当前名单里的键（包括已下架的 Harness）忽略，日志记 `harness config ignores Harnesses not in the roster: …`。
- 扩展可以另有自己的参数、环境变量和档位文件，列在扩展自己的 README 里（公司部署的扩展也是）。

文件格式的完整说明见 [`--harness-config` 文件](harnesses.md#--harness-config-文件)。

## 空间（`spaces`）

私聊和每个绑定的群都是一个“空间”（`core/spaces.py`）：**个人空间**只有主人（和主人的其他账号），私聊是默认的个人空间；**团队空间**是已激活的群，同事 @ 机器人开话题；**代答空间**是代答用的群。`harnesses.json` 的 `spaces` 段设置这些，没有这一段时行为和没有空间概念之前完全一样。

```json
{"spaces": {
  "owner_accounts": ["ou_<主人的另一个账号>"],
  "notify_space": "oc_<通知发到的群或私聊>",
  "allow_team_spaces": false,
  "personal_groups": ["oc_<主人自己的项目群>"]
}}
```

| 字段 | 默认 | 作用 |
| --- | --- | --- |
| `owner_accounts` | `[]` | 主人在这个应用里的其他 open_id；每个都按主人处理（消息、点击、菜单、已读）。记录里仍只有一个 `owner_open_id`；只有主人本人的私聊算“主人私聊”，另一个账号的私聊按普通私聊处理 |
| `notify_space` | `""`（主人私聊） | Bridge 自己发的通知去哪个 chat：早晚汇总、手上的事和话题看板、已读事件对应的聊天、没有任务可回的内存看门狗告警、应用待补卡、代答登录提示（扩展）。设了以后，它们对应的话题也按这个 chat 算 |
| `allow_team_spaces` | `true` | `false`：不激活任何群，也不发启用确认卡，群里 @ 也不服务（群管理卡的“启用”给出说明），只服务主人。`true` 时群也要主人在启用确认卡或群聊卡上点“启用”才对群成员开放 |
| `personal_groups` | `[]` | chat_id 列表：这些群是主人的个人空间，只服务主人（含 `owner_accounts`），不会被激活。个人群和私聊一样有自己的管家、置顶菜单卡（用量、看板、设置）、手上的事、话题看板和早晚汇总；主人在群里不用 @ 机器人（要应用有 `im:message.group_msg` 权限，没有时仍要 @） |

- `owner_accounts` 里的账号私聊机器人时也走管家，点机器人菜单回在它自己的私聊里。
- 设了 `spaces` 段后，设置卡「群聊」页每行带空间类型标签，个人群也列出、没有启用/停用按钮。`notify_space` 是个人群时，它的看板就是默认那一份。
- 类型不对（比如 `allow_team_spaces` 不是布尔，`notify_space` 不是 chat_id）时启动报错。
- 旧键 `owner_only`（取反即 `allow_team_spaces`）、`owner_aliases`、`home_chat`、`agent_groups` 仍可读，各映射到上表的字段，`spaces` 里写了同名字段时以它为准，启动日志每个旧键记一行 `… is deprecated: write spaces.…`。`group_menu`、`group_boards`、`owner_headed` 不再是开关（个人群自带），只读入并记一行说明。
- 判断和记录怎么存见[架构 · 谁被服务](architecture.md#谁被服务)。

## 服务清单里的环境变量

`launch` 每次都从执行它的终端取下面这些变量，整组替换清单里的旧值：

| 类别 | 变量 |
| --- | --- |
| 保存：固定白名单 | `PATH`、`LANG`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`DSH_HOME`，以及 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`、`NO_PROXY` 和它们的小写形式 |
| 保存：本项目的设置 | 所有 `COVEY_*` 和 `LARK_<名称>_BRIDGE_*`，例如 `COVEY_DATA_HOME`、`COVEY_CARD_TRANSPORT` |
| 不保存 | `COVEY_MANAGED`（Manager 启动 Bridge 时设置）、`COVEY_REQUIRED_MOUNT`（开机守护设置）、`COVEY_SERVICE_ROOT`（也不传给 Bridge）；名字像凭据的（含 `SECRET`、`TOKEN`、`PASSWORD`、`CREDENTIAL`，或以 `KEY` 为一段）；其他所有变量 |

- **终端里没有的变量，清单里也就没了。** 在没有代理变量的终端里重新注册，清单里的代理就会丢；终端里多出的 `LARK_*BRIDGE_*` 也会被保存。所以先[载入服务清单的环境](deploy.md#载入服务清单的环境)再改，重新注册前对比一遍（[部署新版本](deploy.md#部署新版本)第 3 步）。只改开关时用 `covey_service.py set`（[改开关三步](#改开关三步)），它从清单读、不看终端。
- **关开关要设成关闭值，不能只 `unset`。** Bridge 的环境是 Manager 自己的环境加上清单里的变量（再加 `PYTHONDONTWRITEBYTECODE=1`、`COVEY_MANAGED=1`、`TMPDIR=<state>/tmp`）。Manager 是第一次 `launch` 时从那个终端拉起的，带着当时的变量一直跑；之后的 `launch` 只换清单，所以终端里去掉的变量还留在 Manager 的环境里。设成关闭值（如 `COVEY_BUTLER_TRACKS=0`）后清单里的值会盖过它。实在要清掉 Manager 环境里的旧变量：取 `"$SERVICE_ROOT/manager.json"` 里 `process.pid`，`kill -TERM -- -<pid>` 结束它的进程组（Bridge 和任务进程各在自己的会话里，不受影响），`pgrep -g <pid>` 确认没有残留，再在干净的终端里 `launch`。systemd 等托管方式拉起的 Manager 不带终端变量，重启单元即可。
- **`restart` 不补变量。** 开机后 Manager 由开机守护拉起，不读交互 shell 的初始化文件，所以 `PATH`、代理和本项目的设置只能靠清单；清单里缺的变量要重新 `launch`。
- 变量值不能含换行。代理 URL 只能是 `http`、`https`、`socks4`、`socks4a`、`socks5`、`socks5h`，要有主机名，不能带用户名、密码、路径、查询参数或片段（`NO_PROXY` 不校验）。不符合时 `launch` 拒绝写入，报 `only explicit non-secret runtime paths/settings can be persisted` 或 `only non-secret proxy URLs without credentials can be persisted`。带凭据的代理不能托管。
- 常用的变量：`COVEY_PROFILE`（Bridge 的 lark-cli profile，所有 Harness 共用）、`COVEY_OUTGOING_MEDIA_DIRS`（回复里本地 Markdown 图片额外查找的目录，用 `:` 分隔）。

**不再读取的变量**：以前给后端参数设默认值的 `LARK_BRIDGE_CODEX_*`、`LARK_CLAUDE_BRIDGE_*` 等变量现在不读，设了启动日志记一行 `env <名字> is no longer read; put <参数> in …`；其中两个权限变量设了非默认值会让诊断和部署预检失败。换成哪个参数、怎么清掉，见[已下线的功能与旧配置 · 不再读取的变量](legacy.md#不再读取的变量)。

## 可选开关

只有部分部署要用的功能默认关闭：没配置时不起后台线程、不加菜单项、不改已有行为。打开、关掉都按[改开关三步](#改开关三步)做；下表列每个开关打开后多出的后台线程和入口，给要核对的人看（打开后用户看到什么见[开关速查](#开关速查)）。

| 功能 | 怎么打开 | 打开后多什么 |
| --- | --- | --- |
| [代答](#代答) | `COVEY_PROXY_PROFILE` 和发送器 | `proxy`、`proxy-in` 后台线程；设置卡「代答」能用 |
| [手上的事与话题看板](#手上的事与话题看板) | `COVEY_PINNED_OVERVIEW=1`、`COVEY_PINNED_TOPICS=1` | `overview` 后台线程；Pin 话题时多一个已读事件消费者 |
| [早晚汇总](#早晚汇总) | `COVEY_DIGEST_TIMES` | `digest` 后台线程、菜单「看板」 |
| [菜单「看板」](usage.md#看板)（`./install` 新装默认开） | `COVEY_BOARD=1` | 没有早晚汇总也有菜单「看板」；不起后台线程，不定时发卡 |
| [知识条目与历史搜索](#知识条目与历史搜索) | `COVEY_KNOWLEDGE=1`；`COVEY_HISTORY_CMD=/absolute/path/to/搜索命令` | 管家多 `knowledge_*` 和 `history_search` 工具；话题首轮带知识条目，规则多一行查历史的命令 |
| [记忆](#记忆) | `COVEY_MEMORY=1` | 每轮规则里多一块“记忆”；一轮结束后记下主人的长期要求，答案卡底部露一行和“不对”按钮；设置卡多「记忆」标签 |
| [新话题带上最近话题的要点](#新话题带上最近话题的要点) | `COVEY_WORKSPACE_GISTS=3` | 不多线程；新会话的规则多一块同工作区最近话题的要点 |
| [管家](#管家) | 默认允许；`COVEY_BUTLER=0` 不允许 | `main-tools`、`main-search` 后台线程；设置卡「配置」页多管家一段 |
| [管家规则](#管家规则) | `COVEY_BUTLER_RULES=1` | 不多线程，只换管家规则的两条 |
| [专项](projects.md)（`./install` 新装默认开） | `COVEY_PROJECTS=1` | `projects/` 记录、负责人话题和它的 `project_*` 工具、看板并格；进阶开关见[开关速查](#推荐打开) |
| [整理专项](#整理专项) | `COVEY_PROJECT_TIDY=suggest`（要 `COVEY_PROJECTS=1`） | `project_tidy` 后台线程；管家多 `projects_tidy`，看板卡多「整理专项」，提议卡、整理专项卡 |
| [专项停住后问主人](projects.md#专项停住后问主人) | `COVEY_PROJECT_ASK=1`（要 `COVEY_PROJECTS=1`） | 专项被护栏停住时多发一张卡：继续 / 收尾 / 停 |
| [同时做几件事](butler.md#同时做几件事开关默认关) | `COVEY_BUTLER_TRACKS=1` | 管家消息的分流；`COVEY_TRACK_JUDGE_WARM` 没关时多一个待命的小模型进程 |
| [我本来想找你的事](butler.md#我本来想找你的事开关默认关只记不打扰) | `COVEY_PATROL=shadow` | `patrol` 后台线程，只写 `patrol/` 记录；汇总和「看板」多一块，不发消息 |
| [网页工作台](web.md) | `COVEY_WEB=1` 加 `COVEY_WEB_CONFIG=/absolute/path/to/web.json` | `web-push`、`web-pass`、`web-inbox` 后台线程：把专项、话题、一轮、问题推给网页应用，取回网页上的操作 |
| [派发卡](#派发卡) | `COVEY_DISPATCH_CARD=1` | `dispatch_cards` 后台线程；管家转给已有话题后提问下面挂一张活卡片 |
| [群聊免@](#群聊免) | `COVEY_GROUP_ALL_MESSAGES=1` 加应用权限 | 设置卡「群聊」每个群多一个“免@” |
| [多设备](#多设备开发中默认关)（开发中） | `COVEY_DEVICES=1` 加 `devices.json` | `devices` 后台线程（有设备时才起）；设备上能跑 Claude Code、Codex 和 Antigravity 的话题，管家也能开 |
| [节点与机器状况](#节点与机器状况默认关) | `COVEY_NODE_LISTEN=<监听地址>` | `nodes-gateway`、`nodes-alerts`、`nodes-local` 后台线程；机器状况告警卡，设置卡「设备」标签 |
| [飞书 SDK 与直连](#飞书-sdk-与直连) | `COVEY_CARD_TRANSPORT=sdk`；直连默认开 | 卡片和消息走常驻 SDK 客户端 |
| [事件长连接走 SDK](#飞书-sdk-与直连) | `COVEY_EVENT_TRANSPORT=sdk` | `event-websocket` 线程代替 lark-cli 事件消费者；`event-spool` 线程把收下没处理完的消息和点击记在 `event-spool/`，重启后补处理 |
| [自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | 默认开；`COVEY_APP_CHECK=0` 关 | `app-setup` 后台线程 |
| [欢迎卡](usage.md#第一次使用) | 默认开；`COVEY_WELCOME=0` 关 | 启动时欢迎卡还没发出才有 `welcome` 后台线程，发出后它不再做事 |
| [限流和临时故障后自动继续](reference.md#自动重试) | 默认开；`COVEY_AUTO_RETRY_LONG=0` 关 | 不多线程；任务记录多 `auto_retry_reset_at`、`auto_retry_progress`、`auto_retry_idle`、`auto_fault`、`auto_idle` |
| [资源不可用重试后自动换模型](#资源不可用重试后自动换模型默认关) | `COVEY_AUTO_FALLBACK=1` | 不多线程；复用 `auto_retry` 与 `binding.switch_topic`；任务记录多 `auto_resource`、`auto_fallback` |
| [几个话题同因停下的合并提示](reference.md#自动重试) | 默认开；`COVEY_LIMIT_NOTICE=0` 关 | 不多线程；Bridge 的 outbox 循环里每 20 秒看一眼；`limit-notices/` 记录 |
| [别人私聊时回一句](usage.md#基本概念) | 默认开；`COVEY_STRANGER_REPLY=0` 关 | 不多线程；别人私聊机器人时每人每天回一句纯文本，记在 `stranger-replies/` |
| [内存看门狗](operations.md#内存看门狗) | `bin/covey_memguard.py enable` | 独立进程；`memguard` 后台线程转发告警 |
| [本机运行锁](runtime-locks.md) | `COVEY_LOCK_ROOT` | 同机多个服务共用的锁 |
| [到点回来看](usage.md#到点回来看) | `COVEY_REVISIT=1` | `revisits` 后台线程；普通话题每轮多一行规则；`revisits/` 记录；看板多“到点回来看”一组 |
| 按星期定时自动开启新会话 | `COVEY_SCHEDULED_TOPICS=1`（或配置文件路径） | `scheduled-topics` 后台线程；按 `Asia/Shanghai` 星期与 `HH:MM` 读取 `<state>/scheduled-topics.json`（或指定路径）自动开新话题并直接开工，可选归入专项成员并重置连续唤醒计数；状态记在 `scheduled-topics-state.json` |
| [多参与者协作](architecture.md#多参与者协作开发中默认关)（开发中） | `COVEY_COLLAB=1` | `collab` 后台线程（派发、到期、重启对账）；主人在普通话题里的那一轮多一行规则（`collab_ask`）；`collab/` 记录，咨询通道话题目录 `topics/collab-*`；咨询轮只在声明了 `collab` 的 Harness（Claude Code、Codex）上跑 |

### 资源不可用重试后自动换模型（默认关）

默认关闭（`COVEY_AUTO_FALLBACK=0`），不开启时原有重试与失败行为完全不变。

开启后，当任务因额度耗尽或明确的模型资源不可用（`quota_exhausted`、`model_unavailable`、`rate_limited`）失败且无回复时，先在原配置上自动重试 `COVEY_AUTO_FALLBACK_RETRIES` 次（默认 `3` 次）；仍失败时自动调用换配置切到指定的备用 Harness / 模型 / 思考预算，并接续上下文继续执行。普通 5xx/断连（`server_fault`）、普通代码错误、官方安全拒绝、结果未知不触发；备用模型同样失败时明确停止，不循环切换；不关闭话题的敏感词脱敏，也不放宽只读/负责人/设备权限约束。

例如配置为 Antigravity 的 Gemini 4 Neon (Medium)（`agy models` 实测真实模型 ID 为 `gemini-4-neon`、思考预算 `medium`，运行时组合为 `gemini-4-neon-medium`）：

```bash
python3 -B bin/covey_service.py set --state-dir "$STATE_DIR" \
  COVEY_AUTO_FALLBACK=1 \
  COVEY_AUTO_FALLBACK_RETRIES=3 \
  COVEY_AUTO_FALLBACK_HARNESS=agy \
  COVEY_AUTO_FALLBACK_MODEL=gemini-4-neon \
  COVEY_AUTO_FALLBACK_EFFORT=medium
```

### 代答

[代答](usage.md#代答)要两样东西（实现见[代答](proxy.md)）：

- `COVEY_PROXY_PROFILE`：带主人本人登录的 lark-cli profile，要有 `im:message.p2p_msg:get_as_user`、`im:message.group_msg:get_as_user`、`search:message`、`contact:user:search` 和 `offline_access`。用户 token 的刷新期是 7 天；轮询每分钟都在用它，正常会一直续上，代答关掉超过 7 天会过期。过期后 `lark-cli --profile <它> auth login` 重新授权。第一次授权：`lark-cli --profile <它> auth login --scope "im:message.p2p_msg:get_as_user im:message.group_msg:get_as_user search:message contact:user:search offline_access"`，用主人自己的飞书账号确认；可以就用 `./install` 建的那个 profile（它已有主人的登录，补上这些权限即可）。权限要先在应用的权限管理里开通，「飞书应用待补」卡不管这些。
- 发送器（扩展钩子 `proxy_sender`，见[发送器](proxy.md#发送器)）：没有发送器就没有代答入口。发送器的安装与配置见提供它的扩展的 README；开代答的完整步骤见[代答 · 前置条件与怎么开](proxy.md#前置条件与怎么开)。

代发（[话题以主人身份发消息](proxy.md#代发)）跟着发送器：有发送器就开，`COVEY_OWNER_SEND=0` 关掉。它用同一个 `COVEY_PROXY_PROFILE` 找收件人，另要 `contact:user:search`。

验收页面（`bin/covey_feishu_web.py serve|accept`，见[浏览器服务](testing.md#浏览器服务)）另用一个装了 Playwright 的 Python，例如 `$COVEY_DATA_HOME/proxy-web/venv/bin/python`，代答发送不用它。主人的网页端登录只留 `<state>/proxy/web/profile`（0700）一份，不进备份：

- 别的工具要用就复制一份到自己的运行目录，不要直接打开它（同一个 profile 只能有一个 Chromium）。
- 复制前确认 `<state>/proxy/batches/` 里没有 `status` 为 `sending` 的批次，并排除 `Cache`、`Code Cache`、`Service Worker`、`GPUCache`、`Dawn*Cache`、`IndexedDB`、`Singleton*`。
- 它的缓存超过 200 MiB 时由维护删掉（日志 `proxy web login caches removed: N MiB`），cookie 和登录不受影响；条件见[架构 · 代答](architecture.md#代答)。

发前检查（[代答 · 发前闸门](proxy.md#发前闸门)）：`COVEY_PROXY_REPLY_CHECK` 不设或 `count` 时只记命中（日志 `proxy reply check …`、`<state>/proxy/reply-checks.json`），回复照常发；`hold` 时命中的回复不发，留给你在重新发送卡上看；`off` 不查。先用默认的只记跑一周，看 `reply-checks.json` 的 `recent` 里有多少是误报，再决定开不开 `hold`。

代答的日志行见[排障 · 代答](troubleshooting.md#代答没有回复或没有发出)。

### 敏感词脱敏

脱敏的词表、开关和替换记录在设置卡的「脱敏」标签上，不用配置，所有部署都有；开了[网页工作台](web.md)时，它的设置页也能批量加删词。只有 Claude 的模型能脱敏，话题开了才替换（用法见[使用指南](usage.md)，机制见[架构 · 敏感词脱敏](architecture.md#敏感词脱敏)）。

- 「脱敏」标签（卡的标题“敏感词脱敏”）：顶上写新话题默认开还是关、只对 Claude Code 生效；填词框一次加或删一批（按行，删除要整词一致），替身词自动生成，下面紧跟着一直展开的「试一下」；折叠面板里是开关、替换记录和上游地址。卡上不出现原词，只写首字和字数。“撤销”只记在 Bridge 进程的内存里，重启后就没有了。
- 词表在 `<state>/redaction/config.json`（0600），每轮开始时读，改动下一轮生效；每轮的替换次数记在 `<state>/redaction/turns.jsonl`。「探测」在后台跑一次 `<claude 命令> --gateway-status`，只显示结果、不改配置。

### 手上的事与话题看板

- `COVEY_PINNED_OVERVIEW=1`：在主人私聊里置顶一张「手上的事」汇总卡（见[手上的事](usage.md#手上的事)）。只认 `1`。主人的私聊取 `<state>/owner-chat.json`（主人最近一次私聊机器人时记下），还没有就不发。卡片记录在 `<state>/pinned-overview.json`。置顶用 `im pins create`，机器人发消息的权限就够。日志：`pinned overview sent|pinned|retired …`，失败是 `pinned overview not sent|pin failed|update failed`。
- `COVEY_PINNED_TOPICS=1`：在「手上的事」上面自动 Pin 话题（见[话题看板](reference.md#看板自动-pin-话题)）。只认 `1`，而且要 `COVEY_PINNED_OVERVIEW=1` 也开：由「手上的事」的后台线程管，它那张卡置顶之后才开始 Pin。最多 10 个话题（`app/pins.py` 的 `MAX_PINS`），顺序变了才动，最多每 60 秒一轮。私聊的 `im pins list` 读不到东西，Bridge 只信自己的记录 `<state>/pinned-topics.json`。`<state>/board-priority.json`（话题 → 时间）让话题在本组排最前，由管家的工具写。看板从不撤回消息。日志：`pinned board pin|unpin|move|dismissed message=… topic=… group=…`，失败是 `pinned board failed op=… failures=N`。
- 已读事件：开了 `COVEY_PINNED_TOPICS=1` 时 Bridge 多起一个消费者 `lark-cli event consume im.message.message_read_v1`（后台线程 `topic-seen`，`app/topic_seen.py`）。只认主人读的消息；每条在主人私聊的话题别名里查，查到的话题记下最近一次读到的时间，写进 `<state>/topic-seen.json`（90 天没读的和超出 2000 个的较早话题删掉）。开发者后台要订阅「消息已读」事件，应用要有 `im:message` 和 `im:message:readonly`；缺了消费者打印 `missing_scope` 后退出，每 300 秒重试，其余功能照常，健康检查不看它。

关掉：按[改开关三步](#改开关三步)设成 `0`。已置顶的卡和已 Pin 的话题留在原处，在私聊的 Pin 页里手动取消；记录文件留着不再更新。

### 早晚汇总

`COVEY_DIGEST_TIMES=09:30,23:30`：逗号分隔的 HH:MM，按 Asia/Shanghai，重复的只算一次，写错的跳过并记日志。每到一个时间点，Bridge 在主人私聊的顶层发一张汇总卡（`app/digest.py`、`cards/digest.py`；用户看到什么见[早晚汇总](usage.md#早晚汇总)）。不设或一个合法时间都没有就不起后台线程；菜单「看板」那时只看 `COVEY_BOARD=1`（`./install` 新装的服务写）。

- 记录在 `<state>/digest.json`：最后发出的时间点 `last_slot`、发送中的 `pending`、最近 6 张发出的卡 `sent`。一个时间点只发一次：Bridge 在时间点停着、60 分钟内起来就补发一次，超过就跳过。卡先存再发；没确认的 60 秒后用同一个幂等键再发，最多 3 次。
- 数据从记录读（`questions/`、`jobs/` 的索引），不持记录锁、不调模型，管家话题不列。
- 一天里最后一个时间点是晚间汇总（`last_of_day`），私聊那张多“本周找你 N 次”（`app/weekly_usage.py` 的 `reached`）和有代答发送器时的“今天代答发出 N 条”（`proxy_view`）；开了[记忆](#记忆)时再多“你反复说的”，见下文。群里的汇总没有这几样。
- 菜单「看板」（事件 key `digest_board`）在设了这个变量或 `COVEY_BOARD=1` 时有：发同一张卡、按现在取数，不改 `last_slot`；没有早晚汇总时“做完”列最近一天的。卡的记录在 `<state>/digest-boards/`。要在开发者后台的机器人菜单里加这一项（自动补齐会加）。
- 日志：`digest sent slot=HH:MM`、`digest not sent: nothing to list`、`digest not sent try=N`、`digest not sent after N tries; given up`、`digest card redrawn message=… cleared=N`、`digest board sent`、`digest candidate save|drop id=… state=…`。

### 整理专项

`COVEY_PROJECT_TIDY`（要 `COVEY_PROJECTS=1`；用户看到什么见[整理专项](usage.md#整理专项)，机制见[专项 · 整理专项](projects.md#整理专项)）：

- `suggest`（只提议）：每轮结束时话题自己的模型更新话题要点；到实时时机、早晚汇总的时间点（`COVEY_DIGEST_TIMES`）、或主人手动叫时整理一次。能归进已有专项、把握很高的直接归，收起没事的专项也直接做；新建、合并、拆开、改名都发卡问，主人点了才做。
- `auto`：再加新建专项也直接做（专项卡上留「不要专项」撤回）。主人在提议卡上点了「以后直接建」，效果和 `auto` 一样。
- 不设、`off` 或别的值：关。没有后台线程、管家没有 `projects_tidy`、设置卡没有这一行、每轮的消息里没有话题要点那段，行为和原来一样。

仓库代码里不设就是关（AGENTS.md 规则 4）；`./install` 给新服务写服务清单时，终端里没设的就写上安装器的那组开关（`core/switches.py` 的 `INSTALL`，其中有 `COVEY_PROJECTS=1`、`COVEY_PROJECT_TIDY=suggest`，全部见[默认已开](#默认已开)），终端里设了的（新名旧名都算）不动；已经注册过的服务重跑 `./install` 时保留清单里的设置，不加新默认。要关，按[改开关三步](#改开关三步)设 `COVEY_PROJECT_TIDY=off`。

可调的数（都是正数，写错按默认）：`COVEY_PROJECT_TIDY_DAYS`（7，整理看最近几天的话题）、`COVEY_PROJECT_TIDY_AGE_DAYS`（3，话题跨进第几天算一次实时时机）、`COVEY_PROJECT_TIDY_WORDS`（15，主人在话题里说到第几句算一次）、`COVEY_PROJECT_TIDY_MIN_TOPICS`（5，聊天里的话题少于这个数时不整理）、`COVEY_PROJECT_TIDY_JUDGE_SECONDS`（90，一次判断调用的上限）、`COVEY_PROJECT_TIDY_READ_SECONDS`（60，补一个话题要点的上限）。补话题要点和判断都是一问一答，去[小模型判断](#小模型判断)说的地方：有 Claude Code 时用它的 `COVEY_PROJECT_TIDY_MODEL`（默认 `sonnet`：两者都要读整段对话、说出一件事的本质，小模型不够），走 Claude Harness 自己的包装；没有时用 Codex 或 Antigravity 自己的默认模型（不用它们的轻量模型，理由同上）；设了 `COVEY_JUDGE_GATEWAY=<网关名>:<模型>` 时问那个[模型网关](harnesses.md#模型网关codexpi-与-dsh)（`harnesses.json` 的 `gateways` 或扩展带的网关，用你给它配的个人密钥；这时 `COVEY_PROJECT_TIDY_MODEL` 不管用，模型就是这里写的，选一个读得懂整段对话的）。三处都没有时判断不了，整理卡写“没有能判断的模型（Claude Code、Codex、Antigravity 都没启用，也没设模型网关）”。

### 记忆

- `COVEY_MEMORY=1`（只认 `1`）：打开“记忆”（[管家 · 记忆](butler.md#记忆开关默认关)）。不依赖别的开关：原则一直有，`COVEY_KNOWLEDGE=1` 时知识条目也进来，`COVEY_PROJECTS=1` 且 `COVEY_PROJECT_MEMORY=1` 时专项记忆也进来；话题自己的记忆放在 `<state>/topics/<话题>/memory.json`，打开后才会有。
- 关着（代码的默认；`./install` 新装的服务写 `COVEY_MEMORY=1`，见[默认已开](#默认已开)）：规则、续接提醒、答案卡和任务记录都和没有这个功能时一样，不读不写话题的 `memory.json`，设置卡没有「记忆」标签。
- 开着时设置卡多一个「记忆」标签（`app/memory_panel.py`）：按范围列出每一条、能删、能把原则标成常驻（`principles.json` 里那一条多 `"pinned": true`，每组最多 8 条，放不下时也照带），专项和话题里你说的那条能“升为全局”，并显示选中工作区下一轮会带上的那一块和每个范围的余量。
- 升为全局：答案卡上“记下了”那一行（管这个专项、管这个话题的）和设置卡「记忆」里都有这个按钮。点了把这一条记成一条通用的原则（`principles.json` 的 `owner`，以后你自己的每一轮都带），专项或话题里原来那条留墓碑；答案卡那一行改成“管全局”，再点“不对”删掉的是这条原则。来自开着脱敏的话题的那条不给升（它只给开着脱敏的话题读），它总结的也不给升。日志：`memory line promoted to a principle job=#…`。
- 开着且设了[早晚汇总](#早晚汇总)时，每天的晚间汇总多一节“你反复说的”（`app/memory_candidates.py`）：从那之前 24 小时里结束的普通话题（不读开了脱敏的话题、管家话题、代答话题，只读主人自己那一轮的原话里带纠正字眼的句子）找主人在两个以上话题里重复说的纠正，最多 3 条，每天看一次。分组用小模型（[小模型判断](#小模型判断)：有 Claude Code 时是 Haiku，没有时是 Codex 或 Antigravity 的轻量模型，设了网关时是网关的；最多 30 秒）；哪个都没有或调用失败时只按“几乎一样的话”分组。点「记下」才记成一条原则（来源话题都在一个工作区就记到那个工作区，否则通用），点「不用」以后不再提同一句；记录在 `<state>/memory-candidates.json`。日志：`memory candidates found=N via=model|rules sentences=N`、`memory candidates none: …`、`memory candidates judge failed reason=…`，不写原话。
- 关掉：按[改开关三步](#改开关三步)设成 `0`；已经写下的记忆留着，标了常驻的原则在原则块里照样不被挤掉。
- 日志：`memory lines written=N of M job=#…`、`memory lines ignored reason=… job=#…`、`memory lines failed job=#…`。

### 小模型判断

网页语义搜索可单独设 `COVEY_WEB_SEMANTIC_CLAUDE_MODEL=<完整模型名>`，通过已启用的 Claude Code 调用该模型（含其兼容网关的完整路由名）。只对搜索覆盖下述共享选择；不改变其他小模型功能。未配置或留空时沿用共享选择。详见[网页工作台](web.md#搜索专用模型)。

整理专项、“我本来想找你的事”（`COVEY_PATROL`）、同时做几件事的分流、晚间的“你反复说的”和任务卡上的“看看”都是一问一答的小判断：给一段 JSON，要一行 JSON，不用工具、不留会话，到点连进程组一起杀掉。它们去哪问由 `app/track_judge.py` 的 `tools` 和 `ask` 定，和管家用哪个 Harness 无关：

1. 设了 `COVEY_JUDGE_GATEWAY=<网关名>:<模型>`：问这个模型网关，Claude Code 开着也一样（以前只在没有 Claude Code 时才用它）。
2. 启用了 Claude Code：问它，和以前一样（Haiku，有待命进程，同时做几件事的分流一般 1 到 3 秒；整理专项用 `COVEY_PROJECT_TIDY_MODEL`）。
3. 都没有时问启用了的 Codex，再没有问 Antigravity，用它们自己的命令行一次一问（`core/harness.py` 的 `ask_once`）：
   - Codex：`codex exec --ephemeral`，只读沙箱，在一个自己的 `CODEX_HOME` 里（只有登录和模型供应商，没有你的 MCP 服务、规则、hook、插件、记忆和全局 `AGENTS.md`），不开 shell 和子 Agent，问题从标准输入进（`backends/codex/judge.py`）。
   - Antigravity：在一个临时主目录里跑（只链着登录，对话和日志跟着临时目录删掉，不留在你的 `~/.gemini`），不带 `--dangerously-skip-permissions`，再加一层不许写文件、跑命令、读网址的规则（`backends/agy/judge.py`）；没登录时直接算失败，不等它一分钟的浏览器登录。
   - 模型：轻量的判断用目录里名字或说明写着是轻量的第一个（Codex 如 `gpt-6-luna`，Antigravity 如 `gemini-3.8-flash`），最低一档思考；整理专项用它们自己的默认模型。`COVEY_JUDGE_CODEX_MODEL`、`COVEY_JUDGE_AGY_MODEL` 可以指定。
   - 慢：实测一次 6 到 12 秒（大半是命令行自己起来的时间），所以同时做几件事的分流在这里最多等 10 秒（`COVEY_TRACK_JUDGE_MS` 设了就按它），超时按新开一件，这段时间这句话等着分流。嫌慢就设上面的网关。
4. 哪个都没有：这些判断不做（`no_backend`），各自照原来的退路：分流按新开一件，整理卡写为什么，候选只按规则分组。

脱敏话题的内容哪里都不送；日志只记原因、毫秒和问的是谁（`via=claude|gateway|codex|agy`），不记你的原话。

### 新话题带上最近话题的要点

`COVEY_WORKSPACE_GISTS=3`（`1` 到 `10`，其他值都是关）：一个话题的新会话开始时，规则里多一块“工作区 X 最近几个话题的要点”，是同一个聊天、同一个工作区里最近有过任务的这么多个别的话题的[话题要点](projects.md#整理专项)（本质和现在的目标，每个话题一行），让新话题知道这个工作区最近在忙什么（`app/workspace_gists.py`，块的开头一句在 `app/prompts.py` 的 `WORKSPACE_GISTS_HEAD`）。

- 只给新会话的规则，续接的轮次不带，所以一个会话的规则不会跟着别的话题变。
- 只在主人自己的一轮、普通话题里带；管家的话题、代答话题不带。只看同一个聊天的话题：群里的话题不会读到私聊的要点，反过来也一样。开了脱敏的话题的要点只给开了脱敏的话题。
- 话题要点是整理专项（`COVEY_PROJECT_TIDY`）开着时每轮写的；没有要点的话题跳过，所以整理专项关着时这一块总是空的。只看最近 14 天有过任务的话题。
- 不设（默认）：规则和原来逐字相同。设置卡「能做什么」里有这一行。

### 知识条目与历史搜索

两个变量互相独立，都只在主人自己的部署里设（`./install` 新装的服务写 `COVEY_KNOWLEDGE=1`，见[默认已开](#默认已开)）；没设时不建目录、不改规则和提示词、管家的工具清单里没有对应的工具、汇总里没有这一节。设计和实现见[管家 · 知识库](butler.md#知识库)，主人怎么用见[使用指南 · 知识条目](usage.md#知识条目)。

- `COVEY_KNOWLEDGE=1`（只认 `1`）：打开知识条目。记录在 `<state>/knowledge/`；管家多 `knowledge_save`、`knowledge_update`、`knowledge_drop`、`knowledge_search`；每个话题的新会话带上条目，续接的会话只补上一轮之后新增或改动的；主人在话题里明确说“记一下 / 记住 / 记下来”时，Bridge 在那一轮结束后把检查点的 `remember` 记下来；早晚汇总多“新记的知识”。
- `COVEY_HISTORY_CMD=/absolute/path/to/kb-history`：历史搜索命令的**绝对路径**（相对路径等于没设）。设了以后，主人自己的话题规则里多一行“要查以前做过的事用 `<命令> search <一句话>`”，管家多 `history_search`（跑 `<命令> search [--workspace W] [--since Nd] -- <一句话>`，自己的进程组里最多等 70 秒，超时整组杀，输出最多 20 KB）。命令本身不在这个仓库。
- 关掉：按[改开关三步](#改开关三步)设成 `0`；已经写下的 `knowledge/` 留着。
- 日志：`knowledge remember written=N job=#…`、`knowledge remember ignored reason=… job=#…`、`knowledge remember failed job=#…`；管家工具的 `main tool name=knowledge_save …`。

### 管家

`COVEY_BUTLER` 决定部署允不允许管家（私聊模式“管家”，见[管家](butler.md#私聊模式)和[使用指南 · 管家](usage.md#管家)）：

- `0`：不允许。不起后台线程、不改消息路由，设置卡没有管家的标签。
- 不设或 `1`：允许。用不用由主人在设置卡上选的模式定（`<state>/main-thread.json` 的 `mode`），改模式不用重启。新部署第一次启动写成管家，日志 `main thread mode settled mode=agent|topics`。
- 管家的设置在 `<state>/main-thread.json`，工具请求在 `<state>/main-thread/requests/`。管家的会话没选 Harness 时用 Claude Code，没启用 Claude Code 时用启用了的 Codex 或 Antigravity，再没有时 Pi、DeepSeek Harness（`app/butler_harness.py`）；设置卡「配置」页的管家一段可以换（`harness`，见[管家 · 换 Harness](butler.md#换-harness)）。Claude Code 没调通的新装，`./install` 在服务第一次启动前写好调通的那个，如 `"harness": "codex"`（`core/butler_settings.py` 的 `preset_harness`，文件里已经有 Harness 的不动）。
- `main-thread.json` 里旧的 `"desk_topics": true` 读到也按 `false` 处理，启动时记一行 warning，见[已下线的功能与旧配置](legacy.md)。
- 开着专项（`COVEY_PROJECTS=1`）时，话题能把只有管家能办的事转给管家（检查点 `ask_butler`，记录在 `<state>/butler-asks/`），没有单独的开关，见[在话题里说开专项](projects.md#在话题里说开专项)。

### 幕僚长模型

开了专项后，飞书设置卡和网页「设置 → 配置」里，「专项负责人」下方是「幕僚长」。选 Harness 后可改供应商、模型和思考预算。两端读写同一份 `main-thread.json`，`steward` 和 `lead` 一样保存 `harness`、`model`、`effort`。没有 `steward` 或选回「跟随专项负责人」时，沿用专项负责人设置。

新建时先看你点名的模型，再依次看幕僚长、专项负责人和管家。只用能接 Bridge 工具的 Harness，管家开了脱敏时也必须支持脱敏。改默认值不改变已有委托；已有的在专项卡或网页点「换配置」。见[幕僚长](projects.md#幕僚长)。

网页「设置 → 模型默认 → 幕僚长」的模型选项下还可以改称呼、行事风格和补充特性。点「保存偏好」后，已有幕僚长也从下一轮起使用新偏好。飞书设置卡展开「幕僚长」可看称呼和风格，不展示补充全文。

这三项保存在同一个 `steward` 段。称呼（`name`）去掉首尾空白后须为 2 至 12 个连续汉字，不能用角色名、指令或「明天」「试试」等有歧义的说法，也不能与在做、暂停的普通专项重名；行事风格（`persona`）可选库克、肖特韦尔、格鲁夫、贝索斯、芒格、荀彧或张良；补充特性（`traits`）最多三百字。清空称呼和补充特性，选回「标准幕僚长」并保存，即可恢复默认，不改变模型。

### 管家规则

`COVEY_BUTLER_RULES=1`（只认 `1`）：管家的规则里，“只读的、一两分钟能做完的自己做完直接答”和“可能超过一两分钟的交给话题”这两条换成管家规则：几秒能答完的直接答，要查、要跑、要改、预计超过半分钟的用 `topic_start`、`topic_send` 派给话题，对主人只说一句放到哪个 T 号、大概多久。主人明确说“你直接做”时例外。`topic_start` 的工具说明也换成同样的说法（Bridge 把变量交给管家会话里的 MCP 服务，由它列工具）。其余规则一条不动；没设时每轮提示词和工具说明都和原来逐字节相同（`tests/golden/butler_prompt.txt`）。规则全文和旧会话什么时候用上新规则，见[管家 · 管家规则](butler.md#管家规则)。

- 打开、关掉都按[改开关三步](#改开关三步)做：设 `COVEY_BUTLER_RULES=1` 或 `0`。
- 不影响话题的规则、工具清单（只换 `topic_start` 的说明）和卡片；跑过 `CARD_AFTER`（90 秒）才出卡的兜底照旧，没有另设变量。

### 派发卡

`COVEY_DISPATCH_CARD=1`（只认 `1`）：管家用 `topic_send` 把一件事转给已有话题后，在主人那条提问下面发一张**活卡片**（回复到提问、进它的串，聊天区顶层只留管家的回答；`topic_start`、`topic_fork` 开新话题时不发：话题串挂在提问下面，或它的话题卡就在顶层；带 `project` 的转交照旧发在顶层，顶上“你问”块链到提问）：卡头是话题的 T 号和标题加状态（在做、等你、做完、失败、已停），一行灰字写开始时间和用时，折叠面板“进度”写工作区和当前步骤，下面是输入/输出灰框，按钮是补充、停止、打开话题。`dispatch_cards` 后台线程每秒读一次话题的任务记录，内容变了且离上次写超过 2.5 秒才整卡刷新一次。话题的结论回带发出后，卡缩成一行“✅ 做完 · 看结论 ›”（链到聊天区的结论），之后不再刷新。说明见[管家 · 派发卡](butler.md#派发卡开关默认关)。

- 打开、关掉都按[改开关三步](#改开关三步)做：设 `COVEY_DISPATCH_CARD=1` 或 `0`；关着时不起后台线程、不发这张卡，话题的任务卡、回带和小卡（`hook_card`）和原来一样。
- 记录在 `<state>/main-thread/dispatch/`，7 天没动的由维护删。

### 群聊免@

`COVEY_GROUP_ALL_MESSAGES=1`：主人可以按群选谁说话不用 @ 机器人（见[在群里用](usage.md#在群里用)）。只认 `1`。

- 要先给应用开通 `im:message.group_msg`（获取群组中所有消息，敏感权限，可能要企业管理员审批）和 `im:chat.members:read`（选人时列群成员），并发布新版本。
- 设置记在 `<state>/groups/<…>.json` 的 `free_talk`、`free_talk_members`。不设变量时卡上没有免@，这些设置不生效。
- 开通权限后机器人所在每个群的全部消息都会推给 Bridge：没人免@ 的消息在准入一步丢掉，不写历史、不记日志。日志：`group chat=… free_talk=…`；被拒的免@ 消息是 `ignored message … reason=for_others|proxy_chat`。

### 群成员只读

群聊卡上每个已启用的群都可以“设为只读”：群成员（不是你）开的任务只能读文件和搜索（Claude 只有 Read、Grep、Glob，不挂你的 MCP；Codex 用只读沙箱；别的 Harness 做不到，这一轮不启动），你自己的消息照旧。选过的群记在 `<state>/groups/<…>.json` 的 `member_mode`。

`COVEY_GROUP_MEMBERS=read`：没在群聊卡上选过的群也按只读（启用确认卡照这个写）；不设或别的值是 `full`，和以前一样。卡上选过的以卡上为准。日志：`group chat=… member_mode=…`、每轮 `turn limit job=#N limit=read`。

### 多设备（开发中，默认关）

让话题在另一台机器（Linux，经 ssh）上工作，而不是在 Bridge 所在的机器上。设备上能跑 Claude Code、Codex 和 Antigravity 的话题；默认关，真机验收在进行。结构、连接、离线恢复和文件进出见[架构 · 设备](architecture.md#设备多设备默认关)，Harness 在设备上的差别见[Harness 说明](harnesses.md#在设备上运行)。

**打开**：`COVEY_DEVICES=1`，再写 `devices.json`（`$COVEY_DATA_HOME/devices.json`，或 `COVEY_DEVICES_FILE` 指的文件），改完文件重启。设备要能从 Bridge 所在的机器免密 ssh 过去，而且 `known_hosts` 里已经有它的主机密钥（先手动 `ssh` 一次）：Covey 从不问密码。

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
| `ssh.host` | `~/.ssh/config` 里的别名或 `user@host`。不能有空格，不能以 `-` 开头 |
| `ssh.options` | 追加的 ssh 参数（`-J` 跳板、`-p`、`-i` 等）。Covey 自己的选项排在前面，这里改不掉它们 |
| `ssh.python` | 设备上的解释器，默认 `python3`（3.9 起） |
| `harnesses` | 这台设备上要用的 Harness：`claude`、`codex`、`agy` 的子集（`core/roster.py` 里 `devices` 为真的，扩展的 Harness 也看这一列），不写时是 `claude`、`codex`。`pi`、`dsh` 不能写，配置报错时点名（原因见 [Harness 说明](harnesses.md#在设备上运行)） |
| `env` | 只写要覆盖设备环境档案的变量（比如这台机器出网要的代理）。值里不能带 `user:密码@` |
| `login_shell` | `true` 时自检再用登录 shell 取一次环境变量（`.bashrc` 里设的代理）。默认 `false` |
| `spaces` | 谁可以用这台设备：`owner_private`（默认，主人私聊）、`personal_groups`、`team`（显式写才开）。代答群和没绑定的群永远不能用 |

**用**：主人在启动卡「其他目录…」或设置卡「工作区」页「＋ 添加工作区…」的目录浏览器里输入 `gpu1:/home/me/proj`，登记成一个设备工作区（名字取 `别名-目录名`），开话题时选它。设备没答复、目录不存在、别名不在 `devices.json` 里都当场报错。管家和专项负责人也能把话题开在设备工作区（[管家 · 开话题](butler.md#开话题转交分叉)）：开之前一样查设备名单、`spaces`、声明的 Harness 和目录，查不过就不开，回复写明原因。

**自检**：`python3 -B bin/covey_devices.py --state-dir "$STATE_DIR" check gpu1`（`list` 只打印每台设备最近一次的结果），新加设备、改了 ssh 或代理设置后跑一次，见[运维 · 设备自检](operations.md#设备自检)。失败时写明是哪一步：连不上、没装、没登录、超时，或连不上模型服务（去哪里设 `HTTPS_PROXY`）。

**已知限制**：
- 只有 Linux 设备真机验证过；能上设备的是 Claude Code、Codex 和 Antigravity，Pi 和 dsh 不能。Antigravity 在设备上用设备自己的 Google 登录（没登录时这一轮当场拒绝），不能执行中补充（下一轮再说）。
- 设备上的话题没有回退、压缩、下载请求与结果、敏感词脱敏和分叉（按钮不出现）；开着脱敏的话题在设备上的一轮直接拒绝。
- 管家自己的工作区不能是设备；专项开在设备工作区时，负责人留在 Bridge 本机，专项的话题开在设备上。不能用「独立 worktree」（管家设置是独立 worktree 时，设备话题出预选原目录的启动卡），换配置不生成旧模型的摘要。
- 任务卡和答案卡不显示改动摘要；产物只能是设备工作区里的文件（目录请打包）；回复里指向设备文件的 Markdown 图片不上传。
- 设置卡上设备的状态行读的是最近一次自检的结果，不会自己去自检。

### 节点与机器状况（默认关）

设了 `COVEY_NODE_LISTEN` 才有：每台机器（本机和加进来的设备）上一个常驻的节点，每 10 秒报一次 CPU、内存、盘、GPU 和占用最多的进程，出事时发告警卡。结构、连接协议和记录见[架构 · 节点](architecture.md#节点默认关)。

- **监听**：`COVEY_NODE_LISTEN='[::]:$RESERVED_PORT'`（`[::]:端口`、`IPv4:端口` 或只写端口；`$名字`、`${名字}` 每次启动时从环境里取值，平台按机器分配端口时用单引号原样存进清单）。节点主动连这个端口（TLS，Hub 自签证书，节点按证书指纹认 Hub），设备上不开端口。设备连不到 Hub 推算的地址时用 `COVEY_NODE_ADDRESS=主机:端口` 指定。
- **本机**：开了就有一个本机节点（显示为“本机”），由 Bridge 每分钟确认在跑、没在跑就拉起；它独立于 Bridge 运行，样本先写本地盘（`~/.covey/node/data/`，最多 256 MiB、7 天）。
- **加设备**：设置卡的「设备」页给出一行命令（`curl … | python3 -`，口令 30 分钟有效、只能用一次），在设备上执行，节点就装好、写自启并连上来；Hub 能 ssh 进去的设备也可以在那里直接装。
- **告警**：内存工作集到上限的 90% 持续 1 分钟、发生 OOM、盘用到 90%、试写数据根失败、设备 10 分钟没消息。能对上任务的内存告警发到那个话题，其余发到私聊；恢复后原卡改成“已恢复”；每小时最多 6 张。开着时[内存看门狗](operations.md#内存看门狗)的“容器匿名内存”告警不再发（同一件事不收两张卡），它杀失控搜索进程的告警照发。
- **移除**：在设置卡「设备」页移除，节点下次连上来（或在线时立刻）删掉自启和 `~/.covey/node/` 后退出。

### 飞书 SDK 与直连

- `COVEY_CARD_TRANSPORT=sdk`：CardKit 卡片接口、消息的发送和回复、读消息详情都用常驻的 `lark-oapi` 客户端；上传文件和图片、转发话题等只有 lark-cli 做得了的仍走 lark-cli（见[投递、重投与 outbox](architecture.md#投递重投与-outbox)）。先在运行 Bridge 的那个 Python 里 `python3 -m pip install '.[feishu-sdk]'`。SDK 只支持显式命名的 profile，应用密钥只在内存里读取。macOS 使用原生钥匙串的部署，在服务账号的登录钥匙串中为该应用创建一项通用密码：服务名 `covey.feishu-sdk`，账户名为该 profile 的 App ID，密码为该应用的 App Secret。可通过本机“钥匙串访问”录入。轮换后重启 Bridge，使各进程的 SDK 客户端重新取值。请求发出前取不到凭据时退回 CLI（日志 `CardKit SDK unavailable locally; using CLI`）；请求已发出后不换传输重发。
- `COVEY_EVENT_TRANSPORT=sdk`：Bridge 不起 lark-cli 的事件消费者，用一个 `lark_oapi` WebSocket 长连接收四类事件（消息、卡片点击、机器人菜单、已读回执），卡片点击在应答里立刻回 toast“收到”。Bridge 重启时它在核对完身份后就连上，启动恢复期间的点击和消息先收下（点击回“收到，机器人刚重启，稍后处理”），恢复做完再处理。收下的消息和点击处理完之前一直记在状态目录的 `event-spool/`，停止、重启或崩溃时还没处理的，下次启动先补处理（消息 24 小时内、点击 10 分钟内、菜单 2 分钟内的），不会重复建任务。同一个应用只能有一个事件长连接，所以**打开后四类事件全走 SDK**，同时也不能在别处再跑这个应用的 `lark-cli event consume`。置顶功能关闭时，已读线程只消费回执；打开置顶时才更新话题已读记录。依赖同上（`.[feishu-sdk]`），要显式命名的 profile。切回：去掉这个变量（或设 `cli`）并重启 Bridge。细节见[事件长连接走 SDK](architecture.md#事件长连接走-sdk默认关)。
- `COVEY_FEISHU_DIRECT`：默认直连飞书开放平台，`0`（也认 `false`、`no`、`off`）时都走环境里的代理。直连时 Bridge 启动先试一次连 `open.feishu.cn:443`（lark 品牌是 `open.larksuite.com`），连得上就把它加进本进程的 `no_proxy`、`NO_PROXY`，之后的子进程都继承，日志 `Feishu direct: lark-cli reaches open.feishu.cn without the proxy`；连不上记 `Feishu direct unavailable (<异常类型>); lark-cli keeps the proxy`，环境不动。事件端点发现使用 HTTPS。在 `lark-oapi==1.7.4` 搭配 `websockets==15.0.1` 时，SDK 显式直连返回的 WSS 主机，因此开关切换前还要验证该主机的直连 TLS。

### 其他

- `COVEY_APP_CHECK=0`：不检查飞书应用、不发「飞书应用待补」卡。检查和补齐见[自动补齐飞书应用](feishu-app.md#自动补齐飞书应用)。
- `COVEY_REVIEW=1`：改了代码的一轮（`core/diff.py` 记到改了文件，或检查点的 `delivery` 写了提交号），答案卡和回带卡的灰框下面多一个「独立复核」（`app/review.py`）。只在主人点了才开话题，从不自己开；用什么模型在设置卡「配置」页的“独立复核”一段选（存 `main-thread.json` 的 `review`，不选是自动挑），开关打开时这一段才出现；不设就没有这个按钮，已发出的卡上的按钮点了照样开（开关只管画不画）。设备上的话题不给。
- `COVEY_TURN_EXPORT=1`：结束的任务卡底部多一个「下载请求与结果」（`app/turn_export.py`），点了把这一轮发给模型的请求和模型的回答打包成文件传到云空间；只有 Claude Code 和 Codex 有。不设就没有这个按钮（任务卡只留本轮请求和执行过程），已发出的卡上的按钮点了照样打包。
- `--health-timeout`：`launch` 的参数，默认 120 秒，0 关闭。Bridge 本地健康接口连续这么久没有响应就替换进程。bootstrap 不传它，所以经 bootstrap 注册的都是 120。
- `COVEY_PRIVACY_DENYLIST`（只给 `scripts/privacy_check.py` 读，Bridge 本身不读）：指向仓库外的文本文件，每行一个公司域名或内部名词，隐私检查按它查；不设就只查通用规则，扩展里放有一份，见[隐私检查](testing.md#隐私检查)。

## 环境变量与选项一览

**命名**：设置的名字是 `COVEY_<X>`，旧名 `LARK_BRIDGE_<X>` 照常生效，不用改任何配置（`covey/core/env.py` 的 `get` 先读新名；只设了旧名时 stderr 记一行弃用）。下表只写新名，每一行的旧名就是把 `COVEY_` 换成 `LARK_BRIDGE_`；管家改名时连名字一起改了的七个开关在行里注明旧名，读取顺序是 `COVEY_<新>`、`COVEY_MAIN_<旧>`、`LARK_BRIDGE_MAIN_<旧>`（`core/env.py` 的 `RENAMED`）。改名之后才有的开关（`core/env.py` 的 `BORN_NEW`）没有旧名。`LARK_<HARNESS>_BRIDGE_*` 这类 Harness 自己的前缀不变。服务清单为什么还存旧名、子进程拿到哪些写法，见[已下线的功能与旧配置 · 环境变量的旧名](compat.md#环境变量的旧名)。

代码在 `covey/` 和 `bin/` 里读的每个环境变量和命令行参数都列在这里，`tests/test_structure.py` 的 `InventoryTest` 核对：代码读了就要有一行，行里写出读它的文件；表里写了的代码也要读。不列 `HOME`、`PATH`、`PYTHONPATH`、`XDG_CONFIG_HOME`、`NO_PROXY`/`no_proxy` 这类系统变量。不再读取的环境变量不在表里，只有两个权限变量还为拦截而读（见[不再读取的变量](legacy.md#不再读取的变量)）。

| 环境变量 | 谁读 | 默认 | 弃用 |
| --- | --- | --- | --- |
| `COVEY_DATA_HOME` | `core/paths.py`、`service/doctor.py`（体检里自托管网页的数据根）、`service/web_selfhost.py`（`wanted`：自托管网页的数据放它下面的 `web/`）、`core/devices.py`（找 `devices.json`）、`core/extensions.py`（找本部署启用、停用的扩展 `extensions/enabled`）、`feishu/sdk.py`（跨进程共享 `tenant_access_token` 原子缓存目录 `tmp/`） | 按 [数据目录](operations.md#数据目录) 推算 | 否 |
| `COVEY_SERVICE_ROOT` | `core/paths.py` | `<数据根>/bridge-services` | 否 |
| `COVEY_REVIEW` | `app/review.py`（`enabled`，`buttons` 据此画按钮） | 关（`./install` 新装的服务写 `1`）；`1`：改了代码的答案卡和回带卡多「独立复核」 | 否 |
| `COVEY_TURN_EXPORT` | `app/turn_export.py`（`enabled`，`attach_export_controls` 据此加按钮） | 关；`1`：结束的任务卡多「下载请求与结果」 | 否 |
| `COVEY_STATE_DIR`；`LARK_CLAUDE_BRIDGE_STATE_DIR`、`LARK_DSH_BRIDGE_STATE_DIR`、`LARK_PI_BRIDGE_STATE_DIR`、`COVEY_AGY_STATE_DIR` | `app/harnesses.py`（只有默认 Harness 读，其余总用 Bridge 的 `--state-dir`） | `<数据根>/<Harness 的目录名>` | 否 |
| `COVEY_PROFILE` | `backends/codex/bridge.py`、`backends/dsh/bridge.py`、`backends/pi/bridge.py`、`backends/agy/bridge.py`（Bridge 的 `--profile`） | 空：lark-cli 的默认 profile | 否 |
| `COVEY_MESSAGE_FORMAT`、`LARK_CLAUDE_BRIDGE_MESSAGE_FORMAT`、`LARK_DSH_BRIDGE_MESSAGE_FORMAT`、`LARK_PI_BRIDGE_MESSAGE_FORMAT`、`COVEY_AGY_MESSAGE_FORMAT` | `feishu/messenger.py`（各 Harness 发消息时读） | `markdown` | 否 |
| `COVEY_MESSAGE_CHUNK_LIMIT`、`LARK_CLAUDE_BRIDGE_MESSAGE_CHUNK_LIMIT`、`LARK_DSH_BRIDGE_MESSAGE_CHUNK_LIMIT`、`LARK_PI_BRIDGE_MESSAGE_CHUNK_LIMIT`、`COVEY_AGY_MESSAGE_CHUNK_LIMIT` | `feishu/messenger.py` | 12000 | 否 |
| `COVEY_CARD_TRANSPORT` | `feishu/sdk.py`（`enabled()`） | 空：lark-cli；`sdk` 走 SDK | 否 |
| `COVEY_EVENT_TRANSPORT` | `feishu/ws_intake.py`（`enabled()`） | 空：lark-cli 的事件消费者；`sdk` 走 SDK 长连接 | 否 |
| `COVEY_FEISHU_DIRECT` | `feishu/sdk.py` | 开：直连飞书，`0` 走代理 | 否 |
| `LARKSUITE_CLI_DATA_DIR` | `feishu/sdk.py`（找 lark-cli 的凭据） | `~/.local/share` | 否 |
| `COVEY_OUTGOING_MEDIA_DIRS` | `feishu/outgoing_images.py` | 空 | 否 |
| `COVEY_ACCEPT_CHATS` | `feishu/web_service.py`（验收页面，`accept_chats`） | 空：验收页面不打开、不操作任何会话。做真机验收时写验收用的会话标题，逗号分隔，设在起验收服务的那个进程的环境里 | 否 |
| `COVEY_FEISHU_WEB_HOST` | `feishu/web_client.py` | 扩展的 `web_tenant_domain`，没有时 `open.feishu.cn` | 否 |
| `PLAYWRIGHT_BROWSERS_PATH` | `feishu/web_client.py`（验收页面的浏览器）、`feishu/app_console.py`（开发者后台的浏览器）、`feishu/install_browser.py`（`./install` 的浏览器会话）、`core/browser_env.py`（定位与 `launch.json`） | `<数据根>/browsers`（存在时），否则 `~/.cache/ms-playwright`（`./install` 设成 `<数据根>/browsers`） | 否 |
| `COVEY_BROWSER_EXECUTABLE` | `feishu/web_client.py`（`launch`）、`core/browser_env.py`、`service/browser_setup.py` | 空：用 Playwright 下载的 Chromium；`./install` 发现机器上已有 Chrome/Chromium 时写进 `<数据根>/browsers/launch.json` | 否 |
| `LD_LIBRARY_PATH` | `core/browser_env.py`、`service/browser_setup.py`（无 root 缺 Chromium 系统库时，把 `<数据根>/browsers/syslibs/` 下解出的库目录加在前面，只给浏览器进程） | 不动 | 否 |
| `TMPDIR` | `service/browser_setup.py`（监视浏览器下载有没有进展的临时目录；`./install` 设成 `<数据根>/tmp`） | `<数据根>/tmp` | 否 |
| `ANTHROPIC_BASE_URL` | `app/redaction_panel.py`（「探测」）、`backends/claude/redaction.py`（脱敏中继的上游）、`service/manager.py`（在一轮的 shell 里拉起 Manager 时，指向本机的地址是那一轮自己的中继，连同旁边两把占位密钥都不带进 Manager） | 空 | 否 |
| `COVEY_PINNED_OVERVIEW` | `app/overview.py`（`app/pins.py` 的 `laid` 也读：两个开关都开时看板记录的规则才算数；`app/prompts.py` 的 `area_rule` 也读：开着才在管家规则里说“进度主人看 Pin”） | 关；`1` 开 | 否 |
| `COVEY_HARNESS_PROBE` | `app/availability.py`（`PROBE_ENV`；探测本身在 `core/harness_probe.py`） | 关；开了才在可用性检查里对 Claude、Codex 各做一次真实调用（缓存 6 小时，失败 10 分钟），没登录时启动卡上不给这个 Harness | 否 |
| `COVEY_GROUP_ALL_MESSAGES` | `app/access.py`（`free_talk_on`；群聊卡 `app/group_manager.py` 经它） | 关；`1` 开（还要应用开通 `im:message.group_msg`） | 否 |
| `COVEY_GROUP_MEMBERS` | `app/access.py`（`members_default`；群聊卡、启用确认卡和 `app/tool_limits.py` 经它） | `full`：没在群聊卡上选过的群，群成员的任务和你的一样；`read`：这些群的群成员任务只读（见[群成员只读](#群成员只读)） | 否 |
| `COVEY_DIGEST_TIMES` | `app/digest.py`、`core/app_manifest.py`（有它或 `COVEY_BOARD=1` 才要菜单「看板」）、`app/tidy_run.py`（`scheduled`：整理专项的定时也按这些时间）、`core/quiet_hours.py`（`COVEY_QUIET_HOURS` 没设时，夜里是最后一个时间到第一个时间） | 空：不发早晚汇总，整理专项也没有定时的一次 | 否 |
| `COVEY_BOARD` | `core/app_manifest.py`（`board_switch`：`required` 据此要菜单「看板」，`app/digest.py` 的 `menu_items` 据此加这一项） | 关：菜单「看板」跟着早晚汇总，设了 `COVEY_DIGEST_TIMES` 才有，和原来一样；`1`：没有早晚汇总也有。`./install` 新装的服务写 `1`（`core/switches.py` 的 `INSTALL`） | 否 |
| `COVEY_REVISIT` | `core/revisits.py`（`enabled`：`app/revisits.py` 的 `revisits` 后台线程、`app/runs.py` 普通话题每轮的规则行、`app/digest.py` 看板的“到点回来看”一组都看它；任务进程里 `app/turn_delivery.py` 据此决定没有变化的那一轮不发；`app/revisit_hint.py` 据此决定说了稍后的答案卡下面有没有「约 30 分钟后回来看」，提示那一行不看开关） | 关（`./install` 新装的服务写 `1`）：检查点里的 `revisit` 不读，不写 `revisits/`，和原来一样；`1` 开，见[到点回来看](usage.md#到点回来看) | 否 |
| `COVEY_SCHEDULED_TOPICS` | `core/scheduled_topics.py`（`enabled`、`config_path`、`app/scheduled_topics.py` 的 `scheduled-topics` 后台线程） | 关（空/`0`/`off`/`false`/`no`）：不起后台线程、不读配置、不改既有行为；`1` 读 `<state>/scheduled-topics.json`，或直接写 JSON 配置文件路径，按 `Asia/Shanghai` 星期与 `HH:MM` 自动开新话题并直接开工，可选归入指定专项成员并重置连续唤醒计数 | 否 |
| `COVEY_COLLAB` | `core/turn_source.py`（`enabled`：`refusal` 据此决定协作轮跑不跑；问它的有 `app/job_dispatch.py` 的 `refuse_source`，`app/worker.py` 开跑前）、`app/collab_flow.py`（线程、规则行、检查点的 `collab_ask`）、`app/collab_checks.py`（预检）；负责人这一侧也问 `turn_source.enabled`：`app/project_lead.py`（协作职责规则、状态包的目标检查表和缺口、记忆条目 id、收件箱分组）、`app/project_tools.py`（`project_checklist`、`project_finish` 的 `checklist_gate`、`project_answer` 的依据）、`app/project_loop.py`（回执合批、收尾回执的检查表一句）；`core/butler.py`（`mcp_config` 只在负责人的任务里把它交给 MCP 服务）、`core/butler_tool_specs.py`（`lead_tools`：据此列 `project_checklist`、`project_answer` 要 `evidence`） | 关：不派发协作轮、不起线程、不加规则行，负责人的规则、状态包、工具和收尾都和原来一样；`1`：Bridge、任务进程、后端三方都支持时派发（见[多参与者协作](architecture.md#多参与者协作开发中默认关)），负责人对照目标检查表跟进、替主人答题要写依据（见[负责人对照目标跟进](projects.md#负责人对照目标跟进)） | 否 |
| `COVEY_COLLAB_QUEUE_SECONDS` | `core/collab_records.py`（`queue_seconds`：一次咨询等接收方空出来的时限） | 600 | 否 |
| `COVEY_COLLAB_WINDOW_SECONDS` | `core/collab_records.py`（`window_seconds`：一次协作的整个时限，到了没答复的咨询到期） | 1800 | 否 |
| `COVEY_PROJECT_GATHER_SECONDS` | `app/project_loop.py`（`gather_seconds`） | 120 秒（0 至小于 3600，0 关掉这层等待）。仍有同专项话题在跑时，话题优先从最早普通完成回执起等一窗，协作从最新回执起等一窗且最早至多等两窗（默认 240 秒）。提问、阻塞、失败不参与合批。建议最长等待不超过 300 秒 | 否 |
| `COVEY_PROJECT_BATCH_SECONDS` | `app/project_loop.py`（`batch_seconds`：`ProjectLoop.look` 的 `settling`） | 20：开了 `COVEY_COLLAB` 时，话题结束这类普通回执攒这么多秒再叫醒负责人（最新一条到了这么久没有新的才叫，最早一条最多等 4 倍），几个话题前后脚结束只叫醒一次；开工、主人在停住卡上的选择、扣住的问题、协作缺口马上叫醒。`0` 不攒；`COVEY_COLLAB` 关着时不读，和原来一样到下一次查看就叫醒 | 否 |
| `COVEY_KNOWLEDGE` | `core/knowledge.py`（`enabled`）、`core/butler.py`（`mcp_config` 交给管家的 MCP 服务）、`core/butler_tool_specs.py`（`listed`：MCP 服务据此列知识工具） | 空：不开知识条目（`./install` 新装的服务写 `1`） | 否 |
| `COVEY_HISTORY_CMD` | `core/knowledge.py`（`history_cmd`）、`core/butler.py`（`mcp_config` 同上）、`core/butler_tool_specs.py`（`listed`：据此列 `history_search`） | 空：没有历史搜索；要绝对路径 | 否 |
| `COVEY_EXTENSIONS` | `core/extensions.py` | 空：读仓库根和数据根的 `extensions/enabled`；设成空串表示一个都不要。逗号分隔的 Python 包名，见[扩展](architecture.md#扩展) | 否 |
| `COVEY_EXTENSION_PATH` | `core/extensions.py` | 空：仓库根的 `extensions/`。`os.pathsep` 分隔的目录，扩展包在这些目录里找 | 否 |
| `COVEY_DEVICES` | `core/devices.py`（`enabled`） | 空：关；`1` 才读 `devices.json`，见[多设备](#多设备开发中默认关) | 否 |
| `COVEY_DEVICES_FILE` | `core/devices.py`（`config_path`） | 空：`<数据根>/devices.json` | 否 |
| `COVEY_EXEC_TARGETS` | `core/exec_targets.py`（`enabled`、`config_path`、`supported_harnesses`；`backends/agy/bridge.py`、`backends/claude/argv.py` 与 `backends/codex/remote_exec.py` 据此匹配远端执行目标） | 空/`0`/`off`/`false`/`no`：关（不读文件、不发请求、不改既有行为）；`1` 读 `<数据根>/exec_targets.json`，或直接写 JSON 配置文件路径。命中映射空工作区的已支持 Harness（Antigravity、Claude Code、Codex）话题自动注入隔离 `win_exec` MCP 与本机隔离守卫（Claude Code/Antigravity 为 `PreToolUse` 钩子，Codex 为只读沙箱+持久化隔离 `CODEX_HOME`+CLI 版本与特性门禁），并在开跑前探活远端执行端；Claude Code 远端话题禁用「回退一步」 | 否 |
| `COVEY_PATH_MAP` | `core/cross_paths.py`（`discover_path_map_file`、`load_cross_path_table`；`app/web_local_ops.py` 的 `file_preview` 与 `file_open` 据此做 Mac↔Linux 双向路径映射） | 空：按默认顺序查找 `<数据根>/staging/path-map.json` 和 `<数据根>/path-map.json`（都不存在时不报错、不改既有单机行为）；`0`/`off`/`false`/`no`：显式关闭路径映射表读取；其他非空值：指定双向 `path-map.json` 的绝对路径 | 否 |
| `COVEY_NODE_LISTEN` | `core/nodes.py`（`enabled`、`listen_spec`）、`app/node_gateway.py`、`app/nodes.py` | 空：关；设了就在这里等节点连上来（`[::]:端口`、`IPv4:端口` 或端口，`$变量` 取环境，`core/listen.py` 的 `parse_bind`），起 `nodes-gateway`、`nodes-alerts`、`nodes-local` 三个后台线程，见[节点与机器状况](#节点与机器状况默认关) | 否 |
| `COVEY_NODE_ADDRESS` | `app/node_gateway.py`（`hub_address`） | 空：本机默认路由的 IPv6 地址加监听端口（`core/listen.py` 的 `link_host`；没有 IPv6 时用能解析的完整主机名）；设备连不到这个地址时写成 `主机:端口` | 否 |
| `COVEY_NODE_AUTOSTART` | `core/node_agent.py`（`install_autostart`，设备上读） | 空：登录钩子、systemd 用户服务、launchd 有哪个装哪个；`hook`：只装登录钩子（测试用临时 HOME 时） | 否 |
| `COVEY_BUTLER_RULES`（旧名 COVEY_MAIN_BUTLER、LARK_BRIDGE_MAIN_BUTLER） | `app/prompts.py`（`butler_on`）、`core/butler.py`（`mcp_config` 交给管家的 MCP 服务）、`core/butler_tool_specs.py`（`listed`：MCP 服务据此换 `topic_start` 的工具说明） | 空：关；`1` 把管家规则的前两条换成管家规则（只快答和分派），`topic_start` 的工具说明同步 | 否 |
| `COVEY_DISPATCH_CARD`（旧名 COVEY_MAIN_DISPATCH_CARD、LARK_BRIDGE_MAIN_DISPATCH_CARD） | `app/dispatch_cards.py`（`enabled`；`app/butler_topics.py` 的 `dispatch_card` 和 `app/relay_send.py` 的 `dispatch_note` 据此调用，`threads()` 据此起 `dispatch_cards` 后台线程） | 空：关；`1` 开派发卡：管家转给已有话题后在提问的串里发一张活卡片，刷新到结论回带后缩成一行（开新话题不发） | 否 |
| `COVEY_STEER_URGENT_SECONDS` | `app/steer_interrupt.py`（`urgent_seconds`，任务进程和 Bridge 都读） | `20`：急的补充（带“马上”“立刻”“停”“过期”这类词）送达这么多秒还没被读到，就停掉模型正在等的那条命令（推送、部署这类不停），见[架构 · 补充投递](architecture.md#补充投递)；`0` 关自动打断，回执卡上的“打断它，马上读”照常 | 否 |
| `COVEY_SOURCE_WATCH` | `app/source_watch.py`（`enabled`：`note` 据此登记主人的消息，`threads()` 据此起 `source-watch` 后台线程） | 开：主人撤回或编辑了变成任务或补充的消息，任务随之停下或收到改后的内容（见[架构 · 撤回与编辑](architecture.md#撤回与编辑)）；`0` 关：不读回消息，和原来一样按收到时的原文做 | 否 |
| `COVEY_QUIET_HOURS` | `core/quiet_hours.py`（`window`、`quiet`：`app/tidy_proposals.py` 的 `propose` 夜里先不发实时判断的提议卡、`release` 早上发，`app/node_alerts.py` 的 `deliver_all` 夜里不发不严重的告警） | 空：按 `COVEY_DIGEST_TIMES` 从最后一个时间到第一个时间（`09:30,21:30` 是 21:30 到 09:30；只有一个时间或没设时没有夜里）；`HH:MM-HH:MM` 设定时段（Asia/Shanghai，含开始、不含结束）；`off` 或 `0`（或写错）：没有，每张卡马上发（以前的做法） | 否 |
| `COVEY_RELAY_MERGE_SECONDS` | `app/relay_send.py`（`merge_seconds`、`send_merged`；`app/butler_relay.py` 的 `relay` 只对“完成”的回带用它） | 20：“完成”的回带发出时聊天里还有别的话题的任务在跑、在排队，或已有回带在等，就等这么多秒，期间等着的合成一条「N 个话题做完了」；没有别的在做时照旧马上发。`0`：关，每条马上发（以前的做法）；0 到 45 以外和非整数按 20 | 否 |
| `COVEY_QUICK_ANSWER_SECONDS` | `app/submission.py`（`quick_seconds`、`quick_hold`：话题里的追问先不发任务卡，存进任务的 `card_after`；`app/cards.py` 的 `Cards.reveal` 到点或第一步时发卡，`app/worker.py` 答完时只发答案卡） | 3：话题里的追问最多这么多秒不发任务卡（收到即贴 `OnIt` 表情），期间有了第一步（工具调用、思考、进展说明、子任务）或问问题就发；这几秒内只答了话的只发答案卡，见[卡片 · 追问只发答案卡](cards.md#追问只发答案卡)。`0`：关，每轮先出任务卡（以前的做法）；0 到 120 以外和非整数按 3 | 否 |
| `COVEY_TOPIC_ROLLOVER_TOKENS` | `app/session_recovery.py`（`topic_rollover_tokens`；`rollover_threshold` 只对普通话题用它，`settle_session` 据此决定下一轮前换不换会话） | 0：普通话题不由 Bridge 显式按此变量换会话（和管家的 `compact_tokens` 无关）。正整数：普通话题上一轮正常结束（`done`；向主人提了问的一轮不算，回答要回到提问的那个会话）时上下文到了这么多 token（或模型窗口的 82%，且至少 12 万）时，下一轮前丢掉会话指针、开新会话，带上原会话写的摘要和完整记录的路径；支持原生压缩的 Harness（Claude Code）若已达压缩线则仍优先走原生 `/compact`，不被抢跑。管家、专项负责人、代答话题不看它；负数和非整数按 0。不管它设没设，普通话题都有一道兜底：上一轮结束时上下文到了模型窗口的 82%（且至少 12 万 token）时，下一轮前 Claude Code 先原生压缩（会话不变），别的 Harness 换新会话；到了 `COVEY_TOPIC_COMPACT_TOKENS`（默认 30 万）时，Claude Code 先原生压缩，开启原生自动压缩的 Harness（如默认 `COVEY_AGY_AUTO_COMPACT_TOKENS=400000` 下的 Antigravity）不在此线抢跑滚动、交由其原生自动压缩并保留 82% 窗口兜底，其余既无 `/compact` 又无原生自动压缩的大窗口 Harness 在上一轮正常结束（`done`）后自动换新会话 | 否 |
| `COVEY_TOPIC_COMPACT_TOKENS` | `app/session_recovery.py`（`net_compact_tokens`；`settle_session` 的兜底据此决定下一轮前要不要先压缩或滚动） | 300000：普通话题的 30 万兜底线。对能由 Bridge 主动触发原生 `/compact` 的 Harness（Claude Code），上一轮结束时（`done`、`continued`、`waiting_user`，以及被停止或限流结束、会话保留下来接着用的一轮（`session_kept`）；只看留下这个会话的那一轮）上下文到了这么多 token，下一轮开工前优先先 `/compact`、会话不变（即使同时设了 `COVEY_TOPIC_ROLLOVER_TOKENS` 也不被滚动抢跑），执行过程里那一步写“上一轮结束时上下文超过 30 万 token，先压缩再接着做”；不看模型窗口多大，窗口不知道也算。对启用原生自动压缩的 Harness（`auto_compaction`，如默认透传 `AGY_CLI_AUTO_COMPACT_OVERRIDE` 的 Antigravity），不在此线抢跑滚动，只保留 82% 窗口兜底。对既无 `/compact` 又无原生自动压缩的大窗口 Harness（模型窗口已知且窗口的 82% 超过此线），上一轮正常结束（`done`；提问中或 `session_kept` 不滚动）且上下文到了这么多 token 时，下一轮前自动滚动开轻装新会话并附交接摘要。窗口的 82% 先到时按那条线（Claude Code 写“接近模型窗口上限”，其余 Harness 滚动）。`0` 和负数：关掉这条线，只剩窗口的 82%；非整数按 300000。管家、专项负责人、代答话题不看它 | 否 |
| `COVEY_RESUME_RULES_EVERY` | `app/runs.py`（`resume_rules_every`；`resume_rules_whole` 据此决定普通话题续接的一轮是否整块重发） | 5：会话没有系统级规则的普通话题续接时，工作区、记忆、原则、专项记忆和检查点约定（合起来的摘要记进任务记录的 `rules_digest`，这一轮整块发了没有记 `rules_whole`）只在这几种情况整块重发：这个会话还没整块发过、内容变了、距上次整块发到了这么多轮、上一轮没有正常结束（不是 `done`、`continued`、`waiting_user`）或不在同一个会话、上一轮里会话被压缩过（执行过程里有压缩上下文那一步，Claude Code 和 pi 报，Codex 不报）、上一轮结束时的上下文比同一会话的前一轮小或已过模型窗口的 60%（Codex 这类不报压缩的靠它）；其余轮次换成一行“和本会话前面给过的一样，继续照办”（`app/prompts.py` 的 `RESUME_RULES_SAME`），续接提醒、新增的知识条目和按轮的记忆改正规则照旧每轮带。`1`：每轮都整块发（以前的做法）；小于 1 和非整数按 5。管家、专项负责人、管家的并行分身和代答话题不看它，每轮照旧 | 否 |
| `COVEY_TOPIC_STEER` | `core/deliveries.py`（`topic_steer`：`app/submission.py` 的 `steers_on_arrival` 据此决定话题里的消息进不进在跑的任务，`app/detached.py` 据此在任务进程结束后、Bridge 启动时把没读到的补成新一轮） | 开：话题里任务在跑时发来的消息自动补充给那个任务（和点排队卡上的「现在补给 #N」一样，只送一次），没发出就照旧排成下一轮，确定模型没读到的自动排成新一轮，见[架构 · 补充投递](architecture.md#补充投递)；`0` 关：和原来一样排成下一轮，要补充时点排队卡上的按钮 | 否 |
| `COVEY_BUTLER_TRACKS`（旧名 COVEY_MAIN_TRACKS、LARK_BRIDGE_MAIN_TRACKS） | `core/butler_tracks.py`（`enabled`；`core/butler.py` 的 `is_butler_topic` 据此把槽 1 到 4 的话题也算管家；`app/butler_tracks.py` 的 `Tracks.enabled` 再加上管家允许、模式是管家 才分流） | 空：关；`1` 开[同时做几件事](butler.md#同时做几件事开关默认关)：家族里有任务在做时，主人的下一句先按规则（`core/track_route.py`）和小模型分流，并进某件在做的事、停止或新开一件（槽 1 到 4）。关着时消息的走法和原来一样 | 否 |
| `COVEY_PROJECTS` | `core/projects.py`、`core/butler.py`、`core/placement.py`、`core/board_read.py`、`core/butler_tool_specs.py` | 空：关（`./install` 新装的服务写 `1`）；`1` 开专项和负责人的运行（入口是管家直接开，和 `COVEY_PROJECT_UPGRADE` 的转成专项）。关着时谓词全为假，放置表和看板和原来一样，不建记录。见[架构 · 专项](architecture.md#专项第-2-期开发中默认关) | 否 |
| `COVEY_BUTLER_TRACKS_MAX`（旧名 COVEY_MAIN_TRACKS_MAX、LARK_BRIDGE_MAIN_TRACKS_MAX） | `core/butler_tracks.py`（`limit`） | 3：同时在跑的件数上限，取值限制在 2 到 4，读不出来按 3 | 否 |
| `COVEY_BUTLER`（旧名 COVEY_MAIN_THREAD、LARK_BRIDGE_MAIN_THREAD） | `core/butler.py` | 允许（模式看 `main-thread.json`）；`0` 不允许 | 否 |
| `COVEY_TRACK_JUDGE` | `app/track_judge.py`（同时做几件事里，规则没能定的新消息交给小模型判断是并进哪件在做的事还是新开一件；`app/butler_tracks.py` 的 `Tracks.decide` 调用，`COVEY_BUTLER_TRACKS=1` 才会问） | `claude`（默认，名字沿用旧的）：小模型在哪就问哪，见[小模型判断](#小模型判断)（网关、Claude Code 的 Haiku、Codex 或 Antigravity）；`off` 不问，直接新开；`cmd:/absolute/path` 用自己的命令（标准输入一段 JSON，标准输出一行 JSON）。超时、出错、拿不准、脱敏话题都按新开一件 | 否 |
| `COVEY_JUDGE_GATEWAY` | `app/judge_gateway.py`（`configured`；`app/track_judge.py` 的 `ask`、`judge` 先看它，整理专项 `app/project_sorter.py`、“我本来想找你的事” `app/patrol_judge.py`、同时做几件事 `app/track_judge.py`、晚间候选 `app/memory_candidates.py`、“看看” `app/stuck_check.py` 的小模型判断都经它） | 空：不用网关，判断去 Claude Code，没有时去 Codex 或 Antigravity（[小模型判断](#小模型判断)）；`<网关名>:<模型>`（如 `acme:claude-haiku-4-5`）：这些判断都一次 HTTP 请求问这个网关的这个模型，Claude Code 开着也一样（以前只在没有 Claude Harness 时用），协议按网关目录缓存里这个模型的，没有时只给 dsh 用的网关走 Anthropic Messages、其余走 OpenAI Responses。网关名或模型写错、没有密钥、超时、非 200 都记成这次判断失败的原因 | 否 |
| `COVEY_TRACK_JUDGE_MS` | `app/track_judge.py`（`limit_ms`） | 3000：小模型硬上限（毫秒，200 到 10000），超过按新开一件；问的是 Codex 或 Antigravity 自己的命令行时不设默认 10000（它们一次要 6 到 12 秒），设了就按设的 | 否 |
| `COVEY_JUDGE_CODEX_MODEL` | `backends/codex/judge.py`（`choose`：没有 Claude Code 时小模型判断问 Codex 用的模型） | 空：轻量的判断用账号模型目录里 id 或说明写着轻量的第一个（如 `gpt-6-luna`），最低一档思考；整理专项用 Codex 自己的默认模型、`medium`。写一个目录里有的模型 id 就都用它（目录里没有的不用） | 否 |
| `COVEY_WEB_SEMANTIC_CLAUDE_MODEL` | `app/web_semantic_search.py`（`semantic_search`） | 空：沿用共享小模型选择；完整模型名：仅网页语义搜索通过已启用的 Claude Code 调用该模型，覆盖搜索对 `COVEY_JUDGE_GATEWAY` 的使用；未启用 Claude 时搜索失败，不改用其他后端。不是原生 Codex/Antigravity 的选模参数 | 否 |
| `COVEY_JUDGE_AGY_MODEL` | `backends/agy/judge.py`（`choose`：没有 Claude Code 和 Codex 时小模型判断问 Antigravity 用的模型） | 空：轻量的判断用保存的模型目录里名字带 flash、lite 这类词的第一个（如 `gemini-3.8-flash`），最低一档；整理专项用 agy 自己的默认。写一个 `agy models` 列出的 id（带档位，如 `gemini-3.8-flash-low`）就都用它 | 否 |
| `COVEY_TRACK_JUDGE_WARM` | `app/track_judge.py`（`warm_enabled`；`Tracks.handle` 经 `warm` 调用，进程在 `app/track_standby.py`） | 空：开，收到管家消息时提前起好一个待命的 Claude Code 进程（空闲 10 分钟或 Bridge 停止时结束）；`0`、`off`、`false`、`no` 关，每次现起，慢约 1 秒 | 否 |
| `COVEY_TRACK_JUDGE_HEDGE` | `app/track_judge.py`（`hedge`；`warm` 据此多留几个待命进程，`judge` 同时问它们，进程在 `app/track_standby.py`） | 2：同一问同时交给几个待命进程（1 到 3），第一个能用的答案算数；只在待命开着、通道是 `claude` 时有用 | 否 |
| `COVEY_TRACK_JUDGE_SLIM` | `app/track_judge.py`（`slim_enabled`，给小模型的 Claude Code 命令行多两个选项） | 空：开，小模型的 Claude Code 带 `--setting-sources user --disable-slash-commands`，不读项目设置和技能清单；`0`、`off`、`false`、`no` 关 | 否 |
| `COVEY_BUTLER_STATE`（旧名 COVEY_MAIN_STATE、LARK_BRIDGE_MAIN_STATE） | `core/butler_mcp.py`、`core/butler_tool_specs.py`（管家任务的 MCP 配置写进去，工具服务从这个状态目录读取专项角色） | 无；缺了每次调用都回错误 | 否 |
| `COVEY_BUTLER_JOB`（旧名 COVEY_MAIN_JOB、LARK_BRIDGE_MAIN_JOB） | `core/butler_mcp.py`（管家任务的任务键，Bridge 据此核对调用） | 无；缺了每次调用都回错误 | 否 |
| `COVEY_PROJECT_LEAD` | `core/butler.py`（`mcp_config`：只在专项负责人的任务里把专项 id 写进 MCP 配置，要 `COVEY_PROJECTS=1`）、`core/butler_tool_specs.py`（`listed`：MCP 服务据此只列负责人的工具） | 无；设了就列 `topics_list`、`topic_read`、`topics_search`、`workspaces_list`、`models_health` 加 `project_*`（主节点开启 `COVEY_WEB=1` 且配置有效主节点 `web.json` 时再加只读副节点查询工具 `peer_nodes`、`peer_topics`、`peer_topic_read`、`peer_search`），其余管家工具都不列 | 否 |
| `COVEY_PROJECT_AUTOWAKE` | `core/projects.py`（`autowake_enabled`，要 `COVEY_PROJECTS=1`）、`app/project_loop.py`（`ProjectLoop` 据此决定哪些回执唤醒负责人、要不要查停滞，关着时不叫醒谁的专项照常空闲收起）、`core/butler.py`（`mcp_config` 把它交给负责人的 MCP 服务）、`core/butler_tool_specs.py`（`lead_tools`：没开时 `project_topic_start` 的说明写话题结束不会叫醒负责人） | 空：关（`./install` 新装的服务写 `1`），只有专项的第一条回执唤醒负责人；`1`：话题一轮结束、主人在专项的话题里说话、停滞提醒也唤醒，并开停滞检查。见[架构 · 专项](architecture.md#专项第-2-期开发中默认关) | 否 |
| `COVEY_PROJECT_PROGRESS` | `core/project_progress.py`、`core/butler.py`、`core/butler_tool_specs.py`、`app/project_context.py`、`app/project_tools.py`、`app/web_collect.py` | 空或 `0` 关。`1` 且已开专项时收集话题结果，供负责人记录取舍并在网页展示[专项进展](projects.md#专项进展)。不另唤醒模型 | 否 |
| `COVEY_PROJECT_MEMORY` | `core/projects.py`（`memory_enabled`，要 `COVEY_PROJECTS=1`）、`app/project_context.py`（专项的话题开工带上记忆和资料库索引、主人答专项的问题卡记一条决定、主人发给负责人的文件和各话题的产物、交付进资料库）、`app/project_lead.py`（`library_index`：状态包的资料库）、`app/runs.py`（`bridge_rules`、`_with_rules` 取专项块） | 空：关（`./install` 新装的服务写 `1`），专项的话题开工不多带东西、不自动记、不收资料库；`1`：开工带上专项记忆和资料库索引，主人的回答记成决定，主人发的文件和话题的产物进资料库。见[专项记忆与资料库](projects.md#专项记忆与资料库) | 否 |
| `COVEY_MEMORY` | `core/memory.py`（`enabled`）；用它的：`app/memory_turn.py`（每轮那一块“记忆”）、`app/memory_collect.py`（话题一轮结束后核对 `memory`、`memory_void`）、`app/runs.py`、`app/knowledge_turn.py`、`app/project_context.py` | 空：关（`./install` 新装的服务写 `1`），规则、续接提醒和答案卡与没有这个功能时逐字相同；`1`：原则、知识条目、专项记忆、话题记忆拼成一块“记忆”，主人说的长期要求一轮结束后记下。见[记忆](#记忆) | 否 |
| `COVEY_WORKSPACE_GISTS` | `app/workspace_gists.py`（`count`；`app/runs.py` 的 `Runs.bridge_rules` 只在新会话的规则里放这一块）、`app/about_panel.py`（设置卡「能做什么」那一行） | 空：关，规则和原来逐字相同。`1` 到 `10`：同一聊天、同一工作区新开的话题，第一轮的规则带上这个工作区最近这么多个别的话题的[话题要点](projects.md#整理专项)（要点要整理专项开着才会写）；只在主人自己的一轮、普通话题里带，脱敏话题的要点只给脱敏话题。见[新话题带上最近话题的要点](#新话题带上最近话题的要点) | 否 |
| `COVEY_PROJECT_TRIAGE` | `core/triage.py`（`enabled`，要 `COVEY_PROJECTS=1`）、`core/butler.py`（`mcp_config` 把它交给负责人的 MCP 服务）、`core/butler_tool_specs.py`（`lead_tools`）、`app/triage.py`、`app/project_loop.py`（`ProjectLoop.tick` 扫扣住的问题） | 空：关（`./install` 新装的服务写 `1`），专项的话题的问题直接发给主人；`1`：选择题先交给负责人，3 分钟内它能替主人答的就答，其余才发问题卡。见[专项的问题分流](projects.md#专项的问题分流) | 否 |
| `COVEY_TOPIC_FIRST` | `core/topic_first.py`（`enabled`）、`core/butler.py`（`mcp_config`）、`core/butler_tool_specs.py`（`lead_tools`、`project_butler_tools`）、`app/prompts.py`、`app/runs.py`、`app/revisits.py`、`app/project_lead.py`、`app/project_tools.py`、`app/project_loop.py`、`app/butler_topics.py`、`app/butler_projects.py` | 空：关。`1`：话题优先模式（单线任务走普通话题或 `project_downgrade` 降级，成员话题支持到点回来看，负责人收敛跨线衔接与叫醒频次） | 否 |
| `COVEY_PROJECT_BUDGET` | `core/projects.py`（`token_limit`）、`app/project_loop.py`（`hold`） | 空：没有上限，专项不会因为 token 停住；正整数：一个专项的 token 合计（负责人和各话题，缓存算在输入里）到了就停住（`state_reason` 是 `tokens`） | 否 |
| `COVEY_PROJECT_TOKENS` | `core/projects.py`（`token_limit`） | `COVEY_PROJECT_BUDGET` 的旧名，它没设时才读。名字里有 TOKEN，服务清单把它当成密钥不保存，重新 `launch` 带不进去：要设上限用 `COVEY_PROJECT_BUDGET` | 否 |
| `COVEY_PROJECT_ASK` | `core/projects.py`（`ask_enabled`，要 `COVEY_PROJECTS=1`）、`app/project_loop.py`（`ProjectLoop.pause`）、`app/project_cards.py`（`ProjectCards.ask`、`ask_choice`） | 空：关（`./install` 新装的服务写 `1`），护栏停住的专项只在专项卡上写“停住 · 原因”；`1`：再发一张卡问 继续 / 收尾 / 停 | 否 |
| `COVEY_PROJECT_STALL_SECONDS` | `core/projects.py`（`stall_seconds`）、`app/project_loop.py`（`ProjectLoop.stall`） | 1800：专项有负责人能推动的事却这么多秒没进展，提醒负责人一次，再过同样久就停住 | 否 |
| `COVEY_PROJECT_IDLE_DAYS` | `core/projects.py`（`idle_days`）、`app/project_loop.py`（`ProjectLoop.rest`）、`app/project_cards.py`（`ProjectCards.fold`） | 7：专项没有要做的事、主人也这么多天没提它，就收起（专项卡缩成一行）；主人对它说话或管家交给它新的事时自动展开。可以写小数 | 否 |
| `COVEY_PROJECT_STYLE_KEEP` | `core/projects.py`（`style_keep_enabled`，要 `COVEY_PROJECTS=1`）、`app/project_tools.py`（`project_style`）、`app/projects.py`（`seed_style`） | 空：关，新专项的汇报风格是默认值；`1`：负责人改过的风格记进 `<state>/project-style.json`，之后新开的专项从它开始 | 否 |
| `COVEY_PATROL` | `core/patrol.py`（`mode`）、`app/patrol.py`、`app/digest.py` | 空：关。`shadow`：只记不打扰；`on` 现在同 `shadow`；其他值都是关 | 否 |
| `COVEY_PATROL_ASK_MINUTES` | `core/patrol.py`（`number`） | 120：问题等主人这么多分钟算久（1 到 10080）；试用时调小，如 `3` | 否 |
| `COVEY_PATROL_UNSEEN_MINUTES` | `core/patrol.py`（`number`） | 360：做完的结果这么多分钟没看算久（1 到 10080） | 否 |
| `COVEY_PATROL_STALL_MINUTES` | `core/patrol.py`（`number`） | 180：在做的任务记录这么多分钟没变算没动静（1 到 10080） | 否 |
| `COVEY_PROGRESS_STUCK_MINUTES` | `core/progress.py`（`stuck_seconds`）、`core/longtask.py`（`TaskMonitor`） | 30：在跑的一轮这么多分钟没有任何动静就算“可能卡住了”：任务卡状态行、看板、汇总里这么写，状态行下出「看看」按钮。1 到 1440 | 否 |
| `COVEY_FIRST_OUTPUT_ALERT_MINUTES` | `core/first_output.py`（`alert_seconds`）、`core/longtask.py`（`TaskMonitor`） | 15：起轮阶段在收到首个输出前静默这么多分钟给出早提醒并记一条结构化诊断日志（不自动停止、不误判已在思考/重试/执行的轮次）。1 到 1440 | 否 |
| `COVEY_PATROL_FAILS` | `core/patrol.py`（`number`） | 2：同一个话题连着失败几次算（2 到 20） | 否 |
| `COVEY_PATROL_PROJECT_MINUTES` | `core/patrol.py`（`number`） | 720：专项有事没人动这么多分钟算（1 到 43200） | 否 |
| `COVEY_PATROL_RELAY_MINUTES` | `core/patrol.py`（`number`） | 10：话题做完这么多分钟后，该回聊天区的结论还没确认发出就记一条 `unrelayed`（1 到 1440；只记，不交给小模型） | 否 |
| `COVEY_PATROL_TICK_SECONDS` | `core/patrol.py`（`number`） | 60：规则看一次记录的间隔，秒（5 到 3600） | 否 |
| `COVEY_PATROL_JUDGE_MINUTES` | `core/patrol.py`（`number`） | 30：小模型两次调用的间隔，分钟（1 到 1440）；试用时设 `1` | 否 |
| `COVEY_PATROL_DAILY_CALLS` | `core/patrol.py`（`number`） | 48：小模型一天最多调几次（1 到 1000） | 否 |
| `COVEY_PATROL_JUDGE_MS` | `core/patrol.py`（`number`） | 30000：小模型一次调用的硬上限，毫秒（1000 到 120000） | 否 |
| `COVEY_WEB` | `core/web_sync.py`（`enabled`、`primary_configured`）、`core/web_backup.py`（`snapshot`）、`app/web_sync.py`（`WebSync.threads`）、`app/butler_peer.py` | 空：关。`1`：开网页工作台同步，`web-push`、`web-pass`、`web-inbox` 三条线程；要同时设 `COVEY_WEB_CONFIG`。主节点开启且配置了主节点 `web.json` 时，管家与专项负责人自动启用副节点只读查询工具（`peer_nodes`/`peer_topics`/`peer_topic_read`/`peer_search`） | 否 |
| `COVEY_WEB_CONFIG` | `core/web_sync.py`（`load_config`、`primary_configured`）、`core/butler.py`（`mcp_config`）、`core/web_backup.py`（`snapshot`）、`app/web_push_client.py`（`config_stamp`：文件变了才重读） | 空。指向一个 JSON：`base_url`（`https://`，或本机回环的 `http://127.0.0.1:端口`、`http://localhost`、`http://[::1]` 供自托管用，其他 `http://` 拒绝）、`key_file`（只从这个文件读密钥）、`push_seconds`（默认 1）、`poll_seconds`（默认 0.5）；文件缺了或写错只记一行失败、退避重试。自托管网页服务端另支持在网页进程环境设 `COVEY_WEB_NODE_KEYS` / `COVEY_WEB_NODE_KEYS_FILE` 隔离副节点密钥（见[网页工作台 · 多台机器](web.md#多台机器)） | 否 |
| `COVEY_WEB_ARCHIVE` | `core/web_archive.py`（`enabled`）、`app/web_archive.py`、`app/web_collect.py`、`app/web_sync.py` | 空或 `0`/`off`：关定时自动归档（网页手动归档照常）。`1`：在 `COVEY_WEB=1` 时每天定期扫描闲置普通话题，归档前给缺要点的话题补写 `gist.json` 并收进网页侧栏「已归档」（飞书看板不动）；设了早晚汇总时在晚间汇总附一行可一键撤销，取消归档的话题记入保留偏好不再自动归档 | 否 |
| `COVEY_WEB_ARCHIVE_DAYS` | `core/web_archive.py`（`days`） | 7：已看过且做完或已停止的普通话题静置满这么多天自动归档（1 到 365；不超过两轮的短对话满 3 天，未看过的结果满 14 天） | 否 |
| `COVEY_WEB_SELFHOST` | `service/web_selfhost.py`（`enabled`、`spec`、`wanted`）、`service/doctor.py`（体检）、`core/web_backup.py`（`snapshot`）、`service/manager.py`（`Manager.ensure_selfhost`） | 空：关，Manager 不起线程、不起进程。`1`：Manager 拉起自托管网页进程 `node <COVEY_WEB_SELFHOST_DIR>/server/selfhost/main.js`（`node` 按服务清单的 `PATH` 找），只监听 `127.0.0.1`，挂了按服务的退避重启，Manager 退出时整组回收（Manager 被强杀时网页进程发现父进程不在了自己退出）；要同时设 `COVEY_WEB_SELFHOST_DIR`，Bridge 一侧另要 `COVEY_WEB=1` 和 `COVEY_WEB_CONFIG`（`python3 -B -m covey.service.web_selfhost` 一次备好） | 否 |
| `COVEY_WEB_SELFHOST_DIR` | `service/web_selfhost.py`（`spec`） | 空。自托管网页的构建产物目录（`web/deploy/selfhost/build.sh` 打印的 `dist-selfhost`，`node_modules` 在它旁边），绝对路径，里面要有 `server/selfhost/main.js`；没设或不是绝对路径，开关开着也不起进程 | 否 |
| `COVEY_WEB_SELFHOST_PORT` | `service/web_selfhost.py`（`port_of`） | 18650：自托管网页进程监听的本机端口（1 到 65535，其他值按默认）；`web.json` 的 `base_url` 要和它一致 | 否 |
| `COVEY_WEB_SELFHOST_PUBLIC` | `service/web_selfhost.py`（`public_problem`、`public_names`、`spec`、`check`） | 空：不开公网。一个或几个地址（IPv4、IPv6 不带方括号、域名，逗号分隔；第一个写进 `page_url`）：网页进程在回环 HTTP 之外另开 HTTPS 监听（`COVEY_WEB_SELFHOST_PUBLIC_PORT`、`COVEY_WEB_SELFHOST_BIND`），证书是自签的或自己给的（`COVEY_WEB_SELFHOST_TLS_CERT`、`COVEY_WEB_SELFHOST_TLS_KEY`）；公网监听上 `/openapi` 一律拒绝，会话只在这个监听上带 `Secure`。有一个地址不合法就整项当没开，体检说原因（见[网页工作台 · 公网直连](web.md#公网直连自带-https)） | 否 |
| `COVEY_WEB_SELFHOST_PUBLIC_PORT` | `service/web_selfhost.py`（`public_port_of`） | 18443：公网 HTTPS 端口（1 到 65535，其他值按默认），要在防火墙和安全组放行 | 否 |
| `COVEY_WEB_SELFHOST_BIND` | `service/web_selfhost.py`（`bind_of`） | `0.0.0.0`：公网 HTTPS 监听的地址（IP；只在 IPv6 上听写 `::`；写不成 IP 按默认） | 否 |
| `COVEY_WEB_SELFHOST_TLS_CERT`、`COVEY_WEB_SELFHOST_TLS_KEY` | `service/web_selfhost.py`（`own_tls`、`spec`） | 空：用网页进程生成的自签证书（`<数据根>/web/tls/`）。两个都写绝对路径（PEM 证书链和私钥）才用自己的证书，只给一个按没给；私钥权限要 600，体检只看权限、不读内容 | 否 |
| `COVEY_TERMINAL_LISTEN` | `core/web_terminal.py`（`load_config`、`enabled`）、`app/web_terminal.py`（`WebTerminal.threads`、`WebTerminal.run`） | 空：默认关闭，不起线程、不开监听端口、网页不展示终端入口。设为监听地址（如 `[::]:9001`、`127.0.0.1:9001`、`9001` 或 `$PORT`，与 `COVEY_TERMINAL_URL` 同时生效）时，启用浏览器直连本机 PTY 的 Web Terminal 网关，所有击键、密码与输出均走浏览器 ↔ 本机直连，不经过妙搭 | 否 |
| `COVEY_TERMINAL_URL` | `core/web_terminal.py`（`load_config`、`ws_url_ok`）、`app/web_terminal.py`（`WebTerminal.capability`、`issue_ticket`） | 空。浏览器直连本机终端网关的完整 WebSocket 地址（须为 `wss://...` 或回环测试 `ws://127.0.0.1`/`localhost`/`[::1]`，不允许带 query 参数），例如 `wss://<host>/ws/terminal`；与 `COVEY_TERMINAL_LISTEN` 同时有效时才启用终端 | 否 |
| `COVEY_TERMINAL_ORIGINS` | `core/web_terminal.py`（`load_config`、`parse_origins`）、`app/web_terminal.py`（`TerminalGateway._handle_client`） | 空：默认自动派生 `web.json` 中 `page_url` 的 origin（如 `https://app.example.com`）。可填逗号分隔的允许 `Origin` 白名单；缺失或不在白名单内的握手直接返回 403，白名单为空时拒绝所有连接 | 否 |
| `COVEY_TERMINAL_IDLE_MINUTES` | `core/web_terminal.py`（`load_config`）、`app/web_terminal.py`（`TerminalGateway._watchdog_loop`） | `30`：终端会话空闲自动回收时长，分钟（1 到 1440）；到期前 60 秒提醒，到期后向 PTY 进程组发 `SIGHUP`，3 秒未退再 `SIGKILL` 彻底回收 | 否 |
| `COVEY_TERMINAL_DETACH_MINUTES` | `core/web_terminal.py`（`load_config`）、`app/web_terminal.py`（`TerminalGateway._watchdog_loop`） | `10`：浏览器断开或手机切后台后的 PTY 保活宽限期，分钟（1 到 120）；宽限期内保留 64 KiB 环形输出缓冲，重领一次性 `attach` ticket 即可秒级恢复现场，超期自动回收进程组 | 否 |
| `COVEY_PROJECT_TIDY` | `core/project_proposals.py`、`app/project_tidy.py`、`app/runs.py`、`core/butler.py`、`core/butler_tool_specs.py`、`app/web_sync.py`、`app/butler_panel.py` | 空或 `off`：关。`suggest`：只提议（能归进已有专项的直接归，新建要主人点）；`auto`：新建也直接做。`./install` 新装的服务写 `suggest`。见[整理专项](#整理专项) | 否 |
| `COVEY_AUTO_WORKTREE` | `app/butler_topics.py`（`_auto_worktree_raw`、`_auto_worktree_matches`、`_prepare_auto_worktree`） | 空或 `0`/`off`：关，不自动建 worktree，保持原目录运行。`1`/`*` 对所有本机 Git 仓库开启，或填逗号分隔的工作区名/路径（按真实 Git 根匹配）：同物理检出目录已有活跃写任务时，开新写话题会在锁外同步创建托管独立 worktree 并直接开工，失败或超限时明确拒开、不回退被占用原目录 | 否 |
| `COVEY_AUTO_WORKTREE_MAX` | `app/butler_topics.py`（`_auto_worktree_max`） | `8`：同一 Git 仓库下允许同时活跃的托管 worktree 上限（正整数，非法值按 8；只统计仍有活跃写任务的托管 worktree），达到上限且原目录被占用时拒开新话题 | 否 |
| `COVEY_AUTO_WORKTREE_BASE` | `core/workspaces.py`（`_trunk_candidates`、`resolve_worktree_base`、`_worktree_trunk_ref`） | 空：按通用顺序 `origin/HEAD`、`origin/main`、`main`、`master`、`HEAD` 解析建树起点与回收合入判断的主干分支；可设单个或逗号分隔的自定义主干 ref（如定制分支名），优先于默认候选 | 否 |
| `COVEY_PROJECT_REVIEW` | `app/project_review.py`（`enabled`、`project_enabled`、`start_review`、`recover_interrupted_reviews`）、`app/project_loop.py`（`resting`、`after_runner`、`ProjectLoop.tick`、`ProjectLoop.look`）、`app/project_members.py`（`topic_physical_note`）、`app/project_tools.py`（`project_finish`） | 空或 `0`/`off`：关，不触发独立复核、不触碰旧复核记录，行为与原主线一致。`1`：对开启 `review: true` 的专项启用话题侧两步法独立复核（`all` 或 `*` 对所有非协调专项生效，单话题自动复核上限 2 轮）；先在临时隔离 worktree 以白名单环境变量执行 `<state>/workspace-checks.json` 按真实 Git 根登记的验收命令，再由跨厂商只读模型审阅过滤敏感文件后的 diff 与日志，未登记命令或非同线提交结论上限锁死为 `static_only` | 否 |
| `COVEY_WORKTREE_PRUNE` | `core/maintenance_rules.py`（`worktree_prune_mode`、`Worktrees`，巡检逻辑在 `core/workspaces.py` `inspect_managed_worktrees`） | `dry-run`（默认）：每日维护写入 `maintenance-status.json`，或在命令行运行 `--dry-run` 查看 `LOCK` 外只读巡检的 `managed: true` 托管 worktree 与孤儿建树目录清单（阶段 1 仅记录清单，不打维护移除日志、不自动删盘）；`0`/`off` 关闭该项巡检 | 否 |
| `COVEY_PROJECT_TIDY_MODEL` | `core/project_proposals.py`（`model`）、`app/project_sorter.py`（`ask`） | `sonnet`：补话题要点和整理判断用的 Claude Code 模型别名或 id；写错按默认 | 否 |
| `COVEY_PROJECT_TIDY_DAYS` | `core/project_proposals.py`（`number`） | 7：整理看最近几天有过一轮的话题（专项里的话题不论多久都看） | 否 |
| `COVEY_PROJECT_TIDY_AGE_DAYS` | `core/project_proposals.py`（`number`） | 3：话题开了这么多天后又有一轮结束，算一次实时时机（每个话题一次） | 否 |
| `COVEY_PROJECT_TIDY_WORDS` | `core/project_proposals.py`（`number`） | 15：主人在话题里说到这么多句（他开的轮数），算一次实时时机（每个话题一次） | 否 |
| `COVEY_PROJECT_TIDY_MIN_TOPICS` | `core/project_proposals.py`（`number`）、`app/tidy_realtime.py`（`Realtime.handle`）、`app/tidy_run.py`（`start`） | 5：聊天里的话题少于这个数时不整理（实时、定时、手动都不） | 否 |
| `COVEY_PROJECT_TIDY_JUDGE_SECONDS` | `core/project_proposals.py`（`number`）、`app/project_sorter.py`（`judge`） | 90：一次判断调用的硬上限，秒；超了这次判断作废，什么都不改 | 否 |
| `COVEY_PROJECT_TIDY_READ_SECONDS` | `core/project_proposals.py`（`number`）、`app/project_sorter.py`（`backfill`） | 60：补一个老话题的要点那次调用的上限，秒；超了只跳过这个话题 | 否 |
| `COVEY_PROJECT_UPGRADE` | `app/projects.py`（`mode`：升级、`Projects.consider`；要 `COVEY_PROJECTS=1` 和 `COVEY_DISPATCH_CARD=1`） | 空或 `off`：不转成专项；`butler`：管家转话时带了 `project`，派发卡就静默转成专项（`word` 是旧值，同 `butler`）；`auto`：再加该话题来回到第 3 轮（管家开这个话题算第 1 轮）。同时最多 50 个活专项，满了先收起最久没动静的一个（[专项可长可短](projects.md#专项可长可短)） | 否 |
| `COVEY_PINNED_TOPICS` | `core/topic_seen.py`（看板 `app/pins.py` 和已读消费者 `app/topic_seen.py` 都经它） | 关；`1` 开（还要 `COVEY_PINNED_OVERVIEW=1`） | 否 |
| `COVEY_PROXY_PROFILE` | `app/proxy.py` | 空：代答不可用 | 否 |
| `COVEY_PROXY_GROUP_NAME` | `app/proxy.py` | `代答`：第一次开启代答时新建的群叫这个名字；已建的群按群 ID 找，名字照旧 | 否 |
| `COVEY_PROXY_REPLY_CHECK` | `core/proxy.py`（`reply_check_mode`；`app/proxy.py` 的 `check_reply` 经它） | `count`：代答回复的发前检查只记命中、照常发；`hold`：命中的不发，留给你看；`off` 或 `0`：不查 | 否 |
| `COVEY_OWNER_SEND` | `app/owner_send.py`（`enabled`） | 开（有代答发送器时）：话题以主人身份发消息走代发草稿卡；`0` 关，见[代发](proxy.md#代发) | 否 |
| `COVEY_APP_CHECK` | `app/app_setup.py` | 开：检查飞书应用、缺了发卡；`0` 关 | 否 |
| `COVEY_FEISHU_QUIET` | `core/placement.py`（`feishu_quiet`） | 关；`1` 开：飞书私聊话题中度精简模式（省去话题内每轮流式任务卡、最终结论复制卡和网页换配置/停止的私聊回执，仅保留提问与失败/停止顶层提醒，执行过程与结论在网页工作台查看；新建专项时不发专项卡，这一步直接算完成，成员和负责人的开工回执照常） | 否 |
| `COVEY_SIDE_QUIET` | `core/lanes.py`（`enabled`）、`core/butler.py`（`mcp_config`） | 空或 `0`：关（默认关闭，不改已有行为）；`1` 开：启用主线/副线工作日白天免打扰。静默时段内副线（`side`）仅飞书直聊与飞书卡片本轮直接交互放行，网页操作、负责人派出的子话题及后台完成/提问/urgent 通知均仅在话题内落盘不外推私聊；主线（`main`）照常送达；并在每轮上下文注入当前话题赛道，开启管家/负责人 `project_lane` 切换与新开专项数量口头提醒 | 否 |
| `COVEY_SIDE_QUIET_HOURS` | `core/lanes.py`（`quiet_hours`） | `09:30-18:30`：副线静默时段（`HH:MM-HH:MM`，兼容 `09:30–18:30`），仅在 `COVEY_SIDE_QUIET=1` 时生效 | 否 |
| `COVEY_SIDE_QUIET_TZ` | `core/lanes.py`（`quiet_tz`） | `Asia/Shanghai`：副线静默窗口判断使用的时区（IANA 时区名），仅在 `COVEY_SIDE_QUIET=1` 时生效 | 否 |
| `COVEY_SIDE_QUIET_DAYS` | `core/lanes.py`（`quiet_days`） | `mon-fri`：副线静默生效的星期范围（支持 `mon-fri`、`1-5` 或逗号分隔），仅在 `COVEY_SIDE_QUIET=1` 时生效 | 否 |
| `COVEY_ARTIFACT_UPLOAD` | `core/app_manifest.py`（`artifact_upload`；`app/artifacts.py`、`app/web_turns.py` 都经它） | 开：话题一轮有产物时后台上传到机器人的飞书云空间并在飞书卡片挂链接；`0`（或 `off`、`false`、`no`）关：不上传云空间、飞书卡片不画云空间产物栏，应用自检也不要求云空间权限（网页工作台照常展示产物并支持本机预览） | 否 |
| `COVEY_AVATARS` | `feishu/avatars.py`（`image_key`） | 开：私聊卡片的头像行放管家和负责人的头像（第一次用时上传到飞书，`image_key` 记在状态目录的 `avatars.json`）；`0` 关：不上传、卡上只有名字（测试套件默认关）。话题的头像是它的 T 号（卡片里画的，不是图片），不受这个开关影响 | 否 |
| `COVEY_WELCOME` | `app/welcome.py`（`enabled`：`settle` 据此写 `welcome.json`，`threads()` 据此起 `welcome` 后台线程） | 开：新部署第一次启动后在主人私聊发一张欢迎卡，每个部署只发一次（之前已有任务、话题或私聊记录的部署不发）；`0` 关：不写记录、不起线程、不发，和原来一样 | 否 |
| `COVEY_AUTO_RETRY_LONG` | `app/auto_retry.py`（`long_ladder`：`plan` 排自动重试时据此选等待时间表、是否有临时故障一类、是否读恢复时间、是否加随机、做了实事是否清零；`applies`、`status_line` 也看它） | 开（默认，只有 `0` 关）：限流 60 秒到 1 小时共六次、临时故障 30 秒到 5 分钟共三次、读得到恢复时间就等到那时、每次另加 0–30 秒随机；`0`：和原来一样，限流 60、180 秒两次，临时故障不重试，没有随机 | 否 |
| `COVEY_AUTO_FALLBACK` | `app/auto_fallback.py`（`config`、`enabled`；`app/auto_retry.py` 据此规划资源不可用重试与自动换模型） | 关（默认 `0`）：关闭时原有重试与失败行为不变；`1` 开：资源不可用或额度耗尽在原配置重试满次数后自动切换备用模型并接续上下文 | 否 |
| `COVEY_AUTO_FALLBACK_RETRIES` | `app/auto_fallback.py`（`config`） | `3`（非负整数）：资源不可用时在自动切备用模型前先在原配置上自动重试的次数；`0` 为首次失败后直接切换 | 否 |
| `COVEY_AUTO_FALLBACK_HARNESS` | `app/auto_fallback.py`（`config`） | 空：备用 Harness 标识（如 `agy`、`codex`、`claude`），需已在 `harnesses.json` 启用 | 否 |
| `COVEY_AUTO_FALLBACK_MODEL` | `app/auto_fallback.py`（`config`） | 空：备用模型 ID（如 `gemini-4-neon`），留空使用备用 Harness 默认模型；切换前核对可用目录与后端校验 | 否 |
| `COVEY_AUTO_FALLBACK_EFFORT` | `app/auto_fallback.py`（`config`） | 空：备用模型的思考预算（如 `medium`），留空使用该模型默认；不支持时拒绝切换并说明原因 | 否 |
| `COVEY_LIMIT_NOTICE` | `app/limit_notice.py`（`enabled`：`tick` 在 Bridge 的 outbox 循环里据此决定看不看记录、发不发提示） | 开（默认，只有 `0` 关）：私聊里几个话题同一原因停下、各自排好自动重试时发一条合并提示；`0`：不读记录、不发，和原来一样 | 否 |
| `COVEY_STRANGER_REPLY` | `app/strangers.py`（`enabled`） | 开：别人私聊机器人时回一句纯文本“这是某某的个人助手，只处理某某的消息”，每人每天最多一次；`0` 关：和原来一样不回，只记一行 `ignored message … reason=not_owner` | 否 |
| `COVEY_INVITE_URL` | `app/strangers.py`（`invite_url`） | 扩展的 `invite_url`，都没有时空：那句话不带链接。设了 http(s) 地址时末尾加“想要一个自己的：<地址>”，一般指向安装说明 | 否 |
| `COVEY_DOWN_NOTICE` | `service/down_notice.py`（`enabled`：Manager 每轮从各服务清单的环境里读，`service/manager.py` 的 `tell`） | 开：Bridge 连续 3 次没能启动、同一个启动错误持续 2 分钟，或运行中 10 分钟收不到飞书消息时，Manager 用这个服务的 lark-cli profile 以机器人身份给主人发一条文字消息，恢复（正常运行 5 分钟）后再发一条；同一个服务的“停了”消息至少隔 1 小时；`0` 关：Manager 不读、不写、不发，和原来一样。见[运维 · 机器人停了会告诉主人](operations.md#机器人停了会告诉主人) | 否 |
| `COVEY_PLAYWRIGHT_PYTHON` | `feishu/app_config.py`（`playwright_python`：自动补齐用的解释器） | `<数据根>/proxy-web/venv/bin/python` | 否 |
| `COVEY_CONSOLE_URL` | `app/app_setup.py`（交给 `feishu/app_console.py` 的 `--console`） | `https://open.feishu.cn`（登录后跟着跳到租户的域名） | 否 |
| `COVEY_LOCK_ROOT` | `core/file_lock.py`、`core/sqlite_cache.py`、`service/install.py`、`backends/codex/appserver.py` | 不设：不用本机运行锁（见[本机运行锁](runtime-locks.md)） | 否 |
| `COVEY_STORE_LRU_MAX` | `core/store.py`（`_default_lru_max`） | `16384`（范围 `64`–`262144`）：单目录 `JsonDirectoryStore` 内存中热缓存记录条数上限（Bridge 主进程防 LRU 抖动；任务进程仍由 `RUNNER_RECORDS_MAX` 收口） | 否 |
| `COVEY_MAX_WORKERS` | `core/scheduler.py`（`worker_limit`） | `32`（上限 `512`；给管家和负责人留 `2` 个槽位，普通话题任务用完其余槽位时排队） | 否 |
| `COVEY_AGY_STEER_WAIT` | `backends/agy/bridge.py`（`child_grace_seconds`） | 默认关闭。设为 `1` 后，本机 Antigravity 处理普通补充时先等待已派出的子 Agent 回传，全部交回后沿用原有命令保护。到限核对原生记录并在切换时交接未回传项，不自动重派。停止和取消不等待 | 否 |
| `COVEY_AGY_STEER_WAIT_SECONDS` | `backends/agy/bridge.py`（`child_grace_seconds`） | 仅开启上述保护时生效。从最早一条等待中的补充起算，默认 30 秒，可设 1–300 的整数，非法值回到 30 秒。后续补充不延长等待 | 否 |
| `COVEY_AGY_STALL_MINUTES` | `backends/agy/bridge.py`（`stall_seconds`） | `10`：Antigravity 模型请求无输出且无工具步骤在跑时的空闲超时分钟数，触发后在同一会话续接最多 2 次；`0` 关闭 | 否 |
| `COVEY_AGY_FIRST_EVENT_SECONDS` | `backends/agy/bridge.py`（`first_event_seconds`） | `0`（范围 `0`–`1800`）：Antigravity 启动后在收到首条步骤事件前的独立早检超时秒数（如设 `90` 可快速中断挂死的冷启/出口握手）；`0` 关闭 | 否 |
| `COVEY_EARLY_EXIT_RETRY` | `app/auto_retry.py`（`plan`） | `0`：设为 `1` 且开启长重试阶梯时，运行 `<=20s` 且零工具进展的 `process_exit` 允许做 1 次 5s 快速 `server_fault` 重试 | 否 |
| `COVEY_EGRESS_QUOTA_FILE` | `app/digest.py`（`egress_quota_view`） | 空：晚间汇总不展示备线出口配额；设为 `scripts/egress_failover_proxy.py` 的 `--quota-file` 路径时，在晚间汇总展示本月备线用量与 60/80 GiB 预警/上限状态 | 否 |
| `COVEY_AGY_TRIM_SKILLS` | `backends/agy/home.py`（`_skipped_skills`） | `0`：设为 `1` 时对非 Unity/PICO 工作区裁剪 `.agents/skills` 中无关的 Unity 与音视频生成类技能目录，压缩冷启耗时与首轮提示词 token | 否 |
| `COVEY_CLAUDE_COMPACT_TIMEOUT_MINUTES` | `backends/claude/runtime.py` | `10` 分钟。轮内原生压缩从首条开始状态计时，重复状态不延长。范围 1–1440，超出范围或格式无效时用默认值。超时停止本轮，确认清理和会话归属后保留原会话，不自动重放 | 否 |
| `COVEY_CLAUDE_COMPACT_DEBUG` | `backends/claude/argv.py` | 默认关。本机 Linux 设为 `1` 时，从 CLI 的 stderr 管道提取压缩期间的首包耗时、尝试号与 HTTP 错误码。开启后该进程的原始 stderr 不进入 Bridge 日志。其他执行端仍记录可用的结构化压缩事件 | 否 |
| `COVEY_CLAUDE_STALL_MINUTES` | `backends/claude/runtime.py`（`_claude_stall_seconds`） | `0`（范围 `0`–`1440`）：Claude CLI 无活跃工具/命令运行且 stdout 静默超时分钟数，超时按 `server_fault` 中止并进入自动重试；`0` 关闭 | 否 |
| `COVEY_CODEX_STALL_MINUTES` | `backends/codex/turn.py`（`_codex_stall_seconds`） | `0`（范围 `0`–`1440`）：Codex App Server 无活跃工具运行且无事件到达时的静默超时分钟数，超时中断本轮并按 `server_fault` 处理；`0` 关闭 | 否 |
| `COVEY_CODEX_STREAM_TEXT` | `backends/codex/turn.py`（`_codex_stream_text_enabled`） | `0`：设为 `1` 时将 Codex `item/agentMessage/delta` 按 200ms 节流实时发射 `answer_snapshot`（终态仍以 `item/completed` 校验为准） | 否 |
| `COVEY_INLINE_TURN_CONTEXT` | `core/harness.py`（`_inline_turn_enabled`） | `0`：设为 `1` 时在系统规则会话下对瘦身后体积不超上限的本轮上下文直接内联至用户消息头部，Agy、Codex、Claude 均可跳过额外读文件。仍刷新上下文文件供旧会话读取，斜杠命令保持原样，固定前缀不随内联切换 | 否 |
| `COVEY_INLINE_TURN_CONTEXT_TOPICS` | `core/harness.py`（`_inline_turn_enabled`） | 空：开启 `COVEY_INLINE_TURN_CONTEXT=1` 时的灰度话题 ID 逗号白名单，留空对全部普通话题生效 | 否 |
| `COVEY_INLINE_TURN_MAX_BYTES` | `core/harness.py`（`_inline_turn_max_bytes`） | `4096`（范围 `512`–`32768`）：`COVEY_INLINE_TURN_CONTEXT=1` 时允许直接内联的瘦身后动态上下文最大 UTF-8 字节数，超出自动回退读取上下文文件。全量启用时保留总开关、清空话题名单，可设 `16384`，旧 `LARK_BRIDGE_` 前缀仍兼容 | 否 |
| `COVEY_AGY_AUTO_COMPACT_TOKENS`、`AGY_CLI_AUTO_COMPACT_OVERRIDE` | `backends/agy/bridge.py`（`auto_compact_tokens`、`with_auto_compact_env`、`auto_compact_enabled`；仅对 `agy` 对话子进程生效，不干扰一次性摘要与小模型判断） | `400000`：启动 `agy` 对话子进程（本地与多设备路径一致）时透传为 `AGY_CLI_AUTO_COMPACT_OVERRIDE`（`agy v1.5.15+` 原生自动压缩阈值），同时声明 `auto_compaction=True` 使普通话题不在 30 万抢跑滚动、仅保留 82% 窗口兜底。若调用环境或设备配置已显式设置非空 `AGY_CLI_AUTO_COMPACT_OVERRIDE`，以该显式值为准（优先级高于 `COVEY_AGY_AUTO_COMPACT_TOKENS`）。设为 `0` 或负数关闭透传（且无显式 `AGY_CLI_AUTO_COMPACT_OVERRIDE` 时退回 Bridge 30 万大窗口滚动）；非整数按 `400000` | 否 |
| `COVEY_AGY_ACCOUNTS` | `backends/agy/accounts.py`（`config_path`：多账号配置文件路径） | 数据根的 `agy-accounts.json`；配置两个及以上账号时开启按最早恢复时间轮换 | 否 |
| `COVEY_ARK_ENABLED` | `core/ark.py`（`enabled`、`signature`） | `0`（默认关闭）：设为 `1` 且扩展与 `harnesses.json` 未定义同名 `ark` 网关或 `ark/` 前缀时，注册独立 `ark/` Provider（覆盖 `codex` 与 `claude`），按轮走本地中继且不改宿主 `CODEX_HOME`/`settings.json` | 否 |
| `COVEY_ARK_BASE_URL` | `core/ark.py`（`gateway_fields`、`signature`） | `http://127.0.0.1:18322`：`COVEY_ARK_ENABLED=1` 时 `ark/` 网关上游地址（回环地址自动绕过环境代理） | 否 |
| `COVEY_ARK_DISPLAY` | `core/ark.py`（`gateway_fields`、`signature`） | `Ark Plan`：启动卡与换配置卡上的供应商显示名 | 否 |
| `COVEY_ARK_HARNESSES` | `core/ark.py`（`gateway_fields`、`signature`） | `codex,claude`：逗号分隔，限定 `ark/` 生效的 Harness（`codex`/`claude` 子集） | 否 |
| `COVEY_ARK_MODELS` | `core/ark.py`（`gateway_fields`、`signature`） | 空：逗号分隔的静态/兜底模型 ID 清单（不带 `ark/` 前缀）；留空仅从 `<base_url>/v1/models` 动态拉取 | 否 |
| `COVEY_ARK_WIRE_API` | `core/ark.py`（`gateway_fields`、`signature`） | `responses`：Codex 端 `ark/` 使用的 `wire_api`（`responses` 或 `chat`） | 否 |
| `COVEY_ARK_CLAUDE_AUTH` | `core/ark.py`（`gateway_fields`、`signature`） | `ANTHROPIC_AUTH_TOKEN`：Claude Code 端 `ark/` 中继向上游注入的鉴权方式（`ANTHROPIC_AUTH_TOKEN` 发 `Authorization: Bearer`，`ANTHROPIC_API_KEY` 发 `x-api-key`） | 否 |
| `AGY_ACCOUNTS_DIR` | `backends/agy/accounts.py`（`accounts_dir`：`agy-as` 账号目录根路径） | `~/.agy-accounts` | 否 |
| `AGY_CMD` | `backends/agy/accounts.py`（`main`：`agy-as` 调用的 `agy` 可执行文件） | `agy`（PATH 上的） | 否 |
| `COVEY_MANAGED` | `app/unified.py` | Manager 启动 Bridge 时设成 `1`，不要手设 | 否 |
| `COVEY_REQUIRED_MOUNT` | `service/manager.py` | 开机守护设置，不要手设 | 否 |
| `COVEY_RUNNER_PYTHONPATH` | `app/runner.py` | Bridge 交给任务进程，不要手设 | 否 |
| `COVEY_TASK_DIR` | `app/leftovers.py`、`core/device_link.py`、`service/manager.py`（有它就是在一轮的 shell 里：拉起的 Manager 不带那一轮自己的标记和中继地址） | 任务进程给本轮命令设置，不要手设 | 否 |
| `COVEY_OWNER_TOPIC`、`COVEY_OWNER_JOB` | `core/task_processes.py`、`app/runner_spawn.py`（任务进程注入的内部归属标记：`Txxx`、`#xxx`，供看门狗在共享盘红灯时纯 `/proc` 反查高 I/O 进程组归属；`service/manager.py` 和 `service/memguard.py` 启守护进程时自动剔除） | 任务进程运行时注入，不要手设 | 否 |
| `TEST_MAP_RUN`、`TEST_MAP_SCOPE` | `core/device_transport.py`、`core/device_shim.py` | 测试框架 `scripts/test_map.py` 设置，不要手设：透传给本地测试 shim 并为未显式设超时的测试 shim 加上限 | 否 |
| `CODEX_HOME` | `core/paths.py`（`codex_home`，Codex 的会话目录和 Pi 借用的登录都从它取）、`core/model_settings.py`、`backends/codex/consult.py`（协作咨询轮的私有 home 从它链接） | `~/.codex` | 否 |
| `COVEY_CLAUDE_HOOKS` | `backends/claude/hooks.py`（`enabled`：`TurnHooks.registration` 据此在每轮 Claude Code 的 initialize 里注册 SDK hook） | 开：子 Agent（Explore 除外）开工时收到守则（`SubagentStart`），子 Agent 调 `mcp__bridge__*` 被拒（`PreToolUse`），管家这一轮自己调满 6 次非 Bridge 工具时提醒一次交给话题（`PostToolUse`，主人说了“你直接做”的那一轮没有）；`0` 关：不注册，每轮和原来一样 | 否 |
| `CLAUDE_CONFIG_DIR` | `backends/claude/sessions.py`、`backends/claude/redaction.py`、`core/maintenance_rules.py`、`core/claude_retention.py`（只读它的 `settings.json`，诊断页和 `./install` 提示会话保留几天） | `~/.claude` | 否 |
| `CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY`、`CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING` | `backends/claude/bridge.py`（Bridge 的环境里设了就用它的值，否则给 claude 子进程设成 `1`） | `1` | 否 |
| `DSH_HOME` | `backends/dsh/bridge.py` | `~/.dsh` | 否 |
| `COVEY_ARK_HOSTING`、`COVEY_ARK_HOSTING_DIR`、`COVEY_ARK_RUNTIME_DIR`、`COVEY_ARK_STATE_HOME`、`COVEY_ARK_ROOT`、`COVEY_ARK_RUNIT_SYSTEM_DIR` | `service/ark_hosting.py`（Ark Connector 兼容承载层：默认关，不设时不启后台线程；显式执行 `python3 -B -m covey.service.ark_hosting` 时读取后端选择 `auto`/`runit`/`systemd`、承载目录、运行期目录、官方状态目录、官方 runtime 根目录与可选系统 runit 挂载目录） | 空（默认 `<数据根>/ark-connector`、`/var/lib/ark-connector/users/<uid>/state`、`/usr/lib/ark-connector-headless/runtime/current`、`/etc/service`） | 否 |
| `XDG_RUNTIME_DIR`、`DBUS_SESSION_BUS_ADDRESS` | `service/ark_hosting.py`（只读复用已有用户运行目录与 D-Bus 会话总线，缺失时在 runit 后端下自动回退至承载层私有目录） | 系统会话值 | 否 |
| `LARK_BRIDGE_CODEX_SANDBOX`、`LARK_CLAUDE_BRIDGE_SKIP_PERMISSIONS` | `core/ignored_env.py`（不再设默认值，只为拦截而读：Bridge 启动日志、`service/doctor.py`、`scripts/deploy_bridge.sh`、`scripts/bootstrap_harness_bridge.sh`） | 不设 | 是：已不生效；服务命令行写 `--sandbox`，`harnesses.json` 写 `--no-skip-permissions` |

Bridge 的参数：默认 Harness（Codex）和 Bridge 自己的写在服务命令行，其余 Harness 的写进 `harnesses.json`（见 [Harness](harnesses.md)）。默认值以 `--help` 为准。

| 参数 | 谁读 | 默认 | 弃用 |
| --- | --- | --- | --- |
| `--harness` | `bin/covey_bridge.py` | `unified`（唯一的选项） | 否 |
| `--state-dir`、`--workdir`、`--profile` | `app/harnesses.py`（每个 Harness；非默认的由 Bridge 填） | 状态目录、当前目录、`COVEY_PROFILE` | 否 |
| `--harness-config`、`--owner`、`--app-id`、`--pairing-file` | `app/unified.py`（`--harness-config` 另有 `service/plugins.py` 的 `deploy-check` 读，部署前扩展检查用） | 空 | 否 |
| `--run-dir`、`--await-handoff`、`--compact-only` | `app/runner.py`（任务进程，Bridge 填；`--compact-only` 是管家空闲时的压缩进程，`app/idle_compaction.py`） | 无 | 否 |
| `--model`、`--reasoning-effort`、`--sandbox`、`--codex-cmd`、`--codex-timeout` | `backends/codex/bridge.py` | `gpt-6-astra`、`max`、`danger-full-access`、`codex`、0（不限） | 否 |
| `--model`、`--effort`、`--claude-cmd`、`--claude-timeout`、`--no-skip-permissions`、`--claude-login-shell`、`--claude-auto-compact-window`、`--claude-compact-between-turns` | `backends/claude/bridge.py` | `opus`、`xhigh`、`claude`、0、关、关、空、空 | 否 |
| `--claude-transport` | `backends/claude/bridge.py` | `stream-json` | 旧配置也可显式指定 |
| `--model`、`--reasoning-effort`、`--dsh-cmd`、`--dsh-timeout` | `backends/dsh/bridge.py` | 见 `--help` | 否 |
| `--model`、`--reasoning-effort`、`--pi-cmd`、`--pi-timeout` | `backends/pi/bridge.py` | 见 `--help` | 否 |
| `--model`、`--reasoning-effort`、`--agy-cmd`、`--agy-timeout`、`--no-skip-permissions` | `backends/agy/bridge.py` | 空（agy 自己的默认模型）、空、`agy`、0、关 | 否 |

`scripts/deploy_bridge.sh` 自己的参数不在这张表里（表只列 Bridge 读的）：`--ext-repo`、`--ext-commit`、`--allow-core-mismatch` 让它把核心检出和扩展检出拼成一个 release，不给时只部署 `--repo` 一个检出，`--ext-commit` 默认 `HEAD`；`--allow-rollback` 让它部署不包含现网提交的版本（有意回滚），`--allow-extension-checks` 放行没过的扩展自检（`pre.extension_checks`），另一个部署正在跑时它退出码 3、不部署；用法见[部署新版本](deploy.md#部署新版本)。

`harnesses.json` 里除了 `args` 还读每个 Harness 的 `models_first`（`app/harnesses.py` 的 `models_first`，`app/unified.py` 读入，`app/launch_models.py` 的 `first_models` 排序；不写时顺序不变），见 [`--harness-config` 文件](harnesses.md#--harness-config-文件)。扩展的 Harness 另有的参数和档位文件见扩展自己的 README。

其他程序的参数，用法见各自的 `--help` 和对应文档：

| 参数 | 谁读 | 默认 | 弃用 |
| --- | --- | --- | --- |
| `--root`、`--state-dir`、`--workdir`、`--profile`、`--interval`、`--health-timeout`、`--log`、`--dry-run`、`--preset` | `service/manager.py`（`bin/covey_service.py`；`--dry-run` 是 `set`、`unset` 的：只打印会改什么，见[改开关三步](#改开关三步)；`--preset showcase` 是 `set` 的：打开[演示套餐](#演示套餐)里清单没设或设成关的开关） | 见 `--help` | 否 |
| `--root`、`--mode`、`--activate`、`--label`、`--status`、`--uninstall`、`--no-autostart` | `service/install.py` | 见 `--help`（`--mode` 有 `auto`、`systemd`、`launchd`、`cron`、`manager`，扩展可加；`auto` 在没有 systemd/launchd 时给 crontab 加一行 `@reboot`，`--no-autostart` 跳过；`--label` 是 launchd 标签，默认 `com.covey.manager`；公司托管模式的 `--persistent-virtio-pfs` 见扩展 README） | 否 |
| `--root`、`--runtime-only`、`--skip-events`、`--probe-harnesses`、`--json`、`--summary` | `service/doctor.py`（`bin/covey_doctor.py`；`--json` 打完整的 JSON 报告，`--summary` 打中文摘要和每项的下一步，见[排障 · 健康诊断](troubleshooting.md#健康诊断)） | 都不给时：输出是终端就打中文摘要，管道和脚本照旧拿到 JSON | 否 |
| `--data-root`、`--dir`、`--port`、`--page-url`、`--public`、`--public-port`、`--bind`、`--tls-cert`、`--tls-key`、`--restore-db` | `service/web_selfhost.py`（`python3 -B -m covey.service.web_selfhost`，不另设 `bin/` 入口） | 准备自托管网页：写开放接口密钥文件（600，已有的不覆盖）和 `web.json`，打印要在服务清单里设的开关。`--data-root` 默认数据根，`--dir` 自托管构建产物目录（`dist-selfhost` 的绝对路径），`--port` 默认 18650，`--page-url` 写进 `web.json` 的 `page_url`（飞书卡片「打开网页」的地址，默认 `http://127.0.0.1:<端口>/`，已有的不给参数时保留）；`--public ADDR[,ADDR]` 开公网 HTTPS 直连（`auto` 在终端里用本机的公网地址问一次确认），`--public-port`（默认 18443）、`--bind`（默认 `0.0.0.0`）、`--tls-cert` 和 `--tls-key`（自己的证书，绝对路径、一起给），并打印要放行的端口、网页地址、证书指纹、第一次信任的步骤和飞书确认登录三步；`--restore-db PATH` 只做恢复：从每日备份包或 `pglite.tar.gz` 恢复网页数据库 | 否 |
| `--backend`、`--hosting-dir`、`--runtime-dir`、`--state-home`、`--ark-root`、`--system-runit-dir`、`--service`、`--activate`、`--attach-system`、`--stop-supervisor`、`--probe-cli`、`--no-manage-dbus`、`--json` | `service/ark_hosting.py`（`python3 -B -m covey.service.ark_hosting`，不另设 `bin/` 入口） | Ark Connector 兼容承载（支持 `runit` 与 `systemd` 自动探测，不硬编码 `systemd`）；默认关闭，子命令 `install`、`start`、`stop`、`restart`、`status`、`health`、`env`、`rollback` 见[运维 · Ark Connector 兼容承载](operations.md#ark-connector-兼容承载默认关) | 否 |
| `--state-dir`、`--app-id` | `service/pairing.py` | 见 `--help` | 否 |
| `--config`、`--data-dir`、`--dry-run`、`--duration`、`--kill`、`--parent-pid`、`--target`、`--as-mib`、`--alert-levels-mib`、`--rg-guard`、`--search-kill-mib` | `service/memguard.py` | 见[内存看门狗](operations.md#内存看门狗) | 否 |
| `--state-dir`、`--apply`、`--dry-run`、`--destination`、`--restore`、`--verify` | `core/maintenance.py` | 见 [备份、归档与维护](operations.md#备份归档与维护) | 否 |
| `--new` | `core/paths.py` | 解析数据根下的组件目录 | 兼容已安装的 bootstrap |
| `--state-dir` | `core/workspaces.py` | 见 `--help` | 否 |
| `--json` | `service/plugins.py`（`bin/covey_plugins.py`） | `list` 的 JSON 输出；子命令 `list`、`enable`、`disable`、`doctor` 见[扩展](architecture.md#扩展)的「装和卸」 | 否 |
| `--state-dir`、`--no-probe`、`--json` | `service/device_check.py`（`bin/covey_devices.py`） | 见 `--help`；见[多设备](#多设备开发中默认关)的「自检」 | 否 |
| `--root`、`--extra-root` | `backends/codex/workspace_reader.py` | 见 `--help` | 否 |
| `--notes` | `backends/claude/tool_guard.py`（`bin/covey_tool_guard.py`：代答话题 Claude Code 的 PreToolUse 钩子，Bridge 自己写进那一轮的 `--settings`） | 空：编辑工具哪里都不能写；Bridge 给的是联系人的笔记目录 | 否 |
| `--home`、`--start`、`--idle`、`--max`、`--dy` | `feishu/web_client.py`（`bin/covey_feishu_web.py`） | 见 [浏览器服务](testing.md#浏览器服务) | 否 |
| `--app-id`、`--home`、`--plan`、`--login-from`、`--console`、`--login-seconds` | `feishu/app_console.py`（`bin/covey_app_console.py`） | 见[自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | 否 |
| `--profile`、`--app-id`、`--review`、`--json`、`--python`、`--login-from`、`--work` | `service/app_check.py`（`bin/covey_app_setup.py`） | 见[自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | 否 |
| `--reconfigure`、`--skills`、`--non-interactive`、`--data-home`、`--workdir`、`--keep-login`、`--no-browser`、`--no-autostart`、`--profile`、`--app-name`、`--no-start`、`--showcase`、`--web`、`--web-public`、`--browser-login-dir`（验收用，隐藏，见[运维](operations.md#服务托管)） | `service/installer.py`（`./install`、`bin/covey_install.py`） | 见[安装](install.md#选项)；`--showcase` 写[演示套餐](#演示套餐) | 否 |
| `--home`、`--console`、`--shots` | `feishu/install_browser.py`（`bin/covey_install_browser.py`，`./install` 起的浏览器会话） | 见[安装](install.md#它做了什么) | 否 |

## 已下架项与旧配置

已下架的 Harness 和供应商、不再读取的变量和参数、旧菜单键、旧卡片和旧安装方式现在会怎样，见[已下线的功能与旧配置](legacy.md)。只升级老部署时才用得到。
