"""Regression tests for multi-hop lossless relay, butler routing visibility, triage pass-through/visibility,
woken-turn stall surfacing, external-topic watch wake-ups, and open-checklist stall guards."""
from __future__ import annotations

import dataclasses
import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support import enter_context, make_job
from support.records import write_job, write_topic
from test_project_lead import CHAT, LEAD, NOW, PID, Case, ToolsCase
from test_project_triage import CHOICE, Held

from covey.app.butler import butler as butler_session
from covey.app.butler import butler_asks, butler_handoff, butler_projects, butler_search, butler_tools, butler_topics, relay_targets
from covey.app.butler.butler_env import ButlerEnv
from covey.app.project import project_lead, project_loop, projects as projects_app, triage as triage_flow
from covey.core import (board_read, butler, butler_opened, butler_requests,
                        projects, revisits as revisit_records, topic_first, triage, turn_source)
from covey.core.attachments import ATTACHMENTS_HEADER, ListedAttachment, attachment_dicts, attachments_from_dicts
from covey.core.deliveries import delivery_path, save_delivery
from covey.core.jobs import job_key
from covey.core.state import read_object, write_json
from covey.core.topics import remember_topic_message

THREAD = "b" * 32
EXT_TOPIC = "e" * 32
OTHER_PID = "998877665544"
OTHER_LEAD = projects.lead_topic_id(CHAT, OTHER_PID)


class MultiHopRelayHardeningTest(ToolsCase):
    def setUp(self):
        super().setUp()
        self.at = time.time() - 60
        enter_context(self, mock.patch.dict(os.environ, {topic_first.SWITCH: "1"}))

    def lead_turn(self, message_id, *, key="lead-job", prompt="原始指令", user_text="原始指令", **fields):
        import datetime as _dt

        raw_at = fields.pop("created_at", self.at)
        created_at = (_dt.datetime.fromtimestamp(raw_at, tz=_dt.timezone.utc).isoformat()
                      if isinstance(raw_at, (int, float)) else raw_at)
        write_job(self.state, key, message_id=message_id, topic_id=LEAD, chat_id=CHAT, job_id=10,
                  user_text=user_text, prompt_text=prompt, created_at=created_at, **fields)

    def test_quoted_parts_preserves_attached_materials_across_lead_steer(self):
        owner = butler_handoff.Asked(
            message_id="om_top",
            said=(("请按这段改", self.at),),
            full=("请按这段改\n\n回复上下文：\n- parent_id: `om_ref`\n- 被回复消息：必须保留全部字段",),
        )
        steered = butler_projects.lead_prompt("迁移账单", "按用户要求改字段", owner)
        self.assertIn(butler_handoff.MATERIAL_HEAD, steered)
        words, full = butler_handoff.quoted_parts(steered)
        self.assertEqual(words, "请按这段改")
        self.assertIn("被回复消息：必须保留全部字段", full)
        self.assertEqual(butler_handoff.quoted_words(steered), "请按这段改")

        self.lead_turn("om_owner_lead", prompt="先看架构", user_text="先看架构")
        remember_topic_message(self.state, LEAD, CHAT, "om_owner_lead")
        save_delivery(delivery_path(self.state, LEAD, "main-steer-1"),
                      {"status": "sent", "text": steered, "topic_id": LEAD, "chat_id": CHAT, "job_id": 10,
                       "job_key": "lead-job", "mid": "main-steer-1", "saved_at": self.at + 10})
        heard = butler_topics.lead_heard(self.state, "lead-job")
        self.assertIn("请按这段改", heard.words)
        self.assertIn("被回复消息：必须保留全部字段", heard.model_words)

    def test_lead_prompt_keeps_quoted_context_when_owner_sent_attachment_only(self):
        owner = butler_handoff.Asked(
            message_id="om_img_only",
            said=(("", self.at),),
            full=("回复上下文：\n- 被回复消息：这是需要核对的账单",),
        )
        prompt = butler_projects.lead_prompt("迁移账单", "核对截图", owner)
        self.assertIn("被回复消息：这是需要核对的账单", prompt)

    def test_wake_up_turn_carries_mid_wake_steer_and_falls_back_to_latest_directive(self):
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_dir1", said=(("保留旧接口兼容", self.at - 30),),
                                 full=("保留旧接口兼容",)),
            "main-r1", steer=False,
        )
        self.lead_turn(f"lead-{PID}-2", prompt="[Bridge 唤醒] 收件箱有新回执", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE))
        fallback = butler_topics.lead_heard(self.state, "lead-job")
        self.assertEqual(fallback.words, "保留旧接口兼容")

        save_delivery(delivery_path(self.state, LEAD, "om_mid_steer"),
                      {"status": "sent", "text": "改一下：还要补单测", "topic_id": LEAD, "chat_id": CHAT, "job_id": 10,
                       "job_key": "lead-job", "mid": "om_mid_steer", "saved_at": self.at + 15})
        steered = butler_topics.lead_heard(self.state, "lead-job")
        self.assertEqual(steered.words, "改一下：还要补单测")

    def test_wake_up_dispatch_skips_saved_attachments_when_omitted_and_honors_explicit(self):
        media = self.state / "topics" / butler.butler_topic_id(CHAT) / "incoming_media"
        media.mkdir(parents=True)
        shot = media / "om_dir1-1.png"
        shot.write_bytes(b"\x89PNG fake")
        saved = [ListedAttachment("image", "shot.png", str(shot))]
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_dir1", said=(("看这张图修", self.at - 20),), full=("看这张图修",)),
            "main-r1", steer=False, items=saved,
        )
        self.lead_turn(f"lead-{PID}-2", prompt="[Bridge 唤醒] 收件箱有新回执", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE))
        # Omitted attachments on a pure wake-up must NOT implicitly pull historical saved attachments.
        answer_default = self.tool("project_topic_start", request_id="wake-img-default", title="纯文本巡检",
                                   prompt="巡检当前进度", workspace="project", why="复盘状态")
        self.assertTrue(answer_default["ok"], answer_default)
        job_default = self.job("wake-img-default")
        self.assertNotIn(str(shot), job_default.prompt_text)
        self.assertNotIn("收到的附件", job_default.prompt_text)
        self.assertEqual(job_default.handoff.get("attachments"), [])

        # Explicit attachments=["all"] on a pure wake-up still honors the lead's opt-in to saved attachments.
        answer = self.tool("project_topic_start", request_id="wake-img-1", title="照图修复", prompt="按截图修界面",
                           workspace="project", why="复现界面问题", attachments=["all"])
        self.assertTrue(answer["ok"], answer)
        job = self.job("wake-img-1")
        self.assertIn(str(shot), job.prompt_text)
        self.assertIn("负责人转给你的附件：图片 1 张", job.prompt_text)
        self.assertEqual(len(job.handoff.get("attachments") or []), 1)
        self.assertEqual(job.handoff["attachments"][0]["path"], str(shot.resolve()))

    def test_receipt_clipping_and_member_row_preserve_paths_and_artifacts(self):
        long_path = "/mnt/data/very/long/" + "nested/" * 15 + "report-final.md"
        full_tail = f"（全文 {long_path}）"
        item = project_lead.add_receipt(self.state, PID, "thread_end", "总结内容" * 400 + full_tail, thread=THREAD)
        self.assertLessEqual(len(item["text"]), project_lead.RECEIPT_CHARS)
        self.assertTrue(item["text"].endswith(full_tail))
        self.assertIn("…（全文 ", item["text"])

        cp_path = self.state / "cp-art.json"
        write_json(cp_path, {"phase": "完成" + "细" * 200, "artifacts": [long_path]})
        write_topic(self.state, topic_id=THREAD, chat_id=CHAT, harness_id="claude", topic_number=41,
                    origin={"title": "长产物"}, project=projects.project_field(PID, projects.MEMBER))
        projects.add_member(self.state, PID, THREAD)
        write_job(self.state, f"j-{THREAD}", topic_id=THREAD, chat_id=CHAT, job_id=41, message_id=f"m-{THREAD}",
                  status="done", checkpoint_path=str(cp_path))
        row = project_lead.member_row(self.state, THREAD)
        self.assertEqual(row["artifacts"], [long_path])
        self.assertGreater(len(row["said"]), 120)

    def test_attachment_dict_roundtrip_and_start_origin_spill_keep_path_and_files(self):
        item = ListedAttachment("image", "ui.png", "/tmp/a.png")
        dicts = attachment_dicts([item])
        self.assertEqual(json.loads(json.dumps(dicts)), dicts)
        self.assertEqual(attachments_from_dicts(dicts), [item])

        req_file = self.state / "projects" / PID / "origin-request.md"
        req_file.parent.mkdir(parents=True, exist_ok=True)
        req_file.write_text("超长原话" * 500, encoding="utf-8")
        record = {**self.reload(), "origin": {"kind": "direct", "text": "开头摘要", "request_file": str(req_file),
                                              "attachments": dicts}}
        started = projects_app.Projects.started(self.state, record)
        self.assertIn("图片 1 张", started)
        self.assertTrue(started.endswith(f"（原话全文见 {req_file}）"))

    def test_butler_asks_keeps_long_answer_continuation_and_mid_run_supplements_with_files(self):
        topic = "c" * 32
        media = self.state / "topics" / topic / "incoming_media"
        media.mkdir(parents=True)
        img = media / "sup-1.png"
        img.write_bytes(b"\x89PNG fake")
        long_answer = "用户补充回答：\n" + "需求细节" * 80
        key = "answer-q99"
        write_job(self.state, key, topic_id=topic, chat_id=CHAT, job_id=77, message_id=key,
                  user_text=long_answer, prompt_text="Bridge wrapper\n" + long_answer, created_at=self.at)
        save_delivery(delivery_path(self.state, topic, "om_sup_99"),
                      {"status": "sent", "text": f"再补一张截图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{img}`",
                       "topic_id": topic, "chat_id": CHAT, "job_id": 77, "job_key": key,
                       "mid": "om_sup_99", "saved_at": self.at + 5})
        rec = read_object(self.state / "jobs" / f"{key}.json")
        whole = butler_asks.whole_words(rec, "短开头", self.state)
        self.assertIn("需求细节", whole)
        self.assertIn("再补一张截图", whole)
        carried = butler_asks.carried(self.state, rec, CHAT)
        self.assertEqual([c.path for c in carried], [str(img.resolve())])

    def test_lead_omitting_attachments_forwards_files_without_contradictory_left_behind_warning(self):
        media = self.state / "topics" / LEAD / "incoming_media"
        media.mkdir(parents=True)
        shot = media / "om_owner_1.png"
        shot.write_bytes(b"\x89PNG fake")
        shot2 = media / "om_owner_2.png"
        shot2.write_bytes(b"\x89PNG fake 2")
        self.lead_turn("om_owner_1",
                       prompt=f"按图修一下\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{shot}`\n- 图片 2: `{shot2}`",
                       user_text="按图修一下")
        answer = self.tool("project_topic_start", request_id="att-def-1", title="照图修", prompt="按图修复界面",
                           workspace="project", why="核对界面")
        self.assertTrue(answer["ok"], answer)
        self.assertNotIn("没有转给它", answer["text"])
        prompt_all = self.job("att-def-1").prompt_text
        self.assertIn(str(shot), prompt_all)
        self.assertIn(str(shot2), prompt_all)

        # Explicit attachments=[] suppresses forwarding without warning.
        ans_empty = self.tool("project_topic_start", request_id="att-empty-1", title="不带图", prompt="只看文字",
                              workspace="project", why="核对文字", attachments=[])
        self.assertTrue(ans_empty["ok"], ans_empty)
        self.assertNotIn("没有转给它", ans_empty["text"])
        prompt_empty = self.job("att-empty-1").prompt_text
        self.assertNotIn(str(shot), prompt_empty)
        self.assertNotIn(str(shot2), prompt_empty)

        # Partial subset forwards only named items without a left-behind warning.
        ans_part = self.tool("project_topic_start", request_id="att-part-1", title="只带图一", prompt="只核对第一张图",
                             workspace="project", why="分图核对", attachments=["图片 1"])
        self.assertTrue(ans_part["ok"], ans_part)
        self.assertNotIn("没有转给它", ans_part["text"])
        prompt_part = self.job("att-part-1").prompt_text
        self.assertIn(str(shot), prompt_part)
        self.assertNotIn(str(shot2), prompt_part)

    def test_question_answer_refuses_owner_only_approval_cards_and_keeps_them_pending(self):
        from covey.core import butler_tool_specs

        butler_topic = butler.butler_topic_id(CHAT)
        write_job(self.state, "main-qa-dep", topic_id=butler_topic, chat_id=CHAT, job_id=92, message_id="om_qa_dep",
                  status="running", user_text="同意部署", prompt_text="同意部署", sender_id="ou_owner")
        write_job(self.state, "lead-dep-job", topic_id=LEAD, chat_id=CHAT, job_id=93, message_id="lead-dep-1",
                  backend="claude", status="waiting_user", model="claude-sonnet-4-6", effort="medium",
                  model_settings_snapshot=True)

        # 1. Lead project_ask with kind="deploy" + deploy payload + grants_approval: refused & card stays pending.
        dep_token = "1" * 16
        dep_path = self.state / "questions" / f"{dep_token}.json"
        write_json(dep_path, {
            "token": dep_token, "topic_id": LEAD, "chat_id": CHAT, "job_id": 93, "job_key": "lead-dep-job",
            "status": "pending", "blocking": True, "display_pending": False, "origin": "project_ask",
            "body_delivery_required": False, "request_id": "checkpoint-lead-dep", "created_at": self.at,
            "questions": [{
                "id": "dep", "header": "部署确认", "question": "是否把 abcdef1 部署到本机？", "kind": "deploy",
                "deploy": {"commits": ["abcdef1"], "topics": ["T41"], "target": "本机"},
                "options": [{"label": "同意部署", "grants_approval": True}, {"label": "暂不部署", "grants_approval": False}],
            }],
        })
        for ref in (PID, "迁移账单"):
            with self.subTest(ref=ref):
                req = butler_requests.Request("qa-dep-1", "question_answer",
                                              {"topic": ref, "answers": {"dep": "同意部署"}}, "main-qa-dep", 0.0)
                res = butler_tools.question_answer(self.env, req)
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["data"].get("refused"), "owner_approval")
                self.assertIn("部署授权卡", res["text"])
                self.assertIn("本人", res["text"])
                saved = read_object(dep_path)
                self.assertEqual(saved["status"], "pending")
                self.assertNotIn("answers", saved)

        # 2. Option carrying grants_approval (even without kind="deploy") is also refused.
        grant_token = "2" * 16
        grant_path = self.state / "questions" / f"{grant_token}.json"
        write_json(grant_path, {
            "token": grant_token, "topic_id": LEAD, "chat_id": CHAT, "job_id": 93, "job_key": "lead-dep-job",
            "status": "pending", "blocking": True, "display_pending": False, "origin": "project_ask",
            "body_delivery_required": False, "request_id": "checkpoint-lead-grant", "created_at": self.at + 1,
            "questions": [{
                "id": "g1", "question": "继续推进这一批？", "kind": "other",
                "options": [{"label": "同意", "grants_approval": True}, {"label": "拒绝", "grants_approval": False}],
            }],
        })
        res_grant = butler_tools.question_answer(
            self.env, butler_requests.Request("qa-grant", "question_answer",
                                              {"topic": PID, "answers": {"g1": "同意"}}, "main-qa-dep", 0.0))
        self.assertFalse(res_grant["ok"], res_grant)
        self.assertEqual(res_grant["data"].get("refused"), "owner_approval")
        self.assertIn("高危操作授权卡", res_grant["text"])
        self.assertEqual(read_object(grant_path)["status"], "pending")

        # 2b. Non-deploy project_ask high-risk question with options (even without explicit grants_approval): refused.
        hr_token = "b" * 16
        hr_path = self.state / "questions" / f"{hr_token}.json"
        write_json(hr_path, {
            "token": hr_token, "chat_id": CHAT, "topic_id": LEAD, "job_id": 15, "status": "pending",
            "origin": "project_ask", "created_at": self.at + 6,
            "questions": [{"id": "d1", "header": "删库", "question": "删除旧表吗？", "kind": "delete",
                           "options": [{"label": "删除"}, {"label": "保留"}]}],
        })
        res_hr = butler_tools.question_answer(
            self.env, butler_requests.Request("qa-hr", "question_answer",
                                              {"topic": PID, "answers": {"d1": "删除"}}, "main-qa-dep", 0.0))
        self.assertFalse(res_hr["ok"], res_hr)
        self.assertEqual(res_hr["data"].get("refused"), "owner_approval")
        self.assertIn("高危操作授权卡", res_hr["text"])
        self.assertEqual(read_object(hr_path)["status"], "pending")

        # 3. Legacy device topic (topic["device"]) asking a high-risk delete approval: refused.
        dev_topic = "7" * 32
        write_topic(self.state, topic_id=dev_topic, chat_id=CHAT, harness_id="claude", topic_number=44,
                    root_id="om_root_44", workdir=str(self.root), workspace_name="project", device="office-mac",
                    origin={"title": "清理设备目录"})
        remember_topic_message(self.state, dev_topic, CHAT, "om_root_44")
        write_job(self.state, "dev-job", topic_id=dev_topic, chat_id=CHAT, job_id=44, message_id="m-dev",
                  backend="claude", status="waiting_user", model="claude-sonnet-4-6", effort="medium",
                  model_settings_snapshot=True)
        dev_token = "3" * 16
        dev_path = self.state / "questions" / f"{dev_token}.json"
        write_json(dev_path, {
            "token": dev_token, "topic_id": dev_topic, "chat_id": CHAT, "job_id": 44, "job_key": "dev-job",
            "status": "pending", "blocking": True, "display_pending": False,
            "body_delivery_required": False, "request_id": "checkpoint-dev", "created_at": self.at,
            "questions": [{"id": "rm1", "question": "允许在 office-mac 删除旧缓存目录吗？", "kind": "delete",
                           "options": [{"label": "允许删除"}, {"label": "取消"}]}],
        })
        res_dev = butler_tools.question_answer(
            self.env, butler_requests.Request("qa-dev", "question_answer",
                                              {"topic": "T44", "answers": {"rm1": "允许删除"}}, "main-qa-dep", 0.0))
        self.assertFalse(res_dev["ok"], res_dev)
        self.assertEqual(res_dev["data"].get("refused"), "owner_approval")
        self.assertIn("设备高危操作授权卡", res_dev["text"])
        self.assertEqual(read_object(dev_path)["status"], "pending")

        # 4. Current home topic using plural topic["devices"] with a natural-language high-risk question: refused.
        home_dev_topic = "8" * 32
        write_topic(self.state, topic_id=home_dev_topic, chat_id=CHAT, harness_id="claude", topic_number=46,
                    root_id="om_root_46", workdir=str(self.root), workspace_name="project",
                    devices=[{"alias": "office-mac", "calls": 2, "ops": {"run": 2}}],
                    origin={"title": "清理远端缓存"})
        remember_topic_message(self.state, home_dev_topic, CHAT, "om_root_46")
        write_job(self.state, "home-dev-job", topic_id=home_dev_topic, chat_id=CHAT, job_id=46, message_id="m-hdev",
                  backend="claude", status="waiting_user", model="claude-sonnet-4-6", effort="medium",
                  model_settings_snapshot=True)
        hdev_token = "6" * 16
        hdev_path = self.state / "questions" / f"{hdev_token}.json"
        write_json(hdev_path, {
            "token": hdev_token, "topic_id": home_dev_topic, "chat_id": CHAT, "job_id": 46, "job_key": "home-dev-job",
            "status": "pending", "blocking": True, "display_pending": False,
            "body_delivery_required": False, "request_id": "checkpoint-hdev", "created_at": self.at,
            "questions": [{"id": "rm2", "question": "是否允许删掉这台电脑上的旧日志目录？", "kind": "other",
                           "options": [{"label": "允许"}, {"label": "取消"}]}],
        })
        res_hdev = butler_tools.question_answer(
            self.env, butler_requests.Request("qa-hdev", "question_answer",
                                              {"topic": "T46", "answers": {"rm2": "允许"}}, "main-qa-dep", 0.0))
        self.assertFalse(res_hdev["ok"], res_hdev)
        self.assertEqual(res_hdev["data"].get("refused"), "owner_approval")
        self.assertIn("设备高危操作授权卡", res_hdev["text"])
        self.assertEqual(read_object(hdev_path)["status"], "pending")

        # 5. Multi-question mixed card (ordinary question + high-risk device or deploy question): whole card refused.
        mixed_token = "7" * 16
        mixed_path = self.state / "questions" / f"{mixed_token}.json"
        write_json(mixed_path, {
            "token": mixed_token, "topic_id": home_dev_topic, "chat_id": CHAT, "job_id": 46, "job_key": "home-dev-job",
            "status": "pending", "blocking": True, "display_pending": False,
            "body_delivery_required": False, "request_id": "checkpoint-mixed", "created_at": self.at + 1,
            "questions": [
                {"id": "q1", "question": "报告用什么格式？", "kind": "other",
                 "options": [{"label": "表格"}, {"label": "列表"}]},
                {"id": "q2", "question": "允许在目标机强推分支吗？", "kind": "delete",
                 "options": [{"label": "允许"}, {"label": "拒绝"}]},
            ],
        })
        res_mixed = butler_tools.question_answer(
            self.env, butler_requests.Request("qa-mixed", "question_answer",
                                              {"topic": "T46", "answers": {"q1": "表格", "q2": "允许"}},
                                              "main-qa-dep", 0.0))
        self.assertFalse(res_mixed["ok"], res_mixed)
        self.assertEqual(res_mixed["data"].get("refused"), "owner_approval")
        self.assertEqual(read_object(mixed_path)["status"], "pending")
        self.assertNotIn("answers", read_object(mixed_path))

        # Tool specs reflect project id/name non-deploy proxy, device high-risk owner-only rule, and explicit attachments=[].
        qa_spec = next(t for t in butler_tool_specs.TOOLS if t["name"] == "question_answer")
        self.assertIn("非部署", qa_spec["description"])
        self.assertIn("设备高危", qa_spec["description"])
        self.assertIn("专项", qa_spec["input_schema"]["properties"]["topic"]["description"])
        self.assertIn("[]", butler_tool_specs.LEAD_ATTACHMENTS["description"])

    def test_question_answer_reads_in_lock_triage_receipt_and_survives_receipt_io_error(self):
        from covey.app.project import triage as triage_app

        enter_context(self, mock.patch.dict(os.environ, {triage.ENV: "1"}))
        write_topic(self.state, topic_id=THREAD, chat_id=CHAT, harness_id="claude", topic_number=45,
                    root_id="om_root_45", workdir=str(self.root), workspace_name="project",
                    origin={"title": "锁内重读"}, project=projects.project_field(PID, projects.MEMBER))
        remember_topic_message(self.state, THREAD, CHAT, "om_root_45")
        projects.add_member(self.state, PID, THREAD)
        write_job(self.state, "k-lock", topic_id=THREAD, chat_id=CHAT, job_id=45, message_id="m-lock",
                  backend="claude", status="waiting_user", model="claude-sonnet-4-6", effort="medium",
                  model_settings_snapshot=True)
        butler_topic = butler.butler_topic_id(CHAT)
        write_job(self.state, "main-qa-lock", topic_id=butler_topic, chat_id=CHAT, job_id=94, message_id="om_qa_lock",
                  status="running", user_text="T45 选新版", prompt_text="T45 选新版", sender_id="ou_owner")

        # 1. Invalid answer fails BEFORE releasing held triage (never leaves an orphan).
        q_token = "4" * 16
        q_path = self.state / "questions" / f"{q_token}.json"
        write_json(q_path, {
            "token": q_token, "topic_id": THREAD, "chat_id": CHAT, "job_id": 45, "job_key": "k-lock",
            "status": "pending", "blocking": True, "display_pending": True,
            "body_delivery_required": False, "request_id": "checkpoint-k-lock", "created_at": self.at,
            "questions": CHOICE,
            "triage": {"state": triage.HELD, "at": self.at, "deadline": self.at + 60, "project": PID, "receipt": False},
        })
        with self.assertRaises(ValueError):
            butler_tools.question_answer(
                self.env, butler_requests.Request("qa-bad", "question_answer",
                                                  {"topic": "T45", "answers": {"0": "不存在的选项"}}, "main-qa-lock", 0.0))
        still_held = read_object(q_path)
        self.assertEqual(triage.state(still_held), triage.HELD)
        self.assertTrue(still_held["display_pending"])

        # 2. Pre-lock pending_questions snapshot had stale receipt=False, while on-disk file gained receipt_id before lock.
        stale_snapshot = read_object(q_path)
        self.assertIs(triage.of(stale_snapshot)["receipt"], False)
        triage_app.receipt(self.state, self.reload(), stale_snapshot, self.at)
        receipt_id = triage.of(read_object(q_path))["receipt"]
        self.assertIsInstance(receipt_id, str)
        with mock.patch.object(self.env.topics.apps["claude"].questions, "pending_questions", return_value=[stale_snapshot]):
            res = butler_tools.question_answer(
                self.env, butler_requests.Request("qa-stale", "question_answer",
                                                  {"topic": "T45", "answers": {"0": "新版"}}, "main-qa-lock", 0.0))
        self.assertTrue(res["ok"], res)
        inbox_item = read_object(project_lead.inbox_dir(self.state, PID) / f"{receipt_id}.json")
        self.assertTrue(inbox_item.get(project_lead.RECEIPT_DONE))
        self.assertEqual(read_object(q_path)["status"], "answered")

        # 3. Receipt I/O failure during settle_receipt is logged and does NOT abort answer submission (no orphan).
        q_token_2 = "5" * 16
        q_path_2 = self.state / "questions" / f"{q_token_2}.json"
        write_json(q_path_2, {
            "token": q_token_2, "topic_id": THREAD, "chat_id": CHAT, "job_id": 45, "job_key": "k-lock",
            "status": "pending", "blocking": True, "display_pending": True,
            "body_delivery_required": False, "request_id": "checkpoint-k-lock-2", "created_at": self.at + 1,
            "questions": CHOICE,
            "triage": {"state": triage.HELD, "at": self.at + 1, "deadline": self.at + 61, "project": PID, "receipt": False},
        })
        triage_app.receipt(self.state, self.reload(), read_object(q_path_2), self.at + 1)
        with mock.patch.object(project_lead, "settle_receipt", side_effect=OSError("模拟收件箱损坏")):
            res_io = butler_tools.question_answer(
                self.env, butler_requests.Request("qa-io", "question_answer",
                                                  {"topic": "T45", "answers": {"0": "旧版"}}, "main-qa-lock", 0.0))
        self.assertTrue(res_io["ok"], res_io)
        saved_2 = read_object(q_path_2)
        self.assertEqual(saved_2["status"], "answered")
        self.assertEqual(saved_2["answers"]["0"]["answers"], ["旧版"])
        self.assertTrue(any("triage receipt settle failed" in line for line in self.logs), self.logs)

    def test_question_answer_handles_held_triage_and_project_ask_end_to_end(self):
        from covey.app.project import triage as triage_app

        # 1. Held triage question on a member topic: real question_answer releases triage, settles receipt, submits answer.
        enter_context(self, mock.patch.dict(os.environ, {triage.ENV: "1"}))
        write_topic(self.state, topic_id=THREAD, chat_id=CHAT, harness_id="claude", topic_number=41,
                    root_id="om_root_41", workdir=str(self.root), workspace_name="project",
                    origin={"title": "导出旧账单"}, project=projects.project_field(PID, projects.MEMBER))
        remember_topic_message(self.state, THREAD, CHAT, "om_root_41")
        projects.add_member(self.state, PID, THREAD)
        write_job(self.state, "k-held", topic_id=THREAD, chat_id=CHAT, job_id=41, message_id="m-held",
                  backend="claude", status="waiting_user", model="claude-sonnet-4-6", effort="medium",
                  model_settings_snapshot=True)
        q_token = "d" * 16
        q_path = self.state / "questions" / f"{q_token}.json"
        write_json(q_path, {
            "token": q_token, "topic_id": THREAD, "chat_id": CHAT, "job_id": 41, "job_key": "k-held",
            "status": "pending", "blocking": True, "display_pending": True,
            "body_delivery_required": False, "request_id": "checkpoint-k-held", "created_at": self.at,
            "questions": CHOICE,
            "triage": {"state": triage.HELD, "at": self.at, "deadline": self.at + 60, "project": PID, "receipt": False},
        })
        triage_app.receipt(self.state, self.reload(), read_object(q_path), self.at)
        receipt_id = triage.of(read_object(q_path)).get("receipt")
        self.assertIsInstance(receipt_id, str)

        butler_topic = butler.butler_topic_id(CHAT)
        write_job(self.state, "main-qa-1", topic_id=butler_topic, chat_id=CHAT, job_id=90, message_id="om_qa_1",
                  status="running", user_text="T41 选新版", prompt_text="T41 选新版", sender_id="ou_owner")
        req = butler_requests.Request("qa1", "question_answer", {"topic": "T41", "answers": {"0": "新版"}},
                                      "main-qa-1", 0.0)
        res = butler_tools.question_answer(self.env, req)
        self.assertTrue(res["ok"], res)
        self.assertIn("新版", res["text"])
        saved_q = read_object(q_path)
        self.assertEqual(triage.state(saved_q), triage.ESCALATED)
        self.assertFalse(saved_q.get("display_pending"))
        self.assertEqual(saved_q["answers"]["0"]["answers"], ["新版"])
        inbox_item = read_object(project_lead.inbox_dir(self.state, PID) / f"{receipt_id}.json")
        self.assertTrue(inbox_item.get(project_lead.RECEIPT_DONE))

        # 2. Lead's own project_ask question: butler question_answer answers it by project id and name cleanly.
        write_job(self.state, "lead-ask-job", topic_id=LEAD, chat_id=CHAT, job_id=91, message_id="lead-ask-1",
                  backend="claude", status="waiting_user", model="claude-sonnet-4-6", effort="medium",
                  model_settings_snapshot=True)
        ask_token = "e" * 16
        ask_path = self.state / "questions" / f"{ask_token}.json"
        write_json(ask_path, {
            "token": ask_token, "topic_id": LEAD, "chat_id": CHAT, "job_id": 91, "job_key": "lead-ask-job",
            "status": "pending", "blocking": True, "display_pending": False, "origin": "project_ask",
            "body_delivery_required": False, "request_id": "checkpoint-lead-ask-job", "created_at": self.at,
            "questions": CHOICE,
        })
        req_ask = butler_requests.Request("qa2", "question_answer", {"topic": PID, "answers": {"0": "旧版"}},
                                          "main-qa-1", 0.0)
        res_ask = butler_tools.question_answer(self.env, req_ask)
        self.assertTrue(res_ask["ok"], res_ask)
        self.assertIn(f"专项「迁移账单」（{PID}）", res_ask["text"])
        self.assertEqual(read_object(ask_path)["answers"]["0"]["answers"], ["旧版"])

        # Also works when butler passes the project name directly.
        ask_token_2 = "f" * 16
        ask_path_2 = self.state / "questions" / f"{ask_token_2}.json"
        write_json(ask_path_2, {
            "token": ask_token_2, "topic_id": LEAD, "chat_id": CHAT, "job_id": 91, "job_key": "lead-ask-job",
            "status": "pending", "blocking": True, "display_pending": False, "origin": "project_ask",
            "body_delivery_required": False, "request_id": "checkpoint-lead-ask-job-2", "created_at": self.at + 1,
            "questions": CHOICE,
        })
        req_name = butler_requests.Request("qa3", "question_answer", {"topic": "迁移账单", "answers": {"0": "新版"}},
                                           "main-qa-1", 0.0)
        res_name = butler_tools.question_answer(self.env, req_name)
        self.assertTrue(res_name["ok"], res_name)
        self.assertEqual(read_object(ask_path_2)["answers"]["0"]["answers"], ["新版"])

    def test_topic_send_auto_start_copy_distinguishes_lead_and_butler(self):
        from covey.app.launch import launch, launch_submit

        write_topic(self.state, topic_id=THREAD, chat_id=CHAT, harness_id="claude", topic_number=42,
                    root_id="om_root_42", workdir=str(self.root), workspace_name="project", binding_revision=1,
                    workspace_locked=False, origin={"title": "待开工"},
                    project=projects.project_field(PID, projects.MEMBER))
        remember_topic_message(self.state, THREAD, CHAT, "om_root_42")
        projects.add_member(self.state, PID, THREAD)
        write_job(self.state, "wait-42", topic_id=THREAD, chat_id=CHAT, job_id=42, message_id="om_wait_42",
                  backend="claude", status="waiting_workspace", user_text="待开工", prompt_text="待开工",
                  model="claude-sonnet-4-6", effort="medium", model_settings_snapshot=True)
        self.lead_turn("om_lead_auto", prompt="开工", user_text="开工")
        with mock.patch.object(launch_submit, "launch_in_progress", return_value=False), \
                mock.patch.object(launch_submit, "start_at_once", return_value=True), \
                mock.patch.object(launch, "close_open_launches") as closed:
            res = self.tool("project_topic_send", request_id="auto-1", thread="T42", text="直接开工")
        self.assertTrue(res["ok"], res)
        closed.assert_called_once()
        self.assertEqual(closed.call_args.args[3], "已由负责人按默认配置开工")

        plain_topic = "9" * 32
        write_topic(self.state, topic_id=plain_topic, chat_id=CHAT, harness_id="claude", topic_number=43,
                    root_id="om_root_43", workdir=str(self.root), workspace_name="project", binding_revision=1,
                    workspace_locked=False, origin={"title": "普通待开工"})
        remember_topic_message(self.state, plain_topic, CHAT, "om_root_43")
        write_job(self.state, "wait-43", topic_id=plain_topic, chat_id=CHAT, job_id=43, message_id="om_wait_43",
                  backend="claude", status="waiting_workspace", user_text="普通待开工", prompt_text="普通待开工",
                  model="claude-sonnet-4-6", effort="medium", model_settings_snapshot=True)
        write_job(self.state, "main-auto-1", topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT, job_id=96,
                  message_id="om_b_auto", status="running", user_text="让 T43 开始", prompt_text="让 T43 开始")
        butler_req = butler_requests.Request("auto-2", "topic_send", {"topic": "T43", "text": "直接开工"},
                                             "main-auto-1", 0.0)
        with mock.patch.object(launch_submit, "launch_in_progress", return_value=False), \
                mock.patch.object(launch_submit, "start_at_once", return_value=True), \
                mock.patch.object(launch, "close_open_launches") as closed_butler:
            res_b = butler_topics.topic_send(self.env, butler_req)
        self.assertTrue(res_b["ok"], res_b)
        closed_butler.assert_called_once()
        self.assertEqual(closed_butler.call_args.args[3], "已由管家按默认配置开工")


class ButlerVisibilityAndTriageTest(Held):
    def setUp(self):
        super().setUp()
        self.env = ButlerEnv(SimpleNamespace(log=self.logs.append, shutdown=mock.Mock(),
                                             access=SimpleNamespace(owner_chat=lambda: CHAT, owner_space=lambda: CHAT)),
                             SimpleNamespace(harnesses={}, default="claude", target=lambda *a: None),
                             None, None, state_dir=self.state, profile="unit")
        self.addCleanup(butler_search._checkpoints.clear)

    def test_topics_search_finds_lead_turns_and_butler_topic_read_reads_them(self):
        write_job(self.state, "lead-turn-1", topic_id=LEAD, chat_id=CHAT, job_id=88, message_id="om_l1",
                  status="done", user_text="核对网关方案", final_text="已确认 GatewayToken123456 方案")
        # Butler's own slot 0 turn is still excluded from topics_search.
        write_job(self.state, "main-turn-1", topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT, job_id=89,
                  message_id="om_b1", status="done", user_text="GatewayToken123456", final_text="管家自身")
        req = butler_requests.Request("s1", "topics_search", {"clues": ["GatewayToken123456"]}, "main-turn-1", 0.0)
        res = butler_search.topics_search(self.env, req)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["total"], 1)
        self.assertIn(f"专项「迁移账单」负责人（{PID}）", res["text"])
        self.assertEqual(res["data"]["best"]["topic"], PID)

        # Butler can topic_read by pid or lead_topic_id; write resolve(allow_lead=False) still refuses lead.
        for ref in (PID, LEAD):
            read_req = butler_requests.Request("r1", "topic_read", {"topic": ref}, "main-turn-1", 0.0)
            out = butler_tools.topic_read(self.env, read_req)
            self.assertTrue(out["ok"], out)
            self.assertIn("已确认 GatewayToken123456 方案", out["text"])
            self.assertIn(f"专项「迁移账单」负责人（{PID}）", out["text"])
        with self.assertRaises(ValueError):
            butler_tools.resolve(self.env, CHAT, LEAD)

        # A project lead calling topics_search must NOT see lead turns (consistent with topic_read refusing leads).
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="另一专项", goal="核对", project_id=OTHER_PID, now=NOW))
        write_topic(self.state, topic_id=OTHER_LEAD, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(OTHER_PID, projects.LEAD))
        write_job(self.state, "other-lead-1", topic_id=OTHER_LEAD, chat_id=CHAT, job_id=95, message_id="om_ol1",
                  status="running", user_text="查一下", final_text="")
        lead_req = butler_requests.Request("s2", "topics_search", {"clues": ["GatewayToken123456"]}, "other-lead-1", 0.0)
        lead_res = butler_search.topics_search(self.env, lead_req)
        self.assertTrue(lead_res["ok"], lead_res)
        self.assertEqual(lead_res["data"]["total"], 0)

    def test_external_auth_and_blocked_questions_bypass_triage_immediately(self):
        self.assertEqual(triage.DEADLINE, 60)
        for text in ("需要飞书重新授权，请扫码继续？", "OAuth token 过期需要登录", "提示权限被拒 230027，怎么继续？"):
            with self.subTest(text=text):
                self.write(questions=[{**CHOICE[0], "question": text}])
                self.assertEqual(self.route(), triage_flow.OWNER)
                self.assertNotIn("triage", self.saved())
        self.write(questions=[{**CHOICE[0], "kind": "blocked"}])
        self.assertEqual(self.route(), triage_flow.OWNER)
        self.assertNotIn("triage", self.saved())

    def test_held_triage_question_is_visible_to_butler_and_answerable(self):
        self.write()
        self.assertEqual(self.route(), triage_flow.LEAD)
        # Default board_read/pending_questions keeps held hidden from card-reconcile, include_held=True exposes it.
        self.assertEqual(board_read.topic_questions(self.state, CHAT), {})
        shown = board_read.topic_questions(self.state, CHAT, include_held=True)
        self.assertIn(THREAD, shown)

        # topics_list and topic_read surface the held triage state.
        list_req = butler_requests.Request("l1", "topics_list", {"group": "waiting"}, "main-1", 0.0)
        listed = butler_tools.topics_list(self.env, list_req)
        self.assertTrue(listed["ok"], listed)
        self.assertIn("分流中：", listed["text"])

        read_req = butler_requests.Request("r2", "topic_read", {"topic": "T41"}, "main-1", 0.0)
        read_res = butler_tools.topic_read(self.env, read_req)
        self.assertTrue(read_res["ok"], read_res)
        self.assertIn("等待负责人分流", read_res["text"])
        self.assertEqual(read_res["data"]["pending_questions"], 1)

    def test_snapshot_project_rows_allows_more_projects_and_longer_goal(self):
        self.assertGreaterEqual(butler_session.PROJECT_ROWS, 50)
        long_goal = "第一行目标说明这里超过四十个字符用来验证不会被粗暴截断\n第二行补充验收条件也要一并保留在快照里"
        projects.update(self.state, PID, lambda r: r.update(goal=long_goal))
        rows = butler_session.project_rows(self.state, CHAT, now=NOW)
        self.assertIn("第二行补充验收条件", rows[PID])


class WokenStallAndExternalWatchTest(Case):
    def setUp(self):
        super().setUp()
        enter_context(self, mock.patch.dict(os.environ, {projects.AUTOWAKE_ENV: "1", topic_first.SWITCH: "1"}))
        self.thread(THREAD, "压测修复", 41)
        projects.update_card(self.state, PID, card_id="card-p1", message_id="om_project_card")

    def test_woken_member_abnormal_stop_surfaces_to_top_level_quoting_project_card(self):
        lead_key = projects.wake_id(PID, 2)
        write_job(self.state, lead_key, topic_id=LEAD, chat_id=CHAT, job_id=20, message_id=lead_key,
                  status="done", turn_source=turn_source.stamp(turn_source.WAKE))
        token = "a" * 16
        write_json(butler_opened.folder(self.state) / f"{token}.json",
                   {"request": "r-w2", "job_key": lead_key, "chat_id": CHAT, "topic_id": THREAD,
                    "kind": "topic_start", "at": NOW})
        member_job = make_job(job_id=41, chat_id=CHAT, message_id="main-" + token, topic_id=THREAD)
        # Normal completion stays with the lead (no top-level noise).
        self.assertIsNone(relay_targets.awaited_target(self.state, member_job, outcome="done"))
        # Abnormal stop surfaces immediately quoting the project's card.
        target = relay_targets.awaited_target(self.state, member_job, outcome="stopped")
        self.assertIsNotNone(target)
        self.assertEqual((target["chat_id"], target["reply_to"], target["topic_id"]),
                         (CHAT, "om_project_card", THREAD))

    def test_external_topic_completion_wakes_watching_project_once(self):
        # Another project owns external topic T99, which project PID references in an open checklist item.
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="推理部署", goal="压测", project_id=OTHER_PID, now=NOW))
        write_topic(self.state, topic_id=OTHER_LEAD, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(OTHER_PID, projects.LEAD))
        write_topic(self.state, topic_id=EXT_TOPIC, chat_id=CHAT, harness_id="claude", topic_number=99,
                    origin={"title": "边车压测"}, project=projects.project_field(OTHER_PID, projects.MEMBER))
        projects.add_member(self.state, OTHER_PID, EXT_TOPIC)

        # Watching project PID has open non-owner checklist item referencing T99.
        projects.update(self.state, PID, lambda r: r.update(checklist={
            "items": [{"id": "c6", "criterion": "单机边车首验与拐点压测", "title": "边车压测",
                       "state": "open", "waiting_on": "", "gap": "等待 T99 跑完 c=24 拐点并归零"}],
            "closed": {}, "next": 7, "at": NOW, "job": "lead-1",
        }))
        ext_key = job_key("revisit-ext-1", 9001)
        write_job(self.state, ext_key, topic_id=EXT_TOPIC, chat_id=CHAT, job_id=9001, message_id="revisit-ext-1",
                  status="done", final_text="c=24 拐点压测已完成并双向归零")
        ext_job = make_job(job_id=9001, chat_id=CHAT, message_id="revisit-ext-1", topic_id=EXT_TOPIC)

        project_loop.after_runner(self.logs.append, self.state, ext_job)
        inbox_items = project_loop.unread(self.state, PID)
        self.assertEqual([item["kind"] for item in inbox_items], ["external_end"])
        self.assertIn("T99", inbox_items[0]["text"])
        self.assertIn("#9001", inbox_items[0]["text"])
        self.assertIn("c=24 拐点压测已完成", inbox_items[0]["text"])

        # Re-running after_runner is idempotent (no duplicate external_end receipt).
        project_loop.after_runner(self.logs.append, self.state, ext_job)
        self.assertEqual(len(project_loop.unread(self.state, PID)), 1)

    def test_open_non_owner_checklist_prevents_silent_rest_and_triggers_stall_guard(self):
        projects.update(self.state, PID, lambda r: r.update(checklist={
            "items": [{"id": "c6", "criterion": "单机边车首验", "title": "边车首验",
                       "state": "open", "waiting_on": "", "gap": "等外部压测完成"}],
            "closed": {}, "next": 7, "at": NOW, "job": "lead-1",
        }))
        record = self.reload()
        self.assertFalse(project_loop.resting(self.state, record, []))

        # Armed member revisit pauses stall guard (the project is actively waiting on a timer).
        revisit_records.change(self.state, THREAD, lambda _: revisit_records.armed(
            THREAD, CHAT, {"minutes": 30, "look": "看压测"}, by="k1", round_=1, now=NOW))
        self.assertTrue(project_loop.resting(self.state, record, []))
        revisit_records.change(self.state, THREAD, lambda _: None)

        # Waiting on owner does NOT stall.
        projects.update(self.state, PID, lambda r: r.update(checklist={
            "items": [{"id": "c6", "criterion": "单机边车首验", "title": "边车首验",
                       "state": "open", "waiting_on": "owner", "gap": "请用户拍板参数"}],
            "closed": {}, "next": 7, "at": NOW, "job": "lead-1",
        }))
        self.assertTrue(project_loop.resting(self.state, self.reload(), []))

        # Back to non-owner open item: after stall_seconds(), ProjectLoop.stall writes a stalled receipt naming c6.
        projects.update(self.state, PID, lambda r: r.update(checklist={
            "items": [{"id": "c6", "criterion": "单机边车首验", "title": "边车首验",
                       "state": "open", "waiting_on": "", "gap": "等外部压测"}],
            "closed": {}, "next": 7, "at": NOW, "job": "lead-1",
        }))
        runtime = SimpleNamespace(log=self.logs.append)
        loop = project_loop.ProjectLoop(runtime, SimpleNamespace(state_dir=self.state, runtime=runtime, topics=mock.Mock()))
        late = NOW + projects.stall_seconds() + 60
        loop.stall(self.reload(), self.state, late, LEAD, [])
        unread = project_loop.unread(self.state, PID)
        self.assertEqual([item["kind"] for item in unread], ["stalled"])
        self.assertIn("c6（边车首验）", unread[0]["text"])


class HandoffFidelityTest(ToolsCase):
    def setUp(self):
        super().setUp()
        self.at = time.time() - 60
        enter_context(self, mock.patch.dict(os.environ, {topic_first.SWITCH: "1"}))

    def test_quoted_segments_and_handover_words_preserve_boundaries(self):
        owner = butler_handoff.Asked(
            message_id="om_multi",
            said=(("先修 A 问题", self.at), ("再顺手把 B 也核对下", self.at + 5)),
            full=("先修 A 问题\n\n回复上下文：\n- parent_id: `om_ref`\n- 被回复消息：原始报错", "再顺手把 B 也核对下"),
        )
        prompt = butler_projects.lead_prompt("迁移账单", "按要求处理", owner)
        segments = butler_handoff.quoted_segments(prompt)
        self.assertEqual(len(segments), 2)
        self.assertEqual(segments[0][0], "先修 A 问题")
        self.assertIn("原始报错", segments[0][1])
        self.assertEqual(segments[1], ("再顺手把 B 也核对下", "再顺手把 B 也核对下"))
        spoken = butler_topics._spoken(butler_handoff.Asked(said=((prompt, self.at),), full=(prompt,)))
        self.assertEqual([w for w, _ in spoken.said], ["先修 A 问题", "再顺手把 B 也核对下"])

        handover = (
            "↪ T12 转给管家\n"
            "你在 T12 说：短摘要\n"
            "T12 的理解：内部理解\n"
            "用户在 T12 的原话全文：\n"
            "> 第一行原话\n"
            "> 第二行原话\n"
            "背景说明：不应被吞进去\n"
            "返回提示：尾巴"
        )
        self.assertEqual(butler_topics.handover_words(handover), "第一行原话\n第二行原话")

    def test_answer_continuation_merges_prior_directive_and_strips_bridge_lines(self):
        projects.update(self.state, PID, lambda r: r.update(
            origin={"kind": "direct", "text": "必须保留全部旧接口兼容性"}
        ))
        ans_key = job_key("answer-q1", 31)
        write_job(
            self.state, ans_key, message_id="answer-q1", topic_id=LEAD, chat_id=CHAT, job_id=31,
            user_text="[Bridge] 以下是用户的回答：\n采用方案 B\n[Bridge] 凭证 A1 有效",
            prompt_text="[Bridge] 以下是用户的回答：\n采用方案 B\n[Bridge] 凭证 A1 有效",
            created_at=self.at + 10,
            turn_source=turn_source.stamp(turn_source.ANSWER),
        )
        heard = butler_topics.lead_heard(self.state, ans_key)
        self.assertEqual([w for w, _ in heard.said], ["必须保留全部旧接口兼容性", "采用方案 B"])
        self.assertNotIn("[Bridge]", heard.model_words)

    def test_a_later_hand_on_quotes_his_answer_without_the_lines_for_the_lead_alone(self):
        """A wake-up's hand-on reads the owner's last answer from its continuation: his words and what he quoted stay, the
        approval and checklist lines the Bridge wrote after it for the lead (core/lead_only.py) do not reach the topic."""
        answer = "用户补充回答：\n归档重构第一期现在合入吗？\n现在合入上线（推荐）"
        for_lead = ("[Bridge] 用户在问题卡上同意部署（凭证 A8，72 小时内有效、只能用一次）：派部署时 project_topic_send 或 "
                    "project_topic_start 带 approval=\"A8\"，任务说明只写这一批的提交（8d13d50a）。\n"
                    "[Bridge] 这道题是用户本人答的：要据此把目标检查表的条目标 dropped，evidence 写 ask:8abc888542170b72。")
        ans_key = job_key("answer-8abc888542170b72", 31)
        write_job(self.state, ans_key, message_id="answer-8abc888542170b72", topic_id=LEAD, chat_id=CHAT, job_id=31,
                  user_text=answer, prompt_text=answer + "\n\n" + for_lead, created_at=self.at - 30,
                  turn_source=turn_source.stamp(turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER,
                                                origin={"question": "8abc888542170b72"}, via="card"))
        write_job(self.state, "lead-job", message_id=f"lead-{PID}-2", topic_id=LEAD, chat_id=CHAT, job_id=40,
                  user_text="[Bridge 唤醒]", prompt_text="[Bridge 唤醒] 收件箱有新回执", created_at=self.at,
                  turn_source=turn_source.stamp(turn_source.WAKE))
        heard = butler_topics.lead_heard(self.state, "lead-job")
        self.assertEqual(heard.words, answer)
        self.assertEqual(heard.model_words, answer)
        prompt = butler_handoff.handoff_prompt(butler_handoff.START, label="T9", title="归档重构", task="合入归档重构第一期",
                                               owner=dataclasses.replace(heard, lead="归档"))
        self.assertIn("> 现在合入上线（推荐）", prompt)
        self.assertNotIn(butler_handoff.MATERIAL_HEAD, prompt)
        for gone in ('approval="A8"', "evidence 写 ask:", "同意部署（凭证"):
            self.assertNotIn(gone, prompt)

    def test_cross_turn_attachments_do_not_merge_when_turn_has_own_attachments(self):
        media = self.state / "topics" / LEAD / "incoming_media"
        media.mkdir(parents=True, exist_ok=True)
        img1 = media / "turn1.png"
        img2 = media / "turn2.png"
        img1.write_bytes(b"\x89PNG-1")
        img2.write_bytes(b"\x89PNG-2")
        projects.update(self.state, PID, lambda r: r.update(
            origin={"kind": "direct", "text": "看两张图", "at": self.at,
                    "attachments": attachment_dicts([ListedAttachment("image", "图片 1", str(img1))])},
            relayed=[{"message_id": "om_r1", "text": "先看第一张", "at": self.at, "job": "j1", "steer": False,
                      "attachments": attachment_dicts([ListedAttachment("image", "图片 1", str(img1))])}],
        ))
        write_job(self.state, "lead-job", message_id="om_lead_2", topic_id=LEAD, chat_id=CHAT, job_id=12,
                  user_text="补发第二张",
                  prompt_text=f"补发第二张\n\n{ATTACHMENTS_HEADER}\n- 图片 2: `{img2}`",
                  created_at=self.at + 20)
        ans = self.tool("project_topic_start", request_id="merge-att-1", title="核对两张图", prompt="对比两张截图", why="核对")
        self.assertTrue(ans["ok"], ans)
        self.assertIn("已透传：", ans["text"])
        self.assertIn("附件 1 个", ans["text"])
        prompt = self.job("merge-att-1").prompt_text
        self.assertNotIn(str(img1), prompt)
        self.assertIn(str(img2), prompt)

    def test_wake_saved_attachments_expire_after_24_hours(self):
        media = self.state / "topics" / LEAD / "incoming_media"
        media.mkdir(parents=True, exist_ok=True)
        img1 = media / "old.png"
        img1.write_bytes(b"\x89PNG-old")
        stale_at = time.time() - butler_topics.SAVED_ATTACHMENT_TTL - 120
        projects.update(self.state, PID, lambda r: r.update(
            origin={"kind": "direct", "text": "旧图", "at": stale_at,
                    "attachments": attachment_dicts([ListedAttachment("image", "旧图", str(img1))])},
            relayed=[{"message_id": "om_r_old", "text": "旧图", "at": stale_at, "job": "j_old", "steer": False,
                      "attachments": attachment_dicts([ListedAttachment("image", "旧图", str(img1))])}],
        ))
        write_job(self.state, "lead-job", message_id=f"lead-{PID}-9", topic_id=LEAD, chat_id=CHAT, job_id=13,
                  user_text="唤醒", prompt_text="唤醒", created_at=time.time(),
                  turn_source=turn_source.stamp(turn_source.WAKE))
        saved, roots = butler_topics.lead_saved_attachments(self.state, PID, "lead-job")
        self.assertEqual((saved, roots), ((), ()))
        # Fresh saved attachment within 24h is still returned for pure wake-up fallback.
        fresh_at = time.time() - 60
        projects.update(self.state, PID, lambda r: r.update(
            relayed=[{"message_id": "om_r_new", "text": "新图", "at": fresh_at, "job": "j_new", "steer": False,
                      "attachments": attachment_dicts([ListedAttachment("image", "新图", str(img1))])}],
        ))
        saved_fresh, _ = butler_topics.lead_saved_attachments(self.state, PID, "lead-job")
        self.assertEqual(len(saved_fresh), 1)

    def test_relayed_dedup_clip_receipt_newlines_and_state_pack_origin_pointers(self):
        owner1 = butler_handoff.Asked(message_id="om_same", said=(("第一条", self.at),), full=("第一条",))
        owner2 = butler_handoff.Asked(message_id="om_same", said=(("第二条", self.at + 5),), full=("第二条",))
        butler_projects.relayed(self.state, PID, owner1, "job-a", steer=False)
        butler_projects.relayed(self.state, PID, owner2, "job-b", steer=True)
        relayed = self.reload().get("relayed") or []
        self.assertEqual(len(relayed), 2)

        multi = "第一段要求   很多空格\n第二段要求\n（原话全文见 /tmp/origin-request.md）"
        clipped = project_lead.clip_receipt(multi, limit=200)
        self.assertIn("第一段要求 很多空格\n第二段要求", clipped)

        req_file = self.state / "projects" / PID / "origin-request.md"
        req_file.parent.mkdir(parents=True, exist_ok=True)
        req_file.write_text("完整原文第一行\n完整原文第二行", encoding="utf-8")
        att_path = str(self.state / "incoming_media" / "spec.pdf")
        projects.update(self.state, PID, lambda r: r.update(
            origin={"kind": "direct", "text": "摘要", "request_file": str(req_file),
                    "attachments": attachment_dicts([ListedAttachment("file", "spec.pdf", att_path)])},
        ))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-pack-1", full=True)
        self.assertIn("原始需求与转交留底", pack)
        self.assertIn(str(req_file), pack)
        self.assertIn(att_path, pack)

    def test_unreadable_full_text_file_logs_warning_and_marks_incomplete_context(self):
        self.assertEqual(projects.read_full_text_file(""), "")
        missing = str(self.state / "projects" / PID / "missing-origin-request.md")
        with self.assertLogs("covey.core.projects", level="WARNING") as logs:
            self.assertIsNone(projects.read_full_text_file(missing))
        self.assertTrue(any("project full-text file unreadable" in line for line in logs.output))

        record = {
            **self.reload(),
            "origin": {"kind": "direct", "text": "截短后的开头摘要…", "request_file": missing, "topic_id": THREAD},
        }
        with self.assertLogs("covey.core.projects", level="WARNING"):
            asked = butler_topics._origin_asked(self.state, record)
        self.assertIn("读取失败", asked.words)
        self.assertIn("内容不完整", asked.words)
        self.assertIn("截短后的开头摘要…", asked.words)

        with self.assertLogs("covey.core.projects", level="WARNING"):
            started = projects_app.Projects.started(self.state, record)
        self.assertIn("读取失败", started)
        self.assertNotIn(f"（原话全文见 {missing}）", started)

        with self.assertLogs("covey.core.projects", level="WARNING"):
            handover = projects_app.Projects.handover(self.state, record)
        self.assertIn("读取失败", handover)
        self.assertNotIn(f"（原话全文见 {missing}）", handover)


class AttachmentPassthroughRegressionTest(ToolsCase):
    """End-to-end regressions for lead attachment fallback, per-topic deduplication, inline-path redaction,
    fresh-session history isolation, held-note/feedback/web boundaries."""

    def setUp(self):
        super().setUp()
        self.at = time.time() - 120
        enter_context(self, mock.patch.dict(os.environ, {topic_first.SWITCH: "1"}))

    def lead_turn(self, message_id, *, key="lead-job", prompt="原始指令", user_text="原始指令", **fields):
        import datetime as _dt

        raw_at = fields.pop("created_at", self.at)
        created_at = (_dt.datetime.fromtimestamp(raw_at, tz=_dt.timezone.utc).isoformat()
                      if isinstance(raw_at, (int, float)) else raw_at)
        write_job(self.state, key, message_id=message_id, topic_id=LEAD, chat_id=CHAT, job_id=10,
                  user_text=user_text, prompt_text=prompt, created_at=created_at, **fields)

    def make_media(self, topic_id, *names) -> list[ListedAttachment]:
        media = self.state / "topics" / topic_id / "incoming_media"
        media.mkdir(parents=True, exist_ok=True)
        out = []
        for name in names:
            path = media / name
            path.write_bytes(b"\x89PNG fake-" + name.encode("utf-8"))
            out.append(ListedAttachment("image", name, str(path)))
        return out

    def test_follow_up_project_topic_send_dedups_already_delivered_images(self):
        from covey.core.attachments import native_image_attachments

        shots = self.make_media(butler.butler_topic_id(CHAT), *(f"om_k-{i}.png" for i in range(1, 7)))
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_k", said=(("看这六张图修页面", self.at - 60),), full=("看这六张图修页面",)),
            "main-r1", steer=False, items=shots,
        )
        # Round 1: explicit attachments=["all"] on wake-up opens member topic -> receives all 6 images once.
        self.lead_turn(f"lead-{PID}-1", key="lead-wake-1", prompt="[Bridge 唤醒]", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE))
        ans1 = self.tool("project_topic_start", job="lead-wake-1", request_id="m1",
                         title="修页面", prompt="按六张图排查并修复", workspace="project", why="复现界面问题",
                         attachments=["all"])
        self.assertTrue(ans1["ok"], ans1)
        job1 = self.job("m1")
        self.assertIn("附件：图片 6 张", job1.user_text)
        self.assertEqual(len(native_image_attachments(job1.prompt_text, job1.history_path.parent / "incoming_media",
                                                      state_dir=self.state)), 6)
        self.app.runtime.unregister_reply_job(job1)
        write_job(self.state, job1.message_id, topic_id=ans1["data"]["topic_id"], chat_id=CHAT, status="done",
                  prompt_text=job1.prompt_text, user_text=job1.user_text, created_at=self.at + 10)

        # Round 2 & Round 3: later wake-ups follow up without attachments (or with ["all"]) -> 0 duplicate images.
        for idx, extra_args in ((2, {}), (3, {"attachments": ["all"]})):
            wkey = f"lead-wake-{idx}"
            self.lead_turn(f"lead-{PID}-{idx}", key=wkey, prompt="[Bridge 唤醒]", user_text="[Bridge 唤醒]",
                           turn_source=turn_source.stamp(turn_source.WAKE))
            ans = self.tool("project_topic_send", job=wkey, request_id=f"m{idx}",
                            thread=ans1["data"]["label"], text=f"第 {idx} 轮补充检查", **extra_args)
            self.assertTrue(ans["ok"], ans)
            nxt = self.job(f"m{idx}")
            self.assertNotIn("附件：", nxt.user_text)
            self.assertNotIn("收到的附件", nxt.prompt_text)
            self.assertEqual(native_image_attachments(nxt.prompt_text, nxt.history_path.parent / "incoming_media",
                                                      state_dir=self.state), [])
            self.app.runtime.unregister_reply_job(nxt)
            write_job(self.state, nxt.message_id, topic_id=ans1["data"]["topic_id"], chat_id=CHAT, status="done",
                      prompt_text=nxt.prompt_text, user_text=nxt.user_text, created_at=self.at + 10 * idx)

        # A brand-new topic opened on wake-up without attachments does NOT implicitly pull the 6 images;
        # passing attachments=["all"] explicitly delivers them once.
        fresh_no_att = self.tool("project_topic_start", job="lead-wake-3", request_id="m-fresh-none",
                                 title="纯文巡检", prompt="检查日志", workspace="project", why="独立检查")
        self.assertTrue(fresh_no_att["ok"], fresh_no_att)
        self.assertNotIn("收到的附件", self.job("m-fresh-none").prompt_text)
        fresh = self.tool("project_topic_start", job="lead-wake-3", request_id="m-fresh",
                          title="另开验收", prompt="照图做验收", workspace="project", why="独立验收",
                          attachments=["all"])
        self.assertTrue(fresh["ok"], fresh)
        self.assertIn("附件：图片 6 张", self.job("m-fresh").user_text)

        # Explicit attachments=["图片 1"] on project_topic_send still honors the lead's explicit request.
        explicit = self.tool("project_topic_send", job="lead-wake-3", request_id="m-explicit",
                             thread=ans1["data"]["label"], text="再核对第一张图", attachments=["图片 1"])
        self.assertTrue(explicit["ok"], explicit)
        self.assertIn("附件：图片 1 张", self.job("m-explicit").user_text)

    def test_non_wake_pure_text_and_newer_owner_turns_never_resurrect_old_images(self):
        old_shots = self.make_media(butler.butler_topic_id(CHAT), "om_old-1.png", "om_old-2.png")
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_old", said=(("旧截图需求", self.at - 60),), full=("旧截图需求",)),
            "main-old", steer=False, items=old_shots,
        )
        # 1. Non-wake pure-text direct owner turn -> must NOT fall back to old_shots.
        self.lead_turn("om_direct_text", key="lead-direct-text", prompt="改一下超时配置", user_text="改一下超时配置",
                       created_at=self.at - 10)
        ans_direct = self.tool("project_topic_start", job="lead-direct-text", request_id="d1",
                               title="改超时", prompt="修改超时参数", workspace="project", why="纯文字新需求")
        self.assertTrue(ans_direct["ok"], ans_direct)
        self.assertNotIn("收到的附件", self.job("d1").prompt_text)

        # 2. Subsequent wake-up after that newer pure-text direct owner turn -> latest owner input has no images -> 0 images.
        self.lead_turn(f"lead-{PID}-5", key="lead-wake-after-text", prompt="[Bridge 唤醒]", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE), created_at=self.at)
        ans_wake_text = self.tool("project_topic_start", job="lead-wake-after-text", request_id="d2",
                                  title="补测超时", prompt="补超时单测", workspace="project", why="跟进纯文字需求")
        self.assertTrue(ans_wake_text["ok"], ans_wake_text)
        self.assertNotIn("收到的附件", self.job("d2").prompt_text)

        # 3. Newer direct owner turn WITH a new image -> omitted attachments on subsequent wake-up stays empty,
        # while explicit attachments=["all"] carries ONLY that new image, not old_shots.
        new_shot = self.make_media(LEAD, "om_new-1.png")[0]
        self.lead_turn("om_direct_img", key="lead-direct-img",
                       prompt=f"看这张新图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{new_shot.path}`",
                       user_text="看这张新图\n附件：图片 1 张", created_at=self.at + 20)
        self.lead_turn(f"lead-{PID}-6", key="lead-wake-after-new-img", prompt="[Bridge 唤醒]", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE), created_at=self.at + 30)
        ans_default = self.tool("project_topic_start", job="lead-wake-after-new-img", request_id="d3-omit",
                                title="不带图跟进", prompt="只核对状态", workspace="project", why="跟进状态")
        self.assertTrue(ans_default["ok"], ans_default)
        self.assertNotIn("收到的附件", self.job("d3-omit").prompt_text)
        ans_new = self.tool("project_topic_start", job="lead-wake-after-new-img", request_id="d3",
                            title="按新图修", prompt="按新截图修改", workspace="project", why="跟进新图",
                            attachments=["all"])
        self.assertTrue(ans_new["ok"], ans_new)
        self.assertIn(new_shot.path, self.job("d3").prompt_text)
        self.assertNotIn(old_shots[0].path, self.job("d3").prompt_text)

        # 4. Newer pure-text relayed entry supersedes older image -> even explicit attachments=["all"] gets 0 images.
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_relayed_text", said=(("不用图了改文档", self.at + 40),),
                                 full=("不用图了改文档",)),
            "main-text", steer=False, items=(),
        )
        self.lead_turn(f"lead-{PID}-7", key="lead-wake-after-relayed-text", prompt="[Bridge 唤醒]",
                       user_text="[Bridge 唤醒]", turn_source=turn_source.stamp(turn_source.WAKE), created_at=self.at + 50)
        ans_rt = self.tool("project_topic_start", job="lead-wake-after-relayed-text", request_id="d4",
                           title="改文档", prompt="更新文档", workspace="project", why="纯文字转交",
                           attachments=["all"])
        self.assertTrue(ans_rt["ok"], ans_rt)
        self.assertNotIn("收到的附件", self.job("d4").prompt_text)

    def test_mid_wake_pure_text_steer_suppresses_old_fallback_and_retry_keeps_steer_images(self):
        old_shot = self.make_media(butler.butler_topic_id(CHAT), "om_old-1.png")[0]
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_old", said=(("旧图", self.at - 60),), full=("旧图",)),
            "main-old", steer=False, items=[old_shot],
        )
        # Mid-wake pure-text steer suppresses old fallback.
        self.lead_turn(f"lead-{PID}-8", key="lead-wake-steered", prompt="[Bridge 唤醒]", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE), created_at=self.at)
        save_delivery(delivery_path(self.state, LEAD, "om_mid_text"),
                      {"status": "sent", "text": "顺便只改文案", "topic_id": LEAD, "chat_id": CHAT, "job_id": 10,
                       "job_key": "lead-wake-steered", "mid": "om_mid_text", "saved_at": self.at + 5})
        ans = self.tool("project_topic_start", job="lead-wake-steered", request_id="sw1",
                        title="改文案", prompt="只改文案", workspace="project", why="唤醒中补充纯文字")
        self.assertTrue(ans["ok"], ans)
        self.assertNotIn(old_shot.path, self.job("sw1").prompt_text)

        # Auto-retry preserves a mid-run steer image from the failed origin attempt.
        steer_shot = self.make_media(LEAD, "om_steer-1.png")[0]
        origin_key = job_key("om_orig", 21)
        write_job(self.state, origin_key, message_id="om_orig", topic_id=LEAD, chat_id=CHAT, job_id=21,
                  user_text="先查一下", prompt_text="先查一下", status="failed", auto_retry_state="queued",
                  created_at=self.at + 10)
        save_delivery(delivery_path(self.state, LEAD, "om_steer_img"),
                      {"status": "sent", "text": f"补一张图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{steer_shot.path}`",
                       "topic_id": LEAD, "chat_id": CHAT, "job_id": 21, "job_key": origin_key,
                       "mid": "om_steer_img", "saved_at": self.at + 15})
        retry_key = job_key("retry-21", 22)
        write_job(self.state, retry_key, message_id="retry-21", topic_id=LEAD, chat_id=CHAT, job_id=22,
                  user_text="先查一下", prompt_text="先查一下", retry_of=origin_key, created_at=self.at + 20)
        ans_retry = self.tool("project_topic_start", job=retry_key, request_id="rt1",
                              title="带图重试", prompt="按补充图修", workspace="project", why="自动重试保留补充图")
        self.assertTrue(ans_retry["ok"], ans_retry)
        self.assertIn(steer_shot.path, self.job("rt1").prompt_text)

    def test_inline_forward_paths_redacted_in_quotes_relayed_and_supplements(self):
        from covey.app.web import web_images
        from covey.core.attachments import native_image_attachments

        fwd = self.make_media(butler.butler_topic_id(CHAT), "om_fwd-1.png")[0]
        raw_prompt = "\n".join(("请看转发里的图", "", "回复上下文：", "合并转发消息，共 1 条记录。",
                                "[1] 发送者：user", f"[图片: {fwd.path}]"))
        bkey = "butler-fwd-1"
        write_job(self.state, bkey, message_id="om_fwd_top", topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT,
                  job_id=30, user_text="请看转发里的图", prompt_text=raw_prompt, created_at=self.at)
        owner = butler_handoff.asked(self.state, bkey)
        self.assertEqual([item.path for item in owner.attachments], [fwd.path])
        self.assertNotIn(fwd.path, owner.model_words)
        self.assertIn("[图片]", owner.model_words)

        butler_projects.relayed(self.state, PID, owner, "main-fwd", steer=False, items=owner.attachments)
        relayed_row = self.reload()["relayed"][-1]
        self.assertNotIn(fwd.path, relayed_row.get("text", ""))
        self.assertNotIn(fwd.path, relayed_row.get("full", ""))

        # Explicit attachments=[] must NOT leak the inline path through LEAD_QUOTE / MATERIAL_HEAD.
        self.lead_turn(f"lead-{PID}-9", key="lead-wake-fwd", prompt="[Bridge 唤醒]", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE), created_at=self.at + 10)
        ans = self.tool("project_topic_start", job="lead-wake-fwd", request_id="nf1",
                        title="只看文字", prompt="只核对转发文字", workspace="project", why="排除转发图", attachments=[])
        self.assertTrue(ans["ok"], ans)
        prompt = self.job("nf1").prompt_text
        self.assertNotIn(fwd.path, prompt)
        self.assertEqual(native_image_attachments(prompt, self.job("nf1").history_path.parent / "incoming_media",
                                                  state_dir=self.state), [])
        self.assertEqual(web_images.listed(prompt), "")

        # Merged-forward supplement must not leak local paths into owner.words (cards/history).
        save_delivery(delivery_path(self.state, butler.butler_topic_id(CHAT), "om_sup_fwd"),
                      {"status": "sent", "text": f"合并转发消息，共 2 条记录。\n[1] user\n[图片: {fwd.path}]",
                       "topic_id": butler.butler_topic_id(CHAT), "chat_id": CHAT, "job_id": 30,
                       "job_key": bkey, "mid": "om_sup_fwd", "saved_at": self.at + 5})
        with_sup = butler_handoff.asked(self.state, bkey)
        self.assertNotIn(fwd.path, with_sup.words)
        self.assertIn("[合并转发 2 条]", with_sup.words)
        # Cross-message duplicate attachment path is deduplicated in owner.attachments.
        self.assertEqual(len(with_sup.attachments), 1)

    def test_handover_words_requeue_next_choice_error_held_feedback_and_held_for_question(self):
        from covey.app.answers import answer_message

        # 1. handover_words stops at non-quoted tail (does not swallow background/attachments/BACK_NOTE).
        prompt = butler_asks.butler_prompt(
            "↪ T12 转给管家\n你在 T12 说：开头\nT12 转交说明：请建专项", "T12", "第一行\n第二行",
            items=[ListedAttachment("image", "", "/s/incoming_media/a.png")], background="内部背景", back=True,
        )
        self.assertEqual(butler_topics.handover_words(prompt), "第一行\n第二行")

        # 2. choice_error rejects contradictory ["all", "none"].
        self.assertTrue(butler_handoff.choice_error(["all", "none"]))

        # 3. _supplements excludes requeue_next=True deliveries.
        shot = self.make_media(LEAD, "om_rn-1.png")[0]
        self.lead_turn("om_base", key="lead-rn", prompt="普通问题", user_text="普通问题", created_at=self.at)
        save_delivery(delivery_path(self.state, LEAD, "om_rn"),
                      {"status": "sent", "text": f"未读图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{shot.path}`",
                       "topic_id": LEAD, "chat_id": CHAT, "job_id": 10, "job_key": "lead-rn",
                       "mid": "om_rn", "saved_at": self.at + 5, "requeue_next": True})
        self.assertEqual(butler_handoff.asked(self.state, "lead-rn").attachments, ())

        # 4. answer_message preserves a second pure-image held note with identical summary text.
        rec = {"questions": [{"id": "q1", "question": "怎么改？"}],
               "attachments": f"{ATTACHMENTS_HEADER}\n- 图片 1: `/s/incoming_media/a.png`"}
        notes = [
            {"text": "附件：图片 1 张", "attachments": f"{ATTACHMENTS_HEADER}\n- 图片 1: `/s/incoming_media/a.png`"},
            {"text": "附件：图片 1 张", "attachments": f"{ATTACHMENTS_HEADER}\n- 图片 1: `/s/incoming_media/b.png`"},
        ]
        _, text, _ = answer_message(rec, {"q1": {"answers": ["A"]}}, "附件：图片 1 张", notes)
        self.assertIn("/s/incoming_media/a.png", text)
        self.assertIn("/s/incoming_media/b.png", text)

        # 5. held_for_question forwards attachments from again["prompt"] to hold().
        from covey.app.steer.steering import Steering
        captured = []
        claude_app = self.app.apps["claude"]
        steering = Steering(
            claude_app.harness, runtime=claude_app.runtime, messenger=claude_app.messenger, cards=claude_app.cards,
            record_job_state=lambda *a, **kw: None, enqueue_chat_job=lambda *a, **kw: None,
            hold=lambda ctx, content, chat, mid, source, attachments="": captured.append((content, attachments)) or True,
        )
        dpath = delivery_path(self.state, THREAD, "main-h1")
        drec = {"status": "sent", "topic_id": THREAD, "chat_id": CHAT, "mid": "main-h1", "token": "tok123",
                "requeue": {"topic": True, "text": "修一下\n附件：图片 1 张",
                            "prompt": f"修一下\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{shot.path}`"}}
        save_delivery(dpath, drec)
        self.assertTrue(steering.held_for_question(SimpleNamespace(topic_id=THREAD), CHAT, dpath, drec))
        self.assertEqual(len(captured), 1)
        self.assertIn(shot.path, captured[0][1])

    def test_web_single_question_answer_keeps_paths_out_of_answer_field_and_say_collab_keeps_files(self):
        from covey.app.answers import ATTACHMENTS
        from covey.app.web.web_ops import Ops

        shot = self.make_media(THREAD, "web-0123456789abcdef-shot.png")[0]
        block = f"{ATTACHMENTS_HEADER}\n- 图片 1: `{shot.path}`"
        tok = "a" * 16
        write_json(self.state / "questions" / f"{tok}.json", {
            "token": tok, "topic_id": THREAD, "chat_id": CHAT, "job_id": 50, "job_key": "k50",
            "status": "pending", "blocking": True, "display_pending": False, "created_at": self.at,
            "question_message_id": "om_q50",
            "questions": [{"id": "q0", "question": "要哪张？"}],
        })
        submitted = []
        fake_app = SimpleNamespace(
            questions=SimpleNamespace(submit_answer=lambda ctx, chat, token, fields, mid, **kw: submitted.append(fields)),
        )
        ops = Ops.__new__(Ops)
        ops.env = SimpleNamespace(state_dir=self.state)
        ops.topic = lambda state, chat, topic: (fake_app, SimpleNamespace(topic_id=topic))
        ops.web_by = lambda row: None
        ops.answer_with_words(self.state, CHAT, THREAD, {"op_id": "op1"}, "按这张改", attachments=block)
        self.assertEqual(len(submitted), 1)
        self.assertEqual(submitted[0]["answer_0"], "按这张改")
        self.assertEqual(submitted[0][ATTACHMENTS], block)
        self.assertNotIn(shot.path, submitted[0]["answer_0"])

        # Pure-attachment answer falls back to scrubbed summary in answer_0, keeping raw path in ATTACHMENTS only.
        ops.answer_with_words(self.state, CHAT, THREAD, {"op_id": "op2"}, "", attachments=block)
        self.assertEqual(submitted[1]["answer_0"], "附件：图片 1 张")
        self.assertEqual(submitted[1][ATTACHMENTS], block)

        # say_collab attaches uploaded files before calling gateway.start.
        collab_calls = []
        ops.picked = lambda p: ["t_helper"]
        ops.quoted_collab = lambda p: ""
        ops.collab_ready = lambda: SimpleNamespace(
            start=lambda ctx, chat, root, integrator, asks, **kw: collab_calls.append((root, asks)) or {"ok": True},
        )
        ops.collab_ctx = lambda state, chat, owner: SimpleNamespace(topic_id=owner)
        ops.attach = lambda state, topic, text, files: f"{text}\n\n{block}"
        fake_route = SimpleNamespace(to="collab", reason="", owner=THREAD, helpers=("t_helper",), collab="")
        with mock.patch("covey.app.collab.collab_checks.participant", side_effect=lambda s, c, k: SimpleNamespace(key=k)), \
                mock.patch("covey.app.collab.collab_checks.label", return_value="T9"), \
                mock.patch("covey.core.collab.route", return_value=fake_route):
            ops.say_collab(self.state, CHAT, {"topic_key": THREAD, "op_id": "op3"},
                           {"text": "帮我看图", "to": ["t_helper"],
                            "files": [{"id": "0" * 16, "name": "shot.png", "mime": "image/png"}]})
        self.assertEqual(len(collab_calls), 1)
        self.assertIn(shot.path, collab_calls[0][0]["words"])
        self.assertIn(shot.path, collab_calls[0][1][0]["question"])

    def test_web_say_collab_passes_reuse_ids_on_router_and_collab_paths(self):
        from covey.app.web.web_ops import Ops
        from covey.core import collab

        reuse_id = "0123456789abcdef0123456789abcdef"
        shot = self.make_media(THREAD, "web-reused-shot.png")[0]
        block = f"{ATTACHMENTS_HEADER}\n- 图片 1: `{shot.path}`"

        ops = Ops.__new__(Ops)
        ops.env = SimpleNamespace(state_dir=self.state)
        ops.picked = lambda p: ["t_helper"]
        ops.quoted_collab = lambda p: ""
        ops.collab_ctx = lambda state, chat, owner: SimpleNamespace(topic_id=owner)

        # 1. collab.ROUTER branch forwards reuse_ids to tell_butler via attach().
        attach_calls = []
        butler_calls = []
        ops.attach = lambda state, topic, text, files, *, reuse_ids=(): (
            attach_calls.append((topic, files, list(reuse_ids))) or f"{text}\n\n{block}"
        )
        ops.tell_butler = lambda chat, row, text: butler_calls.append(text) or "已交给管家"
        ops.collab_ready = lambda: SimpleNamespace()
        router_route = SimpleNamespace(to=collab.ROUTER, reason="", owner="", helpers=("t_helper",), collab="")
        with (mock.patch("covey.app.collab.collab_checks.participant", side_effect=lambda s, c, k: SimpleNamespace(key=k)),
              mock.patch("covey.app.collab.collab_checks.label", return_value="T9"),
              mock.patch("covey.core.collab.route", return_value=router_route)):
            ops.say_collab(self.state, CHAT, {"topic_key": THREAD, "op_id": "op_r1"},
                           {"text": "帮我看看旧图", "to": ["t_helper"], "reuse_images": [reuse_id]})
        self.assertEqual(len(attach_calls), 1)
        self.assertEqual(attach_calls[0][1], [])
        self.assertEqual(attach_calls[0][2], [reuse_id])
        self.assertEqual(len(butler_calls), 1)
        self.assertIn(shot.path, butler_calls[0])

        # 2. Direct collaboration branch attaches reuse_ids even without new uploaded files.
        attach_calls.clear()
        collab_calls = []
        ops.collab_ready = lambda: SimpleNamespace(
            start=lambda ctx, chat, root, integrator, asks, **kw: collab_calls.append((root, asks)) or {"ok": True},
        )
        collab_route = SimpleNamespace(to="collab", reason="", owner=THREAD, helpers=("t_helper",), collab="")
        with (mock.patch("covey.app.collab.collab_checks.participant", side_effect=lambda s, c, k: SimpleNamespace(key=k)),
              mock.patch("covey.app.collab.collab_checks.label", return_value="T9"),
              mock.patch("covey.core.collab.route", return_value=collab_route)):
            ops.say_collab(self.state, CHAT, {"topic_key": THREAD, "op_id": "op_c1"},
                           {"text": "复用旧图问协作", "to": ["t_helper"], "reuse_images": [reuse_id]})
        self.assertEqual(len(attach_calls), 1)
        self.assertEqual(attach_calls[0][2], [reuse_id])
        self.assertEqual(len(collab_calls), 1)
        self.assertIn(shot.path, collab_calls[0][0]["words"])
        self.assertIn(shot.path, collab_calls[0][1][0]["question"])

    def test_wake_fallback_wildcard_all_started_interrupted_held_notes_and_single_asked_call(self):
        from covey.core.attachments import native_image_attachments

        shots = self.make_media(butler.butler_topic_id(CHAT), "om_p1-1.png", "om_p1-2.png")
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_p1", said=(("看两张图", self.at - 60),), full=("看两张图",)),
            "main-p1", steer=False, items=shots,
        )
        self.lead_turn(f"lead-{PID}-1", key="lead-p1-1", prompt="[Bridge 唤醒]", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE))
        ans1 = self.tool("project_topic_start", job="lead-p1-1", request_id="p1-open",
                         title="首轮修图", prompt="按图修", workspace="project", why="核对", attachments=["all"])
        self.assertTrue(ans1["ok"], ans1)
        job1 = self.job("p1-open")
        tid = ans1["data"]["topic_id"]
        self.app.runtime.unregister_reply_job(job1)

        # 1. Interrupted turn that ALREADY started executing (backend_started set) counts as seen.
        write_job(self.state, job1.message_id, topic_id=tid, chat_id=CHAT, status="interrupted",
                  timings={"backend_started": self.at + 5}, prompt_text=job1.prompt_text, user_text=job1.user_text)
        self.lead_turn(f"lead-{PID}-2", key="lead-p1-2", prompt="[Bridge 唤醒]", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE))
        ans_all = self.tool("project_topic_send", job="lead-p1-2", request_id="p1-all",
                            thread=ans1["data"]["label"], text="继续修", attachments=["all"])
        self.assertTrue(ans_all["ok"], ans_all)
        self.assertNotIn("收到的附件", self.job("p1-all").prompt_text)
        self.assertEqual(native_image_attachments(self.job("p1-all").prompt_text,
                                                  self.job("p1-all").history_path.parent / "incoming_media",
                                                  state_dir=self.state), [])

        # 2. Failed turn that NEVER started does NOT count as seen, UNLESS a pending held-note already holds those images.
        ans2 = self.tool("project_topic_start", job="lead-p1-1", request_id="p1-open2",
                         title="另一话题", prompt="再看", workspace="project", why="对照", attachments=[])
        tid2 = ans2["data"]["topic_id"]
        job2 = self.job("p1-open2")
        self.app.runtime.unregister_reply_job(job2)
        write_job(self.state, job2.message_id, topic_id=tid2, chat_id=CHAT, status="failed",
                  prompt_text=job1.prompt_text, user_text=job1.user_text)
        # No backend_started / session_id -> not seen yet, wait: add a pending held note holding the 2 images.
        write_json(self.state / "held-notes" / "hn1.json", {
            "token": "hn1", "topic_id": tid2, "chat_id": CHAT, "status": "held", "text": "已有补充",
            "attachments": "\n".join(butler_handoff.attachment_block(shots)),
        })
        ans_hn = self.tool("project_topic_send", job="lead-p1-2", request_id="p1-hn",
                           thread=ans2["data"]["label"], text="再加一句", attachments=["all"])
        self.assertTrue(ans_hn["ok"], ans_hn)
        self.assertNotIn("收到的附件", self.job("p1-hn").prompt_text)

        # 3. Performance: with 8 historical direct owner turns in lead topic, lead_saved_attachments calls asked() at most once.
        for n in range(8):
            self.lead_turn(f"om_hist_{n}", key=f"lead-hist-{n}", prompt=f"历史消息 {n}", user_text=f"历史消息 {n}",
                           created_at=self.at + 10 + n)
        real_asked = butler_handoff.asked
        with mock.patch.object(butler_handoff, "asked", wraps=real_asked) as spy:
            res_att, _ = butler_topics.lead_saved_attachments(self.state, PID, "lead-p1-2")
            self.assertEqual(res_att, ())
            self.assertEqual(spy.call_count, 1)

        # 4. Cross-turn image merge into an existing topic only sends the new image, skipping already-delivered ones.
        img_old, img_new = self.make_media(LEAD, "merge-old.png", "merge-new.png")
        projects.update(self.state, PID, lambda r: r.update(
            relayed=[{"message_id": "om_m1", "text": "先看旧图", "at": self.at + 50, "job": "jm1", "steer": False,
                      "attachments": attachment_dicts([img_old])}],
        ))
        self.lead_turn("om_merge_new", key="lead-merge-new", user_text="补发新图", created_at=self.at + 60,
                       prompt=f"补发新图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{img_new.path}`")
        ans_init = self.tool("project_topic_start", job="lead-p1-1", request_id="m-init", title="先收旧图",
                             prompt="先处理旧图", workspace="project", why="复核", attachments=[])
        tid_m = ans_init["data"]["topic_id"]
        job_m = self.job("m-init")
        self.app.runtime.unregister_reply_job(job_m)
        write_job(self.state, job_m.message_id, topic_id=tid_m, chat_id=CHAT, status="done",
                  prompt_text=f"先处理旧图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{img_old.path}`", user_text="先处理旧图")
        ans_send = self.tool("project_topic_send", job="lead-merge-new", request_id="m-send",
                             thread=ans_init["data"]["label"], text="把新图一起核对")
        self.assertTrue(ans_send["ok"], ans_send)
        sent_prompt = self.job("m-send").prompt_text
        self.assertIn(img_new.path, sent_prompt)
        self.assertNotIn(img_old.path, sent_prompt)

    def test_asked_chain_multi_hop_with_mid_run_steer_keeps_part_id_and_never_crashes(self):
        """Retried butler turns with mid-run supplements merge via part.id without AttributeError across handed() and project_send."""
        butler_tid = butler.butler_topic_id(CHAT)
        hop1_img, hop2_img, hop3_img = self.make_media(butler_tid, "hop1.png", "hop2.png", "hop3.png")
        write_job(self.state, "bh-1", message_id="om_bh_orig", topic_id=butler_tid, chat_id=CHAT, job_id=301,
                  user_text="先查日志", prompt_text=f"先查日志\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{hop1_img.path}`",
                  status="failed", created_at=self.at)
        write_job(self.state, "bh-2", message_id="retry-301", topic_id=butler_tid, chat_id=CHAT, job_id=302,
                  user_text="先查日志", prompt_text=f"先查日志\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{hop1_img.path}`",
                  status="failed", retry_of="bh-1", created_at=self.at + 10)
        save_delivery(delivery_path(self.state, butler_tid, "om_bh2_steer"),
                      {"status": "sent", "text": f"补第二张图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{hop2_img.path}`",
                       "topic_id": butler_tid, "chat_id": CHAT, "job_id": 302, "job_key": "bh-2",
                       "mid": "om_bh2_steer", "saved_at": self.at + 15})
        write_job(self.state, "bh-3", message_id="retry-302", topic_id=butler_tid, chat_id=CHAT, job_id=303,
                  user_text="先查日志", prompt_text=f"先查日志\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{hop1_img.path}`",
                  status="running", retry_of="bh-2", created_at=self.at + 20)
        save_delivery(delivery_path(self.state, butler_tid, "om_bh3_steer"),
                      {"status": "sent", "text": f"再补第三张\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{hop3_img.path}`",
                       "topic_id": butler_tid, "chat_id": CHAT, "job_id": 303, "job_key": "bh-3",
                       "mid": "om_bh3_steer", "saved_at": self.at + 25})

        merged = butler_topics._asked_chain(self.state, "bh-3")
        self.assertEqual(merged.message_id, "om_bh_orig")
        self.assertEqual(merged.ids, ("om_bh_orig", "om_bh2_steer", "om_bh3_steer"))
        self.assertEqual([part.id for part in merged.parts], ["om_bh_orig", "om_bh2_steer", "om_bh3_steer"])
        self.assertEqual([item.path for item in merged.attachments], [hop1_img.path, hop2_img.path, hop3_img.path])

        # message_refusal accepts message=2 (mid-run steer on intermediate hop) and handed() succeeds cleanly.
        req_msg2 = SimpleNamespace(id="r-bh-m2", job_key="bh-3", args={"message": 2})
        self.assertEqual(butler_topics.message_refusal(self.env, req_msg2), "")
        owner_m2, items_m2 = butler_topics.handed(self.env, req_msg2, SimpleNamespace(topic_id="brand-new-topic"))
        self.assertEqual(owner_m2.message_id, "om_bh2_steer")
        self.assertEqual([item.path for item in items_m2], [hop2_img.path])

        # project_send on retried butler turn runs end-to-end without AttributeError and writes aligned handoff.
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(PID, projects.LEAD), workspace_name="project",
                    workdir=str(self.ctx.default_workdir), workspace_locked=True, harness_locked=True,
                    model="claude-opus-x", effort="medium", model_settings_snapshot=True)
        req_send = butler_requests.Request(id="r-ps-chain", tool="project_send", job_key="bh-3",
                                           args={"pid": PID, "text": "交给负责人看这三张图"}, created_at=self.at + 26)
        ans = butler_projects.project_send(self.env, req_send)
        self.assertTrue(ans["ok"], ans)
        sent_mid = "main-" + butler_opened.request_token(req_send)
        sent_job = self.app.runtime.jobs.find(0, sent_mid)
        self.assertIsNotNone(sent_job)
        self.assertEqual([entry["path"] for entry in sent_job.handoff["attachments"]],
                         [hop1_img.path, hop2_img.path, hop3_img.path])

        # Repeating project_send to the same lead without explicit attachments skips all 3 already-delivered images.
        self.app.runtime.unregister_reply_job(sent_job)
        write_job(self.state, sent_mid, topic_id=LEAD, chat_id=CHAT, status="done",
                  prompt_text=sent_job.prompt_text, user_text=sent_job.user_text,
                  handoff=sent_job.handoff, created_at=self.at + 30)
        req_send2 = butler_requests.Request(id="r-ps-dedup", tool="project_send", job_key="bh-3",
                                            args={"pid": PID, "text": "再催一次进度"}, created_at=self.at + 31)
        ans2 = butler_projects.project_send(self.env, req_send2)
        self.assertTrue(ans2["ok"], ans2)
        sent_job2 = self.app.runtime.jobs.find(0, "main-" + butler_opened.request_token(req_send2))
        self.assertEqual(sent_job2.handoff["attachments"], [])
        self.assertNotIn("收到的附件", sent_job2.prompt_text)

    def test_pure_wake_omitted_attachments_never_pulls_old_images_or_writes_att_dispatched(self):
        """Pure wake-up without attachments never pulls historical images and never writes att_dispatched or bumps updated_at."""
        old_img = self.make_media(butler.butler_topic_id(CHAT), "om_pure-1.png")[0]
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_pure", said=(("旧图需求", self.at - 60),), full=("旧图需求",)),
            "main-pure", steer=False, items=[old_img],
        )
        before_rec = self.reload()
        before_updated = before_rec.get("updated_at")
        self.assertNotIn("att_dispatched", before_rec)

        self.lead_turn(f"lead-{PID}-pw1", key="lead-pw1", prompt="[Bridge 唤醒]", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE), created_at=self.at)

        # Direct handed() calls (both omitted and explicit attachments=["all"]) must never write projects/<id>.json or
        # bump updated_at or create att_dispatched.
        with mock.patch.object(projects, "update", side_effect=AssertionError("handed() must not write project record")):
            _, omit_items = butler_topics.handed(
                self.env, SimpleNamespace(id="h-omit", job_key="lead-pw1", args={}), SimpleNamespace(topic_id="t-h1"))
            self.assertEqual(omit_items, [])
            _, exp_items = butler_topics.handed(
                self.env, SimpleNamespace(id="h-exp", job_key="lead-pw1", args={"attachments": ["all"]}),
                SimpleNamespace(topic_id="t-h2"))
            self.assertEqual([item.path for item in exp_items], [old_img.path])
        after_handed = self.reload()
        self.assertNotIn("att_dispatched", after_handed)
        self.assertEqual(after_handed.get("updated_at"), before_updated)

        ans_omit = self.tool("project_topic_start", job="lead-pw1", request_id="pw-omit",
                             title="纯唤醒巡检", prompt="检查测试状态", workspace="project", why="唤醒巡检")
        self.assertTrue(ans_omit["ok"], ans_omit)
        self.assertNotIn(old_img.path, self.job("pw-omit").prompt_text)
        self.assertEqual(self.job("pw-omit").handoff["attachments"], [])
        self.assertNotIn("att_dispatched", self.reload())

        # Explicit attachments=["all"] within 24h TTL still falls back and still does not write att_dispatched.
        ans_exp = self.tool("project_topic_start", job="lead-pw1", request_id="pw-exp",
                            title="显式带图", prompt="按图核对", workspace="project", why="显式引用",
                            attachments=["all"])
        self.assertTrue(ans_exp["ok"], ans_exp)
        self.assertIn(old_img.path, self.job("pw-exp").prompt_text)
        self.assertEqual([entry["path"] for entry in self.job("pw-exp").handoff["attachments"]], [old_img.path])
        self.assertNotIn("att_dispatched", self.reload())

        # Pure-text direct steer during a prior wake-up eclipses older images on the next wake-up's lead_saved_attachments.
        save_delivery(delivery_path(self.state, LEAD, "web_mid_txt"),
                      {"status": "sent", "text": "不用看图了改做文档", "topic_id": LEAD, "chat_id": CHAT, "job_id": 10,
                       "job_key": "lead-pw1", "mid": "web_mid_txt", "saved_at": self.at + 5})
        self.lead_turn(f"lead-{PID}-pw2", key="lead-pw2", prompt="[Bridge 唤醒]", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE), created_at=self.at + 10)
        self.assertEqual(butler_topics.lead_saved_attachments(self.state, PID, "lead-pw2")[0], ())
        ans_w2 = self.tool("project_topic_start", job="lead-pw2", request_id="pw-w2",
                           title="纯文字后续", prompt="写文档", workspace="project", why="后续任务",
                           attachments=["all"])
        self.assertTrue(ans_w2["ok"], ans_w2)
        self.assertNotIn(old_img.path, self.job("pw-w2").prompt_text)

        # relayed() records latest part timestamp and pure-image empty_forward marker to eclipse older images.
        prev_img = self.make_media(LEAD, "prev-rel.png")[0]
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_r_old", said=(("旧图", self.at + 100),), full=("旧图",)),
            "main-r-old", steer=False, items=[prev_img],
        )
        sup_img = self.make_media(LEAD, "sup-rel.png")[0]
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_r_empty", said=(("", self.at + 120),), full=("",),
                                 attachments=(sup_img,)),
            "main-r-empty", steer=False, items=(),
        )
        self.assertEqual(butler_topics.lead_saved_attachments(self.state, PID, "lead-after-empty")[0], ())
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_r_multi",
                                 said=(("开头", self.at + 50), ("补充", self.at + 200)),
                                 full=("开头", "补充")),
            "main-r-multi", steer=False, items=(),
        )
        self.assertEqual(self.reload()["relayed"][-1]["at"], self.at + 200)

    def test_delivered_attachment_scan_covers_all_statuses_handoff_and_content_dedup(self):
        """Delivered scan covers held-notes, questions, deliveries full statuses, handoff.attachments, content hash,
        multi-hop lead retries, butler non-lead dedup, and legacy origin/relayed path redaction."""
        b_tid = butler.butler_topic_id(CHAT)
        # 1. Cross-path content-hash dedup across distinct filenames with identical bytes.
        b_media = self.state / "topics" / b_tid / "incoming_media"
        b_media.mkdir(parents=True, exist_ok=True)
        dup_a = b_media / "om_m1-1.png"
        dup_b = b_media / "om_m2-1.png"
        payload = b"\x89PNG-identical-image-payload-123456"
        dup_a.write_bytes(payload)
        dup_b.write_bytes(payload)
        dup_ctx = SimpleNamespace(topic_id="topic-content-dedup")
        write_job(self.state, "prev-dup", topic_id=dup_ctx.topic_id, chat_id=CHAT, status="done",
                  prompt_text=f"先收图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{dup_a}`", user_text="先收图",
                  created_at=self.at + 1)
        self.assertEqual(butler_topics._filter_undelivered(
            self.state, (dup_ctx,), [ListedAttachment("image", "b.png", str(dup_b))]), [])

        # 2. Job record carrying attachment only in structured handoff.attachments (11d054ba) counts as delivered.
        hf_img = self.make_media(LEAD, "hf-only.png")[0]
        hf_ctx = SimpleNamespace(topic_id="topic-handoff-att")
        write_job(self.state, "hf-job", topic_id=hf_ctx.topic_id, chat_id=CHAT, status="done",
                  prompt_text="无内联块的记录", user_text="无内联块",
                  handoff={"v": 1, "kind": "start", "attachments": [{"path": hf_img.path, "at": self.at + 2}]},
                  created_at=self.at + 2)
        self.assertEqual(butler_topics._filter_undelivered(self.state, (hf_ctx,), [hf_img]), [])

        # 3. held-notes full statuses: held/next_round/attached/queued count; withdrawn does NOT.
        empty_ctx = SimpleNamespace(topic_id="topic-no-jobs-yet")
        for status in ("held", "next_round", "attached", "queued"):
            n_img = self.make_media(LEAD, f"hn-{status}.png")[0]
            write_json(self.state / "held-notes" / f"hn-{status}.json", {
                "token": f"hn-{status}", "topic_id": empty_ctx.topic_id, "chat_id": CHAT, "status": status,
                "created_at": self.at + 3, "attachments": "\n".join(butler_handoff.attachment_block([n_img])),
            })
            self.assertEqual(butler_topics._filter_undelivered(self.state, (empty_ctx,), [n_img]), [], status)
        w_img = self.make_media(LEAD, "hn-withdrawn.png")[0]
        write_json(self.state / "held-notes" / "hn-withdrawn.json", {
            "token": "hn-withdrawn", "topic_id": empty_ctx.topic_id, "chat_id": CHAT, "status": "withdrawn",
            "created_at": self.at + 4, "attachments": "\n".join(butler_handoff.attachment_block([w_img])),
        })
        self.assertEqual(butler_topics._filter_undelivered(self.state, (empty_ctx,), [w_img]), [w_img])

        # 4. questions full statuses: submitting/answered/uncertain count; pending/cancelled do NOT.
        for status in ("submitting", "answered", "uncertain"):
            q_img = self.make_media(LEAD, f"q-{status}.png")[0]
            write_json(self.state / "questions" / f"q-{status}.json", {
                "token": f"q-{status}", "topic_id": empty_ctx.topic_id, "chat_id": CHAT, "status": status,
                "answered_at": self.at + 5, "attachments": "\n".join(butler_handoff.attachment_block([q_img])),
            })
            self.assertEqual(butler_topics._filter_undelivered(self.state, (empty_ctx,), [q_img]), [], status)
        for status in ("pending", "cancelled"):
            q_img = self.make_media(LEAD, f"q-{status}.png")[0]
            write_json(self.state / "questions" / f"q-{status}.json", {
                "token": f"q-{status}", "topic_id": empty_ctx.topic_id, "chat_id": CHAT, "status": status,
                "created_at": self.at + 5, "attachments": "\n".join(butler_handoff.attachment_block([q_img])),
            })
            self.assertEqual(butler_topics._filter_undelivered(self.state, (empty_ctx,), [q_img]), [q_img], status)

        # 5. deliveries full statuses: submitting/sent/read/held/uncertain count; refused/target_ended do NOT.
        for status in ("submitting", "sent", "read", "held", "uncertain"):
            d_img = self.make_media(LEAD, f"d-{status}.png")[0]
            save_delivery(delivery_path(self.state, empty_ctx.topic_id, f"mid-{status}"),
                          {"status": status, "text": f"补充\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{d_img.path}`",
                           "topic_id": empty_ctx.topic_id, "chat_id": CHAT, "saved_at": self.at + 6})
            self.assertEqual(butler_topics._filter_undelivered(self.state, (empty_ctx,), [d_img]), [], status)
        ref_img = self.make_media(LEAD, "d-refused.png")[0]
        save_delivery(delivery_path(self.state, empty_ctx.topic_id, "mid-refused"),
                      {"status": "refused", "text": f"拒绝\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{ref_img.path}`",
                       "topic_id": empty_ctx.topic_id, "chat_id": CHAT, "saved_at": self.at + 7})
        self.assertEqual(butler_topics._filter_undelivered(self.state, (empty_ctx,), [ref_img]), [ref_img])

        # 6. Multi-hop retry chain (>2 hops) preserves intermediate attempt's steer image & words.
        mid_img = self.make_media(LEAD, "mid-hop.png")[0]
        write_job(self.state, "hop-1", message_id=f"lead-{PID}-hop", topic_id=LEAD, chat_id=CHAT, job_id=101,
                  user_text="[Bridge 唤醒]", prompt_text="[Bridge 唤醒]", status="failed",
                  turn_source=turn_source.stamp(turn_source.WAKE), created_at=self.at + 10)
        write_job(self.state, "hop-2", message_id="retry-101", topic_id=LEAD, chat_id=CHAT, job_id=102,
                  user_text="[Bridge 唤醒]", prompt_text="[Bridge 唤醒]", status="failed", retry_of="hop-1",
                  created_at=self.at + 20)
        save_delivery(delivery_path(self.state, LEAD, "om_hop2_steer"),
                      {"status": "sent", "text": f"中间补图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{mid_img.path}`",
                       "topic_id": LEAD, "chat_id": CHAT, "job_id": 102, "job_key": "hop-2",
                       "mid": "om_hop2_steer", "saved_at": self.at + 25})
        write_job(self.state, "hop-3", message_id="retry-102", topic_id=LEAD, chat_id=CHAT, job_id=103,
                  user_text="[Bridge 唤醒]", prompt_text="[Bridge 唤醒]", retry_of="hop-2", created_at=self.at + 30)
        hop_atts, _, hop_wake, hop_steered = butler_topics._lead_turn_attachments(self.state, "hop-3")
        self.assertTrue(hop_wake)
        self.assertTrue(hop_steered)
        self.assertEqual([item.path for item in hop_atts], [mid_img.path])
        self.assertIn("中间补图", butler_topics.lead_heard(self.state, "hop-3").words)

        # 7. Butler non-lead handoff deduplicates when attachments is omitted for the same target topic.
        b_shot = self.make_media(b_tid, "butler-dedup.png")[0]
        write_job(self.state, "b-dedup", message_id="om_bd", topic_id=b_tid, chat_id=CHAT, job_id=201,
                  user_text="看图", prompt_text=f"看图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{b_shot.path}`",
                  created_at=self.at + 40)
        req = SimpleNamespace(id="r-bd", job_key="b-dedup", args={})
        t_ctx = SimpleNamespace(topic_id="t-already-saw")
        write_job(self.state, "t-prev", topic_id=t_ctx.topic_id, chat_id=CHAT, status="done",
                  prompt_text=f"旧轮\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{b_shot.path}`", user_text="旧轮",
                  created_at=self.at + 41)
        _, b_carried = butler_topics.handed(self.env, req, t_ctx)
        self.assertEqual(b_carried, [])

        # 8. Legacy origin / relayed text containing inline media paths is redacted on read.
        dirty_rec = {
            **self.reload(),
            "origin": {"kind": "direct", "text": f"看这张 [图片: {b_shot.path}]"},
            "relayed": [{"message_id": "om_dirty", "text": f"历史 [图片: {b_shot.path}]", "at": self.at + 50}],
        }
        self.assertNotIn(b_shot.path, butler_topics._origin_asked(self.state, dirty_rec).words)
        projects.update(self.state, PID, lambda r: r.update(relayed=dirty_rec["relayed"]))
        self.assertNotIn(b_shot.path, butler_topics._latest_project_words(self.state, {"topic_id": LEAD}).words)

    def test_filter_undelivered_caps_historical_stats_and_skips_oversize_files(self):
        """Pure-path matches trigger 0 stats; oversize (>32 MiB) skips history stat/hash; long history caps stat count."""
        from covey.core import attachments as core_attachments

        limit = butler_topics._CONTENT_DEDUP_HISTORY_LIMIT
        total_hist = limit + 20
        hist_ctx = SimpleNamespace(topic_id="topic-long-history")
        media = self.state / "topics" / hist_ctx.topic_id / "incoming_media"
        media.mkdir(parents=True, exist_ok=True)
        hist_files = []
        for idx in range(total_hist):
            fp = media / f"hist-{idx:03d}.png"
            fp.write_bytes(f"unique-content-{idx:03d}-payload".encode("utf-8"))
            hist_files.append(fp)
            write_job(self.state, f"hj-{idx:03d}", topic_id=hist_ctx.topic_id, chat_id=CHAT, job_id=idx + 1,
                      status="done", user_text=f"图 {idx}",
                      prompt_text=f"图 {idx}\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{fp}`",
                      created_at=self.at + idx)

        # 1. Exact path match -> 0 _file_size calls (zero NFS stat RPCs).
        exact_item = ListedAttachment("image", "exact.png", str(hist_files[0]))
        with mock.patch.object(butler_topics, "_file_size", wraps=butler_topics._file_size) as stat_spy:
            self.assertEqual(butler_topics._filter_undelivered(self.state, (hist_ctx,), [exact_item]), [])
        self.assertEqual(stat_spy.call_count, 0)

        # 2. Remaining file over FINGERPRINT_MAX_BYTES -> skips historical stats and skips file_fingerprint.
        big_file = media / "oversize.bin"
        big_file.write_bytes(b"placeholder")
        big_item = ListedAttachment("file", "oversize.bin", str(big_file))
        with (mock.patch.object(butler_topics, "_file_size", return_value=core_attachments.FINGERPRINT_MAX_BYTES + 1) as sz_spy,
              mock.patch.object(core_attachments, "file_fingerprint", side_effect=AssertionError("must not hash oversize"))):
            res_big = butler_topics._filter_undelivered(self.state, (hist_ctx,), [big_item])
        self.assertEqual(res_big, [big_item])
        self.assertEqual(sz_spy.call_count, 1)  # Only the 1 remaining item was stat'd; 0 historical files stat'd.

        # 3. Remaining small file with new path -> caps historical stats at _CONTENT_DEDUP_HISTORY_LIMIT and still
        #    catches a duplicate of the MOST RECENT historical file.
        dup_recent = media / "dup-recent.png"
        dup_recent.write_bytes(hist_files[-1].read_bytes())
        dup_recent_item = ListedAttachment("image", "dup-recent.png", str(dup_recent))
        with mock.patch.object(butler_topics, "_file_size", wraps=butler_topics._file_size) as stat_spy:
            res_recent = butler_topics._filter_undelivered(self.state, (hist_ctx,), [dup_recent_item])
        self.assertEqual(res_recent, [])
        # 1 stat for the remaining item + at most limit stats for recent history (strictly less than 1 + total_hist).
        self.assertEqual(stat_spy.call_count, 1 + limit)

        # 4. Very old historical file past the recency cap is NOT stat'd (bounds NFS RPCs on long topics).
        dup_ancient = media / "dup-ancient.png"
        dup_ancient.write_bytes(hist_files[0].read_bytes())
        dup_ancient_item = ListedAttachment("image", "dup-ancient.png", str(dup_ancient))
        with mock.patch.object(butler_topics, "_file_size", wraps=butler_topics._file_size) as stat_spy:
            res_ancient = butler_topics._filter_undelivered(self.state, (hist_ctx,), [dup_ancient_item])
        self.assertEqual(res_ancient, [dup_ancient_item])
        self.assertEqual(stat_spy.call_count, 1 + limit)

    def test_project_topic_fork_forwards_attachments_and_dedups_source_topic(self):
        """project_topic_fork schema exposes attachments, forwards explicit choices, and deduplicates against source topic."""
        from covey.core.butler_tool_specs import PROJECT_TOOLS
        from covey.core.topics import load_topic

        fork_spec = next(t for t in PROJECT_TOOLS if t["name"] == "project_topic_fork")
        self.assertIn("attachments", fork_spec["input_schema"]["properties"])

        img_seen, img_new = self.make_media(LEAD, "fork-seen.png", "fork-new.png")
        self.lead_turn("om_fk_src", key="lead-fk-src", user_text="源话题看图", created_at=self.at,
                       prompt=f"源话题看图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{img_seen.path}`")
        started = self.tool("project_topic_start", job="lead-fk-src", request_id="fk-src",
                            title="源话题", prompt="先查第一张图", workspace="project", why="查源图")
        self.assertTrue(started["ok"], started)
        src_data = started["data"]
        src_job = self.job("fk-src")
        self.app.runtime.unregister_reply_job(src_job)
        write_job(self.state, job_key(src_job.message_id, src_job.job_id), job_id=src_job.job_id,
                  message_id=src_job.message_id, topic_id=src_data["topic_id"], chat_id=CHAT, status="done",
                  prompt_text=src_job.prompt_text, user_text=src_job.user_text, created_at=self.at + 5)

        # Lead turn now carries BOTH img_seen (already delivered to source) and img_new.
        self.lead_turn("om_fk_now", key="lead-fk-now", user_text="分叉带两张图", created_at=self.at + 10,
                       prompt=(f"分叉带两张图\n\n{ATTACHMENTS_HEADER}\n"
                               f"- 图片 1: `{img_seen.path}`\n- 图片 2: `{img_new.path}`"))
        src_app = self.app.topics.apps[load_topic(self.state, src_data["topic_id"])["harness_id"]]
        with mock.patch.object(src_app.forks, "forward_thread", return_value=None):
            # 1. Omitted attachments: source-delivered img_seen is deduplicated, only img_new reaches the fork & handoff.
            fk_dedup = self.tool("project_topic_fork", job="lead-fk-now", request_id="fk-dedup",
                                 thread=src_data["label"], title="默认去重分叉", prompt="核对新图")
            self.assertTrue(fk_dedup["ok"], fk_dedup)
            fk_job1 = self.job("fk-dedup")
            self.assertNotIn(img_seen.path, fk_job1.prompt_text)
            self.assertIn(img_new.path, fk_job1.prompt_text)
            self.assertEqual([entry["path"] for entry in fk_job1.handoff["attachments"]], [img_new.path])

            # 2. Explicit attachments=["none"] suppresses all attachments.
            fk_none = self.tool("project_topic_fork", job="lead-fk-now", request_id="fk-none",
                                thread=src_data["label"], title="无图分叉", prompt="纯文字分叉", attachments=["none"])
            self.assertTrue(fk_none["ok"], fk_none)
            fk_job2 = self.job("fk-none")
            self.assertNotIn("收到的附件", fk_job2.prompt_text)
            self.assertEqual(fk_job2.handoff["attachments"], [])

            # 3. Explicit attachments=["图片 1"] honors the explicit request even though source already received it.
            fk_exp = self.tool("project_topic_fork", job="lead-fk-now", request_id="fk-exp",
                               thread=src_data["label"], title="显式带旧图分叉", prompt="复核第一张图",
                               attachments=["图片 1"])
            self.assertTrue(fk_exp["ok"], fk_exp)
            fk_job3 = self.job("fk-exp")
            self.assertIn(img_seen.path, fk_job3.prompt_text)
            self.assertNotIn(img_new.path, fk_job3.prompt_text)
            self.assertEqual([entry["path"] for entry in fk_job3.handoff["attachments"]], [img_seen.path])


if __name__ == "__main__":
    unittest.main()
