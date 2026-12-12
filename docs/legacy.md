# 已下线的功能与旧配置

本文写给升级老部署的人：以前的配置、旧话题和旧卡片现在会怎样，哪些变量和参数已经不读。新装的部署用不到这一篇。现在的配置见[配置](configuration.md)，改名 Covey 时保留的旧名、新旧版本混跑和老的安装形态见[改名与兼容](compat.md)。

兼容代码什么时候可以删（`scripts/compat_report.py`）见[改名与兼容 · 新旧版本混跑](compat.md#新旧版本混跑)；`0.2.0` 之后已经删掉的（下表里的 `--codex-transport`、`dashboard_entry` 钩子名等）和升级前怎么查、怎么处理，见[改名与兼容 · 弃用预告](compat.md#弃用预告)。

## 已下线的功能

| 已下线的 | 旧配置或旧话题现在会怎样 |
| --- | --- |
| 已下架的 Harness（`core/roster.py` 的 `RETIRED`），以及名单外的任何 Harness ID | 旧话题由 Bridge 启动时的迁移 `retired-topics` 冻结（`topic.json` 加 `retired: "harness"`，原有字段不改，改前备份，见[改名与兼容 · 旧话题冻结与旧卡已失效](compat.md#旧话题冻结与旧卡已失效)）：发消息或点卡片只回“这个话题用的 Harness 已下架，话题已停用、不能继续；…”，不执行，日志带 `outcome=retired_topic`。名单外的 Harness ID（例如关掉的扩展的）不冻结，回“本机器人没有本话题用的 Harness（<ID>），不能继续。…”，日志带 `outcome=retired_harness`。Bridge 启动时把它们没结束、也没有存活任务进程的任务标为中断并通知一次，存盘的排队任务丢弃。`harnesses.json` 里的这些键忽略。话题、任务记录、原生会话和旧状态目录留在原处，机器人不读也不删 |
| Pi（`pi`；GPT 模型用 Codex 跑） | 同上一行：Pi 的旧话题被冻结。旧 `harnesses.json` 的 `enabled_harnesses` 里写着 `pi` 时跳过它、照常启动，`bridge.log` 记一行 `harness config enables retired Harnesses, left out: pi`，只写了它一个时按没写处理（启用全部）；`harnesses.pi` 的参数（`--pi-cmd` 等）只记一行 `harness config ignores Harnesses not in the roster`。网关配置（扩展 manifest 或 `harnesses.json` 的 `gateways`）的 `harnesses` 里写着 `pi` 照常解析、忽略它。设置里管家、新话题、独立复核或专项负责人选的是 Pi 时按没选处理（跟着启用了的走）。状态目录里的 `pi-sessions/` 和 `tmp/pi-home-*` 不再读写，可以删 |
| 已下线的模型供应商（`core/providers.py` 的 `RETIRED_PREFIXES`：几家 Claude 和 Codex 的供应商，以及下一行的 Claude 网关档位） | 启动卡、换配置卡不再给出它们的模型。停在它们上面的话题由 Bridge 启动时的迁移 `retired-topics` 冻结（`retired: "provider"`），发消息或点卡片只回“这个话题的模型来自已下线的供应商，话题已停用、不能继续；…”；同一步把启动默认和最近选择里的这些模型去掉。冻结之前排队的旧任务在启动 Harness 之前被拒绝。旧命令行和旧 `harnesses.json` 里它们的参数（`--traex-ppe-env`、`--traex-site`、`--codex-magpie-url`）还能解析，值被忽略，设了非空值时启动记一行 `no longer used`；它们的变量（如 `COVEY_MAGPIE_URL`）不再读，旧的模型目录缓存留在盘上、不再读 |
| Claude 网关档位（`--claude-profiles` 配置文件、包装命令、手工 pending/ready、`profile/<id>/<模型>` 选项） | Covey 只用本机自己装好并登录的 Claude Code 或 Codex。`profile/…` 模型不再列出，保存的上次选择、排队任务和旧话题里的 `profile/…` 不启动，回复同上一行。`--claude-profiles` 仍能解析，值被忽略，设了启动记一行 `no longer used`；配置文件留在盘上，不再读。要接自己的中转，改用扩展（见 architecture.md 扩展） |
| 已删除的 Claude 网关模型（形如 `<网关>/<模型>`、不在当前目录里） | 不再列出；停在它上面的话题在启动 Claude Code 之前失败，卡上提示换配置 |
| `--claude-transport`、`--codex-transport`、`--codex-magpie-url` | `--claude-transport` 只为旧 `harnesses.json` 能解析，只有一个值；Codex 的两个在 `0.2.0` 之后删掉了，服务命令行还带着时起不来（[弃用预告](compat.md#弃用预告)） |
| 后端参数的环境变量（`core/ignored_env.py` 的 `IGNORED_ENV`，扩展的 Harness 另有） | 不再读取，设了会在启动日志提示换成哪个参数；其中两个权限变量设了非默认值会让诊断和部署预检失败，bootstrap 拒绝注册。见下面[不再读取的变量](#不再读取的变量) |
| 自动加速（`COVEY_FERRY_AUTO_ACCELERATE`） | 不再读这个变量。单独发的“加速”“超频”和别的消息一样，按普通消息或补充处理 |
| `main-thread.json` 的 `desk_topics`（前台话题布局） | 读到 `true` 也按 `false` 处理，启动时记一行 warning，保存设置时原值留着。以前开的前台话题（登记在 `<state>/main-thread/desk/`）由启动时的迁移 `desk-retire` 冻结，不再接新消息 |
| 文字命令、斜杠命令 | 以 `/` 开头的消息和以前的命令词（“代答”“本周用量”“管理工作区”“换配置”“停用本群”等）当作普通任务或补充。只有配对口令 `/pair` 还认；`/agent …` 现在开[直答话题](usage.md#直答话题)。应用里残留的原生斜杠命令要在开发者后台删除并发布 |
| 旧菜单键 `manage_workspaces`（仓库）、`redaction_dashboard`（脱敏）、`manage_groups`（群聊）（`proxy_settings` 现在又是正式的「代答」项） | 应用菜单里的这三项由「飞书应用待补」的补齐一并去掉（`core/app_manifest.py` 的 `STALE_MENU_KEYS`），客户端缓存的旧菜单点它们，回一句它们去哪了（仓库在网页设置的「工作空间」）或已下线（`app/panels/bot_menu.py`）。`main_thread_settings` 随飞书设置卡下线，见下面“飞书设置卡”一行 |
| 独立的敏感词网页看板（`COVEY_DASHBOARD`、`COVEY_DASHBOARD_URL`，扩展钩子 `dashboard_entry` 和它的 `COVEY_DASHBOARD_ENTRY`） | 不再读这几个变量，清单里留着也照常启动；扩展的 manifest 还写着 `dashboard_entry` 钩子时，`0.2.0` 之后的版本加载这个扩展报错，manifest 里要删掉（[弃用预告](compat.md#弃用预告)）。状态目录里的 `redaction/dashboard-token` 和 `redaction/dashboard-entry.json` 不再用，可以删（`app/panels/bot_menu.py` 还从后者读旧链接卡发去的私聊）。旧链接卡和设置卡上的“换口令”（`bridge_dashboard_rotate`）点了只说敏感词脱敏已下线（见下面的“敏感词脱敏”一行） |
| 两卡式或 schema 3 之前的旧启动卡、加工作区选择之前的换配置卡、一次只查一个名字时的代答设置卡、执行过程带翻页按钮的旧任务卡、已下架 Harness 的任务卡 | 点了只回“这张卡已失效，请重新发起。”，不改记录、卡面和等着的消息（[旧卡统一回已失效](compat.md#旧话题冻结与旧卡已失效)） |
| 管家的“直接开工”设置（`main-thread.json` 的 `start`）和“记住的工作区”（`trusted`），以及设置卡上它们的行和按钮（`bridge_main_start_row`、`bridge_main_start`、`bridge_main_untrust`）、网页设置页的 `start_note`、`trusted` 和 `untrust` 操作 | 管家开的话题一律直接开工（运行方式是独立 worktree 的除外，仍出启动卡），不再读这两个字段：旧文件里有也能读，不报错，设置卡下次保存时不再写回。旧卡上点直接开工的两个按钮，设置卡回“直接开工已下线…”并重画；点「记住的工作区」只回一句“这个选项已下线……”（`app/card_actions.py` 的 `MOVED_CARDS`），都不改设置；网页的 `untrust` 回 failed。管家不再问、也不再记“以后这类直接开工吗” |
| 以后这类按推荐走（`COVEY_STANDING_ANSWERS`）：问题卡下面的按钮和它那张卡（`bridge_question_standing`、`bridge_standing_save`、`bridge_standing_edit`、`bridge_standing_cancel`） | 不再读这个变量，清单里留着也不报错，`./install` 不再写它。旧卡上点这几个按钮只回一句“已下线”（`app/card_actions.py` 的 `MOVED_CARDS`），不记原则、不回答。以前记下的原则（`source.by` 为 `standing_answer`）照旧生效；`<state>/standing-forms/` 留在盘上，备份照旧跳过，可以手动删 |
| 任务卡「下载请求与结果」（`COVEY_TURN_EXPORT`） | 整块删掉，不再读这个变量，清单里留着也不报错。已经发出的卡上的旧按钮点了只回一句“📥 下载请求与结果已下线，这次点击没有打包任何东西。”，不崩、不开工；要看一轮的请求和回答，读 Harness 自己的会话文件。Harness 能力 `turn_export` 改名 `session_files`，只给子 Agent 恢复读会话文件用 |
| 可用性检查里的真实模型调用（`COVEY_HARNESS_PROBE`） | 不再读这个变量。可用性检查只看本机的命令和登录，不再对 Claude、Codex 各做一次真实调用；`core/harness_probe.py` 的探测留给 `./install` 和 `bin/covey_doctor.py` |
| 小模型判断走模型网关（`COVEY_JUDGE_GATEWAY`） | 不再读这个变量，走网关的那条路径删了。同时做几件事的分流、整理专项现在都经辅助模型，问它选的 Harness 自己的命令行，见[配置 · 辅助模型](configuration.md#辅助模型) |
| 菜单「看板」的开关（`COVEY_BOARD`） | 不再读这个变量，菜单「看板」每个部署都有，早晚汇总关了也有（应用菜单和斜杠命令都一直要这一项） |
| 专项汇报风格的开关（`COVEY_PROJECT_STYLE_KEEP`） | 不再是开关，也不读这个变量。负责人用 `project_style` 改过的汇报风格总会记进 `<state>/project-style.json`，新开的专项从它开始 |
| 我本来想找你的事（巡逻，`COVEY_PATROL` 和它的 10 个 `COVEY_PATROL_*` 数值） | 整块删掉：不再读这些变量，服务清单里留着也照常启动、不报错（部署预检 `dropped_config` 不列它们）；要清掉用 `bin/covey_service.py unset --state-dir <状态目录> COVEY_PATROL`。后台线程、小模型判断、汇总里的“我本来想找你的事”一节、维护里清 `patrol/` 的规则都没有了。状态目录里的 `patrol/` 不再读写，也不再被清理，可以手动删 |
| 同时做几件事里分流的待命进程（`COVEY_TRACK_JUDGE_WARM`、`COVEY_TRACK_JUDGE_HEDGE`） | 不再读这两个变量，清单里留着也照常启动。以前每条管家消息都先起两个 Claude Code、各用一次真实请求热身，只换来每问快约 1 秒；现在每问现起一个一次性进程，`COVEY_TRACK_JUDGE_MS` 的默认从 3000 放到 6000（Claude Code 冷启动一问约 3.4 秒） |
| 整理专项的实时归并（`COVEY_PROJECT_TIDY_AGE_DAYS`、`COVEY_PROJECT_TIDY_WORDS`，新专项建好后的扫一遍） | 不再读这两个变量。新话题、新专项该收进来的话题都等下一次定时或手动整理；`projects/tidy/state.json` 里旧版本排队的 `queue` 下次读话题要点时清掉，`topics/<话题>.json` 的 `fired`、`judged_*` 不再读；旧版本夜里扣下的提议卡早上照常发 |
| 「看看」、整理记忆里的模型那一步 | 按钮和功能都在，只是不再调辅助模型：看看回规则那一句和事实，整理记忆只按规则收起 |
| 晚间候选（晚间汇总找“你反复说的”进待审核）、Harness 记忆导入（夜里读各 Harness 的记忆文件进待审核、网页记忆页的「导入」）、网页记忆页的体检、“下一轮带什么”、名额条和五个页签 | 整块删掉。`<state>/memory-candidates.json`、`<state>/memory/imports.json` 原样留着，不再读写；待审核里旧版放进去的候选、导入项按过期算、不再列出；网页「记忆」改成一页（[数据约定 v45](web.md#数据约定-v45记忆一页式)）；负责人记的规矩不再进待审核 |
| 早晚汇总的“你反复说的”“自动学习想记的”“Codex 和 Claude Code 自己记的”三节（`bridge_digest_remember`） | 汇总卡不再列这三节，只留“记忆：待审核 N 条”一行；待审核的在网页设置里的「记忆」里处理。已发出的旧卡上点「记下」「不用」只回一句已下线（`app/card_actions.py` 的 `MOVED_CARDS`），不记任何东西。晚间候选和整理记忆也不再调模型，旧 `memory-candidates.json`、`memory-tidy.json` 照常能读（里面的 `superseded`、新约定字段忽略） |
| 整理记忆的“新约定”和它的「确认长期」「不对」按钮（`bridge_digest_memory` 的 `confirm`、`wrong`） | 不再提炼新约定，汇总卡上只剩「撤销」。旧卡上点这两个按钮只回一句已下线，不改记忆；以前已经写进专项的“它总结的”约定留着，在待审核里处理 |
| 记忆的“升为全局”（答案卡“记下了”一行旁边的，和旧记忆页上的，`bridge_memory_promote`、`bridge_memory_to_global`），旧记忆页的工作区行（`bridge_memory_workspace`）和“常驻”，专项卡“专项记忆”每行的「删」（`bridge_project_mem_del`） | 卡上早就不画了，这几个 kind 也从按钮表里去掉：旧卡上点它们只回一句已下线（`app/card_actions.py` 的 `MOVED_CARDS`），不改任何记忆。换范围、收起、作废都在网页设置里的「记忆」。`principles.json` 里旧版标的 `pinned`（常驻）照旧读：那几条原则在原则块里不被挤掉，但已经没有地方再标 |
| 设置卡「配置」页的工作区行、运行方式行和旧「工作区」页的「保存用途」（`bridge_main_workspace`、`bridge_main_topic_workspace`、`bridge_main_topic_run_mode`、`bridge_main_notes`） | 新话题一律从主目录开始，常用路径在网页设置里的「工作空间」里管。旧卡上点它们只回一句“这个选项已下线……”（`app/card_actions.py` 的 `WORKSPACE_KINDS`），不改设置；网页旧页面改这几行同样只回这一句。`main-thread.json` 里的 `workspace`、`topic_defaults` 的 `workspace` 和 `run_mode` 照旧能读，设置卡和网页不再改它们；旧话题绑着的工作区照旧能续 |
| 独立复核（`COVEY_REVIEW`）：改了代码的答案卡和“做完了”回带卡下面的「独立复核」（`bridge_review_open`），设置卡「配置」页和网页设置页的“独立复核”一段（`bridge_main_review_harness`、`_provider`、`_model`、`_effort`），`main-thread.json` 的 `review` | 整块删掉，不再读这个变量，服务清单里留着也照常启动、不报错。已经发出的卡上点「独立复核」或设置卡上那一段的行，只回一句“独立复核已下线，这次点击没有开话题，也没有改设置……”（`app/card_actions.py` 的 `MOVED_CARDS`），不开话题、不改设置；网页旧页面改那几行同样只回这一句。`main-thread.json` 里的 `review` 不再读，保存设置时原样留着（`core/butler_settings.py` 的 `KEPT`），回滚到旧版本还能读到；辅助模型的“自动（跟随管家）”不再把它点名的 Harness 算进候选。以前开过的复核话题照旧是只读话题，能接着看、接着问；`<state>/reviews/` 下每轮的记录原样留着，不再读写。想让另一家的模型看一轮的改动，跟管家说一声，它开只读话题来看 |
| 敏感词脱敏：设置卡「脱敏」标签及其按钮（`bridge_redaction_*`、「换口令」`bridge_dashboard_rotate`），设置卡「配置」页管家一段和“新话题”一段的脱敏行（`bridge_main_redaction`、`bridge_main_topic_redaction`），启动卡、换配置卡和网页开话题、换配置里的脱敏选项，管家和负责人工具的 `redaction` 参数，网页设置页的脱敏一段，开了脱敏的话题内容不外发的隔离，记忆条目的 `redacted` 标记和 `bin/covey_memory.py` 的 `--redacted` | 整块删掉。已经发出的旧卡上点这些按钮，只回一句“敏感词脱敏已下线，这次点击没有改任何设置。”（`app/card_actions.py` 的 `MOVED_CARDS`），不改设置；旧设置卡上点「脱敏」标签回到「配置」页，旧启动卡、换配置卡上的脱敏选项（`bridge_launch_redaction`、`bridge_switch_redaction`）点了也只回这一句；旧启动卡、旧网页提交里带的 `redaction` 字段直接忽略，换配置时只改了脱敏的旧表单按“没有改变”回；网页旧页面改词表或脱敏开关同样只回这一句被拒。**旧话题 `topic.json` 的 `redaction` 不再读，开过脱敏的话题下一轮起照普通话题跑：不再走本机中继，原词照发给模型，卡上也不再提示。** `main-thread.json` 的 `redaction` 和 `topic_defaults.redaction` 不再读，保存设置时原样留着（`core/butler_settings.py` 的 `KEPT`），回滚到旧版本还能读到。`<state>/redaction/`（词表、每轮替换记录、中继日志、口令）原样留着，不再读写，也不再进每天的备份，可以自己删。记忆条目里旧的 `redacted` 标记不再读，照普通条目；`bin/covey_memory.py` 和 `core/memory_search.py` 的 `--redacted` 去掉，旧命令里带着它会报参数错误。`--gateway-status` 找到的上游地址的缓存挪到 `<state>/claude-upstream.json`（旧的 `redaction/upstream.json` 不再读）。迁移 `redaction-default`、`redaction-stand-in` 已删。Harness 的 `redaction` 能力位和辅助模型、记忆的 `redacted` 参数一并删掉。客户端缓存的机器人菜单旧项「脱敏」点了只回一句已下线（`app/panels/bot_menu.py`） |
| 专项负责人自己的配置：设置卡「配置」页和网页设置页的“专项负责人”一段（`bridge_main_lead_harness`、`_provider`、`_model`、`_effort`，网页数据约定 v36 的 `settings.config.lead`），`main-thread.json` 的 `lead` | 负责人和管家用同一套配置：“管家”一段在开了专项时叫“管家和负责人”，已有的负责人也跟着管家的设置换（[专项 · 负责人用哪个 Harness](projects.md#负责人用哪个-harness)）。`main-thread.json` 里的 `lead` 不再读，保存设置时原样留着（`core/butler_settings.py` 的 `KEPT`），回滚到旧版本还按它走；以前选过别的负责人模型的部署升级后，负责人换到管家的配置上。旧设置卡上点这一段的行，只回一句“「专项负责人」一段已并进「管家和负责人」……”（`cards/settings_rows.py` 的 `LEAD_KINDS`、`LEAD_RETIRED`），不改设置，并展开“管家和负责人”；网页旧页面改这几行同样只回这一句 |
| 私聊顶层的消息（私聊模式：交给管家 / 每条直接开一个话题）：设置卡「配置」页和网页设置页管家一段的这一行（`bridge_main_mode`）、改成“每条直接开一个话题”前的“确定改”和更早的“改成纯话题 / 改成管家”按钮（`bridge_main_enable`），`main-thread.json` 的 `mode`、`enabled` | 删掉。有没有管家只看 `COVEY_BUTLER`：不设就有，`0` 没有。`main-thread.json` 里的 `mode`、`enabled` 不再读，保存设置时原样留着（`core/butler_settings.py` 的 `KEPT`），回滚到旧版本还按它走；以前选了“每条直接开一个话题”的部署升级后顶层消息交给管家，要纯话题就设 `COVEY_BUTLER=0` 再重新注册服务。Bridge 启动时不再写模式（以前的 `main thread mode settled` 日志没有了）。已经发出的设置卡上点这一行、“确定改”或旧开关，只回一句“「私聊顶层的消息」这一项已下线……”（`cards/settings_rows.py` 的 `MODE_KINDS`、`MODE_RETIRED`），不改设置；网页旧页面改这一行同样只回这一句 |
| 长回答转云文档（全文文档）：网页设置「模型」页新话题下面的「长回答」一行（`bridge_main_reply_doc`），`main-thread.json` 的 `reply_doc` | 删掉。超过 1200 字的回答在飞书上先发一屏简版，完整原稿到网页工作台看（`app/turns/reply_polish.py`）；要存成飞书文档，用网页回答下方的「分享这条对话」。`main-thread.json` 里的 `reply_doc` 不再读，保存设置时原样留着（`core/butler_settings.py` 的 `KEPT`），回滚到旧版本还按它走；旧网页改这一行只回一句“「长回答」这一项已下线……这次点击没有改设置”（`cards/settings_rows.py` 的 `REPLY_DOC_RETIRED`），什么也不改。以前建的文档留在机器人云空间的「Covey 全文文档」文件夹，链接照旧能打开；按摘要记下的文档记录不再读。 |
| 群聊卡、启用确认卡和免@：设置卡「群聊」标签和它的按钮（`bridge_group_switch`、`_page`、`_view`、`_free`、`_member`、`_members`），用户第一次在群里 @ 时私聊里的启用确认卡（`bridge_group_confirm`），网页设置的「群聊」页（网页数据约定的 `settings.groups`、改动 `group` 和 `free`），免@（`COVEY_GROUP_ALL_MESSAGES`） | 群不再要设置：用户 @ 一次、或成员 @ 时群成员里有用户，群就开放，群里的新话题按启动卡的预选直接开工（见[使用参考 · 群聊](reference.md#群聊)）。不再读 `COVEY_GROUP_ALL_MESSAGES`，清单里留着也照常启动、不报错；应用不再要 `im:message.group_msg`（申请过的留着也没事），改要 `im:chat.members:read`（「飞书应用待补」会提示补）。群记录照旧读：已启用的照旧开放；停用过的（`deactivated_at`）一直只服务用户，要重新开放，删掉 `<state>/groups/` 下这个群的记录（文件名是群 ID 的 sha256），之后用户 @ 一次就开放；等确认的（`pending_at`）用户下次 @ 就开放；`free_talk*` 不再读，每句话都要 @。旧卡上的按钮点了只回一句已下线、不改记录，旧设置卡停在「群聊」标签的落到「配置」；旧网页发来的 `group`、`free` 改动回“群聊设置已下线” |
| 群成员只读：`COVEY_GROUP_MEMBERS=read`（公司扩展的 `./install` 以前默认写进清单）和旧群聊卡上按群设的只读（群记录的 `member_mode`） | 不再读，清单里留着也照常启动、不报错；群成员开的任务和用户的一样，以用户的全部权限运行。只读的一轮这个机制还在后端里（负责人、协作咨询照旧用），只是 Bridge 不再给群成员的轮设它 |
| 飞书设置卡：机器人菜单的「设置」（`bridge_settings`）和管家以前的菜单键（`main_thread_settings`）、个人群菜单卡上的「设置」、管家工具 `settings_panel`；卡上的模型、仓库、记忆、设备、诊断几页（页签 `bridge_settings_tab`，`bridge_main_*`、`bridge_nodes_*`、`bridge_memory_open`、`bridge_memory_delete`），整理专项卡上打开它的「换辅助模型」「看诊断」（`bridge_tidy_open_settings`） | 设置都在网页工作台的设置页改。旧卡上的按钮和旧菜单只回一句“飞书里的设置已下线，请到网页工作台的设置页修改”（`app/card_actions.py` 的 `SETTINGS_KINDS`、`app/panels/bot_menu.py` 的 `RETIRED_KEYS`），不改设置、不发新卡；个人群里旧版本钉的菜单卡换成没有「设置」的新卡；答案卡上的「采纳」照旧能点。旧会话里管家再调 `settings_panel` 会得到“不认识的工具”。状态目录里 `settings-cards/`、`main-thread-panels/` 这些旧卡的记录不再读，留着不影响 |
| 其他已下线卡片的按钮 | 见[已下线的功能](reference.md#已下线的功能) |

## 不再读取的变量

下面这些以前给后端参数设默认值（扩展的 Harness 另有，见扩展的 README），现在不再读取，后端用字面默认值（`--help` 里的那个）。参数改写在 Codex 的服务命令行或其余 Harness 的 `harnesses.json`：

- Codex：`LARK_BRIDGE_CODEX_{MODEL,REASONING_EFFORT,SANDBOX,CMD}`、`LARK_BRIDGE_TIMEOUT` → 服务命令行 `--model`、`--reasoning-effort`、`--sandbox`、`--codex-cmd`、`--codex-timeout`；
- Claude：`LARK_CLAUDE_BRIDGE_{MODEL,EFFORT,CLAUDE_CMD,TIMEOUT,SKIP_PERMISSIONS,LOGIN_SHELL}` → `--model`、`--effort`、`--claude-cmd`、`--claude-timeout`、`--no-skip-permissions`、`--claude-login-shell`；
- `LARK_DSH_BRIDGE_CMD` → `--dsh-cmd`；
- `LARK_PI_BRIDGE_CMD`：Pi 已下线，删掉就行（启动日志写 `env LARK_PI_BRIDGE_CMD is no longer read; unset it: Pi is retired`）。

服务清单会把终端里的它们存下来，所以老部署重启后还带着，只是不生效。Bridge 启动时对每个设了的变量在 `bridge.log` 记一行 `env <名字> is no longer read; put <参数> in …`（`core/ignored_env.py` 的 `IGNORED_ENV`）。在没有它们的终端里重新注册（[改设置后重新注册](deploy.md#改设置后重新注册)）就清掉了。

其中两个以前用来收紧权限，不再读取后会悄悄放宽，所以设了非默认值时直接拦下（`core/ignored_env.py` 的 `loosened`）：`LARK_BRIDGE_CODEX_SANDBOX` 不是 `danger-full-access`（Codex 会按 `danger-full-access` 跑），`LARK_CLAUDE_BRIDGE_SKIP_PERMISSIONS` 是 `0`/`false`/`no`/`off`（Claude 会跳过授权）。这时 `bridge.log` 的那一行写明会怎样，`bin/covey_doctor.py` 把这个服务报为 `degraded`、带 `permission_env` 并非 0 退出，`scripts/deploy_bridge.sh --check-only` 的预检 `permission_env` 失败（清单和当前终端里的都查），`scripts/bootstrap_harness_bridge.sh` 拒绝注册。改法见[权限变量让诊断或部署失败](troubleshooting.md#权限变量让诊断或部署失败)。

非默认 Harness 总是用 Bridge 的 `--profile` 和 `--state-dir`，所以 `LARK_CLAUDE_BRIDGE_PROFILE` 等和非默认 Harness 的 `<前缀>_STATE_DIR` 设了也不起作用。

## 环境变量的旧名

旧名 `LARK_BRIDGE_<X>` 和 `MAIN_*` 写法照常生效，服务清单仍按旧名存，见[改名与兼容 · 环境变量的旧名](compat.md#环境变量的旧名)。

## 旧安装

`.local-state` 目录、单后端机器人的旧状态目录、旧 Skill 等见[改名与兼容 · 旧安装](compat.md#旧安装)。
