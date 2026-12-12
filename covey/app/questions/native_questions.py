"""A backend's question as it arrives: saved once as a record with how it waits, then shown there
- a live native form on its own card, a paused turn, or the task card's question element - and the
check that a live form still belongs to the running task (``live_control``). A checkpoint's question
is registered here too (``defer_question``); checkpoint_questions.py shows it after the result. Before a question is
registered it is looked up among the ones answered before (``dedup``, app/questions/question_dedup.py): refused in the same turn
with the old answer, or registered with the grey line and the extra question its card draws."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from covey.core import butler, butler_settings, memory_words, night_auto_advance, question_gate
from covey.core.butler import is_lead, traits
from covey.core.checkpoint import read_checkpoint
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.locks import resource_lock
from covey.core.proxy import NO_QUESTION
from covey.core import gates
from covey.core.harness import backend_capabilities
from covey.core.roster import LIVE_QUESTIONS
from covey.cards.question_cards import question_element
from covey.app.butler import butler_relay
from covey.app.channels.plain_presenter import is_external_channel, is_isolated_external
from covey.app.questions import question_dedup
from covey.app.project.triage import LEAD
from covey.core import triage as triage_state
from covey.app.questions.question_display import question_card_lock
from covey.core.state import write_private_text
from covey.core.store import directory_store, transition_question
from covey.core.topics import read_topic


def turn_output(job):
    """What the turn wrote before it asked, in order: the text before each tool call (its 进展说明 in the trace,
    core/trace.py note; the backends move it there when a tool starts, core/steps.py AnswerNotes) and the answer
    so far. The caller holds the job's trace lock (app/clicks/interaction.py structured_harness_event)."""
    trace = getattr(job, "tool_trace", None)
    parts = [str(step.get("detail") or "") for step in (trace.steps.values() if trace is not None else ())
             if step.get("status") == "note" and step.get("title") == "进展说明"]
    parts.append(str(getattr(job.progress, "last_content", "") or "") if job.progress else "")
    return "\n\n".join(part.strip() for part in parts if part.strip())


class NativeQuestions:
    """A Harness's native questions. Questions methods it uses are called through ``questions`` (the
    facade), so an override on the Questions instance still intercepts them."""

    def __init__(self, harness, *, runtime, cards, questions) -> None:
        self.harness = harness
        self.runtime = runtime
        self.cards = cards
        self.questions = questions

    def dispatch(self, ctx, job, kind, data, rpc, *, defer_question=False):
        """A backend question, or the end of the turn or task that its pending questions depend on."""
        if kind == "question":
            if not defer_question and rpc is not None and self.refused_in_proxy_topic(ctx, job, data, rpc):
                return
            if not defer_question and self.sent_back(ctx, job, data, rpc):
                return
            marks = self.dedup(ctx, job, data, rpc, defer_question=defer_question)
            if marks is None:
                return  # Refused with the old answer before any record was saved: nothing holds the topic.
            registered = self.register(ctx, job, data, rpc, defer_question=defer_question, marks=marks)
            if registered is not None and not defer_question:
                self.show(ctx, job, rpc, *registered)
                self.mirror(ctx, job, registered[0])
            return
        if kind == "turn_finished":
            for record in self.questions.pending_questions(ctx, job.chat_id):
                if record["job_id"] == job.job_id and not record["blocking"]:
                    record = transition_question(ctx.state_dir / "questions" / (record["token"] + ".json"), {"pending"}, task_finished=True)
                    if record:
                        self.cards.set_task_element(ctx, job, question_element(memory_words.question_view(record, ctx.state_dir)))
            return
        if kind == "cancel_questions":
            # Every pending question of the task, the ones never shown too (display_pending: held for a project's lead,
            # or whose card did not go): pending_questions lists only shown ones, and one left pending holds every later
            # message of its topic once its task is gone (T620).
            rows = directory_store(ctx.state_dir / "questions").query(job_id=job.job_id, topic_id=ctx.topic_id,
                                                                      chat_id=job.chat_id, status="pending")
            for path, _ in rows:
                record = transition_question(path, {"pending"}, status="cancelled")
                if record:
                    self.questions.paint_question_state(ctx, record)  # Nothing for one never shown.
            return

    def mirror(self, ctx, job, path):
        """A 话题区's pending question at the private chat's top level too, with what the turn has written so far
        above it (app/questions/question_display.py mirror); never fails the question."""
        try:
            record = json.loads(Path(path).read_text())
            if triage_state.held(record):
                return  # With the project's lead: copied once it is the owner's (app/project/triage.py show_here).
            if self.questions.display.mirror(ctx, record, turn_output(job), job=job):
                return
            if record.get("status") == "pending" and not json.loads(Path(path).read_text()).get("mirror_state"):
                # Not copied (the card not shown, no butler card to quote): the question as a line, once.
                butler_relay.question_asked(ctx, job, record, messenger=self.cards.messenger, voice=self.harness.voice,
                                          log=self.runtime.log)
        except Exception as exc:  # noqa: BLE001 - the question stands in the topic
            self.runtime.log(f"question top-level copy of job #{job.job_id} failed: {type(exc).__name__}")

    def refused_in_proxy_topic(self, ctx, job, data, rpc):
        """A 代答 topic (app/proxy/proxy.py) never asks the owner: its native question is answered at once with
        NO_QUESTION and the turn goes on to its reply. Not a Harness whose refusal ends the run (core/gates.py
        ``refusal_ends_run``)."""
        if gates.refusal_ends_run(backend_capabilities(getattr(self.harness, "backend", None), ctx), self.harness.spec):
            return False
        try:
            if not read_topic(ctx).get("proxy"):
                return False
        except (OSError, ValueError, AttributeError):
            return False
        rpc.reject_question(data["request_id"], NO_QUESTION)
        self.runtime.log(f"proxy job=#{job.job_id} native question refused")
        return True

    def sent_back(self, ctx, job, data, rpc):
        """A topic turn's native question sent back to it once, in the same turn, before it is registered (问题卡退回,
        core/question_gate.py): a card of small choices whose recommended option says no cost, or a new session's card
        about a plan the turn has not given (told to write it before it asks again).
        Only on a Harness that takes a refusal back in the same turn (app/questions/question_dedup.py in_turn); never the
        butler's or a lead's. Never raises."""
        try:
            if (not question_dedup.in_turn(self.harness, rpc) or is_lead(job.topic_id, job.chat_id)
                    or traits(job.topic_id, job.chat_id).own_turn):
                return False
            # The job's record too: a Bridge that restarted while the turn went on has a job without it.
            seen = job.question_bounce or (find_job_record(ctx.state_dir, job.message_id) or {}).get(question_gate.FIELD) or {}
            if seen.get("request") == str(data.get("request_id")):
                return True  # Refused already (the same event again): its turn went on without it.
            if seen:
                return False
            bounce = question_gate.check(data.get("questions"), reply=turn_output(job), request=job.user_text,
                                         first_turn=job.fresh_session)
            if bounce is None:
                return False
            # Saved before the refusal, as dedup's note_refused is: a redelivered event finds it and is not asked either.
            job.question_bounce = {"reasons": list(bounce.reasons), "how": "refused", "request": str(data["request_id"])}
            upsert_job_record(ctx.state_dir, job.message_id, **{question_gate.FIELD: job.question_bounce})
            rpc.reject_question(data["request_id"], bounce.prompt(question_gate.NATIVE))
            self.runtime.log(f"question of job #{job.job_id} sent back: {','.join(bounce.reasons)}")
            return True
        except Exception as exc:  # noqa: BLE001 - the question is asked as before
            self.runtime.log(f"question bounce of job #{job.job_id} failed: {type(exc).__name__}")
            return False

    def dedup(self, ctx, job, data, rpc, *, defer_question):
        """A question answered before (app/questions/question_dedup.py), before it is registered: None when it is refused here with
        the old answers (every question of it a hit, none of the high-risk classes, a backend that takes the refusal back
        in the same turn, none refused before: ``in_turn``, ``may_refuse``), else what its record keeps (the grey line's
        ``dedup``, the ``extra_questions``; {} for nothing). A question its project's lead is to have (app/project/triage.py
        ``leads``) is never refused: the old answer goes to the lead with it, and it gets no extra question; nor does one
        of a turn that is not the owner's own (app/questions/question_dedup.py owner_turn). Never raises."""
        questions = data.get("questions")
        if not questions or not isinstance(questions, list) or any(not isinstance(q, dict) or q.get("isSecret") for q in questions):
            return {}
        if question_dedup.engine() is None:
            return {}  # No similarity to match by yet: nothing is matched (app/questions/question_dedup.py).
        try:
            state = ctx.state_dir
            asking = {"topic_id": job.topic_id, "chat_id": job.chat_id, "job_id": job.job_id, "questions": questions,
                      "blocking": data.get("isBlocking", True) is not False, "status": "pending"}
            refusing = not defer_question and question_dedup.in_turn(self.harness, rpc)
            rows = question_dedup.refused(state, job.topic_id) if refusing else []
            if any(row.get("request") == str(data.get("request_id")) for row in rows):
                return None  # Refused already (the same event again): its turn went on without it.
            hits = question_dedup.check(ctx, asking, questions)
            leads = self.questions.triage.leads(ctx, asking)
            if (hits and not leads and refusing
                    and all(str(q.get("id")) in hits and not question_dedup.risky(q) for q in questions)
                    and all(question_dedup.may_refuse(rows, q, hits[str(q.get("id"))]) for q in questions)):
                pairs = [(q, hits[str(q.get("id"))]) for q in questions]
                question_dedup.note_refused(state, job, data["request_id"], pairs)
                rpc.reject_question(data["request_id"], question_dedup.reject_text(pairs))
                question_dedup.signal(state, [hit for _, hit in pairs])
                self.runtime.log(f"question of job #{job.job_id} answered before: refused with {len(pairs)} old answer(s)")
                return None
            kept = question_dedup.marks(hits)
            mine = question_dedup.owner_turn(getattr(self.runtime, "access", None), job)  # The class question: his turn only.
            extra = [] if leads or not mine else question_dedup.class3(ctx, asking, questions)
            if extra:
                kept[question_dedup.EXTRA_KEY] = extra
            return kept
        except Exception as exc:  # noqa: BLE001 - the question is asked as before
            self.runtime.log(f"question dedup of job #{job.job_id} failed: {type(exc).__name__}")
            return {}

    def register(self, ctx, job, data, rpc, *, defer_question, marks=None):
        """Save a backend's question as a record (once: a redelivered event finds it saved), with
        how it waits: a live native form, a paused turn, or a form shown after the result.
        ``marks``: what ``dedup`` found, kept beside the questions (never in them: live_question_proof hashes those).
        None when it cannot be asked here."""
        if not data.get("questions") or any(q.get("isSecret") for q in data["questions"]):
            if rpc is not None:
                rpc.reject_question(data["request_id"], "Secret or empty questions cannot be collected in Feishu")
            return None
        token = hashlib.sha256(f"{job.message_id}-{data['request_id']}".encode()).hexdigest()[:16]
        record = {
            "token": token,
            "topic_id": job.topic_id,
            "chat_id": job.chat_id,
            "job_id": job.job_id,
            "job_key": job.message_id,
            "harness_id": ctx.options.get("harness_id", ""),
            "binding_revision": ctx.options.get("binding_revision", 1),
            "card_id": job.progress.card_id if job.progress else "",
            "questions": data["questions"],
            "blocking": data.get("isBlocking", True)
            or read_checkpoint(Path(job.checkpoint_path)).get("requires_user") is True,
            "request_id": data["request_id"],
            "backend_session_id": getattr(rpc, "session_id", "") or getattr(rpc, "thread_id", ""),
            "status": "pending",
            "created_at": time.time(),
            **({"origin": data["origin"]} if isinstance(data.get("origin"), str) and data["origin"] else {}),
            **(marks or {}),
        }
        if (any(isinstance(q, dict) and q.get(night_auto_advance.FLAG) is True for q in record["questions"])
                and not butler.is_butler_topic(job.topic_id, job.chat_id)):
            # 夜间自动推进: the settings read only for a card the asking turn allowed to go on by itself.
            loaded = butler_settings.load(ctx.state_dir)
            active = night_auto_advance.window(loaded, record["created_at"])
            suppressed = False
            if active is not None and active.mode == night_auto_advance.BUSY:
                from covey.app import lane_routing
                suppressed = lane_routing.should_suppress_busy_autonomy(
                    ctx.state_dir, topic_id=job.topic_id, chat_id=job.chat_id, now=record["created_at"])
            if active is not None and not suppressed:
                past = [row for _, row in directory_store(ctx.state_dir / "questions").query(
                    topic_id=job.topic_id, status="answered", readonly=True)]
                window_count = night_auto_advance.topic_window_count(past, job.topic_id, active.start, active.end)
                record.update(night_auto_advance.stamp(record, loaded, record["created_at"], window_count=window_count))
        pause_question = (not defer_question and record["blocking"] and rpc is not None
            and not getattr(rpc, "native_blocking_questions", False)
            and bool(job.bridge_run_id))
        live_question = (not defer_question and record["blocking"] and rpc is not None
            and getattr(rpc, "native_blocking_questions", False) is True and self.harness.spec.name in LIVE_QUESTIONS
            and bool(job.bridge_run_id))
        if live_question:
            record.update(native_live_question=True, display_pending=True,
                          live_question_proof=data.get("live_question_proof"))
        if defer_question or pause_question:
            record.update(body_delivery_required=True, body_delivery_confirmed=False, display_pending=True)
        if pause_question:
            record.update(native_paused_question=True, result_run_id=job.bridge_run_id,
                result_generation=getattr(getattr(rpc, "reply_state", None), "generation", None),
                backend_turn_id=getattr(rpc, "turn_id", ""))
            job.checkpoint_question_deferred = True
            job.native_question_deferred = True
            # Before the pause withdraws the candidate: a record so left is redelivered, never run again
            # (saved_results.reruns_after_withdrawal), even if its runner dies first.
            upsert_job_record(ctx.state_dir, job.message_id, native_question_deferred=True)
        if not defer_question and record["blocking"] and rpc is not None:
            job.native_question_active = True
        path = ctx.state_dir / "questions" / (token + ".json")
        with resource_lock("question", path):
            if path.exists():
                record = json.loads(path.read_text())
            else:
                record.update(schema_version=1, revision=1)
                write_private_text(path, json.dumps(record, ensure_ascii=False))
        return path, record, pause_question, live_question

    def show(self, ctx, job, rpc, path, record, pause_question, live_question):
        """Show a saved, pending question where it waits for its answer."""
        if record["status"] != "pending":
            self.questions.paint_question_state(ctx, record)
            return
        if record["blocking"]:
            cp = read_checkpoint(Path(job.checkpoint_path))
            cp.update(requires_user=True, question="\n".join(q["question"] for q in record["questions"]))
            write_private_text(Path(job.checkpoint_path), json.dumps(cp, ensure_ascii=False))
        if live_question and self.questions.triage.route(ctx, job, record) == LEAD:
            self.hold(ctx, job, record)
            return
        if live_question:
            self.cards.close_streaming_reply(ctx, job.progress) if job.progress else None
            with question_card_lock(path):
                with resource_lock("question", path):
                    record = json.loads(path.read_text())
                    with rpc.control_lock:
                        self.live_control(ctx, job, record)
                visible = question_dedup.drawn({**record, "display_pending": False})
                if is_isolated_external(self.runtime, job, ctx) or is_isolated_external(self.runtime, record, ctx):
                    shown = bool(self.questions.display.publish_private_external(ctx, record, visible=visible, job=job))
                elif is_external_channel(job, ctx) or is_external_channel(record, ctx):
                    shown = bool(self.questions.display.publish_plain(ctx, record, visible=visible))
                elif self.runtime.access.feishu_deliverable(job.chat_id):
                    # Feishu can clear unsent form values when any sibling
                    # task-card element refreshes. Keep live forms on their
                    # own stable card; activity and process pages stay live.
                    shown = bool(self.questions.publish_question_card(ctx, record, visible=visible))
                else:
                    shown = True
                record = self.questions.display.commit_display(ctx, path, shown and not job.cancel_event.is_set())
                upsert_job_record(ctx.state_dir, job.message_id, question_delivery_ok=not record["display_pending"])
            return
        if pause_question:
            rpc.wait_for_answer("\n".join(q["question"] for q in record["questions"]))
            return
        if is_isolated_external(self.runtime, job, ctx) or is_isolated_external(self.runtime, record, ctx):
            drawn = question_dedup.drawn(record)
            self.questions.display.publish_private_external(ctx, record, visible=drawn, job=job)
        elif is_external_channel(job, ctx) or is_external_channel(record, ctx):
            drawn = question_dedup.drawn(record)
            self.questions.display.publish_plain(ctx, record, visible=drawn)
        elif self.runtime.access.feishu_deliverable(job.chat_id):
            self.cards.close_streaming_reply(ctx, job.progress) if job.progress else None
            drawn = question_dedup.drawn(record)
            if not self.cards.set_task_element(ctx, job, question_element(memory_words.question_view(drawn, ctx.state_dir))):
                self.questions.publish_question_card(ctx, record, **({"visible": drawn} if drawn is not record else {}))
        if record["blocking"] and rpc is not None and not getattr(rpc, "native_blocking_questions", False):
            rpc.wait_for_answer("\n".join(q["question"] for q in record["questions"]))

    def hold(self, ctx, job, record):
        """A live question the project's lead has (app/project/triage.py): no card; the task's record says its question is delivered
        (nothing offers a retry for it) and its card says where it is. The turn goes on waiting for the answer."""
        upsert_job_record(ctx.state_dir, job.message_id, question_delivery_ok=True)
        self.questions.triage.note(ctx, job, record)

    def live_control(self, ctx, job, record):
        proof = record.get("live_question_proof")
        keys = {"version", "backend", "run_id", "generation", "session_id", "request_id",
                "request_session_id", "message_id", "call_id", "questions_sha256"}
        control = job.backend_control if job is not None else None
        if (job is None or self.runtime.jobs.by_id.get(job.job_id) is not job or job.cancel_event.is_set()
                or job.topic_id != ctx.topic_id or job.chat_id != record.get("chat_id")
                or not isinstance(proof, dict) or set(proof) != keys
                or type(proof["version"]) is not int or proof["version"] != 1
                or self.harness.spec.name not in LIVE_QUESTIONS or proof["backend"] != self.harness.spec.name
                or proof["run_id"] != job.bridge_run_id or type(proof["generation"]) is not int
                or proof["request_id"] != record.get("request_id")
                or proof["session_id"] != record.get("backend_session_id")
                or hashlib.sha256(json.dumps(record["questions"], ensure_ascii=False, sort_keys=True).encode()).hexdigest() != proof["questions_sha256"]
                or control is None or getattr(control, "native_blocking_questions", False) is not True
                or not callable(getattr(control, "verify_question_request", None))
                or not control.verify_question_request(proof)):
            raise ValueError("原生问题已失效或失去当前执行上下文")
        return control

    def retry_live(self, ctx, chat_id, job):
        rows = directory_store(ctx.state_dir / "questions").query(job_id=job.job_id, topic_id=ctx.topic_id,
                                                                  chat_id=chat_id, status="pending")
        live = [(path, row) for path, row in rows if row.get("native_live_question") is True]
        if not live:
            return None
        try:
            for path, _ in live:
                with question_card_lock(path):
                    with resource_lock("question", path):
                        record = json.loads(path.read_text())
                        if record.get("status") != "pending":
                            raise ValueError("原生问题已经解决")
                        control = job.backend_control
                        with control.control_lock:
                            self.live_control(ctx, job, record)
                    if not record.get("display_pending"):
                        continue
                    visible = question_dedup.drawn({**record, "display_pending": False})
                    if is_isolated_external(self.runtime, job, ctx) or is_isolated_external(self.runtime, record, ctx):
                        shown = bool(self.questions.display.publish_private_external(ctx, record, visible=visible, job=job))
                    elif is_external_channel(job, ctx) or is_external_channel(record, ctx):
                        shown = bool(self.questions.display.publish_plain(ctx, record, visible=visible))
                    else:
                        shown = bool(self.questions.publish_question_card(ctx, record, visible=visible))
                    if not shown or job.cancel_event.is_set():
                        upsert_job_record(ctx.state_dir, job.message_id, question_delivery_ok=False)
                        return "原生问题控件仍未送达；没有发送答案或重新执行任务。"
                    self.questions.display.commit_display(ctx, path, True)
            upsert_job_record(ctx.state_dir, job.message_id, question_delivery_ok=True)
            return "原生问题控件已重新投递；仍由原任务等待回答，没有重新执行。"
        except Exception:
            return "原生问题已失效或投递状态未确认；没有发送答案或重新执行任务。"
