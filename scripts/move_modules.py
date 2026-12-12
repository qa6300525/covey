#!/usr/bin/env python3
"""Move modules of covey/app into its subpackages and rewrite every reference to them (docs/testing.md 搬模块).

    python3 -B scripts/move_modules.py move MAP.json [--dry-run]    # git mv, rewrite this checkout, record the moves
    python3 -B scripts/move_modules.py rewrite [--root DIR] [--dry-run] [PATH ...]   # rewrite only, nothing moves
    python3 -B scripts/move_modules.py check [--root DIR] [PATH ...]  # what still names an old path; exit 1 if any

MAP.json says what moves: ``{"moves": {"<subpackage>": ["<module>", ...]}, "keep": ["<path or dir/>", ...]}``.
A module keeps its file name: ``covey/app/proxy_send.py`` becomes ``covey/app/proxy/proxy_send.py`` and
``covey.app.proxy_send`` becomes ``covey.app.proxy.proxy_send``. ``move`` runs again without harm: what has moved stays.

What ``move`` does, in order:

- counts, per module, the places in tests/ that patch a name of it by its import path (scripts/test_map.py
  ``patch_sites``), before anything moves;
- ``git mv`` each file, an empty ``__init__.py`` for a new subpackage, and the moves added to MOVED in
  covey/app/old_paths.py (the old import paths, kept for one release; ``install`` there answers them);
- rewrites every tracked text file of the checkout (``rewrite`` below), then ``scripts/code_map.py --write``;
- counts the patch places again by the new paths: a module whose count changed is named and the exit code is 1,
  a patch target the rewrite missed (it would patch a name nothing uses any more).

What ``rewrite`` changes, by the moves MOVED records (every wave so far), in every tracked text file of ``--root``
(default this checkout; the extension's checkout, or another topic's branch after a wave landed):

- ``from covey.app import a, b`` in Python: the moved names go to ``from covey.app.<subpackage> import ...``
  statements of their own (``try:``/``if`` one-liners joined by ``;``);
- ``covey.app.<old>`` anywhere (other imports, ``mock.patch`` targets, ``runpy``, logger names, comments, docs) and
  ``app/<old>.py`` (paths in docs, comments, golden files) get the subpackage.

A module named like its subpackage (app/proxy.py into app/proxy/) is told apart by what follows: ``covey.app.proxy``
followed by ``.<a module of the subpackage>`` or ``import <a module of the subpackage>`` is the new path already, any
other ``covey.app.proxy`` is the old module's (``covey.app.proxy.{name}`` in an f-string counts as new). So the
rewrite is idempotent. Left alone: KEEP and MAP.json's
``keep`` (files or directories ending in /), and any line carrying the words move_modules: keep. Paths built at run
time (``f"covey.app.{name}"``, ``PACKAGE / "app" / "x.py"``) are not seen: ``check`` and the tests find those.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP = REPO / "covey" / "app"
OLD_PATHS = APP / "old_paths.py"
# Never rewritten: the record of the old paths and the tests that use them on purpose, the history, the generated map.
KEEP = ("covey/app/old_paths.py", "scripts/move_modules.py", "tests/test_old_paths.py", "tests/test_move_modules.py",
        "CHANGELOG.md", "docs/history/", "tests/test_map.json")
MARK = "move_modules: keep"
TEXT = {".py", ".md", ".json", ".txt", ".sh", ".toml", ".yaml", ".yml", ".ts", ".tsx", ".js", ".mjs", ".css",
        ".html", ".cfg", ".ini", ".service", ".plist", ""}
WIDTH = 120  # A rewritten from-import longer than this is wrapped in parentheses.
NAME = re.compile(r"[a-z_][a-z0-9_]*\Z")


def read_moved(path: Path = OLD_PATHS) -> dict[str, str]:
    """MOVED of covey/app/old_paths.py: module name -> its subpackage."""
    if not path.is_file():
        return {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "MOVED" for t in node.targets):
            return dict(ast.literal_eval(node.value))
    raise SystemExit(f"{path}: no MOVED = {{...}}")


def write_moved(moved: dict[str, str], path: Path = OLD_PATHS) -> None:
    """Rewrite MOVED's assignment in place, one entry a line, by subpackage then name."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    node = next(node for node in ast.parse(text).body if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "MOVED" for t in node.targets))
    body = "".join(f'    "{name}": "{package}",\n' for name, package in sorted(moved.items(), key=lambda kv: (kv[1], kv[0])))
    lines[node.lineno - 1:node.end_lineno] = [f"MOVED = {{\n{body}}}\n"]
    path.write_text("".join(lines), encoding="utf-8")


class Rewriter:
    """Rewrites text by MOVED (old module name -> subpackage)."""

    def __init__(self, moved: dict[str, str]):
        self.moved = dict(moved)
        self.subpackages = set(self.moved.values())
        self.members = {package: {n for n, p in self.moved.items() if p == package} for package in self.subpackages}
        names = "|".join(sorted(self.moved, key=lambda n: (-len(n), n))) or r"(?!x)x"
        self.dotted = re.compile(rf"(?<![\w.])covey\.app\.({names})(?!\w)")
        self.path = re.compile(rf"(?<![\w-])app/({names})\.py(?!\w)")
        self.after = re.compile(r"\.(\w+)|\s+import\s+\(?\s*(\w+)")
        self.lost: list[str] = []  # Comments inside a rewritten multi-line import, which do not survive it.

    def new(self, name: str) -> str:
        return f"covey.app.{self.moved[name]}.{name}"

    def is_new(self, name: str, text: str, end: int) -> bool:
        """Whether ``covey.app.<name>`` ending at ``end`` is a subpackage's path already (see the docstring)."""
        if name not in self.subpackages:
            return False
        if text.startswith(".{", end):  # f"covey.app.proxy.{module}": a subpackage's module named at run time.
            return True
        follow = self.after.match(text, end)
        return bool(follow) and (follow.group(1) or follow.group(2)) in self.members[name]

    def paths(self, text: str, lines: list | None = None) -> tuple[str, int]:
        """The text's dotted names and paths rewritten, and how many; ``lines`` gets the line number of each."""
        count = 0

        def kept(match):
            start = text.rfind("\n", 0, match.start()) + 1
            stop = text.find("\n", match.end())
            return MARK in text[start:stop if stop >= 0 else len(text)]

        def changed(match):
            nonlocal count
            count += 1
            if lines is not None:
                lines.append(text.count("\n", 0, match.start()) + 1)

        def dotted(match):
            name = match.group(1)
            if self.is_new(name, text, match.end()) or kept(match):
                return match.group(0)
            changed(match)
            return self.new(name)

        def path(match):
            if kept(match):
                return match.group(0)
            changed(match)
            return f"app/{self.moved[match.group(1)]}/{match.group(1)}.py"

        text = self.dotted.sub(dotted, text)
        text = self.path.sub(path, text)
        return text, count

    def text(self, source: str, python: bool = False) -> tuple[str, int]:
        """The source with every old path rewritten, and how many places changed."""
        count = 0
        if python:
            source, count = self.from_imports(source)
        source, more = self.paths(source)
        return source, count + more

    def from_imports(self, source: str, numbers: list | None = None) -> tuple[str, int]:
        """``from covey.app import ...`` statements naming a moved module, split by where the names are now;
        ``numbers`` gets the line of each."""
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError):
            return source, 0
        lines = source.splitlines(keepends=True)
        offsets = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))

        def at(lineno, col):  # ast columns count UTF-8 bytes.
            return offsets[lineno - 1] + len(lines[lineno - 1].encode("utf-8")[:col].decode("utf-8", "replace"))

        edits = []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.ImportFrom) and node.module == "covey.app" and not node.level):
                continue
            if not any(alias.name in self.moved for alias in node.names):
                continue
            if any(MARK in lines[n - 1] for n in range(node.lineno, node.end_lineno + 1)):
                continue
            start, end = at(node.lineno, node.col_offset), at(node.end_lineno, node.end_col_offset)
            if "#" in source[start:end]:
                self.lost.append(source[start:end].strip())
            first = lines[node.lineno - 1]
            indent = first[:len(first) - len(first.lstrip())]
            alone = not first[:start - offsets[node.lineno - 1]].strip()
            edits.append((start, end, self.statements(node, indent, alone)))
            if numbers is not None:
                numbers.append(node.lineno)
        for start, end, text in sorted(edits, reverse=True):
            source = source[:start] + text + source[end:]
        return source, len(edits)

    def statements(self, node: ast.ImportFrom, indent: str, alone: bool) -> str:
        groups: dict[str, list[str]] = {}
        for alias in node.names:
            module = "covey.app" if alias.name not in self.moved else f"covey.app.{self.moved[alias.name]}"
            groups.setdefault(module, []).append(alias.name + (f" as {alias.asname}" if alias.asname else ""))
        order = sorted(groups, key=lambda module: (module != "covey.app", module))
        texts = [self.wrap(f"from {module} import ", groups[module], indent) for module in order]
        return (f"\n{indent}" if alone else "; ").join(texts)

    @staticmethod
    def wrap(head: str, names: list[str], indent: str) -> str:
        line = head + ", ".join(names)
        if len(indent) + len(line) <= WIDTH:
            return line
        rows, row = [], ""
        for name in names:
            piece = f"{name},"
            if row and len(indent) + 4 + len(row) + 1 + len(piece) > WIDTH:
                rows.append(row)
                row = piece
            else:
                row = f"{row} {piece}" if row else piece
        rows.append(row)
        return head + "(\n" + "".join(f"{indent}    {r}\n" for r in rows) + f"{indent})"

    def leftovers(self, source: str, python: bool = False) -> list[tuple[int, str]]:
        """(line, text) of each old path the rewrite would still change."""
        numbers: list[int] = []
        self.paths(source, numbers)
        if python:
            lost = len(self.lost)
            self.from_imports(source, numbers)
            del self.lost[lost:]
        rows = source.splitlines()
        return sorted({(n, rows[n - 1].strip()) for n in numbers})


def tracked(root: Path, paths=(), keep=()) -> list[Path]:
    """The text files git tracks under ``root`` (or ``paths``), less KEEP and ``keep``."""
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", *paths], capture_output=True,
                            check=True).stdout.decode().split("\0")
    skip = (*KEEP, *keep)
    files = []
    for name in filter(None, listed):
        if any(name == k or (k.endswith("/") and name.startswith(k)) for k in skip):
            continue
        path = root / name
        if path.suffix in TEXT and path.is_file() and not path.is_symlink() and path.stat().st_size < 5_000_000:
            files.append(path)
    return files


def rewrite(root: Path, moved: dict[str, str], paths=(), keep=(), dry_run=False) -> dict[str, int]:
    """Rewrite the tracked files under ``root``: path relative to root -> places changed."""
    rewriter = Rewriter(moved)
    changed = {}
    for path in tracked(root, paths, keep):
        try:
            before = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        after, count = rewriter.text(before, python=path.suffix == ".py")
        if after != before:
            changed[str(path.relative_to(root))] = count
            if not dry_run:
                path.write_text(after, encoding="utf-8")
    for text in rewriter.lost:
        print(f"move_modules: a comment inside this import did not survive the rewrite: {text}", file=sys.stderr)
    return changed


def leftovers(root: Path, moved: dict[str, str], paths=(), keep=()) -> list[str]:
    rewriter = Rewriter(moved)
    found = []
    for path in tracked(root, paths, keep):
        try:
            source = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        found += [f"{path.relative_to(root)}:{n}: {text}" for n, text in rewriter.leftovers(source, path.suffix == ".py")]
    return found


def patch_counts(root: Path, names: list[str], extra_modules=()) -> dict[str, int]:
    """Module -> the places in ``root``'s tests that patch one of its names by its import path (test_map.patch_sites).
    The module names are those of ``root`` (covey/, tests/support/), or of this checkout for a root without covey/
    (the extension's), with ``extra_modules`` added: the old paths, when that root's tests may still use them."""
    if str(REPO / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO / "scripts"))
    import test_map  # noqa: E402 - scripts/ on sys.path just above
    base = root if (root / "covey").is_dir() else REPO
    files = [p for folder in ("covey", "tests/support") for p in (base / folder).rglob("*.py") if "__pycache__" not in p.parts]
    modules = {test_map.module_of(str(p.relative_to(base))) for p in files} - {None} | set(extra_modules)
    sources = {}
    for path in tracked(root):
        rel = str(path.relative_to(root))
        if path.suffix == ".py" and (rel.startswith("tests/") or "/tests/" in rel):
            sources[rel] = path.read_text(encoding="utf-8")
    dynamic = re.compile(r"covey\.app\.[\w.]*\{")  # f"covey.app.{name}.x": may be any module's.
    counts = {}
    for name in names:  # A file that patches a module's name names the module, or builds its path at run time.
        short = name.rsplit(".", 1)[1]
        some = {rel: text for rel, text in sources.items() if short in text or dynamic.search(text)}
        counts[name] = len(test_map.patch_sites(name, some, modules))
    return counts


def git(*args, root: Path = REPO) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True)


def load_map(path: str) -> tuple[dict[str, str], list[str]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    moves = {}
    for package, names in (data.get("moves") or {}).items():
        if not NAME.match(package):
            raise SystemExit(f"{path}: {package!r} is not a subpackage name")
        for name in names:
            if not NAME.match(name) or moves.setdefault(name, package) != package:
                raise SystemExit(f"{path}: {name!r} is not a module name or moves twice")
    return moves, list(data.get("keep") or ())


def run_move(root: Path, moves: dict[str, str], keep=(), dry_run=False, code_map=True) -> int:
    """``move`` on the checkout at ``root``: see the module docstring. 1 when a patch target or an old path is left."""
    app, record = root / "covey" / "app", root / "covey" / "app" / "old_paths.py"
    moved = read_moved(record)
    todo = {}
    for name, package in moves.items():
        source, target = app / f"{name}.py", app / package / f"{name}.py"
        if moved.get(name, package) != package:
            raise SystemExit(f"{name} moved to {moved[name]} already, not to {package}")
        if target.exists() and not source.exists():
            continue  # Moved before.
        if not source.is_file() or target.exists():
            raise SystemExit(f"cannot move {source.relative_to(root)} to {target.relative_to(root)}")
        todo[name] = package
    for package in set(moves.values()):
        if (app / f"{package}.py").exists() and moves.get(package) != package:
            raise SystemExit(f"app/{package}/ would hide app/{package}.py, which does not move into it")
    print(f"{len(todo)} modules to move, {len(moves) - len(todo)} moved already")
    for name, package in sorted(todo.items(), key=lambda kv: (kv[1], kv[0])):
        print(f"  app/{name}.py -> app/{package}/{name}.py")
    if dry_run:
        changed = rewrite(root, {**moved, **moves}, keep=keep, dry_run=True)
        print(f"would rewrite {sum(changed.values())} places in {len(changed)} files")
        return 0
    before = patch_counts(root, [f"covey.app.{name}" for name in todo])
    for package in sorted(set(todo.values())):
        init = app / package / "__init__.py"
        if not init.exists():
            init.parent.mkdir(exist_ok=True)
            init.write_text("")
            git("add", str(init.relative_to(root)), root=root)
    for name, package in todo.items():
        git("mv", f"covey/app/{name}.py", f"covey/app/{package}/{name}.py", root=root)
    moved.update(moves)
    write_moved(moved, record)
    changed = rewrite(root, moved, keep=keep)
    print(f"rewrote {sum(changed.values())} places in {len(changed)} files")
    if code_map:
        subprocess.run([sys.executable, "-B", str(root / "scripts" / "code_map.py"), "--write"], check=True)
    after = patch_counts(root, [f"covey.app.{todo[name]}.{name}" for name in todo])
    differ = [(name, before[f"covey.app.{name}"], after[f"covey.app.{todo[name]}.{name}"]) for name in todo
              if before[f"covey.app.{name}"] != after[f"covey.app.{todo[name]}.{name}"]]
    print(f"patch targets in tests/: {sum(before.values())} before, {sum(after.values())} after")
    for name, was, now in differ:
        print(f"  covey.app.{name}: {was} before, {now} by its new path", file=sys.stderr)
    left = leftovers(root, moved, keep=keep)
    for line in left:
        print(f"left: {line}", file=sys.stderr)
    return 1 if differ or left else 0


def move(args) -> int:
    moves, keep = load_map(args.map)
    return run_move(REPO, moves, keep, args.dry_run)


def rewrite_only(args) -> int:
    root = Path(args.root).resolve()
    moved = read_moved(Path(args.moved).resolve()) if args.moved else read_moved()
    if not moved:
        print("nothing has moved (MOVED in covey/app/old_paths.py is empty)")
        return 0
    # A module named like its subpackage has no old path: covey.app.proxy is the subpackage now, and a patch on one of
    # its modules named at run time (f"covey.app.proxy.{name}.x") is by the new path.
    old = [f"covey.app.{name}" for name in sorted(moved) if moved[name] != name]
    new = [f"covey.app.{moved[name]}.{name}" for name in sorted(moved)]
    # Old and new paths both counted before (a branch may have both), only new ones may be left after.
    before = patch_counts(root, old + new, extra_modules=old) if not args.dry_run else {}
    changed = rewrite(root, moved, args.paths, args.keep, args.dry_run)
    for path, count in sorted(changed.items()):
        print(f"{path}: {count}")
    print(f"{'would rewrite' if args.dry_run else 'rewrote'} {sum(changed.values())} places in {len(changed)} files")
    if args.dry_run:
        return 0
    after = patch_counts(root, old + new, extra_modules=old)
    stale = {name: count for name, count in after.items() if name in old and count}
    print(f"patch targets in tests: {sum(before.values())} before, {sum(after.values())} after")
    for name, count in stale.items():
        print(f"  {name}: {count} still by the old path", file=sys.stderr)
    return 1 if stale or sum(before.values()) != sum(after.values()) else 0


def check(args) -> int:
    root = Path(args.root).resolve()
    moved = read_moved(Path(args.moved).resolve()) if args.moved else read_moved()
    left = leftovers(root, moved, args.paths, args.keep)
    for line in left:
        print(line)
    print(f"{len(left)} places still name an old path", file=sys.stderr)
    return 1 if left else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("move", help="git mv the MAP's modules into their subpackages and rewrite this checkout")
    one.add_argument("map", help='JSON: {"moves": {"<subpackage>": ["<module>", ...]}, "keep": [...]}')
    one.add_argument("--dry-run", action="store_true", help="say what would move and how many places change")
    one.set_defaults(run=move)
    for name, run, text in (("rewrite", rewrite_only, "rewrite the old paths MOVED records, move nothing"),
                            ("check", check, "list what still names an old path")):
        each = sub.add_parser(name, help=text)
        each.add_argument("paths", nargs="*", help="only these files or directories (relative to --root)")
        each.add_argument("--root", default=str(REPO), help="the checkout to rewrite (default: this one)")
        each.add_argument("--moved", help="the old_paths.py whose MOVED to use (default: this checkout's)")
        each.add_argument("--keep", action="append", default=[], help="a file or a dir/ to leave alone (repeatable)")
        if name == "rewrite":
            each.add_argument("--dry-run", action="store_true", help="list the files that would change")
        each.set_defaults(run=run)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
