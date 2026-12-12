# Covey v1 插件协议速查

本文档定义 Covey v1 插件的静态清单、受限配置表单、多步登录、双向 NDJSON JSON-RPC 2.0、短命令适配与运行隔离契约。开发流程与能力槽选型先看 [插件开发总手册](plugins.md)。

> 下方「自动生成协议参考」区间由 `python3 -B scripts/plugin_schema_doc.py --write` 直接从核心源码抽取生成，请勿手工改动标记区间内的表格；修改协议字段、错误码、RPC 方法或模板后同批重新生成即可。

## 1. 生命周期与 8 态监管机

1. **纯声明式与短命令插件（`runtime: null`）**：宿主不启动常驻子进程。技能目录经 `active-skills/` 符号链接静态投影，MCP 服务由各 Harness 按需拉起，模型网关适配器、额度探针与 `settings_check.command` 均以短命子进程按需调用并在超时后按进程组清理。
2. **独立子进程插件（`runtime: python_venv | binary | node_cli`）**：由 `covey/app/plugins/supervisor.py` 按插件独立监管，维护 8 态运行状态（`running`、`stopped`、`starting`、`needs_setup`、`disabled`、`error`、`error_paused`、`incompatible`）与正交登录态 `auth_state`。
3. **启动与按需回收**：`on_startup` 随服务启动并保持常驻；`on_call` 首次收到 RPC 时按需拉起，闲置超过 `idle_timeout_seconds`（默认 600 秒）后优雅回收。
4. **心跳、退避与熔断**：宿主每 30 秒发送 `ping`（超时 5 秒），连续 3 次无响应强制按进程组终止并重拉；崩溃按 `2 -> 4 -> 8 -> 16 -> 32 -> 64 -> 128 -> 300` 秒指数退避，连续稳定运行 60 秒后清零退避计数；10 分钟内累计崩溃 5 次进入 `error_paused` 熔断状态并通知使用者。
5. **登录失效与优雅退出**：子进程返回退出码 `3`（`EXIT_AUTH`）或上报 `channel.status` 的 `needs_auth` 时，宿主标记登录态失效且不再盲目重拉；停机时先发 `shutdown` 通知并关闭 stdin（5 秒宽限），超时依次发送 `SIGTERM`（5 秒宽限）与 `SIGKILL` 并清理整个进程组。

## 2. 进程隔离与 `python -I` 约束

1. **隔离解释器**：`python_venv` 载体由宿主强制以 `python -I` 启动，不把当前工作目录加入 `sys.path`，也不读取外部 `PYTHONPATH` / `PYTHONSTARTUP`。插件内加载同目录辅助模块必须使用 `importlib.util.spec_from_file_location` 或显式包相对导入（`validate` 的 `V01` 静态拦截裸导入）。
2. **环境清洗**：子进程默认只收到下方白名单环境变量和宿主注入的 6 个上下文变量；包含 `_KEY`、`_TOKEN`、`_SECRET`、`_PASSWORD` 后缀及 `LARK_BRIDGE_*` 前缀的宿主变量一律剥离。
3. **凭据与数据目录隔离**：插件专属数据保存在 `COVEY_PLUGIN_DATA_DIR`（`0700`），私有 `HOME` 指向插件数据目录下的独立子目录；密钥仅通过宿主加密存储管理，经 `initialize` / `config.update` / `connection.resumed` 传递并在日志环形缓冲中自动脱敏。若需读取本机固定配置目录，须在 `permissions.host_dirs` 显式声明（禁止 `.ssh` 与 `.gnupg`）。
4. **零核心反向导入**：插件目录严禁导入 `covey.*`、`extensions.*` 或跨插件包，保证任意插件都能独立测试、打包与拆仓分发。

## 3. 短命令协议速查

### 模型网关适配器（`model_gateways[].adapter`）

任务进程没有常驻插件监管器，因此动态网关适配器必须是无状态短命令，单次调用输出一行 JSON 对象到标准输出：

- `resolve --protocol <anthropic-messages|openai-responses|genai>`：返回 `{"ready", "base_url", "protocol_urls", "headers", "token_file", "token_env", "token", "error"}`（均可选）。优先返回 `token_file` 或 `token_env` 由核心按需以 `O_NOFOLLOW` 读取，不要把长期密钥明文打印到标准输出。
- `ensure-ready`：返回 `{"ok": true|false, "error": "..."}`，用于冷启动前确认本地前置条件就绪。
- `discover`：返回 `{"rows": [{"id": "...", "upstream_id": "...", "name": "..."}]}`，供核心维护模型目录与上游模型 ID 映射。

### 额度探针（`contributes.quota_source`）

- 未配置凭据或上游暂不提供额度时，返回 `{"status": "absent"}`；宿主按 6 小时静默退避且不在页面绘制空白行，配置变更时立即唤醒重查。
- 正常返回 `schema: 1` 快照对象（含 `status: "ok"` 与 `pools` 数组，每个窗口给出 `kind` 与 `used` 比例或 `remaining_pct`）；探测异常返回 `{"status": "error", "error": "..."}`，避免退出码 0 掩盖故障。

### 配置连通性校验（`settings_check`）

- 宿主通过标准输入传入 `{"config": {...}, "secrets": {...}}`，短命令或 `settings.check` RPC 返回 `{"ok": true|false, "message": "...", "warning": "..."}`；每分钟最多调用 6 次，超时上限 15 秒。

### 设置子页声明式区块（`workbench.view` / `workbench.action`）

- `contributes.settings_pages` 页面通过 `workbench.view` 返回 `sections[]` 声明式区块（零 HTML、零 iframe，单次请求与响应严守 32 KB 上限），支持 `notice`、`fields`、`remote_list` 与 `managed_list` 四种通用区块。
- `managed_list` 面向手动增删维护的条目清单（如自选模型、自定义源）：提供可选 `add` 添加表单（`action_id`、`submit_label` 与 `text`/`select` 字段数组）和 `items` 列表（每条含 `id`、`title`、可选 `subtitle`/`badge`/`tone`/`link_url`/`link_label` 及行内 `actions`，带 `fields` 的动作原地展开行内编辑，`danger: true` 动作原地二次确认）。外链 `link_url` 仅放行 `https://` 或本机回环 `http://`，表单提交报错保留用户输入并提示。
- 模型网关或额度插件在 `workbench.action` 返回 `refresh_plugin: true` 或 `refresh_gateways: true` 时，宿主立即清除适配器 30 秒 `resolve` 缓存、触发 `configured` 生命周期刷新目录与额度，并由前端同步更新模型目录。

## 4. 自动生成协议参考

<!-- plugin-schema:begin (scripts/plugin_schema_doc.py --write) -->
### 清单顶层键与全局上限

清单文件固定名为 `covey-plugin.json`，`manifest_version` 固定为 `1`，当前协议版本 `PLUGIN_PROTOCOL_VERSION = 1`。

- 顶层允许键（共 18 个）：`auth`、`configuration`、`contributes`、`description`、`engines`、`homepage`、`id`、`license`、`manifest_version`、`name`、`official_protocol`、`permissions`、`publisher`、`risk_notice`、`runtime`、`secrets`、`settings_check`、`version`
- 市场索引回环核验字段（共 11 个）：`id`、`version`、`engines`、`runtime`、`contributes`、`configuration`、`secrets`、`settings_check`、`permissions`、`official_protocol`、`risk_notice`
- 能力槽集合（`CAPABILITY_SLOTS`，共 9 个）：`channel`、`connector`、`declarative`、`core_hook`、`acp_agent`、`quota_source`、`workbench`、`model_gateway`、`background_monitor`
- `contributes` 已识别键（`KNOWN_CONTRIBUTES_KEYS`，共 11 个）：`acp_agent`、`background_monitor`、`channel`、`connector`、`declarative`、`detail_rows`、`mcp_servers`、`model_gateways`、`quota_source`、`settings_pages`、`workbench`

| 常量 | 上限 | 说明 |
| --- | --- | --- |
| `MAX_MANIFEST_BYTES` | 262144 B（256 KiB） | 清单文件体积上限 |
| `MAX_NAME_CHARS` / `MAX_DESCRIPTION_CHARS` | 40 / 200 字符 | 插件名称与简介上限 |
| `MAX_RISK_NOTICE_CHARS` | 400 字符 | 非官方协议插件风险说明上限 |
| `MAX_SECRETS` | 32 项 | 单插件最多声明的密封密钥数 |
| `MAX_SKILL_DESCRIPTION_BYTES` / 总预算警戒线 | 1024 B / 8192 B | 单条技能描述上限与总预算提示线 |
| `MAX_SETTINGS_CHECK_TIMEOUT` | 15 秒 | `settings_check.timeout_seconds` 上限 |
| `MAX_WORKBENCH_ENTRIES` / `MAX_SETTINGS_PAGES` | 3 / 4 | 工作台入口与设置子页数量上限 |
| `MAX_DETAIL_ROWS` / `MAX_DETAIL_ROW_FIELDS` | 4 行 / 每行 4 字段 | 详情页就地编辑配置行上限 |
| `MAX_AUTH_TRACKS` | 4 条 | 多轨登录轨道上限 |
| `MAX_HOST_DIRS` | 4 个 | 允许请求的本机家目录子目录上限 |
| `MAX_MODEL_GATEWAYS` / `MAX_GATEWAY_ADAPTER_TIMEOUT` | 8 条 / 60 秒 | 模型网关条目数与适配器短命令超时上限 |
| `MAX_TURN_ENV` | 8 个 | `turn_relay` 额外注入环境变量上限 |

### 运行载体、能力槽字段与枚举白名单

| 区域 | 允许键 | 枚举与约束 |
| --- | --- | --- |
| `engines` | `covey`、`plugin_protocol` | `plugin_protocol = 1` |
| `runtime` | `activation`、`entry`、`idle_timeout_seconds`、`kind`、`python_requires`、`ready_timeout_seconds`、`requirements`、`rpc_timeout_seconds` | 载体：`python_venv`、`binary`、`node_cli`、`core_hook`；激活：`on_startup`、`on_call` |
| `contributes.channel` | `capabilities`、`connection_provider`、`display_name`、`id`、`yields` | `format`：`markdown`、`plain`；`asks`：`buttons`、`text`、`none` |
| `contributes.channel.capabilities` | `asks`、`cardkit_stream`、`edit_message`、`files_in`、`files_out`、`format`、`images_in`、`images_out`、`impersonates_owner`、`max_text`、`menus`、`pins`、`reactions`、`recall`、`reply_window_hours`、`rich_cards`、`supports_group`、`threads`、`typing`、`voice_in` | 共 20 个允许键（与 `ChannelCapabilities` 一一对应） |
| `contributes.connector` | `capabilities`、`connection_provider`、`id`、`read_tools`、`write_actions` | 子能力：`auth`、`inbox`、`read_tools`、`status`、`write_actions` |
| `contributes.declarative` | `prompts`、`skills` | 技能键：`description_bytes_max`、`name`、`path`、`scopes`；作用域：`butler`、`lead`、`topic` |
| `contributes.mcp_servers[]` | `args`、`command`、`eager_hint`、`env_keys`、`id`、`scopes`、`timeout_seconds`、`transport` | `env_keys` 白名单：`COVEY_PLUGIN_ID`、`COVEY_PLUGIN_VERSION`、`COVEY_PLUGIN_DIR`、`COVEY_PLUGIN_DATA_DIR`、`COVEY_PLUGIN_PROTOCOL` |
| `contributes.acp_agent` | `agent_dirs`、`approve_args`、`args`、`auth_method`、`display`、`drops_images`、`entry`、`env_from_config`、`error_map`、`id`、`model_args`、`models`、`models_command`、`permission`、`question_requests`、`quota_notice`、`session_lost`、`stderr_ignore`、`verified` | `permission`：`auto`、`safe`；`verified`：`read_only`、`consult` |
| `contributes.quota_source` | `args`、`claude_pool`、`command`、`env_from_config`、`id`、`interval`、`pooled`、`timeout`、`title` | 间隔 45..86400s，超时上限 120s |
| `contributes.model_gateways[]`（`gateway`） | `access`、`adapter`、`allow_bridge`、`auth_mode`、`base_url`、`base_url_env`、`busy_hint`、`display`、`env_from_config`、`harnesses`、`header_envs`、`headers`、`id`、`key_env`、`key_file`、`key_file_env`、`mode`、`models_path`、`normalize_anthropic`、`prefix`、`protocol_mode`、`protocols`、`quota_pattern`、`reasoning_levels`、`retry_429`、`secret_key` | `mode`：`gateway`、`turn_relay` |
| `contributes.model_gateways[]`（`turn_relay`） | `activate_when`、`auth_mode`、`base_url`、`display`、`harnesses`、`id`、`mode`、`normalize_anthropic`、`retry_429`、`turn_env` | `activate_when`：`config_files`、`prefix`、`wrapper_gateway_status`；路径占位：`${data_home}/`、`${plugin_config}` |
| `model_gateways[].adapter` | `args`、`command`、`ready_files`、`supports`、`timeout_seconds` | `supports`：`resolve`、`ensure_ready`、`discover_models` |
| `contributes.background_monitor` | `description`、`id`、`title` | 须配常驻 `runtime`；发系统告警须同时声明 `permissions.system_alerts` |
| `contributes.workbench[]` | `badge_mode`、`capabilities`、`description`、`external_url`、`icon`、`id`、`open_external_label`、`short_title`、`template`、`title` | 模板：`im_chat`、`inbox_source`、`external_link`、`list_detail`、`dashboard`；角标：`none`、`dot`、`count`、`dot_or_count` |
| `contributes.workbench[].capabilities` | `avatars`、`chat_info`、`chat_resources`、`dirty_hint_realtime`、`edit_own_message`、`emoji_assets`、`emoji_catalog`、`external_open`、`filter_mention`、`filter_unread`、`folders`、`forward_message`、`group_members`、`link_preview`、`local_mark_read`、`media_file_read`、`media_read`、`mention_all`、`mentions`、`merge_forward_detail`、`message_read_state`、`open_dm`、`pinned_expand`、`prefill_draft`、`read_never_marks_read`、`readonly`、`recall_own_message`、`refresh`、`reply`、`reply_in_thread`、`rich_card`、`search_chats`、`search_contacts`、`search_filters`、`search_in_chat`、`search_remote_messages`、`send_file`、`send_image`、`send_markdown`、`send_text`、`set_chat_mute`、`set_chat_pin`、`topic_threads`、`user_profile` | 禁用键：`group`、`html`、`iframe_url`、`order`、`pinned` |
| `contributes.settings_pages[]` | `description`、`icon`、`id`、`replaces`、`route`、`title` | `replaces` 允许：`''` / `'proxy'` |
| `contributes.detail_rows[]` | `description`、`fields`、`id`、`title` | 引用 `configuration` 里的叶子字段路径 |
| `auth` | `connection_provider`、`mode`、`notice`、`requires_login_after_install`、`status_rpc`、`supported_steps`、`title`、`tracks` | `mode`：`multi_step`、`fields`、`none`；步骤：`qr`、`scanned`、`pin`、`fields`、`external_verify`、`device_code` |
| `auth.tracks[]` | `can_login`、`can_logout`、`connection_provider`、`default_state`、`hint`、`id`、`label`、`login_label`、`optional`、`unofficial` | 登录态：`none`、`signed_in`、`signed_out`、`pending`、`expired`、`error`、`unknown`；错因：`network`、`unavailable`、`tool_missing`、`cancelled`、`expired`、`policy_blocked`、`not_authorized` |
| `secrets[]` | `description`、`key`、`managed_by`、`required`、`title` | `managed_by` 须为 `user` 或 `auth` |
| `settings_check` | `args`、`command`、`enabled`、`env_from_config`、`timeout_seconds` | 每分钟最多 6 次，结果经脱敏返回 |
| `permissions` | `connections`、`home_read`、`host_dirs`、`local_data`、`network_hosts`、`risk_level`、`summary`、`system_alerts`、`write_confirmation` | 风险：`low`、`medium`、`high`；写确认：`none`、`confirm_external`、`confirm_always` |
| `permissions.host_dirs[]` | `env`、`path`、`title` | 禁止目录根：`.gnupg`、`.ssh` |

- 工作台与设置页图标白名单（`WORKBENCH_ICONS`，共 24 个）：`message-square`、`message-circle`、`mail`、`calendar`、`check-square`、`bell`、`rss`、`inbox`、`code`、`git-pull-request`、`activity`、`file-text`、`users`、`wrench`、`compass`、`layout-grid`、`globe`、`terminal`、`database`、`folder`、`bookmark`、`search`、`clock`、`external-link`
- 8 态运行状态（`RUN_STATUSES`）：`running`、`stopped`、`starting`、`needs_setup`、`disabled`、`error`、`error_paused`、`incompatible`

### 受限 JSON Schema 配置表单子集

配置声明（`configuration`）由 `covey/core/plugin_schema.py` 校验，最多 1 层嵌套分组对象，总体积不超过 `65536` B。

| 规则项 | 允许或限制集合 | 说明 |
| --- | --- | --- |
| 允许标量类型 | `array`、`boolean`、`integer`、`number`、`string` | 外加叶子对象 `type: "object", format: "model_binding"` |
| 允许字符串 `format` | `connection`、`email`、`hostname`、`model_binding`、`model_picker`、`regex`、`textarea`、`uri` | 其余格式一律拒绝 |
| 根节点 / 分组节点键 | `additionalProperties`、`description`、`properties`、`required`、`title`、`type` | 禁止 `additionalProperties: true` |
| 叶子字段允许键 | `clears_secrets`、`confirm_off`、`connection_provider`、`default`、`description`、`enum`、`format`、`items`、`maxItems`、`maxLength`、`maximum`、`minItems`、`minLength`、`minimum`、`oneOf`、`pattern`、`placeholder`、`title`、`type` | `array.items` 允许键：`enum`、`maxLength`、`minLength`、`type` |
| 显式禁用关键字 | `$ref`、`allOf`、`anyOf`、`dependencies`、`dependentRequired`、`dependentSchemas`、`else`、`html`、`if`、`iframe`、`not`、`patternProperties`、`prefixItems`、`script`、`then`、`unevaluatedProperties` | 防止任意脚本、递归引用或 HTML 注入 |
| 字段与长度上限 | 顶层 32 / 分组 16 / 数组 64×120 | 字符串默认 500，textarea 上限 4000 |

### 双向 NDJSON JSON-RPC 2.0 方法与通知清单

传输常量：`PROTOCOL_VERSION = 1`，单帧上限 `4194304` B（4 MiB），写队列上限 `256`，默认写超时 `5.0s`，握手超时 `30.0s`，RPC 默认超时 `60.0s`，`shutdown` 宽限 `5.0s`，`SIGTERM` 宽限 `5.0s`，登录失效退出码 `EXIT_AUTH = 3`。

#### 宿主调用插件（Request）

| 方法名 | 归属模块 | 职责 |
| --- | --- | --- |
| `initialize` | `covey/app/plugins/supervisor.py` | 强制握手，下发协议版本、数据目录、配置、密钥与连接凭据 |
| `ping` | `covey/app/plugins/supervisor.py` | 宿主每 30 秒心跳探活（超时 5 秒，连续 3 次无响应重拉） |
| `settings.check` | `covey/app/plugins/supervisor.py` | 校验候选配置与密钥连通性（每分钟上限 6 次，超时上限 15 秒） |
| `connector.status` | `covey/app/plugins/supervisor.py` | 查询连接器状态与多轨登录态 |
| `auth.start` | `covey/app/plugins/supervisor.py` | 启动多步登录（返回 qr/pin/fields/external_verify/device_code） |
| `auth.poll` | `covey/app/plugins/supervisor.py` | 轮询当前登录步骤进度 |
| `auth.submit` | `covey/app/plugins/supervisor.py` | 提交验证码或表单字段 |
| `auth.cancel` | `covey/app/plugins/supervisor.py` | 取消当前未结束的登录会话 |
| `auth.logout` | `covey/app/plugins/supervisor.py` | 退出指定连接或登录轨并清理本机会话缓存 |
| `channel.send` | `covey/app/channels/subprocess_adapter.py` | 发送消息（透传 kind：answer/note/ask/push；必须返回三态 outcome：SENT / NOT_SENT / UNCERTAIN） |
| `channel.edit` | `covey/app/channels/subprocess_adapter.py` | 按消息 ID 原地编辑已发消息（需声明 edit_message 能力） |
| `channel.typing` | `covey/app/channels/subprocess_adapter.py` | 推送输入中状态提示（需声明 typing 能力，超时 5 秒） |
| `channel.react` | `covey/app/channels/subprocess_adapter.py` | 给消息添加表情回应（需声明 reactions 能力） |
| `channel.unreact` | `covey/app/channels/subprocess_adapter.py` | 撤回消息的表情回应（需声明 reactions 能力） |
| `connector.inbox` | `covey/app/web/web_plugins.py` | 拉取连接器只读收件箱摘要列表 |
| `im.chats` | `covey/app/web/web_plugins.py` | 工作台聊天页拉取会话列表与未读计数 |
| `im.contacts_search` | `covey/app/web/web_plugins.py` | 工作台聊天页按关键词搜索联系人 |
| `im.chats_search` | `covey/app/web/web_plugins.py` | 工作台聊天页按关键词搜索群聊或会话 |
| `im.search` | `covey/app/web/web_plugins.py` | 工作台聊天页单次聚合搜索联系人、群聊与消息正文（声明 search_filters 时另按发送人、时间和附件类型筛） |
| `im.open_dm` | `covey/app/web/web_plugins.py` | 按联系人打开或创建私聊会话 |
| `im.messages` | `covey/app/web/web_plugins.py` | 拉取会话消息列表（必须按从旧到新排序返回） |
| `im.threads` | `covey/app/web/web_plugins.py` | 拉取话题群的话题卡片列表与最新回复预览 |
| `im.thread_messages` | `covey/app/web/web_plugins.py` | 拉取单个话题串的主贴与按位次正序排列的回复流 |
| `im.members` | `covey/app/web/web_plugins.py` | 拉取群成员列表供 @ 补全与头像展示 |
| `im.media` | `covey/app/web/web_plugins.py` | 按消息与资源键下载图片、普通文件、语音或视频到插件数据目录并返回本地路径（图片带 variant：thumb 缩略档、full 原图） |
| `im.avatars` | `covey/app/web/web_plugins.py` | 批量拉取联系人与群头像（单次最多 20 个键） |
| `im.send` | `covey/app/web/web_plugins.py` | 在工作台聊天页向目标会话发送文本、图片、文件或新话题 |
| `im.reply` | `covey/app/web/web_plugins.py` | 在工作台聊天页回复指定消息或话题（可附带图片或文件） |
| `im.mark_read` | `covey/app/web/web_plugins.py` | 仅在插件本地记录工作台已读游标与角标汇总（绝不上报上游平台已读态） |
| `im.merge_forward` | `covey/app/web/web_plugins.py` | 展开一条合并转发消息里的原消息列表（只读，嵌套过深时标 depth_limited） |
| `im.emojis` | `covey/app/web/web_plugins.py` | 按表情 key 批量取表情图存到插件数据目录（单次最多 64 个键） |
| `im.read_state` | `covey/app/web/web_plugins.py` | 只读查询消息的已读未读人数或单条消息的已读未读成员（绝不产生已读回执） |
| `im.forward` | `covey/app/web/web_plugins.py` | 把一条或几条消息逐条或合并转发到别的会话（写操作，三态回执） |
| `im.recall` | `covey/app/web/web_plugins.py` | 撤回使用者自己发出的一条消息（写操作） |
| `im.edit` | `covey/app/web/web_plugins.py` | 编辑使用者自己发出的一条文本消息（写操作） |
| `im.link_preview` | `covey/app/web/web_plugins.py` | 按需把消息里的链接换成标题和预览卡（只读，单次最多 50 条，不在后台批量扫） |
| `im.emoji_catalog` | `covey/app/web/web_plugins.py` | 拉取表情面板的分组和表情 key、名称（只读，表情图仍走 im.emojis） |
| `im.chat_info` | `covey/app/web/web_plugins.py` | 拉取一个会话的资料和群公告（只读，文档公告只给链接、不预读） |
| `im.user_profile` | `covey/app/web/web_plugins.py` | 拉取一个人的资料卡（只读） |
| `im.chat_resources` | `covey/app/web/web_plugins.py` | 按类别（文件、图片和视频、文档、链接）分页拉取一个会话里发过的资源，可按发送人和时间筛（只读） |
| `im.set_pin` | `covey/app/web/web_plugins.py` | 置顶或取消置顶一个会话（写操作，改原平台的会话列表，不碰已读） |
| `im.set_mute` | `covey/app/web/web_plugins.py` | 打开或关闭一个会话的免打扰（写操作，改原平台的会话列表，不碰已读） |
| `workbench.view` | `covey/app/web/web_plugins.py` | 拉取 list_detail 或 dashboard 工作台页面数据 |
| `workbench.action` | `covey/app/web/web_plugins.py` | 执行工作台页面触发的动作 |

#### 宿主推送给插件（Notification）

| 通知名 | 归属模块 | 职责 |
| --- | --- | --- |
| `config.update` | `covey/app/plugins/supervisor.py` | 用户在网页或命令行保存配置后推送最新配置与密钥 |
| `connection.resumed` | `covey/app/plugins/supervisor.py` | 共享连接重登后下发新代际号与新凭据 |
| `shutdown` | `covey/app/plugins/supervisor.py` | 请求插件优雅收尾并退出（随后关闭 stdin，5 秒宽限） |

#### 插件调用宿主（Request）

| 方法名 | 归属模块 | 职责 |
| --- | --- | --- |
| `host.alert.send` | `covey/app/plugins/supervisor.py` | 后台监控插件向使用者发告警（需 permissions.system_alerts，每分钟上限 6 条） |
| `host.alert.update` | `covey/app/plugins/supervisor.py` | 原地更新已发送告警状态（如恢复为 resolved） |

#### 插件推送给宿主（Notification）

| 通知名 | 归属模块 | 职责 |
| --- | --- | --- |
| `plugin.status` | `covey/app/plugins/supervisor.py` | 上报插件自检状态（ok/degraded/error）、摘要与关注标记 |
| `gateways.dirty` | `covey/app/plugins/supervisor.py` | 模型网关插件后台探活或目录有变化后请宿主马上重读它的网关与启动卡（同一插件 5 秒内多次合并为一次） |
| `channel.receive` | `covey/app/channels/subprocess_adapter.py` | 上报入站消息事件（文字、附件、引用、群与发送者、audience 与 chat_title 等信息） |
| `channel.status` | `covey/app/channels/subprocess_adapter.py` | 上报渠道连接状态变化（connected / needs_auth / rate_limited / error 等） |
| `workbench.dirty` | `covey/app/web/web_plugins.py` | 通知工作台对应插件页面或会话有新数据可静默刷新（0.5 秒节流） |
| `auth.status` | `covey/app/web/web_plugins.py` | 上报多轨登录态变化（单帧上限 4 KiB），刷新设置页账号卡片 |

### 标准错误码与子进程环境隔离

| 错误码 | 常量名 | kind | 含义 |
| --- | --- | --- | --- |
| `-32700` | `ERR_PARSE` | `parse_error` | 请求不是合法 JSON |
| `-32600` | `ERR_INVALID_REQUEST` | `invalid_request` | 请求结构非法、缺少必填参数或尚未握手 |
| `-32601` | `ERR_METHOD_NOT_FOUND` | `method_not_found` | 插件未实现该 RPC 方法 |
| `-32603` | `ERR_INTERNAL` | `internal_error` | 插件内部异常或子进程连接已关闭 |
| `-32003` | `ERR_AUTH_EXPIRED` | `auth_expired` | 账号登录态失效，需要重新登录 |
| `-32004` | `ERR_RATE_LIMITED` | `rate_limited` | 触发上游限流或宿主频控（可携带 retry_after_seconds） |
| `-32005` | `ERR_SEND_UNCERTAIN` | `send_uncertain` | 外发结果不确定（不可盲目重试，防重复发送） |
| `-32006` | `ERR_SEND_NOT_SENT` | `send_not_sent` | 明确未发出（按 retryable 决定是否重试） |
| `-32007` | `ERR_INVALID_CONFIG` | `invalid_config` | 插件配置校验未通过或参数不合法 |
| `-32008` | `ERR_PERMISSION_DENIED` | `permission_denied` | 缺少清单声明的权限或越权操作 |
| `-32098` | `ERR_WRITE_TIMEOUT` | `write_timeout` | 宿主写插件 stdin 队列满或管道阻塞超时 |
| `-32099` | `ERR_RPC_TIMEOUT` | `rpc_timeout` | 等待插件 RPC 回包超时 |

| 类别 | 变量规则 |
| --- | --- |
| 宿主注入变量 | `COVEY_PLUGIN_ID`、`COVEY_PLUGIN_VERSION`、`COVEY_PLUGIN_PROTOCOL`、`COVEY_PLUGIN_DIR`、`COVEY_PLUGIN_DATA_DIR`、`HOME` |
| 安全透传白名单 | `HTTPS_PROXY`、`HTTP_PROXY`、`LANG`、`LANGUAGE`、`NO_PROXY`、`PATH`、`REQUESTS_CA_BUNDLE`、`SSL_CERT_DIR`、`SSL_CERT_FILE`、`TZ`、`http_proxy`、`https_proxy`、`no_proxy`（以及全部 `LC_*`） |
| 精确剥离变量 | `COVEY_EXTENSIONS`、`COVEY_EXTENSION_PATH`、`COVEY_TASK_DIR`、`COVEY_WEB_CONFIG`、`LARK_BRIDGE_TASK_DIR` |
| 按前缀剥离 | `LARK_BRIDGE_*` |
| 按后缀剥离（防密钥泄露） | `*_KEY`、`*_TOKEN`、`*_SECRET`、`*_PASSWORD` |

### 内置脚手架模板与静态/黑盒校验规则

| 模板名 | 载体 | 激活方式 | 覆盖能力槽 | 适用场景 |
| --- | --- | --- | --- | --- |
| `tool` | null（纯声明式） | 按需注入 | `declarative` | 声明式技能与本地命令行工具，零常驻内存 |
| `channel` | python_venv | on_startup | `channel`、`connector` | 独立子进程双向消息渠道（并发 RPC、多步登录与三态回执） |
| `acp-agent` | null（按轮拉起） | 按轮拉起 | `acp_agent` | 按轮拉起的 ACP Agent 运行时（可选叠加额度探针） |
| `connector` | python_venv | on_call | `connector` | 按需启动、闲置自动回收的数据与只读工具连接器 |
| `model-gateway` | null（声明式 + 短命令） | 按需调用 | `model_gateway`、`quota_source` | 外部大模型网关与额度探针（多租户声明或短命令动态适配） |
| `background-monitor` | python_venv | on_startup | `background_monitor` | 常驻后台巡检与主动系统告警（双向并发 NDJSON） |

| 规则 ID | 级别 | 校验入口 | 检查内容 |
| --- | --- | --- | --- |
| `V01` | error | `_check_python_isolated_imports` | 扫描受管 Python 入口，拦截 python -I 隔离模式下直接裸导入同目录模块 |
| `V02` | error / warn | `_check_referenced_files` | 解析 SKILL.md 单行与多行 YAML 描述字节数，检查单技能上限与总预算 8192 B |
| `V03` | error | `plugin_manifest.load_manifest` | 校验 contributes.channel.capabilities 键名属于 ChannelCapabilities 允许键集且值类型合法 |
| `V04` | error | `_check_permission_cross_refs` | 交叉校验 auth / channel / connector 与 permissions.network_hosts、permissions.connections 一致 |
| `V05` | error | `_check_referenced_files` | 校验 binary 入口可执行位、mcp_servers 参数中的 ${plugin_dir} 文件存在及 env_keys 白名单 |
| `V06` | error | `_check_legacy_migration` | 若存在 legacy-migration.json，按 plugin_migrate 规则校验 JSON 结构与路径边界 |
| `V07` | warn | `_check_copy_taste` | 检查名称长度、简介运行态括注与 permissions.summary 模板套话复读 |
| `V08` | error | `_check_privacy_rules` | 复用通用隐私规则扫描插件发布源码与清单（跳过根 tests/ 与含 *.lock.json 锁定上游子目录，放行 permissions.network_hosts 已声明 IP 与 SSH 仓库地址） |
| `V09` | error | `_check_version_sync` | 扫描非测试且非锁定上游（*.lock.json）源码顶层 VERSION / __version__ 常量，确保与 covey-plugin.json 版本号一致 |
| `V10` | error | `run_conformance_checks` | covey plugins test --conformance 黑盒运行握手门禁、错码、三态回执、并发 ping 与 5 秒优雅退出校验 |
| `V11` | error / warn | `_check_acp_error_codes` | 校验 ACP 插件不将 -32000（auth_required）滥用于限流、超时或服务端故障等非鉴权错误，并提示不要将瞬时限流混入 quota_notice |
<!-- plugin-schema:end -->
