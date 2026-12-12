"""The write gate of a memory entry (core/memory_gate.py): time words and a live state refused or rewritten, vague pointers
only flagged, a decision never refused. Its write and revise (WAVE12 C8) write what the same core/memstore.py call writes,
byte for byte; the one way the owner's words go in (T908 M3a): a learned rule that grants waits in 待审核, a rule for every
topic holds where it was said while 待审核 asks (an accept moves it, never a second one), the same words as a lead's line
confirm that line; and app/memory/memory_proof.py, the only maker of a Proven, proves a quote in a turn of the owner's."""
from __future__ import annotations

import itertools
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from covey.core.memory_gate import accept, check


class GateTest(unittest.TestCase):
    def test_live_state_is_refused_with_no_rewrite(self):
        verdict = check("现网第 459 代", kind="note")
        self.assertFalse(verdict.ok)
        self.assertEqual(verdict.text, "")
        self.assertIn("dynamic", verdict.flags)
        self.assertTrue(verdict.reason)

    def test_leading_time_word_is_rewritten(self):
        for text, want in (("从今天起回复用中文", "回复用中文"), ("今天开始部署要先问", "部署要先问"), ("目前只用中文回复", "只用中文回复"),
                           ("现在，先问再做", "先问再做")):
            verdict = check(text, kind="rule")
            self.assertFalse(verdict.ok, text)
            self.assertEqual(verdict.text, want)

    def test_time_word_that_cannot_go_is_refused_with_a_reason(self):
        for text in ("今天要先问", "现在的流程是A", "刚才说的那样办"):
            verdict = check(text, kind="rule")
            self.assertFalse(verdict.ok, text)
            self.assertEqual(verdict.text, "")
            self.assertIn("会过时", verdict.reason)

    def test_words_not_in_the_list_pass(self):
        # "上午" is not one of TIME_WORDS and nothing else matches: it passes (the gate keeps to the two hard cases).
        verdict = check("按上午已优化的方式处理", kind="rule")
        self.assertTrue(verdict.ok)
        self.assertEqual(verdict.flags, ())

    def test_commit_and_clock_time_are_not_refused_or_flagged(self):
        verdict = check("11-26 15:21 授权推送 a1b2c3d", kind="note")
        self.assertTrue(verdict.ok)
        self.assertEqual(verdict.flags, ())

    def test_vague_pointer_is_flagged_only(self):
        verdict = check("这个专项的部署要先问", kind="rule")
        self.assertTrue(verdict.ok)
        self.assertEqual(verdict.flags, ("vague",))

    def test_clear_rule_passes_clean(self):
        verdict = check("回复主人用中文", kind="rule")
        self.assertTrue(verdict.ok)
        self.assertEqual((verdict.text, verdict.flags), ("回复主人用中文", ()))

    def test_an_automatic_write_keeps_the_rewrite_or_nothing(self):
        self.assertEqual(accept("从今天起回复主人用中文", kind="rule")[0], "回复主人用中文")
        self.assertEqual(accept("现网第 459 代是稳定版", kind="rule")[0], "")
        self.assertEqual(accept("回复主人用中文", kind="rule")[0], "回复主人用中文")

    def test_decision_is_never_refused(self):
        verdict = check("今天部署吗？现网第 459 代，这个先不动", kind="decision")
        self.assertTrue(verdict.ok)
        self.assertEqual(set(verdict.flags), {"vague", "dynamic"})



NOW = 1_800_000_000.0
PID, TOPIC = "p" + "1" * 11, "t" * 64


def files(state: Path) -> dict:
    return {path.relative_to(state).as_posix(): path.read_bytes() for path in sorted(state.rglob("*")) if path.is_file()}


class PassThroughTest(unittest.TestCase):
    """W1-0: write and revise are core/memstore.py's writes under another name; nothing calls them yet (W1-D will)."""

    def pinned(self):
        counter = itertools.count(1)
        return (mock.patch("secrets.token_hex", side_effect=lambda n=32: f"{next(counter):0{2 * n}x}"),
                mock.patch("secrets.token_bytes", side_effect=lambda n=32: next(counter).to_bytes(n, "big")),
                mock.patch("time.time", return_value=NOW))

    def same(self, before, through, direct):
        """The files ``through`` writes (after ``before``) in one state directory, and ``direct`` in another: equal, byte for
        byte. ``through``'s result."""
        results, trees = [], []
        for act in (through, direct):
            with tempfile.TemporaryDirectory() as temp:
                state = Path(temp)
                patches = self.pinned()
                with patches[0], patches[1], patches[2]:
                    made = before(state)
                    results.append(act(state, made))
                trees.append(files(state))
        self.assertEqual(sorted(trees[0]), sorted(trees[1]))
        for name in trees[0]:
            with self.subTest(file=name):
                self.assertEqual(trees[0][name], trees[1][name])
        self.assertGreater(len(trees[0]), 0)
        return results[0]

    @staticmethod
    def project(state):
        from covey.core import projects

        projects.create(state, projects.new_record(chat_id="oc_chat", name="迁移账单", project_id=PID, now=NOW))
        return None

    def test_a_write_is_memstores_add_or_add_decision(self):
        from covey.core import memory_gate, memstore, turn_source
        from covey.core.memory_gate import Proof, Proven

        owner = Proven(Proof(message_id="om_1", quote="以后部署都先问我一句", via="butler"), turn_source.LEVEL_OWNER)
        cases = (
            # The owner's words, proven: his. Global, through the butler.
            (dict(kind="rule", scope="global", text="部署前先问主人", title="部署先问", why="主人说的", repos=("covey",), proof=owner,
                  by="butler", source="memory_save", place="butler"),
             lambda state: memstore.add(state, kind="rule", scope="global", text="部署前先问主人", title="部署先问", why="主人说的",
                                        said="owner", by="butler", repos=("covey",), who="butler",
                                        origin={"message_id": "om_1", "quote": "以后部署都先问我一句", "via": "butler"},
                                        because={"source": "memory_save", "place": "butler"}, now=NOW)),
            # No proof: a summary of the lead's, in the project.
            (dict(kind="note", scope="project", owner_key=PID, text="账单表按日期分区", proof=None, by="lead",
                  source="project_remember", place="lead"),
             lambda state: memstore.add(state, kind="note", scope="project", owner_key=PID, text="账单表按日期分区",
                                        said="summary", by="lead", origin={}, who="lead",
                                        because={"source": "project_remember", "place": "lead"}, now=NOW)),
            # An agent's level is no proof either; a topic's rule.
            (dict(kind="rule", scope="topic", owner_key=TOPIC, text="只改测试目录", proof=Proven(Proof(message_id="om_2"), "agent"),
                  by="lead", source="x", place="topic"),
             lambda state: memstore.add(state, kind="rule", scope="topic", owner_key=TOPIC, text="只改测试目录", said="summary",
                                        by="lead", origin={"message_id": "om_2"}, who="lead",
                                        because={"source": "x", "place": "topic"}, now=NOW)),
            # A decision with its fields.
            (dict(kind="decision", scope="project", owner_key=PID, text="主人答：范围？→全部", proof=owner, by="owner",
                  source="answer", place="topic", decision={"question": "范围？", "answer": "全部", "question_ref": "ab" * 8 + "-1",
                                                            "category": "other", "ignored": "x"}),
             lambda state: memstore.add_decision(state, scope="project", owner_key=PID, text="主人答：范围？→全部", said="owner",
                                                 by="owner", question="范围？", answer="全部", question_ref="ab" * 8 + "-1",
                                                 category="other", who="owner", because={"source": "answer", "place": "topic"},
                                                 origin={"message_id": "om_1", "quote": "以后部署都先问我一句", "via": "butler"},
                                                 now=NOW)),
        )
        for given, direct in cases:
            with self.subTest(kind=given["kind"], scope=given["scope"]):
                written = self.same(self.project, lambda state, _: memory_gate.write(state, now=NOW, **given),
                                    lambda state, _: direct(state))
                self.assertEqual((written.said, written.scope, written.review, written.reason),
                                 ("owner" if given["proof"] is owner else "summary", given["scope"], "", ""))
                self.assertEqual(written.entry.text, given["text"])

    def test_a_write_that_supersedes_is_add_then_supersede(self):
        from covey.core import memory_gate, memstore

        def before(state):
            self.project(state)
            return memstore.add(state, kind="rule", scope="project", owner_key=PID, text="旧的约定", said="summary", by="lead",
                                now=NOW).ref

        def direct(state, old):
            new = memstore.add(state, kind="rule", scope="project", owner_key=PID, text="新的约定", said="summary", by="lead",
                               origin={}, who="lead", because={"source": "s", "place": "lead"}, now=NOW)
            memstore.supersede(state, old, new.ref, who="lead", because={"source": "s", "place": "lead"}, now=NOW)

        self.same(before, lambda state, old: memory_gate.write(state, kind="rule", scope="project", owner_key=PID, text="新的约定",
                                                               proof=None, by="lead", source="s", place="lead", supersedes=old,
                                                               now=NOW), direct)

    def test_a_revision_is_memstores_edit_supersede_settle_archive_or_void(self):
        from covey.core import memory_gate, memstore

        def before(state):
            self.project(state)
            rule = memstore.add(state, kind="rule", scope="project", owner_key=PID, text="账单表按日期分区", said="summary",
                                by="lead", now=NOW).ref
            other = memstore.add(state, kind="rule", scope="project", owner_key=PID, text="账单表按租户分区", said="summary",
                                 by="lead", now=NOW).ref
            decision = memstore.add_decision(state, scope="project", owner_key=PID, text="主人答：范围？→全部", now=NOW).ref
            return rule, other, decision

        because = {"source": "project_memory_revise"}
        cases = (
            ("update", 0, dict(text="账单表按月分区", why="改了"),
             lambda state, refs: memstore.edit(state, refs[0], text="账单表按月分区", why="改了", who="lead", because=because)),
            ("supersede", 0, dict(by_ref=None),
             lambda state, refs: memstore.supersede(state, refs[0], refs[1], who="lead", because=because)),
            ("settle", 2, {}, lambda state, refs: memstore.settle(state, refs[2], who="lead", because=because)),
            ("archive", 0, {}, lambda state, refs: memstore.archive(state, refs[0], who="lead", because=because)),
            ("void", 0, {}, lambda state, refs: memstore.void(state, refs[0], who="lead", because=because)),
            ("retire", 2, {}, lambda state, refs: memstore.settle(state, refs[2], who="lead", because=because)),
            ("retire", 0, {}, lambda state, refs: memstore.archive(state, refs[0], who="lead", because=because)),
        )
        for action, which, extra, direct in cases:
            with self.subTest(action=action, which=which):
                def through(state, refs, action=action, which=which, extra=extra):
                    extra = {**extra, "by_ref": refs[1]} if "by_ref" in extra else extra
                    return memory_gate.revise(state, refs[which], action, proof=None, by="lead",
                                              source="project_memory_revise", **extra)

                written = self.same(before, through, direct)
                self.assertIsNotNone(written.entry)

    def test_a_supersede_with_words_writes_the_new_entry_first(self):
        from covey.core import memory_gate, memstore

        def before(state):
            self.project(state)
            return memstore.add(state, kind="note", scope="project", owner_key=PID, text="旧资料", said="summary", by="lead",
                                now=NOW).ref

        def direct(state, old):
            new = memstore.add(state, kind="note", scope="project", owner_key=PID, text="新资料", said="summary", by="lead",
                               origin={}, who="lead", because={"source": "s"}, now=None)
            memstore.supersede(state, old, new.ref, who="lead", because={"source": "s"})

        written = self.same(before, lambda state, old: memory_gate.revise(state, old, "supersede", proof=None, by="lead",
                                                                          source="s", text="新资料"), direct)
        self.assertEqual(written.entry.text, "新资料")

    def test_an_action_it_does_not_know_writes_nothing(self):
        from covey.core import memory_gate

        with tempfile.TemporaryDirectory() as temp, self.assertRaises(ValueError):
            memory_gate.revise(Path(temp), "global:g1", "delete", proof=None, by="lead", source="s")
        self.assertEqual(set(memory_gate.REVISIONS), {"update", "supersede", "settle", "archive", "void"})


class MemoryProofTest(unittest.TestCase):
    class Access:
        def __init__(self, owner="ou_owner", fails=False):
            self.owner, self.fails = owner, fails

        def is_owner(self, open_id):
            if self.fails:
                raise RuntimeError("cannot tell")
            return open_id == self.owner

    def test_the_owners_click_proves_itself_and_nobody_elses_does(self):
        from covey.app.memory import memory_proof
        from covey.core import turn_source
        from covey.core.memory_gate import Proof, Proven

        self.assertEqual(memory_proof.by_click(self.Access(), "ou_owner", "card"),
                         Proven(Proof(via="card"), turn_source.LEVEL_OWNER))
        for access, open_id in ((self.Access(), "ou_member"), (self.Access(), ""), (self.Access(fails=True), "ou_owner")):
            with self.subTest(open_id=open_id):
                self.assertIsNone(memory_proof.by_click(access, open_id, "card"))

    def test_a_quote_is_proven_only_in_a_turn_of_the_owners_own_words(self):
        from support.records import write_job

        from covey.app.memory import memory_proof
        from covey.core import turn_source
        from covey.core.memory_gate import Proof, Proven

        class Access:
            def owner_turn(self, chat, sender):
                return sender == "ou_owner"

        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            said = "以后部署都先问我一句，别直接上"
            for key, sender, extra in (("om_1", "ou_owner", {}), ("om_2", "ou_other", {}), ("main-tok1", "ou_owner", {}),
                                       ("om_3", "ou_owner", {"turn_source": turn_source.make(turn_source.ANSWER, asserted_by="owner",
                                                                                             origin={"question": "ab" * 8})})):
                write_job(state, key, message_id=key, chat_id="oc_dm", sender_id=sender, user_text=said, **extra)
            prove = lambda key, **proof: memory_proof.prove(Access(), state, Proof(**proof), job_key=key)  # noqa: E731
            self.assertEqual(prove("om_1", quote="部署都先问我 一句", via="butler"),
                             Proven(Proof(message_id="om_1", quote="部署都先问我 一句", via="butler"), turn_source.LEVEL_OWNER,
                                    said="部署都先问我 一句"))  # Whitespace aside.
            self.assertEqual(prove("om_3", quote="别直接上").proof.question, "ab" * 8)  # The question his answer was to.
            for name, key, proof in (("not-his-words", "om_1", dict(quote="以后都直接部署")), ("no-quote", "om_1", dict(quote="")),
                                     ("another-message", "om_1", dict(quote="别直接上", message_id="om_9")),
                                     ("not-his-turn", "om_2", dict(quote="别直接上")),
                                     ("a-hand-on", "main-tok1", dict(quote="别直接上")),  # Not a message of his the Bridge took in.
                                     ("no-job", "om_404", dict(quote="别直接上")), ("no-key", "", dict(quote="别直接上")),
                                     ("a-path", "../om_1", dict(quote="别直接上"))):
                with self.subTest(name):
                    self.assertIsNone(prove(key, **proof))


class OneWayInTest(unittest.TestCase):
    """T908 M3a: what core/memory_gate.py write does with the owner's words beyond passing them through."""

    def setUp(self):
        from covey.core import projects

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        projects.create(self.state, projects.new_record(chat_id="oc_chat", name="迁移账单", project_id=PID, now=NOW))

    def owner(self, quote="以后都这样"):
        from covey.core import turn_source
        from covey.core.memory_gate import Proof, Proven

        return Proven(Proof(message_id="om_1", quote=quote), turn_source.LEVEL_OWNER)

    def write(self, **given):
        from covey.core import memory_gate

        return memory_gate.write(self.state, **{"kind": "rule", "scope": "project", "owner_key": PID, "proof": self.owner(),
                                                "by": "owner", "source": "learn", "place": "topic", **given})

    def test_a_learned_note_of_global_or_a_project_that_grants_waits_in_review_too(self):
        """P2: the butler or a lead may pick a 资料 of 全局 or of its project for a topic, whose turns read it as the owner's
        (app/memory/memory_picks.py): a learned one whose words name a deploy waits for him, as a learned rule does."""
        from covey.core import memory_gate, memory_review, memstore

        for scope, owner in (("global", ""), ("project", PID)):
            with self.subTest(scope):
                written = self.write(kind="note", scope=scope, owner_key=owner, text="Covey 改完直接部署到本机现网",
                                     learned=True)
                self.assertEqual((written.entry, written.reason, written.grant), (None, memory_gate.GRANT, "deploy"))
                item = next(item for item in memory_review.items(self.state) if item.key == written.review)
                self.assertEqual((item.suggest["kind"], item.suggest["scope"], item.suggest["grant"]), ("note", scope, "deploy"))
        self.assertEqual(memstore.entries(self.state), [])
        key = next(item.key for item in memory_review.items(self.state) if item.suggest.get("scope") == "global")
        found = memstore.find(self.state, memory_review.decide(self.state, key, "accept")["refs"][0])
        self.assertEqual((found.kind, found.scope, found.said), ("note", "global", "owner"))
        # The butler's own memory_save (not learned) writes it as it is.
        self.assertIsNotNone(self.write(kind="note", scope="global", owner_key="", text="同事的机器只读").entry)

    def test_a_learned_rule_that_grants_waits_in_review_and_is_written_nowhere(self):
        from covey.core import memory_gate, memory_review, memstore

        for text, grant in (("改完直接部署到本机", "deploy"), ("旧分支直接删掉", "delete"), ("额度不够直接扣共享池", "额度")):
            with self.subTest(grant):
                written = self.write(text=text, learned=True, origin={"topic_key": "t1"})
                self.assertEqual((written.entry, written.reason, written.grant, written.fresh), (None, memory_gate.GRANT, grant, True))
                item = next(item for item in memory_review.items(self.state) if item.key == written.review)
                self.assertEqual((item.type, item.suggest, item.quote, item.origin),
                                 ("learn", {"kind": "rule", "scope": "project", "project_key": PID, "grant": grant}, "以后都这样",
                                  {"topic_key": "t1"}))
        self.assertEqual(memstore.entries(self.state), [])
        # Not learned (the butler's, the owner's click), or a topic's own note: written as it is.
        self.assertIsNotNone(self.write(text="改完直接部署到本机").entry)
        self.assertIsNotNone(self.write(kind="note", text="部署脚本在 scripts 下", learned=True, scope="topic",
                                        owner_key="t1").entry)
        # Accepted, it holds, his: the one way a learned rule that grants comes into force.
        key = next(item.key for item in memory_review.items(self.state) if item.suggest.get("grant") == "delete")
        done = memory_review.decide(self.state, key, "accept")
        found = memstore.find(self.state, done["refs"][0])
        self.assertEqual((found.text, found.said, found.scope, found.status), ("旧分支直接删掉", "owner", "project", "active"))

    def test_a_rule_for_every_topic_holds_where_it_was_said_and_an_accept_moves_that_line(self):
        from covey.core import memory_review, memstore

        written = self.write(text="回复都用中文", wider="global")
        self.assertEqual((written.entry.scope, written.entry.said, written.fresh), ("project", "owner", True))
        [item] = memory_review.items(self.state)
        self.assertEqual((item.key, item.suggest, item.items), (written.review, {"kind": "rule", "scope": "global"},
                                                                (written.entry.ref,)))
        self.assertEqual(self.write(text="回复都用中文", wider="global").fresh, False)  # Asked once.
        done = memory_review.decide(self.state, written.review, "accept")
        [moved] = memstore.entries(self.state, scope="global")
        self.assertEqual((done["refs"], moved.code, moved.text), ([moved.ref], written.entry.code, "回复都用中文"))  # Moved: one line.
        self.assertEqual(memstore.find(self.state, written.entry.ref).status, "archived")
        self.assertEqual([entry.text for entry in memstore.entries(self.state, scope="project", owner_key=PID)], [])

    def test_a_refused_text_is_rewritten_unless_strict_and_pending_writes_nothing(self):
        from covey.core import memory_gate, memory_review, memstore

        self.assertEqual(self.write(text="从今天起回复用中文").entry.text, "回复用中文")
        strict = self.write(text="今天起汇报先给结论", strict=True)
        self.assertEqual((strict.entry, strict.rewrite), (None, "汇报先给结论"))
        self.assertIn("会过时", strict.reason)
        refused = self.write(text="现网第 9 代")
        self.assertEqual((refused.entry, refused.rewrite), (None, ""))
        held = self.write(scope="global", owner_key="", text="回复先给结论", by="butler", pending=True)
        self.assertEqual((held.entry, held.reason), (None, memory_gate.PENDING))
        self.assertEqual([item.suggest for item in memory_review.items(self.state)], [{"kind": "rule", "scope": "global"}])
        self.assertEqual([entry.text for entry in memstore.entries(self.state)], ["回复用中文"])

    def test_the_owners_words_the_same_as_a_summary_confirm_it_where_it_is(self):
        from covey.core import memstore

        for scope, owner in (("global", ""), ("project", PID), ("topic", "t1")):
            with self.subTest(scope):
                summed = memstore.add(self.state, kind="rule", scope=scope, owner_key=owner, text=f"合并前先跑冒烟（{scope}）",
                                      said="summary", by="lead")
                again, how = memstore.put(self.state, kind="rule", scope=scope, owner_key=owner, text=f"合并前先跑冒烟（{scope}）",
                                          said="summary", by="lead")
                self.assertEqual((again.ref, again.said, how), (summed.ref, "summary", memstore.SAME))
                written = self.write(scope=scope, owner_key=owner, text=f"合并前先跑冒烟（{scope}）")
                self.assertEqual((written.entry.ref, written.entry.code, written.entry.said, written.done),
                                 (summed.ref, summed.code, "owner", memstore.CONFIRMED))
                if scope != "topic":  # A topic's line keeps no origin of its own.
                    self.assertEqual(written.entry.origin.get("message_id"), "om_1")
                self.assertEqual(memstore.log_read(self.state)[0]["action"], "confirm")
                self.assertEqual(self.write(scope=scope, owner_key=owner, text=f"合并前先跑冒烟（{scope}）").done, memstore.SAME)
                self.assertEqual(len(memstore.entries(self.state, scope=scope, owner_key=owner)), 1)

    def test_a_global_line_of_the_machines_environment_waits_as_an_agents_md_suggestion(self):
        """A5 (DESIGN 6.8): a 全局 rule or note whose words are this machine's environment is written nowhere in the memory;
        it waits in 待审核 as an AGENTS.md 建议 (type env), once."""
        from covey.core import memory_gate, memory_review, memstore

        for kind, source, said in (("note", "learn", "learn"), ("rule", "memory_save", "butler"), ("note", "checkpoint", "collect")):
            with self.subTest(source):
                text = f"代码评审工具装在 /opt/review-{source}/bin，用它前先 source 一下"
                written = self.write(kind=kind, scope="global", owner_key="", text=text, source=source, learned=True,
                                     origin={"topic_key": "t1", "topic_number": 7})
                self.assertEqual((written.entry, written.reason, written.scope, written.fresh), (None, memory_gate.LOCAL, "global", True))
                item = next(item for item in memory_review.items(self.state) if item.key == written.review)
                self.assertEqual((item.type, item.text, item.quote, item.origin), ("env", text, "以后都这样",
                                                                                   {"topic_key": "t1", "topic_number": 7}))
                self.assertEqual(item.suggest, {"kind": kind, "scope": "global", "env": {"source": said, "why": "写了本机路径"}})
                self.assertFalse(self.write(kind=kind, scope="global", owner_key="", text=text, source=source).fresh)  # Asked once.
        self.assertEqual(memstore.entries(self.state), [])
        # The caller's model said it is the machine's environment (``local``): no path needed.
        told = self.write(kind="note", scope="global", owner_key="", text="Python 用系统自带的 3.11 解释器", local=True)
        self.assertEqual((told.entry, told.reason), (None, memory_gate.LOCAL))
        self.assertEqual(memstore.review_items(self.state)[-1]["suggest"]["env"]["why"], "像本机环境说明")

    def test_a_grant_with_a_path_is_kept_as_a_grant_and_a_project_or_topic_is_never_held_back(self):
        from covey.core import memory_gate, memory_review, memstore

        grant = "Covey 改完直接部署到 /opt/covey 下的本机现网"
        self.assertEqual(memory_gate.authorizes(grant), "deploy")
        kept = self.write(kind="note", scope="global", owner_key="", text=grant, by="butler", source="memory_save")
        self.assertEqual((kept.entry.scope, kept.reason), ("global", ""))  # 放行授权优先: in the memory, path or not.
        learned = self.write(kind="note", scope="global", owner_key="", text=grant + "，不用再问", learned=True)
        self.assertEqual((learned.reason, next(item.type for item in memory_review.items(self.state) if item.key == learned.review)),
                         (memory_gate.GRANT, "learn"))
        for scope, owner in (("project", PID), ("topic", "t1")):
            with self.subTest(scope):
                written = self.write(kind="note", scope=scope, owner_key=owner, text="这个专项的评审工具装在 /opt/review/bin",
                                     learned=True)
                self.assertEqual((written.entry.scope, written.reason), (scope, ""))
        self.assertEqual([item.type for item in memory_review.items(self.state)], ["learn"])
        self.assertEqual(len(memstore.entries(self.state)), 3)

    def test_the_owners_override_passes_that_one_gate_and_no_other(self):
        from covey.core import memory_review

        text = "评审工具装在 /opt/review/bin"
        written = self.write(kind="note", scope="global", owner_key="", text=text, by="web", source="web", owner_override=True,
                             token="w-op1")
        self.assertEqual((written.entry.scope, written.entry.text, written.reason), ("global", text, ""))
        refused = self.write(kind="note", scope="global", owner_key="", text="现网第 9 代的工具装在 /opt/review/bin", by="web",
                             source="web", owner_override=True)
        self.assertEqual((refused.entry, refused.reason[:6]), (None, "含会变的现状"))
        self.assertEqual(memory_review.items(self.state), [])
        from covey.core import memstore

        self.assertEqual(memstore.undo(self.state, "w-op1"), [written.entry.ref])  # ``token``: the change's undo token.


class LocalEnvTest(unittest.TestCase):
    """A5 (DESIGN 6.8): which words read as this machine's environment (``local_env``) and which grant (``authorizes``)."""

    # The live 全局 entries the design was checked against (DESIGN 第 7 节), in the shape of their words (a path and a name or two
    # changed): only the one of a tool's path is the machine's; a grant naming a deletion stays a grant.
    LIVE = {
        "rule-1": ("分析需求、给改进建议时，先代入主人的视角，想清楚他为什么会问这个问题、背后卡在哪里，从他实际遇到的痛点出发，"
                   "不要只拿别人的方案逐项对比。"),
        "note-1": ("管家开话题（包括排查、调研、改代码写实现，含主人发来的反馈或改进想法）一律直接开工，不用发启动卡等主人点开始；"
                   "只在部署上线、删除或不可逆操作前再问主人。"),
        "rule-2": "写文档或下结论时只写实际有的数据和内容；推算出来、自己觉得不太对的数字就不要写进去。",
        "rule-3": "开工前先查看当前状态，确认现况后再动手。",
        "rule-4": "回复主人用中文，会话再长也不换成英文。",
        "rule-5": "需要主人拍板的决定用问题卡发出（写 requires_user 和 questions），不只在回复末尾提问。",
        "note-2": ("Covey 的专项话题改完、检查过（测试和部署前预检通过）就直接部署到主人本机现网，网页有改一起发布，不用攒批再问主人；"
                   "别人的机器、stable 通道、回滚照常问主人。原因：主人说改完就自动部署体验更好；后来答过一题，范围收窄到 Covey 的专项话题"),
        "note-3": ("话题用 shell 写文档时别把带反引号的命令放进未加引号的 heredoc/echo：写 README 时反引号被执行，误触发了一次网页发布。"
                   "写文件用文件工具或带引号的 heredoc。"),
        "tool": ("网页工作台线上截图验收需要飞书网页登录时，用 tasks/shared/web-accept 复制代答的登录、不新扫码，"
                 "遇到“请重新授权”页点一次允许，用完删副本。原因：拆自另一条的私有后半句（本机路径，不进开源仓）"),
    }

    def test_of_the_live_entries_only_the_tools_path_is_the_machines_and_no_grant_is_held_back(self):
        from covey.core import memory_gate

        found = {name: memory_gate.local_env(text) for name, text in self.LIVE.items()}
        self.assertEqual({name for name, why in found.items() if why}, {"tool"})
        self.assertEqual(memory_gate.grants(self.LIVE["tool"]), "delete")  # 用完删副本 names a deletion…
        self.assertEqual(memory_gate.authorizes(self.LIVE["tool"]), "")  # …but lets no turn skip asking.
        for name in ("note-1", "note-2"):
            self.assertTrue(memory_gate.authorizes(self.LIVE[name]), name)

    def test_through_the_gate_the_tool_line_goes_to_review_and_the_others_are_written(self):
        from covey.core import memory_gate, memstore

        with tempfile.TemporaryDirectory() as tmp:
            for name, text in self.LIVE.items():
                kind = "rule" if name.startswith("rule") else "note"
                written = memory_gate.write(tmp, kind=kind, scope="global", text=text, proof=None, by="butler",
                                            source="memory_save")
                self.assertEqual(written.reason == memory_gate.LOCAL, name == "tool", name)
            self.assertEqual(len(memstore.entries(tmp, scope="global")), len(self.LIVE) - 1)
            self.assertEqual([item["type"] for item in memstore.review_items(tmp)], ["env"])

    def test_what_reads_as_the_machines_environment(self):
        from covey.core import memory_gate

        for text in ("工具装在 /opt/tools/bin", "Codex 的配置在 ~/.codex/config.toml", "设 CODEX_HOME 到数据盘", "PATH=$HOME/bin:$PATH",
                     "用 ${COVEY_DATA_HOME} 下的副本", "网关跑在 10601 端口", "监听 0.0.0.0:10601", "产物放在 tasks/runs/ 下",
                     "缓存目录放在 .cache/pip", "临时文件别写 /tmp", "仓库检出在 work/repos/covey-core"):
            with self.subTest(text):
                self.assertTrue(memory_gate.local_env(text))
        for text in ("用 Claude Code/Codex/Antigravity 都要拉齐", "做 A/B 测试", "部署/删除/花钱前先问", "文档见 https://example.com/a/b/c",
                     "用 /compact 压缩上下文", "改界面先照 docs/ui.md 出样张", "Python 用 3.11", "工作日 10:30 发汇总",
                     "回复里别写 1/2 这种分数", "回复先给结论"):
            with self.subTest(text):
                self.assertEqual(memory_gate.local_env(text), "")


if __name__ == "__main__":
    unittest.main()
