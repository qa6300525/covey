# 事件、执行过程与卡片

本文是[架构与开发说明](architecture.md)拆出的一节：后端事件怎么变成任务卡上的执行过程，卡片点击怎么分发，以及改卡片和按钮时的限制。记录、锁、状态和投递见架构与开发说明。

## 模块一览

路径相对 `covey/`。

| 模块 | 职责 |
|---|---|
| `core/protocol.py` | 公开事件 `HarnessEvent`，观测类事件集合 `PROGRESS_EVENT_KINDS` |
| `core/trace.py` | 执行过程的数据模型：收事件（`ToolTrace`）、快照与恢复、`turn_usage`、预算 `TRACE_BYTES` |
| `core/trace_store.py` | 执行过程落盘 `traces/<任务键>.jsonl` |
| `core/longtask.py`、`core/status_line.py` | 盯一轮的后台线程 `TaskMonitor`；状态行纯函数 `status_text` |
| `core/updates.py` | 合并写卡的 `CoalescedUpdates` |
| `core/checkpoint.py` | 检查点，含可选的 `steps`、`delivery` |
| `cards/streaming.py` | 整张任务卡 `build_stream_card`、标题行 `task_head`、按钮行 |
| `cards/task_status.py` | 任务卡状态行 |
| `cards/task_figures.py` | 数字格和输入/输出两行 |
| `cards/card_cost.py` | CardKit 卡片大小估算和正文截断 |
| `cards/trace_view.py` | 从快照画执行过程 `TraceView` |
| `cards/trace_updates.py` | 实时更新的面板形状 `panel_json` |
| `cards/trace.py` | 画执行过程的文本小工具 |
| `cards/answer_card.py` | 答案卡的输入/输出两行 `facts_element`、任务卡的输入/输出 `box`、改动折叠、回答下面的折叠 `details` |
| `cards/review.py` | 结局行、单独发出的答案卡、卡片摘要 |
| `cards/cardkit_actions.py` | CardKit 写请求的 JSON |
| `app/clicks/task_card.py` | 任务卡在 CardKit 上的建、写、关、替换：`StreamingCard`、`StreamingReply` |
| `app/clicks/cards.py` | 任务卡唯一写入方 `Cards` |
| `app/clicks/task_details.py` | 运行中的执行过程面板和数字（`TaskDetails`，`Cards.details`；任务详情不再上卡，旧卡上的照旧不动） |
| `app/turns/record_cards.py` | 写入方结束后按任务记录写卡、按保存地址重画浏览卡（`RecordCards`） |
| `app/clicks/interaction.py` | 事件入口 `Interaction.structured_harness_event` |
| `app/clicks/card_routing.py` | 消息、菜单、卡片点击的路由（`UnifiedBridgeApp` 的 mixin） |
| `app/card_actions.py` | 按钮动作表 `ACTIONS`、已下线按钮的回复 `RETIRED_TEXT` |
| `app/card_lanes.py`、`app/card_queue.py` | 点击的分道和后续；控制器的有界队列 |
| `app/steer/steer_forms.py`、`app/steer/steer_receipts_flow.py` | 补充表单；补充回执卡 |

## 公开事件契约

`core/protocol.py` 的 `HarnessEvent(kind, data, version=1)`，共享层入口 `Interaction.structured_harness_event`。

| kind | 含义 |
|---|---|
| `tool` | 工具步骤，有 `child_id` 的归到子任务 |
| `progress_note` | 公开说明，保留全文；机器人自己的说明不算首个后端进展；id 为 `backend-retry` 且带 `retry` 时更新状态行的重试信息；id 为 `backend-queue` 且带 `queue` 时状态行写“排队 · 等空位”，不算首个后端进展 |
| `agent_state` | 子任务状态 |
| `answer_snapshot` | 答案增量，覆盖正文，定稿后忽略 |
| `token_usage`、`subtask_usage`、`first_token` | 执行指标，见[执行指标口径](architecture.md#执行指标口径) |
| `question`、`question_resolved`、`question_cancelled`、`cancel_questions` | 见[问题与回答](architecture.md#问题与回答)；`question`、`turn_finished`、`cancel_questions` 由 `Questions` 分发 |
| `turn_finished`、`trace_finished` | 本轮结束；冻结执行过程 |
| `steer_read` | 补充已被模型读取 |

- 其他 kind 一律忽略。事件只带公开字段，转换在适配器：`CodexEventAdapter`、`ClaudeEventAdapter`、`DshEventAdapter`（不转发 `thinking`）；扩展的后端（扩展 Harness）在子进程里生成，Bridge 侧再校验。
- 观测类事件（`PROGRESS_EVENT_KINDS`）处理失败只记日志、不打断回合；问题和输入类事件保留失败语义；事件处理不等卡片的 HTTP 请求。

## 执行过程与刷新

### 任务卡的结构

`cards/streaming.py` 的 `build_stream_card` 画整张卡，`app/clicks/task_card.py` 的 `StreamingCard` 发出并记下这张卡的 `StreamingReply`（卡上有哪些元素、上次写了什么）。从上到下：

| 元素 ID | 内容 |
|---|---|
| `task_head` | 标题行（没有标题栏）：T 号头像、标题加灰色“#任务号”，右边一栏是 `activity` |
| `activity` | 状态行第一行：状态标签和时间（`status_markdown`），在标题行右边，宽度随字；只放状态词和时间，整句（“正在整理本轮结果…”、设备断开、“超过 7 天未处理…”）放到 `activity_more`，见下文[状态行](#状态行) |
| `activity_more` | 状态行其余部分（阶段、当前、停止原因），没有时为空串 |
| `task_io` | 输入/输出两行（`io_box`，`cards/answer_card.py` 的 `box`，没有灰底）；“输出”那一栏的 ID 是 `task_figures` |
| `answer` | 正文 |
| `current_question` | 卡上的问题 |
| `action_row` | 按钮行：补充（`primary`，`steer_action`；排队卡上写“现在补给 #N”，任务开始后改回“补充”）、换配置、停止（`danger`），最多 3 个有框按钮；配了网页时其后附文字按钮打开网页（`running_web`，直达 `/topics/<话题 id>`，网页里话题的 key 就是完整的话题 id，`topic_page_url`；管家的分档卡没有） |

- “输入”五段：Harness ｜ 供应商 ｜ 模型 ｜ 思考 ｜ 工作区（`input_lines`），来自建卡时存的 `job.input_parts`（`answer_cards.inputs`，同答案卡；`CARD_FACTS` 带它，替换卡不丢）。
- “输出”运行中写 开始 ｜ 已运行 ｜ token ｜ token/s ｜ 上下文（`running_figures`、`with_ran`，顺序 `RUNNING_LINES`），结束后写 用时 ｜ token/s ｜ token ｜ 缓存命中（`output_parts`、`output_lines`），还没有数字时是“—”。没开始处理就结束的（排队中取消）照结束写，也是“—”。
- 段间是灰色的“｜”（`SEPARATOR`），段内不断行（`unbroken`），窄屏只在“｜”后折行。
- 话题里各卡的按钮都用 `cards/elements.py` 的 `button_look`（带边框、`small`、宽度跟着文字）；菜单面板用 `text_button`。停止按钮不带 `confirm`（见[卡片的客户端限制](#卡片的客户端限制)）。
- 管家的分档卡（`Traits.slim_card`，`StreamingReply.slim`）：没有标题栏；第一行是说话人的头像行（`speaker_head`，元素 ID `speaker_row`：头像和“**管家**”，不是链接、不写灰字，固定不变，状态在下面的状态行；正文间距、内边距和别的头像行卡一样），然后是正文、一行状态（`slim_status_markdown`）、默认收起的“详情”（`SLIM_DETAILS_ID`），输入/输出、本轮请求和按钮行在“详情”里，ID 照旧；重试行、补充和问题紧跟正文（`under_body`）。说话人取不到时没有头像行，间距照旧。专项负责人也是分档卡，但话题区里它从不发任务卡（[放置表](butler-internals.md#放置表)的 `task_card`）。详见[管家](butler.md)的“分档卡”。

### 状态标记、边框和内边距

- 卡片模板自己画的状态标记不用彩色 emoji（✅ ⏳ 📌 🟠 🔴 📁 📦 ❌ 📡 ⏹）：状态说成状态词（`core/look.py` 的 `STATES`，带颜色的标签或 `cards/ui.py` 的 `state_word`）或带颜色的圆点（`ui.dot`），文件夹用 `folder_outlined` 图标；聊天列表摘要是纯文本，只用状态词。`tests/test_polish_marks.py` 按 AST 作用域扫描 `covey/cards/`（不再整文件豁免，仅在 `PROTOCOL_SCOPES` 内精确放行协议解码符号）以及 `APP_SCANNED` 中的关键卡片拼装与发卡模块核对。回答正文里模型写的 emoji、提示框的类型图标不动。
- 带框折叠里不再套带框折叠：答案卡的 `relay_details` 里的产物和改动、执行过程里的子任务折叠，外层留边框，里层去掉边框只留缩进（`cards/elements.py` 的 `unframed`）。
- 卡片正文和标题栏的左右内边距都是 12px（`styled_panel` 的 `6px 12px 12px 12px`，标题栏 `10px 12px 0px 12px`，头像行卡 `10px 12px 10px 12px`）；上下按各类卡的节奏，元素间距不动。

### 状态行

- 文字由产生方写成纯文本（`TaskMonitor`、`outcome_line`、`STOPPING`，记录里存的也是它），写卡时经 `status_markdown` 排版：第一行的状态词成带底色的标签（`tagged`，`state_pill`），后面的时间灰字，下面几行小灰字；以 `##` 开头的（旧卡的样子）原样不动。`status_rows` 把文字切成 `activity` 和 `activity_more` 两部分。
- 标题行右边那一栏宽度随字（`width: auto`），放一句话就会在手机上（卡片约 290px 宽）占掉整行，把标题挤成一列一个字、T 号头像挤成两行。所以标题旁只放状态词和时间：`status_rows` 里首词不是状态词（`TONES`）且宽过 `BESIDE_WIDTH`（`shown_width` 18，中文一个字算 2）的，整句挪进 `activity_more`，标题旁只剩时间或空着；建卡（`build_stream_card` 先按 `status_rows` 切开初始状态，如排队卡的“这句话会在 #N 结束后单独执行”）、运行中的刷新、结束后按记录补写（`set_record_activity`：有下半句时一次 `batch_update` 写两部分，没有 `activity_more` 的老卡拒绝后整行写进 `activity`，可能已送达的不再写）都照这条切。`task_head` 拿到的状态放不下（`fits_beside`：多行、首词放不下或整行宽过 `LINE_WIDTH` 30，如恢复卡的“↪ 未全部完成后自动检查并继续”）时，状态放到标题下面、同一栏里。产生方也先写状态词：整理本轮结果写“在做 · 已运行 …”加“现在：正在整理本轮结果，完成后将展示需要确认的内容。”，排队卡写“排队 · 这句话会在 #N 结束后单独执行”（`queued_status`）。
- `core/longtask.py` 的 `TaskMonitor.tick` 把这一刻的检查点、进程、执行记录和重试收进 `Facts`，`core/status_line.py` 的 `status_text`（卡上的一行）、`status_summary`（记录里的 `long_task_summary`）算出文字；持久化、`state` 回调和限频写卡留在 `tick`。
- 每一轮一开始就有执行记录（五个后端都报告结构化事件），状态行从第一次刷新起写“执行中 · 已运行 …”。有灰框的卡“已运行”不在状态行（`status_rows(io=True)`），在“输出”里；过了 3 分钟只写到分钟（`ran_of`、`ran_shown`），内容没变不写。
- `StreamingCard.update_activity` 只写变了的部分：平时只 PATCH `task_figures`。
- 没有步骤的执行记录：有输出时写 `THINKING`，只有推理开始时写 `REASONING`，都没有时写 `WAITING_FOR_MODEL`；声明 `model_requests` 的后端在 `model_request` 到达前写 `STARTING`（这个事件由 `app/turns/runs.py` 只交给状态行）。后端进程退出码为 0 时写 `COLLECTING`“正在整理本轮结果”，非 0 才写“后端进程已退出”。
- 进展取整棵执行过程树里最新的一件事，写模型的命令说明或粗分类，不写原始命令；“当前”行写最近一步和最近一次动静（`core/progress.py` 的 `activity_line`：“2 分钟前在跑测试”，只到分钟，`ACTIVITY_SHOWN` 以内不写；“当前”写的已经是这件事本身时只写“2 分钟前”）；进程活着不算进展。没有 `Facts.progress` 的调用方照旧写“最近进展 N 前”。
- 进度（`core/progress.py` 的 `progress`，一个纯函数，任务卡、看板、手上的事、早晚汇总、管家快照和网页共用）：阶段、步骤、最近动静、预计（`eta_seconds`，估不出来为 None；按任务记录的 `step_times` 算这一轮平均每步用时，第一次看到计划时就已完成的步骤不算，减去当前这步已做的时间）、这步比平均慢（`slow_step`，此时预计为 None，状态行写“此前平均每步约 6 分钟”）、可能卡住（`maybe_stuck`）。`TaskMonitor` 每次刷新算一遍，`last_activity_at`、`last_activity` 写进任务记录（旧任务进程没有这两个字段，读的时候用 `health_checked_at` 减 `last_progress_age_seconds`），第一次估出预计时把这一轮的总用时（已跑加预计还要）写成 `estimate_seconds`、之后不改（网页的预计 vs 实际用时），整份放进 `job.turn_progress` 给任务详情。预计写在状态行第一行末尾；任务详情写时刻（“14:05 在跑测试”“（14:20 估）”），因为它只随执行过程面板一起写。看板、手上的事、汇总只写阶段和预计（`board_words`；Pin 的话题卡和手上的事写成“预计 15:20 左右做完”，只在预计变了才重画），不写最近动静。
- 可能卡住（最近动静已过 `COVEY_PROGRESS_STUCK_MINUTES` 分钟，默认 30；等回答、模型请求重试、排队等空位时不算，最新一步是一条还在跑的命令时也不算，见下一条）：状态行最后一行写 `stuck_words`，代替“较长时间没有新进展”；`TaskMonitor` 的 `stuck` 回调在它变化时调一次 `Cards.show_stuck`：在 `activity_more`（老卡在 `activity`）后面插入 `stuck_look` 按钮行（`cards/task_status.py` 的 `look_element`，kind `bridge_job_look`），有了新动静或这一轮结束（`delete_stop_action`）时删掉；每个方向只试一次。
- 在等命令（`progress` 的 `command`，网页的进度里也有，没有时不带这个键）：最新一步（整棵执行过程树里最新的）是一条还在跑的命令（执行命令、后台命令）时，这一轮不算可能卡住，不管跑多久：状态行首词仍是蓝色的“在做”，“现在：”行末写 `command_words`“在等一条命令跑完 · 已 38 分钟”（跑满一分钟起，代替“N 分钟前在跑…”和“较长时间没有新进展”），没有看看按钮；看板、手上的事、置顶、快照写“在等一条命令跑完”（跑满卡住的分钟数起，不写分钟，免得每分钟重画）。`TaskMonitor` 从执行过程算出命令开始的时刻，写进任务记录的 `command_since`（命令不再是最新一步时清空一次），读记录的地方照它判断。判断有边：Bridge 已知后端进程退出（记录的 `process_alive` 为假）而命令的结束没记下来时不再算，任务记录的 `health_checked_at` 超过 `COMMAND_FRESH`（10 分钟）没更新（任务进程不在了）时也不算，这两种情况回到 30 分钟的规矩；一轮结束执行过程把还在跑的步骤收成“结束状态未确认”。别的安静的一轮照旧 30 分钟。
- 回复已经给了、后台任务让任务开着（`core/progress.py` 的 `background_tasks`；Claude 后端）：执行过程里还在跑的后台命令（“后台命令”）和后台子任务（`agent_state` 的 `background` 为真，Claude Code 自己放到后台的也算：`backends/claude/events.py` 在发现时补发一次状态），且没有前台的工具步骤、没有模型在等的子任务、执行过程没结束时，“现在：”行下面多一行灰字 `background_words`：“还在等后台 2 个：跑全量测试、等 CI”（描述是模型给命令写的说明或子任务的描述，不写命令本身，每个最多 `BACKGROUND_CHARS` 字、转义；没写说明的命令按种类说“跑测试”，都没有时只写个数；最多点名 `BACKGROUND_NAMED` 个，多的写“还在等后台：A、B、C 等 5 个”）。不是橙色，结束了就没有。`TaskMonitor` 把描述放进 `Facts.background`。
- 排队中取消写“已停止 · 没开始就撤下了”（状态词变标签，不带图标字符）；回答过的提问任务，状态行随正文改为“↪ 已收到回答”。
- 有在做的一步（检查点的 `steps`，见下文）时，状态行用它代替阶段（`step_text`）。

### 执行过程

- `core/trace.py` 的 `ToolTrace.accept` 把事件聚合进快照并返回是否有变化：结束的步骤不被重放的开始事件改回运行中，`output_tokens` 只增不减。
- worker 把本任务的检查点路径交给 `ToolTrace.checkpoint`：命令里含这个路径（Codex `commandExecution`、Claude `Bash`），或文件工具的路径正好是它（Claude `Write`/`Edit`、Codex 只改这一个文件的 `fileChange`）的步骤记成“更新检查点”，不存命令内容。
- `ToolTrace.finish` 把仍在运行的步骤记为 `unconfirmed`；任务被停止时快照另记 `stopped`，这些步骤画成“已停止”（步骤前的标记是 ■，存的状态不变）。
- `core/trace_store.py` 存 `traces/<任务键>.jsonl`，每行只写变化，另一进程写过的文件接着追加；维护把已结束 30 天的压缩成 `.jsonl.gz`（`compress_trace`），`load_trace` 两种都读，之后再写时另起一个以整行快照开头的 `.jsonl`。

`cards/trace_view.py` 的 `TraceView` 只从快照生成元素：

- 面板是带框的折叠面板 `trace_details`，第一行 `trace_metrics`（运行中写“N 步”），然后是 `trace_body`。运行中也收起（`PanelModel.expanded` 只有 `panel_model(opened=True)` 画的为真，测试用它摆出用户点开后的样子）：状态行已经写着“现在：…”。标题运行中固定写“执行过程 · 在做”，结束后写“执行过程 · N 步”：标题只能随整个折叠面板一起换，换了会把用户的展开状态翻回去，所以运行中只按 ID 换里面的元素，结束时标题变了才整块换一次（`incremental_actions` 比的是折叠面板除内容和 `expanded` 以外的部分，`frame`）。`TraceView.panel_model` 返回 `PanelModel`，`panel_json` 由它画出标题和第一行。中断卡 `panel_model(timed=True)` 在步数后加用时。
- 主任务和子任务的条目按开始时间排在一起，分成进展说明、子任务和机器人的行、两条之间的一段操作（`trace_items`）。
- 一段操作（`run_elements`）不超过 `SHOW_OPERATIONS`（8）项全列，更长的只列最后 `KEEP_OPERATIONS`（3）项，前面的收进 `ops_<哈希>` 折叠；运行中的始终列出。步骤一行：✓ ● ✕、种类、耗时或状态、开始时间、非 0 退出码，下一行灰字摘要。
- 进展说明是 `note_element`（蓝底）。代码在画的时候还原（`literal_code`，快照里是转义过的文字）；`text_chunks` 优先切在换行、句末、空格，不切开实体；子任务最后一条说明超过 `FOLD_CHARS` 时其余放进折叠；同一子任务连续的条目只在第一条写名字（`assemble`）。
- 标题为“机器人”的说明（`app/turns/detached.py` 写的重启提示）单独一行；`name` 为 `context_compaction` 的工具步骤（压缩上下文）也单独一行（`compaction_line`）。
- 不分页。预算按 CardKit 整卡 30 KB、200 个元素留（快照里的 `TRACE_BYTES`，旧快照按 `OLD_SNAPSHOT_BYTES`；`TRACE_ELEMENTS`）。放不下时 `fit_items` 从最早的一段起换成一行计数；还放不下时 `fold_older` 从最早的起收进 `trace_older` 折叠（每条一行首句）。

### 刷新与合并

- 每个任务两个 `CoalescedUpdates`（`core/updates.py`）：`card_updates` 放答案、问题、重试状态，`trace_card_updates` 只放执行过程；同键只留最新，紧急的立即执行；任务结束时两个都关，不论最后一次写卡成败。
- 任务卡按卡限速（`app/clicks/task_card.py` 的 `WritePace`，数在 `core/card_limits.py`）：飞书一张卡每秒最多写 10 次（`CARD_WRITES`），任务卡每秒最多写 5 次（`TARGET_WRITES`），连着最多 3 次（`WRITE_BURST`）。写任务卡都经 `write_live`，到了上限就在卡片锁里等下一个（最多 0.2 秒），不丢：等的时候两个合并器收到的新内容同键只留最新，下一次一起写。结束、失败、停止和问题的写不等（`Cards._write` 的 `UNPACED`、ID 以 `q_` 开头的问题、`StreamingCard.close`）。每个进程各自计数。
- 执行过程刷新由 `app/clicks/task_details.py` 的 `TaskDetails`（`queue_trace`、`trace_updates`）做：面板、任务详情的文字（`StreamingReply.live_details`）和“输出”的数字（`card_figures`，存进 `StreamingReply.figures_parts`）放进同一次 `batch_update`，没变的不写。所以运行中 token、速度、上下文只在执行过程有变化时更新，一直在走的是“已运行”。
- 任务详情不上卡（`task_details_panel` 总是 None）：新卡没有这个面板，`StreamingReply.details_panel` 为假，“底部”锚“本轮请求”（`details_anchor`）；之前发出的卡上有的，留着原来的字，不再写。

### 检查点步骤与改动

检查点的可选字段 `steps`、`delivery`（`core/checkpoint.py` 的 `checkpoint_steps`、`checkpoint_delivery`）：

- 写给模型的约定（`core/checkpoint.py` 的 `checkpoint_rules`）：每轮都带 `CHECKPOINT_RULES`（何时写、字段、要用户定时怎么写、恢复和文件），`steps`、`delivery`、`show_images` 三条用到才带（`app/turns/runs.py` 的 `Runs.checkpoint_rules`）：话题新会话的第一条消息全带；续接的轮次在这个话题有一轮列过步骤时带 `steps`，有一轮改过代码（写过 `delivery`，或 Bridge 记到它改了文件）时带 `delivery`，用户这句话说到二维码、截图、登录时带 `show_images`；管家和负责人的轮次三条都不带，用户对管家说到图时这一轮的消息里带 `show_images` 那条（`_images_note`）。Bridge 读这些字段不看规则带没带，检查点的 JSON 不变。
- 容错：类型不对的项丢掉，未知状态和第二个 `doing` 当 `todo`，最多 `MAX_STEPS` 步。
- `clock_steps` 按 Bridge 的时钟记每步第一次 `doing` 和 `done`；有过步骤后 `persist` 带 `steps`、`step_times`，没有过不写这些键。
- 状态行、状态卡（`app/panels/status_cards.py`）、快照（`app/butler/butler.py`）、`topic_read`（`app/butler/butler_tools.py` 的 `step_lines`）用同一套说法（`step_words`）。
- `delivery` 每项读原文，最多 `DELIVERY_CHARS` 字。改了代码的轮次（`shows_change`：有提交号，或 `core/diff.py` 记到这一轮改了文件且 `delivery` 有内容），答案卡、结论卡在产物折叠下面、灰框上面加“改动”折叠（`change_element`，`CHANGE_ID`）：标题“改动 · ”加 `change_summary`（最多 `CHANGE_LINE_WIDTH` 显示宽度），点开是提交（`delivery_commits`）、部署、验收三行原文。回带卡加上它超过 `ANSWER_CARD_BYTES` 时分几张卡发（`cards/relay_card.py` 的 `relay_pages`，`cards/pages.py`），每张都有头像行，改动在最后一张，放不下时跟一张同样头像行的尾卡。不改代码的轮次卡片 JSON 不变。
- 验收三行（#21）：检查点的 `acceptance`（`core/checkpoint.py` 的 `checkpoint_acceptance`：what、where、how，规则一行 `ACCEPTANCE_RULE` 接在 `CHECKPOINT_RULES` 末尾）有 what 或 how 时，`app/turns/answer_cards.py` 的 `notes` 先放 `acceptance_element`（`ACCEPTANCE_ID`：改了什么、去哪看、怎么验三行，标签灰字），去哪看取 `acceptance_link`（第一个 https 或 applink，本机地址不算），没有就是灰字 `LOCAL_ONLY`“只做了本地验证”。没有这个字段的轮次卡片 JSON 不变。
- 完成标准（`core/criteria.py`，#22）：话题 topic.json 有 `criteria` 时，`app/turns/answer_cards.py` 的 `notes` 拿检查点的 `criteria` 逐条对（先按原文，空白、列表序号和截断留下的“…”不算；再按开头：话题里存的标准截到 `ITEM_CHARS` 字，轮次照全文写的、截在别处的，短的一方至少 `PREFIX_CHARS` 字且是另一方的开头就算同一条，重合最长的一对先配，短标准不抢长标准的标记；同一条标了两次，后一次算；还对不上、标记和标准条数相同时，按位置拿同位置那条没被认领、也不指向任何一条标准的标记），没标满足的画成 `criteria_element`（`CRITERIA_ID`：灰字“完成标准”一列，每条一行，“没满足”用可能卡住的橙色，“没查”灰色），放在改动下面、灰框上面；回带卡同样（`facts["notes"]`）。都满足或话题没有标准时卡片 JSON 不变。
- 提交号由 Bridge 核对（`app/turns/answer_cards.py` 的 `absent_commits`，#18）：话题不在设备上、有本机工作目录时，`core/diff.py` 的 `missing_in_repos` 在工作目录的仓库和话题用到的各仓库里各跑一次 `git cat-file --batch-check`（每个仓库问一次：worktree 和它的检出共用一个仓库，在哪个里提交、包括这一轮自己手建的 worktree，问哪个都查得到；写的在前，worktree 不在了问检出；不在任何仓库里的目录，如从主目录开工的话题的工作目录，不问；仓库超过 `COMMIT_DIRS` 个时当作查不了，免得把没问到的仓库里的提交说成没有），查 `delivery_commits` 里的十六进制提交号（每个 `<id>^{commit}`，每次限时 `COMMIT_CHECK_SECONDS`，不拿锁、不调模型、不懒取远端对象）；哪个仓库里都没有的记进 `change` 的 `not_found`，卡上在改动折叠下面加一行 `CHECK_ID`（“提交号对不上：写过的仓库里没有 …”，“提交号对不上”用可能卡住的橙色），展开后那个提交号后面写 `ABSENT`。不是仓库、没有 git、超时或输出读不懂时当作查不了，什么都不写；短号同时对上几个对象的不算没有。都找到时卡片 JSON 和原来一样。回带卡紧接着问同一批提交时用答案卡那次的结果（同一批目录和提交号缓存 120 秒），不再跑一次 git。

### 停止与结束

- 流式：任务卡发出时就不开流式（`build_stream_card` 的 `streaming_mode` 为 false，也没有 `streaming_config`），聊天列表的预览从一开始就是 `config.summary`，不会是“[生成中...]”。卡上每一处写都是普通的元素更新（正文 `PATCH elements/<id>` 带 `partial_element`，状态行等 `batch_update`），不用只有流式卡才收的“流式更新文本”接口（`PUT .../elements/<id>/content`，卡不在流式模式时会被拒；仓库里没有用它的地方），所以一轮跑多久、卡在不在流式都不影响正文怎么写。不用先关流式，也没有跑满 180 秒要关的那一次。Covey 写摘要经 `StreamingCard.close`（一次 `PATCH settings`，只带 `summary`；摘要和卡上已有的一样时不写，`StreamingReply.closed_summary` 发卡时就记着发出的摘要）：
  - 运行中的摘要（排队、在做、等你）由 `Cards.show_running_summary` 随阶段改。结束时 `show_outcome` 写完结局就写上结局摘要；换成替换卡的旧卡这时也写上同一个摘要（`close_replaced`，各试一次）。回答发出后 `close_streaming_reply_async` 再写一次，摘要没变就不写。
  - 旧版本发出的卡（`closed_summary` 是 `None`，可能还开着流式，飞书 10 分钟后自己关）：`Cards.leave_streaming` 在一轮跑满 180 秒（`TaskMonitor` 的 `long_after`，状态行此后每 60 秒或内容变了才写）和停止前各关一次，结束时的摘要写入顺带关掉。部署前发出的卡跑完就没有了，这一支只为部署时还在跑的任务留着。
- 停止的写卡由 `Cards.show_stopping` 做：一次 `batch_update` 改状态行并删按钮行；没有按钮行的旧卡或批量写失败时分两次写；状态行写不成时才在正文写“📌 阶段：正在停止”。点了停止以后 `TaskMonitor` 不会用“执行中”盖掉“正在停…”（`Cards.update_card_activity` 在卡片锁里看 `cancel_requested_at`）。
- 取消排队（`app/clicks/task_controls.py` 的 `close_unstarted_job`）写顶部“已停止 · 没开始就撤下了”、正文和按钮；管家还有别的事在做时正文末尾写“还有 N 件事在做。”。卡上写成了（`StreamingReply.stop_shown`）就不再另回文字；卡上已写着“正在停止”时再点停止只记日志。卡没写成时照旧回文字。
- 运行结束时 `TaskMonitor.stop` 不再写卡，worker 用 `Cards.show_outcome(…, timed=True)` 一次 `batch_update`：状态行写结局（`outcome_line`：有结果、已停止、停住了、等你，`cards/task_status.py` 的 `marked` 画成带颜色圆点的状态词）和结束时刻（`Cards._ended_line`），删按钮行，结束执行过程面板，“输出”换成结束的数字。没有按钮行时先写面板再写状态行。然后写结局摘要（见上）。群里点的停止，状态行下面另起一行灰字写谁点的和几点（`Cards._stopped_by`，“张三 · 14:05”，网页上停的是“李四 · 14:05 · 在网页上”，名字取 `core/by_line.py`：用户的名字是启动时记下的 `bot-identity.json`，群成员的是群记录里已有的名字，取不到写“群成员”）；私聊不写，状态词不动。之后 `finalize_trace` 只剩任务详情要写，然后才准备和发出结果，状态行不会空着。
- 用时是 `core/metrics.py` 的 `run_seconds`（起点 `run_start`，终点 `execution_finished`），写法 `took_text`；答案卡、回带、状态卡和 Pin 用同一个函数。
- 写成后 `StreamingReply.outcome` 记下结局，`Cards.render_stream_final` 据此让正文不重复结局；没写成时正文以结局开头。

### 追问只发答案卡

话题里的追问（`app/submission.py` 的 `quick_hold`：用户在话题串里或网页上（消息 id `web-<op_id>`）发的、话题答过至少一次（`follow_up`）、马上开工的一轮，话题自己的角色，回答单独发在串里，不是代答话题）先不发任务卡，和管家那一轮一样记 `job.card_deferred`，另记 `card_after` 秒（`COVEY_QUICK_ANSWER_SECONDS`，默认 10，0 关）。任务卡什么时候出：

- 状态行每次刷新时（`Cards.reveal`、`held_due`）：跑满 `card_after` 秒，或者执行过程有了第一步（工具调用、进展说明、子任务），当场发卡，已有的步骤随即画上（`queue_trace`）。
- 模型问问题时先发卡再问（`app/clicks/interaction.py`，`Cards.reveal_held`）。
- 结束时还没发卡的（`core/jobs.py` 的 `quick_held`）：完整、已授权的回答（`app/turns/worker.py` 的 `quick_answer`）只发答案卡，答案卡底部带“换配置”“回退”（`topic_controls`，任务卡上本来有它们）；其余结局（停住、停止、等你、没授权）先发卡，后面照常写在卡上；答案卡没发出去的也补发任务卡，写上没送达和“重新发送”（`TurnDelivery.deliver`）。
- 发出的回答仍是经 `verified_reply` 授权、存下来的那份（规则 5），任务卡仍只由 `Cards` 写（规则 3）。

### 卡片摘要与回答开头

- 话题列表显示最新一条消息的预览，任务卡的 `config.summary` 跟着任务走，话题号（没有时是 #任务号）在前、状态词紧跟（U9）：`build_stream_card` 发卡时写“T28 排队 · 标题”（`queued_summary`；任务已开始时的替换卡写“T28 在做 · 标题”，`running_summary`）；检查点阶段或原生问题变化时 `Cards.show_running_summary` 只 `PATCH settings` 的 `summary`，写“T28 在做 · 阶段”，模型的问题等回答时写“T28 等你”；`show_outcome` 写“T28 有结果 · 用时 3 分 39 秒”（`task_card_summary`：话题号加状态行的结局和用时，取消排队是“T28 已停止 · 没开始就撤下了”）；回答单独发出时 `set_lead_summary` 写同样的话；管家的卡写它自己的结局句（`Cards.say_outcome`）。`StreamingCard.close` 只在摘要变了时写它。header 发出后只有整卡 `PUT` 能改，任务卡不整卡替换。
- 结束以后按记录补写状态行（`set_record_activity`：“↪ 已回答 → #N”、超过 7 天未处理、换模型重试）时摘要跟着改成“T28 ”加这一行的第一行（`record_summary`，最多 40 字；管家的卡只写这一行），不再停在“等你”。
- 单独发出的回答也是卡片（`cards/review.py` 的 `answer_card`，摘要由 `answer_summary` 写），见[投递、重投与 outbox](architecture.md#投递重投与-outbox)。
- 回答单独发出时正文写成“**结论**”下一行开头（`TurnDelivery.delivered_note`；有管家时话题里的答案卡已发在话题串里时正文留空）。
- 回答开头跳过“## 结论”这类标题（`answer_lead` 的 `GENERIC_HEADINGS`）。

### 之前发出的卡

新 Bridge 按 `StreamingReply` 记下的元素决定怎么写，旧卡照旧能写；旧 release 的任务进程不认新字段，照旧写 `activity`、`task_figures` 等原 ID，新卡都有。

| 卡的形状 | 识别 | 怎么写 |
|---|---|---|
| 有输入/输出（当前，标题行） | `io_box` 为真 | 如上 |
| 状态块加数字格 | `dashboard` 为真、没有 `task_io` | 写数字格 `task_figures`（`figures_element`，`status_block` 里嵌套的格子由 `find_element` 按 ID 找）；状态行照旧带“已运行” |
| 状态行分两部分 | `status_rows` 为真 | `activity` 和 `activity_more` 分开写 |
| 一行状态 | `status_rows` 为假 | `activity` 写整行；`set_record_activity` 只写 `activity` |
| 正文在上方 | `dashboard` 为假 | 回答单独发出时 `Cards.lead_first` 把正文移到 `current_question` 前，“正文后”的元素改插在 `task_details` 之后（`body_anchor`） |
| 带页码框的执行过程 | 面板形状不同 | `incremental_actions` 整块换 `process_panel`；页码框点了只回已失效（`app/card_actions.py` 的 `STALE_TEXT`），不重画 |

## 卡片控制器与动作队列

启动卡、换配置等表单卡上的点击由控制器在卡片回调后台线程外处理，不经任务卡动作表：

| 控制器 | 管什么 | 按钮名或 kind | outcome |
|---|---|---|---|
| `WorkspaceManager` | 工作区管理卡、启动卡的“添加或管理工作区”、管理卡打开的目录浏览页 | `bridge_wsm_<token>:<revision>:dir-<动作>` | `workspace_manager` |
| `LaunchModelPicker` | 启动卡的模型、预算、工作模式、工作区、运行方式 | 值带 `option` | `launch_option` |
| `DirectoryPicker` | 选择其他目录和目录浏览页（`app/launch/directory_picker.py`） | `bridge_dir_<token>:<revision>:<动作>` | `directory` |
| `HarnessSwitch` | 任务卡的换配置和更换卡 | `bridge_switch_` 开头 | `harness_switch` |
| `RewindCards` | 结束任务卡的回退和回退卡（`app/launch/rewind.py`），不转给任务进程 | `bridge_rewind_` 开头 | `rewind` |

- 启动卡和换配置卡没有下拉框：清单每行是一个 `collapsible_panel`（`element_id` `set_<项>_<token 前 4 位>`：客户端按 ID 记住开合，换 ID 才能让选完的一行收起），每个选项是一个 `interactive_container`，值带 `option`，`app/clicks/card_routing.py` 把它当作事件的 `option`。每个选择都整卡重画。
- 旧卡兼容：整卡换成选项页的 `bridge_launch_page`、`bridge_switch_page`（值带 `page`）重画成那一行展开，`page` 为空即全部收起；更早的下拉框回调照旧。
- 都继承 `CardActionQueue`（`app/card_queue.py`）：各自一个有界队列，第一次点击时起 worker。队列满时丢弃这次点击并记 `busy`。
- 表单内容要变时整卡原位替换，经 `app/launch/launch.py` 的 `rebuild_launch_card`：卡锁内先登记新表单（新 token）再 PUT 整卡；只换卡面用 `app/form_cards.py` 的 `replace_form_card`。CardKit 确认后旧表单记 `replaced`（`replaced_by` 指向新表单），旧卡上点“开始任务”按新表单启动；未确认时新表单记 `unpublished`，永不启动。
- 旧卡统一回已失效：点击时读到的记录不是当前形状（两卡式或 schema 3 之前的启动卡 `app/launch/launch.py` 的 `stale_form`，加工作区选择之前的换配置卡 `cards/switch_form.py` 的 `stale_form`，一次只查一个名字时的代答设置卡 `app/proxy/proxy_panel.py` 的 `stale_view`，带翻页按钮的任务卡，已下架 Harness 的任务卡），只回一句“这张卡已失效，请重新发起。”：控制器自己调 `app/card_actions.py` 的 `tell_stale`，话题里的处理函数抛 `StaleCard`，由 `app/app.py` 的 `card_action_failed` 回这一句（不加“…未完成：”）。不改记录和卡面，`tests/golden/cards.json` 不变（[改名与兼容 · 旧话题冻结与旧卡已失效](compat.md#旧话题冻结与旧卡已失效)）。

不属于任何话题的用户卡片在话题路由之前由 `PANELS` 表处理（见下节第 3 步），kind 都在 `ACTIONS`，除欢迎卡的「发这句」外都不建任务。它们多数由机器人菜单（`app/panels/bot_menu.py`）发到用户私聊；菜单同一项再点、它的卡还是私聊里最新的顶层消息时，卡经自己的记录原地收起或展开（`MenuPanel.toggle`）。回带卡上“这一轮中途的汇报”展开后点正文（`bridge_fold_close`，`app/clicks/fold_close.py`）也在这里认领：Bridge 用发出时记下的卡（`fold-cards/`，同一张卡也在 `answer-cards/` 记着时用那份）在回执之后整卡改写，折叠换下一个 ID（`<element_id>_s<n>`）收起，不建任务。

| 卡 | kind | 处理（outcome 以处理者的名字开头，群成员点了是 `owner_only`） |
|---|---|---|
| 代答设置卡 | `bridge_proxy_*` | `ProxyPanel.click`：`proxy_panel`；旧 revision 且动作已不适用 `proxy_stale`，不是最新那张 `proxy_expired` |
| 重新发送卡 | `bridge_proxy_resend` | `ProxyResend.click`，见[重新发送卡](proxy.md#重新发送卡) |
| 已下线功能的旧按钮（敏感词脱敏的 `bridge_redaction_*`、`bridge_dashboard_rotate`、`bridge_main_redaction`、`bridge_main_topic_redaction`，独立复核；记忆的“升为全局”`bridge_memory_promote`、`bridge_memory_to_global`，旧记忆页的工作区行 `bridge_memory_workspace`，专项卡上删记忆 `bridge_project_mem_del`，早晚汇总的“你反复说的”`bridge_digest_remember`（`MEMORY_RETIRED`）；设置卡的工作区行、运行方式行、保存用途和记住的工作区 `bridge_main_workspace`、`bridge_main_topic_workspace`、`bridge_main_topic_run_mode`、`bridge_main_notes`、`bridge_main_untrust`（`WORKSPACE_KINDS`）；群聊卡和启用确认卡的 `bridge_group_*`（`GROUP_KINDS`，回 `GROUPS_RETIRED`）；整张飞书设置卡的按钮：页签 `bridge_settings_tab`、「模型」各行 `bridge_main_*`、「设备」`bridge_nodes_*`、「记忆」`bridge_memory_open`、`bridge_memory_delete`，以及整理专项卡上打开它的 `bridge_tidy_open_settings`（`SETTINGS_KINDS`，回 `SETTINGS_RETIRED`）等） | `MOVED_CARDS` 里的 kind，不在 `ACTIONS` | `card_actions` 在任何面板认领之前只回一句已下线（敏感词脱敏是“敏感词脱敏已下线，这次点击没有改任何设置。”），不改设置、不改记忆、不重画卡片（`extension_missing`）；网页旧页面改工作区那几行同样只回这一句；见[已下线的功能](legacy.md#已下线的功能) |
| 晚间汇总的“整理记忆”（`COVEY_MEMORY` 没关） | `bridge_digest_memory`（带 `run`、`op`：只有 `undo`；旧卡上的 `confirm`、`wrong` 另带 `project`、`entry`） | `Digest.claim`：`digest_memory`，值不对 `digest_memory_ignored`，旧的 `confirm`、`wrong` 回一句已下线、不改记忆（`digest_memory_retired`）；只认用户。`undo` 应答后撤销这次收起（`memory_tidy.MemoryTidy.decide`），再照汇总卡保存的样子 `patch_card` 重画 |
| 晚间汇总的“话题 worktree” | `bridge_digest_worktrees`（不带别的字段：删哪些按这张卡存下的 view 里的 `worktrees.paths`） | `Digest.claim`：只认用户，`digest_worktrees`；应答后 `worktrees_cleaned` 逐个核对还能不能删（话题结束超过一天、仍是 worktree 目录），不加 `--force` 删，分支不动，把结果写进存下的 view 再整卡重画；点过的、正在删的（10 分钟内）不再删；排着或正在删时再点（本进程记着的，或存下的 view 里 10 分钟内的 `cleaning`）回 `digest_worktrees_busy`，应答后在卡下回一句“正在清理这些 worktree……”（`CLEANING`）；没有 `message_id` 时 `digest_worktrees_ignored` |
| 手上的事 | `bridge_overview_dismiss`（带 `topics`） | `Overview.claim`：只改看板记录，应答后由 `tick` 整卡重画 |
| 不管了留下的那行灰字（手上的事、看板、早晚汇总）的「撤销」 | `bridge_overview_undismiss`（带 `taken`：{话题: 撤下时的 `at`}，早晚汇总和看板上还带 `from`） | `Overview.claim` → `Overview.undo`：只认用户；`undismiss` 把记录里 `at` 还对得上的话题放回（撤下之后又撤了一次的、问题已答或已收的，什么都不动）；应答后 `tick` 整卡重画，来源卡（`unhanded`：看板整卡按新读数重画，早晚汇总按保存的样子重画）也跟着画 |
| 答完的问题卡下的「去看板」 | `bridge_board_open` | `Digest.claim`：只认用户；有看板、点的是本聊天的卡时（`board_open`），应答后（`after_ack`）发一张新的看板卡（同菜单的「看板」，点击的 `event_id` 作键）；否则 `board_open_ignored` |
| 看板、手上的事、负责人汇报/回答/恢复卡、整理结果卡上的「找负责人 / 发消息」及提交表单、`/p` 专项直达选人卡 | `bridge_project_talk`、`bridge_project_talk_send`、`bridge_project_slash_*`（`bot_only`，带 `project_id`） | `ProjectTalk.claim`（`app/project/project_talk.py`）与 `ProjectSlash.claim`（`app/project/project_slash.py`）：只认用户且核对本聊天；点入口应答后在聊天顶层发一张直达对话表单卡或 `/p` 选人/撞名卡（均 `update_multi`、不裂入子串、路由到负责人话题）；提交后若负责人在跑则直接补充（带结束补排兜底），空闲/停住/收起/做完则以 `turn_source.OWNER`（`via="card"`）直接开新一轮，并通过 `browse-cards/` 记录在统一共享锁 `browse_card_lock`（`resource_lock("browse-card", ...)`）下 `reserve(file_card(..., shared=False))` 调 `put_card` 原卡替换（无 CardKit 映射时回退 `patch_card` 或按次幂等纯文本提示） |
| 飞书应用待补 | `covey_app_setup`、`bridge_app_setup_skip` | `AppSetup.claim`（表的最后）：`app_setup_start`、`app_setup_busy`（正在补时再点：应答后在卡下回一句“正在补齐……”，`BUSY`）、`app_setup_stale` |
| 欢迎卡（新部署只发一次，`app/panels/welcome.py`） | `bridge_welcome_try`（带 `example`，示例的序号；`bot_only`） | `Welcome.claim`：只认用户（别人点了 `owner_only`）；同一事件再投递 `duplicate`，不是发出的那张卡或序号不对 `welcome_stale`，这句已经点过 `welcome_again`；否则 `welcome_try`：锁内记下这句在发（`tried`），应答后整卡重画成「已发出」，再把这句作为一条文字消息发到私聊顶层，交给 `handle_event` 当作用户的消息处理（有管家是管家的一轮，没有是一个新话题和它的启动卡）；没发出去的这句可以再点，可能已发出的不再发 |

- 代答设置卡的慢操作在点击里只记视图，结果在后续里画。

## 卡片动作表与分发

`app/card_actions.py` 的 `ACTIONS` 是任务卡按钮 kind 和失败提示里的名称（停止、重试、补充及其状态/重新排队/撤回、暂存消息、回答及其核查/状态、执行过程、产物），另有上节的用户卡片。

- 会建任务的是 `bot_only`：只由 Bridge 处理，从不转发给任务进程。包括重试（`bridge_job_retry`）、重新排队（`bridge_steer_requeue`）、暂存消息（`bridge_note`）、旧问题卡的只发补充说明和先问一句（`bridge_question_skip`、`bridge_question_ask`：都按只写补充说明交回答）、停止自动重试（`bridge_job_retry_cancel`）、看看（`bridge_job_look`，`app/turns/stuck_check.py`：不建任务，但要由 Bridge 从外面看这一轮的任务进程，不能交给可能卡住的它）、复制诊断（`bridge_job_report`，`app/turns/diag_summary.py`：不建任务，读记录回一段诊断摘要，这一轮的任务进程可能已经不在了）。用备用模型接着做（`bridge_job_backup`，`app/turns/worker_failover.py`：普通话题自动备用开着、规则对得上时才出现在限流、额度、上游故障和安全拒答的失败卡与恢复卡上，按钮行第一个、这张卡唯一的主按钮；点了换到备用模型并按检查并继续重排这一轮）。欢迎卡的「发这句」（`bridge_welcome_try`）也是：它在话题路由之前由 `app/panels/welcome.py` 认领，示例作为用户的消息进入私聊，开管家的一轮或一个新话题。
- 卡片事件只有一个消费后台线程，它把点击交给 `app/card_lanes.py` 的分道：同一话题按到达顺序逐个处理，跨话题并行，不在话题里的卡片各占一道。
- 处理器返回即点击已回执（`card action` 那行的 `elapsed_ms`）。`after_ack` 留下的慢活在本话题的后续道里按序执行（记 `card follow-up`），下一次点击不等它，失败按这次点击的口径回复。不在分道里（文字回答、任务进程、测试）时 `after_ack` 当场执行。停止服务时只跑后续道，`drain` 等已开始的做完或超时。
- 飞书的卡片回调 3 秒内要应答，所以点击里只做决定和改被点的卡，发新卡、发通知都放进后续。例如开始任务的任务卡（`Submission.release_waiting`；回执在另一条后续道同时写，`after_ack(beside=True)`），重新排队执行（锁内记 `requeue_state=submitting`，后续未完时再点回复“正在重新排队”），开新话题（同一事件重投用同一 token 只开一次）。任务卡总在 `enqueue_reply_job` 之前发出，任务不会在卡片出现前开始。
  - 停止专项、停住卡的“停”：点击里在记录锁内改状态（`projects.set_state`、`project_loop.answer_pause`），逐个停任务和回话在后续（`app/project/project_clicks.py` 的 `stopped_project`）；不要专项：点击里只把记录转成取消（`turn_back`，`project_end.end(away=False)`，同一次写入记下撤销要用的 `undo`），收问题卡、停负责人的任务、话题变回普通话题、搬消息和回话在后续（`downgrade`）；降级后卡上的撤销（`bridge_project_undo`）也是点击里只改记录（`projects.revive`：回到停住），补回话题的专项字段、改回消息路由和回话在后续（`restore`）；专项资料库的删除（`bridge_project_lib_del`）分两步，点击里只改记录的 `lib_confirm`（问或取消），点确认删除才删（删除在点击里，回话在后续）。专项卡由 `ProjectCards.tick` 跟着记录重画。专项卡上的回话（`project_clicks.say`）都在后续。
  - Bridge 自己处理的“补充”（排队中的任务、派发卡）和专项卡的「发消息」（`bridge_project_steer`，负责人空闲或运行中都发顶层直达对话表单卡，不裂子串）、暂存消息“当反馈发出”有几组题时发的选择卡，都在后续发；排队/派发任务在后续时已结束的，按点击的口径回“任务 #N 已结束，不能补充……”，不发表单。
  - 问题卡“提交反馈”、暂存消息“当反馈发出”：问题所在任务的任务进程还活着（`runner_ipc.answer_runner`）时，交给它并等它确认（`forward_answer`，最长 `ANSWER_TIMEOUT`）放在后续；没有任务进程时照旧在点击里交。
  - 开始任务：点的那张启动卡还在等换模型发布（`config_pending`）时，点击立即应答，等发布（最长 `SWITCH_WAIT`）再按换出来的那张启动的事放进后续（`launch_submit.switch_pending`）。
  - 带 `job_id` 的点击在应答前要读那个任务的记录（`job_route`、`forward_card_action`）：用 `JsonDirectoryStore.lookup` 按内存里的索引找到文件名、只重读那一个文件，不做一分钟一次的 `jobs/` 列目录（网络盘上 4–6 秒）；索引里没有时才和以前一样查。
  - 任务卡、恢复卡上的“看原因”“拆小再试”排上后，那一行按钮原地换成一行灰字“↪ 已开一轮只读排查 · 任务 #13 · 14:05”（`Submission.show_follow_up`，同回带停住卡的写法）；话题里已经有过同一步的那一轮时不再排，回一句“这一轮已经看过原因（任务 #N），不再重开……”。
- 开始任务点击之后、后续之前在话题里发的消息，`submit_topic_job` 先放出还在 `waiting_workspace` 的消息再排自己；这时重启的，由 `release_started_launches` 放出。

`app/clicks/card_routing.py` 的 `handle_card_action_event` 对每次点击在 `bridge.log` 记一行 `card action`（格式见[飞书客户端验收](testing.md#飞书客户端验收)）。分发顺序和 outcome：

1. 操作者不是用户，聊天也不是已激活的群（`Access.allows`，见[谁被服务](architecture.md#谁被服务)）：`not_owner`。
2. `app/unified.py` 的 `EARLY` 表按事件依次认领（每个控制器的 `claim(ctx, event, raw, owner)` 返回 outcome，不是自己的点击返回 None）：启用的扩展的功能对象（`claim`，`core/extensions.py`）、`workspace_manager`、`launch_option`、`directory`、`harness_switch`、`rewind`。群成员点工作区管理或目录选择是 `owner_only`：控制器在卡上提示“仅机器人的使用者可以…”。
3. `action_value` 解析不了：`bad_value`；不是启动表单提交、kind 又不在 `ACTIONS`：`retired`（旧菜单卡在此丢弃；飞书设置卡这类已下线的卡先按 `MOVED_CARDS` 回一句）；再由 `PANELS` 表按 `action_value` 依次认领（上节的用户卡片），都不经话题路由；卡片消息不在话题别名里且查不到：`unknown_message`。
4. 话题绑定的 Harness 已下架：`retired_harness`。
5. 按钮 `topic_id` 与卡片所在话题不同：`other_topic`。带 `job_id` 的按钮交给该任务记录的 Harness（换过模型的话题，旧任务的执行过程和产物仍由原 Harness 处理）；它在最近一次换配置之前、kind 又会建任务：`stale_job`；按钮的 `harness_id`/`binding_revision` 与当前绑定不一致：`stale_route`；两者都回复一句说明。
6. 任务进程活着且不是 Bridge 自己处理的点击：`forwarded`（`app/runner_ipc.py` 的 `forward_card_action`）。
7. 其余交 `BridgeApp.handle_card_action_event`，按 `ACTIONS` 的 `handler` 分派：`handled`。处理器抛 `ValueError` 回复“<名称>未完成：<原因>”，其他异常回复暂未完成，outcome 仍是 `handled`；只有前 6 步抛异常才是 `error`。

### 已下线的按钮

下线的按钮留在 `ACTIONS` 里（`bot_only`，`handler` 是 `controls.retired_action`），旧卡上点了由 `app/clicks/task_controls.py` 的 `TaskControls.retired_action` 在话题里回 `RETIRED_TEXT` 里的一句，别的什么都不做：

| kind | 原按钮 | 回复 |
|---|---|---|
| `bridge_fork` | 💬 侧聊、🔀 分叉 | 要从这个话题分出新话题，在私聊里跟管家说 |
| `bridge_compact` | 压缩上下文 | 会话快到模型窗口时，Claude Code 会自己压缩 |
| `bridge_turn_export` | 📥 下载请求与结果 | 下载请求与结果已下线，这次点击没有打包任何东西 |
| `bridge_revisit_hint` | 答案卡下的「让 Covey 30 分钟后回看」 | 已下线，没有设回看：想让它过一会儿回来看，在这个话题里直接跟 Covey 说（检查点里的 `revisit` 不动） |
| `bridge_project_triage_wrong`、`bridge_project_triage_fix` | 专项卡“分流记录”里的「不对」和它的表单「提交纠正」 | 已下线，没有改任何东西：要纠正负责人替你答的，到那个专项话题里直接说 |

看板上的四个小按钮不走这条（看板的卡不属于任何话题，它们在 `ACTIONS` 里没有 `handler`，和看板的别的 kind 一样）：`bridge_board_seen`（记为看过）、`bridge_board_revisit_cancel`（取消到点回来看）、`bridge_board_project_go`（继续专项）、`bridge_board_recover`（检查并继续）仍由 `Digest.claim` 认领（`cards/board.py` 的 `RETIRED_KINDS`），只认用户，应答后（`after_ack`）回 `RETIRED_TEXT` 里的一句并按新样子重画看板，什么都不做（`board_retired`）：看过点进话题即可，取消到点回来看和检查并继续到话题或任务卡上做，专项的「继续」在专项卡上。

## 卡片的客户端限制

- 不要单独替换表单里的一个组件，表单内容要变时整卡替换（来由）。
- 同一张卡上兄弟元素刷新时，客户端可能清掉表单里没提交的输入，所以实时问题的表单发在独立问题卡上。
- 卡片在确认框打开时重画，“确定”不会到达机器人，所以会重画的卡上的按钮不用 `confirm`。
- 带按钮的话题行（`cards/ui.py` 的 `topic_row`、`beside`，看板、手上的事、早晚汇总）：外层 `column_set` 的 `flex_mode` 是 `stretch`，文字列 `weighted`、按钮列 `auto`；电脑上按钮在右，窄屏（侧栏约 300px、手机）飞书把两列按顺序各占一整行，按钮换到文字下面，文字列占满宽度。没有按钮的行不变（`none`）。窄屏的阈值只有真机能证明。
- 一组按钮最多露 3 个有框的，其余降成文字按钮（`type: text`），行用 `flex_mode: flow`、列 `auto`（宽度随字，窄屏折行，不用等宽的 `weighted` 列：300px 宽四个等宽列会伸出卡边）：专项卡（`pj_btns`、`pj_btns_more`）、恢复卡（`cards/recovery.py` 的 `result_actions`，复制诊断总是文字按钮）。按钮的 kind 和回调值不因样子而变。
- 说话人卡、任务卡、状态卡、恢复卡、补充/直达表单、代答重发卡、`/p` 结果卡等无 `header` 的卡片 2.0 结构，改由正文首行的头像行或标题行呈现身份与状态；这类无页头 2.0 卡片不兼容 `<7.20` 旧版飞书客户端（见 [UI 规范 U2、U3、U45](ui.md#13-拍板记录)）。
- 这些只有真实客户端能证明：改卡片表单或回调时按[飞书客户端验收](testing.md#飞书客户端验收)验证，卡片 JSON 有变化时在发布记录里标“客户端待验”。
- `tests/golden/cards.json`（`test_card_golden`，各种卡片的固定样本）只要有 diff，就是卡片 JSON 变了，按上一条做客户端验收；失败信息列出变了的样本和第一处不同的位置。它只覆盖固定的样本：没有 diff 不等于卡片没变，改了哪个构造函数还要自己看那张卡；样本没画到的分支（新卡片、新状态、新按钮）先补样本。

## 添加一个卡片按钮

1. `ACTIONS` 加 kind（`bridge_` 前缀）、名称和认领它的组件方法（`handler`，如 `"controls.stop_action"`：`BridgeApp.handle_card_action_event` 按它分派，没有 kind 的启动表单提交和认领不了的点击再走启动表单、旧卡片提示）；会建新任务的设 `bot_only=True`。话题路由之前就由 Bridge 处理的用户卡片不写 `handler`，在 `app/unified.py` 的 `EARLY` 或 `PANELS` 里登记控制器。
2. 按钮 `value` 带 `kind` 和 `topic_id`（拒绝跨话题点击），与任务有关的带 `job_id`，与问题有关的带 `token`。按钮用 `cards/elements.py` 的 `topic_button`、`button_row`。
3. 处理器收 `(ctx, event)`，认领返回 `True`，拒绝抛 `ValueError`；不要自己重发或换键重试。运行中任务的点击在任务进程里执行，只能改本任务的卡和记录；要新任务时用 `Questions.enqueue_continuation` 请 Bridge 入队，或设 `bot_only`。慢活放进 `after_ack`。
4. 仍在跑的旧 release 任务进程把新 kind 按 `retired` 丢弃，它们结束后新按钮才生效。
5. 测试：`test_structure` 要求包里所有 `"kind": "bridge_…"` 字面量都在表里，且除话题路由之前处理的 kind 外每个都有恰好一个组件方法（`handler`）；每个 kind 和按钮名前缀恰好有一个认领者（`EARLY`/`PANELS` 里的控制器或 `handler`），包里 `bridge_…_` 形式的前缀字面量都要列进 `FORM_PREFIXES`，`BOT_ONLY` 写死在 `tests/test_cards.py`；再写处理器单元测试，补 `test_card_golden` 样本，并做客户端点击验收。
6. 元素 ID 须匹配 `^[A-Za-z][A-Za-z0-9_]{0,19}$` 且卡内不重复，一个不合规整卡被拒（300301）。`tests/test_cards.py` 的 `sample_cards()` 构建并校验每种卡片和面板；新卡片或面板在那里加样本。
7. 下线按钮时 kind 不删：改 `handler` 为 `controls.retired_action`，在 `RETIRED_TEXT` 写一句替代办法（规则 10：已发卡片的 kind 不崩溃、不悄悄开工）。

## 卡片发不出去时

- 任务卡首次创建被 CardKit 拒绝时，`StreamingCard.create` 去掉可选按钮只留“停止”重建一次，其他元素与完整卡相同；仍失败时在话题里说明（[任务卡没出来](reference.md#任务卡没出来)），日志记 `task card missing`。
- 飞书接口失败都记一行 `delivery failed`（类别、错误码、操作、是否可重试、次数和截断的说明），不记请求内容。
- 写卡出口预检（`core/card_limits.py` 的 `check`，`feishu/messenger.py` 的 `refused`）：`patch_card`、`create_card`、`put_card`、`write_card` 以及带卡片体的 `send_message` 发出前都量一次。超过飞书硬上限的不发请求（`send_message` 在 Markdown 模式下预检命中 `refused(..., step="message", message=True)` 时记录日志并自动回退为普通 Markdown 文本，其余写卡直接返回 `Failure`，错误码 300305 / 200860，`reason` 照常说清），日志记 `card refused before sending`：任何卡超过 200 个带 tag 的节点；卡片消息（IM 发卡/改卡）的 JSON 超过 30 KB。CardKit 的卡不按字节拦（它按渲染大小拒收，任务卡正文最多 28,000 字），只在渲染估算超过 `CARD_COST_BUDGET` 时记日志。超过目标值（195 个节点、29 KB）但没到硬上限的只记 `card over its target`（每种写法每分钟最多一行），不拦。IM 改卡（`patch_or_tell`）、CardKit 整卡替换（`publish_card`）与面板局部写卡（`app/turns/record_cards.py` 的 `update_record_panel`）返回 `230031`（`CARD_EXPIRED`）时，都会经 `not_updated_text` 在原卡下提示“卡片已超过 14 天无法更新（230031）。请前往网页工作台查看或重新打开新卡操作。”（`publish_card` 设 `update_only=True` 及 `update_record_panel` 同步抛出同说明的 `ValueError`；`app/artifacts.py` 捕获该过期异常后不再重复或矛盾补发）。
- 改卡失败（`Messenger.patch_or_tell`）：整卡替换没成时在这张卡下面回一行，写清哪张卡没更新（确定没发出的写“没更新”，可能已生效的写“可能没更新”）和原因（`transport.reason`），同一张卡只说一次（进程内记着、发送键按卡固定），这一行自己不再触发改卡提示。改卡的结果不许丢：`tests/test_structure.py` 的 `CardWriteTest`（门禁 G3）拦裸调用或赋给 `_` 的 `.patch_card(` / `.put_card(`。
- 卡片大小：CardKit 拒绝过大的卡（`200860 card over max size`），按渲染后的行、段落、行内标记和表格单元格算，不按字节：几千行短行会被拒，几万字的一段中文不会。`card_cost` 按字节加每行、每个标记、每个单元格的开销估算，实测的拒绝点都在 358,000 以上。
- 正文只用整卡预算 `CARD_COST_BUDGET`（300,000）减去其他元素（`StreamingReply.others`，加、改、删元素时随时更新）后剩下的部分，截在行尾并注明已截断（`truncate_card_content`）。截断后 `StreamingReply.cut` 为真，结果另以文件或分段消息完整发出。
- 执行过程面板自己也有上限，三样都算：JSON 24 KB（`core/trace.py` 的 `TRACE_BYTES`）、115 个节点（`cards/trace_view.py` 的 `TRACE_ELEMENTS`，外壳的 9 个在内：两层列、折叠面板和它的标题与箭头、数字行，另留一个余量）、大小 150,000（`TRACE_COST`）。很多很短的步骤（一个字的进展说明夹着一条条命令）字节不多，按上面的算法却很大：以前 23 KB 的面板要占掉整卡 300,000 里的 211,000，正文只剩三分之一。超了先把最早的几段操作收成计数，再把最早的记录收进“更早的 N 条记录”。正文先写得很长、面板后来才长时（Claude 回复以后后台任务还在跑），面板只用正文和其他部分剩下的（`app/clicks/task_card.py` 的 `panel_room`，至少 20,000），整卡仍在预算内。
- 任务卡上的问题和执行过程面板共用整卡 200 个节点：`StreamingReply.nodes` 记各部分的节点数，面板按卡上剩下的节点收（`panel_nodes`，最少 30），问题放不下时不上任务卡（`Cards.set_task_element` 返回 False），照旧改发单独的问题卡。旧卡没有 `nodes`，行为不变。
- 正文仍被 200860 拒绝时立刻缩短重写，不计入“连续三次失败停用卡片”；缩到 `MIN_BODY_COST` 仍被拒，说明是卡上其他部分太大，按普通失败计。
- 卡片因连续三次写入失败停用（`failed_off`）后，运行结束时 `Cards.show_outcome` 再试一次结束时的写入（结局、摘要、结果），卡不会停在“执行中”；写摘要（`StreamingCard.close`）对这样停用的卡照样写一次。已关闭的卡不再写；换成替换卡的旧卡只在结束时写上结局摘要（`close_replaced`），别的不再写。
