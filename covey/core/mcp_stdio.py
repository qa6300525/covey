"""A stdio MCP server's JSON-RPC 2.0 frame, shared by the Bridge's MCP servers (core/butler_mcp.py, core/browser_mcp.py):
one message a line, each ``tools/call`` answered on a thread of its own. Standard library only."""
from __future__ import annotations

import json
import threading

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")  # Newest first: the answer to a version not here.
PARSE_ERROR, INVALID_REQUEST, NO_METHOD, INVALID_PARAMS = -32700, -32600, -32601, -32602


def handle(message, server_info: dict, tools, call):
    """The response to one message, None for a notification (or a response the client sent): ``tools()`` the tools to
    list, ``call(params)`` a tools/call's result."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return error(message.get("id") if isinstance(message, dict) else None, INVALID_REQUEST, "invalid request")
    method, params, request_id = message.get("method"), message.get("params"), message.get("id")
    if "id" not in message or not isinstance(method, str):
        return None  # A notification (notifications/initialized, cancelled ...), or a response.
    params = params if isinstance(params, dict) else {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        return result(request_id, {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                                   "capabilities": {"tools": {"listChanged": False}}, "serverInfo": server_info})
    if method == "ping":
        return result(request_id, {})
    if method == "tools/list":
        return result(request_id, {"tools": tools()})
    if method == "tools/call":
        if not isinstance(params.get("name"), str):
            return error(request_id, INVALID_PARAMS, "tools/call needs a tool name")
        return result(request_id, call(params))
    return error(request_id, NO_METHOD, f"method not found: {method}")


def result(request_id, value) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "result": value}


def error(request_id, code, message) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def serve(server, lines, write) -> None:
    """Answer each line of ``lines`` with ``write(line)`` (``server.handle`` the response to a message); a tools/call on its own thread. Returns at the end of
    input once the calls in flight have answered."""
    lock, calls = threading.Lock(), []

    def send(response):
        if response is not None:
            text = json.dumps(response, ensure_ascii=False)
            with lock:
                write(text + "\n")

    def one(message):
        try:
            send(server.handle(message))
        except Exception as exc:  # noqa: BLE001 - the client hears of it; the server keeps serving.
            send(error(message.get("id"), -32603, f"internal error: {type(exc).__name__}"))

    for line in lines:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            send(error(None, PARSE_ERROR, "parse error"))
            continue
        if isinstance(message, dict) and message.get("method") == "tools/call" and "id" in message:
            thread = threading.Thread(target=one, args=(message,), name="main-mcp-call", daemon=True)
            thread.start()
            calls.append(thread)
        elif isinstance(message, dict):
            one(message)
        else:
            send(error(None, INVALID_REQUEST, "invalid request"))
    for thread in calls:
        thread.join()
