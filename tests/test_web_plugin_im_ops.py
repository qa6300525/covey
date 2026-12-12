"""End-to-end tests for Contract v81 workbench projection, ``workbench.dirty`` notifications and 10 new ``plugin_op`` RPCs."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.app.plugins.manager import PluginManager
from covey.app.web import web_plugins, web_sync as app_web
from covey.core import plugin_market, plugin_store, web_sync
from test_web_sync import WebCase


FAKE_IM_PLUGIN_SCRIPT = textwrap.dedent(
    """\
    import json
    import sys
    import time

    sent_ids = {}

    def send(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}

        if method == "shutdown":
            break
        if method == "initialize":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"ok": True, "version": params.get("version", "1.0.0"), "auth_state": "signed_in"},
            })
            continue
        if method == "ping":
            send({"jsonrpc": "2.0", "id": rid, "result": {"pong": True}})
            continue

        if method == "im.chats":
            if params.get("since_rev") == "rev-deny":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {
                        "code": -32008,
                        "message": "缺少会话读取权限",
                        "data": {"missing_scopes": ["im:chat:read"], "reauth_hint": "请重新授权会话读取权限"},
                    },
                })
                continue
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "echo": {"folder": params.get("folder", ""), "filter": params.get("filter", ""), "force_refresh": params.get("force_refresh", False)},
                    "summary": {"unread_unmuted_chats": 3, "total_unmuted_unread": 12, "Bad-Key": 1, "negative": -1, "flag": True, "nested": {"n": 1}},
                    "chats": [
                        {
                            "chat_id": "c_group_1",
                            "chat_type": "group",
                            "title": "项目协作群",
                            "avatar_fallback": "协",
                            "unread_hint": "dot",
                            "open_url": "https://chat.example.com/c/1",
                        },
                        {
                            "chat_id": "c_dm_1",
                            "chat_type": "dm",
                            "title": "林屿",
                            "avatar_fallback": "林",
                            "unread_hint": "none",
                            "open_url": "javascript:alert(1)",
                        },
                    ],
                    "pinned": [
                        {
                            "chat_id": "c_group_1",
                            "chat_type": "group",
                            "title": "项目协作群",
                            "avatar_fallback": "协",
                            "unread_hint": "dot",
                        }
                    ],
                    "pinned_total": 3,
                    "has_more": False,
                    "rev": "rev-42",
                    "readonly_notice": "浏览不改已读状态",
                },
            })
            continue

        if method == "im.contacts_search":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "contacts": [
                        {
                            "contact_id": "u_lin",
                            "kind": "user",
                            "name": "林屿",
                            "avatar_fallback": "林",
                            "avatar_key": "av_lin",
                            "match_source": "remote",
                            "has_chatted": False,
                        }
                    ],
                    "has_more": False,
                    "index_delay_notice": "搜索索引可能有约 1 分钟延迟",
                },
            })
            continue

        if method == "im.chats_search":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "chats": [{
                        "chat_id": "c_group_1",
                        "chat_type": "group",
                        "title": "项目协作群",
                        "avatar_fallback": "协",
                        "avatar_key": "av_grp",
                        "match_source": "remote",
                        "unread_hint": "none",
                    }],
                    "has_more": False,
                },
            })
            continue

        if method == "im.search":
            if params.get("chat_id") == "c_legacy":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32601, "message": "Method not found: im.search"},
                })
                continue
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "contacts": [{
                        "contact_id": "u_lin",
                        "kind": "user",
                        "name": "林屿",
                        "avatar_fallback": "林",
                        "avatar_key": "av_lin",
                        "has_chatted": True,
                    }],
                    "chats": [{
                        "chat_id": "c_group_1",
                        "chat_type": "group",
                        "title": "项目协作群",
                        "avatar_fallback": "协",
                        "avatar_key": "av_grp",
                        "unread_hint": "none",
                    }],
                    "messages": [{
                        "msg_id": "m_hit_1",
                        "chat_id": "c_group_1",
                        "chat_title": "项目协作群",
                        "chat_type": "group",
                        "sender_name": "林屿",
                        "snippet": "上线排期确认 token=top-secret-token-value-123456",
                        "created_at": 1796000200,
                        "open_url": "javascript:alert(1)",
                    }],
                    "source": "merged",
                    "has_more": False,
                },
            })
            continue

        if method == "im.open_dm":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "draft_target": {"kind": "contact", "contact_id": params.get("contact_id")},
                    "title": "林屿",
                    "has_history": False,
                },
            })
            continue

        if method == "im.messages":
            if params.get("chat_id") == "c_echo":
                send({"jsonrpc": "2.0", "id": rid, "result": {"chat_id": "c_echo", "messages": [], "has_more": False,
                                                              "echo": {"after_msg_id": params.get("after_msg_id", "")}}})
                continue
            if params.get("chat_id") == "c_huge":
                msgs = [
                    {
                        "msg_id": f"m_{i}",
                        "sender": {"id": "u_1", "name": "成员", "kind": "user", "is_self": False},
                        "msg_type": "text",
                        "text": "超长测试内容 " + ("A" * 2048),
                        "created_at": 1796000000 + i,
                    }
                    for i in range(100)
                ]
                send({"jsonrpc": "2.0", "id": rid, "result": {"chat_id": "c_huge", "messages": msgs, "has_more": False}})
                continue
            if params.get("chat_id") == "c_rich":
                around_pos = params.get("around_pos")
                msgs = [
                    {
                        "msg_id": "m_rich_1",
                        "sender": {"id": "u_lin", "name": "林屿", "kind": "user", "is_self": False},
                        "msg_type": "post",
                        "text": "请看文档",
                        "is_edited": True,
                        "updated_at": 1796000099.0,
                        "created_at": 1796000020,
                        "rich_blocks": [
                            {
                                "type": "paragraph",
                                "spans": [
                                    {"type": "text", "text": "重点 ", "marks": ["bold", "italic", "bad_mark"]},
                                    {"type": "link", "text": "安全文档", "href": "https://chat.example.com/doc/1", "doc_type": "云文档"},
                                    {"type": "link", "text": "危险链接", "href": "javascript:alert(1)"},
                                    {"type": "emotion", "key": "THUMBSUP", "emoji": "👍", "label": "赞"},
                                ],
                            },
                            {"type": "code_block", "language": "python", "code": "print('ok')"},
                            {"type": "image", "resource_key": "img_inline_1", "width": 800, "height": 600},
                        ],
                        "link_cards": [
                            {"variant": "doc", "title": "架构方案", "subtitle": "云文档", "url": "https://chat.example.com/doc/1"},
                            {"variant": "link", "title": "拦截坏链", "subtitle": "外部", "url": "javascript:alert(1)"},
                        ],
                        "reactions": [
                            {"key": "THUMBSUP", "emoji": "👍", "label": "赞", "count": 2, "is_self": True, "users": ["我", "林屿"]},
                            {"key": "ZERO", "emoji": "🔥", "label": "火", "count": 0},
                        ],
                    }
                ]
                res = {"chat_id": "c_rich", "messages": msgs, "has_more": True, "next_cursor": "10.0"}
                if around_pos:
                    res["around_pos"] = around_pos
                    res["anchor_msg_id"] = "m_rich_1"
                    res["has_newer"] = True
                send({"jsonrpc": "2.0", "id": rid, "result": res})
                continue
            if params.get("chat_id") == "c_card":
                huge_blocks = [{"type": "markdown", "content": "B" * 2500} for _ in range(12)]
                msgs = [
                    {
                        "msg_id": "m_card_ok",
                        "sender": {"id": "b_1", "name": "助手", "kind": "bot", "is_self": False},
                        "msg_type": "interactive",
                        "text": "发布卡片",
                        "created_at": 1796000010,
                        "card": {
                            "header": {
                                "title": "构建完成",
                                "subtitle": "主干检查全绿",
                                "tone": "green",
                                "tags": [{"text": "已通过", "tone": "green"}],
                                "open_url": "mailto:ops@example.com",
                            },
                            "blocks": [
                                {"type": "markdown", "content": "- **通过**：`120` 项"},
                                {"type": "fields", "items": [{"markdown": "**分支**\\nmain", "short": True}]},
                                {
                                    "type": "actions",
                                    "items": [
                                        {"kind": "button", "label": "查看详情", "url": "https://chat.example.com/job/1"},
                                        {"kind": "button", "label": "危险链接", "url": "javascript:alert(1)"},
                                    ],
                                },
                            ],
                        },
                    },
                    {
                        "msg_id": "m_card_big",
                        "sender": {"id": "b_1", "name": "助手", "kind": "bot", "is_self": False},
                        "msg_type": "interactive",
                        "text": "超大卡片",
                        "created_at": 1796000011,
                        "card": {"blocks": huge_blocks},
                    },
                    {
                        "msg_id": "m_summary",
                        "sender": {"id": "u_lin", "name": "林屿", "kind": "user", "is_self": False},
                        "msg_type": "merge_forward",
                        "text": "[聊天记录]",
                        "created_at": 1796000012,
                        "summary_card": {
                            "variant": "forward",
                            "title": "上线排期讨论",
                            "subtitle": "3 条消息",
                            "url": "https://chat.example.com/f/1",
                            "count": 3,
                            "previews": [
                                {"sender": "林屿", "text": "下午发版"},
                                {"sender": "助手", "text": "已就绪"},
                            ],
                        },
                    },
                ]
                send({"jsonrpc": "2.0", "id": rid, "result": {"chat_id": "c_card", "messages": msgs, "has_more": False}})
                continue
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "chat_id": params.get("chat_id") or "c_dm_1",
                    "messages": [
                        {
                            "msg_id": "m_1",
                            "sender": {"id": "u_lin", "name": "林屿", "kind": "user", "is_self": False},
                            "msg_type": "text",
                            "text": "请确认一下 token=top-secret-token-value-123456",
                            "created_at": 1796000001,
                            "open_url": "https://chat.example.com/m/1",
                        },
                        {
                            "msg_id": "m_2",
                            "sender": {"id": "u_lin", "name": "林屿", "kind": "user", "is_self": False},
                            "msg_type": "text",
                            "text": "链接过滤测试",
                            "created_at": 1796000002,
                            "open_url": "javascript:void(0)",
                        },
                    ],
                    "has_more": False,
                    "latest_msg_id": "m_2",
                },
            })
            continue

        if method == "im.members":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "members": [
                        {"id": "u_lin", "name": "林屿", "kind": "user", "avatar_key": "av_lin", "alias": "linyu"},
                        {"id": "b_ops", "name": "值班助手", "kind": "bot", "avatar_key": "av_bot"},
                    ],
                    "human_count": 1,
                    "bot_count": 1,
                    "total": 2,
                    "source": "web",
                    "has_more": False,
                },
            })
            continue

        if method == "im.threads":
            if params.get("chat_id") == "c_topic_huge":
                threads = [
                    {
                        "thread_id": f"omt_{i}",
                        "thread_pos": i + 1,
                        "root_msg_id": f"om_r_{i}",
                        "topic_title": f"长话题 {i}",
                        "reply_count": 2,
                        "root_message": {
                            "msg_id": f"om_r_{i}",
                            "sender": {"id": "u_lin", "name": "林屿", "kind": "user", "is_self": False},
                            "msg_type": "text",
                            "text": "超长话题内容 " + ("T" * 2048),
                            "created_at": 1796000000 + i,
                        },
                        "preview_replies": [],
                    }
                    for i in range(95)
                ]
                send({"jsonrpc": "2.0", "id": rid, "result": {"chat_id": "c_topic_huge", "chat_mode": "topic", "threads": threads, "has_more": False}})
                continue
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "chat_id": params.get("chat_id") or "c_topic_1",
                    "chat_mode": "topic",
                    "source": "local",
                    "stale": False,
                    "has_more": True,
                    "next_cursor": "100",
                    "threads": [
                        {
                            "thread_id": "omt_1",
                            "thread_pos": 120,
                            "root_msg_id": "om_r1",
                            "topic_title": "架构评审",
                            "reply_count": 8,
                            "last_msg_pos": 8,
                            "latest_reply_ts": 1796000500,
                            "rank_ts": 1796000500,
                            "root_message": {
                                "msg_id": "om_r1",
                                "sender": {"id": "u_lin", "name": "林屿", "kind": "user", "is_self": False},
                                "msg_type": "interactive",
                                "text": "带密钥检查 token=top-secret-token-value-123456",
                                "created_at": 1796000100,
                                "open_url": "javascript:alert(1)",
                                "card": {
                                    "header": {"title": "评审卡", "tone": "blue"},
                                    "blocks": [{"type": "actions", "items": [
                                        {"kind": "button", "label": "合法", "url": "https://chat.example.com/t/1"},
                                        {"kind": "button", "label": "拦截", "url": "javascript:alert(1)"},
                                    ]}],
                                },
                            },
                            "preview_replies": [
                                {
                                    "msg_id": "om_p1",
                                    "thread_pos": 8,
                                    "sender": {"id": "u_2", "name": "张骞", "kind": "user", "avatar_key": "av_z"},
                                    "text": "已核对完毕",
                                    "msg_type": "text",
                                    "ts": 1796000500,
                                }
                            ],
                        }
                    ],
                    "system_notices": [
                        {"msg_id": "om_sys_1", "system_type": 1500, "text": "当前群成员较多，已自动开启免打扰", "ts": 1796000050}
                    ],
                },
            })
            continue

        if method == "im.thread_messages":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "chat_id": params.get("chat_id") or "c_topic_1",
                    "thread_id": params.get("thread_id") or "omt_1",
                    "source": "local",
                    "reply_count": 2,
                    "has_more": False,
                    "next_cursor": "",
                    "root_message": {
                        "msg_id": params.get("root_msg_id") or "om_r1",
                        "sender": {"id": "u_lin", "name": "林屿", "kind": "user", "is_self": False},
                        "msg_type": "text",
                        "text": "主贴正文",
                        "created_at": 1796000100,
                        "open_url": "javascript:void(0)",
                    },
                    "messages": [
                        {
                            "msg_id": "om_rep_1",
                            "thread_pos": 1,
                            "thread_msg_type": 2,
                            "sender": {"id": "u_2", "name": "张骞", "kind": "user", "is_self": False},
                            "msg_type": "text",
                            "text": "回复一条",
                            "created_at": 1796000200,
                            "open_url": "https://chat.example.com/r/1",
                        }
                    ],
                },
            })
            continue

        if method == "im.mark_read":
            pos = int(params.get("read_pos") or 0)
            remaining = 0 if pos >= 999 else 2
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "ok": True,
                    "chat_id": params.get("chat_id") or "c_topic_1",
                    "local_read_pos": pos,
                    "effective_unread_count": 0,
                    "total_unmuted_unread": remaining,
                },
            })
            continue

        if method in ("im.send", "im.reply"):
            text = str(params.get("text") or "")
            cid = str(params.get("client_msg_id") or "")
            if text == "TRIGGER_PERM_DENIED":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {
                        "code": -32008,
                        "message": "缺少用户发消息权限",
                        "data": {
                            "missing_scopes": ["im:message.send_as_user"],
                            "reauth_hint": "请先在插件设置完成发信权限授权",
                        },
                    },
                })
                continue
            if text == "TRIGGER_NOT_SENT":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {
                        "code": -32006,
                        "message": "会话不存在，未发出",
                        "data": {"sent": "no", "retryable": False},
                    },
                })
                continue
            if text == "TRIGGER_UNCERTAIN":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {
                        "code": -32005,
                        "message": "网络在确认前中断",
                        "data": {"sent": "unknown"},
                    },
                })
                continue
            if text == "TRIGGER_BAD_OUTCOME":
                send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": "MAYBE", "retryable": True}})
                continue
            if text == "TRIGGER_DIRTY":
                send({
                    "jsonrpc": "2.0",
                    "method": "workbench.dirty",
                    "params": {
                        "entry_id": "messages",
                        "scope": "chat",
                        "chat_id": "c_group_1",
                        "badge": {"text": "3", "tone": "accent"},
                        "ts": int(time.time()),
                    },
                })
            if cid in sent_ids:
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "outcome": "SENT",
                        "msg_id": sent_ids[cid],
                        "chat_id": params.get("chat_id") or "c_dm_new",
                        "replayed": True,
                    },
                })
                continue
            new_mid = f"om_{len(sent_ids) + 1}"
            sent_ids[cid] = new_mid
            files_param = params.get("files")
            extra_res = {}
            if isinstance(files_param, list) and files_param:
                import os
                import stat
                recorded = []
                for fitem in files_param:
                    fp = str(fitem.get("path") or "")
                    st = os.stat(fp)
                    with open(fp, "rb") as fh:
                        raw_bytes = fh.read()
                    recorded.append({
                        "path": fp,
                        "name": fitem.get("name"),
                        "mime": fitem.get("mime"),
                        "size_bytes": fitem.get("size_bytes"),
                        "kind": fitem.get("kind"),
                        "sha256": fitem.get("sha256"),
                        "mode": stat.S_IMODE(st.st_mode),
                        "disk_len": len(raw_bytes),
                    })
                rec_path = os.path.join(os.environ["COVEY_PLUGIN_DATA_DIR"], "last_send_files.json")
                with open(rec_path, "w", encoding="utf-8") as out:
                    json.dump(recorded, out, ensure_ascii=False)
                extra_res = {
                    "msg_ids": [f"{new_mid}_{idx}" for idx in range(len(files_param))],
                    "sent_count": len(files_param),
                    "failed_count": 0,
                }
            if text == "TRIGGER_ECHO":
                extra_res["message"] = {
                    "msg_id": new_mid,
                    "sender": {"id": "u_self", "name": "我", "kind": "user", "is_self": True},
                    "msg_type": "text",
                    "text": "回执直带正文",
                    "created_at": 1796000100,
                    "open_url": "https://chat.example.com/m/echo",
                    "card": {
                        "header": {"title": "确认卡", "tone": "green"},
                        "blocks": [{"type": "actions", "items": [
                            {"kind": "button", "label": "合法", "url": "https://chat.example.com/ok"},
                            {"kind": "button", "label": "拦截", "url": "javascript:alert(1)"},
                        ]}],
                    },
                }
                extra_res["chat_summary"] = {
                    "chat_id": params.get("chat_id") or "c_group_1",
                    "chat_type": "group",
                    "title": "项目协作群",
                    "last_snippet": "回执直带正文",
                    "last_ts": 1796000100,
                    "open_url": "javascript:alert(1)",
                }
            elif text == "TRIGGER_HUGE_ECHO":
                extra_res["message"] = {
                    "msg_id": new_mid,
                    "sender": {"id": "u_self", "name": "我", "kind": "user", "is_self": True},
                    "msg_type": "text",
                    "text": "H" * 24000,
                    "created_at": 1796000100,
                }
                extra_res["chat_summary"] = {
                    "chat_id": params.get("chat_id") or "c_group_1",
                    "title": "项目协作群",
                    "last_snippet": "S" * 4000,
                }
            if params.get("topic_title"):
                extra_res["thread_id"] = "omt_new_1"
                extra_res["thread"] = {
                    "thread_id": "omt_new_1",
                    "thread_pos": 121,
                    "root_msg_id": new_mid,
                    "topic_title": params.get("topic_title"),
                    "reply_count": 0,
                    "root_message": {
                        "msg_id": new_mid,
                        "sender": {"id": "u_self", "name": "我", "kind": "user", "is_self": True},
                        "msg_type": "text",
                        "text": text,
                        "created_at": 1796000100,
                        "open_url": "javascript:alert(1)",
                    },
                    "preview_replies": [],
                }
            if method == "im.reply" and params.get("thread_id"):
                extra_res["thread_id"] = params.get("thread_id")
                extra_res["reply_count"] = 9
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "outcome": "SENT",
                    "msg_id": new_mid,
                    "chat_id": params.get("chat_id") or "c_dm_new",
                    "created_at": 1796000100,
                    "replayed": False,
                    **extra_res,
                },
            })
            continue

        if method == "workbench.view":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"spec": {"v": 2, "blocks": []}, "rev": "wb-v1", "ttl_seconds": 30},
            })
            continue

        if method == "workbench.action":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "ok": True,
                    "toast": "已刷新面板",
                    "prefill_draft": {"target": "butler", "text": "请跟进告警"},
                },
            })
            continue

        if method == "im.media":
            import os
            import struct
            import zlib

            def png_bytes():
                def chunk(kind, data):
                    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
                raw = zlib.compress(b"\\x00\\xff\\x00\\x00")
                return (b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                        + chunk(b"IDAT", raw) + chunk(b"IEND", b""))

            root = os.environ["COVEY_PLUGIN_DATA_DIR"]
            os.makedirs(os.path.join(root, "media"), exist_ok=True)
            key = params.get("resource_key")
            if params.get("kind") == "file":
                doc = os.path.join(root, "media", "spec.pdf")
                with open(doc, "wb") as out:
                    out.write(b"%PDF-1.4\\nhello file\\n")
                outside_doc = os.path.join(os.path.dirname(root), "outside.pdf")
                with open(outside_doc, "wb") as out:
                    out.write(b"%PDF-1.4\\noutside\\n")
                path, size = doc, os.path.getsize(doc)
                if key == "outside":
                    path = outside_doc
                elif key == "link":
                    path = os.path.join(root, "media", "link.pdf")
                    if not os.path.islink(path):
                        os.symlink(outside_doc, path)
                elif key == "mismatch":
                    size += 5
                send({"jsonrpc": "2.0", "id": rid, "result": {"file_path": path, "name": "spec.pdf", "mime_type": "application/pdf", "size_bytes": size}})
                continue
            pic = os.path.join(root, "media", "pic.png")
            with open(pic, "wb") as out:
                out.write(png_bytes())
            outside = os.path.join(os.path.dirname(root), "outside.png")
            with open(outside, "wb") as out:
                out.write(png_bytes())
            path, size = pic, os.path.getsize(pic)
            if key == "outside":
                path = outside
            elif key == "link":
                path = os.path.join(root, "media", "link.png")
                if not os.path.islink(path):
                    os.symlink(outside, path)
            elif key == "fake":
                path = os.path.join(root, "media", "fake.png")
                with open(path, "wb") as out:
                    out.write(b"<svg onload=alert(1)>")
                size = os.path.getsize(path)
            elif key == "mismatch":
                size += 7
            send({"jsonrpc": "2.0", "id": rid, "result": {"file_path": path, "mime_type": "image/png", "size_bytes": size}})
            continue

        if method == "im.avatars":
            import base64
            import os

            root = os.environ["COVEY_PLUGIN_DATA_DIR"]
            os.makedirs(os.path.join(root, "avatars"), exist_ok=True)
            # 1x1 PNG
            png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC")
            rows = []
            for key in params.get("keys") or []:
                if key == "av_none":
                    continue
                path = os.path.join(root, "avatars", key + ".png")
                if key == "av_out":
                    path = os.path.join(os.path.dirname(root), "av_out.png")
                if not os.path.exists(path):
                    with open(path, "wb") as out:
                        out.write(png if key != "av_fake" else b"<svg/>")
                rows.append({"key": key, "file_path": path, "size_bytes": os.path.getsize(path)})
            rows.append({"key": "not_asked", "file_path": os.path.join(root, "avatars", "av_ok.png")})
            send({"jsonrpc": "2.0", "id": rid, "result": {"avatars": rows}})
            continue

        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown method {method}"}})
    """
)


def _im_manifest(
    plugin_id: str = "demo-im",
    send_text: bool = True,
    media_read: bool = True,
    send_image: bool | None = None,
    send_file: bool | None = None,
    media_file_read: bool | None = None,
) -> dict:
    can_img = send_text if send_image is None else send_image
    can_file = send_text if send_file is None else send_file
    can_mfile = media_read if media_file_read is None else media_file_read
    return {
        "manifest_version": 1,
        "id": plugin_id,
        "name": "通用聊天插件",
        "version": "1.0.0",
        "description": "支持工作台聊天的通用插件",
        "publisher": "covey-test",
        "homepage": "https://example.com/plugins/demo-im",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python3", "-I", "run.py"],
            "python_requires": ">=3.10",
            "activation": "on_call",
            "ready_timeout_seconds": 10,
            "rpc_timeout_seconds": 10,
        },
        "contributes": {
            "workbench": [
                {
                    "id": "messages",
                    "title": "消息会话",
                    "short_title": "消息",
                    "icon": "message-square",
                    "template": "im_chat",
                    "badge_mode": "dot_or_count",
                    "capabilities": {
                        "search_contacts": True,
                        "search_chats": True,
                        "open_dm": True,
                        "group_members": True,
                        "mentions": True,
                        "mention_all": True,
                        "reply": True,
                        "reply_in_thread": True,
                        "send_text": send_text,
                        "send_image": can_img,
                        "send_file": can_file,
                        "read_never_marks_read": True,
                        "dirty_hint_realtime": True,
                        "media_read": media_read,
                        "media_file_read": can_mfile,
                        "rich_card": True,
                        "pinned_expand": True,
                        "avatars": media_read,
                        "folders": media_read,
                        "filter_unread": media_read,
                        "filter_mention": media_read,
                        "topic_threads": send_text,
                        "local_mark_read": send_text,
                    },
                    "open_external_label": "在原应用打开",
                },
                {
                    "id": "monitor",
                    "title": "状态看板",
                    "short_title": "看板",
                    "icon": "activity",
                    "template": "dashboard",
                    "capabilities": {"refresh": True},
                },
            ]
        },
        "secrets": [
            {"key": "api_token", "title": "接口密钥", "managed_by": "user", "required": False},
        ],
        "permissions": {
            "network_hosts": ["chat.example.com"],
            "local_data": True,
            "connections": [],
            "write_confirmation": "confirm_external",
            "risk_level": "medium",
            "summary": ["读写消息与工作台看板"],
        },
    }


def _pack_plugin(path: Path, mf: dict) -> tuple[str, int]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        mf_bytes = json.dumps(mf, ensure_ascii=False, indent=2).encode("utf-8")
        info = tarfile.TarInfo("covey-plugin.json")
        info.size = len(mf_bytes)
        tf.addfile(info, io.BytesIO(mf_bytes))

        script_bytes = FAKE_IM_PLUGIN_SCRIPT.encode("utf-8")
        s_info = tarfile.TarInfo("run.py")
        s_info.size = len(script_bytes)
        tf.addfile(s_info, io.BytesIO(script_bytes))
    raw = buf.getvalue()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest(), len(raw)


class WebPluginImOpsTest(WebCase):
    def setUp(self):
        super().setUp()
        exec_base = os.environ.get("BRIDGE_TEST_EXEC_TMPDIR") or None
        self.plugin_tmp = tempfile.TemporaryDirectory(dir=exec_base)
        self.plugin_root = Path(self.plugin_tmp.name)
        self.paths = plugin_store.resolve_paths(
            data_home=self.plugin_root / "data",
            state_dir=self.state,
        )
        plugin_store.ensure_layout(self.paths)
        self.mgr = PluginManager(self.paths)
        self.runtime.plugins = self.mgr
        self.runtime.access.is_owner = lambda uid: True
        self.env.features = ()
        self.web.contract = web_sync.CONTRACT_VERSION
        self.web.writes_acks = True
        self.seq = 0

        self._install_plugin("demo-im", send_text=True)
        self._install_plugin("readonly-im", send_text=False)

    def tearDown(self):
        try:
            self.sync.ops.web_plugins.wait_workers(timeout=2.0)
        finally:
            self.mgr.close()
            self.plugin_tmp.cleanup()
        super().tearDown()

    def _install_plugin(
        self,
        plugin_id: str,
        send_text: bool = True,
        send_image: bool | None = None,
        send_file: bool | None = None,
        media_file_read: bool | None = None,
    ) -> None:
        mf = _im_manifest(
            plugin_id,
            send_text=send_text,
            media_read=send_text,
            send_image=send_image,
            send_file=send_file,
            media_file_read=media_file_read,
        )
        tar_path = self.plugin_root / f"{plugin_id}-1.0.0.tar.gz"
        sha, size = _pack_plugin(tar_path, mf)
        idx_path = self.plugin_root / f"{plugin_id}-market.json"
        idx_path.write_text(
            json.dumps(
                {
                    "index_version": 1,
                    "market_id": f"mkt-{plugin_id}",
                    "name": "测试市场",
                    "trust_tier": "private",
                    "updated_at": "2026-12-08T00:00:00Z",
                    "plugins": [
                        {
                            "id": plugin_id,
                            "manifest": mf,
                            "packages": [{"platforms": ["any"], "url": tar_path.as_uri(), "sha256": sha, "size_bytes": size}],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        plugin_market.add_market_source(self.paths, f"mkt-{plugin_id}", idx_path.as_uri(), name="测试市场", trust_tier="private")
        plugin_market.refresh_all_markets(self.paths, market_id=f"mkt-{plugin_id}")
        plan = plugin_market.preview_install(self.paths, plugin_id, market_id=f"mkt-{plugin_id}")
        plugin_market.commit_install(
            self.paths,
            plan["plan_id"],
            plan["plan_hash"],
            risk_acknowledged=True,
            enable_after=True,
            install_deps=False,
        )

    def _run_op(self, **payload) -> dict:
        self.seq += 1
        op_id = f"wb-op-{self.seq}"
        row = {"seq": self.seq, "op_id": op_id, "kind": "plugin_op", "payload": payload}
        before = len(self.web.acks)
        self.sync.do_op(row, time.time())
        self.assertGreater(len(self.web.acks), before)
        return self.web.acks[-1]

    def _latest_index(self) -> dict:
        for body in reversed(self.web.upserts):
            for it in body.get("items") or ():
                if it.get("type") == "settings" and it.get("key") == web_plugins.INDEX_KEY:
                    return it["data"]
        raise AssertionError("plugin:index not pushed")

    def test_im_media_reads_only_inside_the_plugin_data_dir_and_sends_through_the_image_channel(self):
        self.sync.inbox_once()
        base = {"action": "im_media", "plugin_id": "demo-im", "chat_id": "c_group_1", "msg_id": "m1", "kind": "image",
                "variant": "thumb"}
        spy = mock.patch.object(self.mgr.supervisor, "call", wraps=self.mgr.supervisor.call).start()
        sent = mock.patch.object(self.sync.client, "request", wraps=self.sync.client.request).start()
        self.addCleanup(mock.patch.stopall)
        self.plugin_calls = lambda method: [c.args[2] for c in spy.call_args_list if c.args[1] == method]
        ok = self._run_op(**base, resource_key="ok")
        self.assertEqual(ok["state"], "done")
        self.assertRegex(ok["data"]["image_id"], r"^[0-9a-f]{32}$")
        self.assertEqual((ok["data"]["w"], ok["data"]["h"]), (1, 1))
        self.assertNotIn("file_path", ok["data"])
        def image_posts() -> list[str]:
            return [c.args[2].get("v") for c in sent.call_args_list if c.args[:2] == ("POST", "/sync/image")]

        # 气泡只要缩略图：只传一份，不先问 have，也不在后台补传原图
        self.assertEqual(image_posts(), ["thumb"])
        self.assertNotIn("/sync/images/have", [c.args[1] for c in sent.call_args_list])
        calls = self.plugin_calls("im.media")
        self.assertEqual(calls[-1]["variant"], "thumb")  # 插件也知道只要缩略档
        again = self._run_op(**{**base, "msg_id": "m2"}, resource_key="ok")  # 转发到别处的同一张图：按资源认，不调插件也不再传
        self.assertEqual(again["data"]["image_id"], ok["data"]["image_id"])
        self.assertEqual(len(self.plugin_calls("im.media")), len(calls))
        self.assertEqual(image_posts(), ["thumb"])

        # 打开大图：要原图时才传原图，同一个编号（这个插件两档给的是同一份字节）
        full = self._run_op(**{**base, "variant": "full"}, resource_key="ok")
        self.assertEqual(full["data"]["image_id"], ok["data"]["image_id"])
        self.assertEqual(self.plugin_calls("im.media")[-1]["variant"], "full")
        self.assertEqual(image_posts(), ["thumb", "full"])
        self.assertEqual(self._run_op(**{**base, "variant": "full"}, resource_key="ok")["data"]["image_id"], ok["data"]["image_id"])
        self.assertEqual(image_posts(), ["thumb", "full"])


        # 网页取这个编号拿到 410/404：带上它，Covey 忘掉这张图、重新传
        stale = self._run_op(**base, resource_key="ok", stale_image_id=ok["data"]["image_id"])
        self.assertEqual(stale["data"]["image_id"], ok["data"]["image_id"])
        self.assertEqual(image_posts(), ["thumb", "full", "thumb"])
        for bad in ({"variant": "huge"}, {"stale_image_id": "not-an-id"}):
            with self.subTest(bad=bad):
                self.assertEqual(self._run_op(**{**base, **bad}, resource_key="ok")["state"], "failed")

        # 不带 variant 的旧网页：大图按气泡的编号取，Covey 照旧要原图，缩略图已在就只在后台补传原图
        legacy = {name: value for name, value in base.items() if name != "variant"}
        old_page = self._run_op(**{**legacy, "msg_id": "m3"}, resource_key="ok_legacy")
        self.assertEqual(old_page["data"]["image_id"], ok["data"]["image_id"])
        self.assertEqual(self.plugin_calls("im.media")[-1]["variant"], "full")
        self.sync.images.wait_background(5.0)
        self.assertEqual(image_posts(), ["thumb", "full", "thumb", "full"])

        for key, words in (("outside", "不在插件自己的数据目录里"), ("link", "软链"), ("fake", "不是能显示的图片格式"),
                           ("mismatch", "大小和插件说的不一致")):
            with self.subTest(key=key):
                bad = self._run_op(**base, resource_key=key)
                self.assertEqual(bad["state"], "failed")
                self.assertIn(words, bad["message"])

        plain = self._run_op(**{**base, "plugin_id": "readonly-im"}, resource_key="ok")
        self.assertEqual(plain["state"], "done")
        self.assertEqual(plain["data"]["error_code"], "unsupported")
        bad_kind = self._run_op(**{**base, "kind": "video"}, resource_key="ok")
        self.assertEqual(bad_kind["state"], "failed")

        lane = app_web.WebSync.lane_of
        self.assertEqual(lane({"kind": "plugin_op", "payload": base}), "plugin-media")
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_messages", "after_msg_id": "m9"}}), "plugin-poll")
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_chats", "since_rev": "r1"}}), "plugin-poll")
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_messages", "chat_id": "c1"}}), "plugin-read")

    def test_a_page_of_messages_carries_the_ids_the_page_has_and_prewarms_the_rest(self):
        self.sync.inbox_once()
        spy = mock.patch.object(self.mgr.supervisor, "call", wraps=self.mgr.supervisor.call).start()
        self.addCleanup(mock.patch.stopall)
        media_calls = lambda: [c.args[2] for c in spy.call_args_list if c.args[1] == "im.media"]  # noqa: E731
        first = self._run_op(action="im_messages", plugin_id="demo-im", chat_id="c_rich", limit=30)
        self.assertEqual(first["state"], "done")
        block = first["data"]["messages"][0]["rich_blocks"][-1]
        self.assertEqual(block["resource_key"], "img_inline_1")
        self.assertNotIn("image_id", block, "a picture the page does not have yet comes without an id")
        deadline = time.monotonic() + 10.0  # Prewarmed in the background: the page does not ask for it.
        while time.monotonic() < deadline and not self.sync.known_plugin_images("demo-im", "thumb", ["img_inline_1"]):
            time.sleep(0.05)
        known = self.sync.known_plugin_images("demo-im", "thumb", ["img_inline_1"])
        self.assertIn("img_inline_1", known)
        self.assertEqual([call["resource_key"] for call in media_calls()], ["img_inline_1"])
        self.assertEqual(media_calls()[0]["variant"], "thumb")

        again = self._run_op(action="im_messages", plugin_id="demo-im", chat_id="c_rich", limit=30)
        self.assertEqual(again["data"]["messages"][0]["rich_blocks"][-1]["image_id"], known["img_inline_1"]["id"])
        shown = self._run_op(action="im_media", plugin_id="demo-im", chat_id="c_rich", msg_id="m_rich_1",
                             resource_key="img_inline_1", kind="image", variant="thumb")
        self.assertEqual(shown["data"]["image_id"], known["img_inline_1"]["id"])
        self.assertEqual(len(media_calls()), 1, "a picture the page has is answered without the plugin")

    def test_im_avatars_batch_reads_inside_the_plugin_data_dir_and_maps_keys_to_page_images(self):
        self.sync.inbox_once()
        base = {"action": "im_avatars", "plugin_id": "demo-im"}
        got = self._run_op(**base, keys=["av_ok", "av_ok", "av_out", "av_fake", "av_none"])
        self.assertEqual(got["state"], "done")
        shown = {row["key"]: row["image_id"] for row in got["data"]["avatars"]}
        self.assertEqual(set(shown), {"av_ok"})  # 重复的 key 只换一次，插件多给的不认
        self.assertRegex(shown["av_ok"], r"^[0-9a-f]{32}$")
        self.assertEqual(got["data"]["missing"], ["av_out", "av_fake", "av_none"])
        self.assertNotIn("file_path", json.dumps(got["data"]))

        with mock.patch.object(self.mgr.supervisor, "call", wraps=self.mgr.supervisor.call) as spy:
            known = self._run_op(**base, keys=["av_ok"])  # The page has it: neither the plugin nor the page is asked again.
        self.assertEqual(known["data"]["avatars"], [{"key": "av_ok", "image_id": shown["av_ok"]}])
        self.assertEqual([c for c in spy.call_args_list if c.args[1] == "im.avatars"], [])

        plain = self._run_op(**{**base, "plugin_id": "readonly-im"}, keys=["av_ok"])
        self.assertEqual(plain["data"]["error_code"], "unsupported")
        for bad in ([], ["x"] * (web_plugins.IM_AVATAR_KEYS_MAX + 1), [""], [7], "av_ok"):
            with self.subTest(keys=bad):
                self.assertEqual(self._run_op(**base, keys=bad)["state"], "failed")

        lane = app_web.WebSync.lane_of
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_avatars", "keys": ["a"]}}), "plugin-avatar")

    def test_im_chats_passes_folder_and_the_unread_and_mention_filters(self):
        self.sync.inbox_once()
        base = {"action": "im_chats", "plugin_id": "demo-im"}
        for flt in ("unread", "mention", "dm"):
            with self.subTest(filter=flt):
                got = self._run_op(**base, filter=flt)
                self.assertEqual(got["state"], "done")
                self.assertEqual(got["data"]["echo"]["filter"], flt)
        inside = self._run_op(**base, folder="f_box")
        self.assertEqual(inside["data"]["echo"]["folder"], "f_box")
        self.assertEqual(self._run_op(**base, filter="pinned")["state"], "failed")
        self.assertEqual(self._run_op(**base, folder="x" * 129)["state"], "failed")

    def test_contract_v81_lanes_and_v80_compatibility(self):
        self.assertGreaterEqual(web_sync.CONTRACT_VERSION, 81)
        self.assertEqual(web_sync.PLUGINS_FROM, 80)

        for read_act in (
            "im_chats",
            "im_contacts_search",
            "im_chats_search",
            "im_open_dm",
            "im_messages",
            "im_members",
            "workbench_view",
        ):
            self.assertEqual(app_web.WebSync.lane_of({"kind": "plugin_op", "payload": {"action": read_act}}), "plugin-read")

        for write_act in ("im_send", "im_reply", "workbench_action"):
            self.assertEqual(app_web.WebSync.lane_of({"kind": "plugin_op", "payload": {"action": write_act}}), "plugins")

        # Backward compatibility: v80 page still receives plugin:index with optional workbench[].
        self.web.contract = 80
        self.sync.inbox_once()
        pushed = self.sync.push_plugins(full=True, force=True)
        self.assertGreater(pushed, 0)
        idx = self._latest_index()
        self.assertLessEqual(web_plugins._json_bytes(idx), web_plugins.INDEX_MAX_BYTES)
        demo_row = next(item for item in idx["items"] if item["id"] == "demo-im")
        self.assertIn("workbench", demo_row)
        self.assertEqual([w["entry_id"] for w in demo_row["workbench"]], ["messages", "monitor"])
        self.assertEqual(demo_row["workbench"][0]["template"], "im_chat")

    def test_all_ten_new_ops_redaction_budget_and_three_state_outcomes(self):
        self.sync.inbox_once()
        self.sync.push_plugins(full=True, force=True)

        # Save a secret so log ring redactor masks it if echoed in message text.
        sec_ack = self._run_op(action="secret_set", plugin_id="demo-im", name="api_token", value="top-secret-token-value-123456")
        self.assertEqual(sec_ack["state"], "done")

        upserts_before = len(self.web.upserts)

        # 1. im_chats (read, https link sanitized, no secondary upsert push)
        r_chats = self._run_op(action="im_chats", plugin_id="demo-im", limit=20, filter="all")
        self.assertEqual(r_chats["state"], "done")
        self.assertEqual(r_chats["data"]["chats"][0]["open_url"], "https://chat.example.com/c/1")
        self.assertNotIn("open_url", r_chats["data"]["chats"][1])

        # Permission denied (-32008) on read preserves missing_scopes & reauth_hint.
        r_deny = self._run_op(action="im_chats", plugin_id="demo-im", since_rev="rev-deny")
        self.assertEqual(r_deny["state"], "done")
        self.assertFalse(r_deny["data"]["ok"])
        self.assertEqual(r_deny["data"]["error_code"], "permission_denied")
        self.assertEqual(r_deny["data"]["missing_scopes"], ["im:chat:read"])
        self.assertIn("重新授权", r_deny["data"]["reauth_hint"])

        # 2. im_contacts_search & 3. im_chats_search & 4. im_open_dm
        r_contacts = self._run_op(action="im_contacts_search", plugin_id="demo-im", query="林屿", include_bots=True)
        self.assertEqual(r_contacts["state"], "done")
        self.assertEqual(r_contacts["data"]["contacts"][0]["contact_id"], "u_lin")

        r_csearch = self._run_op(action="im_chats_search", plugin_id="demo-im", query="项目", limit=10)
        self.assertEqual(r_csearch["state"], "done")
        self.assertEqual(r_csearch["data"]["chats"][0]["chat_id"], "c_group_1")

        r_dm = self._run_op(action="im_open_dm", plugin_id="demo-im", contact_id="u_lin")
        self.assertEqual(r_dm["state"], "done")
        self.assertFalse(r_dm["data"]["has_history"])
        self.assertEqual(r_dm["data"]["draft_target"]["contact_id"], "u_lin")

        # 5. im_messages (readonly_preserved, secret redaction, url filter, 96 KiB truncation marker)
        r_msgs = self._run_op(action="im_messages", plugin_id="demo-im", chat_id="c_group_1", limit=30)
        self.assertEqual(r_msgs["state"], "done")
        self.assertTrue(r_msgs["data"]["readonly_preserved"])
        self.assertNotIn("top-secret-token-value-123456", r_msgs["data"]["messages"][0]["text"])
        self.assertIn("***", r_msgs["data"]["messages"][0]["text"])
        self.assertNotIn("open_url", r_msgs["data"]["messages"][1])

        r_huge = self._run_op(action="im_messages", plugin_id="demo-im", chat_id="c_huge", limit=40)
        self.assertEqual(r_huge["state"], "done")
        self.assertTrue(r_huge["data"]["truncated"])
        self.assertTrue(r_huge["data"]["has_more"])
        self.assertLessEqual(web_plugins._json_bytes(r_huge["data"]), web_plugins.IM_MESSAGES_MAX_BYTES)

        # 6. im_members
        r_mem = self._run_op(action="im_members", plugin_id="demo-im", chat_id="c_group_1", limit=100)
        self.assertEqual(r_mem["state"], "done")
        self.assertEqual(r_mem["data"]["members"][0]["id"], "u_lin")

        # 7. workbench_view & 8. workbench_action
        r_view = self._run_op(action="workbench_view", plugin_id="demo-im", entry_id="monitor", route="/")
        self.assertEqual(r_view["state"], "done")
        self.assertEqual(r_view["data"]["rev"], "wb-v1")

        r_act = self._run_op(
            action="workbench_action",
            plugin_id="demo-im",
            entry_id="monitor",
            action_id="refresh",
            client_action_id="act_001",
            payload={"force": True},
        )
        self.assertEqual(r_act["state"], "done")
        self.assertTrue(r_act["data"]["ok"])
        self.assertEqual(r_act["data"]["prefill_draft"]["target"], "butler")

        # None of the read / workbench RPCs triggered secondary plugin:index upserts.
        self.assertEqual(len(self.web.upserts), upserts_before)

        # 9. im_send: SENT + idempotent replay + mentions
        r_send = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_1234567890abcdef12345678",
            chat_id="c_group_1",
            text="你好 @林屿",
            mentions=[{"id": "u_lin", "name": "林屿", "is_all": False}],
        )
        self.assertEqual(r_send["state"], "done")
        self.assertEqual(r_send["data"]["outcome"], "SENT")
        self.assertFalse(r_send["data"]["replayed"])
        first_mid = r_send["data"]["msg_id"]

        r_replay = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_1234567890abcdef12345678",
            chat_id="c_group_1",
            text="你好 @林屿",
        )
        self.assertEqual(r_replay["data"]["outcome"], "SENT")
        self.assertTrue(r_replay["data"]["replayed"])
        self.assertEqual(r_replay["data"]["msg_id"], first_mid)

        # 10. im_reply + three-state errors (-32008, -32006, -32005, invalid outcome)
        r_reply = self._run_op(
            action="im_reply",
            plugin_id="demo-im",
            client_msg_id="cvm_reply_001",
            chat_id="c_group_1",
            reply_to_msg_id="m_1",
            in_thread=True,
            text="收到",
        )
        self.assertEqual(r_reply["data"]["outcome"], "SENT")

        r_perm = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_perm_001",
            chat_id="c_group_1",
            text="TRIGGER_PERM_DENIED",
        )
        self.assertEqual(r_perm["data"]["outcome"], "NOT_SENT")
        self.assertEqual(r_perm["data"]["error_code"], "permission_denied")
        self.assertEqual(r_perm["data"]["missing_scopes"], ["im:message.send_as_user"])
        self.assertIn("授权", r_perm["data"]["reauth_hint"])
        self.assertFalse(r_perm["data"]["retryable"])

        r_ns = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_ns_001",
            chat_id="c_group_1",
            text="TRIGGER_NOT_SENT",
        )
        self.assertEqual(r_ns["data"]["outcome"], "NOT_SENT")
        self.assertFalse(r_ns["data"]["retryable"])

        r_unc = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_unc_001",
            chat_id="c_group_1",
            text="TRIGGER_UNCERTAIN",
        )
        self.assertEqual(r_unc["data"]["outcome"], "UNCERTAIN")
        self.assertFalse(r_unc["data"]["retryable"])

        r_bad_out = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_bad_001",
            chat_id="c_group_1",
            text="TRIGGER_BAD_OUTCOME",
        )
        self.assertEqual(r_bad_out["data"]["outcome"], "UNCERTAIN")
        self.assertFalse(r_bad_out["data"]["retryable"])

        # Plugin without send_text capability cannot send.
        r_ro = self._run_op(
            action="im_send",
            plugin_id="readonly-im",
            client_msg_id="cvm_ro_001",
            chat_id="c_group_1",
            text="测试",
        )
        self.assertEqual(r_ro["data"]["outcome"], "NOT_SENT")
        self.assertEqual(r_ro["data"]["error_code"], "permission_denied")

    def test_validation_guards_and_workbench_dirty_notification_throttle(self):
        self.sync.inbox_once()
        self.sync.push_plugins(full=True, force=True)

        # client_msg_id > 50 chars rejected.
        bad_cid = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="x" * 51,
            chat_id="c_group_1",
            text="hi",
        )
        self.assertEqual(bad_cid["state"], "failed")

        # Oversized text (> 12 KiB) rejected.
        bad_text = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_big_001",
            chat_id="c_group_1",
            text="a" * 13000,
        )
        self.assertEqual(bad_text["state"], "failed")

        # Missing both chat_id and target rejected.
        bad_target = self._run_op(
            action="im_messages",
            plugin_id="demo-im",
        )
        self.assertEqual(bad_target["state"], "failed")

        # Live subprocess emits workbench.dirty notification -> updates memory badge & dirty_rev, triggers throttled push.
        wp = self.sync.ops.web_plugins
        upserts_before = len(self.web.upserts)
        with mock.patch.object(web_plugins, "WORKBENCH_DIRTY_THROTTLE_SECONDS", 0.05):
            r_dirty = self._run_op(
                action="im_send",
                plugin_id="demo-im",
                client_msg_id="cvm_dirty_001",
                chat_id="c_group_1",
                text="TRIGGER_DIRTY",
            )
            self.assertEqual(r_dirty["data"]["outcome"], "SENT")
            # Wait briefly for worker push triggered by workbench.dirty notification.
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if len(self.web.upserts) > upserts_before:
                    idx_now = self._latest_index()
                    row_now = next((item for item in idx_now["items"] if item["id"] == "demo-im"), None)
                    if row_now and row_now.get("workbench") and "badge" in row_now["workbench"][0]:
                        break
                time.sleep(0.02)
            self.assertGreater(len(self.web.upserts), upserts_before)

        idx = self._latest_index()
        demo_row = next(item for item in idx["items"] if item["id"] == "demo-im")
        wb0 = demo_row["workbench"][0]
        self.assertEqual(wb0["badge"], {"text": "3", "tone": "accent"})
        self.assertGreaterEqual(wb0["dirty_rev"], 1)

        # Oversized (> 1 KiB) dirty notification is safely ignored and nothing written to plugin data dir.
        ignored = wp.handle_workbench_dirty(
            "demo-im",
            {"entry_id": "messages", "scope": "chat", "chat_id": "c_1", "extra": "x" * 1100},
        )
        self.assertFalse(ignored)
        data_dir = self.paths.plugin_data_dir("demo-im")
        disk_files = [p for p in data_dir.rglob("*") if p.is_file() and p.name != ".home"]
        self.assertEqual(disk_files, [])

    def test_v87_im_media_file_uploads_through_chunked_channel_and_gates_capability(self):
        self.sync.inbox_once()
        base = {"action": "im_media", "plugin_id": "demo-im", "chat_id": "c_group_1", "msg_id": "m1", "kind": "file"}
        ok = self._run_op(**base, resource_key="doc_ok")
        self.assertEqual(ok["state"], "done")
        fid = ok["data"]["file_id"]
        self.assertIn(fid, self.web.uploads)
        self.assertEqual(ok["data"]["name"], "spec.pdf")
        self.assertEqual(ok["data"]["mime"], "application/pdf")
        self.assertEqual(b"".join(self.web.uploads[fid][1]), b"%PDF-1.4\nhello file\n")
        self.assertNotIn("file_path", ok["data"])

        for key, words in (("outside", "不在插件自己的数据目录里"), ("link", "软链"), ("mismatch", "大小和插件说的不一致")):
            with self.subTest(key=key):
                bad = self._run_op(**base, resource_key=key)
                self.assertEqual(bad["state"], "failed")
                self.assertIn(words, bad["message"])

        plain = self._run_op(**{**base, "plugin_id": "readonly-im"}, resource_key="doc_ok")
        self.assertEqual(plain["state"], "done")
        self.assertEqual(plain["data"]["error_code"], "unsupported")

    def test_v87_im_send_and_reply_with_files_stage_cleanly_and_check_capabilities(self):
        self.sync.inbox_once()
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
        pdf_bytes = b"%PDF-1.4\nbody"
        svg_bytes = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
        self.web.uploads["a" * 24] = ({"name": "shot.png", "mime": "image/png", "size": len(png_bytes), "done": True}, [png_bytes])
        self.web.uploads["b" * 24] = ({"name": "doc.pdf", "mime": "application/pdf", "size": len(pdf_bytes), "done": True}, [pdf_bytes])
        self.web.uploads["c" * 24] = ({"name": "vec.svg", "mime": "image/svg+xml", "size": len(svg_bytes), "done": True}, [svg_bytes])

        # Plant an expired leftover temp dir (>1h old) to verify automatic cleanup.
        data_dir = self.paths.plugin_data_dir("demo-im")
        stale_dir = data_dir / "outbound-uploads" / "op-stale-001"
        stale_dir.mkdir(parents=True, exist_ok=True)
        (stale_dir / "old.bin").write_bytes(b"stale")
        old_ts = time.time() - 7200
        os.utime(stale_dir, (old_ts, old_ts))

        files_payload = [
            {"id": "a" * 24, "name": "shot.png", "mime": "image/png", "size": len(png_bytes)},
            {"id": "b" * 24, "name": "doc.pdf", "mime": "application/pdf", "size": len(pdf_bytes)},
            {"id": "c" * 24, "name": "vec.svg", "mime": "image/svg+xml", "size": len(svg_bytes)},
        ]
        res = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_files_0000000000000001",
            chat_id="c_group_1",
            text="",
            files=files_payload,
        )
        self.assertEqual(res["state"], "done")
        self.assertEqual(res["data"]["outcome"], "SENT")
        self.assertEqual(res["data"]["sent_count"], 3)
        self.assertEqual(res["data"]["failed_count"], 0)
        self.assertEqual(len(res["data"]["msg_ids"]), 3)

        recorded = json.loads((data_dir / "last_send_files.json").read_text(encoding="utf-8"))
        self.assertEqual([r["kind"] for r in recorded], ["image", "file", "file"])
        self.assertTrue(all(r["mode"] == 0o600 for r in recorded))
        self.assertEqual(recorded[0]["sha256"], hashlib.sha256(png_bytes).hexdigest())
        self.assertEqual(recorded[1]["disk_len"], len(pdf_bytes))
        # Both the active staging dir and expired stale dir must be removed after RPC.
        self.assertFalse(stale_dir.exists())
        leftover_dirs = list((data_dir / "outbound-uploads").iterdir()) if (data_dir / "outbound-uploads").exists() else []
        self.assertEqual(leftover_dirs, [])

        # im_reply also allows empty text with files.
        r_rep = self._run_op(
            action="im_reply",
            plugin_id="demo-im",
            client_msg_id="cvm_files_0000000000000002",
            chat_id="c_group_1",
            reply_to_msg_id="m_1",
            text="",
            files=[files_payload[0]],
        )
        self.assertEqual(r_rep["state"], "done")
        self.assertEqual(r_rep["data"]["outcome"], "SENT")

        # Capability gating: text-only plugin rejects image/file sends with permission_denied.
        self._install_plugin("text-only-im", send_text=True, send_image=False, send_file=False)
        self.sync.push_plugins(full=True, force=True)
        r_no_img = self._run_op(
            action="im_send",
            plugin_id="text-only-im",
            client_msg_id="cvm_files_0000000000000003",
            chat_id="c_group_1",
            text="",
            files=[files_payload[0]],
        )
        self.assertEqual(r_no_img["data"]["outcome"], "NOT_SENT")
        self.assertEqual(r_no_img["data"]["error_code"], "permission_denied")

        r_no_file = self._run_op(
            action="im_send",
            plugin_id="text-only-im",
            client_msg_id="cvm_files_0000000000000004",
            chat_id="c_group_1",
            text="",
            files=[files_payload[1]],
        )
        self.assertEqual(r_no_file["data"]["outcome"], "NOT_SENT")
        self.assertEqual(r_no_file["data"]["error_code"], "permission_denied")

    def test_v87_im_card_summary_card_pinned_total_and_search_metadata(self):
        self.sync.inbox_once()
        r_chats = self._run_op(action="im_chats", plugin_id="demo-im", filter="all", limit=20)
        self.assertEqual(r_chats["state"], "done")
        self.assertEqual(r_chats["data"]["pinned_total"], 3)
        self.assertEqual(len(r_chats["data"]["pinned"]), 1)

        r_contacts = self._run_op(action="im_contacts_search", plugin_id="demo-im", query="林屿")
        self.assertEqual(r_contacts["data"]["contacts"][0]["avatar_key"], "av_lin")
        self.assertEqual(r_contacts["data"]["contacts"][0]["match_source"], "remote")

        r_csearch = self._run_op(action="im_chats_search", plugin_id="demo-im", query="项目")
        self.assertEqual(r_csearch["data"]["chats"][0]["avatar_key"], "av_grp")
        self.assertEqual(r_csearch["data"]["chats"][0]["match_source"], "remote")

        r_card = self._run_op(action="im_messages", plugin_id="demo-im", chat_id="c_card", limit=20)
        self.assertEqual(r_card["state"], "done")
        msgs = r_card["data"]["messages"]
        self.assertEqual(len(msgs), 3)

        ok_card = msgs[0]["card"]
        self.assertEqual(ok_card["header"]["tone"], "green")
        self.assertEqual(ok_card["header"]["open_url"], "mailto:ops@example.com")
        actions = ok_card["blocks"][2]["items"]
        self.assertEqual(actions[0]["url"], "https://chat.example.com/job/1")
        self.assertNotIn("url", actions[1])  # javascript: stripped

        big_card = msgs[1]["card"]
        self.assertTrue(big_card["truncated"])
        self.assertLessEqual(web_plugins._json_bytes(big_card), web_plugins.IM_CARD_MAX_BYTES)
        self.assertEqual(big_card["blocks"][-1]["type"], "note")

        sc = msgs[2]["summary_card"]
        self.assertEqual(sc["variant"], "forward")
        self.assertEqual(sc["url"], "https://chat.example.com/f/1")
        self.assertEqual(sc["count"], 3)
        self.assertEqual(len(sc["previews"]), 2)

    def test_im_search_aggregated_and_legacy_fallback(self):
        self.sync.inbox_once()
        # 1) Single-roundtrip aggregated search with contacts, chats and sanitized message snippets.
        r_agg = self._run_op(
            action="im_search",
            plugin_id="demo-im",
            query="排期",
            limit=10,
            include_bots=True,
            include_remote=True,
        )
        self.assertEqual(r_agg["state"], "done")
        data = r_agg["data"]
        self.assertEqual(data["contacts"][0]["contact_id"], "u_lin")
        self.assertEqual(data["chats"][0]["chat_id"], "c_group_1")
        self.assertEqual(len(data["messages"]), 1)
        hit = data["messages"][0]
        self.assertEqual(hit["msg_id"], "m_hit_1")
        self.assertNotIn("top-secret-token-value-123456", hit["snippet"])
        self.assertNotIn("open_url", hit)

        # 2) Legacy plugin returning ERR_METHOD_NOT_FOUND automatically falls back to dual search RPCs.
        r_fb = self._run_op(
            action="im_search",
            plugin_id="demo-im",
            query="项目",
            chat_id="c_legacy",
        )
        self.assertEqual(r_fb["state"], "done")
        fb_data = r_fb["data"]
        self.assertTrue(fb_data["fallback"])
        self.assertEqual(fb_data["contacts"][0]["contact_id"], "u_lin")
        self.assertEqual(fb_data["chats"][0]["chat_id"], "c_group_1")
        self.assertEqual(fb_data["messages"], [])

    def test_im_send_echoes_message_and_chat_summary_with_budget_guard(self):
        self.sync.inbox_once()
        r_echo = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_echo_00000000000000001",
            chat_id="c_group_1",
            text="TRIGGER_ECHO",
        )
        self.assertEqual(r_echo["state"], "done")
        d = r_echo["data"]
        self.assertEqual(d["outcome"], "SENT")
        self.assertEqual(d["message"]["text"], "回执直带正文")
        self.assertEqual(d["message"]["open_url"], "https://chat.example.com/m/echo")
        card_actions = d["message"]["card"]["blocks"][0]["items"]
        self.assertEqual(card_actions[0]["url"], "https://chat.example.com/ok")
        self.assertNotIn("url", card_actions[1])
        self.assertEqual(d["chat_summary"]["chat_id"], "c_group_1")
        self.assertNotIn("open_url", d["chat_summary"])

        # Oversized echoed message/summary must be dropped gracefully rather than failing a SENT receipt.
        r_huge = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_echo_00000000000000002",
            chat_id="c_group_1",
            text="TRIGGER_HUGE_ECHO",
        )
        self.assertEqual(r_huge["state"], "done")
        self.assertEqual(r_huge["data"]["outcome"], "SENT")
        self.assertNotIn("message", r_huge["data"])
        self.assertNotIn("chat_summary", r_huge["data"])

    def test_im_avatars_batch_thumb_only_off_lock_and_media_share(self):
        import struct
        import zlib
        from covey.app.web import web_images

        def make_png(rgb):
            def chunk(kind, data):
                return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
            raw = zlib.compress(b"\x00" + bytes(rgb))
            return (
                b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", raw)
                + chunk(b"IEND", b"")
            )

        self.sync.images_ready()
        images = self.sync.images
        assert images is not None
        seen_calls = []
        urgent_flags = []
        lock_free_during_upload = []

        orig_request = self.sync.client.request

        def traced_request(method, path, body=None):
            seen_calls.append((method, path, body))
            urgent_flags.append(bool(getattr(self.sync.client.local, "media", False)))
            if path in ("/sync/image", "/sync/images/batch"):
                got_lock = images.lock.acquire(blocking=False)
                lock_free_during_upload.append(got_lock)
                if got_lock:
                    images.lock.release()
            return orig_request(method, path, body)

        items = [(make_png((i * 40, 20, 30)), "image/png") for i in range(4)]
        with mock.patch.object(self.sync.client, "request", side_effect=traced_request), \
                mock.patch.object(web_images, "write_json", wraps=web_images.write_json) as mock_write:
            uploaded = self.sync.put_plugin_images(items, thumb_only=True)
            images.wait_background(5.0)

        self.assertEqual(len(uploaded), 4)
        self.assertTrue(all(u and u["id"] for u in uploaded))
        have_calls = [body for _, path, body in seen_calls if path == "/sync/images/have"]
        batch_calls = [body for _, path, body in seen_calls if path == "/sync/image" and isinstance(body, dict) and isinstance(body.get("items"), list)]
        img_calls = [body for _, path, body in seen_calls if path == "/sync/image" and not (isinstance(body, dict) and isinstance(body.get("items"), list))]
        self.assertEqual(len(have_calls), 1, "batch should issue a single /sync/images/have request")
        self.assertEqual(have_calls[0].get("v"), "thumb")
        self.assertEqual(len(batch_calls), 1, "thumb_only batch should pack into one batch POST /sync/image request")
        self.assertEqual(len(batch_calls[0]["items"]), 4)
        self.assertTrue(all(row["v"] == "thumb" for row in batch_calls[0]["items"]))
        self.assertEqual(len(img_calls), 0)
        self.assertTrue(all(urgent_flags), "all batch image calls must take the pictures' own share (media())")
        self.assertTrue(all(lock_free_during_upload), "network image upload must not hold WebImages.lock")
        self.assertEqual(mock_write.call_count, 1, "batch should flush images.json only once at the end")

        # Older server or restricted gateway returning 403 on batch POST /sync/image cools down 600s and falls back to single /sync/image uploads.
        seen_calls.clear()
        lock_free_during_upload.clear()
        urgent_flags.clear()
        more_items = [(make_png((10, i * 50, 80)), "image/png") for i in range(3)]

        def traced_403(method, path, body=None):
            seen_calls.append((method, path, body))
            urgent_flags.append(bool(getattr(self.sync.client.local, "media", False)))
            is_batch = path == "/sync/image" and isinstance(body, dict) and isinstance(body.get("items"), list)
            if is_batch:
                raise app_web.WebError("http 403", 403)
            if path == "/sync/image":
                got_lock = images.lock.acquire(blocking=False)
                lock_free_during_upload.append(got_lock)
                if got_lock:
                    images.lock.release()
            return orig_request(method, path, body)

        with mock.patch.object(self.sync.client, "request", side_effect=traced_403):
            fb_uploaded = self.sync.put_plugin_images(more_items, thumb_only=True)
            images.wait_background(5.0)
        self.assertEqual(len(fb_uploaded), 3)
        self.assertTrue(all(u and u["id"] for u in fb_uploaded))
        self.assertEqual(len([b for _, p, b in seen_calls if p == "/sync/image" and isinstance(b, dict) and isinstance(b.get("items"), list)]), 1)
        self.assertEqual(len([b for _, p, b in seen_calls if p == "/sync/image" and not (isinstance(b, dict) and isinstance(b.get("items"), list))]), 3)
        self.assertGreater(images._batch_unsupported_until, 0.0)
        self.assertTrue(all(urgent_flags))
        self.assertTrue(all(lock_free_during_upload))

        # Subsequent full upload for the same bytes upgrades from thumb_only to full.
        seen_calls.clear()
        with mock.patch.object(self.sync.client, "request", side_effect=traced_request):
            full_res = self.sync.put_plugin_image(items[0][0], "image/png", full=True)
            images.wait_background(5.0)
        self.assertEqual(full_res["id"], uploaded[0]["id"])
        full_parts = [body["v"] for _, path, body in seen_calls if path == "/sync/image"]
        self.assertIn("full", full_parts)

    def test_readonly_plugin_op_skips_ledger_and_op_lanes_parallel(self):
        import threading

        # 1) Read-only plugin_op must not write inbox.json ledger at all; write plugin_op still persists.
        self.sync.inbox_once()
        with mock.patch.object(self.sync.ledger, "_save", wraps=self.sync.ledger._save) as spy_save:
            r_read = self._run_op(action="im_chats", plugin_id="demo-im", filter="all", limit=10)
            self.assertEqual(r_read["state"], "done")
            self.assertEqual(spy_save.call_count, 0, "read-only plugin_op must skip inbox ledger disk writes")

            # Remote plugin_op ack goes at once; only its retry after HTTP 429 is paced.
            paced = []
            ack_hits = {"n": 0}
            orig_req = self.sync.client.request

            def flaky_ack(method, path, body=None):
                if path == "/sync/ack":
                    ack_hits["n"] += 1
                    if ack_hits["n"] == 1:
                        raise app_web.WebError("http 429", 429)
                return orig_req(method, path, body)

            with (mock.patch.object(self.sync.client, "is_remote", return_value=True),
                  mock.patch.object(self.sync.plugin_ack_pacer, "wait", side_effect=lambda ev=None: paced.append(ev) or 0.0),
                  mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited,
                  mock.patch.object(self.sync.client, "request", side_effect=flaky_ack)):
                ok = self.sync.ack("plugin_op", 9001, "op_429_test", "done", self.sync.ledger, None, data={"ok": True}, message="", skip_ledger=True)
            self.assertTrue(ok)
            self.assertEqual(ack_hits["n"], 2, "ack must retry once after HTTP 429")
            self.assertEqual(len(paced), 1, "only the 429 retry of a remote plugin_op ack is paced, not the first ack")
            waited.assert_called_with(app_web.ACK_429_RETRY_WAIT)

            r_write = self._run_op(
                action="im_send",
                plugin_id="demo-im",
                client_msg_id="cvm_ledger_000000000000001",
                chat_id="c_group_1",
                text="写盘校验",
            )
            self.assertEqual(r_write["state"], "done")
            self.assertGreaterEqual(spy_save.call_count, 2, "write plugin_op must still persist ledger take/finish/acked")

        # 2) OpLanes runs plugin-read up to 4 in parallel while keeping plugins write lane strictly serial.
        lanes = app_web.OpLanes(lambda _msg: None, app_web.PLUGIN_LANE_CONCURRENCY)
        barrier = threading.Barrier(4, timeout=3.0)
        read_reached = []

        def read_work(idx):
            barrier.wait()
            read_reached.append(idx)

        events = [lanes.put("plugin-read", lambda i=i: read_work(i)) for i in range(4)]
        self.assertTrue(all(ev.wait(3.0) for ev in events), "4 plugin-read ops should run concurrently")
        self.assertEqual(sorted(read_reached), [0, 1, 2, 3])

        write_order = []
        write_active = {"n": 0, "max": 0}
        wlock = threading.Lock()

        def write_work(idx):
            with wlock:
                write_active["n"] += 1
                write_active["max"] = max(write_active["max"], write_active["n"])
            time.sleep(0.03)
            with wlock:
                write_order.append(idx)
                write_active["n"] -= 1

        wevents = [lanes.put("plugins", lambda i=i: write_work(i)) for i in range(3)]
        self.assertTrue(all(ev.wait(3.0) for ev in wevents))
        self.assertEqual(write_order, [0, 1, 2], "plugins write lane must stay FIFO ordered")
        self.assertEqual(write_active["max"], 1, "plugins write lane must never exceed concurrency 1")

    def test_topic_threads_drawer_and_local_mark_read_end_to_end(self):
        self.sync.inbox_once()
        self.sync.push_plugins(full=True, force=True)

        # Save a secret so redaction is verified on im_threads root_message.
        self._run_op(action="secret_set", plugin_id="demo-im", name="api_token", value="top-secret-token-value-123456")

        lane = app_web.WebSync.lane_of
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_threads", "chat_id": "c_topic_1"}}), "plugin-read")
        self.assertEqual(
            lane({"kind": "plugin_op", "payload": {"action": "im_threads", "chat_id": "c_topic_1", "after_thread_pos": 120}}),
            "plugin-poll",
        )
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_thread_messages", "chat_id": "c_topic_1", "thread_id": "omt_1"}}), "plugin-read")
        self.assertEqual(
            lane({"kind": "plugin_op", "payload": {"action": "im_thread_messages", "chat_id": "c_topic_1", "thread_id": "omt_1", "after_thread_pos": 8}}),
            "plugin-poll",
        )
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_mark_read", "chat_id": "c_topic_1", "read_pos": 120}}), "plugin-mark-read")

        # 1) im_threads & im_thread_messages are readonly (skip ledger writes), sanitize root_message & enforce 160 KiB budget.
        with mock.patch.object(self.sync.ledger, "_save", wraps=self.sync.ledger._save) as spy_save:
            r_threads = self._run_op(action="im_threads", plugin_id="demo-im", chat_id="c_topic_1", limit=20)
            self.assertEqual(r_threads["state"], "done")
            d_threads = r_threads["data"]
            self.assertTrue(d_threads["readonly_preserved"])
            self.assertEqual(len(d_threads["threads"]), 1)
            root_msg = d_threads["threads"][0]["root_message"]
            self.assertNotIn("top-secret-token-value-123456", root_msg["text"])
            self.assertNotIn("open_url", root_msg)
            card_items = root_msg["card"]["blocks"][0]["items"]
            self.assertEqual(card_items[0]["url"], "https://chat.example.com/t/1")
            self.assertNotIn("url", card_items[1])

            r_huge = self._run_op(action="im_threads", plugin_id="demo-im", chat_id="c_topic_huge", limit=40)
            self.assertEqual(r_huge["state"], "done")
            self.assertTrue(r_huge["data"]["truncated"])
            self.assertLessEqual(web_plugins._json_bytes(r_huge["data"]), web_plugins.IM_THREADS_MAX_BYTES)

            r_drawer = self._run_op(action="im_thread_messages", plugin_id="demo-im", chat_id="c_topic_1", thread_id="omt_1", root_msg_id="om_r1", limit=30)
            self.assertEqual(r_drawer["state"], "done")
            self.assertTrue(r_drawer["data"]["readonly_preserved"])
            self.assertNotIn("open_url", r_drawer["data"]["root_message"])
            self.assertEqual(r_drawer["data"]["messages"][0]["open_url"], "https://chat.example.com/r/1")
            self.assertEqual(spy_save.call_count, 0)

        # Unsupported plugin returns error_code=unsupported cleanly.
        r_unsup_t = self._run_op(action="im_threads", plugin_id="readonly-im", chat_id="c_topic_1")
        self.assertEqual(r_unsup_t["data"]["error_code"], "unsupported")
        r_unsup_m = self._run_op(action="im_mark_read", plugin_id="readonly-im", chat_id="c_topic_1", read_pos=10)
        self.assertEqual(r_unsup_m["data"]["error_code"], "unsupported")

        # 2) im_mark_read updates sidebar badge and pushes plugin:index after its ack (not before it, and only when the badge
        # moved), and never fails valid payloads.
        def badge_pushed(before: int, want) -> dict:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if len(self.web.upserts) > before:
                    idx = self._latest_index()
                    demo = next(item for item in idx["items"] if item["id"] == "demo-im")
                    if demo["workbench"][0].get("badge") == want:
                        return idx
                time.sleep(0.05)
            self.fail(f"plugin:index with badge {want!r} not pushed after im_mark_read")

        upserts_before = len(self.web.upserts)
        with mock.patch.object(self.sync, "before_ack", wraps=self.sync.before_ack) as spy_before_ack:
            r_mark = self._run_op(action="im_mark_read", plugin_id="demo-im", entry_id="messages", chat_id="c_topic_1", read_pos=120)
        spy_before_ack.assert_not_called()  # No rebuild of every plugin's items before the ack.
        self.assertEqual(r_mark["state"], "done")
        self.assertTrue(r_mark["data"]["ok"])
        self.assertEqual(r_mark["data"]["local_read_pos"], 120)
        self.assertEqual(r_mark["data"]["total_unmuted_unread"], 2)
        badge_pushed(upserts_before, {"text": "2", "tone": "fail"})

        upserts_before = len(self.web.upserts)
        r_mark_zero = self._run_op(action="im_mark_read", plugin_id="demo-im", entry_id="messages", chat_id="c_topic_1", read_pos=999)
        self.assertEqual(r_mark_zero["state"], "done")
        self.assertEqual(r_mark_zero["data"]["total_unmuted_unread"], 0)
        idx2 = badge_pushed(upserts_before, None)
        demo2 = next(item for item in idx2["items"] if item["id"] == "demo-im")
        self.assertIsNone(demo2["workbench"][0].get("badge"))

        self.assertEqual(self._run_op(action="im_mark_read", plugin_id="demo-im", chat_id="c_topic_1", read_pos=-1)["state"], "failed")
        self.assertEqual(self._run_op(action="im_threads", plugin_id="demo-im", chat_id="c_topic_1", limit=41)["state"], "failed")

        # 3) im_send(topic_title) & im_reply(thread_id, sync_to_chat) echo thread metadata safely.
        r_new_topic = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_topic_0000000000001",
            chat_id="c_topic_1",
            topic_title="新议题标题",
            text="正文说明",
        )
        self.assertEqual(r_new_topic["state"], "done")
        self.assertEqual(r_new_topic["data"]["thread_id"], "omt_new_1")
        self.assertEqual(r_new_topic["data"]["thread"]["topic_title"], "新议题标题")
        self.assertNotIn("open_url", r_new_topic["data"]["thread"]["root_message"])

        r_treply = self._run_op(
            action="im_reply",
            plugin_id="demo-im",
            client_msg_id="cvm_treply_000000000001",
            chat_id="c_group_1",
            reply_to_msg_id="om_r1",
            in_thread=True,
            thread_id="omt_1",
            sync_to_chat=True,
            text="同步发群的回复",
        )
        self.assertEqual(r_treply["state"], "done")
        self.assertEqual(r_treply["data"]["thread_id"], "omt_1")
        self.assertEqual(r_treply["data"]["reply_count"], 9)

    def test_manual_refresh_force_refresh_the_summary_and_incremental_reads_reach_the_plugin(self):
        self.sync.inbox_once()
        base = {"action": "im_chats", "plugin_id": "demo-im", "filter": "all", "limit": 40}
        forced = self._run_op(**base, force_refresh=True)
        self.assertEqual(forced["state"], "done")
        self.assertIs(forced["data"]["echo"]["force_refresh"], True)
        self.assertEqual(forced["data"]["summary"], {"unread_unmuted_chats": 3, "total_unmuted_unread": 12},
                         "summary keeps only snake_case names with non-negative integers")
        plain = self._run_op(**base)
        self.assertIs(plain["data"]["echo"]["force_refresh"], False, "force_refresh goes to the plugin only when set")
        self.assertEqual(self._run_op(**base, force_refresh="yes")["state"], "failed")
        newer = self._run_op(action="im_messages", plugin_id="demo-im", chat_id="c_echo", after_msg_id="om_9")
        self.assertEqual(newer["data"]["echo"]["after_msg_id"], "om_9")

        lane = app_web.WebSync.lane_of
        self.assertEqual(lane({"kind": "plugin_op", "payload": {**base, "since_rev": "r1"}}), "plugin-poll")
        self.assertEqual(lane({"kind": "plugin_op", "payload": {**base, "since_rev": "r1", "force_refresh": True}}), "plugin-read",
                         "the owner's refresh does not queue behind the quiet refreshes")
        self.assertEqual(app_web.PLUGIN_LANE_CONCURRENCY["plugin-poll"], 2)
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_mark_read", "chat_id": "c_1", "read_pos": 3}}),
                         "plugin-mark-read", "a local read is not behind a send with attachments")

    def test_a_dirty_hint_pushes_the_index_alone_and_the_detail_keeps_no_live_fields(self):
        self.sync.inbox_once()
        wp = self.sync.ops.web_plugins
        self.sync.push_plugins(full=True, force=True)
        before = len(self.web.upserts)
        with mock.patch.object(web_plugins, "WORKBENCH_DIRTY_THROTTLE_SECONDS", 60.0):
            self.assertTrue(wp.handle_workbench_dirty(
                "demo-im", {"entry_id": "messages", "scope": "chat", "chat_id": "c_1", "badge": {"text": "5", "tone": "fail"}}))
            wp.wait_workers(timeout=5.0)
            self.addCleanup(lambda: wp._dirty_timer and wp._dirty_timer.cancel())
        self.sync.push_plugins(force=True)
        pushed = [each["key"] for body in self.web.upserts[before:] for each in body.get("items") or ()]
        self.assertIn(web_plugins.INDEX_KEY, pushed)
        self.assertNotIn(web_plugins.ITEM_PREFIX + "demo-im", pushed, "a dirty hint is one upsert (plugin:index), not two")
        wb = next(item for item in self._latest_index()["items"] if item["id"] == "demo-im")["workbench"][0]
        self.assertEqual(wb["badge"], {"text": "5", "tone": "fail"})
        detail = wp.build_all()[web_plugins.ITEM_PREFIX + "demo-im"]
        self.assertTrue(detail["workbench"])
        for row in detail["workbench"]:
            self.assertFalse(set(row) & set(web_plugins.WORKBENCH_LIVE_FIELDS), row)

    def test_a_local_read_does_not_shadow_the_later_dirty_hints_that_name_no_entry(self):
        self.sync.inbox_once()
        wp = self.sync.ops.web_plugins
        self.addCleanup(lambda: wp._dirty_timer and wp._dirty_timer.cancel())
        with mock.patch.object(web_plugins, "WORKBENCH_DIRTY_THROTTLE_SECONDS", 60.0), mock.patch.object(wp, "_spawn_worker"):
            wp.handle_workbench_dirty("demo-im", {"scope": "chats", "badge": {"text": "5", "tone": "fail"}})
            read = self._run_op(action="im_mark_read", plugin_id="demo-im", chat_id="c_topic_1", read_pos=120)
            self.assertEqual(read["state"], "done")
            wb = next(item for item in wp.build_all()[web_plugins.INDEX_KEY]["items"] if item["id"] == "demo-im")["workbench"][0]
            self.assertEqual(wb["badge"], {"text": "2", "tone": "fail"}, "the local read's total shows at once")
            wp.handle_workbench_dirty("demo-im", {"scope": "chat", "chat_id": "c_9", "badge": {"text": "7", "tone": "fail"}})
        wb = next(item for item in wp.build_all()[web_plugins.INDEX_KEY]["items"] if item["id"] == "demo-im")["workbench"][0]
        self.assertEqual(wb["badge"], {"text": "7", "tone": "fail"})
        self.assertEqual(wb["dirty_log"][-1], {"rev": wb["dirty_rev"], "chats": ["c_9"]})
        self.assertEqual([ev["rev"] for ev in wb["dirty_log"]], sorted(ev["rev"] for ev in wb["dirty_log"]))

    def test_plugin_notifications_do_not_hold_the_plugins_stdout_reader(self):
        import threading
        from types import SimpleNamespace

        self.sync.inbox_once()
        wp = self.sync.ops.web_plugins
        # 1) auth.status: the push of the new login state goes on a worker, not on the reader.
        let_go = threading.Event()
        pushed = threading.Event()
        wp.on_changed = lambda: (let_go.wait(5.0), pushed.set())
        began = time.monotonic()
        self.assertTrue(wp.handle_auth_status("demo-im", {"tracks": [{"track_id": "web", "state": "signed_in"}]}))
        self.assertLess(time.monotonic() - began, 1.0)
        let_go.set()
        self.assertTrue(pushed.wait(5.0))
        wp.wait_workers(timeout=5.0)

        # 2) channel.status / plugin.status: the state is in memory at once, the runtime file is written off the reader.
        sup = self.mgr.supervisor
        let_go.clear()
        wrote = threading.Event()
        with mock.patch.object(sup, "_persist_runtime", side_effect=lambda: (let_go.wait(5.0), wrote.set())):
            began = time.monotonic()
            sup._on_notification("demo-im", "channel.status", {"state": "connected"})
            sup._on_notification("demo-im", "plugin.status", {"state": "degraded", "summary": "慢"})
            self.assertLess(time.monotonic() - began, 1.0)
            self.assertEqual(sup.get_managed("demo-im").report["state"], "degraded")
            let_go.set()
            self.assertTrue(wrote.wait(5.0))
            deadline = time.monotonic() + 5.0
            while sup._persist_thread is not None and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertIsNone(sup._persist_thread)

        # 3) The Bridge binds the listener when it attaches the manager, not on the page's first operation.
        fresh = web_plugins.WebPlugins(SimpleNamespace(runtime=self.runtime, state_dir=self.state))
        sup._on_notification("demo-im", "workbench.dirty", {"entry_id": "messages", "scope": "chats"})
        self.assertNotIn(("demo-im", "messages"), fresh._workbench_state)
        fresh.bind_live()
        sup._on_notification("demo-im", "workbench.dirty", {"entry_id": "messages", "scope": "chats"})
        self.assertIn(("demo-im", "messages"), fresh._workbench_state)
        fresh.wait_workers(timeout=5.0)

    def test_workbench_dirty_chat_ids_badge_rev_and_avatar_path_cache(self):
        from covey.core import plugin_media

        self.sync.inbox_once()
        wp = self.sync.ops.web_plugins
        self.addCleanup(lambda: self.sync.images and self.sync.images.wait_background(5.0))

        # 1) dirty_log carries chat_ids / all, and badge_rev only increments when badge actually changes.
        with mock.patch.object(web_plugins, "WORKBENCH_DIRTY_THROTTLE_SECONDS", 60.0):
            self.assertTrue(wp.handle_workbench_dirty("demo-im", {"entry_id": "messages", "scope": "chat", "chat_id": "c_1", "badge": {"text": "2", "tone": "fail"}}))
            self.assertTrue(wp.handle_workbench_dirty("demo-im", {"entry_id": "messages", "scope": "chat", "chat_id": "c_2", "badge": {"text": "2", "tone": "fail"}}))
            self.assertTrue(wp.handle_workbench_dirty("demo-im", {"entry_id": "messages", "scope": "chats", "chat_ids": ["c_3", "c_1"]}))
            self.assertTrue(wp.handle_workbench_dirty("demo-im", {"entry_id": "messages", "scope": "chats"}))
        self.sync.push_plugins(full=True, force=True)
        idx = self._latest_index()
        wb = next(item for item in idx["items"] if item["id"] == "demo-im")["workbench"][0]
        self.assertEqual(wb["badge"], {"text": "2", "tone": "fail"})
        self.assertEqual(wb["badge_rev"], 1, "identical badge update must not bump badge_rev")
        logs = wb.get("dirty_log") or []
        self.assertEqual(len(logs), 4)
        self.assertEqual(logs[0]["chats"], ["c_1"])
        self.assertEqual(logs[1]["chats"], ["c_2"])
        self.assertEqual(logs[2]["chats"], ["c_3", "c_1"])
        self.assertTrue(logs[3].get("all"))

        # 2) im_avatars second fetch reuses images.json path cache without re-reading picture bytes.
        first = self._run_op(action="im_avatars", plugin_id="demo-im", keys=["av_ok"])
        self.assertEqual(first["state"], "done")
        if self.sync.images is not None:
            self.sync.images.wait_background(5.0)
        with mock.patch.object(plugin_media, "read_picture", side_effect=AssertionError("hot avatar must skip read_picture")):
            second = self._run_op(action="im_avatars", plugin_id="demo-im", keys=["av_ok"])
        self.assertEqual(second["state"], "done")
        self.assertEqual(second["data"]["avatars"], first["data"]["avatars"])

    def test_im_messages_around_pos_rich_blocks_link_cards_reactions_and_members_counts(self):
        self.sync.inbox_once()
        # 1) around_pos validation: reject 0 / negative / non-int, allow positive int.
        for bad in (0, -5, "abc", True):
            with self.subTest(around_pos=bad):
                res_bad = self._run_op(action="im_messages", plugin_id="demo-im", chat_id="c_rich", around_pos=bad)
                self.assertEqual(res_bad["state"], "failed")

        ok = self._run_op(action="im_messages", plugin_id="demo-im", chat_id="c_rich", around_pos=90, limit=30)
        self.assertEqual(ok["state"], "done")
        data = ok["data"]
        self.assertEqual(data["around_pos"], 90)
        self.assertEqual(data["anchor_msg_id"], "m_rich_1")
        self.assertIs(data["has_newer"], True)
        msg = data["messages"][0]
        self.assertIs(msg["is_edited"], True)
        # rich_blocks: unknown marks filtered, javascript: link downgraded to plain text.
        para_spans = msg["rich_blocks"][0]["spans"]
        self.assertEqual(para_spans[0]["marks"], ["bold", "italic"])
        self.assertEqual(para_spans[1]["href"], "https://chat.example.com/doc/1")
        self.assertEqual(para_spans[2]["type"], "text")
        self.assertNotIn("href", para_spans[2])
        self.assertEqual(para_spans[3]["emoji"], "👍")
        self.assertEqual(msg["rich_blocks"][2]["resource_key"], "img_inline_1")
        # link_cards: safe url preserved, javascript: url stripped.
        self.assertEqual(len(msg["link_cards"]), 2)
        self.assertEqual(msg["link_cards"][0]["url"], "https://chat.example.com/doc/1")
        self.assertNotIn("url", msg["link_cards"][1])
        # reactions: count <= 0 dropped, read-only fields preserved.
        self.assertEqual(len(msg["reactions"]), 1)
        self.assertEqual(msg["reactions"][0]["key"], "THUMBSUP")
        self.assertEqual(msg["reactions"][0]["users"], ["我", "林屿"])
        self.assertIs(msg["reactions"][0]["is_self"], True)

        # 2) im_members passes through human_count / bot_count / avatar_key / alias.
        mem = self._run_op(action="im_members", plugin_id="demo-im", chat_id="c_group_1", limit=100)
        self.assertEqual(mem["state"], "done")
        self.assertEqual(mem["data"]["human_count"], 1)
        self.assertEqual(mem["data"]["bot_count"], 1)
        self.assertEqual(mem["data"]["members"][0]["avatar_key"], "av_lin")
        self.assertEqual(mem["data"]["members"][0]["alias"], "linyu")


if __name__ == "__main__":
    unittest.main()
