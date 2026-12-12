"""The controls of a running ACP turn (AcpControl): a supplement into it over the ``_session/steering`` extension, and the
agent's questions to the owner kept open until they are answered (a live question, core/roster.py ``live_questions``).

A supplement goes only to an agent that offered ``_meta.steering.supported`` (backends/acp/offer.py), only while its prompt
runs, with ``idleBehavior: promptRequired`` so an agent with no turn running never starts one of its own: ``injected``
is taken; ``promptRequired``, ``failed`` or an error answer is SteerRefused (not taken: the Bridge sends it as the next
turn); no answer in ``STEER_WAIT`` seconds may have been taken and is never sent again (rule 6).

A question is an ``elicitation/create`` form (``form_questions``: each property a question, a choice of the options it
allows, several for an array; one that takes text or a number is answered in words) or a ``session/request_permission``
the agent's ``question_requests`` names (one question, its options the request's, one of them chosen). Its answer is the
form's ``accept`` with the values the schema asks for, or the option chosen; a refusal is the form's ``decline`` (the
agent goes on without it) or the request cancelled.
"""
from __future__ import annotations

import hashlib
import json
import queue
import re
import threading
import uuid

from covey.core.steer import SteerRefused, refuse_steer, steer_text

STEER_WAIT = 15  # Seconds a supplement waits for the agent's answer to it.
MAX_QUESTIONS = 4  # A form with more is declined: a card asks at most this many.
COMPANION = ("_custom", "__other", "_other")  # A choice's own free answer beside it (claude-agent-acp's "Other", agy's).
# A form's message that only says a question is coming (agy: "The agent has a question.", its question in the field's
# title; claude-agent-acp's for several): the field's own words are the question then.
GENERIC = re.compile(r"^(?:The agent has (?:a question|\d+ questions)|Please answer the following questions)\.?$", re.I)
YES, NO = "是", "否"


def _options(spec):
    """(label -> value, multiple) of a property that is a choice (an enum or a oneOf of a string, the items of an array, a
    boolean); None for one answered in words."""
    kind = spec.get("type")
    if kind == "boolean":
        return {YES: True, NO: False}, False
    if kind == "array":
        items = spec.get("items") if isinstance(spec.get("items"), dict) else {}
        listed = items.get("anyOf") if isinstance(items.get("anyOf"), list) else None
        values = items.get("enum") if isinstance(items.get("enum"), list) else None
        multiple = True
    elif kind == "string":
        listed = spec.get("oneOf") if isinstance(spec.get("oneOf"), list) else None
        values = spec.get("enum") if isinstance(spec.get("enum"), list) else None
        multiple = False
    else:
        return None
    found = {}
    for row in listed or ():
        if isinstance(row, dict) and isinstance(row.get("const"), str):
            found[str(row.get("title") or row["const"])[:100]] = row["const"]
    for value in values or ():
        if isinstance(value, str):
            found[value[:100]] = value
    return (found, multiple) if found else None


def form_questions(params):
    """(questions as a card asks them, how each answer becomes the form's content) of an ``elicitation/create`` form;
    ValueError when it is not one Covey can ask (a URL, no field, more than MAX_QUESTIONS)."""
    if params.get("mode") != "form":
        raise ValueError("只接表单形式的提问")
    schema = params.get("requestedSchema") if isinstance(params.get("requestedSchema"), dict) else {}
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = set(schema.get("required") or ()) if isinstance(schema.get("required"), list) else set()
    message = str(params.get("message") or "").strip()
    keys = [key for key, spec in props.items() if isinstance(spec, dict)
            and not any(key.endswith(end) and key[:-len(end)] in props for end in COMPANION)]
    if not keys or len(keys) > MAX_QUESTIONS:
        raise ValueError(f"表单有 {len(keys)} 个字段，只接 1 到 {MAX_QUESTIONS} 个")
    questions, fields = [], []
    for index, key in enumerate(keys):
        spec = props[key]
        title = str(spec.get("title") or "").strip()
        said = message if len(keys) == 1 and not GENERIC.match(message) else ""
        words = str(spec.get("description") or "").strip() or said or title or (message if len(keys) == 1 else "") or key
        choice = _options(spec)
        companion = next((key + end for end in COMPANION if key + end in props), "")
        question = {"id": str(index), "question": words[:2000], "header": (title or "补充信息")[:40],
                    "multiple": bool(choice and choice[1])}
        if choice:
            question["options"] = [{"label": label, "description": ""} for label in choice[0]]
        questions.append(question)
        fields.append({"key": key, "type": spec.get("type"), "choice": choice[0] if choice else None,
                       "multiple": bool(choice and choice[1]), "required": key in required, "companion": companion})
    if len({q["question"] for q in questions}) != len(questions):
        for q in questions:
            q["question"] = f"{q['header']}：{q['question']}"
    return questions, fields


def form_content(fields, answers):
    """The form's ``content`` for the card's answers ({question id: {"answers": [words]}}); ValueError for a required
    field not answered, a number that is none, or words where only the options do."""
    content = {}
    for index, field in enumerate(fields):
        values = (answers.get(str(index)) or {}).get("answers") if isinstance(answers.get(str(index)), dict) else None
        values = [v.strip() for v in values if isinstance(v, str) and v.strip()] if isinstance(values, list) else []
        if not values:
            if field["required"]:
                raise ValueError("有必答的问题没有回答")
            continue
        choice = field["choice"]
        if choice is not None:
            chosen = [choice[v] for v in values if v in choice]
            other = [v for v in values if v not in choice]
            if other and field["companion"]:
                content[field["companion"]] = "；".join(other)
            elif other:
                raise ValueError("请选给出的选项")
            if field["multiple"]:
                content[field["key"]] = chosen
            elif chosen:
                content[field["key"]] = chosen[0]
            elif field["required"]:
                raise ValueError("请选给出的选项")
        elif field["type"] in ("number", "integer"):
            try:
                number = float(values[0])
            except ValueError:
                raise ValueError("这一题要填数字") from None
            content[field["key"]] = int(number) if field["type"] == "integer" and number.is_integer() else number
        else:
            content[field["key"]] = "；".join(values)
    return content


def permission_question(params):
    """(the question, option label -> optionId) of a permission request the agent asks the owner with."""
    call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
    options = {}
    for row in params.get("options") or ():
        if isinstance(row, dict) and isinstance(row.get("optionId"), str) and row["optionId"]:
            options[str(row.get("name") or row["optionId"])[:100]] = row["optionId"]
    if not options:
        raise ValueError("提问没有可选的选项")
    words = str(call.get("title") or "").strip() or "agent 有个问题"
    return {"id": "0", "question": words[:2000], "header": "补充信息", "multiple": False,
            "options": [{"label": label, "description": ""} for label in options]}, options


class AcpControl:
    """The turn's controls (core/harness.py RunHandle). ``conn``: the agent's connection (backends/acp/client.py);
    ``state``: the turn's ReplyState; ``emit``: RunRequest.emit; ``steering``: whether the agent offered it; ``label``: its
    name in a refusal."""
    native_blocking_questions = True

    def __init__(self, conn, state, emit, *, steering, label, harness="acp"):
        self.conn, self.reply_state, self.emit = conn, state, emit
        self.supports_steer = bool(steering)
        self.label, self.harness = label, harness
        self.control_lock = threading.RLock()
        self.user_requests = set()
        self.questions = {}  # request id -> {"rid", "kind", "proof", "questions", "fields" or "options"}
        self.session_id = ""
        self.ready = False  # The prompt runs: a supplement and an answer can go in.
        self.closing = False
        self.control_error = False

    @property
    def awaiting_answer(self):
        """A question keeps the turn open until it is answered; it takes no supplement meanwhile."""
        return bool(self.user_requests)

    # --- supplements ----------------------------------------------------------------------------------------------

    def steer(self, text, event_id):
        if not self.supports_steer:
            raise SteerRefused(f"{self.label} 不能在执行中补充，请在本轮结束后发送下一轮要求")
        answer = queue.Queue()
        with self.control_lock:
            refuse_steer(text, waiting=bool(self.user_requests), closing=self.closing, ready=self.ready, label=self.label)
            self.conn.request("_session/steering", {
                "sessionId": self.session_id, "prompt": [{"type": "text", "text": steer_text(text)}],
                "_meta": {"steering": {"idleBehavior": "promptRequired"}}}, answer=answer)
        try:
            row = answer.get(timeout=STEER_WAIT)
        except queue.Empty:
            raise RuntimeError(f"{self.label} 没有回应这条补充，不确定它收到没有") from None
        if row is None:
            raise RuntimeError(f"{self.label} 的连接在补充送出后断了，不确定它收到没有")
        if isinstance(row.get("error"), dict):
            raise SteerRefused(f"{self.label} 没有接这条补充：{str(row['error'].get('message') or '')[:120]}")
        outcome = (row.get("result") or {}).get("outcome") if isinstance(row.get("result"), dict) else None
        if outcome == "promptRequired":
            raise SteerRefused("任务正在收尾，不能再补充；请在本轮结束后发送下一轮要求")
        if outcome not in ("injected", "startedNewTurn"):
            raise SteerRefused(f"{self.label} 没有接这条补充（{outcome or '没有说结果'}）")
        return {"outcome": outcome}

    # --- questions ------------------------------------------------------------------------------------------------

    def ask(self, rid, kind, questions, extra, call_id=""):
        """Hold the agent's request ``rid`` as a question and publish it; its request id (unique in the turn)."""
        with self.control_lock:
            request_id = "acp-" + uuid.uuid4().hex[:16]
            proof = {"version": 1, "backend": self.harness, "run_id": self.reply_state.run_id,
                     "generation": self.reply_state.generation, "session_id": self.session_id, "request_id": request_id,
                     "request_session_id": self.session_id, "message_id": str(call_id or rid), "call_id": str(call_id or rid),
                     "questions_sha256": hashlib.sha256(json.dumps(questions, ensure_ascii=False, sort_keys=True).encode()).hexdigest()}
            self.questions[request_id] = {"rid": rid, "kind": kind, "proof": proof, "questions": questions, **extra}
            self.user_requests.add(request_id)
        self.emit("question", {"request_id": request_id, "questions": questions, "isBlocking": True,
                               "live_question_proof": proof}, self)
        return request_id

    def verify_question_request(self, proof):
        rid = proof.get("request_id") if isinstance(proof, dict) else None
        pending = self.questions.get(rid)
        process = getattr(self.conn, "process", None)
        return bool(pending and pending["proof"] == proof and rid in self.user_requests and self.ready and not self.closing
                    and not self.control_error and (process is None or process.poll() is None)
                    and proof["generation"] == self.reply_state.generation and proof["session_id"] == self.session_id)

    def answer(self, request_id, answers):
        with self.control_lock:
            pending = self.questions.get(request_id)
            if not pending or not self.verify_question_request(pending["proof"]):
                raise ValueError("ACP 的问题已失效")
            if pending["kind"] == "form":
                reply = {"action": "accept", "content": form_content(pending["fields"], answers)}
            else:
                values = (answers.get("0") or {}).get("answers") if isinstance(answers.get("0"), dict) else None
                chosen = [pending["options"][v] for v in values or () if isinstance(v, str) and v in pending["options"]]
                if len(chosen) != 1:
                    raise ValueError("请在给出的选项里选一个")
                reply = {"outcome": {"outcome": "selected", "optionId": chosen[0]}}
            self._reply(pending["rid"], reply)
            self.user_requests.discard(request_id)
            self.questions.pop(request_id, None)
        self.emit("question_resolved", {"requestId": request_id})

    def reject_question(self, request_id, reason):
        with self.control_lock:
            pending = self.questions.pop(request_id, None)
            self.user_requests.discard(request_id)
            if pending is not None:
                self._reply(pending["rid"], {"action": "decline"} if pending["kind"] == "form"
                            else {"outcome": {"outcome": "cancelled"}})

    def wait_for_answer(self, question):
        pass  # The agent's request stays unanswered until the owner answers: the turn is waiting already.

    def cancelled(self, rid):
        """The agent took its request ``rid`` back (``$/cancel_request``): its question is no longer asked."""
        with self.control_lock:
            found = [key for key, row in self.questions.items() if row["rid"] == rid]
            for key in found:
                self.questions.pop(key, None)
                self.user_requests.discard(key)
        for key in found:
            self.emit("question_cancelled", {"requestId": key})

    def _reply(self, rid, result):
        try:
            self.conn.reply(rid, result)
        except Exception:
            self.control_error = True
            raise

    def close(self):
        """The turn ends: nothing more goes in; a question still open is the agent's no more."""
        with self.control_lock:
            self.closing, self.ready = True, False
            left = list(self.user_requests)
            self.user_requests.clear()
            self.questions.clear()
        for key in left:
            self.emit("question_cancelled", {"requestId": key})
