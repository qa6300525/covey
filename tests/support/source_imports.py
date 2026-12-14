"""Reading a package's imports from its source: shared by the structure tests of the core (tests/test_structure.py)
and of the company extension (its tests/test_maso_structure.py)."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from support import REPO
from support import source_cache

PACKAGE = REPO / "covey"

_IMPORTS_CACHE: dict[tuple[str, int, int, bool], list[tuple[str, str | None, int]]] = {}
_IMPORTED_MODULES_CACHE: dict[tuple[str, int, int, str], list[tuple[str, int]]] = {}
_LOAD_TIME_CACHE: dict[tuple[str, int, int], list[tuple[str, int]]] = {}
_TOP_DEF_RE = re.compile(r"^(?:async\s+def|def|class)\s+", re.M)
_ANY_IMPORT_RE = re.compile(r"\b(?:import|from)\b")
_TAIL_LOAD_STMT_RE = re.compile(r"^(?:import|from|if|with|try)\b|;[^\n#]*\b(?:import|from)\b", re.M)


def _is_type_checking(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id == "TYPE_CHECKING":
            return True
        if isinstance(sub, ast.Attribute) and sub.attr == "TYPE_CHECKING":
            return True
    return False


def _catches_guard(node: ast.AST | None) -> bool:
    if node is None:
        return True
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id in GUARDS:
            return True
        if isinstance(sub, ast.Attribute) and sub.attr in GUARDS:
            return True
    return False


def module_name(path):
    parts = list(path.relative_to(PACKAGE.parent).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports(path, *, type_checking=False):
    """(module, imported name or None, line) of each absolute import in ``path``, inside functions too;
    without what ``if TYPE_CHECKING:`` imports unless ``type_checking``."""
    p = Path(path)
    st = p.stat()
    key = (str(p.resolve()), st.st_mtime_ns, st.st_size, bool(type_checking))
    cached = _IMPORTS_CACHE.get(key)
    if cached is not None:
        return list(cached)
    tree = source_cache.parse_ast(p)
    found = []

    def visit(node: ast.AST) -> None:
        if not type_checking and isinstance(node, ast.If) and _is_type_checking(node.test):
            for child in node.orelse:
                visit(child)
            return
        if isinstance(node, ast.Import):
            found.extend((alias.name, None, node.lineno) for alias in node.names)
            return
        if isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                found.extend((node.module, alias.name, node.lineno) for alias in node.names)
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    _IMPORTS_CACHE[key] = found
    return list(found)


def imported_modules(source, package):
    """(module, line) of every import in ``source`` (str text or Path), a module of ``package``: relative ones resolved,
    inside functions and under ``if TYPE_CHECKING:`` too; ``from a.b import c`` is a.b.c below the top two levels."""
    if isinstance(source, Path):
        st = source.stat()
        key = (str(source.resolve()), st.st_mtime_ns, st.st_size, package)
        cached = _IMPORTED_MODULES_CACHE.get(key)
        if cached is not None:
            return list(cached)
        tree = source_cache.parse_ast(source)
    else:
        key = None
        tree = ast.parse(source)
    pkg_parts = package.split(".")
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(alias.name, node.lineno) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ".".join(pkg_parts[:len(pkg_parts) - node.level + 1] if node.level else [])
            module = ".".join(part for part in (base, node.module or "") if part)
            found += [(f"{module}.{alias.name}" if module.count(".") < 2 else module, node.lineno)
                      for alias in node.names]
    out = list(dict.fromkeys(found))
    if key is not None:
        _IMPORTED_MODULES_CACHE[key] = out
    return list(out)


GUARDS = ("ImportError", "ModuleNotFoundError", "Exception")


def _parse_module_header_or_full(path: Path) -> ast.Module:
    """For load-time imports, parse only the module header up to the first top-level def/class when
    no top-level/shallow import appears afterward; falls back to full cached AST otherwise."""
    cached = source_cache.cached_ast(path)
    if cached is not None:
        return cached
    text = source_cache.read_text(path)
    match = _TOP_DEF_RE.search(text)
    if match is not None:
        tail = text[match.start():]
        if not _ANY_IMPORT_RE.search(tail) or not _TAIL_LOAD_STMT_RE.search(tail):
            try:
                return ast.parse(text[:match.start()])
            except SyntaxError:
                pass
    return source_cache.parse_ast(path)


def load_time_imports(path):
    """(module, line) of each absolute import ``path`` runs when it is imported: in its body and the if, with and try
    blocks there, not in functions or classes, not under ``if TYPE_CHECKING:`` and not in a try whose handlers catch
    a failed import (ImportError, ModuleNotFoundError, Exception or a bare except)."""
    p = Path(path)
    st = p.stat()
    key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
    cached = _LOAD_TIME_CACHE.get(key)
    if cached is not None:
        return list(cached)
    found = []

    def walk(body, guarded):
        for node in body:
            if isinstance(node, ast.Import) and not guarded:
                found.extend((alias.name, node.lineno) for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and not guarded and node.level == 0 and node.module:
                found.append((node.module, node.lineno))
            elif isinstance(node, ast.Try):
                catches = any(_catches_guard(handler.type) for handler in node.handlers)
                walk(node.body, guarded or catches)
                for block in (*(handler.body for handler in node.handlers), node.orelse, node.finalbody):
                    walk(block, guarded)
            elif isinstance(node, ast.If) and not _is_type_checking(node.test):
                walk(node.body, guarded)
                walk(node.orelse, guarded)
            elif isinstance(node, ast.With):
                walk(node.body, guarded)

    walk(_parse_module_header_or_full(p).body, False)
    _LOAD_TIME_CACHE[key] = found
    return list(found)
