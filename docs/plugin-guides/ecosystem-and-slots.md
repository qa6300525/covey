# 生态能力映射与扩槽门槛指南

除模型网关与消息渠道外，绝大多数工具、数据源、独立 Agent 与后台巡检都可以直接复用 Covey 现有的标准能力槽，无需改动核心代码。本指南按场景给出落地模式，并写清何时应该扩展核心新槽位。

## 技能与提示词工具

- **对应槽位**：`contributes.declarative`（`skills`、`prompts`），模板 `tool`，`runtime: null`。
- **适用场景**：封装本机命令、外部 CLI 工具、多步运维流程或团队常用工作流提示词，不需要后台常驻进程。
- **工程要点**：
  - 每个技能在 `skills/<name>/SKILL.md` 顶部提供 YAML frontmatter 的 `name` 与 `description`，单条描述不超过 `description_bytes_max`（上限 1024 B），单插件全部技能总描述建议控制在 8192 B 以内（校验规则 `V02` 自动解析单行与多行 `|`/`>` YAML 块）。
  - 通过 `scopes` 明确技能可见范围（普通话题默认 `["topic"]`，管家与专项负责人协调轮不会注入普通插件技能）。
  - 命令行脚本使用 `settings_check.command` 提供 `--check --json` 自检入口，方便在网页里一键诊断环境是否就绪。

## stdio MCP 工具集

- **对应槽位**：`contributes.mcp_servers`，可与 `tool` 模板组合使用，`runtime: null`。
- **适用场景**：需要把一组结构化只读查询或受控写动作直接暴露给各 Harness 调用。
- **工程要点**：
  - `command` 必须指向 `${plugin_dir}/...` 或 `${plugin_venv}/...` 内的具体可执行文件，静态禁止 `sh`、`bash`、`curl`、`wget`、`env` 等裸命令。
  - `args` 中引用 `${plugin_dir}/...` 文件时，校验规则 `V05` 会静态确认文件存在；`env_keys` 只能从宿主允许的 5 个 `COVEY_PLUGIN_*` 键中挑选。
  - 涉及外部副作用的工具必须配合 `permissions.write_confirmation`（`confirm_external` 或 `confirm_always`），且在受限只读轮会被宿主静态屏蔽注入。

## 连接器与外部数据源

- **对应槽位**：`contributes.connector`（可选叠加 `contributes.workbench` 的 `inbox_source` 或 `list_detail`），模板 `connector`。
- **适用场景**：对接邮件、Issue 跟踪、知识库、社区订阅或外部 SaaS 系统，提供状态探活、只读收件箱摘要、按需查询工具与受控写动作。
- **工程要点**：
  - 默认采用 `activation: "on_call"`，收到请求才启动子进程，闲置 600 秒自动回收释放内存。
  - `contributes.connector.capabilities` 从 `status`、`auth`、`inbox`、`read_tools`、`write_actions` 中如实声明；凡声明在 `read_tools` 里的工具名须在插件 RPC 分发中真实实现，凡声明 `connection_provider` 须同步登记在 `permissions.connections`（`V04` 强制核对）。

## ACP Agent 运行时

- **对应槽位**：`contributes.acp_agent`（可选叠加 `contributes.quota_source`），模板 `acp-agent`，`runtime: null`。
- **适用场景**：把独立 Coding Agent 运行时接入 Covey 对话体系，按轮拉起进程，结束后即回收。
- **工程要点**：
  - 入口脚本同时支持 `--stdio`（ACP JSON-RPC，畸形 JSON 返回 `-32700`、未知方法返回 `-32601`）、`--models --json`（输出模型列表）与 `--check --json`（连通性探活）。
  - 错误码严格按 ACP 语义区分：`-32000`（`auth_required`）**仅用于**真实登录/鉴权失败（HTTP 401/403、凭据缺失或过期）；限流（HTTP 429）、超时、断连与 5xx 服务端故障改用 `-32603` 或 `-32001`，也不要将瞬时限流正则混入 `quota_notice`，以便宿主自动重试（校验规则 `V11` 静态拦截 `-32000` 滥用）。
  - 交互提问支持通过 ACP `elicitation/create`（`mode: "form"`）直接转为飞书实时问题卡并回填答案，无需手动中断轮次。
  - `verified` 仅勾选已通过真实回归的模式（`read_only`、`consult`）；如需按配置传入环境变量，使用 `env_from_config` 声明白名单映射。

## 后台监控与主动告警

- **对应槽位**：`contributes.background_monitor` + `permissions.system_alerts: true`，模板 `background-monitor`，`runtime: python_venv`（`on_startup`）。
- **适用场景**：定时探活外部服务、监听行情阈值、智能家居告警或定期健康巡检。
- **工程要点**：
  - 双向并发 NDJSON：插件既是服务端（响应 `initialize`、`ping`、`settings.check`、`config.update`、`shutdown`），也是客户端（主动向宿主调用 `host.alert.send` / `host.alert.update` 并推送 `plugin.status` 通知）。
  - **未配置目标时保持静默待命**：首次安装还未填写巡检目标时，不发误报，仅上报 `plugin.status` 的 `ok` 摘要。
  - **原地更新防刷屏**：发送告警时提供稳定的 `alert_id` 与 `idempotency_key`（宿主按每分钟上限 6 条限频并去重），故障恢复时拿着返回的 `delivery_id` 调用 `host.alert.update`（`level: "resolved"`）原地把告警更新为已恢复，不再补发新消息。
  - 收到 `shutdown` 通知后立即唤醒后台等待循环，确保在 5 秒内以退出码 0 干净退出，不留孤儿进程。

## 设置子页与详情配置行

- **对应槽位**：`contributes.settings_pages` 与 `contributes.detail_rows`。
- **适用场景**：
  - **`contributes.detail_rows`**：无需写任何前端代码，从插件自身的 `configuration.properties` 中挑出 1 到 4 组高频叶子字段，让使用者在插件详情页直接原地修改。
  - **`contributes.settings_pages`**：适用于确实需要在网页设置左侧挂载独立配置子页的子进程插件（最多 4 页，图标从 24 个标准语义图标白名单中挑选，禁止 `html` / `iframe_url` / `order` / `pinned`）。页面通过 `workbench.view` / `workbench.action` 渲染声明式区块（`notice`、`fields`、`remote_list`、`managed_list`）；其中 `managed_list` 支持带 `text`/`select` 字段的添加表单、状态与安全外链展示及行内编辑/移除，提交返回 `refresh_gateways: true` 或 `refresh_plugin: true` 时自动热刷新网关目录。

## 何时扩展新能力槽

绝大多数生态需求都能由现有能力槽直接组合覆盖。只有同时满足以下 **4 条准入标准** 时，才在开源核心中新增能力槽：

1. **共性而非个案**：至少有 2 个不同产品或插件的真实需求，不为单一内部工具造专用钩子。
2. **宿主不可替代**：确实需要宿主统一管理生命周期、权限提权审批、工作台固定渲染槽位或跨进程受控资源（否则优先用 `declarative`、`mcp_servers` 或 `connector` 落地）。
3. **可静态校验、权限可人话预览**：每个新增字段都能纳入 `covey/core/plugin_manifest.py` 白名单、计入 `permissions_digest()` 算提权 diff，且能用一句大白话向普通使用者说明影响。
4. **四件套同步齐全**：新增能力槽必须同批交付 ① 协议解析与单测、② 运行 `python3 -B scripts/plugin_schema_doc.py --write` 刷新的 [协议速查](../plugin-protocol.md)、③ [总手册](../plugins.md) 选型表与对应实战指南小节及 `tests/golden/plugin_spec_map.json`、④ 脚手架模板（或明确免模板说明）与 `validate` / `--conformance` 机检规则。
