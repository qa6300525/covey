"""Terminal CLI for self-hosted web workbench login approval and one-time ``/pair`` links (``covey web``).

Standard library and ``covey.core`` / ``covey.service`` only.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
from pathlib import Path

from covey.service import web_selfhost


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="covey_web.py",
        description="自托管网页工作台终端命令：查看待确认登录、批准/拒绝对照码、生成一次性 /pair 登录链接",
    )
    parser.add_argument("--data-root", type=Path, default=None, help="数据根（默认 COVEY_DATA_HOME）")
    parser.add_argument("--state-dir", type=Path, default=None, help="Bridge 状态目录（默认自动发现）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    approve = sub.add_parser("approve", help="按对照码或 request_id 批准一次网页登录")
    approve.add_argument("code", help="浏览器显示的对照码或 request_id")

    deny = sub.add_parser("deny", help="按对照码或 request_id 拒绝一次网页登录")
    deny.add_argument("code", help="浏览器显示的对照码或 request_id")

    sub.add_parser("pending", help="列出当前未过期的网页待确认登录请求")

    link = sub.add_parser("login-link", help="生成 24 小时一次性 /pair 登录链接")
    link.add_argument("--page-url", default="", help="覆盖 web.json 中的网页地址")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command in ("approve", "deny"):
            result = web_selfhost.approve_login(
                args.code,
                data_home=args.data_root,
                state_dir=args.state_dir,
                approved=args.command == "approve",
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False))
            elif result["ok"]:
                verb = "已批准" if args.command == "approve" else "已拒绝"
                print(f"{verb}网页登录（对照码 {result['code'] or result['request_id']}）")
            else:
                print(f"网页侧该登录请求已失效（state={result['state']}），请在网页重新发起登录")
                return 1
            return 0
        if args.command == "pending":
            root = args.data_root.expanduser().resolve() if args.data_root else web_selfhost.paths.data_home()
            state = web_selfhost.discover_state_dir(root, args.state_dir)
            rows = web_selfhost.pending_logins(state)
            if args.json:
                print(json.dumps({"state_dir": str(state), "pending": rows}, ensure_ascii=False))
            elif not rows:
                print("当前没有待确认的网页登录请求")
            else:
                for row in rows:
                    extra = " · ".join(p for p in (row["browser"], row["os"], row["ip"]) if p)
                    print(f"{row['code'] or row['request_id']}  {row['request_id']}" + (f"  ({extra})" if extra else ""))
            return 0
        result = web_selfhost.issue_login_link(
            data_home=args.data_root,
            state_dir=args.state_dir,
            page_url=args.page_url,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(f"一次性网页登录链接（24 小时内有效）：\n  {result['url']}")
        return 0
    except (ValueError, urllib.error.URLError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"出错：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
