# 参与开发 Covey

欢迎提 Issue 和 Pull Request。下面是改代码前要知道的事。

## 开发环境

只需要 Python 3.10+，核心不依赖第三方包（飞书 SDK 是可选的，见 `pyproject.toml`）。检查工具用 `pip install pyflakes`。

## 先读哪里

- [AGENTS.md](AGENTS.md)：代码地图和“最容易改坏的规则”，改动前先读相关几条。
- [架构与开发说明](docs/architecture.md)：分层、任务生命周期、锁、状态和投递。
- [测试与验收](docs/testing.md)：怎么挑测试。

## 测试

开发中只跑改动影响的测试，阶段结束跑一次全量：

```bash
python3 -B scripts/test_map.py run --why "改了什么" [改动的路径…]   # 按改动选测试模块
python3 -B scripts/test_map.py run --why "阶段收尾" --full          # 全量
```

- 加了、移动或改名了测试，测试地图就过期：运行 `python3 -B scripts/test_map.py build --why "..."`（需要 Python 3.12）并把 `tests/test_map.json` 一起提交。
- 新测试应当在改动前的代码上失败：`scripts/test_map.py prove --base <提交>`。
- 测试不调模型、不发飞书、不需要 `lark-cli`。临时文件放 `/dev/shm`（没有就用 `--test-tmpdir DIR`）。
- 改了卡片或交互：单元测试证明不了飞书客户端里的点击，要在真实客户端里验收；卡片 JSON 变了，`tests/golden/cards.json`（提交包为 `tests/golden/cards.json.xz`）会有 diff，按[测试与验收](docs/testing.md)处理。

## 静态检查和隐私检查

```bash
python3 -m pyflakes covey bin tests scripts
bash -n install scripts/*.sh web/scripts/*.sh web/deploy/selfhost/build.sh
python3 scripts/privacy_check.py
python3 scripts/check_doc_links.py
python3 -B scripts/plugin_schema_doc.py --check
```

改了 `web/` 下的代码时，还需在 `web/` 目录跑 `npm run lint`、全部 `test:*`、`node scripts/gen-look.mjs --check`、`npm run check:deploy`、`npm run build:hosted` 与 `npm run build:selfhost`（见 [web/README.md](web/README.md)）。

`scripts/privacy_check.py` 扫描要公开的文件里的个人和公司信息（飞书 id、内网 IP、真实邮箱、令牌形状、个人路径）。示例和测试里的 id、路径、邮箱请用一看就是假的值（`ou_fake`、`/absolute/...`、`user@example.com`）。部署自己的内部名词清单放在仓库外，用环境变量 `COVEY_PRIVACY_DENYLIST` 指向它。

## 插件与扩展

绝大多数业务和生态能力（工具技能、MCP、模型网关、额度源、消息渠道、连接器、ACP Agent、后台监控、工作台页面）都应优先做成独立自包含的 v1 插件，开发入口与选型决策树见 [docs/plugins.md](docs/plugins.md)，协议细节见 [docs/plugin-protocol.md](docs/plugin-protocol.md)。

只有必须在服务启动前介入的部署底座能力（如开机托管、租户参数或旧扩展退役接管）才放进传统 `extensions/<包名>/` 扩展：核心不按名字引用扩展，扩展通过 `manifest.py` 把数据并进核心的表，没配置时不起后台循环、不加入口、不改已有行为，规则见 [架构](docs/architecture.md#扩展)。需要扩展的测试用 `tests/support` 里的 `requires_extension`，扩展没启用时跳过。

## 插件协议与规范同步（遇缺先升槽补规）

1. **新能力先查决策树**：写新插件前先读 [docs/plugins.md](docs/plugins.md) 的选型决策树与 [docs/plugin-protocol.md](docs/plugin-protocol.md)；现有能力槽能覆盖的，直接用 `python3 -B bin/covey_plugins.py new <id> --template <模板>` 起步。
2. **遇规范缺口先升槽补规，不塞变通补丁**：若现有能力槽、协议字段或模板装不下新需求，满足 [docs/plugin-guides/ecosystem-and-slots.md](docs/plugin-guides/ecosystem-and-slots.md) 的扩槽四门槛时，先改开源核心扩槽；否则用 `declarative` 技能、`mcp_servers` 或 `connector` 落地，不往核心塞单点特判。
3. **改协议必须四件套同批提交**：凡改动 `covey/core/plugin_manifest.py`、`covey/core/plugin_schema.py`、`covey/core/plugin_rpc.py`、`covey/service/plugin_dev.py` 或宿主 RPC 方法，必须在同一批完成：① 代码与测试；② 运行 `python3 -B scripts/plugin_schema_doc.py --write` 刷新 `docs/plugin-protocol.md`；③ 更新 `docs/plugins.md` 选型表、对应 `docs/plugin-guides/` 实战节与 `tests/golden/plugin_spec_map.json`；④ 补齐脚手架模板或 `validate` / `--conformance` 校验规则。缺任意一项 `test_structure` 的 `PluginSpecSyncTest` 会直接拦截。
4. **共性坑必须升级进机检**：审查或排查发现跨插件共性问题时，优先改脚手架模板或往 `covey/service/plugin_dev.py` 加一条 `validate` / `--conformance` 规则，不要只在文档里补一句口头提醒。

## 约定

- 有写权限的协作者也不直接推 `main`：推自己的分支、向 `main` 开 PR，CI 全过且仓库管理员批准后才能合并；批准后再推新提交要重新批准。`main` 有规则集，只有仓库管理员能直接推，谁都不能强推或删除。
- 凭据、令牌、账号、open_id、群 ID、主机名不进仓库、文档、测试和提交说明。个人环境靠配置文件或 `COVEY_*` 环境变量传入。
- 新读环境变量或加命令行参数，要在 `docs/configuration.md` 的“环境变量与选项一览”加一行。
- 改公共核心（锁、记录与状态、调度、投递、服务管理）时，开关关着的行为要和原来一样，并跑全量。
- 提交信息用英文，写清改了什么、为什么。
