"""Fail-before-fix and regression tests for plugin build caching, web settings scan
deduplication, quota plugin manifest caching, and cold-topic web_collect hot paths.
"""
from __future__ import annotations

import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.butler import switch_on
from support.records import write_job, write_topic
from support.world import UnifiedCase

from covey.app.butler import butler_asks
from covey.app.butler.butler_env import ButlerEnv
from covey.app.panels import weekly_usage
from covey.app.plugins.manager import PluginManager
from covey.app.plugins.supervisor import ManagedPlugin
from covey.app.web import (
    web_collect as app_collect,
    web_ops,
    web_panels,
    web_plugins,
    web_settings,
    web_turns,
)
from covey.app.web.web_collect import Collector
from covey.core import (
    collab_records,
    file_cache,
    nodes,
    plugin_cache,
    plugin_manifest,
    plugin_ops,
    plugin_secrets,
    plugin_store,
    quota_sources,
    web_sync,
)
from covey.core.history_storage import append_history
from covey.core.jobs import jobs_dir, topic_job_records
from covey.core.state import write_json
from covey.core.store import directory_store
from covey.core.workspaces import config_path

CHAT = "oc_dm_perf"
TOPIC = "a" * 32
T0 = 1_760_000_000.0


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(ts))


def _install_v1_plugin(
    paths: plugin_store.PluginPaths,
    plugin_id: str,
    manifest: dict,
    *,
    enabled: bool = True,
    version: str = "1.0.0",
    origin_market_id: str = "",
) -> Path:
    vdir = paths.plugin_version_dir(plugin_id, version)
    vdir.mkdir(parents=True, exist_ok=True)
    write_json(vdir / plugin_manifest.MANIFEST_FILENAME, manifest, ensure_ascii=False, indent=2)
    rt = manifest.get("runtime") if isinstance(manifest.get("runtime"), dict) else {}
    plugin_store.upsert_installed(
        paths,
        plugin_id,
        {
            "id": plugin_id,
            "name": manifest.get("name", plugin_id),
            "current_version": version,
            "enabled": enabled,
            "source": "local",
            "origin_market_id": origin_market_id,
            "runtime_kind": rt.get("kind", "declarative"),
            "activation": rt.get("activation", "declarative"),
            "installed_at": "2026-12-08T00:00:00+00:00",
        },
    )
    return vdir


def _base_manifest(plugin_id: str, *, runtime: dict | None = None, secrets: list | None = None,
                   auth: dict | None = None, contributes: dict | None = None) -> dict:
    body: dict = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": f"Demo {plugin_id}",
        "version": "1.0.0",
        "description": "Demo plugin for cache test",
        "publisher": "Demo",
        "homepage": "https://example.invalid/demo",
        "license": "MIT",
        "official_protocol": True,
        "engines": {"covey": ">=0.1.0", "plugin_protocol": 1},
        "contributes": contributes if contributes is not None else {"declarative": {"skills": []}},
        "permissions": {
            "network_hosts": [],
            "local_data": True,
            "connections": [],
            "write_confirmation": "none",
            "risk_level": "low",
            "summary": ["仅用于本地缓存测试"],
        },
    }
    if runtime is not None:
        body["runtime"] = runtime
    if secrets is not None:
        body["secrets"] = secrets
    if auth is not None:
        body["auth"] = auth
    return body


class PluginBuildPerfTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.data_home = root / "data"
        self.state_dir = root / "state"
        self.data_home.mkdir()
        self.state_dir.mkdir()
        self.paths = plugin_store.resolve_paths(data_home=self.data_home, state_dir=self.state_dir)
        plugin_store.ensure_layout(self.paths)
        plugin_cache.changed()
        self.mgr = PluginManager(self.paths)
        self.runtime = SimpleNamespace(plugins=self.mgr, log=lambda *_a, **_kw: None, features=())
        self.env = SimpleNamespace(runtime=self.runtime, state_dir=self.state_dir, features=())
        self.wp = web_plugins.WebPlugins(self.env)

    def test_supervisor_snapshot_uses_stable_updated_at_and_started_at(self):
        managed = ManagedPlugin("demo-rt", self.paths)
        managed.client = SimpleNamespace(is_alive=True)
        managed.status = "running"
        managed.started_mono = 100.0
        managed.started_at = 1_760_000_123.0
        managed.updated_at = "2026-12-09T10:00:00+00:00"

        ticks = iter(["2026-12-09T10:00:01+00:00", "2026-12-09T10:00:55+00:00"])
        with mock.patch("covey.app.plugins.supervisor.utc_now_iso", side_effect=lambda: next(ticks)):
            snap1 = managed.snapshot(now=110.0)
            snap2 = managed.snapshot(now=165.0)

        self.assertEqual(snap1.get("started_at"), 1_760_000_123)
        self.assertEqual(snap2.get("started_at"), 1_760_000_123)
        self.assertEqual(snap1.get("updated_at"), snap2.get("updated_at"))
        self.assertEqual(snap1.get("updated_at"), "2026-12-09T10:00:00+00:00")

    def test_web_plugins_rev_and_payload_stable_across_seconds_for_running_plugin(self):
        _install_v1_plugin(
            self.paths,
            "demo-rt",
            _base_manifest(
                "demo-rt",
                runtime={"kind": "binary", "entry": ["run.sh"], "activation": "on_startup"},
            ),
        )
        snaps = [
            {
                "demo-rt": {
                    "plugin_id": "demo-rt",
                    "status": "running",
                    "auth_state": "none",
                    "pid_alive": True,
                    "crash_count_10m": 0,
                    "uptime_sec": 10,
                    "started_at": 1_760_000_000,
                    "updated_at": "2026-12-09T10:00:10+00:00",
                    "report": {},
                }
            },
            {
                "demo-rt": {
                    "plugin_id": "demo-rt",
                    "status": "running",
                    "auth_state": "none",
                    "pid_alive": True,
                    "crash_count_10m": 0,
                    "uptime_sec": 55,
                    "started_at": 1_760_000_000,
                    "updated_at": "2026-12-09T10:00:55+00:00",
                    "report": {},
                }
            },
        ]
        idx = {"n": 0}

        def next_snaps():
            return snaps[idx["n"]]

        with mock.patch.object(self.mgr.supervisor, "all_snapshots", side_effect=next_snaps):
            built1 = self.wp.build_all(now=T0 + 10)
            idx["n"] = 1
            built2 = self.wp.build_all(now=T0 + 55)

        index1, index2 = built1[web_plugins.INDEX_KEY], built2[web_plugins.INDEX_KEY]
        item1, item2 = built1["plugin:item:demo-rt"], built2["plugin:item:demo-rt"]
        self.assertEqual(index1["rev"], index2["rev"])
        self.assertEqual(
            web_sync.item("settings", web_plugins.INDEX_KEY, index1)["rev"],
            web_sync.item("settings", web_plugins.INDEX_KEY, index2)["rev"],
        )
        self.assertEqual(item1["rev"], item2["rev"])
        self.assertEqual(
            web_sync.item("settings", "plugin:item:demo-rt", item1)["rev"],
            web_sync.item("settings", "plugin:item:demo-rt", item2)["rev"],
        )
        self.assertNotIn("uptime_sec", item1)
        self.assertEqual(item1.get("started_at"), 1_760_000_000)

    def test_web_plugins_stamps_removes_30s_expiry_bucket_and_caches_ops_file(self):
        # Write an already-expired historical op (> 300s old).
        write_json(
            self.paths.ops_file,
            {
                "schema_version": 1,
                "ops": [
                    {
                        "op_run_id": "op-old",
                        "plugin_id": "demo-rt",
                        "kind": "install",
                        "state": "succeeded",
                        "started_at": _iso(T0 - 1000),
                        "updated_at": _iso(T0 - 900),
                        "finished_at": _iso(T0 - 900),
                        "steps": [],
                    }
                ],
            },
            ensure_ascii=False,
        )
        with mock.patch.object(plugin_ops, "list_ops", wraps=plugin_ops.list_ops) as ops_spy:
            s1 = self.wp.stamps(now=T0)
            s2 = self.wp.stamps(now=T0 + 35)
            s3 = self.wp.stamps(now=T0 + 95)

        self.assertEqual(s1, s2)
        self.assertEqual(s2, s3)
        self.assertEqual(ops_spy.call_count, 1)

        # Write a recently finished op (within ACTIVE_OP_KEEP_SECONDS=300):
        # stable while inside the 300s window (no 30s churn), flips once past 300s.
        write_json(
            self.paths.ops_file,
            {
                "schema_version": 1,
                "ops": [
                    {
                        "op_run_id": "op-recent",
                        "plugin_id": "demo-rt",
                        "kind": "upgrade",
                        "state": "succeeded",
                        "started_at": _iso(T0 + 1000),
                        "updated_at": _iso(T0 + 1005),
                        "finished_at": _iso(T0 + 1005),
                        "steps": [],
                    }
                ],
            },
            ensure_ascii=False,
        )
        in_win_1 = self.wp.stamps(now=T0 + 1020)
        in_win_2 = self.wp.stamps(now=T0 + 1120)
        expired = self.wp.stamps(now=T0 + 1310)
        self.assertEqual(in_win_1, in_win_2)
        self.assertNotEqual(in_win_2, expired)

    def test_plugin_catalog_and_web_plugins_cache_manifest_secrets_and_dedup_io(self):
        for name in ("plug-a", "plug-b", "plug-c"):
            _install_v1_plugin(
                self.paths,
                name,
                _base_manifest(
                    name,
                    secrets=[{"key": "api_key", "title": "API Key", "managed_by": "user", "required": True}],
                    auth={"connection_provider": f"prov-{name}", "mode": "fields", "supported_steps": ["fields"]},
                ),
            )
            plugin_secrets.write_plugin_secrets(self.paths, name, {"api_key": f"secret-value-{name}-1234"})
            plugin_store.upsert_connection(
                self.paths,
                f"prov-{name}:default",
                {"provider": f"prov-{name}", "owner_plugin_id": name, "auth_state": "signed_in", "display_name": name},
            )
        write_json(self.paths.ops_file, {"schema_version": 1, "ops": []}, ensure_ascii=False)

        # Warm caches once.
        warm = self.wp.build_all(now=T0)
        self.assertEqual(len(warm[web_plugins.INDEX_KEY]["items"]), 3)
        self.assertTrue(warm["plugin:item:plug-a"]["secrets"][0]["set"])
        self.assertEqual(warm["plugin:item:plug-a"]["secrets"][0]["hint"], "1234")

        # Second build_all with unchanged disk: zero load_manifest, zero parse_manifest_bytes,
        # zero read_plugin_secrets, and <= 1 read of ops/connections/registry.
        with mock.patch.object(plugin_manifest, "load_manifest", wraps=plugin_manifest.load_manifest) as lm_spy, \
                mock.patch.object(plugin_manifest, "parse_manifest_bytes", wraps=plugin_manifest.parse_manifest_bytes) as parse_spy, \
                mock.patch.object(plugin_secrets, "read_plugin_secrets", wraps=plugin_secrets.read_plugin_secrets) as sec_spy, \
                mock.patch.object(plugin_ops, "list_ops", wraps=plugin_ops.list_ops) as ops_spy, \
                mock.patch.object(plugin_store, "read_connections", wraps=plugin_store.read_connections) as conn_spy, \
                mock.patch.object(plugin_store, "read_registry", wraps=plugin_store.read_registry) as reg_spy:
            built = self.wp.build_all(now=T0 + 5)

        self.assertEqual(lm_spy.call_count, 0)
        self.assertEqual(parse_spy.call_count, 0)
        self.assertEqual(sec_spy.call_count, 0)
        self.assertLessEqual(ops_spy.call_count, 1)
        self.assertLessEqual(conn_spy.call_count, 1)
        self.assertLessEqual(reg_spy.call_count, 1)
        self.assertEqual(built["plugin:item:plug-a"]["secrets"][0]["hint"], "1234")

        # Updating a secret invalidates the stamp cache immediately.
        plugin_secrets.write_plugin_secrets(self.paths, "plug-a", {"api_key": "secret-value-rotated-9876"})
        rotated = self.wp.build_all(now=T0 + 10)
        self.assertEqual(rotated["plugin:item:plug-a"]["secrets"][0]["hint"], "9876")

        # Permission tampering (chmod 644) must invalidate cache and fail closed into error status.
        enc_file = self.paths.plugin_secret_file("plug-b")
        os.chmod(enc_file, 0o644)
        self.addCleanup(lambda: enc_file.exists() and os.chmod(enc_file, 0o600))
        tampered = self.wp.build_all(now=T0 + 15)
        self.assertEqual(tampered["plugin:item:plug-b"]["status"], "error")
        self.assertEqual(stat.S_IMODE(enc_file.stat().st_mode), 0o644)


class WebSettingsAndQuotaPerfTest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.app.runtime.access.remember_owner_chat("dm")
        (self.root / ".git").mkdir(exist_ok=True)
        write_json(
            config_path(self.ctx.state_dir),
            {"default": "project", "workspaces": {"project": str(self.work), "docs": str(self.root)}},
        )
        switch_on(self)
        self.env = ButlerEnv(
            runtime=self.app.runtime,
            topics=self.app.topics,
            messenger=self.app.messenger,
            voice=self.app.voice,
            state_dir=self.ctx.state_dir,
            profile=self.ctx.profile,
            settings=self.app.butler_env.settings,
        )
        self.ops = web_ops.Ops(self.env)
        self.web = self.ops.web_settings
        self.state = Path(self.ctx.state_dir)
        plugin_cache.changed()

    def test_web_settings_coarse_includes_link_json(self):
        link = nodes.node_dir(self.state, "box") / "link.json"
        self.assertTrue(web_settings.WebSettings.coarse(link))

        write_json(nodes.nodes_dir(self.state) / "registry.json", {"schema": 1, "nodes": {"box": {"title": "盒子"}}})
        nodes.write_link(self.state, "box", connected=True, heard=T0)
        base_ns = 60 * 10**9 * 2000
        os.utime(link, ns=(base_ns, base_ns))
        with mock.patch.dict(os.environ, {nodes.LISTEN_ENV: "127.0.0.1:1"}):
            s1 = self.web.stamps()
            os.utime(link, ns=(base_ns + 10 * 10**9, base_ns + 10 * 10**9))
            s2 = self.web.stamps()
            os.utime(link, ns=(base_ns + 65 * 10**9, base_ns + 65 * 10**9))
            s3 = self.web.stamps()

        self.assertEqual(s1, s2)
        self.assertNotEqual(s2, s3)

    def test_web_settings_snapshot_skips_threads_for_clean_parts_and_propagates_file_cache(self):
        self.web.snapshot("dm", fresh=True)

        # All clean with fresh=False: zero web-settings worker threads spawned.
        real_thread = threading.Thread
        spawned: list[str] = []

        def track_thread(*args, **kwargs):
            name = kwargs.get("name") or (args[2] if len(args) > 2 else "")
            if str(name).startswith("web-settings-"):
                spawned.append(str(name))
            return real_thread(*args, **kwargs)

        with mock.patch.object(web_settings.threading, "Thread", side_effect=track_thread):
            self.web.snapshot("dm", fresh=False)
        self.assertEqual(spawned, [])

        # Dirty only config/launch/workspace/about (via main-thread.json), keep home/repos clean,
        # and verify file_cache scope (both KEEP and PEEK) propagates into worker threads.
        observed_scopes: list[tuple[bool, bool]] = []
        orig_config = self.web.config

        def spy_config(*args, **kwargs):
            observed_scopes.append((file_cache.active() is not None, file_cache._keeping()))
            return orig_config(*args, **kwargs)

        mt_path = self.state / "main-thread.json"
        write_json(mt_path, {"mode": "butler", "updated": 1})
        cache = file_cache.enable("test-web-settings-cache")
        self.addCleanup(file_cache.disable)
        self.assertIsNotNone(cache)

        spawned.clear()
        with mock.patch.object(self.web, "config", side_effect=spy_config), \
                mock.patch.object(web_settings.threading, "Thread", side_effect=track_thread):
            with file_cache.reading(keep=True):
                self.web.snapshot("dm", fresh=False)
        self.assertIn("web-settings-config", spawned)
        self.assertNotIn("web-settings-home", spawned)
        self.assertNotIn("web-settings-repos", spawned)
        self.assertEqual(observed_scopes, [(True, True)])

        observed_scopes.clear()
        write_json(mt_path, {"mode": "butler", "updated": 2})
        mt_ns = mt_path.stat().st_mtime_ns + 1_000_000_000
        os.utime(mt_path, ns=(mt_ns, mt_ns))
        with mock.patch.object(self.web, "config", side_effect=spy_config):
            with file_cache.reading(keep=False):
                self.web.snapshot("dm", fresh=False)
        self.assertEqual(observed_scopes, [(True, False)])

    def test_proxy_replacement_page_is_cached_by_stamp(self):
        data_home = self.state / "plugin-data-home"
        paths = plugin_store.resolve_paths(data_home=data_home, state_dir=self.state)
        plugin_store.ensure_layout(paths)
        _install_v1_plugin(
            paths,
            "proxy-ext",
            _base_manifest(
                "proxy-ext",
                runtime={"kind": "python_venv", "entry": ["run.py"], "activation": "on_startup"},
                contributes={
                    "connector": {
                        "id": "proxy-ext",
                        "capabilities": ["status", "auth"],
                        "connection_provider": "proxy-ext-prov",
                    },
                    "settings_pages": [
                        {
                            "id": "proxy-v2",
                            "title": "新代答",
                            "icon": "wrench",
                            "description": "新代答设置页",
                            "replaces": "proxy",
                            "route": "proxy",
                        }
                    ],
                },
            ),
        )
        with mock.patch("covey.core.app_manifest.plugin_paths_for", return_value=paths):
            first = web_settings.proxy_replacement_page(self.state)
            self.assertEqual(first, {"plugin_id": "proxy-ext", "page_id": "proxy-v2", "title": "新代答"})
            with mock.patch.object(plugin_manifest, "load_manifest", wraps=plugin_manifest.load_manifest) as lm_spy, \
                    mock.patch.object(plugin_store, "installed_manifest", wraps=plugin_store.installed_manifest) as im_spy:
                second = web_settings.proxy_replacement_page(self.state)
            self.assertEqual(second, first)
            self.assertIsNot(second, first)
            self.assertEqual(lm_spy.call_count, 0)
            self.assertEqual(im_spy.call_count, 0)

            # Disabling plugin invalidates cache immediately.
            plugin_store.set_enabled(paths, "proxy-ext", False)
            self.assertIsNone(web_settings.proxy_replacement_page(self.state))

    def test_nodes_tab_deduplicates_node_facts_link_and_checks_reads(self):
        write_json(
            nodes.nodes_dir(self.state) / "registry.json",
            {"schema": 1, "nodes": {"local": {"title": "本机"}, "box": {"title": "盒子"}}},
        )
        for alias in ("local", "box"):
            nodes.write_link(self.state, alias, connected=True, heard=T0, skew=0)
            write_json(nodes.node_dir(self.state, alias) / "latest.json", {"t": T0, "got": T0})

        with mock.patch.object(nodes, "read_link", wraps=nodes.read_link) as link_spy, \
                mock.patch.object(nodes, "read_latest", wraps=nodes.read_latest) as latest_spy, \
                mock.patch.object(web_panels, "read_checks", wraps=web_panels.read_checks) as checks_spy:
            tab = web_panels.nodes_tab(self.state, None, now=T0)

        self.assertEqual(len(tab["items"]), 2)
        self.assertEqual(len(tab["rows"]), 2)
        self.assertEqual(link_spy.call_count, 2)
        self.assertEqual(latest_spy.call_count, 2)
        self.assertEqual(checks_spy.call_count, 1)

    def test_usage_and_usage_detail_share_single_readonly_jobs_scan(self):
        for i in range(4):
            write_job(
                self.state,
                f"k-u-{i}",
                topic_id=TOPIC,
                chat_id=CHAT,
                job_id=10 + i,
                message_id=f"m-u-{i}",
                harness_id="claude",
                model="claude-opus-4",
                status="done",
                created_at=_iso(T0 - i * 3600),
                updated_at=_iso(T0 - i * 3600 + 30),
                input_tokens=1000 * (i + 1),
                cache_read_tokens=200 * (i + 1),
                output_tokens=100 * (i + 1),
            )
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=1, origin={"title": "测试"})

        store = directory_store(jobs_dir(self.state))
        real_query = store.query
        query_calls: list[bool] = []

        def spy_query(*args, **kwargs):
            query_calls.append(bool(kwargs.get("readonly")))
            return real_query(*args, **kwargs)

        titles = {name: h.spec.title for name, h in self.app.topics.harnesses.items()}
        expected_summary = weekly_usage.summarize(
            [r for _, r in real_query(readonly=True)], T0 + 100, titles
        )
        expected_hist = weekly_usage.history(self.state, T0 + 100, titles, detail=False)
        expected_detail = weekly_usage.history(self.state, T0 + 100, titles, detail=True)

        with mock.patch.object(store, "query", side_effect=spy_query), \
                mock.patch.object(weekly_usage, "summarize", wraps=weekly_usage.summarize) as sum_spy:
            u = self.web.usage(now=T0 + 100)
            d = self.web.usage_detail(now=T0 + 100)

        self.assertEqual(len(query_calls), 1)
        self.assertTrue(all(query_calls))
        sum_spy.assert_called_once()
        self.assertEqual(u["tasks"], expected_summary["tasks"])
        self.assertEqual(u["tokens"], expected_summary["tokens"])
        self.assertEqual(u["history"], expected_hist)
        for key in ("days", "first", "topics", "models", "projects"):
            self.assertEqual(d[key], expected_detail[key], key)

        # New job written invalidates the cached scan via store.stamp().
        write_job(
            self.state,
            "k-u-new",
            topic_id=TOPIC,
            chat_id=CHAT,
            job_id=99,
            message_id="m-u-new",
            harness_id="claude",
            model="claude-opus-4",
            status="done",
            created_at=_iso(T0 + 50),
            updated_at=_iso(T0 + 60),
            input_tokens=500,
            cache_read_tokens=0,
            output_tokens=50,
        )
        d2 = self.web.usage_detail(now=T0 + 100)
        self.assertEqual(sum(day["tasks"] for day in d2["days"]), 5)

    def test_launch_reuses_config_choices_in_snapshot(self):
        from covey.app import launch_models

        with mock.patch.object(self.web, "proxy_panel", return_value=None), \
                mock.patch.object(launch_models, "available_models", wraps=launch_models.available_models) as am_spy:
            snap = self.web.snapshot("dm", fresh=True)

        self.assertIn("launch", snap)
        self.assertIn("config", snap)
        self.assertEqual(am_spy.call_count, 1)

    def test_quota_v1_plugin_sources_cached_by_manifest_and_config_stamp(self):
        data_home = self.state / "quota-plugin-home"
        paths = plugin_store.resolve_paths(data_home=data_home, state_dir=self.state)
        plugin_store.ensure_layout(paths)
        vdir = _install_v1_plugin(
            paths,
            "quota-demo",
            {
                **_base_manifest(
                    "quota-demo",
                    contributes={
                        "quota_source": {
                            "id": "demo-pool",
                            "title": "Demo Pool",
                            "command": "probe.py",
                            "env_from_config": {"DEMO_TIER": "tier"},
                        }
                    },
                ),
                "configuration": {
                    "type": "object",
                    "properties": {"tier": {"type": "string", "default": "free"}},
                },
            },
        )
        (vdir / "probe.py").write_text("#!/usr/bin/env python3\nprint('{}')\n")
        plugin_store.write_config(paths, "quota-demo", {"tier": "pro"})

        first, probs1 = quota_sources._v1_plugin_sources(paths=paths)
        self.assertEqual(probs1, [])
        self.assertEqual(len(first), 1)
        self.assertEqual(dict(first[0].env).get("DEMO_TIER"), "pro")

        with mock.patch.object(plugin_manifest, "load_manifest", wraps=plugin_manifest.load_manifest) as lm_spy, \
                mock.patch.object(plugin_store, "installed_manifest", wraps=plugin_store.installed_manifest) as im_spy, \
                mock.patch.object(plugin_manifest, "parse_manifest_bytes", wraps=plugin_manifest.parse_manifest_bytes) as parse_spy:
            second, probs2 = quota_sources._v1_plugin_sources(paths=paths)
        self.assertEqual(probs2, [])
        self.assertEqual(second, first)
        self.assertEqual(lm_spy.call_count, 0)
        self.assertEqual(im_spy.call_count, 0)
        self.assertEqual(parse_spy.call_count, 0)

        # Updating plugin config invalidates cached quota sources immediately.
        plugin_store.write_config(paths, "quota-demo", {"tier": "enterprise"})
        third, probs3 = quota_sources._v1_plugin_sources(paths=paths)
        self.assertEqual(probs3, [])
        self.assertEqual(dict(third[0].env).get("DEMO_TIER"), "enterprise")


class WebCollectPerfTest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.state = Path(self.ctx.state_dir)
        self.env = ButlerEnv(
            runtime=self.app.runtime,
            topics=self.app.topics,
            messenger=self.app.messenger,
            voice=self.app.voice,
            state_dir=self.state,
            profile=self.ctx.profile,
            settings=self.app.butler_env.settings,
        )
        env_patch = mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_COLLAB": "1", "COVEY_REVISIT": "1"})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _make_cold_topic(self, tid: str = TOPIC, num: int = 1):
        write_topic(self.state, topic_id=tid, chat_id=CHAT, harness_id="claude", topic_number=num, origin={"title": f"话题{num}"})
        write_job(
            self.state,
            f"k-{tid[:6]}-1",
            topic_id=tid,
            chat_id=CHAT,
            job_id=num,
            message_id=f"m-{tid[:6]}-1",
            status="done",
            updated_at=_iso(T0),
        )
        append_history(self.state / "topics" / tid / "history.jsonl", "user", "你好", {"message_id": f"m-{tid[:6]}-1"})
        append_history(self.state / "topics" / tid / "history.jsonl", "assistant", "好的", {"message_id": f"m-{tid[:6]}-1"})

    def test_web_collect_caches_menu_rev_handover_revs_and_collab_items(self):
        self._make_cold_topic(TOPIC, num=1)
        helper = "b" * 32
        self._make_cold_topic(helper, num=2)

        # Settled butler-asks handover record.
        asks_dir = self.state / butler_asks.FOLDER
        asks_dir.mkdir(parents=True, exist_ok=True)
        write_json(
            asks_dir / "ask-1.json",
            {
                "id": "ask-1",
                "topic_id": TOPIC,
                "chat_id": CHAT,
                "job_key": "k-ask-1",
                "target": butler_asks.TARGET_BUTLER,
                "state": "answered",
                "answered_line": "↩ 管家已处理",
                "answered_at": T0 - 10,
                "at": T0 - 20,
            },
        )
        # Ensure directory stamp is settled (> 2s old).
        past = time.time() - 30
        os.utime(asks_dir, (past, past))

        # Collaboration record with helper reply.
        cid = "c1"
        write_json(
            collab_records.path(self.state, cid),
            {
                "id": cid,
                "chat_id": CHAT,
                "state": "done",
                "goal_rev": 1,
                "created_at": T0 - 100,
                "updated_at": T0 - 50,
                "root": {"message_id": "m-root", "job_key": "k-root", "words": "协作"},
                "integrator": {"key": TOPIC, "role": "integrator"},
                "helpers": [{"key": helper, "role": "helper"}],
                "asks": [
                    {
                        "id": "a1",
                        "to": helper,
                        "state": "replied",
                        "text": "请查一下",
                        "reply": {"text": "查好了", "at": T0 - 60, "job_id": "2", "evidence": {"level": "record", "job_id": "2"}},
                    }
                ],
            },
        )

        collector = Collector(self.env, None, lambda *_a: None)
        fake_menu = {"claude:opus": {"display_name": "Opus", "harness": "claude", "model": "opus"}}
        with mock.patch.object(collector, "menu", return_value=fake_menu):
            # First look warms menu_rev, handover_revs and collab_items.
            collector.collect_hot(CHAT, T0 + 10)
            items1 = collector.collab_items()
            self.assertEqual(len(items1), 1)

            rev_args = []
            real_rev = web_sync.rev

            def spy_rev(obj):
                rev_args.append(obj)
                return real_rev(obj)

            with mock.patch.object(web_sync, "rev", side_effect=spy_rev), \
                    mock.patch.object(collab_records, "view", wraps=collab_records.view) as view_spy:
                collector.collect_hot(CHAT, T0 + 11)
                collector.collect_hot(CHAT, T0 + 12)

            # Menu dict must not be re-hashed on subsequent ticks; handover rows must not be re-hashed;
            # collab_records.view must not be called on steady ticks.
            self.assertFalse(any(arg is fake_menu or (isinstance(arg, list) and fake_menu in arg) for arg in rev_args))
            self.assertFalse(any(isinstance(arg, list) and arg and isinstance(arg[0], dict) and arg[0].get("line") == "↩ 管家已处理" for arg in rev_args))
            self.assertEqual(view_spy.call_count, 0)

            # Updating helper's job_seqs invalidates collab_items cache immediately.
            collector.job_seqs[helper] = {"2": 7}
            items2 = collector.collab_items()
            self.assertEqual(items2[0]["data"]["asks"][0]["reply"].get("seq"), 7)

    def test_web_collect_cold_inputs_uses_lightweight_store_stamp_and_readonly(self):
        self._make_cold_topic(TOPIC, num=1)
        collector = Collector(self.env, None, lambda *_a: None)
        collector.look_begins(CHAT, T0 + 10)
        records = sorted(topic_job_records(self.state, TOPIC, chat_id=CHAT, readonly=True), key=app_collect.board_read.job_number)

        q_store = directory_store(self.state / "questions")
        with mock.patch.object(web_sync, "rev", wraps=web_sync.rev) as rev_spy, \
                mock.patch.object(q_store, "query", wraps=q_store.query) as q_spy:
            inp1 = collector.inputs(self.state, CHAT, TOPIC, records)
            inp2 = collector.inputs(self.state, CHAT, TOPIC, records)

        self.assertIsInstance(inp1, tuple)
        self.assertEqual(inp1, inp2)
        self.assertEqual(len({inp1, inp2}), 1)
        self.assertEqual(rev_spy.call_count, 0)
        self.assertEqual(q_spy.call_count, 0)

        # Mutating a job field without changing updated_at still invalidates inputs() via store.touched.
        write_job(self.state, f"k-{TOPIC[:6]}-1", memory_notes=[{"kind": "remembered", "text": "记住"}])
        records2 = sorted(topic_job_records(self.state, TOPIC, chat_id=CHAT, readonly=True), key=app_collect.board_read.job_number)
        inp3 = collector.inputs(self.state, CHAT, TOPIC, records2)
        self.assertNotEqual(inp1, inp3)

        # family_live must pass readonly=True to both jobs and questions queries.
        j_ro, q_ro = [], []
        real_select = app_collect.select_job_records
        real_q = q_store.query
        with mock.patch.object(app_collect, "select_job_records", side_effect=lambda *a, **kw: (j_ro.append(bool(kw.get("readonly"))), real_select(*a, **kw))[1]), \
                mock.patch.object(q_store, "query", side_effect=lambda *a, **kw: (q_ro.append(bool(kw.get("readonly"))), real_q(*a, **kw))[1]):
            collector.family_live(self.state, CHAT, [TOPIC])
        self.assertEqual(j_ro, [True])
        self.assertEqual(q_ro, [True])

    def test_ended_extras_capacity_4096_and_single_item_lru_eviction(self):
        self.assertEqual(app_collect.EXTRA_KEPT, 4096)

        collector = Collector(self.env, None, lambda *_a: None)
        with mock.patch.object(app_collect, "EXTRA_KEPT", 8), \
                mock.patch.object(web_turns, "extras", side_effect=lambda _s, job, _live, **_kw: {"job_id": job["job_id"]}):
            jobs = [
                {"message_id": f"m{i}", "job_id": i, "updated_at": f"2026-12-09T00:00:{i:02d}Z"}
                for i in range(9)
            ]
            for j in jobs[:8]:
                collector.ended_extras(self.state, j)
            self.assertEqual(len(collector.extra), 8)
            # Touch oldest entry (job 0) so job 1 becomes least recently used.
            self.assertEqual(collector.ended_extras(self.state, jobs[0]), {"job_id": 0})
            # Adding 9th entry evicts exactly 1 item (job 1), keeping all other 7 + new = 8.
            collector.ended_extras(self.state, jobs[8])
            self.assertEqual(len(collector.extra), 8)
            kept_ids = {val["job_id"] for val in collector.extra.values()}
            self.assertEqual(kept_ids, {0, 2, 3, 4, 5, 6, 7, 8})
