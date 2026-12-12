"""What the cards say, checked against docs/ui.md 第 6 节 (buttons) and 第 7 节 (文案): the golden samples (tests/golden/cards.json.xz),
which the real card builders draw, and for the buttons a text names, the code too.

- Buttons a text names (点“X”, 点「X」) are buttons that exist: on a golden card, in 第 6 节's table, or drawn by the code.
- Chinese typography: full-width punctuation next to Chinese, “” not straight quotes, no stacked punctuation; a space
  between Chinese and Latin letters or digits, but the narrow durations (45秒, 1分05秒, 第 7 节's exception) and the
  fixtures' own words.
- Words 第 7 节 does not write: 成功, 已为你, 请注意, 温馨提示, 您, exclamation marks, the marketing words it lists.
- A button of Covey's own reads 2 to 5 Chinese characters and is not a vague 确定 / 提交 / 好 / 改.

Each exemption says why. The web page's words are its own tests' (web/scripts/words.test.mjs).
"""
from __future__ import annotations

import ast
import html
import json
import lzma
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GOLDEN = REPO / "tests" / "golden" / "cards.json"
PACKED = GOLDEN.with_name("cards.json.xz")
UI = REPO / "docs" / "ui.md"
HAN = re.compile("[一-鿿]")


def golden() -> dict:
    text = GOLDEN.read_text(encoding="utf-8") if GOLDEN.exists() else lzma.decompress(PACKED.read_bytes()).decode("utf-8")
    return json.loads(text)


def walk(value):
    """Every dict inside ``value``."""
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from strings(item)


def button_text(node) -> str:
    text = node.get("text")
    return str(text.get("content") or "") if isinstance(text, dict) else ""


def buttons(card):
    """(text, name) of every button of ``card``."""
    for node in walk(card):
        if node.get("tag") == "button":
            yield button_text(node), str(node.get("name") or "")


CODE = re.compile(r"```.*?```", re.S)
INLINE = re.compile(r"`[^`\n]*`")
TAGS = re.compile(r"</?(?:font|a|at|text_tag)[^>]*>")
LINK = re.compile(r"\]\([^)]*\)")
URL = re.compile(r"https?://\S+")


def readable(text) -> str:
    """``text`` as people read it: no code, tags, link targets, addresses or bold marks, entities unescaped."""
    for pattern in (CODE, INLINE, TAGS, LINK, URL):
        text = pattern.sub(" ", text)
    return html.unescape(text.replace("**", ""))


def shown(cards):
    """(sample, readable text) of what the samples show: every content string, every string of a sample that is text."""
    for name, card in cards.items():
        if isinstance(card, dict):
            for node in walk(card):
                for key in ("content",):
                    if isinstance(node.get(key), str):
                        yield name, readable(node[key])
        else:
            for text in strings(card):
                yield name, readable(text)


def code_literals():
    """(path, line, text) of covey/'s string literals outside docstrings."""
    for path in sorted((REPO / "covey").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = {id(node.body[0].value) for node in ast.walk(tree)
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body
                and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                yield path.relative_to(REPO).as_posix(), node.lineno, node.value


BUTTON_CALLS = {"text_button", "button", "topic_button", "callback_button", "column_button", "url_button", "link_button",
                "row_button"}


def code_buttons() -> set:
    """The first string literal of each button call in covey/ (a label the code draws)."""
    found = set()
    for path in sorted((REPO / "covey").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                if name in BUTTON_CALLS:
                    found.add(node.args[0].value)
    return found


def doc_buttons() -> set:
    """第 6 节's table: the 叫法 column."""
    section = UI.read_text(encoding="utf-8").split("\n## 6. 按钮\n", 1)[1].split("\n## ", 1)[0]
    names = set()
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 3 and cells[1] not in ("叫法",) and not set(cells[1]) <= set("-"):
            names.add(cells[1])
    return names


# G3 -------------------------------------------------------------------------------------------------------------------
REF = re.compile(r"(?:点击?|点开|点一下)\s*[“「]([^”」\n]{1,16})[”」]")
BUTTON_EXEMPT = (  # (where: a path or a sample's prefix, the name, why)
    ("covey/cards/web_login.py", "用飞书登录", "a button of the web page's login screen, not of a card"),
    ("covey/service/web_selfhost.py", "用飞书登录", "the same"),
    ("web_login.", "用飞书登录", "the same"),
    ("covey/app/butler/butler_knowledge.py", "改记进记忆", "a button of the web page's 待审核"),
    ("covey/app/proxy/proxy.py", "网页端登录", "代答's button, its label passed in a variable"),
    ("covey/app/proxy/proxy_commands.py", "网页端登录", "the same"),
    ("covey/cards/proxy_resend.py", "按建议回复", "代答's resend card's button, its label in a variable"),
    ("covey/core/proxy.py", "按建议回复", "the same"),
    ("covey/app/proxy/proxy_panel.py", "加入全体成员", "代答's member card's button, its label in a variable"),
    ("covey/service/installer.py", "创建", "a button of the Feishu open platform's page"),
    ("covey/service/installer.py", "开通并授权", "the same"),
    ("covey/service/web_selfhost.py", "高级", "the browser's certificate warning page"),
    ("covey/app/launch/launch_submit.py", "使用所选目录", "the 选目录 card of an older release's workspace choice, still answered"),
    ("covey/app/butler/butler_topics.py", "停", "the butler's own wording of the board's 停 in what it tells the model"),
    ("covey/core/welcome.py", "＋ 添加工作区…", "the welcome text of a deployment without a home directory (manual install)"),
    ("covey/app/model_council.py", "请主模型决断", "the council card's button (cards/council_card.py)"),
    ("covey/core/welcome.py", "添加此目录", "the same"),
)


# G4 -------------------------------------------------------------------------------------------------------------------
LATIN = re.compile(r"(?<=[一-鿿])[A-Za-z]|[A-Za-z](?=[一-鿿])")
DIGIT = re.compile(r"(?<=[一-鿿])\d|\d(?=[一-鿿])")
HALF = re.compile(r"(?<=[一-鿿])[,;!?]|[,;!?](?=[一-鿿])|(?<=[一-鿿]):(?![\d/ ])|(?<=[一-鿿])\(|\)(?=[一-鿿])")
STRAIGHT = re.compile(r"\"[^\"\n]*[一-鿿][^\"\n]*\"")
STACKED = re.compile(r"[。，；：]{2,}|[！？!?]{2,}|[。，、；：][。，、；：]")
# The narrow places' compact numbers (第 7 节's exception, core/metrics.py): taken out before the spacing rules.
COMPACT = (
    re.compile(r"\d+(?:小时|时|分钟?|秒|天)(?:\d+(?:分|秒))*"),
    re.compile(r"\d+(?:\.\d+)?万"),
    re.compile(r"(?:成员|联系人|群)\d+"),
)
TYPE_EXEMPT = (  # (sample prefix, the words, why): the owner's own words in a fixture are his, not Covey's.
    ("", "pin？", "the owner's own title in a fixture (你为啥没有pin？)"),
    ("", "github", "the owner's own words in a fixture"),
    ("", "Covey开发机", "the owner's own title in a fixture"),
    ("", "这个session", "the owner's own title in a fixture"),
    ("", "雷电5", "the owner's own device name in a fixture"),
)


# G5 -------------------------------------------------------------------------------------------------------------------
BANNED = {
    "成功": re.compile("成功"),
    "已为你": re.compile("已为你|已帮你|为您"),
    "请注意": re.compile("请注意"),
    "温馨提示": re.compile("温馨"),
    "您": re.compile("您"),
    "感叹号": re.compile(r"！|(?<=[一-鿿])!"),
    "营销词": re.compile("一键|轻松|强大|极致|全新|畅享|尽享|赋能|无缝|完美|神器|惊喜|黑科技|颠覆|秒杀"),
}
BANNED_EXEMPT = (  # (sample prefix, the words, why)
)


# G6 -------------------------------------------------------------------------------------------------------------------
VAGUE = {"确定", "确认", "提交", "好", "好的", "改", "是", "否", "OK", "ok"}
LENGTH_EXEMPT = {  # A button of more than five Chinese characters, kept for now: why.
    "停止自动重试": "the name 第 6 节 and the docs use for the cancel of a pending retry; a shorter one is the owner's to choose",
    "扫码自动补齐": "the app setup card's one action, named after what the owner does; renaming is the owner's to choose",
    "重新扫码补齐": "the same card after a failed scan",
    "撤销最近一次": "the 看板's undo of the last 不管了; renaming is the owner's to choose",
    "提交反馈，重新讨论": "a question card's feedback submit (beside 提交回答); renaming is the owner's to choose",
    "对话和文件都回退": "the rewind card's choice that says what both rewind; the two choices read side by side",
    "撤销已导入的": "the first import's undo; renaming is the owner's to choose",
}


def own_buttons(cards):
    """(sample, text) of Covey's own buttons: not a question's options (``pick_``) nor 反馈第 N 组 (the question in it)."""
    for name, card in cards.items():
        for text, element in buttons(card):
            if element.startswith("pick_") or re.match(r"反馈第 \d+ 组", text):
                continue
            yield name, text


def exempt(table, name, text) -> bool:
    return any(name.startswith(where) and words in text for where, words, _ in table)


class ButtonNamesTest(unittest.TestCase):
    """G3: a text that tells the owner to click a button names one that exists."""

    def test_the_buttons_a_text_names_exist(self):
        cards = golden()
        known = {text for card in cards.values() for text, _ in buttons(card)} | doc_buttons() | code_buttons()
        found, used = [], set()
        texts = [(name, text) for name, card in cards.items() for text in strings(card)]
        texts += [(path, text) for path, _, text in code_literals()]
        for where, text in texts:
            for match in REF.finditer(text):
                label = match.group(1).strip()
                if label in known or re.sub(r"#\S+", "#N", label) in known:
                    continue
                kept = [entry for entry in BUTTON_EXEMPT if where.startswith(entry[0]) and entry[1] == label]
                if kept:
                    used.update(entry[:2] for entry in kept)
                else:
                    found.append(f"{where}: 点“{label}”")
        self.assertEqual(sorted(set(found)), [], "a text names a button no card has (docs/ui.md 第 6 节): name the button as "
                                                 "it is now, or list it in BUTTON_EXEMPT with why")
        self.assertEqual({entry[:2] for entry in BUTTON_EXEMPT}, used, "a BUTTON_EXEMPT entry matches nothing any more: remove it")


class TypographyTest(unittest.TestCase):
    """G4: 第 7 节's typography on what the cards show."""

    def found(self, pattern, *, compact=False):
        hits, used = [], set()
        for name, text in shown(golden()):
            seen = text
            if compact:
                for allowed in COMPACT:
                    seen = allowed.sub(" ", seen)
            for match in pattern.finditer(seen):
                around = seen[max(0, match.start() - 12):match.end() + 12]
                kept = [entry for entry in TYPE_EXEMPT if name.startswith(entry[0]) and entry[1] in around]
                if kept:
                    used.update(entry[:2] for entry in kept)
                else:
                    hits.append(f"{name}: …{around}…")
        return sorted(set(hits)), used

    def test_full_width_punctuation_and_quotes_next_to_chinese(self):
        for pattern in (HALF, STRAIGHT, STACKED):
            self.assertEqual(self.found(pattern)[0], [], pattern.pattern)

    def test_a_space_between_chinese_and_latin_or_digits(self):
        latin, used_latin = self.found(LATIN)
        digits, used_digits = self.found(DIGIT, compact=True)
        self.assertEqual(latin, [], "Chinese next to a Latin letter: put a space between (docs/ui.md 第 7 节)")
        self.assertEqual(digits, [], "Chinese next to a digit: put a space between, but a narrow duration (第 7 节)")
        self.assertEqual({entry[:2] for entry in TYPE_EXEMPT}, used_latin | used_digits,
                         "a TYPE_EXEMPT entry matches nothing any more: remove it")

    def test_the_rules_match_what_they_are_for(self):
        self.assertTrue(LATIN.search("提交到github上"))
        self.assertIsNone(LATIN.search("提交到 GitHub 上"))
        self.assertTrue(HALF.search("好的,继续"))
        self.assertIsNone(HALF.search("10:30 开始"))
        self.assertTrue(STRAIGHT.search('点"停止"'))
        self.assertTrue(STACKED.search("真的吗？？"))
        self.assertEqual(COMPACT[0].sub(" ", "用时 11分26秒"), "用时  ")


class BannedWordsTest(unittest.TestCase):
    """G5: 第 7 节's words not to write, on what the cards show."""

    def test_no_card_writes_them(self):
        found, used = [], set()
        for name, text in shown(golden()):
            for word, pattern in BANNED.items():
                for match in pattern.finditer(text):
                    around = text[max(0, match.start() - 12):match.end() + 12]
                    kept = [entry for entry in BANNED_EXEMPT if name.startswith(entry[0]) and entry[1] in around]
                    if kept:
                        used.update(entry[:2] for entry in kept)
                    else:
                        found.append(f"{name}: {word} …{around}…")
        self.assertEqual(sorted(set(found)), [], "words docs/ui.md 第 7 节 does not write")
        self.assertEqual({entry[:2] for entry in BANNED_EXEMPT}, used)

    def test_the_marketing_words_are_the_docs(self):
        section = UI.read_text(encoding="utf-8").split("\n## 7. 文案\n", 1)[1].split("\n## ", 1)[0]
        for word in BANNED["营销词"].pattern.split("|"):
            self.assertIn(word, section, "第 7 节 lists the marketing words this test refuses")


class ButtonLengthTest(unittest.TestCase):
    """G6: 第 6 节: a button starts with a verb and reads 2 to 5 characters; none is a vague 确定 or 好."""

    def test_covey_s_own_buttons(self):
        long, vague, used = [], [], set()
        for name, text in own_buttons(golden()):
            count = len(HAN.findall(text))  # #430, result.md, 10 人: a template's variable does not count.
            if text.strip() in VAGUE:
                vague.append(f"{name}: {text}")
            if count > 5 or (count < 2 and HAN.search(text)):
                if text in LENGTH_EXEMPT:
                    used.add(text)
                else:
                    long.append(f"{name}: {text}")
        self.assertEqual(sorted(set(vague)), [], "a vague button name (docs/ui.md 第 6 节): say the action")
        self.assertEqual(sorted(set(long)), [], "a button of more than five (or one) Chinese characters: rename it, or "
                                                "list it in LENGTH_EXEMPT with why")
        code_only = {text for text in LENGTH_EXEMPT if text in code_buttons()}
        self.assertEqual(set(LENGTH_EXEMPT), used | code_only, "a LENGTH_EXEMPT entry names no button any more: remove it")


if __name__ == "__main__":
    unittest.main()
