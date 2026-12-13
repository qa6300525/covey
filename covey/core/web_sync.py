"""网页工作台同步的数据 (docs/web.md, COVEY_WEB=1): the config, the four kinds of items pushed to the web page, the
ledger of the operations fetched from it and the topics the page fetched back (``fetched``). Pure functions and two small files; no
request is made here (app/web/web_sync.py asks, app/web/web_ops.py does what the page asked for).

- ``COVEY_WEB_CONFIG`` names a JSON {base_url, key_file, push_seconds, poll_seconds, page_url}: the key is read from ``key_file`` alone and
  never stored in the config object's repr, a log line or a record. ``page_url`` (optional): the address the owner opens the page at,
  for the cards' 打开 Covey (``page_url``); without it the cards are as they were.
- Items: ``project``, ``topic``, ``turn``, ``question``, ``collab`` (COVEY_COLLAB=1 only: one collaboration, app/web/web_collect.py) (the contract's fields, in Chinese words for states) and one ``settings`` (the 设置
  card's tabs, app/web/web_settings.py); ``rev`` is the hash of an item's data, so only what changed is pushed. A batch is at most ``BATCH_ITEMS`` items and,
  to a page that says nothing of its limits, ``BATCH_BYTES`` bytes; a page of data contract v44 says them (``limits`` in its answers, ``limits_of``)
  and gets larger batches and images (``batch_bytes``, ``image_bytes``).
- The ledger (``<state>/web/inbox.json``): an operation's op_id and seq are written before it is done, so a restart does not do it
  twice; an operation found "received" without a result is not done again (rule 6 of AGENTS.md: a write is not replayed).
- Two optional parts of the sync contract a page may know (an older page ignores both, nothing breaks): ``/sync/inbox?skip=<seqs>``
  (``skip_param``: the operations still being done here, SKIP_MOST at most, are not handed out again, so the inbox asks again at once
  instead of waiting for them, K6), and ``items`` in the body of ``/sync/ack`` (ACK_ITEMS_MOST items and ACK_ITEMS_BYTES at most,
  ``ack_fits``): what an operation changed rides on its acknowledgement, written by the page before the outbox row turns done (K5); a
  page that knows it answers with ``items_upserted`` when it wrote them, ``items_error`` when it did not (``ack_took``, ``ack_knows``),
  and a page that knows ``skip`` answers the inbox with ``skipping: true``.
- What an older page does not say (``limits``, ``skipping``, ``items_upserted``) is probed for, not assumed: the data contract
  handshake (``CONTRACT_VERSION`` in the ``settings`` item, ``contract_of`` an answer's) tells when every page in use is new enough
  that a probe's fallback can go (docs/compat.md 弃用预告).
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from covey.core import env as cenv, file_cache
from covey.core.locks import resource_lock
from covey.core.state import read_for_write, read_object, write_json

# The data contract this Covey speaks (docs/web.md 数据约定 v101: 设置条目 ``config`` 多 ``autonomy_v2``（托管的周期时段、临时窗、
# 全部暂停、三档程度和范围，此刻生效 ``now``），发件 ``settings`` 多 ``{what: "autonomy", op}``，问题条目和托管账本多 ``auto_advance_level``、
# ``auto_advance_label``（账本是 ``level``、``label``），``config.autonomy`` 过渡期照旧；v100: 问题卡的回答 ``answer`` 可带 ``files`` / ``reuse_images``，同 ``say`` 的，
# 存进话题的 incoming_media 交给模型，只传附件不写字时单题以附件摘要作答；回答那一轮多可选 ``attachments``（附件摘要行），答题表外单独画；
# v99: ``settings`` 新增 ``usage_report`` 条目（用量战报六期的脱敏快照、
# 挑中的配色文案和成稿，app/panels/usage_report.py，``REPORT_FROM``），网页 ``GET /api/usage/report`` 读它；
# v98: 编号总账，settings 条目 ``topic_ledger`` 只带各行的个数，
# 网页用 ``GET /api/ledger`` 读，看板把话题数和最新 T 号对上；
# v97: 改写过的长回复，回答轮次的 ``body`` 是完整原稿（以前是飞书上那份简版
# 加灰字尾注），可选 ``plain_body`` 是飞书上那份大白话简版、不带尾注，同样按 BODY_BYTES 截；旧网页不认它，照旧只画 ``body``；
# v96: 机器人卡片的中立排版字段，全部可选——卡片顶层 ``density`` / ``header_url``，
# 图片的显示尺寸、裁切、圆角、紧凑、能否点开大图和原图宽高，文字块字号，面板无框与箭头位置，容器边框、实心、内边距、圆角、宽高和整块链接，
# 分栏列宽放宽到 8 px 与列内边距、块间距、窄屏不折行和底色，分割线间距，按钮的文字样式、大小、铺满、占位文案与多行输入；卡片嵌套放到 6 层；
# v95: 聊天插件消息上叠加直答话题的 ``covey_topic``（状态词、能否打开），网页可取回、查看和停止
# 插件会话里开的直答话题（OUTSIDE_TOPIC_OPS）；代发草稿多 ``target_chat_id`` / ``target_open_id``，代答页联系人多匹配键和拦下的建议回复 ``held``；
# ``im_send`` / ``im_reply`` / ``im_edit`` 可选 ``format``（能力位 ``send_markdown``），``im_messages`` 带 ``recall_window_seconds`` /
# ``edit_window_seconds``，``im_search`` 可按发送人、时间、附件类型筛（``search_filters``），新增只读 ``im_chat_resources``（``chat_resources``）；
# 卡片分栏多 ``width`` / ``align`` / ``valign``，新块 ``rich``（带色调的文字和行内标签），卡片文字只按插件登记的密钥脱敏，末尾按钮行先保住；
# v94: 网页签（``settings`` 的 ``browser`` 条目，见下面 BROWSER_FROM）；
# v93: 聊天插件消息多 ``position``、语音转写和视频封面，``im_messages`` 带
# ``thread_activity``、``effective_read_pos``、``at_me_pos``，新增只读 ``im_link_preview``、``im_emoji_catalog``、``im_chat_info``、
# ``im_user_profile`` 与写 ``im_set_pin``、``im_set_mute``，``im_media`` 认 ``audio``、``media``，发件新增只读 ``im_assist``（聊天区 AI 摘要与拟回复）；
# v92: 交付进度与网页版本，``settings`` 的 ``upgrade`` 条目多可选 ``pipeline``
# （core/delivery_pipeline.py view，<=16 KiB，旧网页不认就丢掉），网页服务端的 /sync 应答多 ``web_rev``（构建它的核心提交）、``web_build``
# 和 ``stale_tabs``（最近还在轮询的旧构建标签页数），Bridge 记进 <state>/web/peer.json（``peer_of``、PEER）；v91: 聊天插件取图分档（``im_media`` 的 ``variant``）、
# 回执带图片编号；v90: 回答轮次 ``canvases`` 新增结构化原生宽屏视图（``CANVAS_NATIVE_FROM = 90``，``kind: "native"`` + ``spec`` 支持流程图、ECharts 数据图与可排序筛选排查对比表，不走 iframe、不执行模型代码；旧网页 <90 继续回落静态 PNG）；v89: 回答轮次可选带 ``canvases``（``CANVAS_FROM = 89``，每轮最多 4 份、单份源码 <=48 KiB、每轮总计 <=64 KiB），携带 ``covey figure`` 校验签发的响应式 HTML 片段供网页端隔离沙箱宽屏渲染、分屏展开与深浅色同步，飞书卡片与分享继续用已同步 PNG；v88: 一轮的产物多 ``key``（core/checkpoint.py artifact_key）和本机还没传上的普通文件的
# ``size``，发件箱新增只读 ``artifact_fetch``（单走 ``artifact-read`` 车道），按任务自己的产物清单反查文件，回执 ``data`` 带
# ``text`` / ``image`` / ``file`` / ``fallback`` 四种之一；v87: 聊天插件能力扩展 send_image/send_file/media_file_read/rich_card/pinned_expand，
# im_send/im_reply 复用 /api/uploads 放行最多 9 个 files 并允许空正文（Bridge 重组落盘至插件临时目录仅传本地路径、超时 90s、用完清理），
# im_media 扩展 kind="file" 经 uploads 分片通道下载普通文件，im_messages 预算提至 160 KiB 并放行平台中立结构化 card（单卡 16 KiB）与 summary_card，
# im_chats 放行 pinned_total，搜索放行 avatar_key 与 match_source；v86: 聊天会话行对标常见聊天软件，会话行可选 ``avatar_key``、``pinned``、``mention``、
# ``last_sender_name``、``member_count``，列表可带文件夹行（``row_kind: folder``）和 ``folder`` 参数，筛选多 ``unread``、``mention``，只读动作
# ``im_avatars`` 批量换头像走 ``plugin-avatar`` 车道；v85: 聊天插件看图，入口能力 ``media_read``、附件 ``resource_key``、只读动作
# ``im_media`` 走 ``plugin-media`` 车道、聊天页静默轮询走 ``plugin-poll`` 车道；v84: 「账号与额度」每个来源多可选 ``status``、``warning``、``stale``，
# 页面在组名下一行灰字写来源自己附带的提醒，降级或失败时留下的旧读数变灰；v83: 纯「管家」与独立「全部动态」拆分及跨端分房已读水位：
# ``turns.data`` 新增可选 ``home_room``、轮次冻结 ``turn_project_key``、与飞书提醒解耦的 ``feed_scopes``、统一排序时间戳 ``room_at``、
# 持久化 ``handoff_ref`` 与负责人语义汇报去重标记 ``feishu_deduped``，保留原 ``relayed_at``；发件箱 ``say`` 支持可选 ``target_room`` 与
# ``from_activity``；服务端 ``GET /api/room`` 按 ``scope=butler|lead|activity`` 拆三路并新增 ``PUT /api/room/read`` 与快照 ``room_reads``/``room_unread``；
# v82: 旁栏精读笔记与飞书云文档打通，``topic`` / ``project`` 新增可选轻量
# ``note_meta`` 摘要，发件箱新增单一 ``note_op`` 动作承载 fetch/save/doc_create/doc_bind/doc_sync，经瞬态回执 ``data`` 返回并按 K5 刷新；
# v81: 工作台通用 App 与聊天插件入驻契约，``plugin:index`` 轻量投影
# ``workbench[]`` 与内存 ``badge``/``dirty_rev``，新增 7 个读 ``plugin_op``（``im_chats``、``im_contacts_search``、``im_chats_search``、
# ``im_open_dm``、``im_messages``、``im_members``、``workbench_view``）走 ``plugin-read`` 车道且免二次回推，新增 3 个写
# ``plugin_op``（``im_send``、``im_reply``、``workbench_action``）走 ``plugins`` 车道并带三态出站回执与缺失权限透传，向后兼容 v80 页面；
# v80: 插件中心同步键 ``plugin:index`` 与 ``plugin:item:<id>``
# 按 ``PLUGINS_FROM`` 门控，发件箱统一新增 ``plugin_op`` 动作承载市场浏览、两段式安装、热启停、受限表单配置、只写密钥、
# 扫码与数字 PIN 码登录、脱敏日志与只读收件箱按需拉取；v79: ``owner_send`` drafts carry full web-confirmation fields
# ``state`` (``drafted``/``choose``/``unsent``/``sending``/``uncertain``), ``to_kind``, ``recipient``, ``why``, ``text``,
# ``digest``, ``reason``, ``candidates``, ``placeholders`` and ``updated_at`` while keeping ``preview``/``link``, and outbox
# adds ``owner_send_act`` for web send/drop/pick/ask with bidirectional Feishu card & WebSync updates; v78: an owner line and an answer carry optional ``source`` (what
# started the turn, core/turn_source.py) and ``auto`` (the Bridge started it), an owner line the Bridge wrote a one-line
# ``display``, and an event line its kind ``event``; v77: topics carry optional ``bg_commands`` with stat-only
# ``log_activity`` and ``can_stop``, and outbox adds ``bg_stop`` calling BgCommands.stop_command with 4-point
# verification while refusing external ``watch`` processes; v76: synced items and deletions carry a monotonic ``ver`` stamped at
# disk-read start to guard out-of-order writes, topic deletion cascades turns/questions with sync tombstones, compact first-screen
# snapshots keep every topic key with light fields, and IndexedDB cold boot resumes incrementally via confirmed cursor;
# v75: ``queue_edit`` edits an unstarted queued follow-up in place
# under job.execution_lock while preserving queue order and attachments, and ``queued_jobs`` lifts text limit to 4000 chars
# with optional ``truncated``, ``attachments`` and ``body_empty``; v74: ``session`` extends to ordinary topics with ``mode: window``,
# optional ``window``, measured ``metrics`` and turn-end ``breakdown``; v73: ``share_doc`` exports selected conversation turns
# to a Feishu cloud document via ack result data and ``say.reuse_images`` forwards synced turn images without re-upload;
# v72: ``say.delivery`` ``"steer"|"queue"`` lets the page queue a follow-up behind a running task, ``stop.job_id``
# withdraws one unstarted queued task without stopping the running one, and a topic item carries ``queued_jobs``;
# v71: versioned release fields in ``upgrade`` — ``live_version``, ``latest_version``, ``channel``, ``releases`` and
# ``last.version``, all optional; v70: on-demand ``steps_fetch`` returns full steps and progress notes via ack result data
# without bloating routine sync; v69: timestamped ``progress_notes``):
# pushed as ``contract`` in the ``settings`` item (app/web/web_settings.py);
# a page's /sync answer may carry its own (``contract_of``), which app/web/web_sync.py logs when first heard and when it moves. The old
# contracts' branches (``retire when`` in app/web_*.py and here) go once the pages in use say a new enough one (docs/compat.md 弃用预告).
CONTRACT_VERSION = 101
# 群里的话题 (docs/web.md 数据约定 v61): the topics of the groups the Bridge serves go to a page that says this contract or a
# newer one (``contract_of``), never to an older page (it would list them as the private chat's and every operation on them would
# fail), and only while the config does not say ``"groups": false``. The page does on such a topic all it does on one of the chat's
# (app/web/web_ops.py chat_for: in its group).
GROUPS_FROM = 61
# 图解 (docs/web.md 数据约定 v65): a figure's pictures go to a page that says this contract or a newer one by their ids
# (``img:<id>`` in its words, app/web/web_collect.py _resolve_figures); an older page gets its caption and a line that it shows on
# Feishu, never a local path.
FIGURES_FROM = 65
# 智能 UI (docs/web.md 数据约定 v67): a reply's ui blocks go to a page that says this contract or a newer one as they are
# (web/client/src/cv/UiBlock.tsx draws them); an older page gets each as its words (app/web/web_collect.py ui_words).
UI_FROM = 67
# 历史话题目录 (docs/web.md 数据约定 v68): the ``topic_archive`` settings item goes to a page that says this contract or a newer one
# (``contract_of``), never to an older page (it refuses a settings key it does not know, and the whole batch with it).
ARCHIVE_FROM = 68
# 插件中心 (docs/web.md 数据约定 v80): ``plugin:index`` and ``plugin:item:<id>`` settings items only go to a page that says
# this contract or newer (``contract_of``), never to an older page (its ``isSettingsKey`` would reject the whole upsert batch).
PLUGINS_FROM = 80
# 旁栏精读笔记与飞书文档打通 (docs/web.md 数据约定 v82): ``note_meta`` on topics/projects and ``note_op`` outbox kind.
NOTES_FROM = 82
# 图解交互画布 (docs/web.md 数据约定 v89/v90): verified sandbox HTML fragments (v89) and structured native specs (v90)
# synced in ``turns.data.canvases``; older pages fall back cleanly to synced PNGs.
CANVAS_FROM = 89
CANVAS_NATIVE_FROM = 90
CANVAS_MAX_PER_TURN = 4
CANVAS_HTML_MAX_BYTES = 48 * 1024
CANVAS_TURN_TOTAL_MAX_BYTES = 64 * 1024
# 网页签 (docs/web.md 数据约定 v94): the ``browser`` settings item (the 常驻浏览器's pages, who drives each, tickets of the
# 直连实时通道, 看进度's newest frames) goes to a page that says this contract or newer, never to an older one (it refuses the key
# and the batch with it); the ``browser_op`` operation is one such a page sends (app/web/web_browser.py).
BROWSER_FROM = 94
# 编号总账 (docs/web.md 数据约定 v98): the ``topic_ledger`` settings item goes to a page that says this contract or newer, never
# to an older one (it refuses the key and the batch with it).
LEDGER_FROM = 98
# 用量战报 (docs/web.md 数据约定 v99): the ``usage_report`` settings item goes to a page that says this contract or newer, never to an
# older one (its ``isSettingsKey`` refuses the key and the whole batch with it).
REPORT_FROM = 99
# A group the bot has left (``chat.left``): only local read/organization ops stay allowed on the page.
LEFT_GROUP_OPS = ("seen", "dismiss", "topic_pin", "topic_rename", "steps_fetch", "share_doc", "note_op", "artifact_fetch")
# What the page may do on a 直答话题 a channel plugin opened outside the owner's own chats (core/agent_command.py outside_chat): look
# at it and stop it. Nothing that writes into it, which would run a turn as the owner whose answer goes back to that chat.
OUTSIDE_TOPIC_OPS = ("topic_fetch", "seen", "steps_fetch", "artifact_fetch", "stuck_look", "stop")
CONFIG_ENV = "COVEY_WEB_CONFIG"  # The JSON file of the config.
FOLDER = "web"
LEDGER = "inbox.json"
LEDGER_WAL = "inbox.jsonl"
LEDGER_COMPACT_EVERY = 128
PEER = "peer.json"  # Under FOLDER: what the page's server last said of its page's version (``peer_of``, app/web/web_sync.py).
ITEM_BYTES_MAX = 8192
_REV_BYTES: dict[str, int] = {}
_REV_BYTES_LOCK = threading.Lock()
PUSH_SECONDS, POLL_SECONDS, FULL_SECONDS = 1.0, 0.5, 60.0
BATCH_ITEMS, BATCH_BYTES = 500, 1_000_000  # Bytes as sent (UTF-8) to a page without ``limits`` (before v44): it refuses a body over 1 MiB.
# The sizes for a page without ``limits`` (BATCH_BYTES, IMAGE_PART, IMAGE_OLD) are an old contract's: retire that fallback when every
# page in use says ``contract`` 44 or newer (CONTRACT_VERSION, docs/compat.md 弃用预告).
# v44: a page whose ``limits.body_bytes`` (its BODY_SIZE_LIMIT) is BIG_BODY or more gets batches of BATCH_SHARE of it, BATCH_MOST at
# most (the hosting platform refuses a request over 12 MB; the page's default is 8 MB): fewer requests to a gateway that allows about 10 a second.
BIG_BODY, BATCH_SHARE, BATCH_MOST = 2_000_000, 0.6, 5_000_000
# One encoded image (POST /sync/image): IMAGE_PART to a page without limits (its base64 stays under 1 MiB); to one whose
# ``limits.image_bytes`` is over IMAGE_OLD (what a page before v44 takes, 760 KiB) that less IMAGE_MARGIN, IMAGE_MOST at most.
IMAGE_PART, IMAGE_OLD, IMAGE_MARGIN, IMAGE_MOST = 700_000, 760 * 1024, 65_536, 3_000_000
BODY_BYTES = 64 * 1024
CUT_NOTE = "\n\n（内容太长，已截断）"
LEDGER_KEPT = 2000
KINDS = ("say", "answer", "stop", "reopen", "seen", "forget", "tidy", "settings", "dismiss", "tidy_decide", "launch", "switch",
         "recover", "login", "project_finish", "project_stop", "memory_undo", "revisit_cancel", "revisit_now", "bg_stop",
         "memory_edit", "upgrade", "quota_refresh", "schedule_save", "schedule_remove", "topic_pin", "topic_rename",
         "topic_move", "project_rename", "project_avatar", "topic_fetch", "steps_fetch", "share_doc", "queue_edit",
         "owner_send_act", "plugin_op", "note_op", "artifact_fetch", "im_assist", "browser_op", "stuck_look",
         "end", "council", "council_say", "council_decide", "council_stop", "project_pin", "project_lane")
TYPES = ("project", "topic", "turn", "question", "settings", "collab")
SETTINGS_KEY = "settings"  # The one ``settings`` item's key (app/web/web_settings.py).
USAGE_KEY = "usage"  # The ``settings`` item of 本周用量 as the bot menu's card counts it (app/web/web_settings.py usage).
TIDY_KEY = "tidy"  # The ``settings`` item of 整理专项's suggestions (app/project/project_tidy.py web_view, data contract v16).
ASKS_KEY = "asks"  # The ``settings`` item of 要你处理 as every card counts it (core/board_read.py Asks.counts, data contract v34).
MEMORY_KEY = "memory"  # The ``settings`` item of the owner's main memory, the page's 记忆 tab (app/web/web_memory.py view, data contract v37).
UPGRADE_KEY = "upgrade"  # The ``settings`` item of 版本与更新, with an upgrader set up only (app/panels/self_upgrade.py view, data contract v39).
QUOTA_KEY = "quota"  # The ``settings`` item of 账号与额度, with a quota source only (app/web/web_quota.py view, data contract v42).
SCHEDULES_KEY = "schedules"  # The ``settings`` item of 周期任务 (app/panels/schedules.py view, data contract v48).
USAGE_DETAIL_KEY = "usage_detail"  # The ``settings`` item of 用量明细, the 用量 page's days by topic and model (app/web/web_settings.py usage_detail, v51).
# The ``settings`` item of 主目录的文件: AGENTS.md's text, its snapshots and the repositories' previews, never in the 设置 item
# (app/web/web_settings.py home_files, v52), pushed when its hash moved.
HOME_FILES_KEY = "home_files"
# The ``settings`` item of 历史话题目录: the topics older than TOPIC_DAYS the page no longer has (app/web/web_sync.py push_archive, v68).
ARCHIVE_KEY = "topic_archive"
BROWSER_KEY = "browser"  # The ``settings`` item of the 网页签 (app/web/web_browser.py, v94).
# The ``settings`` item of 编号总账: where every T number went, counts only (app/web/web_ledger.py, app/web/web_sync.py push_ledger, v98).
LEDGER_KEY = "topic_ledger"
REPORT_KEY = "usage_report"  # The ``settings`` item of 用量战报: app/panels/usage_report.py's latest.json as it is (v99).
SETTINGS_KEYS = (SETTINGS_KEY, USAGE_KEY, TIDY_KEY, ASKS_KEY, MEMORY_KEY, UPGRADE_KEY, QUOTA_KEY,
                 SCHEDULES_KEY, USAGE_DETAIL_KEY, HOME_FILES_KEY, ARCHIVE_KEY, BROWSER_KEY, LEDGER_KEY,
                 REPORT_KEY)  # web/shared/api.interface.ts SETTINGS_KEYS.
# Data contract v43: the memory center's keys (web/shared/api.interface.ts MEMORY_KEY_RE, tests/golden/web_memory_v43.json), pushed by
# app/web/web_sync.py push_memory_center (app/web/web_memory.py Center).
MEMORY_KEY_RE = re.compile(r"^memory:(index|global|previews|topics|p:[0-9a-z]{6,32}|import:\d{1,3})$")
# Data contract v80: plugin center keys (web/shared/api.interface.ts PLUGIN_ID_RE & PLUGIN_KEY_RE).
# Max key length is len("plugin:item:") + 32 = 44 <= 64 (sync_state.name varchar(64)).
PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
PLUGIN_KEY_RE = re.compile(r"^plugin:(index|item:[a-z0-9][a-z0-9_-]{0,31})$")
PREFIX = "web-"  # The message id of the owner's words from the page: ``web-<op_id>``. Feishu has no such message.
FETCHED = "fetched.json"  # <state>/web/fetched.json: {topic_id: at}, the old topics the page fetched back (``topic_fetch``, v68).
FETCH_DAYS = 7  # A topic fetched back stays on the page this long after its last fetch, however long it has been quiet.


def is_web_message(message_id) -> bool:
    """Whether ``message_id`` is the id of words that came from the page (``PREFIX``): nothing is quoted, replied to or reacted on."""
    return isinstance(message_id, str) and message_id.startswith(PREFIX)


def enabled(environ=None) -> bool:
    """Whether COVEY_WEB_CONFIG is set (read on every call)."""
    return bool(str(cenv.get(CONFIG_ENV, "", environ) or "").strip())


def is_peer_url(url) -> bool:
    """Whether ``url`` is a peer node's sync URL (``.../openapi/node/<name>``), not the primary node's."""
    text = str(url or "").strip().lower()
    return "/openapi/node/" in text or text.endswith("/openapi/node")


def primary_configured(environ=None) -> bool:
    """Whether COVEY_WEB_CONFIG loads a valid primary-node web.json (readable non-empty key_file,
    not a peer node's URL). Aligns with ``load_config`` and never raises."""
    if not enabled(environ):
        return False
    path = str(cenv.get(CONFIG_ENV, "", environ) or "").strip()
    if not path:
        return False
    try:
        cfg = load_config(path)
    except (OSError, ValueError, TypeError):
        return False
    return not is_peer_url(cfg.base_url)


@dataclasses.dataclass(frozen=True)
class Config:
    """What the config file says. ``key`` is the key file's text (not shown by repr)."""
    base_url: str
    key: str = dataclasses.field(repr=False)
    push_seconds: float = PUSH_SECONDS
    poll_seconds: float = POLL_SECONDS
    # ``direct``: true when the page is reached without the environment's https proxy (2026-11-27 T876: the dev machine's proxy
    # carried 0.1 MB/s up to the page, the direct route 4-7 MB/s). Without it the proxy is used as the environment says.
    direct: bool = False
    # ``groups``: false keeps the groups' topics off the page (群里的话题, GROUPS_FROM); without it they go to a page new enough.
    groups: bool = True


def page_url_ok(url) -> bool:
    """Whether ``url`` may be the config's ``page_url``: http:// or https://, no whitespace."""
    url = str(url or "")
    return url.startswith(("https://", "http://")) and not any(ch.isspace() for ch in url)


def page_url(path=None) -> str:
    """The address the owner opens the web page at (the config's ``page_url``, https:// or http://), when COVEY_WEB_CONFIG
    (or ``path``) is set; '' when unset, the config does not say it or cannot be read (the cards then have no 打开 Covey).
    Reads no key; never raises."""
    path = str(path or cenv.get(CONFIG_ENV, "") or "").strip()
    if not path:
        return ""
    try:
        # Each message the page shows, the 记忆 links and 手上的事 ask for it: with the 本机实时通道 on, the config is read once and
        # looked at behind (core/file_cache.py), not opened each time (2026-12-02 T1135: 79% of the page's left stalls, one open
        # hung 2670 s). Otherwise read here as before.
        found = json.loads(file_cache.read_text(Path(path), always=True)) if path else {}
        url = str((found if isinstance(found, dict) else {}).get("page_url") or "").strip()
    except (OSError, ValueError, TypeError):
        return ""
    return url if page_url_ok(url) else ""


def page_link(base: str, route: str = "") -> str:
    """The installed app's ./ scope includes the slash even for its home page."""
    if not route and ("?" in base or "#" in base):
        return base  # An explicit target in a saved view, not a directory.
    return f"{base.rstrip('/')}/{route}"


def project_url(project_id, path=None) -> str:
    """The web page's deep link for ``project_id`` (``/projects/<id>``), with COVEY_WEB=1 and a configured ``page_url``
    without query or fragment; '' otherwise. Reads no key; never raises."""
    base = page_url(path)
    project = str(project_id or "").strip()
    if not base or "?" in base or "#" in base or not project:
        return ""
    return page_link(base, f"projects/{quote(project, safe='')}")


def topic_url(topic_id, *, project_id="", path=None) -> str:
    """The web page's deep link for ``topic_id`` (in its project's graph when ``project_id`` is given, else its
    topic page), with COVEY_WEB=1 and a configured ``page_url`` without query or fragment; '' otherwise. Reads no key;
    never raises."""
    base = page_url(path)
    topic = str(topic_id or "").strip()
    if not base or "?" in base or "#" in base or not topic:
        return ""
    project = str(project_id or "").strip()
    if project:
        return page_link(base, f"projects/{quote(project, safe='')}/graph?sel={quote(topic, safe='')}")
    return page_link(base, f"topics/{quote(topic, safe='')}")


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")  # urlsplit(...).hostname has no brackets.


def base_url_ok(url) -> bool:
    """Whether ``url`` may be the config's base_url: https://, or http:// to this machine's loopback alone (a self-hosted page on the
    same machine, docs/web.md 自托管); the key never goes over plain http to anywhere else."""
    url = str(url or "")
    if url.startswith("https://"):
        return True
    if not url.startswith("http://") or any(ch.isspace() for ch in url):
        return False
    try:
        parts = urlsplit(url)
        return parts.hostname in LOOPBACK_HOSTS and parts.username is None and (parts.port is None or parts.port > 0)
    except ValueError:
        return False


def _seconds(value, default) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0.2 <= value <= 3600 else default


def load_config(path=None) -> Config:
    """The config ``COVEY_WEB_CONFIG`` (or ``path``) names; ValueError says what is wrong (never the key itself)."""
    path = str(path or cenv.get(CONFIG_ENV, "") or "").strip()
    if not path:
        raise ValueError("COVEY_WEB_CONFIG 没有设置")
    data = read_object(Path(path))
    base = str(data.get("base_url") or "").strip().rstrip("/")
    if not base_url_ok(base):
        raise ValueError("配置里的 base_url 要以 https:// 开头（自托管在本机时可以是 http://127.0.0.1:端口）")
    key_file = str(data.get("key_file") or "").strip()
    try:
        key = Path(key_file).read_text().strip() if key_file else ""
    except OSError as exc:
        raise ValueError(f"key_file 读不了：{type(exc).__name__}") from exc
    if not key:
        raise ValueError("key_file 是空的或没有写")
    return Config(base, key, _seconds(data.get("push_seconds"), PUSH_SECONDS), _seconds(data.get("poll_seconds"), POLL_SECONDS),
                  data.get("direct") is True, data.get("groups") is not False)


# -- items ----------------------------------------------------------------------------------------------------------------------

class VerClock:
    """Monotonic per-process version clock: ``int(epoch_ms) * 1000 + in_ms_seq``.

    Fits PostgreSQL ``bigint`` and stays below JS ``Number.MAX_SAFE_INTEGER`` past year 2250.
    Needs no disk counter file: wall-clock milliseconds advance across restarts while the lock guarantees
    strict monotonicity under concurrent threads or clock step-back.
    """

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._last = 0

    def next(self, now=None) -> int:
        ts = self._clock() if now is None else now
        base = max(1, int(float(ts) * 1000)) * 1000
        with self._lock:
            ver = base if base > self._last else self._last + 1
            self._last = ver
            return ver


def rev(data) -> str:
    """The hash of an item's data."""
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode()
    digest = hashlib.sha1(raw).hexdigest()[:16]
    with _REV_BYTES_LOCK:
        if len(_REV_BYTES) >= ITEM_BYTES_MAX:
            for old_key in list(_REV_BYTES)[:ITEM_BYTES_MAX // 2]:
                _REV_BYTES.pop(old_key, None)
        _REV_BYTES[digest] = len(raw)
    return digest


def item_bytes(each) -> int:
    """UTF-8 byte length of one sync item, reusing the size measured during ``rev()`` when available."""
    if isinstance(each, dict):
        digest = each.get("rev")
        if isinstance(digest, str) and "data" in each:
            with _REV_BYTES_LOCK:
                body_len = _REV_BYTES.get(digest)
            if body_len is not None:
                kind_len = len(str(each.get("type") or "").encode())
                key_len = len(str(each.get("key") or "").encode())
                ver_len = len(str(each["ver"])) + 9 if "ver" in each else 0
                return body_len + kind_len + key_len + len(digest) + ver_len + 64
    return len(json.dumps(each, ensure_ascii=False).encode())


def item(kind, key, data, ver=0) -> dict:
    out = {"type": kind, "key": str(key), "rev": rev(data), "data": data}
    if isinstance(ver, int) and not isinstance(ver, bool) and ver > 0:
        out["ver"] = ver
    return out


def clip(text) -> str:
    """``text`` cut to BODY_BYTES (a note says so)."""
    text = str(text or "")
    raw = text.encode()
    if len(raw) <= BODY_BYTES:
        return text
    return raw[:BODY_BYTES - len(CUT_NOTE.encode())].decode(errors="ignore") + CUT_NOTE


def batches(items, limit=BATCH_BYTES) -> list:
    """``items`` in batches of at most BATCH_ITEMS items and ``limit`` bytes as sent, UTF-8 with the separator (a Chinese character
    is three; one item over the size is a batch of its own)."""
    out, current, size = [], [], 0
    for each in items:
        weight = item_bytes(each) + 2
        if current and (len(current) >= BATCH_ITEMS or size + weight > limit):
            out.append(current)
            current, size = [], 0
        current.append(each)
        size += weight
    if current:
        out.append(current)
    return out


SKIP_MOST = 64  # Seqs one /sync/inbox names in ``skip`` (K6): the lowest ones still being done.
ACK_ITEMS_MOST, ACK_ITEMS_BYTES = 10, 256 * 1024  # What one /sync/ack carries in ``items`` (K5), at most; more goes by /sync/upsert.


def skip_param(seqs) -> str:
    """``&skip=1,2,3`` for /sync/inbox (K6): the SKIP_MOST lowest of ``seqs`` (ints), '' for none."""
    picked = sorted({seq for seq in seqs if isinstance(seq, int) and not isinstance(seq, bool) and seq > 0})[:SKIP_MOST]
    return "&skip=" + ",".join(str(seq) for seq in picked) if picked else ""


def ack_fits(items) -> bool:
    """Whether ``items`` may ride on one /sync/ack (K5): ACK_ITEMS_MOST items and ACK_ITEMS_BYTES bytes as sent, at most."""
    if len(items) > ACK_ITEMS_MOST:
        return False
    return sum(item_bytes(each) + 2 for each in items) <= ACK_ITEMS_BYTES


def ack_took(answer) -> bool:
    """Whether a page's answer to /sync/ack says it wrote every item that came with it (K5: ``items_upserted``, a count, and no
    ``items_error``)."""
    if not isinstance(answer, dict) or answer.get("items_error"):
        return False
    took = answer.get("items_upserted")
    return isinstance(took, int) and not isinstance(took, bool) and took >= 0


def ack_knows(answer) -> bool:
    """Whether the page knows ``items`` on an ack at all (K5: its answer has ``items_upserted`` or ``items_error``): an older page
    answers ``{ok, updated}`` and drops them."""
    return isinstance(answer, dict) and ("items_upserted" in answer or "items_error" in answer)


def _count(value) -> int:
    """``value`` as a count of bytes: a positive int (not a bool), else 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def contract_of(answer):
    """The data contract version a page put in an answer (``contract``, a positive whole number); None when there is none (a page
    from before the handshake) or it is not one."""
    value = answer.get("contract") if isinstance(answer, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def peer_of(answer):
    """What a page's server of data contract v92 says of the page it serves in an answer (``/sync/upsert``, ``/sync/inbox``):
    {web_rev, web_build, stale_tabs}: the core commit its page was built from ('' when its build did not say), the build's
    time in milliseconds and how many tabs of an older build asked it lately. None from an older server (no ``web_rev``)."""
    if not isinstance(answer, dict) or "web_rev" not in answer:
        return None
    rev = answer["web_rev"].strip().lower() if isinstance(answer["web_rev"], str) else ""
    return {"web_rev": rev if re.fullmatch(r"[0-9a-f]{7,40}", rev) else "", "web_build": _count(answer.get("web_build")),
            "stale_tabs": _count(answer.get("stale_tabs"))}


def limits_of(answer):
    """The ``limits`` a page of data contract v44 put in an answer (``/sync/upsert``, ``/sync/images/have``): {body_bytes, image_bytes,
    ...} with a positive ``body_bytes``; None when there are none (an older page) or they are not of that shape."""
    limits = answer.get("limits") if isinstance(answer, dict) else None
    if not isinstance(limits, dict) or not _count(limits.get("body_bytes")):
        return None
    return dict(limits)


# What one request may carry is also bounded by how fast the way to the page carries it (``rate``, bytes a second as measured by
# app/web/web_push_client.py): a batch about BATCH_TARGET_SECONDS, an image about IMAGE_TARGET_SECONDS of it, never under the old sizes'
# share below. A 5 MB batch through a proxy that carries 0.1 MB/s took 52 s, and the quick look took it for stuck (2026-11-27 T876).
BATCH_TARGET_SECONDS, BATCH_FLOOR = 4.0, 250_000
IMAGE_TARGET_SECONDS = 8.0


def batch_bytes(limits, rate=None) -> int:
    """The bytes of one batch to a page that said ``limits`` (``limits_of``; None: BATCH_BYTES, as before v44), over a way that
    carries ``rate`` bytes a second (None: not measured yet, at most BATCH_BYTES)."""
    body = _count((limits or {}).get("body_bytes"))
    most = min(BATCH_MOST, int(body * BATCH_SHARE)) if body >= BIG_BODY else BATCH_BYTES
    if not rate:
        return min(most, BATCH_BYTES)
    return max(min(BATCH_FLOOR, most), min(most, int(rate * BATCH_TARGET_SECONDS)))


def body_bytes(limits) -> int:
    """The most bytes one request may carry to a page that said ``limits`` (``limits_of``; None: BATCH_BYTES, as before v44)."""
    return _count((limits or {}).get("body_bytes")) or BATCH_BYTES


def image_bytes(limits, rate=None) -> int:
    """The bytes of one encoded image to a page that said ``limits`` (None: IMAGE_PART, as before v44), over a way that carries
    ``rate`` bytes a second (None: not measured yet, IMAGE_PART)."""
    image = _count((limits or {}).get("image_bytes"))
    most = min(IMAGE_MOST, image - IMAGE_MARGIN) if image > IMAGE_OLD else IMAGE_PART
    if not rate:
        return min(most, IMAGE_PART)
    return max(min(IMAGE_PART, most), min(most, int(rate * IMAGE_TARGET_SECONDS)))


# -- the ledger -----------------------------------------------------------------------------------------------------------------

class Ledger:
    """<state>/web/inbox.json: {"base_url", "ops": {op_id: {seq, state, message, acked}}}. One thread uses it (the inbox's); a lock
    keeps a test's second one honest. ``state``: received (taken, not done), done, failed.

    The seqs are the page's database's, so the ledger is of one page (``base_url``): one written for another page starts empty
    (``dropped``: how many it had), else ``after`` would stay above every seq of the new one and no operation would come; one from
    before the page was written down is taken as this page's. A database rebuilt or restored from a backup under the same address
    is caught by ``restart``."""

    def __init__(self, state_dir, base_url) -> None:
        self.path = Path(state_dir) / FOLDER / LEDGER
        self.wal_path = Path(state_dir) / FOLDER / LEDGER_WAL
        self.lock = threading.Lock()
        self.base_url = base_url
        data = read_object(self.path)
        ops = data.get("ops") if isinstance(data.get("ops"), dict) else {}
        same = data.get("base_url") in (None, base_url)
        self.ops = ops if same else {}
        self.dropped = 0 if same else len(ops)
        raw_gen = data.get("wal_gen") if same else 0
        self._wal_gen = raw_gen if isinstance(raw_gen, int) and not isinstance(raw_gen, bool) and raw_gen >= 0 else 0
        self._wal_entries = 0
        self._ephemeral: set[str] = set()
        self._need_snapshot = (not self.path.exists()) or (not same)
        if same:
            self._replay_wal()
        elif self.wal_path.exists():
            try:
                self.wal_path.unlink()
            except OSError:
                pass

    def _replay_wal(self) -> None:
        """Apply append-only WAL entries matching the current snapshot generation onto ``self.ops``."""
        if not self.wal_path.exists():
            return
        try:
            lines = self.wal_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            return
        applied = 0
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            if entry.get("gen") != self._wal_gen or entry.get("base_url") not in (None, self.base_url):
                continue
            kind = entry.get("op")
            if kind == "set":
                op_id, row = entry.get("id"), entry.get("row")
                if isinstance(op_id, str) and op_id and isinstance(row, dict):
                    self.ops[op_id] = row
                    applied += 1
            elif kind == "ack":
                for op_id in entry.get("ids") or ():
                    if isinstance(op_id, str) and op_id in self.ops:
                        row = {**self.ops[op_id], "acked": True}
                        row.pop("data", None)
                        self.ops[op_id] = row
                applied += 1
        self._wal_entries = applied

    def get(self, op_id) -> dict | None:
        with self.lock:
            return dict(self.ops[op_id]) if op_id in self.ops else None

    def take(self, op_id, seq, persist=True) -> None:
        """Write the op down as received, before anything is done for it (in-memory only when ``persist`` is False)."""
        row = {"seq": seq, "state": "received", "message": "", "acked": False}
        if not persist:
            with self.lock:
                self._ephemeral.add(op_id)
                self.ops[op_id] = row
            return
        with self.lock:
            self._ephemeral.discard(op_id)
        self._set(op_id, row)

    def finish(self, op_id, state, message, data=None, *, persist=None) -> None:
        with self.lock:
            row = dict(self.ops.get(op_id) or {})
            ephemeral = (op_id in self._ephemeral) if persist is None else (not persist)
        raw_msg = str(message)
        clipped = raw_msg[:499] + "…" if len(raw_msg) > 500 else raw_msg
        updated = {**row, "state": state, "message": clipped}
        if isinstance(data, dict):
            updated["data"] = data
        else:
            updated.pop("data", None)
        if ephemeral:
            with self.lock:
                self._ephemeral.add(op_id)
                self.ops[op_id] = updated
            return
        self._set(op_id, updated)

    def acked(self, op_ids, persist=None) -> None:
        with self.lock:
            durable = []
            for op_id in op_ids:
                if op_id in self.ops:
                    row = {**self.ops[op_id], "acked": True}
                    row.pop("data", None)
                    self.ops[op_id] = row
                    is_durable = (op_id not in self._ephemeral) if persist is None else bool(persist)
                    if is_durable:
                        durable.append(op_id)
            if durable:
                self._save({"op": "ack", "ids": durable})

    def replay_failures(self, op_id) -> int:
        """Consecutive failed late-replay ack attempts recorded for ``op_id``."""
        with self.lock:
            row = self.ops.get(op_id)
            raw = row.get("replay_failures") if isinstance(row, dict) else 0
            return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0

    def note_replay_failure(self, op_id) -> int:
        """Increment and persist the consecutive late-replay ack failure count of ``op_id``."""
        with self.lock:
            row = dict(self.ops.get(op_id) or {})
            raw = row.get("replay_failures")
            count = (raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0) + 1
            updated = {**row, "replay_failures": count}
            self.ops[op_id] = updated
            # Promote ephemeral read-only ops on persistent failure so retry caps survive restart.
            self._ephemeral.discard(op_id)
            self._save({"op": "set", "id": op_id, "row": updated})
            return count

    def after(self) -> int:
        """The seq to ask after: below the lowest one not acknowledged, else the highest seen."""
        with self.lock:
            rows = [row for row in self.ops.values() if isinstance(row.get("seq"), int)]
        pending = [row["seq"] for row in rows if not row.get("acked")]
        return (min(pending) - 1) if pending else max((row["seq"] for row in rows), default=0)

    def restart(self) -> int:
        """The page's database has no seq as high as ``after`` (rebuilt, or restored from an older backup): the seqs written down
        say nothing of it any more, so ``after`` starts again from 0. The op_ids stay, so an operation the backup hands out again
        is acknowledged with what came of it, not done twice. How many seqs were forgotten."""
        with self.lock:
            numbered = [op_id for op_id, row in self.ops.items() if row.get("seq") is not None]
            for op_id in numbered:
                self.ops[op_id] = {**self.ops[op_id], "seq": None}
            self._save(None)
        return len(numbered)

    def _set(self, op_id, row) -> None:
        with self.lock:
            self.ops[op_id] = row
            self._save({"op": "set", "id": op_id, "row": row})

    def _save(self, entry=None) -> None:
        """Append one WAL record when a snapshot exists and WAL is short; otherwise compact to ``inbox.json``."""
        if (
            entry is not None
            and not self._need_snapshot
            and self._wal_entries < LEDGER_COMPACT_EVERY
            and len(self.ops) <= LEDGER_KEPT + LEDGER_COMPACT_EVERY
        ):
            line = json.dumps({"gen": self._wal_gen, "base_url": self.base_url, **entry}, ensure_ascii=False) + "\n"
            self.wal_path.parent.mkdir(parents=True, exist_ok=True)
            with self.wal_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
            self._wal_entries += 1
            return
        if len(self.ops) > LEDGER_KEPT:
            old = sorted((name for name, row in self.ops.items() if row.get("acked")), key=lambda name: self.ops[name].get("seq") or 0)
            for name in old[:len(self.ops) - LEDGER_KEPT]:
                self.ops.pop(name, None)
                self._ephemeral.discard(name)
        durable = {name: row for name, row in self.ops.items() if name not in self._ephemeral}
        self._wal_gen += 1
        write_json(self.path, {"base_url": self.base_url, "wal_gen": self._wal_gen, "ops": durable}, ensure_ascii=False)
        if self.wal_path.exists():
            try:
                self.wal_path.unlink()
            except OSError:
                pass
        self._wal_entries = 0
        self._need_snapshot = False


# -- the topics fetched back (topic_fetch, v68) ---------------------------------------------------------------------------------

def fetched_path(state_dir) -> Path:
    return Path(state_dir) / FOLDER / FETCHED


def fetched(state_dir, now) -> dict:
    """{topic_id: at} of the old topics the page fetched back within FETCH_DAYS of ``now``; {} when none or the file cannot be read."""
    found = read_object(fetched_path(state_dir)) if state_dir else {}
    return {topic: float(at) for topic, at in found.items()
            if isinstance(topic, str) and topic and isinstance(at, (int, float)) and not isinstance(at, bool)
            and at >= now - FETCH_DAYS * 86400}


def fetch(state_dir, topic, now) -> bool:
    """Notes ``topic`` as fetched back at ``now`` (the older ones dropped) under its lock; whether it was not noted already."""
    path = fetched_path(state_dir)
    with resource_lock("web-fetched", str(path)):
        kept = {name: at for name, at in read_for_write(path).items()
                if isinstance(at, (int, float)) and not isinstance(at, bool) and at >= now - FETCH_DAYS * 86400}
        new = topic not in kept
        kept[topic] = float(now)
        write_json(path, kept, ensure_ascii=False)
    return new
