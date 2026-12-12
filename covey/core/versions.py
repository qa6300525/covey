"""Semantic release versions (vX.Y.Z, optional -ext.N / +dev), git tag resolution and release notes parsing."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-ext\.(\d+))?$")
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-ext\.(\d+))?$")
DEV_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-ext\.(\d+))?\+dev\.([0-9a-f]{4,40})$")
CHANGELOG_HEADING_RE = re.compile(r"^##\s+\[?(v?\d+\.\d+\.\d+(?:-ext\.\d+)?)\]?(?:\s*-\s*(\d{4}-\d{2}-\d{2}))?\s*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

CHANNEL_LABELS = {"stable": "正式版", "master": "开发版", "main": "开发版"}
NOISE_PREFIXES = ("Test map rebuilt", "Pin core ", "Merge ", "Release ")
MAX_RELEASES = 8
MAX_HIGHLIGHTS = 8
MAX_BREAKING = 4
HIGHLIGHT_CHARS = 180
TITLE_CHARS = 120


def clip(text: str, limit: int) -> str:
    """Trim whitespace and shorten ``text`` to ``limit`` characters with an ellipsis when cut."""
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def normalize_tag(text: str) -> str:
    """Normalize ``0.3.0`` or ``v0.3.0`` (and ``-ext.N``) to ``vX.Y.Z[-ext.N]``; ``''`` when invalid."""
    match = SEMVER_RE.fullmatch(str(text or "").strip())
    if not match:
        return ""
    major, minor, patch, ext = match.groups()
    base = f"v{int(major)}.{int(minor)}.{int(patch)}"
    return f"{base}-ext.{int(ext)}" if ext is not None else base


def parse_version(text: str) -> tuple[int, int, int, int, int] | None:
    """Sortable tuple ``(major, minor, patch, has_ext, ext_num)`` for ``vX.Y.Z[-ext.N]``, or ``None``."""
    match = SEMVER_RE.fullmatch(str(text or "").strip())
    if not match:
        return None
    major, minor, patch, ext = match.groups()
    return (int(major), int(minor), int(patch), 1 if ext is not None else 0, int(ext) if ext is not None else 0)


def core_version_of(tag: str) -> str:
    """Strip any ``-ext.N`` suffix from ``tag`` to get the paired core tag ``vX.Y.Z``."""
    normalized = normalize_tag(tag)
    if not normalized:
        return ""
    return normalized.split("-ext.", 1)[0]


def is_ext_patch(tag: str) -> bool:
    """Whether ``tag`` is an extension-only hotfix version (``vX.Y.Z-ext.N``)."""
    return "-ext." in normalize_tag(tag)


def valid_version_label(text: str) -> bool:
    """Whether ``text`` is an official release tag or a dev build label (``vX.Y.Z+dev.<sha>``)."""
    value = str(text or "").strip()
    return bool(TAG_RE.fullmatch(value) or DEV_RE.fullmatch(value))


def channel_label(channel: str) -> str:
    """Plain Chinese label for a known channel name."""
    name = str(channel or "").strip()
    return CHANNEL_LABELS.get(name, name)


def read_manifest(release_dir: Path | str | None) -> dict:
    """Parse ``RELEASE_MANIFEST`` inside ``release_dir`` into structured core, extension, version and channel fields."""
    info = {"core": "", "extensions": [], "personal": [], "version": "", "channel": ""}
    if not release_dir:
        return info
    path = Path(release_dir) / "RELEASE_MANIFEST"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return info
    for raw in lines:
        parts = raw.split()
        if len(parts) < 2:
            continue
        kind, value = parts[0], parts[1]
        if kind == "core":
            info["core"] = value
        elif kind == "extension":
            info["extensions"].append((value, parts[2:]))
        elif kind == "personal":
            info["personal"].append((value, parts[2:]))
        elif kind == "version":
            info["version"] = value
        elif kind == "channel":
            info["channel"] = value
    return info


def git_run(repo: Path | str, *args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    """Run git in ``repo`` without raising on missing binary, timeout or non-zero exit."""
    cmd = ["git", "-C", str(repo), *args]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(cmd, 124, "", str(exc))


def release_tags(repo: Path | str, merged: str | None = None) -> list[tuple[str, str]]:
    """Official release tags ``[(tag, commit_sha)]`` in ``repo`` sorted newest first, optionally filtered by ``--merged``."""
    args = ["for-each-ref", "--format=%(refname:short)%09%(*objectname)%09%(objectname)"]
    if merged:
        args += ["--merged", merged]
    args.append("refs/tags")
    done = git_run(repo, *args)
    if done.returncode != 0:
        return []
    found: list[tuple[tuple[int, int, int, int, int], str, str]] = []
    for line in done.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        tag, peeled, direct = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if not TAG_RE.fullmatch(tag):
            continue
        parsed = parse_version(tag)
        sha = peeled or direct
        if parsed is not None and sha:
            found.append((parsed, tag, sha))
    found.sort(key=lambda item: item[0], reverse=True)
    return [(tag, sha) for _, tag, sha in found]


def describe_commit(repo: Path | str, commit: str) -> str:
    """Return exact release tag for ``commit``, else ``<latest_ancestor_tag>+dev.<sha8>``, else ``''``."""
    if not commit:
        return ""
    resolved = git_run(repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    if resolved.returncode != 0:
        return ""
    sha = resolved.stdout.strip()
    if not sha:
        return ""
    tags = release_tags(repo, merged=sha)
    if not tags:
        return ""
    for tag, tag_sha in tags:
        if tag_sha == sha:
            return tag
    return f"{tags[0][0]}+dev.{sha[:8]}"


def _first_bullet_line(line: str) -> str:
    """Turn a markdown bullet line into a compact one-line summary without bold markup."""
    body = re.sub(r"^[-*+]\s+", "", line.strip())
    body = re.sub(r"\*\*([^*]+)\*\*", r"\1", body)
    body = re.sub(r"`([^`]+)`", r"\1", body)
    return clip(body, HIGHLIGHT_CHARS)


def parse_release_note(text: str, fallback_version: str = "") -> dict | None:
    """Parse a per-release Markdown note with optional YAML-like frontmatter into a structured dict."""
    if not text or not text.strip():
        return None
    lines = text.splitlines()
    meta: dict[str, str] = {}
    start = 0
    if lines and lines[0].strip() == "---":
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                start = idx + 1
                break
            if ":" in lines[idx]:
                key, val = lines[idx].split(":", 1)
                meta[key.strip().lower()] = val.strip().strip('"').strip("'")

    version = normalize_tag(meta.get("version", "")) or normalize_tag(fallback_version)
    if not version:
        return None
    raw_date = meta.get("date", "")
    date = raw_date if DATE_RE.fullmatch(raw_date) else ""
    title = clip(meta.get("title", ""), TITLE_CHARS)
    highlights: list[str] = []
    breaking: list[str] = []
    section = "highlights"
    in_english = False
    for raw in lines[start:]:
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("# ") and not title:
            title = clip(stripped[2:].strip(), TITLE_CHARS)
            continue
        if stripped.startswith(("## ", "### ")):
            heading = stripped.lstrip("#").strip()
            low = heading.lower()
            in_english = "(english)" in low or low.endswith("english")
            if any(word in low for word in ("注意", "兼容", "破坏", "弃用", "移除", "breaking", "deprecated", "removed")):
                section = "breaking"
            else:
                section = "highlights"
            continue
        if in_english:
            continue
        if re.match(r"^[-*+]\s+", stripped):
            bullet = _first_bullet_line(stripped)
            if not bullet:
                continue
            if section == "breaking":
                if len(breaking) < MAX_BREAKING:
                    breaking.append(bullet)
            elif len(highlights) < MAX_HIGHLIGHTS:
                highlights.append(bullet)
        elif not title and not stripped.startswith(">"):
            title = clip(stripped, TITLE_CHARS)
    return {"version": version, "date": date, "title": title, "highlights": highlights, "breaking": breaking}


def parse_changelog(text: str, version: str = "") -> list[dict]:
    """Parse Keep a Changelog entries from ``text``, optionally selecting one ``version``."""
    if not text or not text.strip():
        return []
    wanted = normalize_tag(version) if version else ""
    entries: list[dict] = []
    current: dict | None = None
    section = "highlights"
    in_english = False
    for raw in text.splitlines():
        stripped = raw.strip()
        match = CHANGELOG_HEADING_RE.match(stripped)
        if match:
            ver = normalize_tag(match.group(1))
            date = match.group(2) or ""
            current = {"version": ver, "date": date, "title": "", "highlights": [], "breaking": []} if ver else None
            if current is not None:
                entries.append(current)
            section = "highlights"
            in_english = False
            continue
        if stripped.startswith("## "):
            current = None
            continue
        if current is None or not stripped:
            continue
        if stripped.startswith("### "):
            heading = stripped[4:].strip()
            low = heading.lower()
            in_english = "(english)" in low
            if any(word in low for word in ("deprecated", "removed", "弃用", "移除", "注意", "breaking")):
                section = "breaking"
            else:
                section = "highlights"
            continue
        if in_english:
            continue
        if re.match(r"^[-*+]\s+", stripped):
            bullet = _first_bullet_line(stripped)
            if not bullet:
                continue
            if section == "breaking":
                if len(current["breaking"]) < MAX_BREAKING:
                    current["breaking"].append(bullet)
            elif len(current["highlights"]) < MAX_HIGHLIGHTS:
                current["highlights"].append(bullet)
        elif not current["title"] and not current["highlights"] and not stripped.startswith(">"):
            current["title"] = clip(stripped, TITLE_CHARS)
    if wanted:
        return [entry for entry in entries if entry["version"] == wanted]
    return entries


def tag_note(repo: Path | str, tag: str, notes_dir: str = "releases", changelog: str = "CHANGELOG.md") -> dict:
    """Load structured release notes for ``tag`` from ``releases/<tag>.md``, ``CHANGELOG.md``, or the git tag message."""
    normalized = normalize_tag(tag) or str(tag or "").strip()
    if notes_dir:
        shown = git_run(repo, "show", f"{normalized}:{notes_dir}/{normalized}.md")
        if shown.returncode == 0 and shown.stdout.strip():
            parsed = parse_release_note(shown.stdout, fallback_version=normalized)
            if parsed is not None:
                return parsed
    if changelog:
        shown = git_run(repo, "show", f"{normalized}:{changelog}")
        if shown.returncode == 0 and shown.stdout.strip():
            found = parse_changelog(shown.stdout, version=normalized)
            if found:
                return found[0]
    meta = git_run(repo, "for-each-ref", "--format=%(creatordate:short)%09%(contents)", f"refs/tags/{normalized}")
    date, title, highlights = "", "", []
    if meta.returncode == 0 and meta.stdout.strip():
        head, _, rest = meta.stdout.partition("\t")
        if DATE_RE.fullmatch(head.strip()):
            date = head.strip()
        for line in rest.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if re.match(r"^[-*+]\s+", stripped):
                if len(highlights) < MAX_HIGHLIGHTS:
                    highlights.append(_first_bullet_line(stripped))
            elif not title:
                title = clip(stripped, TITLE_CHARS)
    return {"version": normalized, "date": date, "title": title, "highlights": highlights, "breaking": []}


def releases_between(repo: Path | str, since_sha: str | None, until_sha: str | None, notes_dir: str = "releases",
                     changelog: str = "CHANGELOG.md", limit: int = MAX_RELEASES) -> list[dict]:
    """Return structured notes for official release tags reachable from ``until_sha`` after ``since_sha``, newest first."""
    if not until_sha:
        return []
    candidates = release_tags(repo, merged=until_sha)
    if not candidates:
        return []
    known_since = False
    if since_sha:
        known_since = git_run(repo, "rev-parse", "--verify", "--quiet", f"{since_sha}^{{commit}}").returncode == 0
    picked: list[str] = []
    for tag, tag_sha in candidates:
        if known_since and since_sha:
            if tag_sha == since_sha:
                break
            anc = git_run(repo, "merge-base", "--is-ancestor", tag_sha, since_sha)
            if anc.returncode == 0:
                continue
        picked.append(tag)
        if len(picked) >= max(1, limit):
            break
    return [tag_note(repo, tag, notes_dir=notes_dir, changelog=changelog) for tag in picked]


def summarize_commits(commits: list[dict]) -> dict[str, list[str]]:
    """Group commit subjects into draft release note buckets (``added``, ``changed``, ``fixed``, ``breaking``)."""
    buckets: dict[str, list[str]] = {"added": [], "changed": [], "fixed": [], "breaking": []}
    seen: set[str] = set()
    for row in commits:
        subject = str(row.get("subject") or "").strip()
        if not subject or subject.startswith(NOISE_PREFIXES):
            continue
        cleaned = clip(subject, HIGHLIGHT_CHARS)
        if cleaned in seen:
            continue
        seen.add(cleaned)
        low = subject.lower()
        if any(word in low for word in ("移除", "下线", "删除", "弃用", "破坏", "breaking", "deprecated", "remove")):
            buckets["breaking"].append(cleaned)
        elif any(word in low for word in ("修复", "修正", "补修", "解决", "fix", "bug")):
            buckets["fixed"].append(cleaned)
        elif any(word in low for word in ("新增", "支持", "添加", "增加", "引入", "add", "feat")):
            buckets["added"].append(cleaned)
        else:
            buckets["changed"].append(cleaned)
    return buckets
