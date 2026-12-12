#!/usr/bin/env python3
"""Whether the compatibility code marked ``# compat(<commit>): …; retire when …`` can go, from live data.

    python3 -B scripts/compat_report.py --state "$STATE_DIR" [--harness-config FILE] [--service-root DIR]
        [--repo DIR] [--json]

Each marked place ends its comment with ``(compat_report: <check>)``; CHECKS below has one entry per
check, with the commit that brought the code and the files it is in (tests/test_compat_report.py keeps
the two in step). A check counts what still needs the code: records in the state directory (jobs/,
topics/, launch-forms/, switch-forms/, job-diffs/, proxy/panels/), the task runners alive now (runs/), the Harness config (``--harness-config``, by
default <data home>/harnesses.json next to the state directory; when it cannot be read, its checks say
不知道) and the service's manifest under ``--service-root`` (default: the Manager's root, as
bin/covey_paths.py service-root prints; when it cannot be read, its check says 不知道).

The Harnesses a topic or a task runner may name are the core's and those of the extensions the service's release
enables (its manifest's command names the release; its ``extensions/enabled``, the data home's choices or the
manifest's COVEY_EXTENSIONS, as core/extensions.py ``enabled`` reads them), taken from each package's manifest.py
without importing it: an extension's Harness is not a retired one. A task runner's release is placed against a commit
with git in ``--repo`` (default: the checkout this script is in), by the release's core commit (its RELEASE_MANIFEST's,
else its directory name: a full commit, or ``<core 8>-<extensions 8>``); a commit git cannot place (one from before the
repository was re-rooted on 2026-11-14) is placed by the release's own code: the check's files there carry its
``# compat(<commit>)`` mark from that commit on. When neither says, the check says 不知道 and the code stays.

DEPRECATED names the checks whose code the first release after RETIRES removes (CHANGELOG 弃用): their rows say
将删除, and a deploy's pre-check names the ones this deployment still counts (scripts/deploy_bridge.sh
pre.deprecated_in_use, said, never stopping). The batch CLEANUP took out what RETIRES deprecated; its rows say 已删 and
the deploy's pre-check names them the same way, so a deployment that skipped the notice still hears which one it uses.
``--deprecated`` runs those alone.

REMOVED lists code already taken out (with the batch that did it): the condition it was removed on
must keep holding until the task runners it served are gone, so a count there makes the exit status 1. The old bin/
names and the old package name harness_bridge (outside covey/, never marked) are counted where this deployment still
names them: its service's command, the crontab, the Manager's boot registration; the personal extensions' Python files. The batch
旧卡统一回已失效 (STALE) took out branches whose old records' cards now get 已失效 (app/card_actions.py STALE_TEXT): no
record needs them, only a live task runner of a release from before the record's current shape could; their rows say how
many old records are left in the detail.
Read-only: no write, no lock, no network. Run it before a deploy that removes one, or at any time.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from covey.app.old_paths import MOVED  # noqa: E402
from covey.core import env as cenv  # noqa: E402
from covey.core import extensions  # noqa: E402
from covey.core.process import service_key  # noqa: E402
from covey.core.providers import RETIRED_PREFIXES  # noqa: E402
from covey.core.roster import NAMES  # noqa: E402
from covey.core.run_dir import HANDOFF, RUNNER, RUNS, runner_alive  # noqa: E402


@dataclass(frozen=True)
class Check:
    name: str
    commit: str  # The commit that brought the code, as its # compat(...) comment says.
    files: tuple[str, ...]  # Where it is, relative to covey/.
    count: Callable  # Facts -> (how many still need it, None when unknown; what they are).


FULL_COMMIT = re.compile(r"[0-9a-f]{40}")
RELEASE_NAME = re.compile(r"([0-9a-f]{8})-[0-9a-f]{8}")  # scripts/assemble_release.py: <core 8>-<extensions 8>.


class Facts:
    """What the checks read, each once."""

    def __init__(self, state: Path, repo: Path, harness_config: Path | None = None, service_root: Path | None = None,
                 home: Path | None = None):
        self.state, self.repo = state, repo
        self.harness_config = harness_config or state.parent / "harnesses.json"
        self.service_root = service_root
        self.home = home or Path.home()
        self._jobs = None
        self._packages = None
        self.runners = []  # (run directory, its runner.json), alive now.
        runs = state / RUNS
        for run in sorted(runs.iterdir()) if runs.is_dir() else []:
            if run.is_dir() and not run.is_symlink() and runner_alive(run):
                self.runners.append((run, _read(run / RUNNER) or {}))
        self._contains = {}
        self._manifest = None
        self._names = None

    def manifest(self):
        """(the Manager's root, the service's manifest there or None when it cannot be read)."""
        if self._manifest is None:
            root = self.service_root
            if root is None:
                from covey.core.paths import service_root
                root = service_root()
            self._manifest = (root, _read(root / "services" / (service_key(self.state) + ".json")))
        return self._manifest

    @property
    def jobs(self):
        """(path, record) of every job record, the archived ones too, read once (in parallel: thousands of small files
        on a network disk)."""
        if self._jobs is None:
            self._jobs = _read_all([*_paths(self.state / "jobs"), *_archived(self.state / "jobs")])
        return self._jobs

    def environment(self):
        """The service's manifest environment ({} when it cannot be read)."""
        return {str(k): str(v) for k, v in ((self.manifest()[1] or {}).get("environment") or {}).items()}

    def packages(self):
        """(the extensions the service's release enables, with the directories they are found in; what is not known of
        them, '' when nothing is, or None when the release itself is not known)."""
        if self._packages is None:
            release = release_of(self.manifest()[1])
            if release is None:
                self._packages = ([], [], None)
            else:
                environ = self.environment()
                try:
                    self._packages = (extensions.enabled(environ, release), extensions.search_path(environ, release), "")
                except extensions.ExtensionError as error:
                    self._packages = ([], [], f"读不懂 {release.name} 启用的扩展（{error}）")
        return self._packages

    def harness_names(self):
        """(the Harnesses the service knows, what is not known of them: '' when nothing is): the core's, with the
        extensions this process enabled, and those of the extensions the service's release enables."""
        if self._names is None:
            names, unknown = set(NAMES), []
            packages, directories, problem = self.packages()
            if problem is None:
                unknown.append("读不到服务清单里的 release，只认这个检出启用的扩展的 Harness")
            elif problem:
                unknown.append(problem)
            for package in packages:
                found = manifest_harnesses(directories, package)
                if found is None:
                    unknown.append(f"读不到扩展 {package} 的 Harness")
                else:
                    names |= found
            self._names = (frozenset(names), "；".join(unknown))
        return self._names

    def crontab(self):
        """The user's crontab ('' without one or without the command; None when it cannot be read)."""
        if not shutil.which("crontab"):
            return ""
        try:
            done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else ""  # No crontab yet exits 1.

    def contains(self, release, commit, files=()):
        """Whether the code of ``release`` (a runner.json's release path) has ``commit``; None: unknown. Git first, by
        the release's core commit; then the ``# compat(<commit>)`` mark in the release's ``files`` (relative to
        covey/): there from that commit on, while the code is in CHECKS."""
        text = str(release or "")
        release = Path(text)
        key = (text, commit, tuple(files))
        if key not in self._contains:
            found = None
            if text and (core := release_commit(release)) is not None:
                try:
                    found = subprocess.run(["git", "-C", str(self.repo), "merge-base", "--is-ancestor", commit, core],
                                           capture_output=True, timeout=30).returncode
                    found = {0: True, 1: False}.get(found)
                except (OSError, subprocess.SubprocessError):
                    found = None
            if found is None and text and files:
                found = marked(release, commit, files)
            self._contains[key] = found
        return self._contains[key]

    def runners_before(self, commit, files=(), newer=None):
        """Live task runners whose release does not have ``commit`` (None when one is unknown); ``files``: where its
        code is (relative to covey/), whose mark places a release git cannot; ``newer(release)``: a release known to be
        later without its mark (the batch that took the code out)."""
        seen = [(run, True if newer and newer(runner.get("release")) else self.contains(runner.get("release"), commit, files))
                for run, runner in self.runners]
        if any(has is None for _, has in seen):
            return None, "不知道这些任务进程的 release：" + " ".join(run.name for run, has in seen if has is None)
        old = [run.name for run, has in seen if not has]
        return len(old), ("任务进程 " + " ".join(old)) if old else ""


def _read(path):
    try:
        value = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _paths(folder):
    return [path for path in sorted(folder.glob("*.json")) if not path.name.startswith(".")] if folder.is_dir() else []


def _records(folder):
    for path in _paths(folder):
        if (record := _read(path)) is not None:
            yield path, record


def _read_all(paths):
    """(path, record) of the readable ones, in order."""
    with ThreadPoolExecutor(16) as pool:
        return [(path, record) for path, record in zip(paths, pool.map(_read, paths)) if record is not None]


def release_of(manifest):
    """The release directory the service's manifest runs (its command's script under <release>/bin/), or None."""
    command = (manifest or {}).get("command")
    for word in command if isinstance(command, list) else []:
        script = Path(str(word))
        if script.is_absolute() and script.suffix == ".py" and script.parent.name == "bin":
            return script.parent.parent
    return None


def release_commit(release: Path):
    """The core commit of ``release``: its RELEASE_MANIFEST's ``core`` line (scripts/assemble_release.py), else its
    directory name, a full commit or <core 8>-<extensions 8>; None when it is neither."""
    try:
        for line in (release / "RELEASE_MANIFEST").read_text().splitlines():
            words = line.split()
            if len(words) >= 2 and words[0] == "core" and FULL_COMMIT.fullmatch(words[1]):
                return words[1]
    except OSError:
        pass
    if FULL_COMMIT.fullmatch(release.name):
        return release.name
    match = RELEASE_NAME.fullmatch(release.name)
    return match[1] if match else None


def homes(file):
    """Where ``file`` (relative to covey/) may be in a release: there, and for a module since moved into a subpackage
    of app/ (MOVED of app/old_paths.py), app/<module>.py, where a release from before the move has it."""
    parts = file.split("/")
    if len(parts) == 3 and parts[0] == "app" and parts[2].endswith(".py") and MOVED.get(parts[2][:-3]) == parts[1]:
        return (file, f"app/{parts[2]}")
    return (file,)


def marked(release: Path, commit, files):
    """Whether ``release``'s code carries ``# compat(<commit>)`` in one of ``files`` (each read where that release has
    it, homes); None when none can be read."""
    seen = False
    for file in files:
        for home in homes(file):
            try:
                text = (release / "covey" / home).read_text()
            except OSError:
                continue
            if f"# compat({commit})" in text:
                return True
            seen = True
            break
    return False if seen else None


def manifest_value(directories, package, name):
    """The ``name`` mapping of ``package``'s manifest.py in the first of ``directories`` that has the package, read as
    plain data (core/extensions.py: a manifest imports nothing): {} when the manifest has none; None when it cannot be
    read or is not a mapping."""
    for directory in directories:
        path = Path(directory).joinpath(*package.split("."), "manifest.py")
        try:
            tree = ast.parse(path.read_text())
        except FileNotFoundError:
            continue
        except (OSError, SyntaxError, ValueError):
            return None
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                try:
                    found = ast.literal_eval(node.value)
                except ValueError:
                    return None
                return found if isinstance(found, dict) else None
        return {}
    return None


def manifest_harnesses(directories, package):
    """The HARNESSES names of ``package``'s manifest (manifest_value); None when it cannot be read."""
    found = manifest_value(directories, package, "HARNESSES")
    return None if found is None else set(found)


def _archived(jobs):
    """The archived job records' paths (按月归档, core/job_archive.py: jobs/archive/<YYYY-MM>/), as old as any for these
    checks."""
    from covey.core.job_archive import ARCHIVE, MONTH
    root = jobs / ARCHIVE
    for month in sorted(root.iterdir()) if root.is_dir() else []:
        if month.is_dir() and MONTH.fullmatch(month.name):
            yield from _paths(month)


def retired_topics(facts):
    """Topics bound to a Harness the service does not know that core/migrate.py retired-topics has not frozen yet (a frozen
    one, topic.json ``retired``, needs nothing: the Bridge refuses it as frozen)."""
    known, unknown = facts.harness_names()
    names = {}
    for path in (facts.state / "topics").glob("*/topic.json"):
        record = _read(path) or {}
        name = record.get("harness_id")
        if name and name not in known and not record.get("retired"):
            names[name] = names.get(name, 0) + 1
    return sum(names.values()), "；".join(part for part in (
        "、".join(f"{name} {n}" for name, n in sorted(names.items())), unknown if names else "") if part)


def retired_provider_choices(facts):
    """Topics on a removed provider's model (core/providers.py RETIRED_PREFIXES) that core/migrate.py retired-topics has not
    frozen yet, and launch defaults (each chat's, the latest anywhere) and recent model choices that name one, which the same
    step takes out."""
    from covey.app.launch.launch import CHAT_DEFAULTS, LATEST_DEFAULTS
    from covey.app.launch.model_usage import USAGE

    def retired(key):  # A model id, or a route key "harness:model".
        key = str(key or "")
        return any(part.startswith(tuple(RETIRED_PREFIXES)) for part in (key, key.partition(":")[2]))

    topics = sum(1 for path in (facts.state / "topics").glob("*/topic.json")
                 if retired((record := _read(path) or {}).get("model")) and not record.get("retired"))
    defaults = sum(1 for _, record in _records(facts.state / CHAT_DEFAULTS) if retired(record.get("model_choice")))
    defaults += int(retired((_read(facts.state / LATEST_DEFAULTS) or {}).get("model_choice")))
    events = (_read(facts.state / USAGE) or {}).get("events")
    choices = sum(1 for event in events if isinstance(event, dict) and retired(event.get("model"))) \
        if isinstance(events, list) else 0
    detail = "、".join(f"{label} {n}" for label, n in (("话题", topics), ("启动默认", defaults), ("最近选择", choices)) if n)
    return topics + defaults + choices, detail


def _harness_config(facts):
    """The Harness config's text; None when it cannot be read (then whether it needs the code is unknown)."""
    try:
        return facts.harness_config.read_text()
    except OSError:
        return None


# Claude's options kept only so an older Harness config parses: what they do went (backends/claude/bridge.py);
# a trailing "-" names a family by its prefix.
REMOVED_OPTIONS = ("--claude-transport", "--traex-", "--claude-profiles")


def removed_options(facts):
    """Those options still passed in the Harness config, as an argv item or as --option=value."""
    if (text := _harness_config(facts)) is None:
        return None, f"读不到 {facts.harness_config}"
    counts = {option: text.count('"' + option) for option in REMOVED_OPTIONS}
    detail = "、".join(f"{option}{'*' if option.endswith('-') else ''} {n}" for option, n in counts.items() if n)
    return sum(counts.values()), f"{facts.harness_config.name} 里 {detail}" if detail else ""


def codex_option(option):
    """The check of a removed Codex ``option`` still passed where Codex's options are parsed: the default
    Harness's are the service's command line (its manifest), which every task runner's handoff argv copies; the
    Harness config's "codex" entry is never read. Unknown when the manifest cannot be read."""
    def passes(argv):
        return isinstance(argv, list) and any(str(arg).partition("=")[0] == option for arg in argv)

    def check(facts):
        root, manifest = facts.manifest()
        if manifest is None:
            return None, f"读不到 {root} 里这个状态目录的服务清单"
        runners = [run.name for run, _ in facts.runners if passes((_read(run / HANDOFF) or {}).get("argv"))]
        service = passes(manifest.get("command"))
        detail = "、".join(part for part in ("服务命令行" if service else "",
                                            "任务进程 " + " ".join(runners) if runners else "") if part)
        return int(service) + len(runners), detail

    return check


codex_transport = codex_option("--codex-transport")


def doubao_jobs(facts):
    """Job records of the removed 豆包 Harness, whose task cards' buttons get 已失效."""
    return sum(1 for _, record in facts.jobs if record.get("backend") == "doubao")


def stale_launch_forms(facts):
    from covey.app.launch.launch import stale_form
    return sum(1 for _, record in _records(facts.state / "launch-forms") if stale_form(record))


def embedded_traces(facts):
    from covey.core.job_archive import trace_paths
    from covey.core.trace_store import trace_path
    newest, count = "", 0
    for _, record in facts.jobs:
        if not (record.get("trace_snapshot") or record.get("tool_steps")) or not record.get("key"):
            continue
        path = trace_path(facts.state, str(record["key"]))
        if path.exists() or path.with_name(path.name + ".gz").exists() or trace_paths(facts.state, path.stem + ".json"):
            continue
        count += 1
        newest = max(newest, str(record.get("updated_at") or record.get("created_at") or ""))
    return count, f"最新一条 {newest[:10]}" if count else ""


def unsaved_card_sequence(facts):
    jobs = [record for _, record in facts.jobs if record.get("card_id") and not record.get("card_sequence")]
    runners, detail = facts.runners_before("d46ccbc", CARD_SEQUENCE_FILES)
    if runners is None:
        return None, detail
    newest = max((str(r.get("updated_at") or "") for r in jobs), default="")
    return len(jobs) + runners, "；".join(part for part in (
        f"{len(jobs)} 条有任务卡、没有 card_sequence 的任务记录（最新一条 {newest[:10]}）" if jobs else "", detail) if part)


def local_state(facts):
    if (text := _harness_config(facts)) is None:
        return None, f"读不到 {facts.harness_config}"
    count = text.count("/.local-state/")
    return count, f"{facts.harness_config.name} 里 {count} 处路径在 .local-state 下" if count else ""


def panel_lookups(facts):
    from covey.app.proxy.proxy_panel import stale_view
    return sum(1 for path, record in _records(facts.state / "proxy" / "panels")
               if path.name != "latest.json" and stale_view(record.get("view")))


def paged_cards(facts):
    """Job records with a task card sent before dd3ee63 went live (2026-11-04), whose process panel has page
    controls; one without created_at is older."""
    return sum(1 for _, record in facts.jobs if record.get("card_id") and str(record.get("created_at") or "") < "2026-11-05")


def runners_before(commit, files):
    return lambda facts: facts.runners_before(commit, files)


def after_cleanup(release):
    """Whether ``release`` (a runner.json's release path) has the code of the batch CLEANUP (core/memstore.py
    ``import_legacy``): from then on the marks of what it took out are gone, and git does not place a commit from before
    the repository was re-rooted, so ``Facts.contains`` would take such a release for an older one."""
    try:
        return "def import_legacy(" in (Path(str(release or "")) / "covey" / "core" / "memstore.py").read_text()
    except OSError:
        return False


def runners_before_cleanup(commit, files):
    """runners_before for code CLEANUP took out: a runner of a release with that batch's code is not an older one."""
    return lambda facts: facts.runners_before(commit, files, newer=after_cleanup)


def removed_harness_runners(facts):
    """Live task runners whose handoff names a Harness the service does not know (a runner without a readable handoff is
    not adopted whatever it names)."""
    known, unknown = facts.harness_names()
    old = [run.name for run, _ in facts.runners if (name := (_read(run / HANDOFF) or {}).get("harness")) and name not in known]
    return len(old), "；".join(part for part in (" ".join(old), unknown if old else "") if part)


def auto_retry_kinds(facts):
    """Scheduled or submitting automatic retries without a kind (app/turns/auto_retry.py kind_of reads none as rate-limited). A
    policy stop's auto_retry_state "cancelled" has no kind and is never read for one."""
    return sum(1 for _, record in facts.jobs if record.get("auto_retry_state") in ("pending", "submitting")
               and not record.get("auto_retry_kind")), ""


def fat_diff_indexes(facts):
    """job-diffs/*/diff.json files that still repeat their diff text (maintenance no longer slims them)."""
    count = 0
    for path in sorted((facts.state / "job-diffs").glob("*/diff.json")) if (facts.state / "job-diffs").is_dir() else []:
        try:
            with path.open("rb") as handle:
                count += b'"diff_text"' in handle.read(64 * 1024)
        except OSError:
            continue
    return count, ""


def switch_form_fields(facts):
    """换配置 records from before its workspace select (cards/switch_form.py stale_form)."""
    from covey.cards.switch_form import stale_form
    return sum(1 for _, record in _records(facts.state / "switch-forms") if stale_form(record))


def answers_stale(release):
    """Whether ``release`` (a runner.json's release path) has the code of the batch 旧卡统一回已失效 (app/card_actions.py
    ``tell_stale``): from then on the compat marks of the branches it took out are gone, and git does not place a commit
    from before the repository was re-rooted, so ``Facts.contains`` would take such a release for an older one."""
    try:
        return "def tell_stale(" in (Path(str(release or "")) / "covey" / "app" / "card_actions.py").read_text()
    except OSError:
        return False


def stale_cards(commit, files, records, what):
    """The check of a compat branch taken out for 已失效 (app/card_actions.py STALE_TEXT, the batch 旧卡统一回已失效): a click on
    an old record's card gets that line, so no record needs the code. A live task runner whose release predates ``commit``
    could still draw one (one with the batch's code does not: ``answers_stale``); ``records`` (facts -> a number) counts
    the old records, said in the detail only."""
    def check(facts):
        old, unknown = [], []
        for run, runner in facts.runners:
            if answers_stale(runner.get("release")):
                continue
            has = facts.contains(runner.get("release"), commit, files)
            (unknown if has is None else old if not has else []).append(run.name)
        left = records(facts)
        detail = "；".join(part for part in (
            "不知道这些任务进程的 release：" + " ".join(unknown) if unknown else "", "任务进程 " + " ".join(old) if old else "",
            f"{left} 条{what}，点了回已失效" if left else "") if part)
        return (None if unknown else len(old)), detail
    return check


def lock_recheck(facts):
    """Live task runners whose release does not notice a lock file maintenance removed (core.locks._same_file)."""
    old = []
    for run, runner in facts.runners:
        try:
            if "_same_file(" not in (Path(runner["release"]) / "covey" / "core" / "locks.py").read_text():
                old.append(run.name)
        except (OSError, KeyError, TypeError):
            old.append(run.name)
    return len(old), " ".join(old)


OLD_UNIT = "lark-bridge-manager.service"  # The Manager's unit before the rename; service/install.py writes UNIT only.
RETIRED_HOOKS = {"dashboard_entry"}  # A hook of a feature taken out: core/extensions.py refuses a manifest naming it.


def old_unit(facts):
    """The Manager's systemd unit under its name from before the rename (OLD_UNIT), which no release since CLEANUP
    manages."""
    path = facts.home / ".config" / "systemd" / "user" / OLD_UNIT
    return int(path.is_file()), str(path) if path.is_file() else ""


def retired_hooks(facts):
    """Enabled extensions whose manifest still names a hook the core no longer has (RETIRED_HOOKS); unknown when the
    service's release or a manifest cannot be read."""
    packages, directories, problem = facts.packages()
    if problem is None or problem:
        return None, problem or "读不到服务清单里的 release"
    named, unread = [], []
    for package in packages:
        hooks = manifest_value(directories, package, "HOOKS")
        if hooks is None:
            unread.append(package)
        elif retired := sorted(set(hooks) & RETIRED_HOOKS):
            named.append(f"{package}：{'、'.join(retired)}")
    if unread:
        return None, "读不到扩展的 HOOKS：" + "、".join(unread)
    return len(named), "；".join(named)


# The entry scripts' names from before the rename (bin/ had two-line shells that ran the new one until CLEANUP).
OLD_BINS = ("bridge_app_setup.py", "bridge_doctor.py", "bridge_main_mcp.py", "bridge_memguard.py", "bridge_pairing.py",
            "bridge_service.py", "bridge_service_install.py", "covey_main_mcp.py", "lark_app_console.py",
            "lark_bridge_maintenance.py", "lark_bridge_paths.py", "lark_bridge_workspaces.py", "lark_feishu_web.py",
            "lark_harness_bridge.py", "lark_install_browser.py", "lark_task_runner.py", "lark_workspace_reader.py")
SCRIPT = re.compile(r"[\w./-]+\.py\b")


def old_bin_names(facts):
    """Places that start an old bin/ name (OLD_BINS): the service's command line, the user's crontab, the Manager's boot
    registration (service/install.py: the systemd unit under either name, the launchd agent; the boot watchdog's
    boot.json). Unknown when the manifest or the crontab cannot be read."""
    from covey.service.install import UNIT
    from covey.service.launchd import DEFAULT_LABEL
    root, manifest = facts.manifest()
    if manifest is None:
        return None, f"读不到 {root} 里这个状态目录的服务清单"
    crontab = facts.crontab()
    if crontab is None:
        return None, "读不到 crontab"
    places = [("服务命令行", " ".join(map(str, manifest.get("command") or []))), ("crontab", crontab)]
    for path in (facts.home / ".config" / "systemd" / "user" / UNIT, facts.home / ".config" / "systemd" / "user" / OLD_UNIT,
                 facts.home / "Library" / "LaunchAgents" / f"{DEFAULT_LABEL}.plist",
                 facts.home / ".config" / "lark-bridge-service" / "boot.json"):
        try:
            places.append((str(path), path.read_text(errors="replace")))
        except OSError:
            continue
    found = []
    for place, text in places:
        names = sorted({Path(word).name for word in SCRIPT.findall(text)} & set(OLD_BINS))
        if names:
            found.append(f"{place}：{'、'.join(names)}")
    return len(found), "；".join(found)


OLD_IMPORT = re.compile(rb"^[ \t]*(?:import|from)[ \t]+harness_bridge\b|[\"']harness_bridge\.", re.M)
SKIP_DIRS = {"node_modules", "__pycache__", "venv", "site-packages"}
SCAN_FILES = 5000  # Python files read at most: a personal extension is a small checkout.


def old_package_imports(facts):
    """Python files of the personal extensions (<data home>/extensions/, service/personal_extensions.py) and of the
    service's COVEY_EXTENSION_PATH that import the old package name harness_bridge or patch a harness_bridge.* name
    (the repository root's harness_bridge.py made it an alias of covey until CLEANUP)."""
    roots = [facts.state.parent / "extensions"]
    roots += [Path(part) for part in cenv.get(extensions.PATH_ENV, "", facts.environment()).split(os.pathsep) if part]
    found, seen = [], 0
    for root in roots:
        for folder, dirs, files in os.walk(root) if root.is_dir() else ():
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
            for name in sorted(files):
                if not name.endswith(".py") or seen >= SCAN_FILES:
                    continue
                seen += 1
                path = Path(folder) / name
                try:
                    if OLD_IMPORT.search(path.read_bytes()):
                        found.append(str(path))
                except OSError:
                    continue
    detail = " ".join(found[:10]) + (f" 等 {len(found)} 个" if len(found) > 10 else "")
    return len(found), "；".join(part for part in (detail, f"只看了前 {SCAN_FILES} 个 .py" if seen >= SCAN_FILES else "")
                                  if part)


CARD_SEQUENCE_FILES = ("core/card_sequence.py",)
CHECKS = (
    Check("retired-harness", "d3aaeb6", ("core/migrate.py",), retired_topics),
    Check("retired-provider", "826a0d9", ("core/migrate.py", "core/providers.py"), retired_provider_choices),
    Check("removed-options", "ab0ce25", ("backends/claude/bridge.py",), removed_options),
    Check("card-sequence-floor", "d46ccbc", CARD_SEQUENCE_FILES, unsaved_card_sequence),
)
# 弃用预告 (CHANGELOG Deprecated): what the first release after RETIRES removes; none is announced now.
RETIRES = "0.2.0"
DEPRECATED = ()
DEPRECATED_MARK = f"将删除（{RETIRES} 之后）"
# Taken out; (check, the batch that did). The count must stay 0 while a task runner it served could live.
STALE = "旧卡统一回已失效"  # The batch that took these out (CHANGELOG, docs/compat.md).
STALE_CHECKS = ("doubao-jobs", "retired-launch-form", "panel-lookup", "trace-pages", "switch-form-fields")
CLEANUP = f"{RETIRES} 之后删"  # The batch that took out what RETIRES deprecated (CHANGELOG Removed, docs/compat.md).
CLEANUP_MARK = f"已删（{RETIRES} 之后）"
CLEANUP_CHECKS = ("codex-transport", "codex-magpie-url", "embedded-trace", "local-state", "steer-refused",
                  "removed-harness-runners", "policy-event-runners", "auto-retry-kind", "fat-diff-index", "old-unit",
                  "retired-hooks", "old-bin-names", "old-package-import")
REMOVED = (
    (Check("lock-recheck", "5ad7924", ("core/maintenance.py",), lock_recheck), "repo review batch 5a"),
    (Check("doubao-jobs", "5535387", ("app/harnesses.py",),
           stale_cards("5535387", ("app/harnesses.py",), doubao_jobs, "豆包任务记录的任务卡")), STALE),
    (Check("retired-launch-form", "3bfb9be", ("app/launch/launch.py",),
           stale_cards("3bfb9be", ("app/launch/launch.py",), stale_launch_forms, "旧启动卡")), STALE),
    (Check("panel-lookup", "73dd0f3", ("cards/proxy_panel.py",),
           stale_cards("73dd0f3", ("cards/proxy_panel.py",), panel_lookups, "旧代答设置卡")), STALE),
    (Check("trace-pages", "dd3ee63", ("app/clicks/interaction.py",),
           stale_cards("dd3ee63", ("app/clicks/interaction.py",), paged_cards, "带翻页按钮的旧任务卡")), STALE),
    (Check("switch-form-fields", "ecb0458", ("cards/switch_form.py",),
           stale_cards("ecb0458", ("cards/switch_form.py",), switch_form_fields, "旧换配置卡")), STALE),
    (Check("codex-transport", "ab0ce25", ("backends/codex/bridge.py",), codex_transport), CLEANUP),
    (Check("codex-magpie-url", "58800eb", ("backends/codex/bridge.py",), codex_option("--codex-magpie-url")), CLEANUP),
    (Check("embedded-trace", "ff57531", ("core/migrate.py",), embedded_traces), CLEANUP),
    (Check("local-state", "43e99b4", ("core/paths.py",), local_state), CLEANUP),
    (Check("steer-refused", "b20cfed", ("app/runner_ipc.py",),
           runners_before_cleanup("b20cfed", ("app/runner_ipc.py",))), CLEANUP),
    (Check("removed-harness-runners", "ff57531", ("app/turns/detached.py",), removed_harness_runners), CLEANUP),
    (Check("policy-event-runners", "fb0b267", ("core/result.py",),
           runners_before_cleanup("fb0b267", ("core/result.py",))), CLEANUP),
    (Check("auto-retry-kind", "84ad62a", ("app/turns/auto_retry.py",), auto_retry_kinds), CLEANUP),
    (Check("fat-diff-index", "30c3d17", ("core/maintenance_rules.py",), fat_diff_indexes), CLEANUP),
    (Check("old-unit", "a61792e", ("service/install.py",), old_unit), CLEANUP),
    (Check("retired-hooks", "0cfd231", ("core/extensions.py",), retired_hooks), CLEANUP),
    (Check("old-bin-names", "a61792e", ("../bin",), old_bin_names), CLEANUP),
    (Check("old-package-import", "a61792e", ("../harness_bridge.py",), old_package_imports), CLEANUP),
)
# What a deploy's pre-check says (``--deprecated``): check -> its mark.
SAID = {**dict.fromkeys(DEPRECATED, DEPRECATED_MARK), **dict.fromkeys(CLEANUP_CHECKS, CLEANUP_MARK)}


def report(state: Path, repo: Path = REPO, harness_config: Path | None = None,
           service_root: Path | None = None, deprecated: bool = False, home: Path | None = None) -> list[dict]:
    """One row per check (``deprecated``: the ones a deploy's pre-check says, SAID, alone)."""
    facts = Facts(state, repo, harness_config, service_root, home)
    rows = []
    for check, removed in [(c, "") for c in CHECKS] + list(REMOVED):
        if deprecated and check.name not in SAID:
            continue
        count, detail = check.count(facts)
        if removed:
            verdict = "已删" if count == 0 else "不知道" if count is None else "已删但还有数据要它"
        else:
            verdict = "不知道" if count is None else "可删" if count == 0 else "还要留"
        rows.append({"check": check.name, "commit": check.commit, "files": list(check.files), "count": count,
                     "detail": detail, "verdict": verdict, "removed": removed,
                     "deprecated": SAID.get(check.name, "")})
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="compat_report.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--state", type=Path, required=True, help="the Bridge's state directory")
    parser.add_argument("--repo", type=Path, default=REPO, help="a git checkout that has the live releases' commits")
    parser.add_argument("--harness-config", type=Path,
                        help="the service's --harness-config (default: harnesses.json next to the state directory)")
    parser.add_argument("--service-root", type=Path,
                        help="the Manager's root with the service's manifest (default: covey_paths.py service-root)")
    parser.add_argument("--json", action="store_true", help="one JSON list instead of lines")
    parser.add_argument("--deprecated", action="store_true",
                        help=f"only the checks a deploy's pre-check says (marked {DEPRECATED_MARK} or {CLEANUP_MARK})")
    args = parser.parse_args(argv)
    rows = report(args.state.absolute(), args.repo, args.harness_config and args.harness_config.absolute(),
                  args.service_root and args.service_root.absolute(), args.deprecated)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    else:
        for row in rows:
            count = "?" if row["count"] is None else row["count"]
            print(f"{row['verdict']}\t{row['check']}\t{' '.join(row['files'])} ({row['commit']})\t{count}"
                  + (f"\t{row['detail']}" if row["detail"] else "") + (f"\t{row['removed']}" if row["removed"] else "")
                  + (f"\t{row['deprecated']}" if row["deprecated"] else ""))
    return 1 if any(row["removed"] and row["count"] for row in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
