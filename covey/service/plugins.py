"""Extensions and v1 plugins from the command line: list, enable/disable, dual static markets, install/upgrade/rollback/uninstall, login, status, logs, doctor, deploy-check and developer scaffold/validate/test/dev-install/migrate-legacy tools.

    python3 -B bin/covey_plugins.py list [--json]
    python3 -B bin/covey_plugins.py enable <package> | disable <package>
    python3 -B bin/covey_plugins.py doctor [--fix] [--json]
    python3 -B bin/covey_plugins.py deploy-check [--harness-config FILE]
    python3 -B bin/covey_plugins.py market list|add|remove|refresh ...
    python3 -B bin/covey_plugins.py preset show <source> [--json]
    python3 -B bin/covey_plugins.py preset apply <source> [--dry-run] [--yes] [--json]
    python3 -B bin/covey_plugins.py install <id|path> [--market ID] [--dry-run] [--yes] [--json]
    python3 -B bin/covey_plugins.py upgrade <id> [--dry-run] [--yes] [--json]
    python3 -B bin/covey_plugins.py rollback <id> [--json]
    python3 -B bin/covey_plugins.py uninstall <id> [--purge] [--yes] [--json]
    python3 -B bin/covey_plugins.py status <id> [--json]
    python3 -B bin/covey_plugins.py logs <id> [--limit N] [--json]
    python3 -B bin/covey_plugins.py login <id> [--json]
    python3 -B bin/covey_plugins.py new <id> [--template tool|channel|acp-agent|connector|model-gateway|background-monitor] [--dir DIR] [--name NAME] [--with-market-meta] [--force] [--json]
    python3 -B bin/covey_plugins.py validate <plugin_dir> [--json]
    python3 -B bin/covey_plugins.py test <plugin_dir> [--conformance] [--json]
    python3 -B bin/covey_plugins.py dev-install <plugin_dir> [--dry-run] [--json]
    python3 -B bin/covey_plugins.py migrate-legacy [--dry-run|--apply] [--home DIR] [--backup-dir DIR] [--manifest FILE] [--json]

Legacy Python extensions (``extensions/<pkg>/manifest.py``) remain fully compatible through
``<COVEY_DATA_HOME>/extensions/enabled`` and ``deploy-check`` while v1 plugins live under
``<COVEY_DATA_HOME>/plugins/`` and are projected side by side in the unified catalog.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import secrets
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from covey.core import (
    extensions,
    plugin_catalog,
    plugin_logs,
    plugin_manifest,
    plugin_market,
    plugin_presets,
    plugin_rpc,
    plugin_secrets,
    plugin_store,
    qr,
)
from covey.core.file_lock import file_lock
from covey.core.state import atomic_write_bytes
from covey.service import plugin_dev, plugin_migrate

RESTART = 'python3 -B bin/covey_service.py restart --state-dir "$STATE_DIR"'


def found(environ=None, root: Path = extensions.ROOT) -> dict[str, Path]:
    """package -> its directory, for each top-level package with a manifest on the search path, the first found
    winning (as the import does)."""
    packages = {}
    for directory in extensions.search_path(environ, root):
        try:
            children = sorted(Path(directory).iterdir())
        except OSError:
            continue
        for child in children:
            if (child / "manifest.py").is_file() and extensions.PACKAGE_NAME.fullmatch(child.name):
                packages.setdefault(child.name, child)
    return packages


def summary(directory: Path) -> str:
    """The first line of the package's README.md that says something, '' without one."""
    try:
        lines = (directory / "README.md").read_text().splitlines()
    except OSError:
        return ""
    for line in lines:
        text = line.strip().lstrip("#").strip()
        if text:
            return text[:119] + "…" if len(text) > 120 else text
    return ""


def check(packages, environ=None, root: Path = extensions.ROOT) -> str:
    """'' when ``packages`` load together as the Bridge would load them, else why not (one line)."""
    from covey.core import providers, roster

    effective = dict(os.environ if environ is None else environ)
    effective[extensions.ENABLED_ENV] = ",".join(packages)
    try:
        loaded = extensions.load(effective, root)
        roster.merged(roster.CORE_HARNESSES, roster.CORE_RETIRED, loaded)
        providers.merged(providers.CORE_PROVIDERS, providers.CORE_RETIRED_PREFIXES, loaded)
        kinds = {}
        for extension in loaded:
            for kind in extension.card_kinds:
                if kind in kinds:
                    raise extensions.ExtensionError(extension.package, f"card kind {kind!r} is already {kinds[kind]}'s")
                kinds[kind] = extension.package
    except extensions.ExtensionError as error:
        return str(error)
    return agy_switching(loaded, effective)


def _agy_account_switcher(extension) -> bool:
    """Whether ``extension`` uses ``agy_turn`` to switch Google accounts rather than serve prefixed agy providers."""
    if "agy_turn" not in extension.hooks:
        return False
    return not any(p.get("harness") == "agy" and p.get("prefix") for p in getattr(extension, "providers", ()))


def agy_switching(loaded, environ=None) -> str:
    """Why the core's agy accounts (backends/agy/accounts.py) and an extension's agy_turn hook may not both switch agy
    accounts, '' when they do not: only one may hold a turn's account. An extension whose PROVIDERS declare prefixed
    agy providers runs only for its own prefixes and coexists with core accounts."""
    from covey.backends.agy import accounts

    packages = [extension.package for extension in loaded if _agy_account_switcher(extension)]
    if not packages or not accounts.configured(environ):
        return ""
    return (f"{packages[0]} 的 agy_turn 钩子也给 Antigravity 换号，和核心自带的 Antigravity 多账号（{accounts.CONFIG_FILE}）不能同时开："
            f"停用这个扩展，或在 {accounts.CONFIG_FILE} 里写 \"enabled\": false")


def _plugin_paths(environ=None, root: Path = extensions.ROOT) -> plugin_store.PluginPaths:
    return plugin_store.resolve_paths(environ=environ, repo_root=root)


def _format_version(version: str) -> str:
    clean = str(version or "").strip()
    if clean == "bundled":
        return "随系统版本"
    if clean and clean[0].isdigit():
        return f"v{clean}"
    return clean


def _upgradable_plugins(
    paths: plugin_store.PluginPaths,
    updates: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Return installed plugins that have a newer non-skipped version in their bound market cache."""
    registry = plugin_store.read_registry(paths)
    found = plugin_market.check_available_updates(paths) if updates is None else updates
    rows: list[dict[str, str]] = []
    for pid, info in sorted(found.items()):
        state = str(info.get("upgrade_state", ""))
        if state not in ("available", "needs_permission"):
            continue
        rec = registry.get(pid) or {}
        cur_ver = str(rec.get("current_version", "")).strip()
        avail_ver = str(info.get("version", "")).strip()
        if not cur_ver or not avail_ver:
            continue
        rows.append({
            "id": pid,
            "current_version": cur_ver,
            "available_version": avail_ver,
            "market_id": str(info.get("market_id", "")),
            "upgrade_state": state,
        })
    return rows


def listing(environ=None, root: Path = extensions.ROOT) -> dict:
    """What ``list`` prints: legacy extensions plus unified catalog projection including v1 plugins."""
    effective = os.environ if environ is None else environ
    overridden = extensions.cenv.has(extensions.ENABLED_ENV, effective)
    on = extensions.enabled(effective, root)
    chose_on, chose_off = extensions.choices(effective, root)
    present = found(effective, root)
    paths = _plugin_paths(effective, root)
    updates = plugin_market.check_available_updates(paths)
    upgradable = _upgradable_plugins(paths, updates)
    catalog = plugin_catalog.unified_catalog(paths, env_map=dict(effective), repo_root=root,
                                             market_updates=updates, include_internal=True,
                                             include_core_hooks=True)
    by_id = {item["id"]: item for item in catalog["items"] if item.get("runtime_kind") == "core_hook"}
    rows = []
    for package in list(present) + [name for name in on if name not in present]:
        source = ("COVEY_EXTENSIONS" if overridden else "数据根启用" if package in chose_on
                  else "数据根停用" if package in chose_off else "release 默认" if package in on else "")
        meta = by_id.get(package) or {}
        row_summary = str(meta.get("summary") or "") or (summary(present[package]) if package in present else "")
        rows.append({"package": package, "enabled": package in on, "source": source,
                     "visibility": str(meta.get("visibility") or "user"),
                     "found": str(present[package]) if package in present else "",
                     "summary": row_summary})
    return {
        "enabled": on,
        "choice_file": str(extensions.choice_path(effective, root)),
        "overridden_by_env": overridden,
        "packages": rows,
        "items": catalog["items"],
        "attention_count": catalog["attention_count"],
        "upgradable_plugins": upgradable,
    }


def _format_choice_migrations(migrations: list[dict[str, str]]) -> list[str]:
    lines: list[str] = []
    for item in migrations:
        if item.get("action") == "alias":
            lines.append(f"数据根扩展配置已自动映射旧包名：{item['sign']}{item['from']} -> {item['sign']}{item['to']}")
        elif item.get("action") == "retired":
            reason = f"（{item['reason']}）" if item.get("reason") else ""
            lines.append(f"数据根扩展配置已自动跳过已退役包：{item['sign']}{item['package']}{reason}")
    return lines


def prune_choices(environ=None, root: Path = extensions.ROOT) -> dict[str, Any]:
    """Rewrite ``<COVEY_DATA_HOME>/extensions/enabled`` to replace aliased names and drop missing retired packages."""
    effective = os.environ if environ is None else environ
    path = extensions.choice_path(effective, root)
    on, off, migrations = extensions.inspect_choices(effective, root)
    if not path.is_file() or not migrations:
        return {"ok": True, "changed": False, "path": str(path), "migrations": migrations}
    with file_lock(path.with_name(path.name + ".lock")):
        comments = [line for line in path.read_text(encoding="utf-8").splitlines() if line.lstrip().startswith("#")]
        header = comments or [
            "# 这个部署自己启用(+)或停用(-)的扩展，盖在 release 的 extensions/enabled 之上；",
            "# 由 bin/covey_plugins.py enable/disable 写，改完重启 Bridge 生效。",
        ]
        body = [f"+{name}" for name in on] + [f"-{name}" for name in off]
        atomic_write_bytes(path, ("\n".join(header + body) + "\n").encode("utf-8"), prefix=path.name + ".", notify=False)
    return {"ok": True, "changed": True, "path": str(path), "migrations": migrations}


def write_choice(package: str, sign: str, environ=None, root: Path = extensions.ROOT) -> Path:
    """Record ``sign`` ('+' or '-') for ``package`` in the data home's choice file, replacing an earlier line about
    it (including aliases); the file replaced whole (a reader sees the old one or the new one)."""
    aliases, _, _ = extensions.package_compat(environ, root)
    canonical = extensions.resolve_alias(package, aliases)
    path = extensions.choice_path(environ, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_name(path.name + ".lock")):
        try:
            lines = path.read_text().splitlines()
        except FileNotFoundError:
            lines = ["# 这个部署自己启用(+)或停用(-)的扩展，盖在 release 的 extensions/enabled 之上；",
                     "# 由 bin/covey_plugins.py enable/disable 写，改完重启 Bridge 生效。"]
        kept = []
        for line in lines:
            entry = line.split("#", 1)[0].strip().lstrip("+-").strip()
            if entry and extensions.resolve_alias(entry, aliases) == canonical:
                continue
            kept.append(line)
        kept.append(sign + canonical)
        atomic_write_bytes(path, ("\n".join(kept) + "\n").encode("utf-8"), prefix=path.name + ".", notify=False)
    return path


def turn(package: str, on: bool, environ=None, root: Path = extensions.ROOT) -> dict:
    """Enable or disable a v1 plugin or legacy extension: ``{'ok', 'message', 'enabled'}``."""
    effective = os.environ if environ is None else environ
    paths = _plugin_paths(effective, root)
    if plugin_manifest.validate_plugin_id(package) and plugin_store.get_installed(paths, package) is not None:
        plugin_store.set_enabled(paths, package, on)
        plugin_store.rebuild_active_skills(paths)
        enabled_plugins = [pid for pid, rec in sorted(plugin_store.read_registry(paths).items()) if rec.get("enabled")]
        return {
            "ok": True,
            "enabled": enabled_plugins,
            "message": f"已{'启用' if on else '停用'}插件 {package}（无需重启 Bridge，热生效）",
        }

    if not extensions.PACKAGE_NAME.fullmatch(package):
        return {"ok": False, "message": f"{package!r} 不是包名"}
    aliases, _, _ = extensions.package_compat(effective, root)
    canonical = extensions.resolve_alias(package, aliases)
    current = extensions.enabled(effective, root)
    if on and canonical not in found(effective, root):
        return {"ok": False, "message": f"找不到扩展 {canonical}：搜索路径 {extensions.search_path(effective, root)} 下没有带 "
                                        f"manifest.py 的 {canonical}/"}
    wanted = (current + [canonical] if canonical not in current else current) if on else [n for n in current if n != canonical]
    problem = check(wanted, effective, root) if on else ""
    if problem:
        return {"ok": False, "message": f"没有启用：{problem}", "enabled": current}
    path = write_choice(canonical, "+" if on else "-", effective, root)
    alias_note = f"（已由旧包名 {package} 映射）" if canonical != package else ""
    note = ""
    if extensions.cenv.has(extensions.ENABLED_ENV, effective):
        note = f"；注意：这个环境设了 {extensions.ENABLED_ENV}，它盖过数据根的选择，要先去掉它"
    return {"ok": True, "enabled": extensions.enabled(effective, root),
            "message": f"已{'启用' if on else '停用'} {canonical}{alias_note}（写在 {path}）。重启 Bridge 生效：{RESTART}{note}"}


def doctor(environ=None, root: Path = extensions.ROOT, fix: bool = False) -> dict:
    """Whether enabled legacy extensions load cleanly and installed v1 plugins have valid compatible manifests."""
    effective = os.environ if environ is None else environ
    migrations = extensions.choice_migrations(effective, root)
    fixed_choices = False
    if fix and migrations:
        fixed_choices = bool(prune_choices(effective, root).get("changed"))
    on = extensions.enabled(effective, root)
    problem = check(on, effective, root)
    paths = _plugin_paths(effective, root)
    plugin_problems: list[str] = []
    for pid, rec in sorted(plugin_store.read_registry(paths).items()):
        version = str(rec.get("current_version", "")).strip()
        vdir = paths.plugin_version_dir(pid, version) if version else None
        if vdir is None or not (vdir / plugin_manifest.MANIFEST_FILENAME).is_file():
            plugin_problems.append(f"{pid}: 缺少已安装版本 {version} 的 covey-plugin.json")
            continue
        try:
            mf = plugin_manifest.load_manifest(vdir)
            for issue in plugin_manifest.check_compatibility(mf):
                plugin_problems.append(f"{pid}: {issue}")
        except plugin_manifest.ManifestError as exc:
            plugin_problems.append(f"{pid}: 清单无效（{exc}）")
    all_problems = ([problem] if problem else []) + plugin_problems
    upgradable = _upgradable_plugins(paths)
    notes = _format_choice_migrations(migrations)
    if notes and fixed_choices:
        notes.append("已按 --fix 自动清理数据根 extensions/enabled 中的旧包名与退役残留")
    elif notes:
        notes.append("可运行 covey_plugins.py doctor --fix 清理数据根 extensions/enabled 中的旧条目")
    for item in upgradable:
        extra = "，涉及权限或命令变更" if item["upgrade_state"] == "needs_permission" else ""
        notes.append(
            f"插件 {item['id']} 当前 v{item['current_version']}，市场 {item['market_id']} 已有新版本 "
            f"v{item['available_version']} 可升{extra}（运行 covey plugins upgrade {item['id']}）"
        )
    summary_msg = "；".join(all_problems) if all_problems else "启用的扩展与已装插件均正常，没有冲突"
    if notes:
        summary_msg = summary_msg + "\n" + "\n".join(f"提示：{line}" for line in notes)
    return {
        "ok": not all_problems,
        "enabled": on,
        "plugin_problems": plugin_problems,
        "upgradable_plugins": upgradable,
        "choice_migrations": migrations,
        "fixed_choices": fixed_choices,
        "notes": notes,
        "message": summary_msg,
    }


def deploy_check(harness_config: Path | None = None, environ=None, root: Path = extensions.ROOT) -> dict:
    """{'ok', 'problems', 'notes', 'packages'} of the enabled packages, each line led by its package: first whether each
    imports (every hook module and the features module: extensions.import_problems), then its ``deploy_check`` hook; a
    hook that fails or answers in another shape is a problem. ``packages`` names the packages with a problem, so the
    deploy can say which one stopped it and how to turn it off (``disable``). Two that would switch agy accounts
    (``agy_switching``) are one too."""
    problems, notes, failed = [], _format_choice_migrations(extensions.choice_migrations(environ, root)), []
    try:
        loaded = extensions.load(environ, root)
    except extensions.ExtensionError as error:
        return {"ok": False, "problems": [str(error)], "notes": [], "packages": [error.package]}
    switching = agy_switching(loaded, environ)
    if switching:
        problems.append(switching)
        failed += [extension.package for extension in loaded if _agy_account_switcher(extension)][:1]
    for extension in loaded:
        package = extension.package
        got = {"problems": extensions.import_problems(extension), "notes": []}
        if not got["problems"] and "deploy_check" in extension.hooks:
            try:
                said = extensions.import_hook(extension, "deploy_check").check(harness_config)
                got = {key: [str(line) for line in said.get(key) or []] for key in ("problems", "notes")}
            except Exception as error:  # noqa: BLE001
                got = {"problems": [f"check failed: {type(error).__name__}: {error}"], "notes": []}
        problems += [f"{package}: {line}" for line in got["problems"]]
        notes += [f"{package}: {line}" for line in got["notes"]]
        if got["problems"]:
            failed.append(package)
    return {"ok": not problems, "problems": problems, "notes": notes, "packages": failed}


def _adopt_locks() -> str:
    from covey.core.paths import service_root
    from covey.service.manager import adopt_lock_root
    try:
        adopt_lock_root(service_root())
    except ValueError as error:
        return str(error)
    return ""


def _render_terminal_qr(qr_url: str) -> str:
    rows = qr.matrix(qr_url)
    border = 2
    width = len(rows[0]) + border * 2
    padded = ["0" * width] * border + ["0" * border + r + "0" * border for r in rows] + ["0" * width] * border
    lines: list[str] = []
    for y in range(0, len(padded), 2):
        top = padded[y]
        bot = padded[y + 1] if y + 1 < len(padded) else "0" * width
        chars = [
            "█" if (t == "1" and b == "1") else ("▀" if t == "1" else ("▄" if b == "1" else " "))
            for t, b in zip(top, bot)
        ]
        lines.append("".join(chars))
    return "\n".join(lines)


def _format_preview(plan: dict[str, Any]) -> str:
    action = "升级" if plan.get("is_upgrade") else "安装"
    if plan.get("origin_preserved") and plan.get("origin_market_id"):
        origin_line = f"来源：{plan['trust_tier']}（保留原市场源 {plan['origin_market_id']}，传 --market local 可解绑）"
    elif plan.get("origin_market_id"):
        origin_line = f"来源：{plan['trust_tier']} ({plan['origin_market_id']})"
    else:
        origin_line = f"来源：{plan['trust_tier']}"
    lines = [
        f"预览{action}：{plan['name']} ({plan['plugin_id']}) v{plan['version']}",
        origin_line,
        f"计划哈希：{plan['plan_hash'][:16]}…（10 分钟内有效）",
        "权限摘要：",
    ]
    perms = plan.get("permissions") or {}
    for item in perms.get("summary") or ():
        lines.append(f"  - {item}")
    if perms.get("network_hosts"):
        lines.append(f"  - 外联域名：{', '.join(perms['network_hosts'])}")
    for row in perms.get("host_dirs") or ():
        lines.append(f"  - 使用本机目录 ~/{row['path']}：{row['title']}")
    if not plan.get("official_protocol"):
        lines.append(f"警告（非官方协议）：{plan.get('risk_notice', '')}")
    diff = plan.get("permissions_diff") or {}
    if diff.get("expanded"):
        lines.append("警告：本次升级扩大了权限范围，请核对后再确认")
    if plan.get("config_pruned"):
        lines.append(f"新版不再使用的旧配置项（{len(plan['config_pruned'])} 个，升级时清掉，回滚时恢复）：")
        lines.extend(f"  - {key}" for key in plan["config_pruned"])
    return "\n".join(lines)


def _cli_login(paths: plugin_store.PluginPaths, plugin_id: str, as_json: bool = False) -> dict[str, Any]:
    """Run an interactive terminal multi-step login against a v1 plugin (pure stdlib, no app/ import)."""
    rec = plugin_store.get_installed(paths, plugin_id)
    if rec is None:
        return {"ok": False, "message": f"未安装插件: {plugin_id}"}
    version = str(rec.get("current_version", ""))
    vdir = paths.plugin_version_dir(plugin_id, version).resolve()
    manifest = plugin_manifest.load_manifest(vdir)
    if manifest.runtime is None:
        return {"ok": False, "message": f"插件 {plugin_id} 是纯声明式包，无需登录"}

    rt = manifest.runtime
    entry = list(rt.entry)
    if rt.kind == "python_venv":
        venv_name = str(rec.get("venv_name", "")).strip()
        venv_py = (paths.plugin_install_root(plugin_id) / venv_name / "bin" / "python") if venv_name else None
        py_bin = str(venv_py) if (venv_py is not None and venv_py.is_file()) else sys.executable
        argv = [py_bin, *entry[1:]] if entry[0] in ("python", "python3") else [py_bin, "-I", *entry]
        if "-I" not in argv[1:3]:
            argv.insert(1, "-I")
    elif rt.kind == "binary":
        argv = [str((vdir / entry[0]).resolve()), *entry[1:]]
    else:
        node_bin = shutil.which("node") or "node"
        argv = [node_bin, *entry[1:]] if entry[0] == "node" else [node_bin, *entry]

    data_dir = paths.plugin_data_dir(plugin_id)
    child_env = plugin_rpc.build_plugin_env(plugin_id, version, vdir, data_dir, data_dir / ".home")
    protected = [paths.data_home, *([paths.state_dir] if paths.state_dir is not None else [])]
    host_pairs, refused = plugin_manifest.resolve_host_dirs(manifest.permissions.host_dirs, Path.home(), protected)
    child_env.update(dict(host_pairs))
    for line in refused:
        print(line, file=sys.stderr)
    ring = plugin_logs.PluginLogRing(plugin_id, log_path=paths.plugin_log_file(plugin_id))
    client = plugin_rpc.PluginRpcClient(plugin_id, log_ring=ring, rpc_timeout=float(rt.rpc_timeout_seconds))
    client.start(argv, cwd=vdir, env=child_env)

    provider = manifest.auth.connection_provider if manifest.auth is not None else plugin_id
    cid = f"{provider}:default"
    sid = f"cli-auth-{secrets.token_hex(6)}"
    try:
        client.initialize(
            {
                "protocol": plugin_rpc.PROTOCOL_VERSION,
                "plugin_id": plugin_id,
                "version": version,
                "data_dir": str(data_dir.resolve()),
                "config": plugin_store.read_config(paths, plugin_id),
                "secrets": plugin_secrets.read_plugin_secrets(paths, plugin_id) if manifest.secrets else {},
                "connections": {},
            },
            timeout=float(rt.ready_timeout_seconds),
        )
        resp = client.call("auth.start", {"session_id": sid, "connection_id": cid, "locale": "zh-CN"})
        last_qr = ""
        refreshes = 0
        while isinstance(resp, dict):
            step = str(resp.get("step", ""))
            if step == "qr":
                url = str(resp.get("qr_url", ""))
                if url and url != last_qr:
                    last_qr = url
                    if not as_json:
                        print("请使用手机扫码：")
                        print(_render_terminal_qr(url))
                time.sleep(max(1.5, min(5.0, float(resp.get("poll_interval_ms", 2000)) / 1000.0)))
                resp = client.call("auth.poll", {"session_id": sid})
            elif step == "qr_expired":
                if refreshes >= 3:
                    return {"ok": False, "message": "二维码已超时，请重新执行 login"}
                refreshes += 1
                resp = client.call("auth.poll", {"session_id": sid, "refresh_qr": True})
            elif step == "scanned":
                if not as_json:
                    print(resp.get("prompt") or "已扫码，请在手机上确认登录…")
                time.sleep(max(1.5, min(5.0, float(resp.get("poll_interval_ms", 2000)) / 1000.0)))
                resp = client.call("auth.poll", {"session_id": sid})
            elif step == "pin":
                prompt = str(resp.get("prompt") or "请输入手机上显示的数字验证码")
                code = getpass.getpass(f"{prompt}：").strip()
                resp = client.call("auth.submit", {"session_id": sid, "step_id": resp.get("step_id", ""), "values": {"pin": code}})
            elif step == "fields":
                values: dict[str, Any] = {}
                for field in resp.get("fields") or ():
                    key = str(field.get("key", ""))
                    label = str(field.get("title") or key)
                    val = getpass.getpass(f"{label}：") if field.get("secret") else input(f"{label}：")
                    values[key] = val.strip()
                resp = client.call("auth.submit", {"session_id": sid, "step_id": resp.get("step_id", ""), "values": values})
            elif step == "external_verify":
                if not as_json:
                    print(resp.get("instructions") or "请按提示完成外部验证")
                    if resp.get("action_url"):
                        print(f"验证地址：{resp['action_url']}")
                input("完成后按回车继续…")
                resp = client.call("auth.submit", {"session_id": sid, "step_id": resp.get("step_id", ""), "values": {"confirmed": True}})
            elif step == "succeeded":
                creds = resp.get("credentials")
                if not isinstance(creds, dict):
                    return {"ok": False, "message": "登录成功但插件未返回凭据"}
                plugin_secrets.write_connection_secrets(paths, cid, creds)
                conn = plugin_store.bump_auth_epoch(
                    paths,
                    cid,
                    plugin_id,
                    provider=provider,
                    auth_state="signed_in",
                    account_id=str(resp.get("account_id", "")),
                    display_name=str(resp.get("display_name", "")),
                )
                return {
                    "ok": True,
                    "connection_id": cid,
                    "auth_epoch": conn["auth_epoch"],
                    "message": f"插件 {plugin_id} 登录成功，凭据已加密保存（连接 {cid}）",
                }
            else:
                return {"ok": False, "message": f"登录未完成（{step}）：{resp.get('error', '')}"}
        return {"ok": False, "message": "登录流程异常结束"}
    finally:
        client.close(shutdown_grace=2.0, term_grace=2.0)


def _handle_market_cmd(args: argparse.Namespace, paths: plugin_store.PluginPaths) -> tuple[dict[str, Any], int]:
    if args.market_command == "list":
        markets = plugin_market.configured_markets(paths)
        return {"ok": True, "markets": markets, "message": "\n".join(
            f"{m['id']:<18} [{m['trust_tier']:<8}] {m['name']}  {m['url']}" for m in markets
        ) or "（无市场源）"}, 0
    if args.market_command == "add":
        lock_err = _adopt_locks()
        if lock_err:
            return {"ok": False, "message": lock_err}, 1
        entry = plugin_market.add_market_source(
            paths,
            args.market_id,
            args.url,
            name=args.name or "",
            token_file=args.token_file or "",
        )
        return {"ok": True, "market": entry, "message": f"已添加市场源 {entry['id']}（{entry['url']}）"}, 0
    if args.market_command == "remove":
        lock_err = _adopt_locks()
        if lock_err:
            return {"ok": False, "message": lock_err}, 1
        removed = plugin_market.remove_market_source(paths, args.market_id)
        if not removed:
            return {"ok": False, "message": f"未找到自定义市场源: {args.market_id}"}, 1
        return {"ok": True, "message": f"已删除市场源 {args.market_id}"}, 0
    if args.market_command == "refresh":
        lock_err = _adopt_locks()
        if lock_err:
            return {"ok": False, "message": lock_err}, 1
        results = plugin_market.refresh_all_markets(paths, market_id=args.market_id or "")
        ok = all(r["ok"] for r in results)
        lines = [
            f"{'●' if r['ok'] else '×'} {r['market_id']}: "
            + ("离线缓存兜底" if r["offline_cache"] else ("已刷新" if r["ok"] else f"出错: {r['error']}"))
            for r in results
        ]
        return {"ok": ok, "results": results, "message": "\n".join(lines)}, (0 if ok else 1)
    return {"ok": False, "message": "未知 market 子命令"}, 2


def _confirm_or_refuse(prompt: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        return False
    answer = input(f"{prompt} [y/N] ").strip().lower()
    return answer in ("y", "yes")


def _visibility_tag(visibility: str) -> str:
    if visibility == "internal":
        return " [底座]"
    if visibility == "environment":
        return " [运行环境适配]"
    return ""


def _format_preset_show(preset_dict: dict[str, Any], source: str, status: dict[str, Any]) -> str:
    lines = [
        f"预设包：{preset_dict['name']} ({preset_dict['id']}) v{preset_dict['version']}",
        f"来源：{source}",
    ]
    if preset_dict.get("description"):
        lines.append(f"说明：{preset_dict['description']}")
    if status["markets"]:
        lines.append("市场源：")
        for m in status["markets"]:
            tag = {"unchanged": "已登记", "add": "待添加", "update": "待更新"}.get(m["action"], m["action"])
            lines.append(f"  - {m['id']} [{m['trust_tier']}] ({tag})  {m['url']}")
    if status["extensions"]:
        lines.append("随版扩展：")
        for e in status["extensions"]:
            tag = {"enabled": "已启用", "available": "待启用", "missing": "未找到"}.get(e["state"], e["state"])
            opt = "（可选）" if e.get("optional") else ""
            note = f" — {e['note']}" if e.get("note") else ""
            lines.append(f"  - {e['package']}{opt} ({tag}){note}")
    if status["plugins"]:
        lines.append("推荐插件：")
        for p in status["plugins"]:
            opt = "（可选）" if p.get("optional") else ""
            mkt = f" @{p['market_id']}" if p.get("market_id") else ""
            if p.get("installed"):
                st = f"已装 v{p['installed_version']}" + ("" if p.get("enabled") else "，当前停用")
            else:
                st = "未安装"
            note = f" — {p['note']}" if p.get("note") else ""
            lines.append(f"  - {p['id']}{mkt}{opt} ({st}){note}")
    if preset_dict.get("notes"):
        lines.append("使用提示：")
        for line in preset_dict["notes"]:
            lines.append(f"  - {line}")
    if preset_dict.get("links"):
        lines.append("相关文档：")
        for link in preset_dict["links"]:
            lines.append(f"  - {link['label']}：{link['url']}")
    return "\n".join(lines)


def _format_preset_plan(preset_plan: dict[str, Any]) -> str:
    preset_dict = preset_plan["preset"]
    lines = [
        f"预览应用预设：{preset_dict['name']} ({preset_dict['id']}) v{preset_dict['version']}",
        f"来源：{preset_plan.get('source', '')}",
    ]
    step = 0
    if preset_plan["markets"]:
        step += 1
        lines.append(f"{step}. 市场源：")
        for m in preset_plan["markets"]:
            tag = {"unchanged": "保持不变", "add": "新增", "update": "更新"}.get(m["action"], m["action"])
            lines.append(f"  - [{tag}] {m['id']} ({m['trust_tier']}) -> {m['url']}")
            if m.get("token_dropped"):
                lines.append("    注意：地址换了主机，原访问令牌不会发给新地址；应用后这个市场源不带令牌，需要的话重新配置")
    if preset_plan["extensions"]:
        step += 1
        lines.append(f"{step}. 随版扩展：")
        for e in preset_plan["extensions"]:
            tag = {"unchanged": "已启用", "enable": "将启用", "skipped_optional": "跳过（可选）"}.get(e["action"], e["action"])
            extra = f"（{e['reason']}）" if e.get("reason") else ""
            lines.append(f"  - [{tag}] {e['package']}{extra}")
    if preset_plan["plugins"]:
        step += 1
        lines.append(f"{step}. 插件安装：")
        for p in preset_plan["plugins"]:
            if p["action"] == "unchanged":
                lines.append(f"  - [保留] {p['id']} v{p.get('installed_version', '')}（已安装，保留现有配置）")
            elif p["action"] == "skipped_optional":
                lines.append(f"  - [跳过] {p['id']}（可选：{p.get('reason', '')}）")
            elif p["action"] == "install":
                plan = p["plan"]
                lines.append(f"  - [安装] {plan['name']} ({plan['plugin_id']}) v{plan['version']} [{plan['trust_tier']}]")
                lines.append(f"    SHA-256：{plan['sha256'][:16]}…  计划哈希：{plan['plan_hash'][:16]}…")
                perms = plan.get("permissions") or {}
                for item in perms.get("summary") or ():
                    lines.append(f"    权限：{item}")
                if perms.get("network_hosts"):
                    lines.append(f"    外联域名：{', '.join(perms['network_hosts'])}")
                if not plan.get("official_protocol"):
                    lines.append(f"    警告（非官方协议）：{plan.get('risk_notice', '')}")
    if not preset_plan.get("has_changes"):
        lines.append("当前部署已与预设一致，无需改动。")
    return "\n".join(lines)


def _format_preset_applied(result: dict[str, Any]) -> str:
    preset_dict = result["preset"]
    lines = [f"已应用预设：{preset_dict['name']} ({preset_dict['id']}) v{preset_dict['version']}"]
    added_mkts = [m["id"] for m in result.get("markets") or () if m["action"] in ("add", "update")]
    if added_mkts:
        lines.append(f"市场源已登记/更新：{', '.join(added_mkts)}")
    enabled_exts = [e["package"] for e in result.get("extensions") or () if e["action"] == "enabled"]
    if enabled_exts:
        lines.append(f"随版扩展已启用：{', '.join(enabled_exts)}（重启 Bridge 后生效：{RESTART}）")
    installed_plugins = [p for p in result.get("plugins") or () if p["action"] == "installed"]
    if installed_plugins:
        lines.append("已安装插件：" + "、".join(f"{p['id']} v{p['version']}" for p in installed_plugins))
    need_auth = [p["id"] for p in installed_plugins if p.get("next_action") == "auth"]
    if need_auth:
        lines.append(f"待完成账号登录：{', '.join(need_auth)}（运行 covey plugins login <id> 或在网页设置完成登录）")
    skipped = [p for p in result.get("plugins") or () if p["action"] == "skipped_optional"]
    if skipped:
        lines.append("已跳过可选插件：" + "、".join(f"{p['id']}（{p.get('reason', '')}）" for p in skipped))
    if not added_mkts and not enabled_exts and not installed_plugins:
        lines.append("当前部署已与预设一致，未做任何修改。")
    return "\n".join(lines)


def show_preset(source: str, environ=None, root: Path = extensions.ROOT) -> dict[str, Any]:
    """Load a static preset and inspect its status against the current environment."""
    effective = os.environ if environ is None else environ
    paths = _plugin_paths(effective, root)
    preset, resolved_source = plugin_presets.load_preset(source)
    status = plugin_presets.inspect_preset(paths, preset, environ=dict(effective), root=root)
    return {
        "ok": True,
        "source": resolved_source,
        "preset": preset.to_dict(),
        "status": status,
    }


def apply_preset(
    source: str,
    *,
    dry_run: bool = False,
    yes: bool = False,
    environ=None,
    root: Path = extensions.ROOT,
    as_json: bool = False,
) -> tuple[dict[str, Any], int]:
    """Validate, preview and idempotently apply a static ``covey-preset.json`` manifest."""
    effective = os.environ if environ is None else environ
    paths = _plugin_paths(effective, root)
    preset, resolved_source = plugin_presets.load_preset(source)
    preset_plan = plugin_presets.prepare_preset_plan(
        paths, preset, source=resolved_source, environ=dict(effective), root=root,
    )

    to_enable = [e["package"] for e in preset_plan["extensions"] if e["action"] == "enable"]
    if to_enable:
        current_exts = extensions.enabled(effective, root)
        wanted = current_exts + [pkg for pkg in to_enable if pkg not in current_exts]
        conflict = check(wanted, effective, root)
        if conflict:
            plugin_presets.cleanup_preset_plan(paths, preset_plan)
            raise plugin_presets.PresetError(f"启用预设扩展存在冲突：{conflict}")

    if dry_run:
        plugin_presets.cleanup_preset_plan(paths, preset_plan)
        return {"ok": True, "dry_run": True, "plan": preset_plan, "message": _format_preset_plan(preset_plan)}, 0

    if not preset_plan["has_changes"]:
        plugin_presets.cleanup_preset_plan(paths, preset_plan)
        out = {
            "ok": True,
            "changed": False,
            "source": resolved_source,
            "preset": preset_plan["preset"],
            "markets": [{"id": m["id"], "action": m["action"], "url": m["url"]} for m in preset_plan["markets"]],
            "extensions": [{"package": e["package"], "action": e["action"]} for e in preset_plan["extensions"]],
            "plugins": [
                {
                    "id": p["id"],
                    "action": p["action"],
                    **({"installed_version": p["installed_version"]} if p.get("installed_version") else {}),
                    **({"reason": p["reason"]} if p.get("reason") else {}),
                }
                for p in preset_plan["plugins"]
            ],
        }
        out["message"] = _format_preset_applied(out)
        return out, 0

    if not as_json:
        print(_format_preset_plan(preset_plan))
    if not _confirm_or_refuse("确认应用以上预设（登记市场源、启用扩展并安装插件，接受以上权限与风险提示）？", yes):
        plugin_presets.cleanup_preset_plan(paths, preset_plan)
        return {"ok": False, "message": "未确认（非交互模式请加 --yes），已取消且未改动现网", "plan": preset_plan}, 1

    try:
        applied_markets = plugin_presets.apply_market_actions(paths, preset_plan["markets"])
        applied_exts: list[dict[str, Any]] = []
        for ext_row in preset_plan["extensions"]:
            if ext_row["action"] == "enable":
                res = turn(ext_row["package"], True, effective, root)
                if not res.get("ok"):
                    raise plugin_presets.PresetError(str(res.get("message") or f"启用扩展 {ext_row['package']} 出错"))
                applied_exts.append({"package": ext_row["package"], "action": "enabled"})
            else:
                applied_exts.append({
                    "package": ext_row["package"],
                    "action": ext_row["action"],
                    **({"reason": ext_row["reason"]} if ext_row.get("reason") else {}),
                })
        refreshed = plugin_presets.refresh_preset_markets(paths, preset_plan["markets"])
        applied_plugins = plugin_presets.commit_preset_plugins(paths, preset_plan, risk_acknowledged=True)
    except BaseException:
        plugin_presets.cleanup_preset_plan(paths, preset_plan)
        raise

    out = {
        "ok": True,
        "changed": True,
        "source": resolved_source,
        "preset": preset_plan["preset"],
        "markets": applied_markets,
        "market_refresh": refreshed,
        "extensions": applied_exts,
        "plugins": applied_plugins,
    }
    out["message"] = _format_preset_applied(out)
    return out, 0


def _handle_preset_cmd(args: argparse.Namespace, as_json: bool) -> tuple[dict[str, Any], int]:
    if args.preset_command == "show":
        result = show_preset(args.source)
        result["message"] = _format_preset_show(result["preset"], result["source"], result["status"])
        return result, 0
    if args.preset_command == "apply":
        if not args.dry_run:
            lock_err = _adopt_locks()
            if lock_err:
                return {"ok": False, "message": lock_err}, 1
        return apply_preset(args.source, dry_run=bool(args.dry_run), yes=bool(args.yes), as_json=as_json)
    return {"ok": False, "message": "未知 preset 子命令"}, 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="covey_plugins.py", description="查看、装卸与管理扩展和插件")
    commands = parser.add_subparsers(dest="command", required=True)

    shown = commands.add_parser("list", help="列出扩展与已安装插件")
    shown.add_argument("--json", action="store_true")

    for name, help_text in (("enable", "启用扩展或插件"), ("disable", "停用扩展或插件")):
        commands.add_parser(name, help=help_text).add_argument("package")

    doc_cmd = commands.add_parser("doctor", help="检查启用的扩展与已装插件能否正常加载")
    doc_cmd.add_argument("--fix", action="store_true", help="自动清理数据根 extensions/enabled 中的旧包别名与退役包残留")
    doc_cmd.add_argument("--json", action="store_true")

    checking = commands.add_parser("deploy-check", help="部署前让启用的扩展检查这份代码能否在本机运行（打印一行 JSON）")
    checking.add_argument("--harness-config", type=Path, help="Harness 配置（默认：数据根的 harnesses.json）")

    mkt = commands.add_parser("market", help="管理双静态插件市场源")
    mkt_sub = mkt.add_subparsers(dest="market_command", required=True)
    mlist = mkt_sub.add_parser("list", help="列出所有静态市场源")
    mlist.add_argument("--json", action="store_true")
    madd = mkt_sub.add_parser("add", help="添加一个自定义或私有市场源")
    madd.add_argument("market_id", help="市场源 ID")
    madd.add_argument("url", help="covey-plugins.json 静态地址（https:// 或 file://）")
    madd.add_argument("--name", default="", help="市场显示名称")
    madd.add_argument("--token-file", default="", help="只读鉴权令牌文件路径（须 0o600）")
    madd.add_argument("--json", action="store_true")
    mrm = mkt_sub.add_parser("remove", help="移除市场源")
    mrm.add_argument("market_id", help="市场源 ID")
    mrm.add_argument("--json", action="store_true")
    mref = mkt_sub.add_parser("refresh", help="刷新市场静态索引缓存")
    mref.add_argument("market_id", nargs="?", default="", help="可选：只刷新指定市场源")
    mref.add_argument("--json", action="store_true")

    pst = commands.add_parser("preset", help="查看或一键应用静态插件预设包（covey-preset.json）")
    pst_sub = pst.add_subparsers(dest="preset_command", required=True)
    pshow = pst_sub.add_parser("show", help="查看预设包清单与当前环境就绪状态")
    pshow.add_argument("source", help="预设清单地址（本地路径、bundled:// 或 https://）")
    pshow.add_argument("--json", action="store_true")
    papply = pst_sub.add_parser("apply", help="幂等应用预设包（市场源、随版扩展与推荐插件）")
    papply.add_argument("source", help="预设清单地址（本地路径、bundled:// 或 https://）")
    papply.add_argument("--dry-run", action="store_true", help="仅校验并预览将执行的变更与插件权限，不落盘")
    papply.add_argument("--yes", action="store_true", help="跳过交互确认并确认风险提示")
    papply.add_argument("--json", action="store_true")

    inst = commands.add_parser("install", help="两步预览并安装插件（支持市场 ID 或本地路径）")
    inst.add_argument("target", help="市场插件 ID 或本地目录/压缩包路径")
    inst.add_argument("--market", default="", help="指定来源市场 ID（本地升级已有插件时默认保留原市场源，传 local 可解绑）")
    inst.add_argument("--dry-run", action="store_true", help="仅做哈希与权限预览，不落盘")
    inst.add_argument("--yes", action="store_true", help="跳过交互确认并确认风险提示")
    inst.add_argument("--json", action="store_true")

    upg = commands.add_parser("upgrade", help="从原绑定市场源升级已装插件")
    upg.add_argument("plugin_id", help="已安装插件 ID")
    upg.add_argument("--dry-run", action="store_true", help="仅预览升级与权限差异")
    upg.add_argument("--yes", action="store_true", help="跳过交互确认并确认权限变化")
    upg.add_argument("--json", action="store_true")

    rb = commands.add_parser("rollback", help="单步回滚到上一保留版本")
    rb.add_argument("plugin_id", help="已安装插件 ID")
    rb.add_argument("--json", action="store_true")

    uninst = commands.add_parser("uninstall", help="两阶段卸载插件（始终强制清空密钥）")
    uninst.add_argument("plugin_id", help="已安装插件 ID")
    uninst.add_argument("--purge", action="store_true", help="连同插件私有数据与配置目录一并删除")
    uninst.add_argument("--yes", action="store_true", help="跳过交互确认")
    uninst.add_argument("--json", action="store_true")

    st = commands.add_parser("status", help="查看单个插件或扩展的详细状态")
    st.add_argument("plugin_id", help="插件或扩展 ID")
    st.add_argument("--json", action="store_true")

    lg = commands.add_parser("logs", help="查看插件脱敏日志")
    lg.add_argument("plugin_id", help="插件 ID")
    lg.add_argument("--limit", type=int, default=200, help="最多显示多少行（默认 200）")
    lg.add_argument("--json", action="store_true")

    lgn = commands.add_parser("login", help="在终端触发插件多步登录（支持二维码与 PIN 码）")
    lgn.add_argument("plugin_id", help="插件 ID")
    lgn.add_argument("--json", action="store_true")

    new_cmd = commands.add_parser("new", help="按模板新建独立自包含的 v1 插件脚手架目录")
    new_cmd.add_argument("plugin_id", help="插件 ID（2–32 位小写字母、数字和连字符）")
    new_cmd.add_argument(
        "--template",
        choices=plugin_dev.TEMPLATES,
        default="tool",
        help="模板类型（tool/channel/acp-agent/connector/model-gateway/background-monitor）",
    )
    new_cmd.add_argument("--dir", type=Path, default=None, help="父目录（默认当前目录下的 plugins/）")
    new_cmd.add_argument("--name", default="", help="插件显示名称")
    new_cmd.add_argument("--with-market-meta", action="store_true", help="同时生成 market-meta.json 市场元数据文件")
    new_cmd.add_argument("--force", action="store_true", help="允许覆盖已有非空目录")
    new_cmd.add_argument("--json", action="store_true")

    val_cmd = commands.add_parser("validate", help="校验插件清单、python -I 隔离、通用隐私与打包回环")
    val_cmd.add_argument("plugin_dir", type=Path, help="插件源码目录")
    val_cmd.add_argument("--json", action="store_true")

    tst_cmd = commands.add_parser("test", help="在隔离 Python 环境下运行插件单测或黑盒协议一致性校验")
    tst_cmd.add_argument("plugin_dir", type=Path, help="插件源码目录")
    tst_cmd.add_argument("--conformance", action="store_true", help="运行黑盒协议一致性校验（握手、错码、三态、并发与优雅退出）")
    tst_cmd.add_argument("--json", action="store_true")

    dinst = commands.add_parser("dev-install", help="先校验再将本地插件目录安装到本机数据根试跑（不改动源码仓）")
    dinst.add_argument("plugin_dir", type=Path, help="本地插件源码目录")
    dinst.add_argument("--dry-run", action="store_true", help="仅校验并预览，不写入数据根")
    dinst.add_argument("--json", action="store_true")

    mig = commands.add_parser("migrate-legacy", help="扫描并安全归档与已装插件重复的手工技能及声明的旧手工副本")
    mig.add_argument("--dry-run", action="store_true", help="仅只读扫描并预览待归档项（默认）")
    mig.add_argument("--apply", action="store_true", help="执行归档迁移并将旧副本备份到可逆目录")
    mig.add_argument("--home", type=Path, default=None, help="待扫描的用户家目录（默认当前家目录）")
    mig.add_argument("--backup-dir", type=Path, default=None, help="指定可逆归档备份目录")
    mig.add_argument("--manifest", type=Path, action="append", default=[], help="附加通用旧路径/旧技能迁移声明 JSON 文件（可重复）")
    mig.add_argument("--json", action="store_true")
    return parser


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))

    if args.command == "deploy-check":
        try:
            result = deploy_check(args.harness_config)
        except extensions.ExtensionError as error:
            result = {"ok": False, "problems": [str(error)], "notes": [], "packages": [error.package]}
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1

    paths = _plugin_paths()
    try:
        if args.command == "list":
            result = listing()
            if as_json:
                print(json.dumps(result, ensure_ascii=False, indent=1))
            else:
                print(f"启用扩展：{', '.join(result['enabled']) or '（无）'}"
                      f"{'（来自 COVEY_EXTENSIONS）' if result['overridden_by_env'] else ''}")
                print(f"本部署的选择：{result['choice_file']}")
                for row in result["packages"]:
                    mark = "●" if row["enabled"] else "○"
                    where = row["found"] or "找不到"
                    vis_tag = _visibility_tag(str(row.get("visibility") or "user"))
                    print(f"{mark} {row['package']:<20} {row['source'] or '未启用':<12} {row['summary']}  [{where}]{vis_tag}")
                v1_items = [item for item in result["items"] if item["runtime_kind"] != "core_hook"]
                if v1_items:
                    print("已安装插件：")
                    for item in v1_items:
                        mark = "●" if item["enabled"] else "○"
                        ver_label = _format_version(item["version"])
                        up_tag = ""
                        if item.get("upgradable_to") and item.get("upgrade_state") != "skipped":
                            suffix = "，需确认权限" if item.get("upgrade_state") == "needs_permission" else ""
                            up_tag = f"  [可升至 v{item['upgradable_to']}{suffix}]"
                        print(f"{mark} {item['id']:<20} {ver_label:<11} {item['status']:<12} auth={item['auth_state']}  {item['summary']}{up_tag}")
                upgradable = result.get("upgradable_plugins") or []
                if upgradable:
                    brief = "、".join(f"{u['id']} v{u['current_version']}→v{u['available_version']}" for u in upgradable)
                    print(f"提示：有 {len(upgradable)} 个插件可升级（{brief}），运行 covey plugins upgrade <id> 升级")
            return 0

        if args.command == "doctor":
            if args.fix:
                lock_err = _adopt_locks()
                if lock_err:
                    print(json.dumps({"ok": False, "message": lock_err}, ensure_ascii=False) if as_json else lock_err)
                    return 1
            result = doctor(fix=bool(args.fix))
            print(json.dumps(result, ensure_ascii=False, indent=1) if as_json else result["message"])
            return 0 if result["ok"] else 1

        if args.command in ("enable", "disable"):
            lock_err = _adopt_locks()
            if lock_err:
                print(lock_err)
                return 1
            result = turn(args.package, args.command == "enable")
            print(result["message"])
            return 0 if result["ok"] else 1

        if args.command == "market":
            result, code = _handle_market_cmd(args, paths)
            print(json.dumps(result, ensure_ascii=False, indent=1) if as_json else result["message"])
            return code

        if args.command == "preset":
            result, code = _handle_preset_cmd(args, as_json)
            print(json.dumps(result, ensure_ascii=False, indent=1) if as_json else result["message"])
            return code

        if args.command in ("install", "upgrade"):
            lock_err = _adopt_locks()
            if lock_err:
                print(json.dumps({"ok": False, "message": lock_err}, ensure_ascii=False) if as_json else lock_err)
                return 1
            target = args.target if args.command == "install" else args.plugin_id
            market_id = getattr(args, "market", "")
            plan = plugin_market.preview_install(paths, target, market_id=market_id)
            if args.dry_run:
                out = {"ok": True, "dry_run": True, "plan": plan}
                print(json.dumps(out, ensure_ascii=False, indent=1) if as_json else _format_preview(plan))
                return 0
            if not as_json:
                print(_format_preview(plan))
            if not _confirm_or_refuse("确认执行安装/升级并接受以上权限与风险提示？", args.yes):
                msg = "未确认（非交互模式请加 --yes），已取消且未改动现网"
                print(json.dumps({"ok": False, "message": msg, "plan": plan}, ensure_ascii=False) if as_json else msg)
                return 1
            done = plugin_market.commit_install(paths, plan["plan_id"], plan["plan_hash"], risk_acknowledged=True)
            msg = f"已装好 {done['plugin_id']} v{done['version']}"
            if done.get("origin_preserved") and done.get("origin_market_id"):
                msg += f"（保留原市场源 {done['origin_market_id']}）"
            if done.get("next_action") == "auth":
                msg += "（请运行 login 完成账号登录）"
            if done["config_pruned"]:
                msg += f"，清掉了 {len(done['config_pruned'])} 个新版不再使用的旧配置项（回滚时恢复）"
            print(json.dumps({**done, "message": msg}, ensure_ascii=False, indent=1) if as_json else msg)
            return 0

        if args.command == "rollback":
            lock_err = _adopt_locks()
            if lock_err:
                print(json.dumps({"ok": False, "message": lock_err}, ensure_ascii=False) if as_json else lock_err)
                return 1
            # Same as the web page: the version rolled back from is skipped, or the next market sync reinstalls it.
            done = plugin_market.rollback_plugin(paths, args.plugin_id, record_bad_version=True)
            msg = f"已将 {done['plugin_id']} 从 v{done['rolled_back_from']} 回滚到 v{done['current_version']}"
            if done["config_restored"]:
                msg += f"，恢复了升级时清掉的 {len(done['config_restored'])} 个旧配置项"
            print(json.dumps({**done, "message": msg}, ensure_ascii=False, indent=1) if as_json else msg)
            return 0

        if args.command == "uninstall":
            lock_err = _adopt_locks()
            if lock_err:
                print(json.dumps({"ok": False, "message": lock_err}, ensure_ascii=False) if as_json else lock_err)
                return 1
            blockers = plugin_market.check_uninstall_blockers(paths, args.plugin_id)
            if blockers:
                msg = "；".join(blockers)
                print(json.dumps({"ok": False, "message": msg}, ensure_ascii=False) if as_json else msg)
                return 1
            prompt = f"确认卸载 {args.plugin_id}（将强制清除密钥{'并删除数据目录' if args.purge else '，保留本地数据目录'}）？"
            if not _confirm_or_refuse(prompt, args.yes):
                msg = "未确认（非交互模式请加 --yes），已取消卸载"
                print(json.dumps({"ok": False, "message": msg}, ensure_ascii=False) if as_json else msg)
                return 1
            done = plugin_market.uninstall_plugin(paths, args.plugin_id, keep_data=not args.purge)
            msg = f"已卸载 {done['plugin_id']}（密钥已彻底清除）"
            print(json.dumps({**done, "message": msg}, ensure_ascii=False, indent=1) if as_json else msg)
            return 0

        if args.command == "status":
            catalog = plugin_catalog.unified_catalog(
                paths,
                market_updates=plugin_market.check_available_updates(paths),
                include_internal=True,
                include_core_hooks=True,
            )
            match = next((item for item in catalog["items"] if item["id"] == args.plugin_id), None)
            if match is None:
                msg = f"找不到插件或扩展: {args.plugin_id}"
                print(json.dumps({"ok": False, "message": msg}, ensure_ascii=False) if as_json else msg)
                return 1
            if as_json:
                print(json.dumps({"ok": True, "plugin": match}, ensure_ascii=False, indent=1))
            else:
                ver_label = _format_version(match["version"])
                vis_tag = _visibility_tag(str(match.get("visibility") or "user"))
                print(f"{match['name']} ({match['id']}) {ver_label} [{match['runtime_kind']}]{vis_tag}")
                print(f"状态：{match['status']}  登录态：{match['auth_state']}  启用：{'是' if match['enabled'] else '否'}")
                if match.get("upgradable_to") and match.get("upgrade_state") != "skipped":
                    print(f"更新：市场 {match['market_id']} 已有新版本 v{match['upgradable_to']} 可升（运行 covey plugins upgrade {match['id']}）")
                if match.get("status_note"):
                    print(f"说明：{match['status_note']}")
            return 0

        if args.command == "logs":
            lines = plugin_logs.read_disk_tail(paths.plugin_log_file(args.plugin_id), limit=args.limit)
            if as_json:
                print(json.dumps({"ok": True, "plugin_id": args.plugin_id, "lines": lines}, ensure_ascii=False, indent=1))
            else:
                print("\n".join(lines) if lines else f"插件 {args.plugin_id} 暂无落盘日志")
            return 0

        if args.command == "login":
            lock_err = _adopt_locks()
            if lock_err:
                print(json.dumps({"ok": False, "message": lock_err}, ensure_ascii=False) if as_json else lock_err)
                return 1
            result = _cli_login(paths, args.plugin_id, as_json=as_json)
            print(json.dumps(result, ensure_ascii=False, indent=1) if as_json else result["message"])
            return 0 if result["ok"] else 1

        if args.command == "new":
            result = plugin_dev.scaffold_plugin(
                args.plugin_id,
                template=args.template,
                target_parent=args.dir,
                name=args.name,
                force=bool(args.force),
                with_market_meta=bool(args.with_market_meta),
            )
            print(json.dumps(result, ensure_ascii=False, indent=1) if as_json else result["message"])
            return 0

        if args.command == "validate":
            result = plugin_dev.validate_plugin(args.plugin_dir)
            print(json.dumps(result, ensure_ascii=False, indent=1) if as_json else result["message"])
            return 0 if result["ok"] else 1

        if args.command == "test":
            result = (
                plugin_dev.run_conformance_checks(args.plugin_dir)
                if args.conformance
                else plugin_dev.run_plugin_tests(args.plugin_dir)
            )
            print(json.dumps(result, ensure_ascii=False, indent=1) if as_json else result["message"])
            return 0 if result["ok"] else 1

        if args.command == "dev-install":
            if not args.dry_run:
                lock_err = _adopt_locks()
                if lock_err:
                    print(json.dumps({"ok": False, "message": lock_err}, ensure_ascii=False) if as_json else lock_err)
                    return 1
            result = plugin_dev.dev_install_plugin(paths, args.plugin_dir, dry_run=bool(args.dry_run))
            print(json.dumps(result, ensure_ascii=False, indent=1) if as_json else result["message"])
            return 0 if result["ok"] else 1

        if args.command == "migrate-legacy":
            if args.dry_run and args.apply:
                msg = "--dry-run 与 --apply 不能同时使用"
                print(json.dumps({"ok": False, "message": msg}, ensure_ascii=False) if as_json else msg)
                return 2
            if args.apply:
                lock_err = _adopt_locks()
                if lock_err:
                    print(json.dumps({"ok": False, "message": lock_err}, ensure_ascii=False) if as_json else lock_err)
                    return 1
                result = plugin_migrate.apply_legacy_migration(
                    paths,
                    home_dir=args.home,
                    manifests=args.manifest,
                    backup_dir=args.backup_dir,
                )
            else:
                result = plugin_migrate.plan_legacy_migration(
                    paths,
                    home_dir=args.home,
                    manifests=args.manifest,
                )
            print(json.dumps(result, ensure_ascii=False, indent=1) if as_json else result["message"])
            return 0 if result["ok"] else 1

    except (extensions.ExtensionError, plugin_market.MarketError, plugin_presets.PresetError,
            plugin_manifest.ManifestError, plugin_secrets.CredentialError, plugin_rpc.PluginRpcError,
            ValueError, KeyError) as error:
        result = {"ok": False, "message": str(error)}
        print(json.dumps(result, ensure_ascii=False) if as_json else result["message"])
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
