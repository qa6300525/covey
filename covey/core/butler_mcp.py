"""The MCP server in the butler's session (docs/butler.md), run as bin/covey_butler_mcp.py by the Claude
Code of a butler job (core/butler.py mcp_config). Standard library only.

stdio, JSON-RPC 2.0, one message a line: ``initialize`` (the protocol version the client asks for when this server
knows it, else the newest it knows), ``notifications/initialized``, ``ping``, ``tools/list`` (core/butler_tool_specs.py
TOOLS, ``input_schema`` given as MCP's ``inputSchema``) and ``tools/call``. A call is handed to the Bridge through
core/butler_requests.py (``submit``, with the state directory and job key of STATE_ENV and JOB_ENV) and its answer
returned as one text block, ``isError`` when it is not ok; its ``data``, when not empty, follows the text as a short
JSON line. Calls run each on its own thread, so the model's parallel calls wait on the Bridge together. Without
either variable every call answers what is missing; the tools are still listed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from covey.core import env as cenv
from covey.core import butler_requests, butler
from covey.core.butler_tool_specs import ALL_NAMES, BUTLER_PROJECT_NAMES, PEER_NAMES, PROJECT_NAMES, current_name, listed
from covey.core.mcp_stdio import handle, serve

SERVER = {"name": "harness-bridge", "title": "Harness Bridge", "version": "1"}
DATA_CHARS = 2000  # Of the JSON line after an answer's text.


def tool_list(environ=None) -> list[dict]:
    """The tools in ``environ`` (core/butler_tool_specs.py listed)."""
    return [{"name": tool["name"], "description": tool["description"], "inputSchema": tool["input_schema"]}
            for tool in listed(os.environ if environ is None else environ)]


def content(answer) -> dict:
    """An answer {"ok", "text", "data"} as a tools/call result."""
    answer = answer if isinstance(answer, dict) else {}
    text = str(answer.get("text") or ("做完了" if answer.get("ok") else "Bridge 没有给出说明"))
    data = answer.get("data")
    if isinstance(data, dict) and data:
        extra = json.dumps(data, ensure_ascii=False, default=str)
        text += "\n\n" + (extra if len(extra) <= DATA_CHARS else extra[:DATA_CHARS] + "…")
    return {"content": [{"type": "text", "text": text}], "isError": not answer.get("ok")}


class Server:
    """``environ`` names the state directory and the job (STATE_ENV, JOB_ENV); ``submit`` is
    core/butler_requests.py's, a test's stand-in otherwise."""

    def __init__(self, environ=None, submit=butler_requests.submit):
        environ = os.environ if environ is None else environ
        self.environ = environ
        self.state_dir = cenv.get(butler.STATE_ENV, "", environ).strip()
        self.job_key = cenv.get(butler.JOB_ENV, "", environ).strip()
        self.submit = submit

    def call(self, params) -> dict:
        name, args = current_name(params.get("name")), params.get("arguments")
        args = {} if args is None else args
        if (name not in ALL_NAMES and name not in PROJECT_NAMES and name not in BUTLER_PROJECT_NAMES
                and name not in PEER_NAMES):
            return content({"ok": False, "text": f"没有这个工具：{name}"})
        if name not in {tool["name"] for tool in listed(self.environ)}:
            return content({"ok": False, "text": f"这个部署没有开 {name}，这次调用没有执行。"})
        if not isinstance(args, dict):
            return content({"ok": False, "text": "参数要是一个对象"})
        missing = [env for env, value in ((butler.STATE_ENV, self.state_dir), (butler.JOB_ENV, self.job_key))
                   if not value]
        if missing:
            return content({"ok": False, "text": f"Bridge 工具没有配置好：缺少环境变量 {'、'.join(missing)}，"
                                                 "这次调用没有执行。管家任务要由 Bridge 启动。"})
        try:
            return content(self.submit(self.state_dir, name, args, job_key=self.job_key))
        except OSError as exc:
            return content({"ok": False, "text": f"写不了 Bridge 的请求目录（{type(exc).__name__}），这次调用没有执行。"})

    def handle(self, message):
        """The response to one message, None for a notification (or a response the client sent)."""
        return handle(message, SERVER, lambda: tool_list(self.environ), self.call)


def main(argv=None) -> None:
    argparse.ArgumentParser(prog="covey_butler_mcp.py",
                            description="The butler's Bridge tools as an MCP server on stdio; the Bridge starts it "
                                        f"with {butler.STATE_ENV} and {butler.JOB_ENV} set.").parse_args(argv)
    stdin = open(sys.stdin.fileno(), encoding="utf-8", errors="replace", closefd=False)
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", closefd=False)

    def write(text):
        stdout.write(text)
        stdout.flush()

    serve(Server(), stdin, write)


if __name__ == "__main__":
    main()
