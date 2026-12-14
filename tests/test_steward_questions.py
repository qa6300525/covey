"""原题从幕僚长审阅到本人回答或有据代答，使用隔离的专项、任务和收件箱。"""
import json
import os
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import mock

from covey.app import butler_tools, dispatch_cards, interaction, overview, project_facts, project_lead, project_loop, question_display, triage as flow, web_collect, web_pairing
from covey.cards import question_cards
from covey.core import ask_kinds, board_read, butler, butler_settings, project_gates, project_memory, projects, triage
from covey.core.butler_requests import Request
from covey.core.jobs import upsert_job_record
from covey.core.state import read_object, write_json
from covey.core.store import transition_question, update_question
from support.records import write_topic
from test_project_triage import CHOICE, HeldFixture, PID


CHAT = "oc_chat"
SID = "fedcba987654"


class StewardQuestions(HeldFixture):
    def setUp(self):
        super().setUp()
        self.addCleanup(butler.configure_state, butler.configure_state(self.state))
        os.environ.pop(triage.ENV)
        write_json(butler_settings.path(self.state), {"steward": {"name": "子房"}})
        other = projects.create(self.state, projects.new_record(chat_id=CHAT, name="其他"))[0]
        reviewer = projects.new_record(chat_id=CHAT, project_id=SID, name="联调")
        lead = reviewer["lead_topic_id"]
        reviewer["coordinating"] = {PID: "", other["id"]: ""}
        projects.create(self.state, reviewer)
        write_topic(self.state, topic_id=lead, chat_id=CHAT, harness_id="claude", project=projects.project_field(SID, projects.LEAD))
        upsert_job_record(self.state, "review-job", chat_id=CHAT, topic_id=lead, status="running", job_id=99)
        self.env = SimpleNamespace(state_dir=self.state, chat=lambda: CHAT, runtime=self.app.runtime, serving=nullcontext,
                                   topics=SimpleNamespace(target=lambda *a: (self.app, self.ctx_topic, None)))
        self.ref = project_memory.add(self.state, PID, "库版本统一用新版", "decision", "owner", origin={"message_id": "om_choice"})[0]["id"]

    def saved(self):
        return read_object(self.path)

    def tool(self, name="project_answer", **args):
        request = Request("try", name, {"token": self.token, "answers": {"0": "新版"}, **args}, "review-job", 0.0)
        return butler_tools.ButlerTools(self.env, butler_tools.TOOLS).execute(request)

    def test_owner_only_never_waits_or_allows_proxy(self):
        cases = [{"question": "请写原因"}, *[{"kind": kind} for kind in ask_kinds.MUST_OWNER],
                 {"approval": {"id": "a"}}, {"options": [{"label": "好", "grants_approval": True}]},
                 {"options": [{"label": "好", "description": "删除原文"}]},
                 *[{"context": s, "kind": "other"} for s in ("上线", "主人明说要亲自定", "需本人扫码", "占大卡", "花钱", "发给客户")]]
        for extra in cases:
            q = {**CHOICE[0], **extra} if "question" not in extra else extra
            self.assertTrue(project_gates.owner_risk([CHOICE[0], q]), q)
        self.record["questions"][0]["context"] = "是否部署"
        write_json(self.path, self.record)
        self.assertTrue(self.deliver())
        self.assertTrue(self.saved()["steward"]["risk"])
        self.assertFalse(self.saved()["display_pending"])
        self.app.questions.publish_question_card.assert_called_once()
        self.assertFalse(project_lead.inbox_items(self.state, SID))
        self.assertFalse(self.tool(evidence=[self.ref])["ok"])

    def test_single_card_with_custom_label_and_links_and_no_duplicate_wait(self):
        self.record["questions"][0]["kind"] = "owner_asked"
        write_json(self.path, self.record)
        del self.app.questions.publish_question_card
        display = self.app.questions.display
        def send(ctx, chat, key, card, **kwargs):
            self.assertFalse(ctx.reply_to_message_id)
            mid = "om_only"
            write_json(self.state / "browse-cards" / (display.voice.safe_key(mid) + ".json"), {"card_id": "one"})
            kwargs["on_sent"](mid)
            return True
        with mock.patch.object(display.messenger, "publish_card", side_effect=send) as sent, \
                mock.patch("covey.app.topic_links.topic_thread_link", return_value=("https://example.test/thread", "thread")), \
                mock.patch("covey.core.web_sync.topic_url", return_value="https://example.test/topics/here"):
            self.assertTrue(self.app.questions.deliver_checkpoint_questions(self.ctx_topic, self.job, True))
            record = self.saved()
            self.assertEqual(display.mirror(self.ctx_topic, record), "om_only")
            self.assertTrue(self.deliver())
            sent.assert_called_once()
            card = json.dumps(sent.call_args.args[3], ensure_ascii=False)
            for word in ("子房", "高危确认", "查看现场", "迁移账单", "/thread", "/topics/here"):
                self.assertIn(word, card)
            self.assertEqual(board_read.waits(self.state, CHAT, time.time()).count(), 1)
        self.assertEqual(record["mirror_state"], "at_top")
        self.assertFalse(web_pairing.question(record, self.job.topic_id, 1)["steward"]["lead"])

    def test_held_visible_to_reviewer_only_and_no_untrusted_evidence(self):
        self.deliver()
        flow.sweep(self.env)
        self.assertTrue(triage.held(self.saved()))
        self.assertIsNone(web_pairing.question(self.saved(), self.job.topic_id, 1))
        self.assertFalse(self.app.questions.publish_question_card.called)
        self.assertTrue(project_loop.autowake_due(project_loop.unread(self.state, SID)))
        self.assertEqual(len(project_lead.inbox_items(self.state, SID)), 1)
        self.assertFalse(project_lead.inbox_items(self.state, PID))
        pack = project_lead.state_pack(self.state, projects.read_record(self.state, SID), "", full=True, receipts=[])
        self.assertIn(self.token, pack)
        self.assertIn(self.ref, pack)
        note = project_memory.add(self.state, PID, "我决定新版", "decision", "lead")[0]["id"]
        for refs in ([], [note], [self.ref, note], ["msg:om_unknown"], ["madeup"], [f"project:{SID}:{self.ref}"]):
            self.assertFalse(self.tool(evidence=refs)["ok"], refs)
        self.assertFalse(self.tool(token="../" + self.token, evidence=[self.ref])["ok"])
        project_memory.fix(self.state, PID, self.ref, "once", origin={"message_id": "om_limit"})
        self.assertFalse(self.tool(evidence=[self.ref])["ok"])
        project_memory.delete(self.state, PID, self.ref)
        self.assertFalse(self.tool(evidence=[self.ref])["ok"])
        self.assertTrue(triage.held(self.saved()))

    def test_checkpoint_answer_goes_to_original_task_with_audit(self):
        self.app.runtime.jobs.unregister(self.job)
        self.deliver()
        result = self.tool(evidence=[self.ref])
        self.assertTrue(result["ok"], result)
        self.assertEqual(triage.state(self.saved()), triage.ANSWERED)
        followup = self.app.runtime.jobs.queue.get_nowait()
        self.assertEqual((followup.topic_id, followup.message_id), (self.job.topic_id, "answer-" + self.token))
        audit = projects.read_record(self.state, SID)["triage"]
        self.assertEqual((audit[0]["topic"], audit[0]["evidence"][0]["ref"]), (self.job.topic_id, self.ref))
        self.assertFalse(self.tool(evidence=[self.ref])["ok"])
        self.assertTrue(self.app.runtime.jobs.queue.empty())

    def test_recommendation_on_the_original_card_and_owner_receipt(self):
        self.record["questions"][0]["context"] = "两条线优先级取舍"
        write_json(self.path, self.record)
        self.deliver()
        self.assertFalse(self.tool(evidence=[self.ref])["ok"])
        self.assertFalse(self.tool("project_escalate", why="需要取舍")["ok"])
        result = self.tool("project_escalate", why="需要取舍", context="两线同用一个库", recommend="新版", if_not="旧版需迁移两次")
        self.assertTrue(result["ok"], result)
        self.app.questions.publish_question_card.assert_called_once()
        q = self.saved()
        card = json.dumps(question_display.top_card(self.ctx_topic, q), ensure_ascii=False)
        self.assertIn("子房推荐", card)
        self.assertIn("旧版需迁移两次", card)
        self.assertEqual(web_pairing.question(q, self.job.topic_id, 1)["steward"]["recommend"], "新版")
        self.app.runtime.jobs.unregister(self.job)
        self.app.questions.submit_answer(self.ctx_topic, CHAT, self.token, {"option_0": "0"}, "web-answer")
        self.assertEqual(self.app.runtime.jobs.queue.get_nowait().topic_id, self.job.topic_id)
        self.assertTrue(any("主人已" in i["text"] for i in project_lead.inbox_items(self.state, SID)))

    def test_native_answer_waits_for_ack_and_is_not_logged_twice(self):
        self.record.update(native_live_question=True, body_delivery_required=False, request_id=17)
        write_json(self.path, self.record)
        self.rpc.control_lock = threading.RLock()
        with mock.patch.object(self.app.questions.native, "live_control"):
            self.app.questions.native.show(self.ctx_topic, self.job, self.rpc, self.path, self.record, False, True)
            self.tool(evidence=[self.ref])
        self.rpc.answer.assert_called_once()
        flow.sweep(self.env)
        self.assertFalse(projects.read_record(self.state, SID).get("triage"))
        interaction._resolve_live_question(mock.Mock(), self.app.questions, self.ctx_topic, self.job, {"requestId": 17})
        flow.sweep(self.env)
        self.assertEqual(len(projects.read_record(self.state, SID)["triage"]), 1)
        self.assertEqual(triage.state(self.saved()), triage.ANSWERED)

    def test_lead_question_uses_project_scene_and_lead_target(self):
        topic = projects.read_record(self.state, PID)["lead_topic_id"]
        write_topic(self.state, topic_id=topic, chat_id=CHAT, project=projects.project_field(PID, projects.LEAD))
        update_question(self.path, lambda r: {**r, "topic_id": topic, "origin": "project_ask"})
        self.assertEqual(self.app.questions.triage.route(self.ctx_topic, self.job, self.saved()), flow.LEAD)
        row = self.saved()
        self.assertTrue(row["steward"]["lead"])
        with mock.patch("covey.app.project_lead.lead_target", return_value=(self.app, "lead-context")):
            self.assertEqual(flow.question_target(self.env, row)[1], "lead-context")
        with mock.patch("covey.core.web_sync.project_url", return_value="https://example.test/projects/source"):
            card = question_display.top_card(self.ctx_topic, {**row, "display_pending": False})
            self.assertIn("/projects/source", json.dumps(card))

    def test_timeout_releases_exactly_once(self):
        self.deliver()
        for n in (181, 190):
            flow.sweep(self.env, time.time() + n)
        self.app.questions.publish_question_card.assert_called_once()
        self.assertFalse(self.saved()["display_pending"])

    def test_review_failure_releases(self):
        self.deliver()
        project_lead.take_receipts(self.state, SID, "review-job")
        upsert_job_record(self.state, "review-job", status="failed")
        flow.sweep(self.env)
        self.app.questions.publish_question_card.assert_called_once()

    def test_revocation_invalidates_both_tools_and_releases(self):
        self.deliver()
        projects.update(self.state, SID, lambda p: p["coordinating"].pop(PID))
        self.assertFalse(self.tool(evidence=[self.ref])["ok"])
        self.assertFalse(self.tool("project_escalate", why="不能问", context="全局", recommend="新版", if_not="延期")["ok"])
        flow.sweep(self.env)
        self.app.questions.publish_question_card.assert_called_once()

    def test_cancelled_question_is_not_an_answer_or_new_card(self):
        self.deliver()
        transition_question(self.path, {"pending"}, status="cancelled")
        flow.sweep(self.env, time.time() + 300)
        self.app.questions.publish_question_card.assert_not_called()
        self.assertFalse(self.tool(evidence=[self.ref])["ok"])
        self.assertFalse(projects.read_record(self.state, SID).get("triage"))

    def test_pause_expiry_and_end_release(self):
        for fields in ({"state": projects.PAUSED}, {"expired": True}, {"state": projects.DONE}, {"state": projects.CANCELLED}):
            with self.subTest(fields=fields):
                projects.update(self.state, SID, lambda p: p.update(state=projects.ACTIVE, expired=False, coordinating={PID: ""}))
                update_question(self.path, lambda r: self.record.copy())
                self.deliver()
                self.assertTrue(triage.held(self.saved()))
                projects.update(self.state, SID, lambda p: p.update(fields))
                self.assertFalse(self.tool(evidence=[self.ref])["ok"])
                flow.sweep(self.env)
                self.assertFalse(self.saved()["display_pending"])
                self.assertEqual(triage.state(self.saved()), triage.ESCALATED)

    def test_owner_risk_does_not_misclassify_ordinary_technical_discussions(self):
        benign = [
            "登录模块的 session 存储选 Redis 还是 JWT？",
            "认证和授权中间件放网关层还是业务服务内？",
            "quota 配置数据结构用 map 还是数组？",
            "审批流状态机代码重构选表驱动还是事件驱动？",
            "OAuth 回调路径用 /oauth/callback 还是 /auth/cb？",
            "前端交互：用户选择默认排序后是否记住偏好？",
            "需要把用户操作埋点统一收进 audit 表吗？",
            "接口字段命名风格需要你确认用 snake_case 还是 camelCase？",
            "限流配额算法选令牌桶还是漏桶？",
            "发布说明的 changelog 格式选哪一种？",
            "充值页面的样式选方案 A 还是方案 B？",
            "注册表单的密码强度校验规则选哪个？",
            "软删除字段命名用 deleted_at 还是 is_deleted？",
        ]
        for text in benign:
            q = {"id": "0", "question": text, "options": [{"label": "方案A"}, {"label": "方案B"}]}
            self.assertEqual(project_gates.owner_risk([q]), "", f"误伤普通技术题：{text}")

    def test_owner_risk_catches_real_high_risk_personal_and_free_text(self):
        risky = [
            {"id": "0", "question": "这次离线评测选 8 卡还是 16 卡？", "options": [{"label": "8卡"}, {"label": "16卡"}]},
            {"id": "0", "question": "要把灰度放量比例切到 100% 吗？", "options": [{"label": "切流量"}, {"label": "保持 10%"}]},
            {"id": "0", "question": "是否直接覆盖 /etc/hosts 文件？", "options": [{"label": "覆盖"}, {"label": "不动"}]},
            {"id": "0", "question": "是否销毁这份旧缓存卷？", "options": [{"label": "销毁"}, {"label": "保留"}]},
            {"id": "0", "question": "是否立即吊销旧的 TLS 证书？", "options": [{"label": "吊销"}, {"label": "暂缓"}]},
            {"id": "0", "question": "要把日报推送消息给客户吗？", "options": [{"label": "发送"}, {"label": "不发"}]},
            {"id": "0", "question": "要把离职成员移出这个飞书群吗？", "options": [{"label": "移出"}, {"label": "保留"}]},
            {"id": "0", "question": "要发一封邮件给合作方吗？", "options": [{"label": "发"}, {"label": "不发"}]},
            {"id": "0", "question": "这个步骤需要人工点击页面上的同意按钮吗？", "options": [{"label": "需要"}, {"label": "不需要"}]},
            {"id": "0", "question": "是否把个人 cookie 和 token 写进脚本？", "options": [{"label": "写进"}, {"label": "不写"}]},
            {"id": "0", "question": "是否用 sudo 重启配置？", "options": [{"label": "执行"}, {"label": "取消"}]},
            {"id": "0", "question": "请自由填写你的修改意见"},
            {"id": "0", "question": "空选项自由题", "options": []},
            {"id": "0", "question": "空白选项标签", "options": [{"label": "   "}]},
        ]
        for q in risky:
            self.assertTrue(project_gates.owner_risk([q]), f"漏拦高危/本人/自由题：{q}")

    def test_non_blocking_question_and_unassigned_ordinary_project_stay_baseline(self):
        update_question(self.path, lambda r: {**r, "blocking": False})
        self.assertEqual(self.app.questions.triage.route(self.ctx_topic, self.job, self.saved()), flow.OWNER)
        self.assertNotIn("steward", self.saved())
        # 未交办普通专项在 triage 关闭时完全保持基线行为
        plain = projects.create(self.state, projects.new_record(chat_id=CHAT, name="未交办专项"))[0]
        plain_topic = "topic-plain-1"
        write_topic(self.state, topic_id=plain_topic, chat_id=CHAT, project=projects.project_field(plain["id"], projects.MEMBER))
        projects.update(self.state, plain["id"], lambda p: p["threads"].append(plain_topic))
        plain_q = {**self.record, "token": "1111222233334444", "topic_id": plain_topic}
        plain_path = self.state / "questions" / (plain_q["token"] + ".json")
        write_json(plain_path, plain_q)
        self.assertEqual(self.app.questions.triage.route(self.ctx_topic, self.job, plain_q), flow.OWNER)
        self.assertNotIn("steward", read_object(plain_path))
        self.assertNotIn("triage", read_object(plain_path))

    def test_task_card_repaints_on_settle_and_held_cancel_and_scene_url_error_safe(self):
        # 1. HELD 期间取消，原任务卡仍须同步重绘收起
        self.deliver()
        with mock.patch.object(self.app.questions.display, "_paint_task_element") as paint_el:
            cancelled = transition_question(self.path, {"pending"}, status="cancelled")
            self.app.questions.paint_question_state(self.ctx_topic, cancelled)
            paint_el.assert_called_once()
        # 2. 已发顶层单卡后回答结算，顶层卡与原任务卡都同步重绘
        write_json(self.path, {**self.record, "questions": [{**CHOICE[0], "kind": "owner_asked"}]})
        del self.app.questions.publish_question_card
        display = self.app.questions.display
        def send(ctx, chat, key, card, **kwargs):
            write_json(self.state / "browse-cards" / (display.voice.safe_key("om_top_sync") + ".json"), {"card_id": "one"})
            kwargs["on_sent"]("om_top_sync")
            return True
        with mock.patch.object(display.messenger, "publish_card", side_effect=send), \
                mock.patch("covey.app.topic_links.topic_thread_link", side_effect=OSError("boom")):
            self.assertTrue(self.deliver())
        row = self.saved()
        self.assertEqual(row["question_message_id"], "om_top_sync")
        self.assertEqual(row.get("scene_url"), "")
        with mock.patch.object(self.app.questions, "paint_standalone_question") as paint_top, \
                mock.patch.object(display, "_paint_task_element") as paint_task:
            transition_question(self.path, {"pending"}, status="submitting")
            answered = transition_question(self.path, {"submitting"}, status="answered", answers={"0": {"answers": ["新版"]}})
            self.app.questions.paint_question_state(self.ctx_topic, answered)
            paint_top.assert_called_once()
            paint_task.assert_called_once()

    def test_held_question_does_not_mark_original_project_waiting(self):
        self.deliver()
        upsert_job_record(self.state, self.job.message_id, chat_id=CHAT, topic_id=self.job.topic_id,
                          status="waiting_user", job_id=self.job.job_id)
        status, note = dispatch_cards.status_of(
            self.state, {"topic_id": self.job.topic_id, "starts": True},
            {"status": "waiting_user", "job_id": self.job.job_id}, time.time(),
        )
        self.assertEqual(status, dispatch_cards.RUNNING)
        self.assertIn("子房", note)
        pf = project_facts.facts(self.state, projects.read_record(self.state, PID), time.time())
        self.assertNotEqual(pf.status, project_facts.WAITING)

    def test_done_review_job_and_lead_wakes_paused_and_awaiting_ack_cleanup(self):
        # 1. 审阅任务正常 done 却未调审阅工具，立即兜底释放
        self.deliver()
        project_lead.take_receipts(self.state, SID, "review-job")
        upsert_job_record(self.state, "review-job", status="done")
        flow.sweep(self.env)
        self.assertEqual(triage.state(self.saved()), triage.ESCALATED)
        # 2. 幕僚长自动唤醒被护栏暂停后，不再截留新题
        projects.update(self.state, SID, lambda p: p.update(lead_wakes_paused=True))
        self.assertIsNone(flow.steward.review_scope(self.state, self.record))
        projects.update(self.state, SID, lambda p: p.update(lead_wakes_paused=False))
        # 3. 原生 live 题 awaiting_ack 丢 ack 且原任务已结束时，超 ANSWERING 后自动脱离 HELD
        write_json(self.path, {
            **self.record, "status": "answered", "delivery_state": "awaiting_ack",
            "steward": {"id": SID, "name": "子房", "project_key": PID, "project_name": "迁移账单", "lead": False, "risk": ""},
            "triage": {"state": triage.HELD, "project": SID, "at": time.time() - 200, "answering": time.time() - 120},
        })
        upsert_job_record(self.state, self.job.message_id, chat_id=CHAT, topic_id=self.job.topic_id, status="failed", job_id=self.job.job_id)
        flow.sweep(self.env, time.time())
        self.assertEqual(triage.state(self.saved()), triage.ESCALATED)

    def test_web_collect_answered_reviews_defensive_and_pairing_closed_by_steward(self):
        # 混入 None/字符串/缺 evidence/缺 ref.text 的旧分流记录，不能打崩 project_items
        projects.update(self.state, SID, lambda p: p.update(triage=[
            "legacy-string-row",
            {"kind": "answered", "token": "abcd1234abcd1234", "topic": self.job.topic_id, "at": 1700000000,
             "text": "代答：测试", "source": {"id": SID, "name": "子房", "project_key": PID, "project_name": "迁移账单", "lead": False}},
            {"kind": "answered", "token": "ef0123456789abcd", "topic": self.job.topic_id, "at": 1700000010,
             "text": "代答：含依据", "source": {"id": SID, "name": "子房", "project_key": PID, "project_name": "迁移账单", "lead": False},
             "evidence": [{"ref": self.ref, "text": "库版本统一用新版"}, {"ref": "msg:om_1"}]},
        ]))
        collector = web_collect.Collector(self.env)
        items = collector.project_items(self.state, CHAT, force=True)
        steward_item = next(item for item in items if item["key"] == SID)
        reviews = steward_item["data"]["answered_reviews"]
        self.assertEqual(len(reviews), 2)
        self.assertEqual(reviews[0]["grounds"], [])
        self.assertEqual(reviews[1]["grounds"], [f"{self.ref} · 库版本统一用新版", "msg:om_1"])
        # web_pairing 结算文案标幕僚长而非专项负责人
        answered_row = {
            **self.record, "status": "answered", "display_pending": False,
            "answers": {"0": {"answers": ["新版"]}},
            "steward": {"id": SID, "name": "子房", "project_key": PID, "project_name": "迁移账单", "lead": False, "risk": ""},
            "triage": {"state": triage.ANSWERED, "project": SID, "by": "steward", "at": 1700000010},
        }
        paired = web_pairing.question(answered_row, self.job.topic_id, 1)
        self.assertEqual(paired["closed_by"], "steward")
        self.assertIn("子房", web_pairing.settled_words(answered_row))
        self.assertNotIn("专项负责人", web_pairing.settled_words(answered_row))

    def test_p0_1_owner_risk_catches_ramp_quota_and_credential_actions_without_false_positives(self):
        must_hit = [
            "是否开始放量？",
            "灰度阶段结束，直接放量到 50% 吗？",
            "是否提高 API 调用额度？",
            "本次压测用哪套 API 密钥？",
            "是否复用旧的 secret 跑任务？",
            "是否重置现有令牌？",
            "切换哪个 api_key 进行调用？",
            "数据库密码切到新密码还是保持旧密码？",
            "是否轮换服务私钥？",
            "疑似令牌泄露怎么处理？",
            "是否更换线上 cookie？",
            "是否更新或修改生产 api_key？",
        ]
        for q in must_hit:
            with self.subTest(hit=q):
                risk = project_gates.owner_risk([{"id": "0", "question": q, "options": [{"label": "A"}, {"label": "B"}]}])
                self.assertTrue(bool(risk), f"高危题漏拦: {q}")
        must_pass = [
            "表单校验里 password 字段最小长度定 8 位还是 12 位？",
            "修改 password 字段最小长度校验规则用 8 位还是 12 位？",
            "链表节点的删除逻辑用哨兵节点还是双指针？",
            "缓存 TTL 设 5 分钟还是 15 分钟？",
            "分页默认每页 20 条还是 50 条？",
            "日志级别默认 INFO 还是 WARN？",
            "额度页面样式按单栏还是双栏排布？",
            "放量说明文档放 docs 还是 wiki？",
        ]
        for q in must_pass:
            with self.subTest(safe=q):
                risk = project_gates.owner_risk([{"id": "0", "question": q, "options": [{"label": "A"}, {"label": "B"}]}])
                self.assertEqual(risk, "", f"普通技术题被误伤({risk}): {q}")

    def test_p0_2_uncertain_answer_never_lies_leaves_held_and_sends_or_retries_verification_card(self):
        # 1. submit_answer 落入 uncertain 后，triage.answer 迁出 HELD、不谎报已转交，并为主人补发顶层核查卡
        self.deliver()
        def fail_to_uncertain(ctx, chat, token, fields, event_id):
            transition_question(self.path, {"pending"}, status="submitting", answers={"0": {"answers": ["新版"]}},
                                display_pending=False)
            transition_question(self.path, {"submitting"}, status="uncertain")
            raise RuntimeError("disk full during continuation enqueue")

        def send_verify(ctx, record, visible=None):
            update_question(self.path, lambda row: {**row, "question_message_id": "om_uncertain_1", "card_id": "c_u1"})
            return True

        with mock.patch.object(self.app.questions, "submit_answer", side_effect=fail_to_uncertain), \
                mock.patch.object(self.app.questions, "publish_question_card", side_effect=send_verify) as pub:
            with self.assertRaises(ValueError) as cm:
                flow.answer(self.env, self.app, self.ctx_topic, CHAT, projects.read_record(self.state, SID),
                            {"0": "新版"}, "ev_u1", token=self.record["token"], evidence=[self.ref])
        self.assertIn("送达未确认", str(cm.exception))
        self.assertIn("补发核查卡", str(cm.exception))
        self.assertNotIn("问题已转给主人", str(cm.exception))
        pub.assert_called_once()
        saved = self.saved()
        self.assertEqual(saved["status"], "uncertain")
        self.assertEqual(triage.state(saved), triage.ESCALATED)
        self.assertEqual(triage.of(saved).get("by"), "error")
        self.assertEqual(triage.of(saved).get("answering"), 0)
        self.assertEqual(saved.get("question_message_id"), "om_uncertain_1")

        # 2. 若核查卡首次也发送失败，sweep() 兜底补发并在发成后停止重复发送
        write_json(self.path, {
            **self.record, "status": "uncertain", "display_pending": False,
            "answers": {"0": {"answers": ["新版"]}},
            "steward": {"id": SID, "name": "子房", "project_key": PID, "project_name": "迁移账单", "lead": False, "risk": ""},
            "triage": {"state": triage.ESCALATED, "project": SID, "by": "error", "at": 1000.0,
                       "uncertain_reshows": 1, "uncertain_reshown_at": 1000.0},
        })
        self.assertTrue(flow.has_pending_work(self.state))
        with mock.patch.object(self.app.questions, "publish_question_card", side_effect=send_verify) as pub2:
            flow.sweep(self.env, now=1065.0)
            pub2.assert_called_once()
            self.assertEqual(self.saved().get("question_message_id"), "om_uncertain_1")
            self.assertFalse(flow.has_pending_work(self.state))
            flow.sweep(self.env, now=1130.0)
            pub2.assert_called_once()

    def test_p0_3_show_rereads_under_lock_and_is_idempotent_with_inflight_intent(self):
        self.deliver()
        stale = {
            **self.saved(),
            "body_delivery_required": False,
            "display_pending": True,
            "triage": {**triage.of(self.saved()), "state": triage.ESCALATED},
        }
        # 1. 磁盘记录已经发过卡（display_pending=False, question_message_id 已有）时，旧快照调用 show() 不重发不倒退
        write_json(self.path, {**stale, "display_pending": False, "question_message_id": "om_already"})
        with mock.patch.object(self.app.questions, "publish_question_card") as pub:
            self.assertTrue(flow.show(self.env, stale))
            pub.assert_not_called()
        self.assertFalse(self.saved().get("display_pending"))

        # 2. 原题已终态（answered/cancelled）时，旧快照调用 show() 不重发
        write_json(self.path, {**stale, "status": "cancelled", "display_pending": True})
        with mock.patch.object(self.app.questions, "publish_question_card") as pub:
            self.assertFalse(flow.show(self.env, stale))
            pub.assert_not_called()

        # 3. 首次发卡成功落 question_message_id，即使 publish 返回 False 也不倒退回 display_pending=True
        write_json(self.path, stale)
        def persist_then_false(ctx, record, visible=None):
            update_question(self.path, lambda row: {**row, "question_message_id": "om_written"})
            return False
        with mock.patch.object(self.app.questions, "publish_question_card", side_effect=persist_then_false):
            self.assertTrue(flow.show(self.env, stale))
        self.assertFalse(self.saved().get("display_pending"))

        # 4. 重启门禁（inflight_intent 返回 None）时不发卡
        write_json(self.path, stale)
        from covey.core import run_dir
        with mock.patch.object(run_dir, "inflight_intent") as gate, \
                mock.patch.object(self.app.questions, "publish_question_card") as pub:
            gate.return_value.__enter__.return_value = None
            self.assertFalse(flow.show(self.env, stale))
            pub.assert_not_called()

    def test_p1_3_settled_status_wins_over_display_pending_on_card_element(self):
        for status, expected in (("cancelled", "已取消"), ("answered", "已回答"), ("set_aside", "不处理"), ("uncertain", "未确认")):
            with self.subTest(status=status):
                row = {
                    **self.record, "status": status, "display_pending": True,
                    "answers": {"0": {"answers": ["新版"]}},
                    "steward": {"id": SID, "name": "子房", "project_key": PID, "project_name": "迁移账单", "lead": False, "risk": ""},
                }
                el = question_cards.question_element(row)
                text = json.dumps(el, ensure_ascii=False)
                self.assertNotIn("尚未送达", text)
                self.assertIn(expected, text)

    def test_p1_4_steward_sweep_continues_after_last_steward_clears_until_unshown_reshown(self):
        from covey.app import project_loop
        self.deliver()
        # 模拟 COVEY_PROJECT_TRIAGE=0 且最后一位幕僚长已清权，但留有一道 unshown 需 60s 后补发的题
        t0 = 2000.0
        write_json(self.path, {
            **self.saved(), "status": "pending", "body_delivery_required": False, "display_pending": True,
            "triage": {"state": triage.ESCALATED, "project": SID, "by": "system", "at": t0, "reshows": 0},
        })
        projects.update(self.state, SID, lambda p: p.update(coordinating={}))
        loop = project_loop.ProjectLoop(self.env.runtime, self.env)
        loop._steward_sweep = True
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_TRIAGE": "0"}):
            # 第一次 tick（间隔不足 60s）：不重发，但因存在待重发 unshown，_steward_sweep 必须保持 True
            with mock.patch.object(self.app.questions, "publish_question_card", return_value=True) as pub:
                loop.tick(now=t0 + 10)
                pub.assert_not_called()
                self.assertTrue(loop._steward_sweep)
                # 65s 后第二次 tick：触发 reshow 成功发卡，随后 _steward_sweep 才置 False
                def mark_sent(ctx, record, visible=None):
                    update_question(self.path, lambda row: {**row, "question_message_id": "om_reshown"})
                    return True
                pub.side_effect = mark_sent
                loop.tick(now=t0 + 65)
                pub.assert_called_once()
                self.assertFalse(loop._steward_sweep)

    def test_p1_6_web_collect_project_state_excludes_steward_taken_waiting_questions(self):
        # 原普通专项仅有被幕僚长接管的负责人待答题时，project_state 与 project_items 不应残留「等你 / 有问题等你回答」
        lead_topic = projects.read_record(self.state, PID)["lead_topic_id"]
        lead_q = {
            **self.record, "token": "lead_q_token_0001", "topic_id": lead_topic,
            "status": "pending", "body_delivery_required": False, "display_pending": False,
            "question_message_id": "om_lead_q_1",
            "steward": {"id": SID, "name": "子房", "project_key": PID, "project_name": "迁移账单", "lead": True, "risk": ""},
            "triage": {"state": triage.ESCALATED, "project": SID, "by": "lead", "at": time.time()},
        }
        write_json(self.state / "questions" / "lead_q_token_0001.json", lead_q)
        collector = web_collect.Collector(self.env)
        collector.states[lead_topic] = "等你"
        items = collector.project_items(self.state, CHAT, force=True)
        ordinary = next(item for item in items if item["key"] == PID)
        self.assertEqual(ordinary["data"]["status"], "在做")
        self.assertEqual(ordinary["data"]["status_reason"], "")
        # 若该普通专项另有一道未被幕僚长接管的成员待答题，仍正常显示「等你 / 有问题等你回答」
        plain_q = {
            **self.record, "token": "plain_q_token_002", "topic_id": self.job.topic_id,
            "status": "pending", "body_delivery_required": False, "display_pending": False,
            "question_message_id": "om_plain_q_2",
        }
        write_json(self.state / "questions" / "plain_q_token_002.json", plain_q)
        collector.states[self.job.topic_id] = "等你"
        items2 = collector.project_items(self.state, CHAT, force=True)
        ordinary2 = next(item for item in items2 if item["key"] == PID)
        self.assertEqual(ordinary2["data"]["status"], "等你")
        self.assertEqual(ordinary2["data"]["status_reason"], "有问题等你回答")
