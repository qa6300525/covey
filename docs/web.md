# 网页工作台

网页工作台是 Covey 的一个配套网页应用：私聊里的专项、话题、每一轮和等你回答的问题都在网页上看得到，也能在网页上说话、答题、停话题、开新话题、改设置。网页是主工作台，飞书管提醒和快速回复；两边读写的是同一份记录。

前半篇给使用者（是什么、怎么开、网页上能做什么），后半篇是数据契约，给写网页前端的人。

## 怎么打开

默认关，飞书里的功能不靠它。网页的源码在仓库的 `web/`，有三种用法：

- **一键部署到飞书的全栈应用平台**：飞书企业开通了能建全栈应用的平台时用，网址、https 和飞书登录都由平台提供。一条命令建应用、建表、发布，并写好下面的 `web.json`；命令、步骤和出错处理见 [web/README.md 的「部署」](../web/README.md#部署)。
- **自托管**：没有这样的平台，或想让数据只留在自己机器上时用。网页是本机的一个 Node 进程，由 Manager 拉起；装机时加 `./install --web`（公网直连加 `./install --web-public ADDR`，见[安装](install.md#网页工作台可选)），或照下面的[自托管](#自托管本机上跑网页默认关)手动装。
- **自己写网页应用**：按下文的[数据契约](#数据契约)，另写一个实现 `/sync/upsert`、`/sync/inbox` 等接口的网页应用，每个主人一份，不和别人共用。

前两种由部署脚本或安装器写好配置，只需照所在小节设开关。自己写的网页应用，要准备：

- **接口地址和密钥**：网页应用开放接口的根地址（形如 `https://<域名>/app/<应用 id>/openapi`）和调用它的密钥。
- **这台机器能访问那个地址**：Covey 不对外开端口，只主动去请求网页应用，所以机器上要能连上它（需要代理时和模型一样设在服务清单里）。
- **脱敏词表的原词会进网页应用的库**：这是有意的取舍，为的是能在网页设置页上批量编辑词表（替身词不推；飞书卡上只显示首字和字数），所以网页应用要部署在只有你能访问的地方，做不到就别开网页工作台。

步骤（一键部署和自托管已经做完第 1 步，从第 2 步开始）：

1. 把密钥写进一个只有你能读的文件，再在数据根里写一个 JSON（路径随意，例如 `/absolute/path/to/web.json`）：

   ```json
   {
     "base_url": "https://<域名>/app/<应用 id>/openapi",
     "key_file": "/absolute/path/to/web-openapi.key",
     "push_seconds": 1,
     "poll_seconds": 1
   }
   ```

   - `base_url` 不带末尾斜杠；`key_file` 是存密钥的文件，建议权限 600。
   - 密钥只从 `key_file` 读，不进日志、记录和报告；换了密钥文件，10 秒内自动读到。
   - `push_seconds` 默认 1，`poll_seconds` 默认 0.5。文件缺了或写错，只记一行失败、退避重试。
   - 可选 `page_url`：你在浏览器里打开网页工作台的地址（`https://` 开头，例如 `https://<域名>/app/<应用 id>`）。写了它，菜单「看板」、置顶的「手上的事」和早晚汇总最后一行多一个「打开网页」；不写就没有，卡片和原来一样。
2. 服务清单里设 `COVEY_WEB=1` 和 `COVEY_WEB_CONFIG=<上面那个文件>`，重新注册服务（见[配置 · 改开关三步](configuration.md#改开关三步)）。
3. **确认连上了**：一两分钟内网页上出现你私聊里最近的话题，“最后同步”的时间在走；在网页上对一个话题说一句，飞书的话题里出现这一轮。`bridge.log` 里没有 `web sync … failed`。
4. 关掉：设 `COVEY_WEB=0` 重新注册。网页上已有的内容留着，只是不再更新。

开着时 Bridge 里多三条后台线程：`web-push`（快看：推在跑、等你、刚结束的话题）、`web-pass`（全量：一轮轮补读其余话题）和 `web-inbox`（取网页上的操作并执行）；没开时没有线程、没有请求，行为和没有这个功能时一样。

### 自托管（本机上跑网页，默认关）

不想依赖外面的网页应用时，网页也可以跑在同一台机器上：Manager 拉起一个只监听 `127.0.0.1` 的 Node 进程，Covey 通过回环地址（`http://127.0.0.1:端口/openapi`）和它说话。构建产物和部署说明在 `web/deploy/selfhost/README.md`。Covey 一侧：

1. 构建网页：`bash web/deploy/selfhost/build.sh /absolute/path/to/covey-web`（把 `web/` 拷到那个目录、`npm ci`、构建，打印 `dist-selfhost` 的路径；详见 `web/deploy/selfhost/README.md`）。
2. 备好密钥和配置：`python3 -B -m covey.service.web_selfhost --dir /absolute/path/to/covey-web/dist-selfhost`（可加 `--port`、`--data-root`、`--page-url`）。它在数据根的 `web/` 下生成开放接口密钥文件（权限 600，已存在不覆盖）和 `web.json`（`base_url` 为 `http://127.0.0.1:18650/openapi`，`page_url` 默认 `http://127.0.0.1:18650/`：飞书卡片「打开网页」打开的地址；从别的设备访问时用 `--page-url` 换成那边能打开的地址，已有的 `page_url` 不给参数时保留），并打印要设的开关。
3. 服务清单里设打印出来的 `COVEY_WEB=1`、`COVEY_WEB_CONFIG`、`COVEY_WEB_SELFHOST=1`、`COVEY_WEB_SELFHOST_DIR`（端口不是默认的再设 `COVEY_WEB_SELFHOST_PORT`），重新注册服务。
4. Manager 之后拉起 `node <COVEY_WEB_SELFHOST_DIR>/server/selfhost/main.js`（`node` 按服务清单的 `PATH` 找），环境变量 `COVEY_WEB_HOST=127.0.0.1`、`COVEY_WEB_PORT`、`COVEY_WEB_DB_DIR=<数据根>/web/db`、`COVEY_WEB_KEY_FILE=<数据根>/web/web-openapi.key`；挂了按服务的退避（5 秒到 5 分钟）重启，Manager 退出时整组回收（Manager 被强杀时，网页进程发现父进程不在了几秒内自己退出，不占着端口），日志在 `<数据根>/web/logs/selfhost.log`（超过 10 MB 轮转）。机器上要有 `node`，找不到只在 `manager.log` 记一次、之后照退避重试。

`base_url` 只接受 `https://`，唯一的例外是本机回环的 `http://127.0.0.1`、`http://localhost`、`http://[::1]`（可带端口）；其他 `http://` 一律拒绝，密钥不会走明文发到别的机器（早先的版本也收任意 `http://`；升级后这种配置读不进来，同步停住、日志里写明原因，改成 `https://` 即可）。要从别的设备访问，用下一节的公网直连，或在前面放自己的反向代理（也可以用 ssh 转发、Tailscale）并用 `https://`，写在 `page_url` 里；回环端口本身不要对外开。没设 `COVEY_WEB_SELFHOST` 时 Manager 不起线程、不起进程。

### 公网直连（自带 HTTPS）

要从别的设备直接打开，不想另搭反向代理时，网页进程可以自己在公网端口上听 HTTPS。本机回环的 HTTP 照旧一直开（Covey 同步靠它）。

1. 备好密钥和配置时加 `--public`：`python3 -B -m covey.service.web_selfhost --dir /absolute/path/to/covey-web/dist-selfhost --public 203.0.113.10`（地址可以是 IPv4、IPv6、域名，逗号分隔写几个；`--public auto` 在终端里用本机的公网地址问一次确认，非终端要写明；端口用 `--public-port`，默认 18443；监听地址 `--bind`，默认 `0.0.0.0`）。命令会多打印要设的开关 `COVEY_WEB_SELFHOST_PUBLIC`（端口、监听地址不是默认时另设 `COVEY_WEB_SELFHOST_PUBLIC_PORT`、`COVEY_WEB_SELFHOST_BIND`），把 `page_url` 写成 `https://<第一个地址>:<端口>/`（IPv6 自动加方括号）；`--page-url` 优先。
2. 在防火墙和云服务器的安全组里放行命令打印的 TCP 端口。
3. 证书：不给就用网页进程生成的自签证书（`<数据根>/web/tls/`，EC P-256，有效期 397 天，名字写进 SAN，30 天内到期或地址变了会重建）。命令在构建产物里有 `server/selfhost/tls-cli.js` 时会先生成并打印指纹。浏览器第一次会警告“不安全”：核对页面的证书指纹和命令打印的一致，点“高级”→“继续访问”。有域名和证书时用 `--tls-cert`、`--tls-key`（绝对路径，一起给）换成自己的，浏览器就不会警告。网页不发 HSTS，所以自签证书能点“继续访问”。
4. 重新注册服务，Manager 拉起带公网监听的网页进程（设置变了会重启它）。证书准备不了时只记日志、不开公网监听，回环照常，体检会说原因。

公网监听上的约束：`/openapi/*` 一律拒绝（不论密钥），`/healthz` 不开，会话和登录的 cookie 都带 `Secure`，响应带 `X-Frame-Options: DENY`、`Content-Security-Policy: frame-ancestors 'none'`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: same-origin`。登录用飞书确认（见下一节）：浏览器打开网页地址，点“用飞书登录”，在飞书私聊里核对对照码、点「允许」。没设 `COVEY_WEB_SELFHOST_PUBLIC` 时不开公网监听、不生成证书。

### 体检

开了 `COVEY_WEB_SELFHOST=1` 的运行中的服务，`covey_doctor.py` 里多一行自托管网页（JSON 报告里是该服务的 `web_selfhost`；没开时没有这一项、不发请求）：构建产物在不在、`node` 在不在服务的 `PATH` 里、密钥文件在且权限 600、`web.json` 的 `base_url` 指向本机这个端口、回环的 `/healthz` 通不通；公网模式再看公网监听起没起来、证书和私钥在不在（私钥只看权限、不读内容）、证书 30 天内会不会过期、SAN 盖没盖住地址、公网端口连不连得上（从本机连，防火墙和安全组放行没有，只能从外面试）。正常时一行 `✓ 自托管网页在运行：本机 …，公网 https://…:18443/（自签证书到 YYYY-MM-DD）`，有问题每条一行 `✗` 或 `!` 加“下一步”。它不让服务变 degraded，也不影响退出码；设置卡的「诊断」标签不变。

### 备份与恢复

开了自托管时，每日备份（见[备份、归档与维护](operations.md#备份归档与维护)）多收网页数据库：成员 `selfhost-web/pglite.tar.gz`，结果记在 `maintenance-status.json` 的 `web_backup`。恢复：

```
python3 -B -m covey.service.web_selfhost --restore-db /absolute/path/to/backups/bridge-<时间>.tar.gz
```

也可以给 `pglite.tar.gz` 本身。命令安全地解到 `<数据根>/web/db.restore/`（拒绝 `..`、绝对路径、链接和设备文件），最后写标记，再给运行中的网页进程发 SIGTERM；Manager 几秒后拉起它，它把旧库改名为 `db.before-restore-<时间>`、换上恢复的库。网页进程没在跑时只放好，下次起来生效。外部 Postgres 用 `pg_dump` 和 `pg_restore`，不走这里。

### 网页登录确认

自托管的网页用飞书确认登录：在网页上点“用飞书登录”，网页往发件箱写一条 `login` 操作（`op_id` 是 `login-<request_id>`，`payload` 带 `request_id`、4 位对照码 `code`、`browser`、`os`、来源地址 `ip` 和发起时间 `at`，秒）。Covey 取到后在你的私聊发一张「网页登录确认」卡：写明浏览器、系统、来源（本机回环写“本机”，经 Tailscale 或反向代理来的写对方地址；旧网页不带 `ip` 时不写这一行）、对照码和发起时间，按钮「允许」「不是我」；这条操作的回执只说“已发出确认卡”，不代表你同意了。

- 只有主人能点。点了之后 Covey 向网页的 `POST /sync/upsert` 推一条 `login` 条目：`{"type": "login", "key": <request_id>, "rev": <唯一值>, "data": {"decision": "approved" 或 "denied", "decided_at": <秒>}}`，推成功后整卡换成“已允许 · 时间”或“已拒绝 · 时间”；推失败卡上写明原因、按钮还在，可以再点。
- 发起超过 5 分钟再点，卡显示“已过期”，什么也不推；同一个请求只处理一次，已决定后再点只是重画结果。对照码要和网页上显示的一致，不是你发起的就点「不是我」。
- 点击先应答飞书，推送在应答之后、记录锁之外发。网页回答了却没收下（`upserted` 为 0：网页上这次登录已过期、已处理，或不是自托管的网页）时，卡显示“已失效”，没有登录，也不再推。
- 确认卡的记录在 `<state>/web/logins.json`（最近 100 条）。

### 连不上时

| 现象 | 先看 |
| --- | --- |
| 网页上一直没有内容 | `bridge.log` 的 `web sync push failed (N): …`：地址、密钥文件或网络不对；改好后不用重启，下一次重试就会推上去 |
| 网页上能看，点了没反应 | `web sync inbox failed` 是取不到操作；`web op <操作> failed` 是取到了但执行失败，网页上那条操作会显示失败原因 |
| 有的话题不更新 | `web sync push leaves topic … while its read is stuck`（或 `web sync pass …`）：读这个话题的记录卡住了（多半是网络盘），卡住的读结束后会自己补上；`web sync … stuck … at: …` 写着卡在哪一步 |
| 状态整体慢半拍 | `web sync push waits: the jobs index is held …`：别的线程在读任务索引时卡在网络盘上，快看先跳过，索引放开后记一行 `goes on` 接着推；这期间飞书侧写任务记录也会慢 |
| 设置页是空的 | `web settings not built` / `not pushed`，其余同上 |

## 网页上能做什么

- **看**：每个专项（目标、话题、记忆、资料库、报告）、每个话题（状态、每一轮的你说和它答、执行过程、计划、用量、失败原因、图片），管家和专项负责人的对话也各是一个话题。状态色、“要你处理”“停住了”的算法和飞书的看板一致；Covey 推了 `asks`（v34）时，看板、侧栏和手机标签栏上“要你处理”的数就用它，和飞书看板、「手上的事」同一个数。
  - 管家、负责人和话题页的一轮画法一样：你说的话靠右、带浅色底（答题的那句是“问题 → 选择”的表），回答上面一行是谁和几点，再一颗“工具 N · 用时”点开看过程；回答下面一行是复制按钮和这一轮的输入（Harness、供应商、模型、思考、脱敏、工作区）、输出（用时、速度、token、缓存命中）；话题页没有单独的“第 N 轮”列表，上面只多一块总览。电脑上对话区左边有一列刻度，一句你说的话一条，鼠标停上去看那句和回答的开头，点一下跳过去，也能用上下键和回车；找话题里的话用左上角的搜索。
- **大厅**：你、管家和各专项的负责人在一条时间线上，和飞书私聊顶层一样：管家的回答、负责人对你说的话、话题做完发到私聊的结论（收成一行，点开看全文）、等你回答的问题、专项建好和结束。顶上一排是成员：管家一直在，每个没结束的专项多一位负责人。
  - 不 @ 时这句话交给管家，由它判断自己答、开话题还是转给负责人；输入 @ 选一位负责人就直接交给它。你那句话下面写着最后交给了谁（“→ 管家 → T12”）；交错了就 @ 对的人再说一句。
  - 每条消息旁有“引用”，选中一段文字也能只引用这段：引用话题的结论就是对那个话题说，引用负责人的话就是对负责人说；再 @ 一位就交给 @ 的那位，引用的内容一起带上。话题不能 @。
  - 专项页的负责人对话是大厅里只看这位负责人的那部分，在哪边说都一样。
- **手机上**：底部标签栏是看板、大厅、专项、话题、设置。「专项」是一页专项一览：一个专项一张卡（状态、目标、各状态的话题数、最后动静），卡下列出等你、停住、在做的话题，点哪行进哪；安静的收在“更早的专项”。专项页左上角返回一览，点标题看完整目标，标签下面一行是各状态的话题数和 token。「话题」打开侧栏抽屉。
  - 话题页顶栏下固定一行：状态、现在到哪、第几步，不跟着对话滚走；点开从底部弹出总览、步骤清单和这个话题的记忆。
  - 左上角的返回是后退：站内有上一页就回上一页，直接打开的链接才去上一级。后退回到的对话停在离开时的位置，新点进来的停在最新一轮（电脑上也一样）。
  - 输入框一行三样：加号（点开选图片或文件、邀请模型当子 Agent）、输入框、发送。任务在跑、还没打字时，发送的位置是停止，打了字变回发送。
- **说话**：在话题里发一句，话题在跑就是补充，没在跑就开下一轮；对管家说等于在私聊顶层发消息；对负责人说等于引用专项卡回复。
  - 输入框里 Enter 换行、⌘/Ctrl+Enter 发送，能放大、续写列表、预览 Markdown。
  - 没发出去（网络、校验）或 Covey 没办成的那句留在对话里，写着原因：能「重发」，也能「放回输入框」改了再发（附件放不回去，要重新添加）。排队时没发出去的也一样。
  - 改一句以前说过的话：点那句下面的「编辑」。后面还有轮次时，「修改并重跑」要再点一次确认（会舍去后面的轮次）；手机上回车只换行，点按钮才提交。
  - 加号或粘贴、拖进来可以带图片和文件（每个不超过 20 MB，一句最多 9 个），和在飞书里发附件一样交给模型。
- **换配置**：话题页输入框下面那行“工作区 · Harness · 模型”点开就是飞书的 🔁 换配置（Harness、模型、思考预算、工作模式、脱敏、工作区）。话题在做时不能换，先停止；要新建独立 worktree 的去飞书换配置卡上做。换完飞书话题里也有一条“已换配置”。
- **答题**：和飞书问题卡一样：点选项，或选项都不合适时自己写；某道题可以选“不回答此题”。底下只有“提交回答”和“不处理”：写了补充说明时没答的题算不回答，只写补充说明就是都不答（说问题不合适、给新要求、想先问一句都写在这里）；“不处理”先放下，话题下一轮前可撤销。管家自己的问题只能在飞书里答。
- **停、重开、记为看过、不管了**：和飞书卡片上的同名按钮做同一件事。
- **停住了的一轮**：原因和下一步和任务卡同一句话，按钮也和任务卡一样：检查并继续（结果没发出去时是“重新投递结果”，只重发保存的结果，不重跑模型；限流是“现在重试”）、看原因、拆小再试做的和飞书里点同名按钮一样；自动重试已经排好时写几点重试，只给“现在重试”和“停止自动重试”，不会和排好的那次一起跑；换个模型用网页自己的换配置（负责人的也是，v36；管家的配置只在飞书的设置卡上换）。
- **开新话题**：选项和启动卡一样（模型、思考预算、工作模式、脱敏、工作区、运行方式），直接开工；要独立 worktree 的话题会在飞书里出一张填好的启动卡，点开始。
- **设置**：设置卡的各页都能看，第一页和卡上一样是“配置”，分新话题、管家、独立复核（开了独立复核才有）、专项负责人（开了专项才有）、更多几段；卡片一次只展开一段，网页各段都展开。能改的有新话题的每一行，管家的每一行（Harness、供应商、模型、思考预算、脱敏、工作区、压缩阈值）和私聊顶层的消息，独立复核的模型，专项负责人的模型，子 Agent，工作区的用途和增删，脱敏的两个开关和词表的批量增删，群的停用与免@（只能改成关闭或只有你），用 ssh 添加和移除设备，代答的开关和白名单。其余只读，每页有“去飞书改”。
- **整理专项**：开了[整理专项](projects.md#整理专项)时，看板首屏“要你处理”下面有整理专项的建议。
  - 有要你定的：一条一块（原因、目标、话题），直接点照办或「不用」；标题栏「收起」收成一行“要你定 N 条”，来了新建议再展开。
  - 定好的（24 小时内）一行一条：标签、动作、几个话题、结果（已拆出、不用、没做成……），照办了的带「去专项」；点一行看原因、话题和没做成的原因。有要你定的时它们收在底下“已定 N 条”里。
  - 都定好了：收成一行“都定好了 · … 等 N 条”，没做成的标红；「展开」看一行一条，「知道了」从看板收走，有新建议或哪条的结果变了再出来。收起和「知道了」只记在这台设备的浏览器里。
- **作废一条专项记忆**：和专项卡上的“删”一样。
- **专项的收尾、停止**（v34）：专项页头部下面有「收尾」「停止」，看板上护栏停住的专项卡上有「收尾」，和专项卡的“停止专项”、停住卡的“收尾”“停”是同一处。
  - 「收尾」叫负责人总结做完了什么、还有什么没做完，再结束专项。有话题在做或等你、目标检查表还有没满足的项或没处理的协作缺口时，Covey 照负责人收尾的规矩拒绝，网页原地写它说的原因。
  - 「停止」先问一句再停：专项停住（灰色“已停止”），负责人和各话题排着、在跑的任务都请停；同一处随即出「继续」（`reopen`），点了专项接着做。
  - 只在专项的状态允许时画：在做、等你的有收尾和停止，你停住的有继续和收尾，护栏停住、收起的只有收尾，做完、取消的都没有。旧 Covey 不认 `project_finish`、`project_stop` 时不画收尾和停止。
- **Covey 定时回看、代发草稿**（v34、v35）：话题有 Covey 的[定时回看](usage.md#到点回来看)时，看板的「Covey 定时回看」一组和话题总览写“Covey 将于 21:40 自动回看：CI 跑完没有”：回看是 Covey 到点自己去做的，不是等你回来看；时间过了还没排出去写“已到点，Covey 即将自动回看”，已经在回看写“Covey 正在自动回看”。Covey 认 `revisit_cancel`（`settings.ops`）、预约带 `set_at` 且 Covey 还没开始回看时，这一行后面有「取消」（v35，只取消这一条；点了有“发送中”和回执，办好后这一行消失；旧 Covey 不画按钮）。话题写好了等你确认的[代发](usage.md#话题以你的身份发消息代发)草稿时，同样两处列出发给谁、写了什么，带「去飞书确认」。网页上的代发只读：确认、改正文和发出都在飞书话题的草稿卡上，**网页不对外发送任何消息**。
- **完成标准、改动**（v34）：回答下面的输入、输出两行之后，和飞书答案卡一样多两行：“完成标准 2/3 满足 · 1 条没满足”（点开看每一条和证据）、“改动 提交 a1b2c3d · 已部署：第 9 代 · 已自检”；没有就不画。
- **记忆的「不对」**（v34）：这一轮“记下了”的那条后面有「不对」，和答案卡上的「不对」一样撤销它；旧 Covey 上只写一行“记错了在飞书答案卡上点「不对」”。
- **看用量**：看板右栏的「本周用量」是最近 7 天（含今天）的合计，下面每天一根柱子，鼠标停上去（手机上点一下）看那天的 token、任务、话题和缓存命中。点「明细」是用量页：选最近 7、30 或 90 天，每天一根柱子、各 Harness 的占比和每天一行的表。算法和菜单「用量」卡相同，只是按自然日切开：卡片的“最近 7 天”是往前 7×24 小时，所以和看板的数差不到一天。
- **看资源额度**：在 Bridge 的数据根里创建 `resource-quota.json`，填写 `{"collector":"/absolute/collector.py","state_dir":"/absolute/quota-state"}`。使用已配置的 Resource Quota 采集器和它原有的状态目录。下一次完整同步后，用量页显示「资源额度」。首次点「刷新额度」读取数据，后续刷新沿用采集器的冷却时间。网页工作台只接收用于展示的额度、状态和时间，凭据仍由采集器读取。

## 数据契约

这一节写给网页前端：Covey 推什么、怎么推，网页能发回哪些操作。字段后面的“v N”是数据约定的版本，前端按版本判断有没有这个字段；新字段都是可选的，旧网页不认就忽略。代码在 `core/web_sync.py`（配置、条目、操作账本）和 `app/web_*.py`。

### 推

`web-push`（快看）和 `web-pass`（全量）两条线程一起把四类条目推给网页：专项、话题、一轮、问题；另有几条设置条目（见下）。条目只由快看发出，全量读到的排在它后面。

- **只推变了的**：每条带内容哈希 `rev`。一批最多 500 条或 1 MB（按发出去的 UTF-8 字节算；网页收的请求体上限是 1 MiB，超了整批 500），POST `/sync/upsert`。
- **节奏**：
  - **快看**（`web-push`）：每秒只看在跑的任务、等回答的问题、等你在启动卡上点开始的话题，以及刚停下或刚被网页操作过的话题，再加专项（只有记录、状态或记忆、资料库文件变了的才重读）。Bridge 自己写了任务或问题记录（比如你在飞书卡片上答了题），快看马上再看一次，两次之间至少隔 0.25 秒。
  - **全量**（`web-pass`，单独一条线程）：上一轮读完 60 秒后开始下一轮（最近 30 天有任务的话题、管家和负责人的对话），每步看 25 个话题、歇 1 秒；快看正在看的话题留给快看。全量这边哪个读卡在网络盘上，快看照常每秒推；一轮看完才知道哪些该删，每轮开始时设置、整理专项和全部专项也重读一遍，图片也由这条线程上传。
  - **全量只重建变了的话题**：看一个话题先读它的输入（`app/web_collect.py` 的 `inputs`：任务和问题记录，history.jsonl、topic.json、要点文件各一次 stat，这一轮读到的看板分组和“没看过”、加入的专项和时间、所在的协作、每轮回带到私聊的时间、到点回来看和代发草稿，开关和模型菜单），和上次建它时一样、网页也收下了上次建出的全部条目，就不重建、不读它别的文件，照样算这一轮看过，不会被删。任务没结束（排队、在跑、等回答、等开始）或有问题还开着的话题每轮都建；产物还在上传的，下一轮再读。不管输入变没变，每个话题最迟 15–30 分钟（按话题 id 错开，不挤在同一轮）重建一次兜底；进程重启、`sent` 每天清空、网页没收下、快看推过它别的读数，也都让它重建。管家和负责人的对话会读别的话题，每轮开头建一次。
  - 快看先推自己读到的变化（整份推），再推全量读到、还没推的，每次最多 1 MB，没推完的留到下一次。每个话题的每次读取都有先后序号：快看已经推过一个话题更新的读数，全量之前读到的旧读数就不再推（不然网页会被改回“等你”）。
- **网页收下了什么**：哪些条目、各是哪个 `rev`，存在 `<state>/web/sent.json`（最多每 30 秒写一次，一轮全量读完也写）。重启后接着用，只推这期间变了的；文件是推给别的网页地址的、或者从上次清空起已满一天，就全部再推一遍。进程不重启也每满一天清空一次，网页库被清空过也能补回来。
- **读法**：话题的状态和“做完没看”用看板的读法（`core/board_read.py`、`app/pins.py` 的 `board_results`），不每秒扫全部任务记录。在跑的一轮，正文是已落盘的进展说明，变了就推。每话题推最近 100 轮，单轮正文超过 64 KB 截断并写明。
- **失败**：请求失败按 2、4、8、16、30 秒退避重试，只记第一次和每第十次，不影响 Bridge 别的线程。全量对时没有要推的，也发一批空的，网页的“最后同步”照样往前走。
- **卡住**：快看、全量、取的每一步在各自的工作线程里跑。
  - 快看一步 15 秒、全量一步 60 秒没有进展（网络盘上的 open、read 可能一直不返回），记一行 `web sync push stuck`（全量是 `web sync pass stuck`），写明卡在哪一步（`at: indexes`、`board`、`topic <话题>`、`projects`、`posting`…），丢下它，下一步换新线程。读过的缓存留着、不清空，已推过的记录（`sent`）也留着；全量这边从头开始一轮，快看不受影响。
  - 快看读任务和问题的索引最多等 5 秒：别的线程拿着索引锁卡在网络盘上时，快看这一步直接跳过（记一行 `web sync push waits`），不再一个个丢下线程。
  - 丢下的那一步后来返回了，读到的也是旧的，一条都不推（不然网页会被改回旧状态）。
  - 看完一个话题、走完一个阶段、网页收下一批都算进展，所以第一次全量推一个大私聊只要一直在动，就不算卡住；取这边按一步开始的时间算。
  - 缓存满了先丢最久没用的四分之一，不整份清空（以前一轮全量要把几百个话题的历史和过程文件反复重读）。
  - 卡在读某个话题上的，在那条旧线程结束前，推送不再读这个话题（网页上保留它原来的样子，不删），旧线程一结束就重新看它一次，日志记一行 `leaves topic`。
  - 还卡着的旧线程到 3 个就先不开新的，最多等 300 秒，到时照样换新线程接着推（记一行 `still stuck`）。

### 话题条目

- **普通话题**：`kind: topic`。另带 `round`（已有几轮）、`started_at`、`context`（最近一轮的）。
- **状态色**（v5）：`tone` 是 [UI 规范](ui.md#3-状态词表) 的状态 key（waiting、stopped、stuck、result、running、queued、done、cancelled、idle，`core/look.py` 的 `tone`）。网页按它上色、取词，不比较 `state` 的中文字；`state` 照旧。词和颜色由 `scripts/export_look.py` 导出成 `look.json` 给网页；`look.json` 另带 `retired`（v34）：`core/look.py` 的 `RETIRED`，每个状态 key 不再用的说法，网页的退役词单测（`web/scripts/words.test.mjs`）只读它，不照抄。
- **在看板的哪一组**（v6）：开了看板（`COVEY_PINNED_TOPICS=1` 且 `COVEY_PINNED_OVERVIEW=1`）时，普通话题另带 `board`：看板上的哪一组（waiting、running，结果的 stopped、result、done、cancelled），不在看板上（看过超过 12 小时的结果、点了“不管了”的、更早的）为空串。网页的“要你处理”“停住了”和侧栏红点按它算；没开看板时不带这个字段。
- **进度**（v4）：在跑的话题带 `progress`：`{phase, plan_done, plan_total, last_activity_at, last_activity, eta_seconds, slow_step, maybe_stuck}`，和任务卡、看板同一个函数（`core/progress.py`）。
  - `last_activity` 是“在跑测试”这样的人话。
  - `eta_seconds` 估不出来为 null，到分钟（按这一轮平均每步用时减去当前这步已做的时间）。
  - `slow_step`：当前这步已经比平均每步慢时是 `{number, since, seconds, usual}`，此时 `eta_seconds` 为 null，网页可写“第 3 步已做 35 分钟，此前平均每步约 6 分钟”；否则为 null。
  - `maybe_stuck`：超过 `COVEY_PROGRESS_STUCK_MINUTES` 分钟没有动静；最新一步是还在跑的命令时不算。
  - `command`：只在最新一步是还在跑的命令时才有这个键，`{since, seconds, long}`（开始的时刻、已跑的秒数到分钟、是否已跑满卡住的分钟数），网页可写“在等一条命令跑完 · 已 38 分钟”；旧网页不认识这个键，不受影响。
- **模型名**（v11）：`model_name` 是读得懂的名字（`core/model_names.py`：`router/claude-opus-5-5` → Opus 5.5，去掉路由前缀、预算后缀和 `[1m]`，`default` 为空串）；`model` 照旧是原值。
- **最后一轮的编号**（v12）：`last_seq` 是这次推的各轮里最大的 `seq`（没有轮次为 0）。网页收到后删掉这个话题 `seq` 比它大的轮次：在跑的一轮按“已有轮数 + 1”推，回答进来后编号可能落在更前面，原来那条“在跑”就再也不会被覆盖。收尾中的任务（回答已写进历史、记录还是“在跑”）不判“没发出去”，也不再画一条“在跑”的轮。
- **什么时候进的专项**（v13）：专项的成员话题带 `joined_at`（秒）。专项报告只算这个话题加入以后结束的轮次，和专项卡的 token 同一个口径。
- **话题要点**：开了[整理专项](projects.md#整理专项)时带 `gist`：`{essence, goal, involves, related, changed, updated_at}`，没有要点就没有这个字段。网页把 `goal` 当“目标”显示。
- **Covey 定时回看**（v34，v35 加字段，`app/web_collect.py` 的 `later_and_drafts`）：开了[到点回来看](usage.md#到点回来看)（`COVEY_REVISIT=1`）、话题有一条预约时，普通话题带 `revisit`：`{at, what, set_at, running}`，`at` 是约定的时刻（秒），`what` 是到点要看什么（一行，最多 200 字），`set_at`（v35）是这条预约约下的时刻（秒，带小数，「取消」带着它，防止误删换过的新预约），`running`（v35）为 true 表示 Covey 已经排出回看那一轮、正在回看（这时取消不了），还没到点或已到点没排出去的是 false。只有普通话题有：话题归进了专项、成了专项负责人或管家的话题，旧的预约不再推（Covey 在话题归进专项时删掉它，存量的由 `revisits` 线程下一次看到时删）。取消了、回看那一轮结束了、开关关着时没有这个字段。
- **等你确认的代发草稿**（v34，同上）：部署有代答发送器、没关 `COVEY_OWNER_SEND` 时，普通话题带 `owner_send`：等你在飞书草稿卡上确认的草稿（`core/owner_send.py` 的 drafted，和发不出去、要在卡上再点一次的 unsent），最新的在前，最多 5 条，每条 `{id, to, state, preview, created_at}`：`to` 是发给谁（最多 60 字），`state` 是 `waiting`（等你确认）或 `failed`（没发出去），`preview` 是正文开头（一行，最多 120 字）。没有这样的草稿就没有这个字段。网页只读，「去飞书确认」打开飞书（`settings.feishu`）；**网页没有发送代发的操作**，确认和发出只在飞书原卡上。
- **当前配置**（v21）：普通话题带 `config`：`{model, effort, work_mode, workspace, run_mode, redaction}`，`model` 和 `settings.launch.models` 的 `key` 是同一套（绑的是预算预设的，换算成那个模型加预设的预算），`run_mode` 是 `direct` 或 `worktree`，`redaction` 是 `on`/`off`（`app/web_switch.py` 的 `topic_config`，只读 topic.json）。网页的换配置面板从它开始选；`model` 不在目录里时要重选模型。专项负责人（`kind: lead`）也带（v36）：面板只列 `bridge_tools` 为 true 的模型，不画工作区和运行方式（照原样发回），换法同专项卡的「换配置」（[专项 · 负责人用哪个 Harness](projects.md#负责人用哪个-harness)）。管家不带。
- **从没开工的话题**：任务都没跑过、最后一个没开工就取消了（启动卡被停掉收起），推成“已停止”（`tone: cancelled`），全图归到折起来的做完组，不算空闲。
- **等你点开始的话题**：最新的任务在等你在启动卡上点开始（启动卡还能用）时，话题是“等你”（`tone: waiting`，开了看板时 `board` 也是 waiting），`harness`、`model`、`model_name`、`workspace` 是启动卡上现在选的（点开始就用它们），不是话题等开始时先占着的绑定（回复告警卡这类消息开的话题先绑默认的 Harness 和工作区）；不带 `config`，配置由启动卡定，点了开始才能在网页上换。

**管家**：私聊的管家话题推成一个话题条目（只推槽 0，[同时做几件事](butler.md#同时做几件事开关默认关)的其余几路不推）。

- `kind: butler`，`number` 为 0，标题“管家”，不属于专项，`unseen` 恒为 false，状态照话题的算（有任务在跑是“在做”，在等你答题是“等你”）。
- 各轮来自它的历史：你在私聊顶层说的话（`owner`）和管家的回答（`agent`）；任务在跑时和话题一样推一条进行中的一轮。正文里照原样写 T 号，网页把 `T\d+` 链到那个话题。
- **交给了谁**（v23）：管家回答的那一轮（在跑的也算）带 `handed`：`[{key, kind, number, title, project_key, how}]`，这一轮成功开、转、分叉的话题（`kind: topic`，`how` 是 start、send、fork）和转给的负责人（`kind: lead`，`key` 是负责人话题，`title` 是专项名，`project_key` 是专项 id，`how` 是 send），最多 8 个，来自 `main-thread/opened/` 里这一轮的请求记录（`app/web_room.py`）。网页在你那句话下面写“→ 管家 → T12”。
- 管家不在看板里，所以单独看：任务在跑或在等你答题时每秒看一次，被网页操作碰过之后看一次，每 60 秒全量对时再看一次；没有历史也没有任务就不推。

**专项负责人**（`COVEY_PROJECTS=1` 且专项有负责人话题时）：

- `kind: lead`，`number` 为 0，标题“负责人”，`project_key` 是专项 id，`unseen` 恒为 false。
- 各轮来自负责人话题的历史：你在里面说的话（`owner`）、负责人的回答（`agent`）。Bridge 叫醒负责人的那一轮（回执，不是你说话）不推，它的回复只有负责人标了要告诉你时才算回答。
- 看得懂的回执变成一行 `role: event`：话题做完、失败、中断、停住（`T34 做完了`）；负责人在唤醒轮里派出话题时，也有一行 `负责人派出了 T31 …`。
- 每轮的 `started_topics`（`{key, number, title, harness}`）是这一轮派出去的话题：话题第一个任务进来时，哪一轮负责人最近开始过，就归哪一轮。
- 负责人在跑或有问题等你时每秒看一次，被网页碰过后看一次，每 60 秒全量对时再看一次。

### 一轮条目

- **配上它的任务**（`app/web_pairing.py` 的 `pair`）：回答那一轮带 `job_id`，过程、计划、用量、失败原因都从这条任务记录来。
  - 回答行写入历史时就带任务号；没带的旧行按顺序配：主人或负责人那条消息的 message_id、答题的 `answer-<token>`；送进正在跑的任务的补充没有自己的任务，回答仍归那个任务。
  - 连着的几条回答（限流自动重试、停止）和其余没配上的，按“这一轮开始之后、任务记录最后写入后 5 分钟以内”找没被别的回答占用的任务。
  - 还配不上的，`bridge.log` 记一行 `web sync topic <话题 id 前 12 位>: N of M answer turns have no task record`（数目变了才记）。
- **过程和用量**（可选字段，没有就不带）：
  - `steps`：最近 80 步 `{id, kind, label, started_at, ended_at, status}`，可带 `detail`。`kind` 按步骤标题归为 read、edit、command、search、subagent、web、think、other；进展说明不算步骤；在跑的一步 `ended_at` 为 null。
  - 子任务（v8）是一步：`kind` 为 subagent，`label` 是“子任务：”加它自己的描述，起止取子任务真正开始和结束的时间，这一轮结束时它还没结束的按这一轮结束算；启动它的那次“分配子任务”调用不再单列。
  - `label`（v18）是纯文本，不带卡片用的转义。模型说了这一步做什么的，`label` 只写“标题：目的”，命令放在 `detail`（最多 400 字）；`label` 超过 80 字被截断的，`detail` 是完整的那段。
  - `plan`：检查点里的 steps（`{title, state}`）；这一轮已结束时还停在 doing 的那步推成 todo。
  - `usage`（`input`、`output`、`cache_read`、`total`）、`seconds`、`speed`（token/s）、`context`（`{used, limit}`）、`notes`（记忆那一路写的 `memory_notes`，原样推）。
  - 在跑的一轮随每秒的推送更新：`seconds` 每 10 秒才变一次、`speed` 取整，没有实质变化时 `rev` 不变。已结束的轮：`usage`、`seconds`、`speed`、`context` 每轮都带，`steps`、`plan` 只带最近 20 轮的。
  - 被 Bridge 重启打断、由自动重试接着做完的任务，它的 token 算进重试那一轮的 `usage`。
- **发到了私聊**（v23）：普通话题的回答那一轮，结论发到了私聊顶层（[结论回到顶层](butler.md#结论回到顶层)，`main-thread/relays/` 里这个任务的记录是 `sent`；合成一条发的也算）时带 `relayed_at`（发出的时刻，秒）。网页的大厅把这些轮收成一行放进时间线；负责人、管家的轮不带。
- **用的什么配置**（v27，`app/web_turns.py` 的 `ran_with`）：回答那一轮带 `ran_with`：`{harness, provider, model, effort, workspace, redaction}`，用启动卡上的叫法（Claude Code、自带、Opus 5.5），从这一轮的任务记录取；脱敏取话题现在的开关（任务记录不存）；菜单读不到时 `model` 是模型自己的名字、不带 `provider`。网页写在回答下面一行。
- **产物**（v32，`app/web_turns.py` 的 `artifacts_of`）：回答那一轮带 `artifacts`，就是它答案卡上「产物」里列的文件（`app/artifact_policy.py` 的 `drive_paths`：配置和凭据路径不列），每个 `{name}` 只有文件名，不带本机路径。传到云空间以后加 `link`（https）和 `size`（字节）；传不上的加 `error`（原因）；还在传的（上传账本 `status` 是 uploading，或者账本还没写、这一轮的任务记录 10 分钟内动过）加 `uploading: true`。上传在这一轮结束以后才做完，任务记录不跟着变：推送按任务记住读过的结果，有在传的 15 秒后整份再读，链接随下一次全量（每分钟）推上去；传完的，话题再建时离上次读满 5 分钟才看一眼上传账本，账本变了（卡片上点了重新上传）才整份再读。卡片上的重新上传不改任务记录，话题别的输入也没变时，新链接最迟随它 15–30 分钟一次的兜底重建推上去。网页在回答正文下面画一颗能点开的“产物 N 个 · 第一个 等”，顺序同答案卡：正文 → 产物 → 输入/输出。没有产物的一轮仍是空数组。
- **预计用时**：`estimate_seconds` 是这一轮第一次估出来的总用时（秒），写进任务记录后不改；专项报告的“预计 vs 实际用时”拿它比。没估出来过的轮次不带。
- **完成标准和改动**（v34，`app/web_turns.py` 的 `checked`）：结束了的回答那一轮（不在跑、不在等你）从它的检查点读，和它答案卡上“完成标准”“改动”两段同一个读法：
  - `criteria`：`[{item, state, evidence?}]`。话题有完成标准（`core/criteria.py`，管家开话题时写的那几条）时每条标准一行，`state` 是检查点标的“满足”“没满足”，没标的是“没查”；话题没定标准、检查点自己写了 `criteria` 时照检查点列。`evidence` 是检查点写的证据（最多 120 字），没写不带。
  - `delivery`：`{commit?, deployed?, verified?}`（`core/checkpoint.py` 的 `checkpoint_delivery`，空的那项不带）。只在答案卡会画“改动”时带（`shows_change`：写了提交号，或这一轮改了工作区的文件、检查点写了交付），调研、报告、问答这类轮次写了也不带。
  - 都没有就不带这两个字段。网页在输入、输出下面画“完成标准”（摘要一行，点开看每一条）和“改动”两行。
- **答题**（v4）：回答问题卡的那一轮带 `answers`：`[{question, choice}]`，只从问题记录取，不解析正文。答案作为新任务发出去的带在主人那一轮上，交回给还在跑的提问那一轮的带在那一轮的回答上；`choice` 是选中的选项或写的字，多选用“、”连起来，没答的写“没答”。
- **没开工就取消的一轮**：最后那句话的任务从没开工就取消了（启动卡被收起、排队时取消），补一行 `role: agent`、`status: stopped`，正文“没开工，已取消（原因）”。没有这一行时网页会一直写“排队中…”。
- **等你点开始的一轮**：最后那句话的任务在等你在启动卡上点开始，补一行 `role: agent`、`status: waiting`（`job_id` 是那个任务，`started_at` 是消息进来的时刻），正文第一句“在启动卡上点开始，这一轮才会开工。”，下面是点开始会用的配置和去飞书打开启动卡的链接（「手上的事」读到过那张卡在哪才有；推送不为它去读飞书）。没有这一行时网页写“排队中…”，而话题的 `round` 已经算上了这个任务，网页就把这句话编成下一轮、上面写“再早的 1 轮没有载入”。
- **没成功的一轮**（v4、v10）：带 `failure`（`{title, detail, actions}`，`core/failure.py` 的 `failure_view`，同任务卡上的那句话和按钮），只在失败、超时、重启打断、官方拒绝、任务进程没能启动时有；`actions` 取 continue、retry、diagnose、split、switch_model。带 `failure` 的回答一轮 `status` 是 `failed`，它的 `body` 是停下时的原话（任务卡的“技术详情”），网页折进技术详情，不当回答画。
  - `actions` 为空就是现在没有能点的（换旧模型重试、重启后的自动接着做已经排好，或者只能在话题里说一句），网页不补一个“检查并继续”。
  - **按钮怎么叫、怎么做**（v33，`app/web_turns.py` 的 `failure_of`）：`labels` 是 `{action: 按钮上的字}`，和任务卡一样（continue 是“检查并继续”，结果没发出去时是“重新投递结果”；retry 是“现在重试”）。`how` 是 `{action: recover | switch | feishu}`：`recover` 发 `recover` 操作（见下）；`switch` 打开网页自己的换配置（`switch` 操作，话题的 `config`；负责人的也是，v36）；`feishu` 只有飞书能做（管家的换个模型），这时才提示去飞书。网页不再用 `say` 替这些按钮发话。
  - **排好的自动重试**（v33）：`auto_retry` 只在排着时有，`{state: "pending", at, attempt, total, kind, now}`：`at` 是几点重试（秒），`attempt` 第几次，`total` 一共几次（限流那条有进展就重新数，为 null），`kind` 是 rate_limited、server_fault、incomplete、restarted，`now` 是现在就跑它的那个 action（retry 或 continue），`labels`、`how` 里另有 `now` 那一项和 `stop_auto_retry`（“停止自动重试”）。有 `auto_retry` 时网页只画这两颗（立即重试、停止自动重试）和 `actions` 里别的，不再另画 continue/retry；倒计时从 `at` 自己算（推的内容不按分钟变）。`title` 里已经写了几点、第几次。
- **谁说的、给人看的正文**（v11，`app/web_said.py`）：
  - `owner` 那一轮带 `by`：`owner`（你）、`lead`（负责人）、`butler`（管家）。负责人、管家交来的话（消息 `main-<请求>`）按请求记录找到发起的那一轮：那一轮是回你的一条消息，交来的就是你的原话，`by` 为 `owner`、`via` 为 `lead` 或 `butler`；不是的，`by` 就是它。
  - 问题卡的回答：负责人分流替你答的是 `lead`，管家按你的话代答的是 `butler`，其余是你。
  - `display` 是去掉内部前缀的正文，和原文不同时才带：答题写成“答了 2 题：B；没答”；反馈问题写“没答，补充：…”；编辑过的消息只给改后的全文，另带 `edited: true`；撤回补充写“撤回了刚才那条补充：「…」”；纠正负责人的回答写“纠正负责人替你答的「…」：…”。
  - 答题那一轮另带 `note`（选项之外写的字）。`body` 仍是原文，旧网页照旧显示。
  - 编辑作为补充单独进了正在跑的任务的（消息 id `edit-<原消息 id>-<时刻>`），改后的全文放到原消息那一行，编辑这一行带 `merged: true`，网页不再单画（原消息那行不在推的轮次里时照旧单画）。
- **图片**（v19）：`images` 是 `[{id, w, h, kind, note?, gone?}]`。
  - `kind` 是 `sent`（你那一轮带的图，只认本状态目录 `topics/<话题>/incoming_media/` 下的文件）或 `shown`（任务检查点 `show_images` 推给你看的图，设备上的任务不推），`note` 是检查点里那句说明。
  - 图片只按编号给：`id` 是原图 SHA-256 的前 32 位，网页从自己的 `/api/images/<id>?v=thumb|full` 取（要登录、只有主人）。本机路径和公开直链都不给网页。
  - 传：每张一次，缩略图（长边 480）和大图（长边 2048）各一份 WebP，每份不超过 700 KB，POST `/sync/image`（`id`、`v`、`mime`、`w`、`h`、`expires_at`、`data` 是 base64）；传之前 POST `/sync/images/have` 问一次已有的。每轮最多 9 张，原图超过 20 MB 不传；推送线程每一步最多传 8 张、20 秒。机器上没有 Pillow 时，700 KB 以内的 PNG、JPEG、WebP、GIF 原样传，更大的不传。传过的记在 `<state>/web/images.json`。网页不收时只把图压后 5 分钟，条目照常推；网页拒收某一张（400、413）就不再传它。
  - 管家、负责人转给话题的那一行：历史里只存原话和“附件：图片 N 张”，图从它开的那个任务的提示词里取。
  - 留多久：消息之后 90 天（`expires_at`，网页每天清过期的）；更早的消息的图不传，条目里 `gone: true`、没有 `id`，网页写“已过期，飞书里还能看”。
  - 本机路径不进网页：你那一轮的正文（`body`、`display`）和问题的回答都先去掉路径（`app/web_images.py` 的 `scrub`）：“收到的附件”那块变成“附件：图片 N 张”，别处写出的路径写成“（图片）”。

### 问题条目

- 带 `asked_at`、`answered_at`（没答为 null）、`project_key`、`topic_number`。
- **题目不再等的时刻和方式**（v9）：`closed_at`（秒，还在等或不知道时为 null）、`closed_by`：`owner` 你答了、`feedback` 在旧卡的“问题不合适”上提了反馈、`skipped` 每题都没答（只交了补充说明、每题都选了不回答，飞书卡上点了“不处理”的也是）、`lead` 负责人替你答了、`superseded` 话题又问了新题、`stale` 每日维护关掉的过期题、`switched` 换配置、`rewound` 回退、`lead_stop` 负责人停了话题、`web_stop` 你在网页上停了话题、`cancelled` 别的取消；还在等或在负责人手上为空串。
- 时刻来自问题记录自己的 `answered_at`、`cancelled_at`；更早的记录没有，依次取答案续跑任务的创建时间、负责人代答的时刻、收起它的新题的提问时间、提问任务最后一次写入。专项报告按它画“等你”：只有 `open` 的题算还在等。
- 负责人先接手的题（[问题分流](projects.md#专项的问题分流)）`state` 是 `held`：还轮不到你答，网页不算“等你”；转给你后变回 `open`。
- **和问题卡对齐的几样**（v20，v29 改）：每道题带 `context`（卡上题目下面那行“背景”，没有为空串）；`extras` 说“不处理”能不能点（同卡片：话题自己的题，没有任务正停在原生提问上；v29 前还管“先问一句”）；点了“不处理”、话题下一轮还没带走时 `closed_by` 是 `set_aside`、`restorable` 为 true，网页显示“撤销”。v29 去掉了先问一句，也不再推 `asked`。

### 专项条目

- `avatar`（v30）是专项负责人已分配的头像文件名（不带 `.png`），和飞书卡片使用同一份分配，改专项名、排序或刷新页面不换头像。网页用自己的静态图片包按名取图，不接收任意图片路径；旧数据缺少或不认识这个名字时用中性图标。图片与来源说明在 `covey/assets/avatars/`；管家固定使用 `butler.png`。

- `goal`（v11）是负责人用 `project_goal` 写的目标，没写过为空串（开专项时的那句话常常只是安排，不当目标显示）。另带 `started_at`。
- `memory` 每条带 `id`、`said_by`（你说的、它总结的）、`origin`（`{at}`）；`library` 每条带 `kind`（file、link、image、video）、`size`（知道才给）、`topic_number`（知道才给）。

### 设置条目

另推几条 `settings` 条目。设置条目由取操作的线程（`web-inbox`，每秒一次）单独推：网页改了一项设置，回执之前就推（网页看到“已保存”时读到的已是新值）；`main-thread.json`、工作区列表或脱敏词表一改，下一秒就推；推的线程全量对时也推一次（内容没变 `rev` 不变就不发）。

- **`settings`**（v7）：飞书设置卡的各页，同名同序：配置（v22；v21 及以前是新话题、管家两页 `topic`、`main`）、工作区、脱敏、群聊、设备（只在设了 `COVEY_NODE_LISTEN` 时有）。`config` 是 `{summary, topic, main?, review?, lead?, more, more_note, locked}`：`topic`（新话题：`title`、`rows`、`note`）、`main`（管家，`COVEY_BUTLER=0` 时没有：`title`、`on`、`rows`、`note`，私聊顶层的消息是 `rows` 的最后一行）、`review`（独立复核，`COVEY_REVIEW=1` 才有：`title`、`rows`、`note`）、`lead`（专项负责人，v36，`COVEY_PROJECTS=1` 才有：`title`、`rows`、`note`，行的 key 是 `l_harness`、`l_provider`、`l_model`、`l_effort`），`more` 是子 Agent 一行，`summary` 是卡片标题栏那句。每页的行和卡片用同一套函数画（`cards/butler_panel.py` 的 `topic_settings`、`butler_setting_list` 等）：标签、当前值、可选项，`editable` 说网页能不能改。另带 `feishu`（打开机器人的 applink）。代码在 `app/web_settings.py`、`app/web_panels.py`。
  - 工作区带标签、路径尾部、最近使用和用途；每条带 `removable`（默认的那个不能移除），另带 `missing`（目录确认不存在的有几个）（v15）。
  - 脱敏带统计、开着脱敏的话题、两个开关和词表（v14：`terms` 按词表顺序的原词，另带 `ignore_case`、`max_terms`、`max_length` 给网页保存前检查；**替身词不推**；原词会进网页应用的库，为的是在网页上批量编辑）；`records` 是最近几轮替换了多少，只有数字（v15）。
  - 群用 chat id 的哈希当 key，带状态和免@；每个群带 `free_mode` 和 `free_choices`（v15）。群名照群聊卡的读法问飞书，同一个群 30 分钟问一次。
  - 设备每台带 `dot`（ok、tight、down、never，网页画色点）和去掉名字的那一行，另带 `joins`（网页发起的添加：安装中、失败及原因，30 分钟后不再列）和 `can_add`（v15）。
  - 管家的“私聊顶层的消息”行带 `confirm`（改成“每条直接开一个话题”前网页要问的那句话）（v15）。
  - 部署有代答发送器时多一页 `proxy`（v15）：开关、网页登录、发不出去的原因、模型的几行、白名单（名字、私聊或群 @我、暂停没有、来自哪个群）。名字会进网页应用的库。
  - `ops`（v34）：这个 Covey 收的网页操作（`core/web_sync.py` 的 `KINDS`，就是下面操作表里的那些）。网页只在列着某个操作时才画它的按钮（专项的「收尾」「停止」、记忆的「不对」、定时回看的「取消」）；旧 Covey 不推 `ops`，这些按钮就不画，不会点了才回“不认识的操作”。
- **`launch`**（v17）：`settings` 条目另带的启动卡选项，用启动卡同一套函数读（`app/web_launch.py` 的 `catalog`）。
  - `models[]` 按启动卡的菜单顺序，每个带 `key`、`harness`、`harness_title`、`provider`、`provider_title`、`label`、`budgets[]`（各档按名字，和设置卡一样没有“推荐”“模型原生默认”，`app/web_launch.py` 用 `plain_budgets`；`default_budget`、`start_budget`、`preselect.effort` 是其中说得出名字的一档，开始任务和换配置的检查仍认启动卡的整张表，是它的超集）、`default_budget`、`start_budget`（选到这个模型时卡上预选哪一档）、`redaction`（能不能脱敏）、`bridge_tools`（v36：能不能当专项负责人，即它的 Harness 能接 Bridge 工具）、`work_modes` 和 `work_mode_texts`。
  - `workspaces[]`（最近用过的在前，设备上的带 `device` 和那台设备声明的 `harnesses`）、`run_modes[]`、`preselect`（现在开一张启动卡会预选的）。
  - 网页照卡的两条规则联动：换 Harness 或供应商时，当前模型在新范围里就不动，否则取这个顺序里的第一个；换模型时取它的 `start_budget`。
- **key `tidy`**（v16，开了整理专项时）：网页的“整理专项 · 要你定 N 条”面板读它。
  - `proposals` 每条是 `id`、`run`、`kind`、`tag`、`verb`、`headline`、`from`（这几个词和卡片同一个函数）、`why`、`goal`、`topics`（`key`、`label`、`title`）、`state`（open、done、declined、failed、expired、never）、`note`（定了以后的结果）、`project`（v28：照办了以后「去专项」打开哪个专项：新建、拆出是建出来的那个，合并是留下的那个，其余是动到的那个；没照办、或那个专项已经没了是空串）；列最近 7 天整理里还开着的，和 24 小时内定了的。`running` 是正在整理的进度。
  - 它单独一个请求推（整理记录和提议两个目录变了、或全量对时才推）；比 v16 旧的网页拒收这个 key 时只记日志，不耽误设置。
- **key `usage`**：本周用量，按菜单「用量」卡的算法（`app/weekly_usage.py` 的 `summarize`：往前 7×24 小时、按任务记录的创建时间、算后端真跑过的所有任务），推的线程全量对时推。
  - `history`（v26，`app/weekly_usage.py` 的 `history`）：同一个算法按自然日（Bridge 那台机器的本地时间）切开，给网页的用量页。`days` 是到今天为止的 90 天，旧的在前，没任务的天也在：每天 `date`（`2026-11-21`）、`tasks`、`topics`、`tokens`（含缓存命中，同卡片的总数）、`input`、`cache`、`output`、`untracked`（没有 token 记录的任务）。
  - `spans` 是最近 7、30、90 天（都含今天）各自的合计：`days`、`since`（第一天）、同上的几项和按卡片顺序排的 `harnesses`。一段里的话题要去重，不能把每天的相加，所以由 Covey 算好。
  - `first` 是最早一条任务记录的日期，落在这 90 天里才有，否则为 null。那之前还没有记录，网页不画成 0。
  - 读的是记录目录的缓存，一条记录都不复制，每次全量对时都算一遍（5700 条记录约 0.1 秒）。
- **key `asks`**（v34）：“要你处理”的几个数，`{waiting, stopped, stuck}`，和飞书看板、「手上的事」同一个算法（`core/board_read.py` 的 `Asks.counts`：等你含管家、负责人的题和整理专项要你定的建议，停住了含护栏停住的专项，点了“不管了”的不算）。
  - 推的线程每一步看完话题就算一次（`app/web_collect.py` 的 `counted`），变了就紧跟着这一步的话题单独一个请求推（`app/web_sync.py` 的 `push_asks`），所以和话题条目一起变；网页快照接口把它和话题一起给页面。
  - 网页有它就用它的数，没有（旧 Covey，或这几个数不全是非负整数）时照旧按条目自己数。比 v34 旧的网页拒收这个 key 时只记日志（第一次和每第十次），同样的数等下一次全量对时再试，不耽误话题。

### 网页发回的操作

`web-inbox` 线程每 0.5 秒 GET `/sync/inbox?after=<seq>`（取到新操作就立刻再取一次）；先把 seq 和 op_id 记进 `<state>/web/inbox.json`，再执行，按 op_id 去重（重启后也一样；记了没记结果的算“结果不确定”，回 failed，不重发）；执行完 POST `/sync/ack`：设置和启动类操作执行完先推设置再单独 ack，不等同一批里后面的操作；每条这类操作在日志留一行 `web op <kind> seq=… run=…ms push=…ms ack=…ms`（不含内容），用来看各段耗时。数据约定不变，不加版本号。话题、专项必须属于主人的私聊；不认识的、已结束的回 failed 并写原因，网页按 op_id 显示。

| 操作 | 做什么 |
| --- | --- |
| `say` | 作为你的话进这个话题，见下 |
| `answer` | 交给问题自己的提交路径（`answer_fields`）：没有选项的题收 `answers` 里写的文字，不是选项原文的文字也当作写的回答（同卡上的回答框），`{"skip": true}` 是这道题“不回答此题”（v20）。带了 `note`（补充说明）时没写进 `answers` 的题算不回答，`answers` 可以为空或不带：同卡上的“提交回答”（v29）；没带 `note` 时每题都要答。`skip` 为 true 是只交补充说明（每题不回答，写了的答案也不算），`note` 必填；v29 前的网页发的 `ask`（“先问一句”）按它处理。`aside` 为 true 是“不处理”，`restore` 为 true 是它的“撤销”，走卡片同一处。管家自己的问题只能在飞书里答。问题已经不在等你时：和已存的回答一样是 `done`（多点了一次，没有再发）；否则 `failed`，消息说清是谁、怎么处理掉的（你在网页或飞书答过、负责人替你答了、后来的问题把它收起、每日维护关掉、话题停了或换了配置）和现在怎么办（`app/web_pairing.py` 的 `settled_words`） |
| `seen` | 把话题最新的结果记为看过，同在飞书里读到它；已经看过的回 done 且不写文件；管家回 done |
| `stop` | 停这个话题，见下 |
| `reopen` | 把收起或被停住的专项重新展开；已结束的回 failed |
| `forget` | `project_key`、`payload.entry_id`：作废一条专项记忆，同专项卡上的“删”（留墓碑，负责人 30 天内不会再记回去），回 done“已作废：<前 40 字>” |
| `dismiss`（v15） | `topic_key`：同看板卡的“不管了”，只改看板的记录；没开看板时回 failed |
| `tidy` | `{scope}`：开始一次整理专项，回 done“已开始整理，结果发到私聊”；正在整理时写进度；整理专项没开时回 failed |
| `tidy_decide`（v16） | `proposal` 是提议 id，`choice` 是 `ok` 或 `decline`：走那张卡自己的点击，卡原地重画成一样的结果；已经定过的回 failed |
| `launch`（v17） | 开新话题，见下 |
| `switch`（v21） | 换话题的配置，见下 |
| `settings` | 改一项设置，见下 |
| `recover`（v33） | 没成功的一轮上的按钮，见下 |
| `project_finish`（v34） | `project_key`：专项的「收尾」，同停住卡的“收尾”，见下 |
| `project_stop`（v34） | `project_key`：专项的「停止」，同专项卡的“停止专项”、停住卡的“停”，见下 |
| `revisit_cancel`（v35） | `topic_key`，`payload` 是 `{set_at}`：取消话题的 Covey 定时回看，同飞书看板的「取消」，见下 |
| `memory_undo`（v34） | `topic_key`，`payload` 是 `{job_id, entry_id}`：撤销这一轮刚记下的一条记忆，同答案卡上的「不对」，见下 |
| `login` | 自托管网页的“用飞书登录”：`op_id` 是 `login-<request_id>`，`payload` 是 `{request_id, code, browser, os, ip, at}`；Covey 在私聊发确认卡（[网页登录确认](#网页登录确认)），回执只说卡发出了；主人的决定由 Covey 推 `type` 为 `login` 的条目（`key` 是 `request_id`，`data` 是 `{decision: approved \| denied, decided_at}`）告诉网页 |

**`say`**：

- 话题有任务在跑就是补充，没在跑就开下一轮（消息 id `web-<op_id>`）。
- 话题在等你答题时，和在飞书话题里发一句话一样：只有一道题在等时这句话就是回答；几道题在等、或题还在负责人手上时拒绝，题不会因此关掉。
- `topic_key` 是管家时，当作你在私聊顶层发了这句话，走和飞书消息同一个入口（准入、去重、扩展、管家），管家照常直接答、开话题、交给专项。管家没开时回 failed，不会变成一个新话题。`web-<op_id>` 不是飞书里的消息：这一轮的回复不引用它、不加表情，作为私聊里新的顶层消息发出。
- `topic_key` 是负责人时，等于引用专项卡回复：负责人在跑就作为补充，没在跑就开它的下一轮；专项已结束、没开 `COVEY_PROJECTS` 时回 failed。

**`say` 带附件**（v21）：`payload.files` 是 `[{id, name, mime, size}]`，有附件时 `text` 可以为空。

- 网页先把文件分段传进自己的库：`POST /api/uploads`（`{name, mime, size}`，回 `{id}`）、`POST /api/uploads/:id/parts`（`{n, data}`，每段原始字节不超过 512 KiB）、`POST /api/uploads/:id/done`。单个不超过 20 MB，一句最多 9 个，7 天后过期。
- Covey 执行 `say` 时经开放接口取回：`GET /sync/upload?id=<id>`（`{id, name, mime, size, parts, done}`，没有、过期、没传完是 404）、`GET /sync/upload/part?id=<id>&n=<n>`（`{n, data}`）。存进话题的 `incoming_media/`（文件名 `web-<id 前 16 位>-<净化过的原名>`），按飞书附件的格式列在话说完之后（`app/web_files.py`）：图片是“图片 N”并作为图片交给模型，其余是“文件 N（原名）”。
- 有一个取不到（过期、没传完、比说的大、超过 20 MB）整条 `say` 回 failed，写明哪个、为什么，不发半截。
- 这一轮推回网页时，图片照 v19 的 `images` 显示，正文里的附件块是“附件：图片 N 张”。开新话题（`launch`）也能带，见下（v25）。

**`switch`**（v21）：`topic_key`，`payload` 同 `launch` 去掉 `text`（`model`、`effort`、`work_mode`、`workspace`、`run_mode`、`redaction`）。

- 只认主人；管家回 failed（“管家的配置在设置的「配置」里改”）。模型这几项的校验同 `launch`；工作区或运行方式和现在一样就不动，不一样时同换配置卡的检查（设备、声明的 Harness）。
- `topic_key` 是专项负责人时（v36，`app/web_switch.py`）：模型要能当负责人（`bridge_tools`），否则 failed；工作区和运行方式必须是现在的，否则 failed“负责人的工作区和运行方式不能换”；负责人有一轮在排队或在做时 failed“负责人还有一轮在排队或在做，等它做完再换配置”。换成了：回复专项卡出一条“🔁 已换配置 · 专项「名」的负责人”，回执以“负责人下一轮起由新会话接着做”结尾。
- 同换配置卡的“确认更换”（`app/binding.py` 的 `switch_topic`）：有任务在排队或在做、什么都没变时回 failed；要新建独立 worktree 的回 failed“新建独立 worktree 要在飞书的换配置卡上做”（建 worktree 要几十秒，收操作的线程不等）。
- 换成了：飞书话题里出一条和换配置卡一样的“🔁 已换配置”，模型选择记进这个私聊的用量；回执“已换配置：<旧> → <新>；工作区 a → b，下一句话起由新会话接着做”，只改脱敏是“已打开脱敏，会话不变”。

**`recover`**（v33，`app/web_ops.py` 的 `recover`）：`topic_key`，`payload` 是 `{job_id, action}`，`job_id` 是那一轮的任务（一轮条目的 `job_id`），`action` 取 continue、retry、diagnose、split、stop_auto_retry。和飞书任务卡上点同名按钮是同一个调用，在自动重试用的同一个话题上下文里执行（话题、管家、负责人都行）：

- continue、retry：`TaskControls.retry_topic`。结果或问题保存了没发出去的，只重发保存的那份，不跑模型；其余带着检查点开一轮“检查并继续”。自动重试排着时立即重试，排好的那次随后作废，不会两次都跑。回 done，消息是卡片回的那句（“本话题任务已重新入队，任务 #22。”“保存的结果已重新投递……”）。
- diagnose、split：卡片的“看原因”“拆小再试”（`Submission.follow_up_job`），回 done“已开一轮只读排查……（任务 #23）”。
- stop_auto_retry：卡片的“停止自动重试”，回 done“已停止自动重试……”。
- 回 failed、什么都没做的情形：这一步这条记录现在不让做（不在 `failure.actions` 里，也没有排着的自动重试）、话题还有任务在跑或排队、这一轮已经接着做过（`retried_by`：卡上点过、自动重试跑过、网页点了两次）、话题之后换过配置（同飞书点旧卡）、任务或话题不认识、不在主人私聊里。消息说清为什么。
- 开出的那一轮消息 id 是 `recover-<op_id>`，不是 `web-`：和飞书点击一样，它不算主人说的话。

**`project_finish`、`project_stop`**（v34，`app/web_ops.py`）：发件行带 `project_key`，`payload` 是空的。只认主人（`app/access.py` 的 `is_owner`），专项要在主人私聊里。

- `project_stop`：在做的专项（`active`）同专项卡的“停止专项”：停住，原因是“主人停止”（看板上灰色“已停止”，不是红色“停住了”）。护栏停住、停住卡还在等你选的，同停住卡上点“停”（`project_loop.answer_pause`）。然后负责人和各成员话题排着、在跑的任务都请停（`project_clicks.stop_tasks`，停止来源是 `web`），回 done“已停住专项「X」，已请 N 个任务停下……要继续，点「继续」”。已经做完、停住（停住卡也选过了）的回 failed“……没有要停的”；刚被负责人、护栏或卡片改了状态的回 failed，请你刷新再看。
- `project_finish`：先过负责人收尾的两道闸，不过就回 failed、什么都不改，原因原样写出：还有成员话题在做或等你（`project_lead.live_members`，写出是哪几个话题）；目标检查表有没满足的项或没处理的协作缺口（`project_tools.checklist_gate`，去掉只说给负责人的那几步）。过了：护栏停住、停住卡在等你选的，同停住卡上点“收尾”（`answer_pause` 和给负责人的回执 `pause_receipt`）；其余（在做、你停的、收起的）当作你说了话（`owner_spoke`：收起的重新展开）并给负责人一条“主人在网页上选了收尾”的回执，由负责人总结做完了什么、还有什么没做完，再调它自己的 `project_finish`（它的闸照样管着）。回 done“已请负责人收尾专项「X」……”。已经做完或取消的回 failed。

**`revisit_cancel`**（v35，`app/web_ops.py`）：`topic_key` 是话题，`payload.set_at` 是话题的 `revisit.set_at`（这条预约约下的时刻）。只认主人（`app/access.py` 的 `is_owner`），话题要在主人私聊里。照 `core/revisits.py` 的 `cancel` 取消：时刻对得上才删，换了新预约不误删。回执：办好回 done“已取消定时回看”；已经没有了（回看过、取消过）回 done“这条定时回看已经没有了”；预约已换成新的回 failed“这条定时回看已经换成了新的，没有取消”，页面等下一次推送换上新的；Covey 已经在回看（`running`）回 failed“Covey 已经在回看了，这一次取消不了”。办完 Covey 马上重看这个话题（`Collector.touch`），页面不用等下一轮补扫。

**`memory_undo`**（v34）：`topic_key` 是那一轮的话题，`payload.job_id` 是那一轮的任务号（一轮条目的 `job_id`），`payload.entry_id` 是 `notes` 里那条“记下了”的 `entry_id`。和答案卡上点「不对」是同一个调用（`app/memory_collect.py` 的 `take_back`）：那条记忆作废，任务记录里那条 note 改成 `undone`，答案卡的那几行原地重画；回 done“已撤销：<前 40 字>”。已经撤销过的回 done“这条记忆已经撤销过了”，什么都不改。不是主人、话题里没有这个任务、这一轮没记下这条的回 failed。

**`stop`**：停这个话题在跑的任务，同卡片上的停止。话题在等你答题时，那道题一并收掉（原因 `web_stop`，卡上写“你在网页上停了这个话题”，看板上是“已停止”而不是“停住了”）；只有还没点开始的启动卡时把启动卡收掉；什么都没有时回 failed。

**`launch`**：`payload` 带 `text`（第一行当标题）、`model`（`launch.models` 的 `key`）、`effort`、`work_mode`、`redaction`（`on`/`off`）、`workspace`、`run_mode`。

- 只认主人；校验同启动卡的“开始任务”，不过回 failed 写原因。
- 开法同管家直接开工的话题：私聊顶层一张话题卡，第一轮就是你写的话；这次选择记成这个私聊的“上次开始任务”，下一张启动卡和网页的预选都跟着变。
- 独立 worktree 只有启动卡能建：这样的话题出一张按网页选择填好的启动卡，在飞书话题里点开始任务。
- 每一步记在 `<state>/web/launches/<op_id>.json`，同一条操作再来不会开第二个话题。回执“已开 T23「标题」：直接开工”，网页按 T 号跳过去。
- 带附件（v25）：`payload.files` 同 `say`。开话题之前先全部取回，放在 `<state>/web/launches/<op_id>.files/`，有一个取不到就回 failed、什么都不开；开好后搬进新话题的 `incoming_media/`，第一轮的话按飞书附件的格式列出它们。

**`settings`**：只认主人（`app/access.py` 的 `is_owner`），写设置走和卡片同一处，回执也是卡片那句。`payload.what`：

- `row`：`kind` 是卡片那一行的 kind、`option` 是选项值。也收管家的脱敏和“私聊顶层的消息”（`kind` 为 MODE；改成“每条直接开一个话题”要带 `confirm: true`）。
- `untrust`（`key`）：已下线（v24），回 failed“记住的工作区已下线：管家开的话题一律直接开工”。
- `note`（`workspace`、`note`）：工作区用途，空串清掉。
- `redaction`（`name`、`on`）：脱敏的“不区分大小写”“回复还原”。
- `terms`（`add`、`remove` 是原词列表）：一次先删后加；删的按“不区分大小写”开关比、不在的跳过，加的已在词表里跳过；有一个加不进（太短、太长、控制字符、`=>`、超 1000 个）就一个都不存。回执只说个数，不写原词（回执存在网页的发件箱里）。
- `group`（`group`、`on`）：群的停用与启用。
- `free`（`group`、`mode`）：免@ 只能改成 `""`（关闭）或 `owner`（只有你），代答群不能免@。“你和选中的人”“群里所有人”留在飞书改。
- `workspace_add`（`path`，绝对路径或“设备别名:路径”，查目录最多 5 秒）、`workspace_remove`（`workspace`，只是不再登记，目录和已开的话题不动；默认的那个不能移除）、`workspace_prune`（移除目录确认不存在的）。目录浏览不做。
- `node_add`（`name`、`title`、`ssh`）：只能经 ssh（不用 ssh 的方式要显示一次性口令，口令不进网页的库）。ssh 在单独的线程里跑，最长 90 秒，结果写进 `<state>/web/node-joins.json`。`node_remove`（`alias`）：同卡片，本机不能移除。`refresh`：什么都不改，只让设置马上重推。
- `proxy`（`op`）：`enable`、`disable`、`row`（`kind`、`option`）、`pause`、`resume`、`remove`（`contact`），和代答卡同一处。按名字查找添加、去登录留在飞书。
- 其余回 failed“这一项网页上只读”。

### 协作与三层记忆（契约，开发中）

本节已实现（数据约定 v31），开关 `COVEY_COLLAB`（规则见[多参与者协作](architecture.md#多参与者协作开发中默认关)）。旧网页不认的字段和条目忽略；没带这些字段的操作和 v30 一样。**开关没开时**：不读 `collab/`，不推 `collab` 条目，一轮不带 `collab`，已推过的 `collab` 条目在下一次全量对时删掉；`say` 带了新字段也照单目标处理，要多选或引用协作的回 failed“协作没有打开（COVEY_COLLAB）”，`stop` 带了 `collab` 回 failed，**绝不**退成普通停止（那会停掉汇总方在跑的任务）。

- **`say` 的三个可选字段**：
  - `payload.to`：点到的参与者（管家、负责人、话题的 `key`）的列表，按点的顺序；网页不从正文里的 @ 或 T 号猜收件人。
  - `payload.integrator`：主人选的汇总方，是 `to` 里的一位或当前话题；只在和默认不同时带。
  - `payload.quote`：`{topic_key, seq, collab}`，引用的是哪个话题的哪一轮、属于哪次协作。
  - `payload.room` 为真是大厅发的（`topic_key` 是 `route` 的交付归属：交给管家，归口时是管家），否则是话题页（`topic_key` 是这个话题）。
- **`say` 怎么走**（`app/web_ops.py`，交给谁、谁汇总按 `core/collab.py` 的 `route` 定，和飞书一样；`where` 是 `payload.room` 的真假，话题页的 `here` 是 `topic_key`）：
  - 没有 `to`、没有 `quote.collab`，或 `to` 只有一位且就是 `topic_key`（大厅里只点一位也是）：一字不改，按 `topic_key` 直达，可以是普通话题。
  - 话题页里 `to` 只有一位且不是这个话题，而且开关开着、Bridge 有 `collab` 部件：请这一位协助，这个话题汇总。开关没开时仍照 `topic_key` 直达。
  - 多位，或带 `quote.collab`：开关没开或 Bridge 没有 `collab` 部件，failed。开着时 `route`：`DESK`、`DIRECT` 照原来交给管家或那一位；`ROUTER`（只点了负责人）交给管家，正文前加一句点了谁、请管家先找出归谁；`REFUSED`（协助方超过 3 位）failed，写 `route.reason`，什么都不发；`COLLAB` 且不是引用协作：`Collaboration.start`，根请求的消息 id 是 `web-<op_id>`，来源是主人（`asserted_by` 为 `owner`），`to` 里的人都算主人点名，回执“已发起协作：T3 汇总，问 T5、T7”（同一句话同一组人再来一次说已经发起过）；预检不过（`refused`）原样 failed。
  - 引用协作（`route.collab`）：点了人就对每位 `clarify`（每位最多 2 次，上一次没答复前不能再问，不过的那位写原因，全不过则 failed）；没点人就把话作为主人的话交给那次协作的汇总方话题（照原来的 `say`）。找不到那次协作，或它不在主人私聊里，failed。
- **由谁汇总**：点了多位时输入框写“这件事由 T3 汇总 [更换]”。默认是 `route` 给的那位（引用了话题就是它，否则是第一个点到的普通话题），主人换了就带 `integrator`；后面再加人不偷偷改它。只点了负责人又没选时写“由管家归口”。协助方超过 3 位时发起前就提示，不发。
- **`stop` 的 `payload.collab`**：`topic_key` 是汇总方；只停这次协作排队和在跑的咨询轮和汇总方还没开跑的续接轮（`Collaboration.stop(by="web")`），汇总方自己的任务和各协助方别的工作不动，迟到的答复只留档。回执写停了几次咨询。已经做完或停过的回“没有要停的”（done）；找不到的 failed。不带 `collab` 的 `stop` 和从前一样。
- **`memory_fix`**：`{project_key 或 topic_key, entry_id, what, applies?}`，发件行带 `project_key` 或 `topic_key`（只一个），`payload` 也写一份。只认主人的专项（和 `forget` 一样在主人私聊里），经 `app/project_context.py` 的 `fix_memory`（`core/project_memory.py` 的 `fix`）：
  - `scope`：改适用范围或条件，`applies` 必填；`once`：改成只限当次的当前决定；`confirm`：确认为长期约定，只认主人，`asserted_by` 和 `level` 记 `owner`，`recorded_by` 是 `bridge`，出处是这次操作（`message_id` 为 `web-<op_id>`）。
  - failed 的情形：专项不认识或不在私聊里、条目已经不在、`what` 不对、`scope` 没写 `applies`、不是主人（“只有主人能改专项记忆”）；只带 `topic_key` 的回“话题记忆的纠正还不支持”（话题记忆还没有对应的纠正）。
  - “查看原文”按 `origin` 跳到那条消息或那道题，不是操作。
- **协作条目** `collab`（`key` 是协作 id；`app/web_collect.py`，只推主人私聊里的，和别的条目一样按 `rev` 只推变了的，全量对时可删）：

  ```text
  {key, root: {message_id, job?, words}, integrator: <话题 id>, helpers: [<话题 id>],
   state: open|done|cancelled, goal_rev: <字符串>, created_at, updated_at（秒）,
   asks: [{id, from: <话题 id>, to: <话题 id>, number: 1|2, state, words, reason, text,
           reply: {text, at, topic_key: <协助方话题 id>, seq?, evidence: [{text, topic_key, seq?}]} | null,
           late: {text, at} | null}]}
  ```

  - `state`、`words`（`ASK_WORDS` 的词）、`reason`（未接手、失败、到期、已取消时的原因）取 `core/collab.py` 和 `collab_records.view`；`from` 为空时填汇总方；`root.words` 是主人发起这次协作的那句话（截 600 字）。
  - `reply.evidence` 是一条 `{text: 证据级别的词（EVIDENCE_WORDS：原会话分叉、话题记录（无原会话））, topic_key: 协助方, seq?}`；`seq`（`reply.seq` 同）是协助方话题里那一轮的 `seq`，按证据里的任务号（`evidence.job_id`，没有就 `base.job_id`）对到那一轮，对不上（那个话题还没读到、那一轮不在最近 100 轮里）就省略，读到后下一次推补上。
  - 协作记录有变化时，汇总方和协助方的话题在下一次看时重建（标记和回执行才跟上）。
- **一轮的 `collab`**（`{key, role}`）：
  - 汇总方续接轮（消息 id `collab-<协作 id>-reply-<n>`，`core/collab.py` 的 `reply_message`）的主人行和回答行带 `role: "integrator"`。主人行是 Bridge 拼的长提示，`body` 和 `display` 都只推“（协作的答复到齐，接着汇总）”。正在跑、停了的续接轮也带。
  - 协助方话题多一行 `role: "event"`、`collab: {key, role: "helper"}` 的回执，“已协助 T3（看这次协作）”；咨询还排着队或在跑时是“正在协助 T3（…）”、`status` 为 `running`，没有一次答复时是“没能协助 T3（…）”；协助方没接手的（未接手）没有这一行。它的 `key` 是 `<话题>:collab-<协作 id>`，`seq` 是那时（这次协作发起或最后一次咨询结束时）协助方最近一轮的 `seq`，不超过这次推的 `last_seq`，所以不会被“删掉 `seq > last_seq` 的轮次”收走，也不和真实轮次的 key 冲突。它不改协助方的 `unseen`、`tone`、`board`、`round`、`last_seq` 和最近交付。管家的话题没有这一行。
- **回复这次协作**：引用协作里的一句、或点回执上的“回复这次协作”时带 `quote.collab`，话进那次协作，由它的汇总方接；在协助方的话题里不带引用另说一句，仍是对那个话题自己工作的话。
- **三层记忆**（专项条目的 `memory` 每条，`memory_version` 是一轮读到的记忆的版本，没有记忆时是空串）：
  - `layer`：`rule`（长期约定）、`decision`（当前决定）、`history`（历史记录；风格行是 `rule`、`kind` 为 `style`）。面板按这三层分组。
  - `part`：一轮带它的那一段，`rule`、`decision`、`reference`（待核对参考）；历史记录和风格行是 `null`。
  - `asserted_by`、`recorded_by`、`level`，含义同[来源](architecture.md#参与者交付与来源)；`said_by`（你说的、它总结的）和 `by`（`owner` 或 `lead`）只作来源标签。
  - `applies`：适用范围和条件（一句话，没写是空串）；`valid`：`active`、`done`、`superseded`（另带 `superseded_by`）、`void`。
  - `ref`：`project:<专项 id>:<条目 id>`，和一轮的 `memory_ids` 对得上；`carried`：成员话题的下一轮会不会带它（脱敏的话题只带开了脱敏的话题记下的）；`redacted`：这条在开了脱敏的话题里记下。
  - `origin`：`at`（记下的时刻），知道的另带 `message_id`（那条消息）或 `question`（那道题的记录）和它的 `item`、`index`，`topic` 和它的 `topic_number`，`job`，主人的原话 `quote`。
  - 话题记忆还没有推。

### 版本一览

| 版本 | 加了什么 |
| --- | --- |
| v4 | 话题的 `progress`、一轮的 `answers` 和 `failure` |
| v5 | 话题的 `tone` |
| v6 | 话题的 `board` |
| v7 | `settings` 条目 |
| v8 | 子任务是一步 |
| v9 | 问题的 `closed_at`、`closed_by` |
| v10 | 带 `failure` 的一轮 `status` 是 `failed` |
| v11 | 一轮的 `by`、`via`、`display`；话题的 `model_name`；专项的 `goal` |
| v12 | 话题的 `last_seq` |
| v13 | 成员话题的 `joined_at` |
| v14 | 脱敏页推原词 `terms` |
| v15 | 设置页补齐（设备、工作区、群、管家、脱敏记录、代答）；`dismiss` 操作 |
| v16 | `settings` 的 `tidy` 条目；`tidy_decide` 操作 |
| v17 | `settings` 的 `launch`；`launch` 操作 |
| v18 | 步骤 `label` 是纯文本 |
| v19 | 一轮的 `images` |
| v20 | 问题的 `context`、`extras`、`asked`、`restorable` 和 `closed_by` 的 `set_aside`；`answer` 的逐题不回答、`ask`、`aside`、`restore` |
| v21 | 话题的 `config`；`switch` 操作；`say` 的 `files` 和取附件的两个开放接口 |
| v22 | `settings` 的新话题、管家两页并成 `config`，加独立复核一段 |
| v23 | 管家那一轮的 `handed`、话题回答的 `relayed_at`（大厅） |
| v24 | `config` 的每一行加 `line`（卡片上并排的那一行，从 1 起；行序按卡片的排法：新话题 工作区、运行方式、脱敏，管家 工作区、脱敏、压缩阈值）；去掉新话题的“直接开工”行、`start_note`、`trusted`；`untrust` 下线 |
| v25 | `launch` 的 `files`（开新话题带附件） |
| v26 | `usage` 的 `history`：按天的用量和 7、30、90 天的合计（用量页） |
| v27 | 回答那一轮的 `ran_with` |
| v28 | `tidy` 的每条建议加 `project`（「去专项」） |
| v29 | 问题卡只剩“提交回答”和“不处理”：`answer` 带 `note` 时没答的题算不回答、`answers` 可空；`ask` 按 `skip` 处理；`extras` 只管“不处理”，不再推 `asked` |
| v30 | 专项条目加 `avatar`：网页与飞书卡片共用固定头像分配 |
| v31 | `collab` 条目；一轮的 `collab`；`say` 的 `to`、`integrator`、`quote`；`stop` 的 `collab`；`memory_fix` 操作；专项记忆的 `layer`、`part`、`by`、`ref`、`carried`、`redacted`、`origin` 和条目的 `memory_version`（`COVEY_COLLAB` 没开时没有前几项） |
| v32 | 回答那一轮的 `artifacts`：文件名、`link`、`size`、`error`、`uploading`（以前一直是空数组） |
| v33 | 一轮 `failure` 的 `labels`、`how`、`auto_retry`；`recover` 操作（检查并继续、看原因、拆小再试、停止自动重试，同任务卡的按钮） |
| v34 | `project_finish`、`project_stop`、`memory_undo` 操作；话题的 `revisit`、`owner_send`（`COVEY_REVISIT`、代发关着时没有）；回答那一轮的 `criteria`、`delivery`；`settings` 的 `ops` 和 `asks` 条目；`look.json` 的 `retired` |
| v35 | `revisit_cancel` 操作（网页上取消 Covey 定时回看）；话题 `revisit` 加 `set_at`、`running`（正在回看的也推了）；网页上的说法改成“Covey 将于 … 自动回看” |
| v36 | 专项负责人的 `config`，`switch` 接受负责人（只换模型、预算、脱敏）；`launch.models` 的 `bridge_tools`；负责人那一轮“换个模型”的 `how` 是 `switch`；`settings.config` 的 `lead`（专项负责人一段） |
