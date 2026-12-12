"""What the shared bridge promises for every backend, proven once per invariant.

BackendContractTests runs one real turn per live backend (support.backend_drivers)
through the worker, saved results, retry, outbox and session guard; only the model
boundary, Git discovery and the Feishu transport are simulated. HarnessContractTests
and SharedResultGateTests hold the Harness interface and the worker's result gate
against fake backends and deliberately inconsistent results.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import io
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context
from support.sessions import write_session_id
from support.step_contract import StepDriver, check_step_lifecycle
from support.backend_drivers import DRIVERS, QUESTION, point_session_at_other, seed_checkpoint_question
from support.worker_seams import leave_out_side_work
from support.fake_lark import MemoryTransport, install_card_transport
from support.world import harness_app
from support.records import write_topic

import covey.core.session_guard as guards
from covey.app.turns.outbox import tick
from covey.core.result import STATUS_MESSAGES
from covey.cards.review import answer_lead, answer_summary
from covey.backends.acp.events import AcpEventAdapter
from covey.backends.agy.bridge import AntigravityEventAdapter
from covey.backends.claude.bridge import ClaudeBackend
from covey.backends.claude.events import ClaudeEventAdapter
from covey.backends.codex.bridge import CodexBackend
from covey.backends.codex.events import CodexEventAdapter
from covey.backends.dsh.bridge import DshEventAdapter
from covey.core.harness import HarnessRegistry, JobCancelled, RunInputs, RunRequest, RunResult
from covey.core.jobs import BridgeReplyJob, find_job_record
from covey.core.protocol import HarnessEvent
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.saved_results import _index, has_saved_reply, load_authorized_reply
from covey.core.session_guard import session_is_blocked
from covey.core.attachments import native_image_attachments
from covey.feishu.transport import Failure, set_failure


# Whether another process could take a lock file now: what a task runner's next candidate would meet.
LOCK_PROBE = """
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDWR)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print("free")
except BlockingIOError:
    print("held")
"""


def bodies(run, since=0):
    return [event for event in run.tx.events[since:] if event["kind"] in {"text", "file"}]


class BackendContractTests(unittest.TestCase):
    def cases(self, scenario, resumes=(True,)):
        for driver in DRIVERS:
            if scenario in driver.scenarios:
                for resume in resumes:
                    yield driver, resume

    def assert_saved_candidate(self, run, record, status):
        self.assertEqual(record["execution_status"], status)
        self.assertIs(record["verified_reply_authorized"], True)
        self.assertEqual(record["result_retry_policy"], "saved_delivery_only")
        self.assertEqual(run.authorize.call_count, 1)
        # Until the turn ends, the reply is an unauthorized candidate and its session is held.
        self.assertTrue(run.candidates)
        for row in run.candidates:
            self.assertEqual((row["state"], row["authorized"], row["sid_blocked"]), ("candidate", False, True))
        reply, outcome = load_authorized_reply(run.ctx, record, run.driver.name, run.job.chat_id)
        self.assertEqual(reply.text, run.body)
        self.assertEqual(reply.session_id, run.sid)
        self.assertEqual(reply.run_id, run.job.bridge_run_id)
        self.assertEqual(outcome.reply_fingerprint, reply.fingerprint)
        self.assertEqual(outcome.job_status, status)
        return reply, outcome

    def assert_redelivered_once(self, run, status):
        """The saved body goes out once more on retry; nothing runs, no session changes."""
        first = bodies(run)
        self.assertTrue(first)
        self.assertFalse(any(event["ok"] for event in first))
        calls, cas, protections = run.backend_run.call_count, run.cas.call_count, run.finalize_session.call_count
        run.tx.ok = True
        before = len(run.tx.events)
        self.assertIn("重新投递", run.app.controls.retry_topic(run.ctx, run.job.chat_id, "om-retry-one", job_id=run.job.job_id))
        sent = [event for event in bodies(run, before) if event["ok"]]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["text"], first[-1]["text"])
        if "key" in sent[0]:
            self.assertEqual((sent[0]["key"], sent[0]["chat"], sent[0]["reply_to"]),
                             (first[-1]["key"], run.job.chat_id, run.ctx.reply_to_message_id))
        record = find_job_record(run.ctx.state_dir, run.job.message_id)
        self.assertIs(record["delivery_ok"], True)
        self.assertEqual(record["execution_status"], status)
        count = len(run.tx.events)
        self.assertIn("已送达", run.app.controls.retry_topic(run.ctx, run.job.chat_id, "om-retry-two", job_id=run.job.job_id))
        self.assertEqual(len(run.tx.events), count)
        self.assertEqual((run.backend_run.call_count, run.cas.call_count, run.finalize_session.call_count),
                         (calls, cas, protections))
        self.assertTrue(run.app.runtime.jobs.queue.empty())
        return record, sent[0]["text"]

    def assert_no_question(self, run):
        run.defer_question.assert_not_called()
        run.deliver_question.assert_not_called()
        self.assertFalse(list((run.ctx.state_dir / "questions").glob("*.json")))
        self.assertFalse(any(QUESTION in event.get("text", "") for event in run.tx.events))

    def test_a_saved_reply_is_redelivered_once_without_rerunning_the_model(self):
        for driver, resume in self.cases("complete", resumes=(False, True)):
            with self.subTest(driver, resume=resume), driver.run(self, "complete", resume=resume) as run:
                record = run.process()
                self.assertEqual(record["status"], "failed")  # Only the first send failed.
                self.assertIs(record["delivery_ok"], False)
                _, outcome = self.assert_saved_candidate(run, record, "done")
                self.assertTrue(outcome.resume_allowed)
                self.assertFalse(session_is_blocked(run.ctx, driver.name, run.sid))
                self.assertEqual(run.app.sessions.capture_session(run.ctx)[1], run.sid)
                self.assertTrue(any(call.args[3:] == (run.sid if resume else None, run.sid)
                                    for call in run.cas.call_args_list))
                record, text = self.assert_redelivered_once(run, "done")
                self.assertEqual(record["status"], "done")
                self.assertEqual(text, run.body)
                self.assertEqual(run.app.sessions.capture_session(run.ctx)[1], run.sid)
                self.assert_no_question(run)

    def test_a_partial_reply_goes_out_with_its_notice_and_the_session_stays_sealed(self):
        for driver, _ in self.cases("partial"):
            with self.subTest(driver), driver.run(self, "partial", on_candidate=seed_checkpoint_question) as run:
                record = run.process()
                _, outcome = self.assert_saved_candidate(run, record, "failed")
                self.assertEqual(outcome.status, "failed")
                self.assertFalse(outcome.resume_allowed)
                self.assertTrue(session_is_blocked(run.ctx, driver.name, run.sid))
                self.assertIsNone(run.app.sessions.read_session_id(run.ctx.session_path))
                _, text = self.assert_redelivered_once(run, "failed")
                self.assertTrue(text.endswith(run.body))
                self.assertIn("未全部完成", text)
                self.assertIn("不可续接", text)
                for secret in run.secrets:
                    self.assertNotIn(secret, text)
                self.assert_no_question(run)
                # A stale pointer cannot reopen the sealed session, even after redelivery.
                write_session_id(run.ctx.session_path, run.sid)
                self.assertIsNone(run.app.sessions.capture_session(run.ctx)[1])
                self.assertTrue(session_is_blocked(run.ctx, driver.name, run.sid))
                self.assertEqual(run.backend_run.call_count, 1)
                driver.check_sealed(run)

    def test_a_reply_verified_before_a_stop_goes_out_with_its_notice_and_the_session_stays_sealed(self):
        """停止 just as the reply was verified (support/backend_drivers.py ``stopped``): the turn ends cancelled, its reply
        is authorized and goes out with the stopped notice, once, and the session stays sealed like a partial one's."""
        for driver, _ in self.cases("stopped"):
            with self.subTest(driver), driver.run(self, "stopped", on_candidate=seed_checkpoint_question) as run:
                record = run.process()
                _, outcome = self.assert_saved_candidate(run, record, "cancelled")
                self.assertEqual(outcome.status, "cancelled")
                self.assertFalse(outcome.resume_allowed)
                self.assertTrue(session_is_blocked(run.ctx, driver.name, run.sid))
                self.assertIsNone(run.app.sessions.read_session_id(run.ctx.session_path))
                _, text = self.assert_redelivered_once(run, "cancelled")
                self.assertEqual(text, ExecutionOutcome("cancelled", "cancelled").notice() + "\n\n" + run.body)
                self.assert_no_question(run)
                write_session_id(run.ctx.session_path, run.sid)
                self.assertIsNone(run.app.sessions.capture_session(run.ctx)[1])
                self.assertEqual(run.backend_run.call_count, 1)
                driver.check_sealed(run)

    def test_a_partial_failure_never_clears_a_newer_session_pointer(self):
        for driver, _ in self.cases("partial"):
            with self.subTest(driver), driver.run(self, "partial", on_candidate=point_session_at_other) as run:
                record = run.process()
                self.assert_saved_candidate(run, record, "failed")
                self.assertEqual(run.app.sessions.read_session_id(run.ctx.session_path), driver.other_sid)
                self.assertTrue(session_is_blocked(run.ctx, driver.name, run.sid))
                self.assertFalse(session_is_blocked(run.ctx, driver.name, driver.other_sid))
                self.assert_redelivered_once(run, "failed")
                self.assertEqual(run.app.sessions.read_session_id(run.ctx.session_path), driver.other_sid)

    def test_a_failed_turn_never_authorizes_or_sends_its_text(self):
        for driver, _ in self.cases("failed"):
            with self.subTest(driver), driver.run(self, "failed", send_ok=True) as run:
                record = run.process()
                self.assertEqual(record["execution_status"], "failed")
                self.assertFalse(record.get("verified_reply_authorized", False))
                self.assertEqual(run.authorize.call_count, 0)
                self.assertTrue(run.secrets)
                for secret in run.secrets:
                    self.assertNotIn(secret, record["final_text"])
                    for event in run.tx.events:
                        self.assertNotIn(secret, event.get("text", ""))
                notices = [event for event in run.tx.events if event["kind"] == "text" and event["ok"]]
                self.assertTrue(notices and all(event["text"].strip() for event in notices))
                self.assertTrue(session_is_blocked(run.ctx, driver.name, run.sid))
                self.assertIsNone(run.app.sessions.read_session_id(run.ctx.session_path))
                with self.assertRaises((ValueError, OSError)):  # OSError: nothing was ever saved.
                    load_authorized_reply(run.ctx, record, driver.name, run.job.chat_id)
                count = len(bodies(run))
                response = run.app.controls.retry_topic(run.ctx, run.job.chat_id, "om-retry", job_id=run.job.job_id)
                tick(run.app, run.ctx)  # Nor does the outbox publish anything.
                self.assertEqual(len(bodies(run)), count)
                for event in run.tx.events:
                    self.assertFalse(any(secret in event.get("text", "") for secret in run.secrets))
                self.assertEqual(run.backend_run.call_count, 1)
                if has_saved_reply(run.ctx, record):  # The preserved text is refused, not redelivered.
                    self.assertIn("不会重新执行", response)
                    self.assertTrue(run.app.runtime.jobs.queue.empty())
                else:  # Nothing was saved: retry is a fresh run of the request.
                    self.assertIn("重新入队", response)

    def test_a_redelivery_sends_without_holding_the_verified_results_lock(self):
        """Every task runner takes that one lock for each candidate and each turn's end: a redelivery holds
        it only to check the saved reply, never across the Feishu send (rule 1)."""
        for driver, _ in self.cases("partial"):
            with self.subTest(driver), driver.run(self, "partial") as run:
                fresh = self.restarted_after_an_ambiguous_send(run)
                index = _index(run.ctx.state_dir, find_job_record(run.ctx.state_dir, run.job.message_id)["key"])
                lock, seen = index.parent / ".locks" / (index.name + ".lock"), []

                def probing_send(*args, **kwargs):
                    probe = subprocess.run([sys.executable, "-c", LOCK_PROBE, str(lock)], capture_output=True,
                                           text=True, timeout=30)
                    seen.append(probe.stdout.strip())
                    return run.tx.send_text(*args, **kwargs)

                fresh.messenger.send_message = probing_send
                tick(SimpleNamespace(runtime=fresh.runtime, apps={fresh.spec.name: fresh}), run.ctx,
                     now=time.time() + 1000)
                self.assertEqual(seen, ["free"])
                after = find_job_record(run.ctx.state_dir, run.job.message_id)
                self.assertEqual((after["delivery_ok"], after["outbox_state"]), (True, "delivered"))

    def test_a_saved_reply_goes_as_the_same_answer_card_on_every_send(self):
        """The answer card is made of the saved reply, the topic and the turn's status alone: the outbox's
        retry after a send that may have landed carries the same card under the same key, so its receipt
        lets it through and Feishu's uuid keeps it one message."""
        for driver, _ in self.cases("partial"):
            with self.subTest(driver), driver.run(self, "partial") as run:
                fresh = self.restarted_after_an_ambiguous_send(run)
                tick(SimpleNamespace(runtime=fresh.runtime, apps={fresh.spec.name: fresh}), run.ctx,
                     now=time.time() + 1000)
                first, retry = [event for event in bodies(run)
                                if event["kind"] == "text" and event["text"].endswith(run.body)]
                # The same key and text, the same answer in the card; what follows it (the answer card's 产物 and
                # 输入/输出, cards/answer_card.py) is drawn as it stands at each send: one message whichever lands.
                self.assertEqual((retry["key"], retry["text"], retry["card"]["body"]["elements"][0]),
                                 (first["key"], first["text"], first["card"]["body"]["elements"][0]))
                self.assertEqual(first["card"]["config"]["summary"]["content"],
                                 answer_summary("#7", "failed", answer_lead(run.body)))
                self.assertTrue(first["card"]["body"]["elements"][0]["content"].endswith(run.body))

    def restarted_after_an_ambiguous_send(self, run):
        """``run``'s one turn, its first send one that may have landed; then a Bridge started afresh on the same state,
        sending for real (its ``messenger.send_message`` is the transport's: a test may wrap it)."""
        send = run.app.messenger.send_message

        def ambiguous_send(*args, **kwargs):
            value = send(*args, **kwargs)
            set_failure(Failure("network_timeout", True, True))
            return value

        run.app.messenger.send_message = ambiguous_send
        run.process()
        write_topic(run.ctx, {"chat_id": run.job.chat_id, "harness_id": run.driver.name})
        fresh = harness_app(run.app.spec, run.app.backend, type(run.app.store)())
        run.tx.ok = True
        fresh.messenger.send_message = run.tx.send_text
        fresh.artifacts.send_result_file = run.tx.send_file
        fresh.cards.replace_record_card = mock.Mock(return_value=True)
        fresh.harness.context = run.ctx
        return fresh

    def test_after_a_restart_the_outbox_sends_only_the_authorized_reply(self):
        for driver, _ in self.cases("partial"):
            with self.subTest(driver), driver.run(self, "partial") as run:
                send = run.app.messenger.send_message

                def ambiguous_send(*args, **kwargs):  # The send may or may not have landed.
                    value = send(*args, **kwargs)
                    set_failure(Failure("network_timeout", True, True))
                    return value

                run.app.messenger.send_message = ambiguous_send
                run.process()
                self.assertEqual(find_job_record(run.ctx.state_dir, run.job.message_id)["outbox_state"], "pending")
                pointer = run.app.sessions.read_session_id(run.ctx.session_path)
                write_topic(run.ctx, {"chat_id": run.job.chat_id, "harness_id": driver.name})
                fresh = harness_app(run.app.spec, run.app.backend, type(run.app.store)())
                run.tx.ok = True
                fresh.messenger.send_message = run.tx.send_text
                fresh.artifacts.send_result_file = run.tx.send_file
                fresh.cards.replace_record_card = mock.Mock(return_value=True)
                before = len(run.tx.events)
                fresh.harness.context = run.ctx
                tick(SimpleNamespace(runtime=fresh.runtime, apps={fresh.spec.name: fresh}), run.ctx, now=time.time() + 1000)
                after = find_job_record(run.ctx.state_dir, run.job.message_id)
                self.assertEqual((after["delivery_ok"], after["outbox_state"]), (True, "delivered"))
                self.assertEqual(after["execution_status"], "failed")
                self.assertFalse(after["native_resume_allowed"])
                sent = [event for event in bodies(run, before) if event["ok"]]
                self.assertEqual(len(sent), 1)
                self.assertTrue(sent[0]["text"].endswith(run.body))
                self.assertEqual(fresh.sessions.read_session_id(run.ctx.session_path), pointer)
                count = len(run.tx.events)
                tick(fresh, run.ctx, now=time.time() + 2000)
                self.assertEqual(len(run.tx.events), count)
                self.assertEqual(run.backend_run.call_count, 1)
                self.assertTrue(fresh.runtime.jobs.queue.empty())


class HarnessContractTests(unittest.TestCase):
    def test_only_the_native_transports_remain(self):
        # Claude's argv may still name its native transport (removed-options); the retired one no longer parses. Codex's
        # --codex-transport went after 0.2.0 (CHANGELOG): it parses no more.
        backend = ClaudeBackend()
        parser = argparse.ArgumentParser()
        backend.add_cli_args(parser)
        self.assertEqual(backend.build_config(parser.parse_args(["--claude-transport", "stream-json"])).options["transport"],
                         "stream-json")
        self.assertEqual(backend.build_config(parser.parse_args([])).options["transport"], "stream-json")
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            parser.parse_args(["--claude-transport", "cli"])
        self.assertTrue(backend.capabilities(None).questions)
        backend = CodexBackend()
        parser = argparse.ArgumentParser()
        backend.add_cli_args(parser)
        self.assertNotIn("transport", backend.build_config(parser.parse_args([])).options)
        self.assertTrue(backend.capabilities(None).questions)
        for argv in (["--codex-transport", "app-server"], ["--codex-magpie-url", "http://127.0.0.1:3425/v1"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                parser.parse_args(argv)

    def test_the_removed_magpie_option_is_gone_and_its_variable_unread(self):
        # The Magpie provider is gone (2026-11-10), its option after 0.2.0; COVEY_MAGPIE_URL is not read.
        backend = CodexBackend()
        parser = argparse.ArgumentParser()
        backend.add_cli_args(parser)
        self.assertNotIn("magpie", parser.format_help())
        with tempfile.TemporaryDirectory() as root, mock.patch.dict("os.environ", {"COVEY_MAGPIE_URL": "http://127.0.0.1:3425/v1"}):
            options = backend.build_config(parser.parse_args([])).options
            self.assertFalse([key for key in options if "magpie" in key])
            ctx = make_context(Path(root), options=options)
            self.assertFalse([line for line in backend.startup_lines(ctx) if "magpie" in line])

    def test_a_codex_job_on_a_magpie_model_is_refused_before_codex_starts(self):
        from support.fake_backends import codex_server
        with tempfile.TemporaryDirectory() as root:
            ctx = make_context(Path(root), model="magpie/relay/model", backend_cmd=["never-run-codex"],
                               options={"transport": "app-server"})
            with codex_server() as server, self.assertRaisesRegex(ValueError, "已下线的供应商「Magpie」.*换配置"):
                CodexBackend().run(RunRequest(ctx, "probe"))
            server.assert_not_called()

    def test_the_removed_claude_profiles_option_still_parses_and_is_ignored(self):
        # Claude gateway profiles are gone (2026-11-14): an old command line's --claude-profiles parses, does
        # nothing and gets one line at the start.
        backend = ClaudeBackend()
        parser = argparse.ArgumentParser()
        backend.add_cli_args(parser)
        self.assertNotIn("claude-profiles", parser.format_help())
        with tempfile.TemporaryDirectory() as root:
            for argv, ignored in ((["--claude-profiles", "/absolute/claude-profiles.json"], True), ([], False)):
                with self.subTest(argv=argv):
                    options = backend.build_config(parser.parse_args(argv)).options
                    self.assertFalse([key for key in options if "profiles" in key and key != "ignored_claude_profiles"])
                    lines = [line for line in backend.startup_lines(make_context(Path(root), options=options))
                             if "no longer used" in line]
                    self.assertEqual(len(lines), int(ignored))
                    self.assertTrue(all(line.startswith("--claude-profiles") for line in lines))

    def test_a_claude_job_on_a_profile_model_is_refused_before_claude_starts(self):
        with tempfile.TemporaryDirectory() as root:
            ctx = make_context(Path(root), model="profile/west/opus", backend_cmd=["never-run-claude"],
                               options={"transport": "stream-json"})
            with self.assertRaisesRegex(ValueError, "已下线的供应商「Claude 网关档位」.*换配置"):
                ClaudeBackend().run(RunRequest(ctx, "probe"))

    def test_registry_unknown_and_duplicate(self):
        registry = HarnessRegistry()
        registry.register("claude", ClaudeBackend)
        self.assertIsInstance(registry.create("claude"), ClaudeBackend)
        with self.assertRaises(ValueError):
            registry.create("absent")
        with self.assertRaises(ValueError):
            registry.register("claude", CodexBackend)

    def test_cancelled_run_never_starts_backend(self):
        cancel = threading.Event()
        cancel.set()
        backend = ClaudeBackend()
        with mock.patch("covey.backends.claude.runtime.run_stream") as run, self.assertRaises(JobCancelled):
            backend.run(RunRequest(SimpleNamespace(options={}), "prompt", inputs=RunInputs(cancel)))
        run.assert_not_called()

    def test_image_inputs_only_downloaded_referenced_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "media"
            media.mkdir()
            image = media / "photo.png"
            image.write_bytes(b"png")
            outside = root / "outside.png"
            outside.write_bytes(b"png")
            (media / "link.png").symlink_to(outside)
            text = f"`{image}` `{image}` `{outside}` `{media / 'link.png'}`"
            self.assertEqual(native_image_attachments(text, media), [{"path": str(image), "mime": "image/png"}])

    def test_a_file_another_topic_got_is_read_by_its_path_and_nothing_else_outside(self):
        # T1186 (2026-12-02): a hand-on gives a topic the butler's files by their paths, never a copy; only files the Bridge
        # saved in this state directory (its incoming_media or a topic's, not deeper, not elsewhere) are taken.
        from covey.app.turns.runs import Runs
        from types import SimpleNamespace
        from covey.core.attachments import received_dir, referenced_files
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve() / "state"
            own = state / "topics" / "lead" / "incoming_media"
            butler = state / "topics" / "butler" / "incoming_media"
            for folder in (own, butler / "sub", state / "incoming_media", state / "topics" / "x" / "other"):
                folder.mkdir(parents=True)
            image, shared = butler / "fwd.png", state / "incoming_media" / "s.png"
            stray, nested = state / "topics" / "x" / "other" / "y.png", butler / "sub" / "z.png"
            for path in (image, shared, stray, nested):
                path.write_bytes(b"png")
            text = f"> [图片: {image}]\n`{shared}` `{stray}` `{nested}`"
            self.assertEqual(native_image_attachments(text, own), [])  # Without the state directory: its own folder only.
            want = [{"path": str(shared), "mime": "image/png"}, {"path": str(image), "mime": "image/png"}]
            self.assertEqual(native_image_attachments(text, own, state_dir=state), want)
            ctx = SimpleNamespace(history_path=own.parent / "history.jsonl", state_dir=state)
            self.assertEqual(Runs._image_attachments(ctx, text), want)
            self.assertEqual([path for path, _ in referenced_files(text, state_dir=state)], [shared, image])
            self.assertEqual([received_dir(path, state) for path in (image, shared, stray, nested)], [True, True, False, False])
            self.assertFalse(received_dir(image, None))

    def test_runs_image_attachments_filters_card_fallback_placeholder_image(self):
        import hashlib
        from types import SimpleNamespace
        from covey.app.turns.runs import Runs
        from covey.feishu import message_parts

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve() / "state"
            media = state / "topics" / "t1" / "incoming_media"
            media.mkdir(parents=True)
            rocket = media / "rocket.png"
            real = media / "chart.png"
            rocket_bytes = b"\x89PNG\r\n\x1a\nrocket-placeholder"
            rocket.write_bytes(rocket_bytes)
            real.write_bytes(b"\x89PNG\r\n\x1a\nreal-chart")
            rocket_sha = hashlib.sha256(rocket_bytes).hexdigest()
            ctx = SimpleNamespace(history_path=media.parent / "history.jsonl", state_dir=state)
            text = f"`{rocket}` `{real}`"
            with (mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_SIZES", frozenset({len(rocket_bytes)})),
                  mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_SHA256S", frozenset({rocket_sha}))):
                self.assertEqual(Runs._image_attachments(ctx, text), [{"path": str(real), "mime": "image/png"}])

    def test_the_files_of_a_forward_and_of_a_quoted_message_are_listed_and_the_topic_roots_are_not(self):
        # T1186: a merged forward's images and the quoted message's are lines of their own in the text, not under
        # 收到的附件; the topic's first message, which every reply in a thread quotes, is the topic's.
        from covey.core.attachments import ATTACHMENTS_HEADER, inline_attachments, listed_attachments
        text = "\n".join(("看这个", ATTACHMENTS_HEADER, "- 图片 1: `/s/incoming_media/own.png`", "",
                          "回复上下文：", "合并转发消息，共 2 条记录。", "[1] 发送者：user", "[图片: /s/incoming_media/fwd.png]",
                          "[文件: /s/incoming_media/a.bin]（a.txt）", "[图片下载失败: img_x - 403]",
                          "> [被回复图片: /s/incoming_media/quoted.png]", "话题起始消息（背景参考）：",
                          "[被回复图片: /s/incoming_media/root.png]", "> [图片: /s/incoming_media/root-forward.png]",
                          "消息中有 1 个飞书文档链接。", "[图片: /s/incoming_media/own.png]"))
        self.assertEqual([(item.kind, item.name, item.path) for item in inline_attachments(text)], [
            ("image", "", "/s/incoming_media/fwd.png"), ("file", "a.txt", "/s/incoming_media/a.bin"),
            ("image", "", "/s/incoming_media/quoted.png"), ("image", "", "/s/incoming_media/own.png")])
        self.assertEqual([item.path for item in listed_attachments(text)], [
            "/s/incoming_media/own.png", "/s/incoming_media/fwd.png", "/s/incoming_media/a.bin", "/s/incoming_media/quoted.png"])

    def test_topic_root_images_are_skipped_by_native_attachments_and_referenced_files(self):
        from covey.core.attachments import ATTACHMENTS_HEADER, referenced_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            media = root / "incoming_media"
            media.mkdir(parents=True)
            own = media / "own.png"
            topic_root = media / "root.png"
            own.write_bytes(b"png")
            topic_root.write_bytes(b"png")
            reply_only = "\n".join(("好的收到", "", "话题起始消息（背景参考）：", "- parent_id: `om_root`",
                                    f"[被回复图片: {topic_root}]", f"`{topic_root}`"))
            self.assertEqual(native_image_attachments(reply_only, media), [])
            self.assertEqual(referenced_files(reply_only, media), [])
            with_own = "\n".join(("看新图", ATTACHMENTS_HEADER, f"- 图片 1: `{own}`", "",
                                  "话题起始消息（背景参考）：", f"[被回复图片: {topic_root}]"))
            self.assertEqual([item["path"] for item in native_image_attachments(with_own, media)], [str(own)])
            self.assertEqual([path for path, _ in referenced_files(with_own, media)], [own])

    def test_strip_topic_root_depth_parse_redact_fingerprint_cap_and_handoff_sanitization(self):
        from covey.app.butler import butler_handoff
        from covey.core.attachments import (ATTACHMENTS_HEADER, FINGERPRINT_MAX_BYTES, ListedAttachment,
                                            dedup_attachments, file_fingerprint, parse_attachment_block,
                                            redact_inline_attachments, strip_topic_root)
        from covey.core.deliveries import delivery_path, save_delivery
        from covey.core.jobs import upsert_job_record

        # strip_topic_root tracks quote nesting depth and skips quoted ATTACHMENTS_HEADER while keeping depth-0 tail.
        root_with_block = (
            "本轮纯文字\n\n"
            "> 话题起始消息（背景参考）：\n"
            "> > 回复上下文：\n"
            "> [被回复图片: /s/topics/t1/incoming_media/root.png]\n"
            f"> {ATTACHMENTS_HEADER}\n"
            "> - 图片 1: `/s/topics/t1/incoming_media/root2.png`\n"
            "负责人转给你的附件：保留此行\n"
            f"{ATTACHMENTS_HEADER}\n"
            "- 图片 1: `/s/topics/t1/incoming_media/keep.png`"
        )
        stripped = strip_topic_root(root_with_block)
        self.assertNotIn("root.png", stripped)
        self.assertNotIn("root2.png", stripped)
        self.assertIn("负责人转给你的附件：保留此行", stripped)
        self.assertIn("keep.png", stripped)

        # parse_attachment_block skips TOPIC_ROOT_HEAD blocks.
        self.assertEqual(parse_attachment_block(
            f"话题起始消息（背景参考）：\n{ATTACHMENTS_HEADER}\n- 图片 1: `/s/incoming_media/r.png`"
        ), [])
        self.assertEqual([item.path for item in parse_attachment_block(root_with_block)],
                         ["/s/topics/t1/incoming_media/keep.png"])

        # redact_inline_attachments replaces inline tokens while preserving indentation, surrounding text, and non-paths.
        self.assertEqual(
            redact_inline_attachments("  - 请看 [图片: /s/a.png]（图1） 和 [文件: ~/b.pdf]（报告） 与 [图片: img_k]"),
            "  - 请看 [图片（图1）] 和 [文件（报告）] 与 [图片: img_k]",
        )

        # model_words strips quoted attachment blocks and backtick incoming_media paths; _display_words and materials align.
        quoted_leak = (
            f"> {ATTACHMENTS_HEADER}\n"
            "> - 图片 1: `/s/topics/t1/incoming_media/leak.png`\n"
            "另见 `/s/topics/t1/incoming_media/backtick.png` 与 `~/s/incoming_media/doc.pdf`"
        )
        cleaned = butler_handoff.model_words(quoted_leak)
        self.assertNotIn("leak.png", cleaned)
        self.assertNotIn("backtick.png", cleaned)
        self.assertNotIn("doc.pdf", cleaned)
        self.assertIn("[图片]", cleaned)
        self.assertIn("[附件]", cleaned)
        self.assertNotIn("backtick.png", butler_handoff._display_words(
            "看图 `/s/topics/t1/incoming_media/backtick.png`\n附件：图片 1 张", ATTACHMENTS_HEADER))
        mat_words, _ = butler_handoff.materials("看 `/s/incoming_media/a.png`", "看 `/s/incoming_media/a.png`\n详情")
        self.assertNotIn("incoming_media/a.png", mat_words)

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            media = state / "topics" / "butler-t" / "incoming_media"
            media.mkdir(parents=True)
            dup_a = media / "om_1-1.png"
            dup_b = media / "om_2-1.png"
            diff_c = media / "om_3-1.png"
            dup_a.write_bytes(b"\x89PNG-same-payload")
            dup_b.write_bytes(b"\x89PNG-same-payload")
            diff_c.write_bytes(b"\x89PNG-diff-payload")

            deduped = dedup_attachments([
                ListedAttachment("image", "a.png", str(dup_a)),
                ListedAttachment("image", "b.png", str(dup_b)),
                ListedAttachment("image", "c.png", str(diff_c)),
            ])
            self.assertEqual([item.path for item in deduped], [str(dup_a), str(diff_c)])

            # asked() deduplicates identical cross-path attachments across initial turn and supplement.
            upsert_job_record(
                state, "j-dedup", message_id="om_1", topic_id="butler-t", chat_id="oc_1", job_id=1,
                user_text="看图", prompt_text=f"看图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{dup_a}`",
                created_at="2026-12-06T00:00:00Z",
            )
            save_delivery(delivery_path(state, "butler-t", "om_2"), {
                "status": "sent", "job_key": "j-dedup", "topic_id": "butler-t", "mid": "om_2",
                "saved_at": 2e9, "text": f"补充\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{dup_b}`",
            })
            asked = butler_handoff.asked(state, "j-dedup")
            self.assertEqual([item.path for item in asked.attachments], [str(dup_a)])

            # Files exceeding 32 MiB skip fingerprinting without opening/reading the file.
            huge_a = media / "huge_a.bin"
            huge_b = media / "huge_b.bin"
            for huge in (huge_a, huge_b):
                with huge.open("wb") as handle:
                    handle.truncate(FINGERPRINT_MAX_BYTES + 1)
            with mock.patch.object(Path, "open", side_effect=AssertionError("must not read >32 MiB file")):
                self.assertIsNone(file_fingerprint(huge_a))
                huge_dedup = dedup_attachments([
                    ListedAttachment("file", "huge_a.bin", str(huge_a)),
                    ListedAttachment("file", "huge_b.bin", str(huge_b)),
                    ListedAttachment("file", "huge_a_dup.bin", str(huge_a)),
                ])
            self.assertEqual([item.path for item in huge_dedup], [str(huge_a), str(huge_b)])

            # Unreadable file logs warning and returns None.
            with self.assertLogs("covey.core.attachments", level="WARNING") as logs:
                self.assertIsNone(file_fingerprint(media / "nonexistent.png"))
            self.assertTrue(any("attachment fingerprint failed" in line for line in logs.output))

    def test_runs_prompt_ignores_historical_images_in_earlier_history_on_fresh_session(self):
        from covey.app.turns.runs import Runs
        from covey.core.attachments import ATTACHMENTS_HEADER
        from covey.core.history_storage import append_history
        from covey.core.jobs import BridgeReplyJob
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            topic_dir = state / "topics" / "t1"
            media = topic_dir / "incoming_media"
            media.mkdir(parents=True)
            old_img = media / "om_old-1.png"
            new_img = media / "om_new-1.png"
            old_img.write_bytes(b"png")
            new_img.write_bytes(b"png")
            history = topic_dir / "history.jsonl"
            append_history(history, "user", f"旧问题\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{old_img}`", {"message_id": "om_old"})
            append_history(history, "assistant", "看过了", {"message_id": "om_a"})
            ctx = SimpleNamespace(
                state_dir=state, topic_id="t1", history_path=history, session_path=topic_dir / "session.json",
                sessions_dir=state / "sessions", workdir=str(state), workspace_name="ws", device="",
                remote_workdir="", model="claude-sonnet-4-6", effort="medium", work_mode="", options={},
            )
            harness = SimpleNamespace(
                spec=SimpleNamespace(name="claude"),
                backend=SimpleNamespace(capabilities=lambda _ctx: SimpleNamespace(
                    system_rules=False, images=(0, 0), subagents=False)),
                context=ctx,
            )
            runtime = SimpleNamespace(log=lambda _msg: None, access=None)
            runs = Runs(
                harness, runtime=runtime,
                interaction=SimpleNamespace(),
                forks=SimpleNamespace(fork_start=lambda c, h: (c, h)),
                switch=SimpleNamespace(switch_handoff=lambda c, h, *_a, **_kw: (h, "")),
                cards=SimpleNamespace(), questions=SimpleNamespace(), compaction=SimpleNamespace(),
                rewinds=SimpleNamespace(), record_job_state=lambda *_a, **_kw: None,
            )
            runs.bridge_rules = lambda *_a, **_kw: f"规则里提到的旧路径 `{old_img}`"
            live = SimpleNamespace(ctx=ctx, rules_session=False)
            # Pure-text turn on fresh session must NOT re-attach old_img from earlier_history.
            job_text = BridgeReplyJob(job_id=2, user_text="继续纯文字聊", prompt_text="继续纯文字聊",
                                      chat_id="oc_1", message_id="om_cur", timeout=60, topic_id="t1")
            prompt, _, _, attachments = runs._prompt(live, job_text, None)
            self.assertIn(str(old_img), prompt)
            self.assertEqual(attachments, [])
            # Turn with its own new image attaches ONLY new_img, not old_img.
            job_img = BridgeReplyJob(job_id=3, user_text="看新图",
                                     prompt_text=f"看新图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{new_img}`",
                                     chat_id="oc_1", message_id="om_new", timeout=60, topic_id="t1")
            live2 = SimpleNamespace(ctx=ctx, rules_session=False)
            _, _, _, attachments2 = runs._prompt(live2, job_img, None)
            self.assertEqual([item["path"] for item in attachments2], [str(new_img)])

    def test_words_in_backquotes_that_are_no_path_never_fail_the_turn(self):
        # T480/T481 (2026-11-11): a history holding `~$预算表.docx`, an Office lock file's name, failed every turn at
        # its start: pathlib's expanduser raised RuntimeError("Could not determine home directory").
        from covey.app.turns.runs import Runs
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "incoming_media"
            media.mkdir()
            image = media / "photo.png"
            image.write_bytes(b"png")
            text = (f"同事发的 `~$预算表.docx`、`~nosuchuser/a.png`、`~`、`a\x00b.png`、`{'x' * 5000}.png` "
                    f"和截图 `{image}`")
            self.assertEqual(native_image_attachments(text, media), [{"path": str(image), "mime": "image/png"}])
            ctx = SimpleNamespace(history_path=root / "history.jsonl", state_dir=root / "state")
            self.assertEqual(Runs._image_attachments(ctx, text), [{"path": str(image), "mime": "image/png"}])

    def test_an_image_over_a_harness_limit_is_left_out_and_said(self):
        # The owner, 2026-11-05: 跳过并提示. Claude Code ended a turn with a 5 MB+ image with protocol_error.
        from covey.app.turns.runs import Runs
        from covey.core.attachments import MAX_IMAGE_BYTES, encoded_size, fit_images
        from covey.core.harness import HarnessCapabilities
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {}
            for name, size in (("a.png", 10), ("big.png", 30), ("c.png", 10), ("d.png", 3)):
                (root / name).write_bytes(b"x" * size)
                files[name] = {"path": str(root / name), "mime": "image/png"}
            a, big, c, d = files.values()
            kept, skipped = fit_images([a, big, c], limit=20)
            self.assertEqual((kept, [(s["path"], s["size"], s["reason"]) for s in skipped]),
                             ([a, c], [(big["path"], 30, "image")]))
            # The request's room: a fits beside 5 bytes of text, c no longer does; a later smaller one still may.
            kept, skipped = fit_images([a, c, d], frame=5 + encoded_size(10) + encoded_size(3), used=5)
            self.assertEqual((kept, [s["reason"] for s in skipped]), ([a, d], ["frame"]))
            self.assertEqual(fit_images([a], limit=0, frame=0), ([a], []))

            logs, events = [], []
            runs = SimpleNamespace(runtime=SimpleNamespace(log=logs.append), interaction=SimpleNamespace(
                structured_harness_event=lambda ctx, job, kind, data, rpc, **kw: events.append((kind, data, kw))))
            job = SimpleNamespace(job_id=7, tool_trace=object())
            prompt, kept = Runs._fit_images(runs, None, job, HarnessCapabilities(image_bytes=20), "看图", [big, a])
            self.assertEqual(kept, [a])
            self.assertTrue(prompt.startswith("看图\n\n[这些图片没有作为图片附上"))
            self.assertIn(f"`{big['path']}`（0.0 MB，超过单张 0.0 MB 的上限）", prompt)
            self.assertEqual(logs, ["images not attached job=#7 skipped=1 kept=1 sizes=30 reasons=image"])
            (kind, data, kw), = events
            self.assertEqual((kind, data["title"], kw), ("progress_note", "机器人", {"from_backend": False}))
            self.assertIn("1 张图片没有直接交给模型：big.png", data["text"])  # A name, not the path, on the card.
            # The note itself can take the room of an image kept: then that one is left out too.
            prompt, kept = Runs._fit_images(runs, None, job, HarnessCapabilities(image_bytes=20, image_frame=1 + 4),
                                            "p", [d, big])
            self.assertEqual(kept, [])
            self.assertIn(f"`{d['path']}`", prompt)
            # A Harness that declares no limit gets every image, as before; nothing is said.
            self.assertEqual(Runs._fit_images(runs, None, job, HarnessCapabilities(), "p", [big]), ("p", [big]))
            self.assertEqual(len(events), 2)
        claude = ClaudeBackend().capabilities(SimpleNamespace(model="claude/opus"))
        self.assertEqual((claude.image_bytes, claude.image_frame), (MAX_IMAGE_BYTES, 8 * 1024 * 1024 - 4096))
        # Claude Code's own models take questions, steering and forks.
        self.assertTrue(claude.questions and claude.steering and claude.native_fork)
        self.assertFalse(hasattr(claude, "redaction"))  # 敏感词脱敏 was taken out (T947).

    def test_quoted_and_forwarded_images_use_native_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "quoted.png"
            b = root / "forwarded.png"
            a.write_bytes(b"png")
            b.write_bytes(b"png")
            text = f"[被回复图片: {a}]\n[图片: {b}]"
            self.assertEqual([r["path"] for r in native_image_attachments(text, root)], [str(a), str(b)])

    def test_vendor_tools_share_event_lifecycle_without_reasoning(self):
        events = []
        emit = lambda k, d: events.append((k, d))
        adapter = CodexEventAdapter(emit)
        adapter.item("item/started", {"id": "x", "type": "commandExecution", "command": "pwd"}, 1)
        adapter.item("item/completed", {"id": "x", "type": "commandExecution", "exitCode": 1}, 3)
        self.assertEqual(events[-1][1]["status"], "failed")
        self.assertEqual(events[-1][1]["detail"], "pwd")
        claude = ClaudeEventAdapter(emit)
        claude.accept(
            {
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "private"},
                        {"type": "tool_use", "id": "c", "name": "Read", "input": {"file_path": "/tmp/a"}},
                    ]
                }
            }
        )
        claude.accept(
            {"message": {"content": [{"type": "tool_result", "tool_use_id": "c", "content": "SECRET_OUTPUT"}]}}
        )
        self.assertEqual(events[-1][1]["status"], "done")
        self.assertNotIn("SECRET_OUTPUT", str(events))
        self.assertNotIn("private", str(events))
        with self.assertRaises(ValueError):
            HarnessEvent("tool", {}, 2).deliver(mock.Mock())

    def test_progress_failures_never_fail_a_turn_but_input_failures_do(self):
        broken = mock.Mock(side_effect=OSError("disk full"))
        for kind in ("tool", "progress_note", "agent_state", "answer_snapshot", "trace_finished"):
            with self.assertLogs("covey.core.protocol", level="WARNING") as logs:
                HarnessEvent(kind, {}).deliver(broken)
            self.assertIn("OSError", logs.output[0])
            self.assertNotIn("disk full", logs.output[0])
        for kind in ("question", "cancel_questions", "steer_read"):
            with self.assertRaises(OSError):
                HarnessEvent(kind, {}).deliver(broken)


class ClaudeSteps(StepDriver):
    def make(self, emit):
        return ClaudeEventAdapter(emit)

    def tool(self, key, name, inputs):
        self.adapter.accept({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": key, "name": name, "input": inputs}]}})

    def start(self, key):
        self.tool(key, "Read", {"file_path": "/w/a.py"})

    def end(self, key):
        self.adapter.accept({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": key, "content": "ok"}]}})

    def repeat(self):  # Claude Code repeats status: compacting every 30 s while one compaction runs.
        for _ in range(2):
            self.adapter.accept({"type": "system", "subtype": "status", "status": "compacting"})

    def stray(self):
        self.end("nobody")
        self.adapter.accept({"type": "system", "subtype": "status", "status": None, "compact_result": "failed"})

    def fetch(self, key):
        self.tool(key, "WebFetch", {"url": self.URL})


class CodexSteps(StepDriver):
    fetch = None  # Codex runs no fetch tool of its own: a URL comes only inside a command or a search.

    def make(self, emit):
        return CodexEventAdapter(emit, "main")

    def start(self, key):
        self.adapter.item("item/started", {"id": key, "type": "commandExecution", "command": "ls"}, self.tick())

    def end(self, key):
        self.adapter.item("item/completed", {"id": key, "type": "commandExecution", "command": "ls", "exitCode": 0},
                          self.tick())

    def stray(self):  # item/completed carries the whole item: only one with no id, or of no step's type, is stray.
        self.adapter.item("item/completed", {"type": "commandExecution", "exitCode": 0}, self.tick())
        self.adapter.item("item/completed", {"id": "m", "type": "agentMessage", "text": "x"}, self.tick())


class DshSteps(StepDriver):
    def make(self, emit):
        return DshEventAdapter(emit)

    def start(self, key, tool="Read", inputs=None):
        self.adapter.accept({"type": "tool_call", "callId": key, "tool": tool, "input": inputs or {"path": "a.py"}},
                            self.tick())

    def end(self, key):
        self.adapter.accept({"type": "tool_result", "callId": key, "status": "completed"}, self.tick())

    def stray(self):
        self.end("nobody")

    def fetch(self, key):
        self.start(key, "WebFetch", {"url": self.URL})


class AcpSteps(StepDriver):
    def make(self, emit):
        return AcpEventAdapter(emit, self.tick)

    def start(self, key, kind="read", inputs=None):
        self.adapter.accept({"sessionUpdate": "tool_call", "toolCallId": key, "title": "t", "kind": kind, "status": "pending",
                             "rawInput": inputs or {"path": "a.py"}})

    def end(self, key):
        self.adapter.accept({"sessionUpdate": "tool_call_update", "toolCallId": key, "status": "completed"})

    def stray(self):
        self.end("nobody")

    def fetch(self, key):
        self.start(key, "fetch", {"url": self.URL})


class AgySteps(StepDriver):
    """agy streams a step whole on each of its rows (``step_update`` with its state), so a row naming a step it has not
    seen yet is that step, never stray: what it cannot place is a row with no step in it, a step of a kind it does not
    publish, and a stop (``stopped``, a supplement's) while no step runs."""

    def make(self, emit):
        self.indexes = {}
        return AntigravityEventAdapter(emit)

    def row(self, key, state, name="view_file", parameters=None):
        index = self.indexes.setdefault(key, len(self.indexes) + 1)
        self.adapter.accept({"event": "step_update", "step_update": {
            "step_index": index, "step_type": "tool", "state": state, "tool_name": name,
            "tool_info": {"name": name, "parameters": parameters or {"AbsolutePath": "/w/a.py"}}}}, self.tick())

    def start(self, key):
        self.row(key, "ACTIVE")

    def end(self, key):
        self.row(key, "DONE")

    def stray(self):
        self.adapter.accept({"event": "step_update", "step_update": "not a step"}, self.tick())
        self.adapter.accept({"event": "step_update", "step_update": {"step_index": 90, "step_type": "user_input",
                                                                      "state": "DONE"}}, self.tick())
        self.adapter.stopped(self.tick())

    def fetch(self, key):
        self.row(key, "ACTIVE", "read_url_content", {"Url": self.URL})


class StepLifecycleContractTests(unittest.TestCase):
    def test_every_adapter_keeps_one_step_lifecycle(self):
        """An ended step never runs again, a start repeated while it runs is that one step, an end the
        adapter cannot place publishes nothing, and a URL's query and fragment never reach a detail
        (support/step_contract.py; an extension's adapter runs the same check in its own tests)."""
        for driver in (ClaudeSteps, CodexSteps, DshSteps, AgySteps, AcpSteps):
            with self.subTest(driver.__name__):
                check_step_lifecycle(self, driver())


SID = "00000000-0000-4000-8000-000000000055"


UNVERIFIED = "SYNTHETIC_UNVERIFIED_ROOT_MUST_NOT_BE_DELIVERED"


def shared_worker(stack):
    """The real shared worker over a Claude Code app; backend.run is for each test to replace (the gate is the worker's,
    whichever Harness's run returned the result)."""
    from covey.backends.claude.bridge import CLAUDE_SPEC
    from covey.backends.claude.sessions import ClaudeSessionStore

    root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="typed-result-gate-")))
    ctx = dataclasses.replace(make_context(root, profile="synthetic-gate"),
        topic_id="typed-gate-topic", reply_to_message_id="om-typed-gate")
    ctx.state_dir.mkdir(mode=0o700)
    write_session_id(ctx.session_path, SID)
    backend = ClaudeBackend()
    app = harness_app(CLAUDE_SPEC, backend, ClaudeSessionStore(root / "claude-projects"))
    tx = MemoryTransport(card_ok=False, text_ok=True, file_ok=True)
    app.runtime.log_sink = mock.Mock()
    app.messenger.send_message, app.artifacts.send_result_file = tx.send_text, tx.send_file
    app.cards.streaming = False
    app.cards.finish_result_controls = mock.Mock()
    app.cards.stream = dataclasses.replace(app.cards.stream,
        card_limit=20000, replacement_limit=0,
        send_text_message=tx.send_text)
    install_card_transport(stack, tx)
    leave_out_side_work(stack)
    return ctx, backend, app, tx


def typed_job(ctx, text):
    return BridgeReplyJob(job_id=31, user_text=text,
        chat_id="chat-typed-gate", message_id="om-typed-gate-job", topic_id=ctx.topic_id,
        reply_to_message_id=ctx.reply_to_message_id, timeout=0,
        model=ctx.model, effort=ctx.effort, model_settings_snapshot=True, progress=None)


class SharedResultGateTests(unittest.TestCase):
    def test_completed_flags_without_a_bound_root_never_release_or_record_a_session(self):
        for mode in ("no_reply_empty_fingerprint", "no_reply_nonempty_fingerprint",
                     "reply_empty_fingerprint", "reply_wrong_fingerprint"):
            with self.subTest(mode=mode), contextlib.ExitStack() as stack:
                ctx, backend, app, tx = shared_worker(stack)
                finalizer = stack.enter_context(mock.patch.object(app.sessions, "finalize_session_from_worker", wraps=app.sessions.finalize_session_from_worker))
                recorder = stack.enter_context(mock.patch.object(app.sessions, "record_session_from_worker", wraps=app.sessions.record_session_from_worker))
                import covey.app.turns.turn_settle as turn_settle
                authorizer = stack.enter_context(mock.patch.object(turn_settle, "authorize_verified_reply", wraps=turn_settle.authorize_verified_reply))
                inputs = []

                def invalid_backend_result(request):
                    request.callbacks.session(SID)
                    reply = None
                    if mode.startswith("reply_"):
                        reply = VerifiedRootReply("claude", request.inputs.run_id, SID,
                            ("synthetic-user",), ("synthetic-root",), UNVERIFIED)
                    request.callbacks.verified_reply(reply)
                    fingerprint = "" if "empty_fingerprint" in mode and "nonempty" not in mode else "f" * 64
                    if reply is not None:
                        self.assertNotEqual(fingerprint, reply.fingerprint)
                    outcome = ExecutionOutcome("completed", identity_confirmed=True,
                        cleanup_confirmed=True, protection_confirmed=True, resume_allowed=True,
                        reply_fingerprint=fingerprint)
                    inputs.append((reply, outcome))
                    return RunResult(UNVERIFIED, SID, public_reply=reply, outcome=outcome)

                backend.run = mock.Mock(side_effect=invalid_backend_result)
                job = typed_job(ctx, "Exercise an invalid typed backend result.")
                guard_path = guards._path(ctx, "claude", SID)
                removed = []
                original_unlink = Path.unlink

                def unlink(path, *args, **kwargs):
                    if path == guard_path:
                        removed.append(str(path))
                    return original_unlink(path, *args, **kwargs)

                with mock.patch.object(Path, "unlink", autospec=True, side_effect=unlink):
                    app.process_reply_job(job, ctx)
                backend.run.assert_called_once()
                self.assertEqual(len(inputs), 1)
                self.assertEqual(inputs[0][1].status, "completed")
                self.assertTrue(inputs[0][1].resume_allowed)
                self.assertTrue(inputs[0][1].delivery_authorized)
                self.assertEqual(removed, [], "final failure must not hide an earlier protection unlink")
                self.assertFalse(any(len(call.args) > 5 and call.args[5] is True
                                     for call in finalizer.call_args_list))
                recorder.assert_not_called()
                self.assertTrue(guards.session_is_blocked(ctx, "claude", SID))
                self.assertIsNone(app.sessions.read_session_id(ctx.session_path))
                record = find_job_record(ctx.state_dir, job.message_id)
                self.assertEqual(record["status"], "failed")
                self.assertIsNot(record.get("native_resume_allowed"), True)
                self.assertIsNot(record.get("verified_reply_authorized"), True)
                if mode.startswith("no_reply_"):
                    authorizer.assert_not_called()
                self.assertNotIn(UNVERIFIED, str(record.get("final_text", "")))
                self.assertNotIn(UNVERIFIED, repr(tx.events))
                for output in (str(record.get("final_text", "")), repr(tx.events)):
                    self.assertNotIn("已保留可验证的本轮结果", output)
                if ctx.history_path.exists():
                    history = ctx.history_path.read_text()
                    self.assertNotIn(UNVERIFIED, history)
                    self.assertNotIn("已保留可验证的本轮结果", history)
                self.assertTrue(app.runtime.jobs.queue.empty())

    def test_a_throttled_run_says_why_and_how_to_go_on(self):
        with contextlib.ExitStack() as stack:
            ctx, backend, app, tx = shared_worker(stack)
            # The card with no automatic retry pending. The extension's Harness declares rate_limit_retry as every
            # Harness does (test_auto_retry), and what a pending retry says is test_auto_retry's.
            stack.enter_context(mock.patch("covey.app.turns.auto_retry.applies", return_value=False))

            def throttled(request):
                request.callbacks.session(SID)
                request.callbacks.verified_reply(None)
                # What a bridge returns when the root failed on an upstream rate limit (an extension's did so).
                outcome = ExecutionOutcome("failed", "rate_limited", identity_confirmed=True,
                                           cleanup_confirmed=True, protection_confirmed=True)
                return RunResult("本轮未全部完成，原生会话不可续接", SID, True, None, outcome)

            backend.run = mock.Mock(side_effect=throttled)
            job = typed_job(ctx, "Continue after the answer.")
            app.process_reply_job(job, ctx)
            record = find_job_record(ctx.state_dir, job.message_id)
            self.assertEqual(record["status"], "failed")
            self.assertEqual(record["status_message"], STATUS_MESSAGES["rate_limited"])
            text = record["final_text"]
            for token in ("模型服务限流", "token 速率", "额度", "与任务内容无关", "怎么继续",
                          "在本话题直接发一条消息", "“换配置”"):
                self.assertIn(token, text)
            self.assertNotIn("原生会话不可续接", text)
            self.assertNotIn("未取得可交付的已验证公开回复", text)
            # The guidance holds: the next message starts a new native session.
            self.assertIsNone(app.sessions.read_session_id(ctx.session_path))

    def test_a_routes_own_rate_limit_words_replace_the_shared_detail_on_the_card(self):
        from covey.backends.gateway.connection import busy_text
        from support import acme as acme_gateway
        BUSY_TEXT = busy_text(acme_gateway())
        with contextlib.ExitStack() as stack:
            ctx, backend, app, tx = shared_worker(stack)

            def busy(request):
                request.callbacks.session(SID)
                request.callbacks.verified_reply(None)
                # What Codex's Acme route and dsh return when Acme stayed busy for the whole window.
                outcome = ExecutionOutcome("failed", "rate_limited", identity_confirmed=True,
                                           cleanup_confirmed=True, protection_confirmed=True)
                return RunResult(BUSY_TEXT, SID, True, None, outcome, BUSY_TEXT)

            backend.run = mock.Mock(side_effect=busy)
            job = typed_job(ctx, "Continue after the answer.")
            app.process_reply_job(job, ctx)
            text = find_job_record(ctx.state_dir, job.message_id)["final_text"]
            self.assertTrue(text.startswith("本轮任务未全部完成。" + BUSY_TEXT), text)
            self.assertIn("60 分钟", text)
            self.assertNotIn("token 速率", text)  # Not the shared "rate or quota" guess.
            for token in ("怎么继续", "在本话题直接发一条消息", "“换配置”"):
                self.assertIn(token, text)
            self.assertNotIn("原生会话不可续接", text)

    def test_policy_stop_survives_worker_delivery_and_cannot_be_retried(self):
        from covey.backends.claude.policy import policy_signal
        from covey.app.turns.outbox import retry_label
        for cleanup in (True, False):
            with self.subTest(cleanup=cleanup), contextlib.ExitStack() as stack:
                ctx, backend, app, tx = shared_worker(stack)
                policy = policy_signal({"type": "assistant", "parent_tool_use_id": "child-7", "message": {
                    "stop_reason": "refusal", "stop_details": {"type": "refusal", "category": "frontier_llm"}}})

                def stopped(request):
                    request.callbacks.session(SID)
                    request.callbacks.verified_reply(None)
                    outcome = ExecutionOutcome("cancelled" if cleanup else "unknown",
                        "policy_refusal" if cleanup else "cleanup_unconfirmed", identity_confirmed=True,
                        cleanup_confirmed=cleanup, protection_confirmed=True, policy_event=policy)
                    return RunResult(outcome.failure_reply(), SID, True, None, outcome)

                backend.run = mock.Mock(side_effect=stopped)
                job = typed_job(ctx, "Read the project.")
                app.process_reply_job(job, ctx)
                record = find_job_record(ctx.state_dir, job.message_id)
                self.assertEqual(record["policy_stop"], policy)
                self.assertEqual(record["auto_retry_state"], "cancelled")
                self.assertIn("前沿模型类", record["final_text"])
                self.assertIn("不会自动重试", record["final_text"])
                self.assertEqual(retry_label(record), "")
                self.assertFalse(record.get("native_resume_allowed"))
                self.assertTrue(app.runtime.jobs.queue.empty())
                self.assertIsNone(app.sessions.read_session_id(ctx.session_path))
                # A stale retry action cannot requeue a stopped policy task.
                app.controls.retry_topic(ctx, job.chat_id, "stale-policy-click", job_id=job.job_id)
                self.assertEqual(backend.run.call_count, 1)
                self.assertTrue(app.runtime.jobs.queue.empty())

    def test_a_reply_cut_off_by_the_background_wait_limit_is_sent_with_its_notice(self):
        with contextlib.ExitStack() as stack:
            ctx, backend, app, tx = shared_worker(stack)

            def cut_off(request):
                request.callbacks.session(SID)
                reply = VerifiedRootReply("claude", request.inputs.run_id, SID, ("synthetic-user",),
                                          ("synthetic-root",), "Step 475 is done; next check after 23:00.")
                request.callbacks.verified_reply(reply)
                # What Claude's stream returns when the wait ran out with only background tasks left.
                outcome = ExecutionOutcome("timed_out", "background_timeout", identity_confirmed=True,
                                           cleanup_confirmed=True, protection_confirmed=True,
                                           reply_fingerprint=reply.fingerprint)
                return RunResult(reply.text, SID, True, reply, outcome)

            backend.run = mock.Mock(side_effect=cut_off)
            job = typed_job(ctx, "How is it going?")
            app.process_reply_job(job, ctx)
            record = find_job_record(ctx.state_dir, job.message_id)
            self.assertEqual(record["status"], "failed")
            self.assertEqual(record["status_message"], STATUS_MESSAGES["background_timeout"])
            self.assertIs(record["verified_reply_authorized"], True)
            notice = ExecutionOutcome("timed_out", "background_timeout").notice()
            sent = [text for kind, text, ok in tx.events if kind == "body_text" and ok]
            self.assertIn(notice + "\n\nStep 475 is done; next check after 23:00.", sent)
            # The next session sees it: the reply is in the topic history.
            self.assertIn("Step 475 is done", ctx.history_path.read_text())
            self.assertIsNone(app.sessions.read_session_id(ctx.session_path))

    def test_a_stopped_task_still_sends_its_last_complete_reply(self):
        with contextlib.ExitStack() as stack:
            ctx, backend, app, tx = shared_worker(stack)
            job = typed_job(ctx, "Watch the run.")

            def stopped(request):
                request.callbacks.session(SID)
                reply = VerifiedRootReply("claude", request.inputs.run_id, SID, ("synthetic-user",),
                                          ("synthetic-root",), "Still waiting on the background check.")
                request.callbacks.verified_reply(reply)
                job.cancel_event.set()  # The user pressed 停止 while only background work ran.
                outcome = ExecutionOutcome("cancelled", "cancelled", identity_confirmed=True,
                                           cleanup_confirmed=True, protection_confirmed=True,
                                           reply_fingerprint=reply.fingerprint)
                return RunResult(reply.text, SID, True, reply, outcome)

            backend.run = mock.Mock(side_effect=stopped)
            app.process_reply_job(job, ctx)
            record = find_job_record(ctx.state_dir, job.message_id)
            self.assertEqual(record["status"], "cancelled")
            self.assertEqual(record["status_message"], STATUS_MESSAGES["cancelled"])
            notice = ExecutionOutcome("cancelled", "cancelled").notice()
            sent = [text for kind, text, ok in tx.events if kind == "body_text" and ok]
            self.assertIn(notice + "\n\nStill waiting on the background check.", sent)
            self.assertIn("Still waiting on the background check.", ctx.history_path.read_text())
