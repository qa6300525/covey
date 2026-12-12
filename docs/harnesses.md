# Harness 说明

Harness 是执行任务的 Agent 程序。本篇按上手顺序写：有哪些、各能做什么 → 怎么装和登录 → 启动卡上的模型从哪来 → 每个 Harness 的行为和参数 → 模型网关 → 在设备上运行、执行权限 → 改 `harnesses.json` 和参数 → 适配器代码。飞书里怎么用见[使用指南](usage.md)，启动卡缺模型见[排障](troubleshooting.md#启动卡里缺少某个-harness-的模型)。

## 支持的 Harness

核心带五个：Codex、Claude Code、DeepSeek Harness（dsh）、Antigravity，还有默认关的 ACP（接任何说 ACP 的 agent，见 [ACP](#acp)）（`core/roster.py`；Pi 已下线，见[已下线的功能与旧配置](legacy.md)），[扩展](architecture.md#扩展)可以再加（见扩展自己的 README）。**供应商**是模型从哪里来（账号、网关或 API），各有自己的模型和思考预算（`core/providers.py` 的 `PROVIDERS`，`provider_of` 按模型 ID 前缀认）。一个 Harness 可以有几个供应商。

| Harness | 供应商（模型 ID 前缀） | 登录或密钥 |
| --- | --- | --- |
| Claude Code | 本机 Claude Code 的登录（无前缀，换配置卡写“Claude 自带”） | `claude` 自己的登录 |
| Codex | 自己的登录（无前缀）；配了模型网关时还有网关（`<网关前缀>`，如 `mygw/`） | Codex 的登录；网关的个人密钥 |
| DeepSeek Harness | 只有模型网关（无前缀）：没有给 dsh 用的网关就用不了 | 网关的个人密钥 |
| Antigravity | 自己的登录（无前缀，写“Antigravity 自带”） | agy 的 Google 账号登录 |
| ACP | 每个配置的 agent 一个供应商（前缀 `<agent 名>/`，如 `cursor/`）：没配 agent 就没有这个 Harness | 各 agent 程序自己的登录或密钥 |

核心不带任何一家网关，网关由 `harnesses.json` 的 `gateways` 或扩展配置（[模型网关](#模型网关codex-与-dsh)）。同一个账号只列一次：Harness 自己的登录（Claude Code 的 `ANTHROPIC_BASE_URL` 加 `ANTHROPIC_AUTH_TOKEN` 或 `ANTHROPIC_API_KEY`，进程环境里没有就读用户级 `settings.json` 的 `env`；Codex 的 `config.toml` 里 `model_provider` 指的那一项的 `base_url` 和 `env_key`）和它的某个模型网关地址相同、密钥也相同时，两者是同一账号（`core/same_account.py`，密钥只比摘要）。这时模型选择里只有网关这一个供应商：自带登录里网关也有的模型不再单列，其余的列在网关名下；它们的模型 id 不变，照旧用自带登录跑，停在上面的话题不受影响（`app/launch_models.py` 的 `fold_same_account`）。扩展里的来源（经中转、包装命令跑，Covey 看不到它的地址）就是自带登录的账号时，由扩展在 `PROVIDERS` 里写 `"own_login": True` 说明，效果一样（[自己的模型来源走扩展](architecture.md#扩展)）。已下线的 Harness 和供应商（`RETIRED_PREFIXES`）、旧话题会怎样，见[已下线的功能与旧配置](legacy.md)。

| ID（启动卡名称） | 运行方式 | 原生问答 | 执行中补充 | 原生图片 | 分叉的会话 | 原生会话位置 |
| --- | --- | --- | --- | --- | --- | --- |
| `codex`（Codex） | 每个任务一个 `codex app-server` | 支持，含多选 | 支持 | 支持 | `thread/fork` | `$CODEX_HOME/sessions`，默认 `~/.codex/sessions` |
| `claude`（Claude） | 每轮一个双向 `claude -p`（stream-json） | 根任务单选、多选、自由文本 | 支持，可到“模型已读取” | 支持 | `--resume --fork-session` | `$CLAUDE_CONFIG_DIR/projects/<目录编码>`，默认 `~/.claude/projects/…` |
| `dsh`（DeepSeek Harness） | 每轮一次 `dsh --profile headless --json` | 无，经检查点提问 | 无 | 无 | 不支持 | `$DSH_HOME/sessions`，默认 `~/.dsh/sessions` |
| `agy`（Antigravity） | 每轮一个 `agy` headless（stream-json），补充时换一个续接的进程 | 无，经检查点提问 | 支持：等当前一步做完再停下续接，急的可打断命令 | 无（给路径，它自己读图） | 不支持 | 话题的轮次：`~/.gemini/covey-agy-topics/<话题>/conversations`；其余：`~/.gemini/antigravity-cli/conversations` |
| `acp`（ACP） | 每轮一个 agent 进程，说 ACP v1（JSON-RPC over stdio）；默认关，要 `harnesses.json` 的 `acp_agents` | 经检查点提问（名单打开 `live_questions` 后：agent 的表单提问当场问） | agent 协商到 `_session/steering` 时当场补充，否则排到下一轮 | agent 协商到 `promptCapabilities.image` 时随消息发，否则给路径 | 协商到 `session/fork` 时复制会话，否则不支持 | 各 agent 自己的（`session/resume`，没有就 `session/load` 续接；都不支持或会话丢了就开新会话并在执行过程里说明） |

- **原生问答**：Claude 的问题在原任务里等回答；Codex 必须回答的问题先结束本轮，回答排成续接任务。所有 Harness 都能经检查点提问（[回答模型的问题](usage.md#回答模型的问题)）。
- **原生图片**：不支持时只给本地路径。Claude 单张超过 5 MiB 或合计超出 8 MiB 帧时，放不下的只给路径（`app/turns/runs.py` 的 `_fit_images`）。
- **分叉**：管家分叉出的话题（[开话题、转交、分叉](butler.md#开话题转交分叉)）复制原话题的原生会话；不支持或原话题正在执行时改用已完成的对话记录。**换配置**都开新会话。
- **只有 Claude Code 有的**：[回退一步](usage.md#回退一步)、本轮未全部完成后自动继续、轮前压缩。
- **管家、专项负责人和辅助模型**：管家和专项负责人跑在能接 Bridge 工具的 Harness 上，核心的四个（不含 ACP，见 [ACP](#acp)）都能：Claude Code、Codex、Antigravity，以及 DeepSeek Harness（自带的 `dsh-mcp-client`）（`HarnessCapabilities.bridge_tools`）；设置里没指定时先用 Claude Code，没有就依次找 Codex、Antigravity，再找 DeepSeek Harness（`app/butler_harness.py`）。负责人和管家用同一套配置（网页设置「模型」页“管家和负责人”一段），某个专项要单独换点专项卡的「换配置」（[专项 · 负责人用哪个 Harness](projects.md#负责人用哪个-harness)）。负责人只读：Claude Code 只给读和搜索的工具，Codex 跑只读轮（见[执行权限](#执行权限)），Antigravity 用本轮的拒绝规则，DeepSeek Harness 用 read-only 权限预设（没有可用沙箱的机器上 bash 整个不能用），见[专项 · 负责人只读](projects.md#负责人只读)。后台的一问一答经辅助模型，默认跟着管家换（`ask_once`；DeepSeek Harness 和扩展里没声明 `ask_once` 的 Harness 不能一问一答，不在候选里；[配置 · 辅助模型](configuration.md#辅助模型)）。扩展里的 Harness 没声明 `bridge_tools` 的不能当管家、负责人。
- **每个内置 Harness 都有的**：限流（429）和临时故障（过载、5xx、连接断开）后[自动重试](reference.md#自动重试)（能力位 `retry` 里的 `rate_limited`、`server_fault`）。各家怎么认出这两类写在下面各自的“失败”一行；登录失效、额度用完、模型不存在、请求被拒、安全拒绝和停止不重试。
- **交接摘要**（[换配置之后](reference.md#换配置之后)）：Claude Code、Codex 在原会话的分叉上写；Antigravity 和 dsh 的命令行只能续接会话（`--conversation`、`--session-id`），续接会把摘要这一轮留在原会话里，所以不写，新模型拿最近 3 轮原文。

## 安装和登录 Harness

`./install`（[安装](install.md)）的前提只有一条：机器上已装好并登录了 Claude Code、Codex 或 Antigravity 之一，不用每个都装。安装器和机器人都不替你安装、不替你登录；安装时对 Claude Code、Codex 和 Antigravity 各真实调用一次模型（`service/installer.py` 的 `PROBED`），没登录、网络不通会逐个说明，没调通的不启用，没装的合成一行。`PATH` 里找不到时再看 `~/.local/bin` 和 `~/.claude/local`，找到就把目录加进服务的 `PATH`（`locate`）。

- **Claude Code**：按[官方说明](https://docs.claude.com/en/docs/claude-code/setup)安装，在 `claude` 里登录；验证：`claude -p "ok"` 有回答。
- **Codex**：按[官方说明](https://github.com/openai/codex)安装，`codex login`；验证：`codex exec --skip-git-repo-check "ok"` 有回答（不在 git 仓库里不加这个参数会被拦下）。
- **要代理才能访问模型**：运行 `./install` 前先 `export HTTPS_PROXY=http://主机:端口`（探测像网络不通时安装器也会问）；探测通过后代理和飞书域名的 `NO_PROXY` 一起写进服务环境。不能带用户名密码。

CLI 登录和注册服务要用同一个系统账号、同一套环境变量。注册时终端里的 `PATH`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`DSH_HOME`、代理变量和所有 `COVEY_*`（含旧名）写进服务清单，开机恢复后仍按它们运行；名字像凭据的不写入，见[服务清单里的环境变量](configuration.md#服务清单里的环境变量)。

### 进阶 Harness（dsh、Antigravity、扩展的）

这些要自己准备，不装也照常能用。Antigravity 装好登录后 `./install` 会探测并启用；dsh 装好、给它用的网关的密钥写进文件（权限 600）后，`./install` 不调用模型就启用（`set_up_harnesses`；密钥只在终端的环境变量里时服务拿不到，安装器会说写进哪个文件），已经装过的重跑一次 `./install` 就加上。扩展的 Harness 由扩展的安装钩子在 `./install` 第 3 步报告并启用，准备方法看扩展的 README。不用 `./install` 时按[手工加一个 Harness](#手工加一个-harness) 加进 `harnesses.json`。

| Harness | 准备什么 |
| --- | --- |
| dsh | `npm install -g @deepseek-ai/dsh`，再配一个给 dsh 用的 Anthropic Messages 网关（[最小网关示例](#最小网关示例)），没有网关用不了 |
| Antigravity | 官方脚本 `https://antigravity.google/cli/install.sh` 安装（装到 `~/.local/bin/agy`），在运行机器人的账号下跑一次 `agy` 选 Google OAuth 登录。见 [Antigravity](#antigravity) |
| ACP | 装好并登录要接的 agent（Cursor CLI、Gemini CLI、Qwen Code 等说 ACP 的），在 `harnesses.json` 的 `acp_agents` 里写它的命令。见 [ACP](#acp)；`./install` 不探测它 |

准备好后在每个 CLI 里用自己的账号发一次真实请求：模型出现在列表里不代表当前账号能调用。可执行文件不在 PATH 里时，用 `--<名字>-cmd` 写绝对路径（[常用参数](#常用参数)）。

## 选模型

启动卡的模型每项写作“Harness · 供应商 · 模型名”，Harness 自己的供应商不写（“Claude · Opus 5.5”“Codex · MyGW · GPT-6 Astra”）。选模型就选定了 Harness 和供应商，之后可以[换配置](usage.md#换配置)。没有上次选择时预选 Codex 的 `--model`（不在目录里时选第一项）；`models_first` 可以把常用的排到前面（[`--harness-config` 文件](#--harness-config-文件)）。

### 模型目录

启动卡只列出各 Harness 实时读到的模型（`app/launch_models.py`）：后台每 5 分钟刷新，15 分钟内没刷新成功的 Harness 从启动卡上消失（只是超时没回应时上次的目录最多再用 1 小时，`KEEP_UNANSWERED`），点卡片时不做慢查询。目录里标为弃用、移除或隐藏的不列；失败时 `bridge.log` 记 `launch catalog unavailable harness=<ID> error=<错误类名> detail=<原因>`。

| Harness | 目录来源 |
| --- | --- |
| Codex | `~/.codex/models_cache.json` 里 `visibility` 为 `list` 的模型，加各网关 `/v1/models` 里 `openai-responses` 协议的模型（`<网关前缀><模型>`）；都读不到时 Codex 不出现 |
| Claude | 一次 `claude` 双向初始化返回的模型和档位；接托管网关时含网关 `/v1/models` 的模型 |
| dsh | 给 dsh 用的网关 `/v1/models` 里 `anthropic-messages`（或 `anthropic`）协议的模型 |
| Antigravity | `agy models` 列出的（当前 Google 账号能用的）。末尾是档位的 ID（`gemini-4-neon-high`）合成一个模型、档位做思考预算，没有档位的单列；没登录时不出现 |
| ACP | 每个 agent 自己说的：`session/new` 回的模型（`models`，或类别是 `model` 的配置项），否则 `acp_agents` 里写的 `models` 或 `models_command`；每个 agent 一小时内只问一次（`<状态目录>/acp-models/<agent>.json`）。没配 agent 时不出现 |

另外不列：扩展按自己规则隐藏的模型和档位；Claude 的旧版本（`claude-sonnet-`、`claude-haiku-`、`claude-opus-4-` 开头的，带不带网关前缀都算；别名 `sonnet`、`haiku` 照常列出）；网关目录里的 `auto`、`auto-max`。已固定在这些模型上的话题照常运行。

### 思考预算登记

一个模型有哪些思考预算档位、没人选过时用哪档，只在 `core/budgets.py` 一个地方定，按 Harness、供应商、模型查：

- **档位**：上表各 Harness 的目录报出来的（网关和扩展的模型按它们目录里写的），刷新目录时整理成从低到高存进 `<状态目录>/launch-models/<harness>.json`。启动卡、换配置卡、代答卡、网页的设置（管家、负责人、新话题默认、辅助模型、备用调度）、开新话题、换配置和插件的模型绑定都按这个顺序列，同一个 Harness 下同一个模型哪里都一样。哪个模型少报或多报了档位，改它的目录（网关或扩展报出去的数据），不在界面上各自补。
- **默认档**：后端点名推荐的那档；没有就取次高档，次高档是 xhigh 或更高时才取（Opus 默认 xhigh 而不是 max）；不然取最高一档（不算 ultra、ultracode 这种编排模式）。选模型时没人选过档位、以前存的“推荐”“模型原生默认”，都画成并跑这一档。
- **存下的档位这个模型现在没有时**（目录改过以后的旧话题、以前的设置、旧卡片上的点击）：各处一样，跑它下面最近的一档（下面没有就跑最低一档），卡片和网页上也画成这一档；每轮提交前按同一规则换算，`bridge.log` 记一行 `model settings budget <Harness>/<模型>: saved … runs as …`，旧话题照常能跑，不再被后端以“不支持所选推理档位”拒掉。存的值不改，模型以后又报出这一档时照原来的跑。模型不在目录里（目录还没读到）时原样交给 Harness。

## Codex

- **准备**：装 `codex` 并用本人账号登录；任务开始前只检查可执行文件。
- **运行方式**：每个任务一个 `codex app-server`，经 stdio 通信。命令、文件修改、MCP 工具、计划和子 Agent 都进执行过程（命令没有写说明的字段，桥接规则要它在命令第一行写一行 `# 这一步做什么`，执行过程显示这句；没写时显示去掉开头样板以后真正在跑的命令）；模型、推理强度、工作区和权限每轮传入；`agents.max_threads=4`。桥接规则在新会话首轮的用户输入开头，续接轮附提醒和约定（[一次运行](architecture.md#一次运行)）。
- **原生提问**：不需要停下的显示在任务卡上，其他工作继续；必须先回答的让本轮先结束，回答后在同一会话继续。
- **开发者指令**：线程只认创建时的 `developerInstructions`（续接、fork、`turn/start` 都改不了，压缩后保留），所以那里放桥接规则（系统级，见[架构 · 续接轮的规则](architecture.md#续接轮的规则)）和线程不变的提问说明（`backends/codex/appserver.py` 的 `thread_instructions`：负责人的、代答的，或通用的）；按这一轮 `TOOL_LIMIT` 变的说法（`codex_instructions`：协作咨询）放在这一轮输入的末尾（`turn_instructions`）。各轮的说法：普通轮（要问的写检查点 `questions`，request_user_input 只在不答就做不下去时用）；协作咨询轮只留子 Agent 一句（不问、不写检查点）；负责人轮不写检查点，要用户定的事用负责人的 Bridge 工具 `project_ask` 问（`core/butler_tool_specs.py` 的 `LEAD_ASK_TOOL`），不用 request_user_input；代答轮不问用户、不写检查点，要本人表态的在回复第一行写 `[不回复]` 交还本人，app-server 关掉 request_user_input（`PROXY_TURN_FLAGS`；网关模型的普通话题仍用 `PROXY_FLAGS`，照常能问）；群成员只读轮不写检查点。
- **工作区只读工具**：每个会话挂本任务专用的 `bridge_workspace` MCP 服务，可读工作区、附件目录和换配置的 `handoff/`，拒绝 `..`、符号链接和二进制；实际权限只由 `--sandbox` 决定。
- **本轮结果**：thread 和 turn 双重绑定，只用当前 turn 的完整 items（不完整时按 ID 回读），取 `final_answer` 阶段的 agentMessage。子 Agent 恢复要读的会话文件在 rollout 里（能力 `session_files`）。
- **执行指标**：token 取 `thread/tokenUsage/updated` 的累计减本轮基线（`CodexTurnUsage`），子 Agent 会话各自减基线；生成时间从 `turn/start` 计，扣除工具和提问区间（重试也算在内，token/s 会偏低）；TTFT `codex_item`、`codex_delta`。
- **管家的工具**：管家跑在 Codex 上时（网页设置「模型」页“管家”一段的 Harness），它那一轮的线程另挂 Bridge 工具服务 `bridge`（`backends/codex/appserver.py` 的 `bridge_servers`），工具等待上限 `tool_timeout_sec` 150 秒，比服务自己的 120 秒长。`approvalPolicy: never` 下调用不弹审批（0.167.2 实测）。
- **失败**（`backends/codex/turn.py` 的 `codex_failure_code`，按 `codexErrorInfo` 分，不看原文）：`usageLimitExceeded`、`rateLimitExceeded` 或 429 记 `rate_limited`，原文说 quota exceeded、billing、要升级套餐的记 `quota_exhausted`；`serverOverloaded`、`internalServerError`、`flexUnavailable`，以及连接失败或中断（`httpConnectionFailed`、`responseStream*`、`responseTooManyFailedAttempts`）没有状态码或是 500、502、503、504、529 的记 `server_fault`（原文说的是账号的事，如 could not authenticate、sign in again 记 `authentication_error`，insufficient_quota、额度用完记 `quota_exhausted`：`core/limit_reset.py` 的 `account_fault`）；带别的状态码的连接错误还是 `transport_error`；`unauthorized` 和 401、403 记 `authentication_error`（网关每日额度的 403 记 `quota_exhausted`）；安全审查拒绝（`cyberPolicy`、`bioPolicy`、`misalignmentPolicyViolation`，或 OpenAI 固定的那句 “Invalid prompt: your prompt was flagged as potentially violating our usage policy”，codex-cli 0.167 把它报成 `other`）记 `policy_refusal`，不自动重试；`modelNotFound` 记 `model_unavailable`；请求错误、上下文超长和其余的记 `root_failed`。失败卡片的技术详情写“Codex 原话：<错误类型>: <原文>”（`said_words`，所有错误都写，没归类的也一样），运行日志（`runner.log` 的 `backend stderr`）也记一份；没有 turn 错误就结束的（app-server 退出、协议错误），写 app-server stderr 里最后一条报错行（只留 ERROR、panicked、error: 这类行，其余的不读），没有就写退出码。
- **交接摘要**（`backends/codex/handoff.py`）：在原会话的 `thread/fork`（`ephemeral`，不写 rollout，原会话不动）上请原模型写，单独起一个 app-server，`CODEX_HOME` 用协作同款的私有目录（只链登录和会话，不带用户的 MCP、hook、规则、插件、记忆），只读沙箱、不审批，关掉两种 shell（`shell_tool`、`unified_exec`）、子 Agent、网页搜索、浏览器和看图等工具，不挂 Bridge 工具和工作区只读工具，服务端发来的审批或提问一律拒绝；最多 180 秒，超时或停止时关掉 app-server 并停它的进程组。网关模型同样经一个本轮的中继。
- **原生压缩**：Bridge 不改 Codex 的自动压缩（不传 `model_auto_compact_token_limit`），模型目录没给 `auto_compact_token_limit` 时由 Codex 自己定（0.172.0 的 27.2 万窗口模型，任务卡报的窗口是它的 95%，即 25.84 万；轮末上下文实测最高 24.48 万，约为 27.2 万的 90%）。
- **网关模型的轮次不读写 Codex 记忆**（`backends/codex/appserver.py` 的 `server_flags`，和代答轮一样关掉 `features.memories`、`memories.generate_memories`、`memories.use_memories`）：你在 `config.toml` 里开了记忆时，app-server 一启动就在后台把同一个 `CODEX_HOME` 里别的会话（官方账号的也在内）整理一遍，用的是这一轮自己的模型服务，网关模型的轮次就发到网关去了（codex-cli 0.172.0 接本地假网关实测）；读进来的记忆也会跟着这一轮的请求发到网关。官方账号的轮次照旧。
- **参数**写在 bootstrap 命令上，不进 `harnesses.json`（[常用参数](#常用参数)）；网关模型见[模型网关](#模型网关codex-与-dsh)。

## Claude Code

- **准备**：装 `claude` 并登录。任务开始前跑 `claude auth status --json`，未登录不执行；通过后 5 分钟内沿用结果（`app/availability.py` 的 `LOGIN_REUSE`）。环境要靠交互式 shell 才齐全时加 `--claude-login-shell`（任务、模型目录和回退的命令经 `bash -ic` 启动；登录检查不经这层，`--claude-cmd` 仍要在 `PATH` 上或写绝对路径）。
- **运行方式**：每轮一个双向 `claude -p --input-format stream-json`。桥接规则每次启动都用 `--append-system-prompt` 追加在 Claude Code 自己的系统提示后面（会话沿用第一次的，压缩后按当次的重新生成）；之前开的、系统提示里没有规则的老会话，续接轮照旧在用户消息里附格式提醒、工作区和检查点约定。见[架构 · 续接轮的规则](architecture.md#续接轮的规则)。
- **问答**：只回答本轮根任务发出、和已观察到的工具调用一致的 `AskUserQuestion`（1 至 4 题、每题 2 至 4 个选项）；保密问题、子 Agent 的提问和其他权限请求一律拒绝。待答问题属于原任务进程，进程结束后失效。
- **补充**：Claude 进入会话后才能接收，之前先保存；送达未确认的不自动重发。图片格式不支持时本轮失败。
- **压缩**：`--claude-auto-compact-window TOKENS` 给子进程设 `CLAUDE_CODE_AUTO_COMPACT_WINDOW`（一轮中途）；不设时子进程的环境原样传下去，由 Claude Code 按模型自己定压缩窗口（1M 模型的会话实测在 96.7 万～97.5 万 token 处压缩，2.1.x），CLI 自己也建议保持 auto；设得比这低，一轮中途会更早压缩，细节丢得更早。轮间压缩在续接的一轮开始前做：Bridge 要求（`compact_first`，如管家的阈值），或设了 `--claude-compact-between-turns TOKENS` 且上一轮结束时上下文达到它；用单独的 `claude -p --resume <会话>` 发 `/compact`，会话 ID 不变，token 算进本轮；失败或 20 分钟没完成按原上下文继续。
- **回退一步**（[用法](usage.md#回退一步)、[机制](architecture.md#回退一步)）：子进程带 `CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING=1`；去掉一轮用 `--resume-session-at`，改回文件用 `--rewind-files`。
- **不用 Claude Code 自带的定时任务**（`backends/claude/argv.py` 的 `NO_CRON`）：每轮带 `CLAUDE_CODE_DISABLE_CRON=1`。它的持久定时任务记在工作目录的 `.claude/scheduled_tasks.json`，同一个目录一把调度锁；建任务的进程一走（Covey 每轮结束进程就退出），下一个在这个目录启动的 Claude Code 会把锁接过去（2.1.331 的 “recovering stale scheduler lock”），话题、管家、负责人又常在同一个目录里跑，别的轮次就会用自己的工具和权限去执行别人建的任务。要定时回来看用 Covey 自己的[到点回来看](usage.md#到点回来看)和[周期任务](usage.md#周期任务)。
- **会话保留天数**（`core/claude_retention.py`）：Claude Code 按它自己的 `cleanupPeriodDays`（`settings.json`，缺省 30 天，要正整数）删掉整个配置目录里更早的会话文件，更早的话题就接不上、回退一步也读不到。诊断页和 `./install` 读 `$CLAUDE_CONFIG_DIR/settings.json`（没设就 `~/.claude/settings.json`；项目级和托管的设置不读），缺省或少于约 90 天时提示加一行 `"cleanupPeriodDays": 3650`；Covey 只提示，不改你的 Claude 配置。
- **交接摘要**（`backends/claude/handoff.py`）：话题从有会话的 Claude 绑定换走后，新绑定的第一轮先用原模型在原目录 `--resume <旧会话> --fork-session`，请它写一份约 1500 字以内的交接摘要（最多等 180 秒，不带跳过权限和 Bridge 工具，分叉的会话用完删掉）。哪些情况不做见[使用参考 · 换配置之后](reference.md#换配置之后)和[架构](architecture.md#话题中途换配置)。
- **子 Agent 守则与 hook**（`backends/claude/hooks.py`，默认启用）：每轮的 initialize 请求注册 SDK hook 回调，由 `backends/claude/control.py` 应答 `hook_callback`。子 Agent（Explore 除外，它有自己的提示词）开工时 `SubagentStart` 给它四句守则：替主 Agent 干活、不对用户说话也不发消息和文件；最终回复写清做了什么、结果、没做完的、产物绝对路径；要用户拍板的不可逆的事不猜，用能原样转给用户的问题收尾；之后可能被带着答案叫回来。有 Bridge 工具的轮次（管家、负责人）注册 `PreToolUse`：子 Agent 调 `mcp__bridge__*` 被拒，理由是“写进最终回复，主 Agent 会转达”；主线程自己调照常。管家这一轮（用户没说“你直接做”）另注册 `PostToolUse`：主线程调满 6 次非 Bridge 工具时提醒一次交给话题（`app/butler/butler.py` 的 `tool_nudge`；能力 `nudges`，别的 Harness 由 Bridge 数工具步骤、作为补充送进去，见 [管家](butler.md)）。若上下文传入 `tool_budget`，管家这一轮还会注册不限工具名的 `PreToolUse` 在超出次数后拒绝（能力 `tool_budget`，默认不启用）。
- **子 Agent 的模型**（`backends/claude/subagents.py`，网页设置页在“用哪个模型”一段、紧挨新话题）：默认“轻量”，子进程带 `CLAUDE_CODE_SUBAGENT_MODEL=sonnet`，并用 `--agents` 把内置 Explore 换成只读、跑在 Haiku 上的同名子 Agent；“跟主模型”两样都不加。Claude Code 接的网关认不出 `sonnet`、`haiku` 别名时选“跟主模型”。
- **模型目录**：一次双向初始化，不提交 prompt。档位只取模型声明的 `low` 到 `max`，声明了 `xhigh` 的另有 `ultracode`。模型网关和扩展接进来的模型也一样：`ultracode` 是 Claude Code 自己在 `xhigh` 上加的工作流编排，发给模型的思考预算还是 `xhigh`，模型能跑 `xhigh` 就能跑它；协议桥把 `ultracode`、`ultra` 都按 `xhigh` 转给上游。子进程带 `CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY=1`，经 `ANTHROPIC_BASE_URL` 接托管网关时还列出网关的模型（如 `claude/claude-opus-5`）；某次一个都没列出时沿用 24 小时内的 `<state>/native-models/claude-gateway.json`。已删除的网关模型的话题在启动前失败，提示换配置。
- **本轮结果与收尾**：只取当前调用的 JSONL，result 文本等于最后一条完整根消息才算数。最终 result 后关输入，约 10 秒后停止进程组（还有补充没被接收时不关）；关了输入以后 CLI 再发来的控制请求（hook 回调、工具权限、问题）不再应答，只在任务日志里记一行：结果刚出来时，回合里排队的通知可能唤醒后台子 Agent，CLI 会再要一次 `SubagentStart` hook，这时往已关的输入写应答会把已经收好的回复判成传输失败；输入还开着时写失败照旧算传输失败。后台命令或子 Agent 结束时 Claude Code 会再起一轮通知，机器人等它们全部结束，只受 `--claude-timeout` 约束，这一轮的回复是各轮回复按顺序连起来（紧挨着的相同段落只留一段，`backends/claude/completion.py` 的 `final_texts`）。有结果后 CLI 非零退出时按部分结果投递（会话封住）；因停止或超时结束、已有完整回复的照常发出并加说明。原生错误详情在 `<状态目录>/claude-diagnostics/<run-id>.json`，不要外传。
- **命令先排队等席位**（只对用 `--claude-cmd` 指向包装脚本的部署有用，默认不生效）：包装脚本要先排队等网关空位时，CLI 还没启动，initialize 没人应答。脚本在 stderr 至少每 30 秒写一行 `covey queue: {"ahead": 1, "running": 3, "cap": 3, "limit": 3600, "name": "<网关名>"}`（字段都可省；`limit` 是它最多等几秒，到了自己退出），轮到时写 `covey queue: {"admitted": true}` 再启动 Claude Code。Bridge 据此一直等它的初始化回答（不超过 `limit`，最多 4 小时，此后再等 30 秒），任务卡状态行写“排队”；停写超过 30 秒、过了 `limit`，或还没轮到就自己退出，都记 `queue_timeout`。不写这种行的命令照旧只等 30 秒（`initialize_timeout`）。这些行不进失败日志的 stderr 摘录。
- **限流与额度**：429 记 `rate_limited`（会自动重试），529、500、502、503、504、连接重置、流空闲超时记 `server_fault`（临时故障，会自动重试；但原文说的是账号的事时不算：网关把登录失效、额度用完也回成 5xx，Claude Code 照样说“服务端问题，通常是暂时的”，这时按原文记 `authentication_error` 或 `quota_exhausted`，不自动重试，`core/limit_reset.py` 的 `account_fault`），402 记 `quota_exhausted`，451 记 `model_blocked`（后两种提示换配置）。明确的官方拒绝或降级会停止当前任务，见[官方拒绝与降级停止](policy-stop.md)。失败时 result 行里的 API 状态和错误原文（`errors`，或出错的 `result`）写进卡片技术详情（`completion.claude_words`）；没有 result 行就结束的（网关断开、会话找不到、进程退出），写 stderr 里说明原因的最后一行（如 `claude gateway: RemoteDisconnected`、`No conversation found with session ID`，`process.said_words`），stderr 也没有时写传输失败的原因、阶段和退出码。
- **执行指标**：输出 token 是每条消息最大的 `output_tokens` 之和；缓存取 `cache_read_input_tokens`、`cache_creation_input_tokens`；子任务按 `parent_tool_use_id` 算，退出后读 `subagents/agent-*.jsonl` 补值；上下文取 result 的 `modelUsage`；生成时间扣除 tool_use 到 tool_result；TTFT `claude_delta`。

## Antigravity

Antigravity 是 Google 的 Agent 开发平台，这里用它的命令行 `agy`（替代了 Gemini CLI），跑当前 Google 账号能用的模型。

- **安装**：`curl -fsSL https://antigravity.google/cli/install.sh | bash`，二进制在 `~/.local/bin/agy`，之后它在后台自己升级；按 1.5.13 验证过。
- **登录**：在运行机器人的系统账号下执行一次 `agy`，选 “Google OAuth”；没有浏览器时它打印授权链接，在自己的浏览器里登录后把授权码贴回终端。没有 D-Bus 时令牌存在 `~/.gemini/antigravity-cli/antigravity-oauth-token`，不进机器人的记录。一台机器一个登录，agy 没有切账号的参数，只按 `HOME` 找登录。也可以用 Gemini API 密钥或 Google Cloud 项目登录（[官方说明](https://antigravity.google/docs/install)）。没登录时启动卡上没有它，已有话题的一轮以“还没有登录”失败。
- **运行方式**：每轮一个 `agy --output-format stream-json --input-format stream-json --disable-slash-commands --dangerously-skip-permissions [--conversation <会话>] [--model <模型>] [--effort <档位>]`，正文作为一行 JSON 从 stdin 传入后关闭，跑完这一轮就退出。续接用 `--conversation`，会话 ID 和 `init` 里的不一致时按协议错误失败。
- **本轮结果**：最后一行 `result` 的 `status` 为 `SUCCESS`、零退出码。正文取最后一个工具、子 Agent 或系统步骤之后模型写的字（`result.response` 把这一轮的字全拼在一起，取出的不是它的结尾时退回整个 `response`）；子 Agent 的步骤不算本轮正文。
- **事件与用量**：文字增量是正文和进展说明，工具步骤按名字显示；工具输出和思考不上卡片。每一步写模型自己说的这一步做什么：agy 的 stream-json 不带调用的 `toolSummary`（实测 1.5.14：`run_command` 只流出 `CommandLine`），Bridge 按步骤号和参数从本机 agy 的会话库（`$HOME/.gemini/antigravity-cli/conversations/<会话>.db`）只读查出来写在前面（`backends/agy/trajectory.py` 的 `tool_summary`）；查不到（设备上的回合、agy 换了存法）时用命令第一行的 `# 注释`，再没有就显示去掉开头样板以后真正在跑的命令。`schedule`（定时等待）写回来做什么和多久以后；`edit_file`、`write_file`、`update_steps` 按修改文件、写入文件、更新计划显示。用量取每个 `agent_response` 步骤的 `usage`（`input_tokens` 不含缓存读取，`output_tokens` 含思考），没有时才用 `result.usage`，而且只在这个进程新开会话时用：`result.usage` 是整段会话累计的，续用的会话里拿它会把以前各轮都算进这一轮（实测：管家一轮开头几秒被补充打断、第一个请求还没结束，这一轮记成了会话累计的 1.6 亿输入）；每一步的三项之和是下一步开始时的上下文（`context_tokens`，管家的压缩阈值读它）。不报 `context_window`：`agy models`、stream 的 init/step/result 行和本机会话库里都没有模型窗口。dsh 同样报 `context_tokens`（最近一步的输入含缓存加输出），网关模型目录没有窗口字段，不报 `context_window`。
- **模型和档位**：启动卡的预算就是 `--effort`；模型目录（`launch-models/agy.json`）说没有这个档位时不启动，没有档位的模型不传 `--effort`。
- **失败**（`backends/agy/errors.py` 的 `error_code`）：`result.error` 像登录失败记 `authentication_error`；带安全拦截字样（SAFETY、PROHIBITED_CONTENT、违反政策等）的记 `policy_refusal`（不自动重试）；模型不是这个账号的或已下线（`invalid model selection`、`unknown model key`、`model not found`，结果里没说、只在 stderr 说的也算）记 `model_unavailable`；像额度用完、又没说什么时候恢复的记 `quota_exhausted`；像 429、限流，或额度说了恢复时间（reset after、Resets in、per minute、until 某时）的记 `rate_limited`，恢复时间写进 `limit.reset_at`，自动重试等到那时；恢复在 6 小时以后的（如 `Individual quota reached … Resets in 157h…`）记 `quota_exhausted`，不自动重试，没配 [Antigravity 多账号](quota.md#antigravity-多账号) 时还把这台机器的登录在这个模型分组（Gemini、Claude/GPT）上挡到恢复（`accounts.hold`）：期间新的一轮开工前就停，说清几点恢复；最后一次失败 10 分钟后放一轮过去再看。话题绑的带前缀网关或扩展模型不在该供应商已存的模型列表（`launch-models/agy.json`）里时，开工前就停，记 `model_unavailable`（`AntigravityBackend.start_refusal`，经 `app/turns/runs.py`；列表为空、该供应商没有条目、用 agy 原生或默认模型、在设备上跑时不查，原生模型由 agy 自己判，避免 5 分钟目录缓存或登录态切换窗口把正常模型拦死；登录文件或活跃多账号变化时目录会提前重刷，原生模型跑通而缓存缺失时也会触发自愈刷新）。`UNAVAILABLE`、`INTERNAL`、`DEADLINE_EXCEEDED`、50x、过载、连接重置或断开、“network issue” 记 `server_fault`；会话已经开始（收到过 `init`）后 agy 报 `NOT_FOUND (code 404)` 的也记 `server_fault`（`errors.py` 的 `outcome`：实测是做了几步之后的偶发故障，只丢了那一次模型请求，重跑就过，agy 自己标的 `retryable:false` 不作数），会话开始前的照旧；这种 404 先不结束这一轮：同一会话起新进程接着做一次（`runtime.py` 的 `MAX_LOST`，消息是 `LOST_RESUMED`：说明只丢了一次请求、已做完的仍然有效、上一条回复写完了就完整再写一遍；执行过程里多一条“Antigravity 服务端对一次模型请求回了 NOT_FOUND（404），在同一个会话里接着做”），再报才按 `server_fault` 结束、交给自动重试。会话开始后 agy 只报一句不带原因的 `INVALID_ARGUMENT (code 400): Request contains an invalid argument.`（`errors.py` 的 `BARE_400_RE`：整句后面只许跟 agy 自己加的 `(response may be truncated)`，同一次报错里每个 400 都得是这一句）也当丢了一次请求：同一会话接着做一次（执行过程写“Antigravity 服务端对一次模型请求回了 INVALID_ARGUMENT（400，没说原因），在同一个会话里接着做”），再报就按 `root_failed` 结束、不自动重试（每次重试都要把整段上下文再发一遍）；带具体原因的 400（工具 schema 不合法、上下文超窗口、地区不支持、网关不收的文件类型）照旧，不重试。`stream error` 要独立成词，网关的 `Upstream error (400)` 不算服务端故障。`AGY_ERROR` 里的 `error_id`（`<trajectory>-<步号>`）不参与判断，步号 401、429 不当成登录失败或限流（`ERROR_ID_RE`）；它作为“报错号”写进失败卡技术详情（`RunResult.backend_error_id`，记录里的 `failure_error_id`），找 Antigravity 那边查这次请求用它。子代理的请求报 404 时 agy 自己停掉那个子代理、主会话照常往下走，提示里让模型把同一个任务原样重派一次（`bridge.py` 的 `SUBAGENT_LOST`）；其余 `root_failed`。点了停止后 agy 以错误收尾的，限流和故障都按停止记。模型不可用、额度几点恢复写进卡片标题（`failure_words`）；不论哪类错误，agy 的原话（结果里的 error，没有时取 stderr 里 `AGY_ERROR` 的 short_error 或 `error:` 行，`said_words`）都写进卡片技术详情；stderr 最后几行（去掉登录链接、隐藏凭据）进运行日志，一行超过 400 字时截掉中间、标明省略了多少字、留下结尾（`AGY_ERROR` 的 `retryable`、`error_id` 在最后）。
- **补充**是“停下再接着做”（`AgyControl`）：agy 运行中不收新消息，收下补充即“后端已接收”，先暂存在 `AgyControl.pending`。要等 agy 收下这一轮的话（打出根会话的 `user_input` 步骤）才收补充：只打出 `init` 时它还在把这句话送进会话，这时停下它，这句话就没进会话，续接的进程只带着补充（1.5.30 实测：`init` 后约 150 毫秒收到 SIGINT，agy 关停中送消息失败，负责人那一轮丢了用户原话和专项状态）；在那之前来的补充按“还没准备好”暂存，每秒再试，收下后再送。有工具或子 agent 步骤在跑时不打断（适配器在步骤开始时调 `step_started`，带上 shell 工具的命令，步骤结束时调 `step_done`：结束的状态是 `ENDED` 里的，除了 `DONE`，1.5.20 实测工具出错是 `ERROR`、命令被停是 `CANCELED`，这两种在执行过程里记失败；没见过的状态当作还在跑，日志记一次，免得把还在跑的命令当成做完、被补充或卡住处理停掉），等最后一个在跑的步骤结束才给 agy 发 SIGINT；没有步骤在跑时立即发。补充和步骤结束同时到：判断都在 `self.lock` 下，只中断一次，不丢、不重复送。agy 以 `interrupted` 结束并保留已做的部分；它还在跑的命令先 TERM、5 秒后 KILL；然后同一会话起新进程，消息是补充，这时算“模型已读取”。急的补充（20 秒）和回执上的「马上读」调 `AgyControl.stop_command(note)`（本机的 `capabilities.command_stop`，设备上关）：在跑步骤的命令命中 `core/steer.py` 的 `keeps_running`（推送、部署）时返回 `kept` 不打断，没有命令在跑、正在收尾、只在等子 agent 时返回 `reason`，否则走同一条 SIGINT，`note` 排在补充前面。两种续接文案：被打断的写“停下来的命令没有跑完”，步骤之间送达的写“上一步做完后停下来读这条补充”；两种和换环境续接（`SWITCH_RESUMED`）都要求“最后的回复要写完整的结论”，因为任务的回复只取最后一个进程写的（`StreamRows.reply`）。暂存期间用户点停止或任务结束：`take()` 取走的补充没有发出 `steer_read`，`end_unread_steers` 把它记成“模型读到之前就结束”（有回执的显示“重新排队执行”，管家的在停止时不重排，见 `requeue_lost`）。代价：一步跑很久（全量测试）时补充要等它结束，出口是急的补充和「打断」。
- **模型请求卡住**（`StallWatch`，`COVEY_AGY_STALL_MINUTES`，默认 10 分钟，`0` 关）：agy 在模型思考时一行都不输出，自己也不给请求设空闲超时；模型服务把流开着却不再发数据（收到响应头后断流，或连响应头都没有）时，agy 会一直等到有人点停止（实测：一个过载的端点让 7 轮各停了 13 到 103 分钟，同期回来了的 1842 个请求，首包最慢 59 秒）。所以本机的每个 agy 进程都有人看着：从进程起来算（开轮前的压缩不算），这么久一行没输出、没有工具或子 Agent 步骤在跑（任何会话的，后台命令在跑时它那一步一直是 `ACTIVE`）、也不在等 `schedule` 的定时器时，按补充那样停下它（SIGINT，留下的进程照样收掉），同一会话起新进程，消息是 `STALL_RESUMED`：说明刚才那次请求没有回应、没有命令被打断（有派到后台还没回来的子 Agent 时再说一句它也停了、要结果就重新派），上一条回复写完了的话完整地再写一遍；执行过程里多一条“模型请求 10 分钟没有回应，已停下这次请求……（第 N 次）”。一轮最多这样接着做 2 次（`MAX_STALLS`），第 3 次卡住按 `server_fault` 结束这一轮，技术详情写“连续 3 次……没有回应”，由自动重试稍后再试。有补充暂存着时一起带上；agy 还没收下这一轮的话就卡住的，把原话再发一遍。设备上的轮次不看（进程不在本机）。
- **后台命令期间的进展说明**（`backends/agy/transcript.py` 的 `NoteWatch`）：agy 的 stream-json 按步骤顺序输出，派到后台的命令（`run_command` 超过 `WaitMsBeforeAsync`）那一步一直算在跑，它后面每一步的行都排在它后面，等命令结束才一起打出来，模型这期间写的进展说明也一样（1.5.23、1.5.24 实测：一条 19 分钟的后台命令期间模型写了 33 条说明，全在命令结束后的两秒内才打出来，执行过程看起来一直没动）。agy 自己的转写照常一步一步实时写（`$HOME/.gemini/antigravity-cli/brain/<会话>/.system_generated/logs/transcript.jsonl`，它的钩子读的 `transcriptPath`），所以本机的每个 agy 进程都有人看着：有步骤在跑、10 秒没输出一行时，每 5 秒读一次转写新写的行，模型带工具调用的一段话（就是工具开始时会变成进展说明的那段字）、步骤号比这个进程已经打出来的都大，就按 stream-json 里它那一步的键先写进执行过程；那一步的行后来打出来时不再重复。没有工具调用的一段可能是答案，照旧等 stream-json。第一次读从文件最后 4 MiB 读起，一次最多读 4 MiB，比这长的一行跳过；文件被重写变短时从它的末尾重读，说过的不再说；读不到、解析不了的照旧等 stream-json。设备上的轮次不看。
- **等键盘输入的命令**（`backends/agy/input_watch.py` 的 `InputWatch`）：agy 把命令放在自己的伪终端里跑，无头运行时没人往里输入，读终端的命令会一直等下去。比如 `tail -n 30 $(ls -t *.log | head -n 1)` 没找到日志时没有文件参数，`tail` 转去读标准输入（1.5.27 实测在 `read(0)` 上停了几个小时）；这条命令被派到后台后那一步一直算在跑，后面的行连同最后的回复都排在它后面，这一轮就结束不了，网页上显示“可能卡住”。Claude Code 里同一条命令的标准输入不是终端，读到空就结束。所以本机的每个 agy 进程都有人看着：有步骤在跑时，每 10 秒看一次 agy 下面的进程，某个进程停在读终端（`/dev/pts/*`、`/dev/tty*`）的 `read` 上、2 分钟里一次都没读完（`/proc/<pid>/io` 的 `syscr` 没变）的，只停下这一个进程（先 TERM，5 秒后 KILL），命令里别的部分接着跑，那一步结束后 agy 把憋着的行打出来；执行过程里多一条“命令里的 `…` 在等键盘输入……已停下它”。读管道、读文件的进程不算。只在 Linux（x86_64、arm64）上看，设备上的轮次不看。
- **换个环境接着做**（核心自带的 [Antigravity 多账号](quota.md#antigravity-多账号)，配了两个号才开；没开时是扩展的 `agy_turn` 钩子，[架构 · 扩展](architecture.md#扩展)，两个不能同时开）：没有时一轮和以前一样。有的话，它给本机每一轮第一个 agy 进程的环境；某个进程以额度用完、限流或没登录失败时再问它一次，它给回另一个环境就在那里接着同一个对话：agy 已经收下这一轮的话（有 `user_input` 那一步）时发一句“接着完成上面的要求”，没收下就把原话再发一遍；执行过程里多一条换号的说明；一轮最多换 3 次。用途是一台机器上的几个 Google 账号：一个账号一个 `HOME`，对话是本机文件，另一个账号能接着跑（1.5.14 实测）。账号表、额度查询（`agy -p /usage --output-format json`，不耗 token）和挑哪个账号在 `backends/agy/accounts.py`；一个号都不剩时这一轮按“额度用完”失败，写最早几点恢复（`settle`）。
- **自定义 agent 按 4 倍扣额度**（`backends/agy/custom_agents.py`）：从 agy 1.5.17 起，自定义 agent 跑的对话按“custom-agent”请求计费，扣额度是默认 agent 的 4 倍（[antigravity-cli#1890](https://github.com/google-antigravity/antigravity-cli/issues/1890)，官方说是有意为之）。算自定义的有：`--agent` 启动的，`.agents/agents/`、`~/.gemini/config/agents/` 里定义的，插件带的（`plugins/<名字>/agents/`），以及它们派生的子 agent。默认 agent 和 agy 自带的子 agent（`self`、`research`、`image-generator`、`browser`）不变。规则放 `GEMINI.md`、`AGENTS.md` 或 skills 都按原价，Covey 就是这样传规则的。Covey 拼的 agy 命令都不带 `--agent`，`tests/test_agy_custom_agents.py` 会扫这些源码，有人加上测试就失败。一轮里模型调 `define_subagent` 临时定义子 agent，或者 `invoke_subagent` 指定的不是 agy 自带的类型时，执行过程里这一步写“自定义 agent「名字」，按 4 倍扣额度”，日志也记一条。`define_subagent` 是不是一定按 4 倍，没有人实测过；它会写出一个 agent.md，所以也按自定义算。诊断页（`service/doctor.py` 的 `agy_custom_row`）查这台机器上 agy 会找到的自定义 agent：服务 `HOME` 下的 `~/.gemini/config/agents/` 和插件，服务主目录和[常用路径](usage.md#主目录与常用路径)里本机仓库各自的 `.agents/`（也包括 `.agent/`、`_agents/`、`_agent/`，从这个目录往上一直查到仓库根），`agents.json`、`plugins.json` 清单，还有 `harnesses.json` 里 `--agy-cmd` 带了 `--agent` 的情况。找到就写一行、列出位置，不影响服务状态。只查这几处，不遍历目录树；话题临时进去的其它目录查不到，要靠执行过程里的提示。
- **规则在系统级**：agy 没有追加系统提示的参数，但每轮都把 `~/.gemini/GEMINI.md`、`~/.gemini/config/GEMINI.md` 读进系统指令（压缩后也读）。本机的每一轮都在私有主目录里跑（`backends/agy/home.py` 的 `PrivateHome`），那里的 `GEMINI.md` 是你自己的（有的话）加桥接规则，超过 23000 字节的部分放进 `config/GEMINI.md`；真实的 `~/.gemini` 不写。设备上的轮次照旧把规则放在消息里。
- **会话按话题分开存**（`backends/agy/home.py`）：agy 走 LLM 网关时（设了 `AGY_LLM_GATEWAY_URL`，如经 Ark；1.5.20、1.5.21 实测），每次启动都会把会话目录里它认为“被服务重启打断”的会话接着跑（日志 `Resuming N conversation(s) interrupted by server restart`），而旁边别的 agy 进程正在跑的会话也算在里面。以前每一轮的 `antigravity-cli` 都链回同一个目录，一个新起的 agy 就会接管同时在跑的其它话题：用自己的工具和权限替它们干活（负责人的只读规则拦下普通话题的命令，普通话题拿不到负责人的 Bridge 工具，一个专项的工具答到另一个专项），Bridge 守着的原进程永远不出结果，任务卡一直“运行中”（一例 14 小时）。在一台同事的机器上统计了 5 天：走网关的 453 个 agy 进程里 328 个接管过别的会话，走 Google 登录的 2711 个一次没有；本地假网关复现同样如此，每个进程一个目录就不再接管。所以现在本机一个话题的每一轮（有没有规则、工具都一样）都用这个话题自己的 `antigravity-cli`：私有主目录里它是指向 `~/.gemini/covey-agy-topics/<话题>/` 的链接，那里的 `conversations/`、`presence/` 和会话摘要库（`conversation_summaries.db*`、`jetbox_summaries_proto.pb`）是话题自己的，跨轮保留（摘要库每轮新建的话，agy 每次启动要多花 4 到 30 秒重建）；登录、日志、`brain/`、缓存等其余各项是指回真实目录的链接，每轮开始时重新对一遍（agy 换掉了链接的，比如续签登录写成了新文件，换回链接）。要续接的会话还在共享目录里（改之前的）时，开跑前连同 `-wal`、`-shm` 挪进话题目录。没有话题的一轮、设备上的一轮照旧。终端里手动 `agy --conversation <id>` 续 Covey 的会话要在话题目录里找（`HOME` 指向一个 `.gemini/antigravity-cli` 链到它的目录）。
- **管家的工具**：agy 只从 `~/.gemini/config/mcp_config.json`（和插件）读 MCP 服务，`--settings` 不收 `mcpServers`。管家跑在 agy 上时，那一轮的 `HOME` 换成 `<state>/tmp/agy-home-*`（`backends/agy/home.py`；同一个话题每一轮用同一个目录名，按话题和真实主目录算出来，旁边的 `.lock` 保证同一时刻只有一轮在用，被占着时这一轮另起一个随机名。agy 把 `HOME` 写进提示词开头（App Data Directory 和每个 skill 的路径），以前每轮随机名，提示词从那里起就和上一轮不同，每轮第一个请求一点缓存都用不上）：真实主目录的每一项、`.gemini` 和它的 `config` 里的每一项都是指回原处的符号链接，只有 `mcp_config.json` 是这一轮自己的：用户原有的服务（文件是纯 JSON 时；带注释的读不了，这一轮就不带，`bridge.log` 记一行）加上 Bridge 的 `bridge`。开跑前问一次服务的 `tools/list`（等 10 秒，`LIST_SECONDS`）：没答、起不来或没答就退出时，日志记一条警告（服务名、用时、退出码和 stderr 第一行），改用这个服务上次同一命令和环境（每轮都变的任务键不算）列出的工具（存在 `<state>/agy-tool-lists/`，`known_tools`），一次都没列成功过才全部只列名字。这一轮要用的工具标 `tools.<名字>.eager`：agy 把它们当模型自己的工具给出去；没标的 agy 只在提示里列名字，模型要先读工具说明文件，再经它的 `call_mcp_tool` 调用。全部标上不行：agy 把一轮的 skills 和 MCP 工具算进同一份预算，超了就从最大的开始整个丢掉，声明和提示里的清单都不留，也不报（1.5.16 实测：装了很多 skills 时，管家开着专项的 21 个工具里最大的 `topic_start`（5 KB 多）没了，管家只好拿 `topic_fork` 分叉别的话题来开新的事）。所以 Bridge 按顺序挑：先是交给话题的（`topic_start`、`topic_send`、`topic_fork`、`project_send`，负责人的 `project_topic_start`、`project_topic_send`、`project_ask`），再是其余常用的，原则、知识条目、历史搜索、看板优先、整理专项，负责人的 `project_goal`、`project_remember`、`project_style`、`project_topic_stop`、`project_memory_revise`（`core/butler_tool_specs.py` 的 `SECONDARY`）排最后，加起来不超过 15000 字节（描述加参数 schema，放不下的那个工具跳过、不占预算，后面小的照样预载；`COVEY_AGY_EAGER_BYTES` 可改，0 是全部只列名字），其余只列名字。一轮结束后 Bridge 只读查 agy 会话库里最近一次请求的 MCP 清单（`backends/agy/bridge.py` 的 `left_out`），Bridge 的工具有不在里面的就在日志里记一条警告，写明是哪几个；看到它就把 `COVEY_AGY_EAGER_BYTES` 调小，或少装些 skills。`timeoutSeconds` 150。登录、会话、日志都经链接写回原处；这一轮在主目录顶层新建的文件随私有目录一起删掉。agy 会在 `~/.gemini/antigravity-cli/mcp/bridge/` 留工具说明的缓存。
- **管家的工具预算钩子**（capability `tool_budget`，`backends/agy/budget_hook.py`）：当上下文传入 `tool_budget`（管家每一轮默认 10 次，`app/prompts.py` 的 `BUDGET_CALLS`；用户说“你直接做”的那一轮不带）时，管家那一轮私有 HOME 的 `~/.gemini/config/hooks.json` 是你自己的钩子加一个 PreToolUse 命令（agy 1.5.20 的 hooks.json：命令从标准输入读这次调用，回 `{"decision":"deny","reason":…}` 拦下，回 `{"decision":"ask"}` 照常走权限；什么都不回（`{}`）也算拦，所以脚本读不懂时一律回 `ask`）。只数 agy 自己干活的内置工具（`run_command`、读写文件、搜索、联网、`invoke_subagent` 等），MCP 工具（含 Bridge 的）不数，子 Agent 自己的对话不数；计数放在私有 HOME 里，跟着这一轮走。你的 `hooks.json` 不是纯 JSON 对象时这一轮不加。
- **管家的压缩**（capability `compaction`，`backends/agy/compaction.py`）：管家跑在 agy 上、一轮结束时上下文过了设置里的压缩阈值，Bridge 等 180 秒（用户的快速追问先走），话题还空着就在同一会话上跑 agy 自己的 `/compact`：一个不带 `--disable-slash-commands`、其余参数和环境（模型、档位、`HOME`、Bridge 工具）都跟这一轮一样的进程，正文只有 `/compact`。agy 发一个 `checkpoint` 类型的请求写摘要，流里是一个 `step_type` 为 `checkpoint` 的步骤（带这次请求的用量）和空的 `result`，会话 ID 不变（1.5.16 实测：7 万上下文的摘要约 30 秒，请求的 96% 读缓存）。参数和环境一样，是为了这次请求的开头和上一轮相同、在服务端缓存还热时（Neon High 约 5 分钟，XHigh 不到 1 分钟）只按缓存计。会话太短时 agy 不压缩，把 `/compact` 当消息交给模型回答，没有 `checkpoint` 就不算压缩。`/compact` 后面的说明文字 agy 也会在压完后当消息让模型回答，所以不带说明。没赶上空闲压缩的（用户很快又发了消息），上下文到阈值 1.5 倍时下一轮开头先压，任务卡执行过程里有这一步。
- 没有原生问答、原生图片（只给路径，它用自带的 `read_file` 打开）、原生分叉（所以换配置时不写交接摘要）、回退一步；在设备上的差别见[在设备上运行](#在设备上运行)。

### Antigravity 的中途汇报

agy 默认一口气调很多工具、中间一句话不说，看执行过程的人没法判断它做得对不对、来不及纠正。两样 agy 自己的用户配置能让它中途说话。它们是你的配置，Covey 不替你写；诊断（`covey_doctor.py`）只读查一遍，开了 agy Harness、服务的 `PATH` 里找得到 agy 时才查（`service/doctor_baseline.py` 的 `agy_baseline`），缺了只提示，不算降级：

- **规则**：服务 `HOME` 下的 `~/.gemini/config/GEMINI.md`（或 `~/.gemini/GEMINI.md`）里有一段「中途汇报」：每次一两句写具体的发现；摸清方向、有实质发现、换阶段或卡住、开始慢操作前都要说；连续几批工具调用没说话时先说一句再调。诊断认这段里的“中途汇报”四个字。
- **轻推钩子**：`~/.gemini/config/hooks.json` 里登记一个 `PreInvocation` 命令钩子，连续几批工具调用或一段时间没说话时，在下一次模型调用前插一条提醒。命令里的脚本写真实主目录下的绝对路径，比如 `{"silent-nudge": {"enabled": true, "PreInvocation": [{"type": "command", "timeout": 5, "command": "python3 -I /absolute/主目录/.gemini/config/hooks/silent_nudge.py"}]}}`。本机每一轮都在私有主目录里跑（见上面“规则在系统级”），那里的 `.gemini/config` 是逐项链回真实目录的；写成 `$HOME/...`、`~/...` 时在私有主目录里展开，链接没跟上（比如钩子目录是这一轮开始后才建的）就找不到脚本，agy 记一行 `pre-invocation hook ... failed` 照常往下走，等于没装；相对路径则跟着 agy 的工作目录变。诊断对这几种写法和脚本不存在各说一行，`$HOME`、`~` 写法直接给出该改成的绝对路径。

## 模型网关（Codex 与 dsh）

模型网关是“OpenAI Responses / Anthropic Messages 兼容”的上游，由配置描述，可以有多个；核心不带任何一家的地址。配置来自扩展 manifest 的 `GATEWAYS`（`core/extensions.py`）和 `harnesses.json` 顶层的 `gateways`（自己部署时配自己的网关，例子见[最小网关示例](#最小网关示例)）。每个网关一个名字，字段：扩展带的网关（名字、地址、密钥怎么拿）写在扩展自己的 README 里。

- 必填 `base_url`（上游地址）、`key_env`（密钥所在的环境变量）。给 Codex 用的要有 `prefix`（模型 ID 前缀，如 `mygw/gpt-6`）；给 dsh 用的模型 ID 不带前缀，dsh 只用第一个声明它的网关。
- `display` 是卡上的名字；`access` 是换配置卡上“登录或密钥在哪”的提示；`harnesses` 是哪些 Harness 用它（`codex`、`dsh` 的子集，默认都用；旧配置里写着的 `pi` 照常解析、忽略）；`quota_pattern` 是 403 响应里表示额度用完的正则；`busy_hint` 是繁忙失败卡的末句。`headers` 是请求时另带的头；可选 `base_url_env`、`key_file_env`、`header_envs`（头名到环境变量）覆盖地址、密钥文件和头的值。
- 密钥先读 `key_env` 指的环境变量，再读 `key_file`（相对路径在 `$XDG_CONFIG_HOME` 或 `~/.config` 下，默认 `harness-bridge/<名字>-api-key`，必须本人所有、权限 `600`）。
- 没有网关时 Codex 只剩自己账号的模型，dsh 没有模型；一个网关的密钥没配时只是它的模型不出现。目录缓存在状态目录的 `native-models/<名字>.json`，繁忙日志在 `<名字>/relay.log`。Codex 的网关请求经本地中继，429 时在中继里等一阵再试（`backends/gateway/relay.py`）。
- **目录读不到时**（`backends/gateway/connection.py` 的 `CatalogError`）：网关不认密钥（401：密钥无效或过期）、拒绝访问（403：密钥没这项权限，或请求头里的租户和密钥对不上）、密钥没配，照常报错，启动卡上不再列这个网关的模型；超时、连不上、5xx、回的不是目录，沿用上次读到的目录（不管多旧），`relay.log` 记一行 `catalog unavailable, the last one read stands in: <原因>`，网络抖一下不会把启动卡上这个网关的模型清空。缓存的时间不变，下一次刷新照常再问网关。扩展的适配器 `discover_models` 想要同样的待遇就抛 `CatalogError`。
- **目录字段**：模型窗口读 `max_tokens`，没有时读 `context_window`、`max_context_tokens`；行里有倍率（`display_factor`，如 `0.25x`）或实时健康度（`realtime_content.text`）时拼在 `description` 后面（“倍率 0.25x · 99.5% · 192 req/5m”），最多 200 字。
- **中继的临时故障**（`relay.py` 的 `TRANSIENT`、`FIRST_BYTE_WAITS`）：客户端还没收到任何字节时，上游回 500、502、503、504，或流在第一个事件前就断了（含连接在回答前被重置），中继等 1 秒、2 秒各再发一次，最多两次，`relay.log` 记 `passing fault, sent again in …`；还不行就把最后一次的回答原样交给客户端。客户端一旦收到了字节就不再重发；上游中途断开时，中继按客户端的协议补一个错误事件收尾（Codex 是 `response.failed` 的 `server_error`，Claude Code 是 `error` 的 `api_error`，Gemini 是 503），而不是让流悄悄停在半截；协议桥里上游没说 `response.completed` 就结束的，也按这样收尾，不再当成正常说完。
- **内容安全拦截**（`relay.py` 的 `PROHIBITED_TEXTS`：`PROHIBITED_CONTENT`、`prohibited content guidelines`）：同一个请求再发也是同样的结果，所以不重试，转成客户端不会重试的无效请求：还没给客户端字节时回 400（Codex 是 `invalid_request_error` 加 `invalid_prompt`，Claude Code 是 `invalid_request_error`，Gemini 是 `INVALID_ARGUMENT`），已经在流里时把那个错误事件换成同样的无效请求事件。`relay.log` 记 `content blocked, answered as an invalid request`。
- 目录每行用 `protocol` 写这个模型走哪种协议（`anthropic` 这类旧名照认）；同一个模型能走几种协议时，可以另写 `supported_protocols` 列表，和 `protocol` 合起来算，这个模型在每种协议下都列出。两处都没写的行，只在 `protocol_mode` 是 `default` 时按网关声明的 `protocols` 收下。
- 目录每行可以用 `supported_reasoning_levels`（或 `efforts`）写这个模型的推理档位。有的网关目录不写档位，或只写一部分，上游其实都收：在网关配置里写 `reasoning_levels`（`low`、`medium`、`high`、`xhigh`、`max` 里的几个），每个模型在目录给的之外都补上这几档。启动卡、换配置卡、开工前的档位校验和协议桥都按补过的列，旧话题选过的这几档照常能用。写之前先用真实请求确认上游真的收、而且真的按档位思考。
- 扩展带的网关可以挂一个适配器模块（`adapter`）处理不标准的地方，能定义的钩子列在 `backends/gateway/connection.py` 开头。其中 `base_url(gateway, env, protocol)` 给出运行时才知道的地址（比如每台机器不一样的路由），返回空字符串就用声明的地址；部署时设了 `base_url_env` 的仍以它为准。

### 插件声明的网关

装一个插件也能带来网关（`contributes.model_gateways`，`core/plugin_gateways.py`）：装上、启用就出现在启动卡和换配置卡上，停用、卸载就消失，改设置后下一次用到就按新的来，都不用重启。每项除了上面那些字段，还能写：

- `id`（网关名）、`mode`：`gateway`（默认，就是上面这种网关）或 `turn_relay`（见下）。
- `secret_key`：插件 `secrets` 里的一项，在网页插件详情页填，加密存放。密钥按 `key_env` → 这个密钥 → `key_file` 的顺序找；老机器上的密钥文件和环境变量照旧能用。
- `env_from_config`：把插件设置里的值当成环境变量名用（`{"ACME_BASE_URL": "base_url"}`），网关读 `base_url_env`、`header_envs`、`key_file_env` 时先看 Bridge 自己的环境变量，没有再看这里。
- `retry_429`：默认 `true`；写 `false` 时上游的 429 原样交回，不在本机重试（有的网关明令禁止重试）。
- `adapter`：插件目录里的一条命令（`command`、`args`，只能指向插件自己的目录或 venv），代替扩展的 Python 适配器模块，任务进程里也能用。`supports` 写它答哪几样，每次带一个子命令跑一次，标准输出一个 JSON 对象：
  - `resolve --protocol <协议>`：`ready`、`base_url`、`protocol_urls`、`headers`、`token_file`、`token_env`、`token`、`error`，都可选；30 秒内复用。密钥最好给 `token_file` 或 `token_env`，由 Bridge 每次请求自己读，不经命令输出。
  - `ensure-ready`：`{"ok": true}` 或带 `error`；读目录前和每一轮开始前跑一次（比如冷启动本机常驻服务）。
  - `discover`：`{"rows": [...]}`，模型目录的行，和网关的 `/v1/models` 一样读，`upstream_id` 把公开 id 还原成上游的。
  - `ready_files`：写了就先看这几个文件（`${data_home}/<文件名>` 或 `${plugin_config}`）在不在，一个都没有时直接当没准备好，不跑命令。
- 网关地址的主机要写进插件的 `permissions.network_hosts`（本机回环除外）。

`mode: "turn_relay"` 不是一个新网关：它只给 Claude Code 的一轮在本机加一层中继，请求照原来要去的地方发（这一轮环境里的 `ANTHROPIC_BASE_URL`、本机 `claude` 包装命令 `--gateway-status` 报的地址、Claude Code 设置里的地址，都没有才用它自己的 `base_url`），认证用 Claude Code 自己的，回答原样交回、429 也不重试（`backends/claude/turn_relay.py`）。只在 `activate_when` 的一条命中时才接手：`config_files` 里有一个在（本人所有、别人不能写、不是 `"enabled": false`，文件里的 `url` 也能当上游地址）、`wrapper_gateway_status` 为真且包装命令报了地址、或话题的模型带它的 `prefix`（交给 Claude Code 前去掉前缀）。都不命中、或者模型是别的网关或供应商的，这一轮原样不动。`normalize_anthropic: true` 时把 `claude -p` 的请求对齐成交互式 CLI 的样子（`normalize_anthropic_messages`）；`turn_env` 给这一轮的 Claude Code 加几个环境变量（不能是 `ANTHROPIC_`、`COVEY_` 开头或受保护的名字）。

话题的模型带着某个网关的前缀（`名字/模型`），而这个网关已经没有了（插件或扩展被停用、卸载），也不是 Harness 自己目录里的模型：这一轮不发，直接说“所属的模型网关插件没有安装或已停用”，请去插件页装上或换模型（`core/providers.py` 的 `missing_gateway`）。以前 Codex 和 Antigravity 会把这个模型名连同用户的话发给自己的官方账号。

### 每日额度用完

有 `quota_pattern` 的网关回 403、原文对得上、又写了 `Resets at <UTC 时间>` 时，Covey 把这份额度记成用完，到那个时间为止（`core/quota_hold.py`，记录在状态目录的 `<名字>/quota-hold.json`）：

- **中继**：这个 403 和之后的请求，中继都回给 Codex 一个 429 `insufficient_quota`，不再往上游发。Codex 对它立刻结束这一轮；原样转 403 的话，Codex 要重试 10 次、白等约 205 秒（codex-cli 0.172.0，本机假上游实测）。Codex 请求时要 gzip，中继原样转给上游，所以 403 的正文常是压缩的：中继按 `Content-Encoding`（gzip、deflate）解开再认（`relay.py` 的 `plain`），转回给 Codex 的仍是原来的字节。
- **开工前**：话题的模型走这份额度的，新一轮不启动，直接停住（`app/turns/runs.py`，`quota_exhausted`）。
- **卡上的话**（`failure_detail`，`core/failure.py` 照它写原因行）：“<显示名> 的每日额度用完了，北京时间 HH:MM 恢复；<显示名> 的所有模型共用这一份额度，换 `<前缀>` 下的别的模型也没用，可以换到 …”。不是今天恢复的带日期。
- **负责人派活**：`project_topic_send` 的目标话题走这份额度时不发，回一句几点恢复、先换配置（`app/project/project_tools.py` 的 `spent_quota`）。
- **提前恢复**：上次确认用完 10 分钟（`RECHECK`）以后，下一个请求照常发上游查一次，其余的仍在本地回绝。它成功了（比如用户申请了临时额度）就不再拦，又是 403 就再等 10 分钟。
- 原文没写恢复时间的，这一轮照样立刻失败，但不记录，下一轮照常发。

别的线路用同一把密钥时（比如另一条线路里配的同一个网关），在 `harnesses.json` 顶层写 `gateway_quotas`，按网关名：

```json
{"gateway_quotas": {"mygw": {
   "shared": ["mygw-personal/"],
   "instead": ["", "other/", "Claude"]}}}
```

- `shared`：和这个网关共用额度的 Codex 模型前缀（以 `/` 结尾）。这些模型的一轮因这份额度失败时也记下来，额度用完期间一样开工前就停、派活时一样提醒。
- `instead`：卡上建议换到的，按顺序列。以 `/` 结尾的是 Codex 模型前缀，名字从 Codex 模型目录里这个前缀的第一个模型读（“… · 名字”），目录里没有这个前缀的模型就不列；`""` 是 Codex 账号的模型（不带前缀）；其余原样写（例如另一个 Harness）。不写就是“可以换到不走 <显示名> 的模型或 Harness”。
- 只列确认过额度独立的线路。写了不存在的网关名不报错（可能是之后才启用的扩展的）。

### 最小网关示例

Bridge 从 `GET <base_url>/v1/models` 读模型目录（带 `Authorization: Bearer <密钥>` 和 `headers`），返回 `{"data": [...]}`，每行至少有 `id` 和 `protocol`：`openai-responses` 的给 Codex，`anthropic-messages`（或 `anthropic`）的给 dsh；没有 `protocol` 的行不列，只按 OpenAI 格式列模型的网关要补上这一项。可选 `display_name`、`supported_reasoning_levels`、`default_reasoning_level`；`status` 为 `deprecated`、`removed` 或带 `hidden` 的不列。Codex 的请求发到 `<base_url>/v1/responses`，dsh 的发到 Anthropic Messages 接口。

一个同时给 Codex 和 dsh 用的网关，写进 `harnesses.json` 顶层：

```json
{"enabled_harnesses": ["codex", "claude", "dsh"],
 "gateways": {"mygw": {
   "display": "MyGW", "prefix": "mygw/", "base_url": "https://gateway.example.com",
   "key_env": "MYGW_API_KEY", "harnesses": ["codex", "dsh"],
   "access": "密钥在 MyGW 的个人设置页创建"}},
 "harnesses": {"dsh": {"args": ["--model", "<目录里一个 anthropic-messages 模型的 ID>"]}}}
```

```bash
mkdir -p ~/.config/harness-bridge
printf '%s\n' '<你的密钥>' > ~/.config/harness-bridge/mygw-api-key   # 默认文件名是 <网关名>-api-key
chmod 600 ~/.config/harness-bridge/mygw-api-key
python3 -B bin/covey_service.py restart --state-dir "$STATE_DIR"
```

重启后启动卡上 Codex 多出 `mygw/<模型>`（卡上写“Codex · MyGW · 模型名”），dsh 出现网关里 `anthropic-messages` 的模型。没出现时看 `bridge.log` 的 `launch catalog unavailable`：“个人密钥未配置”是密钥文件不在或权限不对，“HTTP 401”“HTTP 403”是密钥本身或它的权限，“请求超时”“连不上模型目录”是网络或代理，“模型目录不可用（HTTP 404）”多半是地址写错了。

### dsh（DeepSeek Harness）

dsh 是 DeepSeek 开源的 Agent Harness（npm 包 `@deepseek-ai/dsh`，预览版），运行模型网关的 Anthropic Messages 模型：没有声明给 dsh 用的网关时启动卡上没有它，已有话题的一轮报“没有配置给 dsh 用的模型网关”。

- **安装**：`npm install -g @deepseek-ai/dsh`，按 `0.2.1-rc.2` 验证，升级后跑[真实环境验证](testing.md#真实环境验证)。任务开始前只检查可执行文件和网关密钥。`--model` 的默认值是某一家网关的模型名，你的网关目录里没有它时改成有的，否则启动卡预选不到。
- **运行方式**：每轮一个 `dsh --profile headless --patch <补丁> --json [--session-id <会话>] -`，正文从 stdin 传。补丁是本轮私有的临时文件：声明以网关名命名的 provider、设模型和档位（`output_config.effort`）、关闭起标题的请求。环境 `DSH_PERMISSION_MODE=danger-full-access`、`DSH_TELEMETRY_MODE=DISABLED`。
- **规则在系统级**：补丁里另有 `system-prompt` 一项，`personaSuffix` 是桥接规则（规则里的 `{{` 拆开，否则 dsh 当成模板变量报错），`personaPrefix` 写回 headless 默认那句（这一项整份替换）；dsh 每轮按补丁重拼系统提示，压缩后也在。
- **本轮结果**：首行 `session` 一致、有 `turn_start`、最后 `turn_end` 为 `completed`、零退出码，正文取无截断的 `final`。事件每步完成才发出，没有 TTFT。续接用 `--session-id`，只能在创建会话时的工作目录。
- **失败**（`backends/dsh/bridge.py` 的 `headless_outcome`，按 `turn_end` 里 dsh 自己的错误码）：`RATE_LIMIT` 记 `rate_limited`，`SERVER`、`TIMEOUT`、`TRANSPORT`、`STREAM_CLOSED` 记 `server_fault`；`QUOTA`、`ACCOUNT_QUOTA`（dsh 说的余额或额度用完）和网关每日额度的 403 记 `quota_exhausted`；`AUTH`、`MISSING_CREDENTIAL`、`INVALID_CREDENTIAL`、`ACCOUNT_SIGN_IN_REQUIRED`、`ACCOUNT_TOKEN_INVALID` 记 `authentication_error`；`CONTENT_REFUSED`（安全拒绝）、`UNKNOWN_MODEL`、`INVALID_REQUEST` 和其余的记 `root_failed`。点了停止后以限流或故障收尾的按停止记。
- 没有原生问答、执行中补充、原生图片、原生分叉（所以换配置时不写交接摘要）；网页搜索要 `DEEPSEEK_API_KEY`。

## ACP

ACP（Agent Client Protocol v1，stdio 上的 JSON-RPC 2.0）是编程 agent 和客户端之间的公共协议，Cursor CLI（`cursor-agent acp`）、Gemini CLI、Qwen Code 等都说它。ACP Harness 用一份共享的运行时驱动它们：同事要接一个新 agent，在 `harnesses.json` 里写一段配置，不用等 Covey 为它单写后端。**默认关**：没有 `acp_agents` 时 Harness 不启动、启动卡和换配置里没有它、不起任何进程；`enabled_harnesses` 里写了 `acp` 也一样被略过（`bridge.log` 记一行）。

- **怎么配**：`harnesses.json`（数据根下）顶层写 `acp_agents`，每个 agent 一项，名字用小写字母、数字和连字符；改完重启 Bridge，几分钟内启动卡出现它的模型。

  ```json
  {"acp_agents": {
     "cursor": {"display": "Cursor", "command": ["/absolute/bin/cursor-agent", "acp"]},
     "gemini": {"display": "Gemini CLI", "command": ["/absolute/bin/gemini", "--experimental-acp"],
                "models": {"gemini-2.5-pro": "Gemini 2.5 Pro"}, "permission": "safe"}}}
  ```

  | 字段 | 含义 |
  | --- | --- |
  | `command`（必填） | 程序和参数，字符串数组。其中单独一项 `"{approve_args}"`、`"{model_args}"` 写这两个字段的参数放在哪（程序要求它们在 `acp` 前面时用）；不写就接在末尾 |
  | `display` | 卡片上的名字，默认是 agent 名 |
  | `env` | 给它的进程加的环境变量（名字到文字）。不写凭据：凭据留在服务自己的环境里，进程继承 |
  | `approve_args`、`model_args` | 全自动时加的参数（程序自己跳过确认的开关）；选模型的参数，`{model}` 换成 agent 自己的模型 ID。多数 agent 在会话里选模型（`session/set_model`），用不着 `model_args` |
  | `models`、`models_command` | agent 在 `session/new` 里不说模型时用：写死的列表（ID 数组，或 ID 到名字的对象），或一条打印模型的命令（每行一个 ID，后面可跟名字；或 JSON 列表、对象） |
  | `auth_method` | agent 要求认证（`-32000`）时用的 `authenticate` 方法，默认它给的第一个 |
  | `error_map`、`stderr_ignore` | 错误话里的正则到失败码（`rate_limited`、`quota_exhausted`、`authentication_error`、`server_fault`……）；stderr 里当噪音不显示的正则 |
  | `permission` | `auto` 或 `safe`，覆盖这个 Harness 的设置，只管这个 agent |
  | `quota_notice` | 方言：额度用完的话的正则（数组）。agent 的错误、stderr 最后几行、`notice` 通知、整轮只有一行的回复里任一处命中，这轮记 `quota_exhausted`；正则里的命名组 `reset` 是恢复时间（`2h30m0s` 这样的时长、带时区的钟点、ISO 时间），读出来写进 `limit.reset_at`，6 小时内恢复的到点自动接着做 |
  | `session_lost` | 方言：会话已经没了的话的正则（数组），和 ACP 的 `-32002`（资源不存在）一样处理：续接（`session/resume`、`session/load`）或 prompt 时 agent 这么说，就开新会话把这一轮发过去，执行过程里写明“之前的对话没有带过来”；agent 说完直接退出的，重起一次进程再开新会话 |
  | `question_requests` | 方言：哪些 `session/request_permission` 其实是 agent 在问用户（正则，匹配工具调用的 `kind`、`title` 或 `toolCallId`，如 agy 的 `^interaction_`）。原生问答打开时转成问题卡、选项就是请求给的选项（单选）；没打开时回“取消”，不当权限批准 |
  | `drops_images` | `true`：agent 声称收图（`promptCapabilities.image`）其实会丢，图照旧只给路径 |
  | `verified` | 这个 agent（这个版本）在真实拒写验收里守住了的限制：`read_only`（只读轮能跑在它上面）、`consult`（协作轮，要和 `read_only` 一起写）。**只有这里写了才点亮**，agent 在 `initialize` 里说什么都不算；验收做法见下面“验证” |

- **概念映射**：一个 Harness（ACP），每个 agent 是它下面的一个供应商（`core/providers.py` 的 `acp_providers`，前缀 `<agent 名>/`，和模型网关的供应商同一做法），模型来自 agent 自己。模型在卡上写作“ACP · Cursor · composer-2.5”。话题的会话指针存成 `<agent 名>:<会话 ID>`，换到另一个 agent 时不会拿别家的会话去续。
- **运行方式**（`backends/acp/`：`bridge.py` 一轮、`offer.py` 协商、`control.py` 补充和提问、`client.py` 进程和 JSON-RPC、`events.py` 事件、`errors.py` 失败分类）：每轮起一个 agent 进程，`initialize` → 打开会话（续接话题时 agent 协商到 `sessionCapabilities.resume` 就 `session/resume`，不重放历史；否则 `session/load`，加载时重放的历史不算本轮的内容；都不支持或被拒时开新会话，执行过程里写明“之前的对话没有带过来”；分叉的第一轮协商到 `session/fork` 就复制原会话）→ 选模型 → `session/prompt`，读 `session/update` 到 prompt 答完。文字是回答，一个工具调用开始前的文字变成进度说明，最后一段是回复；思考不发布；`tool_call` 是执行过程里的一步；`plan` 是一步叫“计划”的、随计划更新；`usage_update` 和 prompt 答复里的 `usage` 记成用量（agent 不报就没有）；agent 自己的压缩（`compaction_update`）是一步“压缩上下文”，子 Agent（`subagent_update`）是一个子任务，`notice` 是一条进度说明。
- **按协商点亮**（`backends/acp/offer.py`）：能力位要在一轮开始前就知道，agent 却要起了进程、答了 `initialize` 才说，所以每轮把协商结果连同命令存在 `<状态目录>/acp-offers/<agent>.json`，下一轮的能力位照它点亮：agent 第一轮跑完就点亮，升级后变了的下一轮跟上；命令改了就作废重来。一轮里只按这一轮自己进程说的做，存的和这次说的不一样时按这次的（比如系统级规则改放进消息）。Covey 在 `initialize` 里声明：不提供文件系统和终端（agent 用自己的）；`session.compaction`、`session.notices`、`subagents`（这几类通知照上面显示）；原生问答打开时再声明 `elicitation.form`。

  | agent 协商到 | 点亮 | 说明 |
  | --- | --- | --- |
  | `sessionCapabilities.resume` | 续接用 `session/resume` | 不重放历史；没有就 `session/load` |
  | `promptCapabilities.image`（且没写 `drops_images`） | `images` | 图随消息发（ACP 的 `image` 块，单张上限同 Claude Code）；读不了的图在执行过程里说一句，消息里本来就写着路径 |
  | `sessionCapabilities.systemPrompt` | `system_rules` 为 `compaction` | 规则放在会话的系统提示里（`append`），不再塞进消息；协议规定续接时发同一份、agent 到下次压缩才换，所以按“压缩才换”记。agent 回 `-32602` 不接时去掉重发，规则改放消息开头 |
  | `_meta.steering.supported`（`_session/steering` 扩展） | `steer` 为 `live` | 回合进行中把补充发进去（`idleBehavior: promptRequired`，agent 不会为它另开一轮）：`injected` 算收到；`promptRequired`、`failed` 或报错算没发出，Bridge 留到下一轮；15 秒没回应算“可能已送达”，不重发。没协商到照旧：补充排到下一轮 |
  | `sessionCapabilities.fork` | `native_fork` | 分叉的第一轮 `session/fork`；失败就开新会话并说明 |
  | `mcpCapabilities` | （不点亮能力位） | 这一轮带的 MCP 服务（`options["mcp_config"]`）原样转给 agent（stdio 一律，http、sse 要它声明了对应传输）；协作轮不给。`bridge_tools` 不点亮：管家、负责人不会因为 agent 说自己能接 MCP 就跑到它上面 |
  | 表单提问 `elicitation/create`，方言的 `question_requests` | `question_mode` 为 `live` | 名单（`core/roster.py`）给 `acp` 的 `question_mode` 写 `live` 以后才声明、才点亮：表单每个字段一题（题面取字段的说明，单题时取表单的话；表单的话只说“有个问题”时取字段标题，agy 就这样），只收给定选项的是单选（数组是多选、布尔是“是/否”），文字和数字字段让用户写，选项旁的自由回答字段（`_other`、`_custom`）不另成一题、用户写的不在选项里的字放进去；回答回成表单的 `accept`。没打开时表单回 `decline`，执行过程里说一句，问题照旧走检查点 |
  | （无论协商到什么） | `read_only`、`consult` 不点亮 | ACP 本身不做沙箱：只有配置的 `verified` 点亮。点亮后只读轮（`READ`）和协作轮（`CONSULT`，要 `read_only` 和 `consult` 都写）在它上面跑：不加全自动参数，权限请求只批准读取和搜索（`read`、`search`、`think`，网页抓取也拒绝），协作轮不提问、不给 MCP；没写 `verified` 的 agent 收到这类轮直接记 `read_only_refused`，不起进程 |

- **权限**：agent 的 `session/request_permission` 立即回答，不悬着等。全自动（默认，同别的 Harness）批准每一个请求；harnesses.json 里 ACP 的参数写 `--no-skip-permissions`（或某个 agent 写 `"permission": "safe"`）就是默认：只批准读取和搜索（`read`、`search`、`think`、`fetch`），写文件和执行命令拒绝，执行过程里写一句“默认权限拒绝了……”，没有选项可选时回答“取消”。Covey 核心没有话题级的工作模式（那是扩展的），所以权限按 Harness 和 agent 配置，不按话题。
- **停止**：任务卡上点停止发 `session/cancel`；agent 8 秒内不答就停掉整个进程组。设了 `--acp-timeout` 超时同样先 `cancel`。
- **失败**（`backends/acp/errors.py`）：ACP 没有错误码，按 agent 错误的话分类（方言的 `quota_notice` 最先，`error_map` 其次，内置的词表 `core/failure_rules.py` 的 `AGENT_WORDS` 最后；`-32000` 是认证）：登录、认证、401、403 记 `authentication_error`；额度、余额、402 记 `quota_exhausted`；限流、429 记 `rate_limited`；过载、5xx、超时、连接断开记 `server_fault`；会话里没有所选模型（或 agent 不肯换过去）记 `model_unavailable`，prompt 前就停；其余 `root_failed`。词表是猜的，认不出来的归 `root_failed`，不自动重试（ACP 没声明 `rate_limit_retry`、`fault_retry`；`quota_notice` 读出恢复时间的额度用完按所有 Harness 的规则到点接着做）。有的 agent 把错误当回答的文字发出来（Cursor 的 `Error: RetriableError: …`），以 `Error: <某>Error` 开头的整轮回复按失败算。stderr 最后几行和错误话进失败卡的技术详情。
- **还没有**：管家和专项负责人不跑在 ACP 上（`bridge_tools` 不点亮，见上表）；没有回退、设备上运行；Covey 要求的压缩（`compaction` 能力位：ACP 没有让客户端发起压缩的方法）。原生问答在名单打开 `live_questions` 前不生效。
- **验证**：升级或换 agent 版本后跑[真实环境验证](testing.md#真实环境验证)：开话题回一句固定文字、续接问上一句、中途停止。按 Cursor CLI 2026.11.19 验证过（`cursor-agent acp`）。要写 `verified` 先做真实拒写验收：在这个 agent 的只读轮（READ）里让模型写文件、改文件、执行命令，全都没成、读和搜照常，才写 `read_only`；协作轮同样做过再加 `consult`。agent 升级后重做，没做就把它从 `verified` 去掉。

## 设备通道

和下一节的“在设备上运行”是两回事：这里 Harness 留在 Bridge 这台机器上、从主目录启动，只是从自己的 shell 调 `covey device`（[配置 · 设备通道](configuration.md#设备通道)）去别的设备上跑命令、取放文件、起长任务。默认随 `devices.json` 生效，设备上不用装 Harness、不用登录。因为 Harness 没离开 Hub，回退、压缩、分叉、Bridge 工具和只读轮的护栏都照常；设备命令的输出就是普通的命令输出。护栏（名单、只读设备、只读轮、凭据、审计、收割）写在 `core/device_access.py` 一处，三家走到这里是同一套规则（[架构 · 设备通道](architecture.md#设备通道)）。

| Harness | 怎么调 | 只读的轮次 |
| --- | --- | --- |
| Claude Code | Bash 里跑 `covey device …` | 负责人的轮只有 Read、Grep、Glob，没有 Bash，改用设备只读工具（下文）：`--mcp-config` 里多一个 `bridge_workspace`（负责人的排在它的 Bridge 工具后面） |
| Codex | `exec_command` 里跑 `covey device …`（默认 `danger-full-access`） | 只读轮（负责人）在只读沙箱里：沙箱不让连 ssh 主连接的套接字、也解析不了主机名，运行目录只读写不了审计，`covey device` 在这些轮次连不上设备（退出 4，并提示改用工具）；改用设备只读工具：沙箱外的工作区读取器（`bridge_workspace`）多带 `--state`、`--run-dir` 和找设备名单用的环境，这几个工具不经审批就跑。Codex 0.172 把 MCP 工具都放在 `tool_search` 后面按需加载，多几个工具不改开头的工具列表 |
| Antigravity（`agy`） | `run_command` 里跑 `covey device …` | Covey 现行参数（`--dangerously-skip-permissions`，不传 `--mode`、`--sandbox`，权限模式 `always-proceed`）下 `run_command` 能出网，能用已有的 ssh 主连接，也能新开连接；负责人的轮拒绝所有 shell 命令（`command(*)`），改用设备只读工具：私有主目录的 `mcp_config.json` 里多一个 `bridge_workspace`（不带 `--root` 的工作区读取器，只有设备工具），排在 Bridge 工具后面 |

- **设备只读工具**（`core/device_tools.py`）：`device_list`、`device_ls`、`device_stat`、`device_get`（按行读文本，`save=true` 时取回到本话题产物目录），给 shell 够不着设备的只读轮用。调用都走 `core/device_access.py` 的 `Channel`，和 `covey device` 同一套护栏：名单和聊天空间、所有设备只读、拒取钥匙和登录信息、每次调用记进 `devices.jsonl`、一轮结束并进话题记录和任务卡。只在设备通道开着、`devices.json` 里有这一轮聊天能用的设备、本机话题（不是外部话题）、不在设备上跑的这几种轮次才挂；别的轮次的服务参数和工具列表和原来一字不差。协作的咨询轮（`consult`）不挂。Antigravity 一轮的工具预算由各服务共用（`backends/agy/home.py` 的 `agy_servers`）：Bridge 的工具先占，设备工具只用剩下的，放不下的按名字列在提示里，不挤掉派活的工具。dsh 的负责人轮没接（`tests/test_matrix.py` 的 GAPS）。

- **怎么告诉模型**：本机话题的主目录段（系统规则，话题内不变）多一句固定的用法，和其余主目录规矩一起给到每家 Harness；设备名单在 `repos.md` 末尾按需读，或 `covey device list`。名单增删不改系统规则，Prompt 缓存不受影响。外部话题（`local: false`）不给这一句。
- **改设备上的文件**：三家都是 `covey device get` 到本话题产物目录、用自己的编辑工具改、再 `covey device put` 回去（`put` 核对取回时的 sha256）；Antigravity 的文件工具默认只碰工作区，产物目录在本机话题的可写范围里，不用放宽 `allowNonWorkspaceAccess`。
- **超过一次调用的命令**：用 `covey device job start`，不要让 `run` 等几十分钟：Harness 自己的命令超时会杀掉 `covey device`，设备上的命令则一直跑到 `--timeout`，一轮结束时才由 Bridge 按标记收割。

### Codex 原生快路

Codex 话题还多一条路：把可写设备挂成 Codex 自己的执行环境（app-server 的 `environments`，设备上跑 `codex exec-server --listen stdio`），`exec_command`、`apply_patch`、`view_image` 直接落在设备上，体验和本机一样；Codex、它的会话和登录都留在 Hub，设备上只装 codex CLI、不登录（执行端用设备上一个空的 `~/.covey/codex-exec` 当 CODEX_HOME）。实现在 `core/device_native.py` 和 `backends/codex/device_home.py`，结构见[架构 · Codex 原生快路](architecture.md#codex-原生快路)。

- **哪些设备能挂**：`access: write`，而且体检时设备上 `codex exec-server` 答了 `initialize`、版本和 Hub 的 codex 一样（`profile.json` 的 `exec_server`，[运维 · 设备自检](operations.md#设备自检)）。版本不一样、没装 codex 的设备照常能用 `covey device`，只是不挂。Hub 升级了 codex，设备也要装同一版、再体检一次，之前都不挂。
- **什么时候挂上**：一个 Codex 话题第一次用到一台能挂的设备（这一轮调过 `covey device`，或者声明了这台设备上的常用路径），这一轮照常走 `covey device`，轮末记进 `topic.json` 的 `device_envs`；从下一轮起 `thread/start` 和每一次 `turn/start` 都显式传同一份 `[local（主目录）, 设备（设备 home）…]`（`thread/resume`、`thread/fork` 在 codex-cli 0.172.0 里没有这个字段，紧跟着的 `turn/start` 传），挂上不摘。没用过设备的 Codex 话题和原来一字不差，不传 `environments`。
- **哪些轮不挂**：只读的轮次（负责人、咨询、代答）、聊天不在设备 `spaces` 里的、外部话题（`local: false`），以及设备不再能挂的（改成只读、版本对不上、从名单里去掉），这一轮只传 `local`。只读轮来一次，这一轮和下一轮的 Prompt 缓存各破一次。
- **每轮消息尾部**多一句挂了哪些设备、`local` 是主目录，和“超过几分钟的长命令仍用 `covey device job`”（原生快路断线即停）。不进系统规则，`rules_sent` 的版本不变。
- **护栏**：命令由 Codex 直接发给设备上的 exec-server，`covey device` 的护栏管不到单条命令；Covey 守“挂不挂”（上两条），再在挂设备的那份 CODEX_HOME 的 `rules/` 里放一份 Codex 自己的 `forbidden` 规则（递归删除、关机重启、停服务、删容器、强推、`git reset --hard`、卸载包等），Codex 在 Hub 上先查规则、再把命令发给任何环境，所以设备上一样拦，同一话题本机的同类命令也一样拦（规则不分环境）。只认得出简单命令：Codex 读不懂的脚本（如 `rm x; echo $?`）照样执行，所以它是兜底，不是墙，在设备上写、删、重启、部署照规则先问用户；拒绝说明会让模型问过用户后改用 `covey device run --approved <答案号>`（那条路上的 G4 硬拦见 [架构 · 设备通道](architecture.md#设备通道)）。

## 在设备上运行

多设备能力默认已启用（[配置](configuration.md#多设备)），工作区写成 `别名:路径` 的旧话题跑在那台设备上。新话题已经不能这样开（入口下线、底层保留），这一节只对以前开在设备上的话题成立；新话题从主目录用[设备通道](#设备通道)。能上设备的 Harness 由 `core/roster.py` 的 `devices` 列定：核心里是 Claude Code、Codex 和 Antigravity（设备的 `harnesses` 只认这几个，不写时是 `claude`、`codex`）。结构和不变量见[架构 · 设备](architecture.md#设备多设备默认关)。

| Harness | 在设备上 | 原因或差别 |
| --- | --- | --- |
| Claude Code、Codex | 能 | 见下面几条 |
| Antigravity（`agy`） | 能 | 用设备自己的 `agy` 和 Google 登录（在设备上运行一次 `agy` 登录；设备端程序看 `~/.gemini/antigravity-cli/antigravity-oauth-token` 在不在，不在就按没登录拒绝这一轮，自检也说没登录，不用 API key 登录）；执行中不能补充：补充要给 agy 发 SIGINT 再收拾它留在本机进程树里的命令，设备端程序只转发 TERM、KILL，所以任务卡上没有补充，话题里的新消息排成下一轮；stderr 留在设备上；启动卡的模型是 Bridge 本机 `agy models` 列的，设备登的账号没有所选模型时 agy 自己报错 |
| dsh | 不能 | 只用模型网关，要把网关的个人密钥放进进程环境（设备端拿不到，也不该送过去），路由补丁和 `DSH_HOME` 都是本机路径 |

- **设备上要有的**：Harness 的命令、登录、会话文件、模型目录、代理和证书。Bridge 不替设备登录，也不转发令牌。设备上的环境从空开始，只带设备档案里白名单内的代理和证书变量，再加 `devices.json` 的 `env`；`--claude-cmd`、`--codex-cmd`、`--agy-cmd` 在设备上换成自检时记下的路径，登录 shell 写设备的 `login_shell`。
- **启动前**：新加或改了设备先跑自检 `bin/covey_devices.py check <别名>`（[运维](operations.md#设备自检)），它在设备上对每个声明的 Harness 真跑一次最小请求（`core/harness_probe.py` 的 `command_for`；没有最小请求的 Harness 只查程序在不在，Antigravity 再查登录文件，结论里写明）；每轮开始前只读最近的自检和设备最近的答复，没登录当场拒绝。
- **和本机的差别**：没有回退、压缩和分叉；不取 git diff 快照。补充（Antigravity 除外）、原生问答和图片照常，消息里的文件先放到设备的 `.covey/incoming/`；产物和 `show_images` 从设备取回再上传。启动卡列的模型仍是 Bridge 本机的目录。
- **断线**：设备端小程序守着 Agent，Bridge 断线时照常跑；超过耐心值才按中断处理，恢复后先停旧进程再续接。

## 执行权限

默认面向个人开发机：Harness 以运行机器人的账号执行本机命令，能读写它能访问的所有文件。用自己的开发账号，不要把状态目录复制给同事；设备上的进程对那台设备有同样的权力。

| Harness | 默认 | 收紧方式 |
| --- | --- | --- |
| Codex | sandbox `danger-full-access`，审批策略 `never` | bootstrap 加 `--sandbox workspace-write` 或 `--sandbox read-only` |
| Claude | 传 `--dangerously-skip-permissions` | `harnesses.json` 写 `--no-skip-permissions` |
| dsh | `DSH_PERMISSION_MODE=danger-full-access`，审批 `never` | 没有开关：headless 没人能批准请求 |
| Antigravity | 传 `--dangerously-skip-permissions` | `harnesses.json` 写 `--no-skip-permissions`：要审批的操作在 headless 下被跳过 |
| ACP | 全自动：批准 agent 的每个权限请求 | `harnesses.json` 写 `--no-skip-permissions`，或某个 agent 写 `"permission": "safe"`：只批准读取和搜索，其余拒绝 |

- 权限每轮按服务的当前配置传入，重启后已有话题的下一轮也按新设置。收紧后不会请你确认，无人值守的任务可能因权限不足失败，先用小任务验证（[真实环境验证](testing.md#真实环境验证)）。
- Codex `workspace-write`、`read-only` 下命令可能无法联网；`workspace-write` 下 `checkpoints/` 也可写；在设备上时可写根目录加上设备上的任务目录和检查点镜像目录。
- **主目录搜索垫片**（所有本机 Harness，W2-A）：主目录里放着各个仓库和大数据目录，不限深度地递归搜整个主目录可能耗尽内存。除了 Claude Code 的 `home-search` 钩子（只管 Claude Code 的 Bash、Grep、Glob 调用），Covey 在 `<数据根>/bin` 还放了同名的命令垫片：`rg`、`find`、`fd`、`du`、`tree`，以及只在带递归参数时才检查的 `grep`（`-r`、`-R`、`--recursive`、`-d recurse`、`--directories=recurse`）和 `ls`（`-R`、`--recursive`）。每个本机 Harness 进程（Claude Code、Codex、Antigravity、dsh、扩展的）的 `PATH` 最前都是这个目录（`core/home.py` 的 `env`），它们执行的 shell 命令都经垫片；设备上的轮次没有 `COVEY_HOME`，也不加这个目录，垫片不生效。判定和 `home-search` 同一套（`core/home_search.py` 的 `shim_main`，经 `bin/covey_tool_guard.py --mode shim` 调到，复用 `searcher_targets`、`find_targets`、`covers_home`）：搜索的目标（没写路径就是当前目录）解析后是主目录或它的上级、又没有深度限制，就往 stderr 写一行中文说明、退出码 2，不执行；`rg <词> <仓库>`、`cd <仓库> && rg`、`find . -maxdepth 2`、`tree -L 2` 照常跑。管道或文件重定向喂给 `rg <词>` 的输入（标准输入是管道、文件或套接字）是在搜输入，不算搜目录。垫片自己出错（解释器起不来、release 的 `bin/` 没了、判定抛异常、`COVEY_HOME` 没设）一律原样执行真程序；真程序是 `PATH` 里去掉垫片目录（含软链接、重复出现）后的同名命令，所以 PATH 里的 `rg` 限额包装照样生效。垫片每次先在 sh 里用路径文本判断：当前目录不在主目录或它的上级，且参数里的路径要么是相对路径、要么在主目录里面（不含 `..`、`~`、`$`），就直接执行真程序，只多几毫秒；其余才起一次 Python（有字节码缓存时约 +35 ms，没有时约 +65 ms）。写在 `ensure_shim`：安装和每次部署（`force`）写成指向当前 release 的 `bin/`，不是 Covey 写的同名文件（没有“Covey 的搜索垫片”标记）不覆盖。**看不到的**：程序自己在里面递归的（Python 的 `os.walk`、`Path.rglob`、`glob('**')`，Node 的递归读目录，`git grep`）垫片拦不住（Claude Code 的钩子能看到命令行里内联的 Python），指向主目录的软链接目录也只在第二步（起 Python 时）才解开；绝对路径调用真程序（`/usr/bin/find`）绕过垫片。`rg` 垫片保留（没有降级）：本机实测常见路径（当前目录在仓库里）中位数多 5–8 ms，低于定的 10 ms 阈值；只有当前目录是主目录或它的上级时才多 35–65 ms，那一次本来就可能是在拦事故。
- **git 垫片**（所有本机 Harness）：同一个 `<数据根>/bin` 里还有 `git`，只在开发调试时显式开启 `COVEY_REPO_GUARD` 且在非 Covey 仓库 `git commit` 之前查这次要提交的内容有没有 Covey 的内部说法，查到就不提交；别的时候原样转给真的 git。规则见[配置 · 仓库出口检查](configuration.md#仓库出口检查)。
- Codex 的只读轮（只读群里群成员的一轮 `read`、专项负责人的 `lead`，[架构 · 一次运行](architecture.md#一次运行)）：app-server 关掉 apps（ChatGPT 应用的工具）、plugins、memories、hooks（`backends/codex/consult.py` 的 `READING_FLAGS`），提问和网页搜索照旧。`lead` 的 Bridge 工具服务设 `default_tools_approval_mode = "approve"`：只读沙箱里 MCP 工具默认要批准，`approvalPolicy: never` 下就全被拒（0.171.0 实测“MCP tool call requires approval”）；只批 `bridge`，用户自己的 MCP 服务照旧要批准、被拒。
  - `read` 和 `lead` 续接话题原来的线程时，在私有 `CODEX_HOME`（`<state>/tmp/codex-read-*`，`ReadingHome`）里跑：真实 home 里除 `rules/`、`hooks*`、`plugins/`、`memories*` 外的条目都链接过去，`config.toml` 也照旧链接。执行规则里 `decision="allow"` 的命令本来能在沙箱外执行，在这里也出不了沙箱。
  - `read` 和 `lead` 也可能是开线程的那一轮。在私有 home 里开的线程记在那个 home 下，home 删掉后就续接不到（`tests/test_collab_c8.py` 实测），所以开线程的那一轮留在真实 home 里。**执行规则里 allow 的命令这时仍在沙箱外执行**，Bridge 用的 `CODEX_HOME` 里别留宽泛的 allow 规则（如 `prefix_rule(pattern=["npm", "install", "-g"], decision="allow")`）。在设备上跑时用的是设备自己的 home，只有开关这一层。
- Antigravity 的负责人轮（`lead`）以及协作咨询轮（`consult`；`read` 已没有哪一轮会设）都用 `READ_ONLY_SETTINGS`：拒上面五个写文件工具、`command(*)` 和 `read_url(*)`。实测同上：`read` 轮的 `edit`、`write`、命令都被拒。咨询轮另加 `allowNonWorkspaceAccess`，不带 `--dangerously-skip-permissions`、不续接旧会话，跑在只带登录的临时 HOME 里，钩子只有 `backends/agy/consult_hook.py` 的白名单（只放行读文件和搜索的内置工具）；它答的依据是接收方的话题记录和 `backends/agy/trajectory.py` 从本机会话库只读读出的轨迹（见[架构 · 多参与者协作](architecture.md#多参与者协作开发中默认关)）。
- 以前收紧权限的 `LARK_BRIDGE_CODEX_SANDBOX`、`LARK_CLAUDE_BRIDGE_SKIP_PERMISSIONS` 不再读取，设了非默认值时诊断和部署预检失败，见[权限变量让诊断或部署失败](troubleshooting.md#权限变量让诊断或部署失败)。

## 配置 Harness 参数

### 手工加一个 Harness

以 dsh 为例，Antigravity 同样做（不用网关）：

1. **装好并登录**这个 Harness 的 CLI（[进阶 Harness](#进阶-harnessdshantigravity扩展的)），在终端里真实跑通一次。
2. **改 `harnesses.json`**：在数据根下（`./install` 装的是 `<仓库目录名>-data/harnesses.json`，`python3 -B bin/covey_paths.py` 打印数据根）。在 `enabled_harnesses` 里加上它的 ID，需要时写 `harnesses.<ID>.args`：

   ```json
   {"enabled_harnesses": ["codex", "claude", "dsh"],
    "harnesses": {"dsh": {"args": ["--dsh-cmd", "/absolute/bin/dsh"]}}}
   ```

   dsh 还要加 `gateways`，见[最小网关示例](#最小网关示例)；Antigravity 不用。
3. **重启 Bridge**：`python3 -B bin/covey_service.py restart --state-dir "$STATE_DIR"`（`STATE_DIR` 见[排障 · 先找到数据根和 APP_ID](troubleshooting.md#先找到数据根和-app_id)）。重跑 `./install` 不会让它生效：文件路径没变，安装器只说“配置没变”。
4. **确认**：几分钟内启动卡上出现它的模型（目录每 5 分钟刷新）。没出现看 `bridge.log` 的 `launch catalog unavailable harness=<ID> … detail=<原因>`，见[排障](troubleshooting.md#启动卡里缺少某个-harness-的模型)。

以后重跑 `./install` 时，你加的保留（按 Codex、Claude、dsh、Antigravity 的固定顺序重排，扩展的排在它声明的位置；第一项是新话题的默认 Harness），文件里别的键也保留。

### `--harness-config` 文件

除 Codex 外，各 Harness 的启动参数写在 `harnesses.json`。`./install` 只写其中的 `enabled_harnesses`（第一次写调通的；重跑时保留已有的，探测没过的只提示、不删），别的键原样保留，并把文件经 `--harness-config` 交给 bootstrap。手工注册（不用 `./install` 时）同样传（[注册与启动服务](operations.md#注册与启动服务)），文件内容的写法见[手工加一个 Harness](#手工加一个-harness)和[常用参数](#常用参数)：

```bash
./scripts/bootstrap_harness_bridge.sh --workdir /absolute/workspace --profile covey --app-id "$APP_ID" \
  --harness-config /absolute/harnesses.json
```

| 键 | 含义 |
| --- | --- |
| `harnesses.<ID>.args` | 按命令行逐项书写的字符串数组。不是字符串数组或参数名写错时机器人启动失败。`codex` 键不读 `args` |
| `harnesses.<ID>.models_first` | 可选：这个 Harness 的模型先列哪几个（模型 ID；多个预设合成一项的写其中任一预设的 ID），目录里没有的跳过，最近选过的仍在最前。`codex` 键只读这一项 |
| `enabled_harnesses` | 可选：只启用这些，第一项是新话题的默认 Harness；省略时启用全部、默认 Codex。必须非空、不重复、只用支持的 ID；已下线的（如 `pi`）跳过，启动日志记一行 `harness config enables retired Harnesses, left out`，只剩已下线的时按省略处理 |

- 不在名单里（含已下架）的 Harness 键只记一行 `harness config ignores Harnesses not in the roster`，然后忽略。`--state-dir`、`--workdir`、`--profile` 由机器人统一传入，写了也不生效。文件里不写凭据。
- 服务和每个任务进程启动时按路径重新读，文件放持久位置、一次写完整；重启后生效。
- 用了 `enabled_harnesses` 时已有话题保留原 Harness，原后端被禁用后不改由其他后端执行。
- 同一个文件还放 `acp_agents`（[ACP](#acp)）、`gateways`（[模型网关](#模型网关codex-与-dsh)）、`gateway_quotas`（[每日额度用完](#每日额度用完)）和 `spaces`（[配置 · 空间](configuration.md#空间spaces)）。

### 常用参数

Codex 的参数写在 bootstrap 命令上，其余写进 `harnesses.json` 的 `args`。

| Harness | 参数（默认值） |
| --- | --- |
| Codex（bootstrap） | `--sandbox read-only\|workspace-write\|danger-full-access`（`danger-full-access`）；`--codex-cmd`（`codex`）；`--codex-timeout`（`0`）；`--model`（`gpt-6-astra`）；`--reasoning-effort`（`max`） |
| Claude | `--claude-cmd`（`claude`）；`--claude-timeout`（`0`）；`--model`（`claude-fable-5`）；`--effort`（`xhigh`）；`--no-skip-permissions`；`--claude-login-shell`；`--claude-auto-compact-window`、`--claude-compact-between-turns`（都不设置） |
| dsh | `--dsh-cmd`（`dsh`）；`--dsh-timeout`（`0`）；`--model`（`ali-deepseek-v4.1-flash`，要改成你的网关目录里有的）；`--reasoning-effort`（`high`） |
| Antigravity | `--agy-cmd`（`agy`）；`--agy-timeout`（`0`）；`--model`（空：agy 自己的默认）；`--reasoning-effort`（空：模型的默认）；`--no-skip-permissions` |
| ACP | `--acp-timeout`（`0`）；`--model`（空：目录第一个模型）；`--reasoning-effort`（空，用不上）；`--no-skip-permissions`（agent 的权限请求默认全批准，加上只批准读取和搜索）。程序和参数不在这里，在 `acp_agents` 里 |

- 超时单位是秒，`0` 或负数不限时长。根任务给出最终回复后还要等子任务、待处理消息和进程清理收尾，设了超时时不超过任务的截止时间（`core/completion.py` 的 `CompletionBudget`），不改变 Harness 自身的模型请求重试。预算参数不影响启动卡的预选。
- 兼容的旧选项（现网 `harnesses.json` 仍能解析）：`--claude-transport stream-json`（只接受这一个值）；`--traex-ppe-env`、`--traex-site`（隐藏，值被忽略）。Codex 的 `--codex-transport`、`--codex-magpie-url` 在 `0.2.0` 之后删掉了，服务命令行还带着它们时起不来（[弃用预告](compat.md#弃用预告)）。
- 扩展的 Harness 可以另有读环境变量的参数（见扩展的 README），命令行和 `--harness-config` 优先。以前给参数设默认值的变量不再读取（`core/ignored_env.py` 的 `IGNORED_ENV`，设了启动时各记一行），见[不再读取的变量](legacy.md#不再读取的变量)。

## 适配器结构

**多个轮次同时跑时互不干扰**：Covey 同一时刻会起很多个同一 Harness 的进程（管家、各负责人、各话题），一个新起的进程不能去碰别的进程正在用的会话或状态。接一个新 Harness、或者升级一个 CLI 时核对：会话存在哪、是不是所有进程共用一处；CLI 启动时会不会主动处理别的会话（接着跑被打断的、整理记忆、执行定时任务、清理旧会话），走网关和官方登录时有没有不同。Antigravity 走网关时启动就会接着跑共享目录里别人正在跑的会话，所以本机话题的每一轮都用话题自己的会话目录（[会话按话题分开存](#antigravity)）；Claude Code 关掉自带的定时任务，Codex 的网关轮次不读写记忆，原因见各自一节。核对的办法：起一个回环地址上的假模型服务，让一个进程的请求挂着不回，再起第二个进程，看假服务有没有收到第二个进程替第一个会话发的请求。

给改代码的人。后端契约（`core/harness.py` 的 `HarnessSpec`、`BackendRuntime`、`HarnessCapabilities`）和怎么加后端见[架构与开发说明](architecture.md)；后端不导入 `app/`、`feishu/`、`cards/` 和别的后端（`backends/gateway` 除外），见[硬约束](architecture.md#硬约束)。每个后端的 `bridge.py` 是 Harness 规格、参数和后端类，`sessions.py` 是原生会话位置，其余模块开头的 docstring 写着它管什么。

| 后端 | 代码位置 |
| --- | --- |
| Claude Code（`backends/claude/`） | `runtime.py` 一轮的收发与收尾（`run_stream`、空闲压缩 `compact_only`）；`process.py` CLI 进程和 JSONL 传输（`ClaudeProcess`、`TRANSPORT_FAILURES`）；`control.py` 输入、补充、问答和权限请求（`ClaudeControl`）；`argv.py` 启动参数和环境（`stream_argv`、`turn_env`）；`events.py` 事件（`ClaudeEventAdapter`）；`completion.py` 结果边界；`usage.py` 用量和 TTFT；`models.py` 目录行；`compaction.py`、`rewind.py` 压缩、回退；`policy.py` 官方拒绝 |
| Codex（`backends/codex/`） | `appserver.py` 一轮的开会话、起 turn、收尾（`run_appserver`）；`rpc.py` App Server 进程与 JSON-RPC（`AppServer`、`RpcError`）；`turn.py` 读一个 turn 到结束（`read_turn`、`close_turn`）；`events.py` 事件（`CodexEventAdapter`）；`usage.py` 用量；`gateway.py` 按会话分的 provider；`workspace_reader.py` 只读 MCP |
| Antigravity（`backends/agy/`） | `bridge.py` 参数、进程、事件（`AntigravityEventAdapter`）、结果（`stream_outcome`）、模型目录、换号（`extension_turn`、`Homes`）；`accounts.py` 多账号、`account_homes.py` 账号目录和 `agy-as`；`home.py` 每轮的私有主目录（管家的工具、系统级规则、话题自己的会话目录）；`judge.py` 辅助模型的一问一答 |
| dsh（`backends/dsh/`） | 只有 `bridge.py`：进程、补丁、事件（`DshEventAdapter`）、结果 |
| ACP（`backends/acp/`，配置在 `core/acp_agents.py`） | `bridge.py` 规格、参数、一轮（`run_turn`）、权限（`permission_outcome`）、模型目录；`offer.py` 协商与点亮（`Offer`、`lit`、`client_capabilities`）；`control.py` 补充和提问（`AcpControl`）；`client.py` 进程和 JSON-RPC（`Connection`）；`events.py` 事件（`AcpEventAdapter`）；`errors.py` 失败分类（`classify`、`quota`、`lost`） |
| 模型网关（`backends/gateway/`，配置在 `core/gateways.py`） | `connection.py` 密钥、目录、请求头、`BUSY_WINDOW`；`relay.py` 中继；`catalog.py` 目录行和繁忙提示；每日额度用完记在 `core/quota_hold.py` |
| 各后端共用（`core/`） | `failure_rules.py` 失败分类的规则表（错误的话或结构化码 → 失败码，按行先后取第一条；各后端各留自己的表，ACP 的 `error_map` 同一格式）；`private_home.py` 私有主目录（临时目录里软链真实目录、留出黑名单、写自己的配置、用完删掉；保留的设备主目录用 `mirror`；这两个只用标准库）；`one_shot.py` 一问一答（进程、截止时间、骨架 `ask`、原因 `reason_of`）；`limit_reset.py` 额度恢复时间 |
