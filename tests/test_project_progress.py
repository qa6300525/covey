"""专项进展的可见性、来源和负责人取舍。"""
import os
import time
from types import SimpleNamespace

from support import make_job
from support.records import write_job
from test_project_lead import Case, CHAT, PID

from covey.app import project_context, project_lead, project_loop, project_tools, web_collect
from covey.core import butler, butler_tool_specs, projects, redaction
from covey.core.jobs import job_key
from covey.core.state import read_json, write_json
from covey.core.topics import topic_file

A, B = "a" * 64, "b" * 64
FLAG = "COVEY_PROJECT_PROGRESS"


class ProgressTest(Case):
    def setUp(self):
        super().setUp()
        os.environ[FLAG] = "1"
        self.thread(A, "原始路线", 11)
        self.thread(B, "复验", 12)
        self.lead_job(job_id=99, status="running")
        self.env = SimpleNamespace(state_dir=self.state)
        self.when = time.time() + 10
        self.collector = web_collect.Collector(self.env)

    def web(self):
        return self.collector.project_items(self.state, CHAT, [self.reload()])[0]["data"]

    def tool(self, **args):
        req = SimpleNamespace(job_key="lead-1", args=args)
        return project_tools.TOOLS["project_progress"](self.env, req)

    def job(self, i, topic=A, status="done", cp=None, **fields):
        msg = f"om_deliver_{i}"
        path = self.state / f"cp-{i}.json"
        write_json(path, cp if cp is not None else {"progress_facts": [
            dict(title=f"r{i}", group="修复", result="仍有漏检", evidence="样本清单", choice="采用", topic_key=B,
                 metrics=[dict(name="漏检", value=2, unit="条", basis="同一批 9 条"), dict(name="无口径", value=4)])]})
        write_job(self.state, job_key(msg, i), topic_id=topic, chat_id=CHAT, job_id=i, message_id=msg, status=status,
                  checkpoint_path=str(path), timings={"execution_finished": self.when + i}, **fields)
        return make_job(job_id=i, chat_id=CHAT, message_id=msg, topic_id=topic)

    def finish(self, *args, **kw):
        job = self.job(*args, **kw)
        project_loop.after_runner(self.logs.append, self.state, job)
        return job

    def test_off_no_tool_prompt_storage_or_web(self):
        ctx = SimpleNamespace(state_dir=self.state, topic_id=A)
        for flag in ("0", "1"):
            os.environ[FLAG] = flag
            listed = butler_tool_specs.listed({butler.LEAD_ENV: PID, FLAG: flag})
            self.assertEqual("project_progress" in {r["name"] for r in listed}, flag == "1")
            self.assertEqual("progress_facts" in project_context.block(ctx, ctx, resumed=True), flag == "1")
            self.assertEqual("progress_summary" in self.web(), flag == "1")
        os.environ[FLAG] = "0"
        self.finish(31)
        self.assertFalse((self.state / "projects" / PID / "progress.json").exists())
        self.assertFalse(self.tool()["ok"])

    def test_auto_receipt_replayed_no_double_count_or_member_decision(self):
        empty = self.web()
        job = self.finish(31)
        first = self.web()
        self.assertNotEqual(empty["progress_summary"]["revision"], first["progress_summary"]["revision"])
        project_loop.after_runner(self.logs.append, self.state, job)
        self.assertEqual(first, self.web())
        [row] = first["progress_nodes"]
        self.assertEqual((row["choice"], row["topic_key"], row["job_id"], row["title"]), ("待复核", A, "31", "r31"))
        self.assertEqual([m["value"] for m in row["metrics"]], [2])
        self.assertIsNone(first["progress_summary"]["current"])
        self.assertNotIn("joined", row)
        self.assertNotIn("nodes", first["progress_summary"])
        self.assertIn("p31.1", project_lead.state_pack(self.state, self.reload(), "lead-1", full=True))

    def test_invalid_facts_and_legacy_delivery(self):
        self.finish(31, cp={"progress_facts": [{"title": "缺少证据", "result": "已上线"}]})
        self.finish(32, cp={"delivery": {"verified": "回放 11 条", "commit": "abc"}})
        self.finish(33, cp={"criteria": [{"item": "检查", "state": "没满足", "evidence": "还缺两条"}]})
        self.assertEqual([r["job_id"] for r in self.web()["progress_nodes"]], ["33", "32"])

    def test_terminal_status_cannot_be_adopted_and_redacted_content_never_enters(self):
        self.finish(31, status="failed")
        self.finish(32, status="cancelled")
        self.finish(33, status="waiting_user")
        file = topic_file(self.state, A)
        write_json(file, {**read_json(file), redaction.TOPIC_KEY: True})
        self.finish(34)
        rows = self.web()["progress_nodes"]
        self.assertEqual([r["outcome"] for r in rows], ["cancelled", "failed"])
        self.assertTrue(all(not r["metrics"] and r["result"] != "仍有漏检" for r in rows))
        self.assertFalse(self.tool(id="p31.1", choice="采用", reason="失败")["ok"])

    def test_two_sources_cycle_and_update_without_mutating_original(self):
        self.finish(32, topic=B)
        self.finish(31)
        self.finish(33)
        self.assertEqual([r["job_id"] for r in self.web()["progress_nodes"]], ["33", "32", "31"])
        links = [dict(id="p31.1", kind="演进", part="主干"), dict(id="p32.1", kind="沿用", part="复验条件")]
        args = dict(id="p33.1", choice="采用", reason="对照一致", parents=links, next="复验边界")
        for _ in range(2):
            self.assertTrue(self.tool(**args)["ok"])
        for source in ("p33.1", "p41.1"):
            self.assertFalse(self.tool(id="p31.1", choice="保留", reason="旧版", parents=[dict(links[0], id=source)])["ok"])
        body = self.web()
        self.assertEqual(body["progress_summary"]["current"]["sources"], ["r31", "r32"])
        self.assertEqual(body["progress_summary"]["next"], "复验边界")
        self.assertEqual(len(body["progress_nodes"][0]["history"]), 1)
        self.finish(35, cp={"progress_facts": [dict(title="更正", result="回放未完成", evidence="报告", corrects="p31.1")]})
        self.assertIsNone(self.web()["progress_summary"]["current"])
        self.assertEqual(self.web()["progress_nodes"][-1]["choice"], "已更正")

    def test_arrival_order_and_backend_do_not_choose_an_attempt(self):
        self.finish(32, topic=B, backend="codex")
        self.finish(31, backend="claude")
        self.assertTrue(self.tool(id="p31.1", choice="采用", reason="已核实")["ok"])
        self.finish(33, topic=B, backend="claude")
        self.assertEqual(self.web()["progress_summary"]["current"]["job_id"], "31")
        self.assertEqual(self.web()["progress_summary"]["focus"]["job_id"], "33")
        self.assertTrue(self.tool(id="p32.1", choice="采用", reason="独立复验通过")["ok"])
        self.assertTrue(self.tool(id="p32.1", choice="撤回", reason="条件变化")["ok"])
        self.assertIsNone(self.web()["progress_summary"]["current"])

    def test_explicit_import_bound_to_member_and_lead(self):
        job = self.job(31)
        self.job(32, topic="c" * 64)
        self.assertFalse(self.tool(import_job=32)["ok"])
        self.assertTrue(self.tool(import_job=31)["ok"])
        self.assertTrue(self.tool(import_job=31)["ok"])
        self.assertEqual(self.web()["progress_summary"]["total"], 1)
        req = SimpleNamespace(job_key=job_key(job.message_id, 31), args={})
        with self.assertRaises(ValueError):
            project_tools.project_progress(self.env, req)
        projects.update(self.state, PID, lambda data: data["threads"].remove(A))
        self.assertEqual(self.web()["progress_summary"]["total"], 0)
        projects.add_member(self.state, PID, A, now=self.when + 100)
        self.assertFalse(self.tool(import_job=31)["ok"])

    def test_first_lead_pack_seeds_once_never_on_view_or_consult(self):
        self.job(31)
        self.assertEqual(self.web()["progress_summary"]["total"], 0)
        project_lead.read_only_pack(self.state, self.reload())
        self.assertEqual(self.web()["progress_summary"]["total"], 0)
        project_lead.state_pack(self.state, self.reload(), "lead-1", full=True)
        [node] = self.web()["progress_nodes"]
        self.assertEqual(node["choice"], "待复核")
        self.job(32)
        project_lead.state_pack(self.state, self.reload(), "lead-2", full=False)
        self.assertEqual(self.web()["progress_summary"]["total"], 1)

    def test_backend_independent_metrics_and_large_project_retains_chosen_version(self):
        from covey.core import project_progress as progress

        cp = {"progress_facts": [dict(title="一次尝试", evidence="明细", result="已记录",
                                     metrics=[dict(name="耗时", value=1.2, unit="秒", basis="同批"),
                                              dict(name="比例", value=2, basis="甲" * 101)])]}
        job = dict(job_id=1, ended_at=self.when, status="done")
        rows = progress.observations(A, dict(job, backend="codex"), cp)
        self.assertEqual(rows, progress.observations(A, dict(job, backend="claude"), cp))
        self.assertEqual([m["name"] for m in rows[0]["metrics"]], ["耗时"])
        progress.add(self.state, PID, rows)
        self.assertTrue(self.tool(id="p1.1", choice="采用", reason="结果复核过")["ok"])
        progress.add(self.state, PID, [progress.observations(A, dict(job, job_id=i), cp)[0] for i in range(2, 260)])
        view = self.web()
        self.assertEqual(view["progress_summary"]["total"], 259)
        self.assertEqual(view["progress_summary"]["current"]["id"], "p1.1")
        self.assertLessEqual(len(view["progress_nodes"]), 240)
        self.assertIn("p1.1", {r["id"] for r in view["progress_nodes"]})

    def test_bad_journal_preserves_existing_file_and_receipt(self):
        self.finish(31)
        journal = self.state / "projects" / PID / "progress.json"
        self.assertIn("p31.1", read_json(journal)["facts"])
        journal.write_text("broken")
        self.finish(32)
        self.assertNotIn("progress_summary", self.web())
        self.assertEqual(journal.read_text(), "broken")
        self.assertEqual(len(project_loop.unread(self.state, PID)), 2)
