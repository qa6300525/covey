"""会话体检与第二批 WebSync 快速通道单测 (app/web_session.py, core/jobs.py, app/web_collect.py, app/web_ops.py, app/web_images.py, app/web_sync.py)."""
from __future__ import annotations

import dataclasses
import os
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import state_dir, write_job, write_topic

from covey.app import card_lanes, compaction, idle_compaction, project_lead, web_collect, web_images, web_ops, web_session
from covey.app.web_sync import OpLanes, WebSync
from covey.core import butler_settings, http_upstream, jobs as core_jobs, projects, web_sync
from covey.core.butler import butler_topic_id
from covey.core.history_storage import append_history
from covey.core.serving import LoopbackServer
from covey.core.state import write_json

BUTLER = "b" * 32
LEAD = "c" * 32
TOPIC = "d" * 32
CHAT = "oc_test_b2"
NOW = 1_800_000_000.0


def turn(job_id, session="s1", tokens=None, status="done", at=None, **fields):
    """A started turn's record: begun at ``at`` (else job_id minutes before NOW), ended a minute later."""
    begun = NOW - 3600 + job_id * 120 if at is None else at
    timings = {"backend_started": begun}
    if status not in ("running", "queued"):
        timings["execution_finished"] = begun + 60
    record = {"job_id": job_id, "session_id": session, "status": status, "timings": timings, **fields}
    if tokens is not None:
        record["context_tokens"] = tokens
    return record


class RunTest(unittest.TestCase):
    def test_the_session_is_the_newest_and_the_turns_before_it_on_the_same_one(self):
        records = [turn(1, "s0"), turn(2, "s1"), {"job_id": 3, "status": "failed"}, turn(4, "s1"), turn(5, "s1")]
        run, before = web_session.run_of(records)
        self.assertEqual([record["job_id"] for record in run], [2, 4, 5])
        self.assertEqual(before["job_id"], 1)
        self.assertEqual(web_session.run_of([{"job_id": 1, "status": "queued"}]), ([], None))

    def test_why_a_session_is_new(self):
        first = turn(2, "s1", harness_id="agy", binding_revision=2)
        self.assertEqual(web_session.started_why(first, None), "")
        self.assertEqual(web_session.started_why(first, turn(1, "s0", harness_id="claude", binding_revision=1)), "binding")
        self.assertEqual(web_session.started_why(first, turn(1, "s0", status="failed", harness_id="agy", binding_revision=2)), "prev_failed")
        self.assertEqual(web_session.started_why(first, turn(1, "s0", harness_id="agy", binding_revision=2)), "")
        self.assertEqual(web_session.started_why(turn(2, "s1", session_rebuild_reason="tokens"), turn(1, "s0")), "tokens")

    def test_compactions_are_counted_from_the_turns_and_the_idle_one_after_the_last(self):
        run = [turn(1, tokens=100_000), turn(2, tokens=190_000), turn(3, tokens=60_000),
               turn(4, tokens=90_000, compactions=2), turn(5, tokens=80_000, compaction_requested={"at": 1})]
        count, at = web_session.compactions(run, {})
        self.assertEqual(count, 1 + 2 + 1)
        self.assertEqual(at, run[-1]["timings"]["backend_started"])
        between = run[1]["timings"]["execution_finished"] + 5
        self.assertEqual(web_session.compactions(run[:3], {"at": between, "session_id": "s1"}), (1, between))
        after = run[-1]["timings"]["execution_finished"] + 90
        self.assertEqual(web_session.compactions(run, {"at": after, "session_id": "s1"}), (5, after))
        self.assertEqual(web_session.compactions(run, {"at": after, "session_id": "other"})[0], 4)
        self.assertEqual(web_session.compactions(run[:2], {}), (0, None))


class ButlerTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        write_topic(self.state, topic_id=BUTLER, main_thread=True, harness_id="claude")
        butler_settings.save(self.state, dataclasses.replace(butler_settings.load(self.state), compact_tokens=150_000))
        self.folder = Path(self.state) / "topics" / BUTLER

    def health(self, records, running=False):
        return web_session.health(self.state, BUTLER, records, butler=True, running=running, now=NOW)

    def test_under_the_line_it_goes_on(self):
        found = self.health([turn(1, "s0", status="failed"), turn(2, tokens=50_000), turn(3, tokens=67_000)])
        self.assertEqual(found["mode"], "compact")
        self.assertEqual(found["threshold"], 150_000)
        self.assertEqual((found["turns"], found["tokens"], found["compactions"], found["compacted_at"]), (2, 67_000, 0, None))
        self.assertEqual(found["started_why"], "prev_failed")
        self.assertEqual(found["next"], {"code": "below", "what": "none", "when": ""})
        self.assertNotIn("idle_reset", found)
        self.assertEqual(self.health([]), {})

    def test_its_compaction_requests_and_the_compaction_under_way(self):
        records = [turn(1, tokens=160_000)]
        self.assertEqual(self.health(records)["next"]["code"], "over")
        request = self.folder / compaction.FLAG
        write_json(request, {"at": NOW, "tokens": 160_000, "threshold": 150_000, "idle": True})
        self.assertEqual(self.health(records)["next"], {"code": "idle", "what": "compact", "when": "idle"})
        write_json(request, {"at": NOW, "tokens": 230_000, "threshold": 150_000, "idle": True})
        self.assertEqual(self.health(records)["next"]["code"], "fallback")
        write_json(request, {"at": NOW, "tokens": 160_000, "threshold": 150_000, "idle": True, "failed": True})
        self.assertEqual(self.health(records)["next"], {"code": "failed", "what": "compact", "when": "before_turn"})
        write_json(request, {"at": NOW, "job_id": 1, "click": ""})
        self.assertEqual(self.health(records)["next"]["code"], "pending")
        mark = idle_compaction.run_dir(self.state, BUTLER) / idle_compaction.MARK
        write_json(mark, {"request_path": str(request), "started_at": NOW})
        self.assertEqual(self.health(records)["next"], {"code": "compacting", "what": "compact", "when": "now"})
        self.assertEqual(self.health(records, running=True)["next"], {"code": "running", "what": "none", "when": "after_turn"})

    def test_compacted_since_its_last_turn_and_the_line_off(self):
        records = [turn(1, tokens=170_000)]
        ended = records[0]["timings"]["execution_finished"]
        write_json(self.folder / idle_compaction.COMPACTED, {"at": ended + 200, "session_id": "s1", "job": "x"})
        found = self.health(records)
        self.assertEqual(found["next"]["code"], "compacted")
        self.assertEqual((found["compactions"], found["compacted_at"]), (1, ended + 200))
        butler_settings.save(self.state, dataclasses.replace(butler_settings.load(self.state), compact_tokens=0))
        found = self.health(records)
        self.assertEqual((found["threshold"], found["next"]["code"]), (0, "off"))


class LeadTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)

    def health(self, records, model="claude-opus-5", now=NOW, running=False):
        return web_session.health(self.state, LEAD, records, butler=False, model=model, running=running, now=now)

    def test_its_line_is_a_new_session_and_the_next_turn_says_why(self):
        records = [turn(1, "s0", tokens=310_000, model="claude-opus-5"),
                   turn(2, tokens=240_000, model="claude-opus-5", session_rebuild_reason="tokens"),
                   turn(3, tokens=288_000, model="claude-opus-5")]
        found = self.health(records)
        self.assertEqual((found["mode"], found["threshold"], found["idle_reset"]), ("rebuild", project_lead.RESET_TOKENS, project_lead.RESET_IDLE))
        self.assertEqual((found["turns"], found["started_why"], found["tokens"]), (2, "tokens", 288_000))
        self.assertEqual(found["next"], {"code": "below", "what": "none", "when": ""})
        self.assertEqual(found["ended_at"], records[-1]["timings"]["execution_finished"])
        over = records + [turn(4, tokens=300_001, model="claude-opus-5")]
        self.assertEqual(self.health(over)["next"], {"code": "tokens", "what": "rebuild", "when": "before_turn"})
        self.assertEqual(self.health(records, now=NOW + 25 * 3600)["next"]["code"], "idle_day")
        moved = self.health(records, model="claude-sonnet-5")["next"]
        self.assertEqual((moved["code"], moved["what"]), ("model", "rebuild"))
        self.assertTrue(moved["before"] and moved["after"] and moved["before"] != moved["after"])
        running = self.health(records + [turn(4, status="running", model="claude-opus-5")], running=True)
        self.assertEqual((running["next"]["code"], running["ended_at"], running["tokens"]), ("running", None, 288_000))

    def test_rebuild_reads_the_records_it_is_given_as_it_reads_its_own(self):
        write_job(self.state, "lead-1", topic_id=LEAD, chat_id="oc_x", job_id=1, status="done", model="claude-opus-5",
                  context_tokens=300_001, session_id="s1", timings={"execution_finished": NOW - 60})
        records = core_jobs.topic_job_records(self.state, LEAD)
        self.assertEqual(project_lead.rebuild(self.state, LEAD, "", "claude-opus-5", NOW, "s1", records=records),
                         project_lead.rebuild(self.state, LEAD, "", "claude-opus-5", NOW, "s1"))
        self.assertEqual(project_lead.rebuild(self.state, LEAD, "", "claude-opus-5", NOW, "s1", records=[]), ("", ""))


class Batch2BackendTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)

    def test_records_dir_ensures_private_dir_once_per_path(self):
        calls = []
        real = core_jobs.ensure_private_dir
        with mock.patch.object(core_jobs, "_MADE_FOLDERS", set()), \
                mock.patch.object(core_jobs, "ensure_private_dir", side_effect=lambda p: calls.append(p) or real(p)):
            core_jobs.records_dir(self.state)
            core_jobs.records_dir(self.state)
            self.assertEqual(len(calls), 1)

    def test_reads_and_writes_of_jobs_dir_ensure_private_dir_once_per_path(self):
        # UP-10② (bdae171f): jobs_dir caches per process for both reads and writes so chmod does not stall on directory locks.
        state = self.state / "fresh"
        with mock.patch.object(core_jobs, "ensure_private_dir", wraps=core_jobs.ensure_private_dir) as ensure:
            for n in range(3):
                core_jobs.topic_job_records(state, TOPIC)
                core_jobs.select_job_records(state, None)
                core_jobs.upsert_job_record(state, f"k{n}", topic_id=TOPIC, chat_id=CHAT, job_id=n + 1, status="waiting_user")
                self.assertIsNotNone(core_jobs.transition_job_record(state, f"k{n}", {"waiting_user"}, status="continued"))
            self.assertEqual(ensure.call_count, 1)
        self.assertEqual((state / "jobs").stat().st_mode & 0o777, 0o700)
        self.assertEqual(core_jobs.find_job_record(state, "k2")["status"], "continued")

    def test_steps_expired_only_after_seven_days(self):
        self.assertFalse(web_collect.steps_expired({"ended_at": 0}, NOW))
        self.assertFalse(web_collect.steps_expired({"ended_at": NOW - 6 * 86400}, NOW))
        self.assertTrue(web_collect.steps_expired({"ended_at": NOW - 8 * 86400}, NOW))

    def test_aimed_routes_single_room_pick_to_target_instead_of_butler(self):
        logs = []
        ops = web_ops.Ops(SimpleNamespace(runtime=SimpleNamespace(log=logs.append), state_dir=self.state))
        butler = butler_topic_id(CHAT)
        self.assertEqual(ops.aimed(butler, {"room": True, "to": [LEAD]}), LEAD)
        self.assertEqual(ops.aimed(butler, {"room": True, "to": [LEAD], "integrator": TOPIC}), butler)
        self.assertEqual(ops.aimed(butler, {"room": True, "to": [LEAD], "quote": {"collab": "c1"}}), butler)
        self.assertEqual(ops.aimed(TOPIC, {"to": [LEAD]}), TOPIC)

    def test_lead_say_while_asking_starts_new_turn_and_leaves_question_open(self):
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            pid = "p" * 24
            rec = projects.new_record(chat_id=CHAT, name="专项A", project_id=pid)
            lead_id = rec["lead_topic_id"]
            write_json(projects.record_path(self.state, pid), rec)
            write_topic(self.state, topic_id=lead_id, chat_id=CHAT, harness_id="claude", project={"id": pid, "role": "lead"})
            write_json(self.state / "questions" / "qlead123.json", {
                "token": "qlead123", "chat_id": CHAT, "topic_id": lead_id, "status": "pending", "created_at": NOW,
                "questions": [{"id": "q1", "question": "要继续吗？", "options": []}],
            })
            queued = []
            app = SimpleNamespace(
                harness=SimpleNamespace(context=SimpleNamespace(state_dir=self.state, default_workdir=self.state)),
                submission=SimpleNamespace(
                    event_context=lambda base, ev: SimpleNamespace(state_dir=self.state, topic_id=lead_id, history_path=self.state / "topics" / lead_id / "history.jsonl"),
                    enqueue_chat_job=lambda ctx, text, chat, msg, **kw: queued.append((ctx.topic_id, msg, text)) or SimpleNamespace(job_id=1),
                ),
                steering=SimpleNamespace(steer_stage=lambda j: "ended"),
                controls=SimpleNamespace(),
            )
            env = SimpleNamespace(
                state_dir=self.state,
                runtime=SimpleNamespace(
                    log=lambda _: None,
                    owner_open_id="ou_owner",
                    access=SimpleNamespace(owner_chat=lambda: CHAT, is_owner=lambda _: True),
                    jobs=SimpleNamespace(topic_jobs=lambda t, c: []),
                ),
                topics=SimpleNamespace(target=lambda s, t, c: None, apps={"claude": app}),
            )
            ops = web_ops.Ops(env)
            with mock.patch("covey.app.butler_projects.lead_target", return_value=(app, SimpleNamespace(topic_id=lead_id, state_dir=self.state))):
                found_app, found_ctx = ops.topic(self.state, CHAT, lead_id)
                self.assertIs(found_app, app)
                self.assertEqual(found_ctx.topic_id, lead_id)
                state, msg = ops.run({"op_id": "op-lead-1", "seq": 1, "kind": "say", "topic_key": butler_topic_id(CHAT),
                                      "payload": {"text": "先汇报一下", "room": True, "to": [lead_id]}})
                self.assertEqual(state, "done", msg)
                self.assertIn("已开下一轮", msg)
                self.assertEqual(queued, [(lead_id, "web-op-lead-1", "先汇报一下")])

    def test_web_images_upload_only_filters_topics(self):
        img_dir = self.state / "topics" / TOPIC / "incoming_media"
        other_dir = self.state / "topics" / LEAD / "incoming_media"
        img_dir.mkdir(parents=True)
        other_dir.mkdir(parents=True)
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        f1 = img_dir / "a.png"
        f2 = other_dir / "b.png"
        f1.write_bytes(png)
        f2.write_bytes(png + b"1")
        wi = web_images.WebImages(self.state)
        wi.refs([(f1, "")], "sent", TOPIC, NOW, NOW, stable=True)
        wi.refs([(f2, "")], "sent", LEAD, NOW, NOW, stable=True)
        seen = []

        class FakeClient:
            def request(self, method, path, body=None):
                seen.append((path, body.get("id") if isinstance(body, dict) else None))
                return {"have": []}

        with mock.patch.object(web_images, "encode", return_value=(10, 10, png, png, "image/png")):
            touched = wi.upload(FakeClient(), NOW, only={TOPIC})
        self.assertEqual(touched, {TOPIC})
        self.assertIn(str(f2), wi.pending)
        self.assertNotIn(str(f1), wi.pending)

    def test_op_lanes_and_after_ack_follow_up_runs_after_ack(self):
        events = []
        lanes = OpLanes(events.append)
        done1 = lanes.put("topic:a", lambda: events.append("a1"))
        done2 = lanes.put("topic:a", lambda: events.append("a2"))
        self.assertTrue(done1.wait(2.0))
        self.assertTrue(done2.wait(2.0))
        self.assertEqual(events, ["a1", "a2"])

        order = []
        upserts = []

        def handle(handler, body):
            if handler.path.startswith("/sync/inbox"):
                ans = {"items": [{"seq": 1, "op_id": "op1", "kind": "say", "topic_key": TOPIC, "payload": {"text": "hi"}}]}
            elif handler.path.startswith("/sync/ack"):
                order.append("ack")
                ans = {"ok": True}
            elif handler.path.startswith("/sync/upsert"):
                upserts.append(body)
                ans = {"ok": True}
            else:
                ans = {"ok": True}
            raw = str.encode(__import__("json").dumps(ans))
            handler.send_response(200)
            handler.send_header("Content-Length", str(len(raw)))
            handler.end_headers()
            handler.wfile.write(raw)

            with LoopbackServer(handle, "b2-web") as server:
                key = self.state / "k.txt"
                key.write_text("k123\n")
                cfg = self.state / "w.json"
                write_json(cfg, {"base_url": server.base_url, "key_file": str(key)})
                write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=1, origin={"title": "T1"})
                write_job(self.state, "j1", topic_id=TOPIC, chat_id=CHAT, job_id=1, status="done")

                def enqueue(ctx, content, chat, message, **kw):
                    card_lanes.after_ack(lambda: order.append("card"))
                    return SimpleNamespace(job_id=2)

                app = SimpleNamespace(
                    harness=SimpleNamespace(context=object()),
                    submission=SimpleNamespace(
                        event_context=lambda base, ev: SimpleNamespace(state_dir=self.state, topic_id=TOPIC, history_path=self.state / "topics" / TOPIC / "history.jsonl"),
                        enqueue_chat_job=enqueue,
                    ),
                    steering=SimpleNamespace(steer_stage=lambda j: "ended"),
                )
                runtime = SimpleNamespace(
                    log=lambda _: None, shutdown=threading.Event(), owner_open_id="ou_owner",
                    access=SimpleNamespace(owner_chat=lambda: CHAT),
                    jobs=SimpleNamespace(topic_jobs=lambda t, c: []),
                )
                env = SimpleNamespace(state_dir=self.state, runtime=runtime, topics=SimpleNamespace(
                    target=lambda s, t, c: (app, SimpleNamespace(topic_id=TOPIC, state_dir=s), {}) if t == TOPIC else None,
                    apps={"claude": app},
                ))
                with mock.patch.dict(os.environ, {web_sync.ENV: "1", web_sync.CONFIG_ENV: str(cfg)}):
                    sync = WebSync(runtime, env)
                    sync.client.opener = http_upstream.opener(direct=True)
                    sync.sent_loaded = True
                    sync.inbox_once()
                    self.assertEqual(sync.ledger.get("op1")["state"], "done", sync.ledger.get("op1"))
                    self.assertEqual(order, ["ack", "card"])
                    pushed = sync.touch_once(NOW)
                    self.assertGreater(pushed, 0)


if __name__ == "__main__":
    unittest.main()
