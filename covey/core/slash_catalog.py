"""Catalog of slash commands and locally installed skills for the Web Workbench composer.

Exposed inside ``settings.launch.commands`` so typing ``/`` in the web composer provides instant
autocomplete for Antigravity (agy) slash commands (/goal, /plan, /boost, ...) and locally
installed skills (~/.codex/skills, ~/.gemini/config/skills, ~/.gemini/antigravity/builtin/skills).
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any

CACHE_TTL = 60.0
_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"at": 0.0, "items": []}

AGY_BUILTIN_COMMANDS: tuple[tuple[str, str], ...] = (
    ("goal", "长任务目标模式：持续深入执行直到目标完全达成"),
    ("plan", "复杂任务先做分步规划，确认后再执行"),
    ("boost", "深度思考、战略规划、多视角分析与严格验证"),
    ("teamwork", "组建多 Agent 团队协作完成大型项目"),
    ("grill-me", "通过交互式提问对齐方案与设计细节"),
    ("compact", "压缩并总结当前对话上下文，释放上下文窗口"),
    ("schedule", "设置一次性定时器或周期性定时任务"),
    ("browser", "打开内置浏览器访问网页或交互操作 Web 应用"),
    ("learn", "总结本次经验与偏好，沉淀为长期规则"),
)

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---", re.S)


def _clean_yaml_val(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and ((s[0] == s[-1] == '"') or (s[0] == s[-1] == "'")):
        s = s[1:-1].strip()
    return " ".join(s.split())


def _parse_skill_md(path: Path) -> tuple[str, str]:
    fallback_name = path.parent.name
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:2048]
    except OSError:
        return fallback_name, ""
    fm_match = _FRONTMATTER_RE.match(head)
    if not fm_match:
        return fallback_name, ""
    fm = fm_match.group(1)
    name = fallback_name
    desc = ""
    lines = fm.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("name:"):
            val = _clean_yaml_val(line.split(":", 1)[1])
            if val:
                name = val
        elif line.startswith("description:"):
            rest = line.split(":", 1)[1].strip()
            if rest in (">", ">-", "|", "|-", ""):
                block: list[str] = []
                i += 1
                while i < len(lines) and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
                    if lines[i].strip():
                        block.append(lines[i].strip())
                    i += 1
                desc = " ".join(block)
                continue
            desc = _clean_yaml_val(rest)
        i += 1
    return name, desc[:100]


def _scan_dir(root: Path, harness: str, seen: set[tuple[str, str]]) -> list[dict[str, str]]:
    if not root.is_dir():
        return []
    out: list[dict[str, str]] = []
    try:
        skill_files = sorted(root.glob("*/SKILL.md"))
    except OSError:
        return []
    for fp in skill_files:
        name, desc = _parse_skill_md(fp)
        key = (harness, name.lower())
        if not name or key in seen:
            continue
        seen.add(key)
        insert = f"${name} " if harness == "codex" else f"/{name} "
        label = f"${name}" if harness == "codex" else f"/{name}"
        out.append({
            "id": f"{harness}:skill:{name}",
            "kind": "skill",
            "harness": harness,
            "name": name,
            "label": label,
            "description": desc or f"{harness} skill",
            "insert": insert,
        })
    return out


def items(force: bool = False) -> list[dict[str, str]]:
    """Return cached list of slash commands and installed skills for agy & codex."""
    now = time.time()
    with _LOCK:
        if not force and _CACHE["items"] and now - _CACHE["at"] < CACHE_TTL:
            return list(_CACHE["items"])
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for cmd, desc in AGY_BUILTIN_COMMANDS:
        seen.add(("agy", cmd.lower()))
        out.append({
            "id": f"agy:cmd:{cmd}",
            "kind": "command",
            "harness": "agy",
            "name": cmd,
            "label": f"/{cmd}",
            "description": desc,
            "insert": f"/{cmd} ",
        })
    home = Path.home()
    out.extend(_scan_dir(home / ".gemini" / "config" / "skills", "agy", seen))
    out.extend(_scan_dir(home / ".gemini" / "antigravity" / "builtin" / "skills", "agy", seen))
    out.extend(_scan_dir(home / ".codex" / "skills", "codex", seen))
    with _LOCK:
        _CACHE["at"] = now
        _CACHE["items"] = out
    return list(out)
