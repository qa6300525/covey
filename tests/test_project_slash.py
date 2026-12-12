"""Feishu slash shortcuts to reach project leads directly (core/project_slash.py, cards/project_slash.py,
feishu/slash_commands.py sync_dynamic, app/project/project_slash.py):

- Option 1: /p (and /lead, /负责人, /专项) bare picker card (replaces previous card, inline select+send form),
  /p <keyword> <body> fuzzy match (unique direct delivery preserving quote & attachments without butler hop,
  ambiguous 1-click confirmation card, miss card preserving text with quick buttons + full dropdown).
- Option 2: dynamic Top-N active project sync onto Feishu's official '/' panel (deterministic ASCII command
  names with short project id suffix, incremental throttled sync, safe deletion of managed commands only,
  graceful API failure degradation, and dynamic command invocation with/without body)."""
from __future__ import annotations

import json
import os
import subprocess
import time
import unittest
from unittest import mock

from support.fake_lark import FakeCardKit
from support.world import UnifiedCase

from covey.cards import project_slash as slash_cards
from covey.core import app_manifest, butler, project_slash as core, projects, spaces
from covey.core.groups import group_path
from covey.core.jobs import BridgeReplyJob
from covey.core.state import read_object, write_json
from covey.core.topics import message_topic, topic_file
from covey.feishu import slash_commands

CHAT = "oc_dm"


def _buttons(node):
    found = []
    if isinstance(node, dict):
        if node.get("tag") == "button":
            found.append(node)
        for v in node.values():
            found.extend(_buttons(v))
    elif isinstance(node, list):
        for v in node:
            found.extend(_buttons(v))
    return found


class CoreProjectSlashTests(unittest.TestCase):
    def _rec(self, pid, name, *, state=projects.ACTIVE, reason="", updated=100.0):
        return {
            "id": pid, "chat_id": CHAT, "name": name, "state": state, "state_reason": reason,
            "lead_topic_id": projects.lead_topic_id(CHAT, pid),
            "created_at": updated - 10, "updated_at": updated,
        }

    def test_top_limit_respects_projects_switch(self):
        self.assertEqual(core.DEFAULT_TOP, 10)
        self.assertEqual(core.top_limit({}), 10)
        self.assertEqual(core.top_limit({projects.ENV: "0"}), 0)

    def test_command_name_and_spec_meet_feishu_platform_limits(self):
        mixed = self._rec("2837148da5c3", "产品打磨与CUA全面优化Covey")
        pure_cn = self._rec("be0179bd853b", "推理服务快速部署与扩缩容")
        long_en = self._rec("abcdef012345", "SuperLongProjectNameWithManyAsciiWordsBeyondLimit")
        paused = self._rec("111122223333", "停住的专项", state=projects.PAUSED, reason="owner")
        folded = self._rec("222233334444", "收起的专项", state=projects.PAUSED, reason=projects.IDLE)
        done = self._rec("333344445555", "刚收尾专项", state=projects.DONE, reason="已完成")

        self.assertEqual(core.command_name(mixed), "p2837")
        self.assertEqual(core.command_name(pure_cn), "pbe01")
        self.assertEqual(core.command_name(long_en), "pabcd")
        self.assertEqual(core.legacy_command_name(mixed), "p_cua_covey_2837")
        self.assertEqual(core.legacy_command_name(pure_cn), "p_be0179")

        for rec in (mixed, pure_cn, long_en, paused, folded, done):
            spec = core.command_spec(rec)
            self.assertRegex(spec.command, core.VALID_CMD_RE)
            self.assertEqual(len(spec.command), 5)
            self.assertLessEqual(len(spec.description), core.DESC_MAX)
            self.assertEqual(spec.icon_key, core.ICON_KEY)
        self.assertEqual(core.command_spec(mixed).description, "产品打磨与CUA全面优化Covey")
        self.assertEqual(core.command_spec(mixed).en_description, "产品打磨与CUA全面优化Covey")
        self.assertEqual(core.command_spec(paused).description, "停住的专项 · 停住")
        self.assertEqual(core.command_spec(paused).en_description, "停住的专项 · Paused")
        self.assertEqual(core.command_spec(folded).description, "收起的专项 · 收起")
        self.assertEqual(core.command_spec(folded).en_description, "收起的专项 · Folded")
        self.assertEqual(core.command_spec(done).description, "刚收尾专项 · 已收尾")
        self.assertEqual(core.command_spec(done).en_description, "刚收尾专项 · Done")

    def test_command_names_auto_expand_on_four_char_prefix_collision(self):
        recs = [
            self._rec("2837148da5c3", "正常不冲突专项"),
            self._rec("dead1a000001", "碰撞A"),
            self._rec("dead1b000002", "碰撞B"),
            self._rec("dead2c000003", "碰撞C"),
        ]
        names = core.command_names(recs)
        self.assertEqual(names, {
            "2837148da5c3": "p2837",
            "dead1a000001": "pdead1a",
            "dead1b000002": "pdead1b",
            "dead2c000003": "pdead2",
        })
        specs = core.command_specs(recs)
        self.assertEqual([s.command for s in specs], ["p2837", "pdead1a", "pdead1b", "pdead2"])
        for spec in specs:
            self.assertRegex(spec.command, core.VALID_CMD_RE)
            self.assertRegex(spec.command, core.DYNAMIC_RE)

    def test_specs_digest_tracks_order_while_content_digest_ignores_order(self):
        s1 = core.command_spec(self._rec("2837148da5c3", "专项一"))
        s2 = core.command_spec(self._rec("ef9e621aba53", "专项二"))
        self.assertNotEqual(core.specs_digest([s1, s2]), core.specs_digest([s2, s1]))
        self.assertEqual(core.specs_content_digest([s1, s2]), core.specs_content_digest([s2, s1]))
        s2_done = core.command_spec(self._rec("ef9e621aba53", "专项二", state=projects.DONE))
        self.assertNotEqual(core.specs_content_digest([s1, s2]), core.specs_content_digest([s1, s2_done]))

    def test_parse_slash_accepts_fixed_aliases_compact_and_legacy_dynamic_only(self):
        self.assertEqual(core.parse_slash("/p"), ("fixed", "p", ""))
        self.assertEqual(core.parse_slash("/P 产品打磨 改下按钮"), ("fixed", "P", "产品打磨 改下按钮"))
        self.assertEqual(core.parse_slash(" /lead\u200b 推理 看看"), ("fixed", "lead", "推理 看看"))
        self.assertEqual(core.parse_slash("/负责人：产品打磨：看看"), ("fixed", "负责人", "产品打磨：看看"))
        self.assertEqual(core.parse_slash("/专项 推理"), ("fixed", "专项", "推理"))
        self.assertEqual(core.parse_slash("/p2837 改一下"), ("dynamic", "p2837", "改一下"))
        self.assertEqual(core.parse_slash("/P28371"), ("dynamic", "p28371", ""))
        self.assertEqual(core.parse_slash("/pdead1a 看看"), ("dynamic", "pdead1a", "看看"))
        self.assertEqual(core.parse_slash("/p_cua_covey_2837 改一下"), ("dynamic", "p_cua_covey_2837", "改一下"))
        self.assertEqual(core.parse_slash("/p_be0179"), ("dynamic", "p_be0179", ""))

        for nope in ("", "/", "/proxy", "/pair 123456", "/plan", "/projects 1", "/p123",
                     "/p/sub/path", "/mnt/work/a", "帮我发 /p 产品", "/board"):
            with self.subTest(nope=nope):
                self.assertIsNone(core.parse_slash(nope))

    def test_match_query_and_split_args_rank_active_and_paused_before_recent_done(self):
        now = 1_800_000_000.0
        recs = [
            self._rec("2837148da5c3", "产品打磨与CUA全面优化Covey", updated=now - 500),
            self._rec("ea55a7eddec8", "优化Covey回复去AI味", updated=now - 400),
            self._rec("be0179bd853b", "推理服务快速部署与扩缩容", state=projects.PAUSED, updated=now - 100),
            self._rec("791b8d521111", "Covey体验与同事痛点", state=projects.DONE, updated=now - 50),
            self._rec("e0d47d6a2222", "Covey近期收尾第二", state=projects.DONE, updated=now - 200),
            self._rec("500812394853", "Covey体验优化归档", state=projects.DONE, updated=now - projects.DONE_SHOWN - 3600),
            self._rec("deadbeef1234", "Covey已取消专项", state=projects.CANCELLED, updated=now - 10),
        ]
        # Active & paused always rank ahead of recent DONE even when DONE has a fresher timestamp;
        # within each group, records are ordered by latest real activity descending.
        self.assertEqual(
            [r["id"] for r in core.usable_projects(recs, now=now)],
            ["be0179bd853b", "ea55a7eddec8", "2837148da5c3", "791b8d521111", "e0d47d6a2222"],
        )
        # Paused/folded projects are omitted from the dynamic '/' panel while kept in /p usable_projects.
        self.assertEqual(
            [r["id"] for r in core.top_projects(recs, limit=4, now=now)],
            ["ea55a7eddec8", "2837148da5c3", "791b8d521111", "e0d47d6a2222"],
        )

        # Unique substring hit.
        status, kw, hits, body, ntok = core.split_fixed_args(recs, "产品打磨 把清其余改掉", now=now)
        self.assertEqual((status, kw, [r["id"] for r in hits], body, ntok),
                         ("unique", "产品打磨", ["2837148da5c3"], "把清其余改掉", 1))

        # Ambiguous Covey keeps active projects before recent DONE, excludes old DONE & CANCELLED.
        status, kw, hits, body, ntok = core.split_fixed_args(recs, "Covey 改一下", now=now)
        self.assertEqual(status, "ambiguous")
        self.assertEqual([r["id"] for r in hits], ["ea55a7eddec8", "2837148da5c3", "791b8d521111", "e0d47d6a2222"])
        self.assertEqual((body, ntok), ("改一下", 1))

        # Recent DONE is still reachable by hex id prefix and multi-token match.
        self.assertEqual(core.match_query(recs, "791b8d", now=now)[1][0]["id"], "791b8d521111")
        self.assertEqual(core.match_query(recs, "Covey 痛点", now=now)[1][0]["id"], "791b8d521111")

        # Two-token narrowing resolves ambiguity cleanly.
        status, kw, hits, body, ntok = core.split_fixed_args(recs, "Covey 去AI味 把这段改一下", now=now)
        self.assertEqual((status, kw, [r["id"] for r in hits], body, ntok),
                         ("unique", "Covey 去AI味", ["ea55a7eddec8"], "把这段改一下", 2))

        # Older DONE (> 14 days) is excluded from fuzzy match, still reachable by exact full name or exact id.
        self.assertEqual(core.match_query(recs, "优化归档", now=now), ("none", []))
        self.assertEqual(core.match_query(recs, "Covey体验优化归档", now=now)[1][0]["id"], "500812394853")
        self.assertEqual(core.match_query(recs, "500812394853", now=now)[1][0]["id"], "500812394853")
        # Cancelled project is never reachable even by exact name or id.
        self.assertEqual(core.match_query(recs, "Covey已取消专项", now=now), ("none", []))
        self.assertEqual(core.match_query(recs, "deadbeef1234", now=now), ("none", []))

    def test_strip_command_content_preserves_rich_post_images_and_multiline_body(self):
        plain = core.strip_command_content("/p 产品打磨 第一行\n第二行", kw_tokens=1)
        self.assertEqual(plain, "第一行\n第二行")
        post = json.dumps({
            "zh_cn": {
                "content": [
                    [{"tag": "text", "text": "/p 产品打磨 看这张图"}, {"tag": "img", "image_key": "img_v3_abc"}],
                    [{"tag": "text", "text": "第二段补充"}],
                ]
            }
        }, ensure_ascii=False)
        stripped = json.loads(core.strip_command_content(post, kw_tokens=1))
        self.assertEqual(stripped["zh_cn"]["content"][0][0]["text"], "看这张图")
        self.assertEqual(stripped["zh_cn"]["content"][0][1]["image_key"], "img_v3_abc")
        self.assertEqual(stripped["zh_cn"]["content"][1][0]["text"], "第二段补充")

    def test_resolve_dynamic_supports_compact_expanded_and_legacy_commands(self):
        rec = self._rec("2837148da5c3", "全新改名后的专项")
        pure_cn = self._rec("be0179bd853b", "推理服务快速部署与扩缩容")
        self.assertEqual(core.resolve_dynamic([rec], {}, "p2837")["id"], "2837148da5c3")
        # Old cached legacy commands during Feishu's 5-min client cache window still route right.
        self.assertEqual(core.resolve_dynamic([rec], {}, "p_cua_covey_2837")["id"], "2837148da5c3")
        self.assertEqual(core.resolve_dynamic([pure_cn], {}, "p_be0179")["id"], "be0179bd853b")
        # Collision-expanded short names and legacy slug tie-breaking both resolve cleanly.
        c1 = self._rec("dead1111aaaa", "Alpha专项")
        c2 = self._rec("dead2222bbbb", "Beta专项")
        self.assertEqual(core.resolve_dynamic([c1, c2], {}, "pdead1")["id"], "dead1111aaaa")
        self.assertEqual(core.resolve_dynamic([c1, c2], {}, "pdead2")["id"], "dead2222bbbb")
        self.assertEqual(core.resolve_dynamic([c1, c2], {}, "p_alpha_dead")["id"], "dead1111aaaa")
        self.assertIsNone(core.resolve_dynamic([c1, c2], {}, "pdead"))


class DynamicSlashApiTests(unittest.TestCase):
    def _spec(self, pid, cmd, name, desc=None, en_desc=None):
        text = name if desc is None else desc
        en = name if en_desc is None else en_desc
        return app_manifest.SlashCommand(f"project:{pid}", cmd, name, text, en, icon_key=core.ICON_KEY)

    def _item(self, cid, cmd, desc, en_desc=None, create_time=100):
        en = desc if en_desc is None else en_desc
        return {
            "command_id": cid,
            "command": cmd,
            "create_time": str(create_time),
            "description": {"default_value": desc, "i18n": {"zh_cn": desc, "en_us": en}},
            "icon": {"icon_key": core.ICON_KEY},
        }

    def test_sync_dynamic_creates_updates_deletes_only_managed_and_preserves_fixed_and_custom(self):
        spec_new = self._spec("222222", "p2222", "New")
        spec_keep = self._spec("111111", "p1111", "Keep")
        existing = [
            {"command_id": "c_board", "command": "board", "create_time": "50", "description": {"default_value": "看板"}},
            {"command_id": "c_custom", "command": "custom_tool", "create_time": "40", "description": {"default_value": "别的应用命令"}},
            self._item("c_keep", "p1111", "Keep", create_time=30),
            {"command_id": "c_old", "command": "p_old_9999", "create_time": "20", "description": {"default_value": "旧专项 · 负责人"}},
            {"command_id": "c_p", "command": "p", "create_time": "10", "description": {"default_value": "负责人"}},
        ]
        calls = []

        def runner(argv, **kw):
            calls.append(argv)
            if "+slash-command-list" in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"items": existing}}), "")
            if "+slash-command-create" in argv:
                cmd = argv[argv.index("--command") + 1]
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"command_id": "new_" + cmd}}), "")
            if "+slash-command-delete" in argv:
                cid = argv[argv.index("--command-id") + 1]
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"action": "deleted", "command_id": cid}}), "")
            raise AssertionError(f"unexpected argv: {argv}")

        with mock.patch.object(slash_commands.time, "sleep"):
            res = slash_commands.sync_dynamic(
                "covey",
                [spec_new, spec_keep],
                managed_commands={"p1111", "p_old_9999"},
                fixed_names={"usage", "board", "proxy", "settings", "p"},
                bottom_anchor="p",
                runner=runner,
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["unchanged"], ["p1111"])
        self.assertEqual(res["synced"], ["p2222"])
        self.assertEqual(res["reordered"], [])
        self.assertEqual(res["deleted"], ["p_old_9999"])
        self.assertEqual(res["ids"], {"p1111": "c_keep", "p2222": "new_p2222"})
        deleted_ids = [argv[argv.index("--command-id") + 1] for argv in calls if "+slash-command-delete" in argv]
        self.assertEqual(deleted_ids, ["c_old"])

    def test_sync_dynamic_minimally_recreates_misordered_prefix_and_keeps_fixed_p_at_bottom(self):
        # Simulate Feishu's create_time-desc server store to prove real display order aligns after every sync.
        clock = [100]
        online = [
            self._item("c_1", "p1111", "专项一", create_time=90),
            {"command_id": "c_p", "command": "p", "create_time": "80", "description": {"default_value": "负责人"}},
            self._item("c_2", "p2222", "专项二", create_time=70),
            self._item("c_3", "p3333", "专项三", create_time=60),
        ]
        ops = []

        def runner(argv, **kw):
            if "+slash-command-list" in argv:
                ordered = sorted(online, key=lambda r: int(r["create_time"]), reverse=True)
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"items": ordered}}), "")
            if "+slash-command-delete" in argv:
                cid = argv[argv.index("--command-id") + 1]
                row = next((r for r in online if r["command_id"] == cid), None)
                ops.append(("delete", row["command"] if row else cid))
                online[:] = [r for r in online if r["command_id"] != cid]
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"action": "deleted", "command_id": cid}}), "")
            if "+slash-command-create" in argv:
                cmd = argv[argv.index("--command") + 1]
                desc = argv[argv.index("--description") + 1]
                en_args = [argv[i + 1] for i, a in enumerate(argv) if a == "--description-i18n" and argv[i + 1].startswith("en_us=")]
                en_desc = en_args[0].split("=", 1)[1] if en_args else desc
                ops.append(("create", cmd))
                existing = next((r for r in online if r["command"] == cmd), None)
                if existing is not None:
                    existing["description"] = {"default_value": desc, "i18n": {"zh_cn": desc, "en_us": en_desc}}
                    return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"command_id": existing["command_id"]}}), "")
                clock[0] += 2
                cid = f"c_{cmd}_{clock[0]}"
                online.append(self._item(cid, cmd, desc, en_desc, create_time=clock[0]))
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"command_id": cid}}), "")
            raise AssertionError(f"unexpected argv: {argv}")

        s1 = self._spec("111111", "p1111", "专项一")
        s2 = self._spec("222222", "p2222", "专项二")
        s3 = self._spec("333333", "p3333", "专项三")
        managed = {"p1111", "p2222", "p3333"}
        fixed = {"p"}

        # 1. /p is sandwiched in the middle: recreate dynamic items oldest-first above /p without touching /p.
        with mock.patch.object(slash_commands.time, "sleep") as sleep_mock:
            r1 = slash_commands.sync_dynamic("covey", [s1, s2, s3], managed, fixed_names=fixed, bottom_anchor="p", runner=runner)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["reordered"], ["p1111", "p2222", "p3333"])
        self.assertEqual([r["command"] for r in sorted(online, key=lambda r: int(r["create_time"]), reverse=True)],
                         ["p1111", "p2222", "p3333", "p"])
        self.assertFalse(any(op == ("delete", "p") for op in ops))
        self.assertGreaterEqual(sleep_mock.call_count, 2)  # Spaced across Feishu's 1s create_time resolution.

        # 2. MRU jump (p3333 jumps to #1): only p3333 is deleted and recreated; p1111, p2222, p stay untouched!
        ops.clear()
        with mock.patch.object(slash_commands.time, "sleep"):
            r2 = slash_commands.sync_dynamic("covey", [s3, s1, s2], managed, fixed_names=fixed, bottom_anchor="p", runner=runner)
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["reordered"], ["p3333"])
        self.assertEqual(r2["unchanged"], ["p1111", "p2222"])
        self.assertEqual(ops, [("delete", "p3333"), ("create", "p3333")])
        self.assertEqual([r["command"] for r in sorted(online, key=lambda r: int(r["create_time"]), reverse=True)],
                         ["p3333", "p1111", "p2222", "p"])

        # 3. p3333 finishes (moves below p1111/p2222 and changes description): p3333 stays in place with --force
        # update while only p1111 and p2222 recreate above it.
        ops.clear()
        s3_done = self._spec("333333", "p3333", "专项三", "专项三 · 已收尾", "专项三 · Done")
        with mock.patch.object(slash_commands.time, "sleep"):
            r3 = slash_commands.sync_dynamic("covey", [s1, s2, s3_done], managed, fixed_names=fixed, bottom_anchor="p", runner=runner)
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["reordered"], ["p1111", "p2222"])
        self.assertEqual(r3["synced"], ["p1111", "p2222", "p3333"])
        self.assertEqual(ops, [
            ("delete", "p2222"), ("create", "p2222"),
            ("delete", "p1111"), ("create", "p1111"),
            ("create", "p3333"),  # --force in-place update without delete
        ])
        self.assertEqual([r["command"] for r in sorted(online, key=lambda r: int(r["create_time"]), reverse=True)],
                         ["p1111", "p2222", "p3333", "p"])

    def test_sync_dynamic_registers_ten_commands_oldest_first_preserving_aligned_bottom_suffix(self):
        specs = [self._spec(f"{i:06x}", f"p{i:04x}", f"专项{i}") for i in range(10)]
        # Bottom dynamic command p0009 already sits above /p, so only p0008..p0000 are created oldest-first.
        existing = [
            self._item("c_9", "p0009", "专项9", create_time=20),
            {"command_id": "c_p", "command": "p", "create_time": "10", "description": {"default_value": "负责人"}},
        ]
        created_order = []

        def runner(argv, **kw):
            if "+slash-command-list" in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"items": existing}}), "")
            if "+slash-command-create" in argv:
                cmd = argv[argv.index("--command") + 1]
                created_order.append(cmd)
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"command_id": "cid_" + cmd}}), "")
            raise AssertionError(f"unexpected argv: {argv}")

        with mock.patch.object(slash_commands.time, "sleep"):
            res = slash_commands.sync_dynamic(
                "covey", specs, managed_commands={"p0009"},
                fixed_names={"usage", "board", "proxy", "settings", "p"}, bottom_anchor="p", runner=runner,
            )
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["wanted"]), 10)
        self.assertEqual(res["unchanged"], ["p0009"])
        self.assertEqual(len(res["synced"]), 9)
        self.assertEqual(res["reordered"], [])
        self.assertEqual(res["deleted"], [])
        self.assertEqual(created_order, [f"p{i:04x}" for i in range(8, -1, -1)])
        self.assertEqual(res["synced"], [f"p{i:04x}" for i in range(0, 9)])

    def test_delete_command_treats_not_found_as_idempotent_success(self):
        not_found = lambda argv, **kw: subprocess.CompletedProcess(
            argv, 1, json.dumps({"ok": False, "error": {"code": 40000000, "message": "command_id not found"}}), "")
        res = slash_commands.delete_command("covey", "cid_gone", runner=not_found)
        self.assertEqual(res["action"], "deleted")

    def test_permanent_rejection_flagged_while_transient_errors_stay_retryable(self):
        specs = [
            self._spec("a1", "pa111", "正常专项"),
            self._spec("b2", "pb222", "含敏感词专项"),
            self._spec("c3", "pc333", "校验失败专项"),
            self._spec("d4", "pd444", "限流专项"),
            self._spec("e5", "pe555", "服务端报错专项"),
            self._spec("f6", "pf666", "鉴权过期专项"),
        ]
        responses = {
            "pa111": (0, {"ok": True, "data": {"command_id": "cid_a"}}),
            "pb222": (1, {"ok": False, "error": {"type": "api", "code": 40000030, "message": "sensitive word"}}),
            "pc333": (1, {"ok": False, "error": {"type": "validation", "status_code": 400, "code": 400, "message": "bad field"}}),
            "pd444": (1, {"ok": False, "error": {"type": "rate_limit", "status_code": 429, "code": 99991400, "message": "too many requests"}}),
            "pe555": (1, {"ok": False, "error": {"type": "api", "status_code": 503, "code": 503, "message": "service unavailable"}}),
            "pf666": (1, {"ok": False, "error": {"type": "auth", "status_code": 401, "code": 99991663, "message": "token expired"}}),
        }

        def runner(argv, **kw):
            if "+slash-command-list" in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"items": []}}), "")
            if "+slash-command-create" in argv:
                cmd = argv[argv.index("--command") + 1]
                rc, body = responses[cmd]
                return subprocess.CompletedProcess(argv, rc, json.dumps(body), "")
            raise AssertionError(f"unexpected argv: {argv}")

        with mock.patch.object(slash_commands.time, "sleep"):
            res = slash_commands.sync_dynamic("covey", specs, managed_commands=set(), runner=runner)
        perm = res.get("permanent_failed") or {}
        self.assertEqual(set(perm.keys()), {"pb222", "pc333"})
        self.assertEqual(perm["pb222"]["code"], 40000030)
        self.assertNotIn("pd444", perm)
        self.assertNotIn("pe555", perm)
        self.assertNotIn("pf666", perm)


class ProjectSlashEndToEndTests(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.env_patch = mock.patch.dict(os.environ, {projects.ENV: "1", butler.ENV: "1"})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.app.runtime.access.remember_owner_chat(CHAT)
        self.butler_calls = []
        self.lead_events = []
        self.sent_cards = []
        self._card_seq = 0
        self.put_ok = True

        self.app.butler.handle_event = lambda ctx, event, owner: (self.butler_calls.append(event["message_id"]), False)[1]

        def fake_api(profile, method, path, data, **kw):
            if method == "POST":
                self._card_seq += 1
                return {"code": 0, "data": {"card_id": f"cid_{self._card_seq}"}}
            return {"code": 0} if self.put_ok else None

        def fake_send(profile, chat, card_id, key, **kw):
            mid = f"om_card_{len(self.sent_cards) + 1}"
            created = [c for c in self.lark.calls if c.method == "POST"][-1].created
            self.sent_cards.append((chat, mid, created))
            return mid, False

        self.lark = FakeCardKit(side_effect=fake_api, sent_effect=fake_send).start(self)
        self.app.messenger.patch_card = mock.MagicMock(return_value=True)
        self.app.messenger.send_message = mock.MagicMock(return_value=True)

        self.p1 = self._make_project("2837148da5c3", "产品打磨与CUA全面优化Covey", updated=time.time())
        self.p2 = self._make_project("ea55a7eddec8", "优化Covey回复去AI味", updated=time.time() - 30)
        self.p3 = self._make_project("be0179bd853b", "推理服务快速部署与扩缩容", state=projects.PAUSED,
                                     reason=projects.IDLE, updated=time.time() - 60)

        for harness_app in self.app.apps.values():
            harness_app.handle_event = lambda event, target, **kw: self.lead_events.append((target.topic_id, event, kw))
            harness_app.submission.enqueue_chat_job = mock.MagicMock(
                side_effect=lambda ctx, content, chat, mid, **kw: BridgeReplyJob(
                    job_id=99, user_text=content, chat_id=chat, message_id=mid, topic_id=ctx.topic_id,
                    workspace_name=ctx.workspace_name, workdir=ctx.workdir, history_path=ctx.history_path,
                    session_path=ctx.session_path, sessions_dir=ctx.sessions_dir, timeout=60))

    def _make_project(self, pid, name, *, chat=CHAT, state=projects.ACTIVE, reason="", updated=None):
        rec = projects.new_record(chat_id=chat, name=name, project_id=pid, now=updated)
        rec["state"], rec["state_reason"] = state, reason
        projects.create(self.ctx.state_dir, rec)
        lead = rec["lead_topic_id"]
        write_json(topic_file(self.ctx.state_dir, lead), {
            "topic_id": lead, "chat_id": chat, "root_id": "", "thread_id": "",
            "harness_id": self.app.topics.default, "binding_revision": 1,
            "workspace_locked": True, "harness_locked": True,
            "workspace_name": "work", "workdir": str(self.ctx.default_workdir),
            "project": {"id": pid, "role": projects.LEAD},
        })
        return rec

    def puts(self):
        return [c for c in self.lark.calls if c.method == "PUT"]

    def send(self, content, *, mid="m1", chat_id=CHAT, chat_type="p2p", sender="owner", **extra):
        event = {"chat_id": chat_id, "chat_type": chat_type, "sender_type": "user", "sender_id": sender,
                 "message_id": mid, "content": content, **extra}
        self.app.handle_event(event, self.ctx)

    def click(self, value, *, mid, event_id="ev1", chat_id=CHAT, operator="owner", form_value=None):
        event = {"chat_id": chat_id, "message_id": mid, "event_id": event_id, "operator_id": operator,
                 "action_value": value}
        if form_value is not None:
            event["form_value"] = form_value
        self.app.handle_card_action_event(event, self.ctx)

    def test_bare_p_and_aliases_open_picker_recall_previous_and_submit_inline_idempotently(self):
        self.send("/p", mid="m1")
        self.assertEqual(len(self.sent_cards), 1)
        self.assertEqual(self.butler_calls, [])
        _, first_mid, first_card = self.sent_cards[0]
        self.assertIn("找专项负责人", json.dumps(first_card, ensure_ascii=False))

        # Sending /lead recalls the previous picker card (keeps only newest).
        self.send("/lead", mid="m2")
        self.assertEqual(len(self.sent_cards), 2)
        self.app.messenger.recall.assert_called_once_with(self.ctx.profile, first_mid)
        _, second_mid, _ = self.sent_cards[1]

        # Empty submit repaints picker card with warning via CardKit PUT (never IM patch_card).
        self.click({"kind": slash_cards.PICKER_SEND_KIND}, mid=second_mid, event_id="ev_empty",
                   form_value={"project_id": self.p1["id"], "message": "   "})
        self.app.messenger.patch_card.assert_not_called()
        empty_body = json.dumps(self.puts()[-1].card, ensure_ascii=False)
        self.assertIn("还没写要说的话", empty_body)
        self.assertNotIn("⚠", empty_body)

        # Valid inline submit delivers straight to p1's lead and repaints to receipt; double-click is idempotent.
        self.click({"kind": slash_cards.PICKER_SEND_KIND}, mid=second_mid, event_id="ev_ok",
                   form_value={"project_id": self.p1["id"], "message": "把按钮改顺手"})
        self.click({"kind": slash_cards.PICKER_SEND_KIND}, mid=second_mid, event_id="ev_dup",
                   form_value={"project_id": self.p1["id"], "message": "把按钮改顺手"})
        enq = self.app.apps[self.app.topics.default].submission.enqueue_chat_job
        self.assertEqual(enq.call_count, 1)
        self.assertEqual(enq.call_args.args[1], "把按钮改顺手")
        self.app.messenger.patch_card.assert_not_called()
        self.assertEqual([c.data["sequence"] for c in self.puts()], [1, 2, 3])
        self.assertIn("已发给「产品打磨与CUA全面优化Covey」负责人", json.dumps(self.puts()[-1].card, ensure_ascii=False))

    def test_fixed_unique_match_delivers_directly_preserving_quote_and_attachments(self):
        post = json.dumps({
            "zh_cn": {"content": [[{"tag": "text", "text": "/p 产品打磨 把清其余改掉"},
                                   {"tag": "img", "image_key": "img_v3_123"}]]}
        }, ensure_ascii=False)
        self.send(post, mid="om_direct_1", message_type="post", parent_id="om_quoted_9")
        self.assertEqual(self.butler_calls, [])
        self.assertEqual(len(self.lead_events), 1)
        lead_id, ev, kw = self.lead_events[0]
        self.assertEqual(lead_id, self.p1["lead_topic_id"])
        self.assertTrue(kw.get("routed"))
        self.assertEqual(ev.get("parent_id"), "om_quoted_9")
        parsed_body = json.loads(ev["content"])
        self.assertEqual(parsed_body["zh_cn"]["content"][0][0]["text"], "把清其余改掉")
        self.assertEqual(parsed_body["zh_cn"]["content"][0][1]["image_key"], "img_v3_123")
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, "om_direct_1"), self.p1["lead_topic_id"])

    def test_fixed_keyword_only_opens_direct_form_while_quote_only_delivers(self):
        self.send("/p 推理服务", mid="om_kw_only")
        self.assertEqual(len(self.lead_events), 0)
        self.assertEqual(len(self.sent_cards), 1)
        self.assertIn("发给「推理服务快速部署与扩缩容」负责人", json.dumps(self.sent_cards[0][2], ensure_ascii=False))

        self.send("/p 推理服务", mid="om_kw_quote", parent_id="om_ref_88")
        self.assertEqual(len(self.lead_events), 1)
        self.assertEqual(self.lead_events[0][0], self.p3["lead_topic_id"])
        self.assertEqual(self.lead_events[0][1]["parent_id"], "om_ref_88")

    def test_ambiguous_match_sends_disambig_card_and_one_click_delivers_original_event(self):
        self.send("/p Covey 把这个标题改一下", mid="om_amb_1", parent_id="om_q_7")
        self.assertEqual(self.butler_calls, [])
        self.assertEqual(self.lead_events, [])
        self.assertEqual(len(self.sent_cards), 1)
        _, card_mid, card = self.sent_cards[0]
        btns = _buttons(card)
        self.assertEqual(len(btns), 2)
        self.assertEqual(btns[0]["behaviors"][0]["value"], {"kind": slash_cards.PICK_SEND_KIND, "project_id": self.p1["id"]})

        # Clicking candidate delivers original event with quote intact once; second click is idempotent.
        self.click(btns[1]["behaviors"][0]["value"], mid=card_mid, event_id="ev_pick_1")
        self.click(btns[1]["behaviors"][0]["value"], mid=card_mid, event_id="ev_pick_2")
        self.assertEqual(len(self.lead_events), 1)
        self.assertEqual(self.lead_events[0][0], self.p2["lead_topic_id"])
        self.assertEqual(self.lead_events[0][1]["content"], "把这个标题改一下")
        self.assertEqual(self.lead_events[0][1]["parent_id"], "om_q_7")
        self.app.messenger.patch_card.assert_not_called()
        self.assertIs(card["config"]["update_multi"], True)
        self.assertIn("已发给「优化Covey回复去AI味」负责人", json.dumps(self.puts()[-1].card, ensure_ascii=False))

    def test_miss_preserves_text_and_allows_quick_pick_delivery(self):
        self.send("/p 根本没有这个词 帮我查一下", mid="om_miss_1")
        self.assertEqual(self.butler_calls, [])
        self.assertEqual(len(self.sent_cards), 1)
        _, card_mid, card = self.sent_cards[0]
        dumped = json.dumps(card, ensure_ascii=False)
        self.assertIn("没找到「根本没有这个词」对应的专项", dumped)
        self.assertIn("帮我查一下", dumped)

        btns = _buttons(card)
        self.click(btns[0]["behaviors"][0]["value"], mid=card_mid, event_id="ev_miss_pick")
        self.assertEqual(len(self.lead_events), 1)
        self.assertEqual(self.lead_events[0][0], self.p1["lead_topic_id"])
        self.assertEqual(self.lead_events[0][1]["content"], "帮我查一下")

    def test_dynamic_project_slash_delivers_with_body_opens_form_bare_and_syncs_with_throttle(self):
        synced_calls = []

        def fake_sync(profile, specs, managed, *, fixed_names=(), bottom_anchor=""):
            synced_calls.append(([s.command for s in specs], set(managed), set(fixed_names), bottom_anchor))
            return {"ok": True, "error": "", "detail": "", "wanted": [s.command for s in specs],
                    "synced": [s.command for s in specs], "unchanged": [], "reordered": [], "deleted": [], "failed": [],
                    "ids": {s.command: "cid_" + s.command for s in specs}}

        self.app.project_slash._sync_fn = fake_sync
        r1 = self.app.project_slash.sync_dynamic(self.ctx, now=1000.0)
        self.assertTrue(r1["ok"])
        self.assertEqual(len(synced_calls), 1)
        # Compact 5-char short codes in real activity order (paused/folded p3 excluded from dynamic sync);
        # legacy names stay in candidate managed set for cleanup.
        self.assertEqual(synced_calls[0][0], ["p2837", "pea55"])
        self.assertIn("p_cua_covey_2837", synced_calls[0][1])
        self.assertIn("p_be0179", synced_calls[0][1])
        self.assertIn("p", synced_calls[0][2])
        self.assertEqual(synced_calls[0][3], "p")

        # Unchanged digest makes 0 calls.
        r2 = self.app.project_slash.sync_dynamic(self.ctx, now=1050.0)
        self.assertEqual(r2.get("skipped"), "unchanged")
        self.assertEqual(len(synced_calls), 1)

        # Pure order swap (p2 jumps ahead of p1) respects REORDER_MIN_SECONDS (180s) cooldown, then syncs.
        write_json(projects.record_path(self.ctx.state_dir, self.p2["id"]), {
            **projects.read_record(self.ctx.state_dir, self.p2["id"]),
            "updated_at": time.time() + 120,
        })
        r_order_early = self.app.project_slash.sync_dynamic(self.ctx, now=1060.0)
        self.assertEqual(r_order_early.get("skipped"), "throttled")
        self.assertEqual(len(synced_calls), 1)
        r_order_due = self.app.project_slash.sync_dynamic(self.ctx, now=1185.0)
        self.assertTrue(r_order_due["ok"])
        self.assertEqual(len(synced_calls), 2)
        self.assertEqual(synced_calls[1][0], ["pea55", "p2837"])

        # Content change (rename) within 30s is throttled; after 30s syncs without waiting 180s.
        projects.set_name(self.ctx.state_dir, self.p1["id"], "产品打磨NewName")
        r3 = self.app.project_slash.sync_dynamic(self.ctx, now=1200.0)
        self.assertEqual(r3.get("skipped"), "throttled")
        r4 = self.app.project_slash.sync_dynamic(self.ctx, now=1220.0)
        self.assertTrue(r4["ok"])
        self.assertEqual(len(synced_calls), 3)

        # Compact dynamic command and legacy cached command both deliver straight to p1's lead.
        self.send("/p2837 新短码测试", mid="om_dyn_new")
        self.send("/p_cua_covey_2837 请看这个", mid="om_dyn_1")
        self.assertEqual(len(self.lead_events), 2)
        self.assertEqual(self.lead_events[0][0], self.p1["lead_topic_id"])
        self.assertEqual(self.lead_events[0][1]["content"], "新短码测试")
        self.assertEqual(self.lead_events[1][0], self.p1["lead_topic_id"])
        self.assertEqual(self.lead_events[1][1]["content"], "请看这个")

        # Bare compact dynamic command opens direct talk form.
        self.send("/pea55", mid="om_dyn_2")
        self.assertEqual(len(self.sent_cards), 1)
        self.assertIn("发给「优化Covey回复去AI味」负责人", json.dumps(self.sent_cards[0][2], ensure_ascii=False))

        # Persisted managed state records order-sensitive and content digests.
        state_doc = read_object(self.app.project_slash.managed_path(self.ctx.state_dir))
        self.assertTrue(state_doc.get("ok"))
        self.assertTrue(state_doc.get("last_content_digest"))

    def test_thread_team_group_and_stranger_are_never_intercepted_while_personal_group_works(self):
        # Thread reply is never intercepted (routes to thread's own topic, not project lead).
        self.send("/p 产品打磨 话题里回复", mid="om_thr", thread_id="omt_1")
        self.assertFalse(any(tid == self.p1["lead_topic_id"] for tid, _, _ in self.lead_events))
        self.lead_events.clear()

        # Stranger refused.
        self.send("/p 产品打磨 你好", mid="om_str", sender="ou_stranger")
        self.assertEqual(self.lead_events, [])

        # Active team group never intercepted.
        self.app.runtime.access.identify(app_id="cli_bot", bot_open_id="ou_bot")
        write_json(group_path(self.ctx.state_dir, "oc_team"), {"chat_id": "oc_team", "active": True, "external": False})
        mention = [{"id": "ou_bot", "key": "@_user_1", "name": "Covey"}]
        self.send("@_user_1 /p 产品打磨 测试", mid="om_team", chat_id="oc_team", chat_type="group",
                  sender="owner", mentions=mention)
        self.assertFalse(any(tid == self.p1["lead_topic_id"] for tid, _, _ in self.lead_events))
        self.lead_events.clear()

        # Personal group routes only its own projects.
        self.app.runtime.access.spaces = spaces.Settings(personal_groups=frozenset({"oc_pg"}))
        pg_proj = self._make_project("cafe12345678", "个人群专项", chat="oc_pg", updated=time.time())
        self.send("@_user_1 /p 个人群 帮我看看", mid="om_pg", chat_id="oc_pg", chat_type="group",
                  sender="owner", mentions=mention)
        self.assertEqual(len(self.lead_events), 1)
        self.assertEqual(self.lead_events[0][0], pg_proj["lead_topic_id"])
        self.assertEqual(self.lead_events[0][1]["content"], "帮我看看")

    def test_fold_picker_uses_cardkit_put_and_keeps_sequence_monotonic(self):
        self.send("/p", mid="m_fold")
        _, card_mid, _ = self.sent_cards[0]
        self.assertEqual(self.app.project_slash.fold_picker(self.ctx, CHAT, "m_fold2", card_mid), "fold")
        self.assertEqual(self.app.project_slash.fold_picker(self.ctx, CHAT, "m_fold3", card_mid), "unfold")
        self.app.messenger.patch_card.assert_not_called()
        self.assertEqual([c.data["sequence"] for c in self.puts()], [1, 2])
        self.assertIn("已收起", json.dumps(self.puts()[0].card, ensure_ascii=False))
        self.assertIn("原地发消息", json.dumps(self.puts()[1].card, ensure_ascii=False))

    def test_picker_fallback_preserves_notice_with_distinct_keys_and_pick_retry_resets_sent(self):
        self.send("/p", mid="m_fb")
        _, picker_mid, _ = self.sent_cards[0]
        self.put_ok = False
        self.click({"kind": slash_cards.PICKER_SEND_KIND}, mid=picker_mid, event_id="ev_fb1",
                   form_value={"project_id": self.p1["id"], "message": "   "})
        self.click({"kind": slash_cards.PICKER_SEND_KIND}, mid=picker_mid, event_id="ev_fb2",
                   form_value={"project_id": "missing_pid", "message": "你好"})
        self.assertEqual(self.app.messenger.send_message.call_count, 2)
        c1, c2 = self.app.messenger.send_message.call_args_list
        self.assertIn("还没写要说的话", c1.args[2])
        self.assertIn("已经不在了", c2.args[2])
        self.assertNotEqual(c1.args[3], c2.args[3])

        # _pick_submit deliver_text fallback resets sent=False on retry and uses distinct keys.
        self.put_ok = True
        self.app.messenger.send_message.reset_mock()
        pick_mid = "om_pick_retry"
        self.app.project_slash._save_card(self.ctx.state_dir, pick_mid, {
            "kind": "project_pick", "chat_id": CHAT, "card_id": "cid_pick_r", "sequence": 0,
            "query": "Covey", "has_body": True, "preview": "要发的内容", "source_event": None,
            "source_message_id": "om_orig", "has_media": False, "has_quote": False, "sent": False,
        })
        app = self.app.apps[self.app.topics.default]
        job = BridgeReplyJob(job_id=88, user_text="old", chat_id=CHAT, message_id="om_busy",
                             timeout=0, topic_id=self.p1["lead_topic_id"])
        job.execution_started = True
        self.app.runtime.jobs.register(job)
        with mock.patch.object(app.steering, "steer_stage", return_value="paused"):
            self.click({"kind": slash_cards.PICK_SEND_KIND, "project_id": self.p1["id"]},
                       mid=pick_mid, event_id="ev_pr1")
            self.assertFalse(self.app.project_slash._read_card(self.ctx.state_dir, pick_mid).get("sent"))
            self.click({"kind": slash_cards.PICK_SEND_KIND, "project_id": self.p1["id"]},
                       mid=pick_mid, event_id="ev_pr2")
        self.assertEqual(self.app.messenger.send_message.call_count, 2)
        r1, r2 = self.app.messenger.send_message.call_args_list
        self.assertIn("正在等你回答问题", r1.args[2])
        self.assertNotEqual(r1.args[3], r2.args[3])

    def test_top_limit_zero_runs_cleanup_thread_and_clears_managed_commands(self):
        synced_calls = []
        online = set()

        def fake_sync(profile, specs, managed, *, fixed_names=(), bottom_anchor=""):
            wanted = {s.command for s in specs}
            synced_calls.append(([s.command for s in specs], set(managed)))
            deleted = sorted((online & set(managed)) - wanted)
            online.difference_update(deleted)
            created = sorted(wanted - online)
            online.update(wanted)
            return {"ok": True, "error": "", "detail": "", "wanted": [s.command for s in specs],
                    "synced": created, "unchanged": sorted(wanted - set(created)), "reordered": [], "deleted": deleted, "failed": [],
                    "ids": {s.command: "cid_" + s.command for s in specs}}

        self.app.project_slash._sync_fn = fake_sync
        self.app.project_slash.sync_dynamic(self.ctx, now=1000.0)
        self.assertEqual(len(self.app.project_slash.managed_map(self.ctx.state_dir)), 2)

        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            # Must still start cleanup thread while stale managed commands remain.
            self.assertEqual([name for name, _ in self.app.project_slash.threads()], ["project-slash"])
            res = self.app.project_slash.sync_dynamic(self.ctx, force=True, now=1100.0)
            self.assertTrue(res["ok"])
            self.assertEqual(synced_calls[-1][0], [])
            self.assertEqual(len(res["deleted"]), 2)
            self.assertEqual(online, set())
            self.assertEqual(self.app.project_slash.managed_map(self.ctx.state_dir), {})
            # Once cleaned up, no idle thread starts on future boots.
            self.assertEqual(self.app.project_slash.threads(), ())

    def test_empty_picker_and_not_found_cards_do_not_point_to_retired_board_command(self):
        self.assertNotIn("/board", json.dumps(slash_cards.picker_card([]), ensure_ascii=False))

    def test_pick_open_for_failure_resets_sent_and_src_event_retries_use_distinct_keys(self):
        # 1. has_body=False: open_for failure resets sent=False and retry succeeds.
        pick_mid = "om_pick_open_fail"
        self.app.project_slash._save_card(self.ctx.state_dir, pick_mid, {
            "kind": "project_pick", "chat_id": CHAT, "card_id": "cid_open_f", "sequence": 0,
            "query": "Covey", "has_body": False, "preview": "", "source_event": None,
            "source_message_id": "om_orig_o", "has_media": False, "has_quote": False, "sent": False,
        })
        with mock.patch.object(self.app.project_talk, "open_for", side_effect=["", "om_talk_ok"]) as open_for:
            self.click({"kind": slash_cards.PICK_SEND_KIND, "project_id": self.p1["id"]}, mid=pick_mid, event_id="")
            self.assertFalse(self.app.project_slash._read_card(self.ctx.state_dir, pick_mid).get("sent"))
            self.click({"kind": slash_cards.PICK_SEND_KIND, "project_id": self.p1["id"]}, mid=pick_mid, event_id="")
            self.assertTrue(self.app.project_slash._read_card(self.ctx.state_dir, pick_mid).get("sent"))
        self.assertEqual(open_for.call_count, 2)
        self.assertNotEqual(open_for.call_args_list[0].args[3], open_for.call_args_list[1].args[3])

        # 2. src_event path retry without event_id produces distinct error keys.
        self.app.messenger.send_message.reset_mock()
        src_mid = "om_pick_src_fail"
        self.app.project_slash._save_card(self.ctx.state_dir, src_mid, {
            "kind": "project_pick", "chat_id": CHAT, "card_id": "cid_src_f", "sequence": 0,
            "query": "Covey", "has_body": True, "preview": "正文",
            "source_event": {"chat_id": CHAT, "message_id": "om_orig_s", "content": "正文"},
            "source_message_id": "om_orig_s", "has_media": False, "has_quote": False, "sent": False,
        })
        with mock.patch("covey.app.butler.butler_projects.lead_target", return_value=None):
            self.click({"kind": slash_cards.PICK_SEND_KIND, "project_id": self.p1["id"]}, mid=src_mid, event_id="")
            self.assertFalse(self.app.project_slash._read_card(self.ctx.state_dir, src_mid).get("sent"))
            self.click({"kind": slash_cards.PICK_SEND_KIND, "project_id": self.p1["id"]}, mid=src_mid, event_id="")
        self.assertEqual(self.app.messenger.send_message.call_count, 2)
        k1, k2 = [c.args[3] for c in self.app.messenger.send_message.call_args_list]
        self.assertNotEqual(k1, k2)

    def test_top_limit_zero_sync_loop_waits_out_throttle_before_exiting(self):
        calls = []

        def fake_sync(ctx):
            calls.append(len(calls) + 1)
            if len(calls) == 1:
                return {"ok": True, "skipped": "throttled", "synced": [], "unchanged": [], "deleted": [], "failed": []}
            write_json(self.app.project_slash.managed_path(self.ctx.state_dir), {
                "managed": {}, "ok": True, "last_digest": core.specs_digest([]), "last_sync_at": time.time(),
            })
            return {"ok": True, "synced": [], "unchanged": [], "deleted": ["p_old"], "failed": []}

        write_json(self.app.project_slash.managed_path(self.ctx.state_dir), {
            "managed": {}, "ok": True, "last_digest": "non-empty-digest", "last_sync_at": time.time(),
        })
        with mock.patch.dict(os.environ, {projects.ENV: "0"}), \
                mock.patch.object(self.app.project_slash, "sync_dynamic", side_effect=fake_sync), \
                mock.patch.object(self.app.runtime.shutdown, "wait", return_value=False):
            self.app.project_slash.sync_loop(self.ctx)
        self.assertEqual(calls, [1, 2])
        self.assertNotIn("/board", json.dumps(slash_cards.not_found_card("无", []), ensure_ascii=False))

    def test_fold_picker_rereads_folded_state_under_lock_and_empty_preview_resets_sent(self):
        from covey.app.project import project_slash as ps_mod
        from covey.app.project.project_talk import browse_card_lock

        self.send("/p", mid="m_race")
        _, card_mid, _ = self.sent_cards[0]
        real_lock = browse_card_lock

        # Flip saved folded=True right before entering browse_card_lock to prove fold_picker re-reads under lock.
        def lock_after_flip(state, voice, mid):
            ctx_mgr = real_lock(state, voice, mid)
            path = self.app.project_slash._card_path(state, mid)
            doc = json.loads(path.read_text(encoding="utf-8"))
            doc["folded"] = True
            write_json(path, doc)
            return ctx_mgr

        with mock.patch.object(ps_mod, "browse_card_lock", side_effect=lock_after_flip):
            self.assertEqual(self.app.project_slash.fold_picker(self.ctx, CHAT, "m_race2", card_mid), "unfold")
        self.assertFalse(self.app.project_slash._read_card(self.ctx.state_dir, card_mid).get("folded"))

        # _pick_submit with has_body=True, source_event=None, and empty preview resets sent=False and notifies.
        self.app.messenger.send_message.reset_mock()
        empty_mid = "om_pick_empty_preview"
        self.app.project_slash._save_card(self.ctx.state_dir, empty_mid, {
            "kind": "project_pick", "chat_id": CHAT, "card_id": "cid_empty", "sequence": 0,
            "query": "Covey", "has_body": True, "preview": "   ", "source_event": None,
            "source_message_id": "om_orig_e", "has_media": False, "has_quote": False, "sent": False,
        })
        self.click({"kind": slash_cards.PICK_SEND_KIND, "project_id": self.p1["id"]}, mid=empty_mid, event_id="ev_e1")
        self.assertFalse(self.app.project_slash._read_card(self.ctx.state_dir, empty_mid).get("sent"))
        self.assertEqual(self.app.messenger.send_message.call_count, 1)
        self.assertIn("已失效", self.app.messenger.send_message.call_args.args[2])

    def test_top_limit_zero_sync_loop_backs_off_and_stops_after_max_failures(self):
        from covey.app.project import project_slash as ps_mod

        waits = []
        calls = []

        def fake_wait(timeout):
            waits.append(timeout)
            return False

        def always_fail(ctx):
            calls.append(len(calls) + 1)
            return {"ok": False, "error": "network", "synced": [], "unchanged": [], "deleted": [], "failed": []}

        write_json(self.app.project_slash.managed_path(self.ctx.state_dir), {
            "managed": {"p_old": {"project_id": "p1"}}, "ok": False, "last_digest": "x", "last_sync_at": 0,
        })
        with mock.patch.object(core, "top_limit", return_value=0), \
                mock.patch.object(self.app.project_slash, "sync_dynamic", side_effect=always_fail), \
                mock.patch.object(self.app.runtime.shutdown, "wait", side_effect=fake_wait):
            self.app.project_slash.sync_loop(self.ctx)
        self.assertEqual(len(calls), ps_mod.TOP_ZERO_MAX_FAILURES)
        self.assertEqual(waits, [ps_mod.START_WAIT, 30, 60, 120, 240, 300])

    def test_top_limit_zero_sync_loop_keeps_failure_count_across_throttled_and_busy(self):
        from covey.app.project import project_slash as ps_mod

        fail_res = {"ok": False, "error": "network", "synced": [], "unchanged": [], "deleted": [], "failed": []}
        throttled_res = {"ok": True, "skipped": "throttled", "synced": [], "unchanged": [], "deleted": [], "failed": []}
        busy_res = {"ok": True, "skipped": "busy", "synced": [], "unchanged": [], "deleted": [], "failed": []}
        # Interleave throttled/busy between failures; failures must NOT reset and must stop at the 6th failure.
        seq = [fail_res, throttled_res, fail_res, busy_res, fail_res, throttled_res,
               fail_res, busy_res, fail_res, throttled_res, fail_res, fail_res]
        calls = []

        def fake_sync(ctx):
            idx = len(calls)
            calls.append(seq[idx])
            return seq[idx]

        write_json(self.app.project_slash.managed_path(self.ctx.state_dir), {
            "managed": {"p_old": {"project_id": "p1"}}, "ok": False, "last_digest": "x", "last_sync_at": 0,
        })
        with mock.patch.object(core, "top_limit", return_value=0), \
                mock.patch.object(self.app.project_slash, "sync_dynamic", side_effect=fake_sync), \
                mock.patch.object(self.app.runtime.shutdown, "wait", return_value=False):
            self.app.project_slash.sync_loop(self.ctx)
        self.assertEqual(sum(1 for r in calls if not r.get("ok")), ps_mod.TOP_ZERO_MAX_FAILURES)
        self.assertEqual(len(calls), 11)

    def test_real_member_topic_job_activity_outranks_stale_project_updated_at(self):
        from covey.core.jobs import upsert_job_record

        # Backdate p1/p2/p3 records, then create a fresh job on p2 (active) and p3 (folded) member topics.
        now = time.time()
        member_tid_p2 = "a" * 32
        member_tid_p3 = "m" * 32
        for rec, age, extra in (
            (self.p1, 300, {}),
            (self.p2, 600, {"threads": [member_tid_p2]}),
            (self.p3, 3600, {"threads": [member_tid_p3]}),
        ):
            write_json(projects.record_path(self.ctx.state_dir, rec["id"]), {
                **projects.read_record(self.ctx.state_dir, rec["id"]),
                **extra, "updated_at": now - age, "created_at": now - age - 10,
            })
        upsert_job_record(self.ctx.state_dir, "k_member_p2", job_id=776, topic_id=member_tid_p2,
                          chat_id=CHAT, status="running", updated_at=now - 5)
        upsert_job_record(self.ctx.state_dir, "k_member_fresh", job_id=777, topic_id=member_tid_p3,
                          chat_id=CHAT, status="running", updated_at=now)

        # Dynamic '/' panel excludes folded p3 and orders active projects by member-topic activity (p2 ahead of p1).
        specs, _ = self.app.project_slash.desired_specs(self.ctx.state_dir, limit=3)
        self.assertEqual([s.command for s in specs], ["pea55", "p2837"])

        # /p picker still includes folded p3 and ranks it first by freshest member activity.
        self.send("/p", mid="m_fresh_order")
        _, _, picker = self.sent_cards[0]
        btns = [b for b in _buttons(picker) if (b.get("behaviors") or [{}])[0].get("value", {}).get("project_id")]
        self.assertEqual(btns[0]["behaviors"][0]["value"]["project_id"], self.p3["id"])

    def test_recent_done_project_ranks_after_active_and_auto_reopens_across_all_three_paths(self):
        from covey.app.project import project_loop

        now = time.time()
        recent_done = self._make_project("e0d47d6a1111", "Seed接入网关与扩缩", state=projects.DONE,
                                         reason="已完成收尾", updated=now + 60)
        old_done = self._make_project("500812399999", "远古归档专项", state=projects.DONE,
                                      reason="旧收尾", updated=now - projects.DONE_SHOWN - 7200)
        cancelled = self._make_project("deadbeef0000", "已降级专项", state=projects.CANCELLED,
                                       reason=projects.DOWNGRADED, updated=now + 120)

        # 1. /p picker card keeps active/paused p1..p3 ahead of recent_done (even with fresher updated_at),
        # labels recent_done as “已收尾”, keeps ACTIVE clean (no “在做”), and omits old/cancelled.
        self.send("/p", mid="m_done_picker")
        _, picker_mid, picker = self.sent_cards[0]
        dumped = json.dumps(picker, ensure_ascii=False)
        self.assertIn("Seed接入网关与扩缩", dumped)
        self.assertIn("已收尾", dumped)
        self.assertIn("收起", dumped)
        self.assertNotIn("在做", dumped)
        self.assertNotIn(old_done["name"], dumped)
        self.assertNotIn(cancelled["name"], dumped)
        btns = [b for b in _buttons(picker) if (b.get("behaviors") or [{}])[0].get("value", {}).get("project_id")]
        self.assertEqual([b["behaviors"][0]["value"]["project_id"] for b in btns],
                         [self.p1["id"], self.p2["id"], self.p3["id"], recent_done["id"]])

        # 2. desired_specs (/) Top-N keeps active first, recent_done after with clean “· 已收尾” (no “· 负责人”),
        # and excludes paused/folded p3 from dynamic '/' sync.
        specs, _ = self.app.project_slash.desired_specs(self.ctx.state_dir, limit=10)
        self.assertEqual([s.command for s in specs], ["p2837", "pea55", "pe0d4"])
        self.assertEqual(specs[0].description, "产品打磨与CUA全面优化Covey")
        self.assertEqual(specs[2].description, "Seed接入网关与扩缩 · 已收尾")
        self.assertNotIn("pbe01", [s.command for s in specs])
        self.assertNotIn(core.command_name(old_done), [s.command for s in specs])
        self.assertNotIn(core.command_name(cancelled), [s.command for s in specs])

        # 3. Verify real DONE -> ACTIVE reopen on all 3 paths (using real owner_turn on submission).
        harness_app = self.app.apps[self.app.topics.default]

        def real_enqueue(ctx, content, chat, mid, **kw):
            project_loop.owner_turn(ctx.state_dir, ctx.topic_id, chat, mid)
            return BridgeReplyJob(
                job_id=101, user_text=content, chat_id=chat, message_id=mid, topic_id=ctx.topic_id,
                workspace_name=ctx.workspace_name, workdir=ctx.workdir, history_path=ctx.history_path,
                session_path=ctx.session_path, sessions_dir=ctx.sessions_dir, timeout=60)

        def real_handle(event, target, **kw):
            self.lead_events.append((target.topic_id, event, kw))
            real_enqueue(target, event["content"], event["chat_id"], event["message_id"])

        harness_app.submission.enqueue_chat_job = mock.MagicMock(side_effect=real_enqueue)
        harness_app.handle_event = real_handle

        # Path A: /p picker inline submit reopens recent_done -> ACTIVE.
        self.click({"kind": slash_cards.PICKER_SEND_KIND}, mid=picker_mid, event_id="ev_reopen_picker",
                   form_value={"project_id": recent_done["id"], "message": "继续扩缩容"})
        self.assertEqual(projects.read_record(self.ctx.state_dir, recent_done["id"])["state"], projects.ACTIVE)

        # Path B: /p <keyword> <message> fuzzy match with image attachment reopens DONE -> ACTIVE.
        projects.set_state(self.ctx.state_dir, recent_done["id"], projects.DONE, "再次收尾")
        post = json.dumps({"zh_cn": {"content": [[{"tag": "text", "text": "/p 网关 补测扩缩"},
                                                  {"tag": "img", "image_key": "img_reopen"}]]}}, ensure_ascii=False)
        self.send(post, mid="om_reopen_fuzzy", message_type="post")
        self.assertEqual(projects.read_record(self.ctx.state_dir, recent_done["id"])["state"], projects.ACTIVE)
        self.assertIn("img_reopen", self.lead_events[-1][1]["content"])

        # Path C: both compact /pe0d4 and legacy /p_seed_e0d4 reopen DONE -> ACTIVE.
        projects.set_state(self.ctx.state_dir, recent_done["id"], projects.DONE, "三次收尾")
        self.send("/pe0d4 短码唤醒", mid="om_reopen_dyn_new")
        self.assertEqual(projects.read_record(self.ctx.state_dir, recent_done["id"])["state"], projects.ACTIVE)
        self.assertEqual(self.lead_events[-1][1]["content"], "短码唤醒")

        projects.set_state(self.ctx.state_dir, recent_done["id"], projects.DONE, "四次收尾")
        self.send("/p_seed_e0d4 再查一下", mid="om_reopen_dyn")
        self.assertEqual(projects.read_record(self.ctx.state_dir, recent_done["id"])["state"], projects.ACTIVE)
        self.assertEqual(self.lead_events[-1][1]["content"], "再查一下")

    def test_slash_cards_meet_hard_limits_at_max_options_with_mixed_states(self):
        from covey.core import card_limits

        states = ("在做", "停住", "收起", "已收尾")
        rows = [{"id": f"{i:012x}", "name": f"长专项名称测试第{i}号产品打磨与优化", "state": states[i % 4]}
                for i in range(60)]
        for name, built in (
            ("picker", slash_cards.picker_card(rows)),
            ("disambig", slash_cards.disambig_card("产品打磨", rows[:10], "请同步推进")),
            ("not_found", slash_cards.not_found_card("未知", rows, "请同步推进")),
        ):
            with self.subTest(card=name):
                self.assertIs(built.get("config", {}).get("enable_forward"), False)
                self.assertIsNone(card_limits.check(built, message=True))
                self.assertLessEqual(card_limits.element_count(built), card_limits.CARD_NODES)
                dumped = json.dumps(built, ensure_ascii=False)
                self.assertLessEqual(len(dumped.encode("utf-8")), card_limits.CARD_BYTES)
                self.assertNotIn("在做", dumped)

    def test_direct_deliver_failure_records_terminal_ledger_fate_and_avoids_false_lost_alert(self):
        from covey.core import inbound_ledger

        # Unreadable lead topic: /p direct delivery fails, notifies owner, and marks ledger not_queued.
        topic_file(self.ctx.state_dir, self.p1["lead_topic_id"]).unlink()
        self.send("/p 产品打磨 负责人坏了测试", mid="om_no_lead")
        self.assertEqual(self.lead_events, [])
        row = inbound_ledger.entry(self.ctx.state_dir, "om_no_lead")
        self.assertEqual(row["fate"], "not_queued")
        self.assertIn("负责人话题读不到", row["reason"])
        late = time.time() + inbound_ledger.STALE_SECONDS + 10
        self.assertFalse(inbound_ledger.lost_before(self.ctx.state_dir, "om_no_lead", now=late))

        # Cancelled project in deliver_event marks ledger refused and avoids false lost_before.
        cancelled = self._make_project("deadbeef1234", "已取消专项", state=projects.CANCELLED, updated=time.time())
        inbound_ledger.received(self.ctx.state_dir, {
            "message_id": "om_cancelled", "chat_id": CHAT, "chat_type": "p2p", "content": "/p 已取消专项 测试",
        })
        ok = self.app.project_slash.deliver_event(
            self.ctx, CHAT, cancelled, {"message_id": "om_cancelled", "chat_id": CHAT, "content": "测试"}, "om_cancelled",
        )
        self.assertFalse(ok)
        row_c = inbound_ledger.entry(self.ctx.state_dir, "om_cancelled")
        self.assertEqual(row_c["fate"], "refused")
        self.assertIn("已结束", row_c["reason"])
        self.assertFalse(inbound_ledger.lost_before(self.ctx.state_dir, "om_cancelled", now=late))

    def test_paused_and_folded_projects_skipped_from_dynamic_sync_but_kept_in_picker(self):
        # p3 is PAUSED + IDLE (folded); add a guard-paused project too.
        guard_paused = self._make_project("cafebabe1111", "护栏停住专项", state=projects.PAUSED, reason="stalled",
                                          updated=time.time() + 10)
        specs, _ = self.app.project_slash.desired_specs(self.ctx.state_dir, limit=10)
        cmds = [s.command for s in specs]
        self.assertEqual(cmds, ["p2837", "pea55"])
        self.assertNotIn("pbe01", cmds)
        self.assertNotIn(core.command_name(guard_paused), cmds)
        # /p picker still lists both paused and folded projects so the owner can wake them up.
        self.send("/p", mid="om_picker_has_paused")
        dumped = json.dumps(self.sent_cards[0][2], ensure_ascii=False)
        self.assertIn("护栏停住专项", dumped)
        self.assertIn("推理服务快速部署与扩缩容", dumped)

    def test_sensitive_word_40000030_circuits_single_project_saves_rest_and_recovers_on_rename(self):
        bad = self._make_project("bad400301111", "含敏感词旧标题", state=projects.ACTIVE, updated=time.time() - 900)
        bad_cmd = core.command_name(bad)
        online = {}
        clock = [100]
        calls = {"list": 0, "create": 0, "delete": 0}
        logs = []
        self.app.runtime.log = logs.append

        def fake_runner(argv, **kw):
            if "+slash-command-list" in argv:
                calls["list"] += 1
                ordered = sorted(online.values(), key=lambda x: -int(x["create_time"]))
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"items": ordered}}), "")
            if "+slash-command-create" in argv:
                calls["create"] += 1
                cmd = argv[argv.index("--command") + 1]
                desc = argv[argv.index("--description") + 1]
                if "敏感词" in desc:
                    return subprocess.CompletedProcess(
                        argv, 1,
                        json.dumps({"ok": False, "error": {"type": "api", "code": 40000030, "message": "sensitive word"}}),
                        "",
                    )
                clock[0] += 1
                cid = f"cid_{cmd}_{clock[0]}"
                online[cmd] = {
                    "command_id": cid, "command": cmd, "create_time": str(clock[0]),
                    "description": {"default_value": desc, "i18n": {"zh_cn": desc, "en_us": desc}},
                    "icon": {"icon_key": core.ICON_KEY},
                }
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"command_id": cid}}), "")
            if "+slash-command-delete" in argv:
                calls["delete"] += 1
                cid = argv[argv.index("--command-id") + 1]
                for key, val in list(online.items()):
                    if val["command_id"] == cid:
                        online.pop(key, None)
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"action": "deleted"}}), "")
            raise AssertionError(f"unexpected argv: {argv}")

        self.app.project_slash._sync_fn = lambda profile, specs, managed, *, fixed_names=(), bottom_anchor="": (
            slash_commands.sync_dynamic(profile, specs, managed, fixed_names=fixed_names,
                                        bottom_anchor=bottom_anchor, runner=fake_runner)
        )
        with mock.patch.object(slash_commands.time, "sleep"):
            r1 = self.app.project_slash.sync_dynamic(self.ctx, now=1000.0)
            self.assertTrue(r1["ok"])
            self.assertEqual(set(online.keys()), {"p2837", "pea55"})
            saved = read_object(self.app.project_slash.managed_path(self.ctx.state_dir))
            self.assertTrue(saved.get("ok"))
            self.assertIn(bad["id"], saved.get("blocked") or {})
            self.assertEqual(sum("40000030" in line for line in logs), 1)
            snap_calls = dict(calls)

            # Subsequent ticks (40s, 100s later) must skip unchanged with zero API calls and zero delete/recreate churn.
            r2 = self.app.project_slash.sync_dynamic(self.ctx, now=1040.0)
            r3 = self.app.project_slash.sync_dynamic(self.ctx, now=1100.0)
            self.assertEqual(r2.get("skipped"), "unchanged")
            self.assertEqual(r3.get("skipped"), "unchanged")
            self.assertEqual(calls, snap_calls)
            self.assertEqual(calls["delete"], 0)
            self.assertEqual(sum("40000030" in line for line in logs), 1)

            # Renaming the blocked project clears the circuit breaker and syncs it automatically.
            projects.set_name(self.ctx.state_dir, bad["id"], "合规新标题")
            r4 = self.app.project_slash.sync_dynamic(self.ctx, now=1140.0)
            self.assertTrue(r4["ok"])
            self.assertIn(bad_cmd, online)
            saved_after = read_object(self.app.project_slash.managed_path(self.ctx.state_dir))
            self.assertNotIn(bad["id"], saved_after.get("blocked") or {})

    def test_transient_500_does_not_block_and_recovers_on_retry(self):
        fail_once = [True]

        def fake_runner(argv, **kw):
            if "+slash-command-list" in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"items": []}}), "")
            if "+slash-command-create" in argv:
                cmd = argv[argv.index("--command") + 1]
                if cmd == "pea55" and fail_once[0]:
                    return subprocess.CompletedProcess(
                        argv, 1,
                        json.dumps({"ok": False, "error": {"type": "api", "status_code": 500, "code": 500, "message": "boom"}}),
                        "",
                    )
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"command_id": "cid_" + cmd}}), "")
            raise AssertionError(f"unexpected argv: {argv}")

        self.app.project_slash._sync_fn = lambda profile, specs, managed, *, fixed_names=(), bottom_anchor="": (
            slash_commands.sync_dynamic(profile, specs, managed, fixed_names=fixed_names,
                                        bottom_anchor=bottom_anchor, runner=fake_runner)
        )
        with mock.patch.object(slash_commands.time, "sleep"):
            r1 = self.app.project_slash.sync_dynamic(self.ctx, now=1000.0)
            self.assertFalse(r1["ok"])
            saved1 = read_object(self.app.project_slash.managed_path(self.ctx.state_dir))
            self.assertFalse(saved1.get("ok"))
            self.assertEqual(saved1.get("blocked") or {}, {})
            fail_once[0] = False
            r2 = self.app.project_slash.sync_dynamic(self.ctx, now=1040.0)
            self.assertTrue(r2["ok"])
            self.assertIn("pea55", r2["synced"])

    def test_global_batch_failure_does_not_circuit_break_and_blocked_entries_expire(self):
        from covey.app.project import project_slash as ps_mod

        online, broken = {}, [True]
        clock = [100]

        def fake_runner(argv, **kw):
            if "+slash-command-list" in argv:
                ordered = sorted(online.values(), key=lambda x: -int(x["create_time"]))
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"items": ordered}}), "")
            if "+slash-command-create" in argv:
                if broken[0]:
                    return subprocess.CompletedProcess(
                        argv, 1,
                        json.dumps({"ok": False, "error": {"type": "validation", "message": "bad flag"}}), "",
                    )
                cmd = argv[argv.index("--command") + 1]
                clock[0] += 1
                online[cmd] = {
                    "command_id": f"cid_{cmd}_{clock[0]}", "command": cmd, "create_time": str(clock[0]),
                    "description": {"default_value": "", "i18n": {}}, "icon": {"icon_key": core.ICON_KEY},
                }
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"command_id": f"cid_{cmd}_{clock[0]}"}}), "")
            if "+slash-command-delete" in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {}}), "")
            raise AssertionError(f"unexpected argv: {argv}")

        ps = self.app.project_slash
        ps._sync_fn = lambda profile, specs, managed, *, fixed_names=(), bottom_anchor="": (
            slash_commands.sync_dynamic(profile, specs, managed, fixed_names=fixed_names,
                                        bottom_anchor=bottom_anchor, runner=fake_runner)
        )
        with mock.patch.object(slash_commands.time, "sleep"):
            wanted = [s.command for s in ps.desired_specs(self.ctx.state_dir)[0]]
            r1 = ps.sync_dynamic(self.ctx, now=1000.0)
            self.assertFalse(r1["ok"])
            saved = read_object(ps.managed_path(self.ctx.state_dir))
            self.assertEqual(saved.get("blocked") or {}, {})

            broken[0] = False
            r2 = ps.sync_dynamic(self.ctx, now=1060.0, force=True)
            self.assertTrue(r2["ok"])
            self.assertEqual(sorted(online.keys()), sorted(wanted))

            # Single-item block expires automatically after BLOCKED_TTL_SECONDS without rename.
            bad = self._make_project("exp400301111", "临时被拒标题", state=projects.ACTIVE, updated=time.time() - 500)
            bad_cmd = core.command_name(bad)
            reject_bad = [True]

            def runner_single(argv, **kw):
                if "+slash-command-create" in argv and argv[argv.index("--command") + 1] == bad_cmd and reject_bad[0]:
                    return subprocess.CompletedProcess(
                        argv, 1,
                        json.dumps({"ok": False, "error": {"type": "api", "code": 40000030, "message": "sensitive"}}), "",
                    )
                return fake_runner(argv, **kw)

            ps._sync_fn = lambda profile, specs, managed, *, fixed_names=(), bottom_anchor="": (
                slash_commands.sync_dynamic(profile, specs, managed, fixed_names=fixed_names,
                                            bottom_anchor=bottom_anchor, runner=runner_single)
            )
            r3 = ps.sync_dynamic(self.ctx, now=2000.0, force=True)
            self.assertTrue(r3["ok"])
            saved_blk = read_object(ps.managed_path(self.ctx.state_dir))
            self.assertIn(bad["id"], saved_blk.get("blocked") or {})
            self.assertGreater(saved_blk["blocked"][bad["id"]]["expires_at"], 2000.0)

            reject_bad[0] = False
            r4 = ps.sync_dynamic(self.ctx, now=2000.0 + ps_mod.BLOCKED_TTL_SECONDS + 10.0, force=True)
            self.assertTrue(r4["ok"])
            self.assertIn(bad_cmd, online)
            self.assertNotIn(bad["id"], read_object(ps.managed_path(self.ctx.state_dir)).get("blocked") or {})


if __name__ == "__main__":
    unittest.main()
