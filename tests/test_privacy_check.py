"""scripts/privacy_check.py：规则命中、行内和整文件豁免、清单文件的读取，以及核心集合要干净。"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import REPO

SPEC = importlib.util.spec_from_file_location("privacy_check", REPO / "scripts" / "privacy_check.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)

def rules(text, denylist=(), rel=""):
    return [rule for _, rule in check.scan_text(text, denylist, rel)]


class RuleTest(unittest.TestCase):
    def test_each_general_rule_hits(self):
        samples = {
            "飞书 open_id": "ou_" + "a1" * 16,
            "飞书 union_id": "on_" + "b2" * 16,
            "飞书 chat_id": "oc_" + "c3" * 16,
            "飞书消息 id": "om_" + "d4" * 16,
            "飞书 App ID": "cli_" + "a9" * 8,
            "私网 IP": "host 10.1.2.3 up",
            "内网 IPv6": "addr fd12:3456:789a::1 up",
            "令牌形状": "key sk-" + "x" * 24,
            "个人或公司路径 /mnt/bn": "/mnt/bn/team/data",
            "个人或公司路径 /opt/tiger": "/opt/tiger/entry.py",
            "个人路径 /home/<人名>": "/home/alice/work",
            "真实邮箱": "mail alice@corp.io now",
        }
        for rule, text in samples.items():
            with self.subTest(rule=rule):
                self.assertIn(rule, rules(text))

    def test_placeholders_and_ordinary_text_pass(self):
        for text in ("ou_xxx and oc_test", "bob@example.com", "git@github.com:me/repo.git",
                     "${REPO:-git@code.acme.invalid:org/tool.git}", "${REPO:+hg@code.acme.invalid:org/tool}",
                     "/home/user/x /home/tiger/y",
                     "pkg@1.5.2 and @scope/name@0.15.0", "http://127.0.0.1:8080", "8.8.8.8", "192.0.2.5",
                     "[2001:db8::14]:443", "fe80::1%eth0", "::1", "fcde and fd12", "a:fd00:b"):
            with self.subTest(text=text):
                self.assertEqual(rules(text), [])

    def test_ssh_repo_exception_does_not_hide_real_emails_and_allowed_ips_are_scoped(self):
        self.assertEqual(rules("${EMAIL:-alice@corp.io}"), ["真实邮箱"])
        self.assertEqual(rules("foo-git@corp.io:note"), ["真实邮箱"])
        self.assertEqual(rules("-git@corp.io"), ["真实邮箱"])

        declared_v4 = "10." + "20.30.40"
        other_v4 = "10." + "99.88.77"
        declared_v6 = "fd12:3456:789a::1"
        other_v6 = "fd12:3456:789a::2"
        self.assertEqual(check.scan_text(f"endpoint http://{declared_v4}:8080", allowed_ips=(declared_v4,)), [])
        self.assertEqual(
            check.scan_text(f"a={declared_v4} b={other_v4}", allowed_ips=(declared_v4,)),
            [(1, "私网 IP")],
        )
        self.assertEqual(
            check.scan_text(f"addr {declared_v6}", allowed_ips=("FD12:3456:789A:0:0:0:0:1",)),
            [],
        )
        self.assertEqual(
            check.scan_text(f"addr {other_v6}", allowed_ips=(declared_v6,)),
            [(1, "内网 IPv6")],
        )

    def test_a_line_exemption_needs_a_reason(self):
        self.assertEqual(rules("/mnt/bn/x  # privacy: allow 测试里的挂载点"), [])
        self.assertEqual(rules("/mnt/bn/x  # privacy: allow"), ["个人或公司路径 /mnt/bn"])

    def test_the_file_exemption_only_covers_denylist_terms(self):
        denylist = [("内部名词 acmecorp", check.re.compile(r"acmecorp", check.re.I), ())]
        text = "# privacy: allow-file 测平台接口\nacmecorp and /mnt/bn/x"
        self.assertEqual(rules(text, denylist), ["个人或公司路径 /mnt/bn"])

    def test_the_file_exemption_is_a_comment_line_of_its_own(self):
        # AGENTS.md and docs/testing.md explained the syntax in prose, and that exempted both files whole (T672).
        denylist = [("内部名词 acmecorp", check.re.compile(r"acmecorp", check.re.I), ())]
        for text in ("<!-- privacy: allow-file 测平台接口 -->\nacmecorp", "x = 1\n  // privacy: allow-file 测平台接口\nacmecorp"):
            with self.subTest(text=text):
                self.assertEqual(rules(text, denylist), [])
        prose = "整个文件免查写 `privacy: allow-file <原因>`。\nacmecorp"
        self.assertEqual(rules(prose, denylist), ["内部名词 acmecorp"])


class DenylistTest(unittest.TestCase):
    def write(self, body):
        handle = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
        self.addCleanup(os.unlink, handle.name)
        handle.write(body)
        handle.close()
        return handle.name

    def test_terms_match_whole_words_without_case_and_comments_are_skipped(self):
        denylist = check.load_denylist(self.write("# c\n\nAcmeCorp\nsecret-box | skip=tests/\n"))
        self.assertEqual(rules("see ACMECORP docs", denylist), ["内部名词 AcmeCorp"])
        self.assertEqual(rules("acmecorpx and xacmecorp", denylist), [])
        self.assertEqual(rules("a secret-box", denylist), ["内部名词 secret-box"])
        self.assertEqual(rules("a secret-box", denylist, "tests/test_x.py"), [])

    def test_no_denylist_means_only_the_general_rules(self):
        self.assertEqual(check.load_denylist(None), [])

    def test_run_reports_file_line_and_rule(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "a.md").write_text("ok\nsee acmecorp\n")
            (Path(root) / "docs/history").mkdir(parents=True)
            (Path(root) / "docs/history/old.md").write_text("acmecorp\n")
            deny = self.write("acmecorp\n")
            self.assertEqual(check.run(["a.md", "docs"], deny, Path(root)), ["a.md:2: 内部名词 acmecorp"])
            self.assertEqual(check.run(["a.md"], None, Path(root)), [])


class SinceTest(unittest.TestCase):
    """--since: the files a branch changed, so a hand-in is checked in seconds and main's old hits do not hold it."""

    def test_only_the_core_files_changed_since_the_fork_point_are_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git(*args):
                subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)

            git("init", "-q", "-b", "main")
            git("config", "user.name", "t")
            git("config", "user.email", "t@example.com")
            for rel, text in (("docs/old.md", "acmecorp on main already\n"), ("docs/kept.md", "ok\n"),
                              ("tests/gone.py", "x = 1\n")):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text)
            git("add", "-A")
            git("commit", "-q", "-m", "base")
            git("checkout", "-q", "-b", "topic")
            (root / "docs/kept.md").write_text("ok\nsee acmecorp\n")
            (root / "docs/history").mkdir()
            (root / "docs/history/h.md").write_text("acmecorp\n")
            (root / "formal").mkdir()
            (root / "formal/f.lean").write_text("acmecorp\n")
            (root / "tests/gone.py").unlink()
            git("add", "-A")
            git("commit", "-q", "-m", "change")
            (root / "tests/new_sample.py").write_text("SAMPLE = 'acmecorp'\n")  # Not committed yet: still checked.

            changed = check.changed_since("main", root)
            self.assertEqual(sorted(changed), ["docs/history/h.md", "docs/kept.md", "tests/new_sample.py"])
            deny = Path(tmp) / ".git" / "words.txt"
            deny.write_text("acmecorp\n")
            self.assertEqual(sorted(check.run(changed, str(deny), root)),
                             ["docs/kept.md:2: 内部名词 acmecorp", "tests/new_sample.py:1: 内部名词 acmecorp"])


class CoreTest(unittest.TestCase):
    def test_the_core_set_is_clean_by_the_general_rules(self):
        self.assertEqual(check.run(check.CORE, None), [])
    # With an extension's denylist: that extension's test (it keeps the list).


if __name__ == "__main__":
    unittest.main()
