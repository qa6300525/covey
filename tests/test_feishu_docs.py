"""Mocked behavior unit tests for covey/feishu/docs.py (lark-cli --as user wrapper).

All subprocess invocations are mocked; zero real Feishu network requests are made and all sample URLs
use example.feishu.cn.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.feishu import docs

ALL_SCOPES = "docx:document:create docx:document:readonly docx:document:write_only drive:drive:readonly"


def _proc(payload: dict, rc: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["lark-cli"],
        returncode=rc,
        stdout=json.dumps(payload, ensure_ascii=False),
        stderr="",
    )


class FeishuDocsProbeTest(unittest.TestCase):
    def setUp(self) -> None:
        docs.clear_probe_cache()
        self.addCleanup(docs.clear_probe_cache)

    def test_probe_order_proxy_then_default_then_bridge_and_ttl_cache(self) -> None:
        seen_argvs: list[list[str]] = []

        def fake_run(argv, **kwargs):
            seen_argvs.append(list(argv))
            if "--profile" in argv and argv[argv.index("--profile") + 1] == "proxy-prof":
                return _proc({"appId": "cli_proxy", "identities": {"user": {"status": "expired"}}})
            if "--profile" not in argv:
                return _proc({
                    "appId": "cli_default",
                    "identities": {"user": {"status": "ready", "openId": "ou_other_app", "scope": ALL_SCOPES}},
                })
            raise AssertionError(f"should stop at default profile before bridge: {argv}")

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_run):
            res = docs.probe_user_docs_profile(
                env={"COVEY_PROXY_PROFILE": "proxy-prof", "HOME": "/nonexistent"},
                bridge_profile="bridge-prof",
                bot_app_id="cli_bot",
                owner_open_id="ou_owner",
                now=100.0,
            )
            # Second call inside 60s TTL hits cache without spawning lark-cli again.
            res2 = docs.probe_user_docs_profile(
                env={"COVEY_PROXY_PROFILE": "proxy-prof", "HOME": "/nonexistent"},
                bridge_profile="bridge-prof",
                bot_app_id="cli_bot",
                owner_open_id="ou_owner",
                now=130.0,
            )
            # Call past 60s TTL probes again.
            docs.probe_user_docs_profile(
                env={"COVEY_PROXY_PROFILE": "proxy-prof", "HOME": "/nonexistent"},
                bridge_profile="bridge-prof",
                bot_app_id="cli_bot",
                owner_open_id="ou_owner",
                now=165.0,
            )

        self.assertTrue(res.ready)
        self.assertEqual(res.profile, "")
        self.assertEqual(res.app_id, "cli_default")
        self.assertEqual(res, res2)
        # 2 probes on first miss (proxy-prof, default) + 0 on cache hit + 2 after TTL expiry = 4 calls.
        self.assertEqual(len(seen_argvs), 4)
        self.assertEqual(seen_argvs[0], ["lark-cli", "--profile", "proxy-prof", "auth", "status", "--json"])
        self.assertEqual(seen_argvs[1], ["lark-cli", "auth", "status", "--json"])

    def test_probe_rejects_same_app_open_id_mismatch_and_missing_scopes(self) -> None:
        # Same appId with different openId must be refused.
        def same_app_other_user(argv, **kwargs):
            return _proc({
                "appId": "cli_bot",
                "identities": {"user": {"status": "ready", "openId": "ou_stranger", "scope": ALL_SCOPES}},
            })

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=same_app_other_user):
            res = docs.probe_user_docs_profile(
                env={"HOME": "/nonexistent"},
                bot_app_id="cli_bot",
                owner_open_id="ou_owner",
                force=True,
            )
        self.assertFalse(res.ready)
        self.assertEqual(res.hint, docs.FEISHU_LOGIN_HINT)
        self.assertIn("不一致", res.reason)

        # Missing write scope returns ready=False with clear hint.
        def missing_scope(argv, **kwargs):
            return _proc({
                "appId": "cli_user",
                "identities": {"user": {"status": "ready", "openId": "ou_x", "scope": "docx:document:readonly"}},
            })

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=missing_scope):
            res2 = docs.probe_user_docs_profile(env={"HOME": "/nonexistent"}, force=True)
        self.assertFalse(res2.ready)
        self.assertIn("docx:document:create", res2.reason)
        self.assertEqual(res2.hint, docs.FEISHU_LOGIN_HINT)

    def test_probe_falls_back_to_real_user_home_for_lark_cli_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real_home = Path(tmp) / "real-user"
            (real_home / ".lark-cli").mkdir(parents=True)
            fake_home = Path(tmp) / "isolated-home"
            fake_home.mkdir()
            captured_envs: list[dict] = []

            def fake_run(argv, **kwargs):
                captured_envs.append(dict(kwargs.get("env") or {}))
                return _proc({"appId": "cli_u", "identities": {"user": {"status": "ready", "scope": ALL_SCOPES}}})

            with mock.patch("covey.feishu.docs.pwd.getpwuid", return_value=SimpleNamespace(pw_dir=str(real_home))), \
                    mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_run):
                res = docs.probe_user_docs_profile(env={"HOME": str(fake_home)}, force=True)

            self.assertTrue(res.ready)
            self.assertEqual(captured_envs[0]["HOME"], str(real_home))


class FeishuDocsOperationsTest(unittest.TestCase):
    def test_create_doc_uses_stdin_escapes_tags_and_prepends_source_link(self) -> None:
        captured: dict = {}

        def fake_run(argv, **kwargs):
            captured["argv"] = list(argv)
            captured["input"] = kwargs.get("input")
            return _proc({
                "code": 0,
                "data": {
                    "document_id": "doxcnCreate001",
                    "url": "https://example.feishu.cn/docx/doxcnCreate001",
                    "title": "精读笔记",
                    "revision_id": 1,
                },
            })

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_run):
            res = docs.create_doc(
                "user-prof",
                "精读笔记",
                "检查 <topic_id> 与 `<keep>` 差异",
                source_title="T12 缓存排查",
                source_url="https://example.feishu.cn/topics/" + "a" * 32,
            )

        self.assertEqual(res["token"], "doxcnCreate001")
        self.assertEqual(res["url"], "https://example.feishu.cn/docx/doxcnCreate001")
        self.assertEqual(res["revision_id"], 1)
        self.assertEqual(res["mode"], "user")
        self.assertIn("--content", captured["argv"])
        self.assertEqual(captured["argv"][captured["argv"].index("--content") + 1], "-")
        self.assertIn("--parent-position", captured["argv"])
        self.assertIn("my_library", captured["argv"])
        self.assertIn("T12 缓存排查", captured["input"])
        self.assertIn("[在 Covey 工作台打开](https://example.feishu.cn/topics/", captured["input"])
        self.assertIn("\\<topic_id>", captured["input"])
        self.assertIn("`<keep>`", captured["input"])

    def test_inspect_doc_unwraps_wiki_and_verifies_outline_and_rejects_non_docx(self) -> None:
        calls: list[list[str]] = []

        def fake_wiki(argv, **kwargs):
            calls.append(list(argv))
            if "+inspect" in argv:
                return _proc({"data": {"obj_type": "docx", "obj_token": "doxcnWikiDoc01", "title": "旧名"}})
            if "+fetch" in argv:
                return _proc({"data": {"document": {"title": "知识库精读文档", "revision_id": 15}}})
            raise AssertionError(f"unexpected call: {argv}")

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_wiki):
            info = docs.inspect_doc("", "https://example.feishu.cn/wiki/wikcnAbcDef12345")

        self.assertEqual(info["token"], "doxcnWikiDoc01")
        self.assertEqual(info["doc_type"], "wiki")
        self.assertEqual(info["title"], "知识库精读文档")
        self.assertEqual(info["revision_id"], 15)
        self.assertIn("--scope", calls[1])
        self.assertIn("outline", calls[1])

        # Non-docx (sheet) is refused cleanly.
        with mock.patch(
            "covey.feishu.docs.subprocess.run",
            return_value=_proc({"data": {"obj_type": "sheet", "obj_token": "shtcn123"}}),
        ):
            with self.assertRaises(docs.DocsError):
                docs.inspect_doc("", "https://example.feishu.cn/wiki/wikcnSheet12345")

        # Invalid URL rejected before any CLI call.
        with self.assertRaises(ValueError):
            docs.inspect_doc("", "http://example.feishu.cn/sheets/abc1234567")

    def test_append_and_overwrite_doc_pass_revision_and_stdin(self) -> None:
        seen: list[tuple[list[str], str | None]] = []

        def fake_run(argv, **kwargs):
            seen.append((list(argv), kwargs.get("input")))
            return _proc({"data": {"revision_id": 19}})

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_run):
            a_res = docs.append_doc("", "doxcnTok01", "新增 <tag> 段落", revision_id=18)
            o_res = docs.overwrite_doc("", "doxcnTok01", "全文 <tag> 覆盖", revision_id=19)

        self.assertEqual(a_res["revision_id"], 19)
        self.assertEqual(o_res["revision_id"], 19)
        self.assertIn("append", seen[0][0])
        self.assertIn("18", seen[0][0])
        self.assertIn("\\<tag>", seen[0][1] or "")
        self.assertIn("overwrite", seen[1][0])
        self.assertIn("19", seen[1][0])
        self.assertIn("\\<tag>", seen[1][1] or "")

    def test_check_overwrite_safety_detects_comments_rich_blocks_and_rev_drift(self) -> None:
        # Case 1: unresolved comments + rich blocks (while <callout> inside <codeblock> is ignored).
        def rich_and_comments(argv, **kwargs):
            if "+fetch" in argv:
                xml = (
                    "<document><paragraph>正文</paragraph>"
                    "<codeblock><callout>code sample</callout></codeblock>"
                    "<whiteboard id='w1'/><bitable id='b1'/><image token='img1'/>"
                    "</document>"
                )
                return _proc({"data": {"revision_id": 22, "content": xml, "reference_map": {"comments": {"c1": {}}}}})
            if "+list-comments" in argv:
                return _proc({"data": {"items": [{"comment_id": "c1"}, {"comment_id": "c2"}]}})
            raise AssertionError(argv)

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=rich_and_comments):
            safety = docs.check_overwrite_safety("", "doxcnSafe01", expected_revision_id=22)

        self.assertFalse(safety.safe)
        self.assertEqual(safety.conflict_kind, "feishu_has_comments_or_rich")
        self.assertEqual(safety.comment_count, 2)
        self.assertEqual(safety.rich_blocks, ("bitable", "image", "whiteboard"))
        self.assertNotIn("callout", safety.rich_blocks)

        # Case 2: clean doc, but remote revision_id changed.
        def rev_changed(argv, **kwargs):
            if "+fetch" in argv:
                return _proc({"data": {"revision_id": 25, "content": "<document><paragraph>ok</paragraph></document>"}})
            if "+list-comments" in argv:
                return _proc({"data": {"items": []}})
            raise AssertionError(argv)

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=rev_changed):
            safety2 = docs.check_overwrite_safety("", "doxcnSafe01", expected_revision_id=22)

        self.assertFalse(safety2.safe)
        self.assertEqual(safety2.conflict_kind, "feishu_rev_changed")
        self.assertEqual(safety2.revision_id, 25)

        # Case 3: clean doc and matching revision_id -> safe!
        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=rev_changed):
            safety3 = docs.check_overwrite_safety("", "doxcnSafe01", expected_revision_id=25)

        self.assertTrue(safety3.safe)
        self.assertEqual(safety3.conflict_kind, "")
        self.assertIn("<paragraph>ok</paragraph>", safety3.remote_content)

        # Case 4: reference_map nested under data.document is detected even when list-comments returns empty.
        def nested_ref_comments(argv, **kwargs):
            if "+fetch" in argv:
                return _proc({
                    "data": {
                        "document": {
                            "revision_id": 25,
                            "content": "<document><paragraph>正文</paragraph></document>",
                            "reference_map": {"comments": {"c1": {"data": "评论内容"}}},
                        }
                    }
                })
            if "+list-comments" in argv:
                return _proc({"data": {"items": []}})
            raise AssertionError(argv)

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=nested_ref_comments):
            safety4 = docs.check_overwrite_safety("", "doxcnSafe01", expected_revision_id=25)
        self.assertFalse(safety4.safe)
        self.assertEqual(safety4.comment_count, 1)
        self.assertEqual(safety4.conflict_kind, "feishu_has_comments_or_rich")
        self.assertIn("正文", safety4.remote_content)

    def test_mutating_timeout_marks_uncertain_and_parse_doc_url_rejects_line_separators(self) -> None:
        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=subprocess.TimeoutExpired(["lark-cli"], 90)):
            with self.assertRaises(docs.DocsError) as ctx:
                docs.append_doc("", "doxcnTok01", "- 新内容")
        self.assertTrue(ctx.exception.uncertain)
        self.assertIn("不确定", str(ctx.exception))
        self.assertNotIn("稍后重试", str(ctx.exception))

        for bad_url in (
            "https://example.feishu.cn/docx/doxcn12345678#x\u0085y",
            "https://example.feishu.cn/docx/doxcn12345678?a=\u2028b",
        ):
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ValueError):
                    docs.parse_doc_url(bad_url)


class FeishuDocLinkTest(unittest.TestCase):
    """A doc's link is judged as a browser would open it, the page embeds it in a frame: Feishu's and Lark's own domains, or the
    tenant's own host lark-cli gives back for the same document; the link kept is built from what lark-cli says."""

    def test_only_a_feishu_host_reached_as_a_browser_would_is_a_doc_link(self) -> None:
        for good in ("https://example.feishu.cn/docx/doxcn12345678", "https://a.b.larksuite.com/wiki/wikcnAbcDef12345?from=x#h",
                     "https://example.larkoffice.com:443/docx/doxcn12345678/", "HTTPS://Example.Feishu.cn/docx/doxcn12345678"):  # privacy: allow 飞书公开的文档域名，不是内部名
            with self.subTest(good=good):
                self.assertIn(docs.parse_doc_url(good)[0], ("docx", "wiki"))
        for bad in ("https://evil.example/docx/doxcn12345678",
                    "https://example.feishu.cn@evil.example/docx/doxcn12345678",
                    "https://user:@example.feishu.cn/docx/doxcn12345678",
                    "https://example.feishu.cn.evil.example/wiki/wikcnAbcDef12345",
                    "https://feishu.cn.evil.example/docx/doxcn12345678",
                    "https://xfeishu.cn/docx/doxcn12345678",
                    "https://127.0.0.1/docx/doxcn12345678",
                    "https://0x7f.1/docx/doxcn12345678",
                    "https://[::1]/docx/doxcn12345678",
                    "https://example.feishu.cn:8443/docx/doxcn12345678",
                    "https://example.feishu.cn/docx/doxcn12345678/../../app/other/index.html",
                    "https://example.feishu.cn/docx/doxcn12345678/%2e%2e/%2E%2E/app/x",
                    "https://example.feishu.cn\\evil.example/docx/doxcn12345678",
                    "https://example.ｆeishu.cn/docx/doxcn12345678",
                    "http://example.feishu.cn/docx/doxcn12345678",
                    "javascript:alert(1)//docx/doxcn12345678"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    docs.parse_doc_url(bad)
        self.assertEqual(docs.parse_doc_url("https://docs.tenant.example/docx/doxcn12345678", ("docs.tenant.example",)),
                         ("docx", "doxcn12345678"))

    def test_inspect_keeps_the_link_lark_cli_gives_back_never_the_pasted_one(self) -> None:
        def answer(url):
            def run(argv, **kwargs):
                if "+inspect" in argv:
                    return _proc({"data": {"obj_type": "docx", "obj_token": "doxcnReal0001", "title": "t", "url": url}})
                return _proc({"data": {"document": {"title": "精读", "revision_id": 3}}})
            return run

        pasted = "https://example.feishu.cn/docx/doxcnReal0001?from=from_copylink#part"
        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=answer("https://tenant.larkoffice.com/docx/doxcnReal0001?x=1")):  # privacy: allow 飞书公开的文档域名，不是内部名
            self.assertEqual(docs.inspect_doc("", pasted)["url"], "https://tenant.larkoffice.com/docx/doxcnReal0001")  # privacy: allow 飞书公开的文档域名，不是内部名
        # A tenant's own host is taken when lark-cli names it for the same document; any other host is refused.
        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=answer("https://docs.tenant.example/docx/doxcnReal0001")):
            self.assertEqual(docs.inspect_doc("", "https://docs.tenant.example/docx/doxcnReal0001")["url"],
                             "https://docs.tenant.example/docx/doxcnReal0001")
            with self.assertRaises(ValueError):
                docs.inspect_doc("", "https://evil.example/docx/doxcnReal0001")
        # Without a link from lark-cli the pasted Feishu host is kept with the type and token alone.
        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=answer("")):
            self.assertEqual(docs.inspect_doc("", "https://example.feishu.cn/wiki/wikcnAbcDef12345?x#y")["url"],
                             "https://example.feishu.cn/wiki/wikcnAbcDef12345")
            with self.assertRaises(ValueError):
                docs.inspect_doc("", "https://evil.example/docx/doxcnReal0001")


class FeishuDocsReadTest(unittest.TestCase):
    """The page's 精读 view and comment list read a bound doc through ``lark-cli --as user`` and never write to it."""

    def test_fetch_view_reads_im_markdown_title_revision_and_marks_a_cut_body(self) -> None:
        seen: list[list[str]] = []
        body = "# 验收方案\n\n---\n📌 - **四维验收**：先看单题质量\n\n## 第一节\n正文"

        def fake_run(argv, **kwargs):
            seen.append(list(argv))
            return _proc({"ok": True, "data": {"document": {"document_id": "doxcnView01", "revision_id": 19, "content": body}}})

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_run):
            view = docs.fetch_view("user-prof", "doxcnView01")
        self.assertEqual(seen[0], ["lark-cli", "--profile", "user-prof", "docs", "+fetch", "--as", "user", "--doc", "doxcnView01",
                                   "--doc-format", "im-markdown"])
        self.assertEqual(view, {"markdown": body, "title": "验收方案", "revision_id": 19, "truncated": False})

        # A body whose first line is not the title (an untitled doc) keeps the title empty and the body whole.
        with mock.patch("covey.feishu.docs.subprocess.run",
                        return_value=_proc({"data": {"document": {"content": "正文第一行\n# 不是标题"}}})):
            untitled = docs.fetch_view("", "doxcnView01")
        self.assertEqual((untitled["title"], untitled["markdown"], untitled["truncated"]), ("", "正文第一行\n# 不是标题", False))
        self.assertNotIn("revision_id", untitled)

        # Over VIEW_MAX_BYTES: cut on a character boundary and said so at the end, never silently.
        huge = "# 大文档\n" + "长" * docs.VIEW_MAX_BYTES
        with mock.patch("covey.feishu.docs.subprocess.run", return_value=_proc({"data": {"document": {"content": huge}}})):
            cut = docs.fetch_view("", "doxcnView01")
        self.assertTrue(cut["truncated"])
        self.assertLessEqual(len(cut["markdown"].encode("utf-8")), docs.VIEW_MAX_BYTES + 200)
        self.assertTrue(cut["markdown"].endswith(docs.VIEW_CUT_NOTE))
        with self.assertRaises(ValueError):
            docs.fetch_view("", " ")

    def test_list_comments_splits_solved_reads_pages_and_marks_more_than_it_read(self) -> None:
        def card(cid, solved, *texts, more=False):
            replies = [{"reply_id": f"{cid}-r{i}", "create_time": 1_796_190_400 + i, "content": {"elements": elements}}
                       for i, elements in enumerate(texts)]
            return {"comment_id": cid, "is_solved": solved, "is_whole": False, "quote": f"引用{cid}", "create_time": 1_796_190_400,
                    "update_time": 1_796_190_415, "has_more": more, "reply_list": {"replies": replies}}

        text = lambda words: {"type": "text_run", "text_run": {"text": words}}  # noqa: E731
        pages = {
            "": {"items": [card("c1", False, [text("这段要改 "), {"type": "person", "person": {"user_id": "ou_x"}}],
                                [text("回复一句")]),
                           card("c2", True, [text("看 "), {"type": "docs_link", "docs_link": {"url": "https://example.feishu.cn/docx/x"}}])],
                 "has_more": True, "page_token": "p2"},
            "p2": {"items": [card("c3", False, [text("第二页的评论")], more=True)], "has_more": False, "page_token": ""},
        }
        seen: list[list[str]] = []

        def fake_run(argv, **kwargs):
            seen.append(list(argv))
            token = argv[argv.index("--page-token") + 1] if "--page-token" in argv else ""
            return _proc({"ok": True, "data": {"file_type": "docx", **pages[token]}})

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_run):
            listed = docs.list_comments("", "doxcnCmt01")
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0][1:], ["drive", "+list-comments", "--as", "user", "--token", "doxcnCmt01", "--type", "docx",
                                       "--solved-status", "all", "--page-size", "100", "--format", "json"])
        self.assertEqual(seen[1][-2:], ["--page-token", "p2"])
        self.assertFalse(listed["truncated"])
        self.assertEqual([c["comment_id"] for c in listed["unresolved"]], ["c1", "c3"])
        self.assertEqual([c["comment_id"] for c in listed["resolved"]], ["c2"])
        first = listed["unresolved"][0]
        self.assertEqual(first["text"], "这段要改 @某人")
        self.assertEqual(first["quote"], "引用c1")
        self.assertEqual(first["replies"], [{"reply_id": "c1-r1", "text": "回复一句", "created_at": 1_796_190_401}])
        self.assertEqual((first["created_at"], first["updated_at"], first["whole"]), (1_796_190_400, 1_796_190_415, False))
        self.assertNotIn("more_replies", first)
        self.assertTrue(listed["unresolved"][1]["more_replies"])
        self.assertEqual(listed["resolved"][0]["text"], "看 https://example.feishu.cn/docx/x")

        # Still more after COMMENT_PAGES pages: stop there and say the list is cut.
        endless = {"items": [card("cx", False, [text("又一条")])], "has_more": True, "page_token": "next"}
        with mock.patch("covey.feishu.docs.subprocess.run", return_value=_proc({"data": endless})) as run:
            capped = docs.list_comments("", "doxcnCmt01")
        self.assertEqual(run.call_count, docs.COMMENT_PAGES)
        self.assertTrue(capped["truncated"])
        self.assertEqual(len(capped["unresolved"]), docs.COMMENT_PAGES)


if __name__ == "__main__":
    unittest.main()
