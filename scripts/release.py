#!/usr/bin/env python3
"""Cut an official semantic-version release of Covey core (pyproject.toml, CHANGELOG.md, annotated git tag).

    python3 -B scripts/release.py --version v0.3.0 --dry-run
    python3 -B scripts/release.py --version v0.3.0 --draft-notes /path/to/draft.md
    python3 -B scripts/release.py --version v0.3.0 --apply [--notes-file FILE] [--push] [--json]

Safe by default: without ``--apply``, changes nothing in the repository (only validates version order,
working tree cleanliness, privacy denylist and previews the release commit and notes).
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from covey.core import versions  # noqa: E402

TIMEZONE = datetime.timezone(datetime.timedelta(hours=8))
DRAFT_SECTION_LIMIT = 25
PYPROJECT_VER_RE = re.compile(r'^(version\s*=\s*")([^"]+)(")', re.MULTILINE)
UNRELEASED_RE = re.compile(r"^##\s+\[Unreleased\]\s*$", re.MULTILINE)
NEXT_SECTION_RE = re.compile(r"^##\s+", re.MULTILINE)


class ReleaseError(Exception):
    """A precondition or git step failed before or during release creation."""


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    done = versions.git_run(repo, *args, timeout=120)
    if check and done.returncode != 0:
        msg = (done.stderr or done.stdout).strip()
        raise ReleaseError(f"git {' '.join(args)} 失败：{versions.clip(msg, 240)}")
    return done


def commits_since(repo: Path, since_sha: str | None, until_ref: str = "HEAD") -> list[dict]:
    rev_range = f"{since_sha}..{until_ref}" if since_sha else until_ref
    done = git(repo, "log", "--format=%H%x09%ct%x09%s", rev_range, check=False)
    if done.returncode != 0:
        return []
    rows = []
    for line in done.stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 3:
            continue
        sha, at, subject = parts
        if subject and not subject.startswith(versions.NOISE_PREFIXES):
            rows.append({"repo": "covey", "sha": sha[:8], "subject": subject, "at": int(at) if at.isdigit() else 0})
    return rows


def render_draft_body(commits: list[dict]) -> str:
    buckets = versions.summarize_commits(commits)
    sections = (
        ("added", "### Added 新增"),
        ("changed", "### Changed 变更"),
        ("fixed", "### Fixed 修复"),
        ("breaking", "### Removed / Breaking 移除与注意"),
    )
    parts: list[str] = []
    for key, heading in sections:
        items = buckets[key]
        if not items:
            continue
        lines = [heading, ""] + [f"- {item}" for item in items[:DRAFT_SECTION_LIMIT]]
        if len(items) > DRAFT_SECTION_LIMIT:
            lines.append(f"- （另有 {len(items) - DRAFT_SECTION_LIMIT} 项，发布前请归并精简）")
        parts.append("\n".join(lines))
    if not parts:
        return "### Changed 变更\n\n- 日常维护与稳定性改进。"
    return "\n\n".join(parts)


def extract_unreleased(changelog: str) -> tuple[str, int, int]:
    """Return ``(unreleased_body, body_start, body_end)`` inside ``CHANGELOG.md``."""
    match = UNRELEASED_RE.search(changelog)
    if not match:
        raise ReleaseError("CHANGELOG.md 里找不到 `## [Unreleased]` 小节")
    body_start = match.end()
    nxt = NEXT_SECTION_RE.search(changelog, body_start)
    body_end = nxt.start() if nxt else len(changelog)
    return changelog[body_start:body_end].strip(), body_start, body_end


def update_changelog(changelog: str, version_num: str, release_date: str, body: str) -> str:
    _, body_start, body_end = extract_unreleased(changelog)
    section = f"\n\n## [{version_num}] - {release_date}\n\n{body.strip()}\n\n"
    tail = changelog[body_end:].lstrip("\n")
    return changelog[:body_start] + section + tail


def update_pyproject(text: str, version_num: str) -> str:
    if not PYPROJECT_VER_RE.search(text):
        raise ReleaseError("pyproject.toml 里找不到 `version = \"...\"` 字段")
    return PYPROJECT_VER_RE.sub(rf"\g<1>{version_num}\g<3>", text, count=1)


def find_denylist(repo: Path) -> Path | None:
    env_path = os.environ.get("COVEY_PRIVACY_DENYLIST", "").strip()
    if env_path and Path(env_path).is_file():
        return Path(env_path)
    sibling = repo.parent / "covey-internal" / "covey_internal" / "privacy-denylist.txt"
    return sibling if sibling.is_file() else None


def run_privacy_check(repo: Path) -> tuple[bool, str]:
    script = repo / "scripts" / "privacy_check.py"
    if not script.is_file():
        return True, "无 privacy_check.py，跳过"
    env = dict(os.environ)
    denylist = find_denylist(repo)
    if denylist is not None:
        env["COVEY_PRIVACY_DENYLIST"] = str(denylist)
    done = subprocess.run([sys.executable, "-B", str(script)], cwd=str(repo), env=env,
                          capture_output=True, text=True, timeout=120)
    if done.returncode == 0:
        suffix = f"（含词表 {denylist.name}）" if denylist else ""
        return True, f"隐私检查通过{suffix}"
    detail = versions.clip((done.stderr or done.stdout).strip(), 300)
    return False, f"隐私检查未通过：{detail}"


def validate_version(raw: str, tags: list[tuple[str, str]]) -> tuple[str, str]:
    tag = versions.normalize_tag(raw)
    if not tag or versions.is_ext_patch(tag):
        raise ReleaseError(f"核心版本号格式不对（应为 vX.Y.Z，例如 v0.3.0）：{raw}")
    parsed = versions.parse_version(tag)
    if any(existing == tag for existing, _ in tags):
        raise ReleaseError(f"标签 {tag} 已存在，不能重复打标")
    if tags:
        latest_tag = tags[0][0]
        latest_parsed = versions.parse_version(latest_tag)
        if parsed is not None and latest_parsed is not None and parsed <= latest_parsed:
            raise ReleaseError(f"新版本号 {tag} 必须大于已有最新版本 {latest_tag}")
    return tag, tag.lstrip("v")


def build_tag_message(tag: str, body: str) -> str:
    parsed = versions.parse_release_note(f"---\nversion: {tag}\n---\n{body}", fallback_version=tag)
    lines = [f"Covey {tag}"]
    if parsed:
        if parsed["title"]:
            lines += ["", parsed["title"]]
        if parsed["highlights"]:
            lines += ["", *[f"- {item}" for item in parsed["highlights"][:6]]]
        if parsed["breaking"]:
            lines += ["", "注意：", *[f"- {item}" for item in parsed["breaking"][:3]]]
    return "\n".join(lines) + "\n"


def execute(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="release.py", description="为 Covey 核心切正式版本（更新版本号、CHANGELOG 并打 tag）")
    ap.add_argument("--version", required=True, help="目标版本号，如 v0.3.0 或 0.3.0")
    ap.add_argument("--repo", default=str(REPO), help="核心仓库检出路径（默认当前仓库）")
    ap.add_argument("--notes-file", help="自定义本版更新日志正文（Markdown，替换默认提取内容）")
    ap.add_argument("--draft-notes", help="仅导出自动整理的更新日志草稿到该文件，不改仓库")
    ap.add_argument("--date", default=datetime.datetime.now(TIMEZONE).strftime("%Y-%m-%d"), help="发布日期 YYYY-MM-DD")
    ap.add_argument("--apply", action="store_true", help="真正写入 pyproject.toml、CHANGELOG.md 并提交打 tag")
    ap.add_argument("--push", action="store_true", help="与 --apply 同用：推送当前分支和 tag 到 origin")
    ap.add_argument("--allow-branch", action="store_true", help="允许在非 main 分支执行 --apply")
    ap.add_argument("--skip-privacy", action="store_true", help="跳过 scripts/privacy_check.py 检查（仅测试用）")
    ap.add_argument("--json", action="store_true", help="最后一行输出结构化 JSON 结果")
    args = ap.parse_args(argv)

    repo = Path(args.repo).resolve()
    if args.push and not args.apply:
        raise ReleaseError("--push 必须与 --apply 一起使用")
    if not versions.DATE_RE.fullmatch(args.date):
        raise ReleaseError(f"发布日期格式应为 YYYY-MM-DD：{args.date}")

    tags = versions.release_tags(repo)
    tag, version_num = validate_version(args.version, tags)
    prev_tag, prev_sha = tags[0] if tags else ("", "")
    commits = commits_since(repo, prev_sha or None, "HEAD")

    changelog_path = repo / "CHANGELOG.md"
    pyproject_path = repo / "pyproject.toml"
    if not changelog_path.is_file() or not pyproject_path.is_file():
        raise ReleaseError(f"{repo} 缺少 CHANGELOG.md 或 pyproject.toml")

    unreleased_body, _, _ = extract_unreleased(changelog_path.read_text(encoding="utf-8"))
    if args.notes_file:
        body = Path(args.notes_file).read_text(encoding="utf-8").strip()
        if not body:
            raise ReleaseError(f"更新日志文件为空：{args.notes_file}")
    elif unreleased_body:
        body = unreleased_body
    else:
        body = render_draft_body(commits)

    if args.draft_notes:
        draft_path = Path(args.draft_notes)
        draft_path.parent.mkdir(parents=True, exist_ok=True)
        draft_path.write_text(body + "\n", encoding="utf-8")
        print(f"已生成核心发布说明草稿：{draft_path}（距 {prev_tag or '初始提交'} 共 {len(commits)} 个提交）")
        if args.json:
            print(json.dumps({"ok": True, "tag": tag, "prev_tag": prev_tag, "commits": len(commits),
                              "draft": str(draft_path)}, ensure_ascii=False))
        return 0

    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if args.apply and not args.allow_branch and branch != "main":
        raise ReleaseError(f"当前分支是 {branch}，正式发版请在 main 分支执行（或加 --allow-branch）")
    dirty = git(repo, "status", "--porcelain", "--untracked-files=no").stdout.strip()
    if dirty:
        raise ReleaseError(f"仓库 {repo} 有未提交改动，请先清理后再发版")

    privacy_ok, privacy_note = (True, "已跳过隐私检查") if args.skip_privacy else run_privacy_check(repo)
    if not privacy_ok:
        raise ReleaseError(privacy_note)

    head_before = git(repo, "rev-parse", "HEAD").stdout.strip()
    result = {
        "ok": True,
        "tag": tag,
        "version": version_num,
        "prev_tag": prev_tag,
        "branch": branch,
        "commit": head_before,
        "commits": len(commits),
        "privacy": privacy_note,
        "applied": False,
        "pushed": False,
    }
    if not args.apply:
        print(f"[预演] 核心版本 {prev_tag or '（无）'} → {tag}（日期 {args.date}，{len(commits)} 个有效提交）")
        print(f"    分支：{branch} @ {head_before[:8]}；{privacy_note}")
        print(f"    日志来源：{'--notes-file' if args.notes_file else ('CHANGELOG Unreleased' if unreleased_body else '自动汇总提交')}")
        print("    未修改任何文件（加 --apply 提交并打 tag，加 --push 推送远端）")
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        return 0

    new_pyproject = update_pyproject(pyproject_path.read_text(encoding="utf-8"), version_num)
    new_changelog = update_changelog(changelog_path.read_text(encoding="utf-8"), version_num, args.date, body)
    pyproject_path.write_text(new_pyproject, encoding="utf-8")
    changelog_path.write_text(new_changelog, encoding="utf-8")

    if not args.skip_privacy:
        privacy_ok, privacy_note = run_privacy_check(repo)
        if not privacy_ok:
            git(repo, "checkout", "--", "pyproject.toml", "CHANGELOG.md", check=False)
            raise ReleaseError(f"写入 CHANGELOG 后{privacy_note}，已还原改动")

    git(repo, "add", "pyproject.toml", "CHANGELOG.md")
    git(repo, "commit", "-q", "-m", f"Release {version_num}: CHANGELOG 与版本号更新至 {tag}")
    commit_sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    tag_msg = build_tag_message(tag, body)
    git(repo, "tag", "-a", tag, "-m", tag_msg, commit_sha)
    result.update(commit=commit_sha, applied=True, privacy=privacy_note)

    if args.push:
        git(repo, "push", "-q", "origin", f"HEAD:{branch}")
        git(repo, "push", "-q", "origin", f"refs/tags/{tag}")
        result["pushed"] = True

    print(f"核心已切版 {tag}（提交 {commit_sha[:8]}，{'已推送 origin' if result['pushed'] else '仅本地未推送'}）")
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return execute(argv)
    except ReleaseError as exc:
        print(f"发版停在这里：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
