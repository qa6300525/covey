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
from covey.app.question_display import QuestionDisplay
from covey.cards import answer_card, question_cards
from covey.core import checkpoint, one_min_page
from covey.core.jobs import job_key, upsert_job_record
from covey.core.state import write_json, write_private_text
from covey.core.trace import ToolTrace
from covey.core.trace_store import load_trace, save_trace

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
                "question_message_id": "om_q_9",
                "card_id": "card_q_9",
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
                fake_questions = SimpleNamespace(
                    display=SimpleNamespace(
                        paint_decision_page=lambda _ctx, rec, targets=None: (painted.append((rec, targets)), list(targets or ["standalone"]))[1]
                    )
                )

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
                self.assertEqual(saved["decision_page"]["upload_state"], "done")
                self.assertIn("standalone", saved["decision_page"]["synced_targets"])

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
                    "question_message_id": f"om_{token}",
                    "card_id": f"card_{token}",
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
                fake_q1 = SimpleNamespace(
                    display=SimpleNamespace(
                        paint_decision_page=lambda _ctx, rec, targets=None: (painted1.append((rec, targets)), list(targets or ["standalone"]))[1]
                    )
                )
                with mock.patch("covey.app.one_min_pages.drive_upload", side_effect=RuntimeError("drive boom")):
                    url1 = one_min_pages.upload_decision_page(ctx, fake_artifacts, fake_q1, "fail0001aaaa1111")
                self.assertEqual(url1, "")
                saved1 = json.loads(qpath1.read_text(encoding="utf-8"))
                self.assertFalse(saved1["decision_page"]["uploading"])
                self.assertEqual(saved1["decision_page"]["upload_state"], "failed")
                self.assertEqual(saved1["decision_page"]["url"], "")
                self.assertTrue(Path(saved1["decision_page"]["path"]).is_file())
                self.assertEqual(len(painted1), 1)

                # 2. drive_upload 返回无效非 https 链接 -> uploading 同样置为 False
                qpath2, rec2 = _make_record("fail0002bbbb2222")
                page2 = one_min_pages.ensure_decision_page(ctx, rec2)
                self.assertTrue(page2["uploading"])
                painted2 = []
                fake_q2 = SimpleNamespace(
                    display=SimpleNamespace(
                        paint_decision_page=lambda _ctx, rec, targets=None: (painted2.append((rec, targets)), list(targets or ["standalone"]))[1]
                    )
                )
                with mock.patch(
                    "covey.app.one_min_pages.drive_upload",
                    return_value={"file_token": "tok_bad", "url": "http://insecure.example/x"},
                ):
                    url2 = one_min_pages.upload_decision_page(ctx, fake_artifacts, fake_q2, "fail0002bbbb2222")
                self.assertEqual(url2, "")
                saved2 = json.loads(qpath2.read_text(encoding="utf-8"))
                self.assertFalse(saved2["decision_page"]["uploading"])
                self.assertEqual(saved2["decision_page"]["upload_state"], "failed")
                self.assertEqual(saved2["decision_page"]["url"], "")
                self.assertTrue(Path(saved2["decision_page"]["path"]).is_file())
                self.assertEqual(len(painted2), 1)


class ReviewFixRegressionTests(unittest.TestCase):
    @staticmethod
    def _make_display_env(state: Path):
        write_calls: list[dict] = []
        put_calls: list[dict] = []
        full_repaints: list[dict] = []

        class _FakeMessenger:
            def write_card(self, profile, method, card_id, resource, body, *, sequence, key):
                write_calls.append({
                    "profile": profile,
                    "method": method,
                    "card_id": card_id,
                    "resource": resource,
                    "body": body,
                    "sequence": sequence,
                    "key": key,
                })
                return {"ok": True}

            def put_card(self, profile, card_id, card, *, sequence, key):
                put_calls.append({"card_id": card_id, "card": card, "sequence": sequence, "key": key})
                return {"ok": True}

        voice = SimpleNamespace(safe_key=lambda value: str(value).replace("/", "_"))
        harness = SimpleNamespace(voice=voice, topic_record=lambda _ctx, _chat, _jid: None)
        runtime = SimpleNamespace(log=lambda _msg: None, jobs=SimpleNamespace(lock=mock.MagicMock(), by_id={}))
        questions = SimpleNamespace(paint_question_state=lambda _ctx, rec: full_repaints.append(rec))
        display = QuestionDisplay(harness, runtime=runtime, messenger=_FakeMessenger(), cards=SimpleNamespace(), questions=questions)
        questions.display = display
        artifacts = SimpleNamespace(
            runtime=SimpleNamespace(log=lambda _msg: None),
            in_day_folder=lambda _ctx, put: put("fld_day_race"),
            space_links=lambda _ctx: ["https://tenant.feishu.cn/drive/folder/fld_root"],
        )
        return display, questions, artifacts, write_calls, put_calls, full_repaints

    @staticmethod
    def _seed_question(state: Path, token: str, *, display_pending: bool = True, status: str = "pending") -> tuple[Path, dict]:
        mid = f"om_{token}"
        cid = f"card_{token}"
        qpath = state / "questions" / f"{token}.json"
        rec = {
            "token": token,
            "topic_id": "topic_race",
            "chat_id": "oc_race",
            "job_id": 77,
            "status": status,
            "revision": 1,
            "blocking": True,
            "display_pending": display_pending,
            "origin": "project_ask",
            "question_message_id": mid,
            "card_id": cid,
            "summary": "竞态与草稿保留回归测试",
            "questions": [
                {
                    "id": "choice",
                    "header": "路线",
                    "question": "确认最终方案？",
                    "background": "完整决策背景超过一百二十字，用来验证元素级局部更新不覆盖正在填写的表单。" * 4,
                    "options": [
                        {"label": "方案 A（推荐）", "description": "独立元素局部更新"},
                        {"label": "方案 B", "description": "整卡替换"},
                    ],
                }
            ],
        }
        write_private_text(qpath, json.dumps(rec, ensure_ascii=False))
        browse_path = state / "browse-cards" / f"{mid}.json"
        write_private_text(
            browse_path,
            json.dumps({
                "card_id": cid,
                "topic_id": "topic_race",
                "chat_id": "oc_race",
                "question_token": token,
                "sequence": 1,
            }, ensure_ascii=False),
        )
        return qpath, rec

    def test_p1_4_three_upload_display_orders_converge_without_replacing_form(self):
        with tempfile.TemporaryDirectory(prefix="covey-p1-4-orders-", dir="/tmp") as tmp:
            state = Path(tmp)
            ctx = SimpleNamespace(state_dir=state, profile="test", topic_id="topic_race")
            expected_url = "https://tenant.feishu.cn/file/boxcn_race_ok"

            rendered_contents = []
            with mock.patch.dict(os.environ, {"COVEY_ARTIFACT_UPLOAD": "1"}, clear=False):
                # Order 1: upload finishes BEFORE commit_display
                display, questions, artifacts, writes, puts, repaints = self._make_display_env(state)
                qpath, rec = self._seed_question(state, "order1aaaa000001", display_pending=True)
                one_min_pages.ensure_decision_page(ctx, rec)
                with mock.patch("covey.app.one_min_pages.drive_upload", return_value={"file_token": "f1", "url": expected_url}):
                    self.assertEqual(one_min_pages.upload_decision_page(ctx, artifacts, questions, "order1aaaa000001"), expected_url)
                self.assertEqual(len(writes), 0)  # display_pending=True -> no write yet
                display.commit_display(ctx, qpath, True)
                self.assertEqual(len(writes), 1)
                self.assertEqual(len(puts), 0)
                self.assertEqual(len(repaints), 0)
                self.assertEqual(writes[0]["method"], "PUT")
                self.assertEqual(writes[0]["resource"], f"elements/{question_cards.decision_page_element_id('order1aaaa000001')}")
                self.assertIn(expected_url, json.dumps(writes[0]["body"], ensure_ascii=False))
                rendered_contents.append(json.loads(writes[0]["body"]["element"])["content"])
                # Idempotent on repeated sync / commit_display
                self.assertEqual(one_min_pages.sync_decision_page_display(ctx, questions, "order1aaaa000001"), [])
                self.assertEqual(len(writes), 1)

                # Order 2: commit_display runs DURING upload
                display, questions, artifacts, writes, puts, repaints = self._make_display_env(state)
                qpath, rec = self._seed_question(state, "order2bbbb000002", display_pending=True)
                one_min_pages.ensure_decision_page(ctx, rec)

                def _upload_while_committing(*_args, **_kwargs):
                    mid_disk = json.loads(qpath.read_text(encoding="utf-8"))
                    self.assertEqual(mid_disk["decision_page"]["upload_state"], "uploading")
                    display.commit_display(ctx, qpath, True)
                    self.assertEqual(len(writes), 0)  # still uploading -> not settled yet
                    return {"file_token": "f2", "url": expected_url}

                with mock.patch("covey.app.one_min_pages.drive_upload", side_effect=_upload_while_committing):
                    self.assertEqual(one_min_pages.upload_decision_page(ctx, artifacts, questions, "order2bbbb000002"), expected_url)
                self.assertEqual(len(writes), 1)
                self.assertEqual(len(puts), 0)
                self.assertEqual(len(repaints), 0)
                rendered_contents.append(json.loads(writes[0]["body"]["element"])["content"])

                # Order 3: commit_display finishes BEFORE upload starts
                display, questions, artifacts, writes, puts, repaints = self._make_display_env(state)
                qpath, rec = self._seed_question(state, "order3cccc000003", display_pending=True)
                one_min_pages.ensure_decision_page(ctx, rec)
                display.commit_display(ctx, qpath, True)
                self.assertEqual(len(writes), 0)
                with mock.patch("covey.app.one_min_pages.drive_upload", return_value={"file_token": "f3", "url": expected_url}):
                    self.assertEqual(one_min_pages.upload_decision_page(ctx, artifacts, questions, "order3cccc000003"), expected_url)
                self.assertEqual(len(writes), 1)
                self.assertEqual(len(puts), 0)
                self.assertEqual(len(repaints), 0)
                rendered_contents.append(json.loads(writes[0]["body"]["element"])["content"])

            # All 3 orders converge to identical card element content
            self.assertEqual(rendered_contents[0], rendered_contents[1])
            self.assertEqual(rendered_contents[1], rendered_contents[2])

    def test_p1_4_element_outside_form_draft_preserved_submitted_stale_and_cross_process_dedup(self):
        with tempfile.TemporaryDirectory(prefix="covey-p1-4-edge-", dir="/tmp") as tmp:
            state = Path(tmp)
            ctx = SimpleNamespace(state_dir=state, profile="test", topic_id="topic_race")

            # 1. Decision page element sits OUTSIDE form container and preserves draft inputs.
            qpath_form, rec_form = self._seed_question(state, "form1111aaaa0001", display_pending=False)
            with mock.patch.dict(os.environ, {"COVEY_ARTIFACT_UPLOAD": "1"}, clear=False):
                one_min_pages.ensure_decision_page(ctx, rec_form)
            saved_form = json.loads(qpath_form.read_text(encoding="utf-8"))
            draft_rec = {**saved_form, question_cards.DRAFT: {"answer_0": "自定义草稿", "supplement": "正在输入草稿"}}
            fit = question_cards.question_fit(draft_rec, "T601", "标题")
            body_elements = fit.card["body"]["elements"]
            dp_id = question_cards.decision_page_element_id("form1111aaaa0001")
            top_ids = [el.get("element_id") for el in body_elements if isinstance(el, dict)]
            self.assertIn(dp_id, top_ids)
            forms = [el for el in body_elements if isinstance(el, dict) and el.get("tag") == "form"]
            self.assertEqual(len(forms), 1)
            self.assertNotIn(dp_id, json.dumps(forms[0], ensure_ascii=False))
            self.assertIn("正在输入草稿", json.dumps(forms[0], ensure_ascii=False))

            with mock.patch.dict(os.environ, {"COVEY_ARTIFACT_UPLOAD": "1"}, clear=False):
                # 2. Failure clears uploading state via element PUT (no full card replace).
                display, questions, artifacts, writes, puts, _ = self._make_display_env(state)
                with mock.patch("covey.app.one_min_pages.drive_upload", side_effect=RuntimeError("network down")):
                    self.assertEqual(one_min_pages.upload_decision_page(ctx, artifacts, questions, "form1111aaaa0001"), "")
                self.assertEqual(len(writes), 1)
                self.assertEqual(len(puts), 0)
                self.assertNotIn("正在上传云空间", json.dumps(writes[0]["body"], ensure_ascii=False))

                # 3. Cross-process dedup: active in-flight claim skips duplicate drive_upload.
                display, questions, artifacts, writes, puts, _ = self._make_display_env(state)
                qpath_dup, rec_dup = self._seed_question(state, "dedup222bbbb0002", display_pending=False)
                page_dup = one_min_pages.ensure_decision_page(ctx, rec_dup)
                cur = json.loads(qpath_dup.read_text(encoding="utf-8"))
                cur["decision_page"]["upload_state"] = "uploading"
                cur["decision_page"]["upload_digest"] = page_dup["digest"]
                cur["decision_page"]["upload_started_at"] = 9e12  # fresh in-flight claim
                write_private_text(qpath_dup, json.dumps(cur, ensure_ascii=False))
                with mock.patch("covey.app.one_min_pages.drive_upload") as mock_upload:
                    self.assertEqual(one_min_pages.upload_decision_page(ctx, artifacts, questions, "dedup222bbbb0002"), "")
                    mock_upload.assert_not_called()

                # 4. Already submitted question (both before upload and mid-upload) never updates card.
                display, questions, artifacts, writes, puts, _ = self._make_display_env(state)
                qpath_ans, rec_ans = self._seed_question(state, "answ3333cccc0003", display_pending=False, status="pending")
                one_min_pages.ensure_decision_page(ctx, rec_ans)

                def _answer_mid_upload(*_args, **_kwargs):
                    cur_ans = json.loads(qpath_ans.read_text(encoding="utf-8"))
                    cur_ans["status"] = "answered"
                    write_private_text(qpath_ans, json.dumps(cur_ans, ensure_ascii=False))
                    return {"file_token": "fans", "url": "https://tenant.feishu.cn/file/boxcn_ans"}

                with mock.patch("covey.app.one_min_pages.drive_upload", side_effect=_answer_mid_upload):
                    one_min_pages.upload_decision_page(ctx, artifacts, questions, "answ3333cccc0003")
                self.assertEqual(len(writes), 0)
                self.assertEqual(len(puts), 0)

                # 5. Stale upload result for superseded digest is discarded without updating disk or card.
                display, questions, artifacts, writes, puts, _ = self._make_display_env(state)
                qpath_stale, rec_stale = self._seed_question(state, "stal4444dddd0004", display_pending=False)
                page_v1 = one_min_pages.ensure_decision_page(ctx, rec_stale)
                digest_v1 = page_v1["digest"]

                def _supersede_mid_upload(*_args, **_kwargs):
                    cur_s = json.loads(qpath_stale.read_text(encoding="utf-8"))
                    cur_s["triage"] = {"state": "escalated", "why": "更新后的升级理由", "recommend": "方案 A（推荐）"}
                    write_private_text(qpath_stale, json.dumps(cur_s, ensure_ascii=False))
                    one_min_pages.ensure_decision_page(ctx, cur_s)
                    return {"file_token": "fold", "url": "https://tenant.feishu.cn/file/boxcn_stale_old"}

                with mock.patch("covey.app.one_min_pages.drive_upload", side_effect=_supersede_mid_upload):
                    one_min_pages.upload_decision_page(ctx, artifacts, questions, "stal4444dddd0004", digest_v1)
                after_stale = json.loads(qpath_stale.read_text(encoding="utf-8"))
                self.assertNotEqual(after_stale["decision_page"]["digest"], digest_v1)
                self.assertEqual(after_stale["decision_page"]["url"], "")
                self.assertEqual(len(writes), 0)

    def test_p1_5_answer_card_memory_and_review_page_preserve_each_other_in_both_orders(self):
        with tempfile.TemporaryDirectory(prefix="covey-p1-5-merge-", dir="/tmp") as tmp:
            state = Path(tmp)

            def _seed_single_card(jkey: str):
                write_json(
                    answer_cards.record_path(state, jkey),
                    {
                        "schema_version": 1,
                        "job_key": jkey,
                        "cards": [],
                        "outgoing": {
                            "answer": {
                                "schema": "2.0",
                                "body": {"elements": [{"tag": "markdown", "content": "已完成改动。"}]},
                            }
                        },
                    },
                )

            mem_el = answer_card.memory_element(
                [{"kind": "remembered", "entry_id": "M1", "text": "记住先跑门禁", "scope": "管这个专项"}],
                "topic_1",
                "10",
            )
            mem_el_updated = answer_card.memory_element(
                [{"kind": "undone", "entry_id": "M1", "text": "记住先跑门禁", "scope": "管这个专项"}],
                "topic_1",
                "10",
            )
            review_el = answer_card.review_page_element({"url": "https://tenant.feishu.cn/file/boxcn_rev1", "name": "核对页"})
            review_el_updated = answer_card.review_page_element({"url": "https://tenant.feishu.cn/file/boxcn_rev2", "name": "核对页"})

            # Order A: memory first -> review page second -> memory updated again
            key_a = job_key("om_mem_first", 31)
            _seed_single_card(key_a)
            patched_a = []
            messenger_a = SimpleNamespace(patch_card=lambda _p, mid, card: (patched_a.append((mid, card)), True)[1])
            self.assertEqual(
                answer_cards.put_memory(state, "test", messenger_a, key_a, mem_el, lambda _m: None, answer_message_id="om_ans_a"),
                1,
            )
            self.assertFalse(answer_cards.holds_files(state, key_a))
            self.assertFalse(answer_cards.clicked(state, key_a, "om_ans_a"))
            self.assertEqual(
                answer_cards.put_review_page(state, "test", messenger_a, key_a, review_el, lambda _m: None, answer_message_id="om_ans_a"),
                1,
            )
            ids_after_both = [e.get("element_id") for e in patched_a[-1][1]["body"]["elements"] if isinstance(e, dict)]
            self.assertIn(answer_card.MEMORY_ID, ids_after_both)
            self.assertIn(answer_card.REVIEW_PAGE_ID, ids_after_both)
            self.assertLess(ids_after_both.index(answer_card.REVIEW_PAGE_ID), ids_after_both.index(answer_card.MEMORY_ID))
            self.assertFalse(answer_cards.holds_files(state, key_a))
            # Updating memory again keeps review page intact
            self.assertEqual(
                answer_cards.put_memory(state, "test", messenger_a, key_a, mem_el_updated, lambda _m: None, answer_message_id="om_ans_a"),
                1,
            )
            ids_after_mem2 = [e.get("element_id") for e in patched_a[-1][1]["body"]["elements"] if isinstance(e, dict)]
            self.assertIn(answer_card.REVIEW_PAGE_ID, ids_after_mem2)
            self.assertIn(answer_card.MEMORY_ID, ids_after_mem2)

            # Order B: review page first -> memory second -> review page updated again
            key_b = job_key("om_rev_first", 32)
            _seed_single_card(key_b)
            patched_b = []
            messenger_b = SimpleNamespace(patch_card=lambda _p, mid, card: (patched_b.append((mid, card)), True)[1])
            self.assertEqual(
                answer_cards.put_review_page(state, "test", messenger_b, key_b, review_el, lambda _m: None, answer_message_id="om_ans_b"),
                1,
            )
            self.assertFalse(answer_cards.holds_files(state, key_b))
            self.assertEqual(
                answer_cards.put_memory(state, "test", messenger_b, key_b, mem_el, lambda _m: None, answer_message_id="om_ans_b"),
                1,
            )
            ids_b = [e.get("element_id") for e in patched_b[-1][1]["body"]["elements"] if isinstance(e, dict)]
            self.assertIn(answer_card.REVIEW_PAGE_ID, ids_b)
            self.assertIn(answer_card.MEMORY_ID, ids_b)
            self.assertFalse(answer_cards.holds_files(state, key_b))
            # Updating review page link keeps memory intact
            self.assertEqual(
                answer_cards.put_review_page(state, "test", messenger_b, key_b, review_el_updated, lambda _m: None, answer_message_id="om_ans_b"),
                1,
            )
            dumped_b = json.dumps(patched_b[-1][1], ensure_ascii=False)
            self.assertIn("boxcn_rev2", dumped_b)
            self.assertIn(answer_card.MEMORY_ID, dumped_b)

    def test_p1_6_delivery_trace_extraction_real_tooltrace_underscores_failures_notes_unfinished_and_children(self):
        with tempfile.TemporaryDirectory(prefix="covey-p1-6-trace-", dir="/tmp") as tmp:
            state = Path(tmp)
            jkey = job_key("om_trace_99", 99)
            trace = ToolTrace()
            # 1. Underscored verification command with secret token (passed, exit_code=0)
            trace.apply_normalized({
                "id": "cmd_gate", "name": "bash", "status": "running", "started_at": 100.0,
                "detail": "API_TOKEN=fake_test_secret_123 python3 -B scripts/refinement_gate.py check --diff origin/cmy/main --skip-map-run",
            })
            trace.apply_normalized({
                "id": "cmd_gate", "name": "bash", "status": "done", "started_at": 100.0, "ended_at": 102.4,
                "detail": "API_TOKEN=fake_test_secret_123 python3 -B scripts/refinement_gate.py check --diff origin/cmy/main --skip-map-run",
                "exit_code": 0,
            })
            # 2. Failed verification command (exit_code=1) must NOT be dropped
            trace.apply_normalized({
                "id": "cmd_fail", "name": "bash", "status": "failed", "started_at": 103.0, "ended_at": 105.0,
                "detail": "python3 -B scripts/test_map.py run --why check_one_min",
                "exit_code": 1,
            })
            # 3. Progress note mentioning test commands must NOT be extracted as executed command
            trace.note("note_1", "准备执行 python3 -B scripts/refinement_gate.py 和 pytest -q")
            # 4. Non-command tool mentioning pytest must NOT be extracted
            trace.apply_normalized({
                "id": "edit_1", "name": "edit", "status": "done", "started_at": 105.5, "ended_at": 106.0,
                "detail": "tests/pytest_helper.py",
                "exit_code": 0,
            })
            # 5. Unfinished command (still running, no ended) -> must be 未确认（未结束）
            trace.apply_normalized({
                "id": "cmd_running", "name": "bash", "status": "running", "started_at": 106.0,
                "detail": "python3 -B -m unittest tests/test_one_min_pages.py",
            })
            # 6. Ended command with missing exit_code -> must be 未确认（缺退出码）
            trace.apply_normalized({
                "id": "cmd_no_code", "name": "bash", "status": "done", "started_at": 107.0, "ended_at": 108.0,
                "detail": "node --test web/client/test.mjs",
            })
            # 7. Subtask verification command under children
            sub_trace = ToolTrace()
            sub_trace.apply_normalized({
                "id": "sub_cmd_1", "name": "bash", "status": "done", "started_at": 109.0, "ended_at": 110.0,
                "detail": "python3 -B scripts/code_map.py --check",
                "exit_code": 0,
            })
            trace.children["sub_worker_1"] = sub_trace

            save_trace(state, jkey, trace.snapshot())
            loaded = load_trace(state, {"key": jkey})
            self.assertIsNotNone(loaded)
            cmds = one_min_page.extract_trace_verifications(loaded)
            by_sub = {c["command"]: c for c in cmds}

            # Underscored commands unescaped, secret still redacted
            gate_cmd = next((c for c in cmds if "refinement_gate.py" in c["command"]), None)
            self.assertIsNotNone(gate_cmd)
            self.assertNotIn("\\_", gate_cmd["command"])
            self.assertNotIn("fake_test_secret_123", gate_cmd["command"])
            self.assertIn("[已隐藏]", gate_cmd["command"])
            self.assertEqual(gate_cmd["verdict"], "passed")
            self.assertEqual(gate_cmd["status_label"], "通过（退出码 0）")

            # Failed command retained and marked 未通过
            fail_cmd = next((c for c in cmds if "test_map.py" in c["command"]), None)
            self.assertIsNotNone(fail_cmd)
            self.assertEqual(fail_cmd["exit_code"], 1)
            self.assertEqual(fail_cmd["verdict"], "failed")
            self.assertEqual(fail_cmd["status_label"], "未通过（退出码 1）")

            # Progress note excluded
            self.assertFalse(any("准备执行" in c["command"] for c in cmds))

            # Unfinished command marked 未确认（未结束）
            run_cmd = next((c for c in cmds if "test_one_min_pages.py" in c["command"]), None)
            self.assertIsNotNone(run_cmd)
            self.assertEqual(run_cmd["verdict"], "unconfirmed")
            self.assertEqual(run_cmd["status_label"], "未确认（未结束）")

            # Missing exit_code marked 未确认（缺退出码）
            nocode_cmd = by_sub.get("node --test web/client/test.mjs")
            self.assertIsNotNone(nocode_cmd)
            self.assertEqual(nocode_cmd["verdict"], "unconfirmed")
            self.assertEqual(nocode_cmd["status_label"], "未确认（缺退出码）")

            # Subtask child command extracted
            sub_cmd = by_sub.get("python3 -B scripts/code_map.py --check")
            self.assertIsNotNone(sub_cmd)
            self.assertEqual(sub_cmd["verdict"], "passed")

            # Rendered delivery HTML reflects failed/unconfirmed pills and never says "已执行"
            brief = one_min_page.build_delivery_brief(
                {"key": "m#99", "job_id": 99, "status": "done"},
                {"delivery": {"commit": "cd38c65ce8b15677419e100e28edda172b7811bf"}},
                trace_data=loaded,
            )
            html_out = one_min_page.render_delivery_page(brief)
            self.assertIn("通过（退出码 0）", html_out)
            self.assertIn("未通过（退出码 1）", html_out)
            self.assertIn("未确认（未结束）", html_out)
            self.assertIn("未确认（缺退出码）", html_out)
            self.assertIn("pill-err", html_out)
            self.assertNotIn(">已执行<", html_out)

    def test_p1_7_multi_question_duplicate_options_do_not_cross_bind_recommendations(self):
        # Case 1: ambiguous card-wide triage.recommend matches option name in both Q1 and Q2
        record = {
            "token": "multi00112233445",
            "status": "pending",
            "origin": "project_ask",
            "triage": {
                "state": "escalated",
                "by": "lead",
                "why": "两项界面改动待确认",
                "recommend": "保留",
                "if_not": "全改需补客户端实测",
            },
            "questions": [
                {
                    "id": "q_color",
                    "header": "配色",
                    "question": "卡片配色怎么定？",
                    "options": [
                        {"label": "保留", "description": "维持现有浅灰底色"},
                        {"label": "高对比", "description": "加深分隔线"},
                    ],
                },
                {
                    "id": "q_layout",
                    "header": "布局",
                    "question": "问题区布局怎么定？",
                    "options": [
                        {"label": "保留", "description": "维持原单栏"},
                        {"label": "紧凑卡片（推荐）", "description": "首屏信息更集中"},
                    ],
                },
            ],
        }
        brief = one_min_page.build_decision_brief(record)
        q_color, q_layout = brief["questions"]
        self.assertFalse(q_color["options"][0]["recommended"])
        self.assertFalse(q_color["options"][1]["recommended"])
        self.assertFalse(q_layout["options"][0]["recommended"])
        self.assertTrue(q_layout["options"][1]["recommended"])
        rec_labels = [(r["question_id"], r["label"]) for r in brief["recommendations"]]
        self.assertIn(("", "保留"), rec_labels)
        self.assertIn(("q_layout", "紧凑卡片（推荐）"), rec_labels)

        # Case 2: both questions independently mark same-named option as （推荐） -> keep both
        record_both = {
            "token": "multi00223344556",
            "status": "pending",
            "origin": "project_ask",
            "questions": [
                {
                    "id": "q1",
                    "header": "配色",
                    "question": "配色是否保留？",
                    "cost": "改配色需重测暗黑模式",
                    "options": [
                        {"label": "保留（推荐）", "description": "配色稳定"},
                        {"label": "重做", "description": "工作量大"},
                    ],
                },
                {
                    "id": "q2",
                    "header": "间距",
                    "question": "间距是否保留？",
                    "cost": "改间距会影响窄屏折行",
                    "options": [
                        {"label": "保留（推荐）", "description": "间距合适"},
                        {"label": "收紧", "description": "信息偏密"},
                    ],
                },
            ],
        }
        brief_both = one_min_page.build_decision_brief(record_both)
        self.assertTrue(brief_both["questions"][0]["options"][0]["recommended"])
        self.assertTrue(brief_both["questions"][1]["options"][0]["recommended"])
        self.assertEqual(len(brief_both["recommendations"]), 2)
        self.assertEqual({r["question_id"] for r in brief_both["recommendations"]}, {"q1", "q2"})

        # Case 3: unique triage.recommend still binds to that single question's option
        record_unique = {**record, "triage": {**record["triage"], "recommend": "高对比"}}
        brief_unique = one_min_page.build_decision_brief(record_unique)
        self.assertTrue(brief_unique["questions"][0]["options"][1]["recommended"])
        self.assertFalse(brief_unique["questions"][1]["options"][0]["recommended"])

    def test_delivery_page_narrow_viewport_css_wraps_long_commit_hashes(self):
        long_commit = "cd38c65ce8b15677419e100e28edda172b7811bf"
        brief = one_min_page.build_delivery_brief(
            {"key": "m#101", "job_id": 101, "status": "done"},
            {"delivery": {"commit": long_commit, "verified": "ok"}},
        )
        html_out = one_min_page.render_delivery_page(brief)
        self.assertIn(long_commit, html_out)
        self.assertIn(".lead { margin: 0; font-size: 14px; color: var(--read); overflow-wrap: anywhere; word-break: break-word; }", html_out)


if __name__ == "__main__":
    unittest.main()
