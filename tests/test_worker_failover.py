"""干活话题备用池 (core/worker_failover.py, app/turns/worker_failover.py): off by default; with it on, a topic whose route hit a
lasting limit moves to its rule's backup model and its turn goes on there, at most once a round, never blind onto another
Harness over uncommitted changes; 用备用模型接着做 on the failure and refusal cards; 切回原模型; the web page's rows."""
from __future__ import annotations

import json
import subprocess
import tempfile
import time
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest import mock

from support.git import commit_all, init_git_repo
from support.records import write_topic
from support.world import UnifiedCase, wait_for

import test_web_settings as web_base
from covey.app.binding import STALE_CARD
from covey.app.launch import switch_handoff
from covey.app.turns import auto_retry
from covey.app.turns import worker_failover as moves
from covey.app.butler.butler_env import ButlerEnv
from covey.app.web import web_collect, web_settings, web_turns
from covey.app.web.web_ops import Ops
from covey.cards import settings_rows
from covey.cards.recovery import BACKUP_KIND, BACKUP_LABEL, NOTE_ID
from covey.core import butler_settings
from covey.core import worker_failover as rules
from covey.core.butler_settings import WorkerFailover, WorkerRoute, WorkerRule
from covey.core.jobs import find_job_record, job_path, list_job_records, upsert_job_record
from covey.core.store import invalidate_directory
from covey.core.topics import read_topic, remember_topic_message

TO_CLAUDE = WorkerRule(WorkerRoute("codex"), WorkerRoute("claude", "claude-model", "high"))
TO_CODEX = WorkerRule(WorkerRoute("claude"), WorkerRoute("codex", "codex-model", "high"))
SAME_ENGINE = WorkerRule(WorkerRoute("codex", "codex-model"), WorkerRoute("codex", "flux/codex-model", ""))


class PoolSettingsTest(unittest.TestCase):
    def test_off_by_default_and_at_most_two_rules_read_and_written(self):
        self.assertEqual(butler_settings.from_json({}).worker_failover, WorkerFailover())
        self.assertNotIn("worker_failover", butler_settings.to_json(butler_settings.Settings()))
        raw = [{"from": {"harness": "codex"}, "to": {"harness": "claude", "model": "claude-model", "effort": "high"}},
               {"from": {"harness": "claude", "model": "opus"}, "to": {"harness": "agy", "model": "gemini-4-neon"}}]
        pool = butler_settings.from_json({"worker_failover": {"enabled": True, "on_refusal": True, "rules": raw}}).worker_failover
        self.assertEqual((pool.enabled, pool.on_refusal, len(pool.rules)), (True, True, 2))
        self.assertEqual(pool.rules[0], TO_CLAUDE)
        again = butler_settings.from_json(butler_settings.to_json(butler_settings.Settings(worker_failover=pool)))
        self.assertEqual(again.worker_failover, pool)
        self.assertIsNone(butler_settings.worker_rules(raw + raw[:1]))  # A third rule.
        self.assertIsNone(butler_settings.worker_rules([{"from": {"harness": "codex"}, "to": {"harness": "claude"}}]))
        self.assertIsNone(butler_settings.worker_rules([{"from": {"harness": "codex", "model": "m"},
                                                         "to": {"harness": "codex", "model": "m"}}]))
        # A bad list in the file reads as no rules; the switches as they say.
        bad = butler_settings.from_json({"worker_failover": {"enabled": True, "rules": raw * 2}}).worker_failover
        self.assertEqual((bad.enabled, bad.rules), (True, ()))

    def test_a_rule_matches_its_source_route_and_never_its_own_target(self):
        pool = WorkerFailover(enabled=True, rules=(SAME_ENGINE, TO_CLAUDE))
        self.assertEqual(rules.rule_for(pool, "codex", "codex-model"), SAME_ENGINE)
        self.assertEqual(rules.rule_for(pool, "codex", "other"), TO_CLAUDE)  # A source without a model: any of its models.
        self.assertIsNone(rules.rule_for(pool, "agy", "gemini"))
        self.assertIsNone(rules.rule_for(WorkerFailover(enabled=True, rules=(TO_CODEX,)), "codex", "codex-model"))


class WorkerFailoverCase(UnifiedCase):
    def setUp(self):
        super().setUp()
        with mock.patch("covey.app.submission.start_at_once", return_value=False):
            self.receive("src", "first question")
        _, self.source = self.route("src")
        data = read_topic(self.source)
        data.update(harness_id="codex", model="codex-model", effort="high", model_settings_snapshot=True,
                    workspace_locked=True, harness_locked=True)
        write_topic(self.source, data)
        _, self.source = self.route("src")
        for record in list_job_records(self.ctx.state_dir, limit=0):  # Only the jobs set up below exist.
            job_path(self.ctx.state_dir, record["key"]).unlink()
        invalidate_directory(job_path(self.ctx.state_dir, "x").parent)
        self.app.runtime.jobs.by_id.clear()
        self.app.runtime.jobs.counter = 10
        self.gateway = SimpleNamespace(runtime=self.app.runtime, topics=self.app.topics, apps=self.app.apps, web_sync=None)
        self.codex = self.app.apps["codex"]

    def pool(self, *found, enabled=True, on_refusal=False):
        butler_settings.update(self.ctx.state_dir, worker_failover=WorkerFailover(enabled=enabled, on_refusal=on_refusal,
                                                                                 rules=tuple(found)))

    def topic(self):
        return read_topic(self.source)

    def failed(self, job_id=2, code="quota_exhausted", backend="codex", model="codex-model", **fields):
        """The topic's turn ``job_id``, failed with ``code`` on ``backend``/``model`` (its message id is its key)."""
        mid = f"om_m{job_id}"
        status = "cancelled" if fields.get("policy_stop") else "failed"
        record = upsert_job_record(self.ctx.state_dir, mid, topic_id=self.source.topic_id, chat_id="chat", job_id=job_id,
                                   message_id=mid, reply_to_message_id=self.source.reply_to_message_id, status=status,
                                   kind="chat", sender_id="owner", backend=backend, harness_id=backend, model=model,
                                   effort="high", model_settings_snapshot=True,
                                   binding_revision=self.topic().get("binding_revision", 1),
                                   user_text="把报告写完", prompt_text="把报告写完", workdir=str(self.work),
                                   workspace_name=self.source.workspace_name, history_path=str(self.source.history_path),
                                   **({} if fields.get("policy_stop") else {"failure_code": code}), **fields)
        return SimpleNamespace(job_id=job_id, message_id=mid, chat_id="chat", topic_id=self.source.topic_id), record

    def after(self, job):
        return moves.after_turn(self.gateway, self.codex, job, self.ctx)

    def queued(self):
        """The jobs queued since, in order (TaskControls.requeue's)."""
        found = []
        while not self.app.runtime.jobs.queue.empty():
            found.append(self.app.runtime.jobs.queue.get_nowait())
        return found


class AutomaticMoveTest(WorkerFailoverCase):
    def test_with_the_pool_off_no_topic_ever_changes_its_model(self):
        self.pool(TO_CLAUDE, enabled=False)
        job, record = self.failed(code="quota_exhausted")
        self.assertFalse(self.after(job))
        self.assertEqual((self.topic()["harness_id"], self.queued()), ("codex", []))
        self.assertNotIn(rules.STATE, find_job_record(self.ctx.state_dir, record["key"]))
        self.assertEqual(auto_retry.backup_name(self.ctx.state_dir, record), "")  # No button either.

    def test_a_spent_quota_moves_the_topic_to_its_backup_and_the_turn_goes_on_there(self):
        self.pool(TO_CLAUDE)
        job, record = self.failed(code="quota_exhausted")
        self.assertTrue(self.after(job))
        topic = self.topic()
        self.assertEqual((topic["harness_id"], topic["model"], topic["effort"]), ("claude", "claude-model", "high"))
        mark = topic[rules.FIELD]
        self.assertEqual((mark["from"]["harness"], mark["from"]["model"], mark["to"]["harness"], mark["reason"], mark["auto"]),
                         ("codex", "codex-model", "claude", "quota_exhausted", True))
        switch = topic["switches"][-1]
        self.assertEqual(switch["failover"], {"reason": "quota_exhausted", "auto": True, "check": []})
        self.assertIn("原模型额度用完", switch_handoff.failover_lines(switch))
        [went] = self.queued()
        self.assertEqual((went.harness_id, went.model, went.effort), ("claude", "claude-model", "high"))
        self.assertEqual(find_job_record(self.ctx.state_dir, went.message_id)["retry_of"], record["key"])
        self.assertEqual(find_job_record(self.ctx.state_dir, record["key"])[rules.STATE], rules.SWITCHED)
        self.assertGreater(rules.resting(self.ctx.state_dir, "codex", "codex-model"), time.time())
        bar = moves.page_status(topic)
        self.assertEqual((bar["from"]["label"], bar["to"]["label"], bar["reason_words"]),
                         ("Codex · Codex Model（high）", "Claude Code · Model（high）", "额度用完"))

    def test_a_rate_limit_or_a_server_fault_moves_only_once_it_holds_on(self):
        self.pool(TO_CLAUDE)
        target = TO_CLAUDE.target
        _, first = self.failed(job_id=2, code="rate_limited")
        self.assertEqual(rules.decide(self.ctx.state_dir, first, target), (False, "transient_rate_limit"))
        _, again = self.failed(job_id=3, code="rate_limited", auto_retry=1)  # The automatic retry after it, limited too.
        self.assertEqual(rules.decide(self.ctx.state_dir, again, target), (True, "sustained_rate_limited"))
        _, fault = self.failed(job_id=4, code="server_fault")
        self.assertEqual(rules.decide(self.ctx.state_dir, fault, target), (False, "single_server_fault"))
        job, fault_again = self.failed(job_id=5, code="server_fault", auto_fault=1)  # A 404 or 5xx twice in a row.
        self.assertEqual(rules.decide(self.ctx.state_dir, fault_again, target), (True, "repeated_server_fault"))
        self.assertTrue(self.after(job))
        self.assertEqual(self.topic()["harness_id"], "claude")
        self.assertIn("上游连续出错", switch_handoff.failover_lines(self.topic()["switches"][-1]))

    def test_a_pending_automatic_retry_on_the_old_route_is_cancelled_by_the_move(self):
        self.pool(TO_CLAUDE)
        job, record = self.failed(code="rate_limited", auto_retry=1, auto_retry_state="pending",
                                  auto_retry_at=time.time() + 600, auto_retry_attempt=2, auto_retry_kind="rate_limited")
        self.assertTrue(self.after(job))
        after = find_job_record(self.ctx.state_dir, record["key"])
        self.assertEqual((after["auto_retry_state"], after["auto_retry_note"]), ("cancelled", moves.CANCEL_REASON))
        [went] = self.queued()  # Its own chain of retries on the backup's route, counted from none.
        self.assertEqual((went.auto_retry, went.auto_fault, went.auto_total), (0, 0, 0))

    def test_a_refused_switch_leaves_the_pending_retry_and_the_topic_as_they_were(self):
        self.pool(TO_CLAUDE)
        job, record = self.failed(code="rate_limited", auto_retry=1, auto_retry_state="pending",
                                  auto_retry_at=time.time() + 600, auto_retry_attempt=2, auto_retry_kind="rate_limited")
        with mock.patch.object(moves, "switch_topic", side_effect=ValueError("本话题有回答正在提交或送达未确认")):
            self.assertFalse(self.after(job))
        after = find_job_record(self.ctx.state_dir, record["key"])
        self.assertEqual(after["auto_retry_state"], "pending")  # Still goes on by itself on the old route.
        self.assertNotEqual(after.get(rules.STATE), rules.SWITCHED)
        self.assertEqual((self.topic()["harness_id"], self.queued()), ("codex", []))

    def test_switched_with_nothing_queued_says_so_in_the_topic(self):
        self.pool(TO_CLAUDE)
        job, record = self.failed(code="quota_exhausted")
        with mock.patch.object(self.app.apps["claude"].controls, "requeue", side_effect=OSError("disk")):
            self.assertFalse(self.after(job))
        self.assertEqual(self.topic()["harness_id"], "claude")
        self.assertEqual(find_job_record(self.ctx.state_dir, record["key"])[rules.STATE], rules.SWITCHED)
        self.assertTrue(any("没能重新排上" in text for text in self.said()), self.said())

    def test_a_failure_inside_never_stops_the_steps_after_it(self):
        self.pool(TO_CLAUDE)
        job, _ = self.failed(code="quota_exhausted")
        with mock.patch.object(rules, "decide", side_effect=OSError("nfs")):
            self.assertFalse(self.after(job))
        self.assertTrue(any("worker failover after turn failed" in line for line in self.logs), self.logs[-3:])

    def test_proxy_and_device_topics_are_offered_nothing_anywhere(self):
        self.pool(TO_CLAUDE)
        for fields in ({"proxy": {"contact": "someone"}}, {"workdir": "devbox:/absolute/work"}):
            data = self.topic()
            write_topic(self.source, {**data, **fields})
            job, record = self.failed(code="quota_exhausted")
            self.assertEqual(auto_retry.backup_name(self.ctx.state_dir, record), "", fields)
            self.assertNotIn("backup", web_turns.failure_of(record, self.ctx.state_dir))
            went, said = moves.go_on(self.app.topics, self.ctx.state_dir, record, TO_CLAUDE.target, automatic=False,
                                     reason="quota_exhausted")
            self.assertIsNone(went)
            self.assertFalse(self.after(job))
            self.assertEqual(self.topic()["harness_id"], "codex")
            write_topic(self.source, data)

    def test_a_round_moves_once_so_the_topic_never_goes_back_and_forth(self):
        self.pool(TO_CLAUDE, TO_CODEX)
        job, record = self.failed(code="quota_exhausted")
        self.assertTrue(self.after(job))
        [went] = self.queued()
        self.app.runtime.jobs.by_id.clear()
        # The turn on the backup fails too, the same round (it retried the first): it stays where it is.
        moved = find_job_record(self.ctx.state_dir, went.message_id)
        upsert_job_record(self.ctx.state_dir, moved["key"], status="failed", failure_code="quota_exhausted")
        job2 = SimpleNamespace(job_id=went.job_id, message_id=went.message_id, chat_id="chat", topic_id=self.source.topic_id)
        self.assertFalse(moves.after_turn(self.gateway, self.app.apps["claude"], job2, self.ctx))
        self.assertEqual(self.topic()["harness_id"], "claude")
        self.assertEqual(self.queued(), [])
        after = find_job_record(self.ctx.state_dir, moved["key"])
        self.assertEqual((after[rules.STATE], after[rules.NOTE]), (rules.SKIPPED, "moved already this round"))

    def test_no_move_onto_a_route_that_rests(self):
        self.pool(TO_CLAUDE)
        rules.rest(self.ctx.state_dir, "claude", "claude-model", "rate_limited", time.time() + 900)
        job, record = self.failed(code="quota_exhausted")
        self.assertFalse(self.after(job))
        self.assertEqual(self.topic()["harness_id"], "codex")
        self.assertEqual(find_job_record(self.ctx.state_dir, record["key"])[rules.STATE], rules.SKIPPED)


class UncommittedChangesTest(WorkerFailoverCase):
    def dirty_repo(self):
        repo = self.root / "repo"
        repo.mkdir()
        init_git_repo(repo)
        (repo / "a.txt").write_text("one\n")
        commit_all(repo)
        (repo / "a.txt").write_text("half done\n")
        data = self.topic()
        data["repos"] = [{"name": "repo", "path": str(repo), "mode": "write", "worktree": str(repo), "source": "cli"}]
        write_topic(self.source, data)
        return repo

    def test_another_engine_over_uncommitted_changes_holds_and_the_click_carries_the_check(self):
        repo = self.dirty_repo()
        self.pool(TO_CLAUDE)
        job, record = self.failed(code="quota_exhausted")
        with mock.patch.object(self.codex.cards, "update_record_elements", return_value=True) as painted:
            self.assertFalse(self.after(job))
        self.assertEqual((self.topic()["harness_id"], self.queued()), ("codex", []))
        held = find_job_record(self.ctx.state_dir, record["key"])
        self.assertEqual(held[rules.STATE], rules.HELD)
        [element] = painted.call_args.args[2]
        self.assertEqual(element["element_id"], NOTE_ID)
        self.assertIn("git status", json.dumps(element, ensure_ascii=False))
        # 用备用模型接着做: the owner's click moves it, the check in the handoff.
        event = {"chat_id": "chat", "event_id": "ev-backup", "operator_id": "owner",
                 "action_value": {"kind": BACKUP_KIND, "topic_id": self.source.topic_id, "job_id": 2,
                                  "harness_id": "codex", "binding_revision": held["binding_revision"]}}
        with mock.patch("covey.app.turns.worker_failover.after_ack", side_effect=lambda work: work()):
            self.assertTrue(self.codex.worker_failover.backup_action(self.source, event))
        switch = self.topic()["switches"][-1]
        self.assertEqual((self.topic()["harness_id"], switch["failover"]["auto"]), ("claude", False))
        self.assertEqual([tree["path"] for tree in switch["failover"]["check"]], [str(repo)])
        lines = switch_handoff.failover_lines(switch)
        self.assertIn("git status", lines)
        self.assertIn(str(repo), lines)
        self.assertEqual(len(self.queued()), 1)

    def test_the_same_engine_moves_over_uncommitted_changes_with_the_check(self):
        self.dirty_repo()
        data = self.topic()
        write_topic(self.source, {**data, "work_mode": "adaptive"})
        self.pool(SAME_ENGINE)
        job, _ = self.failed(code="quota_exhausted")
        # The fixture's menu has one model per Harness, both in one pool here: the rule's own checks are tested above.
        with mock.patch.object(moves, "trouble", return_value=""), \
                mock.patch.object(rules, "decide", return_value=(True, "quota_exhausted")):
            self.assertTrue(self.after(job))
        switch = self.topic()["switches"][-1]
        self.assertEqual((self.topic()["model"], self.topic()["work_mode"]), ("flux/codex-model", "adaptive"))
        self.assertIn("git status", switch_handoff.failover_lines(switch))
        self.assertEqual(self.topic()[rules.FIELD]["from"]["work_mode"], "adaptive")
        self.queued()
        self.app.runtime.jobs.by_id.clear()
        for record in list_job_records(self.ctx.state_dir, limit=0):
            upsert_job_record(self.ctx.state_dir, record["key"], status="done")
        moves.restore(self.app.topics, self.ctx.state_dir, self.source.topic_id, "chat")
        self.assertEqual((self.topic()["model"], self.topic()["work_mode"]), ("codex-model", "adaptive"))


class CheckLineTest(unittest.TestCase):
    """What the next model is told of the write repositories a move found not clean: whose the changes are is to be
    checked against the task (staged, unstaged and new files apart, the commit they sat on), never said to be the previous
    model's; a repository whose state git could not read is said apart, not counted as its changes."""

    def test_the_kinds_of_changes_and_the_head_are_read_and_the_handoff_never_says_whose_they_are(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            for name in ("a.txt", "b.txt"):
                (repo / name).write_text("one\n")
            commit_all(repo)
            head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True,
                                  text=True).stdout.strip()
            (repo / "a.txt").write_text("staged\n")
            subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
            (repo / "b.txt").write_text("not staged\n")
            (repo / "new.txt").write_text("new\n")
            [tree] = rules.unsaved({"repos": [{"name": "repo", "path": str(repo), "mode": "write", "worktree": str(repo)}]})
        self.assertEqual({key: tree[key] for key in ("changes", "staged", "unstaged", "untracked")},
                         {"changes": 3, "staged": 1, "unstaged": 1, "untracked": 1})
        self.assertTrue(head.startswith(tree["head"]) and len(tree["head"]) == 8)
        line = rules.check_line([tree])
        self.assertIn("来源待核实", line)
        self.assertIn(f"已暂存 1 处、未暂存 1 处、未跟踪的新文件 1 处，切换时 HEAD 在 {tree['head']}", line)
        self.assertIn("只续做能确认属于本任务的部分", line)
        self.assertNotIn("上一个模型在这些写仓里留了", line)
        self.assertNotIn("状态未读到", line)

    def test_a_repository_git_could_not_read_is_said_apart(self):
        unread = {"name": "notes", "path": "/absolute/notes", "changes": -1}
        old = {"name": "old", "path": "/absolute/old", "changes": 2}  # A topic.json a release before the kinds wrote.
        line = rules.check_line([old, unread])
        first, second = line.splitlines()
        self.assertIn("old：/absolute/old（2 处）", first)
        self.assertNotIn("notes", first)
        self.assertIn("状态未读到（notes：/absolute/notes）", second)
        self.assertEqual(rules.tree_words([old, unread]), "old（2 处没提交）、notes（状态未读到）")
        with mock.patch.object(rules.subprocess, "Popen", side_effect=OSError("no git")):
            self.assertEqual(rules.unsaved({"workdir": str(Path(__file__).resolve().parents[1])})[0]["changes"], -1)
        switch = {"failover": {"reason": "quota_exhausted", "auto": True, "check": [unread, {"name": "broken"}]}}
        lines = switch_handoff.failover_lines(switch)
        self.assertIn("状态未读到", lines)
        self.assertNotIn("broken", lines)


class RefusalAndCardsTest(WorkerFailoverCase):
    REFUSED = {"kind": "refusal", "category": "frontier_llm", "scope": "main"}

    def test_a_refusal_card_offers_the_one_click_backup_first_and_moves_by_itself_only_when_asked(self):
        self.pool(TO_CLAUDE)
        job, record = self.failed(policy_stop=self.REFUSED, execution_status="cancelled")
        name = auto_retry.backup_name(self.ctx.state_dir, record)
        self.assertEqual(name, "Claude Code · Model")
        elements = auto_retry.failed_controls(self.source.topic_id, 2, record, False, name)
        row = next(e for e in elements if e.get("element_id") == "result_actions")
        first = row["columns"][0]["elements"][0]
        self.assertEqual((first["text"]["content"], first["value"]["kind"], first["type"]), (BACKUP_LABEL, BACKUP_KIND, "primary"))
        self.assertEqual(sum(1 for c in row["columns"] if c["elements"][0]["type"] == "primary"), 1)
        self.assertIn(name, json.dumps(elements, ensure_ascii=False))
        self.assertFalse(self.after(job))  # 遇到安全拒答自动交接 is off.
        self.assertEqual(self.topic()["harness_id"], "codex")
        self.pool(TO_CLAUDE, on_refusal=True)
        self.assertTrue(self.after(job))
        self.assertEqual(self.topic()["harness_id"], "claude")
        self.assertIn("安全拒答", switch_handoff.failover_lines(self.topic()["switches"][-1]))

    def test_a_limit_card_offers_it_beside_its_retry_and_the_page_gets_it_too(self):
        self.pool(TO_CLAUDE)
        _, record = self.failed(code="rate_limited")
        elements = auto_retry.failed_controls(self.source.topic_id, 2, record, False,
                                              auto_retry.backup_name(self.ctx.state_dir, record))
        row = next(e for e in elements if e.get("element_id") == "result_actions")
        kinds = [c["elements"][0]["value"]["kind"] for c in row["columns"]]
        self.assertEqual(kinds[:2], [BACKUP_KIND, "bridge_job_retry"])
        fail = web_turns.failure_of(record, self.ctx.state_dir)
        self.assertEqual((fail["backup"]["harness"], fail["backup"]["action"]), ("claude", web_turns.BACKUP))
        # Named as the topic's bar and the pool's rules name it, its budget and a provider's route too (moves.label_of).
        self.assertEqual(fail["backup"]["label"], "Claude Code · Model（high）")
        self.pool(SAME_ENGINE)
        self.assertEqual(web_turns.failure_of(record, self.ctx.state_dir)["backup"]["label"], "Codex · flux/Codex Model")
        self.assertNotIn(web_turns.BACKUP, fail["actions"])  # A page that does not know it draws nothing new.
        self.assertNotIn("backup", web_turns.failure_of(record))

    def test_the_click_goes_through_card_routing_and_the_old_card_is_stale_after(self):
        self.pool(TO_CLAUDE)
        _, record = self.failed(code="rate_limited")
        remember_topic_message(self.ctx.state_dir, self.source.topic_id, "chat", "om_card")
        value = {"kind": BACKUP_KIND, "topic_id": self.source.topic_id, "job_id": 2, "harness_id": "codex",
                 "binding_revision": record["binding_revision"]}
        event = {"chat_id": "chat", "event_id": "ev-1", "message_id": "om_card", "operator_id": "owner", "action_value": value}
        self.app.handle_card_action_event(event, self.ctx)
        wait_for(self, lambda: self.topic()["harness_id"] == "claude")
        wait_for(self, lambda: not self.app.runtime.jobs.queue.empty())
        self.assertEqual([(job.harness_id, job.model) for job in self.queued()], [("claude", "claude-model")])
        self.app.runtime.jobs.by_id.clear()
        self.app.handle_card_action_event({**event, "event_id": "ev-2"}, self.ctx)  # The same card, clicked again.
        wait_for(self, lambda: any(STALE_CARD in text for text in self.said()))
        self.assertEqual((self.topic()["harness_id"], self.queued()), ("claude", []))

    def test_switching_back_puts_the_topic_on_the_model_it_left(self):
        self.pool(TO_CLAUDE)
        job, _ = self.failed(code="quota_exhausted")
        self.assertTrue(self.after(job))
        [went] = self.queued()
        self.app.runtime.jobs.by_id.clear()
        with self.assertRaisesRegex(ValueError, "还有任务在排队或执行.*再切回原模型$"):  # Not while the turn on the backup is at work.
            moves.restore(self.app.topics, self.ctx.state_dir, self.source.topic_id, "chat")
        upsert_job_record(self.ctx.state_dir, find_job_record(self.ctx.state_dir, went.message_id)["key"], status="done")
        said = moves.restore(self.app.topics, self.ctx.state_dir, self.source.topic_id, "chat")
        self.assertIn("已切回原模型 Codex · Codex Model", said)
        self.assertIn("冷却", said)
        topic = self.topic()
        self.assertEqual((topic["harness_id"], topic["model"]), ("codex", "codex-model"))
        self.assertIsNone(moves.page_status(topic))
        with self.assertRaisesRegex(ValueError, "没在用备用模型"):
            moves.restore(self.app.topics, self.ctx.state_dir, self.source.topic_id, "chat")

    def test_the_page_moves_a_turn_whose_harness_was_turned_off_since_onto_its_backup(self):
        self.pool(TO_CLAUDE)
        _, record = self.failed(code="quota_exhausted")
        self.assertIn("backup", web_turns.failure_of(record, self.ctx.state_dir))  # The page draws the button: it must work.
        env = ButlerEnv(runtime=self.app.runtime, topics=self.app.topics, messenger=self.app.messenger, voice=self.app.voice,
                        state_dir=self.ctx.state_dir, profile=self.ctx.profile, settings=self.app.butler_env.settings)
        ops = Ops(env)
        row = {"topic_key": self.source.topic_id, "op_id": "op-backup"}
        with mock.patch.dict(self.app.topics.apps, clear=False) as apps:
            del apps["codex"]
            with self.assertRaisesRegex(ValueError, "Harness 现在不可用"):  # 检查并继续 still needs the turn's own Harness.
                ops.recover(self.ctx.state_dir, "chat", row, {"job_id": "2", "action": "continue"})
            said = ops.recover(self.ctx.state_dir, "chat", row, {"job_id": "2", "action": web_turns.BACKUP})
            self.assertRegex(said, r"已切到备用模型 Claude Code · Model 接着做（任务 #\d+）")
            self.assertEqual(self.topic()["harness_id"], "claude")
            self.assertEqual([(job.harness_id, job.model) for job in self.queued()], [("claude", "claude-model")])

    def test_a_stopped_turn_is_built_again_once_the_pool_changes_what_it_offers(self):
        """The page's ``failure.backup`` follows the pool: its topic's inputs move with what the pool offers it, and only then."""
        _, record = self.failed(code="rate_limited")
        state = Path(self.ctx.state_dir)
        collector = web_collect.Collector(SimpleNamespace(state_dir=state))

        def inputs():
            collector.look_inputs(state, "chat")
            return collector.inputs(state, "chat", self.source.topic_id, [record])

        off = inputs()
        butler_settings.update(state, digest_times="08:30")  # Another setting builds nothing again.
        self.assertEqual(inputs(), off)
        self.pool(TO_CLAUDE)
        on = inputs()
        self.assertNotEqual(on, off)
        self.pool(TO_CLAUDE, SAME_ENGINE)  # A rule that does not change what it offers.
        self.assertEqual(inputs(), on)
        self.pool(SAME_ENGINE)
        self.assertNotIn(on, (inputs(), off))
        self.pool(SAME_ENGINE, enabled=False)
        self.assertEqual(inputs(), off)


class PoolSettingsPageTest(web_base.SettingsCase):
    def op(self, **payload):
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": f"op-{time.monotonic()}", "payload": payload})

    def test_the_page_reads_the_pool_and_changes_it_through_its_rows(self):
        section = self.snap()["config"]["worker_failover"]
        self.assertEqual((section["enabled"], section["on_refusal"], section["rules"], section["max_rules"]),
                         (False, False, [], 2))
        self.assertEqual(section["kinds"]["rules"], settings_rows.WORKER_BACKUP_RULES)
        rule = [{"from": {"harness": "codex", "model": ""}, "to": {"harness": "claude", "model": "claude-model", "effort": "high"}}]
        self.assertEqual(self.op(what="row", kind=settings_rows.WORKER_BACKUP_RULES, option=json.dumps(rule))[0], "done")
        self.assertEqual(self.op(what="row", kind=settings_rows.WORKER_BACKUP, option="on")[0], "done")
        self.assertEqual(self.op(what="row", kind=settings_rows.WORKER_BACKUP_REFUSAL, option="on")[0], "done")
        pool = butler_settings.load(self.ctx.state_dir).worker_failover
        self.assertEqual((pool.enabled, pool.on_refusal, pool.rules), (True, True, (TO_CLAUDE,)))
        shown = self.snap()["config"]["worker_failover"]["rules"][0]
        self.assertEqual(shown["to"]["label"], "Claude Code · Model（high）")
        for bad in ([*rule, *rule, *rule],
                    [{"from": {"harness": "codex"}, "to": {"harness": "claude", "model": "not-on-the-menu"}}],
                    [{"from": {"harness": "codex"}, "to": {"harness": "claude", "model": "claude-model", "effort": "huge"}}]):
            state, _ = self.op(what="row", kind=settings_rows.WORKER_BACKUP_RULES, option=json.dumps(bad))
            self.assertEqual(state, "failed", bad)
        self.assertEqual(self.op(what="row", kind=settings_rows.WORKER_BACKUP, option="maybe")[0], "failed")
        self.assertEqual(butler_settings.load(self.ctx.state_dir).worker_failover.rules, (TO_CLAUDE,))
        state, words = self.op(what="row", kind=settings_rows.WORKER_BACKUP_RESTORE, option="0" * 16)
        self.assertEqual((state, words), ("failed", "没有这个话题"))

    def test_the_budget_the_page_offers_a_model_without_levels_is_saved_as_its_own_default(self):
        """模型自动管理 ('default', core/menu_choice.py plain_budgets) is the one budget of a model without levels."""
        rule = [{"from": {"harness": "codex", "model": ""}, "to": {"harness": "claude", "model": "claude-model", "effort": "default"}}]
        no_levels = SimpleNamespace(levels=(), runs=lambda effort: effort)
        with mock.patch.object(web_settings.budgets, "of", return_value=no_levels):
            self.assertEqual(self.op(what="row", kind=settings_rows.WORKER_BACKUP_RULES, option=json.dumps(rule))[0], "done")
        saved = butler_settings.load(self.ctx.state_dir).worker_failover.rules
        self.assertEqual(saved, (WorkerRule(WorkerRoute("codex"), WorkerRoute("claude", "claude-model", "")),))
        self.assertEqual(self.snap()["config"]["worker_failover"]["rules"][0]["to"]["label"], "Claude Code · Model")


if __name__ == "__main__":
    unittest.main()
