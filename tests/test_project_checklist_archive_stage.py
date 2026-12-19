"""Tests for FEAT-038 cherry-pick: checklist >300 locked archive and stage=deployed."""
from __future__ import annotations

import copy
import json
import os
import threading
import unittest
from contextlib import contextmanager
from unittest import mock

from covey.app import project_lead
from covey.core import butler_tool_specs, project_checklist as pc, projects
from covey.core.turn_words import RESULTS

from test_project_lead import NOW, PID, ToolsCase
from test_project_lead_goals import COLLAB, label_of


def _seed_done(record, count, *, start_at=NOW, state=pc.DONE, evidence="提交 abc1234", gap=""):
    rows = []
    for n in range(1, count + 1):
        row = {"criterion": f"完成第 {n} 项", "title": f"条目{n}", "state": state}
        if state == pc.DONE:
            row["evidence"] = evidence
        elif state == pc.DROPPED:
            row["gap"] = gap or "主人说不做"
        rows.append(row)
    for idx, row in enumerate(rows, start=1):
        pc.apply(record, [row], now=start_at + idx, titled=True)


class ChecklistArchiveCoreTest(unittest.TestCase):
    """MAX_TOTAL=300, automatic archiving of oldest done items, dropped retention, and archived needs."""

    def test_max_total_is_300_and_301st_item_archives_oldest_done_only(self):
        self.assertEqual(pc.MAX_TOTAL, 300)
        record = {"id": PID}
        # c1 is dropped (must stay in record for finish summary); c2..c300 are done.
        pc.apply(record, [{"criterion": "放弃的条目", "title": "放弃项", "state": "dropped", "gap": "主人说不做"}],
                 now=NOW + 1, titled=True)
        # c2 done earliest, c3 done next, ..., c300 done latest; also make c300 open and wait on c2 so c2 cannot archive.
        for n in range(2, 300):
            pc.apply(record, [{"criterion": f"第 {n} 条", "title": f"条目{n}", "state": "done", "evidence": f"提交 {n:07x}"}],
                     now=NOW + n, titled=True)
        pc.apply(record, [{"criterion": "等 c2 的未满足项", "title": "等待项", "needs": ["c2"]}],
                 now=NOW + 300, titled=True)
        self.assertEqual(len(pc.items(record)), 300)
        self.assertEqual(pc.archived_count(record), 0)
        self.assertEqual(pc.archived(record), frozenset())

        # Touch c3 (otherwise oldest spare done) while adding two new items -> c4 and c5 must be archived.
        touched = pc.apply(record, [
            {"id": "c3", "gap": "补充备注"},
            {"criterion": "第 301 条", "title": "条目301"},
            {"criterion": "第 302 条", "title": "条目302"},
        ], now=NOW + 400, titled=True)
        self.assertEqual(touched, ["c3", "c301", "c302"])
        present = {item["id"] for item in pc.items(record)}
        self.assertEqual(len(present), 300)
        self.assertIn("c1", present)   # dropped stays
        self.assertIn("c2", present)   # waited on by unmet c300 stays
        self.assertIn("c3", present)   # touched in this call stays
        self.assertNotIn("c4", present)
        self.assertNotIn("c5", present)
        self.assertEqual(record["checklist"]["next"], "c303")
        self.assertEqual(pc.archived_count(record), 2)
        self.assertEqual(pc.archived(record), frozenset({"c4", "c5"}))
        self.assertEqual([row["id"] for row in record["checklist"]["archiving"]], ["c4", "c5"])
        self.assertTrue(all(row["archived_at"] == NOW + 400 for row in record["checklist"]["archiving"]))

        # Archived ids are accepted in needs and treated as met (no conflict, does not block column).
        pc.apply(record, [
            {"id": "c301", "needs": ["c4"], "topic": "a" * 32},
            {"id": "c302", "needs": ["c5"], "state": "done", "evidence": "提交 deadbeef"},
        ], now=NOW + 401, titled=True)
        by_id = {item["id"]: item for item in pc.items(record)}
        self.assertEqual(pc.column(by_id["c301"], by_id), pc.DOING_COL)
        self.assertEqual(pc.conflicts(record), [])
        # A non-existent id still gets refused.
        with self.assertRaisesRegex(ValueError, "c999 不在检查表里"):
            pc.apply(record, [{"id": "c301", "needs": ["c999"]}], now=NOW + 402, titled=True)

    def test_refuses_past_max_total_when_no_spare_done_items_exist(self):
        record = {"id": PID}
        _seed_done(record, pc.MAX_TOTAL, state=pc.DROPPED)
        before = copy.deepcopy(record)
        with self.assertRaisesRegex(ValueError, "做完了又没被等着的旧条目只能挪走 0 条"):
            pc.apply(record, [{"criterion": "超出上限", "title": "超限"}], now=NOW + 500, titled=True)
        self.assertEqual(record, before)


class ChecklistArchiveToolAndLockTest(ToolsCase):
    """End-to-end tool flow: flush_archive uses ARCHIVE_LOCK outside record lock, persists JSONL, and renders pack."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)

    def test_tool_archives_past_300_with_archive_lock_outside_record_lock_and_shows_archived_needs(self):
        projects.update(self.state, PID, lambda rec: _seed_done(rec, pc.MAX_TOTAL))
        events = []
        real_resource_lock = pc.resource_lock
        real_update = projects.update

        @contextmanager
        def tracked_lock(namespace, key):
            events.append(("lock_enter", namespace, key))
            with real_resource_lock(namespace, key):
                yield
            events.append(("lock_exit", namespace, key))

        def tracked_update(state_dir, project_id, change, *, touch=True):
            events.append(("update", project_id, touch))
            return real_update(state_dir, project_id, change, touch=touch)

        before_updated_at = self.reload()["updated_at"]
        with mock.patch.object(pc, "resource_lock", side_effect=tracked_lock), \
                mock.patch.object(projects, "update", side_effect=tracked_update):
            answer = self.tool("project_checklist", items=[
                {"title": "第301条", "criterion": "第 301 条标准"},
                {"title": "第302条", "criterion": "第 302 条标准"},
            ])
        self.assertTrue(answer["ok"], answer)
        # First projects.update writes the checklist (touch=True), then ARCHIVE_LOCK wraps the file append and exits
        # BEFORE the second projects.update clears archiving (touch=False).
        archive_file = str(pc.archive_path(self.state, PID))
        self.assertEqual(events, [
            ("update", PID, True),
            ("lock_enter", pc.ARCHIVE_LOCK, archive_file),
            ("lock_exit", pc.ARCHIVE_LOCK, archive_file),
            ("update", PID, False),
        ])
        reloaded = self.reload()
        self.assertNotIn("archiving", reloaded["checklist"])
        self.assertEqual(reloaded["checklist"]["archived"], 2)
        self.assertGreaterEqual(reloaded["updated_at"], before_updated_at)

        # Verify archive JSONL content.
        lines = pc.archive_path(self.state, PID).read_text(encoding="utf-8").splitlines()
        archived_rows = [json.loads(line) for line in lines]
        self.assertEqual([row["id"] for row in archived_rows], ["c1", "c2"])
        self.assertTrue(all("archived_at" in row for row in archived_rows))

        # Dependency on archived c1 is allowed and rendered as 已归档 (not 不在了), with archived count in header.
        follow = self.tool("project_checklist", items=[{"id": "c301", "needs": ["c1"]}])
        self.assertTrue(follow["ok"], follow)
        self.assertIn("依赖 c1（已归档）", follow["text"])
        self.assertIn("；另有 2 条更早满足的已归档）：", follow["text"])
        self.assertNotIn("依赖 c1（不在了）", follow["text"])

    def test_flush_archive_keeps_touch_false_retries_after_oserror_and_handles_concurrency(self):
        projects.update(self.state, PID, lambda rec: _seed_done(rec, pc.MAX_TOTAL))
        # Simulate OSError during archive append in tool call: record update still succeeds, archiving waits for retry.
        with mock.patch("builtins.open", side_effect=OSError("disk busy")):
            answer = self.tool("project_checklist", items=[{"title": "第301条", "criterion": "第 301 条标准"}])
        self.assertTrue(answer["ok"], answer)
        waiting = self.reload()
        self.assertEqual([row["id"] for row in waiting["checklist"]["archiving"]], ["c1"])
        stamp_before = waiting["updated_at"]

        # Concurrent flushes serialize under ARCHIVE_LOCK without tearing JSONL lines and without bumping updated_at.
        barrier = threading.Barrier(4)
        errors = []

        def worker():
            try:
                barrier.wait(timeout=5)
                pc.flush_archive(self.state, PID, copy.deepcopy(waiting))
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertNotIn("archiving", self.reload()["checklist"])
        self.assertEqual(self.reload()["updated_at"], stamp_before)
        lines = pc.archive_path(self.state, PID).read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines)
        for line in lines:
            self.assertEqual(json.loads(line)["id"], "c1")


class ChecklistDeployedStageTest(ToolsCase):
    """stage=deployed: persistence, legacy compatibility, unmet finish gate, clearing, pack rendering, specs & rules."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)

    def test_deployed_lifecycle_legacy_compat_and_finish_gate(self):
        # Legacy record without stage reads stage="" and omits it on stored().
        legacy = {"checklist": {"items": [{"id": "c1", "criterion": "旧条目无 stage", "title": "旧条目", "state": "open"}]}}
        loaded = pc.items(legacy)
        self.assertEqual(loaded[0]["stage"], "")
        self.assertNotIn("stage", pc.stored(loaded[0]))

        # Tool schema exposes deployed / none.
        self.assertEqual(butler_tool_specs.CHECKLIST_ITEM["properties"]["stage"]["enum"], ["deployed", "none"])
        self.assertIn("stage=deployed", project_lead.lead_rules())

        # Create topic and mark item deployed via project_checklist tool.
        topic = self.tool("project_topic_start", request_id="s1", title="线上改动", prompt="上线并待验真",
                          workspace="project", readonly=True, why="x")["data"]["topic_id"]
        label = label_of(self.state, topic)
        added = self.tool("project_checklist", items=[
            {"title": "灰度上线验真", "criterion": "线上实测无回退", "topic": label, "stage": "deployed",
             "evidence": "提交 abc1234 已部署"},
        ])
        self.assertTrue(added["ok"], added)
        self.assertEqual(added["data"]["unmet"], ["c1"])
        self.assertIn("没满足（已上线待验真）", added["text"])
        self.assertEqual(self.reload()["checklist"]["items"][0]["stage"], "deployed")

        # Ended topic with stage=deployed is still unmet: project_finish must refuse on checklist gate,
        # and state_pack prompts live verification instead of rework.
        from support.records import write_job
        from test_project_lead import butler_topics_token
        write_job(self.state, "main-" + butler_topics_token("s1"), status="done", final_text="已上线")
        refused = self.tool("project_finish", summary="已上线")
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["data"]["gate"], "checklist")
        self.assertEqual(refused["data"]["unmet"], ["c1"])

        pack = project_lead.state_pack(self.state, self.reload(), "lead-job", full=False, receipts=[])
        self.assertIn(f"⚠️ {label} 已经结束（{RESULTS['done']}），它交付的 c1 处于「已上线待验真」："
                      "安排一次线上实盘抽检，确认没有回退、没有漏触发，再带实测结果标 done。", pack)
        self.assertNotIn("缺什么就让它返工", pack)

        # Invalid stage is refused without modifying record.
        before = self.reload()["checklist"]
        bad = self.tool("project_checklist", items=[{"id": "c1", "stage": "live"}])
        self.assertFalse(bad["ok"])
        self.assertIn("stage 要是 deployed（已上线待验真）或 none（取消标记）", bad["text"])
        self.assertEqual(self.reload()["checklist"], before)

        # stage=none and stage=None clear it.
        cleared = self.tool("project_checklist", items=[{"id": "c1", "stage": "none"}])
        self.assertTrue(cleared["ok"], cleared)
        self.assertNotIn("stage", self.reload()["checklist"]["items"][0])
        self.assertNotIn("已上线待验真", cleared["text"])

        self.assertTrue(self.tool("project_checklist", items=[{"id": "c1", "stage": "deployed"}])["ok"])
        self.assertTrue(self.tool("project_checklist", items=[{"id": "c1", "stage": None}])["ok"])
        self.assertNotIn("stage", self.reload()["checklist"]["items"][0])

        # Turning done clears stage (even if stage=deployed is still passed or was set).
        self.assertTrue(self.tool("project_checklist", items=[{"id": "c1", "stage": "deployed"}])["ok"])
        done = self.tool("project_checklist", items=[{"id": "c1", "state": "done", "evidence": "线上抽检 5 条全通过"}])
        self.assertTrue(done["ok"], done)
        self.assertNotIn("stage", self.reload()["checklist"]["items"][0])
        self.assertNotIn("已上线待验真", done["text"])

        # Turning dropped also clears stage.
        self.assertTrue(self.tool("project_checklist", items=[
            {"title": "放弃项", "criterion": "待验真后放弃", "stage": "deployed"}])["ok"])
        dropped = self.tool("project_checklist", items=[
            {"id": "c2", "state": "dropped", "gap": "主人说本次取消"}])
        self.assertTrue(dropped["ok"], dropped)
        self.assertNotIn("stage", self.reload()["checklist"]["items"][1])

    def test_no_project_actions_or_rework_leakage(self):
        self.assertFalse(hasattr(pc, "REWORK_FILE"))
        self.assertFalse(hasattr(pc, "reworks"))
        self.assertNotIn("actions", butler_tool_specs.CHECKLIST_ITEM["properties"])
        self.assertNotIn("rework", project_lead.lead_rules().lower())
        # Verify stage is present (fails on baseline before FEAT-038).
        self.assertEqual(pc.STAGE_DEPLOYED, "deployed")


if __name__ == "__main__":
    unittest.main()
