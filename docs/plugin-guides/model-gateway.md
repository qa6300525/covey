# 模型网关与额度源接入指南

本指南说明如何把新的大模型网关、协议中继和额度查询做成标准 Covey v1 插件。起步可直接执行：

```bash
python3 -B bin/covey_plugins.py new acme-gateway --template model-gateway --name "Acme 网关"
```

字段与上限速查见 [Covey v1 插件协议速查](../plugin-protocol.md)。

## 三种网关接入形态

一个插件可以在 `contributes.model_gateways` 数组中声明 1 到 8 条网关，全部运行在 `runtime: null`（无常驻后台进程）下。按上游特点选最轻的形态：

1. **静态多租户网关（最轻，零适配器脚本）**
   - 适合固定 HTTPS 接口、按不同请求头区分租户或套餐的网关。
   - 在 `contributes.model_gateways` 列出多条 `mode: "gateway"` 条目，声明 `prefix`（如 `acme/`）、`base_url`、`harnesses`、`protocols`（`anthropic-messages`、`openai-responses`、`genai`）、`headers` 及密钥来源（`secret_key`、`key_env` 或 `key_file`）。
   - 密钥优先走 `secrets` + `secret_key`（由宿主加密保存），仅在需要兼容老文件或环境变量时补充 `key_file` / `key_env`。
2. **短命令动态适配网关（`adapter`）**
   - 适合需要按协议切分端点、动态发现模型目录，或每次请求前确认本地辅助服务就绪的网关。
   - **为什么必须是短命令而不是常驻 RPC**：每轮对话任务运行在独立的短命任务进程中，任务进程不持有常驻的 `PluginSupervisor`。因此 `model_gateways[].adapter` 必须是无状态受控短命令（如 `src/adapter.py`），直接由核心按需调用。
   - 声明 `ready_files`（支持 `${data_home}/...` 与 `${plugin_config}`）：热路径先 `stat` 这些路径，都不存在时直接判为未就绪，完全避免无意义地拉起子进程。
   - 三个子命令契约：
     - `resolve --protocol <anthropic-messages|openai-responses|genai>`：返回 `{"ready", "base_url", "protocol_urls", "headers", "token_file", "token_env", "token", "error"}`。**优先返回 `token_file` 或 `token_env`**，让核心在发请求时自行以 `O_NOFOLLOW` 惰性读取，长期密钥绝不经子进程标准输出打印；`token` 字段只用于按次签发的短期令牌。
     - `ensure-ready`：返回 `{"ok": true|false, "error": "..."}`，在拉取模型目录或每轮开始前确认本地条件就绪。
     - `discover`：返回 `{"rows": [{"id": "...", "upstream_id": "...", "name": "..."}]}`。对外展示名与上游真实模型 ID 不同时填写 `upstream_id`，核心会自动完成模型 ID 的剥离与还原。
       - **出错分两种**：上游不认密钥时以退出码 `3` 退出，启动卡不再列这个网关；超时、崩溃、别的非零退出码或没给出 `rows`，都按一时故障处理，沿用上次读到的目录，并在网关的 `relay.log` 记一行。当前确实没有模型就返回 `{"rows": []}`，这个网关会从启动卡上隐藏。
       - **思考档位**：每行用 `supported_reasoning_levels` 写实测过的档位。写空数组 `[]` 表示这是不带思考的普通模型：启动卡不给它档位，协议桥转发时也不带 `reasoning` 参数；整个字段不写时，各 Harness 照旧给标准档位。
   - **运行环境**：适配器在插件版本目录里运行，宿主总会注入 `COVEY_PLUGIN_DATA_DIR`（插件自己的数据目录，不存在时自动建好、仅本人可读写）和 `COVEY_DATA_HOME`。后台探活结果可以写进 `COVEY_PLUGIN_DATA_DIR`，`discover` 直接读缓存秒回，不必每次现查上游。
   - **探活完立即刷新启动卡**：带常驻进程的网关插件在后台探活或目录有变化后，发一条 `gateways.dirty` 通知（不带参数也行）。宿主会马上清掉这个插件缓存的 `resolve` 结果并重读网关目录与启动卡，不用等 5 分钟一次的定时刷新；同一插件 5 秒内多条通知合并成一次，可以每测完一个模型就发。
3. **声明式回合协议中继（`mode: "turn_relay"`）**
   - 适合仅针对 Claude Code 在本机环回地址做 Anthropic 协议归一化的中继场景（每个插件最多声明 1 条）。
   - 固定声明 `harnesses: ["claude"]`、`auth_mode: "passthrough"`，可按需开启 `normalize_anthropic: true`、`retry_429: false` 与受控 `turn_env`（最多 8 项，禁止覆盖 `COVEY_*`、`LARK_BRIDGE_*`、`ANTHROPIC_*` 及宿主保护变量）。
   - 必须提供 `activate_when` 门禁（`config_files`、`wrapper_gateway_status` 或 `prefix` 至少一项）：未命中任何信号时零介入，不干扰用户默认官方账号。

## 密钥、配置与老文件兼容

1. **域名白名单校验**：每条网关声明的 `base_url`（以及 `protocols` 映射里的自定义地址）主机名都必须登记在 `permissions.network_hosts`，否则 `covey-plugin.json` 解析直接报错。
2. **改地址自动清密钥**：在 `configuration.properties.endpoint` 上配置 `"clears_secrets": ["api_key"]`，用户修改网关地址时宿主会自动清除旧地址对应的密封密钥，防止密钥发错目标。
3. **配置字段按书写顺序展示**：宿主保留 `configuration.properties` 的原始声明顺序，请把最常用的地址、套餐或开关排在前面，把低频参数靠后放。
4. **密钥文件权限与老路径兼容**：若适配器需要读取本机已有密钥文件，务必先校验文件归属当前用户且权限为 `0600`，不要放宽权限或复制到明文配置里。

## 额度探针与静默退避

需要把网关或套餐剩余额度展示在网页「账号与额度」页时，在同一插件里叠加 `contributes.quota_source`（如 `src/quota.py`）：

1. **未配置时返回 `absent`**：尚未填写密钥、或上游暂不支持额度接口（如首次遇到 404）时，输出 `{"status": "absent"}` 并退出码 0。宿主会把该来源按 6 小时静默退避，不在额度页画空白行；用户一旦保存新配置或新密钥，宿主会立刻唤醒重新探测。
2. **正常快照格式**：返回 `schema: 1` 对象（`{"schema": 1, "status": "ok", "pools": [...]}`），每个窗口给出 `kind` 和 `used`（0 到 1 的小数；读不到写 `null`，不要填 `0` 冒充满额）或 `remaining_pct`（0 到 100）。
3. **异常诚实上报**：网络超时或鉴权失效时返回 `{"status": "error", "error": "简短中文原因"}`（或非零退出码），不要在退出码 0 时伪造空数据。
4. **关联 Claude 额度池**：若该来源对应 Claude 账号池，声明 `claude_pool: true`，对话触发限额提醒与恢复提示会自动关联该额度快照。
5. **HTTP 客户端安全底线**：请求上游额度接口时默认不跟随 HTTP 3xx 自动重定向（防止密钥头随 302 跳转泄露），并严格限制读取响应体大小与超时时间。

## 防穿透与真机验收清单

开发完模型网关插件后，按下面 4 项逐一确认：

1. **隔离自检全绿**：执行 `validate`、`test` 与 `test --conformance`，确认 `src/adapter.py` 与 `src/quota.py` 在 `python -B -I` 下全部子命令（含 `absent` 分支）通过且不泄密。
2. **停用防穿透**：停用插件后，尝试使用带该网关 `prefix` 的模型发起任务，确认核心直接拦截并给出清晰提示，绝不把带前缀的模型名透传给官方默认账号。
3. **热启用无需重启**：重新启用或修改插件配置后，确认模型目录与额度面板在下一次查询自动刷新，无需重启主服务。
4. **权限与隐私零告警**：确认 `permissions.network_hosts` 仅列真实需要的上游域名，源码和测试里只出现 `api.example.invalid` 等占位地址。
