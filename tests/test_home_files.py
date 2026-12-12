"""The home's files as the web page writes them (core/home_files.py, data contract v52): a file changed on disk since the page
opened it is never overwritten, a home Covey made keeps its standard part and its marks whatever the page sends, a taken-over
home's old text is kept before each change and can be put back, CLAUDE.md follows AGENTS.md by the table, 64 KB at most, the
templates of home.json are checked, and a write never needs core/locks.py LOCK. Also core/home.py's versioned begin mark and
``refresh`` of a taken-over home that took the standard part."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from covey.core import home, home_files
from covey.core.home_files import AGENTS, CLAUDE, IGNORE, Conflict, digest


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state, self.home = root / "state", root / "work"
        self.state.mkdir()
        self.home.mkdir()

    def seeded(self) -> Path:
        made = Path(self.tmp.name) / "seeded"
        home.seed_home(made)
        return made

    def sha(self, path) -> str:
        return digest(Path(path).read_bytes()) if Path(path).exists() else ""

    def save(self, where, file=AGENTS, **kwargs):
        kwargs.setdefault("base_sha", self.sha(where / file))
        return home_files.save(self.state, where, file, **kwargs)


class HashTest(Case):
    def test_a_file_changed_on_disk_since_the_page_opened_it_is_never_overwritten(self):
        (self.home / AGENTS).write_text("# 我的规矩\n")
        opened = self.sha(self.home / AGENTS)
        (self.home / AGENTS).write_text("# 终端里改过\n")
        with self.assertRaises(Conflict) as caught:
            home_files.save(self.state, self.home, AGENTS, base_sha=opened, text="# 网页上的\n")
        self.assertEqual((caught.exception.sha, caught.exception.text), (self.sha(self.home / AGENTS), "# 终端里改过\n"))
        self.assertEqual((self.home / AGENTS).read_text(), "# 终端里改过\n")
        self.assertFalse((self.state / home_files.FOLDER).exists())  # No snapshot, no log line.

    def test_a_file_that_is_not_there_is_opened_at_the_empty_hash_and_made_with_a_plain_mode(self):
        done = home_files.save(self.state, self.home, IGNORE, base_sha="", text="*-data/\n")
        self.assertTrue(done["changed"])
        self.assertEqual(done["snapshot"], "")  # Nothing was there to keep.
        self.assertEqual((self.home / IGNORE).stat().st_mode & 0o777, 0o644)
        with self.assertRaises(Conflict):  # Made meanwhile by someone else: the page's '' no longer holds.
            home_files.save(self.state, self.home, IGNORE, base_sha="", text="x\n")

    def test_the_same_text_writes_nothing(self):
        (self.home / AGENTS).write_text("# 一样\n")
        before = (self.home / AGENTS).stat().st_mtime_ns
        done = self.save(self.home, text="# 一样\n")
        self.assertFalse(done["changed"])
        self.assertEqual((self.home / AGENTS).stat().st_mtime_ns, before)
        self.assertEqual(home_files.history(self.state), [])

    def test_the_file_is_replaced_whole_its_mode_kept_and_a_link_written_through(self):
        target = Path(self.tmp.name) / "elsewhere.md"
        target.write_text("# 原来\n")
        target.chmod(0o640)
        (self.home / AGENTS).symlink_to(target)
        self.save(self.home, text="# 新的\n")
        self.assertTrue((self.home / AGENTS).is_symlink())
        self.assertEqual(target.read_text(), "# 新的\n")
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        self.assertEqual(sorted(p.name for p in target.parent.glob(".elsewhere.md.covey-*")), [])  # No temp file left.


class SeededTest(Case):
    def test_the_owners_part_alone_is_sent_and_the_standard_part_stays_with_its_marks(self):
        made = self.seeded()
        own = home_files.own_of((made / AGENTS).read_text())
        self.assertEqual(own, home.OWN)
        done = self.save(made, own=own + "\n- 回复先给结论\n")
        text = (made / AGENTS).read_text()
        self.assertEqual(text, home.RULES + home.OWN + "\n- 回复先给结论\n")
        self.assertIsNotNone(home.rules_span(text))
        self.assertTrue(done["snapshot"])  # The owner's part changed: the old text kept.
        self.assertEqual((made / CLAUDE).read_text(), text)  # A home Covey made: CLAUDE.md the same text.
        self.assertEqual(done["claude"], "same")

    def test_an_old_standard_part_is_brought_up_to_date_on_save_and_what_is_before_the_mark_kept(self):
        made = self.seeded()
        old = "# 前言\n" + home.RULES_BEGIN + "（旧说明） -->\n旧的一条\n" + home.RULES_END + "\n" + home.OWN
        (made / AGENTS).write_text(old)
        self.save(made, own=home.OWN + "- 新的\n")
        self.assertEqual((made / AGENTS).read_text(), "# 前言\n" + home.RULES + home.OWN + "- 新的\n")

    def test_marks_in_the_owners_part_or_a_whole_text_are_refused(self):
        made = self.seeded()
        before = (made / AGENTS).read_text()
        for own in ("\n" + home.RULES_END + "\n", "\n" + home.RULES_BEGIN + " v9 -->\n"):
            with self.assertRaisesRegex(ValueError, "标记"):
                self.save(made, own=own)
        with self.assertRaisesRegex(ValueError, "只改「自己的约定」"):
            self.save(made, text="# 全换掉\n")
        self.assertEqual((made / AGENTS).read_text(), before)

    def test_marks_broken_in_a_terminal_take_the_whole_text_and_not_the_owners_part(self):
        made = self.seeded()
        (made / AGENTS).write_text(home.RULES + home.RULES)  # Two pairs.
        with self.assertRaisesRegex(ValueError, "一对"):
            self.save(made, own="x\n")
        self.save(made, text=home.AGENTS_TEXT)
        self.assertEqual((made / AGENTS).read_text(), home.AGENTS_TEXT)

    def test_only_the_standard_part_moving_keeps_no_snapshot(self):
        made = self.seeded()
        old = home.RULES_BEGIN + "（旧说明） -->\n旧的\n" + home.RULES_END + "\n" + home.OWN
        (made / AGENTS).write_text(old)
        done = self.save(made, own=home.OWN)
        self.assertTrue(done["changed"])
        self.assertEqual(done["snapshot"], "")


class AdoptedTest(Case):
    def test_each_change_keeps_the_old_text_first_and_it_can_be_put_back(self):
        (self.home / AGENTS).write_text("# 第一版\n")
        first = self.save(self.home, text="# 第二版\n", now=1_800_000_000.0)
        self.assertTrue(first["snapshot"])
        kept = home_files.snapshots(self.state, AGENTS)
        self.assertEqual([each["name"] for each in kept], [first["snapshot"]])
        self.assertEqual((self.state / home_files.FOLDER / AGENTS / first["snapshot"]).read_text(), "# 第一版\n")
        back = home_files.restore(self.state, self.home, AGENTS, first["snapshot"], base_sha=self.sha(self.home / AGENTS),
                                  now=1_800_000_060.0)
        self.assertEqual((self.home / AGENTS).read_text(), "# 第一版\n")
        self.assertTrue(back["snapshot"])  # Putting one back is a save too: the second version kept.
        self.assertEqual(len(home_files.snapshots(self.state, AGENTS)), 2)
        rows = home_files.history(self.state)
        self.assertEqual([row["op"] for row in rows], ["restore", "save"])  # Newest first.
        self.assertEqual(rows[0]["from_snapshot"], first["snapshot"])
        self.assertEqual((rows[1]["added"], rows[1]["removed"], rows[1]["by"]), (1, 1, "web"))

    def test_a_restore_checks_the_hash_and_the_name(self):
        (self.home / AGENTS).write_text("# 一\n")
        name = self.save(self.home, text="# 二\n")["snapshot"]
        with self.assertRaises(Conflict):
            home_files.restore(self.state, self.home, AGENTS, name, base_sha="0" * 64)
        for bad in ("../x.md", "20261129-000000-zzzzzzzz.md", ""):
            with self.assertRaisesRegex(ValueError, "没有这一版"):
                home_files.restore(self.state, self.home, AGENTS, bad, base_sha=self.sha(self.home / AGENTS))

    def test_snapshots_keep_thirty_at_most_and_none_older_than_thirty_days(self):
        (self.home / IGNORE).write_text("0\n")
        start = 1_800_000_000.0
        for n in range(1, 34):
            self.save(self.home, IGNORE, text=f"{n}\n", now=start + n)
        kept = home_files.snapshots(self.state, IGNORE)
        self.assertEqual(len(kept), home_files.KEPT)
        folder = self.state / home_files.FOLDER / IGNORE
        old, oldest = kept[5]["name"], kept[-1]["name"]  # One in the middle aged past 30 days; the oldest goes by the count.
        os.utime(folder / old, (start - 31 * 86400,) * 2)
        self.save(self.home, IGNORE, text="last\n", now=start + 100)
        left = {each["name"] for each in home_files.snapshots(self.state, IGNORE)}
        self.assertEqual(len(left), home_files.KEPT - 1)
        self.assertFalse({old, oldest} & left)

    def test_a_taken_over_homes_whole_text_may_take_the_standard_part(self):
        (self.home / AGENTS).write_text("# 我的\n")
        self.save(self.home, text=home.RULES + "\n# 我的\n")
        self.assertIsNotNone(home.rules_span((self.home / AGENTS).read_text()))


class ClaudeTest(Case):
    """DESIGN 3.3's five rows: what saving AGENTS.md does to CLAUDE.md."""

    def test_a_home_covey_made_gets_the_same_text_and_one_that_differed_is_kept_first(self):
        made = self.seeded()
        (made / CLAUDE).write_text(home.AGENTS_TEXT + "- 只在 CLAUDE.md 里的\n")
        done = self.save(made, own=home.OWN + "- 新\n")
        self.assertEqual(done["claude"], "same")
        self.assertEqual((made / CLAUDE).read_text(), (made / AGENTS).read_text())
        self.assertEqual(len(home_files.snapshots(self.state, CLAUDE)), 1)

    def test_a_link_is_left_as_it_is(self):
        (self.home / AGENTS).write_text("# 一\n")
        (self.home / CLAUDE).symlink_to(AGENTS)
        self.assertEqual(self.save(self.home, text="# 二\n")["claude"], "symlink")
        self.assertTrue((self.home / CLAUDE).is_symlink())
        self.assertEqual((self.home / CLAUDE).read_text(), "# 二\n")

    def test_a_taken_over_home_without_one_gets_none(self):
        (self.home / AGENTS).write_text("# 一\n")
        self.assertEqual(self.save(self.home, text="# 二\n")["claude"], "absent")
        self.assertFalse((self.home / CLAUDE).exists())

    def test_a_taken_over_homes_copy_that_was_the_same_follows(self):
        (self.home / AGENTS).write_text("# 一\n")
        (self.home / CLAUDE).write_text("# 一\n")
        self.assertEqual(self.save(self.home, text="# 二\n")["claude"], "same")
        self.assertEqual((self.home / CLAUDE).read_text(), "# 二\n")

    def test_a_taken_over_homes_copy_that_differed_is_not_touched(self):
        (self.home / AGENTS).write_text("# 一\n")
        (self.home / CLAUDE).write_text("# 给 Claude 的另一份\n")
        self.assertEqual(self.save(self.home, text="# 二\n")["claude"], "differs")
        self.assertEqual((self.home / CLAUDE).read_text(), "# 给 Claude 的另一份\n")
        self.assertEqual(home_files.claude_state(self.home), "differs")


class LimitTest(Case):
    def test_over_64_kb_is_refused_and_nothing_written(self):
        (self.home / AGENTS).write_text("# 小\n")
        with self.assertRaisesRegex(ValueError, "64 KB"):
            self.save(self.home, text="字" * (home_files.MAX_BYTES // 3 + 1))
        self.assertEqual((self.home / AGENTS).read_text(), "# 小\n")
        self.save(self.home, text="a" * home_files.MAX_BYTES)  # Exactly the limit is fine.

    def test_what_the_page_may_not_ask(self):
        cases = [(dict(file="CLAUDE.md", text="x"), "只能改"), (dict(file=IGNORE, own="x"), "只收整份"),
                 (dict(file=AGENTS, text="x", own="y"), "中的一个"), (dict(file=AGENTS), "中的一个"),
                 (dict(file=AGENTS, text="a\x00b"), "文字"), (dict(file=AGENTS, text="x", base_sha=None), "base_sha")]
        for kwargs, words in cases:
            with self.subTest(kwargs), self.assertRaisesRegex(ValueError, words):
                file = kwargs.pop("file")
                kwargs.setdefault("base_sha", "")
                home_files.save(self.state, self.home, file, **kwargs)
        with self.assertRaisesRegex(ValueError, "不在了"):
            home_files.save(self.state, self.home / "gone", AGENTS, base_sha="", text="x")

    def test_a_file_that_is_not_utf8_is_never_written_over(self):
        (self.home / AGENTS).write_bytes(b"\xff\xfe old")
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            self.save(self.home, text="new")

    def test_a_save_does_not_need_lock_held_elsewhere(self):
        """The write is outside core/locks.py LOCK (rule 2: no network disk IO under it): with LOCK held by another thread, a
        save still ends."""
        from covey.core.locks import LOCK
        held, release = threading.Event(), threading.Event()

        def hold():
            with LOCK:
                held.set()
                release.wait(10)
        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        held.wait(5)
        try:
            (self.home / AGENTS).write_text("# 一\n")
            done = {}
            worker = threading.Thread(target=lambda: done.setdefault("r", self.save(self.home, text="# 二\n")), daemon=True)
            worker.start()
            worker.join(5)
            self.assertIn("r", done)
        finally:
            release.set()
            holder.join(5)


class TemplateTest(unittest.TestCase):
    def check(self, **payload):
        return home_files.check_config(payload, home.HomeConfig())

    def test_good_templates_and_the_switches(self):
        config = self.check(runs_template="{home}/misc/runs/{date}-{slug}-{topic8}/{run}",
                            sessions_template="{home}/misc/sessions/T{no}", cache_env=True, run_scope="turn")
        self.assertEqual((config.cache_env, config.run_scope), (True, "turn"))
        self.assertEqual(config.sessions_template, "{home}/misc/sessions/T{no}")
        self.assertEqual(self.check(cache_env=False).runs_template, home.HomeConfig().runs_template)  # The rest as it was.

    def test_bad_templates(self):
        cases = {"/abs/{run}": "{home}/ 开头", "{home}/runs/{who}/{run}": "只能用这些变量", "{home}/runs/{no/{run}": "花括号",
                 "{home}/../x/{no}/{run}": "..", "{home}/runs/{no}": "/{run} 结尾", "{home}/runs/{run}/{no}/{run}": "/{run} 结尾",
                 "{home}/runs/{date}/{run}": "{no} 或 {topic8}", "{home}//{no}/{run}": "空的一层", "{home}/{home}/{no}/{run}": "一次",
                 "{home}/runs/{no}\n/{run}": "一行", "": "一行"}
        for value, words in cases.items():
            with self.subTest(value), self.assertRaisesRegex(ValueError, words.replace("{", r"\{").replace("}", r"\}")
                                                             .replace(".", r"\.")):
                self.check(runs_template=value)
        with self.assertRaisesRegex(ValueError, r"不能带 \{run\}"):
            self.check(sessions_template="{home}/s/{no}/{run}")
        for payload, words in ((dict(cache_env="yes"), "cache_env"), (dict(run_scope="hour"), "run_scope"), ({}, "没有要改的项"),
                               (dict(workdir="/x"), "不认识")):
            with self.subTest(payload), self.assertRaisesRegex(ValueError, words):
                self.check(**payload)

    def test_the_defaults_and_a_live_shape_pass(self):
        for template in (home.HomeConfig().runs_template, "{home}/misc-tasks/runs/{date}-{slug}-{topic8}/{run}"):
            home_files.check_template("runs_template", template, True)
        home_files.check_template("sessions_template", home.HomeConfig().sessions_template, False)


class RulesMarkTest(Case):
    def test_the_begin_mark_says_its_version_and_an_old_one_is_still_found_by_its_prefix(self):
        self.assertTrue(home.RULES.startswith(f"{home.RULES_BEGIN} v{home.RULES_VERSION}（"))
        self.assertEqual(home.rules_version(home.AGENTS_TEXT), home.RULES_VERSION)
        old = home.RULES_BEGIN + "（Covey 的标准段：升级时整段换成新版，别在段里改） -->\n# 旧\n" + home.RULES_END + "\n" + home.OWN
        self.assertEqual(home.rules_version(old), 0)
        self.assertEqual(home.sync_rules(old), home.AGENTS_TEXT)  # An older release's part comes up to this one's.
        self.assertIsNone(home.rules_version("# 没有标记\n"))
        # A release before the version reads this one's mark by the same prefix (its sync_rules finds one begin, one end).
        self.assertEqual(sum(line.lstrip().startswith(home.RULES_BEGIN) for line in home.AGENTS_TEXT.splitlines()), 1)
        self.assertEqual(home_files.rules_of(home.AGENTS_TEXT), {"version": home.RULES_VERSION, "intact": True,
                                                                  "latest": home.RULES_VERSION})
        self.assertEqual(home_files.rules_of(home.RULES + home.RULES)["intact"], False)

    def test_refresh_brings_a_taken_over_homes_standard_part_up_to_date_and_leaves_the_rest(self):
        old = "# 我的主目录\n" + home.RULES_BEGIN + " -->\n旧的\n" + home.RULES_END + "\n\n## 我自己的\n- 一条\n"
        (self.home / AGENTS).write_text(old)
        (self.home / AGENTS).chmod(0o664)
        (self.home / CLAUDE).write_text("# 另一份，没有标记\n")
        self.assertEqual(home.refresh(self.home), [AGENTS])
        self.assertEqual((self.home / AGENTS).read_text(), "# 我的主目录\n" + home.RULES + "\n## 我自己的\n- 一条\n")
        self.assertEqual((self.home / AGENTS).stat().st_mode & 0o777, 0o664)
        self.assertEqual((self.home / CLAUDE).read_text(), "# 另一份，没有标记\n")
        self.assertEqual(home.refresh(self.home), [])  # Idempotent.
        self.assertFalse((self.home / home.SEED_MARK).exists())  # Still taken over: nothing else made.
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), [AGENTS, CLAUDE])

    def test_refresh_leaves_a_taken_over_home_without_marks_a_link_and_broken_marks(self):
        texts = {"plain": "# 全是我写的\n", "broken": home.RULES + home.RULES}
        for name, text in texts.items():
            with self.subTest(name):
                (self.home / AGENTS).write_text(text)
                self.assertEqual(home.refresh(self.home), [])
                self.assertEqual((self.home / AGENTS).read_text(), text)
        (self.home / AGENTS).unlink()
        target = Path(self.tmp.name) / "linked.md"
        target.write_text(home.RULES_BEGIN + " -->\n旧\n" + home.RULES_END + "\n")
        (self.home / AGENTS).symlink_to(target)
        self.assertEqual(home.refresh(self.home), [])
        self.assertIn("旧", target.read_text())


class ReaderTest(Case):
    def test_the_home_block_has_metadata_and_never_the_text_of_agents(self):
        made = self.seeded()
        (made / ".skills" / "writer").mkdir(parents=True)
        (made / ".skills" / "writer" / "SKILL.md").write_text("---\nname: writer\ndescription: 写中文技术报告，用证据推进分析，保留作者的风格和语气\n---\n")
        (made / ".skills" / "group" / "inner").mkdir(parents=True)
        (made / ".skills" / "group" / "inner" / "SKILL.md").write_text("---\ndescription: '内层'\n---\n")
        (made / ".skills" / "empty").mkdir()
        reader = home_files.Reader()
        block = home_files.page(self.state, made, reader)
        self.assertEqual(block["kind"], "seeded")
        self.assertEqual(block["agents"]["rules"], {"version": home.RULES_VERSION, "intact": True, "latest": home.RULES_VERSION})
        self.assertEqual(block["agents"]["claude"], "same")
        self.assertEqual(block["agents"]["own_lines"], len(home.OWN.splitlines()))
        self.assertNotIn("text", block["agents"])
        self.assertEqual(block["ignore"]["text"], home.IGNORE_TEXT)
        self.assertEqual(block["skills"], [{"name": "group/inner", "desc": "内层", "depth": 2},
                                           {"name": "writer", "desc": "写中文技术报告，用证据推进分析，保留作者的风格和语气"[:30], "depth": 1}])
        self.assertEqual((block["switch"], block["can"]), (None, {"switch": False, "edit": True}))
        self.assertFalse(block["config"]["configured"])
        self.assertGreater(block["free"]["bytes"], 0)
        self.assertNotIn(str(made / AGENTS), json.dumps(block))  # Paths of files never; the home's own path only.

    def test_reads_again_only_when_a_file_moved(self):
        (self.home / AGENTS).write_text("# 一\n")
        reader = home_files.Reader()
        first = reader.read(self.home / AGENTS)
        self.assertIs(reader.read(self.home / AGENTS), first)
        (self.home / AGENTS).write_text("# 二二\n")
        self.assertEqual(reader.read(self.home / AGENTS).data, "# 二二\n".encode())

    def test_the_free_bytes_move_by_a_percent_not_by_each_file(self):
        self.assertEqual(home_files.rounded(2_345_678_901_234), 2_300_000_000_000)
        self.assertEqual(home_files.rounded(99), 99)
        self.assertEqual(home_files.rounded(-5), 0)

    def test_a_peek_is_the_first_lines_of_the_first_guide(self):
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        (repo / "README.md").write_text("".join(f"第 {n} 行\n" for n in range(100)))
        found = home_files.peek(repo, ("AGENTS.md", "README.md"))
        self.assertEqual((found["file"], found["lines"], len(found["head"].splitlines())), ("README.md", 100, home_files.PEEK_LINES))
        with self.assertRaisesRegex(ValueError, "没有 AGENTS.md"):
            home_files.peek(repo)


if __name__ == "__main__":
    unittest.main()
