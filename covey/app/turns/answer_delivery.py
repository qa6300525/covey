"""TurnDelivery's (app/turns/turn_delivery.py) answer card sent on its own: ``AnswerParts`` sends the verified reply as its card
where the placement table puts it, with its 产物 and 输入/输出 (app/turns/answer_cards.py makes their lines and keeps the
cards for the upload) and the line or "你问" block atop it, through app/turns/saved_send.py, as each redelivery sends it. A reply
Feishu's audit refuses even masked goes as a file of the same saved text, with one line why (``refused_as_file``)."""
from __future__ import annotations

import logging
import dataclasses

from covey.app.turns import answer_cards, saved_send
from covey.cards.elements import item, note, text_button
from covey.cards.project_card import SEND_LABEL, TALK_KIND
from covey.core import placement, projects
from covey.app.launch.switch_handoff import topic_controls
from covey.core.jobs import find_job_record, job_key, quick_held
from covey.core.saved_results import FILE_BYTES, display_saved_reply, saved_delivery_key, saved_delivery_kind
from covey.feishu.transport import last_failure, set_failure

# The line after a saved reply Feishu's audit refused even masked (feishu/delivery.py), sent as a file instead (#24).
AUDIT_FILE_NOTE = "飞书内容审核拦下了这条回答（打码后也没通过），原文作为文件发在上面。"


class AnswerParts:
    """TurnDelivery's (app/turns/turn_delivery.py) answer card sent on its own: the verified reply as its card where the placement
    table puts it (``_answer_apart``), the 产物 and 输入/输出 under it (``answer_tail``; on a small card after a file)
    and the line or "你问" block atop it (``answer_head``, ``ask_block``). It reads the job, context, turn and senders
    of the TurnDelivery it is part of."""

    def _answer_apart(self, sent, delivery_text):
        """The verified reply as its answer card (a file when it is one), where the placement table puts it
        (core/placement.py ``answer``), then its 产物 and 输入/输出 when the card could not carry them. What goes out
        is kept first (app/turns/saved_send.py keep): a redelivery under the same key sends the same card."""
        job, ctx, turn = self.job, self.ctx, self.turn
        # Use the same immutable route and key on first send and every retry.
        # Do not switch transports after an ambiguous send result.
        tail, files, status = self.answer_tail()
        if quick_held(job):
            tail = [*tail, *self.topic_controls()]  # A quick answer has no task card to carry them.
        proj = projects.lead_record(ctx.state_dir, str(job.topic_id or ""), str(job.chat_id or "")) if job.topic_id else None
        if proj and proj.get("id"):
            tail = [*tail, item(note("回复这张卡，就是接着跟负责人说"),
                                text_button(SEND_LABEL, {"kind": TALK_KIND, "project_id": str(proj["id"])}))]
        key = saved_delivery_key(self.prefix, job_key(job.message_id, job.job_id), turn.verified_delivery)
        # The butler's card is in the owner's message's thread (core/placement.py Row.answer TOP): its
        # answer goes to the top level as a message of its own, a "你问" link to that message above it.
        row = placement.plan(ctx.state_dir, job).row
        top = row.answer == placement.TOP
        if top or not str(getattr(ctx, "reply_to_message_id", "") or "").startswith("om_"):
            from covey.app import lane_routing
            if lane_routing.should_suppress_dm(ctx.state_dir, job):
                self.runtime.log(f"side-lane quiet suppressed top-level answer job=#{job.job_id}")
                sent.delivered = True
                return
        # In a 话题区's thread it leads with the turn's status, T number and title instead.
        headed = not top and self.headed(row)
        head = saved_send.heads(top, headed, self.ask_block, self.answer_head)
        authorized_text = display_saved_reply(turn.verified_delivery, turn.verified_outcome)
        as_file = (len(delivery_text.encode("utf-8")) > FILE_BYTES if getattr(self, "polished_text", None)
                   else saved_delivery_kind(turn.verified_delivery, turn.verified_outcome) == "file")
        outgoing = saved_send.plan(
            ctx, job.job_id, turn.status, turn.verified_delivery, delivery_text, key=key,
            file=as_file, top=top, tail=tail,
            head=head, bare=self.bare(), files=files, upload_status=status, chat_id=str(job.chat_id or ""),
            log=self.runtime.log, plain=row.plain)
        if getattr(self, "polished_text", None) and delivery_text != authorized_text:
            outgoing = saved_send.signed(outgoing, authorized_text)
        saved_send.keep(ctx.state_dir, job_key(job.message_id, job.job_id), outgoing, self.runtime.log)
        sent.delivered, self.answer_message = saved_send.send_saved(
            ctx, job, delivery_text, outgoing, send=self.send_text, artifacts=self.artifacts, log=self.runtime.log)
        refused = last_failure()
        if (not sent.delivered and not outgoing.file and refused is not None and refused.category == "audit_rejected"
                and not refused.ambiguous):
            sent.delivered = self.refused_as_file(outgoing, delivery_text, tail, files, status, head)

    def refused_as_file(self, outgoing, delivery_text, tail, files, status, head=()) -> bool:
        """Feishu's audit refused the saved reply even masked (feishu/delivery.py): the same saved text as a file where
        the answer would have gone, its 产物, 改动 and 输入/输出 on the small card after it as a long answer's go (``tail``,
        app/turns/saved_send.py; under a key of its own), that card opening with the answer's row (``head``: who speaks and the
        owner's words, or the topic's row in its thread; nothing of the refused reply), then one line why
        (AUDIT_FILE_NOTE), #24. Only the saved text is sent, the model is not run again (rule 5). Whether the file went;
        when it did not, the audit's refusal stays the turn's failure."""
        job, ctx, turn = self.job, self.ctx, self.turn
        refused = last_failure()
        fallback = saved_send.plan(ctx, job.job_id, turn.status, turn.verified_delivery, delivery_text,
                                   key=f"{outgoing.key}-audit-file", file=True, top=outgoing.top, tail=tail, head=head,
                                   bare=self.bare(), files=files, upload_status=status,
                                   plain=placement.plan(ctx.state_dir, job).row.plain)
        delivered, _ = saved_send.send_saved(ctx, job, delivery_text, fallback, send=self.send_text,
                                             artifacts=self.artifacts, log=self.runtime.log)
        if not delivered:
            set_failure(refused)
            return False
        where = dataclasses.replace(ctx, reply_to_message_id="") if outgoing.top else ctx
        self.audit_file = True
        self.runtime.log(f"answer of job #{job.job_id} refused by Feishu's audit even masked; sent as a file")
        try:
            self.send_text(where, job.chat_id, AUDIT_FILE_NOTE, f"{self.prefix}-audit-file-{job.message_id}")
        except Exception as exc:  # noqa: BLE001 - the file is out; the line is an extra
            self.runtime.log(f"audit file note failed: {type(exc).__name__}")
        set_failure(None)
        return True

    def process_snapshot(self):
        """The turn's process snapshot (core/trace.py; ``deliver``'s snapshot is the workdir's, for the diff):
        the answer card's 输出 line, its relay's too (app/butler/butler_relay.py). None without a trace."""
        trace = getattr(self.job, "tool_trace", None)
        try:
            return trace.snapshot() if trace is not None else None
        except Exception as exc:  # the line goes without its figures
            logging.getLogger(__name__).warning("answer process snapshot failed: %s", type(exc).__name__)
            return None

    def answer_tail(self):
        """(elements, whether they show 产物, the upload's status they show) under an answer sent on its own
        (app/turns/saved_send.py tail_parts): its 产物 as the upload stands now and the 输入/输出 box. Never raises: without
        them the answer goes as before."""
        job, ctx = self.job, self.ctx
        try:
            record = find_job_record(ctx.state_dir, job.message_id) or {}
            snapshot = self.process_snapshot()
            return saved_send.tail_parts(ctx.state_dir, record, ctx.topic_id, self.artifacts.voice, job,
                                         self.cards.harness, snapshot, ctx)
        except Exception as exc:  # noqa: BLE001 - the answer goes all the same
            self.runtime.log(f"answer card tail unavailable: {type(exc).__name__}: {exc}")
            return [], False, None

    def topic_controls(self):
        """换配置 and 回退 at the bottom of a quick answer's card (追问只发答案卡, docs/cards.md): its task card never went
        out (core/jobs.py quick_held), and they are the turn's (回退 takes only the topic's latest turn). [] when the
        topic has none; never raises: the answer goes without them."""
        try:
            panel = topic_controls(self.cards.harness, self.ctx, self.job.job_id)
        except Exception as exc:  # noqa: BLE001 - the answer goes all the same
            self.runtime.log(f"answer card controls unavailable: {type(exc).__name__}")
            return []
        return [panel] if panel else []

    def headed(self, row) -> bool:
        """Whether this turn's answer card in its thread leads with its status line and its task card keeps no 结论
        (``row.answer_head``, D3): only in the owner's private chats and the personal groups (app/turns/saved_send.py
        owner_headed). Another group's topic is in the same row of the table, its cards as before; so is any turn when
        the private chat cannot be told."""
        return saved_send.owner_headed(row, self.runtime, self.job.chat_id)

    def answer_head(self):
        """What leads this turn's answer card in its thread, the topic's row (app/turns/saved_send.py status_head); None when it
        cannot be told."""
        try:
            return saved_send.status_head(self.ctx.state_dir, self.ctx.topic_id, self.turn.status)
        except Exception as exc:  # noqa: BLE001 - the answer goes without it
            self.runtime.log(f"answer card status line unavailable: {type(exc).__name__}")
            return None

    def ask_block(self, doing="answer"):
        """The "你问" block of this turn (cards/answer_card.py ask_block), the speaker saying ``doing`` (``says``); None
        when it cannot be told."""
        try:
            # The butler's own turn: the owner's message in the chat (answer_cards.ask_url).
            return answer_cards.asked(self.ctx.state_dir, self.job, profile=self.ctx.profile, log=self.runtime.log,
                                      doing=doing)
        except Exception as exc:  # noqa: BLE001 - the answer goes without it
            self.runtime.log(f"answer card 你问 unavailable: {type(exc).__name__}")
            return None
