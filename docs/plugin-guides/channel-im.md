# 消息渠道与工作台聊天接入指南

本指南总结接入新聊天软件与工作台原生聊天页的通用工程实践（可对照开源参考实现 `plugins/wechat-ilink/`）。起步命令：

```bash
python3 -B bin/covey_plugins.py new acme-chat --template channel --name "Acme 聊天"
```

## 三层拆解与消息收发

接入聊天平台时，按职责把能力拆到三个正交能力槽，不要把所有逻辑揉进一个入口：

1. **`contributes.channel`（双向对话入口）**：只负责把收到的消息转成 `channel.receive` 通知交给宿主，并响应 `channel.send` / `channel.typing` / `channel.edit` / `channel.react` / `channel.unreact`。回合排队、追问路由、问题卡文本匹配与超长分段全部由宿主 `covey/app/channels/` 统一完成，插件不要重造回合等待循环。宿主读到 `channel.receive` 后交给这个渠道自己的线程按到达顺序逐条处理，不占读插件输出的线程，所以处理中回调同一个插件（加表情、回一句）能马上拿到回包；插件照常并发应答请求即可。
2. **`contributes.connector`（账号连接与读写动作）**：负责 `connector.status`、统一多步登录（`auth.*`）以及按需暴露的只读查询工具和受控写动作。
3. **`contributes.workbench`（`template: "im_chat"`）**：只在需要让使用者在 Covey 网页工作台里直接搜联系人、浏览私聊与群聊记录、回复消息时叠加声明；纯 1v1 机器人对话入口（例如 `plugins/wechat-ilink/`）只需 `channel` + `connector` 即可。

## 并发安全的 NDJSON 通信框架

宿主 `PluginRpcClient` 支持在途并发 RPC，但标准输出只有一条管道。子进程插件必须守住以下规则：

1. **主读循环禁止直接做慢 IO**：主读循环只负责逐行解帧与路由；在读循环里同步执行 HTTP 请求或文件下载会堵死后续 `ping` 心跳，导致宿主 3 击误杀重拉。
2. **串行状态、并发业务**：`initialize`、`shutdown`、`auth.*`、`config.update`、`connection.resumed` 与写操作保持串行；心跳 `ping`、拉会话、拉消息、搜联系人、下载媒体等读操作提交到有界 `ThreadPoolExecutor`（建议 4 到 8 路）并发执行。
3. **单一写锁与帧上限**：所有写入 `sys.stdout` 的帧统一经过一把 `threading.Lock`，防止多线程输出 JSON 帧交错；单帧严格小于 4 MiB。
4. **握手门禁与 `python -I` 兼容**：完成 `initialize` 前收到的业务请求一律返回 JSON-RPC 错误（如 `-32600`）；加载同目录辅助模块必须使用 `importlib.util.spec_from_file_location` 或包相对导入，不能依赖当前目录隐式进入 `sys.path`。

## 多步登录、单活锁与防脏写

1. **统一登录状态机**：通过 `auth.start` / `auth.poll` / `auth.submit` / `auth.cancel` / `auth.logout` 对接宿主状态机，步骤类型限定为 `qr`、`scanned`、`pin`、`fields`、`external_verify`、`device_code`（所有数字验证码统一归为 `pin`，绝不记入日志）。外跳链接或设备码域名必须写入 `permissions.network_hosts`。
2. **单活与让步**：同一账号的长连接或长轮询必须使用非阻塞文件锁（`fcntl.flock`）保证本机单活，避免双连互相顶号或重复消费消息；替代内置渠道时通过 `channel.yields` 声明让步关系，由宿主先停旧再启新。
3. **登出代际号与清缓存**：退出登录、被顶号或切换账号时，立即递增内存里的代际号（丢弃旧账号仍在途的回调写回），并清空内存热缓存与已下载图片缓存，杜绝跨账号串数据。
4. **登录失效信号**：遇到不可恢复的会话失效时，发送 `channel.status`（`state: "needs_auth"`）或以退出码 `3`（`EXIT_AUTH`）退出，宿主会暂停退避重拉并提示重新登录。
5. **退出要插件确认**：设置页点退出时，宿主先把启用中的插件拉起来（`on_call` 插件闲置被回收后也一样）再调 `auth.logout`，插件回成功后才清宿主这边的凭据、显示已退出。插件清不掉自己的登录资料时回 JSON-RPC 错误或 `{"ok": false, "error": "原因"}`，宿主把原因报给用户并保留登录；`auth.logout` 只等 5 秒，删大目录这类慢活放后台做。没实现 `auth.logout` 的插件，宿主只清自己这边。

## 三态回执、幂等与纯文本降级

1. **显式三态 `outcome`**：`channel.send` 与 `channel.edit` 必须显式返回 `outcome` 为 `SENT`、`NOT_SENT` 或 `UNCERTAIN`（不能只返回裸 `{"ok": true}`）。网络超时后不确定对端是否已收到时必须报 `UNCERTAIN`，由宿主停手防重发；明确未发出时返回 `NOT_SENT` 并标明 `retryable` 和 `error_code`。
2. **基于 `ref` 的幂等键**：宿主重试时会保持同一个 `ref` 不变，插件可用 `ref`（分段时追加分段号）派生上游平台幂等键，避免网络抖动造成重复消息。
3. **入站去重与防回声**：入站维护 200 到 300 条滑动窗口去重；过滤机器人或非人类系统发言；使用者自己从手机或桌面端发出的消息只触发工作台静默刷新，绝不增加未读红点或唤醒管家。
4. **媒体超限诚实告知**：遇到超大图、不支持的文件类型或未转写的语音时，在入站事件的 `unsupported_media` 或正文中明确说明，绝不静默丢弃。
5. **纯文本降级**：在 `contributes.channel.capabilities` 中如实声明全部支持项（键名须严格属于 `ChannelCapabilities` 允许集合，由校验规则 `V03` 强制核对）。将 `format: "plain"`、`max_text`、`asks: "text"`、`rich_cards: false` 交给核心 `covey/app/channels/plain_presenter.py` 统一处理围栏安全切分与文本审批，插件只在平台有特有渲染缺陷时做最小清洗。
6. **冒名账号渠道与外部会话隔离**：若插件以用户本人账号发信（而不是独立机器人 1v1 私聊），应在 `contributes.channel.capabilities` 声明 `"impersonates_owner": true`，并在 `channel.receive` 上报 `audience`（`"self"` 表示与自己对话的自聊会话，`"external"` 表示与他人私聊或群聊）和 `chat_title`（来源会话标题）。宿主据此在外部会话里自动隔离等待确认、高危提问、代发草稿、停止和报错等中间态（私密落官方机器人私聊或网页工作台），只在任务彻底完成后把最终答复发回原会话，且仅对 `kind="answer"` 的最后一段附一次尾标，插件不要重复追加尾标。

## 工作台原生聊天与页面模板

若渠道插件叠加了 `contributes.workbench`（支持 `im_chat`、`inbox_source`、`external_link`、`list_detail`、`dashboard` 5 种受控模板，禁用任意 HTML/iframe），实现 `im_chat` 时应遵循 4 条体验基线：

1. **消息严格从旧到新**：`im.messages` 必须按时间从旧到新返回，且 `latest_msg_id` 取末条消息；即使上游平台接口默认按最新倒序翻页，也须在插件层翻转后再返回。
2. **热缓存与限流让路**：会话列表、消息和联系人读取建议采用本地热缓存（新鲜期直返；短时间过期先返旧数据再后台刷新；收到实时事件标脏的会话不返回旧缓存；同键并发请求合并去重），预热会话数设硬上限并在上游限流时主动让路。
   - 用户在页面上点刷新时 `im.chats` 会带 `force_refresh: true`：这一次跳过新鲜期直接重拉上游（可以设几秒冷却防连点）；回包可带 `summary`（按全部会话算的未读、@我等计数，蛇形命名、非负整数），页面用它画页签数字。
3. **安全看图协议 `im.media`**：图片下载到插件专属数据目录的 `media-cache/` 子目录，限制单图大小上限（建议 20 MiB）、只放行 PNG/JPEG/GIF/WebP、使用分段锁避免同一张图并发重复下载、单次下载超时（如 25 秒）严格小于宿主 30 秒 RPC 超时，并定期按容量与天数做 LRU 清理。
   - 图片请求带 `variant`：`thumb`（聊天气泡用，宿主只拿它做 480 px 缩略图）或 `full`（使用者打开大图时才要）。`thumb` 时尽量取平台给的缩略档（长边 720 px 上下就够），不要为一个气泡下原图；平台没有缩略档时退回原图也能用。`full` 给原图。不认 `variant` 的旧插件照旧给原图，宿主照常显示。
   - 缓存按资源键存、不带消息 id：同一张图被转发到别的会话不该再下一次。宿主也按资源键记住每张图在网页上的编号，已知的不再调 `im.media`。
4. **只读绝不改已读红点**：声明 `read_never_marks_read: true` 时，浏览会话、翻页、查群成员和看图均不得调用任何会清除平台已读红点的接口，只通过 `workbench.dirty` 通知工作台静默刷新。
5. **话题群卡片与统一话题抽屉（`topic_threads`）**：声明 `topic_threads: true` 时，通过 `im.threads` 返回话题列表（每条含 `thread_id`、`root_message`、最多 5 条 `preview_replies` 与可选 `system_notices`），通过 `im.thread_messages` 返回话题主贴与按位次正序排列的全量回复；发新话题复用 `im.send(topic_title)`，话题内回复复用 `im.reply(thread_id, sync_to_chat)`，并在插件侧按群模式校正上游线程标记。
6. **纯本地消红点（`local_mark_read`）**：声明 `local_mark_read: true` 时，`im.mark_read` 只更新插件本地已读游标并折算有效未读与全局非静音未读总数 `total_unmuted_unread`，严禁向原平台发送任何已读回执；更新后经 `workbench.dirty` 与回执刷新侧栏角标。

## 聊天互动：合并转发、表情图、已读状态、转发、撤回与编辑

`im_chat` 入口可以再声明下面这些能力位（都是可选布尔，不声明就当没有）。网页只在入口声明了对应能力时才出相应的按钮；能力位声明了、插件却没实现方法（回 `-32601`）时，宿主给网页回 `error_code: "unsupported"`，网页按“不支持”处理，不当成出错。

| 能力位 | 网页动作 → 插件方法 | 读还是写 |
| --- | --- | --- |
| `merge_forward_detail` | `im_merge_forward` → `im.merge_forward` | 只读 |
| `emoji_assets` | `im_emojis` → `im.emojis` | 只读 |
| `message_read_state` | `im_read_state` → `im.read_state` | 只读 |
| `search_in_chat`、`search_remote_messages` | 沿用 `im_search`（带 `chat_id` 只搜这个会话、`include_remote` 搜平台远端） | 只读，只是告诉网页可以出这两个入口 |
| `forward_message` | `im_forward` → `im.forward` | 写 |
| `recall_own_message` | `im_recall` → `im.recall` | 写 |
| `edit_own_message` | `im_edit` → `im.edit` | 写 |

1. **合并转发详情（`im.merge_forward`）**：参数 `{chat_id, msg_id}`，回 `{title?, messages, truncated?, depth_limited?}`。`messages` 每条和 `im.messages` 里的消息同一个结构、按从旧到新排，宿主同样清洗卡片、富文本和链接；里面再套的合并转发照样给 `summary_card`（`variant: "forward"`），网页点开时再调一次。嵌套太深不再往下展开时给 `depth_limited: true`，条数太多只给了前面一部分时给 `truncated: true`。
2. **表情图（`im.emojis`）**：参数 `{keys}`，一次最多 64 个，key 就是消息里表情回应 `reactions[].key` 和富文本 `emotion` 片段的 `key`。插件把图存进自己的数据目录，回 `{emojis: [{key, file_path, size_bytes?, label?}]}`；宿主按 `im.avatars` 的同一套规矩核验路径、只传缩略图（网页端把不超过 32 KiB 的小图直接存库，不另开图片代理），回执只给 `{emojis: [{key, image_id, label?}], missing}`。和头像一起走 `plugin-avatar` 车道，不挡点击类读和聊天大图。
3. **已读状态（`im.read_state`，只读）**：参数 `{chat_id, msg_ids?, detail_msg_id?, cursor?}`。带 `msg_ids`（最多 50 条）时回 `{states: [{msg_id, read_count, unread_count, total_count?, all_read?}]}`，宿主只留问到的消息、计数必须是非负整数；带 `detail_msg_id` 时回这条消息的 `{read_users, unread_users, next_cursor?, has_more?}`（成员是 `{id, name, avatar_key?}`，每页最多 200 个，宿主多出来的截掉并标 `truncated`）。这是查询，**绝不能**为了查已读而给原平台发使用者自己的已读回执；查一页消息的人数走 `plugin-poll` 车道，点开看成员走 `plugin-read`。消息本身也可以直接带 `read_state`（同样的计数结构），网页先画它，需要时再查。
4. **转发（`im.forward`，写）**：参数 `{chat_id, msg_ids, target_chat_ids, mode, comment?, client_msg_id?}`，`msg_ids` 最多 50 条、`target_chat_ids` 最多 10 个，`mode` 为 `single`（每条单独转）或 `merge`（合成一条合并转发），`comment` 是随转发附的一句话（最多 1000 字）。回执和 `im.send` 一样是三态 `outcome`（可带 `msg_ids`、`sent_count`、`failed_count`）；网络超时等说不清有没有转出去的一律回 `UNCERTAIN`，宿主不会自动重试。可以用 `client_msg_id` 做插件这边的幂等键。
5. **撤回、编辑自己的消息（`im.recall`、`im.edit`，写）**：参数分别是 `{chat_id, msg_id}` 和 `{chat_id, msg_id, text, mentions}`（`text` 非空、最多 12 KB）。回 `{ok, msg_id?, deleted?, error_code?, error_text?}` 和 `{ok, msg_id?, message?, is_edited?, error_code?, error_text?}`，`message` 是改完后的那条消息（同 `im.messages` 的结构）。插件自己确认这条是使用者本人发的、还在平台允许的时间窗里，不是就回 `ok: false` 并写明原因（比如 `error_code: "not_own_message"`、`"window_expired"`）；明确没做成的报 JSON-RPC `-32006`，做没做成说不清的（超时、崩溃）宿主一律回 `error_code: "uncertain"`，网页提示去原会话核对，不自动重试。只撤回、编辑使用者自己的消息，不提供删除别人的消息或改别人已读状态的能力。
6. **消息上的可选字段**：`im.messages`、`im.thread_messages`、合并转发详情和发送回执里的消息可以多带 `thread_preview`（话题根消息下最新的回复，宿主最多留 2 条，每条 `{msg_id?, sender_name, avatar_key?, text, created_at?}`，`text` 超过 200 字截断加省略号；回复总数照旧看 `reply_count`）、`is_thread_root`、`read_state`、`can_edit`、`can_recall`。三个布尔字段只有真为 `true` 才留，网页只在 `can_edit` / `can_recall` 为 `true` 时出编辑、撤回按钮。
7. **搜索命中跳到上下文**：`im.search` 的消息命中可以带 `position`（这条消息在会话里的位次，网页打开会话时当 `im_messages` 的 `around_pos`）和 `source`（`local` 本地缓存命中、`remote` 平台远端命中）；宿主只留正整数的 `position` 和这两个值的 `source`，旧插件给的 `pos`、`match_source` 照旧放行。
8. **权限确认**：`forward_message`、`recall_own_message`、`edit_own_message` 和 `send_image`、`send_file` 一样计入权限摘要（只在声明为 `true` 时计入，旧插件摘要不变），新版插件第一次声明其中任何一个时，升级会停下来请使用者确认扩大的权限。只读的几个能力位不影响权限摘要。

## 会话标记、音视频、资料卡与置顶免打扰

数据约定 v93 起，`im_chat` 入口还可以声明下面这些能力位（可选布尔，不声明就当没有），规矩和上一节一样：没声明的入口对应动作回 `unsupported`，声明了却没实现方法（`-32601`）也回 `unsupported`。

| 能力位 | 网页动作 → 插件方法 | 读还是写 |
| --- | --- | --- |
| `link_preview` | `im_link_preview` → `im.link_preview` | 只读 |
| `emoji_catalog` | `im_emoji_catalog` → `im.emoji_catalog` | 只读 |
| `chat_info` | `im_chat_info` → `im.chat_info` | 只读 |
| `user_profile` | `im_user_profile` → `im.user_profile` | 只读 |
| `set_chat_pin` | `im_set_pin` → `im.set_pin` | 写 |
| `set_chat_mute` | `im_set_mute` → `im.set_mute` | 写 |

1. **一页消息旁边的标记**：`im.messages` 最新一页（整页和增量）可以带 `thread_activity`：比这一页最新一条更新、只在话题里的回复，按话题合并，最新的在前，最多 3 组；没有时给空列表（页面整体替换，空的就收起提示）。每组必有 `root_msg_id`、`thread_id`（平台没有话题号的单聊话题，用根消息的编号，`im.thread_messages` 要能按它读）、`root_title`（根消息第一行，根不在本地时用最新回复第一行），可带 `latest_msg_id`、`sender_id`、`sender_name`、`summary`、`created_at`（秒）、`new_reply_count`、`reply_count`。往前翻的历史页和话题群不用带。回包还可以带 `effective_read_pos`（进会话前读到哪条的位次）和 `at_me_pos`（最新一条没读的 @我 的位次），都是非负整数，和消息的 `position`（正整数）同一套位次。
2. **消息上的新字段**：附件可带 `transcript`（语音自带的转写，宿主最多留 4000 字）、`cover_key`、`cover_width`、`cover_height`（视频封面，`cover_key` 要能用 `im.media` 的 `kind: "image"` 取到）；摘要卡、链接卡可带 `doc_type`（小写细分类型，如 `docx`、`sheet`、`bitable`、`wiki`）、`icon_key`、`cover_key`；表情回应的 `users` 宿主留 20 个名字。会话行可带 `last_message_in_thread: true`。
3. **语音和视频（`im.media`）**：`kind` 多 `audio`、`media`，和 `file` 一样存进插件数据目录、回 `{file_path, file_name?, mime_type?, size_bytes?}`，宿主核验后走分片上传；`mime_type` 尽量给真实类型（如 `audio/ogg`、`video/mp4`），浏览器能播的才会在页面里直接放。只解消息自带的转写，不要为了转写去调平台的语音识别写接口。
4. **链接预览（`im.link_preview`，只读）**：参数 `{chat_id, items: [{url, msg_id?}]}`，一次最多 50 条，是页面上滚进视野的链接；回 `{previews: [{url, msg_id?, card}]}`，`card` 是 `variant` 为 `link` 或 `doc` 的摘要卡。宿主只留问到的链接，没给的进 `missing`。**不要**在后台批量扫会话去预取，每次只答这一批；慢的预览接口自己做短时缓存。
5. **表情面板（`im.emoji_catalog`，只读）**：回 `{groups: [{id, title, emojis: [{key, label}]}]}`，key 和表情回应的 key 同一套，图照旧走 `im.emojis`。宿主最多留 32 组、1200 个表情。
6. **会话资料与资料卡（`im.chat_info`、`im.user_profile`，只读）**：`im.chat_info` 参数 `{chat_id}`，回 `{chat: {name?, description?, avatar_key?, member_count?, owner_id?, owner_name?, announcement?}}`，`announcement` 是 `{text?, url?, updated_at?, updater_name?}`：文字公告给 `text`，文档公告只给链接，**不要**为了显示去打开或预读文档（可能触发文档升级或已读）。`im.user_profile` 参数 `{user_id, chat_id?}`，回 `{profile: {name, en_name?, alias?, avatar_key?, department?, job_title?, signature?, status_text?, is_bot?, can_dm?}}`；宿主不收邮箱、手机号这类字段。这两个接口平台上往往要一秒左右，插件自己按人按会话做短时缓存。
7. **置顶、免打扰（`im.set_pin`、`im.set_mute`，写）**：参数 `{chat_id, pinned}`、`{chat_id, muted}`，改的是使用者自己在原应用里的会话列表，不能带出任何已读回执。回 `{ok, pinned?}` / `{ok, muted?}`（改完以后的状态）；明确没改成回 `ok: false` 带 `error_code`、`error_text`（如置顶数到上限），说不清改没改成的（超时、崩溃）宿主一律回 `error_code: "uncertain"`，不自动重试。
8. **权限确认**：`set_chat_pin`、`set_chat_mute` 和发图、转发、撤回一样计入权限摘要，新版插件第一次声明时升级会停下来请使用者确认；四个只读能力位不影响权限摘要。给他人消息点表情回应、标未读都会改动别人看得到的状态，核心不提供这类动作。

## Markdown 发送、撤回时限、资源筛选与卡片版式

数据约定 v95 起，`im_chat` 入口还可以声明下面三个能力位（可选布尔，不声明就当没有），没声明的入口用到对应选项或动作时宿主回 `unsupported`，一个字也不发给插件。

| 能力位 | 管什么 | 读还是写 |
| --- | --- | --- |
| `send_markdown` | `im_send`、`im_reply`、`im_edit` 带 `format: "markdown"` | 写（发消息本身已在权限里，不另计权限摘要） |
| `search_filters` | `im_search` 带 `sender_ids`、`time_from`、`time_to`、`attachment_types` | 只读 |
| `chat_resources` | `im_chat_resources` → `im.chat_resources` | 只读 |

1. **Markdown 发送**：页面要按 Markdown 发时，`im.send`、`im.reply`、`im.edit` 的参数多一个 `format: "markdown"`；按纯文本发时不带这个键，没声明 `send_markdown` 的旧插件收到的参数和以前一样。插件把加粗、斜体、删除线、行内代码、代码块和带文字的链接（方括号里写文字、圆括号里写地址）换成平台自己的富文本格式发出，不认的写法照原样当文字发，宁可少一种样式也不要把消息发坏。回执和纯文本一样。
2. **撤回、编辑时限**：`im.messages`、`im.thread_messages` 的回包可以带 `recall_window_seconds`、`edit_window_seconds`：平台现在的设置里，发出后多少秒内还能撤回、编辑（0 是不限时，宿主最多认 30 天）。平台设置读起来慢的，插件自己缓存几分钟；读不到就不带，页面照旧看每条消息的 `can_recall`、`can_edit`。
3. **搜索筛选（`im.search`）**：声明 `search_filters` 后，参数可能多 `sender_ids`（最多 10 个人）、`time_from` / `time_to`（秒级时间戳）、`attachment_types`（`file`、`image`、`video`、`audio`、`doc`、`link` 里的几个），带了筛选条件时可以不给 `query`（页面给的空串宿主不往下传）。插件要么照这些条件筛，要么不声明这个能力位：声明了却不筛，页面会把不相干的结果当成筛过的。
4. **会话资源（`im.chat_resources`，只读）**：参数 `{chat_id, kind, query?, cursor?, limit?, sender_ids?, time_from?, time_to?}`，`kind` 是 `file`（文件）、`media`（图片和视频）、`doc`（文档）、`link`（链接），`limit` 最多 50。回 `{items, has_more?, cursor?}`，从新到旧；每项必有 `msg_id`（页面点它跳回原消息）、`kind`（`file`、`image`、`video`、`audio`、`doc`、`link`）和 `title`，可带 `sender_id`、`sender_name`、`created_at`、`url`（只留 http 和 https）、`resource_key`（用 `im.media` 取）、`thumb_key`、`size_bytes`、`mime`、`doc_type`。只在使用者打开这一页时查，不要在后台扫会话预取；平台的资源搜索接口慢，插件自己做短时缓存。
5. **卡片版式**：结构化卡片 `card` 多了几样东西，旧插件不给照旧能画：
   - 分栏 `columns` 的每一列可带 `width`（`auto` 按内容宽、`weighted` 按 `weight` 分、16 到 600 的整数是像素）、`align`（`left`、`center`、`right`）和 `valign`（`top`、`center`、`bottom`）。
   - 新块 `rich`：`{type: "rich", blocks}`，`blocks` 和消息的 `rich_blocks` 同一个结构；里面的文字片段可带 `tone`（卡片色调里除 `default` 以外的颜色），另有行内标签片段 `{type: "tag", text, tone?}`。平台卡片里带颜色的字、行内彩色标签用它，不要塞进 Markdown 的 HTML 标签。消息的 `rich_blocks` 也认这两样。
   - 卡片里的文字（标题、Markdown、备注、表格、按钮等）只按插件登记的密钥脱敏，不再套通用的 `token=`、`Bearer` 那套规则：那套规则是给日志用的，用在聊天内容上会吃掉代码段的右反引号，后半张卡全变成代码样式。插件自己的凭据照旧要登记成密钥。
   - 一张卡最多 60 个块，分栏、面板、容器本身不占名额，只数它们里面的内容；卡片最后一块是按钮行（`actions` 块，或里面只有按钮行的分栏、容器）时，宿主先留住它，超出块数或 16 KiB 时从它前面的内容往回截，截掉的地方补一句提示，按钮行始终在最后。
   - 图片块的 `image_id` 不由插件给：宿主按 `resource_key` 补上网页已有的图片编号，合并转发展开里的图也一样。
6. **消息上的 Covey 话题状态（宿主补的，插件不用管）**：使用者在插件的会话里用 `/agent` 开的直答话题，它的那条消息和答复消息上，宿主会叠一个 `covey_topic`（话题编号、T 号、状态词、颜色、能不能打开），页面在消息下面画状态，点开在旁边打开这个话题，只能看和停，不能从网页往里写。插件发答复时回的 `message_id` 要和之后 `im.messages` 里这条消息的 `msg_id` 一致，宿主才认得出它。

## 卡片排版字段（数据约定 v96）

数据约定 v96 起，结构化卡片 `card` 可以多带一些排版字段，让网页画得更像平台里的原卡：头像是 28 像素的小圆图而不是撑满一行的大图，“你问”这类折叠区没有边框，话题号是实心徽章，手机上头像那一行不折成一列。字段全部可选，不给就照以前画；完整字段表见 [web.md 数据约定 v96](../web.md#数据约定-v96机器人卡片的排版字段)。

1. **只写样子，不搬平台的字段名**：宿主只认中立的名字（`density`、`borderless`、`icon_position`、`wrap`、`size` 这类），插件在自己那一侧把平台的写法换成它们，比如平台的紧凑卡片给 `density: "compact"`，“跟在文字后面的箭头”给 `icon_position: "inline"`，“不随宽度换行的分栏”给 `wrap: "never"`。不认识的键宿主直接丢掉，不会传给网页。
2. **超出范围的值整项不要**：宿主按 [web.md](../web.md#数据约定-v96机器人卡片的排版字段) 里写的范围校验（图片 12 到 600 像素、圆角 0 到 32、容器高 16 到 120、列宽 8 到 600 等），超出范围或类型不对的这一项去掉，不会帮你夹到边上。平台给的是小数或 `"28px"` 这种写法的，宿主会换成整数像素。
3. **卡头链接单独给**：点卡头要去的地方给顶层的 `header_url`，没有就不给，不要拿底栏按钮或会话本身的链接充数。容器整块可点给容器的 `url`。两者和别的链接一样只留 http、https 和 mailto。
4. **图片画多大和原图多大分开**：`width`、`height` 是卡片要求画多大，平台写死了尺寸（头像、图标）才给；`natural_width`、`natural_height` 是原图大小，插件知道就给，不知道宿主会在网页已有这张图时补上，插件给了的宿主不改。
5. **嵌套到 6 层**：分栏、面板、容器往里套最多 6 层，再深的截掉并标 `truncated`。插件自己的解析层数也放到 6，截断时只标 `truncated`，不要再往正文里另插一句提示，否则网页上会出现两遍。

## 上线前一致性验证

渠道插件合入或打包前，务必跑通黑盒一致性检验：

```bash
python3 -B bin/covey_plugins.py validate plugins/acme-chat
python3 -B bin/covey_plugins.py test plugins/acme-chat
python3 -B bin/covey_plugins.py test plugins/acme-chat --conformance
```

`--conformance` 会以 `python -B -I` 启动真实子进程，依次验证握手前拒绝请求、`initialize` 返回 `ok: true`、畸形 JSON 返回 `-32700`、未知方法返回 `-32601`、`channel.send` 返回合法三态 `outcome`、2 路并发 `ping` 在 2 秒内回包，以及收到 `shutdown` + EOF 后 5 秒内以退出码 0 退出。
