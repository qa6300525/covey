"""``covey ui`` (智能 UI, docs/usage.md 智能 UI): ``guide`` prints how a ui block is written (assets/ui/guide.md);
``check`` reads a spec the way the cards and the web page will (core/ui_spec.py parse) and says what is wrong, or prints
the ```ui block to put in a reply with the numbers its metrics show at their inputs' defaults. Standard library only."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from covey.core import ui_spec

GUIDE = Path(__file__).resolve().parents[1] / "assets" / "ui" / "guide.md"


def check(text) -> tuple:
    """(the ```ui block of the spec ``text`` (one line of JSON), its metrics at the defaults); SpecError says what is wrong."""
    spec = ui_spec.parse(text)
    raw = json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
    return f"```ui\n{raw}\n```", ui_spec.metric_lines(spec)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="covey_ui.py", description="智能 UI：回答里的交互界面（先看 guide）")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("guide", help="怎么写一个交互界面、怎么放进回答")
    one = commands.add_parser("check", help="检查一个界面的 JSON，打印要放进回答的 ui 块")
    one.add_argument("file", help="界面 JSON 文件（- 从标准输入读）")
    args = parser.parse_args(argv)
    if args.command == "guide":
        print(GUIDE.read_text(encoding="utf-8"))
        return 0
    try:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"读不了 {args.file}：{type(exc).__name__}", file=sys.stderr)
        return 2
    try:
        block, lines = check(text)
    except ui_spec.SpecError as exc:
        print(f"不行：{exc}", file=sys.stderr)
        return 1
    print(block)
    print("按默认值算出来：" + ("；".join(lines) if lines else "（没有指标）"), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
