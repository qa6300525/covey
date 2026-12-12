"""Web workbench Plugin Center controller: compact ``plugin:index`` / ``plugin:item:<id>`` snapshots and ``plugin_op`` actions.

Bridges the web Settings Plugin Center and Workbench App host (data contract v80/v81) to ``PluginManager``
(``app/plugins/manager.py``), static markets, multi-step authentication, redacted logs, write-only secrets, async heavy
lifecycle tasks, read-only inbox / sync-state extension points, ``workbench.dirty`` notifications and IM / workbench RPC
pass-through without modifying Bridge main startup.
"""
from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import os
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from covey.app.card_lanes import after_ack
from covey.app.launch import home_switch
from covey.app.plugins.auth_flow import TERMINAL_STATES, AuthFlowError
from covey.app.plugins.manager import PluginManager, UPGRADE_OBSERVE_SECONDS
from covey.app.web import web_files, web_plugin_images
from covey.app.web.web_collect import Collector
from covey.core import (
    agent_command,
    board_read,
    channel_ids,
    extensions,
    file_cache,
    look,
    paths as cpaths,
    plugin_cache,
    plugin_catalog,
    plugin_gateways,
    plugin_logs,
    plugin_manifest,
    plugin_market,
    plugin_media,
    plugin_ops,
    plugin_rpc,
    plugin_schema,
    plugin_secrets,
    plugin_store,
    web_sync,
)
from covey.core.file_lock import file_lock
from covey.core.jobs import records_dir
from covey.core.state import epoch_seconds, read_object, update_json
from covey.core.store import directory_store
from covey.core.topics import message_topic, topic_file
from covey.service import plugins as service_plugins

INDEX_KEY = "plugin:index"
ITEM_PREFIX = "plugin:item:"
INDEX_MAX_BYTES = 32 * 1024
ITEM_MAX_BYTES = 64 * 1024
CATALOG_MAX_BYTES = 512 * 1024
LOGS_MAX_BYTES = 256 * 1024
INBOX_MAX_BYTES = 64 * 1024
PREVIEW_MAX_BYTES = 128 * 1024
SECRET_MAX_BYTES = 16 * 1024
CONFIG_MAX_BYTES = 64 * 1024
IM_CHATS_MAX_BYTES = 64 * 1024
IM_SEARCH_MAX_BYTES = 32 * 1024
IM_SEARCH_ALL_MAX_BYTES = 96 * 1024
IM_OPEN_DM_MAX_BYTES = 8 * 1024
IM_MESSAGES_MAX_BYTES = 160 * 1024
IM_THREADS_MAX_BYTES = 160 * 1024
IM_THREAD_MESSAGES_MAX_BYTES = 160 * 1024
IM_MARK_READ_MAX_BYTES = 4 * 1024
IM_TOPIC_TITLE_MAX_CHARS = 200
IM_POS_MAX = 9_007_199_254_740_991
IM_CARD_MAX_BYTES = 16 * 1024
IM_CARD_MAX_BLOCKS = 60
IM_CARD_MAX_DEPTH = 6  # Blocks inside column sets, panels and containers: a platform's notice card nests five or six.
IM_CARD_MAX_MD_CHARS = 4000
IM_CARD_TRUNCATED_NOTE = "卡片内容较长，已折叠剩余部分，可前往原应用查看完整内容"
IM_MEMBERS_MAX_BYTES = 64 * 1024
IM_SEND_MAX_BYTES = 20 * 1024
IM_TEXT_MAX_BYTES = 12 * 1024
IM_SEND_WITH_FILES_TIMEOUT = 90.0
IM_MEDIA_MAX_BYTES = 2 * 1024
IM_MEDIA_FILE_TIMEOUT = 60.0
# What ``im_media`` fetches: pictures (image, sticker) go to the page's image channel, the rest (a file, a voice message
# ``audio``, a video ``media``) to its chunked uploads.
IM_MEDIA_KINDS = ("image", "sticker", "file", "audio", "media")
IM_MEDIA_FILE_KINDS = frozenset({"file", "audio", "media"})
# Audio and video the page may play inline from /api/uploads/:id/download?inline=1 (web/shared/api.interface.ts
# INLINE_MEDIA_MIMES and INLINE_MEDIA_MAX_BYTES, which the page's server enforces again): the type without parameters.
IM_INLINE_MEDIA_MIMES = frozenset({
    "audio/aac", "audio/mp4", "audio/mpeg", "audio/ogg", "audio/opus", "audio/wav", "audio/webm", "audio/x-wav",
    "video/mp4", "video/ogg", "video/quicktime", "video/webm",
})
IM_INLINE_MEDIA_MAX_BYTES = 20 * 1024 * 1024
# Which size of a chat picture im_media sends up: the thumbnail a bubble draws, or the full size the page asks for when the owner
# opens the picture (data contract v91). The plugin is told too (``im.media`` ``variant``): a thumbnail need not be the original.
IM_MEDIA_VARIANTS = ("thumb", "full")
_IMAGE_ID_RE = re.compile(r"^[0-9a-f]{16,64}$")
OUTBOUND_UPLOAD_DIR = "outbound-uploads"
OUTBOUND_UPLOAD_TTL_SECONDS = 3600.0
IM_CARD_TONES = frozenset({
    "default", "blue", "cyan", "green", "yellow", "orange", "red", "pink", "purple", "indigo", "grey",
})
# A column's width: ``auto`` (as wide as what it holds), ``weighted`` (its share by ``weight``) or pixels in IM_CARD_COLUMN_PX (a
# platform's 28 px avatar column too); and where its contents sit across (``align``) and down (``valign``).
IM_CARD_COLUMN_WIDTHS = frozenset({"auto", "weighted"})
IM_CARD_COLUMN_PX = (8, 600)
IM_CARD_ALIGNS = frozenset({"left", "center", "right"})
IM_CARD_VALIGNS = frozenset({"top", "center", "bottom"})
IM_CARD_ACTION_KINDS = frozenset({"button", "select", "input", "picker"})
IM_CARD_ACTION_STYLES = frozenset({"default", "primary", "danger", "text", "primary_text", "danger_text"})
# The layout words of data contract v96 (docs/web.md 数据约定 v96), all neutral: what a card looks like, never a platform's names.
IM_CARD_TEXT_SIZES = frozenset({"xs", "sm", "md", "lg"})
IM_CARD_SPACINGS = frozenset({"none", "tight", "normal"})
IM_CARD_FILLS = frozenset({"auto", "fill"})
IM_CARD_IMAGE_PX = (12, 600)
IM_CARD_IMAGE_RADIUS_PX = (0, 32)
IM_CARD_BOX_RADIUS_PX = (0, 24)
IM_CARD_BOX_HEIGHT_PX = (16, 120)
IM_CARD_NATURAL_PX_MAX = 100_000
IM_SUMMARY_VARIANTS = frozenset({"link", "doc", "share_chat", "share_user", "forward"})
IM_RICH_TEXT_MARKS = frozenset({"bold", "italic", "underline", "strikethrough", "code"})
IM_RICH_TAG = "tag"  # A rich text span that is a small coloured label inline (a platform card's text tag).
IM_LINK_CARDS_MAX = 6
IM_REACTIONS_MAX = 32
IM_RICH_BLOCKS_MAX = 80
IM_RICH_SPANS_MAX = 120
IM_AVATARS_MAX_BYTES = 16 * 1024
IM_AVATAR_KEYS_MAX = 20
IM_MERGE_FORWARD_MAX_BYTES = 160 * 1024
IM_EMOJIS_MAX_BYTES = 48 * 1024
IM_EMOJI_KEYS_MAX = 64
IM_EMOJI_LABEL_MAX_CHARS = 40
IM_READ_STATE_MAX_BYTES = 64 * 1024
IM_READ_STATE_MSGS_MAX = 50
IM_READ_USERS_MAX = 200
IM_FORWARD_MSGS_MAX = 50
IM_FORWARD_TARGETS_MAX = 10
IM_FORWARD_COMMENT_MAX_CHARS = 1000
IM_FORWARD_MODES = ("single", "merge")
IM_RECALL_MAX_BYTES = 4 * 1024
IM_EDIT_MAX_BYTES = 20 * 1024
IM_THREAD_PREVIEW_MAX = 2
IM_THREAD_PREVIEW_TEXT_MAX_CHARS = 200
IM_SEARCH_HIT_SOURCES = frozenset({"local", "remote"})
IM_REACTION_USERS_MAX = 20
IM_TRANSCRIPT_MAX_CHARS = 4000
IM_COVER_SIDE_MAX = 100_000
IM_THREAD_ACTIVITY_MAX = 3
IM_LINK_PREVIEW_MAX = 50
IM_LINK_URL_MAX_CHARS = 2048
IM_LINK_PREVIEW_MAX_BYTES = 64 * 1024
IM_EMOJI_CATALOG_MAX_BYTES = 96 * 1024
IM_EMOJI_GROUPS_MAX = 32
IM_EMOJI_CATALOG_KEYS_MAX = 1200
IM_CHAT_INFO_MAX_BYTES = 32 * 1024
IM_ANNOUNCEMENT_MAX_CHARS = 4000
IM_USER_PROFILE_MAX_BYTES = 16 * 1024
IM_CHAT_STATE_MAX_BYTES = 4 * 1024
_DOC_TYPE_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
# How ``im_send`` / ``im_reply`` / ``im_edit`` words are meant: ``plain`` as typed (the default), ``markdown`` the light Markdown the
# plugin turns into the platform's own rich text (an entry declares ``send_markdown`` for it).
IM_SEND_FORMATS = ("plain", "markdown")
IM_SEARCH_SENDERS_MAX = 10
IM_ATTACHMENT_TYPES = ("file", "image", "video", "audio", "doc", "link")
# ``im_chat_resources``: a chat's files, pictures and videos (``media``), documents and links, newest first, a page at a time.
IM_RESOURCE_KINDS = ("file", "media", "doc", "link")
IM_RESOURCE_ITEM_KINDS = frozenset({"file", "image", "video", "audio", "doc", "link"})
IM_RESOURCES_MAX = 50
IM_CHAT_RESOURCES_MAX_BYTES = 128 * 1024
# How long after sending the owner may still recall or edit a message, as the platform's own settings say (0: no limit).
IM_WINDOW_MAX_SECONDS = 30 * 86400
WORKBENCH_VIEW_MAX_BYTES = 32 * 1024
WORKBENCH_ACTION_MAX_BYTES = 32 * 1024
WORKBENCH_DIRTY_MAX_BYTES = 1024
WORKBENCH_DIRTY_THROTTLE_SECONDS = 0.5
WORKBENCH_DIRTY_LOG_MAX = 32
WORKBENCH_DIRTY_CHATS_MAX = 32
# A workbench entry's fields that change with each workbench.dirty and im_mark_read: only plugin:index carries them.
WORKBENCH_LIVE_FIELDS = ("badge", "dirty_rev", "badge_rev", "dirty_log")
IM_SUMMARY_KEYS_MOST = 16  # Counts one im_chats ``summary`` carries, at most (_im_chats_summary).
_SUMMARY_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
IM_MENTIONS_MAX = 50
FIELDS_MAX = 16
FIELD_VAL_MAX = 1024
ACTIVE_OP_KEEP_SECONDS = 300.0
MAX_ACTIVE_OPS = 4

IM_READ_ACTIONS = (
    "im_chats",
    "im_contacts_search",
    "im_chats_search",
    "im_search",
    "im_open_dm",
    "im_messages",
    "im_threads",
    "im_thread_messages",
    "im_members",
    "im_media",
    "im_avatars",
    "im_merge_forward",
    "im_emojis",
    "im_read_state",
    "im_link_preview",
    "im_emoji_catalog",
    "im_chat_info",
    "im_user_profile",
    "im_chat_resources",
)
WORKBENCH_READ_ACTIONS = (*IM_READ_ACTIONS, "workbench_view")
IM_WRITE_ACTIONS = ("im_send", "im_reply", "im_mark_read", "im_forward", "im_recall", "im_edit", "im_set_pin", "im_set_mute")
WORKBENCH_WRITE_ACTIONS = (*IM_WRITE_ACTIONS, "workbench_action")

READ_ACTIONS = (
    "catalog_fetch",
    "logs_fetch",
    "inbox_fetch",
    "auth_poll",
    "preview_status",
    *WORKBENCH_READ_ACTIONS,
)
WRITE_ACTIONS = (
    "preview",
    "preview_cancel",
    "install",
    "upgrade",
    "rollback",
    "uninstall",
    "toggle",
    "restart",
    "config_save",
    "secret_set",
    "secret_clear",
    "auth_start",
    "auth_submit",
    "auth_cancel",
    "auth_logout",
    "check_updates",
    "market_sync",
    "auto_upgrade_set",
    *WORKBENCH_WRITE_ACTIONS,
)
ALL_ACTIONS = READ_ACTIONS + WRITE_ACTIONS
HEAVY_ACTIONS = ("install", "upgrade", "rollback", "uninstall")
NO_PUSH_ACTIONS = frozenset({
    "catalog_fetch",
    "logs_fetch",
    "inbox_fetch",
    "preview",
    "preview_status",
    "preview_cancel",
    *WORKBENCH_READ_ACTIONS,
    "im_send",
    "im_reply",
    "workbench_action",
})

WORKBENCH_RPC_SPEC: dict[str, tuple[str, float, int]] = {
    "im_chats": ("im.chats", 15.0, IM_CHATS_MAX_BYTES),
    "im_contacts_search": ("im.contacts_search", 15.0, IM_SEARCH_MAX_BYTES),
    "im_chats_search": ("im.chats_search", 15.0, IM_SEARCH_MAX_BYTES),
    "im_search": ("im.search", 15.0, IM_SEARCH_ALL_MAX_BYTES),
    "im_open_dm": ("im.open_dm", 10.0, IM_OPEN_DM_MAX_BYTES),
    "im_messages": ("im.messages", 20.0, IM_MESSAGES_MAX_BYTES),
    "im_threads": ("im.threads", 20.0, IM_THREADS_MAX_BYTES),
    "im_thread_messages": ("im.thread_messages", 20.0, IM_THREAD_MESSAGES_MAX_BYTES),
    "im_members": ("im.members", 15.0, IM_MEMBERS_MAX_BYTES),
    "im_media": ("im.media", 30.0, IM_MEDIA_MAX_BYTES),
    "im_avatars": ("im.avatars", 30.0, IM_AVATARS_MAX_BYTES),
    "im_merge_forward": ("im.merge_forward", 20.0, IM_MERGE_FORWARD_MAX_BYTES),
    "im_emojis": ("im.emojis", 30.0, IM_EMOJIS_MAX_BYTES),
    "im_read_state": ("im.read_state", 15.0, IM_READ_STATE_MAX_BYTES),
    "im_link_preview": ("im.link_preview", 20.0, IM_LINK_PREVIEW_MAX_BYTES),
    "im_emoji_catalog": ("im.emoji_catalog", 15.0, IM_EMOJI_CATALOG_MAX_BYTES),
    "im_chat_info": ("im.chat_info", 15.0, IM_CHAT_INFO_MAX_BYTES),
    "im_user_profile": ("im.user_profile", 15.0, IM_USER_PROFILE_MAX_BYTES),
    "im_chat_resources": ("im.chat_resources", 15.0, IM_CHAT_RESOURCES_MAX_BYTES),
    "im_send": ("im.send", 20.0, IM_SEND_MAX_BYTES),
    "im_reply": ("im.reply", 20.0, IM_SEND_MAX_BYTES),
    "im_mark_read": ("im.mark_read", 10.0, IM_MARK_READ_MAX_BYTES),
    "im_forward": ("im.forward", 30.0, IM_SEND_MAX_BYTES),
    "im_recall": ("im.recall", 15.0, IM_RECALL_MAX_BYTES),
    "im_edit": ("im.edit", 20.0, IM_EDIT_MAX_BYTES),
    "im_set_pin": ("im.set_pin", 15.0, IM_CHAT_STATE_MAX_BYTES),
    "im_set_mute": ("im.set_mute", 15.0, IM_CHAT_STATE_MAX_BYTES),
    "workbench_view": ("workbench.view", 15.0, WORKBENCH_VIEW_MAX_BYTES),
    "workbench_action": ("workbench.action", 20.0, WORKBENCH_ACTION_MAX_BYTES),
}
HOST_TO_PLUGIN_RPCS: dict[str, str] = {
    "connector.inbox": "拉取连接器只读收件箱摘要列表",
    "im.chats": "工作台聊天页拉取会话列表与未读计数",
    "im.contacts_search": "工作台聊天页按关键词搜索联系人",
    "im.chats_search": "工作台聊天页按关键词搜索群聊或会话",
    "im.search": "工作台聊天页单次聚合搜索联系人、群聊与消息正文（声明 search_filters 时另按发送人、时间和附件类型筛）",
    "im.open_dm": "按联系人打开或创建私聊会话",
    "im.messages": "拉取会话消息列表（必须按从旧到新排序返回）",
    "im.threads": "拉取话题群的话题卡片列表与最新回复预览",
    "im.thread_messages": "拉取单个话题串的主贴与按位次正序排列的回复流",
    "im.members": "拉取群成员列表供 @ 补全与头像展示",
    "im.media": "按消息与资源键下载图片、普通文件、语音或视频到插件数据目录并返回本地路径（图片带 variant：thumb 缩略档、full 原图）",
    "im.avatars": "批量拉取联系人与群头像（单次最多 20 个键）",
    "im.send": "在工作台聊天页向目标会话发送文本、图片、文件或新话题",
    "im.reply": "在工作台聊天页回复指定消息或话题（可附带图片或文件）",
    "im.mark_read": "仅在插件本地记录工作台已读游标与角标汇总（绝不上报上游平台已读态）",
    "im.merge_forward": "展开一条合并转发消息里的原消息列表（只读，嵌套过深时标 depth_limited）",
    "im.emojis": "按表情 key 批量取表情图存到插件数据目录（单次最多 64 个键）",
    "im.read_state": "只读查询消息的已读未读人数或单条消息的已读未读成员（绝不产生已读回执）",
    "im.forward": "把一条或几条消息逐条或合并转发到别的会话（写操作，三态回执）",
    "im.recall": "撤回使用者自己发出的一条消息（写操作）",
    "im.edit": "编辑使用者自己发出的一条文本消息（写操作）",
    "im.link_preview": "按需把消息里的链接换成标题和预览卡（只读，单次最多 50 条，不在后台批量扫）",
    "im.emoji_catalog": "拉取表情面板的分组和表情 key、名称（只读，表情图仍走 im.emojis）",
    "im.chat_info": "拉取一个会话的资料和群公告（只读，文档公告只给链接、不预读）",
    "im.user_profile": "拉取一个人的资料卡（只读）",
    "im.chat_resources": "按类别（文件、图片和视频、文档、链接）分页拉取一个会话里发过的资源，可按发送人和时间筛（只读）",
    "im.set_pin": "置顶或取消置顶一个会话（写操作，改原平台的会话列表，不碰已读）",
    "im.set_mute": "打开或关闭一个会话的免打扰（写操作，改原平台的会话列表，不碰已读）",
    "workbench.view": "拉取 list_detail 或 dashboard 工作台页面数据",
    "workbench.action": "执行工作台页面触发的动作",
}
HOST_TO_PLUGIN_NOTIFICATIONS: dict[str, str] = {}
PLUGIN_TO_HOST_RPCS: dict[str, str] = {}
PLUGIN_TO_HOST_NOTIFICATIONS: dict[str, str] = {
    "workbench.dirty": "通知工作台对应插件页面或会话有新数据可静默刷新（0.5 秒节流）",
    "auth.status": "上报多轨登录态变化（单帧上限 4 KiB），刷新设置页账号卡片",
}

_SECRET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_TRACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_MARKET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,96}$")
_PREVIEW_ID_RE = re.compile(r"^preview-[0-9a-f]{24}$")
_DIGEST_RE = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")
_PIN_RE = re.compile(r"^\d{4,12}$")
_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,50}$")
_ACTION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_ENTRY_ID_RE = plugin_manifest.WORKBENCH_ENTRY_ID_RE

_VALID_SOURCES = frozenset({"builtin", "official", "private", "local"})
_VALID_CAPABILITIES = frozenset({
    "channel", "connector", "declarative", "core_hook", "environment_adapter", "acp_agent", "quota_source", "workbench",
    "model_gateway", "background_monitor",
})
_VALID_CATEGORIES = frozenset({"channel", "connector", "tool", "agent"})
_VALID_UPGRADE_STATES = frozenset({"available", "needs_permission", "waiting_idle", "skipped", "failed"})
_VALID_OP_STEP_KEYS = frozenset({"download", "verify", "unpack", "check", "install", "start", "stop", "remove"})
_VALID_IM_FILTERS = frozenset({"all", "dm", "group", "unread", "mention"})
_VALID_BADGE_TONES = frozenset({"neutral", "accent", "wait", "fail"})
_VALID_SEND_OUTCOMES = frozenset({"SENT", "NOT_SENT", "UNCERTAIN"})
# The capability an im_chat entry declares before the page may use each of these actions, and what the page is told otherwise.
IM_ACTION_CAPABILITY: dict[str, tuple[str, str]] = {
    "im_merge_forward": ("merge_forward_detail", "这个聊天插件不支持展开合并转发"),
    "im_emojis": ("emoji_assets", "这个聊天插件不提供表情图"),
    "im_read_state": ("message_read_state", "这个聊天插件不支持查看已读状态"),
    "im_forward": ("forward_message", "这个聊天插件不支持转发消息"),
    "im_recall": ("recall_own_message", "这个聊天插件不支持撤回消息"),
    "im_edit": ("edit_own_message", "这个聊天插件不支持编辑消息"),
    "im_link_preview": ("link_preview", "这个聊天插件不提供链接预览"),
    "im_emoji_catalog": ("emoji_catalog", "这个聊天插件不提供表情面板"),
    "im_chat_info": ("chat_info", "这个聊天插件不提供会话资料"),
    "im_user_profile": ("user_profile", "这个聊天插件不提供资料卡"),
    "im_set_pin": ("set_chat_pin", "这个聊天插件不支持置顶会话"),
    "im_set_mute": ("set_chat_mute", "这个聊天插件不支持免打扰"),
    "im_chat_resources": ("chat_resources", "这个聊天插件不支持按类别看会话里的文件和链接"),
}
# What an entry declares before an option of an action it has anyway may be used, and what the page is told otherwise.
IM_OPTION_CAPABILITY: dict[str, tuple[str, str]] = {
    "markdown": ("send_markdown", "这个聊天插件只能发纯文本，不支持 Markdown 格式"),
    "filters": ("search_filters", "这个聊天插件不支持按发送人、时间或附件类型筛选"),
}
_MANAGED_LIST_FIELD_TYPES = frozenset({"text", "select"})
_MANAGED_LIST_TONES = frozenset({"ok", "done", "run", "wait", "warn", "fail", "stop"})
_MANAGED_LIST_FIELD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_MANAGED_LIST_MAX_FIELDS = 8
_MANAGED_LIST_MAX_OPTIONS = 40
_MANAGED_LIST_MAX_ACTIONS = 6
_MANAGED_LIST_MAX_ITEMS = 200
_STEP_RUNNING = plugin_ops.VALID_STEP_STATES[1]
_STEP_DONE = plugin_ops.VALID_STEP_STATES[2]
_STEP_FAILED = plugin_ops.VALID_STEP_STATES[3]
_STEP_SKIPPED = plugin_ops.VALID_STEP_STATES[4]

HOOK_LABELS: dict[str, str] = {
    "proxy_sender": "飞书代答发送与登录",
    "service_hosting": "本机服务托管启动",
    "deploy_check": "发版前环境预检",
    "claude_turn": "Claude Code 请求中继与网关接入",
    "claude_models": "Claude Code 扩展模型目录",
    "quota_sources": "账号与额度数据源",
    "agy_models": "Antigravity 扩展模型目录",
    "agy_turn": "Antigravity 请求拦截与网关接入",
}


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _clip_chars(text: Any, limit: int) -> str:
    raw = str(text or "").strip()
    if len(raw) <= limit:
        return raw
    return raw[: max(1, limit - 1)] + "…"


def _merged_workbench_state(own: dict[str, Any] | None, fallback: dict[str, Any] | None) -> dict[str, Any] | None:
    """The live fields of one workbench entry from its own key and the ``(plugin, "default")`` key of dirty hints that named no entry.
    The newer wins field by field (``dirty_rev`` for the dirty fields, ``badge_rev`` for the badge): picking one key whole let the
    entry's own key, once a local read wrote it, shadow every later hint that came without an entry id."""
    if not fallback:
        return own
    if not own:
        return fallback
    out: dict[str, Any] = {}
    badge_src = own if int(own.get("badge_rev") or 0) >= int(fallback.get("badge_rev") or 0) else fallback
    if badge_src.get("badge"):
        out["badge"] = badge_src["badge"]
    if badge_src.get("badge_rev"):
        out["badge_rev"] = badge_src["badge_rev"]
    dirty_rev = max(int(own.get("dirty_rev") or 0), int(fallback.get("dirty_rev") or 0))
    if dirty_rev:
        out["dirty_rev"] = dirty_rev
    logs = {int(ev["rev"]): ev for ev in [*(fallback.get("dirty_log") or ()), *(own.get("dirty_log") or ())]}
    if logs:
        out["dirty_log"] = [logs[rev] for rev in sorted(logs)[-WORKBENCH_DIRTY_LOG_MAX:]]
    return out


def _im_chats_summary(raw: Any) -> dict[str, int]:
    """``summary`` of an ``im_chats`` answer: the plugin's counts over all its chats (unread, unmuted, mentioned ...), which the
    page shows on its tabs instead of counting the 40 rows it has. Only a flat map of snake_case names to non-negative integers,
    IM_SUMMARY_KEYS_MOST of them at most; anything else is dropped."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key, val in raw.items():
        if len(out) >= IM_SUMMARY_KEYS_MOST:
            break
        if isinstance(key, str) and _SUMMARY_KEY_RE.fullmatch(key) and isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            out[key] = val
    return out


def _to_unix_sec(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value) if value > 0 else 0
    if isinstance(value, str) and value.strip():
        parsed = epoch_seconds(value.strip())
        return int(parsed) if parsed is not None and parsed > 0 else 0
    return 0


def _map_source(raw: Any) -> str:
    text = str(raw or "local").strip().lower()
    if text == "custom":
        return "private"
    return text if text in _VALID_SOURCES else "local"


def _map_runtime_kind(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text == "core_hook":
        return "builtin"
    if text == "declarative":
        return "declarative"
    return "process"


def _safe_https_url(raw: Any) -> str:
    url = str(raw or "").strip()
    if not url or any(ch.isspace() for ch in url):
        return ""
    parts = urlsplit(url)
    return url if parts.scheme == "https" and parts.netloc else ""


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _safe_link_url(raw: Any) -> str:
    """A settings page's status or managed-list link: any https address, or http on this machine's loopback (a plugin's
    local page, which the page only makes clickable when it is opened on this machine too); '' for anything else."""
    url = str(raw or "").strip()
    if not url or any(ch.isspace() or ord(ch) < 32 for ch in url) or len(url) > 1024:
        return ""
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.netloc:
        return url
    return url if parts.scheme == "http" and (parts.hostname or "") in _LOOPBACK_HOSTS else ""


def _normalize_managed_list_fields(raw_fields: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_fields, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in raw_fields:
        if len(out) >= _MANAGED_LIST_MAX_FIELDS:
            break
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        label = _clip_chars(row.get("label") or "", 60)
        if not name or not _MANAGED_LIST_FIELD_NAME_RE.fullmatch(name) or name in seen or not label:
            continue
        ftype = str(row.get("type") or "text").strip().lower()
        if ftype not in _MANAGED_LIST_FIELD_TYPES:
            continue
        field: dict[str, Any] = {"name": name, "label": label, "type": ftype}
        placeholder = _clip_chars(row.get("placeholder") or "", 120)
        if placeholder:
            field["placeholder"] = placeholder
        if row.get("required") is True:
            field["required"] = True
        raw_val = row.get("value") if isinstance(row.get("value"), str) else row.get("default")
        if isinstance(raw_val, str) and raw_val:
            field["value"] = _clip_chars(raw_val, 1024)
        if ftype == "select":
            raw_opts = row.get("options")
            if not isinstance(raw_opts, list):
                continue
            opts: list[dict[str, str]] = []
            for opt in raw_opts:
                if len(opts) >= _MANAGED_LIST_MAX_OPTIONS:
                    break
                if not isinstance(opt, dict):
                    continue
                oval = str(opt.get("value") if opt.get("value") is not None else "").strip()
                olabel = _clip_chars(opt.get("label") or oval, 60)
                if olabel:
                    opts.append({"value": _clip_chars(oval, 128), "label": olabel})
            if not opts:
                continue
            field["options"] = opts
        seen.add(name)
        out.append(field)
    return out


def _normalize_managed_list_section(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and whitelist a declarative ``managed_list`` section (no HTML/iframe, safe links, bounded counts)."""
    out: dict[str, Any] = {
        "id": _clip_chars(raw.get("id") or "managed_list", 64),
        "kind": "managed_list",
    }
    for key, limit in (("title", 80), ("description", 240), ("empty_text", 160)):
        val = _clip_chars(raw.get(key) or "", limit)
        if val:
            out[key] = val
    raw_add = raw.get("add")
    if isinstance(raw_add, dict):
        act_id = str(raw_add.get("action_id") or "").strip()
        fields = _normalize_managed_list_fields(raw_add.get("fields"))
        if act_id and _ACTION_ID_RE.fullmatch(act_id) and fields:
            out["add"] = {
                "action_id": act_id,
                "submit_label": _clip_chars(raw_add.get("submit_label") or "添加", 32),
                "fields": fields,
            }
    raw_items = raw.get("items")
    items: list[dict[str, Any]] = []
    if isinstance(raw_items, list):
        for entry in raw_items[:_MANAGED_LIST_MAX_ITEMS]:
            if not isinstance(entry, dict):
                continue
            item_id = _clip_chars(entry.get("id") or "", 128)
            title = _clip_chars(entry.get("title") or "", 120)
            if not item_id or not title:
                continue
            item: dict[str, Any] = {"id": item_id, "title": title}
            subtitle = _clip_chars(entry.get("subtitle") or "", 240)
            if subtitle:
                item["subtitle"] = subtitle
            badge = _clip_chars(entry.get("badge") or "", 32)
            if badge:
                item["badge"] = badge
            tone = str(entry.get("tone") or "").strip().lower()
            if tone in _MANAGED_LIST_TONES:
                item["tone"] = tone
            link_url = _safe_link_url(entry.get("link_url"))
            if link_url:
                item["link_url"] = link_url
                link_label = _clip_chars(entry.get("link_label") or "", 40)
                if link_label:
                    item["link_label"] = link_label
            raw_actions = entry.get("actions")
            if isinstance(raw_actions, list):
                actions: list[dict[str, Any]] = []
                for act in raw_actions:
                    if len(actions) >= _MANAGED_LIST_MAX_ACTIONS:
                        break
                    if not isinstance(act, dict):
                        continue
                    aid = str(act.get("action_id") or "").strip()
                    alabel = _clip_chars(act.get("label") or "", 32)
                    if not aid or not _ACTION_ID_RE.fullmatch(aid) or not alabel:
                        continue
                    norm_act: dict[str, Any] = {"action_id": aid, "label": alabel}
                    if act.get("danger") is True:
                        norm_act["danger"] = True
                    confirm_text = _clip_chars(act.get("confirm_text") or "", 200)
                    if confirm_text:
                        norm_act["confirm_text"] = confirm_text
                    submit_label = _clip_chars(act.get("submit_label") or "", 32)
                    if submit_label:
                        norm_act["submit_label"] = submit_label
                    act_fields = _normalize_managed_list_fields(act.get("fields"))
                    if act_fields:
                        norm_act["fields"] = act_fields
                    actions.append(norm_act)
                if actions:
                    item["actions"] = actions
            items.append(item)
        if len(raw_items) > _MANAGED_LIST_MAX_ITEMS:
            out["truncated"] = True
            out["omitted_count"] = len(raw_items) - _MANAGED_LIST_MAX_ITEMS
    out["items"] = items
    return out


def _safe_card_url(raw: Any) -> str:
    """Validate an external URL inside a structured IM card or summary card: allow http(s) and mailto only."""
    if not isinstance(raw, str):
        return ""
    url = raw.strip()
    if not url or len(url) > 2048 or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return ""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme in ("https", "http") and parts.netloc:
        return url
    if scheme == "mailto" and parts.path:
        return url
    return ""


_CARD_PX_RE = re.compile(r"(\d{1,6}(?:\.\d{1,3})?)px")


def _card_px(raw: Any, low: int, high: int) -> int | None:
    """A card length in whole pixels from ``low`` to ``high``: an int, a float (rounded) or a string like ``"28px"``; None for
    anything else, a value out of range included (the page then draws as if the plugin had not said it)."""
    if isinstance(raw, str):
        match = _CARD_PX_RE.fullmatch(raw.strip().lower())
        if match is None:
            return None
        raw = float(match.group(1))
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or (isinstance(raw, float) and not math.isfinite(raw)):
        return None
    value = round(raw)
    return value if low <= value <= high else None


def _card_word(raw: Any, allowed: frozenset[str]) -> str | None:
    value = raw.strip().lower() if isinstance(raw, str) else ""
    return value if value in allowed else None


def _card_flag(raw: Any) -> bool | None:
    return raw if isinstance(raw, bool) else None


def _one_of(allowed: frozenset[str]) -> Callable[[Any], str | None]:
    return lambda raw: _card_word(raw, allowed)


def _px_in(low: int, high: int) -> Callable[[Any], int | None]:
    return lambda raw: _card_px(raw, low, high)


# The optional layout fields of data contract v96 (docs/web.md 数据约定 v96) by block type: key -> the check that gives the value
# the page draws, or None to drop it. Nothing here is required: a card from a plugin that says none of them is drawn as before.
_CARD_LAYOUT: dict[str, dict[str, Callable[[Any], Any]]] = {
    "markdown": {"size": _one_of(IM_CARD_TEXT_SIZES)},
    "rich": {"size": _one_of(IM_CARD_TEXT_SIZES)},
    "image": {
        "width": _px_in(*IM_CARD_IMAGE_PX),
        "height": _px_in(*IM_CARD_IMAGE_PX),
        "fit": _one_of(frozenset({"cover", "contain"})),
        "radius": lambda raw: _card_word(raw, frozenset({"full"})) or _card_px(raw, *IM_CARD_IMAGE_RADIUS_PX),
        "compact": _card_flag,
        "preview": _card_flag,
        # The picture's own size, for its shape before it loads; never in place of ``width`` / ``height`` (the size to draw).
        "natural_width": _px_in(1, IM_CARD_NATURAL_PX_MAX),
        "natural_height": _px_in(1, IM_CARD_NATURAL_PX_MAX),
    },
    "panel": {
        "borderless": _card_flag,
        "icon_position": _one_of(frozenset({"left", "right", "inline"})),
        "title_size": _one_of(IM_CARD_TEXT_SIZES),
        "title_tone": _one_of(IM_CARD_TONES),
    },
    "container": {
        "border": _card_flag,
        "solid": _card_flag,
        "padding": _one_of(IM_CARD_SPACINGS),
        "radius": _px_in(*IM_CARD_BOX_RADIUS_PX),
        "width": _one_of(IM_CARD_FILLS),
        "height": _px_in(*IM_CARD_BOX_HEIGHT_PX),
        "url": lambda raw: _safe_card_url(raw) or None,
    },
    "columns": {"gap": _one_of(IM_CARD_SPACINGS), "wrap": _one_of(frozenset({"never", "narrow"})), "tone": _one_of(IM_CARD_TONES)},
    "divider": {"spacing": _one_of(frozenset({"tight", "normal"}))},
}
_CARD_COLUMN_LAYOUT: dict[str, Callable[[Any], Any]] = {"padding": _one_of(IM_CARD_SPACINGS)}
_CARD_ACTION_LAYOUT: dict[str, Callable[[Any], Any]] = {
    "size": _one_of(frozenset({"xs", "sm", "md"})),
    "width": _one_of(IM_CARD_FILLS),
    "multiline": _card_flag,
}


def _card_layout(raw: dict[str, Any], spec: dict[str, Callable[[Any], Any]]) -> dict[str, Any]:
    """The fields of ``spec`` that ``raw`` says in a form the page draws; the rest are dropped."""
    out: dict[str, Any] = {}
    for key, check in spec.items():
        value = check(raw.get(key))
        if value is not None:
            out[key] = value
    return out


def _clean_card_text(raw: Any, redactor: plugin_logs.PluginLogRing, limit: int) -> tuple[str, bool]:
    if not isinstance(raw, str):
        return "", False
    cleaned = redactor.sanitize(raw).replace(plugin_logs.REDACTED, "***")
    if len(cleaned) <= limit:
        return cleaned, False
    return cleaned[: max(0, limit - 1)] + "…", True


def _card_text(raw: Any, redactor: plugin_logs.PluginLogRing, limit: int) -> tuple[str, bool]:
    """The words of a structured card (``_normalize_im_card``) as ``_clean_card_text`` gives them, except that only the plugin's
    own registered secrets are hidden (PluginLogRing.strip_known). A card is what people and bots wrote in a chat: its prose and
    code spans say ``token=`` or ``Bearer`` often, and the generic patterns, made for logs, ate the closing backtick of such a span
    so the rest of the card read as code."""
    if not isinstance(raw, str):
        return "", False
    cleaned = redactor.strip_known(raw).replace(plugin_logs.REDACTED, "***")
    if len(cleaned) <= limit:
        return cleaned, False
    return cleaned[: max(0, limit - 1)] + "…", True


def _normalize_card_tags(raw: Any, redactor: plugin_logs.PluginLogRing, limit: int = 6) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:limit]:
        if not isinstance(item, dict):
            continue
        text, _ = _card_text(item.get("text"), redactor, 40)
        text = text.strip()
        if not text:
            continue
        entry: dict[str, Any] = {"text": text}
        tone = str(item.get("tone") or "").strip().lower()
        if tone in IM_CARD_TONES:
            entry["tone"] = tone
        if item.get("solid") is True:
            entry["solid"] = True
        out.append(entry)
    return out


def _is_action_row(raw: Any, depth: int = 0) -> bool:
    """Whether a raw card block holds buttons and nothing else: an ``actions`` block, or a column set or a container of such rows
    only (a platform's button bar is often a column set with one button in each column)."""
    if not isinstance(raw, dict) or depth > IM_CARD_MAX_DEPTH:
        return False
    btype = raw.get("type")
    if btype == "actions":
        return True
    if btype == "columns" and isinstance(raw.get("columns"), list):
        subs = [block for col in raw["columns"] if isinstance(col, dict) and isinstance(col.get("blocks"), list)
                for block in col["blocks"]]
    elif btype == "container" and isinstance(raw.get("blocks"), list):
        subs = raw["blocks"]
    else:
        return False
    return bool(subs) and all(_is_action_row(block, depth + 1) for block in subs)


def _normalize_card_blocks(
    raw_blocks: Any,
    redactor: plugin_logs.PluginLogRing,
    depth: int,
    state: dict[str, Any],
) -> list[dict[str, Any]]:
    """The blocks a card may hold, ``state['count']`` the leaves taken so far against IM_CARD_MAX_BLOCKS: a column set, a panel and a
    container count for none themselves, only what they hold does (a platform nests most cards a few levels, and counting the
    wrappers cut real content short)."""
    if not isinstance(raw_blocks, list) or depth > IM_CARD_MAX_DEPTH:
        if isinstance(raw_blocks, list) and raw_blocks:
            state["truncated"] = True
        return []
    out: list[dict[str, Any]] = []
    for item in raw_blocks:
        if state["count"] >= IM_CARD_MAX_BLOCKS:
            state["truncated"] = True
            break
        if not isinstance(item, dict):
            continue
        btype = str(item.get("type") or "").strip()
        if not btype:
            continue
        block = _normalize_one_card_block(btype, item, redactor, depth, state)
        if block is not None:
            block.update(_card_layout(item, _CARD_LAYOUT.get(block["type"], {})))
            out.append(block)
    return out


def _normalize_card_column(col: dict[str, Any], redactor: plugin_logs.PluginLogRing, depth: int, state: dict[str, Any]) -> dict[str, Any]:
    """One column of a ``columns`` block: its blocks, ``weight`` (1..12), ``width`` (IM_CARD_COLUMN_WIDTHS or pixels in
    IM_CARD_COLUMN_PX, ``_card_px``), ``align`` / ``valign``, ``tone`` and ``padding``, each kept only when it is one the page
    draws."""
    col_out: dict[str, Any] = {"blocks": _normalize_card_blocks(col.get("blocks"), redactor, depth + 1, state)}
    weight = col.get("weight")
    if isinstance(weight, (int, float)) and not isinstance(weight, bool) and 1 <= weight <= 12:
        col_out["weight"] = int(weight) if float(weight).is_integer() else round(float(weight), 2)
    width = _card_word(col.get("width"), IM_CARD_COLUMN_WIDTHS) or _card_px(col.get("width"), *IM_CARD_COLUMN_PX)
    if width is not None:
        col_out["width"] = width
    for key, allowed in (("align", IM_CARD_ALIGNS), ("valign", IM_CARD_VALIGNS)):
        value = str(col.get(key) or "").strip().lower()
        if value in allowed:
            col_out[key] = value
    tone = str(col.get("tone") or "").strip().lower()
    if tone in IM_CARD_TONES:
        col_out["tone"] = tone
    col_out.update(_card_layout(col, _CARD_COLUMN_LAYOUT))
    return col_out


def _normalize_one_card_block(
    btype: str,
    item: dict[str, Any],
    redactor: plugin_logs.PluginLogRing,
    depth: int,
    state: dict[str, Any],
) -> dict[str, Any] | None:
    if btype == "markdown":
        content, cut = _card_text(item.get("content"), redactor, IM_CARD_MAX_MD_CHARS)
        if not content.strip():
            return None
        if cut:
            state["truncated"] = True
        state["count"] += 1
        return {"type": "markdown", "content": content}

    if btype == "rich":
        # Paragraphs, headings and list items with coloured words (a text span's ``tone``) and inline tags (``tag`` spans): what
        # a platform's card says in colour, which plain Markdown cannot carry. The same blocks as a message's ``rich_blocks``.
        room = IM_CARD_MAX_BLOCKS - state["count"]
        rich = _normalize_rich_blocks(item.get("blocks"), redactor, card=True)
        if len(rich) > room:
            rich = rich[:room]
            state["truncated"] = True
        if not rich:
            return None
        state["count"] += len(rich)
        return {"type": "rich", "blocks": rich}

    if btype == "note":
        content, cut = _card_text(item.get("content"), redactor, 600)
        if not content.strip():
            return None
        if cut:
            state["truncated"] = True
        state["count"] += 1
        return {"type": "note", "content": content}

    if btype == "divider":
        state["count"] += 1
        return {"type": "divider"}

    if btype == "tags":
        tags = _normalize_card_tags(item.get("items"), redactor, 12)
        if not tags:
            return None
        state["count"] += 1
        return {"type": "tags", "items": tags}

    if btype == "fields":
        raw_items = item.get("items")
        if not isinstance(raw_items, list):
            return None
        fields: list[dict[str, Any]] = []
        for idx, entry in enumerate(raw_items):
            if idx >= 24:
                state["truncated"] = True
                break
            if not isinstance(entry, dict):
                continue
            md, cut = _card_text(entry.get("markdown"), redactor, 1200)
            if not md.strip():
                continue
            if cut:
                state["truncated"] = True
            field: dict[str, Any] = {"markdown": md}
            if entry.get("short") is True:
                field["short"] = True
            fields.append(field)
        if not fields:
            return None
        state["count"] += 1
        return {"type": "fields", "items": fields}

    if btype == "columns":
        raw_cols = item.get("columns")
        if not isinstance(raw_cols, list):
            return None
        cols = [_normalize_card_column(col, redactor, depth, state) for col in raw_cols[:6] if isinstance(col, dict)]
        if not any(col["blocks"] for col in cols):
            return None  # Nothing in any column: a set of empty columns draws nothing.
        return {"type": "columns", "columns": cols}

    if btype == "panel":
        title, _ = _card_text(item.get("title"), redactor, 200)
        sub_blocks = _normalize_card_blocks(item.get("blocks"), redactor, depth + 1, state)
        if not sub_blocks:
            state["count"] += 1  # A panel with nothing inside is its title alone: one leaf.
        out: dict[str, Any] = {"type": "panel", "title": title.strip() or "详情", "blocks": sub_blocks}
        if item.get("expanded") is True:
            out["expanded"] = True
        return out

    if btype == "container":
        sub_blocks = _normalize_card_blocks(item.get("blocks"), redactor, depth + 1, state)
        if not sub_blocks:
            return None
        out = {"type": "container", "blocks": sub_blocks}
        tone = str(item.get("tone") or "").strip().lower()
        if tone in IM_CARD_TONES:
            out["tone"] = tone
        return out

    if btype == "table":
        tbl = item.get("table")
        if not isinstance(tbl, dict):
            return None
        raw_cols = tbl.get("columns")
        raw_rows = tbl.get("rows")
        if not isinstance(raw_cols, list) or not raw_cols:
            return None
        cols = [_card_text(c, redactor, 80)[0].strip() for c in raw_cols[:12]]
        rows: list[list[str]] = []
        if isinstance(raw_rows, list):
            for idx, row in enumerate(raw_rows):
                if idx >= 50:
                    state["truncated"] = True
                    break
                if not isinstance(row, list):
                    continue
                rows.append([_card_text(str(cell), redactor, 240)[0] for cell in row[: len(cols)]])
        table_out: dict[str, Any] = {"columns": cols, "rows": rows}
        ps = tbl.get("page_size")
        if isinstance(ps, int) and not isinstance(ps, bool) and 1 <= ps <= 50:
            table_out["page_size"] = ps
        state["count"] += 1
        return {"type": "table", "table": table_out}

    if btype == "image":
        # ``image_id`` is never the plugin's: Covey puts on the ids the page already has once the page is cleaned
        # (WebPlugins._attach_known_images), as for every picture of a message.
        raw_rkey = str(item.get("resource_key") or "").strip()
        rkey = raw_rkey if len(raw_rkey) <= 256 else ""
        alt, _ = _card_text(item.get("alt"), redactor, 160)
        if not rkey and not alt.strip():
            return None
        out = {"type": "image"}
        if rkey:
            out["resource_key"] = rkey
        if alt.strip():
            out["alt"] = alt.strip()
        ar = item.get("aspect_ratio")
        if isinstance(ar, (int, float)) and not isinstance(ar, bool) and 0.1 <= float(ar) <= 10.0:
            out["aspect_ratio"] = round(float(ar), 3)
        state["count"] += 1
        return out

    if btype == "file":
        name, _ = _card_text(item.get("name"), redactor, 200)
        summary, _ = _card_text(item.get("summary"), redactor, 200)
        if not name.strip() and not summary.strip():
            return None
        out = {"type": "file", "name": name.strip() or summary.strip()}
        if summary.strip():
            out["summary"] = summary.strip()
        sb = item.get("size_bytes")
        if isinstance(sb, int) and not isinstance(sb, bool) and sb >= 0:
            out["size_bytes"] = sb
        raw_rkey = str(item.get("resource_key") or "").strip()
        rkey = raw_rkey if len(raw_rkey) <= 256 else ""
        if rkey:
            out["resource_key"] = rkey
        state["count"] += 1
        return out

    if btype == "actions":
        raw_items = item.get("items")
        if not isinstance(raw_items, list):
            return None
        actions: list[dict[str, Any]] = []
        for entry in raw_items[:12]:
            if not isinstance(entry, dict):
                continue
            label, _ = _card_text(entry.get("label"), redactor, 80)
            if not label.strip():
                continue
            act: dict[str, Any] = {"label": label.strip()}
            kind = str(entry.get("kind") or "").strip()
            if kind in IM_CARD_ACTION_KINDS:
                act["kind"] = kind
            style = str(entry.get("style") or "").strip()
            if style in IM_CARD_ACTION_STYLES:
                act["style"] = style
            url = _safe_card_url(entry.get("url"))
            if url:
                act["url"] = url
            if entry.get("disabled") is True:
                act["disabled"] = True
            placeholder, _ = _card_text(entry.get("placeholder"), redactor, 80)
            if placeholder.strip():
                act["placeholder"] = placeholder.strip()
            act.update(_card_layout(entry, _CARD_ACTION_LAYOUT))
            actions.append(act)
        if not actions:
            return None
        state["count"] += 1
        return {"type": "actions", "items": actions}

    if btype == "unsupported":
        label, _ = _card_text(item.get("label"), redactor, 120)
        state["count"] += 1
        return {"type": "unsupported", "label": label.strip() or "暂不支持在网页中展示该模块"}

    return None


def _normalize_im_card(raw: Any, redactor: plugin_logs.PluginLogRing) -> dict[str, Any] | None:
    """Validate, redact and enforce the block and 16 KiB budgets on a structured IM card. A card's last block, when it is a row
    of buttons (``_is_action_row``), is taken first and kept last whatever the budgets cut: those buttons are what a card is
    there for (approve, open, see the result), and cutting from the end dropped them first."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    raw_hdr = raw.get("header")
    if isinstance(raw_hdr, dict):
        title, _ = _card_text(raw_hdr.get("title"), redactor, 200)
        subtitle, _ = _card_text(raw_hdr.get("subtitle"), redactor, 240)
        hdr: dict[str, Any] = {"title": title.strip()}
        if subtitle.strip():
            hdr["subtitle"] = subtitle.strip()
        tone = str(raw_hdr.get("tone") or "").strip().lower()
        if tone in IM_CARD_TONES:
            hdr["tone"] = tone
        tags = _normalize_card_tags(raw_hdr.get("tags"), redactor, 6)
        if tags:
            hdr["tags"] = tags
        open_url = _safe_card_url(raw_hdr.get("open_url"))
        if open_url:
            hdr["open_url"] = open_url
        if hdr["title"] or hdr.get("tags"):
            out["header"] = hdr
    density = _card_word(raw.get("density"), frozenset({"compact", "normal"}))
    if density:
        out["density"] = density
    # Where the header itself goes (v96), kept apart from the header's ``open_url`` and the chat's: a page linked the whole header
    # to whatever URL the card had, and showed an arrow on headers that go nowhere.
    header_url = _safe_card_url(raw.get("header_url"))
    if header_url and "header" in out:
        out["header_url"] = header_url

    state: dict[str, Any] = {"count": 0, "truncated": bool(raw.get("truncated") is True)}
    raw_blocks = raw.get("blocks") if isinstance(raw.get("blocks"), list) else []
    tail: list[dict[str, Any]] = []
    if raw_blocks and _is_action_row(raw_blocks[-1]):
        tail = _normalize_card_blocks(raw_blocks[-1:], redactor, 0, state)
        raw_blocks = raw_blocks[:-1]
    body = _normalize_card_blocks(raw_blocks, redactor, 0, state)
    out["blocks"] = [*body, *tail]
    if raw.get("needs_source_app") is True:
        out["needs_source_app"] = True
    if raw.get("streaming") is True:
        out["streaming"] = True
    if state["truncated"]:
        out["truncated"] = True

    if not out.get("header") and not out["blocks"]:
        return None

    # Enforce the per-card 16 KiB budget without silent truncation: the body is cut from its end, the note says so, the buttons stay.
    if _json_bytes(out) > IM_CARD_MAX_BYTES:
        note_block = {"type": "note", "content": IM_CARD_TRUNCATED_NOTE}
        trimmed = list(body)
        while trimmed and _json_bytes({**out, "blocks": [*trimmed, note_block, *tail], "truncated": True}) > IM_CARD_MAX_BYTES:
            trimmed.pop()
        kept = [*trimmed, note_block, *tail]
        out["blocks"] = kept if _json_bytes({**out, "blocks": kept, "truncated": True}) <= IM_CARD_MAX_BYTES else [note_block]
        out["truncated"] = True
    return out


def _normalize_summary_card(raw: Any, redactor: plugin_logs.PluginLogRing) -> dict[str, Any] | None:
    """Validate and redact an optional summary_card (link/doc/share_chat/share_user/forward)."""
    if not isinstance(raw, dict):
        return None
    variant = str(raw.get("variant") or "").strip()
    if variant not in IM_SUMMARY_VARIANTS:
        return None
    title, _ = _clean_card_text(raw.get("title"), redactor, 200)
    if not title.strip():
        return None
    out: dict[str, Any] = {"variant": variant, "title": title.strip()}
    subtitle, _ = _clean_card_text(raw.get("subtitle"), redactor, 300)
    if subtitle.strip():
        out["subtitle"] = subtitle.strip()
    url = _safe_card_url(raw.get("url"))
    if url:
        out["url"] = url
    cnt = raw.get("count")
    if isinstance(cnt, int) and not isinstance(cnt, bool) and cnt >= 0:
        out["count"] = cnt
    raw_previews = raw.get("previews")
    if isinstance(raw_previews, list):
        previews: list[dict[str, str]] = []
        for entry in raw_previews[:6]:
            if not isinstance(entry, dict):
                continue
            sender, _ = _clean_card_text(entry.get("sender"), redactor, 80)
            text, _ = _clean_card_text(entry.get("text"), redactor, 240)
            if sender.strip() or text.strip():
                previews.append({"sender": sender.strip(), "text": text.strip()})
        if previews:
            out["previews"] = previews
    doc_type = raw.get("doc_type")
    if isinstance(doc_type, str) and _DOC_TYPE_RE.fullmatch(doc_type.strip().lower()):
        out["doc_type"] = doc_type.strip().lower()
    for key in ("icon_key", "cover_key"):
        value = _key_text(raw.get(key), 256)
        if value:
            out[key] = value
    return out


def _key_text(raw: Any, limit: int) -> str:
    """An id or a resource key from the plugin: a non-empty string of at most ``limit`` characters, trimmed; else ''."""
    if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > limit or "\x00" in raw:
        return ""
    return raw.strip()


def _count(raw: Any, lo: int = 0, hi: int = IM_POS_MAX) -> int | None:
    """A whole number from the plugin within [lo, hi] (a bool is not one), else None."""
    if isinstance(raw, int) and not isinstance(raw, bool) and lo <= raw <= hi:
        return raw
    return None


def _normalize_link_cards(raw: Any, redactor: plugin_logs.PluginLogRing) -> list[dict[str, Any]]:
    """Validate and redact an optional list of inline document/link summary cards."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw[:IM_LINK_CARDS_MAX]:
        card = _normalize_summary_card(entry, redactor)
        if card is not None:
            out.append(card)
    return out


def _normalize_reactions(raw: Any, redactor: plugin_logs.PluginLogRing) -> list[dict[str, Any]]:
    """Validate and redact read-only message reaction capsules."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw[:IM_REACTIONS_MAX]:
        if not isinstance(entry, dict):
            continue
        key, _ = _clean_card_text(entry.get("key"), redactor, 80)
        key = key.strip()
        if not key:
            continue
        cnt = entry.get("count")
        if not isinstance(cnt, int) or isinstance(cnt, bool) or cnt <= 0:
            continue
        emoji, _ = _clean_card_text(entry.get("emoji"), redactor, 16)
        label, _ = _clean_card_text(entry.get("label"), redactor, 60)
        item: dict[str, Any] = {
            "key": key,
            "emoji": emoji.strip(),
            "label": label.strip() or key,
            "count": cnt,
        }
        if entry.get("is_self") is True:
            item["is_self"] = True
        raw_users = entry.get("users")
        if isinstance(raw_users, list):
            users: list[str] = []
            for raw_u in raw_users[:IM_REACTION_USERS_MAX]:  # How many in all is ``count``.
                uname, _ = _clean_card_text(raw_u, redactor, 40)
                if uname.strip():
                    users.append(uname.strip())
            if users:
                item["users"] = users
        out.append(item)
    return out


def _normalize_thread_preview(raw: Any, redactor: plugin_logs.PluginLogRing) -> list[dict[str, Any]]:
    """The latest replies a thread root shows under itself: at most IM_THREAD_PREVIEW_MAX, each a sender and a line of text.
    More rows than that are left out on purpose: the root's ``reply_count`` already says how many replies there are."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw:
        if len(out) >= IM_THREAD_PREVIEW_MAX:
            break
        if not isinstance(entry, dict):
            continue
        sender, _ = _clean_card_text(entry.get("sender_name"), redactor, 80)
        text, _ = _clean_card_text(entry.get("text"), redactor, IM_THREAD_PREVIEW_TEXT_MAX_CHARS)
        if not sender.strip() or not text.strip():
            continue
        item: dict[str, Any] = {"sender_name": sender.strip(), "text": text.strip()}
        for key, limit in (("msg_id", 128), ("avatar_key", 256)):
            if isinstance(entry.get(key), str) and entry[key].strip() and len(entry[key].strip()) <= limit:
                item[key] = entry[key].strip()
        created = entry.get("created_at")
        if isinstance(created, (int, float)) and not isinstance(created, bool):
            item["created_at"] = created
        elif isinstance(created, str) and created.strip():
            item["created_at"] = _clip_chars(created, 64)
        out.append(item)
    return out


def _normalize_attachment_media(attachments: Any, raw: Any, redactor: plugin_logs.PluginLogRing) -> None:
    """Checks, in place on the sanitized ``attachments``, what a voice or video attachment adds (from the plugin's ``raw``):
    ``transcript`` (the platform's own text of a voice message, clipped at IM_TRANSCRIPT_MAX_CHARS with an ellipsis), and
    ``cover_key`` with ``cover_width`` / ``cover_height`` (a video's cover picture, fetched as an ``image`` by ``im_media``).
    A field that does not hold is dropped; ``cover_image_id`` is the Bridge's own (web_plugin_images), never the plugin's."""
    if not isinstance(attachments, list) or not isinstance(raw, list):
        return
    for att, raw_att in zip(attachments, raw):
        if not isinstance(att, dict) or not isinstance(raw_att, dict):
            continue
        for key in ("transcript", "cover_key", "cover_width", "cover_height", "cover_image_id"):
            att.pop(key, None)
        transcript, _ = _clean_card_text(raw_att.get("transcript"), redactor, IM_TRANSCRIPT_MAX_CHARS)
        if transcript.strip():
            att["transcript"] = transcript.strip()
        cover = _key_text(raw_att.get("cover_key"), 256)
        if not cover:
            continue
        att["cover_key"] = cover
        for side in ("cover_width", "cover_height"):
            value = _count(raw_att.get(side), 1, IM_COVER_SIDE_MAX)
            if value is not None:
                att[side] = value


def _im_thread_activity(raw: Any, redactor: plugin_logs.PluginLogRing) -> list[dict[str, Any]]:
    """``thread_activity`` of a latest ``im_messages`` page: threads with replies newer than the page's newest message that
    live only inside the thread, newest first. Kept: at most IM_THREAD_ACTIVITY_MAX groups (the plugin sends no more), each
    with its root, thread (a one-on-one chat's thread is its root's id) and root title; the rest of a group is optional and
    dropped field by field when it does not hold. An empty list stays empty: the page replaces what it showed with it."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw:
        if len(out) >= IM_THREAD_ACTIVITY_MAX:
            break
        if not isinstance(entry, dict):
            continue
        root, thread = _key_text(entry.get("root_msg_id"), 128), _key_text(entry.get("thread_id"), 128)
        title, _ = _clean_card_text(entry.get("root_title"), redactor, IM_THREAD_PREVIEW_TEXT_MAX_CHARS)
        if not root or not thread or not title.strip():
            continue
        item: dict[str, Any] = {"root_msg_id": root, "thread_id": thread, "root_title": title.strip()}
        for key in ("latest_msg_id", "sender_id"):
            value = _key_text(entry.get(key), 128)
            if value:
                item[key] = value
        for key, limit in (("sender_name", 80), ("summary", IM_THREAD_PREVIEW_TEXT_MAX_CHARS)):
            text, _ = _clean_card_text(entry.get(key), redactor, limit)
            if text.strip():
                item[key] = text.strip()
        created = entry.get("created_at")  # Seconds, a fraction allowed.
        if isinstance(created, (int, float)) and not isinstance(created, bool) and 0 <= created < 1e11:
            item["created_at"] = created
        for key in ("new_reply_count", "reply_count"):
            value = _count(entry.get(key))
            if value is not None:
                item[key] = value
        out.append(item)
    return out


def _im_search_hit(hit: Any) -> Any:
    """A message hit of ``im.search`` keeps ``position`` (the message's place in its chat, what ``im_messages`` takes as
    ``around_pos`` to open it in context) only as a positive integer and ``source`` only as ``local`` or ``remote``."""
    if not isinstance(hit, dict):
        return hit
    out = dict(hit)
    pos = out.get("position")
    if pos is not None and (not isinstance(pos, int) or isinstance(pos, bool) or not 0 < pos <= IM_POS_MAX):
        out.pop("position")
    if "source" in out and out["source"] not in IM_SEARCH_HIT_SOURCES:
        out.pop("source")
    return out


def _im_read_state(raw: Any) -> dict[str, Any] | None:
    """How many members read one message, from the plugin: ``read_count`` and ``unread_count`` (non-negative integers) and
    optional ``total_count`` and ``all_read``; anything else is dropped as a whole."""
    if not isinstance(raw, dict):
        return None
    counts = {key: raw.get(key) for key in ("read_count", "unread_count")}
    if any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in counts.values()):
        return None
    out: dict[str, Any] = dict(counts)
    total = raw.get("total_count")
    if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
        out["total_count"] = total
    if isinstance(raw.get("all_read"), bool):
        out["all_read"] = raw["all_read"]
    return out


def _im_read_user(raw: Any, redactor: plugin_logs.PluginLogRing) -> dict[str, Any] | None:
    """One member in a read or unread list: ``{id, name, avatar_key?}``."""
    if not isinstance(raw, dict):
        return None
    uid = raw.get("id")
    name, _ = _clean_card_text(raw.get("name"), redactor, 80)
    if not isinstance(uid, str) or not uid.strip() or len(uid.strip()) > 128 or not name.strip():
        return None
    out: dict[str, Any] = {"id": uid.strip(), "name": name.strip()}
    avatar_key = raw.get("avatar_key")
    if isinstance(avatar_key, str) and avatar_key.strip() and len(avatar_key.strip()) <= 256:
        out["avatar_key"] = avatar_key.strip()
    return out


def _normalize_rich_spans(raw: Any, redactor: plugin_logs.PluginLogRing, card: bool = False) -> list[dict[str, Any]]:
    """Validate and redact inline spans inside a rich_blocks entry (``card``: inside a card's ``rich`` block, cleaned as a card's
    words are, ``_card_text``). A text span may carry a ``tone`` (IM_CARD_TONES but ``default``: its words in that colour) and a
    ``tag`` span is a small coloured label inline."""
    clean = _card_text if card else _clean_card_text
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw[:IM_RICH_SPANS_MAX]:
        if not isinstance(entry, dict):
            continue
        stype = str(entry.get("type") or "").strip()
        if stype == "text":
            text, _ = clean(entry.get("text"), redactor, 2000)
            if not text:
                continue
            span: dict[str, Any] = {"type": "text", "text": text}
            raw_marks = entry.get("marks")
            if isinstance(raw_marks, list):
                marks = [m for m in raw_marks if isinstance(m, str) and m in IM_RICH_TEXT_MARKS]
                if marks:
                    span["marks"] = list(dict.fromkeys(marks))
            tone = str(entry.get("tone") or "").strip().lower()
            if tone in IM_CARD_TONES and tone != "default":
                span["tone"] = tone
            out.append(span)
        elif stype == IM_RICH_TAG:
            text, _ = clean(entry.get("text"), redactor, 40)
            if not text.strip():
                continue
            span = {"type": IM_RICH_TAG, "text": text.strip()}
            tone = str(entry.get("tone") or "").strip().lower()
            if tone in IM_CARD_TONES:
                span["tone"] = tone
            if entry.get("solid") is True:
                span["solid"] = True  # Filled with its colour, white words (a card header's tag says it the same way).
            out.append(span)
        elif stype == "at":
            name, _ = clean(entry.get("name"), redactor, 80)
            name = name.strip()
            if not name:
                continue
            uid, _ = clean(entry.get("id"), redactor, 128)
            span = {"type": "at", "id": uid.strip(), "name": name}
            if entry.get("is_all") is True or uid.strip() == "all":
                span["is_all"] = True
            out.append(span)
        elif stype == "link":
            label, _ = clean(entry.get("text"), redactor, 400)
            href = _safe_card_url(entry.get("href"))
            if href:
                span = {"type": "link", "text": label.strip() or href, "href": href}
                doc_title, _ = clean(entry.get("doc_title"), redactor, 200)
                doc_type, _ = clean(entry.get("doc_type"), redactor, 40)
                if doc_title.strip():
                    span["doc_title"] = doc_title.strip()
                if doc_type.strip():
                    span["doc_type"] = doc_type.strip()
                out.append(span)
            elif label.strip():
                out.append({"type": "text", "text": label})
        elif stype == "emotion":
            key, _ = clean(entry.get("key"), redactor, 80)
            emoji, _ = clean(entry.get("emoji"), redactor, 16)
            label, _ = clean(entry.get("label"), redactor, 60)
            if key.strip() or emoji.strip() or label.strip():
                out.append({
                    "type": "emotion",
                    "key": key.strip(),
                    "emoji": emoji.strip(),
                    "label": label.strip() or key.strip(),
                })
    return out


def _normalize_rich_blocks(raw: Any, redactor: plugin_logs.PluginLogRing, card: bool = False) -> list[dict[str, Any]]:
    """Validate and redact ordered rich-text blocks while stripping unsafe URLs (``card``: as ``_normalize_rich_spans``)."""
    clean = _card_text if card else _clean_card_text
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw[:IM_RICH_BLOCKS_MAX]:
        if not isinstance(entry, dict):
            continue
        btype = str(entry.get("type") or "").strip()
        if btype in ("paragraph", "quote"):
            spans = _normalize_rich_spans(entry.get("spans"), redactor, card)
            if spans:
                out.append({"type": btype, "spans": spans})
        elif btype == "heading":
            spans = _normalize_rich_spans(entry.get("spans"), redactor, card)
            if spans:
                lvl = entry.get("level")
                level = lvl if isinstance(lvl, int) and not isinstance(lvl, bool) and 1 <= lvl <= 6 else 2
                out.append({"type": "heading", "level": level, "spans": spans})
        elif btype == "list_item":
            spans = _normalize_rich_spans(entry.get("spans"), redactor, card)
            if spans:
                ordered = entry.get("ordered") is True
                idx_raw = entry.get("index")
                idx = idx_raw if isinstance(idx_raw, int) and not isinstance(idx_raw, bool) and idx_raw > 0 else 1
                out.append({"type": "list_item", "ordered": ordered, "index": idx, "spans": spans})
        elif btype == "code_block":
            code, _ = clean(entry.get("code"), redactor, IM_CARD_MAX_MD_CHARS)
            if code:
                lang, _ = clean(entry.get("language"), redactor, 32)
                out.append({"type": "code_block", "language": lang.strip(), "code": code})
        elif btype == "image":
            rkey, _ = clean(entry.get("resource_key"), redactor, 256)
            rkey = rkey.strip()
            if rkey:
                blk: dict[str, Any] = {"type": "image", "resource_key": rkey}
                w = entry.get("width")
                h = entry.get("height")
                if isinstance(w, int) and not isinstance(w, bool) and w > 0:
                    blk["width"] = w
                if isinstance(h, int) and not isinstance(h, bool) and h > 0:
                    blk["height"] = h
                out.append(blk)
        elif btype == "divider":
            out.append({"type": "divider"})
    return out


def _installed_manifest(paths: plugin_store.PluginPaths, plugin_id: str, version: str) -> plugin_manifest.Manifest:
    """The manifest of an installed version as core/plugin_cache.py keeps it (plugin_catalog.cached_manifest): its stat runs
    on the stat threads and one stuck on the network disk goes on with what was kept, where ``load_manifest`` checked the
    folder and stat'ed the file on the operation's own thread, with no slow log. A version folder's manifest is written
    once, at install; ManifestError as ``load_manifest`` raises it when there is none or it is not valid."""
    manifest = plugin_catalog.cached_manifest(paths.plugin_version_dir(plugin_id, version))
    if manifest is None:
        raise plugin_manifest.ManifestError("manifest", f"读取清单失败（{plugin_manifest.MANIFEST_FILENAME}）: 文件不存在")
    return manifest


def _stat_sig(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _dir_sig(folder: Path, suffix: str) -> tuple[tuple[str, int, int, int], ...]:
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name)
    except OSError:
        return ()
    out: list[tuple[str, int, int, int]] = []
    for child in entries:
        if suffix and not child.name.endswith(suffix):
            continue
        sig = _stat_sig(child)
        if sig is not None:
            out.append((child.name, sig[0], sig[1], sig[2]))
    return tuple(out)


def _op_done_ts(op: dict[str, Any]) -> int:
    for field in ("finished_at", "updated_at", "started_at"):
        ts = _to_unix_sec(op.get(field))
        if ts:
            return ts
    return 0


def _format_joined_list(values: list[str], limit: int = 8) -> str:
    shown = "、".join(values[:limit])
    return f"{shown} 等 {len(values)} 项" if len(values) > limit else shown


def _format_core_hook_provides(hook_details: dict[str, Any]) -> list[dict[str, str]]:
    """Build user-facing capability items for built-in extensions, decoupled from security permissions."""
    from covey.app import harnesses as app_harnesses

    out: list[dict[str, str]] = []

    harness_labels: list[str] = []
    for raw in hook_details.get("harnesses") or ():
        if isinstance(raw, dict):
            key = str(raw.get("key") or "").strip()
            title = str(raw.get("title") or "").strip()
        else:
            key = str(raw or "").strip()
            title = ""
        if not key:
            continue
        if not title:
            title = app_harnesses.title_of(key)
        harness_labels.append(title or key)
    if harness_labels:
        out.append({"key": "harnesses", "title": "Agent 后端", "detail": _format_joined_list(harness_labels)})

    gateway_labels: list[str] = []
    for raw in hook_details.get("gateways") or ():
        if isinstance(raw, dict):
            display = str(raw["display"]).strip() if "display" in raw and raw["display"] else ""
            label = display if display else str(raw["key"]).strip() if "key" in raw and raw["key"] else ""
        else:
            label = str(raw or "").strip()
        if label:
            gateway_labels.append(label)
    if gateway_labels:
        out.append({"key": "gateways", "title": "模型网关", "detail": _format_joined_list(gateway_labels)})

    provider_groups: dict[str, list[str]] = {}
    for raw in hook_details.get("providers") or ():
        if isinstance(raw, dict):
            if not str(raw.get("prefix") or "").strip():
                continue
            raw_name = str(raw["name"]).strip() if "name" in raw and raw["name"] else ""
            label = raw_name if raw_name else str(raw["key"]).strip() if "key" in raw and raw["key"] else ""
            harness_id = str(raw.get("harness") or "").strip()
        else:
            label = str(raw or "").strip()
            harness_id = ""
        if not label:
            continue
        bucket = provider_groups.setdefault(label, [])
        if harness_id and harness_id not in bucket:
            bucket.append(harness_id)
    if provider_groups:
        provider_labels = [
            f"{label}（{'、'.join(hs)}）" if hs else label
            for label, hs in provider_groups.items()
        ]
        out.append({"key": "providers", "title": "模型提供方", "detail": _format_joined_list(provider_labels)})

    hook_labels = [HOOK_LABELS.get(str(h), str(h)) for h in (hook_details.get("hooks") or ()) if str(h).strip()]
    if hook_labels:
        out.append({"key": "hooks", "title": "接入的系统能力", "detail": _format_joined_list(hook_labels)})

    return out


def _format_permissions(perms: dict[str, Any] | None) -> list[dict[str, str]]:
    if not isinstance(perms, dict):
        return []
    out: list[dict[str, str]] = []
    hosts = [str(h) for h in (perms.get("network_hosts") or ()) if isinstance(h, str) and h]
    if hosts:
        shown = ", ".join(hosts[:8]) + (f" 等 {len(hosts)} 个域名" if len(hosts) > 8 else "")
        out.append({"key": "network_hosts", "title": "访问网络域名", "detail": shown})
    if perms.get("local_data"):
        out.append({"key": "local_data", "title": "读写本地数据目录", "detail": "仅限该插件专属数据目录"})
    for idx, row in enumerate(perms.get("host_dirs") or ()):
        out.append({"key": f"host_dir_{idx}", "title": "使用本机目录", "detail": _host_dir_line(row)})
    for grant in plugin_manifest.GRANT_FLAGS:
        if perms.get(grant) is True:
            out.append({"key": f"grant_{grant}", "title": "额外权限", "detail": plugin_manifest.GRANT_NOTES[grant]})
    conns = [str(c) for c in (perms.get("connections") or ()) if isinstance(c, str) and c]
    if conns:
        out.append({"key": "connections", "title": "账号连接", "detail": "、".join(conns[:6])})
    write_conf = str(perms.get("write_confirmation") or "")
    if write_conf == "confirm_always":
        out.append({"key": "write_confirmation", "title": "外部写操作确认", "detail": "所有外部写操作均需人工确认"})
    elif write_conf == "confirm_external":
        out.append({"key": "write_confirmation", "title": "外部写操作确认", "detail": "发往外部服务前需人工确认"})
    for idx, line in enumerate(perms.get("summary") or ()):
        text = _clip_chars(line, 120)
        if text:
            out.append({"key": f"summary_{idx}", "title": "能力说明", "detail": text})
    return out[:16]


_ATTENTION_STATUS_NOTES = {
    "needs_setup": "还缺必填设置",
    "error": "运行出错了",
    "error_paused": "连续出错，已暂停",
    "incompatible": "和当前 Covey 版本不兼容",
}


def _overall_auth_state(tracks: list[dict[str, Any]]) -> str:
    """One state for a plugin whose login is split over several tracks, as its single account row shows it."""
    states = [str(t.get("state") or "") for t in tracks]
    for bad in ("expired", "error"):
        if bad in states:
            return bad
    needed = [t for t in tracks if not t.get("optional")] or tracks
    return "signed_in" if all(t.get("state") == "signed_in" for t in needed) else "signed_out"


def _attention_note(status: str, auth_state: str, upgrade_state: str, account_title: str) -> str:
    """Why a plugin counts as 待处理, in the words its row in the list shows; empty when nothing waits on the owner."""
    if auth_state == "expired":
        return f"{account_title}登录已过期"
    if auth_state == "error":
        return f"{account_title}登录出错"
    if status in _ATTENTION_STATUS_NOTES:
        return _ATTENTION_STATUS_NOTES[status]
    if upgrade_state == "needs_permission":
        return "新版本要你确认权限"
    return ""


def _host_dir_line(row: dict[str, Any]) -> str:
    """One host directory in the permission list: where it is and what the plugin uses it for."""
    return _clip_chars(f"~/{row.get('path', '')}：{row.get('title', '')}（和本机其他程序共用）", 120)


def _format_added_permissions(diff: dict[str, Any] | None) -> list[dict[str, str]]:
    if not isinstance(diff, dict) or not diff.get("expanded"):
        return []
    out: list[dict[str, str]] = []
    for idx, row in enumerate(diff.get("added_host_dirs") or ()):
        out.append({"key": f"added_host_dir_{idx}", "title": "新增使用本机目录", "detail": _host_dir_line(row)})
    hosts = [str(h) for h in (diff.get("added_hosts") or ()) if isinstance(h, str) and h]
    if hosts:
        out.append({"key": "added_hosts", "title": "新增外联域名", "detail": ", ".join(hosts[:8])})
    conns = [str(c) for c in (diff.get("added_connections") or ()) if isinstance(c, str) and c]
    if conns:
        out.append({"key": "added_connections", "title": "新增账号连接", "detail": "、".join(conns[:6])})
    if diff.get("local_data_added"):
        out.append({"key": "local_data_added", "title": "新增本地数据目录权限", "detail": "允许写入插件专属数据目录"})
    if diff.get("risk_increased"):
        out.append({"key": "risk_increased", "title": "风险等级提升", "detail": "新版声明的风险等级高于当前已装版本"})
    if diff.get("write_confirmation_relaxed"):
        out.append({"key": "write_confirmation_relaxed", "title": "外部写确认放宽", "detail": "新版放宽了外部写操作的确认要求"})
    wb_added = [str(w) for w in (diff.get("added_workbench") or ()) if isinstance(w, str) and w]
    if wb_added:
        out.append({"key": "added_workbench", "title": "新增工作台入口", "detail": "、".join(wb_added[:3])})
    if diff.get("send_text_added"):
        out.append({"key": "send_text_added", "title": "新增工作台发消息能力", "detail": "允许在工作台内直接发出消息（send_text）"})
    for idx, line in enumerate(diff.get("added_summary") or ()):
        text = _clip_chars(line, 120)
        if text:
            out.append({"key": f"added_{idx}", "title": "新增权限", "detail": text})
    return out[:12]


def _normalize_schema_field(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    ftype = str(raw.get("type") or "string")
    out["type"] = ftype if ftype in ("string", "number", "integer", "boolean", "array", "object") else "string"
    if isinstance(raw.get("title"), str) and raw["title"]:
        out["title"] = _clip_chars(raw["title"], 60)
    if isinstance(raw.get("description"), str) and raw["description"]:
        out["description"] = _clip_chars(raw["description"], 200)
    if "default" in raw:
        out["default"] = raw["default"]
    fmt = raw.get("format")
    if fmt == "textarea":
        out["multiline"] = True
    elif fmt == "model_picker":
        out["format"] = "model"
    elif isinstance(fmt, str) and fmt:
        out["format"] = fmt
    if raw.get("multiline") is True:
        out["multiline"] = True
    min_len = raw.get("minLength", raw.get("min_length"))
    if isinstance(min_len, int) and not isinstance(min_len, bool):
        out["min_length"] = min_len
    max_len = raw.get("maxLength", raw.get("max_length"))
    if isinstance(max_len, int) and not isinstance(max_len, bool):
        out["max_length"] = max_len
    if isinstance(raw.get("pattern"), str) and raw["pattern"]:
        out["pattern"] = raw["pattern"]
    if isinstance(raw.get("enum"), list):
        out["enum"] = [str(v) for v in raw["enum"]]
    enum_labels = raw["enum_labels"] if "enum_labels" in raw else raw.get("x-enum-labels")
    if isinstance(enum_labels, dict):
        out["enum_labels"] = {str(k): str(v) for k, v in enum_labels.items()}
    if isinstance(raw.get("oneOf"), list):
        choices = []
        for entry in raw["oneOf"]:
            if isinstance(entry, dict) and "const" in entry:
                choices.append({"const": str(entry["const"]), "title": str(entry["title"] if entry.get("title") else entry["const"])})
        if choices:
            out["oneOf"] = choices
    elif out["type"] == "string" and isinstance(out.get("enum"), list) and isinstance(out.get("enum_labels"), dict):
        out["oneOf"] = [{"const": val, "title": out["enum_labels"].get(val, val)} for val in out["enum"]]
    if isinstance(raw.get("minimum"), (int, float)) and not isinstance(raw.get("minimum"), bool):
        out["minimum"] = raw["minimum"]
    if isinstance(raw.get("maximum"), (int, float)) and not isinstance(raw.get("maximum"), bool):
        out["maximum"] = raw["maximum"]
    if isinstance(raw.get("items"), dict):
        item_spec: dict[str, Any] = {}
        if isinstance(raw["items"].get("type"), str):
            item_spec["type"] = raw["items"]["type"]
        if isinstance(raw["items"].get("enum"), list):
            item_spec["enum"] = [str(v) for v in raw["items"]["enum"]]
        item_labels = raw["items"]["enum_labels"] if "enum_labels" in raw["items"] else raw["items"].get("x-enum-labels")
        if isinstance(item_labels, dict):
            item_spec["enum_labels"] = {str(k): str(v) for k, v in item_labels.items()}
        if item_spec:
            out["items"] = item_spec
    clears = raw["clears_secrets"] if "clears_secrets" in raw else raw.get("x-clears-secrets")
    if isinstance(clears, list) and clears:
        out["clears_secrets"] = [str(k) for k in clears if isinstance(k, str) and k]
    if raw.get("readOnly") is True or raw.get("readonly") is True:
        out["readonly"] = True
    placeholder = raw["placeholder"] if "placeholder" in raw else raw.get("x-placeholder")
    if isinstance(placeholder, str) and placeholder:
        out["placeholder"] = _clip_chars(placeholder, 80)
    raw_confirm_off = raw.get("confirm_off")
    if isinstance(raw_confirm_off, str) and raw_confirm_off.strip():
        out["confirm_off"] = {"text": _clip_chars(raw_confirm_off.strip(), 160)}
    elif isinstance(raw_confirm_off, dict) and isinstance(raw_confirm_off.get("text"), str) and raw_confirm_off["text"].strip():
        confirm_obj: dict[str, str] = {"text": _clip_chars(raw_confirm_off["text"].strip(), 160)}
        for lk in ("confirm_label", "cancel_label"):
            if isinstance(raw_confirm_off.get(lk), str) and raw_confirm_off[lk].strip():
                confirm_obj[lk] = _clip_chars(raw_confirm_off[lk].strip(), 24)
        out["confirm_off"] = confirm_obj
    if out["type"] == "object" and out.get("format") != "model_binding" and isinstance(raw.get("properties"), dict):
        out["properties"] = {
            str(k): _normalize_schema_field(v)
            for k, v in raw["properties"].items()
            if isinstance(v, dict)
        }
        if isinstance(raw.get("required"), list):
            out["required"] = [str(k) for k in raw["required"] if isinstance(k, str)]
    return out


def _normalize_config_schema(raw: dict[str, Any] | None) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """Normalize a manifest JSON Schema to frontend ``PluginConfigSchema`` and extract secret -> bound_url_field map."""
    if not isinstance(raw, dict):
        return None, {}
    props_raw = raw.get("properties")
    if not isinstance(props_raw, dict):
        return None, {}
    props: dict[str, dict[str, Any]] = {}
    bound_fields: dict[str, str] = {}
    order_raw = raw["order"] if "order" in raw else raw.get("x-order")
    order_list = [str(k) for k in order_raw if isinstance(k, str)] if isinstance(order_raw, list) else []
    ordered_keys = list(dict.fromkeys([*(k for k in order_list if k in props_raw), *props_raw.keys()]))
    for key in ordered_keys:
        spec = props_raw.get(key)
        if not isinstance(spec, dict):
            continue
        field_key = str(key)
        norm = _normalize_schema_field(spec)
        props[field_key] = norm
        for sec_key in norm.get("clears_secrets") or ():
            bound_fields.setdefault(sec_key, field_key)
        if norm.get("type") == "object" and isinstance(norm.get("properties"), dict):
            for sub_key, sub_spec in norm["properties"].items():
                for sec_key in sub_spec.get("clears_secrets") or ():
                    bound_fields.setdefault(sec_key, f"{field_key}.{sub_key}")
    schema: dict[str, Any] = {"type": "object", "properties": props}
    if isinstance(raw.get("required"), list) and raw["required"]:
        schema["required"] = [str(k) for k in raw["required"] if isinstance(k, str)]
    if order_list:
        schema["order"] = order_list
    return schema, bound_fields


def _data_dir_hint(data_dir: Path, config_file: Path) -> tuple[bool, str]:
    """Bounded size estimate (depth <= 2, max 100 entries) for the plugin danger zone."""
    has_data = config_file.is_file()
    total_bytes = 0
    if has_data:
        sig = _stat_sig(config_file)
        if sig is not None:
            total_bytes += sig[1]
    if not data_dir.is_dir():
        return has_data, _human_size(total_bytes) if has_data else ""
    scanned = 0
    truncated = False
    try:
        top = sorted(data_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return has_data, _human_size(total_bytes) if has_data else ""
    if top:
        has_data = True
    for child in top:
        if scanned >= 100:
            truncated = True
            break
        scanned += 1
        if child.is_symlink():
            continue
        if child.is_file():
            sig = _stat_sig(child)
            if sig is not None:
                total_bytes += sig[1]
        elif child.is_dir():
            try:
                sub_items = sorted(child.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for sub in sub_items:
                if scanned >= 100:
                    truncated = True
                    break
                scanned += 1
                if sub.is_symlink():
                    continue
                sig = _stat_sig(sub)
                if sig is not None and sub.is_file():
                    total_bytes += sig[1]
    if not has_data:
        return False, ""
    label = _human_size(total_bytes)
    return True, f"至少 {label}" if truncated else f"约 {label}"


def _human_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{max(0, num_bytes)} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _enforce_index_budget(data: dict[str, Any]) -> dict[str, Any]:
    """Guarantee ``plugin:index`` stays within ``INDEX_MAX_BYTES`` (32 KiB) with explicit truncation markers."""
    if _json_bytes(data) <= INDEX_MAX_BYTES:
        return data
    for item in data.get("items") or ():
        if "summary" in item:
            item["summary"] = _clip_chars(item["summary"], 32)
        if "status_note" in item:
            item["status_note"] = _clip_chars(item["status_note"], 40)
        for wb in item.get("workbench") or ():
            if isinstance(wb, dict) and "description" in wb:
                wb["description"] = _clip_chars(wb["description"], 40)
        for sp in item.get("settings_pages") or ():
            if isinstance(sp, dict) and "description" in sp:
                sp["description"] = _clip_chars(sp["description"], 40)
    for mkt in data.get("markets") or ():
        if "error" in mkt:
            mkt["error"] = _clip_chars(mkt["error"], 60)
    if _json_bytes(data) <= INDEX_MAX_BYTES:
        return data
    ops = data.get("active_ops") or []
    if ops:
        data["active_ops"] = [op for op in ops if op.get("state") in ("running", "needs_consent")][:MAX_ACTIVE_OPS]
    if _json_bytes(data) <= INDEX_MAX_BYTES:
        return data
    for item in data.get("items") or ():
        item.pop("status_note", None)
        item["summary"] = _clip_chars(item.get("summary", ""), 16)
        for wb in item.get("workbench") or ():
            if isinstance(wb, dict):
                wb.pop("description", None)
                wb.pop("open_external_label", None)
        for sp in item.get("settings_pages") or ():
            if isinstance(sp, dict):
                sp.pop("description", None)
    items = data.get("items") or []
    while items and _json_bytes(data) > INDEX_MAX_BYTES:
        items.pop()
    return data


def _enforce_detail_budget(data: dict[str, Any]) -> dict[str, Any]:
    """Guarantee ``plugin:item:<id>`` stays within ``ITEM_MAX_BYTES`` (64 KiB) with explicit truncation markers."""
    if _json_bytes(data) <= ITEM_MAX_BYTES:
        return data
    if "error" in data:
        data["error"] = _clip_chars(data["error"], 200)
    if "status_note" in data:
        data["status_note"] = _clip_chars(data["status_note"], 100)
    meta = data.get("meta")
    if isinstance(meta, dict):
        if "risk_summary" in meta:
            meta["risk_summary"] = _clip_chars(meta["risk_summary"], 160)
        perms = meta.get("permissions")
        if isinstance(perms, list) and len(perms) > 8:
            meta["permissions"] = perms[:8]
        provides = meta.get("provides")
        if isinstance(provides, list) and len(provides) > 8:
            meta["provides"] = provides[:8]
    if _json_bytes(data) <= ITEM_MAX_BYTES:
        return data
    schema = data.get("config_schema")
    if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
        for spec in schema["properties"].values():
            if isinstance(spec, dict) and "description" in spec:
                spec["description"] = _clip_chars(spec["description"], 60)
    if _json_bytes(data) <= ITEM_MAX_BYTES:
        return data
    cfg = data.get("config_values")
    if isinstance(cfg, dict) and _json_bytes(cfg) > 16 * 1024:
        clipped: dict[str, Any] = {}
        for k, v in cfg.items():
            if isinstance(v, str) and len(v) > 256:
                clipped[k] = v[:255] + "…"
            else:
                clipped[k] = v
        data["config_values"] = clipped
    return data


def _project_auth_challenge(view: dict[str, Any]) -> dict[str, Any]:
    """Convert ``AuthSession.public_view()`` into frontend ``PluginAuthChallenge``."""
    raw_state = str(view.get("state") or "starting")
    expires_at = _to_unix_sec(view.get("expires_at"))
    if not expires_at and isinstance(view.get("expires_in_seconds"), (int, float)) and view["expires_in_seconds"] > 0:
        expires_at = int(time.time() + float(view["expires_in_seconds"]))
    error_text = str(view.get("error") or "").strip()
    error_code = ""
    if "verify_code_blocked" in error_text:
        error_code = "verify_code_blocked"
    elif "errcode" in error_text and "-14" in error_text:
        error_code = "-14"

    kind = "qr"
    status = "preparing"
    done = False
    mode = ""
    if raw_state == "starting":
        kind, status = "qr", "preparing"
    elif raw_state == "qr":
        kind, status = "qr", "pending"
    elif raw_state == "scanned":
        kind, status = "qr", "scanned"
    elif raw_state == "pin":
        kind, status, mode = "fields", "need_verifycode", "pin"
    elif raw_state == "fields":
        kind, status, mode = "fields", "pending", "form"
    elif raw_state == "external_verify":
        kind, status = "external_verify", "pending"
    elif raw_state == "device_code":
        kind, status = "device_code", "pending"
    elif raw_state == "verifying":
        kind, status = "fields", "preparing"
    elif raw_state == "succeeded":
        kind, status, done = "qr", "confirmed", True
    elif raw_state == "expired":
        kind, status = "qr", "expired"
    elif raw_state in ("failed", "cancelled"):
        kind = "qr"
        status = "blocked" if error_code == "verify_code_blocked" else "failed"

    out: dict[str, Any] = {
        "session_id": str(view.get("session_id") or ""),
        "kind": kind,
        "status": status,
        "interval_ms": int(view.get("poll_interval_ms") or 2000),
        "renew_count": int(view.get("qr_refresh_count") or 0),
        "max_renews": int(view.get("max_qr_refreshes") or 3),
    }
    if done:
        out["done"] = True
    if expires_at:
        out["expires_at"] = expires_at
    title = str(view.get("title") or "").strip()
    if title:
        out["title"] = title
    prompt = str(view.get("prompt") or "").strip()
    if prompt:
        out["message"] = prompt
    if mode:
        out["mode"] = mode
    qr_matrix = view.get("qr_matrix")
    if isinstance(qr_matrix, dict) and isinstance(qr_matrix.get("rows"), list):
        out["qr"] = {
            "size": int(qr_matrix.get("size") or len(qr_matrix["rows"])),
            "rows": [str(r) for r in qr_matrix["rows"]],
        }
    if raw_state == "pin":
        out["fields"] = [{
            "name": "pin",
            "label": "数字验证码",
            "kind": "pin",
            "placeholder": f"输入 {int(view.get('min_length') or 6)} 位数字验证码",
            "required": True,
        }]
        if isinstance(view.get("attempts_left"), int):
            out["remaining_attempts"] = int(view["attempts_left"])
    elif isinstance(view.get("fields"), list) and view["fields"]:
        fields_out = []
        for entry in view["fields"][:FIELDS_MAX]:
            if not isinstance(entry, dict) or not entry.get("name"):
                continue
            fkind = str(entry.get("kind") or "text")
            fields_out.append({
                "name": str(entry["name"]),
                "label": str(entry.get("label") or entry["name"]),
                "kind": fkind if fkind in ("text", "password", "pin") else "text",
                **({"placeholder": str(entry["placeholder"])} if entry.get("placeholder") else {}),
                **({"required": bool(entry["required"])} if "required" in entry else {}),
            })
        if fields_out:
            out["fields"] = fields_out
    if raw_state == "external_verify":
        action_url = _safe_https_url(view.get("action_url"))
        if action_url:
            out["verify_url"] = action_url
        instructions = str(view.get("instructions") or "").strip()
        if instructions:
            out["external_hint"] = instructions
    if raw_state == "device_code":
        verify_url = _safe_https_url(view.get("action_url"))
        user_code = str(view.get("user_code") or "").strip()
        out["device_code"] = {"verify_url": verify_url, **({"user_code": user_code} if user_code else {})}
        instructions = str(view.get("instructions") or "").strip()
        if instructions:
            out["external_hint"] = instructions
    if raw_state == "cancelled":
        out["error_kind"] = "cancelled"
    if error_text:
        out["error"] = error_text
    if error_code:
        out["error_code"] = error_code
    error_kind = str(view.get("error_kind") or "")
    if error_kind in plugin_manifest.AUTH_ERROR_KINDS:
        out["error_kind"] = error_kind
    display_name = str(view.get("display_name") or "").strip()
    account = display_name if display_name else str(view.get("account_id") or "").strip()
    if account:
        out["account"] = account
    return out


def _validate_plugin_id(payload: dict[str, Any], action: str, required: bool = True) -> str:
    raw = payload.get("plugin_id")
    if raw is None or raw == "":
        if required:
            raise ValueError(f"plugin_op({action}) 缺少合法的 plugin_id")
        return ""
    if not isinstance(raw, str) or not web_sync.PLUGIN_ID_RE.fullmatch(raw.strip()):
        raise ValueError(f"plugin_op({action}) 的 plugin_id 不合法")
    return raw.strip()


def _check_keys(payload: dict[str, Any], allowed: tuple[str, ...], action: str) -> None:
    extra = sorted(set(payload) - set(allowed))
    if extra:
        raise ValueError(f"plugin_op({action}) 不认识 {extra[0]}")


def _opt_str(payload: dict[str, Any], key: str, pattern: re.Pattern[str] | None, label: str, max_len: int = 120) -> str:
    raw = payload.get(key)
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str):
        raise ValueError(f"{label} 不合法")
    val = raw.strip()
    if "\x00" in val or len(val) > max_len or (pattern is not None and not pattern.fullmatch(val)):
        raise ValueError(f"{label} 不合法")
    return val


def _opt_int(payload: dict[str, Any], key: str, lo: int, hi: int, default: int) -> int:
    val = payload.get(key, default)
    if isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
        raise ValueError(f"{key} 要在 {lo} 到 {hi} 之间")
    return val


def _opt_bool(payload: dict[str, Any], key: str, default: bool = False) -> bool:
    if key not in payload or payload[key] is None:
        return default
    val = payload[key]
    if not isinstance(val, bool):
        raise ValueError(f"{key} 要是布尔")
    return val


def _validate_im_target(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError("target 要是对象")
    extra = sorted(set(raw) - {"kind", "contact_id"})
    if extra:
        raise ValueError(f"target 不认识 {extra[0]}")
    if raw.get("kind") != "contact":
        raise ValueError("target.kind 只能是 contact")
    cid = _opt_str(raw, "contact_id", None, "target.contact_id", 128)
    if not cid:
        raise ValueError("target.contact_id 不能为空")
    return {"kind": "contact", "contact_id": cid}


def _validate_mentions(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("mentions 要是数组")
    if len(raw) > IM_MENTIONS_MAX:
        raise ValueError(f"mentions 最多 {IM_MENTIONS_MAX} 项")
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"mentions[{idx}] 要是对象")
        extra = sorted(set(item) - {"id", "name", "is_all"})
        if extra:
            raise ValueError(f"mentions[{idx}] 不认识 {extra[0]}")
        mid = _opt_str(item, "id", None, f"mentions[{idx}].id", 128)
        mname = _opt_str(item, "name", None, f"mentions[{idx}].name", 80)
        is_all = item.get("is_all", False)
        if not isinstance(is_all, bool):
            raise ValueError(f"mentions[{idx}].is_all 要是布尔")
        if not mid or not mname:
            raise ValueError(f"mentions[{idx}] 缺少 id 或 name")
        entry: dict[str, Any] = {"id": mid, "name": mname}
        if is_all:
            entry["is_all"] = True
        out.append(entry)
    return out


def _id_list(raw: Any, label: str, most: int, max_len: int = 128) -> list[str]:
    """A non-empty list of ids from the page (message ids, chat ids, emoji keys): trimmed and deduplicated in order."""
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{label} 要是非空列表")
    if len(raw) > most:
        raise ValueError(f"{label} 一次最多 {most} 个")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or "\x00" in item or len(item.strip()) > max_len:
            raise ValueError(f"{label} 里有不合法的项")
        if item.strip() not in out:
            out.append(item.strip())
    return out


def _im_filters(payload: dict[str, Any], action: str) -> dict[str, Any]:
    """The filters ``im_search`` and ``im_chat_resources`` take, only those the page gave: ``sender_ids`` (who sent it, at most
    IM_SEARCH_SENDERS_MAX), ``time_from`` / ``time_to`` (whole seconds since the epoch, ``time_from`` not after ``time_to``) and,
    for ``im_search``, ``attachment_types`` (some of IM_ATTACHMENT_TYPES)."""
    out: dict[str, Any] = {}
    if payload.get("sender_ids") is not None:
        out["sender_ids"] = _id_list(payload["sender_ids"], "sender_ids", IM_SEARCH_SENDERS_MAX)
    for key in ("time_from", "time_to"):
        value = payload.get(key)
        if value is None:
            continue
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= IM_POS_MAX:
            raise ValueError(f"{action} 的 {key} 要是秒级时间戳（非负整数）")
        out[key] = value
    if out.get("time_from", 0) > out.get("time_to", IM_POS_MAX):
        raise ValueError(f"{action} 的 time_from 不能晚于 time_to")
    if action == "im_search" and payload.get("attachment_types") is not None:
        raw = payload["attachment_types"]
        if not isinstance(raw, list) or not raw or any(item not in IM_ATTACHMENT_TYPES for item in raw):
            raise ValueError(f"attachment_types 只能从 {'、'.join(IM_ATTACHMENT_TYPES)} 里选")
        out["attachment_types"] = list(dict.fromkeys(raw))
    return out


def _send_format(payload: dict[str, Any], action: str) -> dict[str, str]:
    """``{"format": "markdown"}`` when the page asks for Markdown, else {}: plain is the default and is not passed on, so a plugin
    that knows nothing of ``format`` gets what it always got."""
    raw = payload.get("format", "plain")
    if raw not in IM_SEND_FORMATS:
        raise ValueError(f"{action} 的 format 只能是 plain 或 markdown")
    return {"format": "markdown"} if raw == "markdown" else {}


def _link_items(raw: Any) -> list[dict[str, str]]:
    """The links of ``im_link_preview``: 1..IM_LINK_PREVIEW_MAX ``{url, msg_id?}``, each url http(s) with a host, without
    blanks, at most IM_LINK_URL_MAX_CHARS; repeats (same url and message) kept once, in order."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("im_link_preview 的 items 要是非空列表")
    if len(raw) > IM_LINK_PREVIEW_MAX:
        raise ValueError(f"im_link_preview 一次最多 {IM_LINK_PREVIEW_MAX} 条链接")
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"url", "msg_id"}:
            raise ValueError("im_link_preview 的 items 每项只能有 url 和 msg_id")
        url = item.get("url").strip() if isinstance(item.get("url"), str) else ""
        parts = urlsplit(url)
        if (
            not url or len(url) > IM_LINK_URL_MAX_CHARS or any(ch.isspace() or ord(ch) < 32 for ch in url)
            or parts.scheme.lower() not in ("http", "https") or not parts.netloc
        ):
            raise ValueError("im_link_preview 里有不合法的链接")
        row = {"url": url}
        if item.get("msg_id") is not None:
            msg_id = _key_text(item["msg_id"], 128)
            if not msg_id:
                raise ValueError("im_link_preview 的 msg_id 不合法")
            row["msg_id"] = msg_id
        if row not in out:
            out.append(row)
    return out


def _validate_json_obj(raw: Any, label: str, max_bytes: int) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{label} 要是对象")
    if _json_bytes(raw) > max_bytes:
        raise ValueError(f"{label} 超过 {max_bytes} 字节上限")
    return dict(raw)


def _validate_workbench_payload(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    pid = _validate_plugin_id(payload, action, required=True)
    if action == "im_chats":
        _check_keys(
            payload, ("action", "plugin_id", "entry_id", "cursor", "limit", "filter", "since_rev", "folder", "force_refresh"), action
        )
        flt = str(payload.get("filter") or "all").strip()
        if flt not in _VALID_IM_FILTERS:
            raise ValueError("filter 只能是 all、dm、group、unread 或 mention")
        out = {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "cursor": _opt_str(payload, "cursor", None, "cursor", 256),
            "limit": _opt_int(payload, "limit", 1, 50, 30),
            "filter": flt,
            "since_rev": _opt_str(payload, "since_rev", None, "since_rev", 128),
            "folder": _opt_str(payload, "folder", None, "folder", 128),
        }
        # The owner's 刷新: the plugin reads upstream again instead of its short-lived cache (passed on only when set).
        if _opt_bool(payload, "force_refresh", False):
            out["force_refresh"] = True
        return out

    if action == "im_contacts_search":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "query", "include_bots", "only_chatted", "limit"), action)
        query = _opt_str(payload, "query", None, "query", 120)
        if not query:
            raise ValueError("im_contacts_search 的 query 不能为空")
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "query": query,
            "include_bots": _opt_bool(payload, "include_bots", False),
            "only_chatted": _opt_bool(payload, "only_chatted", False),
            "limit": _opt_int(payload, "limit", 1, 20, 20),
        }

    if action == "im_chats_search":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "query", "limit", "cursor"), action)
        query = _opt_str(payload, "query", None, "query", 120)
        if not query:
            raise ValueError("im_chats_search 的 query 不能为空")
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "query": query,
            "limit": _opt_int(payload, "limit", 1, 20, 20),
            "cursor": _opt_str(payload, "cursor", None, "cursor", 256),
        }

    if action == "im_search":
        _check_keys(
            payload,
            ("action", "plugin_id", "entry_id", "query", "limit", "include_bots", "include_remote", "chat_id",
             "sender_ids", "time_from", "time_to", "attachment_types"),
            action,
        )
        query = _opt_str(payload, "query", None, "query", 120)
        filters = _im_filters(payload, action)
        if not query and not filters:
            raise ValueError("im_search 的 query 不能为空（只按发送人、时间或附件类型筛时可以不写）")
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "query": query,
            "limit": _opt_int(payload, "limit", 1, 30, 20),
            "include_bots": _opt_bool(payload, "include_bots", True),
            "include_remote": _opt_bool(payload, "include_remote", True),
            "chat_id": _opt_str(payload, "chat_id", None, "chat_id", 128),
            **filters,
        }

    if action == "im_chat_resources":
        _check_keys(
            payload,
            ("action", "plugin_id", "entry_id", "chat_id", "kind", "query", "cursor", "limit", "sender_ids", "time_from", "time_to"),
            action,
        )
        chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
        if not chat_id:
            raise ValueError("im_chat_resources 的 chat_id 不能为空")
        kind = payload.get("kind")
        if kind not in IM_RESOURCE_KINDS:
            raise ValueError(f"im_chat_resources 的 kind 只能是 {'、'.join(IM_RESOURCE_KINDS)}")
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "chat_id": chat_id,
            "kind": kind,
            "query": _opt_str(payload, "query", None, "query", 120),
            "cursor": _opt_str(payload, "cursor", None, "cursor", 256),
            "limit": _opt_int(payload, "limit", 1, IM_RESOURCES_MAX, 30),
            **_im_filters(payload, action),
        }

    if action == "im_open_dm":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "contact_id"), action)
        cid = _opt_str(payload, "contact_id", None, "contact_id", 128)
        if not cid:
            raise ValueError("im_open_dm 的 contact_id 不能为空")
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "contact_id": cid,
        }

    if action == "im_messages":
        _check_keys(
            payload,
            ("action", "plugin_id", "entry_id", "chat_id", "target", "cursor", "limit", "after_msg_id", "around_pos"),
            action,
        )
        chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
        target = _validate_im_target(payload["target"]) if payload.get("target") is not None else None
        if not chat_id and target is None:
            raise ValueError("im_messages 需要提供 chat_id 或 target")
        out: dict[str, Any] = {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "cursor": _opt_str(payload, "cursor", None, "cursor", 256),
            "limit": _opt_int(payload, "limit", 1, 40, 30),
            "after_msg_id": _opt_str(payload, "after_msg_id", None, "after_msg_id", 128),
        }
        if payload.get("around_pos") is not None:
            out["around_pos"] = _opt_int(payload, "around_pos", 1, IM_POS_MAX, 1)
        if chat_id:
            out["chat_id"] = chat_id
        if target is not None:
            out["target"] = target
        return out

    if action == "im_threads":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "chat_id", "cursor", "limit", "after_thread_pos"), action)
        chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
        if not chat_id:
            raise ValueError("im_threads 的 chat_id 不能为空")
        out = {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "chat_id": chat_id,
            "cursor": _opt_str(payload, "cursor", None, "cursor", 256),
            "limit": _opt_int(payload, "limit", 1, 40, 20),
        }
        if payload.get("after_thread_pos") is not None:
            out["after_thread_pos"] = _opt_int(payload, "after_thread_pos", 0, IM_POS_MAX, 0)
        return out

    if action == "im_thread_messages":
        _check_keys(
            payload,
            ("action", "plugin_id", "entry_id", "chat_id", "thread_id", "root_msg_id", "cursor", "limit", "after_thread_pos"),
            action,
        )
        chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
        thread_id = _opt_str(payload, "thread_id", None, "thread_id", 128)
        if not chat_id or not thread_id:
            raise ValueError("im_thread_messages 需要提供 chat_id 与 thread_id")
        out = {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "chat_id": chat_id,
            "thread_id": thread_id,
            "root_msg_id": _opt_str(payload, "root_msg_id", None, "root_msg_id", 128),
            "cursor": _opt_str(payload, "cursor", None, "cursor", 256),
            "limit": _opt_int(payload, "limit", 1, 50, 30),
        }
        if payload.get("after_thread_pos") is not None:
            out["after_thread_pos"] = _opt_int(payload, "after_thread_pos", 0, IM_POS_MAX, 0)
        return out

    if action == "im_mark_read":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "chat_id", "read_pos", "thread_id", "read_ts"), action)
        chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
        if not chat_id:
            raise ValueError("im_mark_read 的 chat_id 不能为空")
        if payload.get("read_pos") is None:
            raise ValueError("im_mark_read 缺少 read_pos")
        read_pos = _opt_int(payload, "read_pos", 0, IM_POS_MAX, 0)
        out = {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "chat_id": chat_id,
            "read_pos": read_pos,
        }
        thread_id = _opt_str(payload, "thread_id", None, "thread_id", 128)
        if thread_id:
            out["thread_id"] = thread_id
        if payload.get("read_ts") is not None:
            out["read_ts"] = _opt_int(payload, "read_ts", 0, IM_POS_MAX, 0)
        return out

    if action == "im_media":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "chat_id", "msg_id", "resource_key", "kind", "variant",
                              "stale_image_id"), action)
        fields = {name: _opt_str(payload, name, None, name, 256 if name == "resource_key" else 128)
                  for name in ("chat_id", "msg_id", "resource_key")}
        missing = [name for name, value in fields.items() if not value]
        if missing:
            raise ValueError(f"im_media 缺少 {'、'.join(missing)}")
        kind = str(payload.get("kind") or "image").strip()
        if kind not in IM_MEDIA_KINDS:
            raise ValueError("im_media 的 kind 只能是 image、sticker、file、audio 或 media")
        out = {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            **fields,
            "kind": kind,
        }
        if payload.get("variant") is not None:
            variant = str(payload.get("variant") or "").strip()
            if variant not in IM_MEDIA_VARIANTS:
                raise ValueError("im_media 的 variant 只能是 thumb 或 full")
            out["variant"] = variant
        stale = _opt_str(payload, "stale_image_id", _IMAGE_ID_RE, "stale_image_id", 64)
        if stale:
            out["stale_image_id"] = stale
        return out

    if action == "im_avatars":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "keys"), action)
        raw_keys = payload.get("keys")
        if not isinstance(raw_keys, list) or not raw_keys:
            raise ValueError("im_avatars 的 keys 要是非空列表")
        if len(raw_keys) > IM_AVATAR_KEYS_MAX:
            raise ValueError(f"im_avatars 一次最多 {IM_AVATAR_KEYS_MAX} 个头像")
        keys: list[str] = []
        for raw in raw_keys:
            if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > 256:
                raise ValueError("im_avatars 的头像 key 不合法")
            if raw.strip() not in keys:
                keys.append(raw.strip())
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "keys": keys,
        }

    if action in ("im_merge_forward", "im_recall"):
        _check_keys(payload, ("action", "plugin_id", "entry_id", "chat_id", "msg_id"), action)
        fields = {name: _opt_str(payload, name, None, name, 128) for name in ("chat_id", "msg_id")}
        missing = [name for name, value in fields.items() if not value]
        if missing:
            raise ValueError(f"{action} 缺少 {'、'.join(missing)}")
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            **fields,
        }

    if action == "im_emojis":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "keys"), action)
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "keys": _id_list(payload.get("keys"), "im_emojis 的 keys", IM_EMOJI_KEYS_MAX),
        }

    if action == "im_read_state":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "chat_id", "msg_ids", "detail_msg_id", "cursor"), action)
        chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
        if not chat_id:
            raise ValueError("im_read_state 的 chat_id 不能为空")
        detail_msg_id = _opt_str(payload, "detail_msg_id", None, "detail_msg_id", 128)
        cursor = _opt_str(payload, "cursor", None, "cursor", 256)
        if payload.get("msg_ids") is None and not detail_msg_id:
            raise ValueError("im_read_state 需要 msg_ids 或 detail_msg_id")
        if cursor and not detail_msg_id:
            raise ValueError("im_read_state 的 cursor 只在查 detail_msg_id 的成员时用")
        out = {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "chat_id": chat_id,
        }
        if payload.get("msg_ids") is not None:
            out["msg_ids"] = _id_list(payload["msg_ids"], "im_read_state 的 msg_ids", IM_READ_STATE_MSGS_MAX)
        if detail_msg_id:
            out["detail_msg_id"] = detail_msg_id
        if cursor:
            out["cursor"] = cursor
        return out

    if action == "im_forward":
        _check_keys(
            payload,
            ("action", "plugin_id", "entry_id", "chat_id", "msg_ids", "target_chat_ids", "mode", "comment", "client_msg_id"),
            action,
        )
        chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
        if not chat_id:
            raise ValueError("im_forward 的 chat_id 不能为空")
        mode = payload.get("mode")
        if mode not in IM_FORWARD_MODES:
            raise ValueError("im_forward 的 mode 只能是 single 或 merge")
        out = {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "chat_id": chat_id,
            "msg_ids": _id_list(payload.get("msg_ids"), "im_forward 的 msg_ids", IM_FORWARD_MSGS_MAX),
            "target_chat_ids": _id_list(payload.get("target_chat_ids"), "im_forward 的 target_chat_ids", IM_FORWARD_TARGETS_MAX),
            "mode": mode,
        }
        comment = _opt_str(payload, "comment", None, f"comment（最多 {IM_FORWARD_COMMENT_MAX_CHARS} 字）", IM_FORWARD_COMMENT_MAX_CHARS)
        if comment:
            out["comment"] = comment
        client_msg_id = _opt_str(payload, "client_msg_id", _CLIENT_ID_RE, "client_msg_id", 50)
        if client_msg_id:
            out["client_msg_id"] = client_msg_id
        return out

    if action == "im_edit":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "chat_id", "msg_id", "text", "mentions", "format"), action)
        fields = {name: _opt_str(payload, name, None, name, 128) for name in ("chat_id", "msg_id")}
        missing = [name for name, value in fields.items() if not value]
        if missing:
            raise ValueError(f"im_edit 缺少 {'、'.join(missing)}")
        raw_text = payload.get("text")
        if not isinstance(raw_text, str) or "\x00" in raw_text or not raw_text.strip():
            raise ValueError("im_edit 的正文不能为空")
        if len(raw_text.encode("utf-8")) > IM_TEXT_MAX_BYTES:
            raise ValueError("消息正文超过 12 KB 上限")
        out = {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            **fields,
            "text": raw_text,
            "mentions": _validate_mentions(payload.get("mentions")),
            **_send_format(payload, action),
        }
        if _json_bytes(out) > IM_SEND_MAX_BYTES:
            raise ValueError(f"im_edit 请求载荷超过 {IM_SEND_MAX_BYTES // 1024} KB 上限")
        return out

    if action == "im_link_preview":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "chat_id", "items"), action)
        chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
        if not chat_id:
            raise ValueError("im_link_preview 的 chat_id 不能为空")
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "chat_id": chat_id,
            "items": _link_items(payload.get("items")),
        }

    if action == "im_emoji_catalog":
        _check_keys(payload, ("action", "plugin_id", "entry_id"), action)
        return {"action": action, "plugin_id": pid, "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32)}

    if action in ("im_chat_info", "im_user_profile"):
        keys = ("chat_id",) if action == "im_chat_info" else ("user_id", "chat_id")
        _check_keys(payload, ("action", "plugin_id", "entry_id", *keys), action)
        out = {"action": action, "plugin_id": pid, "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32)}
        for name in keys:
            out[name] = _opt_str(payload, name, None, name, 128)
        if not out[keys[0]]:
            raise ValueError(f"{action} 的 {keys[0]} 不能为空")
        return out

    if action in ("im_set_pin", "im_set_mute"):
        flag = "pinned" if action == "im_set_pin" else "muted"
        _check_keys(payload, ("action", "plugin_id", "entry_id", "chat_id", flag), action)
        chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
        if not chat_id:
            raise ValueError(f"{action} 的 chat_id 不能为空")
        if not isinstance(payload.get(flag), bool):
            raise ValueError(f"{action} 的 {flag} 要是 true 或 false")
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "chat_id": chat_id,
            flag: payload[flag],
        }

    if action == "im_members":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "chat_id", "query", "cursor", "limit"), action)
        chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
        if not chat_id:
            raise ValueError("im_members 的 chat_id 不能为空")
        return {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "chat_id": chat_id,
            "query": _opt_str(payload, "query", None, "query", 120),
            "cursor": _opt_str(payload, "cursor", None, "cursor", 256),
            "limit": _opt_int(payload, "limit", 1, 100, 100),
        }

    if action in ("im_send", "im_reply"):
        allowed = (
            ("action", "plugin_id", "entry_id", "client_msg_id", "chat_id", "target", "text", "mentions", "files", "topic_title",
             "format")
            if action == "im_send"
            else (
                "action", "plugin_id", "entry_id", "client_msg_id", "chat_id",
                "reply_to_msg_id", "in_thread", "thread_id", "sync_to_chat", "text", "mentions", "files", "format",
            )
        )
        _check_keys(payload, allowed, action)
        client_msg_id = _opt_str(payload, "client_msg_id", _CLIENT_ID_RE, "client_msg_id", 50)
        if not client_msg_id:
            raise ValueError(f"{action} 缺少合法的 client_msg_id（1..50 字）")
        files = web_files.listed(payload.get("files"))
        topic_title = _opt_str(payload, "topic_title", None, "topic_title", IM_TOPIC_TITLE_MAX_CHARS) if action == "im_send" else ""
        raw_text = payload.get("text")
        if raw_text is None:
            raw_text = ""
        if not isinstance(raw_text, str) or "\x00" in raw_text:
            raise ValueError(f"{action} 的消息正文不合法")
        if not raw_text.strip() and not files and not topic_title:
            raise ValueError(f"{action} 的消息正文和附件不能同时为空")
        if len(raw_text.encode("utf-8")) > IM_TEXT_MAX_BYTES:
            raise ValueError("消息正文超过 12 KB 上限")
        mentions = _validate_mentions(payload.get("mentions"))
        out = {
            "action": action,
            "plugin_id": pid,
            "entry_id": _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32),
            "client_msg_id": client_msg_id,
            "text": raw_text,
            "mentions": mentions,
            **_send_format(payload, action),
        }
        if files:
            out["files"] = files
        if action == "im_send":
            chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
            target = _validate_im_target(payload["target"]) if payload.get("target") is not None else None
            if not chat_id and target is None:
                raise ValueError("im_send 需要提供 chat_id 或 target")
            if chat_id:
                out["chat_id"] = chat_id
            if target is not None:
                out["target"] = target
            if topic_title:
                out["topic_title"] = topic_title
        else:
            chat_id = _opt_str(payload, "chat_id", None, "chat_id", 128)
            reply_to = _opt_str(payload, "reply_to_msg_id", None, "reply_to_msg_id", 128)
            if not chat_id or not reply_to:
                raise ValueError("im_reply 需要提供 chat_id 与 reply_to_msg_id")
            out["chat_id"] = chat_id
            out["reply_to_msg_id"] = reply_to
            out["in_thread"] = _opt_bool(payload, "in_thread", False)
            thread_id = _opt_str(payload, "thread_id", None, "thread_id", 128)
            if thread_id:
                out["thread_id"] = thread_id
            if payload.get("sync_to_chat") is not None:
                out["sync_to_chat"] = _opt_bool(payload, "sync_to_chat", False)
        if _json_bytes(out) > IM_SEND_MAX_BYTES:
            raise ValueError(f"{action} 请求载荷超过 {IM_SEND_MAX_BYTES // 1024} KB 上限")
        return out

    if action == "workbench_view":
        _check_keys(payload, ("action", "plugin_id", "entry_id", "route", "params", "state"), action)
        entry_id = _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32)
        if not entry_id:
            raise ValueError("workbench_view 缺少合法的 entry_id")
        out = {
            "action": action,
            "plugin_id": pid,
            "entry_id": entry_id,
            "route": _opt_str(payload, "route", None, "route", 128),
            "params": _validate_json_obj(payload.get("params"), "params", 8 * 1024),
            "state": _validate_json_obj(payload.get("state"), "state", 8 * 1024),
        }
        if _json_bytes(out) > WORKBENCH_VIEW_MAX_BYTES:
            raise ValueError("workbench_view 请求载荷超过 32 KB 上限")
        return out

    # action == "workbench_action"
    _check_keys(payload, ("action", "plugin_id", "entry_id", "action_id", "client_action_id", "payload", "state"), action)
    entry_id = _opt_str(payload, "entry_id", _ENTRY_ID_RE, "entry_id", 32)
    action_id = _opt_str(payload, "action_id", _ACTION_ID_RE, "action_id", 64)
    client_action_id = _opt_str(payload, "client_action_id", _CLIENT_ID_RE, "client_action_id", 50)
    if not entry_id or not action_id or not client_action_id:
        raise ValueError("workbench_action 缺少合法的 entry_id、action_id 或 client_action_id")
    out = {
        "action": action,
        "plugin_id": pid,
        "entry_id": entry_id,
        "action_id": action_id,
        "client_action_id": client_action_id,
        "payload": _validate_json_obj(payload.get("payload"), "payload", 16 * 1024),
        "state": _validate_json_obj(payload.get("state"), "state", 8 * 1024),
    }
    if _json_bytes(out) > WORKBENCH_ACTION_MAX_BYTES:
        raise ValueError("workbench_action 请求载荷超过 32 KB 上限")
    return out


def _validate_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize ``plugin_op`` payload at the Bridge boundary (mirrors ``workbench.plugins.ts``)."""
    action = str(payload.get("action") or "").strip()
    if action not in ALL_ACTIONS:
        raise ValueError("plugin_op 的 action 不合法")
    if action in WORKBENCH_RPC_SPEC:
        return _validate_workbench_payload(action, payload)

    if action == "catalog_fetch":
        _check_keys(payload, ("action", "source", "cat", "q", "market_id"), action)
        return {
            "action": action,
            "source": _opt_str(payload, "source", None, "source", 32),
            "cat": _opt_str(payload, "cat", None, "cat", 32),
            "q": _opt_str(payload, "q", None, "q", 120),
            "market_id": _opt_str(payload, "market_id", _MARKET_ID_RE, "market_id", 32),
        }

    if action == "logs_fetch":
        _check_keys(payload, ("action", "plugin_id", "since_seq", "limit", "src", "q"), action)
        pid = _validate_plugin_id(payload, action, required=True)
        since_seq = payload.get("since_seq", 0)
        if isinstance(since_seq, bool) or not isinstance(since_seq, int) or since_seq < 0:
            raise ValueError("since_seq 要是非负整数")
        limit = payload.get("limit", 200)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit 要在 1 到 500 之间")
        src = str(payload.get("src") or "all").strip()
        if src not in ("all", "program", "hub"):
            raise ValueError("src 只能是 all、program 或 hub")
        return {
            "action": action,
            "plugin_id": pid,
            "since_seq": since_seq,
            "limit": limit,
            "src": src,
            "q": _opt_str(payload, "q", None, "q", 120),
        }

    if action == "inbox_fetch":
        _check_keys(payload, ("action", "plugin_id", "limit"), action)
        pid = _validate_plugin_id(payload, action, required=False)
        limit = payload.get("limit", 20)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("limit 要在 1 到 50 之间")
        return {"action": action, "plugin_id": pid, "limit": limit}

    if action == "preview":
        _check_keys(payload, ("action", "plugin_id", "market_id", "version"), action)
        return {
            "action": action,
            "plugin_id": _validate_plugin_id(payload, action, required=True),
            "market_id": _opt_str(payload, "market_id", _MARKET_ID_RE, "market_id", 32),
            "version": _opt_str(payload, "version", _VERSION_RE, "version", 64),
        }

    if action in ("preview_cancel", "preview_status"):
        _check_keys(payload, ("action", "preview_id", "plugin_id"), action)
        prev_id = _opt_str(payload, "preview_id", _SESSION_ID_RE, "preview_id", 96)
        if not prev_id:
            raise ValueError(f"plugin_op({action}) 要合法的 preview_id")
        return {
            "action": action,
            "preview_id": prev_id,
            "plugin_id": _validate_plugin_id(payload, action, required=False),
        }

    if action in ("install", "upgrade"):
        _check_keys(payload, ("action", "plugin_id", "preview_id", "permissions_digest", "accept_unofficial_risk"), action)
        pid = _validate_plugin_id(payload, action, required=True)
        prev_id = _opt_str(payload, "preview_id", _SESSION_ID_RE, "preview_id", 96)
        if not prev_id:
            raise ValueError(f"plugin_op({action}) 要合法的 preview_id")
        digest = _opt_str(payload, "permissions_digest", _DIGEST_RE, "permissions_digest", 128)
        if not digest:
            raise ValueError(f"plugin_op({action}) 要合法的 permissions_digest")
        accept_risk = payload.get("accept_unofficial_risk")
        if accept_risk is not None and not isinstance(accept_risk, bool):
            raise ValueError("accept_unofficial_risk 要是布尔")
        return {
            "action": action,
            "plugin_id": pid,
            "preview_id": prev_id,
            "permissions_digest": digest,
            "accept_unofficial_risk": bool(accept_risk),
        }

    if action == "rollback":
        _check_keys(payload, ("action", "plugin_id", "version"), action)
        return {
            "action": action,
            "plugin_id": _validate_plugin_id(payload, action, required=True),
            "version": _opt_str(payload, "version", _VERSION_RE, "version", 64),
        }

    if action == "uninstall":
        _check_keys(payload, ("action", "plugin_id", "keep_data"), action)
        keep_data = payload.get("keep_data", True)
        if not isinstance(keep_data, bool):
            raise ValueError("keep_data 要是布尔")
        return {"action": action, "plugin_id": _validate_plugin_id(payload, action, required=True), "keep_data": keep_data}

    if action == "toggle":
        _check_keys(payload, ("action", "plugin_id", "enabled"), action)
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("toggle 的 enabled 要是布尔")
        return {"action": action, "plugin_id": _validate_plugin_id(payload, action, required=True), "enabled": enabled}

    if action == "auto_upgrade_set":
        _check_keys(payload, ("action", "plugin_id", "auto_upgrade"), action)
        auto_up = payload.get("auto_upgrade")
        if not isinstance(auto_up, bool):
            raise ValueError("auto_upgrade 要是布尔")
        return {"action": action, "plugin_id": _validate_plugin_id(payload, action, required=True), "auto_upgrade": auto_up}

    if action == "restart":
        _check_keys(payload, ("action", "plugin_id"), action)
        return {"action": action, "plugin_id": _validate_plugin_id(payload, action, required=True)}

    if action == "check_updates":
        _check_keys(payload, ("action", "plugin_id"), action)
        return {"action": action, "plugin_id": _validate_plugin_id(payload, action, required=False)}

    if action == "market_sync":
        _check_keys(payload, ("action", "market_id"), action)
        return {"action": action, "market_id": _opt_str(payload, "market_id", _MARKET_ID_RE, "market_id", 32)}

    if action == "config_save":
        _check_keys(payload, ("action", "plugin_id", "config", "check"), action)
        pid = _validate_plugin_id(payload, action, required=True)
        cfg = payload.get("config")
        if not isinstance(cfg, dict):
            raise ValueError("config_save 的 config 要是对象")
        if _json_bytes(cfg) > CONFIG_MAX_BYTES:
            raise ValueError("配置内容超过 64 KB 上限")
        check_val = payload.get("check", True)
        if not isinstance(check_val, bool):
            raise ValueError("check 要是布尔")
        return {"action": action, "plugin_id": pid, "config": dict(cfg), "check": check_val}

    if action == "secret_set":
        _check_keys(payload, ("action", "plugin_id", "name", "value"), action)
        pid = _validate_plugin_id(payload, action, required=True)
        name = _opt_str(payload, "name", _SECRET_NAME_RE, "secret_set 的 name", 64)
        if not name:
            raise ValueError("secret_set 的 name 不合法")
        val = payload.get("value")
        if not isinstance(val, str) or not val.strip():
            raise ValueError("密钥不能为空")
        if len(val.encode("utf-8")) > SECRET_MAX_BYTES:
            raise ValueError("密钥超过 16 KB 上限")
        return {"action": action, "plugin_id": pid, "name": name, "value": val}

    if action == "secret_clear":
        _check_keys(payload, ("action", "plugin_id", "name"), action)
        pid = _validate_plugin_id(payload, action, required=True)
        name = _opt_str(payload, "name", _SECRET_NAME_RE, "secret_clear 的 name", 64)
        if not name:
            raise ValueError("secret_clear 的 name 不合法")
        return {"action": action, "plugin_id": pid, "name": name}

    if action in ("auth_start", "auth_logout"):
        _check_keys(payload, ("action", "plugin_id", "track_id"), action)
        return {
            "action": action,
            "plugin_id": _validate_plugin_id(payload, action, required=True),
            "track_id": _opt_str(payload, "track_id", _TRACK_ID_RE, "track_id", 32),
        }

    if action == "auth_cancel":
        _check_keys(payload, ("action", "plugin_id", "session_id", "track_id"), action)
        return {
            "action": action,
            "plugin_id": _validate_plugin_id(payload, action, required=True),
            "session_id": _opt_str(payload, "session_id", _SESSION_ID_RE, "session_id", 96),
            "track_id": _opt_str(payload, "track_id", _TRACK_ID_RE, "track_id", 32),
        }

    if action == "auth_poll":
        _check_keys(payload, ("action", "plugin_id", "session_id", "track_id"), action)
        sid = _opt_str(payload, "session_id", _SESSION_ID_RE, "session_id", 96)
        if not sid:
            raise ValueError("auth_poll 要合法的 session_id")
        return {
            "action": action,
            "plugin_id": _validate_plugin_id(payload, action, required=True),
            "session_id": sid,
            "track_id": _opt_str(payload, "track_id", _TRACK_ID_RE, "track_id", 32),
        }

    # action == "auth_submit"
    _check_keys(payload, ("action", "plugin_id", "session_id", "track_id", "pin", "fields"), action)
    pid = _validate_plugin_id(payload, action, required=True)
    sid = _opt_str(payload, "session_id", _SESSION_ID_RE, "session_id", 96)
    if not sid:
        raise ValueError("auth_submit 要合法的 session_id")
    pin = ""
    if payload.get("pin") is not None:
        raw_pin = str(payload.get("pin") or "").strip()
        if not _PIN_RE.fullmatch(raw_pin):
            raise ValueError("PIN 码要是 4 到 12 位纯数字")
        pin = raw_pin
    fields: dict[str, str] = {}
    if payload.get("fields") is not None:
        raw_fields = payload.get("fields")
        if not isinstance(raw_fields, dict):
            raise ValueError("fields 要是键值对象")
        if len(raw_fields) > FIELDS_MAX:
            raise ValueError(f"fields 最多 {FIELDS_MAX} 项")
        for k, v in raw_fields.items():
            if not isinstance(k, str) or not _SECRET_NAME_RE.fullmatch(k) or not isinstance(v, str) or len(v) > FIELD_VAL_MAX:
                raise ValueError(f"fields.{k} 不合法")
            fields[k] = v
    if not pin and not fields:
        raise ValueError("auth_submit 要提供 pin 或 fields")
    return {
        "action": action,
        "plugin_id": pid,
        "session_id": sid,
        "track_id": _opt_str(payload, "track_id", _TRACK_ID_RE, "track_id", 32),
        "pin": pin,
        "fields": fields,
    }


def _schedule_core_hook_restart(state_dir: Path, log) -> None:
    """Trigger a Manager-owned generation restart after ``/sync/ack`` when managed and safe."""
    from covey.service import manager

    if home_switch.manifest_of(state_dir) is None:
        return
    root = cpaths.service_root()
    state = Path(state_dir).expanduser().resolve()
    refusals = manager.restart_refusals(state)
    if refusals:
        log(f"plugin core_hook restart deferred: {'; '.join(refusals[:3])}")
        return
    try:
        with manager.deploy_lock(root, take=True, what="plugin-core-hook"):
            manager.set_desired(root, state, "running", restart=True)
        log("plugin core_hook restart requested via service manager")
    except (OSError, ValueError) as exc:
        log(f"plugin core_hook restart skipped: {type(exc).__name__}: {exc}")


class WebPlugins:
    """Builds compact plugin center snapshots and executes all ``plugin_op`` actions."""

    def __init__(
        self,
        env,
        on_changed=None,
        upgrade_observe_seconds: float = UPGRADE_OBSERVE_SECONDS,
        put_image=None,
        fetch_upload=None,
        put_file=None,
        put_images_batch=None,
        put_image_files=None,
        plugin_images: web_plugin_images.PluginImages = web_plugin_images.NONE,
    ) -> None:
        self.env = env
        self.on_changed = on_changed
        # Puts a picture's bytes and type on the web page and says {"id", "w", "h", "mime"} (app/web/web_images.py put_bytes, filled by
        # app/web/web_sync.py once its images are ready); TimeoutError while another upload holds the images, ValueError for a
        # picture the page will not take.
        self.put_image = put_image
        self.put_images_batch = put_images_batch
        self.put_image_files = put_image_files
        self.fetch_upload = fetch_upload
        self.put_file = put_file
        # What chat plugins' pictures are on the page (app/web/web_plugin_images.py): the receipts of a chat's messages carry
        # the ids the page has, im_media answers a known picture without the plugin, and the rest are prewarmed.
        self.images = plugin_images
        self.flights = web_plugin_images.Flights()
        self._media_busy = 0  # The page's own picture fetches running now: the prewarm waits for them.
        self.prewarm = web_plugin_images.Prewarm(self._prewarm_picture, self._prewarm_avatars, lambda: self._media_busy > 0,
                                                 lambda line: self.runtime.log(line),
                                                 getattr(getattr(env, "runtime", None), "shutdown", None))
        self.upgrade_observe_seconds = float(upgrade_observe_seconds)
        self._lock = threading.RLock()
        self._fallback_manager: PluginManager | None = None
        self._running_heavy: dict[str, object] = {}
        self._workers: set[threading.Thread] = set()
        self._market_status: dict[str, dict[str, Any]] = {}
        self._workbench_state: dict[tuple[str, str], dict[str, Any]] = {}
        self._auth_status_cache: dict[str, dict[str, Any]] = {}
        self._dirty_seq = 0
        self._badge_seq = 0
        self._dirty_last_push = 0.0
        self._dirty_timer: threading.Timer | None = None
        self._bound_supervisor_id: int | None = None
        self._bump = 0
        self._ops_cache: tuple[str, Any, list[dict[str, Any]]] | None = None
        self._updates_cache: tuple[Any, dict[str, dict[str, Any]]] | None = None
        self._data_hint_cache: dict[str, tuple[Any, Any, tuple[bool, str]]] = {}

    def wait_workers(self, timeout: float = 5.0) -> None:
        """Wait for any in-flight background install/upgrade/rollback/uninstall threads to finish."""
        with self._lock:
            timer = self._dirty_timer
            self._dirty_timer = None
        if timer is not None:
            timer.cancel()
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                alive = [t for t in self._workers if t.is_alive()]
            if not alive or time.monotonic() >= deadline:
                return
            for thread in alive:
                thread.join(max(0.01, deadline - time.monotonic()))

    def _spawn_worker(self, name: str, fn) -> None:
        def run() -> None:
            try:
                fn()
            finally:
                with self._lock:
                    self._workers.discard(threading.current_thread())

        thread = threading.Thread(target=run, name=name, daemon=True)
        with self._lock:
            self._workers.add(thread)
        thread.start()

    @property
    def runtime(self):
        return self.env.runtime

    def _bind_supervisor(self, supervisor: Any) -> None:
        sup_id = id(supervisor)
        with self._lock:
            if self._bound_supervisor_id == sup_id:
                return
            self._bound_supervisor_id = sup_id
        if hasattr(supervisor, "add_notification_listener"):
            supervisor.add_notification_listener(self._on_plugin_notification)

    def bind_live(self) -> None:
        """Listen to the live PluginManager's notifications as soon as the Bridge attaches it, before its plugins start
        (app/unified.py ``_start_plugins``): bound on the first ``plugin_op`` only, the workbench.dirty and auth.status a plugin
        sent before the page's first operation reached no one."""
        live = getattr(self.runtime, "plugins", None)
        if live is not None and hasattr(live, "supervisor"):
            self._bind_supervisor(live.supervisor)

    def manager(self) -> PluginManager:
        """Resolve the live ``PluginManager`` attached to ``runtime.plugins``, or build a lazy fallback instance."""
        live = getattr(self.runtime, "plugins", None)
        if live is not None and hasattr(live, "supervisor") and hasattr(live, "auth") and hasattr(live, "paths"):
            self._bind_supervisor(live.supervisor)
            return live
        with self._lock:
            if self._fallback_manager is not None:
                self._bind_supervisor(self._fallback_manager.supervisor)
                return self._fallback_manager
            if live is not None and hasattr(live, "paths"):
                paths = live.paths
            else:
                state_dir = Path(self.env.state_dir) if self.env.state_dir else None
                paths = plugin_store.resolve_paths(state_dir=state_dir)
            self._fallback_manager = PluginManager(paths)
            self._bind_supervisor(self._fallback_manager.supervisor)
            return self._fallback_manager

    def _on_plugin_notification(self, plugin_id: str, method: str, params: dict[str, Any]) -> None:
        if method == "workbench.dirty":
            self.handle_workbench_dirty(plugin_id, params)
        elif method == "auth.status":
            self.handle_auth_status(plugin_id, params)

    def handle_auth_status(self, plugin_id: str, params: dict[str, Any]) -> bool:
        """Accept a plugin's one-way ``auth.status`` notification in memory (<= 4 KiB) for multi-track auth cards."""
        pid = str(plugin_id or "").strip()
        if not web_sync.PLUGIN_ID_RE.fullmatch(pid):
            return False
        if not isinstance(params, dict) or _json_bytes(params) > 4096:
            self.runtime.log(f"ignored oversized or invalid auth.status from {pid}")
            return False
        raw_tracks = params.get("tracks")
        clean_tracks: list[dict[str, Any]] = []
        if isinstance(raw_tracks, list):
            seen: set[str] = set()
            for item in raw_tracks[: plugin_manifest.MAX_AUTH_TRACKS]:
                if not isinstance(item, dict):
                    continue
                tid = str(item.get("track_id") or "").strip()
                if not tid or not _TRACK_ID_RE.fullmatch(tid) or tid in seen:
                    continue
                seen.add(tid)
                state = str(item.get("state") or "unknown").strip()
                if state not in plugin_manifest.AUTH_STATES:
                    state = "unknown"
                row: dict[str, Any] = {"track_id": tid, "state": state}
                if isinstance(item.get("label"), str) and item["label"].strip():
                    row["label"] = _clip_chars(item["label"].strip(), 40)
                if isinstance(item.get("account"), str) and item["account"].strip():
                    row["account"] = _clip_chars(item["account"].strip(), 60)
                if isinstance(item.get("hint"), str) and item["hint"].strip():
                    row["hint"] = _clip_chars(item["hint"].strip(), 120)
                if isinstance(item.get("login_label"), str) and item["login_label"].strip():
                    row["login_label"] = _clip_chars(item["login_label"].strip(), 10)
                for bkey in ("optional", "unofficial", "can_login", "can_logout"):
                    if isinstance(item.get(bkey), bool):
                        row[bkey] = item[bkey]
                clean_tracks.append(row)
        notice = _clip_chars(params.get("notice") or "", 200) if isinstance(params.get("notice"), str) else ""
        with self._lock:
            self._auth_status_cache[pid] = {"tracks": clean_tracks, "notice": notice}
        self._bump_change()
        # Pushed on a worker of its own: this runs on the plugin's stdout reader, and the push (up to PLUGINS_LOCK_WAIT for the lock,
        # then the build and the upload) held every RPC answer of that plugin behind it.
        self._spawn_worker(f"auth-status-{pid[:16]}", self._notify_changed)
        return True

    def handle_workbench_dirty(self, plugin_id: str, params: dict[str, Any]) -> bool:
        """Accept a plugin's one-way ``workbench.dirty`` hint in memory (<= 1 KiB, zero disk/message-body storage)."""
        if not web_sync.PLUGIN_ID_RE.fullmatch(str(plugin_id or "").strip()):
            return False
        if not isinstance(params, dict) or _json_bytes(params) > WORKBENCH_DIRTY_MAX_BYTES:
            self.runtime.log(f"ignored oversized or invalid workbench.dirty from {plugin_id}")
            return False
        scope = str(params.get("scope") or "").strip()
        if scope not in ("chats", "chat"):
            return False
        raw_entry = str(params.get("entry_id") or "").strip()
        if raw_entry and not _ENTRY_ID_RE.fullmatch(raw_entry):
            return False
        entry_id = raw_entry or "default"

        badge_set = "badge" in params
        clean_badge: dict[str, str] | None = None
        if badge_set and isinstance(params.get("badge"), dict):
            raw_badge = params["badge"]
            b_text = _clip_chars(raw_badge.get("text") or "", 8)
            b_tone = str(raw_badge.get("tone") or "").strip()
            if b_tone not in _VALID_BADGE_TONES:
                b_tone = ""
            if b_text or b_tone:
                clean_badge = {}
                if b_text:
                    clean_badge["text"] = b_text
                if b_tone:
                    clean_badge["tone"] = b_tone

        chat_ids: list[str] = []
        seen_chats: set[str] = set()
        raw_chat = params.get("chat_id")
        if isinstance(raw_chat, str):
            cid = raw_chat.strip()
            if cid and len(cid) <= 128:
                seen_chats.add(cid)
                chat_ids.append(cid)
        raw_chats = params.get("chat_ids")
        if isinstance(raw_chats, list):
            for item in raw_chats:
                if len(chat_ids) >= WORKBENCH_DIRTY_CHATS_MAX:
                    break
                if isinstance(item, str):
                    cid = item.strip()
                    if cid and len(cid) <= 128 and cid not in seen_chats:
                        seen_chats.add(cid)
                        chat_ids.append(cid)

        with self._lock:
            self._dirty_seq += 1
            rev = self._dirty_seq
            key = (plugin_id, entry_id)
            cur = dict(self._workbench_state.get(key) or {})
            cur["dirty_rev"] = rev
            old_badge = cur.get("badge")
            if badge_set:
                if clean_badge:
                    cur["badge"] = clean_badge
                else:
                    cur.pop("badge", None)
                if cur.get("badge") != old_badge:
                    self._badge_seq += 1
                    cur["badge_rev"] = self._badge_seq
            log_entries = list(cur.get("dirty_log") or ())
            if chat_ids:
                log_entries.append({"rev": rev, "chats": chat_ids})
            else:
                log_entries.append({"rev": rev, "all": True})
            if len(log_entries) > WORKBENCH_DIRTY_LOG_MAX:
                log_entries = log_entries[-WORKBENCH_DIRTY_LOG_MAX:]
            cur["dirty_log"] = log_entries
            self._workbench_state[key] = cur
            self._bump += 1
        self._push_live_soon(plugin_id)
        return True

    def _push_live_soon(self, plugin_id: str) -> None:
        """Push plugin:index (the live fields: badge, dirty_rev, dirty_log) off the caller's thread, at most once every
        WORKBENCH_DIRTY_THROTTLE_SECONDS: a burst of workbench.dirty and read cursors becomes one push."""
        with self._lock:
            now_mono = time.monotonic()
            wait = max(0.0, WORKBENCH_DIRTY_THROTTLE_SECONDS - (now_mono - self._dirty_last_push))
            if self._dirty_timer is not None:
                return
            if wait > 0.0:
                timer = threading.Timer(wait, self._flush_dirty_push)
                timer.daemon = True
                self._dirty_timer = timer
                timer.start()
                return
            self._dirty_last_push = now_mono
        self._spawn_worker(f"wb-dirty-{plugin_id[:16]}", self._notify_changed)

    def _flush_dirty_push(self) -> None:
        with self._lock:
            self._dirty_timer = None
            self._dirty_last_push = time.monotonic()
        self._notify_changed()

    def _bump_change(self) -> None:
        with self._lock:
            self._bump += 1

    def _notify_changed(self) -> None:
        self._bump_change()
        cb = self.on_changed
        if cb is not None:
            try:
                cb()
            except Exception as exc:  # noqa: BLE001 - background refresh failure must not crash worker
                self.runtime.log(f"web plugins push after op failed: {type(exc).__name__}")

    def _extension_features(self) -> tuple[Any, ...]:
        raw = getattr(self.env, "features", None)
        if raw is None:
            raw = getattr(self.runtime, "features", None)
        return tuple(raw) if isinstance(raw, (list, tuple)) else ()

    def _extension_sync_state(self, plugin_id: str) -> dict[str, Any]:
        """Optional read-only ``sync_state`` hook contributed by enabled extension features."""
        merged: dict[str, Any] = {}
        for feature in self._extension_features():
            hook = getattr(feature, "plugin_sync_state", None)
            if not callable(hook):
                continue
            try:
                got = hook(plugin_id)
            except Exception as exc:  # noqa: BLE001 - faulty extension hook must not break sync
                self.runtime.log(f"plugin sync_state hook failed for {plugin_id}: {type(exc).__name__}")
                continue
            if isinstance(got, dict):
                merged.update(got)
        return merged

    def _extension_stamps(self) -> tuple[Any, ...]:
        out: list[Any] = []
        for feature in self._extension_features():
            hook = getattr(feature, "plugin_sync_stamps", None)
            if not callable(hook):
                continue
            try:
                out.append(hook())
            except Exception as exc:  # noqa: BLE001 - faulty extension stamp hook logged and skipped
                self.runtime.log(f"plugin sync_stamps hook failed: {type(exc).__name__}")
        return tuple(out)

    # -- snapshots ---------------------------------------------------------------------------------------------------------

    def _cached_ops(self, paths: plugin_store.PluginPaths) -> list[dict[str, Any]]:
        ops_path = paths.ops_file
        sig = _stat_sig(ops_path)
        if sig is None:
            with self._lock:
                self._ops_cache = (str(ops_path), None, [])
            return []
        with self._lock:
            cached = self._ops_cache
            if cached is not None and cached[0] == str(ops_path) and cached[1] == sig:
                return cached[2]
        loaded = plugin_ops.list_ops(paths)
        with self._lock:
            self._ops_cache = (str(ops_path), sig, loaded)
        return loaded

    def _cached_updates(self, mgr: PluginManager, registry: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        paths = mgr.paths
        manifest_sigs = tuple(
            (
                pid,
                str(rec.get("current_version") or ""),
                _stat_sig(paths.plugin_version_dir(pid, str(rec.get("current_version") or "")) / plugin_manifest.MANIFEST_FILENAME),
            )
            for pid, rec in sorted(registry.items())
            if isinstance(rec, dict) and rec.get("origin_market_id") and rec.get("current_version")
        )
        key = (
            str(paths.root),
            _stat_sig(paths.registry_file),
            _stat_sig(paths.markets_file),
            _dir_sig(paths.market_cache_dir, ".json"),
            _stat_sig(extensions.choice_path(None, mgr.repo_root)),
            manifest_sigs,
        )
        with self._lock:
            cached = self._updates_cache
            if cached is not None and cached[0] == key:
                return cached[1]
        updates = plugin_market.check_available_updates(paths)
        with self._lock:
            self._updates_cache = (key, updates)
        return updates

    def _cached_data_dir_hint(self, pid: str, data_dir: Path, config_file: Path) -> tuple[bool, str]:
        cfg_sig = _stat_sig(config_file)
        dir_sig = _stat_sig(data_dir)
        with self._lock:
            cached = self._data_hint_cache.get(pid)
            if cached is not None and cached[0] == cfg_sig and cached[1] == dir_sig:
                return cached[2]
        hint = _data_dir_hint(data_dir, config_file)
        with self._lock:
            self._data_hint_cache[pid] = (cfg_sig, dir_sig, hint)
        return hint

    def stamps(self, now: float | None = None) -> tuple[Any, ...]:
        """Lightweight stat + live runtime signature so unchanged passes skip rebuilding snapshots."""
        mgr = self.manager()
        paths = mgr.paths
        live_snaps = tuple(
            (
                pid,
                str(snap.get("status") or ""),
                str(snap.get("auth_state") or ""),
                int(snap.get("crash_count_10m") or 0),
                bool(snap.get("pid_alive", False)),
                str(snap.get("last_error") or ""),
            )
            for pid, snap in sorted(mgr.supervisor.all_snapshots().items())
        )
        ops = self._cached_ops(paths)
        ts_now = time.time() if now is None else float(now)
        visible_done_ops = tuple(
            str(op.get("op_run_id") or "")
            for op in ops
            if op.get("state") not in ("running", "needs_consent")
            and not ((fin := _op_done_ts(op)) and ts_now - fin > ACTIVE_OP_KEEP_SECONDS)
        )
        with self._lock:
            bump = self._bump
        return (
            bump,
            visible_done_ops,
            _stat_sig(paths.registry_file),
            _stat_sig(paths.markets_file),
            _stat_sig(paths.connections_file),
            _stat_sig(paths.runtime_file),
            _stat_sig(paths.ops_file),
            _stat_sig(extensions.choice_path(None, mgr.repo_root)),
            _dir_sig(paths.market_cache_dir, ".json"),
            _dir_sig(paths.config_dir, ".json"),
            _dir_sig(paths.plugin_secrets_dir, ".enc"),
            _dir_sig(paths.connection_secrets_dir, ".enc"),
            live_snaps,
            self._extension_stamps(),
        )

    def _build_markets_meta(self, mgr: PluginManager) -> list[dict[str, Any]]:
        paths = mgr.paths
        configured = plugin_market.configured_markets(paths)
        out: list[dict[str, Any]] = []
        with self._lock:
            status_map = {k: dict(v) for k, v in self._market_status.items()}
        for market in configured:
            if not market.get("enabled", True):
                continue
            mid = str(market.get("id") or "")
            if not mid:
                continue
            tier = str(market.get("trust_tier") or "custom")
            kind = "official" if tier == "official" else "private"
            cached = read_object(paths.market_cache_dir / f"{mid}.json")
            plugins_list = cached.get("plugins") if isinstance(cached.get("plugins"), list) else []
            synced_at = _to_unix_sec(cached.get("synced_at"))
            last = status_map.get(mid) or {}
            err = str(last.get("error") or "")
            if last.get("signature"):
                sig = str(last["signature"])
            elif cached and isinstance(cached.get("plugins"), list):
                sig = "unsigned"
            else:
                sig = "missing"
            market_name = str(market.get("name") or "")
            if not market_name:
                market_name = str(cached.get("name") or "") or mid
            row: dict[str, Any] = {
                "id": mid,
                "name": market_name,
                "kind": kind,
                "signature": sig if sig in ("verified", "unsigned", "invalid", "missing", "key_changed") else "unsigned",
                "quarantined": bool(last.get("quarantined", False)),
                "count": len(plugins_list),
                "synced_at": synced_at,
            }
            if err:
                row["error"] = _clip_chars(err, 120)
            out.append(row)
        return out

    def _build_active_ops(
        self,
        mgr: PluginManager,
        now: float,
        raw_ops: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        ops = self._cached_ops(mgr.paths) if raw_ops is None else raw_ops
        picked: list[tuple[int, int, dict[str, Any]]] = []
        for op in ops:
            state = str(op.get("state") or "")
            if state not in plugin_ops.VALID_OP_STATES:
                continue
            updated_at = _to_unix_sec(op.get("updated_at")) or _to_unix_sec(op.get("started_at"))
            is_live = state in ("running", "needs_consent")
            if not is_live:
                finished_at = _op_done_ts(op)
                if finished_at and now - finished_at > ACTIVE_OP_KEEP_SECONDS:
                    continue
            steps_out: list[dict[str, Any]] = []
            for step in op.get("steps") or ():
                if not isinstance(step, dict):
                    continue
                skey = str(step.get("key") or "")
                sstate = str(step.get("state") or "")
                if skey not in _VALID_OP_STEP_KEYS or sstate not in plugin_ops.VALID_STEP_STATES:
                    continue
                srow: dict[str, Any] = {"key": skey, "state": sstate}
                if isinstance(step.get("done_bytes"), int):
                    srow["done_bytes"] = step["done_bytes"]
                if isinstance(step.get("total_bytes"), int):
                    srow["total_bytes"] = step["total_bytes"]
                if step.get("cached") is True:
                    srow["cached"] = True
                if step.get("error"):
                    srow["error"] = _clip_chars(step["error"], 120)
                steps_out.append(srow)
            row: dict[str, Any] = {
                "op_run_id": str(op.get("op_run_id") or ""),
                "plugin_id": str(op.get("plugin_id") or ""),
                "kind": str(op.get("kind") or "install"),
                "state": state,
                "steps": steps_out,
                "updated_at": updated_at,
            }
            if op.get("next") == "auth":
                row["next"] = "auth"
            if op.get("retryable"):
                row["retryable"] = True
            picked.append((0 if is_live else 1, -updated_at, row))
        picked.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in picked[:MAX_ACTIVE_OPS]]

    def _last_update_note(
        self,
        mgr: PluginManager,
        plugin_id: str,
        raw_ops: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        ops = self._cached_ops(mgr.paths) if raw_ops is None else raw_ops
        for op in reversed(ops):
            if op.get("plugin_id") != plugin_id:
                continue
            kind = str(op.get("kind") or "")
            state = str(op.get("state") or "")
            if kind not in ("upgrade", "rollback") or state not in ("succeeded", "failed", "needs_consent"):
                continue
            at = _op_done_ts(op)
            if kind == "rollback" and state == "succeeded":
                return {"kind": "rolled_back", "text": "已回滚到上一版本", "at": at}
            if kind == "upgrade" and state == "succeeded":
                return {"kind": "upgraded", "text": "已升级到最新版本", "at": at}
            if state == "needs_consent":
                return {"kind": "needs_permission", "text": "新版本需要确认权限变更", "at": at}
            err = _clip_chars(op.get("error") or "上次更新未完成", 100)
            note_kind = "rolled_back" if "已自动回滚" in err else "failed"
            return {"kind": note_kind, "text": err, "at": at}
        return None

    def _build_auth_tracks(
        self,
        mgr: PluginManager,
        plugin_id: str,
        manifest: plugin_manifest.Manifest | None,
        entry: dict[str, Any],
        extra: dict[str, Any],
        plugin_conns: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None = None,
    ) -> list[dict[str, Any]]:
        if manifest is not None and manifest.auth is not None and manifest.auth.tracks:
            owned, shared = (
                plugin_store.connections_for_plugin(mgr.paths, plugin_id)
                if plugin_conns is None
                else plugin_conns
            )
            by_cid = {str(c.get("id") or ""): c for c in owned + shared}
            by_provider: dict[str, list[dict[str, Any]]] = {}
            for conn in owned + shared:
                prov = str(conn.get("provider") or "")
                if prov:
                    by_provider.setdefault(prov, []).append(conn)
            with self._lock:
                cached = dict(self._auth_status_cache.get(plugin_id) or {})
            live_by_id = {
                str(t.get("track_id") or ""): t
                for t in (cached.get("tracks") or ())
                if isinstance(t, dict)
            }
            tracks_out: list[dict[str, Any]] = []
            for spec in manifest.auth.tracks:
                prov = spec.connection_provider or manifest.auth.connection_provider
                conn = by_cid.get(f"{prov}:{spec.id}") if prov else None
                if conn is None and prov:
                    matches = by_provider.get(prov) or []
                    if len(matches) == 1:
                        conn = matches[0]
                live = live_by_id.get(spec.id)
                if live is not None:
                    state = str(live.get("state") or spec.default_state)
                elif conn is not None:
                    state = str(conn.get("auth_state") or "signed_out")
                else:
                    state = spec.default_state
                if state not in plugin_manifest.AUTH_STATES:
                    state = "unknown"
                account = ""
                if live is not None and live.get("account"):
                    account = str(live["account"])
                elif conn is not None:
                    conn_display = str(conn.get("display_name") or "")
                    account = conn_display if conn_display else str(conn.get("account_id") or "")
                can_login = bool(live["can_login"]) if (live is not None and isinstance(live.get("can_login"), bool)) else spec.can_login
                raw_can_logout = (
                    bool(live["can_logout"])
                    if (live is not None and isinstance(live.get("can_logout"), bool))
                    else spec.can_logout
                )
                track_row: dict[str, Any] = {
                    "track_id": spec.id,
                    "label": str(live["label"]) if (live is not None and live.get("label")) else spec.label,
                    "optional": bool(live["optional"]) if (live is not None and isinstance(live.get("optional"), bool)) else spec.optional,
                    "unofficial": bool(live["unofficial"]) if (live is not None and isinstance(live.get("unofficial"), bool)) else spec.unofficial,
                    "state": state,
                    "can_login": can_login,
                    "can_logout": bool(raw_can_logout and state == "signed_in"),
                }
                hint = str(live["hint"]) if (live is not None and live.get("hint")) else spec.hint
                if hint:
                    track_row["hint"] = hint
                login_label = str(live["login_label"]) if (live is not None and live.get("login_label")) else spec.login_label
                if login_label:
                    track_row["login_label"] = login_label
                if account:
                    track_row["account"] = account
                tracks_out.append(track_row)
            return tracks_out
        if isinstance(extra.get("auth_tracks"), list):
            return [dict(track) for track in extra["auth_tracks"] if isinstance(track, dict)]
        if manifest is None or manifest.auth is None:
            return []
        provider = manifest.auth.connection_provider
        owned, shared = (
            plugin_store.connections_for_plugin(mgr.paths, plugin_id)
            if plugin_conns is None
            else plugin_conns
        )
        matching = [c for c in owned + shared if c.get("provider") == provider]
        unofficial = not manifest.official_protocol
        tracks: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for conn in matching:
            cid = str(conn.get("id") or "")
            track_id = cid.split(":", 1)[1] if ":" in cid else "default"
            if not _TRACK_ID_RE.fullmatch(track_id) or track_id in seen_ids:
                continue
            seen_ids.add(track_id)
            state = str(conn.get("auth_state") or "signed_out")
            if state not in plugin_manifest.AUTH_STATES:
                state = "unknown"
            conn_display = str(conn.get("display_name") or "")
            account = conn_display if conn_display else str(conn.get("account_id") or "")
            track: dict[str, Any] = {
                "track_id": track_id,
                "label": "主账号登录" if track_id == "default" else track_id,
                "state": state,
                "can_login": True,
                "can_logout": state == "signed_in",
            }
            if unofficial:
                track["unofficial"] = True
            if account:
                track["account"] = account
            tracks.append(track)
        if not tracks:
            state = str(entry.get("auth_state") or "signed_out")
            if state not in plugin_manifest.AUTH_STATES:
                state = "signed_out"
            track = {
                "track_id": "default",
                "label": "账号登录",
                "state": state,
                "can_login": True,
                "can_logout": state == "signed_in",
            }
            if unofficial:
                track["unofficial"] = True
            if entry.get("auth_account"):
                track["account"] = str(entry["auth_account"])
            tracks.append(track)
        return tracks

    def build_all(self, now: float | None = None) -> dict[str, dict[str, Any]]:
        """Build ``plugin:index`` (<= 32 KiB) and every ``plugin:item:<id>`` (<= 64 KiB) snapshot."""
        ts_now = time.time() if now is None else float(now)
        mgr = self.manager()
        paths = mgr.paths
        registry = plugin_store.read_registry(paths)
        runtime_snaps = mgr.supervisor.all_snapshots()
        all_conns = plugin_store.read_connections(paths)
        raw_ops = self._cached_ops(paths)
        updates = self._cached_updates(mgr, registry)
        catalog = plugin_catalog.unified_catalog(
            paths,
            repo_root=mgr.repo_root,
            runtime_states=runtime_snaps,
            market_updates=updates,
            covey_version=mgr.covey_version,
            registry=registry,
            connections=all_conns,
        )
        owned_conns_by_pid: dict[str, list[dict[str, Any]]] = {}
        shared_conns_by_pid: dict[str, list[dict[str, Any]]] = {}
        for cid, conn_entry in sorted(all_conns.items()):
            if not isinstance(conn_entry, dict):
                continue
            conn_row = {"id": cid, **conn_entry}
            owner_pid = str(conn_entry.get("owner_plugin_id") or "")
            if owner_pid:
                owned_conns_by_pid.setdefault(owner_pid, []).append(conn_row)
            for peer_pid in conn_entry.get("shared_with") or ():
                shared_conns_by_pid.setdefault(str(peer_pid), []).append(conn_row)
        installed_ids = set(registry)
        markets = self._build_markets_meta(mgr)
        market_names = {m["id"]: m["name"] for m in markets}
        active_market_ids = set(market_names)
        active_ops = self._build_active_ops(mgr, ts_now, raw_ops=raw_ops)
        global_auto_upgrade = True

        index_items: list[dict[str, Any]] = []
        out: dict[str, dict[str, Any]] = {}

        for entry in catalog.get("items") or ():
            if entry.get("visibility") == "internal":
                continue
            pid = str(entry.get("id") or "")
            if not web_sync.PLUGIN_ID_RE.fullmatch(pid):
                continue
            record = registry.get(pid) if isinstance(registry.get(pid), dict) else None
            rt = runtime_snaps.get(pid) if isinstance(runtime_snaps.get(pid), dict) else {}
            extra = self._extension_sync_state(pid)

            manifest: plugin_manifest.Manifest | None = None
            if record is not None:
                ver = str(record.get("current_version") or "").strip()
                vdir = paths.plugin_version_dir(pid, ver) if ver else None
                if vdir is not None:
                    try:
                        manifest = plugin_catalog.cached_manifest(vdir)
                    except plugin_manifest.ManifestError:
                        manifest = None

            source = _map_source(entry.get("source"))
            caps = [str(c) for c in (entry.get("capabilities") or ()) if str(c) in _VALID_CAPABILITIES]
            status = str(extra["status"] if extra.get("status") else entry.get("status", "stopped"))
            if status not in plugin_manifest.RUN_STATUSES:
                status = "stopped"
            auth_state = str(extra["auth_state"] if extra.get("auth_state") else entry.get("auth_state", "none"))
            if auth_state not in plugin_manifest.AUTH_STATES:
                auth_state = "none"
            auth_account = str(extra["auth_account"] if extra.get("auth_account") else entry.get("auth_account", ""))
            status_note_raw = extra["status_note"] if extra.get("status_note") else entry.get("status_note", "")
            status_note = _clip_chars(status_note_raw, 120)
            has_inbox = bool(extra.get("has_inbox", entry.get("has_inbox", False)))
            upgradable_to = str(entry.get("upgradable_to") or "")
            upgrade_state = str(entry.get("upgrade_state") or "")
            if upgrade_state not in _VALID_UPGRADE_STATES:
                upgrade_state = ""
            rec_map = record or {}
            rec_ts = _to_unix_sec(rec_map.get("updated_at"))
            if not rec_ts:
                rec_ts = _to_unix_sec(rec_map.get("installed_at"))
            started_at = int(entry.get("started_at") or 0)
            updated_at = max(rec_ts, started_at)
            pid_owned = owned_conns_by_pid.get(pid, [])
            pid_shared = shared_conns_by_pid.get(pid, [])
            auth_tracks = self._build_auth_tracks(
                mgr, pid, manifest, entry, extra, plugin_conns=(pid_owned, pid_shared),
            )
            multi_track = manifest is not None and manifest.auth is not None and len(manifest.auth.tracks) > 1
            if multi_track:
                # A failed or cancelled attempt on one track is the dialog's business; the row reads the tracks.
                auth_state = _overall_auth_state(auth_tracks)
                auth_account = auth_account or next((str(t["account"]) for t in auth_tracks if t.get("account")), "")
            account_title = (manifest.auth.title if manifest is not None and manifest.auth is not None else "") or "账号"
            attention_note = _attention_note(status, auth_state, upgrade_state, account_title)
            if not attention_note and extra.get("attention", entry.get("attention", False)):
                attention_note = status_note or "需要你处理一下"
            attention = bool(attention_note)

            idx_row: dict[str, Any] = {
                "id": pid,
                "name": _clip_chars(entry.get("name") or pid, 40),
                "summary": _clip_chars(entry.get("summary") or "", 80),
                "version": str(entry.get("version") or "0.0.0"),
                "source": source,
                "capabilities": caps,
                "enabled": bool(entry.get("enabled", False)),
                "status": status,
                "auth_state": auth_state,
                "attention": attention,
                "updated_at": updated_at,
            }
            if attention_note:
                idx_row["attention_note"] = _clip_chars(attention_note, 60)
            if entry.get("previous_version"):
                idx_row["previous_version"] = str(entry["previous_version"])
            if entry.get("market_id"):
                idx_row["market_id"] = str(entry["market_id"])
            if status_note:
                idx_row["status_note"] = status_note
            if auth_account:
                idx_row["auth_account"] = _clip_chars(auth_account, 60)
            if upgradable_to:
                idx_row["upgradable_to"] = upgradable_to
            if upgrade_state:
                idx_row["upgrade_state"] = upgrade_state
            if entry.get("unofficial"):
                idx_row["unofficial"] = True
            if has_inbox:
                idx_row["has_inbox"] = True
            raw_wb = entry.get("workbench")
            if isinstance(raw_wb, list) and raw_wb:
                wb_projected: list[dict[str, Any]] = []
                with self._lock:
                    wb_mem = {k: dict(v) for k, v in self._workbench_state.items() if k[0] == pid}
                # A dirty hint that named no entry (its scope is chats) is the first chat entry's, as an im_* op without entry_id is
                # (_resolve_workbench_entry); a plugin of one entry of another template keeps it on that one.
                wb_dicts = [wb for wb in raw_wb if isinstance(wb, dict)]
                chat_eids = [str(wb.get("entry_id") or "") for wb in wb_dicts if wb.get("template") == "im_chat"]
                default_eid = chat_eids[0] if chat_eids else (str(wb_dicts[0].get("entry_id") or "") if len(wb_dicts) == 1 else "")
                for wb in raw_wb[: plugin_manifest.MAX_WORKBENCH_ENTRIES]:
                    if not isinstance(wb, dict):
                        continue
                    eid = str(wb.get("entry_id") or "")
                    if not eid:
                        continue
                    title = _clip_chars(wb.get("title") or eid, 24)
                    short_raw = wb.get("short_title")
                    wb_row: dict[str, Any] = {
                        "entry_id": eid,
                        "title": title,
                        "short_title": _clip_chars(short_raw if short_raw else title, 10),
                        "icon": str(wb.get("icon") or "layout-grid"),
                        "template": str(wb.get("template") or "dashboard"),
                        "badge_mode": str(wb.get("badge_mode") or "dot_or_count"),
                        "capabilities": dict(wb.get("capabilities") or {}),
                    }
                    if wb.get("open_external_label"):
                        wb_row["open_external_label"] = _clip_chars(wb["open_external_label"], 24)
                    if wb.get("external_url"):
                        wb_row["external_url"] = str(wb["external_url"])
                    if wb.get("description"):
                        wb_row["description"] = _clip_chars(wb["description"], 120)
                    if idx_row["enabled"]:
                        mem = _merged_workbench_state(wb_mem.get((pid, eid)), wb_mem.get((pid, "default")) if eid == default_eid else None)
                        if mem:
                            if mem.get("badge"):
                                wb_row["badge"] = dict(mem["badge"])
                            if mem.get("dirty_rev"):
                                wb_row["dirty_rev"] = int(mem["dirty_rev"])
                            if mem.get("badge_rev"):
                                wb_row["badge_rev"] = int(mem["badge_rev"])
                            if mem.get("dirty_log"):
                                wb_row["dirty_log"] = [dict(ev) for ev in mem["dirty_log"]]
                    wb_projected.append(wb_row)
                if wb_projected:
                    idx_row["workbench"] = wb_projected
            settings_pages_out = (
                [page.to_dict() for page in manifest.settings_pages]
                if manifest is not None and manifest.settings_pages
                else []
            )
            if settings_pages_out:
                idx_row["settings_pages"] = settings_pages_out
            index_items.append(idx_row)

            # Build plugin:item:<id> detail payload (5 sections, zero plaintext secrets, zero local absolute paths).
            caps_ui = entry.get("capabilities_ui") if isinstance(entry.get("capabilities_ui"), dict) else {}
            disabled_reasons = caps_ui.get("disabled_reasons") if isinstance(caps_ui.get("disabled_reasons"), dict) else {}
            config_schema, bound_fields = _normalize_config_schema(manifest.configuration() if manifest is not None else None)
            config_values = dict(entry.get("config") or {}) if record is not None else {}

            secrets_out: list[dict[str, Any]] = []
            if manifest is not None and manifest.secrets:
                desc_by_key = {str(item.get("key") or ""): item for item in (entry.get("secrets") or ()) if isinstance(item, dict)}
                for spec in manifest.secrets:
                    if spec.managed_by == "auth" and manifest.auth is not None:
                        continue  # filled by the login flow; the account row stands for it
                    meta_row = desc_by_key.get(spec.key) or {}
                    hint = str(meta_row.get("hint") or "").lstrip("…")
                    sec_item: dict[str, Any] = {
                        "name": spec.key,
                        "title": spec.title,
                        "required": bool(spec.required),
                        "set": bool(meta_row.get("set", False)),
                    }
                    if spec.description:
                        sec_item["description"] = _clip_chars(spec.description, 160)
                    if hint:
                        sec_item["hint"] = hint
                    if spec.key in bound_fields:
                        sec_item["bound_url_field"] = bound_fields[spec.key]
                    secrets_out.append(sec_item)

            if record is not None and manifest is not None:
                permissions_list = _format_permissions(manifest.permissions.to_dict())
                provides_list: list[dict[str, str]] = []
                publisher = manifest.publisher or "未知发布者"
                homepage = _safe_https_url(manifest.homepage)
                risk_summary = _clip_chars(manifest.risk_notice, 240) if manifest.risk_notice else ""
            elif record is not None:
                permissions_list = []
                provides_list = []
                publisher = str(record.get("publisher", "")).strip() or "未知发布者"
                homepage = ""
                risk_summary = ""
            else:
                hook_details = entry.get("core_hook_details") if isinstance(entry.get("core_hook_details"), dict) else {}
                permissions_list = []
                provides_list = _format_core_hook_provides(hook_details)
                publisher = "Covey 内置扩展"
                homepage = ""
                risk_summary = ""

            market_id = str(entry.get("market_id") or "")
            meta_block: dict[str, Any] = {
                "version": str(entry.get("version") or "bundled"),
                "publisher": publisher,
                "source": source,
                "runtime_kind": _map_runtime_kind(entry.get("runtime_kind")),
                "capabilities": caps,
                "permissions": permissions_list,
            }
            if provides_list:
                meta_block["provides"] = provides_list
            if market_id and market_id in market_names:
                meta_block["market_name"] = market_names[market_id]
            if homepage:
                meta_block["homepage"] = homepage
            if entry.get("unofficial"):
                meta_block["unofficial_protocol"] = True
            if risk_summary:
                meta_block["risk_summary"] = risk_summary

            auto_upgrade = bool((record or {}).get("auto_upgrade", False))
            updates_block: dict[str, Any] = {
                "can_update": bool(caps_ui.get("can_upgrade", False)),
                "auto_upgrade": auto_upgrade,
                "can_rollback": bool(caps_ui.get("can_rollback", False)),
            }
            if disabled_reasons.get("upgrade"):
                updates_block["update_disabled_reason"] = str(disabled_reasons["upgrade"])
            if disabled_reasons.get("rollback"):
                updates_block["rollback_disabled_reason"] = str(disabled_reasons["rollback"])
            if auto_upgrade:
                if not entry.get("enabled", False):
                    updates_block["auto_upgrade_paused"] = "disabled"
                elif market_id and market_id not in active_market_ids:
                    updates_block["auto_upgrade_paused"] = "market_removed"
                elif not global_auto_upgrade:
                    updates_block["auto_upgrade_paused"] = "global_off"
            if upgradable_to:
                updates_block["available_version"] = upgradable_to
            if upgrade_state:
                updates_block["upgrade_state"] = upgrade_state
            if entry.get("previous_version"):
                updates_block["previous_version"] = str(entry["previous_version"])
            last_note = self._last_update_note(mgr, pid, raw_ops=raw_ops)
            if last_note is not None:
                updates_block["last_note"] = last_note

            can_uninstall = bool(caps_ui.get("can_uninstall", False))
            uninstall_reason = str(disabled_reasons.get("uninstall") or "")
            if can_uninstall and record is not None:
                for conn in pid_owned:
                    dependents = [p for p in (conn.get("shared_with") or ()) if p in installed_ids and p != pid]
                    if dependents:
                        can_uninstall = False
                        uninstall_reason = (
                            f"账号连接 {conn['id']} 仍被已装插件 {', '.join(dependents)} 共享，请先卸载或解绑依赖插件"
                        )
                        break
            has_data_dir, size_hint = (
                self._cached_data_dir_hint(pid, paths.plugin_data_dir(pid), paths.plugin_config_file(pid))
                if record is not None
                else (False, "")
            )
            danger_block: dict[str, Any] = {
                "can_uninstall": can_uninstall,
                "has_data_dir": has_data_dir,
            }
            if uninstall_reason:
                danger_block["uninstall_disabled_reason"] = uninstall_reason
            if size_hint:
                danger_block["data_size_hint"] = size_hint

            detail: dict[str, Any] = {
                "v": web_sync.PLUGINS_FROM,
                "id": pid,
                "name": idx_row["name"],
                "summary": idx_row["summary"],
                "enabled": idx_row["enabled"],
                "can_toggle": bool(caps_ui.get("can_toggle", True)),
                "status": status,
                "config_values": config_values,
                "secrets": secrets_out,
                "meta": meta_block,
                "updates": updates_block,
                "danger": danger_block,
            }
            if disabled_reasons.get("toggle"):
                detail["toggle_disabled_reason"] = str(disabled_reasons["toggle"])
            if status_note:
                detail["status_note"] = status_note
            last_err = str(rt.get("last_error") or "").strip()
            if last_err:
                detail["error"] = _clip_chars(mgr.supervisor.log_ring(pid).sanitize(last_err), 300)
            if record is not None:
                detail["crash_count_10m"] = int(entry.get("crash_count_10m") or 0)
                detail["pid_alive"] = bool(entry.get("pid_alive", False))
                detail["started_at"] = started_at
            if has_inbox:
                detail["has_inbox"] = True
            if "workbench" in idx_row:
                # The live fields (badge, dirty_rev, badge_rev, dirty_log) change on every workbench.dirty: only plugin:index carries
                # them, so a dirty hint is one upsert, not two (the detail page never reads them).
                detail["workbench"] = [
                    {k: v for k, v in row.items() if k not in WORKBENCH_LIVE_FIELDS} for row in idx_row["workbench"]
                ]
            if settings_pages_out:
                detail["settings_pages"] = settings_pages_out
            if auth_tracks:
                detail["auth_tracks"] = auth_tracks
            if manifest is not None and manifest.auth is not None:
                if manifest.auth.title:
                    detail["auth_title"] = manifest.auth.title
                detail["auth_steps"] = list(manifest.auth.supported_steps)
            if manifest is not None and manifest.detail_rows:
                detail["detail_rows"] = [row.to_dict() for row in manifest.detail_rows]
            with self._lock:
                cached_auth_notice = str((self._auth_status_cache.get(pid) or {}).get("notice") or "").strip()
            manifest_auth_notice = manifest.auth.notice if (manifest is not None and manifest.auth is not None) else ""
            channel_notice = cached_auth_notice or manifest_auth_notice or str(extra.get("channel_notice") or "").strip()
            if channel_notice:
                detail["channel_notice"] = _clip_chars(channel_notice, 200)
            if config_schema is not None:
                detail["config_schema"] = config_schema
            detail["rev"] = web_sync.rev(detail)
            out[ITEM_PREFIX + pid] = _enforce_detail_budget(detail)

        index_data: dict[str, Any] = {
            "v": web_sync.PLUGINS_FROM,
            "attention_count": sum(1 for item in index_items if item.get("attention")),
            "global_auto_upgrade": global_auto_upgrade,
            "items": index_items,
            "markets": markets,
            "active_ops": active_ops,
        }
        index_data["rev"] = web_sync.rev(index_data)
        out[INDEX_KEY] = _enforce_index_budget(index_data)
        return out

    # -- action execution --------------------------------------------------------------------------------------------------

    def execute(self, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None, bool]:
        """Execute one validated ``plugin_op`` payload; return ``(message, op_data, should_push_before_ack)``."""
        clean = _validate_payload(payload)
        action = clean["action"]
        handler = {
            "catalog_fetch": self._act_catalog_fetch,
            "logs_fetch": self._act_logs_fetch,
            "inbox_fetch": self._act_inbox_fetch,
            "im_chats": self._act_im_read,
            "im_contacts_search": self._act_im_read,
            "im_chats_search": self._act_im_read,
            "im_search": self._act_im_search,
            "im_open_dm": self._act_im_read,
            "im_messages": self._act_im_read,
            "im_threads": self._act_im_read,
            "im_thread_messages": self._act_im_read,
            "im_members": self._act_im_read,
            "im_media": self._act_im_media,
            "im_avatars": self._act_im_avatars,
            "im_merge_forward": self._act_im_merge_forward,
            "im_emojis": self._act_im_emojis,
            "im_read_state": self._act_im_read_state,
            "im_send": self._act_im_write,
            "im_reply": self._act_im_write,
            "im_mark_read": self._act_im_mark_read,
            "im_forward": self._act_im_forward,
            "im_recall": self._act_im_own_message,
            "im_edit": self._act_im_own_message,
            "im_link_preview": self._act_im_link_preview,
            "im_emoji_catalog": self._act_im_emoji_catalog,
            "im_chat_info": self._act_im_chat_info,
            "im_chat_resources": self._act_im_chat_resources,
            "im_user_profile": self._act_im_user_profile,
            "im_set_pin": self._act_im_chat_state,
            "im_set_mute": self._act_im_chat_state,
            "workbench_view": self._act_workbench_rpc,
            "workbench_action": self._act_workbench_rpc,
            "preview": self._act_preview,
            "preview_status": self._act_preview_status,
            "preview_cancel": self._act_preview_cancel,
            "install": self._act_install_or_upgrade,
            "upgrade": self._act_install_or_upgrade,
            "rollback": self._act_rollback,
            "uninstall": self._act_uninstall,
            "toggle": self._act_toggle,
            "restart": self._act_restart,
            "config_save": self._act_config_save,
            "secret_set": self._act_secret_set,
            "secret_clear": self._act_secret_clear,
            "auth_start": self._act_auth_start,
            "auth_poll": self._act_auth_poll,
            "auth_submit": self._act_auth_submit,
            "auth_cancel": self._act_auth_cancel,
            "auth_logout": self._act_auth_logout,
            "check_updates": self._act_check_updates,
            "market_sync": self._act_market_sync,
            "auto_upgrade_set": self._act_auto_upgrade_set,
        }[action]
        return handler(clean)

    # -- read actions ------------------------------------------------------------------------------------------------------

    def _act_catalog_fetch(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        paths = mgr.paths
        markets = self._build_markets_meta(mgr)
        market_names = {m["id"]: m["name"] for m in markets}
        indexes = plugin_market.load_cached_indexes(paths)
        installed = plugin_store.read_registry(paths)

        src_filter = clean["source"]
        cat_filter = clean["cat"]
        mid_filter = clean["market_id"]
        q_filter = clean["q"].lower()

        items: list[dict[str, Any]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for idx in indexes:
            mid = str(idx.get("market_id") or "")
            if mid_filter and mid != mid_filter:
                continue
            tier = str(idx.get("trust_tier") or "custom")
            item_source = "official" if tier == "official" else "private"
            if src_filter and src_filter != "all" and item_source != src_filter:
                continue
            for entry in idx.get("plugins") or ():
                pid = str(entry.get("id") or "")
                if not web_sync.PLUGIN_ID_RE.fullmatch(pid) or (mid, pid) in seen_pairs:
                    continue
                seen_pairs.add((mid, pid))
                raw_mf = entry.get("manifest") if isinstance(entry.get("manifest"), dict) else {}
                contributes = raw_mf.get("contributes") if isinstance(raw_mf.get("contributes"), dict) else {}
                caps = plugin_manifest.display_capabilities(contributes)
                raw_cat = str(entry.get("category") or "").strip().lower()
                if raw_cat in _VALID_CATEGORIES:
                    category = raw_cat
                elif "channel" in contributes:
                    category = "channel"
                elif "acp_agent" in contributes or "model_gateways" in contributes:
                    category = "agent"
                elif plugin_manifest.has_user_connector(contributes):
                    category = "connector"
                else:
                    category = "tool"
                if cat_filter and cat_filter != "all" and category != cat_filter and cat_filter not in caps:
                    continue
                name = _clip_chars(raw_mf.get("name") or pid, 40)
                summary = _clip_chars(raw_mf.get("description") or "", 120)
                raw_pub = str(raw_mf.get("publisher") or "")
                publisher = raw_pub if raw_pub else market_names.get(mid, mid)
                tags = [str(t) for t in (entry.get("tags") or ()) if isinstance(t, str)][:8]
                if q_filter:
                    haystack = " ".join((pid, name, summary, publisher, " ".join(tags))).lower()
                    if q_filter not in haystack:
                        continue
                compat_reason = ""
                try:
                    parsed = plugin_manifest.parse_manifest_dict(raw_mf, allow_core_hook=False)
                    issues = plugin_manifest.check_compatibility(parsed, covey_version=mgr.covey_version)
                    if issues:
                        compat_reason = issues[0]
                except plugin_manifest.ManifestError as exc:
                    compat_reason = str(exc)
                pkgs = entry.get("packages") if isinstance(entry.get("packages"), list) else []
                sha256 = str(pkgs[0].get("sha256") or "") if pkgs and isinstance(pkgs[0], dict) else ""
                inst_rec = installed.get(pid) if isinstance(installed.get(pid), dict) else None
                managed_elsewhere = bool(inst_rec and inst_rec.get("origin_market_id") and inst_rec.get("origin_market_id") != mid)
                rt_spec = raw_mf.get("runtime") if isinstance(raw_mf.get("runtime"), dict) else {}
                row: dict[str, Any] = {
                    "id": pid,
                    "name": name,
                    "summary": summary,
                    "version": str(raw_mf.get("version") or "0.0.0"),
                    "source": item_source,
                    "market_id": mid,
                    "market_name": market_names.get(mid, mid),
                    "publisher": publisher,
                    "category": category,
                    "capabilities": caps,
                    "verified": False,
                    "permissions": _format_permissions(raw_mf.get("permissions")),
                }
                if rt_spec.get("kind"):
                    row["runtime_kind"] = str(rt_spec["kind"])
                if sha256:
                    row["sha256"] = sha256
                if raw_mf.get("official_protocol") is False:
                    row["unofficial"] = True
                if raw_mf.get("risk_notice"):
                    row["risk_summary"] = _clip_chars(raw_mf["risk_notice"], 200)
                if tags:
                    row["tags"] = tags
                homepage = _safe_https_url(raw_mf.get("homepage"))
                if homepage:
                    row["homepage"] = homepage
                if compat_reason:
                    row["incompatible_reason"] = _clip_chars(compat_reason, 120)
                if managed_elsewhere:
                    row["managed_elsewhere"] = True
                items.append(row)

        result: dict[str, Any] = {
            "markets": markets,
            "items": items,
            "fetched_at": int(time.time()),
        }
        while len(result["items"]) > 1 and _json_bytes(result) > CATALOG_MAX_BYTES:
            result["items"].pop()
        result["etag"] = web_sync.rev({"markets": result["markets"], "items": result["items"]})
        return f"已加载 {len(result['items'])} 个市场插件", result, False

    def _act_logs_fetch(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        src_map = {"all": "", "program": "plugin", "hub": "host"}
        tail = mgr.tail_logs(
            clean["plugin_id"],
            after_seq=clean["since_seq"],
            limit=clean["limit"],
            source=src_map[clean["src"]],
            query=clean["q"],
        )
        lines: list[dict[str, Any]] = []
        for entry in tail.get("lines") or ():
            if not isinstance(entry, dict):
                continue
            text = str(entry.get("text") or "").replace(plugin_logs.REDACTED, "***")
            lines.append({
                "seq": int(entry.get("seq") or 0),
                "at": str(entry.get("ts") or ""),
                "src": "hub" if entry.get("source") == "host" else "program",
                "text": text,
            })
        truncated = bool(tail.get("truncated", False))
        result: dict[str, Any] = {
            "lines": lines,
            "next_seq": int(tail.get("last_seq") or clean["since_seq"]),
            "kept": int(tail.get("total_buffered") or len(lines)),
            "truncated": truncated,
        }
        while len(result["lines"]) > 1 and _json_bytes(result) > LOGS_MAX_BYTES:
            result["lines"].pop(0)
            result["truncated"] = True
        return f"已拉取 {len(result['lines'])} 条日志", result, False

    def _act_inbox_fetch(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        limit = clean["limit"]
        if not pid:
            catalog = mgr.list_plugins()
            candidates = [item for item in (catalog.get("items") or ()) if item.get("enabled") and item.get("has_inbox")]
            preferred = next((item for item in candidates if item.get("auth_state") != "signed_out"), None)
            picked = preferred or (candidates[0] if candidates else None)
            if picked is not None:
                pid = str(picked["id"])
        if not pid:
            for feature in self._extension_features():
                if callable(getattr(feature, "plugin_inbox_fetch", None)):
                    pid = str(getattr(feature, "plugin_id", "") or getattr(feature, "name", "") or "inbox")
                    break
        if not pid:
            return "当前没有可用的收件箱插件", {"items": [], "fetched_at": int(time.time()), "readonly": True}, False

        raw_items: list[dict[str, Any]] | None = None
        for feature in self._extension_features():
            hook = getattr(feature, "plugin_inbox_fetch", None)
            if not callable(hook):
                continue
            got = hook(pid, limit)
            if got is not None:
                raw_items = list(got) if isinstance(got, (list, tuple)) else []
                break

        if raw_items is None:
            record = plugin_store.get_installed(mgr.paths, pid)
            if record is None or not record.get("enabled"):
                raise ValueError(f"插件 {pid} 未安装或未启用，无法拉取收件箱")
            resp = mgr.supervisor.call(pid, "connector.inbox", {"limit": limit}, is_write=False)
            if isinstance(resp, dict) and isinstance(resp.get("items"), list):
                raw_items = resp["items"]
            elif isinstance(resp, list):
                raw_items = resp
            else:
                raw_items = []

        redactor = mgr.supervisor.log_ring(pid) if plugin_store.get_installed(mgr.paths, pid) else None
        clean_items: list[dict[str, Any]] = []
        for idx, entry in enumerate(raw_items[:limit]):
            if not isinstance(entry, dict):
                continue
            snippet_raw = str(entry.get("snippet") or "")
            snippet_safe = redactor.sanitize(snippet_raw) if redactor is not None else plugin_logs.redact_text(snippet_raw)
            row: dict[str, Any] = {
                "id": _clip_chars(entry.get("id") or f"msg-{idx}", 64),
                "chat_name": _clip_chars(entry.get("chat_name") or "未命名会话", 80),
                "sender": _clip_chars(entry.get("sender") or "", 60),
                "snippet": _clip_chars(snippet_safe.replace(plugin_logs.REDACTED, "***"), 240),
                "at": entry.get("at") if isinstance(entry.get("at"), (int, float)) and not isinstance(entry.get("at"), bool) else str(entry.get("at") or ""),
            }
            open_url = _safe_https_url(entry.get("open_url"))
            if open_url:
                row["open_url"] = open_url
            if entry.get("unread_hint"):
                row["unread_hint"] = _clip_chars(entry["unread_hint"], 32)
            clean_items.append(row)

        result: dict[str, Any] = {"items": clean_items, "fetched_at": int(time.time()), "readonly": True}
        while len(result["items"]) > 1 and _json_bytes(result) > INBOX_MAX_BYTES:
            result["items"].pop()
        return f"已拉取 {len(result['items'])} 条只读消息", result, False

    # -- workbench & IM pass-through RPC actions ---------------------------------------------------------------------------

    def _resolve_workbench_entry(
        self,
        mgr: PluginManager,
        plugin_id: str,
        *,
        entry_id: str = "",
        template: str = "",
    ) -> tuple[plugin_manifest.Manifest, plugin_manifest.WorkbenchEntrySpec | plugin_manifest.SettingsPageSpec]:
        record = plugin_store.get_installed(mgr.paths, plugin_id)
        if record is None or not record.get("enabled"):
            raise ValueError(f"插件 {plugin_id} 未安装或未启用")
        version = str(record.get("current_version") or "").strip()
        manifest = _installed_manifest(mgr.paths, plugin_id, version)
        if not template and entry_id and manifest.settings_pages:
            matched_page = next((p for p in manifest.settings_pages if p.id == entry_id), None)
            if matched_page is not None:
                if manifest.runtime is None:
                    raise ValueError(f"设置页入口 {entry_id} 需要声明 runtime 以响应 RPC")
                return manifest, matched_page
        if not manifest.workbench:
            raise ValueError(f"插件 {plugin_id} 未声明工作台入口")
        candidates = [w for w in manifest.workbench if not template or w.template == template]
        if entry_id:
            candidates = [w for w in candidates if w.id == entry_id]
        if not candidates:
            detail = f"（entry_id={entry_id}）" if entry_id else (f"（template={template}）" if template else "")
            raise ValueError(f"插件 {plugin_id} 未找到匹配的工作台入口{detail}")
        entry = candidates[0]
        if entry.template == "external_link":
            raise ValueError(f"外链入口 {entry.id} 不支持 RPC 调用")
        return manifest, entry

    @staticmethod
    def _clip_scopes(raw: Any, limit: int = 20) -> list[str]:
        if not isinstance(raw, list):
            return []
        cleaned = [_clip_chars(s, 80) for s in raw if isinstance(s, str) and s.strip()]
        if len(cleaned) <= limit:
            return cleaned
        return [*cleaned[:limit], f"…（另有 {len(cleaned) - limit} 项）"]

    @staticmethod
    def _extract_error_fields(exc: plugin_rpc.PluginRpcError, redactor: plugin_logs.PluginLogRing) -> dict[str, Any]:
        out: dict[str, Any] = {
            "error_code": str(exc.kind or "rpc_error"),
            "error_text": _clip_chars(redactor.sanitize(str(exc)).replace(plugin_logs.REDACTED, "***"), 240),
        }
        clean_scopes = WebPlugins._clip_scopes(exc.data.get("missing_scopes"))
        if clean_scopes:
            out["missing_scopes"] = clean_scopes
        hint = exc.data.get("reauth_hint")
        if isinstance(hint, str) and hint.strip():
            out["reauth_hint"] = _clip_chars(redactor.sanitize(hint).replace(plugin_logs.REDACTED, "***"), 240)
        if exc.retry_after_seconds > 0:
            out["retry_after_seconds"] = exc.retry_after_seconds
        return out

    @staticmethod
    def _sanitize_workbench_tree(value: Any, redactor: plugin_logs.PluginLogRing, depth: int = 0) -> Any:
        if depth > 12:
            return None
        if isinstance(value, str):
            return redactor.sanitize(value).replace(plugin_logs.REDACTED, "***")
        if isinstance(value, list):
            return [WebPlugins._sanitize_workbench_tree(item, redactor, depth + 1) for item in value]
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for k, v in value.items():
                key = str(k)
                if key == "open_url":
                    safe_url = _safe_https_url(v)
                    if safe_url:
                        out[key] = safe_url
                elif key == "link_url":
                    safe_link = _safe_link_url(v)
                    if safe_link:
                        out[key] = safe_link
                else:
                    out[key] = WebPlugins._sanitize_workbench_tree(v, redactor, depth + 1)
            return out
        return value

    @staticmethod
    def _sanitize_im_message_item(raw_msg: dict[str, Any], redactor: plugin_logs.PluginLogRing) -> dict[str, Any]:
        """Sanitize one IM message dict while normalizing structured cards, rich blocks and read-only reactions."""
        raw_card = raw_msg.get("card")
        raw_summary = raw_msg.get("summary_card")
        raw_link_cards = raw_msg.get("link_cards")
        raw_rich_blocks = raw_msg.get("rich_blocks")
        raw_reactions = raw_msg.get("reactions")
        sanitized = WebPlugins._sanitize_workbench_tree(raw_msg, redactor)
        assert isinstance(sanitized, dict)
        for key in ("card", "summary_card", "link_cards", "rich_blocks", "reactions", "thread_preview", "read_state"):
            sanitized.pop(key, None)
        if raw_card is not None:
            norm_card = _normalize_im_card(raw_card, redactor)
            if norm_card is not None:
                sanitized["card"] = norm_card
        if raw_summary is not None:
            norm_summary = _normalize_summary_card(raw_summary, redactor)
            if norm_summary is not None:
                sanitized["summary_card"] = norm_summary
        if raw_link_cards is not None:
            norm_links = _normalize_link_cards(raw_link_cards, redactor)
            if norm_links:
                sanitized["link_cards"] = norm_links
        if raw_rich_blocks is not None:
            norm_blocks = _normalize_rich_blocks(raw_rich_blocks, redactor)
            if norm_blocks:
                sanitized["rich_blocks"] = norm_blocks
        if raw_reactions is not None:
            norm_reactions = _normalize_reactions(raw_reactions, redactor)
            if norm_reactions:
                sanitized["reactions"] = norm_reactions
        if raw_msg.get("is_edited") is True:
            sanitized["is_edited"] = True
        else:
            sanitized.pop("is_edited", None)
        preview = _normalize_thread_preview(raw_msg.get("thread_preview"), redactor)
        if preview:
            sanitized["thread_preview"] = preview
        read_state = _im_read_state(raw_msg.get("read_state"))
        if read_state is not None:
            sanitized["read_state"] = read_state
        # Flags the page acts on (show a thread root, offer edit or recall): only a real true counts.
        for flag in ("is_thread_root", "can_edit", "can_recall"):
            if raw_msg.get(flag) is True:
                sanitized[flag] = True
            else:
                sanitized.pop(flag, None)
        # The message's place in its chat, which the page compares with ``effective_read_pos`` and ``at_me_pos``.
        position = _count(raw_msg.get("position"), 1)
        if position is not None:
            sanitized["position"] = position
        else:
            sanitized.pop("position", None)
        _normalize_attachment_media(sanitized.get("attachments"), raw_msg.get("attachments"), redactor)
        return sanitized

    @staticmethod
    def _im_page_marks(raw: dict[str, Any], sanitized: dict[str, Any], redactor: plugin_logs.PluginLogRing) -> None:
        """What a page of ``im_messages`` or ``im_thread_messages`` says beside its messages, checked in place:
        ``thread_activity`` (_im_thread_activity; an empty list stays, it clears what the page showed), and the positions the
        page draws its 以下为新消息 line and its 有人@我 jump from: ``effective_read_pos`` (where the owner had read up to) and
        ``at_me_pos`` (the newest unread message mentioning him), each a non-negative whole number or left out; and
        ``recall_window_seconds`` / ``edit_window_seconds`` (at most IM_WINDOW_MAX_SECONDS)."""
        sanitized.pop("thread_activity", None)
        if isinstance(raw.get("thread_activity"), list):
            sanitized["thread_activity"] = _im_thread_activity(raw["thread_activity"], redactor)
        for key in ("effective_read_pos", "at_me_pos"):
            value = _count(raw.get(key))
            if value is not None:
                sanitized[key] = value
            else:
                sanitized.pop(key, None)
        # How long after sending the owner may still recall or edit, as the platform's settings say now (0: no limit): the page
        # takes the recall and edit buttons away when that time is up, instead of a fixed day.
        for key in ("recall_window_seconds", "edit_window_seconds"):
            value = _count(raw.get(key), 0, IM_WINDOW_MAX_SECONDS)
            if value is not None:
                sanitized[key] = value
            else:
                sanitized.pop(key, None)

    def _enforce_workbench_result_budget(self, action: str, result: dict[str, Any], max_bytes: int) -> dict[str, Any]:
        if _json_bytes(result) <= max_bytes:
            return result
        if action == "im_search":
            trimmed = {**result, "truncated": True, "has_more": True}
            for key in ("messages", "chats", "contacts"):
                if not isinstance(trimmed.get(key), list):
                    continue
                rows = list(trimmed[key])
                while rows and _json_bytes({**trimmed, key: rows}) > max_bytes:
                    rows.pop()
                trimmed[key] = rows
                if _json_bytes(trimmed) <= max_bytes:
                    return trimmed
            raise ValueError(f"{action} 响应超过 {max_bytes // 1024} KB 上限")
        list_key = {
            "im_merge_forward": "messages",
            "im_chats": "chats",
            "im_contacts_search": "contacts",
            "im_chats_search": "chats",
            "im_messages": "messages",
            "im_threads": "threads",
            "im_thread_messages": "messages",
            "im_members": "members",
            "workbench_view": "items" if isinstance(result.get("items"), list) else (
                "candidates" if isinstance(result.get("candidates"), list) else None
            ),
        }.get(action)
        if list_key and isinstance(result.get(list_key), list):
            rows = list(result[list_key])
            while rows and _json_bytes({**result, list_key: rows, "truncated": True, "has_more": True}) > max_bytes:
                rows.pop()
            trimmed = {**result, list_key: rows, "truncated": True, "has_more": True}
            if _json_bytes(trimmed) <= max_bytes:
                return trimmed
            if action == "im_chats" and isinstance(trimmed.get("pinned"), list):
                pinned_rows = list(trimmed["pinned"])
                while pinned_rows and _json_bytes({**trimmed, "pinned": pinned_rows}) > max_bytes:
                    pinned_rows.pop()
                trimmed["pinned"] = pinned_rows
                if _json_bytes(trimmed) <= max_bytes:
                    return trimmed
        raise ValueError(f"{action} 响应超过 {max_bytes // 1024} KB 上限")

    def _fallback_im_search(
        self,
        mgr: PluginManager,
        pid: str,
        entry_id: str,
        clean: dict[str, Any],
        redactor: plugin_logs.PluginLogRing,
    ) -> tuple[str, dict[str, Any], bool]:
        """Compatibility fallback for plugins that do not yet implement ``im.search``: query contacts and chats in parallel."""
        query = clean["query"]
        limit = min(int(clean.get("limit") or 20), 20)
        contacts_params: dict[str, Any] = {
            "query": query,
            "include_bots": bool(clean.get("include_bots", True)),
            "only_chatted": False,
            "limit": limit,
        }
        chats_params: dict[str, Any] = {"query": query, "limit": limit}
        if entry_id:
            contacts_params["entry_id"] = entry_id
            chats_params["entry_id"] = entry_id

        def _call_one(method: str, params: dict[str, Any]) -> tuple[dict[str, Any] | None, plugin_rpc.PluginRpcError | None]:
            try:
                res = mgr.supervisor.call(pid, method, params, timeout=15.0, is_write=False)
                return (res if isinstance(res, dict) else {}), None
            except plugin_rpc.PluginRpcError as exc:
                return None, exc

        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="im-search-fb") as pool:
            f_contacts = pool.submit(_call_one, "im.contacts_search", contacts_params)
            f_chats = pool.submit(_call_one, "im.chats_search", chats_params)
            c_res, c_err = f_contacts.result()
            g_res, g_err = f_chats.result()

        soft_codes = (plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED)
        if c_res is None and g_res is None:
            first_err = c_err or g_err
            assert first_err is not None
            if first_err.code in soft_codes:
                err_data = {"ok": False, **self._extract_error_fields(first_err, redactor)}
                return err_data["error_text"], err_data, False
            raise ValueError(redactor.sanitize(str(first_err)).replace(plugin_logs.REDACTED, "***")) from first_err

        c_dict = c_res if isinstance(c_res, dict) else {}
        g_dict = g_res if isinstance(g_res, dict) else {}
        c_more = bool(c_dict.get("has_more"))
        g_more = bool(g_dict.get("has_more"))
        merged: dict[str, Any] = {
            "contacts": list(c_dict["contacts"]) if isinstance(c_dict.get("contacts"), list) else [],
            "chats": list(g_dict["chats"]) if isinstance(g_dict.get("chats"), list) else [],
            "messages": [],
            "fallback": True,
            "has_more": c_more or g_more,
        }
        c_notice = c_dict.get("index_delay_notice")
        g_notice = g_dict.get("index_delay_notice")
        notice = c_notice if isinstance(c_notice, str) and c_notice.strip() else g_notice
        if isinstance(notice, str) and notice.strip():
            merged["index_delay_notice"] = notice
        sanitized = self._sanitize_workbench_tree(merged, redactor)
        assert isinstance(sanitized, dict)
        bounded = self._enforce_workbench_result_budget("im_search", sanitized, IM_SEARCH_ALL_MAX_BYTES)
        return "已拉取 im_search", bounded, False

    def _act_im_search(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        rpc_method, timeout, max_bytes = WORKBENCH_RPC_SPEC["im_search"]
        _, entry = self._resolve_workbench_entry(mgr, pid, entry_id=clean.get("entry_id", ""), template="im_chat")
        filtered = any(key in clean for key in ("sender_ids", "time_from", "time_to", "attachment_types"))
        if filtered and not entry.capabilities_dict().get(IM_OPTION_CAPABILITY["filters"][0]):
            data = {"ok": False, "error_code": "unsupported", "error_text": IM_OPTION_CAPABILITY["filters"][1]}
            return data["error_text"], data, False
        rpc_params = {
            k: v
            for k, v in clean.items()
            if k not in ("action", "plugin_id", "entry_id") and v not in ("", None)
        }
        if clean.get("entry_id"):
            rpc_params["entry_id"] = entry.id
        redactor = mgr.supervisor.log_ring(pid)
        try:
            resp = mgr.supervisor.call(pid, rpc_method, rpc_params, timeout=timeout, is_write=False)
        except plugin_rpc.PluginRpcError as exc:
            if exc.code == plugin_rpc.ERR_METHOD_NOT_FOUND and filtered:
                data = {"ok": False, "error_code": "unsupported", "error_text": IM_OPTION_CAPABILITY["filters"][1]}
                return data["error_text"], data, False
            if exc.code == plugin_rpc.ERR_METHOD_NOT_FOUND:
                return self._fallback_im_search(mgr, pid, entry.id if clean.get("entry_id") else "", clean, redactor)
            if exc.code in (plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED):
                err_data = {"ok": False, **self._extract_error_fields(exc, redactor)}
                return err_data["error_text"], err_data, False
            raise ValueError(redactor.sanitize(str(exc)).replace(plugin_logs.REDACTED, "***")) from exc
        if not isinstance(resp, dict):
            raise ValueError(f"{rpc_method} 返回格式异常")
        sanitized = self._sanitize_workbench_tree(resp, redactor)
        assert isinstance(sanitized, dict)
        if isinstance(sanitized.get("messages"), list):
            sanitized["messages"] = [_im_search_hit(hit) for hit in sanitized["messages"]]
        bounded = self._enforce_workbench_result_budget("im_search", sanitized, max_bytes)
        return "已拉取 im_search", bounded, False

    def _act_im_read(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        action = clean["action"]
        pid = clean["plugin_id"]
        rpc_method, timeout, max_bytes = WORKBENCH_RPC_SPEC[action]
        _, entry = self._resolve_workbench_entry(mgr, pid, entry_id=clean.get("entry_id", ""), template="im_chat")
        if action in ("im_threads", "im_thread_messages") and not entry.capabilities_dict().get("topic_threads"):
            data = {"ok": False, "error_code": "unsupported", "error_text": "这个聊天插件暂不支持话题群模式"}
            return data["error_text"], data, False
        rpc_params = {
            k: v
            for k, v in clean.items()
            if k not in ("action", "plugin_id", "entry_id") and v not in ("", None)
        }
        if clean.get("entry_id"):
            rpc_params["entry_id"] = entry.id
        redactor = mgr.supervisor.log_ring(pid)
        try:
            resp = mgr.supervisor.call(pid, rpc_method, rpc_params, timeout=timeout, is_write=False)
        except plugin_rpc.PluginRpcError as exc:
            if action in ("im_threads", "im_thread_messages") and exc.code == plugin_rpc.ERR_METHOD_NOT_FOUND:
                data = {"ok": False, "error_code": "unsupported", "error_text": "这个聊天插件暂不支持话题群模式"}
                return data["error_text"], data, False
            if exc.code in (plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED):
                err_data = {"ok": False, **self._extract_error_fields(exc, redactor)}
                return err_data["error_text"], err_data, False
            raise ValueError(redactor.sanitize(str(exc)).replace(plugin_logs.REDACTED, "***")) from exc
        if not isinstance(resp, dict):
            raise ValueError(f"{rpc_method} 返回格式异常")
        raw_msgs = resp.get("messages") if action in ("im_messages", "im_thread_messages") and isinstance(resp.get("messages"), list) else None
        raw_threads = resp.get("threads") if action == "im_threads" and isinstance(resp.get("threads"), list) else None
        raw_root_msg = resp.get("root_message") if action == "im_thread_messages" and isinstance(resp.get("root_message"), dict) else None
        sanitized = self._sanitize_workbench_tree(resp, redactor)
        assert isinstance(sanitized, dict)
        if action == "im_messages":
            sanitized["readonly_preserved"] = True
            self._im_page_marks(resp, sanitized, redactor)
            if raw_msgs is not None:
                sanitized["messages"] = [
                    self._sanitize_im_message_item(msg, redactor) if isinstance(msg, dict) else msg
                    for msg in raw_msgs
                ]
            raw_around = sanitized.get("around_pos")
            if raw_around is not None:
                if isinstance(raw_around, int) and not isinstance(raw_around, bool) and raw_around > 0:
                    sanitized["around_pos"] = raw_around
                else:
                    sanitized.pop("around_pos", None)
            raw_anchor = sanitized.get("anchor_msg_id")
            if raw_anchor is not None:
                if isinstance(raw_anchor, str) and raw_anchor.strip():
                    sanitized["anchor_msg_id"] = raw_anchor.strip()
                else:
                    sanitized.pop("anchor_msg_id", None)
            if "has_newer" in sanitized:
                sanitized["has_newer"] = bool(sanitized["has_newer"])
        elif action == "im_threads":
            sanitized["readonly_preserved"] = True
            if raw_threads is not None:
                norm_threads: list[Any] = []
                for raw_th, san_th in zip(raw_threads, sanitized.get("threads") if isinstance(sanitized.get("threads"), list) else raw_threads):
                    if isinstance(raw_th, dict) and isinstance(san_th, dict):
                        item = dict(san_th)
                        if isinstance(raw_th.get("root_message"), dict):
                            item["root_message"] = self._sanitize_im_message_item(raw_th["root_message"], redactor)
                        norm_threads.append(item)
                    else:
                        norm_threads.append(san_th)
                sanitized["threads"] = norm_threads
        elif action == "im_thread_messages":
            sanitized["readonly_preserved"] = True
            self._im_page_marks(resp, sanitized, redactor)
            if raw_root_msg is not None:
                sanitized["root_message"] = self._sanitize_im_message_item(raw_root_msg, redactor)
            if raw_msgs is not None:
                sanitized["messages"] = [
                    self._sanitize_im_message_item(msg, redactor) if isinstance(msg, dict) else msg
                    for msg in raw_msgs
                ]
        elif action == "im_chats":
            raw_pt = sanitized.get("pinned_total")
            if raw_pt is not None:
                if isinstance(raw_pt, int) and not isinstance(raw_pt, bool) and raw_pt >= 0:
                    sanitized["pinned_total"] = raw_pt
                else:
                    sanitized.pop("pinned_total", None)
            if "summary" in sanitized:
                summary = _im_chats_summary(sanitized.pop("summary"))
                if summary:
                    sanitized["summary"] = summary
            # A chat whose latest message lives only inside a thread: its row says so (the page writes 回复话题： before it).
            for rows_key in ("chats", "pinned"):
                for row in sanitized.get(rows_key) if isinstance(sanitized.get(rows_key), list) else ():
                    if isinstance(row, dict) and row.get("last_message_in_thread") is not True:
                        row.pop("last_message_in_thread", None)
        if action in ("im_messages", "im_threads", "im_thread_messages"):
            self._attach_known_images(pid, entry, clean, sanitized)
        if action in ("im_messages", "im_thread_messages"):
            self._attach_topics(pid, clean, sanitized)
        bounded = self._enforce_workbench_result_budget(action, sanitized, max_bytes)
        return f"已拉取 {action}", bounded, False

    def _attach_known_images(self, pid: str, entry, clean: dict[str, Any], sanitized: dict[str, Any]) -> None:
        """The ids the page already has for the pictures, avatars and emoji of a page of messages, put on them in place
        (web_plugin_images.attach); the pictures and avatars it does not have yet are prewarmed, the newest first."""
        shown = [sanitized.get(key) for key in ("messages", "threads", "root_message") if sanitized.get(key)]
        seen = web_plugin_images.found(shown)
        caps = entry.capabilities_dict()
        pictures = self.images.known(pid, "thumb", seen.pictures) if caps.get("media_read") and seen.pictures else {}
        avatars = self.images.known(pid, "avatar", seen.avatars) if caps.get("avatars") and seen.avatars else {}
        emojis = self.images.known(pid, "emoji", seen.emojis) if caps.get("emoji_assets") and seen.emojis else {}
        web_plugin_images.attach(shown, pictures, avatars, emojis)
        cold = {key: where for key, where in seen.pictures.items() if key not in pictures} if caps.get("media_read") else {}
        faces = [key for key in seen.avatars if key not in avatars][:IM_AVATAR_KEYS_MAX] if caps.get("avatars") else []
        chat_id = clean.get("chat_id") or ""
        if (cold or faces) and chat_id and self.put_image is not None:
            self.prewarm.want(pid, clean.get("entry_id") or "", chat_id, cold, faces)

    def _attach_topics(self, pid: str, clean: dict[str, Any], sanitized: dict[str, Any]) -> None:
        """``covey_topic`` ({key, number, state, tone, can_open}) on the owner's own messages of a page that started a 直答话题
        (the ``/agent …`` he typed in the chat) or went out as its answer (app/turns/saved_send.py notes those): the page shows the
        topic's state under them and opens the topic beside the chat. Read only: one alias file a message of the owner's
        (core/topics.py message_topic, no lock), keyed as the plugin's channel keys what comes in (core/channel_ids.py: the channel,
        the account it is logged in as, the plugin's own ids); a topic's state is the web page's (Collector.tone, 状态词 of
        core/look.py), its result counted as seen since the answer is right there in the chat. ``can_open`` says the page may fetch
        it (app/web/web_ops.py topic_fetch: core/agent_command.py outside_chat). No channel of the plugin running, no mark."""
        chat_id = clean.get("chat_id") or ""
        channels = getattr(self.runtime, "channels", None)
        # Channels before the state directory: with none running there is nothing to mark, and an extension's own
        # WebPlugins is built on just {features, runtime}, an env with no state_dir.
        if not chat_id or channels is None or not self.env.state_dir:
            return
        adapter = next((each for each in channels.list_channels() if getattr(each, "plugin_id", "") == pid), None)
        if adapter is None:
            return
        state = Path(self.env.state_dir)
        slug, account = adapter.channel_id, adapter.status().account_id
        try:
            space = channel_ids.make_chat_id(slug, account, chat_id)
        except ValueError:
            return
        rows = [*(sanitized.get("messages") if isinstance(sanitized.get("messages"), list) else ()),
                *([sanitized["root_message"]] if isinstance(sanitized.get("root_message"), dict) else ())]
        marks: dict[str, dict[str, Any] | None] = {}
        for msg in rows:
            sender = msg.get("sender") if isinstance(msg, dict) else None
            if not isinstance(sender, dict) or sender.get("is_self") is not True or not isinstance(msg.get("msg_id"), str):
                continue
            try:
                topic = message_topic(state, space, channel_ids.make_message_id(slug, account, msg["msg_id"]))
            except ValueError:
                continue
            if topic and topic not in marks:
                marks[topic] = self._topic_mark(state, topic)
            if topic and marks[topic] is not None:
                msg["covey_topic"] = marks[topic]

    @staticmethod
    def _topic_mark(state: Path, topic: str) -> dict[str, Any] | None:
        """A topic's ``covey_topic``: its key, T number, state word and tone (core/look.py STATES), and whether the page may open it."""
        data = file_cache.read_object_cached(topic_file(state, topic), copy_result=False)
        if not data:
            return None
        records = sorted((record for _, record in directory_store(records_dir(state)).query(topic_id=topic, readonly=True)),
                         key=board_read.job_number)
        questions = [row for _, row in directory_store(state / "questions").query(topic_id=topic, readonly=True)]
        latest = next((record for record in reversed(records) if not board_read.unrun(record)), None)
        tone = Collector.tone(records, latest, questions, False, None)
        number = data.get("topic_number")
        return {"key": topic, "number": number if isinstance(number, int) and not isinstance(number, bool) and number > 0 else 0,
                "state": look.word(tone), "tone": tone, "can_open": bool(agent_command.outside_chat(data))}

    def _act_im_media(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """A chat picture or file on the web page: the plugin saves it in its own data directory (``im.media``), the Bridge
        reads it there without trusting the path (core/plugin_media.py) and pushes it to the page's image or chunked-upload
        channel; the receipt carries only the web id and metadata, never the plugin's local path.

        A picture goes up at the size the page asks for (``variant``: ``thumb`` for a bubble, ``full`` when the owner opens it).
        One the page already has as that size (web_plugin_images: by its resource key, not its message) is answered without the
        plugin; one being fetched now (the prewarm) is waited for. ``stale_image_id``: the page could not get that id (410 or 404),
        so the ledger forgets it and the picture goes up again. A page that does not say a size (data contract < 91) opens the
        full size by the bubble's id: it gets the original's thumbnail now and its full size behind it, as before."""
        mgr = self.manager()
        pid = clean["plugin_id"]
        kind = clean["kind"]
        rpc_method, timeout, max_bytes = WORKBENCH_RPC_SPEC["im_media"]
        _, entry = self._resolve_workbench_entry(mgr, pid, entry_id=clean.get("entry_id", ""), template="im_chat")
        caps = entry.capabilities_dict()
        if kind in IM_MEDIA_FILE_KINDS:
            if not caps.get("media_file_read"):
                words = "这个聊天插件不支持在网页里下载文件" if kind == "file" else "这个聊天插件不支持在网页里播放语音和视频"
                data = {"ok": False, "error_code": "unsupported", "error_text": words}
                return data["error_text"], data, False
            if self.put_file is None:
                raise ValueError("网页文件通道还没准备好，稍后再试")
            return self._im_media_file(mgr, pid, clean)
        if not caps.get("media_read"):
            data = {"ok": False, "error_code": "unsupported", "error_text": "这个聊天插件不支持在网页里看图"}
            return data["error_text"], data, False
        if self.put_image is None:
            raise ValueError("网页图片通道还没准备好，稍后再试")
        rkey = clean["resource_key"]
        # compat: pages of data contract < 91 say no variant: the original, its thumbnail now and the full size behind it.
        legacy = "variant" not in clean
        variant = "full" if legacy else clean["variant"]
        stale = clean.get("stale_image_id", "")
        if stale:
            self.images.forget(stale)
        flight = (pid, variant, rkey)
        with self._lock:
            self._media_busy += 1
        mine = None
        try:
            if not stale:
                known = self.images.known(pid, variant, [rkey]).get(rkey)
                if known is None:
                    mine = self.flights.claim(flight)
                    if mine is None:  # The prewarm is fetching it: its answer, not a second download.
                        self.flights.wait(flight, web_plugin_images.FLIGHT_WAIT_SECONDS)
                        known = self.images.known(pid, variant, [rkey]).get(rkey)
                if known is not None:
                    return "已取到图片", {"image_id": known["id"], "w": known["w"], "h": known["h"]}, False
            params = {**{name: clean[name] for name in ("chat_id", "msg_id", "resource_key", "kind")}, "variant": variant}
            redactor = mgr.supervisor.log_ring(pid)
            try:
                resp = mgr.supervisor.call(pid, rpc_method, params, timeout=timeout, is_write=False)
            except plugin_rpc.PluginRpcError as exc:
                if exc.code in (plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED):
                    err_data = {"ok": False, **self._extract_error_fields(exc, redactor)}
                    return err_data["error_text"], err_data, False
                raise ValueError(redactor.sanitize(str(exc)).replace(plugin_logs.REDACTED, "***")) from exc
            if not isinstance(resp, dict) or _json_bytes(resp) > max_bytes:
                raise ValueError(f"{rpc_method} 返回格式异常")
            try:
                shown = self._show_picture(mgr, pid, rkey, variant, resp, full_later=legacy)
            except TimeoutError:
                data = {"ok": False, "error_code": "rate_limited", "error_text": "图片正在排队上传，稍后再看", "retry_after_seconds": 3}
                return data["error_text"], data, False
            return "已取到图片", {"image_id": shown["id"], "w": shown["w"], "h": shown["h"], "mime": shown["mime"]}, False
        finally:
            if mine is not None:
                self.flights.release(flight, mine)
            with self._lock:
                self._media_busy -= 1

    def _show_picture(
        self, mgr: PluginManager, pid: str, rkey: str, variant: str, resp: dict[str, Any], full_later: bool = False
    ) -> dict[str, Any]:
        """The picture an ``im.media`` answer (``resp``) saved, read from the plugin's data directory and put on the page at
        ``variant`` size (``full_later``: its thumbnail now, the full size behind it), noted as that resource's: put_bytes'
        answer. ValueError when it cannot be shown, TimeoutError while another upload holds the images."""
        try:
            picture, mime = plugin_media.read_picture(mgr.paths.plugin_data_dir(pid), resp.get("file_path"), plugin_media.MAX_BYTES)
        except plugin_media.MediaRefused as exc:
            self.runtime.log(f"plugin {pid} im.media refused: {exc}")
            raise ValueError(f"图片没取到：{exc}") from None
        claimed = resp.get("size_bytes")
        if isinstance(claimed, int) and not isinstance(claimed, bool) and claimed != len(picture):
            raise ValueError("图片大小和插件说的不一致")
        try:
            if full_later:
                shown = self.put_image(picture, mime, full=False, full_later=True)
            else:
                shown = self.put_image(picture, mime, full=variant == "full")
        except ValueError as exc:
            self.runtime.log(f"plugin {pid} im.media picture not shown: {exc}")
            raise ValueError("这张图网页上显示不了，到原应用里看") from None
        shown = {**shown, "mime": shown.get("mime") or mime}
        for size in (("thumb", "full") if full_later else (variant,)):  # The full size is the original's, on the page soon.
            self.images.note(pid, size, {rkey: shown})
        return shown

    def _im_media_file(self, mgr: PluginManager, pid: str, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """A chat file, voice message or video (im_media kind ``file``, ``audio``, ``media``) through the page's chunked
        uploads. A voice message or video whose type the page plays inline (IM_INLINE_MEDIA_MIMES, at most
        IM_INLINE_MEDIA_MAX_BYTES) is ``playable``: the page plays it from /api/uploads/:id/download?inline=1; any other is
        downloaded as a file. A type the plugin does not say is guessed from the file name for those two."""
        rpc_method, _, max_bytes = WORKBENCH_RPC_SPEC["im_media"]
        params = {name: clean[name] for name in ("chat_id", "msg_id", "resource_key", "kind")}
        redactor = mgr.supervisor.log_ring(pid)
        try:
            resp = mgr.supervisor.call(pid, rpc_method, params, timeout=IM_MEDIA_FILE_TIMEOUT, is_write=False)
        except plugin_rpc.PluginRpcError as exc:
            if exc.code in (plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED):
                err_data = {"ok": False, **self._extract_error_fields(exc, redactor)}
                return err_data["error_text"], err_data, False
            raise ValueError(redactor.sanitize(str(exc)).replace(plugin_logs.REDACTED, "***")) from exc
        if not isinstance(resp, dict) or _json_bytes(resp) > max_bytes:
            raise ValueError(f"{rpc_method} 返回格式异常")
        try:
            raw_bytes = plugin_media.read_file(mgr.paths.plugin_data_dir(pid), resp.get("file_path"), plugin_media.MAX_BYTES)
        except plugin_media.MediaRefused as exc:
            self.runtime.log(f"plugin {pid} im.media file refused: {exc}")
            raise ValueError(f"文件没取到：{exc}") from None
        claimed = resp.get("size_bytes")
        if isinstance(claimed, int) and not isinstance(claimed, bool) and claimed != len(raw_bytes):
            raise ValueError("文件大小和插件说的不一致")
        raw_name = resp.get("file_name") if isinstance(resp.get("file_name"), str) else ""
        if not raw_name.strip():
            raw_name = Path(str(resp.get("file_path") or "file")).name
        raw_mime_str = str(resp.get("mime_type") or "").strip()
        if not raw_mime_str and clean["kind"] != "file":
            raw_mime_str = mimetypes.guess_type(raw_name)[0] or ""
        raw_mime = raw_mime_str if raw_mime_str and len(raw_mime_str) <= 128 else "application/octet-stream"
        uploaded = self.put_file(raw_bytes, web_files.safe_name(raw_name, raw_mime), raw_mime)
        out = {
            "file_id": uploaded["id"],
            "name": uploaded["name"],
            "mime": uploaded["mime"],
            "size": uploaded["size"],
        }
        if clean["kind"] == "file":
            return "已取到文件", out, False
        base_mime = str(uploaded["mime"]).split(";", 1)[0].strip().lower()
        if base_mime in IM_INLINE_MEDIA_MIMES and 0 < int(uploaded["size"]) <= IM_INLINE_MEDIA_MAX_BYTES:
            out["playable"] = True
        return ("已取到语音" if clean["kind"] == "audio" else "已取到视频"), out, False

    def _prewarm_picture(self, task: web_plugin_images.Picture) -> None:
        """One picture of a page of messages the page does not have yet (web_plugin_images.Prewarm), fetched and sent up as a
        thumbnail before the page asks; the page's own fetch of it meanwhile waits for this one (``flights``)."""
        flight = (task.plugin_id, "thumb", task.resource_key)
        if self.images.known(task.plugin_id, "thumb", [task.resource_key]):
            return
        mine = self.flights.claim(flight)
        if mine is None:
            return
        try:
            mgr = self.manager()
            _, entry = self._resolve_workbench_entry(mgr, task.plugin_id, entry_id=task.entry_id, template="im_chat")
            if not entry.capabilities_dict().get("media_read") or self.put_image is None:
                return
            params = {"chat_id": task.chat_id, "msg_id": task.msg_id, "resource_key": task.resource_key, "kind": task.kind,
                      "variant": "thumb"}
            rpc_method, timeout, max_bytes = WORKBENCH_RPC_SPEC["im_media"]
            try:
                resp = mgr.supervisor.call(task.plugin_id, rpc_method, params, timeout=timeout, is_write=False)
            except plugin_rpc.PluginRpcError as exc:
                if exc.code in (plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED):
                    gone = self.prewarm.drop_plugin(task.plugin_id)  # It said wait: the page asks itself later, as before.
                    self.runtime.log(f"plugin {task.plugin_id} prewarm stopped ({exc.kind or exc.code}), {gone} left to the page")
                    return
                raise
            if isinstance(resp, dict) and _json_bytes(resp) <= max_bytes:
                self._show_picture(mgr, task.plugin_id, task.resource_key, "thumb", resp)
        finally:
            self.flights.release(flight, mine)

    def _prewarm_avatars(self, task: web_plugin_images.Avatars) -> None:
        """The avatars of a page of messages the page does not have yet, one ``im.avatars`` batch before the page asks."""
        wanted = [key for key in task.keys if key not in self.images.known(task.plugin_id, "avatar", task.keys)]
        if wanted:
            self._act_im_avatars({"action": "im_avatars", "plugin_id": task.plugin_id, "entry_id": task.entry_id,
                                  "keys": wanted[:IM_AVATAR_KEYS_MAX]})

    def _act_im_avatars(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """Avatars on the chat page, a batch at a time: the plugin saves each picture in its own data directory (``im.avatars``
        answers ``{avatars: [{key, file_path, size_bytes?}]}``), the Bridge reads them there the way ``im.media`` pictures are read
        and puts them through the page's image channel. The receipt maps each key to an image id; keys without a picture come back
        in ``missing`` so the page keeps the letter avatar."""
        mgr = self.manager()
        pid = clean["plugin_id"]
        rpc_method, timeout, max_bytes = WORKBENCH_RPC_SPEC["im_avatars"]
        _, entry = self._resolve_workbench_entry(mgr, pid, entry_id=clean.get("entry_id", ""), template="im_chat")
        if not entry.capabilities_dict().get("avatars"):
            data = {"ok": False, "error_code": "unsupported", "error_text": "这个聊天插件不提供头像"}
            return data["error_text"], data, False
        if self.put_image is None:
            raise ValueError("网页图片通道还没准备好，稍后再试")
        wanted: list[str] = list(clean["keys"])
        # The avatars the page already has (by key) are not asked of the plugin again, nor sent up again.
        shown: dict[str, str] = {key: hit["id"] for key, hit in self.images.known(pid, "avatar", wanted).items()}
        asked = [key for key in wanted if key not in shown]
        if asked:
            redactor = mgr.supervisor.log_ring(pid)
            try:
                resp = mgr.supervisor.call(pid, rpc_method, {"keys": asked}, timeout=timeout, is_write=False)
            except plugin_rpc.PluginRpcError as exc:
                if exc.code in (plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED):
                    err_data = {"ok": False, **self._extract_error_fields(exc, redactor)}
                    return err_data["error_text"], err_data, False
                raise ValueError(redactor.sanitize(str(exc)).replace(plugin_logs.REDACTED, "***")) from exc
            rows = resp.get("avatars") if isinstance(resp, dict) and _json_bytes(resp) <= max_bytes else None
            if not isinstance(rows, list):
                raise ValueError(f"{rpc_method} 返回格式异常")
            got = self._show_plugin_thumbs(mgr, pid, rpc_method, rows, asked)
            self.images.note(pid, "avatar", {key: {"id": image_id} for key, image_id in got.items()})
            shown.update(got)
        missing = [key for key in wanted if key not in shown]
        avatars = [{"key": key, "image_id": shown[key]} for key in wanted if key in shown]
        return f"已取到 {len(shown)} 个头像", {"avatars": avatars, "missing": missing}, False

    def _show_plugin_thumbs(
        self, mgr: PluginManager, pid: str, rpc_method: str, rows: list[Any], wanted: list[str]
    ) -> dict[str, str]:
        """Small pictures a plugin saved in its own data directory (``[{key, file_path, size_bytes?}]``, avatars and emoji),
        read there without trusting the path the way ``im.media`` pictures are read and sent up as thumbnails only: the page's
        small-picture batch keeps those of at most 32 KiB in its database next to its hot cache, so no proxy endpoint is needed.
        Returns key → web image id for the keys asked for and shown, in the plugin's order; rows for keys not asked are ignored."""
        data_dir = mgr.paths.plugin_data_dir(pid)
        shown: dict[str, str] = {}
        if self.put_image_files is not None:
            file_items: list[tuple[str, str, int, int]] = []
            seen_keys: set[str] = set()
            for row in rows:
                key = row.get("key") if isinstance(row, dict) else None
                if not isinstance(key, str) or key not in wanted or key in seen_keys:
                    continue
                seen_keys.add(key)
                try:
                    safe_path, size, mtime_ns = plugin_media.inspect_file(data_dir, row.get("file_path"), plugin_media.MAX_BYTES)
                except plugin_media.MediaRefused as exc:
                    self.runtime.log(f"plugin {pid} {rpc_method} refused one: {exc}")
                    continue
                file_items.append((key, safe_path, size, mtime_ns))
            if file_items:
                try:
                    uploaded = self.put_image_files(
                        [
                            (safe_path, size, mtime_ns, lambda p=safe_path: plugin_media.read_picture(data_dir, p, plugin_media.MAX_BYTES))
                            for _, safe_path, size, mtime_ns in file_items
                        ],
                        thumb_only=True,
                    )
                except TimeoutError:
                    uploaded = []
                for (key, _, _, _), image in zip(file_items, uploaded):
                    if isinstance(image, dict) and image.get("id"):
                        shown[key] = str(image["id"])
            return shown
        loaded: list[tuple[str, bytes, str]] = []
        seen_keys = set()
        for row in rows:
            key = row.get("key") if isinstance(row, dict) else None
            if not isinstance(key, str) or key not in wanted or key in seen_keys:
                continue
            seen_keys.add(key)
            try:
                picture, mime = plugin_media.read_picture(data_dir, row.get("file_path"), plugin_media.MAX_BYTES)
            except plugin_media.MediaRefused as exc:
                self.runtime.log(f"plugin {pid} {rpc_method} refused one: {exc}")
                continue
            loaded.append((key, picture, mime))
        if loaded and self.put_images_batch is not None:
            try:
                uploaded = self.put_images_batch([(pic, mime) for _, pic, mime in loaded], thumb_only=True)
            except TimeoutError:
                uploaded = []
            for (key, _, _), image in zip(loaded, uploaded):
                if isinstance(image, dict) and image.get("id"):
                    shown[key] = str(image["id"])
            return shown
        for key, picture, mime in loaded:
            try:
                image = self.put_image(picture, mime)
            except TimeoutError:
                break  # The image channel is busy: the rest come back as missing and the page asks again later.
            except ValueError as exc:
                self.runtime.log(f"plugin {pid} {rpc_method} picture not shown: {exc}")
                continue
            shown[key] = str(image["id"])
        return shown

    def _im_capable_entry(self, mgr: PluginManager, clean: dict[str, Any]) -> plugin_manifest.WorkbenchEntrySpec | None:
        """The ``im_chat`` entry an op names when it declares the capability its action needs (IM_ACTION_CAPABILITY), else None."""
        _, entry = self._resolve_workbench_entry(mgr, clean["plugin_id"], entry_id=clean.get("entry_id", ""), template="im_chat")
        assert isinstance(entry, plugin_manifest.WorkbenchEntrySpec)
        capability, _ = IM_ACTION_CAPABILITY[clean["action"]]
        return entry if entry.capabilities_dict().get(capability) else None

    @staticmethod
    def _im_unsupported(action: str) -> dict[str, Any]:
        """What the page gets when the plugin does not declare or implement an action: reads and own-message writes an
        ``ok: false``, a forward the three-state send receipt (nothing went out)."""
        words = IM_ACTION_CAPABILITY[action][1]
        if action == "im_forward":
            return {"outcome": "NOT_SENT", "retryable": False, "error_code": "unsupported", "error_text": words}
        return {"ok": False, "error_code": "unsupported", "error_text": words}

    def _call_im_read(
        self, mgr: PluginManager, clean: dict[str, Any], entry: plugin_manifest.WorkbenchEntrySpec, params: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The read RPC of ``clean['action']``: ``(answer, None)``, or ``(None, data for the page)`` when the plugin lacks the
        method, the login, the scope or the quota; any other failure fails the op with the plugin's words, redacted."""
        pid = clean["plugin_id"]
        rpc_method, timeout, _ = WORKBENCH_RPC_SPEC[clean["action"]]
        if clean.get("entry_id"):
            params = {**params, "entry_id": entry.id}
        redactor = mgr.supervisor.log_ring(pid)
        try:
            resp = mgr.supervisor.call(pid, rpc_method, params, timeout=timeout, is_write=False)
        except plugin_rpc.PluginRpcError as exc:
            if exc.code == plugin_rpc.ERR_METHOD_NOT_FOUND:
                return None, self._im_unsupported(clean["action"])
            if exc.code in (plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED):
                return None, {"ok": False, **self._extract_error_fields(exc, redactor)}
            raise ValueError(redactor.sanitize(str(exc)).replace(plugin_logs.REDACTED, "***")) from exc
        if not isinstance(resp, dict):
            raise ValueError(f"{rpc_method} 返回格式异常")
        return resp, None

    def _act_im_merge_forward(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """The messages inside one merge-forwarded message (``im.merge_forward``), each cleaned like a chat message; a nested
        merge-forward stays a summary card the page opens with another ``im_merge_forward``."""
        mgr = self.manager()
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(clean["action"])
            return data["error_text"], data, False
        resp, failed = self._call_im_read(mgr, clean, entry, {"chat_id": clean["chat_id"], "msg_id": clean["msg_id"]})
        if failed is not None:
            return failed["error_text"], failed, False
        assert resp is not None
        raw_msgs = resp.get("messages")
        if not isinstance(raw_msgs, list):
            raise ValueError("im.merge_forward 返回格式异常")
        redactor = mgr.supervisor.log_ring(clean["plugin_id"])
        out: dict[str, Any] = {
            "messages": [self._sanitize_im_message_item(msg, redactor) for msg in raw_msgs if isinstance(msg, dict)],
        }
        title = resp.get("title")
        if isinstance(title, str) and title.strip():
            out["title"] = _clip_chars(redactor.sanitize(title).replace(plugin_logs.REDACTED, "***"), 120)
        for flag in ("truncated", "depth_limited"):
            if resp.get(flag) is True:
                out[flag] = True
        # The pictures inside (a card's image blocks too) get the ids the page already has, as a page of the chat's messages does.
        self._attach_known_images(clean["plugin_id"], entry, clean, out)
        bounded = self._enforce_workbench_result_budget("im_merge_forward", out, WORKBENCH_RPC_SPEC["im_merge_forward"][2])
        bounded.pop("has_more", None)  # No next page here: what did not fit is ``truncated`` and stays in the original app.
        return f"已展开 {len(bounded['messages'])} 条合并转发里的消息", bounded, False

    def _act_im_emojis(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """Emoji pictures by key (the ``key`` of reactions and of ``emotion`` spans), a batch at a time: the plugin saves each in
        its own data directory (``im.emojis`` answers ``{emojis: [{key, file_path, size_bytes?, label?}]}``) and they go up the
        avatars' small-picture way. The receipt maps each key to an image id; keys without a picture come back in ``missing`` so
        the page keeps the plain emoji or the label."""
        mgr = self.manager()
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(clean["action"])
            return data["error_text"], data, False
        if self.put_image is None:
            raise ValueError("网页图片通道还没准备好，稍后再试")
        wanted: list[str] = list(clean["keys"])
        resp, failed = self._call_im_read(mgr, clean, entry, {"keys": wanted})
        if failed is not None:
            return failed["error_text"], failed, False
        assert resp is not None
        rpc_method, _, max_bytes = WORKBENCH_RPC_SPEC["im_emojis"]
        rows = resp.get("emojis")
        if not isinstance(rows, list) or _json_bytes(resp) > max_bytes:
            raise ValueError(f"{rpc_method} 返回格式异常")
        pid = clean["plugin_id"]
        redactor = mgr.supervisor.log_ring(pid)
        labels: dict[str, str] = {}
        for row in rows:
            if isinstance(row, dict) and row.get("key") in wanted and isinstance(row.get("label"), str) and row["label"].strip():
                labels.setdefault(row["key"], _clip_chars(redactor.sanitize(row["label"]).replace(plugin_logs.REDACTED, "***"), IM_EMOJI_LABEL_MAX_CHARS))
        shown = self._show_plugin_thumbs(mgr, pid, rpc_method, rows, wanted)
        self.images.note(pid, "emoji", {key: {"id": image_id} for key, image_id in shown.items()})
        emojis = [
            {"key": key, "image_id": image_id, **({"label": labels[key]} if key in labels else {})}
            for key, image_id in shown.items()
        ]
        missing = [key for key in wanted if key not in shown]
        return f"已取到 {len(emojis)} 个表情", {"emojis": emojis, "missing": missing}, False

    def _act_im_read_state(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """Read-only read receipts (``im.read_state``): per message how many read it (``msg_ids``) and, for one message
        (``detail_msg_id``), who read it and who has not yet, a page at a time. The plugin must answer from what the platform
        already reports and never send a read receipt of the owner's own."""
        mgr = self.manager()
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(clean["action"])
            return data["error_text"], data, False
        params = {k: clean[k] for k in ("chat_id", "msg_ids", "detail_msg_id", "cursor") if clean.get(k)}
        resp, failed = self._call_im_read(mgr, clean, entry, params)
        if failed is not None:
            return failed["error_text"], failed, False
        assert resp is not None
        redactor = mgr.supervisor.log_ring(clean["plugin_id"])
        out: dict[str, Any] = {}
        if clean.get("msg_ids") and isinstance(resp.get("states"), list):
            asked = set(clean["msg_ids"])
            states: list[dict[str, Any]] = []
            for row in resp["states"]:
                state = _im_read_state(row)
                msg_id = row.get("msg_id") if isinstance(row, dict) else None
                if state is not None and isinstance(msg_id, str) and msg_id in asked:
                    asked.discard(msg_id)
                    states.append({"msg_id": msg_id, **state})
            out["states"] = states
        if clean.get("detail_msg_id"):
            for key in ("read_users", "unread_users"):
                if isinstance(resp.get(key), list):
                    users = [user for user in (_im_read_user(row, redactor) for row in resp[key]) if user is not None]
                    if len(users) > IM_READ_USERS_MAX:
                        users = users[:IM_READ_USERS_MAX]
                        out["truncated"] = True  # The rest are on the plugin's next page or in the original app.
                    out[key] = users
            next_cursor = resp.get("next_cursor")
            if isinstance(next_cursor, str) and next_cursor.strip() and len(next_cursor) <= 256:
                out["next_cursor"] = next_cursor.strip()
            if resp.get("has_more") is True:
                out["has_more"] = True
        max_bytes = WORKBENCH_RPC_SPEC["im_read_state"][2]
        while _json_bytes(out) > max_bytes:
            longest = max(("unread_users", "read_users", "states"), key=lambda k: len(out.get(k) or ()))
            if not out.get(longest):
                raise ValueError(f"im_read_state 响应超过 {max_bytes // 1024} KB 上限")
            out[longest] = out[longest][:-1]
            out["truncated"] = True
        return "已拉取已读状态", out, False

    def _act_im_forward(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """Forward messages to other chats (``im.forward``), one by one (``single``) or as one merge-forward (``merge``): a write
        with the same three-state receipt as ``im_send``. Never retried by the Bridge; an unclear result is ``UNCERTAIN``."""
        mgr = self.manager()
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(clean["action"])
            return data["error_text"], data, False
        rpc_method, timeout, max_bytes = WORKBENCH_RPC_SPEC["im_forward"]
        params = {k: v for k, v in clean.items() if k not in ("action", "plugin_id", "entry_id") and v not in ("", None)}
        if clean.get("entry_id"):
            params["entry_id"] = entry.id
        redactor = mgr.supervisor.log_ring(clean["plugin_id"])
        try:
            resp = mgr.supervisor.call(clean["plugin_id"], rpc_method, params, timeout=timeout, is_write=True)
        except plugin_rpc.PluginRpcError as exc:
            if exc.code == plugin_rpc.ERR_METHOD_NOT_FOUND:  # The plugin has no such method: nothing went out.
                data = self._im_unsupported("im_forward")
                return data["error_text"], data, False
            return self._send_error_receipt(exc, redactor)
        except Exception as exc:  # noqa: BLE001 - outbound write uncertainty must never claim NOT_SENT
            return self._send_uncertain_receipt(exc, redactor)
        return self._send_receipt("im_forward", resp, redactor, max_bytes)

    def _act_im_own_message(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """Recall (``im.recall``) or edit (``im.edit``) a message the owner sent. The plugin checks the message is the owner's
        and still inside the platform's window, and answers ``{ok, msg_id?, deleted?}`` or ``{ok, msg_id?, message?, is_edited?}``;
        a call that may have gone through without an answer is ``error_code: "uncertain"``, never retried by the Bridge."""
        mgr = self.manager()
        action = clean["action"]
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(action)
            return data["error_text"], data, False
        if clean.get("format") == "markdown" and not entry.capabilities_dict().get(IM_OPTION_CAPABILITY["markdown"][0]):
            data = {"ok": False, "error_code": "unsupported", "error_text": IM_OPTION_CAPABILITY["markdown"][1]}
            return data["error_text"], data, False
        _, _, max_bytes = WORKBENCH_RPC_SPEC[action]
        redactor = mgr.supervisor.log_ring(clean["plugin_id"])
        verb = "撤回" if action == "im_recall" else "编辑"
        resp, failed = self._call_im_ok_write(clean, entry, f"{verb}结果不确定，请到原会话核对后再操作")
        if failed is not None:
            return failed["error_text"], failed, False
        assert resp is not None
        out: dict[str, Any] = {"ok": resp["ok"]}
        for key in ("msg_id", "error_code"):
            if isinstance(resp.get(key), str) and resp[key].strip():
                out[key] = _clip_chars(resp[key], 128)
        if isinstance(resp.get("error_text"), str) and resp["error_text"].strip():
            out["error_text"] = _clip_chars(redactor.sanitize(resp["error_text"]).replace(plugin_logs.REDACTED, "***"), 240)
        if resp["ok"] and action == "im_recall" and resp.get("deleted") is True:
            out["deleted"] = True
        if resp["ok"] and action == "im_edit":
            if resp.get("is_edited") is True:
                out["is_edited"] = True
            if isinstance(resp.get("message"), dict):
                out["message"] = self._sanitize_im_message_item(resp["message"], redactor)
                if _json_bytes(out) > max_bytes:
                    out.pop("message")  # The page refetches the message; the edit itself went through.
        if not resp["ok"] and "error_text" not in out:
            out["error_text"] = f"消息没有{verb}成功"
        if _json_bytes(out) > max_bytes:
            raise ValueError(f"{action} 响应超过 {max_bytes // 1024} KB 上限")
        return (f"消息已{verb}" if out["ok"] else out["error_text"]), out, False

    def _call_im_ok_write(
        self, clean: dict[str, Any], entry: plugin_manifest.WorkbenchEntrySpec, unclear: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The write RPC of ``clean['action']`` that answers ``{ok, ...}`` (recall, edit, pin, mute): ``(answer, None)``, or
        ``(None, data for the page)``: ``unsupported`` without the method, the plugin's own refusal (no login, no scope, rate
        limited, not done) as ``ok: false``, and anything that may have gone through (a timeout, a crash, an answer without a
        boolean ``ok``) as ``error_code: "uncertain"`` saying ``unclear``. Never retried by the Bridge."""
        action, pid = clean["action"], clean["plugin_id"]
        rpc_method, timeout, _ = WORKBENCH_RPC_SPEC[action]
        params = {k: v for k, v in clean.items() if k not in ("action", "plugin_id", "entry_id") and v not in ("", None)}
        if clean.get("entry_id"):
            params["entry_id"] = entry.id
        mgr = self.manager()
        redactor = mgr.supervisor.log_ring(pid)
        uncertain = {"ok": False, "error_code": "uncertain", "error_text": unclear}
        try:
            resp = mgr.supervisor.call(pid, rpc_method, params, timeout=timeout, is_write=True)
        except plugin_rpc.PluginRpcError as exc:
            if exc.code == plugin_rpc.ERR_METHOD_NOT_FOUND:
                return None, self._im_unsupported(action)
            if exc.code in (
                plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED, plugin_rpc.ERR_SEND_NOT_SENT,
            ) or exc.sent == "no":
                return None, {"ok": False, **self._extract_error_fields(exc, redactor)}
            self.runtime.log(f"plugin {pid} {rpc_method} uncertain: {exc.kind or exc.code}")
            return None, uncertain
        except Exception as exc:  # noqa: BLE001 - a write that may have happened must not read as refused
            self.runtime.log(f"plugin {pid} {rpc_method} uncertain: {type(exc).__name__}")
            return None, uncertain
        if not isinstance(resp, dict) or not isinstance(resp.get("ok"), bool):
            self.runtime.log(f"plugin {pid} {rpc_method} uncertain: no ok in the answer")
            return None, uncertain
        return resp, None

    def _act_im_chat_state(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """Pin or unpin (``im.set_pin``), mute or unmute (``im.set_mute``) one chat in the owner's chat list on the platform:
        a write the owner asked for that changes his own list only and never anyone's read state. The plugin answers
        ``{ok, pinned?}`` / ``{ok, muted?}`` (the state now) or ``ok: false`` with why; an unclear result is ``uncertain``."""
        action = clean["action"]
        flag = "pinned" if action == "im_set_pin" else "muted"
        mgr = self.manager()
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(action)
            return data["error_text"], data, False
        verb = ("置顶" if clean[flag] else "取消置顶") if flag == "pinned" else ("打开免打扰" if clean[flag] else "关闭免打扰")
        resp, failed = self._call_im_ok_write(clean, entry, f"{verb}结果不确定，请到原应用里核对后再操作")
        if failed is not None:
            return failed["error_text"], failed, False
        assert resp is not None
        redactor = mgr.supervisor.log_ring(clean["plugin_id"])
        out: dict[str, Any] = {"ok": resp["ok"], "chat_id": clean["chat_id"]}
        if resp["ok"]:
            out[flag] = resp[flag] if isinstance(resp.get(flag), bool) else clean[flag]
            return f"已{verb}", out, False
        code = _key_text(resp.get("error_code"), 64)
        if code:
            out["error_code"] = code
        text, _ = _clean_card_text(resp.get("error_text"), redactor, 240)
        out["error_text"] = text.strip() or f"没有{verb}成功"
        return out["error_text"], out, False

    def _act_im_link_preview(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """Titles and preview cards of the links in messages the page shows (``im.link_preview``), asked when they come into
        view, never by a background sweep. The plugin answers ``{previews: [{url, msg_id?, card}]}``; each card is a summary
        card (variant ``link`` or ``doc``) cleaned as a message's is. Only the links asked for are kept, once; the rest come
        back in ``missing`` so the page keeps the bare link."""
        mgr = self.manager()
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(clean["action"])
            return data["error_text"], data, False
        resp, failed = self._call_im_read(mgr, clean, entry, {"chat_id": clean["chat_id"], "items": clean["items"]})
        if failed is not None:
            return failed["error_text"], failed, False
        assert resp is not None
        if not isinstance(resp.get("previews"), list):
            raise ValueError("im.link_preview 返回格式异常")
        redactor = mgr.supervisor.log_ring(clean["plugin_id"])
        asked = {(item["url"], item.get("msg_id", "")) for item in clean["items"]}
        previews: list[dict[str, Any]] = []
        for row in resp["previews"]:
            if not isinstance(row, dict) or not isinstance(row.get("url"), str):
                continue
            key = (row["url"].strip(), _key_text(row.get("msg_id"), 128))
            card = _normalize_summary_card(row.get("card"), redactor)
            if key not in asked or card is None or card["variant"] not in ("link", "doc"):
                continue
            asked.discard(key)
            previews.append({"url": key[0], **({"msg_id": key[1]} if key[1] else {}), "card": card})
        out: dict[str, Any] = {"previews": previews}
        max_bytes = WORKBENCH_RPC_SPEC["im_link_preview"][2]
        while _json_bytes(out) > max_bytes and out["previews"]:
            dropped = out["previews"].pop()
            asked.add((dropped["url"], dropped.get("msg_id", "")))
            out["truncated"] = True  # The page asks for the rest again when they come into view.
        out["missing"] = [item["url"] for item in clean["items"] if (item["url"], item.get("msg_id", "")) in asked]
        return f"已换到 {len(out['previews'])} 条链接的预览", out, False

    def _act_im_emoji_catalog(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """The emoji panel's groups (``im.emoji_catalog``): ``{groups: [{id, title, emojis: [{key, label}]}]}``, keys the same
        as reactions' (their pictures still come one batch at a time from ``im_emojis``). At most IM_EMOJI_GROUPS_MAX groups
        and IM_EMOJI_CATALOG_KEYS_MAX emoji in all; past either the rest is left out and ``truncated`` says so."""
        mgr = self.manager()
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(clean["action"])
            return data["error_text"], data, False
        resp, failed = self._call_im_read(mgr, clean, entry, {})
        if failed is not None:
            return failed["error_text"], failed, False
        assert resp is not None
        if not isinstance(resp.get("groups"), list):
            raise ValueError("im.emoji_catalog 返回格式异常")
        redactor = mgr.supervisor.log_ring(clean["plugin_id"])
        groups: list[dict[str, Any]] = []
        total, truncated = 0, False
        for raw_group in resp["groups"]:
            if not isinstance(raw_group, dict):
                continue
            gid = _key_text(raw_group.get("id"), 64)
            title, _ = _clean_card_text(raw_group.get("title"), redactor, 40)
            raw_emojis = raw_group.get("emojis") if isinstance(raw_group.get("emojis"), list) else []
            emojis: list[dict[str, str]] = []
            seen: set[str] = set()
            for raw_emoji in raw_emojis:
                key = _key_text(raw_emoji.get("key"), 80) if isinstance(raw_emoji, dict) else ""
                if not key or key in seen:
                    continue
                if total >= IM_EMOJI_CATALOG_KEYS_MAX:
                    truncated = True
                    break
                label, _ = _clean_card_text(raw_emoji.get("label"), redactor, IM_EMOJI_LABEL_MAX_CHARS)
                seen.add(key)
                emojis.append({"key": key, "label": label.strip() or key})
                total += 1
            if not gid or not title.strip() or not emojis:
                continue
            if len(groups) >= IM_EMOJI_GROUPS_MAX:
                truncated = True
                break
            groups.append({"id": gid, "title": title.strip(), "emojis": emojis})
        out: dict[str, Any] = {"groups": groups}
        if truncated:
            out["truncated"] = True
        max_bytes = WORKBENCH_RPC_SPEC["im_emoji_catalog"][2]
        while _json_bytes(out) > max_bytes and out["groups"]:
            out["groups"].pop()
            out["truncated"] = True
        return f"已取到 {sum(len(g['emojis']) for g in out['groups'])} 个表情", out, False

    def _act_im_chat_info(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """One chat's details (``im.chat_info``): ``{chat: {name?, description?, avatar_key?, member_count?, owner_id?,
        owner_name?, announcement?}}``. A text announcement comes as ``text`` (clipped at IM_ANNOUNCEMENT_MAX_CHARS with an
        ellipsis), a document one as its ``url`` only: the plugin must not open the document to read it."""
        mgr = self.manager()
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(clean["action"])
            return data["error_text"], data, False
        resp, failed = self._call_im_read(mgr, clean, entry, {"chat_id": clean["chat_id"]})
        if failed is not None:
            return failed["error_text"], failed, False
        assert resp is not None
        raw = resp.get("chat")
        if not isinstance(raw, dict):
            raise ValueError("im.chat_info 返回格式异常")
        redactor = mgr.supervisor.log_ring(clean["plugin_id"])
        chat: dict[str, Any] = {"chat_id": clean["chat_id"]}
        for key, limit in (("name", 120), ("description", 1000), ("owner_name", 80)):
            text, _ = _clean_card_text(raw.get(key), redactor, limit)
            if text.strip():
                chat[key] = text.strip()
        for key, limit in (("avatar_key", 256), ("owner_id", 128)):
            value = _key_text(raw.get(key), limit)
            if value:
                chat[key] = value
        members = _count(raw.get("member_count"))
        if members is not None:
            chat["member_count"] = members
        notice = raw.get("announcement")
        if isinstance(notice, dict):
            board: dict[str, Any] = {}
            text, _ = _clean_card_text(notice.get("text"), redactor, IM_ANNOUNCEMENT_MAX_CHARS)
            if text.strip():
                board["text"] = text.strip()
            url = _safe_card_url(notice.get("url"))
            if url.lower().startswith(("http://", "https://")):
                board["url"] = url
            if board:
                updated = _count(notice.get("updated_at"))
                if updated is not None:
                    board["updated_at"] = updated
                who, _ = _clean_card_text(notice.get("updater_name"), redactor, 80)
                if who.strip():
                    board["updater_name"] = who.strip()
                chat["announcement"] = board
        if _json_bytes(chat) > WORKBENCH_RPC_SPEC["im_chat_info"][2]:
            raise ValueError(f"im_chat_info 响应超过 {WORKBENCH_RPC_SPEC['im_chat_info'][2] // 1024} KB 上限")
        return "已拉取会话资料", {"chat": chat}, False

    def _act_im_user_profile(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """One person's profile card (``im.user_profile``): ``{profile: {name, en_name?, alias?, avatar_key?, department?,
        job_title?, signature?, status_text?, is_bot?, can_dm?}}``; one without a name is no profile."""
        mgr = self.manager()
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(clean["action"])
            return data["error_text"], data, False
        params = {key: clean[key] for key in ("user_id", "chat_id") if clean.get(key)}
        resp, failed = self._call_im_read(mgr, clean, entry, params)
        if failed is not None:
            return failed["error_text"], failed, False
        assert resp is not None
        raw = resp.get("profile")
        redactor = mgr.supervisor.log_ring(clean["plugin_id"])
        name, _ = _clean_card_text(raw.get("name") if isinstance(raw, dict) else None, redactor, 80)
        if not isinstance(raw, dict) or not name.strip():
            raise ValueError("im.user_profile 返回格式异常")
        profile: dict[str, Any] = {"user_id": clean["user_id"], "name": name.strip()}
        for key, limit in (("en_name", 80), ("alias", 80), ("department", 200), ("job_title", 120), ("signature", 300),
                           ("status_text", 120)):
            text, _ = _clean_card_text(raw.get(key), redactor, limit)
            if text.strip():
                profile[key] = text.strip()
        avatar = _key_text(raw.get("avatar_key"), 256)
        if avatar:
            profile["avatar_key"] = avatar
        for flag in ("is_bot", "can_dm"):
            if isinstance(raw.get(flag), bool):
                profile[flag] = raw[flag]
        return "已拉取资料卡", {"profile": profile}, False

    def _act_im_chat_resources(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """One page of what a chat holds of one kind (``im.chat_resources``): its files, its pictures and videos (``media``), the
        documents or the links sent in it, newest first, optionally only one sender's or between two times. The plugin answers
        ``{items, has_more?, cursor?}``; each item keeps ``msg_id`` (to jump to the message), ``kind`` (IM_RESOURCE_ITEM_KINDS),
        ``title`` and, when it has them, ``sender_id``, ``sender_name``, ``created_at``, ``url`` (http(s) only), ``resource_key``,
        ``thumb_key``, ``size_bytes``, ``mime`` and ``doc_type``. An item without a message id or a title is left out."""
        mgr = self.manager()
        entry = self._im_capable_entry(mgr, clean)
        if entry is None:
            data = self._im_unsupported(clean["action"])
            return data["error_text"], data, False
        params = {key: value for key, value in clean.items()
                  if key not in ("action", "plugin_id", "entry_id") and value not in ("", None)}
        resp, failed = self._call_im_read(mgr, clean, entry, params)
        if failed is not None:
            return failed["error_text"], failed, False
        assert resp is not None
        raw_items = resp.get("items")
        if not isinstance(raw_items, list):
            raise ValueError("im.chat_resources 返回格式异常")
        redactor = mgr.supervisor.log_ring(clean["plugin_id"])
        items: list[dict[str, Any]] = []
        for raw in raw_items[:IM_RESOURCES_MAX]:
            if not isinstance(raw, dict):
                continue
            msg_id = _key_text(raw.get("msg_id"), 128)
            title, _ = _clean_card_text(raw.get("title"), redactor, 200)
            kind = raw.get("kind")
            if not msg_id or not title.strip() or kind not in IM_RESOURCE_ITEM_KINDS:
                continue
            item: dict[str, Any] = {"msg_id": msg_id, "kind": kind, "title": title.strip()}
            for key, limit in (("sender_id", 128), ("resource_key", 256), ("thumb_key", 256), ("mime", 128)):
                value = _key_text(raw.get(key), limit)
                if value:
                    item[key] = value
            name, _ = _clean_card_text(raw.get("sender_name"), redactor, 80)
            if name.strip():
                item["sender_name"] = name.strip()
            for key in ("created_at", "size_bytes"):
                value = _count(raw.get(key))
                if value is not None:
                    item[key] = value
            url = _safe_card_url(raw.get("url"))
            if url.lower().startswith(("http://", "https://")):
                item["url"] = url
            doc_type = raw.get("doc_type")
            if isinstance(doc_type, str) and _DOC_TYPE_RE.fullmatch(doc_type.strip().lower()):
                item["doc_type"] = doc_type.strip().lower()
            items.append(item)
        out: dict[str, Any] = {"kind": clean["kind"], "items": items}
        if len(raw_items) > IM_RESOURCES_MAX or resp.get("has_more") is True:
            out["has_more"] = True
        cursor = _key_text(resp.get("cursor"), 256)
        if cursor and out.get("has_more"):
            out["cursor"] = cursor
        max_bytes = WORKBENCH_RPC_SPEC["im_chat_resources"][2]
        while items and _json_bytes(out) > max_bytes:
            items.pop()
            out["truncated"] = True  # The cursor is past them: the page says some of this page were left out, never silently.
        return f"已拉取 {len(items)} 个会话资源", out, False

    def _sweep_expired_outbound_uploads(self, upload_root: Path) -> None:
        """Remove stale plugin outbound-upload temp folders older than OUTBOUND_UPLOAD_TTL_SECONDS."""
        if not upload_root.is_dir():
            return
        cutoff = time.time() - OUTBOUND_UPLOAD_TTL_SECONDS
        try:
            entries = list(upload_root.iterdir())
        except OSError as exc:
            self.runtime.log(f"plugin outbound-uploads scan failed: {exc}")
            return
        for child in entries:
            try:
                if child.is_dir() and child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
            except OSError as exc:
                self.runtime.log(f"plugin outbound-uploads sweep failed for {child.name}: {exc}")

    def _act_im_write(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        action = clean["action"]
        pid = clean["plugin_id"]
        rpc_method, timeout, max_bytes = WORKBENCH_RPC_SPEC[action]
        _, entry = self._resolve_workbench_entry(mgr, pid, entry_id=clean.get("entry_id", ""), template="im_chat")
        files_req: list[dict[str, Any]] = list(clean.get("files") or ())
        has_text = bool(str(clean.get("text") or "").strip())
        has_topic_title = bool(str(clean.get("topic_title") or "").strip())
        if clean.get("format") == "markdown" and not entry.capabilities_dict().get(IM_OPTION_CAPABILITY["markdown"][0]):
            words = IM_OPTION_CAPABILITY["markdown"][1]
            return words, {"outcome": "NOT_SENT", "retryable": False, "error_code": "unsupported", "error_text": words}, False
        if (has_text or has_topic_title) and not entry.send_text:
            return (
                "该工作台入口未声明发消息能力（send_text）",
                {
                    "outcome": "NOT_SENT",
                    "retryable": False,
                    "error_code": "permission_denied",
                    "error_text": "插件清单未声明 send_text 发消息权限",
                },
                False,
            )
        if files_req and not (entry.send_image or entry.send_file):
            return (
                "该工作台入口未声明发图或发文件能力",
                {
                    "outcome": "NOT_SENT",
                    "retryable": False,
                    "error_code": "permission_denied",
                    "error_text": "插件清单未声明 send_image 或 send_file 权限",
                },
                False,
            )
        rpc_params = {
            k: v
            for k, v in clean.items()
            if k not in ("action", "plugin_id", "entry_id", "files") and v not in ("", None)
        }
        if not has_text:
            rpc_params["text"] = ""
        if clean.get("entry_id"):
            rpc_params["entry_id"] = entry.id

        stage_dir: Path | None = None
        if files_req:
            if self.fetch_upload is None:
                return (
                    "网页附件拉取通道还没准备好",
                    {
                        "outcome": "NOT_SENT",
                        "retryable": True,
                        "error_code": "upload_channel_unavailable",
                        "error_text": "网页附件拉取通道还没准备好，请稍后重试",
                    },
                    False,
                )
            upload_root = mgr.paths.plugin_data_dir(pid) / OUTBOUND_UPLOAD_DIR
            self._sweep_expired_outbound_uploads(upload_root)
            stage_dir = upload_root / f"op-{uuid.uuid4().hex}"
            try:
                upload_root.mkdir(parents=True, exist_ok=True)
                os.chmod(upload_root, 0o700)
                stage_dir.mkdir(parents=True, exist_ok=True)
                os.chmod(stage_dir, 0o700)
                fetched = web_files.fetch(self.fetch_upload, stage_dir, files_req)
                staged_meta: list[dict[str, Any]] = []
                for req_item, item in zip(files_req, fetched):
                    fpath = Path(item.path)
                    os.chmod(fpath, 0o600)
                    raw_bytes = fpath.read_bytes()
                    sniffed = plugin_media.sniff(raw_bytes)
                    kind = "image" if sniffed is not None else "file"
                    if kind == "image" and not entry.send_image:
                        shutil.rmtree(stage_dir, ignore_errors=True)
                        return (
                            "该工作台入口未声明发图片能力（send_image）",
                            {
                                "outcome": "NOT_SENT",
                                "retryable": False,
                                "error_code": "permission_denied",
                                "error_text": "插件清单未声明 send_image 发图片权限",
                            },
                            False,
                        )
                    if kind == "file" and not entry.send_file:
                        shutil.rmtree(stage_dir, ignore_errors=True)
                        return (
                            "该工作台入口未声明发文件能力（send_file）",
                            {
                                "outcome": "NOT_SENT",
                                "retryable": False,
                                "error_code": "permission_denied",
                                "error_text": "插件清单未声明 send_file 发文件权限",
                            },
                            False,
                        )
                    req_mime = str(req_item.get("mime") or "application/octet-stream").strip()
                    mime = sniffed or (req_mime if req_mime and len(req_mime) <= 128 else "application/octet-stream")
                    display_name = _clip_chars(req_item.get("name") or fpath.name, 200)
                    staged_meta.append({
                        "path": str(fpath),
                        "name": display_name,
                        "mime": mime,
                        "size_bytes": len(raw_bytes),
                        "kind": kind,
                        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                    })
                rpc_params["files"] = staged_meta
                timeout = IM_SEND_WITH_FILES_TIMEOUT
            except (ValueError, OSError) as exc:
                shutil.rmtree(stage_dir, ignore_errors=True)
                return (
                    f"附件准备失败：{exc}",
                    {
                        "outcome": "NOT_SENT",
                        "retryable": False,
                        "error_code": "upload_fetch_failed",
                        "error_text": _clip_chars(str(exc), 240),
                    },
                    False,
                )

        redactor = mgr.supervisor.log_ring(pid)
        try:
            resp = mgr.supervisor.call(pid, rpc_method, rpc_params, timeout=timeout, is_write=True)
        except plugin_rpc.PluginRpcError as exc:
            return self._send_error_receipt(exc, redactor)
        except Exception as exc:  # noqa: BLE001 - outbound write uncertainty must never claim NOT_SENT
            return self._send_uncertain_receipt(exc, redactor)
        finally:
            if stage_dir is not None:
                shutil.rmtree(stage_dir, ignore_errors=True)
        return self._send_receipt(action, resp, redactor, max_bytes)

    def _send_error_receipt(
        self, exc: plugin_rpc.PluginRpcError, redactor: plugin_logs.PluginLogRing
    ) -> tuple[str, dict[str, Any], bool]:
        """The three-state receipt of a send-like write (``im_send``, ``im_reply``, ``im_forward``) whose RPC failed: refusals
        the plugin vouches for are ``NOT_SENT``, everything else ``UNCERTAIN`` (the owner checks the chat before sending again)."""
        err_fields = self._extract_error_fields(exc, redactor)
        if exc.code == plugin_rpc.ERR_PERMISSION_DENIED:
            data = {"outcome": "NOT_SENT", "retryable": False, **err_fields, "error_code": "permission_denied"}
            return data["error_text"], data, False
        if exc.code == plugin_rpc.ERR_AUTH_EXPIRED:
            data = {"outcome": "NOT_SENT", "retryable": False, **err_fields, "error_code": "auth_expired"}
            return data["error_text"], data, False
        if exc.code == plugin_rpc.ERR_RATE_LIMITED:
            data = {"outcome": "NOT_SENT", "retryable": True, **err_fields, "error_code": "rate_limited"}
            return data["error_text"], data, False
        if exc.code == plugin_rpc.ERR_SEND_NOT_SENT or exc.sent == "no":
            retryable = bool(exc.data.get("retryable", False))
            data = {"outcome": "NOT_SENT", "retryable": retryable, **err_fields}
            return data["error_text"], data, False
        data = {"outcome": "UNCERTAIN", "retryable": False, **err_fields}
        return "发送状态不确定，请先核对原会话后再决定是否重发", data, False

    @staticmethod
    def _send_uncertain_receipt(exc: Exception, redactor: plugin_logs.PluginLogRing) -> tuple[str, dict[str, Any], bool]:
        text = _clip_chars(redactor.sanitize(str(exc)).replace(plugin_logs.REDACTED, "***"), 240)
        data = {"outcome": "UNCERTAIN", "retryable": False, "error_code": "send_uncertain", "error_text": text}
        return "发送状态不确定，请先核对原会话后再决定是否重发", data, False

    def _send_receipt(
        self, action: str, resp: Any, redactor: plugin_logs.PluginLogRing, max_bytes: int
    ) -> tuple[str, dict[str, Any], bool]:
        """The three-state receipt of a send-like write from the plugin's answer: only the known fields, redacted and bounded;
        an answer without a known ``outcome`` is ``UNCERTAIN``."""
        rpc_method = WORKBENCH_RPC_SPEC[action][0]
        if not isinstance(resp, dict):
            data = {
                "outcome": "UNCERTAIN",
                "retryable": False,
                "error_code": "invalid_response",
                "error_text": f"{rpc_method} 返回格式异常，无法确认是否发出",
            }
            return "发送状态不确定，请先核对原会话后再决定是否重发", data, False

        raw_outcome = str(resp.get("outcome") or "").strip().upper()
        outcome = raw_outcome if raw_outcome in _VALID_SEND_OUTCOMES else "UNCERTAIN"
        out: dict[str, Any] = {"outcome": outcome}
        for key in ("msg_id", "chat_id", "thread_id", "error_code"):
            if isinstance(resp.get(key), str) and resp[key].strip():
                out[key] = _clip_chars(resp[key], 128)
        raw_msg_ids = resp.get("msg_ids")
        if isinstance(raw_msg_ids, list):
            clean_ids = [_clip_chars(mid, 128) for mid in raw_msg_ids[:10] if isinstance(mid, str) and mid.strip()]
            if clean_ids:
                out["msg_ids"] = clean_ids
        for count_key in ("sent_count", "failed_count", "reply_count"):
            val = resp.get(count_key)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                out[count_key] = val
        if isinstance(resp.get("created_at"), (int, float)) and not isinstance(resp.get("created_at"), bool):
            out["created_at"] = resp["created_at"]
        elif isinstance(resp.get("created_at"), str) and resp["created_at"].strip():
            out["created_at"] = _clip_chars(resp["created_at"], 64)
        if isinstance(resp.get("replayed"), bool):
            out["replayed"] = resp["replayed"]
        if outcome == "UNCERTAIN":
            out["retryable"] = False
        elif isinstance(resp.get("retryable"), bool):
            out["retryable"] = resp["retryable"]
        if isinstance(resp.get("error_text"), str) and resp["error_text"].strip():
            out["error_text"] = _clip_chars(redactor.sanitize(resp["error_text"]).replace(plugin_logs.REDACTED, "***"), 240)
        scopes = self._clip_scopes(resp.get("missing_scopes"))
        if scopes:
            out["missing_scopes"] = scopes
        if isinstance(resp.get("reauth_hint"), str) and resp["reauth_hint"].strip():
            out["reauth_hint"] = _clip_chars(redactor.sanitize(resp["reauth_hint"]).replace(plugin_logs.REDACTED, "***"), 240)
        if outcome == "SENT":
            raw_msg = resp.get("message")
            if isinstance(raw_msg, dict):
                norm_msg = self._sanitize_im_message_item(raw_msg, redactor)
                if out.get("msg_id") and not norm_msg.get("msg_id"):
                    norm_msg["msg_id"] = out["msg_id"]
                out["message"] = norm_msg
            raw_thread = resp.get("thread")
            if isinstance(raw_thread, dict):
                norm_thread = self._sanitize_workbench_tree(raw_thread, redactor)
                if isinstance(norm_thread, dict):
                    if isinstance(raw_thread.get("root_message"), dict):
                        norm_thread["root_message"] = self._sanitize_im_message_item(raw_thread["root_message"], redactor)
                    out["thread"] = norm_thread
            raw_summary = resp.get("chat_summary")
            if isinstance(raw_summary, dict):
                norm_summary = self._sanitize_workbench_tree(raw_summary, redactor)
                if isinstance(norm_summary, dict):
                    out["chat_summary"] = norm_summary
        if _json_bytes(out) > max_bytes:
            # Drop optional echoed objects before failing a SENT receipt so the browser still learns the message went out.
            out.pop("chat_summary", None)
            if _json_bytes(out) > max_bytes:
                out.pop("thread", None)
            if _json_bytes(out) > max_bytes:
                out.pop("message", None)
        if _json_bytes(out) > max_bytes:
            raise ValueError(f"{action} 响应超过 {max_bytes // 1024} KB 上限")
        if action == "im_forward":
            msg = {"SENT": "消息已转发", "NOT_SENT": "消息没有转发出去"}.get(outcome, "转发状态不确定，请先核对目标会话")
        else:
            msg = {"SENT": "消息已发送", "NOT_SENT": "消息未发出"}.get(outcome, "发送状态不确定，请先核对原会话")
        return msg, out, False

    def _act_im_mark_read(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """Lightweight local-only read cursor update: never touches upstream read state. The sidebar badge goes up by the next
        throttled push of plugin:index once the ack is out, and only when it changed: the push before the ack rebuilt every plugin's
        items and rode on it, the slowest ack of the chat page (392 ms at p50 against about 200, 2026-12-11)."""
        mgr = self.manager()
        pid = clean["plugin_id"]
        rpc_method, timeout, max_bytes = WORKBENCH_RPC_SPEC["im_mark_read"]
        _, entry = self._resolve_workbench_entry(mgr, pid, entry_id=clean.get("entry_id", ""), template="im_chat")
        if not entry.capabilities_dict().get("local_mark_read"):
            data = {"ok": False, "error_code": "unsupported", "error_text": "这个聊天插件不支持本地消红点"}
            return data["error_text"], data, False
        rpc_params: dict[str, Any] = {
            "chat_id": clean["chat_id"],
            "read_pos": clean["read_pos"],
        }
        if clean.get("entry_id"):
            rpc_params["entry_id"] = entry.id
        if clean.get("thread_id"):
            rpc_params["thread_id"] = clean["thread_id"]
        if clean.get("read_ts") is not None:
            rpc_params["read_ts"] = clean["read_ts"]
        redactor = mgr.supervisor.log_ring(pid)
        try:
            resp = mgr.supervisor.call(pid, rpc_method, rpc_params, timeout=timeout, is_write=True)
        except plugin_rpc.PluginRpcError as exc:
            if exc.code == plugin_rpc.ERR_METHOD_NOT_FOUND:
                data = {"ok": False, "error_code": "unsupported", "error_text": "这个聊天插件暂不支持本地消红点"}
                return data["error_text"], data, False
            if exc.code in (plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED):
                err_data = {"ok": False, **self._extract_error_fields(exc, redactor)}
                return err_data["error_text"], err_data, False
            raise ValueError(redactor.sanitize(str(exc)).replace(plugin_logs.REDACTED, "***")) from exc
        if not isinstance(resp, dict):
            raise ValueError(f"{rpc_method} 返回格式异常")
        sanitized = self._sanitize_workbench_tree(resp, redactor)
        assert isinstance(sanitized, dict)
        if _json_bytes(sanitized) > max_bytes:
            raise ValueError(f"im_mark_read 响应超过 {max_bytes // 1024} KB 上限")
        if sanitized.get("ok") is False:
            return str(sanitized.get("error_text") or "本地已读更新未完成"), sanitized, False
        total = sanitized.get("total_unmuted_unread")
        moved = False
        if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
            with self._lock:
                # Only the badge of this entry's own key: build_all merges it with a ("default") key by rev, so copying the dirty
                # fields over here would leave a stale shadow the later dirty hints (which carry no entry_id) never update.
                key = (pid, entry.id)
                shown = _merged_workbench_state(self._workbench_state.get(key), self._workbench_state.get((pid, "default"))) or {}
                cur = dict(self._workbench_state.get(key) or {})
                badge = {"text": "99+" if total > 99 else str(total), "tone": "fail"} if total > 0 else None
                if badge:
                    cur["badge"] = badge
                else:
                    cur.pop("badge", None)
                if shown.get("badge") != badge:
                    self._badge_seq += 1
                    cur["badge_rev"] = self._badge_seq
                    moved = True
                self._workbench_state[key] = cur
        self._bump_change()
        if moved:
            self._push_live_soon(pid)
        return "已更新本地已读状态", sanitized, False

    def _act_workbench_rpc(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        action = clean["action"]
        pid = clean["plugin_id"]
        rpc_method, timeout, max_bytes = WORKBENCH_RPC_SPEC[action]
        manifest, _entry = self._resolve_workbench_entry(mgr, pid, entry_id=clean["entry_id"])
        is_write = action == "workbench_action"
        rpc_params = {
            k: v
            for k, v in clean.items()
            if k not in ("action", "plugin_id") and v not in ("", None)
        }
        redactor = mgr.supervisor.log_ring(pid)
        try:
            resp = mgr.supervisor.call(pid, rpc_method, rpc_params, timeout=timeout, is_write=is_write)
        except plugin_rpc.PluginRpcError as exc:
            if exc.code in (plugin_rpc.ERR_PERMISSION_DENIED, plugin_rpc.ERR_AUTH_EXPIRED, plugin_rpc.ERR_RATE_LIMITED):
                err_data = {"ok": False, **self._extract_error_fields(exc, redactor)}
                return err_data["error_text"], err_data, False
            raise ValueError(redactor.sanitize(str(exc)).replace(plugin_logs.REDACTED, "***")) from exc
        if not isinstance(resp, dict):
            raise ValueError(f"{rpc_method} 返回格式异常")
        sanitized = self._sanitize_workbench_tree(resp, redactor)
        assert isinstance(sanitized, dict)
        if action == "workbench_view" and isinstance(sanitized.get("sections"), list):
            sanitized["sections"] = [
                _normalize_managed_list_section(sec)
                if isinstance(sec, dict) and sec.get("kind") == "managed_list"
                else sec
                for sec in sanitized["sections"]
            ]
        bounded = self._enforce_workbench_result_budget(action, sanitized, max_bytes)
        should_push = bool(is_write and bounded.get("refresh_plugin") is True)
        if should_push:
            self._bump_change()
        if (
            is_write
            and (bounded.get("refresh_plugin") is True or bounded.get("refresh_gateways") is True)
            and (manifest.model_gateways or manifest.quota_source is not None)
        ):
            plugin_gateways.invalidate_resolve_cache(pid)
            mgr._emit_lifecycle("configured", pid)
        return f"已执行 {action}", bounded, should_push

    # -- preview / install / upgrade / rollback / uninstall ----------------------------------------------------------------

    def _project_preview(self, mgr: PluginManager, plan: dict[str, Any]) -> dict[str, Any]:
        markets = {m["id"]: m["name"] for m in self._build_markets_meta(mgr)}
        origin_mid = str(plan.get("origin_market_id") or "")
        plan_name = str(plan.get("name") or "")
        if not plan_name:
            plan_name = str(plan.get("plugin_id") or "")
        out: dict[str, Any] = {
            "preview_id": str(plan.get("plan_id") or ""),
            "plugin_id": str(plan.get("plugin_id") or ""),
            "name": _clip_chars(plan_name, 40),
            "version": str(plan.get("version") or "0.0.0"),
            "expires_at": int(float(plan.get("expires_at_ts") or 0)) or _to_unix_sec(plan.get("expires_at")),
            "permissions_digest": str(plan.get("permissions_digest") or ""),
            "sha256": str(plan.get("sha256") or ""),
            "permissions": _format_permissions(plan.get("permissions")),
        }
        if plan.get("is_upgrade") and plan.get("previous_version"):
            out["from_version"] = str(plan["previous_version"])
        if origin_mid:
            out["source_name"] = markets.get(origin_mid, origin_mid)
        else:
            out["source_name"] = "本地包"
        stage_pkg = mgr.paths.staging_dir / str(plan.get("plan_id") or "") / "package"
        if (stage_pkg / plugin_manifest.MANIFEST_FILENAME).is_file():
            try:
                staged_mf = plugin_manifest.load_manifest(stage_pkg, allow_core_hook=False)
                out["runtime_kind"] = "declarative" if staged_mf.runtime is None else _map_runtime_kind(staged_mf.runtime.kind)
                if staged_mf.publisher:
                    out["publisher"] = _clip_chars(staged_mf.publisher, 60)
                if staged_mf.description:
                    out["manifest_summary"] = _clip_chars(staged_mf.description, 160)
            except plugin_manifest.ManifestError:
                pass
        elif plan.get("runtime_kind"):
            out["runtime_kind"] = _map_runtime_kind(plan.get("runtime_kind"))
        added = _format_added_permissions(plan.get("permissions_diff"))
        if added:
            out["added_permissions"] = added
        if not plan.get("official_protocol") or plan.get("requires_risk_ack"):
            risk = str(plan.get("risk_notice") or "").strip()
            if not risk:
                risk = "该操作涉及非官方协议、第三方来源或权限范围扩大，请仔细核对后再确认"
            out["unofficial_risk"] = _clip_chars(risk, 320)
        warnings = [_clip_chars(w, 160) for w in (plan.get("warnings") or ()) if str(w).strip()][:8]
        if warnings:
            out["warnings"] = warnings
        return out

    def _read_staging_plan(self, mgr: PluginManager, preview_id: str) -> tuple[Path, dict[str, Any]]:
        if not _PREVIEW_ID_RE.fullmatch(preview_id):
            raise ValueError("预览编号不合法")
        staging_root = mgr.paths.staging_dir.resolve()
        stage_dir = (staging_root / preview_id).resolve()
        if not stage_dir.is_relative_to(staging_root) or not stage_dir.is_dir():
            raise ValueError("预览计划不存在或已过期，请重新预览")
        plan = read_object(stage_dir / "plan.json")
        if not plan or plan.get("plan_id") != preview_id:
            raise ValueError("预览计划已损坏，请重新预览")
        return stage_dir, plan

    def _act_preview(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        try:
            plan = mgr.preview_install(clean["plugin_id"], market_id=clean["market_id"])
        except (plugin_market.MarketError, plugin_manifest.ManifestError) as exc:
            raise ValueError(str(exc)) from exc
        want_ver = clean["version"]
        if want_ver and str(plan.get("version") or "") != want_ver:
            shutil.rmtree(mgr.paths.staging_dir / str(plan.get("plan_id") or ""), ignore_errors=True)
            raise ValueError(f"市场当前版本为 {plan.get('version')}，与请求版本 {want_ver} 不一致")
        projected = self._project_preview(mgr, plan)
        if _json_bytes(projected) > PREVIEW_MAX_BYTES:
            projected["warnings"] = (projected.get("warnings") or [])[:2]
        return "已完成安装前预检", projected, False

    def _act_preview_status(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        preview_id = clean["preview_id"]
        if not _PREVIEW_ID_RE.fullmatch(preview_id):
            return "预览不存在", {"ok": False, "status": "missing", "preview_id": preview_id}, False
        staging_root = mgr.paths.staging_dir.resolve()
        stage_dir = (staging_root / preview_id).resolve()
        if not stage_dir.is_relative_to(staging_root) or not stage_dir.is_dir():
            return "预览已过期或不存在", {"ok": False, "status": "missing", "preview_id": preview_id}, False
        plan = read_object(stage_dir / "plan.json")
        if not plan:
            return "预览已失效", {"ok": False, "status": "missing", "preview_id": preview_id}, False
        if time.time() >= float(plan.get("expires_at_ts") or 0):
            shutil.rmtree(stage_dir, ignore_errors=True)
            return "预览已过期", {"ok": False, "status": "expired", "preview_id": preview_id}, False
        projected = self._project_preview(mgr, plan)
        return "预览有效", {"ok": True, "status": "ready", **projected}, False

    def _act_preview_cancel(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        preview_id = clean["preview_id"]
        if _PREVIEW_ID_RE.fullmatch(preview_id):
            staging_root = mgr.paths.staging_dir.resolve()
            stage_dir = (staging_root / preview_id).resolve()
            if stage_dir.is_relative_to(staging_root) and stage_dir.is_dir():
                shutil.rmtree(stage_dir, ignore_errors=True)
        return "已取消安装预览", {"ok": True}, False

    def _claim_heavy(self, plugin_id: str) -> object:
        token = object()
        with self._lock:
            if plugin_id in self._running_heavy:
                raise ValueError(f"插件 {plugin_id} 已有安装或卸载操作正在进行，请稍候")
            self._running_heavy[plugin_id] = token
        return token

    def _release_heavy(self, plugin_id: str, token: object | None = None) -> None:
        with self._lock:
            if token is None or self._running_heavy.get(plugin_id) is token:
                self._running_heavy.pop(plugin_id, None)

    def _spawn_heavy_worker(
        self,
        paths: plugin_store.PluginPaths,
        pid: str,
        op_kind: str,
        op_run_id: str,
        claim_token: object,
        run_op,
    ) -> None:
        mgr = self.manager()

        def release() -> None:
            self._release_heavy(pid, claim_token)

        def worker() -> None:
            try:
                run_op(release)
            except Exception as exc:  # noqa: BLE001 - guarantee op settles and log failure
                release()
                op_rec = plugin_ops.get_op(paths, op_run_id)
                if op_rec is not None and op_rec.get("state") == "running":
                    err_text = mgr.supervisor.log_ring(pid).sanitize(str(exc))
                    plugin_ops.finish_op(paths, op_run_id, "failed", error=err_text, retryable=True)
                self.runtime.log(f"web plugin {op_kind} {pid} failed: {type(exc).__name__}")
            finally:
                release()
                self._notify_changed()

        try:
            self._spawn_worker(f"plugin-{op_kind}-{pid[:16]}", worker)
        except Exception:
            release()
            plugin_ops.finish_op(paths, op_run_id, "failed", error="启动后台任务失败", retryable=True)
            raise

    def _act_install_or_upgrade(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        paths = mgr.paths
        pid = clean["plugin_id"]
        action = clean["action"]
        stage_dir, plan = self._read_staging_plan(mgr, clean["preview_id"])
        if str(plan.get("plugin_id") or "") != pid:
            raise ValueError("预览计划与目标插件不匹配，请重新预览")
        if str(plan.get("permissions_digest") or "") != clean["permissions_digest"]:
            raise ValueError("权限摘要不匹配，请重新预览确认")
        if time.time() >= float(plan.get("expires_at_ts") or 0):
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise ValueError("安装预览已超过 10 分钟有效期，请重新预览")
        if plan.get("requires_risk_ack") and not clean["accept_unofficial_risk"]:
            raise ValueError("该操作涉及非官方协议、第三方来源或权限扩大，请先勾选确认风险")

        is_upgrade = bool(plan.get("is_upgrade", False))
        op_kind = "upgrade" if (action == "upgrade" or is_upgrade) else "install"
        plan_hash = str(plan.get("plan_hash") or "")
        preview_id = clean["preview_id"]
        risk_ack = bool(clean["accept_unofficial_risk"] or not plan.get("requires_risk_ack"))

        claim_token = self._claim_heavy(pid)
        steps = (
            ("download", "verify", "unpack", "check", "stop", "install", "start")
            if op_kind == "upgrade"
            else ("download", "verify", "unpack", "check", "install", "start")
        )
        op_run_id = ""
        try:
            op = plugin_ops.start_op(paths, pid, op_kind, steps)
            op_run_id = str(op["op_run_id"])
            for done_step in ("download", "verify", "unpack", "check"):
                plugin_ops.update_step(paths, op_run_id, done_step, _STEP_DONE)
        except Exception as exc:
            self._release_heavy(pid, claim_token)
            if op_run_id:
                err_text = mgr.supervisor.log_ring(pid).sanitize(str(exc))
                plugin_ops.finish_op(paths, op_run_id, "failed", error=err_text, retryable=True)
            raise

        self._spawn_heavy_worker(
            paths,
            pid,
            op_kind,
            op_run_id,
            claim_token,
            lambda before_finish: mgr.commit_install(
                preview_id,
                plan_hash,
                risk_acknowledged=risk_ack,
                enable_after=True,
                install_deps=True,
                observe_seconds=self.upgrade_observe_seconds,
                op_run_id=op_run_id,
                on_step=self._bump_change,
                before_finish=before_finish,
            ),
        )
        label = "升级" if op_kind == "upgrade" else "安装"
        return f"已开始{label} {pid}", {"ok": True, "op_run_id": op_run_id}, True

    def _act_rollback(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        paths = mgr.paths
        pid = clean["plugin_id"]
        existing = plugin_store.get_installed(paths, pid)
        if existing is None:
            raise ValueError(f"未安装插件：{pid}")
        prev_ver = str(existing.get("previous_version") or "").strip()
        if not prev_ver:
            raise ValueError(f"插件 {pid} 没有可回滚的上一版本")
        if clean["version"] and clean["version"] != prev_ver:
            raise ValueError(f"可回滚版本为 {prev_ver}，与请求的 {clean['version']} 不一致")

        claim_token = self._claim_heavy(pid)
        try:
            op = plugin_ops.start_op(paths, pid, "rollback", ("stop", "install", "start"))
            op_run_id = str(op["op_run_id"])
        except Exception:
            self._release_heavy(pid, claim_token)
            raise

        self._spawn_heavy_worker(
            paths,
            pid,
            "rollback",
            op_run_id,
            claim_token,
            lambda before_finish: mgr.rollback_plugin(
                pid,
                record_bad_version=True,
                op_run_id=op_run_id,
                on_step=self._bump_change,
                before_finish=before_finish,
            ),
        )
        return f"已开始将 {pid} 回滚到 {prev_ver}", {"ok": True, "op_run_id": op_run_id}, True

    def _act_uninstall(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        paths = mgr.paths
        pid = clean["plugin_id"]
        keep_data = clean["keep_data"]
        existing = plugin_store.get_installed(paths, pid)
        if existing is None:
            raise ValueError(f"未安装可卸载的插件：{pid}")
        blockers = plugin_market.check_uninstall_blockers(paths, pid)
        if blockers:
            raise ValueError("；".join(blockers))

        claim_token = self._claim_heavy(pid)
        try:
            op = plugin_ops.start_op(paths, pid, "uninstall", ("stop", "remove"))
            op_run_id = str(op["op_run_id"])
        except Exception:
            self._release_heavy(pid, claim_token)
            raise

        self._spawn_heavy_worker(
            paths,
            pid,
            "uninstall",
            op_run_id,
            claim_token,
            lambda before_finish: mgr.uninstall_plugin(
                pid,
                keep_data=keep_data,
                op_run_id=op_run_id,
                on_step=self._bump_change,
                before_finish=before_finish,
            ),
        )
        return f"已开始卸载 {pid}", {"ok": True, "op_run_id": op_run_id}, True

    # -- light management actions ------------------------------------------------------------------------------------------

    def _find_core_hook(self, mgr: PluginManager, plugin_id: str) -> dict[str, Any] | None:
        return next(
            (item for item in plugin_catalog.project_core_hooks(root=mgr.repo_root, include_internal=True)
             if item.get("id") == plugin_id),
            None,
        )

    def _act_toggle(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        enabled = clean["enabled"]
        if plugin_store.get_installed(mgr.paths, pid) is not None:
            try:
                res = mgr.enable_plugin(pid) if enabled else mgr.disable_plugin(pid)
            except (KeyError, RuntimeError, plugin_manifest.ManifestError) as exc:
                raise ValueError(str(exc)) from exc
            snap = res.get("runtime") if isinstance(res.get("runtime"), dict) else {}
            self._bump_change()
            return (
                f"已{'启用' if enabled else '停用'}插件 {pid}",
                {"ok": True, "status": snap.get("status", "stopped"), "status_note": str(snap.get("last_error") or "")},
                True,
            )

        hook = self._find_core_hook(mgr, pid)
        if hook is None:
            raise ValueError(f"找不到插件：{pid}")
        if hook.get("visibility") == "internal":
            raise ValueError("系统部署底座不可在网页停用")
        if hook.get("visibility") == "environment":
            raise ValueError("运行环境适配插件随当前运行环境托管，不可在网页在线停用")
        res = service_plugins.turn(pid, enabled, root=mgr.repo_root)
        if not res.get("ok"):
            raise ValueError(str(res.get("message") or f"无法切换内置扩展 {pid}"))
        self._bump_change()
        if self.env.state_dir and home_switch.manifest_of(self.env.state_dir) is not None:
            state_dir = Path(self.env.state_dir)
            after_ack(lambda: _schedule_core_hook_restart(state_dir, self.runtime.log), beside=True)
            return f"已{'启用' if enabled else '停用'}内置扩展 {pid}，正在安排平滑重启生效", {"ok": True}, True
        return f"已{'启用' if enabled else '停用'}内置扩展 {pid}（请重启服务生效）", {"ok": True}, True

    def _act_restart(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        record = plugin_store.get_installed(mgr.paths, pid)
        if record is not None:
            if not record.get("enabled"):
                raise ValueError(f"插件 {pid} 当前已停用，请先启用")
            mgr.supervisor.reset_circuit(pid)
            mgr.supervisor.stop_plugin(pid)
            if record.get("runtime_kind") != "declarative":
                try:
                    snap = mgr.supervisor.start_plugin(pid)
                except (KeyError, RuntimeError, plugin_manifest.ManifestError) as exc:
                    raise ValueError(str(exc)) from exc
            else:
                snap = mgr.supervisor.get_managed(pid).snapshot()
            self._bump_change()
            return (
                f"已重启插件 {pid}",
                {"ok": True, "status": snap.get("status", "stopped"), "status_note": str(snap.get("last_error") or "")},
                True,
            )
        hook = self._find_core_hook(mgr, pid)
        if hook is None:
            raise ValueError(f"找不到插件：{pid}")
        if hook.get("visibility") == "internal":
            raise ValueError("系统部署底座不可在网页重启")
        if self.env.state_dir and home_switch.manifest_of(self.env.state_dir) is not None:
            state_dir = Path(self.env.state_dir)
            after_ack(lambda: _schedule_core_hook_restart(state_dir, self.runtime.log), beside=True)
            return f"已安排平滑重启以重载内置扩展 {pid}", {"ok": True}, False
        return f"当前服务未托管，请手动重启服务以重载 {pid}", {"ok": True}, False

    def _act_config_save(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        record = plugin_store.get_installed(mgr.paths, pid)
        if record is None:
            raise ValueError(f"未安装插件：{pid}")
        manifest = _installed_manifest(mgr.paths, pid, str(record["current_version"]))
        _, errors = plugin_schema.validate_config(manifest.configuration(), clean["config"], require_required=True)
        if errors:
            field_errors: dict[str, str] = {}
            for err in errors:
                if ": " in err:
                    path, detail = err.split(": ", 1)
                    field_errors.setdefault(path.strip() or "_", detail.strip())
                else:
                    field_errors.setdefault("_", err)
            return "配置校验未通过", {"ok": False, "field_errors": field_errors, "check_error": errors[0]}, False
        try:
            res = mgr.save_config(pid, clean["config"], run_check=clean["check"])
        except (KeyError, ValueError, plugin_manifest.ManifestError, plugin_secrets.CredentialError, plugin_rpc.PluginRpcError) as exc:
            raise ValueError(str(exc)) from exc
        if not res.get("ok"):
            msg = str(res.get("message") or "配置连通性校验未通过")
            return msg, {"ok": False, "check_error": msg}, False
        self._bump_change()
        cleared = list(res.get("cleared_secrets") or ())
        warning = str(res.get("check_warning") or "")
        if warning:
            return f"配置已保存，检查有提醒：{warning}", {"ok": True, "cleared_secrets": cleared, "check_warning": warning}, True
        return "配置已保存", {"ok": True, "cleared_secrets": cleared}, True

    def _notify_secret_update(self, mgr: PluginManager, plugin_id: str, manifest: plugin_manifest.Manifest) -> None:
        updated_secrets = plugin_secrets.read_plugin_secrets(mgr.paths, plugin_id) if manifest.secrets else {}
        managed = mgr.supervisor.get_managed(plugin_id)
        managed.log_ring.set_secrets(updated_secrets.values())
        with managed.lock:
            client = managed.client
        if client is not None and client.is_alive and client.initialized:
            try:
                saved_cfg = plugin_store.read_config(mgr.paths, plugin_id)
                client.notify("config.update", {"config": saved_cfg, "secrets": updated_secrets})
            except plugin_rpc.PluginRpcError as exc:
                managed.log_ring.append(f"推送密钥更新失败: {exc}", source="host", level="warn")

    def _act_secret_set(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        name = clean["name"]
        value = clean["value"]
        record = plugin_store.get_installed(mgr.paths, pid)
        if record is None:
            raise ValueError(f"未安装插件：{pid}")
        manifest = _installed_manifest(mgr.paths, pid, str(record["current_version"]))
        declared = {s.key for s in manifest.secrets}
        if declared and name not in declared:
            raise ValueError(f"插件 {pid} 未声明密钥项 {name}")
        try:
            plugin_secrets.write_plugin_secrets(mgr.paths, pid, {name: value})
        except (ValueError, plugin_secrets.CredentialError) as exc:
            raise ValueError(str(exc)) from exc
        plugin_catalog.invalidate_secret_cache(mgr.paths, pid)
        plugin_gateways.invalidate_resolve_cache(pid)
        self._notify_secret_update(mgr, pid, manifest)
        mgr._emit_lifecycle("configured", pid)
        self._bump_change()
        hint = plugin_secrets.secret_hint(value).lstrip("…")
        data: dict[str, Any] = {"ok": True, "set": True}
        if hint:
            data["hint"] = hint
        return f"已保存密钥 {name}", data, True

    def _act_secret_clear(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        name = clean["name"]
        record = plugin_store.get_installed(mgr.paths, pid)
        if record is None:
            raise ValueError(f"未安装插件：{pid}")
        manifest = _installed_manifest(mgr.paths, pid, str(record["current_version"]))
        try:
            plugin_secrets.clear_plugin_secret_keys(mgr.paths, pid, [name])
        except (ValueError, plugin_secrets.CredentialError) as exc:
            raise ValueError(str(exc)) from exc
        plugin_catalog.invalidate_secret_cache(mgr.paths, pid)
        plugin_gateways.invalidate_resolve_cache(pid)
        self._notify_secret_update(mgr, pid, manifest)
        mgr._emit_lifecycle("configured", pid)
        self._bump_change()
        return f"已清除密钥 {name}", {"ok": True, "set": False}, True

    # -- auth actions ------------------------------------------------------------------------------------------------------

    def _resolve_connection_id(self, mgr: PluginManager, plugin_id: str, track_id: str) -> str:
        record = plugin_store.get_installed(mgr.paths, plugin_id)
        if record is None:
            raise ValueError(f"未安装插件：{plugin_id}")
        manifest = _installed_manifest(mgr.paths, plugin_id, str(record["current_version"]))
        provider = manifest.auth.connection_provider if manifest.auth is not None else plugin_id
        if track_id and manifest.auth is not None and manifest.auth.tracks:
            matched = next((t for t in manifest.auth.tracks if t.id == track_id), None)
            if matched is not None and matched.connection_provider:
                provider = matched.connection_provider
        suffix = track_id or "default"
        return f"{provider}:{suffix}"

    def _act_auth_start(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        cid = self._resolve_connection_id(mgr, pid, clean["track_id"])
        try:
            view = mgr.auth.start(pid, connection_id=cid)
        except (AuthFlowError, plugin_manifest.ManifestError) as exc:
            raise ValueError(str(exc)) from exc
        self._bump_change()
        return "已发起登录流程", _project_auth_challenge(view), True

    def _act_auth_poll(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        sid = clean["session_id"]
        existing = mgr.auth.get_session(sid)
        if existing is None or existing.get("plugin_id") != pid:
            raise ValueError("登录会话不存在或已过期，请重新发起登录")
        try:
            view = mgr.auth.poll(sid)
        except (AuthFlowError, plugin_manifest.ManifestError) as exc:
            raise ValueError(str(exc)) from exc
        challenge = _project_auth_challenge(view)
        terminal = bool(challenge.get("done") or challenge.get("status") in ("expired", "failed", "blocked"))
        if challenge.get("done"):
            plugin_gateways.invalidate_resolve_cache(pid)
            mgr._emit_lifecycle("configured", pid)
        if terminal:
            self._bump_change()
        return "已更新登录进度", challenge, terminal

    def _act_auth_submit(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        sid = clean["session_id"]
        existing = mgr.auth.get_session(sid)
        if existing is None or existing.get("plugin_id") != pid:
            raise ValueError("登录会话不存在或已过期，请重新发起登录")
        values: dict[str, Any] = dict(clean["fields"])
        if clean["pin"]:
            values["pin"] = clean["pin"]
        try:
            view = mgr.auth.submit(sid, values)
        except (AuthFlowError, plugin_manifest.ManifestError) as exc:
            raise ValueError(str(exc)) from exc
        challenge = _project_auth_challenge(view)
        if challenge.get("done"):
            plugin_gateways.invalidate_resolve_cache(pid)
            mgr._emit_lifecycle("configured", pid)
        self._bump_change()
        return "已提交验证信息", challenge, True

    def _act_auth_cancel(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        """Close a login the page gave up on (dialog closed): the plugin drops its half-done session at once."""
        mgr = self.manager()
        pid = clean["plugin_id"]
        sid = clean["session_id"]
        if sid:
            existing = mgr.auth.get_session(sid)
            if existing is None or existing.get("plugin_id") != pid or existing.get("state") in TERMINAL_STATES:
                return "登录会话已经结束", {"ok": True, "cancelled": 0}, False
            try:
                mgr.auth.cancel(sid)
            except AuthFlowError as exc:
                raise ValueError(str(exc)) from exc
            cancelled = 1
        else:
            cid = self._resolve_connection_id(mgr, pid, clean["track_id"]) if clean["track_id"] else ""
            cancelled = mgr.auth.cancel_open(pid, cid)
        if cancelled:
            self._bump_change()
        return "已取消登录", {"ok": True, "cancelled": cancelled}, bool(cancelled)

    def _act_auth_logout(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        track_id = clean["track_id"]
        default_cid = self._resolve_connection_id(mgr, pid, track_id)
        owned, _ = plugin_store.connections_for_plugin(mgr.paths, pid)
        if track_id:
            target_cids = [default_cid]
        else:
            target_cids = list(dict.fromkeys([*(str(c["id"]) for c in owned), default_cid]))
        record = plugin_store.get_installed(mgr.paths, pid) or {}
        managed = mgr.supervisor.get_managed(pid)
        with managed.lock:
            alive = bool(managed.client is not None and managed.client.is_alive and managed.client.initialized)
        # 登录资料常留在插件自己那边（浏览器资料目录、本机会话缓存）。on_call 插件闲置一阵就被回收，
        # 这时只清宿主这边，页面显示已退出，插件下次启动又报回已登录。所以启用中的插件先按需拉起，
        # 插件确认退出了宿主才跟着清；拉不起来或插件退出失败就报错，宿主这边什么都不动。停用的插件不为退出去拉起。
        reach_plugin = alive or (bool(record.get("enabled")) and record.get("runtime_kind") != "declarative")
        notify_cids = target_cids if reach_plugin else []
        for cid in notify_cids:
            logout_params: dict[str, Any] = {"connection_id": cid}
            if track_id:
                logout_params["track_id"] = track_id
            try:
                resp = mgr.supervisor.call(pid, "auth.logout", logout_params, timeout=5.0, allow_disabled=True)
            except plugin_rpc.PluginRpcError as exc:
                if exc.code == plugin_rpc.ERR_METHOD_NOT_FOUND:
                    managed.log_ring.append("插件没实现 auth.logout，只清宿主这边的凭据", source="host", level="info")
                    break
                reason = str(exc)
            except Exception as exc:  # noqa: BLE001 - starting the plugin fails many ways; all end as one clear error
                reason = str(exc)
            else:
                if not (isinstance(resp, dict) and resp.get("ok") is False):
                    continue
                reason = str(resp.get("error") or "插件回复没退出成功")
            managed.log_ring.append(f"插件退出登录没成功，宿主这边的登录先留着: {reason}", source="host", level="warn")
            shown = managed.log_ring.sanitize(reason).replace(plugin_logs.REDACTED, "***")
            raise ValueError(f"插件没退出成功，登录还在：{shown}")
        for cid in target_cids:
            plugin_secrets.shred_connection_secrets(mgr.paths, cid)
            plugin_store.set_connection_auth_state(mgr.paths, cid, "signed_out")
        with self._lock:
            cached = self._auth_status_cache.get(pid)
            if isinstance(cached, dict) and isinstance(cached.get("tracks"), list):
                updated_tracks = []
                for row in cached["tracks"]:
                    if isinstance(row, dict) and (not track_id or row.get("track_id") == track_id):
                        updated_tracks.append({**row, "state": "signed_out", "can_logout": False})
                    else:
                        updated_tracks.append(row)
                self._auth_status_cache[pid] = {**cached, "tracks": updated_tracks}
        remaining_signed_in = any(
            str(c.get("id") or "") not in target_cids and c.get("auth_state") == "signed_in"
            for c in owned
        )
        if not remaining_signed_in:
            with managed.lock:
                managed.auth_state = "signed_out"
        plugin_gateways.invalidate_resolve_cache(pid)
        mgr._emit_lifecycle("configured", pid)
        self._bump_change()
        return "已退出登录并清除凭据", {"ok": True}, True

    # -- market sync / check updates / auto_upgrade_set --------------------------------------------------------------------

    def _record_market_results(self, results: list[dict[str, Any]]) -> None:
        with self._lock:
            for item in results:
                mid = str(item.get("market_id") or "")
                if not mid:
                    continue
                err = str(item.get("error") or "")
                idx = item.get("index") if isinstance(item.get("index"), dict) else None
                sig = "unsigned" if idx is not None else "missing"
                self._market_status[mid] = {
                    "error": err,
                    "offline_cache": bool(item.get("offline_cache", False)),
                    "signature": sig,
                    "quarantined": False,
                }

    def _act_market_sync(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        try:
            results = plugin_market.refresh_all_markets(mgr.paths, market_id=clean["market_id"])
        except plugin_market.MarketError as exc:
            raise ValueError(str(exc)) from exc
        self._record_market_results(results)
        updates = plugin_market.check_available_updates(mgr.paths)
        upgradable = sum(1 for u in updates.values() if u.get("upgrade_state") in ("available", "needs_permission"))
        self._auto_upgrade(mgr, updates)
        self._bump_change()
        ok_count = sum(1 for r in results if r.get("ok"))
        return (
            f"已同步 {ok_count}/{len(results)} 个插件市场",
            {"ok": True, "checked_at": int(time.time()), "upgradable_count": upgradable},
            True,
        )

    def _act_check_updates(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        results = plugin_market.refresh_all_markets(mgr.paths)
        self._record_market_results(results)
        updates = plugin_market.check_available_updates(mgr.paths)
        pid = clean["plugin_id"]
        if pid:
            entry = updates.get(pid) or {}
            upgradable = 1 if entry.get("upgrade_state") in ("available", "needs_permission") else 0
        else:
            upgradable = sum(1 for u in updates.values() if u.get("upgrade_state") in ("available", "needs_permission"))
        self._auto_upgrade(mgr, updates)
        self._bump_change()
        return (
            f"检查完成，发现 {upgradable} 个可更新插件",
            {"ok": True, "checked_at": int(time.time()), "upgradable_count": upgradable},
            True,
        )

    def _auto_upgrade(self, mgr: PluginManager, updates: dict[str, dict[str, Any]]) -> list[str]:
        """没有新增权限、执行命令也没变的新版本直接在后台装上，不再给每个插件一个自动升级开关。

        要多给权限或换了命令的（``needs_permission``）、用户跳过的版本、停用的插件、自定义或本地来源的都不动，
        等用户在插件页点“看看”。非官方协议的插件装的时候已经确认过风险，同一个插件只是换版本，不再问一次；
        原来走官方协议、新版改成非官方协议的，用户没确认过这层风险，也留给用户自己点。
        """
        started: list[str] = []
        registry = plugin_store.read_registry(mgr.paths)
        for pid, entry in sorted(updates.items()):
            if entry.get("upgrade_state") != "available" or not (registry.get(pid) or {}).get("enabled"):
                continue
            with self._lock:
                if pid in self._running_heavy:
                    continue
            try:
                plan = mgr.preview_install(pid, market_id=entry["market_id"])
            except (plugin_market.MarketError, plugin_manifest.ManifestError) as exc:
                self.runtime.log(f"web plugin auto upgrade {pid}: preview failed: {exc}")
                continue
            # A record from before ``official_protocol`` was kept counts as official: its risk was never confirmed.
            risk_confirmed_before = not registry[pid].get("official_protocol", True)
            if plan["trust_tier"] in ("custom", "local") or plan["command_diff"]["changed"] \
                    or plan["permissions_diff"]["expanded"] \
                    or (plan["requires_risk_ack"] and not risk_confirmed_before):
                shutil.rmtree(mgr.paths.staging_dir / plan["plan_id"], ignore_errors=True)
                continue
            try:
                self._act_install_or_upgrade({
                    "action": "upgrade",
                    "plugin_id": pid,
                    "preview_id": plan["plan_id"],
                    "permissions_digest": plan["permissions_digest"],
                    "accept_unofficial_risk": risk_confirmed_before,
                })
            except ValueError as exc:
                self.runtime.log(f"web plugin auto upgrade {pid}: not started: {exc}")
                continue
            started.append(pid)
        if started:
            self.runtime.log(f"web plugin auto upgrade started: {', '.join(started)}")
        return started

    def _act_auto_upgrade_set(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        paths = mgr.paths
        pid = clean["plugin_id"]
        auto_up = clean["auto_upgrade"]
        found = [False]

        def apply(data: dict[str, Any]) -> dict[str, Any]:
            plugins_map = dict(data.get("plugins") or {})
            rec = plugins_map.get(pid)
            if not isinstance(rec, dict):
                return data
            found[0] = True
            plugins_map[pid] = {**rec, "auto_upgrade": auto_up}
            return {**data, "schema_version": int(data.get("schema_version") or 1), "plugins": plugins_map}

        with plugin_cache.writing(), file_lock(paths.registry_file.with_name("registry.lock")):
            update_json(paths.registry_file, apply, ensure_ascii=False, indent=2)
        if not found[0]:
            raise ValueError(f"未安装插件：{pid}")
        self._bump_change()
        return f"已{'开启' if auto_up else '关闭'} {pid} 的自动更新", {"ok": True}, True
