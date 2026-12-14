"""In-process cached source text and AST reader for structure/glossary/import checks.

Keyed by ``(resolved_path, mtime_ns, size)`` so edits in a persistent worker or
temporary directory never hit stale data, while eliminating redundant ``ast.parse``
and file reads across tests in the same process. Standard library only.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Iterator

_TEXT_CACHE: dict[tuple[str, int, int], str] = {}
_AST_CACHE: dict[tuple[str, int, int], ast.Module] = {}
_LITERALS_CACHE: dict[tuple[str, int, int], tuple[tuple[int, str], ...]] = {}
_FSTRING_NESTED_CACHE: dict[tuple[str, int, int], bool] = {}
_PY_FILES_CACHE: dict[str, list[Path]] = {}


def _stat_key(path: Path) -> tuple[str, int, int]:
    st = path.stat()
    key_path = str(path) if path.is_absolute() else str(path.resolve())
    return (key_path, st.st_mtime_ns, st.st_size)


def clear() -> None:
    _TEXT_CACHE.clear()
    _AST_CACHE.clear()
    _LITERALS_CACHE.clear()
    _FSTRING_NESTED_CACHE.clear()
    _PY_FILES_CACHE.clear()


def py_files(root: Path) -> list[Path]:
    key = str(root) if root.is_absolute() else str(root.resolve())
    cached = _PY_FILES_CACHE.get(key)
    if cached is not None:
        return list(cached)
    found = sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)
    _PY_FILES_CACHE[key] = found
    return list(found)


def read_text(path: Path, *, encoding: str = "utf-8", errors: str = "strict") -> str:
    if errors != "strict":
        return path.read_text(encoding=encoding, errors=errors)
    key = _stat_key(path)
    cached = _TEXT_CACHE.get(key)
    if cached is not None:
        return cached
    text = path.read_text(encoding=encoding)
    _TEXT_CACHE[key] = text
    return text


def cached_ast(path: Path) -> ast.Module | None:
    return _AST_CACHE.get(_stat_key(path))


def parse_ast(path: Path) -> ast.Module:
    key = _stat_key(path)
    cached = _AST_CACHE.get(key)
    if cached is not None:
        return cached
    tree = ast.parse(read_text(path))
    _AST_CACHE[key] = tree
    return tree


def non_docstring_literals(path: Path) -> tuple[tuple[int, str], ...]:
    """Cached ``(lineno, value)`` of string literals outside module/class/function docstrings."""
    key = _stat_key(path)
    cached = _LITERALS_CACHE.get(key)
    if cached is not None:
        return cached
    tree = parse_ast(path)
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docstrings.add(id(first.value))
    out = tuple(
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
    )
    _LITERALS_CACHE[key] = out
    return out


def has_string_inside_fstring_expr(path: Path) -> bool:
    """True iff any f-string's ``{...}`` expression contains a string literal or nested f-string.

    An f-string can only reuse its enclosing quote (PEP 701) if a string token appears
    inside one of its FormattedValue expressions.
    """
    key = _stat_key(path)
    cached = _FSTRING_NESTED_CACHE.get(key)
    if cached is not None:
        return cached
    tree = parse_ast(path)
    found = False
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for part in node.values:
                if isinstance(part, ast.FormattedValue):
                    for sub in ast.walk(part.value):
                        if isinstance(sub, ast.JoinedStr) or (isinstance(sub, ast.Constant) and isinstance(sub.value, str)):
                            found = True
                            break
                    if not found and part.format_spec is not None:
                        for sub in ast.walk(part.format_spec):
                            if isinstance(sub, ast.FormattedValue):
                                found = True
                                break
                if found:
                    break
        if found:
            break
    _FSTRING_NESTED_CACHE[key] = found
    return found


def iter_trees(paths: list[Path]) -> Iterator[tuple[Path, ast.Module]]:
    for path in paths:
        yield path, parse_ast(path)
