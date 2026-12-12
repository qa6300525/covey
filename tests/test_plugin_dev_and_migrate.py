"""Tests for plugin developer workflow (new/validate/test/dev-install) and legacy migration (migrate-legacy)."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from support import REPO
from covey.core import plugin_store
from covey.service import plugin_dev, plugin_migrate, plugins


class PluginDevWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data_home = self.root / "data"
        self.paths = plugin_store.resolve_paths(data_home=self.data_home)

    def test_all_four_templates_scaffold_validate_and_pass_isolated_tests(self) -> None:
        for template in plugin_dev.TEMPLATES:
            pid = f"demo-{template}"
            with self.subTest(template=template):
                created = plugin_dev.scaffold_plugin(pid, template=template, target_parent=self.root / "plugins")
                self.assertTrue(created["ok"])
                plugin_dir = Path(created["path"])
                self.assertTrue((plugin_dir / "covey-plugin.json").is_file())
                self.assertTrue((plugin_dir / "README.md").is_file())
                self.assertTrue((plugin_dir / "tests" / "test_smoke.py").is_file())

                validated = plugin_dev.validate_plugin(plugin_dir)
                self.assertTrue(validated["ok"], validated)
                self.assertEqual(validated["errors"], [])
                self.assertEqual(validated["warnings"], [], validated["warnings"])
                self.assertIsNotNone(validated["package"])
                self.assertGreater(validated["package"]["size_bytes"], 0)

                tested = plugin_dev.run_plugin_tests(plugin_dir)
                self.assertTrue(tested["ok"], tested["output"])
                self.assertEqual(tested["returncode"], 0)

                conformance = plugin_dev.run_conformance_checks(plugin_dir)
                self.assertTrue(conformance["ok"], conformance["message"])

    def test_scaffold_rejects_bad_id_and_refuses_overwrite_without_force(self) -> None:
        with self.assertRaisesRegex(ValueError, "插件 ID 不合法"):
            plugin_dev.scaffold_plugin("Bad_ID", target_parent=self.root)
        with self.assertRaisesRegex(ValueError, "不支持的模板"):
            plugin_dev.scaffold_plugin("demo-ok", template="unknown", target_parent=self.root)

        created = plugin_dev.scaffold_plugin("demo-tool", template="tool", target_parent=self.root)
        with self.assertRaisesRegex(ValueError, "已存在且非空"):
            plugin_dev.scaffold_plugin("demo-tool", template="tool", target_parent=self.root)
        overwritten = plugin_dev.scaffold_plugin("demo-tool", template="connector", target_parent=self.root, force=True)
        self.assertTrue(overwritten["ok"])
        self.assertEqual(Path(overwritten["path"]), Path(created["path"]))

    def test_validate_catches_core_extension_and_cross_plugin_imports_and_symlinks(self) -> None:
        repo_sim = self.root / "repo"
        sibling_ext = repo_sim / "extensions" / "host_only_ext"
        sibling_ext.mkdir(parents=True)
        (sibling_ext / "manifest.py").write_text("HARNESSES = {}\n", encoding="utf-8")

        created = plugin_dev.scaffold_plugin("bad-imports", template="tool", target_parent=repo_sim / "plugins")
        pdir = Path(created["path"])
        # Same-named local helper must remain allowed.
        (pdir / "src" / "local_helper.py").write_text("VALUE = 1\n", encoding="utf-8")
        (pdir / "src" / "violations.py").write_text(
            "import covey\n"
            "from covey.core import paths\n"
            "import extensions\n"
            "import host_only_ext\n"
            "from plugins.other_plugin import helper\n"
            "import importlib\n"
            "importlib.import_module('covey.core.env')\n"
            "__import__('covey.service.plugins')\n"
            "from ...outside import secret\n"
            "import local_helper\n",
            encoding="utf-8",
        )
        res = plugin_dev.validate_plugin(pdir)
        self.assertFalse(res["ok"])
        joined = "\n".join(res["errors"])
        self.assertIn("covey", joined)
        self.assertIn("extensions", joined)
        self.assertIn("host_only_ext", joined)
        self.assertIn("plugins.other_plugin", joined)
        self.assertIn("动态导入", joined)
        self.assertIn("相对导入越出插件根目录", joined)
        self.assertNotIn("local_helper", joined)

        # Symlink inside plugin directory fails round-trip packaging check.
        (pdir / "src" / "violations.py").unlink()
        outside = self.root / "outside.txt"
        outside.write_text("hi", encoding="utf-8")
        (pdir / "src" / "link.txt").symlink_to(outside)
        res_sym = plugin_dev.validate_plugin(pdir)
        self.assertFalse(res_sym["ok"])
        self.assertIn("符号链接", "\n".join(res_sym["errors"]))

    def test_validate_official_wechat_plugin_passes(self) -> None:
        res = plugin_dev.validate_plugin(REPO / "plugins" / "wechat-ilink")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["plugin_id"], "wechat-ilink")
        self.assertIsNotNone(res["package"])
        conformance = plugin_dev.run_conformance_checks(REPO / "plugins" / "wechat-ilink")
        self.assertTrue(conformance["ok"], conformance["message"])

    def test_validation_rules_v01_through_v09_and_market_meta_pack_exclusion(self) -> None:
        import tarfile

        # --with-market-meta creates market-meta.json, and neither root tests/ nor market-meta.json is packed.
        meta_dir = Path(
            plugin_dev.scaffold_plugin("demo-meta", template="tool", target_parent=self.root, with_market_meta=True)["path"]
        )
        self.assertTrue((meta_dir / "market-meta.json").is_file())
        packed_rels = {rel.as_posix() for _, rel in plugin_dev._collect_pack_files(meta_dir)}
        self.assertNotIn("market-meta.json", packed_rels)
        self.assertFalse(any(rel.startswith("tests/") for rel in packed_rels))

        # Verify pack_plugin.py archive also excludes root tests/ and market-meta.json.
        import importlib.util

        pack_spec = importlib.util.spec_from_file_location("pack_plugin_test", REPO / "scripts" / "pack_plugin.py")
        pack_mod = importlib.util.module_from_spec(pack_spec)
        sys.modules[pack_spec.name] = pack_mod
        try:
            pack_spec.loader.exec_module(pack_mod)
        finally:
            sys.modules.pop(pack_spec.name, None)
        packed = pack_mod.pack_plugin_dir(meta_dir, self.root / "dist")
        with tarfile.open(packed.archive_path, "r:gz") as tf:
            names = tf.getnames()
        self.assertFalse(any(name.endswith("/market-meta.json") or "/tests/" in name for name in names), names)

        # V01: bare sibling import in python_venv plugin fails, while sys.path.insert before import is allowed.
        ch_dir = Path(plugin_dev.scaffold_plugin("demo-v01", template="channel", target_parent=self.root)["path"])
        (ch_dir / "src" / "bare_bad.py").write_text("import channel_helper\n", encoding="utf-8")
        res_v01 = plugin_dev.validate_plugin(ch_dir)
        self.assertFalse(res_v01["ok"])
        self.assertTrue(any("[V01]" in e for e in res_v01["errors"]), res_v01["errors"])
        (ch_dir / "src" / "bare_bad.py").write_text(
            "import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parent))\nimport channel_helper\n",
            encoding="utf-8",
        )
        self.assertTrue(plugin_dev.validate_plugin(ch_dir)["ok"])

        # V02: multi-line YAML description > 1024 B fails; total across skills > 8192 B warns.
        v02_dir = Path(plugin_dev.scaffold_plugin("demo-v02", template="tool", target_parent=self.root)["path"])
        long_block = "\n".join(f"  {'一' * 120}" for _ in range(4))
        (v02_dir / "skills" / "demo-v02" / "SKILL.md").write_text(
            f"---\nname: demo-v02\ndescription: >-\n{long_block}\n---\n# body\n",
            encoding="utf-8",
        )
        res_v02 = plugin_dev.validate_plugin(v02_dir)
        self.assertFalse(res_v02["ok"])
        self.assertTrue(any("[V02]" in e for e in res_v02["errors"]), res_v02["errors"])

        mf_v02 = json.loads((v02_dir / "covey-plugin.json").read_text(encoding="utf-8"))
        mf_v02["contributes"]["declarative"]["skills"] = []
        for idx in range(9):
            sname = f"sk-{idx}"
            sdir = v02_dir / "skills" / sname
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "SKILL.md").write_text(
                f"---\nname: {sname}\ndescription: |\n  {'a' * 980}\n---\n# body\n",
                encoding="utf-8",
            )
            mf_v02["contributes"]["declarative"]["skills"].append(
                {"name": sname, "path": f"skills/{sname}", "scopes": ["topic"], "description_bytes_max": 1024}
            )
        (v02_dir / "covey-plugin.json").write_text(json.dumps(mf_v02, ensure_ascii=False, indent=2), encoding="utf-8")
        res_v02_warn = plugin_dev.validate_plugin(v02_dir)
        self.assertTrue(res_v02_warn["ok"], res_v02_warn["errors"])
        self.assertTrue(any("[V02]" in w for w in res_v02_warn["warnings"]), res_v02_warn["warnings"])

        # V04: external_verify requires network_hosts, and connection_provider must be in permissions.connections.
        v04_dir = Path(plugin_dev.scaffold_plugin("demo-v04", template="channel", target_parent=self.root)["path"])
        mf_v04 = json.loads((v04_dir / "covey-plugin.json").read_text(encoding="utf-8"))
        mf_v04["auth"]["supported_steps"] = ["external_verify"]
        mf_v04["permissions"]["connections"] = []
        (v04_dir / "covey-plugin.json").write_text(json.dumps(mf_v04, ensure_ascii=False, indent=2), encoding="utf-8")
        res_v04 = plugin_dev.validate_plugin(v04_dir)
        self.assertFalse(res_v04["ok"])
        self.assertTrue(any("network_hosts" in e for e in res_v04["errors"]), res_v04["errors"])
        self.assertTrue(any("permissions.connections" in e for e in res_v04["errors"]), res_v04["errors"])

        # V05: binary entry missing +x, mcp_servers args missing file, and invalid env_keys.
        v05_dir = Path(plugin_dev.scaffold_plugin("demo-v05", template="tool", target_parent=self.root)["path"])
        bin_file = v05_dir / "bin_entry"
        bin_file.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(bin_file, 0o644)
        mf_v05 = json.loads((v05_dir / "covey-plugin.json").read_text(encoding="utf-8"))
        mf_v05["runtime"] = {"kind": "binary", "entry": ["bin_entry"], "activation": "on_call"}
        mf_v05["contributes"]["mcp_servers"] = [
            {
                "id": "demo-mcp",
                "transport": "stdio",
                "command": "${plugin_dir}/src/tool_cli.py",
                "args": ["${plugin_dir}/src/missing.py"],
                "env_keys": ["NOT_ALLOWED_ENV"],
            }
        ]
        (v05_dir / "covey-plugin.json").write_text(json.dumps(mf_v05, ensure_ascii=False, indent=2), encoding="utf-8")
        res_v05 = plugin_dev.validate_plugin(v05_dir)
        self.assertFalse(res_v05["ok"])
        joined_v05 = "\n".join(res_v05["errors"])
        self.assertIn("缺少执行权限", joined_v05)
        self.assertIn("missing.py", joined_v05)
        self.assertIn("NOT_ALLOWED_ENV", joined_v05)

        # V06: invalid legacy-migration.json fails validate.
        v06_dir = Path(plugin_dev.scaffold_plugin("demo-v06", template="tool", target_parent=self.root)["path"])
        (v06_dir / plugin_migrate.PLUGIN_MIGRATION_FILE).write_text(
            json.dumps({"paths": ["/etc/passwd"]}),
            encoding="utf-8",
        )
        res_v06 = plugin_dev.validate_plugin(v06_dir)
        self.assertFalse(res_v06["ok"])
        self.assertTrue(any("[V06]" in e for e in res_v06["errors"]), res_v06["errors"])

        # V07: copy taste produces warnings only (does not fail ok).
        v07_dir = Path(plugin_dev.scaffold_plugin("demo-v07", template="tool", target_parent=self.root)["path"])
        mf_v07 = json.loads((v07_dir / "covey-plugin.json").read_text(encoding="utf-8"))
        mf_v07["name"] = "这是一个超过十二个汉字而且很长的插件名"
        mf_v07["description"] = "测试工具（默认关闭，未配置时不运行）"
        mf_v07["permissions"]["summary"] = ["纯声明式脚本，不常驻后台进程"]
        (v07_dir / "covey-plugin.json").write_text(json.dumps(mf_v07, ensure_ascii=False, indent=2), encoding="utf-8")
        res_v07 = plugin_dev.validate_plugin(v07_dir)
        self.assertTrue(res_v07["ok"], res_v07["errors"])
        v07_warns = [w for w in res_v07["warnings"] if "[V07]" in w]
        self.assertGreaterEqual(len(v07_warns), 3, res_v07["warnings"])

        # V08: privacy leak caught in shippable files, inline privacy allow exempts line;
        # root tests/ fixtures, locked upstream (*.lock.json) subdirs, declared network_hosts IPs
        # and SSH git@<host>: repo URLs are allowed, while undeclared IPs/real emails still fail.
        v08_dir = Path(plugin_dev.scaffold_plugin("demo-v08", template="tool", target_parent=self.root)["path"])
        fake_token = "sk-" + "a" * 24
        fake_mail = "alice" + "@corp.io"
        declared_ip = "10." + "20.30.40"
        undeclared_ip = "10." + "99.88.77"
        (v08_dir / "src" / "leak.py").write_text(f"TOKEN = '{fake_token}'\n", encoding="utf-8")
        res_v08 = plugin_dev.validate_plugin(v08_dir)
        self.assertFalse(res_v08["ok"])
        self.assertTrue(any("[V08]" in e for e in res_v08["errors"]), res_v08["errors"])
        (v08_dir / "src" / "leak.py").write_text(f"TOKEN = '{fake_token}'  # privacy: allow 单测样例\n", encoding="utf-8")
        self.assertTrue(plugin_dev.validate_plugin(v08_dir)["ok"])

        # Top-level tests/ fixtures containing fake tokens/IPs/emails are skipped by V08.
        (v08_dir / "tests" / "fixture_data.py").write_text(
            f"FAKE_TOKEN = '{fake_token}'\nFAKE_IP = '{undeclared_ip}'\nFAKE_MAIL = '{fake_mail}'\n",
            encoding="utf-8",
        )
        # SSH repo default expansion in a shell script is allowed by V08.
        (v08_dir / "src" / "install.sh").write_text(
            'REPO="${REPO:-git@code.acme.invalid:org/tool.git}"\n',
            encoding="utf-8",
        )
        # Declared IP in permissions.network_hosts is allowed by V08.
        mf_v08 = json.loads((v08_dir / "covey-plugin.json").read_text(encoding="utf-8"))
        mf_v08["permissions"]["network_hosts"] = [declared_ip]
        (v08_dir / "covey-plugin.json").write_text(json.dumps(mf_v08, ensure_ascii=False, indent=2), encoding="utf-8")
        (v08_dir / "src" / "endpoint.py").write_text(f"HOST = 'http://{declared_ip}:8080'\n", encoding="utf-8")
        # Vendored upstream subdirectory with *.lock.json is skipped by both V08 and V09 (including nested subdirs).
        locked_dir = v08_dir / "vendor" / "upstream_pkg"
        (locked_dir / "sub").mkdir(parents=True)
        (locked_dir / "upstream.lock.json").write_text('{"sha256": "deadbeef"}\n', encoding="utf-8")
        (locked_dir / "__init__.py").write_text(
            f"__version__ = '9.9.9'\nUPSTREAM_IP = '{undeclared_ip}'\n",
            encoding="utf-8",
        )
        (locked_dir / "sub" / "mod.py").write_text(
            f"VERSION = '8.8.8'\nUPSTREAM_TOKEN = '{fake_token}'\n",
            encoding="utf-8",
        )
        res_v08_ok = plugin_dev.validate_plugin(v08_dir)
        self.assertTrue(res_v08_ok["ok"], res_v08_ok["errors"])

        # Negative check: an undeclared private IP in src/ is still rejected even when another IP is declared.
        (v08_dir / "src" / "endpoint.py").write_text(
            f"HOST = 'http://{declared_ip}:8080'\nBAD = 'http://{undeclared_ip}:8080'\n",
            encoding="utf-8",
        )
        res_v08_bad_ip = plugin_dev.validate_plugin(v08_dir)
        self.assertFalse(res_v08_bad_ip["ok"])
        self.assertTrue(any("[V08]" in e and "私网 IP" in e for e in res_v08_bad_ip["errors"]), res_v08_bad_ip["errors"])

        # Negative check: a real email in bash default expansion is still caught.
        (v08_dir / "src" / "endpoint.py").write_text(f"HOST = 'http://{declared_ip}:8080'\n", encoding="utf-8")
        (v08_dir / "src" / "install.sh").write_text(f'MAIL="${{MAIL:-{fake_mail}}}"\n', encoding="utf-8")
        res_v08_bad_mail = plugin_dev.validate_plugin(v08_dir)
        self.assertFalse(res_v08_bad_mail["ok"])
        self.assertTrue(any("[V08]" in e and "真实邮箱" in e for e in res_v08_bad_mail["errors"]), res_v08_bad_mail["errors"])

        # Negative check: a root-level *.lock.json does NOT disable V08/V09 for the plugin's own src/.
        (v08_dir / "src" / "install.sh").unlink()
        (v08_dir / "package.lock.json").write_text("{}\n", encoding="utf-8")
        (v08_dir / "src" / "own_ver.py").write_text("VERSION = '7.7.7'\n", encoding="utf-8")
        res_root_lock = plugin_dev.validate_plugin(v08_dir)
        self.assertFalse(res_root_lock["ok"])
        self.assertTrue(any("[V09]" in e and "own_ver.py" in e for e in res_root_lock["errors"]), res_root_lock["errors"])

        # V09: top-level VERSION mismatch caught.
        v09_dir = Path(plugin_dev.scaffold_plugin("demo-v09", template="tool", target_parent=self.root)["path"])
        (v09_dir / "src" / "tool_cli.py").write_text(
            "VERSION = '9.9.9'\n" + (v09_dir / "src" / "tool_cli.py").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        res_v09 = plugin_dev.validate_plugin(v09_dir)
        self.assertFalse(res_v09["ok"])
        self.assertTrue(any("[V09]" in e for e in res_v09["errors"]), res_v09["errors"])

    def test_v11_catches_acp_auth_code_abuse_and_allows_real_auth(self) -> None:
        acp_dir = Path(plugin_dev.scaffold_plugin("demo-v11", template="acp-agent", target_parent=self.root)["path"])
        src_path = acp_dir / "src" / "acp_agent.py"
        original_src = src_path.read_text(encoding="utf-8")

        # 1) Legitimate -32000 for genuine auth failure (HTTP 401/403) passes cleanly.
        valid_addition = (
            "\nJSONRPC_AUTH_REQUIRED = -32000\n"
            "def _auth_err(rid):\n"
            "    return {'jsonrpc': '2.0', 'id': rid, 'error': {'code': JSONRPC_AUTH_REQUIRED, 'message': 'Authentication required (HTTP 401)'}}\n"
            "def _rate_err(rid):\n"
            "    return {'jsonrpc': '2.0', 'id': rid, 'error': {'code': -32603, 'message': 'Upstream rate limit reached (HTTP 429)'}}\n"
        )
        src_path.write_text(original_src + valid_addition, encoding="utf-8")
        ok_res = plugin_dev.validate_plugin(acp_dir)
        self.assertTrue(ok_res["ok"], ok_res["errors"])
        self.assertEqual(ok_res["warnings"], [])

        # 2) Mixed fatal alias for -32000 is rejected by V11.
        src_path.write_text(original_src + "\nJSONRPC_AUTH_OR_FATAL = -32000\n", encoding="utf-8")
        bad_alias = plugin_dev.validate_plugin(acp_dir)
        self.assertFalse(bad_alias["ok"])
        self.assertTrue(any("[V11]" in e and "JSONRPC_AUTH_OR_FATAL" in e for e in bad_alias["errors"]), bad_alias["errors"])

        # 3) Using -32000 or an auth-named symbol for 429 rate limit / SSE timeout is rejected by V11.
        bad_usage_src = (
            "\nAUTH_REQUIRED = -32000\n"
            "def _send_err(rid, code, msg): return {'id': rid, 'error': {'code': code, 'message': msg}}\n"
            "def _bad(rid):\n"
            "    a = _send_err(rid, AUTH_REQUIRED, 'Upstream rate limit reached (HTTP 429).')\n"
            "    b = {'code': -32000, 'message': 'SSE idle timeout'}\n"
            "    return a, b\n"
        )
        src_path.write_text(original_src + bad_usage_src, encoding="utf-8")
        bad_usage = plugin_dev.validate_plugin(acp_dir)
        self.assertFalse(bad_usage["ok"])
        v11_errs = [e for e in bad_usage["errors"] if "[V11]" in e]
        self.assertGreaterEqual(len(v11_errs), 2, v11_errs)

        # 4) Transient 429 / rate limit regex inside quota_notice triggers a V11 warning, while genuine quota does not.
        src_path.write_text(original_src + valid_addition, encoding="utf-8")
        mf_path = acp_dir / "covey-plugin.json"
        mf = json.loads(mf_path.read_text(encoding="utf-8"))
        mf["contributes"]["acp_agent"]["quota_notice"] = [r"rate limit exceeded", r"daily quota exhausted"]
        mf_path.write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")
        warn_res = plugin_dev.validate_plugin(acp_dir)
        self.assertTrue(warn_res["ok"], warn_res["errors"])
        v11_warns = [w for w in warn_res["warnings"] if "[V11]" in w]
        self.assertEqual(len(v11_warns), 1, warn_res["warnings"])
        self.assertIn("rate limit exceeded", v11_warns[0])

    def test_v10_conformance_catches_bare_ok_channel_send_and_missing_pre_init_guard(self) -> None:
        bad_ch = Path(plugin_dev.scaffold_plugin("bad-conformance", template="channel", target_parent=self.root)["path"])
        (bad_ch / "src" / "plugin_main.py").write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    try:\n"
            "        req = json.loads(line)\n"
            "    except ValueError:\n"
            "        continue\n"
            "    if req.get('method') == 'shutdown':\n"
            "        break\n"
            "    rid = req.get('id')\n"
            "    if rid is None:\n"
            "        continue\n"
            "    if req.get('method') == 'channel.send':\n"
            "        res = {'ok': True, 'message_id': 'bare'}\n"
            "    else:\n"
            "        res = {'ok': True}\n"
            "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': res}) + '\\n')\n"
            "    sys.stdout.flush()\n",
            encoding="utf-8",
        )
        res = plugin_dev.run_conformance_checks(bad_ch, timeout=3.0)
        self.assertFalse(res["ok"])
        failed = {c["name"] for c in res["checks"] if not c["ok"]}
        self.assertIn("pre_init_guard", failed)
        self.assertIn("channel_send_tristate", failed)

    def test_run_plugin_tests_fails_cleanly_when_missing_or_failing(self) -> None:
        created = plugin_dev.scaffold_plugin("demo-missing-tests", template="tool", target_parent=self.root)
        pdir = Path(created["path"])
        (pdir / "tests" / "test_smoke.py").unlink()
        missing = plugin_dev.run_plugin_tests(pdir)
        self.assertFalse(missing["ok"])
        self.assertIn("未找到可执行的单测文件", missing["message"])

        (pdir / "tests" / "test_fail.py").write_text(
            "import unittest\nclass F(unittest.TestCase):\n    def test_bad(self): self.fail('boom')\n",
            encoding="utf-8",
        )
        failed = plugin_dev.run_plugin_tests(pdir)
        self.assertFalse(failed["ok"])
        self.assertNotEqual(failed["returncode"], 0)
        self.assertIn("boom", failed["output"])

    def test_dev_install_validates_installs_locally_and_keeps_source_clean(self) -> None:
        created = plugin_dev.scaffold_plugin("local-demo", template="tool", target_parent=self.root / "src-plugins")
        pdir = Path(created["path"])
        before_files = sorted(p.relative_to(pdir).as_posix() for p in pdir.rglob("*"))

        dry = plugin_dev.dev_install_plugin(self.paths, pdir, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertTrue(dry["dry_run"])
        self.assertIsNone(plugin_store.get_installed(self.paths, "local-demo"))

        done = plugin_dev.dev_install_plugin(self.paths, pdir, dry_run=False)
        self.assertTrue(done["ok"], done)
        rec = plugin_store.get_installed(self.paths, "local-demo")
        self.assertIsNotNone(rec)
        self.assertEqual(rec["source"], "local")
        self.assertTrue(rec["enabled"])
        self.assertTrue((self.paths.active_skills_dir / "local-demo-local-demo").is_symlink())

        # Source repo remains untouched.
        after_files = sorted(p.relative_to(pdir).as_posix() for p in pdir.rglob("*"))
        self.assertEqual(before_files, after_files)

        # Validation failure blocks dev-install without altering registry.
        (pdir / "src" / "bad.py").write_text("import covey\n", encoding="utf-8")
        blocked = plugin_dev.dev_install_plugin(self.paths, pdir, dry_run=False)
        self.assertFalse(blocked["ok"])
        self.assertIn("校验未通过", blocked["message"])


class LegacyMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.data_home = self.root / "data"
        self.paths = plugin_store.resolve_paths(data_home=self.data_home)

    def _install_tool_plugin(self, plugin_id: str, extra_migration: dict | None = None) -> Path:
        created = plugin_dev.scaffold_plugin(plugin_id, template="tool", target_parent=self.root / "src")
        pdir = Path(created["path"])
        if extra_migration is not None:
            (pdir / plugin_migrate.PLUGIN_MIGRATION_FILE).write_text(
                json.dumps(extra_migration, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        done = plugin_dev.dev_install_plugin(self.paths, pdir)
        self.assertTrue(done["ok"], done)
        return Path(done["installed_dir"])

    def test_migrate_legacy_detects_duplicate_skills_and_declared_paths_with_reversible_backup(self) -> None:
        self._install_tool_plugin(
            "sample-tool",
            extra_migration={
                "schema_version": 1,
                "skills": ["legacy-only-skill"],
                "paths": [
                    {"path": "~/.local/share/legacy-tool", "label": "旧手工数据目录"},
                    {"path": "${data_home}/tools/legacy-tool", "label": "旧数据根工具目录"},
                ],
            },
        )
        # Create manual duplicates across Harness skill dirs and declared legacy paths.
        claude_dup = self.home / ".claude" / "skills" / "sample-tool"
        claude_dup.mkdir(parents=True)
        (claude_dup / "SKILL.md").write_text("old copy", encoding="utf-8")

        codex_dup = self.home / ".codex" / "skills" / "sample-tool"
        codex_dup.mkdir(parents=True)
        (codex_dup / "SKILL.md").write_text("old copy", encoding="utf-8")

        legacy_skill = self.home / ".claude" / "skills" / "legacy-only-skill"
        legacy_skill.mkdir(parents=True)
        (legacy_skill / "SKILL.md").write_text("legacy", encoding="utf-8")

        # Managed symlink pointing into <data_home>/plugins/ must NOT be flagged.
        managed_link = self.home / ".gemini" / "skills" / "sample-tool"
        managed_link.parent.mkdir(parents=True)
        managed_link.symlink_to(self.paths.active_skills_dir / "sample-tool-sample-tool")

        # External non-managed symlink should be unlinked without deleting its target.
        ext_target = self.root / "keep-me"
        ext_target.mkdir()
        (ext_target / "SKILL.md").write_text("external", encoding="utf-8")
        agents_link = self.home / ".agents" / "skills" / "sample-tool"
        agents_link.parent.mkdir(parents=True)
        agents_link.symlink_to(ext_target)

        old_share = self.home / ".local" / "share" / "legacy-tool"
        old_share.mkdir(parents=True)
        (old_share / "run.py").write_text("print(1)\n", encoding="utf-8")

        old_data_tool = self.data_home / "tools" / "legacy-tool"
        old_data_tool.mkdir(parents=True)
        (old_data_tool / "state.txt").write_text("keep", encoding="utf-8")

        # Dry-run lists all 6 items without touching disk.
        preview = plugin_migrate.plan_legacy_migration(
            self.paths, home_dir=self.home, environ={"COVEY_EXTENSIONS": ""},
        )
        self.assertTrue(preview["ok"])
        self.assertTrue(preview["has_changes"])
        found_paths = {item["path"] for item in preview["items"]}
        self.assertEqual(
            found_paths,
            {
                str(claude_dup),
                str(codex_dup),
                str(legacy_skill),
                str(agents_link),
                str(old_share),
                str(old_data_tool),
            },
        )
        self.assertNotIn(str(managed_link), found_paths)
        self.assertTrue(claude_dup.exists() and old_share.exists())

        # Apply moves real directories into reversible backup and removes non-managed symlink safely.
        applied = plugin_migrate.apply_legacy_migration(
            self.paths, home_dir=self.home, environ={"COVEY_EXTENSIONS": ""},
        )
        self.assertTrue(applied["ok"])
        self.assertTrue(applied["changed"])
        self.assertEqual(len(applied["moved"]), 6)
        self.assertEqual(applied["skipped"], [])
        self.assertFalse(claude_dup.exists() or codex_dup.exists() or legacy_skill.exists())
        self.assertFalse(old_share.exists() or old_data_tool.exists() or os.path.lexists(agents_link))
        self.assertTrue(managed_link.is_symlink())
        self.assertTrue((ext_target / "SKILL.md").is_file())

        backup_dir = Path(applied["backup_dir"])
        manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["moved"]), 6)
        self.assertTrue((backup_dir / "home" / ".local" / "share" / "legacy-tool" / "run.py").is_file())
        self.assertTrue((backup_dir / "data" / "tools" / "legacy-tool" / "state.txt").is_file())

        # Running again is idempotent.
        again = plugin_migrate.apply_legacy_migration(
            self.paths, home_dir=self.home, environ={"COVEY_EXTENSIONS": ""},
        )
        self.assertFalse(again["changed"])

    def test_migrate_legacy_never_moves_credentials_or_the_managed_plugin_tree(self) -> None:
        ssh_key = self.home / ".ssh" / "id_ed25519"
        ssh_key.parent.mkdir()
        ssh_key.write_text("fake-key-for-test", encoding="utf-8")
        cred_dir = self.data_home / "plugins" / "credentials"
        cred_dir.mkdir(parents=True)
        for declared in ("~/.ssh", "~/.config", "~/.claude", "${data_home}/plugins/credentials"):
            with self.subTest(declared):
                manifest = self.root / "sensitive.json"
                manifest.write_text(json.dumps({"paths": [declared]}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "不允许归档"):
                    plugin_migrate.validate_migration_file(manifest)
                with self.assertRaisesRegex(ValueError, "不允许归档"):
                    plugin_migrate.apply_legacy_migration(
                        self.paths, home_dir=self.home, manifests=[manifest], environ={"COVEY_EXTENSIONS": ""},
                    )
        self.assertTrue(ssh_key.is_file())
        self.assertTrue(cred_dir.is_dir())

    def test_migrate_legacy_skips_in_use_paths_and_reports_process_hints_and_rejects_escape(self) -> None:
        bad_manifest = self.root / "bad.json"
        bad_manifest.write_text(json.dumps({"paths": ["/etc/passwd"]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "仅允许以 ~/ 或"):
            plugin_migrate.plan_legacy_migration(
                self.paths, home_dir=self.home, manifests=[bad_manifest], environ={"COVEY_EXTENSIONS": ""},
            )

        escape_manifest = self.root / "escape.json"
        escape_manifest.write_text(json.dumps({"paths": ["~/../outside"]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "禁止越界"):
            plugin_migrate.plan_legacy_migration(
                self.paths, home_dir=self.home, manifests=[escape_manifest], environ={"COVEY_EXTENSIONS": ""},
            )

        held_dir = self.home / ".local" / "share" / "busy-tool"
        held_dir.mkdir(parents=True)
        held_file = held_dir / "active.txt"
        held_file.write_text("busy", encoding="utf-8")

        marker_proc = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(30)", "unique-legacy-daemon-marker"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (marker_proc.terminate(), marker_proc.wait(timeout=5)))

        good_manifest = self.root / "good.json"
        good_manifest.write_text(
            json.dumps({
                "id": "custom-rule",
                "paths": [{"path": "~/.local/share/busy-tool", "label": "运行中目录"}],
                "process_hints": [{"pattern": "unique-legacy-daemon-marker", "note": "旧守护进程仍在运行"}],
            }),
            encoding="utf-8",
        )
        with held_file.open("r", encoding="utf-8"):
            applied = plugin_migrate.apply_legacy_migration(
                self.paths, home_dir=self.home, manifests=[good_manifest], environ={"COVEY_EXTENSIONS": ""},
            )
        self.assertTrue(applied["ok"])
        self.assertFalse(applied["changed"])
        self.assertEqual(len(applied["skipped"]), 1)
        self.assertTrue(held_file.exists())
        self.assertTrue(any("旧守护进程仍在运行" in w for w in applied["warnings"]), applied["warnings"])

    def test_cli_end_to_end_subcommands(self) -> None:
        env = {"COVEY_DATA_HOME": str(self.data_home), "COVEY_EXTENSIONS": ""}

        def run_cli(*argv: str) -> tuple[int, str]:
            buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=False), \
                    mock.patch.object(plugins, "_adopt_locks", return_value=""), \
                    redirect_stdout(buf):
                code = plugins.main(list(argv))
            return code, buf.getvalue()

        code, out = run_cli(
            "new", "cli-tool", "--template", "tool", "--with-market-meta", "--dir", str(self.root / "p"), "--json"
        )
        self.assertEqual(code, 0, out)
        plugin_dir = Path(json.loads(out)["path"])
        self.assertTrue((plugin_dir / "market-meta.json").is_file())

        code, out = run_cli("validate", str(plugin_dir), "--json")
        self.assertEqual(code, 0, out)
        self.assertTrue(json.loads(out)["ok"])

        code, out = run_cli("test", str(plugin_dir), "--json")
        self.assertEqual(code, 0, out)
        self.assertTrue(json.loads(out)["ok"])

        code, out = run_cli("test", str(plugin_dir), "--conformance", "--json")
        self.assertEqual(code, 0, out)
        self.assertTrue(json.loads(out)["ok"])

        code, out = run_cli("dev-install", str(plugin_dir), "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["plugin_id"], "cli-tool")

        dup = self.home / ".claude" / "skills" / "cli-tool"
        dup.mkdir(parents=True)
        (dup / "SKILL.md").write_text("old", encoding="utf-8")

        code, out = run_cli("migrate-legacy", "--dry-run", "--apply", "--json")
        self.assertEqual(code, 2)

        code, out = run_cli("migrate-legacy", "--dry-run", "--home", str(self.home), "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(json.loads(out)["items"]), 1)
        self.assertTrue(dup.exists())

        code, out = run_cli("migrate-legacy", "--apply", "--home", str(self.home), "--json")
        self.assertEqual(code, 0, out)
        self.assertTrue(json.loads(out)["changed"])
        self.assertFalse(dup.exists())


if __name__ == "__main__":
    unittest.main()
