# 模块表

每个模块的路径（`covey/` 下的不带这一层，扩展的从仓库根写起）和它 docstring 的第一句。由 `python3 -B scripts/code_map.py --write` 生成，不要手改：改 docstring 再重新生成；`tests/test_structure.py` 的 `CodeMapTest` 核对表格和生成结果一致。

按功能找入口先看 [AGENTS.md 的代码地图](../AGENTS.md#代码地图)，结构、数据流和不变量见 [架构与开发说明](architecture.md)。这份表很长，用 `grep -n` 找要的文件，不要整份读。

<!-- code-map:begin (scripts/code_map.py --write) -->
### app

| 文件 | 管什么 |
| --- | --- |
| `app/access.py` | Who the Bridge serves: the one place that decides it |
| `app/account_pools.py` | Several accounts of one Harness and their quotas |
| `app/answers.py` | Answers to questions, without saving or sending anything |
| `app/app.py` | BridgeApp: one Harness's components and its entry points |
| `app/artifact_policy.py` | What of a task's artifacts may be published |
| `app/artifacts.py` | Publish only explicitly recorded, bounded artifacts of a task |
| `app/assist.py` | 辅助模型: the one way the Bridge's background model calls go out |
| `app/availability.py` | Separate local backend readiness from recently observed model access |
| `app/binding.py` | A topic's binding (Harness, model, budget, work mode and place) and what may change it |
| `app/butler_harness.py` | Which Harness the butler runs on, and with it a project's lead: the one the settings name when they name one |
| `app/butler_peer.py` | Read-only peer-node query tools for the primary node's butler and project leads |
| `app/butler_reactions.py` | Reactions on the message a turn answers when its card is not under it |
| `app/card_actions.py` | Task-card button kinds the unified bot accepts, in one table |
| `app/card_lanes.py` | Card clicks run in order within a topic and in parallel across topics |
| `app/card_publish.py` | Sending a card as a message of its own and keeping it in a record |
| `app/card_queue.py` | A bounded queue of card clicks and the worker threads that run them |
| `app/council_cards.py` | 讨论聊天室串内实况卡控制器（cards/council_card.py）：单张原位更新话题串内讨论卡，承接飞书串内插话、决断与停止点击，不向私聊顶层刷屏。 |
| `app/council_shared.py` | 多模型讨论与受邀子 Agent 共用的只读话题事实提取、脱敏门禁与同话题发起互斥锁。 |
| `app/form_cards.py` | Form cards: a card with a record of its own that every click on it reads |
| `app/harnesses.py` | The Harnesses of one Bridge, one object each |
| `app/health.py` | Read-only, bounded local health snapshots |
| `app/invited_subagents.py` | 话题内 @模型 可写受邀子 Agent 批次执行、停止、分批交接与待发队列门禁。 |
| `app/kept_cards.py` | The cards a click writes again, kept by their message |
| `app/lane_routing.py` | Main/side lane resolution, owner-initiated turn detection, quiet-window DM gating, and turn context notes |
| `app/launch_models.py` | Local launch choices |
| `app/menu_panel.py` | A card the bot menu sends to the owner's private chat: no topic, no job, one card a menu click |
| `app/model_council.py` | 话题内多模型讨论执行引擎（app/model_council.py）：在已有话题中并行邀请 1–3 个只读模型进行 1 轮独立评审、2 轮交叉互评或主持讨论室，并将讨论汇总回当前话题主模型继续定稿。 |
| `app/model_probe.py` | Lightweight per-model availability probing (gateway HTTP ping or minimal CLI turn) into core/model_health.py |
| `app/old_paths.py` | Old import paths of the modules moved into app/'s subpackages, kept for one release |
| `app/prompts.py` | Shared prompt builders: the bridge rules and each turn's message |
| `app/runner_ipc.py` | Messages between the Bridge and a job's task runner through its run directory |
| `app/runtime.py` | Process-wide Bridge state, one object passed by reference to every part that needs it |
| `app/scheduled_topics.py` | 按星期定时自动开启新会话 at the Bridge (COVEY_SCHEDULED_TOPICS, default off) |
| `app/stale.py` | Close the records daily maintenance found waiting too long (core.stale.stale_records) |
| `app/submission.py` | Submitting a topic's message as a job |
| `app/topic_links.py` | Links that open a topic from a card |
| `app/topics.py` | Topics: which Harness app a topic's messages, clicks and jobs go to |
| `app/unified.py` | The Bridge: channel-agnostic core, optional Feishu ingress, immutable topic routes, one app per Harness |
| `app/worktrees.py` | Topic worktrees under core/workspaces.py `worktree_root()`: which there are, which may go, and removing one |

### app/butler

| 文件 | 管什么 |
| --- | --- |
| `app/butler/batch_switch.py` | 批量换配置: the butler or a project's lead proposes switching several topics to another Harness, model or budget … |
| `app/butler/butler.py` | The butler's session, unless COVEY_BUTLER=0 |
| `app/butler/butler_asks.py` | 话题转交管家: what the owner asks of a topic that only the butler can do (open a project, put this topic into one … |
| `app/butler/butler_env.py` | What a butler tool handler gets besides its request |
| `app/butler/butler_handoff.py` | What a topic gets when the butler hands it work |
| `app/butler/butler_knowledge.py` | The butler's knowledge-entry tools and history_search, the one that asks the history command … |
| `app/butler/butler_memory.py` | The memory tools as the Bridge runs them |
| `app/butler/butler_model_choice.py` | What Harness, model and thinking budget a topic the butler opens runs with |
| `app/butler/butler_projects.py` | 管家的专项工具: `projects_list`, `project_send` and `projects_tidy`, handlers as app/butler/butler_env.py describes … |
| `app/butler/butler_relay.py` | A topic turn's outcome back at the private chat's top level, only with the butler on |
| `app/butler/butler_reply.py` | How a butler turn ends on its task card, for the turns whose Traits say `answers_in_place` (the butler's) |
| `app/butler/butler_search.py` | topics_search, the butler's tool that finds which topic, and which turn of it, a clue came from |
| `app/butler/butler_tools.py` | The butler's tools as the Bridge runs them, unless COVEY_BUTLER=0 |
| `app/butler/butler_topics.py` | The butler's tools that change topics |
| `app/butler/butler_tracks.py` | 多路并行 at run time |
| `app/butler/compact_runner.py` | The butler's idle compaction runner: `bin/covey_runner.py --compact-only` |
| `app/butler/compaction.py` | The butler's compaction requests: its next turn compacts its native session first |
| `app/butler/config_basis.py` | Why a topic the butler or a project's lead opens, or a batch of topics it switches, names a Harness, model or … |
| `app/butler/forks.py` | Forks: a new topic that continues from another topic, opened by the butler's topic_fork |
| `app/butler/idle_compaction.py` | The butler's compaction while it is idle: the owner no longer waits for it |
| `app/butler/quiet_delivery.py` | The quiet butler turn's side of delivering a result |
| `app/butler/relay_send.py` | Sending what goes back to the butler's top level |
| `app/butler/relay_stops.py` | 停住了 at the private chat's top level |
| `app/butler/relay_targets.py` | Where a topic turn's outcome goes back to at the butler's top level |
| `app/butler/track_digest.py` | Memory merge for 多路并行 |
| `app/butler/track_judge.py` | The small model that decides a new butler message the rules could not |
| `app/butler/unstick.py` | A butler's or a lead's turn whose model request hangs no longer holds up what the owner said after it |

### app/channels

| 文件 | 管什么 |
| --- | --- |
| `app/channels/feishu_official.py` | First-class Feishu official bot channel adapter wrapping `feishu/messenger.py` with explicit SendResult |
| `app/channels/plain_presenter.py` | Plain-text degradation presenter: fence-safe chunking, ref#i idempotent sends, and structured text blocks |
| `app/channels/registry.py` | Channel registry: adapter lifecycle, capability lookup, yield rules, and 3-minute push dedup |
| `app/channels/subprocess_adapter.py` | Subprocess plugin channel adapter bridging PluginSupervisor NDJSON RPC into ChannelAdapter |
| `app/channels/text_router.py` | Plain-text inbound router |

### app/clicks

| 文件 | 管什么 |
| --- | --- |
| `app/clicks/agent_command.py` | 直答话题 at the Bridge: `/agent <要做的事>` at a chat's top level opens a topic of its own under that message, past … |
| `app/clicks/card_routing.py` | Routing what Feishu sends the Bridge |
| `app/clicks/cards.py` | Cards: the one place that writes a Harness's task and process cards |
| `app/clicks/figure_flip.py` | A figure's state button: the card shows that state's picture |
| `app/clicks/fold_close.py` | A fold closed by a click on its text: 这一轮中途的汇报 under a relay |
| `app/clicks/interaction.py` | Backend event dispatch and task-card callbacks |
| `app/clicks/task_card.py` | The streaming task card on CardKit |
| `app/clicks/task_controls.py` | Task-card stop and retry controls, and showing a task's recovery card |
| `app/clicks/task_details.py` | 任务详情 and the process panel (执行过程) on a job's live task card, and the dashboard card's tiles or the 输入/输出 … |
| `app/clicks/ui_input.py` | A choice on a ui block's input: the card shows the block worked out at it |

### app/collab

| 文件 | 管什么 |
| --- | --- |
| `app/collab/collab_cards.py` | 协作卡 at the Bridge |
| `app/collab/collab_channel.py` | 咨询通道: where a collaboration's ask runs |
| `app/collab/collab_checks.py` | 协作的预检: whether a collaboration may start, who its participants are, and each helper as it is now |
| `app/collab/collab_flow.py` | 协作的执行闭环 |

### app/launch

| 文件 | 管什么 |
| --- | --- |
| `app/launch/directory_picker.py` | Bounded directory browsing: one listing or name search at a time, never on the event threads |
| `app/launch/harness_switch.py` | Change a topic's Harness, provider, model, workspace or run mode mid-conversation (🔁 换配置) |
| `app/launch/home_switch.py` | 更改主目录 at the Bridge |
| `app/launch/launch.py` | The launch card of unified topics: its form, defaults and rebuilds, and closing or retiring a launch form |
| `app/launch/launch_receipt.py` | Replace a submitted launch form with its immutable topic configuration |
| `app/launch/launch_submit.py` | A launch form's submission: `submit_launch_form` checks the 开始任务 click (model, effort |
| `app/launch/model_picker.py` | The launch card's choices |
| `app/launch/model_usage.py` | What each chat chose on the model selects: the order they list models in, and each model's usual budget |
| `app/launch/path_notes.py` | 常用路径 on a turn's answer card |
| `app/launch/preselection.py` | What the launch card and the 换配置 card preselect when they are drawn: pure functions of what the callers read |
| `app/launch/repo_peers.py` | A topic hears that another topic works in the same git repository |
| `app/launch/rewind.py` | ↩️ 回退: drop a topic's latest turn, on a Harness that can (Claude Code) |
| `app/launch/switch_handoff.py` | A topic's first run after 🔁 换配置 rebinds it |
| `app/launch/workspace_gists.py` | What a new topic reads of the workspace's recent topics (COVEY_WORKSPACE_GISTS=N, 3 unset, 0 off) |
| `app/launch/workspace_manager.py` | The repositories the web page's 常用路径 reads before repos.json exists, and the retired 工作区 manager card |

### app/memory

| 文件 | 管什么 |
| --- | --- |
| `app/memory/knowledge_collect.py` | A topic's turn writes what the owner asked it to remember |
| `app/memory/knowledge_turn.py` | What a turn reads of the knowledge entries and the history command (COVEY_HISTORY_CMD), for app/turns/runs.py |
| `app/memory/memory_collect.py` | What the owner said in a topic's turn that holds from now on, or asked to be noted, becomes memory, and a … |
| `app/memory/memory_learn.py` | 记忆自己长, one turn at a time |
| `app/memory/memory_observe.py` | What the Bridge sees of a turn's use of the memory: the strong signals the ranking counts, nothing else |
| `app/memory/memory_picks.py` | What the butler or a project's lead hands a topic of the owner's memory |
| `app/memory/memory_proof.py` | Checks that a memory write's proof is the owner's words (WAVE12 C8) |
| `app/memory/memory_tidy.py` | 整理记忆, once a day while COVEY_MEMORY is on |
| `app/memory/memory_turn.py` | What a turn reads of the owner's memory, for app/turns/runs.py |
| `app/memory/memory_weekly.py` | 记忆自己长's weekly look: once a week the small model reads what the owner said without a word of "from now on" … |
| `app/memory/rule_layers.py` | The rules a turn carries, layer by layer, for the web's 工作空间 page (data contract v57, the `home_files` item's … |
| `app/memory/rules_sent.py` | Rules sent (WAVE12 C9, W1-E) |

### app/nodes

| 文件 | 管什么 |
| --- | --- |
| `app/nodes/device_files.py` | Files between the hub and a device's topic, always through the device program |
| `app/nodes/devices.py` | Devices at the app's edge |
| `app/nodes/node_alerts.py` | The nodes' alerts, sent by the Bridge |
| `app/nodes/node_gateway.py` | The hub's side of the nodes' connections: a TLS server in the Bridge, when COVEY_NODE_LISTEN says where |
| `app/nodes/nodes.py` | 节点 at the Bridge: the gateway the nodes dial, the hub's own node, the alerts |

### app/panels

| 文件 | 管什么 |
| --- | --- |
| `app/panels/about_panel.py` | 关于本机 on the web page's 设置: read-only live status of this machine |
| `app/panels/app_setup.py` | The Feishu app's configuration kept up with the Bridge: 使用者只扫码，其余由 Bridge 用浏览器完成 |
| `app/panels/auto_upgrade.py` | 定时自动升级: with `auto_upgrade` set in `main-thread.json` and an upgrader set up, the Bridge upgrades itself and … |
| `app/panels/bg_commands.py` | 长命令 (covey bg) at the Bridge: turn-end claiming, 2 s /proc monitoring, 3 s batched wake-ups and stop controls |
| `app/panels/bot_menu.py` | The bot's custom menu (机器人自定义菜单): the owner's commands, since typed ones misfired |
| `app/panels/digest.py` | 早晚汇总: at the times of day configured in `main-thread.json`, one card at the top level of the owner's private … |
| `app/panels/first_import.py` | 首次导入卡 at the Bridge: once the import ./install starts in the background is done, one card at the top of the … |
| `app/panels/group_boards.py` | 手上的事, the pinned board and 早晚汇总 in each personal group |
| `app/panels/group_context.py` | 群里前面的消息 (COVEY_GROUP_CONTEXT, default on) |
| `app/panels/group_menu.py` | The menu card of a personal group |
| `app/panels/memguard_alerts.py` | The memory watchdog's alerts, sent by the Bridge |
| `app/panels/night_auto_advance.py` | 托管's watcher at the Bridge |
| `app/panels/overview.py` | 手上的事: one card in the owner's private chat with the bot, pinned (Pin 消息), that lists what waits for the owner … |
| `app/panels/owner_ledger.py` | 等用户的账 at the Bridge |
| `app/panels/pins.py` | The pinned board: the owner's private chat's topics pinned (Pin 消息) in the order the Bridge keeps, under … |
| `app/panels/quota_notice.py` | 账号与额度's two notices to the owner |
| `app/panels/quota_return.py` | 额度恢复了的一句话: a turn that failed on a spent quota whose reset is known but further off than … |
| `app/panels/quota_watch.py` | 账号与额度 at the Bridge: one thread that keeps the quota snapshots current, unless COVEY_QUOTA=0 |
| `app/panels/report_data.py` | 用量战报的数：从任务记录（jobs/ 和按月归档）和问题记录算出一期的脱敏数，一次读完（`scan`）各期共用。 |
| `app/panels/report_view.py` | 用量战报 v2 的一期（`build`）：数、署名和私章、抽中的母题、文案和辅助模型的短评，合成网页和飞书出图共用的一份 脱敏数据（字段见 covey/assets/usage_report/v2/README.md）。 |
| `app/panels/revisits.py` | 到点回来看 at the Bridge: a topic that waits on something outside (a training, CI, a deploy) ends its turn with … |
| `app/panels/schedules.py` | 周期任务 at the Bridge (COVEY_SCHEDULES, on unless 0 |
| `app/panels/self_upgrade.py` | 网页上点一下就升级: whether this deployment has a newer version, and its upgrade started from the page and carried on … |
| `app/panels/status_cards.py` | Topic status cards: what the pinned board pins for a topic with a thread in the owner's private chat, in … |
| `app/panels/storage_alerts.py` | The state directory's disk at the Bridge |
| `app/panels/strangers.py` | The one line a person who is not the owner gets for writing to the bot in private |
| `app/panels/topic_seen.py` | Which topics the owner has seen, from Feishu's read receipts |
| `app/panels/usage_report.py` | 用量战报：每 15 分钟静默把各期的脱敏数据算好存起来（网页打开就有，不往飞书发任何东西）；飞书里发 /report（可跟日报、 今日、周报、换一张、隐藏姓名）或叫管家“发一张周报”时，现出一张 2 … |
| `app/panels/wait_remind.py` | 超时提醒 at the Bridge: one thread that, every TICK seconds while the owner turned it on, finds the question … |
| `app/panels/weekly_usage.py` | 本周用量: the bot menu's item answered with a card of the last WINDOW_DAYS days' tasks |
| `app/panels/welcome.py` | The welcome card: sent once per new deployment to the owner's private chat, its examples taken as his messages |

### app/plugins

| 文件 | 管什么 |
| --- | --- |
| `app/plugins/auth_flow.py` | Host-driven unified multi-step login state machine for plugins |
| `app/plugins/manager.py` | High-level PluginManager coordinating store, secrets, markets, supervisor, auth flow and startup … |
| `app/plugins/plugin_alerts.py` | Alerts a plugin sends the owner through the host |
| `app/plugins/supervisor.py` | Subprocess supervisor for isolated Covey plugins: lifecycle, idle reclaim, heartbeat and crash circuit breaker |

### app/project

| 文件 | 管什么 |
| --- | --- |
| `app/project/dispatch_cards.py` | 派发卡, when COVEY_DISPATCH_CARD=1 |
| `app/project/lead_harness.py` | What Harness, model and budget a project's lead runs with, COVEY_PROJECTS=1 |
| `app/project/lead_thread.py` | 负责人话题串: what a project's lead hands its topics, said in the thread under its 专项卡, one message for each call … |
| `app/project/member_asks.py` | 专项子话题直交本专项负责人：活跃专项的子话题在用户亲发或亲答轮次里需要本专项内协作（换模型独立审视、开同专项并行子话题、请同专项话题配合并交回结果）时，直接写入本专项负责人收件箱并唤醒负责人，不绕路找顶层管家，同时保留原 … |
| `app/project/project_approvals.py` | Deploy approvals of a project (WAVE12 C4) |
| `app/project/project_cards.py` | 专项卡, when COVEY_PROJECTS=1 |
| `app/project/project_clicks.py` | What the buttons of a 专项卡 run |
| `app/project/project_context.py` | What a project's memory and library do in the Bridge, when COVEY_PROJECTS=1 and COVEY_PROJECT_MEMORY=1 |
| `app/project/project_end.py` | How a project ends, in one place: done, cancelled |
| `app/project/project_facts.py` | What a project's card says, read from the records |
| `app/project/project_lead.py` | The lead's runs: what a project's lead topic (the 负责人) reads and how its session lives |
| `app/project/project_loop.py` | Continuing runs and guards of a project |
| `app/project/project_members.py` | 话题加入和移出专项: an ordinary topic becomes a member of a project that is there (`join_topic`) and a member an … |
| `app/project/project_slash.py` | Feishu slash shortcuts to reach project leads directly |
| `app/project/project_sorter.py` | 整理专项's judging: what the small model reads and what it may say |
| `app/project/project_talk.py` | Direct conversation entry for a project's lead |
| `app/project/project_tidy.py` | 整理专项: projects grow out of the topics by a mechanism, not by the one look the butler takes when it opens a … |
| `app/project/project_tools.py` | The tools of a project's lead, handlers as app/butler/butler_env.py describes them |
| `app/project/projects.py` | 专项的升级、直接开专项和降级 |
| `app/project/tidy_apply.py` | Doing what 整理专项 decided |
| `app/project/tidy_clicks.py` | The clicks on 整理专项's cards: the proposal card, a row of the 整理专项 card, the reason form, 移出 and the 看板's 整理专项 |
| `app/project/tidy_facts.py` | What 整理专项 reads of the records and says about them, as plain functions of the state directory |
| `app/project/tidy_proposals.py` | The proposal card of 整理专项 and keeping it true |
| `app/project/tidy_run.py` | A whole 整理 (scheduled or asked for) and the 整理专项 card it draws |
| `app/project/tidy_state.py` | What the parts of 整理专项 share and change while it runs |
| `app/project/tidy_web.py` | 整理专项 on the web page |
| `app/project/tidy_words.py` | The words and rows 整理专项 draws a topic with |
| `app/project/topic_promote.py` | 转成专项提醒: an ordinary topic that grew big or into several lines in its own thread is offered, once, a card … |
| `app/project/triage.py` | 专项的问题分流 |
| `app/project/triage_view.py` | The questions held for a project's lead, as the lead reads them |

### app/proxy

| 文件 | 管什么 |
| --- | --- |
| `app/proxy/owner_send.py` | 代发: a message a topic drafted, sent as the owner by the 代答 sender once the owner confirmed it on its card |
| `app/proxy/proxy.py` | Proxy replies (代答), the Bridge's side |
| `app/proxy/proxy_commands.py` | Proxy replies (代答): what the 代答设置 card asks for, its settings, and finding the contacts to whitelist |
| `app/proxy/proxy_intake.py` | Proxy replies (代答): taking messages in, as the owner (the IM events are the bot's and never show the owner's … |
| `app/proxy/proxy_panel.py` | The 代答设置 card: the owner's private-chat panel for 代答 |
| `app/proxy/proxy_resend.py` | The 重新发送 card: a 代答 reply that never went out, offered to the owner to send again |
| `app/proxy/proxy_send.py` | Proxy replies (代答): Feishu as the owner sees it |
| `app/proxy/proxy_topics.py` | Proxy replies (代答): each contact's topic in the proxy group |

### app/questions

| 文件 | 管什么 |
| --- | --- |
| `app/questions/checkpoint_questions.py` | A question that comes with a checkpoint result |
| `app/questions/held_notes.py` | A message sent while several questions wait for answers is kept, not refused |
| `app/questions/native_questions.py` | A backend's question as it arrives |
| `app/questions/provenance.py` | Whether a turn's words are the owner's own |
| `app/questions/question_dedup.py` | Before a question reaches the owner, the same question answered before |
| `app/questions/question_display.py` | Where a question is shown |
| `app/questions/questions.py` | Durable questions: the Questions component, answers and delivery recovery |

### app/steer

| 文件 | 管什么 |
| --- | --- |
| `app/steer/quick_ask.py` | 忙时快问: the owner asks how a topic stands in its thread while it runs a long turn, and a read-only look answers … |
| `app/steer/source_watch.py` | The owner recalled or edited a message the Bridge acts on |
| `app/steer/steer_forms.py` | The 补充 forms of a task: a 补充 click, the form (steer_form_card), a submitted form (submit_steer_form |
| `app/steer/steer_interrupt.py` | A supplement the model has not read yet: how long it has waited, and stopping the command that holds it back |
| `app/steer/steer_receipts_flow.py` | What became of a supplement, on its receipt card |
| `app/steer/steering.py` | Supplements (补充) to a task of this topic: which task takes one, and how it gets there |

### app/turns

| 文件 | 管什么 |
| --- | --- |
| `app/turns/answer_cards.py` | The cards a finished turn's answer went out on: what they say under the answer and keeping their 产物 up to date |
| `app/turns/answer_delivery.py` | TurnDelivery's answer card sent on its own |
| `app/turns/auto_retry.py` | Automatic 检查并继续 after a turn that ended without a reply as one of KINDS |
| `app/turns/browser_waits.py` | 请人接手提醒: while a topic's turn runs, its page of the 常驻浏览器 may wait for the owner |
| `app/turns/context_summary.py` | Capture a finished turn's estimated context breakdown into its job record (worker side) |
| `app/turns/detached.py` | Run each task in its own process so a bridge restart or deploy does not stop it |
| `app/turns/diag_summary.py` | 复制诊断 next to 看原因 under a turn that did not succeed |
| `app/turns/home_turn.py` | The home's part of a turn: the static home block of the rules and what the Harness's environment adds |
| `app/turns/job_dispatch.py` | Running a dequeued job (process_reply_job |
| `app/turns/leftovers.py` | After a turn's backend has closed, the processes its commands left running |
| `app/turns/limit_notice.py` | One notice in the owner's private chat when several topics stopped on the same cause with an automatic retry … |
| `app/turns/live.py` | The 本机实时通道 at the Bridge and in a task runner |
| `app/turns/outbox.py` | Resume delivery of authorized saved replies only |
| `app/turns/policy_guard.py` | Independent policy stop consumer: covers adopted runners from older releases |
| `app/turns/policy_retry.py` | One retry on an older model after an official safety refusal |
| `app/turns/question_bounce.py` | A topic turn's checkpoint card sent back to the turn once before the owner sees it |
| `app/turns/quota_failure.py` | A turn that failed on its model's limit, put right by the gateway's quota snapshot, on a Harness that … |
| `app/turns/record_cards.py` | Writes to a job's card from its record once its own writer has ended (finished, or the job is in another … |
| `app/turns/recovery_cards.py` | The card of a task that did not end as it should (interrupted, failed, or its result not delivered) and the … |
| `app/turns/redelivery.py` | Sending a recorded task's saved result or question again, without running the model (检查并继续 on a task whose … |
| `app/turns/reply_docs.py` | What a card keeps of a reply too long for it, and Markdown exported as a Feishu cloud document when the owner … |
| `app/turns/reply_polish.py` | One-screen digest of long outbound replies |
| `app/turns/repos_turn.py` | The repositories' part of a turn |
| `app/turns/runner.py` | The task runner process: one job of the Bridge, to completion |
| `app/turns/runner_spawn.py` | Starting a job's task runner, the Bridge side of app/turns/detached.py |
| `app/turns/runs.py` | Runs: one job's turn on its Harness's backend |
| `app/turns/saved_send.py` | A turn's saved reply, paused question or canonical text sent the same way on its first send and on each … |
| `app/turns/scheduler_failover.py` | Bridge-side scheduler failover orchestration for butler and project-lead roles |
| `app/turns/sessions.py` | Sessions: one Harness's native-session pointer of a topic |
| `app/turns/stuck_check.py` | 看看: a read-only look at a turn that may be stuck, from the button under its task card's status line, answered … |
| `app/turns/subagent_recovery.py` | What a failed or interrupted Claude turn's subagents delivered, for the next turn |
| `app/turns/tool_limits.py` | What a turn may do beyond the Bridge's words, held where its Harness can |
| `app/turns/turn_delivery.py` | Delivering one finished turn |
| `app/turns/turn_images.py` | Images a running task shows its owner at once: a login QR code, a screenshot he has to act on |
| `app/turns/turn_settle.py` | How a finished turn ended, settled before anything is delivered (rule 5's core) |
| `app/turns/worker.py` | Ordinary topic-job execution and local records |
| `app/turns/worker_failover.py` | 普通话题自动备用 in the Bridge |

### app/web

| 文件 | 管什么 |
| --- | --- |
| `app/web/web_artifacts.py` | 网页按需打开一轮的产物: the page names one file of a turn's 产物 by its `key` and gets, with the operation's ack, what to … |
| `app/web/web_autonomy.py` | The cards that went on by themselves lately, on the web page's 设置 |
| `app/web/web_browser.py` | 网页签 at the Bridge: what the web page needs of the 常驻浏览器 to show a topic's page and let the owner drive it, in … |
| `app/web/web_collect.py` | 网页工作台同步的收集: `Collector` reads the records of the owner's chat and makes the items (topics, turns, questions … |
| `app/web/web_files.py` | 网页上传的附件 |
| `app/web/web_im_assist.py` | 网页聊天区的只读 AI 辅助: a summary of a stretch of a group chat or a thread, or a draft of the owner's reply, from the … |
| `app/web/web_images.py` | The images of a turn on the web page |
| `app/web/web_launch.py` | 网页开新话题 |
| `app/web/web_ledger.py` | 编号总账: where every T number went, in rows that always add up to the latest number |
| `app/web/web_login.py` | 网页登录确认: the page's `login` operation becomes a card in the owner's private chat, and the owner's click on it … |
| `app/web/web_memory.py` | The web page's memory |
| `app/web/web_ops.py` | 网页上发来的操作怎么执行: `Ops.run` does one operation of the page's outbox as the owner's own and says (state, message) … |
| `app/web/web_pairing.py` | 网页工作台同步里不碰 Collector 缓存的那部分 |
| `app/web/web_panels.py` | 网页设置页的设备和代答两页 |
| `app/web/web_plugin_images.py` | Chat plugins' pictures on the web page by what they are |
| `app/web/web_plugins.py` | Web workbench Plugin Center controller |
| `app/web/web_push_client.py` | 网页工作台同步的客户端: the page's /openapi over HTTP (`Client`, `WebError`) |
| `app/web/web_quota.py` | 账号与额度 on the web page |
| `app/web/web_room.py` | What the web page's room needs beside the butler's and the leads' turns |
| `app/web/web_rules.py` | The rules of 配置 on the web page's 设置 |
| `app/web/web_said.py` | Who said a topic's owner line and the words the web page shows for it |
| `app/web/web_session.py` | 会话状态 on the web page |
| `app/web/web_settings.py` | 网页工作台的设置页 |
| `app/web/web_switch.py` | 网页换配置 |
| `app/web/web_sync.py` | 网页工作台同步: pushes the state of the owner's projects, topics, turns and questions to the web page (网页应用) and … |
| `app/web/web_turns.py` | What a turn tells the web page beside its words |

### cards

| 文件 | 管什么 |
| --- | --- |
| `cards/answer_card.py` | What follows a finished turn's answer on its answer card in the topic and on its relay at the private chat's … |
| `cards/app_setup.py` | The 飞书应用待补 card: what the app lacks, then the run's steps, then what it added |
| `cards/artifact_panels.py` | The 产物 panels of a task card: Drive links and uploading state, and the older per-file send buttons |
| `cards/batch_switch.py` | The 批量换配置 card: the topics the butler or a project's lead would switch to another Harness, model or budget … |
| `cards/board.py` | The bot menu's 看板: what is going on in the owner's private chat now, in the 夜航 look |
| `cards/card_cost.py` | What a card costs CardKit, which refuses one over its size (code 200860) |
| `cards/cardkit_actions.py` | What a CardKit write says, as plain JSON |
| `cards/collab_card.py` | The 协作卡: one card in the integrator's thread that says how a collaboration stands, drawn whole from … |
| `cards/council_card.py` | 讨论聊天室实况卡（app/council_cards.py）：在话题串内以单张原位更新卡片投影主持人五步讨论聊天室进度、议题焦点与各方发言气泡。 |
| `cards/digest.py` | The digest card: sent at the times the deployer set, at the top level of the owner's private chat |
| `cards/directory.py` | The directory browser card |
| `cards/dispatch_card.py` | The 派发卡 |
| `cards/elements.py` | Schema 2.0 card skeletons and the buttons several cards share |
| `cards/facts.py` | A turn's figures from its process snapshot, worked out in one place for the task card's tiles and the answer … |
| `cards/first_import.py` | The 首次导入 card: what the import already took on its own (本机历史检索、常用路径) and what one click adds (没做完的事, 专项 … |
| `cards/held_note.py` | A held note's card: a message sent while the topic's questions wait, saved to go with the answer |
| `cards/launch_config.py` | The launch card: its form and the model-scoped reasoning choices on it, and the settings list it shares with … |
| `cards/launch_receipt.py` | The card a submitted launch form becomes: its immutable topic configuration |
| `cards/node_cards.py` | The cards of nodes: an alert (testbox 内存紧张, what was seen, since when, who used the most memory |
| `cards/overview.py` | The 手上的事 card, pinned in the owner's private chat with the bot and redrawn whole as its tasks change, in the … |
| `cards/owner_send.py` | The 代发草稿 card: a message a topic drafted for the owner to send as themselves |
| `cards/pages.py` | A card's text too large for one card message, over as many cards as it takes, each in the look of the card it … |
| `cards/project_card.py` | The 专项卡 |
| `cards/project_proposal.py` | 整理专项's cards: the proposal card (建个专项？), its rename form, the 整理专项 card of a scheduled or asked-for 整理, and … |
| `cards/project_slash.py` | Feishu cards for slash-command direct access to project leads |
| `cards/proxy_panel.py` | The 代答 card, the bot menu's 代答 panel: on or off and the group in its title bar |
| `cards/proxy_resend.py` | The 重新发送 card: in a contact's 代答 topic, a reply that never went out (Enter never pressed, every try), with … |
| `cards/question_cards.py` | The question form, its standalone card, the feedback card and the answer notices |
| `cards/quick_ask.py` | 忙时快问's card: the read-only look's answer in the topic's thread, under the owner's question, saying it is a … |
| `cards/recovery.py` | The buttons that rerun a stopped task, and the card of one whose task card cannot take them any more |
| `cards/relay_card.py` | The card a topic turn's outcome takes back to the butler's top level |
| `cards/review.py` | Shared history and chat-card rendering helpers |
| `cards/rewind.py` | The ↩️ 回退 button and card |
| `cards/rich_body.py` | A reply's 富文本块 as card elements |
| `cards/settings_rows.py` | The rows of 配置 on the web page's 设置 |
| `cards/source_note.py` | The line a topic's thread gets when the owner recalled the message it was opened or handed work from |
| `cards/status_card.py` | The topic's status card |
| `cards/steer_form.py` | The 补充 form, what stands in for it once it can send nothing, and the task card's 最新补充 line |
| `cards/steer_receipts.py` | The receipt card of a supplement sent into a running task |
| `cards/streaming.py` | The streaming task card: the whole card built from a job (build_stream_card), its title row, buttons and body |
| `cards/switch_form.py` | The 🔁 换配置 card |
| `cards/system_alert.py` | The alert a plugin's background monitor sends the owner |
| `cards/task_figures.py` | The task card's figures: the tiles (开始 or 用时, token, 速度, 上下文 |
| `cards/task_status.py` | The task card's status line |
| `cards/topic_actions.py` | Buttons that act on a whole topic: 换配置 and 回退 |
| `cards/topic_card.py` | The topic card (话题卡): the root message of a topic the butler opens |
| `cards/topic_promote.py` | 转成专项提醒's card: an ordinary topic that grew big or into several lines is offered, once, in its own thread, to … |
| `cards/trace.py` | Text helpers the process panel is drawn with |
| `cards/trace_updates.py` | Keep the process panel mounted while its content changes |
| `cards/trace_view.py` | Feishu rendering from an isolated execution snapshot |
| `cards/ui.py` | The shared parts of the 夜航 look as schema 2.0 card elements |
| `cards/ui_card.py` | A ui block as card elements at its inputs' values |
| `cards/web_links.py` | The web page's addresses the cards link to, and the button that opens one |
| `cards/web_login.py` | The 网页登录确认 card: a browser asks to sign in to the 网页工作台 and the owner says 允许 or 不是我 in the private chat |
| `cards/weekly_usage.py` | The 本周用量 card, the bot menu's 用量 panel, in the 夜航 look: the window in its title bar |
| `cards/welcome.py` | The welcome card in the 夜航 look: what this machine has, how a message is answered, three examples |
| `cards/workspace_manager.py` | What is left of the retired 工作区 card, which no entry sends any more |

### core

| 文件 | 管什么 |
| --- | --- |
| `core/acp_agents.py` | ACP agents of harnesses.json (`acp_agents`): the programs the ACP Harness drives, each a provider of it |
| `core/agent_command.py` | 直答话题: `/agent <要做的事>` opens a topic that answers with its final words alone, the switch, the command's words … |
| `core/agent_history.py` | The owner's own Claude Code and Codex sessions on this machine, read for 首次导入 and the history index |
| `core/agy_home.py` | A HOME of its own for one Antigravity (`agy`) run that must leave nothing behind |
| `core/agy_tools.py` | Active alert store for Antigravity turns whose core Bridge MCP tools were dropped by budget trimming |
| `core/app_manifest.py` | What the Feishu app behind a Bridge must have, and what its online version lacks |
| `core/ask_kinds.py` | 照常要问用户的五类事 (部署、删除、花钱、对外发送、占机器) in one place |
| `core/assist.py` | 辅助模型: what the background model calls (分流, 整理专项, 看看, 记忆) share across processes, in … |
| `core/attachments.py` | Image attachments a Harness hands its model itself (Claude Code's stream-json input), and the files a … |
| `core/avatars.py` | The avatars of the private chat's cards: which picture a speaker has, and the image keys Feishu gave them |
| `core/background.py` | The work a task runner finishes before it exits |
| `core/backup.py` | The daily backup of a state directory |
| `core/bg.py` | 长命令 (covey bg): data contract, safe file readers, process-group verification and per-topic records |
| `core/bg_cli.py` | `covey bg`: start, list, stop and watch local 长命令 from inside a topic turn |
| `core/board_read.py` | What the owner's private chat's topics are doing, as the records say it |
| `core/browser_client.py` | Where the 常驻浏览器 lives and the client of its socket |
| `core/browser_drive.py` | Who may drive one page of the 常驻浏览器: nobody, the topic's Harness or the owner, one at a time |
| `core/browser_env.py` | Where the headless browser lives and how it starts, and which interpreter has Playwright (`playwright_python`) |
| `core/browser_mcp.py` | A topic's browser tools |
| `core/budgets.py` | 思考预算登记处：一个模型有哪些思考预算档位、没人选过时用哪档、存下的档位它没有时实际跑哪档，只在这里定。 |
| `core/butler.py` | The butler (管家): the owner's private chat with the bot, at its top level, talks to one long-lived Claude Code … |
| `core/butler_mcp.py` | The MCP server in the butler's session, run as bin/covey_butler_mcp.py by the Claude Code of a butler job |
| `core/butler_opened.py` | The butler's requests that opened, forked or handed on to a topic |
| `core/butler_requests.py` | The butler's tool channel |
| `core/butler_settings.py` | The butler's settings: <state>/main-thread.json |
| `core/butler_tool_specs.py` | The Bridge tools the butler's session gets |
| `core/butler_tracks.py` | 多路并行: the butler's family of topics, one per track (路) |
| `core/by_line.py` | Who did it and when, the grey line a group's card writes under its result |
| `core/card_limits.py` | What one Feishu card may hold, measured the same way wherever it is drawn or sent |
| `core/card_sequence.py` | One rule for the sequence of every CardKit write to an existing card |
| `core/channel_ids.py` | Cross-channel entity IDs: legacy prefix-free Feishu IDs and colon-free external namespaces |
| `core/channels.py` | Channel-agnostic contracts, optional traits, fence-safe text splitting, Markdown cleaning, and option matching |
| `core/checkpoint.py` | Durable task checkpoints written by the agent and read by the bridge, and the artifacts a task lists in one |
| `core/claude_retention.py` | How long Claude Code keeps its session transcripts, read from its settings (never changed here) |
| `core/collab.py` | 多参与者协作的契约: who owns the delivery of what the owner said (`route`), the states of a collaboration and of each … |
| `core/collab_records.py` | 协作记录: one file a collaboration, <state>/collab/<id>.json, written by the Bridge alone, under its lock and … |
| `core/completion.py` | One post-root deadline, independent of model-request retry policy |
| `core/context_breakdown.py` | Estimate how a session's active context window breaks down across tool output, chat, system/tools, rules and … |
| `core/criteria.py` | A topic's completion criteria (完成标准) |
| `core/defaults.py` | Product defaults, separate from provider-native default metadata |
| `core/deliveries.py` | Supplements sent into a running task: one delivery record each |
| `core/delivery_pipeline.py` | 交付进度: where the changes are between landing on main and being live on this machine's Bridge and web page, and … |
| `core/delivery_state.py` | 话题的交付状态: the layer of the 结果收件箱 a topic's result is in, and where the commits of its newest delivery are now |
| `core/device_access.py` | The device channel (设备通道): what a topic's Harness does from the home on a device of devices.json, in one place |
| `core/device_cli.py` | `covey device`: the command every Harness runs from its shell to use a device |
| `core/device_link.py` | DeviceProcess: a Harness process that runs on a device, dressed as the `subprocess.Popen` the backends use |
| `core/device_native.py` | Codex 原生快路 (F2b): a Codex topic's commands, patches and images run on a writable device of devices.json by … |
| `core/device_probe.py` | A device's self-check |
| `core/device_reap.py` | What a device may still hold of a task the hub has given up on |
| `core/device_shim.py` | The device-side program the hub pushes over ssh: it supervises Harness tasks and serves files, stdlib only |
| `core/device_tools.py` | The device channel's reading tools for a turn whose shell cannot run `covey device` (外壳 B) |
| `core/device_transport.py` | The hub's side of the device shim's wire protocol |
| `core/devices.py` | Devices: other machines (Linux over ssh) a topic can work on instead of this one |
| `core/diff.py` | Per-job workspace diff capture for shared Harness bridge jobs |
| `core/dispatch_records.py` | The records of the 派发卡 |
| `core/dropped_config.py` | What a deployment configured that this release no longer uses |
| `core/env.py` | Environment variable names: `COVEY_<X>` is the name, `LARK_BRIDGE_<X>` the old one that still works |
| `core/exec_targets.py` | Remote execution targets for supported Harnesses (default off) |
| `core/extensions.py` | Optional extension packages: which are enabled, where they are found, the data and features they add |
| `core/fact_check.py` | A turn's reply looked at against what is there, without a model (实查观测) |
| `core/failure.py` | Why a turn did not succeed and what can be done next, in plain words |
| `core/failure_rules.py` | What a failure's words, or the structured code it came with, mean in Covey's failure codes or in a reason of … |
| `core/fast_json.py` | Fast JSON serialization and parsing backed by Rust orjson, falling back to stdlib json when unavailable |
| `core/figure.py` | `covey figure`: `guide` prints how a figure is drawn and put in a reply |
| `core/figure_native.py` | Structured native figure specs (flow, chart, table) for `covey figure` |
| `core/figure_shot.py` | The screenshots of `covey figure render`, run alone by the interpreter that has Playwright with `-I` |
| `core/file_cache.py` | The Bridge's copy of the small files its web page and boards look at on every pass (the page's config … |
| `core/file_lock.py` | Explicit host-local lock files |
| `core/first_import.py` | 首次导入, its first part (no model, nothing sent to Feishu) |
| `core/gates.py` | What a topic may do on its Harness |
| `core/gateways.py` | 模型网关的配置：一个网关是按协议面描述的 HTTP 模型上游（OpenAI Responses / Anthropic Messages / Gemini GenAI），可以有多个。 |
| `core/git_guard.py` | 仓库出口检查's commit guard |
| `core/glossary_words.py` | The retired words of docs/glossary.md (名词 · 不再用) as one pattern, read from the glossary itself |
| `core/groups.py` | The group records: one per group, `<state>/groups/<sha256(chat_id)>.json`, with `chat_id`, `active` … |
| `core/harness.py` | Harness adapter contracts for the Feishu bridge |
| `core/harness_probe.py` | Harness 能不能真的调通：跑一次最便宜的真实调用（claude -p、codex exec、agy -p），把失败分成几类。 |
| `core/history_index.py` | 本机历史检索: an index of the owner's own Claude Code and Codex sessions, made by 首次导入 and kept up by `build` … |
| `core/history_storage.py` | A topic's history: appending a turn's rows (append_history), reading the latest ones and rounds … |
| `core/home.py` | The deployment's home (主目录): where every topic starts, and where its outputs go |
| `core/home_files.py` | The home's files as the web page reads and writes them (data contract v52) |
| `core/home_search.py` | The home-search rule |
| `core/home_switch.py` | The record of a change of home (DESIGN 6.4): <state>/home-switch.json, one file, the latest change only |
| `core/http_upstream.py` | Requests a local relay or gateway sends on to its upstream, and the answer it passes back |
| `core/ignored_env.py` | Backend parameters the environment no longer sets, and the two whose old values a service must not keep |
| `core/import_candidates.py` | 首次导入's second part, its rules only (no model) |
| `core/inbound_ledger.py` | 用户消息的去向: where each message the owner sent went, as one read |
| `core/job_archive.py` | 按月归档 (COVEY_ARCHIVE_DAYS, off unset) |
| `core/jobs.py` | Shared durable job-state helpers for the Feishu bridge scripts |
| `core/knowledge.py` | 知识条目: short entries the owner asked to be remembered ("记一下"), kept in one place so every Harness reads them … |
| `core/lanes.py` | Main / side lane definitions, weekday quiet-window rules, and optional per-state runtime quiet-window config |
| `core/lead_only.py` | The Bridge's lines written for a project's lead alone, which a lead's hand-on never quotes to a topic |
| `core/limit_reset.py` | When a model limit resets, and what a passing server fault looks like, read off Claude Code's own output |
| `core/limits.py` | Shared business and tool limits: single source of truth for lengths, counts, and sizing rules |
| `core/listen.py` | Where a local server listens (`parse_bind`: `[::]:10601`, `0.0.0.0:10601` or a bare port, meaning `[::]` |
| `core/live_book.py` | The Bridge's copy of running tasks' traces and checkpoints, as the 本机实时通道 brings them |
| `core/live_channel.py` | The 本机实时通道: what a task runner writes reaches the Bridge's memory as it is written, over a Unix datagram … |
| `core/lock_root.py` | The lock directory a process takes from the service manifests, so that it locks where the services do |
| `core/locks.py` | Resource-scoped locks |
| `core/logs.py` | Logs of a state directory |
| `core/longtask.py` | Long-task status: the thread that watches a running turn (TaskMonitor) |
| `core/look.py` | How a state looks on all three surfaces: the chat's cards, the bot menu's panels and the web page |
| `core/loop_guard.py` | Single-turn runaway loop guard across Harnesses |
| `core/loops.py` | The Bridge's background threads |
| `core/maintenance.py` | Daily maintenance of a state directory: a verifiable backup, archival and bounded storage |
| `core/maintenance_report.py` | How maintenance's --dry-run words what it would do |
| `core/maintenance_rules.py` | The rules of daily maintenance |
| `core/mcp_stdio.py` | A stdio MCP server's JSON-RPC 2.0 frame, shared by the Bridge's MCP servers |
| `core/memory.py` | The one read port of the owner's memory |
| `core/memory_gate.py` | The write gate of a memory entry: what is refused or rewritten, what is only flagged |
| `core/memory_rank.py` | How relevant and how useful a memory entry is: absolute similarity, the scope weights and one ranking |
| `core/memory_rev.py` | The memory's one change sentinel, `<state>/memory/.rev` |
| `core/memory_review.py` | The one review queue of the memory: what someone other than the owner proposes waits here |
| `core/memory_search.py` | 查记忆: every entry of the memory store looked up by its words, ranked the one way the turn's block, the tools … |
| `core/memory_usage.py` | Which memory lines the turns used and carried, so what is never of use goes first and in time out of the way |
| `core/memory_words.py` | What the owner reads where a reply names a memory short code: the entry's title, never the code |
| `core/memstore.py` | The one memory store: every entry, whatever file holds it, as one `Entry` with a short code |
| `core/menu_choice.py` | A model menu's entries and the choices on them |
| `core/message_ref.py` | Authoritative Feishu message ID checks and synthetic ID unwrapping |
| `core/metrics.py` | Content-free job timings |
| `core/migrate.py` | One-time migrations of old records, so the code that reads records needs no compat branch for them |
| `core/model_council.py` | 话题内多模型讨论的数据与存储（<state>/topics/<topic>/councils/<id>.json）：记录一次多模型评审/互评的参与者、各轮发言与状态。 |
| `core/model_health.py` | Per-model runtime health observations and circuit-breaker cooldowns under <state>/backend-health/ |
| `core/model_names.py` | How model ids read: a readable name from an id, the budget a preset id ends with and where a budget ranks |
| `core/model_policy.py` | Bounded model safety metadata and user-facing stop reasons |
| `core/model_settings.py` | Persisted model defaults with per-job configuration snapshots |
| `core/night_auto_advance.py` | 夜间自动推进 and 托管: a topic's question card nobody answers goes on with its recommended options once the owner's … |
| `core/node_agent.py` | The Node: the program that stays on a device (and on the hub itself) and keeps one connection to its hub |
| `core/node_rules.py` | The rules that turn a node's samples into alerts, as pure functions |
| `core/nodes.py` | Nodes (节点): the machines that keep a connection to this hub, the hub itself included, and what they report |
| `core/notes.py` | Local Markdown note storage for topics and projects (zero network calls) |
| `core/occupancy.py` | Who is changing what right now (活跃写仓与远端占用) |
| `core/one_shot.py` | One question to a Harness CLI and nothing else |
| `core/owner_identity.py` | Logical owner identity and primary space, backwards-compatible with legacy Feishu files |
| `core/owner_ledger.py` | 等用户的账: what waits for the owner in a chat, one entry a thing with the card it is opened on, and the record of … |
| `core/owner_send.py` | 代发 records: a message a topic drafted for the owner to send as themselves, sent only once the owner confirmed … |
| `core/path_ledger.py` | The paths the topics came across that the repo map does not list |
| `core/path_memory.py` | 常用路径进记忆: what the owner asks to remember of a path, a path's one-line 用途 from its own guide, and 整理记忆's part |
| `core/path_probe.py` | What a path is, looked at with a bound on each look |
| `core/paths.py` | Resolve service storage independently of the execution workspace |
| `core/placement.py` | Where a turn's words go in the private chat: one table, the layout by the role |
| `core/plugin_cache.py` | What the hot paths build from the plugin files, kept in memory and built again only when those files change |
| `core/plugin_catalog.py` | Unified read-only plugin catalog projecting new plugins and legacy `core_hook` extensions |
| `core/plugin_gateways.py` | Model gateways that enabled plugins contribute (`contributes.model_gateways`), read from the plugin files |
| `core/plugin_inject.py` | Pure-stdlib per-turn static plugin skill and stdio MCP injector with multi-Harness budget guards |
| `core/plugin_logs.py` | Per-plugin 2000-line memory ring logs with dual-layer redaction and rotating `0o600` disk storage |
| `core/plugin_manifest.py` | Parse and validate `covey-plugin.json` v1 manifests, capability slots, SemVer ranges and permissions digests |
| `core/plugin_market.py` | Dual static plugin markets (`covey-plugins.json`), SHA-256 verification, two-step install, rollback and … |
| `core/plugin_media.py` | Reading a picture or file a plugin saved in its own data directory (the im_chat `im.media` answer), without … |
| `core/plugin_ops.py` | Persisted async operation ledger with startup reconciliation |
| `core/plugin_presets.py` | Static one-click plugin preset manifests (`covey-preset.json` v1), validation and idempotent planning |
| `core/plugin_rpc.py` | Bidirectional NDJSON JSON-RPC 2.0 transport for isolated plugin subprocesses |
| `core/plugin_schema.py` | Restricted JSON Schema subset for plugin configuration forms, value validation and upgrade checks |
| `core/plugin_secrets.py` | Sealed credential storage for plugins and shared account connections |
| `core/plugin_store.py` | Plugin storage layout and locked state records under `<COVEY_DATA_HOME>/plugins/` and `<state_dir>/plugins/` |
| `core/policy_feed.py` | Validate metadata-only policy observations and bind them to a single task interval |
| `core/policy_process.py` | Stop one identity-checked task tree, including children with their own sessions |
| `core/principles.py` | The owner's principles |
| `core/privacy_rules.py` | Generic privacy scanning rules shared by `scripts/privacy_check.py` and `covey plugins validate` |
| `core/private_home.py` | A HOME of its own for a CLI's run (a whole HOME, or a Harness's directory like CODEX_HOME) |
| `core/process.py` | Which processes belong to whom |
| `core/process_env.py` | Environment for backend child processes, and on/off switches read from the environment |
| `core/procfs.py` | A process's /proc/<pid>/stat and this boot's id, read one way for every reader in the package |
| `core/progress.py` | A running turn's progress worked out in one place (`progress`), for every reader that says how a turn is going |
| `core/project_actions.py` | 动作: the few things a project's goal is split into, each with its items of the 目标检查表 and the topics that work … |
| `core/project_checklist.py` | 目标检查表: a project's done-when as a few items its lead keeps, and the 协作 gaps it has not dealt with yet, as … |
| `core/project_gates.py` | 专项问题分流的硬闸（docs/projects.md 专项的问题分流）: the words that keep a project's topic's question from the lead |
| `core/project_library.py` | The library of a project |
| `core/project_memory.py` | The memory of a project |
| `core/project_proposals.py` | 整理专项's records and switches: what was proposed, what the owner decided and what 整理专项 must not do again |
| `core/project_slash.py` | Feishu slash shortcuts to reach project leads directly |
| `core/projects.py` | 专项: a long job the butler hands to one lead topic (the 负责人) that dispatches and follows several member topics |
| `core/protocol.py` | Versioned public Harness events |
| `core/providers.py` | Where a Harness's models come from, in one table |
| `core/proxy.py` | Proxy replies (代答): the owner's whitelist of chats and each batch of their messages taken in |
| `core/qr.py` | 二维码：把一段文字（链接）编成 QR，给 ./install 在终端里画、存 PNG（service/installer.py）。 编码用的是 Project Nayuki 的 QR Code generator … |
| `core/qrcodegen.py` |  |
| `core/question_gate.py` | Whether a question card goes back to the model once before the owner sees it (问题卡退回) |
| `core/queued_inputs.py` | 话题内可编辑的待发消息队列（<state>/topics/<topic>/queued-inputs.json）：借鉴 Codex 的 Queued Messages， … |
| `core/quick_ask.py` | 忙时快问: whether the owner's message in a topic's thread, sent while the topic runs a long turn, only asks how … |
| `core/quiet_hours.py` | The quiet hours at night, when a message that can wait is held until they are over |
| `core/quota.py` | 额度快照: every quota source (agy's accounts, the gateway Claude Code signs in to, a command or an address the … |
| `core/quota_hold.py` | A model gateway's spent daily quota, held until it resets so that new requests on it fail here at once |
| `core/quota_sources.py` | 额度来源: who gives the snapshots core/quota.py keeps, and reading one |
| `core/recovery.py` | What a failed, interrupted or stopped task's record allows next, decided in one place |
| `core/remote_mcp_bridge.py` | Stdio MCP server bridging supported Harnesses to a remote executor via HTTP Keep-Alive relay |
| `core/reply_check.py` | Deterministic readability triage, jargon/calque guards, report density checks, and fact preservation … |
| `core/reply_state.py` | The verified reply and the outcome of one turn of Codex or dsh |
| `core/repo_check.py` | 仓库出口检查: what a turn wrote into repositories that are not Covey's own, read for Covey's inside words |
| `core/repo_words.py` | Covey's inside words in what is written into a repository: the patterns 仓库出口检查 and its commit guard share |
| `core/repomap.py` | The repo map: the git repositories and plain directories this deployment works in, on this machine or on a … |
| `core/report_copy.py` | 用量战报 v2 的文案：128 条精写库（assets/usage_report/v2/copy_bank.json：64 条图上短句、64 条发群配文）怎么挑、 怎么填，辅助模型现写的短评交出去什么、回来怎么验。 |
| `core/report_motifs.py` | 用量战报 v2 的 32 套视觉母题：元数据（assets/usage_report/v2/motifs.json）、四维确定性种子和防重抽签。 |
| `core/report_style.py` | 用量战报的样子：共享色盘与文案库（assets/usage_report 下的 palettes.json、copy.json）怎么读、怎么挑、怎么填。 |
| `core/result.py` | Validated root reply identity, separate from execution and continuation rights |
| `core/result_row.py` | A Claude Code result row read alone: what failed and what it said (`result_failure`, `claude_words`) |
| `core/revisit_checks.py` | 条件回看: a revisit that also names a check, one command the Bridge runs every few minutes on its own, no model … |
| `core/revisits.py` | 到点回来看: a topic ends its turn with `revisit` in its checkpoint (when, and what to look at) and the Bridge … |
| `core/rich_md.py` | 富文本块: the few kinds of block a reply's Markdown may hold beyond CommonMark and GFM, told apart line by line … |
| `core/role_rules.py` | What the owner adds to a role's rules (我的追加) |
| `core/roster.py` | The Harness backends the unified bot routes, in one table |
| `core/run_dir.py` | The run directory of a job handed to a task runner, `<state>/runs/<job>/` |
| `core/same_account.py` | Which providers of a Harness are one account |
| `core/saved_results.py` | Private saved replies |
| `core/scheduled_topics.py` | 按星期定时自动开启新会话 (COVEY_SCHEDULED_TOPICS, default off) |
| `core/scheduler.py` | Bounded concurrency across topics |
| `core/scheduler_failover.py` | Runtime failover state and multi-subpool matching for scheduler roles (butler and project leads) |
| `core/schedules.py` | 周期任务 (COVEY_SCHEDULES, on unless 0 |
| `core/search_index.py` | SQLite WAL + FTS5 trigram full-text index for butler_search: sub-millisecond turn and checkpoint lookup |
| `core/serving.py` | The thread a local HTTP server serves on |
| `core/session_guard.py` | Block only the affected native identity |
| `core/session_state.py` | A topic's native session id in its state file, read (read_session_id) and replaced only from the revision it … |
| `core/slash_catalog.py` | Catalog of slash commands and locally installed skills for the Web Workbench composer |
| `core/source_book.py` | The owner's messages the Bridge still acts on, kept so a recall or an edit of one is noticed |
| `core/spaces.py` | Spaces: the chats the Bridge works in, and what each is for |
| `core/sqlite_cache.py` | SQLite WAL-mode cache for JsonDirectoryStore: host-local cache storage and bounded LRU connection pool |
| `core/stale.py` | Which waiting jobs and pending questions waited too long (`stale_records`), and the notes they are closed with |
| `core/state.py` | Shared local state and workspace helpers for Feishu bridge scripts |
| `core/status_line.py` | The task card's status line as pure functions of what one TaskMonitor tick saw |
| `core/statuses.py` | The status machines of the records |
| `core/stdio_process.py` | A Harness's process on pipes (StdioProcess) and JSON-RPC over its stdin and stdout (JsonRpcProcess), for the … |
| `core/steer.py` | What became of a supplement sent into a running task, and which are urgent |
| `core/steps.py` | The steps an adapter publishes as `tool` events (a tool call, a command, a compaction) and the words a model … |
| `core/storage_watch.py` | What this process saw of its disk going wrong, kept in memory for the health snapshot, the diagnostics and … |
| `core/store.py` | Indexed JSON records with legacy-compatible reads and isolated invalid files |
| `core/subagents.py` | Persistent subagent tracker for Codex sub-agents (and grandchildren) |
| `core/switches.py` | Deployment settings shown in diagnostics and retired/redundant manifest keys for `covey_service.py prune-env` |
| `core/task_processes.py` | What a task's commands leave running once its Harness has closed, found by the marker its runner puts in its … |
| `core/text.py` | Text shown on a card from what a task or a tool said: secrets hidden, bounded, escaped |
| `core/timing.py` | Millisecond timing of the live flows: where the time from a message or a click to what the user sees goes |
| `core/tokens.py` | The web workbench's design tokens: every colour, scale and motion value of its stylesheets, in one table |
| `core/toml_compat.py` | A TOML reader for Python 3.10, which has no tomllib |
| `core/tool_limits_map.py` | A turn's tool limit and what each one holds it to, in one table for every backend |
| `core/topic_first.py` | 话题优先 (COVEY_TOPIC_FIRST, on unset |
| `core/topic_gist.py` | 话题要点: a few lines each topic keeps of what it is about at heart, written by the topic's own model at the end … |
| `core/topic_memory.py` | The memory of one topic |
| `core/topic_pins.py` | The topics the owner pinned (置顶) on the web workbench, top of its sidebar |
| `core/topic_repos.py` | The repositories a topic uses (`topic.json` `repos`), the repository of a path, and a task's requests to use … |
| `core/topic_seen.py` | When the owner last saw each topic |
| `core/topic_wake.py` | Shared topic eligibility gate for 条件回看 and 长命令 (covey bg) |
| `core/topics.py` | Durable, chat-scoped Feishu topic -> Harness session bindings, and the readers and writers of a topic's … |
| `core/trace.py` | A turn's execution trace as data (ToolTrace) |
| `core/trace_store.py` | Process records on disk: one append-only file per task, outside the job record |
| `core/track_ledger.py` | The family ledger of 多路并行: what the butler's other tracks answered, for the butler's next turn to read |
| `core/track_route.py` | Where a new butler message goes when the family already has live tasks: the rule layer of the message router |
| `core/triage.py` | 问题分流的记录和开关: what a question record says about being held for a project's lead, and the switch |
| `core/ttft.py` | Numeric first-output timing |
| `core/turn_outcome.py` | How a turn that a Harness ran in a process of its own ends, the same for every backend (agy, dsh, ACP, Codex) |
| `core/turn_source.py` | 轮次来源: what started a turn, as a field only the Bridge writes, so no reader guesses it from a message id or a … |
| `core/turn_words.py` | The words the cards, the pinned board and the butler say about a turn and a topic, in one place |
| `core/ui_command.py` | `covey ui`: `guide` prints how a ui block is written |
| `core/ui_samples.py` | 样张: a checkpoint question's option may carry `sample`, the absolute path of a JSON file with a card (schema … |
| `core/ui_spec.py` | 智能 UI 的 ui 块: a reply's ui fenced block is a JSON tree of components, checked here once (`parse` |
| `core/updates.py` | Per-task coalesced UI updates, isolated from backend event handling |
| `core/upgrader.py` | Where a bot's upgrader is |
| `core/usage.py` | Numeric-only output throughput |
| `core/versions.py` | Semantic release versions, git tag resolution and release notes parsing |
| `core/wait_remind.py` | 超时提醒: a question card that waits for the owner and will not go on by itself is told of once, in a short … |
| `core/waiting.py` | Unified pure read model for topic waiting and blocking state (`waiting_on`) |
| `core/web_backup.py` | 自托管网页的数据库备份与恢复: the page's own PGlite database in the daily backup and back out of it |
| `core/web_ended.py` | Topics the owner ended (终结) on the web page's 看板: `<state>/web/ended.json` {chat: {topic: {at, job}}} |
| `core/web_profile.py` | 代答's Feishu web login (its browser profile) |
| `core/web_sync.py` | 网页工作台同步的数据: the config, the four kinds of items pushed to the web page, the ledger of the operations fetched … |
| `core/welcome.py` | The welcome card's record and a new deployment's first answer, as the Bridge and ./install read them |
| `core/worker_failover.py` | 普通话题自动备用: which equivalent model an ordinary topic moves to when its route is out, and the records that say so |
| `core/workspaces.py` | Local allowlist and immutable topic workspace bindings |

### feishu

| 文件 | 管什么 |
| --- | --- |
| `feishu/app_config.py` | The app's online configuration, read as the bot through Feishu's official API (no login) |
| `feishu/app_console.py` | The Feishu developer console, driven by a headless Chromium logged in as the owner |
| `feishu/avatars.py` | The image key of an avatar |
| `feishu/cardkit.py` | Shared CardKit API helpers for Feishu bridge scripts |
| `feishu/connections.py` | Linux event-bus transport watchdog, independent of user message activity |
| `feishu/delivery.py` | Shared Feishu message delivery helpers for bridge scripts |
| `feishu/docs.py` | User-mode Feishu cloud document wrapper via `lark-cli --as user` |
| `feishu/drive.py` | The bot's cloud space (Drive) through lark-cli: one call, one upload, and a file uploaded for a chat message |
| `feishu/event_spool.py` | Events the SDK connection took in, kept in the state directory until they are handled, so a stop, a restart … |
| `feishu/events.py` | Shared Lark event consumer helpers for Feishu bridge scripts |
| `feishu/forward.py` | The model text of a quoted message (render_replied_message_context) and of a merged forward, nested forwards … |
| `feishu/install_browser.py` | ./install 用的浏览器会话：一个无头 Chromium 扫一次码，从头到尾替用户点完建应用、授权和开发者后台补配置。 在装了 Playwright 的 Python … |
| `feishu/media.py` | A received Feishu message as the text its model is sent (enrich_incoming_event) |
| `feishu/mentions.py` | Mentions in a Feishu message |
| `feishu/message_parts.py` | The content of a Feishu message as lark-cli and the message API give it |
| `feishu/message_read.py` | Reading from Feishu through lark-cli |
| `feishu/message_request.py` | The argv of the bot's `im +messages-send` / `+messages-reply` (message_argv), and the request lark-cli makes … |
| `feishu/messenger.py` | The Bridge's outbound Feishu boundary: text messages, card messages, published cards and CardKit writes |
| `feishu/outgoing_images.py` | The local images an answer's Markdown links to, uploaded to Feishu and linked by their image key instead … |
| `feishu/sdk.py` | Opt-in long-lived bot SDK for CardKit writes and message sends and reads |
| `feishu/slash_commands.py` | The bot's Feishu slash commands, synced as the bot through the official API (no browser) |
| `feishu/transport.py` | Structured delivery failures and durable, bounded idempotent CLI writes |
| `feishu/web_client.py` | Feishu web, driven by a headless Chromium logged in as the owner, for the acceptance page of the browser … |
| `feishu/web_service.py` | Feishu web's browser service, for the acceptance page alone |
| `feishu/ws_intake.py` | The bot's four events over one lark_oapi WebSocket instead of four lark-cli consumers |

### service

| 文件 | 管什么 |
| --- | --- |
| `service/app_check.py` | The Feishu app check and the console run from a terminal, for the install and deploy scripts and by hand |
| `service/boot.py` | Small standalone boot watchdog |
| `service/browser_host.py` | The 常驻浏览器: one long-lived process the Manager keeps running, run as bin/covey_browser.py serve --home <data … |
| `service/browser_live.py` | 直连实时通道 of the 常驻浏览器: a WebSocket server on 127.0.0.1 alone, inside the service's process, that a 网页签 reaches … |
| `service/browser_setup.py` | ./install 准备无头浏览器的全部细节（service/installer.py 调用）：用机器上已有的 Chrome/Chromium，没有就下载 Playwright 的 … |
| `service/device_check.py` | Check the devices of devices.json from the command line |
| `service/doctor.py` | Read-only layered diagnostics |
| `service/doctor_baseline.py` | What the doctor checks of how a machine's deployments are set up, beside each service's own health |
| `service/doctor_words.py` | The doctor's report said in plain Chinese for a person at a terminal, with the next step |
| `service/down_notice.py` | The Manager tells the owner when his bot is down |
| `service/install.py` | Install an explicit boot registration without changing platform init files |
| `service/install_probe.py` | ./install 对 Harness 做的一次真实探测：薄适配层，判断本身在 core/harness_probe.py（安装器、doctor、可用性检查共用一份）。 |
| `service/installer.py` | ./install 的安装器本体：一遍跑完，手机扫码，官方斜杠命令自动注册，最后发一句话就有回答（docs/install.md）。 |
| `service/lark_cli_upgrade.py` | The machine's lark-cli brought along when the Bridge is upgraded |
| `service/launchd.py` | macOS 的 launchd 托管：`~/Library/LaunchAgents/<label>.plist` 让 Manager 登录后自动跑、挂了自动拉起。 |
| `service/manager.py` | Persistent single-host service management for all bridge entrypoints |
| `service/memguard.py` | Memory watchdog: stop runaway search tools before they exhaust the machine |
| `service/pairing.py` | Issue a one-time owner pairing code for an explicitly configured bot app |
| `service/personal_extensions.py` | Personal extensions: git checkouts under the data home's `extensions/` that every deploy packs into the … |
| `service/plugin_dev.py` | Developer workflow for Covey v1 plugins |
| `service/plugin_migrate.py` | Detect and archive legacy manual plugin copies and duplicate user-level skills into a reversible backup |
| `service/plugins.py` | Extensions and v1 plugins from the command line |
| `service/web_cli.py` | Terminal CLI for self-hosted web workbench login approval and one-time `/pair` links (`covey web`) |
| `service/web_selfhost.py` | 自托管网页工作台的准备和托管参数: what configuring `COVEY_WEB_SELFHOST_DIR` asks of the Manager (`wanted`, `spec` |
| `service/web_upgrade.py` | The self-hosted web page brought along when scripts/upgrade.sh upgrades the Bridge |

### backends/acp

| 文件 | 管什么 |
| --- | --- |
| `backends/acp/bridge.py` | The ACP Harness: any coding agent that speaks Agent Client Protocol v1 (Cursor CLI, Gemini CLI, Qwen Code … |
| `backends/acp/client.py` | An ACP agent's process and its JSON-RPC over stdio (Connection) |
| `backends/acp/control.py` | The controls of a running ACP turn (AcpControl) |
| `backends/acp/errors.py` | What an ACP agent's failure means in Covey's failure codes |
| `backends/acp/events.py` | ACP `session/update` notifications as public Harness events (AcpEventAdapter) |
| `backends/acp/offer.py` | What an ACP agent offered in `initialize` (Offer), what Covey declares to it (`client_capabilities`), and … |

### backends/agy

| 文件 | 管什么 |
| --- | --- |
| `backends/agy/account_homes.py` | A HOME for one more Google account of Antigravity (`agy`) on this machine, and the terminal command `agy-as` |
| `backends/agy/accounts.py` | Several Google accounts for Antigravity on this machine |
| `backends/agy/bridge.py` | Antigravity (Google's `agy` CLI): Gemini and the other models of the owner's Google account, headless |
| `backends/agy/budget_hook.py` | agy's PreToolUse command for the butler's tool budget |
| `backends/agy/compaction.py` | Compacting an agy conversation between turns: `/compact` in an agy process of its own |
| `backends/agy/consult_hook.py` | agy's PreToolUse command for a 协作 ask's turn: only agy's built-in tools that read and search (`READ`) run |
| `backends/agy/control.py` | The controls of a running agy turn |
| `backends/agy/custom_agents.py` | Antigravity's custom agents, which agy bills at four times the quota of its default agent since 1.5.17 … |
| `backends/agy/errors.py` | What agy's failures mean in Covey's failure codes (`error_code`, `outcome`), and what a failed turn says of … |
| `backends/agy/events.py` | agy's stream-json rows as public Harness events (AntigravityEventAdapter), and what one agy process printed … |
| `backends/agy/handoff.py` | A handoff summary from an Antigravity (`agy`) conversation the topic is leaving or rolling over |
| `backends/agy/home.py` | agy's private home for one turn that takes the Bridge's tools (`options["mcp_config"]`, the butler's), or the … |
| `backends/agy/input_watch.py` | A command of agy's that waits for keyboard input nobody will type (InputWatch) |
| `backends/agy/judge.py` | One question to Antigravity and nothing else: the background model's questions when they go to Antigravity |
| `backends/agy/models.py` | The launch catalog of `agy models` and enabled extensions' `agy_models` hooks |
| `backends/agy/remote_guard_hook.py` | agy PreToolUse guard hook for remote-execution workspaces (fail-closed, stdlib only) |
| `backends/agy/remote_mcp_bridge.py` | Compatibility re-export of `covey.core.remote_mcp_bridge` for Antigravity remote execution |
| `backends/agy/runtime.py` | One job's turn of agy processes over stream-json (`run_stream`) |
| `backends/agy/sessions.py` | Where Antigravity (agy) keeps its conversations on this machine, as the Bridge's session store … |
| `backends/agy/trajectory.py` | What an Antigravity (agy) conversation did, read from its local database for a 协作 ask |
| `backends/agy/transcript.py` | What the model says while agy holds its stream-json rows back behind a background command, read from the … |
| `backends/agy/words.py` | The words and argv a turn's next agy process goes on with |

### backends/claude

| 文件 | 管什么 |
| --- | --- |
| `backends/claude/argv.py` | How a turn's Claude CLI is started |
| `backends/claude/bridge.py` | The Claude Code Harness: its spec and backend |
| `backends/claude/command_stop.py` | Stopping the shell command a Claude Code turn waits on, so a supplement it was sent is read now |
| `backends/claude/compaction.py` | Compacting a resumed Claude Code session before a turn |
| `backends/claude/completion.py` | Claude result boundaries |
| `backends/claude/control.py` | The control side of a running Claude CLI (ClaudeControl) |
| `backends/claude/events.py` | Claude Code stream-json rows as public Harness events |
| `backends/claude/handoff.py` | A handoff summary from a Claude Code session the topic is leaving |
| `backends/claude/hooks.py` | The SDK hook callbacks a turn's Claude Code is started with (`TurnHooks`) |
| `backends/claude/models.py` | Public model metadata from the Claude initialization response, never account data |
| `backends/claude/policy.py` | Explicit upstream safety signals only |
| `backends/claude/process.py` | The Claude CLI's process and its JSONL transport |
| `backends/claude/remote_guard_hook.py` | Claude Code PreToolUse guard hook for remote-execution workspaces (fail-closed, stdlib only) |
| `backends/claude/rewind.py` | ↩️ 回退 on Claude Code: drop the last turn of a session and put back the files it changed |
| `backends/claude/runtime.py` | One turn of the Claude CLI over its JSONL transport, following the official Agent SDK protocol (run_stream) |
| `backends/claude/sessions.py` | Claude Code session store for the Lark bridge |
| `backends/claude/subagent_report.py` | What each subagent of a Claude turn delivered, from `<session>/subagents/agent-*.jsonl` and its `.meta.json` |
| `backends/claude/subagents.py` | Claude Code's subagents on lighter models than the turn's (main-thread.json `subagents`, under 更多 on the web … |
| `backends/claude/tool_guard.py` | Claude Code's PreToolUse hooks that Covey writes into a turn's --settings (`hooks`), run as … |
| `backends/claude/transcript.py` | One row of a Claude Code session transcript (a JSONL file), read the way every reader of it does |
| `backends/claude/turn_relay.py` | A plugin's turn relay around a Claude Code turn on this machine |
| `backends/claude/upstream.py` | Where a Claude Code turn's requests go, and the parts a loopback relay in front of it is made of |
| `backends/claude/usage.py` | Current-invocation root and subagent usage and arrival-time latency, without model text |

### backends/codex

| 文件 | 管什么 |
| --- | --- |
| `backends/codex/appserver.py` | One Codex turn per task over its App Server (run_appserver) |
| `backends/codex/bridge.py` | The Codex Harness: its spec and backend |
| `backends/codex/consult.py` | A 协作 ask's Codex turn |
| `backends/codex/device_home.py` | The CODEX_HOME of a Codex turn that has a device among its environments |
| `backends/codex/events.py` | Codex App Server items as public Harness events |
| `backends/codex/gateway.py` | A model gateway's OpenAI Responses models inside the regular Codex Harness |
| `backends/codex/handoff.py` | A handoff summary from a Codex thread the topic is leaving, as backends/claude/handoff.py writes Claude Code's |
| `backends/codex/judge.py` | One question to Codex and nothing else: the background model's questions when they go to Codex |
| `backends/codex/quota.py` | Codex 的额度: the 5-hour and weekly limits of the ChatGPT account this machine's Codex signed in with, read off … |
| `backends/codex/remote_exec.py` | Codex remote-execution support |
| `backends/codex/remote_turn_files.py` | Narrow fail-closed stdio MCP server for Codex remote turns |
| `backends/codex/rpc.py` | The Codex App Server process and its JSON-RPC over stdio (AppServer) |
| `backends/codex/sessions.py` | Codex rollout session store for the Lark bridge |
| `backends/codex/turn.py` | One Codex turn read to its end (read_turn) |
| `backends/codex/usage.py` | A Codex turn's token counts from the App Server's cumulative counters |
| `backends/codex/workspace_reader.py` | Small read-only MCP server scoped to one task workspace (and the topic's received attachments) |

### backends/dsh

| 文件 | 管什么 |
| --- | --- |
| `backends/dsh/bridge.py` | DeepSeek Harness (dsh): a model gateway's Anthropic Messages models over dsh's headless profile |

### backends/gateway

| 文件 | 管什么 |
| --- | --- |
| `backends/gateway/bridges.py` | Streaming protocol bridges between Gemini v1beta / Anthropic Messages and OpenAI Responses, plus a … |
| `backends/gateway/catalog.py` | A gateway's models on the launch card, and unified per-turn local relays / protocol bridges for all four … |
| `backends/gateway/connection.py` | 模型网关的连接：个人密钥、模型目录、请求头与可选适配器挂接（网关由 core/gateways.py 的配置描述，可以有多个）。 |
| `backends/gateway/relay.py` | A local relay and reusable upstream retry transport in front of a model gateway, so its 429s are ridden out … |

### extensions/covey_maso

| 文件 | 管什么 |
| --- | --- |
| `extensions/covey_maso/bridge.py` | MASO Cowork Desktop sessions used by Covey topics (with native supplements and strict read-only support) |
| `extensions/covey_maso/manifest.py` |  |

### bin

入口壳，只解析参数后调 `covey` 里的函数：`agy_as.py`、`covey_app_console.py`、`covey_app_setup.py`、`covey_bg.py`、`covey_bridge.py`、`covey_browser.py`、`covey_browser_mcp.py`、`covey_butler_mcp.py`、`covey_codex_quota.py`、`covey_device.py`、`covey_devices.py`、`covey_doctor.py`、`covey_feishu_web.py`、`covey_figure.py`、`covey_git_guard.py`、`covey_history.py`、`covey_import.py`、`covey_inbound.py`、`covey_install.py`、`covey_install_browser.py`、`covey_ledger.py`、`covey_maintenance.py`、`covey_memguard.py`、`covey_memory.py`、`covey_pairing.py`、`covey_paths.py`、`covey_plugins.py`、`covey_repo.py`、`covey_runner.py`、`covey_service.py`、`covey_service_install.py`、`covey_tool_guard.py`、`covey_ui.py`、`covey_web.py`、`covey_workspace_reader.py`、`covey_workspaces.py`。
<!-- code-map:end -->
