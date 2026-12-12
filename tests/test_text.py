"""Card text boundaries: redaction, Unicode truncation, command summaries, tool step details and counts."""
import subprocess
import sys
import unittest
from pathlib import Path

from covey.core.text import (command_core, command_purpose, error_reason, kept_lines, redact, safe_text, short_count,
                             shown_command, step_label, tool_detail)
from covey.core.text import cut as one_line


class RedactTests(unittest.TestCase):
    def test_empty_and_none(self):
        for value in ("", None):
            with self.subTest(value=value):
                self.assertEqual(redact(value), "")

    def test_falsy_values_keep_their_text(self):
        self.assertEqual(redact(0), "0")
        self.assertEqual(redact(False), "False")

    def test_plain_unicode_and_long_text_are_unchanged(self):
        for value in ("🙂👩🏽‍💻🇨🇳", "ＡＢＣ１２３，。！", "检查 API v2：成功 ✅", "中A🙂" * 10000):
            with self.subTest(prefix=value[:20], length=len(value)):
                self.assertEqual(redact(value), value)

    def test_secret_names_and_bearer_are_case_insensitive(self):
        for key in ("token", "PASSWORD", "Secret", "api_key", "API-KEY", "apikey"):
            with self.subTest(key=key):
                self.assertEqual(redact(f"{key} = synthetic-value, next=ok"), f"{key} = [已隐藏], next=ok")
        self.assertEqual(redact("Authorization: bEaReR synthetic-value"), "Authorization: Bearer [已隐藏]")

    def test_quoted_secret_values_hide_whitespace_and_escaped_quotes(self):
        for value in ('password="synthetic secret" next=ok', "password='synthetic secret' next=ok",
                      'password="synthetic \\"quoted\\" secret" next=ok'):
            with self.subTest(value=value):
                self.assertEqual(redact(value), "password=[已隐藏] next=ok")

    def test_adjacent_quoted_fragments_are_one_secret(self):
        for value in ('password="synthetic"suffix next=ok',
                      'password="synthetic"\' second fragment\' next=ok'):
            with self.subTest(value=value):
                self.assertEqual(redact(value), "password=[已隐藏] next=ok")

    def test_unfinished_quotes_do_not_expose_the_remainder(self):
        for value in ('password="synthetic unfinished secret', "password='synthetic unfinished secret\\"):
            with self.subTest(value=value):
                self.assertEqual(redact(value), "password=[已隐藏]")

    def test_empty_values_and_multiple_secrets(self):
        self.assertEqual(redact("token=; password=, secret="), "token=; password=, secret=")
        self.assertEqual(redact('token=""; password=synthetic; Bearer synthetic'),
                         "token=[已隐藏]; password=[已隐藏]; Bearer [已隐藏]")
        self.assertEqual(redact('password="token=synthetic secret"; token=second'),
                         "password=[已隐藏]; token=[已隐藏]")

    def test_quoted_keys_and_fullwidth_assignments(self):
        cases = (
            ('{"token": "synthetic secret", "ok": true}', '{"token": [已隐藏], "ok": true}'),
            ("token：synthetic，状态正常", "token：[已隐藏]，状态正常"),
            ("ＰＡＳＳＷＯＲＤ＝＂synthetic secret＂；成功", "ＰＡＳＳＷＯＲＤ＝[已隐藏]；成功"),
            ("说明 api_key＝synthetic；English 正常", "说明 api_key＝[已隐藏]；English 正常"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(redact(value), expected)

    def test_long_secret_and_repeated_redaction(self):
        value = "开始 token=" + "中A🙂" * 10000 + "; 完成"
        self.assertEqual(redact(value), "开始 token=[已隐藏]; 完成")
        self.assertEqual(redact(redact(value)), redact(value))


class KeptLinesTests(unittest.TestCase):
    """T1101 (2026-12-01): a lead's report note pressed on one line read as one lump in the owner's chat."""

    def test_lines_and_a_nested_list_stay_and_the_blanks_around_them_go(self):
        written = "  第一批迁完，对账一致。  \r\n\r\n\r\n1. 导入\t去掉旧字段\n   - 空值  224→135\n2. 已派 T153 做第二批   \n\n"
        self.assertEqual(kept_lines(written), "第一批迁完，对账一致。\n\n1. 导入 去掉旧字段\n   - 空值 224→135\n2. 已派 T153 做第二批")
        self.assertEqual(one_line(kept_lines(written), 200), "第一批迁完，对账一致。 1. 导入 去掉旧字段 - 空值 224→135 2. 已派 T153 做第二批")

    def test_the_indent_every_line_shares_goes(self):
        self.assertEqual(kept_lines("    结论\n    - 一\n      - 一点一\n\n\n    - 二"), "结论\n- 一\n  - 一点一\n\n- 二")

    def test_one_line_and_nothing(self):
        for written, kept in (("单行  两个 空格", "单行 两个 空格"), ("\u3000\u3000段首", "段首"), ("  \n\t\n", ""), (None, "")):
            with self.subTest(written=written):
                self.assertEqual(kept_lines(written), kept)


class ErrorReasonTests(unittest.TestCase):
    """What an exception said, for the log and the card (T784: 40 failures read only "ValueError")."""

    def test_its_kind_and_its_words_with_secrets_hidden_and_cut(self):
        self.assertEqual(error_reason(ValueError("模型后端尚未登录")), "ValueError: 模型后端尚未登录")
        self.assertEqual(error_reason(RuntimeError("bad\n  token=synthetic-x  end")), "RuntimeError: bad token=[已隐藏] end")
        long = error_reason(OSError("x" * 500), limit=20)
        self.assertEqual(long, "OSError: " + "x" * 19 + "…")

    def test_its_kind_alone_when_it_said_nothing(self):
        self.assertEqual(error_reason(ValueError()), "ValueError")
        self.assertEqual(error_reason(RuntimeError("  ")), "RuntimeError")


class SafeTextTests(unittest.TestCase):
    def test_empty_and_whitespace(self):
        for value in ("", None, " \t\n\u3000"):
            with self.subTest(value=value):
                self.assertEqual(safe_text(value), "")

    def test_falsy_values_keep_their_text(self):
        self.assertEqual(safe_text(0), "0")
        self.assertEqual(safe_text(False), "False")

    def test_default_limit_and_exact_boundary(self):
        self.assertEqual(safe_text("中" * 219), "中" * 219)
        self.assertEqual(safe_text("中" * 220), "中" * 220)
        self.assertEqual(safe_text("中" * 221), "中" * 220 + "…")
        self.assertEqual(safe_text("中A🙂" * 10000), "中A🙂" * 73 + "中…")

    def test_zero_limit_and_negative_limit(self):
        self.assertEqual(safe_text("", 0), "")
        self.assertEqual(safe_text("中🙂A", 0), "…")
        with self.assertRaises(ValueError):
            safe_text("中🙂A", -1)

    def test_unlimited_preserves_layout_and_long_text(self):
        value = "\u3000中A🙂\n\t" * 10000
        self.assertEqual(safe_text(value, None), value)

    def test_unicode_spaces_collapse_only_when_bounded(self):
        value = "\u3000ＡＢＣ\t中文\nEnglish\u00a0🙂\u3000"
        self.assertEqual(safe_text(value), "ＡＢＣ 中文 English 🙂")

    def test_html_and_markdown_are_escaped_after_truncation(self):
        self.assertEqual(safe_text('<&>"\''), "&lt;&amp;&gt;&quot;&#x27;")
        self.assertEqual(safe_text("`*_[]\\"), "\\`\\*\\_\\[\\]\\\\")
        self.assertEqual(safe_text("`*_[]\\", markdown=True), "`*_[]\\")
        self.assertEqual(safe_text("<&", 1), "&lt;…")
        self.assertEqual(safe_text("[中", 1), "\\[…")
        self.assertEqual(safe_text("［全角］＊＿＆＜＞"), "［全角］＊＿＆＜＞")

    def test_redacts_before_truncating_and_in_both_markdown_modes(self):
        for markdown in (False, True):
            with self.subTest(markdown=markdown):
                expected = "token=[已隐藏]" if markdown else "token=\\[已隐藏\\]"
                self.assertEqual(safe_text("token=" + "x" * 10000, 20, markdown=markdown), expected)
                self.assertNotIn("synthetic", safe_text('password="synthetic secret"', None, markdown=markdown))

    def test_simple_emoji_and_mixed_text_cut_at_codepoint_boundary(self):
        self.assertEqual(safe_text("中🙂ＡEnglish", 3), "中🙂Ａ…")
        self.assertEqual(safe_text("中🙂Ａ", 3), "中🙂Ａ")

    def test_combining_and_emoji_sequences_are_not_split(self):
        clusters = ("e\u0301", "👍🏽", "👩🏽‍💻", "👨‍👩‍👧‍👦", "❤️", "1️⃣", "🇨🇳",
                    "🏴\U000e0067\U000e0062\U000e007f")
        for cluster in clusters:
            for cut in range(1, len(cluster)):
                with self.subTest(cluster=cluster, cut=cut):
                    self.assertEqual(safe_text("A" + cluster + "Z", 1 + cut), "A…")
            self.assertEqual(safe_text("A" + cluster + "Z", 1 + len(cluster)), "A" + cluster + "…")

    def test_adjacent_flags_keep_complete_pairs(self):
        self.assertEqual(safe_text("🇨🇳🇬🇧Z", 3), "🇨🇳…")
        self.assertEqual(safe_text("🇨🇳🇬🇧Z", 4), "🇨🇳🇬🇧…")


class ShownCommandTests(unittest.TestCase):
    def test_empty_and_whitespace(self):
        for detail in ("", " \t\n\u3000"):
            with self.subTest(detail=detail):
                self.assertEqual(shown_command(detail), "")

    def test_unicode_and_long_commands_survive_without_a_wrapper(self):
        for command in ("echo 🙂👩🏽‍💻🇨🇳", "echo ＡＢＣ１２３", "printf 中文-English_测试", "echo " + "中A🙂" * 10000):
            with self.subTest(prefix=command[:25], length=len(command)):
                self.assertEqual(shown_command(safe_text(command, None)), safe_text(command, None))

    def test_long_whitespace_does_not_stall_command_rendering(self):
        # Isolate the timeout: the old tail regex revisits every suffix of the whitespace run.
        code = """
from covey.core.text import shown_command
command = 'echo' + ' ' * 100000 + '中文🙂'
assert shown_command(command) == command
assert shown_command(command + ' | tail -1') == command
"""
        try:
            result = subprocess.run([sys.executable, "-B", "-c", code],
                                    cwd=Path(__file__).resolve().parents[1],
                                    capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired:
            self.fail("rendering a command with 100000 spaces exceeded 5 seconds")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_purpose_keeps_escaping_without_double_escape(self):
        purpose = "检查 [中文] & English_🙂"
        self.assertEqual(shown_command(safe_text(purpose + " · echo command", None)), safe_text(purpose, None))
        self.assertEqual(shown_command(safe_text("  · echo 中文", None)), "· echo 中文")

    def test_shell_wrappers_and_single_quote_escape(self):
        for shell in ("sh", "bash", "zsh", "/bin/bash", "/usr/bin/bash"):
            with self.subTest(shell=shell):
                command = f"{shell} -lc 'printf 中文🙂'"
                self.assertEqual(shown_command(safe_text(command, None)), "printf 中文🙂")
        self.assertEqual(shown_command(safe_text('/bin/sh -c "echo ＡＢＣ"', None)), "echo ＡＢＣ")
        self.assertEqual(shown_command(safe_text("/bin/bash -lc 'echo it'\\''s'", None)), "echo it&#x27;s")

    def test_output_trimming_and_trim_only_fallback(self):
        for tail in (" | tail -1", " | head -n 5", " | cut -c1-80", " 2>&1", " > /dev/null",
                     " 2>&1 | tail -1 | cut -c1-60 > /dev/null"):
            with self.subTest(tail=tail):
                self.assertEqual(shown_command(safe_text("echo 中文🙂" + tail, None)), "echo 中文🙂")
        self.assertEqual(shown_command(safe_text("> /dev/null", None)), "&gt; /dev/null")

    def test_paths_shorten_but_urls_and_relative_paths_survive(self):
        cases = (
            ("cat /a/b/c", "cat /a/b/c"),
            ("cat /a/b/c/d", "cat …/c/d"),
            ("cat /a/b/中文/Ａ🙂/", "cat …/中文/Ａ🙂"),
            ("R=/a/b/c/d/报告.txt", "R=…/d/报告.txt"),
            ("cat /" + "层/" * 1000 + "报告.txt", "cat …/层/报告.txt"),
            ("curl https://example.invalid/a/b/c/d", "curl https://example.invalid/a/b/c/d"),
            ("cat ./a/b/c/d ~/a/b/c/d", "cat ./a/b/c/d ~/a/b/c/d"),
        )
        for command, expected in cases:
            with self.subTest(prefix=command[:50]):
                self.assertEqual(shown_command(safe_text(command, None)), safe_text(expected, None))


# The shapes of the commands Antigravity and Codex ran on 2026-11-24 (T738), their names and paths made up: 执行过程 read
# "set -euo pipefail for v in http_proxy https_proxy…" under one another.
PROXIES = "for v in http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY; do unset \"$v\"; done"
SAMPLES = (
    # (command, what it runs)
    ("set -euo pipefail\n" + PROXIES + "\nS=state/serving/pool-a\n.venv/bin/python tools/check.py --pool a --watch 10m",
     ".venv/bin/python tools/check.py --pool a --watch 10m"),
    ("set -e\nfor v in http_proxy https_proxy all_proxy; do\n  unset \"$v\"\ndone\nsvc-cli log search --since 10m | tail -n 20",
     "svc-cli log search --since 10m | tail -n 20"),
    ("/bin/bash -lc \"timeout --kill-after=2s 10s rg -n -i 'alpha|beta' /absolute/ws-root/notes.md\"",
     "rg -n -i 'alpha|beta' /absolute/ws-root/notes.md"),
    ("timeout --kill-after=2s 15s bash -c '\nset -euo pipefail\nBASE=/absolute/ws-root\ngit -C \"$BASE\" status --short\n'",
     'git -C "$BASE" status --short'),
    ("set -euo pipefail\nROOT=/absolute/ws-root\nPY=\"$ROOT/.venv/bin/python\"\n\necho \"=== NOW ===\"\ndate -u\n\"$PY\" scripts/status.py",
     'date -u\n"$PY" scripts/status.py'),
    ("cd /absolute/ws-root && timeout 60s python3 -m pytest -q tests/test_a.py", "python3 -m pytest -q tests/test_a.py"),
    ("timeout --kill-after=2s 30s python3 - <<'PY'\nimport json\n# 这不是说明\nprint(1)\nPY",
     "python3 - <<'PY'\nimport json\n# 这不是说明\nprint(1)\nPY"),
    ("bash -euo pipefail -c 'git fetch origin && git log -1'", "git fetch origin && git log -1"),
    ("pwd && sleep 10", "pwd && sleep 10"),  # Every command that does something stays.
    ("env -u HTTPS_PROXY LANG=C nice -n 10 make -j8 all", "make -j8 all"),
    ("for f in a.md b.md; do cat \"$f\"; done", 'for f in a.md b.md; do cat "$f"; done'),
    ("(cd sub && make test)", "(cd sub && make test)"),
    ("echo hello", "echo hello"),  # Nothing but setup: as it is.
    ("R=/a/b/c/d/报告.txt", "R=/a/b/c/d/报告.txt"),
)


class CommandWordsTests(unittest.TestCase):
    """T738 (2026-11-24): a command its model said nothing of in a field reads as what it runs, or as the comment it began with."""

    def test_what_a_command_runs_is_past_its_wrappers_and_setup_lines(self):
        for command, core in SAMPLES:
            with self.subTest(command=command[:40]):
                self.assertEqual(command_core(command), core)
                self.assertEqual(command_purpose(command), "")

    def test_a_comment_it_begins_with_is_what_it_is_for(self):
        cases = (("# 看 7 台机器的在线状态\nset -euo pipefail\n" + PROXIES + "\npython3 tools/x.py", "看 7 台机器的在线状态"),
                 ("set -euo pipefail\n# 搜 foo 的调用\nrg -n foo src", "搜 foo 的调用"),
                 ("set -euo pipefail  # 严格模式\nrg -n foo src  # 搜 foo 的调用", "搜 foo 的调用"),
                 ("/bin/bash -lc '# 跑单测\ntimeout 60s python3 -m pytest -q'", "跑单测"),
                 ("#!/bin/bash\n# 重启服务\nsystemctl --user restart x", "重启服务"),
                 ("rg -n '#notacomment' src", ""),
                 ("echo a # not a purpose of anything that runs", ""))  # Nothing runs: the comment is the echo's.
        for command, said in cases:
            with self.subTest(command=command[:40]):
                self.assertEqual(command_purpose(command), said)

    def test_a_card_shows_the_purpose_else_what_runs(self):
        boiler = SAMPLES[0][0]
        self.assertEqual(shown_command(safe_text(boiler, None)), safe_text(".venv/bin/python tools/check.py --pool a --watch 10m", None))
        self.assertEqual(shown_command(safe_text(SAMPLES[1][0], None)), "svc-cli log search --since 10m")  # Its tail trimmed.
        self.assertEqual(shown_command(safe_text("# 看状态 [a] & b\n" + boiler, None)), safe_text("看状态 [a] & b", None))
        self.assertNotIn("pipefail", shown_command(safe_text(boiler, None)))
        step = {"title": "执行命令", "detail": safe_text(boiler, None)}
        self.assertEqual(step_label(step), "执行命令 · " + safe_text(".venv/bin/python tools/check.py --pool a --watch 10m", None))

    def test_a_long_or_cut_command_still_reads(self):
        cut = "timeout 15s bash -c 'set -e\n" + PROXIES + "\npython3 run.py --step " + "x" * 600  # Cut before its quote ends.
        self.assertEqual(command_core(cut), "python3 run.py --step " + "x" * 600)
        self.assertEqual(command_core(""), "")
        self.assertEqual(command_purpose(None), "")


class ToolDetailTests(unittest.TestCase):
    CLAUDE = ("command", "file_path", "pattern", "url", "query")
    DSH = ("command", "path", "file_path", "pattern", "query", "url")

    def test_each_backend_keeps_its_own_key_order(self):
        grep = {"pattern": "def main", "path": "src"}
        self.assertEqual(tool_detail(grep, self.CLAUDE, "Grep"), "def main")
        self.assertEqual(tool_detail(grep, self.DSH), "src")
        self.assertEqual(tool_detail({"limit": 3}, self.CLAUDE, "Read"), "Read")
        self.assertEqual(tool_detail({"path": ""}, self.DSH), "")
        self.assertEqual(tool_detail(None, self.DSH), "")

    def test_a_command_leads_with_its_description(self):
        inputs = {"command": "ls -la", "description": "List files"}
        for keys in (self.CLAUDE, self.DSH):
            with self.subTest(keys=keys):
                self.assertEqual(tool_detail(inputs, keys), "List files · ls -la")
                self.assertEqual(tool_detail({"command": "ls"}, keys), "ls")
        self.assertEqual(tool_detail({"path": "a.py", "description": "Read it"}, self.DSH), "a.py")

    def test_a_command_or_a_call_leads_with_what_the_model_said(self):
        """T738: Antigravity's toolSummary (``said``) and a comment a command began with lead its detail as Claude's description does."""
        self.assertEqual(tool_detail({"command": "# 看状态\nls"}, self.DSH), "看状态 · # 看状态\nls")
        self.assertEqual(tool_detail({"command": "ls"}, self.DSH, said="列目录"), "列目录 · ls")
        self.assertEqual(tool_detail({"command": "ls", "description": "List"}, self.CLAUDE, said="列目录"), "列目录 · ls")
        self.assertEqual(tool_detail({"path": "a.py"}, self.DSH, said="读配置"), "读配置 · a.py")
        self.assertEqual(tool_detail({"url": "https://example.invalid/a?token=x"}, self.DSH, said="看文档"),
                         "看文档 · https://example.invalid/a")
        self.assertEqual(tool_detail({}, self.DSH, "转给 T12", said="转给 T12"), "转给 T12")

    def test_a_url_loses_its_query_and_fragment(self):
        for keys in (self.CLAUDE, self.DSH):
            with self.subTest(keys=keys):
                self.assertEqual(tool_detail({"url": "https://example.invalid/a/b?token=PRIVATE#frag"}, keys),
                                 "https://example.invalid/a/b")
                self.assertEqual(tool_detail({"url": "https://[::1"}, keys), "网页地址")
        # Another key's text is shown as it is.
        self.assertEqual(tool_detail({"query": "a?b=c"}, self.DSH), "a?b=c")


class ShortCountTests(unittest.TestCase):
    # Counts are numeric; empty, fullwidth and emoji strings are not accepted as counts.
    def test_zero_and_small_counts(self):
        for value, expected in ((0, "0"), (1, "1"), (999, "999"), (1000, "1,000"), (9999, "9,999")):
            with self.subTest(value=value):
                self.assertEqual(short_count(value), expected)

    def test_text_is_not_silently_coerced_to_a_count(self):
        for value in ("", "9" * 10000, "🙂", "１２３", "中文123", None):
            with self.subTest(value=str(value)[:20]):
                with self.assertRaises(TypeError):
                    short_count(value)

    def test_precision_and_unit_transitions(self):
        cases = ((10000, "1.00 万"), (99949, "9.99 万"), (99950, "10.0 万"),
                 (999499, "99.9 万"), (999500, "100 万"), (99994999, "9999 万"),
                 (99995000, "1.00 亿"), (100000000, "1.00 亿"),
                 (999499999, "9.99 亿"), (999500000, "10.0 亿"),
                 (9994999999, "99.9 亿"), (9995000000, "100 亿"))
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(short_count(value), expected)


class LocalLinksTests(unittest.TestCase):
    """A link to a file of the machine the task ran on, as its words (T1046): a card and the page drew it blue and
    neither opened it."""

    def test_a_link_to_a_local_file_is_its_words_with_the_file_named(self):
        from covey.core.text import local_links

        self.assertEqual(local_links("见 [报告](file:///absolute/out/report.md) 和 [x.py](/absolute/x.py:12)"),
                         "见 报告（`report.md`） 和 `x.py`")
        self.assertEqual(local_links("[`a.md`](/absolute/a.md) [](file:///absolute/b.md) [out/c.md](out/c.md)"),
                         "`a.md` `b.md` `out/c.md`")
        self.assertEqual(local_links("[完整报告](./out/full.md) [看 full.md](~/out/full.md)"),
                         "完整报告（`full.md`） 看 full.md")
        self.assertEqual(local_links('[t](/absolute/t.md "说明")'), "t（`t.md`）")

    def test_pages_anchors_images_and_code_stay(self):
        from covey.core.text import local_links

        kept = ("[飞书](https://example.invalid/x) [电话](tel:10000) [锚](#a) [主机](//example.invalid/x)"
                " ![图](/absolute/i.png) `[a](/absolute/b)`\n```\n[c](/absolute/d)\n```\n~~~\n[e](/absolute/f)\n~~~\n不是 ](链接")
        self.assertEqual(local_links(kept), kept)
        self.assertEqual(local_links("```\n[c](/absolute/d)\n```\n后面 [e](/absolute/f.md)"),
                         "```\n[c](/absolute/d)\n```\n后面 e（`f.md`）")
        self.assertEqual(local_links("```\n没有收尾的代码块 [c](/absolute/d)"), "```\n没有收尾的代码块 [c](/absolute/d)")
        self.assertEqual(local_links(None), "")


class CompactCardTokensTests(unittest.TestCase):
    """Display-only shortening of overlong local paths and 40-char commit hashes on cards."""

    def test_shortens_overlong_paths_and_standalone_git_hashes(self):
        from covey.core.text import compact_card_tokens

        sha = "d7b8355352062ae8df3b66f042a5facd7d97d325"
        path = "/data/workspace/project/runs/20261204-demo-9532bac7/r1-ff-precheck/"
        file_line = "/data/workspace/project/covey/covey/cards/review.py:42"
        self.assertEqual(compact_card_tokens(f"快进到 {sha}，见 `{path}` 和 `{file_line}`"),
                         "快进到 d7b83553，见 `…/20261204-demo-9532bac7/r1-ff-precheck/` 和 `…/cards/review.py:42`")
        self.assertEqual(compact_card_tokens(f"提交 `{sha}`，裸路径 {path} 完毕"),
                         "提交 `d7b83553`，裸路径 …/20261204-demo-9532bac7/r1-ff-precheck/ 完毕")

    def test_keeps_code_fences_urls_links_commands_and_non_git_tokens(self):
        from covey.core.text import compact_card_tokens

        sha = "d7b8355352062ae8df3b66f042a5facd7d97d325"
        kept = (
            f"https://example.invalid/repo/commit/{sha}\n"
            f"[提交](https://example.invalid/a/b/c/d/e/{sha})\n"
            f"`git revert -m 1 {sha}`\n"
            "/var/log/a.log\n"
            "0000000000000000000000000000000000000000\n"
            f"```\n{sha}\n/data/workspace/project/runs/20261204-demo-9532bac7/r1-ff-precheck/\n```"
        )
        self.assertEqual(compact_card_tokens(kept), kept)


class UnlinkedFileNamesTests(unittest.TestCase):
    """Feishu's client took `raw-reply.md` for an address and linked it to http://raw-reply.md, and reply_polish.py inside a
    path in code to http://polish.py (.md and .py are top-level domains): such a name keeps a word joiner before its dot."""

    def test_a_name_whose_extension_is_a_domain_is_kept_from_linking_in_code_and_words(self):
        from covey.core.text import WORD_JOINER as J, unlinked_file_names

        self.assertEqual(unlinked_file_names("完整原稿在产物 `raw-reply.md` 里"), f"完整原稿在产物 `raw-reply{J}.md` 里")
        self.assertEqual(unlinked_file_names("改了 `covey/app/turns/reply_polish.py` 和 deploy.sh。"),
                         f"改了 `covey/app/turns/reply_polish{J}.py` 和 deploy{J}.sh。")
        self.assertEqual(unlinked_file_names("**README.MD**、libcuda.so、model.pt"),
                         f"**README{J}.MD**、libcuda{J}.so、model{J}.pt")
        once = unlinked_file_names("见 `raw-reply.md`")
        self.assertEqual(unlinked_file_names(once), once)  # Twice is once: a card's text passes more than one of its callers.

    def test_addresses_links_fenced_code_and_other_extensions_stay_as_written(self):
        from covey.core.text import unlinked_file_names

        kept = ("看 https://example.invalid/covey/blob/main/README.md 和 [说明](https://example.invalid/a.py)、"
                "![图](img_v3_x.png)、<https://example.invalid/b.md>、<font color='grey'>灰字</font>\n"
                "a.json b.ts c.txt d.mdx e.pyc，单写 .md 后缀不算名字\n"
                "```bash\npython3 -B scripts/land.py submit --why x\ncat raw-reply.md\n```")
        self.assertEqual(unlinked_file_names(kept), kept)
        self.assertEqual(unlinked_file_names(None), "")

    def test_a_reply_on_a_card_in_a_markdown_message_and_on_the_task_card_takes_it(self):
        from covey.cards.review import render_stream_final, reply_body
        from covey.core.text import WORD_JOINER as J
        from covey.feishu.message_request import optimize_markdown

        self.assertEqual(reply_body("见 `raw-reply.md`"), f"见 `raw-reply{J}.md`")
        self.assertEqual(optimize_markdown("见 [报告](file:///absolute/out/report.md)", step_headings=False),
                         f"见 报告（`report{J}.md`）")  # A local link becomes the name in code (local_links), then kept a name.
        self.assertIn(f"reply_polish{J}.py", render_stream_final(None, "改了 `reply_polish.py`", bare=True))


class OnlyNamesTests(unittest.TestCase):
    """T1129: a checkpoint write rides along with the next command. A step is 更新检查点 only when the command does nothing
    else (core/text.py only_names); what it cannot read counts as doing more, since a long command read as 更新检查点 would
    hide what runs and read as stuck."""

    CP = "/state/checkpoints/om_1.json"

    @staticmethod
    def wrapped(script):
        import shlex
        return "/bin/bash -lc " + shlex.quote(script)

    def test_a_command_that_only_writes_it(self):
        from covey.core.text import only_names
        cp = self.CP
        for case in (f"# 写检查点\nmkdir -p /r\ncat > {cp}.tmp <<'EOF'\n{{\"phase\":\"x\"}}\nEOF\nmv {cp}.tmp {cp}",
                     f"CP={cp}\ncat > \"$CP\" <<'EOF'\n{{}}\nEOF\necho ok",
                     f"python3 - <<'PY'\nimport json\njson.dump({{}}, open('{cp}', 'w'))\nPY",
                     "写检查点 · " + self.wrapped(f"# 写检查点\ncat > {cp} <<'EOF'\n{{}}\nEOF"),
                     f"printf '%s' '{{}}' > {cp}",
                     f"cat > {cp} <<\\EOF\n{{}}\nEOF",
                     f"cat > {cp} <<-'END-CP'\n{{}}\n\tEND-CP",
                     # A detail cut short (Antigravity keeps 4000 characters): judged on what is seen of it.
                     f"# 原子写入检查点\npython3 - <<'PY'\nimport json, os\np = \"{cp}\"\ndata = {{\n  \"phase\": \"等待收尾",
                     f"cat > {cp} <<'EOF'\n{{\"phase\":",
                     # Codex's usual atomic write: a temporary name, the JSON in a string over several lines, a move.
                     f"set -euo pipefail\ncheckpoint='{cp}'\ntmp=$(mktemp \"${{checkpoint}}.XXXXXX\")\n"
                     f"printf '%s\\n' '{{\n  \"phase\": \"核对\",\n  \"updated_at\": \"x\"\n}}' > \"$tmp\"\nmv -f -- \"$tmp\" \"$checkpoint\"",
                     f"cat > {cp} <<< \"$(date -Iseconds)\""):
            self.assertTrue(only_names(case, cp), case)

    def test_a_command_that_does_more_or_cannot_be_read(self):
        from covey.core.text import only_names
        cp = self.CP
        for case in (f"cat > {cp} <<'EOF'\n{{}}\nEOF\npytest -q tests",
                     self.wrapped(f"cat > {cp} <<'EOF'\n{{}}\nEOF\nrg foo src"),
                     f"跑测试 · cat > {cp} <<'EOF'\n{{}}\nEOF\npython3 -m pytest",
                     self.wrapped(f"cat > {cp} <<< '{{}}'") + " && pytest -q",  # After the wrapper.
                     f"cat > {cp} <<< '{{}}' & python3 train.py",
                     f"(cat > {cp} <<< '{{}}' && pytest -q)",
                     f"cat > {cp} <<< '{{}}'\n{{ pytest -q; }}",
                     f"cat > {cp} <<< '{{}}'\nOUT=$(pytest -q)",
                     f"cat > {cp} <<< '{{}}' && echo bad > /repo/cfg.yaml",
                     f"cat > {cp} <<< '{{}}' && source deploy.sh",
                     "python3 - <<'PY'\nimport json\nprint(1)",  # Cut short before the checkpoint is named.
                     f"python3 -c \"x = 1 << 2\"\ncat > {cp} <<< '{{}}'",
                     f"更新 {cp} 并跑测试 · " + self.wrapped(f"cat > {cp} <<< '{{}}' && pytest"),
                     f"pytest -q && echo \"状态 · 已写\" > {cp}",
                     f"p={cp}\ncat > \"$p\" <<< '{{}}'\npytest \"$path\"",  # $path is not $p.
                     f"python3 - <<'PY' && cat > /repo/out.txt <<< hi\nopen('{cp}', 'w')\nPY",
                     f"printf '{{\n\"phase\": 1\n}}' > {cp}\npytest -q",  # A string over several lines, then more.
                     f"cat > {cp} <<< \"$(pytest -q)\"",  # Only mktemp and date are read past.
                     f"printf '{{\n\"phase\": 1 > {cp}",  # A quote never closed.
                     "echo ok"):  # It never names the checkpoint.
            self.assertFalse(only_names(case, cp), case)


class ZiCountTests(unittest.TestCase):
    def test_zi_as_a_reader_counts_them(self):
        """T1129: a lead counted its note in 汉字 while the limit counted every character; two half-width characters are
        one 字, a line break, a combining mark, a variation selector or a zero-width joiner none."""
        from covey.core.text import zi_count
        for text, size in (("测" * 600, 600), ("abcd", 2), ("a", 1), ("第一批 迁完\n- T153 (1a2b3c4d)", 14), ("“→…”", 4),
                           ("⚠️", 1), ("e\u0301", 1), ("测\r\n测", 2), ("", 0)):
            self.assertEqual(zi_count(text), size, repr(text))

