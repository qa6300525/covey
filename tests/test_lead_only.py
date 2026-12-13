"""Lead-only Bridge instruction stripping (core/lead_only.py & app/butler_topics.py lead_heard, 8c7b85a3)."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from covey.app import butler_topics
from covey.core import lead_only, project_checklist
from covey.core.jobs import job_key, upsert_job_record


class LeadOnlyTest(unittest.TestCase):
    def test_matches_and_strips_lead_only_bridge_lines_while_preserving_owner_words(self):
        drop_owner = project_checklist.ask_line({
            "origin": "project_ask",
            "token": "0123456789abcdef",
            "answer_by": {"party": "owner"},
        })
        drop_user = lead_only.CHECKLIST_DROP_USER.format(token="fedcba9876543210")
        deploy = lead_only.DEPLOY_APPROVAL.format(id="ap-1", hours=2, commits="abc1234")
        action = lead_only.ACTION_APPROVAL_USER.format(label="发消息", id="ap-2", hours=1, target="群A")

        for line in (drop_owner, drop_user, deploy, action):
            self.assertTrue(lead_only.is_lead_only(line), line)

        lookalike = "[Bridge] 这是主人自己贴的一段说明，不是审批凭证"
        self.assertFalse(lead_only.is_lead_only(lookalike))

        combined = "\n\n".join(["按方案 A 推进。", drop_owner, deploy, lookalike, drop_user, action])
        self.assertEqual(lead_only.without(combined), f"按方案 A 推进。\n\n{lookalike}")
        self.assertEqual(lead_only.without("纯主人原话"), "纯主人原话")

    def test_lead_heard_strips_lead_only_lines_from_owner_answers(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            drop_line = project_checklist.ASK_LINE.format(token="a1b2c3d4e5f60708")
            deploy_line = lead_only.DEPLOY_APPROVAL.format(id="ap-9", hours=2, commits="1111111")
            key = job_key("om_owner_ans", 3)
            upsert_job_record(
                state,
                key,
                job_id=3,
                message_id="om_owner_ans",
                chat_id="oc_1",
                topic_id="t_lead",
                status="done",
                user_text=f"先做核心校验，不要改界面。\n\n{drop_line}\n{deploy_line}",
                created_at=100.0,
            )
            heard = butler_topics.lead_heard(state, key)
            self.assertEqual(heard.words, "先做核心校验，不要改界面。")
            self.assertNotIn("[Bridge]", heard.words)

            # A message containing ONLY lead-only Bridge lines is dropped cleanly.
            only_key = job_key("om_only_bridge", 4)
            upsert_job_record(
                state,
                only_key,
                job_id=4,
                message_id="om_only_bridge",
                chat_id="oc_1",
                topic_id="t_lead",
                status="done",
                user_text=f"{drop_line}\n{deploy_line}",
                created_at=101.0,
            )
            self.assertEqual(butler_topics.lead_heard(state, only_key).words, "")


if __name__ == "__main__":
    unittest.main()
