"""能力位的模式字段与门控表 (core/harness.py HarnessCapabilities, core/gates.py, T1217).

- the shape: the 24 capability flags before the mode fields, written with their old names, are the same capabilities (an
  extension or a topic's branch that still writes them, and every reader of an old name, for one release); a job's
  recorded capabilities of either shape gate the same;
- the table: what each core Harness can do here and on a device, its ``provides`` the optional methods it has;
- the readers the table governs, one test each where the scenario matrix names it (tests/test_harness_scenarios.py
  GATED_ELSEWHERE);
- the app reaches no backend by importing it.
"""
from __future__ import annotations

import ast
import dataclasses
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO, make_context

from covey.app import account_pools, harnesses
from covey.app.butler import butler_tracks, idle_compaction
from covey.app.butler.compaction import Compaction
from covey.app.collab import collab_channel
from covey.app.launch import switch_handoff
from covey.app.questions import native_questions
from covey.app.turns import policy_guard, quota_failure
from covey.backends.agy.bridge import AntigravityBackend
from covey.backends.claude.bridge import ClaudeBackend
from covey.backends.claude.process import IMAGE_FRAME
from covey.backends.codex.bridge import CodexBackend
from covey.backends.dsh.bridge import DshBackend
from covey.core import gates, roster
from covey.core.attachments import MAX_IMAGE_BYTES
from covey.core.harness import HarnessCapabilities, OLD_CAPABILITIES, backend_capabilities, provides
from covey.core.roster import CORE_HARNESSES, RosterEntry

HERE = SimpleNamespace(device="", options={})
THERE = SimpleNamespace(device="gpu1", options={})
CORE = {"claude": ClaudeBackend, "codex": CodexBackend, "agy": AntigravityBackend, "dsh": DshBackend}

# What each core backend declared before the mode fields (3e2fd5f3), with the old names; ``provides`` is new.
OLD = {
    "claude": dict(questions=True, image_bytes=MAX_IMAGE_BYTES, image_frame=IMAGE_FRAME, steering=True, native_fork=True,
                   rate_limit_retry=True, incomplete_retry=True,
                   fault_retry=True, steer_reads=True, compaction=True, command_stop=True, session_files=True, rewind=True,
                   bridge_tools=True, read_only=True, collab=True, question_tool="AskUserQuestion", nudges=True,
                   tool_budget=True, system_instructions=True, system_refresh="compaction"),
    # session_files went: nothing read a Codex turn's subagents (tests/test_harness_scenarios.py's gap until T1217).
    "codex": dict(questions=True, steering=True, steer_reads=True, native_fork=True, bridge_tools=True, read_only=True,
                  collab=True, rate_limit_retry=True, fault_retry=True, ask_once=True, question_tool="request_user_input",
                  system_instructions=True),
    "agy": dict(steering=True, steer_reads=True, command_stop=True, bridge_tools=True, collab=True, read_only=True,
                rate_limit_retry=True, fault_retry=True, ask_once=True, compaction=True, external_cwd=True,
                system_instructions=True, system_refresh="turn", tool_budget=True),
    "dsh": dict(bridge_tools=True, rate_limit_retry=True, fault_retry=True, system_instructions=True, system_refresh="turn"),
}
# Where an old declaration and the new one differ by more than ``provides`` (the old names cannot say the new mode).
MODES = {"codex": {"question_mode": gates.PAUSED, "images": (0, 0)}, "agy": {"steer": gates.QUEUED},
         "claude": {}, "dsh": {}}
# The backend attribute each optional method is (``provides``); stop_command is its run handle's.
METHODS = {gates.HANDOFF_SUMMARY: "handoff_summary", gates.SESSION_DIGEST: "session_digest",
           gates.SUBAGENT_REPORT: "subagent_report", gates.FORK_AT: "rewind_point", gates.COMPACT_SESSION: "compact_session",
           gates.ONE_SHOT: "one_shot", gates.ACCOUNT_POOL: "account_pool", gates.ASK_READY: "ask_ready",
           gates.QUOTA_SOURCE: "quota_source"}


def caps(name, ctx=HERE):
    return backend_capabilities(CORE[name](), ctx)


class ShapeTest(unittest.TestCase):
    def test_each_core_harness_declares_with_the_new_fields_what_it_did_with_the_old_names(self):
        for name, old in OLD.items():
            with self.subTest(name):
                new = caps(name)
                self.assertEqual(dataclasses.replace(new, provides=frozenset()),
                                 dataclasses.replace(HarnessCapabilities(**old), provides=frozenset(), **MODES[name]))
                self.assertLessEqual(HarnessCapabilities(**old).provides, new.provides)  # command_stop's stop_command.
                for field in OLD_CAPABILITIES:  # Every old name reads back as the old declaration said.
                    expected = HarnessCapabilities(**old)
                    self.assertEqual(bool(getattr(new, field)), bool(getattr(expected, field)), field)

    def test_the_old_names_are_read_only_and_taken_as_keywords(self):
        old = HarnessCapabilities(image_bytes=5, image_frame=9, questions=True, steering=True, collab=True,
                                  rate_limit_retry=True, command_stop=True, nudges=True, tool_budget=True,
                                  system_instructions=True, system_refresh="turn")
        self.assertEqual((old.question_mode, old.steer, old.consult, old.retry, old.provides, old.tool_budget,
                          old.system_rules, old.images),
                         (gates.LIVE, gates.LIVE, True, frozenset({gates.RATE_LIMITED}),
                          frozenset({gates.STOP_COMMAND}), gates.HOOK, gates.TURN, (5, 9)))
        self.assertEqual((old.image_bytes, old.image_frame, old.system_refresh, old.command_stop, old.nudges),
                         (5, 9, "turn", True, True))
        self.assertEqual(HarnessCapabilities(tool_budget=True).tool_budget, gates.COUNT)  # agy's: no nudge of its own.
        self.assertEqual(HarnessCapabilities(system_instructions=True).system_rules, gates.START)  # Codex's.
        self.assertEqual(HarnessCapabilities(system_refresh="turn").system_rules, "")  # Nothing without instructions.
        with self.assertRaises(dataclasses.FrozenInstanceError):
            old.steering = False
        with self.assertRaises(AttributeError):
            old.question_mode = gates.NONE

    def test_replace_with_an_old_name_changes_the_new_field(self):
        claude = caps("claude")
        self.assertEqual(dataclasses.replace(claude, steering=False).steer, gates.NONE)
        self.assertEqual(dataclasses.replace(claude, rate_limit_retry=False).retry,
                         frozenset({gates.SERVER_FAULT, gates.INCOMPLETE}))
        self.assertNotIn(gates.STOP_COMMAND, dataclasses.replace(claude, command_stop=False).provides)
        self.assertFalse(dataclasses.replace(claude, collab=False).consult)
        self.assertEqual(dataclasses.replace(claude, image_bytes=0, image_frame=0).images, ())

    def test_an_unknown_name_or_value_is_refused(self):
        with self.assertRaises(TypeError):
            HarnessCapabilities(steers=True)
        for bad in (dict(steer="sometimes"), dict(question_mode="later"), dict(retry={"often"}),
                    dict(provides={"everything"}), dict(images=(1,)), dict(tool_budget="soft"),
                    dict(question_refusal="maybe"), dict(system_rules="always")):
            with self.subTest(bad), self.assertRaises(ValueError):
                HarnessCapabilities(**bad)

    def test_a_roster_entry_takes_the_old_question_flags_and_reads_them_back(self):
        self.assertEqual(roster.QUESTION_MODES, gates.QUESTION_MODES)
        self.assertEqual(RosterEntry("m", "s", live_questions=True).question_mode, gates.LIVE)
        paused = RosterEntry("m", "s", paused_questions=True)
        self.assertEqual((paused.question_mode, paused.paused_questions, paused.live_questions), (gates.PAUSED, True, False))
        self.assertTrue(RosterEntry("m", "s", question_mode=gates.LIVE).live_questions)
        with self.assertRaises(ValueError):
            RosterEntry("m", "s", question_mode="often")

    def test_the_roster_and_the_backend_say_the_same_way_of_asking(self):
        for name in CORE:
            with self.subTest(name):
                self.assertEqual(CORE_HARNESSES[name].question_mode, caps(name).question_mode)

    def test_a_job_recorded_with_capabilities_of_either_shape_gates_the_same(self):
        """A job's ``harness_capabilities`` (core/jobs.py), an object of an older release's shape (old names only) or
        of the new one: every gate reads the same of both."""
        for name, old in OLD.items():
            new = caps(name)
            shape = SimpleNamespace(**{k: v for k, v in dataclasses.asdict(HarnessCapabilities(**old)).items()
                                       if k not in {"retry", "provides", "images", "steer", "question_mode", "consult",
                                                    "system_rules", "tool_budget"}},
                                    **{field: getattr(HarnessCapabilities(**old), field) for field in OLD_CAPABILITIES})
            for feature in gates.FEATURES:
                if gates.FEATURES[feature].provides or feature in ("images" if name == "codex" else ()):
                    continue  # An old shape says none of its methods but stop_command, nor images it takes with no limit.
                with self.subTest(name=name, feature=feature):
                    self.assertEqual(gates.allows(shape, feature), gates.allows(new, feature))

    def test_the_bridge_tools_order_and_the_butlers_default(self):
        from covey.core import butler
        self.assertEqual(roster.BUTLER_ORDER[:3], ("claude", "codex", "agy"))
        self.assertEqual(butler.HARNESS, roster.BUTLER_ORDER[0])


class TableTest(unittest.TestCase):
    def test_what_each_core_harness_can_do_here_and_on_a_device(self):
        expected = {
            "claude": {"steer", "questions", "rewind", "compact", "fork", "consult", "butler", "lead", "read_only",
                       "handoff", "subagents", "images", "stop_commands", "policy", "quota", "retry_rate_limited",
                       "retry_server_fault", "retry_incomplete"},
            "codex": {"steer", "questions", "fork", "consult", "butler", "lead", "read_only", "handoff", "ask_once",
                      "images", "retry_rate_limited", "retry_server_fault"},
            "agy": {"steer", "compact", "consult", "butler", "lead", "read_only", "ask_once", "stop_commands",
                    "retry_rate_limited", "retry_server_fault"},
            "dsh": {"butler", "lead", "retry_rate_limited", "retry_server_fault"},
        }
        for name, found in expected.items():
            with self.subTest(name):
                self.assertEqual(set(gates.actions(caps(name), HERE)), found)
        # A device turns DEVICE_OFF off, whatever the capabilities say.
        self.assertEqual(set(gates.actions(caps("claude"), THERE)),
                         {"steer", "questions", "read_only", "handoff", "images", "policy", "quota",
                          "retry_rate_limited", "retry_server_fault", "retry_incomplete"})
        self.assertEqual(gates.actions(caps("claude", THERE)), gates.actions(caps("claude"), THERE))

    def test_every_need_is_a_field_and_every_method_one_of_providable(self):
        fields = {field.name for field in dataclasses.fields(HarnessCapabilities)}
        for feature, gate in gates.FEATURES.items():
            with self.subTest(feature):
                self.assertTrue(gate.title)
                for term in gate.needs:
                    self.assertIn(term if isinstance(term, str) else term[0], fields)
                self.assertLessEqual(set(gate.provides), set(gates.PROVIDABLE))
        self.assertLessEqual(set(gates.DEVICE_OFF), fields)
        self.assertEqual(set(gates.RETRY_FEATURES), set(gates.RETRIES))

    def test_provides_names_exactly_the_optional_methods_a_core_backend_has(self):
        for name, cls in CORE.items():
            backend = cls()
            declared = caps(name).provides
            with self.subTest(name):
                for method, attribute in METHODS.items():
                    has = callable(getattr(backend, attribute, None))
                    if method == gates.FORK_AT:
                        has = has and caps(name).rewind
                    self.assertEqual(method in declared, has, method)
        # stop_command is the run handle's: Claude Code's and agy's controls have it.
        from covey.backends.agy.control import AgyControl
        from covey.backends.claude.control import ClaudeControl
        self.assertTrue(callable(getattr(ClaudeControl, "stop_command", None)))
        self.assertTrue(callable(getattr(AgyControl, "stop_command", None)))
        self.assertEqual({name for name in CORE if gates.STOP_COMMAND in caps(name).provides}, {"claude", "agy"})

    def test_a_declaration_asked_by_name_reads_the_backend(self):
        self.assertEqual(harnesses.declared(gates.POLICY_SIGNALS), frozenset({"claude"}))
        self.assertEqual(harnesses.declared(gates.HANDOFF_SUMMARY), frozenset({"claude", "codex"}))
        self.assertEqual(account_pools.pooled(), ("agy",))
        self.assertIsNotNone(account_pools.pool())
        self.assertIsNone(account_pools.pool("codex"))


class ReadersTest(unittest.TestCase):
    def test_a_question_refused_ends_the_run_where_the_harness_says_so(self):
        spec = SimpleNamespace(refuses_questions=True)
        self.assertFalse(gates.refusal_ends_run(caps("claude"), spec))
        self.assertTrue(gates.refusal_ends_run(HarnessCapabilities(question_refusal=gates.ENDS_RUN), spec))
        # An extension's Harness of an older release says it on its spec alone.
        self.assertTrue(gates.refusal_ends_run(HarnessCapabilities(), SimpleNamespace(refuses_questions=False)))
        questions = object.__new__(native_questions.NativeQuestions)
        questions.harness = SimpleNamespace(backend=SimpleNamespace(
            capabilities=lambda ctx: HarnessCapabilities(question_mode=gates.LIVE, question_refusal=gates.ENDS_RUN)),
            spec=spec)
        rpc = mock.Mock()
        self.assertFalse(questions.refused_in_proxy_topic(HERE, SimpleNamespace(job_id=1), {"request_id": 1}, rpc))
        rpc.reject_question.assert_not_called()

    def test_the_bridges_one_shot_answers_only_for_a_harness_that_declares_it(self):
        from covey.app import assist
        from covey.app.butler import track_judge
        ctx = make_context(Path("/x"))
        app = SimpleNamespace(harness=SimpleNamespace(backend=ClaudeBackend(), context=ctx))
        self.assertIsNotNone(assist.tools_of({"claude": app}, "claude")[0])
        self.assertTrue(track_judge.bridge_one_shot(app.harness.backend, ctx))
        bare = SimpleNamespace(harness=SimpleNamespace(backend=SimpleNamespace(capabilities=lambda c: HarnessCapabilities()),
                                                       context=ctx))
        self.assertEqual(assist.tools_of({"claude": bare}, "claude"), (None, None))  # A name alone is nothing.
        self.assertFalse(track_judge.bridge_one_shot(CodexBackend(), ctx))  # Its own ask_once.

    def test_a_harness_says_its_sign_in_before_a_question_only_where_it_declares_it(self):
        from covey.app import assist
        ctx = make_context(Path("/x"))
        with tempfile.TemporaryDirectory() as state, \
                mock.patch.object(AntigravityBackend, "ask_ready", return_value="not_signed_in") as ready:
            self.assertEqual(assist.ready(state, "agy", ctx, AntigravityBackend()), "not_signed_in")
            ready.assert_called_once_with(state)
            self.assertEqual(assist.ready(state + "-c", "codex", ctx, CodexBackend()), "")
            self.assertEqual(assist.ready(state + "-n", "agy", ctx, None), "")
        with mock.patch("covey.backends.agy.accounts.configured", return_value=True), \
                mock.patch("covey.backends.agy.accounts.load", return_value=["主号"]), \
                mock.patch("covey.backends.agy.accounts.Records") as records, \
                mock.patch("covey.backends.agy.accounts.held", return_value=True):
            records.return_value.read.return_value = {}
            self.assertEqual(AntigravityBackend.ask_ready("/absolute/state"), "quota_exhausted")

    def test_a_switch_asks_for_a_summary_only_of_a_harness_that_writes_one(self):
        for name, cls in CORE.items():
            with self.subTest(name):
                self.assertEqual(provides(cls(), make_context(Path("/x")), gates.HANDOFF_SUMMARY),
                                 callable(getattr(cls, "handoff_summary", None)))
        source = Path(switch_handoff.__file__).read_text()
        self.assertNotIn('getattr(app.backend, "handoff_summary"', source)
        self.assertIn("gates.HANDOFF_SUMMARY", source)

    def test_a_digest_is_read_only_of_a_harness_that_provides_it(self):
        read = []
        backend = SimpleNamespace(session_digest=lambda ctx, session, *a: read.append(session) or "digest",
                                  capabilities=lambda ctx: HarnessCapabilities())
        ctx = SimpleNamespace(state_dir="/absolute/state", device="", options={})
        harness = SimpleNamespace(backend=backend)
        with mock.patch.object(collab_channel, "helper_session", return_value="s1"):
            self.assertEqual(collab_channel.trail(harness, ctx, "h" * 32), "")  # Undeclared: never read.
            backend.capabilities = lambda ctx: HarnessCapabilities(provides={gates.SESSION_DIGEST})
            self.assertEqual(collab_channel.trail(harness, ctx, "h" * 32), "digest")
        self.assertEqual(read, ["s1"])
        self.assertEqual(switch_handoff.relay_handoff(ctx, backend, {}), "")

    def test_a_fork_at_a_point_only_on_a_harness_that_provides_it(self):
        point = mock.Mock(return_value={"keep": "k1"})
        ctx = SimpleNamespace(state_dir=Path("/absolute/state"), workdir="/absolute/work", device="", options={},
                              sessions_dir="")
        record = {"job_id": 2, "prompt_uuid": "p", "prompt_session": "s1"}
        harness = SimpleNamespace(backend=SimpleNamespace(rewind_point=point), spec=SimpleNamespace(
            session_filename="sid", session_pattern=None))
        store = mock.Mock()
        store.query.return_value = [("k", record)]
        for declared, want in ((HarnessCapabilities(native_fork=True, rewind=True), None),
                               (HarnessCapabilities(native_fork=True, provides={gates.FORK_AT}),
                                {"fork_session": "s1", "fork_at": "k1"})):
            harness.backend.capabilities = lambda ctx, declared=declared: declared
            with self.subTest(declared.provides), \
                    mock.patch.object(butler_tracks, "read_object", return_value={"workdir": "/absolute/work"}), \
                    mock.patch.object(butler_tracks, "read_session_id", return_value="s1"), \
                    mock.patch.object(butler_tracks, "directory_store", return_value=store):
                self.assertEqual(butler_tracks.fork_options(ctx, harness, "chat", lambda *_: None), want)

    def test_the_idle_compaction_starts_only_for_a_harness_that_compacts_alone(self):
        gateway = SimpleNamespace(runtime=SimpleNamespace(detached=lambda: True, log=lambda *a: None))
        job = SimpleNamespace(job_id=1, message_id="m", topic_id="t")
        ctx = make_context(Path("/x"))
        for declared, asked in ((HarnessCapabilities(compaction=True), False),
                                (HarnessCapabilities(compaction=True, provides={gates.COMPACT_SESSION}), True)):
            compaction = mock.Mock()
            compaction.request.return_value = None
            app = SimpleNamespace(backend=SimpleNamespace(capabilities=lambda ctx, declared=declared: declared,
                                                          compact_session=mock.Mock()), compaction=compaction)
            with self.subTest(declared.provides), \
                    mock.patch.object(idle_compaction.contract, "traits_of", return_value=SimpleNamespace(own_turn=True)), \
                    mock.patch.object(idle_compaction, "context_for_job", return_value=ctx):
                idle_compaction.after_runner(gateway, app, job, ctx, None)
            self.assertEqual(compaction.request.called, asked)

    def test_the_policy_guard_reads_only_a_harness_that_gives_signals(self):
        self.assertEqual(policy_guard.signalling(), frozenset({"claude"}))
        from covey.core.policy_feed import match_task
        row = {"time": "2026-12-03T00:00:00Z", "request_time": "2026-12-03T00:00:00Z", "session": "x"}
        with mock.patch("covey.core.policy_feed.valid_observation", return_value=True), \
                mock.patch("covey.core.policy_feed.digest", return_value="x"):
            records = [{"backend": "codex", "status": "running", "session_id": "s", "created_at": "2026-12-02T00:00:00Z"}]
            self.assertEqual(match_task(row, records, 2e9, frozenset({"claude"}))[1], "no_active_task_interval")
            self.assertEqual(match_task(row, records, 2e9, frozenset({"codex"}))[1], "exact_session_and_interval")

    def test_a_spent_quota_is_refined_only_where_the_harness_says_so(self):
        from covey.core.result import ExecutionOutcome
        result = SimpleNamespace(outcome=ExecutionOutcome("failed", "rate_limited"), limit=None, failure_detail="")
        with mock.patch.object(quota_failure.quota_sources, "enabled", return_value=True), \
                mock.patch.object(quota_failure, "snapshot", return_value=None) as snapshot:
            for name in ("codex", "agy", "dsh"):
                self.assertIs(quota_failure.refine(name, make_context(Path("/x")), result), result)
            snapshot.assert_not_called()
            quota_failure.refine("claude", make_context(Path("/x")), result)
            snapshot.assert_called_once()


class CompactionStampTest(unittest.TestCase):
    """compact-next.json names the Harness and the session it was asked for (app/butler/compaction.py): another one's,
    after 换配置 or on a new session, is dropped, never taken (T1198's gap); an older release's, naming neither, is any's."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "topic").mkdir()
        self.ctx = make_context(root, topic_id="t" * 32, history_path=root / "topic" / "history.jsonl",
                                session_path=root / "topic" / "claude_session_id")
        spec = SimpleNamespace(name="claude", session_pattern=__import__("re").compile(r"[0-9a-f-]{36}"))
        self.backend = SimpleNamespace(capabilities=lambda ctx: HarnessCapabilities(compaction=True))
        self.compaction = Compaction(SimpleNamespace(backend=self.backend, spec=spec), runtime=SimpleNamespace(log=lambda *a: None))
        self.job = SimpleNamespace(job_id=2, message_id="job-2")

    def take(self, session):
        with mock.patch("covey.app.butler.compaction.upsert_job_record"):
            return self.compaction.turn_context(self.ctx, self.job, session).options.get("compact_first")

    def test_a_request_of_another_session_is_dropped(self):
        old, new = str(uuid.uuid4()), str(uuid.uuid4())
        self.ctx.session_path.write_text(old)
        self.compaction.set_requested(self.ctx, 1)
        stamp = __import__("json").loads((self.ctx.history_path.parent / "compact-next.json").read_text())
        self.assertEqual((stamp["harness"], stamp["session_id"]), ("claude", old))
        self.ctx.session_path.write_text(new)
        self.assertIsNone(self.compaction.request(self.ctx))  # The idle compaction does not take it either.
        self.assertFalse(self.take(new))
        self.assertFalse((self.ctx.history_path.parent / "compact-next.json").exists())

    def test_its_own_session_takes_it_and_an_older_releases_is_any_sessions(self):
        old = str(uuid.uuid4())
        self.ctx.session_path.write_text(old)
        self.compaction.set_requested(self.ctx, 1)
        self.assertTrue(self.take(old))
        (self.ctx.history_path.parent / "compact-next.json").write_text('{"at": 1, "job_id": 1, "click": ""}')
        self.assertTrue(self.take(str(uuid.uuid4())))

    def test_another_harness_s_request_is_dropped(self):
        (self.ctx.history_path.parent / "compact-next.json").write_text(
            '{"at": 1, "job_id": 1, "click": "", "harness": "agy", "session_id": ""}')
        self.assertFalse(self.take(str(uuid.uuid4())))


class AppImportsTest(unittest.TestCase):
    def test_the_app_imports_no_backend(self):
        """app/ reaches a backend through its object (core/gates.py provides) or a core module, never by importing it."""
        found = []
        for path in sorted((REPO / "covey" / "app").rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                names = ([node.module or ""] if isinstance(node, ast.ImportFrom)
                         else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
                found += [f"{path.relative_to(REPO)}:{node.lineno}" for name in names if name.startswith("covey.backends")]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
