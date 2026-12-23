"""Standalone ``ark/`` provider across Codex and Claude Code: config, isolation, relay and health scope."""
from __future__ import annotations

import dataclasses
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from support.fake_backends import FakeRpc, RUN, codex_server, finished
from covey.app import availability, model_probe
from covey.app.launch_models import available_models, refresh_catalog
from covey.app.unified import UnifiedBridgeApp
from covey.backends.claude import argv as claude_argv, gateway as claude_gateway, hooks as claude_hooks, redaction
from covey.backends.claude.bridge import DEFAULT_MODEL as CLAUDE_DEFAULT
from covey.backends.codex import bridge as codex_bridge
from covey.backends.gateway import connection
from covey.core import ark, gateways, http_upstream, model_health
from covey.core.harness import CONSULT, LEAD, PROXY, READ, RunInputs, RunRequest, TOOL_LIMIT, TOOL_NOTES
from covey.core.model_names import vendor_of
from covey.core.providers import RETIRED_PREFIXES, provider_of, retired_provider
from covey.core.serving import serve_thread
from covey.service import manager


ARK_KEY = "sk-ark-local-unit-key"
HOST_CLAUDE_KEY = "sk-host-claude-secret-never-leak"


class _BytesResponse(io.BytesIO):
    def __init__(self, data: bytes, status: int = 200):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _ark_models_rows():
    return [
        {"id": "doubao-seed-2.1-pro", "display_name": "Doubao Seed 2.1 Pro",
         "supported_reasoning_levels": ["low", "medium", "high"], "default_reasoning_level": "medium"},
        {"id": "ark-code-latest", "display_name": "Ark Code Latest"},
        {"id": "auto"},
    ]


class _ArkBaseTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.state.mkdir(parents=True, exist_ok=True)
        clean = {
            k: v for k, v in os.environ.items()
            if not k.startswith(("COVEY_ARK_", "ARK_", "ACME_", "XDG_CONFIG_HOME", "HTTP_PROXY", "http_proxy"))
        }
        patcher = mock.patch.dict(os.environ, {**clean, "HOME": str(self.root)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        gateways.configure(None)
        self.addCleanup(gateways.configure, None)

    def enable_ark_env(self, **extra):
        env = {"COVEY_ARK_ENABLED": "1", "ARK_API_KEY": ARK_KEY, **extra}
        patcher = mock.patch.dict(os.environ, env, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        gateways.forget()

    def make_app(self, harnesses_cfg: dict | None = None):
        cfg_args = []
        if harnesses_cfg is not None:
            cfg_path = self.root / "harnesses.json"
            cfg_path.write_text(json.dumps(harnesses_cfg), encoding="utf-8")
            cfg_args = ["--harness-config", str(cfg_path)]
        app = UnifiedBridgeApp(script_path=Path(__file__).resolve().parents[1] / "bin/covey_bridge.py")
        ctx = app.build_context(app.build_parser().parse_args(
            ["--workdir", str(self.root), "--state-dir", str(self.state), "--profile", "unit", *cfg_args]
        ))
        return app, ctx


class ArkConfigAndCompatTests(_ArkBaseTestCase):
    def test_disabled_by_default_and_preserves_existing_defaults(self):
        self.assertFalse(ark.enabled())
        self.assertIsNone(gateways.named("ark"))
        self.assertEqual(codex_bridge.DEFAULT_MODEL, "gpt-6-astra")
        self.assertEqual(CLAUDE_DEFAULT, "claude-fable-5")
        self.assertIn("doubao/", RETIRED_PREFIXES)
        self.assertEqual(retired_provider("doubao/seed-2.1"), "豆包")
        self.assertEqual(retired_provider("ark/doubao-seed-2.1-pro"), "")

    def test_legacy_harnesses_json_gateway_defaults_exclude_claude(self):
        app, _ctx = self.make_app({
            "gateways": {
                "legacygw": {
                    "display": "LegacyGW",
                    "prefix": "legacy/",
                    "base_url": "https://legacy.example.com",
                    "key_env": "LEGACY_API_KEY",
                }
            }
        })
        gw = gateways.named("legacygw")
        self.assertIsNotNone(gw)
        self.assertEqual(gw.harnesses, ("codex", "pi", "dsh"))
        self.assertIsNone(gateways.for_model("claude", "legacy/gpt-6"))
        self.assertIs(gateways.for_model("codex", "legacy/gpt-6"), gw)
        self.assertEqual(app.harnesses["codex"].context.model, codex_bridge.DEFAULT_MODEL)
        self.assertEqual(app.harnesses["claude"].context.model, CLAUDE_DEFAULT)

    def test_env_enabled_ark_registers_both_codex_and_claude_providers(self):
        self.enable_ark_env()
        gw = gateways.named("ark")
        self.assertIsNotNone(gw)
        self.assertEqual(gw.prefix, "ark/")
        self.assertEqual(gw.harnesses, ("codex", "claude"))
        self.assertEqual(provider_of("codex", "ark/doubao-seed-2.1-pro").key, "ark")
        self.assertEqual(provider_of("claude", "ark/doubao-seed-2.1-pro").key, "ark")
        self.assertEqual(provider_of("codex", "gpt-6-astra").key, "openai")
        self.assertEqual(provider_of("claude", "claude-fable-5").key, "anthropic")
        self.assertEqual(vendor_of("claude", "ark/ark-code-latest"), "doubao")
        self.assertEqual(vendor_of("codex", "ark/gpt-6.2-sol"), "openai")
        # All COVEY_ARK_* config switches must pass service manager persistence whitelist (no secrets).
        for var in (
            ark.ENABLED_ENV, ark.BASE_URL_ENV, ark.DISPLAY_ENV,
            ark.HARNESSES_ENV, ark.MODELS_ENV, ark.WIRE_API_ENV, ark.CLAUDE_AUTH_ENV,
        ):
            self.assertTrue(manager.persistable(var), var)
        self.assertFalse(manager.persistable(ark.DEFAULT_KEY_ENV))

    def test_harnesses_json_ark_takes_precedence_over_env_switch(self):
        self.enable_ark_env(COVEY_ARK_DISPLAY="EnvArk")
        self.make_app({
            "gateways": {
                "ark": {
                    "display": "ConfigArk",
                    "prefix": "ark/",
                    "base_url": "http://127.0.0.1:19999",
                    "key_env": "ARK_API_KEY",
                    "harnesses": ["codex", "claude"],
                    "default_protocol": "both",
                    "codex_wire_api": "chat",
                    "claude_auth_env": "ANTHROPIC_API_KEY",
                    "models": ["doubao-seed-2.1-pro"],
                }
            }
        })
        gw = gateways.named("ark")
        self.assertEqual(gw.display, "ConfigArk")
        self.assertEqual(gw.url(), "http://127.0.0.1:19999")
        self.assertEqual(gw.codex_wire_api, "chat")
        self.assertEqual(gw.claude_auth_env, "ANTHROPIC_API_KEY")
        self.assertEqual([m.id for m in gw.models], ["doubao-seed-2.1-pro"])


class ArkCatalogAndCodexTests(_ArkBaseTestCase):
    def _mock_native_catalogs(self):
        codex_official = {
            "gpt-6-astra": {
                "slug": "gpt-6-astra",
                "display_name": "GPT-6-Astra",
                "visibility": "list",
                "supported_reasoning_levels": [{"effort": e} for e in ("low", "medium", "high", "xhigh", "max", "ultra")],
            }
        }
        claude_native = {
            "claude-fable-5": {
                "slug": "claude-fable-5",
                "display_name": "Claude Fable 5",
                "description": "",
                "visibility": "list",
                "supported_reasoning_levels": [{"effort": e} for e in ("low", "medium", "high", "xhigh")],
                "default_reasoning_level": "",
            },
            "router/claude-opus-5": {
                "slug": "router/claude-opus-5",
                "display_name": "Opus 5 · Router",
                "description": "",
                "visibility": "list",
                "supported_reasoning_levels": [{"effort": e} for e in ("low", "high")],
                "default_reasoning_level": "",
            },
        }
        p1 = mock.patch("covey.core.model_settings.model_catalog", return_value=codex_official)
        p2 = mock.patch("covey.backends.claude.bridge.model_catalog", return_value=claude_native)
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

    def test_launch_catalog_lists_ark_beside_native_models_on_both_harnesses(self):
        self.enable_ark_env()
        self._mock_native_catalogs()
        app, ctx = self.make_app()
        body = json.dumps({"data": _ark_models_rows()}).encode("utf-8")
        with mock.patch("covey.backends.gateway.connection.NO_REDIRECT.open",
                        side_effect=lambda *a, **kw: _BytesResponse(body)):
            refresh_catalog(app.apps["codex"], app.harnesses["codex"].context)
            refresh_catalog(app.apps["claude"], app.harnesses["claude"].context)
        choices = available_models(app.topics, ctx)
        # Native models preserved untouched.
        self.assertIn("codex:gpt-6-astra", choices)
        self.assertIn("claude:claude-fable-5", choices)
        self.assertIn("claude:router/claude-opus-5", choices)
        # Ark models added on both harnesses without duplicate display suffix, router alias 'auto' dropped.
        self.assertEqual(choices["codex:ark/doubao-seed-2.1-pro"]["label"], "Codex · Ark Plan · Doubao Seed 2.1 Pro")
        self.assertEqual(choices["codex:ark/doubao-seed-2.1-pro"]["provider"], "ark")
        self.assertEqual(choices["claude:ark/doubao-seed-2.1-pro"]["label"], "Claude Code · Ark Plan · Doubao Seed 2.1 Pro")
        self.assertEqual(choices["claude:ark/doubao-seed-2.1-pro"]["provider"], "ark")
        self.assertEqual(choices["claude:ark/ark-code-latest"]["label"], "Claude Code · Ark Plan · Ark Code Latest")
        self.assertNotIn("codex:ark/auto", choices)
        self.assertNotIn("claude:ark/auto", choices)

    def test_unreachable_or_unkeyed_ark_never_hides_native_models_and_static_fallback_works(self):
        self.enable_ark_env(COVEY_ARK_MODELS="doubao-seed-2.1-pro,ark-code-latest")
        self._mock_native_catalogs()
        app, _ctx = self.make_app()
        # With key configured + static models, /v1/models failure falls back to static models cleanly.
        with mock.patch("covey.backends.gateway.connection.NO_REDIRECT.open", side_effect=OSError):
            codex_cat = app.apps["codex"].backend.refresh_model_catalog(app.harnesses["codex"].context)
            claude_cat = app.apps["claude"].backend.refresh_model_catalog(app.harnesses["claude"].context)
        self.assertIn("ark/doubao-seed-2.1-pro", codex_cat)
        self.assertIn("ark/ark-code-latest", claude_cat)
        # Without key, static fallback is NOT exposed and native models stay intact.
        del os.environ["ARK_API_KEY"]
        codex_cat2 = app.apps["codex"].backend.refresh_model_catalog(app.harnesses["codex"].context)
        claude_cat2 = app.apps["claude"].backend.refresh_model_catalog(app.harnesses["claude"].context)
        self.assertEqual(set(codex_cat2), {"gpt-6-astra"})
        self.assertEqual(set(claude_cat2), {"claude-fable-5", "router/claude-opus-5"})

    def test_codex_ark_per_turn_binding_isolates_host_config_and_respects_restricted_modes(self):
        self.enable_ark_env(COVEY_ARK_MODELS="ark-code-latest", COVEY_ARK_WIRE_API="chat")
        self._mock_native_catalogs()
        # Host CODEX_HOME has its own config.toml and an external MCP server that must never leak into CONSULT.
        codex_home = self.root / ".codex"
        codex_home.mkdir(parents=True)
        host_toml = (
            'model = "gpt-6-astra"\n'
            'model_provider = "magpie"\n'
            '[model_providers.magpie]\nbase_url = "https://magpie.invalid"\n'
            '[mcp_servers.host_secret_mcp]\ncommand = "echo"\n'
        )
        (codex_home / "config.toml").write_text(host_toml, encoding="utf-8")
        app, _ctx = self.make_app()

        for limit in (None, CONSULT, READ, LEAD, PROXY):
            with self.subTest(limit=limit):
                opts = dict(app.harnesses["codex"].context.options)
                if limit is not None:
                    opts[TOOL_LIMIT] = limit
                ctx = dataclasses.replace(
                    app.harnesses["codex"].context,
                    model="ark/ark-code-latest",
                    effort="max",
                    options=opts,
                )
                rpc = FakeRpc([finished()])
                with codex_server(rpc) as server:
                    result = app.apps["codex"].backend.run(
                        RunRequest(ctx, "probe", session_id=None, inputs=RunInputs(threading.Event(), run_id=RUN))
                    )
                self.assertFalse(result.is_error, result.text)
                argv, _cwd, env = server.call_args.args
                params = dict(rpc.requests)["thread/start"]
                self.assertEqual((params["model"], params["modelProvider"]), ("ark-code-latest", "ark"))
                cfg = params["config"]
                self.assertEqual(cfg["model_providers.ark.wire_api"], "chat")
                self.assertEqual(cfg["model_providers.ark.env_key"], "ARK_API_KEY")
                self.assertRegex(cfg["model_providers.ark.base_url"], r"^http://127\.0\.0\.1:\d+/v1$")
                # Model declared no reasoning levels -> default "max" cleared instead of failing upstream.
                self.assertNotIn("model_reasoning_effort", cfg)
                self.assertNotIn("effort", dict(rpc.requests)["turn/start"])
                # Key only in env, never in argv/params; loopback in NO_PROXY.
                self.assertEqual(env["ARK_API_KEY"], ARK_KEY)
                self.assertNotIn(ARK_KEY, json.dumps([argv, params]))
                self.assertIn("127.0.0.1", env["NO_PROXY"].split(","))
                self.assertIn("localhost", env["NO_PROXY"].split(","))
                # Never injects options["mcp_config"].
                self.assertNotIn("mcp_config", ctx.options)
                if limit == CONSULT:
                    self.assertEqual(params["sandbox"], "read-only")
                    self.assertIn("CODEX_HOME", env)
                    self.assertNotEqual(Path(env["CODEX_HOME"]).resolve(), codex_home.resolve())
                    self.assertIn('web_search="disabled"', argv)
                elif limit in (READ, LEAD):
                    self.assertEqual(params["sandbox"], "read-only")
                    self.assertIn("features.hooks=false", argv)
                else:
                    self.assertIn("features.memories=false", argv)
        # Host config.toml untouched on disk.
        self.assertEqual((codex_home / "config.toml").read_text(encoding="utf-8"), host_toml)


class ArkClaudeIsolationAndRelayTests(_ArkBaseTestCase):
    def _start_echo_upstream(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                seen.append({
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "x_api_key": self.headers.get("x-api-key"),
                    "body": body.decode("utf-8", "replace"),
                })
                resp = json.dumps({"id": "msg_1", "type": "message",
                                   "content": [{"type": "text", "text": "ok"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

            def do_GET(self):
                resp = json.dumps({"data": _ark_models_rows()}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        serve_thread(server).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, seen

    def test_claude_ark_relay_strips_host_auth_injects_key_in_memory_and_never_uses_mcp_config(self):
        upstream, seen = self._start_echo_upstream()
        host_claude_dir = self.root / ".claude"
        host_claude_dir.mkdir(parents=True)
        host_settings = json.dumps({
            "env": {"ANTHROPIC_BASE_URL": "https://host-gateway.invalid", "ANTHROPIC_AUTH_TOKEN": HOST_CLAUDE_KEY}
        })
        (host_claude_dir / "settings.json").write_text(host_settings, encoding="utf-8")

        for auth_mode, expected_auth, expected_xapi in (
            ("ANTHROPIC_AUTH_TOKEN", "Bearer " + ARK_KEY, None),
            ("ANTHROPIC_API_KEY", None, ARK_KEY),
        ):
            with self.subTest(auth_mode=auth_mode):
                seen.clear()
                self.enable_ark_env(
                    COVEY_ARK_BASE_URL=f"http://127.0.0.1:{upstream.server_address[1]}",
                    COVEY_ARK_CLAUDE_AUTH=auth_mode,
                    COVEY_ARK_MODELS="doubao-seed-2.1-pro",
                )
                app, _ctx = self.make_app()
                backend = app.apps["claude"].backend
                ctx = dataclasses.replace(
                    app.harnesses["claude"].context,
                    model="ark/doubao-seed-2.1-pro",
                    effort="high",
                )
                self.assertFalse(backend.retired_gateway(ctx))
                env = backend.child_env(ctx)
                with claude_gateway.turn(ctx, env) as (bound_ctx, bound_env):
                    self.assertEqual(bound_ctx.model, "doubao-seed-2.1-pro")
                    self.assertNotIn("mcp_config", bound_ctx.options)
                    self.assertEqual(bound_ctx.options.get("subagent_model"), "")
                    argv = claude_argv.stream_argv(backend, bound_ctx)
                    # Real secret MUST NEVER appear in argv or --settings JSON.
                    self.assertNotIn(ARK_KEY, json.dumps(argv))
                    self.assertNotIn(HOST_CLAUDE_KEY, json.dumps(argv))
                    # Non-Anthropic gateway must NOT inject Haiku Explore or sonnet subagent alias.
                    self.assertNotIn("--agents", argv)
                    turn_e = claude_argv.turn_env(bound_ctx, bound_env)
                    self.assertNotIn("CLAUDE_CODE_SUBAGENT_MODEL", turn_e)
                    self.assertNotIn("ENABLE_TOOL_SEARCH", turn_e)
                    # TurnHooks must NOT think this is a Bridge MCP turn.
                    self.assertFalse(claude_hooks.TurnHooks(bound_ctx).bridge)
                    settings_json = json.loads(argv[argv.index("--settings") + 1])
                    s_env = settings_json["env"]
                    self.assertRegex(s_env["ANTHROPIC_BASE_URL"], r"^http://127\.0\.0\.1:\d+$")
                    self.assertEqual(s_env[auth_mode], claude_gateway.PLACEHOLDER_KEY)
                    self.assertEqual(s_env[redaction.GATEWAY_MODELS_ENV], "0")
                    self.assertIn("127.0.0.1", s_env["NO_PROXY"].split(","))
                    # Send a real HTTP request through the loopback relay carrying hostile host auth headers.
                    import urllib.request
                    req = urllib.request.Request(
                        s_env["ANTHROPIC_BASE_URL"] + "/v1/messages",
                        data=b'{"model":"doubao-seed-2.1-pro","messages":[]}',
                        method="POST",
                        headers={
                            "Authorization": "Bearer " + HOST_CLAUDE_KEY,
                            "x-api-key": HOST_CLAUDE_KEY,
                            "Content-Type": "application/json",
                        },
                    )
                    with http_upstream.opener(direct=True).open(req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                self.assertEqual(len(seen), 1)
                self.assertEqual(seen[0]["path"], "/v1/messages")
                self.assertEqual(seen[0]["authorization"], expected_auth)
                self.assertEqual(seen[0]["x_api_key"], expected_xapi)
        # Host ~/.claude/settings.json stays completely untouched.
        self.assertEqual((host_claude_dir / "settings.json").read_text(encoding="utf-8"), host_settings)

    def test_claude_ark_restricted_modes_stay_isolated_and_preserve_hooks_and_redaction(self):
        upstream, _seen = self._start_echo_upstream()
        self.enable_ark_env(
            COVEY_ARK_BASE_URL=f"http://127.0.0.1:{upstream.server_address[1]}",
            COVEY_ARK_MODELS="doubao-seed-2.1-pro",
        )
        app, _ctx = self.make_app()
        backend = app.apps["claude"].backend

        # CONSULT / READ / PROXY must keep NO_MCP and their tool limits; PROXY must merge hooks + env.
        for limit in (CONSULT, READ, PROXY, LEAD):
            with self.subTest(limit=limit):
                opts = {**app.harnesses["claude"].context.options, TOOL_LIMIT: limit}
                if limit == PROXY:
                    opts[TOOL_NOTES] = str(self.root / "notes")
                ctx = dataclasses.replace(app.harnesses["claude"].context, model="ark/doubao-seed-2.1-pro", options=opts)
                env = backend.child_env(ctx)
                with claude_gateway.turn(ctx, env) as (bound_ctx, _bound_env):
                    argv = claude_argv.stream_argv(backend, bound_ctx)
                    settings_json = json.loads(argv[argv.index("--settings") + 1])
                    self.assertIn("ANTHROPIC_BASE_URL", settings_json["env"])
                    if limit in (CONSULT, READ, PROXY):
                        self.assertIn("--strict-mcp-config", argv)
                        self.assertIn('{"mcpServers":{}}', argv)
                    if limit == PROXY:
                        self.assertIn("hooks", settings_json)
                        self.assertIn("PreToolUse", settings_json["hooks"])
                    if limit in (CONSULT, READ, LEAD):
                        self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob")

        # Chaining redaction.turn inside claude_gateway.turn keeps placeholder auth and chains upstream URL.
        red_dir = self.state / "redaction"
        red_dir.mkdir(parents=True, exist_ok=True)
        (red_dir / "config.json").write_text(json.dumps({"terms": [{"term": "secret-corp", "alias": "ALIAS1"}]}),
                                             encoding="utf-8")
        ctx = dataclasses.replace(app.harnesses["claude"].context, model="ark/doubao-seed-2.1-pro", topic_id="t-red")
        env = backend.child_env(ctx)
        with claude_gateway.turn(ctx, env) as (gw_ctx, gw_env):
            gw_url = gw_ctx.options[redaction.SETTINGS_ENV]["ANTHROPIC_BASE_URL"]
            with redaction.turn(gw_ctx, gw_env, run_id="r1") as (red_ctx, _red_env):
                merged = red_ctx.options[redaction.SETTINGS_ENV]
                self.assertNotEqual(merged["ANTHROPIC_BASE_URL"], gw_url)
                self.assertEqual(merged["ANTHROPIC_AUTH_TOKEN"], claude_gateway.PLACEHOLDER_KEY)
                self.assertEqual(merged[redaction.GATEWAY_MODELS_ENV], "0")

        # Remote-execution mode merges Ark --settings.env while keeping disableAllHooks=False & PreToolUse guard.
        from covey.core.exec_targets import ExecTarget
        key_file = self.root / "relay.key"
        key_file.write_text("dummy", encoding="utf-8")
        key_file.chmod(0o600)
        target = ExecTarget(
            name="win-box",
            workdir=self.root,
            node="win-box",
            relay_url="http://127.0.0.1:18888",
            key_file=key_file,
            remote_root="/workspace",
            harnesses=("claude",),
        )
        rctx = dataclasses.replace(app.harnesses["claude"].context, model="ark/doubao-seed-2.1-pro")
        with claude_gateway.turn(rctx, backend.child_env(rctx)) as (gw_ctx, _gw_env):
            with claude_argv.RemoteTurnFiles(gw_ctx, target, read_only=True) as rfiles:
                rargv = claude_argv.stream_argv(backend, gw_ctx, remote_files=rfiles)
                rsettings = json.loads(rargv[rargv.index("--settings") + 1])
                self.assertIs(rsettings["disableAllHooks"], False)
                self.assertIn("PreToolUse", rsettings["hooks"])
                self.assertIn("ANTHROPIC_BASE_URL", rsettings["env"])
                self.assertIn("--strict-mcp-config", rargv)
                self.assertNotIn(ARK_KEY, json.dumps(rargv))

    def test_claude_retired_gateway_blocks_ark_after_provider_disabled(self):
        app, _ctx = self.make_app()
        backend = app.apps["claude"].backend
        ctx = dataclasses.replace(app.harnesses["claude"].context, model="ark/doubao-seed-2.1-pro")
        with mock.patch("covey.backends.claude.bridge.model_catalog", return_value={"claude-fable-5": {"supported_reasoning_levels": []}}):
            self.assertTrue(backend.retired_gateway(ctx))
            with self.assertRaisesRegex(ValueError, "网关已下线"):
                backend.run(RunRequest(ctx, "hi", inputs=RunInputs(threading.Event(), run_id=RUN)))


class ArkHealthAvailabilityProxyAndProbeTests(_ArkBaseTestCase):
    def test_auth_error_cooldown_is_isolated_between_ark_and_native_models(self):
        self.enable_ark_env()
        now = 1_700_000_000.0
        for backend in ("codex", "claude"):
            native_model = "gpt-6-astra" if backend == "codex" else "claude-fable-5"
            ark_model_1 = "ark/doubao-seed-2.1-pro"
            ark_model_2 = "ark/ark-code-latest"
            model_health.observe(self.state, backend, ark_model_1, status="failed", error="authentication_error", now=now)
            # Another ark model on the same backend shares the ark provider cooldown.
            cool_ark, info_ark = model_health.is_cooling_down(self.state, backend, ark_model_2, now=now + 10)
            self.assertTrue(cool_ark, f"{backend} ark sibling should cool down")
            self.assertEqual(info_ark["error"], "authentication_error")
            # Native model on the same Harness must NOT be poisoned by Ark auth failure.
            cool_native, _ = model_health.is_cooling_down(self.state, backend, native_model, now=now + 10)
            self.assertFalse(cool_native, f"{backend} native model must stay unaffected by Ark auth error")

    def test_availability_check_for_claude_ark_uses_gateway_key_not_native_oauth(self):
        self.enable_ark_env()
        app, _ctx = self.make_app()
        ctx = dataclasses.replace(app.harnesses["claude"].context, model="ark/doubao-seed-2.1-pro")
        with mock.patch("covey.app.availability.shutil.which", return_value="/usr/bin/claude"), \
                mock.patch("covey.app.availability.subprocess.run", side_effect=AssertionError("must not call claude auth status")):
            res = availability.local_check("claude", ctx)
            self.assertEqual(res["status"], "configured")
            del os.environ["ARK_API_KEY"]
            res_missing = availability.local_check("claude", ctx)
            self.assertEqual(res_missing["status"], "unavailable")
            self.assertEqual(res_missing["reason"], "authentication")

    def test_loopback_upstream_bypasses_environment_http_proxy(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append(self.path)
                body = json.dumps({"data": _ark_models_rows()}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        serve_thread(server).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        # Even with a broken HTTP_PROXY in env (mimicking host :33002), loopback Ark endpoint connects directly.
        self.enable_ark_env(
            COVEY_ARK_BASE_URL=f"http://127.0.0.1:{server.server_address[1]}",
            HTTP_PROXY="http://127.0.0.1:1",
            http_proxy="http://127.0.0.1:1",
        )
        gw = gateways.named("ark")
        rows = connection.fetch_models(gw, timeout=5)
        self.assertEqual(seen, ["/v1/models"])
        self.assertEqual(len(rows), 3)

    def test_probe_gateway_supports_claude_messages_and_codex_chat(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen.append((self.path, self.headers.get("Authorization"), self.headers.get("x-api-key"), body.get("model")))
                resp = json.dumps({"ok": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        serve_thread(server).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.enable_ark_env(
            COVEY_ARK_BASE_URL=f"http://127.0.0.1:{server.server_address[1]}",
            COVEY_ARK_WIRE_API="chat",
            COVEY_ARK_CLAUDE_AUTH="ANTHROPIC_API_KEY",
        )
        gw = gateways.named("ark")
        ok_c, err_c = model_probe._probe_gateway(gw, "ark/doubao-seed-2.1-pro", harness="claude", timeout=5)
        ok_x, err_x = model_probe._probe_gateway(gw, "ark/doubao-seed-2.1-pro", harness="codex", timeout=5)
        self.assertEqual((ok_c, err_c), (True, ""))
        self.assertEqual((ok_x, err_x), (True, ""))
        self.assertEqual(seen[0], ("/v1/messages", None, ARK_KEY, "doubao-seed-2.1-pro"))
        self.assertEqual(seen[1], ("/v1/chat/completions", "Bearer " + ARK_KEY, None, "doubao-seed-2.1-pro"))


if __name__ == "__main__":
    unittest.main()
