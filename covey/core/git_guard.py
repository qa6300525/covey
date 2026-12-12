"""仓库出口检查's commit guard: a git commit in a repository that is not Covey's own is not made when what it would
commit holds Covey's inside words.

COVEY_REPO_GUARD, off unless set (docs/configuration.md 仓库出口检查). The git shim in ``<数据根>/bin`` (core/home.py
GIT_SHIM_TEXT, first on every Harness process's PATH) runs ``main`` before a ``git commit`` with the switch on and
COVEY_REPO_GUARD_SKIP unset, then the real git unless ``main`` says no (``REFUSED``). Everything else (another git
command, the switch off, a fault here) runs the real git as it was asked.

What is read, with the patterns of core/repo_words.py: the lines the commit adds (``git diff --cached``; with ``-a`` or
paths, ``git diff HEAD`` of them) and its message when it is given with ``-m`` or ``-F <file>``. A merge's commit and
an interactive one (``-p``) are checked for their message only. What was found goes to stderr with what to write
instead and the way past a false alarm, and the commit is not made. Standard library only."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from covey.core import env as cenv
from covey.core.repo_words import KINDS, Scan, file_hits, is_own, marked, message_hits, split_diff

SWITCH = "COVEY_REPO_GUARD"
SKIP = "COVEY_REPO_GUARD_SKIP"
USAGE = "usage: covey_git_guard.py --git <真的 git> -- <git 的参数>（git 垫片在 git commit 前调用）"
REFUSED = 3  # main's code for a commit it stopped: the shim exits 1 without running git.
OFF = frozenset({"", "0", "false", "no", "off"})
GIT_SECONDS = 20
SHOWN = 10  # Places listed on stderr.
# git's own options before the command that take the next word as their value.
GLOBAL_VALUES = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"})
# ``git commit``'s options that take a value: the next word, or attached (-mfoo, --message=foo).
SHORT_VALUES = frozenset("mFCct")
LONG_VALUES = frozenset({"--message", "--file", "--reuse-message", "--reedit-message", "--template", "--author",
                         "--date", "--fixup", "--squash", "--cleanup", "--trailer", "--pathspec-from-file"})


def _on(value) -> bool:
    return str(value or "").strip().lower() not in OFF


def split(args):
    """(git's own options, ``commit``'s arguments) of a git command line; None when its command is not ``commit``."""
    skip = False
    for index, word in enumerate(args):
        if skip:
            skip = False
        elif word in GLOBAL_VALUES:
            skip = True
        elif not word.startswith("-"):
            return (list(args[:index]), list(args[index + 1:])) if word == "commit" else None
    return None


def parse(args) -> dict:
    """What a ``git commit`` asks: its messages (-m), message file (-F), whether it takes all tracked changes (-a), only
    the paths it names, includes them (-i), is interactive (-p) or a dry run."""
    out = {"messages": [], "file": "", "all": False, "include": False, "interactive": False, "dry_run": False,
           "paths": []}
    index, rest = 0, False
    while index < len(args):
        word = args[index]
        index += 1
        if rest or not word.startswith("-") or word == "-":
            out["paths"].append(word)
            continue
        if word == "--":
            rest = True
            continue
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            if name in LONG_VALUES and not eq:
                value = args[index] if index < len(args) else ""
                index += 1
            if name == "--message":
                out["messages"].append(value)
            elif name == "--file":
                out["file"] = value
            elif name == "--all":
                out["all"] = True
            elif name == "--include":
                out["include"] = True
            elif name in ("--patch", "--interactive"):
                out["interactive"] = True
            elif name == "--dry-run":
                out["dry_run"] = True
            continue
        for at, letter in enumerate(word[1:], 1):
            if letter in SHORT_VALUES:
                value = word[at + 1:]
                if not value:
                    value = args[index] if index < len(args) else ""
                    index += 1
                if letter == "m":
                    out["messages"].append(value)
                elif letter == "F":
                    out["file"] = value
                break
            if letter == "a":
                out["all"] = True
            elif letter == "i":
                out["include"] = True
            elif letter == "p":
                out["interactive"] = True
    return out


class Repo:
    """The repository a commit is made in, as ``git <its own options>`` from the current directory sees it."""

    def __init__(self, git, options):
        self.git, self.options = git, list(options)

    def run(self, *args) -> str | None:
        try:
            proc = subprocess.run([self.git, *self.options, "-c", "core.quotePath=false", *args], capture_output=True,
                                  timeout=GIT_SECONDS, check=False, env={**os.environ, "GIT_PAGER": "cat"})
        except (OSError, subprocess.SubprocessError):
            return None
        return proc.stdout.decode("utf-8", errors="replace") if proc.returncode == 0 else None

    def places(self):
        """(top level, git dir, common git dir), or None outside a repository."""
        found = self.run("rev-parse", "--show-toplevel", "--absolute-git-dir", "--git-common-dir")
        lines = found.splitlines() if found else []
        if len(lines) < 3:
            return None
        top, git_dir, common = lines[0], lines[1], lines[2]
        common = common if os.path.isabs(common) else os.path.normpath(os.path.join(top, common))
        return top, git_dir, common


def names_of(top: str, common: str) -> list:
    """A repository's names: its top level's last part, and its main checkout's (a worktree's ``.git`` common dir)."""
    names = [os.path.basename(top.rstrip("/"))]
    if os.path.basename(common.rstrip("/")) == ".git":
        names.append(os.path.basename(os.path.dirname(common.rstrip("/"))))
    return names


def diff_text(repo: Repo, asked: dict) -> str:
    """The changes the commit would make, as ``git diff`` with no context."""
    base = ["diff", "--no-color", "--no-ext-diff", "--no-renames", "-U0"]
    paths = asked["paths"]
    head = repo.run("rev-parse", "--verify", "-q", "HEAD") is not None
    if paths and not asked["include"] and head:
        return repo.run(*base, "HEAD", "--", *paths) or ""
    if asked["all"] and head:
        return repo.run(*base, "HEAD") or ""
    staged = repo.run(*base, "--cached") or ""
    if paths and asked["include"]:
        staged += "\n" + (repo.run(*base, "--", *paths) or "")
    return staged


def message_of(asked: dict) -> str:
    if asked["messages"]:
        return "\n\n".join(asked["messages"])
    if asked["file"] and asked["file"] != "-":
        try:
            return Path(asked["file"]).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    return ""


def check(git, args, *, state_dir=None) -> tuple[str, list]:
    """(repository name, hits) of a ``git commit`` command line ``args`` (git's own options first); ('', []) when it is
    no commit, is made in Covey's own repository or outside one."""
    parts = split(args)
    if parts is None:
        return "", []
    options, commit_args = parts
    asked = parse(commit_args)
    if asked["dry_run"]:
        return "", []
    repo = Repo(git, options)
    places = repo.places()
    if places is None:
        return "", []
    top, git_dir, common = places
    names = names_of(top, common)
    if is_own(names, top):
        return "", []
    name, scan, hits = names[-1], Scan(state_dir), []
    if not asked["interactive"] and not os.path.exists(os.path.join(git_dir, "MERGE_HEAD")):
        for path, text in split_diff(diff_text(repo, asked)):
            hits += file_hits(scan, name, path, text, content=lambda path=path: _lines(top, path))
        generated = marked(top, sorted({hit.path for hit in hits}), git=git)
        hits = [hit for hit in hits if hit.path not in generated]
    hits += message_hits(scan, name, "提交说明", message_of(asked))
    return name, hits


def _lines(top, path):
    return (Path(top) / path).read_text(encoding="utf-8", errors="replace").splitlines()


ADVICE = ("写进仓库的东西是给仓库里的其他人看的：称呼和批准人写名字（不知道就用 git config user.name），记时间和 MR 或提交号，"
          "不写凭证号；话题号只放在提交说明末尾的 Covey-Topic: 一行；本机路径换成相对路径或 /absolute/... 这类占位。改好再提交。")


def report(name: str, hits) -> str:
    rows = [f"  {hit.where}（{'、'.join(KINDS[kind] for kind in hit.kinds)}）：{hit.text}" for hit in hits[:SHOWN]]
    more = [f"  另有 {len(hits) - SHOWN} 处"] if len(hits) > SHOWN else []
    return "\n".join([f"Covey 仓库出口检查：这次要提交进 {name} 的内容里有 {len(hits)} 处 Covey 的内部说法，没有提交。",
                      *rows, *more, ADVICE,
                      f"确实是误报（逐字引用的原话、示例）时，这一次跳过检查：{SKIP}=1 git commit …"])


def main(argv=None, *, environ=None, stderr=None) -> int:
    """``--git <real git> -- <git's arguments>`` (the shim's call): REFUSED when the commit holds inside words (said on
    stderr), else 0. Never raises: a fault lets the commit run."""
    argv = list(sys.argv[1:] if argv is None else argv)
    environ = os.environ if environ is None else environ
    if argv[:1] in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    try:
        if not _on(cenv.get("COVEY_REPO_GUARD", "", environ)) or _on(cenv.get("COVEY_REPO_GUARD_SKIP", "", environ)):
            return 0
        git = argv[argv.index("--git") + 1] if "--git" in argv else "git"
        args = argv[argv.index("--") + 1:] if "--" in argv else []
        name, hits = check(git, args, state_dir=cenv.get("COVEY_STATE", None, environ))
        if not hits:
            return 0
        print(report(name, hits), file=stderr or sys.stderr, flush=True)
        return REFUSED
    except Exception:  # noqa: BLE001 - a fault in the check lets the commit run
        return 0


if __name__ == "__main__":
    sys.exit(main())
