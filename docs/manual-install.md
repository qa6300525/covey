# 手工安装

新装用 `./install`（见[安装](install.md)），不用看本文。本文写给要手工控制每一步的人：每一步用哪条命令、怎么确定 owner 并启动、装好后怎么验收。飞书应用要有什么、怎么手动配见[飞书应用配置](feishu-app.md)。

`./install`（[安装](install.md)）把下面几步连起来做。原来串起这几步的旧安装脚本 `scripts/setup_harness_bridge.sh` 在 `0.2.0` 之后删掉了；最后一步注册服务的 `scripts/bootstrap_harness_bridge.sh` 照常在用（`./install` 和 `deploy_bridge.sh` 也调它）。

## 安装前的几步

给机器人用一个单独命名的 lark-cli profile（下例为 `my-bot`）。下面这些不安装 Harness 或扩展的运行环境，不开通模型账号，也不注册开机自启：

- 确认 Bash、Python 和 `rsync` 都在，要用的 Harness 的命令（`codex`、`claude` 等）在 PATH 里；
- `./scripts/install_skills.sh`：把本仓库 `skills/` 下的每个 Skill 同步到 `${CODEX_HOME:-~/.codex}/skills` 和 `${CLAUDE_HOME:-~/.claude}/skills`，同名目录整个替换；
- 缺少 `lark-cli` 时 `npm install -g @larksuite/cli`；
- profile 不存在时用 `lark-cli config init --new` 创建应用配置，再 `lark-cli --profile my-bot auth login`，最后 `auth status --verify` 确认；
- `python3 -B bin/covey_app_setup.py check --profile my-bot` 检查飞书应用缺不缺 Bridge 要用的权限、事件、回调和菜单；缺了用 `apply`：在终端画一个二维码，用飞书手机端扫码登录开发者后台，浏览器补上并发布新版本，再回读核对（第一次先在数据根装浏览器环境，约 200 MB）。

按终端给出的浏览器链接完成应用创建和用户授权。已有 profile 会复用；不要拿正在被别的服务使用的应用来装。需要手工创建时：

```bash
lark-cli config init --new --name my-bot --brand feishu --lang zh
lark-cli --profile my-bot auth login --domain im,docs,drive,contact
```

已有应用要录入 App Secret 时，用 lark-cli 从标准输入读入的方式（见 `lark-cli config init --help`）。授权提示要求应用先发布时，先完成下一节再重新运行。

## 配置飞书应用

一般不用自己做：`./install` 在 lark-cli 登录后检查应用，缺的权限、事件、回调和菜单扫码后由浏览器补上并发布（`bin/covey_app_setup.py`，手工装时就是上面的 `check`、`apply`）；升级后 Bridge 自己再查，缺了在私聊发「飞书应用待补」卡。应用要有什么、自动补齐怎么做、它做不了时怎么在开发者后台手工配，见[飞书应用配置](feishu-app.md)。

## 启动机器人

应用已发布、`lark-cli --profile my-bot auth status --verify` 通过后再启动。

**1. 设置数据根。** 指向持久存储，并在之后注册服务的同一个终端里保持设置（它也会写进服务清单）：

```bash
export COVEY_DATA_HOME=/absolute/harness-bridge-data
```

不设置时默认是仓库同级的 `<仓库目录名>-data`，会随代码所在目录变化，所以建议总是显式设置。目录结构见[数据目录](operations.md#数据目录)。

**2. 确定 owner。** 依次取：`--owner` 指定的 open_id；状态目录 `bot-identity.json` 里已绑定的 owner（与 `--owner` 冲突时拒绝启动）；profile 已验证登录的用户。profile 只有机器人身份、又不知道自己的 open_id 时，生成一次性配对口令：

```bash
APP_ID=cli_xxx
STATE_DIR="$(python3 -B bin/covey_paths.py "harness-$APP_ID")"
python3 -B bin/covey_pairing.py --state-dir "$STATE_DIR" --app-id "$APP_ID"
```

把输出里的 `pairing_file` 用 `--pairing-file` 传给下一步的注册命令，机器人起来后在与它的单聊里发送 `message` 的内容（形如 `/pair ...`）。机器人回复“已绑定你的身份。发送任务后，在该消息下选择模型、推理强度和工作区。”即绑定成功，口令文件随之删除。口令 24 小时内有效；绑定前机器人不处理任何消息和卡片；已有 owner 时不能生成口令，也不能用口令替换 owner。不要把口令发到群聊。

**3. 启动。** 注册并启动机器人（`--owner OPEN_ID` 或 `--pairing-file FILE` 见上一步）：

```bash
./scripts/bootstrap_harness_bridge.sh --profile my-bot --app-id "$APP_ID" --workdir /absolute/workspace \
  --harness-config "$COVEY_DATA_HOME/harnesses.json"
```

`--harness-config` 可选，各 Harness 可用的参数见[配置 Harness 参数](harnesses.md#配置-harness-参数)，Codex 的执行权限见[执行权限](harnesses.md#执行权限)。服务只记录这个文件的路径、每次启动时读取，所以文件放在持久位置；里面不放凭据。例如 扩展 Harness 环境不在默认位置时：

```json
{"harnesses": {"claude": {"args": ["--claude-cmd", "/absolute/bin/claude"]}}}
```

`scripts/bootstrap_harness_bridge.sh` 把机器人注册为托管服务（清单在 `$COVEY_DATA_HOME/bridge-services/`，状态目录默认 `$COVEY_DATA_HOME/harness-<APP_ID>/`），需要时拉起 Manager，打印服务状态。服务清单记录的是这次运行的脚本所在目录，之后在这个检出里 `git pull` 会改变下次启动的代码；长期使用建议换成固定的 release 目录，见[升级与回滚](deploy.md#升级与回滚)。

**4. 确认就绪。**

```bash
STATE_DIR="$COVEY_DATA_HOME/harness-$APP_ID"
python3 -B bin/covey_service.py status --state-dir "$STATE_DIR"
python3 -B bin/covey_doctor.py --root "$COVEY_DATA_HOME/bridge-services" --runtime-only --json
grep 'ready event_key=' "$STATE_DIR/bridge.log" | tail -n 2
```

三项都满足才算就绪：

- `covey_service.py status` 输出 `"alive": true`，`status.health.status` 为 `ready`；
- `covey_doctor.py --runtime-only` 退出码为 0，这个服务的 `status` 为 `ready`，`events.owned_required_consumers` 为 `true`；
- 最近一次启动后，`bridge.log` 里有 `ready event_key=im.message.receive_v1` 和 `ready event_key=card.action.trigger` 两行；开了菜单订阅还有 `ready event_key=application.bot.menu_v6`。

报告里的 `model_access: not_probed` 表示还没验证过模型请求，由首次验收确认。没注册开机自启的机器重启后机器人不会自动恢复，开机自启要单独注册，见[开机恢复](operations.md#开机恢复)。

## 首次验收

在飞书里依次完成下面五步，全部通过才算安装完成。本地测试不能代替飞书客户端里的点击和回调。卡片和按钮的完整用法见[使用指南](usage.md)。

1. 在与机器人的单聊发送“只告诉我当前工作目录，不修改文件”。消息下出现启动卡；选模型和思考预算，点“开始任务”。核对答案里的目录与主目录（`--workdir`）一致。
2. 在同一话题追问“我刚才问了什么”，确认延续了上下文；再在主聊天另发一条消息，确认它开了一个独立的新话题。
3. 发送“等待 30 秒后报告当前目录，不修改文件”，执行中点任务卡上的“停止”。核对这个任务停下，其他话题不受影响。
4. 对支持原生问答的 Harness（见[支持的 Harness](harnesses.md#支持的-harness)），发送“先问我希望使用中文还是英文，收到回答再继续”。提交回答后，卡片显示明确的状态，任务继续执行。
5. 对每个要用的 Harness 各做一次第 1 步，确认启动卡里它们的模型都能真实调用。

## 安装常见问题

| 现象 | 优先核对 |
| --- | --- |
| 启动卡里一个 Harness 都没有 | CLI 是否在服务的 PATH 里；扩展的运行环境是否通过它自己的检查（见扩展 README） |
| 找不到 `lark-cli`，或装完仍找不到 | Node/npm 是否可用、npm 全局安装目录是否在 PATH 里；不要因为命令找不到就反复创建应用 |
| `lark-cli auth status --verify` 不通过 | `lark-cli --profile <名字> auth login` 重新完成浏览器授权 |
| `only non-secret proxy URLs without credentials can be persisted` | 代理 URL 带了用户名或密码，不能写进服务清单；换不带凭据的代理再注册 |
| `--check-runtime` 输出 `"ok": false` | 按 `error` 对照扩展自己的 README 里的检查项 |
| 发消息后没有启动卡 | 两行 `ready event_key=...` 是否都在；订阅、权限、发布是否都在同一个应用上；发消息的人是不是 owner |
| 同事发消息没有回复 | 机器人只服务 owner，给同事部署独立的机器人 |
| 启动卡里缺少某个 Harness 的模型 | 这个 Harness 是否在服务的 PATH 里、是否已用同一系统账号登录；看状态目录 `bridge.log` 里的 `launch catalog unavailable` 日志 |

服务起不来、点按钮没反应、模型调用报权限错误等运行期问题见[排障](troubleshooting.md)。反馈问题时提供 Harness 名称、任务编号、发生时间和脱敏后的错误，不要贴 App Secret 或访问令牌。
