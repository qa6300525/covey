# 架构与开发说明

改代码前读[总览](#总览)、[代码布局与约束](#代码布局与约束)和两条数据流，再读要改的那一节（`grep -n '^#' docs/architecture.md` 取行号）。本文写结构、数据流和不变量；按文件找代码见[模块表](code-map.md)，字段和细节见模块 docstring，常量、文案和日志格式以代码为准，规则的来由见架构决策记录。用户行为见[使用指南](usage.md)，部署见[运维指南](operations.md)和[配置](configuration.md)，验证见[测试与验收](testing.md)。

## 总览

进程、后台线程和谁重启谁见[服务组成](operations.md#服务组成)。

| 进程 | 做什么 | 入口 |
| --- | --- | --- |
| Bridge | 消费飞书事件、路由、建任务、排队、认领任务进程、重投、维护 | `bin/covey_bridge.py` → `app/unified.py` 的 `UnifiedBridgeApp.main()` |
| 任务进程 | 跑完一个任务（后端、任务卡、投递）；Bridge 重启或部署时继续 | `bin/covey_runner.py --run-dir <state>/runs/<任务键>` → `app/turns/runner.py` 的 `runner_main` |
| Manager、看门狗 | 服务管理、开机拉起、内存兜底 | `service/manager.py`、`service/boot.py`、`service/memguard.py` |

Bridge 管家跑事件消费者（`lark-cli event consume <事件> --as bot`，每行一个事件）；其余后台线程（outbox、维护、看板等）异常退出后由 `core/loops.py` 的 `supervised` 重建。

## 代码布局与约束

### 分层与包职责

`covey/` 是唯一的实现包，`bin/` 只放入口壳。依赖只能从上往下：

```text
bin/  →  app/  →  feishu/ · cards/ · backends/<名字>/  →  core/
                                    service/（不导入 app/、cards/；可用 core/、feishu/、backends/）
```

| 包 | 职责 | 不许做 |
| --- | --- | --- |
| `core/` | 和飞书无关的数据、契约和纯函数：记录、状态机、锁、调度、路径、进程、`runs/` 协议、Harness 契约 | 导入 `app/`（函数内也不） |
| `feishu/` | 飞书接口：出站 `Messenger`、幂等写与回执、SDK、CardKit、媒体、事件消费者 | 渲染卡片、改任务状态 |
| `cards/` | 只渲染：数据进、卡片 JSON 出；骨架和元素预算在 `elements.py`，保持首次发送时的键顺序 | 写状态、调飞书、处理点击 |
| `backends/<名字>/` | 一个后端一个目录（`codex`、`claude`、`dsh`、`agy`；[扩展](#扩展)带来的后端在扩展自己的目录里）；`gateway/` 是模型网关的连接、模型目录和中继，可被别的后端导入 | 导入 `app/`、`feishu/`、`cards/` 或别的后端 |
| `app/` | 组合根、各 Harness 的 `BridgeApp` 和组件、任务进程两端、worker、卡片控制器。按功能分成 13 个子包，从上到下 `web` > `clicks` > `steer` > `turns` > `collab` > `launch` > `panels` > `proxy` > `project` > `butler` > `memory` > `questions` > `nodes`，下层不导入上层（模块顶层的导入，`tests/test_structure.py` 的 `AppLayersTest`，现有的往上导入列在 `tests/golden/app_layers.json`，只减不增）；到处用到的底座和组合根（`unified.py`、`app.py`，不参与层序）留在 `app/` 根，新模块放进所属的子包；搬家用 `scripts/move_modules.py`，旧导入路径的过渡别名在 `app/old_paths.py`（[搬模块进子包](testing.md#搬模块进子包)） | 写卡片 JSON 字面量 |
| `service/` | Manager、看门狗、doctor、安装 | 导入 `app/`、`cards/` |

这些方向由 `tests/test_structure.py` 检查，`if TYPE_CHECKING:` 下的导入也算。

### 对象怎么组合

- `UnifiedBridgeApp`（组合根；`app/clicks/card_routing.py` 的 `CardRouting`、`app/turns/job_dispatch.py` 的 `JobDispatch` 是它的两半）建一个 `Runtime`（进程状态，`app/runtime.py`）、一个 `Messenger`，每个 Harness 一个 `Harness`（只有数据，`app/harnesses.py`）和一个 `BridgeApp`（`app/app.py`），加 `Topics` 和卡片控制器。任务进程按 `handoff.json` 里的 `Runtime.cli_argv` 再建一遍，用 `task_runner=True`：只有 Bridge 用的控制器、功能和机器人菜单（`UnifiedBridgeApp.PARTS`）第一次用到时才建、才导入模块（任务进程每轮都起，启动时间算在每个任务上；`runner.py` 的 `warm_parts` 在任务跑起来 3 秒后补建，第一次转发的点击不用等）；启动、维护和服务管理的模块只在 `main()` 里导入。新加的 Bridge 专用控制器加进 `PARTS`，不要在 `unified.py` 顶层导入；`test_unified_bridge` 的 `TaskRunnerPartsTests` 查任务进程启动后没有导入它们。
- `BridgeApp` 不继承任何类，入口只有话题消息、卡片点击、出队任务、启动时的过期任务；组件在 `__init__` 里按引用拿协作者。`Cards`（`app/clicks/cards.py`）是任务卡和执行过程面板唯一的写入方。
- 可选功能对象自报 `threads()`、`menu_items()`，汇总进后台线程和菜单表；没配置时不起后台线程、不加入口。`main()` 的停止步骤按顺序写在一个函数里，由 ExitStack 调用。

### 硬约束

- `bin/` 入口先把本 release 的仓库根插到 `sys.path` 最前再导入包，`ArgumentParser(prog=...)` 固定程序名。包内文件不作脚本运行；起子进程用 `core/paths.py` 的 `entry_script(name)`。
- `__init__.py` 全空。扩展的隔离解释器导入的 `core/` 模块只用标准库（公司扩展的清单在 扩展 tests 里的结构测试）；改了在那个解释器里跑扩展的测试，见扩展 README。
- `service/boot.py`（由 PID 1 加载）和 `service/memguard.py`（复制到本地盘运行）只用标准库、不导入本包。
- 原子写（临时文件加替换）收在 `core/state.py` 的 `atomic_write_bytes`，`write_private_text` 建在它上面；流式写（gzip、tar、复制大文件）和要保留特殊权限的写留在原处。`service/memguard.py`、`core/node_agent.py`、`core/device_shim.py` 要在设备上或独立进程里只用标准库运行，里面自带一份原子写，是故意的重复，不要合并进 `core/state.py`。
- 文字、卡片和 CardKit 写都经 `Messenger`；已发卡片的写从 `core/card_sequence.py` 的 `reserve` 取 sequence；按钮 kind 先登记在 `app/card_actions.py`；补充投递记录只经 `core/deliveries.py` 的 `update_delivery` 改。
- 子进程用 `core/process.py`：`stream_subprocess_lines` 超时和停止（`JobCancelled`）都停整个进程组；`stop_group` 先 SIGTERM 再 SIGKILL，活下来的只报告不抛。宽限秒数用那里的 `GRACE`（停一个 Harness 进程）和 `COMMAND_GRACE`、`KILL_WAIT`（按 pidfd 停一条命令，`stop_pidfds`）；超时后杀整组用 `kill_group`，一轮的总时限用 `deadline`、`expired`、`seconds_left`，进程不出声太久的看门狗用 `IdleWatch`，后端不再自己写 `os.killpg`。
- 一轮里常驻的 Harness 进程用 `core/stdio_process.py`：`StdioProcess`（起进程组、读线程、stderr 环形缓冲、写锁、`end` 宽限关闭），JSON-RPC 的用它上面的 `JsonRpcProcess`（请求 id、通知与回答）。一轮怎么收尾（取消、超时、进程失败到 status 和失败码，旧协议照旧抛出，进程收没收干净）用 `core/turn_outcome.py`；一轮的工具限制档位（`TOOL_LIMIT`、只读的几档、`DEVICE_TOOLS`）查 `core/tool_limits_map.py`。这三个只用标准库。
- JSON 用 `core/state.py`：`read_json` 错误上抛；`write_json` 各写方用自己的临时文件再替换；`write_durable_json` 返回前落盘。
- 读了要写回同一个文件时用 `core/state.py` 的 `read_for_write`（或 `update_json`），在写方持的锁里读：没有文件给空值，文件在但读不出（网络盘一时出错、半截文件、不是对象）抛 `Unreadable`（是 `OSError`），这次不写，界面回“暂时读不出，未改动”。`read_object` 读不出给 `{}`，只给只读路径用；写回前用它读会把整份文件盖成只剩这次改的几项（`tests/test_structure.py` 的 `StateWriteTest` 查，现有的列在 `tests/golden/state_writes.json`，只减不增）。
- 按后端区分的路由和问答证明从 `core/roster.py` 派生；谁被服务只由 `app/access.py` 判断。
- 兼容：现网 `harnesses.json` 能解析；`runs/<任务键>/` 和旧 release 的任务进程双向兼容；旧记录照常读（旧的内嵌执行过程由 `core/migrate.py` 一次性写成 `traces/<任务键>.jsonl`）；旧卡上的 kind 照常工作或带提示拒绝。

### 代码位置

跨模块的分工（一个模块一行的表在 `AGENTS.md`）：

- **卡片渲染**：骨架、按钮、折叠面板和元素预算（`CARD_NODES`、`CARD_BYTES`）在 `cards/elements.py`，菜单面板、启动卡、回执、目录浏览共用它的面板样式；CardKit 写的 JSON 在 `cards/cardkit_actions.py`；表单卡的发布与整卡替换在 `app/form_cards.py`。
- **执行过程**：数据 `core/trace.py`（`ToolTrace`），落盘 `core/trace_store.py`，面板数据 `cards/trace_view.py`，画面板 `cards/trace_updates.py`，卡上数字 `cards/facts.py`。状态行：`core/longtask.py` 的 `TaskMonitor` 收集事实，`core/status_line.py` 的 `status_text` 出文字；状态词在 `core/turn_words.py`。各后端的事件适配器共用 `core/steps.py`。
- **启动卡与换配置**：`app/launch/launch.py`、`app/launch/launch_submit.py`（提交、worktree 启动）、`app/launch_models.py`（`CATALOG_FILTERS`）、`app/launch/preselection.py`（纯函数预选）、`app/launch/model_usage.py`、`app/launch/model_picker.py`、`app/launch/directory_picker.py`；换配置 `app/launch/harness_switch.py`，改绑定 `app/binding.py`，交接 `app/launch/switch_handoff.py`。
- **设备通道**：底座和护栏 `core/device_access.py`，命令行 `core/device_cli.py`（`bin/covey_device.py`），只读轮的设备工具 `core/device_tools.py`（在 `backends/codex/workspace_reader.py` 里：Codex 的工作区服务，Antigravity 和 Claude Code 不带 `--root` 的同一个服务），一轮的起止 `app/turns/repos_turn.py` 的 `start_devices`、`settle_devices`（`app/turns/runs.py`、`app/turns/worker.py` 调它们），话题记录的 `devices` `core/topics.py` 的 `update_devices`，设备端的标记和收割 `core/device_shim.py` 的 `exec`、`reap`，连不上时的登记 `core/device_reap.py`。见[设备通道](#设备通道)。
- **任务进程两端**：起进程 `app/turns/runner_spawn.py`，收发 `app/runner_ipc.py`（`RemoteControl`、`RunnerLink`），认领和收尾 `app/turns/detached.py`；文件名和收发原语 `core/run_dir.py`；退出前等的后台线程 `core/background.py`。
- **投递**：结算 `app/turns/turn_settle.py`，发送 `app/turns/turn_delivery.py` 的 `TurnDelivery`（`app/turns/worker.py` 调它）和 `app/turns/answer_delivery.py`，答案卡 `cards/answer_card.py`、`app/turns/answer_cards.py`，重投 `app/turns/redelivery.py`、`app/turns/outbox.py`，恢复 `core/recovery.py`、`app/turns/recovery_cards.py`。
- **看板**：`app/panels/pins.py`、`app/panels/status_cards.py`、`core/board_read.py`、`app/panels/overview.py`、`app/panels/topic_seen.py`。管家和回带见[管家](butler.md)，代答见[代答](proxy.md)。
- **整理专项**：`app/project/project_tidy.py` 的 `ProjectTidy` 是协调器，不继承任何类：`__init__` 里依次造出各部件（构造参数就是它的依赖），自己管后台线程（`tick`）和话题要点收集（`scan`、`saw`；实时归并已删），对外方法（`start`、`claim`、`matches`、`show_joined`、`web_*`）转给有它的部件。部件从下往上：纯函数和提议的认领 `app/project/tidy_facts.py`，共享状态 `app/project/tidy_state.py`（`busy`、`progress`、`counted`、`handed`），话题在卡上的字样 `app/project/tidy_words.py`，照办（建、归进、移出、合并、拆、收起，标话题的卡）`app/project/tidy_apply.py`，提议新专项、提议卡与跟着归并更新 `app/project/tidy_proposals.py`，定时或手动的一次整理与整理卡 `app/project/tidy_run.py`，卡片点击 `app/project/tidy_clicks.py`，网页面板 `app/project/tidy_web.py`。上面的部件只调下面的，`TidyPartsTest` 检查导入方向。

## 一条消息的数据流

```text
feishu/events.py consume：每个订阅一个 lark-cli 消费者，逐行交给回调
 → app/clicks/card_routing.py handle_event：配对；Access.admit；inbound-messages/ 去重；启用的扩展、管家或话题路由
 → app/topics.py Topics.route：core/workspaces.py 的 topic_context 找到或建立 topic.json，按 harness_id 选 BridgeApp
 → app/app.py BridgeApp.handle_event：附件、转发、被回复消息；有待答问题 → app/clicks/interaction.py 走问答；否则写历史
 → app/submission.py submit_topic_job：未开始 → 按预选 start_at_once 直接开工（预选不出时退回 waiting_workspace + 启动卡）；已开始 → 排队卡；先写 queued/ 再入队
 → 前面的任务在跑（COVEY_TOPIC_STEER）→ app/steer/steering.py steer_on_arrival：像点排队卡上的补充一样送进它，卡换成回执
 → core/scheduler.py WorkspaceScheduler：同话题串行，跨话题有上限地并行
 → app/turns/job_dispatch.py process_reply_job：核对绑定和快照、预检、Harness.ensure_started
 → app/turns/detached.py run_detached → app/turns/runner_spawn.py start_runner：写 handoff.json，起任务进程
 → app/turns/runner.py runner_main → app/turns/worker.py process_bridge_reply_job
 → app/turns/runs.py Runs：提示词（app/prompts.py）和 RunRequest → backends/<名字> 的 backend.run()
 → 后端事件 → Interaction.structured_harness_event → core/trace.py → cards/trace_view.py → Cards → app/clicks/task_card.py
 → RunResult → app/turns/turn_settle.py settle_turn：保存 → 会话保护 → 授权
 → TurnDelivery.deliver：答案卡；管家回带挂钩 after_turn；失败留给 app/turns/outbox.py
 → done.json、exit.json → Bridge 的 finish_detached 收尾，未结束的记录标 interrupted，原卡换恢复卡；再跑这一轮的收尾 after_job
```

### 用户消息的去向

用户的每条消息（飞书 `om_…`，网页 `web-<op_id>`）进来以后只有下面这些去向，`core/inbound_ledger.py` 的 `where(state_dir, message_id)` 读出来，只读：不加锁、不发请求、不建目录。`bin/covey_inbound.py where <id>` 和 `recent` 是它的命令行（`--state` 必填）。

| 去向 | 记录 | 用户看得见 |
| --- | --- | --- |
| 变成一轮（话题里的、管家的、网页发的） | `jobs/<消息 id>.json`（任务键就是消息 id）；条目的 `job` | 任务卡、答案卡、表情 |
| 开跑前并进排队的任务、或排队卡送进在做的任务（`COVEY_TOPIC_STEER`） | 本条的任务记录 `status=cancelled` 加 `merged_into_job_id`；补充的送达记录 | 点“现在补给”的有补充回执卡；自动送的没有，只有 DONE 和任务卡的“最新补充”行 |
| 管家的补充送进在做的一轮 | 送达记录 `interaction-deliveries/`；条目的 `supplement`（话题和任务号） | 开了同时做几件事是并进的表情；没开的现在也补上这个表情（以前没有） |
| 当成问题的回答 / 暂存等答案 | 问题记录、`held-notes/`；条目的 `answer`、`held_note` | 问题卡、暂存卡 |
| 停止词 | 条目的 `stop_word` | 停止的回复 |
| 斜杠命令、扩展认领 | 条目的 `command`、`extension` | 命令的卡 |
| 让给外部渠道插件（只有插件自己也收到、会接手的那几种，见下） | 条目的 `yielded` | 插件那边的回复 |
| 没处理：群里只有 @、没有读得出的内容、机器人身份未知、配对在群里 | 条目的 `ignored` 和原因（`Access.ignore`，只记用户的，群里没 @ 的不记） | 读不出内容的现在回一句；其余只有日志 |
| 被拒绝：话题冻结、回答被拒 | 条目的 `refused` | 话题里有说明 |
| 入队出错、没排上队 | 条目的 `error`、`not_queued` | 出错的现在回一句；没排上队本来就有说明 |
| 收下后没处理完（重启在中间） | 条目有 `at`、没有 `fate`，也没有任务记录 | 重放时发现的，回一句让用户再发（`lost`，只一次） |
| 重复投递 | 不新建；以第一次的记录为准 | 无需 |

条目是每条消息在 `inbound-messages/<sha256(消息 id)>` 里的一小段 JSON（原来是空标记，同一个文件，7 天后维护清掉，备份不收）：`at`、`chat_id`、`text`（前 40 字）、`fate`、`reason`、`topic_id`、`job_id`，管家把它当补充送进在跑的一轮时还有 `supplement_topic`。写它尽力而为：从不抛错，只持进程内的一把小锁，锁内不发请求；读口先看任务记录和送达记录，再看条目，所以升级前的消息只要任务记录还在也查得到。一条消息的条目没有 `fate`、没有任务记录，过了 `STALE_SECONDS`（120 秒）就算“收下后没处理完”。

管家送补充之前先在条目里写明送往的话题（`supplement_topic`），送达后马上记 `supplement`。认领判定里，这个话题下这条消息的送达记录（不是 `refused`）和任务记录一样算已提交（`committed_by_record`）：路由在送达和记去向之间抛错、或进程死掉，`release_if_uncommitted` 不删标记，飞书重投时判重复；不然重投时那一轮可能已经结束，同一句话会变成新的一轮再做一遍（[formal/README.md](../formal/README.md) 的两次路由反例）。

**让给外部渠道插件**：渠道插件的清单写了 `contributes.channel.yields: ["feishu"]`（如以用户本人身份收飞书消息的 feishu-personal），官方机器人也只把插件自己同样收到、会接手的消息让给它：用户本人发的纯文本，以插件的直答前缀开头（插件配置里的 `agent_prefix`，默认 `/agent`；前缀后面跟空格、中英文冒号或逗号都算）或是 `/stop`、`/停止`、`/停`，而且插件的网页通道在接手（1.2 及以前看配置里的网页通道模式要是完整模式，1.3 起没有模式，连上就接手；`app/channels/subprocess_adapter.py` 的 `takes_over`，挂载时作为让步条件；`app/channels/registry.py` 的 `set_yield` 不给条件就不让）。富文本消息只让给能照官方同样读法认出命令的插件（`reads_rich_text`：1.3 起的 feishu-personal，开头的图片跳过、有标题的不算命令；1.2 及以前读成“[富文本] …”，不让）。其余一律留给官方机器人：和机器人的私聊、个人群和群里的普通对话、引用卡片的回复、话题串里的普通回复、网页发的话（`web-…`，不是飞书的消息）、@ 机器人的。斜杠停止词在官方有东西可停时也留给官方：它回在或引用官方话题的消息，或者顶层发时这个会话里有管家的任务在跑；插件那份副本找不到官方的任务，只会回一句没有在做的事。`/agent` 一律让给插件，同一个请求不会跑两遍（`app/clicks/card_routing.py` 的 `_feishu_yields`）。插件以用户身份发的回复最后一行都是 `— 🤖 Covey` 尾标（`app/channels/text_router.py` 的 `format_agent_reply`），飞书也把它当用户的消息推给官方机器人：官方收到用户本人的飞书消息、最后一行正好是这个尾标、又不以 `/agent` 开头时，当作回声丢掉，记一行日志，入站台账去向记“没有处理”（原因 `plugin_echo`），不交给管家，免得管家拿 Covey 自己的回答再跑一轮（`_route_claimed_event`）。粘了一段回复又接着写的、引用回复的、网页发的话都照常处理。插件算连上只看它自己报的 `channel.status`，而且要是这次启动的进程报的：进程在跑不算（可能没登录、没开接管 `/agent` 的模式）；核心记下每个插件最近一次报告，适配器因启用、升级、回滚重挂时回放，回放不覆盖插件随后发的新报告（`app/unified.py`）。网页发给管家的话要是没被收下（`yielded`、`ignored`），网页那条显示发送失败和原因，不当作已发出（`web_message`）。

### 谁被服务

`app/access.py` 的 `Access`（`Runtime.access`，任务进程里也有）是唯一的判断处，别处不比较 open_id。

- **消息**（`admit`）：私聊只认用户，配对也只在私聊；群里只认 @ 了本机器人的消息（@所有人不算），发送者是用户或这个群已开放。被拒的记一行 `ignored message … reason=…`。
- **别人私聊**（`stranger`）：私聊里被拒的 `not_owner`，`app/panels/strangers.py` 回对方一句纯文本“这是某某的个人助手，只处理某某的消息”，部署设了安装说明链接（`COVEY_INVITE_URL` 或扩展的 `invite_url`）时附上。每人每天最多一次：发之前 `O_EXCL` 建 `stranger-replies/<日期>-<sha256(open_id)>` 认领（日期按 Asia/Shanghai），没发出去也不重发。用户的名字是启动时 profile 里 lark-cli 登录的账号给的（`bot-identity.json` 的 `owner_name`），不知道时不写名字：“这是一个个人助手，只处理它的使用者本人的消息”。这句话不开话题、不发卡、不跑模型；`COVEY_STRANGER_REPLY=0` 时照旧只记日志。
- **群记录** `groups/<sha256(chat_id)>.json`（`core/groups.py`）：只有 Bridge 写（`group` 锁）。没有设置、也不发卡：群自己开放（群聊卡、启用确认卡和免@ 已下线）。用户在群里 @ 一次就开放（`Access.owner_message`：第一次和上次查询失败后，在锁外查群信息，外部群只记下、一直只服务用户）；群成员 @ 一个还没开放的群时（`Access.member_message`，`admit` 带着 Bridge 的 ctx 才查），在锁外查群信息和成员列表（`Access.owner_listed`，要 `im:chat.members:read`，最多读 500 人），不是外部群、成员里有用户（机器人是被拉进用户在的群的）就开放，`activated_by` 记用户。没开放成（用户不在、查询或成员列表读失败）的记 `checked_at`，`LOOK_AGAIN`（10 分钟）内别的 @ 不再查。不能做团队空间的（`team_allowed`：个人群、`allow_team_spaces` 为 false）只记下查询结果、不开放。旧记录照旧读：已激活的仍开放；旧版本群聊卡上停用过的（`deactivated_at`）一直只服务用户，用户和成员的 @ 都不再查；等用户确认的（`pending_at`）用户下次 @ 就开放，等待的字段去掉；`free_talk*`、`asked_*` 不再读。
- **不用 @ 的只有个人群里的用户**（`unmentioned`）：在应用能收到群里全部消息时（飞书的 `im:message.group_msg`），个人群里用户不 @ 也算；@ 了别人的（`for_others`）、代答群（`proxy_chat`）不算。免@（`COVEY_GROUP_ALL_MESSAGES`）已下线，变量不再读。
- **群成员的一轮和用户的一样**：群成员只读（`COVEY_GROUP_MEMBERS`、群记录的 `member_mode`）已下线，不再读；`Access.owner_turn` 仍分得出哪一轮是用户自己的（读用户的通用原则）。发送者跟着任务走：等启动卡的消息（`job_from_record`）、重试、检查并继续、回答后的下一轮（任务进程经 `enqueue_answer` 的 `sender_id` 交给 Bridge，旧任务进程不带时按没留发送者算）。后端照旧守得住只读的一轮（`TOOL_LIMIT` 的 `read`，见 [Harness 接口 · 一次运行](#一次运行)），只是 Bridge 不再给哪一轮设它。
- **直接开工**（`Access.starts_at_once`）：所有聊天（私聊（含关闭管家）、个人群、普通群、代答群）里一条消息开出的新话题都默认不出启动卡，`app/submission.py` 的 `publish_submission` 交给 `app/launch/launch_submit.py` 的 `start_at_once`，按启动卡本来的预选（`app/launch/launch.py` 的 `card_selection`：本聊天上次开始任务、设置里的“新话题”、本聊天常用的思考预算）在主目录绑定话题、排上等着的消息，并记成本聊天的上次开始任务；只有预选不出来（模型目录还没好、没有可推荐的思考预算、旧版留下的草稿）时才兜底发启动卡。直答话题（`topic.json` 的 `answer_only`）和扩展标了 `start_at_once` 的话题（`core/topics.py` 的 `set_start_at_once`）同样走这条路径（`app/submission.py` 的 `starts_unasked`）。管家调用 `topic_send` 遇到停在启动卡上的话题时，也会先按预选调用 `start_at_once` 替话题开工、收掉旧启动卡，再把话转进去。
- **引用一条没人认的消息**：顶层（没有 `thread_id`）引用一条没有话题认的消息（`root_id`、`parent_id` 和本条都没有别名，`routes_to` 也没有，`root_id`/`parent_id` 那条也没有 `topic.json`），话题按本条开（`core/topics.py` 的 `_place`：根是本条，只写本条的别名），卡挂在本条下面；被引用的那条照旧由 `enrich_incoming_event` 按事件的 `parent_id` 读给模型。话题串里（有 `thread_id`）的照旧是串根的话题。
- **群里前面的消息**（`COVEY_GROUP_CONTEXT`，默认开，`app/panels/group_context.py`）：`BridgeApp.handle_event` 在群消息交给模型前，对一个还没有历史的话题（`history.jsonl` 为空；已有对话的话题不带）读它前面的聊天，放在 `prompt_text` 末尾；历史行、`user_text`（记忆认用户的话读的是它）和卡片仍是原话，所以这段进不了记忆，也不改来源等级。话题串（事件有 `thread_id`）用 `list_container_messages("thread", …)`，平铺的、没有引用的（`parent_id` 空）用 `list_container_messages("chat", …)`。两种机器人身份都要 `im:message.group_msg`（要租户管理员审核；没有时 Feishu 回 230027，lark-cli 退出码 3），所以先以机器人读，被拒就以用户本人读（`im:message.group_msg:get_as_user`，和代答同一个权限，要 profile 里有用户的登录；Bridge 只在用户在的群里开放，`feishu/message_read.py` 的 `IDENTITIES`），被拒的身份按 profile 记 1 小时不再试；两种都被拒才按应用记 1 小时不再读，只记一行日志。读在记录锁外、事件线程上，限时 10 秒，任何失败都只是不带。取数规则：10 条、每条 300 字、共 2500 字（超了丢最老的），丢撤回的、本机器人发的、被回复的那条、比这条晚的；每条压成一行，写法和发送者行一样（`Access.speaker`：`- 李四（用户本人）：…` / `- 张三（群成员）：…`，没有名字时 `- 用户：…` / `- 群成员 <id 末 8 位>：…`），群友不能借换行写出冒充 Bridge 标注的行（`feishu/mentions.py` 的 `quote_label_lines` 也认“群里前面的消息”这个段首）。群里 @ 的任务本来就按谁发的算来源等级（`app/questions/provenance.py`），这段是别人的话，段首写明不是用户的指令。
- **点击**（`allows`）：用户，或已开放群里的任何人。工作区管理、目录选择和菜单只给用户（`is_owner`），其他人点了在卡上拒绝（outcome `owner_only`）。
- **群成员点的记下是谁**：任务卡、派发卡上的停止按点击人分（`TaskControls.stopper`）：用户的（`is_owner`）照旧记 `cancel_requested_by` 为 `card`；别人的记 `member`（`core/jobs.py` 的 `MEMBER`，不算用户自己停的，归停住了，见 [UI 规范](ui.md#10-代码在哪)第 6 条），任务记录另存点击人的 open_id `cancel_requested_by_id`。群成员答的题，问题记录另存 `answer_by_id`（他的 open_id，`Questions.member_id`；他的 `AnswerBy` 没有 `party`，`answer_by` 里不留他）。两项都只在有值时写，旧记录、私聊和用户自己点的记录和原来一样。任务进程收到的点击事件本来就带 `operator_id`，旧任务进程照旧记 `card`。
- **空间**（`core/spaces.py`，设置见[空间](configuration.md#空间spaces)）：`owner_accounts` 里的账号都是用户；`allow_team_spaces` 为 false 时没有群开放；`personal_groups` 里的群只服务用户。默认设置下这些都不改变上面的规则。通知（早晚汇总、手上的事、告警）发到 `Access.notify_chat()`。个人群和 `owner_accounts` 的私聊各有管家（`Access.agent_chat`，`ButlerEnv.chat()` 随工具调用所属的管家），个人群有置顶菜单卡（`app/panels/group_menu.py`，记录在 `<state>/group-menu.json`）和自己的看板记录（`app/panels/group_boards.py`、`app/panels/pins.py` 的 `record_path`；手上的事、话题看板、早晚汇总的记录名带 chat_id，`notify_space` 那个群用不带 chat_id 的默认那份）。
  - 记录里仍只有一个 `owner_open_id`；只有用户本人的私聊算“用户私聊”。`owner_accounts` 的私聊记在 `<state>/owner-chats.json`（open_id → chat_id），不覆盖用户本人的 `owner-chat.json`。
  - `<state>/spaces/<sha256(chat_id)>.json` 记每个个人群的类型和标题（个人群的菜单卡写，`app/panels/group_menu.py`），还有群名和群里说话的人的名字（`core/spaces.py` 的 `note_group`，[数据约定 v61](web.md#数据约定-v61群里的话题)），不参与判断。名字由 `Access.learn_name` 按需补：群成员的消息进来时，记录里有他的名字且群成员表 7 天内读过（`names_at`）就直接用；没有时先看消息的 mentions，再在记录锁外读一次群成员表（`im:chat.members:read`，整表写回、`names_at` 记时间），读不到或没有他的，这个群 10 分钟内不再读，发送者行退回 id 末 8 位。群成员 @ 开放群时查用户在不在群里读到的成员表也顺手记下。发送者行（`Access.sender_label`）、最近的对话和续接摘要（`Runs.named_rows`）、群里前面的消息、卡片的灰字行（`core/by_line.py`）和网页都读这一份。一个 chat 是什么空间由 `Access.space_of()` 回答。
- 代答用 `owner_user_id` 认出用户自己发的消息，不是谁被服务的判断。

## 卡片点击的数据流

```text
feishu/events.py card.action.trigger
 → app/clicks/card_routing.py handle_card_action_event：Access.allows；去重
 → EARLY 表（app/unified.py）：按事件认领——启用的扩展的卡片、工作区管理、启动卡模型选择、目录选择、换配置、回退
 → PANELS 表：按 value 认领菜单面板——代答、答案卡上的采纳、看板……（飞书设置卡已下线：它的按钮 kind 不在 ACTIONS 里，按 MOVED_CARDS 回一句去网页改）
 → 话题和任务路由：任务进程活着 → app/runner_ipc.py forward_card_action 写进它的 inbox（outcome forwarded）；
     否则 BridgeApp.handle_card_action
 → app/card_actions.py ACTIONS[kind]：handler 指向组件方法；bot_only 的只在 Bridge 处理
 → 组件 3 秒内应答；慢的后续经 app/card_lanes.py 的 after_ack 排进 app/card_queue.py：同话题按序，跨话题并行
```

- 每次点击记一行 `card action kind=… outcome=… elapsed_ms=…`。
- 任务进程活着时独占本任务的卡片和记录：除 `bot_only` 按钮、启动表单提交和问题卡反馈，点击都转给它；文字回答和补充限时等确认，超时按送达未确认处理、不重发。会建新任务的操作（重试、补充重新排队、暂存消息排队）只在 Bridge 处理。
- 已下线按钮（侧聊、分叉、压缩上下文）的旧卡点击由 `app/clicks/task_controls.py` 的 `retired_action` 回一句。按钮和客户端限制见[事件、执行过程与卡片](cards.md)。

## 任务生命周期

### 状态

`jobs/<任务键>.json`，任务键是 `safe_slug(消息 ID)`；续答任务的消息 ID 是 `answer-<问题 token>`，暂存消息排队 `note-<token>`，补充重新排队 `requeue-<token 前 24 位>`。`core/statuses.py` 的 `JOB_TRANSITIONS`：

```text
waiting_workspace → queued, cancelled, failed                 话题未开始，等启动卡
queued            → running, waiting_user, done, cancel_requested, cancelled, interrupted, failed
running           → done, failed, waiting_user, cancel_requested, cancelled, interrupted
cancel_requested  → cancelled, interrupted, failed, done      用户点了停止
waiting_user      → continued, running, cancelled, interrupted 本轮结束，等必须回答的问题
continued、done、failed、cancelled、interrupted：终态
```

- 写入只经 `core/jobs.py` 的 `upsert_job_record`：`record` 锁内读改写、`revision` 加一、原子替换；表外的状态变化被丢弃，其余字段照常合并。按当前状态比较后再改用 `transition_job_record`。
- 越过转换表的只有：显式续接（`continued` 带 `resumed_by`）；投递修复（有保存正文的 `failed`/`interrupted` → `delivery_ok=True`）；延后问题的控件投递失败（→ `failed`）。
- `execution_status` 是执行事实，`status` 加 `delivery_ok` 是整体结果。没有后端运行过的任务记 `never_started=true`，统计时排除。
- 状态分组：`TERMINAL`；`ENDED`（`TERMINAL` 加 `continued`）；`NOT_ENDED`；`RUNNING = {queued, running, cancel_requested}`（重启中断、任务进程收尾、`restart_blockers` 都用它）；`WAITING`。
- 字段声明在 `core/jobs.py` 的 `BridgeReplyJob`。表单记录的状态变化列在 `FORM_TRANSITIONS`，只由测试核对。

### 排队与任务进程

`queued/<任务键>.json` 存整个任务，交接、取消或注销时删除；`job.execution_lock` 保护出队到交接。`runs/<任务键>/` 的文件名和收发在 `core/run_dir.py`：

| 文件 | 内容 |
| --- | --- |
| `handoff.json` | 重建参数和序列化任务 |
| `runner.json` | 任务进程身份和 release；Bridge 写，任务进程只在它没写对自己时补写（`registered`） |
| `wake.json` | 任务进程的身份；Bridge 每写一次收件箱就经 pidfd 发 SIGUSR1（`wake_runner`），旧 release 照旧轮询 |
| `runner.lock` | 运行锁：任务进程拿到交接后加排他锁（flock），一直持到退出；设了 `COVEY_LOCK_ROOT` 时锁文件在那里（`core/file_lock.py` 的 `open_lock`） |
| `inbox/` → `acks/` | 点击、回答、补充、重启通知、转给用户的活问题（`show_question`）与确认 |
| `requests/` → `replies/` | 续答入队请求 |
| `done.json`、`exit.json` | 只剩产物上传时、退出时 |

- 每条消息是原子写入的一个 JSON 文件，读方按文件名顺序取一条删一条。
- 预先拉起：接着就运行的任务在建任务卡之前由 `prestart_runner` 先起任务进程，它预热后等写明同一随机串的 `handoff.json`，30 秒没等到就退出。交给它时 `start_runner` 先写 `runner.json` 再写 `handoff.json`，任务进程拿到交接时 `runner.json` 已经写着自己，不再写一遍；两边同时替换这个文件时，ByteFuse 上 Bridge 那一读会失败，把刚接手的任务进程当成没起来。不是预先拉起的，Bridge 起进程后才知道 pid，仍是先写 `handoff.json`、起进程、再写 `runner.json`；任务进程读到时多半已写好，没写好（Bridge 起完进程就停了）才自己写。
- 任务进程从不自己建任务，续答经 `RunnerLink.enqueue` 请 Bridge 入队。`runner_argv()` 把路径改成绝对路径，`runner_env()` 清理 `PYTHONPATH`。任务进程里的 `enqueue_chat_job`、`reserve_submission`、`TaskControls.requeue` 一开头就拒绝（`Runtime.refuse_new_job`，`任务进程不新建任务`），什么记录都不写、什么也不发。
- 一轮的收尾只在 Bridge 跑（`app/turns/detached.py` 的 `after_job`：知识条目、记忆、代发草稿、话题转交管家、协作、回带里的话题卡归属和专项回执、到点回来看）：任务进程退出后 `finish_detached` 跑一次；任务就在 Bridge 进程里跑时（没有任务进程，如测试），`JobDispatch` 在这一轮之后跑。任务进程也经 `JobDispatch._process_reply_job` 跑这一轮（它的 `runtime.detached()` 为假），`after_job` 在那里什么都不做：这些写的是别的记录、发的是别处的消息，转交管家还要排管家的一轮，任务进程只改本任务的卡和记录。在任务进程里跑过一遍时，转交管家发出了顶层消息，管家那一轮按任务进程自己的编号（#1）记成 `queued` 后被拒，没人排，部署一直等它。交给任务进程时 Bridge 记一笔 `turn-ends/<任务键>.json`（`end_due`），收尾做完删掉（`end_done`）；任务进程在没有 Bridge 看着时退出的（部署、重启的空档），下次启动在认领和中断标记之后补做（`end_stranded`，从 `handoff.json` 取任务），还活着的等它退出，Harness 已下架的或任务进程结束超过 `ENDS_KEPT`（24 小时）的丢弃不做。
- 入队失败：记录已经写成 `queued` 而 `enqueue_reply_job` 抛错时（`publish_submission`、`requeue`），`TaskControls.not_queued` 把记录改成 `failed`（`没排上队，没有执行：<错误类型>`），卡换恢复卡（发不出卡就在话题里说一句），错误照旧抛给调用方；不留没人排的 `queued`（`restart_blockers` 会一直等它）。
- 停止不只靠这一轮的线程：`cancel_reply_job_from_card` 设好 `cancel_event` 后、写卡和记录之前先 `hard_stop_later`，`HARD_STOP_AFTER`（5 秒）后后端进程还在就给它的进程组发 SIGTERM。平时这一轮的线程一两秒内自己看到停止、先关掉后端，这一下什么也不做；盘卡住时那条线程可能在记录锁上等几分钟，后端照样停。停止之后、后端还没做完时后端抛什么都按停止结算（`worker._turn_from_exception`）。
- `SIGTERM` 是中断，不是停止（`app/turns/runner.py` 的 `interrupt`）：没做完的一轮不结算（`leave_interrupted`），记录留在 `running`，退出后由 Bridge 标 `interrupted`；已做完的结果照常投递。
- 同一个任务同时只有一个任务进程在跑（运行锁）：任务进程读到交接后、写任何东西之前对 `runner.lock` 加排他锁（`hold_run_lock`），一直持到退出，进程不管怎么结束，锁都由系统放掉。`RUN_LOCK_WAIT`（3 秒）内拿不到，说明这个任务已有一个任务进程在跑：它在 `runner.log` 记一行 `task runner job=#N pid=… ran nothing: another task runner holds its run directory` 就退出，不写 `runner.json`、`wake.json`、`done.json`、`exit.json`，不碰记录和卡。Bridge 看锁（`run_lock_held`）只试着加一下共享锁、马上放开，不在运行目录建锁文件（设了 `COVEY_LOCK_ROOT` 时在那个目录里建空的锁文件）；任务进程加锁时会重试，不会因为碰上 Bridge 这一看就放弃。锁文件建不出来或文件系统不支持加锁时，任务进程记一行 `runs without a run lock` 照旧跑，只靠 Bridge 的判断（和没有运行锁之前一样）。同一进程问自己持有的锁不再打开文件：NFS 上锁属于进程，关掉同一文件的另一个描述符会把锁一起放掉。旧 release 的任务进程不加这把锁，对它们只有 `runner.json`、`wake.json` 两个文件说了算。
- 没起来：`watch_until_exit` 看到任务进程没了，`relaunch_unstarted` 先再问一次它在不在，等 `RELAUNCH_DELAY`（2 秒）后在任务的锁里再问一遍，并重读记录：仍是 `queued`、目录里没有 `exit.json` 和 `done.json`、也没有这个任务的保存结果索引（`core/saved_results.py` 的 `run_began`）、收件箱是空的，才再起一次（每个任务一次，`runner_relaunched`），新进程的卡片 sequence 接着重读到的记录。结果分三种：还活着（`ALIVE`，日志 `task runner of job #N still alive: watched again`，回去接着看，不进 `finish_detached`）、再起了一个（`RELAUNCHED`）、都不是（`ENDED`，`finish_detached` 收尾）。不再起的（记录已不是 `queued`、已经再起过、收件箱里有东西）收尾前隔 `GONE_AGAIN`（0.5 秒）再看一次（`_gone`），`release_done` 等上传完的那条线程也一样：一次看的几回读都失败，不能把活着的任务进程的任务标成中断。`start_runner` 抛错时 `not_started` 把记录写成 `failed`（`runner_start_failed`）并出恢复卡。`start_runner` 清目录前先看里面有没有活着的任务进程（`runner_here`），有就什么都不动、抛 `RunnerAlive`：再起时当作还活着，第一次交接时当作认领到的接着看，不碰它的记录。目录里没有 `handoff.json` 的活进程不算：那是还在等自己那份交接的预先拉起的进程（它的 Bridge 写完 `runner.json` 没来得及写交接就停了），什么都不跑，30 秒后自己退出，也不接不写着它的交接。
- `done.json`：Bridge 见到它（`job_done`）先交还调度槽位，同话题的下一条照常进行；点击仍转给活着的任务进程；outbox 和自动重试等它退出。开着[本机实时通道](runtime-locks.md#本机实时通道)时，任务进程写完 `done.json`、`exit.json` 和 `requests/` 里的请求后各发一个信号叫醒 `watch_until_exit`，不等那 0.5 秒；`runs/` 里的文件和内容不变，信号丢了照旧轮询。
- 遗留进程：任务进程把 `COVEY_TASK_DIR` 设为运行目录，每条命令都继承。后端返回后 `app/turns/leftovers.py` 用 `core/task_processes.py` 找出带标记、已脱离任务进程的存活进程：搜索工具（`SEARCH_TOOLS`）先 SIGTERM 再 SIGKILL，其余只在执行过程里列出。内存看门狗也读这个标记，把告警发到任务所在的话题。
- `runner_alive` 要求 pid 的启动时间、boot ID 和记录一致且 cmdline 含运行目录。读 `runner.json` 失败（`OSError`，或 JSON 不完整）而目录还在时，隔 10、40 毫秒再读（`read_steady`，`READ_PAUSES`），目录不在不等；认领时读 `handoff.json`、任务进程读交接、`end_stranded` 也这样读。决定再起一个或收尾的地方（`watch_until_exit`、`relaunch_unstarted`、`start_runner`、`prestart_runner`），以及重启认领（`adopt_runners`）和 Bridge 正看着的任务的点击转发（`runner_for`）用 `runner_here`：`runner.json` 说不活时，再看 `wake.json` 写的进程，最后看运行锁有没有人持着。前两个都是读 NAS 上的文件，ByteFuse 上读一次可能失败；锁不靠读文件，所以几次读都失败时 Bridge 也不会把还在跑的任务进程当成没了，清它的目录再起一个（两个任务进程写同一张卡，卡片更新会被飞书以 300315 Duplicate ID 反复拒绝）。
- 到点回来看（默认开，`COVEY_REVISIT=0` 关，`app/panels/revisits.py`）：一轮结束后 Bridge 读它检查点的 `revisit`（几分钟后、看什么），写 `revisits/<话题>.json`；`revisits` 线程每 30 秒看一遍，到点且话题没有在跑、排队或等回答的任务（统一由 `core/waiting.py` 的 `waiting_on` 判定）时，先在锁内记 `fired` 和这一轮的消息 ID（`revisit-…`），再在锁外按轮次来源 `bridge_wake`（`core/turn_source.py`：`asserted_by="bridge"`、`level="agent"`）把它当话题里的一条消息入队；记了没入队的 120 秒后重排，Bridge 停着时结束的那一轮由线程补结算。检查点写 `"unchanged": true` 又约了下一次的那一轮，任务进程里 `TurnDelivery` 不发（`revisits.silent`，同专项叫醒的 `silent`，保存的回复算已投递，也不回带）。没有变化以外的结果、最后一次和第 168 次（`core/revisits.py` 的 `MAX_ROUND`；第 168 次的叫醒消息带 `LAST`，告诉它之后不再叫醒）照常投递。回看要等一轮结束才记下，所以一轮在检查点写了 `revisit` 却接着跑的是白占名额：任务进程里任务监视器（`core/longtask.py` 的 `watch`，`app/turns/worker.py` 交给它）每 30 秒读一次检查点，`revisit` 出现后这一轮又跑满 10 分钟（`LINGER`）就往这一轮递一次 Bridge 自己的话（`app/panels/revisits.py` 的 `Linger`，`deliver_steer` 的 `internal`，同管家的工具提醒），请它交代现状后结束这一轮，执行过程里记一行“机器人”；每轮最多一次、从不停任务；只在这一轮的回看会被记下（开关开着、`may_revisit`、交付归自己）且 Harness 能在跑的轮里收话（`steering`）时才看。
- 周期任务（默认开，`COVEY_SCHEDULES=0` 关，`core/schedules.py` 记录和规则，`app/panels/schedules.py` 线程）：`schedules/<id>.json` 一个周期任务一个，只有 Bridge 写（锁 `schedule`，锁内不发飞书）。`schedules` 线程每 30 秒看一遍：到了 `next_at` 的，按“现在往前最近的那个时间”跑一次，中间错过的只计数（`missed`），离那个时间超过 5 分钟记 `late`；上一次排出去的那一轮（`current.message` 的任务记录），或管家从它交出去的那一轮（来源的 `origin.message_id` 是那条提醒，按状态索引只读没结束的记录）没结束就跳过并记原因。每次都交给这个私聊的管家（`core/butler.py` 的 `butler_topic_id`，`Butler.app_for`、`keep_topic` 定 Harness 和会话），由它照管家规则判断自己答、`topic_start`、`topic_send` 还是 `project_send`；第一版记了 `target` 是话题的，只作为提示写进这一轮（话题还是普通话题时）。先在锁内记这一次和下一个 `next_at`，再在锁外发：私聊顶层一条机器人消息加上它下面管家的一轮（同话题转交管家）。轮次来源 `schedule`（`core/turn_source.py`：不是用户的话，不答题、不并进别的消息，结果照常投递）。发不出去、排不进去记 `failed`，不重发（规则 1）。网页的 `schedule_save`、`schedule_remove` 和管家的 `schedule_set` 都经 `app/panels/schedules.py` 的 `save`、`remove` 改记录；话题没有这两个工具，用户在话题里要的周期任务经[话题转交管家](#话题转交管家)由管家建。

### 重启认领

`UnifiedBridgeApp.main` 先拿状态目录的实例锁，迁移旧记录（`core/migrate.py`），在后台线程预读任务和问题记录（`warm_records`，下面第 1 步要读全部，和 `init_target` 的飞书调用同时读），再 `init_target` 核对应用身份；`lark_oapi` 和飞书 profile 凭据就绪时自动连上事件长连接（`start_intake`，见[事件长连接走 SDK](#事件长连接走-sdk默认关)）。然后：

1. `recover_question_delivery` 核对问题记录；`recover_worktree_launches` 把建 worktree 时被打断的启动卡换回表单。
2. `adopt_runners` 按 `handoff.json` 认领存活任务进程（`runner_here`：`runner.json` 写的那个进程没了，`wake.json` 或运行锁说还有一个在跑也认领），往 inbox 写 `bridge_restarted`；再排上 `queued/` 里的任务。
3. `recover_stale_jobs` 把其余未结束记录标 `interrupted`；`close_retired_jobs`；`release_started_launches` 排上已绑定话题里还在 `waiting_workspace` 的消息；`queue_stranded` 排上任务进程留下的补充；`end_stranded` 补做 `turn-ends/` 里任务进程在没有 Bridge 看着时退出的那几轮的收尾（`after_job`，日志 `turn end run at start job=#N`），只读这一个通常为空的目录。

这三步做完才起后台线程和事件消费者：认领、标中断和核对问题都要在处理第一个点击或消息之前。所以这几步的耗时，就是重启后点卡片没反应（lark-cli 收事件）或先收下、稍后才处理（SDK 收事件）的时间。为让它在几秒内，这几步遵守：

- 哪些任务进程还活着（`core/run_dir.py` 的 `live_keys`、`live_dirs`，启动时要问四次）只问 `/proc` 里有本用户进程的命令行提到的 run 目录（`argv_dirs`），不逐个读 `runs/` 下上千个 `runner.json`（NAS 上每次几秒）；读不了 `/proc`，或调用方给了自己的判断函数时，照旧逐个问。
- 问题核对一次建好任务的索引（`_lookup`），不为每个问题扫一遍全部任务；已答问题和后续任务已经一致时不再加锁重读、重写。
- checkpoint 问题的核对（每个 Harness 一次）先按索引里的状态只取待答问题和它们的任务，有可能收起一张时才取全部（`_older_duplicate`）。
- 启动卡、补充记录这类每条一个文件的目录用 `core/state.py` 的 `read_each` 并行读。

### 中断与恢复卡

- 卡由 `app/turns/recovery_cards.py` 画（kind 都是 `bridge_job_retry`），状态、按钮和点击后做什么由 `core/recovery.py` 的纯函数 `classify` 判定；按钮和点击之间有意保留的分歧写在该模块开头。
- 已授权或已保存的正文没送达 → 重新发送；暂停问题没送达 → 重新投递问题；其余失败或中断 → 检查并继续（按原模型快照新建任务）；未授权、已送达、需核对或已 `native_answer_once` → 无按钮。
- 话题还有运行或排队的任务时拒绝；每条记录只重试一次（`retried_by`）。任务没跑完时告诉用户：`app/clicks/task_controls.py` 的 `report_unfinished`。
- **死掉那一轮的子 Agent**：失败或被打断的 Claude 一轮（不在设备上）封了原生会话，下一轮（检查并继续、自动重试、用户的下一条消息）是新会话。`app/turns/subagent_recovery.py` 读那一轮的 `<会话>/subagents/agent-*.jsonl`（`backends/claude/subagent_report.py`），每个子 Agent 取描述、结局（完成、出错、没做完）和最后一段文字（至多 1500 字），最多 8 个写进恢复提示的一块“已交付，别重做”，没做完的优先，其余全文写在那一轮运行目录的 `subagents.md` 并写明路径；再死一轮时往后带。读不到、格式不认识就没有这一块，不拒绝重试。
- **原因和下一步**：没成功的一轮（失败、超时、重启打断、官方拒绝、任务进程没能启动；用户自己停的不算）由 `core/failure.py` 的纯函数 `failure_view(record)` 给出 `{title, detail, actions}`：`title` 一句人话，说原因和接下来会怎样或能做什么；`detail` 收内部用语（记录的状态行、错误码、子代理标识、任务进程启动时的异常、Harness 的原话、失败那次请求的报错号 `failure_error_id`）；没做完的一轮（`UNFINISHED`）跑过步骤时，`title` 写“前面做的 N 步保留着”（记录的 `tool_step_count`，和执行过程里的步数一致）；`actions` 是 continue（检查并继续）、retry（现在重试，同一个点击）、diagnose（看原因）、split（拆小再试）、switch_model（换配置）里这条记录能做的。记录靠 `failure_code`（这一轮 `ExecutionOutcome` 的错误码）和 `failure_detail`（谁在做什么时被拦）说原因，二者由 `app/turns/worker.py` 写（守护停的由 `app/turns/policy_guard.py` 写 `failure_detail`）；更早的记录按状态和状态行推断。
  - 任务卡：失败的一轮正文换成这句（`TurnDelivery.card_text`，加粗一行），原来的那段话收进正文下的“技术详情”（`failure_details`，元素 `failure_details`），再是按钮行（`auto_retry.failed_controls`）：限流的检查并继续叫“现在重试”，另加“看原因”“拆小再试”；换配置用已有的“换配置”。限流（`rate_limited`）和额度用完（`quota_exhausted`）在“换个模型”后面再加“换个 Harness”（`auto_retry.other_harness`：另启用了别的 Harness、记录有绑定；`cards/recovery.py` 的 `OTHER_HARNESS`），点击是同一个 `bridge_switch_open` 加 `other`，`app/launch/harness_switch.py` 的 `other_harness_key` 在换配置卡上预选另一个 Harness 里排在最前、`app/availability.py` 的 `usable` 认为现在能用的模型；没有就回一句 `NO_OTHER_HARNESS`，不出卡。从不自动换，用户点“确认更换”才换。官方拒绝的正文本来就写谁在做什么时被拦（[policy-stop.md](policy-stop.md)），正文不换，只加“拆小再试”（换旧模型重试排上时什么都不加）。恢复卡（中断的）正文第一行也是这句，按钮后加同样的“看原因”“拆小再试”。
  - 恢复卡（`cards/recovery.py` 的 `recovery_view`）：开头是任务卡的标题行（`cards/streaming.py` 的 `task_head`：T 号头像、这一轮的标题、“停住了”标签，docs/ui.md 5.2），下面粗体一行原因、灰字一行下一步（`failure.split_title` 按第一个“；”拆，原因超过 40 字再在“，”处拆），没有结论带；被自动重试接走的（`moved_to`）标题行写“↪ ”加怎么接走的，下面一行 `MOVED_LINE`，只留有记录的执行过程；凡是 `failure_view` 给得出原因的（中断、官方拒绝、结果没发出去、任务进程没能启动）都用它的话，`detail` 收进卡底的“技术详情”（折叠），正文不出现异常名和内部状态串；正文只写检查点里模型写过的停在哪一步、已做完的和下一步（`app/turns/recovery_cards.py` 的 `checkpoint_lines`，Bridge 垫的初始检查点 `SEED_PHASE`、`SEED_NEXT` 不写），“检查并继续”做什么收在按钮下面一行“怎么继续”里（`app/turns/auto_retry.py` 的 `button_note`，失败的任务卡同一行）。
  - 回带的“停住了”（私聊顶层，`app/butler/relay_stops.py`）：原因和下一步也是这句（不是记录的状态行），下面是任务卡的“检查并继续”（按记录叫“现在重试”“重新发送”）、“看原因”“拆小再试”和“换个模型”（记录有绑定才有，`cards/recovery.py` 的 `switch_route`）。按钮就是任务卡的 kind，值里多一个 `relay`，走同一个处理和同样的过期检查；点完回带卡原地重画（`Messenger.patch_card`），按钮换成一行灰字“↪ 已接着做 · 任务 #12”或没做的原因，不在话题串里回话。“换个模型”是换配置卡的 `bridge_switch_open`，另带 `prefer_other`：换配置卡开在私聊顶层（见[话题中途换配置](#话题中途换配置)），预选另一个 Harness 里现在能用的模型（`other_harness_key`），没有就预选话题自己的，照样出卡；在那张卡上确认换了绑定后，回带卡原地重画成一行“↪ 已换配置：<新模型>；回复这张卡说一句，就按新配置接着做”（`relay_stops.switched`，回带记录 `clicked` 记 `switch_model`）。
  - “看原因”（`bridge_job_diagnose`）和“拆小再试”（`bridge_job_split`）都是 `bot_only`，由 `Submission.follow_up` 在本话题排一轮：话题里显示“看原因：任务 #N 为什么没成功”“拆小再试：任务 #N”，模型读到的是 `core/failure.py` 的 `follow_up`：看原因是只读排查（不改文件、不重跑、不动任务和服务，最后说清哪一步、为什么、建议怎么做），拆小再试先核对已做的，再一小块一小块做，被拦的那块先跳过。话题还有任务在跑或排队时不排，告诉用户；这条记录不提供这一步时也不排；话题里已经有过同一步的那一轮（同一句“看原因：任务 #N…”）时也不排（`FOLLOWED_AGAIN`）。排上后，被点的卡（任务卡或恢复卡）那一行按钮（`result_actions`）原地换成一行灰字“↪ 已开一轮只读排查 · 任务 #13 · 14:05”（`Submission.show_follow_up`，`cards/recovery.py` 的 `follow_up_line`）；写不上只记日志。
  - 网页：每轮的 `failure` 字段同一个 `failure_view`，另带每个按钮的叫法、网页怎么做和排好的自动重试（`app/web/web_turns.py` 的 `failure_of`）；网页的按钮走 `recover` 操作（`app/web/web_ops.py`），和任务卡的点击是同一个调用（[web.md](web.md#网页发回的操作)）。
- **普通话题自动备用**（默认关，网页设置「模型」的「受限自动备用」区开启；规则在 `main-thread.json` 的 `worker_failover`，`core/butler_settings.py` 的 `WorkerFailover`：开关 `enabled`、安全拒答时自动交接 `on_refusal`、最多 2 条规则 `rules`，每条 `{from: {harness, model}, to: {harness, model, effort}}`，`from.model` 空是这个 Harness 的所有模型）。判定在 `core/worker_failover.py`，Bridge 一侧在 `app/turns/worker_failover.py`。管家和专项负责人不走它（它们有「管家与负责人备用」，`app/turns/scheduler_failover.py`），咨询通道、代答话题、设备上的话题、冻结的话题和协作的咨询轮也不走；这条判定（`core/worker_failover.py` 的 `unfit`）对自动切、卡上的按钮、网页的 `failure.backup` 和点击都一样（`offered`），不够格的话题不出按钮。
  - **自动切**：任务进程退出后 Bridge 的 `after_job`（`app/turns/detached.py`）调 `worker_failover.after_turn`。只认三种错因：额度用完（`quota_exhausted`）和持续限流（`rate_limited`）按管家与负责人备用的同一套判定（`core/scheduler_failover.py` 的 `should_failover`：错误确实是当前线路自己的子池、已经自动重试过一次或重置点在两分钟以后、或同一子池十分钟内两次），上游故障（`server_fault`，含 404、5xx、连接断）要连续两次（这一轮本身就是故障后的自动重试，`auto_fault`，或同一子池的故障计数到 2，`note_hit`）。命中后原线路进入冷却（`<state>/worker-failover.json`，有重置点到重置点，没有按 `REST_SECONDS`），冷却中的线路暂时不会被切过去。
  - **护栏**：同一轮（`retry_of` 串起来的那几次）只切一次，切过的那一轮里再失败不再切（`switched_in_round`，记录写 `worker_failover_state` 为 `skipped`），所以不会来回切。换引擎（Harness 不同）而话题的写仓（`topic.json` 的 `repos` 里 `mode` 为 `write` 的、话题目录本身是 git 仓的）有没提交的改动时不自动切：记录写 `held`，失败卡按钮下那行折叠说明改成先 `git status` 核对。同引擎切换照切，交接里带上核对要求。
  - **安全拒答自动交接**只认任务进程在流里看到的停止（`policy_retry.at_stop` 那一路）和后端报的拒答错误（`policy_refusal`）；由安全守护停下的旧版本任务进程（`app/turns/policy_guard.py`）不经 `after_job`，只在它画的恢复卡上给按钮。
  - **一跳按钮**：备用池开着、规则对得上时，限流、额度、上游故障和安全拒答（`policy_stop` 或错误码 `policy_refusal`）的失败卡和恢复卡把“用备用模型接着做”（`bridge_job_backup`，`bot_only`，`cards/recovery.py` 的 `BACKUP_KIND`）放在按钮行最前面，是这张卡唯一的主按钮；换旧模型重试排着时不出。点一下由 `WorkerFailover.backup_action` 走和自动切同一条 `go_on`，不受“同一轮一次”限制，有没提交的改动也照切，核对要求写进交接。卡片过期（话题之后换过配置）由 `card_routing.job_route` 统一拒绝（`JOB_STARTING`）。
  - **切的过程**（`go_on`）：持话题锁，话题没有在跑或排队的任务、没有更新的一轮、这一轮没被别的重试接走、没有排着的换旧模型重试；先换绑定，换不了就什么都不动（排着的自动重试照旧）；换上了再在记录里记下这一轮已切、取消原线路上排着的自动重试（原因 `worker_failover`）。`app/binding.py` 的 `switch_topic` 从表单的 `failover` 换绑定（同一个 Harness 保留话题的工作模式），写 `topic.json` 的 `worker_failover`（`from`、`to`、`reason`、`auto`、`job_id`、`at`）和这次换绑记录的 `failover`（`reason`、`auto`、`check`）；再由备用模型那个 Harness 的 `TaskControls.requeue` 按检查并继续重排这一轮（`model_override`，`retry_of` 指向失败那一轮；自动重试的计数在备用线路上从零算，不带旧 Harness 的工作模式和换旧模型重试的标记），旧卡原地换成“↪ 已切到备用模型接着做”。换上了却没排上时，话题里说一句“已换到备用模型，发一句就接着做”。`after_turn` 自己兜住异常、记日志，不挡 `after_job` 后面的步骤。新模型第一轮照常拿到交接摘要（[话题中途换配置](#话题中途换配置)），另加一行换模型的原因，写仓不干净时加一行核对要求（`app/launch/switch_handoff.py` 的 `failover_lines`，`core/worker_failover.py` 的 `check_line`）：这些没提交的内容来源待核实，不说成上一个模型留的，切换时按已暂存、未暂存、未跟踪的新文件分别记数并记下当时的 HEAD，新模型对照本轮任务只续做能确认属于本任务的部分；`git status` 读不到的写仓单列一行“状态未读到”，不算进别的改动里。别的换配置会清掉 `worker_failover`。
  - **切回**：`worker_failover.restore` 按 `topic.json` 记的 `from` 换回原绑定和工作模式（同样不在话题忙时换），下一条消息起生效；原线路还在冷却时回执里说预计几点恢复。网页从设置操作发（见 [web.md](web.md)），飞书里用任务卡上的换配置。

### 重启与维护

- 没有热重载，新代码靠重启；`SIGTERM`/`SIGINT` 只停 Bridge，停前等卡片分道里已开始的点击（`CardLanes.drain`，最多 6 秒）。事件长连接走 SDK 时，收下没处理的消息和点击留在 `event-spool/`，下次启动先补处理（[收下就落盘](#事件长连接走-sdk默认关)）。
- `restart_blockers`（`core/run_dir.py`）列出此刻重启会打断的任务：未结束、无存活任务进程、又不是已存盘的 `queued` 或 `cancel_requested`。
- 维护（清什么见[备份、归档与维护](operations.md#备份归档与维护)）：计划与执行在 `core/maintenance.py`；新的一类落盘数据在 `core/maintenance_rules.py` 的 `RULES` 加一条，再排进 `CLEANUP` 和 `DRY_RUN`；备份在 `core/backup.py`。备份不持锁、每天一次；其余清理等没有任务，归档每步在 `LOCK` 内。
- `SharedFileLock` 拿到锁后核对锁文件仍是同一个 inode，被删过就重开。陈旧的等待记录由 `app/stale.py` 按转换表转 `cancelled`。

## 状态与并发

同时跑几个任务：`core/scheduler.py` 的 `WorkspaceScheduler`，每个话题一次一个、话题之间先来先跑，最多 `COVEY_MAX_WORKERS`（默认 32）个；其中 `RESERVED`（2）个只给管家和专项负责人那一轮（`keeps_slot`），普通话题占满其余的也挤不住私聊和专项。排队提示的“并发已满（最多 N 个任务）”和调度器读同一份（`room_for`）。

### 主要记录与锁

完整目录见[数据目录](operations.md#数据目录)。

| 路径 | 内容 | 写入方 | 锁 |
| --- | --- | --- | --- |
| `jobs/` | 任务记录 | Bridge、任务进程 | `record`，跨进程 |
| `questions/`、`held-notes/`、`interaction-deliveries/` | 问题、暂存消息、补充投递 | 两者 | `question`，跨进程 |
| `topics/<topic_id>/topic.json` | 绑定：工作区、`harness_id`、`binding_revision`、模型快照 | Bridge | 改写持 `LOCK`，进程内（建话题、给旧话题编号、钉 Harness 另持 `_LOCK`）；读不持锁 |
| `topics/aliases/` | 消息、卡片和话题串到话题的对应 | Bridge | 每个别名文件一把进程内锁；读不持锁 |
| `topics/<topic_id>/*_session_id` | 原生会话指针，比较 revision 更新 | 两者 | 同名 `.lock` 的 flock |
| `verified-results/` | 已验证回复的候选与授权 | 两者 | 每个任务一把：`.locks/` 里挨着它索引的锁文件，跨进程；一个任务卡在锁里只挡它自己 |
| `native-session-guards/` | 会话保护 | 两者 | 目录下 `.lock` 的 flock |
| `inbound-messages/` | 每个收到的消息 ID 一个空标记，飞书重投时跳过 | Bridge | 无：`O_EXCL` 新建 |
| `event-spool/` | 事件长连接走 SDK 时，收下还没处理完的消息、卡片点击和菜单点击，每个一个文件，处理完删 | Bridge 的 `event-spool` 线程 | 无：只有这一个线程写，整文件替换 |
| `stranger-replies/` | 别人私聊时回过的那句：每人每天一个空标记 | Bridge | 无：`O_EXCL` 新建 |
| `revisits/` | 到点回来看（`COVEY_REVISIT`）：每个话题一个，等到点（`pending`）或那一轮已排出（`fired`） | Bridge | `revisit`，进程内 |
| `schedules/` | 周期任务（`COVEY_SCHEDULES`）：每个周期任务一个，规则、要做的事、下一次、最近 20 次 | Bridge | `schedule`，进程内 |
| `limit-notices/` | 几个话题同一原因停下的合并提示（`COVEY_LIMIT_NOTICE`）：每组（私聊、Harness、原因）一个，`sending` → `sent` 或 `uncertain`，不再发第二次 | Bridge（outbox 循环） | `record`（锁内不调飞书） |
| `answer-cards/` | 单独发出的答案卡：要发的卡（`outgoing`）、发出的卡和产物状态 | 两者 | `answer-cards`，跨进程；锁内只读写这个文件 |
| `fold-cards/` | 带“这一轮中途的汇报”折叠的回带卡，按消息一个，点正文收起时改写（`app/clicks/fold_close.py`）；同一张卡也记在 `answer-cards/` 时以那份为准、两份一起改 | Bridge | 无：点击在这张卡所在的卡片队列里依次跑 |
| 表单目录（`launch-forms/` 等）、`cards/.locks/` | 卡的 card_id、sequence、表单状态；卡片锁文件 | 发卡的进程 | 卡片锁 |
| `groups/` | 群记录 | Bridge | `group`，进程内 |

- **索引**：`core/store.py` 的 `JsonDirectoryStore` 给 `jobs/`、`questions/`、`held-notes/` 建内存索引，读目录的 `.journal` 追变化，定期列目录兜底。写记录的线程不等 `.journal` 落盘：进程里有记下的名字时起一条 `store-journal` 线程（追完就退，起不了线程时由写的人自己追加），按目录合成一次追加，文件在时打开不带 `O_CREAT`（`O_CREAT` 要拿目录锁，本机有进程在列这个目录时就得等它列完，1.4 万条任务记录在网络盘上要 7–28 秒）；追加失败或同一目录积压超过 `PENDING_MAX` 条时，下一次追加先写 `RELIST`；同一进程里别的 store 追赶时把还没落盘的名字一起重读；任务进程写 `done.json` 和 `exit.json` 前、每个进程退出时，最多等 `FLUSH_SECONDS`（5 秒）把它写完（`flush_notes`）。兜底的整目录列举只由保存 `.index` 的进程（Bridge）每 `LIST_SECONDS` 做一次；别的进程（任务进程）到点时改读 Bridge 新存的 `.index`，只按名字重读 inode 和自己不一样的、多出来的和不见了的记录（`_swept`），没有更新的 `.index` 时才自己列；查询字段（`INDEXED`）常驻，整条记录被选中才读；`.index` 让新进程快速起步；`CARRIED`（`updated_at`）随 `.index` 一起存、不建索引项，查询的 `narrow` 在读记录之前先用它筛（管家快照、手上的事等的 `board_read.read` 靠它只读三天内的记录），旧 release 写的 `.index` 没有这一项时，记录自己决定，结果不变。手工改记录后调 `invalidate_directory`。一条消息、一次点击在 `one_scan()` 内处理。读盘（`.journal`、列目录、读记录、`.index`）都不持内存锁 `lock`，NFS 打开 `.journal` 卡过几分钟，所有读写记录的线程曾跟着等：同一时刻只有一个线程追（`refreshing`），别的线程等它至多到它开始后 `PATIENCE`（1 秒）；更久的当作卡住，照上一次追到的回答，本进程刚写的记录按名字重读；别的进程可能正在写的记录（`LIVE`：`jobs/` 里没结束的任务，它的任务进程会把排队改成在做、再改成结束）另起一个线程按名字重读，至多每 `LIVE_EVERY`（1 秒）一次、同时只有一个，查询不等它（不然追赶卡几分钟时，在跑的任务一直读成排队，网页的左边栏“在做”和看板都漏掉它）。别的进程新建的记录仍要等追赶回来。写记录和 `invalidate_directory` 从不等读盘。还没追完过一次（新进程起步）、要读只知道字段的记录、或有说不出名字的写入时照旧等它，`bounded` 内等超时抛 `Busy`。几个线程差不多同时读同一个文件、读到的不一样时，以后开始的那次为准，分不出先后就再读一次。索引随字段变了的那几条记录增量挪动（`_reindex`，不再每次追赶在锁里把一万多条重建一遍），和整份重建（`_built`）的结果始终一样；按字段筛选从命中的最小那个集合起算，有一个是空的就直接返回空。内存里的记录只整条替换、从不原地改，所以只读的读者可以不拷贝：`query(readonly=True)` 直接交出缓存里的那条（看板的 `board_read.read`、`running_jobs`、`topic_jobs` 和自动重试的比对都这样读），拿到的人和它再交给的人都不能改它、也不能改它里面嵌套的列表和字典；测试里 `tests/support/readonly_records.py` 把这类记录换成一改就报错的视图，改了的那个测试当场失败。`stamp(**筛选)` 给出选中那些记录的条数和最近一次变动的序号，不读不拷：每秒重画一遍的读者（专项卡）靠它判断要不要重算。
- **本机实时通道**（配了 `COVEY_LOCK_ROOT` 自动启用，[runtime-locks.md](runtime-locks.md#本机实时通道)）：Bridge 起步先在锁根里建 socket（`app/turns/live.py` 的 `Hub`），再读记录，读完后 `jobs/`、`questions/`、`held-notes/` 三个 store 进 `follow` 模式：查询不再碰盘，读盘追赶在每个目录一条的 `store-follow-*` 线程里每秒一次，卡住只拖慢它自己（卡过 `PATIENCE` 时查询照旧起 `_keep_live`）。记录写盘之后（`core/state.py` 的 `atomic_write_bytes`），任务进程把整条记录经 socket 发来，Bridge 自己的写直接放进内存，都走 `JsonDirectoryStore.apply`：按记录的 `revision` 比先后（相等或没有时按写时取的本机单调时钟），旧的不收；收进来的记录在盘上读到一样新的版本之前（没有 revision 的至多 `PIN_SECONDS` 45 秒），盘上读到的旧版本、列目录还没看到的文件都不替换它。执行过程的行（带字节偏移）和检查点进 `core/live_book.py` 的副本，网页、状态卡、专项进度一行、管家工具读没结束的那一轮时先问它（`core/checkpoint.py` 的 `current`）；行接不上时 `live-trace-load` 线程从文件补那一段，补完之前照旧读盘。任务进程的 `done`、`exit` 和请求叫醒 `watch_until_exit`，不等 0.5 秒。网页同步四个线程（快看、触碰、重读、全量）和手上的事取数在 `core/file_cache.py` 的 `reading()` 里跑：`read_json`、文件的 stat、文件夹的列举从内存给（`page_url` 在任何线程都是），`file-cache` 线程在背后 stat、变了才读，Bridge 自己的写当场进去；这几个线程以外和通道关着时照旧读盘。盘始终是准源：写照旧在锁里读盘合并，消息丢了、旧 release 不发或不收，都回到上面的读盘追赶。
- **插件文件**（`core/plugin_cache.py`）：ACP agent 列表（`core/acp_agents.py` 的 `plugin_agents`、`agent_dirs`）、代答发送器（`core/app_manifest.py` 的 `find_proxy_plugin`，斜杠命令和应用配置检查问的 `proxy_sender` 也走它）和每轮的插件条目（`core/plugin_inject.py` 的 `enabled_entries`）在模型菜单的每一行、网页每次同步的每个话题和每个产物上都要问一次，原来每问一次都要打开 `registry.json`、各插件的 `covey-plugin.json` 和配置；网盘上一次打开能挂几十秒，而 stat 很快。现在这几样建好一次就留在内存里，同时记下读之前各文件的 inode、mtime 和大小，每次用只 stat 这几个文件：哪个变了（命令行、任务进程、手改、本进程自己写）就重建；本进程写插件文件（`core/plugin_store.py` 的写、`core/plugin_secrets.py` 存配置、插件中心改自动更新）后下一次用也重建；读失败的不留，下次用再读。只看读过的文件：入口程序、venv 和插件目录的符号链接在建的时候检查，任务进程每一轮自己重建。`registry.json`、配置和连接表 `credentials/connections.json`（`read_registry`、`read_config`、`read_connections`、`get_connection`；连接表的写也算本进程写插件文件）同样按 stat 重读，给出的是副本。每次用的 stat 在几个 stat 线程上做（空闲半秒自己退出），用的人最多等 1 秒：网盘卡住时 stat 也能挂几秒，这时先用留着的值（一次卡顿记一行日志），那个 stat 回来后文件变了的下一次用再重建；同一个文件同时只 stat 一次，卡住期间后来的不再等。同一个文件 1 秒内 stat 过（`STAT_REUSE_SECONDS`，用的时候或建的时候），下一次用直接拿那次的结果，不再派给 stat 线程；本进程写过插件文件之后不拿写之前的结果，所以本进程的写照旧下一次用就看到，别的进程改的最多晚 1 秒（网盘的属性缓存本来就让别的机器改的最多晚 30 秒）。一张模型菜单要把同一批二十来个文件问上几百次，原来每次都派给 stat 线程再等回来，Bridge 忙时每次往返都要重新排队拿 GIL。读失败留下的值不这样用，照旧等 stat 再重建。键里带插件目录，两个数据根（测试的临时目录）互不相干。插件中心每次插件操作找工作台入口、存配置和密钥、开始登录时要的已装版本清单（`app/web/web_plugins.py` 的 `_installed_manifest`，即 `plugin_catalog.cached_manifest`）也走这里，不再每次在操作线程上查目录、stat 清单（版本目录里的清单只在安装时写一次）。
- **用户身份文件**（`app/access.py` 的 `Access.saved`）：`owner-chat.json`、`owner-chats.json`、`owner-identity.json` 读过一次就留着，按 stat 重读；网页的每个操作（`Ops.run`）和每条消息都先问它们。读过之后的 stat 借上面插件文件那几个 stat 线程做，最多等 1 秒：卡住就先用上次读到的（一次卡顿记一行日志），那个 stat 回来后文件变了（比如命令行从 `owner-identity.json` 去掉一个账号）下一次就重读。第一次问和上一次读失败之后不这样，照旧在当前线程上 stat 和读、等多久算多久，不拿别的值顶；读失败（网盘出错、不是 JSON）这一次按空的答、不留下，下次再读，日志只记一次。
- **插件日志**（`core/plugin_logs.py`）：每个插件内存里留最近 2000 行，同时追加到 `plugins/logs/<id>.log`（`0600`，满 2 MiB 轮转一份）。追加的是插件的读线程（每次 RPC 返回后记一行“→ 方法 用时 ok”），原来在日志环的锁里同步写网盘，而插件每次回包脱敏都要拿这把锁，网盘卡一次，同一插件的所有操作都跟着排队。现在追加只进内存和队列，文件由进程里一个写盘线程写：队列全进程最多 4096 行，满了的行只留在内存里并计数，写盘线程追上后在文件里补一行“写盘跟不上，这里少记了 N 行”，进程日志也记一行；日志目录每个插件只建一次（目录没了再建）；写失败记一次日志，写成功之前不再记。停插件（`stop_all`）在剩下的停止时限内等日志写完，进程退出时（atexit）最多再等 5 秒。
- **资源锁**：`core/locks.py` 的 `resource_lock(namespace, key)`。`record`、`question`、`answer-cards`、`card` 跨进程（进程内锁加 flock），其他命名空间只在进程内。
- **持记录锁不发网络请求**（规则 1）：锁内写意图（`submitting`）并存内容，锁外发送，返回后再转状态，不确定转 `uncertain`、从不自动重发。例外：实时问题的回答在后端的 `control_lock` 内核对并发送。问题表单在每个问题一把的 `question_card_lock` 内发送。
- **`LOCK` 和话题锁**（规则 2）：`LOCK` 只保护工作区配置、`topic.json` 改写和要看所有话题的检查，从不跨飞书调用持有。同话题的提交、启动、重试、换配置由 `topic_lock(ctx)` 排队：先话题锁、再短暂拿 `LOCK`，反过来直接报错。
- **读不持 `LOCK`、`_LOCK`**：`topic.json`、别名和工作区列表（`workspace-config.json`）都整文件替换，不加锁读到的也是完整的某一版。NFS 上一次打开可能挂住几分钟（D 状态），持锁读时所有点击和私聊消息的路由都跟着等。所以点击和消息的路由（`context_for_topic` 先不加锁查找，要建话题、写新别名、钉 Harness 时才拿 `_LOCK` 再查一遍）、`configured_context`、`load_config`、管家的 `write_topic`（没有要改的就不拿锁）都不持锁读；别名的写入各用自己文件的锁。话题编号读到一次就记在进程里（编号给了就不变），专项卡每秒取每个成员的编号也不再读盘；已有话题的路由不读工作区列表，只有新话题读。提交登记仍在 `LOCK` 内读 `topic.json`（维护和换配置要同时看到登记），但 `harness_locked` 已在时不再每条重写。
- **卡片锁**：只串行同一张卡，跨进程；卡锁内只套同一张卡的记录锁，从不在记录锁或 `LOCK` 内申请卡锁，所以没有等待环。

### 卡片 sequence

CardKit 只接受比同一张卡已有写入（含结果不确定的）都大的 sequence。`core/card_sequence.py` 是唯一选 sequence 的地方，卡锁内 `reserve` 取下一个。

- 下一个 = 最后一个 + 1，先存盘再发；失败或不确定也不回退、不复用。uuid 含 sequence，重试不复用 uuid。
- 别的进程也可能写过的卡（按记录重绘的任务卡、浏览卡、问题卡）起点取存盘值和当前秒数的最大值；只有 Bridge 写的启动卡和工作区管理卡以 `shared=False` 打开。
- 实时任务卡（`app/clicks/task_card.py`）在任务记录的 `card_sequence` 里预存一段上限（`LEASE`）；迟到的写被拒 300317 时按记录 `adopt` 再重写一次，其他失败不重写。

## 最容易改坏的规则

`AGENTS.md` 列规则原文；这里写每条防什么、落在哪。

| # | 规则 | 防什么 | 代码与章节 |
| --- | --- | --- | --- |
| 1 | 持记录锁不发网络请求，不确定不重发 | 飞书卡住时挡住同一记录的所有读写；重复消息 | [主要记录与锁](#主要记录与锁) |
| 2 | `LOCK` 不跨飞书调用；持 `LOCK` 不申请 `topic_lock`；读不持 `LOCK`、`_LOCK` | 一个话题拖垮全部；一次挂住的读挡住所有路由；锁顺序反转死锁 | `core/locks.py`、[主要记录与锁](#主要记录与锁) |
| 3 | sequence 从 `reserve` 取；发送经 `Messenger`；任务卡只由 `Cards` 写 | CardKit 拒收、旧写盖新写 | [卡片 sequence](#卡片-sequence) |
| 4 | 状态只按转换表前进，终态不回退 | 晚到的心跳把完成的任务改回运行 | [状态](#状态) |
| 5 | 只发经 `verified_reply` 保存并授权的回复 | 过程文字被当成答案；重投时再跑模型 | [结果授权与投递](#结果授权与投递) |
| 6 | `RunHandle` 的写不自动重放 | 补充或回答送达两次 | [一次运行](#一次运行) |
| 7 | 后端不导入 `app/`、`feishu/`、`cards/` 和别的后端 | 后端绑死飞书；扩展的隔离解释器里导入失败 | [硬约束](#硬约束) |
| 8 | 新按钮 kind 先进 `ACTIONS`，建任务的设 `bot_only` | 点击没人认领；任务进程里建不了任务 | [卡片点击的数据流](#卡片点击的数据流) |
| 9 | 表单变化整卡替换；卡片 JSON 变了要客户端验收 | 单个组件 PUT 后表单失效；看不出的渲染问题 | [cards.md](cards.md) |
| 10 | 兼容旧配置、旧 `runs/`、旧记录、旧卡 | 部署时在跑的任务进程是旧 release；回滚 | [跨版本检查](testing.md#任务进程协议与跨版本检查) |
| 11 | 谁被服务只经 `app/access.py` | 各处各自比较 open_id，规则漂移 | [谁被服务](#谁被服务) |

## Harness 接口

### 一次运行

- 契约在 `core/harness.py`：`backend.run(RunRequest) -> RunResult`；`session_id` 为空即新会话；`BridgeContext` 由 `core/jobs.py` 的 `context_for_job` 按任务快照生成。回调只从请求读：`request.observers`、`request.publish`、`request.emit`、`request.check_cancelled()`。
- `RunCallbacks.session(sid)` 一拿到原生会话 ID 就报告，共享层立即建会话保护；`verified_reply(None)` 作废候选并推进代际。
- `RunHandle` 的写绝不自动重放：`steer` 抛 `SteerRefused`/`SteerNotReady` 是没发出，其他异常是可能已送达。暂停型后端用 `wait_for_answer` 中断回合。共享层还读 `supports_steer`、`awaiting_answer`、`control_lock`、`verify_question_request(proof)`。
- `capabilities(ctx)` 的 `HarnessCapabilities` 是模式字段：原生提问 `question_mode`（`none`、`live` 等回答时回合开着、`paused` 中断后带回答续接）和 `question_tool`、`question_refusal`（`continue`，或 `ends_run`：拒一题就结束这一轮）；补充 `steer`（`none`、`queued` 停下当前进程再接着做、`live` 送进正在跑的回合）和 `steer_reads`；系统级规则 `system_rules`（空、`start`、`turn`、`compaction`，见[续接轮的规则](#续接轮的规则)）；自动重试 `retry`（`rate_limited`、`server_fault`、`incomplete` 的集合）；协作 `consult`（本身就是硬只读）；`read_only`（只管 `READ`、`LEAD`）、`bridge_tools`、`native_fork`、`rewind`、`session_files`、`compaction`、`ask_once`、`external_cwd`、`model_requests`；管家的工具预算 `tool_budget`（空、`hook` 自己的钩子提醒和拒绝、`count` 自己拒绝由 Bridge 数着提醒）；`images`（随提示词附原图的上限，`()` 是不附）；`provides` 显式登记后端的可选方法（`core/gates.py` 的 `PROVIDABLE`：`handoff_summary`、`session_digest`、`subagent_report`、`fork_at`、运行句柄的 `stop_command`、`policy_signals`、`quota_refine`、`compact_session`、`one_shot`、`account_pool`、`ask_ready`），共享层不再按方法在不在、也不按 Harness 名字猜。合并前的旧名（`questions`、`steering`、`collab`、`rate_limit_retry` 等，`core/harness.py` 的 `OLD_CAPABILITIES`）留一个版本作只读属性，构造时也照收（[弃用预告](compat.md#弃用预告)）。
- **门控表**（`core/gates.py`，只用标准库）：一张“功能 → 要的能力位和可选方法”的表 `FEATURES`（补充、提问、回退、压缩、分叉、被问、当管家、当负责人、只读的一轮、换配置带摘要、子 Agent 恢复、后台一问一答、图片、停命令、安全拒绝、额度说明、三种自动重试），设备上关掉的 `DEVICE_OFF`、`DEVICE_OFF_PROVIDES` 也在这里。任务卡按钮、网页设置的「能做什么」、开跑前的拒绝、点击和换配置、场景矩阵都调同一个 `allows(caps, 功能, ctx)` 或 `actions(caps, ctx)`；读到只有旧名的能力位对象（扩展或旧版本记的）时按旧名读（`OLD_SHAPE`）。只有 Harness 名字的读者（任务记录的 `backend`）用 `app/harnesses.py` 的 `declared(方法)` 问各后端类的声明。`app/` 不直接导入后端（`tests/test_gates.py` 的 `AppImportsTest`），账号池经 `app/account_pools.py` 问声明了 `account_pool` 的后端。
- **一轮能做什么**（`core/harness.py` 的 `TOOL_LIMIT`，`app/turns/tool_limits.py` 的 `limit` 决定，`Runs._prompt` 在这一轮任何东西跑之前写进上下文的 `options`）：`read` 是只读群里群成员的一轮（Claude Code `--tools Read,Grep,Glob` 加空的 `--strict-mcp-config`；Codex 只读沙箱，`turn/start` 另带 `sandboxPolicy`，app-server 关 apps、plugins、memories、hooks，续接原线程时在不含执行规则、钩子、插件和记忆的私有 `CODEX_HOME` 里跑（[harnesses.md 执行权限](harnesses.md#执行权限)）；`read_only` 为 False 的 Harness 这一轮不启动，错误码 `read_only_refused`）；`proxy` 是代答话题的一轮（Claude Code `--tools Read,Grep,Glob,Bash,Edit,Write`、不挂 MCP，PreToolUse 钩子 `bin/covey_tool_guard.py` 只放行只读的 lark-cli 命令和写联系人笔记目录，不读不写自带记忆；Codex 沙箱照旧（沙箱里 lark-cli 读不了聊天），app-server 关 memories、线程标成不进记忆，见[代答](proxy.md)）；`lead` 是专项负责人的一轮，不由 `limit` 定，`app/project/project_lead.py` 的 `held` 在负责人的轮里设（已经是 `consult`、`proxy`、`read` 的照旧）：读、搜和 Bridge 工具，不改东西（Claude Code `--tools Read,Grep,Glob`，Bridge 工具照常；Codex 只读沙箱，Bridge 的 MCP 服务设 `default_tools_approval_mode = "approve"`，app-server 和 `read` 一样关 apps、plugins、memories、hooks，续接时同样用私有 `CODEX_HOME`；Antigravity 这一次运行的 `--settings` 拒绝规则，写文件、执行命令、读网址都拒；DeepSeek Harness 的 `read-only` 权限预设加 `--approval-policy never`，Bridge 工具经补丁里 `insert` 的 `dsh-mcp-client`；`bridge_tools` 为 False 的 Harness 这一轮不启动，见[专项 · 负责人只读](projects.md#负责人只读)）。都没有时一轮和以前一样。
- 提示词（`app/prompts.py`，`app/turns/runs.py` 组装）：桥接规则同一话题每轮相同，四个核心 Harness 都放在系统级（`request.instructions`，见[续接轮的规则](#续接轮的规则)），消息里只有每轮变的；没有系统级规则的老会话和 `COVEY_SYSTEM_RULES=0` 时照旧放在用户消息里，续接轮附 `RESUME_REMINDERS` 等提醒。用户的原则由 `principles_block` 加入。检查点约定（`Runs.checkpoint_rules`）：新会话整份；老会话的续接轮带步骤和交付两段，`show_images` 只在用户说到图时放消息里（[检查点步骤与改动](cards.md#检查点步骤与改动)）。
- 后端继承 `BackendRuntime`。启动检查（`on_startup`）只由 worker 经 `Harness.ensure_started` 跑，失败后 `STARTUP_RETRY_SECONDS` 内的消息直接拒绝。模型目录由 Bridge 后台刷新到 `launch-models/<名字>.json`，点卡片时不探测后端。

### 后端名单

- `core/roster.py` 的 `HARNESSES` 是唯一的后端表（核心表 `CORE_HARNESSES` 加上启用的[扩展](#扩展)的项），每行：`module`、`store`（会话存储类）、`question_mode`（`live` 等回答时回合保持打开：Claude；`paused` 中断回合、带回答续接：Codex；后端的能力位说的和它一样，`tests/test_gates.py` 核对；旧字段 `live_questions`、`paused_questions` 照收一个版本）、`butler_rank`（设置没点名 Harness 时管家和负责人按 `BUTLER_ORDER` 的先后找第一个能跑的：Claude Code、Codex、Antigravity，再按名单其余的）、`devices`（这一轮能在[设备](#设备多设备默认关)上跑：Claude、Codex、Antigravity）。派生的 `NAMES`（第一个是默认路由）、`LIVE_QUESTIONS`、`PAUSED_QUESTIONS` 供路由和问答证明使用，`DEVICE_HARNESSES` 是 `devices.json` 的 `harnesses` 能写的。
- 模型从哪里来是供应商，不是 Harness：`core/providers.py` 的 `PROVIDERS` 记供应商属于哪个 Harness、模型 ID 前缀和登录在哪，`provider_of` 按前缀认出供应商。
- **ACP**（`acp`，默认关）：一个 Harness 接任何说 ACP v1 的 agent（`backends/acp/`）。agent 由 `harnesses.json` 的 `acp_agents` 描述（`core/acp_agents.py`），每个是它下面的一个供应商（`providers()` 里的 `acp_providers`，前缀 `<agent 名>/`）；没有 agent 时 `app/harnesses.py` 的 `enabled_names` 不启用它，所以不起 app、线程和进程。名单里它没有自己的登录（`test_structure` 对“每个 Harness 一个无前缀供应商”的核对放过它）。能力位按每个 agent 上一轮 `initialize` 协商到的点亮（`backends/acp/offer.py`：存在 `<状态目录>/acp-offers/<agent>.json`，命令变了就作废）：图片、系统级规则、运行中补充（`_session/steering`）、原生分叉；`read_only`、`consult` 只认配置里的 `verified`，协商到什么都不自动点亮；`bridge_tools` 不点亮，管家和负责人不跑在它上面（`tests/test_matrix.py` 的 `NO_BUTLER` 写着原因）；原生问答等名单（`core/roster.py`）给 `acp` 的 `question_mode` 写 `live` 才声明。会话指针是 `<agent 名>:<会话 ID>`（`HarnessSpec.session_pattern`），续接优先 `session/resume`，否则 `session/load`。用法和限制见 [harnesses.md · ACP](harnesses.md#acp)。
- `RETIRED`、`RETIRED_PREFIXES` 记已下架的 Harness 和供应商；带这些前缀的模型由 `core/model_settings.py` 在入队前拒绝（[已下线的功能与旧配置](legacy.md)）。

### 扩展

不是每个部署都要的功能放在核心之外的 Python 包里（`core/extensions.py`，只用标准库）。没有启用的扩展时，名单、供应商表和功能列表与没有这个机制时完全一样。

- **启用**：环境变量 `COVEY_EXTENSIONS`（逗号分隔的包名；设成空串表示一个都不要），没设时读仓库根的 `extensions/enabled`（每行一个包名，`#` 起注释，空行忽略；文件不存在就没有扩展），再按数据根的 `extensions/enabled` 加减：`+包`（或只写包名）启用、`-包` 停用，同一个包以后一行为准，加的排在 release 的后面。release 的名单随部署换，数据根这份是这个部署自己的选择，部署不动它。
- **装和卸**：`python3 -B bin/covey_plugins.py list` 看找到了哪些扩展、哪些启用、来自哪一层；`enable <包>`、`disable <包>` 只改数据根那份名单，写之前按 Bridge 的方式加载新名单（manifest、Harness 和供应商合并、卡片 kind），加载不了或冲突就拒绝、什么都不写；`doctor` 检查现在的名单能否一起加载。改完 `covey_service.py restart`（或下一次部署）生效，命令本身不启停任何东西。设了 `COVEY_EXTENSIONS` 时它盖过两份文件，命令会提示。扩展包本身随 release 带着（`scripts/assemble_release.py` 把扩展库里每个带 manifest 的包都放进 `extensions/`），所以启用一个包不用改核心代码，也不用改服务清单。
- **查找**：`COVEY_EXTENSION_PATH`（`os.pathsep` 分隔的目录），没设时是仓库根的 `extensions/`。有启用的包时才把这些目录幂等地放到 `sys.path` 前面。
- **`<包>.manifest`**：只放纯数据（`dict`、`list`、`str`），不导入 `covey`（它会被扩展的隔离解释器里的 `core/roster.py` 间接导入，也要避免循环）。可选的几项：`HARNESSES`（名字 → `module`、`store`、`store_module`、`live_questions`、`paused_questions`、`after`、`devices`，字段同 `RosterEntry`；`devices` 为真时它的进程要经 `core/process.py` 的 `spawn_process` 带上下文起、不在本机路径里留这一轮的东西，设备才能声明它；`after` 是它在 `NAMES` 里排在哪个 Harness 之后，启动卡和换配置卡的 Harness 顺序跟着它，不写就接在最后）、`PROVIDERS`（字典列表，字段同 `Provider`）、`RETIRED_PREFIXES`、`RETIRED_HARNESSES`，以及核心读的几张小表：`WORK_MODES`（模式 ID → [名称, 说明]）和 `DEFAULT_WORK_MODE`（`core/defaults.py`）、`AGENT_DIRS`（Agent 在工作区里放工作副本的隐藏目录，`app/artifact_policy.py` 不上传）、`IGNORED_ENV`（不再读取的变量 → [Harness, 替代选项]，`core/ignored_env.py`）。`core/roster.py`、`core/providers.py` 的纯函数 `merged` 把它们接在核心表后面，`NAMES`、`LIVE_QUESTIONS`、`PAUSED_QUESTIONS` 从合并后的表派生。
- **`<包>.features`**（可选）：`features(app)` 返回功能对象的列表，形状同 `app/unified.py` 的 `self.features`：可有 `threads()`、`menu_items()`、`menu_folds()`；排在核心功能后面。
- **钩子和设置**（`core/extensions.py` 的 `HOOK_NAMES`、`SETTING_NAMES`）：manifest 的 `HOOKS`（钩子名 → 包内模块的点分名）让核心在需要时才导入那个模块：`proxy_sender`（`app/proxy/proxy.py`：代答发送器，有 `Sender`、`ProxyLogin`、`tool_dir`、`send_problem`）、`service_hosting`（`service/install.py`：`MODES` 模式名 → `install(root, args)`，`add_arguments(parser)`，可选 `auto_mode()` 适用时返回模式名，给 `--mode auto` 用）、`deploy_check`（`service/plugins.py` 的 `deploy-check`：`check(harness_config)` 返回 `{'problems': [...], 'notes': [...]}`，在要部署的 release 里跑，`scripts/deploy_bridge.sh` 的预检（有 `--ext-repo` 或个人扩展时）有问题就拦下；每个启用的包都问，问之前先把它所有钩子模块和 `features` 模块试导入一遍（`extensions.import_problems`），导入不了的不再问、直接算问题，结果的 `packages` 点名有问题的包）、`claude_turn`（`backends/claude/bridge.py`：包裹单轮 Claude Code 的上下文管理器 `turn(ctx, env, run_id=...) -> (ctx, env)`（每个启用的包都问，按启用顺序嵌套），在 `run`、`compact_session` 和 `handoff_summary` 外层执行；若写入 `SETTINGS_ENV`（`backends/claude/upstream.py`）的 `ANTHROPIC_BASE_URL`，这一轮的请求发往它（扩展的协议对齐中继用）；若在 `ctx.options` 的 `claude_turn_hooks`（`backends/claude/argv.py` 的 `TURN_HOOKS`）放 Claude Code 的 hooks（事件名 → matcher 组的列表，和 Claude Code 的 settings 同一写法），它们并进这一轮唯一的 `--settings`：每个包拿到的 `ctx` 里没有别的包给的，只放自己的，核心按事件合并（同一事件按启用顺序接在后面，谁也不盖谁，`argv.merge_hooks`），形状不对时这一轮带包名失败；代答轮（只有它的工具守卫）和协作咨询轮（`CONSULT`）不加。hooks 的命令在 Claude Code 所在的机器上跑：设备上的轮次在设备上跑，扩展自己判断那台机器上有没有它要的东西。任何扩展都能这样给话题的每一轮加命令审计、改写、守卫，不用改用户或项目的设置（参考 Wyu981011/covey `50fc367e`））、`quota_sources`（`core/quota_sources.py`：`sources(environ)` 返回额度来源，核心照常读、存、画，见 [quota.md](quota.md#插件来源)；每个启用的包都问）、`agy_models`（`backends/agy/models.py`：`models()` 返回带本包 `PROVIDERS` 为 `agy` 声明前缀的目录行列表，与 `claude_models` 对称，超时 5 秒隔离、原生同名优先、原生未登录时可独立暴露扩展模型）、`agy_turn`（`backends/agy/bridge.py`：包裹本机一轮 Antigravity 的上下文管理器；用于 Google 自带账号换号时返回 `(env, switch)`，用于带前缀的外部供应商时按启用顺序嵌套并可返回 `(ctx, env, switch)` 或 `(ctx, env)` 以剥离前缀、注入 `AGY_LLM_GATEWAY_*` 等环境变量，与核心自带的 [Antigravity 多账号](quota.md#antigravity-多账号)按前缀分流共存，只有不带前缀的换号类扩展仍与核心多账号互斥并由 `service/plugins.py` 的 `agy_switching` 拦下，见 [harnesses.md](harnesses.md#antigravity)）。`SETTINGS`（名字 → str）给核心几处写死过的部署细节：`web_tenant_domain`、`contact_notes`、`contact_notes_dir`、`contact_notes_hint`、`invite_url`（别人私聊时那句话里的安装说明链接，`app/panels/strangers.py`），以及共享盘上才用得着的搜索规则 `search_rules`（桥接规则里讲限定搜索范围、按进程组停命令的几行，每行一条，替换核心的一句“搜索限定目录并设超时”，`app/prompts.py` 的 `search_rules`）和 `search_reminder`（续接轮提醒里的那一句，`resume_reminders`）；核心不认识的名字会让 manifest 读不进来，所以扩展要在带这两个名字的核心之后才加。也可以放包自己的 `<包名>.<名字>`（`setting` 照读，扩展自己用）。`extensions.hook(名字)` 没有扩展提供时是 `None`，`extensions.setting(名字, 默认)` 给默认值。没有发送器时不起代答后台线程、没有代答菜单项；没有 `service_hosting` 时安装器只有 `--mode systemd|launchd|manager|auto`（见 [服务托管](operations.md#服务托管)）。
- **自己的模型来源走扩展**（例如让 Claude Code 经自己的中转、包装命令跑一组模型，和官方账号并存、按话题选；核心不恢复已下线的 Claude 网关档位，见 [legacy.md](legacy.md)）：三步都在扩展里。① manifest 的 `PROVIDERS` 为 `claude` 声明一个带 `prefix` 的供应商，这组模型的 slug 都以它开头，核心据此给模型标签；这个来源就是 Claude Code 自己登录的那个账号时（比如本机 Claude Code 本来就登录在这个中转上），写 `"own_login": True`，模型选择里两者只列一次、用这个供应商的名字（`core/same_account.py`，同一账号不拆成两个供应商）；② `claude_models` 钩子（`backends/claude/models.py` 的 `with_extension_models`）的 `models()` 返回 `catalog_row` 形状的行，并进 Claude 的模型目录（启动卡、换配置卡的选项）；slug 不以**同一个包**为 `claude` 声明的前缀开头的行丢掉并记一次日志，钩子抛错或超过 5 秒也只记一次日志、不影响原生目录，目录里已有的 slug 不被覆盖；③ `claude_turn` 钩子按 `ctx.model` 换 `ctx.backend_cmd`、环境和真正发给 Claude Code 的模型名，核心只把所选模型照常放进 `ctx.model`，不解释它们。多个包都有 `claude_turn` 时全部生效，按启用顺序嵌套（排前面的在外层，最后一个包改过的 `ctx` 和环境到达 Claude Code），所以每个包只改自己的模型，不认识的 `ctx.model` 原样放行。没有包提供时目录和一轮的行为不变。最小示例（路径是占位）：

  ```python
  # /absolute/extensions/acme_relay/manifest.py
  PROVIDERS = [{"key": "acme", "harness": "claude", "name": "Acme", "prefix": "acme/", "access": "包装命令 /absolute/bin/acme-claude"}]
  HOOKS = {"claude_models": "acme_relay.models", "claude_turn": "acme_relay.turn"}

  # /absolute/extensions/acme_relay/models.py
  from covey.backends.claude.models import catalog_row   # 扩展可以导入 covey
  def models():
      return [catalog_row("acme/sonnet-x", "Acme Sonnet X", "经 Acme 中转", ["low", "high"], "")]

  # /absolute/extensions/acme_relay/turn.py
  import contextlib, dataclasses
  @contextlib.contextmanager
  def turn(ctx, env, *, run_id=""):
      if str(ctx.model or "").startswith("acme/"):
          ctx = dataclasses.replace(ctx, backend_cmd=["/absolute/bin/acme-claude"], model=ctx.model.removeprefix("acme/"))
          env = {**env, "ACME_TOKEN_FILE": "/absolute/acme.token"}
      yield ctx, env
  ```

  个人扩展进 release：放在数据根 `extensions/` 下的 git 检出，每次部署自己找到、拼在核心和 `--ext-repo` 的扩展后面（`covey/service/personal_extensions.py`，`scripts/assemble_release.py --personal`），见 [deploy.md 个人扩展](deploy.md#个人扩展)。同名包一律报错；启用照扩展库的规矩（检出根的 `enabled`，没有就全部），本部署的增减写数据根的 `extensions/enabled`。
- **功能对象和卡片按钮**：包的 `features` 模块的 `features(app)` 返回功能对象，接在核心功能后面（后台线程、菜单项同核心功能）；这些对象还可以有 `handle_event(ctx, event, owner)`（顶层消息，在管家和话题路由之前，认领返回 True）、`claim(ctx, event, raw, owner)`（卡片点击，在核心控制器之前，不是自己的返回 `None`）、`close()`（Bridge 停止时），以及网页设置页「配置」里自己的一节：`web_settings(ctx)`、`web_change(ctx, row, value)`、可选的 `web_settings_paths(state_dir)`（[数据约定 v64](web.md#数据约定-v64扩展自己的设置)）。manifest 的 `CARD_KINDS`（按钮 kind → 名称）并进 `app/card_actions.py` 的 `ACTIONS`（`bot_only`）。已下线功能（如 Paseo）留下的兼容项：`app/card_actions.py` 的 `MOVED_CARDS` 让点旧卡片的人收到一句“已下线”，不崩溃、不执行；`core/extensions.py` 的 `RETIRED_ENV` 列出这些功能的环境变量，还设着时启动日志记一行、忽略。
- **失败要响**：启用了的包导入失败、manifest 形状不对、Harness 名或供应商（Harness 加前缀）或已下线前缀与核心或别的扩展重复，都抛带包名的 `ExtensionError`，Bridge 启动即失败，不静默跳过。
- **核心不按名字引用扩展**：核心代码里不出现扩展的包名、Harness 名或供应商；要区别对待靠 manifest 的字段、`HarnessSpec` 上的能力字段（`refuses_questions`：原生问题能否被拒绝；`native_default_model`：任务记录里的空模型是否表示后端自己的默认）或后端对象上的方法（模型目录菜单的 `catalog_hidden`、`catalog_live(models, state_dir)`、`catalog_view(models)`，由 `app/launch_models.py` 的 `catalog_filter` 读）。
- **扩展的测试**：放在 `extensions/<包>/tests/`（`tests/support/` 并进核心的 `support` 包），扩展启用时 `scripts/test_map.py` 与核心测试一起收集；核心测试在 `COVEY_EXTENSIONS=''` 下也要全过。扩展的脚本放 `extensions/<包>/scripts/`。后端仍遵守“后端不导入 `app/`、`feishu/`、`cards/`”的规则。

### 插件能给核心的几样

标准插件（`covey-plugin.json`，`core/plugin_manifest.py`）除了渠道、连接器、技能、ACP agent、额度来源和工作台应用，还能声明下面几样，都不用改核心、也不用重启 Bridge：装上、启用、停用、改设置后下一次用到时就生效（`core/plugin_cache.py` 按文件变化重建）。

- **模型网关**（`contributes.model_gateways`，最多 8 项，能力标签“模型网关”）：每项是 `core/gateways.py` 的一个网关，和扩展的 `GATEWAYS`、`harnesses.json` 的 `gateways` 同一套字段，排在它们后面，名字或前缀撞了就跳过、记一行日志；多租户就是声明几项、各带自己的请求头和前缀。写法和插件独有的几项（`secret_key`、`env_from_config`、适配器命令、`retry_429`、`turn_relay`）见 [harnesses.md 插件声明的网关](harnesses.md#插件声明的网关)。网关地址的主机要写进 `permissions.network_hosts`（本机回环除外），升级时换了上游就会再问一次权限。
- **服务巡检**（`contributes.background_monitor`，能力标签“服务巡检”，要有常驻 `runtime`）：插件进程自己按时探活，出事时请宿主告诉用户。要声明 `permissions.system_alerts: true`，`initialize` 的参数里会带 `host_capabilities.alerts`。插件向宿主发两个请求（`app/plugins/plugin_alerts.py`）：
  - `host.alert.send`（`alert_id`、`idempotency_key`、`level` 为 `error`/`warning`/`info`、`title`、`summary`、`detail`、`since`）：有飞书时在用户私聊发一张红（黄、蓝）卡，没有飞书时走系统通知能到的渠道；回 `delivery_id`、`supports_update`。同一个 `idempotency_key` 只发一次，插件重启了也一样；一个插件每分钟最多 6 条新告警。
  - `host.alert.update`（`delivery_id`、`level`，恢复时是 `resolved`）：飞书卡原地改成绿色“已恢复 · 断了多久”，不发新消息；不能原地改的渠道回 `{"ok": false, "reason": "unsupported"}`，由插件决定要不要另发。
  - 插件也可以发通知 `plugin.status`（`state` 为 `ok`/`degraded`/`error`、`summary`、`attention`）：插件列表那一行的说明和红点照它画。
  - 插件登录过期、反复崩溃被暂停时，宿主自己也会发一句系统通知（以前只记在日志里）。
- **读本机数据**：声明了 `permissions.local_data` 的插件，`initialize` 参数里另有 `data_home`（数据根）和 `state_dir`（状态目录），可以读 Covey 自己的记录（比如统计话题用量）；`host_dirs` 照旧不能交出这两个目录。声明 `permissions.home_read: true` 的插件进程多一个环境变量 `COVEY_USER_HOME`（真实家目录，`HOME` 仍是插件自己的），给要读好几个工具各自会话记录的插件用；安装和更新确认里写“可以读你家目录下各个工具自己的文件，只读不改”。这两项和 `system_alerts` 只在声明为真时才进权限摘要，旧插件的摘要不变；升级时新加了会再问一次。
- **设置子页的状态行**（`contributes.settings_pages` 的 `status` 行）可以带 `link_url`：https 地址都能点；本机回环地址（插件自己在本机起的页面）只在网页也从本机打开时能点，否则只写地址（`app/web/web_plugins.py` 的 `_safe_link_url`，`web/client/src/cv/plugins.ts` 的 `statusLinkHref`）；别的协议直接丢掉。
- **保存设置时的检查**：`settings.check` 通过但带了 `warning` 的，设置照存，页面提示“已保存，检查有提醒：…”，不再只显示“已保存”。

打包（`scripts/pack_plugin.py`、`covey plugins validate` 的打包回环）不收插件根目录下的 `tests/` 和 `market-meta.json`：前者是插件仓库自己的隔离测试，后者是生成市场索引用的资料，装到用户机器上都用不着。

### 设备端小程序

多设备功能（默认关）的设备端部分：`core/device_shim.py`，hub 把它的字节经 ssh 推到设备上运行，hub 不导入它，它也不导入 `covey` 里的任何东西。

- **约束**：单文件，只用标准库，语法和标准库用法按 Python 3.9（Mac 命令行工具自带的版本；开发机上没有 3.9）。`scripts/check_shim_compat.py` 用 `ast.parse(feature_version=(3, 9))` 加一份禁用清单（`match`、`zip(strict=)`、`int.bit_count`、`dataclass(slots=)`、3.10 以后才有的标准库名字和参数）检查，并要求保留 `from __future__ import annotations`、只导入标准库；`tests/test_device_shim.py` 跑它。改小程序后跑这个检查。
- **位置**：设备上 `~/.covey/shim/<id>/shim.py`，`<id>` 是文件内容 SHA-256 的前 16 位（内容变了才推新目录）；任务在 `~/.covey/tasks/<hub-id>/<任务键>/`：`spec.json`（`spawn` 规格的哈希，幂等的依据）、`state.json`（pid、pgid、boot id、proto、shim 路径、spec_sha；pgid 由监管进程自己 `getpgrp()` 写，双 fork 之后它的 pid 不是组号）、只追加的 `journal`、`inbox/<seq>.json`、`seq`、`ctl/`、`checkpoint.json`、`incoming/`、`err.log`（限 1 MiB）、Agent 结束后的 `exit.json`。
- **协议**：版本字段 `proto`（现为 1）。运行 shim 的命令（`python3 <shim 文件> <cmd>`）的 stdout 第一行永远是 `{"k":"hi","proto":1,"shim":"<id>"}`；一问一答类命令是 stdin 一行 JSON、stdout 一行 `{"ok":…}`（`get`、`put` 的头行写 `len`，后面跟 N 字节和换行；单段不超 64 MiB，大文件用 `offset`/`limit` 分段）；`attach` 是长连接，设备按字节偏移把 journal 里的记录（`out`、`cp`、`ack`、`exit`，带起止偏移 `o`、`e`）推给 hub，另有不落盘的 `hb`，hub 发 `send`、`sig`、`detach`。命令：`hello`、`spawn`、`attach`、`send`、`status`、`stop`、`reap`、`ls`、`stat`、`get`、`put`、`exec`、`gc`。一行最多 16 MiB，未知的键和 `k` 一律忽略。`exec` 可带 `mark`（[设备通道](#设备通道)的一轮的标记）：命令跑着时它的进程组记在 `~/.covey/marks/<hub-id>/<标记>/<pid>.json`（pid、启动时刻、boot id），命令的环境里有 `COVEY_DEVICE_MARK=<hub-id>/<标记>`，命令结束就删；`reap` 带 `mark`（和 `hub`）时收割这个标记下还在跑的进程组。都是只加的字段，旧 hub 不发、旧小程序不认（不认 `mark` 的旧小程序照旧跑命令，只是收割不到）。
- **幂等**：`spawn` 按任务键（同规格返回已有，规格哈希不同报 `conflict`）；输入按 `seq`（小于等于已投递的丢掉，同 `seq` 内容不同报 `conflict`）；记录按偏移；`put` 按哈希；`reap` 可重复。按标记的 `reap` 同样只杀确认还是那条命令的组（boot id 相同，组长的 pid 加启动时刻对得上，或 Linux 上成员的环境里有那个标记），组已经没了的记录删掉。按任务的 `reap` 只认 `state.json` 的 pgid，而且只杀确认是这个任务的组（监管进程或 Agent 的 pid 加启动时刻对得上，或 Linux 上成员的环境里有 `COVEY_TASK_DIR`），对不上就拒绝（`refused: identity`），免得误杀被回收的组号；它只保证杀进程组，自己 `setsid` 逃出组的子进程不管。
- **版本协商**：`hello` 互报 `proto`；字段只加不改，不兼容变更才升 `proto`。每个任务在 `state.json` 记自己的 shim 路径，之后对这个任务的调用都用它，所以新 hub 能接旧 shim 起的任务；`gc` 不删被任务引用的 shim 目录，也不删一小时内新建的。
- **平台**：Linux 完整；macOS 的进程查询走 `ps`、boot id 走 `sysctl`，按同样接口写，还没有在真机上验证。

### 话题中途换配置

- 入口见[换配置](usage.md#换配置)。按钮带 `harness_id`、`binding_revision`，不一致时 `current_binding_card`（`app/binding.py`）按 `job_id` 判断能否打开。
- 私聊顶层的回带卡也能开：“做完了”回带卡的“换配置”（`app/butler/butler_relay.py` 的 `switch_row`，单独一行 `relay_switch_row`）、“停住了”回带卡的“换个模型”（`app/butler/relay_stops.py`）。它们的值带 `relay`（`cards/topic_actions.py` 的 `RELAY`），换配置卡就发在私聊顶层，是自己的一条消息（不引用、不进话题串），副标题写“话题 T12 · 确认后回复这张卡接着做”；这条消息记成话题的（`remember_topic_message` 加 `route_message`），引用它就是跟那个话题说。记录里多一个 `top_level`：选项重画、确认、取消都在这张卡上原地改，`tell` 的几句（卡片没过期、目录没准备好、没送达、队列满、刷新失败、卡写不上时的退路）也发在顶层（`HarnessSwitch.here`）；“已换配置”卡最后一行写“回复这张卡说一句，就由新会话接着做”（`TOP_NEXT`），因为顶层的一句话是管家的。过期的按钮：“停住了”回带卡原地重画成 `STALE` 那行（`relay_stops.redraw`），“做完了”回带卡不存卡，在顶层回 `STALE_CARD`。不带 `relay` 的按钮（话题串里的任务卡、问题卡、恢复卡）照旧在话题串里开、在话题串里回话。合并回带卡（`merged_card`）是几个话题的，不放。
- **换个模型接着做**：没做成的一轮的“换个模型”“换个 Harness”（任务卡 `cards/recovery.py` 的 `result_actions`、停住卡 `relay_stops.buttons`）值带 `go_on`（`cards/topic_actions.py` 的 `GO_ON`；之前发的卡上停住卡的 `prefer_other`、限流的 `other` 算同一个意思），`HarnessSwitch.open` 把那一轮的任务号记进换配置记录的 `go_on`。确认换了绑定后 `HarnessSwitch.go_on` 马上排一轮：读那一轮的记录（`relay_stops.job_record`，不按 Harness 过滤：`Submission.follow_up_job` 按新 Harness 读不到旧绑定的记录），`failure_view` 还给“换个模型”、话题没有更新的一轮（`relay_stops.newer_turn`）、没有排着的任务时，按 `core/failure.py` 的 `follow_up(SWITCH_MODEL)` 入队（显示“换个模型接着做：任务 #N”，提示词带上一轮的结局，先核对做完的部分再接着做），任务键是确认那次点击，任务算发那一轮的人的；它就是新绑定的首轮，照常带交接。“已换配置”卡最后一行改写“已按新配置接着做上一轮 · 任务 #N”（`WENT_ON`）。排不上只记日志（`switch go-on skipped`），卡上照旧写“下一条消息由新会话接手”。任务卡上普通的“换配置”不带 `go_on`，只换配置。群里（`Access.needs_at`：有群记录、不是个人群）这句写成“下一条 @机器人 的消息由新会话接手”（`AT_NEXT`）：应用只有 `group_at_msg`，不 @ 的话飞书不推给 Bridge。
- 卡片（`cards/switch_form.py`）分级：Harness、供应商、模型只改记录里的 `selected_model` 再整卡重画；其余项记录后重画。独立 worktree 在卡的 worker 后台线程里建（`made_worktree`）。
- 模型行放不下时截短：一个供应商下的模型多到一张卡放不下（模型网关把几十条路由都当 Codex 自带，CardKit 按 200 个节点拒收，报 300305，Codex 就选不上），换配置卡和启动卡从模型行末尾一个个往下减到放得下（`cards/launch_config.py` 的 `fitted`），选中的和话题现在用的照样列；模型行下一行灰字写列了几个、共几个，其余的到网页工作台选。
- `switch_topic` 在话题空闲时于 `LOCK` 内改 `topic.json`：`binding_revision` 加一，清掉新 Harness 的会话指针（每次换都开新会话），`switches` 追加一条（`from` 记旧会话、会话文件、工作目录；换时还有一步 ↩️ 回退没被下一轮接走的，再记 `rewind_keep`，回退标记 `read_marker` 也在 `app/binding.py`），旧绑定的 `pending` 问题转 `cancelled`。
- 新 Harness 首轮由 `SwitchHandoff.switch_handoff` 写 `<话题目录>/handoff/transcript-r<版本>.md`，提示词只给路径。“首轮”到新绑定有一轮带着可续接的会话结束为止（`settled`：本话题有 `binding_revision` 等于当前版本、有 `session_id`、`native_resume_allowed` 为真的任务记录，即 `turn_settle` 记下会话指针的那种结束；看到一次就写 `handoff/settled-r<版本>`，之后任务记录被清掉也不变）。之后同一绑定再开新会话（会话指针因失败被清、↩️ 回退了会话的第一轮）都用任务自己的 `history_snapshot`，不再带交接说明、摘要和“本话题刚从…更换”。安全拒绝后的重试（`job.policy_retry`，`Runs._turn_message`）也一样：它的快照已去掉被拒的那轮，交接会把那轮带回来。不用历史里有没有新回复来判断：失败、停止的一轮也写回复行，还没开跑就停下的首轮会因此丢了交接。
- 交接摘要：旧绑定有会话、它的后端有 `handoff_summary`（Claude、Codex：`backends/<名字>/handoff.py`；Antigravity、dsh 的命令行只能续接、不能分叉，没有）时，`SwitchHandoff.summary` 经 `Topics.apps` 找到旧绑定的 app，按 `from` 的模型、预算、工作目录调它（本轮的 `cancel_event` 传进去），结果写 `handoff/summary-r<版本>.md`，同一版本再跑首轮时直接读文件；有摘要时原文只给 `SUMMARY_ROUNDS`（1）轮，没有时 `HANDOFF_ROUNDS`（3）轮，每条由 `capped` 截到 `MESSAGE_CHARS`。没有会话、后端不支持、有 `rewind_keep`、原目录不在、本轮会被拒（`ready`：新工作目录不在）、失败或超时都退回 3 轮，日志一行 `switch summary …`。旧会话不能再续接时也不分叉它（`refused_session`）：这个会话最近一轮任务的记录有 `policy_retry` 或 `policy_stop`（被安全拒绝停过，或是拒绝后换旧模型的重试，分叉会把被拒的对话再发给拒绝它的模型），或 `session_is_blocked`（`core/session_guard.py`，读不出也算）为真；`switch_topic` 记的是会话指针，策略守卫停下的会话被封但指针还在。这几种在任务卡上各有一行说明（`REFUSED`，按原因：`policy_stop` 的 `kind` 是 `refusal` 写“被安全拒绝停过”，是 `fallback` 写“因官方模型降级停过”，只有 `policy_retry` 写“是安全拒绝后换旧模型的重试”，会话被封写“已禁止续接”），然后退回 3 轮。`ready` 在 `refused_session` 之前看：本轮会被拒时不写这行，免得说原文交给了不会开跑的新模型。不再请原模型写摘要的还有几种（任务进程里读不到主进程的可用性检查，所以都看落盘的东西）：旧会话最新一轮因登录失效、额度用完、模型不可用或被拦、安全拒绝、网关断开、请求挂住、服务故障、限流、进程退出或执行失败停下（`stopped_session`，`STOPPED_BY`）；旧 Harness 在辅助模型的熔断里（`<state>/assist-state.json`，模型不可用类只认同一个模型）、旧的（后端，模型）15 分钟内失败在 `availability.NOT_NOW` 或模型不可用、断连上、网关额度被挡（`unfit`）；旧后端的 `start_refusal` 拒开新一轮（`start_refused`，Antigravity 单账号额度挡住也走这条）；Claude Code 的模型所在供应商或网关已下线（`ClaudeBackend.handoff_summary` 不起进程）。这几种都在“正在请原模型写交接摘要”这句之前判，任务卡写原因，日志 `switch summary skipped …`。Claude Code 和 Codex 的交接摘要握手（`initialize`、首个回应）各最多等 30 秒（`backends/claude/handoff.py`、`backends/codex/handoff.py` 的 `FIRST_SECONDS` 等），网关断了很快退回原文，不再等满 3 分钟。等摘要时任务卡执行过程里有一行机器人说明（`WAITING`），之后改成结果；等摘要时点了停止或收到 SIGTERM，说明改成“已停止，没有写交接摘要”（`STOPPED`），`Runs.generate_reply_for_worker` 在开跑前看到 `cancel_event` 就抛 `JobCancelled`，新 Harness 不启动，这一轮按停止或中断结束；中继统计里摘要单独一行（`run_id` 为 `handoff-r<版本>`）。
- 交接块：`switch_handoff(show=)` 把 `cards/switch_form.py` 的 `handoff_block` 交给 `Runs._handoff_block`，它用 `Cards.set_task_element(before=<正文>)` 放在任务卡答案的上方，同一个 ID（`switch_handoff`）原地替换：等摘要时一次，交接完一次（有摘要时是折叠、点开是摘要，没有时写 `WHY_WORDS` 里的原因或后端给的结果，停了写已停止）；本轮会被拒（`ready` 为假）时不放。管家的窄卡不换配置，没有这一块。
- 消息恰好在换配置时到达：`reserve_submission` 抛 `HarnessChanged`，`BridgeApp.handle_event` 按新绑定再路由一次。
- 批量换配置（`app/butler/batch_switch.py`、`cards/batch_switch.py`，[用法](usage.md#批量换配置)）：管家或负责人的 `topics_switch` 先逐个话题规划（`plan`：同 Harness 且没点名模型时沿用话题自己的模型，不查当天的菜单；否则照 `topic_start` 用 `butler_model_choice.resolve` 找模型和预算），写 `<state>/batch-switch/<请求 token>.json`，再在私聊发卡，同一请求再来只回存下的答复。点击在 `PANELS` 里认领（只认用户、一个事件一次），确认后在 `after_ack` 里逐个调 `switch_topic`：每行先记 `switching` 再换，结果记 `done`、`failed`（可“再试没换的”）或 `stale`（卡发出后 `harness_id` / `binding_revision` 变了，不再动它）；换配置不持这张卡的记录锁，卡用消息卡更新（`patch_card`）整卡重画。配置要有依据（`basis`），见[点名配置的依据](butler.md#点名配置的依据)。

### 回退一步

- 入口见[回退一步](usage.md#回退一步)：capability `rewind` 为真的 Harness（Claude）。点击由 `app/launch/rewind.py` 的 `RewindCards` 在 EARLY 表里接住，不转给任务进程；记录在 `<state>/rewind-forms/`。
- Claude Code 回放本轮提问时，`Rewinds.prompt_read` 在任务记录写 `prompt_uuid`、`prompt_session`；能回退的只有当前会话最新一个有这两项的任务，且话题空闲。
- `backends/claude/rewind.py` 读会话文件找到保留条目和文件快照；先回退文件（失败则什么都不改），再在话题锁内移出最后一轮历史、取消待答问题、写 `rewind-next.json`。下一轮用 `--resume-session-at` 接上，不压缩。

### 续接轮的规则

桥接规则（身份与约束、主目录段和常用路径、记忆的规矩、检查点契约和它的两条可选规则；管家和负责人连同自己的规则）放在每个核心 Harness 的系统级，续接轮的消息不再整份重发，会话压缩也压不掉（WAVE12 C9，用户定的；`app/memory/rules_sent.py`）。系统级的文本每轮相同（`Runs.bridge_rules(system=True)`）：工作区最近话题的要点和专项资料库索引会随别的话题变，放在新会话第一条消息的开头（`_background`），不进系统级。

- **四家各自的通道**（`HarnessCapabilities.system_rules`：`compaction`、`start`、`turn`；按本地假模型服务抓到的请求实测）：

| Harness | 放在哪 | 续接时 | 压缩之后 |
|---|---|---|---|
| Claude Code（2.1.331） | 每次启动都带 `--append-system-prompt` | 沿用会话第一次调用存下的系统提示，传新的被忽略 | 按当次启动传的重新生成（`system_refresh="compaction"`） |
| Codex（0.172.0） | 新线程的 `developerInstructions` | 存在线程历史里，续接、fork 都改不了 | 保留（本地压缩路径实测）（`system_refresh=""`） |
| dsh（0.2.2-rc.5） | `--patch` 的 `system-prompt.personaSuffix`（连同默认的 `personaPrefix`；规则里的 `{{` 拆开） | 每轮按当前 patch 重新拼 | 每次请求重新拼（`"turn"`） |
| agy（1.5.18） | 每轮的私有主目录（`backends/agy/home.py`）里的 `~/.gemini/GEMINI.md`，超过 23000 字节的部分进 `config/GEMINI.md` | 每轮重读 | 保留（`"turn"`） |

- **版本不一致时补发**（`rules_sent.decide`，只对 Claude Code、Codex 这种不每轮重读的）：会话记录 `<state>/topics/<话题>/rules-sent.json` 里每个“Harness:会话”记着它系统级是哪一版（`system`，sha256 前 12 位）和消息里补发过哪一版（`override`）。这一轮的版本和会话的一样，消息里什么都不加（`system`）；不一样（部署改了规则、记忆的规矩多了一条），在消息里整份补发这一轮的，开头写明它整份替换系统提示里的 Bridge 规则、别的内容照旧（`override`，`OVERRIDE_HEAD`）；之前补发过另一版的（A→B→C），开头再写明它也替换上次补发的那份；规则又变回系统级那一版的（A→B→A），发一次“恢复”说明（`revert`，`REVERT_HEAD`），讲清上次补发的那份已结束、里面新增或改动的条款都不再适用，善终后才清掉 `override`；管家这一轮（试点）只补发和会话系统层那一版比变了的行（作废的、新增或改了的，`rules_sent.changes`，开头 `CHANGES_HEAD`），系统层那一版的全文在会话开头时存在 `rules-text/` 下，变了的行超过这一轮规则的三成或 3000 字、或那一版没存下时照旧整份补发；补发过同一版、且会话从那以后没压缩、上下文没骤降 30% 以上、上一轮善终、检查点没写 `rules_missing`、不满 `N_FULL`（8）轮，就不再补。新会话、Claude Code 压缩过的会话记成这一轮的版本。记录只在善终后写（`app/turns/worker.py` 调 `rules_sent.settle`），这一轮读记忆出错时不写，免得把缺了记忆的规则记成会话的版本；分叉的第一轮读源会话的记录；↩️ 回退（`app/launch/rewind.py`）清掉本话题的记录；🔁 换配置后绑定对不上，等于没有记录。
- **缓存**：系统级文本在整段对话的最前面，变一次整段对话的缓存就全部失效一次。所以系统级的文本在一个会话里不变：Claude Code、Codex 本来就只认会话开头那份；dsh、agy 每轮重读，Bridge 把会话拿到的那份存在 `<state>/topics/<话题>/rules-text/<版本>.md`，之后每轮照原样写回（`rules_sent.pinned_text`、`system_text`），规则改了也走上面的消息补发，只在新会话和压缩之后（缓存反正没了，`CACHE_GONE`）换成新版。话题要点、到点回来看、话题转交管家这三段每轮都一样的规则也放在系统级（`Runs._system_notes`），消息里只留话题自己的要点。
- **老会话**：没在系统级带过规则的会话（`app/turns/sessions.py` 的 `started_with_system_rules` 没有标记）照旧每个续接轮在消息里整份发；每轮重读的 dsh、agy 不分新老。代答话题、协作咨询轮也照旧把规则放在消息里。
- **管家和负责人**：规则在系统级时，管家的消息只有快照和这一轮的话，负责人的只有状态包和这一轮的话。会话完整（`rules_sent.lost` 为假）时，负责人状态包里三块只写变了的（`app/project/project_lead.py` 的 `state_pack(sent=…)`：话题清单只列没结束的、摘要变了的和本轮回执点到的，其余计数；专项记忆版本没变只写版本号；决定只列新增），读过什么记在 `<state>/projects/<专项>/pack-sent.json`（`pack_settle`，善终后写）；不完整时状态包整份，管家快照也整份。
- **Codex 每轮的说明**：线程只认创建时的 `developerInstructions`，所以那里只放线程不变的（`backends/codex/appserver.py` 的 `thread_instructions`：负责人的、或通用的）；协作咨询这类按轮次变的说法放在这一轮输入的末尾（`turn_instructions`）。
- **可观测**：任务记录多 `rules_sent`（`system`/`override`/`revert`/`full`）和 `rules_sent_reason`，压缩过的一轮多 `compactions`；负责人每轮多 `session_rebuild_reason`（`""`/`idle`/`model`/`binding`/`prev_failed`，历史记录中的 `tokens` 仍可读，原来只在任务进程的日志里）。
- **退回**：`COVEY_SYSTEM_RULES=0`（每轮现读，不用重新部署）：规则回到用户消息，和原来一样。
- **代发规则**：`app/proxy/owner_send.py` 的 `turn_note` 不再接在用户原话后面（那样最近对话里最后一行和“用户最新的消息”对不上、去重失效，用户的话重复出现），改放消息末尾，只在有没结的草稿或这一轮的话提到“发给、通知”这类时带规则全文，刚结束的草稿结果照常一行一条。

### 已下架的 Harness

绑在 `RETIRED` 里的 Harness 上的话题由 Bridge 启动时的迁移 `retired-topics`（`core/migrate.py`）冻结（`topic.json` 的 `retired: "harness"`），消息和旧卡点击只得到冻结话题的提示（`app/topics.py` 的 `refuse_retired`，文字按 `retired` 的值取 `core/topics.py` 的 `RETIRED_TEXTS`），不建任务。绑定的 `harness_id` 没有 app（没启用、名单外，或迁移还没写成）时 `route()` 抛 `RetiredHarness`，得到 `retired_notice` 那一句，同样不建任务。`adopt_runners` 不认领它的任务进程，`close_retired_jobs` 标 `interrupted`。下架时从 `HARNESSES` 和安装脚本删掉、在 `RETIRED` 加一行：迁移的记号只覆盖当时的名单（`covers`），下次启动会冻结新下架的那个的话题（`test_harness` 的 `RetiredHarnessTests`、`test_compat_retired_topics`）。

### 加一个后端

1. `backends/<名字>/`：`<ID>_SPEC = HarnessSpec(...)`、后端类、会话存储类，末尾 `HARNESS_REGISTRY.register(...)`；名字不能和现有的或 `RETIRED` 里的重复。
2. `core/roster.py` 加一行，`question_mode` 选 `live`、`paused` 或不写（`none`）。
3. 只发公开事件；`capabilities(ctx)` 如实声明模式字段，可选方法登记进 `provides`（`tests/test_gates.py` 核对核心后端声明的和有的方法一致，`tests/test_harness_scenarios.py` 的 `PROOFS` 要每项声明有证明它的测试）。
4. 结果经 `verified_reply` 存 `VerifiedRootReply`，返回带 `public_reply` 和 `outcome` 的 `RunResult`；一次运行只声明一个根会话。
5. 参数用 `add_cli_args` 注册（[配置 Harness 参数](harnesses.md#配置-harness-参数)）。
6. `tests/support/backend_drivers.py` 加驱动（`test_backend_contract`；扩展的 Harness 放在它自己测试的 `support/<包名>_drivers.py`），再加完成边界和事件转换测试；用法写进 `docs/harnesses.md`。

## 事件长连接走 SDK（默认关）

已安装 `lark_oapi` 且飞书 profile 凭据可读取时自动启用，否则回退 `lark-cli` 消费者（无需额外开关）。实现在 `feishu/ws_intake.py`；回退时 `app/unified.py` 的 `consume_events()` 走原来的 `feishu/events.py` `consume()`（lark-cli 消费者），`lark_oapi` 一个都不导入。

- **四类事件一起走**：`im.message.receive_v1`、`card.action.trigger`、`application.bot.menu_v6`、`im.message.message_read_v1`。同一个应用只能有一个事件长连接，SDK 连着时 lark-cli 的 `event consume` 拒绝启动，所以开着时 lark-cli 消费者一个都不起，处理函数还是各自原来的那一个（`handle_event`、`CardLanes.submit`、`handle_menu_event`、`TopicSeen.handle`），`consume_events()` 的调用方不变。
- **转换**：SDK 给的是 v2 原始信封，`ws_intake.py` 的 `message_event`、`card_action_event`、`menu_event`、`read_event` 转成与 `events.py` 里各 `*_JQ` 同形的 dict，下游分不出来源。消息事件带 `REPLY_CONTEXT`（原始事件本来就有类型、根、父、提及）；文本消息的 `content` 是读得懂的文字（`@_user_N` 换成名字）；富文本（`post`）照 lark-cli 的样子渲染（标题一行，段内元素连写，`**粗**`、`*斜*`、`<u>`、`~~`、Markdown 链接、`@名字`、图片写成 Markdown 图片（文字 Image、地址是 image_key）、代码块、`---`、`:表情:`）；其他类型保留消息 API 的 JSON，`message_parts.py` 两种都认。在测试机器人上对照过：多行文字、@ 提及、图片、文件、引用回复、话题里的回复、两种富文本，SDK 和 lark-cli 两条路交给 `enrich_incoming_event` 后的模型文字逐字相同；卡片表单提交的 `form_value` 同形。
- **toast**：卡片回调的应答在同一帧里回 `{"toast": {"type": "info", "content": "收到"}}`（常量 `TOAST_TEXT`；点击的消费者还没接上时是 `HELD_TOAST_TEXT`，见下文启动时先连）。应答前只做解析和入队，点击在卡片的消费线程（`cards`）里走原来的 `CardLanes.submit`；SDK 的回调线程同时跑心跳，不做重活。转换失败时不回 toast。
- **队列与线程**：每个 key 一个有界队列（256），由该 key 自己的消费线程取（和 lark-cli 时一样逐个处理，慢消息不拖连接）。`Intake.start`（或第一个 `consume()`）起 `event-websocket` 线程，在线程里才导入 `lark_oapi`、取凭据（`feishu/sdk.py` 的 `client()`，只在内存）；断线重连由 SDK 自己做，客户端抛出（如连接数超限）时线程 20 秒内重来。Bridge 停止时 `stop_children` 关连接，只关一次（信号处理和 `main` 结束各调一次，第二次在已停的事件循环上会白等 2 秒，推迟进程退出和 Manager 起下一个）；停时还有收下没处理的点击或消息，日志记 `event websocket: stopping with events not handled <key>=<个数>`，它们留在盘上，下次启动先补处理（下一条）。
- **启动时先连**：`main` 在核对应用身份前先起连接线程（`start_intake(connect=False)`，即 `Intake.prepare`），让它趁 `init_target` 的飞书调用导入 `lark_oapi` 的连接模块（导入时用 `_skip_pkg_resources` 绕开 `pkg_resources` 扫描全部已装包），核对完再调 `start_intake` 放行连上，并最多等 `INTAKE_WAIT_SECONDS`（3 秒）连上再开始恢复（恢复占着 CPU 时连接线程排不上），比消费者早；消费者等[重启认领](#重启认领)做完、和后台线程一起起来。这段时间收到的事件在各自队列里等，按到达顺序处理；卡片点击当场回 `HELD_TOAST`（“收到，机器人刚重启，稍后处理”），不再因为没有连接被飞书拒掉、填的内容白丢。连上时还没有消费者，日志记 `event websocket connected; events wait for the start to finish`；`[event] ready` 仍在消费者接上时才写，所以部署脚本和 doctor 看到的就绪还是“开始处理”。lark-cli 收事件时不这样做，消费者照旧随后台线程起。收下后进程没做完启动就退出（紧接着又一次部署、崩溃），队列里的事件留在 `event-spool/`，再下一次启动补处理（见下面“收下就落盘”）。
- **收下就落盘，处理完才删**（`feishu/event_spool.py`）：飞书那边事件交到连接上就算送达（点击已经回了“收到”），处理却在之后、在各自的消费线程里；只放在内存里时，停止、重启或崩溃会把排着的丢掉（消息线程在一把被 NAS 挂住的读攥着的锁上等了十几分钟，期间的一次重启就丢了排在后面的消息）。现在消息、卡片点击、菜单点击收下时各记一个文件 `<state>/event-spool/<收到的毫秒>-<序号>-<类别>-<event_id 摘要>.json`（0700/0600，不写点击的回调 token），处理函数返回后删掉；点击交给卡片分道或控制器队列（`CardActionQueue`）时，由跑完它的那个线程删（`event_spool.hold`、`settling`），停止时被丢下没开始的点击（`CardLanes` 的 `items.clear()`、队列里剩下的）因此留着。已读回执不记。
  - **写盘不在 SDK 的线程上**：`on_payload` 只把“记下”“删掉”排进内存队列，由 `event-spool` 线程写；同一批里先记后删的不落盘。NAS 挂住时卡的是这个线程，回 toast 和心跳照常。
  - **停止**：`ws_intake.stop()` 每调一次（信号处理里一次、`main` 收尾一次），断开连接之后等排着的写和删做完，最多 `FLUSH_SECONDS`（2 秒），没有排着的就一点不等；做完记 `event spool: N events taken in and not handled are kept for the next start`，被盘拖住时记还剩几笔没写。消息线程卡在慢操作里、信号处理迟迟轮不到，或 15 秒后被 Manager `SIGKILL` 时，收下时就排上的写早已由 `event-spool` 线程做完，同样留到下次。
  - **下次启动**：`Intake.prepare` 起连接线程时也起 `event-spool` 线程，它先按文件名顺序读上次留下的（这时本进程还没写过），过了时限的删掉（消息 24 小时、卡片点击 10 分钟、菜单 2 分钟，`REPLAY_SECONDS`），读不了的和写到一半的（`.` 开头的临时文件）也删，其余按类别排好，并把它们的 `event_id` 记进去重表。各类事件的消费者在重启认领之后接上时，最多等它读完 `LOAD_SECONDS`（5 秒），先按到达顺序处理上次留下的，再处理这次收的；处理完照样删。日志：`event spool: what the last run took in and did not handle goes first: <key>=<个数>`、`event spool: dropped …`。
  - **不重复**：消息靠 `inbound-messages/` 的 `claim_once`，上次已认领（处理到一半被杀）的这次记 `duplicate message id=… skipped`，不再建任务；菜单点击靠 `app/panels/bot_menu.py` 按 `event_id` 的 `claim_once`；卡片点击再跑一次等于用户又点了一下，处理函数按卡和记录的状态判断（重复的提交、启动、重试本来就要挡）。上次已收下、这次飞书又推一遍的同一个 `event_id` 只处理一次。
  - **已知限制**：NAS 挂住时写不下去的，进程结束就没了（停止时日志写明还剩几笔）；处理到一半被杀的消息已经认领，不会重跑，只在日志里留 `duplicate … skipped`。lark-cli 收事件（默认）时什么都不记，行为和原来一样。
- **去重**：按 `event_id` 在内存里记最近 2048 个，重投或重连重发的不再处理（点击仍回 toast）；不改 `claim_once`。
- **健康**：每个已有消费者的 key 照旧一个 `ConsumerHealth`，连上时写 `[event] ready event_key=<key>`（`deploy_bridge.sh` 数的就是这行），断开记 `retrying/disconnected`，重连再写一遍。`feishu/connections.py` 的传输看门狗在这个模式下不看 lark-cli 总线，改报 SDK 连接状态（`receiving`/`disconnected`）；健康快照多一个 `event_transport: sdk`，`doctor` 据此看 Bridge 自己的消费者是否 ready，不因找不到总线报 degraded。
- **切回**：去掉变量重启即可，不留状态。已知限制：靠 `lark_oapi` 1.7.4 客户端的 `_conn` 判断是否连上；@ 提及的 `id` 对机器人是它的 open_id（lark-cli 给的是 app_id），判断是否提到本机器人用的 `Access.own_ids` 两个都认。

## 事件、执行过程与卡片

公开事件契约、执行过程与刷新、卡片控制器、动作表、客户端限制和添加一个卡片按钮，见[事件、执行过程与卡片](cards.md)。

## 补充投递

用户看到的见[补充当前任务](usage.md#补充当前任务)。`app/steer/steering.py` 的 `Steering.steer_stage(job)` 是对任务标志位的唯一解读：

| 阶段 | 含义 | 补充怎么走 |
| --- | --- | --- |
| `queued` | 已登记、没被 worker 取走 | 并入请求，同步改 `queued/` 副本 |
| `starting` | 已开始、还没有控制句柄 | 存为 `held`，能接收时送入一次 |
| `running` | 有句柄（任务进程里的任务在 Bridge 看来是 `RemoteControl`） | 立即 `control.steer` |
| `paused`、`ended` | 等回答；已取消或答案已定稿 | 拒绝 |

每条补充一个 `interaction-deliveries/` 记录，状态按 `core/deliveries.py` 的 `NEXT`：

```text
submitting → held, sent, read, refused, uncertain
held       → sent, read, refused, uncertain, withdrawn
uncertain  → sent, read, refused, uncertain
sent       → read
read、refused、withdrawn：终态
```

- `update_delivery` 在 `question` 锁内丢弃表外转换，所以并发的发送方之间只前进，回执卡也只前进。
- `deliver_steer` 写 `submitting` 再发：`SteerNotReady` → `held`，`SteerRefused` → `refused`（什么都没发出），其他异常 → `uncertain`（可能已送达，从不自动重发），成功 → `sent`。
- `held` 由持有任务控制权的进程保存，到 `running` 才发；经任务进程时 Bridge 限时等 ack，超时 `uncertain`。
- 排队卡上的补充发给排队时绑定的目标任务。声明 `steer_reads` 的后端（Claude、Codex、Antigravity）一轮结束时仍是 `sent` 的补充记 `target_ended`，回执写模型没有读到。
- 话题里任务在跑时发来的消息（`COVEY_TOPIC_STEER`，默认开，`core/deliveries.py` 的 `topic_steer`）：`BridgeApp.handle_event` 照常写历史、`enqueue_chat_job(steer=True)`；`reserve_submission` 在 `LOCK` 内绑定目标（`steer_target_job_id`，前面最近的那个），`steers_on_arrival` 判断要不要马上送：开关开着、后端声明 `steering`、不是管家一家（`Traits.lists_supplements`，管家走自己的 `Butler.supplement`）、目标已开始（在等回答、正在收尾或已经结束的也试，好在卡上说原因）。要送的这条不发排队卡（`publish_submission` 对 `steering` 不建卡，记 `card_missing`），出了 `topic_lock` 后 `Steering.steer_on_arrival` 走和点击一样的 `steer_queued_job`（`auto=True`）：同一个 `queued-steer-<消息 id>` 送达记录，回执 `receipt` 带 `auto`（`on_arrival`），`requeue` 带发送人。没发出（`SteerRefused`、目标在等回答或已结束）这条照旧排队，这时才发排队卡（`Steering._card_for_unsent`，卡上一行原因、状态行 `queued_line`），在做的那张任务卡的“最新补充”行写“没送到”（`note_unsent_request`）；可能已送达的照规则 6 不单独执行。消息处理是一条线程按收到的顺序做的，连着发的几条各自送、按顺序。送进去了（送达记录 `sent` 或 `read`）后 `acknowledge_arrival` 在用户那条消息上加 DONE 表情（`Messenger.react`，和管家的结束表情同一个接口），不再有回执卡：任务卡的“最新补充”行写“已补充”（`note_latest_request`）；等任务准备好才送的（`held`）挂 OneSecond，送进去后 `settle_steer` 摘掉它换成 DONE；没发出的、可能已送达的都不加，可能已送达的在话题里回一句（`_cardless_receipt`），表情发不出去只记日志。后来才发现没读到、没排上新一轮的，也回一句“这条补充没有送到”（没有卡可重画）。它在所有记录锁之外调用。
- 自动送进去的补充确定没被读到（`held` 后 `refused`，或 `target_ended`）时和管家的一样标记，只是标 `requeue_next`（`core/deliveries.py` 的 `marked`；老版本把每个 `requeue_auto` 都当管家的补充，回退到老版本时它们就只留回执上的“重新排队”）。`settle_steer`、`end_unread_steers` 里先标再画回执，由 `queue_lost` 经 `_queue_marked` 用 `_requeue` 排成新一轮：消息 id 是 `requeue-<token>`（原消息 id 已是那张排队卡的任务），上下文是话题的（`requeue_context`：topic.json 的 `root_id`，话题换了 Harness 就不排、回执留“重新排队”），只排一次（`requeue_state`）。任务进程只标记，结束后 `app/turns/detached.py` 的 `queue_lost` 排（开关开着时话题任务也排）；Bridge 不在时由下次启动的 `queue_stranded` 排：只读一遍记录，管家的交给管家所在的 Harness，话题的交给话题所在的 Harness。用户停止的一轮不自动排；可能已送达的不排。
- 排队卡的补充按钮写“现在补给 #N”（`cards/streaming.py` 的 `steer_label`，管家的分档卡照旧“补充”）；卡发出时 `StreamingReply.steer_label` 记下这个字样，任务开始后第一次写状态行时（`Cards._start_top` 的同一批，或单独写一次 `relabel_steer`）改回“补充”。
- 补充表单再次提交（同一张表单已有不是 `refused` 的记录）：不再发，回执卡照旧重画，另在话题里回一句已经送进这一轮、不用再提交（`STEER_AGAIN`，每张表单一个发送键，只发一次）：手机客户端曾在回执画好后 40 秒仍显示原表单。补充表单和回执上的按钮（`bridge_steer`、检查、撤回、打断）和停止一样按本进程登记的任务路由（`card_routing.py` 的 `LIVE_KINDS`），不读 `jobs/`；重新排队仍读记录。
- 回执卡的按钮由 `offers` 决定；“重新排队执行”每条只排一次（`requeue_state`、`requeued_job_id`）。
- 话题里同时有在跑和排队的任务时，管家转话（`topic_send`、`project_send`）和网页上说的话都交给在跑的那个（`app/runtime.py` 的 `supplement_target_of`：已开始的里最新的，没有才是排队的里最新的），回执写实际收到它的任务号；只有排队的任务时并进它的请求，回执写“并进排队中的任务 #N”（不能只交给排队的：在跑的那个会一条也收不到）。
- 没读到的补充（`app/steer/steer_interrupt.py`）：持有任务后端的进程（任务进程，或 Bridge 自己跑的任务）在补充 `sent` 后起一个 `steer-unread` 线程，送达后 `URGENT_SECONDS`（20 秒，`COVEY_STEER_URGENT_SECONDS`）和 `REPAINT_AT` 各看一次：还没读到就重画回执（“已等 N 秒”）；第一次看时补充是急的（`core/steer.py` 的 `is_urgent`），就调后端的 `stop_command`；不急的，模型正在等的命令只是在等测试、合入队列或 sleep（`waits_only`：模型照规则把本机测试放前台跑，不再轮询）时也停（`only=waits_only`，记 `interrupt_by: wait`），别的命令不试、回执照旧。点“马上读”（`bridge_steer_interrupt`，按 `job_id` 转给任务进程）走同一个 `interrupt`。每条补充只试一次（`interrupt_at`；没东西可停时清掉，可以再点），记录里留 `interrupt`（结果的话）和 `interrupted`（停掉的命令）。
- `stop_command`（运行句柄的可选方法，`provides` 里的 `stop_command`，本机的 Claude 和 Antigravity）：从事件里取主任务正在等的前台 Bash 调用（不含后台命令和子任务的命令），在 Claude CLI 的子进程里按命令行找到它的 shell（`backends/claude/command_stop.py`），先送一条说明（为什么命令被停）再停它的进程组（SIGTERM，2 秒后 SIGKILL，pidfd 防 PID 复用）。`core/steer.py` 的 `keeps_running` 列的命令（推送、部署、发布、安装、远程拷贝、改服务、删除和移动）从不停。Antigravity 的 `AgyControl.stop_command` 不找 shell：agy 的补充先暂存，在跑的步骤（适配器报 `step_started`/`step_done`，带 shell 工具的命令）结束后才 SIGINT 重开（没有步骤在跑时立即）；停命令就是不等步骤结束，说明排在暂存的补充前面进下一个进程的消息（`docs/harnesses.md` 的 agy 补充）。
- 管家的补充没有回执卡：确定没读到的（`refused`，或 `target_ended`）标 `requeue_auto`，由 Bridge 用同一个 `_requeue` 以用户消息的 id 排成新一轮，同样只排一次（[butler.md](butler.md) 收尾时发来的消息）。
- 管家的补充只进用户自己的话起的那一轮（`app/butler/butler.py` 的 `supplement`、`joins`）：轮次来源的 `joinable` 为否的（`handover` 转交管家、`wake`、`answer_for`、协作的两种）不收顶层没引用它的用户消息，在跑和排着没开跑（并进请求）都一样；引用了它的消息（转交那条“↪ T12 转给管家”或它的任务卡）照旧并进。多路并行关着时这条消息进最新的一轮用户自己的（转交轮排在用户那一轮后面时进用户那一轮），没有就排成自己的一轮。多路并行开着时路由的规则 6 到 9（含小模型）只看 `joinable` 的任务（`core/track_route.py` 的 `LiveJob.joins`），一个都没有就直接开新一路（`why=unjoined`，不问小模型）。
- 路由和提交之间的竞态：路由按消息到达时在跑的任务定去向，之后才下载附件、写历史、提交，中间能隔几秒。路由时一个在跑的都没有（走原来的路）、提交时却有了（别的线程刚排上的转交轮、作答续接、网页的话），这条消息另起一路（`Butler.handle_event` 传给 `supplement` 的 `late`，即 `Tracks.fresh`），不当那一轮的补充；路由选了空着的一路、提交前被别的轮占了（`Tracks.start`），也重新挑一路，不排在它后面。
- 第四条出路（WAVE12 W2-B）：转进话题在跑那一轮的话——管家的 `topic_send`、`project_send`，负责人的 `project_topic_send`，撤回编辑送的补充——也没有回执卡，送达记录的 `requeue` 带 `topic: true`（`core/deliveries.py` 的 `handed`），以及下一轮的说明、标题和来源（`source`：`relay`/`lead`，W1-B 盖的章）。确定没读到（`target_ended`，或晚到的 `refused`）时标 `requeue_next`，和自动送进去的话题消息一样排进那个话题（`in_topic`；负责人话题没有根消息，用 `address` 里的 `project-lead-<id>` 别名），新一轮带原来的来源，不当用户的话；排之前话题在等用户答题就交给 `hold`（`app/app.py` 的 `workspace_command`，`note_only`）暂存，记 `requeue_state` 为 `held`，不开新一轮、不冒答。用户停掉的一轮不排，在话题串里说一行（`tell_topic_lost`），可能已送达的（`uncertain`）也只说一行；没有 `requeue` 的旧记录同样只说一行。Bridge 自己发的提醒（记录带 `internal: true`）既不排也不说。任务进程只标记，Bridge 在它结束后或下次启动时排，不受 `COVEY_TOPIC_STEER` 影响（关着时只不排自动送进去的话题消息）。

## 引用卡片接着说的表情

用户看到的见[使用参考 · 引用卡片接着说](reference.md#引用卡片接着说)。在顶层引用一张直达话题的卡（`core/topics.py` 的 `route_message` 记的 `routes_to`，或话题记过的卡）说话时，`context_for_topic` 把消息交给那个话题，回复进话题的串（`reply_to_message_id` 是话题的根），这条消息下面没有卡。`app/butler_reactions.py` 的 `top_message(ctx, event)` 认出它：`om_` 开头；`reply_to_message_id` 非空且不是它自己；不在话题串里（没有 `thread_id`，或有 `thread_id` 而 `root_id` 不是话题的根：在别的串里引用）；不是管家一家（`Traits.top_level`，它们归 `placement.marked`），也不是代答话题。只在 `BridgeApp.handle_event` 里、`supplement` 为空（话题自己的消息）时算，代答、管家转话、网页的消息不经过它。飞书发来的话题串里的消息都带 `thread_id`，没有 `root_id` 的串里消息也当作在话题串里。

- **记在哪**：`BridgeReplyJob.top_message`（声明的状态，handoff 的 `extras` 里非空才写），任务记录里非空才写 `top_message`，`job_from_record` 和 `requeue` 读回。老版本的任务进程把它当未知 extras 忽略，老记录没有它，都当没有，什么都不加。回退到老版本时，新版本排了队还没开跑的任务由老版本接着跑，表情停在 OneSecond 或 OnIt；新版本的任务进程被老 Bridge 接管时照常收尾。
- **入队**（`Submission.publish_submission` → `top_queued`）：马上能开工挂 OnIt；前面有本话题的任务或名额满了挂 OneSecond，在任务的 `execution_lock` 里看过 `execution_started` 才挂（交给任务进程、worker 开跑拿的是同一把锁：开跑前挂上的由 `begin` 摘掉，已经开跑的改挂 OnIt）。要自动补充给在跑任务的（`plan["steer"]`）入队时不挂。
- **开跑和结束**：`worker` 调的 `begin` 见到 `top_message` 就查一次机器人挂的 OneSecond，查到就摘掉、挂 OnIt（和多路并行的开关无关）；`butler_reply.react_end` 对它和管家一样调 `finish`，`routed` 恒为假，所以只会是 DONE、CrossMark 或不留。
- **补充**（`Steering.steer_queued_job`，自动的和点“现在补给”都走这里）：送进去后 `top_steered`：`sent`、`read` 挂 DONE（点击的先摘 OneSecond），`held` 挂 OneSecond，`uncertain` 不挂。自动的没送进去（`steer_on_arrival` 返回假）由 `enqueue_chat_job` 补一次 `top_queued(waits=True)`；`acknowledge_arrival` 对这类消息不再挂 DONE。送达记录的 `requeue` 记下 `top`：`settle_steer`（`held` 之后的去向）先 `top_settled`（摘 OneSecond，送进去了挂 DONE）再 `requeue_lost`；`watch_steer` 等到晚来的确认也挂 DONE；`_requeue` 排成的新一轮带上 `top`，并摘掉先前的 DONE。
- **回答**（引用问题卡的副本打字作答）：`interactive_command(top=)` → `submit_answer(top=)`。交给在跑任务的（包括转给任务进程的）`top_took` 挂 DONE；排成续接的，续接任务带 `top`；几道题时 `hold_note(top=)` 在暂存记录里记 `"top": true` 并挂 OneSecond，`settle_notes` 带走时换成 DONE，撤回时摘掉，留作下一轮的 `note-` 任务带 `top`；被拒的（结果或问题卡没送达、`ValueError`）`top_refused` 挂 CrossMark，原因照旧回在话题串里。
- **停止和恢复**：排队时停止或撤回，`unqueue` 摘 OneSecond 和 OnIt；`show_recovery_card` 和 `report_unfinished`（带原生问题直接返回的那条路也算）调 `TaskControls.top_stopped`：摘 OneSecond 和 OnIt，记录是 `failed`（开跑前就失败）时再挂 CrossMark；`requeue`（检查并继续、自动重试、换旧模型重试）先摘 DONE 和 CrossMark，再挂 OnIt。
- 摘表情都先用 `Messenger.reaction_ids` 列出再删（`clear`、`take_off`），不为拿 id 先加一个；只有结束时的 `finish` 沿用管家的做法。失败只记日志；都不持记录锁（规则 1、2），挂 OneSecond 那一次持的是任务自己的 `execution_lock`。

## 问题与回答

### 什么时候问

每一轮的执行约定（`core/checkpoint.py` 的 `CHECKPOINT_RULES`）里有两条管模型问不问：

- `ASK_RULE`：部署上线和发布、删除和其他撤不回的操作、花钱、对外发送、占机器（`ASK_KINDS`，简称 `ASK_SHORT`）照常问，用户这一轮明说要自己定的也问；其余能撤回、有明确推荐的不问，按推荐做；其中影响外部行为、默认值，或在几种合理方向间做了取舍的，说明改动时顺带写一句选了哪个、怎么改回（有开关、配置项、提交号就写那个），命名、代码组织、执行顺序不写，也不单起一节交代替用户选了什么（`LOW_TIER_TAIL`）；结尾不追加“要不要再做 X”。要问的留到最后合成一次问，不在半路停下来等。问题卡、Claude 的 `AskUserQuestion`、Codex 的 `request_user_input` 都照这条。
- `PLAN_RULE`：用户要方案、设计、提案时，先交完整方案（推荐做法写全，缺的信息按假设写并标出），待定项列在方案后面，不先发问题卡问细节；待定项里有照常要问的那几类才进 `questions`。

回复怎么写在同一轮的约束里（`app/prompts.py` 的 `WRITING_RULES`，四条，全员默认）：第一句写结论或要用户定的事；按手机上读来排，短列表、关键判断加粗；明细放本地报告或收进 `<details>`，正文只留影响判断的；用同事之间的日常说法。一条多长、加粗几句、表格几列这类硬数字由代码检查（`core/reply_check.py`），不写进规则；管家和只读的负责人拿的是不提本地报告和提交说明的那一版（`writing_rules(topic=False)`）。不列禁用词，规则正文里也不留“收口、闭环、口径”这类会被模型复读的词；超过 1200 字的回复（代码、diff 和报错除外）投递前由辅助模型压成一屏简版（`app/turns/reply_polish.py`）：一句加粗结论、三到五条短列表、下一步或待你定的事，表格、清单、逐项细节和 `<details>` 都留在完整原稿里；字数按原稿长短给目标（400、550、700 字，`core/reply_check.py` 的 `plain_budget`），校验允许多三成、最多 900 字、长原稿不过六成，数字、百分比、分数、提交号和题号必须出自原稿，结论里的关键数字、至少一个提交号和题号要留住，不过就重试一次，再不过发原稿。精修过的回复分两路：飞书发简版，末尾一行灰字链到这个话题在网页上的对话（没配网页地址时只说原稿留在这一轮的产物里，不写文件名）；话题历史里那一行存完整原稿，简版放在旁边的 `plain_body`，网页两份都拿到（[数据约定 v97](web.md#数据约定-v97改写过的长回复两个版本都给网页)）。

管家和负责人派活时不用自己写“别发问题卡”：开话题的工具说明（`core/butler_tool_specs.py` 的 `ASK_NOTE`，在 `topic_start`、`topic_fork`、`project_topic_start` 的 `prompt` 上）和负责人规则都告诉它话题自己知道什么时候问；负责人交给话题的 Bridge 说明（`app/butler/butler_handoff.py` 的 `lead_note`）只点 `ASK_SHORT` 照常问。Bridge 不替模型答题，卡片也没有默认答案：这只是模型问不问的规则。问得多不多用 `scripts/question_stats.py` 比，见[运维 · 问题卡问得多不多](operations.md#问题卡问得多不多)。

**回复里留给用户定的事**：模型有时不写 `questions`，只在回复结尾写“你定了我再开工”“定下来我就改”“告诉我选哪套”。这样一轮按做完收尾，不出问题卡、看板不算等你，用户就漏看了。规则这头，`LOW_TIER_TAIL` 不许在正文里留“你定”，“要用户决策时”一条写明这类事都算、要进 `questions`；Bridge 这头兜底：话题的一轮正常结束、检查点不问、也没有还开着的原生问题时，`app/turns/runs.py` 的 `_leave_checkpoint_question` 用 `core/turn_words.py` 的 `left_to_owner` 读回复最后两段，找到这样一句，就用 `core/checkpoint.py` 的 `ask_from_reply` 把检查点改成问这句（一道自由回答题，题头 `REPLY_ASK_HEADER`，背景一行 `REPLY_ASK_CONTEXT` 说明是补的），之后照检查点问题登记、发卡、等你。只认明说要用户定、定了才往下做的句子；代码、引号和括号里的不算，说没有要定的事、以后再请你定的也不算（规则和真实回复的例子在 `left_to_owner` 上面和 `tests/test_questions.py` 的 `ReplyLeftToOwnerTest`）。管家和负责人的轮（`Runs.slim`）、代答话题不补。

### 记录与状态

用户看到的见[回答模型的问题](usage.md#回答模型的问题)。`questions/<token>.json`，token 是 `sha256(任务消息ID-request_id)` 的前 16 位。`core/statuses.py` 的 `QUESTION_TRANSITIONS`：

```text
pending    → submitting, cancelled, superseded, set_aside
submitting → answered, uncertain, cancelled
answered   → uncertain
uncertain  → pending, answered, cancelled
set_aside  → pending, answered, cancelled
cancelled、superseded：终态
```

改动都走 `core/store.py` 的 `update_question`（`question` 锁内核对 `expected`，表外转换抛 `ValueError`）。组件：门面 `app/questions/questions.py` 的 `Questions`，原生问题 `app/questions/native_questions.py`，检查点问题 `app/questions/checkpoint_questions.py`，卡片 `app/questions/question_display.py`，表单到回答 `app/answers.py`，暂存消息 `app/questions/held_notes.py`。

| 种类 | 后端 | 怎么交回答 |
| --- | --- | --- |
| 实时问题 | `LIVE_QUESTIONS` | 答案作为工具结果交回仍开着的回合：`control_lock` 内核对证明，写 `awaiting_ack` 再 `control.answer`；原执行进程不在了就不能提交 |
| 暂停问题 | `PAUSED_QUESTIONS` | `wait_for_answer` 中断回合，会话保护保持阻断；续答任务开始前核对正文已送达、回答没被消费过，写 `native_answer_once` 再续接 |
| 检查点问题 | 任何后端 | 本轮正常完成、检查点 `requires_user` 为真且有可问的（`question` 或 `questions`，`core/checkpoint.py` 的 `needs_owner`）、没有未答完的原生问题时登记；正文送达后才展示控件，任务转 `waiting_user` |

- 检查点问题登记前先归一化（`core/checkpoint.py` 的 `normalize_questions`，`runs._leave_checkpoint_question`、`CheckpointQuestions.defer`、重投三处共用）：数字或缺的 `id` 补成字符串、重复的加后缀，字符串题面、空题面用 `header`，字符串选项、`text`/`title` 当 `label`，`multiSelect`/`multi_select` 当 `multiple`，要密钥的题（`isSecret`）丢掉，其余字段原样保留；写对的原样不动。没有 `questions` 时用 `question` 出一道自由回答题；一题都不剩才算登记失败。`requires_user` 为真却什么都没问的不等用户（日志一行）。登记失败记 `checkpoint_question_tries`，重投时第二次还失败就不再等（`checkpoint_question_stopped`、检查点 `release_user_wait`），把问题用文字发到话题，直接回复即可，话题的下一句照常排成新的一轮（`Redelivery.stop_question_wait`）。
- 正文没送达时不展示控件、不接受回答。只有一个待答问题且只有一题时话题消息就是回答，否则存为暂存消息，回答真正发送时才取走（`claim_held`），只发一次或不发。
- 提交在锁内转 `submitting` 并存答案，锁外发送，异常转 `uncertain`；“核查已保存回答”用保存的答案重交。原任务已结束时 `enqueue_continuation` 建续答任务（`after_ack` 后续）。点卡片提交的，回执后问题卡马上在另一条后续道（`paint_later`，`beside`）按记录重画成“已保存，正在发送”，不等续答任务入队（入队前要把等回答的那一轮改成已续接，网络盘忙时这一步卡过 33 秒），入队后再画成已回答；网页答题和文字回答照旧只在续答任务入队后画一次。
- 选没选推荐（`COVEY_TOPIC_FIRST` 开着才记，关着时问题记录和原来一样）：同一次转 `submitting` 的写里，每道单选题（不是 `multiple`）恰好一个选项的 `label` 带“（推荐）”（或 `(Recommended)`，`app/answers.py` 的 `RECOMMENDED_MARK`）、回答正好是它的一个选项时，记进 `chose_recommended`：`{题目 id: 选的是不是推荐项}`（`chose_recommended`）。没有推荐项、标了两个、多选、自由填写或填的字不是选项、不回答此题、问题反馈的不记；一题都不算时没有这个字段。负责人替答的（`answer_by.party` 是 `lead`，`project_answer`）不记；网页、话题消息、管家代答都走 `submit_answer`，照记。`answers` 不变，读问题记录的地方都不读它（旧版本读到也不出错），留给统计用户改主意的比例。
- 收起旧问题（`fold_older_questions`，只在 Bridge 做）：较新的问题卡显示后，更早的仍是 `pending` 的问题转 `superseded`，卡整卡重画成收起样式；来源任务还在的不收。等它的暂存消息改等新问题（`HeldNotes.wait_instead`）。
- 停止任务时本任务的待答问题转 `cancelled`。启动时 `recover_question_delivery` 把 `submitting`、`awaiting_ack` 记 `uncertain` 等用户核查，不自动重发。
- 提交回答是表单唯一的发送按钮（只发补充说明、先问一句已并进来）：`interaction_action` 先过 `app/answers.py` 的 `with_note`，写了补充说明时没答的题记为“不回答此题”，只写补充说明就是每题都不答（`answer_message` 用 `UNANSWERED_NOTE` 做标题，告诉模型这可能是反馈、疑问或新要求）；没写补充说明时 `form_answers` 照旧要每题都处理。交不了（`AnswerIncomplete`）时 `refuse_on_card` 把点的那张卡（话题里的卡或顶层副本）原地重画，原因写在表单下，这次点击带的字段放进不存盘的 `draft`，重画时填回输入框和下拉框，打的字不丢；任务卡上的表单不单独重画，退回话题里的小卡（`show_answer_notice`）。旧卡上的只发补充说明（`bridge_question_skip`）和先问一句（`bridge_question_ask`）都走 `skip_all`：选了什么都不算，只发补充说明，补充说明是空的就在卡上拒绝并重画成新样子。
- 不处理（`bridge_question_set_aside`，`Questions.set_aside`）：只在 `aside_offered` 为真的表单上（话题的问题，不是 `native_live_question`、`native_paused_question` 那种只等这一个回答的会话），和提交回答并排、一样宽的按钮。卡锁内 `pending → set_aside`，存下每题“不回答此题”的答案（`set_aside_answers`，即只写补充说明却没写补充说明）、`response_kind: set_aside`，什么都不发。读 `pending` 的地方（等我的 `asks`、`pending_questions`、话题消息当回答、暂存消息、收起旧问题、每日维护）自然都不再算它；网页把只剩它的 `waiting_user` 任务读成结束了的一轮（`core/board_read.py` 的 `set_aside`）。撤销（`bridge_question_restore`，`restore`）`set_aside → pending`，去掉存的答案和时刻。话题下一轮（`publish_submission` 里的 `acknowledge_waiting_answer` 先调 `take_set_aside`，话题锁内、只改记录）把它转 `answered`（`continuation_job_id` 是这一轮），请求前面加 `set_aside_message`，暂存消息照回答的样子 `claim_held` 一起带上，卡和暂存消息卡另起线程重画。`retire_open_questions` 连它一起作废。
- 还有 N 件等你：用户自己答完一组题（`answered`，`response_kind` 不是反馈）或点了不处理（`set_aside`）后，`QuestionDisplay.paint` 在问题卡所在的私聊（或个人群）算一次 `overview.waiting_count`（`board_read.waits` 的 `count`，看板和手上的事数的同一个数）；不是 0 就把 `others_waiting`（不存盘）放进画卡的记录，`question_card` 在已答的卡下加一行灰字，有看板（`app_manifest.board`）时旁边「去看板」（`bridge_board_open`，`Digest.claim`：发一张新的看板卡）。点击重画（`clicked_card`、`copy_card`）不算这个数，那一次画出来的卡没有这行。
- 样张（[UI 规范 · 改外观先选样张](ui.md#12-改外观先选样张)）：检查点问题的选项带 `sample`（卡片 JSON 文件的绝对路径）时，`CheckpointQuestions.defer` 用 `core/ui_samples.py` 的 `carry` 读一次文件，把清成点不动的元素存进问题记录代替路径；`question_card` 在第一道题上方画出各版，答完就不画。带样张的问题不放在任务卡上（`deliver` 单独发卡），专项的话题问的不交负责人（`core/project_gates.py` 的 `SAMPLE`）。
- 一张卡放得下（`cards/question_cards.py` 的 `fitted`）：CardKit 一张卡最多 200 个带 tag 的节点（`plain_text` 也算，超了报 300305）、约 30 KB，问题卡按 195 个、29 KB 留余量，量的是发出去的整张卡：顶层副本的头像行、用户的话、这一轮输出和产物（`mirror_fit` 的 `outer`）跟表单一起算。放不下时一级一级少画：副本先把输出拆到前面单独的卡上（`mirror` 看 `Fit.whole`），再从最后一版往前不画样张本体（副本上不画的那版话题里的卡画了，就写“话题里的问题卡上有”），再把所有样张并成一行灰字加选项列表，再把每题的题目、背景、选项说明合成一段、去掉“怎么回答”的折叠，再去掉有选项的题的回答框，最后只列题目、留补充说明和提交回答（`BRIEF`：把回答写进补充说明提交，或到网页工作台逐题答；管家自己的题不提网页）。重画（已答、拒绝、产物刷新）走同一套。
- 卡没建成或没发出去（`feishu/messenger.py` 的 `publish_card`）：原地发一行字代替，写清哪个话题（T 号和标题，读不到就写读不到）、什么卡、为什么（`feishu/transport.py` 的 `reason`：300305 超 200 个组件、200860 超大小、230028 安全审核，其余按失败类别，未知的码带飞书原话的前 60 个字）、去哪接着做（调用方给的 `CardAbout.where`，问题卡是“在话题里回复作答，或到网页工作台答题”，副本是“到 T12 里的问题卡作答”），同一张卡只说一次（键不变）。顶层副本失败而这一轮的“等你”回带随后就发（`after_turn` 的布局有 `conclusion` 或 `stop`）时不另说，回带卡写了去哪答；自己会回一句的调用方（暂存卡、回答提示）传 `quiet`。
- 卡改不动（`feishu/messenger.py` 的 `patch_or_tell`）：整理专项、批量换配置、飞书应用待补、网页登录确认等卡整卡替换失败时，在卡下回一行说哪张卡没更新、为什么，同一张卡只说一次；超过飞书硬上限的卡在发送层就不发（`core/card_limits.py` 的 `check`，见 [cards.md](cards.md#卡片发不出去时)）。
- 先问一句现在只在代发草稿卡上（[代答 · 代发](proxy.md#代发)）：`Questions.queue_ask` 把 `ask_message` 写进历史，`enqueue_chat_job(steer=True)` 排成消息 id 为 `ask-…` 的一轮；`acknowledge_waiting_answer` 见到 `ask-` 不动在等回答的任务。问题卡上的先问一句已去掉，旧记录里留下的 `asked_first` 不再读。

## 撤回与编辑

用户撤回或编辑了已经发出的消息时，Bridge 跟着改（`app/steer/source_watch.py`，`COVEY_SOURCE_WATCH=0` 关掉）。lark-cli 的事件总线既没有撤回事件也没有编辑事件，但消息读回来带着两个标记：撤回后 `deleted` 为真，编辑后 `updated` 为真、`update_time` 变新。所以靠读回。

- **登记**：`BridgeApp.handle_event` 把用户的一条消息变成任务或补充之后，记进 `Runtime.sources`（`core/source_book.py`），同时写进 `<state>/source-book.json`（`update_json`，锁内只写文件；开关关着不读不写）。每条带 `kind`：`task`（自己成了任务）、`steer`（补充）、`answer`（被当成对等着的问题的回答）、`held`（暂存，`app/questions/held_notes.py`）；后两种由 `app/clicks/interaction.py` 登记（`source_watch.note_kind`）。只认用户（`Access.is_owner`）和 `om_` 开头的消息 ID（网页上发来的不算）；补充要能找到它进了哪个在跑的任务（那个任务的补充记录 `interaction-deliveries/`）。任务进程里不登记。
- **读回**：后台线程 `source-watch` 每 `WATCH_SECONDS`（15 秒）读一遍登记的消息（`GET /open-apis/im/v1/messages/<id>`，锁外）。任务还活着就一直读，结束后再读 `GRACE_SECONDS`（10 分钟），超过一天的不再读（`MAX_AGE_SECONDS`），最多同时登记 200 条。启动后先读回文件，重启前登记的消息接着读。读失败下一轮再读；读回说消息已撤回（`deleted`，或接口拒绝时报 230011）就按撤回处理。
- **撤回**：
  - 消息自己的任务还在排队：取消，不执行；在跑：像点了停止一样停下（`app/project/project_clicks.py` 的 `stop_task`，任务进程活着时转给它）。停止带 `by: recall`（`core/jobs.py` 的 `RECALLED`），记录的 `cancel_requested_by` 是 `recall`，卡上写“原消息已撤回”，不回文字（那条消息已经没了，回不了）。
  - 是一条补充：再给那个任务送一条补充，说用户撤回了它、不要再按它做。
  - 不管任务结没结束：这一轮记下的记忆（回答卡上的“记下了”，同“不对”）和知识条目（`by=topic`、`source.job_key` 是它）作废；管家这一轮开的、分叉的、交过活的话题（`core/butler_opened.py`）各在话题串里收到一张小卡“来源消息已撤回”，话题还有排队或在跑的任务时带一个停止按钮（就是任务卡的 `bridge_job_stop`，带 `by: recall`）。话题不自动停（用户定的）。答案已经发出的不撤回。小卡记进话题的别名（点停止不用再读消息）；带停止的还记进 `<state>/source-notes.json`，它点名的任务结束（停了或做完）后，下一轮读回时按当时的样子原地重画（`settle_notes`，`Messenger.patch_card`）：话题还有在做的任务就换成停那个，没有了就只剩一行“话题里没有在做的任务”并忘掉它；重画没成功的下一轮再试，最多 3 次。
  - 沿派发链走到下游：管家把用户原话转交话题时，那一轮的轮次来源是 `relay`，`origin.message_id` 是用户这条消息（`core/turn_source.py` 的 `downstream` 列在跑的、`finished_downstream` 列已结束的）。撤回时这些任务所在的话题也各收到那张小卡（在跑的带停止，不自动停）。负责人派给成员话题的活（`lead`）来源里没有用户的消息 ID，链到负责人为止：成员话题由负责人决定，不越过它去动。
  - 被当成回答的消息撤回：话题里说一行“已作为回答提交，撤回不影响它”，什么都不改；暂存的消息撤回：像它卡上的“撤回”一样撤掉（已随回答带走的，同样说一行）。
- **编辑**：读回的正文和原来的不一样才算编辑（`same_words`，空白不计）。只看 `updated` 和 `update_time` 不够：消息下面开了话题串（管家把话题挂在用户那条消息下）时，飞书也把它标成更新过、更新时间变新，正文一字没改。真编辑时，改后的全文作为一条补充交给这条消息的任务（`Steering.deliver_steer`，补充 ID 是 `edit-<消息>-<update_time>`，同一次编辑只送一次）：排队中的并入它的请求，在跑的读到它的下一步（补充带 `requeue`，没读到时由 `app/steer/steering.py` 重新排队）。任务已结束、在等回答，或后端不收补充时，在话题串里（管家的私聊在聊天区）发一句“你改了这条消息……这一轮是按改之前的内容做的，没有重做”，不自动再跑。沿派发链的下游同样：在跑的收到补充，已结束的在各自话题串里说一行。
- **被引用的消息**（`feishu/forward.py`）：回复一条已撤回的消息时，上下文写“已被发送者撤回”、不带它剩下的占位正文；编辑过的写“发出后编辑过”，正文是改后的。
- **重启不重发**：做过的动作（撤回的小卡、编辑的补充或一行说明）先记进登记条目的 `acted`，再去做；重启后重放核对，记过的不再发（规则 6：宁可漏一次不发两次）。
- **限制**：还在等启动卡（`waiting_workspace`）的任务、管家已经交给话题的任务说明、管家会话里的原文都不跟着改；编辑后的消息只取文字，新加的图片和文件不带。

## 结果授权与投递

公开回复、执行结果和续接权限是三个独立的事实：

- **公开回复**：`core/result.py` 的 `VerifiedRootReply`，只能由后端的完成检查构造；`fingerprint` 是全部字段的 SHA-256。只存本地，不代表允许发送。
- **执行结果**：`ExecutionOutcome`。`delivery_authorized` 要求身份、清理、保护都已确认；`resume_allowed` 只在 completed 且可投递时为真。
- **续接权限**：原生会话保护（`core/session_guard.py`）。后端一报告 SID 就建 active 记录；允许续接时删记录，否则标 `blocked`。

一轮的顺序（`app/turns/worker.py`，结算在 `app/turns/turn_settle.py` 的 `settle_turn`）：

1. 每次运行一个新的 `bridge_run_id`，后端报告的每个原生 SID 立即 `claim_native_session`。
2. 后端经 `verified_reply` 把候选存到 `verified-results/`，scope 是 backend、run_id、任务键、任务号、chat、topic、workdir；作废时代际加一。
3. 后端返回后：有 public_reply 没有 outcome 算错误；用户已停止时记 cancelled；多个根 SID 时禁止续接。
4. 先以不释放的方式结束会话保护，再 `authorize_verified_reply`（`core/saved_results.py`）：锁内核对 scope、代际和指纹，写 `authorized`；任务记录写 `outbox_state=pending`。
5. 授权且允许续接才释放保护并写会话指针。
6. 已授权的回复单独发送，幂等键 `<前缀>-verified-result-<任务键>-<指纹>`，首发和重投同一个键、同一种方式。

### 问题卡退回

普通话题一轮留下的问题卡，发给用户之前先过 `core/question_gate.py` 的 `check`：卡里有任何一题属于五类高危（部署、删除、花钱、对外发送、占机器，按 `core/ask_kinds.py` 的字面和 `kind` 判，宁多不少）或用户明说要他定（`owner_asked`）时原样发；只看 `kind` 为 `other` 的单选题。推荐项认标签末的“（推荐）”或选项上的 `"recommended": true`（`core/look.py` 的 `is_recommended`，和忙碌托管挑推荐项同一个判法）；没有推荐项的题不按缺代价退（Harness 自带的表单本来就没有推荐项可标）。两种能确定的缺项退回这一轮补一次：推荐项的 `description` 空着、只有几个字，或一个讲后果的短语都没有（`CONSEQUENCE`，不拿“会”“省”这种单字当后果，免得“会话”“省份”混过去），算没写不选它的代价（`COST`）；这一轮开了新会话、用户明说要方案（`PLAN_ASKED`；说了方案已定、只是小改或方案已附的不算，`PLAN_SKIPPED`），回复却没给方案（`PLAN`）。有没有方案看回复里讲没讲推荐做法、依据、代价和风险、备选这四样（讲到三样算给了，或写明方案放在哪个文件），不看字数：精炼的方案几十个字也算，同一句话重复几百字不算。每个任务只退一次，退回后照样不合格的原样发。

- **检查点里的卡**（三家 Harness 都走这条，`app/turns/question_bounce.py`）：`Runs._run` 在第一次运行之后、登记问题之前判；要退回就在同一个任务里、同一个原生会话上再跑一次后端，消息是 `Bounce.prompt`（`[Bridge 退回问题卡]` 开头），规则和第一次一样，执行过程里记一行机器人说明。第二次运行接着用同一个 `bridge_run_id`，从保存回复的当前代际起算（`core/reply_state.py` 的 `START_GENERATION`，两家回复状态类都读它），开头的作废通知先压着（`HeldReplies`），等它拿出第一条回复才补发作废再存这条：所以第二次运行出错、被停或一句没回时，第一次的回复仍是这个任务的候选，照常授权，检查点也恢复成第一次留下的样子、登记第一张卡；拿出完整回复时就用它和它改过的卡。第二次运行的回复不是第一次那个会话的（续接不上、开了新会话的 Harness），或后端不按起始代际起算时，它的回复被拒、第一次的回复留下，第二次认领的新会话照区域 400 重试的做法放掉。留下第一次回复时，只有第二次运行确认了身份和清理、又没被停，会话才留给下一轮续接，否则和别的没清理干净的运行一样，下一轮开新会话（被停的这一轮也不登记问题卡）。第二次运行的 `prompt_read` 不记，↩️ 回退仍从第一次的消息切；设备话题按此刻的检查点重新下种子。回执记在任务记录的 `question_bounce`（`reasons`，`how`：`replaced`、`kept`、`failed`、`skipped`）。
- **原生提问**（Claude Code 的 AskUserQuestion 这类能在本轮拒答的 Harness，`app/questions/question_dedup.py` 的 `in_turn`）：`NativeQuestions.sent_back` 在登记之前拒答一次，让它用同一个提问工具重新问（因为没给方案退回的，先把方案写进这一轮的回复再问），`how` 记 `refused`；和去重一样先把这次拒答记进任务记录（带请求号）再拒，同一事件重放时不再登记也不再拒。管家和负责人的不退。
- **负责人的 `project_ask`**：只查推荐项没写代价，不查方案，工具直接回“没有记下问题”和该怎么改，同一轮第二次照记（`app/project/project_tools.py`）。

### 各后端的结果边界

什么算本轮的结果写在 [Harness 说明](harnesses.md)各节。根任务结束后等子任务和清理的期限由 `core/completion.py` 的 `CompletionBudget` 算。

### 投递、重投与 outbox

- **答案卡**：首发（`TurnDelivery.send`）和重投（`app/turns/redelivery.py`）都经 `app/turns/saved_send.py` 发同一张卡：同一个键、同一个位置（放置表的 `answer`），卡上有同样的产物、输入/输出两行和头像行（说话人）或状态行，所以重试时 argv 不变、飞书按 uuid 去重。首发在发之前把要发的卡记进 `answer-cards/<任务键>.json` 的 `outgoing`（锁内只写文件），重投按同一键取出原样再发（同一个键不配别的内容，否则回执按 `idempotency_conflict` 拦下），发出后再按上传状态改产物（`refresh_answer_cards`）。几处刷新会同时跑（上传结束、回带、重投），各自按读到的上传状态画、在锁外改卡（规则 1），先读到“上传中”的那次可能晚到、把已经画成“上传完成”的卡改回去；所以每次改完卡再读一遍上传状态，变了就按新的状态把这几张卡都再改一遍（`REFRESH_ROUNDS`），卡上最后写的总是最新的状态。回复正文里指向本机文件的链接（`file://`、绝对或相对路径，以及正文里裸写的 `file://` 地址）卡片和网页都打不开，画卡（`cards/review.py` 的 `reply_body`，以及所有卡片的 Markdown 元素 `cards/elements.py` 的 `md`：问题卡、回带、专项卡里模型写的字也一样）、Markdown 消息（`optimize_markdown`）、回复的展示稿（`app/turns/turn_delivery.py` 的 `texts`，纯文字渠道也用它）和网页（`app/web/web_collect.py` 的 `owner_turn`）都改成它的文字、文件名写成代码（`core/text.py` 的 `local_links`），保存的原文不改，要点的是产物面板里的云空间链接。后缀恰好也是顶级域名的裸文件名（`raw-reply.md`、`reply_polish.py`，以及 `.sh` 脚本），飞书客户端会画成指向 `http://<文件名>` 的链接，行内代码里也会：回复正文上卡（`cards/review.py` 的 `reply_body`，答案卡、回带卡、问题卡副本都经它）、任务卡上的结果（`render_stream_final`）、管家回答的折叠和 Markdown 消息（`optimize_markdown`）在这类文件名的点号前加一个看不见的连接符（U+2060，`core/text.py` 的 `unlinked_file_names`）；代码块、链接、图片和网址不动，保存的原文和网页也不加。已知限制：从行内代码里复制这类文件名会带上这个看不见的字符，代码块里的照常复制；执行过程里的命令和路径、问题卡题面等不经回复正文的地方不加（那里的命令常被整行复制），仍可能被飞书画成链接。记下的卡带一个摘要（`digest`：卡和当时授权正文一起的 sha256），重投时用这次授权的正文重算，对不上或没有摘要（旧记录）就当没记下（规则 5）。没记下的（首发前任务进程就退了，或记录已过 7 天被清理）按任务记录和保存的执行过程重画；但这个键的卡已经发过（回执在）时不发重画的卡，记 `reconciliation_required` 停在 outbox，回复“可能已经送达”，不自动重发（规则 1、5）。以文件发的回答，文件之后跟一张产物与详情小卡（同样的头像行，你那句话收在它下面），重投也一样。一张卡放不下的回答（JSON 超过 `ANSWER_CARD_BYTES`，按加了 T 号链接后的一次序列化 JSON 量）分几张卡发（`cards/pages.py` 的 `answer_pages`）：每张同样的头像行写“1/3”，产物和输入/输出在最后一张，放不下时跟小卡；`outgoing` 的 `pages` 记下每张卡和它那段 Markdown（只有一张卡时不记，摘要和老版本的一样），重投原样逐张发，第 n 张键 `<键>-p<n>`；`answer_message_id` 是第一张，产物和记忆行写在带产物的那张。没记下、而这个键已按 Markdown 发过（老版本超长时这样发）的，重投仍整段按 Markdown 发同样的键（`feishu/delivery.py` 的 `markdown_tried`），产物与详情跟小卡。卡片可能已送达时不换格式；飞书明确拒收时改走 Markdown，同一段正文不会两条路线都可能送达。
- **暂停的问题和恢复原文**：问题正文（超过 `FILE_BYTES` 发文件）和问题控件失败后恢复原文，首发和重投都用 `app/turns/saved_send.py` 的 `send_paused`、`restore_original`。问题正文只在没发任务卡的管家安静一轮发到顶层，其余回到它回复的位置；恢复原文先写回任务卡（重投没有任务卡可写），再发消息，最后发文件。
- **审核拒收**：飞书 DLP 拒收（230028，`audit_rejected`）时 `feishu/delivery.py` 按点名的类别打码（`mask_sensitive`），换 `<键>-masked` 发一次。单独发出的回答（`app/turns/answer_delivery.py` 的 `_answer_apart`）打码后仍被拒时，`refused_as_file` 把同一段保存的正文作为文件发到回答本该在的地方，后面跟和长回答一样的小卡（产物、改动、输入/输出，`saved_send.plan` 的文件分支，键另起 `<键>-audit-file`，开头是这条回答的头像行：只有说话人和你的原话，不含被拒的回答），再发一行 `AUDIT_FILE_NOTE` 说明原因，任务卡也不放回答的首句；只发保存的正文，不重跑模型（规则 5）。文件也没发出去时仍记 `audit_rejected`，不给按钮。
- **任务卡发不出去**：`StreamingCard.create`（`app/clicks/task_card.py`）里卡片消息被明确拒绝（`feishu/delivery.py` 的 `refused_outright`，不含可能已送达的）时，`_send_elsewhere` 换 `<键>-again` 原处再回复一次，再换 `<键>-top` 发到会话顶层；每次失败写进任务的 `last_card_error`。仍没有卡时 `job.card_missing` 为真，随交接的 extras 带给任务进程，状态行的每次更新（`Cards.update_card_activity` → `resend_missing`）每 `CARD_RESEND_EVERY` 秒补发一次，最多 `CARD_RESENDS` 次，补上后把 `card_id`、`card_message_id` 写回任务记录。放弃卡改发文字的（`replace_card`）不补。没卡的任务结论照常单独发出（`TurnDelivery._answer_apart`、`_fallback`）。
- **送达闸门**：`CheckpointQuestions.undelivered_jobs` 列出还要重投的任务，话题的新消息和换配置据此拦下。
- **幂等写**：`feishu/transport.py` 发请求前先写 `delivery-receipts/` 回执并 fsync；同一 UUID 配不同内容失败（`idempotency_conflict`）；不确定的写只在有限时间内用原 UUID 重试，之后返回 `reconciliation_required`，不换键盲发。写已有卡片时，前一次不确定后的重试收到 200770 或 300315 算前一次已生效。
- **传输**：开了 SDK（[飞书 SDK 与直连](configuration.md#飞书-sdk-与直连)）时由 `feishu/sdk.py` 发，请求由 `feishu/message_request.py` 从 lark-cli 的 argv 重建、逐字节相同，新旧进程共用回执；请求发出后不换传输。
- **重投**：在这个任务的保存结果锁内核对任务号、运行 ID、代际和指纹，只读已授权的正文，不启动模型；放开锁再发。只有 Bridge 重投。
- **outbox**：`app/turns/outbox.py` 定时扫描已授权、未送达、未暂停、到时的记录，从不运行 Harness；可重试的失败指数退避，用完转 `paused` 等用户处理。
- **自动重试**（`app/turns/auto_retry.py`，见[自动重试](reference.md#自动重试)）按 `KINDS` 分限流、临时故障（`server_fault`）、本轮未全部完成、重启打断四种，各有次数上限，相加不相乘；做了实事的限流或故障重试把次数清零，在恢复时间重试后连续没有进展就停（`MAX_IDLE`）。限流和临时故障两种另有整条链的上限，什么都不清零它：一共最多 `CHAIN_RETRIES`（10）次，离第一次排上超过 `CHAIN_SECONDS`（24 小时）的不再排（任务上的 `auto_total`、`auto_since`，排着的记录上是 `auto_retry_total`、`auto_retry_since`；到上限时记录写 `auto_retry_capped`，停住卡说已自动重试几次、到了上限）；点“检查并继续”从头算。恢复时间由 `core/limit_reset.py` 从 Claude 的输出读出，经 `RunResult.limit` 到 `plan`。到点时锁内 `pending` → `submitting`，锁外重试，状态只按 `AUTO_RETRY_TRANSITIONS` 前进；唯一例外是官方拒绝的停止直接转 `cancelled`。官方安全拒绝后换旧模型重试一次（`app/turns/policy_retry.py`，[policy-stop.md](policy-stop.md#换旧模型重试一次)）不走 `auto_retry_state`，另用 `policy_retry_state` 和 `POLICY_RETRY_TRANSITIONS`（同样两步），由 `policy_retry.tick` 经 `TaskControls.requeue(fallback=…)` 排上。
- **重跑还是拒绝**：什么都没保存的一轮按原快照重新排队；有保留候选的拒绝重跑；候选全部作废、从没授权过的（`withdrawn_unauthorized`）算没保存。各后端的投递不变量由 `test_backend_contract` 验证。

## 等用户的账

等用户的事（等你、停住了、可能卡住、有结果）记在一本账上，看板、手上的事、早晚汇总、网页和管家的快照都从它数，同一时刻说同一个数；每件事一条，带着打开它的那张卡。Bridge 定时对账：账上有、聊天里没有卡的，再发一次，发了几次、发出几次都记下来，诊断里查得到。

- **账**（`app/panels/owner_ledger.py` 的 `of`）：从读者已经做过的那次看板读取（`app/panels/pins.py` 的 `PinnedTopics.look`）出发，取等我（`core/board_read.py` 的 `waits`）、要你处理（`Asks`：用户私聊里带整理专项等你定的提议，群里没有）和有结果（`unseen`）。每件事一条（`core/owner_ledger.py` 的 `Entry`）：`what`（问题、等开始、提议、停住的结果、护栏停住的专项、可能卡住、没看的结果）、稳定的 `key`（`what:id`）、话题、从什么时候起、打开它的卡。话题停住的结果算停住了，不再算有结果。`counts` 和各卡顶上的数一致（`tests/test_owner_ledger.py`、`tests/test_unseen_results.py` 的 `test_the_ledger_is_what_every_card_counts` 核对）。
- **没到聊天里的卡**（`unshown`）：问题还在等用户答，没交给负责人分流（不是 `held`，负责人答过的也不算），问了至少 `GRACE`（180 秒），不超过 `MISSING_AGE`（2 天），但卡从没发出去（`display_pending`，或没有 `question_message_id`）。`board_read.asks` 对它是假，所以以前哪张卡都不数它，也没人补发，用户就看不见。现在它作为 `missing` 记在账上，卡到了之前不计数。
- **对账**（`Reconcile`，`owner-ledger` 后台线程，`COVEY_LEDGER_RECONCILE` 秒一次，默认 300，`0` 不起线程）：对用户私聊和每个个人群做一次账，把计数和缺卡写进 `<state>/owner-ledger.json`。缺的卡用它自己的 Harness 再发一次（`app/project/triage.py` 的 `show`：在跑的问题交给任务进程发，检查点问题由 Bridge 发，并补顶层副本），发出去后把因为卡没到而记成失败的任务改回等回答（`mend`）。三种不归对账发：交给用户但卡没到的分流问题，归 `app/project/triage.py` 的定时扫；要先送结果的，归 outbox；任务已经不再等它的，归过期关闭。
- **补发只做有限次**：每次先在记录里记一次尝试，再在锁外发；发完记结果（发出 / 没发出和原因），持记录锁时不发飞书请求（规则 1、2）。同一张卡最多 `TRIES`（3）次，两次之间隔 `RESEND_EVERY`（600 秒）；发出过的不再发。记录只有 Bridge 写，保留最近 200 条尝试，`totals` 一直累计。
- **查**：`covey_doctor.py` 的摘要多一行“等你的事”，有缺卡、补发没发出时标橙（`service/doctor.py` 的 `ledger_row`）；`python3 -B bin/covey_ledger.py --state-dir <状态目录> [--json]` 只读列出按记录现在数到的每件事、上次对账缺的卡和每次补发。
- **补发看得出来**：每次补发前，问题记录写上第几次（`resent`），补发出去的问题卡在头像行下多一行灰字“补发 · 这张卡上次没发出去，我又发了一次”；补了 `TRIES`（3）次都没发出、卡还缺着的，看板在“等你”下面写一行“有 N 件等你的事，我补发了 3 次卡都没发出去：T12…”（`core/owner_ledger.py` 的 `gave_up`，看板视图的 `unsent`）。

## 代答

实现见[代答](proxy.md)，用户行为见[代答](usage.md#代答)，配置见[代答的配置](configuration.md#代答)。它落在全局规则上的地方：

- **记录与状态**：`<state>/proxy/` 由 `core/proxy.py` 读写，只有 Bridge 写。批次状态只按 `BATCH_TRANSITIONS` 前进，由后台线程 `proxy` 写。
- **锁**（规则 1）：`Proxy.lock` 内只读写记录；发前闸门在锁内、转 `sending` 前再判断一次；锁外跑发送工具。`web_lock` 保证同一时刻一次发送或扫码登录。
- **不重发**（规则 1、6）：按过回车的只读回，找到是 `sent`，否则 `uncertain`。
- **卡片**（规则 3、8、9）：代答设置卡和重新发送卡在自己的卡锁内取 sequence、整卡替换；kind `bridge_proxy_*` 在 `ACTIONS`，由 Bridge 自己处理。
- **授权**（规则 5）：只发 `load_authorized_reply` 取到的已授权回复；重新发送不跑模型。
- **发前检查**（`Proxy.check_reply`，可在网页设置「代答发前检查」里切换）：`decide` 发之前查回复里的本机路径、内部编号、像密钥的字符串和没填的占位符，默认只记（`<state>/proxy/reply-checks.json`，只有 `proxy` 后台线程写），设为拦截时命中的转 `held` 留给用户；不调飞书，不进 `Proxy.lock`。代答话题的工具收窄见[一次运行](#一次运行)的 `TOOL_LIMIT`（`proxy`）。
- **用户**（规则 11）：用户判断来自 `Access`；`owner_user_id` 只用来认出用户自己发的消息。
- **网页端登录**：`<state>/proxy/web/profile`（0700）只有一份、不进备份。它的缓存目录（`core/maintenance.py` 的 `WEB_CACHES`）合计超过 200 MiB 时，维护后台线程（每小时看一次）在没有发送中的批次、没有进程用着它时删掉。

## 设备（多设备，默认关）

让话题的 Agent 在另一台 Linux 机器上跑（`COVEY_DEVICES=1` 加 `devices.json`），Bridge 仍在原来的机器上收发飞书消息、写卡片、存记录。

**入口已下线、底层保留**：新话题不再开到设备上。旧版启动卡的「执行设备」行和网页开新话题的同名下拉都去掉了；旧卡上选了设备、旧卡或旧网页的工作区在设备上，`开始任务`、网页 `launch` 都拒绝（`core/devices.py` 的 `START_RETIRED`）；管家、负责人的 `topic_start`、`project_topic_start` 带 `别名:路径`（或写成这样的已存工作区）当场拒绝，提示从主目录开、用 `covey device`（`app/butler/butler_topics.py` 的 `device_refusal`）；换配置（飞书卡、网页）只让已经在设备上的旧话题换到设备的工作区，本机话题拒绝（`app/launch/harness_switch.py`、`app/web/web_switch.py` 的 `TO_DEVICE`）。已经在设备上的旧话题照旧续接：下面这一整节（`DeviceProcess`、设备端小程序的 `spawn`、`attach`、`reap`、离线收割）不动，它们也是[设备通道](#设备通道)的 `job` 用的。退场条件：连续 14 天没有旧目录（非主目录 `workdir`）的话题跑过一轮，再删只给旧话题用的分支和卡片 kind（只删不加）。配置、字段、浏览和自检的用法见[配置：多设备](configuration.md#多设备)，自检、排障和回滚见[运维](operations.md#设备自检)，Harness 在设备上的差别见[Harness 说明](harnesses.md#在设备上运行)。这里只写结构和不变量。

**总形状**：设备上跑一个单文件小程序（`core/device_shim.py`，协议见上面的[设备端小程序](#设备端小程序)），它起并看守 Agent、把输出写进只追加的 journal；hub 经 ssh 的一条主连接（`core/device_transport.py`）和它说话。后端不知道自己在设备上：`core/process.py` 的 `spawn_process` 在上下文带 `device` 时返回 `core/device_link.py` 的 `DeviceProcess`（像 `Popen`：stdin、stdout、`poll`、`wait`、信号），Claude 的 `ClaudeProcess`、Codex 的 `AppServer` 和 Antigravity 走的 `stream_subprocess_lines`（带上下文）照常读写管道。链路后台线程按字节偏移 `attach`、丢已见的帧、断线退避重连，请求账本和偏移存在 `runs/<任务键>/device.json`，所以重连和 runner 重启都不重放已投递的帧。`别名:路径` 在 hub 上解码成一个永远不存在的占位目录加 `device`、`remote_workdir`（`bind_workdir`），没改到的代码路径因此明确失败，不会碰到本机目录。

**设备门**：一个设备话题的每一轮要依次过下面几道，哪一道不过都是当场拒绝并在卡上写原因，不排队、不改到本机跑。
- **开关与名单**：`devices.enabled()` 和 `devices.json` 里有这个别名；开关关着时 `gpu1:/x` 只是一个普通（相对）路径，一切同旧。
- **谁能用、哪个 Harness**：`Access.allows_device(chat, device)`（规则 11：谁被服务只经 `app/access.py`）和设备声明的 `harnesses`；旧话题换配置时和每一轮开始前各再查一次（`app/launch/harness_switch.py`、`app/web/web_switch.py`、`app/turns/runs.py` 的 `_device_refusal`）。设备能声明的是 `core/roster.py` 里 `devices` 为真的 Harness（`devices.harness_names`：核心是 claude、codex、agy；不写时是 claude、codex），`device_link.device_argv` 也只替换这几个的命令。管家的 `topic_start`（专项负责人的 `project_topic_start` 走同一个函数）不再把话题开到设备上（`app/butler/butler_topics.py` 的 `device_refusal`）；以前开在设备工作区的专项，负责人留在本机（`Projects.step_lead`，它的工具在本机），状态包写明新话题从主目录开、用 `covey device`（`app/project/project_lead.py` 的 `DEVICE_PLACE`）。
- **目录和可用性**：设备经 `stat` 答复目录在不在（5 秒，设备的话，不是 hub 的 `Path.exists`）；`app/availability.py` 读设备最近的 `hello` 和自检结果，不在 hub 上找命令。
- **能力位**：`core/harness.py` 的 `for_device(caps, ctx)`（`core/gates.py` 的 `DEVICE_OFF`、`DEVICE_OFF_PROVIDES`）在设备上关掉 `native_fork`、`compaction`、`session_files`、`rewind`、`bridge_tools`、`consult`、`ask_once`，以及 `provides` 里的 `stop_command`（补充打断命令要在本机找命令的进程）和读写会话文件的 `subagent_report`、`fork_at`、`session_digest`、`compact_session`；Antigravity 在设备上另关 `steering`、`steer_reads`（它的补充靠 SIGINT 和本机进程树，设备端程序只转发 TERM、KILL）；各入口（回退、下载、压缩、分叉）都经 `backend_capabilities` 取值，所以按钮不出现、不是出现后点了才拒。几处没有 `pid` 的地方有闸门：Claude 和 Antigravity 的轮前压缩、两者的 `compact_session`、管家的空闲压缩和压缩子进程在设备上直接返回。
- **hub 上的副作用**：设备话题不取 git diff 快照，不在占位目录里跑 `git`、不写文件；`tests/test_device_gates.py` 在整轮执行期间用审计钩子（`tests/support/device_guard.py`）记录所有 `open`、`stat`、`subprocess`，断言占位目录从未被碰、spawn 规格的环境里没有 hub 的 `LARK_*`、`FEISHU_*`、`COVEY_*`、提示词和后台线程参数里没有 hub 的路径。设备话题里新加的任何 hub 侧文件操作都要走这个审计。

**检查点镜像**：`job.checkpoint_path` 仍是 hub 路径，hub 侧所有读写不变；提示词里写的是设备上的镜像路径（`~` 下 `.covey/checkpoints/<hub-id>/<任务键>.json`，`devices.checkpoint_mirror`）。首轮把 hub 当前的检查点作为种子文件随 `spawn` 放过去，设备端每秒比较文件的 mtime、大小和 inode，变了就写一条 `cp` 记录，链路后台线程原子写回 hub 那份（上限 1 MiB，超了只标记不截断）；Agent 退出后再比较一次才写 `exit`。hub 对检查点的改写（如 `release_user_wait`）只改 hub 那份，下一轮是新任务键、新文件，不需要回写。

**文件进出**（`app/nodes/device_files.py`，hub 从不打开设备上的路径）：
- **进**：提示词引用的 `incoming_media` 文件开跑前经 `put` 放到设备的 `.covey/incoming/<hub-id>/<任务键>/`，提示词里的 hub 路径换成设备路径；超限（单个 64 MiB、每轮 256 MiB）、读不了、设备不答复的文件跳过，原处写「未传到设备」，卡上记一行。执行中补充（`app/steer/steering.py` 的 `deliver_steer`）、等回答时的补充说明、随原生问题的回答一起发出的附件和另外补充（`app/questions/questions.py`）走同一个函数 `stage_message`，处理同首轮；已入队但还没开跑的任务不传，它的请求在开跑时统一处理。Claude 的图片仍由 hub 读本机文件再做 base64，Codex 的图片用设备上的副本。
- **出**：检查点里的产物和 `show_images` 经设备端 `stat`、`get`：名单（`SENSITIVE_NAMES`、代理目录）作为 `deny_names`、`deny_dirs` 发给设备，真实路径和越界在设备上算，hub 对设备报回的路径每一段再判一遍；取回到 `runs/<任务键>/device-files/`，再走和本机文件一样的上传。设备上的产物必须在设备工作区内，图不限；目录暂不支持。

**浏览与自检**：目录浏览器（`app/launch/directory_picker.py`）在搜索框里认 `别名:路径`，列目录是设备端的 `ls`，搜索是在设备上跑一小段 Python，结果缓存的键带设备别名，视图带 `device`，设备视图从不展开 hub 的 `~`；谁能浏览仍是用户，而且聊天要在设备的 `spaces` 里。自检 `core/device_probe.py` 的 `self_check` 和 `bin/covey_devices.py check`、网页设置里设备的状态共用：ssh 探测、推小程序、`hello`、导入环境档案（只收白名单名字，带凭据的代理拒收）、对每个声明的 Harness 真跑一次最小请求，结论写进 `devices/<别名>/profile.json`。画卡时读缓存，不去问设备。

**离线与恢复**：设备上的 Agent 由设备端小程序守着，hub 连不上时它照常跑，所以「失联」和「停掉」是两件事。连接断开累计超过耐心值（`patience_minutes`，等回答时改用 `waiting_patience_hours`）这一轮结算为 `interrupted`、原因 `device_lost`，不自动再试。凡是要停设备上的进程但当场连不上的（失联、断线时点停止、任务进程退出、Bridge 重启、官方拒绝的停止），都只在 `devices/<别名>/pending-reap.json` 登记一条，`app/nodes/devices.py` 的 `devices` 后台线程（60 秒一轮，只在开关开着且有设备时才起）探活、重放登记、每小时让设备 `gc`；同一话题的下一轮开始前先 `reap` 上一个设备任务（`core/device_reap.py`），设备不确认就不起新一轮。`reap` 只杀确认属于该任务的进程组。收口挂在三处，都只登记或调 `reap`：`app/turns/detached.py` 的 `finish_detached`、`app/app.py` 的 `notify_stale_jobs`、`app/turns/policy_guard.py` 的 `stop_tree` 之后；官方拒绝的停止在设备确认前不标已确认（`cleanup_unconfirmed`）。状态行（`job.device_state` 进 `core/longtask.py` 的 `Facts`）的文案和各情形的处理见下面的「卡上写什么」。

**连接**：每台设备一条 ssh 主连接（`ControlMaster=auto`、`ControlPersist=600`、`ControlPath=<control_dir>/%C.sock`），之后的每次调用复用它，不再握手。命令行固定带 `-T`、`BatchMode=yes`（从不问密码）、`ServerAliveInterval=15`、`ConnectTimeout`、`LogLevel=ERROR`；`ssh.options` 排在这些之后，ssh 对同一个选项取第一个值，所以改不掉它们。`control_dir` 最长 41 字节：Unix 套接字路径加上 `/<40 位>.sock` 和 ssh 建套接字时的临时后缀后不能超过 104 字节（Linux 上 44 字节还能建连、45 字节起 ssh 报 `unix_listener: path ... too long`，多留的 3 字节给 macOS 的上限）；目录在第一次真连设备时才建（0700）。设备端程序按内容哈希放在设备的 `~/.covey/shim/<哈希>/shim.py`，设备上已经有同样内容就不再推。

**工作区和上下文**：工作区列表里存规范化后的 `别名:路径`（`//`、`.`、`..` 折掉，不留结尾的 `/`；`~` 留给设备展开），重名加 `-2`；登记时经设备端的 `stat` 检查，限时 5 秒；`covey_workspaces.py` 命令行不认设备值。`topic.json` 的 `workdir` 存这个规范化的值，读出来时才变成占位路径（`<状态目录>/devices/<别名>/standin/<12 位哈希>`，永远不存在）加 `device`、`remote_workdir`；上下文 `BridgeContext` 和任务记录只在非空时写这两个字段，所以旧记录照旧可读，设备话题的记录在旧版本上读到的是不存在的占位路径，会被拒绝，不会在本机跑。每一轮开始前设备答不出目录、或没声明当前 Harness，用 `workdir_missing` 错误码拒绝，说明文字写明是哪种。工作区管理页和 `covey_workspaces.py prune` 对设备工作区的目录检查返回「没答复」而不是「不存在」，所以不会把它们当成已删除的目录移除；工作区页设备那一行的目录状态是「未确认」。

**设备上的环境**：任务进程的环境从空开始，不是 Bridge 的环境；只给 `PWD`（设备上的目录）加设备环境档案里通过白名单的变量，再加 `devices.json` 的 `env`。白名单只有代理和证书路径（`HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`、`NO_PROXY` 及其小写、`SSL_CERT_FILE`、`NODE_EXTRA_CA_CERTS`、`REQUESTS_CA_BUNDLE`、`CURL_CA_BUNDLE`）；带 `user:密码@` 的代理地址拒收；`LARK_`、`FEISHU_`、`COVEY_` 开头的名字和 Claude、OpenAI 令牌即使写在 `env` 里也丢掉。日志只记被丢的变量名和原因，不记值。Claude 的令牌留在设备上，不经过 Bridge。

**自检的步骤**：5 秒 ssh（BatchMode）→ 推设备端程序（声明了 Codex 就再推 `workspace_reader.py`）→ `hello` → 导入环境档案（来源依次是设备 `~/.claude/settings.json` 的 `env`、设备进程环境里的代理变量、`login_shell: true` 时登录 shell 的变量，`devices.json` 的 `env` 最后覆盖）→ 对声明的每个 Harness 真跑一次最小请求（`core/harness_probe.py` 的 `command_for`：`claude -p`、`codex exec`，经设备端的 `exec`，带档案里的环境，限 60 秒；没有最小请求的 Harness 只查程序，`probe` 记 `probed: false`，结论写“只查了程序”；Antigravity 的登录是一个文件，设备端程序的 `hello` 看它在不在（`SIGN_IN_FILES`），不在时 `login` 为 `no`，自检判没登录，每轮开始前也按没登录拒绝）→ 写 `profile.json`。连不上模型服务时，档案里没有代理就说去哪里设 `HTTPS_PROXY`，有代理就说代理不通。结论写进 `profile.json` 的 `check`，网页设置里设备的状态和 `service/doctor.py` 的 `devices` 读同一份。

**设备上的可用性和模型目录**：每一轮开始前的可用性检查（`app/availability.py`）读设备最近的 `hello`（10 分钟内的缓存）和 `profile.json` 里最近一次最小请求：命令不在、`login` 为 `no`、最近一次最小请求判为没登录，都按「模型后端尚未登录/不可用」拒绝；没有近期的 `hello` 就放行，由这一轮自己的连接说话。Claude 的模型目录经 `spawn_process` 起在设备上；Codex 的 `models_cache.json` 用设备端的 `get` 从设备的 `~/.codex/` 取到 `devices/<别名>/codex-home/`（10 分钟内不重取，设备没答复用旧副本，没有就是空目录），再交给 `core/model_settings.py` 的 `model_catalog(root)`，所以设备上设了别的 `CODEX_HOME` 就取不到。启动卡和换配置卡列出的模型仍是 Bridge 本机的目录；设备上的话题不用 hub 上模型网关的检查结果。

**卡上写什么**：开新一轮时 5 秒内连不上，这一轮不开始，卡上写「gpu1 连不上（原因）…」，点检查并继续重试；运行中断线，状态行写「gpu1 连接中断，重连中（设备上照常在跑）· 已断 2 分 10 秒」，重连后补读日志，执行过程里多一条「gpu1 已重新连上」；等你回答时断线，写「任务停在等你回答，连上后你的回答会送过去」；超过耐心值写「gpu1 失联超过 15 分钟，这一轮按中断处理；设备上的进程连上后会停掉」；断线时点停止写「已请求停止，gpu1 连上后生效」；设备重启（设备说没有这个任务）按失败结算，写「gpu1 重启过，这一轮按失败处理；会话还在设备上，检查并继续会接着做」；Bridge 重启或任务进程退出（记录分不出这两种），恢复卡写「上一轮的任务进程中断过（机器人重启或任务进程退出），gpu1 上这一轮可能还在跑；点检查并继续会先停掉它再接着做」。连上并稳定 5 分钟后，断线累计重新算。设备上的检查点超过 1 MiB 时不再同步，状态行加一行标注。

**文件的上限**：附件单个 64 MiB、一轮合计 256 MiB；产物的上限同本机（旧的逐文件发送 20 MB，云空间上传 200 MB）；`show_images` 的图不超过 10 MB、同一轮最多 5 张，不要求在工作区内（二维码常存在 `/tmp`），同一张图（设备、路径、大小、修改时间）一轮只发一次。产物名单同本机（`.ssh`、`.git`、`.codex`、`.claude` 等代理目录、`.env*`、`auth.json`、`credentials.json`、`.local-state`）。答案卡的「输入/输出」框不显示设备文件的大小；知识库提示里不带历史搜索命令（它是 Bridge 本机的命令）。

**设备上的清理**：`devices` 后台线程每小时让设备端 `gc` 一次：清过期的任务目录、没人引用的小程序目录，`~/.covey/checkpoints/<hub-id>/` 和 `~/.covey/incoming/<hub-id>/` 下 7 天没变、也不属于运行中任务的条目，以及 `~/.covey/marks/<hub-id>/` 下已空的标记目录和进程组已不在、一小时没变的标记记录（`gc_marks`，答复里的 `removed_marks`；进程组还在的留给 `reap`）。`exec` 正常结束时自己删掉记录，标记下最后一条命令结束时连目录一起删。

**记录**（都在 `<状态目录>/devices/` 下）：`hub-id`（这台 Bridge 的编号，两个 Bridge 连同一台设备互不干扰）、`<别名>/hello.json`（最近一次 `hello`）、`<别名>/health.json`（后台线程最近一次探活）、`<别名>/pending-reap.json`（待收割的任务键、设备上的任务目录和进程组）、`<别名>/tasks/<话题>.json`（每个话题上一个设备任务）、`<别名>/profile.json`（环境档案：Harness 路径、版本、登录状态、通过白名单的变量、每个 Harness 最小请求的结果 `probe` 和最近一次自检的结论 `check`）、`<别名>/codex-home/models_cache.json`。

**设备端小程序协议的要点**（细节见上面的[设备端小程序](#设备端小程序)）：版本字段 `proto`，字段只加不改；命令的 stdout 第一行永远是 `hi`；`spawn` 按任务键和规格哈希幂等，输入按 `seq`、记录按偏移、`put` 按哈希、`reap` 可重复，所以 hub 这边「不确定就重发同一帧」是安全的；链路层错误（`LinkError`）不说明命令有没有执行，只重发幂等的命令。小程序只用标准库、按 Python 3.9 写，改它之后跑 `scripts/check_shim_compat.py`（它也检查 hub 写进 `~/.covey/` 的目录 `gc` 都清得到）。

**关着时不变**：关开关，或开了但 `devices.json` 里没有设备，不读文件、不建 `<状态目录>/devices/`、不起后台线程，上下文、任务记录里没有 `device` 字段，卡片 JSON 和 `runs/` 协议同旧；新增代码都以「记录或上下文里有 `device`」为前提。验证它：`tests/golden/run_dir.json` 和 `cards.json` 无 diff、`golden_trace` 对关着的模块无差异、`scripts/cross_release.py` 的 `devices-empty-new` 场景等于关着，以及回滚场景 `device-rollback`（[测试](testing.md#任务进程协议与跨版本检查)）。真机验收还在进行，所以默认关。

## 设备通道

和上一节的「设备」不同：话题仍从主目录在 Bridge 这台机器上跑，Harness 也在这里，要用别的设备时从自己的 shell 调 `covey device`，命令到设备上跑、文件取回本机改。设备配置 `devices.json` 和设备端小程序都和多设备共用，用法见[配置 · 设备通道](configuration.md#设备通道)，三家的差别见 [Harness · 设备通道](harnesses.md#设备通道)。

**一个底座**：`core/device_access.py` 的 `Channel` 是唯一的入口，护栏 G1–G8 只写在这里：
- **G1 名单**（`Channel.device`）：只认 `devices.json` 里带 `ssh` 的别名；这一轮聊天的设备空间要在设备的 `spaces` 里。空间由 Bridge 判（规则 11：谁被服务只经 `app/access.py`，这里用它的 `device_space`），一轮开始时写进运行目录的 `device-turn.json`；`covey device` 只拿它和 `spaces` 比，自己不比较 open_id 和聊天。没有这个文件的任务（旧 release 的任务进程）一律拒绝；不在任务里（没有 `COVEY_TASK_DIR`，终端里手动跑）按用户私聊。
- **G2 只读设备**：`access` 不是 `write` 的设备只放行 `list`、`ls`、`stat`、`get` 和 `read_only_refusal` 放过的 argv（`READ_COMMANDS`，各自的参数限制，不经 shell）；`put`、`job`、`sh -c` 一律拒绝。
- **G3 只读轮**：这一轮的 `TOOL_LIMIT`（`lead`、`read`、`consult`、`proxy`，`READ_LIMITS`；旧版本留下的 `look` 轮也算）在 `device-turn.json` 里，这样的轮次所有设备都按 G2 处理，`get` 只能写到本话题产物目录下。
- **G5 凭据**：设备上的命令的环境是 `devices.effective_env`（环境档案加 `devices.json` 的 `env`）去掉 `LARK_`、`FEISHU_`、`COVEY_` 开头的和名字像令牌、密码、密钥的（`device_env`），不是 Hub 的环境；ssh 客户端的环境也去掉这些（`ssh_env`），`SendEnv` 带不过去。`get`、`put` 拒绝经过 `SECRET_NAMES`、`SECRET_GLOBS` 的路径（`.ssh`、`.env*`、`auth.json`、私钥等），`get` 还先在设备上 `stat` 一次、按设备解析出的真实路径再查一遍（链接到 `~/.ssh` 的也拒），只读命令的参数同样不能指向它们。Harness 留在 Hub，设备的输出是普通的工具输出。
- **G6 审计**：每次调用（含被拒的）追加一行到 `runs/<任务键>/devices.jsonl`（`core/run_dir.py` 的 `DEVICES`；终端里是 `<状态目录>/devices/terminal.jsonl`），命令过 `core/text.py` 的 `redact`。`run` 先写一行 `phase: start` 再去问设备，`covey device` 中途被杀时一轮结束也知道有命令没答复。
- **G7 收割**：`run` 带这一轮的标记（`mark_of`：话题 id 前 8 位加任务键的哈希），设备记下命令的进程组（[设备端小程序](#设备端小程序)的 `exec`）；超时由设备端按进程组杀。ssh 断了以后设备上的命令会一直跑到它自己的超时（真机实测过），所以一轮结束时收割。
- **G8 一台设备同一时间只一个话题改**：`run` 和 `job start` 先过 `change`（G4 的 `danger` 认的那些，加上装包或升级包、启动或重载服务、名字带 install、upgrade、deploy、restart、start、stop 的脚本（`sh`、`bash`、`python` 跑的按文件名看）、`make install`、`git pull`/`merge`/`rebase`/`switch`/切分支、`supervisorctl`/`pm2` 的启停、`docker compose up`、`kubectl apply`；`read_only_refusal` 放行的只读命令、`--dry-run` 这类只说不做的、单个 `rm`、`git checkout -- 文件` 不算），命中时 `Channel.concurrent` 用 `core/occupancy.py` 的 `device_changes` 看别的运行中话题：它这一轮的审计里 30 分钟内对同一台设备有带 `change` 的行（含还没答复的 `start` 行），就拒绝并报它的 T 号和做了什么，排在 G4 之前（撞车时不必先去问用户）。放行的这类命令审计行带 `change`，后来的话题读的就是它。终端里不管。
- **G4 危险命令**（F3 起硬拦）：`run` 和 `job start` 先过 `danger`：删目录（`rm -r`、`find -delete`、`find -exec rm -r`）、杀进程（`kill`，`-0`、`-l` 除外；`pkill`、`killall`）、停或重启服务（`systemctl`、`launchctl`、`service` 的 stop、restart、disable 等）、关机重启、格式化或擦盘（`mkfs*`、`wipefs`、`dd of=/dev/…`）、删停容器（`docker`/`podman` 的 `rm`、`rmi`、`stop`、`kill`、`prune`，`compose down`）、`kubectl delete`、`git push` 强推或删远端分支、`git reset --hard`、`git clean -f`、`git branch -D`、`crontab -r`、卸载或重装包（apt、yum、dnf、brew、pip、conda、全局的 npm 等）。只读词、不执行：`sudo`、`env`、`timeout`、`nohup`、`xargs` 等包装和 `sh -c`、`bash -lc`、`eval`、`watch`、`ssh 主机 '…'` 里的脚本都拆开看（按 `;`、`&&`、`|`、换行、`$(…)`、反引号分成一条条命令）；运行时才拼出来的命令（`$cmd`）看不到。命中就拒，回话写“先用问题卡问用户（这道题给一个 id），用户同意后带 `--approved <那道题的 id>` 重跑”。带了 `--approved` 时 `approval` 去读 Bridge 的问题记录（`<状态目录>/questions/`，每次新开一个 `JsonDirectoryStore`，不用进程里共享的那份，刚答的也看得到）：答案号可以是本话题检查点 `questions` 里那道题的 `id`（同名取最近答的），也可以是问题记录的 token 或 `<token>-<第几题>`；记录的 `topic_id` 要是这一轮的话题，`status` 是 `answered`，`answer_by.party` 是 `owner`（管家、负责人代答的，群成员答的都不算），不是只写了补充说明（`response_kind: feedback`）或不处理（`set_aside`），那道题也不是“不回答此题”。过了就放行，审计那行的 `approved` 写依据（`answer`、`question`、`index`、`id`、`answered_at`、`channel`、用户答的前 120 字 `said`、`danger`），任务卡执行过程那条写“用户已同意（答案号）”；没过的拒绝也写一行（`danger`、给的 `approved`）。不在任务里（终端）没有话题可核对，危险命令一律拒绝。只读设备、只读轮在 G2、G3 就拒了，`--approved` 解不开它们。限制：Harness 自己能写状态目录时，伪造一份问题记录也能过，这里核对的是 Bridge 记下的来源，不是密钥。 Codex 原生快路上的兜底是 Codex 自己的 `forbidden` 规则，见[下面](#codex-原生快路)。

**外壳**：`core/device_cli.py`（`bin/covey_device.py`；`<数据根>/bin/covey` 的转发壳 `device)` 一行，`core/home.py` 的 `SHIM_TEXT`，每次部署重写），只解析参数、调 `Channel`、把结果说成给模型看的话；退出码 3 拦下、4 没答复、124 超时，`run` 的其余是设备上命令的。只读的轮次连不上设备时（Codex 的只读沙箱）多一行提示改用工具。

**只读轮的工具**（外壳 B，`core/device_tools.py`）：shell 够不着 `covey device` 的只读轮（Codex 的负责人，沙箱外起的 MCP 服务不受沙箱限制；Antigravity 和 Claude Code 的负责人，没有 shell）在 `bridge_workspace` 服务（`backends/codex/workspace_reader.py`；后两家不带 `--root`，只有设备工具）里有 `device_list`、`device_ls`、`device_stat`、`device_get`。挂不挂由 `mount` 定：设备通道开着、带 `ssh` 的设备里有这一轮聊天能用的（`device-turn.json` 的 `space` 在它的 `spaces` 里）、本机话题、不在设备上、这一轮的限制是那家 Harness 列的（`DEVICE_TOOLS`，各后端自己写）；挂上时服务多带已有的两个参数 `--state`、`--run-dir`（状态目录和这一轮的运行目录）和找设备名单的环境（`COVEY_DEVICES=1`、`COVEY_DEVICES_FILE` 的绝对路径、`SSH_AUTH_SOCK`：Codex 只给 MCP 服务几个系统变量）。服务按运行目录的 `device-turn.json` 建 `Turn`（`turn_of`，和命令行的 `turn_from_env` 同一个），每次调用都是 `Channel` 的方法，护栏、审计、一轮结束的并入和收割都和命令行一样；`device_get` 不带 `save` 时用 `Channel.read`（审计记一行没有 `local` 的 `get`，本机不落盘），带 `save` 时是 `Channel.get`（只读轮只能落在产物目录下）。不挂时服务的参数、环境和工具列表和原来一字不差。

**一轮的起止**（都在任务进程里，开关关着或没有设备时什么都不做）：
- **开始**：`app/turns/runs.py` 定下这一轮的限制之后调 `app/turns/repos_turn.py` 的 `start_devices`，写 `device-turn.json`（`limit`、`space`、`topic`、本话题产物目录）。写不了只记日志，这一轮照跑，`covey device` 届时拒绝。
- **结束**：`app/turns/worker.py` 的 `settle_repos` 在结果出卡之后、记录收尾之前调 `settle_devices`：读 `devices.jsonl`（没有就直接返回，不开任何连接），并进 `topic.json` 的 `devices`（`core/device_access.py` 的 `fold`；`core/topics.py` 的 `update_devices`，和 `repos` 同一种写法：先不加锁读，变了才在 `LOCK` 下写），在执行过程加一条「设备」（`trace_text`，最近 12 次调用）。答案发出后再 `reap_turn`：对开始了没答复的 `run` 所在的设备按标记 `reap`；用户点停止结束的一轮（`cancelled`）另外 `stop` 这一轮起的 `job`。设备当场连不上就在 `<状态目录>/devices/<别名>/pending-reap.json` 登记键为 `mark-<标记>` 的条目（原因 `turn_end`，`core/device_reap.py` 的 `register`），`app/nodes/devices.py` 的后台线程每分钟探活时重放（`reap_one` 见到 `mark` 就按标记收割）。
- **话题记录**：`topic.json` 的 `devices` 每台设备一条：`alias`、`first_at`、`last_at`、`calls`、`ops`（各操作次数）、`jobs`（最近 20 个任务号）、`files`（最近 50 个取回或放过的路径和 sha256）。`covey device put` 用 `fetched_sha` 先查本任务的审计、再查这里，得到“取回时的 sha256”，设备上的文件变了就拒绝覆盖。

**长任务**（`job`）：`spawn` 一个 `/bin/sh -c 'exec "$@" </dev/null 2>&1'` 包着的命令，任务键是 `job-<10 位十六进制>`，由设备端小程序的监管进程守着（双 fork、自己的进程组、输出进 journal），断线、`covey device` 退出、一轮结束都不停；`log` 用 `status` 找到任务目录，再 `get` 它的 `journal` 的一段（只取整行，解出 `out` 和 `exit` 记录），返回下一次的偏移；`stop` 是设备端的 `stop`（TERM，宽限后 KILL 整组）。

**和开在设备上的旧话题的分别**：旧话题把整个 Harness 搬到设备上（`DeviceProcess`、`DEVICE_OFF` 关掉的那些能力）；设备通道只把命令和文件送过去，设备上不需要 Harness、登录和模型目录。两者共用 `devices.json`、`core/device_transport.py` 的 ssh 主连接和设备端小程序；`pending-reap.json` 里两种条目并存（任务键的、`mark-` 开头的），同一个后台线程重放。

**提示词**：本机话题的主目录段（`app/turns/home_turn.py` 的 `static_block`）在开关开着、`devices.json` 里至少有一台设备时（`core/device_access.py` 的 `listed`）末尾加 `DEVICE_RULE` 一句；只看有没有设备、不看是哪几台，所以名单增减不改系统规则，只有加上第一台、去掉最后一台时变一次。外部话题的 `EXTERNAL` 段不加。设备名单在 `repos.md` 末尾（`core/repomap.py` 的 `device_rows`），按需读。

**关着时不变**：`COVEY_DEVICES` 关着时（开着但一台设备都没有也一样，`core/devices.py` 的老规矩），`start_devices` 直接返回，`settle_devices` 只看一眼 `devices.jsonl` 不在就返回，主目录段没有那一句，`covey device` 退出 3；旧 release 的任务进程和 Bridge 不认 `device-turn.json`、`devices.jsonl`，留着不动（`tests/golden/run_dir.json` 记着这两个名字）。

### Codex 原生快路

Codex 话题把可写设备挂成 Codex 自己的执行环境（remote exec 按 exec-server 落地）：app-server 仍在 Hub、按轮起，`thread/start`、`turn/start` 带 `environments`，执行端是设备上的 `codex exec-server --listen stdio`，经 ssh 的标准输入输出连过来。模型的 `exec_command`、`apply_patch`、`view_image` 落在设备上；app-server 自己的 `command/exec`、`fs/*` 和线程级 MCP（Bridge 工具、工作区读取器）留在 Hub。设备上只装同版 codex CLI，不登录。

- **体检**（`core/device_probe.py` 的 `native_step`，`self_check` 和网页的 `checkup` 都在最后做）：只对 `access: write` 的设备，用设备上的 Python 跑 `core/device_native.py` 的 `PROBE`：找 codex（PATH 加 `EXTRA_BIN`）、`--version`、发一次 `initialize` 并等到答复再关输入（codex-cli 0.172.0 的 exec-server 输入一关就退出、不等答复）、看它干净退出；结果和 Hub 自己的 `PROBE`（同一段脚本在本机跑，按 codex 二进制缓存）比版本和能力，记进 `profile.json` 的 `exec_server`。这一步跳过不算失败。
- **能不能挂**（`ready`）：`access: write`，`exec_server` 握手干净，`executor` 等于 Hub 现在的 codex 版本（`hub_version`，按二进制的路径和修改时间缓存，每个任务进程最多问一次）。
- **按需挂上、挂上不摘**：Codex 后端（`backends/codex/bridge.py`）在一轮结束时调 `keep_devices`：这一轮的 `devices.jsonl`（没被拦的调用）和 `topic.json` 里声明的设备路径用到的设备，过 G1–G3（`device_access.Channel` 的 `why_not`、`writable`，按 `device-turn.json` 里这一轮的空间和限制）、是本机话题、`ready` 的，追加进 `topic.json` 的 `device_envs`（`{alias, cwd, at}`，`cwd` 是 `devices.json` 的 `home` 或设备自己的 home，此后不变）。下一轮开始 `native` 算这一轮的 `environments`：话题没有 `device_envs` 就是 None，参数和原来一字不差；有就 `local`（话题工作目录）在前，再按记下的顺序加这一轮仍过得了 G1–G3 和 `ready` 的设备；只读轮、外部话题只给 `local`。`backends/codex/appserver.py` 在 `thread/start` 和每一次 `turn/start` 传这同一份（`thread/resume`、`thread/fork` 不收这个字段，续接后不在 `turn/start` 显式传就会挂上 home 里配的全部环境，工具 schema 跟着变，缓存失效），`device_note` 在输入尾部写一句挂了哪些设备。
- **设备 home**（`backends/codex/device_home.py`）：挂了设备的轮在 `<状态目录>/codex-devices/<设备组合>/` 里跑，持久不删。真实 CODEX_HOME 的条目全部软链接过去（登录、config.toml、sessions、状态库：线程就是用户的线程，从真实 home、只读轮的 `ReadingHome` 和别的设备 home 都续接得上，`tests/test_codex_native.py` 的 U6），只有两样是自己的：`environments.toml`（这一轮的设备各一项 `program = "ssh"`，用 `devices.ssh_argv` 的同一组选项，ControlPath 和 `covey device` 共用一条主连接；远端命令把设备上 codex 所在目录放到 PATH 前面、CODEX_HOME 设成空的 `~/.covey/codex-exec`，环境变量只带 G5 放过的）和 `rules/`（用户规则文件的副本：Codex 不读软链接的规则文件；加 Covey 的 `covey-devices.rules`）。按设备组合分目录，因为 app-server 会去连 `environments.toml` 里列的每一台（实测），一个话题的轮只该碰它自己的设备，两个话题也不互相改同一份文件。从不写进真实 CODEX_HOME：那里多一份 `environments.toml`，用户自己的 Codex 和每个不传 `environments` 的线程都会挂上全部设备。
- **护栏**：命令不经 `device_access`，Covey 拦不住单条命令，守的是挂不挂：G1（`spaces`）、G2（只读设备永远不挂）、G3（只读轮只给 `local`）、外部话题不挂。G4 兜底是 Codex 自己的执行规则：`rules_text` 把 `G4_RULES`（递归 rm、关机重启、`systemctl`/`launchctl` 停服务、`pkill`/`killall`、删容器、强推、`git reset --hard`、`git clean -f`、卸载包、格式化）和它们带 `sudo` 的写法都写成 `decision="forbidden"`；Codex 在 Hub 上判规则、再派给环境，所以对设备环境同样生效，用户规则里的 allow 也压不过它（U7，bwrap 模拟远端）。它不分环境，挂了设备的话题里本机的同类命令也被拦；只认得出简单命令（Codex 读不懂的脚本照样执行）。G5：exec-server 在设备自己的环境里跑，Hub 的变量本来不过去，远端命令里只带 `device_env` 放过的；模型流量在 Hub，脱敏照常。G6：一轮开始给每台挂上的设备写一行 `op: native`；app-server 的命令条目（`commandExecution`）在 0.172.0 不带 `environmentId`（只有 MCP 调用带登记范围），单条命令记不到是哪个环境。G7：app-server 一关，ssh 的输入跟着关，exec-server 停掉这条连接下的进程（真机实测零残留）；`turn/interrupt` 停不了在跑的命令，长命令照规则用 `covey device job`。
- **并发**（U8，真机）：同一条 ControlMaster 上开着 exec-server 长连接、跑着一条命令时，同时 5 个 `covey device run` 都正常返回，主连接前后是同一个进程，连接关掉后设备上没有 exec-server 残留。


## 节点（默认关）

每台机器（Hub 本机和每台设备）上一个常驻的节点，主动连 Hub、一直连着，报告机器状况；设了 `COVEY_NODE_LISTEN` 才有（[配置](configuration.md#节点与机器状况)）。第 1 期只做连接、加入、采样、记录和告警；设备上的任务仍走[设备](#设备多设备默认关)的 ssh 方式，改走这条连接是下一期。

- **节点程序**：`core/node_agent.py`，和设备端小程序同样的约束（单文件、只用标准库、Python 3.9，`scripts/check_shim_compat.py` 检查），不导入 `covey`。装在 `~/.covey/node/`，`flock` 保证一台机器一个；`join`、`run`、`ensure`、`status`、`uninstall`。只支持 Linux（含 WSL2、容器）和 macOS：别的系统（Windows、FreeBSD……）任何命令都只回一行 `{"ok": false, "err": "platform", "msg": …}` 说明，不留半截安装（`supported`）。launchd 或 systemd 拉起的 `run` 遇到已经有一个在跑时等锁、当后备，不退出（退出会被每 10 秒再拉起一次、没完没了，`managed`）；等到锁时已经卸载或被移除的直接退出。
- **连接**：节点拨 Hub（TLS，按 Hub 证书 DER 的 SHA-256 固定），Hub 不连设备。`hello`（别名、密钥，新版带节点自己的时钟 `now`，Hub 把两边的差记进 `link.json` 的 `skew`）→ `welcome`（Hub 已有的序号、应跑的版本）→ 补传 → 每个新样本一行；Hub 每 30 秒回 `ack`。断了按 1 秒起、翻倍到 60 秒重连；版本不同时节点从 `/node.py` 取新文件、校验哈希后重启自己，所以部署后各节点跟着升级。
- **加入**：一次性口令（`core/nodes.py` 的 `open_join`/`claim`）换一把设备密钥，Hub 只存哈希；粘贴的命令是 `curl --pinnedpubkey … /join/<口令> | python3 -`。同一个端口上 `GET` 走 HTTP（只有 `/join/<口令>` 和 `/node.py`），其余是节点协议。那行命令由 `app/nodes/node_gateway.py` 的 `paste_command` 给出（按 Hub 公钥固定，不走代理）；节点装好后写自启：`~/.bashrc` 顶部的登录钩子（Mac 上和用 zsh 的机器上 `~/.zshrc` 也写），有 systemd 用户服务或 launchd 时也装（`COVEY_NODE_AUTOSTART=hook` 只装钩子）。移除是 `core/nodes.py` 的 `revoke`。监听地址的 `$名字` 由 `core/listen.py` 的 `parse_bind` 展开；没设 `COVEY_NODE_ADDRESS` 时 Hub 推算的地址是本机默认路由的 IPv6 地址加端口（`link_host`）。
- **本机节点**：名字 `local`，`app/nodes/nodes.py` 每分钟确认 `~/.covey/node/` 里的节点在跑；它每 10 分钟试写一次数据根，写不进（配额满、挂了）就告警。
- **记录**：`<状态目录>/nodes/`：`registry.json`（节点名单，只存密钥的哈希）、`<节点>/latest.json`、`link.json`、`raw/`（原样，3 天）、`minutes/`（每分钟一行，30 天）、`alerts.jsonl`；`events/`、`alerts/` 是告警的待发和已发记录。网页「常用设备」的监控图（数据约定 v50）读 `latest.json`（`core/nodes.py` 的 `gauges`：CPU、内存、最满的一块盘）和 `minutes/`（`trend`：近 1 小时每分钟一点、近 24 小时每 10 分钟一点，CPU 取平均、内存和盘取最高，没有记录的时段是 `null`）；分钟文件只读上次读到之后新写的整行（`Trends`），页面每分钟重建一次只读这一分钟的几行。
- **采样**（`Sampler`）：每 10 秒一份；内存到上限 80%、60 秒涨上限的 5%、OOM 计数增加时改 2 秒一份至少 5 分钟。cgroup v1/v2 的内存与 CPU（没有上限时用整机；核数是这个进程能用的 CPU（`sched_getaffinity`，容器的 cpuset 算数）再受 cgroup 配额限制，用量退到整机的 `/proc/stat` 时核数也用整机的、不重复算 guest 时间；速率按单调时钟算，墙上时钟被校回去不会算出上亿 %；macOS 没有 cgroup 和 `/proc/stat`，CPU 经 ctypes 读 Mach 的 `host_statistics`，`mach_cpu_ticks`，两次之间忙的比例就是 CPU%，读不到时不报，不写 0；macOS 的内存按活动监视器的“已使用内存”算：App 内存（匿名页减可清除页）+ 联动 + 压缩）、PSI、load、各路径的空间（每条路径的 statvfs 在自己的线程里，`DISK_TIMEOUT` 秒没答就报 `hung`、整份样本照发，卡住的那条不再重问；WSL 上加采 `/mnt/c`；加每 10 分钟一次试写，单独线程，卡住的路径报 `hung`）、`nvidia-smi`、RSS 和 CPU 最多的进程（环境里只读 `COVEY_TASK_DIR`，每个进程读一次，带时限）。为看盘：每 60 秒读一次各进程的 `/proc/<pid>/io`，报这段时间写入至少 16 MiB 的进程中最多的 5 个（`writers`，只读得到本用户的进程）；用到 85% 以上的路径还带 `growth`（每 10 分钟记一个已用量，报近 1 小时、近 24 小时涨了多少）和 `dirs`（`biggest`：同一块盘只数一次、30 分钟至多一次、单独线程、限时 120 秒，没数完标 `partial`；不进 `/proc/self/mountinfo` 里的任何挂载点，没有它时不进别的设备上的目录，所以不会走进 NAS；文件不按设备号筛，因为 overlay 给文件报的是各层的设备号，`du -x` 在 overlay 上会因此漏算。报两层目录，占总量四分之一以上的再展开一层，根和第一层目录里散落的文件单算一项并带最常见的文件名形状，如 `build-artifacts-*.tar`）。先写本地环形缓冲，再发 Hub。
- **Hub 端**：`app/nodes/node_gateway.py` 在 Bridge 里起 TLS 服务（`nodes-gateway` 线程），写 `<状态目录>/nodes/<节点>/` 的记录、折每分钟一行、按 `core/node_rules.py` 判规则，事件写进 `nodes/events/`；`app/nodes/node_alerts.py`（`nodes-alerts`）发卡、恢复时原地改卡、判失联；`app/nodes/nodes.py`（`nodes-local`）拉起本机节点、每小时清旧文件。Bridge 重启时连接断开，节点几秒到一分钟内重连并补传，样本不丢不重。
- **记录的时钟**：`latest.json` 按同一环的序号取最新（节点时钟被校回去也往前走），环重来时再看时间；“最后 HH:MM”用 Hub 收到的时间（`got`）。分钟行按节点的时钟分桶，监控图按 `skew` 挪到 Hub 的时钟上（差一分钟以上才挪），节点慢几分钟时图的最右边不会空着。同一块盘的几条路径（HOME 和 / 在一块盘上、APFS 一个容器里的几个卷，`total`、`free` 一样）只报一张盘满告警；已经发出去的照旧能恢复。
- **告警卡**：内存和 OOM 告警列内存占用最多的进程（`top`），发到第一个能对上任务的话题；盘满和写不进的告警不带 `top`（进程内存和谁占了盘无关），改列增长和按这个速度多久写满、写入最多的进程（`write_bytes` 是所有盘合计，含网络盘）、大目录（`cards/node_cards.py` 的 `disk_sections`），发到私聊。发在私聊顶层的告警（节点的、内存看门狗的）记进 `<state>/top-notices.json`（最近 200 条，`app/panels/pins.py` 的 `remember_notice`），回复它交给管家，和回复「手上的事」一样（`app/panels/pins.py` 的 `panel_message`）。
- **夜里**（`core/quiet_hours.py`）：不严重的告警（内存紧张、盘快满、失联，`app/nodes/node_alerts.py` 的 `severe` 以外的）留在待发里，夜里过完再发，卡上的“从 … 起”不是今天时带日期；夜里就恢复的照旧不发。有进程因内存不足被杀、盘写不进的随时发。
- **不变量**：关着时不读不写任何文件、不起线程；节点不监听端口，除了看谁拉起的它（`XPC_SERVICE_NAME`、`INVOCATION_ID`）和用哪种 shell（`SHELL`）不读别的环境变量；没有记录锁被跨网络持有；告警只发一次，恢复只改原卡。

## 管家同时做几件事

使用者看到的行为见[管家 · 同时做几件事](butler.md#同时做几件事)。

目标：管家这一轮在做事时，用户的下一句不被挡在后面。做法是把管家变成一个**话题家族**：槽 0 是现在的管家话题（`butler_topic_id`），再加固定 4 个槽（`track_topic_id(chat, 1..4)`，同样是 32 位十六进制）；每个槽是一条“路”，路里的一轮是普通的管家任务。调度器不用改：`core/scheduler.py` 按 `(chat, topic)` 排队，不同槽并行、同槽先进先出。

底座（`core/butler_tracks.py`、家族谓词、`family_live`）：

- **实现**（`core/butler_tracks.py`）：默认启用，同时在跑件数上限固定为 `DEFAULT_LIMIT`（3 件）。
- **家族谓词**（`core/butler.py`）：`is_butler_topic` 开关开着时认槽 0 到 4（这些事的话题也是管家：工具只认管家任务、话题清单和看板排除、一轮的规则和卡片照管家），关着时只认槽 0，和原来一字不同；`is_butler_root` 只认槽 0。哪些调用点按家族、哪些只认根，改的时候看调用处的注释。`track_of(topic_id, chat)` 给槽号。
- **分叉点**：这些事的会话是槽 0 会话的分叉。`ctx.options["fork_session"]` 带 `ctx.options["fork_at"]` 时，Claude 后端加 `--resume <会话> --resume-session-at <fork_at> --fork-session`，分叉只含到那一条为止的内容；槽 0 正在跑的那一轮（提问已写进记录）取它提问的父条目，分叉里就没有这一轮的半截。
- **槽话题的 `topic.json`**：`Butler.keep_track_topic` 从槽 0 复制模型、思考预算、工作区等设置，加 `track: k`；管家的设置变了，下次调用时同步过去。
- **存活查询**：`JobRegistry.family_live(chat)` 给家族里没结束、不在等回答的任务（只读内存），用来数件数。

**运行时**（`app/butler/butler_tracks.py` 的 `Tracks`，`Butler.handle_event` 在原路径前调 `Tracks.handle`）：

- **开不开**：`COVEY_BUTLER_TRACKS` 没设成关闭值，并且管家允许、模式是管家（`Tracks.enabled`；`core/butler_tracks.enabled` 只看环境变量）。关着时 `handle_event` 一字不变；开着但家族里没有活任务，`handle` 回 False，也走原路径（槽 0，不分叉，不判断）。
- **活任务**：本进程登记表里家族的没结束的任务（排队、开始、在跑、在等回答），加上话题记录里 `waiting_user` 的（6 小时内；槽 0 的只在别处有活任务时才算）。每个交给路由层一条 `LiveJob`。
- **认引用**：`parent_id` 先查补充送达记录（`merged`），再看是不是某个活任务的用户原消息、卡片或回复目标（`live_card`），再查别名（槽里有在等回答的任务时当作它的问题卡；其余是 `ended`；谁也不认识是 `unknown`）。
- **分流**：`core/track_route.py` 的 `route` 九条规则；`ask_judge` 时调 `app/butler/track_judge.py` 的 `judge`（处理事件的后台线程里同步等，不持锁），判完重读活任务，目标刚结束就新开一件。
- **每问现起一个进程**：判断经辅助模型（`app/assist.py` 的 `judge`）问一次，Claude Code 是一次性进程（冷起 p50 约 3.4 秒，硬上限 `COVEY_TRACK_JUDGE_MS` 默认 6 秒），Codex、Antigravity 是它们自己的命令行（默认 20 秒，设了按设的、最多 30 秒）。问之间不留进程：以前的待命进程每条管家消息都先起两个、各用一次真实请求热身，只换来每问快约 1 秒，已删。
- **输入变小**（`COVEY_TRACK_JUDGE_SLIM`，默认开）：Claude Code 命令行多带 `--setting-sources user --disable-slash-commands`，不再把工作目录一路向上的项目设置、记忆文件和技能清单放在每个问题前面，输入约 800 token（以前约 4800）。凭据不变，仍是 Harness 自己的环境和登录；Claude Code 不认这两个选项时记住、之后不再带。

日志行格式（`track judge route=… via=…`）不写用户的原话；`COVEY_BUTLER_TRACKS` 关了、模式不是管家、通道不是 `claude` 时不起任何进程。

转发、图片、文件、只有链接的消息之后 30 秒内的文字（没引用、规则落到第 9 条）直接并进那条消息去的那件事，不进分流。
- **动作**：`stop`（停止消息不建任务、不进模型）：任务在任务进程里时，把它任务卡上“停止”按钮的点击转给那个任务进程（`runner_ipc.forward_card_action`，同代答的 `proxy.stop_job`），由任务进程里的 `cancel_reply_job_from_card` 停自己的任务；任务还在 Bridge 里（排队、没交出去）才在 Bridge 里直接调它。只在 Bridge 里给任务的副本设停止标记到不了任务进程，后台命令和答案照常出来；用户引用的消息按 `reply_to` 认（lark-cli 1.0.69 起事件里只有 `reply_to`，没有 `parent_id`，`quoted_id`）；`merge` 把消息别名改到目标路再走 `app.handle_event`，`Butler.supplement` 带 `target`（目标任务）；目标在等回答时是回答，走原来的续接；`new` 按 `pick_slot` 选槽、`keep_track_topic`、改别名后入队。
- **送达被拒**：`SteerRefused`（任务刚结束、后端不收补充）或目标已结束，`supplement` 调 `fresh()` 把消息改成新开一件（返回新槽的上下文，`BridgeApp.handle_event` 用它入队）；`SteerUncertain` 照旧说一句、不重发。
- **选槽**（`pick_slot`）：槽 0 空闲就用槽 0，否则编号最小的空闲槽 1..4；在途（排队、开始、在跑）任务数到上限（`DEFAULT_LIMIT`，3 件），或没有空闲槽，就选在途最少的槽（并列取编号小的），排在它后面（同话题先进先出，调度器不改），消息记一次 `Tracks.noted("queued", chat, message, ctx=, app=)`。等回答的槽、有 `waiting_user` 记录的槽算占着，不分给别的路；空闲槽里先用会话没留着的，都留着时用留得最久的（`held_since`，见下面的“一轮结束”）；新的事开始前清掉这一槽遗留的会话指针和留着的记号（`forget`）。
- **回到留着的那一路**（`Tracks.kept_for`）：分流按规则 5 判成另起一件（引用了已结束的答案或消息），引用的是槽 ≥1 的、这一槽没有活任务、会话还留着、在途件数没到上限时，就进这一槽并保留它的会话指针（`enter(keep=True)`，日志 `track resume slot=k`）；否则照选槽。家族里没有活任务时，引用按别名本来就进那一槽的话题，开跑时同样接着留着的会话。
- **这些事的一轮**（槽 ≥1，`butler_turn` → `track_start`）：会话指针为空时分叉槽 0 的会话（`fork_session`，槽 0 有一轮在跑且已记下 `prompt_uuid` 时加 `fork_at`＝`rewind_point(...)["keep"]`，没记就整个分叉），消息是续接式的（`resume_message`）加管家规则、**完整**快照（`take_snapshot(save=False)`，不动槽 0 的 `main-snapshot.json`）和「并行说明」（另外几件事此刻在做什么，每件一行，读任务记录，不依赖 Bridge 的登记表）。分叉不了（槽 0 没有会话、工作区不同、后端不支持、`keep` 为空、`rewind_point` 失败）退回新会话＋槽 0 最近的 `history.jsonl`（`first_turn_message`）。不做压缩检查，也不停空闲压缩；`compact_butler` 对槽 ≥1 直接返回。
- **一轮结束**：`process_bridge_reply_job` 在 `_run_turn` 之后调 `release_pointer(status=)`：槽 ≥1 且状态是 `done` 时会话指针不清，在话题目录写 `track-held.json`（`ended_at`、`job_id`），留 `KEEP_SECONDS`（30 分钟）给引用它答案的追问；其他状态（失败、停止、中断）、或记号写不下时清会话指针（会话文件留着）；等回答（`waiting_user`）的那件事指针保留、不写记号，回答的续接轮接着用。
- **一轮开始**：`_start_turn` 在负责人的 `settle_session` 之后调 `butler_tracks.settle_session`：槽 ≥1 有会话、也有留着的记号时，记号删掉（这一轮结束再写），30 分钟内接着这个会话（日志 `track resume`），过了就清会话指针、重新分叉；没有记号的会话（等回答的）照旧接着用。
- **开了又关**：槽话题留在盘上，这时它们是普通话题（`traits` 给 TOPIC），回答、引用老卡都按 `topic_id` 找到会话指针继续；关着时槽 ≥1 不是管家，下次再开时空闲槽的遗留指针由 `enter` 清掉。

- **表情**（`app/butler_reactions.py`，只给用户自己的消息、话题挂在提问下面时的管家一轮，`Tracks.noted` 是调用点；失败只记日志，都在锁外）：排在忙槽后面的消息挂 **排队中**（`OneSecond`）而不挂 OnIt（`start` 见 `HELD` 就跳过）；这一轮在任务进程里开跑时（`worker.process_bridge_reply_job` 里的 `begin`）先摘排队中、再挂 OnIt。进程之间不传状态：`begin` 用 `Messenger.reaction_ids` 查机器人自己挂的排队中，查不到就什么也不做（没排过队的消息 OnIt 已在入队时挂了）；排队时被取消的任务由 `cancel_reply_job_from_card` 摘掉。并进成功的消息挂 **并进**（`THUMBSUP`），一直留着；用户引用它说「单独答」（规则 3）时摘掉，新开的那件事照常 OnIt → 结束表情。`Get` 已表示“交给话题”，不用。表情代号用接口试过：飞书接受 `OneSecond`、`THUMBSUP`，不接受 `WAIT`。开关关着时一个都不调。
- **停止的回复**：`stop` 把家族里其他还在做（不在等回答）的件数 k 传给 `cancel_reply_job_from_card(others=k)`，k>0 时文字回复末尾加“还有 k 件事在做。”。已经有任务卡的任务停下时没有文字回复：k 记在任务上（`stop_others`），停下后卡上的结尾文字（`worker._others_note`）末尾加同一句。k 随点击的 `action_value.others` 带到任务进程。任务卡的停止按钮和派发卡的停止也算同一个数：点击到达 Bridge 时（`card_routing.count_others`）按 `butler_tracks.stop_others` 算（只算家族的任务，或派发卡；多路并行或管家没开时为 0；和停止词共用 `others_going`），写进 `action_value.others`，Bridge 自己停和转给任务进程都带着。其他话题任务卡上的停止不变。
- **停止后不再发答案**：开关开着、属于家族的任务被用户停止（`cancel_requested_by` 有值）时，Claude 因“只剩后台任务在跑”而保留的最后一条完整回复（`backends/claude/runtime.py` 的 `keep_last_reply`）不再发出，这一轮按已停止收尾（`app/turns/turn_settle.py`，`core/butler_tracks.py` 的 `owner_stop_drops_reply`）。开关关着、或普通话题的停止，仍然发出那条回复。Claude 收到 SIGTERM 时自己结束它的后台命令（它们不在 Claude 的进程组里）。


**记忆合并**（`core/track_ledger.py`、`app/butler/track_digest.py`）：路是槽 0 会话的分叉，它答了什么不在管家自己的会话里，所以交给管家的下一轮。

- **账本**：槽 ≥1 的一轮结束、结果送达之后，`TurnDelivery.deliver` 末尾（`relay` 之后）调 `ledger` 回调（`track_digest.record`），写 `main-thread/tracks/<任务键>.json`：`key`、`chat_id`、`track`（槽号）、`owner_message`（用户消息号）、`request`（≤200 字）、`answer`（≤600 字，只取已送达、已授权的回复正文，没送达就是空）、`status`（`done`/`failed`/`cancelled`）、`ended_at`、`session_id`、`opened`（这一轮开的话题的 T 号）、`number`（这一轮的编号，旧记录没有，读作 0）、`digested_by`（读过它的管家那一轮的任务键，起初为空）。等回答（`waiting_user`）和中断的一轮不写，回答后的续接轮写；槽 0 的不写（答案已在它自己的会话里）。写失败只记日志。
- **交给管家**：槽 0 的一轮在快照之后加一块“[另外几件事这段时间答了什么]”：12 小时内、最多 8 条（更早的记一行“还有 N 条没列”），每条“完成时刻（失败、已停止注明）请求「…」→ 答案前 300 字 → T 号 · #编号”；块头告诉管家全文用 `topic_read`（topic 写“管家”、job 写编号：`app/butler/butler_tools.py` 的 `butler_records` 把家族各槽的任务按编号合在一起读，没给 job 时拒绝，负责人调用时拒绝）。块做好后用记录锁下的 compare-and-set 写 `digested_by=<这一轮的任务键>`；下一轮看到 `digested_by` 指向的那一轮没有正常结束（不在 `GOOD_ENDS` 里，同 `take_snapshot` 的 `settled`）时再给一次。
- **交给新开的那件事**：新开的事的第一轮在“此刻另外几件事在做”后面加同一块，不标记已读（管家自己还没读到）；分叉的会话已读过的（`digested_by` 那一轮正常结束了）不重复；分叉不了、从新会话开始的（`track_start` 回退，没有 `track_fork`）连已读过的也给（`pending(everything=True)`），它的会话里没有。
- **压缩**：摘要只在槽 0 做（槽 ≥1 不压缩）；`COMPACT_INSTRUCTIONS` 不变。这些事的内容只有被管家一轮读进之后才进它的记忆，压缩把它一并压进摘要；压缩后的那一轮照常拿到还没给过的账本条目（`tests/test_track_ledger.py`）。
- **维护**：账本保留 7 天（`Temporary` 规则的 `main-thread/tracks`）；这些事用过的 Claude 会话文件按账本里的 `session_id`，那一轮结束满 3 天且 3 天没改没读的删（`TrackSessions`，只动 `CLAUDE_CONFIG_DIR`（默认 `~/.claude`）下 `projects/*/<session_id>.jsonl`）。
- **开关**：`COVEY_BUTLER_TRACKS=0` 时不写账本、不加这一块。

管家的 Harness 是设置里的 `harness`，只用 `bridge_tools` 为真的 Harness（Claude Code、本机上的 Codex、Antigravity 和 DeepSeek Harness，见 [butler.md 换 Harness](butler.md#换-harness)）。空时由 `app/butler_harness.py` 跟着启用了的选：Claude Code 能用就是它（`core/butler.py` 的 `HARNESS`，和以前一样），否则是启用了的、能接工具的第一个（先 Codex、再 Antigravity，`app/butler_harness.py` 的 `FALLBACKS`，然后按 `core/roster.py` 的顺序）；网页设置画的是这个（`drawn`），不写回文件。专项负责人话题建时先看管家这次点名的、再看设置的 `lead`，都没有才照它（`app/project/lead_harness.py` 的 `binding`；`unwritten_topic`：管家还没写 `topic.json` 时），`app/project/project_loop.py` 的 `lead_app` 先看负责人自己的 `harness_id`；已有负责人的换配置走专项卡（`app/launch/harness_switch.py` 的 `lead_context`）和网页（`app/web/web_switch.py`），重绑同话题（[专项 · 负责人用哪个 Harness](projects.md#负责人用哪个-harness)）。Claude Code 没调通的新装由 `./install` 写成调通的 Codex 或 Antigravity（`core/butler_settings.py` 的 `preset_harness`），专项开关照写。选的那个没启用或接不了工具时，私聊消息照旧开话题，Bridge 启动日志写一行 `main thread is on but its Harness <名字> is not enabled or cannot take the Bridge tools`；没选也没有能用的时写 `main thread is on but no enabled Harness can take the Bridge tools`。

## 专项

专项是管家交给一个隐藏的负责人话题、由它开话题并跟进、要分成几个话题跨几天做完的事（使用者怎么看见见 [projects.md](projects.md)）。底座、负责人的运行、专项卡、三个入口（派发卡转成专项、管家直接开、不要专项降级）、问题分流、续轮与护栏、整理专项、专项记忆与资料库都已落地，下面按块写。`COVEY_PROJECTS` 默认开；设成 `0` 时下面的谓词全为假、放置表和看板和没有专项时一样，也不建任何记录。

- **记录** `<state>/projects/<id>.json`（`core/projects.py`，只用标准库，MCP 服务会导入）：`id`（6 到 32 位 `0-9a-z`）、`chat_id`、`name`、`goal`、`state`、`lead_topic_id`、`threads`（专项的话题 id）、`origin`、`steps`（升级逐步记账，重做时跳过已做的）、`card`（专项卡的 `card_id`、`message_id`、`sequence`）、`created_at`、`updated_at`。给第 3 期留的（旧记录里的 `direction` 没人读也不画，新记录不再写）`leader`、`claims`、`agreements`、`place` 只写不读。读写在 `resource_lock("record", …)` 下，锁内不发网络请求（规则 1）。
- **状态** 只按 `PROJECT_TRANSITIONS` 前进（规则 4）：`active` → `paused`、`done`、`cancelled`；`paused` → `active`、`done`、`cancelled`；`done` → `active`（只在用户又在专项里说话时，见下文“收尾与重开”）；`cancelled` 是终态。`update` 改状态前先查表，不合法抛 `ValueError`、什么都不写。
- **角色** 写在话题自己的 `topic.json` 里：`project: {id, role}`，`role` 是 `lead` 或 `thread`（盘上的值不改，代码里叫 `MEMBER`；`core/topics.py` 的 `set_topic_project`、`clear_topic_project`、`topic_project`）。读 `project.role` 一次 `stat`，文件变了才重读（`core/projects.py` 的 `topic_project`，写入换 inode，所以缓存立刻失效）。
  - **负责人**（`lead`）：话题 id 是 `lead_topic_id(chat, pid)`（`sha256("project-lead\0<pid>\0<chat>")` 取 32 位十六进制，不和管家、同时在做的事的 id 相撞，也不是任何消息的别名）；`is_lead_topic` 还核对这个 id，别的会话里抄来的 `topic.json` 不算。它属于管家家族：`is_butler_topic` 认它，`is_butler_root` 不认；`Traits` 是 `LEAD`（管家关着时 `LEAD_OFF`），放置角色 `lead`（回复只在用户触发的轮里发到顶层，不回带，不放问题卡副本，不开串）。
  - **专项的话题**（`thread`，代码里 `MEMBER`）：还是普通话题（`Traits` 是 `TOPIC`），放置角色 `project_member`：答案留在话题串，结论和停止平常不回带到顶层（投负责人收件箱），只有到用户的问题才在顶层放副本；负责人在用户在场的一轮里交出去的那一轮、用户在话题串以外引用它的卡追问的那一轮（`top_message`）例外，结论和停止照管家派出的话题回带（`relay_targets.awaited_target`，见 [projects.md 用户在等的结果](projects.md#用户在等的结果)）。
  - `core/placement.py` 的 `plan(state_dir, of)` 读 `topic.json` 的角色，所以转成专项时在跑的那一轮立即生效；传 `Traits` 行进去的人看不到专项的话题的角色（它不带话题 id），要传任务、记录或 `{"topic_id", "chat_id"}`。
- **看板** `core/board_read.py` 的 `groups` 收一个 `cells`（`read` 带，来自 `core/projects.py` 的 `cells`，没取消的专项的话题 → 负责人 id）：一个专项一格，格的键是负责人话题 id。同一格里最新的问题在等；在做的取先在跑再排队、再取最新（任务号是 Bridge 的全局计数，跨话题也能比）；结果取各话题最新一条里“用户没看过的最后结束的那条”，没有就取最后结束的。所以一条没看过的旧结果不会被一条看过的新结果盖掉，但一格只钉一个。手上的事、早晚汇总直接读任务记录，现在还不并格。
- **负责人的运行**（`app/project/project_lead.py`、`app/project/project_tools.py`，只在 `is_lead` 的话题里）：
  - **一轮** `butler_turn` 对负责人走 `lead_turn`：消息头是 `lead_rules`（身份、工具、风格、做法层 `PRACTICE`：派活前先核对点名的路径和前提、写给用户的先说结论和要定的事（第一段单独看得懂）、问进度先说整体顺不顺、`project_ask` 每题一件事带背景并写不选推荐的代价；分层拼接，最后接用户追加的负责人做法 `<状态目录>/rules/lead.md`，见 `core/role_rules.py`）加**状态包**（目标与完成标准、话题清单：状态、一句话、交付物，专项记忆（含近 30 天用户删掉的，别记回去）、资料库索引（`COVEY_PROJECT_MEMORY` 没关才有）、风格、自上次唤醒以来的收件箱、近 10 条决定），再是这一轮自己的消息。新会话给全部，续接的会话只给会变的部分（话题清单、风格、收件箱、决定；资料库只给上一轮开始以来新增的，至多 5 行；开着协作时检查表里满足的折成一行）。
  - **会话压缩与重建**：上下文压缩与普通话题对齐，不做 Covey 外部 token 重建或空闲压缩（`compact_butler` 跳过负责人），由各 Harness CLI 按模型真实窗口原生压缩；一旦原生压缩发生（`compactions > 0` 或上下文骤降超 30%），`rules_sent.lost` 触发下一轮自动刷新系统规则并补发完整专项状态包。仅在话题空闲超过 24 小时或切换模型时，`worker` 的 `_start_turn` 经 `settle_session` 清掉会话指针，这一轮新开会话、状态包给全。
  - **工具**：负责人只读（`core/harness.py` 的 `LEAD`，各 Harness 自己落实）：Claude Code 只给内置的 `Read`、`Grep`、`Glob`（`backends/claude/argv.py` 变成 `--tools`；MCP 工具不属内置工具，不受影响），Codex 跑只读轮（`backends/codex/bridge.py`，Bridge 工具服务设成自动批准），Antigravity 带只拒写文件、跑命令和读网址的规则（`backends/agy/home.py` 的 `READ_ONLY_SETTINGS`），DeepSeek Harness 用 read-only 权限预设（`backends/dsh/bridge.py` 的 `LEAD_ARGS`）；再加 Bridge 工具 `topics_list`、`topic_read`、`topics_search`、`repos_list`、`topics_switch`（只发批量换配置卡，用户确认才换，只能换本专项的话题）、`memory_search`（只查本专项和本专项话题的记忆，按非用户本人的一轮读：不读全局的、别的专项的和普通话题的，点名别的专项或不属本专项的话题直接拒绝；`app/butler/butler_memory.py` 的 `memory_search`、`app/butler/butler_knowledge.py` 的 `lead_scope`；这两个在 Antigravity 上按需加载，不占预载；`core/butler_tool_specs.py` 的 `LEAD_SHARED`）和 `project_*`。MCP 配置里有 `COVEY_PROJECT_LEAD`（专项 id）时服务只列这些，管家的列表一个字不变。`project_topic_start`、`project_topic_send` 走 `butler_topics` 的 `topic_start`、`topic_send`（负责人的任务调用时开出来的话题带 `project: {role: thread}`，写在绑定里，第一轮排队之前；同时在做的话题不设上限，风格里也没有“派活”档，旧记录的 `style.spawn` 照读不用）；`project_topic_send` 发给还不在任何专项的普通话题时，先用 `app/project/projects.py` 的 `join_topic`（`by: lead`）把它收进本专项再加话（`app/project/project_tools.py` 的 `take_in`；别的专项的话题、负责人话题、管家、代答话题和用户移出过专项的 `never_auto` 话题拒绝），负责人规则要它派活前先看专项里和私聊里已有的话题，能追加就追加；`project_topic_stop` 停专项里的一个话题（用户对管家说“停掉 T1”，管家用 `project_send` 交给负责人）：先用 `project_cards.stop_tasks` 停它排队和在跑的任务（转给任务进程，同停止专项），再用 `binding.retire_open_questions` 收掉它等用户回答的问题（`cancel_reason: lead_stop`，卡上写“负责人按你的意思停了这个话题”）并把等回答的任务记录记为 `cancelled`；话题仍在专项的话题清单里、算结束，只能停本专项的话题，专项已结束时拒绝，排着的自动重试一并取消（`put_off`）；`project_topic_send` 发给最近一个任务是用户亲手停的话题时拒绝、要负责人先 `project_ask`，负责人这一轮有用户的话（`owner_in`：`turn_source.level` 是用户的，或 `project_loop.present`）、或那是停止专项停的而用户之后对专项说过话（`owner_lead_at`）时照发（`owner_held`）；`project_note`（专项卡上一句，`report` 标要告诉用户的，按风格过滤，叫醒的轮由 Bridge 发笔记原文）、`project_ask`（要用户定的事：写进负责人这一轮的检查点，轮末出问题卡，问题记录带 `origin: project_ask`，`kind` 为 `deploy` 的题用户同意后记部署授权，见[负责人问用户与外发三通道](projects.md#负责人问用户与外发三通道)和[部署攒批与部署授权](projects.md#部署攒批与部署授权)；`project_topic_start`、`project_topic_send` 带 `approval` 时 Bridge 核对后写进交接说明开头）、`project_ask_close`（收起负责人自己的一张还在等用户答的 `project_ask` 卡：用户在别处定了或已过时，记 `cancel_reason: lead_closed` 和原因 `cancel_note`，重画原卡，不算回答、不给授权；状态包每轮列出这些卡，`project_lead.asks_block`）、`project_goal`（负责人写给用户看的目标和完成标准，记在 `lead_goal`，网页专项标题下显示它；记录的 `goal` 仍是开专项时的话，状态包里没写过就提醒一句）、`project_remember`、`project_style`、`project_finish`（还有话题在做时拒绝；专项的每种结束都走 `app/project/project_end.py` 的 `end`，收掉负责人还在等用户答的卡，见 [projects.md 负责人问用户与外发三通道](projects.md#负责人问用户与外发三通道)）写记录的 `notes`、`decisions`、`style`，`project_remember`、`project_style` 的记忆条目写进 `projects/<id>/memory.json`（见下面“记忆”）；`project_answer`、`project_escalate`（问题分流，`COVEY_PROJECT_TRIAGE` 默认开）只在开关开着时列给负责人，关着时直接调也只回答“问题分流没有开”（见下面的问题分流）。`project_answer` 要写 `evidence`，开不开协作都由 `app/project/triage.py` 的 `grounds` 逐条核对；开协作（`COVEY_COLLAB=1`）时多一个 `project_checklist`（目标检查表，纯函数在 `core/project_checklist.py`），`project_finish` 多第三道门 `checklist_gate`（还有没满足的条目或没处理的协作缺口就拒）；同样只在开着协作时，`project_goal` 多可选的 `background`，`project_checklist` 多 `actions`，`project_topic_start`、`project_topic_send` 多可选的 `action`、`item`（项目简报，纯函数在 `core/project_actions.py`：动作的增改校验、不存的状态、话题挂到动作和条目上）；使用者看到的见[负责人对照目标跟进](projects.md#负责人对照目标跟进)和[分流的依据](projects.md#分流的依据)。
  - **记忆** `projects/<id>/memory.json`（`core/project_memory.py`，只用标准库；使用者怎么看见见 [projects.md 专项记忆与资料库](projects.md#专项记忆与资料库)）：条目 `{id, text, kind, source, at, deleted}`，格式和旧版一样；`kind` 是 `decision`、`constraint`、`contact`、`fact`、`style` 之一（负责人工具旧名 `practice`、`pitfall` 记成 `constraint`），`source` 是写进来的那条路定的（`lead`、`owner`、`owner_answer`、`owner_fix`，模型说什么都不算）。
    - **限额与删除顺序**：一条至多 200 字（`TEXT`），问答的一条至多 600 字（`ANSWER_TEXT`）；活条目至多 120 条（`MAX_ENTRIES`）、文件至多 64 KB（`MAX_BYTES`），墓碑至多 20 个、30 天后清掉。超了按 `VICTIMS` 的顺序删最旧的：墓碑、问答（`owner_answer`、`owner_fix`）、负责人记的事实和联系人、负责人记的其他条目、用户自己的话，风格行（用户最后一次定的汇报风格）从不删。删活条目不是丢：连同它的旁路字段写进 `memory-archive.json`（留最近 300 条，`ARCHIVE_ENTRIES`），这个文件读不出来时这次写入失败、记忆保持原样。用户的“删”写墓碑（`deleted` 是删的时间，文字留着），状态包列出近 30 天的墓碑，负责人的 `project_remember` 也拒绝记回去。
    - **旁路与按题留底**：旧版本不认识的东西写在旁边的 `memory-meta.json`（条目 id → `META_KEYS`：出处 `origin`、`asserted_by`、`recorded_by`、层 `layer`、`applies`、`valid`、`superseded_by`、`fixes`），旧版本改写 `memory.json` 丢不掉它们；旧版本不读也不写 meta、archive 和 `answers/`。决定日志（`core/memstore.py` 的 `add_decision`）之前的版本，你答问题卡时每道答了的题记一条决定（`kind=decision`、`source=owner_answer`，条目 id 是问题记录的标识加题号，同一份回答只记一次、删掉的不再记回来）；整份问题记录原样存进 `answers/<token>.json`（`app/project/project_context.py` 的 `keep_record`），条目文字截短了也能查回原文。
    - **一个读口**：开着记忆（`COVEY_MEMORY`）时，专项的话题这一轮和负责人的状态包都读同一个存储（`core/memstore.py`）的规矩、决定、资料：话题按 `app/memory/memory_turn.py` 的名额带，负责人按它自己的三段（规矩 1000、决定 1000、资料 800 字，资料按交给它的问题和用户这一轮的话现查，`app/project/project_lead.py` 的 `store_memory`）。记忆关着时，专项的话题这一轮、负责人的状态包和网页都经 `core/memory.py` 的 `project_view` 读，条目、分段和取舍一样，带一个 `version`（`core/project_memory.py` 的 `version`，增删一条就变，三处同值）。每轮带三段（提示词里的段名是规矩、决定、负责人记的，`app/prompts.py` 的 `PROJECT_PART_HEADS`），各有各的字数：规矩 1000、决定 1000、负责人记的 800（`PART_LIMITS`），一条整条带或不带，哪段用不完，剩下的按 `SPARE_ORDER`（规矩、决定、负责人记的；负责人记的借到后总用量封顶 `REFERENCE_CAP` 1000 字）让给放不下的，一段自己用的那部分不让出去；不属这三段的条目（旧版分进历史一层的）不每轮带。
    - **纠正**：`core/project_memory.py` 的 `fix`（`scope` 改适用范围、`once` 只限当次、`confirm` 确认长期），每次纠正记在条目的 `fixes` 里；网页的 `memory_fix` 已下线，旧版记下的纠正照常读。
    - **兼容与写入**：旧版把条目写在专项记录的 `memory` 字段里，读的时候两处合并，下一次写入把它们搬进 `memory.json`、记录里不再有这个字段。所有写都在专项记录同一把 `record` 锁下（`projects.update`），所以负责人的工具、卡上的“删”和 Bridge 自己记的不会互相覆盖；读不拿锁（每个文件整份替换）。写之前读不出来（权限、IO 错误）就让这次写失败，文件解析不了先改名留底 `<名字>.bad-<时间>` 再按空的继续。专项卡、状态包、`project_remember`、`project_style` 都经这个模块。
  - **资料库与带上记忆**（开关 `COVEY_PROJECT_MEMORY`，默认开，`0` 关，要专项开着；细节在[专项记忆与资料库](projects.md#专项记忆与资料库)）：`core/project_library.py`（只用标准库）管 `projects/<id>/library/` 和 `library.json`；`app/project/project_context.py` 是 Bridge 一侧的接线：专项的话题开工的 `block`（经 `app/prompts.py` 的 `project_block`，新会话进 `bridge_rules`、续接的进 `_with_rules`）、问题卡回答记决定的 `remember_answer`、用户文件进资料库的 `owner_files`、话题每轮产物和交付进索引的 `turn_to_library`、成员每轮回复全文进索引的 `result_to_library`（都由 `project_loop.after_runner` 在任务进程结束后调，任务进程自己不写专项的东西；全文由 `app/artifacts.py` 的 `write_result_file` 写进 `result-files/<任务键>.md`，已有的不覆写，只留底的带 `result_file_kept`、不算产物）。开关关了时这些都什么也不做、什么也不读。
  - **收件箱** `projects/<id>/inbox/<序号>.json`：`{id, kind, thread, label, text, at, taken_by}`（`label` 是写入时话题的 T 号，有才写；开工回执另有 `message_id`），`add_receipt` 写、`take_receipts` 读并标上这一轮（上一个领它的轮没有好好结束的，下一轮重新给；用户自己停掉的那一轮领走的不退回，不会再为它们叫醒，下一轮状态包写一行“上一轮被用户停了，它拿到的 N 条回执没读完”和它逐条拿到的那些（积压时合并领走的只写条数），`gives_back`、`stopped_block`）。一轮最多逐条给 20 条：先给要先看的（`FIRST_KINDS`：协作缺口、扣住的问题、用户的选择、开工、用户在话题里说的话），其余新的优先，显示仍按时间；没逐条给到、又来了一小时以上的（`BACKLOG_SECONDS`），除了要逐条处理的（`WHOLE_KINDS`：协作缺口、扣住的问题、用户的选择、开工、成员问负责人、用户在话题里说的话、成员话题问用户的问题，后两类也是 `rechecks` 叫醒负责人的依据），这一轮一并领走，状态包里按话题合成几行摘要（每个话题各类回执几条、时间范围，`backlog_lines`）：负责人失败或停住几小时后积压的回执一轮读完，不再每 10 秒醒一轮、一轮 20 条地补读；这一轮失败时摘要里的也照样退回。剩下没给到的（一小时内新到的一大批，或超过 20 条的要逐条处理的）写“另有 N 条较早的回执这一轮没给，下一轮接着给”。不会再变的回执（`settled_for_good`：好好结束或被用户停掉的轮领走的、Bridge 了结且领它的那一轮已经结束的）在收件箱超过 300 个文件时由巡检移进 `projects/<id>/inbox-archive/`（`archive_settled`，一分钟看一次、一次最多 100 条：网络盘上 300 条要 6 秒，巡检这一遍等着它）：先整段写进一个新的 `.jsonl` 分段（之后不再改写），再在各自的记录锁下核对内容没变才删收件箱里的文件，中途失败或内容变了的留在收件箱，以收件箱里的为准、下次再移；最新的 200 条不移，别处直接按文件读的协作缺口、开工回执和成员问负责人的回执（管家交回答案时按收件箱文件找它）也不移。归档按专项整份读进内存（分段只追加，读过的不再读；最多留 32 个专项），网页负责人页的“话题做完了”事件收件箱和归档一起读，取最新的 200 条。某一轮领了哪些回执（`taken_by_turn`、`taken_receipts`，汇报去重 `told_already` 和“上一轮被用户停了”用）收件箱和归档一起读，按 id 写回执的（`add_receipt` 的 `receipt_id`）也查归档，不会重写一份。网页一次构建负责人页时，带 `thread` 汇报的那些轮领过的回执只读一遍（`Collector.reported_by`）。谁来写见下面的“续轮与护栏”和问题分流。
  - **一轮的结语** 负责人有任务卡时（管家关着的 `topics` 布局，或旧版本发过的卡），卡和列表预览说它做了什么（`butler_reply.outcome_words`，`lead=True`）：开了或交给哪个话题，否则记了哪句进展或收尾了专项，否则回复的开头。话题区里负责人不出任务卡（下面的“不出任务卡”）。
- **专项卡**（`cards/project_card.py`、`app/project/project_cards.py`，细节见 [projects.md](projects.md#专项卡)）：`record["card"]` 是 `{card_id, message_id, sequence, created_at, generation, digest, wrote_at, closed, old, pending_card_id}`，只由 `ProjectCards` 经 `projects.update_card` 写（单写手，规则 3；sequence 存进这一个字段，不整条记录覆盖，免得盖掉负责人和升级同时写的别的字段）。`board` 钉专项卡时读这条记录的 `message_id`（`app/panels/pins.py` 的 `aimed`/`project_aimed`）；格的名字（手上的事、早晚汇总）在 `core/topics.py` 的 `label_title` 里换成专项名。
- **转成专项、直接开、降级**（`app/project/projects.py`、`app/project/project_clicks.py` 的 `downgrade`）：
  - **转成专项** 开关 `COVEY_PROJECT_UPGRADE`：`off`（什么都不做）、`butler`（不设就是它：管家 `topic_send` 带 `project`，由管家按话的意思判断；不再匹配用户话里的关键词，派发记录的 `upgrade_hint.long_word` 不再写也不再读，旧记录里留着不管；旧值 `word` 照认，意思同 `butler`）、`auto`（再加该话题的轮数 ≥3：`rounds_for_topic` 取该话题派发记录数和用户亲自发起的轮——任务的消息 id 以 `om_` 开头——两者的较大者，不读旧记录的 `rounds`）。触发点是 `butler_topics.dispatch_card` 在 `dispatch_cards.created` 返回后调 `env.projects.consider(token)`（`ButlerEnv.projects`；没放进 `dispatch_cards._created` 是因为那样 `dispatch_cards`、`butler_topics`、`project_cards`、`projects` 会互相导入）。静默进行，卡上有“不要专项”。活专项（`active`）已有 `MAX_ACTIVE`（50）个时先腾位置（`project_loop.make_room`，见下面的“满额腾位置”），腾不出来才不升级。
  - **七步**（`Projects.upgrade` → `advance`，每步成功后在记录的 `steps` 里记一笔，重做时跳过；每一步在记账丢了的情况下重做也无害）：① 记录，id 由派发卡 token 算出（`project_id`，所以同一张卡永远是同一个专项），名字取话题标题；② 负责人话题：topic.json 抄管家的 `topic.json`（管家还没写时照它第一条消息会写的，`app/butler_harness.py` 的 `unwritten_topic`，没有能接 Bridge 工具的 Harness 时这一步失败、下次重做），Harness、模型和预算按 `app/project/lead_harness.py` 的 `binding`（管家点名的、设置的 `lead`、管家的），原话题的工作区，锁工作区，写 `project: {id, role: lead}`；③ 在原话题的 `topic_lock` 里 `set_topic_project(thread)`，记进 `threads`；④ 在 `resource_lock("card", card_id)` 下先把派发记录转 `settled`（`DISPATCH_TRANSITIONS`，`settled_by: upgrade`），再 `adopt_card`，sequence 从派发记录接着走（记录里已经是这条卡就不再 adopt，免得 sequence 退回去）；⑤ 同话题其余活着的派发卡写成“已并入专项 ›”并转 `settled`；⑥ `route_message`：卡和并入那几行的消息指到负责人话题；卡自己的别名也整个改归负责人（`move_topic_message`）：卡上按钮的值写的是负责人话题，点击按别名找话题，对不上就当别的话题的卡不理（`card_routing.py`，accept7 时升级卡的按钮因此全都点不动）；⑦ 写 `start` 回执（`add_receipt`，“接手一个已在进行的事”加话题、用户要的和现在的状况；先看收件箱里有没有，不写两次）。唤醒不在这里：`start` 回执由续轮的 `ProjectLoop` 去排。
  - **崩了怎么接**：`Projects.threads()` 给一个 30 秒一看的后台线程（`resume`），找 `steps` 没记全、60 秒没写过的记录再 `advance`，一直失败的退避到最长 10 分钟。进程内 `_busy` 防止两处同时跑同一个专项。`DispatchCards.write` 在拿到卡锁后重读记录，已经 `settled`（升级或并入了）就不写，免得盖掉专项卡。
  - **直接开** 管家 `topic_start` 带 `project: true`（专项开着即可，不看 `COVEY_PROJECT_UPGRADE`）→ `Projects.start`：记录（id 由请求算出，一次请求一个专项）、负责人话题（同样从主目录启动，用到的仓库是 `topic_start` 的 `repos` 里点名的，负责人只读它们）、`project_cards.created` 发卡（顶上“你问”块，读记录的 `ask`）、`start` 回执（用户的请求原文）；四步同样记在 `steps` 里，卡没发出去也由 `resume` 补。不开话题，由负责人去开。`topic_start` 的 `topics`（用户说要收进来的已有话题，T 号或话题 id）由 `wanted_topics` 在建记录前逐个查：找不到、是管家或代答话题、是负责人或已在别的专项里、超过 `MAX_JOINED` 个的记进 `origin.refused`，其余记进 `origin.topics`，这时步骤是 `JOIN_STEPS`（卡之后多一步 `members`，同整理专项建专项：只写话题的 `topic.json` 和记录的 `threads`，在跑的任务不停，等用户回答的问题不收；分流只管之后出的问题）；工具回复和 `start` 回执都逐个写挂上了哪些、没挂上的和原因。没有 `topics` 的仍是原来四步。
  - **管家工具** `projects_list`、`project_send`（`app/butler/butler_projects.py` 的 `TOOLS`，只在专项开着时列，负责人用不了）；`topic_send` 遇到专项的话题回一句改用 `project_send`（负责人自己给话题加话走 `project_topic_send`，不受限）。`project_send` 的 `topics`（T 号或话题 id）在交给负责人之前用 `wanted_topics` 查、`join_topic`（`by: butler`）收进专项（`take_topics`），回复逐个写收进的和没收进的。
  - **话题转交管家**（`app/butler/butler_asks.py`，专项开着且管家开着）：用户自己的一轮里话题在检查点写 `ask_butler`，一轮结束后 Bridge 在私聊顶层发“↪ T12 转给管家”，再在这条消息上给管家排一轮（来源 `handover`，见[话题转交管家](#话题转交管家)）；谁能交、怎么去重、转不了怎么说见[在话题里说开专项](projects.md#在话题里说开专项)。
  - **降级** 点“不要专项”→ `downgrade`：记录转 `cancelled`（`state_reason: downgraded`，之后 `ProjectCards` 把卡缩成“⏹ 专项已降为普通话题”）；停掉负责人排队和在跑的任务；专项的每个话题（含原话题）`clear_topic_project`（在 `topic_lock` 里，只清自己专项的）；卡消息和并入的几行的别名 `route_message` 指回原话题（直接开的指向第一个话题，没有话题就不指），卡自己的别名也改回去（`move_topic_message`）。每一步重做无害，所以一个降了一半的专项再点一次会接着降完。话题的任务不停，它们是普通话题了。
- **问题分流**（`app/project/triage.py`、`core/triage.py`、`core/project_gates.py`；开关 `COVEY_PROJECT_TRIAGE`，见[配置](configuration.md)；做法、硬闸词表、实验 E2/E4 在[专项的问题分流](projects.md#专项的问题分流)）：专项的话题的选择题先交给负责人。`Questions.triage.route` 在 `NativeQuestions.show`（活问题）和 `CheckpointQuestions.deliver`（检查点、暂停的问题）发卡前调；扣住 = 问题记录的 `triage.state == held`，`status`、`display_pending`、任务记录的 `question_delivery_ok` 都按“没发卡但也不是没投出去”写，`recover_question_delivery` 跳过扣住的。回执和超时归 Bridge 的 `sweep`（任务进程只写自己这道题的记录，规则 8），`project_answer` 走 `submit_answer`，`project_escalate` 和超时走原来的发卡口子。状态只按 `TRIAGE_TRANSITIONS`（`held → answered_by_lead | escalated`）走（规则 4）；记录锁内不发网络请求（规则 1）。
- **续轮与护栏**（`app/project/project_loop.py`；开关 `COVEY_PROJECT_AUTOWAKE`、`COVEY_PROJECT_BUDGET`，见[配置](configuration.md)）：
  - **谁唤醒**：`ProjectLoop`（功能对象，专项开着才起后台线程，启动后等 20 秒让 Bridge 自己先恢复被打断的任务，之后每 10 秒看一遍；每一遍在一个工作线程里跑，60 秒没有进展（看完一道扣住的问题、看完一个专项都算）就记一行 `project loop stuck … at: project:<id>`、丢下它，下一遍换新线程，在旧线程结束前不再看它卡住的那个专项；丢下的那一遍回来后什么都不写（不唤醒、不停、不收起）；还卡着的旧线程到 3 个先等，最多 300 秒；一遍超过 10 秒记 `project loop slow`，5 分钟至多一行。线程只有一条，卡在网络盘上一次，唤醒和 3 分钟到期转给你就一起停到重启。收件箱里已被好好结束的一轮领走的回执不会再变，每个进程只读一次：几个专项的收件箱各有上百条回执，每一遍都重读会开上千个文件）对每个 `active` 专项：有没人读过的回执（收件箱里没被领、或领它的那一轮没好好结束，即 `take_receipts` 的判定）、负责人没有排队、在跑或等用户的任务时，入队 1 个唤醒轮——和负责人话题里的任何消息一样走 `enqueue_chat_job`，消息 id `lead-<专项 id>-<n>`（`n` 数在记录的 `wakes` 里；先记数再入队，丢一个下次再找，不会重复），消息内容只有 Bridge 的一句说明，状态包和收件箱由 `lead_turn` 自己加。`start`、`owner_choice`（用户在停住卡上的选择）和 `question`（扣住的问题）回执总是唤醒（只要专项开着，`project_loop.ALWAYS_WAKE`）；其余都要 `COVEY_PROJECT_AUTOWAKE` 开着，设成 `0` 时它们留在收件箱，等负责人下一次被用户叫起时一起读，专项没有别的在排队、在跑时照常按空闲天数收起（`look` 里的 `resting`，不然它一直“在做”、永不收起）；负责人规则（`app/project/project_lead.py` 的 `NOT_WOKEN`）和 `project_topic_start` 的说明（`core/butler_tool_specs.py` 的 `lead_tools`，Bridge 把开关交给负责人的 MCP 服务）也照实说话题做完不会叫醒它。重启后同一遍查找就把盘上的未领回执重新入队。开协作时普通回执合批：最新一条到了 `COVEY_PROJECT_BATCH_SECONDS`（默认 20，`0` 不攒）秒没有新的才叫醒，最早一条最多等 4 倍（`ProjectLoop.look` 里的 `settling`）；`start`、用户在停住卡上的选择马上叫醒；扣住的问题、`collab_gap` 短合批（最新一条 5 秒没有新的再叫醒，最早一条最多 20 秒，协作关着也是），`collab_answered` 不叫醒、也不参与计时。开着话题优先（`COVEY_TOPIC_FIRST`）时叫醒再收窄（`rousing`、`gathering`）：`joined`、`left` 不叫醒；`owner_said` 只在别的成员话题有排队或在跑的任务时叫醒，负责人还有没答的 `project_ask` 卡时它和 `asked` 每张卡另叫醒一次（`rechecks`，核对后收掉过时的卡）；叫醒的回执全是正常做完的 `thread_end`、别的线还在跑时最多等 2 分钟，不要协作开关；失败、被停、停滞、扣住的问题、开工、用户的选择照旧马上叫醒（[专项 · 回看和叫醒](projects.md#回看和叫醒)）。
  - **回执谁写**：`thread_end`（专项的话题的一轮结束：任务号、状态、`turn_summary` 的摘要和全文路径）和 token 累加都由 **Bridge** 在任务进程退出后写（`butler_relay.after_runner` 的第一步调 `project_loop.after_runner`，所有任务结束的路径都经过它；规则 8 让任务进程只改本任务的卡和记录，写别的专项的收件箱和记录不算在内，所以放 Bridge 这边，旧任务进程也一样有回执）；`owner_said`（用户在专项的话题里直接说话）在 Bridge 收消息处（`app/app.py` `handle_event`）写；`stalled` 由循环写。`question` 由问题分流（`app/project/triage.py` 的 `sweep`）写，问题转给用户时由 `triage.escalate` 标成已处理（回执的 `done`，`project_lead.settle_receipt`：不再叫醒负责人，还没拿到它的负责人轮次也不再拿）。回执一律经 `add_receipt`。开着话题优先时，排了自动重试的失败不写 `thread_end`（记进专项记录的 `retry_held`，重试那一轮结束写它自己的；重试不会来了由 `ProjectLoop.held_ends` 补写），成员话题没变化的回看轮（`revisits.quiet_turn`）也不写。协作的咨询轮不写 `thread_end`、不进资料库；它的 token 由 `consult_tokens` 记进汇总方现在所在的专项，汇总方不在专项时记进被问的协助方所在的专项，按任务键只记一次（`token_jobs`）。
  - **用户触发的轮**：负责人话题里 message id 不以 `lead-` 开头的轮（用户引用专项卡回复、网页上对负责人说、管家 `project_send` 转交、回答的续接）。它入队时（`submission.enqueue_chat_job` → `project_loop.owner_turn`）把 `wakes` 的连续计数、短时高频记录、空转与连续失败计数清零、清掉停滞标记，并把因护栏（`tokens`、`wake_idle`、`wake_loop`、`wake_failed`、旧 `wakes`、`stalled`）或用户点了停止专项而停住的专项恢复成 `active`；`tokens` 停住的从已用的数目重新开一份预算（`token_floor`），否则下一遍就又停了。用户在专项的话题里说话（`owner_said`）也清连续计数。
  - **Bridge 自造的消息 id**：唤醒轮的 `lead-<pid>-<n>` 和管家转交用的别名 `project-lead-<id>`（`projects.own_message`）在飞书里没有：回复不引用它（`core/topics.py` 的 `context_for_topic` 把 `reply_to` 留空，答案是聊天区的新消息），答案顶上也不画“你问”块（`app/turns/answer_cards.py` 的 `asked`）。负责人哪一轮都不发任务卡（下一条）。管家 `project_send` 转来的那一轮消息 id 是 `main-<token>`，飞书里也没有：答案顶上的“你问”块（和头像行的点击）打开管家那一轮接的用户原话（`app/turns/answer_cards.py` 的 `owner_message` 按 token 读这次请求的记录 `main-thread/opened/<token>.json`，取管家任务的消息），读不到就只有字、没有链接。
  - **不出任务卡**（用户定的）：话题区里负责人的每一轮都是安静轮、都不发任务卡，不论谁触发（唤醒、用户引用专项卡或负责人的回答、网页、管家 `project_send` 转交、回答的续接、重新排队的补充、重试）：放置表 `area` × `lead` 的 `task_card` 是 NONE，`placement.quiet` 对这一格不看消息 id，`submission` 把卡压着（`card_deferred`），`Cards.reveal` 跑过 `CARD_AFTER` 也不发，`TaskControls.requeue` 对旧版本发过卡的轮也不再建卡（`placement.cardless`）。负责人在做什么看专项卡的“负责人”一行；停止专项按话题别名把停止转给没有卡的安静轮。私聊里能看到的只有答案（顶层新消息，说话人“专项「名」· 负责人”）、该报的汇报和没做完的轮的一句话（`app/butler/quiet_delivery.py`）；只有用户自己的飞书消息有表情。管家关着时（`topics` 布局）照旧。
  - **护栏**（全是机械检查）：专项 `paused` 且 `state_reason` 写 `tokens`、`wake_idle`、`wake_loop`、`wake_failed`、`stalled`（历史记录里的 `wakes` 仍兼容识别与恢复），之后不再唤醒，专项卡的“负责人”一行写“停住了 · 原因”（`projects.reason_words`）。`COVEY_PROJECT_ASK` 开着（默认）时还发一张停住卡问用户继续、收尾还是停（见[专项停住后问用户](projects.md#专项停住后问用户)）；`COVEY_PROJECT_STALL_SECONDS` 能调小停滞的时间。
    - token：负责人和各话题任务的合计（任务的输入含缓存加输出，子任务算在内）每个任务结束时累加进 `tokens_used`，每个任务只算一次（`token_jobs` 记键），专项卡上写“token N”；只在部署设了 `COVEY_PROJECT_BUDGET`（旧名 `COVEY_PROJECT_TOKENS`）时到了才停，默认没有上限（用户定的：不按 token 总量停整个专项，也不请停话题、不发停住卡）。
    - 唤醒：不对正常多线推进设每小时或每天的总轮数硬上限，只拦真正异常的三类情况并分别写入对应原因：
      - 连续空转（`wake_idle`）：正常结束的叫醒轮（`after_runner`，和 token 一起只记一次，`idle_turn`）既没有 `acted` 行（开话题、加话、停话题、替答、转交、提问、收起提问、更新检查表/简报、更新目标/背景、维护专项记忆、调整风格）也没写笔记，且不是正常的看回执等待（`watchful_wait`：消费了非失败的外部进展回执，没有 `stalled`/`question`/协作缺口等待办催促，且仍有成员话题在跑、待重试、约了回看或等用户回答），记一次空转；无人介入连续 6 次空转，或最近一小时累计 12 次空转，停；有效动作或正常看回执等待都让连续空转归零。
      - 连续失败（`wake_failed`）：叫醒轮以失败或非用户停止的异常状态结束（且没有待跑/已入队的自动重试接管）时累加连续失败计数，不计入空转；连续 6 次失败停；任一轮正常结束后归零。
      - 短时异常高频（`wake_loop`）：最近 10 分钟（`LOOP_WINDOW`）内自动唤醒满 12 次（`LOOP_WAKES`）时熔断，防回执消费异常或高频来回死循环。
      - 用户自己的一轮、他在场的叫醒轮、他在成员话题里说话、停住卡上点继续都把上述各计数清零；他停掉的叫醒轮不算。旧记录没有 `idle`、`idle_recent`、`failed` 按 0 读。
    - 限流或后端起不来时不叫醒（`project_loop.limit_wait`，不停专项、不算唤醒次数）：负责人最新一轮因限流、额度用完或模型服务临时故障（`auto_retry.OTHER_CODES`）失败，它的自动重试还没入队（`pending`、`submitting`）时不叫醒，等那次重试（额度命令或 Claude Code 说了恢复时间就在恢复后）：它和负责人的每一轮一样取收件箱，期间来的回执一轮读完；叫醒会作为话题里的新消息把重试取消，再在同一个限额上失败。重试过点 10 分钟（`LIMIT_REST`）还没跑就不再等。没有重试要来（阶梯用完、Harness 不重试、网关额度用完）时，那一轮结束后 10 分钟内不叫醒。负责人的模型用的网关额度被 hold（`core/quota_hold.py` 的 `blocks`）时也不叫醒，直到恢复或到复查时间。负责人最新一轮以下一轮也一样会失败的原因结束（`project_loop.stuck`：安全拒绝、模型不可用、登录失效、账号被拦，或什么都没做成、0 步 0 token 的通用失败）时，和后端起不来一样按 1、3、10 分钟的阶梯等（否则每 10 秒左右叫醒一次，每次都同样失败，直到唤醒次数到上限、整个专项停住）。负责人最新一轮后端没起来（登录检查失败、后端程序不可用、启动出错，记录写“后端初始化失败：…”；或任务进程没起来 `start_failed`，`project_loop.backend_down`）时，按最近连着几轮没起来，在最新一轮结束后 1、3、10 分钟内不叫醒（`DOWN_LADDER`，3 轮以上都是 10 分钟）；到点叫醒的那一轮就是试后端好了没有，第一轮起来的读完全部回执。叫醒轮没起来、而它之前那一轮也没起来（一小时内）时，不往用户那里回“后端暂不可用”、不发恢复卡（`project_loop.failure_held`，日志记 `backend startup notice held`）：一段起不来只在第一轮告诉用户；用户自己的一轮照常告诉。那一轮结束后才来的开工、用户在停住卡上的选择（`OWN_WAKES`）照样叫醒一次；用户在负责人话题里说话是他自己的一轮，不经这里。开始等和等的东西变了时记一行 `project wake held project=… why=retry|rest|quota|down until=…`。
    - 停滞（要 `COVEY_PROJECT_AUTOWAKE` 开着）：只管**有活没动**。专项 `active`，还有负责人能推动的事（负责人或话题有排队的任务、有没读的回执，`project_loop.movable`），没有任务在跑，距上一次动静超过 30 分钟，写一条 `stalled` 回执（唤醒负责人提醒一次）；再过 30 分钟仍没有动静就停。“动静”是话题任务结束、用户触发的负责人一轮结束、收件箱来了 `stalled` 以外的回执、专项开始；唤醒轮自己不算。任务在跑不算停滞；只在等用户回答的任务或问题不算停滞（用户看得到问题卡，负责人没事可做），这时和没有要做的事一样按空闲算：等满空闲天数也收起（问题卡还在，用户一答就展开）；**没有要做的事不提醒、不停住**，只按下面的空闲算。
    - 空闲收起：没有要做的事（同上）、也没有动静，满 `COVEY_PROJECT_IDLE_DAYS` 天（默认 7，可写小数试用；不是正数用默认）就收起：状态仍是 `paused`，`state_reason` 写 `idle`（`projects.IDLE`，不新增状态，`PROJECT_TRANSITIONS` 不变），记录多一个 `idle: {at, days}`；不弹停住卡、不发问题卡（`ProjectLoop.rest`，不走 `pause`）。专项卡缩成一行“收起 · N 天没有新的事 / 有新的事会自动展开”（`ProjectCards.fold`，不关闭，不受 12 天重发影响）。用户在负责人话题里说话、在专项的话题里说话（`heard`）、管家 `project_send` 转来新的事（都经 `reopen`）时回到 `active`，下一次刷新把整张卡画回来；`idle_reopened_at` 让它在又有动静前不会再次收起。`idle` 算 `RESUMABLE`，不算守卫停住（`GUARD_REASONS`）。
    - 满额腾位置：活专项已有 `MAX_ACTIVE`（50）个时，新开（`Projects.start`）、转成专项（`upgrade`）、整理专项的建（`gather`、`tidy_apply` 的建、`tidy_clicks` 的建）和拆先调 `project_loop.make_room`：在做的专项里同样“没有要做的事、或只在等用户回答”（`resting`，和上面空闲收起同一个判断）、至少 `ROOM_IDLE`（一天）没有动静（`quiet_since`）的，收起最久没动静的那个，`idle` 记 `{at, days: 实际空了几天, by: room}`，其余同空闲收起。一个也收不了时返回拒绝的话，点名最久没动静的三个（`quietest`）。整理专项的提议只看能不能腾（`room_possible`，不改记录）。都只写记录，不发飞书（规则 1）。
    - 收尾与重开：专项只由负责人的 `project_finish` 记成 `done`。整理专项把已有话题收进来建的专项（`origin.kind` 是 `tidy`）在用户还没对它说过话（记录的 `owner_lead_at`：负责人话题里他的一轮或补充、管家 `project_send`、网页、停住卡上的点击，都经 `project_loop.owner_spoke`；他在成员话题里说话 `heard` 只记 `owner_at`，不算）、负责人也没开过或派过话题（`acted` 里的 `start`、`send`；停话题、替答、转交、提问不算）时，`project_finish` 拒绝（`project_tools.finish_gate`，W2-C 收紧），开工回执也写明“收进来的话题做完不等于专项完成”：此前拆出的专项在建好 5 秒后的第一次叫醒里就被收尾了。用户又对 `done` 的专项说话（负责人话题 `owner_turn`、管家 `project_send`、网页说话和重开，都经 `project_loop.owner_spoke`）时回到 `active`（`unfinish`；在专项的话题里说话 `heard` 不重开已收尾的专项）：记录的 `reopened` 记下时间和上次的结论，负责人下一轮的“专项状态”多一行“重开”；`state_job`、`conclusion_message_id` 清掉，专项卡的 `closed`、`digest` 清掉，下一次刷新在原处把整张卡画回来。管家快照列出 14 天内做完的专项（`butler.DONE_SHOWN`），`project_send` 能转给它。负责人的工具在不是 `active` 时的拒绝写清下一步（`project_tools.ended_words`）。`cancelled` 仍是终态。
  - **唤醒轮的回复默认不发，提问出卡、进展发笔记原文**（WAVE12 C4、C5）：唤醒轮和负责人的其他轮一样算安静轮（见上面的“不出任务卡”）：不显示任务卡，没有表情。用户不在场的唤醒轮（`project_loop.woken`：消息 id 是 `lead-…` 或来源是 `wake`，且没有用户的补充进来）做完或停在 `project_ask` 的问题上时，已授权回复保存、记为已送达（`TurnDelivery.silent`：`send` 直接返回），所以重投不重试、恢复卡不把它当未送达；停在问题上的照常出问题卡（`deliver_questions`，出卡失败照常写“问题控件发送失败”并提示重新投递）。用户不在场的唤醒轮失败或被打断时（`project_loop.failure_held`），顶层不说、也不发恢复卡：没人在等它，它领走的回执退回收件箱（`project_lead.gives_back`），循环按 `limit_wait` 的节奏再叫醒负责人（有自动重试先等重试），记录照样是失败，网页和专项卡看得到；日志记 `wake-up failure not told`（中断的记 `wake-up stop not told`）。只有下一轮也会照样失败、得用户自己处理的（后端起不来、登录失效、模型不可用、安全拒绝、账号被拦、额度用完，`project_loop.needs_owner`）照旧在顶层说一句并发恢复卡，一小时内同类的后面几轮不再重复说；一直失败的由连续 6 轮失败的唤醒护栏停住专项、发停住卡。专项不在 `active`、用户中途插过话、用户自己开的那一轮，照旧告诉。用户停下的轮和被拒的轮照旧在顶层说一句。这一轮用 `project_note` 记了 `report`、且按风格该报的笔记（`project_lead.reportable`；`project_finish` 的收尾也算），由 `project_loop.report_out` 把笔记原文合成一条发到回复本该去的地方：负责人头像行打头的卡（`report_card`，和负责人答案卡同一个样子），做不出或被拒收时是“专项「名」负责人：”加原文的 Markdown（幂等键 `lead-report-<任务键>`；卡片记为这一轮的 `answer_message_id`；风格 `each_thread`、`verbose` 附一行这一轮做了什么，来自专项记录 `acted` 的 `whats`）；笔记说的是成员结果、而那一轮的结论用户已经或将要从回带收到时（`told_already` 现读成员轮的回带记录：`pending`、`submitting`、`sent`、`uncertain` 都算，`failed` 不算），不再转述。开了话题、加了话、停了话题、答或转交了问题这类动作不再让整段回复外发。用户的话中途作为补充进了这一轮（`app/steer/steering.py` 的 `deliver_steer` → `project_loop.owner_steered`，补充发出前先写 `owner_present`，确定没送出时撤回），这一轮按用户在场算（`project_loop.present`）：回复照常发，派出去的活按用户在场的轮回带，叫醒次数清零。叫醒轮的来源是 `wake`（`ProjectLoop.enqueue` 经 `turn_source.stamp` 盖章，`answers_questions` 为否），开跑时不关负责人还在等用户回答的 `project_ask` 题；负责人停在这种题上时 `project_loop.lead_busy` 不算它忙，成员回执照常叫醒，分流照常交给它（`lead_free`：不忙、没被护栏停、不在限额等待里；接不住的题 0 秒给用户）。
- **维护** `projects/` 里状态是 `done`、`cancelled` 且 180 天没改的记录连同 `projects/<id>/` 一起删（`ProjectRecords`，`remove_projects`），`projects/.locks/` 归 `Locks` 规则。
- **网页工作台同步**（配了 `COVEY_WEB_CONFIG` 且文件就绪时自动启用）：`web-push`（快看）、`web-pass`（全量）、`web-inbox`（取操作，交给各自的车道做）、`web-touch`（刚操作过的话题马上单独推）、`web-reread`（快看读卡住的话题换线程重读，有界）五条受监管线程，把专项、话题（含管家和专项负责人）、一轮（含过程和用量）、问题推给网页，取回网页上的说话（含对管家、负责人说）、答题、停止、重开、记为看过、作废一条专项记忆；未配置网页时不启线程。不持锁发请求，操作先记 `<state>/web/inbox.json` 再执行，不重放；说明和配置见[网页工作台](web.md)。

## 多参与者协作（开发中，默认关）

一件交付由几个参与者共同办成：用户点名几位，参与者带着各自的上下文往返，由一个汇总方交出一份带出处的结论，用户不用转述。本节是它的契约：参与者、交付和来源的语义，协作记录与状态机，执行闭环，轮次来源和各消费者的统一行为，能力与预检，两端，话题转交管家，开关、兼容与回退，示例消息流。已落地：兼容基线（`core/turn_source.py` 轮次来源、行为表、来源等级、开关 `COVEY_COLLAB`；`core/collab.py` 交付归属 `route`、两张状态表、限额、幂等键；出队处和任务进程开跑处的来源闸）和执行闭环（`core/collab_records.py` 协作记录，`app/collab/collab_flow.py` 发起、派发、落账、续接、到期、停止、对账和对外的操作，`app/collab/collab_checks.py` 预检，`app/collab/collab_channel.py` 咨询通道，硬只读 `CONSULT`）。两端也已落地：网页的协作条目和操作，飞书的协作卡（`cards/collab_card.py`、`app/collab/collab_cards.py`），见[两端](#两端)。负责人这一侧（目标检查表、收尾门禁、回执合批、咨询轮计预算、答题依据校验）也已落地，写在[专项](#专项)一节。

### 参与者、交付与来源

- **参与者**：能被点名、带着自己的上下文回答的一方，身份就是稳定的话题 id（`core/collab.py` 的 `Participant`）：管家（槽 0 的 `butler_topic_id`，同时做几件事的其余几个槽不算）、负责人（`lead_topic_id`）、话题（普通话题、专项的话题）。角色从记录读（`core/butler.py`、`core/projects.py`、topic.json 的 `project.role`），不建名册；换模型、压缩、换原生会话，身份不变。话题本身就是参与者：被问时在从自己原会话分叉出来的临时只读会话里答（[咨询通道](#执行闭环)），原会话不动，答完它原来的目标、任务和最近交付都不变。首版只在用户的私聊里，代答话题和群里的话题不参与。
- **交回**：话题转给管家时要回结果（检查点 `ask_butler` 带 `"back": true`，[话题转交管家](#话题转交管家)），管家这一轮开的话题或交给的已有话题就是协助方，发起话题是汇总方。这种咨询的 `mode` 是 `topic`：协助方用它自己话题里的一轮答，不进咨询通道、不分叉，那一轮照常是它自己的交付（有任务卡、话题串、看板）；记录写 `hand_back`，协作 id 用 `collab_id(用户那句话, 汇总方, ["hand-back"])`，同一轮管家挂上的几个话题（最多 3 个）进同一条。
- **交付与汇总方**：每次协作只有一个汇总方（`integrator`，记录里的一个参与者），对用户交那一份结论；其余是协助方（`helpers`）。汇总方是这一次协作上的责任，不是新角色：已有话题里请人帮忙，原话题就是汇总方。专项负责人对专项的目标负责，和某次协作的汇总方是两层，不各发一份相同的总结。
- **来源**：谁说的（`asserted_by`）和谁写下的（`recorded_by`）是两个字段，不合成一个；取值 `owner`、`butler`、`lead`、`topic`、`bridge`（`core/turn_source.py` 的 `PARTIES`）。来源等级 `level` 只由 Bridge 按真实入口写（`provenance`）：用户说的、而且出处是 Bridge 自己收进来的（飞书消息或网页 `say` 的消息 id、问题卡的 token），才是 `owner`；其余都是 `agent`，模型写的“用户同意了”也是。模型的工具参数里没有 `level`，把 `asserted_by` 写成 `owner` 也换不来更高的等级。转述用户的话引用同一个出处，不另起一条，免得越转越像“大家都确认过”。

### 忙时快问

话题在跑一轮长任务时，用户在话题串里问一句“进度怎么样了”，原来要作为补充等这一轮自己读到、做完才答（Antigravity 要等当前一步做完，几十分钟常见）。开着协作（`COVEY_COLLAB=1`）且没设 `COVEY_QUICK_ASK=0` 时，这样的一句由 Bridge 起一次只读咨询先答（`app/steer/quick_ask.py`）：

- **判定**（`core/quick_ask.py` 的 `status_query`，宁可漏判）：40 字以内、只有一个分句（句中没有标点和空格，句末的问号不算），带问进度、现状、结论的词，不带任何要它改做什么的词（改、加、删、停、继续、顺便、部署、能不能……，以及 `core/steer.py` 的 `URGENT`、`core/memory.py` 的 `CUES`），没有链接、路径、代码、别的话题的 T 号；拿不准一律不算，照旧作为补充交给在跑的任务。
- **哪些消息**：用户私聊里、用户自己发在话题串里的（不是引用直达、没有附件）；话题是能被咨询的普通话题或专项的话题（`helper_refusal`：Harness 声明 `collab` 和 `read_only`，不是代答、不在设备上）；它有一轮在跑、已跑满 60 秒；同一个话题同时只有一次快查。都满足才在答题截取之后、写话题记录和排队之前截下（`app/app.py` 的 `handle_event`，判定只看用户自己写的那句，不含话题起始消息的背景），收消息账本记去向 `quick_ask`，用户那句话上加 OnIt。
- **怎么答**：一轮协作咨询（轮次来源 `collab_ask`，硬只读、没有检查点），在它自己的咨询通道里跑（`quick-<id>` 当协作 id，没有协作记录、不发协作卡、不排续接），和话题在跑的那一轮并行；消息里是用户的问题和 Bridge 读到的在跑任务的实时进展（`app/turns/stuck_check.py` 的 `facts`：阶段、最近动静、最近几步），因为分叉只到这一轮开始之前。话题本身的记录、会话、在跑的一轮都不变。
- **答完**：协作的收尾（`Collaboration._after_runner`）把它交给快查（`QuickAsk.settle`），只用已授权的回复（规则 5），先在记录里写答过了、再在话题串里发“只读快查”卡（规则 1，没发出去不重发）：答复、一行“这是只读快查：没有打断在跑的 #N，你这句话也没有交给它”和「交给它补充」，用户那句话上加 DONE；卡没发出去时不重发，改把用户那句话照原样交给话题（见下一条），不让它丢。没答上（这一轮失败、10 分钟没跑起来、30 分钟没答完，协作线程每次巡检时看；迟到的答复不再用）：马上把用户那句话照原样交给话题，卡上写没查到和交给了哪里。
- **交给它补充**：只认用户、点一次；Bridge 把用户那句话照原样再走一遍消息入口（`handle_event(..., again=True)`：它到达时已经过了答题截取和快查，这次两样都跳过）：在跑就作为补充交给它，没在跑就排成下一轮；卡上改成交给了哪里。
- **记录**：`<状态目录>/quick-asks/quick-<id>.json`，只有 Bridge 写，锁内只改记录、锁外发卡；答完的留 7 天。

### 协作记录与状态机

- **记录** `<state>/collab/<id>.json`（派发的实现写；只有 Bridge 写，`record` 锁内不发网络请求，规则 1）：`id`、`chat_id`、`root`（根请求：用户发起这次协作的那句话的消息 id 和任务键）、`goal_rev`（汇总方那时最新一轮用户的话的任务号：用户中途改了要求，旧的答复不当成新要求的答案）、`integrator`、`helpers`、`asks`、`state`、`stopped_by`、`created_at`、`updated_at`。`asks` 每条是 `id`、`to`、`from`、`number`（1 咨询，2 澄清）、`text`、`state`、`job_key`、`reply`（正文、证据、出处话题的轮次和核查时刻、产物版本）、`deadline`。
- **幂等**：`collab_id(根请求, 汇总方, 协助方)` 同一句话、同一组人永远是同一条（协助方不分先后），再提交一次找到的是原来那条；`ask_id(协作, 对象, 第几次)` 每位只有咨询和澄清两次（`ASKS_PER_HELPER`），重复提交不重复派发。
- **一次咨询的状态**（`ASK_TRANSITIONS`，规则 4，终态不回退）：

  ```text
  checking 待校验 → queued 排队 → taken 已接手 → replied 已答复 → read 已被汇总方读取
  checking、queued → not_taken 未接手；checking、queued、taken → failed 失败、cancelled 已取消；queued、taken → expired 到期
  ```

  - 待校验：准入、共享范围、能力预检（见下），不过就是未接手，写原因。
  - 排队：进协作待办，等接收方手上的一轮安全结束再开，不走补充强插；用户排着的话先走。
  - 未接手：接收方在等用户回答（不消费那道题、不代答）、已停止（不唤醒）、能力不够、版本不支持。
  - 已答复：答复按 `verified_reply` 存，带证据、出处话题和核查时刻；可以是“不知道”“缺材料”。
- **一次协作的状态**（`COLLAB_TRANSITIONS`）：`open`，到汇总方交出结论是 `done`，用户停了（或汇总方续接两次都没完成，`stopped_by` 是 `bridge`）是 `cancelled`。
- **限额**（首版默认，试点后再调，都在 `core/collab.py`）：用户点名最多 3 位协助方（`HELPERS_NAMED`，多了发起前就拒，什么都不发），不是用户点名的最多 2 位（`HELPERS_DEFAULT`）；协助方不再去问别人；排队最多 10 分钟（`QUEUE_SECONDS`），整次 30 分钟（`WINDOW_SECONDS`），这两个时限可用 `COVEY_COLLAB_QUEUE_SECONDS`、`COVEY_COLLAB_WINDOW_SECONDS` 调（`core/collab_records.py`）。咨询轮的 token 记进**一个**专项：汇总方所在的，否则被问的协助方所在的（`project_loop.consult_tokens`，按任务键只记一次）；不两边各记，话题本身没有预算。
- **停止、到期、重启**：
  - 用户停这件事：协作 `cancelled`，它下面排队和在跑的咨询轮停掉，接收方别的工作不动；迟到的答复留档，不唤醒任何人。
  - 到期：那次咨询 `expired`；汇总方拿已有的答复和缺口接着做，不把用户原来的工作标成失败，也不自动去问用户。
  - 重启：按记录对账，记了 `taken` 而任务已结束的按任务终态补；不重跑模型来补投递，重投只发保存的答复（规则 5）。
- **投递边界**：咨询轮的答复只回到协作记录和汇总方：不发到私聊顶层、不占接收方答案卡的结论位置、不算接收方“有结果”、不改它的话题要点和完成标准、不进专项回执的“做完了”；接收方的话题串里只多一条“已协助 T3”的回执。汇总方的续接轮是汇总方自己的交付，照它的放置表发。

### 执行闭环

`app/collab/collab_flow.py`（`COVEY_COLLAB=1`；关着时不起线程、不加规则行、不读不写任何协作记录）：

- **发起**：两个入口共用一套校验、预检、幂等和状态机，不双轨。
  - 检查点：用户在普通话题（或专项的话题）里亲自发的那一轮（`direct`：飞书 `om_…` 或网页 `web-…`，来源是旧来源或 `owner`，不是自动重试），规则里多一行 `RULE`（`turn_note`，只在 Harness 声明了 `collab` 时），模型在检查点写 `collab_ask`：`[{to, question}]`（`to` 是 T 号、`管家` 或 `负责人`）。Bridge 在任务进程结束后读（`Collaboration.after_runner`，经 `app/turns/detached.py` 的 `collab_after`），只认结束得好（`done`、`waiting_user`）且回复已授权的那一轮。用户原话里点了某位的 T 号，算用户点名。
  - 操作：`Collaboration.start(ctx, chat, root=, integrator=, asks=, owner_named=, asserted_by=)`、`clarify(ctx, collab_id, helper, question)`、`stop(ctx, collab_id, by=)`、`view`、`of_chat`，给网页和飞书卡片直接调用；交付归属照 `collab.route` 先定好再调。
  - 根请求是用户那句话的消息 id，`collab_id(根请求, 汇总方, 协助方)` 再提交一次找到的是原来那条。汇总方的话题串里多一行“🤝 协作 xxxx：已请 T5 协助；T7 未接手（原因）”。
- **预检**（`app/collab/collab_checks.py`）：发起时（`admission`）只在用户私聊（规则 11 的 `agent_chat`，群和代答都不行）、开关、汇总方的 Harness 在这台机器上启用了（不要求声明 `collab`）、不在设备上；人数：用户点名的最多 3 位，没点名的最多 2 位，多了什么都不发。每位协助方（`helper_refusal`）：不是自己、同一个私聊、不是代答话题或咨询通道、没下线、不在设备上、Harness 声明 `collab` 和 `read_only`、在别的专项里只在用户亲自点名时。不过的那位是 `not_taken`，写原因。每一位都不过时不发起（`ALL_REFUSED`）：不建记录、不发协作卡、不排续接轮，汇总方的话题里一行“⚠️ 没有发起协作：……要问的都问不了，T5 不会接着汇总”；汇总方那一轮的规则（`RULE`）事先写明哪几类问不了、都问不了时不会叫它接着做，所以它回复里先把自己查得到的写全（以前两位都在不支持的 Harness 上时，照样出“0/2 已答复”的卡，又白跑一轮汇总）。忙、在等用户回答、没开始过、被用户停了这几种是此刻的状态，不算“问不了”，照旧发起、派发时记 `not_taken`。
- **咨询通道**（`app/collab/collab_channel.py`）：每个（协作，协助方）一个临时话题目录 `topics/collab-<协作>-<协助方摘要>/`（`core/collab.py` 的 `channel_id`；`core/butler.py` 的 `CHANNEL`：没有话题串、没有 T 号、不上看板、不回带、卡片寻址不到），有自己的 `history.jsonl`、会话指针和任务记录，`topic.json` 抄协助方的绑定（Harness、模型、工作区）。咨询轮在这里跑，从协助方当前的原生会话分叉（`fork_start`：Claude 遇到协助方正在跑的一轮或等着的回退，用那一处的 `keep` 作 `fork_at`，只读、不删标记；Codex 只在协助方没有在跑时 `thread/fork`）；没有能分叉的会话时从协助方最近的话题记录开新会话，证据级别写“话题记录（无原会话）”。分叉了什么写进这一轮自己的任务记录（`collab_evidence`）。协助方的会话指针、历史、回退标记、任务记录和最近交付，管家的快照记录、分路账本、压缩请求，负责人收件箱的 `taken_by`，一样都不动（问管家时带一份不保存的快照 `take_snapshot(save=False)`，问负责人时带一份只看不取回执的状态包 `project_lead.read_only_pack`）。
- **派发**（`dispatch`，发起时一次，之后 `collab` 线程每 15 秒）：协助方空闲才派：先把咨询记成 `taken`（消息 id `collab-<咨询>`，`core/collab.py` 的 `ask_message`），再在通道里 `enqueue_chat_job(source=turn_source.make(ASK, …))`；协助方有排队或在跑的任务就留在 `queued`（不当补充插进去，用户排着的话先走）；在等用户回答、从没开始、最近一轮被用户停了（`core/jobs.py` 的 `stopped_by_owner`：不管那一轮是谁交给它的，负责人派活的护栏也用它）就是 `not_taken`，不碰那道题、不唤醒。咨询轮没有任务卡，结果静默落账（`own_delivery` 为否）。
- **落账**（`settle_ask`）：咨询轮 `done` 且回复已授权（规则 5，`load_authorized_reply`）是 `replied`，存答复原文、证据（分叉还是话题记录、截至协助方的哪个任务）和当时的 `goal_rev`；协助方的话题串里多一行“🤝 已协助 T3：…（只读咨询：本话题的会话、记录和手上的事都没有动）”。失败或中断的那一次由协作记录用同一个咨询再排一次（`RETRIES` 1，消息 id 加 `-r2`），不走恢复卡和自动重试；再不行是 `failed`。
- **续接**（`advance`）：没有咨询在等时，给汇总方排一轮 `collab_reply`（消息 id `collab-<协作>-reply-<n>`），带用户原话、每位的答复和证据、没答上的原因；这些咨询记成 `read`。续接轮是汇总方自己的交付（照它的放置表发）；它可以对同一位再澄清一次（检查点再写 `collab_ask`，第 2 次，`clarify`）：协助方在两次之间没跑过新任务，续接第 1 次的分叉（通道指针还在）；跑过，清空通道指针、重新分叉，提示里带第 1 次的问答原文和“又跑了 N 轮”。协助方不能再去请别人（咨询轮没有检查点）；对没请过的人只能等用户发话。续接轮没留下新的咨询就是 `done`。
- **交回**（`hand_back`、`follow`、`answered`）：管家的 `topic_start` 或 `topic_send` 成功后（`app/butler/butler_topics.py` 的 `link_back`，按 `app/butler/butler_asks.py` 的 `back_of` 从管家这一轮的 `handover` 来源找到发起话题和那条转交记录），Bridge 建或补这条协作记录，咨询直接记成已接手，`after` 是那个话题当时最后一个已结束的任务号（新开的是 0）。之后协作线程每 15 秒、以及那个话题每一轮结束时（`followed`），按任务号从小到大看它 `after` 之后自己的轮次（`own_delivery`）：第一个 `done` 且回复已授权的就是答复（证据级别“它自己话题里的一轮”），在等用户回答、排队、在跑的接着等，失败的等自动重试或用户接着说；最后一轮被用户停了，整次协作取消、不交回、不续接。答复到了照常给汇总方排续接轮，开头换成“[Bridge 交回]”；协助方话题串里一行“↩ 这一轮的结论已交回 T3”。时限 24 小时（`TOPIC_WINDOW_SECONDS`）：到期一个答复都没有的，协作取消、汇总方话题里说一行，不排只为说“没等到”的续接；协作的停止和到期都不停协助方自己的轮次。汇总方每次用户亲自发的那一轮，规则后面多一行还没交回的是谁、到哪了（`waiting_note`），用户问“然后呢”照它答。
- **用户的新话优先**：续接轮的消息里，`goal_rev` 之后用户在汇总方话题里又说的话（`goal_note`）写在最后，说明以用户最新的要求为准、旧答复只作参考；续接轮排在用户已排着的消息后面，不当补充，不消费等着的题（`answers_questions` 为否，`Runs._continue_previous`）。
- **到期、停止、重启**：排队超过 `QUEUE_SECONDS`，或整次超过 `WINDOW_SECONDS`，没答复的咨询 `expired`（在跑的那一轮停掉），汇总方拿已有的答复和缺口接着做，用户原来那一轮不标失败；用户停这件事（`stop`，或停汇总方的续接轮，按 `core/jobs.py` 的 `owner_stopped` 认：没写谁停的不算用户停的）：`cancelled`，排队和在跑的咨询轮、续接轮停掉，协助方别的工作不动，迟到的答复记在 `late` 里，不唤醒任何人；续接轮失败、中断或被别人停（负责人、守卫、Bridge）时，协作记录给它再排一次（`REPLY_RETRIES` 1，消息 id 加 `-r2`，失败那一轮的 `retried_by` 指向它，恢复卡的检查并继续不再排第二个；自动重试要来时等自动重试），再不行协作 `cancelled`、`stopped_by` 记 `bridge`，汇总方话题里说一行；重启后线程按记录对账：记了 `taken` 却没有任务记录的按同一个消息 id 再排一次，任务已结束而没人落账的按任务终态落账，从不重跑模型补投递。
- **负责人回执**：咨询有了结果，汇总方所在的专项（协助方在另一个专项时，那边也）收一条 `collab_answered`（不叫醒）；续接轮检查点写的 `collab_gap`（补不上的缺口、冲突、依赖）收一条 `collab_gap`（叫醒，`app/project/project_loop.py` 的 `autowake_due` 按 `collab.RECEIPT_WAKES`）。咨询轮不写 `thread_end`。开协作时普通回执合批（`settling`、`COVEY_PROJECT_BATCH_SECONDS`）；负责人醒来那一轮读到的只有已回带的 `thread_end` 或 `collab_answered`、它又只记了 `thread` 或 `note` 汇报时，回复不外发（`project_loop.told_already`），汇总方会自己交付，负责人不再转述。

### 轮次来源

- **字段** `turn_source`（`core/turn_source.py`，任务上是 `BridgeReplyJob.turn_source`）：`{v, kind, asserted_by, recorded_by, origin, level, collab, ask}`，只由 Bridge 建任务时写（`make`），有值时才进任务记录、`queued/` 和 `handoff.json` 的 `extras`。
- **没有这个字段就是旧来源**（`LEGACY`）：用户的消息、自动重试，以及更早版本排下的转交、续接和回看，都照原来的判断（消息 id 的前缀、发送者、话题的角色）。用户的消息仍不盖章；带这个字段的是咨询轮（`collab_ask`）、续接轮（`collab_reply`）、转交管家的那一轮（`handover`）、周期任务（`schedule`）、Bridge 叫醒话题（`bridge_wake`，供到点回来看、条件回看及长命令共用），以及 W1-B 起盖章的转交和续接（下面五个 kind）。
- **kind**（v1）：`owner`（盖了章的用户消息，还没有哪个版本盖）、`collab_ask`（协作咨询）、`collab_reply`（协作答复续接：答复到齐或到期后汇总方接着做的那一轮）、`handover`（话题转交管家，见下）、`schedule`（周期任务）、`bridge_wake`（Bridge 叫醒话题，与专项负责人唤醒 `wake` 分开，不触发负责人的静默回执逻辑）。加新 kind 就是改协议：旧版本不认识的一律不跑，所以给已有来源补 kind 之前，回滚的目标版本要先认识它。
- **转交和续接的五个 kind**（W1-0 读者先行，认识、照行为表跑；W1-B 起各入口经 `stamp` 盖章，回滚到 W1-0 的 release 仍照表跑，回滚到更早的版本才会被取消，所以 W1-0 是回滚下限）：`relay`（管家转交）、`lead`（负责人派活）、`wake`（叫醒负责人，W1-A 盖）、`answer`（用户作答续接）、`answer_for`（负责人替答续接）。
  - **盖章口** `stamp(kind, *, asserted_by="", origin=None, via="")`：`asserted_by` 不给就按 kind 取（`STAMP_BY`：`relay` 管家、`lead` 负责人、`wake` Bridge、`answer` 用户、`answer_for` 负责人）。模块常量 `STAMPING` 改成 False 就全部返回 None，这些任务回到旧来源（单点急停，不读环境变量）。
  - **谁盖**：管家的 `topic_start`、`topic_send`、`topic_fork`（`app/butler/butler_topics.py` 的 `source_of`）和 `project_send`（`app/butler/butler_projects.py`）盖 `relay`：管家这一轮回答的是用户的一条消息（`butler_handoff.asked` 的 `message_id`）时 `asserted_by` 是用户、`origin.message_id` 是那条消息，否则是管家；负责人经同一组工具派活盖 `lead`（`origin.topic` 是负责人话题）。答题的续接（`app/questions/questions.py` 的 `_queue_continuation`，在任务进程里经 `enqueue_answer` 的 `turn_source` 键交给 Bridge）按问题记录的 `answer_by` 盖：用户自己的、管家带用户消息代答的盖 `answer`（`origin.question` 是问题 token，管家代答另带 `origin.message_id`），负责人替答的盖 `answer_for`；不知道是谁答的（旧任务进程只给 open_id）不盖。字段另可带顶层的 `via`（`butler`、`lead`、`web`、`card`、`message`）。读口：`level`（用户的话还是别人的：旧来源看消息 id 是不是 `om_`、`web-` 开头，盖了章的看 `provenance`）、`origin`、`via`、`downstream`（某条用户消息派生出来的在跑任务）；app 层判断“是不是用户本人的原话”统一用 `app/questions/provenance.py` 的 `owner_said`（再加 `Access.owner_turn` 和不是自动重试），`synthetic` 说这一轮是不是 Bridge 或模型造的。
- **行为表** `BEHAVIOR`：每个消费者只问 `behavior(任务或记录)`，不自己看 kind；不认识的 kind、更高的版本、格式不对的一律是 `NOTHING`（什么都不碰，按只读算）。

  | 行为 | 旧来源、`owner` | `collab_ask` | `collab_reply` | `handover` |
  | --- | --- | --- | --- | --- |
  | `owner_words`：话是用户的（记忆和记一下从它取，算负责人的用户触发轮） | 是 | 否 | 否 | 是，按消息 id 取用户原话 |
  | `answers_questions`：可以当话题里等着的题的回答 | 是 | 否 | 否 | 否 |
  | `steers`：可以作为补充进在跑的任务 | 是 | 否 | 否 | 否 |
  | `read_only`：只读 | 照任务 | 是 | 否，照汇总方原来的授权 | 否 |
  | `own_delivery`：结果是这个话题自己的交付 | 是 | 否 | 是 | 是 |
  | `owner_send`：可以出代发草稿 | 是 | 否 | 是，用户在卡上确认 | 否 |
  | `joinable`：顶层没引用它的用户新消息可以并进它（补充，或排队时并进请求） | 是 | 否 | 否 | 否，只认引用了转交消息或它的任务卡的 |

  转交、续接与定时/叫醒的 kind（`read_only` 都是否，照任务；`own_delivery` 都是是）：

  | 行为 | `relay` | `lead` | `wake` | `answer` | `answer_for` | `schedule` | `bridge_wake` |
  | --- | --- | --- | --- | --- | --- | --- | --- |
  | `owner_words` | 否（用户原话在 `origin` 里） | 否 | 否 | 是 | 否 | 否 | 否 |
  | `answers_questions` | 否 | 否 | 否 | 是 | 是 | 否 | 否 |
  | `steers` | 是 | 是 | 否 | 否 | 否 | 否 | 否 |
  | `owner_send` | 是 | 是 | 否 | 是 | 否 | 是 | 否 |
  | `joinable` | 是 | 是 | 否 | 是 | 否 | 否 | 否 |

- **已接上的消费者**：用户纠正的记忆（`app/memory/memory_collect.py`）和记一下（`app/memory/knowledge_collect.py`）的 `reason_to_ignore` 多一个 `not-owner-words`；代发草稿（`app/proxy/owner_send.py` 的 `collect`）；`Submission.enqueue_chat_job` 的 `source`：不是用户的话不触发负责人的用户触发轮（`project_loop.owner_turn`；管家的 `project_send` 开的新一轮自己补调一次），也不当补充送进在跑的任务；`TaskControls.acknowledge_waiting_answer` 和 `Runs._continue_previous` 都问 `answers_questions`，转交和派活不收尾话题里等回答的那一轮。
- **谁答的** `AnswerBy`（`app/answers.py`，`party`、`channel`、`open_id`、`message_id`）：话题里的话（`owner/message`，消息 id）、卡上点（`owner/card`）、网页（`owner/web`，操作 id）、管家 `question_answer`（`butler/tool`，用户那条消息的 id，取不到就不代答）、负责人 `project_answer`（`lead/tool`）；发的人不是用户（群成员在自己的话题里答）时 `party` 为空。问题进 `submitting` 的同一次写落 `answer_by`（`party`、`channel`、`message_id`），群成员答的另落 `answer_by_id`（他的 open_id）；交给任务进程时 `by` 仍是 open_id 字符串（旧任务进程只读它），另加可选的 `answer_by`。只有用户自己的（他的 open_id）或管家带用户消息代答的记成用户的决定（`origin` 带 `question`、`message_id`、`via`）；卡上附带的“以后这类按推荐走”只认用户点卡和网页（`owner_clicked`）。
- **话题里一句话算回答的三个前提**（`app/clicks/interaction.py` 的 `_interactive_command`）：来源不是 `synthetic`（管家、负责人转来的话一律暂存，暂存记录带 `by`，随用户的回答带给模型时单列成“管家转来的补充（不是用户本人说的…）”，不进用户的原话；分流扣在负责人手里、用户还没看到的题也照样暂存）；题已经给用户看过（这句话刚让分流把题转给用户的，只暂存）；管家一家（顶层）的题只认引用了题卡（卡片本身、顶层副本或提问那一轮的任务卡）的消息，顶层没引用的新消息一律开新一轮，题照旧等着（多路并行里管家自己那一轨在等回答时也算在跑，见 `app/butler/butler_tracks.py` 的 `live_entries`、`unasked`）。
- **代发准入** `owner_send.allowed(job, ctx, access)`：`turn_note`（这一轮被告知的规则）和 `collect`（检查点里的草稿）共用；来源不许（`owner_send` 为否）、盖了章但不是用户的话（负责人派活、没有用户消息的管家转交、协作续接）、代答话题、管家一家、只读、群成员的一轮，都不给代发草稿。
- **执行闭环接上的**：协作轮不经 `BridgeApp.handle_event` 和网页 `say`，只经 `enqueue_chat_job(source=…)`，所以不消费等着的题（`answers_questions` 为否时 `Runs._continue_previous` 也不收尾等着的那一轮）；`own_delivery` 为否（咨询轮）时：没有任务卡（`Submission.publish_submission`、`Cards.reveal`）、静默投递（`TurnDelivery.silent`，保存的回复照样算已投递）、不回带（`butler_relay.after_turn`）、不出恢复卡（`TaskControls.show_recovery_card`、`report_unfinished`）、不自动重试（`auto_retry.plan`、`plan_restart`、`policy_retry.at_stop`）、不写 `thread_end` 回执也不进资料库（`project_loop.after_runner`）、不排到点回来看（`revisits.after_runner`）；`owner_words` 为否时这一轮的规则里不加记忆的纠正规则和记一下（`app/memory/memory_turn.py` 的 `fix_rule`、`app/memory/knowledge_turn.py` 的 `remembers`）；检查并继续、自动重试再排同一轮时带上它的来源（`TaskControls.requeue`），续接轮重试还是续接轮，不会变成用户的话。咨询通道的任务不进看板、网页的话题、话题搜索和工作区的最近话题（`core/board_read.py` 的 `topic_jobs`、`app/butler/butler_search.py`、`app/launch/workspace_gists.py`）。
- **读用户的记忆和原则不看来源**：`Runs.owner_turn`、`Access.owner_turn` 回答的是“这一轮是不是在用户自己的空间里”（隐私闸：群成员的一轮不读用户的私人条目），协作轮在用户的私聊里，照常读；“这句话是不是用户说的”只看 `owner_words`。

### 能力与预检

- **三方都声明才派发**（`refusal`；`RUNS` 现在是 `owner`、`collab_ask`、`collab_reply`、`handover` 和转交续接的五个；只有协作的两个要开关和能力）：
  - Bridge：`COVEY_COLLAB=1`，而且本 release 的 `RUNS` 有这个 kind；
  - 任务进程：它自己 release 的 `RUNS` 有这个 kind，开跑前再查一次（`app/turns/worker.py`）；
  - 后端：咨询轮要 `HarnessCapabilities.consult`（本身就是硬只读；咨询在接收方原会话的临时分叉里跑，限制只管这一轮，接收方的会话、指针、历史、回退标记都不动；真实拒写验过才声明）。Claude Code、Codex 和 Antigravity 声明了（C8 见下）；dsh 和扩展的 Harness 没有，被问时预检就是 `not_taken`，后端不启动；设备上不声明（`DEVICE_OFF`）。Antigravity 的命令行没有分叉（只能 `--conversation` 原地续接），咨询轮在通道里开新会话，从接收方的话题记录和它的原会话轨迹答（`app/collab/collab_channel.py` 的 `trail`，证据等级 `trail`：话题记录和原会话轨迹（只读读出））：轨迹是 agy 存在本机的会话库（`conversations/<id>.db`，WAL），`backends/agy/trajectory.py` 只读打开、0.2 秒拿不到锁就放弃、一次读完就关，按 protobuf 线格式取出每步的文字，摘成用户发过的话加最近的步骤（默认 24000 字），放在这一轮消息后面（`TRAIL_NOTE`）；读不出就只有话题记录（`RECORD_NOTE`）。读 WAL 库不挡 agy 写：实测在一个正在跑的轮次旁连读 20 次，0 次报锁、对方照常写；3029 步、30.5 MB 一次读完 0.05 秒。这一轮跑在只带登录的临时 HOME 里（`core/agy_home.py` 的 `ScratchHome`：没有用户的 MCP、钩子、规则、插件和设置，会话随 HOME 删掉），钩子只有 `backends/agy/consult_hook.py` 的白名单（读文件、搜索之外一律拒，读不懂的调用也拒），不带 `--dangerously-skip-permissions`（要批准的步骤跳过），加只读的拒绝规则和 `allowNonWorkspaceAccess`（能读工作区外接收方的产物），不续接旧会话；所以同一位的澄清总是重开一次，带上第一次的问答（`AGAIN_NOTE`）。续接轮是汇总方自己会话里的普通一轮，不要能力（`NEEDS` 里没有它）：Antigravity、dsh 的话题也能当汇总方去问 Claude Code、Codex 的话题；比它早的 release 照旧要汇总方声明 `collab`，遇到这种续接轮记成取消、不跑。
- **硬只读 `CONSULT`**（`core/harness.py`，`app/turns/tool_limits.py` 的 `limit`：咨询轮的来源 `behavior(...).read_only`；和群成员的 READ 分开，几种同时命中取最严：CONSULT、PROXY、READ）：
  - Claude Code（`backends/claude/argv.py`）：只给 `--tools Read,Grep,Glob`，`--strict-mcp-config --mcp-config {}`，不管 `options` 里有没有 Bridge 的工具（`mcp_config`）或负责人的只读（`lead`）；没有 Bash、写工具、WebFetch、Agent、AskUserQuestion，没有检查点。
  - Codex（`backends/codex/consult.py`、`appserver.py`）：私有 `CODEX_HOME`（`<state>/tmp/codex-consult-*`，链接真实 home 除 `rules/`、`hooks*`、`plugins/`、`skills/`、`memories*`、`history.jsonl`、`config.toml` 外的全部条目，自写只含 `model_provider`、`model`、`service_tier` 和自定义 provider 表的 `config.toml`，用完删掉）；app-server 加 `features.apps/plugins/remote_plugin/memories/hooks/goals/image_generation=false`、`memories.generate_memories/use_memories=false`、`web_search="disabled"`、不开非阻塞提问；线程和本轮都是 read-only 沙箱；不挂 Bridge 的工具；模型的 `request_user_input` 一律拒绝（`rpc.no_questions`）。
  - 咨询轮不给检查点路径（规则里换成 `collab_channel.RULES`），Bridge 也不读它的检查点；不重试、不续接、不提问。
- **C8 真实拒写验收**：层 1 `tests/test_collab_backends.py`（参数、私有 home、合并、分叉计划）；层 2 `tests/test_collab_c8.py`（`BRIDGE_C8_REAL_CLI=1`，本机 CLI 经 `ClaudeBackend.run`、`CodexBackend.run` 接脚本化的本地假模型，不花模型调用费）：Claude Code 2.1.330 上 Write、Edit、NotebookEdit、Bash、WebFetch、Agent、EnterWorktree、三类 MCP、AskUserQuestion 都是“No such tool available”，模型只拿到 Read、Grep、Glob；codex-cli 0.171.0 上源 home 带 `touch`、`curl` 的 allow 规则也被拒（Read-only file system），curl 连不出去，工具里没有 Bridge 工具、应用、web_search；两家都是分叉出新会话、原会话文件哈希不变、工作区和场外金丝雀不变、回环接收端 0 次、MCP 没被启动、Codex 的记忆不变。同一文件另验 Codex 的只读轮：`read` 续接原线程时源 home 的 allow 规则也被拒，用户的下一轮续接同一线程；`look` 开的线程留在用户 home，下一轮能续接。Harness 升级后重跑层 2；层 3（飞书真机）随两端的实现做。Antigravity（agy 1.5.21）：同样的临时 HOME、白名单钩子、拒绝规则、不自动批准，真实模型被要求逐项去做时，`read_file` 读到了工作区里外的文件，`write_file`、`run_command`、`search_web`、`invoke_subagent` 都被钩子拒（`tool call denied by pre-tool hook`），工作区里没有多出文件；层 1 在 `tests/test_collab_backends.py`。
- **不支持时**：协作记录留在待校验或排队（协作待办），不建任务，绝不改成用户的消息再发。任务已经建了的（新版本写下、回滚后被这一版读到）：Bridge 出队处（`app/turns/job_dispatch.py` 的 `refuse_source`）和任务进程开跑处都记 `cancelled`、`never_started`，状态说明写原因，不跑模型，也不出恢复卡；认识它的版本按任务终态对账。
- **预检还查**：准入（`app/access.py`，规则 11）；共享范围：只在同一个用户的私聊里，跨专项只在用户这次亲自点名时；设备：只传接收方够得着的证据引用和有限摘录，够不着的写明，不把本机路径当附件；接收方此刻的状态（见上）。

### 两端

- 网页（大厅、话题页）和飞书（私聊顶层、话题串）用同一个协作 id、同一份来源和状态；卡片和网页只是投影，两边各点一次也不会跑两遍：网页操作按 `op_id` 去重（`<state>/web/inbox.json`），飞书消息按消息 id 去重（`inbound-messages/`），协作按 `collab_id` 去重，停止按协作记录的状态去重（已结束的再点只刷新，不再执行）。
- **网页**（已落地）：协作条目、发起、澄清、停止等操作和版本写在[网页工作台 · 协作与三层记忆](web.md#协作与三层记忆)；网页经 `Collaboration` 的 `start`、`clarify`、`stop`、`view`、`of_chat` 读写，来源是网页的消息 id（前缀 `web-`）。
- **飞书的协作卡**（默认开启）：`cards/collab_card.py` 从 `collab_records.view` 画整张卡（纯函数），`app/collab/collab_cards.py` 发它和更新它。卡发在汇总方的话题串里，汇总方是管家（顶层）或负责人时放在 `collab_flow.thread_root` 给 `tell` 的同一个地方；标题“🤝 协作 · 由 T3 汇总”，列参与方（汇总方、协助方）、每次咨询和澄清的逻辑发言者（“T3 → T5 · 咨询 · 已答复”，状态词是 `core/collab.py` 的 `ASK_WORDS`）、问题和答复的摘要、证据级别（`EVIDENCE_WORDS`）和核查时点、未接手、失败、到期、取消的原因，迟到的答复写“只留档，没有交给汇总方”。协作开着且有排队或在跑的咨询（或排着汇总方的续接）时有一个“停止这次协作”按钮，值是 `{kind: bridge_collab_stop, collab: <协作 id>}`。
  - **更新**：`collab_flow` 在发起、咨询落账、续接、停止、到期这些改记录的地方调 `CollabCards.refresh`；记录里的 `card`（`card_id`、`message_id`、`sequence`、`digest`）说卡上现在画的是哪一版，画出来一样就不写；整卡写一次、sequence 从 `reserve` 取并先存（规则 3），记录锁里只读和存、不发请求（规则 1），同一个协作的卡由 `resource_lock("collab-card")` 串起来。第一次发时 `card_id` 先存进记录，没送达就用同一张卡、同一个键再发；卡发不出去时才退回原来的一行文字，同一件事不发两遍。
  - **点击**：`bridge_collab_stop` 在 `ACTIONS` 里（不建任务，不设 `bot_only`），`CollabCards.claim` 在话题路由之前认领（`PANELS` 里的 `collab.cards`）；只认用户（`app/access.py`，规则 11）；协作还开着就在点击确认之后调 `Collaboration.stop(ctx, collab_id, by="card")`，已经结束的（包括网页先停了的）只刷新卡、不再执行 `stop`。
- 飞书在同一个机器人下显示逻辑发言者（“T5 → T3”）、往返和交付，用 T 号、引用和卡片上的选择发起；不承诺用飞书原生的 @ 找到并不存在的独立机器人账号。卡片 JSON 变了要做真实客户端验收（规则 9）。

### 话题转交管家

话题收到只有管家能办的要求（开专项、停别的话题、把话题收进专项）时，不让用户再说一遍：

已实现（`app/butler/butler_asks.py`，专项开着且管家开着；使用者怎么看见见[在话题里说开专项](projects.md#在话题里说开专项)）：

- 话题在这一轮的检查点里写 `ask_butler`：`{ask, why, background}`，只写要办什么和自己的理解；`background` 可选，只进管家模型读的那份（`butler_prompt`），不进私聊顶层那条消息。这条规则只放进用户发起的那一轮的消息（`offered`）：周期任务开着时是 `SCHEDULE_RULE`（多列建、改、停周期任务，`schedule_set` 只在管家的工具里），关着时是原来的 `RULE`（`rule`）。
- Bridge 先核对这一轮是用户发起的（`direct`）：任务的消息是 Bridge 收进来的用户消息（飞书消息 `om_…` 的发送者是用户，或网页 `say` 的 `web-…`），或用户自己对这个话题问题的回答（`answer-<token>`，`owner_answer`：问题记录在，回答不是管家的 `question_answer`（`main-…`）也不是负责人的 `project_answer`（`lead-…`、分流记成负责人答了）），来源是旧来源或 `owner`。唤醒轮、协作轮、到点回来看、管家或负责人替用户答的题、管家和负责人转来的（`main-…`）、自动重试（`app/turns/auto_retry.py` 的计数、`policy_retry`）都不能转交；自动重试写了的，话题串里说一句没转。回答转交的，`handover` 的 `origin` 另带问题的 `question`。
- 核对过的，Bridge 先在私聊顶层发一条机器人的文字消息（“↪ T12 转给管家”“你在 T12 说：<原话>”“T12 的理解：<ask>”），再在这条消息上给管家排一轮（`queue_turn`：`keep_topic`、记成管家的消息、写历史、`enqueue_chat_job`），来源是 `handover`：`asserted_by` 是 `owner`，`recorded_by` 是 `bridge`，`origin` 是那个话题和用户那句话的消息 id，`level` 是 `owner`。`handover` 不进在跑的管家那一轮（`steers` 为假），排在它后面。管家读到的是用户原话（按消息 id 从话题的历史取，`owner_words`；取不到用任务记录），话题的理解只作附注；管家照常判断（规则 `app/prompts.py` 的 `ASKED_RULE`），开专项仍走它自己的工具（`topic_start` 带 `project`），归进已有专项用 `project_send` 的 `topics`。
- `handover` 在 `RUNS` 里。比兼容基线早的 release 不认识 `turn_source`，照用户的消息跑；兼容基线那一版认识它但不在 `RUNS`，回滚到它时排着的转交轮记为取消、不跑。
- **专项子话题直交本专项负责人**（`app/project/member_asks.py`，无新增环境变量开关）：活跃专项的子话题在用户亲发或亲答轮次里收到本专项内协作请求（换一家模型另开只读话题审视、开同专项并行子话题、请同专项话题配合）时，规则提供 `ask_lead`（支持 `"back": true`），`ask_butler` 缩窄为仅限本专项外且只有管家能办的事（另开新专项、迁入别的专项、开专项外独立话题、建或改、停周期任务）；若老会话在子话题里误写了带 `"back": true` 的本专项内 `ask_butler`，Bridge 也会直接改交本专项负责人。转交时把原话全文存入专项 `requests/` 并在 `butler-asks/` 建档（`target: "lead"`），写入结构化 `member_ask` 收件箱回执立即唤醒负责人，负责人经 `project_topic_start` / `project_topic_send` 响应时自动接通原话、附件与 `back_of` 交回联动。
- **专项负责人也能转交管家**（`project_ask_butler`，无新增环境变量开关，全员默认一致）：负责人在用户亲自发言或答问题卡的轮次收到本专项外衍生需求（另开新专项、转给别的专项、开专项外独立话题、建或改、停周期任务）时，通过只读安全的 Bridge 工具 `project_ask_butler`（参数 `ask`、`why`、可选 `context`，首期拒绝 `back: true`、不建 `back_of` 自动交回关联）写入本轮检查点，负责人只读沙箱与无检查点约定均不放松；本轮结束且回复已授权后，沿用 `butler_asks.collect` 的登记、去重与派发主流程，私聊顶层消息头为“↪ 专项「名称」负责人 转给管家”，用户原话全文、引用、合并转发与附件无损透传，并在管家提示词与 `ASKED_RULE` 中标明来源专项以防误用 `project_send` 弹回原专项。
- **原话摘要、全文保留与点名配置依据**：转交遇到跳过多题加补充说明的问题卡回答时，`summarize_words` 优先露出真实回答和补充说明；只要展示摘要比原话全文短或有折叠，`whole_words` 必把全文附进提示词并写入 `handoff.origin_text` 与记录的 `owner_words`。`config_basis.check` 核对整条 `answer-` / 重试续接链上的完整用户原话（含转交全文、问题卡补充说明、子话题交给负责人的原话全文），不认模型自写的转交说明或随附材料。
- **生命周期状态同步与交回续链**（`answered`、`back_of`、`handovers_block`）：`butler-asks` 记录维护 `queued` / `running` / `waiting_user`（含待确认问题标题）/ `done`（含已开话题）/ `failed` 生命周期状态；管家或负责人进入等用户确认、经 `answer-` 问题卡续接完成、或失败停止时，都会向来源话题串与网页时间线同步一行状态回执（不写项目收件箱与历史，不会触发负责人重复唤醒），并在所属专项负责人的专项状态里展示在途与近 24 小时转交记录及防重提示，避免重复发卡或重开话题。`back_of` 沿 `answer-` 续接链、自动重试链和用户直接打字接着说的续接（旧一轮记成 `continued`、`resumed_by` 指向新一轮；被更新问题收起的不算）带防环回溯到源头转交或 `member_ask`，经问题卡中转或直接打字回复后仍保留自动交回联动（负责人转管家首期仍不开放自动交回）。

### 开关、兼容与回退

- `COVEY_COLLAB`：不设是关，不派发任何协作轮、不起 `collab` 线程、规则里没有 `collab_ask`，负责人的规则、状态包、工具和收尾都和原来逐字一样；`1`：三方都支持时派发（`collab_ask`、`collab_reply` 在 `RUNS` 里），负责人对照目标检查表跟进、答题要写依据，网页和飞书出协作条目和协作卡。
- **兼容基线**是提交 38dd405 那一版：认识 `turn_source`，不认识、不支持的不跑；没有 `turn_source` 的任务、`topic.json` 和 `runs/` 协议都和原来一字不差（`tests/golden/run_dir.json` 不变）。执行闭环这一版只多跑两个 kind，不改协议。
- 比兼容基线早的 release 不认识这个字段：`app/turns/runner_spawn.py` 的 `load_job` 把它当一个不认识的属性带上，照用户的消息跑。所以有过协作任务的部署，回滚目标不得早于兼容基线；回滚到兼容基线时排着的协作轮记 `cancelled`、不跑，咨询通道的目录和 `collab/` 记录留着不读。
- **回退步骤**：
  1. 关 `COVEY_COLLAB` 重启，停新的派发；
  2. 等在跑的协作轮结束或停掉：`collab/` 里没有已接手的咨询，`jobs/` 里没有带 `turn_source` 又没结束的任务；
  3. 再回滚到不早于兼容基线的 release。

  网页的“停止这次协作”只在协作开着、有排队或在跑的咨询时出现；不认 `payload.collab` 的旧后端会把它当成普通停止（停掉汇总方话题手上的那一轮），所以先做完第 1、2 步再换后端，那时网页上已经没有这个按钮。

  没按顺序来时，兼容基线照样不跑新版本写下的协作任务（记 `cancelled`）；已经在跑的协作任务进程是新版本的代码，自己按协作的规则投递，Bridge 这边的收集器按 `behavior` 跳过用户的那几样。

### 示例消息流

`core/collab.py` 的 `route` 给每种说法一个交付的归属，`tests/test_collab.py` 逐条核对：

| 用户怎么说 | 交给谁 | 谁汇总 | 协作记录 |
| --- | --- | --- | --- |
| 大厅（私聊顶层）不 @ | 管家，照原来 | 管家自己判断 | 无 |
| 单 @ 一位（负责人或话题） | 直达那一位，照原来 | 那一位 | 无 |
| 多 @，引用了某个话题 | 协作 | 被引用的话题 | 有 |
| 多 @，没有上下文 | 协作 | 用户选的；没选就是第一个点到的普通话题，输入框写明、可以改 | 有 |
| 多 @，只点了负责人 | 管家归口一次，找出归谁 | 管家找出的那一位 | 归口后有 |
| 在话题里请别人帮忙 | 协作 | 这个话题 | 有 |
| 引用 A 的话 @ B | 直达 B，引用一起带上 | B | 无 |
| 引用一次协作里的话 | 那次协作 | 它的汇总方 | 同一条 |
| 负责人收到普通的协作回执 | 只进收件箱，不叫醒 | — | — |
| 明确点名负责人 | 负责人参与，作协助方或汇总方，会跑 | 按上面各行 | 有 |

用户说“由 X 汇总”时以他说的为准。协助方超过 3 位，发起前就拒。

## 执行指标口径

任务卡和任务详情上 token、缓存、平均 token/s 和 TTFT 的共同口径（面板见[任务卡与执行过程](usage.md#任务卡与执行过程)，延迟字段见[健康诊断](troubleshooting.md#健康诊断)）；各后端从哪里取数见 [Harness 说明](harnesses.md)各节的“执行指标”。

- **token**：本轮主任务加各层子任务的合计，是各次请求的累计。模型生成、token/s 和 TTFT 只算主任务。没提供或不完整的项不显示，不估算，不把未知记为零。数值写进任务记录和执行过程快照，结束时冻结。
- **上下文**：`token_usage` 可带 `context_tokens`（主任务最后一次请求的输入加输出）、`context_window` 和 `model`。轮前压缩算进本轮累计、不算上下文。
- **缓存**：命中和写入已含在输入总量里，不能再加。任务详情结束后把输入拆成“普通输入 + 缓存写入 + 缓存命中”。
- **子任务**：`subtask_usage` 事件（`core/usage.py` 的 `SubtaskReporter`）；`core/trace.py` 的 `turn_usage` 算合计，同一请求只记一次，有缺口写“部分统计”。
- **平均 token/s**：`core/usage.py` 的 `rate`，输出 token 除以测得的活跃生成时间，是含等待和思考的观测吞吐。工具运行期间的请求不计入分子（`MeasuredOutput`），这时卡上写明分子。
- **实查观测**（`core/fact_check.py`，结束为 `done`、`waiting_user` 的一轮在 `app/turns/worker.py` 里跑，不调模型，单轮预算 `BUDGET` 0.15 秒）：回复里提到的文件（工作目录、话题用到的仓库或它们下一层目录里没有，本轮也没读写过的）、提交号（本轮命令里没出现、手边仓库 `git cat-file` 也查不到的）、“测试通过”一类说法（本轮没跑过测试命令的）记进任务记录的 `fact_check`，有对不上的在日志里记一行。只观测，不拦、不改回复；设备上的话题只看测试那一项。
- **TTFT**：本轮主任务第一个模型输出的时刻，不含排队、进程启动、会话恢复和飞书渲染；`ttft_source` 记来源，dsh 没有。第一个输出是工具调用时不写。
- **阶段与区间**：`core/metrics.py` 的阶段 `received`、`submitted`、`queued`、`dispatched`、`backend_requested`、`backend_started`、`first_output`、`execution_finished`、`delivery_started`、`delivered` 各只记第一次。区间：`selection_ms` received → submitted，`submission_ms` → queued，`queue_ms` → dispatched，`prepare_ms` → backend_requested，`first_output_ms` → first_output，`execution_ms` backend_requested → execution_finished，`delivery_ms` delivery_started → delivered，`total_ms` received → delivered。用时的写法是 `run_seconds`、`took_text`。
