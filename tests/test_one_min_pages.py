"""Tests for the zero-dependency 1-minute decision background and delivery review HTML pages."""
from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import answer_cards, artifact_policy, one_min_pages, web_pairing, web_turns
from covey.app.artifacts import Artifacts
from covey.cards import answer_card, question_cards
from covey.core import checkpoint, one_min_page
from covey.core.jobs import job_key, upsert_job_record
from covey.core.state import write_json, write_private_text

# Valid 1x1 transparent PNG bytes.
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2dIAAAAASUVORK5CYII="
)


class DecisionPageCoreTests(unittest.TestCase):
    def test_simple_short_question_does_not_trigger_decision_page(self):
        record = {
            "token": "a1b2c3d4e5f60708",
            "status": "pending",
            "blocking": True,
            "questions": [
                {
                    "id": "q1",
                    "header": "确认",
                    "question": "是否继续执行？",
                    "context": "简短确认。",
                    "options": [
                        {"label": "继续", "description": "照常执行"},
                        {"label": "暂停", "description": "先停下"},
                    ],
                }
            ],
        }
        self.assertFalse(one_min_page.should_build_decision_page(record))

    def test_long_context_project_ask_and_escalated_trigger_and_escape_xss(self):
        long_ctx = "这是一段超过一百二十字的完整决策背景，用来确认单文件静态页不再被飞书问题卡的 120 字上限硬截断。" * 4
        record = {
            "token": "1122334455667788",
            "job_id": 42,
            "topic_id": "topic_abc",
            "status": "pending",
            "blocking": True,
            "origin": "project_ask",
            "summary": "整体推进遇到了架构二选一，需要拍板。<script>alert('xss')</script>",
            "triage": {
                "state": "escalated",
                "by": "lead",
                "why": "涉及对外接口与数据契约变更，必须主人拍板",
                "context": "已实测两种方案的延迟与兼容代价",
                "recommend": "方案 A：复用现有异步上传链路（推荐）",
                "if_not": "选方案 B 需新增后台进程并打破反熵增门禁",
            },
            "questions": [
                {
                    "id": "route",
                    "header": "发布链路",
                    "question": "静态页应如何发布到飞书与网页工作台？",
                    "context": long_ctx,
                    "background": "主干已有 artifact-drive 异步上传和网页沙箱预览抽屉。",
                    "evidence": "实测 web_local_ops 支持 600 KB 内直出 HTML 沙箱渲染，零新增线程。",
                    "cost": "若另起 HTTP 服务将触发 Gate 1 拦截并增加运维成本。",
                    "options": [
                        {
                            "label": "方案 A：复用现有异步上传链路（推荐）",
                            "description": "零新增常驻线程，飞书走云空间链接，网页走本地沙箱抽屉直览。",
                        },
                        {
                            "label": "方案 B：新增本地 HTTP 静态服务",
                            "description": "需引入常驻监听端口与鉴权，违反反熵增硬门禁。",
                        },
                    ],
                }
            ],
        }
        self.assertTrue(one_min_page.should_build_decision_page(record))
        brief = one_min_page.build_decision_brief(
            record,
            topic_label="T601",
            topic_title="两用1分钟静态页",
            project_name="炼化专项",
            source_topics=({"label": "T344", "title": "0期门禁"},),
            turn_excerpt="本轮已完成三路调研，准备拍板。",
        )
        html_out = one_min_page.render_decision_page(brief)

        # Zero external CDN/scripts and strict XSS escaping.
        self.assertNotIn("<script>alert('xss')</script>", html_out)
        self.assertIn("&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;", html_out)
        self.assertNotIn("http://cdn", html_out.lower())
        self.assertNotIn("https://cdn", html_out.lower())
        self.assertNotIn("<script", html_out.lower())

        # Full >120 char context preserved along with all 4 sections.
        self.assertIn(long_ctx, html_out)
        self.assertIn("现状与已查事实 / 证据", html_out)
        self.assertIn("为什么卡在这里", html_out)
        self.assertIn("各选项真实影响与不选推荐的代价", html_out)
        self.assertIn("推荐选项与理由", html_out)
        self.assertIn("方案 A：复用现有异步上传链路（推荐）", html_out)
        self.assertIn("选方案 B 需新增后台进程并打破反熵增门禁", html_out)
        self.assertIn("T344 · 0期门禁", html_out)

    def test_decision_page_card_element_is_opt_in_and_compact(self):
        base_record = {
            "token": "abcdef0123456789",
            "topic_id": "topic_1",
            "chat_id": "oc_1",
            "job_id": 7,
            "status": "pending",
            "blocking": True,
            "questions": [
                {
                    "id": "q1",
                    "header": "路线",
                    "question": "选哪一条？",
                    "options": [{"label": "A", "description": "快"}, {"label": "B", "description": "稳"}],
                }
            ],
        }
        self.assertIsNone(question_cards.decision_page_element(base_record))
        card_without = question_cards.question_card(base_record, "T12", "标题")
        self.assertNotIn("1 分钟决策背景页", json.dumps(card_without, ensure_ascii=False))

        with_url = {
            **base_record,
            "decision_page": {
                "kind": "decision",
                "name": "1分钟决策背景-T12.html",
                "path": "/tmp/decision.html",
                "url": "https://example.feishu.cn/file/boxcn123",
                "web_url": "https://covey.example.com/topic/topic_1",
            },
        }
        fit = question_cards.question_fit(with_url, "T12", "标题")
        self.assertTrue(fit.whole)
        self.assertTrue(question_cards.within(fit.card))
        dumped = json.dumps(fit.card, ensure_ascii=False)
        self.assertIn("1 分钟决策背景页", dumped)
        self.assertIn("https://example.feishu.cn/file/boxcn123", dumped)


class DeliveryPageCoreTests(unittest.TestCase):
    def test_pure_chat_and_small_doc_edits_do_not_trigger_delivery_page(self):
        chat_record = {"key": "m1#1", "job_id": 1, "status": "done"}
        self.assertEqual(one_min_page.is_substantive_delivery(chat_record, {}), (False, ""))

        small_doc_diff = {
            "files": [{"path": "docs/notes.md", "status": "M", "additions": 5, "deletions": 2}]
        }
        self.assertEqual(one_min_page.is_substantive_delivery(chat_record, {}, diff_data=small_doc_diff), (False, ""))

        small_doc_with_commit = {
            "delivery": {"commit": "abc1234", "verified": ""}
        }
        self.assertEqual(
            one_min_page.is_substantive_delivery(chat_record, small_doc_with_commit, diff_data=small_doc_diff),
            (False, ""),
        )

    def test_code_and_ui_deliveries_render_files_trace_commands_and_before_after_screenshots(self):
        with tempfile.TemporaryDirectory(prefix="covey-one-min-delivery-") as tmp:
            root = Path(tmp)
            before_img = root / "before_card.png"
            after_img = root / "after_card.png"
            before_img.write_bytes(_TINY_PNG)
            after_img.write_bytes(_TINY_PNG)

            record = {
                "key": "m2#15",
                "job_id": 15,
                "status": "done",
                "final_text": "已完成问题卡背景页与核对页接入。",
                "updated_at": 1735360000,
            }
            cp = {
                "phase": "接入两用 1 分钟静态页",
                "completed": ["新增零依赖单文件 HTML 引擎", "同步飞书卡片与网页工作台契约"],
                "delivery": {
                    "commit": "deadbeef1234",
                    "deployed": "",
                    "verified": "unittest 12/12 通过；refinement_gate PASSED",
                },
                "acceptance": {
                    "what": "问题卡与回答卡新增 1 分钟静态页直达入口",
                    "where": "javascript:alert(1)",
                    "how": "在复杂问题卡与代码交付回答卡点击入口查看单文件静态页",
                },
                "criteria": [
                    {"item": "零新增常驻线程", "state": "满足", "evidence": "Gate 1 全绿"},
                    {"item": "默认提示词不增", "state": "满足", "evidence": "50229 B 不变"},
                ],
            }
            diff_data = {
                "files": [
                    {"path": "covey/core/one_min_page.py", "status": "A", "additions": 220, "deletions": 0},
                    {"path": "covey/cards/question_cards.py", "status": "M", "additions": 18, "deletions": 2},
                ],
                "summary": {"file_count": 2, "hidden_file_count": 0},
            }
            trace_data = {
                "steps": {
                    "s1": {
                        "command": "python3 -B scripts/refinement_gate.py check --diff origin/cmy/main --skip-map-run",
                        "status": "done",
                        "exit_code": 0,
                        "duration": 2.4,
                        "output": "Refinement gate PASSED.",
                    },
                    "s2": {
                        "command": "ls -la",
                        "status": "done",
                        "exit_code": 0,
                    },
                }
            }
            images = [
                {"path": str(before_img), "note": "改前：卡片背景被截断"},
                {"path": str(after_img), "note": "改后：展示 1 分钟背景页入口"},
            ]
            should, category = one_min_page.is_substantive_delivery(record, cp, diff_data=diff_data, images=images)
            self.assertTrue(should)
            self.assertEqual(category, "ui")

            brief = one_min_page.build_delivery_brief(
                record,
                cp,
                topic_label="T601",
                topic_title="1期线B：两用1分钟静态页",
                project_name="炼化专项",
                diff_data=diff_data,
                diff_excerpt="--- a/x\n+++ b/x\n+hello <script>bad()</script>",
                trace_data=trace_data,
                images=images,
                category=category,
            )
            html_out = one_min_page.render_delivery_page(brief)

            # Sections & factual content.
            self.assertIn("改动要点与涉及文件", html_out)
            self.assertIn("真实验证命令与结果回执", html_out)
            self.assertIn("界面改前 / 改后截图", html_out)
            self.assertIn("covey/core/one_min_page.py", html_out)
            self.assertIn("+220", html_out)
            self.assertIn("refinement_gate.py check", html_out)
            self.assertNotIn("ls -la", html_out)
            self.assertIn("data:image/png;base64,", html_out)
            self.assertIn("改前 / 改后对比 #1", html_out)
            # Dangerous URL scheme rejected from href, raw script escaped.
            self.assertNotIn('href="javascript:alert(1)"', html_out)
            self.assertNotIn("<script>bad()</script>", html_out)


class AppAndWebIntegrationTests(unittest.TestCase):
    def test_decision_page_prepare_upload_and_web_pairing_sync(self):
        with tempfile.TemporaryDirectory(prefix="covey-one-min-app-", dir="/tmp") as tmp:
            state = Path(tmp)
            token = "fedcba9876543210"
            qpath = state / "questions" / f"{token}.json"
            record = {
                "token": token,
                "topic_id": "topic_9",
                "chat_id": "oc_9",
                "job_id": 9,
                "status": "pending",
                "revision": 1,
                "blocking": True,
                "origin": "project_ask",
                "summary": "需要决定 1 期线 B 的静态页入口位置。",
                "questions": [
                    {
                        "id": "entry",
                        "header": "入口形态",
                        "question": "问题卡上如何呈现背景页？",
                        "background": "背景超过 120 字时在卡片内会被截断。" * 6,
                        "evidence": "CardKit 支持 notation Markdown 链接与网页工作台沙箱抽屉。",
                        "cost": "不放链接会导致手机端来回翻历史消息。",
                        "options": [
                            {"label": "卡内一行入口（推荐）", "description": "清爽不刷屏，点开看全貌"},
                            {"label": "卡内展开全文", "description": "卡片太长影响首屏"},
                        ],
                    }
                ],
            }
            write_private_text(qpath, json.dumps(record, ensure_ascii=False))
            ctx = SimpleNamespace(state_dir=state, profile="test", topic_id="topic_9")

            with mock.patch.dict(os.environ, {"COVEY_ARTIFACT_UPLOAD": "1"}, clear=False):
                page = one_min_pages.ensure_decision_page(ctx, record)
                self.assertIsNotNone(page)
                self.assertTrue(Path(page["path"]).is_file())
                self.assertIn("decision-fedcba9876543210.html", page["path"])

                # Web pairing exposes decision_page with safe /tmp path.
                web_q = web_pairing.question_body(record, "topic_9", 1)
                self.assertIn("decision_page", web_q)
                self.assertEqual(web_q["decision_page"]["path"], str(Path(page["path"]).resolve()))
                self.assertEqual(web_q["decision_page"]["kind"], "decision")

                # Async upload helper updates record URL and repaints pending card.
                fake_artifacts = SimpleNamespace(
                    runtime=SimpleNamespace(log=lambda msg: None),
                    in_day_folder=lambda _ctx, put: put("fld_day_1"),
                    space_links=lambda _ctx: ["https://tenant.feishu.cn/drive/folder/fld_root"],
                )
                painted = []
                fake_questions = SimpleNamespace(paint_question_state=lambda _ctx, rec: painted.append(rec))

                with mock.patch(
                    "covey.app.one_min_pages.drive_upload",
                    return_value={"file_token": "boxcn999", "url": "https://tenant.feishu.cn/file/boxcn999"},
                ):
                    url = one_min_pages.upload_decision_page(ctx, fake_artifacts, fake_questions, token)

                self.assertEqual(url, "https://tenant.feishu.cn/file/boxcn999")
                self.assertEqual(len(painted), 1)
                saved = json.loads(qpath.read_text())
                self.assertEqual(saved["decision_page"]["url"], "https://tenant.feishu.cn/file/boxcn999")
                self.assertFalse(saved["decision_page"]["uploading"])

                web_q_after = web_pairing.question_body(saved, "topic_9", 1)
                self.assertEqual(web_q_after["decision_page"]["link"], "https://tenant.feishu.cn/file/boxcn999")

                # Escalation update changes digest and regenerates HTML with triage guidance.
                saved["triage"] = {
                    "state": "escalated",
                    "by": "lead",
                    "why": "超出负责人权限，需主人拍板",
                    "recommend": "卡内一行入口（推荐）",
                    "if_not": "展开全文会拉长卡片",
                }
                page2 = one_min_pages.ensure_decision_page(ctx, saved)
                self.assertIsNotNone(page2)
                self.assertNotEqual(page2["digest"], page["digest"])
                html2 = Path(page2["path"]).read_text(encoding="utf-8")
                self.assertIn("超出负责人权限，需主人拍板", html2)
                self.assertIn("展开全文会拉长卡片", html2)

    def test_delivery_page_async_artifact_and_answer_card_patch_and_web_turns(self):
        with tempfile.TemporaryDirectory(prefix="covey-one-min-deliv-", dir="/tmp") as tmp:
            state = Path(tmp)
            cp_dir = state / "checkpoints"
            cp_dir.mkdir(parents=True)
            cp_path = cp_dir / "turn-22.json"
            diff_path = state / "diffs" / "job-22.json"
            write_json(
                cp_path,
                {
                    "phase": "落地交付核对页",
                    "completed": ["实现 delivery page 并补测试"],
                    "delivery": {"commit": "aabbccd", "verified": "unittest OK"},
                },
            )
            write_json(
                diff_path,
                {
                    "files": [
                        {"path": "covey/core/one_min_page.py", "status": "A", "additions": 100, "deletions": 0}
                    ],
                    "summary": {"file_count": 1, "hidden_file_count": 0},
                },
            )
            jkey = job_key("om_msg_22", 22)
            record = {
                "key": jkey,
                "message_id": "om_msg_22",
                "job_id": 22,
                "topic_id": "topic_22",
                "chat_id": "oc_22",
                "workdir": tmp,
                "status": "done",
                "checkpoint_path": str(cp_path),
                "diff_json_path": str(diff_path),
                "answer_message_id": "om_ans_22",
                "final_text": "已落地交付核对页。",
            }
            upsert_job_record(state, jkey, **{k: v for k, v in record.items() if k != "key"})

            # Seed saved outgoing answer card (no explicit artifacts panel).
            ans_card_path = answer_cards.record_path(state, jkey)
            write_json(
                ans_card_path,
                {
                    "schema_version": 1,
                    "job_key": jkey,
                    "cards": [],
                    "outgoing": {
                        "answer": {
                            "schema": "2.0",
                            "body": {"elements": [{"tag": "markdown", "content": "已落地交付核对页。"}]},
                        }
                    },
                },
            )

            patched = []
            fake_messenger = SimpleNamespace(patch_card=lambda profile, mid, card: (patched.append((mid, card)), True)[1])
            fake_voice = SimpleNamespace(safe_key=lambda k: k.replace("#", "-"))
            fake_harness = SimpleNamespace(voice=fake_voice)
            fake_runtime = SimpleNamespace(log=lambda msg: None, owner_open_id="ou_1")
            artifacts = Artifacts(fake_harness, runtime=fake_runtime, messenger=fake_messenger, cards=SimpleNamespace())
            ctx = SimpleNamespace(state_dir=state, profile="test", topic_id="topic_22")
            job = SimpleNamespace(message_id="om_msg_22", job_id=22, artifact_controls_attached=False, progress=None)

            with mock.patch.dict(os.environ, {"COVEY_ARTIFACT_UPLOAD": "0"}, clear=False):
                artifacts.publish_delivery_page_only(ctx, job, record)

            # HTML file generated under checkpoint artifacts/ (exempt from .local-state denylist).
            self.assertTrue(record.get("delivery_page_path"))
            out_file = Path(record["delivery_page_path"])
            self.assertTrue(out_file.is_file())
            self.assertIn(str(out_file), checkpoint.artifact_paths(record))
            self.assertFalse(artifact_policy.config_path(record, str(out_file)))

            # Answer card asynchronously patched with REVIEW_PAGE_ID without blocking main reply.
            self.assertEqual(len(patched), 1)
            mid, built_card = patched[0]
            self.assertEqual(mid, "om_ans_22")
            elem_ids = [e.get("element_id") for e in built_card["body"]["elements"] if isinstance(e, dict)]
            self.assertIn(answer_card.REVIEW_PAGE_ID, elem_ids)

            # web_turns exposes both review_page and artifacts entry with safe local path.
            rp = web_turns.review_page_of(state, record)
            self.assertIsNotNone(rp)
            self.assertEqual(rp["kind"], "delivery")
            self.assertEqual(rp["path"], str(out_file.resolve()))
            arts = web_turns.artifacts_of(state, record)
            self.assertTrue(any(a.get("path") == str(out_file.resolve()) for a in arts))

    def test_upload_decision_page_clears_uploading_on_exception_and_invalid_url(self):
        with tempfile.TemporaryDirectory(prefix="covey-one-min-fail-", dir="/tmp") as tmp:
            state = Path(tmp)
            ctx = SimpleNamespace(state_dir=state, profile="test", topic_id="topic_fail")
            fake_artifacts = SimpleNamespace(
                runtime=SimpleNamespace(log=lambda msg: None),
                in_day_folder=lambda _ctx, put: put("fld_day_1"),
                space_links=lambda _ctx: ["https://tenant.feishu.cn/drive/folder/fld_root"],
            )

            def _make_record(token: str) -> tuple[Path, dict]:
                qpath = state / "questions" / f"{token}.json"
                rec = {
                    "token": token,
                    "topic_id": "topic_fail",
                    "chat_id": "oc_fail",
                    "job_id": 11,
                    "status": "pending",
                    "revision": 1,
                    "blocking": True,
                    "origin": "project_ask",
                    "summary": "上传失败清理测试",
                    "questions": [{
                        "id": "q1",
                        "header": "测试",
                        "question": "确认上传失败后不会卡在上传中？",
                        "options": [{"label": "确认（推荐）"}, {"label": "取消"}],
                    }],
                }
                write_private_text(qpath, json.dumps(rec, ensure_ascii=False))
                return qpath, rec

            with mock.patch.dict(os.environ, {"COVEY_ARTIFACT_UPLOAD": "1"}, clear=False):
                # 1. drive_upload 抛异常 -> uploading 置为 False，保留本地路径与 web 预览
                qpath1, rec1 = _make_record("fail0001aaaa1111")
                page1 = one_min_pages.ensure_decision_page(ctx, rec1)
                self.assertTrue(page1["uploading"])
                painted1 = []
                fake_q1 = SimpleNamespace(paint_question_state=lambda _ctx, rec: painted1.append(rec))
                with mock.patch("covey.app.one_min_pages.drive_upload", side_effect=RuntimeError("drive boom")):
                    url1 = one_min_pages.upload_decision_page(ctx, fake_artifacts, fake_q1, "fail0001aaaa1111")
                self.assertEqual(url1, "")
                saved1 = json.loads(qpath1.read_text(encoding="utf-8"))
                self.assertFalse(saved1["decision_page"]["uploading"])
                self.assertEqual(saved1["decision_page"]["url"], "")
                self.assertTrue(Path(saved1["decision_page"]["path"]).is_file())
                self.assertEqual(len(painted1), 1)

                # 2. drive_upload 返回无效非 https 链接 -> uploading 同样置为 False
                qpath2, rec2 = _make_record("fail0002bbbb2222")
                page2 = one_min_pages.ensure_decision_page(ctx, rec2)
                self.assertTrue(page2["uploading"])
                painted2 = []
                fake_q2 = SimpleNamespace(paint_question_state=lambda _ctx, rec: painted2.append(rec))
                with mock.patch(
                    "covey.app.one_min_pages.drive_upload",
                    return_value={"file_token": "tok_bad", "url": "http://insecure.example/x"},
                ):
                    url2 = one_min_pages.upload_decision_page(ctx, fake_artifacts, fake_q2, "fail0002bbbb2222")
                self.assertEqual(url2, "")
                saved2 = json.loads(qpath2.read_text(encoding="utf-8"))
                self.assertFalse(saved2["decision_page"]["uploading"])
                self.assertEqual(saved2["decision_page"]["url"], "")
                self.assertTrue(Path(saved2["decision_page"]["path"]).is_file())
                self.assertEqual(len(painted2), 1)


if __name__ == "__main__":
    unittest.main()
