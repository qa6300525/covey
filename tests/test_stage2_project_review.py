"""Stage 2 pure-backend regression tests: workspace acceptance checks, Claude hard read-only flags,
cross-vendor picker, topic-side two-step independent review, cross-project move routing, and startup recovery."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from covey.app import model_council, project_lead, project_loop, project_members
from covey.core import projects, redaction, workspaces
from covey.core.jobs import job_key, upsert_job_record
from covey.core.state import write_json
from covey.core.topics import set_topic_project, topic_file


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr or proc.stdout}")
    return proc.stdout.strip()


def _init_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(path, "add", "app.py")
    _git(path, "commit", "-m", "initial")
    return _git(path, "rev-parse", "HEAD")


def _commit_file(repo: Path, rel: str, content: str, msg: str) -> str:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _seed_project(state: Path, pid: str, *, name: str = "测试专项", lead: str = "lead-1",
                  threads: list[str] | None = None, review: bool = True) -> dict:
    rec = {
        "id": pid,
        "name": name,
        "goal": "完成阶段 2 独立复核验证",
        "chat_id": "oc_test",
        "lead_topic_id": lead,
        "threads": list(threads or []),
        "state": projects.ACTIVE,
        "created_at": time.time() - 60,
        "updated_at": time.time() - 60,
        "review": review,
    }
    pdir = state / "projects"
    pdir.mkdir(parents=True, exist_ok=True)
    write_json(pdir / f"{pid}.json", rec)
    return rec


def _seed_topic(state: Path, tid: str, workdir: Path, *, project_id: str = "",
                harness_id: str = "claude", model: str = "claude-opus-5-6",
                worktree: dict | None = None, title: str = "测试话题") -> None:
    tfile = topic_file(state, tid)
    tfile.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "topic_id": tid,
        "chat_id": "oc_test",
        "title": title,
        "workdir": str(workdir),
        "workspace_name": workdir.name,
        "harness_id": harness_id,
        "model": model,
        "updated_at": time.time(),
    }
    if worktree is not None:
        data["worktree"] = worktree
    write_json(tfile, data)
    if project_id:
        set_topic_project(state, tid, project_id, projects.MEMBER)


def _seed_done_job(state: Path, tid: str, *, job_id: int, commit: str,
                   msg_id: str = "", harness_id: str = "claude", model: str = "claude-opus-5-6",
                   verified: str = "unit tests") -> tuple[str, dict]:
    mid = msg_id or f"om_msg_{job_id}"
    key = job_key(mid, job_id)
    cp_path = state / "checkpoints" / f"{key}.json"
    cp_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(cp_path, {
        "phase": "完成",
        "completed": ["已提交变更"],
        "delivery": {"commit": commit, "verified": verified},
    })
    rec = {
        "key": key,
        "job_id": job_id,
        "message_id": mid,
        "chat_id": "oc_test",
        "topic_id": tid,
        "status": "done",
        "harness_id": harness_id,
        "model": model,
        "checkpoint_path": str(cp_path),
        "updated_at": time.time(),
    }
    upsert_job_record(state, **rec)
    return key, rec


class WorkspaceChecksTests(unittest.TestCase):
    def test_resolve_repo_root_handles_main_subdir_and_linked_worktree(self):
        from covey.core import workspace_checks
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "demo-repo"
            _init_repo(repo)
            sub = repo / "pkg" / "sub"
            sub.mkdir(parents=True)
            wt_dest = root / "wt-linked"
            _git(repo, "worktree", "add", "-b", "feat/wt", str(wt_dest), "HEAD")
            wt_sub = wt_dest / "pkg"
            wt_sub.mkdir(parents=True, exist_ok=True)

            expected = str(repo.resolve())
            self.assertEqual(workspace_checks.resolve_repo_root(repo), expected)
            self.assertEqual(workspace_checks.resolve_repo_root(sub), expected)
            self.assertEqual(workspace_checks.resolve_repo_root(wt_dest), expected)
            self.assertEqual(workspace_checks.resolve_repo_root(wt_sub), expected)
            non_git = root / "plain-dir"
            non_git.mkdir()
            self.assertEqual(workspace_checks.resolve_repo_root(non_git), "")

    def test_match_check_matches_by_git_root_and_workspace_name(self):
        from covey.core import workspace_checks
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "myrepo"
            _init_repo(repo)
            wt_dest = root / "myrepo-wt"
            _git(repo, "worktree", "add", "-b", "feat/x", str(wt_dest), "HEAD")

            write_json(state / "workspace-checks.json", {
                str(repo): {
                    "cmd": "python3 -B scripts/check.py --base {base} --head {head}",
                    "timeout": 900,
                    "trunk": "main",
                    "baseline_aware": True,
                }
            })
            matched = workspace_checks.match_check(state, wt_dest)
            self.assertIsNotNone(matched)
            self.assertEqual(matched["timeout"], 900)
            self.assertEqual(matched["trunk"], "main")
            self.assertTrue(matched["baseline_aware"])

            # Trunk-only entry must not count as a registered acceptance command.
            repo2 = root / "trunk-only"
            _init_repo(repo2)
            write_json(state / "workspace-checks.json", {
                str(repo2): {"trunk": "main"}
            })
            self.assertIsNone(workspace_checks.match_check(state, repo2))
            entry2 = workspace_checks.match_entry(state, repo2)
            self.assertIsNotNone(entry2)
            self.assertEqual(entry2["trunk"], "main")

            # Workspace-name key resolves via workspace-config.json.
            write_json(state / "workspace-config.json", {
                "default": "repo-alias",
                "workspaces": {"repo-alias": {"directory": str(repo)}},
            })
            write_json(state / "workspace-checks.json", {
                "repo-alias": {"cmd": "echo {base} {head}", "timeout": 120}
            })
            by_name = workspace_checks.match_check(state, wt_dest)
            self.assertIsNotNone(by_name)
            self.assertEqual(by_name["timeout"], 120)

    def test_format_command_rejects_injection_and_preserves_shell_braces(self):
        from covey.core import workspace_checks
        cmd = workspace_checks.format_command(
            "awk '{print $1}' && echo {base}..{head}",
            base="abcdef1",
            head="1234567890abcdef",
        )
        self.assertEqual(cmd, "awk '{print $1}' && echo abcdef1..1234567890abcdef")
        with self.assertRaises(ValueError):
            workspace_checks.format_command("echo {base}", base="abc; rm -rf /", head="1234567")
        with self.assertRaises(ValueError):
            workspace_checks.format_command("echo {head}", base="1234567", head="$(whoami)")


class ModelCouncilHardeningTests(unittest.TestCase):
    def test_claude_council_uses_hard_readonly_flags_without_permission_mode(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state"
            state.mkdir()
            captured: list[list[str]] = []

            def fake_run(argv, **kwargs):
                captured.append(list(argv))
                return SimpleNamespace(returncode=0, stdout='{"ok": true}', stderr="")

            env = SimpleNamespace(topics=SimpleNamespace())
            with patch.object(model_council.gateways, "for_model", return_value=None), \
                 patch.object(model_council.model_probe, "_executable", return_value=("/usr/bin/claude", state)), \
                 patch.object(model_council.subprocess, "run", side_effect=fake_run):
                # Default (ordinary council) preserves legacy --permission-mode plan
                ok0, _, _ = model_council.ask_council_model(
                    env, state, "claude", "claude-opus-5-6", "sys", "prompt", workdir=state, timeout=30
                )
                # Independent review explicitly opts into hard_read_only=True
                ok, text, code = model_council.ask_council_model(
                    env, state, "claude", "claude-opus-5-6", "sys", "prompt",
                    workdir=state, timeout=30, hard_read_only=True,
                )

            self.assertTrue(ok0)
            self.assertTrue(ok)
            self.assertEqual(code, "")
            self.assertEqual(text, '{"ok": true}')
            self.assertEqual(len(captured), 2)
            legacy_argv, argv = captured[0], captured[1]
            self.assertIn("--permission-mode", legacy_argv)
            self.assertNotIn("--tools", legacy_argv)
            self.assertNotIn("--permission-mode", argv)
            self.assertNotIn("--allowedTools", argv)
            self.assertIn("--tools", argv)
            self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob")
            self.assertIn("--strict-mcp-config", argv)
            self.assertIn("--mcp-config", argv)
            self.assertEqual(argv[argv.index("--mcp-config") + 1], '{"mcpServers":{}}')
            self.assertIn("--settings", argv)
            self.assertEqual(argv[argv.index("--settings") + 1], '{"disableAllHooks":true}')
            self.assertIn("--setting-sources", argv)
            self.assertEqual(argv[argv.index("--setting-sources") + 1], "user")

    def test_pick_healthy_models_excludes_vendor_family_and_supports_strict_mode(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            catalog = {
                "claude:claude-opus-5-6": {"harness": "claude", "model": "claude-opus-5-6"},
                "claude:claude-sonnet-5": {"harness": "claude", "model": "claude-sonnet-5"},
                "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"},
                "agy:gemini-4-neon": {"harness": "agy", "model": "gemini-4-neon"},
            }
            with patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)):
                picked = model_council.pick_healthy_models(
                    state, catalog, exclude_key="claude:claude-opus-5-6",
                    exclude_families={"anthropic"}, strict_family=True, max_count=1,
                )
                self.assertEqual(picked, ["codex:gpt-6.3-astra"])

                # Only claude models exist -> strict_family=True returns [], strict_family=False degrades cleanly.
                claude_only = {k: v for k, v in catalog.items() if k.startswith("claude:")}
                strict_empty = model_council.pick_healthy_models(
                    state, claude_only, exclude_key="claude:claude-opus-5-6",
                    exclude_families={"anthropic"}, strict_family=True, max_count=1,
                )
                self.assertEqual(strict_empty, [])
                degraded = model_council.pick_healthy_models(
                    state, claude_only, exclude_key="claude:claude-opus-5-6",
                    exclude_families={"anthropic"}, strict_family=False, max_count=1,
                )
                self.assertEqual(degraded, ["claude:claude-sonnet-5"])



class ProjectReviewPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from covey.app import project_review as _pr
        global project_review
        project_review = _pr

    def tearDown(self):
        with project_review._ENV_LOCK:
            project_review._ATTACHED_ENV = None
            for k in project_review._MODEL_HOOKS:
                project_review._MODEL_HOOKS[k] = None

    def test_execute_review_end_to_end_real_step1_and_step2_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            wt_base = root / "wt-base"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "feature.py", "def add(a, b):\n    return a + b\n", "add feature")
            _seed_project(state, "proj00e2e1", name="端到端专项", lead="lead-e2e", threads=["t-e2e"], review=True)
            _seed_topic(state, "t-e2e", repo, project_id="proj00e2e1", worktree={"base_commit": c0})

            write_json(state / "workspace-checks.json", {
                str(repo): {
                    "cmd": f"{sys.executable} -c \"import feature; assert feature.add(2, 3) == 5; print('E2E_PASS', '{{base}}', '{{head}}')\"",
                    "timeout": 30,
                    "trunk": "main",
                    "baseline_aware": True,
                }
            })

            catalog = {
                "claude:claude-opus-5-6": {"harness": "claude", "model": "claude-opus-5-6"},
                "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"},
            }
            seen_calls: list[tuple[str, str, str]] = []

            def fake_ask(_env, _state, harness, model, _system, prompt, **_kw):
                seen_calls.append((harness, model, prompt))
                return True, json.dumps({
                    "verdict": "pass",
                    "summary": "功能与验收命令均通过",
                    "blockers": [],
                    "to_verify": [],
                    "dropped": [],
                }), ""

            fake_env = SimpleNamespace(topics=SimpleNamespace())
            project_review.attach(
                fake_env,
                ask_model=fake_ask,
                pick_models=model_council.pick_healthy_models,
                model_family=model_council.model_family_of,
                list_catalog=lambda _e: catalog,
            )

            k1, r1 = _seed_done_job(state, "t-e2e", job_id=99, commit=c1)
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                 patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)), \
                 patch.object(workspaces, "worktree_root", return_value=wt_base):
                started = project_review.start_review(state, "proj00e2e1", "t-e2e", k1, r1, env=fake_env, async_run=False)

            self.assertTrue(started.started)
            rec = project_review.read_review(state, "t-e2e", started.review_id)
            self.assertEqual(rec["status"], "done")
            self.assertEqual(rec["receipt"], "sent")
            self.assertEqual(rec["step1"]["exit_code"], 0)
            self.assertFalse(rec["step1"]["dirty_after"])
            self.assertEqual(rec["step2"]["verdict"], "pass")
            self.assertEqual(rec["step2"]["reviewer"], "codex:gpt-6.3-astra")
            self.assertFalse(rec["step2"]["degraded_same_family"])
            self.assertTrue(Path(rec["report_path"]).is_file())
            self.assertEqual(len(seen_calls), 1)
            self.assertEqual(seen_calls[0][0], "codex")
            self.assertIn("E2E_PASS", seen_calls[0][2])
            self.assertIn("def add(a, b):", seen_calls[0][2])
            # Temporary review worktree cleaned up
            self.assertEqual(list(wt_base.iterdir()) if wt_base.exists() else [], [])
            inbox = [x for x in project_lead.inbox_items(state, "proj00e2e1") if x.get("source_job_key") == k1]
            self.assertEqual(len(inbox), 1)
            self.assertLessEqual(len(inbox[0]["text"]), 500)
            self.assertIn("独立复核通过（pass）", inbox[0]["text"])

    def test_compute_commit_range_uses_worktree_base_or_merge_base(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "a.py", "A = 1\n", "feat 1")
            c2 = _commit_file(repo, "b.py", "B = 2\n", "feat 2")

            # Worktree topic prefers topic.json["worktree"]["base_commit"].
            wt_range = project_review.compute_commit_range(
                state, repo, {"worktree": {"base_commit": c0}}, f"{c1} {c2}"
            )
            self.assertEqual(wt_range["base_commit"], c0)
            self.assertEqual(wt_range["base_source"], "worktree.base_commit")
            self.assertEqual(wt_range["head_commits"], [c1, c2])
            self.assertTrue(wt_range["linear"])

            # Direct topic on feature branch uses merge-base against main.
            _git(repo, "checkout", "-b", "feat/direct", c1)
            c3 = _commit_file(repo, "c.py", "C = 3\n", "direct feat")
            direct_range = project_review.compute_commit_range(state, repo, {}, c3)
            self.assertEqual(direct_range["base_commit"], c1)
            self.assertTrue(direct_range["linear"])

            # Non-linear multi-commit (two diverged branches) -> linear=False.
            _git(repo, "checkout", "main")
            nonlin = project_review.compute_commit_range(
                state, repo, {"worktree": {"base_commit": c0}}, f"{c2} {c3}"
            )
            self.assertFalse(nonlin["linear"])
            self.assertEqual(nonlin["head_commits"], [c2, c3])

    def test_collect_sanitized_diff_excludes_sensitive_files_and_flags_truncation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            c0 = _init_repo(repo)
            (repo / ".env").write_text("SECRET_TOKEN=super-secret-value\n", encoding="utf-8")
            (repo / ".env.example").write_text("SECRET_TOKEN=placeholder\n", encoding="utf-8")
            (repo / "private.key").write_text("PRIVATE-KEY-CONTENT\n", encoding="utf-8")
            (repo / "service.py").write_text("X = '" + ("a" * 300) + "'\n", encoding="utf-8")
            _git(repo, "add", ".env", ".env.example", "private.key", "service.py")
            _git(repo, "commit", "-m", "add files")
            c1 = _git(repo, "rev-parse", "HEAD")

            rinfo = {"base_commit": c0, "head_commits": [c1], "linear": True}
            diff_text, truncated, skipped = project_review.collect_sanitized_diff(repo, rinfo, max_chars=20000)
            self.assertFalse(truncated)
            self.assertIn(".env", skipped)
            self.assertIn("private.key", skipped)
            self.assertNotIn(".env.example", skipped)
            self.assertNotIn("super-secret-value", diff_text)
            self.assertNotIn("PRIVATE-KEY-CONTENT", diff_text)
            self.assertIn("service.py", diff_text)
            self.assertIn(".env.example", diff_text)

            # Truncation detection
            _, truncated_small, _ = project_review.collect_sanitized_diff(repo, rinfo, max_chars=80)
            self.assertTrue(truncated_small)

    def test_step1_isolated_worktree_whitelist_env_and_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            wt_base = root / "wt-base"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "app.py", "VALUE = 2\n", "update value")

            check_script = (
                f"{sys.executable} -c "
                "\"import os, pathlib, sys; "
                "assert 'ANTHROPIC_API_KEY' not in os.environ, 'secret leaked'; "
                "assert 'CUSTOM_SECRET_TOKEN' not in os.environ, 'custom secret leaked'; "
                "assert os.environ.get('COVEY_REVIEW_STEP1') == '1'; "
                "assert pathlib.Path.cwd().resolve() != pathlib.Path(sys.argv[1]).resolve(); "
                "print('CHECK_OK', sys.argv[2], sys.argv[3])\" "
                f"'{repo}' {{base}} {{head}}"
            )
            log_path = state / "topics" / "t1" / "reviews" / "rev-ok.step1.log"
            with patch.dict(os.environ, {
                "ANTHROPIC_API_KEY": "sk-ant-fake-secret",
                "CUSTOM_SECRET_TOKEN": "tok-fake-secret",
            }):
                res = project_review.run_step1_check(
                    state,
                    repo,
                    base_commit=c0,
                    head_commit=c1,
                    check_cfg={"cmd": check_script, "timeout": 30, "baseline_aware": True},
                    log_path=log_path,
                    review_id="rev-ok",
                    worktree_base=wt_base,
                )

            self.assertTrue(res["executed"], res.get("error"))
            self.assertEqual(res["exit_code"], 0)
            self.assertFalse(res["timed_out"])
            self.assertFalse(res["dirty_after"])
            self.assertIn("CHECK_OK", res["excerpt"])
            # Temporary review worktree must be removed cleanly after completion.
            self.assertFalse((wt_base / "review-rev-ok").exists())
            wt_list = _git(repo, "worktree", "list", "--porcelain")
            self.assertNotIn("review-rev-ok", wt_list)

    def test_step1_timeout_kills_process_group_and_cleans_temp_worktree(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            wt_base = root / "wt-base"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "app.py", "VALUE = 3\n", "update")
            pid_file = root / "child.pid"

            # Spawn a background child in the same process group so we can prove killpg stops descendants.
            cmd = (
                f"{sys.executable} -c \"import os, time; open('{pid_file}', 'w').write(str(os.getpid())); time.sleep(60)\" & "
                "sleep 60"
            )
            log_path = state / "topics" / "t1" / "reviews" / "rev-to.step1.log"
            res = project_review.run_step1_check(
                state,
                repo,
                base_commit=c0,
                head_commit=c1,
                check_cfg={"cmd": cmd, "timeout": 1, "baseline_aware": False},
                log_path=log_path,
                review_id="rev-to",
                worktree_base=wt_base,
            )

            self.assertTrue(res["timed_out"])
            self.assertFalse((wt_base / "review-rev-to").exists())
            if pid_file.is_file():
                child_pid = int(pid_file.read_text(encoding="utf-8").strip())
                # Give kernel a brief moment to reap SIGKILLed child
                alive = True
                for _ in range(20):
                    try:
                        os.kill(child_pid, 0)
                        time.sleep(0.05)
                    except ProcessLookupError:
                        alive = False
                        break
                self.assertFalse(alive, f"descendant process {child_pid} survived timeout killpg")

    def test_step1_detects_dirty_worktree_and_preserves_preexisting_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            wt_base = root / "wt-base"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "app.py", "VALUE = 4\n", "update")

            # Pre-create conflicting directory with sentinel file: Step 1 must never delete it.
            preexisting = wt_base / "review-rev-dirty"
            preexisting.mkdir(parents=True)
            sentinel = preexisting / "KEEP_ME.txt"
            sentinel.write_text("user data", encoding="utf-8")

            log_path = state / "topics" / "t1" / "reviews" / "rev-dirty.step1.log"
            res = project_review.run_step1_check(
                state,
                repo,
                base_commit=c0,
                head_commit=c1,
                check_cfg={"cmd": "echo dirty >> app.py", "timeout": 30, "baseline_aware": False},
                log_path=log_path,
                review_id="rev-dirty",
                worktree_base=wt_base,
            )

            self.assertTrue(res["executed"])
            self.assertEqual(res["exit_code"], 0)
            self.assertTrue(res["dirty_after"])
            # Pre-existing directory must remain untouched; any newly created suffixed review dir must be cleaned.
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "user data")
            remaining = [p.name for p in wt_base.iterdir()]
            self.assertEqual(remaining, ["review-rev-dirty"])

    def test_verdict_caps_enforce_static_only_truncation_and_baseline_rules(self):
        # 1. Unregistered repo -> pass locked to static_only
        v, reasons = project_review.apply_verdict_caps(
            {"verdict": "pass"}, has_check_cmd=False, linear=True, diff_truncated=False,
            step1={"executed": False, "skipped": True},
        )
        self.assertEqual(v, "static_only")
        self.assertTrue(reasons)

        # 2. Non-linear multi-commit -> pass locked to static_only
        v2, _ = project_review.apply_verdict_caps(
            {"verdict": "pass"}, has_check_cmd=True, linear=False, diff_truncated=False,
            step1={"executed": False, "skipped": True},
        )
        self.assertEqual(v2, "static_only")

        # 3. Truncated diff -> pass forbidden
        v3, _ = project_review.apply_verdict_caps(
            {"verdict": "pass"}, has_check_cmd=True, linear=True, diff_truncated=True,
            step1={"executed": True, "exit_code": 0, "timed_out": False, "dirty_after": False, "baseline_aware": True},
        )
        self.assertEqual(v3, "to_verify")

        # 4. Step 1 failure without baseline comparison -> downgrade blocked/pass to to_verify
        v4, _ = project_review.apply_verdict_caps(
            {"verdict": "blocked"}, has_check_cmd=True, linear=True, diff_truncated=False,
            step1={"executed": True, "exit_code": 1, "timed_out": False, "dirty_after": False, "baseline_aware": False},
        )
        self.assertEqual(v4, "to_verify")

        # 5. Step 1 failure WITH baseline comparison -> blocked stays blocked; optimistic pass becomes blocked
        v5, _ = project_review.apply_verdict_caps(
            {"verdict": "pass"}, has_check_cmd=True, linear=True, diff_truncated=False,
            step1={"executed": True, "exit_code": 1, "timed_out": False, "dirty_after": False, "baseline_aware": True},
        )
        self.assertEqual(v5, "blocked")

    def test_step2_redaction_timeout_bad_json_and_same_family_degrade(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "app.py", "VALUE = 9\n", "change")
            _seed_project(state, "proj000001", threads=["t1"], review=True)
            _seed_topic(state, "t1", repo, project_id="proj000001", worktree={"base_commit": c0})

            # A. Redaction enabled on topic -> unavailable, model never called, receipt still emitted.
            tpath = topic_file(state, "t1")
            tdata = json.loads(tpath.read_text(encoding="utf-8"))
            tdata[redaction.TOPIC_KEY] = True
            write_json(tpath, tdata)
            project_review.attach(
                SimpleNamespace(topics=SimpleNamespace()),
                ask_model=lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not call model")),
                pick_models=model_council.pick_healthy_models,
                model_family=model_council.model_family_of,
                list_catalog=lambda _env: {},
            )
            s2 = project_review.run_step2_review(
                SimpleNamespace(topics=SimpleNamespace()),
                state, "t1", repo,
                project_name="测试专项", project_goal="目标", topic_display="T1",
                author_harness="claude", author_model="claude-opus-5-6",
                delivery={"commit": c1},
                range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                has_check_cmd=False,
                step1={"executed": False, "skipped": True},
                diff_text="diff", diff_truncated=False, skipped_sensitive=[],
            )
            self.assertEqual(s2["verdict"], "unavailable")
            self.assertIn("脱敏", s2["reason"])
            tdata[redaction.TOPIC_KEY] = False
            write_json(tpath, tdata)

            # B. Timeout and malformed JSON -> unavailable; same-family fallback -> degraded_same_family=True
            claude_only_catalog = {
                "claude:claude-opus-5-6": {"harness": "claude", "model": "claude-opus-5-6"},
                "claude:claude-sonnet-5": {"harness": "claude", "model": "claude-sonnet-5"},
            }
            fake_env = SimpleNamespace(topics=SimpleNamespace())
            with patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)):
                # Timeout
                project_review.attach(
                    fake_env,
                    ask_model=lambda *_a, **_kw: (False, "", "timeout"),
                    pick_models=model_council.pick_healthy_models,
                    model_family=model_council.model_family_of,
                    list_catalog=lambda _env: claude_only_catalog,
                )
                s2_to = project_review.run_step2_review(
                    fake_env, state, "t1", repo,
                    project_name="测试专项", project_goal="目标", topic_display="T1",
                    author_harness="claude", author_model="claude-opus-5-6",
                    delivery={"commit": c1},
                    range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                    has_check_cmd=False, step1={"executed": False, "skipped": True},
                    diff_text="diff", diff_truncated=False, skipped_sensitive=[],
                )
                self.assertEqual(s2_to["verdict"], "unavailable")
                self.assertTrue(s2_to["degraded_same_family"])

                # Malformed output
                project_review.attach(ask_model=lambda *_a, **_kw: (True, "not json at all", ""))
                s2_bad = project_review.run_step2_review(
                    fake_env, state, "t1", repo,
                    project_name="测试专项", project_goal="目标", topic_display="T1",
                    author_harness="claude", author_model="claude-opus-5-6",
                    delivery={"commit": c1},
                    range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                    has_check_cmd=False, step1={"executed": False, "skipped": True},
                    diff_text="diff", diff_truncated=False, skipped_sensitive=[],
                )
                self.assertEqual(s2_bad["verdict"], "unavailable")

                # Valid output on unregistered repo -> capped to static_only & flagged degraded_same_family
                good_json = json.dumps({
                    "verdict": "pass",
                    "summary": "代码逻辑清晰",
                    "blockers": [],
                    "to_verify": [],
                    "dropped": [],
                })
                project_review.attach(ask_model=lambda *_a, **_kw: (True, good_json, ""))
                s2_deg = project_review.run_step2_review(
                    fake_env, state, "t1", repo,
                    project_name="测试专项", project_goal="目标", topic_display="T1",
                    author_harness="claude", author_model="claude-opus-5-6",
                    delivery={"commit": c1},
                    range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                    has_check_cmd=False, step1={"executed": False, "skipped": True},
                    diff_text="diff", diff_truncated=False, skipped_sensitive=[],
                )
                self.assertEqual(s2_deg["verdict"], "static_only")
                self.assertTrue(s2_deg["degraded_same_family"])

    def test_default_off_and_after_runner_max_rework_and_resting(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "a.py", "A = 1\n", "c1")
            c2 = _commit_file(repo, "b.py", "B = 2\n", "c2")
            c3 = _commit_file(repo, "c.py", "C = 3\n", "c3")
            _seed_project(state, "proj000001", threads=["t1"], review=True)
            _seed_topic(state, "t1", repo, project_id="proj000001", worktree={"base_commit": c0})

            # 1. Switch OFF (default): after_runner emits ordinary thread_end, zero reviews written.
            k0, _ = _seed_done_job(state, "t1", job_id=10, commit=c1)
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "0"}):
                project_loop.after_runner(lambda _m: None, state, {"topic_id": "t1", "chat_id": "oc_test", "message_id": "om_msg_10", "job_id": 10})
            self.assertEqual(project_review.list_reviews(state, "t1"), [])
            inbox0 = project_lead.inbox_items(state, "proj000001")
            self.assertEqual(len(inbox0), 1)
            self.assertEqual(inbox0[0]["source_job_key"], k0)

            # 2. Switch ON: start_review writes topic-side review, resting() becomes False, no project-side review_held.
            k1, r1 = _seed_done_job(state, "t1", job_id=11, commit=c1)
            k2, r2 = _seed_done_job(state, "t1", job_id=12, commit=c2)
            k3, r3 = _seed_done_job(state, "t1", job_id=13, commit=c3)
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}):
                with patch.object(project_review, "execute_review"):
                    res1 = project_review.start_review(state, "proj000001", "t1", k1, r1, async_run=False)
                self.assertTrue(res1.started)
                prec = projects.read_record(state, "proj000001")
                self.assertNotIn("review_held", prec)
                self.assertFalse(project_loop.resting(state, prec, []))
                self.assertIn("独立复核中", project_members.topic_physical_note(state, "t1"))

                # Complete round 1 & round 2 -> round 3 hits MAX_REWORK=2 cap.
                rev1 = project_review.read_review(state, "t1", res1.review_id)
                rev1["status"] = "done"
                rev1["receipt"] = "sent"
                project_review.save_review(state, "t1", rev1)
                self.assertTrue(project_loop.resting(state, prec, []))

                with patch.object(project_review, "execute_review"):
                    res2 = project_review.start_review(state, "proj000001", "t1", k2, r2, async_run=False)
                self.assertTrue(res2.started)
                rev2 = project_review.read_review(state, "t1", res2.review_id)
                rev2["status"] = "done"
                rev2["receipt"] = "sent"
                project_review.save_review(state, "t1", rev2)

                # Round 3 exceeds MAX_REWORK=2 -> skipped with rework_cap, after_runner emits normal receipt with cap note.
                project_loop.after_runner(lambda _m: None, state, {"topic_id": "t1", "chat_id": "oc_test", "message_id": "om_msg_13", "job_id": 13})
                inbox_after = [x for x in project_lead.inbox_items(state, "proj000001") if x.get("source_job_key") == k3]
                self.assertEqual(len(inbox_after), 1)
                self.assertIn("已达上限", inbox_after[0]["text"])

    def test_mid_review_cross_project_move_and_lead_request_dedupe_and_startup_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "x.py", "X = 1\n", "x")
            tid = "a" * 64
            _seed_project(state, "proja00001", name="旧专项A", lead="lead-A", threads=[tid], review=True)
            _seed_project(state, "projb00001", name="新专项B", lead="lead-B", threads=[], review=True)
            _seed_topic(state, tid, repo, project_id="proja00001", worktree={"base_commit": c0})

            k1, r1 = _seed_done_job(state, tid, job_id=21, commit=c1)
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}):
                with patch.object(project_review, "execute_review"):
                    started = project_review.start_review(state, "proja00001", tid, k1, r1, async_run=False)
                self.assertTrue(started.started)
                rid = started.review_id

                # Move tid from proja00001 to projb00001 while review is still running.
                project_members.move_topic(state, "proja00001", "projb00001", tid, by="owner")

                # Finish review -> receipt MUST go to projb00001 (not proja00001), length <= 500, idempotent on second call.
                rev = project_review.read_review(state, tid, rid)
                rev["status"] = "done"
                rev["step2"] = {
                    "reviewer": "codex:gpt-6.3-astra",
                    "verdict": "blocked",
                    "summary": "发现 1 条阻断",
                    "blockers": [{"title": "空指针风险", "evidence": "x.py:1", "detail": "未判空"}],
                    "to_verify": [],
                    "dropped": [],
                }
                rev["report_path"] = str(project_review.write_review_report(state, tid, rev))
                project_review.save_review(state, tid, rev)

                emitted1 = project_review.emit_review_receipt(state, tid, rid)
                emitted2 = project_review.emit_review_receipt(state, tid, rid)
                self.assertTrue(emitted1)
                self.assertFalse(emitted2)

                inbox_a = [x for x in project_lead.inbox_items(state, "proja00001") if x.get("kind") == "thread_end"]
                inbox_b = [x for x in project_lead.inbox_items(state, "projb00001") if x.get("kind") == "thread_end"]
                self.assertEqual(inbox_a, [])
                self.assertEqual(len(inbox_b), 1)
                self.assertLessEqual(len(inbox_b[0]["text"]), 500)
                self.assertIn("阻断", inbox_b[0]["text"])
                self.assertIn("空指针风险", inbox_b[0]["text"])

                # Lead request dedupe: when has_lead_request is True, mark receipt sent without duplicate thread_end.
                k2, _ = _seed_done_job(state, tid, job_id=22, commit=c1)
                project_lead.add_receipt(
                    state, "projb00001", project_lead.LEAD_REQUEST_KIND, "已直达负责人", thread=tid,
                    receipt_id=project_lead.lead_receipt_id(k2), source_job_key=k2,
                )
                rid2 = "rev-dedupe-22"
                project_review.save_review(state, tid, {
                    "id": rid2, "topic_id": tid, "job_key": k2, "job_id": 22, "round": 2,
                    "status": "done", "receipt": "pending",
                    "step2": {"verdict": "pass", "blockers": [], "summary": "ok"},
                    "created_at": time.time(), "updated_at": time.time(),
                })
                emitted_dup = project_review.emit_review_receipt(state, tid, rid2)
                self.assertFalse(emitted_dup)
                self.assertEqual(project_review.read_review(state, tid, rid2)["receipt"], "sent")

                # Startup recovery via ProjectLoop.tick(): marks running review unavailable & flushes receipt without rerunning.
                k3, _ = _seed_done_job(state, tid, job_id=23, commit=c1)
                rid3 = "rev-crash-23"
                project_review.save_review(state, tid, {
                    "id": rid3, "topic_id": tid, "job_key": k3, "job_id": 23, "round": 3,
                    "status": "running", "receipt": "pending",
                    "step1": {}, "step2": {},
                    "created_at": time.time(), "updated_at": time.time(),
                })
                fake_runtime = SimpleNamespace(log=lambda _m: None)
                fake_env = SimpleNamespace(state_dir=state, topics=SimpleNamespace())
                loop = project_loop.ProjectLoop(fake_runtime, fake_env)
                with patch.object(project_review, "execute_review", side_effect=AssertionError("must not auto-rerun")), \
                     patch.object(loop, "look"):
                    loop.tick()

                recovered = project_review.read_review(state, tid, rid3)
                self.assertEqual(recovered["status"], "done")
                self.assertEqual(recovered["receipt"], "sent")
                self.assertEqual(recovered["step2"]["verdict"], "unavailable")
                inbox_b_after = [x for x in project_lead.inbox_items(state, "projb00001") if x.get("source_job_key") == k3]
                self.assertEqual(len(inbox_b_after), 1)
                self.assertIn("复核不可用", inbox_b_after[0]["text"])


class Stage2T527BlockersRegressionTests(unittest.TestCase):
    """Targeted regression suite proving fixes for T527 blockers B1-B8 plus project_finish gate and bool baseline_aware."""

    def tearDown(self):
        from covey.app import project_review as pr
        with pr._ENV_LOCK:
            pr._ATTACHED_ENV = None
            if hasattr(pr, "_LIVE_REVIEWS"):
                pr._LIVE_REVIEWS.clear()
            for k in pr._MODEL_HOOKS:
                pr._MODEL_HOOKS[k] = None

    def test_b1_switch_off_does_not_touch_old_reviews_and_ordinary_council_keeps_legacy_pick(self):
        from covey.app import project_review as pr
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            _init_repo(repo)
            tid = "b" * 64

            for env_val in (None, "0", "off"):
                state = root / f"state-{env_val or 'unset'}"
                _seed_project(state, "projb10001", threads=[tid], review=True)
                _seed_topic(state, tid, repo, project_id="projb10001")
                pr.save_review(state, tid, {
                    "id": "rev-old-run", "topic_id": tid, "job_key": "jk-1", "job_id": 1, "round": 1,
                    "owner_instance": "old-pid-0", "status": "running", "receipt": "pending",
                    "step1": {}, "step2": {}, "created_at": time.time() - 60, "updated_at": time.time() - 60,
                })
                pr.save_review(state, tid, {
                    "id": "rev-old-pend", "topic_id": tid, "job_key": "jk-2", "job_id": 2, "round": 2,
                    "owner_instance": "old-pid-0", "status": "done", "receipt": "pending",
                    "step1": {}, "step2": {"verdict": "pass", "blockers": []},
                    "created_at": time.time() - 30, "updated_at": time.time() - 30,
                })
                env_patch = {"COVEY_PROJECTS": "1"}
                if env_val is not None:
                    env_patch["COVEY_PROJECT_REVIEW"] = env_val
                else:
                    env_patch["COVEY_PROJECT_REVIEW"] = ""
                with patch.dict(os.environ, env_patch):
                    loop = project_loop.ProjectLoop(SimpleNamespace(log=lambda _m: None),
                                                    SimpleNamespace(state_dir=state, topics=SimpleNamespace()))
                    with patch.object(loop, "look"):
                        loop.tick()
                        loop.tick()
                self.assertEqual(pr.read_review(state, tid, "rev-old-run")["status"], "running")
                self.assertEqual(pr.read_review(state, tid, "rev-old-pend")["receipt"], "pending")
                self.assertEqual(project_lead.inbox_items(state, "projb10001"), [])

            # Ordinary council pick_healthy_models keeps exact legacy order: [host, B, C] picking 2 -> [B, host].
            same_family_cat = {
                "claude:host": {"harness": "claude", "model": "claude-opus-5"},
                "claude:b": {"harness": "claude", "model": "claude-sonnet-5"},
                "claude:c": {"harness": "claude", "model": "claude-haiku-5"},
            }
            with patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)):
                legacy_two = model_council.pick_healthy_models(
                    root, same_family_cat, exclude_key="claude:host", max_count=2
                )
            self.assertEqual(legacy_two, ["claude:b", "claude:host"])

    def test_b2_live_review_not_killed_by_first_tick_and_recovery_isolates_and_report_failure_converges(self):
        import threading
        from covey.app import project_review as pr
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            wt_base = root / "wt-base"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "mod.py", "X = 1\n", "c1")
            tid = "c" * 64
            _seed_project(state, "projb20001", threads=[tid], review=True)
            _seed_topic(state, tid, repo, project_id="projb20001", worktree={"base_commit": c0})

            # 2a. Live review started via after_runner paused mid-Step-2: first tick MUST NOT mark it unavailable.
            entered = threading.Event()
            release = threading.Event()
            ask_calls = [0]
            got_hard_ro = [False]

            def slow_ask(_env, _state, _h, _m, _sys, _prompt, **kw):
                ask_calls[0] += 1
                got_hard_ro[0] = bool(kw.get("hard_read_only"))
                entered.set()
                release.wait(timeout=5)
                return True, json.dumps({
                    "verdict": "blocked",
                    "summary": "发现真实阻断",
                    "blockers": [{"title": "严重漏洞", "evidence": "mod.py:1", "detail": "需要修复"}],
                    "to_verify": [],
                    "dropped": [],
                }), ""

            catalog = {
                "claude:claude-opus-5-6": {"harness": "claude", "model": "claude-opus-5-6"},
                "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"},
            }
            fake_env = SimpleNamespace(state_dir=state, topics=SimpleNamespace())
            pr.attach(
                fake_env,
                ask_model=slow_ask,
                pick_models=model_council.pick_healthy_models,
                model_family=model_council.model_family_of,
                list_catalog=lambda _e: catalog,
            )

            k1, _ = _seed_done_job(state, tid, job_id=31, commit=c1)
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                 patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)), \
                 patch.object(workspaces, "worktree_root", return_value=wt_base):
                project_loop.after_runner(
                    lambda _m: None, state,
                    {"topic_id": tid, "chat_id": "oc_test", "message_id": "om_msg_31", "job_id": 31},
                )
                self.assertTrue(entered.wait(timeout=5), "background review never reached Step 2")
                loop = project_loop.ProjectLoop(SimpleNamespace(log=lambda _m: None), fake_env)
                with patch.object(loop, "look"):
                    loop.tick()
                # Must still be running while model is paused
                revs = pr.list_reviews(state, tid)
                self.assertEqual(len(revs), 1)
                self.assertEqual(revs[0]["status"], "running")
                release.set()
                # Wait for background review thread to finish
                deadline = time.time() + 5
                while time.time() < deadline and pr.read_review(state, tid, revs[0]["id"])["receipt"] != "sent":
                    time.sleep(0.05)

            final_rev = pr.read_review(state, tid, revs[0]["id"])
            self.assertEqual(final_rev["step2"]["verdict"], "blocked")
            self.assertTrue(got_hard_ro[0])
            inbox = [x for x in project_lead.inbox_items(state, "projb20001") if x.get("source_job_key") == k1]
            self.assertEqual(len(inbox), 1)
            self.assertIn("阻断", inbox[0]["text"])
            self.assertEqual(ask_calls[0], 1)

            # 2b. Single-item recovery failure isolation & retry convergence on next tick.
            tid2 = "d" * 64
            _seed_project(state, "projb20002", threads=[tid2], review=True)
            _seed_topic(state, tid2, repo, project_id="projb20002")
            pr.save_review(state, tid2, {
                "id": "rev-a-pend", "topic_id": tid2, "job_key": "jk-a", "job_id": 41, "round": 1,
                "owner_instance": "crashed-1", "status": "done", "receipt": "pending",
                "step1": {}, "step2": {"verdict": "pass", "blockers": []},
                "created_at": time.time() - 20, "updated_at": time.time() - 20,
            })
            pr.save_review(state, tid2, {
                "id": "rev-b-run", "topic_id": tid2, "job_key": "jk-b", "job_id": 42, "round": 2,
                "owner_instance": "crashed-1", "status": "running", "receipt": "pending",
                "step1": {}, "step2": {},
                "created_at": time.time() - 10, "updated_at": time.time() - 10,
            })
            orig_add = project_lead.add_receipt
            failed_once = [False]

            def flaky_add(*args, **kwargs):
                if kwargs.get("receipt_id") == "rev-a-pend" and not failed_once[0]:
                    failed_once[0] = True
                    raise OSError("transient inbox write failure")
                return orig_add(*args, **kwargs)

            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}):
                loop2 = project_loop.ProjectLoop(SimpleNamespace(log=lambda _m: None), fake_env)
                with patch.object(project_lead, "add_receipt", side_effect=flaky_add), \
                     patch.object(loop2, "look"):
                    loop2.tick()
                    # rev-b-run MUST have converged despite rev-a-pend failing on first tick!
                    self.assertEqual(pr.read_review(state, tid2, "rev-b-run")["status"], "done")
                    self.assertEqual(pr.read_review(state, tid2, "rev-b-run")["receipt"], "sent")
                    self.assertFalse(loop2._reviews_recovered)
                    # Second tick retries rev-a-pend and converges cleanly
                    loop2.tick()
                    self.assertEqual(pr.read_review(state, tid2, "rev-a-pend")["receipt"], "sent")
                    self.assertTrue(loop2._reviews_recovered)

            # 2c. Report write OSError must still converge status=done & receipt=sent, then backfill report without rerunning model.
            tid3 = "e" * 64
            _seed_project(state, "projb20003", threads=[tid3], review=True)
            _seed_topic(state, tid3, repo, project_id="projb20003", worktree={"base_commit": c0})
            k3, r3 = _seed_done_job(state, tid3, job_id=51, commit=c1)
            model_calls = [0]

            def quick_ask(*_a, **_kw):
                model_calls[0] += 1
                return True, json.dumps({"verdict": "pass", "summary": "ok", "blockers": [], "to_verify": [], "dropped": []}), ""

            pr.attach(fake_env, ask_model=quick_ask)
            orig_write_report = pr.write_review_report
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                 patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)), \
                 patch.object(pr, "write_review_report", side_effect=OSError("disk readonly")):
                res3 = pr.start_review(state, "projb20003", tid3, k3, r3, env=fake_env, async_run=False)
            rec3 = pr.read_review(state, tid3, res3.review_id)
            self.assertEqual(rec3["status"], "done")
            self.assertEqual(rec3["receipt"], "sent")
            self.assertTrue(rec3.get("report_pending"))
            self.assertEqual(model_calls[0], 1)
            # Writable again: recovery backfills report without rerunning model
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                 patch.object(pr, "write_review_report", side_effect=orig_write_report):
                pr.recover_interrupted_reviews(state)
            rec3_after = pr.read_review(state, tid3, res3.review_id)
            self.assertFalse(rec3_after.get("report_pending"))
            self.assertTrue(Path(rec3_after["report_path"]).is_file())
            self.assertEqual(model_calls[0], 1)

    def test_b3_move_to_review_disabled_project_dedupe_transient_read_and_write_ahead_no_double_delivery(self):
        from covey.app import project_review as pr
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "f.py", "F = 1\n", "f1")
            tid = "f" * 64
            _seed_project(state, "projb30001", name="专项A", lead="lead-a", threads=[tid], review=True)
            _seed_project(state, "projb30002", name="专项B关复核", lead="lead-b", threads=[], review=False)
            _seed_topic(state, tid, repo, project_id="projb30001", worktree={"base_commit": c0})

            k1, r1 = _seed_done_job(state, tid, job_id=61, commit=c1)
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}):
                with patch.object(pr, "execute_review"):
                    started = pr.start_review(state, "projb30001", tid, k1, r1, async_run=False)
                self.assertTrue(started.started)
                # Move topic to B (review=False) while review is running, then replay after_runner for same job.
                project_members.move_topic(state, "projb30001", "projb30002", tid, by="owner")
                project_loop.after_runner(
                    lambda _m: None, state,
                    {"topic_id": tid, "chat_id": "oc_test", "message_id": "om_msg_61", "job_id": 61},
                )
                # B MUST NOT have received an ordinary thread_end while the review is active!
                b_ends = [x for x in project_lead.inbox_items(state, "projb30002") if x.get("kind") == "thread_end"]
                self.assertEqual(b_ends, [])

                # Finish review -> B gets exactly ONE thread_end (the review result)
                rev = pr.read_review(state, tid, started.review_id)
                rev["status"] = "done"
                rev["step2"] = {"verdict": "blocked", "blockers": [{"title": "缺陷", "evidence": "f.py:1", "detail": "d"}], "summary": "s"}
                pr.save_review(state, tid, rev)
                self.assertTrue(pr.emit_review_receipt(state, tid, started.review_id))
                b_ends2 = [x for x in project_lead.inbox_items(state, "projb30002") if x.get("kind") == "thread_end"]
                self.assertEqual(len(b_ends2), 1)
                self.assertIn("阻断", b_ends2[0]["text"])

                # 3b. Transient project read OSError keeps receipt='pending'; retry delivers cleanly.
                k2, _ = _seed_done_job(state, tid, job_id=62, commit=c1)
                pr.save_review(state, tid, {
                    "id": "rev-trans-62", "topic_id": tid, "job_key": k2, "job_id": 62, "round": 2,
                    "status": "done", "receipt": "pending",
                    "step2": {"verdict": "pass", "blockers": [], "summary": "ok"},
                    "created_at": time.time(), "updated_at": time.time(),
                })
                orig_read_json = pr.read_json
                target_proj_path = projects.record_path(state, "projb30002")

                def flaky_read_json(path, *a, **kw):
                    if Path(path) == target_proj_path:
                        raise OSError("temporary nfs hiccup")
                    return orig_read_json(path, *a, **kw)

                with patch.object(pr, "read_json", side_effect=flaky_read_json):
                    self.assertFalse(pr.emit_review_receipt(state, tid, "rev-trans-62"))
                self.assertEqual(pr.read_review(state, tid, "rev-trans-62")["receipt"], "pending")
                # Recover readability -> delivers once
                self.assertTrue(pr.emit_review_receipt(state, tid, "rev-trans-62"))
                self.assertEqual(pr.read_review(state, tid, "rev-trans-62")["receipt"], "sent")

                # 3c. Inbox write succeeds on projb30002, then save_review('sent') fails once, topic moves back to projb30001 -> NO double delivery!
                k3, _ = _seed_done_job(state, tid, job_id=63, commit=c1)
                pr.save_review(state, tid, {
                    "id": "rev-wa-63", "topic_id": tid, "job_key": k3, "job_id": 63, "round": 3,
                    "status": "done", "receipt": "pending",
                    "step2": {"verdict": "pass", "blockers": [], "summary": "ok"},
                    "created_at": time.time(), "updated_at": time.time(),
                })
                orig_save = pr.save_review
                bombed = [False]

                def fail_sent_save(s, t, r):
                    if r.get("id") == "rev-wa-63" and r.get("receipt") == "sent" and not bombed[0]:
                        bombed[0] = True
                        raise OSError("crash before persisting sent")
                    return orig_save(s, t, r)

                with patch.object(pr, "save_review", side_effect=fail_sent_save):
                    with self.assertRaises(OSError):
                        pr.emit_review_receipt(state, tid, "rev-wa-63")
                # Move topic back to projb30001 and run recovery
                project_members.move_topic(state, "projb30002", "projb30001", tid, by="owner")
                pr.recover_interrupted_reviews(state)
                after_wa = pr.read_review(state, tid, "rev-wa-63")
                self.assertEqual(after_wa["receipt"], "sent")
                self.assertEqual(after_wa["receipt_project_id"], "projb30002")
                self.assertEqual(after_wa["receipt_disposition"], "already_in_inbox")
                a_wa = [x for x in project_lead.inbox_items(state, "projb30001") if x.get("source_job_key") == k3]
                b_wa = [x for x in project_lead.inbox_items(state, "projb30002") if x.get("source_job_key") == k3]
                self.assertEqual(len(a_wa), 0)
                self.assertEqual(len(b_wa), 1)

    def test_b4_production_string_workspace_config_no_cwd_leak_and_strict_bool_baseline_aware(self):
        from covey.core import workspace_checks
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo_a = root / "repo-a"
            repo_b = root / "repo-b"
            _init_repo(repo_a)
            _init_repo(repo_b)

            # Production workspaces.load_config writes string paths: {"workspaces": {"repo-a": "/abs/path/repo-a"}}
            workspaces.load_config(state, repo_a)
            write_json(state / "workspace-checks.json", {
                "repo-a": {"cmd": "echo FROM_A {base} {head}", "timeout": 120, "baseline_aware": "false"},
                "unresolved-ws-name": {"cmd": "echo LEAK {base} {head}", "timeout": 60, "baseline_aware": "true"},
            })

            old_cwd = os.getcwd()
            try:
                os.chdir(repo_b)
                matched_a = workspace_checks.match_check(state, repo_a)
                self.assertIsNotNone(matched_a)
                self.assertIn("FROM_A", matched_a["cmd"])
                # String "false" / "true" must NOT be coerced via bool() -> strictly False!
                self.assertIs(matched_a["baseline_aware"], False)
                # repo_b is unregistered and MUST NOT match repo-a or unresolved-ws-name via cwd!
                self.assertIsNone(workspace_checks.match_check(state, repo_b))
            finally:
                os.chdir(old_cwd)

            # JSON boolean True is accepted; integer 1 is rejected as False.
            write_json(state / "workspace-checks.json", {
                str(repo_a): {"cmd": "echo A", "baseline_aware": True},
                str(repo_b): {"cmd": "echo B", "baseline_aware": 1},
            })
            self.assertIs(workspace_checks.match_check(state, repo_a)["baseline_aware"], True)
            self.assertIs(workspace_checks.match_check(state, repo_b)["baseline_aware"], False)

    def test_b5_atomic_sandbox_never_deletes_preexisting_or_raced_directory(self):
        from covey.app import project_review as pr
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            wt_base = root / "wt-base"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "k.py", "K = 1\n", "k1")

            # Pre-create both exact prefix and sibling sentinel dirs
            sibling = wt_base / "review-rev-race"
            sibling.mkdir(parents=True)
            sentinel = sibling / "OTHER_TASK.txt"
            sentinel.write_text("do not delete", encoding="utf-8")

            # Simulate a post-check TOCTOU collision: another task claims the target path right before git runs.
            orig_git = workspaces._git
            raced_target: list[Path] = []

            def racing_git(*args, **kwargs):
                if "worktree" in args and "add" in args:
                    dest_arg = Path(args[args.index("--detach") + 1])
                    # Only collide if dest_arg is directly under wt_base (non-atomic layout)
                    if dest_arg.parent == wt_base:
                        dest_arg.mkdir(parents=True, exist_ok=True)
                        (dest_arg / "STOLEN.txt").write_text("other task data", encoding="utf-8")
                        raced_target.append(dest_arg)
                return orig_git(*args, **kwargs)

            log_path = state / "topics" / "t1" / "reviews" / "rev-race.step1.log"
            with patch.object(workspaces, "_git", side_effect=racing_git):
                res = pr.run_step1_check(
                    state, repo, base_commit=c0, head_commit=c1,
                    check_cfg={"cmd": "echo OK", "timeout": 30, "baseline_aware": True},
                    log_path=log_path, review_id="rev-race", worktree_base=wt_base,
                )

            self.assertEqual(raced_target, [], "checkout path must live inside an atomically allocated private sandbox dir")
            self.assertTrue(res["executed"], res.get("error"))
            self.assertEqual(res["exit_code"], 0)
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sorted(p.name for p in wt_base.iterdir()), ["review-rev-race"])

    def test_b6_chinese_and_spaced_paths_diff_included_and_incomplete_diff_forbids_pass(self):
        from covey.app import project_review as pr
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            c0 = _init_repo(repo)
            # Ensure default quotepath=true (Git's default) so escaped paths would break without -z / quotepath=false
            _git(repo, "config", "core.quotepath", "true")
            c1 = _commit_file(repo, "文档/核心逻辑 含空格.py", "def 计算():\n    return 42\n", "add chinese file")

            r_lin = {"base_commit": c0, "head_commits": [c1], "linear": True}
            diff_lin_basic, trunc_lin_basic, skip_lin_basic = pr.collect_sanitized_diff(repo, r_lin)
            self.assertFalse(trunc_lin_basic)
            self.assertEqual(skip_lin_basic, [])
            self.assertIn("return 42", diff_lin_basic)
            self.assertIn("核心逻辑 含空格.py", diff_lin_basic)

            diff_lin, trunc_lin, skip_lin, inc_lin = pr.collect_sanitized_diff_ex(repo, r_lin)
            self.assertFalse(trunc_lin)
            self.assertFalse(inc_lin)
            self.assertEqual(skip_lin, [])
            self.assertIn("return 42", diff_lin)

            # Non-linear per-commit path must also preserve Chinese/spaced filenames
            r_nonlin = {"base_commit": "", "head_commits": [c1], "linear": False}
            diff_nl, _, _, inc_nl = pr.collect_sanitized_diff_ex(repo, r_nonlin)
            self.assertFalse(inc_nl)
            self.assertIn("return 42", diff_nl)

            # Incomplete diff (safe_files non-empty, extracted body empty) forbids pass
            v, reasons = pr.apply_verdict_caps(
                {"verdict": "pass"},
                has_check_cmd=True, linear=True, diff_truncated=False, diff_incomplete=True,
                step1={"executed": True, "exit_code": 0, "timed_out": False, "dirty_after": False, "baseline_aware": True},
            )
            self.assertEqual(v, "to_verify")
            self.assertTrue(any("不完整" in r for r in reasons))

    def test_b7_redaction_toggled_during_selection_blocks_outbound_model_call(self):
        from covey.app import project_review as pr
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "s.py", "S = 1\n", "s1")
            tid = "1" * 64
            _seed_project(state, "projb70001", threads=[tid], review=True)
            _seed_topic(state, tid, repo, project_id="projb70001", worktree={"base_commit": c0})

            called = [0]
            catalog = {"codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"}}

            def toggle_redaction_during_catalog(_env):
                tpath = topic_file(state, tid)
                data = json.loads(tpath.read_text(encoding="utf-8"))
                data[redaction.TOPIC_KEY] = True
                write_json(tpath, data)
                return catalog

            def must_not_call(*_a, **_kw):
                called[0] += 1
                return True, '{"verdict":"pass"}', ""

            fake_env = SimpleNamespace(topics=SimpleNamespace())
            pr.attach(
                fake_env,
                ask_model=must_not_call,
                pick_models=model_council.pick_healthy_models,
                model_family=model_council.model_family_of,
                list_catalog=toggle_redaction_during_catalog,
            )
            with patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)):
                s2 = pr.run_step2_review(
                    fake_env, state, tid, repo,
                    project_name="脱敏测试", project_goal="目标", topic_display="T1",
                    author_harness="claude", author_model="claude-opus-5-6",
                    delivery={"commit": c1},
                    range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                    has_check_cmd=False, step1={"executed": False, "skipped": True},
                    diff_text="diff", diff_truncated=False, skipped_sensitive=[],
                )
            self.assertEqual(called[0], 0)
            self.assertEqual(s2["verdict"], "unavailable")
            self.assertIn("脱敏", s2["reason"])

    def test_b8_same_ark_model_across_harnesses_is_same_vendor_and_degrade_prefers_different_model(self):
        from covey.app import project_review as pr
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            fake_env = SimpleNamespace(topics=SimpleNamespace())
            ark_and_gpt = {
                "claude:ark/doubao-seed-2.1-pro": {"harness": "claude", "model": "ark/doubao-seed-2.1-pro", "display_name": "Claude · Doubao Seed 2.1 Pro"},
                "codex:ark/doubao-seed-2.1-pro": {"harness": "codex", "model": "ark/doubao-seed-2.1-pro", "display_name": "Codex · Doubao Seed 2.1 Pro"},
                "codex:gpt-6-astra": {"harness": "codex", "model": "gpt-6-astra", "display_name": "GPT-6 Astra"},
            }
            pr.attach(
                fake_env,
                ask_model=lambda *_a, **_kw: (True, "", ""),
                pick_models=model_council.pick_healthy_models,
                model_family=model_council.model_family_of,
                list_catalog=lambda _e: ark_and_gpt,
            )
            with patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)):
                picked, degraded, _ = pr.pick_reviewer(
                    fake_env, state, author_harness="claude", author_model="ark/doubao-seed-2.1-pro"
                )
            self.assertIsNotNone(picked)
            self.assertEqual(picked["key"], "codex:gpt-6-astra")
            self.assertFalse(degraded)

            # Without cross-vendor model: prefer a DIFFERENT underlying model id and mark degraded_same_family=True.
            ark_only = {
                "claude:ark/doubao-seed-2.1-pro": {"harness": "claude", "model": "ark/doubao-seed-2.1-pro"},
                "codex:ark/doubao-seed-2.1-pro": {"harness": "codex", "model": "ark/doubao-seed-2.1-pro"},
                "claude:ark/doubao-seed-2.0-lite": {"harness": "claude", "model": "ark/doubao-seed-2.0-lite"},
            }
            pr.attach(fake_env, list_catalog=lambda _e: ark_only)
            with patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)):
                picked2, degraded2, note2 = pr.pick_reviewer(
                    fake_env, state, author_harness="claude", author_model="ark/doubao-seed-2.1-pro"
                )
            self.assertIsNotNone(picked2)
            self.assertEqual(picked2["key"], "claude:ark/doubao-seed-2.0-lite")
            self.assertTrue(degraded2)
            self.assertIn("doubao", note2)

    def test_project_finish_rejects_while_review_running_or_pending_and_allows_after_settled(self):
        from covey.app import project_review as pr, project_tools
        from covey.core import butler
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            _init_repo(repo)
            lead_tid = projects.lead_topic_id("oc_test", "projfin001")
            mem_tid = "3" * 64
            _seed_project(state, "projfin001", name="收尾门禁专项", lead=lead_tid, threads=[mem_tid], review=True)
            _seed_topic(state, lead_tid, repo)
            set_topic_project(state, lead_tid, "projfin001", projects.LEAD)
            _seed_topic(state, mem_tid, repo, project_id="projfin001")
            lead_key = job_key("om_lead_71", 701)
            upsert_job_record(state, key=lead_key, job_id=701, message_id="om_lead_71",
                              chat_id="oc_test", topic_id=lead_tid, status="running", updated_at=time.time())

            pr.save_review(state, mem_tid, {
                "id": "rev-fin-1", "topic_id": mem_tid, "job_key": "jk-fin", "job_id": 71, "round": 1,
                "status": "running", "receipt": "pending",
                "step1": {}, "step2": {}, "created_at": time.time(), "updated_at": time.time(),
            })
            req = SimpleNamespace(topic_id=lead_tid, chat_id="oc_test", job_key=lead_key, args={"summary": "尝试收尾"})
            env = SimpleNamespace(state_dir=state, runtime=SimpleNamespace(log=lambda _m: None), topics=None)

            prev_state = butler._state
            try:
                butler.configure_state(state)
                with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}):
                    resp_running = project_tools.project_finish(env, req)
                    self.assertFalse(resp_running["ok"])
                    self.assertEqual(resp_running["data"].get("gate"), "review")

                    # Still pending receipt -> still rejected
                    rec = pr.read_review(state, mem_tid, "rev-fin-1")
                    rec["status"] = "done"
                    pr.save_review(state, mem_tid, rec)
                    resp_pending = project_tools.project_finish(env, req)
                    self.assertFalse(resp_pending["ok"])
                    self.assertEqual(resp_pending["data"].get("gate"), "review")

                    # Converged (done + sent) -> project_finish succeeds
                    rec["receipt"] = "sent"
                    pr.save_review(state, mem_tid, rec)
                    resp_ok = project_tools.project_finish(env, req)
                    self.assertTrue(resp_ok["ok"], resp_ok)
                    self.assertEqual(resp_ok["data"].get("state"), projects.DONE)
            finally:
                butler.configure_state(prev_state)

    def test_r2_b2_transient_read_during_recovery_and_execute_commit_and_orphaned_same_instance_and_running_emit_guard(self):
        from covey.app import model_council, project_lead, project_loop, project_review as pr
        from covey.core import state as cstate
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            c0 = _init_repo(repo)
            lead_tid = projects.lead_topic_id("oc_test", "projr2b201")
            mem_tid = "5" * 64
            _seed_project(state, "projr2b201", name="R2B2复测专项", lead=lead_tid, threads=[mem_tid], review=True)
            _seed_topic(state, lead_tid, repo)
            set_topic_project(state, lead_tid, "projr2b201", projects.LEAD)
            _seed_topic(state, mem_tid, repo, project_id="projr2b201", worktree={"base_commit": c0})

            # (1) Startup recovery scan transient OSError must NOT mark _reviews_recovered=True.
            scan_rid = "rev-r2-scan-err"
            pr.save_review(state, mem_tid, {
                "id": scan_rid, "topic_id": mem_tid, "job_key": "jk-r2-scan", "job_id": 81, "round": 1,
                "owner_instance": "other-dead-instance",
                "status": "running", "receipt": "pending",
                "step1": {}, "step2": {}, "created_at": time.time(), "updated_at": time.time(),
            })
            scan_file = pr.review_path(state, mem_tid, scan_rid)
            real_read_json = cstate.read_json
            scan_failed = {"n": 0}

            def flaky_scan_read(path):
                if Path(path) == scan_file and scan_failed["n"] == 0:
                    scan_failed["n"] += 1
                    raise OSError("transient nfs scan blip")
                return real_read_json(path)

            fake_env = SimpleNamespace(state_dir=state, runtime=SimpleNamespace(log=lambda _m: None))
            loop = project_loop.ProjectLoop(SimpleNamespace(log=lambda _m: None), fake_env)
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                    patch.object(loop, "look"):
                with patch.object(cstate, "read_json", side_effect=flaky_scan_read), \
                        patch.object(pr, "read_json", side_effect=flaky_scan_read):
                    loop.tick()
                self.assertFalse(loop._reviews_recovered)
                still_running = pr.read_review(state, mem_tid, scan_rid)
                self.assertEqual(still_running.get("status"), "running")
                self.assertEqual(still_running.get("receipt"), "pending")

                # Next tick succeeds and converges the previously unreadable review.
                loop.tick()
                self.assertTrue(loop._reviews_recovered)
                done_scan = pr.read_review(state, mem_tid, scan_rid)
                self.assertEqual(done_scan.get("status"), "done")
                self.assertEqual(done_scan.get("receipt"), "sent")
                self.assertEqual(done_scan["step2"].get("verdict"), "unavailable")

            # (2) emit_review_receipt refuses status='running', and locked re-read error never emits running/sent.
            lock_rid = "rev-r2-lock-err"
            pr.save_review(state, mem_tid, {
                "id": lock_rid, "topic_id": mem_tid, "job_key": "jk-r2-lock", "job_id": 82, "round": 2,
                "owner_instance": "other-dead-instance",
                "status": "running", "receipt": "pending",
                "step1": {}, "step2": {}, "created_at": time.time(), "updated_at": time.time(),
            })
            lock_file = pr.review_path(state, mem_tid, lock_rid)
            self.assertFalse(pr.emit_review_receipt(state, mem_tid, lock_rid))
            self.assertEqual(pr.read_review(state, mem_tid, lock_rid).get("receipt"), "pending")

            lock_reads = {"n": 0}

            def flaky_lock_read(path):
                if Path(path) == lock_file:
                    lock_reads["n"] += 1
                    if lock_reads["n"] == 2:
                        raise OSError("transient lock read blip")
                return real_read_json(path)

            with patch.dict(os.environ, {"COVEY_PROJECT_REVIEW": "1"}):
                with patch.object(cstate, "read_json", side_effect=flaky_lock_read), \
                        patch.object(pr, "read_json", side_effect=flaky_lock_read):
                    rec_n, all_ok = pr.recover_interrupted_reviews(state, return_status=True)
                self.assertEqual(rec_n, 0)
                self.assertFalse(all_ok)
                after_blip = pr.read_review(state, mem_tid, lock_rid)
                self.assertEqual(after_blip.get("status"), "running")
                self.assertEqual(after_blip.get("receipt"), "pending")
                # Retry converges cleanly
                rec_n2, all_ok2 = pr.recover_interrupted_reviews(state, return_status=True)
                self.assertEqual(rec_n2, 1)
                self.assertTrue(all_ok2)
                after_ok = pr.read_review(state, mem_tid, lock_rid)
                self.assertEqual(after_ok.get("status"), "done")
                self.assertEqual(after_ok.get("receipt"), "sent")

            # (3) execute_review pre-commit locked re-read blip retries and preserves real 'blocked' verdict.
            (repo / "src.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", "src.py")
            _git(repo, "commit", "-m", "feat: add src")
            commit_sha = _git(repo, "rev-parse", "HEAD")
            exec_rid = "rev-r2-exec-blip"
            pr.save_review(state, mem_tid, {
                "id": exec_rid, "topic_id": mem_tid, "job_key": "jk-r2-exec", "job_id": 83, "round": 3,
                "owner_instance": pr.PROCESS_INSTANCE_ID,
                "commit_text": commit_sha, "delivery": {"commit": commit_sha},
                "author_harness": "claude", "author_model": "claude-opus-4-6",
                "status": "running", "receipt": "pending",
                "step1": {}, "step2": {}, "created_at": time.time(), "updated_at": time.time(),
            })
            exec_file = pr.review_path(state, mem_tid, exec_rid)
            exec_reads = {"n": 0}

            def flaky_exec_read(path):
                if Path(path) == exec_file:
                    exec_reads["n"] += 1
                    if exec_reads["n"] == 2:
                        raise OSError("transient commit read blip")
                return real_read_json(path)

            fake_catalog = {
                "codex:gpt-5.3": {"harness": "codex", "model": "gpt-5.3"},
                "claude:opus": {"harness": "claude", "model": "claude-opus-4-6"},
            }
            verdict_json = json.dumps({
                "verdict": "blocked",
                "summary": "发现空指针问题",
                "blockers": [{"title": "空指针", "evidence": "src.py:1", "detail": "需要判空"}],
                "to_verify": [],
                "dropped": [],
            }, ensure_ascii=False)
            model_calls = []

            def fake_ask(*_args, **_kw):
                model_calls.append(1)
                return True, verdict_json, ""

            pr.attach(
                fake_env,
                ask_model=fake_ask,
                pick_models=model_council.pick_healthy_models,
                model_family=model_council.model_family_of,
                list_catalog=lambda _e: fake_catalog,
            )
            with patch.dict(os.environ, {"COVEY_PROJECT_REVIEW": "1"}), \
                    patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)), \
                    patch.object(cstate, "read_json", side_effect=flaky_exec_read), \
                    patch.object(pr, "read_json", side_effect=flaky_exec_read):
                pr.execute_review(state, mem_tid, exec_rid, env=fake_env)
            self.assertEqual(len(model_calls), 1)
            exec_after = pr.read_review(state, mem_tid, exec_rid)
            self.assertEqual(exec_after.get("status"), "done")
            self.assertEqual(exec_after.get("receipt"), "sent")
            self.assertEqual(exec_after["step2"].get("verdict"), "blocked")

            # (4) Same-instance running record NOT in _LIVE_REVIEWS (abnormal thread exit) must be compensated, not stuck.
            orphan_rid = "rev-r2-same-inst-orphan"
            pr.save_review(state, mem_tid, {
                "id": orphan_rid, "topic_id": mem_tid, "job_key": "jk-r2-orphan", "job_id": 84, "round": 4,
                "owner_instance": pr.PROCESS_INSTANCE_ID,
                "status": "running", "receipt": "pending",
                "step1": {}, "step2": {}, "created_at": time.time(), "updated_at": time.time(),
            })
            with patch.dict(os.environ, {"COVEY_PROJECT_REVIEW": "1"}):
                prec = projects.read_record(state, "projr2b201")
                flushed = pr.flush_pending_reviews(state, prec)
            self.assertGreaterEqual(flushed, 1)
            orphan_after = pr.read_review(state, mem_tid, orphan_rid)
            self.assertEqual(orphan_after.get("status"), "done")
            self.assertEqual(orphan_after.get("receipt"), "sent")
            self.assertEqual(orphan_after["step2"].get("verdict"), "unavailable")
            inbox_all = project_lead.inbox_items(state, "projr2b201")
            self.assertEqual(len(inbox_all), 4)

    def test_r2_b3_single_read_topic_owner_and_pre_registration_move_interleave_no_double_receipt(self):
        import threading
        from covey.app import model_council, project_context, project_lead, project_loop, project_members, project_review as pr
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            _init_repo(repo)
            (repo / "mod.py").write_text("v = 1\n", encoding="utf-8")
            _git(repo, "add", "mod.py")
            _git(repo, "commit", "-m", "feat: add mod")
            sha = _git(repo, "rev-parse", "HEAD")

            lead_a = projects.lead_topic_id("oc_test", "projr2a001")
            lead_b = projects.lead_topic_id("oc_test", "projr2b001")
            tid_single = "6" * 64
            tid_race = "7" * 64
            tid_move_only = "8" * 64
            _seed_project(state, "projr2a001", name="专项A", lead=lead_a, threads=[tid_single, tid_race, tid_move_only], review=True)
            _seed_project(state, "projr2b001", name="专项B", lead=lead_b, threads=[], review=False)
            _seed_topic(state, lead_a, repo)
            _seed_topic(state, lead_b, repo)
            set_topic_project(state, lead_a, "projr2a001", projects.LEAD)
            set_topic_project(state, lead_b, "projr2b001", projects.LEAD)
            for tid in (tid_single, tid_race, tid_move_only):
                _seed_topic(state, tid, repo, project_id="projr2a001")

            # (1) Single-read topic ownership: even if projects.topic_project would return None on a second read,
            # emit_review_receipt parses directly from the first read_json(topic.json) and delivers to A.
            sr_rid = "rev-r2-single-read"
            pr.save_review(state, tid_single, {
                "id": sr_rid, "topic_id": tid_single, "job_key": "jk-sr", "job_id": 91, "round": 1,
                "status": "done", "receipt": "pending",
                "step1": {"executed": False, "skipped": True, "reason": ""},
                "step2": {"verdict": "blocked", "summary": "阻断", "blockers": [{"title": "缺陷", "evidence": "mod.py:1"}],
                          "to_verify": [], "dropped": [], "cap_reasons": [], "degraded_same_family": False},
                "created_at": time.time(), "updated_at": time.time(),
            })
            with patch.object(projects, "topic_project", return_value=None):
                emitted = pr.emit_review_receipt(state, tid_single, sr_rid)
            self.assertTrue(emitted)
            after_sr = pr.read_review(state, tid_single, sr_rid)
            self.assertEqual(after_sr.get("receipt"), "sent")
            self.assertEqual(after_sr.get("receipt_project_id"), "projr2a001")
            self.assertEqual(after_sr.get("receipt_disposition"), "delivered")
            self.assertEqual(len(project_lead.inbox_items(state, "projr2a001")), 1)

            # (2) Pre-registration move A(review=True) -> B(review=False) + replay on B: B gets exactly 1 receipt,
            # A gets 0 new receipts, and no review is started.
            cp1 = root / "cp_race.json"
            cp1.write_text(json.dumps({"delivery": {"commit": sha, "verified": "ok"}}, ensure_ascii=False), encoding="utf-8")
            key1 = job_key("om_r2_race_1", 901)
            upsert_job_record(
                state, key=key1, job_id=901, message_id="om_r2_race_1", chat_id="oc_test",
                topic_id=tid_race, status="done", checkpoint_path=str(cp1), updated_at=time.time(),
            )
            entered = threading.Event()
            release = threading.Event()
            orig_collect = project_context.collect_progress

            def blocking_collect(*args, **kwargs):
                if not entered.is_set():
                    entered.set()
                    release.wait(timeout=5)
                return orig_collect(*args, **kwargs)

            job1 = {"topic_id": tid_race, "chat_id": "oc_test", "message_id": "om_r2_race_1", "job_id": 901}
            model_calls = []
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                    patch.object(model_council, "ask_council_model", side_effect=lambda *a, **k: model_calls.append(1)):
                with patch.object(project_context, "collect_progress", side_effect=blocking_collect):
                    t1 = threading.Thread(target=project_loop.after_runner, args=(lambda _m: None, state, job1))
                    t1.start()
                    self.assertTrue(entered.wait(timeout=5))
                    # Move topic A -> B(review=False) and replay after_runner while thread 1 is paused before save_review.
                    project_members.move_topic(state, "projr2a001", "projr2b001", tid_race, by="owner")
                    self.assertEqual(projects.topic_project(state, tid_race).id, "projr2b001")
                    project_loop.after_runner(lambda _m: None, state, job1)
                    release.set()
                    t1.join(timeout=5)
                    self.assertFalse(t1.is_alive())

            inbox_b = [
                it for it in project_lead.inbox_items(state, "projr2b001")
                if it.get("thread") == tid_race and it.get("kind") == "thread_end"
            ]
            inbox_a_race = [
                it for it in project_lead.inbox_items(state, "projr2a001")
                if it.get("thread") == tid_race and it.get("kind") == "thread_end"
            ]
            self.assertEqual(len(inbox_b), 1, f"expected 1 receipt on B, got {inbox_b}")
            self.assertEqual(len(inbox_a_race), 0)
            self.assertEqual(pr.list_reviews(state, tid_race), [])
            self.assertEqual(model_calls, [])

            # (3) Pre-registration move A(review=True) -> B(review=False) WITHOUT replay on B: B still gets 1 plain receipt.
            cp2 = root / "cp_move_only.json"
            cp2.write_text(json.dumps({"delivery": {"commit": sha, "verified": "ok"}}, ensure_ascii=False), encoding="utf-8")
            key2 = job_key("om_r2_move_2", 902)
            upsert_job_record(
                state, key=key2, job_id=902, message_id="om_r2_move_2", chat_id="oc_test",
                topic_id=tid_move_only, status="done", checkpoint_path=str(cp2), updated_at=time.time(),
            )
            entered2 = threading.Event()
            release2 = threading.Event()

            def blocking_collect2(*args, **kwargs):
                if not entered2.is_set():
                    entered2.set()
                    release2.wait(timeout=5)
                return orig_collect(*args, **kwargs)

            job2 = {"topic_id": tid_move_only, "chat_id": "oc_test", "message_id": "om_r2_move_2", "job_id": 902}
            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                    patch.object(project_context, "collect_progress", side_effect=blocking_collect2):
                t2 = threading.Thread(target=project_loop.after_runner, args=(lambda _m: None, state, job2))
                t2.start()
                self.assertTrue(entered2.wait(timeout=5))
                project_members.move_topic(state, "projr2a001", "projr2b001", tid_move_only, by="owner")
                self.assertEqual(projects.topic_project(state, tid_move_only).id, "projr2b001")
                release2.set()
                t2.join(timeout=5)
                self.assertFalse(t2.is_alive())

            inbox_b2 = [
                it for it in project_lead.inbox_items(state, "projr2b001")
                if it.get("thread") == tid_move_only and it.get("kind") == "thread_end"
            ]
            inbox_a2 = [
                it for it in project_lead.inbox_items(state, "projr2a001")
                if it.get("thread") == tid_move_only and it.get("kind") == "thread_end"
            ]
            self.assertEqual(len(inbox_b2), 1, f"expected 1 plain receipt routed to B, got {inbox_b2}")
            self.assertEqual(len(inbox_a2), 0)
            self.assertEqual(pr.list_reviews(state, tid_move_only), [])

    def test_r2_finish_gate_conservatively_blocks_when_review_record_unreadable(self):
        from covey.app import project_review as pr, project_tools
        from covey.core import butler, state as cstate
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            _init_repo(repo)
            lead_tid = projects.lead_topic_id("oc_test", "projr2fin1")
            mem_tid = "9" * 64
            _seed_project(state, "projr2fin1", name="门禁不可读专项", lead=lead_tid, threads=[mem_tid], review=True)
            _seed_topic(state, lead_tid, repo)
            set_topic_project(state, lead_tid, "projr2fin1", projects.LEAD)
            _seed_topic(state, mem_tid, repo, project_id="projr2fin1")
            lead_key = job_key("om_lead_r2_fin", 910)
            upsert_job_record(
                state, key=lead_key, job_id=910, message_id="om_lead_r2_fin",
                chat_id="oc_test", topic_id=lead_tid, status="running", updated_at=time.time(),
            )
            rid = "rev-r2-unreadable"
            pr.save_review(state, mem_tid, {
                "id": rid, "topic_id": mem_tid, "job_key": "jk-r2-fin", "job_id": 911, "round": 1,
                "status": "running", "receipt": "pending",
                "step1": {}, "step2": {}, "created_at": time.time(), "updated_at": time.time(),
            })
            rfile = pr.review_path(state, mem_tid, rid)
            req = SimpleNamespace(topic_id=lead_tid, chat_id="oc_test", job_key=lead_key, args={"summary": "尝试收尾"})
            env = SimpleNamespace(state_dir=state, runtime=SimpleNamespace(log=lambda _m: None), topics=None)
            real_read_json = cstate.read_json

            def fail_review_read(path):
                if Path(path) == rfile:
                    raise OSError("transient review file read failure")
                return real_read_json(path)

            prev_state = butler._state
            try:
                butler.configure_state(state)
                with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}):
                    # (a) OSError reading review file -> conservatively reject project_finish
                    with patch.object(cstate, "read_json", side_effect=fail_review_read), \
                            patch.object(pr, "read_json", side_effect=fail_review_read):
                        resp_io = project_tools.project_finish(env, req)
                    self.assertFalse(resp_io["ok"], resp_io)
                    self.assertEqual(resp_io["data"].get("gate"), "review")
                    self.assertIn("暂不可读", resp_io["text"])
                    self.assertEqual(projects.read_record(state, "projr2fin1").get("state"), projects.ACTIVE)

                    # (b) Corrupted JSON (ValueError) -> also conservatively reject project_finish
                    rfile.write_text("{corrupt json", encoding="utf-8")
                    resp_bad = project_tools.project_finish(env, req)
                    self.assertFalse(resp_bad["ok"], resp_bad)
                    self.assertEqual(resp_bad["data"].get("gate"), "review")
                    self.assertIn("暂不可读", resp_bad["text"])
                    self.assertEqual(projects.read_record(state, "projr2fin1").get("state"), projects.ACTIVE)

                # (c) Switch OFF keeps fast-path behavior even with corrupt review file
                with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "0"}):
                    resp_off = project_tools.project_finish(env, req)
                    self.assertTrue(resp_off["ok"], resp_off)
                    self.assertEqual(resp_off["data"].get("state"), projects.DONE)

                # Reset to ACTIVE, restore valid converged review -> switch ON allows finish
                _seed_project(state, "projr2fin1", name="门禁不可读专项", lead=lead_tid, threads=[mem_tid], review=True)
                pr.save_review(state, mem_tid, {
                    "id": rid, "topic_id": mem_tid, "job_key": "jk-r2-fin", "job_id": 911, "round": 1,
                    "status": "done", "receipt": "sent",
                    "step1": {}, "step2": {"verdict": "pass"}, "created_at": time.time(), "updated_at": time.time(),
                })
                with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}):
                    resp_ok = project_tools.project_finish(env, req)
                    self.assertTrue(resp_ok["ok"], resp_ok)
                    self.assertEqual(resp_ok["data"].get("state"), projects.DONE)
            finally:
                butler.configure_state(prev_state)

    def test_r3_b3_transient_owner_read_during_move_and_emit_inbox_dedupe(self):
        import errno
        import threading
        from covey.app import model_council, project_context, project_lead, project_loop, project_members, project_review as pr
        from covey.core import state as cstate
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            c0 = _init_repo(repo)
            (repo / "r3.py").write_text("k = 1\n", encoding="utf-8")
            _git(repo, "add", "r3.py")
            _git(repo, "commit", "-m", "feat: r3")
            sha = _git(repo, "rev-parse", "HEAD")

            lead_a = projects.lead_topic_id("oc_test", "projr3a001")
            lead_b = projects.lead_topic_id("oc_test", "projr3b001")
            lead_c = projects.lead_topic_id("oc_test", "projr3c001")
            tid_replay = "a1" * 32
            tid_noreplay = "a2" * 32
            tid_persist = "a3" * 32
            tid_ctrl = "a4" * 32
            tid_emit = "a5" * 32
            _seed_project(state, "projr3a001", name="R3专项A", lead=lead_a,
                          threads=[tid_replay, tid_noreplay, tid_persist, tid_ctrl], review=True)
            _seed_project(state, "projr3b001", name="R3专项B关复核", lead=lead_b, threads=[tid_emit], review=False)
            _seed_project(state, "projr3c001", name="R3专项C开复核", lead=lead_c, threads=[], review=True)
            for ltid, pid in ((lead_a, "projr3a001"), (lead_b, "projr3b001"), (lead_c, "projr3c001")):
                _seed_topic(state, ltid, repo)
                set_topic_project(state, ltid, pid, projects.LEAD)
            for tid in (tid_replay, tid_noreplay, tid_persist, tid_ctrl):
                _seed_topic(state, tid, repo, project_id="projr3a001", worktree={"base_commit": c0})
            _seed_topic(state, tid_emit, repo, project_id="projr3b001", worktree={"base_commit": c0})

            real_read_json = cstate.read_json
            orig_collect = project_context.collect_progress
            fake_env = SimpleNamespace(state_dir=state, runtime=SimpleNamespace(log=lambda _m: None))
            fake_catalog = {
                "codex:gpt-5.3": {"harness": "codex", "model": "gpt-5.3"},
                "claude:opus": {"harness": "claude", "model": "claude-opus-4-6"},
            }
            model_calls = []

            def fake_ask(*_a, **_kw):
                model_calls.append(1)
                return True, json.dumps({
                    "verdict": "blocked", "summary": "阻断",
                    "blockers": [{"title": "缺陷", "evidence": "r3.py:1", "detail": "需要修复"}],
                    "to_verify": [], "dropped": [],
                }, ensure_ascii=False), ""

            pr.attach(
                fake_env,
                ask_model=fake_ask,
                pick_models=model_council.pick_healthy_models,
                model_family=model_council.model_family_of,
                list_catalog=lambda _e: fake_catalog,
            )

            # (1) Move A(review=True) -> B(review=False) + replay on B + transient OSError(EIO) on first re-read in start_review.
            cp1 = root / "cp_r3_1.json"
            cp1.write_text(json.dumps({"delivery": {"commit": sha, "verified": "ok"}}, ensure_ascii=False), encoding="utf-8")
            key1 = job_key("om_r3_1", 931)
            upsert_job_record(
                state, key=key1, job_id=931, message_id="om_r3_1", chat_id="oc_test",
                topic_id=tid_replay, status="done", checkpoint_path=str(cp1), updated_at=time.time(),
            )
            job1 = {"topic_id": tid_replay, "chat_id": "oc_test", "message_id": "om_r3_1", "job_id": 931}
            entered1, release1 = threading.Event(), threading.Event()
            fail_once1 = {"armed": False, "fired": False}
            tpath1 = pr.topic_file(state, tid_replay)

            def collect1(*args, **kwargs):
                if not entered1.is_set():
                    entered1.set()
                    release1.wait(timeout=5)
                return orig_collect(*args, **kwargs)

            def flaky_read1(path):
                if Path(path) == tpath1 and fail_once1["armed"] and not fail_once1["fired"]:
                    fail_once1["fired"] = True
                    raise OSError(errno.EIO, "transient topic read EIO")
                return real_read_json(path)

            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                    patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)), \
                    patch.object(project_context, "collect_progress", side_effect=collect1), \
                    patch.object(pr, "read_json", side_effect=flaky_read1):
                t1 = threading.Thread(target=project_loop.after_runner, args=(lambda _m: None, state, job1))
                t1.start()
                self.assertTrue(entered1.wait(timeout=5))
                project_members.move_topic(state, "projr3a001", "projr3b001", tid_replay, by="owner")
                project_loop.after_runner(lambda _m: None, state, job1)
                fail_once1["armed"] = True
                release1.set()
                t1.join(timeout=5)
                self.assertFalse(t1.is_alive())
            self.assertTrue(fail_once1["fired"])
            b_ends1 = [it for it in project_lead.inbox_items(state, "projr3b001")
                       if it.get("thread") == tid_replay and it.get("kind") == "thread_end"]
            a_ends1 = [it for it in project_lead.inbox_items(state, "projr3a001")
                       if it.get("thread") == tid_replay and it.get("kind") == "thread_end"]
            self.assertEqual(len(b_ends1), 1, b_ends1)
            self.assertEqual(len(a_ends1), 0, a_ends1)
            self.assertEqual(pr.list_reviews(state, tid_replay), [])
            self.assertEqual(model_calls, [])

            # (2) Move A(review=True) -> B(review=False) WITHOUT replay on B + transient OSError(EIO) on first re-read.
            cp2 = root / "cp_r3_2.json"
            cp2.write_text(json.dumps({"delivery": {"commit": sha, "verified": "ok"}}, ensure_ascii=False), encoding="utf-8")
            key2 = job_key("om_r3_2", 932)
            upsert_job_record(
                state, key=key2, job_id=932, message_id="om_r3_2", chat_id="oc_test",
                topic_id=tid_noreplay, status="done", checkpoint_path=str(cp2), updated_at=time.time(),
            )
            job2 = {"topic_id": tid_noreplay, "chat_id": "oc_test", "message_id": "om_r3_2", "job_id": 932}
            entered2, release2 = threading.Event(), threading.Event()
            fail_once2 = {"armed": False, "fired": False}
            tpath2 = pr.topic_file(state, tid_noreplay)

            def collect2(*args, **kwargs):
                if not entered2.is_set():
                    entered2.set()
                    release2.wait(timeout=5)
                return orig_collect(*args, **kwargs)

            def flaky_read2(path):
                if Path(path) == tpath2 and fail_once2["armed"] and not fail_once2["fired"]:
                    fail_once2["fired"] = True
                    raise OSError(errno.EIO, "transient topic read EIO")
                return real_read_json(path)

            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                    patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)), \
                    patch.object(project_context, "collect_progress", side_effect=collect2), \
                    patch.object(pr, "read_json", side_effect=flaky_read2):
                t2 = threading.Thread(target=project_loop.after_runner, args=(lambda _m: None, state, job2))
                t2.start()
                self.assertTrue(entered2.wait(timeout=5))
                project_members.move_topic(state, "projr3a001", "projr3b001", tid_noreplay, by="owner")
                fail_once2["armed"] = True
                release2.set()
                t2.join(timeout=5)
                self.assertFalse(t2.is_alive())
            self.assertTrue(fail_once2["fired"])
            b_ends2 = [it for it in project_lead.inbox_items(state, "projr3b001")
                       if it.get("thread") == tid_noreplay and it.get("kind") == "thread_end"]
            a_ends2 = [it for it in project_lead.inbox_items(state, "projr3a001")
                       if it.get("thread") == tid_noreplay and it.get("kind") == "thread_end"]
            self.assertEqual(len(b_ends2), 1, b_ends2)
            self.assertEqual(len(a_ends2), 0, a_ends2)
            self.assertEqual(pr.list_reviews(state, tid_noreplay), [])
            self.assertEqual(model_calls, [])

            # (3) Persistent transient OSError(EIO) across all retries: must NOT start review on old project A or falsely report delivered.
            cp3 = root / "cp_r3_3.json"
            cp3.write_text(json.dumps({"delivery": {"commit": sha, "verified": "ok"}}, ensure_ascii=False), encoding="utf-8")
            key3 = job_key("om_r3_3", 933)
            rec3 = upsert_job_record(
                state, key=key3, job_id=933, message_id="om_r3_3", chat_id="oc_test",
                topic_id=tid_persist, status="done", checkpoint_path=str(cp3), updated_at=time.time(),
            )
            tpath3 = pr.topic_file(state, tid_persist)
            logs3 = []

            def always_eio(path):
                if Path(path) == tpath3:
                    raise OSError(errno.EIO, "persistent EIO")
                return real_read_json(path)

            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                    patch.object(pr, "read_json", side_effect=always_eio):
                res3 = pr.start_review(state, "projr3a001", tid_persist, key3, rec3, env=fake_env, log=logs3.append, async_run=False)
            self.assertFalse(res3.started)
            self.assertEqual(res3.reason, "owner_transient")
            self.assertTrue(any("transient" in m for m in logs3), logs3)
            self.assertEqual(pr.list_reviews(state, tid_persist), [])
            self.assertEqual(model_calls, [])

            # (4) Control: move A(review=True) -> C(review=True) + transient EIO on first re-read -> starts 1 review, 1 receipt on C, 0 on A.
            cp4 = root / "cp_r3_4.json"
            cp4.write_text(json.dumps({"delivery": {"commit": sha, "verified": "ok"}}, ensure_ascii=False), encoding="utf-8")
            key4 = job_key("om_r3_4", 934)
            rec4 = upsert_job_record(
                state, key=key4, job_id=934, message_id="om_r3_4", chat_id="oc_test",
                topic_id=tid_ctrl, status="done", checkpoint_path=str(cp4), updated_at=time.time(),
            )
            project_members.move_topic(state, "projr3a001", "projr3c001", tid_ctrl, by="owner")
            tpath4 = pr.topic_file(state, tid_ctrl)
            fail_once4 = {"fired": False}

            def flaky_read4(path):
                if Path(path) == tpath4 and not fail_once4["fired"]:
                    fail_once4["fired"] = True
                    raise OSError(errno.EIO, "transient topic read EIO")
                return real_read_json(path)

            with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": "1"}), \
                    patch.object(model_council.model_health, "is_cooling_down", return_value=(False, 0)), \
                    patch.object(pr, "read_json", side_effect=flaky_read4):
                res4 = pr.start_review(state, "projr3a001", tid_ctrl, key4, rec4, env=fake_env, async_run=False)
            self.assertTrue(res4.started)
            self.assertTrue(fail_once4["fired"])
            self.assertEqual(len(model_calls), 1)
            c_ends4 = [it for it in project_lead.inbox_items(state, "projr3c001")
                       if it.get("thread") == tid_ctrl and it.get("kind") == "thread_end"]
            a_ends4 = [it for it in project_lead.inbox_items(state, "projr3a001")
                       if it.get("thread") == tid_ctrl and it.get("kind") == "thread_end"]
            self.assertEqual(len(c_ends4), 1, c_ends4)
            self.assertEqual(len(a_ends4), 0, a_ends4)

            # (5) emit_review_receipt fallback dedupe when target inbox already has a thread_end for the same job_key.
            jk_emit = "om_r3_emit_dup"
            project_lead.add_receipt(
                state, "projr3b001", "thread_end", "已有普通回执",
                thread=tid_emit, outcome="done", source_job_key=jk_emit,
            )
            pr.save_review(state, tid_emit, {
                "id": "rev-r3-emit-dup", "topic_id": tid_emit, "job_key": jk_emit, "job_id": 935, "round": 1,
                "status": "done", "receipt": "pending",
                "step1": {}, "step2": {"verdict": "pass", "summary": "ok", "blockers": [], "to_verify": [], "dropped": []},
                "created_at": time.time(), "updated_at": time.time(),
            })
            emitted = pr.emit_review_receipt(state, tid_emit, "rev-r3-emit-dup")
            self.assertFalse(emitted)
            rev_emit_after = pr.read_review(state, tid_emit, "rev-r3-emit-dup")
            self.assertEqual(rev_emit_after.get("receipt"), "sent")
            self.assertEqual(rev_emit_after.get("receipt_project_id"), "projr3b001")
            self.assertEqual(rev_emit_after.get("receipt_disposition"), "already_in_inbox")
            b_emit_ends = [it for it in project_lead.inbox_items(state, "projr3b001")
                           if it.get("thread") == tid_emit and it.get("kind") == "thread_end"]
            self.assertEqual(len(b_emit_ends), 1, b_emit_ends)

    def test_t159_b3_single_strict_project_record_read_across_modes_and_fault_injection(self):
        import errno
        import threading
        from covey.app import project_context, project_lead, project_loop, project_members, project_review as pr
        from covey.core import state as cstate

        def run_move_case(global_mode: str, target_review: bool, fail_on_read: int | str):
            """Run real move_topic + after_runner with fault injection on target C's project record."""
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                state = root / "state"
                repo = root / "repo"
                c0 = _init_repo(repo)
                (repo / "m.py").write_text("x = 1\n", encoding="utf-8")
                _git(repo, "add", "m.py")
                _git(repo, "commit", "-m", "feat: m")
                sha = _git(repo, "rev-parse", "HEAD")

                lead_a = projects.lead_topic_id("oc_test", "proj159a01")
                lead_c = projects.lead_topic_id("oc_test", "proj159c01")
                tid = "b1" * 32
                _seed_project(state, "proj159a01", name="专项A", lead=lead_a, threads=[tid], review=True)
                _seed_project(state, "proj159c01", name="专项C", lead=lead_c, threads=[], review=target_review)
                _seed_topic(state, lead_a, repo)
                _seed_topic(state, lead_c, repo)
                set_topic_project(state, lead_a, "proj159a01", projects.LEAD)
                set_topic_project(state, lead_c, "proj159c01", projects.LEAD)
                _seed_topic(state, tid, repo, project_id="proj159a01", worktree={"base_commit": c0})

                cp = root / "cp.json"
                cp.write_text(json.dumps({"delivery": {"commit": sha, "verified": "ok"}}, ensure_ascii=False), encoding="utf-8")
                jk = job_key("om_t159_move", 951)
                upsert_job_record(
                    state, key=jk, job_id=951, message_id="om_t159_move", chat_id="oc_test",
                    topic_id=tid, status="done", checkpoint_path=str(cp), updated_at=time.time(),
                )
                job = {"topic_id": tid, "chat_id": "oc_test", "message_id": "om_t159_move", "job_id": 951}

                real_read_json = cstate.read_json
                orig_collect = project_context.collect_progress
                orig_start = pr.start_review
                c_record_path = projects.record_path(state, "proj159c01")
                stats = {"armed": False, "reads": 0, "threads": 0}
                logs: list[str] = []

                def wrapped_start(*args, **kwargs):
                    try:
                        return orig_start(*args, **kwargs)
                    finally:
                        stats["armed"] = False

                def collect_and_move(*args, **kwargs):
                    out = orig_collect(*args, **kwargs)
                    project_members.move_topic(state, "proj159a01", "proj159c01", tid, by="owner")
                    stats["armed"] = True
                    return out

                def counting_read_json(path):
                    if stats["armed"] and Path(path) == c_record_path:
                        stats["reads"] += 1
                        if fail_on_read == "all" or stats["reads"] == fail_on_read:
                            raise OSError(errno.EIO, "injected C record EIO")
                    return real_read_json(path)

                class FakeThread:
                    def __init__(self, *args, **kwargs):
                        pass

                    def start(self):
                        stats["threads"] += 1

                with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": global_mode}), \
                        patch.object(pr, "start_review", side_effect=wrapped_start), \
                        patch.object(project_context, "collect_progress", side_effect=collect_and_move), \
                        patch.object(cstate, "read_json", side_effect=counting_read_json), \
                        patch.object(pr, "read_json", side_effect=counting_read_json), \
                        patch.object(threading, "Thread", FakeThread):
                    project_loop.after_runner(logs.append, state, job)

                ends_a = [it for it in project_lead.inbox_items(state, "proj159a01")
                          if it.get("thread") == tid and it.get("kind") == "thread_end"]
                ends_c = [it for it in project_lead.inbox_items(state, "proj159c01")
                          if it.get("thread") == tid and it.get("kind") == "thread_end"]
                return stats["reads"], stats["threads"], len(pr.list_reviews(state, tid)), [len(ends_a), len(ends_c)], logs

        # --- Mode COVEY_PROJECT_REVIEW=1, move target C has review=True ---
        # No fault: strictly 1 read of C's project record (no redundant 2nd read), 1 review started.
        reads, threads, revs, ends, _ = run_move_case("1", True, 99)
        self.assertEqual((reads, threads, revs, ends), (1, 1, 1, [0, 0]))
        # 1st read fails -> lock-free retry succeeds on 2nd read -> 1 review started.
        reads, threads, revs, ends, _ = run_move_case("1", True, 1)
        self.assertEqual((reads, threads, revs, ends), (2, 1, 1, [0, 0]))
        # Inject fault on 2nd read -> no 2nd read ever happens, still 1 review started (fails on c49c009e0!).
        reads, threads, revs, ends, _ = run_move_case("1", True, 2)
        self.assertEqual((reads, threads, revs, ends), (1, 1, 1, [0, 0]))
        # Persistent fault -> conservative owner_transient (4 attempts, 0 reviews, 0 threads, no plain receipt).
        reads, threads, revs, ends, logs = run_move_case("1", True, "all")
        self.assertEqual((reads, threads, revs, ends), (4, 0, 0, [0, 0]))
        self.assertTrue(any("transient" in m for m in logs), logs)

        # --- Mode COVEY_PROJECT_REVIEW=all, move target C has review=False ---
        # No fault: strictly 1 read of C's project record, 0 reviews, 1 plain receipt routed to C.
        reads, threads, revs, ends, _ = run_move_case("all", False, 99)
        self.assertEqual((reads, threads, revs, ends), (1, 0, 0, [0, 1]))
        # 1st read fails -> retry succeeds on 2nd read -> 0 reviews, 1 plain receipt to C.
        reads, threads, revs, ends, _ = run_move_case("all", False, 1)
        self.assertEqual((reads, threads, revs, ends), (2, 0, 0, [0, 1]))
        # Inject fault on 2nd read -> no 2nd read ever happens, 0 reviews, 1 plain receipt to C (fails on c49c009e0!).
        reads, threads, revs, ends, _ = run_move_case("all", False, 2)
        self.assertEqual((reads, threads, revs, ends), (1, 0, 0, [0, 1]))
        # Persistent fault -> conservative owner_transient (4 attempts, 0 reviews, 0 threads, no plain receipt).
        reads, threads, revs, ends, logs = run_move_case("all", False, "all")
        self.assertEqual((reads, threads, revs, ends), (4, 0, 0, [0, 0]))
        self.assertTrue(any("transient" in m for m in logs), logs)

        # --- Initial project gate fault injection (start_review initial strict read + after_runner) ---
        def run_initial_case(global_mode: str, init_review: bool, fail_on_read: int | str):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                state = root / "state"
                repo = root / "repo"
                c0 = _init_repo(repo)
                (repo / "init.py").write_text("y = 1\n", encoding="utf-8")
                _git(repo, "add", "init.py")
                _git(repo, "commit", "-m", "feat: init")
                sha = _git(repo, "rev-parse", "HEAD")

                lead_a = projects.lead_topic_id("oc_test", "proj159i01")
                tid = "b2" * 32
                _seed_project(state, "proj159i01", name="初始专项A", lead=lead_a, threads=[tid], review=init_review)
                _seed_topic(state, lead_a, repo)
                set_topic_project(state, lead_a, "proj159i01", projects.LEAD)
                _seed_topic(state, tid, repo, project_id="proj159i01", worktree={"base_commit": c0})

                cp = root / "cp_init.json"
                cp.write_text(json.dumps({"delivery": {"commit": sha, "verified": "ok"}}, ensure_ascii=False), encoding="utf-8")
                jk = job_key("om_t159_init", 952)
                upsert_job_record(
                    state, key=jk, job_id=952, message_id="om_t159_init", chat_id="oc_test",
                    topic_id=tid, status="done", checkpoint_path=str(cp), updated_at=time.time(),
                )
                job = {"topic_id": tid, "chat_id": "oc_test", "message_id": "om_t159_init", "job_id": 952}

                real_read_json = cstate.read_json
                orig_start = pr.start_review
                orig_collect = project_context.collect_progress
                a_record_path = projects.record_path(state, "proj159i01")
                stats = {"armed": False, "reads": 0, "threads": 0, "reason": ""}
                logs: list[str] = []

                def wrapped_start(*args, **kwargs):
                    stats["armed"] = True
                    try:
                        res = orig_start(*args, **kwargs)
                        stats["reason"] = res.reason
                        return res
                    finally:
                        stats["armed"] = False

                def disarm_on_collect(*args, **kwargs):
                    stats["armed"] = False
                    return orig_collect(*args, **kwargs)

                def counting_read_json(path):
                    if stats["armed"] and Path(path) == a_record_path:
                        stats["reads"] += 1
                        if fail_on_read == "all" or stats["reads"] == fail_on_read:
                            raise OSError(errno.EIO, "injected A record EIO")
                    return real_read_json(path)

                class FakeThread:
                    def __init__(self, *args, **kwargs):
                        pass

                    def start(self):
                        stats["threads"] += 1

                with patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_REVIEW": global_mode}), \
                        patch.object(pr, "start_review", side_effect=wrapped_start), \
                        patch.object(project_context, "collect_progress", side_effect=disarm_on_collect), \
                        patch.object(cstate, "read_json", side_effect=counting_read_json), \
                        patch.object(pr, "read_json", side_effect=counting_read_json), \
                        patch.object(threading, "Thread", FakeThread):
                    project_loop.after_runner(logs.append, state, job)

                ends_a = [it for it in project_lead.inbox_items(state, "proj159i01")
                          if it.get("thread") == tid and it.get("kind") == "thread_end"]
                return stats["reads"], stats["threads"], len(pr.list_reviews(state, tid)), len(ends_a), stats["reason"]

        # Initial project gate: mode=1, review=True -> 1st read fails, retries & starts 1 review; persistent -> owner_transient.
        self.assertEqual(run_initial_case("1", True, 1), (2, 1, 1, 0, "started"))
        self.assertEqual(run_initial_case("1", True, "all"), (4, 0, 0, 0, "owner_transient"))
        # Initial project gate: mode=all, review=False -> 1st read fails, retries & skips to 1 plain receipt; persistent -> owner_transient.
        self.assertEqual(run_initial_case("all", False, 1), (2, 0, 0, 1, "skip"))
        self.assertEqual(run_initial_case("all", False, "all"), (4, 0, 0, 0, "owner_transient"))

    def test_step2_reviewer_ranking_prefers_healthy_and_cross_harness_over_half_open_and_degraded(self):
        from covey.app import model_council, project_review as pr
        from covey.core import model_health
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state"
            now = time.time()
            # Catalog intentionally lists half_open deepseek FIRST and healthy cross-harness neon LAST
            # (matching the real gen-28 incident).
            catalog = {
                "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"},
                "codex:llmgw-sso/deepseek-v4.1-1017": {"harness": "codex", "model": "llmgw-sso/deepseek-v4.1-1017"},
                "claude:claude-sonnet-5": {"harness": "claude", "model": "claude-sonnet-5"},
                "codex:ark/deepseek-v4.1-flash-1214": {"harness": "codex", "model": "ark/deepseek-v4.1-flash-1214"},
                "claude:claude-opus-5-6": {"harness": "claude", "model": "claude-opus-5-6"},
                "agy:gemini-4-carbon": {"harness": "agy", "model": "gemini-4-carbon"},
                "agy:gemini-4-neon": {"harness": "agy", "model": "gemini-4-neon"},
            }
            # Seed real health observations:
            # - codex:llmgw-sso/deepseek-v4.1-1017 -> half_open (expired server_fault cooldown)
            model_health.observe(state, "codex", "llmgw-sso/deepseek-v4.1-1017",
                                 status="failed", error="server_fault", now=now - 600)
            # - claude:claude-sonnet-5 -> degraded (recent retry, below cooldown threshold)
            model_health.observe(state, "claude", "claude-sonnet-5",
                                 status="degraded", error="rate_limited", retries=1, now=now - 20)
            # - codex:ark/deepseek-v4.1-flash-1214 -> healthy (same harness as author)
            model_health.observe(state, "codex", "ark/deepseek-v4.1-flash-1214",
                                 status="responded", now=now - 10)
            # - claude:claude-opus-5-6 -> unknown (no observation)
            # - agy:gemini-4-carbon -> active cooldown (must be excluded)
            model_health.observe(state, "agy", "gemini-4-carbon",
                                 status="failed", error="server_fault", now=now - 5)
            # - agy:gemini-4-neon -> healthy (different harness from author)
            model_health.observe(state, "agy", "gemini-4-neon",
                                 status="responded", now=now - 30)

            fake_env = SimpleNamespace(state_dir=state, topics=SimpleNamespace())
            current_cat = dict(catalog)
            pr.attach(
                fake_env,
                pick_models=model_council.pick_healthy_models,
                model_family=model_council.model_family_of,
                list_catalog=lambda _e: current_cat,
            )

            # 1. healthy + different harness wins over healthy + same harness, unknown, half_open, degraded.
            p1, deg1, _ = pr.pick_reviewer(fake_env, state, author_harness="codex", author_model="gpt-6.3-astra")
            self.assertIsNotNone(p1)
            self.assertEqual(p1["key"], "agy:gemini-4-neon")
            self.assertFalse(deg1)

            # 2. Removing agy:gemini-4-neon -> healthy + same harness beats unknown/half_open/degraded.
            current_cat.pop("agy:gemini-4-neon")
            p2, deg2, _ = pr.pick_reviewer(fake_env, state, author_harness="codex", author_model="gpt-6.3-astra")
            self.assertEqual(p2["key"], "codex:ark/deepseek-v4.1-flash-1214")
            self.assertFalse(deg2)

            # 3. Removing healthy models -> unknown beats half_open & degraded.
            current_cat.pop("codex:ark/deepseek-v4.1-flash-1214")
            p3, deg3, _ = pr.pick_reviewer(fake_env, state, author_harness="codex", author_model="gpt-6.3-astra")
            self.assertEqual(p3["key"], "claude:claude-opus-5-6")
            self.assertFalse(deg3)

            # 4. Removing unknown -> half_open beats degraded.
            current_cat.pop("claude:claude-opus-5-6")
            p4, deg4, _ = pr.pick_reviewer(fake_env, state, author_harness="codex", author_model="gpt-6.3-astra")
            self.assertEqual(p4["key"], "codex:llmgw-sso/deepseek-v4.1-1017")
            self.assertFalse(deg4)

            # 5. Removing half_open -> degraded is last cross-vendor candidate (cooldown carbon remains excluded).
            current_cat.pop("codex:llmgw-sso/deepseek-v4.1-1017")
            p5, deg5, _ = pr.pick_reviewer(fake_env, state, author_harness="codex", author_model="gpt-6.3-astra")
            self.assertEqual(p5["key"], "claude:claude-sonnet-5")
            self.assertFalse(deg5)

            # 6. Freshness tie-break within healthy + different harness: fresher observation beats stale earlier entry.
            fresh_cat = {
                "agy:gemini-4-old": {"harness": "agy", "model": "gemini-4-old"},
                "agy:gemini-4-fresh": {"harness": "agy", "model": "gemini-4-fresh"},
            }
            model_health.observe(state, "agy", "gemini-4-old", status="responded", now=now - 3600)
            model_health.observe(state, "agy", "gemini-4-fresh", status="responded", now=now - 15)
            pr.attach(fake_env, list_catalog=lambda _e: fresh_cat)
            pf, degf, _ = pr.pick_reviewer(fake_env, state, author_harness="codex", author_model="gpt-6.3-astra")
            self.assertEqual(pf["key"], "agy:gemini-4-fresh")
            self.assertFalse(degf)

            # 7. Ordinary council pick_healthy_models behavior remains untouched (catalog order).
            council_picks = model_council.pick_healthy_models(state, catalog, exclude_key="codex:gpt-6.3-astra", max_count=2)
            self.assertEqual(council_picks[0], "codex:llmgw-sso/deepseek-v4.1-1017")

    def test_step2_fallback_switches_up_to_3_candidates_rechecks_redaction_and_records_tried_failures(self):
        from covey.app import model_council, project_review as pr
        from covey.core import model_health, redaction
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "f.py", "F = 1\n", "f1")
            _seed_project(state, "projfb0001", name="备选专项", lead="lead-fb", threads=["tfb1"], review=True)
            _seed_topic(state, "tfb1", repo, project_id="projfb0001", worktree={"base_commit": c0})

            now = time.time()
            cat4 = {
                "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"},
                "agy:gemini-4-neon": {"harness": "agy", "model": "gemini-4-neon"},
                "claude:claude-opus-5-6": {"harness": "claude", "model": "claude-opus-5-6"},
                "codex:ark/deepseek-v4.1-flash-1214": {"harness": "codex", "model": "ark/deepseek-v4.1-flash-1214"},
                "claude:claude-sonnet-5": {"harness": "claude", "model": "claude-sonnet-5"},
            }
            model_health.observe(state, "agy", "gemini-4-neon", status="responded", now=now - 10)
            model_health.observe(state, "claude", "claude-opus-5-6", status="responded", now=now - 20)
            model_health.observe(state, "codex", "ark/deepseek-v4.1-flash-1214", status="responded", now=now - 30)
            model_health.observe(state, "claude", "claude-sonnet-5", status="degraded", error="rate_limited", retries=1, now=now - 15)

            fake_env = SimpleNamespace(state_dir=state, topics=SimpleNamespace())
            calls: list[str] = []

            # (a) Cand 1 returns not-ok (root_failed), Cand 2 raises exception, Cand 3 succeeds.
            def ask_succeed_on_third(_env, _st, h, m, _sys, _prompt, **_kw):
                key = f"{h}:{m}"
                calls.append(key)
                if len(calls) == 1:
                    return False, "", "root_failed"
                if len(calls) == 2:
                    raise RuntimeError("network reset")
                return True, json.dumps({
                    "verdict": "blocked",
                    "summary": "备选模型检出阻断",
                    "blockers": [{"title": "空值未判", "evidence": "f.py:1", "detail": "需要判空"}],
                    "to_verify": [],
                    "dropped": [],
                }, ensure_ascii=False), ""

            pr.attach(
                fake_env,
                ask_model=ask_succeed_on_third,
                pick_models=model_council.pick_healthy_models,
                model_family=model_council.model_family_of,
                list_catalog=lambda _e: cat4,
            )
            s2 = pr.run_step2_review(
                fake_env, state, "tfb1", repo,
                project_name="备选专项", project_goal="目标", topic_display="T1",
                author_harness="codex", author_model="gpt-6.3-astra",
                delivery={"commit": c1},
                range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                has_check_cmd=True,
                step1={"executed": True, "skipped": False, "exit_code": 0, "timed_out": False, "dirty_after": False},
                diff_text="diff", diff_truncated=False, skipped_sensitive=[],
            )
            self.assertEqual(calls, [
                "agy:gemini-4-neon",
                "claude:claude-opus-5-6",
                "codex:ark/deepseek-v4.1-flash-1214",
            ])
            self.assertEqual(s2["verdict"], "blocked")
            self.assertEqual(s2["reviewer"], "codex:ark/deepseek-v4.1-flash-1214")
            self.assertEqual([f["reviewer"] for f in s2.get("tried_failures") or []], [
                "agy:gemini-4-neon",
                "claude:claude-opus-5-6",
            ])
            # Report briefly records tried_failures
            rpath = pr.write_review_report(state, "tfb1", {
                "id": "rev-fb-1", "job_key": "jk-fb", "round": 1,
                "base_commit": c0, "head_commits": [c1], "diff_truncated": False,
                "step1": {"executed": True, "skipped": False, "cmd": "pytest", "exit_code": 0, "timed_out": False, "dirty_after": False},
                "step2": s2,
            })
            report_text = rpath.read_text(encoding="utf-8")
            self.assertIn("已试失败路由", report_text)
            self.assertIn("agy:gemini-4-neon", report_text)
            self.assertIn("claude:claude-opus-5-6", report_text)

            # (b) All candidates fail (including empty output): capped at 3 attempts, 4th never called.
            calls.clear()

            def ask_all_fail(_env, _st, h, m, _sys, _prompt, **_kw):
                calls.append(f"{h}:{m}")
                if len(calls) == 2:
                    return True, "   ", ""
                return False, "", "root_failed"

            pr.attach(fake_env, ask_model=ask_all_fail)
            s2_fail = pr.run_step2_review(
                fake_env, state, "tfb1", repo,
                project_name="备选专项", project_goal="目标", topic_display="T1",
                author_harness="codex", author_model="gpt-6.3-astra",
                delivery={"commit": c1},
                range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                has_check_cmd=True,
                step1={"executed": True, "skipped": False, "exit_code": 0, "timed_out": False, "dirty_after": False},
                diff_text="diff", diff_truncated=False, skipped_sensitive=[],
            )
            self.assertEqual(len(calls), 3)
            self.assertNotIn("claude:claude-sonnet-5", calls)
            self.assertEqual(s2_fail["verdict"], "unavailable")
            self.assertEqual(len(s2_fail.get("tried_failures") or []), 3)

            # (c) Redaction toggled ON after candidate 1 fails must block candidate 2 before outbound call.
            calls.clear()
            tpath = topic_file(state, "tfb1")

            def ask_toggle_redaction(_env, _st, h, m, _sys, _prompt, **_kw):
                calls.append(f"{h}:{m}")
                td_raw = json.loads(tpath.read_text(encoding="utf-8"))
                td_raw[redaction.TOPIC_KEY] = True
                write_json(tpath, td_raw)
                return False, "", "root_failed"

            pr.attach(fake_env, ask_model=ask_toggle_redaction)
            s2_red = pr.run_step2_review(
                fake_env, state, "tfb1", repo,
                project_name="备选专项", project_goal="目标", topic_display="T1",
                author_harness="codex", author_model="gpt-6.3-astra",
                delivery={"commit": c1},
                range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                has_check_cmd=True,
                step1={"executed": True, "skipped": False, "exit_code": 0, "timed_out": False, "dirty_after": False},
                diff_text="diff", diff_truncated=False, skipped_sensitive=[],
            )
            self.assertEqual(calls, ["agy:gemini-4-neon"])
            self.assertEqual(s2_red["verdict"], "unavailable")
            self.assertIn("脱敏", s2_red["reason"])
            self.assertEqual([f["reviewer"] for f in s2_red.get("tried_failures") or []], ["agy:gemini-4-neon"])

    def test_step2_never_falls_back_to_author_model_and_switches_on_invalid_output(self):
        from covey.app import model_council, project_review as pr
        from covey.core import model_health
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            repo = root / "repo"
            c0 = _init_repo(repo)
            c1 = _commit_file(repo, "g.py", "G = 1\n", "g1")
            _seed_project(state, "projno0001", name="禁止自审专项", lead="lead-no", threads=["tno1"], review=True)
            _seed_topic(state, "tno1", repo, project_id="projno0001", worktree={"base_commit": c0})

            now = time.time()
            fake_env = SimpleNamespace(state_dir=state, topics=SimpleNamespace())
            calls: list[str] = []

            # (1) Catalog contains ONLY the author model -> must NOT self-review, returns unavailable & 0 model calls.
            author_only = {
                "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"},
            }
            model_health.observe(state, "codex", "gpt-6.3-astra", status="responded", now=now - 5)
            pr.attach(
                fake_env,
                ask_model=lambda _e, _s, h, m, *_a, **_kw: calls.append(f"{h}:{m}") or (True, "{}", ""),
                pick_models=model_council.pick_healthy_models,
                model_family=model_council.model_family_of,
                list_catalog=lambda _e: author_only,
            )
            picked_only, _, _ = pr.pick_reviewer(fake_env, state, author_harness="codex", author_model="gpt-6.3-astra")
            self.assertIsNone(picked_only)
            s2_only = pr.run_step2_review(
                fake_env, state, "tno1", repo,
                project_name="禁止自审专项", project_goal="目标", topic_display="T1",
                author_harness="codex", author_model="gpt-6.3-astra",
                delivery={"commit": c1},
                range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                has_check_cmd=True,
                step1={"executed": True, "skipped": False, "exit_code": 0, "timed_out": False, "dirty_after": False},
                diff_text="diff", diff_truncated=False, skipped_sensitive=[],
            )
            self.assertEqual(s2_only["verdict"], "unavailable")
            self.assertEqual(calls, [])

            # (2) Same-vendor catalog has 1 independent sibling + author model:
            #     when the independent sibling fails, MUST NOT fall back to author model!
            same_vendor_pair = {
                "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"},
                "codex:gpt-6.2-astra": {"harness": "codex", "model": "gpt-6.2-astra"},
            }
            model_health.observe(state, "codex", "gpt-6.2-astra", status="responded", now=now - 10)
            pr.attach(
                fake_env,
                ask_model=lambda _e, _s, h, m, *_a, **_kw: calls.append(f"{h}:{m}") or (False, "", "root_failed"),
                list_catalog=lambda _e: same_vendor_pair,
            )
            s2_pair = pr.run_step2_review(
                fake_env, state, "tno1", repo,
                project_name="禁止自审专项", project_goal="目标", topic_display="T1",
                author_harness="codex", author_model="gpt-6.3-astra",
                delivery={"commit": c1},
                range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                has_check_cmd=True,
                step1={"executed": True, "skipped": False, "exit_code": 0, "timed_out": False, "dirty_after": False},
                diff_text="diff", diff_truncated=False, skipped_sensitive=[],
            )
            self.assertEqual(calls, ["codex:gpt-6.2-astra"])
            self.assertEqual(s2_pair["verdict"], "unavailable")
            self.assertTrue(s2_pair["degraded_same_family"])

            # (3) Unparseable output from candidate 1 switches to candidate 2 and records error="invalid_output".
            calls.clear()
            cross_pair = {
                "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"},
                "agy:gemini-4-neon": {"harness": "agy", "model": "gemini-4-neon"},
                "claude:claude-opus-5-6": {"harness": "claude", "model": "claude-opus-5-6"},
            }
            model_health.observe(state, "agy", "gemini-4-neon", status="responded", now=now - 5)
            model_health.observe(state, "claude", "claude-opus-5-6", status="responded", now=now - 15)

            def ask_bad_then_good(_e, _s, h, m, *_a, **_kw):
                calls.append(f"{h}:{m}")
                if len(calls) == 1:
                    return True, "not valid json output", ""
                return True, json.dumps({
                    "verdict": "pass", "summary": "备选模型通过",
                    "blockers": [], "to_verify": [], "dropped": [],
                }, ensure_ascii=False), ""

            pr.attach(fake_env, ask_model=ask_bad_then_good, list_catalog=lambda _e: cross_pair)
            s2_inv = pr.run_step2_review(
                fake_env, state, "tno1", repo,
                project_name="禁止自审专项", project_goal="目标", topic_display="T1",
                author_harness="codex", author_model="gpt-6.3-astra",
                delivery={"commit": c1},
                range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                has_check_cmd=True,
                step1={"executed": True, "skipped": False, "exit_code": 0, "timed_out": False, "dirty_after": False},
                diff_text="diff", diff_truncated=False, skipped_sensitive=[],
            )
            self.assertEqual(calls, ["agy:gemini-4-neon", "claude:claude-opus-5-6"])
            self.assertEqual(s2_inv["verdict"], "pass")
            self.assertEqual(s2_inv["reviewer"], "claude:claude-opus-5-6")
            self.assertEqual(s2_inv.get("tried_failures"), [{
                "reviewer": "agy:gemini-4-neon",
                "error": "invalid_output",
                "reason": "复核模型输出无法解析为合法结论",
            }])

            # (4) All candidates return unparseable output -> unavailable with last raw_excerpt preserved.
            calls.clear()
            pr.attach(
                fake_env,
                ask_model=lambda _e, _s, h, m, *_a, **_kw: calls.append(f"{h}:{m}") or (True, f"garbage from {m}", ""),
            )
            s2_all_inv = pr.run_step2_review(
                fake_env, state, "tno1", repo,
                project_name="禁止自审专项", project_goal="目标", topic_display="T1",
                author_harness="codex", author_model="gpt-6.3-astra",
                delivery={"commit": c1},
                range_info={"base_commit": c0, "head_commits": [c1], "linear": True},
                has_check_cmd=True,
                step1={"executed": True, "skipped": False, "exit_code": 0, "timed_out": False, "dirty_after": False},
                diff_text="diff", diff_truncated=False, skipped_sensitive=[],
            )
            self.assertEqual(calls, ["agy:gemini-4-neon", "claude:claude-opus-5-6"])
            self.assertEqual(s2_all_inv["verdict"], "unavailable")
            self.assertEqual(len(s2_all_inv.get("tried_failures") or []), 2)
            self.assertIn("garbage from claude-opus-5-6", s2_all_inv.get("raw_excerpt", ""))


if __name__ == "__main__":
    unittest.main()
