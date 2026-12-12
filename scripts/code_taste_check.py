#!/usr/bin/env python3
"""Incremental coding-taste checker (standard library only).

    python3 -B scripts/code_taste_check.py --base origin/main   # diff against base ref (used by scripts/land.py)
    python3 -B scripts/code_taste_check.py --staged             # staged changes only
    python3 -B scripts/code_taste_check.py covey/               # scan specific paths

Calibrated rules:
- TASTE001 (error): unlogged silent ``except Exception`` / bare ``except:`` swallowing without ``# noqa: BLE001``
- TASTE002 (error): multi-alias ``x.get("a") or x.get("b")`` fallback (excluding ``os.environ`` / ``environ`` / ``env``)
- TASTE003 (error): ``@dataclass(frozen=True)`` with mutable ``list``/``dict`` field annotation or factory
- TASTE004 (warn): mechanical bare ``*,`` on a function with <= 3 parameters
- TASTE005 (error): runtime ``sys.path.insert`` / ``sys.path.append`` (exempting ``bin/``, ``scripts/``, ``core/extensions.py``)
- TASTE008 (warn): module top-level stub function (not class overrides) returning only ``None`` / ``pass``
- TASTE010 (warn): class ``__init__`` or dataclass field taking an optional ``Callable`` hook (``Optional[...]`` or ``...|None``)
- TASTE017 (warn): unmarked slice truncation ``x[:N]`` (``N > 16``) without truncation cue (exempting ``cards/``)
- TASTE018 (error): module top-level single-call <=3-line ``_private`` helper
- TASTE019 (error): module top-level function with >10 parameters
"""
from __future__ import annotations

import argparse
import ast
import dataclasses
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PRUNE_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__", ".claude", "web", "build", "dist"})
ENV_OWNERS = frozenset({"environ", "env"})
LOG_CALLS = frozenset({"log", "warn", "warning", "error", "exception", "critical", "debug", "info", "print", "record", "report", "notify"})
TRUNC_CUES = ("…", "...", "cut(", "safe_text(", "len(", "trunc", "clip(", "略")
SYS_PATH_EXEMPT = ("bin/", "scripts/", "covey/core/extensions.py")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
IGNORE_RE = re.compile(r"#\s*taste:\s*ignore(?:\[([A-Z0-9,\s]+)\])?")


@dataclasses.dataclass(frozen=True)
class Finding:
    path: str
    line: int
    code: str
    severity: str
    message: str


def _ignored(lines: list[str], lineno: int, code: str) -> bool:
    if lineno < 1 or lineno > len(lines):
        return False
    match = IGNORE_RE.search(lines[lineno - 1])
    if not match:
        return False
    if not match.group(1):
        return True
    return code in {item.strip() for item in match.group(1).split(",")}


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _is_env_target(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id in ENV_OWNERS
    if isinstance(node, ast.Attribute):
        return node.attr in ENV_OWNERS
    return False


def _has_log_call(nodes: list[ast.stmt]) -> bool:
    for stmt in nodes:
        for child in ast.walk(stmt):
            if isinstance(child, ast.Call):
                name = child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")
                if name in LOG_CALLS or "log" in name.lower():
                    return True
    return False


def _is_swallow_body(body: list[ast.stmt]) -> bool:
    if not body:
        return True
    for stmt in body:
        if isinstance(stmt, (ast.Pass, ast.Continue, ast.Break)):
            continue
        if isinstance(stmt, ast.Return):
            val = stmt.value
            if val is None or isinstance(val, ast.Constant):
                continue
            if isinstance(val, (ast.List, ast.Dict, ast.Tuple, ast.Set)) and not (
                getattr(val, "elts", None) or getattr(val, "keys", None)
            ):
                continue
        return False
    return True


def _is_frozen_dataclass(node: ast.ClassDef) -> bool:
    for dec in node.decorator_list:
        if isinstance(dec, ast.Call):
            name = dec.func.attr if isinstance(dec.func, ast.Attribute) else getattr(dec.func, "id", "")
            if name == "dataclass":
                for kw in dec.keywords:
                    if kw.arg == "frozen" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        return True
    return False


def _is_mutable_annotation(ann: ast.AST | None) -> bool:
    if isinstance(ann, ast.Name):
        return ann.id in ("list", "dict", "set", "List", "Dict", "Set")
    if isinstance(ann, ast.Subscript):
        return _is_mutable_annotation(ann.value)
    return False


def _is_mutable_factory(val: ast.AST | None) -> bool:
    if not isinstance(val, ast.Call):
        return False
    name = val.func.attr if isinstance(val.func, ast.Attribute) else getattr(val.func, "id", "")
    if name != "field":
        return False
    for kw in val.keywords:
        if kw.arg == "default_factory" and isinstance(kw.value, ast.Name) and kw.value.id in ("list", "dict", "set"):
            return True
    return False


def _contains_callable(ann: ast.AST | None) -> bool:
    if ann is None:
        return False
    if isinstance(ann, ast.Name):
        return ann.id == "Callable"
    if isinstance(ann, ast.Attribute):
        return ann.attr == "Callable"
    if isinstance(ann, ast.Subscript):
        return _contains_callable(ann.value) or _contains_callable(ann.slice)
    if isinstance(ann, ast.Tuple):
        return any(_contains_callable(e) for e in ann.elts)
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return _contains_callable(ann.left) or _contains_callable(ann.right)
    return False


def _is_optional_callable(ann: ast.AST | None) -> bool:
    if ann is None:
        return False
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        sides = (ann.left, ann.right)
        has_none = any(isinstance(s, ast.Constant) and s.value is None for s in sides)
        return has_none and any(_contains_callable(s) for s in sides)
    if isinstance(ann, ast.Subscript):
        base = ann.value.attr if isinstance(ann.value, ast.Attribute) else getattr(ann.value, "id", "")
        if base == "Optional":
            return _contains_callable(ann.slice)
        if base == "Union" and isinstance(ann.slice, ast.Tuple):
            has_none = any(isinstance(e, ast.Constant) and e.value is None for e in ann.slice.elts)
            return has_none and any(_contains_callable(e) for e in ann.slice.elts)
    return False


def _is_stub_body(body: list[ast.stmt]) -> bool:
    stmts = body
    if stmts and isinstance(stmts[0], ast.Expr) and isinstance(stmts[0].value, ast.Constant) and isinstance(stmts[0].value.value, str):
        stmts = stmts[1:]
    if len(stmts) != 1:
        return False
    only = stmts[0]
    if isinstance(only, ast.Pass):
        return True
    return isinstance(only, ast.Return) and (only.value is None or (isinstance(only.value, ast.Constant) and only.value.value is None))


def _has_abstract_or_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        name = dec.attr if isinstance(dec, ast.Attribute) else getattr(dec, "id", "")
        if name in ("overload", "abstractmethod"):
            return True
    return False


def _sig_end(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    if node.body and node.body[0].lineno > node.lineno:
        return node.body[0].lineno - 1
    return node.lineno


def check_file(path: Path, root: Path, changed_lines: set[int] | frozenset[int] | None = None,
               deletions: tuple[tuple[int, int, bool], ...] = (),
               reduced_names: set[str] | frozenset[str] = ()) -> list[Finding]:
    rel = _rel(path, root)
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return []
    lines = source.splitlines()
    found: list[Finding] = []

    def emit(lineno: int, code: str, severity: str, message: str,
             end_lineno: int | None = None, extra_lines: set[int] | tuple[int, ...] = (),
             col_offset: int | None = None, force: bool = False) -> None:
        if changed_lines is not None and not force:
            stop = max(lineno, end_lineno or lineno)
            line_hit = (any(ln in changed_lines for ln in range(lineno, stop + 1))
                        or any(ln in changed_lines for ln in extra_lines))
            del_hit = False
            if not line_hit and deletions:
                for del_start, del_indent, has_dec in deletions:
                    if lineno <= del_start < stop:
                        del_hit = True
                        break
                    if col_offset is not None and del_start == stop and del_indent > col_offset:
                        del_hit = True
                        break
                    if has_dec and code == "TASTE008" and del_start == lineno - 1:
                        del_hit = True
                        break
            if not line_hit and not del_hit:
                return
        if _ignored(lines, lineno, code):
            return
        found.append(Finding(rel, lineno, code, severity, message))

    name_uses: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            name_uses[node.id] = name_uses.get(node.id, 0) + 1
        elif isinstance(node, ast.Attribute):
            name_uses[node.attr] = name_uses.get(node.attr, 0) + 1

    # Module top-level function checks: TASTE008, TASTE018, TASTE019.
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            n_params = len(args.posonlyargs) + len(args.args) + len(args.kwonlyargs)
            if n_params > 10:
                emit(node.lineno, "TASTE019", "error", f"top-level function '{node.name}' has {n_params} parameters (>10)",
                     end_lineno=_sig_end(node))
            if not _has_abstract_or_overload(node) and _is_stub_body(node.body):
                emit(node.lineno, "TASTE008", "warning", f"top-level stub function '{node.name}' only returns None/pass",
                     end_lineno=node.end_lineno, col_offset=node.col_offset)
            if node.name.startswith("_") and not node.name.startswith("__"):
                body = node.body
                if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                    body = body[1:]
                span = (body[-1].end_lineno - body[0].lineno + 1) if body else 0
                if 0 < span <= 3 and name_uses.get(node.name, 0) == 1:
                    emit(node.lineno, "TASTE018", "error", f"single-call <=3-line private helper '{node.name}' should be inlined",
                         end_lineno=node.end_lineno, col_offset=node.col_offset, force=(node.name in reduced_names))

    in_cards = "/cards/" in f"/{rel}" or rel.startswith("cards/")
    sys_path_exempt = any(rel.startswith(prefix) or rel == prefix for prefix in SYS_PATH_EXEMPT)

    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            is_broad = node.type is None or (isinstance(node.type, ast.Name) and node.type.id == "Exception")
            if is_broad and _is_swallow_body(node.body) and not _has_log_call(node.body):
                line_text = lines[node.lineno - 1] if 0 < node.lineno <= len(lines) else ""
                if "noqa: BLE001" not in line_text:
                    emit(node.lineno, "TASTE001", "error", "unlogged silent broad except Exception",
                         end_lineno=node.end_lineno, col_offset=node.col_offset)

        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            non_env_gets = sum(
                1 for v in node.values
                if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute)
                and v.func.attr == "get" and not _is_env_target(v.func.value)
            )
            if non_env_gets >= 2:
                emit(node.lineno, "TASTE002", "error", "multi-alias .get() or .get() fallback on non-env mapping",
                     end_lineno=node.end_lineno)

        elif isinstance(node, ast.ClassDef):
            if _is_frozen_dataclass(node):
                frozen_lines = {
                    ln for dec in node.decorator_list
                    for ln in range(dec.lineno, (dec.end_lineno or dec.lineno) + 1)
                }
                for stmt in node.body:
                    if isinstance(stmt, ast.AnnAssign) and (_is_mutable_annotation(stmt.annotation) or _is_mutable_factory(stmt.value)):
                        emit(stmt.lineno, "TASTE003", "error", "frozen dataclass has mutable list/dict/set field",
                             end_lineno=stmt.end_lineno, extra_lines=frozen_lines)
                    if isinstance(stmt, ast.AnnAssign) and _is_optional_callable(stmt.annotation):
                        emit(stmt.lineno, "TASTE010", "warning", "dataclass field holds optional Callable hook",
                             end_lineno=stmt.end_lineno)
            for stmt in node.body:
                if isinstance(stmt, ast.FunctionDef) and stmt.name == "__init__":
                    for arg in (*stmt.args.args[1:], *stmt.args.kwonlyargs):
                        if _is_optional_callable(arg.annotation):
                            emit(arg.lineno, "TASTE010", "warning", f"__init__ parameter '{arg.arg}' is an optional Callable hook",
                                 end_lineno=arg.end_lineno)

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            if args.kwonlyargs and args.vararg is None:
                regular = [a for a in (*args.posonlyargs, *args.args) if a.arg not in ("self", "cls")]
                total = len(regular) + len(args.kwonlyargs)
                if total <= 3:
                    emit(node.lineno, "TASTE004", "warning", f"bare '*' on '{node.name}' with only {total} parameters",
                         end_lineno=_sig_end(node))

        elif isinstance(node, ast.Call) and not sys_path_exempt:
            if (isinstance(node.func, ast.Attribute) and node.func.attr in ("insert", "append")
                    and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "path"
                    and isinstance(node.func.value.value, ast.Name) and node.func.value.value.id == "sys"):
                emit(node.lineno, "TASTE005", "error", "runtime sys.path mutation outside entrypoints",
                     end_lineno=node.end_lineno)

        elif isinstance(node, ast.Subscript) and not in_cards and isinstance(node.slice, ast.Slice):
            sl = node.slice
            if sl.lower is None and isinstance(sl.upper, ast.Constant) and isinstance(sl.upper.value, int) and sl.upper.value > 16:
                stop = min(len(lines), node.end_lineno or node.lineno)
                span_text = "\n".join(lines[max(0, node.lineno - 1):stop])
                if not any(cue in span_text for cue in TRUNC_CUES):
                    emit(node.lineno, "TASTE017", "warning", f"slice [:{sl.upper.value}] without explicit truncation indicator",
                         end_lineno=node.end_lineno)

    return found


PRIVATE_NAME_RE = re.compile(r"\b(_[A-Za-z0-9_]+)\b")


@dataclasses.dataclass(frozen=True)
class DiffInfo:
    lines: frozenset[int]
    deletions: tuple[tuple[int, int, bool], ...]
    reduced_names: frozenset[str]


def diff_changes(root: Path, base: str = "", staged: bool = False) -> dict[Path, DiffInfo]:
    cmd = ["git", "diff", "--unified=0", "--no-color"]
    if staged:
        cmd.append("--cached")
    elif base:
        mb = subprocess.run(["git", "merge-base", base, "HEAD"], cwd=root, capture_output=True, text=True, check=False)
        ref = mb.stdout.strip() if mb.returncode == 0 and mb.stdout.strip() else base
        cmd.append(ref)
    done = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or f"git diff failed ({done.returncode})")
    changed: dict[Path, set[int]] = {}
    deletions: dict[Path, list[tuple[int, int, bool]]] = {}
    removed_names: dict[Path, dict[str, int]] = {}
    added_names: dict[Path, dict[str, int]] = {}
    current: Path | None = None
    pure_del = False
    del_start = 0
    del_indent = -1
    del_has_dec = False

    def flush_del() -> None:
        nonlocal pure_del, del_indent, del_has_dec
        if pure_del and current is not None:
            deletions.setdefault(current, []).append((del_start, del_indent, del_has_dec))
        pure_del = False
        del_indent = -1
        del_has_dec = False

    for line in done.stdout.splitlines():
        if line.startswith("diff --git "):
            flush_del()
            current = None
        elif line.startswith("+++ "):
            flush_del()
            if line.startswith("+++ b/"):
                rel = line[6:].strip()
                current = (root / rel) if rel.endswith(".py") else None
            else:
                current = None
        elif line.startswith("@@ ") and current is not None:
            flush_del()
            match = HUNK_RE.match(line)
            if not match:
                continue
            start = int(match.group(1))
            count = 1 if match.group(2) is None else int(match.group(2))
            if count > 0:
                changed.setdefault(current, set()).update(range(start, start + count))
            else:
                pure_del = True
                del_start = start
        elif current is not None and line.startswith("-") and not line.startswith("--- "):
            text = line[1:]
            bucket = removed_names.setdefault(current, {})
            for name in PRIVATE_NAME_RE.findall(text):
                if not name.startswith("__"):
                    bucket[name] = bucket.get(name, 0) + 1
            if pure_del:
                stripped = text.lstrip()
                if stripped and not stripped.startswith("#"):
                    if del_indent < 0:
                        del_indent = len(text) - len(stripped)
                    if stripped.startswith("@"):
                        del_has_dec = True
        elif current is not None and line.startswith("+") and not line.startswith("+++ "):
            text = line[1:]
            bucket = added_names.setdefault(current, {})
            for name in PRIVATE_NAME_RE.findall(text):
                if not name.startswith("__"):
                    bucket[name] = bucket.get(name, 0) + 1
    flush_del()

    result: dict[Path, DiffInfo] = {}
    for path in set(changed) | set(deletions) | set(removed_names):
        rem = removed_names.get(path, {})
        add = added_names.get(path, {})
        reduced = frozenset(name for name, count in rem.items() if count > add.get(name, 0))
        path_lines = frozenset(changed.get(path, ()))
        path_dels = tuple(deletions.get(path, ()))
        if path_lines or path_dels or reduced:
            result[path] = DiffInfo(lines=path_lines, deletions=path_dels, reduced_names=reduced)
    return result


def diff_changed_lines(root: Path, base: str = "", staged: bool = False) -> dict[Path, set[int]]:
    return {path: set(info.lines) for path, info in diff_changes(root, base=base, staged=staged).items() if info.lines}


def iter_python_files(targets: list[Path], root: Path) -> list[Path]:
    files: list[Path] = []
    for target in targets:
        if target.is_file() and target.suffix == ".py":
            files.append(target)
        elif target.is_dir():
            for dirpath, dirnames, filenames in os.walk(target):
                dirnames[:] = sorted(d for d in dirnames if d not in PRUNE_DIRS)
                for name in sorted(filenames):
                    if name.endswith(".py"):
                        files.append(Path(dirpath) / name)
    return files


def is_test_path(path: Path, root: Path) -> bool:
    rel = _rel(path, root)
    parts = Path(rel).parts
    return "tests" in parts or path.name.startswith("test_")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Pure-stdlib incremental coding-taste checker")
    parser.add_argument("paths", nargs="*", help="Files or directories to scan (default: diff mode or covey/)")
    parser.add_argument("--base", default="", help="Check only added/modified lines against git ref (e.g. origin/main)")
    parser.add_argument("--staged", action="store_true", help="Check only staged lines")
    parser.add_argument("--include-tests", action="store_true", help="Also scan test files in diff mode")
    parser.add_argument("--strict", action="store_true", help="Treat warnings as errors")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    root = Path.cwd().resolve()
    findings: list[Finding] = []
    if args.base or args.staged:
        changes = diff_changes(root, base=args.base, staged=args.staged)
        for path, info in sorted(changes.items()):
            if not path.is_file():
                continue
            if not args.include_tests and is_test_path(path, root):
                continue
            findings.extend(check_file(path, root, changed_lines=info.lines,
                                       deletions=info.deletions, reduced_names=info.reduced_names))
    else:
        targets = [Path(p) for p in args.paths] if args.paths else [root / "covey"]
        for path in iter_python_files(targets, root):
            if not args.paths and not args.include_tests and is_test_path(path, root):
                continue
            findings.extend(check_file(path, root))

    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity != "error"]
    if args.json:
        print(json.dumps({
            "errors": len(errors),
            "warnings": len(warnings),
            "findings": [dataclasses.asdict(f) for f in findings],
        }, ensure_ascii=False, indent=1))
    else:
        for f in findings:
            print(f"{f.path}:{f.line}: [{f.severity}] {f.code} {f.message}")
        print(f"code_taste_check: {len(errors)} error(s), {len(warnings)} warning(s)")
    if errors or (args.strict and warnings):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
