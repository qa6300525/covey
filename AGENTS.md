# 仓库合并约定

名词以 [docs/glossary.md](docs/glossary.md) 为准：界面、提示词只用表里的中文名。

默认主干是 `main`，GitHub `ericxk/covey` 是准源。改动在分支上做；开发完成并跑完适用检查（见下文「怎么挑测试」）后，先同步最新 `main`，再快进合并进 `main` 并推到 GitHub，不 force 推送，也不覆盖别人的提交。在仓库管理员的机器上并行改这个仓库的话题，不自己 rebase、推 `main`：用 `python3 -B scripts/land.py submit --why "<原因>"` 交卷，它整批跑一次全量、绿了快进推 `main`；被打回就按结果里写的冲突文件或失败测试修好再交（[批量合入](docs/testing.md#批量合入)）。交卷和等结果都在前台跑，没等到就再前台跑 `land.py wait`，不 `sleep` 轮询。克隆配了合入后的钩子（`git config --get covey.land-hook` 非空，见同一节）时，合入后的钉版本和上线由钩子做，话题不再自己钉 `core.lock`、部署：合入了就收尾，回复里说改动随自动上线生效。`main` 有规则集保护：谁都不能强推或删除；只有仓库管理员能直接推，其他协作者（包括替他们干活的 Coding Agent）推自己的分支、向 `main` 开 PR，CI 全过且仓库管理员批准（`.github/CODEOWNERS`）后再合并。检查存在已确认的基线失败时，记录验证结果和限制，不把它说成全部通过。GitHub Actions（`.github/workflows`）在 `main` 上跑测试，红了先修。

贡献者和 Coding Agent 都照下面几条做：

1. **凭据不进仓库**：账号登录、令牌、SSH 配置、Codex 的 `auth.json` 等不写进代码、文档、测试和提交说明；测试用一看就是假的值。
2. **个人环境靠配置传入，代码里不写**：主机名、路径、账号、open_id、群 ID、节点清单放自己数据根（`COVEY_DATA_HOME`，见 [数据目录](docs/operations.md#数据目录)）里的配置文件或服务的环境变量（`COVEY_*`）。
3. **部署记录不进仓库**：`docs/` 只写对每个部署都成立的用法、规则和已知限制，例子里的路径用 `/absolute/...` 这类占位。
4. **不要把功能做成环境变量开关，默认配置全员打平**：成熟功能直接默认生效，所有部署共享同一套默认体验，不再引入“功能开关”“演示套餐”或按人头的开关补丁；个人偏好收进网页设置（`<状态目录>/main-thread.json`），依赖外部配置或依赖包的能力按配置存在与自动探测生效，整块按团队定制的能力做成[扩展](docs/architecture.md#扩展)。只有机器差异、路径、端口、网络代理、凭据路径、限额等部署与运行参数才用环境变量，新增前必须先人工归入 `tests/golden/concepts.json` 的 `env_categories` 白名单，否则 `scripts/concepts.py --check` 和 `--write` 都会拦截。
5. **公共核心的改动对所有使用者一致生效**：改锁、记录与状态、调度、投递、服务管理（见下文「最容易改坏的规则」）时，直接以默认配置为准验证全员一致体验，并跑全量；过渡期仅留给旧单测的 `legacy_test_only` 环境变量只减不增。
6. 部署照 [部署新版本](docs/deploy.md#部署新版本) 的步骤。
7. **设计方案先抽象共性**：围绕开源核心与可选[扩展](docs/architecture.md#扩展)的分工抽象出一类共性问题，不为个别使用者打个性补丁；功能重心放在网页工作台；各角色（管家、负责人、话题）不绑死单一 Harness，底层能力对支持的 Harness（Claude Code、Codex、Antigravity 等）拉齐。

## 概念清单

新概念可以加，但要登记进清单，改动里看得见。原定 2026-11-25 到 2026-12-09 的收敛期（期间不加新概念）已在 11-27 取消：仓库管理员说这些都是 bug，有 bug 就修，不卡收敛期。入口（管家、负责人、话题、网页开的话题）× Harness × 界面（飞书卡片、网页工作台）里的格照旧由 `tests/test_matrix.py` 一格一格核对。

- **什么算新概念**：新的环境变量或命令行参数、卡片按钮 kind、管家或负责人的 Bridge 工具、Harness、模型来源、名词表（[docs/glossary.md](docs/glossary.md)）里的词。清单在 `tests/golden/concepts.json`，`test_structure` 的 `ConceptFreezeTest` 核对，多一个、少一个都失败。
- **环境变量白名单（永久门禁）**：`tests/golden/concepts.json` 的 `env_categories` 给每个非系统环境变量归类（`deploy`、`credentials_ref`、`internal_runtime`、`compat_migrate`、`dev_only`，以及只减不增的 `legacy_test_only`）。即使不在收敛期，`scripts/concepts.py --write` 也拒绝自动收录未归类的新环境变量；新增非系统环境变量前必须先人工归类进 `env_categories`（不得新增进 `legacy_test_only`）。
- **加或去掉一个**：`python3 -B scripts/concepts.py --write` 把清单对齐代码，和改动一起提交。
- **以后要再定收敛期**：在清单里写回 `freeze`（`since`、`until`、`by`、`why`），期间 `--write` 不收 `approved` 里没登记的新概念（见 `scripts/concepts.py`）。

## 插件协议与规范同步（遇缺先升槽补规）

1. **新能力先查决策树**：写新插件前先读 [docs/plugins.md](docs/plugins.md) 的选型决策树与 [docs/plugin-protocol.md](docs/plugin-protocol.md)；现有能力槽能覆盖的，直接用 `python3 -B bin/covey_plugins.py new <id> --template <模板>` 起步。
2. **遇规范缺口先升槽补规，不塞变通补丁**：若现有能力槽、协议字段或模板装不下新需求，满足 [docs/plugin-guides/ecosystem-and-slots.md](docs/plugin-guides/ecosystem-and-slots.md) 的扩槽四门槛时，先改开源核心扩槽；否则用 `declarative` 技能、`mcp_servers` 或 `connector` 落地，不往核心塞单点特判。
3. **改协议必须四件套同批提交**：凡改动 `core/plugin_manifest.py`、`core/plugin_schema.py`、`core/plugin_rpc.py`、`service/plugin_dev.py` 或宿主 RPC 方法，必须在同一批完成：① 代码与测试；② 运行 `python3 -B scripts/plugin_schema_doc.py --write` 刷新 `docs/plugin-protocol.md`；③ 更新 `docs/plugins.md` 选型表、对应 `docs/plugin-guides/` 实战节与 `tests/golden/plugin_spec_map.json`；④ 补齐脚手架模板或 `validate` / `--conformance` 校验规则。缺任意一项 `test_structure` 的 `PluginSpecSyncTest` 会直接拦截。
4. **共性坑必须升级进机检**：审查或排查发现跨插件共性问题时，优先改脚手架模板或往 `covey/service/plugin_dev.py` 加一条 `validate` / `--conformance` 规则，不要只在文档里补一句口头提醒。

# 代码地图

先在这里找文件，再 `grep -n` 定位、按行号范围读。路径相对 `covey/`，`bin/` 只是入口壳。结构、数据流和不变量见 [架构与开发说明](docs/architecture.md)（先读[分层与包职责](docs/architecture.md#分层与包职责)、[一条消息的数据流](docs/architecture.md#一条消息的数据流)、[卡片点击的数据流](docs/architecture.md#卡片点击的数据流)），跨模块的分工见它的[代码位置](docs/architecture.md#代码位置)。

## 功能 → 从哪看起

| 功能 | 入口模块 | 文档 |
| --- | --- | --- |
| 收消息、路由、建任务 | `app/clicks/card_routing.py`、`app/topics.py`、`app/submission.py` | [一条消息的数据流](docs/architecture.md#一条消息的数据流) |
| 卡片按钮与点击 | `app/card_actions.py`、`app/clicks/card_routing.py`、`app/card_lanes.py` | [卡片点击的数据流](docs/architecture.md#卡片点击的数据流)、[cards.md](docs/cards.md) |
| 谁被服务、群聊（私聊与群聊均默认直接开工 `app/launch/launch_submit.py` 的 `start_at_once`，群自己开放）、别人私聊时回一句、群里 @ 时带上前面的聊天 | `app/access.py`、`core/groups.py`、`app/panels/strangers.py`、`app/panels/group_context.py` | [谁被服务](docs/architecture.md#谁被服务) |
| 管家 | `app/butler/butler.py`、`core/butler.py`、`core/placement.py`、`app/butler/butler_tools.py`；跑在哪个 Harness `app/butler_harness.py` | [butler.md](docs/butler.md) |
| 辅助模型：后台的一问一答（分流、整理专项和整理时补的话题要点、记忆自己长；看看、整理记忆只按规则）的唯一出口，设置里一项（自动跟随管家 / 点名 / 不用模型），熔断、拒绝冷却和最近一次记在 `assist-state.json` | `app/assist.py`（`route`、`ask`、`judge`、`on_settings_changed`）、`core/assist.py`（记录、原因码）、`app/butler/track_judge.py`（只管怎么问，每问现起一个进程）、`backends/codex/judge.py`、`backends/agy/judge.py`、`core/one_shot.py` | [配置 · 辅助模型](docs/configuration.md#辅助模型) |
| 话题与回带 | `app/butler/butler_topics.py`（新话题的 Harness、模型、预算在 `app/butler/butler_model_choice.py`；请求幂等账本 `core/butler_opened.py`）、`app/butler/butler_relay.py`、`app/butler/relay_targets.py`、`app/butler/relay_send.py`；停住卡的原因、按钮和点击 `app/butler/relay_stops.py` | [butler.md](docs/butler.md) |
| 引用卡片接着说（顶层引用结论卡、问题卡副本等直达话题的那句话上的表情） | `app/butler_reactions.py` 的 `top_message`、`top_queued` 等，接入点在 `app/submission.py`、`app/steer/steering.py`、`app/questions/questions.py`、`app/questions/held_notes.py`、`app/clicks/task_controls.py` | [引用卡片接着说的表情](docs/architecture.md#引用卡片接着说的表情) |
| 看板、Pin、手上的事；结果收件箱的层（待拍板、报错停住、已生效可用、排队上线中，网页话题条目的 `delivery_state`、手上的事结果行的阶段标签） | `app/panels/pins.py`、`app/panels/status_cards.py`、`app/panels/overview.py`、`core/board_read.py`；`core/delivery_state.py`（`Looker` 在后台线程里量提交走到哪，阶段只从 `core/delivery_pipeline.py` 的 `topic_stage` 来） | [手上的事](docs/usage.md#手上的事)、[配置](docs/configuration.md#手上的事与话题看板) |
| 等用户的账（各处“等你”的同一个数）与对账补卡 | `app/panels/owner_ledger.py`（`of`：看板、手上的事、早晚汇总、网页都从它数；`Reconcile`：缺的问题卡补发）、`core/owner_ledger.py`（条目、`owner-ledger.json`、补发次数）、诊断 `service/doctor.py` 的 `ledger_row`、`bin/covey_ledger.py` | [等用户的账](docs/architecture.md#等用户的账) |
| 整理专项与话题要点 | `app/project/project_tidy.py`（`ProjectTidy` 协调器：`__init__` 里组装下面各部件，自己管线程和话题要点收集；部件不继承、只调更下面的）、`app/project/tidy_facts.py`（记录读写的纯函数，最底层）、`app/project/tidy_state.py`（共享状态 `busy`/`progress`/`counted`/`handed`）、`app/project/tidy_words.py`（话题在卡上的字样与链接）、`app/project/tidy_apply.py`（照办：建、归进、移出、合并、拆、收起）、`app/project/tidy_proposals.py`（提议新专项、提议卡与跟着归并更新）、`app/project/tidy_run.py`（定时/手动整理与整理卡）、`app/project/tidy_clicks.py`（卡片点击，`claim` 是入口）、`app/project/tidy_web.py`（网页面板）、`app/project/project_sorter.py`（小模型读什么、补要点）、`core/topic_gist.py`（话题要点）、`core/project_proposals.py`（提议与用户的决定）、`cards/project_proposal.py`、`app/project/projects.py` 的 `gather`、`app/project/project_members.py` 的 `join_topic`/`leave_topic` | [projects.md](docs/projects.md#整理专项)、[配置](docs/configuration.md#整理专项) |
| 专项：负责人、专项卡、停住后问用户、满额腾位置、话题转给管家、负责人用哪个 Harness、负责人话题串 | `core/projects.py`、`app/project/project_lead.py`、`app/project/lead_harness.py`（负责人的 Harness、模型和预算：新建时选、专项卡与网页换配置）、`app/project/project_tools.py`、`app/project/project_loop.py`（`make_room`）、`app/butler/butler_asks.py`、`app/project/project_cards.py`、`cards/project_card.py`、`app/project/triage.py`、`core/project_memory.py`、`core/project_library.py`；负责人话题串 `app/project/lead_thread.py`、`core/placement.py` 的 `thread_card` | [projects.md](docs/projects.md)、[架构 · 专项](docs/architecture.md#专项) |
| 多参与者协作：轮次来源、交付归属、协作的状态表；执行闭环（发起、咨询通道、派发、落账、续接、到期、停止、对账）和咨询轮的硬只读 | `core/turn_source.py`（来源、行为表 `behavior`、`refusal`、来源等级 `provenance`）、`core/collab.py`（`route`、状态表、限额、幂等键、通道和消息 id）；来源闸在 `app/turns/job_dispatch.py` 的 `refuse_source` 和 `app/turns/worker.py` 开跑前；`core/collab_records.py`（记录）、`app/collab/collab_flow.py`（`Collaboration`：线程、检查点的 `collab_ask`、`start`/`clarify`/`stop`）、`app/collab/collab_checks.py`（预检）、`app/collab/collab_channel.py`（通道、分叉、咨询轮的文字）；硬只读 `CONSULT`：`app/turns/tool_limits.py`、`backends/claude/argv.py`、`backends/codex/consult.py` | [多参与者协作](docs/architecture.md#多参与者协作开发中默认关)、[执行闭环](docs/architecture.md#执行闭环) |
| 负责人对照目标跟进：目标检查表和收尾门禁、项目简报（背景、动作）、回执合批、不重复转述、咨询轮计进专项预算、替用户答题的依据校验 | `core/project_checklist.py`（条目、协作缺口、`unmet`、`apply`）、`core/project_actions.py`（动作、`state`、`attach`）、`app/project/project_tools.py`（`project_checklist`、`checklist_gate`、`project_answer`、`project_goal` 的背景、开话题带 `action`/`item`）、`app/project/triage.py`（`grounds`）、`app/project/project_lead.py`（`COLLAB_RULES`、`brief_block`、`checklist_block`、`inbox_block`）、`app/project/project_loop.py`（`settling`、`told_already`、`consult_tokens`） | [负责人对照目标跟进](docs/projects.md#负责人对照目标跟进)、[分流的依据](docs/projects.md#分流的依据) |
| 网页工作台（配了 `COVEY_WEB_CONFIG` 自动启用） | `core/web_sync.py`、`app/web/web_sync.py`、`app/web/web_collect.py`、`app/web/web_ops.py`、`app/web/web_settings.py`（设置页：每行怎么列 `cards/settings_rows.py`、选了存什么 `app/web/web_rules.py`，设备和代答两页 `app/web/web_panels.py`）；换配置 `app/web/web_switch.py`，附件 `app/web/web_files.py`，管家和负责人的会话体检 `app/web/web_session.py`；网页登录确认卡 `app/web/web_login.py`、`cards/web_login.py`；自托管网页进程 `service/web_selfhost.py`（Manager 的 `ensure_selfhost`，配了 `COVEY_WEB_SELFHOST_DIR` 自动托管） | [web.md](docs/web.md) |
| 到点回来看与条件回看：话题约好几点再看一次，到点 Bridge 排一轮；带检查命令时 Bridge 隔几分钟自己跑、满足就提前叫醒 | `app/panels/revisits.py`（线程、`after_runner`、`silent`、看板的行；条件回看的 `checks_allowed`、`watch`、`found`、`wake_text`、`close`）、`core/revisits.py`（记录）、`core/revisit_checks.py`（检查的写法、判断、跑命令）、`cards/board.py` 的 `revisit_blocks` | [到点回来看](docs/usage.md#到点回来看)、[条件回看](docs/usage.md#条件回看) |
| 周期任务：按规则（工作日 09:00 或“条件满足时”）到点或条件满足时起管家一轮，由管家判断交给谁；上一次（含管家交出去的那一轮）没跑完跳过、停机错过只补最近一次 | `app/panels/schedules.py`（线程、`save`/`remove`、网页的 `view`、管家工具 `schedules_list`/`schedule_set`；条件触发的 `watch`、`found`、`check_for`）、`core/schedules.py`（规则、中文写法、下一次、记录、`check_of`）、`core/revisit_checks.py` 的 `edge`、来源 `core/turn_source.py` 的 `SCHEDULE`、网页 `app/web/web_sync.py` 的 `push_schedules`、`app/web/web_ops.py` 的 `schedule_save`/`schedule_remove`、`web/client/src/cv/schedules.ts` | [周期任务](docs/usage.md#周期任务)、[web.md](docs/web.md) |
| 早晚汇总（时间在网页设置「模型」页调整） | `app/panels/digest.py`、`cards/digest.py`；“记忆：待审核 N 条” `app/panels/digest.py` 的 `review_view`，“本周找你” `app/panels/weekly_usage.py` 的 `reached`；「专项」一组 `app/panels/digest.py` 的 `progress_view`（进度一行 `app/project/project_facts.py` 的 `progress_line`，专项卡、管家快照、网页专项条目同一句） | [早晚汇总](docs/usage.md#早晚汇总)、[配置](docs/configuration.md#早晚汇总) |
| 启动卡与主目录（话题都从主目录启动，不再开工前选工作区）；常用路径 | `app/launch/launch.py`、`app/launch/launch_submit.py`（`home_binding`）、`app/launch/model_picker.py`、`app/launch/directory_picker.py`；主目录 `core/home.py`、每轮的主目录段 `app/turns/home_turn.py`；常用路径 `core/repomap.py`（`repos.json`、渲染成 `repos.md`，`bin/covey_repo.py`）、一个话题用到的仓库 `core/topic_repos.py`、`app/turns/repos_turn.py`；旧话题绑着的工作区照旧能续 `core/workspaces.py` | [开始一个任务](docs/usage.md#开始一个任务)、[主目录与常用路径](docs/usage.md#主目录与常用路径) |
| 直答话题（`/agent`）：不经管家单开话题、不出启动卡和任务卡，表情加 Markdown 答案，话题串里 `/stop` | `app/clicks/agent_command.py`（`AgentCommand.take`，接入点 `app/clicks/card_routing.py`）、`core/agent_command.py`、`core/placement.py` 的 `ANSWER_ROLE`、`aside`、`Row.plain`，`app/turns/saved_send.py` 的 `plan`（`plain`）、`app/butler/quiet_delivery.py`、`app/submission.py`（直接开工、不收补充） | [直答话题](docs/usage.md#直答话题)、[放置表](docs/butler-internals.md#放置表) |
| 任务卡与执行过程；回复里提到的文件、提交号和测试结果不调模型核对一遍（实查观测，只记不拦） | `app/clicks/cards.py`、`app/clicks/task_card.py`、`core/trace.py`、`cards/streaming.py`；实查 `core/fact_check.py`（`app/turns/worker.py` 结算后调） | [cards.md](docs/cards.md)、[执行指标口径](docs/architecture.md#执行指标口径) |
| 问题卡与回答；什么时候问（按代价分三档：一档五类高危与用户明说照常问，二档高代价开工前合成一卡问清，三档低代价按推荐直接做；方案先交完整的） | `app/questions/questions.py`、`app/questions/native_questions.py`、`app/questions/checkpoint_questions.py`、`app/answers.py`（提交回答 `with_note`）、`cards/question_cards.py`；问不问 `core/checkpoint.py` 的 `ASK_RULE`、`ASK_TIERS`、`PLAN_RULE`，派活那头 `core/butler_tool_specs.py` 的 `ASK_NOTE`、`app/butler/butler_handoff.py` 的 `lead_note`，交回用户决策 `core/project_gates.py` 的 `left_to_owner`；问得多不多 `scripts/question_stats.py`；低风险卡缺不选的代价、首轮没给方案先退回补一次 `core/question_gate.py`（检查点的卡 `app/turns/question_bounce.py`，原生提问 `NativeQuestions.sent_back`，负责人 `project_ask`） | [问题与回答](docs/architecture.md#问题与回答)、[问题卡退回](docs/architecture.md#问题卡退回)、[问题卡问得多不多](docs/operations.md#问题卡问得多不多) |
| 夜间自动推进（默认关，网页设置里开；夜间免打扰时段里，题目写明允许的问题卡过了等待时间按推荐项继续） | 判定与盖时间 `core/night_auto_advance.py`（`refusal` 允许名单、`stamp`、`on_show`、`verdict`），后台线程 `app/panels/night_auto_advance.py`，盖时间在 `app/questions/native_questions.py` 的 `register`，提交 `app/answers.py` 的 `submitted_answer`（`FIELD`），提示词 `core/checkpoint.py` 的 `NIGHT_AUTO_RULE`，设置行 `cards/settings_rows.py` 的 `NIGHT_AUTO_ADVANCE` | [夜间自动推进](docs/usage.md#夜间自动推进) |
| 超时提醒（默认关，网页「设置 → 托管与等待」里开；等你本人回、不会自动推进的问题卡超时提醒一次，免打扰里不发，一次找到几张合成一条） | 判定、账本与文案 `core/wait_remind.py`（`due`、`claim`、`release`、`words`），后台线程 `app/panels/wait_remind.py`，设置行 `cards/settings_rows.py` 的 `WAIT_REMIND`；网页「托管与等待」最近 7 天自动推进的单子 `app/web/web_autonomy.py`，网页停下来、改选 `app/web/web_ops.py` 的 `auto_control` | [超时提醒](docs/usage.md#超时提醒) |
| 改外观先选样张、UI 拍板记录（改卡片和网页的样子之前先出 2~3 版让用户点选；定下的规则逐条机检） | `core/ui_samples.py`（选项的 `sample`：登记时读一次、清成点不动的）、`cards/question_cards.py` 的 `sample_blocks`、`fitted`、`scripts/ui_samples.py`（`golden` 取现在的样子、`check` 照 Bridge 的读法查）、`tests/test_ui_rules.py`（`MATRIX`：每条规则 × 管家、负责人、话题、专项的话题、网页开的话题） | [UI 规范 · 改外观先选样张](docs/ui.md#12-改外观先选样张)、[拍板记录](docs/ui.md#13-拍板记录) |
| 补充 | `app/steer/steering.py`、`core/deliveries.py`、`core/steer.py` | [补充投递](docs/architecture.md#补充投递) |
| 用户撤回或编辑消息 | `app/steer/source_watch.py`（读回、停止、补充）、`core/source_book.py`（登记的消息）、`cards/source_note.py` | [撤回与编辑](docs/architecture.md#撤回与编辑) |
| 换配置；管家和负责人的批量换配置（`topics_switch`，发卡让用户确认）；点名配置要有依据（`basis`） | `app/launch/harness_switch.py`、`app/binding.py`、`app/launch/switch_handoff.py`；批量 `app/butler/batch_switch.py`、`cards/batch_switch.py`；依据 `app/butler/config_basis.py`（`app/butler/butler_tools.py` 的 `refusal` 里核对） | [话题中途换配置](docs/architecture.md#话题中途换配置)、[点名配置的依据](docs/butler.md#点名配置的依据) |
| 回退一步（Claude） | `app/launch/rewind.py`、`backends/claude/rewind.py` | [回退一步](docs/architecture.md#回退一步) |
| 结果、投递与重投 | `app/turns/turn_settle.py`、`app/turns/worker.py`、`app/turns/turn_delivery.py`、`app/turns/redelivery.py`、`app/turns/outbox.py` | [结果授权与投递](docs/architecture.md#结果授权与投递) |
| 失败、恢复与自动重试 | `core/recovery.py`、`core/failure.py`（原因和下一步）、`app/turns/recovery_cards.py`、`app/turns/auto_retry.py`；「复制诊断」`app/turns/diag_summary.py`；管家一轮的请求挂住时停下它、让后来的话先跑 `app/butler/unstick.py`；网页上的同名按钮 `app/web/web_ops.py` 的 `recover`、`app/web/web_turns.py` 的 `failure_of` | [中断与恢复卡](docs/architecture.md#中断与恢复卡) |
| 账号与额度：额度快照、来源（扩展的 `quota_sources` 钩子、`quota-sources.json` 的命令和网址）、Antigravity 多账号（配了两个号才开）、按快照写的失败说明和到点接着做 | `core/quota.py`（格式、`Store`）、`core/quota_sources.py`、`app/panels/quota_watch.py`（线程）、`app/turns/quota_failure.py`、网页「账号与额度」和「刷新」`app/web/web_quota.py`、飞书提醒 `app/panels/quota_notice.py`、额度很久才恢复的话题到点说一句 `app/panels/quota_return.py`、`backends/agy/accounts.py`、`backends/agy/account_homes.py`（`bin/agy_as.py`）、`app/turns/auto_retry.py` 的 `QUOTA` | [quota.md](docs/quota.md) |
| 机器人菜单与斜杠命令（含 `/p` 与活跃 Top 5 专项直达；飞书设置卡已下线，旧菜单键 `app/panels/bot_menu.py` 的 `RETIRED_KEYS` 只回一句去网页改） | `app/panels/bot_menu.py`、`app/menu_panel.py`、`core/app_manifest.py`、`feishu/slash_commands.py`、`core/project_slash.py`、`app/project/project_slash.py`、`feishu/events.py` | [机器人菜单](docs/usage.md#机器人菜单) |
| 欢迎卡（新部署只发一次）和 `./install` 等第一句回答 | `app/panels/welcome.py`、`cards/welcome.py`、`core/welcome.py`（记录、`first_answer`）、`service/installer.py` 的 `wait_answer` | [第一次使用](docs/usage.md#第一次使用)、[第一个回答](docs/install.md#第一个回答) |
| 代答 | `app/proxy/proxy.py`（批次）、`app/proxy/proxy_intake.py`（收消息）、`app/proxy/proxy_topics.py`（联系人话题）、`app/proxy/proxy_commands.py`（查找、群成员）、`app/proxy/proxy_send.py`（读回和发送器接口；发送器 `extensions/covey_internal/proxy_sender.py`、`extensions/covey_internal/proxy_login.py`）、`core/proxy.py` | [proxy.md](docs/proxy.md)、[代答](docs/architecture.md#代答) |
| 用户的原则 | `core/principles.py`（`entries`、`delete`）、`app/prompts.py` 的 `principles_block`、`Runs.principles`/`Runs.owner_turn`（`app/turns/runs.py`）、`app/butler/butler_tools.py` | [butler.md](docs/butler.md) |
| 知识条目与历史搜索：管家“记一下”的规则和查以前做过的事的顺序、旧会话调旧名 `knowledge_*` 工具照常执行、晚间汇总的“新记的知识”、网页设置页「记忆」条目里的知识条目 | `core/knowledge.py`、`app/prompts.py` 的 `knowledge_rules`（规则）和 `knowledge_block`、`app/butler/butler_memory.py` → `app/butler/butler_knowledge.py`（旧名工具）、`app/panels/digest.py` 的 `knowledge_view`、`app/memory/knowledge_turn.py`、`app/memory/knowledge_collect.py` | [butler.md](docs/butler.md#知识库)、[配置](docs/configuration.md#知识条目与历史搜索) |
| 记忆：规矩、资料、决定三类，范围是全局、专项、话题 | `core/memstore.py`（存储）、`core/memory.py`（读口：条目、编号、范围上限）、`core/topic_memory.py`（话题的记忆）、`core/memory_gate.py`（用户的话写进来的唯一口 `write`）、`app/memory/memory_proof.py`（原话出处核对）、`app/memory/memory_turn.py`（每轮的规矩块 `block`、尾部的决定和资料 `tail`、全局资料 `pool_of`、决定 `decisions_of`、写进记录的 `memory_ids` `record`、纠正规则 `fix_rule`）、`app/memory/memory_picks.py`（管家和负责人派活时挑给话题的资料）、`app/memory/memory_collect.py`（一轮结束后记下 `memory`、作废 `memory_void`，“不对”点击 `undo`）、`app/prompts.py` 的 `memory_block`、`cards/answer_card.py` 的 `memory_element`、`app/turns/answer_cards.py` 的 `put_memory`、`core/memory_words.py`（回复里的短码换成标题）、答案卡上的「采纳」`app/memory/memory_collect.py` 的 `AcceptLine`、网页「记忆」`app/web/web_memory.py`（一页式，v45 各键与 16 个动作，`batch` 是记忆画布一次存的一批改动：先全量校验再落盘、同一个撤销码整批撤销，`batch_plan`；推送 `app/web/web_sync.py` 的 `push_memory_center`）；待审核 `core/memory_review.py`（只收推断全局和放行类，外加回滚冲突、旧版迁移、常用路径建议和 AGENTS.md 建议：本机环境不进全局记忆，`core/memory_gate.py` 的 `local_env`；14 天过期由 `core/memstore.py` 的 `upkeep` 每天关）；整理记忆 `app/memory/memory_tidy.py`（每天按规则只收资料和决定，规矩一条不收；晚间汇总上能撤销，`cards/digest.py` 的 `memory_elements`），“用过”只认 `memory_used`、`show`、问前查重命中（`core/memory_usage.py`） | [butler.md](docs/butler.md#记忆)、[配置](docs/configuration.md#记忆) |
| 记忆自己长：每轮之后读用户的话、查记忆；每周一次看反复说的和能收起的 | `app/memory/memory_learn.py`（`after_turn`：用到的编号、读原话记下，经 `core/memory_gate.py` 的 `write` 写入）、`app/memory/memory_weekly.py`（`hear` 听到的、`run` 每周一次：`repeats` 反复说的进待审核 `learn`+`repeat`，`check` 体检出收起建议 `archive`；整理记忆的线程 `MemoryTidy.round` 调它；一次性的机械修补两处都不记 `core/memory_gate.py` 的 `one_off_fix`）、`core/memory_search.py`（`bin/covey_memory.py search`）；Harness 自己的记忆在代答里关掉：`backends/claude/argv.py` 的 `turn_env`、`backends/codex/appserver.py` 的 `keep_out_of_memories` | [butler.md](docs/butler.md#记忆自己长)、[配置](docs/configuration.md#记忆) |
| 已下线功能的旧卡片（点了只回一句已下线，如敏感词脱敏、独立复核、记忆的“升为全局”和专项卡上删记忆、汇总里的“记下”、整张飞书设置卡上的按钮） | `app/card_actions.py` 的 `MOVED_CARDS`（`MEMORY_RETIRED`、`WORKSPACE_KINDS`、`SETTINGS_KINDS` 等几组）、`app/clicks/card_routing.py` 的 `moved_card` | [已下线的功能](docs/legacy.md) |
| 官方拒绝与停止 | `app/turns/policy_guard.py`、`core/model_policy.py`、`backends/claude/policy.py`；cyber/bio 拒绝换旧模型重试一次 `app/turns/policy_retry.py` | [policy-stop.md](docs/policy-stop.md) |
| 任务进程与 `runs/` 协议 | `app/turns/detached.py`、`app/turns/runner_spawn.py`、`app/runner_ipc.py`、`app/turns/runner.py`、`core/run_dir.py` | [排队与任务进程](docs/architecture.md#排队与任务进程)、[跨版本检查](docs/testing.md#任务进程协议与跨版本检查) |
| 记录、状态与锁 | `core/jobs.py`、`core/statuses.py`、`core/store.py`、`core/locks.py`；本机实时通道（设了 `COVEY_LOCK_ROOT` 自动启）`core/live_channel.py`、`core/live_book.py`、`app/turns/live.py`，网页和看板读的小文件 `core/file_cache.py` | [状态与并发](docs/architecture.md#状态与并发)、[本机实时通道](docs/runtime-locks.md#本机实时通道) |
| Harness 与后端；同一账号的供应商只列一次 | `core/harness.py`、`core/roster.py`、`core/providers.py`、`backends/<名字>/bridge.py`；`core/same_account.py`、`app/launch_models.py` 的 `fold_same_account` | [Harness 接口](docs/architecture.md#harness-接口)、[harnesses.md](docs/harnesses.md) |
| Skills（`./scripts/install_skills.sh` 把 `skills/*` 同步给 Codex 和 Claude Code；每个一个目录：`SKILL.md` 加 `agents/openai.yaml`） | `skills/harness-bridge-onboarding/`（带新人装机器人）、`skills/change-walkthrough/`（大改动的一页走读） | [deploy.md](docs/deploy.md) |
| 扩展（`COVEY_EXTENSIONS` 或 `extensions/enabled` 启用的包，核心不按名字引用；扩展自带 README） | `core/extensions.py`（manifest 并进 `core/roster.py`、`core/providers.py` 的表，`features(app)` 并进 `app/unified.py` 的 `self.features`） | [扩展](docs/architecture.md#扩展) |
| v1 插件体系：静态清单与权限摘要、受限配置表单、双向 NDJSON RPC 与 8 态监管、模型网关与后台告警槽、6 套脚手架与 V01–V10 校验、协议自动文档 | `core/plugin_manifest.py`、`core/plugin_schema.py`、`core/plugin_rpc.py`、`core/plugin_store.py`、`core/plugin_market.py`、`core/plugin_inject.py`、`core/plugin_gateways.py`、`app/plugins/supervisor.py`、`app/plugins/auth_flow.py`、`app/plugins/manager.py`、`app/plugins/plugin_alerts.py`、`app/channels/subprocess_adapter.py`、`app/web/web_plugins.py`、`service/plugin_dev.py`、`service/plugins.py`、`scripts/plugin_schema_doc.py`、`scripts/pack_plugin.py` | [plugins.md](docs/plugins.md)、[plugin-protocol.md](docs/plugin-protocol.md) |
| 设备通道：话题从主目录经 `covey device` 用别的设备，护栏、审计、收割都在底座里 | `core/device_access.py`（底座与护栏 G1–G7，G4 危险命令硬拦与 `--approved` 核对）、`core/device_cli.py`（`covey device`，`bin/covey_device.py`）、只读轮的设备工具 `core/device_tools.py`（`bridge_workspace` 服务 `backends/codex/workspace_reader.py` 里，Antigravity、Claude Code 不带 `--root`）、`app/turns/repos_turn.py` 的 `start_devices`/`settle_devices`、设备端 `core/device_shim.py` 的 `exec` 标记与 `reap`；Codex 原生快路（可写设备挂成 Codex 的执行环境）`core/device_native.py`、`backends/codex/device_home.py`、`backends/codex/bridge.py` 的 `native`/`keep_devices`；开到设备上的旧入口已下线，旧话题续接要的底层 `core/device_link.py`、`core/device_shim.py` 的 `spawn`/`attach`/`reap` 留着 | [设备通道](docs/architecture.md#设备通道)、[Codex 原生快路](docs/architecture.md#codex-原生快路) |
| 节点与机器状况（`COVEY_NODE_LISTEN`） | `core/node_agent.py`（设备和本机上常驻的节点）、`core/nodes.py`（名单、口令、记录）、`core/node_rules.py`（告警规则）、`app/nodes/node_gateway.py`（TLS 服务）、`app/nodes/node_alerts.py`、`app/nodes/nodes.py`、`cards/node_cards.py` | [节点](docs/architecture.md#节点默认关)、[配置](docs/configuration.md#节点与机器状况) |
| 常驻浏览器：开发机上一直开着的无头 Chromium，每个话题一个页面、共用登录资料；三态驾驶权、请人接手和改数据前确认；话题每轮带 `bridge_browser` 浏览器工具（三家 Harness 一样）；扩展的一次性浏览在它运行时交给它；网页签的两档（直连实时通道：只听 127.0.0.1 的 WebSocket、一次性令牌和来源校验、两帧确认流控；看进度：同步链路传变了的画面、发件操作 `browser_op`）和请人接手提醒 | `service/browser_host.py`（服务，`bin/covey_browser.py`）、`service/manager.py` 的 `ensure_browser`、`core/browser_drive.py`（驾驶权、`write_reason`）、`core/browser_mcp.py`（工具，`bin/covey_browser_mcp.py`）、`core/browser_client.py`（目录、客户端、`mcp_server`、`origin_of`）、注入 `app/turns/runs.py` 的 `_inject_browser`；MCP 的 JSON-RPC 帧 `core/mcp_stdio.py`；直连实时通道 `service/browser_live.py`（`Tickets`、`admit`、`Screencast`、`LiveServer`）；网页签的 Bridge 一侧 `app/web/web_browser.py`（`browser` 条目、令牌、看进度的帧、`op`），发件 `app/web/web_ops.py` 的 `browser_op`，网页服务端 `web/server/modules/workbench/workbench.browser.ts`；请人接手提醒 `app/turns/browser_waits.py`（接在 `app/turns/worker.py` 的任务监视上）；双通道实测和验证页 `scripts/browser_live_check.py`、`scripts/browser_live_page.html` | [browser.md](docs/browser.md)、[web.md 数据约定 v94](docs/web.md#数据约定-v94网页签) |
| 维护与备份 | `core/maintenance.py`（规则表在 `core/maintenance_rules.py`，备份在 `core/backup.py`）、`app/stale.py`、`core/migrate.py` | [备份、归档与维护](docs/operations.md#备份归档与维护) |
| 服务、看门狗、诊断 | `service/manager.py`（停了告诉用户 `service/down_notice.py`）、`service/boot.py`、`service/memguard.py`、状态目录写不进与慢锁慢读 `core/storage_watch.py`、`app/panels/storage_alerts.py`、`service/doctor.py`（终端里的中文摘要 `service/doctor_words.py`；多部署的运维基线：agy 的中途汇报配置、同一数据根几个机器人互相干扰、版本落后与定时自动升级 `service/doctor_baseline.py`） | [服务组成](docs/operations.md#服务组成)、[troubleshooting.md](docs/troubleshooting.md) |
| 安装与日常升级（`./install`、`scripts/upgrade.sh`）；网页上升级和定时自动升级（网页设置「版本与更新」里配置）；升级不丢配置（`--allow-dropped-config`） | `core/dropped_config.py`（部署预检 `pre.dropped_config`、诊断的 `dropped_config`）、`service/installer.py`（默认工作区、服务环境里再探测一次、收尾几行、停下时的下一步、尽力装飞书 SDK `ensure_feishu_sdk` 供自动启用、写 `upgrade.json`）、`service/install_probe.py`；`scripts/upgrade.sh` 套 `scripts/deploy_bridge.sh`（`--status`，网页跟着升级 `service/web_upgrade.py`，机器上的 lark-cli 跟着升级 `service/lark_cli_upgrade.py`，扩展的安装器也用它）；`app/panels/self_upgrade.py`（`upgrade.json`、查和升级）、`app/panels/auto_upgrade.py`（每天到点、遇忙推迟、不强切不回滚）；交付进度（合入到本机和网页生效各走到哪、Bridge 和网页是不是同一版，只读本机文件和本地 git）`core/delivery_pipeline.py`，进度文件见 [deploy.md 交付进度文件](docs/deploy.md#交付进度文件) | [install.md](docs/install.md)、[日常升级](docs/deploy.md#日常升级)、[lark-cli 跟着升级](docs/deploy.md#lark-cli-跟着升级)、[定时自动升级](docs/deploy.md#定时自动升级) |

## 模块表

每个模块一句话的说明在 [docs/code-map.md](docs/code-map.md)：按文件找代码时 `grep -n` 那份表，不用整份读。它由 `python3 -B scripts/code_map.py --write` 从各模块 docstring 的首句生成，不要手改；`test_structure` 的 `CodeMapTest` 核对表格和生成结果一致。

## 最容易改坏的规则

括号里是 `docs/architecture.md` 讲它的那一节，标 `cards.md` 的在 `docs/cards.md`。

1. 持记录锁不发网络请求：锁内存意图（`submitting`），锁外发，不确定转 `uncertain`，从不自动重发（主要记录与锁）。
2. `LOCK` 不跨飞书调用持有，持 `LOCK` 时不能申请 `topic_lock`（两者都在 `core/locks.py`；主要记录与锁）；读 `topic.json`、别名和工作区列表不持 `LOCK`、`_LOCK`，只有写才持（NFS 上一次打开能挂住几分钟）。
3. 已发卡片的 CardKit 写从 `reserve` 取 sequence，不回退不复用；发送都经 `Messenger`，任务卡只由 `Cards` 写（卡片 sequence）。
4. 状态只按 `JOB_TRANSITIONS`、`QUESTION_TRANSITIONS`、`NEXT`（限流自动重试 `auto_retry.py` 的 `AUTO_RETRY_TRANSITIONS`，安全拒绝换模型重试 `policy_retry.py` 的 `POLICY_RETRY_TRANSITIONS`）前进，终态不回退（状态）。
5. 只发经 `verified_reply` 保存并授权的回复；重投只发保存的正文，不跑模型（结果授权与投递）。
6. `RunHandle` 的写不自动重放：`SteerRefused`/`SteerNotReady` 是没发出，其他异常是可能已送达（一次运行）。
7. 后端不导入 `app/`、`feishu/`、`cards/`，也不导入别的后端（`backends/gateway` 除外），`TYPE_CHECKING` 下也不；扩展里隔离解释器导入的 `core/` 模块只用标准库（清单在扩展自己的结构测试里）；`__init__.py` 为空（硬约束）。
8. 新按钮 kind 先进 `ACTIONS`（带认领它的 `handler`），会建任务的设 `bot_only`；任务进程只改本任务的卡和记录（`cards.md` 添加一个卡片按钮）。
9. 表单变化时整卡替换；卡片 JSON 变了（`tests/golden/cards.json` 有 diff）要真实客户端验收（`cards.md` 卡片的客户端限制）。
10. **分层兼容**：
    - **对外与持久契约（必须兼容）**：现网 `harnesses.json` 仍能解析（删功能时保留它写着的选项，如 `--claude-transport stream-json`）；`runs/<任务键>/` 与旧 release 的任务进程双向兼容；旧状态记录可读；已发卡片的按钮 kind 不崩溃、不悄悄开工；旧环境变量 `LARK_BRIDGE_*` 保留。
    - **仓内模块接口（不堆历史包袱）**：内部函数和模块结构按当前设计直接重构，不为了“万一有人调”长期留冗余兼容垫片；确需跨一版过渡的兼容分支必须写明 `# compat: <consumer> until vX.Y` 并在到期后清理。
11. 谁被服务只经 `app/access.py`（`Runtime.access`）：消息 `admit`、点击 `allows`、使用者专属 `is_owner`（菜单点击也用它），别处不比较 open_id（代答用 `owner_user_id` 认用户自己发的消息，不算）；群里的查询不在记录锁内（谁被服务）。

## 写代码的品味

改代码和合入前同时守住下面 8 条（增量脚本 `scripts/code_taste_check.py` 会在交卷时检查）：

1. **外边界一次校验，内部信任契约**：在入口（配置、IPC、事件、JSON 解析）把字段与类型整理成明确结构，内部函数不再叠满屏 `.get()` 瀑布或无依据的多别名 `or` 回退（环境变量入口的双名兼容除外）。
2. **不拆单调用短助手**：1–3 行且全文件只调用一次的逻辑直接内联，不为“看起来整洁”拆成满屏私有 `_helper`。
3. **不静默吞错**：内部链路不写无日志的 `except Exception: return None`；外边界做故障隔离时，必须记日志或返回明确错误。
4. **类型与不可变结构清楚**：优先用 `dataclass(frozen=True)` 和明确类型表达数据契约；不可变数据类不带可变 `list`/`dict` 默认字段。
5. **生产代码不藏测试钩子**：不为单测往业务类构造函数硬塞 `sleep`/`clock` 等可选 `Callable` 参数，也不在主路径里用 `isinstance` 识别测试替身；测试通过 `mock.patch` 注入。
6. **截断与丢弃必须显式标出**：列表、日志、文本切片截断时补省略号或剩余条数，不静默截尾。
7. **保持函数浅层扁平**：用提前返回减少嵌套，参数不超过 10 个，少于 4 个参数时不机械加裸 `*,`。
8. **注释写给仓库协作者看**：说明“为什么这样设计”而非复述代码；生产代码注释和 docstring 不写进内部话题号、批次代号或临时任务编号（如 `T1234`、`WAVE12`、`W1-A`、`P0-1`）。

## 怎么挑测试

详见 [测试与验收](docs/testing.md)。

- 开发中只跑 `python3 -B scripts/test_map.py run --why "<原因>" [路径…]`：按改动的函数选模块，记进台账（`BRIDGE_TEST_LEDGER`）。
- `run`、`build` 每个测试模块一个子进程，`--jobs` 个并行（默认按容器 CPU 配额算、最多 12，`--jobs 1` 逐个），上次超过 90 秒的模块按用例分片；子进程的编译文件缓存在 `/dev/shm`，全机测试槽排队（`scripts/test_host.py`，[机器资源](docs/testing.md#机器资源并发编译缓存和测试槽)）；测试的输出不显示，失败和错误照 unittest 格式列出。
- `run`、`build` 失败的模块不超过 4 个时，自己把它们重跑一次（和 CI 一样），第二次过了就算过，第一次失败的用例记进台账的 `flaky`（`test_map.py flaky` 照样数它们）：不用再手动逐个重跑确认是不是不稳定。
- `run`、`build` 把测试临时文件放 `/dev/shm`（所有者同意，仅限测试临时文件，跑完即删）；它是 noexec，要直接执行写出的文件用 `support.exec_tempdir()`。
- 全量由批量合入整批跑一次（`scripts/land.py`，见上文仓库合并约定），交卷前只跑本改动相关的模块（`run`），也不用提交 `tests/test_map.json`（成批时刷新）。不经批量合入、自己推 `main` 时，每个阶段结束一次全量：地图过期（`select` 会提示）时 `build` 并提交 `tests/test_map.json`（地图过期时 `run --full` 拒绝），否则 `run --full`。不在没改的树上重跑全量，不拿全量当修复循环；rebase 到最新 `main` 之后只跑本改动相关的模块，不为追主干重跑全量。
- 动了扩展里用隔离解释器的后端或它导入的 `core/` 模块：再按扩展自己的 README 用那个解释器跑它的测试和 `--check-runtime`。核心测试另在 `COVEY_EXTENSIONS=''` 下跑一次全量，确认没有扩展也过。
- 不改行为的改动：改前在基线上录两次 `scripts/golden_trace.py record`，改后录一次再 `compare --noise`；搬模块前跑 `scripts/test_map.py patches <模块>`，看哪些测试按旧路径打补丁（`docs/testing.md` 副作用轨迹与补丁清单）。
- 新测试在旧代码上该失败：`scripts/test_map.py prove --base <提交>`；部署用 `scripts/deploy_bridge.sh`（先 `--check-only`）。
- 改到 `formal/` 建了模型的规则（`core/inbound_ledger.py` 的认领判定、`app/butler/butler.py` 的 `supplement` 里送补充和记去向的先后、`core/scheduler.py` 的派发、`core/statuses.py` 的转换表和 `merge_job_record`）：只是重构就跑 `tests/test_formal_*.py`，失败说明代码改坏了规则；有意改规则先改模型，再 `python3 -B scripts/formal_check.py --write` 重导 `tests/golden/formal/`（要装 Lean），见 [formal/README.md 日常同步](formal/README.md#日常同步)。CI 的 Formal models 工作流只在这些文件变动时跑。
- 改卡片或网页的样子：先照 [docs/ui.md 第 12 节](docs/ui.md#12-改外观先选样张) 出样张让用户点选；`tests/test_ui_rules.py`（[拍板记录](docs/ui.md#13-拍板记录)）不过就是把定好的样子改回去了，不靠 `GOLDEN_CARDS=update` 绕过。
- 改公共核心或 `runs/` 协议（规则 10）：先跑 `scripts/cross_release.py run --old <现网 release> --out <目录>` 再 `compare`；`tests/golden/run_dir.json` 有 diff 就是改了协议（`docs/testing.md` 任务进程协议与跨版本检查）。
- 新读环境变量或加命令行参数：在 `docs/configuration.md` 的「环境变量与选项一览」加一行（`test_structure` 的 `InventoryTest` 核对）。
- 加、删、搬模块或改了模块 docstring 首句：`python3 -B scripts/code_map.py --write` 重写 `docs/code-map.md`（`--check` 只检查）。整个模块搬进 `app/` 的子包用 `scripts/move_modules.py`（它连带改写全仓引用、记下旧导入路径，见 [搬模块进子包](docs/testing.md#搬模块进子包)）；新模块放进它所属的子包，`app/` 根只放到处用到的底座；子包的上下层序和只减不增的往上导入清单（`tests/golden/app_layers.json`）由 `test_structure` 的 `AppLayersTest` 核对。
- 加、删环境变量、命令行参数、按钮 kind、Bridge 工具、Harness、模型来源或名词：`python3 -B scripts/concepts.py --check`，见上文[概念清单](#概念清单)。
- `pyflakes covey bin tests extensions`（只许 2 条有意的未使用导入）；`bash -n scripts/*.sh`。

## 省 token

- 互不依赖的查询（读几段文件、grep、git log）放在同一条消息里并行发，或合成一条命令一次读完；不要一条命令看一小段。
- 不整篇读文档和大文件。可能很长的 Bash 输出写进文件，只看结尾和 `grep -E '^(FAIL|ERROR)'`；派子代理时给确切的文件和行号范围。
- 只读要用的文档：结构、数据流和子系统规则读 `docs/architecture.md` 的那一节（`grep -n '^#'` 取行号），事件、执行过程、卡片点击和按钮读 `docs/cards.md`，管家 `docs/butler.md`（实现细节 `docs/butler-internals.md`），专项和整理专项 `docs/projects.md`，网页工作台 `docs/web.md`，代答 `docs/proxy.md`；测试 `docs/testing.md`；服务、数据目录和日常运维 `docs/operations.md`，升级与部署 `docs/deploy.md`，飞书应用的权限、事件和菜单 `docs/feishu-app.md`，手工安装 `docs/manual-install.md`，改名与新旧版本兼容 `docs/compat.md`；配置和环境变量 `docs/configuration.md`，已下线的功能和旧配置 `docs/legacy.md`；排障 `docs/troubleshooting.md`；Harness 参数 `docs/harnesses.md`；用户可见行为 `docs/usage.md`（细节在 `docs/reference.md`）；卡片和网页的词、颜色、组件 `docs/ui.md`。`docs/history/` 一般不用读。
