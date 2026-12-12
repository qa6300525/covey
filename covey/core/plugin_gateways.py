"""Model gateways that enabled plugins contribute (``contributes.model_gateways``), read from the plugin files.

Two kinds. A ``gateway`` entry is one of core/gateways.py's gateways (merged after the extensions' and harnesses.json's), with
two things only a plugin has: its key may be one of its sealed secrets (``secret_key``) and its adapter is a command of its
own folder instead of a Python module. A ``turn_relay`` entry is not a gateway: it puts a loopback relay between a Claude
Code turn and wherever that turn's requests go anyway (backends/claude/turn_relay.py), and only when one of its
``activate_when`` signals holds.

Both are kept until a plugin file changes (core/plugin_cache.py): installing, enabling, disabling or configuring a plugin
shows at the next look, without a restart. A task runner reads them the way the Bridge does: nothing here needs the
plugin's process or the Bridge's memory. This module reads the plugin files and runs the adapter; core/gateways.py makes
the entries gateways (it imports this one, never the other way round).

An adapter command is run once per question with a sub-command and prints one JSON object on stdout:

- ``resolve --protocol <p>``: ``{"ready", "base_url", "protocol_urls", "headers", "token_file", "token_env", "token",
  "error"}``, each optional (``Resolved``). The key is best a file or a variable the Bridge reads itself on each request, so it never
  passes through the command's output; ``token`` is for one minted per run. Kept RESOLVE_SECONDS.
- ``ensure-ready``: ``{"ok", "error"}``, before a directory read and before each turn (say, a resident service started
  cold).
- ``discover``: ``{"rows": [...]}``, the model directory's rows as backends/gateway/connection.py reads them
  (``upstream_id`` maps a public id back to the upstream's). ``{"rows": []}`` is an answer: the gateway has no models
  now. A run that fails (no answer in time, an exit code other than 0, no rows) is a passing trouble, so the last
  directory read stands in; only exit code EXIT_AUTH says the gateway refused the key and empties the launch card.

The command runs in its plugin's version folder with ``COVEY_PLUGIN_DATA_DIR`` (the plugin's own data folder, made when
missing) and ``COVEY_DATA_HOME`` set whatever the Bridge's environment says, so it reads what the plugin's process or an
earlier run left there (say a background probe's results) from the Bridge and from a task runner alike.

Hot paths ask whether a gateway is ready often: with ``ready_files`` declared and none of them there, the answer is no
without running anything. Standard library only.
"""
from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import threading
import time
import types
from dataclasses import dataclass
from pathlib import Path

from covey.core import plugin_cache, plugin_manifest, plugin_store
from covey.core.state import ensure_private_dir

LOG = logging.getLogger(__name__)

RESOLVE_SECONDS = 30  # How long one ``resolve`` answer is used.
EXIT_AUTH = 3  # An adapter exiting with it says the gateway refused the key: a plugin process's code for that too.
MAX_OUTPUT = 4 * 1024 * 1024  # Bytes of an adapter's stdout read at most (a model directory can be large).
TOKEN_BYTES = 4096


@dataclass(frozen=True)
class PluginLink:
    """What a gateway an enabled plugin contributes carries beside its manifest fields (core/gateways.py ``Gateway.plugin``).

    ``secret_key`` names the plugin's sealed secret that is the key (read after ``key_env``, before ``key_file``).
    ``adapter`` is the argv of the plugin's adapter command, () for none; ``ready_files``: absolute paths of which at least
    one must be there before the adapter is asked anything. ``env`` is the plugin's configuration under the variable names
    it declares (``env_from_config``): the Bridge's own environment wins over it wherever the gateway reads a variable.
    ``data_dir``: the plugin's own data folder, which the adapter is told of (``run_adapter``)."""

    plugin_id: str
    secret_key: str = ""
    adapter: tuple = ()
    supports: tuple = ()
    ready_files: tuple = ()
    timeout: int = 10
    env: tuple = ()
    cwd: str = ""
    data_home: str = ""
    data_dir: str = ""


@dataclass(frozen=True)
class Contributed:
    """One ``gateway`` entry of an enabled plugin, before core/gateways.py parses it: its name, its fields as declared
    (JSON), its link and whether 429s are ridden out."""

    name: str
    fields_json: str
    link: PluginLink
    retry_429: bool = True

    def fields(self) -> dict:
        return json.loads(self.fields_json)


@dataclass(frozen=True)
class TurnRelay:
    """A plugin's ``turn_relay`` entry, its paths resolved (backends/claude/turn_relay.py runs it)."""

    name: str
    plugin_id: str
    display: str
    base_url: str = ""  # Where requests go when nothing else says (the turn's own settings and environment win).
    normalize_anthropic: bool = False
    turn_env: tuple = ()  # ((name, value), ...) added to the turn's Claude Code.
    config_files: tuple = ()  # Absolute paths: one there, the user's own and not ``"enabled": false``, activates it.
    wrapper_gateway_status: bool = False
    prefix: str = ""  # A model id with it activates it; the prefix is taken off before Claude Code sees the id.


@dataclass(frozen=True)
class Resolved:
    """An adapter's ``resolve`` answer, checked once: every field optional, a wrong type taken as not said."""

    ready: bool = True
    base_url: str = ""
    protocol_urls: tuple = ()  # ((protocol, url), ...)
    headers: tuple = ()  # ((name, value), ...)
    token_file: str = ""
    token_env: str = ""
    token: str = ""
    error: str = ""

    @classmethod
    def of(cls, raw: dict) -> "Resolved":
        def text(key):
            value = raw.get(key)
            return value.strip() if isinstance(value, str) else ""

        def pairs(key):
            value = raw.get(key)
            return tuple((str(k), str(v)) for k, v in value.items()) if isinstance(value, dict) else ()

        return cls(ready=raw.get("ready") is not False, base_url=text("base_url"), protocol_urls=pairs("protocol_urls"),
                   headers=pairs("headers"), token_file=text("token_file"), token_env=text("token_env"),
                   token=text("token"), error=_clip(text("error")))


def _clip(text: str, limit: int = 200) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


@dataclass(frozen=True)
class _Found:
    gateways: tuple
    relays: tuple


def _expand(template: str, paths: plugin_store.PluginPaths, plugin_id: str) -> str:
    if template == "${plugin_config}":
        return str(paths.plugin_config_file(plugin_id))
    return str(Path(paths.data_home) / template[len("${data_home}/"):])


def _venv_dir(paths: plugin_store.PluginPaths, plugin_id: str, record: dict) -> Path | None:
    venv_name = str(record.get("venv_name", "")).strip()
    if not venv_name or "/" in venv_name or "\\" in venv_name or ".." in Path(venv_name).parts:
        return None
    install_root = paths.plugin_install_root(plugin_id).resolve()
    candidate = (install_root / venv_name).resolve()
    return candidate if candidate.is_relative_to(install_root) and candidate.is_dir() else None


def _found(paths: plugin_store.PluginPaths) -> _Found:
    return plugin_cache.kept(("model_gateways", paths), lambda: _build(paths))


def contributed(paths: plugin_store.PluginPaths | None = None) -> tuple:
    """The enabled plugins' gateway entries (``mode`` ``gateway``) as Contributed, in plugin id order; the same tuple until
    a plugin file changes."""
    return _found(paths if paths is not None else plugin_store.resolve_paths()).gateways


def turn_relays(paths: plugin_store.PluginPaths | None = None) -> tuple:
    """The enabled plugins' Claude Code turn relays, in plugin id order."""
    return _found(paths if paths is not None else plugin_store.resolve_paths()).relays


def _build(paths: plugin_store.PluginPaths) -> _Found:
    if not plugin_cache.present(paths.registry_file):
        return _Found((), ())
    found_gateways, relays = [], []
    for plugin_id, record in sorted(plugin_store.read_registry(paths).items()):
        if not isinstance(record, dict) or not record.get("enabled"):
            continue
        version = str(record.get("current_version", "")).strip()
        if not version:
            continue
        version_dir = paths.plugin_version_dir(plugin_id, version).resolve()
        try:
            manifest = plugin_store.installed_manifest(version_dir)
        except plugin_manifest.ManifestError as exc:
            LOG.warning("skipping unreadable plugin manifest %s for model_gateways: %s", plugin_id, exc)
            continue
        if manifest is None or not manifest.model_gateways:
            continue
        config = plugin_store.read_config(paths, plugin_id)
        for spec in manifest.model_gateways:
            if spec.mode == "turn_relay":
                relays.append(_relay(spec, paths, plugin_id))
                continue
            try:
                found_gateways.append(_gateway(spec, manifest, config, paths, plugin_id, version_dir,
                                               _venv_dir(paths, plugin_id, record)))
            except (ValueError, OSError) as exc:
                LOG.warning("skipping model gateway %s of plugin %s: %s", spec.id, plugin_id, exc)
    return _Found(tuple(found_gateways), tuple(relays))


def _relay(spec, paths, plugin_id) -> TurnRelay:
    fields = spec.fields()
    when = spec.activate_when
    return TurnRelay(
        name=spec.id,
        plugin_id=plugin_id,
        display=fields.get("display") or spec.id,
        base_url=fields.get("base_url", ""),
        normalize_anthropic=bool(fields.get("normalize_anthropic")),
        turn_env=spec.turn_env,
        config_files=tuple(_expand(item, paths, plugin_id) for item in when.config_files),
        wrapper_gateway_status=when.wrapper_gateway_status,
        prefix=when.prefix,
    )


def _gateway(spec, manifest, config, paths, plugin_id, version_dir, venv_dir) -> Contributed:
    adapter = spec.adapter
    argv: tuple = ()
    if adapter is not None:
        argv = plugin_manifest.resolve_plugin_command(adapter.command, adapter.args, version_dir, venv_dir)
    link = PluginLink(
        plugin_id=plugin_id,
        secret_key=spec.secret_key,
        adapter=argv,
        supports=adapter.supports if adapter is not None else (),
        ready_files=tuple(_expand(item, paths, plugin_id) for item in adapter.ready_files) if adapter is not None else (),
        timeout=adapter.timeout_seconds if adapter is not None else 10,
        env=plugin_manifest.resolve_plugin_env(spec.env_from_config, config, manifest.configuration()),
        cwd=str(version_dir),
        data_home=str(paths.data_home),
        data_dir=str(paths.plugin_data_dir(plugin_id).resolve()),
    )
    return Contributed(name=spec.id, fields_json=spec.fields_json, link=link, retry_429=spec.retry_429)


def plugin_secret(gateway) -> str:
    """The plugin's sealed secret that is ``gateway``'s key; '' when it has none or it cannot be read (logged)."""
    from covey.core import plugin_secrets

    link = gateway.plugin
    try:
        found = plugin_secrets.read_plugin_secrets(plugin_store.PluginPaths(Path(link.data_home)), link.plugin_id)
    except (plugin_secrets.CredentialError, OSError, ValueError) as exc:
        LOG.warning("gateway %s: the key of plugin %s could not be read: %s", gateway.name, link.plugin_id,
                    type(exc).__name__)
        return ""
    return str(found.get(link.secret_key) or "").strip()


_resolved: dict = {}  # (gateway name, protocol, argv) -> (time read, answer, plugin_id)
_resolved_lock = threading.Lock()


class KeyRefused(ValueError):
    """An adapter run that exited EXIT_AUTH: the gateway refused the key."""


class CatalogError(ValueError):
    """A gateway's model directory that could not be read. ``auth``: the gateway refused the key (or there is none),
    so the last directory read must not stand in for it; any other failure lets it (backends/gateway/connection.py
    ``refresh_catalog``). Here, below the directory read, so a plugin's adapter command can fail the same way."""

    def __init__(self, text, auth=False):
        super().__init__(text)
        self.auth = auth


def run_adapter(gateway, call: str, *args: str, timeout: float | None = None) -> dict:
    """One run of ``gateway``'s adapter command with sub-command ``call``: the JSON object it printed. ValueError, in
    words for the owner, when it could not run, failed or printed something else (KeyRefused for EXIT_AUTH)."""
    link = gateway.plugin
    env = {**os.environ, **dict(link.env), "COVEY_DATA_HOME": link.data_home, "COVEY_PLUGIN_DATA_DIR": link.data_dir}
    limit = timeout if timeout is not None else link.timeout
    try:
        ensure_private_dir(Path(link.data_dir))
        done = subprocess.run([*link.adapter, call, *args], stdin=subprocess.DEVNULL, capture_output=True, env=env,
                              cwd=link.cwd or None, timeout=limit, start_new_session=True, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError(f"{gateway.display} 的适配器 {limit:g} 秒没有答复（{call}）") from None
    except OSError as exc:
        raise ValueError(f"{gateway.display} 的适配器不能运行（{type(exc).__name__}）") from None
    if done.returncode != 0:
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] if done.stderr else []
        LOG.warning("gateway %s adapter %s exited %s%s", gateway.name, call, done.returncode,
                    f": {_clip(tail[0])}" if tail else "")
        if done.returncode == EXIT_AUTH:
            raise KeyRefused(f"{gateway.display} 不认这个密钥（适配器 {call} 退出码 {EXIT_AUTH}）：密钥无效或已过期，请换一个新密钥")
        raise ValueError(f"{gateway.display} 的适配器出错了（{call} 退出码 {done.returncode}）")
    if len(done.stdout) > MAX_OUTPUT:
        raise ValueError(f"{gateway.display} 的适配器输出超过 {MAX_OUTPUT // 1024 // 1024} MB（{call}）")
    try:
        answer = json.loads(done.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError(f"{gateway.display} 的适配器输出的不是 JSON（{call}）") from None
    if not isinstance(answer, dict):
        raise ValueError(f"{gateway.display} 的适配器输出的不是 JSON 对象（{call}）")
    return answer


def _ready_files_missing(gateway) -> bool:
    files = gateway.plugin.ready_files
    return bool(files) and not any(os.path.exists(path) for path in files)


def resolve(gateway, protocol: str = "") -> Resolved | None:
    """``resolve``'s answer for ``protocol`` (kept RESOLVE_SECONDS); None when the adapter does not answer it."""
    link = gateway.plugin
    if "resolve" not in link.supports:
        return None
    if _ready_files_missing(gateway):
        return Resolved(ready=False)
    key = (gateway.name, protocol, link.adapter)
    now = time.monotonic()
    with _resolved_lock:
        kept = _resolved.get(key)
    if kept is not None and now - kept[0] < RESOLVE_SECONDS:
        return kept[1]
    answer = Resolved.of(run_adapter(gateway, "resolve", "--protocol", protocol))
    with _resolved_lock:
        _resolved[key] = (now, answer, link.plugin_id)
    return answer


def invalidate_resolve_cache(plugin_id: str | None = None) -> None:
    """Drop cached ``resolve`` answers for ``plugin_id``, or all plugins when ``plugin_id`` is omitted."""
    with _resolved_lock:
        if not plugin_id:
            _resolved.clear()
            return
        for key in [k for k, entry in _resolved.items() if entry[2] == plugin_id]:
            _resolved.pop(key, None)


def forget_resolved() -> None:
    """Drop the kept ``resolve`` answers (after ``ensure-ready`` started something, and for tests)."""
    invalidate_resolve_cache()


def _read_token_file(gateway, raw) -> str:
    path = Path(str(raw)).expanduser()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise ValueError(f"{gateway.display} 的令牌文件读不了（{type(exc).__name__}）") from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError(f"{gateway.display} 的令牌文件必须是你自己的普通文件：{path}")
        return handle.read(TOKEN_BYTES).decode("utf-8", "replace").strip()


def _token(gateway, environ, api_key) -> str:
    answer = resolve(gateway, "") or Resolved()
    if answer.token:
        return answer.token
    if answer.token_file:
        return _read_token_file(gateway, answer.token_file)
    if answer.token_env:
        source = os.environ if environ is None else environ
        return str(source.get(answer.token_env, "")).strip()
    return api_key(gateway, environ)


def command_adapter(gateway, api_key) -> types.SimpleNamespace:
    """The adapter hooks backends/gateway/connection.py and core/gateways.py ask for (as an extension's module has them),
    each one run of ``gateway``'s adapter command; only the ones its ``supports`` names, so the core's defaults stand in
    for the rest. ``api_key``: core/gateways.py's, the key when the adapter names none."""
    supports = gateway.plugin.supports
    hooks = types.SimpleNamespace()

    def base_url(gw, env, protocol):
        answer = resolve(gw, protocol)
        if not answer.ready and answer.error:
            raise ValueError(f"{gw.display}：{answer.error}")
        return dict(answer.protocol_urls).get(protocol) or answer.base_url

    def ensure_ready(gw, env=None):
        answer = run_adapter(gw, "ensure-ready")
        forget_resolved()
        if answer.get("ok") is not True:
            said = answer.get("error")
            raise ValueError(f"{gw.display} 没准备好：{_clip(said) if isinstance(said, str) and said else '适配器没说原因'}")

    def is_ready(gw, environ=None):
        if _ready_files_missing(gw):
            return False
        answer = resolve(gw, "")
        return answer.ready if answer is not None else bool(_token(gw, environ, api_key))

    def token_loader(gw, env=None):
        return lambda: _token(gw, None, api_key)

    def headers(gw, env=None):
        return dict(resolve(gw, "").headers)

    def discover_models(gw, env=None, timeout=20):
        try:
            answer = run_adapter(gw, "discover", timeout=max(float(timeout), float(gw.plugin.timeout)))
        except KeyRefused as exc:
            raise CatalogError(str(exc), auth=True) from None
        except ValueError as exc:
            raise CatalogError(str(exc)) from None
        rows = answer.get("rows")
        if not isinstance(rows, list):
            raise CatalogError(f"{gw.display} 的适配器没有给出模型目录（discover 要输出 rows 列表）")
        return rows

    hooks.is_ready = is_ready
    hooks.token_loader = token_loader
    if "resolve" in supports:
        hooks.base_url = base_url
        hooks.headers = headers
    if "ensure_ready" in supports:
        hooks.ensure_ready = ensure_ready
    if "discover_models" in supports:
        hooks.discover_models = discover_models
    return hooks
