"""The butler's session (docs/butler.md), unless COVEY_BUTLER=0 (core/butler.py enabled): what the owner writes at the
top level of the private chat goes to one long-lived session (on the Harness app/butler_harness.py picks: the settings',
else Claude Code while it can, else Codex or Antigravity), whose topic (butler_topic_id) has no root message and no T
number; its topic.json says ``main_thread: true`` (the field keeps its old name on disk).

- ``Butler.handle_event``, called after the extensions' in app/clicks/card_routing.py: claims the message, keeps the topic's binding
  to the settings and hands it to the usual submission (app/app.py handle_event).
- Replies stay at the top level, quoting the owner's message: every message of the topic has an alias (core/topics.py)
  and ``configure`` tells feishu/message_request.py that a reply to such a message is not in a thread. Task runners
  build their context the same way, so their cards do it too; nothing of it crosses runs/<job key>/.
- While a turn runs, a message becomes its supplement with no receipt card (``supplement``), if that turn is on the owner's
  own words (a handover takes only a message that quotes it, ``joins``; T957); one the task cannot take queues behind it,
  one it certainly never took (refused after it was held, or ended unread) is queued as a turn of its own once the turn
  ends (app/steer/steering.py requeue_lost), and one it may have lost is said in one line.
- A message with no words of its own (a forward, a card, a file, a bare link: ``bare_message``) while no turn runs
  or waits is held: its turn is queued but starts only after HOLD_SECONDS (core/scheduler.py), so the owner's words
  that Feishu sends a second later join its request (app/steer/steering.py merge_before_start) and start it at once;
  another such message joins it and holds it again. Never saved: a restart starts it.
- ``butler_turn``, in the task runner: this turn's rules and snapshot at the head of the message, and the Bridge's tools
  for this run (``options["mcp_config"]``, which backends/claude/argv.py turns into --mcp-config).
- A project's lead (COVEY_PROJECTS, app/project/project_lead.py) has its own turn in ``butler_turn``: ``project_lead.lead_turn``.
- ``compact_butler``: past ``compact_tokens`` at the end of a turn, a compaction request: the Bridge compacts
  while the topic is idle (app/butler/idle_compaction.py), else the next turn first (app/butler/compaction.py).

The snapshot lists 等你, 有结果没看, 在做 (the board's words, core/turn_words.py GROUP_NAMES) and the topics the butler opened (main-thread/opened/, app/butler/butler_topics.py)
from the indexes, with no Feishu call. Each turn saves it as topics/<id>/main-snapshot.json and says only what changed
since: everything on a new session, after a compaction (before the turn or idle, compacted.json), and when the turn that took the last one did not end well.
"""
from __future__ import annotations

import contextlib
import dataclasses
import functools
import logging
import re
import sys
import threading
import time
from pathlib import Path

from covey.app import butler_harness, butler_reactions
from covey.app.panels import pins
from covey.app.butler import idle_compaction, butler_relay, track_digest
from covey.app.project import project_lead
from covey.app.memory import rules_sent
from covey.app.butler.compaction import left_for_idle
from covey.core.topic_seen import SEEN_FILE
from covey.app.butler import butler_tracks as tracks_module
from covey.app.butler.butler_tracks import Tracks
from covey.app.prompts import (ask_words, first_turn_message, butler_message, butler_rules, resume_message, earlier_history,
                                tool_budget, tool_nudge)
from covey.core import butler as contract
from covey.core import butler_tracks, role_rules
from covey.core import board_read, butler_opened, inbound_ledger, butler_settings, placement, projects, timing, turn_words
from covey.core import gates, turn_source
from covey.core import progress as turn_progress
from covey.core.board_read import ended_at, topic_label as topic_words
from covey.core.attachments import message_words
from covey.core.checkpoint import checkpoint_steps
from covey.core.harness import backend_capabilities
from covey.core.jobs import context_for_job, harness_of, job_key, job_path, read_job_record, upsert_job_record
from covey.core.locks import LOCK, shared_file_lock
from covey.core.butler import is_butler_topic, butler_topic_id, mcp_config
from covey.core.state import read_object, write_json
from covey.core.session_state import capture_session_state, compare_and_set_session
from covey.core.status_line import step_text
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.statuses import RUNNING
from covey.core.text import cut
from covey.core.message_ref import is_feishu_message_id
from covey.core.topics import (message_topic, remember_topic_message, retired_topic,
                                        routed_topic, topic_file, topic_key)
from covey.feishu.message_parts import collect_message_parts_named, json_object, strip_paragraph_markup
from covey.feishu.message_request import configure_top_level

BARE_CLAIMED = "已转给专项负责人，管家不再处理"  # The record of a held bare message a /p took (``drop_claimed``).
HARNESS = contract.HARNESS  # Its Harness when the settings name none (core/butler_settings.py Settings.harness).
RELEASE = Path(__file__).resolve().parents[3]  # covey/app/butler/butler.py -> the release's root
SNAPSHOT = "main-snapshot.json"
SNAPSHOT_BUDGET_BYTES = 24 * 1024  # Target byte ceiling for the butler snapshot so it never crowds out user words.
LOGGER = logging.getLogger(__name__)
RESULTS = turn_words.RESULTS  # How the snapshot says a result ended (core/board_read.py BOARD_RESULTS).
ROWS = 15  # Per group; topics_list has the rest.
LINE = 100
RELAYED = "（结论已发到聊天区）"
OPENED = 30
# What the butler's /compact asks of the summary (backends/claude/compaction.py command): its summary is the
# compaction's time (7,851 token in 85 s), and the snapshot, topics_search and topic_read bring
# back the rest. A topic's compaction has no instructions.
COMPACT_INSTRUCTIONS = (
    "把这段对话压缩成不超过约 2000 token 的摘要。只保留快照里没有的：用户交代、还没做完的事（涉及的话题写 T 号和一句话现状）；"
    "还没定的问题，和在等谁回答；用户说过的偏好和定下的做法。丢掉过程细节：工具调用和输出、读过的文件内容、已经做完的步骤；"
    "话题列表每轮快照都会给。之后需要细节时用 topics_search、topic_read 查。")
GOOD_ENDS = frozenset({"done", "waiting_user", "continued"})  # The turn saw the snapshot it took.
GROUPS = (("waiting", turn_words.GROUP_NAMES["waiting"]), ("result", turn_words.GROUP_NAMES["result"]),
          ("running", turn_words.GROUP_NAMES["running"]), ("opened", "管家开的话题"))
NO_RECEIPTS = "最近有结果（没有已读记录，不知道用户看没看）"
SUPPLEMENT_UNCERTAIN = "这条补充不确定送到了没有，没有重发。没看到回应的话再发一次。"
SUPPLEMENT_LOST = "这条补充这一轮没有读到，也没有重发。还需要的话再发一次。"
# Messages with no words of the owner's own: what Feishu forwards, shares or uploads. Text and post count by their text.
WORDLESS_TYPES = frozenset({"interactive", "merge_forward", "image", "file", "media", "video", "audio", "sticker",
                            "share_chat", "share_user", "share_calendar_event", "location", "folder"})
URL = re.compile(r"https?://\S+")


def event_text(event):
    """(the message's type in lower case, its words): a text's text field (some arrive as <p>…</p>), a post's lines; the
    content itself when it is no JSON object; '' for any other type (one with no type is read as a text)."""
    kind = str(event.get("message_type") or event.get("msg_type") or "").strip().lower()
    if kind not in {"text", "post", ""}:
        return kind, ""
    raw = str(event.get("content") or "").strip()
    parsed = json_object(raw)
    if kind in {"text", ""}:
        text = parsed.get("text") if isinstance(parsed, dict) else parsed if isinstance(parsed, str) else ""
        return kind, strip_paragraph_markup(str(text or ""))
    return kind, "\n".join(collect_message_parts_named(raw)[0])


def bare_message(event) -> bool:
    """Whether the owner's message has no words of its own: a forward, a card, an image, a file or other media, or
    a text (or post) that is only links. An unknown type has words, as before."""
    kind, text = event_text(event)
    if kind in WORDLESS_TYPES:
        return True
    if kind not in {"text", "post"}:
        return False
    return not URL.sub("", text).strip() and (bool(URL.search(text)) or kind == "post")


class Butler:
    """- ``topics``: the Harness apps, the runtime (who is the owner, the job registry)."""

    def __init__(self, topics) -> None:
        self.topics = topics
        self.runtime = topics.runtime
        self.tracks = Tracks(self)  # 多路并行 (app/butler/butler_tracks.py); idle when COVEY_BUTLER_TRACKS is 0 or the butler is off.
        self._bare_lock = threading.Lock()
        self._pending_bare: dict[str, dict] = {}
        self._bare_submit: dict[str, threading.Event] = {}

    def begin_pending_bare(self, chat: str, event: dict, message: str, topic_id: str) -> dict:
        """Register a bare message entering butler hold before media enrichment finishes so a concurrent /p note
        arriving within milliseconds can still claim it atomically."""
        entry = {
            "chat_id": chat,
            "message_id": message,
            "event": dict(event),
            "topic_id": topic_id,
            "at": time.time(),
            "job": None,
            "claimed": False,
        }
        with self._bare_lock:
            existing = self._pending_bare.get(chat)
            if existing is None or not self._is_entry_held(existing, entry["at"]):
                self._pending_bare[chat] = entry
        return entry

    def _release_bare_submit(self, chat: str, event: threading.Event | None) -> None:
        if event is None:
            return
        with self._bare_lock:
            if self._bare_submit.get(chat) is event:
                self._bare_submit.pop(chat, None)
        event.set()

    def finish_pending_bare(self, ctx, chat: str, entry: dict) -> None:
        """Bind the held job to ``entry`` after ``app.handle_event`` returns; if already claimed while enriching,
        cancel the just-enqueued held job immediately so it never runs on the butler. Unclaimed bare forwards stay
        on the butler by default without popping a routing card."""
        topic_id = entry["topic_id"]
        message = entry["message_id"]
        jobs = self.runtime.jobs.topic_jobs(topic_id, chat)
        job = next((each for each in reversed(jobs) if str(getattr(each, "message_id", "") or "") == message), None)
        dropped = None
        with self._bare_lock:
            entry["job"] = job
            if entry["claimed"]:
                if job is not None:
                    lock = getattr(job, "execution_lock", None)
                    with lock if lock is not None else contextlib.nullcontext():
                        if not getattr(job, "execution_started", False):
                            job.cancelled_before_start = True
                            job.cancel_event.set()
                            job.start_held_until = 0
                            dropped = job
                if self._pending_bare.get(chat) is entry:
                    self._pending_bare.pop(chat, None)
            elif (job is None or getattr(job, "execution_started", False)
                    or not ((getattr(job, "start_held_until", 0) or 0) > time.time())):
                if self._pending_bare.get(chat) is entry:
                    self._pending_bare.pop(chat, None)
            else:
                entry["at"] = time.time()
        if dropped is not None:
            self.drop_claimed(dropped)

    def _is_entry_held(self, entry: dict, now: float) -> bool:
        if entry.get("claimed"):
            return False
        job = entry.get("job")
        if job is None:
            return now - float(entry.get("at") or 0) <= contract.HOLD_SECONDS
        if (getattr(job, "cancelled_before_start", False) or job.cancel_event.is_set()
                or getattr(job, "answer_finalized", False) or getattr(job, "execution_started", False)):
            return False
        return (getattr(job, "start_held_until", 0) or 0) > now

    def claim_pending_bare(self, chat: str, message_id: str = "", max_age: float = contract.HOLD_SECONDS) -> dict | None:
        """Atomically claim an unstarted held bare message (e.g. a merge_forward followed by /p) and cancel its
        pending butler job so the caller can deliver it directly to a project lead."""
        now = time.time()
        with self._bare_lock:
            entry = self._pending_bare.get(chat)
            if not entry:
                return None
            if message_id and entry.get("message_id") != message_id:
                return None
            if not message_id and now - float(entry.get("at") or 0) > max_age:
                if not self._is_entry_held(entry, now):
                    self._pending_bare.pop(chat, None)
                    return None
            if not self._is_entry_held(entry, now):
                self._pending_bare.pop(chat, None)
                return None
            job = entry.get("job")
            if job is not None:
                lock = getattr(job, "execution_lock", None)
                with lock if lock is not None else contextlib.nullcontext():
                    if not self._is_entry_held(entry, now):
                        self._pending_bare.pop(chat, None)
                        return None
                    job.cancelled_before_start = True
                    job.cancel_event.set()
                    job.start_held_until = 0
            entry["claimed"] = True
            self._pending_bare.pop(chat, None)
            self.tracks.bare.pop(chat, None)
            claimed = dict(entry)
        if job is not None:
            self.drop_claimed(job)
        return claimed

    def drop_claimed(self, job) -> None:
        """A held bare job that a /p took for a lead (``claim_pending_bare``) ends here, as a queued job its stop takes
        out (app/clicks/task_controls.py): its record says cancelled, it leaves the registry with its saved waiting copy,
        and its message's QUEUED comes off. The scheduler only drops it from its queue: without this the registry kept
        it (the Bridge never idle, the butler's topic busy) and the next Bridge queued it again from ``queued/``, so the
        butler ran what the lead already got. Outside ``_bare_lock``: these write the disk and call Feishu."""
        app = self.topics.apps.get(harness_of(job))
        if app is None:
            self.runtime.unregister_reply_job(job)
            return
        ctx = context_for_job(app.harness.context, job)
        try:
            app.record_job_state(ctx, job, "cancelled", BARE_CLAIMED)
            app.controls.close_unstarted_job(ctx, job, "已转交 · 交给专项负责人", "这条消息已转给专项负责人，管家不再单独处理。",
                                             app.key("bare-claimed", job.message_id))
        finally:
            # Whatever the record or card write did, the job leaves the registry and ``queued/``: it never runs twice.
            self.runtime.unregister_reply_job(job)
        butler_reactions.unqueue(app.messenger, ctx.state_dir, ctx.profile, job, self.runtime.log)

    def release_pending_bare(self, chat: str, message_id: str) -> bool:
        """Immediately release a held bare job so the butler runs it now (e.g. legacy '交给管家' card click)."""
        now = time.time()
        with self._bare_lock:
            entry = self._pending_bare.get(chat)
            if not entry or entry.get("message_id") != message_id or not self._is_entry_held(entry, now):
                return False
            job = entry.get("job")
            if job is None:
                return False
            lock = getattr(job, "execution_lock", None)
            with lock if lock is not None else contextlib.nullcontext():
                if not self._is_entry_held(entry, now):
                    self._pending_bare.pop(chat, None)
                    return False
                job.start_held_until = 0
            self._pending_bare.pop(chat, None)
            return True

    def settle_pending_bare(self, chat: str, job) -> None:
        """Clear pending bare state when a normal follow-up text merges into the held job."""
        with self._bare_lock:
            entry = self._pending_bare.get(chat)
            if entry and (entry.get("job") is job or str(entry.get("message_id") or "") == str(getattr(job, "message_id", "") or "")):
                self._pending_bare.pop(chat, None)

    def harness_app(self, state_dir):
        """(name, app) of the Harness the butler runs on (app/butler_harness.py chosen): the settings', else Claude Code
        while it can, else the first enabled Harness that takes the Bridge's tools. The app is None when that Harness is
        not enabled here or cannot take the Bridge's tools (core/harness.py bridge_tools)."""
        return butler_harness.chosen(state_dir, self.topics.apps)

    def harness_note(self, state_dir) -> str:
        """The start's warning when the private chat is set to 管家 but the butler's Harness is not enabled (or cannot
        run it): the owner's messages then open topics as with the butler off, which nothing else says (acceptance
        on a test bot without Claude Code). '' otherwise."""
        if not contract.enabled():
            return ""
        name, app = self.harness_app(state_dir)
        if app is not None:
            return ""
        if not butler_settings.load(state_dir).harness:  # None named, and no enabled Harness takes the Bridge's tools.
            return ("main thread is on but no enabled Harness can take the Bridge tools (Claude Code, Codex, Antigravity "
                    "or DeepSeek Harness): "
                    "private chat messages open topics instead; enable one of them in harnesses.json, or set COVEY_BUTLER=0")
        return (f"main thread is on but its Harness {name} is not enabled or cannot take the Bridge tools: private chat "
                f"messages open topics instead; enable {name} in harnesses.json, choose another Harness in the settings "
                f"card's 配置, its 管家 part, or set COVEY_BUTLER=0")

    @staticmethod
    def configure(ctx) -> None:
        """Where replies go, in this process. A reply to one of the butler's messages goes in that message's
        thread (the owner's message gets the butler's card in its thread, no card of its own
        beside it). With the butler off (COVEY_BUTLER=0), every reply is in its thread."""
        state = ctx.state_dir

        def top_level(chat, message):
            if not contract.enabled():
                return False
            return placement.plan(state, {"topic_id": message_topic(state, chat, message), "chat_id": chat}).top_level()

        configure_top_level(top_level if contract.available() else None)
        contract.configure_state(state)  # Whose records core/butler.py is_lead reads.

    @staticmethod
    def settle(ctx, log) -> None:
        """At the Bridge's start, before any event: an idle compaction the last Bridge started stops
        (app/butler/idle_compaction.py clear_left), whatever the switch says. A failure is a log line."""
        try:
            idle_compaction.clear_left(ctx.state_dir, log)
        except (OSError, ValueError) as exc:
            log(f"idle compaction not cleared: {type(exc).__name__}")

    def app_for(self, ctx, event, owner):
        """The app that runs this message as the butler's, or None when it is not the butler's: not a chat
        with a butler (Access.agent_chat: the owner's private chats, the personal groups), in
        or under a topic, the butler off (COVEY_BUTLER=0), or its Harness not available
        (``harness_app``). The app is the settings' Harness; ``keep_topic`` may keep the one a running turn has."""
        chat = str(event.get("chat_id") or "")
        if not owner or not contract.enabled() \
                or not self.runtime.access.agent_chat(chat, event.get("chat_type") == "group"):
            return None
        # The quoted message first: a top-level reply chain starts at the owner's message (the butler's).
        above = [str(event.get(name) or "") for name in ("parent_id", "root_id", "thread_id")]
        if routed_topic(ctx.state_dir, chat, above[0]):
            # Quoting a message routed to a topic (the card of a turn that handed on to it alone, a relay), at the top
            # level or in a thread (the card is in the owner's message's thread): that topic's (引用直达).
            return None
        known = [topic for topic in (message_topic(ctx.state_dir, chat, message) for message in above if message) if topic]
        if known and not is_butler_topic(known[0], chat) and retired_topic(ctx.state_dir, known[0]):
            # A frozen front-desk topic's card quoted (core/topics.py retired_topic): the message is the
            # butler's, as a new one at the top level (its chain's root is the owner's message, the butler's
            # ; core/topics.py context_for_topic finds that first).
            known = [butler_topic_id(chat)]
        if known and contract.is_lead(known[0], chat):
            # A reply to a project lead's answer: the lead's (引用直达), as a quote of its 专项卡 is. The lead is of the
            # butler's family (core/butler.py is_butler_topic), so it stayed here and reached the butler.
            return None
        # A top-level quote of a message no topic knows (an unclaimed merged forward, an older message, or a Bridge
        # notice) stays with the butler so the quoted context reaches it instead of opening a stray topic; only a reply
        # inside an unknown thread (not a panel card's) or quoting a legacy alias-less topic goes to its own topic.
        message = str(event.get("message_id") or "")
        if known:
            if not is_butler_topic(known[0], chat):
                return None
        else:
            above_id = above[1] or above[0]
            legacy = topic_key(chat, above_id) if above_id and not above[2] else ""
            if legacy and not is_butler_topic(legacy, chat) and topic_file(ctx.state_dir, legacy).exists() \
                    and not retired_topic(ctx.state_dir, legacy):
                return None
            if bool(above[2]) and not pins.panel_message(ctx.state_dir, chat, above[0]):
                self.runtime.log(
                    f"butler skipped message={message[-10:]} reason=unknown_quote "
                    f"parent={above[0][-10:]} root={above[1][-10:]} thread={above[2][-10:]}"
                )
                return None
        name, app = self.harness_app(ctx.state_dir)
        if app is None:
            self.runtime.log(f"butler skipped message={message[-10:]} reason=harness_missing harness={name}")
            return None
        try:
            app.harness.refuse_while_unavailable()
        except RuntimeError as exc:
            self.runtime.log(
                f"butler skipped message={message[-10:]} reason=harness_unavailable "
                f"harness={name} error={cut(str(exc), 120)}"
            )
            return None
        return app

    def handle_event(self, ctx, event, owner) -> bool:
        """True when the message went to the butler."""
        app = self.app_for(ctx, event, owner)
        if app is None:
            return False
        chat = str(event.get("chat_id") or "")
        # A turn under way on the Harness the butler had keeps it until the topic is idle (``write_topic``).
        app = self.topics.apps.get(self.keep_topic(ctx, app, chat)) or app
        message = str(event.get("message_id") or event.get("id") or "")
        if self.tracks.enabled() and self.tracks.handle(ctx, app, event, chat, message, bare=bare_message(event),
                                                        text=event_text(event)[1]):
            return True  # 多路并行: a task of the family is live and the router placed the message.
        remember_topic_message(ctx.state_dir, butler_topic_id(chat), chat, message)
        # Resolve from this message's own alias alone (like Tracks.enter) so quoting an unclaimed top-level message or
        # a retired front-desk card never aliases the quoted message into the butler's topic while the full event
        # (including parent_id) still reaches enrich_incoming_event.
        target = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        timing.mark("route")
        bare = bare_message(event)
        # 多路并行 saw no live task of the family (``Tracks.handle`` answered False): a turn queued while this message's
        # attachments were read (a handover, an answer's continuation) is none it chose, so the message is a track of its
        # own then (``late``), never that turn's 补充.
        late = (functools.partial(self.tracks.fresh, ctx, app, chat, message, bare, time.time())
                if self.tracks.enabled() else None)
        hold = self.hold_for(chat, bare)
        pending = self.begin_pending_bare(chat, event, message, target.topic_id) if hold else None
        submit_holder: list[threading.Event] = []
        try:
            app.handle_event(event, target, supplement=functools.partial(
                self.supplement, app, chat, bare=bare, quoted=tracks_module.quoted_id(event), late=late,
                submit_holder=submit_holder if bare else None),
                             hold=hold, routed=True)
        finally:
            if submit_holder:
                self._release_bare_submit(chat, submit_holder[0])
            if pending is not None:
                self.finish_pending_bare(ctx, chat, pending)
        return True

    def hold_for(self, chat, bare) -> int:
        """How long a new turn of this message waits for the owner's words: HOLD_SECONDS for one with none of its own
        while no turn of the butler runs or waits (``supplement`` takes it when one does); else 0, at once."""
        if not bare:
            return 0
        jobs = self.runtime.jobs.topic_jobs(butler_topic_id(chat), chat)
        if any(not job.cancelled_before_start and not job.cancel_event.is_set() and not job.answer_finalized
               for job in jobs):
            return 0
        return contract.traits(butler_topic_id(chat), chat).hold_seconds

    def keep_topic(self, ctx, app, chat) -> str:
        """The topic.json as the settings say: created on the first message. A new model or budget applies to
        the next turn. Another Harness (``app``, the settings') applies once nothing runs, on a new session (Claude
        Code finds a session by its directory; another Harness has a session of its own; the topic's history goes with
        the new session's first message). Where it runs is set once: a new butler starts in the home
        (app/butler_harness.py workspace_of), and one that runs already keeps its directory and its session (no card
        sets the butler's workspace any more, docs/configuration.md 主目录与常用路径). The Harness it is bound to now."""
        settings = butler_settings.load(ctx.state_dir)
        topic_id = butler_topic_id(chat)
        path = topic_file(ctx.state_dir, topic_id)
        saved = read_object(path)
        if str(saved.get("workdir") or ""):
            name, workdir = str(saved.get("workspace_name") or ""), str(saved["workdir"])
        else:
            name, workdir = butler_harness.workspace_of(ctx.state_dir, ctx.default_workdir, settings)
        eff = butler_harness.effective(ctx.state_dir, self.topics.apps)
        if eff and eff.get("harness") == app.spec.name:
            model, effort = eff["model"], eff["effort"]
        else:
            model, effort = butler_harness.model_of(settings, app.spec.name, app=app, state_dir=ctx.state_dir)
        reset_session = bool(eff.get("backup")) or (
            saved.get("failover_active") is True and not eff.get("backup")
        )

        def build(saved):
            if saved and str(saved.get("workdir") or ""):
                data = {**saved, "model": model, "effort": effort}
            else:
                data = {
                    "topic_id": topic_id, "chat_id": chat, "root_id": "", "thread_id": "", "main_thread": True,
                    "harness_id": app.spec.name, "binding_revision": 1, "workspace_locked": True, "harness_locked": True,
                    "model_settings_snapshot": True, "workspace_name": name, "workdir": workdir,
                    "model": model, "effort": effort,
                }
            if eff.get("backup"):
                data["failover_active"] = True
            else:
                data.pop("failover_active", None)
            return data
        return self.write_topic(ctx, app, topic_id, name, workdir, build, clear_on_model_change=reset_session)

    def keep_track_topic(self, ctx, app, chat, slot) -> str:
        """The topic.json of track ``slot`` (1..SLOTS, core/butler_tracks.py), created or brought up to date: slot 0's
        (``keep_topic`` first, so it is current) with the settings as they are, ``track: slot`` and its own id. The
        track has no setting of its own: a new model, effort, workspace of the butler reaches it here,
        a new workspace once nothing runs in it (``write_topic``). Its topic id."""
        if type(slot) is not int or not 1 <= slot <= butler_tracks.SLOTS:
            raise ValueError(f"track slot {slot!r} is not 1..{butler_tracks.SLOTS}")
        self.keep_topic(ctx, app, chat)
        root_path = topic_file(ctx.state_dir, butler_topic_id(chat))
        topic_id = butler_tracks.track_topic_id(chat, slot)

        def build(saved):
            root = read_object(root_path)
            if not root.get("workdir"):
                raise ValueError("the main thread's topic.json cannot be read")
            data = {**{key: value for key, value in root.items() if key not in ("topic_id", "track")},
                    "topic_id": topic_id, "track": slot}
            for key in ("workdir", "workspace_name", "harness_id", "binding_revision"):  # ``write_topic`` moves these.
                if saved and key in saved:
                    data[key] = saved[key]
            return data
        root = read_object(root_path)
        self.write_topic(ctx, app, topic_id, root.get("workspace_name", ""), root.get("workdir", ""), build)
        return topic_id

    def write_topic(self, ctx, app, topic_id, name, workdir, build, *, clear_on_model_change: bool = False) -> str:
        """Write the butler's family topic ``topic_id``'s topic.json as ``build(saved)`` says (``saved``: what is
        there, None when nothing is), under LOCK. A workspace or a Harness that changed with nothing running in the
        topic takes its next turn on a new session: ``name``, ``workdir`` and ``app`` are the new ones, and the new
        Harness's session pointer is cleared (a session it had before is behind the conversation since). The
        topic's Harness, as written. Looked at without LOCK first (topic.json is replaced whole): a message that finds it
        as it would be written takes no lock, so a read hung on the network disk holds up its own thread alone."""
        path = topic_file(ctx.state_dir, topic_id)
        saved = read_object(path)
        data = build(saved or None)
        moved = data.get("workdir") != workdir or data.get("harness_id") != app.spec.name
        model_switched = clear_on_model_change and bool(saved) and data.get("model") != saved.get("model")
        if data == saved and not (moved and not self.runtime.jobs.in_topic(topic_id)):
            return str(data.get("harness_id") or app.spec.name)
        with shared_file_lock(path), LOCK:
            saved = read_object(path)
            data = build(saved or None)
            moved = data.get("workdir") != workdir or data.get("harness_id") != app.spec.name
            model_switched = clear_on_model_change and bool(saved) and data.get("model") != saved.get("model")
            if saved and (moved or model_switched) and not self.runtime.jobs.in_topic(topic_id):
                if moved:
                    data.update(workspace_name=name, workdir=workdir, harness_id=app.spec.name,
                                binding_revision=int(data.get("binding_revision", 1)) + 1)
                pointer = path.parent / app.spec.session_filename
                with self.runtime.session_lock:
                    revision, session = capture_session_state(pointer, app.spec.session_pattern)
                    if session:
                        compare_and_set_session(pointer, app.spec.session_pattern, revision, session, None)
            if data != saved:
                write_json(path, data, ensure_ascii=False, indent=2)
            return str(data.get("harness_id") or app.spec.name)

    def supplement(self, app, chat, ctx, prompt, message, *, bare=False, content="", sender="", target=None, fresh=None,
                   quoted="", late=None, submit_holder=None):
        """True when this turn took ``prompt`` (or may have: rule 6, it is not sent again); False to queue it behind.
        One the turn then certainly never takes (refused, or ended unread) becomes a turn of its own as it would have
        been queued now (``content``, ``sender``; app/steer/steering.py requeue_lost): its ``requeue`` in the record.
        A turn held for the owner's words (``hold_for``) that took it into its request starts now, or, ``bare``
        (still no words), waits HOLD_SECONDS again. Its "你问" block notes the words he wrote (core/attachments.py
        message_words: not the attachments block, the quoted message or a local path), none of a ``bare`` one.
        Only a turn on the owner's own words takes a message that does not quote it (``quoted``: the message it quotes;
        core/turn_source.py Behavior.joinable): the newest such turn that has not ended; a turn the Bridge started for him
        (a handover) takes it only when it quotes that turn's message or card. 多路并行 (app/butler/butler_tracks.py): ``target`` is the task
        the router chose (not the topic's newest); the task that has ended, or refuses it, makes ``fresh()`` (the context
        of a track of its own, which the submission queues the message in) the answer instead of False. ``late`` (the
        router saw no live task, the usual path): a turn that is live now came after it, and ``late()``, a track of its
        own, is the answer, except when concurrent bare messages (such as back-to-back voice notes delayed by media
        rate limits) meet a held joinable bare job on slot 0, in which case they merge into it instead of splitting.
        All None: as ever."""
        steering = app.steering
        # Serialize back-to-back bare messages (e.g. burst voice notes) through slot-0 creation so two concurrent
        # enrichments never split into a second main_thread track or double-queue on slot 0.
        if target is None and bare and submit_holder is not None:
            while True:
                with self._bare_lock:
                    live_now = [job for job in self.runtime.jobs.topic_jobs(ctx.topic_id, chat)
                                if steering.steer_stage(job) != "ended"]
                    if live_now:
                        break
                    inflight = self._bare_submit.get(chat)
                    if inflight is None:
                        ev = threading.Event()
                        self._bare_submit[chat] = ev
                        submit_holder.append(ev)
                        return False
                inflight.wait(timeout=5.0)
        jobs = sorted(self.runtime.jobs.topic_jobs(ctx.topic_id, chat), key=lambda job: int(job.job_id))
        if target is None and late is not None and any(steering.steer_stage(job) != "ended" for job in jobs):
            held_bare = next(
                (job for job in reversed(jobs)
                 if steering.steer_stage(job) != "ended" and joins(job, quoted)
                 and (getattr(job, "start_held_until", 0) or 0) > 0),
                None,
            )
            if not (bare and held_bare is not None):
                self.runtime.log(f"main thread message became a track of its own message={message[-10:]}: "
                                 "a turn came after the route")
                return late()
        if target is not None and not joins(target, quoted):
            self.runtime.log(f"main thread supplement not into job=#{target.job_id}: a turn the Bridge started")
            return fresh() if fresh is not None else False
        job = target if target is not None else next((job for job in reversed(jobs) if steering.steer_stage(job) != "ended"
                                                      and joins(job, quoted)), None)
        if job is None or steering.steer_stage(job) == "ended":
            return fresh() if fresh is not None and target is not None else False
        if steering.steer_stage(job) == "paused":
            return False
        # The message's marker names the topic before the words go: should routing raise, or the process die, after they
        # went and before their fate is noted, their delivery record there keeps the claim (core/inbound_ledger.py
        # committed_by_record) and a delivery of the message again is a duplicate, never a new turn of the same words
        # once this one has ended. The fate is noted as soon as they went in, before anything else can raise.
        inbound_ledger.note(ctx.state_dir, message, supplement_topic=job.topic_id)
        requeue = {"text": content or prompt, "prompt": prompt, **({"sender_id": sender} if sender else {})}
        try:
            saved = steering.deliver_steer(ctx, job, prompt, message, asked="" if bare else message_words(prompt),
                                           requeue=requeue)
        except SteerUncertain:
            self.runtime.log(f"main thread supplement uncertain job=#{job.job_id} message={message[-10:]}")
            inbound_ledger.note(ctx.state_dir, message, "supplement", topic_id=job.topic_id, job_id=job.job_id)
            app.reply(ctx, chat, SUPPLEMENT_UNCERTAIN, app.key("main-supplement", message))
            return True
        except SteerRefused as exc:
            self.runtime.log(f"main thread supplement queued instead job=#{job.job_id}: {exc}")
            return fresh() if fresh is not None else False
        inbound_ledger.note(ctx.state_dir, message, "supplement", topic_id=job.topic_id, job_id=job.job_id)
        if job.start_held_until and (saved or {}).get("merged"):
            job.start_held_until = time.time() + contract.HOLD_SECONDS if bare else 0
            self.runtime.log(f"main thread hold {'renewed' if bare else 'released'} job=#{job.job_id}")
            if not bare:
                self.settle_pending_bare(chat, job)
        if target is not None:
            self.tracks.noted("merged", chat, message, ctx=ctx, app=app)
        elif is_feishu_message_id(message):
            # Joined the turn under way with no task card or reply to say so: the message itself does (THUMBSUP, as a
            # merged one of 同时做几件事 has; docs/architecture.md 用户消息的去向). A failure is a log line.
            butler_reactions.put(app.messenger, ctx.profile, message, butler_reactions.MERGED, "joined", self.runtime.log)
        return True


def joins(job, quoted="") -> bool:
    """Whether a message of the owner's at the top level may join the live task ``job`` (as a 补充, or into its request
    while it is queued): a turn on his own words (core/turn_source.py Behavior.joinable), or one whose message or card the
    message quotes (``quoted``)."""
    return turn_source.behavior(job).joinable or bool(quoted) and quoted in tracks_module.job_ids(job)


def butler_turn(ctx, job, prompt, session_id, compaction, log, harness=None):
    """(context, message) of a turn: unchanged but for the butler's, whose context carries its tools and what its
    compaction keeps (``COMPACT_INSTRUCTIONS``). ``compaction``: a request that waits means this turn runs on a
    compacted session, so it reads everything again. A turn of a track (slot 1.., core/butler_tracks.py; ``harness``
    needed): no compaction, no idle compaction to stop, the snapshot whole and not saved (the butler's own record
    of what it read stays), and a new session starts as a fork of the butler's (``track_start``)."""
    traits = contract.traits_of(job)
    if not traits.own_turn:
        return ctx, prompt
    if traits is contract.LEAD:  # A project's lead (app/project/project_lead.py): its own rules, state pack and tools.
        return project_lead.lead_turn(ctx, job, prompt, session_id, log, RELEASE)
    track = butler_tracks.track_of(job.topic_id, job.chat_id) or 0
    # Before the snapshot and the session: an idle compaction under way stops, its request back for this turn's end.
    if not track:
        idle_compaction.stop_for_turn(ctx, job, log)
    key = job_key(job.message_id, job.job_id)
    ctx = dataclasses.replace(ctx, options={**ctx.options, "compact_instructions": COMPACT_INSTRUCTIONS,
                                            "mcp_config": mcp_config(RELEASE, ctx.state_dir, key, sys.executable)})
    if job.kind != "chat":
        return ctx, prompt
    nudge = tool_nudge(getattr(job, "user_text", ""))  # #34: one reminder past its own tool calls (backends/claude/hooks.py).
    # The tool budget (app/prompts.py BUDGET_CALLS): the call past it refused, where the Harness can (tool_budget); else reminded there.
    budget = tool_budget(getattr(job, "user_text", ""))
    if budget and harness is not None and gates.value(backend_capabilities(getattr(harness, "backend", None), ctx), "tool_budget"):
        ctx = dataclasses.replace(ctx, options={**ctx.options, "tool_budget": budget})
    elif budget and nudge:
        nudge = tool_nudge(getattr(job, "user_text", ""), after=min(budget["calls"], nudge["after"]))
    if nudge:
        ctx = dataclasses.replace(ctx, options={**ctx.options, "tool_nudge": nudge})
    note_alongside(ctx, job, log)
    note = ""
    whole = False  # A track on a new session (no fork): the ledger's rows the butler read are in no session of its own.
    if track and harness is not None:
        ctx, prompt, note = track_start(ctx, job, prompt, session_id, harness, log)
        whole = not session_id and not ctx.options.get("track_fork")
    # How it asks the owner while the turn runs: its Harness's question tool, or the checkpoint (W2-A).
    ask = ask_of(ctx, harness)
    # The butler's rules at the system level with the bridge rules (app/turns/runs.py bridge_rules), else at the message's head.
    rules = "" if rules_sent.at_system(job) else own_rules(ctx, ask)
    extra = digest_note(ctx, job, key, track, note, log, whole=whole)
    reserved = (len(rules.encode("utf-8")) + len(extra.encode("utf-8"))
                + len(str(prompt or "").encode("utf-8")) + project_lead.TURN_TAIL_RESERVE_BYTES)
    snap_budget = min(SNAPSHOT_BUDGET_BYTES,
                      max(project_lead.MIN_STATE_BUDGET_BYTES, project_lead.PROMPT_SAFE_BYTES - reserved))
    try:
        # A request this turn takes compacts the session first; one left to the idle compaction does not.
        request = None if track else compaction.request(ctx)
        # Whole on a Harness the Bridge does not compact (compaction.supported): it may compact on its own, unseen; and
        # when the turn's plan says the conversation may have lost what earlier turns told it (app/memory/rules_sent.py).
        snapshot = take_snapshot(ctx, job.chat_id, key, save=not track,
                                 full=bool(track) or not session_id or not compaction.supported(ctx)
                                 or (request is not None and not left_for_idle(request)) or rules_sent.lost(job),
                                 budget_bytes=snap_budget, log=log)
    except Exception as exc:  # noqa: BLE001 - the owner's message goes on without it
        log(f"main thread snapshot unavailable job=#{job.job_id}: {type(exc).__name__}")
        snapshot = "[快照暂时读不到，需要时用 topics_list]"
    return ctx, butler_message(snapshot, prompt, extra, ask, rules=rules)


def note_alongside(ctx, job, log) -> None:
    """同时做几件事: the family's other tasks under way as this turn starts, on the job and its record
    (``parallel_with``), for the line under its answer card's row (cards/ui.py alongside_line). Nothing with the switch
    off or with none under way; a failure is a log line, the turn goes on."""
    if not butler_tracks.enabled():
        return
    try:
        rows = tracks_module.alongside(ctx.state_dir, job.chat_id, job.topic_id)
        if rows:
            job.parallel_with = rows
            upsert_job_record(ctx.state_dir, job.message_id, parallel_with=rows)
    except Exception as exc:  # noqa: BLE001 - only the card's line
        log(f"butler turn alongside not noted job=#{job.job_id}: {type(exc).__name__}")


def ask_of(ctx, harness):
    """The turn's Harness's ``ask_words`` (app/prompts.py), None without a Harness."""
    return ask_words(backend_capabilities(getattr(harness, "backend", None), ctx)) if harness is not None else None


def own_rules(ctx, ask=None) -> str:
    """The butler's rules as its Harness asks (``butler_rules``), then what the owner added to them (core/role_rules.py)."""
    return role_rules.with_addition(butler_rules(ask), ctx.state_dir, "butler")


def family_rules(ctx, job, harness=None) -> str:
    """The butler's or a lead's own rules (``butler_rules`` as ``harness`` asks, app/project/project_lead.py ``rules_of``), at
    the system level after the bridge rules when the turn has them there (app/turns/runs.py bridge_rules); '' for any other
    turn."""
    traits = contract.traits_of(job)
    if not traits.own_turn:
        return ""
    if traits is contract.LEAD:
        return project_lead.rules_of(ctx, job)
    return own_rules(ctx, ask_of(ctx, harness))


def digest_note(ctx, job, key, track, note, log, *, whole=False) -> str:
    """``note`` and, when the family has them, the block of what its other tracks answered since this turn's session last
    read it (app/butler/track_digest.py): the butler's own turn marks what it is given, a track's turn does not. ``whole``: a
    track on a new session (its Harness cannot fork the butler's) gets the ones the butler read too, as its session
    has none of them. Nothing with the switch off (no track writes the ledger then)."""
    if not butler_tracks.enabled():
        return note
    state_dir = ctx.state_dir
    settled = lambda by: (read_job_record(job_path(state_dir, by)) or {}).get("status") in GOOD_ENDS
    text = track_digest.block(state_dir, job.chat_id, key, settled, mark=not track, everything=bool(track) and whole,
                              log=log)
    return "\n\n".join(part for part in (note, text) if part)


def track_start(ctx, job, prompt, session_id, harness, log):
    """(context, message, note) of a track's turn. On its own session (it waited for an answer: ``session_id``) nothing
    changes but the note. Else a new one: a fork of the butler's session (``ctx.options`` ``fork_session``, and
    ``fork_at`` while a turn of the butler is under way) with the resume-style message, as the session has the
    conversation; when no fork can be made, the butler's recent history as the conversation (the fallback, a new
    session). ``note``: what the other tracks do now (app/butler/butler_tracks.py parallel_note)."""
    note = tracks_module.parallel_note(ctx.state_dir, job.chat_id, job.topic_id)
    if session_id:
        return ctx, prompt, note
    options = tracks_module.fork_options(ctx, harness, job.chat_id, log)
    user_text = job.prompt_text or job.user_text
    if options:
        log(f"track fork job=#{job.job_id} at={'entry' if options.get('fork_at') else 'end'}")
        return dataclasses.replace(ctx, options={**ctx.options, **options, "track_fork": True}), resume_message(user_text), note
    log(f"track without fork job=#{job.job_id}: a new session with the recent conversation")
    earlier = earlier_history(tracks_module.context_pack(ctx, job.chat_id), job.message_id, user_text)
    return ctx, first_turn_message(user_text, earlier), note


def compact_butler(compaction, ctx, job) -> None:
    """A turn of the butler ended past ``compact_tokens``: a compaction request. One its task runner records is
    ``idle``: the Bridge compacts once the turn's runner has exited and the topic stayed idle (app/butler/idle_compaction.py),
    and the next turn compacts first only when that did not happen in time (app/butler/compaction.py left_for_idle)."""
    traits = contract.traits_of(job)
    if not traits.own_turn or traits is contract.LEAD or butler_tracks.track_of(job.topic_id, job.chat_id):
        # A track (slot 1..) has no compaction: the butler's own does it for the family. A project's lead aligns
        # with ordinary topics and leaves compaction to its Harness CLI natively.
        return
    try:
        threshold = butler_settings.load(ctx.state_dir).compact_tokens
        tokens = getattr(job.tool_trace, "context_tokens", None)
        if type(tokens) is not int:
            tokens = (read_job_record(job_path(ctx.state_dir, job_key(job.message_id, job.job_id))) or {}).get("context_tokens")
        if threshold > 0 and type(tokens) is int and tokens >= threshold and compaction.supported(ctx):
            compaction.set_requested(ctx, job.job_id, tokens=tokens, threshold=threshold,
                                     idle=compaction.runtime.in_runner)
    except (OSError, ValueError) as exc:
        compaction.runtime.log(f"main thread compaction not requested job=#{job.job_id}: {type(exc).__name__}")


def line(*parts) -> str:
    text = " ".join(" ".join(str(part).split()) for part in parts if part)
    return text[:LINE] + ("…" if len(text) > LINE else "")


def progress_words(record, jobs, now) -> list:
    """What the snapshot says of a running job ``record``'s progress (core/progress.py): 最近动静 (2 分钟前在跑测试) and
    the estimate (or how long its slow step has taken), or that it may be stuck; ``jobs``: the read's, the topic's earlier turns among them."""
    if record.get("status") != "running":
        return []
    found = turn_progress.progress(record, now=now, history=turn_progress.turn_seconds(
        [job for job in jobs if job.get("topic_id") == record.get("topic_id")], exclude=record.get("job_id")))
    if found["maybe_stuck"]:
        return [f"可能卡住了（{turn_progress.stuck_words().split('，')[0]}）"]
    if found.get("command"):
        return [turn_progress.command_words(found)]
    activity = turn_progress.activity_line(found, now)
    pace = turn_progress.slow_words(found) or turn_progress.eta_words(found["eta_seconds"])
    return [part for part in ("最近动静 " + activity if activity else "", pace) if part]


def snapshot_groups(ctx, chat, now) -> dict:
    """Each group's rows, topic id -> its line, as a turn should read them; the butler's own topic in none, nor
    one the owner took off the board (app/panels/pins.py dismissed, with the board off too). The indexes are read once
    (core/board_read.py read): ``waiting`` 等我 as every reader counts it (core/board_read.py waits: the questions,
    the butler's and the leads' too, and the tasks waiting for 开始, however old), the running jobs as 手上的事 lists
    them (app/panels/overview.py view), the results not seen (``result``, 有结果未看) the board's (app/panels/pins.py board_results:
    core/board_read.py unseen, however old), and its look's taken off."""
    state = ctx.state_dir
    read = board_read.read(state, chat, now, keep=pins.kept(state, chat) if pins.laid() else ())
    unseen, off = pins.board_results(state, chat, now, read)
    waiting, running = {}, {}
    # 等我 as every reader counts it (core/board_read.py waits): the 看板 and 手上的事 list the same, however old.
    for wait in board_read.waits(state, chat, now, off=off).all:
        topic = wait.topic
        if board_read.listed(topic, chat):
            label, title = topic_words(state, topic)
        else:  # The butler's own or a lead's question at the top level: its speaker, no T number.
            label, title = board_read.speaker_of(state, topic, chat) or "管家", ""
        if wait.kind == "question":
            ask = turn_words.ask_words(wait.record)
        elif wait.kind == "start":
            ask = turn_words.START_LINE
        else:
            ask = turn_words.PLAIN_WAIT_LINE
        waiting.setdefault(topic, line(label, f"{title}：{ask}" if title else ask))
    jobs = sorted((record for record in read.jobs if record.get("status") in RUNNING),
                  key=lambda record: int(record.get("job_id") or 0))
    for record in {record.get("key") or str(record.get("job_id")): record for record in jobs}.values():
        topic = record.get("topic_id") or ""
        if topic in off:
            continue
        label, title = topic_words(state, topic)
        phase = str(record.get("phase") or "")
        phase = "" if phase in turn_words.UNSET_PHASES else phase
        harness = record.get("harness_id") or record.get("backend") or ""
        # The step under way ("第 3/5 步：<title> · 本步 40 分钟") in place of the phase, as the task card says it; then
        # what it last did, the estimate or that it may be stuck (core/progress.py), before what it runs with, so the
        # butler answers "T84 咋样了" from here (the line is cut at LINE).
        step, doing = step_text(checkpoint_steps({"steps": record.get("steps")}), record.get("step_times"), now)
        running.setdefault(topic, line(label, " · ".join(part for part in (
            title, not doing and phase and "阶段：" + phase, step, *progress_words(record, read.jobs, now), harness,
            record.get("workspace_name") or "") if part)))
    results = {}
    for topic, record in sorted(unseen.items(), key=lambda item: ended_at(item[1]), reverse=True):
        if topic in off:
            continue
        label, title = topic_words(state, topic)
        member = str(record.get("topic_id") or "")
        if member and member != topic:  # A project's (keyed by its lead): which of its topics it is.
            title = f"{title}：{' '.join(part for part in topic_words(state, member) if part)}"
        text = line(label, f"{title}：{RESULTS.get(record['status'], record['status'])}",
                    time.strftime("%m-%d %H:%M", time.localtime(ended_at(record))))
        # Its conclusion quoted the owner's message at the top level (app/butler/butler_relay.py): kept whole on the line.
        mark = RELAYED if butler_relay.relayed(state, record) else ""
        results[topic] = text[:LINE - len(mark)] + mark if len(text) + len(mark) > LINE else text + mark
    opened = {}
    rows = []
    for _, record in butler_opened.records(state):
        topic = record.get("topic_id") or record.get("fork_topic_id")
        if topic:
            rows.append((float(record.get("at") or 0), str(topic), record))
    for _, topic, record in sorted(rows, key=lambda row: row[0], reverse=True)[:OPENED]:
        label = topic_words(state, topic)[0]
        group = ("waiting" if topic in waiting else "result" if topic in results else "running" if topic in running
                 else "")
        where = "用户从看板撤下了" if topic in off else turn_words.GROUP_NAMES[group] if group else "没在动"
        opened[topic] = line(label, f"{record.get('title') or ''}（{where}）")
    groups = {"waiting": waiting, "result": results, "running": running, "opened": opened}
    if projects.enabled():  # COVEY_PROJECTS=1: the projects on and folded away, so a new matter can be put into one.
        groups["projects"] = project_rows(state, chat)
    return groups


PROJECT_GROUP = ("projects", "专项")
# The projects a snapshot lists (the ones on first, ``project_rows``): more than another group's ROWS, as a new matter is put
# into one of them by its line; the rest are in projects_list.
PROJECT_ROWS = 50
PROJECT_STATE_WORDS = {"active": "在做", "paused": "停住", "done": "做完，用户再说话会重开"}
DONE_SHOWN = projects.DONE_SHOWN  # core/projects.py: kept importable from here for what patches it.
PROGRESS_LINE = 160  # Characters of a project's 进度一行 after its line (话题优先 on, ``project_rows``).


def project_rows(state, chat, now=None) -> dict:
    """The chat's projects that are on, folded away or finished in the last DONE_SHOWN seconds, project id -> its line: id,
    name, state (在做, 停住, 收起, 做完), one sentence of the goal. In the order a long list is cut in (PROJECT_ROWS): the
    ones on first, then stopped, folded and finished, each the most recently changed first. With 话题优先 on (core/topic_first.py)
    a project on or stopped has its 进度一行 after it (app/project/project_facts.py progress_line, ``project_progress``): what the butler
    answers "X 怎么样了" from; a line that changes is said again in the next turn's snapshot, as any row."""
    rows, now, found = {}, time.time() if now is None else now, []
    home = state  # ``state`` is each record's state in the loops below.
    for record in projects.records(state, chat):
        state = record.get("state") or projects.ACTIVE
        if state == projects.DONE and now - float(record.get("updated_at") or 0) > DONE_SHOWN:
            continue
        if state not in (projects.ACTIVE, projects.PAUSED, projects.DONE):
            continue
        rank = 0 if state == projects.ACTIVE else 2 if projects.folded(record) else 1 if state == projects.PAUSED else 3
        found.append((rank, -float(record.get("updated_at") or 0), record))
    for _, _, record in sorted(found, key=lambda item: item[:2]):
        state = record.get("state") or projects.ACTIVE
        word = "收起" if projects.folded(record) else PROJECT_STATE_WORDS[state]
        text = (project_lead.lead_goal(record) or str(record.get("goal") or "")).strip()  # The lead's own goal first.
        goal = cut(" ".join(text.split()), 120) if text else ""
        rows[record["id"]] = line(record["id"], "·", str(record.get("name") or "专项"), "·", word, goal and f"· 目标：{goal}")
        said = project_progress(home, record, now) if state != projects.DONE else ""
        if said:
            rows[record["id"]] += f" · {said}"
    return rows


def project_progress(state, record, now) -> str:
    """The project's 进度一行 in one sentence (app/project/project_facts.py progress_sentence), at most PROGRESS_LINE characters; '' with
    话题优先 off, for one folded away and when its records cannot be read (the snapshot goes on without it)."""
    from covey.app.project import project_facts

    try:
        said = project_facts.progress_sentence(project_facts.progress_line(state, record, now))
    except Exception:  # noqa: BLE001 - the row without it, as with the switch off
        return ""
    return said[:PROGRESS_LINE - 1] + "…" if len(said) > PROGRESS_LINE else said


_SNAPSHOT_TRIM_STEPS = (
    ("gone", 3), ("gone", 0),
    ("opened", 8), ("opened", 3), ("opened", 0),
    ("projects_clip", 90), ("projects", 25), ("projects", 12), ("projects", 6), ("projects", 3), ("projects", 0),
    ("result", 8), ("result", 4), ("result", 2), ("result", 0),
    ("running", 8), ("running", 4), ("running", 2), ("running", 0),
    ("waiting", 8), ("waiting", 4), ("waiting", 2), ("waiting", 1),
)


def render_snapshot(groups, previous, *, full, at, receipts, budget_bytes=SNAPSHOT_BUDGET_BYTES, log=None) -> str:
    """``previous``: the groups the last turn read, when this one says only what changed. When ``budget_bytes`` is
    exceeded, trims lower-priority sections (gone, opened, projects, result, running) first while keeping waiting
    items intact and logging the exact trimmed bytes."""
    entries, shown = [], 0
    for key, name in (*GROUPS, *((PROJECT_GROUP,) if "projects" in groups else ())):
        rows = groups[key]
        changed = rows if full else {topic: text for topic, text in rows.items() if previous.get(key, {}).get(topic) != text}
        display_name = name if receipts or key != "result" else NO_RECEIPTS
        if changed or (full and (rows or key != PROJECT_GROUP[0])):
            limit, more = (PROJECT_ROWS, "projects_list") if key == PROJECT_GROUP[0] else (ROWS, "topics_list")
            entries.append(("group", key, display_name, list(changed.values()), limit, more))
            shown += len(changed)
        gone = [] if full else [text for topic, text in previous.get(key, {}).items() if topic not in rows]
        if gone and key != "opened":
            entries.append(("gone", key, display_name, gone, ROWS, ""))
            shown += len(gone)
    head = ("[快照 {}：全部]" if full else "[快照 {}：只列和上一轮相比变了的，其余没变]" if shown
            else "[快照 {}：和上一轮相比没有变化]").format(at)

    def render(caps: dict[str, int], gone_cap: int, project_clip: int) -> str:
        sections = []
        for kind, key, display_name, values, default_limit, more in entries:
            if kind == "group":
                limit = min(default_limit, caps.get(key, default_limit))
                chosen = values[:limit]
                if key == PROJECT_GROUP[0] and project_clip > 0:
                    chosen = [cut(text, project_clip) for text in chosen]
                items = [f"- {text}" for text in chosen]
                if len(values) > limit:
                    items.append(f"- 另有 {len(values) - limit} 个，用 {more} 看")
                sections.append("\n".join((f"{display_name}：", *(items or ["（无）"]))))
            else:
                limit = min(default_limit, gone_cap)
                items = [f"- {text}" for text in values[:limit]]
                if len(values) > limit:
                    items.append(f"- 另有 {len(values) - limit} 个")
                sections.append("\n".join((f"不再在“{display_name}”：", *items)))
        return "\n".join((head, *sections))

    text = render({}, ROWS, 0)
    before_bytes = len(text.encode("utf-8"))
    if not budget_bytes or budget_bytes <= 0 or before_bytes <= budget_bytes:
        return text
    target = max(1024, budget_bytes - 200)
    caps: dict[str, int] = {}
    gone_cap = ROWS
    project_clip = 0
    for target_key, val in _SNAPSHOT_TRIM_STEPS:
        if target_key == "gone":
            gone_cap = val
        elif target_key == "projects_clip":
            project_clip = val
        else:
            caps[target_key] = val
        text = render(caps, gone_cap, project_clip)
        if len(text.encode("utf-8")) <= target:
            break
    after_bytes = len(text.encode("utf-8"))
    trimmed = max(0, before_bytes - after_bytes)
    notice = (f"[快照已按预算裁剪：共裁剪 {trimmed} 字节（{before_bytes} → {after_bytes} 字节），"
              "用户原话保持完整；更多列表用 topics_list、projects_list 查]")
    msg = f"butler snapshot trimmed before={before_bytes} after={after_bytes} trimmed={trimmed} budget={budget_bytes}"
    if callable(log):
        log(msg)
    else:
        LOGGER.warning(msg)
    return text + "\n" + notice


def take_snapshot(ctx, chat, key, *, full, now=None, save=True,
                  budget_bytes=SNAPSHOT_BUDGET_BYTES, log=None) -> str:
    """This turn's snapshot text; saved, for the next turn to compare with (``save`` False: a track's, which only reads
    the record and leaves it as the butler's last turn made it)."""
    now = time.time() if now is None else now
    path = topic_file(ctx.state_dir, butler_topic_id(chat)).parent / SNAPSHOT
    saved = read_object(path)
    previous = saved.get("groups")
    if isinstance(previous, dict) and "results" in previous and "result" not in previous:
        previous = {**previous, "result": previous["results"]}  # Saved by an older release: the group's old key.
    last = saved.get("job")
    # The same job again, or a last turn that did not end well, may not have read it.
    settled = isinstance(last, str) and last != key and (read_job_record(job_path(ctx.state_dir, last)) or {}).get("status") in GOOD_ENDS
    # A compaction since (app/butler/idle_compaction.py, between the turns) dropped what the session had read.
    compacted = idle_compaction.compacted_at(path.parent) > float(saved.get("at") or 0)
    full = full or compacted or not settled or not isinstance(previous, dict)
    groups = snapshot_groups(ctx, chat, now)
    text = render_snapshot(groups, previous if isinstance(previous, dict) else {}, full=full,
                           at=time.strftime("%m-%d %H:%M", time.localtime(now)), receipts=(ctx.state_dir / SEEN_FILE).exists(),
                           budget_bytes=budget_bytes, log=log)
    if save:
        write_json(path, {"schema_version": 1, "job": key, "at": now, "groups": groups}, ensure_ascii=False)
    return text
