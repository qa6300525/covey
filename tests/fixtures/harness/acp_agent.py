"""A scripted ACP agent (JSON-RPC over stdio): records the requests it gets (FAKE_ACP_RECORD, one JSON line each), then
answers by FAKE_ACP_SCENARIO. FAKE_ACP_LOAD=0: no loadSession; FAKE_ACP_MODELS=config|none|models (default models);
FAKE_ACP_CAPS: what else it offers in initialize, comma separated: resume, image, system, steering, fork, mcp."""
import json, os, sys, time

SCENARIO = os.environ.get("FAKE_ACP_SCENARIO", "ok")
RECORD = os.environ.get("FAKE_ACP_RECORD")
TEXT = os.environ.get("FAKE_ACP_TEXT", "完成：FAKE-ANSWER")
CAPS = {each.strip() for each in os.environ.get("FAKE_ACP_CAPS", "").split(",") if each.strip()}
SESSION = "sess-fake-1"
AUTHED = False
OPENED = 0  # Sessions made new (session/new): the second is sess-fake-2.
LOST = False  # "lost-prompt": the first prompt has been refused.


def out(row):
    print(json.dumps(row, ensure_ascii=False), flush=True)


def note(update):
    out({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": SESSION, "update": update}})


def text(chunk, kind="agent_message_chunk"):
    note({"sessionUpdate": kind, "content": {"type": "text", "text": chunk}})


def record(row):
    if RECORD:
        with open(RECORD, "a") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def recv():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    row = json.loads(line)
    record(row)
    return row


def models():
    kind = os.environ.get("FAKE_ACP_MODELS", "models")
    if kind == "models":
        return {"models": {"currentModelId": "m-a", "availableModels": [
            {"modelId": "m-a", "name": "Model A"}, {"modelId": "m-b[fast=true]", "name": "Model B"},
            {"modelId": "m-b[fast=false]", "name": "Model B"}]}}
    if kind == "config":
        return {"configOptions": [{"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": "c-a",
                                   "options": [{"value": "c-a", "name": "Config A"}, {"value": "c-b", "name": "Config B"}]}]}
    return {}


def initialized():
    session = {}
    if "resume" in CAPS:
        session["resume"] = {}
    if "system" in CAPS:
        session["systemPrompt"] = {}
    if "fork" in CAPS:
        session["fork"] = {}
    caps = {"loadSession": os.environ.get("FAKE_ACP_LOAD", "1") == "1",
            **({"promptCapabilities": {"image": True}} if "image" in CAPS else {}),
            **({"mcpCapabilities": {"http": True, "sse": False}} if "mcp" in CAPS else {}),
            **({"sessionCapabilities": session} if session else {})}
    return {"protocolVersion": 1 if SCENARIO != "version" else 2, "agentCapabilities": caps,
            "authMethods": [{"id": "fake_login", "name": "Login"}],
            **({"_meta": {"steering": {"supported": True}}} if "steering" in CAPS else {})}


def wait_answer(rid):
    """The client's answer to our request ``rid``; requests and notifications meanwhile are answered as they come."""
    while True:
        row = recv()
        if row.get("id") == rid and "method" not in row:
            return row
        if row.get("method") == "_session/steering":
            out({"jsonrpc": "2.0", "id": row["id"], "result": {"outcome": "promptRequired", "reason": "noRunningTurn"}})


def ask_permission(kind, title, call="call-1", options=None):
    out({"jsonrpc": "2.0", "id": 100, "method": "session/request_permission", "params": {
        "sessionId": SESSION, "toolCall": {"toolCallId": call, "title": title, "kind": kind, "status": "pending"},
        "options": options or [{"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
                               {"optionId": "allow-always", "name": "Allow always", "kind": "allow_always"},
                               {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}]}})
    return wait_answer(100)["result"]["outcome"]


def elicit():
    """A form of three questions (a choice with its free answer beside it, several of a list, yes or no) and a number."""
    out({"jsonrpc": "2.0", "id": 101, "method": "elicitation/create", "params": {
        "sessionId": SESSION, "toolCallId": "ask-1", "mode": "form", "message": "Please answer the following questions.",
        "requestedSchema": {"type": "object", "required": ["db"], "properties": {
            "db": {"type": "string", "title": "DB", "description": "Which database?",
                   "oneOf": [{"const": "pg", "title": "Postgres"}, {"const": "my", "title": "MySQL"}]},
            "db_custom": {"type": "string", "title": "Other"},
            "parts": {"type": "array", "title": "Parts", "description": "Which parts?",
                      "items": {"anyOf": [{"const": "a", "title": "A"}, {"const": "b", "title": "B"}]}},
            "go": {"type": "boolean", "title": "Go", "description": "Go on?"},
            "n": {"type": "integer", "title": "N", "description": "How many?"}}}}})
    return wait_answer(101)


def prompt(row):
    global LOST
    rid = row["id"]
    sys.stderr.write("NOISE: starting\nreal warning\n")
    sys.stderr.flush()
    if SCENARIO == "exit":
        sys.stderr.write("Please log in first\n")
        sys.stderr.flush()
        sys.exit(3)
    if SCENARIO == "error":
        out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "429 Too Many Requests: rate limit"}})
        return
    if SCENARIO == "quota-error":
        out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "Agent error",
                                                     "data": "You have exhausted your quota on this model. Resets in 1h0m0s."}})
        return
    if SCENARIO == "quota-reply":
        text("⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 2h30m0s.")
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if SCENARIO == "lost-prompt" and not LOST:
        LOST = True
        out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "Internal error",
                                                     "data": f"Session not found: {row['params']['sessionId']}"}})
        return
    if SCENARIO == "garbage":
        print("not json at all", flush=True)
    text("PRIVATE THOUGHT", "agent_thought_chunk")
    if SCENARIO in ("cancel", "hang-cancel"):
        text("正在做")
        while True:
            message = recv()
            if message.get("method") == "session/cancel":
                if SCENARIO == "hang-cancel":
                    time.sleep(60)
                out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "cancelled"}})
                return
    if SCENARIO == "empty":
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if SCENARIO == "error-text":
        text("Error: RetriableError: [internal] HTTP/2 keepalive ping timed out")
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if SCENARIO == "refusal":
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "refusal"}})
        return
    if SCENARIO == "steer":  # Waits for a supplement while it runs, takes it, and says it in its answer.
        text("正在做")
        while True:
            message = recv()
            if message.get("method") == "_session/steering":
                said = "".join(block.get("text", "") for block in message["params"]["prompt"])
                out({"jsonrpc": "2.0", "id": message["id"], "result": {"outcome": "injected"}})
                text(f"收到补充：{said}")
                break
            if message.get("method") == "session/cancel":
                out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "cancelled"}})
                return
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if SCENARIO == "elicit":
        answer = elicit()
        text("表单回答：" + json.dumps(answer.get("result"), ensure_ascii=False, sort_keys=True))
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if SCENARIO == "ask":  # agy's way: a permission request that is a question, its options the answers.
        outcome = ask_permission("other", "Pick a color", "interaction_7", [
            {"optionId": "opt-red", "name": "Red", "kind": "allow_once"},
            {"optionId": "opt-blue", "name": "Blue", "kind": "allow_once"}])
        text("选的是：" + str(outcome.get("optionId") or outcome.get("outcome")))
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if SCENARIO == "extras":  # A compaction, a subagent and a notice of the agent's own, then the answer.
        note({"sessionUpdate": "compaction_update", "compactionId": "cmp-1", "status": "in_progress"})
        note({"sessionUpdate": "compaction_update", "compactionId": "cmp-1", "status": "completed",
              "summary": [{"type": "text", "text": "summary"}]})
        note({"sessionUpdate": "subagent_update", "sessionId": "child-1", "title": "Explorer", "description": "looks around",
              "state": {"state": "running"}})
        note({"sessionUpdate": "subagent_update", "sessionId": "child-1", "state": {"state": "idle", "stopReason": "end_turn"}})
        note({"sessionUpdate": "notice", "severity": "warning", "title": "MCP server unavailable",
              "description": "Continuing without it."})
        note({"sessionUpdate": "usage_update", "used": 5000, "size": 100000, "cost": {"amount": 0.01, "currency": "USD"}})
        text(TEXT)
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    text("先看一下目录")
    note({"sessionUpdate": "plan", "entries": [{"content": "列目录", "priority": "high", "status": "in_progress"},
                                                {"content": "回答", "priority": "low", "status": "pending"}]})
    note({"sessionUpdate": "tool_call", "toolCallId": "call-1\nsub", "title": "Terminal", "kind": "execute", "status": "pending",
          "rawInput": {}})
    kind = {"permission-read": "read", "permission-fetch": "fetch"}.get(SCENARIO, "execute")
    outcome = ask_permission(kind, "`ls`", "call-1\nsub")
    chosen = outcome.get("optionId") or outcome.get("outcome")
    note({"sessionUpdate": "tool_call_update", "toolCallId": "call-1\nsub", "title": "`ls`", "rawInput": {"command": "ls"}})
    note({"sessionUpdate": "tool_call_update", "toolCallId": "call-1\nsub",
          "status": "completed" if chosen == "allow-once" else "failed"})
    note({"sessionUpdate": "usage_update", "used": 1234, "size": 200000})
    for part in (TEXT[:3], TEXT[3:]):
        text(part)
    text(f" [permission={chosen}]")
    if SCENARIO == "exit-after-text":  # The whole answer is out, then the process dies before the prompt is answered.
        sys.exit(3)
    out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn", "usage": {
        "inputTokens": 100, "outputTokens": 7, "cachedReadTokens": 90, "totalTokens": 197}}})


while True:
    row = recv()
    method, rid = row.get("method"), row.get("id")
    params = row.get("params") or {}
    if method == "initialize":
        out({"jsonrpc": "2.0", "id": rid, "result": initialized()})
    elif method == "authenticate":
        AUTHED = True
        out({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif method in ("session/new", "session/load", "session/resume", "session/fork"):
        if SCENARIO == "hang-new":
            time.sleep(60)
        if SCENARIO == "auth" and not AUTHED:
            out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "Authentication required"}})
        elif method in ("session/load", "session/resume") and SCENARIO == "load-fails":
            out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "Session not found"}})
        elif method in ("session/load", "session/resume") and SCENARIO == "lost-load":
            out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "Internal error",
                                                         "data": f"Session not found: {params.get('sessionId')}"}})
        elif method in ("session/load", "session/resume") and SCENARIO == "lost-exit":
            sys.stderr.write(f"fatal: Session not found: {params.get('sessionId')}\n")
            sys.stderr.flush()
            sys.exit(4)
        elif method in ("session/load", "session/resume") and SCENARIO == "not-found":
            out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32002, "message": "Resource not found",
                                                         "data": {"sessionId": params.get("sessionId")}}})
        elif SCENARIO == "system-refused" and "systemPrompt" in params:
            out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "systemPrompt not supported"}})
        elif method == "session/new" and SCENARIO == "no-session-id":
            out({"jsonrpc": "2.0", "id": rid, "result": {}})
        else:
            if method == "session/load":
                text("OLD HISTORY", "agent_message_chunk")
            if method == "session/new":
                OPENED += 1
                SESSION = f"sess-fake-{OPENED}"
            elif method == "session/fork":
                SESSION = "sess-fork-1"
            else:
                SESSION = params.get("sessionId") or SESSION
            own = {"sessionId": SESSION} if method in ("session/new", "session/fork") else {}
            out({"jsonrpc": "2.0", "id": rid, "result": {**own, **models()}})
    elif method in ("session/set_model", "session/set_config_option"):
        out({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif method == "session/prompt":
        prompt(row)
    elif method == "_session/steering":
        out({"jsonrpc": "2.0", "id": rid, "result": {"outcome": "promptRequired", "reason": "noRunningTurn"}})
    elif rid is not None:
        out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown method"}})
