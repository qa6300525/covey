# 管家的实现细节

这篇是[管家](butler.md)的下半篇：butler.md 讲管家是什么、由哪几块组成、一轮怎么走，这里放改代码时才要查的细节，如放置表的每一格、工具通道的协议、各功能的记录格式和刷新方式。各节标题和 butler.md 对应，先读 butler.md 的那一节再来这里。

## Traits 表

管家和话题的不同都在 `core/butler.py` 的 `Traits` 表里（见 butler.md [和话题的不同](butler.md#和话题的不同)）。`BUTLER` 一行的取值和读者：

| 字段 | `BUTLER` | 读者 |
| --- | --- | --- |
| `switch_config`、`rewind` | 否：没有换配置、回退 | `app/launch/switch_handoff.py` |
| `card_target` | 否：卡片点击不能指向它 | `Topics.target` |
| `numbered` | 否：不占 T 号 | `topic_number` |
| `top_level` | 是：引用回复每条消息 | `Butler.configure` |
| `listed` | 否：不进看板和手上的事 | `core/board_read.py` |
| `own_turn` | 是：每轮带规则、快照、工具，按阈值压缩 | `butler_turn` |
| `answers_in_place` | 是：回答可写在任务卡上 | `app/butler/butler_reply.py` |
| `lists_supplements` | 是：补充没有回执卡，停止或被拒时卡上列出 | `app/butler/butler_reply.py`、`app/steer/steering.py` |
| `hold_seconds` | 30：没文字的消息等用户的话 | `Butler.hold_for` |
| `slim_card` | 是：分档任务卡 | `build_stream_card` |
| `wording` | 卡上“本话题”换成管家的说法 | `worded` |
| `relays`、`has_thread` | 否（话题是）：回带到顶层、有话题串 | `app/butler/relay_targets.py`、`app/panels/pins.py` |
| `linkify_body` | 是：正文里的 T 号做成链接 | `app/topic_links.py` |

`BUTLER_OFF` 的会话字段取话题的值。

## 路由的细节

- **补充**：有任务没结束时，新消息用 `deliver_steer` 并进最新一轮，不发回执卡（开了[同时做几件事](butler.md#同时做几件事)时，并进哪件在做的事由分流定）。可能已送达的不重发（规则 6），在用户消息下说一句；卡上已列出的不再各说（`TurnDelivery.listed`）。
- **收尾时发来的消息**：确定这一轮没读到的补充（held 后被拒，或已发出但 Claude 到结束都没报告读取），自动排成管家的新一轮，和用户刚发一条新消息一样：同一个 message_id 作为这一轮的请求，放置、表情和回答都落在它上面，不说 `SUPPLEMENT_LOST`。不确定的、用户停止的一轮照旧说一句；排队出错的不再排，说一句 `SUPPLEMENT_UNCERTAIN`。做法（`requeue`、`requeue_auto`、任务进程退出时和 Bridge 重启后的补排）见[架构 · 补充投递](architecture.md#补充投递)。
- **等用户的话**：转发框里的留言会在转发后一两秒单独发来。没有任务时，没有自己文字的消息（`bare_message`：卡片、合并转发、图片、文件、只有链接）照常入队，但 `start_held_until` 设成 30 秒后（`HOLD_SECONDS`）。这期间用户的文字经 `merge_before_start` 并进请求并立即放行，写进 `asked_text`；若收到 `/p` 指令则经 `claim_pending_bare`（在 `execution_lock` 下复查 `execution_started`）认领并取消管家待发任务（在锁外把它的记录改成 cancelled、注销并删掉 `queued/` 里的副本、摘排队表情：只打取消标记的话，下次重启会把它当排队任务在管家这边再跑一遍），直接交给对应专项负责人；到点没等到就直接交给管家开工（不再弹选人卡，也不顺延；历史上已发出的旧选人卡点击仍经旧回调安全结算）。这个时间不存盘。

## 管家规则什么时候生效

`butler_message` 每一轮都重新拼规则，放在这一轮用户消息的开头，续接的会话也一样。所以服务带着变量重新注册之后，管家的下一个聊天轮就用新规则。已经在跑的那一轮用旧规则；续接的会话里以前各轮的消息开头还带着旧规则的原文，压缩之前模型会同时看到新旧两条，以最近一轮的为准。想立刻干净，让管家压缩一次或换新会话。

`topic_start` 的工具说明里同样的话也换了（`core/butler_tool_specs.py` 的 `START_BUTLER`；`core/butler.py` 的 `mcp_config` 把 `COVEY_BUTLER_RULES` 一并交给 MCP 子进程）。设成 `0` 时规则和提示词回到只读的自己做完那一版的原文（`tests/test_butler_rules.py`、`tests/golden/butler_prompt.txt`）。

## 同时做几件事的细节

- **新的一句去哪**：管家没有在做的事时，和没开一样。有在做的事时，先按规则判断（引用了哪件事的卡或消息就给哪件；转发、图片、文件、只有链接的消息之后 30 秒内的文字并进那条消息去的那件事），规则判不出时问小模型（`COVEY_TRACK_JUDGE_*`，默认硬上限 3 秒，超时按新开一件）：并进某件在做的事（作为补充，那件在等你回答时就是回答）、另起一件、或停止。Bridge 替你起的那一轮（话题转交管家的“↪ T12 转给管家”）只收引用了它的话：没引用的不按图片、改口词并进它，小模型也看不到它，只剩它在做时直接另起一件、不问小模型。
- **路由之后才到的那一轮**：分流按消息到的那一刻在做的事定；附件下载完、真正提交前别的线程刚排上的一轮（转交、作答续接、网页的话），不当这条消息的去处：路由时什么都没在做的，这条另起一件；路由选的空路被它占了的，换一路。
- **停止**：说“停”“别做了”这类话停掉对应的那件，不建任务、不进模型。回复末尾写“还有 k 件事在做。”；已经有任务卡的写在卡的结尾。被用户停掉的那件不再发答案。
- **答案卡上的一行**：管家一轮开始时（`butler_turn` 的 `note_alongside`），家族别的槽里还有排队、在跑的任务，就把它们的编号和请求前 24 字记在任务和任务记录的 `parallel_with`；答案卡的“你问”块带上（`app/turns/answer_cards.py` 的 `asked`），头像行下面画一行“同时在做：#8772「…」”（`cards/ui.py` 的 `alongside_line`，一张卡、分页的第一张、文件后的那张都有），点名两件、多的写“等 N 件”。
- **表情**：排在忙的那一路后面的消息挂“排队中”，另在它下面回一行“排在 #N「…」后面”（`butler_tracks.behind_of` 取那一路最新的在做的事），开跑时表情换成 OnIt、不再补话；并进成功的消息挂“并进”，用户引用它说“单独答”时摘掉、另起一件。
- **别的几路答了什么**：每一路是分叉，它答了什么不在管家自己的会话里；管家的下一轮开头多一块“另外几件事这段时间答了什么”（12 小时内、最多 8 条，每条后面是那一轮的编号，`topic_read` 的 topic 写“管家”、job 写编号读全文），新开的那一路也带上，所以管家记得住；分叉不了、从新会话开始的那一路（Antigravity、DeepSeek Harness）连管家已经读过的也带上，它的会话里没有这些。账本保留 7 天。
- **答完留 30 分钟**：一路好好答完（`done`），会话指针不清，记下结束时间（`track-held.json`）；30 分钟内引用这一路的答案（或你自己发给它的那句）追问，回到这一路接着它原来的会话；新的事先用别的空路，空路只剩留着的时才用留得最久的那一路（清掉它的会话）。失败、停止、中断的一轮照旧清掉；过了 30 分钟，这一路下一轮开始时清掉会话、重新分叉。

底座（槽、分叉点、家族谓词）和运行时（分流规则、问小模型、选槽、账本、表情和停止的做法）见[架构 · 管家同时做几件事](architecture.md#管家同时做几件事)。

## 提问不开串的细节

`placement.quiet` 除了格子的 `Row.quiet`，还要求消息是用户自己的（飞书消息 `om_` 开头、网页上说的 `web-`）、回答问题后的续接一轮（`CONTINUATION`）或负责人的唤醒轮（`lead-`）；`task_card` 是 NONE 的格子（`area` × `lead`）不看消息 id，每一轮都算（管家 `project_send` 转来的 `main-`、重新排队的补充、重试都在内）。管家自己话题里由它的工具排的轮（`main-`）不算。

- **入队**：`app/submission.py` 设 `job.card_deferred`，不发卡；用户那条消息加表情 OnIt（`app/butler_reactions.py`，`Messenger.react`）。
- **卡什么时候出**：跑过 `CARD_AFTER`（90 秒）还没结束，任务进程发卡（`Cards.reveal`），进用户那句话的话题串，第一行是管家的头像行（`cards/streaming.py` 的 `speaker_head`）。只试一次。负责人的轮从不发（`task_card` 是 NONE，`placement.cardless`）。
- **结束表情**（`butler_reply.react_end`）：DONE（自己答的）、Get（交给话题）、CrossMark（失败、被拒）；停止和等回答只去掉 OnIt。失败只记日志。
- **说话人**：聊天区每条顶层的答案、结论、问题卡副本和通知，“你问”块的第一行用一句话写谁对你哪句话做了什么（`core/board_read.py` 的 `speaker_of`，词表 `core/look.py` 的 `SPEAKERS`，句子 `cards/answer_card.py` 的 `SAYS`）：“**管家** 答复你 12:31 的问题 ›”，话题回带按结果写“**T12 标题** 做完了你 09:12 交代的事”“……要你定”“……时停了”，下一行是「你的原话」；负责人自己醒来的一轮写“**专项「名」· 负责人** 主动来汇报 · 09:40”。派发卡按任务状态写“在办你…交代的事”“做完了…”“…要你定”“…时停了”；专项话题的问题卡副本不引原话，只写“**T15 标题** 办负责人派的事，要你定”。
- **回复交给谁**：引用话题的回带交给那个话题，引用负责人的回答或专项卡交给负责人，引用管家的回答交给管家；引用手上的事或早晚汇总卡（Bridge 自己发的）也交给管家，不在它上面开新话题（`Butler.app_for`）。
- **答案**：聊天区新消息，带“你问”块。只做了交接的一轮（`handed_quietly`）不发答案，Get 就是回执；转给了已有话题（topic_send）的，再在用户那条消息下回一个小卡（`cards/answer_card.py` 的 `hook_card`）：每个话题一行“→ T12「标题」 ›”，点了打开那个话题串、定位到转入的那条。它是引用用户消息的顶层回复，不开串；只挂一个话题时，引用这张小卡说话进那个话题。新开或分叉的话题串本来就挂在用户那条消息下面，不列。
- **没卡时的失败**：发一条带“你问”的短消息（`app/butler/quiet_delivery.py` 的 `top_notice`），被拒或停止时列出收下的补充；答案没发出去时另发一条带按钮的（`undelivered_notice`）。
- **问题卡**：还没有卡时，问题卡本身作为聊天区新消息发出（`QuestionDisplay.ask_block_for`）。要用户定的事，`AREA_OPENING` 的第三条要求管家写进检查点的 `requires_user`、`question` 和 `questions`，不只在回复末尾问一句。管家和负责人的问题也进“等你”：手上的事、看板和早晚汇总由 `core/board_read.py` 的 `waits` 一并读进来，这一行写说话人（“管家”、“专项「名」· 负责人”），不写 T 号。
- **重试、续跑、续接**：原来没卡的同样延后发卡，表情落在用户原来的消息上（`placement.owner_message`）；回答问题后的续接一轮不加表情（`placement.marked` 只认 `om_`）。负责人的轮即使旧版本给它发过卡，重试也不再出卡（`TaskControls.requeue` 看 `placement.cardless`），旧卡换成恢复卡写“已重新入队”。

## 一次请求一张卡的细节

- **状态行**（`outcome_words`，`Cards.say_outcome`）：“✅ 已答：开头”“↪ 开了 T14「标题」”“↪ 交给 T12 接着做”“↪ 补充给 T14（它正在跑）”“↪ 分叉出 T15「标题」”“↪ 拆成 2 件”。
- **停止和被拒**：卡上列出收下的补充，说明不会自动重发；官方拒绝时写在 `app/turns/policy_guard.py` 重画的恢复卡上。
- **分档卡**（`slim_card`）：没有标题栏，第一行是说话人的头像行（`cards/streaming.py` 的 `speaker_head`：头像和“管家”，不是链接、不写灰字，卡在用户那句话的话题串里；说话人和头像在卡建出来时由 `Cards.speaker_facts` 取，记在任务的 `card_speaker`，替换卡照用），然后是正文、一行状态（`cards/task_status.py` 的 `slim_status_markdown`），其余折进默认收起的“详情”；样子见[卡片](cards.md)。之前发出的卡没有头像行，照旧。

## 会话的细节

- **回复位置**：`Butler.configure` 在 `build_context` 里（Bridge 和任务进程都走）给 `feishu/message_request.py` 的 `reply_in_thread` 设判断：对管家消息的回复进那条消息的话题串。开话题就用这个串。
- **说法**：`worded` 按 `WORDING` 改 Bridge 自己写的文字（“本话题” → “私聊里”），模型的回答和用户原话不动。
- **快照**：存到 `topics/<id>/main-snapshot.json`，下一轮只列变了的行；新会话、压缩过、上一轮没正常结束时带全量。检查点有 `steps` 时写第几步和本步用时。看板撤下的话题不进前三组。
- **MCP 配置**：不改 `runs/` 协议。`butler_turn` 算出 `mcp_config(...)` 放进 `ctx.options["mcp_config"]`；`backends/claude/runtime.py` 据此加 `--mcp-config`、`--allowedTools mcp__bridge`，并设 `ENABLE_TOOL_SEARCH=false`，让工具随会话加载（否则模型会发出不带参数的调用）。不加 `--strict-mcp-config`。所有后端都不走系统级，规则和原则都在 `RunRequest.prompt` 里。
- **压缩**：`/compact` 带 `COMPACT_INSTRUCTIONS`：摘要约 2000 token 以内，只留快照里没有的待办、未决问题和偏好（话题列表每轮快照都给，不再既要逐个列又要丢掉）。话题没有自动阈值，靠 CLI 自己在窗口将满时压缩；只在普通话题接着做的那一轮，上一轮结束时的上下文已到后端报告的窗口的 60%、且离窗口不到 30 万 token 时（20 万、25.8 万的窗口仍是 60%，1M 窗口从 70 万起），往消息里加一行：写出上一轮用了多少（如“82.7 万 / 100 万”）、系统会自动压缩、会话照常接着用，先把检查点的 completed 和 next_step 更新到最新，接着完成当前任务（`app/prompts.py` 的 `context_high`；只说该做什么，不再列停下、提前收尾这些不该做的，免得反倒提醒了它）。原来那句“上下文快满了”曾让话题在 82.7 万 / 100 万时提前交班、在回复里说上下文满了，其实会话还能接着用。管家有空闲压缩，专项负责人和普通话题一样交由各 CLI 原生压缩但不用话题检查点，都不加；不知道窗口多大的不加。
- **空闲压缩**（`app/butler/idle_compaction.py`）：任务进程退出后等 `IDLE_SECONDS`（90 秒；后端有 `compact_idle_seconds` 时用它的，Antigravity 是 180 秒，见下）；那时这一轮是 `done`、话题里没有任务、请求没标 `failed`，就起一个只压缩的任务进程（`covey_runner.py --compact-only`），标记写在 `<state>/main-thread/compacting/<话题>/`，不建任务、不出卡。成了写 `compacted.json`，没成标 `failed`、下一轮开头先压。压缩中用户发来新消息时，新一轮停掉它、放回请求。上下文到阈值 `FALLBACK`（1.5）倍的、`failed` 的，在下一轮开头压缩。Bridge 启动时清理遗留标记。
- **Antigravity 的压缩时机**：agy 服务端的提示词缓存在 Neon High 上约 5 分钟（隔 180 秒命中、330 秒不中），Neon XHigh 不到 1 分钟。等 180 秒（`backends/agy/compaction.py` 的 `COMPACT_IDLE_SECONDS`）是按一位用户 3.4 天 186 轮管家的真实间隔回放定的：约三成追问在 3 分钟内，先让它们走、不压；其余的在缓存还热时压，压缩请求读上一轮的提示词只按缓存计。所以压缩进程带着这一轮的 Bridge 工具（`compact_with_tools`，`app/butler/compact_runner.py` 给它 `mcp_config`），请求开头和上一轮一样。压缩用不带说明的 `/compact`：说明文字 agy 会在压完后当一条消息让模型回答，`COMPACT_INSTRUCTIONS` 不用。
- **已下线的前台话题**：`main-thread.json` 的 `desk_topics` 读到 `true` 也按 `false`；以前开的前台话题由 `core/migrate.py` 的 `desk-retire` 冻结（topic.json 加 `retired: "desk"`），引用它旧卡的消息交给管家，旧卡上的按钮只回一句 `RETIRED_TEXT`。

## 放置表

`core/placement.py`：布局 × 角色 → 格子 `Row`。调用处只读格子；只有这一轮知道的事（开没开话题、多快、是不是用户自己停的）留在调用处。

- **布局**（`layout()`）：管家开着是 `area`（话题挂在提问下面），否则 `topics`。
- **角色**（`ROLES`）：`butler`（`BUTLER`、`BUTLER_OFF`）、`topic`；专项开着时再有 `lead`（`LEAD`、`LEAD_OFF`）和 `project_member`（读 `topic.json` 的 `project.role`），见[架构 · 专项](architecture.md#专项)；不论布局，`topic.json` 写着 `answer_only` 的话题是 `answer_only`（[直答话题](usage.md#直答话题)，先于专项的角色读）。
- **位置**：`TOP` 聊天区新消息、不引用任何卡；`THREAD` 上下文的回复目标（话题串）；`NONE` 不发。
- `plan(state_dir, of)` 返回 `Placement`（`traits`、`layout`、`role`、`row`）。

| 格子 | `reply_top_level` | `answer` | `answer_on_card` | `conclusion` / `stop` | `question_copy` | `ask_block` | `status_card` | `answer_head` | `quiet` | `task_card` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `area` × `butler` | 否 | TOP | `ROUTES` | NONE | TOP | 是 | 否 | 否 | 是 | THREAD |
| `area` × `topic` | 按 `Traits` | THREAD | 无 | TOP | TOP | 是 | 否 | 是 | 否 | THREAD |
| `area` × `lead`（专项） | 否 | TOP | 无 | NONE | NONE | 是 | 否 | 否 | 是 | NONE |
| `area` × `project_member`（专项） | 按 `Traits` | THREAD | 无 | NONE | TOP | 是 | 否 | 是 | 否 | THREAD |
| 任意布局 × `answer_only`（直答话题） | 否 | THREAD | 无 | NONE | NONE | 否 | 否 | 否 | 是 | NONE |
| `topics` × 任意 | 否 | THREAD | 无 | NONE | NONE | 否 | 是 | 否 | 否 | THREAD |

专项负责人的**每一轮都不出任务卡**（`area` × `lead` 的 `task_card` 是 NONE，用户定的）：唤醒轮（消息 id 以 `lead-` 开头，`core/projects.py` 的 `is_wake`）、用户引用专项卡或负责人的回答说的（`om_`）、网页上对负责人说的（`web-`）、管家 `project_send` 转来的（`main-`）、回答问题后的续接和它们的重试，都算安静轮，跑多久都不发卡（`Cards.reveal` 不发），负责人在做什么看专项卡的“负责人”一行。只有用户自己的飞书消息有表情（`marked` 只认 `om_`）。唤醒轮的已授权回复默认不发（`TurnDelivery.silent`），除非负责人在这一轮里记了一条按风格该报的 `report` 进展，或这一轮派了活、停了话题、替用户答了或转交了问题（专项记录的 `acted`）；其余的轮，结论是顶层一条新消息，带说话人“专项「名」· 负责人”。没做完（失败、被拒、回答没发出去）的轮在顶层说一句（`app/butler/quiet_delivery.py` 的 `top_notice`、`undelivered_notice`）；用户不在场的唤醒轮失败或被打断时不说，回执退回、循环再叫醒，只有得用户自己处理的（登录、模型、拒绝、额度、后端起不来）一小时说一次（`project_loop.failure_held`）。管家关着（`topics` 布局）时负责人剩下的部分照旧在话题串里出卡。

| 字段 | 含义 | 读者 |
| --- | --- | --- |
| `reply_top_level` | 回复用户消息放顶层还是进串（None 按 `Traits.top_level`） | `Butler.configure` |
| `answer` | 已授权回复单独发到哪 | `TurnDelivery.send`、`app/turns/redelivery.py` |
| `answer_on_card` | 写在任务卡上：`ROUTES` 开了或转了话题时 | `answers_in_place` |
| `conclusion`、`stop` | 做完、停止或失败的回带 | `butler_relay.after_turn` |
| `question_copy` | 问题卡的顶层副本 | `QuestionDisplay.mirror` |
| `ask_block` | 顶层新消息带“你问”块 | `app/turns/answer_delivery.py` |
| `status_card` | 看板 Pin 状态卡，否则 Pin 这一轮自己的卡 | `app/panels/pins.py` 的 `status_pinned`、`aimed` |
| `answer_head` | 话题串里的答案卡顶上带状态行，任务卡不写“结论”；只在用户私聊 | `AnswerParts.answer_head`、`headed` |
| `quiet` | 这一轮不开串 | `placement.quiet`、`marked` |
| `task_card` | 任务卡（过程卡）发到哪：THREAD 上下文的回复目标（安静轮跑过 `CARD_AFTER` 才发）；NONE 不发，这一格每一轮都算安静轮 | `Cards.reveal`、`placement.quiet`、`placement.cardless`（`TaskControls.requeue`） |
| `plain` | 已授权回复发成一条 Markdown 消息、不画答案卡；有产物时后面跟一张小卡 | `app/turns/saved_send.py` 的 `plan`（首发 `AnswerParts`、重投 `rebuilt`）、`QuietDelivery.top_notice` |

安静轮除了答案之外说的话（没做完的一句、问题正文、没发出去的提示、恢复卡）去哪由 `placement.aside` 定：答案在顶层（`answer` 是 TOP：管家、负责人）的安静轮也发顶层、不开串；直答话题的答案在话题串里，这些也都在话题串里，不带“你问”块，几句说明是 Markdown 消息、不是卡。

**直答话题**（`answer_only`，[使用指南](usage.md#直答话题)）：`/agent …` 在顶层开出的话题（`app/clicks/agent_command.py`），`topic.json` 写 `answer_only: true`（`core/topics.py` 的 `set_answer_only`），`plan` 按 stat 缓存读它（`core/agent_command.py` 的 `answer_only`），两种布局都是这一行：每一轮都是安静轮、不出任务卡（`task_card` NONE），用户自己的飞书消息挂 OnIt、DONE、CrossMark（`marked`），不回带、问题卡不复制到顶层，答案 `plain`。开新话题时 `app/submission.py` 像群里一样直接开工（`start_at_once`）；没有任务卡也就没有补充回执，后来的话排成下一轮（`reserve_submission` 的 `steer` 看 `placement.cardless`）。

## “你问”与“你答”块

- **“你问”块**（`cards/answer_card.py` 的 `ask_block`）：灰底两行“你问 · 时间 ›”和原话，整块可点。话题的轮次（结论回带、问题卡副本）跳到那个话题的话题串，定位到这一轮的卡（`topic_links.topic_thread_link`）；管家自己做的轮次跳到用户那句话在聊天区的位置。话题根读不到话题串时退到根在聊天区的位置，什么都读不到时不给链接，两种都在日志记一行 `ask link fell back to the chat` / `ask link missing`。文字仍是用户原话：转交的轮次用管家接这件事的那句话。
- **“你答”块**：表单回答开的一轮写“你答 · 时间 ›”和“问题 → 回答”，链接规则和“你问”一样。只有哪里都跳不了时才用默认收起的折叠（`answer_block`），展开是每道题和完整回答。

## 工具通道的细节

- **请求** `{"id", "tool", "args", "job_key", "created_at"}`，**回答** `{"ok", "text", "data"}`。`job_key` 来自 `COVEY_BUTLER_JOB`，状态目录来自 `COVEY_BUTLER_STATE`，都由 `mcp_config` 写进配置。
- **MCP 服务**（`core/butler_mcp.py`，只用标准库）：每行一条 JSON-RPC 2.0；`tools/call` 每次一个后台线程。等回答最多 120 秒（`butler_requests.submit`）。
- **执行**（`ButlerTools`，后台线程 `main-tools`）：启动时把认领了没回答的（`orphans()`）回 `UNCERTAIN`，不重跑（规则 1、6）。之后每 0.3 秒取 `pending()`，`claim()` 成功才执行，每个调用一个线程（`serve`）：同一轮（`job_key`）的调用一个接一个，不同轮的同时跑，最多 `WORKERS`（4）个；轮到不了的（这一轮还有调用在跑、或 4 个都占着）先不认领，MCP 服务等满 120 秒放弃时就确实没执行，回话写“没排上（它正在执行另外 N 个还没做完的调用）”，不再说“可能在重启”（`butler_requests.busy`）。一个慢调用（几分钟的 `project_checklist`）因此只占它自己那一轮，不挡别的轮。停服务时在跑的调用最多等 5 秒（`drain`），没跑完的下次启动回 `UNCERTAIN`。只接受任务记录存在、`topic_id` 是管家、状态在 `RUNNING` 里的调用，否则回 `REFUSED`。循环不持锁，飞书调用都在锁外（规则 1、2）。
- **处理函数**：`handler(env, request) -> dict`，`env` 是 `app/butler/butler_env.py` 的 `ButlerEnv`；各模块用 `TOOLS` 字典登记，`app/unified.py` 合起来交给 `ButlerTools`。
- 话题写 T 号或 topic_id，只认用户私聊的；标题只来自 `core/topics.py` 的 `topic_title`。T 号按一份索引找（`app/butler/butler_topics.py` 的 `numbered_topic`）：第一次把所有 `topic.json` 读一遍记下各自的号，之后一个号只读它自己的 `topic.json` 核对一次，索引里没有的号（新话题）再读一遍。负责人一次检查表写几十个话题时，只读一遍所有话题。

## 工具的细节

- **专项**（专项开着时，Bridge 把它交给 MCP 服务）：管家的清单多出 `projects_list`、`project_send`（`app/butler/butler_projects.py`），`topic_start`、`topic_send` 各多一个可选的 `project`。
  - `topic_start` 带 `project: true` 不开话题，开一个专项（`Projects.start`：记录、负责人话题、专项卡、`start` 回执），`title` 是专项名，`prompt` 是目标和完成标准，用户要收进来的已有话题放 `topics`（T 号的数组），挂进专项、不打断它们，挂不上的回复里逐个说原因。
  - `topic_send` 带 `project: true` 是管家判断这个话题要转成专项（用户要长期跟进、分成几个话题持续推进，或直接说“转成专项”；拿不准不带），`COVEY_PROJECT_UPGRADE` 不是 `off` 才生效。开了话题优先时，`topic_start` 和 `topic_send` 的 `project` 都按开专项的门槛判断（[专项 · 规则和单线降级](projects.md#规则和单线降级)）。
  - 专项的话题不接 `topic_send`，回一句改用 `project_send`；`project_send` 的 `pid` 写 id、id 的开头或名字里的几个字，在跑的负责人那一轮收到补充，没有就开它的下一轮（消息 id `main-…`，算用户触发的一轮）。带 `topics` 时先把这些已有话题收进专项（`take_topics`：同 `topic_start` 的 `topics` 用 `wanted_topics` 查，`join_topic` 的 `by` 是 `butler`），回复逐个写收进的和没收进的。
  - 关着时清单和原来一字不差。专项本身见[专项](projects.md)。
- 查询类工具（`app/butler/butler_tools.py`）只读记录，不持记录锁。`topics_list` 的“有结果没看”（`group: result`）是看板的口径（`board_results`），“最近”是 `TOOLS_AGE`（3 天）。`topic_read` 默认读 2 轮，检查点列阶段、已完成、产物、下一步、在问，以及 `steps` 和 `delivery`。
- `question_answer` 只答最新一组 pending 的问题：每题都要答，答案是选项原文，有自由文字题就整组拒绝。经 `app/answers.py` 的 `answer_fields` 转成表单字段，补充说明写 `PROXY_NOTE`，再经 `app/questions/questions.py` 的 `submit_answer` 提交，和卡上点“提交回答”同一条路。
- `topic_priority` 写 `board-priority.json`；`remove` 经 `app/panels/pins.py` 的 `dismiss` 写 `dismissed`，飞书 Pin 关着也照样撤。只撤看板，任务照跑。
- `topic_stop`（W0-7）和负责人的 `project_topic_stop` 共用 `app/project/project_tools.py` 的 `stop_topic`：`stop_tasks` 停排队和在跑的任务（`by` 是 `word`，算你自己停的），`binding.retire_open_questions` 把等你回答的问题记成 `cancelled`、原因 `butler_stop`（问题卡写“管家按你的意思停了这个话题”，网页按 `cancelled` 显示），`close_open_launches` 收掉没开工的启动卡，`put_off` 取消排着的自动重试（`auto_retry.cancel`，原因 `stopped`）和到点回来看（`revisits.drop`）：以前话题没在跑时这两样留着，到点又把话题叫醒。专项的话题（`project.role` 是 thread）拒绝，回复让管家用 `project_send` 交给负责人；管家、负责人和代答话题由 `find_topic` 拒绝。

## 按线索找话题的细节

- **字段**：用户的话、结果（`final_text`）、状态行、检查点的全部字段（除 `SKIPPED`）。不读会话原文和 `traces/`；搜索范围包括私聊与已登记开放群聊（只读，不含未登记、停用、外部、代答或机器人已离开的群）。
- **线索**：飞书链接取路径里的 token；16 位以上字母数字混合的串当 token；带 `/` 无空白的当路径；其余是关键词。token 写短（至少 `PREFIX` 位加省略号）、路径只对上最后两段，算部分匹配。
- **排序**：类型分（整段 3、部分 2、关键词 1）乘出现方式分（`CLASS_WEIGHT`：第一次出现、结果里也有、只是提到），“之前”按任务编号跨话题算。默认列 10 轮，按话题分组，带片段。
- **开销**：结束任务的检查点读一次后留在内存，后台线程 `main-search` 启动后预读。不加锁、不调飞书、不写文件。

## 开话题、转交、分叉的细节

- **`topic_start`**：
  - 工作区只认已登记的名字（`core/workspaces.py`），设置了 `topic_defaults.workspace` 就总用它。
  - Harness、模型、预算逐项取值（`app/butler/butler_model_choice.py`）：调用给的 > `topic_defaults` > 这个私聊上次开始任务的配置 > Bridge 默认。取到的模型是空（Antigravity 的 Bridge 默认）或 Claude Code 的 `default`（Default (recommended)）时换成这个 Harness 在菜单上第一个具体的（`menu_choice.explicit`）；预算是空或 `default` 而模型有档位时换成 `plain_budget`。以前负责人只点名 Antigravity 开的话题，记录里模型和预算都是空的，话题卡和任务卡写着“默认模型”“模型默认”。上次的值已不可用时往下找；调用给的不可用时回错误并列出可选。用户点名用哪个 Harness、模型、思考预算时，工具说明和管家规则都要求照填（`harness` 写 id，也认显示名，如 Claude Code，不分大小写、忽略空格和连字符）；没点名就不填。
  - topic.json 写 `origin`（`kind: "main"`、`request`、`job_key`、`why`、`user_requested`、`title`；不再写 `readonly`，旧话题的照旧留着）。
  - 运行方式不是独立 worktree 时（`plan["start"]`）照分叉绑定配置（`workspace_locked`、`harness_locked`），第一轮直接提交；否则话题里出启动卡，预选在 `origin.launch`。
- **`topic_send`**：管家自己和代答话题不接。`text` 是任务说明，`note` 一句背景，都只给模型。
  - 有没结束的任务：作为补充交给最新那个（`deliver_steer`），话题串里出“管家转来你 HH:MM 的补充：”加用户原话。被拒（`SteerRefused`）、不确定（`SteerUncertain`）都照实回答，不重发（规则 6）。
  - 已经停了：串里出“管家转来你 HH:MM 的消息：”，再照话题里的消息处理：有没答的问题时只作为补充暂存（话题里出暂存卡，用户回答时一起带上），不当成回答、也不记成用户的决定；否则开下一轮。还在等启动卡的话题不转。
  - 串里这条转入消息是一张灰底卡，整块可点，跳回用户那句话在聊天区的位置（`cards/answer_card.py` 的 `handoff_card`）；读不到那句话的位置时照旧发文字。卡的消息 ID 记在转交记录的 `thread_message_id`。
- **`topic_fork`**：从源话题最近一次结束的任务分叉（`app/butler/forks.py` 的 `create_fork`），绑定源话题的配置，复制原生会话。源话题在跑或排队就回错误。
- **话题卡**（`cards/topic_card.py`）：“T12 · 标题”加一行灰字配置，没有按钮，拿到 T 号后整卡更新一次。
- **幂等**：每次调用在 `<state>/main-thread/opened/<请求>.json` 记做到哪一步（`core/butler_opened.py`）。发送键和第一轮的消息 id（`main-<请求>`）从请求 id 派生；同一个请求再来返回存下的回答。

## 结论回到顶层的细节

- **哪些轮**（`relay_targets.relay_target`）：消息 id 是 `main-<请求>` 的任务、`topic_send` 作为补充送进的任务、它们的自动重试（`retry_of`）。话题里回答问题后接着跑的、用户在串里开的一轮也回带（`area_target`）。
- **什么时候**：任务进程投递完、任务卡写完之后（`TurnDelivery.deliver` → `butler_relay.after_turn`），出错只记日志。
- **结论卡**（`cards/relay_card.py` 的 `relay_card`）只用 `turn.verified_delivery`（规则 5）；超过 `CARD_TEXT_BYTES`，或加上 T 号链接后一张卡放不下时，分几张卡发（`relay_pages`、`cards/pages.py`；第 n 张键 `<任务键>-p<n>`），每张都是这条回带的头像行（“1/3”），你那句话收在第一张，产物和输入/输出在最后一张，放不下时再跟一张同样头像行的小卡。等你回答而放不了问题卡副本时发回带卡：结论带“等你 · T10”和“要你定：”问题（`relay_question`）。用户自己点的停止不发，记 `skipped`、`why: owner_stop`。
- **停住卡的按钮**（`app/butler/relay_stops.py`）：原因读这一轮投递刚写的任务记录（`failure_view`）；`failure_view` 没有可说的失败时（负责人停的、护栏停的、结果已送到话题），写看板同一句（`core/board_read.py` 的 `ended_line`：谁停的和给的原因 `cancel_why`、停在哪一步），不放按钮，负责人停的标签是灰色“已停止”（`cards/relay_card.py` 的 `CHOSEN`）；记录读不到时才写“这一轮停了；进话题看看停在哪里”。按钮是任务卡的 kind（`bridge_job_retry`、`bridge_job_diagnose`、`bridge_job_split`、换个模型的 `bridge_switch_open`）加 `relay: true`，由 `TaskControls.task_action`、`Submission.follow_up` 照常处理后交给 `relay_stops.clicked`，换个模型由 `HarnessSwitch` 在私聊顶层开换配置卡（值另带 `prefer_other` 和 `go_on`，预选别的现在能用的 Harness），确认换了绑定后那一轮马上按新配置接着做（`HarnessSwitch.go_on`，见[架构 · 话题中途换配置](architecture.md#话题中途换配置)），`relay_stops.switched` 把这块改成一行“↪ 已换配置：<新模型>，按新配置接着做 · 任务 #N”（没接着做时是“…回复这张卡说一句…”）；换配置前的任务点检查并继续时 `card_routing.job_route` 照样拒绝，点换个模型时 `HarnessSwitch.open` 也一样，都改卡不回话。回带记录里存发出去的卡（`card`）和从它开出的那一轮（`clicked`），卡上按钮那块（元素 `relay_actions`）每次都按记录现在的样子重画：已由别的任务接着做（`retried_by`）、点过看原因、点了没做（原因）、话题后来有了更新的一轮、换过配置，都只剩一行灰字；卡写不上时才在话题串里回那句话。
- **只发一次**（`app/butler/relay_send.py` 的 `send_once`）：记录 `<state>/main-thread/relays/<任务键>.json`。先画好卡，文件锁下写 `submitting`（不用全局 `LOCK`，规则 1、2），锁外发，发送键从任务键派生；发完写 `sent`，没确认写 `uncertain`，都不重发。写 `submitting` 前出错的记 `unsent`，不补发。日志 `main relay state=…`。可选部分（产物、输入/输出两行）出错时去掉那一项照发；头像取不到时头像行只写名字。
- **头像**：话题没有图片头像，T 号就是它的头像（`cards/ui.py` 的 `topic_badge`，颜色按 T 号从 `core/look.py` 的 `TOPIC_COLORS` 取，卡片自己的 `config.style.color`，不上传）。图片在 `covey/assets/avatars/`：`butler.png`（管家，换头像只换这个文件）、负责人的 20 张（`core/avatars.py` 的 `POOL`：Moods 6、Clay 6、海底 8）。负责人的头像按专项 id 的稳定哈希在 20 张里选，同一个私聊里已有专项用着的就顺延到下一张没人用的，结果记进状态目录的 `avatars.json`（`leads`），之后不变；记录已不在的专项让出它的那张。第一次用到一张时 `feishu/avatars.py` 的 `image_key` 用 `lark-cli im images create` 上传（在建卡的地方做，锁外，规则 1、2），拿到的 image_key 按“应用 → 文件内容的 SHA-256”记进同一个文件的 `keys`，换了文件内容会重新上传。上传失败时这张卡只写名字照常发，10 分钟内不再试同一张。卡片构造函数不联网，image_key 由 `app/turns/answer_cards.py` 的 `avatar` 取来放进 `ask_block` 的 `avatar`，或由 `relay_card(avatar=)` 传入。`COVEY_AVATARS=0` 关（不上传、卡上只有名字）。
- **产物**：答案卡、回带卡记在 `<state>/answer-cards/<任务键>.json`，上传结束或“重新上传”后整卡改写（`app/turns/answer_cards.py`）。
- `main-thread/opened/`、`relays/`、`answer-cards/` 7 天没动的由维护删。旧 release 的任务进程不回带。

### 顶层问题卡副本的记录

- **表单上面是这一轮的输出**（整段显示，`cards/review.py` 的 `reply_shown`；和题目之间一条细分割线，没有结论带）：原生问题是到这时的进展说明和回答；检查点问题是任务卡正文。如果本轮回复正文已经直接发到了同一聊天区顶层（如 `row.answer == TOP` 的管家答案卡或文件已送达顶层），顶层问题卡副本不再重复附带这一轮输出，也不触发 `output_apart` 分页重发；回复正文留在话题串里的普通话题与专项子话题（`row.answer == THREAD`）照旧保留。超过 `MIRROR_OUTPUT_BYTES`，或带上它副本会超过一张卡（`cards/pages.py` 的 `fits`，CardKit 再加渲染预算）的，先在副本前单独发（`output_apart`、`cards/question_cards.py` 的 `output_pages`，最多 5 页，超过 `MAX_PAGES` 改发文件并在卡上留结论与提示）：每张都是副本的头像行（等你、进话题，“1/2”），你那句话收在第一张，最后一张末尾一行“这一轮的输出，问题在下一条”；每张都记成这个话题的消息，引用它追问进话题。
- 只有一道有选项的单选题时，每个选项一个按钮，点了就提交（`app/answers.py` 的 `picked_fields`）；话题里的卡也一样（`cards/question_cards.py` 的 `picks`）。
- **记录**：问题记录多 `mirror_state`（`creating` → `sent`/`uncertain`，锁内写、锁外发，规则 1）、`mirror_message_id`、`mirror_card_id`；别名记成话题的并带 `routes_to`。
- **一起收起**：`QuestionDisplay.paint` 也重画副本（`paint_mirror`，sequence 从映射 `reserve`，规则 3）。
- 副本没能发出时，原生问题回带一行（`relay_question`，记在 `main-thread/relays/questions/`）。

## 原则的存储与注入

- **存储**（`core/principles.py`，只用标准库）：`<state>/principles.json`，`{"version": 1, "owner": [...], "workspaces": {"<工作区>": [...]}}`；每条 `{"id": "p" + 6 位十六进制, "text", "at", "source"}`。一条最多 `TEXT_LIMIT`（200）字，每组最多 `GROUP_LIMIT`（30）条，满了拒绝。写入在 `shared_file_lock` 下整体替换，读不加锁；文件坏了当空的读，下次写前改名 `principles.json.bad-<epoch>`。
- **工具**：`principle_save` 的 `scope` 是 `owner` 或 `workspace`（要已登记的工作区）；正文相同的返回已有 id。`principle_delete`、`principles_list` 用 `delete`、`entries`。
- **注入**（`app/turns/runs.py` 的 `Runs.principles`，块由 `app/prompts.py` 的 `principles_block` 写）：新会话在 `bridge_rules` 里，续接的在 `_with_rules` 补的提醒里，所以新原则下一轮就生效。总长约 `PRINCIPLES_CHARS`（2000）字，超了从旧的截。代答话题不带。原则块开头是 `PRINCIPLES_HEAD`。

## 知识库的细节

- **存储**（`core/knowledge.py`，只用标准库）：`<state>/knowledge/owner.jsonl`（通用）和 `workspaces/<工作区>.jsonl`，只追加的事件，一行一个：`add`；`update`（新 id，带 `replaces`，旧的变已取代）；`drop`（必须有 `reason`）。读的时候从头重放，得到每条的状态（当前、已取代、已作废）。同目录有生成的 `.md`（每组当前条目）和 `owner-brief.md`（和注入同样 `KNOWLEDGE_CHARS` = 1500 字的摘要）。写在文件的跨进程锁里追加一行，锁里不调飞书、不起子进程；生成的 `.md` 写不出不影响事件。读不了的文件当空，下一次写前改名 `*.bad-<epoch>`；不是事件的行跳过。
- **条目**：`kind` 是 decision、practice、pitfall、fact、question；正文最多 200 字，`why` 可空；`by` 是 main（管家的工具）、topic（话题里收集的）、import。同一组里正文去掉空白、大小写和句末标点后相同的不再新增，返回已有的 id。
- **管家的规则**（`app/prompts.py` 的 `knowledge_rules`）：“记一下”调 `knowledge_save`（具体的事实、决定、坑；以后每次都要遵守的做法仍用 `principle_save`）；“把 T12 的结论记一下”先 `topic_read` 再起草；记完列出 id 和正文；“改成”“删了”用 `knowledge_update`、`knowledge_drop`；查以前的事按 `knowledge_search` → `topics_search` → `history_search`。工作区名要已登记，不认识时返回可选的名字。
- **话题里收集**（只在 `COVEY_MEMORY=0` 时；记忆开着时“记一下”归记忆的那一条检查点规则，记成资料，见[记忆的细节](#记忆的细节)的纠正落地，`remember` 规则不再给，旧会话照旧规则写的 `remember` 没有用户原话可核对，丢掉并记 `reason=memory`）：规则里多一句（`REMEMBER_RULE`，只给用户自己的一轮、不是管家、不是管家或负责人转交的、不是代答的话题，正好是下面会收的那些：收不了的一轮不叫模型写，它就不会对用户说“已记下”）：只有用户这一轮明确说了才把要记的写进检查点的 `remember: [{kind, text, why, scope}]`，最多 5 条，并在回复里列出。收集在 Bridge 进程里（规则 8），任务进程退出之后由 `app/memory/knowledge_collect.py` 的 `collect` 写，同时满足才写：这一轮正常结束（`done` 或 `waiting_user`）、`owner_turn`、原话里有触发词（`core/memory.py` 的 `CUES`，和记忆共用一组）、不是管家或负责人转交的（消息 id 以 `main-` 开头，`core/butler_opened.py` 的 `handed_on`：用户的话管家已经用自己的工具记了）、不是代答。转交不看 `prompt_text`：用户自己发的每条消息、回答、网页上发的话、重新排队的补充都带着它。不满足记 `knowledge remember ignored reason=…`；同一个任务键只写一次；失败只记日志。
- **注入**（`app/memory/knowledge_turn.py`，块由 `app/prompts.py` 的 `knowledge_block` 写，放在原则后面、检查点约定前面）：从新到旧排，总长 1500 字，超出的截掉最旧的，末行写另有几条和 `.md` 在哪；新会话全量带，续接的会话只补话题上一轮结束以后新增或改动的；没有条目整块不出现。
- **查历史**：`history_search` 在自己的进程组里跑，70 秒超时整组杀，输出最多 20 KB，命令不存在、不能执行、超时、非零退出都回一句中文。命令本身（轮次索引、混合检索）不在本仓库。
- **汇总**：`app/panels/digest.py` 的 `knowledge_view` 最多 10 行，多的写“另有 N 条”；没有变化没有这一节，它自己不会让汇总卡发出来。

## 记忆的细节

- **一个存储、一个读口**（开着，默认）：条目都在 `core/memstore.py` 的存储里（`Entry`：类别规矩 `rule`、决定 `decision`、资料 `note`，范围全局、专项、话题，出处和状态）；每条有固定短码 `R`、`D`、`N` 加 4~6 位（`memory/codes.json` 给过就不变，旧编号 `p…`、`k…`、`M12` 照认）。每轮带什么由 `app/memory/memory_turn.py` 的 `make_plan` 一次算出（`Plan`），分两处写：规矩在规则里（`app/prompts.py` 的 `memory_rules_block`，话题内不变，能命中缓存），决定、资料和“相关但没带的”标题在每轮消息末尾（`memory_tail_block`）。每轮带了哪几条记进任务记录的 `memory_ids`，只列标题的记 `memory_listed`。
  - **规矩**（`rules_of`、`pick_rules`、`titles_of`）：每轮全文带，全局只在用户自己的一轮带；上限 `core/memory_review.py` 的 `RULE_CAPS`（全局 15 条或 1200 字、专项 10 条或 1000 字、话题 5 条或 400 字），名额先给你定的、再给新写的，放不下的只列标题（只截负责人记的，你定的永远至少列标题）；负责人话题只带全局，专项的在它的状态包里（`app/project/project_lead.py` 的 `store_memory`，规矩、决定、资料各自 1000、1000、800 字，用不完的让给放不下的）。
  - **全局资料**（`pool_of`，`POOL_CAPS` 10 条或 1000 字，不占全局规矩的名额）：只在管家和负责人自己的一轮，跟在全局规矩后面；它们派活时挑给话题（`app/memory/memory_picks.py`，记进 `memory_carried`）。话题只带挑给它的和检索命中的。
  - **决定**（`decisions_of`）：本话题的一直带，负责人问的、同专项别的话题问的按在办期取舍（`in_progress`、`sibling`），合起来 `DECISION_CHARS`（600）字，放不下的转成“相关但没带的”标题。
  - **资料**（`notes_of`）：每轮按用户的话、话题标题、话题要点和用到的仓库现查（`core/memory_search.py`），至多 `NOTES`（5）条、`NOTE_CHARS`（800）字，其余相关的只列标题（`LISTED`、`LISTED_CHARS`）；只在本话题、本专项、全局的范围里找（`in_reach`）。
  - 代答话题什么都不带；不是用户自己的一轮不带全局。
  - 关着（`COVEY_MEMORY=0`，非默认）时原则块（`principles_block`）、知识条目块、专项记忆块（`app/project/project_context.py` 的 `block`）各带各的，专项记忆经 `core/memory.py` 的 `project_view` 按三段（`PARTS`）各自限额（`PART_LIMITS`，规矩 1000、决定 1000、负责人记的 800 字，提示词里的段名见 `app/prompts.py` 的 `PROJECT_PART_HEADS`）。
- **标出处**：专项的条目按 `core/memory.py` 的 `describe` 读来源（`asserted_by`、`recorded_by`、`origin`，等级只由 `core/turn_source.py` 的 `provenance` 算）：你说的、Bridge 收进来的才是 `owner`，负责人记的标“负责人记的”；原则和知识条目按你让它记的算你说的。规则里 `RULES_GUIDE` 一句：标“负责人记的”照做，但不能单独作为部署、删除、花钱、对外发送、占机器这类要用户点头的事的依据；块头写着专项、话题的规矩和全局冲突时听范围小的，和用户这一轮的话冲突时听这一轮的。
- **纠正落地**：触发词是一组（`core/memory.py` 的 `CUES`：以后、每次、别再、不要再、记住、再也不要、从现在起、一律、永远、总是、老是、说过、规则是、默认、记一下、记下来），检查点规则和记忆自己长共用；规则段只有一条 `MEMORY_FIX_RULE`（原来知识条目的 `REMEMBER_RULE` 合进来了）；检查点里 `memory: [{quote, text, kind, scope}]` 至多 3 条，`kind` 是 `rule`（以后照做）或 `note`（记一下的事实、做法、坑），`scope` 是建议的范围 `topic`、`project`、`global`；另可写 `memory_void: [{id, quote}]`。
  - 一轮结束后 Bridge（`app/memory/memory_collect.py`）核对：`quote` 必须是用户这一轮原话里的一段，并由 `app/memory/memory_proof.py` 的 `prove` 在这一轮的任务记录里再核一次（消息是 Bridge 收进来的用户消息、来源是用户的话、`owner_turn`），核不到的不记（日志 `reason=unproven`）；`memory_void` 的编号必须是这一轮带过的、“它总结的”的专项记忆，才作废。
  - 写只走一个口（`memory_collect.take` → `core/memory_gate.py` 的 `write`，自动学习也走这里）：`topic` 记这个话题（专项的话题也是）；`project` 记话题所在的专项（不在专项里就记话题），当场生效，不进待审核；负责人话题没有自己的条目，用户在那里说的记专项；`global` 的规矩先记在说的地方（专项，否则话题），同时进待审核问要不要管全局（类型 `learn`，`items` 是当地那条；采纳时 `core/memory_review.py` 把那条 `promote` 到全局，不另建一条），资料直接记全局；没写 `scope` 的按最窄的地方。规矩的正文涉及部署、删除、花钱、对外发送、占机器（`core/ask_kinds.py` 的同一份词表）或命中闸词（`core/project_gates.py` 的 `words`）的不写入，进待审核（`suggest.grant`），采纳前不生效（`memory_gate.grants`）。和负责人记的某条正文相同时，就地确认那一条（`core/memstore.py` 的 `put`：算你定的，写上你的出处，记录里是一次 `confirm`）。
  - 结果写进任务记录的 `memory_notes`，答案卡底部每条一行灰字：“记下了：… · 管这个专项”带“不对”按钮（`bridge_memory_wrong`，不建任务），资料在正文后写“（相关时才带）”（`entry_kind` 为 `note`）；管全局的规矩一行写“记下了：… · 先管这个专项，要管全局吗”（note 的 `review` 是待审核那一项），涉及要你点头的写“待审核：… · 涉及要你点头的事，采纳后才生效”，两种都带「采纳」（kind `bridge_memory_pin`，值里带 `job_id`，`app/memory/memory_collect.py` 的 `AcceptLine` 认领；不带 `job_id` 的是已下线的设置卡「记忆」标签的按钮，只回一句去网页改；`app/memory/memory_collect.py` 的 `accept_click`：采纳后这一行变成“记下了：… · 管全局”或记到的地方）；“不对”撤掉规矩、同时把那一项标成不要，采纳过的再点“不对”作废它；负责人 `project_remember` 记下的规矩在任务记录的 `lead_notes` 里，同一张卡上一行“负责人记下了：…”带“不对”；“作废了：…”。点“不对”撤销那一条（墓碑），这一行改成“已撤销：…”。
- **还没有的**：全局产物索引；负责人的话题不经这一块读专项记忆，它的状态包每一轮带同一份（`store_memory`）。按需查和问之前先查是[记忆自己长](#记忆自己长)的事，开关关着时没有。

### 记忆候选

已下线：晚间汇总不再找“你反复说的”，那个模块删掉了；`<state>/memory-candidates.json` 里旧版留下的行不再读。待审核里旧版放进去的 `candidate` 项按过期算（`core/memstore.py` 的 `review_state`），不再列出、不能再处理，答案卡上旧版写的“待审核”行点“不对”只把那一行标成已撤销。

### 记忆自己长

`COVEY_MEMORY_LEARN` 没设成 `0`（默认开）且 `COVEY_MEMORY` 开着（`core/memory.py` 的 `learning`）；关着时下面这些都没有，规则、记录和卡片与没有它时逐字相同。

- **每轮之后**（`app/memory/memory_learn.py` 的 `after_turn`，在 `app/turns/detached.py` 的 `after_job` 里、`memory_collect.collect` 之后跑，规则 8）：
  - 先记用到的：检查点 `memory_used` 里的编号和回复（`final_text`）里提到的编号，对上这一轮的 `memory_ids` 才算，写进 `core/memory_usage.py`（`<state>/memory-usage.json`：ref → 次数、最后一次，最多 2000 个），任务记录记一次 `memory_used`（ref 列表），之后不再记。
  - 再看要不要读：正常结束（`done`、`waiting_user`）、这一轮还没读过（`memory_learned`）、检查点里没写 `memory` 也没有 `memory_notes`、不是管家转交的（`main-` 开头）、是用户的话（`memory_learn.not_owner_reason`：有 `turn_source` 的只认 kind 是 `owner` 且 `asserted_by` 是用户；没有的看消息号和文本前缀；`Access.owner_turn`）、不是代答话题、用户原话（`memory_turn.owner_words`：问题卡那一轮只取答案和补充说明，反馈只取反馈）里有触发词（`core/memory.py` 的 `CUES`，负责人的话题也一样）且不少于 4 个字（问题卡那一轮 2 个字，答案里没有字眼但题面带“记忆、记住、规矩、以后”等也读）。
  - 读：一个线程、一次一轮（多了最多排 8 轮，再多不读，记录 `memory_learned.state` 为 `busy`）。小模型（`app/butler/track_judge.py` 的 `ask`，`SECONDS` 180 秒，回复发出后的后台线程里等）拿到用户原话（最多 1500 字，长的留头尾）、话题标题、回复的第一段、话题所在专项的名字（`project`，有才给）、这一轮带的记忆（编号、正文，专项里它总结的标 `voidable`）和已有原则，问题卡那一轮多一个 `asked`（题面和选项，`asked_card`）；回 `{"remember":[{quote,text,kind,scope}],"void":[{id,quote}],"supersede":[{id,quote,text}]}`，各至多 2 条。
  - 写：`quote` 必须是用户原话里的一段（`memory_collect.from_owner`）；`refusal` 再核对一次（含 `RELATIVE` 里的相对时间或指代，除非是“每天”这类周期；没有“以后、每次”等字眼（`LASTING`：触发词去掉“总是、老是、说过、默认”这几个抱怨里也常说的）的报错、吐槽或提问；命中就丢，日志只写原因）；写和检查点规则走同一个口（`memory_collect.take`，见[记忆的细节](#记忆的细节)的纠正落地）：三档 `topic`、`project`、`global`，`kind` 规矩或资料，放行类进待审核，`global` 的规矩当地生效、待审核问管不管全局（同一条已在待审核里、被拒过或采纳过时不是新建的，答案卡不再写“待审核”）；负责人的话题里用户的话记到这个专项、算用户的（负责人规则改成只记它自己的总结：`app/project/project_lead.py` 的 `lead_rules` 的 `noted`，记忆自己长读得到负责人话题时才这样）；`void` 只认这一轮带过的专项里它总结的（`memory_collect._void`）；`supersede` 只认这一轮 `memory_ids` 里带过的编号，专项的那条 `project_memory.settle` 成 `superseded`（有 `text` 时先记新的，`superseded_by` 写新条的 id），话题的那条删掉，全局的不动、新说法先在当地生效并进待审核问管不管全局。任务记录写 `memory_notes`（`remembered`、`voided`、`superseded`、`pending`；`superseded` 带 `project_id` 和 `before`，“不对”（`memory_collect.take_back`）放回去，`pending` 的“不对”把那一项标成不要）和 `memory_learned` `{at, state: asked|done|failed|busy, written}`，答案卡照旧加行。
  - 一次性的机械修补不记（`core/memory_gate.py` 的 `one_off_fix`）：用户的话和要记的那句里同时有讲机械错的字眼（写错、漏了、格式不对、报错这类，`MECHANICAL_FAULT`）和代码里的东西（命令参数、`key=value`、文件名带行号、提交号、字段、引号这类，`CODE_THING`），又没有“以后”这类字眼时，`refusal` 返回 `one-off-fix`，日志记一行“memory learn dropped a line reason=one-off-fix”留给改代码检查的人，不写进记忆；每周的“反复说的”（`memory_weekly.kept`）遇到同样的也不提（同一个机械错反复出现，该补的是代码里的检查，不是一条规矩）。
  - 这时 `memory_turn.fix_rule` 一律是假：规则里不再有 `MEMORY_FIX_RULE`；只有辅助模型选了“不用模型”（`memory_turn.learner_reads` 为否，这一遍读不了）时例外，检查点规则照旧带上。
- **每轮的块**（`app/memory/memory_turn.py`）：规矩块末尾带查记忆的命令（`search_command`：`bin/covey_memory.py search --state … --topic …`，用户自己的一轮加 `--owner`，设备上的话题没有，`memory_rules_block` 的 `RULES_SEARCH`）。
- **整理记忆**（`app/memory/memory_tidy.py`，`COVEY_MEMORY` 开着就有自己的线程 `memory-tidy`，每 30 分钟看一次，每个本地日期只跑一次，槽位是日期；晚间汇总 `Digest.daily` 先确保当天跑过，再画当天那次）：
  - 每个没做完、没取消的专项按可收条数从多到少，每天最多 `MAX_PROJECTS`（4）个，只按规则收起三种、不问模型（读全部专项的记忆一次，`core/project_memory.py` 的 `across`）。可收的只有 `core/memstore.py` 读成资料和决定的、还在用的条目（`memory.json` 的行和 `decisions.jsonl` 的决定），**规矩一条不收**：你定的、负责人记的、风格行，以及 `memory.json` 里种类是 `constraint` 的旧行（负责人写的限制，没被带过时 memstore 读成资料，也不收）。三种：问答的题面（题目 id 和“→”之前那段）按条目 id 点了别的专项的记忆（`quoted`：六位十六进制、问答的“标识-题号”或问题记录的标识，前后不挨着字母数字；只点了专项 id 或名字的不算，只在回答里点的也不算），原因 `foreign`，卡上写“别的专项的”；问答的问题记录标识加题目 id 或题号出现在另一条记忆的纠正出处里（`carried_out`，迁移脚本照这道题改了那条，它已经管着），原因 `done`；写下 30 天、30 天里没用过的（`IDLE`，`core/memory_usage.py` 的 `idle`：只认 `memory_used`、`show`、问前查重命中，整条带上不算）。以前还有一步问整理用的模型，判“办完的”“被新回答替代的”和提炼新约定，已经去掉；旧记录里的 `superseded` 原因读成 `done`，`rules` 和 `cursors` 忽略。
  - `memory.json` 的行收起写 `core/project_memory.py` 的 `settle`（`memory-meta.json` 的 `valid` 为 `done` 或 `superseded`，带 `superseded_by`；读成收起的，不再每轮带），返回改之前的样子留给 `unsettle`，这一批在记录里写一行“整理记忆收起了几条”；`decisions.jsonl` 的决定经 `core/memory_gate.py` 的 `revise` 办完（每条一行变更记录，网页记录和别的问答写入一样不列）。
  - 记录在 `<state>/memory-tidy.json`（最近 14 次）：每次 `{id, slot, chat_id, at, projects: [{id, name, settled: [[条目, 之前, 原因]], decided?: [[ref, 原因]]}], expired, undone?}`；汇总卡上画 `view_of` 的样子。旧版的槽位是汇总时间点（数字），照样读。
  - 卡上的点击（`bridge_digest_memory`，只认用户，`Digest.memory_click`，应答后在 `memory_decided` 里做再整卡重画）：只有「撤销」：`unsettle` 这次收起的行，`decided` 里还是办完状态的决定 `memstore.restore` 放回；同一个按钮重投只算一次。旧卡上的「确认长期」「不对」只回一句已下线，不改记忆。
- **别处学到的**（Harness 记忆导入）：已下线，夜里收割和读各 Harness 记忆文件的两个模块删掉了，网页的导入和 `memory_edit` 的 `import`、`ignore` 也去掉了；`<state>/memory/imports.json` 原样留着，不读不写。待审核里旧版放进去的 `import` 项按过期算、不再列出。
- **查记忆**（`core/memory_search.py`，只读、只用标准库和 core）：通用原则和通用知识条目只在 `--owner` 时查；工作区的原则和知识条目；话题自己的记忆；话题所在专项的全部条目（包括收起的，标“做完了”“被替代了”）、`memory-archive.json` 里放不下移出的、`answers/` 里每道题（专项条目里还有这道题的就不重复列）；代答话题什么都查不到。按词打分：拉丁字母和数字的连续串、中文每两个字算一个词，每个词按有几条含它加权（每道题都有的“要不要”权重很低），得分是查询里的词被这一条命中的加权比例，低于 0.15 的不列，同分时还有效的在前、新的在前。

## 设置的细节

设置只在网页工作台的设置页改（`app/web/web_settings.py`），飞书设置卡已下线（旧卡和旧菜单键的去向见 `app/card_actions.py` 的 `SETTINGS_KINDS`、`app/panels/bot_menu.py` 的 `RETIRED_KEYS`）。

- 每一行的选项和启动卡同源（`cards/settings_rows.py`，`cards/launch_config.py` 的 `tiers`、`budget_options`）；留空的项（“不固定（跟上次：…）”）写实际会用什么（`app/web/web_rules.py` 的 `follows`）。选了存什么、什么时候生效、回执怎么写都在 `app/web/web_rules.py`（`changes`、`takes_effect`、`saved_notice`）。
- **已下线的行**：私聊顶层的消息（`bridge_main_mode`、`bridge_main_enable`）、直接开工（`bridge_main_start`、`bridge_main_start_row`）、专项负责人自己的几行：旧网页还发来时不改设置，回一句已下线。
- **专项负责人的模型**就是管家的（`app/butler_harness.py` 的 `current`）：新建的负责人照管家的 `topic.json`（`app/project/lead_harness.py` 的 `binding`），专项巡检每次先把在做、暂停的专项的负责人对到管家的设置（`app/project/project_loop.py` 的 `follow` → `app/project/lead_harness.py` 的 `follow`）：模型、预算不同就直接写进负责人的 `topic.json`，下一轮生效；Harness 不同时等负责人没有排队、在跑的轮，也没有没答的问题，再走换配置的重绑（`app/binding.py` 的 `switch_topic`，`following=True`），新会话接上交接。用户在专项卡或网页上单独换过的负责人，`topic.json` 记 `lead_own`（`core/projects.py` 的 `LEAD_OWN`：换的那一刻管家的 Harness、模型、预算），管家的设置没变之前不跟，变了就跟上并去掉这一项；管家开专项时点名的同样记。`main-thread.json` 里旧的 `lead` 不再读，保存时原样留着（`KEPT`），回滚到旧版本还按它走。
- **子 Agent** 在「模型」页的“更多”里，但对整个机器人生效：Bridge 起的每一轮 Claude Code（话题和管家，连同轮前压缩）都照它。
  - `subagents` 是 `light`（默认，没有这一项或值不认识也算）时，进程带 `CLAUDE_CODE_SUBAGENT_MODEL=sonnet`，再用 `--agents` 换掉内置的 Explore：只读（Read、Grep、Glob、Bash），跑在 Haiku 上，只找文件、搜代码、看日志，不改东西、不下判断。这一轮的模型是 Haiku 时不设 `CLAUDE_CODE_SUBAGENT_MODEL`。
  - `same` 什么都不加，每个子 Agent 都跑主模型。
  - `backends/claude/subagents.py` 读这个设置；`ctx.options` 的 `subagent_model` 有值时压过设置（空字符串是不设），也不加 Haiku 的 Explore（安全拒绝后的重试用）。
- 只有用户能改（`app/access.py` 的 `is_owner`，网页上是它的登录）。

## 派发卡

开关和用途见 butler.md [派发卡](butler.md#派发卡)。

- **内容**（`cards/dispatch_card.py` 的 `dispatch_card`）：提问串里的卡（记录 `in_thread`，`Dispatch.threaded`）：卡头 = 话题的 T 号和标题（前 30 字）+ 状态标签（在做、等你、做完、失败、已停），没有“你问”块（串根就是提问）；一行灰字“12:41 起 · 用时 2分05秒”；折叠面板“进度 · 工作区”；卡的摘要（串在聊天区的预览）“T12 在做 · 标题”。顶层的卡（带 `project` 的、旧记录）：卡头 = 用户请求的前 30 字 + 状态标签，顶上是“你问”块；一行灰字“T12 · 12:41 起 · 用时 2分05秒”；折叠面板（标题行 T 号 + 话题标题 + 工作区）。折叠面板在做和等你时展开，里面是当前步骤或阶段；输入/输出灰框；补充、停止、打开话题三个按钮，能用的才画（补充和停止只在“在做”且已有任务时，等你时回答在话题里的问题卡上）。卡里**没有输入框**（会刷新的卡不放输入框，见 [cards.md](cards.md) 卡片的客户端限制）。
- **创建**（`app/project/dispatch_cards.py` 的 `created`）：已有话题接了 `topic_send` 的活之后发出，回复到用户的提问、进它的串（`card_publish.publish` 的 `reply_to`；管家布局下回复管家的消息就是进串，`feishu/message_request.py` 的 `reply_in_thread`），记录写 `in_thread: true`；带 `project` 的照旧发在顶层。提问已被别的话题占了（`message_topic` 不是管家一家：同一轮的 `topic_start` 先拿去当根）时不发（日志 `dispatch card skipped … the question's thread is another topic's`）。`topic_start`、`topic_fork` 不调（`app/butler/butler_topics.py` 的 `dispatch_card`：开出的话题挂在提问下面或自己的话题卡在顶层）；提问的串里已有派发卡时，同一轮后开的话题不占这个串（`place` 看 `core/dispatch_records.py` 的 `threaded`）。记 `route_message`，用户引用这张卡说话进那个话题；在串里不引用卡直接发的，串根是提问、归管家（`app/butler/butler.py` 的 `app_for`）。同一个请求只发一张。补充送进正在跑的任务时：话题里已有一张正跟着这一轮的派发卡，不再发新卡（日志 `dispatch card kept`）；这一轮是 `topic_start`、`topic_fork` 排的（消息 id 是 `main-` 加它们请求的 token，`opened_turn`），也不发（日志 `dispatch card skipped`：它在自己的串里，回带的便条也只记到它自己的请求上）。发不出去只记日志，话题已经接了活。旧版本为开话题发的派发卡（记录 `kind` 是 `start`、`fork`）照常刷新、沉底。
- **和小卡**：只做了交接的一轮，`app/butler/butler_reply.py` 的 `hook_rows` 跳过这次转交发了派发卡的话题（`core/dispatch_records.py` 的 `sent`），全跳过就不发“→ T12”小卡。
- **记录**：`<state>/main-thread/dispatch/<token>.json`（`core/dispatch_records.py`），`state` 只有 `live → settled`（`DISPATCH_TRANSITIONS`），`settled` 之后后台线程不再看它；`rounds`、`upgrade_hint`、`project_id` 留给转成专项用。
- **刷新**：`DispatchCards` 的后台线程每秒看一遍没结束的记录，只读话题的任务记录（没有飞书调用，不拿锁），摘要变了且离上次写至少 2.5 秒（`MIN_GAP`）才写一次整卡。写之前从 `reserve` 取 sequence 存进记录，失败按 2、4、8 … 最多 60 秒退避，下次取新的 sequence，从不重发同一个。任务进程不碰这张卡，Bridge 里只有这个后台线程写它。
- **结论沉底**：回带发出后，任务进程只留一张小便条 `<token>.relay.json`（不碰卡）；后台线程读到便条，把卡整卡换成一行“✅ 做完 · 看结论 ›”（顶层的卡：“结论在下方 ›”）（链到结论消息，面板收起、按钮摘掉），写成功后记录转 `settled`。失败或停止同样写一行原因。回带 `uncertain` 或 `unsent` 时不留便条，卡原样留着让用户看到出了问题。任务结束后 10 分钟（`TERMINAL_GRACE`）还没有便条，卡就按最后的样子转 `settled`；3 天还没结束的也一样。
- **按钮**：`bridge_dispatch_steer`、`bridge_dispatch_stop` 在 `ACTIONS` 里（不是 `bot_only`）。点击那一刻 `card_routing` 先按话题现在的状态换成**当前在跑（或排队）的最新一轮**（`dispatch_cards.click_job`），这一轮结束后又开了新一轮也不会落空；话题没有在做的任务时回一句“这个话题现在没有在做的任务”。任务进程活着时点击转给它，和任务卡上的补充、停止一样。
- **点了停止马上显示**：停止点击到达 Bridge 时在本进程记下（`dispatch_cards.stop_clicked`），下一次刷新就画“正在停…”，不等任务进程写记录；只在内存里，最多显示 `STOP_SHOWN`（600 秒）。
