"""智能 UI 的 ui 块 (docs/ui.md 2.6, ``covey ui``): a reply's ui fenced block is a JSON tree of components, checked here
once (``parse``: limits, types, inputs), then drawn by the cards (cards/ui_card.py, its inputs recomputed by
app/clicks/ui_input.py) and the web page (web/client/src/cv/uiSpec.ts does the same checks and expressions; both read
tests/fixtures/ui/).

Expressions (``evaluate``) are a small language with no attribute access, no assignment and no user functions: number,
string, true/false literals, names (an input's id or a constant), ``?:``, ``|| &&``, ``== != < <= > >=``, ``+ - * / %``,
unary ``- !``, parentheses and the functions of FUNCTIONS. A failure (an unknown name, a division by zero, a result that
is no finite number) is None, shown as MISSING; it never fails the block. Standard library only."""
from __future__ import annotations

import json
import math
import re
from decimal import ROUND_HALF_UP, Context, Decimal

MAX_BYTES, MAX_NODES, MAX_DEPTH, MAX_INPUTS = 24576, 120, 8, 20  # An answer card holds 25 KB and 195 nodes.
MAX_ROWS, MAX_SERIES, MAX_POINTS, MAX_SLICES, MAX_KV = 200, 6, 100, 12, 50
MAX_STEPS = 20  # A slider's choices on a card (no slider there): its steps, at most this many.
MAX_POWER = 1000  # pow's exponent at most this large either way.
MAX_DIGITS = 12  # round/fixed decimal places at most this many (avoids 10**d DoS and toFixed range errors).
MAX_EXPR, MAX_TEXT = 500, 4000
MISSING = "—"
CONTAINERS = ("stack", "grid", "card")
CONTENT = ("heading", "text", "markdown", "metric", "key_value", "table", "progress", "callout", "chart")
INPUTS = ("segmented", "select", "slider", "switch")
TYPES = (*CONTAINERS, *CONTENT, *INPUTS, "button")
CHARTS = ("bar", "line", "pie")
TONES = ("neutral", "info", "success", "warning", "danger")
ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
TEMPLATE = re.compile(r"\{\{(.+?)\}\}")


class SpecError(ValueError):
    """Why a block is no ui: where (a path like root.children[2]) and what."""


class ExprError(ValueError):
    pass


# -- expressions ----------------------------------------------------------------------------------------------------

_TOKEN = re.compile(r"\s*(?:(\d+\.\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|\d+(?:[eE][+-]?\d+)?)"
                    r"|('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")|([A-Za-z_][A-Za-z0-9_]*)"
                    r"|(\|\||&&|==|!=|<=|>=|[-+*/%<>!?:(),]))")


def _tokens(text):
    out, at = [], 0
    text = str(text)
    while at < len(text):
        if text[at:].strip() == "":
            break
        found = _TOKEN.match(text, at)
        if not found:
            raise ExprError(f"看不懂第 {at + 1} 个字符")
        number, string, name, op = found.groups()
        if number is not None:
            out.append(("num", float(number)))
        elif string is not None:
            out.append(("str", re.sub(r"\\(.)", r"\1", string[1:-1])))
        elif name is not None:
            out.append(("bool", name == "true") if name in ("true", "false") else ("name", name))
        else:
            out.append(("op", op))
        at = found.end()
    return out


def _round(x, digits=0):
    """Half away from zero, as the web page rounds (uiSpec.ts roundAway); -0 normalized to 0."""
    d = int(digits)
    if abs(d) > MAX_DIGITS:
        raise ExprError(f"小数位数不能超过 {MAX_DIGITS}")
    if d >= 0 and abs(x) >= 1e16:
        return x
    scale = 10 ** d
    r = math.floor(abs(x) * scale + 0.5) / scale
    return 0.0 if r == 0 else math.copysign(r, x)


def _decimals(x, digits) -> str:
    """``x`` with ``digits`` decimals as the web page's toFixed writes it: the exact value, a tie away from zero."""
    d = int(digits)
    if not 0 <= d <= MAX_DIGITS:
        raise ExprError(f"fixed 的小数位数要在 0 到 {MAX_DIGITS} 之间")
    if abs(x) >= 1e21:
        return show(x)
    x = 0.0 if x == 0 else x
    return str(Decimal(x).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP, context=Context(prec=80)))


def _number(*values):
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ExprError("要数字")
    return values


def _power(a, b):
    x, y = _number(a, b)
    if abs(y) > MAX_POWER:
        raise ExprError(f"pow 的指数不能超过 {MAX_POWER}")
    return math.pow(x, y)


FUNCTIONS = {
    "round": lambda x, d=0: _round(*_number(x, d)),
    "fixed": lambda x, d=0: _decimals(_round(*_number(x, d)), _number(d)[0]),
    "floor": lambda x: math.floor(*_number(x)), "ceil": lambda x: math.ceil(*_number(x)), "abs": lambda x: abs(*_number(x)),
    "min": lambda *xs: min(_number(*xs)), "max": lambda *xs: max(_number(*xs)),
    "clamp": lambda x, lo, hi: min(max(*_number(x, lo)), *_number(hi)),
    "pow": _power, "sqrt": lambda x: math.sqrt(*_number(x)),
    "log": lambda x: math.log(*_number(x)), "log2": lambda x: math.log2(*_number(x)), "log10": lambda x: math.log10(*_number(x)),
}


class _Parser:
    """Expressions into trees: ("lit", v), ("name", n), ("call", f, args), ("un", op, x), ("bin", op, a, b),
    ("if", cond, yes, no)."""

    LEVELS = (("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="), ("+", "-"), ("*", "/", "%"))

    def __init__(self, tokens) -> None:
        self.tokens, self.at, self.depth = tokens, 0, 0

    def peek(self):
        return self.tokens[self.at] if self.at < len(self.tokens) else ("end", None)

    def take(self, op=None):
        token = self.peek()
        if op is not None and token != ("op", op):
            raise ExprError(f"这里要 {op}")
        self.at += 1
        return token

    def whole(self):
        tree = self.expr()
        if self.peek() != ("end", None):
            raise ExprError("多了东西")
        return tree

    def expr(self):
        self.depth += 1
        if self.depth > 30:
            raise ExprError("嵌套太深")
        tree = self.binary(0)
        if self.peek() == ("op", "?"):
            self.take()
            yes = self.expr()
            self.take(":")
            tree = ("if", tree, yes, self.expr())
        self.depth -= 1
        return tree

    def binary(self, level):
        if level == len(self.LEVELS):
            return self.unary()
        left = self.binary(level + 1)
        while self.peek()[0] == "op" and self.peek()[1] in self.LEVELS[level]:
            op = self.take()[1]
            left = ("bin", op, left, self.binary(level + 1))
        return left

    def unary(self):
        if self.peek() in (("op", "-"), ("op", "!")):
            op = self.take()[1]
            return ("un", op, self.unary())
        return self.primary()

    def primary(self):
        kind, value = self.take()
        if kind in ("num", "str", "bool"):
            return ("lit", value)
        if kind == "name":
            if self.peek() != ("op", "("):
                return ("name", value)
            self.take()
            args = []
            while self.peek() != ("op", ")"):
                args.append(self.expr())
                if self.peek() == ("op", ","):
                    self.take()
                elif self.peek() != ("op", ")"):
                    raise ExprError("参数之间要逗号")
            self.take(")")
            if value not in FUNCTIONS:
                raise ExprError(f"没有函数 {value}")
            return ("call", value, args)
        if (kind, value) == ("op", "("):
            inner = self.expr()
            self.take(")")
            return inner
        raise ExprError("缺东西")


def truthy(value) -> bool:
    return value not in (0, "", False, None)


def same_value(left, right) -> bool:
    """Whether ``left`` and ``right`` have the same ui type (bool / number / string) and equal value."""
    return _kind(left) == _kind(right) and left == right


def _kind(value) -> str:
    return "bool" if isinstance(value, bool) else "number" if isinstance(value, (int, float)) else "string"


def _run(tree, names):
    head = tree[0]
    if head == "lit":
        return tree[1]
    if head == "name":
        if tree[1] not in names:
            raise ExprError(f"没有 {tree[1]}")
        return names[tree[1]]
    if head == "if":  # Only the branch taken is worked out: ``b == 0 ? 0 : x / b`` never divides by 0.
        return _run(tree[2] if truthy(_run(tree[1], names)) else tree[3], names)
    if head == "un":
        value = _run(tree[2], names)
        return (not truthy(value)) if tree[1] == "!" else -_number(value)[0]
    if head == "call":
        try:
            return FUNCTIONS[tree[1]](*[_run(arg, names) for arg in tree[2]])
        except (TypeError, ValueError) as exc:
            raise ExprError(f"{tree[1]} 用错了") from exc
    op, left = tree[1], _run(tree[2], names)
    if op == "||":
        return truthy(left) or truthy(_run(tree[3], names))
    if op == "&&":
        return truthy(left) and truthy(_run(tree[3], names))
    right = _run(tree[3], names)
    if op in ("==", "!="):
        same = _kind(left) == _kind(right) and left == right
        return same if op == "==" else not same
    if op == "+" and (isinstance(left, str) or isinstance(right, str)):
        return show(left) + show(right)
    if op in ("<", "<=", ">", ">="):
        if _kind(left) != _kind(right) or _kind(left) == "bool":
            raise ExprError("比较两边要同是数字或同是文字")
        return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[op]
    left, right = _number(left, right)
    if op == "+":
        return left + right
    if op == "-":
        return left - right
    if op == "*":
        return left * right
    if right == 0:
        raise ExprError("除以 0")
    return left / right if op == "/" else math.fmod(left, right)


def _tree(text):
    if not isinstance(text, str) or not text.strip():
        raise ExprError("表达式要是非空字符串")
    if len(text) > MAX_EXPR:
        raise ExprError(f"表达式超过 {MAX_EXPR} 个字符")
    return _Parser(_tokens(text)).whole()


def evaluate(text, names):
    """The value of the expression ``text`` with ``names`` ({name: value}); None when it fails (see the module)."""
    try:
        value = _run(_tree(text), names)
    except (ExprError, OverflowError, RecursionError):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _names_in(tree, found):
    if tree[0] == "name":
        found.add(tree[1])
    for part in tree[1:]:
        if isinstance(part, tuple):
            _names_in(part, found)
        elif isinstance(part, list):
            for arg in part:
                _names_in(arg, found)
    return found


def check_expr(text, names) -> str:
    """Why the expression ``text`` cannot be read against the names ``names`` (a set): its words, an unknown name; ""
    when it can (its value aside)."""
    try:
        tree = _tree(text)
    except (ExprError, RecursionError) as exc:
        return str(exc)
    unknown = sorted(_names_in(tree, set()) - set(names))
    return f"没有 {unknown[0]}（只能用输入的 id 和 constants）" if unknown else ""


def show(value) -> str:
    """A value as words, as the web page writes it (uiSpec.ts show): a whole number without a point, others to at most 6
    decimals, 1e21 and past as 1e+21; 是 / 否; MISSING for None."""
    if value is None:
        return MISSING
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        if abs(value) >= 1e21:
            return repr(float(value))  # As the page's String(): 1e+22.
        if float(value).is_integer():
            return str(int(value))
        out = _decimals(value, 6).rstrip("0").rstrip(".")
        return "0" if out == "-0" else out
    return str(value)


def fill(text, names) -> str:
    """``text`` with each ``{{ expression }}`` as its value's words."""
    return TEMPLATE.sub(lambda found: show(evaluate(found.group(1).strip(), names)), str(text or ""))


# -- the spec -------------------------------------------------------------------------------------------------------

def _options(node, path):
    raw = node.get("options")
    if not isinstance(raw, list) or not 2 <= len(raw) <= 50:
        raise SpecError(f"{path}.options 要 2 到 50 个选项")
    out = []
    for n, option in enumerate(raw):
        if isinstance(option, dict):
            value, label = option.get("value"), option.get("label", option.get("value"))
        else:
            value, label = option, option
        if isinstance(value, bool) or not isinstance(value, (int, float, str)) or not str(label).strip():
            raise SpecError(f"{path}.options[{n}] 要数字或文字")
        out.append({"label": show(label) if not isinstance(label, str) else label, "value": value})
    seen_vals = {json.dumps(int(o["value"]) if isinstance(o["value"], float) and o["value"].is_integer() else o["value"]) for o in out}
    if len(seen_vals) != len(out):
        raise SpecError(f"{path}.options 有重复的值")
    return out


def _input(node, path):
    kind = node["type"]
    if kind in ("segmented", "select"):
        node["options"] = _options(node, path)
        values = [o["value"] for o in node["options"]]
        node["default"] = node.get("default", values[0])
        if not any(same_value(v, node["default"]) for v in values):
            raise SpecError(f"{path}.default 不在 options 里")
    elif kind == "slider":
        for key in ("min", "max"):
            if isinstance(node.get(key), bool) or not isinstance(node.get(key), (int, float)):
                raise SpecError(f"{path}.{key} 要数字")
        step = node.get("step", 1)
        if isinstance(step, bool) or not isinstance(step, (int, float)) or step <= 0:
            raise SpecError(f"{path}.step 要正数")
        node["step"] = step
        low = node.get("min")
        default = node.get("default", low if low is not None else 0)
        if isinstance(default, bool) or not isinstance(default, (int, float)):
            raise SpecError(f"{path}.default 要数字")
        if not node["min"] <= default <= node["max"]:
            raise SpecError(f"{path}.default 要在 min 和 max 之间")
        node["default"] = default
    else:  # switch
        node["default"] = bool(node.get("default", False))


def _walk(node, path, depth, seen):
    if not isinstance(node, dict) or not isinstance(node.get("type"), str):
        raise SpecError(f"{path} 要是带 type 的对象")
    kind = node["type"]
    if kind not in TYPES:
        raise SpecError(f"{path}.type 没有 {kind}（能用：{'、'.join(TYPES)}）")
    if depth > MAX_DEPTH:
        raise SpecError(f"{path} 嵌套超过 {MAX_DEPTH} 层")
    seen["nodes"] += 1
    if seen["nodes"] > MAX_NODES:
        raise SpecError(f"组件超过 {MAX_NODES} 个")
    if kind in INPUTS:
        ident = node.get("id")
        if not isinstance(ident, str) or not ID.fullmatch(ident) or ident in FUNCTIONS or ident in ("true", "false"):
            raise SpecError(f"{path}.id 要是英文字母开头的名字")
        if ident in seen["ids"]:
            raise SpecError(f"{path}.id {ident} 重复了")
        seen["ids"].add(ident)
        if len(seen["ids"]) > MAX_INPUTS:
            raise SpecError(f"输入超过 {MAX_INPUTS} 个")
        _input(node, path)
    if kind in CONTAINERS:
        children = node.get("children")
        if not isinstance(children, list) or not children:
            raise SpecError(f"{path}.children 要是非空列表")
        if kind == "grid":
            columns = node.get("columns", 2)
            if isinstance(columns, bool) or columns not in (1, 2, 3, 4):
                raise SpecError(f"{path}.columns 只能是 1 到 4")
            node["columns"] = columns
        for n, child in enumerate(children):
            _walk(child, f"{path}.children[{n}]", depth + 1, seen)
    elif kind == "table":
        rows, columns = node.get("rows"), node.get("columns")
        if not isinstance(columns, list) or not columns or not isinstance(rows, list):
            raise SpecError(f"{path} 要有 columns 和 rows")
        if len(rows) > MAX_ROWS:
            raise SpecError(f"{path}.rows 超过 {MAX_ROWS} 行")
        if any(not isinstance(row, list) for row in rows):
            raise SpecError(f"{path}.rows 每行要是列表")
    elif kind == "chart":
        if node.get("kind") not in CHARTS:
            raise SpecError(f"{path}.kind 只能是 {'、'.join(CHARTS)}")
        series = node.get("series")
        if not isinstance(series, list) or not 1 <= len(series) <= MAX_SERIES:
            raise SpecError(f"{path}.series 要 1 到 {MAX_SERIES} 组")
        labels = node.get("labels")
        if not isinstance(labels, list) or not labels:
            raise SpecError(f"{path}.labels 要是非空列表")
        cap = MAX_SLICES if node["kind"] == "pie" else MAX_POINTS
        if len(labels) > cap:
            raise SpecError(f"{path}.labels 超过 {cap} 个")
        for n, one in enumerate(series):
            if not isinstance(one, dict) or not isinstance(one.get("values"), list) or len(one["values"]) != len(labels):
                raise SpecError(f"{path}.series[{n}].values 要和 labels 一样长")
            if any(isinstance(v, bool) or not isinstance(v, (int, float, str, type(None))) for v in one["values"]):
                raise SpecError(f"{path}.series[{n}].values 每项要是数字、表达式或空")
    elif kind == "key_value":
        items = node.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_KV or any(not isinstance(it, dict) for it in items):
            raise SpecError(f"{path}.items 要 1 到 {MAX_KV} 个对象")
    elif kind == "progress":
        top = node.get("max", 1)
        if isinstance(top, bool) or not isinstance(top, (int, float)) or top <= 0:
            raise SpecError(f"{path}.max 要正数")
    elif kind == "button":
        url = str(node.get("url", ""))
        if node.get("action") != "open" or not url.startswith("https://") or len(url) <= 8 or any(c.isspace() for c in url):
            raise SpecError(f"{path} 现在只能是 action=open、url 以 https:// 开头的按钮")
    for key in ("text", "label", "title", "summary"):
        if key in node and (not isinstance(node[key], (str, int, float)) or len(str(node[key])) > MAX_TEXT):
            raise SpecError(f"{path}.{key} 要是不超过 {MAX_TEXT} 个字的文字")


def _exprs(node, path):
    """(path, expression) of every expression ``node`` and those under it hold."""
    found = []
    for key in ("expr", "visible_if", "tone_expr"):
        if key in node:
            found.append((f"{path}.{key}", node[key]))
    for key in ("text", "label", "title", "suffix", "prefix"):
        if isinstance(node.get(key), str):
            found += [(f"{path}.{key}", inner.strip()) for inner in TEMPLATE.findall(node[key])]
    for n, item in enumerate(node.get("items") or ()):
        if isinstance(item, dict) and "expr" in item:
            found.append((f"{path}.items[{n}].expr", item["expr"]))
    for n, one in enumerate(node.get("series") or ()):
        found += [(f"{path}.series[{n}].values[{k}]", value) for k, value in enumerate(one.get("values") or ())
                  if isinstance(value, str)]
    for n, row in enumerate(node.get("rows") or ()):
        found += [(f"{path}.rows[{n}]", inner.strip()) for cell in row if isinstance(cell, str) for inner in TEMPLATE.findall(cell)]
    for n, child in enumerate(node.get("children") or ()):
        found += _exprs(child, f"{path}.children[{n}]")
    return found


def parse(text) -> dict:
    """The spec of a ```ui block's ``text`` (title, summary, constants, root), checked and its inputs filled in
    (options as {label, value}, each input's default); SpecError says what is wrong."""
    if len(str(text).encode("utf-8")) > MAX_BYTES:
        raise SpecError(f"超过 {MAX_BYTES // 1024} KB")
    def no_constant(token):
        raise ValueError(f"不能写 {token}")

    try:
        spec = json.loads(text, parse_constant=no_constant)
    except ValueError as exc:
        raise SpecError(f"不是合法的 JSON：{exc}") from None
    if not isinstance(spec, dict):
        raise SpecError("要是一个 JSON 对象")
    title = spec.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 80:
        raise SpecError("title 要是 1 到 80 个字的文字")
    constants = spec.get("constants", {})
    if not isinstance(constants, dict) or len(constants) > 50 or any(
            not ID.fullmatch(str(k)) or isinstance(v, bool) or not isinstance(v, (int, float, str)) for k, v in constants.items()):
        raise SpecError("constants 要是不超过 50 个“名字: 数字或文字”")
    if "summary" in spec and not isinstance(spec["summary"], str):
        raise SpecError("summary 要是文字")
    seen = {"nodes": 0, "ids": set()}
    _walk(spec.get("root"), "root", 1, seen)
    clash = seen["ids"] & set(constants)
    if clash:
        raise SpecError(f"输入的 id 和 constants 重名：{'、'.join(sorted(clash))}")
    names = seen["ids"] | set(constants)
    for path, expr in _exprs(spec["root"], "root"):
        why = check_expr(expr, names)
        if why:
            raise SpecError(f"{path}：{why}")
    return {"title": title.strip(), "summary": str(spec.get("summary") or "").strip(), "constants": constants,
            "root": spec["root"]}


def inputs(node) -> list:
    """The input nodes under ``node`` (a spec's root), in order."""
    found = [node] if node.get("type") in INPUTS else []
    for child in node.get("children") or ():
        found += inputs(child)
    return found


def defaults(spec) -> dict:
    return {node["id"]: node["default"] for node in inputs(spec["root"])}


def names_of(spec, values=None) -> dict:
    """What expressions read: the constants, each input's default, then ``values`` (an input's value now) over them."""
    current = defaults(spec)
    for key, value in (values or {}).items():
        if key in current:
            current[key] = value
    return {**spec["constants"], **current}


def metric_lines(spec, values=None) -> list:
    """"标签：值" of each metric and key_value item at ``values``, in order: a card that holds one text shows them."""
    names, out = names_of(spec, values), []

    def walk(node):
        if node.get("visible_if") is not None and not truthy(evaluate(node["visible_if"], names)):
            return
        if node.get("type") == "metric":
            value = evaluate(node["expr"], names) if "expr" in node else node.get("value")
            out.append(f"{fill(node.get('label', ''), names)}：{fill(node.get('prefix', ''), names)}{show(value)}"
                       f"{fill(node.get('suffix', ''), names)}")
        elif node.get("type") == "key_value":
            for item in node.get("items") or ():
                value = evaluate(item["expr"], names) if "expr" in item else item.get("value")
                out.append(f"{fill(item.get('label', ''), names)}：{show(value)}")
        for child in node.get("children") or ():
            walk(child)
    walk(spec["root"])
    return out
