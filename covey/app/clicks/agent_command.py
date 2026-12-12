"""直答话题 at the Bridge (docs/usage.md 直答话题, core/agent_command.py): ``/agent <要做的事>`` at a chat's top level opens a
topic of its own under that message, past the butler, started at once with what a launch card would preselect (no
launch card), and marked so that every turn of it is quiet (core/placement.py ANSWER_ROLE): OnIt, then DONE or CrossMark on
the message, the answer a Markdown message in its thread, no task card.

``AgentCommand.take`` is called by app/clicks/card_routing.py for each admitted message before the butler and the topics
route it. It answers the message it takes (None) or gives back the event to route on:

- ``/agent …`` at the top level (no thread; a quoted message is read for the model but chooses no topic): a new topic,
  marked, its message handed to the topic's app as routed (``open``); ``/agent`` alone gets one line on how to use it.
- In a 直答话题's thread: ``/stop`` (``/停止``, ``/停``), or a stop word while a turn of it is queued or running, stops them as
  a task card's 停止 would (``stop``); a message that starts with ``/agent`` goes on in the topic without the command.
- Anything else, the proxy's group, and every message with COVEY_AGENT_COMMAND off: the event as it came.

Who is served was decided before (app/access.py admit): a group's member may open one where the group is open."""
from __future__ import annotations

import dataclasses
import json
import time

from covey.app.channels.plain_presenter import (
    PlainPresenter,
    enrich_plain_event_text,
    external_source_heading,
    is_isolated_external,
    private_owner_chat,
    resolve_plain_channel,
)
from covey.app.channels.text_router import DEFAULT_AGENT_PREFIX, normalize_agent_prefix, parse_model_binding
from covey.app.launch.launch_submit import home_binding
from covey.core import agent_command, inbound_ledger, plugin_manifest, plugin_store, timing, web_sync
from covey.core.channels import is_isolated_external_session
from covey.core.locks import LOCK
from covey.core.state import read_for_write, write_json
from covey.core.topics import (mark_home, message_topic, read_topic, set_answer_only, start_marks, topic_file,
                               topic_title)
from covey.core.track_route import STOP_MAX, STOP_WORDS, squash
from covey.feishu.message_parts import collect_message_parts, text_message_texts

USAGE = ("在 /agent 后面写上要做的事，例如：/agent 总结一下这个仓库最近一周的改动。"
         "我会单开一个话题去做，不发过程卡片，做完只在你这条消息下面回复答案。")
STOPPED = "已停下这个话题里的 {n} 个任务（在跑的命令可能要过一会儿才停）。"
NOTHING = "这个话题现在没有在做的事。"
SLASH_STOPS = frozenset({"/stop", "/停止", "/停"})
MESSAGE_TYPES = frozenset({"", "text", "post"})
ROUTING_ONLY = ("root_id", "parent_id", "reply_to")  # What a /agent message's new topic is not chosen by.


def first_text(event) -> str:
    """The first text of ``event``'s message as slash commands read it (app/panels/bot_menu.py slash_key), '' for none or a
    message that is not text or a post."""
    if str(event.get("message_type") or "") not in MESSAGE_TYPES:
        return ""
    raw = str(event.get("content") or "")
    parts, _, _ = collect_message_parts(raw)
    if not parts:
        parts = text_message_texts(raw, plain=True)
    return parts[0] if parts else ""


def is_stop(text) -> bool:
    """``/stop`` and its Chinese forms, or a whole sentence that is a stop word (core/track_route.py STOP_WORDS)."""
    text = str(text or "").strip()
    sentence = squash(text)
    return text.lower() in SLASH_STOPS or (sentence in STOP_WORDS and len(sentence) <= STOP_MAX)


class AgentCommand:
    """``/agent`` and the messages in a 直答话题's thread, before the butler and the topics route them."""

    def __init__(self, runtime, topics, messenger, voice):
        self.runtime, self.topics, self.messenger, self.voice = runtime, topics, messenger, voice

    def take(self, ctx, event):
        """None when ``event`` (an admitted message, its bot @ stripped) was answered here, else the event to route on."""
        chat = str(event.get("chat_id") or "")
        if not chat or self.runtime.access.proxy_chat(chat):
            return event
        if str(event.get("thread_id") or ""):
            return self.in_thread(ctx, event, chat)
        if not agent_command.enabled():
            return event
        text = first_text(event)
        request = agent_command.request_of(text)
        if request is None:
            return event
        message = str(event.get("message_id") or event.get("id") or "")
        stripped = {**event, "content": agent_command.without_command(str(event.get("content") or ""))}
        _, images, files = collect_message_parts(str(stripped.get("content") or ""))
        if not request and not images and not files:
            inbound_ledger.note(ctx.state_dir, message, "command")
            timing.outcome("agent:usage")
            self.messenger.reply(dataclasses.replace(ctx, reply_to_message_id=message), chat, USAGE,
                                 self.voice.key("agent-usage", message), voice=self.voice)
            return None
        self.open(ctx, stripped, chat, message)
        return None

    def open(self, ctx, event, chat, message) -> None:
        """A new topic under ``message`` (its quoted message, if any, is read for the model as ever but does not choose the
        topic), marked a 直答话题 before its job is submitted, the message handed to its app as routed: the submission starts
        it at once (app/submission.py) and every turn of it is quiet (core/placement.py)."""
        routing = {name: value for name, value in event.items() if name not in ROUTING_ONLY}
        routed = self.topics.route_or_refuse(ctx, routing)
        if routed is None:
            return  # Its notice was sent; the ledger says refused.
        app, target = routed
        try:
            fresh = str(read_topic(target).get("root_id") or "") == message
        except (OSError, ValueError):
            fresh = False
        if fresh:
            set_answer_only(target.state_dir, target.topic_id)
        timing.outcome("agent")
        self.runtime.log(f"agent topic={target.topic_id[-8:]} message={message[-10:]} marked={fresh}")
        app.handle_event(event, target, routed=True)

    def channel_plugin_settings(self, state_dir, channel_id: str) -> tuple[str, object] | None:
        """Read ``(agent_prefix, default_model)`` from the enabled channel plugin's saved config, or None when absent."""
        slug = str(channel_id or "").strip()
        if not slug or not state_dir:
            return None
        try:
            from covey.core import app_manifest
            paths = app_manifest.plugin_paths_for(state_dir)
            plugins_map = plugin_store.read_registry(paths)
            if not isinstance(plugins_map, dict):
                return None
            for pid, rec in plugins_map.items():
                if not isinstance(rec, dict) or not rec.get("enabled"):
                    continue
                ver = str(rec.get("current_version") or "").strip()
                if not ver:
                    continue
                mf = plugin_manifest.load_manifest(paths.plugin_version_dir(pid, ver))
                ch = mf.contributes().get("channel")
                if not isinstance(ch, dict) or str(ch.get("id") or pid).strip() != slug:
                    continue
                cfg = plugin_store.read_config(paths, pid)
                group = cfg.get("web_channel") if isinstance(cfg.get("web_channel"), dict) else {}
                raw_prefix = cfg["agent_prefix"] if "agent_prefix" in cfg else group.get("agent_prefix", "")
                raw_model = cfg["default_model"] if "default_model" in cfg else group.get("default_model", "")
                return normalize_agent_prefix(raw_prefix), raw_model
        except Exception:  # noqa: BLE001 - best-effort plugin config lookup
            return None
        return None

    def _channel_plugin_settings(self, state_dir, channel_id: str) -> tuple[str, object]:
        found = self.channel_plugin_settings(state_dir, channel_id)
        return found if found is not None else (DEFAULT_AGENT_PREFIX, "")

    def open_channel(
        self,
        ctx,
        event,
        request_text: str,
        *,
        default_model=None,
        prefix: str = DEFAULT_AGENT_PREFIX,
    ) -> None:
        """Open a direct-answer topic for ``/agent <request>`` arriving from an external plain-text channel."""
        cfg_prefix, cfg_model = self._channel_plugin_settings(ctx.state_dir, event.channel)
        eff_prefix = normalize_agent_prefix(prefix if prefix != DEFAULT_AGENT_PREFIX else cfg_prefix)
        eff_model = default_model if default_model else cfg_model
        wanted_harness, wanted_model, wanted_effort = parse_model_binding(eff_model)
        has_model = bool(wanted_model) and (not wanted_harness or wanted_harness in self.topics.apps)

        enriched_text = enrich_plain_event_text(
            ctx.state_dir,
            event,
            request_text,
            include_quote=True,
            log=self.runtime.log,
        )
        synthetic = {
            "chat_id": event.chat_id,
            "sender_id": event.actor_id,
            "message_id": event.message_id,
            "event_id": event.event_id,
            "chat_type": event.chat_type,
            "message_type": "text",
            "content": json.dumps({"text": enriched_text}, ensure_ascii=False),
        }
        thread_id = str(getattr(event, "thread_id", "") or "").strip()
        reply_to_mid = str(getattr(event, "reply_to_message_id", "") or "").strip()
        if thread_id:
            synthetic["thread_id"] = thread_id
        # Continue the existing topic when replying inside a known topic thread; keep top-level quotes as new topics.
        thread_hit = bool(thread_id and message_topic(ctx.state_dir, event.chat_id, thread_id))
        reply_hit = bool(reply_to_mid and message_topic(ctx.state_dir, event.chat_id, reply_to_mid))
        if reply_hit:
            synthetic["parent_id"] = reply_to_mid
            synthetic["root_id"] = thread_id or reply_to_mid
        elif thread_hit:
            synthetic["root_id"] = thread_id

        channels = getattr(self.runtime, "channels", None)
        adapter = channels.get(event.channel) if channels is not None else None
        impersonates_owner = bool(getattr(getattr(adapter, "capabilities", None), "impersonates_owner", False))
        audience = str(getattr(event, "audience", "") or "").strip().lower()
        audience = audience if audience in ("self", "external") else ""
        chat_title = str(getattr(event, "chat_title", "") or "").strip()
        isolated = is_isolated_external_session(
            chat_type=event.chat_type,
            audience=audience,
            impersonates_owner=impersonates_owner,
        )
        source_raw_mid = str(event.raw_message_id or event.message_id)
        ext_session = {
            "channel": event.channel,
            "account_id": event.account_id,
            "chat_id": event.chat_id,
            "raw_peer_id": event.raw_peer_id,
            "chat_type": event.chat_type,
            "audience": audience,
            "chat_title": chat_title,
            "impersonates_owner": impersonates_owner,
            "isolated": isolated,
            "source_raw_message_id": source_raw_mid,
        }
        ext_options = {
            "reply_chat_id": event.chat_id,
            "reply_peer_id": event.raw_peer_id,
            "agent_prefix": eff_prefix,
            "raw_message_id": source_raw_mid,
            "external_audience": audience,
            "external_chat_title": chat_title,
            "external_chat_type": event.chat_type,
        }

        ch_ctx = dataclasses.replace(
            ctx,
            channel=event.channel,
            account_id=event.account_id,
            options={
                **ctx.options,
                **ext_options,
            },
        )
        routed = self.topics.route_or_refuse(ch_ctx, synthetic)
        if routed is None:
            return
        app, target = routed
        if has_model and wanted_harness and app.harness.spec.name != wanted_harness:
            app = self.topics.apps[wanted_harness]
            target = dataclasses.replace(
                target,
                options={**target.options, "harness_id": wanted_harness},
            )
        target = dataclasses.replace(
            target,
            channel=event.channel,
            account_id=event.account_id,
            options={
                **target.options,
                **ext_options,
            },
        )
        try:
            fresh = str(read_topic(target).get("root_id") or "") == event.message_id
        except (OSError, ValueError):
            fresh = False
        path = topic_file(target.state_dir, target.topic_id)
        if fresh:
            set_answer_only(target.state_dir, target.topic_id)
            if has_model:
                workspace, binding = home_binding(target)
                title = topic_title(target.state_dir, target.topic_id)
                marks = start_marks(target.state_dir, binding.workdir)
                with LOCK:
                    data = read_for_write(path)
                    if data:
                        updated = {
                            **data,
                            "agent_prefix": eff_prefix,
                            "external_session": ext_session,
                            "harness_id": app.harness.spec.name,
                            "harness_locked": True,
                            "model": wanted_model,
                            "effort": wanted_effort,
                            "model_settings_snapshot": True,
                            "workspace_name": workspace,
                            "workdir": str(binding.workdir),
                            "workspace_locked": True,
                            "binding_revision": int(data.get("binding_revision", 1)) + 1,
                        }
                        mark_home(updated, title=title, now=time.time(), **marks)
                        write_json(path, updated, ensure_ascii=False, indent=2)
                rebuilt = app.submission.event_context(app.harness.context, synthetic)
                target = dataclasses.replace(
                    rebuilt,
                    channel=event.channel,
                    account_id=event.account_id,
                    options={
                        **rebuilt.options,
                        **ext_options,
                    },
                )
            else:
                with LOCK:
                    data = read_for_write(path)
                    if data:
                        write_json(
                            path,
                            {**data, "agent_prefix": eff_prefix, "external_session": ext_session},
                            ensure_ascii=False,
                            indent=2,
                        )
        else:
            with LOCK:
                data = read_for_write(path)
                if data:
                    prev_ext = data.get("external_session") if isinstance(data.get("external_session"), dict) else {}
                    merged_ext = {
                        **prev_ext,
                        **{k: v for k, v in ext_session.items() if v != "" or k not in prev_ext},
                        "isolated": isolated or bool(prev_ext.get("isolated", False)) if audience != "self" else False,
                        "source_raw_message_id": source_raw_mid,
                    }
                    write_json(
                        path,
                        {**data, "agent_prefix": eff_prefix, "external_session": merged_ext},
                        ensure_ascii=False,
                        indent=2,
                    )
        # A 直答话题 in someone else's chat is in none of the owner's chats the page lists (app/web/web_collect.py outside_of),
        # and it has no task card: noted fetched with each turn, the page shows it, read only, while it runs, not only once the
        # owner finds its mark under the message in the page's chat area. Not noted, the turn still runs.
        try:
            if agent_command.outside_chat(read_topic(target)):
                web_sync.fetch(target.state_dir, target.topic_id, time.time())
        except (OSError, ValueError) as exc:
            self.runtime.log(f"agent topic not put on the web page topic={target.topic_id[-8:]}: {type(exc).__name__}")
        plain_route = resolve_plain_channel(self.runtime, {"chat_id": event.chat_id, "reply_peer_id": event.raw_peer_id}, target)
        if plain_route is not None and getattr(plain_route[0].capabilities, "reactions", False):
            react_fn = getattr(plain_route[0], "react", None)
            if callable(react_fn):
                react_fn(plain_route[1], source_raw_mid, "OnIt")
        timing.outcome("agent")
        self.runtime.log(
            f"agent channel={event.channel} topic={target.topic_id[-8:]} message={event.message_id[-10:]} "
            f"marked={fresh} prefix={eff_prefix}"
        )
        app.handle_event(synthetic, target, fetch_message_details=False, routed=True)

    def in_thread(self, ctx, event, chat):
        """A message in a thread: in a 直答话题's, a stop stops its tasks (None), and a leading ``/agent`` is taken off; any
        other thread's message as it came."""
        root = str(event.get("root_id") or event.get("thread_id") or "")
        topic = message_topic(ctx.state_dir, chat, root) if root else ""
        if not topic or not agent_command.answer_only(ctx.state_dir, topic):
            return event
        text = first_text(event)
        if is_stop(text):
            return self.stop(ctx, event, chat, topic, text)
        if agent_command.request_of(text):
            return {**event, "content": agent_command.without_command(str(event.get("content") or ""))}
        return event

    def stop(self, ctx, event, chat, topic, text):
        """Stop the queued and running tasks of the 直答话题 ``topic`` as their card's 停止 would (by the owner's word), and
        say so in its thread; a bare stop word with nothing to stop is an ordinary message (the event back)."""
        from covey.app.project.project_clicks import stop_tasks

        message = str(event.get("message_id") or event.get("id") or "")
        jobs = self.runtime.jobs.open_in_topic(topic, chat)
        if not jobs and str(text or "").strip().lower() not in SLASH_STOPS:
            return event
        found = self.topics.target(ctx.state_dir, topic, chat) if jobs else None
        where = found[1] if found else ctx
        stopped = stop_tasks(found[0].controls, where, [topic], chat, f"agent-stop-{message}", by="word") if found else 0
        inbound_ledger.note(ctx.state_dir, message, "stop_word", topic_id=topic)
        timing.outcome("agent:stop")
        self.runtime.log(f"agent topic={topic[-8:]} stop message={message[-10:]} stopped={stopped}")
        from covey.app.turns import saved_send

        reply_text = STOPPED.format(n=stopped) if stopped else NOTHING
        topic_hint = {"topic_id": topic, "chat_id": chat}
        plain_route = resolve_plain_channel(self.runtime, topic_hint, where)
        if plain_route is not None or is_isolated_external(self.runtime, topic_hint, where):
            if stopped:
                settled_any = False
                for open_job in jobs:
                    if saved_send.settle_plain_reaction(self.runtime, where, open_job, status="cancelled"):
                        settled_any = True
                if not settled_any and plain_route is not None and getattr(plain_route[0].capabilities, "reactions", False):
                    unreact_fn = getattr(plain_route[0], "unreact", None)
                    if callable(unreact_fn):
                        root_msg = str(event.get("root_id") or "") or message
                        unreact_fn(plain_route[1], root_msg, "OnIt")
            if is_isolated_external(self.runtime, topic_hint, where):
                owner_chat = private_owner_chat(self.runtime)
                if owner_chat and stopped:
                    heading = external_source_heading(ctx.state_dir, topic)
                    self.messenger.reply(
                        dataclasses.replace(where, reply_to_message_id=""),
                        owner_chat,
                        f"【{heading}】\n{reply_text}",
                        self.voice.key("agent-stop", message),
                        voice=self.voice,
                    )
                return None
            if plain_route is not None:
                presenter = getattr(self.runtime, "plain_presenter", None) or PlainPresenter()
                presenter.deliver_text(
                    plain_route[0], plain_route[1],
                    delivery_key=f"agent-stop:{message}", text=reply_text, kind="note",
                )
            return None
        self.messenger.reply(dataclasses.replace(where, reply_to_message_id=message), chat,
                             reply_text, self.voice.key("agent-stop", message), voice=self.voice)
        return None
