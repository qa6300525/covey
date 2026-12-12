"""网页上点一下就升级 (docs/web.md 版本与更新, data contract v39): whether this deployment has a newer version, and its upgrade
started from the page and carried on through the Bridge's own restart.

The core does not know how a deployment is upgraded (a release with extensions is upgraded by the extension's installer, docs/deploy.md
升级与回滚). The installer that can upgrade it writes its upgrader, ``upgrade.json``, ``{"by", "status": [argv], "run": [argv]}``
(core/upgrader.py: the bot's own in its state directory, else the data home's, so one bot of a data home holding several never
checks or upgrades another):
``status`` prints one line of JSON at its end and changes nothing (``{live, latest, bridge, web, count, changes, blocked}``: the
release the service runs and the one an upgrade would deploy, whether the Bridge and the web page would change, the new commits, why
an upgrade cannot start now); ``run`` upgrades (pulls the checkouts, the deploy pre-check, the deploy, the web page) and exits 0 all
done, 4 the Bridge upgraded and the page not, 3 another deploy running, anything else not done. Without the file (a core-only
install, an extension's installer before it wrote one) nothing here runs: no thread, no ``upgrade`` in the page's ``ops``, no item
(AGENTS.md rule 4).

``check`` runs ``status`` (at most STATUS_SECONDS, one at a time) and keeps its answer in ``<state>/upgrade/status.json``; the
``web-upgrade`` thread (app/web/web_sync.py) checks CHECK_SECONDS apart, and soon after an upgrade from the page ended. ``start`` runs
``run`` in a process of its own session (app/turns/runner_spawn.py's way: the Bridge's restart, which is the upgrade's own deploy, never
reaches it) under a wrapper that writes its end into ``<state>/upgrade/run.json``; the new Bridge reads it there. ``view`` is the
``settings`` item ``upgrade`` the page draws. ``shared`` is the one SelfUpgrade of a state directory: the page's and the daily automatic
upgrade's (app/panels/auto_upgrade.py, COVEY_AUTO_UPGRADE) checks never run at once. No Feishu call, no model.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from covey.core import delivery_pipeline, upgrader, versions
from covey.core.text import no_paths
from covey.core.paths import data_home
from covey.core.state import write_json

CONFIG = upgrader.NAME  # In the state dir, else the data home (core/upgrader.py): written by the installer that can upgrade this bot.
FOLDER = upgrader.FOLDER  # Under the state dir: status.json (the last check), run.json (the last upgrade from the page).
CHECK_SECONDS = 6 * 3600  # Between two checks of the thread.
FIRST_CHECK_SECONDS = 120  # After the Bridge starts: not in the minute a deploy checks it is up.
AFTER_RUN_SECONDS = 30  # After an upgrade from the page ended: what is new now, so the page stops offering it.
STATUS_SECONDS = 180  # A check fetches two repositories.
SPAWN_SECONDS = 30  # A run whose wrapper has not written its pid yet counts as under way this long after its start.
CHANGES = 20  # The newest commits the page lists.
BLOCKERS = 10  # Structured blocker items kept for status or the last failed pre-check.
TAIL = 8  # The last lines of an upgrade's output kept for the page.
# 交付进度 (``pipeline``, core/delivery_pipeline.py): its files looked at (a stat each) at most every PIPELINE_LOOK_SECONDS by
# ``stamps``, and the view built again at least every PIPELINE_REDO_SECONDS (a process gone or a tab no longer seen moves it
# with no file moving).
PIPELINE_LOOK_SECONDS, PIPELINE_REDO_SECONDS = 5.0, 60
# Terminal-only scroll hints and parenthetical doc-reference notes; keep bare paths inside real git errors intact.
TERMINAL_HINT_RE = re.compile(
    r"[。；，\s]*按上面[“\"']?拦下[”\"']?的项处理(?:（[^）]*）|\([^)]*\))?"
    r"|[（(][^）)]*docs/[\w./-]+[^）)]*[）)]"
)
DONE, PARTIAL, FAILED = "done", "partial", "failed"
RUNNING = "running"
WEB_UNDONE, DEPLOY_RUNNING = 4, 3  # The exit codes ``run`` gives meaning to (the extension's dev/install.py upgrade).
# The wrapper of ``run``: its output into the log, then its end written over ``<state>/upgrade/run.json`` (stdlib only, no file of
# this release needed: the release it started from may be gone from the service by the time it ends). Its write is
# core/state.py atomic_write_bytes's, which it cannot import: a private temp file of its own next to the record, renamed over it.
WRAPPER = r"""
import json, os, subprocess, sys, tempfile, time
record, log, argv = sys.argv[1], sys.argv[2], sys.argv[3:]


def update(**fields):
    try:
        with open(record) as got:
            row = json.load(got)
    except (OSError, ValueError):
        row = {}
    row.update(fields)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(record) + ".", suffix=".tmp", dir=os.path.dirname(record))
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(row, out, ensure_ascii=False)
        os.replace(tmp, record)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


update(pid=os.getpid())
with open(log, "ab") as out:
    try:
        code = subprocess.call(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
    except OSError as exc:
        out.write(f"{type(exc).__name__}: {exc}\n".encode())
        code = 127
try:
    with open(log, errors="replace") as got:
        tail = [line.rstrip() for line in got.read().splitlines() if line.strip()][-%d:]
except OSError:
    tail = []
web_failed = False
for line in reversed(tail):
    text = line.strip()
    if text.startswith("[网页] 更新好了"):
        break
    if text.startswith("[网页] 没更新上"):
        web_failed = True
        break
state = ("partial" if web_failed else "done") if code == 0 else ("partial" if code == 4 else "failed")
update(state=state, code=code, finished_at=time.time(), tail=tail)
""" % TAIL


_shared: dict = {}
_shared_lock = threading.Lock()


def shared(state_dir, log=lambda text: None) -> "SelfUpgrade":
    """The SelfUpgrade of ``state_dir`` this process shares (made at the first call, with that call's ``log``)."""
    key = str(Path(state_dir).resolve())
    with _shared_lock:
        found = _shared.get(key)
        if found is None:
            found = _shared[key] = SelfUpgrade(state_dir, log)
        return found


def config(home=None, state_dir=None) -> dict | None:
    """``{"by", "status", "run"}`` of the upgrader of the bot of ``state_dir`` (core/upgrader.py places: the first of
    ``<state dir>/upgrade.json`` and ``<data home>/upgrade.json`` that exists) when both are commands (lists of words, the first an
    absolute path); None when there is none or it is not that (never the data home's then: it may be another bot's)."""
    for path in upgrader.places(Path(home) if home else data_home(), state_dir):
        try:
            found = json.loads(path.read_text())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return None
        break
    else:
        return None
    if not isinstance(found, dict):
        return None
    for name in ("status", "run"):
        argv = found.get(name)
        if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv) and os.path.isabs(argv[0])):
            return None
    return {"by": str(found.get("by") or ""), "status": list(found["status"]), "run": list(found["run"])}


def read(path) -> dict:
    try:
        found = json.loads(Path(path).read_text())
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def write(path, data) -> None:
    write_json(Path(path), data, ensure_ascii=False)


def fresh(parent, name) -> Path:
    """``parent/name`` made now, else ``name-2``, ``name-3``…: another bot of the data home whose upgrade started the same
    second made it first, and two upgrades never write one log."""
    parent = Path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    for number in range(1, 1000):
        folder = parent / (name if number == 1 else f"{name}-{number}")
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        return folder
    raise FileExistsError(str(parent / name))


def alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


def last_json(text) -> dict:
    """The last line of ``text`` that is a JSON object; {} when none is."""
    for line in reversed(str(text or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                found = json.loads(line)
            except ValueError:
                continue
            if isinstance(found, dict):
                return found
    return {}


def clean_releases(items) -> list[dict]:
    """Bounded structured release entries for the page (data contract v71), invalid entries dropped."""
    out = []
    for raw in items or ():
        if not isinstance(raw, dict):
            continue
        ver = versions.clip(raw.get("version") or "", 48)
        if not ver:
            continue
        date = str(raw.get("date") or "").strip()
        highlights = [versions.clip(item, versions.HIGHLIGHT_CHARS) for item in (raw.get("highlights") or ())
                      if isinstance(item, str) and item.strip()][:versions.MAX_HIGHLIGHTS]
        breaking = [versions.clip(item, versions.HIGHLIGHT_CHARS) for item in (raw.get("breaking") or ())
                    if isinstance(item, str) and item.strip()][:versions.MAX_BREAKING]
        entry = {"version": ver, "date": date if versions.DATE_RE.fullmatch(date) else "",
                 "title": versions.clip(raw.get("title") or "", versions.TITLE_CHARS), "highlights": highlights}
        if breaking:
            entry["breaking"] = breaking
        out.append(entry)
        if len(out) >= versions.MAX_RELEASES:
            break
    return out


def _non_neg_int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def clean_web_text(text, limit=300) -> str:
    """Strip local absolute paths and terminal-only doc/scroll hints from installer messages shown on the page."""
    cleaned = TERMINAL_HINT_RE.sub("", no_paths(text)).strip()
    cleaned = re.sub(r"[；，\s]+$", "", cleaned)
    return versions.clip(cleaned, limit)


def clean_blockers(items) -> list[dict]:
    """Bounded structured blocker items for the page ({code, title, detail?, action?}), empty titles dropped."""
    out = []
    for raw in items or ():
        if not isinstance(raw, dict):
            continue
        title = clean_web_text(raw.get("title") or "", 200)
        if not title:
            continue
        entry = {"code": versions.clip(str(raw.get("code") or "blocked").strip(), 48) or "blocked", "title": title}
        detail = clean_web_text(raw.get("detail") or "", 300)
        action = clean_web_text(raw.get("action") or "", 300)
        if detail:
            entry["detail"] = detail
        if action:
            entry["action"] = action
        out.append(entry)
        if len(out) >= BLOCKERS:
            break
    return out


def tail_blockers(tail) -> list[dict]:
    """Extract structured blocker items from an upgrade log's tail (machine-readable [拦下JSON] line or legacy summary JSON)."""
    for line in reversed(tail or ()):
        text = str(line).strip()
        if not text.startswith(upgrader.BLOCKER_JSON_PREFIX):
            continue
        raw_json = text[len(upgrader.BLOCKER_JSON_PREFIX):].strip()
        try:
            parsed = json.loads(raw_json)
        except ValueError:
            continue
        if isinstance(parsed, list):
            cleaned = clean_blockers(parsed)
            if cleaned:
                return cleaned
    for line in reversed(tail or ()):
        text = str(line)
        pos = text.find("拦下：{")
        if pos < 0:
            continue
        raw_json = text[pos + len("拦下："):].strip()
        try:
            found, _ = json.JSONDecoder().raw_decode(raw_json)
        except ValueError:
            continue
        if isinstance(found, dict):
            cleaned = clean_blockers(upgrader.precheck_blockers({"pre": found}))
            if cleaned:
                return cleaned
    return []


def clean_status(found) -> dict:
    """What the page reads of ``status``'s answer, each field of its type (a newer installer's extra fields are dropped)."""
    web = found.get("web") if isinstance(found.get("web"), dict) else None
    changes = []
    for each in found.get("changes") or ():
        if isinstance(each, dict) and each.get("subject"):
            at = each.get("at")
            changes.append({"repo": versions.clip(each.get("repo") or "", 60), "sha": str(each.get("sha") or "")[:12],
                            "subject": versions.clip(each["subject"], 300),
                            "at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0})
    count = _non_neg_int(found.get("count"))
    total = count if count is not None else len(changes)
    core_count = _non_neg_int(found.get("core_count"))
    ext_count = _non_neg_int(found.get("ext_count"))
    web_count = _non_neg_int(found.get("web_count"))
    if core_count is None and ext_count is None and len(changes) >= total and total > 0:
        ext_count = sum(1 for row in changes if row["repo"] == "covey-internal")
        core_count = len(changes) - ext_count
    blockers = clean_blockers(found.get("blockers"))
    cleaned = {"live": str(found.get("live") or ""), "latest": str(found.get("latest") or ""),
               "bridge": found.get("bridge") is True,
               "web": None if web is None else {"kind": str(web.get("kind") or ""), "current": web.get("current") is True,
                                                "manual": web.get("manual") is True},
               "count": total,
               "changes": changes[:CHANGES], "blocked": clean_web_text(found.get("blocked") or "", 300),
               "live_version": versions.clip(found.get("live_version") or "", 48),
               "latest_version": versions.clip(found.get("latest_version") or "", 48),
               "channel": versions.clip(found.get("channel") or "", 24),
               "releases": clean_releases(found.get("releases"))}
    if core_count is not None:
        cleaned["core_count"] = core_count
    if ext_count is not None:
        cleaned["ext_count"] = ext_count
    if web_count is not None:
        cleaned["web_count"] = web_count
    if blockers:
        cleaned["blockers"] = blockers
    return cleaned


def log_name(log, home) -> str:
    """Where an upgrade's log is, for the page: under the data home relative to it, else its folder's name."""
    if not log:
        return ""
    path = Path(str(log))
    try:
        return str(path.relative_to(home))
    except ValueError:
        return path.parent.name or path.name


def available(status) -> bool:
    """Whether an upgrade would change something: the Bridge, or a page the upgrade updates that is not at the latest yet."""
    web = status.get("web") or {}
    return bool(status.get("latest")) and (status.get("bridge") is True
                                           or (bool(web) and not web.get("current") and not web.get("manual")))


def _web_failure_detail(tail: list[str]) -> str:
    """Return the latest explicit web-upgrade failure reason from ``tail`` when not superseded by a later web success."""
    for line in reversed(tail):
        if line.startswith("[网页] 更新好了"):
            return ""
        if line.startswith("[网页] 没更新上"):
            why = line.removeprefix("[网页]").strip()
            if why.startswith("没更新上") and "：" in why:
                why = why.split("：", 1)[1].strip()
            return why or "请查看日志"
    return ""


def outcome(run) -> tuple:
    """(state, message) of an upgrade from the page or CLI that ended, by its exit code and the last lines it said.
    The message is the detail only: the page says the state itself (上次更新好了, 只更新了机器人, 没更新成)."""
    code, tail = run.get("code"), [str(line).strip() for line in run.get("tail") or ()]

    def said(*starts):
        return next((line for line in reversed(tail) if line.startswith(starts)), "")

    web_fail = _web_failure_detail(tail)
    if code == 0:
        if run.get("web_failed") is True or web_fail:
            return PARTIAL, web_fail or "网页未更新成功，请查看日志"
        if run.get("by") == "cli":
            if run.get("scope") == "bridge":
                return DONE, "服务已通过命令行更新"
            return DONE, "服务与网页已通过命令行更新" + ("，刷新页面即可生效" if said("[网页] 更新好了") else "")
        return DONE, "服务与网页均已更新" + ("，刷新页面即可生效" if said("[网页] 更新好了") else "")
    if code == WEB_UNDONE:
        why = web_fail or said("[网页]").removeprefix("[网页]").strip()
        if why.startswith("没更新上") and "：" in why:
            why = why.split("：", 1)[1].strip()  # "没更新上（Bridge 已经是新版，不用回滚）：<原因>"
        return PARTIAL, why or "请查看日志"
    if code == DEPLOY_RUNNING:
        if web_fail:
            return PARTIAL, web_fail
        return FAILED, "已有部署任务运行中，请等待结束后重试"
    why = said("停在这里", "预检没过", "部署没有全部通过") or (tail[-1] if tail else "")
    cleaned_why = clean_web_text(why, 300)
    if cleaned_why.startswith("预检没过"):
        blockers = tail_blockers(tail)
        if blockers and "：" not in cleaned_why:
            cleaned_why = f"{cleaned_why}：{'；'.join(item['title'] for item in blockers[:3])}"
    return FAILED, cleaned_why or f"退出码 {code}，请查看日志"


def _find_git_root(path: Path) -> Path | None:
    """Return the nearest ancestor containing ``.git`` (dir or worktree file), or None."""
    try:
        cur = path if path.is_dir() else path.parent
    except OSError:
        return None
    for candidate in (cur, *cur.parents):
        try:
            if (candidate / ".git").exists():
                return candidate
        except OSError:
            return None
    return None


def _repo_for_command(argv, cwd):
    """Best-effort repository path for ``argv`` so ``core.sshCommand`` is inspected before injecting GIT_SSH_COMMAND.

    Returns None when neither ``argv`` nor ``cwd`` identifies a git repository, preventing the parent process from
    injecting ``GIT_SSH_COMMAND`` and shadowing a child repository's own ``core.sshCommand``.
    """
    value_flags = ("--data-home", "--state-dir", "-c", "-m")
    if isinstance(argv, (list, tuple)):
        skip_next = False
        for idx, item in enumerate(argv):
            text = str(item)
            if skip_next:
                skip_next = False
                continue
            if text == "--repo" and idx + 1 < len(argv):
                return argv[idx + 1]
            if text.startswith("--repo="):
                return text.split("=", 1)[1]
            if text in value_flags:
                skip_next = True
        skip_next = False
        for idx, item in enumerate(argv):
            text = str(item)
            if skip_next:
                skip_next = False
                continue
            if text in value_flags:
                skip_next = True
                continue
            if text.endswith(("/scripts/upgrade.sh", "/dev/install.py")) or text in ("scripts/upgrade.sh", "dev/install.py"):
                return Path(text).resolve().parent.parent
            if text and not text.startswith("-") and (text.endswith((".py", ".sh")) or idx == 0):
                cand = Path(text)
                if not cand.is_absolute() and cwd:
                    cand = Path(cwd) / cand
                if cand.exists():
                    root = _find_git_root(cand.resolve())
                    if root is not None:
                        return root
    if cwd:
        return _find_git_root(Path(cwd).resolve())
    return _find_git_root(Path.cwd())


def run_status_command(argv, *, capture_output=True, text=True, timeout=STATUS_SECONDS,
                       stdin=subprocess.DEVNULL, cwd=None, env=None) -> subprocess.CompletedProcess:
    """Run the upgrader's status command in its own process group with non-interactive git defaults so auth prompts
    or pagers never hang and timeouts terminate child processes too."""
    stdout = subprocess.PIPE if capture_output else None
    stderr = subprocess.PIPE if capture_output else None
    repo = _repo_for_command(argv, cwd)
    proc_env = upgrader.non_interactive_git_env(env, repo=repo, inject_ssh=repo is not None)
    proc = subprocess.Popen(argv, stdin=stdin, stdout=stdout, stderr=stderr, text=text,
                            cwd=cwd, env=proc_env, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            out, err = proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            out, err = proc.communicate()
        raise subprocess.TimeoutExpired(argv, timeout, output=out, stderr=err)
    except BaseException:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


class SelfUpgrade:
    """This deployment's upgrade from the page. ``state_dir``: the Bridge's; ``home``: the data home (``data_home()`` by default);
    ``log(text)``: the Bridge's log."""

    def __init__(self, state_dir, log=lambda text: None, home=None, popen=subprocess.Popen, run=run_status_command,
                 clock=time.time) -> None:
        self.state = Path(state_dir)
        self.folder = self.state / FOLDER
        self.home = Path(home) if home else None
        self.log, self.popen, self.run_status, self.clock = log, popen, run, clock
        self.check_lock = threading.Lock()  # One check at a time: the thread's, the page's 检查更新, the one before an upgrade.
        # One ``start`` at a time: its check takes up to minutes before run.json says running, and a second one meanwhile (the
        # page's click and the daily automatic one) would start a second upgrade and write run.json over the first's.
        self.start_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._inflight: threading.Event | None = None
        self._inflight_result: dict | None = None
        self._reserved = False
        self.checking = False
        self.started = clock()
        self.pipeline_watched: tuple = ()  # What the last ``pipeline`` read (core/delivery_pipeline.py Sources.watched).
        self.pipeline_looked: tuple = (0.0, None)  # (when ``stamps`` last looked at them, what it saw).

    def config(self) -> dict | None:
        return config(self.home, self.state)

    def on(self) -> bool:
        return self.config() is not None

    @property
    def status_path(self) -> Path:
        return self.folder / upgrader.STATUS

    @property
    def run_path(self) -> Path:
        return self.folder / upgrader.RUN

    # -- checking --------------------------------------------------------------------------------------------------------

    def trigger_check(self, on_done=None) -> bool:
        """Atomically start one background check thread; returns False if a check is already running or queued."""
        with self._state_lock:
            if self.checking or self._reserved or self._inflight is not None:
                return False
            self._reserved = True
            self.checking = True

        def worker():
            try:
                self.check(wait=True)
            except Exception as exc:  # noqa: BLE001 - background web check never crashes
                self.log(f"web upgrade check failed: {type(exc).__name__}")
            finally:
                with self._state_lock:
                    self._reserved = False
                    if self._inflight is None:
                        self.checking = False
            if on_done is not None:
                try:
                    on_done()
                except Exception as exc:  # noqa: BLE001 - periodic pass pushes it next tick
                    self.log(f"web upgrade check not pushed: {type(exc).__name__}")

        threading.Thread(target=worker, name="web-upgrade-check", daemon=True).start()
        return True

    def check(self, wait: bool = False) -> dict:
        """Run ``status`` once with in-process singleflight deduplication and keep its answer; when another check is
        already in flight, ``wait=True`` waits for and reuses its fresh result while ``wait=False`` returns the cached
        status immediately. Never raises."""
        cfg = self.config()
        if cfg is None:
            return {}
        with self._state_lock:
            acquired = self.check_lock.acquire(blocking=False)
            if acquired:
                inflight = None
                self._inflight = threading.Event()
                self._inflight_result = None
                self.checking = True
            else:
                inflight = self._inflight
        if not acquired:
            if wait and inflight is not None:
                inflight.wait(timeout=STATUS_SECONDS + 5)
                with self._state_lock:
                    shared_res = self._inflight_result
                if isinstance(shared_res, dict):
                    return dict(shared_res)
            return read(self.status_path)
        result: dict | None = None
        try:
            if self.running():
                result = read(self.status_path)  # It pulls the checkouts: a check now would read them half way.
                return result
            kept = read(self.status_path)
            try:
                done = self.run_status(cfg["status"], capture_output=True, text=True, timeout=STATUS_SECONDS,
                                       stdin=subprocess.DEVNULL, cwd=str(self.home or data_home()))
                found = last_json(done.stdout)
                if found:
                    error = ""
                else:
                    raw_out = done.stderr or done.stdout or ""
                    if raw_out.strip():
                        classified = upgrader.classify_fetch_error(raw_out, done.returncode)
                        error = (classified["message"] if classified["code"] != "fetch_failed"
                                 else upgrader.sanitize_git_text(raw_out, 300))
                    else:
                        error = f"检查没有结果（退出码 {done.returncode}）"
            except subprocess.TimeoutExpired:
                found = {}
                error = (f"检查超过 {STATUS_SECONDS} 秒没结束（常见原因：未配免密 SSH 或仓库级局部代理导致拉取卡住）")
            except OSError as exc:
                found, error = {}, f"检查没能运行：{type(exc).__name__}"
            status = {**kept, **clean_status(found)} if found else dict(kept)
            clipped_error = upgrader.sanitize_git_text(error, 300) if error else ""
            status.update(checked_at=self.clock(), error=clipped_error)
            write(self.status_path, status)
            if clipped_error:
                self.log(f"self upgrade: check failed: {upgrader.sanitize_git_text(clipped_error, 200)}")
            result = status
            return status
        finally:
            with self._state_lock:
                self._inflight_result = dict(result) if isinstance(result, dict) else None
                done_event = self._inflight
                self._inflight = None
                if not self._reserved:
                    self.checking = False
                self.check_lock.release()
            if done_event is not None:
                done_event.set()

    def resolve_running_release(self) -> str:
        """The release id under ``<data home>/releases/`` this process runs from, or '' when run from a checkout."""
        try:
            rel = Path(__file__).resolve().relative_to(((self.home or data_home()) / "releases").resolve())
        except (OSError, ValueError):
            return ""
        return upgrader.normalize_release(rel.parts[0]) if len(rel.parts) > 1 else ""

    def due(self, now=None) -> bool:
        """Whether the thread checks now: the first time FIRST_CHECK_SECONDS after the start, then CHECK_SECONDS apart,
        AFTER_RUN_SECONDS after an upgrade ended later than the last check, or AFTER_RUN_SECONDS after starting on a
        different release than the last check saw (at most once before normal CHECK_SECONDS throttling resumes)."""
        now = self.clock() if now is None else now
        status = read(self.status_path)
        checked = status.get("checked_at") or 0
        run = read(self.run_path)
        if run.get("finished_at") and run["finished_at"] > checked and now - run["finished_at"] >= AFTER_RUN_SECONDS:
            return True
        if self.running() or self.checking:
            return False
        running_rel = self.resolve_running_release()
        status_live = status.get("live")
        if (running_rel and status_live
                and checked < self.started
                and running_rel != upgrader.normalize_release(status_live)
                and now - self.started >= AFTER_RUN_SECONDS):
            return True
        if now - self.started < FIRST_CHECK_SECONDS:
            return False
        return now - checked >= CHECK_SECONDS

    # -- the upgrade -----------------------------------------------------------------------------------------------------

    def running(self) -> dict | None:
        """The upgrade from the page under way: ``run.json`` with no end and its wrapper alive."""
        run = read(self.run_path)
        if run.get("state") != RUNNING or "code" in run:
            return None
        if run.get("pid"):
            return run if alive(run["pid"]) else None
        return run if self.clock() - (run.get("started_at") or 0) < SPAWN_SECONDS else None

    def start(self, op_id, status=None, by="page") -> str:
        """Check (or take ``status``, a check made just now), then start ``run`` for the operation ``op_id``: the page's, or
        ``by`` "auto" the daily automatic upgrade's (app/panels/auto_upgrade.py); what the ack says. ValueError: nothing started, and why."""
        cfg = self.config()
        if cfg is None:
            raise ValueError("这台 Covey 没配网页上升级（状态目录和数据根里都没有 upgrade.json）：在终端里按安装说明升级")
        if not self.start_lock.acquire(blocking=False):
            raise ValueError("已经在升级了：等它做完")
        try:
            return self._start(cfg, op_id, status, by)
        finally:
            self.start_lock.release()

    def _start(self, cfg, op_id, status, by) -> str:
        if self.running():
            raise ValueError("已经在升级了：等它做完")
        status = self.check(wait=True) if status is None else status
        if status.get("error") and not status.get("latest"):
            raise ValueError(f"查不到新版本：{no_paths(status['error'])}")
        if status.get("blocked"):
            raise ValueError(f"现在不能升级：{no_paths(status['blocked'])}")
        if not available(status):
            raise ValueError("已经是最新，不用升级")
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
        log = fresh((self.home or data_home()) / "deploy-runs", f"{stamp}-{'auto' if by == 'auto' else 'page'}") / "upgrade.log"
        record = {"state": RUNNING, "op_id": str(op_id), "by": str(by), "started_at": self.clock(), "log": str(log),
                  "from": status.get("live") or "", "to": status.get("latest") or "",
                  "from_version": status.get("live_version") or "", "to_version": status.get("latest_version") or "",
                  "channel": status.get("channel") or ""}
        write(self.run_path, record)
        argv = [sys.executable, "-B", "-I", "-c", WRAPPER, str(self.run_path), str(log), *cfg["run"]]
        try:
            # Its own session: the deploy it does restarts this Bridge, and stopping the Bridge's process group never reaches it.
            process = self.popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 cwd=str(log.parent), start_new_session=True)
        except OSError as exc:
            write(self.run_path, {**record, "state": FAILED, "code": 127, "finished_at": self.clock(), "tail": [f"{type(exc).__name__}: {exc}"]})
            raise ValueError(f"升级没能开始：{type(exc).__name__}") from None
        threading.Thread(target=process.wait, daemon=True, name="self-upgrade-reaper").start()
        self.log(f"self upgrade: started pid={process.pid} {record['from']} -> {record['to']}")
        target_label = record["to_version"] or record["to"]
        to = f" {target_label}" if target_label else ""
        return f"开始升级到{to}：机器人会重启几秒（在跑的任务不中断），网页要重新部署，几分钟后刷新页面"

    # -- what the page reads ---------------------------------------------------------------------------------------------

    def view(self) -> dict:
        """The ``settings`` item ``upgrade`` (data contract v39, docs/web.md 版本与更新), naming no local path (no_paths, log_name):
        logs under the data home relative to it."""
        status, run = read(self.status_path), read(self.run_path)
        shown = clean_status(status)
        shown["blocked"] = clean_web_text(shown["blocked"], 300)
        running = self.running()
        home = self.home or data_home()
        last = None
        if "code" in run:
            state, message = outcome(run)
            raw_tail = run.get("tail") or ()
            tail = [versions.clip(no_paths(line), 300) for line in raw_tail
                    if not str(line).strip().startswith(upgrader.BLOCKER_JSON_PREFIX)][-TAIL:]
            last_blockers = tail_blockers(raw_tail) if state == FAILED else []
            last = {"state": state, "message": clean_web_text(message, 300), "at": run.get("finished_at") or 0,
                    "release": run.get("to") or "", "log": log_name(run.get("log"), home),
                    "tail": tail}
            if last_blockers:
                last["blockers"] = last_blockers
            if run.get("to_version"):
                last["version"] = str(run["to_version"])
        elif run.get("state") == RUNNING and running is None:
            last = {"state": FAILED, "message": "升级进程不见了，没有留下结果（结果不确定）：看日志", "at": run.get("started_at") or 0,
                    "release": run.get("to") or "", "log": log_name(run.get("log"), home), "tail": []}
            if run.get("to_version"):
                last["version"] = str(run["to_version"])
        if last is not None and last["state"] != DONE:
            checked_at = float(status.get("checked_at") or 0)
            run_at = float(last["at"] or 0)
            live = upgrader.normalize_release(shown["live"])
            if live and checked_at > run_at and not status.get("error"):
                web = shown["web"]
                web_ok = web is None or web["current"] or web["manual"]
                web_caught_up = web is None or web["current"]
                run_from = upgrader.normalize_release(run.get("from"))
                run_to = upgrader.normalize_release(run.get("to"))
                if last["state"] == PARTIAL and (web_caught_up or (run_to and live != run_to)):
                    last = None
                elif last["state"] == FAILED and (
                    (run_from and live != run_from) or (run_to and live == run_to and web_ok)
                ):
                    last = None
        out = {**shown, "available": available(shown) and running is None,
               "checked_at": status.get("checked_at") or 0, "checking": self.checking,
               "error": no_paths(status.get("error") or ""),
               "running": None if running is None else {"op_id": running.get("op_id") or "",
                                                         "started_at": running.get("started_at") or 0,
                                                         "log": log_name(running.get("log"), home)},
               "last": last}
        found = self.pipeline()
        if found is not None:
            out["pipeline"] = found
        return out

    def pipeline(self) -> dict | None:
        """交付进度 (core/delivery_pipeline.py view, docs/web.md 数据约定 v92), the item's optional ``pipeline``: a page that does
        not know it drops it. None when it would not fit or could not be built (logged): the rest of the item goes on.
        Keeps what it read for ``stamps``."""
        try:
            src = delivery_pipeline.gather(self.state, home=self.home or data_home())
            self.pipeline_watched = src.watched
            found = delivery_pipeline.view(src)
        except Exception as exc:  # noqa: BLE001 - a progress file of an odd shape leaves the field out, not the item
            self.log(f"self upgrade: 交付进度 not built: {type(exc).__name__}: {exc}")
            return None
        if found is None:
            self.log(f"self upgrade: 交付进度 over {delivery_pipeline.MAX_BYTES} bytes, left out of the item")
        return found

    def stamps(self) -> tuple:
        """What ``view`` reads, by stat: the page's item is built again only when one changed (or a full look)."""
        out = [self.checking]
        for path in (self.status_path, self.run_path):
            try:
                info = path.stat()
                out.append((info.st_mtime_ns, info.st_size, info.st_ino))
            except OSError:
                out.append(None)
        out.append(self.running() is not None)
        now = self.clock()
        if now - self.pipeline_looked[0] >= PIPELINE_LOOK_SECONDS:
            self.pipeline_looked = (now, (delivery_pipeline.stamps(self.pipeline_watched), int(now // PIPELINE_REDO_SECONDS)))
        out.append(self.pipeline_looked[1])
        return tuple(out)
