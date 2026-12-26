"""FEAT-045 (slim) backend tests: unbounded per-project member_ends without RECEIPTS_KEPT truncation & OSError cache retention."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from covey.app import project_lead, web_collect


def _write_receipt(folder: Path, idx: int, *, at: float) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"r{idx:04d}.json"
    path.write_text(
        json.dumps({"id": f"r{idx:04d}", "kind": "thread_end", "at": at, "text": f"T{idx} 的任务 #{idx} 完成：ok"}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


class MemberEndsNoTruncationAndCacheTest(unittest.TestCase):
    def test_no_receipts_kept_200_truncation_preserves_seq_stability(self):
        self.assertFalse(hasattr(web_collect, "RECEIPTS_KEPT"))
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            project = {"id": "proj_many_receipts"}
            inbox = project_lead.inbox_dir(state, project["id"])
            for i in range(1, 226):
                _write_receipt(inbox, i, at=1000.0 + i)

            collector = web_collect.Collector(env=None, log=None)
            ends = collector.member_ends(state, project)
            self.assertEqual(len(ends), 225)
            self.assertEqual(ends[0], (1001.0, "T1 做完了"))
            self.assertEqual(ends[-1], (1225.0, "T225 做完了"))

            # Adding receipt #226 must NOT drop #1 (no seq shift).
            _write_receipt(inbox, 226, at=1226.0)
            collector._member_ends_cache.clear()
            ends2 = collector.member_ends(state, project)
            self.assertEqual(len(ends2), 226)
            self.assertEqual(ends2[0], (1001.0, "T1 做完了"))
            self.assertEqual(ends2[-1], (1226.0, "T226 做完了"))

    def test_transient_oserror_retains_cached_member_ends_and_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            project = {"id": "proj_cache_keep"}
            inbox = project_lead.inbox_dir(state, project["id"])
            _write_receipt(inbox, 1, at=2001.0)
            _write_receipt(inbox, 2, at=2002.0)

            collector = web_collect.Collector(env=None, log=None)
            initial = collector.member_ends(state, project)
            self.assertEqual(initial, [(2001.0, "T1 做完了"), (2002.0, "T2 做完了")])

            # 1) Folder stat returns None temporarily -> keep cached entries.
            with mock.patch.object(web_collect, "file_stamp", return_value=None):
                self.assertEqual(collector.member_ends(state, project), initial)

            # 2) Folder glob fails with OSError on stamp change -> keep cached entries without advancing cache stamp.
            _write_receipt(inbox, 3, at=2003.0)
            with mock.patch.object(Path, "glob", side_effect=OSError("nfs stall")):
                self.assertEqual(collector.member_ends(state, project), initial)

            # 3) Single file read fails with OSError -> keep cached entries instead of writing partial seqs.
            real_read_text = Path.read_text

            def flaky_read(self_path, *args, **kwargs):
                if self_path.name == "r0003.json":
                    raise OSError("stale file handle")
                return real_read_text(self_path, *args, **kwargs)

            with mock.patch.object(Path, "read_text", flaky_read):
                self.assertEqual(collector.member_ends(state, project), initial)

            # 4) Once IO recovers, new receipt is picked up immediately.
            recovered = collector.member_ends(state, project)
            self.assertEqual(recovered, [(2001.0, "T1 做完了"), (2002.0, "T2 做完了"), (2003.0, "T3 做完了")])

    def test_member_ends_cache_respects_project_memory_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            collector = web_collect.Collector(env=None, log=None)
            with mock.patch.object(web_collect, "MEMBER_ENDS_KEPT", 3):
                for idx in range(5):
                    pid = f"p{idx}"
                    _write_receipt(project_lead.inbox_dir(state, pid), idx + 1, at=3000.0 + idx)
                    collector.member_ends(state, {"id": pid})
                self.assertEqual(len(collector._member_ends_cache), 3)
                self.assertEqual(list(collector._member_ends_cache.keys()), ["p2", "p3", "p4"])
                self.assertEqual(set(collector.receipts.keys()), {"p2", "p3", "p4"})


if __name__ == "__main__":
    unittest.main()
