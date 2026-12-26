"""A project's memory (core/project_memory.py, docs/projects.md 专项记忆): entries in projects/<id>/memory.json, a delete as a
tombstone, the limits, an older release's entries in the record read and moved on the next write, and writers that
do not overwrite one another."""
from __future__ import annotations

import json
import threading
import unittest
from unittest import mock

from support.records import state_dir

from covey.core import project_memory as memory, projects

CHAT = "oc_owner_dm"
PID = "a1b2c3d4e5f6"
NOW = 1_800_000_000.0
DAY = 86400


class Case(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="迁移账单", project_id=PID, now=NOW))

    def record(self):
        return projects.read_record(self.state, PID)

    def stored(self):
        return json.loads(memory.memory_path(self.state, PID).read_text())["entries"]


class WriteTest(Case):
    def test_an_entry_has_the_fields_and_the_same_text_is_kept_once(self):
        item, new = memory.add(self.state, PID, "  先迁\n2024 年  ", "decision", "owner_answer", now=NOW)
        self.assertTrue(new)
        self.assertEqual({key: item[key] for key in ("text", "kind", "source", "at", "deleted")},
                         {"text": "先迁 2024 年", "kind": "decision", "source": "owner_answer", "at": NOW, "deleted": 0})
        again, new = memory.add(self.state, PID, "先迁 2024 年", "decision", "lead", now=NOW + 1)
        self.assertEqual((new, again["id"]), (False, item["id"]))
        self.assertEqual(len(self.stored()), 1)
        memory.add(self.state, PID, "先迁 2024 年", "fact", "lead", now=NOW + 2)  # Another kind is another entry.
        self.assertEqual(len(self.stored()), 2)

    def test_a_text_is_cut_at_200_a_kind_is_one_of_five_and_nothing_is_nothing(self):
        item, _ = memory.add(self.state, PID, "长" * 300, "practice", now=NOW)
        self.assertEqual((len(item["text"]), item["kind"]), (200, "constraint"))  # practice: the older name.
        self.assertEqual(memory.add(self.state, PID, "x", "nonsense", now=NOW)[0]["kind"], "fact")
        self.assertEqual(memory.kind_of("pitfall"), "constraint")
        with self.assertRaises(ValueError):
            memory.add(self.state, PID, "  ", "fact")

    def test_the_record_is_not_written_by_a_plain_add(self):
        before = self.record()
        memory.add(self.state, PID, "窗口在周六", "fact", now=NOW)
        self.assertEqual(self.record(), before)

    def test_no_record_no_memory(self):
        with self.assertRaises(KeyError):
            memory.add(self.state, "ffffffffffff", "x", "fact")
        self.assertEqual(memory.forget(self.state, "ffffffffffff", NOW), 0)

    def test_the_style_line_is_one_and_changes_the_record_in_the_same_write(self):
        memory.add(self.state, PID, "窗口在周六", "fact", now=NOW)
        memory.set_style(self.state, PID, "汇报风格：report=a", now=NOW + 1, also=lambda r: r.update(style={"report": "a"}))
        memory.set_style(self.state, PID, "汇报风格：report=b", now=NOW + 2, also=lambda r: r.update(style={"report": "b"}))
        rows = memory.live(self.state, self.record())
        self.assertEqual([(row["kind"], row["text"]) for row in rows], [("fact", "窗口在周六"), ("style", "汇报风格：report=b")])
        self.assertEqual(self.record()["style"], {"report": "b"})
        self.assertEqual([row["text"] for row in memory.live(self.state, self.record(), style=False)], ["窗口在周六"])


class DeleteTest(Case):
    def test_a_delete_is_a_tombstone_that_keeps_the_text_for_30_days(self):
        item, _ = memory.add(self.state, PID, "窗口在周六", "fact", now=NOW)
        keep, _ = memory.add(self.state, PID, "只读到周日", "fact", now=NOW + 1)
        self.assertTrue(memory.delete(self.state, PID, item["id"], now=NOW + 10))
        self.assertFalse(memory.delete(self.state, PID, item["id"], now=NOW + 11))
        self.assertFalse(memory.delete(self.state, PID, "nope", now=NOW + 11))
        self.assertEqual([row["id"] for row in memory.live(self.state, self.record())], [keep["id"]])
        struck = memory.tombstones(self.state, self.record(), now=NOW + 20 * DAY)
        self.assertEqual([(row["text"], row["deleted"]) for row in struck], [("窗口在周六", NOW + 10)])
        self.assertEqual(memory.tombstones(self.state, self.record(), now=NOW + 41 * DAY), [])
        self.assertTrue(any(row["text"] == "窗口在周六" and row["deleted"] for row in self.stored()))

    def test_a_tombstone_past_30_days_goes_at_the_next_write(self):
        item, _ = memory.add(self.state, PID, "旧的", "fact", now=NOW)
        memory.delete(self.state, PID, item["id"], now=NOW)
        memory.add(self.state, PID, "新的", "fact", now=NOW + 31 * DAY)
        self.assertEqual([row["text"] for row in self.stored()], ["新的"])

    def test_the_text_of_a_deleted_entry_can_be_noted_again_as_a_new_one(self):
        item, _ = memory.add(self.state, PID, "窗口在周六", "fact", now=NOW)
        memory.delete(self.state, PID, item["id"], now=NOW + 1)
        again, new = memory.add(self.state, PID, "窗口在周六", "fact", now=NOW + 2)
        self.assertEqual((new, again["id"] == item["id"]), (True, False))


class LimitTest(Case):
    def test_past_the_entries_limit_the_oldest_goes_but_the_style_line_stays(self):
        memory.set_style(self.state, PID, "汇报风格：x", now=NOW - 5)
        with mock.patch.object(memory, "MAX_ENTRIES", 40):
            for number in range(45):
                memory.add(self.state, PID, f"条目{number}", "fact", now=NOW + number)
        rows = self.stored()
        self.assertEqual(len([row for row in rows if not row["deleted"]]), 40)  # The style line is one of the 40.
        texts = [row["text"] for row in rows]
        self.assertIn("汇报风格：x", texts)
        self.assertNotIn("条目0", texts)
        self.assertIn("条目44", texts)
        self.assertEqual([row["text"] for row in memory.archived(self.state, PID)], [f"条目{n}" for n in range(6)])  # Kept, not lost.
        self.assertGreaterEqual(memory.MAX_ENTRIES, 120)

    def test_past_the_bytes_limit_the_oldest_goes_first_and_a_tombstone_before_a_live_entry(self):
        gone, _ = memory.add(self.state, PID, "老的", "fact", now=NOW)
        memory.add(self.state, PID, "最老的活条目", "fact", now=NOW - 100)
        memory.delete(self.state, PID, gone["id"], now=NOW + 1)
        with mock.patch.object(memory, "MAX_BYTES", 6 * 1024):
            for number in range(30):
                memory.add(self.state, PID, f"{number:02d}" + "字" * 190, "fact", now=NOW + 10 + number)
        raw = memory.memory_path(self.state, PID).read_text()
        self.assertLessEqual(len(raw.encode()), 6 * 1024)
        texts = [row["text"] for row in self.stored()]
        self.assertNotIn("老的", texts)  # The tombstone went first.
        self.assertNotIn("最老的活条目", texts)
        self.assertTrue(texts[-1].startswith("29"))
        self.assertEqual(memory.archived(self.state, PID)[0]["text"], "最老的活条目")  # A tombstone is not kept, a live entry is.
        self.assertGreaterEqual(memory.MAX_BYTES, 64 * 1024)

    def test_forget_drops_what_is_older_than_the_cut_and_keeps_style_and_untimed(self):
        memory.add(self.state, PID, "很老", "fact", now=NOW - 200 * DAY)
        memory.add(self.state, PID, "不老", "fact", now=NOW - 10 * DAY)
        memory.set_style(self.state, PID, "汇报风格：x", now=NOW - 300 * DAY)
        self.assertEqual(memory.forget(self.state, PID, NOW - 180 * DAY), 1)
        self.assertEqual(sorted(row["text"] for row in self.stored()), ["不老", "汇报风格：x"])


class ReviewLimitTest(Case):
    """s2/review: what is pushed out of a full memory, and a file that cannot be read."""

    def test_the_answers_notes_go_before_what_the_lead_noted(self):
        memory.add(self.state, PID, "只能在周六发布", "constraint", "lead", now=NOW)  # The oldest, and the lead's.
        for number in range(memory.MAX_ENTRIES):
            memory.add(self.state, PID, f"主人答：{number}", "decision", "owner_answer", now=NOW + 1 + number)
        texts = [row["text"] for row in memory.live(self.state, self.record())]
        self.assertLessEqual(len(texts), memory.MAX_ENTRIES)
        self.assertIn("只能在周六发布", texts)
        self.assertNotIn("主人答：0", texts)

    def test_with_no_answers_left_the_oldest_other_entry_goes_and_the_style_stays(self):
        memory.set_style(self.state, PID, "汇报风格：简短", now=NOW - 1)
        for number in range(memory.MAX_ENTRIES + 1):
            memory.add(self.state, PID, f"事实 {number}", "fact", "lead", now=NOW + number)
        texts = [row["text"] for row in memory.live(self.state, self.record())]
        self.assertIn("汇报风格：简短", texts)
        self.assertNotIn("事实 0", texts)

    def test_a_tombstone_still_goes_first(self):
        old, _ = memory.add(self.state, PID, "要删的", "fact", "lead", now=NOW)
        memory.add(self.state, PID, "主人答：甲", "decision", "owner_answer", now=NOW + 1)
        memory.delete(self.state, PID, old["id"], now=NOW + 2)
        with mock.patch.object(memory, "MAX_ENTRIES", 1):
            fitted = memory._fit(memory.entries(self.state, self.record()), NOW + 3)
        self.assertEqual([row["text"] for row in fitted if not row["deleted"]], ["主人答：甲"])

    def test_a_file_that_cannot_be_read_is_not_written_over(self):
        from covey.core.state import Unreadable
        memory.add(self.state, PID, "窗口在周六", "fact", "lead", now=NOW)
        with mock.patch.object(memory, "read_json", side_effect=PermissionError("denied")):
            self.assertEqual(memory.stored(self.state, PID), [])
            with self.assertRaises((PermissionError, Unreadable)):
                memory.add(self.state, PID, "另一条", "fact", "lead", now=NOW + 1)
        self.assertEqual([row["text"] for row in self.stored()], ["窗口在周六"])

    def test_a_file_that_cannot_be_parsed_is_kept_aside_with_a_log_line(self):
        memory.add(self.state, PID, "窗口在周六", "fact", "lead", now=NOW)
        path = memory.memory_path(self.state, PID)
        path.write_text('{"entries": [{"text"')
        with mock.patch("sys.stderr") as err:
            memory.add(self.state, PID, "另一条", "fact", "lead", now=NOW + 1)
        kept = [p for p in path.parent.iterdir() if p.name.startswith("memory.json.bad-")]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(), '{"entries": [{"text"')
        self.assertEqual([row["text"] for row in self.stored()], ["另一条"])
        self.assertTrue(err.write.called)

    def test_a_missing_file_is_just_empty(self):
        self.assertEqual(memory.stored(self.state, PID), [])
        memory.add(self.state, PID, "第一条", "fact", "lead", now=NOW)
        self.assertEqual(len(self.stored()), 1)
        self.assertEqual([p.name for p in memory.memory_path(self.state, PID).parent.iterdir() if ".bad-" in p.name], [])


class LegacyTest(Case):
    def put_legacy(self):
        projects.update(self.state, PID, lambda r: r.update(memory=[
            {"id": "m1", "kind": "pitfall", "text": "旧库时区是 UTC+0", "at": NOW - 5},
            {"id": "m2", "kind": "decision", "text": "先迁 2024 年", "at": NOW - 4}]))

    def test_the_records_entries_are_read_and_merged_with_the_file(self):
        self.put_legacy()
        memory.memory_path(self.state, PID).parent.mkdir(parents=True, exist_ok=True)
        memory.memory_path(self.state, PID).write_text(json.dumps({"entries": [{"id": "f1", "text": "文件里的", "kind": "fact", "at": NOW}]}))
        rows = memory.live(self.state, self.record())
        self.assertEqual([(row["id"], row["kind"]) for row in rows], [("m1", "constraint"), ("m2", "decision"), ("f1", "fact")])

    def test_the_next_write_moves_them_into_the_file_and_the_record_loses_the_field(self):
        self.put_legacy()
        memory.add(self.state, PID, "新的", "fact", now=NOW)
        self.assertNotIn("memory", self.record())
        self.assertEqual([row["id"] for row in self.stored()][:2], ["m1", "m2"])
        self.assertEqual(len(memory.live(self.state, self.record())), 3)

    def test_a_delete_of_an_entry_that_is_only_in_the_record_works_and_moves_the_rest(self):
        self.put_legacy()
        self.assertTrue(memory.delete(self.state, PID, "m1", now=NOW))
        self.assertNotIn("memory", self.record())
        self.assertEqual([row["id"] for row in memory.live(self.state, self.record())], ["m2"])

    def test_a_file_in_the_cards_older_shapes_is_read(self):
        folder = memory.memory_path(self.state, PID).parent
        folder.mkdir(parents=True, exist_ok=True)
        memory.memory_path(self.state, PID).write_text(json.dumps(["窗口在周六", {"id": "x", "text": "只读到周日"}, 7, {"text": ""}]))
        self.assertEqual([row["text"] for row in memory.live(self.state, self.record())], ["窗口在周六", "只读到周日"])
        memory.memory_path(self.state, PID).write_text("not json")
        self.assertEqual(memory.entries(self.state, self.record()), [])

    def test_a_record_with_nothing_wrong_is_not_rewritten_by_a_delete_of_nothing(self):
        before = memory.memory_path(self.state, PID)
        self.assertFalse(memory.delete(self.state, PID, "x"))
        self.assertFalse(before.exists())


class ConcurrencyTest(Case):
    def test_writers_in_threads_lose_none_of_their_entries(self):
        def writer(start):
            for number in range(start, start + 6):
                memory.add(self.state, PID, f"第{number}条", "fact", now=NOW + number)
        threads = [threading.Thread(target=writer, args=(start,)) for start in (0, 10, 20, 30)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(memory.live(self.state, self.record())), 24)


class WaterlineDiagnoseTest(unittest.TestCase):
    """Read-only project memory waterline diagnostics (core/project_memory.py diagnose_waterline)."""

    def setUp(self):
        self.state = state_dir(self)

    def _snapshot_tree(self):
        return sorted(
            (str(p.relative_to(self.state)), p.is_dir(), None if p.is_dir() else p.read_bytes())
            for p in self.state.rglob("*")
        )

    def test_flags_over_waterline_active_and_unarchived_done_or_long_paused_without_writing(self):
        # Active project at exact threshold (50) is NOT flagged; active project at 51 IS flagged.
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="刚好达线", project_id="p00001", now=NOW - DAY))
        for i in range(50):
            memory.add(self.state, "p00001", f"有效条目 {i}", "fact", now=NOW - DAY + i)
        # Tombstone, style line, and retired entry do NOT push it over 50.
        extra, _ = memory.add(self.state, "p00001", "会被删除", "fact", now=NOW - DAY + 100)
        memory.delete(self.state, "p00001", extra["id"], now=NOW - DAY + 101)
        retired, _ = memory.add(self.state, "p00001", "已收进历史", "fact", now=NOW - DAY + 102)
        memory.retire(self.state, "p00001", retired["id"], why="已完成", now=NOW - DAY + 103)
        memory.set_style(self.state, "p00001", "汇报风格：简洁", now=NOW - DAY + 104)

        projects.create(self.state, projects.new_record(chat_id=CHAT, name="超水位活跃专项", project_id="p00002", now=NOW - DAY))
        for i in range(51):
            memory.add(self.state, "p00002", f"活跃条目 {i}", "fact", now=NOW - DAY + i)

        # Done project with active memory -> flagged as needs_archive (reason="done").
        rec_done = projects.new_record(chat_id=CHAT, name="已结项未归档", project_id="p00003", now=NOW - 3 * DAY)
        rec_done["state"] = projects.DONE
        projects.create(self.state, rec_done)
        for i in range(3):
            memory.add(self.state, "p00003", f"遗留条目 {i}", "fact", now=NOW - 3 * DAY + i)

        # Done project whose entries are all retired/deleted -> clean (already archived).
        rec_done_clean = projects.new_record(chat_id=CHAT, name="已结项已清净", project_id="p00004", now=NOW - 10 * DAY)
        rec_done_clean["state"] = projects.DONE
        projects.create(self.state, rec_done_clean)
        gone, _ = memory.add(self.state, "p00004", "历史条目", "fact", now=NOW - 10 * DAY)
        memory.retire(self.state, "p00004", gone["id"], why="已结项", now=NOW - 9 * DAY)

        # Recently paused project (2 days < 7 days) -> NOT flagged.
        rec_recent = projects.new_record(chat_id=CHAT, name="刚暂停专项", project_id="p00005", now=NOW - 2 * DAY)
        rec_recent["state"] = projects.PAUSED
        projects.create(self.state, rec_recent)
        memory.add(self.state, "p00005", "保留中的条目", "fact", now=NOW - 2 * DAY)

        # Long-paused project (9 days >= 7 days) with active memory -> flagged (reason="long_paused").
        rec_paused = projects.new_record(chat_id=CHAT, name="长期暂停专项", project_id="p00006", now=NOW - 9 * DAY)
        rec_paused["state"] = projects.PAUSED
        projects.create(self.state, rec_paused)
        for i in range(4):
            memory.add(self.state, "p00006", f"旧暂停条目 {i}", "fact", now=NOW - 9 * DAY + i)

        # Cancelled project with leftover memory -> ignored.
        rec_cancel = projects.new_record(chat_id=CHAT, name="已取消专项", project_id="p00007", now=NOW - 12 * DAY)
        rec_cancel["state"] = projects.CANCELLED
        projects.create(self.state, rec_cancel)
        memory.add(self.state, "p00007", "取消残留", "fact", now=NOW - 12 * DAY)

        before = self._snapshot_tree()
        report = memory.diagnose_waterline(self.state, now=NOW)
        after = self._snapshot_tree()

        self.assertEqual(before, after, "diagnose_waterline must be strictly read-only")
        self.assertEqual(report["scanned"], 6)
        self.assertEqual(report["thresholds"], {"active_entries": 50, "paused_days": 7.0})
        self.assertEqual(report["over_waterline_count"], 1)
        self.assertEqual(report["needs_archive_count"], 2)
        self.assertEqual(report["flagged_count"], 3)

        over = report["over_waterline"][0]
        self.assertEqual((over["project_id"], over["name"], over["active_entries"], over["limit"]),
                         ("p00002", "超水位活跃专项", 51, 50))
        self.assertGreater(over["bytes"], 0)

        archive = [(row["project_id"], row["reason"], row["active_entries"]) for row in report["needs_archive"]]
        self.assertEqual(archive, [("p00006", "long_paused", 4), ("p00003", "done", 3)])
        self.assertEqual(report["needs_archive"][0]["idle_days"], 9.0)

    def test_effective_count_respects_v2_sidecar_and_decisions_jsonl_read_only(self):
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="混合存储专项", project_id="p00008", now=NOW - DAY))
        keep, _ = memory.add(self.state, "p00008", "仍在生效", "fact", now=NOW - DAY)
        arch, _ = memory.add(self.state, "p00008", "v2 已归档", "fact", now=NOW - DAY + 1)
        mirror, _ = memory.add(self.state, "p00008", "镜像决定", "decision", now=NOW - DAY + 2)
        pdir = projects.folder(self.state) / "p00008"
        (pdir / memory.SIDECAR).write_text(json.dumps({
            "version": 1,
            "entries": {
                arch["id"]: {"status": "archived"},
                mirror["id"]: {"mirror_of": "d1"},
            },
        }), encoding="utf-8")
        (pdir / memory.DECISIONS).write_text(
            "\n".join([
                json.dumps({"op": "add", "id": "d1", "text": "生效决定", "status": "active"}),
                json.dumps({"op": "add", "id": "d2", "text": "办完决定", "status": "active"}),
                json.dumps({"op": "set", "id": "d2", "fields": {"status": "done"}}),
                "{bad json line",
            ]) + "\n",
            encoding="utf-8",
        )
        before = self._snapshot_tree()
        count = memory.effective_count(self.state, projects.read_record(self.state, "p00008"))
        self.assertEqual(count, 2)  # keep + d1; arch, mirror, d2 excluded.
        self.assertEqual(before, self._snapshot_tree())


class ArchiveOnEndTest(Case):
    """Idempotent end-archiving and reopen restore (IMP-018)."""

    def test_archive_on_end_moves_live_entries_keeps_style_tombstones_answers_and_is_idempotent(self):
        rule, _ = memory.add(self.state, PID, "发布前必须跑全量", "constraint", "owner",
                             now=NOW, origin={"message_id": "om_rule", "quote": "发布前必须跑全量"})
        memory.fix(self.state, PID, rule["id"], "scope", applies="仅限生产分支",
                   origin={"message_id": "om_fix"}, now=NOW + 1)
        memory.add(self.state, PID, "敏感脱敏记录", "fact", "lead", now=NOW + 2, redacted=True)
        token = "a" * 16
        memory.note_answers(
            self.state, PID,
            {"token": token, "topic_id": "t1", "job_id": 1, "questions": [{"id": "q1"}], "answers": {"q1": {"answers": ["同意"]}}},
            [{"index": 1, "item": "q1", "text": "主人答：同意上线"}],
            now=NOW + 3,
        )
        deleted, _ = memory.add(self.state, PID, "主人删过的旧规则", "fact", "lead", now=NOW + 4)
        memory.delete(self.state, PID, deleted["id"], now=NOW + 5)
        memory.set_style(self.state, PID, "汇报风格：report=milestones；detail=简", now=NOW + 6)
        projects.update(self.state, PID, lambda r: r.update(
            state=projects.DONE,
            state_reason="交付完成",
            memory=[{"id": "leg1", "kind": "pitfall", "text": "旧版遗留坑位", "at": NOW - 10}],
        ))

        moved = memory.archive_on_end(self.state, PID, reason="project_done", now=NOW + 20)
        self.assertEqual(moved, 4)  # rule, redacted fact, owner_answer, legacy pitfall
        self.assertEqual(memory.effective_count(self.state, self.record()), 0)
        self.assertEqual(memory.diagnose_waterline(self.state, now=NOW + 20)["needs_archive_count"], 0)
        self.assertNotIn("memory", self.record())

        # Style line and tombstone stay in memory.json; answers/<token>.json stays intact.
        self.assertEqual([r["kind"] for r in memory.live(self.state, self.record())], ["style"])
        self.assertEqual([r["id"] for r in memory.tombstones(self.state, self.record(), now=NOW + 20)], [deleted["id"]])
        self.assertEqual(memory.answer_record(self.state, PID, token)["token"], token)

        # Archive keeps full entries, archive_reason and meta.
        arch = memory.archived(self.state, PID)
        self.assertEqual(len(arch), 4)
        self.assertTrue(all(item.get("archive_reason") == "project_done" and item["archived"] == NOW + 20 for item in arch))
        rule_arch = next(item for item in arch if item["id"] == rule["id"])
        self.assertEqual(rule_arch["meta"]["applies"], "仅限生产分支")
        self.assertEqual(rule_arch["meta"]["origin"]["message_id"], "om_rule")
        redacted_arch = next(item for item in arch if item["text"] == "敏感脱敏记录")
        self.assertTrue(redacted_arch.get("redacted"))

        # Idempotent repeat does not write or duplicate archive entries.
        self.assertEqual(memory.archive_on_end(self.state, PID, reason="project_done", now=NOW + 30), 0)
        self.assertEqual(len(memory.archived(self.state, PID)), 4)

    def test_archive_on_end_skips_active_project_and_preserves_memory_on_archive_io_error(self):
        memory.add(self.state, PID, "活跃中的重要约束", "constraint", "owner", now=NOW)
        self.assertEqual(memory.archive_on_end(self.state, PID, reason="project_done", now=NOW + 1), 0)
        self.assertEqual(memory.effective_count(self.state, self.record()), 1)
        self.assertEqual(memory.archive_on_end(self.state, "ffffffffffff", reason="project_done"), 0)

        projects.update(self.state, PID, lambda r: r.update(state=projects.DONE, state_reason="完成"))
        memory.archive_path(self.state, PID).mkdir()
        before = self.stored()
        with self.assertRaises(OSError):
            memory.archive_on_end(self.state, PID, reason="project_done", now=NOW + 2)
        self.assertEqual(self.stored(), before)

    def test_restore_archived_recovers_end_archived_entries_with_meta_and_respects_tombstones(self):
        # Seed a capacity-evicted entry (no archive_reason) so we verify restore_archived leaves it alone by default.
        memory.archive_path(self.state, PID).parent.mkdir(parents=True, exist_ok=True)
        memory.archive_path(self.state, PID).write_text(json.dumps({
            "schema_version": memory.SCHEMA,
            "entries": [{"id": "cap1", "text": "满容淘汰的陈年条", "kind": "fact", "source": "lead", "at": NOW - 50,
                         "deleted": 0, "archived": NOW - 40}],
        }, ensure_ascii=False), encoding="utf-8")

        keep, _ = memory.add(self.state, PID, "只在周六窗口发布", "constraint", "owner",
                             now=NOW, origin={"message_id": "om_sat"})
        memory.fix(self.state, PID, keep["id"], "scope", applies="线上环境", origin={"message_id": "om_s2"}, now=NOW + 1)
        dup, _ = memory.add(self.state, PID, "已由重开后新记替代", "fact", "lead", now=NOW + 2)
        projects.update(self.state, PID, lambda r: r.update(state=projects.DONE, state_reason="结项"))
        self.assertEqual(memory.archive_on_end(self.state, PID, reason="project_done", now=NOW + 5), 2)

        # Simulate reopen + new note with same text as dup.
        projects.update(self.state, PID, lambda r: r.update(state=projects.ACTIVE, state_reason=""))
        memory.add(self.state, PID, "已由重开后新记替代", "fact", "lead", now=NOW + 10)
        restored = memory.restore_archived(self.state, PID, now=NOW + 11)
        self.assertEqual(restored, 1)  # Only `keep` restored; `dup` skipped (already live); `cap1` untouched.
        live = {row["id"]: row for row in memory.entries(self.state, self.record()) if not row["deleted"]}
        self.assertIn(keep["id"], live)
        self.assertEqual(live[keep["id"]]["applies"], "线上环境")
        self.assertEqual(live[keep["id"]]["origin"]["message_id"], "om_sat")
        self.assertNotIn("cap1", live)
        # Archive keeps cap1 and the skipped duplicate; repeating restore is a no-op.
        arch_ids = {row["id"] for row in memory.archived(self.state, PID)}
        self.assertEqual(arch_ids, {"cap1", dup["id"]})
        self.assertEqual(memory.restore_archived(self.state, PID, now=NOW + 12), 0)


class WaterlineBucketTest(unittest.TestCase):
    def test_waterline_bucket_thresholds(self):
        self.assertEqual(memory.LEAD_WATERLINE_LIMIT, 60)
        self.assertEqual(memory.waterline_bucket(0), "")
        self.assertEqual(memory.waterline_bucket(50), "")
        self.assertEqual(memory.waterline_bucket(60), "")
        self.assertEqual(memory.waterline_bucket(61), "60+")
        self.assertEqual(memory.waterline_bucket(79), "60+")
        self.assertEqual(memory.waterline_bucket(80), "80+")
        self.assertEqual(memory.waterline_bucket(99), "80+")
        self.assertEqual(memory.waterline_bucket(100), "100+")
        self.assertEqual(memory.waterline_bucket(114), "100+")


if __name__ == "__main__":
    unittest.main()
