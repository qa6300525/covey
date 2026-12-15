"""Tests for scripts/covey_switch_primary.py (bidirectional lossless Mac<->rubrics round-trip & 5 checks)."""
from __future__ import annotations

import http.server
import importlib.util
import json
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SWITCH_PATH = REPO / "scripts" / "covey_switch_primary.py"
TEMPLATE_MAP = REPO / "scripts" / "remote_exec_templates" / "path-map.example.json"


def _load_switch_module():
    spec = importlib.util.spec_from_file_location("covey_switch_primary", SWITCH_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


sw = _load_switch_module()


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class BidirectionalPrimarySwitchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.mac_state = self.root / "mac-state"
        self.rubrics_state = self.root / "rubrics-state"
        self.roundtrip_state = self.root / "mac-roundtrip"
        self.map_path = self.root / "path-map.json"

        _write_json(self.map_path, {
            "version": 1,
            "mac": {
                "data_home": "/Users/user/covey-data",
                "state_dir": "/Users/user/covey-data/harness-cli_demo",
                "home_dir": "/Users/user",
                "node_name": "mac",
            },
            "rubrics": {
                "data_home": "/home/user/covey-data",
                "state_dir": "/home/user/covey-data/harness-cli_demo",
                "home_dir": "/home/user",
                "node_name": "rubrics",
            },
            "path_pairs": [
                {"mac": "/Users/user/Documents/ChatGPT/covey", "rubrics": "/home/user/repos/covey"},
                {"mac": "/Users/user/Documents/analytics", "rubrics": "/home/user/repos/analytics"},
                {"mac": "/Users/user/.agents/skills", "rubrics": "/home/user/.agents/skills"},
                {"mac": "/Users/user/.cache/rlcr", "rubrics": "/home/user/.cache/rlcr"},
            ],
            "preserve_keys": ["remote_root", "source_state"],
        })
        self._seed_realistic_mac_state(self.mac_state)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _seed_realistic_mac_state(self, state: Path) -> None:
        # Core topics (with workdir + untouched history.jsonl)
        _write_json(state / "topics" / "topic-covey" / "topic.json", {
            "topic_id": "topic-covey",
            "workspace_name": "covey",
            "workdir": "/Users/user/Documents/ChatGPT/covey",
            "harness_id": "agy",
            "remote_root": "/Users/user/Documents/keep-this-remote-root",
        })
        _write_text(
            state / "topics" / "topic-covey" / "history.jsonl",
            '{"role":"user","text":"hello from /Users/user/Documents/ChatGPT/covey"}\n',
        )
        _write_text(state / "topics" / "topic-covey" / "incoming_media" / "shot.png", "PNGDATA")
        _write_json(state / "topics" / "topic-covey" / "councils" / "c1.json", {"id": "c1", "messages": ["hi"]})
        _write_text(state / "topics" / "topic-covey" / "handoff" / "transcript-r1.md", "# Transcript\n")
        # Cross-host native session pointers & sidecars (MUST be excluded/purged, never break resume!)
        _write_text(state / "topics" / "topic-covey" / "codex_session_id", "019b-mac-codex-sid\n")
        _write_text(state / "topics" / "topic-covey" / "codex_session_id.revision", "3\n")
        _write_text(state / "topics" / "topic-covey" / "claude_session_id", "mac-claude-sid\n")
        _write_text(state / "topics" / "topic-covey" / "agy_session_id", "mac-agy-sid\n")
        _write_text(state / "topics" / "topic-covey" / "maso_session", "mac-maso-sid\n")
        _write_json(state / "topics" / "topic-covey" / "rewind-next.json", {"checkpoint": "abc"})
        _write_json(state / "topics" / "topic-covey" / "compaction-next.json", {"reason": "manual"})
        _write_json(state / "topics" / "topic-covey" / "handoff" / "rollover.json", {"session_id": "mac-sid"})
        _write_json(state / "native-session-guards" / "g1.json", {"blocked": True})
        _write_json(state / "system-rules-sessions" / "s1.json", {"sent": True})

        _write_json(state / "topics" / "topic-analytics" / "topic.json", {
            "topic_id": "topic-analytics",
            "workspace_name": "analytics",
            "workdir": "/Users/user/Documents/analytics/sub",
            "harness_id": "codex",
        })
        _write_text(state / "topics" / "topic-analytics" / "history.jsonl", '{"role":"user","text":"run"}\n')

        # Conversation cards, diffs, butler asks, collab, subagent records (excluding subagents/runs/)
        _write_json(state / "answer-cards" / "answer-1.json", {"job_key": "j1", "cards": ["c"]})
        _write_json(state / "fold-cards" / "fold-1.json", {"folded": True})
        _write_text(state / "job-diffs" / "j1" / "diff.md", "```diff\n+ok\n```\n")
        _write_json(state / "job-diffs" / "j1" / "diff.json", {"files": 1})
        _write_json(state / "councils" / "top-c1.json", {"id": "top-c1"})
        _write_json(state / "butler-asks" / "ask-1.json", {"ask": "confirm"})
        _write_json(state / "collab" / "col-1.json", {"id": "col-1", "state": "done"})
        _write_json(state / "artifact-drive" / "art-1.json", {"status": "ok"})
        _write_json(state / "subagents" / "sub-1.json", {"thread_id": "sub-1", "name": "reviewer"})
        _write_json(state / "subagents" / "sub-1.turns.json", {"turns": [{"text": "LGTM"}]})
        _write_text(state / "subagents" / "runs" / "scratch.txt", "scratch-must-not-copy")
        _write_json(state / "usage-report" / "latest.json", {"v": 1})
        _write_json(state / "topic-links.json", {"links": []})
        _write_json(state / "project-slash.json", {"cmds": []})
        _write_json(state / "avatars.json", {"items": {}})
        _write_json(state / "assist-state.json", {"ok": True})

        # Projects WITH library attachments (backup.py skips library/, switch MUST include it!)
        _write_json(state / "projects" / "proj-1.json", {
            "id": "proj-1",
            "name": "Migration",
            "workdir": "/Users/user/Documents/ChatGPT/covey",
            "state_path": "/Users/user/covey-data/harness-cli_demo/projects/proj-1/state.json",
        })
        _write_json(state / "projects" / "proj-1" / "library.json", {
            "items": [{"name": "spec.md", "path": "/Users/user/covey-data/harness-cli_demo/projects/proj-1/library/spec.md"}]
        })
        _write_text(state / "projects" / "proj-1" / "library" / "spec.md", "# Spec\nExact attachment bytes.\n")

        # Memory, principles, knowledge (static SHA-256 preserved)
        _write_json(state / "memory" / "global.json", {"items": [{"id": "M1", "text": "Keep lossless"}]})
        _write_json(state / "principles.json", {"general": ["Do not lose state"]})
        _write_json(state / "knowledge" / "k1.json", {"title": "Facts", "body": "Important note"})

        # backup.py omissions: schedules/, scheduled-topics*.json, owner-ledger.json, revisits/, main-thread/
        _write_json(state / "schedules" / "daily.json", {
            "id": "daily",
            "workdir": "/Users/user/Documents/ChatGPT/covey",
            "prompt": "Run python3 /Users/user/.agents/skills/demo/run.py --cache /Users/user/.cache/rlcr/db",
        })
        _write_json(state / "scheduled-topics.json", {
            "rules": [{
                "id": "rlcr-daily",
                "workdir": "/Users/user/Documents/analytics",
                "prompt": "Execute /Users/user/.agents/skills/rlcr-case-review/scripts/draw.py",
            }]
        })
        _write_json(state / "scheduled-topics-state.json", {"rlcr-daily": {"last_run": 1700000000}})
        _write_json(state / "owner-ledger.json", {"waiting": [{"topic": "topic-covey", "path": "/Users/user/covey-data/harness-cli_demo/questions/q1.json"}]})
        _write_json(state / "revisits" / "r1.json", {"topic": "topic-covey", "workdir": "/Users/user/Documents/ChatGPT/covey"})
        _write_json(state / "main-thread" / "req-1.json", {"workdir": "/Users/user/Documents/ChatGPT/covey", "done": True})
        _write_json(state / "main-thread.json", {"harness": "agy", "model": "gemini-4-neon"})
        _write_json(state / "workspace-config.json", {
            "workspaces": {
                "covey": "/Users/user/Documents/ChatGPT/covey",
                "analytics": "/Users/user/Documents/analytics",
            }
        })
        _write_json(state / "repos.json", {
            "repos": [
                {"name": "covey", "path": "/Users/user/Documents/ChatGPT/covey"},
                {"name": "analytics", "path": "/Users/user/Documents/analytics"},
            ]
        })

        # Essential web ledgers + forbidden massive cache / key / repo
        _write_json(state / "web" / "sent.json", {"cursor": 42})
        _write_json(state / "web" / "inbox.json", {"last_op": "op-9"})
        _write_text(state / "web" / "inbox.jsonl", '{"op":"op-9"}\n')
        _write_json(state / "web" / "fetched.json", {"files": ["/Users/user/covey-data/harness-cli_demo/web/f1"]})
        _write_json(state / "web" / "logins.json", {"sessions": []})
        _write_json(state / "web" / "archived.json", {"schema_version": 1, "chats": {}})
        _write_json(state / "web" / "ended.json", {"c1": {"t1": {"job": 1}}})
        _write_json(state / "web" / "images.json", {
            "ids": {"img1": [0, 0, 1]},
            "files": {
                "/Users/user/covey-data/harness-cli_demo/topics/topic-covey/incoming_media/shot.png": [7, 1, "img1"]
            },
        })
        _write_json(state / "web" / "launches" / "op-1.json", {
            "op_id": "op-1",
            "workdir": "/Users/user/Documents/ChatGPT/covey",
        })
        _write_text(state / "web" / "web-openapi.key", "secret-never-copy")
        _write_text(state / "web" / "cache-blob-0001.json", '{"cache":true}')
        _write_text(state / "web" / "repo" / "node_modules" / "pkg" / "index.js", "module.exports = 1;")
        _write_text(state / "topics" / "topic-covey" / "._topic.json", "appledouble")
        _write_text(state / ".DS_Store", "finder")

        # Strictly forbidden runtime/temp/backup/lock entries
        _write_text(state / "tmp" / "huge.bin", "temp")
        _write_text(state / "backups" / "bridge-1.tar.gz", "old-backup")
        _write_text(state / "worktrees" / "wt1" / "a.txt", "wt")
        _write_text(state / "runs" / "job-1" / "meta.json", "{}")
        _write_text(state / ".locks" / "topic.lock", "")
        _write_text(state / "topics" / ".locks" / "t.lock", "")
        _write_text(state / "bridge.pid", "12345")
        _write_text(state / "bridge.log", "log line\n")
        _write_text(state / ".search-fts.sqlite3", "sqlite")
        _write_text(state / "proxy" / "web" / "cookie.json", "{}")
        _write_text(state / "proxy" / "send-as-user" / "token.pem", "secret")

    def test_bijective_path_map_rejects_ambiguous_mappings(self) -> None:
        bad = self.root / "bad-map.json"
        _write_json(bad, {
            "path_pairs": [
                {"mac": "/Users/user/dir-a", "rubrics": "/home/user/same"},
                {"mac": "/Users/user/dir-b", "rubrics": "/home/user/same"},
            ]
        })
        with self.assertRaises(ValueError) as exc:
            sw.load_path_map(bad)
        self.assertIn("双向可逆性", str(exc.exception))

        # Verify repo example path-map is valid and bijective
        example = sw.load_path_map(TEMPLATE_MAP)
        self.assertGreaterEqual(len(example.pairs), 4)

    def test_dry_run_makes_zero_writes(self) -> None:
        pmap = sw.load_path_map(self.map_path)
        report = sw.run_sync(self.mac_state, self.rubrics_state, pmap, "mac-to-rubrics", dry_run=True)
        self.assertTrue(report["dry_run"])
        self.assertFalse(self.rubrics_state.exists())
        self.assertGreater(report["included_count"], 10)
        self.assertGreater(report["rewritable_hits"], 5)

    def test_mac_to_rubrics_to_mac_roundtrip_is_lossless_and_clean(self) -> None:
        pmap = sw.load_path_map(self.map_path)

        # Forward: Mac -> rubrics
        fwd = sw.run_sync(self.mac_state, self.rubrics_state, pmap, "mac-to-rubrics")
        self.assertGreater(fwd["copied_files"], 15)
        self.assertGreater(fwd["rewrite"]["total_replacements"], 10)

        # Verify backup.py omissions + library + conversation/diff/subagent + web ledgers arrived on rubrics
        for must_exist in (
            "schedules/daily.json",
            "scheduled-topics.json",
            "scheduled-topics-state.json",
            "owner-ledger.json",
            "revisits/r1.json",
            "main-thread/req-1.json",
            "projects/proj-1/library/spec.md",
            "topics/topic-covey/history.jsonl",
            "topics/topic-covey/incoming_media/shot.png",
            "topics/topic-covey/councils/c1.json",
            "topics/topic-covey/handoff/transcript-r1.md",
            "answer-cards/answer-1.json",
            "fold-cards/fold-1.json",
            "job-diffs/j1/diff.md",
            "job-diffs/j1/diff.json",
            "councils/top-c1.json",
            "butler-asks/ask-1.json",
            "collab/col-1.json",
            "artifact-drive/art-1.json",
            "subagents/sub-1.json",
            "subagents/sub-1.turns.json",
            "usage-report/latest.json",
            "topic-links.json",
            "project-slash.json",
            "avatars.json",
            "assist-state.json",
            "web/sent.json",
            "web/inbox.json",
            "web/inbox.jsonl",
            "web/fetched.json",
            "web/logins.json",
            "web/archived.json",
            "web/ended.json",
            "web/images.json",
            "web/launches/op-1.json",
        ):
            self.assertTrue((self.rubrics_state / must_exist).is_file(), f"missing {must_exist}")

        # Verify forbidden items + cross-host native session pointers strictly excluded
        for must_not_exist in (
            "tmp",
            "backups",
            "worktrees",
            "runs",
            "subagents/runs",
            ".locks",
            "topics/.locks",
            "bridge.pid",
            "bridge.log",
            ".search-fts.sqlite3",
            "web/web-openapi.key",
            "web/cache-blob-0001.json",
            "web/repo",
            "proxy/web",
            "proxy/send-as-user",
            ".DS_Store",
            "topics/topic-covey/._topic.json",
            "topics/topic-covey/codex_session_id",
            "topics/topic-covey/codex_session_id.revision",
            "topics/topic-covey/claude_session_id",
            "topics/topic-covey/agy_session_id",
            "topics/topic-covey/maso_session",
            "topics/topic-covey/rewind-next.json",
            "topics/topic-covey/compaction-next.json",
            "topics/topic-covey/handoff/rollover.json",
            "native-session-guards",
            "system-rules-sessions",
        ):
            self.assertFalse((self.rubrics_state / must_not_exist).exists(), f"leaked forbidden/session {must_not_exist}")

        # Verify web/images.json dict key path rewrite
        images_rubrics = json.loads((self.rubrics_state / "web" / "images.json").read_text(encoding="utf-8"))
        self.assertIn(
            "/home/user/covey-data/harness-cli_demo/topics/topic-covey/incoming_media/shot.png",
            images_rubrics["files"],
        )

        # Verify forward rewrite accuracy + preserve_keys untouched
        topic_rubrics = json.loads((self.rubrics_state / "topics" / "topic-covey" / "topic.json").read_text(encoding="utf-8"))
        self.assertEqual(topic_rubrics["workdir"], "/home/user/repos/covey")
        self.assertEqual(topic_rubrics["remote_root"], "/Users/user/Documents/keep-this-remote-root")

        sched_rubrics = json.loads((self.rubrics_state / "scheduled-topics.json").read_text(encoding="utf-8"))
        self.assertEqual(sched_rubrics["rules"][0]["workdir"], "/home/user/repos/analytics")
        self.assertIn("/home/user/.agents/skills/rlcr-case-review/scripts/draw.py", sched_rubrics["rules"][0]["prompt"])
        self.assertNotIn("/Users/user/", sched_rubrics["rules"][0]["prompt"])

        # Forward Check 1 & Check 2 pass with zero dirty paths
        v_fwd = sw.run_verify(
            self.mac_state, self.rubrics_state, pmap, "mac-to-rubrics",
            skip_runtime=True, skip_relay=True,
        )
        self.assertTrue(v_fwd["ok"], json.dumps(v_fwd, ensure_ascii=False, indent=2))
        self.assertEqual(v_fwd["checks"]["2_dirty_paths"]["dirty_count"], 0)

        # Reverse: rubrics -> Mac (simulating future cutback to Mac as primary)
        rev = sw.run_sync(self.rubrics_state, self.roundtrip_state, pmap, "rubrics-to-mac")
        self.assertEqual(rev["copied_files"], fwd["copied_files"])

        v_rev = sw.run_verify(
            self.rubrics_state, self.roundtrip_state, pmap, "rubrics-to-mac",
            skip_runtime=True, skip_relay=True,
        )
        self.assertTrue(v_rev["ok"], json.dumps(v_rev, ensure_ascii=False, indent=2))
        self.assertEqual(v_rev["checks"]["2_dirty_paths"]["dirty_count"], 0)

        # Exact lossless equivalence between original Mac state and Mac->rubrics->Mac round-trip!
        orig_rels, _ = sw.collect_sync_files(self.mac_state)
        rt_rels, _ = sw.collect_sync_files(self.roundtrip_state)
        self.assertEqual(orig_rels, rt_rels)
        for rel in orig_rels:
            orig_fp = self.mac_state / rel
            rt_fp = self.roundtrip_state / rel
            if sw.is_rewritable_rel(rel):
                self.assertEqual(
                    json.loads(orig_fp.read_text(encoding="utf-8")),
                    json.loads(rt_fp.read_text(encoding="utf-8")),
                    f"round-trip JSON diverged for {rel}",
                )
            else:
                self.assertEqual(orig_fp.read_bytes(), rt_fp.read_bytes(), f"static bytes diverged for {rel}")

    def test_all_five_verify_checks_end_to_end(self) -> None:
        pmap = sw.load_path_map(self.map_path)
        sw.run_sync(self.mac_state, self.rubrics_state, pmap, "mac-to-rubrics")

        # Mock relay server for Check 4
        relay_state = {"nodes": [{"node": "mac"}, {"node": "win-pc"}]}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                pass

            def do_GET(self) -> None:
                raw = json.dumps({"ok": True, "nodes": relay_state["nodes"]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _ThreadedHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        key_file = self.root / "relay.key"
        key_file.write_text("fake-key", encoding="utf-8")
        lock_root = self.root / "locks"
        cgroup_dir = self.root / "cgroup"
        cgroup_dir.mkdir()
        (cgroup_dir / "memory.usage_in_bytes").write_text(str(2 * 1024**3), encoding="utf-8")
        (cgroup_dir / "memory.limit_in_bytes").write_text(str(32 * 1024**3), encoding="utf-8")
        (cgroup_dir / "memory.oom_control").write_text("oom_kill_disable 0\nunder_oom 0\noom_kill 0\n", encoding="utf-8")

        fake_doctor = self.root / "fake_doctor.py"
        fake_doctor.write_text("import sys; print('DOCTOR_OK'); sys.exit(0)\n", encoding="utf-8")

        try:
            # Check 4 passes when retired node 'rubrics' is absent
            c4_ok = sw.check_4_relay_nodes(
                relay_url=f"http://127.0.0.1:{port}/openapi",
                key_file=key_file,
                retired_node="rubrics",
            )
            self.assertTrue(c4_ok["ok"])
            self.assertFalse(c4_ok["retired_present"])

            # Check 4 fails if retired node 'rubrics' is still present
            relay_state["nodes"].append({"node": "rubrics"})
            c4_bad = sw.check_4_relay_nodes(
                relay_url=f"http://127.0.0.1:{port}/openapi",
                key_file=key_file,
                retired_node="rubrics",
            )
            self.assertFalse(c4_bad["ok"])
            self.assertTrue(c4_bad["retired_present"])

            # Check 5 passes with healthy cgroup & doctor rc=0
            c5_ok = sw.check_5_runtime_and_doctor(
                doctor_cmd=[sys.executable, "-B", str(fake_doctor)],
                cgroup_mem_dir=cgroup_dir,
            )
            self.assertTrue(c5_ok["ok"])
            self.assertEqual(c5_ok["details"]["cgroup"]["oom_kill"], 0)

            # Check 5 fails if oom_kill > 0
            (cgroup_dir / "memory.oom_control").write_text("oom_kill 1\n", encoding="utf-8")
            c5_bad = sw.check_5_runtime_and_doctor(
                doctor_cmd=[sys.executable, "-B", str(fake_doctor)],
                cgroup_mem_dir=cgroup_dir,
            )
            self.assertFalse(c5_bad["ok"])

            # Check 3 lock root probe works cleanly even when optional deps vary
            c3 = sw.check_3_toolchain_and_creds(lock_root=lock_root, codex_bin="nonexistent-codex-bin")
            self.assertEqual(c3["details"]["lock_root"], str(lock_root))
            self.assertIn("未找到 codex CLI", c3["problems"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_dirty_path_check_catches_unrewritten_source_prefix(self) -> None:
        pmap = sw.load_path_map(self.map_path)
        sw.run_sync(self.mac_state, self.rubrics_state, pmap, "mac-to-rubrics")
        # Inject a stray Mac path into an active config
        _write_json(self.rubrics_state / "revisits" / "dirty.json", {"workdir": "/Users/user/Documents/stray"})
        res = sw.check_2_dirty_paths(self.rubrics_state, pmap, "mac-to-rubrics")
        self.assertFalse(res["ok"])
        self.assertEqual(res["dirty_count"], 1)
        self.assertEqual(res["dirty"][0]["file"], "revisits/dirty.json")

    def test_incremental_sync_purges_preexisting_session_pointers_and_clears_fork_sid(self) -> None:
        pmap = sw.load_path_map(self.map_path)
        # Add a forked topic with Mac session_id + history_path
        _write_json(self.mac_state / "topics" / "topic-forked" / "topic.json", {
            "topic_id": "topic-forked",
            "workdir": "/Users/user/Documents/ChatGPT/covey",
            "forked_from": {
                "session_id": "old-mac-fork-sid",
                "history_path": "/Users/user/covey-data/harness-cli_demo/topics/topic-covey/history.jsonl",
            },
        })
        # Pre-seed stale session pointers in target (simulating incremental cutover without --clean-target)
        _write_text(self.rubrics_state / "topics" / "topic-covey" / "codex_session_id", "stale-target-sid\n")
        _write_json(self.rubrics_state / "native-session-guards" / "stale.json", {"blocked": True})

        report = sw.run_sync(self.mac_state, self.rubrics_state, pmap, "mac-to-rubrics", clean_target=False)
        self.assertGreaterEqual(report["cross_host_sessions_cleared"]["removed_files_count"], 1)
        self.assertIn("native-session-guards", report["cross_host_sessions_cleared"]["removed_dirs"])
        self.assertIn("topics/topic-forked/topic.json", report["cross_host_sessions_cleared"]["cleared_fork_sessions"])

        forked = json.loads((self.rubrics_state / "topics" / "topic-forked" / "topic.json").read_text(encoding="utf-8"))
        self.assertEqual(forked["forked_from"]["session_id"], "")
        self.assertEqual(
            forked["forked_from"]["history_path"],
            "/home/user/covey-data/harness-cli_demo/topics/topic-covey/history.jsonl",
        )

        # Verify passes cleanly
        v_ok = sw.check_1_files_and_hashes(self.mac_state, self.rubrics_state)
        self.assertTrue(v_ok["ok"], json.dumps(v_ok, ensure_ascii=False, indent=2))
        self.assertEqual(v_ok["stale_session_pointers_found"], [])

        # Injecting a stale session pointer must fail Check 1
        _write_text(self.rubrics_state / "topics" / "topic-covey" / "agy_session_id", "bad-cross-host-sid\n")
        v_bad = sw.check_1_files_and_hashes(self.mac_state, self.rubrics_state)
        self.assertFalse(v_bad["ok"])
        self.assertIn("topics/topic-covey/agy_session_id", v_bad["stale_session_pointers_found"])


if __name__ == "__main__":
    unittest.main()
