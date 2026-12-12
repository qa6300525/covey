# scripts/

这里的脚本分两类。除特别说明外，都在仓库根目录运行。

## 使用者用

装机、升级和日常运维会用到的。

| 文件 | 用途 |
| --- | --- |
| `bootstrap_harness_bridge.sh` | 把服务注册到本机的服务管理器并启动；`./install` 和 `deploy_bridge.sh` 最后一步都调它（[运维](../docs/operations.md)） |
| `browser_live_check.py` | 网页签两档（直连实时通道、看进度）和请人接手提醒的真浏览器整套验证，临时数据根里跑完写 JSON；`page` 给正在跑的常驻浏览器起最简验证页（`browser_live_page.html`）手动试（[常驻浏览器](../docs/browser.md#网页签)） |
| `install_console_browser.sh` | 装 Covey 自动补齐飞书应用要用的无头浏览器：数据根下的 Python 虚拟环境加 Playwright 和 Chromium，并真启动一次验证（[飞书应用](../docs/feishu-app.md)） |
| `install_skills.sh` | 把 `skills/` 同步到 Codex 和 Claude Code 的 Skills 目录；`./install --skills` 也做这件事 |
| `upgrade.sh` | 日常升级：把 `./install` 装的机器人换到上游的新提交，替 `deploy_bridge.sh` 做前后几步（[部署](../docs/deploy.md)） |

## 维护者用

开发、测试、发版和排障用的。

| 文件 | 用途 |
| --- | --- |
| `test_map.py` | 按改动选测试并运行；`run --full` 跑全量，`build` 重建测试地图（[测试与验收](../docs/testing.md)） |
| `test_host.py` | 测试运行器共用的机器资源：按容器 CPU 配额定并发、`/dev/shm` 上的测试编译缓存和全机测试槽，`test_map.py` 和扩展的 `dev/ext_tests.py` 都用（[测试与验收](../docs/testing.md)） |
| `land.py` | 批量合入：同一台机器上并行的话题交卷，它攒批、整批跑一次全量、绿了快进推 `main`，红了二分打回（[批量合入](../docs/testing.md#批量合入)） |
| `ci_retry_modules.py` | 全量失败后，从测试台账读出要重跑一遍的失败测试模块（CI 用） |
| `golden_trace.py` | 记录测试让 Bridge 做了什么并比较两次记录，用来确认“不改行为”的改动真没改 |
| `formal_check.py` | 检查 `formal/` 的 Lean 模型：编译证明、公理审计和穷举预期、导出的对拍用例和 `tests/golden/formal/` 是否一致；`--write` 改了模型后重导用例（要装 Lean，[formal/README.md](../formal/README.md)） |
| `cross_release.py` | 让两个 release 的 Bridge 和任务进程通过 `runs/<任务键>/` 对话，检查跨版本兼容 |
| `compat_report.py` | 用线上数据判断标了 `# compat(...)` 的兼容代码能不能删 |
| `check_shim_compat.py` | 检查 `covey/core/device_shim.py` 只用标准库、能在 Python 3.9 上跑 |
| `check_doc_links.py` | 检查 Markdown 里的相对链接和锚点是否有效 |
| `code_map.py` | 从各模块的 docstring 生成模块表 `docs/code-map.md`；`--check` 只检查 |
| `code_taste_check.py` | 增量代码品味静态检查（支持 `--base`、`--staged`、`--strict` 与指定路径），被 `land.py` 与 `test_structure` 复用 |
| `move_modules.py` | 搬移 `covey/app/` 下模块到子包并同步改写引用；`check` 检查旧路径残留 |
| `pack_plugin.py` | 将 Covey v1 插件目录打包为可复现 `.tar.gz`（排除根 `tests/` 与 `market-meta.json`）、生成并回环校验 `covey-plugins.json` 静态市场索引（[插件开发](../docs/plugins.md)） |
| `plugin_schema_doc.py` | 从核心源码常量与 RPC 方法表自动生成 `docs/plugin-protocol.md` 协议参考区；`--check` 校验零漂移（[协议速查](../docs/plugin-protocol.md)） |
| `prompt_eval.py` | 提示词和它周围代码检查的离线对比评测：25 例（`tests/golden/prompt_eval.jsonl`）不调模型跑这一版，`--base <提交>` 并排跑另一版，看修好了什么、有没有退化（[测试与验收](../docs/testing.md#提示词的预算和离线评测)） |
| `privacy_check.py` | 隐私检查：扫要公开的文件里的个人、公司信息，有命中就退出码 1 |
| `release.py` | 切正式语义化版本（更新 `pyproject.toml`、`CHANGELOG.md` 并打注释 tag；支持 `--dry-run` / `--apply`） |
| `reply_taste_stats.py` | 只读统计回复文案风格基线与趋势（按时间窗扫描状态目录，支持 `--json`） |
| `scan_invariants.py` | 对 Covey 状态目录做只读架构不变量巡检，不持写锁、不改文件、不打印凭据与正文 |
| `cardkit_check.py` | 把卡片 JSON 用机器人身份在 CardKit 建一遍（不发到任何聊天），检查它能不能被接受 |
| `card_sketches.py` | 用当前代码的卡片重画 README 和文档里的卡片示意图 |
| `ui_samples.py` | 改外观前的样张：从卡片金样取现在的样子，照 Bridge 的读法查几版样张、画出用户会收到的问题卡（[UI 规范 · 改外观先选样张](../docs/ui.md#12-改外观先选样张)） |
| `web_shots.py` | 用演示数据起一个自托管网页，用无头 Chromium 重拍 README 里的网页截图 |
| `export_look.py` | 把 `covey/core/look.py` 导出成网页读的 `look.json` |
| `bridge_timing.py` | 从 Bridge 的毫秒计时日志看各条流程的时间花在哪 |
| `question_stats.py` | 按时间窗统计问题卡、选推荐率和类别，比较改提问规则前后（[运维](../docs/operations.md#问题卡问得多不多)） |
| `owner_metrics.py` | 按时间窗算一次收下率、改主意比例和主动问进度，比较话题优先前后（[运维](../docs/operations.md#用户那头的三个数)） |
| `memory_migrate.py` | 记忆迁移：预演、立刻迁一次、各范围条数（[运维](../docs/operations.md#记忆的存储与迁移)） |
| `track_route_eval.py` | 用带标注的语料评估消息路由的准确度 |
| `assemble_release.py` | 把核心检出和若干扩展检出拼成一个 release 目录 |
| `precompile_release.py` | 给 release 目录写好 `.pyc`，服务启动时不用再编译 |
| `deploy_bridge.sh` | 从 git 检出部署：检查、拼 release、切换（[部署新版本](../docs/deploy.md#部署新版本)） |
| `concepts.py` | 核对核心的概念（环境变量、命令行参数、按钮 kind、Bridge 工具、Harness、模型来源、名词）和 `tests/golden/concepts.json` 的清单；`--check` 不一致退出 1，`--write` 对齐清单（[概念清单](../AGENTS.md#概念清单)） |
| `lock_root_switch.py` | 一条命令切换（或切回）服务的锁目录 `COVEY_LOCK_ROOT`：停服、排空、改清单、换 Manager、启动、验证（[切换锁目录](../docs/runtime-locks.md#切换锁目录)） |
| `memory_eval.py` | 查记忆的离线测评：拿一组带标注的查询照话题查记忆的方式跑，算命中率，阈值就是照它定的 |
| `brand_svgs.py` | 重画仓库门面的 SVG（`docs/media/brand/` 的标志、横幅、流程图），不手改这些 SVG |
| `brand_assets.py` | 用 `brand_svgs.py` 的 SVG 和卡片示意图重画分享封面 PNG 和流程动图 GIF（要 Playwright 或 Pillow） |
| `brand_icons.py` | 画 Covey 的鹌鹑标志、网页和主屏幕图标、管家头像（SVG，`--png` 再渲 PNG）；`--check` 只核对仓库里的 SVG |
| `codex_sync.py` | 同步本机与远端 Codex 配置与凭证的辅助脚本 |
