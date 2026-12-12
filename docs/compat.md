# 改名与兼容

本文写给从老部署升级的人和写外部扩展的人：产品改名 Covey 后哪些旧名字还能用、新旧版本混跑时互相认得什么、老的安装形态怎么处理。新装的部署用不到这一篇。已经下线的功能和不再读取的变量见[已下线的功能与旧配置](legacy.md)。

## 改名 Covey 后的兼容

产品和包改名为 Covey。旧包名、旧入口名、旧单元名和旧安装脚本留了一个版本，`0.2.0` 之后删掉了，还在用的照[弃用预告](#弃用预告)换成新名；`LARK_BRIDGE_<X>` 旧变量名一直读，不在其中。

| 旧 | 新 | 兼容做法 |
| --- | --- | --- |
| Python 包 `harness_bridge` | `covey` | `0.2.0` 之后不再有导入别名（原来仓库根的 `harness_bridge.py`）：外部扩展 `import covey` |
| `LARK_BRIDGE_<X>` | `COVEY_<X>` | 两个名字都读，见下面[环境变量的旧名](#环境变量的旧名) |
| `bin/lark_harness_bridge.py`、`lark_task_runner.py`、`bridge_service.py`、`bridge_service_install.py`、`bridge_doctor.py`、`bridge_memguard.py`、`bridge_pairing.py`、`bridge_main_mcp.py`、`covey_main_mcp.py`（原来的入口，也成了转发壳）、`bridge_app_setup.py`、`lark_bridge_paths.py`、`lark_bridge_maintenance.py`、`lark_bridge_workspaces.py`、`lark_app_console.py`、`lark_feishu_web.py`、`lark_install_browser.py`、`lark_workspace_reader.py`（扩展的入口见扩展 README，同样留了旧名转发壳） | `bin/covey_bridge.py`、`covey_runner.py`、`covey_service.py`、`covey_service_install.py`、`covey_doctor.py`、`covey_memguard.py`、`covey_pairing.py`、`covey_butler_mcp.py`、`covey_app_setup.py`、`covey_paths.py`、`covey_maintenance.py`、`covey_workspaces.py`、`covey_app_console.py`、`covey_feishu_web.py`、`covey_install_browser.py`、`covey_workspace_reader.py`（`covey_install.py` 本来就是新名） | 旧名的转发壳 `0.2.0` 之后删掉了：服务清单、开机钩子、crontab、systemd 单元、各部署的脚本里写死的旧路径要换成新名（[弃用预告](#弃用预告)）；新注册（bootstrap、installer、`covey_service_install` 写的单元和 crontab 行）一直用新名 |
| `lark-bridge-manager.service` | `covey-manager.service` | 新装、重装都用新名；`0.2.0` 之后安装器不再认旧单元名，已装旧单元的机器照[弃用预告](#弃用预告)换掉 |
| 抽象套接字 `\0lark-bridge-…`、`~/.config/lark-bridge-service/`、`~/.local/libexec/lark-bridge/memguard.py`、crontab 标记 | 不变 | 新旧 Manager、看门狗要互相认得，数据和注册位置都不改名 |
| `scripts/setup_harness_bridge.sh`、`scripts/bootstrap_harness_bridge.sh` | 不变 | `./install` 和 `deploy_bridge.sh` 都调 bootstrap；旧安装脚本 setup 在 `0.2.0` 之后删掉了，用 `./install` |

数据目录（`COVEY_DATA_HOME`/`LARK_BRIDGE_DATA_HOME` 指的目录、`harness-<APP_ID>` 状态目录、`releases/`、`bridge-services/`、`runs/<任务键>/` 里的文件名）一个都没改；状态目录里的 `main-thread.json`、`main-thread/` 也沿用旧名。`deploy_bridge.sh` 比的是清单里的命令参数，不比入口脚本的路径，所以现网清单写着旧入口时不会因为命令变了而拦。

## 环境变量的旧名

设置改名为 `COVEY_<X>` 后，旧名 `LARK_BRIDGE_<X>` 和管家改名前的 `MAIN_*` 写法照常生效（读取顺序见[配置 · 环境变量与选项一览](configuration.md#环境变量与选项一览)）。为了升级和回滚都不用改配置：

- **服务清单**：`runtime_environment()` 仍按旧名存（`COVEY_X` 存成 `LARK_BRIDGE_X`；改了名的七个存成 `LARK_BRIDGE_MAIN_*`，如 `COVEY_BUTLER` 存成 `LARK_BRIDGE_MAIN_THREAD`），所以升级不改清单，回滚到旧 release 也读得到；`scripts/deploy_bridge.sh` 的环境比对把清单和终端里的名字都折成旧名再比（`env.canonical`），只改了名字不算变化。Manager 启动服务时所有写法都设进服务进程（清单里的值盖过 Manager 自己环境里的同名设置），所以旧 release 的任务进程也读得到。
- **Bridge 给子进程设的变量**（`COVEY_TASK_DIR`、`COVEY_BUTLER_STATE`、`COVEY_BUTLER_JOB`、`COVEY_RUNNER_PYTHONPATH` 等）所有写法都设（管家的两个另设 `COVEY_MAIN_*`、`LARK_BRIDGE_MAIN_*`）；找任务遗留进程（`core/task_processes.py`、内存看门狗）认两种。
- 启动时只对真有旧名的变量在 stderr 打印一行“`LARK_BRIDGE_X` is the old name of `COVEY_X` …”；改名之后才有的开关（`COVEY_PROJECT*`、`COVEY_PATROL*`、`COVEY_PROGRESS*`、`COVEY_TRACK_JUDGE*`、`COVEY_DEVICES*`、`COVEY_NODE*`、`COVEY_WEB*`，`core/env.py` 的 `BORN_NEW`）没有旧名，服务清单里存成的 `LARK_BRIDGE_X` 只是存放写法，读到也不提示。
- 下一个版本起清单才改存新名，旧名读取再保留至少一个版本。

## 新旧版本混跑

部署换的是 Bridge，已经在跑的任务进程用启动它的旧 release 跑完；回滚时反过来。所以新旧版本要互相认得：

- **`runs/<任务键>/`**：Bridge 和任务进程之间的协议目录，新旧 release 双向兼容；文件名和读写规则在 `core/run_dir.py`，跨版本检查见[测试 · 任务进程协议与跨版本检查](testing.md#任务进程协议与跨版本检查)。
- **`harnesses.json` 和旧命令行**：现网写着的选项都还能解析，删掉的功能留下它的选项名，值被忽略（如 `--claude-transport stream-json`，见[已下线的功能](legacy.md#已下线的功能)）；`0.2.0` 之后删掉的 Codex 旧选项 `--codex-transport`、`--codex-magpie-url` 除外（[弃用预告](#弃用预告)）。
- **旧记录**：Bridge 启动时和 `covey_maintenance.py --apply` 先跑一次旧记录迁移（`core/migrate.py`），做完记进状态目录的 `migrations.json`；读记录的代码因此不需要兼容分支。
- **已发出的卡片**：旧卡上的按钮 kind 点了不崩溃、不悄悄开工，只回一句它已失效或挪到了哪里（见[使用参考 · 已下线的功能](reference.md#已下线的功能)）。
- **轮次来源**：任务的 `turn_source` 只在有值时写；认识它的版本对不认识、不支持的来源一律不跑（记 `cancelled`），更早的版本不认识它、会照用户的消息跑。所以开过[多参与者协作](architecture.md#多参与者协作开发中默认关)的部署，回滚目标不得早于兼容基线，先照那里“开关、兼容与回退”的三步做。

兼容旧记录、旧任务进程和旧卡片的代码都带 `# compat(<提交>): …; retire when …` 注释。`scripts/compat_report.py --state <状态目录> --harness-config <Harness 配置>` 按这些注释数出本数据根里还有多少东西要它。它只读运行者自己的数据根，所以删掉一处兼容之前，要每个部署者各跑一次，那一项在所有部署里都是 0（“可删”）才能删；“不知道”不算 0。

扩展带来的 Harness（如公司扩展的）不算已下架：脚本按服务清单里那个 release 启用的扩展（release 的 `extensions/enabled`、数据根的选择）读出它们的名字。活着的任务进程属于哪一版，先按 release 的核心提交（`RELEASE_MANIFEST`，或目录名 `<核心8位>-<扩展8位>`）问 git；注释里的提交 git 认不出时（仓库重新起根之前的提交），看那个 release 里这项兼容的文件有没有带同一条 `# compat(<提交>)` 注释：带了就是包含该提交。

## 旧话题冻结与旧卡已失效

**旧话题冻结**：Bridge 启动时、处理任何事件之前，旧记录迁移的 `retired-topics` 一步（`core/migrate.py`）把绑在已下架 Harness 上（`core/roster.py` 的 `RETIRED`，含启用的扩展列的）的话题在 `topic.json` 里写上 `retired: "harness"`，把用已下线供应商模型（`core/providers.py` 的 `RETIRED_PREFIXES`）的话题写上 `retired: "provider"`，原有字段一律不改；同一步把启动默认（`launch-defaults/` 和 `launch-defaults.json` 的 `model_choice` 及它的 `effort`）和最近选择（`model-usage.json`）里的已下线供应商模型去掉。冻结的话题不再接新消息，发消息或点它的卡片只回一句为什么停用（`core/topics.py` 的 `RETIRED_TEXTS`），在话题里回复。

- **先看名单**：`bin/covey_maintenance.py --state-dir <状态目录> --dry-run`（只读，服务运行时也能跑；要用新版本的检出跑）的最后一段列出这一步还要冻结的话题（每个一行）和要改的启动默认、最近选择条数。
- **改前备份**：第一次写之前把要改的每个文件按原路径复制到 `<状态目录>/backups/retired-topics-<时间>/`；复制不成就一个都不写，下次启动再试。
- **做完记一笔**：`migrations.json` 的 `retired-topics` 记下这次覆盖了哪些 Harness 和供应商（`covers`）；以后再下架一个（包括扩展的），下次启动会再跑一遍，只冻结新增的那些。
- **回滚**：回滚到更早的 release 不用改数据：带 `retired` 的话题，旧版本也按冻结处理（它只认非空），只是提示文字是前台话题那一句。要撤销冻结，把备份目录里的文件按原路径拷回，`migrations.json` 里的 `retired-topics` 一项留着：它说这一步已经做完、覆盖了哪些，下次启动就不再跑；删了它，下次启动会再冻结一次（以后再下架 Harness 或供应商时，这一步本来也会再跑）。
- **没冻结上的**：写失败的话题下次启动再试；在那之前，绑定的 Harness 没有 app 的话题仍被拒绝（“本机器人没有本话题用的 Harness（…）”），已下线供应商的排队任务在启动 Harness 之前被拒绝。

**旧卡统一回已失效**：下面这几种旧卡，点击时读到的记录不是当前形状，一律只回一句“这张卡已失效，请重新发起。”（`app/card_actions.py` 的 `STALE_TEXT`），回在那张卡下面：不崩、不开工、不改记录和卡面。

| 旧卡 | 怎么认出来 |
| --- | --- |
| 两卡式或 schema 3 之前的启动卡 | `app/launch/launch.py` 的 `stale_form` |
| 加工作区选择之前的换配置卡 | 记录里既没有 `selected_workspace` 也没有 `no_place`（`cards/switch_form.py` 的 `stale_form`） |
| 一次只查一个名字时的代答设置卡 | 视图只有 `found`、没有 `lookup`（`app/proxy/proxy_panel.py` 的 `stale_view`） |
| 执行过程带翻页按钮的旧任务卡 | 按钮 kind 是 `bridge_trace` |
| 已下架 Harness（如单独的豆包 Harness）的任务卡 | 任务记录的 `backend` 在 `RETIRED` 里（`app/clicks/card_routing.py` 的 `job_route`） |

整个功能已经下线的按钮（`app/card_actions.py` 的 `RETIRED_TEXT`、`MOVED_CARDS`）照旧回“已下线”，不归这里。

**`compat_report` 里的样子**：上表五种的兼容分支已删，在 `REMOVED` 里显示“已删”，明细写还剩多少条旧记录（点了回已失效）；计数只数活着的、release 早于那种记录当前形状的任务进程，不为 0 时退出码为 1。`retired-harness`、`retired-provider` 两项改数还没冻结的话题和还没去掉的启动默认、最近选择：迁移跑过的部署是 0；还没升级的部署计数不为 0 是正常的，升级后第一次启动就会迁完，这两项也不进[弃用预告](#弃用预告)的升级提示。所有部署都是 0 之后，迁移这一步和 `RETIRED`、`RETIRED_PREFIXES` 两张表可以一起删。

## 弃用预告

**还在预告中的**（`CHANGELOG.md` 的「Deprecated 弃用」，再留一个版本，之后集中删除）：

| 要删的 | `compat_report` 的项 | 怎么提前处理 |
| --- | --- | --- |
| `app/` 拆成子包后旧导入路径 `covey.app.<模块>` 的过渡别名（`covey/app/old_paths.py`：旧路径就是搬过去的同一个模块对象，`import` 和 `mock.patch` 都照常生效；Bridge、任务进程和测试在加载扩展之前装好；和子包同名的 `app/proxy/proxy.py`、`app/nodes/nodes.py`、`app/questions/questions.py`、`app/launch/launch.py`、`app/butler/butler.py` 没有旧路径） | 不计数（每个旧路径第一次用时 stderr 记一行 `covey: covey.app.<模块> moved to …`） | 外部扩展改用新路径（`python3 -B scripts/move_modules.py rewrite --root <扩展检出>` 一次改完，见[搬模块进子包](testing.md#搬模块进子包)）；拆完后只留一个版本 |
| 网页工作台和同步侧对旧数据约定的兼容分支 | 不计数 | 见下面（含服务端 `workbench.sync.service.ts` 对不带 `ver` 或 `ver = 0` 老 Bridge 的按 `rev` 兼容写入分支，清理期限：所有现网 Bridge 报到 v76 及以上并稳定运行一个发布周期或两周后删除） |
| 能力位合并成模式字段之前的旧名（`core/harness.py` 的 `OLD_CAPABILITIES`：`questions`、`steering`、`collab`、`system_instructions`、`system_refresh`、`rate_limit_retry`、`fault_retry`、`incomplete_retry`、`command_stop`、`nudges`、`image_bytes`、`image_frame`）：读是只读属性，`HarnessCapabilities(...)` 和 `dataclasses.replace` 照收这些关键字；扩展 manifest 的 `HARNESSES` 里 `live_questions`、`paused_questions` 照收；`HarnessSpec.refuses_questions=False` 照样算“拒一题就结束这一轮” | 不计数 | 扩展和个人分支改写新字段：`question_mode`、`steer`、`consult`、`system_rules`、`retry`、`provides`（`stop_command`）、`tool_budget`、`images`、`question_refusal="ends_run"`，manifest 写 `question_mode`；对照表见 [架构 · 一次运行](architecture.md#一次运行) |

**`0.2.0` 之后已经删掉的**（`CHANGELOG.md` 的「Removed 移除」）：这些在 `0.2.0` 里预告了一个版本后删掉。升级前的检查照样替你看这个部署还用不用：`scripts/upgrade.sh --dry-run`、`scripts/deploy_bridge.sh --check-only`（扩展的 `./install upgrade --check-only` 也走它）发现还在用时列在 `pre.deprecated_in_use` 里，写明哪一项、计数和在哪；只提示，不拦这次升级，但升级后那一项不再起作用，先照下表处理掉再升级。自己查：

```bash
python3 -B scripts/compat_report.py --state <状态目录> --deprecated   # 每行末尾标“已删（0.2.0 之后）”，计数 0 就不受影响
```

| 已删的 | `compat_report` 的项 | 计数不是 0 时怎么办 |
| --- | --- | --- |
| 旧服务命令行的 `--codex-transport`、`--codex-magpie-url` | `codex-transport`、`codex-magpie-url` | 带着它们服务起不来：从服务命令行去掉这两个参数，按[部署 · 改设置后重新注册](deploy.md#改设置后重新注册)重新注册；任务进程的计数等它们结束 |
| `.local-state` 目录（代码目录下的 `.local-state/<组件名>`，工作区里的 `.local-state/outgoing_media`、`generated`） | `local-state` | 不再读：把里面的数据挪到数据根下，见下面[旧安装](#旧安装) |
| 旧版本任务进程的协议分支 | `steer-refused`、`policy-event-runners`、`removed-harness-runners` | 等计到的任务进程结束（它们属于更早的 release） |
| 旧格式的任务记录和改动索引 | `embedded-trace`、`auto-retry-kind`、`fat-diff-index` | 不影响启动：执行过程还内嵌在记录里、没写成 `traces/` 文件的旧任务，执行过程面板是空的；没有种类的自动重试按限流处理；重复存了 diff 正文的旧 `diff.json` 不再精简，到期照常删。要留旧任务的执行过程，先用 `0.2.0` 启动一次（它的迁移会写好文件）再升级 |
| 扩展 manifest 里已下线的钩子名（`dashboard_entry`） | `retired-hooks` | 加载这个扩展报错：从那个扩展 manifest 的 `HOOKS` 里删掉它 |
| 改名前的 17 个入口名（上面改名表里的 `bin/` 旧名） | `old-bin-names` | 服务命令行、crontab、systemd 单元、launchd agent、开机配置 `boot.json` 里写着旧名的，改成新名：服务用 `./install` 或 `deploy_bridge.sh` 重新注册，开机托管用 `bin/covey_service_install.py` 重装，自己写的 crontab 行手工改 |
| 旧包名 `harness_bridge`（原来仓库根的 `harness_bridge.py`） | `old-package-import` | 个人扩展里的 `import harness_bridge…`、`mock.patch("harness_bridge.…")` 改成 `covey` |
| 旧单元名 `lark-bridge-manager.service` | `old-unit` | `systemctl --user disable --now lark-bridge-manager.service`，删掉 `~/.config/systemd/user/lark-bridge-manager.service`，再用 `bin/covey_service_install.py` 装一次，就是新名 `covey-manager.service` |
| 旧安装脚本 `scripts/setup_harness_bridge.sh` | 不计数 | 改用 `./install`；要手工控制每一步见[手工安装](manual-install.md) |
| 记忆为回滚到 `memory_v2` 之前版本做的同步和导出（每次启动把旧版写的原则和知识条目再同步一遍、`scripts/memory_migrate.py --export-legacy`） | 不计数 | 回滚目标不能早于 `memory_v2`：更早的版本看不到之后记的记忆，它回滚期间写的全局原则和知识条目也不再补进来。第一次从 `principles.json`、`knowledge/` 导入的一次性迁移保留，老版本直接升上来照样能迁 |

**网页数据约定的版本握手**：Bridge 推的 `settings` 条目带 `contract`（数据约定版本，`core/web_sync.py` 的 `CONTRACT_VERSION`）；网页的 `/sync/*` 响应带 `contract` 时，Bridge 第一次读到和版本变了时在 `bridge.log` 记一行 `web contract: page reports v<版本> (this Bridge v<版本>)`，不带时照旧（旧网页）。旧契约的兼容分支（`app/web_*.py`、`core/web_sync.py` 里注释写着 `retire when` 的，以及 `web/server/modules/workbench/workbench.sync.service.ts` 对 `ver = 0` 老 Bridge 按 `rev` 兼容写入与 `trimTurns` 兼容分支）等在用的网页和 Covey 都报到新版本（`ver = 0` 分支在全量 Bridge 升至 v76 及以上稳定运行一个发布周期或两周）后，再预告一个版本集中删除。

不在其中的：`LARK_BRIDGE_<X>` 旧变量名（服务清单按旧名存，见[环境变量的旧名](#环境变量的旧名)），以及删功能时留下的 `harnesses.json` 选项名（`--claude-transport`、`--traex-*`、`--claude-profiles`，`compat_report` 的 `removed-options`），它们照常解析。

## 旧安装

- **`.local-state` 目录**：`0.2.0` 之后不再读：代码目录下的 `.local-state/<组件名>`、工作区里的 `.local-state/outgoing_media` 和 `generated` 都不看，按组件解析的默认路径都在数据根下（显式 `--state-dir` 仍然最优先）。还在里面的数据先停服务挪到数据根下再升级。`python3 -B bin/covey_paths.py <组件名>` 只读显示解析结果。
- **单后端机器人的旧状态目录**（`codex-lark-bridge/`、`claude-lark-bridge/` 等）留在原位，统一机器人不读也不删。要继续旧工作，在统一机器人里新开话题交接。
- **同一应用升级为统一机器人**：先停掉旧服务，避免同一应用有两套消费者；再显式用原目录作 `--state-dir`。旧话题默认归属 Codex。换新应用时必须用新的状态目录和 owner。
- **没有自动迁移**：任务、检查点和后端原生记录里有绝对路径。要搬状态目录时先停服务和任务，保留备份和旧路径，验证后再切换。
- **旧 Skill**：`scripts/install_skills.sh` 发现仍装着旧名的 Skill（`lark-<名字>-bridge` 这类）或别的已停用 Skill 时给警告，不自动删除。
- **旧安装脚本**：`scripts/setup_harness_bridge.sh` 在 `0.2.0` 之后删掉了，用 `./install`；要手工控制每一步见[手工安装](manual-install.md)。
