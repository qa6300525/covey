"""话题侧两步法独立复核（COVEY_PROJECT_REVIEW=1，默认关）：成员交付带提交时，以话题侧 reviews/<id>.json 为唯一真源，
先在临时隔离 worktree 中以白名单环境变量执行仓库级验收命令（Step 1），再由跨厂商只读模型审阅过滤敏感文件后的 diff 与日志（Step 2），
完成后按 topic_lock → projects.lock_records 锁序重查当前归属专项并投递 ≤500 字摘要回执。"""
from __future__ import annotations

from collections import namedtuple
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any

from covey.app import council_shared, project_context, project_lead
from covey.core import env as cenv, model_health, projects, run_dir, workspace_checks, workspaces
from covey.core.checkpoint import checkpoint_delivery, read_checkpoint
from covey.core.locks import topic_lock
from covey.core.menu_choice import harness_of
from covey.core.state import ensure_private_dir, read_json, read_object, write_json
from covey.core.text import cut
from covey.core.topics import topic_file, topic_label, topic_title

ENV = "COVEY_PROJECT_REVIEW"
MAX_REWORK = 2

MAX_DIFF_CHARS = 40000
STEP1_LOG_EXCERPT_CHARS = 8000
STEP2_TIMEOUT = 180
WORKTREE_ADD_TIMEOUT = 90
GIT_CMD_TIMEOUT = 30
MAX_REVIEWER_CANDIDATES = 3

_HEALTH_TIER = {
    "healthy": 0,
    "unknown": 1,
    "half_open": 2,
    "degraded": 3,
}

VERDICTS = ("pass", "blocked", "to_verify", "static_only", "unavailable")
VERDICT_ZH = {
    "pass": "通过",
    "blocked": "阻断",
    "to_verify": "待核实",
    "static_only": "仅静态审查",
    "unavailable": "复核不可用",
}

SAFE_ENV_KEYS = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
    "TMPDIR", "TMP", "TEMP", "TERM", "TZ",
    "VIRTUAL_ENV", "PYTHONPATH", "PYTHONUNBUFFERED", "PYTHONIOENCODING", "PYTHONDONTWRITEBYTECODE",
    "COVEY_DATA_HOME", "BRIDGE_TEST_LEDGER",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "GIT_CONFIG_NOSYSTEM",
})

_SENSITIVE_EXACT_NAMES = frozenset({
    ".env", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
    "auth.json", "credentials.json", "secrets.json", "secrets.yaml", "secrets.yml",
    ".netrc", ".npmrc", ".pypirc", "service-account.json",
})
_SENSITIVE_EXTS = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".der"})
_NON_SENSITIVE_ENV_EXAMPLES = frozenset({".env.example", ".env.sample", ".env.template"})
_CODE_EXTS = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java", ".md", ".rst", ".sh", ".c", ".h", ".cpp"})
_SENSITIVE_NAME_TOKENS = ("secret", "credential", "private_key", "apikey", "api_key")

_ENV_LOCK = threading.Lock()
_ATTACHED_ENV: Any = None
_MODEL_HOOKS: dict[str, Any] = {
    "ask_model": None,
    "pick_models": None,
    "model_family": None,
    "list_catalog": None,
}
PROCESS_INSTANCE_ID = f"{os.getpid()}-{secrets.token_hex(6)}"
_LIVE_REVIEWS: set[tuple[str, str]] = set()

StartResult = namedtuple("StartResult", "started review_id reason")


def _topic_ctx(state_dir: str | Path, topic_id: str):
    state = Path(state_dir)
    tid = str(topic_id)
    return SimpleNamespace(
        state_dir=state,
        topic_id=tid,
        history_path=state / "topics" / tid / "history.jsonl",
    )


def attach(env=None, *, ask_model=None, pick_models=None, model_family=None, list_catalog=None) -> None:
    """Attach the Bridge's ``ButlerEnv`` and optional model callbacks (wired by app/unified.py so covey.app stays acyclic)."""
    global _ATTACHED_ENV
    with _ENV_LOCK:
        if env is not None:
            _ATTACHED_ENV = env
        if ask_model is not None:
            _MODEL_HOOKS["ask_model"] = ask_model
        if pick_models is not None:
            _MODEL_HOOKS["pick_models"] = pick_models
        if model_family is not None:
            _MODEL_HOOKS["model_family"] = model_family
        if list_catalog is not None:
            _MODEL_HOOKS["list_catalog"] = list_catalog


def attached_env():
    with _ENV_LOCK:
        return _ATTACHED_ENV


def _hooks() -> dict[str, Any]:
    with _ENV_LOCK:
        return dict(_MODEL_HOOKS)


def _raw_switch(environ=None) -> str:
    return str(cenv.get(ENV, "", environ) or "").strip().lower()


def enabled(environ=None) -> bool:
    """Whether ``COVEY_PROJECT_REVIEW`` is enabled (default off)."""
    return _raw_switch(environ) in ("1", "true", "on", "all", "*")


def project_enabled(record: dict[str, Any] | None, environ=None) -> bool:
    """Whether independent review is enabled for ``record``'s project."""
    raw = _raw_switch(environ)
    if raw not in ("1", "true", "on", "all", "*"):
        return False
    if not isinstance(record, dict) or record.get("coordinating"):
        return False
    if raw in ("all", "*"):
        return record.get("review") is not False
    return record.get("review") is True


def reviews_dir(state_dir: str | Path, topic_id: str) -> Path:
    return Path(state_dir) / "topics" / str(topic_id) / "reviews"


def review_path(state_dir: str | Path, topic_id: str, review_id: str) -> Path:
    return reviews_dir(state_dir, topic_id) / f"{review_id}.json"


def report_path(state_dir: str | Path, topic_id: str, review_id: str) -> Path:
    return reviews_dir(state_dir, topic_id) / f"{review_id}.md"


def step1_log_path(state_dir: str | Path, topic_id: str, review_id: str) -> Path:
    return reviews_dir(state_dir, topic_id) / f"{review_id}.step1.log"


def _read_review_strict(path: Path) -> tuple[str, dict[str, Any] | None]:
    """Read one review JSON file without swallowing I/O or decode errors.

    Returns ``('ok', data)``, ``('missing', None)``, or ``('transient', None)``.
    """
    try:
        raw = read_json(path)
    except FileNotFoundError:
        return "missing", None
    except (OSError, ValueError):
        return "transient", None
    if isinstance(raw, dict) and raw.get("id"):
        return "ok", raw
    return "transient", None


def read_review(state_dir: str | Path, topic_id: str, review_id: str) -> dict[str, Any]:
    return read_object(review_path(state_dir, topic_id, review_id))


def save_review(state_dir: str | Path, topic_id: str, review: dict[str, Any]) -> Path:
    path = review_path(state_dir, topic_id, str(review["id"]))
    ensure_private_dir(path.parent)
    write_json(path, review, ensure_ascii=False, indent=2)
    return path


def list_reviews(state_dir: str | Path, topic_id: str) -> list[dict[str, Any]]:
    """Return every readable review record under ``<state>/topics/<tid>/reviews/*.json`` (complete scan, never truncated)."""
    folder = reviews_dir(state_dir, topic_id)
    if not folder.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        data = read_object(path)
        if data and data.get("id"):
            rows.append(data)
    rows.sort(key=lambda item: (float(item.get("created_at") or 0), str(item.get("id") or "")))
    return rows


def inspect_topic_reviews(state_dir: str | Path, topic_id: str) -> tuple[bool, bool]:
    """Inspect ``<state>/topics/<tid>/reviews/*.json`` and return ``(has_active, has_unreadable)``.

    Any ``OSError`` or ``ValueError`` while listing or reading a review file sets ``has_unreadable=True`` so callers
    (such as ``project_finish`` and ``resting``) treat unreadable records conservatively instead of assuming clear.
    """
    folder = reviews_dir(state_dir, topic_id)
    try:
        if not folder.is_dir():
            return False, False
        files = sorted(folder.glob("*.json"))
    except OSError:
        return False, True
    has_active = False
    has_unreadable = False
    for path in files:
        rstate, data = _read_review_strict(path)
        if rstate == "missing":
            continue
        if rstate == "transient" or data is None:
            has_unreadable = True
            continue
        if data.get("status") == "running" or data.get("receipt") == "pending":
            has_active = True
    return has_active, has_unreadable


def has_active_review(state_dir: str | Path, topic_id: str) -> bool:
    """Whether ``topic_id`` has any running/pending review or an unreadable review record (conservative)."""
    has_active, has_unreadable = inspect_topic_reviews(state_dir, topic_id)
    return has_active or has_unreadable


def project_has_active_reviews(state_dir: str | Path, record: dict[str, Any] | None) -> bool:
    """Whether any member topic of ``record`` currently has an active/unreported or unreadable review (fast False when switch is off)."""
    if not enabled() or not isinstance(record, dict):
        return False
    for topic in record.get("threads") or ():
        if isinstance(topic, str) and topic and has_active_review(state_dir, topic):
            return True
    return False


def active_review_members(state_dir: str | Path, record: dict[str, Any] | None) -> list[str]:
    """Readable labels of member topics in ``record`` with a ``running``, ``pending``, or temporarily unreadable review."""
    if not enabled() or not isinstance(record, dict):
        return []
    state = Path(state_dir)
    found: list[str] = []
    for topic in record.get("threads") or ():
        if not isinstance(topic, str) or not topic:
            continue
        has_active, has_unreadable = inspect_topic_reviews(state, topic)
        if has_active:
            found.append(topic_label(state, topic) or topic[:8])
        elif has_unreadable:
            label = topic_label(state, topic) or topic[:8]
            found.append(f"{label}（复核记录暂不可读）")
    return found


def _git_output(*args: str, cwd: Path, timeout: int = GIT_CMD_TIMEOUT) -> str:
    return workspaces._git("--no-optional-locks", *args, cwd=cwd, timeout=timeout)


def _is_ancestor(repo_top: Path, ancestor: str, descendant: str) -> bool:
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "merge-base", "--is-ancestor", ancestor, descendant],
            cwd=repo_top, capture_output=True, text=True, timeout=GIT_CMD_TIMEOUT, check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def parse_delivery_commits(commit_text: str) -> list[str]:
    """Split ``delivery.commit`` into de-duplicated commit tokens in original order."""
    raw = str(commit_text or "").strip()
    if not raw:
        return []
    tokens = [part.strip() for part in re.split(r"[\s,，;；]+", raw) if part.strip()]
    return list(dict.fromkeys(tokens))


def compute_commit_range(
    state_dir: Path,
    repo_top: Path,
    topic_data: dict[str, Any],
    commit_text: str,
) -> dict[str, Any]:
    """Resolve ``base_commit``, ``head_commits`` and linearity for a delivery's commits.

    Start commit uses ``topic.json["worktree"]["base_commit"]`` when present and valid; otherwise uses ``git merge-base``
    against the configured or default trunk (falling back to ``first^`` if ``first`` sits directly on trunk). Multiple
    commits are linear iff ``base_commit`` is an ancestor of ``head_commits[0]`` and each commit is an ancestor of the next.
    """
    tokens = parse_delivery_commits(commit_text)
    if not tokens:
        raise ValueError("交付记录缺少提交号")

    resolved_heads: list[str] = []
    for tok in tokens:
        try:
            sha = _git_output("rev-parse", "--verify", f"{tok}^{{commit}}", cwd=repo_top)
        except ValueError as exc:
            raise ValueError(f"无法解析交付提交 {tok}：{exc}") from None
        if sha not in resolved_heads:
            resolved_heads.append(sha)

    wt = topic_data.get("worktree") if isinstance(topic_data, dict) else None
    base_commit = ""
    base_source = ""
    raw_wt_base = str(wt.get("base_commit") or "").strip() if isinstance(wt, dict) else ""
    if raw_wt_base:
        try:
            base_commit = _git_output("rev-parse", "--verify", f"{raw_wt_base}^{{commit}}", cwd=repo_top)
            base_source = "worktree.base_commit"
        except ValueError:
            base_commit = ""

    if not base_commit:
        entry = workspace_checks.match_entry(state_dir, repo_top)
        trunk_ref = str(entry.get("trunk") or "").strip() if isinstance(entry, dict) else ""
        if trunk_ref:
            try:
                _git_output("rev-parse", "--verify", f"{trunk_ref}^{{commit}}", cwd=repo_top)
            except ValueError:
                trunk_ref = ""
        if not trunk_ref:
            trunk_ref = workspaces._worktree_trunk_ref(repo_top, timeout=GIT_CMD_TIMEOUT)
        try:
            mb = _git_output("merge-base", trunk_ref, resolved_heads[0], cwd=repo_top)
            base_commit = mb
            base_source = f"merge-base:{trunk_ref}"
        except ValueError:
            base_commit = ""
        # If the first commit already sits on trunk (merge-base == first), use its first parent so diff is non-empty.
        if base_commit and base_commit == resolved_heads[0]:
            try:
                parent_sha = _git_output("rev-parse", "--verify", f"{resolved_heads[0]}^^{{commit}}", cwd=repo_top)
                base_commit = parent_sha
                base_source = "first-parent"
            except ValueError:
                # Root commit with no parent: review via per-commit git show.
                base_commit = ""
                base_source = "root-commit"

    linear = False
    if base_commit:
        chain_ok = _is_ancestor(repo_top, base_commit, resolved_heads[0]) and base_commit != resolved_heads[-1]
        if chain_ok:
            for prev_sha, next_sha in zip(resolved_heads, resolved_heads[1:]):
                if not _is_ancestor(repo_top, prev_sha, next_sha):
                    chain_ok = False
                    break
        linear = chain_ok

    return {
        "base_commit": base_commit,
        "base_source": base_source,
        "head_commits": resolved_heads,
        "linear": linear,
    }


def is_sensitive_path(rel_path: str) -> bool:
    """Whether ``rel_path`` looks like a secret/env/credential file whose diff must never be sent to an external model."""
    raw = str(rel_path or "").strip().replace("\\", "/")
    if not raw:
        return False
    p = PurePosixPath(raw)
    name = p.name.lower()
    if name in _NON_SENSITIVE_ENV_EXAMPLES:
        return False
    if name in _SENSITIVE_EXACT_NAMES or name.startswith(".env."):
        return True
    suffix = p.suffix.lower()
    if suffix in _SENSITIVE_EXTS:
        return True
    if suffix not in _CODE_EXTS and any(tok in name for tok in _SENSITIVE_NAME_TOKENS):
        return True
    return False


def _git_raw_diff(args: list[str], repo_top: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "--no-optional-locks", *args],
            cwd=repo_top, capture_output=True, text=True, errors="replace", timeout=GIT_CMD_TIMEOUT, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"提取 git diff 失败（{type(exc).__name__}）") from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise ValueError(detail.splitlines()[-1][:240] if detail else f"git diff 退出码 {proc.returncode}")
    return proc.stdout


def _split_nul_paths(raw: str) -> list[str]:
    out: list[str] = []
    for item in raw.split("\x00"):
        cleaned = item.lstrip("\r\n")
        if cleaned:
            out.append(cleaned)
    return out


def collect_sanitized_diff_ex(
    repo_top: Path,
    range_info: dict[str, Any],
    *,
    max_chars: int = MAX_DIFF_CHARS,
) -> tuple[str, bool, list[str], bool]:
    """Collect diff text for ``range_info`` using NUL-delimited literal paths so non-ASCII/spaced filenames are never
    dropped, excluding sensitive files and returning ``(diff_text, truncated, skipped_sensitive, diff_incomplete)``."""
    base_commit = str(range_info.get("base_commit") or "")
    heads = list(range_info.get("head_commits") or ())
    linear = bool(range_info.get("linear"))
    skipped: list[str] = []
    chunks: list[str] = []
    incomplete = False

    if linear and base_commit and heads:
        names_out = _git_raw_diff(["diff", "--name-only", "-z", f"{base_commit}..{heads[-1]}"], repo_top)
        all_files = _split_nul_paths(names_out)
        safe_files: list[str] = []
        for path in all_files:
            if is_sensitive_path(path):
                skipped.append(path)
            else:
                safe_files.append(path)
        if safe_files:
            body = _git_raw_diff(
                ["--literal-pathspecs", "diff", f"{base_commit}..{heads[-1]}", "--", *safe_files],
                repo_top,
            )
            if not body.strip():
                incomplete = True
            else:
                chunks.append(body)
    else:
        for sha in heads:
            names_out = _git_raw_diff(["show", "--name-only", "-z", "--pretty=format:", sha], repo_top)
            all_files = _split_nul_paths(names_out)
            safe_files = []
            for path in all_files:
                if is_sensitive_path(path):
                    if path not in skipped:
                        skipped.append(path)
                else:
                    safe_files.append(path)
            header = _git_raw_diff(["show", "--stat", "--no-patch", sha], repo_top).strip()
            body = (
                _git_raw_diff(["--literal-pathspecs", "show", "--pretty=format:", sha, "--", *safe_files], repo_top)
                if safe_files else ""
            )
            if safe_files and not body.strip():
                incomplete = True
            chunks.append(f"=== Commit {sha[:12]} ===\n{header}\n{body}".strip())

    combined = "\n\n".join(c for c in chunks if c).strip()
    truncated = False
    if len(combined) > max_chars:
        combined = combined[:max_chars] + "\n... [diff 已截断，未覆盖完整改动]"
        truncated = True
    return combined, truncated, skipped, incomplete


def collect_sanitized_diff(
    repo_top: Path,
    range_info: dict[str, Any],
    *,
    max_chars: int = MAX_DIFF_CHARS,
) -> tuple[str, bool, list[str]]:
    """Collect diff text for ``range_info``, excluding sensitive files and flagging truncation."""
    combined, truncated, skipped, _ = collect_sanitized_diff_ex(repo_top, range_info, max_chars=max_chars)
    return combined, truncated, skipped


def build_step1_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Construct a whitelisted environment for Step 1 acceptance commands, stripping API keys/tokens/secrets."""
    source = os.environ if base_env is None else base_env
    safe: dict[str, str] = {}
    for key in SAFE_ENV_KEYS:
        val = source.get(key)
        if val is not None:
            safe[key] = str(val)
    safe.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    safe["CI"] = "1"
    safe["COVEY_REVIEW_STEP1"] = "1"
    safe["PYTHONDONTWRITEBYTECODE"] = "1"
    return safe


def _tail_text(path: Path, max_chars: int = STEP1_LOG_EXCERPT_CHARS) -> str:
    try:
        data = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if len(data) <= max_chars:
        return data
    return "... [日志前段已省略]\n" + data[-max_chars:]


def _kill_process_group(proc: subprocess.Popen) -> None:
    if hasattr(os, "killpg") and hasattr(signal, "SIGKILL"):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run_step1_check(
    state_dir: Path,
    repo_top: Path,
    *,
    base_commit: str,
    head_commit: str,
    check_cfg: dict[str, Any],
    log_path: Path,
    review_id: str,
    worktree_base: Path | None = None,
) -> dict[str, Any]:
    """Run the registered acceptance command in a fresh temporary detached worktree with a whitelisted environment.

    Always removes the temporary worktree on exit (only if owned by this invocation) and verifies ``git status`` after
    the command finishes so source-modifying checks are detected. Never holds ``LOCK`` or ``topic_lock``.
    """
    cmd_str = workspace_checks.format_command(str(check_cfg["cmd"]), base=base_commit, head=head_commit)
    timeout = int(check_cfg.get("timeout") or workspace_checks.DEFAULT_TIMEOUT)
    raw_ba = check_cfg.get("baseline_aware", False)
    baseline_aware = raw_ba if isinstance(raw_ba, bool) else False
    root_dir = Path(worktree_base) if worktree_base is not None else workspaces.worktree_root()
    ensure_private_dir(log_path.parent)

    safe_prefix = re.sub(r"[^A-Za-z0-9_-]", "_", str(review_id))[:48] or "rev"
    owned_sandbox: Path | None = None
    dest: Path | None = None
    git_started = False
    dirty_after = False
    timed_out = False
    exit_code: int | None = None
    error_note = ""
    started = time.time()

    with run_dir.inflight_intent(
        state_dir,
        kind="project_review_worktree",
        key=review_id,
        detail=str(root_dir / f"review-{safe_prefix}"),
        meta={"repo_top": str(repo_top), "head": head_commit},
        allow_uncertain=True,
    ) as intent:
        if intent is None:
            return {
                "executed": False,
                "skipped": False,
                "error": "Bridge 正在等待重启闸门，未能创建复核临时 worktree",
                "cmd": cmd_str,
                "exit_code": None,
                "timed_out": False,
                "dirty_after": False,
                "baseline_aware": baseline_aware,
                "log_path": str(log_path),
                "excerpt": "",
                "duration_s": 0.0,
            }
        try:
            root_dir.mkdir(parents=True, exist_ok=True)
            # Atomically allocate a private parent directory owned exclusively by this invocation (O_CREAT|O_EXCL),
            # eliminating any TOCTOU collision with pre-existing or concurrent sibling directories.
            owned_sandbox = Path(tempfile.mkdtemp(prefix=f"review-{safe_prefix}-", dir=str(root_dir)))
            dest = owned_sandbox / "checkout"
            intent.mark_io_started()
            git_started = True
            workspaces._git(
                "-c", "checkout.workers=8", "worktree", "add", "--detach", str(dest), head_commit,
                cwd=repo_top, timeout=WORKTREE_ADD_TIMEOUT,
            )

            shell_bin = "/bin/bash" if Path("/bin/bash").is_file() else "/bin/sh"
            safe_env = build_step1_env()
            with open(log_path, "wb") as log_fp:
                proc = subprocess.Popen(
                    [shell_bin, "-c", cmd_str],
                    cwd=str(dest),
                    env=safe_env,
                    stdout=log_fp,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                try:
                    exit_code = int(proc.wait(timeout=timeout))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    _kill_process_group(proc)
                    proc.wait()
                    log_fp.write(f"\n[COVEY_REVIEW_TIMEOUT] 命令超过 {timeout}s 已按进程组强杀\n".encode("utf-8"))
                except BaseException:
                    _kill_process_group(proc)
                    proc.wait()
                    raise

            try:
                status_out = _git_output("status", "--porcelain", cwd=dest, timeout=min(GIT_CMD_TIMEOUT, 20))
                dirty_after = bool(status_out.strip())
            except ValueError:
                dirty_after = True
        except Exception as exc:  # noqa: BLE001 - capture setup/run error for structured Step 1 record
            error_note = f"{type(exc).__name__}: {exc}"
        finally:
            if owned_sandbox is not None:
                if git_started and dest is not None:
                    workspaces.remove_topic_worktree(
                        repo_top, dest, "", force=True, remove_dest=True, remove_branch=False, timeout=60,
                    )
                shutil.rmtree(owned_sandbox, ignore_errors=True)

    return {
        "executed": not bool(error_note),
        "skipped": False,
        "error": error_note,
        "cmd": cmd_str,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "dirty_after": dirty_after,
        "baseline_aware": baseline_aware,
        "log_path": str(log_path),
        "excerpt": _tail_text(log_path),
        "duration_s": round(max(0.0, time.time() - started), 2),
    }


REVIEW_SYSTEM = (
    "你是独立代码复核模型（只读审查，禁止修改任何文件或执行外部命令）。"
    "请严格依据提供的目标、代码 diff 与自动验收日志做判断，只输出一个 JSON 对象，不要夹带多余解释。\n"
    "输出格式（合法 JSON）：\n"
    "{\n"
    '  "verdict": "pass | blocked | to_verify | static_only",\n'
    '  "summary": "一句话核心结论（≤120字）",\n'
    '  "blockers": [{"title": "阻断项标题", "evidence": "文件:行号 或 命令报错证据", "detail": "影响与修法"}],\n'
    '  "to_verify": ["需进一步核实的项"],\n'
    '  "dropped": ["缺少代码或命令证据、已丢弃的猜测项"]\n'
    "}\n"
    "规则：\n"
    "1. 每条 blockers 必须附具体文件路径/行号或 Step 1 命令输出证据；无证据的猜想归入 to_verify 或 dropped。\n"
    "2. 若 diff 被截断或未跑仓库验收命令，不得给 pass。\n"
    "3. 若发现真实缺陷、安全隐患、数据丢失或锁序违规，判 blocked 并给证据。"
)


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    text = str(raw_text or "").strip()
    if not text:
        return None
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    candidates = [*fenced, text]
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(text[first_brace:last_brace + 1])
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def parse_review_output(raw_text: str) -> dict[str, Any] | None:
    """Strictly parse reviewer model output; returns ``None`` if malformed or verdict is invalid."""
    obj = _extract_json_object(raw_text)
    if not isinstance(obj, dict):
        return None
    verdict = str(obj.get("verdict") or "").strip().lower()
    if verdict not in ("pass", "blocked", "to_verify", "static_only"):
        return None

    def _norm_blockers(items) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        if not isinstance(items, list):
            return out
        for row in items[:12]:
            if isinstance(row, dict):
                title = cut(str(row.get("title") or row.get("detail") or "").strip(), 120)
                evidence = cut(str(row.get("evidence") or "").strip(), 200)
                detail = cut(str(row.get("detail") or "").strip(), 300)
                if title or detail:
                    out.append({"title": title or detail[:60], "evidence": evidence, "detail": detail})
            elif isinstance(row, str) and row.strip():
                out.append({"title": cut(row.strip(), 120), "evidence": "", "detail": cut(row.strip(), 300)})
        return out

    def _norm_strings(items) -> list[str]:
        if not isinstance(items, list):
            return []
        out: list[str] = []
        for row in items[:12]:
            if isinstance(row, dict):
                txt = str(row.get("title") or row.get("detail") or row.get("item") or "").strip()
            else:
                txt = str(row or "").strip()
            if txt:
                out.append(cut(txt, 200))
        return out

    return {
        "verdict": verdict,
        "summary": cut(str(obj.get("summary") or "").strip(), 200),
        "blockers": _norm_blockers(obj.get("blockers")),
        "to_verify": _norm_strings(obj.get("to_verify")),
        "dropped": _norm_strings(obj.get("dropped")),
    }


def apply_verdict_caps(
    parsed: dict[str, Any],
    *,
    has_check_cmd: bool,
    linear: bool,
    diff_truncated: bool,
    step1: dict[str, Any],
    diff_incomplete: bool = False,
) -> tuple[str, list[str]]:
    """Enforce deterministic verdict ceilings so model optimism cannot bypass missing checks, truncation or Step 1 failures."""
    verdict = str(parsed.get("verdict") or "unavailable")
    reasons: list[str] = []

    step1_executed = bool(step1.get("executed"))
    step1_error = bool(step1.get("error"))
    step1_timed_out = bool(step1.get("timed_out"))
    step1_dirty = bool(step1.get("dirty_after"))
    step1_exit = step1.get("exit_code")
    raw_ba = step1.get("baseline_aware", False)
    baseline_aware = raw_ba if isinstance(raw_ba, bool) else False
    step1_failed = step1_executed and (step1_timed_out or (step1_exit is not None and int(step1_exit) != 0))

    if not has_check_cmd:
        if verdict == "pass":
            verdict = "static_only"
        reasons.append("仓库未登记验收命令，结论上限为 static_only")
    elif not linear:
        if verdict == "pass":
            verdict = "static_only"
        reasons.append("交付包含非同线提交，结论上限为 static_only")

    if diff_incomplete and verdict == "pass":
        verdict = "to_verify"
        reasons.append("可审文件非空但 diff 提取不完整，禁止判 pass，降为 to_verify")

    if diff_truncated and verdict == "pass":
        verdict = "to_verify"
        reasons.append("diff 已截断，禁止判 pass，降为 to_verify")

    if step1_error:
        if verdict == "pass":
            verdict = "to_verify"
        reasons.append("Step 1 隔离执行异常，禁止判 pass")

    if step1_dirty:
        if verdict == "pass":
            verdict = "to_verify"
        reasons.append("Step 1 验收命令修改了工作区文件，禁止判 pass")

    if step1_failed:
        if not baseline_aware:
            if verdict in ("pass", "blocked"):
                verdict = "to_verify"
            reasons.append("Step 1 命令失败但仓库未声明自带基线比对，降为 to_verify")
        else:
            if verdict == "pass":
                verdict = "blocked"
                reasons.append("Step 1 基线比对命令失败，禁止判 pass，转为 blocked")

    return verdict, reasons


def _reviewer_health(state_dir: Path, harness: str, model: str) -> tuple[bool, int, int, float]:
    """Return ``(excluded, tier, stale_rank, freshness_sort)`` for reviewer candidate ordering.

    Tiers: ``healthy`` (0) > ``unknown`` (1) > ``half_open`` (2) > ``degraded`` (3); ``cooldown`` is excluded.
    Compatible with unit tests that mock ``model_health.is_cooling_down`` to return ``(False, 0)``.
    """
    cooling, info = model_health.is_cooling_down(state_dir, harness, model)
    if cooling:
        return True, 99, 1, 0.0
    if not isinstance(info, dict):
        return False, _HEALTH_TIER["unknown"], 0, 0.0
    hstate = str(info.get("health_state") or "unknown").strip().lower()
    if hstate == "cooldown":
        return True, 99, 1, 0.0
    tier = _HEALTH_TIER.get(hstate, _HEALTH_TIER["unknown"])
    if hstate == "healthy":
        stale_rank = 1 if info.get("stale") else 0
        checked = float(info.get("checked_at") or 0.0)
        return False, tier, stale_rank, -checked
    return False, tier, 0, 0.0


def pick_reviewers(
    env,
    state_dir: Path,
    *,
    author_harness: str,
    author_model: str,
    max_count: int = MAX_REVIEWER_CANDIDATES,
) -> tuple[list[dict[str, str]], bool, str]:
    """Select an ordered list of healthy cross-vendor reviewer candidates (up to ``max_count``).

    Ordering within cross-vendor candidates:
      1. Health tier: ``healthy`` > ``unknown`` > ``half_open`` > ``degraded`` (``cooldown`` excluded).
      2. Different Harness from author before same Harness.
      3. Freshness (non-stale and newer ``checked_at`` first for ``healthy``), then original catalog order.
    Falls back to same-vendor candidates only when no non-cooling cross-vendor candidate exists.
    """
    hooks = _hooks()
    list_catalog = hooks.get("list_catalog")
    pick_models = hooks.get("pick_models")
    model_family = hooks.get("model_family")
    if env is None or not callable(list_catalog) or not callable(pick_models) or not callable(model_family):
        return [], False, "未挂载运行时模型目录"

    try:
        catalog = list_catalog(env)
    except Exception as exc:  # noqa: BLE001
        return [], False, f"获取模型目录失败（{type(exc).__name__}）"
    if not catalog:
        return [], False, "可用模型目录为空"

    limit = max(1, int(max_count or MAX_REVIEWER_CANDIDATES))
    author_h = str(author_harness or "").strip().lower()
    author_mid = str(author_model or "").strip().lower()
    author_key = f"{author_harness}:{author_model}" if (author_harness and author_model) else ""
    author_family = str(model_family(
        author_key, {"harness": author_harness, "model": author_model}
    ) or "").strip().lower() if (author_harness or author_model) else ""

    cross_rows: list[tuple[tuple[Any, ...], dict[str, str]]] = []
    same_rows: list[tuple[tuple[Any, ...], dict[str, str]]] = []
    for idx, (key, raw_entry) in enumerate(catalog.items()):
        entry = raw_entry if isinstance(raw_entry, dict) else {}
        h = str(harness_of(key, entry) or "").strip().lower()
        mid = str(entry.get("model") or key.partition(":")[2]).strip()
        excluded, tier, stale_rank, freshness = _reviewer_health(state_dir, h, mid)
        if excluded:
            continue
        fam = str(model_family(key, entry) or "").strip().lower()
        same_harness = 1 if (author_h and h == author_h) else 0
        info = {"key": key, "harness": h, "model": mid, "family": fam}
        if key != author_key and (not author_family or fam != author_family):
            cross_rows.append(((tier, same_harness, stale_rank, freshness, idx), info))
        else:
            cand_mid = mid.lower()
            if key != author_key and (not author_mid or cand_mid != author_mid):
                same_model_tier = 0
            elif key != author_key:
                same_model_tier = 1
            else:
                same_model_tier = 2
            same_rows.append(((same_model_tier, tier, same_harness, stale_rank, freshness, idx), info))

    if cross_rows:
        cross_rows.sort(key=lambda item: item[0])
        return [item[1] for item in cross_rows[:limit]], False, ""

    if not same_rows:
        return [], False, "无可用健康复核模型"

    same_rows.sort(key=lambda item: item[0])
    degraded = bool(author_family)
    note = f"无异厂商健康模型（排除 {author_family}），已降级同厂商复核" if degraded else ""
    return [item[1] for item in same_rows[:limit]], degraded, note


def pick_reviewer(
    env,
    state_dir: Path,
    *,
    author_harness: str,
    author_model: str,
) -> tuple[dict[str, str] | None, bool, str]:
    """Select one healthy cross-vendor reviewer model; returns ``(picked_info, degraded_same_family, note)``."""
    candidates, degraded, note = pick_reviewers(
        env, state_dir, author_harness=author_harness, author_model=author_model, max_count=1,
    )
    return (candidates[0] if candidates else None), degraded, note


def build_review_prompt(
    *,
    project_name: str,
    project_goal: str,
    topic_display: str,
    delivery: dict[str, Any],
    range_info: dict[str, Any],
    step1: dict[str, Any],
    diff_text: str,
    diff_truncated: bool,
    skipped_sensitive: list[str],
    diff_incomplete: bool = False,
) -> str:
    lines = [
        f"# 独立复核输入 — {topic_display}",
        f"- 所属专项：{project_name or '（无）'}",
        f"- 专项目标：{cut(project_goal, 400) or '（未填写）'}",
        f"- 交付提交：{', '.join(range_info.get('head_commits') or ())}",
        f"- 起点提交：{range_info.get('base_commit') or '（无）'}（来源：{range_info.get('base_source') or '未知'}；同线：{'是' if range_info.get('linear') else '否'}）",
    ]
    if delivery.get("verified"):
        lines.append(f"- 开发者自述验证：{cut(str(delivery['verified']), 300)}")
    lines.append("")
    lines.append("## Step 1 隔离验收命令结果")
    if step1.get("skipped"):
        lines.append(f"- 状态：已跳过（{step1.get('reason') or '未配置验收命令'}）")
    elif step1.get("error"):
        lines.append(f"- 状态：执行异常（{step1.get('error')}）")
    else:
        lines.append(f"- 命令：`{step1.get('cmd')}`")
        lines.append(
            f"- 退出码：{step1.get('exit_code')}｜超时：{'是' if step1.get('timed_out') else '否'}"
            f"｜命令改脏工作区：{'是' if step1.get('dirty_after') else '否'}"
            f"｜自带基线比对：{'是' if step1.get('baseline_aware') else '否'}"
            f"｜耗时：{step1.get('duration_s')}s"
        )
        excerpt = str(step1.get("excerpt") or "").strip()
        if excerpt:
            lines.append("```text\n" + excerpt + "\n```")
    lines.append("")
    lines.append("## 代码 Diff")
    if skipped_sensitive:
        lines.append(f"- 已过滤敏感文件（未纳入 diff）：{', '.join(skipped_sensitive)}")
    if diff_incomplete:
        lines.append("- 注意：存在可审文件但 diff 提取不完整（禁止判 pass）。")
    if diff_truncated:
        lines.append("- 注意：diff 已截断（禁止判 pass）。")
    lines.append("```diff\n" + (diff_text or "(empty diff)") + "\n```")
    return "\n".join(lines)


def run_step2_review(
    env,
    state_dir: Path,
    topic_id: str,
    repo_top: Path,
    *,
    project_name: str,
    project_goal: str,
    topic_display: str,
    author_harness: str,
    author_model: str,
    delivery: dict[str, Any],
    range_info: dict[str, Any],
    has_check_cmd: bool,
    step1: dict[str, Any],
    diff_text: str,
    diff_truncated: bool,
    skipped_sensitive: list[str],
    diff_incomplete: bool = False,
) -> dict[str, Any]:
    """Execute Step 2 cross-vendor read-only review with redaction guard and strict verdict caps."""
    try:
        council_shared.check_redaction(state_dir, topic_id, "独立复核")
    except ValueError as exc:
        return {
            "reviewer": "",
            "verdict": "unavailable",
            "reason": str(exc),
            "degraded_same_family": False,
            "cap_reasons": [],
            "summary": "",
            "blockers": [],
            "to_verify": [],
            "dropped": [],
        }

    candidates, degraded, pick_note = pick_reviewers(
        env, state_dir, author_harness=author_harness, author_model=author_model, max_count=MAX_REVIEWER_CANDIDATES,
    )
    if not candidates:
        return {
            "reviewer": "",
            "verdict": "unavailable",
            "reason": pick_note or "无可用复核模型",
            "degraded_same_family": False,
            "cap_reasons": [],
            "summary": "",
            "blockers": [],
            "to_verify": [],
            "dropped": [],
        }

    ask_model = _hooks().get("ask_model")
    if not callable(ask_model):
        return {
            "reviewer": candidates[0]["key"],
            "verdict": "unavailable",
            "reason": "未挂载复核模型调用接口",
            "degraded_same_family": degraded,
            "degrade_note": pick_note,
            "cap_reasons": [],
            "summary": "",
            "blockers": [],
            "to_verify": [],
            "dropped": [],
        }

    prompt = build_review_prompt(
        project_name=project_name,
        project_goal=project_goal,
        topic_display=topic_display,
        delivery=delivery,
        range_info=range_info,
        step1=step1,
        diff_text=diff_text,
        diff_truncated=diff_truncated,
        skipped_sensitive=skipped_sensitive,
        diff_incomplete=diff_incomplete,
    )

    tried_failures: list[dict[str, str]] = []
    picked: dict[str, str] | None = None
    raw_out = ""
    for cand in candidates[:MAX_REVIEWER_CANDIDATES]:
        # Re-check topic redaction right before EACH outbound model call (outside any lock) so toggling
        # redaction on while loading catalogs or between fallback attempts still blocks outbound calls.
        try:
            council_shared.check_redaction(state_dir, topic_id, "独立复核")
        except ValueError as exc:
            res: dict[str, Any] = {
                "reviewer": cand["key"],
                "verdict": "unavailable",
                "reason": str(exc),
                "degraded_same_family": degraded,
                "degrade_note": pick_note,
                "cap_reasons": [],
                "summary": "",
                "blockers": [],
                "to_verify": [],
                "dropped": [],
            }
            if tried_failures:
                res["tried_failures"] = tried_failures
            return res

        try:
            ok, out_text, err_code = ask_model(
                env,
                state_dir,
                cand["harness"],
                cand["model"],
                REVIEW_SYSTEM,
                prompt,
                workdir=repo_top,
                timeout=STEP2_TIMEOUT,
                hard_read_only=True,
            )
        except Exception as exc:  # noqa: BLE001
            tried_failures.append({
                "reviewer": cand["key"],
                "error": type(exc).__name__,
                "reason": f"复核模型调用异常（{type(exc).__name__}）",
            })
            continue

        if not ok or not str(out_text or "").strip():
            err_label = str(err_code or "empty_output")
            tried_failures.append({
                "reviewer": cand["key"],
                "error": err_label,
                "reason": f"复核模型未返回结果（{council_shared.human_error(err_code)}）",
            })
            continue

        picked = cand
        raw_out = str(out_text)
        break

    if picked is None:
        last = tried_failures[-1]
        reason = (
            last["reason"]
            if len(tried_failures) == 1
            else f"已依次尝试 {len(tried_failures)} 个复核候选均失败；末次：{last['reason']}"
        )
        return {
            "reviewer": last["reviewer"],
            "verdict": "unavailable",
            "reason": reason,
            "degraded_same_family": degraded,
            "degrade_note": pick_note,
            "tried_failures": tried_failures,
            "cap_reasons": [],
            "summary": "",
            "blockers": [],
            "to_verify": [],
            "dropped": [],
        }

    parsed = parse_review_output(raw_out)
    if parsed is None:
        bad_res: dict[str, Any] = {
            "reviewer": picked["key"],
            "verdict": "unavailable",
            "reason": "复核模型输出无法解析为合法结论",
            "degraded_same_family": degraded,
            "degrade_note": pick_note,
            "cap_reasons": [],
            "summary": "",
            "blockers": [],
            "to_verify": [],
            "dropped": [],
            "raw_excerpt": cut(str(raw_out).strip(), 600),
        }
        if tried_failures:
            bad_res["tried_failures"] = tried_failures
        return bad_res

    final_verdict, cap_reasons = apply_verdict_caps(
        parsed,
        has_check_cmd=has_check_cmd,
        linear=bool(range_info.get("linear")),
        diff_truncated=diff_truncated,
        step1=step1,
        diff_incomplete=diff_incomplete,
    )
    ok_res: dict[str, Any] = {
        "reviewer": picked["key"],
        "verdict": final_verdict,
        "raw_verdict": parsed["verdict"],
        "reason": "",
        "degraded_same_family": degraded,
        "degrade_note": pick_note,
        "cap_reasons": cap_reasons,
        "summary": parsed["summary"],
        "blockers": parsed["blockers"],
        "to_verify": parsed["to_verify"],
        "dropped": parsed["dropped"],
    }
    if tried_failures:
        ok_res["tried_failures"] = tried_failures
    return ok_res


def write_review_report(state_dir: Path, topic_id: str, review: dict[str, Any]) -> Path:
    """Persist full markdown report under ``<state>/topics/<tid>/reviews/<review_id>.md``."""
    path = report_path(state_dir, topic_id, str(review["id"]))
    ensure_private_dir(path.parent)
    step1 = review.get("step1") or {}
    step2 = review.get("step2") or {}
    verdict = str(step2.get("verdict") or "unavailable")
    lines = [
        f"# 独立复核报告 {review['id']}",
        "",
        f"- 话题：{topic_label(state_dir, topic_id) or topic_id}",
        f"- 任务键：`{review.get('job_key')}`（第 {review.get('round', 1)} 轮）",
        f"- 结论：**{VERDICT_ZH.get(verdict, verdict)}**（`{verdict}`）",
        f"- 复核模型：`{step2.get('reviewer') or '无'}`"
        + ("（同厂商降级）" if step2.get("degraded_same_family") else ""),
        f"- 提交范围：`{review.get('base_commit') or '无'}` .. `{', '.join(review.get('head_commits') or ())}`",
        f"- diff 截断：{'是' if review.get('diff_truncated') else '否'}",
    ]
    if step2.get("reason"):
        lines.append(f"- 不可用原因：{step2['reason']}")
    if step2.get("degrade_note"):
        lines.append(f"- 选型说明：{step2['degrade_note']}")
    if step2.get("tried_failures"):
        failed_parts = [
            f"`{item.get('reviewer') or ''}`（{item.get('error') or item.get('reason') or '失败'}）"
            for item in step2["tried_failures"]
            if isinstance(item, dict)
        ]
        if failed_parts:
            lines.append("- 已试失败路由：" + "；".join(failed_parts))
    if step2.get("cap_reasons"):
        lines.append("- 结论约束：" + "；".join(str(r) for r in step2["cap_reasons"]))
    if step2.get("summary"):
        lines.extend(["", "## 摘要", str(step2["summary"])])

    lines.extend(["", "## Step 1 验收命令"])
    if step1.get("skipped"):
        lines.append(f"跳过：{step1.get('reason') or ''}")
    elif step1.get("error"):
        lines.append(f"执行异常：{step1['error']}")
    else:
        lines.append(f"- 命令：`{step1.get('cmd')}`")
        lines.append(f"- 退出码：{step1.get('exit_code')}｜超时：{step1.get('timed_out')}｜脏工作区：{step1.get('dirty_after')}")
        if step1.get("log_path"):
            lines.append(f"- 日志：`{step1['log_path']}`")

    blockers = step2.get("blockers") or []
    lines.extend(["", f"## 阻断项（{len(blockers)}）"])
    if not blockers:
        lines.append("无。")
    else:
        for idx, b in enumerate(blockers, 1):
            lines.append(f"{idx}. **{b.get('title') or ''}** — 证据：`{b.get('evidence') or '无'}`；{b.get('detail') or ''}")

    to_verify = step2.get("to_verify") or []
    if to_verify:
        lines.extend(["", "## 待核实"])
        for item in to_verify:
            lines.append(f"- {item}")

    dropped = step2.get("dropped") or []
    if dropped:
        lines.extend(["", "## 已丢弃（缺证据）"])
        for item in dropped:
            lines.append(f"- {item}")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _format_receipt_text(state_dir: Path, topic_id: str, review: dict[str, Any]) -> str:
    label = topic_label(state_dir, topic_id) or topic_id[:8]
    jid = review.get("job_id")
    step2 = review.get("step2") or {}
    verdict = str(step2.get("verdict") or "unavailable")
    verdict_label = VERDICT_ZH.get(verdict, verdict)
    blockers = step2.get("blockers") or []
    head = f"{label} 的任务 #{jid} 独立复核{verdict_label}（{verdict}）" if jid else f"{label} 独立复核{verdict_label}（{verdict}）"

    parts: list[str] = []
    if blockers:
        first_b = blockers[0]
        b_title = cut(str(first_b.get("title") or first_b.get("detail") or ""), 80)
        b_ev = cut(str(first_b.get("evidence") or ""), 60)
        parts.append(f"阻断 {len(blockers)} 项，首条：{b_title}" + (f"（{b_ev}）" if b_ev else ""))
    else:
        parts.append("阻断 0 项")
    if step2.get("reason"):
        parts.append(cut(str(step2["reason"]), 80))
    elif step2.get("summary"):
        parts.append(cut(str(step2["summary"]), 80))
    if step2.get("degraded_same_family"):
        parts.append("同厂商降级")
    if step2.get("cap_reasons"):
        parts.append(cut(str(step2["cap_reasons"][0]), 60))
    if review.get("report_pending") and not review.get("report_path"):
        tail = "报告待补写（写入临时失败）"
    else:
        rpath = str(review.get("report_path") or report_path(state_dir, topic_id, str(review["id"])))
        tail = f"报告：{rpath}"
    body = "；".join(p for p in parts if p)
    budget = project_lead.RECEIPT_CHARS - len(head) - len(tail) - 4
    if budget > 20:
        text = f"{head}：{cut(body, budget)}；{tail}"
    else:
        text = f"{head}；{tail}"
    return cut(" ".join(text.split()), project_lead.RECEIPT_CHARS)


def _try_write_report(state: Path, topic_id: str, review: dict[str, Any]) -> bool:
    """Best-effort local markdown report write; marks ``report_pending`` on OSError without blocking convergence."""
    try:
        rpath = write_review_report(state, topic_id, review)
    except OSError as exc:
        review["report_path"] = ""
        review["report_pending"] = True
        review["report_error"] = cut(f"{type(exc).__name__}: {exc}", 200)
        return False
    review["report_path"] = str(rpath)
    review["report_pending"] = False
    review.pop("report_error", None)
    return True


def _safe_receipt_id(review: dict[str, Any], review_id: str) -> str:
    existing = str(review.get("receipt_id") or "").strip()
    if existing and re.fullmatch(r"[A-Za-z0-9_-]+", existing):
        return existing[:64]
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(review_id))[:64] or "rev"


def _inbox_has_receipt(state: Path, project_id: str, receipt_id: str) -> bool:
    if not project_id or not projects.valid_id(project_id) or not receipt_id:
        return False
    return (project_lead.inbox_dir(state, project_id) / f"{receipt_id}.json").is_file()


def _read_topic_owner_strict(state: Path, topic_id: str):
    """Distinguish a confirmed missing/detached topic from a transient topic.json read failure.

    Parses ownership directly from the single ``read_json(tpath)`` snapshot (never re-reading ``topic.json`` via
    ``projects.topic_project``) so a transient second read failure can never misclassify a live member as detached.
    Returns ``(state_tag, owner)`` where ``state_tag`` is ``'member'``, ``'detached'``, ``'missing'``, or ``'transient'``.
    """
    tpath = topic_file(state, topic_id)
    try:
        raw = read_json(tpath)
    except FileNotFoundError:
        return "missing", None
    except (OSError, ValueError):
        return "transient", None
    if not isinstance(raw, dict):
        return "transient", None
    proj = raw.get("project")
    if not isinstance(proj, dict):
        return "detached", None
    pid = proj.get("id")
    role = proj.get("role")
    if not projects.valid_id(pid) or role not in projects.ROLES or role != projects.MEMBER:
        return "detached", None
    return "member", projects.TopicProject(str(pid), str(role), str(raw.get("chat_id") or ""))


def _inbox_has_job_thread_end(state: Path, project_id: str, job_key_value: str) -> bool:
    """Whether ``project_id``'s inbox already has a ``thread_end`` or ``lead_request`` receipt for ``job_key_value``."""
    if not project_id or not projects.valid_id(project_id) or not job_key_value:
        return False
    if project_lead.has_lead_request(state, project_id, job_key_value):
        return True
    for item in project_lead.inbox_items(state, project_id):
        if item.get("kind") == "thread_end" and str(item.get("source_job_key") or "") == str(job_key_value):
            return True
    return False


def _read_project_strict(state: Path, project_id: str) -> tuple[str, dict[str, Any] | None]:
    """Return ``('ok', record)``, ``('missing', None)``, or ``('transient', None)`` for ``project_id``'s record."""
    if not projects.valid_id(project_id):
        return "missing", None
    rpath = projects.record_path(state, project_id)
    try:
        raw = read_json(rpath)
    except FileNotFoundError:
        return "missing", None
    except (OSError, ValueError):
        return "transient", None
    if isinstance(raw, dict) and raw.get("id"):
        return "ok", raw
    return "transient", None


def emit_review_receipt(state_dir: str | Path, topic_id: str, review_id: str, *, log=None) -> bool:
    """Atomically emit the review summary receipt to the topic's CURRENT owning project.

    Strictly follows lock order ``topic_lock`` → ``projects.lock_records`` with zero network/git I/O inside locks.
    Only operates on finalized (``status == 'done'``) records so a running review can never emit a premature receipt.
    Uses a write-ahead target project id so a failure between inbox write and marking ``sent`` never double-delivers
    after a subsequent cross-project move, and keeps ``receipt='pending'`` on transient read failures for safe retry.
    """
    state = Path(state_dir)
    with topic_lock(_topic_ctx(state, topic_id)):
        rstate, review = _read_review_strict(review_path(state, topic_id, review_id))
        if rstate != "ok" or review is None:
            return False
        if review.get("status") != "done":
            return False
        if review.get("report_pending"):
            if _try_write_report(state, topic_id, review):
                review["updated_at"] = time.time()
                save_review(state, topic_id, review)
        if review.get("receipt") == "sent":
            return False

        safe_rid = _safe_receipt_id(review, review_id)
        prev_pid = str(review.get("receipt_target_project_id") or "").strip()
        if prev_pid and projects.valid_id(prev_pid):
            with projects.lock_records(state, prev_pid):
                if _inbox_has_receipt(state, prev_pid, safe_rid):
                    review["receipt"] = "sent"
                    review["receipt_project_id"] = prev_pid
                    review["receipt_disposition"] = "already_in_inbox"
                    review["updated_at"] = time.time()
                    save_review(state, topic_id, review)
                    return False

        owner_state, owner = _read_topic_owner_strict(state, topic_id)
        if owner_state == "transient":
            if callable(log):
                log(f"project review receipt deferred review={review_id}: transient topic read error")
            return False
        if owner_state in ("missing", "detached") or owner is None:
            review["receipt"] = "sent"
            review["receipt_project_id"] = ""
            review["receipt_disposition"] = "topic_missing" if owner_state == "missing" else "detached"
            review["updated_at"] = time.time()
            save_review(state, topic_id, review)
            return False

        job_key = str(review.get("job_key") or "")
        text = _format_receipt_text(state, topic_id, review)
        # Write-ahead target registration before touching the project's inbox.
        review["receipt_id"] = safe_rid
        review["receipt_target_project_id"] = owner.id
        review["updated_at"] = time.time()
        save_review(state, topic_id, review)

        emitted = False
        with projects.lock_records(state, owner.id):
            latest_state, latest_owner = _read_topic_owner_strict(state, topic_id)
            if latest_state != "member" or latest_owner is None or latest_owner.id != owner.id:
                return False
            proj_state, _ = _read_project_strict(state, owner.id)
            if proj_state == "transient":
                if callable(log):
                    log(f"project review receipt deferred review={review_id}: transient project read error")
                return False
            if proj_state == "missing":
                review["receipt"] = "sent"
                review["receipt_project_id"] = ""
                review["receipt_disposition"] = "project_missing"
                review["updated_at"] = time.time()
                save_review(state, topic_id, review)
                return False

            if _inbox_has_receipt(state, owner.id, safe_rid):
                disposition = "already_in_inbox"
            elif job_key and project_lead.has_lead_request(state, owner.id, job_key):
                disposition = "covered_by_lead_request"
                if callable(log):
                    log(f"project review receipt deduped review={review_id}: covered by lead_request")
            elif job_key and _inbox_has_job_thread_end(state, owner.id, job_key):
                disposition = "already_in_inbox"
                if callable(log):
                    log(f"project review receipt deduped review={review_id}: job thread_end already in inbox")
            else:
                project_lead.add_receipt(
                    state,
                    owner.id,
                    "thread_end",
                    text,
                    thread=topic_id,
                    receipt_id=safe_rid,
                    outcome="done",
                    source_job_key=job_key,
                )
                disposition = "delivered"
                emitted = True
            review["receipt"] = "sent"
            review["receipt_project_id"] = owner.id
            review["receipt_disposition"] = disposition
            review["updated_at"] = time.time()
            save_review(state, topic_id, review)
        return emitted


def execute_review(
    state_dir: str | Path,
    topic_id: str,
    review_id: str,
    *,
    env=None,
    log=None,
    worktree_base: Path | None = None,
) -> dict[str, Any]:
    """Run Step 1 + Step 2 for a previously registered ``running`` review record and emit its receipt."""
    state = Path(state_dir)
    live_key = (str(topic_id), str(review_id))
    with _ENV_LOCK:
        _LIVE_REVIEWS.add(live_key)

    use_env = attached_env() if env is None else env
    try:
        review = read_review(state, topic_id, review_id)
        if not review:
            return {}
        my_instance = str(review.get("owner_instance") or PROCESS_INSTANCE_ID)
        try:
            tdata = read_object(topic_file(state, topic_id))
            workdir = str(tdata.get("workdir") or "").strip()
            repo_root = workspace_checks.resolve_repo_root(workdir)
            if not repo_root:
                raise ValueError("话题目录不在 Git 仓库中，无法执行独立复核")
            repo_top = Path(repo_root)

            commit_text = str(review.get("commit_text") or "")
            range_info = compute_commit_range(state, repo_top, tdata, commit_text)
            review["base_commit"] = range_info["base_commit"]
            review["base_source"] = range_info["base_source"]
            review["head_commits"] = range_info["head_commits"]
            review["linear"] = range_info["linear"]

            diff_text, diff_truncated, skipped_sensitive, diff_incomplete = collect_sanitized_diff_ex(repo_top, range_info)
            review["diff_truncated"] = diff_truncated
            review["diff_incomplete"] = diff_incomplete
            review["skipped_sensitive"] = skipped_sensitive

            check_cfg = workspace_checks.match_check(state, repo_top)
            has_check_cmd = check_cfg is not None
            if not has_check_cmd:
                step1 = {"executed": False, "skipped": True, "reason": "未登记仓库验收命令"}
            elif not range_info["linear"]:
                step1 = {"executed": False, "skipped": True, "reason": "多提交非同线，按逐提交静态审查"}
            else:
                step1 = run_step1_check(
                    state,
                    repo_top,
                    base_commit=range_info["base_commit"],
                    head_commit=range_info["head_commits"][-1],
                    check_cfg=check_cfg,
                    log_path=step1_log_path(state, topic_id, review_id),
                    review_id=review_id,
                    worktree_base=worktree_base,
                )
            review["step1"] = step1

            owner = projects.topic_project(state, topic_id)
            prec = projects.read_record(state, owner.id) if owner is not None else {}
            project_name = str(prec.get("name") or "") if isinstance(prec, dict) else ""
            project_goal = str(prec.get("goal") or "") if isinstance(prec, dict) else ""
            t_disp = f"{topic_label(state, topic_id) or topic_id[:8]}「{cut(topic_title(state, topic_id), 40)}」"
            author_harness = str(review.get("author_harness") or tdata.get("harness_id") or "")
            author_model = str(review.get("author_model") or tdata.get("model") or "")

            step2 = run_step2_review(
                use_env,
                state,
                topic_id,
                repo_top,
                project_name=project_name,
                project_goal=project_goal,
                topic_display=t_disp,
                author_harness=author_harness,
                author_model=author_model,
                delivery=review.get("delivery") or {},
                range_info=range_info,
                has_check_cmd=has_check_cmd,
                step1=step1,
                diff_text=diff_text,
                diff_truncated=diff_truncated,
                skipped_sensitive=skipped_sensitive,
                diff_incomplete=diff_incomplete,
            )
            review["step2"] = step2
        except Exception as exc:  # noqa: BLE001 - never leave a review stuck in running or silent
            review.setdefault("step1", {"executed": False, "skipped": True, "reason": "前置阶段失败"})
            review["step2"] = {
                "reviewer": "",
                "verdict": "unavailable",
                "reason": f"复核执行失败：{cut(str(exc) or type(exc).__name__, 160)}",
                "degraded_same_family": False,
                "cap_reasons": [],
                "summary": "",
                "blockers": [],
                "to_verify": [],
                "dropped": [],
            }

        committed = False
        rfile = review_path(state, topic_id, review_id)
        for attempt in range(3):
            retry_later = False
            with topic_lock(_topic_ctx(state, topic_id)):
                rstate, cur = _read_review_strict(rfile)
                if rstate == "missing":
                    return {}
                if rstate == "transient" or cur is None:
                    retry_later = True
                else:
                    # Never overwrite a review that was already finalized/delivered (e.g. by recovery).
                    if cur.get("status") == "done" or cur.get("receipt") == "sent":
                        return cur
                    cur_owner = str(cur.get("owner_instance") or "")
                    if cur_owner and my_instance and cur_owner != my_instance:
                        return cur
                    _try_write_report(state, topic_id, review)
                    review["status"] = "done"
                    review["owner_instance"] = cur_owner or my_instance
                    review["updated_at"] = time.time()
                    save_review(state, topic_id, review)
                    committed = True
                    break
            if retry_later and attempt < 2:
                time.sleep(0.05 * (attempt + 1))

        if committed:
            try:
                emit_review_receipt(state, topic_id, review_id, log=log)
            except Exception as exc:  # noqa: BLE001
                if callable(log):
                    log(f"project review receipt failed review={review_id}: {type(exc).__name__}")
        elif callable(log):
            log(f"project review commit deferred review={review_id}: transient read error, leaving for recovery")
        return read_review(state, topic_id, review_id)
    finally:
        with _ENV_LOCK:
            _LIVE_REVIEWS.discard(live_key)


def start_review(
    state_dir: str | Path,
    project_id: str,
    topic_id: str,
    job_key_value: str,
    job_record: dict[str, Any],
    *,
    env=None,
    log=None,
    async_run: bool = True,
) -> StartResult:
    """Register and launch a topic-side two-step review when all gating conditions hold.

    Always checks existing review records for ``(topic_id, job_key_value)`` BEFORE checking whether the current project
    enables review, and re-verifies the topic's current owning project inside ``topic_lock`` right before writing the
    review record so a pre-registration move to a review-disabled project never produces duplicate receipts.
    """
    state = Path(state_dir)
    if not enabled():
        return StartResult(False, "", "skip")
    if str(job_record.get("status") or "") != "done":
        return StartResult(False, "", "skip")

    # Fast check under topic_lock for existing review on (topic_id, job_key) before gating on target project's flag.
    with topic_lock(_topic_ctx(state, topic_id)):
        existing_pre = list_reviews(state, topic_id)
        for item in existing_pre:
            if str(item.get("job_key") or "") == str(job_key_value):
                if item.get("status") == "running" or item.get("receipt") == "pending":
                    return StartResult(True, str(item["id"]), "already_active")
                return StartResult(False, str(item["id"]), "already_reviewed")

    backoffs = (0.05, 0.1, 0.15)
    pstate0, prec0 = "transient", None
    for attempt in range(len(backoffs) + 1):
        pstate0, prec0 = _read_project_strict(state, project_id)
        if pstate0 != "transient":
            break
        if attempt < len(backoffs):
            time.sleep(backoffs[attempt])
    if pstate0 == "transient":
        if callable(log):
            log(f"project review skipped topic={topic_id[:8]} job=#{job_record.get('job_id')}: persistent transient project read error")
        return StartResult(False, "", "owner_transient")
    if pstate0 == "missing" or prec0 is None or not project_enabled(prec0):
        return StartResult(False, "", "skip")

    cp_path = str(job_record.get("checkpoint_path") or "")
    cp = read_checkpoint(Path(cp_path)) if cp_path else {}
    delivery = checkpoint_delivery(cp) if cp else {}
    commit_text = str(delivery.get("commit") or "").strip()
    if not commit_text:
        return StartResult(False, "", "skip")

    try:
        project_context.collect_progress(state, project_id, topic_id, job_record, cp)
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        pass

    review_id = ""
    for attempt in range(len(backoffs) + 1):
        retry_owner = False
        with topic_lock(_topic_ctx(state, topic_id)):
            existing = list_reviews(state, topic_id)
            for item in existing:
                if str(item.get("job_key") or "") == str(job_key_value):
                    if item.get("status") == "running" or item.get("receipt") == "pending":
                        return StartResult(True, str(item["id"]), "already_active")
                    return StartResult(False, str(item["id"]), "already_reviewed")

            # Re-verify current owning project inside topic_lock before registering the review.
            # On transient read error, release topic_lock and retry with bounded backoff; never fall back to old project.
            owner_state, owner = _read_topic_owner_strict(state, topic_id)
            if owner_state == "transient":
                retry_owner = True
            elif owner_state in ("missing", "detached") or owner is None:
                return StartResult(False, "", "already_delivered")
            else:
                cur_pid = owner.id
                if cur_pid != project_id:
                    pstate, cur_prec = _read_project_strict(state, cur_pid)
                    if pstate == "transient":
                        retry_owner = True
                    elif pstate == "missing" or cur_prec is None:
                        return StartResult(False, "", "already_delivered")
                    else:
                        cur_enabled = project_enabled(cur_prec)
                else:
                    cur_enabled = True
                if not retry_owner:
                    if not cur_enabled:
                        # Topic moved to a review-disabled project before registration: check whether the target inbox
                        # already received a receipt for this job_key so callback replay never double-delivers.
                        with projects.lock_records(state, cur_pid):
                            if _inbox_has_job_thread_end(state, cur_pid, str(job_key_value)):
                                return StartResult(False, "", "already_delivered")
                        return StartResult(False, cur_pid, "moved_plain")
                    if cur_pid != project_id:
                        with projects.lock_records(state, cur_pid):
                            if _inbox_has_job_thread_end(state, cur_pid, str(job_key_value)):
                                return StartResult(False, "", "already_delivered")

                    if len(existing) >= MAX_REWORK:
                        return StartResult(False, "", "rework_cap")

                    now = time.time()
                    review_id = f"rev-{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}-{secrets.token_hex(3)}"
                    tdata = read_object(topic_file(state, topic_id))
                    review = {
                        "id": review_id,
                        "topic_id": str(topic_id),
                        "job_key": str(job_key_value),
                        "job_id": job_record.get("job_id"),
                        "round": len(existing) + 1,
                        "owner_instance": PROCESS_INSTANCE_ID,
                        "commit_text": commit_text,
                        "delivery": delivery,
                        "author_harness": str(job_record.get("harness_id") or tdata.get("harness_id") or ""),
                        "author_model": str(job_record.get("model") or tdata.get("model") or ""),
                        "base_commit": "",
                        "head_commits": [],
                        "linear": False,
                        "diff_truncated": False,
                        "diff_incomplete": False,
                        "step1": {},
                        "step2": {},
                        "status": "running",
                        "receipt": "pending",
                        "created_at": now,
                        "updated_at": now,
                    }
                    save_review(state, topic_id, review)
                    with _ENV_LOCK:
                        _LIVE_REVIEWS.add((str(topic_id), review_id))
                    break
        if retry_owner and attempt < len(backoffs):
            time.sleep(backoffs[attempt])

    if not review_id:
        if callable(log):
            log(f"project review skipped topic={topic_id[:8]} job=#{job_record.get('job_id')}: persistent transient owner read error")
        return StartResult(False, "", "owner_transient")

    if async_run:
        t = threading.Thread(
            target=execute_review,
            args=(state, topic_id, review_id),
            kwargs={"env": env, "log": log},
            name=f"project-review-{review_id[:16]}",
            daemon=True,
        )
        try:
            t.start()
        except BaseException:
            with _ENV_LOCK:
                _LIVE_REVIEWS.discard((str(topic_id), review_id))
            raise
    else:
        execute_review(state, topic_id, review_id, env=env, log=log)
    return StartResult(True, review_id, "started")


def _is_current_process_live(topic_id: str, review_id: str, record: dict[str, Any] | None = None) -> bool:
    """Whether ``(topic_id, review_id)`` is actively tracked by a live execution thread in this process."""
    del record  # Ownership instance alone never proves a thread is still alive if it exited abnormally.
    with _ENV_LOCK:
        return (str(topic_id), str(review_id)) in _LIVE_REVIEWS


def _recover_one_review(state: Path, topic_id: str, rfile: Path, *, log=None) -> tuple[bool, bool]:
    """Recover or flush a single review file. Returns ``(progressed, converged)``."""
    rstate, data = _read_review_strict(rfile)
    if rstate == "missing":
        return False, True
    if rstate == "transient" or data is None:
        if callable(log):
            log(f"project review recovery deferred file={rfile.name} topic={topic_id[:8]}: transient read error")
        return False, False

    rid = str(data["id"])
    status = str(data.get("status") or "")
    receipt = str(data.get("receipt") or "")
    report_pending = bool(data.get("report_pending"))
    if status != "running" and receipt != "pending" and not report_pending:
        return False, True
    if status == "running" and _is_current_process_live(topic_id, rid):
        return False, True

    was_interrupted = False
    if status == "running":
        with topic_lock(_topic_ctx(state, topic_id)):
            fstate, fresh = _read_review_strict(review_path(state, topic_id, rid))
            if fstate == "missing":
                return False, True
            if fstate == "transient" or fresh is None:
                if callable(log):
                    log(f"project review recovery deferred review={rid} topic={topic_id[:8]}: transient lock read error")
                return False, False
            if fresh.get("status") == "running" and not _is_current_process_live(topic_id, rid):
                fresh["status"] = "done"
                fresh["step2"] = {
                    "reviewer": str((fresh.get("step2") or {}).get("reviewer") or ""),
                    "verdict": "unavailable",
                    "reason": "Bridge 重启中断复核，未自动重跑",
                    "degraded_same_family": False,
                    "cap_reasons": [],
                    "summary": "",
                    "blockers": [],
                    "to_verify": [],
                    "dropped": [],
                }
                _try_write_report(state, topic_id, fresh)
                fresh["updated_at"] = time.time()
                save_review(state, topic_id, fresh)
                was_interrupted = True
        if was_interrupted and callable(log):
            log(f"project review recovered interrupted review={rid} topic={topic_id[:8]} -> unavailable")

    emitted = emit_review_receipt(state, topic_id, rid, log=log)
    progressed = emitted or was_interrupted
    astate, after = _read_review_strict(review_path(state, topic_id, rid))
    if astate == "missing":
        return progressed, True
    if astate != "ok" or after is None:
        return progressed, False
    if after.get("status") == "running":
        return progressed, _is_current_process_live(topic_id, rid)
    if after.get("receipt") == "pending" or after.get("report_pending"):
        return progressed, False
    return progressed, True


def flush_pending_reviews(state_dir: str | Path, record: dict[str, Any] | None, *, log=None) -> int:
    """Retry pending receipts/reports and compensate orphaned non-live ``running`` reviews (per-item isolated)."""
    if not enabled() or not isinstance(record, dict):
        return 0
    state = Path(state_dir)
    flushed = 0
    for topic in record.get("threads") or ():
        if not isinstance(topic, str) or not topic:
            continue
        rdir = reviews_dir(state, topic)
        try:
            if not rdir.is_dir():
                continue
            files = sorted(rdir.glob("*.json"))
        except OSError:
            continue
        for rfile in files:
            try:
                progressed, _ = _recover_one_review(state, topic, rfile, log=log)
                if progressed:
                    flushed += 1
            except Exception as exc:  # noqa: BLE001 - isolate single-item failure
                if callable(log):
                    log(f"project review flush failed file={rfile.name}: {type(exc).__name__}")
    return flushed


def recover_interrupted_reviews(state_dir: str | Path, *, log=None, return_status: bool = False):
    """Bridge startup recovery (gated by ``COVEY_PROJECT_REVIEW``): mark interrupted/non-live ``running`` reviews as
    ``unavailable`` and flush pending receipts/reports without rerunning.

    Never swallows single-file read errors as converged: any unreadable/unresolved record keeps ``all_converged=False``
    so ``ProjectLoop`` retries it on subsequent ticks while still converging healthy sibling records.
    """
    if not enabled():
        return (0, True) if return_status else 0
    state = Path(state_dir)
    topics_dir = state / "topics"
    try:
        if not topics_dir.is_dir():
            return (0, True) if return_status else 0
        topic_entries = sorted(topics_dir.iterdir())
    except OSError:
        return (0, False) if return_status else 0

    recovered = 0
    all_converged = True
    for topic_entry in topic_entries:
        try:
            if not topic_entry.is_dir():
                continue
            rdir = topic_entry / "reviews"
            if not rdir.is_dir():
                continue
            files = sorted(rdir.glob("*.json"))
        except OSError:
            all_converged = False
            continue
        topic_id = topic_entry.name
        for rfile in files:
            try:
                progressed, converged = _recover_one_review(state, topic_id, rfile, log=log)
                if progressed:
                    recovered += 1
                if not converged:
                    all_converged = False
            except Exception as exc:  # noqa: BLE001 - isolate single-item failure so remaining reviews still recover
                all_converged = False
                if callable(log):
                    log(f"project review recovery failed file={rfile.name} topic={topic_id[:8]}: {type(exc).__name__}")
    return (recovered, all_converged) if return_status else recovered
