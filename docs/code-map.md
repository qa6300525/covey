# 模块表

由 `python3 -B scripts/code_map.py --write` 从各模块 docstring 的首句生成，不要手改：改 docstring 再重新生成。`test_structure` 的 `CodeMapTest` 核对表格和生成结果一致。

<!-- code-map:begin (scripts/code_map.py --write) -->
### app

| 文件 | 管什么 |
| --- | --- |
| `app/about_panel.py` | The 设置 card's 能做什么 tab |
| `app/access.py` | Who the Bridge serves: the one place that decides it |
| `app/answer_cards.py` | The cards a finished turn's answer went out on: what they say under the answer and keeping their 产物 up to date |
| `app/answer_delivery.py` | TurnDelivery's answer card sent on its own |
| `app/answers.py` | Answers to questions, without saving or sending anything |
| `app/app.py` | BridgeApp: one Harness's components and its entry points |
| `app/app_setup.py` | The Feishu app's configuration kept up with the Bridge: 使用者只扫码，其余由 Bridge 用浏览器完成 |
| `app/artifact_policy.py` | What of a task's artifacts may be published |
| `app/artifacts.py` | Publish only explicitly recorded, bounded artifacts of a task |
| `app/auto_fallback.py` | Configurable automatic model fallback after repeated resource-unavailability failures |
| `app/auto_retry.py` | Automatic 检查并继续 after a turn that ended without a reply as one of KINDS |
| `app/availability.py` | Separate local backend readiness from recently observed model access |
| `app/binding.py` | A topic's binding (Harness, model, budget, work mode, place and 敏感词脱敏) and what may change it |
| `app/bot_menu.py` | The bot's custom menu (机器人自定义菜单): the owner's commands, since typed ones misfired |
| `app/butler.py` | The butler's session, only in the private chat mode 管家 |
| `app/butler_asks.py` | 话题转交管家: what the owner asks of a topic that only the butler can do (open a project, put this topic into one … |
| `app/butler_env.py` | What a butler tool handler gets besides its request |
| `app/butler_handoff.py` | What a topic gets when the butler hands it work |
| `app/butler_harness.py` | Which Harness the butler runs on, and with it a project's lead: the one the settings name when they name one |
| `app/butler_knowledge.py` | The butler's knowledge-entry tools and history_search, the one that asks the history command … |
| `app/butler_model_choice.py` | What Harness, model and thinking budget a topic the butler opens runs with |
| `app/butler_panel.py` | The 管家 settings card: the owner changes the butler's settings in the private chat |
| `app/butler_peer.py` | Read-only peer-node query tools for the primary node's butler and project leads |
| `app/butler_projects.py` | 管家的专项工具: `projects_list`, `project_send` and `projects_tidy`, handlers as app/butler_env.py describes them |
| `app/butler_reactions.py` | Reactions on the message a turn answers when its card is not under it |
| `app/butler_relay.py` | A topic turn's outcome back at the private chat's top level, only with the butler on |
| `app/butler_reply.py` | How a butler turn ends on its task card, for the turns whose Traits say `answers_in_place` (the butler's) |
| `app/butler_search.py` | topics_search, the butler's tool that finds which topic, and which turn of it, a clue came from |
| `app/butler_tools.py` | The butler's tools as the Bridge runs them, unless COVEY_BUTLER=0 |
| `app/butler_topics.py` | The butler's tools that change topics |
| `app/butler_tracks.py` | 多路并行 at run time (docs/butler.md 同时做几件事 |
| `app/card_actions.py` | Task-card button kinds the unified bot accepts, in one table |
| `app/card_lanes.py` | Card clicks run in order within a topic and in parallel across topics |
| `app/card_publish.py` | Sending a card as a message of its own and keeping it in a record |
| `app/card_queue.py` | A bounded queue of card clicks and the worker threads that run them |
| `app/card_routing.py` | Routing what Feishu sends the Bridge |
| `app/cards.py` | Cards: the one place that writes a Harness's task and process cards |
| `app/checkpoint_questions.py` | A question that comes with a checkpoint result |
| `app/collab_cards.py` | 协作卡 at the Bridge (docs/architecture.md 多参与者协作 · 两端, COVEY_COLLAB=1 |
| `app/collab_channel.py` | 咨询通道: where a collaboration's ask runs |
| `app/collab_checks.py` | 协作的预检: whether a collaboration may start, who its participants are, and each helper as it is now |
| `app/collab_flow.py` | 协作的执行闭环 (docs/architecture.md 多参与者协作, COVEY_COLLAB=1 |
| `app/compact_runner.py` | The butler's idle compaction runner: `bin/covey_runner.py --compact-only` |
| `app/compaction.py` | The butler's compaction requests: its next turn compacts its native session first |
| `app/council_cards.py` | 讨论聊天室串内实况卡控制器（cards/council_card.py）：单张原位更新话题串内讨论卡，承接飞书串内插话、决断与停止点击，不向私聊顶层刷屏。 |
| `app/council_shared.py` | 统一子执行会话（SubSession）的共用派发、上下文构建、健康观测、停止清理与话题事实提取。 |
| `app/detached.py` | Run each task in its own process so a bridge restart or deploy does not stop it |
| `app/device_files.py` | Files between the hub and a device's topic, always through the device program |
| `app/devices.py` | Devices at the app's edge |
| `app/diag_summary.py` | 复制诊断 next to 看原因 under a turn that did not succeed |
| `app/digest.py` | 早晚汇总: at the times of day COVEY_DIGEST_TIMES lists, one card at the top level of the owner's private chat … |
| `app/directory_picker.py` | Bounded directory browsing: one listing or name search at a time, never on the event threads |
| `app/dispatch_cards.py` | 派发卡, when COVEY_DISPATCH_CARD=1 |
| `app/doctor_panel.py` | The 设置 card's 诊断 tab: what service/doctor.py finds of this deployment, in a few lines |
| `app/forks.py` | Forks: a new topic that continues from another topic, opened by the butler's topic_fork |
| `app/form_cards.py` | Form cards: a card with a record of its own that every click on it reads |
| `app/group_boards.py` | 手上的事, the pinned board and 早晚汇总 in each personal group |
| `app/group_manager.py` | The 群聊 card: the owner turns groups on and off in the private chat |
| `app/group_menu.py` | The menu card of a personal group |
| `app/harness_switch.py` | Change a topic's Harness, provider, model, workspace, run mode or 敏感词脱敏 mid-conversation (🔁 换配置) |
| `app/harnesses.py` | The Harnesses of one Bridge, one object each |
| `app/health.py` | Read-only, bounded local health snapshots |
| `app/held_notes.py` | A message sent while several questions wait for answers is kept, not refused |
| `app/idle_compaction.py` | The butler's compaction while it is idle: the owner no longer waits for it |
| `app/interaction.py` | Backend event dispatch and task-card callbacks |
| `app/invited_subagents.py` | 话题内 @模型 可写受邀子 Agent 批次执行、停止、分批交接与待发队列门禁。 |
| `app/job_dispatch.py` | Running a dequeued job (process_reply_job |
| `app/judge_gateway.py` | The small model's one-shot questions through a model gateway the owner names |
| `app/knowledge_collect.py` | A topic's turn writes what the owner asked it to remember |
| `app/knowledge_turn.py` | What a turn reads of the knowledge entries and the history command (COVEY_HISTORY_CMD), for app/runs.py |
| `app/lane_routing.py` | Main/side lane resolution, owner-initiated turn detection, quiet-window DM gating, and turn context notes |
| `app/launch.py` | The launch card of unified topics: its form, defaults and rebuilds, and closing or retiring a launch form |
| `app/launch_models.py` | Local launch choices |
| `app/launch_receipt.py` | Replace a submitted launch form with its immutable topic configuration |
| `app/launch_submit.py` | A launch form's submission |
| `app/lead_harness.py` | What Harness, model and budget a project's lead runs with, COVEY_PROJECTS=1 |
| `app/leftovers.py` | After a turn's backend has closed, the processes its commands left running |
| `app/limit_notice.py` | One notice in the owner's private chat when several topics stopped on the same cause with an automatic retry … |
| `app/memguard_alerts.py` | The memory watchdog's alerts, sent by the Bridge |
| `app/memory_candidates.py` | 每天一次的候选整理: what the owner corrected more than once in the day's ended topics, at most SHOWN a day, put in the … |
| `app/memory_collect.py` | What the owner said in a topic's turn that holds from now on becomes memory, and a click takes it back |
| `app/memory_panel.py` | The 设置 card's 记忆 tab, shown when COVEY_MEMORY=1 |
| `app/memory_turn.py` | What a turn reads of the owner's memory, for app/runs.py |
| `app/menu_panel.py` | A card the bot menu sends to the owner's private chat: no topic, no job, one card a menu click |
| `app/model_council.py` | 话题内多模型讨论执行引擎（app/model_council.py）：在已有话题中并行邀请 1–3 个只读模型进行 1 轮独立评审、2 轮交叉互评或主持讨论室，并将讨论汇总回当前话题主模型继续定稿。 |
| `app/model_picker.py` | The launch card's choices |
| `app/model_probe.py` | Lightweight per-model availability probing (gateway HTTP ping or minimal CLI turn) into core/model_health.py |
| `app/model_usage.py` | What each chat chose on the model selects: the order they list models in, and each model's usual budget |
| `app/native_questions.py` | A backend's question as it arrives |
| `app/node_alerts.py` | The nodes' alerts, sent by the Bridge |
| `app/node_gateway.py` | The hub's side of the nodes' connections: a TLS server in the Bridge, when COVEY_NODE_LISTEN says where |
| `app/node_panel.py` | The 设置 card's 设备 tab, shown when COVEY_NODE_LISTEN is set: the nodes and their state now, 添加 and 移除 |
| `app/nodes.py` | 节点 at the Bridge: the gateway the nodes dial, the hub's own node, the alerts |
| `app/one_min_pages.py` | Generate and asynchronously publish 1-minute decision background and delivery review HTML pages |
| `app/outbox.py` | Resume delivery of authorized saved replies only |
| `app/overview.py` | 手上的事: one card in the owner's private chat with the bot, pinned (Pin 消息), that lists what waits for the owner … |
| `app/owner_send.py` | 代发: a message a topic drafted, sent as the owner by the 代答 sender once the owner confirmed it on its card |
| `app/patrol.py` | The feature object of "what the butler would have told the owner", COVEY_PATROL=shadow |
| `app/patrol_judge.py` | The second layer: the small model reads the candidates app/patrol_rules.py found and says, for each, drop it … |
| `app/patrol_rules.py` | The rules of the first layer |
| `app/pins.py` | The pinned board: the owner's private chat's topics pinned (Pin 消息) in the order the Bridge keeps, under … |
| `app/policy_guard.py` | Independent policy stop consumer: covers adopted runners from older releases |
| `app/policy_retry.py` | Settle pending safety retries recorded by an older Bridge or an adopted runner |
| `app/preselection.py` | What the launch card and the 换配置 card preselect when they are drawn: pure functions of what the callers read |
| `app/project_cards.py` | 专项卡, when COVEY_PROJECTS=1 |
| `app/project_clicks.py` | What the buttons of a 专项卡 run |
| `app/project_context.py` | What a project's memory and library do in the Bridge, when COVEY_PROJECTS=1 and COVEY_PROJECT_MEMORY=1 |
| `app/project_end.py` | How a project ends, in one place |
| `app/project_facts.py` | What a project's card says, read from the records |
| `app/project_lead.py` | The lead's runs: what a project's lead topic (the 负责人) reads and how its session lives |
| `app/project_loop.py` | Continuing runs and guards of a project |
| `app/project_members.py` | 话题加入、移出和跨专项移动: an ordinary topic becomes a member of a project that is there (`join_topic`), a member moves … |
| `app/project_review.py` | 话题侧两步法独立复核（COVEY_PROJECT_REVIEW=1，默认关）：成员交付带提交时，以话题侧 reviews/<id>.json 为唯一真源， 先在临时隔离 worktree … |
| `app/project_sorter.py` | 整理专项's judging: what the small model reads and what it may say |
| `app/project_tidy.py` | 整理专项: projects grow out of the topics by a mechanism, not by the one look the butler takes when it opens a … |
| `app/project_tools.py` | The tools of a project's lead, handlers as app/butler_env.py describes them |
| `app/projects.py` | 专项的升级、直接开专项和降级 |
| `app/prompt_delta.py` | Per-turn fingerprints for resumed prompts |
| `app/prompts.py` | Shared prompt builders: the bridge rules and each turn's message |
| `app/proxy.py` | Proxy replies (代答), the Bridge's side |
| `app/proxy_commands.py` | Proxy replies (代答): what the 代答设置 card asks for, its settings, and finding the contacts to whitelist |
| `app/proxy_intake.py` | Proxy replies (代答): taking messages in, as the owner (the IM events are the bot's and never show the owner's … |
| `app/proxy_panel.py` | The 代答设置 card: the owner's private-chat panel for 代答 |
| `app/proxy_resend.py` | The 重新发送 card: a 代答 reply that never went out, offered to the owner to send again |
| `app/proxy_send.py` | Proxy replies (代答): Feishu as the owner sees it |
| `app/proxy_topics.py` | Proxy replies (代答): each contact's topic in the proxy group |
| `app/question_display.py` | Where a question is shown |
| `app/questions.py` | Durable questions: the Questions component, answers and delivery recovery |
| `app/quiet_delivery.py` | The quiet butler turn's side of delivering a result |
| `app/record_cards.py` | Writes to a job's card from its record once its own writer has ended (finished, or the job is in another … |
| `app/recovery_cards.py` | The card of a task that did not end as it should (interrupted, failed, or its result not delivered) and the … |
| `app/redaction_panel.py` | The 设置 card's 脱敏 tab |
| `app/redelivery.py` | Sending a recorded task's saved result or question again, without running the model (检查并继续 on a task whose … |
| `app/relay_send.py` | Sending what goes back to the butler's top level |
| `app/relay_stops.py` | 停住了 at the private chat's top level (app/butler_relay.py relays a topic turn the butler started or handed on … |
| `app/relay_targets.py` | Where a topic turn's outcome goes back to at the butler's top level |
| `app/repo_peers.py` | A topic hears that another topic works in the same git repository |
| `app/review.py` | 独立复核: a read-only topic that reviews one finished turn's changes, opened only when the owner clicks the … |
| `app/revisit_hint.py` | A line under an ordinary topic's answer that says nothing will come back to what the reply put off (display … |
| `app/revisits.py` | 到点回来看 at the Bridge: a topic that waits on something outside (a training, CI, a deploy) ends its turn with … |
| `app/rewind.py` | ↩️ 回退: drop a topic's latest turn, on a Harness that can (Claude Code) |
| `app/runner.py` | The task runner process: one job of the Bridge, to completion |
| `app/runner_ipc.py` | Messages between the Bridge and a job's task runner through its run directory |
| `app/runner_spawn.py` | Starting a job's task runner, the Bridge side of app/detached.py |
| `app/runs.py` | Runs: one job's turn on its Harness's backend |
| `app/runtime.py` | Process-wide Bridge state, one object passed by reference to every part that needs it |
| `app/saved_send.py` | A turn's saved reply, paused question or canonical text sent the same way on its first send and on each … |
| `app/scheduled_topics.py` | 按星期定时自动开启新会话 at the Bridge (COVEY_SCHEDULED_TOPICS, default off) |
| `app/session_recovery.py` | Session recovery, trajectory-rewind digest, and high-water context rollover for topics |
| `app/sessions.py` | Sessions: one Harness's native-session pointer of a topic |
| `app/settings_hub.py` | The 设置 card: the bot menu's 设置 (event key MENU_KEY) puts the butler's settings on one page, 配置, the workspace … |
| `app/source_watch.py` | The owner recalled or edited a message the Bridge acts on |
| `app/stale.py` | Close the records daily maintenance found waiting too long (core.stale.stale_records) |
| `app/status_cards.py` | Topic status cards: what the pinned board pins for a topic with a thread in the owner's private chat, in … |
| `app/steer_forms.py` | The 补充 forms of a task: a 补充 click, the form (steer_form_card), a submitted form (submit_steer_form |
| `app/steer_interrupt.py` | A supplement the model has not read yet: how long it has waited, and stopping the command that holds it back |
| `app/steer_receipts_flow.py` | What became of a supplement, on its receipt card |
| `app/steering.py` | Supplements (补充) to a task of this topic: which task takes one, and how it gets there |
| `app/steward.py` | 幕僚长：跟进用户点名的专项（1 个及以上），沿用专项负责人的收件箱与唤醒。 |
| `app/strangers.py` | The one line a person who is not the owner gets for writing to the bot in private |
| `app/stuck_check.py` | 看看: a read-only look at a turn that may be stuck, from the button under its task card's status line, answered … |
| `app/subagent_recovery.py` | What a failed or interrupted Claude turn's subagents delivered, for the next turn |
| `app/submission.py` | Submitting a topic's message as a job |
| `app/switch_handoff.py` | A topic's first run after 🔁 换配置 rebinds it |
| `app/task_card.py` | The streaming task card on CardKit |
| `app/task_controls.py` | Task-card stop and retry controls, and showing a task's recovery card |
| `app/task_details.py` | 任务详情 and the process panel (执行过程) on a job's live task card, and the dashboard card's tiles or the 输入/输出 … |
| `app/tidy_apply.py` | Doing what 整理专项 decided |
| `app/tidy_clicks.py` | The clicks on 整理专项's cards: the proposal card, a row of the 整理专项 card, the reason form, 移出 and 设置's 整理专项 |
| `app/tidy_facts.py` | What 整理专项 reads of the records and says about them, as plain functions of the state directory |
| `app/tidy_proposals.py` | The proposal card of 整理专项 and keeping it true |
| `app/tidy_realtime.py` | The real-time half of 整理专项 |
| `app/tidy_run.py` | A whole 整理 (scheduled or asked for) and the 整理专项 card it draws |
| `app/tidy_state.py` | What the parts of 整理专项 share and change while it runs |
| `app/tidy_web.py` | 整理专项 on the web page |
| `app/tidy_words.py` | The words and rows 整理专项 draws a topic with |
| `app/tool_limits.py` | What a turn may do beyond the Bridge's words, held where its Harness can |
| `app/topic_links.py` | Links that open a topic from a card |
| `app/topic_seen.py` | Which topics the owner has seen, from Feishu's read receipts |
| `app/topics.py` | Topics: which Harness app a topic's messages, clicks and jobs go to |
| `app/track_digest.py` | Memory merge for 多路并行 |
| `app/track_judge.py` | The small model that decides a new butler message the rules could not |
| `app/track_standby.py` | A Claude Code kept ready for the track judge |
| `app/triage.py` | 专项的问题分流 (docs/projects.md 专项的问题分流, COVEY_PROJECTS=1 and COVEY_PROJECT_TRIAGE=1 |
| `app/triage_view.py` | The questions held for a project's lead, as the lead reads them (app/triage.py is the rest of the question … |
| `app/turn_delivery.py` | Delivering one finished turn |
| `app/turn_export.py` | 下载请求与结果: a button at the bottom of an ended task card that packs the turn's model requests and the model's … |
| `app/turn_images.py` | Images a running task shows its owner at once: a login QR code, a screenshot he has to act on |
| `app/turn_settle.py` | How a finished turn ended, settled before anything is delivered (rule 5's core) |
| `app/unified.py` | The Bridge: one Feishu ingress, immutable topic routes, one app per Harness |
| `app/web_archive.py` | 网页工作台闲置话题的定期扫描、要点补齐与归档执行 |
| `app/web_collect.py` | 网页工作台同步的收集: `Collector` reads the records of the owner's chat and makes the items (topics, turns, questions … |
| `app/web_files.py` | 网页上传的附件 (docs/web.md, COVEY_WEB=1 |
| `app/web_images.py` | The images of a turn on the web page |
| `app/web_launch.py` | 网页开新话题 (docs/web.md, COVEY_WEB=1 |
| `app/web_live.py` | 网页工作台实时流快通道 (v63, COVEY_WEB=1): independent `web-live` thread decoupled from `web-push`'s 1 MiB backlog (S6) |
| `app/web_live_events.py` | 在跑轮次的实时思考与输出流提取: reads Agy transcript and Codex rollout events for live Web Workbench turns |
| `app/web_local_ops.py` | 网页本机/跨机文件预览、HTML安全渲染打包、远端打开与历史消息编辑重发 |
| `app/web_login.py` | 网页登录确认: the page's `login` operation becomes a card in the owner's private chat, and the owner's click on it … |
| `app/web_ops.py` | 网页上发来的操作怎么执行: `Ops.run` does one operation of the page's outbox as the owner's own and says (state, message) … |
| `app/web_pairing.py` | 网页工作台同步里不碰 Collector 缓存的那部分 |
| `app/web_panels.py` | 网页设置页的设备和代答两页 (docs/web.md, COVEY_WEB=1 |
| `app/web_push_client.py` | 网页工作台同步的客户端: the page's /openapi over HTTP (`Client`, `WebError`) and the thread a push step runs in, left … |
| `app/web_quota.py` | Publish the configured Resource Quota collector's display data |
| `app/web_room.py` | What the web page's room needs beside the butler's and the leads' turns |
| `app/web_said.py` | Who said a topic's owner line and the words the web page shows for it |
| `app/web_semantic_search.py` | 网页语义搜索: build a compact topic catalog (title, gist, artifacts) and rerank via the small judge model |
| `app/web_session.py` | 会话体检 on the web page |
| `app/web_settings.py` | 网页工作台的设置页 (docs/web.md, COVEY_WEB=1 |
| `app/web_switch.py` | 网页换配置 (docs/web.md, COVEY_WEB=1 |
| `app/web_sync.py` | 网页工作台同步: pushes the state of the owner's projects, topics, turns and questions to the web page (网页应用) and … |
| `app/web_terminal.py` | 内嵌直连 Web Terminal 网关与 PTY 生命周期 (COVEY_TERMINAL_LISTEN, default off) |
| `app/web_turns.py` | What a turn tells the web page beside its words (docs/web.md, COVEY_WEB=1 |
| `app/weekly_usage.py` | 本周用量: the bot menu's item answered with a card of the last WINDOW_DAYS days' tasks |
| `app/welcome.py` | The welcome card: sent once per new deployment to the owner's private chat, its examples taken as his messages |
| `app/worker.py` | Ordinary topic-job execution and local records |
| `app/workspace_gists.py` | What a new topic reads of the workspace's recent topics (COVEY_WORKSPACE_GISTS=N, off unset) |
| `app/workspace_manager.py` | Manage the saved workspace list |

### cards

| 文件 | 管什么 |
| --- | --- |
| `cards/about_panel.py` | The 设置 card's 能做什么 tab: what this deployment can do and what it lacks, read only |
| `cards/answer_card.py` | What follows a finished turn's answer on its answer card in the topic and on its relay at the private chat's … |
| `cards/app_setup.py` | The 飞书应用待补 card: what the app lacks, then the run's steps, then what it added |
| `cards/artifact_panels.py` | The 产物 panels of a task card: Drive links and uploading state, and the older per-file send buttons |
| `cards/board.py` | The bot menu's 看板: what is going on in the owner's private chat now, in the 夜航 look |
| `cards/butler_panel.py` | The 管家 settings card, in the bot menu panels' style |
| `cards/card_cost.py` | What a card costs CardKit, which refuses one over its size (code 200860) |
| `cards/cardkit_actions.py` | What a CardKit write says, as plain JSON |
| `cards/collab_card.py` | The 协作卡: one card in the integrator's thread that says how a collaboration stands, drawn whole from … |
| `cards/council_card.py` | 讨论聊天室实况卡（app/council_cards.py）：在话题串内以单张原位更新卡片投影主持人五步讨论聊天室进度、议题焦点与各方发言气泡。 |
| `cards/digest.py` | The digest card: sent at the times the deployer set, at the top level of the owner's private chat |
| `cards/directory.py` | The directory browser card |
| `cards/dispatch_card.py` | The 派发卡 (app/dispatch_cards.py |
| `cards/doctor_card.py` | The 设置 card's 诊断 tab: what service/doctor.py found of this deployment, a line a part, in words |
| `cards/elements.py` | Schema 2.0 card skeletons and the buttons several cards share |
| `cards/facts.py` | A turn's figures from its process snapshot, worked out in one place for the task card's tiles and the answer … |
| `cards/group_manager.py` | The 群聊 card, the bot menu's 群聊 panel |
| `cards/held_note.py` | A held note's card: a message sent while the topic's questions wait, saved to go with the answer |
| `cards/launch_config.py` | The launch card: its form and the model-scoped reasoning choices on it, and the settings list it shares with … |
| `cards/launch_receipt.py` | The card a submitted launch form becomes: its immutable topic configuration |
| `cards/memory_panel.py` | The 设置 card's 记忆 tab: the owner's memory by scope, and what the next turn carries |
| `cards/node_cards.py` | The cards of nodes: an alert (⚠️ testbox 内存紧张, what was seen, since when, who used the most memory |
| `cards/node_panel.py` | The 设置 card's 设备 tab: every node with its state now, adding a device, removing one |
| `cards/overview.py` | The 手上的事 card, pinned in the owner's private chat with the bot and redrawn whole as its tasks change, in the … |
| `cards/owner_send.py` | The 代发草稿 card: a message a topic drafted for the owner to send as themselves |
| `cards/pages.py` | A card's text too large for one card message, over as many cards as it takes, each in the look of the card it … |
| `cards/project_card.py` | The 专项卡 (app/project_cards.py |
| `cards/project_proposal.py` | 整理专项's cards: the proposal card (建个专项？), its rename form, the 整理专项 card of a scheduled or asked-for 整理, and … |
| `cards/proxy_panel.py` | The 代答 card, the bot menu's 代答 panel: on or off and the group in its title bar |
| `cards/proxy_resend.py` | The 重新发送 card: in a contact's 代答 topic, a reply that never went out (Enter never pressed, every try), with … |
| `cards/question_cards.py` | The question form, its standalone card, the feedback card and the answer notices |
| `cards/recovery.py` | The buttons that rerun a stopped task, and the card of one whose task card cannot take them any more … |
| `cards/redaction_panel.py` | The 设置 card's 脱敏 tab, one layer |
| `cards/relay_card.py` | The card a topic turn's outcome takes back to the butler's top level |
| `cards/review.py` | Shared history and chat-card rendering helpers |
| `cards/rewind.py` | The ↩️ 回退 button and card |
| `cards/settings_hub.py` | The 设置 card's tab row |
| `cards/source_note.py` | The line a topic's thread gets when the owner recalled the message it was opened or handed work from |
| `cards/status_card.py` | The topic's status card |
| `cards/steer_form.py` | The 补充 form, what stands in for it once it can send nothing, and the task card's 最新补充 line |
| `cards/steer_receipts.py` | The receipt card of a supplement sent into a running task |
| `cards/streaming.py` | The streaming task card: the whole card built from a job (build_stream_card), its title row, buttons and body |
| `cards/switch_form.py` | The 🔁 换配置 card |
| `cards/task_figures.py` | The task card's figures: the tiles (开始 or 用时, token, 速度, 上下文 |
| `cards/task_status.py` | The task card's status line |
| `cards/topic_actions.py` | Buttons that act on a whole topic: 换配置 and 回退 |
| `cards/topic_card.py` | The topic card (话题卡): the root message of a topic the butler opens |
| `cards/trace.py` | Text helpers the process panel is drawn with |
| `cards/trace_updates.py` | Keep the process panel mounted while its content changes |
| `cards/trace_view.py` | Feishu rendering from an isolated execution snapshot |
| `cards/triage_card.py` | The 不对 form of the 专项卡's 分流记录: a card of its own with one input, because the 专项卡 is redrawn and holds no field |
| `cards/turn_export.py` | The 下载请求与结果 element at the bottom of an ended task card |
| `cards/ui.py` | The shared parts of the 夜航 look as schema 2.0 card elements |
| `cards/web_login.py` | The 网页登录确认 card: a browser asks to sign in to the 网页工作台 and the owner says 允许 or 不是我 in the private chat |
| `cards/weekly_usage.py` | The 本周用量 card, the bot menu's 用量 panel, in the 夜航 look: the window in its title bar |
| `cards/welcome.py` | The welcome card in the 夜航 look: what this machine has, how a message is answered, three examples |
| `cards/workspace_manager.py` | The 工作区 card, the bot menu's 工作区 panel and the launch card's ⚙️ 添加或管理工作区… |

### core

| 文件 | 管什么 |
| --- | --- |
| `core/agy_home.py` | A HOME of its own for one Antigravity (`agy`) run that must leave nothing behind |
| `core/app_manifest.py` | What the Feishu app behind a Bridge must have, and what its online version lacks |
| `core/ark.py` | Optional standalone `ark/` model provider configuration (disabled by default) |
| `core/ask_kinds.py` | 幕僚长审阅的五类风险与主人点名；题面、选项和背景只能提高风险等级。 |
| `core/attachments.py` | Image attachments a Harness hands its model itself (Claude Code's stream-json input, pi's prompt) |
| `core/avatars.py` | The avatars of the private chat's cards: which picture a speaker has, and the image keys Feishu gave them |
| `core/background.py` | The work a task runner finishes before it exits |
| `core/background_usage.py` | Private counts for project sorting and council calls that have no ordinary job record |
| `core/backup.py` | The daily backup of a state directory |
| `core/board_read.py` | What the owner's private chat's topics are doing, as the records say it |
| `core/browser_env.py` | Where the headless browser lives and how it starts |
| `core/butler.py` | The butler (管家), in the private chat mode 管家 |
| `core/butler_mcp.py` | The MCP server in the butler's session, run as bin/covey_butler_mcp.py by the Claude Code of a butler job |
| `core/butler_opened.py` | The butler's requests that opened, forked or handed on to a topic |
| `core/butler_requests.py` | The butler's tool channel |
| `core/butler_settings.py` | The butler's settings: <state>/main-thread.json |
| `core/butler_tool_specs.py` | The Bridge tools the butler's session gets |
| `core/butler_tracks.py` | 多路并行 (docs/butler.md 同时做几件事 |
| `core/card_sequence.py` | One rule for the sequence of every CardKit write to an existing card |
| `core/checkpoint.py` | Durable task checkpoints written by the agent and read by the bridge, and the artifacts a task lists in one |
| `core/claude_retention.py` | How long Claude Code keeps its session transcripts, read from its settings (never changed here) |
| `core/collab.py` | 多参与者协作的契约: who owns the delivery of what the owner said (`route`), the states of a collaboration and of each … |
| `core/collab_records.py` | 协作记录: one file a collaboration, <state>/collab/<id>.json, written by the Bridge alone, under its lock and … |
| `core/completion.py` | One post-root deadline, independent of model-request retry policy |
| `core/criteria.py` | A topic's completion criteria (完成标准) |
| `core/cross_paths.py` | Bidirectional cross-host path mapping, remote executor lookup, and shared file-access security checks |
| `core/defaults.py` | Product defaults, separate from provider-native default metadata |
| `core/deliveries.py` | Supplements sent into a running task: one delivery record each |
| `core/device_link.py` | DeviceProcess: a Harness process that runs on a device, dressed as the `subprocess.Popen` the backends use |
| `core/device_probe.py` | A device's self-check |
| `core/device_reap.py` | What a device may still hold of a task the hub has given up on |
| `core/device_shim.py` | The device-side program the hub pushes over ssh: it supervises Harness tasks and serves files, stdlib only |
| `core/device_transport.py` | The hub's side of the device shim's wire protocol |
| `core/devices.py` | Devices: other machines (Linux over ssh) a topic can work on instead of this one |
| `core/diff.py` | Per-job workspace diff capture for shared Harness bridge jobs |
| `core/dispatch_records.py` | The records of the 派发卡 |
| `core/env.py` | Environment variable names: `COVEY_<X>` is the name, `LARK_BRIDGE_<X>` the old one that still works |
| `core/exec_targets.py` | Remote execution targets for supported Harnesses (default off) |
| `core/extensions.py` | Optional extension packages: which are enabled, where they are found, the data and features they add |
| `core/failure.py` | Why a turn did not succeed and what can be done next, in plain words |
| `core/fast_json.py` | Fast JSON serialization and parsing backed by Rust orjson, falling back to stdlib json when unavailable |
| `core/file_lock.py` | Explicit host-local lock files |
| `core/first_output.py` | Pre-first-output silence tracking, anti-false-positive guards and early-warning diagnosis for a running turn |
| `core/gateways.py` | 模型网关的配置：一个网关是“OpenAI Responses / Anthropic Messages 兼容”的上游，由数据描述，可以有多个。 |
| `core/groups.py` | The group records: one per group, `<state>/groups/<sha256(chat_id)>.json`, with `chat_id`, `active` … |
| `core/harness.py` | Harness adapter contracts for the Feishu bridge |
| `core/harness_probe.py` | Harness 能不能真的调通：跑一次最便宜的真实调用（claude -p、codex exec、agy -p），把失败分成几类。 |
| `core/history_storage.py` | A topic's history: appending a turn's rows (append_history), reading the latest ones and rounds … |
| `core/http_upstream.py` | Requests a local relay or gateway sends on to its upstream, and the answer it passes back |
| `core/ignored_env.py` | Backend parameters the environment no longer sets, and the two whose old values a service must not keep |
| `core/jobs.py` | Shared durable job-state helpers for the Feishu bridge scripts |
| `core/keychain.py` | macOS security-session and login-keychain health checks, error classification and stale-session detection |
| `core/knowledge.py` | 知识条目: short entries the owner asked to be remembered ("记一下"), kept in one place so every Harness reads them … |
| `core/lanes.py` | Main / side lane definitions, weekday quiet-window rules, and optional per-state runtime quiet-window config |
| `core/lead_only.py` | The Bridge's lines written for a project's lead alone, which a lead's hand-on never quotes to a topic |
| `core/limit_reset.py` | When a model limit resets, and what a passing server fault looks like, read off Claude Code's own output … |
| `core/listen.py` | Where a local server listens (`parse_bind`: `[::]:10601`, `0.0.0.0:10601` or a bare port, meaning `[::]` |
| `core/locks.py` | Resource-scoped locks |
| `core/logs.py` | Logs of a state directory |
| `core/longtask.py` | Long-task status: the thread that watches a running turn (TaskMonitor) |
| `core/look.py` | How a state looks on all three surfaces: the chat's cards, the bot menu's panels and the web page |
| `core/loops.py` | The Bridge's background threads: `supervised` keeps one running, `every` is the loop most of them run |
| `core/maintenance.py` | Daily maintenance of a state directory: a verifiable backup, archival and bounded storage |
| `core/maintenance_report.py` | How maintenance's --dry-run words what it would do |
| `core/maintenance_rules.py` | The rules of daily maintenance |
| `core/memory.py` | The one read port of the owner's memory |
| `core/menu_choice.py` | A model menu's entries and the choices on them |
| `core/metrics.py` | Content-free job timings |
| `core/migrate.py` | One-time migrations of old records, so the code that reads records needs no compat branch for them |
| `core/model_council.py` | 话题内多模型讨论的数据与存储（<state>/topics/<topic>/councils/<id>.json）：记录一次多模型评审/互评的参与者、各轮发言与状态。 |
| `core/model_health.py` | Per-model runtime health observations and circuit-breaker cooldowns under <state>/backend-health/ |
| `core/model_names.py` | How model ids read: a readable name from an id, the budget a preset id ends with, where a budget ranks, and … |
| `core/model_overrides.py` | Single-source detection, restart scrubbing and plain-Chinese guidance for external model overrides |
| `core/model_policy.py` | Bounded model safety metadata and user-facing stop reasons |
| `core/model_pricing.py` | Model resource attribution and USD/1M-token pricing table (builtin reference rates + local overrides) |
| `core/model_settings.py` | Persisted model defaults with per-job configuration snapshots |
| `core/node_agent.py` | The Node: the program that stays on a device (and on the hub itself) and keeps one connection to its hub |
| `core/node_rules.py` | The rules that turn a node's samples into alerts, as pure functions |
| `core/nodes.py` | Nodes (节点): the machines that keep a connection to this hub, the hub itself included, and what they report |
| `core/one_min_page.py` | Zero-dependency single-file HTML generator for 1-minute decision background and delivery review pages |
| `core/one_shot.py` | One question to a Harness CLI and nothing else |
| `core/owner_send.py` | 代发 records: a message a topic drafted for the owner to send as themselves, sent only once the owner confirmed … |
| `core/paths.py` | Resolve service storage independently of the execution workspace |
| `core/patrol.py` | What the butler noticed and would have done: records and numbers, no judging |
| `core/placement.py` | Where a turn's words go in the private chat: one table, the layout by the role |
| `core/policy_feed.py` | Validate metadata-only policy observations and bind them to a single task interval |
| `core/policy_process.py` | Stop one identity-checked task tree, including children with their own sessions |
| `core/principles.py` | The owner's principles |
| `core/process.py` | Which processes belong to whom |
| `core/process_env.py` | Environment for backend child processes, and on/off switches read from the environment |
| `core/procfs.py` | A process's /proc/<pid>/stat and this boot's id, read one way for every reader in the package |
| `core/progress.py` | A running turn's progress worked out in one place (`progress`), for every reader that says how a turn is going |
| `core/project_checklist.py` | 目标检查表: a project's done-when as a few items its lead keeps, and the 协作 gaps it has not dealt with yet, as … |
| `core/project_gates.py` | 专项问题分流的硬闸（docs/projects.md 专项的问题分流）: the words that keep a project's topic's question from the lead |
| `core/project_library.py` | The library of a project |
| `core/project_memory.py` | The memory of a project |
| `core/project_progress.py` | 专项进展图的事实与取舍。话题只能追加自己的观察，负责人另记决定，按专项记录锁串行化写入。 |
| `core/project_proposals.py` | 整理专项's records and switches: what was proposed, what the owner decided and what 整理专项 must not do again |
| `core/projects.py` | 专项: a long job the butler hands to one lead topic (the 负责人) that dispatches and follows several member topics |
| `core/protocol.py` | Versioned public Harness events |
| `core/providers.py` | Where a Harness's models come from, in one table |
| `core/proxy.py` | Proxy replies (代答): the owner's whitelist of chats and each batch of their messages taken in |
| `core/qr.py` | 二维码：把一段文字（链接）编成 QR，给 ./install 在终端里画、存 PNG（service/installer.py）。 编码用的是 Project Nayuki 的 QR Code generator … |
| `core/qrcodegen.py` |  |
| `core/queued_inputs.py` | 话题内可编辑的待发消息队列（<state>/topics/<topic>/queued-inputs.json）：借鉴 Codex 的 Queued Messages， … |
| `core/quiet_hours.py` | The quiet hours at night, when a card that can wait is held until they are over |
| `core/recovery.py` | What a failed, interrupted or stopped task's record allows next, decided in one place |
| `core/redaction.py` | Sensitive-term redaction: the owner's term list, which topics use it and what each turn replaced |
| `core/redaction_views.py` | What the 设置 card's 脱敏 tab shows of the relays' records |
| `core/redactor.py` | Matching for sensitive-term redaction: terms to stand-ins in requests, stand-ins back in replies |
| `core/remote_mcp_bridge.py` | Stdio MCP server bridging supported Harnesses to a remote executor via HTTP Keep-Alive relay |
| `core/reply_state.py` | The verified reply and the outcome of one turn of Codex, Pi or dsh |
| `core/result.py` | Validated root reply identity, separate from execution and continuation rights |
| `core/revisits.py` | 到点回来看: a topic ends its turn with `revisit` in its checkpoint (when, and what to look at) and the Bridge … |
| `core/role_rules.py` | What the owner adds to a role's rules (我的追加) |
| `core/roster.py` | The Harness backends the unified bot routes, in one table |
| `core/run_dir.py` | The run directory of a job handed to a task runner, `<state>/runs/<job>/` |
| `core/saved_results.py` | Private saved replies |
| `core/scheduled_topics.py` | 按星期定时自动开启新会话 (COVEY_SCHEDULED_TOPICS, default off) |
| `core/scheduler.py` | Bounded concurrency across topics |
| `core/search_index.py` | SQLite WAL + FTS5 trigram full-text index for butler_search: sub-millisecond turn and checkpoint lookup |
| `core/serving.py` | The thread a local HTTP server serves on |
| `core/session_guard.py` | Block only the affected native identity |
| `core/session_state.py` | A topic's native session id in its state file, read (read_session_id) and replaced only from the revision it … |
| `core/shown_images.py` | Which files a checkpoint's `show_images` may name |
| `core/slash_catalog.py` | Catalog of slash commands and locally installed skills for the Web Workbench composer |
| `core/source_book.py` | The owner's messages the Bridge still acts on, kept so a recall or an edit of one is noticed |
| `core/spaces.py` | Spaces: the chats the Bridge works in, and what each is for |
| `core/sqlite_cache.py` | SQLite WAL-mode cache for JsonDirectoryStore: host-local cache storage and bounded LRU connection pool |
| `core/stale.py` | Which waiting jobs and pending questions waited too long (`stale_records`), and the notes they are closed with |
| `core/state.py` | Shared local state and workspace helpers for Feishu bridge scripts |
| `core/status_line.py` | The task card's status line as pure functions of what one TaskMonitor tick saw |
| `core/statuses.py` | The status machines of the records |
| `core/steer.py` | What became of a supplement sent into a running task, and which are urgent |
| `core/steps.py` | The steps an adapter publishes as `tool` events (a tool call, a command, a compaction) and the words a model … |
| `core/store.py` | Indexed JSON records with legacy-compatible reads and isolated invalid files |
| `core/subagents.py` | Persistent subagent tracker for Codex sub-agents (and grandchildren) |
| `core/subsession.py` | 统一子执行会话契约（core/subsession.py）：收敛多模型讨论室、话题内受邀子 Agent 与跨话题只读咨询的底层边界与不变量。 |
| `core/switches.py` | The optional switches: what a new service starts with, the 演示套餐, and which a service has set |
| `core/task_processes.py` | What a task's commands leave running once its Harness has closed, found by the marker its runner puts in its … |
| `core/task_stop.py` | The owner's stop of a task in its task runner |
| `core/text.py` | Text shown on a card from what a task or a tool said: secrets hidden, bounded, escaped |
| `core/timing.py` | Millisecond timing of the live flows |
| `core/toml_compat.py` | A TOML reader for Python 3.10, which has no tomllib |
| `core/topic_first.py` | 话题优先 (COVEY_TOPIC_FIRST=1, off unset |
| `core/topic_gist.py` | 话题要点: a few lines each topic keeps of what it is about at heart, written by the topic's own model at the end … |
| `core/topic_memory.py` | The memory of one topic |
| `core/topic_pins.py` | The topics the owner pinned (置顶) on the web workbench, top of its sidebar |
| `core/topic_seen.py` | When the owner last saw each topic |
| `core/topics.py` | Durable, chat-scoped Feishu topic -> Harness session bindings, and the readers and writers of a topic's … |
| `core/trace.py` | A turn's execution trace as data (ToolTrace) |
| `core/trace_store.py` | Process records on disk: one append-only file per task, outside the job record |
| `core/track_ledger.py` | The family ledger of 多路并行: what the butler's other tracks answered, for the butler's next turn to read |
| `core/track_route.py` | Where a new butler message goes when the family already has live tasks: the rule layer of the message router |
| `core/triage.py` | 问题分流的记录和开关: what a question record says about being held for a project's lead, and the switch |
| `core/ttft.py` | Numeric first-output timing |
| `core/turn_export_rows.py` | The rows of a turn export |
| `core/turn_source.py` | 轮次来源: what started a turn, as a field only the Bridge writes, so no reader guesses it from a message id or a … |
| `core/turn_words.py` | The words the cards, the pinned board and the butler say about a turn and a topic, in one place |
| `core/updates.py` | Per-task coalesced UI updates, isolated from backend event handling |
| `core/usage.py` | Numeric-only output throughput |
| `core/web_archive.py` | 网页工作台话题归档与保留偏好: `<state>/web/archived.json` keeps which topics are archived on the web page, which ones the … |
| `core/web_backup.py` | 自托管网页的数据库备份与恢复: the page's own PGlite database in the daily backup and back out of it |
| `core/web_ended.py` | Topics the owner ended (终结) on the web page's 看板: `<state>/web/ended.json` {chat: {topic: {at, job}}} |
| `core/web_profile.py` | 代答's Feishu web login (its browser profile) |
| `core/web_sync.py` | 网页工作台同步的数据: the config, the four kinds of items pushed to the web page, and the ledger of the operations … |
| `core/web_terminal.py` | 内嵌直连 Web Terminal 配置与协议工具 |
| `core/welcome.py` | The welcome card's record and a new deployment's first answer, as the Bridge and ./install read them |
| `core/workspace_checks.py` | 仓库级验收命令配置（<state>/workspace-checks.json），按真实 Git 根路径匹配验收命令、超时与主干分支。 |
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
| `feishu/drive.py` | The bot's cloud space (Drive) through lark-cli: one call, one upload, and a file uploaded for a chat message |
| `feishu/event_spool.py` | Events the SDK connection took in, kept in the state directory until they are handled, so a stop, a restart … |
| `feishu/events.py` | Shared Lark event consumer helpers for Feishu bridge scripts |
| `feishu/forward.py` | The model text of a quoted message (render_replied_message_context) and of a merged forward, nested forwards … |
| `feishu/install_browser.py` | ./install 用的浏览器会话：一个无头 Chromium 扫一次码，从头到尾替主人点完建应用、授权和开发者后台补配置。 在装了 Playwright 的 Python … |
| `feishu/media.py` | A received Feishu message as the text its model is sent (enrich_incoming_event) |
| `feishu/mentions.py` | Mentions in a Feishu message |
| `feishu/message_parts.py` | The content of a Feishu message as lark-cli and the message API give it |
| `feishu/message_read.py` | Reading from Feishu through lark-cli |
| `feishu/message_request.py` | The argv of the bot's `im +messages-send` / `+messages-reply` (message_argv), and the request lark-cli makes … |
| `feishu/messenger.py` | The Bridge's outbound Feishu boundary: text messages, card messages, published cards and CardKit writes |
| `feishu/outgoing_images.py` | The local images an answer's Markdown links to, uploaded to Feishu and linked by their image key instead … |
| `feishu/sdk.py` | Opt-in long-lived bot SDK for CardKit writes and message sends and reads |
| `feishu/transport.py` | Structured delivery failures and durable, bounded idempotent CLI writes |
| `feishu/web_client.py` | Feishu web, driven by a headless Chromium logged in as the owner, for the acceptance page of the browser … |
| `feishu/web_service.py` | Feishu web's browser service, for the acceptance page alone |
| `feishu/ws_intake.py` | The bot's four events over one lark_oapi WebSocket (`COVEY_EVENT_TRANSPORT=sdk`) instead of four lark-cli … |

### service

| 文件 | 管什么 |
| --- | --- |
| `service/app_check.py` | The Feishu app check and the console run from a terminal, for the install and deploy scripts and by hand |
| `service/ark_hosting.py` | Ark Connector 兼容承载层：在无 systemd 用户态的 Linux（如 Debian 12 + runit）或标准 systemd 宿主上统一管理 … |
| `service/boot.py` | Small standalone boot watchdog |
| `service/browser_setup.py` | ./install 准备无头浏览器的全部细节（service/installer.py 调用）：用机器上已有的 Chrome/Chromium，没有就下载 Playwright 的 … |
| `service/device_check.py` | Check the devices of devices.json from the command line |
| `service/doctor.py` | Read-only layered diagnostics |
| `service/doctor_words.py` | The doctor's report said in plain Chinese for a person at a terminal, with the next step |
| `service/down_notice.py` | The Manager tells the owner when his bot is down (COVEY_DOWN_NOTICE in the service's manifest, on unless 0) |
| `service/install.py` | Install an explicit boot registration without changing platform init files |
| `service/install_probe.py` | ./install 对 Harness 做的一次真实探测：薄适配层，判断本身在 core/harness_probe.py（安装器、doctor、可用性检查共用一份）。 |
| `service/installer.py` | ./install 的安装器本体：一遍跑完，扫一次码，最后发一句话就有回答（docs/install.md）。 |
| `service/launchd.py` | macOS 的 launchd 托管：`~/Library/LaunchAgents/<label>.plist` 让 Manager 登录后自动跑、挂了自动拉起。 |
| `service/manager.py` | Persistent single-host service management for all bridge entrypoints |
| `service/memguard.py` | Memory watchdog: stop runaway search tools before they exhaust the machine |
| `service/pairing.py` | Issue a one-time owner pairing code for an explicitly configured bot app |
| `service/plugins.py` | Extensions (插件) from the command line |
| `service/web_selfhost.py` | 自托管网页工作台的准备和托管参数: what `COVEY_WEB_SELFHOST=1` asks of the Manager (`wanted`, `spec` |

### backends/agy

| 文件 | 管什么 |
| --- | --- |
| `backends/agy/accounts.py` | Several Google accounts for Antigravity on this machine |
| `backends/agy/bridge.py` | Antigravity (Google's `agy` CLI): Gemini and the other models of the owner's Google account, headless |
| `backends/agy/child_evidence.py` | Antigravity 子会话的派发关系、命令回执和终态证据。 |
| `backends/agy/consult_hook.py` | agy's PreToolUse command for a 协作 ask's turn: only agy's built-in tools that read and search (`READ`) run |
| `backends/agy/custom_agents.py` | Antigravity's custom agents, which agy bills at four times the quota of its default agent since 1.5.17 … |
| `backends/agy/handoff.py` | A handoff summary from an Antigravity (`agy`) conversation the topic is leaving or rolling over (🔁 换配置 … |
| `backends/agy/home.py` | agy's private home for one turn that takes a topic's own conversation store, the Bridge's tools … |
| `backends/agy/judge.py` | One question to Antigravity and nothing else |
| `backends/agy/remote_guard_hook.py` | agy PreToolUse guard hook for remote-execution workspaces (fail-closed, stdlib only) |
| `backends/agy/remote_mcp_bridge.py` | Compatibility re-export of `covey.core.remote_mcp_bridge` for Antigravity remote execution |
| `backends/agy/trajectory.py` | What an Antigravity (agy) conversation did, read from its local database for a 协作 ask |
| `backends/agy/transcript.py` | What the model says while agy holds its stream-json rows back behind a background command, read from the … |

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
| `backends/claude/export.py` | One turn's model requests and responses, from Claude Code's own session records (the 下载请求与结果 button) |
| `backends/claude/gateway.py` | A model gateway's Anthropic Messages models inside the Claude Code Harness |
| `backends/claude/handoff.py` | A handoff summary from a Claude Code session the topic is leaving |
| `backends/claude/hooks.py` | The SDK hook callbacks a turn's Claude Code is started with (`TurnHooks`) |
| `backends/claude/models.py` | Public model metadata from the Claude initialization response, never account data |
| `backends/claude/policy.py` | Explicit upstream safety signals only |
| `backends/claude/process.py` | The Claude CLI's process and its JSONL transport |
| `backends/claude/redaction.py` | The loopback relay that redacts one Claude Code turn of a topic that chose redaction |
| `backends/claude/remote_guard_hook.py` | Claude Code PreToolUse guard hook for remote-execution workspaces (fail-closed, stdlib only) |
| `backends/claude/rewind.py` | ↩️ 回退 on Claude Code: drop the last turn of a session and put back the files it changed |
| `backends/claude/runtime.py` | One turn of the Claude CLI over its JSONL transport, following the official Agent SDK protocol (run_stream) |
| `backends/claude/sessions.py` | Claude Code session store for the Lark bridge |
| `backends/claude/subagent_report.py` | What each subagent of a Claude turn delivered, from `<session>/subagents/agent-*.jsonl` and its `.meta.json` |
| `backends/claude/subagents.py` | Claude Code's subagents on lighter models than the turn's (main-thread.json `subagents`, under 更多 on the 设置 … |
| `backends/claude/tool_guard.py` | The PreToolUse hook of a 代答 topic's Claude Code turn |
| `backends/claude/transcript.py` | One row of a Claude Code session transcript (a JSONL file), read the way every reader of it does |
| `backends/claude/usage.py` | Current-invocation root and subagent usage and arrival-time latency, without model text |

### backends/codex

| 文件 | 管什么 |
| --- | --- |
| `backends/codex/appserver.py` | One Codex turn per task over its App Server (run_appserver) |
| `backends/codex/bridge.py` | The Codex Harness: its spec and backend |
| `backends/codex/consult.py` | A 协作 ask's Codex turn |
| `backends/codex/events.py` | Codex App Server items as public Harness events |
| `backends/codex/export.py` | One turn's model requests and responses, from Codex's own rollout (the 下载请求与结果 button) |
| `backends/codex/gateway.py` | A model gateway's OpenAI Responses models inside the regular Codex Harness |
| `backends/codex/handoff.py` | A handoff summary from a Codex thread the topic is leaving, as backends/claude/handoff.py writes Claude Code's |
| `backends/codex/judge.py` | One question to Codex and nothing else: the small model's questions where no Claude Code is enabled |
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
| `backends/gateway/catalog.py` | A gateway's Responses models on the launch card, and the relay's waits on the task card |
| `backends/gateway/connection.py` | 模型网关的连接：个人密钥、模型目录、请求头（网关由 core/gateways.py 的配置描述，可以有多个）。 |
| `backends/gateway/relay.py` | A local relay in front of a model gateway for one Codex or Pi task, so its 429s are ridden out |

### backends/pi

| 文件 | 管什么 |
| --- | --- |
| `backends/pi/bridge.py` | Pi: GPT models from the Codex login or from a model gateway |
| `backends/pi/events.py` | pi's RPC event rows to public Harness events |
| `backends/pi/handoff.py` | A handoff summary from a Pi session the topic is leaving, as backends/claude/handoff.py writes Claude Code's |
| `backends/pi/home.py` | Pi's private home for one turn, and how its models reach it |
| `backends/pi/rpc.py` | One Pi turn over `pi --mode rpc`: a process per turn, JSONL both ways |

### extensions/covey_maso

| 文件 | 管什么 |
| --- | --- |
| `extensions/covey_maso/bridge.py` | MASO Cowork Desktop sessions used by Covey topics (with native supplements and strict read-only support) |
| `extensions/covey_maso/manifest.py` |  |

### bin

入口壳，只解析参数后调 `covey` 里的函数：`covey_app_console.py`、`covey_app_setup.py`、`covey_bridge.py`、`covey_butler_mcp.py`、`covey_devices.py`、`covey_doctor.py`、`covey_feishu_web.py`、`covey_install.py`、`covey_install_browser.py`、`covey_maintenance.py`、`covey_memguard.py`、`covey_pairing.py`、`covey_paths.py`、`covey_plugins.py`、`covey_runner.py`、`covey_service.py`、`covey_service_install.py`、`covey_tool_guard.py`、`covey_workspace_reader.py`、`covey_workspaces.py`。

改名前的入口名留作转发壳，服务清单、开机钩子和各部署的脚本还在用：`bridge_app_setup.py`、`bridge_doctor.py`、`bridge_main_mcp.py`、`bridge_memguard.py`、`bridge_pairing.py`、`bridge_service.py`、`bridge_service_install.py`、`covey_main_mcp.py`、`lark_app_console.py`、`lark_bridge_maintenance.py`、`lark_bridge_paths.py`、`lark_bridge_workspaces.py`、`lark_feishu_web.py`、`lark_harness_bridge.py`、`lark_install_browser.py`、`lark_task_runner.py`、`lark_workspace_reader.py`。
<!-- code-map:end -->
