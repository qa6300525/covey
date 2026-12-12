"""The plugin files the hot paths read, kept in memory (core/plugin_cache.py).

On the network disk one open of registry.json, a plugin's covey-plugin.json or its config took 7.8-43 s, and every model
label, every look of the web page and every topic it built asked for the ACP agents and the 代答 sender again: once two
plugins were installed, the page's quick look, touch and pass were left behind on these reads, and a message sent on the page
reached it 53 s later. What is built from those files is now kept while they stay (a stat at each use, never an open), built
again at the next use once one of them changed, whoever wrote it, and never shared between two data homes.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import access as access_module
from covey.app.access import OWNER_IDENTITY, Access
from covey.app.proxy import owner_send
from covey.app.web import web_plugins
from covey.core import acp_agents, app_manifest, plugin_cache, plugin_inject, plugin_manifest, plugin_store, providers
from covey.core.state import write_json


def manifest(plugin_id, contributes, **extra) -> dict:
    return {
        "manifest_version": 1,
        "id": plugin_id,
        "name": f"测试插件 {plugin_id}",
        "version": "1.0.0",
        "description": "插件文件缓存的测试插件",
        "publisher": "covey-test",
        "homepage": f"https://example.com/plugins/{plugin_id}",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.1.0", "plugin_protocol": 1},
        "contributes": contributes,
        "permissions": {"network_hosts": [], "local_data": False, "connections": [], "write_confirmation": "confirm_always",
                        "risk_level": "low", "summary": ["测试"]},
        **extra,
    }


def acp_manifest(plugin_id="acme-agent", agent="acme") -> dict:
    return manifest(plugin_id, {"acp_agent": {"id": agent, "display": agent.title(), "entry": "bridge.py",
                                              "env_from_config": {"ACME_URL": "endpoint"}, "agent_dirs": [f".{agent}-home"]}},
                    configuration={"type": "object", "properties": {"endpoint": {"type": "string", "default": "http://127.0.0.1:1"}}})


SENDER = manifest("demo-conn", {"connector": {"id": "demo-conn", "capabilities": ["status", "write_actions"],
                                              "connection_provider": "demo-prov", "write_actions": ["proxy_send"]}},
                  runtime={"kind": "python_venv", "entry": ["run.py"], "activation": "on_startup"})


def install(paths, doc, files=(), config=None) -> Path:
    """An installed, enabled plugin as the market leaves it: its version folder, then its registry entry."""
    plugin_store.ensure_layout(paths)
    version_dir = paths.plugin_version_dir(doc["id"], doc["version"])
    version_dir.mkdir(parents=True, exist_ok=True)
    (version_dir / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    for name in files:
        (version_dir / name).write_text("print('ok')\n", encoding="utf-8")
    plugin_store.upsert_installed(paths, doc["id"], {"id": doc["id"], "name": doc["name"], "current_version": doc["version"],
                                                    "enabled": True})
    if config is not None:
        plugin_store.write_config(paths, doc["id"], config)
    return version_dir


def replace_behind(path: Path, change) -> None:
    """Another process's write of a JSON file (the command line, a task runner): a new file renamed over it, no ``changed``."""
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    tmp = path.with_name(path.name + ".other")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8")
    os.replace(tmp, path)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data_home = self.root / "data"
        self.paths = plugin_store.resolve_paths(data_home=self.data_home, state_dir=self.root / "state")
        env = mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.data_home), "COVEY_EXTENSIONS": ""})
        env.start()
        self.addCleanup(env.stop)
        acp_agents.configure(None)
        self.addCleanup(acp_agents.configure, None)
        self.addCleanup(plugin_cache.changed)

    @staticmethod
    def window_passed():
        """As if STAT_REUSE_SECONDS went by since every stat so far, and while inside: each use stats its files again."""
        return mock.patch.object(plugin_cache, "STAT_REUSE_SECONDS", 0)

    def stats_sent(self) -> list:
        """The files sent to the stat threads from now on (core/plugin_cache.py ``_stat_soon``)."""
        sent, real = [], plugin_cache._stat_soon

        def stat_soon(path):
            sent.append(Path(path).name)
            return real(path)

        patch = mock.patch.object(plugin_cache, "_stat_soon", stat_soon)
        patch.start()
        self.addCleanup(patch.stop)
        return sent

    def reads(self) -> list:
        """The names of the plugin files read (pathlib's read_bytes and read_text) from now on."""
        seen, root = [], str(self.root)
        real_bytes, real_text = Path.read_bytes, Path.read_text

        def read_bytes(path):
            if str(path).startswith(root):
                seen.append(Path(path).name)
            return real_bytes(path)

        def read_text(path, *args, **kwargs):
            if str(path).startswith(root):
                seen.append(Path(path).name)
            return real_text(path, *args, **kwargs)

        for name, fake in (("read_bytes", read_bytes), ("read_text", read_text)):
            patch = mock.patch.object(Path, name, fake)
            patch.start()
            self.addCleanup(patch.stop)
        return seen


class KeptWhileTheFilesStay(Base):
    def test_the_agents_the_model_labels_and_the_artifacts_ask_for_are_read_once(self):
        install(self.paths, acp_manifest(), ["bridge.py"], config={"endpoint": "http://127.0.0.1:9"})
        first = acp_agents.plugin_agents(self.paths)
        self.assertEqual(dict(first["acme"].env), {"ACME_URL": "http://127.0.0.1:9"})
        providers.provider_of("acp", "acme/m1")  # The default data home's (COVEY_DATA_HOME): a key of its own.
        acp_agents.agent_dirs()
        seen = self.reads()
        for _ in range(50):  # A model menu of 50 rows (app/launch_models.py available_models), each asking for the agents.
            self.assertEqual(providers.provider_of("acp", "acme/m1").key, "acme")
            self.assertIn(".acme-home", acp_agents.agent_dirs())
            self.assertEqual(acp_agents.plugin_agents(self.paths), first)
        self.assertEqual(seen, [])

    def test_the_proxy_sender_every_topic_asks_for_is_read_once(self):
        state_dir = self.root / "state"
        paths = plugin_store.resolve_paths(data_home=state_dir.parent, state_dir=state_dir)
        install(paths, SENDER, ["run.py"])
        with mock.patch("covey.core.extensions.hook", return_value=None), \
                mock.patch.dict(os.environ, {"COVEY_DATA_HOME": ""}):
            self.assertEqual(app_manifest.find_proxy_plugin(state_dir)[0], "demo-conn")
            seen = self.reads()
            for _ in range(50):  # Every topic a look builds (app/web/web_collect.py later_of).
                self.assertTrue(owner_send.enabled(state_dir))
            self.assertEqual(seen, [])
            plugin_store.set_enabled(paths, "demo-conn", False)
            self.assertIsNone(app_manifest.find_proxy_plugin(state_dir))  # At once after this process's write.
            self.assertFalse(owner_send.enabled(state_dir))

    def test_the_slash_commands_and_app_check_ask_the_same_kept_sender(self):
        """core/app_manifest.py proxy_sender (the slash commands, the app's menu check) asks for the 代答 sender through the
        same kept value: no plugin file read again while they stay, a disable seen at once."""
        state_dir = self.root / "state"
        paths = plugin_store.resolve_paths(data_home=state_dir.parent, state_dir=state_dir)
        install(paths, SENDER, ["run.py"])
        with mock.patch("covey.core.extensions.manifests", return_value=()), \
                mock.patch.dict(os.environ, {"COVEY_DATA_HOME": ""}):
            self.assertTrue(app_manifest.proxy_sender(state_dir))
            seen = self.reads()
            for _ in range(50):
                self.assertTrue(app_manifest.proxy_sender(state_dir))
            self.assertEqual(seen, [])
            plugin_store.set_enabled(paths, "demo-conn", False)
            self.assertFalse(app_manifest.proxy_sender(state_dir))


    def test_a_turns_plugin_entries_are_read_once_and_handed_out_as_copies(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        view = plugin_inject.PluginStaticView(self.paths)
        record, version_dir, found = view.enabled_entries()[0]
        record["enabled"] = False  # A caller's change stays its own.
        seen = self.reads()
        again = view.enabled_entries()
        self.assertEqual(seen, [])
        self.assertTrue(again[0][0]["enabled"])
        self.assertEqual((again[0][1], again[0][2]), (version_dir, found))
        registry = plugin_store.read_registry(self.paths)
        registry["acme-agent"]["enabled"] = False
        self.assertTrue(plugin_store.read_registry(self.paths)["acme-agent"]["enabled"])


class PluginPathsKept(Base):
    def test_a_state_folders_paths_are_resolved_once_and_never_shared(self):
        """Every topic a web page look builds asks for its state folder's plugin paths: resolved the first time only, while
        another state folder or COVEY_DATA_HOME setting (a test's temporary ones) is resolved on its own."""
        one, two = self.root / "one" / "state", self.root / "two" / "state"
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": ""}):
            first = app_manifest.plugin_paths_for(one)
            resolved = []
            real_resolve = Path.resolve

            def resolve(path, *args, **kwargs):
                resolved.append(str(path))
                return real_resolve(path, *args, **kwargs)

            with mock.patch.object(Path, "resolve", resolve):
                for _ in range(50):
                    self.assertEqual(app_manifest.plugin_paths_for(one), first)
                    self.assertEqual(app_manifest.plugin_paths_for(str(one)), first)
            self.assertEqual(resolved, [])
            self.assertEqual((first.data_home, first.state_dir), (self.root / "one", one))
            other = app_manifest.plugin_paths_for(two)
            self.assertEqual((other.data_home, other.state_dir), (self.root / "two", two))
        own = self.root / "own-home"
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(own)}):
            self.assertEqual(app_manifest.plugin_paths_for(one).data_home, own)
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": ""}):
            self.assertEqual(app_manifest.plugin_paths_for(one).data_home, self.root / "one")
            for folder in (self.root / "one", self.root / "two"):  # A relative state folder follows the working directory.
                with mock.patch.object(os, "getcwd", return_value=str(folder)):
                    self.assertEqual(app_manifest.plugin_paths_for("state").state_dir, folder / "state")


class BuiltAgainWhenAFileChanges(Base):
    def test_this_processs_writes_are_seen_at_once(self):
        install(self.paths, acp_manifest(), ["bridge.py"], config={"endpoint": "http://127.0.0.1:9"})
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))
        seen = self.reads()
        acp_agents.plugin_agents(self.paths)
        self.assertEqual(seen, [])
        plugin_store.write_config(self.paths, "acme-agent", {"endpoint": "http://127.0.0.1:7"})
        self.assertEqual(dict(acp_agents.plugin_agents(self.paths)["acme"].env), {"ACME_URL": "http://127.0.0.1:7"})
        plugin_store.set_enabled(self.paths, "acme-agent", False)
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        plugin_store.set_enabled(self.paths, "acme-agent", True)
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))
        plugin_store.delete_config(self.paths, "acme-agent")
        self.assertEqual(dict(acp_agents.plugin_agents(self.paths)["acme"].env), {"ACME_URL": "http://127.0.0.1:1"})
        plugin_store.remove_installed(self.paths, "acme-agent")
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        self.assertNotIn(".acme-home", acp_agents.agent_dirs(self.paths))

    def test_another_processs_write_is_seen_at_the_first_use_past_the_reuse_window(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))
        # The command line turns it off: this process stats registry.json itself (the plugin supervisor's tick, the settings
        # page's sources) and asks for the agents at once. Not a value from before the write, with the new stamp kept beside it.
        before = plugin_cache.stamp_of(self.paths.registry_file)
        replace_behind(self.paths.registry_file, lambda data: data["plugins"]["acme-agent"].update(enabled=False))
        self.assertNotEqual(plugin_cache.stamp_of(self.paths.registry_file), before)
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        self.assertIn(".acme-home", acp_agents.agent_dirs(self.paths))  # Installed, on or off: its folder is still an agent's.
        # Nobody here stats it: the uses within STAT_REUSE_SECONDS of the last stat hand out what is kept, the first one
        # past it sees the write.
        replace_behind(self.paths.registry_file, lambda data: data["plugins"]["acme-agent"].update(enabled=True))
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        with self.window_passed():
            self.assertEqual(acp_agents.plugin_agents(self.paths)["acme"].title, "Acme")
        # A manifest edited by hand, a config another process saved: their stamps too.
        version_dir = self.paths.plugin_version_dir("acme-agent", "1.0.0")
        replace_behind(version_dir / plugin_manifest.MANIFEST_FILENAME,
                       lambda data: data["contributes"]["acp_agent"].update(display="Acme Two"))
        self.assertEqual(acp_agents.plugin_agents(self.paths)["acme"].title, "Acme")
        with self.window_passed():
            self.assertEqual(acp_agents.plugin_agents(self.paths)["acme"].title, "Acme Two")
        plugin_store.write_config(self.paths, "acme-agent", {"endpoint": "http://127.0.0.1:9"})
        self.assertEqual(dict(acp_agents.plugin_agents(self.paths)["acme"].env), {"ACME_URL": "http://127.0.0.1:9"})
        replace_behind(self.paths.plugin_config_file("acme-agent"), lambda data: data.update(endpoint="http://127.0.0.1:5"))
        with self.window_passed():
            self.assertEqual(dict(acp_agents.plugin_agents(self.paths)["acme"].env), {"ACME_URL": "http://127.0.0.1:5"})

    def test_a_failed_manifest_read_is_not_kept(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        real = Path.read_bytes

        def refused(path):
            if path.name == plugin_manifest.MANIFEST_FILENAME:
                raise OSError(5, "Input/output error")
            return real(path)

        with mock.patch.object(Path, "read_bytes", refused), self.assertLogs("covey.core.acp_agents", "WARNING"):
            self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))  # The file did not change; read again all the same.

    def test_a_failed_registry_read_is_not_kept(self):
        """registry.json is stat'ed (``present``) before it is read: the failed read's UNREAD wins over that stamp, so the empty
        list a passing disk error gave is not kept until the registry next changes."""
        install(self.paths, acp_manifest(), ["bridge.py"])
        real = Path.read_bytes

        def refused(path):
            if path.name == "registry.json":
                raise OSError(5, "Input/output error")
            return real(path)

        with mock.patch.object(Path, "read_bytes", refused):
            self.assertEqual(acp_agents.plugin_agents(self.paths), {})
            self.assertEqual(acp_agents.agent_dirs(self.paths), set())
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))
        self.assertIn(".acme-home", acp_agents.agent_dirs(self.paths))
        self.assertTrue(plugin_store.read_registry(self.paths)["acme-agent"]["enabled"])


class AStuckStatDoesNotHoldTheCaller(Base):
    """A stat of a plugin file can hang as long as an open when the network disk stalls (2-10 s). The use goes on with what
    is kept after STAT_WAIT_SECONDS, does not wait again while that stat is stuck, and sees a change once it comes back."""

    def test_what_is_kept_is_handed_out_while_the_stat_is_stuck_and_the_change_is_seen_after_it(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))
        self.enterContext(self.window_passed())  # Each use stats its files (AStatIsReusedForASecond for within the window).
        registry, real, stalled = str(self.paths.registry_file), plugin_cache.stamp_of, threading.Event()

        def stuck(path):
            if str(path) == registry and not stalled.is_set():
                stalled.wait(10)
            return real(path)

        with mock.patch.object(plugin_cache, "stamp_of", stuck), \
                self.assertLogs("covey.core.plugin_cache", "WARNING") as logged:
            started = time.monotonic()
            self.assertIn("acme", acp_agents.plugin_agents(self.paths))
            self.assertLess(time.monotonic() - started, plugin_cache.STAT_WAIT_SECONDS + 0.5)
            started = time.monotonic()
            for _ in range(20):
                self.assertIn("acme", acp_agents.plugin_agents(self.paths))
                self.assertTrue(plugin_cache.present(self.paths.registry_file))  # Its last stat said it is there.
            self.assertLess(time.monotonic() - started, 0.5, "a stat already stuck is not waited for again")
            # The command line turns it off while the disk is stuck: the value kept still goes out.
            replace_behind(self.paths.registry_file, lambda data: data["plugins"]["acme-agent"].update(enabled=False))
            self.assertIn("acme", acp_agents.plugin_agents(self.paths))
            stalled.set()
        self.assertEqual(len(logged.output), 1, "logged once a stall")
        self.assertIn("registry.json", logged.output[0])
        deadline = time.monotonic() + 5
        while acp_agents.plugin_agents(self.paths) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(acp_agents.plugin_agents(self.paths), {}, "the stat came back: the change is seen")

    def test_a_value_from_a_failed_read_waits_for_its_stat_as_before(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        real_read = Path.read_bytes

        def refused(path):
            if path.name == "registry.json":
                raise OSError(5, "Input/output error")
            return real_read(path)

        with mock.patch.object(Path, "read_bytes", refused):
            self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        real, stalled = plugin_cache.stamp_of, threading.Event()
        threading.Timer(0.6, stalled.set).start()

        def stuck(path):
            if str(path).endswith("registry.json"):
                stalled.wait(5)
            return real(path)

        with mock.patch.object(plugin_cache, "stamp_of", stuck):
            self.assertIn("acme", acp_agents.plugin_agents(self.paths), "the empty list a failed read gave is not handed out")


class AStatIsReusedForASecond(Base):
    """One model menu (app/launch_models.py available_models) asked for the same plugin files hundreds of times, each ask
    sending them to the stat threads and waiting for them; on a busy Bridge each round trip waited for the GIL again
    (2026-12-12: 15,113 stats and 0.6-1.8 s for a menu of 73 entries). A use takes a stamp from a stat started less than
    STAT_REUSE_SECONDS ago instead, never one from before this process's last write of a plugin file."""

    def test_uses_within_a_second_send_no_stat_and_this_processs_write_is_seen_at_once(self):
        install(self.paths, acp_manifest(), ["bridge.py"], config={"endpoint": "http://127.0.0.1:9"})
        first = acp_agents.plugin_agents(self.paths)  # Built: its files stat'ed just now.
        sent = self.stats_sent()
        for _ in range(200):
            self.assertEqual(acp_agents.plugin_agents(self.paths), first)
            self.assertEqual(providers.provider_of("acp", "acme/m1").key, "acme")
        self.assertEqual(sent, [], "files stat'ed less than STAT_REUSE_SECONDS ago are not stat'ed again")
        # This process's write: seen at the very next use, within the window (``changed``).
        plugin_store.write_config(self.paths, "acme-agent", {"endpoint": "http://127.0.0.1:7"})
        self.assertEqual(dict(acp_agents.plugin_agents(self.paths)["acme"].env), {"ACME_URL": "http://127.0.0.1:7"})
        plugin_store.set_enabled(self.paths, "acme-agent", False)
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        self.assertEqual(sent, [])
        with self.window_passed():  # Past the window the next use stats them again.
            self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        self.assertIn("registry.json", sent)

    def test_no_stat_from_before_a_write_of_this_process_is_taken_after_it(self):
        registry = self.paths.registry_file
        install(self.paths, acp_manifest(), ["bridge.py"])
        plugin_cache.stamp_of(registry)
        sent = self.stats_sent()
        self.assertEqual(plugin_cache.stamps_now([registry], plugin_cache.STAT_REUSE_SECONDS),
                         [plugin_cache.stamp_of(registry)])
        self.assertEqual(sent, [])
        plugin_cache.changed()
        plugin_cache.stamps_now([registry], plugin_cache.STAT_REUSE_SECONDS)
        self.assertEqual(sent, ["registry.json"])
        plugin_cache.stamps_now([registry])  # Asked without ``reuse`` (app/access.py saved): stat'ed each time.
        self.assertEqual(sent, ["registry.json", "registry.json"])

    def test_a_stuck_stat_past_the_window_still_hands_out_what_is_kept(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))
        released = threading.Event()
        self.addCleanup(released.set)
        sent = self.stats_sent()
        with stuck_at(self.paths.registry_file, released), self.assertLogs("covey.core.plugin_cache", "WARNING") as logged:
            for _ in range(20):  # Within the window: nothing is stat'ed, so nothing waits on the stuck disk.
                self.assertIn("acme", acp_agents.plugin_agents(self.paths))
            self.assertEqual(sent, [])
            with self.window_passed():
                started = time.monotonic()
                self.assertIn("acme", acp_agents.plugin_agents(self.paths))  # Past it: the stat sticks, the value kept goes on.
                self.assertLess(time.monotonic() - started, plugin_cache.STAT_WAIT_SECONDS + 0.5)
            released.set()
        self.assertEqual(len(logged.output), 1)
        self.assertIn("registry.json", logged.output[0])

    def test_a_tally_counts_a_threads_uses_their_stats_and_the_stats_reused(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        acp_agents.plugin_agents(self.paths)
        with plugin_cache.tallied() as outer:
            with self.window_passed():
                acp_agents.plugin_agents(self.paths)  # Its files stat'ed again,
            with plugin_cache.tallied() as inner:
                acp_agents.plugin_agents(self.paths)  # then reused.
        self.assertEqual((inner.uses, inner.stats), (1, 0))
        self.assertGreater(inner.reused, 0)
        self.assertEqual((outer.uses, outer.stats, outer.reused), (2, inner.reused, inner.reused))
        acp_agents.plugin_agents(self.paths)
        self.assertEqual(outer.uses, 2, "counted inside ``tallied`` only")


class ConnectionsKept(Base):
    """credentials/connections.json: read by the page's plugin list, a plugin's start, the 代答 sender and the inbox's catalog,
    and the plugin file most often caught in a slow open on the network disk. Kept like registry.json."""

    def test_read_once_handed_out_as_copies_written_through_and_another_processs_write_seen(self):
        plugin_store.bump_auth_epoch(self.paths, "demo_prov:default", "demo-conn", provider="demo_prov")
        self.assertEqual(plugin_store.get_connection(self.paths, "demo_prov:default")["auth_epoch"], 1)
        seen = self.reads()
        for _ in range(20):
            self.assertIn("demo_prov:default", plugin_store.read_connections(self.paths))
            self.assertEqual(len(plugin_store.connections_for_plugin(self.paths, "demo-conn")[0]), 1)
        self.assertEqual(seen, [])
        handed = plugin_store.get_connection(self.paths, "demo_prov:default")
        handed["shared_with"].append("other-plugin")
        plugin_store.read_connections(self.paths)["demo_prov:default"]["auth_state"] = "expired"
        self.assertEqual(plugin_store.get_connection(self.paths, "demo_prov:default")["shared_with"], [])
        self.assertEqual(plugin_store.get_connection(self.paths, "demo_prov:default")["auth_state"], "signed_in")
        # This process's writes: seen at once.
        plugin_store.set_connection_auth_state(self.paths, "demo_prov:default", "expired")
        self.assertEqual(plugin_store.get_connection(self.paths, "demo_prov:default")["auth_state"], "expired")
        plugin_store.share_connection(self.paths, "demo_prov:default", "other-plugin")
        self.assertEqual(plugin_store.connections_for_plugin(self.paths, "other-plugin")[1][0]["id"], "demo_prov:default")
        plugin_store.remove_connection(self.paths, "demo_prov:default")
        self.assertIsNone(plugin_store.get_connection(self.paths, "demo_prov:default"))
        # Another process's write (the command line's login): seen at the next use.
        plugin_store.bump_auth_epoch(self.paths, "demo_prov:default", "demo-conn", provider="demo_prov")
        replace_behind(self.paths.connections_file,
                       lambda data: data["connections"]["demo_prov:default"].update(auth_epoch=7, display_name="张三"))
        self.assertEqual(plugin_store.get_connection(self.paths, "demo_prov:default")["auth_epoch"], 7)


class SharedSafely(Base):
    def test_two_data_homes_never_share_what_is_kept(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        other = plugin_store.resolve_paths(data_home=self.root / "other", state_dir=self.root / "other-state")
        install(other, acp_manifest("beta-agent", "beta"), ["bridge.py"])
        for _ in range(2):  # Built, then kept: each its own.
            self.assertEqual(set(acp_agents.plugin_agents(self.paths)), {"acme"})
            self.assertEqual(set(acp_agents.plugin_agents(other)), {"beta"})
            self.assertIn(".acme-home", acp_agents.agent_dirs(self.paths))
            self.assertNotIn(".acme-home", acp_agents.agent_dirs(other))
        seen = self.reads()
        acp_agents.plugin_agents(self.paths)
        acp_agents.plugin_agents(other)
        self.assertEqual(seen, [])

    def test_a_value_built_from_before_a_write_is_never_handed_out_after_it(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        plugin_cache.changed()
        read, go, real, got = threading.Event(), threading.Event(), plugin_store.installed_manifest, []

        def slow(version_dir):
            found = real(version_dir)  # The registry said enabled.
            if threading.current_thread() is not threading.main_thread():
                read.set()
                go.wait(10)
            return found

        with mock.patch.object(plugin_store, "installed_manifest", slow):
            thread = threading.Thread(target=lambda: got.append(acp_agents.plugin_agents(self.paths)), daemon=True)
            thread.start()
            self.assertTrue(read.wait(5))
            plugin_store.set_enabled(self.paths, "acme-agent", False)  # Written while that build was under way.
            go.set()
            thread.join(5)
        self.assertIn("acme", got[0])  # The build's own caller gets what it read,
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})  # the next one what is there now.

    def test_threads_asking_while_the_plugin_is_switched_end_with_what_is_there(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        errors, stop = [], threading.Event()

        def ask():
            while not stop.is_set():
                try:
                    acp_agents.plugin_agents(self.paths)
                    acp_agents.agent_dirs(self.paths)
                except Exception as exc:  # noqa: BLE001 - collected for the assertion
                    errors.append(exc)

        threads = [threading.Thread(target=ask, daemon=True) for _ in range(6)]
        for thread in threads:
            thread.start()
        for enabled in (False, True, False, True, False):
            plugin_store.set_enabled(self.paths, "acme-agent", enabled)
        stop.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})


def stuck_at(path, released: threading.Event):
    """``plugin_cache.stamp_of`` with the stat of ``path`` held until ``released`` (the network disk stalled on it)."""
    real, target = plugin_cache.stamp_of, str(path)

    def stamp_of(asked):
        if str(asked) == target:
            released.wait(10)
        return real(asked)
    return mock.patch.object(plugin_cache, "stamp_of", stamp_of)


class WorkbenchEntryKept(Base):
    """Every plugin operation of the web page's chat finds its entry in the plugin's manifest (app/web/web_plugins.py
    ``_resolve_workbench_entry``). It is the one core/plugin_cache.py keeps, not a check and stat of the folder on the
    operation's own thread at each call."""

    def test_the_entry_comes_from_what_is_kept_while_the_manifests_stat_is_stuck(self):
        doc = manifest("demo-im", {"workbench": [{"id": "messages", "title": "消息", "short_title": "消息",
                                                  "icon": "message-square", "template": "im_chat",
                                                  "capabilities": {"send_text": True}}]},
                       runtime={"kind": "python_venv", "entry": ["run.py"], "activation": "on_call"})
        version_dir = install(self.paths, doc, ["run.py"])
        mgr, released = SimpleNamespace(paths=self.paths), threading.Event()
        self.addCleanup(released.set)

        def resolve():
            return web_plugins.WebPlugins._resolve_workbench_entry(None, mgr, "demo-im", template="im_chat")[1].id

        with mock.patch.object(plugin_manifest, "load_manifest", side_effect=AssertionError("read on the operation's thread")):
            self.assertEqual(resolve(), "messages")
            self.enterContext(self.window_passed())  # Each use stats its files.
            with stuck_at(version_dir / plugin_manifest.MANIFEST_FILENAME, released), \
                    self.assertLogs("covey.core.plugin_cache", "WARNING") as logged:
                started = time.monotonic()
                self.assertEqual(resolve(), "messages")
                self.assertLess(time.monotonic() - started, plugin_cache.STAT_WAIT_SECONDS + 0.5)
                started = time.monotonic()
                for _ in range(20):
                    self.assertEqual(resolve(), "messages")
                self.assertLess(time.monotonic() - started, 0.5, "a stat already stuck is not waited for again")
                released.set()
            self.assertEqual(len(logged.output), 1)
            self.assertIn(plugin_manifest.MANIFEST_FILENAME, logged.output[0])
            (version_dir / plugin_manifest.MANIFEST_FILENAME).unlink()
            deadline, raised = time.monotonic() + 5, None
            while raised is None and time.monotonic() < deadline:  # Once the stat that was stuck has come back.
                try:
                    resolve()
                except plugin_manifest.ManifestError as exc:
                    raised = exc
                time.sleep(0.02)
            self.assertIn("读取清单失败", str(raised), "a version folder without its manifest: the error load_manifest gave")


class OwnerFilesDoNotWaitForAStuckStat(Base):
    """app/access.py ``saved``: every operation of the web page (app/web/web_ops.py ``Ops.run``) and every message asks for
    the owner's identity files first. Once read, a stat stuck on the network disk is not waited for past STAT_WAIT_SECONDS,
    and the file as read last goes on; nothing else is ever handed out: not before the first read, nor after a read that
    failed. An account taken out of the file is seen once the stat answers."""

    def setUp(self):
        super().setUp()
        self.logged: list[str] = []
        self.state = self.root / "state"
        self.state.mkdir(parents=True, exist_ok=True)
        self.released = threading.Event()
        self.addCleanup(self.released.set)

    def access(self) -> Access:
        runtime = SimpleNamespace(state_dir=self.state, owner_open_id="ou_owner", feishu_enabled=True, channels=None,
                                  log=self.logged.append)
        return Access(runtime)

    def identity(self, *actors) -> None:
        """owner-identity.json as the command line writes it: a new file renamed over the old one."""
        write_json(self.state / OWNER_IDENTITY, {"owner_id": "ou_owner", "primary_space": "oc_owner_dm",
                                                 "channel_actors": {"feishu": ["ou_owner", *actors]}})

    def test_the_file_as_read_last_goes_on_while_its_stat_is_stuck_and_an_account_taken_out_is_seen_after(self):
        self.identity("ou_second")
        access = self.access()
        self.assertTrue(access.is_owner("ou_second"))
        with stuck_at(self.state / OWNER_IDENTITY, self.released), \
                self.assertLogs("covey.core.plugin_cache", "WARNING") as logged:
            started = time.monotonic()
            self.assertTrue(access.is_owner("ou_second"))
            self.assertLess(time.monotonic() - started, plugin_cache.STAT_WAIT_SECONDS + 0.5)
            started = time.monotonic()
            for _ in range(20):
                self.assertTrue(access.is_owner("ou_second"))
                self.assertEqual(access.owner_space(), "oc_owner_dm")
            self.assertLess(time.monotonic() - started, 0.5, "a stat already stuck is not waited for again")
            self.identity()  # The account is taken out while the disk is stuck.
            self.released.set()
        self.assertEqual(len(logged.output), 1, "logged once a stall")
        self.assertIn(OWNER_IDENTITY, logged.output[0])
        deadline = time.monotonic() + 5
        while access.is_owner("ou_second") and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(access.is_owner("ou_second"), "the stat came back: the account taken out is seen")
        self.assertEqual(access.owner_space(), "oc_owner_dm")

    def test_the_first_ask_waits_for_the_stat_and_the_file(self):
        self.identity("ou_second")
        access = self.access()
        threading.Timer(0.6, self.released.set).start()
        with stuck_at(self.state / OWNER_IDENTITY, self.released):
            started = time.monotonic()
            self.assertTrue(access.is_owner("ou_second"))
            self.assertGreaterEqual(time.monotonic() - started, 0.5, "nothing is guessed before the file is read")
        self.assertEqual(access.owner_space(), "oc_owner_dm")

    def test_a_read_that_failed_is_answered_empty_once_never_kept_and_the_next_ask_waits_for_the_file(self):
        self.identity("ou_second")
        access = self.access()
        self.assertTrue(access.is_owner("ou_second"))
        self.identity()  # Taken out, and the disk then fails its reads.
        real = access_module.read_json

        def refused(path, *args, **kwargs):
            if Path(path).name == OWNER_IDENTITY:
                raise OSError(5, "Input/output error")
            return real(path, *args, **kwargs)

        with mock.patch.object(access_module, "read_json", refused):
            for _ in range(3):
                self.assertFalse(access.is_owner("ou_second"))
                self.assertEqual(access.owner_space(), "", "an unread identity names no space of the owner")
        self.assertEqual([line for line in self.logged if "unreadable" in line],
                         [f"{OWNER_IDENTITY} unreadable (OSError): taken as empty, read again at the next ask"])
        # The disk answers its reads again but holds the next stat: the file that still named the account is not handed out.
        threading.Timer(0.6, self.released.set).start()
        with stuck_at(self.state / OWNER_IDENTITY, self.released):
            started = time.monotonic()
            self.assertFalse(access.is_owner("ou_second"))
            self.assertGreaterEqual(time.monotonic() - started, 0.5)
        self.assertEqual(access.owner_space(), "oc_owner_dm")


if __name__ == "__main__":
    unittest.main()
