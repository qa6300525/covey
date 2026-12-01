"""MASO Cowork Desktop sessions used by ordinary Covey topics."""
from __future__ import annotations

import http.client
import json
import queue
import re
import socket
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from covey.core.harness import BackendConfig, BackendRuntime, HARNESS_REGISTRY, HarnessCapabilities, HarnessSpec, TOOL_LIMIT
from covey.core.reply_state import ReplyError, ReplyState
from covey.core.state import write_private_text


MASO_SPEC = HarnessSpec("maso", "MASO Cowork", "MASO Cowork", "maso-lark", "COVEY_MASO",
                        "maso-lark-bridge", "maso_session", re.compile(r"[\w-]+:[\w-]+", re.ASCII), None)


class MasoSessionStore:
    def sessions_dir(self, workdir):
        return Path.home() / ".maso"

    def transcript(self, workdir, session_id):
        return None  # Cowork owns the history and serves it over HTTP.


def get(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"MASO {path} HTTP {response.status}")
        return json.load(response)
    except (OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"MASO {path}: {type(exc).__name__}") from exc
    finally:
        conn.close()


def send_json(port, method, path, body):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise ReplyError(f"MASO {path} HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def post(port, path, body):
    return send_json(port, "POST", path, body)


EVENTS = {"message_injected", "post_llm_response", "turn_end", "agent_end", "agent_error"}


@contextmanager
def subscribe(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    response = None
    try:
        conn.request("GET", path + "/stream", headers={"Accept": "text/event-stream"})
        response = conn.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "text/event-stream":
            raise ReplyError(f"MASO SSE HTTP {response.status}")
        events = queue.Queue()
        sock = response.fp.raw._sock

        def read():
            name, data = "", []
            try:
                for raw in response:
                    line = raw.rstrip(b"\r\n")
                    if line.startswith(b"event:"):
                        name = line[6:].strip().decode()
                    elif line.startswith(b"data:") and name in EVENTS:
                        data.append(line[5:].lstrip())
                    elif not line:
                        if data:
                            events.put((name, json.loads(b"\n".join(data))))
                        name, data = "", []
            except (OSError, ValueError, http.client.HTTPException) as exc:
                events.put(("disconnect", str(exc)))
            finally:
                events.put(("disconnect", "事件流已关闭"))

        reader = threading.Thread(target=read, name="maso-events", daemon=True)
        reader.start()
        try:
            yield events
        finally:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # The peer can have disconnected first.
            reader.join()
    finally:
        if response is not None:
            response.close()
        conn.close()


class Turn:
    def __init__(self, root, input_id):
        self.root = root
        self.input_id = input_id
        self.injected = False
        self.message_id = None
        self.last_response = None
        self.counts = {}

    def usage(self):
        if self.counts and all(value is not None for value in self.counts.values()):
            return {"input_tokens": sum(value[0] for value in self.counts.values()),
                    "output_tokens": sum(value[1] for value in self.counts.values())}

    def receive(self, event, data):
        if data.get("agent_id") != self.root:
            return
        if event == "message_injected":
            ids = [item["id"] for item in data["injected"]]
            if self.input_id in ids:
                self.injected = True
            elif self.injected:
                raise ReplyError("会话在运行期间收到其他输入", "identity_mismatch")
        if not self.injected:
            return
        if event == "post_llm_response":
            self.last_response = (data["id"], data.get("content"))
            usage = data.get("usage") or {}
            counts = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
            self.counts[data["id"]] = counts if all(type(n) is int and n >= 0 for n in counts) else None
        elif event == "turn_end":
            self.message_id = data.get("message_id") if data.get("outcome") == "completed" else None
        elif event == "agent_error":
            raise ReplyError("MASO 主任务执行失败", "root_failed")
        elif event == "agent_end":
            if data.get("stop_reason") != "completed":
                raise ReplyError("MASO 主任务没有完成", "root_incomplete")
            text = data.get("last_message")
            if not isinstance(text, str) or not text.strip() or not self.message_id:
                raise ReplyError("MASO 没有已确认的主回复", "output_missing")
            if self.last_response != (self.message_id, text):
                raise ReplyError("MASO 主回复和本轮消息不一致", "identity_mismatch")
            return self.message_id, text


class MasoBackend(BackendRuntime):
    def capabilities(self, ctx):
        # A session stopped with action=abort goes on in its next turn, so a stopped turn keeps it.
        return HarnessCapabilities(system_instructions=True, managed_system_instructions=True, resume_interrupted=True)

    def local_preflight(self, ctx):
        try:
            health = get(ctx.options["maso_port"], "/api/health")
        except (ValueError, RuntimeError):
            health = {}
        if health.get("status") == "ok" and health.get("master_ready") is True:
            return {"status": "configured", "scope": "local_service"}
        return {"status": "unavailable", "reason": "service_unavailable", "scope": "local_service"}

    def add_cli_args(self, parser):
        parser.add_argument("--maso-port", type=int, default=19009)
        parser.add_argument("--maso-timeout", type=int, default=3600)
        parser.add_argument("--model", default="default")

    def build_config(self, args):
        return BackendConfig(args.model, "", args.maso_timeout, [], options={"maso_port": args.maso_port})

    def model_catalog(self, ctx):
        catalog = {"default": {"display_name": "MASO 默认模型"}}
        for row in get(ctx.options["maso_port"], "/api/models"):
            if row["compatible"] and not row.get("deprecated"):
                catalog[row["key"]] = {"display_name": row["display_name"]}
        return catalog

    def startup_lines(self, ctx):
        return [f"MASO Cowork local port={ctx.options['maso_port']}"]

    def prompt_runtime_note(self, ctx):
        return "MASO 在本机话题工作目录执行工具。"

    def prompt_notes(self, ctx):
        return ("需要主人回答时，用本任务检查点的 requires_user、question 和 questions 提问，然后结束本轮；"
                "回答由飞书话题带回下一轮。",)

    def run(self, request):
        ctx = request.context
        if ctx.options.get(TOOL_LIMIT) or ctx.options.get("mcp_config"):
            raise ValueError("MASO 首版只支持普通话题")
        request.check_cancelled()
        port = ctx.options["maso_port"]
        input_id = request.inputs.run_id or str(uuid.uuid4())
        state = ReplyState({"harness_id": "maso", "harness_label": "MASO"}, request.inputs.run_id, request.publish)
        state.invalidate()
        pointer = request.session_id
        if not pointer:
            params = {"working_dir": str(ctx.workdir), "inject_memory": False, "client_token": input_id}
            if ctx.model and ctx.model != "default":
                params["model"] = ctx.model
            created = post(port, "/api/sessions", params)
            pointer = created["session_id"] + ":" + created["agent_id"]
        if not MASO_SPEC.session_pattern.fullmatch(pointer):
            raise ValueError("无效的 MASO 会话和主 Agent 标识")
        session, root = pointer.split(":")
        path = f"/api/sessions/{session}"
        if request.user_message is not None:
            context_file = ctx.session_path.parent / f"maso-turn-{session}.txt"
            if not context_file.exists():
                endpoint = path + "/extra-system-prompt"
                existing = get(port, endpoint)["extra_system_prompt"] if request.session_id else ""
                rules = (request.instructions + "\n\n"
                         + f"Covey 当前轮的上下文文件：{context_file}\n"
                         + "文件每轮更新。需要本任务检查点路径、附件路径、引用或上次任务状态时，"
                           "先读取这个文件。用户本轮发来的正文以当前用户消息为准。")
                extra = f"{existing}\n\n{rules}" if existing else rules
                send_json(port, "PUT", endpoint, {"extra_system_prompt": extra})
            write_private_text(context_file, request.prompt)
        request.observers.session(pointer)
        turn = Turn(root, input_id)
        deadline = time.monotonic() + ctx.timeout if ctx.timeout else None
        with subscribe(port, path) as events:
            request.check_cancelled()
            sent = True
            try:
                content = request.prompt if request.user_message is None else request.user_message
                receipt = post(port, path + "/messages",
                               {"agent_id": root, "message_id": input_id, "content": content})
                if receipt["message"]["id"] != input_id or receipt["message"]["agent_id"] != root:
                    raise ReplyError("MASO 输入回执不匹配", "identity_mismatch")
                while True:
                    request.check_cancelled()
                    if deadline and time.monotonic() >= deadline:
                        raise ReplyError("MASO 本轮超时", "timeout")
                    try:
                        event, data = events.get(timeout=0.25)
                    except queue.Empty:
                        continue
                    if event == "disconnect":
                        raise ReplyError(data)
                    answer = turn.receive(event, data)
                    if answer:
                        sent = False
                        message_id, text = answer
                        usage = turn.usage()
                        if usage is not None:
                            request.emit("token_usage", usage)
                        state.preserve(pointer, (input_id,), (message_id,), text)
                        return state.finish(text, pointer, "completed", "", identity=True, cleanup=True,
                                            cancel_event=request.inputs.cancel_event, emit=request.emit)
            except ReplyError as exc:
                return state.result("", pointer, status="failed", code=exc.code)
            finally:
                if sent:
                    post(port, path + "/control", {"action": "abort", "agent_id": root})


HARNESS_REGISTRY.register("maso", MasoBackend)
