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
                ok, text, code = model_council.ask_council_model(
                    env, state, "claude", "claude-opus-5-6", "sys", "prompt", workdir=state, timeout=30
                )

            self.assertTrue(ok)
            self.assertEqual(code, "")
            self.assertEqual(text, '{"ok": true}')
            self.assertEqual(len(captured), 1)
            argv = captured[0]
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
                    exclude_families={"claude"}, strict_family=True, max_count=1,
                )
                self.assertEqual(picked, ["codex:gpt-6.3-astra"])

                # Only claude models exist -> strict_family=True returns [], strict_family=False degrades cleanly.
                claude_only = {k: v for k, v in catalog.items() if k.startswith("claude:")}
                strict_empty = model_council.pick_healthy_models(
                    state, claude_only, exclude_key="claude:claude-opus-5-6",
                    exclude_families={"claude"}, strict_family=True, max_count=1,
                )
                self.assertEqual(strict_empty, [])
                degraded = model_council.pick_healthy_models(
                    state, claude_only, exclude_key="claude:claude-opus-5-6",
                    exclude_families={"claude"}, strict_family=False, max_count=1,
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


if __name__ == "__main__":
    unittest.main()
