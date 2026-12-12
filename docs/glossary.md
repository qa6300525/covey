# 名词表

Covey 里每个概念只有一个中文名和一个英文名。界面、提示词、文档写中文名；代码、开关、文档里提到代码时用英文名。定下的几条：管家叫 butler；干活的单位统一叫话题；长活、快事换成人话，转成专项交给管家判断；全面改名，旧名兼容；普通的事不配负责人。新写的界面文字和提示词只用这张表里的词；表里“不再用”的词出现在界面文字或提示词里，测试会失败。

## 原则

- **界面和提示词说人话**：使用者看到的卡片、回复，以及模型读到的规则和工具说明，都用日常中文。提示词里的词会被模型学去，再出现在它的回复里，所以两者用同一套词。只有指使用者的词分开：提示词里第三人称叫“用户”，界面和回复里对他说话称“你”。
- **一个概念一个名字**：同一个东西不换着叫，不同的东西不共用一个名字。“线程”同时指过管家、专项里的话题和后台线程，所以界面和提示词里不再用它。
- **代码跟着英文名**：模块、类、函数、开关名用英文名（旧名到新名的对照见文末）。盘上已有的文件名、JSON 字段、任务进程协议里的名字不改，读的时候新旧都认，保证旧记录、旧版本的任务进程、回滚都能用。

## 名词

| 概念 | 中文 | 英文 | 不再用 | 说明 |
|---|---|---|---|---|
| 机器人的使用者 | 用户 | owner | 主人 | 提示词里第三人称叫用户；回复、卡片和网页对他说话称“你”；群里和代答这类多方场景写“用户”或他的名字，和群成员、联系人分开；写进业务仓库时批准人写名字（或仓库的 `git config user.name`）。不再用“主人”：它把模型带进主仆的口吻，还被写进了业务仓库的文档和提交说明。 |
| 私聊里先接住用户每句话的那个 Agent：快答，其余交给话题或专项 | 管家 | butler | 主线程、main thread、Personal Agent（模式名） | 部署设 `COVEY_BUTLER=0` 时没有管家，文档写“没有管家”。设置卡上以前的“私聊顶层的消息：交给管家 / 每条直接开一个话题”（管家模式 / 纯话题模式）已下线，不再用这两个词。 |
| 网页工作台里你、管家和各专项的负责人在一条时间线上的那一页，和飞书私聊顶层对应 | 大厅 | room（`app/web/web_room.py`） | 私聊、私聊区（指网页这一页时） | 飞书里用户和机器人的一对一聊天仍叫私聊、它的顶层叫私聊顶层，不跟着改。专项页的负责人对话是大厅里只看这位负责人的那部分。 |
| 交出去在跑的一件事：一个 Harness 会话加一个飞书话题串，编号如 T12 | 话题 | topic | 线程（指话题时） | 专项里的话题叫“专项的话题”。“线程”只留给后台线程，飞书的消息串叫话题串。 |
| 话题在飞书里的那串消息 | 话题串 | thread | — | 只指飞书的消息串。 |
| 话题串在聊天区的根卡片 | 话题卡 | topic card | — | 不变。 |
| 新部署第一次启动后发到用户私聊的那张卡：这台机器有什么、怎么用、三句示例 | 欢迎卡 | welcome card | — | 卡的标题是“欢迎使用 Covey”；每个部署只发一次。 |
| 管家转给已有话题的事挂在提问下面的进度卡 | 派发卡 | dispatch card | 派发活卡片 | 卡上不写这个词。开新话题不发。 |
| 每一轮的过程与状态卡片 | 任务卡 | task card | — | 不变。 |
| 管家归到一起的话题：要分成几个话题、跨几天做的事，或同一件事反复来 | 专项 | project | 长活、方向、专员、方向群 | 可长可短，不分类型；没活放久了收起，有新的事再展开。 |
| 带一个专项的那个 Agent，只拆、派、跟进、收尾 | 负责人 | lead | — | |
| 属于某个专项的话题 | 专项的话题 | project topic（代码角色 member） | 线程、project thread | 盘上仍写 thread（topic.json 的 project.role），代码里叫 member：新旧版本混跑时，老版本的任务进程认不出新值。 |
| 专项在聊天区的卡片 | 专项卡 | project card | — | |
| 话题把只有管家能办的事（开专项、收进专项、另开话题、交给别的话题、建或改、停周期任务）交给管家，私聊顶层一条“↪ T12 转给管家” | 转给管家 | ask_butler（检查点字段，`app/butler/butler_asks.py`）；轮次来源 handover | — | 管家按用户在话题里的原话办，话题的理解只作参考。 |
| 普通话题后来变成专项 | 转成专项 | upgrade | 由快事升级、升级（界面上） | 由管家判断：用户要长期跟进、要分成几个话题持续推进，或直接说“开个专项”“转成专项”时，管家带上 project。不再匹配关键词。 |
| 把现有专项和最近 7 天动过的话题重新看一遍，给出新建、归进、移出、合并、拆开、改名、收起的建议；定时的、手动的、卡片和汇总里那一块都叫它 | 整理专项 | tidy（代码 project_tidy、project_sorter） | 专项整理 | 开关 `COVEY_PROJECT_TIDY`。界面和提示词里这个动作只说“整理”，不说梳理、merge、重排（这几个词会出现在用户自己起的话题标题里，测试只拦“专项整理”）。 |
| 每个话题自己维护的几行话：本质、现在的目标、涉及、相关话题、和上次比变了什么 | 话题要点 | topic gist（检查点字段 `topic_gist`） | 话题摘要 | 由话题自己的模型写：没有要点、或目标和涉及的范围变了的那一轮更新，没变沿用上一份；存在 `topics/<id>/gist.json`。 |
| 发 `/agent 要做的事` 单开的话题：不经管家、不出启动卡和任务卡，只有表情和最终答案，答案回在那句话下面的话题串里 | 直答话题 | answer-only topic（`/agent`，开关 `COVEY_AGENT_COMMAND`，`topic.json` 的 `answer_only`，放置表的 `answer_only` 角色） | — | 界面上说“直答话题”或直接写 `/agent`；它也是话题，有 T 编号，在网页工作台照常能看。见[使用指南 · 直答话题](usage.md#直答话题)。 |
| 一件只交给一个话题、做完就结束的事 | 普通的事 / 普通话题 | — | 快事 | 只在需要和专项对比时说。 |
| 话题在检查点里约好几点、看什么，这一轮先结束，到点 Bridge 再起它一轮去看 | 到点回来看 | revisit | 约好回来看、该回来看了（界面上） | 开关 `COVEY_REVISIT`。功能叫到点回来看；飞书看板上与长命令并入“在等什么”一组，网页看板右栏仍叫“Covey 定时回看”并在上方单列长命令，行主语是 Covey：“Covey 将于 21:40 自动回看：…”“Covey 正在自动回看：…”，不写“约好回来看”“该回来看了”（读着像等用户回来看）。一轮里反复查外部状态、不结束叫轮询，见[使用指南 · 到点回来看](usage.md#到点回来看)。 |
| 话题约回看时多给一条检查命令，Bridge 自己隔几分钟跑一次、不经模型，条件成立马上叫醒话题，到点没成立也回来看一次 | 条件回看 | revisit.check（`core/revisit_checks.py`） | — | 默认开启。只有用户私聊里在本机干活的话题能设；命令按参数列表跑，不经 shell。看板和网页那一行接在到点回来看的行后面写“条件满足就提前：每 10 分钟跑 …”。见[使用指南 · 条件回看](usage.md#条件回看)。 |
| 话题在本机起的一条脱离本轮继续跑的命令，结束时 Bridge 带着退出码、用时和日志位置叫醒这个话题 | 长命令 | bg（`core/bg.py`、`covey bg`） | — | 本机用 `covey bg`（`start`、`list`、`stop`、`watch`、`unwatch`），远端设备用 `covey device job`；只有用户私聊里在本机干活的普通话题和专项的话题能用。见[使用指南 · 长命令](usage.md#长命令)。 |
| 用户设一条周期规则（如“工作日 09:00”）和要做的事，每到那个时间 Bridge 自己起管家一轮，由管家判断自己答、开话题还是交给已有话题或专项负责人 | 周期任务 | schedule | 定时任务、cron、计划任务 | 开关 `COVEY_SCHEDULES`。规则在界面上写中文（“工作日 09:00”“每周一、三 18:30”“每天 09:00 起每 2 小时”），不写 cron 表达式；只要等一次外部结果的是到点回来看。规则还可以是“条件满足时”：隔几分钟跑一条检查命令，从不满足变成满足时起管家一轮，顶层那条写“⚡ 周期任务「标题」条件满足了”。见[使用指南 · 周期任务](usage.md#周期任务)。 |
| Bridge 后台的一问一答（分流、整理专项、补话题要点、记忆自己长、首次导入的全部导入）问的那个 Harness，设置里一项 | 辅助模型 | assist（`app/assist.py`，`main-thread.json` 的 `assist`，记录 `assist-state.json`） | 小模型判断、后台模型、小模型（指这一项时） | 选项：自动（跟随管家）、点名一个 Harness、不用模型（只按规则）。见[配置 · 辅助模型](configuration.md#辅助模型)。“后台线程”是另一回事。 |
| 新部署装好后读这台机器上用户自己的 Claude Code、Codex 会话：建本机历史检索、记常用路径，再发一张卡，点「全部导入」才判断没做完的事、请管家开专项、写知识条目和待审核的规矩 | 首次导入 | first import（`core/first_import.py`、`app/panels/first_import.py`、`cards/first_import.py`） | 迁移、导入对话 | `./install --no-import` 不做；撤销见[安装 · 首次导入](install.md#首次导入)。 |
| 改卡片或网页的样子之前，给用户点选的 2~3 版：一道单选题，每个选项带一版卡片 | 样张 | sample（检查点问题选项的字段 `sample`，`covey/core/ui_samples.py`） | 款式（指这几版时） | 流程和 Bridge 怎么画见 [UI 规范 · 改外观先选样张](ui.md#12-改外观先选样张)。测试里固定的那组卡片（`tests/golden/cards.json`）叫卡片样本，不叫样张。 |
| 话题做到哪些才算完的 1 到 4 条，每轮结束逐条标满足 / 没满足 / 没查 | 完成标准 | criteria（topic.json 和检查点字段 `criteria`） | 验收标准（指话题的这几条时） | 管家开话题时写，用户让管家改；专项自己的“目标和完成标准”是另一回事（`project_goal`）。 |
| 一件交付上，用户点名的几位参与者之间的往返：咨询、答复、澄清，最后由汇总方交一份带出处的结论 | 协作 | collab（`core/collab.py`，开关 `COVEY_COLLAB`） | — | 开发中，见[多参与者协作](architecture.md#多参与者协作开发中默认关)。首版只读咨询，要改东西走正式分工。 |
| 能被点名、带着自己的上下文回答的一方：管家、负责人或话题 | 参与者 | participant | — | 话题本身就是参与者，身份是它的话题 id。大厅顶上那排仍叫成员。 |
| 对用户交这次协作结论的那个参与者 | 汇总方 | integrator | 整合者、主办方 | 界面写“由 T3 汇总”。在已有话题里请人帮忙时就是原话题。 |
| 负责人把专项的完成标准拆成的几条：每条由哪个话题交付、依赖哪几条、证据在哪、还缺什么，满足了没有 | 目标检查表 | checklist（`core/project_checklist.py`，工具 `project_checklist`，开关 `COVEY_COLLAB`） | — | 开发中，见[负责人对照目标跟进](projects.md#负责人对照目标跟进)。和话题自己的完成标准是两回事；还有没满足的条目或没处理的协作缺口时负责人收不了尾。 |
| 负责人写给用户看的专项概况：背景、目标、拆成的几个动作和各自的一句现状 | 项目简报（页面标签、界面上简称简报） | brief（`core/project_actions.py`，记录的 `lead_background`、`actions`，开关 `COVEY_COLLAB`） | — | 开发中，见[负责人对照目标跟进](projects.md#负责人对照目标跟进)。页面「简报」标签并进了原来的「进度」。背景用 `project_goal`、动作用 `project_checklist` 写；动作的状态由 Bridge 和页面按条目和话题现算，不存。 |
| 项目简报里把目标拆成的一件事，带着它的检查表条目和话题；3 到 8 个，没标不做了的至多 10 个 | 动作 | action（`core/project_actions.py`，id `a1`…，工具参数 `action`） | — | 状态词只用：等你、在做、做完、待核对、将要做。不做了的叫“不做了”（`dropped`），收起、不删。和检查点里的“步骤”、话题的“任务”不是一回事。 |
| 协作里一方问另一方的一次请求；对答复再问一次叫澄清 | 咨询、澄清 | ask（第 1、2 次） | — | 每位协助方各一次。 |
| 一次咨询在被问的那一方原会话的临时只读分叉里跑的那个话题目录 | 咨询通道 | channel（`app/collab/collab_channel.py`，话题 id `collab-…`） | — | 内部词，用户看不到：没有话题串、没有 T 号、不上看板；被问那一方的会话和记录都不动。 |
| 话题转给管家时要回结果：管家开的或交给的话题做完，结论回到发起的话题，由它接着合起来交给用户 | 交回 | hand back（`app/collab/collab_flow.py` 的 `hand_back`，检查点 `ask_butler` 的 `back`） | 回传 | 协作的一种：协助方用它自己话题里的一轮答（不进咨询通道），那一轮照常是它自己的交付；协作卡上写“做完交回”。要开着协作（`COVEY_COLLAB`），见[执行闭环](architecture.md#执行闭环)。 |
| 用户要 Covey 记住的东西，分规矩、资料、决定三类，范围是全局、专项、话题 | 记忆 | memory（`core/memstore.py`，开关 `COVEY_MEMORY`） | 原则/知识条目/专项记忆分开说（界面上）；记忆中心；长期约定、当前决定、待核对参考、历史记录（指记忆的分组时） | 用户自己的话（话题里说的、问题卡上答的、对管家说的）只经一个口写进来（`core/memory_gate.py`）。网页上看和改记忆的那一处就叫「记忆」，在网页设置页顶栏标签里（「工作空间」后面，`/settings/memory`），是一页：顶部默认折叠的待确认轻条（有才出现）、全局和话题的组、各专项的索引（专项的记忆在专项页的「记忆」页签）、页底“记录”。负责人自己记的规矩和资料标“负责人记的”，在它的专项里马上生效，但不能单独作为放行部署、删除、花钱、对外发送、占机器的依据。回复里不写短码，写那条记忆说的是什么；用户私聊里漏出来的真短码，发送前换成标题（`core/memory_words.py`），代码、链接和问题卡选项原文不动。收起的条目不带、查得到、能放回。代码里的原则、知识条目、专项记忆各自的存储名不变。 |
| 一轮结束后 Bridge 自己读用户的话记下长期要求、按需查放不下的那一组做法 | 记忆自己长 | memory learning（开关 `COVEY_MEMORY_LEARN`） | — | 界面上只说“记下了”“整理记忆”“查记忆”。每周一次（`app/memory/memory_weekly.py`）是它的一部分：看用户没说“以后”却反复说的、和已记下的里能收起的，只进待审核。 |
| 每天按规则把专项里办完的、说别的专项的、很久没用的资料和决定收起来（规矩一条不收），顺带给常用路径出建议 | 整理记忆 | memory tidy（`app/memory/memory_tidy.py`） | — | 只收起不删除，不调模型；晚间汇总上能撤销。常用路径的建议只进待审核，用户采纳才改。 |
| 话题一律从这里启动的那个目录：部署的 `--workdir` | 主目录 | home（`core/home.py`） | 选工作区（指开工前选目录时） | 取代“选工作区”：话题不再开工前选目录，用到哪个仓库由 Covey 记下（旧话题绑着的工作区照旧能续）。`--workdir` 参数名不变。在网页设置的「工作空间」里看和管。主目录分两种：Covey 新建（`./install` 不给 `--workdir` 时建的，AGENTS.md 是标准段加自己的约定，标准段随 Covey 升级）和接管（给了 `--workdir` 的已有目录，原文件不动、AGENTS.md 整份自己管）；不叫“托管”（那是服务托管和自托管网页）。管家或负责人开话题时标了 `local: false` 的外部话题（只解读外部资料、写报告）也从这里启动，但规则里不给常用路径和主目录的说明文件，各 Harness 也不加载它们（[管家 · 外部话题](butler.md#外部话题)）。 |
| 这个部署常在哪些仓库和目录里干活（本机的，或某台设备上的）：名字、路径、类型（仓库或目录）、设备、用途、状态、写入方式 | 常用路径 | repo map（`core/repomap.py`，`<状态目录>/repos.json`） | 仓库地图 | 网页设置里的「工作空间」管它（主目录、常用设备、常用路径合在一页）。Harness 读渲染出来的 `repos.md`；命令 `covey repo`（`list`、`use`、`status`，用户明说要改时 `add`、`set`、`remove`）。只在用户说了才变：话题用过、提到而没登记的只记进观测账本，不悄悄收进来；答案卡底部的回执写“已记下常用路径：…”。 |
| 一个话题实际读过或改过的仓库，改的那个带本话题的 worktree | 用到的仓库 | topic repos（`core/topic_repos.py`，`topic.json` 的 `repos`） | — | 改动对比、提交核对、同仓库并行提醒都按它逐个做。 |
| 一个话题的输出、日志、临时文件放的目录，由 Covey 按模板设好 | 话题产物目录 | topic run dir（`home.json` 的 `runs_template`） | — | |
| 用户在网页工作台侧栏最上面钉住的话题，位置不随状态和时间变 | 置顶 | topic pin（`core/topic_pins.py`，话题条目的 `pinned_at`） | — | 只在网页工作台。和飞书私聊里看板自动 Pin 的话题（`app/panels/pins.py`）、跟管家说“T12 急”在看板里提前（`topic_priority`）都不是一回事。 |
| 每轮都全文带上的记忆：用户定的做法和约束 | 规矩 | rule（`core/memstore.py` 的 kind） | 长期约定 | 记忆的三类之一，范围只有全局、专项、话题（没有按仓库分的一层）。全局的规矩只放跨一切场景每一轮都照做的，有条数和字数上限，放不下的只列标题；只在某类事、某个对象上照做的记成全局资料。 |
| 托管模式开着时（夜间托管在夜间免打扰时段里，忙碌托管在它开着的那段时间里），话题标明允许的问题卡等够用户设的时间没人回，Bridge 按推荐项替用户选了让话题接着做 | 夜间自动推进 | night auto-advance（`core/night_auto_advance.py`，设置 `night_auto_advance`，题目字段 `night_auto`） | 夜间超时自动推进、夜间自动选 | 默认关（托管模式默认严格手动），用户在网页设置里自己开。不是用户的回答：不算同意或授权，不记成决定。卡上倒计时那行写“夜间自动推进：03:20 前没人回，就按推荐项继续”，选了以后写“夜间已自动推进”；忙碌托管时写“忙碌托管中（到 16:00）：14:10 前没人回，就按推荐项继续”和“忙碌托管已自动推进”。 |
| 问题卡要不要自动按推荐项往下走的全局档位：严格手动（全部等用户本人点）、夜间托管（夜间免打扰时段里自动推进）、忙碌托管（开 2 小时、4 小时或到今天结束，白天也生效，到点回到开之前的档位） | 托管模式（严格手动、夜间托管、忙碌托管） | autonomy mode（`core/night_auto_advance.py` 的 `mode`，设置 `autonomy_mode`、`busy_until`、`busy_return_mode`、`busy_wait_minutes`、`max_per_topic`） | 自治档位、托管级别、勿扰托管 | 默认严格手动。几档放行的题一样窄：只有题目标明允许、单选、有唯一推荐项、不是五类高危也不是用户明说要自己定的题才会自动推进；每个话题每段（一晚或一次忙碌托管）默认最多 2 次，可设 1–3 次。没设过的旧设置文件按 `night_auto_advance` 读：开着是夜间托管，关着是严格手动。 |
| 用户在问题卡上的回答，只给在办这件事的话题带 | 决定记录 | decision（`decisions.jsonl`） | 当前决定 | 模型读到的记忆里叫“决定”。只记真回答（点了选项，或打字和选项原文一样的）。问这道题的话题一直带；负责人问的，带给在办的成员话题；话题结束、交付了或同一道题有了新回答才办完。一道题的回答只管它问的那个范围，换了批次或范围照常问。 |
| 相关时才带的记忆：带场景的交代（某类事怎么做、对谁），以及坑和事实 | 资料 | note | 待核对参考 | 和用户这一轮的话冲突时听用户的。全局的资料只在管家和负责人自己的轮里带（有条数和字数上限，放不下的只列标题），派活时挑给话题（工具参数 `memory`）；话题只带挑给它的和检索命中的，其余写成“相关但没带的”标题。 |
| 自动学到的规矩里推断要管全局的、涉及要用户点头的，等用户点了才算数的那一处 | 待审核 | review（`core/memory_review.py`，`memory/review.json`） | — | 只收四种：推断全局（先在说的地方生效，「采纳」才提到全局）、放行类（学到的规矩或资料说到部署、删除、花钱、对外发送、占机器，「采纳」才写下）、整理记忆给常用路径的建议（记进来、补用途、去掉失效或久未用的，「采纳」才改常用路径）和 AGENTS.md 建议（像本机环境说明的全局一条不进记忆，「写入 AGENTS.md」或「改记进记忆」）；另有记忆自己长每周一次的两种（反复说的建议、收起建议，都在「记忆」），回滚冲突、旧版迁移这类一次性的。网页上后两种在「工作空间」、数在它的角标上，其余在「记忆」。「不要」是保持原样；只认用户自己的提交，负责人替答不算；负责人记的规矩不进这里；14 天没处理关成过期。 |
| 网页设置里管 Covey 在哪儿干活的一页：主目录、常用路径、本机与设备，以及待审核里的常用路径建议和 AGENTS.md 建议 | 工作空间 | workspace（网页 `web/client/src/cv/Workspace.tsx`，`/settings/workspace`） | 托管、手册（指这一页时） | 网页设置页顶栏标签里「模型」后面、「记忆」前面一项；回答“Covey 在哪儿开工、用哪些机器和目录”，“怎么跟用户配合、哪些事不用再问”在「记忆」。旧地址 `/settings/repos`、`/settings/nodes`、`/settings/devices`、`/settings/memory/paths` 带着参数跳过来。页面上直接写「主目录的 AGENTS.md」「本机与设备」。旧版 Covey 没推常用路径时设置里的「工作区」页（`workspace` 键）照旧，不是这一页。 |
| 主目录里的话题能去的机器：设备名单里的一台，带用途、可写还是只读、能不能 ssh 过去，和它的监控节点并成一行 | 设备 | device（`core/devices.py`，`devices.json`；开关 `COVEY_DEVICES`） | 执行设备（只在旧入口的下线说明里出现） | 网页设置里的「工作空间」管它（常用设备）；没有 ssh 的只能看状况、不能执行。话题不开到设备上，从主目录用 `covey device` 去（只读的轮用设备工具）；Codex 话题可以把可写设备挂成自己的执行环境。 |
| 一次模型往返 | 一轮 | turn | — | 不变。 |
| 每一轮在 Bridge 里的编号 | 任务 #N | job | — | 不变。 |
| 在跑的一轮里追加的话 | 补充 | supplement（代码 steer） | — | 不变。 |
| 管家同时在做的几件事 | 同时在做的事（界面：“还有 N 件事在做”） | track | 路、多路、一路 | 代码保留 track，只在内部用。这个功能（开关 `COVEY_BUTLER_TRACKS`）在文档里叫“同时做几件事”。 |
| 话题写好、用户在卡上确认后以用户身份发给别人的一条飞书消息 | 代发（卡：代发草稿） | owner send（检查点字段 send_as_owner） | — | 和代答共用发送器；代答是替用户回白名单里的人，代发是话题主动发。 |
| 长回答整段放进的飞书云文档，卡上只留结论、要用户定的和一行链接 | 全文文档 | reply document（`app/turns/reply_docs.py`） | — | 设置里的「长回答」选了“超过 3000 字转成云文档”才有；默认整段显示在卡片上。 |
| 开发机上一直开着的无头 Chromium，话题的 Harness 用浏览器工具在里面多步操作网页，登录资料大家共用 | 常驻浏览器 | resident browser（`service/browser_host.py`，[browser.md](browser.md)） | — | 每个话题一个页面。 |
| 一个页面同一时间谁在操作：没人、Harness 或用户；用户接管立刻拿到，Harness 只能请求 | 驾驶权 | drive（`core/browser_drive.py`） | — | 界面上写「我来接管」「还给它继续」。 |
| Harness 在常驻浏览器里遇到扫码、验证码或拿不准的操作时，请用户接手页面，做完交还时附一句话 | 请人接手 | handoff（工具 `browser_ask_human`） | — | 点提交、发送这类改数据的操作先请用户确认，是另一种请求。 |
| 网页工作台里看一个话题在常驻浏览器里的页面、接管和交还的那一页 | 网页签 | web tab（`app/web/web_browser.py`，[browser.md](browser.md#网页签)） | — | 四态写「你在看」「它在操作」「请你接手」「你在操作」。 |
| 网页签直接连开发机上只听本机回环的 WebSocket，画面一变就到、键鼠直接送过去 | 直连实时通道 | live channel of the resident browser（`service/browser_live.py`） | — | 界面上的档位写「实时」；要一次性令牌和 ssh 端口转发。和「本机实时通道」（任务进程到 Bridge）不是一个东西。 |
| 网页签连不上直连通道时，经网页工作台的同步链路看画面、送点击和输入 | 看进度 | progress view（`browser_op` 的 `watch`） | — | 画面变了才传、几秒一张。 |
| 话题的结果落在结果收件箱的哪一层：待拍板（等你）、报错停住（停住了、可能卡住）、已生效可用、排队上线中（带走到哪一步） | 交付状态 | delivery state（`core/delivery_state.py`，网页话题条目的 `delivery_state`） | — | 只是展示的分层，状态词、要你处理和有结果没看的数照旧。已生效可用按本机 git 量：随别的话题顺带上线的提交也算；这台机器跟不到的提交照话题自己写的，没写部署就是“已提交待部署”。 |
| 产品 | Covey | Covey | — | |
| 跑在开发机上的服务进程 | Bridge | Bridge | — | 只在内部、日志和文档里用。 |
| 任务进程写下的记录、执行过程和检查点，经本机的 socket 直接交给 Bridge 的内存，网页和看板不再从网络盘读回来 | 本机实时通道 | live channel（`core/live_channel.py`） | — | `COVEY_LIVE_CHANNEL=1`，要先设本机运行锁；诊断里这样写。见[本机运行锁 · 本机实时通道](runtime-locks.md#本机实时通道)。 |

## 状态词

卡片、菜单结果卡和网页说一件事的状态只用这几个词，词和颜色都从 `covey/core/look.py` 的 `STATES` 取，三处一样（[UI 规范](ui.md#3-状态词表)）。失败、中断、超时、官方拒绝都叫停住了，原因放第二行；用户自己停的、专项负责人停的（主动停止，`core/look.py` 的 `CHOSEN_STOPS`）叫已停止。

| 状态 | 词 | 英文 key | 要换掉的说法 | 说明 |
|---|---|---|---|---|
| 等用户回答或开工 | 等你 | waiting | 等你回答、需要你回答 | 要你处理。 |
| 没成功：失败、中断、超时、官方拒绝，或护栏、群成员、代答停的 | 停住了 | stopped | 失败、执行失败、中断、已中断 | 要你处理；原因放第二行（`core/failure.py`）。 |
| 在跑但很久没动静 | 可能卡住 | stuck | — | 要你看一眼。 |
| 做完了还没看 | 有结果 | result | 有结果未看、做完没看 | 分组标题写“有结果没看”。 |
| 在跑 | 在做 | running | 进行中 | 背景。 |
| 排着队 | 排队 | queued | — | 背景。 |
| 做完、看过了 | 做完 | done | 已完成、完成 | 背景，默认折起。 |
| 用户自己停的、专项负责人停的 | 已停止 | cancelled | — | 背景；负责人停的写它给的原因（任务记录的 `cancel_why`）。 |
| 网页上没有任务的话题 | 空闲 | idle | — | 背景。 |

“要换掉的说法”只在已经发出去的旧卡片和旧记录里还有，读的时候照认，不改历史卡。看板、手上的事、专项卡、话题状态卡和派发卡，任务卡和它的执行过程、状态行，问题卡、恢复卡、答案卡，换配置的交接，以及早晚汇总和网页（含设置页的「能做什么」和「记忆」）都已统一使用上表状态词：它们的卡片样本和画它们的代码里出现旧说法，`tests/test_glossary.py` 会失败（它列着查哪些模块和样张）。执行过程里一步没成功叫“出错”，它不是话题的状态；命令或检查自己报的错（`git diff 失败`、`创建 worktree 失败`）照原样写。管家读到的词（快照的分组名和结局 `core/turn_words.py` 的 `GROUP_NAMES`、`RESULTS`，`topics_list`、`topic_read` 的说明和输出，管家规则）也用上表的词，管家学去的就是卡上的说法。

## 只在内部用的词

下面这些词可以出现在文档、代码和日志里，界面上不出现。负责人的规则里可以用“收件箱”“叫醒”，因为它们是人话。

| 中文 | 英文 | 是什么 |
|---|---|---|
| 收件箱、回执 | inbox、receipt | 负责人每轮读的新情况（start、thread_end、owner_said、stalled）。 |
| 叫醒、唤醒轮 | wake、wake turn | Bridge 按回执让负责人跑一轮。 |
| 护栏 | guard | token、唤醒次数、停滞三道机械检查。 |
| 放置 | placement | 一轮的回复放在哪。 |
| 回带 | relay | 话题的结论发回聊天区。 |
| 后台线程 | worker thread | Bridge 进程里的线程（如 ProjectLoop）。文档里写全“后台线程”，不单写“线程”。 |
| 等用户的账、对账、补发 | owner ledger、reconcile、resend | 等用户的事（等你、停住了、可能卡住、有结果）的一本账，各处都从它数；Bridge 定时核对它，没到聊天里的卡再发一次（`app/panels/owner_ledger.py`）。界面上说“等你的事”“补发”。 |
| 轮次来源 | turn source | 一轮是怎么来的、话是谁的（`core/turn_source.py`）；只由 Bridge 写，没有就照原来。 |
| 来源等级 | level | Bridge 按真实入口给一句话的等级：用户的原话（`owner`）或别的（`agent`）。 |

## 代码改名对照

管家、专项的话题这批改名已经做完，只改了代码里的名字，不改行为。读旧代码、旧提交时按这张表对照。

| 旧名 | 新名 |
|---|---|
| 模块 main_thread、main_tools、main_topics、main_relay、main_reply、main_search、main_handoff、main_reactions、main_env、main_knowledge、main_tracks、main_thread_panel、main_mcp、main_requests、main_opened、main_tool_specs、main_thread_settings | butler、butler_tools、butler_topics、butler_relay、butler_reply、butler_search、butler_handoff、butler_reactions、butler_env、butler_knowledge、butler_tracks、butler_panel、butler_mcp、butler_requests、butler_opened、butler_tool_specs、butler_settings |
| 类和函数里的 main_thread、MainThread、main_turn、is_main_topic 等 | butler、Butler、butler_turn、is_butler_topic 等 |
| 专项角色 THREAD = "thread"、project_thread、is_thread_topic、THREAD_ROLE | MEMBER = "thread"（代码里叫 member，盘上的值不改）、project_member、is_member_topic、MEMBER_ROLE |
| 负责人的工具 project_thread_start、project_thread_send | project_topic_start、project_topic_send。工具清单只列新名；MCP 服务和 Bridge 收到旧名照样执行（`core/butler_tool_specs.py` 的 `RENAMED_TOOLS`），在跑的会话可能还带着旧名。 |
| 开关 COVEY_MAIN_THREAD、COVEY_MAIN_BUTLER、COVEY_MAIN_TRACKS、COVEY_MAIN_TRACKS_MAX、COVEY_MAIN_DISPATCH_CARD、COVEY_MAIN_JOB、COVEY_MAIN_STATE | COVEY_BUTLER、COVEY_BUTLER_RULES、COVEY_BUTLER_TRACKS、COVEY_BUTLER_TRACKS_MAX、COVEY_DISPATCH_CARD、COVEY_BUTLER_JOB、COVEY_BUTLER_STATE。读的时候新名优先，其次 COVEY_MAIN_*，最后 LARK_BRIDGE_MAIN_*（`core/env.py` 的 `RENAMED`）。服务清单仍存 LARK_BRIDGE_MAIN_*（旧版本认得的名字），所以升级不改清单、回滚照样能读。 |
| COVEY_PROJECT_UPGRADE 的值 word | butler（word 照认，意思相同） |

**盘上的旧名不改，照常读写**：
- 文件和目录：状态目录下的 main-thread.json、main-thread/；
- 字段：topic.json 里的 main_thread、任务记录里的字段名；
- 名字：MCP 服务名 bridge，以及给模型看的其余工具名和参数名（topic_start、topic_send 等；project_topic_send 的参数仍叫 thread）；
- 数据目录里的名字：`bridge_main_*` 卡片按钮、锁名、合成消息 id 的 `main-` 前缀、后台线程名 `main-tools`、`main-search`；
- 任务进程协议（runs/）里的文件名和字段。
