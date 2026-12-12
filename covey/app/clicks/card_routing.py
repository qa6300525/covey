"""Routing what Feishu sends the Bridge: a message (handle_event: pairing, access, the duplicate check, then the
enabled extensions', butler and topic routes), a bot menu click (handle_menu_event) and a card click (handle_card_action_event:
access, the enabled extensions' claims, the EARLY and PANELS controller tables, the topic and job routes, then the job's task runner or its Harness's
app). CardRouting is a part of app/unified.py's UnifiedBridgeApp, whose controllers and apps it reads."""
from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
from operator import attrgetter
import time
from typing import Any

from covey.app import runner_ipc
from covey.app.channels.plain_presenter import (
    PlainPresenter,
    enrich_plain_event_text,
    external_source_heading,
    is_isolated_external,
    private_owner_chat,
    render_question_prompt,
)
from covey.app.channels.text_router import AGENT_SIGNATURE
from covey.app.clicks.agent_command import SLASH_STOPS, USAGE as AGENT_USAGE, first_text
from covey.app.panels import strangers
from covey.app.butler import butler_tracks, relay_stops
from covey.app.project import dispatch_cards
from covey.app.questions.question_dedup import polarity
from covey.app.turns.recovery_cards import render_recovery_text
from covey.app.binding import JOB_STARTING, STALE_CARD, stale_job_card
from covey.app.card_actions import action_value, card_object, click_kind, moved_card_text, tell_stale, ACTIONS
from covey.cards.launch_config import SUBMIT_PREFIX
from covey.cards.steer_receipts import CHECK_KIND, INTERRUPT_KIND, WITHDRAW_KIND
from covey.core import agent_command, channel_ids, failure, inbound_ledger, job_archive, timing
from covey.core.channels import CanonicalInboundEvent
from covey.core.harness import BridgeContext
from covey.core.jobs import JOB_STOP_ACTION_KIND, harness_of
from covey.core.locks import LOCK
from covey.core.roster import RETIRED
from covey.core.state import read_json, read_object, write_durable_json
from covey.core.store import directory_store, one_scan
from covey.core.topics import find_topic_by_number, has_topic_message, message_topic, read_topic, topic_file
from covey.feishu.events import with_parent
from covey.feishu.message_parts import collect_message_parts, text_message_texts

STOP_KINDS = (JOB_STOP_ACTION_KIND, dispatch_cards.STOP_KIND)  # The clicks that stop a task (job_route's live_route).
# The clicks job_route sends by live_route: a stop, and the 补充 form and its receipt's buttons, whose first submit once
# waited 3 s on that listing while the form looked untouched (重新排队 starts a task: the record decides).
LIVE_KINDS = STOP_KINDS + ('bridge_steer', CHECK_KIND, WITHDRAW_KIND, INTERRUPT_KIND)

# One empty marker per owner message (and bot menu click) taken in; maintenance drops those a week old.
INBOUND_DIR = 'inbound-messages'


class CardRouting:
    """UnifiedBridgeApp's routes for messages, menu clicks and card clicks."""

    @staticmethod
    def card_lane_key(event: dict[str, Any], ctx: BridgeContext) -> str:
        """The topic a click belongs to; a card outside any topic is its own lane."""
        topic = action_value(event).get("topic_id")
        chat, message = str(event.get("chat_id") or ""), str(event.get("message_id") or "")
        if not isinstance(topic, str) or not topic:
            topic = message_topic(ctx.state_dir, chat, message)
        return "topic:" + topic if topic else "card:" + chat + ":" + message

    def handle_event(self, event, ctx):
        # One timing line per message (core/timing.py): from the consumer reading it to its card.
        flow = timing.begin('message', started=timing.take_arrival(),
                            message=str(event.get('message_id') or event.get('id') or '')[-10:], chat=event.get('chat_type'))
        if flow is not None:
            # Feishu's side: from the message being sent, and from the event being made, to us.
            flow.note(feishu_ms=timing.delay_ms(event.get('create_time'), flow.wall),
                      event_ms=timing.delay_ms(event.get('timestamp'), flow.wall))
        try:
            with one_scan():  # One message reads its job and question records once (core/store.py).
                # The quoted message as parent_id before any route reads it (lark-cli and the WS intake say reply_to).
                return self._handle_event(with_parent(event), ctx)
        finally:
            timing.end(flow)

    def _handle_event(self, event, ctx):
        access = self.runtime.access
        if not self.runtime.owner_open_id and self.pairing_file:
            if event.get('chat_type') == 'group':
                access.ignore(event, 'pairing_in_group')
            else:
                self.pair_owner(event, ctx)
            return
        # Who is served is decided there (app/access.py); a member's @ may open a group the owner is in.
        admitted = access.admit(event, ctx)
        timing.mark('access')
        if admitted is None:
            timing.outcome('ignored')
            strangers.answer(self.runtime, self.messenger, self.voice, ctx, event)  # A person's direct message.
            return
        # Feishu delivers at least once: the same message again, even after a restart, is not a new task.
        message_id = str(event.get('message_id') or event.get('id') or '')
        outcome = inbound_ledger.claim_in_flight(
            ctx.state_dir, message_id, event=event if admitted.owner else None,
        )
        if outcome.reclaimed:
            self.runtime.log(f'reclaimed abandoned inbound message id={message_id[-10:]}')
        timing.mark('dedup')
        if outcome.state == inbound_ledger.CLAIM_IN_FLIGHT:
            timing.outcome('held')
            self.runtime.log(f'inbound message id={message_id} still held by live holder; deferring for retry')
            raise inbound_ledger.ClaimHeldError(f'inbound message {message_id} is held by a live holder')
        if outcome.state == inbound_ledger.CLAIM_COMPLETED:
            timing.outcome('duplicate')
            self.runtime.log(f'duplicate message id={message_id} skipped')
            if admitted.owner and inbound_ledger.lost_before(ctx.state_dir, message_id):
                self.tell_lost(ctx, event, message_id)
            return
        try:
            result = self._route_claimed_event(event, ctx, admitted, access, message_id)
        except Exception:
            if message_id and inbound_ledger.release_if_uncommitted(ctx.state_dir, message_id):
                self.runtime.log(f'released uncommitted inbound claim id={message_id[-10:]}')
            raise
        if message_id:
            inbound_ledger.finish_claim(ctx.state_dir, message_id)
        return result

    def _route_claimed_event(self, event, ctx, admitted, access, message_id):
        if admitted.owner and channel_ids.parse_channel(message_id) == channel_ids.FEISHU:
            raw = str(event.get('content') or '')
            words = '\n'.join(collect_message_parts(raw)[0] or text_message_texts(raw, plain=True)).rstrip()
            if words.rsplit('\n', 1)[-1].strip() == AGENT_SIGNATURE and agent_command.request_of(first_text(event)) is None:
                # A reply a channel plugin sent as the owner (feishu-personal answering his /agent, or saying it had
                # nothing to stop) ends with this footer on a line of its own (text_router.py format_agent_reply), and
                # Feishu hands it to this bot as one of his messages. It is Covey's own answer, not his word: routed, it
                # would start the butler again. His words that paste such a reply and go on, quote it, or start with
                # /agent are his.
                self.runtime.log(f'dropped the echo of a channel plugin reply id={message_id[-10:]}')
                inbound_ledger.note(ctx.state_dir, message_id, 'ignored', reason='plugin_echo')
                return
        chat_id = str(event.get('chat_id') or '')
        thread_id = str(event.get('thread_id') or '')
        if admitted.owner and (not admitted.group or access.agent_chat(chat_id, True)) and not thread_id:
            self.menu.owner_said(chat_id)  # The menu's cards there are no longer the newest.
        if admitted.owner and admitted.group:
            # A group sends no read receipts: the owner's message there reads its board (app/panels/group_boards.py).
            self.group_boards.owner_active(ctx, chat_id)
        bot_mentioned = False
        if admitted.group:
            before_strip = str(event.get('content') or '')
            event = access.strip(event)  # The prompt sees the text without the bot's @.
            bot_mentioned = str(event.get('content') or '') != before_strip
            if not admitted.owner:
                event = access.member_text(event)
            else:
                # The owner's @ opens a group no one opened yet to its members (app/access.py owner_message); there are
                # no text commands (the bot menu).
                access.owner_message(ctx, chat_id, self.runtime.owner_open_id)
        if admitted.group and not str(event.get('content') or '').strip():
            timing.outcome('ignored')
            access.ignore(event, 'empty')  # Only the bot's @ (an owner's may have opened the group).
            return
        personal_group = admitted.group and access.agent_chat(chat_id, True)
        if self.menu.handle_slash(ctx, event, admitted, personal_group=personal_group):
            inbound_ledger.note(ctx.state_dir, message_id, 'command')
            return
        if self.project_slash.handle_event(ctx, event, admitted, personal_group=personal_group, menu=self.menu):
            return
        if self.usage_report.handle_event(ctx, event, admitted, personal_group=personal_group):
            inbound_ledger.note(ctx.state_dir, message_id, 'command')
            return
        if any(feature.handle_event(ctx, event, admitted.owner) for feature in self.extension_features
               if hasattr(feature, 'handle_event')):
            inbound_ledger.note(ctx.state_dir, message_id, 'extension')
            return
        if any(feature.takes_agent_command(ctx, event, admitted.owner, bot_mentioned=bot_mentioned)
               for feature in self.extension_features if hasattr(feature, 'takes_agent_command')):
            inbound_ledger.note(ctx.state_dir, message_id, 'extension')
            return
        if self._feishu_yields(ctx, event, admitted.owner, bot_mentioned=bot_mentioned):
            inbound_ledger.note(ctx.state_dir, message_id, 'yielded')
            return
        agent = getattr(self, 'agent_command', None)
        if agent is not None:
            # 直答话题 (app/clicks/agent_command.py): /agent opens one past the butler; its thread's stop and /agent.
            event = agent.take(ctx, event)
            if event is None:
                return
        if self.butler.handle_event(ctx, event, admitted.owner):
            return
        # Every other text is a task, a supplement or a group message.
        routed = self.topics.route_or_refuse(ctx, event)
        timing.mark('route')
        if routed is None:
            timing.outcome('refused')
            inbound_ledger.note(ctx.state_dir, message_id, 'refused', reason='所在话题已冻结或它的 Harness 已下线，回复在话题里')
            return
        app, target = routed
        return app.handle_event(event, target)

    def _feishu_yields(self, ctx, event: dict[str, Any], is_owner: bool, bot_mentioned: bool = False) -> str:
        """The connected channel plugin the official bot leaves this message to, or ''. Only a text or post message Feishu
        itself delivered (``om_…``; the web page's words ``web-…`` and other ids of the Bridge's own reach no plugin; a
        post only to a plugin that reads one's command as this bot does, ``reads_rich_text``: feishu-personal up to 1.2
        reads a post as "[富文本] …", never a command) that the plugin's rule takes
        (``SubprocessChannelAdapter.takes_over``: the owner's ``/agent`` or a slash stop, the text the plugin also
        receives and acts on). Its private chat, a reply quoting one of its cards and any other word stay with it, and
        so does a slash stop that has something of its own to stop (below)."""
        channels = getattr(self, 'channels', None)
        if channels is None:
            return ''
        mid = str(event['message_id']) if event.get('message_id') else str(event.get('id') or '')
        message_type = str(event.get('message_type') or '')
        if channel_ids.parse_channel(mid) != channel_ids.FEISHU or message_type not in ('', 'text', 'post'):
            return ''
        chat = str(event.get('chat_id') or '')
        thread = str(event.get('thread_id') or '')
        canonical = CanonicalInboundEvent(
            channel='feishu',
            account_id='',
            event_id=str(event.get('event_id') or mid),
            message_id=mid,
            chat_id=chat,
            actor_id=str(event.get('sender_id') or ''),
            text=first_text(event),
            chat_type='group' if str(event.get('chat_type') or 'p2p') == 'group' else 'p2p',
            is_owner=is_owner,
            thread_id=thread,
            bot_mentioned=bot_mentioned,
        )
        winner = channels.yields('feishu', canonical)
        if not winner:
            return ''
        if message_type == 'post' and not getattr(channels.get(winner), 'reads_rich_text', lambda: False)():
            return ''
        if canonical.text.strip().lower() in SLASH_STOPS and (
                any(message_topic(ctx.state_dir, chat, str(event.get(key) or '')) for key in ('root_id', 'parent_id'))
                or (not thread and self.runtime.jobs.family_live(chat))):
            # It replies in or quotes one of the official bot's topics, or a butler task of its own runs in this chat:
            # only the official bot can stop those (the plugin's copy finds nothing of them and says so). /agent
            # always goes, so no request runs twice.
            return ''
        self.runtime.log(f'feishu yielded message id={mid[-10:]} to channel={winner}')
        return winner

    def _send_plain_reply(self, event: CanonicalInboundEvent, text: str, tag: str) -> None:
        channels = getattr(self, 'channels', None)
        if channels is None or not text:
            return
        adapter = channels.get(event.channel)
        if adapter is None:
            return
        presenter = getattr(self, 'plain_presenter', None) or PlainPresenter()
        ref_id = event.event_id or event.message_id or str(int(time.time() * 1000))
        try:
            presenter.deliver_text(adapter, event.reply_target, delivery_key=f'{tag}:{ref_id}', text=text, kind='note')
        except Exception as exc:  # noqa: BLE001 - best-effort plain text feedback
            self.runtime.log(f'plain reply failed channel={event.channel} tag={tag}: {type(exc).__name__}')

    def _channel_ctx(self, base_ctx: BridgeContext, event: CanonicalInboundEvent) -> BridgeContext:
        return dataclasses.replace(
            base_ctx,
            channel=event.channel,
            account_id=event.account_id,
            options={**base_ctx.options, 'reply_chat_id': event.chat_id, 'reply_peer_id': event.raw_peer_id},
        )

    def _resolve_topic_target(self, ctx: BridgeContext, topic_label_str: str):
        meta = find_topic_by_number(ctx.state_dir, topic_label_str)
        if not meta:
            return None
        found = self.topics.target(ctx.state_dir, str(meta['topic_id']), str(meta.get('chat_id') or ''))
        if found is None:
            return None
        app, target_ctx, _ = found
        return app, target_ctx, meta

    def handle_channel_event(self, event: CanonicalInboundEvent, ctx: BridgeContext):
        """Canonical inbound entry point for external plain-text channels bridged via ``SubprocessChannelAdapter``.
        A plugin delivers at least once (again after it reconnects, or after either side restarts): the message is
        claimed in ``inbound-messages/`` by its id (``m_<channel>__…``, also the key of the turn it becomes) the way
        ``_handle_event`` claims a Feishu one, so a delivery after a restart is a duplicate, and one whose handling
        raised before anything was committed goes through when the plugin sends it again."""
        channels = getattr(self, 'channels', None)
        if channels is None or channels.yields(event.channel, event):
            return None
        message_id = event.message_id
        outcome = inbound_ledger.claim_in_flight(ctx.state_dir, message_id)
        if outcome.reclaimed:
            self.runtime.log(f'reclaimed abandoned channel message channel={event.channel} id={message_id[-10:]}')
        if not outcome.claimed:
            self.runtime.log(f'channel message channel={event.channel} id={message_id[-10:]} {outcome.state}: skipped')
            return None
        try:
            result = self._route_channel_event(event, ctx, channels)
        except Exception:
            if inbound_ledger.release_if_uncommitted(ctx.state_dir, message_id):
                self.runtime.log(f'released uncommitted channel claim channel={event.channel} id={message_id[-10:]}')
            raise
        inbound_ledger.finish_claim(ctx.state_dir, message_id)
        return result

    def _route_channel_event(self, event: CanonicalInboundEvent, ctx: BridgeContext, channels):
        router = getattr(self, 'text_router', None)
        if router is None:
            return None
        if not event.is_owner:
            if not is_isolated_external(self.runtime, event, ctx) and router.allow_non_owner_notice(event.channel, event.actor_id):
                self._send_plain_reply(event, '这个机器人只为绑定它的人服务。', 'non-owner')
            return router.route(event)

        missed = [] if is_isolated_external(self.runtime, event, ctx) else channels.drain_offline_summaries(event.channel, event.chat_id)
        if missed:
            self._send_plain_reply(
                event,
                '之前超出回复窗口未送达的摘要：\n' + '\n'.join(f'- {item}' for item in missed),
                'offline-catchup',
            )

        agent_cmd = getattr(self, 'agent_command', None)
        if agent_cmd is not None and event.channel:
            plugin_cfg = agent_cmd.channel_plugin_settings(ctx.state_dir, event.channel)
            if plugin_cfg is not None:
                router.set_channel_config(event.channel, agent_prefix=plugin_cfg[0], default_model=plugin_cfg[1])

        decision = router.route(event)
        action = decision.action
        if action == 'ignored':
            return decision
        if action in ('late_answer', 'answer_clarify'):
            self._send_plain_reply(event, decision.reply_text, action)
            return decision
        if action == 'stop':
            self._handle_plain_stop(ctx, event, decision)
            return decision
        if action in ('approve_high_risk', 'answer_question', 'answer_free_text'):
            self._handle_plain_answer(ctx, event, decision)
            return decision
        if action == 'reject_high_risk':
            self._handle_plain_reject(ctx, event, decision)
            return decision
        if action == 'retry':
            self._handle_plain_retry(ctx, event, decision)
            return decision
        if action == 'show_reason':
            self._handle_plain_show_reason(ctx, event, decision)
            return decision
        if action == 'stop_retry':
            self._handle_plain_stop_retry(ctx, event, decision)
            return decision
        if action in ('owner_send_confirm', 'owner_send_cancel'):
            self._handle_plain_owner_send(ctx, event, decision)
            return decision
        if action == 'topic_message':
            self._handle_plain_topic_message(ctx, event, decision)
            return decision
        if action == 'agent_command':
            has_extra = bool(event.quoted_text.strip() or event.attachments or event.unsupported_media)
            if not decision.text and not has_extra:
                prefix = decision.agent_prefix or '/agent'
                usage = AGENT_USAGE.replace('/agent', prefix) if prefix != '/agent' else AGENT_USAGE
                if not is_isolated_external(self.runtime, event, ctx):
                    self._send_plain_reply(event, usage, 'agent-usage')
                else:
                    owner_chat = private_owner_chat(self.runtime)
                    if owner_chat:
                        self.messenger.reply(
                            dataclasses.replace(ctx, reply_to_message_id=''),
                            owner_chat,
                            usage,
                            self.voice.key('agent-usage', event.message_id),
                            voice=self.voice,
                        )
            elif getattr(self, 'agent_command', None) is not None:
                self.agent_command.open_channel(
                    ctx,
                    event,
                    decision.text,
                    default_model=decision.default_model,
                    prefix=decision.agent_prefix or '/agent',
                )
            return decision
        self._handle_plain_butler(ctx, event, decision)
        return decision

    def _handle_plain_stop(self, ctx: BridgeContext, event: CanonicalInboundEvent, decision) -> None:
        from covey.app.project.project_clicks import stop_tasks
        from covey.app.turns import saved_send

        stopped = 0
        stopped_targets: list[tuple[Any, Any]] = []
        isolated = is_isolated_external(self.runtime, event, ctx)
        if decision.topic_label:
            resolved = self._resolve_topic_target(ctx, decision.topic_label)
            if resolved is None:
                if not isolated:
                    self._send_plain_reply(event, f'找不到话题 {decision.topic_label}。', 'stop-missing')
                return
            app, target_ctx, meta = resolved
            isolated = isolated or is_isolated_external(self.runtime, meta, target_ctx)
            open_jobs = list(self.runtime.jobs.open_in_topic(str(meta['topic_id']), str(meta.get('chat_id') or '')))
            stopped = stop_tasks(
                app.controls, target_ctx, [str(meta['topic_id'])], str(meta.get('chat_id') or ''),
                f'plain-stop-{event.message_id}', by='word',
            )
            if stopped:
                stopped_targets.extend((target_ctx, j) for j in open_jobs)
        else:
            targets: dict[tuple[str, str], list[Any]] = {}
            with self.runtime.jobs.lock:
                for job in self.runtime.jobs.by_id.values():
                    if job.chat_id == event.chat_id or getattr(job, 'reply_chat_id', '') == event.chat_id:
                        targets.setdefault((job.topic_id, job.chat_id), []).append(job)
            for (topic_id, chat_id), open_jobs in targets.items():
                found = self.topics.target(ctx.state_dir, topic_id, chat_id)
                if found is not None:
                    app, target_ctx, _ = found
                else:
                    app = self.apps.get(harness_of(open_jobs[0], self.topics.default))
                    target_ctx = dataclasses.replace(app.harness.context, topic_id=topic_id) if app is not None else None
                if app is not None and target_ctx is not None:
                    isolated = isolated or is_isolated_external(self.runtime, {'topic_id': topic_id, 'chat_id': chat_id}, target_ctx)
                    count = stop_tasks(
                        app.controls, target_ctx, [topic_id], chat_id,
                        f'plain-stop-{event.message_id}', by='word',
                    )
                    stopped += count
                    if count:
                        stopped_targets.extend((target_ctx, j) for j in open_jobs)
        for target_ctx, job in stopped_targets:
            saved_send.settle_plain_reaction(self.runtime, target_ctx, job, status='cancelled')
        reply_text = f'已停下 {stopped} 个任务。' if stopped else '当前没有在做的事。'
        if isolated:
            owner_chat = private_owner_chat(self.runtime)
            if owner_chat and stopped:
                heading = external_source_heading(
                    ctx.state_dir,
                    stopped_targets[0][0].topic_id if stopped_targets else '',
                    {'chat_type': event.chat_type, 'chat_title': event.chat_title, 'channel': event.channel},
                )
                self.messenger.reply(
                    dataclasses.replace(ctx, reply_to_message_id=''),
                    owner_chat,
                    f'【{heading}】\n{reply_text}',
                    self.voice.key('plain-stop', event.message_id),
                    voice=self.voice,
                )
            return
        self._send_plain_reply(event, reply_text, 'plain-stop')

    def _resolve_question_target(self, ctx: BridgeContext, topic_id: str, chat_scope: str):
        found = self.topics.target(ctx.state_dir, topic_id, chat_scope)
        if found is not None:
            return found[0], found[1]
        from covey.core import butler as butler_core

        if butler_core.is_butler_topic(topic_id, chat_scope):
            app = self.apps.get(self.topics.default)
            if app is not None:
                return app, dataclasses.replace(app.harness.context, topic_id=topic_id)
        return None

    def _handle_plain_answer(self, ctx: BridgeContext, event: CanonicalInboundEvent, decision) -> None:
        router = self.text_router
        prompt = router.pending_for(event.channel, event.chat_id)
        topic_id = decision.topic_id or (prompt.topic_id if prompt else '')
        chat_scope = (prompt.chat_scope_id if prompt and prompt.chat_scope_id else event.chat_id)
        next_prompt, final_fields = router.advance_pending_question(
            event.channel, event.chat_id, decision.question_token, decision.answer_fields,
        )
        if next_prompt is not None:
            next_text = render_question_prompt(
                next_prompt.question,
                index=next_prompt.question_index + 1,
                total=next_prompt.total_questions,
                topic_label=next_prompt.topic_label,
                approval_code=next_prompt.approval_code,
            )
            self._send_plain_reply(event, next_text, f'ask-{next_prompt.question_token}-q{next_prompt.question_index}')
            return
        found = self._resolve_question_target(ctx, topic_id, chat_scope)
        if found is None:
            self._send_plain_reply(event, '这道题所属的话题找不到了，未能提交回答。', 'answer-missing')
            return
        app, target_ctx = found
        target_ctx = self._channel_ctx(target_ctx, event)
        try:
            app.questions.submit_answer(
                target_ctx,
                chat_scope,
                decision.question_token,
                final_fields,
                event.message_id,
                by=decision.answer_by,
                owner_action_token=decision.owner_action_token,
            )
        except Exception as exc:  # noqa: BLE001 - report validation/state failure directly to owner
            self._send_plain_reply(event, f'回答未提交：{exc}', 'answer-error')
            return
        self._send_plain_reply(event, '已收到你的回答，继续处理。', 'answer-ok')

    def _handle_plain_reject(self, ctx: BridgeContext, event: CanonicalInboundEvent, decision) -> None:
        router = self.text_router
        prompt = router.pending_for(event.channel, event.chat_id)
        topic_id = decision.topic_id or (prompt.topic_id if prompt else '')
        chat_scope = (prompt.chat_scope_id if prompt and prompt.chat_scope_id else event.chat_id)
        q_idx = prompt.question_index if prompt else 0
        router.mark_question_closed(event.channel, event.chat_id, decision.question_token)
        found = self._resolve_question_target(ctx, topic_id, chat_scope)
        if found is None:
            self._send_plain_reply(event, '已拒绝该高危操作。', 'reject-ok')
            return
        app, target_ctx = found
        target_ctx = self._channel_ctx(target_ctx, event)
        q_record = read_object(ctx.state_dir / 'questions' / f'{decision.question_token}.json')
        questions = q_record.get('questions') if isinstance(q_record, dict) else None
        no_idx = None
        if isinstance(questions, list) and 0 <= q_idx < len(questions):
            options = questions[q_idx].get('options') or ()
            for opt_i, opt in enumerate(options):
                if isinstance(opt, dict) and (opt.get('grants_approval') is False or polarity(str(opt.get('label') or '')) == 'no'):
                    no_idx = opt_i
                    break
        try:
            if no_idx is not None:
                fields = {f'option_{q_idx}': str(no_idx)}
                if isinstance(questions, list):
                    for other_i in range(len(questions)):
                        if other_i != q_idx:
                            fields[f'skip_{other_i}'] = True
                app.questions.submit_answer(
                    target_ctx,
                    chat_scope,
                    decision.question_token,
                    fields,
                    event.message_id,
                    by=decision.answer_by,
                )
            else:
                app.questions.submit_question_feedback(
                    target_ctx,
                    chat_scope,
                    decision.question_token,
                    f'用户拒绝了高危操作：{decision.text}',
                    event.message_id,
                    by=decision.answer_by,
                )
        except Exception as exc:  # noqa: BLE001 - report refusal failure cleanly
            self._send_plain_reply(event, f'拒绝操作记录失败：{exc}', 'reject-error')
            return
        self._send_plain_reply(event, '已拒绝该高危操作，未批准。', 'reject-ok')

    def _handle_plain_retry(self, ctx: BridgeContext, event: CanonicalInboundEvent, decision) -> None:
        resolved = self._resolve_topic_target(ctx, decision.topic_label)
        if resolved is None:
            self._send_plain_reply(event, f'找不到话题 {decision.topic_label}。', 'retry-missing')
            return
        app, target_ctx, meta = resolved
        target_ctx = self._channel_ctx(target_ctx, event)
        msg = app.controls.retry_topic(target_ctx, str(meta.get('chat_id') or ''), event.message_id, operator_id=event.actor_id)
        self._send_plain_reply(event, msg, 'retry-result')

    def _handle_plain_show_reason(self, ctx: BridgeContext, event: CanonicalInboundEvent, decision) -> None:
        resolved = self._resolve_topic_target(ctx, decision.topic_label)
        if resolved is None:
            self._send_plain_reply(event, f'找不到话题 {decision.topic_label}。', 'reason-missing')
            return
        app, target_ctx, meta = resolved
        topic_chat = str(meta.get('chat_id') or '')
        records = app.harness.topic_records(target_ctx, topic_chat)
        failed = next((r for r in records if r.get('status') in {'failed', 'interrupted', 'cancelled'}), None)
        if failed is None:
            self._send_plain_reply(event, f'{decision.topic_label} 当前没有失败或中断的任务。', 'reason-none')
            return
        target_ctx = self._channel_ctx(target_ctx, event)
        msg, started = app.submission.follow_up_job(
            target_ctx, topic_chat, event.message_id, int(failed['job_id']), failure.DIAGNOSE,
        )
        if started is not None:
            self._send_plain_reply(event, f'已开始分析 {decision.topic_label} 失败原因（任务 #{started}）。', 'reason-started')
        else:
            summary = render_recovery_text(failed, state_dir=ctx.state_dir)
            self._send_plain_reply(event, msg or summary, 'reason-summary')

    def _handle_plain_stop_retry(self, ctx: BridgeContext, event: CanonicalInboundEvent, decision) -> None:
        raw_id = str(decision.job_id or '').strip().lstrip('#')
        if not raw_id.isdigit():
            self._send_plain_reply(event, f'任务编号“{raw_id}”不是有效数字。', 'stop-retry-invalid')
            return
        job_id = int(raw_id)
        record = next((r for _, r in directory_store(ctx.state_dir / 'jobs').lookup(job_id=job_id)), None)
        if not record:
            self._send_plain_reply(event, f'找不到任务 #{job_id}。', 'stop-retry-missing')
            return
        found = self.topics.target(ctx.state_dir, str(record.get('topic_id') or ''), str(record.get('chat_id') or ''))
        if found is None:
            self._send_plain_reply(event, f'任务 #{job_id} 所属话题不可用。', 'stop-retry-unavailable')
            return
        app, target_ctx, _ = found
        msg = app.controls.stop_auto_retry(target_ctx, str(record.get('chat_id') or ''), job_id, operator_id=event.actor_id)
        self._send_plain_reply(event, msg, 'stop-retry-result')

    def _handle_plain_owner_send(self, ctx: BridgeContext, event: CanonicalInboundEvent, decision) -> None:
        action = 'send' if decision.action == 'owner_send_confirm' else 'drop'
        _ok, msg = self.proxy.owner_send.channel_act(
            ctx,
            decision.draft_id,
            action,
            event,
            owner_action_token=decision.owner_action_token,
            text_router=self.text_router,
        )
        self._send_plain_reply(event, msg, decision.action)

    def _enrich_plain_text(self, state_dir, event: CanonicalInboundEvent, base_text: str, include_quote: bool) -> str:
        """Merge non-topic quoted text, staged attachments, and unsupported-media notes into inbound text."""
        return enrich_plain_event_text(
            state_dir, event, base_text, include_quote=include_quote, log=self.runtime.log,
        )

    def _handle_plain_topic_message(self, ctx: BridgeContext, event: CanonicalInboundEvent, decision) -> None:
        resolved = self._resolve_topic_target(ctx, decision.topic_label)
        if resolved is None:
            self._send_plain_reply(event, f'找不到话题 {decision.topic_label}。', 'topic-missing')
            return
        app, target_ctx, meta = resolved
        topic_chat = str(meta.get('chat_id') or event.chat_id)
        target_ctx = self._channel_ctx(target_ctx, event)
        enriched = self._enrich_plain_text(ctx.state_dir, event, decision.text, include_quote=False)
        synthetic = {
            'chat_id': topic_chat,
            'sender_id': event.actor_id,
            'message_id': event.message_id,
            'event_id': event.event_id,
            'chat_type': event.chat_type,
            'message_type': 'text',
            'content': json.dumps({'text': enriched}, ensure_ascii=False),
        }
        app.handle_event(synthetic, target_ctx, fetch_message_details=False, routed=True)

    def _handle_plain_butler(self, ctx: BridgeContext, event: CanonicalInboundEvent, decision) -> None:
        ch_ctx = self._channel_ctx(ctx, event)
        logical_chat = event.chat_id
        if event.space_mode == 'shared':
            shared_space = self.runtime.access.owner_space()
            if shared_space:
                logical_chat = shared_space
        enriched = self._enrich_plain_text(ctx.state_dir, event, decision.text, include_quote=True)
        synthetic = {
            'chat_id': logical_chat,
            'sender_id': event.actor_id,
            'message_id': event.message_id,
            'event_id': event.event_id,
            'chat_type': event.chat_type,
            'message_type': 'text',
            'content': json.dumps({'text': enriched}, ensure_ascii=False),
        }
        if self.butler.handle_event(ch_ctx, synthetic, True):
            return
        routed = self.topics.route_or_refuse(ch_ctx, synthetic)
        if routed is None:
            return
        app, target = routed
        app.handle_event(synthetic, self._channel_ctx(target, event), fetch_message_details=False, routed=True)

    def tell_lost(self, ctx, event, message_id):
        """The owner's message was taken in once and never handled (the Bridge stopped between: its duplicate now comes
        from the event spool's replay): said once in its thread, so he sends it again. No lock held; the reply is keyed."""
        inbound_ledger.note(ctx.state_dir, message_id, 'lost')
        chat = str(event.get('chat_id') or '')
        self.runtime.log(f'message lost id={message_id[-10:]} told')
        self.messenger.reply(dataclasses.replace(ctx, reply_to_message_id=message_id), chat,
                             '这条消息收到后还没处理，Covey 就重启了，它没有开始。请再发一次。',
                             self.voice.key('lost-message', message_id), voice=self.voice)

    def tell_click_failed(self, event, ctx, exc):
        """A click that raised: one line under its card (the click was acknowledged already, so no toast can say it). Keyed by
        the click's event, so a replayed one does not say it twice; no lock held."""
        message = str(event.get('message_id') or '')
        if not message:
            return
        self.messenger.reply(dataclasses.replace(ctx, reply_to_message_id=message), str(event.get('chat_id') or ''),
                             f'这次点击没处理成（{type(exc).__name__}），可以再点一次。',
                             self.voice.key('click-failed', str(event.get('event_id') or message)), voice=self.voice)

    def handle_menu_event(self, event, ctx):
        """A click on the bot menu (app/panels/bot_menu.py): one ``timing`` line and one log line."""
        flow = timing.begin('menu', started=timing.take_arrival(), key=str(event.get('event_key') or '')[:40])
        outcome = 'error'
        try:
            outcome = self.menu.handle(event, ctx)
        finally:
            timing.outcome(outcome)
            timing.end(flow)
            self.runtime.log(f"bot menu key={str(event.get('event_key') or '')[:40]} "
                             f"event={str(event.get('event_id') or '')[-10:]} outcome={outcome}")

    def pair_owner(self, event, ctx):
        parts, _, _ = collect_message_parts(str(event.get('content') or ''))
        message = '\n'.join(parts).strip()
        sender = str(event.get('sender_id') or '')
        if not sender or not message.startswith('/pair '):
            return
        digest = hashlib.sha256(message[len('/pair '):].strip().encode()).hexdigest()
        with LOCK:
            if self.runtime.owner_open_id:
                return
            pair = read_json(self.pairing_file)
            identity_path = ctx.state_dir / 'bot-identity.json'
            identity = read_json(identity_path)
            if (pair.get('app_id') != identity.get('app_id') or pair.get('expires_at', 0) <= time.time()
                    or not hmac.compare_digest(pair.get('sha256', ''), digest)):
                return
            identity['owner'] = sender
            write_durable_json(identity_path, identity)
            self.runtime.owner_open_id = sender
            self.pairing_file.unlink()
        self.messenger.send_message(ctx.profile, event['chat_id'],
                                    '已认出你。直接发要做的事就行。',
                                    self.voice.key('paired', event['message_id']), voice=self.voice)

    def handle_card_action_event(self, event, ctx):
        started = time.monotonic()
        try:
            with one_scan():  # One click reads its records once; its follow-ups (after_ack) run after.
                outcome = self._handle_card_action_event(event, ctx)
        except Exception:
            outcome = 'error'
            raise
        finally:
            timing.note(outcome=outcome)
            # One line per click: tells "the click never arrived" from "it arrived and was refused".
            self.runtime.log(f"card action kind={click_kind(event)} message={str(event.get('message_id') or '')[-10:]} "
                     f"event={str(event.get('event_id') or '')[-10:]} outcome={outcome} "
                     f"elapsed_ms={(time.monotonic() - started) * 1000:.0f}")

    def _handle_card_action_event(self, event, ctx):
        # An option line stands for a select's option and carries it in its value (cards/launch_config.py
        # setting_row): its click reads as that select's callback.
        if event.get('option') is None and isinstance(action_value(event).get('option'), str):
            event['option'] = action_value(event)['option']
        operator = str(event.get('operator_id') or '')
        allowed = self.runtime.access.allows(operator, str(event.get('chat_id') or ''))
        timing.mark('access')
        if not allowed:
            return 'not_owner'
        # The owner's controls: the controller refuses anyone else on the card (owner_only).
        owner = self.runtime.access.is_owner(operator)
        # A card of a frozen front-desk topic (core/topics.py retired_topic): every button on it, 换配置 and 回退
        # too, gets the one notice and does nothing (rules 8 and 10).
        topic = message_topic(ctx.state_dir, str(event.get('chat_id') or ''), str(event.get('message_id') or ''))
        if topic and self.topics.refuse_retired(ctx, event, topic):
            return 'retired_topic'
        raw = card_object(event, 'action_value')
        for feature in self.extension_features:  # An enabled extension's cards (core/extensions.py).
            if hasattr(feature, 'claim') and (outcome := feature.claim(ctx, event, raw or {}, owner)) is not None:
                return outcome
        if (outcome := self.first_claim(self.EARLY, ctx, event, raw, owner)) is not None:
            return outcome
        if raw is None:
            return 'bad_value'
        if not str(event.get('action_name') or '').startswith(SUBMIT_PREFIX) and raw.get('kind') not in ACTIONS:
            return self.moved_card(ctx, event) or 'retired'  # Closed allowlist also retires already-sent settings/menu cards.
        if (outcome := self.first_claim(self.PANELS, ctx, event, raw, owner)) is not None:
            return outcome
        event = dict(event)
        item = None  # The card's message as Feishu returned it, when the topic aliases do not know it.
        if not has_topic_message(ctx.state_dir, event.get('chat_id', ''), event.get('message_id', '')):
            from covey.feishu.message_read import apply_message_metadata, message_item, fetch_message_detail
            detail = fetch_message_detail(event.get('message_id', ''), ctx.profile)
            item = message_item(detail, event.get('message_id', '')) if detail else None
            if not item:
                return 'unknown_message'
            apply_message_metadata(event, item)
        routed = self.topics.route_or_refuse(ctx, event)
        timing.mark('route')
        if routed is None:
            return 'retired_harness'  # Every old control there: stop, retry, fork, answer, supplement, files.
        app, target = routed
        if raw.get('topic_id') and raw['topic_id'] != target.topic_id:
            return 'other_topic'
        if raw.get('kind') in dispatch_cards.KINDS and not self.runtime.in_runner:
            # A 派发卡's 补充 and 停止 act on what the topic is doing when they are clicked, not on the job the card
            # named when it was last drawn; the task runner a forward reaches takes it as it is.
            job_id = dispatch_cards.click_job(self.runtime, target.state_dir, target.topic_id, event.get('chat_id'))
            if not job_id:
                app.messenger.reply(target, event['chat_id'], dispatch_cards.NO_JOB,
                                    app.key('dispatch-idle', event.get('event_id') or event['message_id']), voice=app.voice)
                return 'dispatch_idle'
            raw = {**raw, 'job_id': job_id}
            event['action_value'] = raw
        routed = self.job_route(app, target, event, raw)
        timing.mark('job_route')
        if routed is None:
            return 'stale_job'
        app, target = routed
        if 'harness_id' in raw or 'binding_revision' in raw:
            if (raw.get('harness_id') != target.options['harness_id']
                    or raw.get('binding_revision') != target.options['binding_revision']):
                app.messenger.reply(target, event['chat_id'], '此卡片已过期，请使用本话题最新的任务卡。',
                                    app.key('stale-route', event.get('event_id') or event['message_id']), voice=app.voice)
                return 'stale_route'
        self.count_others(target, event, raw)
        if not self.runtime.in_runner and raw.get('kind') in (dispatch_cards.STOP_KIND, JOB_STOP_ACTION_KIND):
            dispatch_cards.stop_clicked(target.topic_id, raw.get('job_id'))  # Its 派发卡 says 正在停止 at the next tick.
        if runner_ipc.forward_card_action(self.runtime, target, event, raw):
            timing.mark('forward')
            return 'forwarded'  # The job's task runner owns its card.
        app.handle_card_action_event(event, target, item=item)
        return 'handled'

    def live_route(self, app, target, event, raw):
        """A stop or a 补充 click (LIVE_KINDS) on a job registered in this process (a task runner's own job, or one the
        Bridge runs itself): its Harness is the job's own (``harness_of``, as app/turns/job_dispatch.py chooses it), so its record is not read. That read lists the whole jobs/
        directory once a minute (core/store.py LIST_SECONDS): 4.1-5.9 s on the network disk, and a task runner's first one comes
        30-60 s after its start, so a stop clicked on any task running a minute or more stopped it only then (T1130). None for any
        other click, or a job not registered here or of another topic: the record decides, as before."""
        try:
            job = self.runtime.jobs.find(int(raw.get('job_id')))
        except (TypeError, ValueError):
            return None
        name = harness_of(job) if job is not None else ''
        if not name or job.topic_id != target.topic_id or job.chat_id != event.get('chat_id'):
            return None
        owner = self.apps.get(name)
        if owner is None or owner is app:
            return app, target
        return owner, owner.submission.event_context(owner.harness.context, event)

    def moved_card(self, ctx, event):
        """A click on a card of a feature that was taken out (card_actions.py MOVED_CARDS): the one-line notice
        under the card, nothing else happens; the outcome, or None when the card is not such a one."""
        text = moved_card_text(event)
        if not text:
            return None
        message_id = str(event.get('message_id') or '')
        self.messenger.reply(dataclasses.replace(ctx, reply_to_message_id=message_id), str(event.get('chat_id') or ''), text,
                             self.voice.key('extension-missing', str(event.get('event_id') or message_id)), voice=self.voice)
        return 'extension_missing'

    def first_claim(self, table, ctx, event, raw, owner):
        """The outcome of the first controller in ``table`` (EARLY, PANELS) that claims the click; None
        when none does."""
        for name in table:
            if (outcome := attrgetter(name)(self).claim(ctx, event, raw, owner)) is not None:
                return outcome
        return None

    def count_others(self, target, event, raw):
        """A stop button on a task of the butler's, or on a 派发卡: how many other tracks of the butler are still going
        goes into the click as ``others`` (app/butler/butler_tracks.py ``stop_others``, the stop word's count), for the Bridge's
        reply (app/clicks/task_controls.py) or, forwarded, the task runner's, which does not see the other tasks. Any other click
        is left as it is."""
        dispatched = raw.get('kind') == dispatch_cards.STOP_KIND
        if self.runtime.in_runner or not (dispatched or raw.get('kind') == JOB_STOP_ACTION_KIND):
            return
        others = butler_tracks.stop_others(self.runtime, target.state_dir, str(event.get('chat_id') or ''), target.topic_id,
                                           raw.get('job_id'), dispatched=dispatched)
        if others > 0:
            event['action_value'] = {**raw, 'others': str(others)}

    def job_route(self, app, target, event, raw):
        """A task card belongs to its job's Harness, which a model switch may have replaced.

        Viewing its process or artifacts goes to that Harness; starting a job from it
        (retry) is refused. None when the click was refused."""
        job_id = raw.get('job_id')
        if not job_id or not target.topic_id:
            return app, target
        live = self.live_route(app, target, event, raw) if raw.get('kind') in LIVE_KINDS else None
        if live is not None:
            return live
        try:
            # The job's record read by its name when the records' index in memory has it (JsonDirectoryStore.lookup): not
            # the listing of jobs/ a query does once a minute, 4-6 s on the network disk, inside the click.
            jobs_store = directory_store(target.state_dir / 'jobs')
            record = next((r for _, r in jobs_store.lookup(
                topic_id=target.topic_id, chat_id=event.get('chat_id'), job_id=int(job_id))), None)
            if record is None and getattr(target, 'state_dir', None):
                topic_chat = str(read_object(topic_file(target.state_dir, target.topic_id)).get('chat_id') or '')
                if topic_chat and topic_chat != event.get('chat_id'):
                    record = next((r for _, r in jobs_store.lookup(
                        topic_id=target.topic_id, chat_id=topic_chat, job_id=int(job_id))), None)
        except (TypeError, ValueError):
            return app, target
        if record is None:  # An old card's job archived (core/job_archive.py): still refused to start one, as before.
            record = job_archive.find_by_number(target.state_dir, job_id, topic_id=target.topic_id,
                                                chat_id=event.get('chat_id'))
            if record is None and getattr(target, 'state_dir', None):
                topic_chat = str(read_object(topic_file(target.state_dir, target.topic_id)).get('chat_id') or '')
                if topic_chat and topic_chat != event.get('chat_id'):
                    record = job_archive.find_by_number(target.state_dir, job_id, topic_id=target.topic_id,
                                                        chat_id=topic_chat)
        if record is None:
            return app, target
        if record.get('backend') in RETIRED:
            # A task card of a removed Harness's job (core/roster.py RETIRED): every button on it gets 已失效 alone
            # (app/card_actions.py STALE_TEXT); nothing is started or redrawn.
            tell_stale(app.messenger, target.profile, event, app.voice)
            return None
        topic = read_topic(target)
        if raw.get('kind') in JOB_STARTING and stale_job_card(topic, record):
            # A stopped relay's 检查并继续 at the top level says so on its own card, redrawn (app/butler/relay_stops.py); a task card's
            # click gets the reply in the topic's thread.
            if not (raw.get(relay_stops.RELAY) and record.get('key')
                    and relay_stops.settle(target.state_dir, app.messenger, target.profile, record['key'], record)):
                app.messenger.reply(target, event['chat_id'], STALE_CARD,
                                    app.key('stale-job', event.get('event_id') or event['message_id']), voice=app.voice)
            return None
        owner = self.apps.get(record.get('backend'))
        if owner is None or owner is app:
            return app, target
        return owner, owner.submission.event_context(owner.harness.context, event)

