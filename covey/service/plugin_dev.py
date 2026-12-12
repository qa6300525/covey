"""Developer workflow for Covey v1 plugins: 6 templates, V01-V09/V11 static validation, V10 black-box conformance, tests and dev-install."""
from __future__ import annotations

import ast
import gzip
import hashlib
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

from covey.core import (
    extensions,
    gateways,
    plugin_manifest,
    plugin_market,
    plugin_rpc,
    plugin_store,
    privacy_rules,
)
from covey.core.process import kill_group, spawn_process
from covey.service import plugin_migrate

TEMPLATES = ("tool", "channel", "acp-agent", "connector", "model-gateway", "background-monitor")

TEMPLATE_META: dict[str, dict[str, Any]] = {
    "tool": {
        "runtime": "null（纯声明式）",
        "activation": "按需注入",
        "slots": ("declarative",),
        "category": "tool",
        "summary": "声明式技能与本地命令行工具，零常驻内存",
    },
    "channel": {
        "runtime": "python_venv",
        "activation": "on_startup",
        "slots": ("channel", "connector"),
        "category": "channel",
        "summary": "独立子进程双向消息渠道（并发 RPC、多步登录与三态回执）",
    },
    "acp-agent": {
        "runtime": "null（按轮拉起）",
        "activation": "按轮拉起",
        "slots": ("acp_agent",),
        "category": "agent",
        "summary": "按轮拉起的 ACP Agent 运行时（可选叠加额度探针）",
    },
    "connector": {
        "runtime": "python_venv",
        "activation": "on_call",
        "slots": ("connector",),
        "category": "connector",
        "summary": "按需启动、闲置自动回收的数据与只读工具连接器",
    },
    "model-gateway": {
        "runtime": "null（声明式 + 短命令）",
        "activation": "按需调用",
        "slots": ("model_gateway", "quota_source"),
        "category": "tool",
        "summary": "外部大模型网关与额度探针（多租户声明或短命令动态适配）",
    },
    "background-monitor": {
        "runtime": "python_venv",
        "activation": "on_startup",
        "slots": ("background_monitor",),
        "category": "tool",
        "summary": "常驻后台巡检与主动系统告警（双向并发 NDJSON）",
    },
}

VALIDATION_RULES: tuple[dict[str, str], ...] = (
    {
        "id": "V01",
        "level": "error",
        "validator": "_check_python_isolated_imports",
        "summary": "扫描受管 Python 入口，拦截 python -I 隔离模式下直接裸导入同目录模块",
    },
    {
        "id": "V02",
        "level": "error / warn",
        "validator": "_check_referenced_files",
        "summary": "解析 SKILL.md 单行与多行 YAML 描述字节数，检查单技能上限与总预算 8192 B",
    },
    {
        "id": "V03",
        "level": "error",
        "validator": "plugin_manifest.load_manifest",
        "summary": "校验 contributes.channel.capabilities 键名属于 ChannelCapabilities 允许键集且值类型合法",
    },
    {
        "id": "V04",
        "level": "error",
        "validator": "_check_permission_cross_refs",
        "summary": "交叉校验 auth / channel / connector 与 permissions.network_hosts、permissions.connections 一致",
    },
    {
        "id": "V05",
        "level": "error",
        "validator": "_check_referenced_files",
        "summary": "校验 binary 入口可执行位、mcp_servers 参数中的 ${plugin_dir} 文件存在及 env_keys 白名单",
    },
    {
        "id": "V06",
        "level": "error",
        "validator": "_check_legacy_migration",
        "summary": "若存在 legacy-migration.json，按 plugin_migrate 规则校验 JSON 结构与路径边界",
    },
    {
        "id": "V07",
        "level": "warn",
        "validator": "_check_copy_taste",
        "summary": "检查名称长度、简介运行态括注与 permissions.summary 模板套话复读",
    },
    {
        "id": "V08",
        "level": "error",
        "validator": "_check_privacy_rules",
        "summary": "复用通用隐私规则扫描插件发布源码与清单（跳过根 tests/ 与含 *.lock.json 锁定上游子目录，放行 permissions.network_hosts 已声明 IP 与 SSH 仓库地址）",
    },
    {
        "id": "V09",
        "level": "error",
        "validator": "_check_version_sync",
        "summary": "扫描非测试且非锁定上游（*.lock.json）源码顶层 VERSION / __version__ 常量，确保与 covey-plugin.json 版本号一致",
    },
    {
        "id": "V10",
        "level": "error",
        "validator": "run_conformance_checks",
        "summary": "covey plugins test --conformance 黑盒运行握手门禁、错码、三态回执、并发 ping 与 5 秒优雅退出校验",
    },
    {
        "id": "V11",
        "level": "error / warn",
        "validator": "_check_acp_error_codes",
        "summary": "校验 ACP 插件不将 -32000（auth_required）滥用于限流、超时或服务端故障等非鉴权错误，并提示不要将瞬时限流混入 quota_notice",
    },
)

SKIP_DIR_NAMES = frozenset({".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache", ".mypy_cache"})
SKIP_FILE_SUFFIXES = frozenset({".pyc", ".pyo"})
# What a plugin's own folder keeps for its repository and never ships: its isolated tests and the market's listing data
# (the market index is built from it). Only at the plugin's top level: a ``tests`` folder deeper down is the plugin's own.
SKIP_ROOT_DIRS = frozenset({"tests"})
SKIP_ROOT_FILES = frozenset({"market-meta.json"})
FORBIDDEN_IMPORT_ROOTS = frozenset({"covey", "extensions"})
_BINARY_SKIP_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".ico", ".pyc", ".pyo", ".xz", ".gz", ".zip", ".woff", ".woff2",
})
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)
_RUNTIME_PAREN_MARKERS = (
    "（默认关闭", "(默认关闭", "（按需开启", "(按需开启",
    "（未配置时不运行", "(未配置时不运行", "（默认停用", "(默认停用",
)
_BOILERPLATE_SUMMARY_MARKERS = (
    "不常驻后台进程", "不常驻后台", "仅限专属数据目录", "仅读写插件自身数据目录",
)
_SEND_OUTCOMES = frozenset({"SENT", "NOT_SENT", "UNCERTAIN"})
_ACP_AUTH_CODE = -32000
_ACP_AUTH_SYMBOL_RE = re.compile(r"(?:AUTH|LOGIN|UNAUTH|CRED|TOKEN)")
_ACP_MIXED_AUTH_SYMBOL_RE = re.compile(r"(?:FATAL|GENERIC|DEFAULT|INTERNAL|UNKNOWN|COMMON|TIMEOUT|LIMIT|RATE|NETWORK|UPSTREAM|HTTP_ERR|OR_)")
_ACP_NON_AUTH_MSG_RE = re.compile(
    r"(?:\b429\b|rate[ _-]?limit|too many requests|\b50[0-4]\b|\b529\b|overload|time[d ]?out|\beof\b|"
    r"connect(?:ion)?|disconnect|network|socket|upstream|server error|internal error|frame|conflict|busy|"
    r"concurrency|missing|invalid param|限流|超时|过载|断连|连接|服务异常|内部错误|并发|超限|缺少)",
    re.I,
)
_ACP_AUTH_MSG_RE = re.compile(
    r"(?:auth|login|log in|sign in|unauthori|forbidden|\b40[13]\b|token|credential|permission|"
    r"登录|鉴权|认证|令牌|凭据|未授权)",
    re.I,
)
_ACP_QUOTA_TRANSIENT_RE = re.compile(r"(?:\b429\b|rate[ _-]?limit|too many requests)", re.I)
_ACP_QUOTA_WORD_RE = re.compile(r"(?:quota|billing|balance|credit|额度|余额)", re.I)


def _display_name(plugin_id: str, custom_name: str) -> str:
    clean = str(custom_name or "").strip()
    if clean:
        return clean
    parts = [part.capitalize() for part in plugin_id.split("-") if part]
    full = " ".join(parts)
    if len(full) <= 20:
        return full
    chosen: list[str] = []
    for part in parts:
        candidate = " ".join([*chosen, part])
        if len(candidate) <= 20:
            chosen.append(part)
        else:
            break
    return " ".join(chosen) if chosen else full[:19].rstrip() + "…"


def _market_meta_json(template: str) -> str:
    meta = TEMPLATE_META[template]
    payload = {
        "category": meta["category"],
        "tags": [template],
        "featured": False,
        "personal_only": False,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _template_tool(plugin_id: str, display: str) -> dict[str, str]:
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": display,
        "version": "0.1.0",
        "description": "按需提供本地命令与技能",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": None,
        "contributes": {
            "declarative": {
                "skills": [
                    {
                        "name": plugin_id,
                        "path": f"skills/{plugin_id}",
                        "scopes": ["topic"],
                        "description_bytes_max": 1024,
                    }
                ]
            }
        },
        "settings_check": {
            "enabled": True,
            "timeout_seconds": 5,
            "command": "src/tool_cli.py",
            "args": ["--check", "--json"],
        },
        "permissions": {
            "network_hosts": [],
            "local_data": True,
            "connections": [],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "summary": [
                "在对话中按需调用本机辅助命令",
                "在本机保存该工具的运行状态，不连接外部网络",
            ],
        },
    }
    skill_md = textwrap.dedent(f"""\
        ---
        name: {plugin_id}
        description: 使用 {display} 提供的本地命令处理任务。
        ---

        # {display}

        需要执行本工具操作时，调用插件目录里的 `src/tool_cli.py`：

        ```bash
        python3 -B -I src/tool_cli.py --check --json
        python3 -B -I src/tool_cli.py --input "示例内容" --json
        ```
        """)
    tool_cli = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        \"\"\"Standalone CLI helper for the {plugin_id} Covey plugin (standard library only).\"\"\"
        from __future__ import annotations

        import argparse
        import json
        import sys


        def main(argv: list[str] | None = None) -> int:
            parser = argparse.ArgumentParser(prog="{plugin_id}")
            parser.add_argument("--check", action="store_true", help="Run readiness check")
            parser.add_argument("--input", default=None, help="Non-empty input text to echo")
            parser.add_argument("--json", action="store_true", help="Emit JSON output")
            args = parser.parse_args(argv)
            if args.input is not None:
                cleaned = args.input.strip()
                if not cleaned:
                    err = {{"ok": False, "error": "input 不能为空"}}
                    print(json.dumps(err, ensure_ascii=False) if args.json else err["error"], file=sys.stderr)
                    return 2
                payload = {{"ok": True, "plugin": "{plugin_id}", "echo": cleaned}}
            else:
                payload = {{"ok": True, "plugin": "{plugin_id}", "message": "ready"}}
            if args.json:
                print(json.dumps(payload, ensure_ascii=False))
            else:
                print(payload.get("echo") or payload["message"])
            return 0


        if __name__ == "__main__":
            raise SystemExit(main())
        """)
    smoke = textwrap.dedent(f"""\
        \"\"\"Self-contained smoke tests for the {plugin_id} tool plugin.\"\"\"
        from __future__ import annotations

        import json
        import subprocess
        import sys
        import unittest
        from pathlib import Path

        PLUGIN_DIR = Path(__file__).resolve().parents[1]


        class ToolPluginSmokeTest(unittest.TestCase):
            def test_manifest_and_skill_exist(self) -> None:
                manifest = json.loads((PLUGIN_DIR / "covey-plugin.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["id"], "{plugin_id}")
                self.assertTrue((PLUGIN_DIR / "skills" / "{plugin_id}" / "SKILL.md").is_file())

            def test_cli_check_and_invalid_input_branch(self) -> None:
                entry = str(PLUGIN_DIR / "src" / "tool_cli.py")
                ok_run = subprocess.run(
                    [sys.executable, "-B", "-I", entry, "--check", "--json"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(ok_run.returncode, 0, ok_run.stderr)
                self.assertTrue(json.loads(ok_run.stdout)["ok"])

                bad_run = subprocess.run(
                    [sys.executable, "-B", "-I", entry, "--input", "   ", "--json"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertNotEqual(bad_run.returncode, 0)
                self.assertFalse(json.loads(bad_run.stderr)["ok"])


        if __name__ == "__main__":
            unittest.main()
        """)
    return {
        "covey-plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        f"skills/{plugin_id}/SKILL.md": skill_md,
        "src/tool_cli.py": tool_cli,
        "tests/test_smoke.py": smoke,
    }


def _channel_helper_source(plugin_id: str) -> str:
    return textwrap.dedent(f"""\
        \"\"\"Sibling helper loaded via ``spec_from_file_location`` (safe under ``python -I``).\"\"\"
        from __future__ import annotations

        from typing import Any


        def build_send_reply(params: dict[str, Any]) -> dict[str, Any]:
            \"\"\"Validate outbound message parameters and return a tri-state ``SendResult`` payload.\"\"\"
            target = params.get("target") if isinstance(params.get("target"), dict) else {{}}
            message = params.get("message") if isinstance(params.get("message"), dict) else {{}}
            text = str(message.get("text") or params.get("text") or "").strip()
            peer = str(target.get("chat_id") or target.get("raw_peer_id") or "").strip()
            if not peer or not text:
                return {{
                    "outcome": "NOT_SENT",
                    "retryable": False,
                    "error_code": "invalid_target",
                    "error_text": "缺少目标会话或发送内容",
                }}
            ref = str(params.get("ref") or "demo").strip() or "demo"
            return {{
                "outcome": "SENT",
                "message_id": f"{plugin_id}:{{ref}}",
            }}
        """)


def _rpc_server_source(plugin_id: str, include_channel: bool) -> str:
    sibling_block = ""
    if include_channel:
        sibling_block = textwrap.dedent("""\
            def _load_sibling(module_name: str, filename: str) -> Any:
                path = Path(__file__).resolve().parent / filename
                spec = importlib.util.spec_from_file_location(module_name, path)
                if spec is None or spec.loader is None:
                    raise ImportError(f"cannot load sibling module: {filename}")
                module = importlib.util.module_from_spec(spec)
                sys.modules[module_name] = module
                spec.loader.exec_module(module)
                return module


            _CHANNEL_HELPER = _load_sibling("channel_helper", "channel_helper.py")
            """)

    channel_dispatch = ""
    if include_channel:
        channel_dispatch = (
            '        if method == "channel.send":\n'
            '            return _CHANNEL_HELPER.build_send_reply(params)\n'
            '        if method == "channel.typing":\n'
            '            return {"ok": True}\n'
            '        if method == "auth.start":\n'
            '            sid = str(params.get("session_id") or "auth-1")\n'
            '            with self._lock:\n'
            '                self._auth_sessions[sid] = "fields"\n'
            '            return {\n'
            '                "step": "fields",\n'
            '                "step_id": sid,\n'
            '                "title": "填写连接凭据",\n'
            '                "fields": [{"key": "token", "label": "访问令牌", "secret": True, "required": True}],\n'
            '            }\n'
            '        if method == "auth.poll":\n'
            '            sid = str(params.get("session_id") or "")\n'
            '            with self._lock:\n'
            '                step = self._auth_sessions.get(sid, "expired")\n'
            '            return {"step": step, "step_id": sid}\n'
            '        if method == "auth.submit":\n'
            '            sid = str(params.get("session_id") or "")\n'
            '            with self._lock:\n'
            '                self._auth_sessions.pop(sid, None)\n'
            '                self.auth_state = "signed_in"\n'
            '            return {"step": "succeeded", "account_id": "demo-account", "display_name": "示例账号", "credentials": {}}\n'
            '        if method == "auth.cancel":\n'
            '            sid = str(params.get("session_id") or "")\n'
            '            with self._lock:\n'
            '                self._auth_sessions.pop(sid, None)\n'
            '            return {"ok": True, "step": "cancelled"}\n'
            '        if method == "auth.logout":\n'
            '            with self._lock:\n'
            '                self.auth_generation += 1\n'
            '                self._auth_sessions.clear()\n'
            '                self.auth_state = "signed_out"\n'
            '            return {"ok": True, "auth_state": "signed_out"}\n'
        )
    else:
        channel_dispatch = (
            f'        if method == "{plugin_id}.ping":\n'
            f'            return {{"ok": True, "tool": "{plugin_id}.ping", "status": "ready"}}\n'
        )

    default_auth = "signed_out" if include_channel else "none"
    serial_methods = (
        '("initialize", "auth.start", "auth.poll", "auth.submit", "auth.cancel", "auth.logout")'
        if include_channel
        else '("initialize",)'
    )
    template = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        \"\"\"Concurrent-safe NDJSON JSON-RPC 2.0 server for the {plugin_id} Covey plugin (stdlib only).\"\"\"
        from __future__ import annotations

        from concurrent.futures import ThreadPoolExecutor
        import importlib.util
        import json
        from pathlib import Path
        import sys
        import threading
        from typing import Any

        ERR_PARSE = -32700
        ERR_INVALID_REQUEST = -32600
        ERR_METHOD_NOT_FOUND = -32601
        ERR_INTERNAL = -32603
        SERIAL_METHODS = frozenset({serial_methods})


        # __SIBLING_BLOCK__
        class _RpcWriter:
            def __init__(self, out_stream: Any) -> None:
                self._out = out_stream
                self._lock = threading.Lock()

            def send(self, frame: dict[str, Any]) -> None:
                raw = json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\\n"
                with self._lock:
                    self._out.write(raw)
                    self._out.flush()

            def reply(self, rid: Any, result: Any = None, error: tuple[int, str] | None = None) -> None:
                frame: dict[str, Any] = {{"jsonrpc": "2.0", "id": rid}}
                if error is not None:
                    frame["error"] = {{"code": error[0], "message": error[1]}}
                else:
                    frame["result"] = {{}} if result is None else result
                self.send(frame)


        class PluginServer:
            def __init__(self, writer: _RpcWriter) -> None:
                self.writer = writer
                self._lock = threading.RLock()
                self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="plugin-rpc")
                self.initialized = False
                self.stopped = False
                self.config: dict[str, Any] = {{}}
                self.auth_state = "{default_auth}"
                self.auth_generation = 0
                self._auth_sessions: dict[str, str] = {{}}

            def dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
                if method == "initialize":
                    with self._lock:
                        self.config = dict(params.get("config") or {{}}) if isinstance(params.get("config"), dict) else {{}}
                        self.initialized = True
                        state = self.auth_state
                    return {{"ok": True, "plugin_id": "{plugin_id}", "auth_state": state}}
                if not self.initialized:
                    raise PermissionError("plugin not initialized")
                if method == "ping":
                    return {{"ok": True}}
                if method == "connector.status":
                    with self._lock:
                        state = self.auth_state
                    return {{"status": "running", "auth_state": state, "summary": "ready"}}
                if method == "settings.check":
                    return {{"ok": True, "message": "配置检查通过"}}
                # __EXTRA_DISPATCH__
                raise KeyError(f"unsupported method: {{method}}")

            def _run_request(self, rid: Any, method: str, params: dict[str, Any]) -> None:
                try:
                    result = self.dispatch(method, params)
                except PermissionError as exc:
                    self.writer.reply(rid, error=(ERR_INVALID_REQUEST, str(exc)))
                except KeyError as exc:
                    self.writer.reply(rid, error=(ERR_METHOD_NOT_FOUND, str(exc)))
                except Exception as exc:  # noqa: BLE001
                    self.writer.reply(rid, error=(ERR_INTERNAL, str(exc)))
                else:
                    self.writer.reply(rid, result=result)

            def _handle_notification(self, method: str, params: dict[str, Any]) -> None:
                if method == "shutdown":
                    self.stopped = True
                elif method == "config.update" and isinstance(params.get("config"), dict):
                    with self._lock:
                        self.config = dict(params["config"])
                elif method == "connection.resumed":
                    with self._lock:
                        self.auth_state = "signed_in"

            def serve(self, in_stream: Any) -> int:
                try:
                    for raw in in_stream:
                        if self.stopped:
                            break
                        text = raw.strip()
                        if not text:
                            continue
                        try:
                            frame = json.loads(text)
                        except ValueError:
                            self.writer.reply(None, error=(ERR_PARSE, "invalid json"))
                            continue
                        if not isinstance(frame, dict) or not isinstance(frame.get("method"), str):
                            self.writer.reply(None, error=(ERR_INVALID_REQUEST, "invalid request"))
                            continue
                        method = frame["method"]
                        params = frame.get("params") if isinstance(frame.get("params"), dict) else {{}}
                        if "id" not in frame or frame["id"] is None:
                            self._handle_notification(method, params)
                            continue
                        rid = frame["id"]
                        if method in SERIAL_METHODS or not self.initialized:
                            self._run_request(rid, method, params)
                        else:
                            self._pool.submit(self._run_request, rid, method, params)
                finally:
                    self._pool.shutdown(wait=True, cancel_futures=False)
                return 0


        def main(argv: list[str] | None = None) -> int:
            args = list(sys.argv[1:] if argv is None else argv)
            if args and args[0] in ("-h", "--help"):
                sys.stdout.write("usage: plugin_main.py\\nNDJSON JSON-RPC 2.0 plugin server.\\n")
                return 0
            return PluginServer(_RpcWriter(sys.stdout)).serve(sys.stdin)


        if __name__ == "__main__":
            raise SystemExit(main())
        """)
    return (
        template
        .replace("# __SIBLING_BLOCK__\n", sibling_block + ("\n" if sibling_block else ""))
        .replace("        # __EXTRA_DISPATCH__\n", channel_dispatch)
    )


def _rpc_smoke_source(plugin_id: str, entry_rel: str, include_channel: bool) -> str:
    if include_channel:
        extra_requests = (
            '                {"jsonrpc": "2.0", "id": 6, "method": "channel.send", "params": {"ref": "r1", "target": {"chat_id": "c1"}, "message": {"text": "hi"}}},\n'
            '                {"jsonrpc": "2.0", "id": 7, "method": "channel.send", "params": {"ref": "r2", "target": {}, "message": {"text": ""}}},\n'
            '                {"jsonrpc": "2.0", "id": 8, "method": "auth.start", "params": {"session_id": "s1"}},\n'
            '                {"jsonrpc": "2.0", "id": 9, "method": "auth.cancel", "params": {"session_id": "s1"}},\n'
        )
        extra_asserts = (
            '        self.assertEqual(by_id[6]["result"]["outcome"], "SENT")\n'
            '        self.assertEqual(by_id[7]["result"]["outcome"], "NOT_SENT")\n'
            '        self.assertEqual(by_id[8]["result"]["step"], "fields")\n'
            '        self.assertTrue(by_id[9]["result"]["ok"])\n'
        )
    else:
        extra_requests = (
            f'                {{"jsonrpc": "2.0", "id": 6, "method": "{plugin_id}.ping", "params": {{}}}},\n'
        )
        extra_asserts = (
            f'        self.assertEqual(by_id[6]["result"]["tool"], "{plugin_id}.ping")\n'
        )

    body = textwrap.dedent(f"""\
        \"\"\"Self-contained NDJSON RPC smoke tests for the {plugin_id} plugin.\"\"\"
        from __future__ import annotations

        import json
        import subprocess
        import sys
        import unittest
        from pathlib import Path

        PLUGIN_DIR = Path(__file__).resolve().parents[1]


        class RpcPluginSmokeTest(unittest.TestCase):
            def test_rpc_lifecycle_tristate_and_concurrent_ping(self) -> None:
                lines = [
                    json.dumps({{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {{}}}}),
                    json.dumps({{"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {{"protocol": 1, "plugin_id": "{plugin_id}", "version": "0.1.0"}}}}),
                    "{{not-json",
                    json.dumps({{"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {{}}}}),
                    json.dumps({{"jsonrpc": "2.0", "id": 4, "method": "ping", "params": {{}}}}),
                    json.dumps({{"jsonrpc": "2.0", "id": 5, "method": "connector.status", "params": {{}}}}),
                    *[json.dumps(item) for item in [
        # __EXTRA_REQUESTS__
                    ]],
                    json.dumps({{"jsonrpc": "2.0", "id": 10, "method": "unknown.method", "params": {{}}}}),
                    json.dumps({{"jsonrpc": "2.0", "method": "shutdown", "params": {{}}}}),
                ]
                done = subprocess.run(
                    [sys.executable, "-B", "-I", str(PLUGIN_DIR / "{entry_rel}")],
                    input="\\n".join(lines) + "\\n",
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
                replies = [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
                parse_errors = [item for item in replies if item.get("id") is None]
                self.assertTrue(parse_errors and parse_errors[0]["error"]["code"] == -32700)
                by_id = {{item["id"]: item for item in replies if item.get("id") is not None}}
                self.assertEqual(by_id[1]["error"]["code"], -32600)
                self.assertTrue(by_id[2]["result"]["ok"])
                self.assertTrue(by_id[3]["result"]["ok"])
                self.assertTrue(by_id[4]["result"]["ok"])
                self.assertEqual(by_id[5]["result"]["status"], "running")
        # __EXTRA_ASSERTS__
                self.assertEqual(by_id[10]["error"]["code"], -32601)


        if __name__ == "__main__":
            unittest.main()
        """)
    return (
        body
        .replace("# __EXTRA_REQUESTS__\n", extra_requests)
        .replace("# __EXTRA_ASSERTS__\n", extra_asserts)
    )


def _template_channel(plugin_id: str, display: str) -> dict[str, str]:
    provider = plugin_id.replace("-", "_")
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": display,
        "version": "0.1.0",
        "description": "通过外部消息渠道收发对话",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python", "-I", "src/plugin_main.py"],
            "python_requires": ">=3.10",
            "activation": "on_startup",
            "idle_timeout_seconds": 600,
            "ready_timeout_seconds": 30,
            "rpc_timeout_seconds": 60,
        },
        "contributes": {
            "connector": {
                "id": plugin_id,
                "capabilities": ["status", "auth"],
                "connection_provider": provider,
                "read_tools": [],
                "write_actions": [],
            },
            "channel": {
                "id": plugin_id,
                "display_name": display,
                "connection_provider": provider,
                "capabilities": {
                    "format": "plain",
                    "max_text": 3000,
                    "asks": "text",
                    "rich_cards": False,
                    "threads": False,
                    "typing": True,
                },
                "yields": [],
            },
        },
        "auth": {
            "connection_provider": provider,
            "mode": "fields",
            "supported_steps": ["fields"],
            "requires_login_after_install": False,
        },
        "settings_check": {"enabled": True, "timeout_seconds": 10},
        "permissions": {
            "network_hosts": [],
            "local_data": True,
            "connections": [provider],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "summary": [
                "作为独立子进程接入消息渠道并收发回复",
                "在本机保存渠道状态，按需填写允许访问的域名",
            ],
        },
    }
    return {
        "covey-plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        "src/channel_helper.py": _channel_helper_source(plugin_id),
        "src/plugin_main.py": _rpc_server_source(plugin_id, include_channel=True),
        "tests/test_smoke.py": _rpc_smoke_source(plugin_id, "src/plugin_main.py", include_channel=True),
    }


def _template_acp_agent(plugin_id: str, display: str) -> dict[str, str]:
    raw_agent = plugin_id if plugin_manifest.ACP_AGENT_ID_RE.fullmatch(plugin_id) else f"a-{plugin_id}"
    agent_id = raw_agent[:31] if len(raw_agent) > 31 else raw_agent
    short_display = display[:59] + "…" if len(display) > 60 else display
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": display,
        "version": "0.1.0",
        "description": "按轮运行的独立 Agent",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": None,
        "contributes": {
            "acp_agent": {
                "id": agent_id,
                "display": short_display,
                "entry": "src/acp_agent.py",
                "args": ["--stdio"],
                "models_command": ["src/acp_agent.py", "--models", "--json"],
                "verified": [],
            }
        },
        "settings_check": {
            "enabled": True,
            "timeout_seconds": 6,
            "command": "src/acp_agent.py",
            "args": ["--check", "--json"],
        },
        "permissions": {
            "network_hosts": [],
            "local_data": False,
            "connections": [],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "summary": [
                "按轮启动独立 ACP 进程处理对话任务",
                "提供模型列举与配置连通性检查",
            ],
        },
    }
    acp_src = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        \"\"\"Minimal standalone ACP agent bridge template for {plugin_id} (stdlib only).

        如需附带额度显示，可在 covey-plugin.json 的 contributes 下额外声明 quota_source：
            "quota_source": {{"id": "{plugin_id}", "title": "{short_display}", "command": "src/quota.py", "args": ["--json"]}}
        \"\"\"
        from __future__ import annotations

        import argparse
        import json
        import sys


        def _serve_stdio() -> int:
            for raw in sys.stdin:
                text = raw.strip()
                if not text:
                    continue
                try:
                    req = json.loads(text)
                except ValueError:
                    err = {{"jsonrpc": "2.0", "id": None, "error": {{"code": -32700, "message": "invalid json"}}}}
                    sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\\n")
                    sys.stdout.flush()
                    continue
                if not isinstance(req, dict):
                    err = {{"jsonrpc": "2.0", "id": None, "error": {{"code": -32600, "message": "invalid request"}}}}
                    sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\\n")
                    sys.stdout.flush()
                    continue
                rid = req.get("id")
                method = req.get("method")
                if rid is None:
                    continue
                if method == "initialize":
                    reply = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {{"protocolVersion": 1, "agentInfo": {{"name": "{agent_id}", "version": "0.1.0"}}}},
                    }}
                else:
                    reply = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "error": {{"code": -32601, "message": f"method not implemented: {{method}}"}},
                    }}
                sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\\n")
                sys.stdout.flush()
            return 0


        def main(argv: list[str] | None = None) -> int:
            parser = argparse.ArgumentParser(prog="{plugin_id}")
            parser.add_argument("--stdio", action="store_true", help="Run ACP JSON-RPC over stdio")
            parser.add_argument("--models", action="store_true", help="Print available models")
            parser.add_argument("--check", action="store_true", help="Run settings check")
            parser.add_argument("--json", action="store_true", help="Emit JSON output")
            args = parser.parse_args(argv)
            if args.check:
                print(json.dumps({{"ok": True, "message": "{short_display} 就绪"}}, ensure_ascii=False))
                return 0
            if args.models:
                models = [{{"id": "demo-model", "name": "Demo Model"}}]
                print(json.dumps({{"models": models}}, ensure_ascii=False))
                return 0
            if args.stdio:
                return _serve_stdio()
            parser.print_help()
            return 0


        if __name__ == "__main__":
            raise SystemExit(main())
        """)
    smoke = textwrap.dedent(f"""\
        \"\"\"Self-contained smoke tests for the {plugin_id} ACP agent plugin.\"\"\"
        from __future__ import annotations

        import json
        import subprocess
        import sys
        import unittest
        from pathlib import Path

        PLUGIN_DIR = Path(__file__).resolve().parents[1]


        class AcpPluginSmokeTest(unittest.TestCase):
            def test_check_and_models_commands(self) -> None:
                entry = str(PLUGIN_DIR / "src" / "acp_agent.py")
                check_run = subprocess.run([sys.executable, "-B", "-I", entry, "--check", "--json"],
                                           capture_output=True, text=True, timeout=15, check=False)
                self.assertEqual(check_run.returncode, 0, check_run.stderr)
                self.assertTrue(json.loads(check_run.stdout)["ok"])

                models_run = subprocess.run([sys.executable, "-B", "-I", entry, "--models", "--json"],
                                            capture_output=True, text=True, timeout=15, check=False)
                self.assertEqual(models_run.returncode, 0, models_run.stderr)
                self.assertTrue(json.loads(models_run.stdout)["models"])

            def test_stdio_initialize_unknown_method_and_bad_json(self) -> None:
                entry = str(PLUGIN_DIR / "src" / "acp_agent.py")
                payload = "\\n".join([
                    "{{broken",
                    json.dumps({{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {{}}}}),
                    json.dumps({{"jsonrpc": "2.0", "id": 2, "method": "unknown.op", "params": {{}}}}),
                ]) + "\\n"
                done = subprocess.run([sys.executable, "-B", "-I", entry, "--stdio"],
                                      input=payload, capture_output=True, text=True, timeout=15, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
                replies = [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
                self.assertEqual(replies[0]["error"]["code"], -32700)
                self.assertEqual(replies[1]["result"]["protocolVersion"], 1)
                self.assertEqual(replies[2]["error"]["code"], -32601)


        if __name__ == "__main__":
            unittest.main()
        """)
    return {
        "covey-plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        "src/acp_agent.py": acp_src,
        "tests/test_smoke.py": smoke,
    }


def _template_connector(plugin_id: str, display: str) -> dict[str, str]:
    provider = plugin_id.replace("-", "_")
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": display,
        "version": "0.1.0",
        "description": "按需查询外部数据与工具",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python", "-I", "src/connector_main.py"],
            "python_requires": ">=3.10",
            "activation": "on_call",
            "idle_timeout_seconds": 600,
            "ready_timeout_seconds": 30,
            "rpc_timeout_seconds": 60,
        },
        "contributes": {
            "connector": {
                "id": plugin_id,
                "capabilities": ["status", "read_tools"],
                "connection_provider": provider,
                "read_tools": [f"{plugin_id}.ping"],
                "write_actions": [],
            }
        },
        "settings_check": {"enabled": True, "timeout_seconds": 10},
        "permissions": {
            "network_hosts": [],
            "local_data": True,
            "connections": [provider],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "summary": [
                "按需启动独立进程并在闲置后自动退出",
                "提供只读查询与状态探活，修改类操作需先确认",
            ],
        },
    }
    return {
        "covey-plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        "src/connector_main.py": _rpc_server_source(plugin_id, include_channel=False),
        "tests/test_smoke.py": _rpc_smoke_source(plugin_id, "src/connector_main.py", include_channel=False),
    }


def _template_model_gateway(plugin_id: str, display: str) -> dict[str, str]:
    raw_gw = plugin_id if re.fullmatch(r"[a-z][a-z0-9-]{0,30}", plugin_id) else f"gw-{plugin_id}"
    gw_id = raw_gw[:31] if len(raw_gw) > 31 else raw_gw
    env_var = re.sub(r"[^A-Z0-9]", "_", gw_id.upper()) + "_API_KEY"
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": display,
        "version": "0.1.0",
        "description": "接入外部大模型与额度查看",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": None,
        "contributes": {
            "model_gateways": [
                {
                    "id": gw_id,
                    "mode": "gateway",
                    "display": display,
                    "prefix": f"{gw_id}/",
                    "base_url": "https://api.example.invalid/v1",
                    "secret_key": "api_key",
                    "harnesses": ["claude", "codex"],
                    "protocols": ["anthropic-messages", "openai-responses"],
                    "adapter": {
                        "command": "src/adapter.py",
                        "args": [],
                        "supports": ["resolve", "ensure_ready", "discover_models"],
                        "ready_files": ["${plugin_config}"],
                        "timeout_seconds": 15,
                    },
                }
            ],
            "quota_source": {
                "id": plugin_id,
                "title": display,
                "command": "src/quota.py",
                "args": ["--json"],
                "interval": 300,
                "timeout": 15,
            },
        },
        "configuration": {
            "type": "object",
            "title": f"{display}设置",
            "additionalProperties": False,
            "properties": {
                "endpoint": {
                    "type": "string",
                    "title": "接口地址",
                    "description": "默认走官方网关地址，修改后会清空旧密钥",
                    "format": "uri",
                    "default": "https://api.example.invalid/v1",
                    "clears_secrets": ["api_key"],
                }
            },
        },
        "secrets": [
            {
                "key": "api_key",
                "title": "接口密钥",
                "description": "用于访问模型网关与查询额度，由宿主加密保存",
                "managed_by": "user",
                "required": False,
            }
        ],
        "settings_check": {
            "enabled": True,
            "timeout_seconds": 10,
            "command": "src/adapter.py",
            "args": ["--check", "--json"],
        },
        "permissions": {
            "network_hosts": ["api.example.invalid"],
            "local_data": True,
            "connections": [],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "summary": [
                "仅连接 api.example.invalid 拉取模型目录与额度信息",
                "接口密钥由宿主加密保存，不经子进程标准输出明文传递",
            ],
        },
    }
    adapter_src = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        \"\"\"Stateless short-command gateway adapter for the {plugin_id} plugin (standard library only).\"\"\"
        from __future__ import annotations

        import argparse
        import json
        import sys


        def _read_stdin_json() -> dict:
            if sys.stdin is None or sys.stdin.isatty():
                return {{}}
            raw = sys.stdin.read().strip()
            if not raw:
                return {{}}
            try:
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, dict) else {{}}
            except ValueError:
                return {{}}


        def main(argv: list[str] | None = None) -> int:
            parser = argparse.ArgumentParser(prog="{plugin_id}-adapter")
            parser.add_argument("--check", action="store_true", help="Validate candidate configuration")
            parser.add_argument("--json", action="store_true", help="Emit JSON output")
            sub = parser.add_subparsers(dest="cmd")

            res = sub.add_parser("resolve", help="Resolve endpoint and key reference without printing raw secrets")
            res.add_argument("--protocol", default="anthropic-messages", help="Target protocol (anthropic-messages/openai-responses)")
            sub.add_parser("ensure-ready", help="Ensure local gateway prerequisites are ready")
            sub.add_parser("discover", help="Return model directory rows with upstream_id")

            args = parser.parse_args(argv)
            if args.check:
                payload = _read_stdin_json()
                cfg = payload.get("config") if isinstance(payload.get("config"), dict) else {{}}
                endpoint = str(cfg.get("endpoint") or "https://api.example.invalid/v1").strip()
                if not endpoint.startswith(("http://", "https://")):
                    print(json.dumps({{"ok": False, "message": "接口地址必须以 http:// 或 https:// 开头"}}, ensure_ascii=False))
                    return 0
                print(json.dumps({{"ok": True, "message": "网关配置格式正常"}}, ensure_ascii=False))
                return 0

            if args.cmd == "resolve":
                base = "https://api.example.invalid/v1"
                # Return token_env / token_file rather than raw secret values so secrets never hit stdout.
                out = {{
                    "ready": True,
                    "base_url": base,
                    "protocol_urls": {{
                        "anthropic-messages": f"{{base}}/anthropic",
                        "openai-responses": f"{{base}}/openai",
                    }},
                    "token_env": "{env_var}",
                }}
                print(json.dumps(out, ensure_ascii=False))
                return 0

            if args.cmd == "ensure-ready":
                print(json.dumps({{"ok": True}}, ensure_ascii=False))
                return 0

            if args.cmd == "discover":
                # Exit 3 when the upstream refuses the key: the launch card drops this gateway. Any other failure keeps
                # the last directory read. "supported_reasoning_levels": [] marks a model without reasoning; leave
                # the field out and the Harnesses offer their standard levels.
                rows = [
                    {{"id": "demo-chat", "upstream_id": "demo-chat-v1", "name": "Demo Chat"}},
                ]
                print(json.dumps({{"rows": rows}}, ensure_ascii=False))
                return 0

            parser.print_help()
            return 0


        if __name__ == "__main__":
            raise SystemExit(main())
        """)
    quota_src = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        \"\"\"Quota probe for the {plugin_id} model-gateway plugin (standard library only).\"\"\"
        from __future__ import annotations

        import argparse
        import json


        def main(argv: list[str] | None = None) -> int:
            parser = argparse.ArgumentParser(prog="{plugin_id}-quota")
            parser.add_argument("--json", action="store_true", help="Emit JSON output")
            parser.add_argument("--check", action="store_true", help="Run readiness check")
            parser.add_argument("--sample", action="store_true", help="Emit a schema-1 sample snapshot")
            args = parser.parse_args(argv)
            if args.check:
                print(json.dumps({{"ok": True, "message": "额度探针就绪"}}, ensure_ascii=False))
                return 0
            if args.sample:
                snapshot = {{
                    "schema": 1,
                    "status": "ok",
                    "pools": [
                        {{
                            "id": "default",
                            "alias": "{display}",
                            "state": "ok",
                            "windows": [
                                {{"kind": "day", "used": 0.12, "label": "日额度"}},
                            ],
                        }}
                    ],
                }}
                print(json.dumps(snapshot, ensure_ascii=False))
                return 0
            # Return status=absent when no credentials are configured yet so host backs off cleanly.
            print(json.dumps({{"status": "absent"}}, ensure_ascii=False))
            return 0


        if __name__ == "__main__":
            raise SystemExit(main())
        """)
    smoke = textwrap.dedent(f"""\
        \"\"\"Self-contained smoke tests for the {plugin_id} model-gateway plugin.\"\"\"
        from __future__ import annotations

        import json
        import subprocess
        import sys
        import unittest
        from pathlib import Path

        PLUGIN_DIR = Path(__file__).resolve().parents[1]


        class ModelGatewaySmokeTest(unittest.TestCase):
            def _run(self, rel: str, *args: str, stdin_text: str = "") -> dict:
                done = subprocess.run(
                    [sys.executable, "-B", "-I", str(PLUGIN_DIR / rel), *args],
                    input=stdin_text,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
                return json.loads(done.stdout)

            def test_adapter_subcommands_under_isolated_python(self) -> None:
                resolved = self._run("src/adapter.py", "resolve", "--protocol", "anthropic-messages")
                self.assertTrue(resolved["ready"])
                self.assertIn("token_env", resolved)
                self.assertNotIn("token", resolved)

                ensured = self._run("src/adapter.py", "ensure-ready")
                self.assertTrue(ensured["ok"])

                discovered = self._run("src/adapter.py", "discover")
                self.assertTrue(discovered["rows"])
                self.assertIn("upstream_id", discovered["rows"][0])

                checked = self._run(
                    "src/adapter.py",
                    "--check",
                    "--json",
                    stdin_text=json.dumps({{"config": {{"endpoint": "https://api.example.invalid/v1"}}, "secrets": {{}}}}),
                )
                self.assertTrue(checked["ok"])

            def test_quota_absent_and_schema1_branches(self) -> None:
                absent = self._run("src/quota.py", "--json")
                self.assertEqual(absent["status"], "absent")

                sample = self._run("src/quota.py", "--json", "--sample")
                self.assertEqual(sample["schema"], 1)
                self.assertEqual(sample["status"], "ok")
                self.assertTrue(sample["pools"])


        if __name__ == "__main__":
            unittest.main()
        """)
    return {
        "covey-plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        "src/adapter.py": adapter_src,
        "src/quota.py": quota_src,
        "tests/test_smoke.py": smoke,
    }


def _template_background_monitor(plugin_id: str, display: str) -> dict[str, str]:
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": display,
        "version": "0.1.0",
        "description": "后台巡检服务并推送告警",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python", "-I", "src/monitor_main.py"],
            "python_requires": ">=3.10",
            "activation": "on_startup",
            "idle_timeout_seconds": 600,
            "ready_timeout_seconds": 30,
            "rpc_timeout_seconds": 60,
        },
        "contributes": {
            "background_monitor": {
                "id": plugin_id,
                "title": display,
                "description": "定时检查已配置的目标并在异常或恢复时提醒你",
            }
        },
        "configuration": {
            "type": "object",
            "title": f"{display}设置",
            "additionalProperties": False,
            "properties": {
                "targets": {
                    "type": "array",
                    "title": "巡检目标",
                    "description": "留空时保持静默待命，不发告警",
                    "items": {"type": "string", "maxLength": 120},
                    "maxItems": 32,
                    "default": [],
                },
                "interval_seconds": {
                    "type": "integer",
                    "title": "巡检间隔（秒）",
                    "default": 60,
                    "minimum": 15,
                    "maximum": 3600,
                },
            },
        },
        "settings_check": {"enabled": True, "timeout_seconds": 10},
        "permissions": {
            "network_hosts": [],
            "local_data": True,
            "connections": [],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "system_alerts": True,
            "summary": [
                "在后台按间隔检查已配置的目标状态",
                "检测到异常或恢复时向你发送系统告警",
            ],
        },
    }
    monitor_src = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        \"\"\"Bidirectional concurrent NDJSON background monitor template for {plugin_id} (stdlib only).\"\"\"
        from __future__ import annotations

        from concurrent.futures import ThreadPoolExecutor
        import json
        import sys
        import threading
        import time
        from typing import Any

        ERR_PARSE = -32700
        ERR_INVALID_REQUEST = -32600
        ERR_METHOD_NOT_FOUND = -32601
        ERR_INTERNAL = -32603


        class _RpcWriter:
            def __init__(self, out_stream: Any) -> None:
                self._out = out_stream
                self._lock = threading.Lock()

            def send(self, frame: dict[str, Any]) -> None:
                raw = json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\\n"
                with self._lock:
                    self._out.write(raw)
                    self._out.flush()

            def reply(self, rid: Any, result: Any = None, error: tuple[int, str] | None = None) -> None:
                frame: dict[str, Any] = {{"jsonrpc": "2.0", "id": rid}}
                if error is not None:
                    frame["error"] = {{"code": error[0], "message": error[1]}}
                else:
                    frame["result"] = {{}} if result is None else result
                self.send(frame)

            def notify(self, method: str, params: dict[str, Any]) -> None:
                self.send({{"jsonrpc": "2.0", "method": method, "params": params}})


        class BackgroundMonitorServer:
            def __init__(self, writer: _RpcWriter) -> None:
                self.writer = writer
                self._lock = threading.RLock()
                self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="monitor-rpc")
                self._stop_event = threading.Event()
                self._worker: threading.Thread | None = None
                self.initialized = False
                self.config: dict[str, Any] = {{}}
                self._host_req_seq = 0
                self._pending_host: dict[str, tuple[threading.Event, dict[str, Any]]] = {{}}

            def call_host(self, method: str, params: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
                with self._lock:
                    self._host_req_seq += 1
                    rid = f"m-{{self._host_req_seq}}"
                    event = threading.Event()
                    box: dict[str, Any] = {{}}
                    self._pending_host[rid] = (event, box)
                self.writer.send({{"jsonrpc": "2.0", "id": rid, "method": method, "params": params}})
                if not event.wait(timeout=timeout):
                    with self._lock:
                        self._pending_host.pop(rid, None)
                    raise TimeoutError(f"host RPC {{method}} timed out")
                if "error" in box:
                    raise RuntimeError(str(box["error"]))
                res = box.get("result")
                return res if isinstance(res, dict) else {{}}

            def _monitor_loop(self) -> None:
                while not self._stop_event.is_set():
                    with self._lock:
                        targets = list(self.config.get("targets") or ())
                        interval = int(self.config.get("interval_seconds") or 60)
                    wait_sec = max(15, min(interval, 3600))
                    if not targets:
                        self._stop_event.wait(timeout=min(wait_sec, 60))
                        continue
                    self.writer.notify(
                        "plugin.status",
                        {{"state": "ok", "summary": f"正在巡检 {{len(targets)}} 个目标", "attention": False}},
                    )
                    self._stop_event.wait(timeout=wait_sec)

            def _start_worker(self) -> None:
                with self._lock:
                    if self._worker is not None and self._worker.is_alive():
                        return
                    self._worker = threading.Thread(target=self._monitor_loop, name="monitor-loop", daemon=True)
                    self._worker.start()

            def dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
                if method == "initialize":
                    with self._lock:
                        self.config = dict(params.get("config") or {{}}) if isinstance(params.get("config"), dict) else {{}}
                        self.initialized = True
                        targets = list(self.config.get("targets") or ())
                    summary = f"已配置 {{len(targets)}} 个巡检目标" if targets else "未配置巡检目标，待命中"
                    self.writer.notify("plugin.status", {{"state": "ok", "summary": summary, "attention": False}})
                    self._start_worker()
                    return {{"ok": True, "plugin_id": "{plugin_id}", "auth_state": "none"}}
                if not self.initialized:
                    raise PermissionError("plugin not initialized")
                if method == "ping":
                    return {{"ok": True}}
                if method == "settings.check":
                    return {{"ok": True, "message": "巡检配置正常"}}
                if method == "monitor.emit_sample":
                    sent = self.call_host(
                        "host.alert.send",
                        {{
                            "alert_id": f"{plugin_id}:sample",
                            "level": "warning",
                            "title": "样例巡检告警",
                            "summary": "演示向宿主发送告警并原地恢复",
                            "since": time.time(),
                        }},
                    )
                    delivery_id = str(sent.get("delivery_id") or "")
                    updated = (
                        self.call_host(
                            "host.alert.update",
                            {{"delivery_id": delivery_id, "level": "resolved", "summary": "样例目标已恢复"}},
                        )
                        if delivery_id
                        else {{"ok": False}}
                    )
                    return {{"ok": True, "sent": sent, "updated": updated}}
                raise KeyError(f"unsupported method: {{method}}")

            def _run_request(self, rid: Any, method: str, params: dict[str, Any]) -> None:
                try:
                    result = self.dispatch(method, params)
                except PermissionError as exc:
                    self.writer.reply(rid, error=(ERR_INVALID_REQUEST, str(exc)))
                except KeyError as exc:
                    self.writer.reply(rid, error=(ERR_METHOD_NOT_FOUND, str(exc)))
                except Exception as exc:  # noqa: BLE001
                    self.writer.reply(rid, error=(ERR_INTERNAL, str(exc)))
                else:
                    self.writer.reply(rid, result=result)

            def _handle_host_response(self, frame: dict[str, Any]) -> None:
                rid = str(frame.get("id"))
                with self._lock:
                    waiter = self._pending_host.pop(rid, None)
                if waiter is None:
                    return
                event, box = waiter
                if "error" in frame:
                    box["error"] = frame["error"]
                else:
                    box["result"] = frame.get("result")
                event.set()

            def _handle_notification(self, method: str, params: dict[str, Any]) -> None:
                if method == "shutdown":
                    self._stop_event.set()
                elif method == "config.update" and isinstance(params.get("config"), dict):
                    with self._lock:
                        self.config = dict(params["config"])

            def serve(self, in_stream: Any) -> int:
                try:
                    for raw in in_stream:
                        if self._stop_event.is_set():
                            break
                        text = raw.strip()
                        if not text:
                            continue
                        try:
                            frame = json.loads(text)
                        except ValueError:
                            self.writer.reply(None, error=(ERR_PARSE, "invalid json"))
                            continue
                        if not isinstance(frame, dict):
                            self.writer.reply(None, error=(ERR_INVALID_REQUEST, "invalid request"))
                            continue
                        if "method" not in frame and "id" in frame:
                            self._handle_host_response(frame)
                            continue
                        method = frame.get("method")
                        if not isinstance(method, str):
                            self.writer.reply(None, error=(ERR_INVALID_REQUEST, "invalid request"))
                            continue
                        params = frame.get("params") if isinstance(frame.get("params"), dict) else {{}}
                        if "id" not in frame or frame["id"] is None:
                            self._handle_notification(method, params)
                            continue
                        rid = frame["id"]
                        if method == "initialize" or not self.initialized:
                            self._run_request(rid, method, params)
                        else:
                            self._pool.submit(self._run_request, rid, method, params)
                finally:
                    self._stop_event.set()
                    if self._worker is not None:
                        self._worker.join(timeout=2.0)
                    self._pool.shutdown(wait=True, cancel_futures=False)
                return 0


        def main(argv: list[str] | None = None) -> int:
            args = list(sys.argv[1:] if argv is None else argv)
            if args and args[0] in ("-h", "--help"):
                sys.stdout.write("usage: monitor_main.py\\nBidirectional NDJSON background monitor server.\\n")
                return 0
            return BackgroundMonitorServer(_RpcWriter(sys.stdout)).serve(sys.stdin)


        if __name__ == "__main__":
            raise SystemExit(main())
        """)
    smoke = textwrap.dedent(f"""\
        \"\"\"Self-contained bidirectional NDJSON smoke tests for the {plugin_id} monitor plugin.\"\"\"
        from __future__ import annotations

        import json
        import subprocess
        import sys
        import unittest
        from pathlib import Path

        PLUGIN_DIR = Path(__file__).resolve().parents[1]


        class BackgroundMonitorSmokeTest(unittest.TestCase):
            def test_bidirectional_alert_and_graceful_shutdown(self) -> None:
                proc = subprocess.Popen(
                    [sys.executable, "-B", "-I", str(PLUGIN_DIR / "src" / "monitor_main.py")],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    bufsize=1,
                )
                assert proc.stdin is not None and proc.stdout is not None
                try:
                    def send(obj: dict) -> None:
                        proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\\n")
                        proc.stdin.flush()

                    send({{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {{"protocol": 1, "config": {{}}}}}})
                    init_reply = None
                    status_seen = False
                    while init_reply is None:
                        frame = json.loads(proc.stdout.readline())
                        if frame.get("method") == "plugin.status":
                            status_seen = True
                        elif frame.get("id") == 1:
                            init_reply = frame
                    self.assertTrue(status_seen)
                    self.assertTrue(init_reply["result"]["ok"])

                    send({{"jsonrpc": "2.0", "id": 2, "method": "monitor.emit_sample", "params": {{}}}})
                    seen_methods: list[str] = []
                    sample_reply = None
                    while sample_reply is None:
                        frame = json.loads(proc.stdout.readline())
                        if "method" in frame and "id" in frame:
                            seen_methods.append(frame["method"])
                            if frame["method"] == "host.alert.send":
                                send({{"jsonrpc": "2.0", "id": frame["id"], "result": {{"ok": True, "delivery_id": "dlv-1"}}}})
                            elif frame["method"] == "host.alert.update":
                                send({{"jsonrpc": "2.0", "id": frame["id"], "result": {{"ok": True}}}})
                        elif frame.get("id") == 2:
                            sample_reply = frame

                    self.assertEqual(seen_methods, ["host.alert.send", "host.alert.update"])
                    self.assertTrue(sample_reply["result"]["ok"])

                    send({{"jsonrpc": "2.0", "method": "shutdown", "params": {{}}}})
                    proc.stdin.close()
                    self.assertEqual(proc.wait(timeout=5), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=3)
                    for stream in (proc.stdin, proc.stdout, proc.stderr):
                        if stream is not None and not stream.closed:
                            stream.close()


        if __name__ == "__main__":
            unittest.main()
        """)
    return {
        "covey-plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        "src/monitor_main.py": monitor_src,
        "tests/test_smoke.py": smoke,
    }


def _readme_text(plugin_id: str, display: str, template: str) -> str:
    extra = ""
    if template == "acp-agent":
        extra = (
            "\n如需附带额度展示，可在 `covey-plugin.json` 的 `contributes` 下补充 "
            "`quota_source`（指向一个输出 JSON 快照或 `{\"status\": \"absent\"}` 的独立脚本）。\n"
        )
    elif template == "model-gateway":
        extra = (
            "\n`src/adapter.py` 演示短命令网关适配（`resolve` 只返回 `token_env` / `token_file`，不把密钥明文打到标准输出）；"
            "`src/quota.py` 演示未配置返回 `{\"status\": \"absent\"}` 与标准 `schema: 1` 快照。\n"
        )
    elif template == "background-monitor":
        extra = (
            "\n未配置 `targets` 时后台保持静默待命；检测到异常时调用 `host.alert.send`，恢复时调用 `host.alert.update` 原地更新。\n"
        )
    return textwrap.dedent(f"""\
        # {display}（`{plugin_id}`）

        模板类型：`{template}`。本目录完全自包含，不导入任何 Covey 核心或扩展模块，可独立测试与打包分发。

        ## 使用说明

        在 Covey 插件中心或命令行安装启用即可使用；如需修改配置，请在网页设置或对应配置文件中调整。{extra}
        ## 本地开发

        ```bash
        # 1. 静态校验清单、python -I 隔离、隐私与打包回环
        python3 -B bin/covey_plugins.py validate plugins/{plugin_id}

        # 2. 运行插件自带隔离单测
        python3 -B bin/covey_plugins.py test plugins/{plugin_id}

        # 3. 运行黑盒协议一致性校验
        python3 -B bin/covey_plugins.py test plugins/{plugin_id} --conformance

        # 4. 安装到本机数据根试跑（不改动源码仓）
        python3 -B bin/covey_plugins.py dev-install plugins/{plugin_id}
        ```

        ## 常见排障

        - 启动报导入错误：宿主以 `python -I` 启动，同目录模块请用 `importlib.util.spec_from_file_location` 或包相对导入。
        - 修改配置后不生效：确认 `settings_check` 返回 `{{"ok": true}}`，并查看 `python3 -B bin/covey_plugins.py logs {plugin_id}`。
        """)


def scaffold_plugin(
    plugin_id: str,
    template: str = "tool",
    target_parent: Path | None = None,
    name: str = "",
    force: bool = False,
    with_market_meta: bool = False,
) -> dict[str, Any]:
    """Create a self-contained Covey v1 plugin skeleton from one of the six built-in templates."""
    pid = str(plugin_id or "").strip()
    if not plugin_manifest.HYPHEN_PLUGIN_ID_RE.fullmatch(pid):
        raise ValueError(f"插件 ID 不合法（须为 2–32 位小写字母、数字和连字符，以字母或数字开头）: {plugin_id!r}")
    if template not in TEMPLATES:
        raise ValueError(f"不支持的模板类型 {template!r}，可选：{' / '.join(TEMPLATES)}")

    parent = (Path.cwd() / "plugins") if target_parent is None else Path(target_parent).expanduser().resolve()
    dest = parent / pid
    if dest.exists() and any(dest.iterdir()) and not force:
        raise ValueError(f"目标目录已存在且非空: {dest}（如需覆盖请加 --force）")

    display = _display_name(pid, name)
    builders = {
        "tool": _template_tool,
        "channel": _template_channel,
        "acp-agent": _template_acp_agent,
        "connector": _template_connector,
        "model-gateway": _template_model_gateway,
        "background-monitor": _template_background_monitor,
    }
    files = builders[template](pid, display)
    files["README.md"] = _readme_text(pid, display, template)
    if with_market_meta:
        files["market-meta.json"] = _market_meta_json(template)

    dest.mkdir(parents=True, exist_ok=True)
    for rel, content in sorted(files.items()):
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        if content.startswith("#!"):
            os.chmod(target, 0o755)
    return {
        "ok": True,
        "plugin_id": pid,
        "template": template,
        "path": str(dest),
        "files": sorted(files),
        "message": f"已按 {template} 模板创建插件 {pid}：{dest}（共 {len(files)} 个文件）",
    }


def _collect_pack_files(root: Path) -> list[tuple[Path, Path]]:
    collected: list[tuple[Path, Path]] = []
    total_bytes = 0
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        at_top = current == root
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith(".")
                             and not (at_top and d in SKIP_ROOT_DIRS))
        for dname in dirnames:
            if (current / dname).is_symlink():
                raise ValueError(f"插件目录禁止包含符号链接目录: {(current / dname).relative_to(root).as_posix()}")
        for fname in sorted(filenames):
            if fname.startswith(".") or Path(fname).suffix.lower() in SKIP_FILE_SUFFIXES or (at_top and fname in SKIP_ROOT_FILES):
                continue
            fpath = current / fname
            if fpath.is_symlink():
                raise ValueError(f"插件目录禁止包含符号链接文件: {fpath.relative_to(root).as_posix()}")
            if not fpath.is_file():
                raise ValueError(f"插件目录包含非法特殊节点: {fpath.relative_to(root).as_posix()}")
            size = fpath.stat().st_size
            total_bytes += size
            if total_bytes > plugin_market.MAX_UNPACKED_BYTES:
                raise ValueError(f"插件文件总大小超过上限 {plugin_market.MAX_UNPACKED_BYTES} 字节")
            collected.append((fpath, fpath.relative_to(root)))
            if len(collected) > plugin_market.MAX_ARCHIVE_MEMBERS:
                raise ValueError(f"插件文件数超过上限 {plugin_market.MAX_ARCHIVE_MEMBERS}")
    collected.sort(key=lambda pair: pair[1].as_posix())
    return collected


def _resolve_in_root(root: Path, raw: str) -> Path | None:
    if not raw or raw.startswith("${plugin_venv}/"):
        return None
    rel = raw[len("${plugin_dir}/"):] if raw.startswith("${plugin_dir}/") else raw
    candidate = (root / rel).resolve()
    return candidate if candidate.is_relative_to(root) else None


def _check_referenced_files(root: Path, manifest: plugin_manifest.Manifest) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    def require_rel_file(raw: str, label: str, require_exec: bool = False) -> None:
        if raw.startswith("${plugin_venv}/"):
            return
        candidate = _resolve_in_root(root, raw)
        if candidate is None or not candidate.is_file():
            errors.append(f"{label} 指向的文件不存在: {raw}")
            return
        if require_exec and not os.access(candidate, os.X_OK):
            errors.append(f"[V05] {label} 可执行文件缺少执行权限（chmod +x）: {raw}")

    if manifest.runtime is not None:
        rt = manifest.runtime
        if rt.requirements:
            require_rel_file(rt.requirements, "runtime.requirements")
        if rt.kind == "binary":
            require_rel_file(rt.entry[0], "runtime.entry", require_exec=True)
        elif rt.kind in ("python_venv", "node_cli"):
            script_arg = next((part for part in rt.entry[1:] if not part.startswith("-")), "") if rt.entry[0] in (
                "python", "python3", "node",
            ) else rt.entry[0]
            if script_arg and not script_arg.startswith("-"):
                require_rel_file(script_arg, "runtime.entry")

    contributes = manifest.contributes()
    decl = contributes.get("declarative") if isinstance(contributes.get("declarative"), dict) else {}
    total_skill_desc_bytes = 0
    for skill in decl.get("skills") or ():
        rel_path = str(skill.get("path", ""))
        skill_dir = (root / rel_path).resolve()
        skill_md = skill_dir / "SKILL.md"
        if not skill_dir.is_relative_to(root) or not skill_md.is_file():
            errors.append(f"技能 {skill.get('name')} 缺少 SKILL.md: {rel_path}")
            continue
        desc_limit = int(skill.get("description_bytes_max", plugin_manifest.MAX_SKILL_DESCRIPTION_BYTES))
        text = skill_md.read_text(encoding="utf-8", errors="replace")
        match = _FRONTMATTER_RE.match(text)
        if not match:
            warnings.append(f"技能 {skill.get('name')} 的 SKILL.md 缺少 YAML frontmatter")
        else:
            desc = plugin_store.extract_skill_description(match.group(1))
            if desc is None:
                warnings.append(f"[V02] 技能 {skill.get('name')} 的 SKILL.md frontmatter 缺少 description 字段")
            else:
                desc_bytes = len(desc.encode("utf-8"))
                total_skill_desc_bytes += desc_bytes
                if desc_bytes > desc_limit:
                    errors.append(f"[V02] 技能 {skill.get('name')} 描述达 {desc_bytes} B，超过上限 {desc_limit} B")
    if total_skill_desc_bytes > plugin_store.SKILL_BUDGET_WARN_BYTES:
        warnings.append(
            f"[V02] 插件全部技能描述总计 {total_skill_desc_bytes} B，超过预算警戒线 {plugin_store.SKILL_BUDGET_WARN_BYTES} B"
        )

    if manifest.acp_agent is not None:
        require_rel_file(manifest.acp_agent.entry, "contributes.acp_agent.entry")
        if manifest.acp_agent.models_command:
            require_rel_file(manifest.acp_agent.models_command[0], "contributes.acp_agent.models_command[0]")
    if manifest.quota_source is not None:
        require_rel_file(manifest.quota_source.command, "contributes.quota_source.command")
    for idx, gw in enumerate(manifest.model_gateways):
        if gw.adapter is not None:
            require_rel_file(gw.adapter.command, f"contributes.model_gateways[{idx}].adapter.command")
    if manifest.settings_check.command:
        require_rel_file(manifest.settings_check.command, "settings_check.command")
    for idx, server in enumerate(contributes.get("mcp_servers") or ()):
        if not isinstance(server, dict):
            continue
        if server.get("command"):
            require_rel_file(str(server["command"]), f"contributes.mcp_servers[{idx}].command")
        for a_idx, arg in enumerate(server.get("args") or ()):
            if isinstance(arg, str) and arg.startswith("${plugin_dir}/"):
                require_rel_file(arg, f"[V05] contributes.mcp_servers[{idx}].args[{a_idx}]")
        bad_env = [k for k in (server.get("env_keys") or ()) if k not in plugin_manifest.MCP_ENV_KEYS]
        if bad_env:
            errors.append(
                f"[V05] contributes.mcp_servers[{idx}].env_keys 包含未受支持的键: {', '.join(bad_env)}"
                f"（仅允许 {', '.join(plugin_manifest.MCP_ENV_KEYS)}）"
            )

    if not (root / "README.md").is_file():
        warnings.append("建议补充 README.md 说明插件用途、配置与排障方法")
    tests_dir = root / "tests"
    if not tests_dir.is_dir() or not list(tests_dir.glob("test_*.py")):
        warnings.append("建议在 tests/ 目录补充自包含单测（test_*.py）")
    return errors, warnings


def _provider_declared(provider: str, connections: tuple[str, ...]) -> bool:
    return any(entry == provider or entry.split(":", 1)[0] == provider for entry in connections)


def _check_permission_cross_refs(manifest: plugin_manifest.Manifest) -> list[str]:
    """V04: cross-check auth/channel/connector declarations against permissions."""
    errors: list[str] = []
    perms = manifest.permissions
    if manifest.auth is not None:
        steps = set(manifest.auth.supported_steps)
        if (steps & {"external_verify", "device_code"}) and not perms.network_hosts:
            errors.append("[V04] auth.supported_steps 包含 external_verify 或 device_code 时，permissions.network_hosts 不能为空")
        if manifest.auth.mode != "none" and manifest.auth.connection_provider:
            if not _provider_declared(manifest.auth.connection_provider, perms.connections):
                errors.append(
                    f"[V04] auth.connection_provider ({manifest.auth.connection_provider!r}) 未声明在 permissions.connections 中"
                )
        for idx, track in enumerate(manifest.auth.tracks):
            if track.connection_provider and not _provider_declared(track.connection_provider, perms.connections):
                errors.append(
                    f"[V04] auth.tracks[{idx}].connection_provider ({track.connection_provider!r}) 未声明在 permissions.connections 中"
                )
    contributes = manifest.contributes()
    for slot in ("channel", "connector"):
        section = contributes.get(slot)
        if not isinstance(section, dict):
            continue
        provider = str(section.get("connection_provider") or "").strip()
        if provider and not _provider_declared(provider, perms.connections):
            errors.append(
                f"[V04] contributes.{slot}.connection_provider ({provider!r}) 未声明在 permissions.connections 中"
            )
    return errors


def _check_legacy_migration(root: Path) -> list[str]:
    """V06: validate ``legacy-migration.json`` structure and path boundaries if present."""
    mig_file = root / plugin_migrate.PLUGIN_MIGRATION_FILE
    if not mig_file.is_file():
        return []
    try:
        plugin_migrate.validate_migration_file(mig_file)
    except ValueError as exc:
        return [f"[V06] {exc}"]
    return []


def _check_copy_taste(manifest: plugin_manifest.Manifest) -> list[str]:
    """V07: user-facing copy warnings (concise name, no runtime parentheticals, no boilerplate summaries)."""
    warnings: list[str] = []
    cjk_chars = sum(1 for ch in manifest.name if "\u4e00" <= ch <= "\u9fff")
    if len(manifest.name) > 20 or cjk_chars > 12:
        warnings.append(f"[V07] 插件名称 {manifest.name!r} 偏长（建议不超过 12 个汉字或 20 个字符）")
    if any(marker in manifest.description for marker in _RUNTIME_PAREN_MARKERS):
        warnings.append("[V07] 插件简介包含运行态括注（如“默认关闭/未配置时不运行”），请用一句话直说用途")
    for idx, line in enumerate(manifest.permissions.summary):
        if any(marker in line for marker in _BOILERPLATE_SUMMARY_MARKERS):
            warnings.append(f"[V07] permissions.summary[{idx}] 含模板套话，请直白写出实际权限影响")
    return warnings


def _is_locked_upstream_dir(current: Path, root: Path, filenames: list[str]) -> bool:
    """Return True for a vendored/locked upstream subdirectory (strictly below ``root``) carrying ``*.lock.json``."""
    return current != root and any(fname.endswith(".lock.json") for fname in filenames)


def _check_privacy_rules(root: Path, manifest: plugin_manifest.Manifest | None = None) -> list[str]:
    """V08: scan shippable plugin files with generic privacy rules, skipping root ``tests/`` and locked upstream dirs."""
    errors: list[str] = []
    allowed_ips = tuple(
        norm
        for host in (manifest.permissions.network_hosts if manifest is not None else ())
        if (norm := privacy_rules.normalize_ip(host)) is not None
    )
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        at_top = current == root
        if _is_locked_upstream_dir(current, root, filenames):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIR_NAMES and not d.startswith(".") and not (at_top and d in SKIP_ROOT_DIRS)
        )
        for fname in sorted(filenames):
            if fname.startswith(".") or Path(fname).suffix.lower() in _BINARY_SKIP_SUFFIXES:
                continue
            fpath = current / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            rel = fpath.relative_to(root).as_posix()
            try:
                text = fpath.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for lineno, rule in privacy_rules.scan_text(text, rel=rel, allowed_ips=allowed_ips):
                errors.append(f"[V08] {rel}:{lineno}: 命中通用隐私规则（{rule}）")
    return errors


def _is_acp_auth_code_node(node: ast.AST | None) -> bool:
    if isinstance(node, ast.Constant) and type(node.value) is int and node.value == _ACP_AUTH_CODE:
        return True
    return (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) is int
        and node.operand.value == -_ACP_AUTH_CODE
    )


def _literal_text_parts(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [part.value for part in node.values if isinstance(part, ast.Constant) and isinstance(part.value, str)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [*_literal_text_parts(node.left), *_literal_text_parts(node.right)]
    return []


def _check_acp_error_codes(root: Path, manifest: plugin_manifest.Manifest) -> tuple[list[str], list[str]]:
    """V11: catch ACP plugins abusing JSON-RPC -32000 (auth_required) for non-auth failures or mixing 429 into quota_notice."""
    if manifest.acp_agent is None:
        return [], []
    errors: list[str] = []
    warnings: list[str] = []

    for pattern in manifest.acp_agent.quota_notice:
        if _ACP_QUOTA_TRANSIENT_RE.search(pattern) and not _ACP_QUOTA_WORD_RE.search(pattern):
            warnings.append(
                f"[V11] contributes.acp_agent.quota_notice 包含瞬时限流规则 {pattern!r}，"
                "会把 HTTP 429 误归为额度用完并阻断自动重试，请移出 quota_notice"
            )

    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        at_top = current == root
        if _is_locked_upstream_dir(current, root, filenames):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIR_NAMES and not d.startswith(".") and not (at_top and d in SKIP_ROOT_DIRS)
        )
        for fname in sorted(filenames):
            if not fname.endswith(".py") or fname.startswith("."):
                continue
            fpath = current / fname
            rel = fpath.relative_to(root).as_posix()
            try:
                tree = ast.parse(fpath.read_text(encoding="utf-8"), filename=rel)
            except (OSError, UnicodeDecodeError, SyntaxError):
                continue

            auth_names: set[str] = set()
            for node in ast.walk(tree):
                names: list[str] = []
                value_node: ast.AST | None = None
                if isinstance(node, ast.Assign):
                    names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                    value_node = node.value
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    names = [node.target.id]
                    value_node = node.value
                if not names or not _is_acp_auth_code_node(value_node):
                    continue
                for var_name in names:
                    auth_names.add(var_name)
                    upper = var_name.upper()
                    if _ACP_MIXED_AUTH_SYMBOL_RE.search(upper) or not _ACP_AUTH_SYMBOL_RE.search(upper):
                        errors.append(
                            f"[V11] {rel}:{node.lineno}: 常量 {var_name} 将 -32000（ACP auth_required）用于非纯鉴权语义，"
                            "请仅保留给登录/鉴权失败（401/403），其他错误改用 -32603 或 -32001"
                        )

            for node in ast.walk(tree):
                texts: list[str] = []
                if isinstance(node, ast.Dict):
                    has_auth_code = False
                    for key, val in zip(node.keys, node.values):
                        if isinstance(key, ast.Constant) and key.value == "code":
                            if _is_acp_auth_code_node(val) or (isinstance(val, ast.Name) and val.id in auth_names):
                                has_auth_code = True
                        else:
                            texts.extend(_literal_text_parts(val))
                    if not has_auth_code:
                        continue
                elif isinstance(node, ast.Call):
                    has_auth_code = False
                    for arg in node.args:
                        if _is_acp_auth_code_node(arg) or (isinstance(arg, ast.Name) and arg.id in auth_names):
                            has_auth_code = True
                        else:
                            texts.extend(_literal_text_parts(arg))
                    for kw in node.keywords:
                        if _is_acp_auth_code_node(kw.value) or (isinstance(kw.value, ast.Name) and kw.value.id in auth_names):
                            has_auth_code = True
                        else:
                            texts.extend(_literal_text_parts(kw.value))
                    if not has_auth_code:
                        continue
                else:
                    continue
                joined = " ".join(part.strip() for part in texts if part.strip())
                if joined and _ACP_NON_AUTH_MSG_RE.search(joined) and not _ACP_AUTH_MSG_RE.search(joined):
                    snippet = joined[:48] + "…" if len(joined) > 48 else joined
                    errors.append(
                        f"[V11] {rel}:{node.lineno}: -32000（ACP auth_required）不能用于非鉴权错误（{snippet!r}），"
                        "请改用 -32603 或 -32001 以避免误判掉登录并阻断自动重试"
                    )
    return errors, warnings


def _check_version_sync(root: Path, manifest: plugin_manifest.Manifest) -> list[str]:
    """V09: verify top-level ``VERSION`` / ``__version__`` SemVer constants match ``covey-plugin.json``."""
    errors: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        at_top = current == root
        if _is_locked_upstream_dir(current, root, filenames):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIR_NAMES and not d.startswith(".") and not (at_top and d in SKIP_ROOT_DIRS)
        )
        for fname in sorted(filenames):
            if not fname.endswith(".py") or fname.startswith("."):
                continue
            fpath = current / fname
            rel = fpath.relative_to(root).as_posix()
            try:
                tree = ast.parse(fpath.read_text(encoding="utf-8"), filename=rel)
            except (OSError, UnicodeDecodeError, SyntaxError):
                continue
            for node in tree.body:
                names: list[str] = []
                value_node: ast.AST | None = None
                if isinstance(node, ast.Assign):
                    names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                    value_node = node.value
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    names = [node.target.id]
                    value_node = node.value
                if not isinstance(value_node, ast.Constant) or not isinstance(value_node.value, str):
                    continue
                val = value_node.value.strip()
                for var_name in names:
                    if var_name in ("VERSION", "__version__") and plugin_manifest.SEMVER_RE.fullmatch(val):
                        if val != manifest.version:
                            errors.append(
                                f"[V09] {rel}:{node.lineno}: 常量 {var_name}={val!r} 与清单版本 {manifest.version!r} 不一致"
                            )
    return errors


def _is_sys_path_setup(stmt: ast.AST) -> bool:
    for node in ast.walk(stmt):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in ("insert", "append"):
            continue
        owner = node.func.value
        if (isinstance(owner, ast.Attribute) and owner.attr == "path"
                and isinstance(owner.value, ast.Name) and owner.value.id == "sys"):
            return True
    return False


def _collect_isolated_py_targets(root: Path, manifest: plugin_manifest.Manifest) -> list[Path]:
    targets: set[Path] = set()

    def add_if_py(raw: str) -> None:
        resolved = _resolve_in_root(root, raw)
        if resolved is not None and resolved.is_file() and resolved.suffix == ".py":
            targets.add(resolved)

    if manifest.runtime is not None and manifest.runtime.kind == "python_venv":
        entry = manifest.runtime.entry
        script_arg = next((part for part in entry[1:] if not part.startswith("-")), "") if entry[0] in (
            "python", "python3",
        ) else entry[0]
        if script_arg:
            add_if_py(script_arg)
        for dirpath, dirnames, filenames in os.walk(root):
            current = Path(dirpath)
            at_top = current == root
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in SKIP_DIR_NAMES and not d.startswith(".") and not (at_top and d in SKIP_ROOT_DIRS)
            )
            for fname in sorted(filenames):
                if fname.endswith(".py") and not fname.startswith("."):
                    targets.add((current / fname).resolve())

    if manifest.settings_check.command:
        add_if_py(manifest.settings_check.command)
    if manifest.acp_agent is not None:
        add_if_py(manifest.acp_agent.entry)
        if manifest.acp_agent.models_command:
            add_if_py(manifest.acp_agent.models_command[0])
    if manifest.quota_source is not None:
        add_if_py(manifest.quota_source.command)
    for gw in manifest.model_gateways:
        if gw.adapter is not None:
            add_if_py(gw.adapter.command)
    for server in manifest.contributes().get("mcp_servers") or ():
        if not isinstance(server, dict):
            continue
        add_if_py(str(server.get("command") or ""))
        for arg in server.get("args") or ():
            if isinstance(arg, str):
                add_if_py(arg)
    return sorted(targets)


def _check_python_isolated_imports(root: Path, manifest: plugin_manifest.Manifest) -> list[str]:
    """V01: detect bare top-level sibling imports that crash under ``python -I`` isolated mode."""
    errors: list[str] = []
    for fpath in _collect_isolated_py_targets(root, manifest):
        parent = fpath.parent
        siblings = {
            p.stem for p in parent.glob("*.py")
            if p.name != fpath.name and p.stem != "__init__"
        } | {
            d.name for d in parent.iterdir()
            if d.is_dir() and not d.name.startswith(".") and (d / "__init__.py").is_file()
        }
        siblings -= sys.stdlib_module_names
        if not siblings:
            continue
        rel = fpath.relative_to(root).as_posix()
        try:
            tree = ast.parse(fpath.read_text(encoding="utf-8"), filename=rel)
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        sys_path_ready = False
        for stmt in tree.body:
            if _is_sys_path_setup(stmt):
                sys_path_ready = True
                continue
            if sys_path_ready:
                continue
            for node in ast.walk(stmt):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        if top in siblings:
                            errors.append(
                                f"[V01] {rel}:{node.lineno}: python -I 隔离模式下禁止裸导入同目录模块 {top!r}，"
                                "请改用 importlib.util.spec_from_file_location 或包相对导入"
                            )
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split(".", 1)[0]
                    if top in siblings:
                        errors.append(
                            f"[V01] {rel}:{node.lineno}: python -I 隔离模式下禁止裸导入同目录模块 {top!r}，"
                            "请改用 importlib.util.spec_from_file_location 或包相对导入"
                        )
    return errors


def _discover_local_and_sibling_packages(root: Path) -> tuple[set[str], set[str]]:
    local: set[str] = set()
    for base in (root, root / "src"):
        if not base.is_dir():
            continue
        for child in base.iterdir():
            if child.name.startswith(".") or child.name in SKIP_DIR_NAMES:
                continue
            if child.is_file() and child.suffix == ".py":
                local.add(child.stem)
            elif child.is_dir() and (child / "__init__.py").is_file():
                local.add(child.name)

    siblings: set[str] = set()
    candidate_roots: list[Path] = []
    if root.parent.name == "plugins":
        repo_guess = root.parent.parent
        candidate_roots.extend([repo_guess / "extensions", repo_guess])
    for ext_dir in extensions.search_path():
        candidate_roots.append(Path(ext_dir))
    for folder in candidate_roots:
        if not folder.is_dir():
            continue
        try:
            children = list(folder.iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_dir() and (child / "manifest.py").is_file() and extensions.PACKAGE_NAME.fullmatch(child.name):
                siblings.add(child.name)
    return local, siblings - local


def _check_ast_isolation(root: Path) -> list[str]:
    """Scan every Python file under ``root`` and forbid importing core, extensions or sibling plugins."""
    local_modules, sibling_extensions = _discover_local_and_sibling_packages(root)
    errors: list[str] = []

    def is_forbidden(mod: str) -> str:
        top = mod.split(".", 1)[0]
        if top in FORBIDDEN_IMPORT_ROOTS:
            return f"禁止导入核心或宿主模块 {mod!r}"
        if top == "plugins" and "plugins" not in local_modules:
            return f"禁止跨插件导入 {mod!r}"
        if top in sibling_extensions:
            return f"禁止导入传统扩展包 {mod!r}"
        return ""

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith("."))
        current = Path(dirpath)
        for fname in sorted(filenames):
            if not fname.endswith(".py") or fname.startswith("."):
                continue
            fpath = current / fname
            rel = fpath.relative_to(root).as_posix()
            depth = len(fpath.relative_to(root).parts) - 1
            try:
                source = fpath.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=rel)
            except (OSError, UnicodeDecodeError, SyntaxError) as exc:
                errors.append(f"{rel}: Python 语法或读取错误（{exc}）")
                continue

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        reason = is_forbidden(alias.name)
                        if reason:
                            errors.append(f"{rel}:{node.lineno}: {reason}")
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0 and node.level > depth + 1:
                        errors.append(f"{rel}:{node.lineno}: 相对导入越出插件根目录")
                    if node.module and node.level == 0:
                        reason = is_forbidden(node.module)
                        if reason:
                            errors.append(f"{rel}:{node.lineno}: {reason}")
                elif isinstance(node, ast.Call) and node.args:
                    first = node.args[0]
                    if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                        continue
                    func = node.func
                    is_dyn = (
                        (isinstance(func, ast.Name) and func.id == "__import__")
                        or (isinstance(func, ast.Attribute) and func.attr == "import_module")
                    )
                    if is_dyn:
                        reason = is_forbidden(first.value)
                        if reason:
                            errors.append(f"{rel}:{node.lineno}: 动态导入{reason}")
    return errors


def _pack_roundtrip_check(root: Path, manifest: plugin_manifest.Manifest) -> dict[str, Any]:
    """Pack ``root`` into a deterministic tar.gz in a temp directory, extract safely and verify 11-field match."""
    files = _collect_pack_files(root)
    top_folder = f"{manifest.id}-{manifest.version}"
    with tempfile.TemporaryDirectory(prefix="covey-validate-pack-") as tmp:
        archive_path = Path(tmp) / f"{top_folder}.tar.gz"
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
            for fpath, rel in files:
                raw = fpath.read_bytes()
                info = tarfile.TarInfo(name=f"{top_folder}/{rel.as_posix()}")
                info.size = len(raw)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mode = 0o755 if os.access(fpath, os.X_OK) else 0o644
                tf.addfile(info, io.BytesIO(raw))

        gz_buf = io.BytesIO()
        with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, compresslevel=9, mtime=0) as gz:
            gz.write(tar_buf.getvalue())
        archive_bytes = gz_buf.getvalue()
        if len(archive_bytes) > plugin_market.MAX_PACKAGE_BYTES:
            raise ValueError(f"打包后压缩包大小超过上限 {plugin_market.MAX_PACKAGE_BYTES} 字节")
        archive_path.write_bytes(archive_bytes)

        unpacked_dir = plugin_market.safe_extract_archive(archive_path, Path(tmp) / "unpacked")
        unpacked_manifest = plugin_manifest.load_manifest(unpacked_dir, allow_core_hook=False)
        mismatches = plugin_manifest.manifest_matches_index(unpacked_manifest, manifest)
        if mismatches:
            raise ValueError("打包回环清单不一致: " + "；".join(mismatches))
        return {
            "sha256": hashlib.sha256(archive_bytes).hexdigest(),
            "size_bytes": len(archive_bytes),
            "file_count": len(files),
        }


def validate_plugin(plugin_dir: Path, covey_version: str = plugin_manifest.DEFAULT_COVEY_VERSION) -> dict[str, Any]:
    """Validate a v1 plugin directory against V01-V09 static checks, AST isolation and pack round-trip."""
    root = Path(plugin_dir).expanduser().resolve()
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []

    if not root.is_dir():
        msg = f"插件目录不存在: {plugin_dir}"
        return {
            "ok": False,
            "plugin_id": "",
            "version": "",
            "path": str(root),
            "checks": [{"name": "manifest", "ok": False, "detail": msg}],
            "errors": [msg],
            "warnings": [],
            "package": None,
            "message": msg,
        }

    manifest: plugin_manifest.Manifest | None = None
    try:
        manifest = plugin_manifest.load_manifest(root, allow_core_hook=False)
        compat_issues = [*plugin_manifest.check_compatibility(manifest, covey_version=covey_version),
                         *gateways.manifest_problems(manifest)]
        warnings.extend(manifest.warnings)
        if compat_issues:
            errors.extend(compat_issues)
            checks.append({"name": "manifest", "ok": False, "detail": "；".join(compat_issues)})
        else:
            checks.append({"name": "manifest", "ok": True, "detail": f"{manifest.id} v{manifest.version}"})
    except plugin_manifest.ManifestError as exc:
        errors.append(f"清单校验未通过: {exc}")
        checks.append({"name": "manifest", "ok": False, "detail": str(exc)})

    if manifest is not None:
        file_errors, file_warnings = _check_referenced_files(root, manifest)
        errors.extend(file_errors)
        warnings.extend(file_warnings)
        checks.append({
            "name": "files",
            "ok": not file_errors,
            "detail": "引用文件与技能描述预算正常" if not file_errors else f"发现 {len(file_errors)} 处缺失、权限或超限",
        })

        perm_errors = _check_permission_cross_refs(manifest)
        errors.extend(perm_errors)
        checks.append({
            "name": "permissions_cross_ref",
            "ok": not perm_errors,
            "detail": "权限与能力交叉引用一致" if not perm_errors else f"发现 {len(perm_errors)} 处权限漏配",
        })

        iso_errors = _check_python_isolated_imports(root, manifest)
        errors.extend(iso_errors)
        checks.append({
            "name": "python_isolated_imports",
            "ok": not iso_errors,
            "detail": "未发现 python -I 同目录裸导入" if not iso_errors else f"发现 {len(iso_errors)} 处隔离导入问题",
        })

        ver_errors = _check_version_sync(root, manifest)
        errors.extend(ver_errors)
        checks.append({
            "name": "version_sync",
            "ok": not ver_errors,
            "detail": "源码版本常量与清单一致" if not ver_errors else f"发现 {len(ver_errors)} 处版本号不一致",
        })

        if manifest.acp_agent is not None:
            acp_errors, acp_warnings = _check_acp_error_codes(root, manifest)
            errors.extend(acp_errors)
            warnings.extend(acp_warnings)
            checks.append({
                "name": "acp_error_codes",
                "ok": not acp_errors,
                "detail": "ACP 错误码语义与 -32000 边界正常" if not acp_errors else f"发现 {len(acp_errors)} 处 -32000 滥用",
            })

        warnings.extend(_check_copy_taste(manifest))

    mig_errors = _check_legacy_migration(root)
    errors.extend(mig_errors)
    if (root / plugin_migrate.PLUGIN_MIGRATION_FILE).is_file():
        checks.append({
            "name": "legacy_migration",
            "ok": not mig_errors,
            "detail": "legacy-migration.json 结构与边界正常" if not mig_errors else f"发现 {len(mig_errors)} 处迁移声明错误",
        })

    ast_errors = _check_ast_isolation(root)
    errors.extend(ast_errors)
    checks.append({
        "name": "ast_isolation",
        "ok": not ast_errors,
        "detail": "未发现核心/扩展反向导入" if not ast_errors else f"发现 {len(ast_errors)} 处隔离违规",
    })

    priv_errors = _check_privacy_rules(root, manifest)
    errors.extend(priv_errors)
    checks.append({
        "name": "privacy",
        "ok": not priv_errors,
        "detail": "通用隐私扫描通过" if not priv_errors else f"发现 {len(priv_errors)} 处隐私命中",
    })

    package_info: dict[str, Any] | None = None
    if manifest is not None:
        try:
            package_info = _pack_roundtrip_check(root, manifest)
            checks.append({
                "name": "pack_roundtrip",
                "ok": True,
                "detail": f"{package_info['file_count']} 文件，{package_info['size_bytes']} B，sha256={package_info['sha256'][:12]}…",
            })
        except (ValueError, OSError, plugin_market.MarketError, plugin_manifest.ManifestError) as exc:
            errors.append(f"打包回环自检未通过: {exc}")
            checks.append({"name": "pack_roundtrip", "ok": False, "detail": str(exc)})

    ok = not errors
    pid = manifest.id if manifest is not None else root.name
    version = manifest.version if manifest is not None else ""
    lines = [
        f"校验{'通过' if ok else '未通过'}：{pid}" + (f" v{version}" if version else "") + f" ({root})",
        *[f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['name']}: {c['detail']}" for c in checks],
    ]
    if errors:
        lines.append("错误：")
        lines.extend(f"  - {err}" for err in errors)
    if warnings:
        lines.append("提示：")
        lines.extend(f"  - {warn}" for warn in warnings)
    return {
        "ok": ok,
        "plugin_id": pid,
        "version": version,
        "path": str(root),
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
        "package": package_info,
        "message": "\n".join(lines),
    }


def _subprocess_argv(root: Path, manifest: plugin_manifest.Manifest) -> list[str]:
    assert manifest.runtime is not None
    rt = manifest.runtime
    entry = list(rt.entry)
    if rt.kind == "python_venv":
        argv = [sys.executable, "-B", "-I", *entry[1:]] if entry[0] in ("python", "python3") else [sys.executable, "-B", "-I", *entry]
        # Avoid duplicate -I while keeping -B and -I right after the interpreter.
        deduped = [argv[0], "-B", "-I", *[arg for arg in argv[1:] if arg not in ("-B", "-I")]]
        return deduped
    if rt.kind == "binary":
        return [str((root / entry[0]).resolve()), *entry[1:]]
    if rt.kind == "node_cli":
        node_bin = shutil.which("node") or "node"
        return [node_bin, *entry[1:]] if entry[0] == "node" else [node_bin, *entry]
    raise ValueError(f"不支持黑盒拉起的载体类型: {rt.kind}")


def _run_subprocess_conformance(root: Path, manifest: plugin_manifest.Manifest, timeout: float) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    argv = _subprocess_argv(root, manifest)
    with tempfile.TemporaryDirectory(prefix="covey-conformance-") as tmp:
        tmp_path = Path(tmp)
        data_dir = tmp_path / "data"
        private_home = tmp_path / "home"
        child_env = plugin_rpc.build_plugin_env(manifest.id, manifest.version, root, data_dir, private_home)
        proc = spawn_process(
            argv,
            cwd=str(root),
            env=child_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        out_q: queue.Queue[str | None] = queue.Queue()
        stderr_buf: list[str] = []

        def _pump_out() -> None:
            try:
                for line in proc.stdout:
                    out_q.put(line)
            finally:
                out_q.put(None)

        def _pump_err() -> None:
            for line in proc.stderr:
                if len(stderr_buf) < 40:
                    stderr_buf.append(line.rstrip())

        t_out = threading.Thread(target=_pump_out, name="conformance-out", daemon=True)
        t_err = threading.Thread(target=_pump_err, name="conformance-err", daemon=True)
        t_out.start()
        t_err.start()

        def write_raw(raw_line: str) -> None:
            proc.stdin.write(raw_line)
            proc.stdin.flush()

        def read_matching(expected_ids: set[Any], wait_sec: float) -> dict[Any, dict[str, Any]]:
            deadline = time.monotonic() + wait_sec
            found: dict[Any, dict[str, Any]] = {}
            while len(found) < len(expected_ids):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    line = out_q.get(timeout=remaining)
                except queue.Empty:
                    break
                if line is None:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    frame = json.loads(stripped)
                except ValueError:
                    continue
                if not isinstance(frame, dict):
                    continue
                if "method" in frame and ("id" not in frame or frame["id"] is None):
                    continue
                fid = frame.get("id")
                if fid in expected_ids and fid not in found:
                    found[fid] = frame
            return found

        try:
            # 1. Pre-init guard: ping before initialize must be rejected with an error frame.
            write_raw(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}) + "\n")
            pre = read_matching({1}, min(timeout, 5.0)).get(1)
            pre_ok = isinstance(pre, dict) and isinstance(pre.get("error"), dict)
            checks.append({
                "name": "pre_init_guard",
                "ok": pre_ok,
                "detail": "握手前请求被正确拒绝" if pre_ok else f"握手前未拒绝请求: {pre!r}",
            })

            # 2. Mandatory initialize handshake returning {"ok": true, ...}.
            write_raw(
                json.dumps({
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "initialize",
                    "params": {
                        "protocol": plugin_rpc.PROTOCOL_VERSION,
                        "plugin_id": manifest.id,
                        "version": manifest.version,
                        "data_dir": str(data_dir.resolve()),
                        "config": {},
                        "secrets": {},
                        "connections": {},
                    },
                }) + "\n"
            )
            init_rep = read_matching({2}, min(timeout, 10.0)).get(2)
            init_ok = isinstance(init_rep, dict) and isinstance(init_rep.get("result"), dict) and init_rep["result"].get("ok") is True
            checks.append({
                "name": "initialize",
                "ok": init_ok,
                "detail": "initialize 握手返回 ok=true" if init_ok else f"initialize 异常: {init_rep!r}",
            })

            # 3. Malformed JSON -> -32700, unknown method -> -32601.
            write_raw("{not-valid-json\n")
            parse_rep = read_matching({None}, min(timeout, 5.0)).get(None)
            parse_ok = isinstance(parse_rep, dict) and isinstance(parse_rep.get("error"), dict) and parse_rep["error"].get("code") == plugin_rpc.ERR_PARSE

            write_raw(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "__conformance_unknown__", "params": {}}) + "\n")
            unknown_rep = read_matching({3}, min(timeout, 5.0)).get(3)
            unknown_ok = (
                isinstance(unknown_rep, dict)
                and isinstance(unknown_rep.get("error"), dict)
                and unknown_rep["error"].get("code") == plugin_rpc.ERR_METHOD_NOT_FOUND
            )
            checks.append({
                "name": "error_codes",
                "ok": parse_ok and unknown_ok,
                "detail": "畸形 JSON 返回 -32700 且未知方法返回 -32601"
                if (parse_ok and unknown_ok)
                else f"错码不符: parse={parse_rep!r}, unknown={unknown_rep!r}",
            })

            # 4. Channel tri-state SendResult contract.
            if "channel" in manifest.slots:
                write_raw(
                    json.dumps({
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "channel.send",
                        "params": {"ref": "conformance-dry-1", "target": {}, "message": {"text": ""}},
                    }) + "\n"
                )
                send_rep = read_matching({4}, min(timeout, 5.0)).get(4)
                send_ok = False
                if isinstance(send_rep, dict):
                    if isinstance(send_rep.get("error"), dict) and isinstance(send_rep["error"].get("code"), int):
                        send_ok = True
                    elif isinstance(send_rep.get("result"), dict) and send_rep["result"].get("outcome") in _SEND_OUTCOMES:
                        send_ok = True
                checks.append({
                    "name": "channel_send_tristate",
                    "ok": send_ok,
                    "detail": "channel.send 返回合法三态 outcome 或标准 RPC 错码"
                    if send_ok
                    else f"channel.send 缺少合法三态 outcome: {send_rep!r}",
                })

            # 5. Two concurrent pings must both reply within 2 seconds.
            t0 = time.monotonic()
            write_raw(
                json.dumps({"jsonrpc": "2.0", "id": 5, "method": "ping", "params": {}}) + "\n"
                + json.dumps({"jsonrpc": "2.0", "id": 6, "method": "ping", "params": {}}) + "\n"
            )
            pings = read_matching({5, 6}, 2.0)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            ping_ok = (
                len(pings) == 2
                and all(isinstance(pings[k].get("result"), dict) and pings[k]["result"].get("ok") is True for k in (5, 6))
            )
            checks.append({
                "name": "concurrent_ping",
                "ok": ping_ok,
                "detail": f"2 路并发 ping 在 {elapsed_ms} ms 内全部回包"
                if ping_ok
                else f"2 路并发 ping 未在 2 秒内全部回包: {pings!r}",
            })

            # 6. Shutdown notification + EOF must exit with code 0 within 5 seconds.
            write_raw(json.dumps({"jsonrpc": "2.0", "method": "shutdown", "params": {}}) + "\n")
            proc.stdin.close()
            try:
                rc = proc.wait(timeout=5.0)
                shut_ok = rc == 0
                shut_detail = "shutdown + EOF 在 5 秒内以退出码 0 退出" if shut_ok else f"优雅退出码异常: {rc}"
            except subprocess.TimeoutExpired:
                shut_ok = False
                shut_detail = "发送 shutdown + EOF 后超过 5 秒仍未退出"
            checks.append({"name": "graceful_shutdown", "ok": shut_ok, "detail": shut_detail})
        finally:
            try:
                if proc.stdin is not None and not proc.stdin.closed:
                    proc.stdin.close()
            except OSError:
                pass
            if proc.poll() is None:
                kill_group(proc.pid)
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    pass
            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream is not None and not stream.closed:
                        stream.close()
                except OSError:
                    pass
    return checks


def _run_declarative_conformance(root: Path, manifest: plugin_manifest.Manifest, timeout: float) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    clean_env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TZ")}

    def run_cmd(raw_cmd: str, extra_args: list[str], stdin_text: str = "") -> subprocess.CompletedProcess[str]:
        argv = list(plugin_manifest.resolve_plugin_command(raw_cmd, tuple(extra_args), root, None))
        if argv[0] == sys.executable:
            argv = [sys.executable, "-B", "-I", *[a for a in argv[1:] if a not in ("-B", "-I")]]
        return subprocess.run(
            argv,
            cwd=str(root),
            env=clean_env,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    if manifest.settings_check.command:
        done = run_cmd(
            manifest.settings_check.command,
            list(manifest.settings_check.args),
            stdin_text=json.dumps({"config": {}, "secrets": {}}),
        )
        ok = False
        try:
            data = json.loads(done.stdout)
            ok = done.returncode == 0 and isinstance(data, dict) and isinstance(data.get("ok"), bool)
        except ValueError:
            ok = False
        checks.append({
            "name": "settings_check_command",
            "ok": ok,
            "detail": "配置校验短命令返回合法 JSON" if ok else f"配置校验命令异常: rc={done.returncode} out={done.stdout!r}",
        })

    if manifest.acp_agent is not None:
        if manifest.acp_agent.models_command:
            done = run_cmd(manifest.acp_agent.models_command[0], list(manifest.acp_agent.models_command[1:]))
            ok = False
            try:
                data = json.loads(done.stdout)
                ok = done.returncode == 0 and isinstance(data, dict) and isinstance(data.get("models"), list)
            except ValueError:
                ok = False
            checks.append({
                "name": "acp_models_command",
                "ok": ok,
                "detail": "ACP 模型列举返回合法 models 列表" if ok else f"ACP 模型列举异常: rc={done.returncode}",
            })
        payload = "\n".join([
            "{not-json",
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "__conformance_unknown__", "params": {}}),
        ]) + "\n"
        done = run_cmd(manifest.acp_agent.entry, list(manifest.acp_agent.args), stdin_text=payload)
        replies = []
        for line in done.stdout.splitlines():
            if line.strip():
                try:
                    replies.append(json.loads(line))
                except ValueError:
                    pass
        ok = (
            done.returncode == 0
            and any(r.get("id") is None and isinstance(r.get("error"), dict) and r["error"].get("code") == -32700 for r in replies)
            and any(r.get("id") == 1 and isinstance(r.get("result"), dict) for r in replies)
            and any(r.get("id") == 2 and isinstance(r.get("error"), dict) and r["error"].get("code") == -32601 for r in replies)
        )
        checks.append({
            "name": "acp_stdio_protocol",
            "ok": ok,
            "detail": "ACP stdio 握手、-32700 与 -32601 均正常" if ok else f"ACP stdio 协议不符: {replies!r}",
        })

    for gw in manifest.model_gateways:
        if gw.adapter is None:
            continue
        supports = set(gw.adapter.supports)
        if "resolve" in supports:
            done = run_cmd(gw.adapter.command, [*gw.adapter.args, "resolve", "--protocol", "anthropic-messages"])
            ok = False
            try:
                data = json.loads(done.stdout)
                ok = done.returncode == 0 and isinstance(data, dict)
            except ValueError:
                ok = False
            checks.append({
                "name": f"gateway_{gw.id}_resolve",
                "ok": ok,
                "detail": f"网关 {gw.id} resolve 返回合法 JSON" if ok else f"网关 {gw.id} resolve 异常: rc={done.returncode}",
            })
        if "ensure_ready" in supports:
            done = run_cmd(gw.adapter.command, [*gw.adapter.args, "ensure-ready"])
            ok = False
            try:
                data = json.loads(done.stdout)
                ok = done.returncode == 0 and isinstance(data, dict) and isinstance(data.get("ok"), bool)
            except ValueError:
                ok = False
            checks.append({
                "name": f"gateway_{gw.id}_ensure_ready",
                "ok": ok,
                "detail": f"网关 {gw.id} ensure-ready 返回合法 JSON" if ok else f"网关 {gw.id} ensure-ready 异常",
            })
        if "discover_models" in supports:
            done = run_cmd(gw.adapter.command, [*gw.adapter.args, "discover"])
            ok = False
            try:
                data = json.loads(done.stdout)
                ok = done.returncode == 0 and isinstance(data, dict) and isinstance(data.get("rows"), list)
            except ValueError:
                ok = False
            checks.append({
                "name": f"gateway_{gw.id}_discover",
                "ok": ok,
                "detail": f"网关 {gw.id} discover 返回合法 rows 列表" if ok else f"网关 {gw.id} discover 异常",
            })

    if manifest.quota_source is not None:
        done = run_cmd(manifest.quota_source.command, list(manifest.quota_source.args))
        ok = False
        try:
            data = json.loads(done.stdout)
            ok = done.returncode == 0 and isinstance(data, dict) and ("status" in data or "schema" in data)
        except ValueError:
            ok = False
        checks.append({
            "name": "quota_source_probe",
            "ok": ok,
            "detail": "额度探针返回合法 JSON 快照或 absent 状态" if ok else f"额度探针返回异常: rc={done.returncode}",
        })

    if not checks:
        checks.append({"name": "declarative_static", "ok": True, "detail": "纯静态声明插件，无需子进程一致性探活"})
    return checks


def run_conformance_checks(plugin_dir: Path, timeout: float = 15.0) -> dict[str, Any]:
    """V10: black-box protocol conformance checks for subprocess and declarative Covey v1 plugins."""
    root = Path(plugin_dir).expanduser().resolve()
    if not root.is_dir():
        msg = f"插件目录不存在: {plugin_dir}"
        return {"ok": False, "plugin_id": "", "path": str(root), "checks": [], "errors": [msg], "message": msg}
    try:
        manifest = plugin_manifest.load_manifest(root, allow_core_hook=False)
    except plugin_manifest.ManifestError as exc:
        msg = f"清单无法解析，无法运行一致性校验: {exc}"
        return {"ok": False, "plugin_id": root.name, "path": str(root), "checks": [], "errors": [msg], "message": msg}

    started = time.monotonic()
    if manifest.runtime is not None and manifest.runtime.kind != "core_hook":
        checks = _run_subprocess_conformance(root, manifest, timeout=timeout)
    else:
        checks = _run_declarative_conformance(root, manifest, timeout=timeout)

    elapsed = int((time.monotonic() - started) * 1000)
    errors = [f"{c['name']}: {c['detail']}" for c in checks if not c["ok"]]
    ok = not errors
    lines = [
        f"协议一致性校验{'通过' if ok else '未通过'}：{manifest.id} v{manifest.version}（{len(checks)} 项，耗时 {elapsed} ms）",
        *[f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['name']}: {c['detail']}" for c in checks],
    ]
    return {
        "ok": ok,
        "plugin_id": manifest.id,
        "version": manifest.version,
        "path": str(root),
        "duration_ms": elapsed,
        "checks": checks,
        "errors": errors,
        "message": "\n".join(lines),
    }


def run_plugin_tests(plugin_dir: Path, timeout: int = 120) -> dict[str, Any]:
    """Discover and execute a plugin's self-contained ``tests/test_*.py`` suite under ``python -I``."""
    root = Path(plugin_dir).expanduser().resolve()
    if not root.is_dir():
        msg = f"插件目录不存在: {plugin_dir}"
        return {"ok": False, "plugin_id": "", "path": str(root), "returncode": 1, "output": "", "message": msg}
    manifest_file = root / plugin_manifest.MANIFEST_FILENAME
    plugin_id = root.name
    if manifest_file.is_file():
        manifest = plugin_manifest.load_manifest(root, allow_core_hook=False)
        plugin_id = manifest.id

    tests_dir = root / "tests"
    test_files = sorted(p.relative_to(root).as_posix() for p in tests_dir.glob("test_*.py")) if tests_dir.is_dir() else []
    if not test_files:
        msg = f"插件 {plugin_id} 未找到可执行的单测文件（期望 {tests_dir}/test_*.py）"
        return {
            "ok": False,
            "plugin_id": plugin_id,
            "path": str(root),
            "tests_dir": str(tests_dir),
            "test_files": [],
            "returncode": 1,
            "duration_ms": 0,
            "output": "",
            "message": msg,
        }

    # Isolate from host PYTHONPATH and COVEY_* env so plugin tests stay genuinely self-contained.
    clean_env: dict[str, str] = {}
    path_val = os.environ.get("PATH")
    if path_val is not None:
        clean_env["PATH"] = path_val
    home_val = os.environ.get("HOME")
    if home_val is not None:
        clean_env["HOME"] = home_val
    started = time.monotonic()
    try:
        done = subprocess.run(
            [sys.executable, "-B", "-I", "-m", "unittest", "discover", "-s", str(tests_dir), "-p", "test_*.py", "-v"],
            cwd=str(root),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        msg = f"插件 {plugin_id} 单测超时（>{timeout}s）"
        return {
            "ok": False,
            "plugin_id": plugin_id,
            "path": str(root),
            "tests_dir": str(tests_dir),
            "test_files": test_files,
            "returncode": 124,
            "duration_ms": elapsed,
            "output": str(exc.stdout or "") + str(exc.stderr or ""),
            "message": msg,
        }

    elapsed = int((time.monotonic() - started) * 1000)
    combined = ((done.stdout or "") + ("\n" if done.stdout and done.stderr else "") + (done.stderr or "")).strip()
    ok = done.returncode == 0
    header = f"插件 {plugin_id} 单测{'通过' if ok else '未通过'}（{len(test_files)} 个文件，耗时 {elapsed} ms）"
    return {
        "ok": ok,
        "plugin_id": plugin_id,
        "path": str(root),
        "tests_dir": str(tests_dir),
        "test_files": test_files,
        "returncode": done.returncode,
        "duration_ms": elapsed,
        "output": combined,
        "message": f"{header}\n{combined}" if combined else header,
    }


def dev_install_plugin(
    paths: plugin_store.PluginPaths,
    plugin_dir: Path,
    dry_run: bool = False,
    install_deps: bool = True,
) -> dict[str, Any]:
    """Validate a local plugin directory and install it into the local data home without mutating the source repo."""
    root = Path(plugin_dir).expanduser().resolve()
    validation = validate_plugin(root)
    if not validation["ok"]:
        return {
            "ok": False,
            "plugin_id": validation["plugin_id"],
            "path": str(root),
            "validation": validation,
            "message": f"本地安装前校验未通过，未改动数据根：\n{validation['message']}",
        }

    plan = plugin_market.preview_install(paths, str(root))
    if dry_run:
        shutil.rmtree(paths.staging_dir / plan["plan_id"], ignore_errors=True)
        return {
            "ok": True,
            "dry_run": True,
            "plugin_id": plan["plugin_id"],
            "version": plan["version"],
            "validation": validation,
            "plan": plan,
            "message": f"预览本地安装：{plan['name']} ({plan['plugin_id']}) v{plan['version']}（校验通过，未落盘）",
        }

    done = plugin_market.commit_install(
        paths,
        plan["plan_id"],
        plan["plan_hash"],
        risk_acknowledged=True,
        enable_after=True,
        install_deps=install_deps,
    )
    installed_dir = paths.plugin_version_dir(done["plugin_id"], done["version"])
    next_hint = "（请运行 login 完成账号登录）" if done.get("next_action") == "auth" else "（已启用，源仓库未改动）"
    return {
        "ok": True,
        "plugin_id": done["plugin_id"],
        "version": done["version"],
        "installed_dir": str(installed_dir),
        "source": done["record"].get("source", "local"),
        "origin_market_id": done.get("origin_market_id", ""),
        "validation": validation,
        "record": done["record"],
        "next_action": done.get("next_action", ""),
        "message": f"已本地安装 {done['plugin_id']} v{done['version']} 到 {installed_dir}{next_hint}",
    }
