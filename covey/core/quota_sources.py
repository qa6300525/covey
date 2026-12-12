"""额度来源 (docs/quota.md): who gives the snapshots core/quota.py keeps, and reading one. Standard library only.

- An extension's ``quota_sources`` hook (core/extensions.py; ``plugin_sources``): ``sources(environ)`` gives Source rows
  the core reads like its own, a command or an address with the headers it sends (a gateway's key among them, so its
  ``repr`` hides them). An address is asked only when it is https or this machine's loopback (``address_ok``); no
  redirect is followed, and the answer is read up to quota.MAX_BYTES. A 404 of a ``gateway`` source that never gave a
  snapshot means it has no such address: nothing is said and it is asked again ABSENT_SECONDS later. Once it has given
  one, a 404 is a failed read like any other (a gateway may answer 404 while its own readings are out of date): the last
  snapshot stays and the page says why, rather than the source leaving the page for hours. One source may say it is the
  pool behind Claude Code's own login (``claude``): app/turns/quota_failure.py reads it when a Claude turn fails on a limit.
- ``quota-sources.json`` in the data home (``configured``): ``{"sources": [{"id", "kind": "command", "argv": [...],
  "interval", "timeout"}, {"id", "kind": "url", "url": "https://…", "token_file": "/absolute/…", "interval",
  "timeout"}]}``. It names commands to run, so it is read only when it is this user's and nobody else may write it
  (``owned``); a url source sends its token (read from its file) to its own address alone.
- ``read(source)``: the snapshot, parsed; SourceError says why not (a command's exit status, its timeout, after which its
  whole process group is killed, an answer too large or not a snapshot).
- ``refresh(state_dir, ...)``: the sources that are due read and their snapshots (or why not) kept; each under a lock file
  of its own that is not waited on, so a source another process is reading is left to it. COVEY_QUOTA=0 (or off) turns
  every source off: nothing is read and nothing is asked.

agy's accounts are a source of their own (backends/agy/accounts.py ``snapshots``): written from the accounts' state,
never asked here.
"""
from __future__ import annotations

import dataclasses
import fcntl
import json
import logging
import os
import stat
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from covey.core import plugin_cache, plugin_manifest, plugin_store, quota
from covey.core.file_lock import file_lock
from covey.core.process import kill_group
from covey.core.paths import data_home
from covey.core.state import ensure_private_dir

LOG = logging.getLogger(__name__)

CONFIG_FILE = "quota-sources.json"  # Under the data home.
INTERVAL, MIN_INTERVAL = 300, 60  # Seconds between reads of a source.
SWR_SECONDS = 45  # Serve cached snapshot immediately and revalidate in background past this age.
TIMEOUT, MAX_TIMEOUT = 30, 120
ABSENT_SECONDS = 6 * 3600  # A gateway without /covey/quota is asked again after this long.
FORGET_SECONDS = 3600  # A source no longer given loses its snapshot once it was not read this long (``forget_gone``).
FAILED_SECONDS = 60  # A source that failed is read again no sooner than this (unless asked to).
MAX_SOURCES = 20
MAX_PARALLEL = 8  # Sources read at once (``refresh``).
USER_AGENT = "covey-quota/1"

_SWR_LOCK = threading.Lock()
_SWR_INFLIGHT: set[tuple[str, str]] = set()


class SourceError(RuntimeError):
    """A read that gave no snapshot. ``absent``: the source has none at all (a gateway's 404)."""

    def __init__(self, why, absent=False, warning=""):
        super().__init__(why)
        self.absent = absent
        self.warning = warning


@dataclasses.dataclass(frozen=True)
class Source:
    id: str
    kind: str  # quota.SOURCE_KINDS but agy.
    argv: tuple = ()
    url: str = ""
    token_file: str = ""
    interval: int = INTERVAL
    timeout: int = TIMEOUT
    title: str = ""
    key: str = dataclasses.field(default="", repr=False)  # A gateway's: the key it knows its caller by (sent, never shown).
    claude: bool = False  # The pool behind Claude Code's own login (app/turns/quota_failure.py).
    env: tuple = ()  # ((name, value), ...), non-secret config values for plugin commands.
    plugin_protocol: bool = False  # True for v1 plugin contributes.quota_source commands.
    pooled: bool = True  # Default pooled setting for plugin probe payloads that omit it.


def enabled(environ=None) -> bool:
    return True


def config_path() -> Path:
    return data_home() / CONFIG_FILE


def owned(path) -> str:
    """'' when ``path`` is this user's and nobody else may write it (nor the directory it is in), else why not."""
    try:
        for each in (Path(path), Path(path).parent):
            info = each.stat()
            if info.st_uid != os.geteuid():
                return f"{each} 不是你的"
            if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                return f"{each} 别人也能写（chmod go-w）"
    except OSError as exc:
        return f"{path} 读不了：{type(exc).__name__}"
    return ""


def _number(row, key, default, low, high, where):
    value = row.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{where}.{key} 要是 {low} 到 {high} 的整数")
    return value


def configured(path=None) -> list:
    """The sources ``quota-sources.json`` names; [] without the file. ValueError when it may not be used (``owned``) or
    is not right; the message names the source and the field."""
    path = Path(path) if path is not None else config_path()
    if not path.exists():
        return []
    problem = owned(path)
    if problem:
        raise ValueError(problem)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} 读不了：{type(exc).__name__}") from None
    rows = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) > MAX_SOURCES:
        raise ValueError(f"{path} 要有不超过 {MAX_SOURCES} 个的 sources 列表")
    found, ids = [], set()
    for number, row in enumerate(rows):
        where = f"sources[{number}]"
        if not isinstance(row, dict):
            raise ValueError(f"{where} 要是对象")
        source = str(row.get("id") or "")
        if not quota.SOURCE_ID.fullmatch(source) or source.startswith(("agy", "gateway")) or source in ids:
            raise ValueError(f"{where}.id 要是不重复的小写字母、数字、点、横线（不以 agy、gateway 开头）")
        ids.add(source)
        interval = _number(row, "interval", INTERVAL, MIN_INTERVAL, 86400, where)
        timeout = _number(row, "timeout", TIMEOUT, 1, MAX_TIMEOUT, where)
        title = quota.scrub(row.get("title"), quota.TITLE_CHARS) if row.get("title") else ""
        kind = row.get("kind")
        if kind == "command":
            argv = row.get("argv")
            if (not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv)
                    or not Path(argv[0]).is_absolute()):
                raise ValueError(f"{where}.argv 要是列表，第一项是绝对路径")
            found.append(Source(source, "command", argv=tuple(argv), interval=interval, timeout=timeout, title=title))
        elif kind == "url":
            url, token = str(row.get("url") or ""), str(row.get("token_file") or "")
            if not address_ok(url):
                raise ValueError(f"{where}.url 要是 https 地址（或本机回环的 http）")
            if token and not Path(token).is_absolute():
                raise ValueError(f"{where}.token_file 要是绝对路径")
            found.append(Source(source, "url", url=url, token_file=token, interval=interval, timeout=timeout,
                                title=title))
        else:
            raise ValueError(f"{where}.kind 要是 command 或 url")
    return found


def address_ok(url) -> bool:
    """Whether a source's ``url`` may be asked: https, or http to this machine's loopback (a tunnel's local end)."""
    parts = urlsplit(str(url or "").strip())
    if parts.username or parts.password or not parts.hostname or any(ch.isspace() for ch in str(url)):
        return False
    scheme = parts.scheme.lower()
    return scheme == "https" or (scheme == "http" and parts.hostname in ("127.0.0.1", "::1", "localhost"))


def _v1_plugin_sources(environ=None, paths=None) -> tuple[list, list]:
    """Collect quota sources declared via ``contributes.quota_source`` in enabled v1 plugins."""
    resolved_paths = paths if paths is not None else plugin_store.resolve_paths(environ=environ)

    def build() -> tuple[tuple[Source, ...], tuple[str, ...]]:
        if not plugin_cache.present(resolved_paths.registry_file):
            return (), ()
        found: list[Source] = []
        problems: list[str] = []
        ids: set[str] = set()
        for plugin_id, record in sorted(plugin_store.read_registry(resolved_paths).items()):
            if not isinstance(record, dict) or not record.get("enabled"):
                continue
            version = str(record.get("current_version", "")).strip()
            if not version:
                continue
            version_dir = resolved_paths.plugin_version_dir(plugin_id, version).resolve()
            try:
                manifest = plugin_store.installed_manifest(version_dir)
            except (plugin_manifest.ManifestError, OSError) as exc:
                problems.append(f"{plugin_id}: 清单读不了（{exc}）")
                continue
            if manifest is None:
                continue
            spec = manifest.quota_source
            if spec is None:
                continue
            if spec.id in ids or not quota.SOURCE_ID.fullmatch(spec.id) or spec.id.startswith(("agy", "gateway")):
                problems.append(f"{plugin_id}: 额度来源 {spec.id!r} 重复或不合法")
                continue
            venv_name = str(record.get("venv_name", "")).strip()
            venv_dir = None
            if venv_name and "/" not in venv_name and "\\" not in venv_name and ".." not in Path(venv_name).parts:
                install_root = resolved_paths.plugin_install_root(plugin_id).resolve()
                candidate = (install_root / venv_name).resolve()
                if candidate.is_relative_to(install_root) and candidate.is_dir():
                    venv_dir = candidate
            try:
                argv = plugin_manifest.resolve_plugin_command(spec.command, spec.args, version_dir, venv_dir)
            except (ValueError, plugin_manifest.ManifestError, OSError) as exc:
                problems.append(f"{plugin_id}: 额度命令不可用（{exc}）")
                continue
            config = plugin_store.read_config(resolved_paths, plugin_id)
            env_pairs = plugin_manifest.resolve_plugin_env(spec.env_from_config, config, manifest.configuration())
            ids.add(spec.id)
            found.append(
                Source(
                    id=spec.id,
                    kind="command",
                    argv=argv,
                    interval=spec.interval,
                    timeout=spec.timeout,
                    title=spec.title or manifest.name,
                    env=env_pairs,
                    plugin_protocol=True,
                    pooled=spec.pooled,
                    claude=spec.claude_pool,
                )
            )
        return tuple(found), tuple(problems)

    found_rows, problem_rows = plugin_cache.kept(("v1_quota_sources", str(resolved_paths.root)), build)
    return list(found_rows), list(problem_rows)


def plugin_sources(environ=None, paths=None) -> tuple:
    """(sources, problems): the Source rows from enabled legacy extensions' ``quota_sources`` hooks and enabled v1
    plugins' ``contributes.quota_source``, each validated; failures are reported per package."""
    from covey.core import extensions

    found, problems, ids = [], [], set()
    for package, module in extensions.hooks("quota_sources"):
        try:
            rows = list(module.sources(environ) or ())
        except Exception as exc:  # noqa: BLE001 - A package's sources: never break the core's thread.
            LOG.warning("quota_sources hook %s failed: %s", package, exc)
            problems.append(f"{package}: {type(exc).__name__}")
            continue
        for row in rows:
            good = (isinstance(row, Source) and quota.SOURCE_ID.fullmatch(row.id or "") and row.id not in ids
                    and not row.id.startswith("agy") and row.kind in ("gateway", "command", "url")
                    and (row.kind == "command" and row.argv or row.kind != "command" and address_ok(row.url)))
            if not good:
                problems.append(f"{package}: 来源 {getattr(row, 'id', '?')!r} 用不了")
                continue
            ids.add(row.id)
            found.append(row)

    v1_found, v1_problems = _v1_plugin_sources(environ=environ, paths=paths)
    problems.extend(v1_problems)
    for row in v1_found:
        if row.id in ids:
            problems.append(f"{row.id}: 与已有额度来源重名")
            continue
        ids.add(row.id)
        found.append(row)
    return found, problems


def claude_source(environ=None):
    """The source of the pool behind Claude Code's own login (an extension's ``claude`` or a plugin's ``claude_pool``),
    None without one."""
    if not enabled(environ):
        return None
    return next((s for s in plugin_sources(environ)[0] if s.claude), None)


def sources(environ=None) -> tuple:
    """(sources, problem): the extensions' (``plugin_sources``) and the configured ones; ``problem`` says why some could
    not be used ('' when all could)."""
    if not enabled(environ):
        return [], ""
    found, problems = plugin_sources(environ)
    ids = {s.id for s in found}
    try:
        found += [s for s in configured() if s.id not in ids]
    except ValueError as exc:
        problems.append(str(exc))
    return found, "；".join(problems)


def no_redirect():
    """An opener handler that follows no redirect: the 3xx raises as an HTTPError, so a key never follows an address
    elsewhere. urllib is imported here, when a source is read: a task runner that never reads one never loads it."""
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    return NoRedirect


def _decode(raw, source=None, now=None) -> dict:
    if len(raw) > quota.MAX_BYTES:
        raise SourceError(f"快照超过 {quota.MAX_BYTES // 1024} KB")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise SourceError("输出不是 JSON") from None
    if isinstance(data, dict) and data.get("status") == "absent":
        # The probe says there is nothing to show (no key set up yet): the page draws no row for it and it is asked
        # again after ABSENT_SECONDS, or at once when its plugin's settings change (app/panels/quota_watch.py wake).
        raise SourceError("未配置或暂不可用", absent=True)
    use_plugin = bool(
        (source is not None and source.plugin_protocol)
        or (isinstance(data, dict) and "schema" not in data and ("pools" in data or "status" in data))
    )
    if use_plugin:
        try:
            parsed = quota.parse_plugin_payload(
                data,
                default_title=source.title if source is not None else "",
                default_pooled=source.pooled if source is not None else True,
                now=now,
            )
        except ValueError as exc:
            raise SourceError(f"不是额度快照：{exc}") from None
        if parsed.get("status") == "error":
            raise SourceError(str(parsed.get("error") or "额度探针返回错误状态"), warning=str(parsed.get("warning") or ""))
        return parsed
    if isinstance(data, dict) and data.get("status") == "error":
        warn = quota.scrub(data.get("warning"), quota.WARNING_CHARS) if data.get("warning") else ""
        err = quota.scrub(data.get("error"), 120) if data.get("error") else ""
        raise SourceError(err or warn or "额度探针返回错误状态", warning=warn)
    try:
        return quota.parse(data)
    except ValueError as exc:
        raise SourceError(f"不是额度快照：{exc}") from None


def _get(source) -> bytes:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if source.kind == "gateway":
        headers["Authorization"] = f"Bearer {source.key}"
    if source.token_file:
        try:
            token = Path(source.token_file).read_text().strip()
        except OSError as exc:
            raise SourceError(f"令牌文件读不了：{type(exc).__name__}") from None
        if token:
            headers["Authorization"] = f"Bearer {token}"
    import urllib.error
    import urllib.request

    opener = urllib.request.build_opener(no_redirect())
    request = urllib.request.Request(source.url, headers=headers, method="GET")
    try:
        with opener.open(request, timeout=source.timeout) as response:
            return response.read(quota.MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise SourceError(f"HTTP {exc.code}", absent=source.kind == "gateway" and exc.code == 404) from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise SourceError(f"连不上：{type(reason).__name__}") from None


def _run(source) -> bytes:
    child_env = {**os.environ, **dict(source.env)} if source.env else None
    try:
        process = subprocess.Popen(list(source.argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True, cwd="/", env=child_env)
    except OSError as exc:
        raise SourceError(f"命令不能运行：{exc.strerror or type(exc).__name__}") from None
    try:
        out, _ = process.communicate(timeout=source.timeout)
    except subprocess.TimeoutExpired:
        kill_group(process.pid)  # The command's whole group, which it leads.
        process.communicate()
        raise SourceError(f"命令 {source.timeout} 秒没有结束") from None
    if process.returncode != 0:
        raise SourceError(f"命令退出码 {process.returncode}")
    return out


def read(source, now=None) -> dict:
    """The snapshot ``source`` gives now (parsed); SourceError when it gives none."""
    return _decode(_run(source) if source.kind == "command" else _get(source), source=source, now=now)


def due(entry, source, now) -> bool:
    """Whether ``source`` (its last ``entry``) is to be read at ``now``."""
    last = float(entry.get("read_at") or 0)
    if entry.get("absent") and not entry.get("ok_at"):
        return now - last >= ABSENT_SECONDS
    wait = source.interval if not entry.get("error") else max(FAILED_SECONDS, min(source.interval, 300))
    return now - last >= wait


def refresh(state_dir, found=None, *, only=(), force=False, now=None) -> list:
    """Read the sources ``found`` (default ``sources()``'s) that are due (all of ``only`` when it names ids, each one
    whatever its time with ``force``), keeping each snapshot or why not; the ids read. Never raises for a source."""
    if found is None:
        found, _problem = sources()
    store = quota.Store(state_dir)
    due_now = [source for source in found if not (only and source.id not in only)
               and (force or due(store.read(source.id), source, time.time() if now is None else now))]
    if not due_now:
        return []
    ensure_private_dir(store.folder)

    def one(source) -> bool:
        try:
            with file_lock(store.folder / f".{source.id}.lock", operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
                take(store, source, now)
        except (BlockingIOError, OSError):  # Another process is reading it, or the folder could not be locked.
            return False
        return True

    # Each source at once (its own lock file, its own entry): a slow one (a command near its timeout) holds up no other.
    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL, len(due_now)), thread_name_prefix="quota-read") as pool:
        read = list(pool.map(one, due_now))
    return [source.id for source, ok in zip(due_now, read) if ok]


def take(store, source, now=None) -> dict:
    """Read ``source`` once and keep what it gave in ``store``; the entry as written. A gateway's 404 is ``absent`` (no
    such address) only while the source never gave a snapshot; after one it is a failed read (see the module docstring).
    Transient failures preserve the previous valid snapshot/pools and mark ``stale=True``."""
    try:
        snapshot = read(source, now=now)
    except SourceError as exc:
        # A gateway's 404 is "absent" only before it ever gave a snapshot; a plugin's probe says so itself ("absent").
        absent = exc.absent and (source.plugin_protocol or not store.read(source.id).get("ok_at"))
        return store.failed(
            source.id,
            source.kind,
            str(exc),
            title=source.title,
            absent=absent,
            now=now,
            warning=exc.warning,
        )
    except Exception as exc:  # noqa: BLE001 - Never a source's failure beyond its own entry.
        LOG.warning("quota source %s raised %s: %s", source.id, type(exc).__name__, exc)
        return store.failed(source.id, source.kind, f"读取出错：{type(exc).__name__}", title=source.title, now=now)
    if snapshot.get("status") == "degraded":
        # With no reading in it, the snapshot still carries the source's link and warning: Store.degraded keeps them
        # when there is no earlier reading to keep instead (a source that degrades on its first read).
        return store.degraded(
            source.id,
            source.kind,
            str(snapshot.get("warning") or ""),
            title=source.title,
            snapshot=snapshot,
            now=now,
        )
    return store.saved(source.id, source.kind, snapshot, title=source.title, now=now)


def read_swr(
    state_dir,
    source: Source,
    *,
    now: float | None = None,
    force: bool = False,
    swr_seconds: int = SWR_SECONDS,
    background: bool = True,
) -> dict:
    """Stale-while-revalidate read (default 45 s): return fresh cache immediately; past ``swr_seconds`` serve the last
    cached entry marked ``stale=True`` while singleflight-revalidating in the background; sync-read on cold start or
    when ``force=True``."""
    current_now = time.time() if now is None else float(now)
    store = quota.Store(state_dir)
    cached = store.read(source.id)
    last_read = float(cached.get("read_at") or 0)
    if force or not last_read:
        return take(store, source, now=current_now)

    age = current_now - last_read
    if 0 <= age < swr_seconds:
        return cached

    stale_view = dict(cached)
    stale_view["stale"] = True
    if isinstance(cached.get("snapshot"), dict):
        stale_view["snapshot"] = {**cached["snapshot"], "stale": True}

    key = (str(Path(state_dir).resolve()), source.id)

    def _revalidate() -> None:
        try:
            ensure_private_dir(store.folder)
            with file_lock(store.folder / f".{source.id}.lock", operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
                take(store, source)
        except (BlockingIOError, OSError) as exc:
            LOG.warning("quota swr lock/io skip for %s: %s", source.id, exc)
        except Exception as exc:  # noqa: BLE001 - background revalidation never crashes host
            LOG.warning("quota swr background refresh failed for %s: %s", source.id, exc)
        finally:
            with _SWR_LOCK:
                _SWR_INFLIGHT.discard(key)

    with _SWR_LOCK:
        should_start = key not in _SWR_INFLIGHT
        if should_start:
            _SWR_INFLIGHT.add(key)

    if should_start:
        if background:
            thread = threading.Thread(target=_revalidate, name=f"quota-swr-{source.id}", daemon=True)
            thread.start()
        else:
            _revalidate()
    return stale_view


def forget_gone(state_dir, found, now=None) -> None:
    """Drop the entries of command, url and gateway sources no longer there and not read for FORGET_SECONDS (agy's are
    its own). A source a hook or quota-sources.json failed to give for a look or two (a file on a slow disk, a hook that
    raised) keeps its snapshot meanwhile, so the page does not lose it."""
    ids = {s.id for s in found}
    now = time.time() if now is None else now
    store = quota.Store(state_dir)
    for entry in store.entries():
        if (entry.get("kind") in ("command", "url", "gateway") and entry.get("source") not in ids
                and now - float(entry.get("read_at") or 0) >= FORGET_SECONDS):
            store.forget(entry["source"])
