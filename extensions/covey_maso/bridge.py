"""MASO Cowork Desktop sessions used by ordinary Covey topics."""
from __future__ import annotations

import http.client
import json
import queue
import re
import socket
import threading
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from pathlib import Path

from covey.core.harness import (BackendConfig, BackendRuntime, HARNESS_REGISTRY, HarnessCapabilities, HarnessSpec, TOOL_LIMIT,
                                turn_context_note)
from covey.core.reply_state import ReplyError, ReplyState
from covey.core.state import write_private_text
from covey.core.steps import AnswerNotes, Steps
from covey.core.text import tool_detail
from covey.core.ttft import FirstToken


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


EVENTS = {
    "message_injected",
    "agent_start",
    "turn_start",
    "context_stats",
    "llm_token",
    "llm_tool_stream",
    "tool_use",
    "tool_result",
    "post_llm_response",
    "turn_end",
    "agent_end",
    "agent_error",
}

TTFT_SOURCE = "maso_delta"
SNAPSHOT_INTERVAL = 0.35
SIGNAL_INTERVAL = 1.0
MAX_STREAM_CHARS = 4 * 1024 * 1024

TOOL_NAMES = {
    "bash": "bash",
    "terminal": "bash",
    "exec": "bash",
    "read": "read",
    "edit": "edit",
    "write": "write",
    "glob": "glob",
    "grep": "grep",
    "webfetch": "webfetch",
    "websearch": "websearch",
    "task": "agent",
    "agent": "agent",
    "createagentsession": "agent",
    "forkagentsession": "agent",
    "createagentgroup": "agent",
    "askuserquestion": "question",
}

DETAIL_KEYS = ("command", "file_path", "path", "pattern", "url", "query", "description", "session_name", "agent_name", "skill")

_QUOTA_RE = re.compile(r"quota|insufficient|balance|billing|budget|usage limit reached", re.I)
_RATE_RE = re.compile(r"\b429\b|rate.?limit|too many requests|throughput limit", re.I)
_AUTH_RE = re.compile(r"\b(?:401|403)\b|unauthorized|forbidden|invalid.?api.?key|authentication", re.I)
_FAULT_RE = re.compile(r"\b(?:408|500|502|503|504|529)\b|timeout|timed? out|overloaded|unavailable|connection|reset|refused", re.I)


def _timestamp(value, fallback=None):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return float(fallback) if isinstance(fallback, (int, float)) else time.time()


def _normalize_tool_name(raw):
    name = str(raw or "").strip()
    return TOOL_NAMES.get(name.lower(), name or "tool")


def _extract_tool_detail(args):
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return args.strip()[:500]
    detail = tool_detail(args, DETAIL_KEYS)
    if not detail and isinstance(args, dict) and isinstance(args.get("code"), str):
        first_line = next((line.strip() for line in args["code"].splitlines() if line.strip()), "")
        detail = first_line[:200]
    return detail[:500]


def _classify_probe_error(status: int, error: str) -> str:
    text = str(error or "")
    if status == 401:
        return "authentication_error"
    if status == 403:
        return "quota_exhausted" if _QUOTA_RE.search(text) else "authentication_error"
    if status == 429:
        return "quota_exhausted" if _QUOTA_RE.search(text) else "rate_limited"
    if status in (408, 500, 502, 503, 504, 529):
        return "server_fault"
    if status == 404:
        return "root_failed"
    if _QUOTA_RE.search(text):
        return "quota_exhausted"
    if _RATE_RE.search(text):
        return "rate_limited"
    if _AUTH_RE.search(text):
        return "authentication_error"
    if _FAULT_RE.search(text):
        return "server_fault"
    return "root_failed"


def _probe_post(port, path, body, timeout):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("POST", path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read(64 * 1024).decode("utf-8", "replace")
        try:
            payload = json.loads(raw) if raw.strip() else {}
        except ValueError:
            payload = {"error": raw}
        return response.status, payload if isinstance(payload, dict) else {}
    finally:
        conn.close()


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
    def __init__(self, root, input_id, emit=None):
        self.root = root
        self.input_id = input_id
        self.emit = emit or (lambda kind, data: None)
        self.steps = Steps(self.emit)
        self.notes = AnswerNotes(self.emit)
        self.ttft = FirstToken(self.emit, TTFT_SOURCE)
        self.injected = False
        self.requested = False
        self.sent_at = None
        self.message_id = None
        self.last_response = None
        self.counts = {}
        self.cached = {}
        self.context_window = None
        self.last_context_tokens = None
        self.stream_text = ""
        self.last_snapshot_at = 0.0
        self.last_reasoning_at = 0.0
        self.last_output_at = 0.0
        self.subagents = {}
        self.subagent_usage = {}  # agent_id -> {msg_id: (prompt, completion, cached)}
        self.subagent_models = {}  # agent_id -> actual model reported by subagent
        self.subagent_content = {}  # agent_id -> latest assistant content
        self.pending_task_prompts = {}  # subagent_name -> prompt captured from Task/Fork args
        self.waiting_subagents = False  # True when root entered IDLE waiting for async subagents to finish
        self.actual_model = ""

    def usage(self):
        if self.counts and all(value is not None for value in self.counts.values()):
            return {"input_tokens": sum(value[0] for value in self.counts.values()),
                    "output_tokens": sum(value[1] for value in self.counts.values())}

    def token_event(self):
        base = self.usage()
        if base is None:
            return None
        payload = dict(base)
        if self.cached and len(self.cached) == len(self.counts) and all(v is not None for v in self.cached.values()):
            cached_total = sum(self.cached.values())
            if 0 <= cached_total <= payload["input_tokens"]:
                payload["cache_read_tokens"] = cached_total
        if type(self.last_context_tokens) is int and self.last_context_tokens > 0:
            payload["context_tokens"] = self.last_context_tokens
        if type(self.context_window) is int and self.context_window > 0:
            payload["context_window"] = self.context_window
        if self.actual_model:
            payload["model"] = self.actual_model
        return payload

    def _match_pending_prompt(self, agent_id, name):
        for candidate in (str(name or "").strip(), str(agent_id or "").strip()):
            if not candidate:
                continue
            if candidate in self.pending_task_prompts:
                return self.pending_task_prompts[candidate]
            base = re.sub(r"-[0-9a-f]{4,}$", "", candidate)
            if base in self.pending_task_prompts:
                return self.pending_task_prompts[base]
        return ""

    def _capture_task_prompts(self, tool_name, args):
        if not isinstance(args, dict):
            return
        tname = str(tool_name or "").strip().lower()
        if tname == "task" and isinstance(args.get("tasks"), list):
            for item in args["tasks"]:
                if isinstance(item, dict) and item.get("subagent_name") and item.get("prompt"):
                    self.pending_task_prompts[str(item["subagent_name"]).strip()] = str(item["prompt"]).strip()
        elif tname == "fork" and args.get("prompt"):
            key = str(args.get("agent_name") or "").strip()
            if key:
                self.pending_task_prompts[key] = str(args["prompt"]).strip()
        elif tname == "exec" and isinstance(args.get("code"), str) and "Task" in args["code"]:
            code = args["code"]
            data_map = {str(it.get("key") or ""): str(it.get("value") or "")
                        for it in (args.get("data") or []) if isinstance(it, dict)}
            for m in re.finditer(r'subagent_name\s*:\s*["\']([^"\']+)["\']', code):
                sname = m.group(1).strip()
                window = code[max(0, m.start() - 800):m.end() + 800]
                pm = re.search(r'prompt\s*:\s*["\']([^"\']{4,600})["\']', window)
                if pm and sname not in self.pending_task_prompts:
                    self.pending_task_prompts[sname] = pm.group(1).strip()
                else:
                    dm = re.search(r'prompt\s*:\s*DATA\.([A-Za-z0-9_]+)', window)
                    if dm and data_map.get(dm.group(1)) and sname not in self.pending_task_prompts:
                        self.pending_task_prompts[sname] = data_map[dm.group(1)].strip()

    def _ensure_subagent(self, agent_id, name, ts, *, description="", parent_id=""):
        desc = str(description or "").strip() or self._match_pending_prompt(agent_id, name)
        info = self.subagents.get(agent_id)
        if info is None:
            info = {"name": str(name or agent_id)[:80], "started_at": ts, "status": "running"}
            if desc:
                info["description"] = desc
            if parent_id and parent_id != self.root:
                info["parent_id"] = parent_id
            self.subagents[agent_id] = info
            self.emit("agent_state", {"id": agent_id, **info})
        else:
            changed = False
            if name and info["name"] == agent_id and str(name) != info["name"]:
                info["name"] = str(name)[:80]
                changed = True
            if desc and len(desc) > len(str(info.get("description") or "")):
                info["description"] = desc
                changed = True
            if parent_id and parent_id != self.root and not info.get("parent_id"):
                info["parent_id"] = parent_id
                changed = True
            if changed:
                self.emit("agent_state", {"id": agent_id, **info})
        return info

    def _emit_subagent_usage(self):
        agents = {}
        for sid, msgs in self.subagent_usage.items():
            inp = sum(v[0] for v in msgs.values())
            out = sum(v[1] for v in msgs.values())
            cached = sum(v[2] for v in msgs.values())
            info = self.subagents.get(sid) or {}
            entry = {
                "name": info.get("name") or sid,
                "level": 2 if info.get("parent_id") else 1,
                "input_tokens": inp,
                "cache_read_tokens": cached,
                "cache_write_tokens": 0,
                "output_tokens": out,
            }
            if self.subagent_models.get(sid):
                entry["model"] = self.subagent_models[sid]
            agents[sid] = entry
        if agents:
            self.emit("subtask_usage", {"agents": agents, "unreported": 0, "pending": 0})

    def _receive_subagent(self, agent_id, event, data, ts):
        if event == "agent_start":
            desc = str(data.get("prompt") or data.get("task") or data.get("description") or "").strip()
            pid = str(data.get("parent_agent_id") or "").strip()
            self._ensure_subagent(agent_id, data.get("agent_name"), ts, description=desc, parent_id=pid)
        elif event == "tool_use":
            call_id = data.get("tool_call_id")
            if isinstance(call_id, str) and call_id:
                self._ensure_subagent(agent_id, data.get("agent_name"), ts)
                args = data.get("args")
                if str(data.get("tool") or "").strip().lower() == "sendmessage" and isinstance(args, dict):
                    msg = str(args.get("message") or "").strip()
                    if msg:
                        self.subagent_content[agent_id] = msg
                self.steps.start(call_id, _normalize_tool_name(data.get("tool")),
                                 _extract_tool_detail(args), ts, child_id=agent_id)
        elif event == "tool_result":
            call_id = data.get("tool_call_id")
            if isinstance(call_id, str) and call_id in self.steps:
                ok = bool(data.get("success", True))
                meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
                extra = {"exit_code": meta["exit_code"]} if type(meta.get("exit_code")) is int else {}
                self.steps.finish(call_id, ok, ts, **extra)
        elif event == "post_llm_response":
            self._ensure_subagent(agent_id, data.get("agent_name"), ts)
            content = data.get("content")
            if isinstance(content, str) and content.strip():
                self.subagent_content[agent_id] = content.strip()
            sub_model = str(data.get("model") or "").strip()
            if sub_model and sub_model.lower() != "default":
                self.subagent_models[agent_id] = sub_model[:200]
            msg_id = data.get("id")
            usage = data.get("usage") or {}
            inp, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
            if isinstance(msg_id, str) and msg_id and type(inp) is int and type(out) is int and inp >= 0 and out >= 0:
                cached = usage.get("cached_tokens")
                cached_int = cached if type(cached) is int and cached >= 0 else 0
                self.subagent_usage.setdefault(agent_id, {})[msg_id] = (inp, out, cached_int)
                self._emit_subagent_usage()
        elif event == "agent_end":
            info = self._ensure_subagent(agent_id, data.get("agent_name"), ts)
            reason = data.get("stop_reason")
            status = "completed" if reason == "completed" else ("interrupted" if reason == "aborted" else "errored")
            info["status"] = status
            info["ended_at"] = ts
            summary = str(data.get("last_message") or self.subagent_content.get(agent_id) or "").strip()
            if summary:
                info["summary"] = summary
            self.emit("agent_state", {"id": agent_id, **info})
        elif event == "agent_error":
            info = self._ensure_subagent(agent_id, data.get("agent_name"), ts)
            info["status"] = "errored"
            info["ended_at"] = ts
            summary = str(data.get("error") or data.get("message") or "").strip()
            if summary:
                info["summary"] = summary
            self.emit("agent_state", {"id": agent_id, **info})

    def _append_stream_text(self, chunk, offset):
        if type(offset) is int and 0 <= offset <= len(self.stream_text):
            self.stream_text = (self.stream_text[:offset] + chunk)[-MAX_STREAM_CHARS:]
        else:
            self.stream_text = (self.stream_text + chunk)[-MAX_STREAM_CHARS:]

    def receive(self, event, data, now=None):
        ts = _timestamp(data.get("ts"), now)
        agent_id = data.get("agent_id")
        if agent_id == self.root and event == "message_injected":
            ids = [item["id"] for item in data["injected"]]
            if self.input_id in ids:
                self.injected = True
                self.sent_at = ts
            elif self.injected and (self.waiting_subagents or self.subagents):
                # A subagent woke or messaged the root agent via SendMessage.
                self.waiting_subagents = False
                self.sent_at = ts
            elif self.injected:
                raise ReplyError("会话在运行期间收到其他输入", "identity_mismatch")
            return
        if not self.injected:
            return
        if agent_id != self.root:
            if isinstance(agent_id, str) and agent_id:
                self._receive_subagent(agent_id, event, data, ts)
            return
        if event == "turn_start":
            self.sent_at = ts
            self.stream_text = ""
            self.last_snapshot_at = 0.0
            if not self.requested:
                self.requested = True
                self.emit("model_request", {"received_at": ts})
        elif event == "context_stats":
            window = data.get("context_window")
            if type(window) is int and window > 0:
                self.context_window = window
        elif event == "llm_token":
            reasoning = data.get("reasoning")
            content = data.get("content")
            if isinstance(reasoning, str) and reasoning:
                self.ttft.output(self.sent_at, ts)
                if ts - self.last_reasoning_at >= SIGNAL_INTERVAL or self.last_reasoning_at == 0.0:
                    self.last_reasoning_at = ts
                    self.emit("model_reasoning", {})
            if isinstance(content, str) and content:
                self.ttft.output(self.sent_at, ts)
                if ts - self.last_output_at >= SIGNAL_INTERVAL or self.last_output_at == 0.0:
                    self.last_output_at = ts
                    self.emit("model_output", {"received_at": ts})
                self._append_stream_text(content, data.get("content_offset"))
                if ts - self.last_snapshot_at >= SNAPSHOT_INTERVAL or self.last_snapshot_at == 0.0:
                    self.last_snapshot_at = ts
                    self.emit("answer_snapshot", {"text": self.stream_text})
        elif event == "llm_tool_stream":
            if data.get("state") in ("start", "update") and (ts - self.last_output_at >= SIGNAL_INTERVAL or self.last_output_at == 0.0):
                self.last_output_at = ts
                self.emit("model_output", {"received_at": ts})
        elif event == "tool_use":
            self.ttft.skip()
            if self.notes.held:
                self.notes.to_notes(ts)
            elif self.stream_text:
                self.stream_text = ""
                self.emit("answer_snapshot", {"text": ""})
            self._capture_task_prompts(data.get("tool"), data.get("args"))
            call_id = data.get("tool_call_id")
            if isinstance(call_id, str) and call_id:
                self.steps.start(call_id, _normalize_tool_name(data.get("tool")),
                                 _extract_tool_detail(data.get("args")), ts)
        elif event == "tool_result":
            call_id = data.get("tool_call_id")
            if isinstance(call_id, str) and call_id in self.steps:
                ok = bool(data.get("success", True))
                meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
                extra = {"exit_code": meta["exit_code"]} if type(meta.get("exit_code")) is int else {}
                self.steps.finish(call_id, ok, ts, **extra)
        elif event == "post_llm_response":
            msg_id = data["id"]
            content = data.get("content")
            self.last_response = (msg_id, content)
            raw_model = str(data.get("model") or "").strip()
            if raw_model and raw_model.lower() != "default":
                self.actual_model = raw_model[:200]
            usage = data.get("usage") or {}
            counts = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
            valid_counts = all(type(n) is int and n >= 0 for n in counts)
            self.counts[msg_id] = counts if valid_counts else None
            cached = usage.get("cached_tokens")
            self.cached[msg_id] = cached if type(cached) is int and cached >= 0 else None
            if valid_counts:
                ctx_prompt = usage.get("context_prompt_tokens")
                prompt_used = ctx_prompt if type(ctx_prompt) is int and ctx_prompt >= 0 else counts[0]
                if prompt_used + counts[1] > 0:
                    self.last_context_tokens = prompt_used + counts[1]
            token_payload = self.token_event()
            if token_payload is not None:
                self.emit("token_usage", token_payload)
            has_tools = bool(data.get("has_tool_calls") or data.get("tool_calls"))
            if isinstance(content, str) and content.strip():
                if has_tools:
                    self.notes.text(msg_id, content, show=False)
                    self.notes.to_notes(ts)
                    self.stream_text = ""
                else:
                    self.notes.text(msg_id, content, show=True)
                    self.stream_text = content
            elif has_tools and self.stream_text:
                self.stream_text = ""
                self.emit("answer_snapshot", {"text": ""})
        elif event == "turn_end":
            self.message_id = data.get("message_id") if data.get("outcome") == "completed" else None
        elif event == "agent_error":
            raise ReplyError("MASO 主任务执行失败", "root_failed")
        elif event == "agent_end":
            if data.get("stop_reason") != "completed":
                raise ReplyError("MASO 主任务没有完成", "root_incomplete")
            if any(info.get("status") == "running" for info in self.subagents.values()):
                # Root entered IDLE while async subagents are still running; keep listening until they report back.
                self.waiting_subagents = True
                if self.notes.held:
                    self.notes.to_notes(ts)
                self.stream_text = ""
                return None
            text = data.get("last_message")
            if not isinstance(text, str) or not text.strip() or not self.message_id:
                raise ReplyError("MASO 没有已确认的主回复", "output_missing")
            if self.last_response != (self.message_id, text):
                raise ReplyError("MASO 主回复和本轮消息不一致", "identity_mismatch")
            return self.message_id, text


class MasoBackend(BackendRuntime):
    def capabilities(self, ctx):
        # A session stopped with action=abort goes on in its next turn, so a stopped turn keeps it.
        return HarnessCapabilities(system_instructions=True, managed_system_instructions=True,
                                   resume_interrupted=True, model_requests=True)

    def local_preflight(self, ctx):
        try:
            health = get(ctx.options["maso_port"], "/api/health")
        except (ValueError, RuntimeError):
            health = {}
        if health.get("status") == "ok" and health.get("master_ready") is True:
            return {"status": "configured", "scope": "local_service"}
        return {"status": "unavailable", "reason": "service_unavailable", "scope": "local_service"}

    def probe_model(self, ctx, model, *, timeout=35):
        port = ctx.options["maso_port"]
        key = str(model or "").strip()
        if not key or key == "default":
            try:
                default_info = get(port, "/api/models/default")
            except (ValueError, RuntimeError):
                return False, "server_fault"
            key = str((default_info or {}).get("key") or "").strip()
            if not key:
                return False, "root_failed"
        probe_timeout = min(max(float(timeout or 35), 1.0), 60.0)
        encoded = urllib.parse.quote(key, safe="")
        try:
            status, payload = _probe_post(port, f"/api/providers/{encoded}/test",
                                          {"timeout_s": probe_timeout}, probe_timeout + 5.0)
        except (OSError, TimeoutError, http.client.HTTPException):
            return False, "server_fault"
        if 200 <= status < 300 and payload.get("ok") is True:
            return True, ""
        error_text = payload.get("error") or payload.get("detail") or ""
        return False, _classify_probe_error(status, error_text)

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
                rules = request.instructions + "\n\n" + turn_context_note(context_file)
                extra = f"{existing}\n\n{rules}" if existing else rules
                send_json(port, "PUT", endpoint, {"extra_system_prompt": extra})
            write_private_text(context_file, request.prompt)
        request.observers.session(pointer)
        turn = Turn(root, input_id, emit=request.emit)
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
                        usage = turn.token_event()
                        if usage is not None:
                            request.emit("token_usage", usage)
                        state.preserve(pointer, (input_id,), (message_id,), text)
                        return state.finish(text, pointer, "completed", "", identity=True, cleanup=True,
                                            cancel_event=request.inputs.cancel_event, emit=request.emit)
            except ReplyError as exc:
                return state.result("", pointer, status="failed", code=exc.code)
            finally:
                request.emit("trace_finished", {})
                if sent:
                    post(port, path + "/control", {"action": "abort", "agent_id": root})


HARNESS_REGISTRY.register("maso", MasoBackend)
