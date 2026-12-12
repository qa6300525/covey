"""Unit tests for generic ``contributes.workbench[]`` manifest validation and permission upgrade digests."""
from __future__ import annotations

import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from covey.core import plugin_manifest, plugin_market, plugin_store


def _base_manifest(**overrides) -> dict:
    data = {
        "manifest_version": 1,
        "id": "demo-im-app",
        "name": "通用消息应用",
        "version": "1.0.0",
        "description": "演示通用工作台应用与聊天插件入驻契约",
        "publisher": "covey-test",
        "homepage": "https://example.com/plugins/demo-im-app",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python", "-I", "run.py"],
            "python_requires": ">=3.10",
            "activation": "on_call",
        },
        "contributes": {
            "workbench": [
                {
                    "id": "messages",
                    "title": "消息中心",
                    "short_title": "消息",
                    "icon": "message-square",
                    "template": "im_chat",
                    "badge_mode": "dot_or_count",
                    "capabilities": {
                        "search_contacts": True,
                        "search_chats": True,
                        "open_dm": True,
                        "group_members": True,
                        "mentions": True,
                        "mention_all": True,
                        "reply": True,
                        "reply_in_thread": True,
                        "send_text": False,
                        "read_never_marks_read": True,
                        "dirty_hint_realtime": True,
                    },
                    "open_external_label": "在原应用打开",
                }
            ]
        },
        "permissions": {
            "network_hosts": ["api.example.com"],
            "local_data": True,
            "connections": ["im-user"],
            "write_confirmation": "confirm_external",
            "risk_level": "medium",
            "summary": ["在工作台提供消息浏览能力"],
        },
    }
    data.update(overrides)
    return data


def _build_tarball(path: Path, manifest_dict: dict) -> tuple[str, int]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        mf_bytes = json.dumps(manifest_dict, ensure_ascii=False, indent=2).encode("utf-8")
        info = tarfile.TarInfo("covey-plugin.json")
        info.size = len(mf_bytes)
        tf.addfile(info, io.BytesIO(mf_bytes))

        script = b"import sys\nsys.exit(0)\n"
        s_info = tarfile.TarInfo("run.py")
        s_info.size = len(script)
        tf.addfile(s_info, io.BytesIO(script))
    raw = buf.getvalue()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest(), len(raw)


class WorkbenchManifestTest(unittest.TestCase):
    def test_valid_templates_and_24_icon_whitelist(self):
        self.assertEqual(len(plugin_manifest.WORKBENCH_ICONS), 24)
        self.assertEqual(len(set(plugin_manifest.WORKBENCH_ICONS)), 24)
        self.assertEqual(
            plugin_manifest.WORKBENCH_TEMPLATES,
            ("im_chat", "inbox_source", "external_link", "list_detail", "dashboard"),
        )

        # Every standard template succeeds with valid fields.
        for tpl in plugin_manifest.WORKBENCH_TEMPLATES:
            entry = {
                "id": f"e-{tpl.replace('_', '-')}",
                "title": f"入口 {tpl}",
                "icon": "layout-grid",
                "template": tpl,
            }
            if tpl == "external_link":
                entry["external_url"] = "https://app.example.com/home"
                entry["description"] = "打开外部应用主页"
            mf = plugin_manifest.parse_manifest_dict(_base_manifest(contributes={"workbench": [entry]}))
            self.assertIn("workbench", mf.slots)
            self.assertEqual(len(mf.workbench), 1)
            self.assertEqual(mf.workbench[0].template, tpl)

        # All 24 icons accepted.
        for idx, icon in enumerate(plugin_manifest.WORKBENCH_ICONS):
            entry = {"id": f"ic-{idx}", "title": "图标测试", "icon": icon, "template": "dashboard"}
            mf = plugin_manifest.parse_manifest_dict(_base_manifest(contributes={"workbench": [entry]}))
            self.assertEqual(mf.workbench[0].icon, icon)

        # Invalid icons (URL, SVG, hex color, unlisted name) rejected.
        for bad_icon in ("https://cdn.example.com/a.svg", "<svg/>", "#ff0000", "rocket-custom"):
            entry = {"id": "bad-ic", "title": "非法图标", "icon": bad_icon, "template": "dashboard"}
            with self.assertRaises(plugin_manifest.ManifestError):
                plugin_manifest.parse_manifest_dict(_base_manifest(contributes={"workbench": [entry]}))

    def test_max_three_entries_duplicate_ids_and_forbidden_keys(self):
        # 3 entries ok.
        three = [
            {"id": f"app-{i}", "title": f"应用 {i}", "icon": "inbox", "template": "list_detail"}
            for i in range(3)
        ]
        mf = plugin_manifest.parse_manifest_dict(_base_manifest(contributes={"workbench": three}))
        self.assertEqual(len(mf.workbench), 3)

        # 4 entries rejected.
        four = [
            {"id": f"app-{i}", "title": f"应用 {i}", "icon": "inbox", "template": "list_detail"}
            for i in range(4)
        ]
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.parse_manifest_dict(_base_manifest(contributes={"workbench": four}))

        # Duplicate id rejected.
        dup = [
            {"id": "same", "title": "一", "icon": "inbox", "template": "inbox_source"},
            {"id": "same", "title": "二", "icon": "mail", "template": "list_detail"},
        ]
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.parse_manifest_dict(_base_manifest(contributes={"workbench": dup}))

        # All 5 forbidden keys rejected with clear errors.
        for bad_key, bad_val in (
            ("order", 1),
            ("pinned", True),
            ("group", "top"),
            ("html", "<div>x</div>"),
            ("iframe_url", "https://evil.example.com"),
        ):
            entry = {
                "id": "bad-key",
                "title": "禁止字段",
                "icon": "activity",
                "template": "dashboard",
                bad_key: bad_val,
            }
            with self.assertRaises(plugin_manifest.ManifestError) as ctx:
                plugin_manifest.parse_manifest_dict(_base_manifest(contributes={"workbench": [entry]}))
            self.assertIn(bad_key, str(ctx.exception))

    def test_external_link_declarative_and_url_security(self):
        # Pure declarative plugin with external_link (no runtime) is allowed.
        decl = _base_manifest(
            runtime=None,
            contributes={
                "workbench": [
                    {
                        "id": "docs",
                        "title": "审批门户",
                        "icon": "external-link",
                        "template": "external_link",
                        "external_url": "https://portal.example.com/approvals",
                        "description": "点击在新标签页打开",
                    }
                ]
            },
        )
        mf = plugin_manifest.parse_manifest_dict(decl)
        self.assertTrue(mf.is_declarative_only)
        self.assertEqual(mf.workbench[0].external_url, "https://portal.example.com/approvals")

        # Non-external_link template without runtime is rejected.
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.parse_manifest_dict(
                _base_manifest(
                    runtime=None,
                    contributes={"workbench": [{"id": "chat", "title": "聊天", "icon": "message-square", "template": "im_chat"}]},
                )
            )

        # Missing or non-https external_url rejected.
        for bad_url in ("", "http://portal.example.com", "javascript:alert(1)", "https://bad host/a"):
            entry = {
                "id": "ext",
                "title": "外链",
                "icon": "globe",
                "template": "external_link",
                **({"external_url": bad_url} if bad_url else {}),
            }
            with self.assertRaises(plugin_manifest.ManifestError):
                plugin_manifest.parse_manifest_dict(_base_manifest(contributes={"workbench": [entry]}))

    def test_permissions_digest_and_upgrade_diff_cover_workbench_and_send_text(self):
        # Without workbench, digest stays byte-for-byte identical to legacy permissions_digest(perms).
        no_wb = _base_manifest(
            contributes={
                "connector": {"id": "c1", "capabilities": ["status", "inbox"], "connection_provider": "im-user"}
            }
        )
        mf_no_wb = plugin_manifest.parse_manifest_dict(no_wb)
        self.assertEqual(
            mf_no_wb.permissions_digest,
            plugin_manifest.permissions_digest(no_wb["permissions"]),
        )

        # Adding workbench entry changes permissions_digest and triggers diff expansion.
        mf_readonly = plugin_manifest.parse_manifest_dict(_base_manifest())
        self.assertNotEqual(mf_no_wb.permissions_digest, mf_readonly.permissions_digest)
        diff_add = plugin_manifest.diff_permissions(
            mf_no_wb.permissions.to_dict(),
            mf_readonly.permissions.to_dict(),
            old_workbench=mf_no_wb.workbench,
            new_workbench=mf_readonly.workbench,
        )
        self.assertTrue(diff_add["expanded"])
        self.assertEqual(diff_add["added_workbench"], ["messages"])
        self.assertFalse(diff_add["send_text_added"])

        # Turning on send_text changes permissions_digest and triggers diff expansion.
        send_data = _base_manifest(version="1.1.0")
        send_data["contributes"]["workbench"][0]["capabilities"]["send_text"] = True
        mf_send = plugin_manifest.parse_manifest_dict(send_data)
        self.assertNotEqual(mf_readonly.permissions_digest, mf_send.permissions_digest)
        diff_send = plugin_manifest.diff_permissions(
            mf_readonly.permissions.to_dict(),
            mf_send.permissions.to_dict(),
            old_workbench=mf_readonly.workbench,
            new_workbench=mf_send.workbench,
        )
        self.assertTrue(diff_send["expanded"])
        self.assertTrue(diff_send["send_text_added"])
        self.assertTrue(any("send_text" in line for line in diff_send["added_summary"]))

    def test_v87_capabilities_and_media_send_permission_expansion(self):
        # All 5 new v87 capability keys are accepted in manifest.
        v87_base = _base_manifest(version="1.2.0")
        caps = v87_base["contributes"]["workbench"][0]["capabilities"]
        for key in ("media_file_read", "rich_card", "pinned_expand"):
            caps[key] = True
        mf_read = plugin_manifest.parse_manifest_dict(v87_base)
        self.assertFalse(mf_read.workbench[0].send_image)
        self.assertFalse(mf_read.workbench[0].send_file)
        # Digest matches legacy manifest without send_image / send_file.
        mf_legacy = plugin_manifest.parse_manifest_dict(_base_manifest(version="1.2.0"))
        self.assertEqual(mf_read.permissions_digest, mf_legacy.permissions_digest)

        # Turning on send_image & send_file changes permissions_digest and triggers upgrade permission expansion.
        v87_write = _base_manifest(version="1.3.0")
        v87_write["contributes"]["workbench"][0]["capabilities"].update(
            {"send_image": True, "send_file": True, "media_file_read": True, "rich_card": True, "pinned_expand": True}
        )
        mf_write = plugin_manifest.parse_manifest_dict(v87_write)
        self.assertTrue(mf_write.workbench[0].send_image)
        self.assertTrue(mf_write.workbench[0].send_file)
        self.assertNotEqual(mf_read.permissions_digest, mf_write.permissions_digest)
        diff = plugin_manifest.diff_permissions(
            mf_read.permissions.to_dict(),
            mf_write.permissions.to_dict(),
            old_workbench=mf_read.workbench,
            new_workbench=mf_write.workbench,
        )
        self.assertTrue(diff["expanded"])
        self.assertTrue(diff["send_image_added"])
        self.assertTrue(diff["send_file_added"])
        self.assertTrue(any("send_image" in line for line in diff["added_summary"]))
        self.assertTrue(any("send_file" in line for line in diff["added_summary"]))

    def test_market_upgrade_check_and_preview_detect_send_text_expansion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = plugin_store.resolve_paths(data_home=root / "data", state_dir=root / "state")
            plugin_store.ensure_layout(paths)

            v1 = _base_manifest(version="1.0.0")
            v1_tar = root / "demo-1.0.0.tar.gz"
            sha1, size1 = _build_tarball(v1_tar, v1)

            index_file = root / "market.json"
            index_file.write_text(
                json.dumps(
                    {
                        "index_version": 1,
                        "market_id": "test-mkt",
                        "name": "测试源",
                        "trust_tier": "private",
                        "updated_at": "2026-12-08T00:00:00Z",
                        "plugins": [
                            {
                                "id": "demo-im-app",
                                "manifest": v1,
                                "packages": [{"platforms": ["any"], "url": v1_tar.as_uri(), "sha256": sha1, "size_bytes": size1}],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            plugin_market.add_market_source(paths, "test-mkt", index_file.as_uri(), name="测试源", trust_tier="private")
            plugin_market.refresh_all_markets(paths, market_id="test-mkt")
            plan1 = plugin_market.preview_install(paths, "demo-im-app", market_id="test-mkt")
            plugin_market.commit_install(paths, plan1["plan_id"], plan1["plan_hash"], risk_acknowledged=True, install_deps=False)

            # Publish 1.1.0 with identical permissions block except send_text flipped to True.
            v2 = _base_manifest(version="1.1.0")
            v2["contributes"]["workbench"][0]["capabilities"]["send_text"] = True
            v2_tar = root / "demo-1.1.0.tar.gz"
            sha2, size2 = _build_tarball(v2_tar, v2)
            index_file.write_text(
                json.dumps(
                    {
                        "index_version": 1,
                        "market_id": "test-mkt",
                        "name": "测试源",
                        "trust_tier": "private",
                        "updated_at": "2026-12-08T00:00:00Z",
                        "plugins": [
                            {
                                "id": "demo-im-app",
                                "manifest": v2,
                                "packages": [{"platforms": ["any"], "url": v2_tar.as_uri(), "sha256": sha2, "size_bytes": size2}],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            plugin_market.refresh_all_markets(paths, market_id="test-mkt")
            updates = plugin_market.check_available_updates(paths, include_official=False)
            self.assertEqual(updates["demo-im-app"]["upgrade_state"], "needs_permission")

            plan2 = plugin_market.preview_install(paths, "demo-im-app", market_id="test-mkt")
            self.assertTrue(plan2["requires_risk_ack"])
            self.assertTrue(plan2["permissions_diff"]["expanded"])
            self.assertTrue(plan2["permissions_diff"]["send_text_added"])

    def test_topic_threads_and_local_mark_read_capabilities_accepted(self):
        base = _base_manifest(version="1.4.0")
        mf_before = plugin_manifest.parse_manifest_dict(base)
        with_topics = _base_manifest(version="1.4.0")
        caps = with_topics["contributes"]["workbench"][0]["capabilities"]
        caps["topic_threads"] = True
        caps["local_mark_read"] = True
        mf_after = plugin_manifest.parse_manifest_dict(with_topics)
        caps_after = mf_after.workbench[0].capabilities_dict()
        self.assertTrue(caps_after["topic_threads"])
        self.assertTrue(caps_after["local_mark_read"])
        self.assertEqual(mf_before.permissions_digest, mf_after.permissions_digest)

    def test_im_interaction_capabilities_read_ones_free_write_ones_ask_again(self):
        base = _base_manifest(version="1.5.0")
        mf_before = plugin_manifest.parse_manifest_dict(base)

        # Read-side capabilities: accepted, and the permission digest does not move.
        reads = _base_manifest(version="1.5.0")
        read_keys = ("merge_forward_detail", "emoji_assets", "message_read_state", "search_in_chat", "search_remote_messages")
        reads["contributes"]["workbench"][0]["capabilities"].update(dict.fromkeys(read_keys, True))
        mf_reads = plugin_manifest.parse_manifest_dict(reads)
        self.assertTrue(all(mf_reads.workbench[0].capabilities_dict()[k] for k in read_keys))
        self.assertEqual(mf_before.permissions_digest, mf_reads.permissions_digest)

        # Each write capability changes the digest on its own and is named in the upgrade prompt.
        for key in ("forward_message", "recall_own_message", "edit_own_message"):
            with self.subTest(capability=key):
                writes = _base_manifest(version="1.6.0")
                writes["contributes"]["workbench"][0]["capabilities"][key] = True
                mf_write = plugin_manifest.parse_manifest_dict(writes)
                self.assertNotEqual(mf_reads.permissions_digest, mf_write.permissions_digest)
                diff = plugin_manifest.diff_permissions(
                    mf_reads.permissions.to_dict(),
                    mf_write.permissions.to_dict(),
                    old_workbench=mf_reads.workbench,
                    new_workbench=mf_write.workbench,
                )
                self.assertTrue(diff["expanded"])
                self.assertEqual(diff["added_write_grants"], [key])
                self.assertFalse(diff["send_image_added"])
                self.assertTrue(any(key in line for line in diff["added_summary"]))
                # Declared false is the same as not declared: older manifests keep their digest.
                off = _base_manifest(version="1.6.0")
                off["contributes"]["workbench"][0]["capabilities"][key] = False
                self.assertEqual(plugin_manifest.parse_manifest_dict(off).permissions_digest, mf_before.permissions_digest)

        bad = _base_manifest(version="1.7.0")
        bad["contributes"]["workbench"][0]["capabilities"]["forward_message"] = "yes"
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.parse_manifest_dict(bad)
        unknown = _base_manifest(version="1.7.0")
        unknown["contributes"]["workbench"][0]["capabilities"]["recall_any_message"] = True
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.parse_manifest_dict(unknown)


if __name__ == "__main__":
    unittest.main()
