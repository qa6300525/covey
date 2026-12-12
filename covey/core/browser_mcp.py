"""A topic's browser tools (docs/browser.md 浏览器工具): the MCP server ``bridge_browser`` a topic's turn gets on any Harness
(core/browser_client.py ``mcp_server``), run as ``bin/covey_browser_mcp.py --home DIR --topic ID``. Each call goes to the
常驻浏览器 (service/browser_host.py) as ``tool`` for that topic and its answer comes back as one text block, ``isError``
when it is not ok. stdio JSON-RPC as core/mcp_stdio.py frames it. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from covey.core import browser_client
from covey.core.mcp_stdio import handle, serve

SERVER = {"name": "covey-browser", "title": "Covey 常驻浏览器", "version": "1"}
# Longer than a call may take in the service: waiting for the owner to give the page back, then for their answer.
CALL_SECONDS = 145
STRING, BOOL, NUMBER = {"type": "string"}, {"type": "boolean"}, {"type": "number"}
REF = {"type": "string", "description": "browser_snapshot 列出的 [编号]"}


def tool(name: str, description: str, properties: dict | None = None, required: tuple = ()) -> dict:
    schema = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return {"name": name, "description": description, "inputSchema": schema}


TOOLS = (
    tool("browser_open", "在常驻浏览器里打开网址：这个话题自己的页面，登录状态（飞书、内网）和别的话题共用。返回标题和页面结构，可点元素带 [编号]。",
         {"url": {"type": "string", "description": "http:// 或 https:// 开头"}}, ("url",)),
    tool("browser_snapshot", "重新读当前页面：标题、正文和可点元素。[编号] 给 click、type 用，页面变了编号会失效，要重新读。",
         {"max_chars": {"type": "integer", "description": "最多读多少字，默认 8000，上限 20000"}}),
    tool("browser_click", "点页面上的元素：给 ref，或给 text（点写着这些字的元素）。提交、发送、审批、删除这类会改数据的点击，Bridge 会先在页面上请用户确认。",
         {"ref": REF, "text": STRING, "double": BOOL, "button": {"type": "string", "enum": ["left", "right"]}}),
    tool("browser_type", "往输入框里输入文字，默认先清空；submit=true 时输完按回车（会发出内容的，Bridge 先在页面上请用户确认）。",
         {"ref": REF, "text": STRING, "submit": BOOL, "clear": BOOL}, ("ref", "text")),
    tool("browser_press", "按键，如 Enter、Escape、Tab、Control+A；给 ref 时先聚焦那个元素。在输入框按回车发出内容的，Bridge 先在页面上请用户确认。",
         {"key": STRING, "ref": REF}, ("key",)),
    tool("browser_scroll", "滚动页面：dy 像素，正数向下，默认 600；给 ref 时滚到那个元素。", {"dy": NUMBER, "ref": REF}),
    tool("browser_screenshot", "截当前页面（full=true 截整页），返回图片文件路径，用你的看图工具打开。", {"full": BOOL}),
    tool("browser_wait", "等页面出现 text、或 gone 的字消失，最多 seconds 秒（默认 5，上限 60）；都不给就只是等。",
         {"text": STRING, "gone": STRING, "seconds": NUMBER}),
    tool("browser_close", "关掉这个话题的网页。用完就关，省内存。"),
    tool("browser_ask_human", "请用户接手：要扫码登录、输入验证码，或拿不准该不该点时，写清 reason。等用户在网页上处理完交还给你，返回用户的附言；"
         "一次没等到会给 request 编号，带上它再调一次接着等。页面上已在请用户确认时带上那个 request 等，不另发问题卡、不用命令轮询；"
         "用户接手登录不等于同意提交。",
         {"reason": STRING, "request": {"type": "string", "description": "上次没等到时给的编号"}}),
)
NAMES = frozenset(item["name"] for item in TOOLS)


class Server:
    def __init__(self, home: Path, topic: str):
        self.home, self.topic = Path(home), topic

    def call(self, params: dict) -> dict:
        name, args = params.get("name"), params.get("arguments")
        args = {} if args is None else args
        if name not in NAMES:
            return text_block(f"没有这个工具：{name}", error=True)
        if not isinstance(args, dict):
            return text_block("参数要是一个对象", error=True)
        try:
            answer = browser_client.call(self.home, {"cmd": "tool", "topic": self.topic, "name": name, "args": args},
                                         timeout=CALL_SECONDS)
        except browser_client.Unreachable:
            return text_block("常驻浏览器没在运行：Covey 的服务管理会自动把它拉起来，刚部署或刚重启时等十几秒再试；一直不行就告诉用户。", error=True)
        except OSError as exc:
            return text_block(f"常驻浏览器没有按时回答（{type(exc).__name__}），这次操作可能做了一半，先 browser_snapshot 看看", error=True)
        if not answer:
            return text_block("常驻浏览器中途退出了，这次操作可能没做完，过几秒 browser_snapshot 看看", error=True)
        body = str(answer.get("text") or "常驻浏览器没有给出说明")  # A tool's answer always says what happened.
        data = answer.get("data")
        if isinstance(data, dict) and data:
            body += "\n\n" + json.dumps(data, ensure_ascii=False)
        return text_block(body, error=not answer.get("ok"))

    def handle(self, message):
        return handle(message, SERVER, lambda: [dict(item) for item in TOOLS], self.call)


def text_block(text: str, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": error}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="covey_browser_mcp.py", description="一个话题的浏览器工具（MCP，stdio）")
    parser.add_argument("--home", type=Path, required=True, help="常驻浏览器的目录（<数据根>/web-browser）")
    parser.add_argument("--topic", required=True, help="话题的 topic_id")
    args = parser.parse_args(argv)
    stdin = open(sys.stdin.fileno(), encoding="utf-8", errors="replace", closefd=False)
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", closefd=False)

    def write(text):
        stdout.write(text)
        stdout.flush()

    serve(Server(args.home, args.topic), stdin, write)


if __name__ == "__main__":
    main()
